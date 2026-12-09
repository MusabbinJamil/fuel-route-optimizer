"""In-memory index of fuel stations and the along-route search.

The ~6,700 US stations are read from the database once per process and kept
as numpy arrays. Finding the stations near a route is a KD-tree query, so it
costs milliseconds whatever the route length.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

import numpy as np
from scipy.spatial import cKDTree

from . import geo


@dataclass(frozen=True)
class StationIndex:
    ids: np.ndarray  # FuelStation primary keys
    latitude: np.ndarray
    longitude: np.ndarray
    price: np.ndarray
    xyz: np.ndarray  # unit-sphere vectors for KD-tree queries

    def __len__(self) -> int:
        return len(self.ids)

    @classmethod
    def from_rows(cls, rows) -> "StationIndex":
        """Build from (id, latitude, longitude, price) tuples."""
        data = np.array(list(rows), dtype=float).reshape(-1, 4)
        lat, lon = data[:, 1], data[:, 2]
        return cls(
            ids=data[:, 0].astype(np.int64),
            latitude=lat,
            longitude=lon,
            price=data[:, 3],
            xyz=geo.to_unit_vectors(lat, lon),
        )


@dataclass(frozen=True)
class Candidates:
    """Stations within the corridor, as positions into the StationIndex."""

    index: np.ndarray
    along_miles: np.ndarray
    off_route_miles: np.ndarray

    def __len__(self) -> int:
        return len(self.index)


_index: StationIndex | None = None
_lock = threading.Lock()


def get_station_index() -> StationIndex:
    global _index
    if _index is None:
        with _lock:
            if _index is None:
                from routeplanner.models import FuelStation

                rows = FuelStation.objects.values_list("id", "latitude", "longitude", "retail_price")
                _index = StationIndex.from_rows((pk, lat, lon, float(price)) for pk, lat, lon, price in rows)
    return _index


def reset_station_index() -> None:
    """Drop the cached index (after reloading stations, and in tests)."""
    global _index
    with _lock:
        _index = None


def stations_near_route(
    index: StationIndex,
    route: np.ndarray,
    route_along: np.ndarray,
    corridor_miles: float,
) -> Candidates:
    """Stations within ``corridor_miles`` of the route.

    ``route`` holds evenly spaced (lat, lon) points along the road and
    ``route_along`` the distance in miles of each from the start. Each
    station's position along the route is that of its nearest route point.
    """
    empty = Candidates(np.empty(0, np.int64), np.empty(0), np.empty(0))
    if len(index) == 0 or len(route) == 0:
        return empty

    # Cheap bounding-box filter before the tree query.
    pad_lat = corridor_miles / 69.0
    pad_lon = pad_lat / max(np.cos(np.radians(np.abs(route[:, 0]).max())), 0.2)
    in_box = (
        (index.latitude >= route[:, 0].min() - pad_lat)
        & (index.latitude <= route[:, 0].max() + pad_lat)
        & (index.longitude >= route[:, 1].min() - pad_lon)
        & (index.longitude <= route[:, 1].max() + pad_lon)
    )
    boxed = np.flatnonzero(in_box)
    if boxed.size == 0:
        return empty

    tree = cKDTree(geo.to_unit_vectors(route[:, 0], route[:, 1]))
    chord, nearest = tree.query(index.xyz[boxed], distance_upper_bound=geo.miles_to_chord(corridor_miles))
    hit = np.isfinite(chord)
    return Candidates(
        index=boxed[hit],
        along_miles=route_along[nearest[hit]],
        off_route_miles=geo.chord_to_miles(chord[hit]),
    )
