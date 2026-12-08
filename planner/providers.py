import hashlib
import json
import math
import threading
import time
import weakref
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.conf import settings
from django.core.cache import cache

_CACHE_MISS = object()
_NOMINATIM_LOCK = threading.Lock()
_NOMINATIM_REQUEST_LOCK = threading.Lock()
_LAST_NOMINATIM_REQUEST = 0.0
_ROUTE_KEY_LOCKS = weakref.WeakValueDictionary()
_ROUTE_KEY_LOCKS_GUARD = threading.Lock()


class _RouteKeyLock:
    __slots__ = ("__weakref__", "lock")

    def __init__(self):
        self.lock = threading.Lock()


def _route_key_lock(cache_key):
    with _ROUTE_KEY_LOCKS_GUARD:
        lock = _ROUTE_KEY_LOCKS.get(cache_key)
        if lock is None:
            lock = _RouteKeyLock()
            _ROUTE_KEY_LOCKS[cache_key] = lock
        return lock


class ExternalProviderError(Exception):
    pass


class LocationNotFound(Exception):
    pass


class RouteNotFound(Exception):
    pass


@dataclass(frozen=True)
class GeoLocation:
    latitude: float
    longitude: float
    display_name: str


@dataclass(frozen=True)
class RouteData:
    distance_miles: float
    geometry: dict


def _nominatim_rate_limit():
    global _LAST_NOMINATIM_REQUEST

    with _NOMINATIM_LOCK:
        elapsed = time.monotonic() - _LAST_NOMINATIM_REQUEST
        if elapsed < 1.0:
            time.sleep(1.0 - elapsed)
        _LAST_NOMINATIM_REQUEST = time.monotonic()


class MapProvider:
    def __init__(self):
        self.external_api_calls = 0
        self.external_api_latency_ms = 0.0
        self.cache_hits = 0
        self.cache_misses = 0

    def _get_json(self, url, user_agent):
        request = Request(
            url,
            headers={
                "Accept": "application/json",
                "User-Agent": user_agent,
            },
        )
        self.external_api_calls += 1
        request_started = time.perf_counter()
        try:
            with urlopen(request, timeout=settings.MAP_API_TIMEOUT_SECONDS) as response:
                body = response.read().decode("utf-8")
        except HTTPError as error:
            raise ExternalProviderError(
                "An external mapping service returned an HTTP error."
            ) from error
        except (URLError, TimeoutError, OSError, UnicodeDecodeError) as error:
            raise ExternalProviderError(
                "An external mapping service could not be reached."
            ) from error
        finally:
            self.external_api_latency_ms += (
                time.perf_counter() - request_started
            ) * 1000

        try:
            return json.loads(body)
        except json.JSONDecodeError as error:
            raise ExternalProviderError(
                "An external mapping service returned invalid JSON."
            ) from error

    def geocode(self, query):
        with _NOMINATIM_REQUEST_LOCK:
            return self._geocode_serialized(query)

    def _geocode_serialized(self, query):
        cache_key = (
            "geocode:v2:"
            + hashlib.sha256(
                (
                    f"{settings.GEOCODER_URL}|us|jsonv2|{query.casefold().strip()}"
                ).encode()
            ).hexdigest()
        )
        cached = cache.get(cache_key, _CACHE_MISS)
        if cached is not _CACHE_MISS:
            self.cache_hits += 1
            return GeoLocation(**cached)
        self.cache_misses += 1

        _nominatim_rate_limit()
        parameters = urlencode(
            {
                "q": query,
                "format": "jsonv2",
                "limit": 1,
                "addressdetails": 1,
                "countrycodes": "us",
            }
        )
        url = f"{settings.GEOCODER_URL}?{parameters}"
        results = self._get_json(url, settings.GEOCODER_USER_AGENT)
        if not isinstance(results, list) or not results:
            raise LocationNotFound(f"Could not find a U.S. location for {query!r}.")

        result = results[0]
        if not isinstance(result, dict):
            raise ExternalProviderError("The geocoder returned an unexpected response.")
        address = result.get("address")
        if not isinstance(address, dict) or address.get("country_code") != "us":
            raise LocationNotFound(
                f"The location {query!r} could not be verified as being in the U.S."
            )
        try:
            latitude = float(result["lat"])
            longitude = float(result["lon"])
        except (KeyError, TypeError, ValueError) as error:
            raise ExternalProviderError(
                "The geocoder returned invalid coordinates."
            ) from error
        if (
            not math.isfinite(latitude)
            or not math.isfinite(longitude)
            or not -90 <= latitude <= 90
            or not -180 <= longitude <= 180
        ):
            raise ExternalProviderError("The geocoder returned invalid coordinates.")

        location = GeoLocation(
            latitude=latitude,
            longitude=longitude,
            display_name=str(result.get("display_name", query)),
        )
        cache.set(cache_key, location.__dict__, 86400)
        return location

    def route(self, start, finish):
        coordinate_key = (
            f"{start.longitude:.5f},{start.latitude:.5f};"
            f"{finish.longitude:.5f},{finish.latitude:.5f}"
        )
        cache_key = (
            "route:v2:"
            + hashlib.sha256(
                (
                    f"{settings.ROUTER_URL.rstrip('/')}|driving|"
                    f"{coordinate_key}|simplified|geojson"
                ).encode("ascii")
            ).hexdigest()
        )
        cached = cache.get(cache_key, _CACHE_MISS)
        if cached is not _CACHE_MISS:
            self.cache_hits += 1
            return RouteData(**cached)

        key_lock = _route_key_lock(cache_key)
        with key_lock.lock:
            cached = cache.get(cache_key, _CACHE_MISS)
            if cached is not _CACHE_MISS:
                self.cache_hits += 1
                return RouteData(**cached)
            self.cache_misses += 1

            base_url = settings.ROUTER_URL.rstrip("/")
            url = (
                f"{base_url}/route/v1/driving/{coordinate_key}"
                "?overview=simplified&geometries=geojson&steps=false"
            )
            result = self._get_json(url, settings.ROUTER_USER_AGENT)
            if not isinstance(result, dict) or result.get("code") != "Ok":
                raise RouteNotFound("The routing service could not find a route.")
            routes = result.get("routes")
            if not isinstance(routes, list) or not routes:
                raise RouteNotFound("The routing service returned no route.")
            route = routes[0]
            if not isinstance(route, dict):
                raise ExternalProviderError(
                    "The routing service returned an unexpected route."
                )
            geometry = route.get("geometry")
            coordinates = (
                geometry.get("coordinates") if isinstance(geometry, dict) else None
            )
            distance_meters = route.get("distance")
            if (
                not isinstance(geometry, dict)
                or geometry.get("type") != "LineString"
                or not isinstance(coordinates, list)
                or len(coordinates) < 2
                or not isinstance(distance_meters, (int, float))
                or not math.isfinite(distance_meters)
                or distance_meters <= 0
            ):
                raise ExternalProviderError(
                    "The routing service returned an invalid route."
                )
            for coordinate in coordinates:
                if (
                    not isinstance(coordinate, list)
                    or len(coordinate) < 2
                    or not all(
                        isinstance(value, (int, float)) and math.isfinite(value)
                        for value in coordinate[:2]
                    )
                    or not -180 <= coordinate[0] <= 180
                    or not -90 <= coordinate[1] <= 90
                ):
                    raise ExternalProviderError(
                        "The routing service returned invalid route coordinates."
                    )

            route_data = RouteData(
                distance_miles=distance_meters / 1609.344,
                geometry=geometry,
            )
            cache.set(
                cache_key,
                {
                    "distance_miles": route_data.distance_miles,
                    "geometry": route_data.geometry,
                },
                900,
            )
            return route_data
