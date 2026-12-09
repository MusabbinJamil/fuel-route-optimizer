"""A shared HTTP session and a per-request counter of external API calls."""

from __future__ import annotations

import threading
from collections import Counter

import requests
from django.conf import settings
from requests.adapters import HTTPAdapter

_session: requests.Session | None = None
_lock = threading.Lock()


def session() -> requests.Session:
    """One keep-alive session for the whole process.

    Opening a TLS connection to the public OSRM server costs more than the
    route computation itself (~0.6 s of a ~0.85 s cold call), so connections
    are pooled and reused across requests and threads (urllib3's pool is
    thread-safe).
    """
    global _session
    if _session is None:
        with _lock:
            if _session is None:
                s = requests.Session()
                s.headers["User-Agent"] = settings.ROUTE_PLANNER["HTTP_USER_AGENT"]
                s.mount("https://", HTTPAdapter(pool_connections=4, pool_maxsize=16))
                _session = s
    return _session


class CallCounter(Counter):
    """Counts calls to each external service while serving one request."""

    def record(self, service: str) -> None:
        self[service] += 1

    def as_dict(self) -> dict[str, int]:
        return {"routing": self.get("osrm", 0), "geocoding": self.get("nominatim", 0)}
