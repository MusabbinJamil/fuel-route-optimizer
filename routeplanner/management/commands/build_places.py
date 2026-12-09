"""Build data/us_places.csv.gz from the US Census Gazetteer places file.

The output ships with the repository, so this only needs to run to refresh
it. The Gazetteer is public domain:
https://www.census.gov/geographies/reference-files/time-series/geo/gazetteer-files.html
"""

import csv
import gzip
import io
import zipfile
from pathlib import Path

import requests
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from routeplanner.services.places import US_STATES, gazetteer_names, normalize_place_name

GAZETTEER_URL = (
    "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/{year}_Gazetteer/{year}_Gaz_place_national.zip"
)
# Active governments first, then fictitious/statistical, then inactive ones.
FUNCSTAT_ORDER = {"A": 0, "B": 0, "F": 1, "C": 1, "S": 2, "I": 3, "N": 3}


class Command(BaseCommand):
    help = "Download the Census Gazetteer places file and write data/us_places.csv.gz."

    def add_arguments(self, parser):
        parser.add_argument("--year", default="2025")
        parser.add_argument("--source", help="A local copy of the Gazetteer .zip or .txt instead of downloading.")
        parser.add_argument("--output", default=str(settings.DATA_DIR / "us_places.csv.gz"))

    def handle(self, *args, **options):
        text = self._read_source(options["source"], options["year"])
        reader = csv.DictReader(io.StringIO(text), delimiter="|")

        entries = []
        for raw in reader:
            row = {k.strip(): (v or "").strip() for k, v in raw.items()}
            if row["USPS"] not in US_STATES:
                continue  # Puerto Rico
            for alias_index, name in enumerate(gazetteer_names(row["NAME"], row["LSAD"])):
                key = normalize_place_name(name)
                if not key:
                    continue
                sort_key = (alias_index > 0, FUNCSTAT_ORDER.get(row["FUNCSTAT"], 4), -float(row["ALAND"] or 0))
                entries.append((key, row["USPS"], sort_key, name, float(row["INTPTLAT"]), float(row["INTPTLONG"])))

        entries.sort(key=lambda e: (e[0], e[1], e[2]))
        output = Path(options["output"])
        written, rank, previous = 0, 0, None
        with gzip.open(output, "wt", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(["name", "normalized_name", "state", "latitude", "longitude", "rank"])
            for key, state, _, name, lat, lon in entries:
                rank = rank + 1 if (key, state) == previous else 0
                previous = (key, state)
                writer.writerow([name, key, state, f"{lat:.6f}", f"{lon:.6f}", rank])
                written += 1
        self.stdout.write(self.style.SUCCESS(f"Wrote {written} place names to {output}"))

    def _read_source(self, source: str | None, year: str) -> str:
        if source:
            data = Path(source).read_bytes()
        else:
            url = GAZETTEER_URL.format(year=year)
            self.stdout.write(f"Downloading {url}")
            response = requests.get(url, timeout=120)
            if response.status_code != 200:
                raise CommandError(f"Download failed: HTTP {response.status_code}")
            data = response.content
        if data[:2] == b"PK":
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                member = next(n for n in archive.namelist() if n.endswith(".txt"))
                data = archive.read(member)
        return data.decode("utf-8-sig")
