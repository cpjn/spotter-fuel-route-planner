import argparse
import json
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from threading import Lock
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
os.environ.setdefault("DEBUG", "true")
os.environ.setdefault("SECRET_KEY", "benchmark-only-secret")

import django

django.setup()

from django.core.cache import cache
from django.test import Client

from planner.algorithms import FuelStation
from planner.providers import ExternalProviderError
from planner.services import RoutePlanningService
from planner.stations import StationDataset


class FakeResponse:
    def __init__(self, value):
        self.value = value

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        del _args

    def read(self):
        return json.dumps(self.value).encode("utf-8")


class MockMappingHttp:
    def __init__(self, latency_ms):
        self.latency_seconds = latency_ms / 1000
        self.calls = 0
        self.lock = Lock()

    def __call__(self, request, timeout):
        del timeout
        with self.lock:
            self.calls += 1
        if self.latency_seconds:
            time.sleep(self.latency_seconds)

        parsed = urlparse(request.full_url)
        if "/search" in parsed.path:
            query = parse_qs(parsed.query).get("q", [""])[0]
            longitude = -100 if query == "Benchmark Start" else -90
            return FakeResponse(
                [
                    {
                        "lat": "30",
                        "lon": str(longitude),
                        "display_name": query,
                        "address": {"country_code": "us"},
                    }
                ]
            )
        return FakeResponse(
            {
                "code": "Ok",
                "routes": [
                    {
                        "distance": 1_609_344,
                        "geometry": {
                            "type": "LineString",
                            "coordinates": [[-100, 30], [-90, 30]],
                        },
                    }
                ],
            }
        )


def build_candidates(count):
    candidates = []
    for index in range(count):
        fraction = (index + 1) / (count + 1)
        candidates.append(
            FuelStation(
                station_id=f"synthetic-{index}",
                name=f"Synthetic candidate {index}",
                address="Synthetic benchmark location",
                city="Synthetic City",
                state="TX",
                price_per_gallon=Decimal(f"{2 + (index % 10) / 10:.2f}"),
                latitude=30.0,
                longitude=-100.0 + fraction * 10.0,
                route_position_miles=0.0,
                off_route_distance_miles=0.0,
            )
        )
    return StationDataset(
        stations=tuple(candidates),
        unmapped_city_count=0,
        source_row_count=count,
    )


def run_service():
    return RoutePlanningService().plan("Benchmark Start", "Benchmark Finish")


def run_concurrent_requests(count, workers):
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [executor.submit(run_service) for _ in range(count)]
        return [future.result() for future in futures]


def summarize(values):
    ordered = sorted(values)
    return {
        "runs": len(ordered),
        "median_ms": round(statistics.median(ordered), 3),
        "p95_ms": round(ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))], 3),
        "min_ms": round(ordered[0], 3),
        "max_ms": round(ordered[-1], 3),
    }


def main():
    parser = argparse.ArgumentParser(
        description=(
            "Benchmark the service with synthetic stations and mocked map HTTP. "
            "No public API is called."
        )
    )
    parser.add_argument("--iterations", type=int, default=5)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument(
        "--candidate-counts",
        type=int,
        nargs="+",
        default=[1000, 10000],
    )
    parser.add_argument("--mock-latency-ms", type=float, default=5.0)
    args = parser.parse_args()
    if (
        args.iterations < 1
        or args.workers < 1
        or any(n < 1 for n in args.candidate_counts)
    ):
        parser.error("iterations, workers, and candidate counts must be positive.")

    results = {
        "environment": {
            "python": sys.version.split()[0],
            "django": django.get_version(),
            "mock_external_latency_ms_per_call": args.mock_latency_ms,
            "candidate_counts_are_synthetic": True,
            "public_apis_called": False,
        }
    }

    dataset = build_candidates(max(args.candidate_counts))
    mapping_http = MockMappingHttp(args.mock_latency_ms)
    cache.clear()
    with (
        patch("planner.providers.urlopen", mapping_http),
        patch("planner.providers._nominatim_rate_limit"),
        patch("planner.services.load_station_dataset", return_value=dataset),
    ):
        start = time.perf_counter()
        cold_result = run_service()
        cold_elapsed = (time.perf_counter() - start) * 1000
        calls_after_cold = mapping_http.calls

        start = time.perf_counter()
        cached_result = run_service()
        cached_elapsed = (time.perf_counter() - start) * 1000
        calls_after_cached = mapping_http.calls

        cache.clear()
        mapping_http.calls = 0
        concurrent_started = time.perf_counter()
        concurrent_results = run_concurrent_requests(args.workers, args.workers)
        concurrent_elapsed = (time.perf_counter() - concurrent_started) * 1000
        calls_after_concurrent = mapping_http.calls

        concurrency_measurements = []
        for _ in range(args.iterations):
            cache.clear()
            started = time.perf_counter()
            run_concurrent_requests(args.workers, args.workers)
            concurrency_measurements.append((time.perf_counter() - started) * 1000)

        large_dataset_results = {}
        for candidate_count in args.candidate_counts:
            large_dataset = build_candidates(candidate_count)
            samples = []
            for _ in range(args.iterations):
                cache.clear()
                with patch(
                    "planner.services.load_station_dataset",
                    return_value=large_dataset,
                ):
                    started = time.perf_counter()
                    run_service()
                    samples.append((time.perf_counter() - started) * 1000)
            large_dataset_results[str(candidate_count)] = summarize(samples)

    class FailingService:
        external_api_calls = 1

        def plan(self, start, finish):
            del start, finish
            raise ExternalProviderError("Synthetic provider failure.")

    cache.clear()
    client = Client()
    failure_samples = []
    failure_status = None
    with patch("planner.views.RoutePlanningService", FailingService):
        for _ in range(args.iterations):
            started = time.perf_counter()
            response = client.post(
                "/api/route-plan/",
                data=json.dumps(
                    {"start": "Benchmark Start", "finish": "Benchmark Finish"}
                ),
                content_type="application/json",
            )
            failure_samples.append((time.perf_counter() - started) * 1000)
            failure_status = response.status_code

    results["mocked_external_cold_request"] = {
        "elapsed_ms": round(cold_elapsed, 3),
        "external_calls": calls_after_cold,
        "reported_external_calls": cold_result["external_api_calls"],
        "service_metrics": cold_result["performance"],
    }
    results["mocked_external_cached_request"] = {
        "elapsed_ms": round(cached_elapsed, 3),
        "external_calls": calls_after_cached - calls_after_cold,
        "reported_external_calls": cached_result["external_api_calls"],
        "service_metrics": cached_result["performance"],
    }
    results["concurrent_cold_requests"] = {
        "requests": args.workers,
        "workers": args.workers,
        "elapsed_ms": round(concurrent_elapsed, 3),
        "external_calls": calls_after_concurrent,
        "individual_reported_calls": [
            result["external_api_calls"] for result in concurrent_results
        ],
        "elapsed_samples": summarize(concurrency_measurements),
    }
    results["synthetic_large_candidate_datasets"] = large_dataset_results
    results["mocked_external_failure"] = {
        "http_status": failure_status,
        "elapsed": summarize(failure_samples),
    }
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
