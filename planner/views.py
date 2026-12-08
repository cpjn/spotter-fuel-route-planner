import json

from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .algorithms import NoFeasibleFuelPlan
from .providers import (
    ExternalProviderError,
    LocationNotFound,
    RouteNotFound,
)
from .services import RoutePlanningService
from .stations import FuelDataError


def _error(message, code, status, external_api_calls=0):
    return JsonResponse(
        {
            "error": {
                "code": code,
                "message": message,
            },
            "external_api_calls": external_api_calls,
        },
        status=status,
    )


def _read_location(body, key):
    value = body.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a non-empty location string.")
    value = value.strip()
    if len(value) > 250:
        raise ValueError(f"{key} must be 250 characters or fewer.")
    return value


@csrf_exempt
@require_POST
def route_plan(request):
    if request.content_type != "application/json":
        return _error(
            "Content-Type must be application/json.",
            "unsupported_media_type",
            415,
        )
    content_length = request.META.get("CONTENT_LENGTH")
    if content_length:
        try:
            if int(content_length) > settings.MAX_REQUEST_BODY_BYTES:
                return _error(
                    "Request body exceeds the allowed size.",
                    "request_too_large",
                    413,
                )
        except ValueError:
            return _error("Invalid Content-Length header.", "invalid_request", 400)
    request_body = request.body
    if len(request_body) > settings.MAX_REQUEST_BODY_BYTES:
        return _error(
            "Request body exceeds the allowed size.",
            "request_too_large",
            413,
        )
    try:
        body = json.loads(request_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _error("Request body must be valid JSON.", "invalid_json", 400)
    if not isinstance(body, dict):
        return _error("JSON body must be an object.", "invalid_request", 400)
    try:
        start = _read_location(body, "start")
        finish = _read_location(body, "finish")
    except ValueError as error:
        return _error(str(error), "invalid_request", 400)

    service = RoutePlanningService()
    try:
        result = service.plan(start, finish)
    except LocationNotFound as error:
        return _error(str(error), "location_not_found", 422, service.external_api_calls)
    except RouteNotFound as error:
        return _error(str(error), "route_not_found", 422, service.external_api_calls)
    except NoFeasibleFuelPlan as error:
        return _error(
            str(error),
            "no_feasible_fuel_plan",
            422,
            service.external_api_calls,
        )
    except FuelDataError as error:
        return _error(
            str(error),
            "fuel_data_unavailable",
            503,
            service.external_api_calls,
        )
    except ExternalProviderError as error:
        return _error(
            str(error),
            "mapping_provider_error",
            502,
            service.external_api_calls,
        )
    return JsonResponse(result)
