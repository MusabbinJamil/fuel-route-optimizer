"""
Django settings for the fuel route optimizer.

Everything that differs between environments is read from environment
variables, with defaults that work for local development.
"""

import os
import sys
from pathlib import Path

from django.core.management.utils import get_random_secret_key

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"


def env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY") or get_random_secret_key()
DEBUG = env_bool("DJANGO_DEBUG", True)
ALLOWED_HOSTS = [h for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "routeplanner",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": os.environ.get("SQLITE_PATH", BASE_DIR / "db.sqlite3"),
    }
}

# Geocoding and routing results are cached, so a repeated request never
# reaches the free APIs again. The file cache is shared by every worker
# process and survives restarts. A multi-host deployment would swap in
# django.core.cache.backends.redis.RedisCache.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.filebased.FileBasedCache",
        "LOCATION": os.environ.get("CACHE_DIR", BASE_DIR / ".cache"),
        "TIMEOUT": 60 * 60 * 24,
        "OPTIONS": {"MAX_ENTRIES": 5000},
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"

MAILERS = {
    "default": {
        "BACKEND": "django.core.mail.backends.console.EmailBackend",
    },
}

REST_FRAMEWORK = {
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
        "rest_framework.renderers.BrowsableAPIRenderer",
    ],
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_PERMISSION_CLASSES": [],
    "UNAUTHENTICATED_USER": None,
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "loggers": {"routeplanner": {"handlers": ["console"], "level": os.environ.get("LOG_LEVEL", "WARNING" if "test" in sys.argv else "INFO")}},
}

# --- Route planner -----------------------------------------------------------

ROUTE_PLANNER = {
    # Vehicle model from the assignment.
    "VEHICLE_RANGE_MILES": 500.0,
    "VEHICLE_MPG": 10.0,
    # A station is a candidate when it lies within this many miles of the
    # route. If no plan is possible (a gap longer than the vehicle's range),
    # the next, wider corridor is tried.
    "CORRIDOR_MILES": (10.0, 25.0, 50.0),
    # Fixed cost in dollars charged per fuel stop when choosing stops (the
    # driver's time), on top of the fuel for the detour to an off-route
    # station. 0 counts only that detour fuel. Callers can override it per
    # request with ?stop_penalty=.
    "STOP_PENALTY_USD": 15.0,
    # Free, keyless services. Both can be swapped for self-hosted instances.
    "OSRM_BASE_URL": os.environ.get("OSRM_BASE_URL", "https://router.project-osrm.org"),
    "NOMINATIM_BASE_URL": os.environ.get("NOMINATIM_BASE_URL", "https://nominatim.openstreetmap.org"),
    # Nominatim's usage policy asks every client to identify itself.
    "HTTP_USER_AGENT": os.environ.get("HTTP_USER_AGENT", "fuel-route-optimizer/1.0 (Django assessment project)"),
    "HTTP_TIMEOUT_SECONDS": 20,
    "ROUTE_CACHE_SECONDS": 60 * 60 * 24,
    "GEOCODE_CACHE_SECONDS": 60 * 60 * 24 * 30,
    # Points kept in the route geometry returned to clients (the full
    # geometry is still used for the station search).
    "RESPONSE_GEOMETRY_TOLERANCE_MILES": 0.15,
}
