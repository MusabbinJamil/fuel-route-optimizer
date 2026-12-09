"""Vectorised geometry helpers (numpy only).

Points are numpy arrays of shape (n, 2) holding (latitude, longitude) in
degrees. Distances are in statute miles.
"""

from __future__ import annotations

import numpy as np

EARTH_RADIUS_MILES = 3958.7613


def haversine_miles(lat1, lon1, lat2, lon2):
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    a = np.sin((lat2 - lat1) / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    return 2 * EARTH_RADIUS_MILES * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))


def segment_lengths(points: np.ndarray) -> np.ndarray:
    return haversine_miles(points[:-1, 0], points[:-1, 1], points[1:, 0], points[1:, 1])


def cumulative_miles(points: np.ndarray) -> np.ndarray:
    return np.concatenate(([0.0], np.cumsum(segment_lengths(points))))


def to_unit_vectors(lat, lon) -> np.ndarray:
    """Map lat/lon onto the unit sphere so a KD-tree can search by distance."""
    lat, lon = np.radians(lat), np.radians(lon)
    cos_lat = np.cos(lat)
    return np.column_stack((cos_lat * np.cos(lon), cos_lat * np.sin(lon), np.sin(lat)))


def miles_to_chord(miles: float) -> float:
    """Straight-line (chord) length on the unit sphere for a surface distance."""
    return 2.0 * np.sin(miles / (2.0 * EARTH_RADIUS_MILES))


def chord_to_miles(chord):
    return 2.0 * EARTH_RADIUS_MILES * np.arcsin(np.clip(chord / 2.0, 0.0, 1.0))


def decode_polyline(encoded: str, precision: int = 6) -> np.ndarray:
    """Decode a Google encoded polyline without a Python-level loop.

    OSRM returns a coast-to-coast route as ~160 KB of polyline text. Each
    coordinate delta is a zig-zag varint written in 5-bit chunks; a chunk
    without the 0x20 continuation bit ends a value. Working on the whole
    byte array at once keeps decoding to a few milliseconds.
    """
    if not encoded:
        return np.empty((0, 2))
    chunks = np.frombuffer(encoded.encode("ascii"), dtype=np.uint8).astype(np.int64) - 63
    is_last = (chunks & 0x20) == 0
    value_index = np.concatenate(([0], np.cumsum(is_last)[:-1]))
    value_starts = np.flatnonzero(np.concatenate(([True], is_last[:-1])))
    shift = 5 * (np.arange(chunks.size) - value_starts[value_index])
    # Each value fits in well under 2**53, so float64 sums are exact.
    values = np.bincount(value_index, weights=(chunks & 0x1F) << shift).astype(np.int64)
    deltas = np.where(values & 1, ~(values >> 1), values >> 1)
    coords = np.cumsum(deltas.reshape(-1, 2), axis=0) / 10.0**precision
    return coords


def encode_polyline(points, precision: int = 6) -> str:
    """Encode (lat, lon) pairs as a polyline (used by tests and fixtures)."""
    factor = 10**precision
    out: list[str] = []
    prev_lat = prev_lon = 0
    for lat, lon in points:
        ilat, ilon = round(lat * factor), round(lon * factor)
        for delta in (ilat - prev_lat, ilon - prev_lon):
            value = ~(delta << 1) if delta < 0 else delta << 1
            while value >= 0x20:
                out.append(chr((0x20 | (value & 0x1F)) + 63))
                value >>= 5
            out.append(chr(value + 63))
        prev_lat, prev_lon = ilat, ilon
    return "".join(out)


def resample(points: np.ndarray, step_miles: float) -> tuple[np.ndarray, np.ndarray]:
    """Points every ``step_miles`` along a polyline, and their distance from the start.

    Road geometry is uneven: dense in cities, with vertices miles apart on
    straight interstates. Even spacing gives the nearest-point search a
    bounded error (half a step) from far fewer points.
    """
    along = cumulative_miles(points)
    if len(points) < 2 or along[-1] == 0:
        return points[:1], along[:1]
    targets = np.append(np.arange(0.0, along[-1], step_miles), along[-1])
    lat = np.interp(targets, along, points[:, 0])
    lon = np.interp(targets, along, points[:, 1])
    return np.column_stack((lat, lon)), targets


def simplify(points: np.ndarray, tolerance_miles: float) -> np.ndarray:
    """Ramer-Douglas-Peucker simplification, for a lighter response payload.

    A coast-to-coast route of ~35,000 points comes down to ~1,000 at a
    0.15 mile tolerance, which still looks exact on a map.
    """
    if len(points) < 3:
        return points
    # Points that share a tolerance-sized grid cell with their predecessor
    # add nothing visible; dropping them first shrinks the arrays RDP scans.
    cells = np.floor(points / (tolerance_miles / 69.09)).astype(np.int64)
    distinct = np.ones(len(points), dtype=bool)
    distinct[1:] = np.any(cells[1:] != cells[:-1], axis=1)
    distinct[-1] = True
    points = points[distinct]
    n = len(points)
    if n < 3:
        return points

    # Local planar projection in miles (sinusoidal); fine for a display tolerance.
    y = points[:, 0] * 69.09
    x = points[:, 1] * 69.09 * np.cos(np.radians(points[:, 0]))
    keep = np.zeros(n, dtype=bool)
    keep[[0, -1]] = True
    stack = [(0, n - 1)]
    while stack:
        a, b = stack.pop()
        if b - a < 2:
            continue
        dx, dy = x[b] - x[a], y[b] - y[a]
        px, py = x[a + 1 : b] - x[a], y[a + 1 : b] - y[a]
        norm = float(np.hypot(dx, dy))
        # Distance to the line a-b is |cross| / norm; compare without dividing.
        offset = np.abs(px * dy - py * dx) if norm > 0 else np.hypot(px, py)
        i = int(offset.argmax())
        if offset[i] > tolerance_miles * (norm if norm > 0 else 1.0):
            split = a + 1 + i
            keep[split] = True
            stack.append((a, split))
            stack.append((split, b))
    return points[keep]
