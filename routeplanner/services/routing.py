"""Driving route from OSRM's free public server: one call per new route.

The response's full-resolution geometry is cached, so the same trip never
calls OSRM twice (the map page reuses it as well).
"""

from __future__ import annotations

from dataclasses import dataclass

import requests
from django.conf import settings
from django.core.cache import cache

from .errors import RouteNotFoundError, UpstreamServiceError
from .geocoding import Location
from .http import CallCounter, session

METERS_PER_MILE = 1609.344


@dataclass(frozen=True)
class Route:
    distance_miles: float
    duration_seconds: float
    polyline6: str  # full-resolution geometry, encoded with precision 6


def coordinate_key(location: Location) -> str:
    return f"{location.longitude:.5f},{location.latitude:.5f}"


def fetch_route(start: Location, finish: Location, calls: CallCounter) -> Route:
    config = settings.ROUTE_PLANNER
    coords = f"{coordinate_key(start)};{coordinate_key(finish)}"
    cache_key = f"route:v1:{coords}"
    cached = cache.get(cache_key)
    if cached is not None:
        return Route(**cached)

    calls.record("osrm")
    try:
        response = session().get(
            f"{config['OSRM_BASE_URL']}/route/v1/driving/{coords}",
            params={"overview": "full", "geometries": "polyline6", "steps": "false", "alternatives": "false"},
            timeout=config["HTTP_TIMEOUT_SECONDS"],
        )
        payload = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise UpstreamServiceError(f"Routing service unavailable: {exc}") from exc

    code = payload.get("code")
    if code in {"NoRoute", "NoSegment"}:
        raise RouteNotFoundError("No drivable route between these locations.")
    if code != "Ok" or not payload.get("routes"):
        raise UpstreamServiceError(f"Routing service error: {payload.get('message') or code or response.status_code}")

    best = payload["routes"][0]
    route = Route(
        distance_miles=best["distance"] / METERS_PER_MILE,
        duration_seconds=best["duration"],
        polyline6=best["geometry"],
    )
    cache.set(cache_key, route.__dict__, config["ROUTE_CACHE_SECONDS"])
    return route
