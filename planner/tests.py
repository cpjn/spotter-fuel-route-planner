import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings

from .algorithms import (
    TANK_CAPACITY_GALLONS,
    FuelStation,
    NoFeasibleFuelPlan,
    optimize_refueling_plan,
)
from .locations import US_STATE_CODES
from .providers import (
    ExternalProviderError,
    GeoLocation,
    LocationNotFound,
    MapProvider,
    RouteData,
)
from .services import RoutePlanningService
from .stations import StationDataset, load_station_dataset


def station(station_id, position, price):
    return FuelStation(
        station_id=str(station_id),
        name=f"Station {station_id}",
        address="Highway exit",
        city="Test City",
        state="TX",
        price_per_gallon=Decimal(str(price)),
        latitude=32.0,
        longitude=-97.0,
        route_position_miles=position,
        off_route_distance_miles=0.5,
    )


def discrete_refueling_oracle(route_distance, stations, initial_fuel):
    ordered = sorted(stations, key=lambda item: item.route_position_miles)
    departure_costs = [{} for _ in ordered]
    best_cost = None

    for current_index in range(-1, len(ordered)):
        if current_index == -1:
            current_position = 0
            available_fuel = {initial_fuel: Decimal("0.00")}
        else:
            current_position = ordered[current_index].route_position_miles
            available_fuel = departure_costs[current_index]

        for fuel_gallons, current_cost in available_fuel.items():
            destination_leg_gallons = (route_distance - current_position) // 10
            if destination_leg_gallons <= fuel_gallons:
                cost = current_cost
                if current_index >= 0:
                    needed = max(0, destination_leg_gallons - fuel_gallons)
                    cost += ordered[current_index].price_per_gallon * needed
                if best_cost is None or cost < best_cost:
                    best_cost = cost

            for next_index in range(current_index + 1, len(ordered)):
                next_station = ordered[next_index]
                leg_gallons = (
                    next_station.route_position_miles - current_position
                ) // 10
                if leg_gallons > fuel_gallons:
                    continue
                arrival_fuel = fuel_gallons - leg_gallons
                for departure_fuel in range(arrival_fuel, 51):
                    cost = current_cost + next_station.price_per_gallon * (
                        departure_fuel - arrival_fuel
                    )
                    previous = departure_costs[next_index].get(departure_fuel)
                    if previous is None or cost < previous:
                        departure_costs[next_index][departure_fuel] = cost

    return best_cost


class FuelOptimizationTests(SimpleTestCase):
    def test_prefers_early_cheap_fuel_when_it_unlocks_a_cheaper_stop(self):
        plan = optimize_refueling_plan(
            900,
            [
                station("early-cheap", 100, "1.00"),
                station("middle-expensive", 450, "10.00"),
                station("later-cheap", 600, "1.00"),
            ],
        )

        self.assertEqual(
            [stop.station.station_id for stop in plan.stops],
            ["early-cheap", "later-cheap"],
        )
        self.assertEqual(
            [stop.gallons_to_add for stop in plan.stops],
            [Decimal("10.000"), Decimal("30.000")],
        )
        self.assertEqual(plan.total_cost, Decimal("40.00"))

    def test_fills_at_low_price_before_an_unavoidably_expensive_gap(self):
        plan = optimize_refueling_plan(
            800,
            [
                station("cheap", 100, "1.00"),
                station("expensive", 400, "5.00"),
                station("cheaper-again", 650, "2.00"),
            ],
            initial_fuel_gallons=10,
        )

        self.assertEqual(
            [stop.station.station_id for stop in plan.stops],
            ["cheap", "expensive", "cheaper-again"],
        )
        self.assertEqual(
            [stop.gallons_to_add for stop in plan.stops],
            [Decimal("50.000"), Decimal("5.000"), Decimal("15.000")],
        )
        self.assertEqual(plan.total_cost, Decimal("105.00"))

    def test_matches_exhaustive_discrete_dynamic_programming_oracle(self):
        scenarios = [
            (
                900,
                50,
                [
                    station("early-cheap", 100, "1.00"),
                    station("middle-expensive", 450, "10.00"),
                    station("later-cheap", 600, "1.00"),
                ],
            ),
            (
                800,
                10,
                [
                    station("cheap", 100, "1.00"),
                    station("expensive", 400, "5.00"),
                    station("cheaper-again", 650, "2.00"),
                ],
            ),
            (
                1100,
                50,
                [
                    station("first", 400, "4.00"),
                    station("cheaper", 600, "2.00"),
                    station("last", 1000, "3.00"),
                ],
            ),
            (
                900,
                30,
                [
                    station("a", 200, "3.10"),
                    station("b", 500, "2.90"),
                    station("c", 800, "3.00"),
                ],
            ),
        ]

        for route_distance, initial_fuel, stations in scenarios:
            with self.subTest(route_distance=route_distance, initial=initial_fuel):
                plan = optimize_refueling_plan(
                    route_distance,
                    stations,
                    initial_fuel_gallons=initial_fuel,
                )
                oracle_cost = discrete_refueling_oracle(
                    route_distance,
                    stations,
                    initial_fuel,
                )
                self.assertEqual(plan.total_cost, oracle_cost)

    def test_starts_full_and_uses_cheapest_reachable_station(self):
        plan = optimize_refueling_plan(
            700,
            [
                station("expensive", 200, "3.50"),
                station("cheap", 450, "2.50"),
                station("later", 650, "3.00"),
            ],
        )

        self.assertEqual(len(plan.stops), 1)
        self.assertEqual(plan.stops[0].station.station_id, "cheap")
        self.assertEqual(plan.stops[0].gallons_to_add, Decimal("20.000"))
        self.assertEqual(plan.total_cost, Decimal("50.00"))

    def test_buys_only_enough_to_reach_next_cheaper_station(self):
        plan = optimize_refueling_plan(
            1100,
            [
                station("first", 400, "4.00"),
                station("cheaper", 600, "2.00"),
                station("last", 1000, "3.00"),
            ],
        )

        self.assertEqual(
            [stop.station.station_id for stop in plan.stops],
            ["first", "cheaper"],
        )
        self.assertEqual(
            [stop.gallons_to_add for stop in plan.stops],
            [Decimal("10.000"), Decimal("50.000")],
        )
        self.assertEqual(plan.total_cost, Decimal("140.00"))

    def test_route_within_starting_range_needs_no_stop(self):
        plan = optimize_refueling_plan(500, [])

        self.assertEqual(plan.stops, ())
        self.assertEqual(plan.total_cost, Decimal("0.00"))
        self.assertEqual(plan.ending_fuel_gallons, 0)

    def test_exact_500_mile_leg_is_reachable_without_a_stop(self):
        plan = optimize_refueling_plan(500, [])

        self.assertEqual(plan.gallons_purchased, Decimal("0.000"))
        self.assertEqual(plan.ending_fuel_gallons, 0)

    def test_fuels_at_the_500_mile_boundary_and_finishes_the_next_leg(self):
        plan = optimize_refueling_plan(
            500.001,
            [station("boundary", 500, "3.00")],
        )

        self.assertEqual(len(plan.stops), 1)
        self.assertEqual(plan.stops[0].station.station_id, "boundary")
        self.assertLessEqual(
            plan.ending_fuel_gallons,
            TANK_CAPACITY_GALLONS,
        )

    def test_rejects_route_with_unreachable_first_station(self):
        with self.assertRaises(NoFeasibleFuelPlan):
            optimize_refueling_plan(900, [station("too-far", 501, "3.00")])

    def test_rejects_a_gap_larger_than_the_vehicle_range(self):
        with self.assertRaises(NoFeasibleFuelPlan):
            optimize_refueling_plan(
                1200,
                [station("first", 600, "3.00"), station("second", 1000, "3.20")],
            )


class MapProviderTests(SimpleTestCase):
    class FakeResponse:
        def __init__(self, value):
            self.value = value

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def read(self):
            return json.dumps(self.value).encode("utf-8")

    def setUp(self):
        cache.clear()

    @override_settings(
        GEOCODER_URL="https://geocoder.test/search",
        GEOCODER_USER_AGENT="test-agent",
    )
    @patch("planner.providers._nominatim_rate_limit")
    @patch("planner.providers.urlopen")
    def test_geocode_cache_avoids_repeated_external_calls(
        self, mocked_urlopen, _rate_limit
    ):
        mocked_urlopen.return_value = self.FakeResponse(
            [
                {
                    "lat": "32.0",
                    "lon": "-97.0",
                    "display_name": "Test City, TX",
                    "address": {"country_code": "us"},
                }
            ]
        )

        first_provider = MapProvider()
        second_provider = MapProvider()
        first = first_provider.geocode("Test City, TX")
        second = second_provider.geocode("Test City, TX")

        self.assertEqual(first, GeoLocation(32.0, -97.0, "Test City, TX"))
        self.assertEqual(second, first)
        self.assertEqual(first_provider.external_api_calls, 1)
        self.assertEqual(second_provider.external_api_calls, 0)
        self.assertEqual(first_provider.cache_misses, 1)
        self.assertEqual(second_provider.cache_hits, 1)
        mocked_urlopen.assert_called_once()

    @override_settings(
        GEOCODER_URL="https://geocoder.test/search",
        GEOCODER_USER_AGENT="test-agent",
    )
    @patch("planner.providers._nominatim_rate_limit")
    @patch("planner.providers.urlopen")
    def test_concurrent_identical_geocoding_is_coalesced(
        self, mocked_urlopen, _rate_limit
    ):
        mocked_urlopen.side_effect = lambda *_args, **_kwargs: self.FakeResponse(
            [
                {
                    "lat": "32.0",
                    "lon": "-97.0",
                    "display_name": "Test City, TX",
                    "address": {"country_code": "us"},
                }
            ]
        )
        providers = [MapProvider() for _ in range(8)]

        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(
                executor.map(
                    lambda provider: provider.geocode("Test City, TX"),
                    providers,
                )
            )

        self.assertEqual(len(set(results)), 1)
        mocked_urlopen.assert_called_once()
        self.assertEqual(
            sum(provider.external_api_calls for provider in providers),
            1,
        )

    @override_settings(
        GEOCODER_URL="https://geocoder.test/search",
        GEOCODER_USER_AGENT="test-agent",
    )
    @patch("planner.providers._nominatim_rate_limit")
    @patch("planner.providers.urlopen")
    def test_geocode_cache_is_scoped_to_provider_url(self, mocked_urlopen, _rate_limit):
        mocked_urlopen.side_effect = [
            self.FakeResponse(
                [
                    {
                        "lat": "32.0",
                        "lon": "-97.0",
                        "display_name": "Test City, TX",
                        "address": {"country_code": "us"},
                    }
                ]
            ),
            self.FakeResponse(
                [
                    {
                        "lat": "33.0",
                        "lon": "-96.0",
                        "display_name": "Other Test City, TX",
                        "address": {"country_code": "us"},
                    }
                ]
            ),
        ]

        original = MapProvider().geocode("Test City, TX")
        with override_settings(GEOCODER_URL="https://other-geocoder.test/search"):
            alternate = MapProvider().geocode("Test City, TX")

        self.assertNotEqual(original, alternate)
        self.assertEqual(mocked_urlopen.call_count, 2)

    @override_settings(
        GEOCODER_URL="https://geocoder.test/search",
        GEOCODER_USER_AGENT="test-agent",
    )
    @patch("planner.providers._nominatim_rate_limit")
    @patch("planner.providers.urlopen")
    def test_geocoder_rejects_locations_outside_the_us(
        self, mocked_urlopen, _rate_limit
    ):
        mocked_urlopen.return_value = self.FakeResponse([])

        with self.assertRaises(LocationNotFound):
            MapProvider().geocode("Toronto, ON")

    @override_settings(
        GEOCODER_URL="https://geocoder.test/search",
        GEOCODER_USER_AGENT="test-agent",
    )
    @patch("planner.providers._nominatim_rate_limit")
    @patch("planner.providers.urlopen", side_effect=TimeoutError("timeout"))
    def test_geocoder_timeout_is_reported_as_provider_error(
        self, mocked_urlopen, _rate_limit
    ):
        provider = MapProvider()

        with self.assertRaises(ExternalProviderError):
            provider.geocode("Dallas, TX")

        self.assertEqual(provider.external_api_calls, 1)
        mocked_urlopen.assert_called_once()

    @override_settings(ROUTER_URL="https://router.test")
    @patch("planner.providers.urlopen")
    def test_route_parses_geojson_and_distance(self, mocked_urlopen):
        mocked_urlopen.return_value = self.FakeResponse(
            {
                "code": "Ok",
                "routes": [
                    {
                        "distance": 1609.344,
                        "geometry": {
                            "type": "LineString",
                            "coordinates": [[-97.0, 32.0], [-96.0, 33.0]],
                        },
                    }
                ],
            }
        )

        route = MapProvider().route(
            GeoLocation(32.0, -97.0, "Start"),
            GeoLocation(33.0, -96.0, "Finish"),
        )

        self.assertEqual(route.distance_miles, 1.0)
        self.assertEqual(route.geometry["type"], "LineString")
        self.assertEqual(mocked_urlopen.call_count, 1)

    @override_settings(ROUTER_URL="https://router.test")
    @patch("planner.providers.urlopen")
    def test_concurrent_identical_routes_are_coalesced(self, mocked_urlopen):
        def delayed_route(*_args, **_kwargs):
            time.sleep(0.02)
            return self.FakeResponse(
                {
                    "code": "Ok",
                    "routes": [
                        {
                            "distance": 1609.344,
                            "geometry": {
                                "type": "LineString",
                                "coordinates": [[-97.0, 32.0], [-96.0, 33.0]],
                            },
                        }
                    ],
                }
            )

        mocked_urlopen.side_effect = delayed_route
        providers = [MapProvider() for _ in range(8)]
        start = GeoLocation(32.0, -97.0, "Start")
        finish = GeoLocation(33.0, -96.0, "Finish")

        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(
                executor.map(
                    lambda provider: provider.route(start, finish),
                    providers,
                )
            )

        self.assertTrue(all(result == results[0] for result in results))
        mocked_urlopen.assert_called_once()
        self.assertEqual(
            sum(provider.external_api_calls for provider in providers),
            1,
        )

    @override_settings(ROUTER_URL="https://router.test")
    @patch("planner.providers.urlopen")
    def test_route_cache_is_scoped_to_provider_url(self, mocked_urlopen):
        mocked_urlopen.side_effect = [
            self.FakeResponse(
                {
                    "code": "Ok",
                    "routes": [
                        {
                            "distance": 1609.344,
                            "geometry": {
                                "type": "LineString",
                                "coordinates": [[-97.0, 32.0], [-96.0, 33.0]],
                            },
                        }
                    ],
                }
            ),
            self.FakeResponse(
                {
                    "code": "Ok",
                    "routes": [
                        {
                            "distance": 3218.688,
                            "geometry": {
                                "type": "LineString",
                                "coordinates": [[-97.0, 32.0], [-96.0, 33.0]],
                            },
                        }
                    ],
                }
            ),
        ]
        start = GeoLocation(32.0, -97.0, "Start")
        finish = GeoLocation(33.0, -96.0, "Finish")

        original = MapProvider().route(start, finish)
        with override_settings(ROUTER_URL="https://other-router.test"):
            alternate = MapProvider().route(start, finish)

        self.assertEqual(original.distance_miles, 1.0)
        self.assertEqual(alternate.distance_miles, 2.0)
        self.assertEqual(mocked_urlopen.call_count, 2)


class RoutePlanServiceTests(SimpleTestCase):
    class FakeProvider:
        external_api_calls = 3
        external_api_latency_ms = 25.0
        cache_hits = 0
        cache_misses = 3

        def geocode(self, query):
            longitude = -97.0 if query == "Start" else -96.0
            return GeoLocation(32.0, longitude, query)

        def route(self, _start, _finish):
            return RouteData(
                700.0,
                {
                    "type": "LineString",
                    "coordinates": [[-97.0, 32.0], [-96.0, 32.0]],
                },
            )

    @patch("planner.services.load_station_dataset")
    def test_builds_fuel_plan_and_map_with_three_cold_calls(self, load_dataset):
        middle_station = replace(
            station("midpoint", 0, "3.00"),
            longitude=-96.5,
        )
        load_dataset.return_value = StationDataset(
            stations=(middle_station,),
            unmapped_city_count=4,
            source_row_count=10,
        )

        result = RoutePlanningService(self.FakeProvider()).plan("Start", "Finish")

        self.assertEqual(result["external_api_calls"], 3)
        self.assertEqual(
            result["fuel_plan"]["stops"][0]["fuel_price_record"]["opis_id"],
            "midpoint",
        )
        self.assertFalse(
            result["fuel_plan"]["stops"][0]["candidate_location"][
                "is_actual_station_coordinate"
            ]
        )
        self.assertEqual(
            result["fuel_plan"]["gallons_purchased_after_departure"], "20.000"
        )
        self.assertEqual(result["fuel_plan"]["en_route_purchase_cost_usd"], "60.00")
        self.assertIsNone(result["fuel_plan"]["total_trip_fuel_expenditure_usd"])
        self.assertEqual(result["fuel_plan"]["route_fuel_consumption_gallons"], 70.0)
        self.assertEqual(result["fuel_plan"]["ending_fuel_gallons"], 0)
        self.assertEqual(len(result["map"]["features"]), 2)
        route_properties = result["map"]["features"][0]["properties"]
        self.assertEqual(route_properties["route_source"], "OSRM")
        self.assertIn("OSRM", result["map"]["attribution"])
        self.assertEqual(result["performance"]["database_queries"], 0)
        self.assertEqual(result["performance"]["external_api_latency_ms"], 25.0)


class StationDatasetTests(SimpleTestCase):
    def test_supplied_data_loads_us_cities_and_reports_unmapped_cities(self):
        dataset = load_station_dataset(
            settings.FUEL_PRICE_CSV,
            settings.CITY_COORDINATES_CSV,
        )

        self.assertGreater(len(dataset.stations), 0)
        self.assertGreater(dataset.unmapped_city_count, 0)
        self.assertTrue(
            all(station.state in US_STATE_CODES for station in dataset.stations)
        )

    def test_dataset_cache_invalidates_when_fuel_file_changes(self):
        fuel_header = (
            "OPIS Truckstop ID,Truckstop Name,Address,City,State,Rack ID,Retail Price\n"
        )
        with TemporaryDirectory() as directory:
            fuel_path = Path(directory) / "fuel.csv"
            coordinates_path = Path(directory) / "coordinates.csv"
            coordinates_path.write_text(
                "city,state,latitude,longitude\nTest City,TX,32.0,-97.0\n",
                encoding="utf-8",
            )
            fuel_path.write_text(
                fuel_header + "1,Test Station,US 1,Test City,TX,1,3.00\n",
                encoding="utf-8",
            )
            first = load_station_dataset(fuel_path, coordinates_path)

            fuel_path.write_text(
                fuel_header + "1,Test Station,US 1,Test City,TX,1,13.00\n",
                encoding="utf-8",
            )
            second = load_station_dataset(fuel_path, coordinates_path)

        self.assertEqual(first.stations[0].price_per_gallon, Decimal("3.00"))
        self.assertEqual(second.stations[0].price_per_gallon, Decimal("13.00"))


class RoutePlanApiTests(SimpleTestCase):
    @override_settings(MAX_REQUEST_BODY_BYTES=32)
    def test_rejects_oversized_request_body(self):
        response = self.client.post(
            "/api/route-plan/",
            data=json.dumps({"start": "Dallas, TX", "finish": "Los Angeles, CA"}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.json()["error"]["code"], "request_too_large")

    def test_rejects_invalid_json_without_calling_providers(self):
        response = self.client.post(
            "/api/route-plan/",
            data="{",
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "invalid_json")

    def test_requires_json_content_type(self):
        response = self.client.post(
            "/api/route-plan/",
            data="start=Chicago",
            content_type="application/x-www-form-urlencoded",
        )

        self.assertEqual(response.status_code, 415)

    def test_rejects_missing_locations(self):
        response = self.client.post(
            "/api/route-plan/",
            data=json.dumps({"start": "Chicago"}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "invalid_request")

    @patch("planner.views.RoutePlanningService")
    def test_reports_mapping_provider_failure_and_call_count(self, service_class):
        service = service_class.return_value
        service.external_api_calls = 1
        service.plan.side_effect = ExternalProviderError("Provider unavailable.")

        response = self.client.post(
            "/api/route-plan/",
            data=json.dumps({"start": "Dallas, TX", "finish": "Austin, TX"}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["external_api_calls"], 1)
