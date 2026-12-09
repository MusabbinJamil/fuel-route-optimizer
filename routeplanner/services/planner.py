"""Plan a trip: geocode, route, find stations along the route, optimise stops.

External calls per request:
* routing (OSRM): one per new start/finish pair, then cached;
* geocoding (Nominatim): only for inputs that are neither coordinates nor
  "City, ST", at most two, each cached.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import numpy as np
from django.conf import settings
from django.core.cache import cache

from routeplanner.models import FuelStation

from . import geo
from .errors import NoFuelPlanError
from .geocoding import Location, geocode
from .http import CallCounter
from .optimizer import FuelPlan, InfeasibleRouteError, optimise
from .routing import Route, coordinate_key, fetch_route
from .stations import Candidates, StationIndex, get_station_index, stations_near_route

logger = logging.getLogger(__name__)

PLAN_CACHE_VERSION = 2
SAMPLE_STEP_MILES = 0.5


@dataclass
class TripResult:
    start: Location
    finish: Location
    plan: dict
    calls: CallCounter
    cached: bool
    elapsed_ms: float


def plan_trip(start_query: str, finish_query: str, stop_penalty: float | None = None) -> TripResult:
    started = time.perf_counter()
    calls = CallCounter()
    config = settings.ROUTE_PLANNER
    if stop_penalty is None:
        stop_penalty = config["STOP_PENALTY_USD"]

    start = geocode(start_query, calls, field="start")
    finish = geocode(finish_query, calls, field="finish")

    key = ":".join(
        str(part)
        for part in (
            "plan",
            PLAN_CACHE_VERSION,
            coordinate_key(start),
            coordinate_key(finish),
            config["VEHICLE_RANGE_MILES"],
            config["VEHICLE_MPG"],
            ",".join(map(str, config["CORRIDOR_MILES"])),
            f"{stop_penalty:.2f}",
        )
    )
    plan = cache.get(key)
    cached = plan is not None
    if plan is None:
        route = fetch_route(start, finish, calls)
        plan = build_plan(route, get_station_index(), stop_penalty)
        cache.set(key, plan, config["ROUTE_CACHE_SECONDS"])

    elapsed_ms = (time.perf_counter() - started) * 1000
    logger.info(
        "plan %s -> %s: %.0f mi, %d stops, $%.2f, %.0f ms, cached=%s, calls=%s",
        start.label, finish.label, plan["route"]["distance_miles"], len(plan["fuel_stops"]),
        plan["summary"]["total_fuel_cost"], elapsed_ms, cached, calls.as_dict(),
    )
    return TripResult(start, finish, plan, calls, cached, elapsed_ms)


def build_plan(route: Route, index: StationIndex, stop_penalty: float) -> dict:
    config = settings.ROUTE_PLANNER
    range_miles, mpg = config["VEHICLE_RANGE_MILES"], config["VEHICLE_MPG"]

    points = geo.decode_polyline(route.polyline6, precision=6)
    samples, along = geo.resample(points, SAMPLE_STEP_MILES)
    # The polyline length and OSRM's distance differ by a fraction of a
    # percent; scale so positions line up with the reported distance.
    if along[-1] > 0:
        along = along * (route.distance_miles / along[-1])

    fuel_plan = candidates = corridor = None
    last_error: InfeasibleRouteError | None = None
    for corridor in config["CORRIDOR_MILES"]:
        candidates = stations_near_route(index, samples, along, corridor)
        prices = index.price[candidates.index]
        # Each stop costs the penalty plus the fuel to reach the station
        # from the route and come back.
        stop_costs = stop_penalty + 2 * candidates.off_route_miles * prices / mpg
        try:
            fuel_plan = optimise(
                candidates.along_miles,
                prices,
                route.distance_miles,
                range_miles=range_miles,
                mpg=mpg,
                stop_costs=stop_costs,
            )
            break
        except InfeasibleRouteError as exc:
            last_error = exc
    if fuel_plan is None:
        raise NoFuelPlanError(str(last_error))

    simplified = geo.simplify(points, config["RESPONSE_GEOMETRY_TOLERANCE_MILES"])
    return {
        "route": {
            "distance_miles": round(route.distance_miles, 1),
            "duration_hours": round(route.duration_seconds / 3600, 2),
            "geometry": {
                "type": "LineString",
                "coordinates": [[round(lon, 5), round(lat, 5)] for lat, lon in simplified.tolist()],
            },
        },
        "vehicle": {"range_miles": range_miles, "mpg": mpg, "tank_gallons": range_miles / mpg},
        "fuel_stops": _fuel_stops(fuel_plan, candidates, index),
        "summary": _summary(fuel_plan),
        "search": {"corridor_miles": corridor, "candidate_stations": len(candidates), "stop_penalty": stop_penalty},
        "candidates": _candidates(candidates, index),
    }


def _fuel_stops(plan: FuelPlan, candidates: Candidates, index: StationIndex) -> list[dict]:
    rows = [candidates.index[p.station] for p in plan.purchases]
    stations = FuelStation.objects.in_bulk([int(index.ids[r]) for r in rows])
    stops = []
    for number, (purchase, row) in enumerate(zip(plan.purchases, rows), start=1):
        station = stations[int(index.ids[row])]
        stops.append(
            {
                "stop": number,
                "station_id": station.opis_id,
                "name": station.name,
                "address": station.address,
                "city": station.city,
                "state": station.state,
                "latitude": round(station.latitude, 5),
                "longitude": round(station.longitude, 5),
                "price_per_gallon": round(purchase.price, 3),
                "miles_from_start": round(purchase.position_miles, 1),
                "off_route_miles": round(float(candidates.off_route_miles[purchase.station]), 1),
                "gallons": round(purchase.gallons, 2),
                "cost": round(purchase.cost, 2),
                "fuel_on_arrival_gallons": round(purchase.fuel_on_arrival_gallons, 2),
                "fuel_on_departure_gallons": round(purchase.fuel_on_departure_gallons, 2),
            }
        )
    return stops


def _summary(plan: FuelPlan) -> dict:
    total_gallons = plan.total_gallons
    return {
        "total_fuel_cost": round(plan.total_cost, 2),
        "total_gallons": round(total_gallons, 2),
        "average_price_per_gallon": round(plan.total_cost / total_gallons, 3) if total_gallons else None,
        "number_of_stops": len(plan.purchases),
        "starting_fuel": {
            "gallons": round(plan.starting_fuel_gallons, 2),
            "price_per_gallon": round(plan.starting_fuel_price, 3),
            "cost": round(plan.starting_fuel_cost, 2),
            "note": (
                "The truck starts with just enough fuel to reach the first station on the route; "
                "that fuel is costed at the first station's price so the total covers every mile."
            ),
        },
    }


def _candidates(candidates: Candidates, index: StationIndex) -> list[dict]:
    """Every station considered (for the map's price layer)."""
    ids = index.ids[candidates.index]
    names = dict(
        (pk, (name, city, state))
        for pk, name, city, state in FuelStation.objects.filter(id__in=ids.tolist()).values_list(
            "id", "name", "city", "state"
        )
    )
    order = np.argsort(candidates.along_miles, kind="stable")
    result = []
    for i in order:
        row = candidates.index[i]
        name, city, state = names.get(int(index.ids[row]), ("", "", ""))
        result.append(
            {
                "name": name,
                "city": city,
                "state": state,
                "latitude": round(float(index.latitude[row]), 5),
                "longitude": round(float(index.longitude[row]), 5),
                "price_per_gallon": round(float(index.price[row]), 3),
                "miles_from_start": round(float(candidates.along_miles[i]), 1),
            }
        )
    return result
