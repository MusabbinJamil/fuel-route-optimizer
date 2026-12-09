"""Load US places and the fuel price file into the database.

    python manage.py load_fuel_data            # offline, uses committed data
    python manage.py load_fuel_data --online   # also geocode new cities

The price file has no coordinates, so each station is placed at its city:
first from the Census Gazetteer (offline), then from
data/station_geocodes.csv, which holds the Nominatim results for the few
hundred cities the Gazetteer does not list (mostly New England towns).
With --online, cities in neither are looked up on Nominatim (one request per
second, per its usage policy) and appended to that file.
"""

import csv
import gzip
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.conf import settings
from django.core.cache import cache
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from routeplanner.models import FuelStation, Place
from routeplanner.services.errors import UpstreamServiceError
from routeplanner.services.geocoding import in_usa, nominatim_search
from routeplanner.services.places import US_STATES, normalize_place_name
from routeplanner.services.stations import reset_station_index

GEOCODE_FIELDS = ["city", "state", "latitude", "longitude", "source", "matched_name"]


class Command(BaseCommand):
    help = "Load US places and fuel stations (with coordinates) into the database."

    def add_arguments(self, parser):
        data = settings.DATA_DIR
        parser.add_argument("--prices", default=str(data / "fuel-prices-for-be-assessment.csv"))
        parser.add_argument("--places", default=str(data / "us_places.csv.gz"))
        parser.add_argument("--geocodes", default=str(data / "station_geocodes.csv"))
        parser.add_argument("--online", action="store_true", help="Geocode unknown cities with Nominatim.")

    def handle(self, *args, **options):
        started = time.perf_counter()
        places = self._load_places(Path(options["places"]))
        stations, stats = self._read_prices(Path(options["prices"]))
        coords = self._resolve_cities(stations, places, Path(options["geocodes"]), options["online"])

        objects, unresolved = [], set()
        for station in stations:
            point = coords.get((station["city"], station["state"]))
            if point is None:
                unresolved.add((station["city"], station["state"]))
                continue
            objects.append(FuelStation(**station, latitude=point[0], longitude=point[1], geocode_source=point[2]))

        with transaction.atomic():
            FuelStation.objects.all().delete()
            FuelStation.objects.bulk_create(objects, batch_size=1000)
        reset_station_index()
        cache.clear()  # cached plans used the old stations

        self.stdout.write(
            self.style.SUCCESS(
                f"Loaded {len(objects)} stations in {time.perf_counter() - started:.1f}s "
                f"({stats['rows']} rows: {stats['non_us']} outside the US skipped, "
                f"{stats['duplicates']} duplicate rows merged keeping the lowest price)."
            )
        )
        if unresolved:
            sample = ", ".join(f"{c}, {s}" for c, s in sorted(unresolved)[:10])
            self.stdout.write(
                self.style.WARNING(
                    f"{len(unresolved)} cities have no coordinates and their stations were skipped "
                    f"(run with --online to geocode them): {sample}"
                )
            )

    # --- places --------------------------------------------------------------

    def _load_places(self, path: Path) -> dict:
        if not path.exists():
            raise CommandError(f"{path} not found; run `manage.py build_places` first.")
        with gzip.open(path, "rt", encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))
        with transaction.atomic():
            Place.objects.all().delete()
            Place.objects.bulk_create(
                (
                    Place(
                        name=r["name"],
                        normalized_name=r["normalized_name"],
                        state=r["state"],
                        latitude=float(r["latitude"]),
                        longitude=float(r["longitude"]),
                        rank=int(r["rank"]),
                    )
                    for r in rows
                ),
                batch_size=2000,
            )
        self.stdout.write(f"Loaded {len(rows)} place names.")
        return {
            (r["normalized_name"], r["state"]): (float(r["latitude"]), float(r["longitude"]))
            for r in rows
            if r["rank"] == "0"
        }

    # --- prices --------------------------------------------------------------

    def _read_prices(self, path: Path):
        if not path.exists():
            raise CommandError(f"{path} not found.")
        best: dict[int, dict] = {}
        stats = {"rows": 0, "non_us": 0, "duplicates": 0}
        with path.open(newline="", encoding="utf-8-sig") as fh:
            for row in csv.DictReader(fh):
                stats["rows"] += 1
                state = row["State"].strip().upper()
                if state not in US_STATES:
                    stats["non_us"] += 1
                    continue
                try:
                    opis_id = int(row["OPIS Truckstop ID"])
                    price = Decimal(row["Retail Price"].strip())
                except (ValueError, InvalidOperation):
                    continue
                station = {
                    "opis_id": opis_id,
                    "name": row["Truckstop Name"].strip(),
                    "address": row["Address"].strip(),
                    "city": row["City"].strip(),
                    "state": state,
                    "rack_id": int(row["Rack ID"]) if row["Rack ID"].strip().isdigit() else None,
                    "retail_price": price,
                }
                current = best.get(opis_id)
                if current is not None:
                    stats["duplicates"] += 1
                    if current["retail_price"] <= price:
                        continue
                best[opis_id] = station
        return list(best.values()), stats

    # --- geocoding -----------------------------------------------------------

    def _resolve_cities(self, stations, places: dict, geocodes_path: Path, online: bool) -> dict:
        saved = self._read_geocodes(geocodes_path)
        coords: dict[tuple[str, str], tuple[float, float, str]] = {}
        missing = []
        for city, state in sorted({(s["city"], s["state"]) for s in stations}):
            point = places.get((normalize_place_name(city), state))
            if point:
                coords[(city, state)] = (*point, "gazetteer")
            elif (city, state) in saved:
                entry = saved[(city, state)]
                if entry["source"] == "nominatim":
                    coords[(city, state)] = (float(entry["latitude"]), float(entry["longitude"]), "nominatim")
            else:
                missing.append((city, state))

        if missing and online:
            self.stdout.write(f"Geocoding {len(missing)} cities with Nominatim (about {len(missing) * 2}s)...")
            with geocodes_path.open("a", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=GEOCODE_FIELDS)
                if fh.tell() == 0:
                    writer.writeheader()
                for city, state in missing:
                    entry = self._nominatim_city(city, state)
                    writer.writerow(entry)
                    fh.flush()
                    if entry["source"] == "nominatim":
                        coords[(city, state)] = (float(entry["latitude"]), float(entry["longitude"]), "nominatim")
        gazetteer = sum(1 for v in coords.values() if v[2] == "gazetteer")
        self.stdout.write(
            f"Cities: {gazetteer} from the Gazetteer, {len(coords) - gazetteer} from saved Nominatim results."
        )
        return coords

    @staticmethod
    def _read_geocodes(path: Path) -> dict:
        if not path.exists():
            return {}
        with path.open(newline="", encoding="utf-8") as fh:
            return {(r["city"], r["state"]): r for r in csv.DictReader(fh)}

    def _nominatim_city(self, city: str, state: str) -> dict:
        attempts = (
            {"city": city, "state": US_STATES[state], "country": "United States"},
            {"q": f"{city}, {US_STATES[state]}"},
        )
        for params in attempts:
            time.sleep(1.0)  # Nominatim usage policy: at most one request per second
            try:
                results = nominatim_search(**params)
            except UpstreamServiceError as exc:
                self.stdout.write(self.style.WARNING(f"  {city}, {state}: {exc}"))
                continue
            if results:
                lat, lon = float(results[0]["lat"]), float(results[0]["lon"])
                if in_usa(lat, lon):
                    self.stdout.write(f"  {city}, {state} -> {results[0].get('display_name', '')}")
                    return {
                        "city": city,
                        "state": state,
                        "latitude": f"{lat:.6f}",
                        "longitude": f"{lon:.6f}",
                        "source": "nominatim",
                        "matched_name": results[0].get("display_name", ""),
                    }
        self.stdout.write(self.style.WARNING(f"  {city}, {state}: not found"))
        return {"city": city, "state": state, "latitude": "", "longitude": "", "source": "not_found", "matched_name": ""}
