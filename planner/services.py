import time
from dataclasses import replace

from django.conf import settings

from .algorithms import (
    INITIAL_FUEL_GALLONS,
    MILES_PER_GALLON,
    TANK_CAPACITY_GALLONS,
    optimize_refueling_plan,
)
from .geometry import project_point_to_route
from .locations import US_STATE_CODES
from .providers import MapProvider
from .stations import load_station_dataset


class RoutePlanningService:
    def __init__(self, map_provider=None):
        self.map_provider = map_provider or MapProvider()

    @property
    def external_api_calls(self):
        return self.map_provider.external_api_calls

    def plan(self, start_query, finish_query):
        planning_started = time.perf_counter()
        geocoding_started = time.perf_counter()
        start = self.map_provider.geocode(start_query)
        finish = self.map_provider.geocode(finish_query)
        geocoding_elapsed_ms = (time.perf_counter() - geocoding_started) * 1000

        routing_started = time.perf_counter()
        route = self.map_provider.route(start, finish)
        routing_elapsed_ms = (time.perf_counter() - routing_started) * 1000

        matching_started = time.perf_counter()
        dataset = load_station_dataset(
            settings.FUEL_PRICE_CSV,
            settings.CITY_COORDINATES_CSV,
        )

        route_coordinates = route.geometry["coordinates"]
        corridor_miles = settings.FUEL_STATION_ROUTE_CORRIDOR_MILES
        route_stations = []
        for station in dataset.stations:
            route_position, off_route_distance = project_point_to_route(
                (station.latitude, station.longitude),
                route_coordinates,
                route.distance_miles,
            )
            if off_route_distance <= corridor_miles:
                route_stations.append(
                    replace(
                        station,
                        route_position_miles=route_position,
                        off_route_distance_miles=off_route_distance,
                    )
                )

        optimization_started = time.perf_counter()
        fuel_plan = optimize_refueling_plan(
            route.distance_miles,
            route_stations,
        )
        optimization_elapsed_ms = (time.perf_counter() - optimization_started) * 1000

        stop_items = []
        map_features = [
            {
                "type": "Feature",
                "geometry": route.geometry,
                "properties": {
                    "kind": "route",
                    "attribution": "© OpenStreetMap contributors",
                    "attribution_url": "https://www.openstreetmap.org/copyright",
                    "route_source": "OSRM",
                    "route_source_url": "https://project-osrm.org/",
                },
            }
        ]
        for sequence, stop in enumerate(fuel_plan.stops, start=1):
            station = stop.station
            station_data = {
                "opis_id": station.station_id,
                "name": station.name,
                "address": station.address,
                "city": station.city,
                "state": station.state,
            }
            location_data = {
                "coordinates": [station.longitude, station.latitude],
                "coordinate_source": "census_place_representative_point",
                "is_actual_station_coordinate": False,
                "distance_from_route_miles": round(station.off_route_distance_miles, 2),
            }
            stop_items.append(
                {
                    "sequence": sequence,
                    "miles_from_start": round(stop.miles_from_start, 2),
                    "fuel_price_record": station_data,
                    "candidate_location": location_data,
                    "price_per_gallon_usd": format(station.price_per_gallon, "f"),
                    "gallons_to_add": format(stop.gallons_to_add, ".3f"),
                    "estimated_cost_usd": format(stop.estimated_cost, ".2f"),
                }
            )
            map_features.append(
                {
                    "type": "Feature",
                    "geometry": {
                        "type": "Point",
                        "coordinates": location_data["coordinates"],
                    },
                    "properties": {
                        "kind": "approximate_fuel_candidate",
                        "sequence": sequence,
                        "name": station.name,
                        "city": station.city,
                        "state": station.state,
                        "coordinate_source": "census_place_representative_point",
                        "is_actual_station_coordinate": False,
                        "attribution": "U.S. Census Bureau Gazetteer",
                        "attribution_url": (
                            "https://www.census.gov/geographies/reference-files/"
                            "time-series/geo/gazetteer-files.html"
                        ),
                    },
                }
            )

        result = {
            "start": {
                "query": start_query,
                "resolved_name": start.display_name,
                "coordinates": [start.longitude, start.latitude],
            },
            "finish": {
                "query": finish_query,
                "resolved_name": finish.display_name,
                "coordinates": [finish.longitude, finish.latitude],
            },
            "route": {
                "distance_miles": round(route.distance_miles, 2),
                "geometry": route.geometry,
            },
            "fuel_plan": {
                "fuel_economy_mpg": MILES_PER_GALLON,
                "maximum_range_miles": TANK_CAPACITY_GALLONS * MILES_PER_GALLON,
                "tank_capacity_gallons": TANK_CAPACITY_GALLONS,
                "starting_fuel_gallons": INITIAL_FUEL_GALLONS,
                "starting_fuel_cost_included": False,
                "starting_fuel_cost_usd": None,
                "fuel_used_gallons": round(route.distance_miles / MILES_PER_GALLON, 3),
                "route_fuel_consumption_gallons": round(
                    route.distance_miles / MILES_PER_GALLON, 3
                ),
                "gallons_purchased_after_departure": format(
                    fuel_plan.gallons_purchased, ".3f"
                ),
                "en_route_purchase_cost_usd": format(fuel_plan.total_cost, ".2f"),
                "ending_fuel_gallons": round(fuel_plan.ending_fuel_gallons, 3),
                "total_trip_fuel_expenditure_usd": None,
                "total_trip_fuel_expenditure_status": (
                    "unknown_starting_fuel_price_and_unmodeled_detours"
                ),
                "detour_fuel_consumption_included": False,
                "stops": stop_items,
            },
            "map": {
                "type": "FeatureCollection",
                "features": map_features,
                "attribution": (
                    "Route calculated by OSRM using © OpenStreetMap contributors; "
                    "approximate city points from the U.S. Census Bureau Gazetteer"
                ),
                "attribution_urls": [
                    "https://project-osrm.org/",
                    "https://www.openstreetmap.org/copyright",
                    (
                        "https://www.census.gov/geographies/reference-files/"
                        "time-series/geo/gazetteer-files.html"
                    ),
                ],
            },
            "data_quality": {
                "station_coordinate_method": "Census Gazetteer city representative",
                "mapped_city_candidates": len(dataset.stations),
                "unmapped_us_cities": dataset.unmapped_city_count,
                "candidate_locations_near_route": len(route_stations),
                "route_corridor_miles": corridor_miles,
                "states_with_price_records": sorted(dataset.states_with_price_records),
                "states_without_price_records": sorted(
                    US_STATE_CODES - dataset.states_with_price_records
                ),
                "states_without_mapped_candidates": sorted(
                    US_STATE_CODES - {station.state for station in dataset.stations}
                ),
                "note": (
                    "Each fuel price record is associated with a Census city "
                    "representative point, not verified station coordinates. "
                    "Station access, route detours, and detour fuel are unknown. "
                    "The optimizer is exact only for the ordered candidate "
                    "points and supplied price records; duplicate city prices "
                    "are reduced to their minimum because the dataset has no "
                    "timestamps. Price freshness is unknown."
                ),
            },
            "external_api_calls": self.external_api_calls,
        }
        result["performance"] = {
            "planning_elapsed_ms": round(
                (time.perf_counter() - planning_started) * 1000, 3
            ),
            "geocoding_elapsed_ms": round(geocoding_elapsed_ms, 3),
            "routing_elapsed_ms": round(routing_elapsed_ms, 3),
            "station_matching_elapsed_ms": round(
                (optimization_started - matching_started) * 1000, 3
            ),
            "fuel_optimization_elapsed_ms": round(optimization_elapsed_ms, 3),
            "external_api_latency_ms": round(
                self.map_provider.external_api_latency_ms, 3
            ),
            "external_api_cache_hits": self.map_provider.cache_hits,
            "external_api_cache_misses": self.map_provider.cache_misses,
            "database_queries": 0,
        }
        return result
