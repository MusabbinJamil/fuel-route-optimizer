"""Turn a start or finish string into coordinates inside the USA.

Lookup order, cheapest first:

1. "lat,lon" coordinates: parsed directly.
2. "City, ST" or "City, State": the local Census Gazetteer table
   (~32,000 US places). No network call.
3. Anything else (street addresses, ZIP codes, landmarks): one Nominatim
   (OpenStreetMap) search, cached for 30 days. A result outside the US is
   an error, not a silent near-match.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass

import requests
from django.conf import settings
from django.core.cache import cache

from routeplanner.models import Place

from .errors import LocationNotFoundError, OutsideUSAError, UpstreamServiceError
from .http import CallCounter, session
from .places import US_STATES, normalize_place_name, split_city_state

_COORDINATES = re.compile(r"^\s*(-?\d{1,3}(?:\.\d+)?)\s*,\s*(-?\d{1,3}(?:\.\d+)?)\s*$")
_ZIP = re.compile(r"^\d{5}(?:-\d{4})?$")
_FOREIGN_COUNTRIES = {"canada", "mexico", "uk", "united kingdom", "england", "france", "germany", "india", "pakistan"}

# Rough bounding boxes (south, west, north, east) for the US states.
_US_BOXES = (
    (24.3, -125.0, 49.5, -66.8),  # contiguous states
    (51.0, -180.0, 71.6, -129.9),  # Alaska
    (18.8, -160.5, 22.4, -154.7),  # Hawaii
)


@dataclass(frozen=True)
class Location:
    query: str
    label: str
    latitude: float
    longitude: float
    source: str  # "coordinates" | "gazetteer" | "nominatim"

    def as_dict(self) -> dict:
        data = asdict(self)
        data["latitude"] = round(self.latitude, 6)
        data["longitude"] = round(self.longitude, 6)
        return data


def in_usa(lat: float, lon: float) -> bool:
    return any(s <= lat <= n and w <= lon <= e for s, w, n, e in _US_BOXES)


def geocode(query: str, calls: CallCounter, *, field: str) -> Location:
    query = query.strip()
    location = _from_coordinates(query, field) or _from_gazetteer(query) or _from_nominatim(query, calls, field)
    if not in_usa(location.latitude, location.longitude):
        raise OutsideUSAError(f"'{query}' is outside the USA.", field=field)
    return location


def _from_coordinates(query: str, field: str) -> Location | None:
    match = _COORDINATES.match(query)
    if not match:
        return None
    lat, lon = float(match.group(1)), float(match.group(2))
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise LocationNotFoundError(f"'{query}' is not a valid latitude,longitude pair.", field=field)
    return Location(query, f"{lat:.5f}, {lon:.5f}", lat, lon, "coordinates")


def _from_gazetteer(query: str) -> Location | None:
    parts = split_city_state(query)
    if parts is None:
        return None
    city, state = parts
    place = (
        Place.objects.filter(normalized_name=normalize_place_name(city), state=state)
        .order_by("rank")
        .only("name", "state", "latitude", "longitude")
        .first()
    )
    if place is None:
        return None
    return Location(query, f"{place.name}, {place.state}", place.latitude, place.longitude, "gazetteer")


def _from_nominatim(query: str, calls: CallCounter, field: str) -> Location:
    """Free text: a US ZIP code, an address, a landmark.

    A US-only search would turn "Toronto, ON" into Toronto Court in
    Indianapolis, and a bare worldwide search can rank another country's
    "90210" first. So: ZIP codes get a postcode search in the US, an explicit
    foreign region is refused, and anything else takes the best US match among
    the top worldwide results.
    """
    if _names_foreign_region(query):
        raise OutsideUSAError(f"'{query}' is outside the USA.", field=field)

    key = "geocode:v3:" + hashlib.sha1(query.lower().encode()).hexdigest()
    hit = cache.get(key)
    if hit is None:
        if _ZIP.match(query):
            results = nominatim_search(calls, postalcode=query[:5], addressdetails=1)
        else:
            results = nominatim_search(calls, us_only=False, q=query, addressdetails=1, limit=5)
        us = [r for r in results if (r.get("address") or {}).get("country_code") == "us"]
        if us:
            top = us[0]
            hit = {"label": top.get("display_name", query), "latitude": float(top["lat"]), "longitude": float(top["lon"])}
        elif results:
            hit = {"outside": results[0].get("display_name", query)}
        else:
            hit = {}
        cache.set(key, hit, settings.ROUTE_PLANNER["GEOCODE_CACHE_SECONDS"])

    if not hit:
        raise LocationNotFoundError(f"Could not find '{query}'.", field=field)
    if "outside" in hit:
        raise OutsideUSAError(f"'{query}' was found at {hit['outside']}, which is outside the USA.", field=field)
    return Location(query, hit["label"], hit["latitude"], hit["longitude"], "nominatim")


def _names_foreign_region(query: str) -> bool:
    """True for "Toronto, ON" or "Monterrey, Mexico": a trailing region that is not a US state."""
    parts = [p.strip() for p in query.split(",") if p.strip()]
    if len(parts) < 2:
        return False
    last = parts[-1].rstrip(".")
    if last.lower() in _FOREIGN_COUNTRIES:
        return True
    return len(last) == 2 and last.isalpha() and last.upper() not in US_STATES and last.upper() != "US"


def nominatim_search(calls: CallCounter | None = None, *, us_only: bool = True, **params) -> list[dict]:
    """One Nominatim /search call (restricted to the US unless us_only=False)."""
    config = settings.ROUTE_PLANNER
    params = {"format": "jsonv2", "limit": 1, **params}
    if us_only:
        params["countrycodes"] = "us"
    if calls is not None:
        calls.record("nominatim")
    try:
        response = session().get(
            f"{config['NOMINATIM_BASE_URL']}/search", params=params, timeout=config["HTTP_TIMEOUT_SECONDS"]
        )
        response.raise_for_status()
        return response.json()
    except (requests.RequestException, ValueError) as exc:
        raise UpstreamServiceError(f"Geocoding service unavailable: {exc}") from exc
