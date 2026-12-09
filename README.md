# Fuel Route Optimizer

A Django 6.1 API that takes a start and a finish in the USA and returns the driving route, where to refuel along it, and the total fuel cost. The vehicle has a 500-mile range and does 10 mpg. Prices come from the supplied OPIS truck-stop file.

![New York to Los Angeles: 7 fuel stops, $866.30](docs/map-new-york-los-angeles.png)

- **One routing call per trip.** OSRM's free public server is called once for each new start/finish pair. Repeat requests, and the map page for the same trip, are served from cache.
- **Fast.** A coast-to-coast plan takes about 85 ms of compute on top of that one routing call: 0.15 to 0.6 s for a new trip and under 20 ms for a repeat (see [Performance](#performance)).
- **Optimal plan.** An exact dynamic program picks the stops; a greedy rule that is provably optimal sets the gallons at each. Both are checked against an exhaustive search in the tests.

## Quick start

```bash
git clone https://github.com/MusabbinJamil/fuel-route-optimizer.git
cd fuel-route-optimizer
python -m venv .venv && source .venv/bin/activate      # Python 3.12+
pip install -r requirements.txt
python manage.py migrate
python manage.py load_fuel_data                          # ~5 s, offline
python manage.py runserver
```

Open http://127.0.0.1:8000/ for a form and an interactive map, or import
`postman/fuel-route-optimizer.postman_collection.json` into Postman.

```bash
curl "http://127.0.0.1:8000/api/v1/route/?start=Chicago,%20IL&finish=Houston,%20TX"
python manage.py test        # 37 tests
```

## API

### `GET /api/v1/route/` or `POST /api/v1/route/`

| Parameter | Required | Description |
|---|---|---|
| `start`, `finish` | yes | A US location: `City, ST`, `City, State`, a street address, a landmark, a ZIP code, or `lat,lon`. |
| `stop_penalty` | no | Dollars charged per stop when choosing stops (default **15**). `0` counts only the fuel spent detouring to each station. |
| `include_geometry` | no | Return the route line as GeoJSON (default `true`). |
| `include_candidates` | no | Also return every station considered along the route (default `false`). |

POST takes the same fields as JSON. A trimmed response for Chicago to Houston:

```json
{
  "start":  {"query": "Chicago, IL", "label": "Chicago, IL", "latitude": 41.837045, "longitude": -87.684939, "source": "gazetteer"},
  "finish": {"query": "Houston, TX", "label": "Houston, TX", "latitude": 29.785743, "longitude": -95.388806, "source": "gazetteer"},
  "summary": {
    "distance_miles": 1083.1, "duration_hours": 19.82,
    "total_fuel_cost": 329.83, "total_gallons": 108.31, "average_price_per_gallon": 3.045,
    "number_of_stops": 3,
    "starting_fuel": {"gallons": 0.0, "price_per_gallon": 3.399, "cost": 0.0, "note": "..."}
  },
  "fuel_stops": [
    {"stop": 1, "station_id": 73127, "name": "Gas N Wash", "address": "I-55, EXIT 285", "city": "Chicago", "state": "IL",
     "latitude": 41.83705, "longitude": -87.68494, "price_per_gallon": 3.399, "miles_from_start": 0.0, "off_route_miles": 0.0,
     "gallons": 31.28, "cost": 106.31, "fuel_on_arrival_gallons": 0.0, "fuel_on_departure_gallons": 31.28},
    {"stop": 2, "name": "HUCKS FOOD & FUEL #379", "city": "Marion", "state": "IL", "price_per_gallon": 2.929,
     "miles_from_start": 312.8, "gallons": 47.57, "cost": 139.32, "...": "..."},
    {"stop": 3, "name": "Quiktrip #7900", "city": "Texarkana", "state": "TX", "price_per_gallon": 2.857, "...": "..."}
  ],
  "map_url": "http://127.0.0.1:8000/api/v1/route/map/?start=Chicago%2C+IL&finish=Houston%2C+TX",
  "vehicle": {"range_miles": 500.0, "mpg": 10.0, "tank_gallons": 50.0},
  "route": {"distance_miles": 1083.1, "duration_hours": 19.82, "geometry": {"type": "LineString", "coordinates": [[-87.68489, 41.83706], "..."]}},
  "meta": {"external_api_calls": {"routing": 1, "geocoding": 0}, "cached": false, "processing_time_ms": 450.6,
           "corridor_miles": 10.0, "candidate_stations": 179, "stop_penalty": 15.0}
}
```

`meta.external_api_calls` shows how many calls this request made to the free services.

### `GET /api/v1/route/map/?start=…&finish=…`

An HTML page (Leaflet with OpenStreetMap tiles) showing the route, the numbered fuel stops, and every station considered, coloured from cheapest to dearest. `map_url` in the JSON points here. The page reuses the cached plan, so opening it makes no new routing call. Postman's *Preview* tab renders it.

### Errors

Every error has the same shape: `{"error": {"code", "message", "fields"?}}`.

| Status | `code` | When |
|---|---|---|
| 400 | `invalid_request` | Missing or invalid parameters |
| 400 | `location_not_found` | The location could not be geocoded |
| 400 | `outside_usa` | The location is not in the USA, e.g. `Toronto, ON` or `51.5,-0.12` |
| 422 | `route_not_found` | No drivable route, e.g. to Honolulu |
| 422 | `no_fuel_plan` | A stretch of road longer than 500 miles has no station |
| 502 | `upstream_unavailable` | OSRM or Nominatim failed or timed out |

## How it works

```
start, finish ─► geocode ─► route (OSRM, 1 call, cached) ─► stations near the route ─► choose stops ─► gallons per stop ─► JSON / map
```

1. **Geocode** (`services/geocoding.py`). `lat,lon` is parsed directly. `City, ST` is looked up in a local table of 32,000 US places from the Census Gazetteer, with no network call. Anything else (addresses, landmarks, ZIP codes) makes one Nominatim call, cached for 30 days. A result outside the US is an error, not a silent near-match.
2. **Route** (`services/routing.py`). One OSRM call returns the full-resolution road geometry (polyline6) and its distance. It is cached for 24 hours. HTTP connections are kept alive, which saves about 0.6 s of TLS setup per call.
3. **Stations near the route** (`services/stations.py`). The 6,626 US stations are held in memory as numpy arrays. The route is resampled to a point every 0.5 miles, and a KD-tree finds every station within 10 miles of the road together with its mile marker along the route. That takes about 5 ms for a cross-country route. If a gap longer than 500 miles has no station, the search widens to 25 miles, then 50.
4. **Choose stops** (`services/optimizer.py`, `choose_stops`). A dynamic program over (station, fuel in tank, to the mile) minimises *fuel cost + cost of each stop*. Each stop costs `stop_penalty` (driver time) plus the fuel to reach the station from the highway and come back. This runs in about 15 ms.
5. **Gallons per stop** (`plan_fuel_stops`). At each chosen stop: if a cheaper stop is within range, buy just enough to reach it; otherwise, if the finish is within range, buy just enough to finish; otherwise, fill up. This rule is optimal for a fixed set of stations (Khuller, Malekian & Mestre, *To fill or not to fill*, 2007).

Why charge for stops? The cheapest possible fuel bill for New York to Los Angeles needs 20 stops, 7 of them for under 5 gallons and some only a few miles off the route. Counting the detour fuel alone brings that to 10 stops. With the default $15 per stop the plan makes 7 stops (the minimum possible is 6) and costs about 1.6% more than the absolute cheapest.

| New York to Los Angeles | Fuel price only | `stop_penalty=0` (detours only) | default (15) | 100 |
|---|---|---|---|---|
| Stops | 20 | 10 | 7 | 6 |
| Fuel cost | $852.65 | $858.17 | $866.30 | $917.67 |

## External API usage

| Request | Routing calls | Geocoding calls |
|---|---|---|
| New trip, inputs are `City, ST` or `lat,lon` | 1 | 0 |
| New trip, inputs are free-text addresses | 1 | 1 per free-text input (at most 2) |
| Repeat trip, or its map page | 0 | 0 |

Both services are free and need no API key: [OSRM](https://project-osrm.org/) for routing and [Nominatim](https://nominatim.org/) (OpenStreetMap) for geocoding. Either can be pointed at a self-hosted instance with `OSRM_BASE_URL` and `NOMINATIM_BASE_URL`.

## Performance

Measured on a laptop over a high-latency link to the public OSRM server:

| | Time |
|---|---|
| Compute for a coast-to-coast plan (decode, station search, optimise, response) | ~85 ms |
| New trip, `City, ST` inputs (one OSRM call on a warm connection) | 0.15 to 0.6 s |
| First request after the server starts (TLS handshake, station index load) | ~1.1 s |
| Repeat trip (cached) | 5 to 20 ms |

## Assumptions

- **Vehicle.** 500-mile range (a 50-gallon tank) at 10 mpg; both are in `settings.ROUTE_PLANNER`.
- **Starting fuel.** The truck starts with just enough fuel to reach the first station on the route, and that fuel is costed at that station's price. Every mile is therefore paid for, and `total_gallons` equals distance / 10. Assuming a full tank at the start would make any trip under 500 miles cost $0.
- **Arrival.** The truck may arrive with an empty tank, so no fuel is bought beyond what the trip needs.
- **Price data.** Canadian rows (620) are skipped. A truck stop listed more than once (905 duplicate rows) keeps its lowest price.
- **Station locations.** The price file has addresses such as `I-44, EXIT 283 & US-69` but no coordinates. Each station is placed at its city: 3,583 cities from the Census Gazetteer, and the 230 it lacks (mostly New England towns) from a one-time Nominatim lookup saved in `data/station_geocodes.csv`. `off_route_miles` is therefore approximate. It is used to rank stops but is not added to the fuel totals.

## Data and commands

| File | Source |
|---|---|
| `data/fuel-prices-for-be-assessment.csv` | The supplied price file |
| `data/us_places.csv.gz` | Built from the [Census Gazetteer](https://www.census.gov/geographies/reference-files/time-series/geo/gazetteer-files.html) (public domain) by `manage.py build_places` |
| `data/station_geocodes.csv` | Nominatim results for station cities missing from the Gazetteer |

- `python manage.py load_fuel_data` loads places and stations, offline.
- `python manage.py load_fuel_data --online` also geocodes cities that appear in a new price file (one Nominatim request per second).
- `python manage.py build_places` rebuilds `us_places.csv.gz` from the Census website.

## Project layout

```
config/                      settings (env-driven), urls
routeplanner/
  views.py                   API view, map view, home page
  serializers.py             request validation (DRF)
  models.py                  FuelStation, Place
  services/
    planner.py               orchestration and plan caching
    geocoding.py             coordinates → Gazetteer → Nominatim
    routing.py               OSRM client
    stations.py              in-memory station index, KD-tree search
    optimizer.py             dynamic program (stops) + greedy (gallons)
    geo.py                   polyline decode, resampling, simplification
  management/commands/       build_places, load_fuel_data
  templates/routeplanner/    map.html (Leaflet), home.html
  tests/                     optimiser vs exhaustive search, geometry, API with fake upstreams
postman/                     Postman collection
```

## Limitations and next steps

- Station coordinates are city-level. Matching the `I-xx, EXIT nnn` addresses to interstate exit locations would make `off_route_miles` exact.
- The public OSRM server has no SLA. Production would self-host OSRM with the US extract and use Redis instead of the file cache.
- Detour fuel is used to choose stops but is not added to the totals, given the city-level coordinates.
