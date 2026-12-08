import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent
DEBUG = os.environ.get("DEBUG", "false").lower() == "true"
SECRET_KEY = os.environ.get("SECRET_KEY", "")
if not SECRET_KEY:
    if not DEBUG:
        raise ImproperlyConfigured("SECRET_KEY must be configured when DEBUG is false.")
    SECRET_KEY = "development-only-not-for-deployment"

ALLOWED_HOSTS = [
    host.strip()
    for host in os.environ.get("ALLOWED_HOSTS", "127.0.0.1,localhost,testserver").split(
        ","
    )
    if host.strip()
]

INSTALLED_APPS = ["planner"]
MIDDLEWARE = ["django.middleware.common.CommonMiddleware"]
ROOT_URLCONF = "config.urls"
TEMPLATES = []
WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
    }
}

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "route-planner-cache",
    }
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True
TIME_ZONE = "UTC"
LANGUAGE_CODE = "en-us"

FUEL_PRICE_CSV = Path(
    os.environ.get(
        "FUEL_PRICE_CSV",
        BASE_DIR / "fuel-prices-for-be-assessment.csv",
    )
)
CITY_COORDINATES_CSV = Path(
    os.environ.get(
        "CITY_COORDINATES_CSV",
        BASE_DIR / "data" / "city_coordinates.csv",
    )
)

GEOCODER_URL = os.environ.get(
    "GEOCODER_URL", "https://nominatim.openstreetmap.org/search"
)
GEOCODER_USER_AGENT = os.environ.get(
    "GEOCODER_USER_AGENT", "SpotterFuelRoutePlanner/1.0"
)
ROUTER_URL = os.environ.get("ROUTER_URL", "https://router.project-osrm.org")
ROUTER_USER_AGENT = os.environ.get("ROUTER_USER_AGENT", "SpotterFuelRoutePlanner/1.0")
MAP_API_TIMEOUT_SECONDS = 8
FUEL_STATION_ROUTE_CORRIDOR_MILES = 25.0
MAX_REQUEST_BODY_BYTES = 16 * 1024
