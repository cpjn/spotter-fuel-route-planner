import math
from itertools import pairwise

METERS_PER_MILE = 1609.344
EARTH_RADIUS_METERS = 6_371_008.8
METERS_PER_DEGREE_LATITUDE = 111_320.0


def haversine_meters(first, second):
    latitude_1, longitude_1 = first
    latitude_2, longitude_2 = second
    latitude_1 = math.radians(latitude_1)
    latitude_2 = math.radians(latitude_2)
    latitude_delta = latitude_2 - latitude_1
    longitude_delta = math.radians(longitude_2 - longitude_1)
    value = (
        math.sin(latitude_delta / 2) ** 2
        + math.cos(latitude_1)
        * math.cos(latitude_2)
        * math.sin(longitude_delta / 2) ** 2
    )
    return 2 * EARTH_RADIUS_METERS * math.asin(min(1.0, math.sqrt(value)))


def project_point_to_route(point, coordinates, route_distance_miles):
    if len(coordinates) < 2:
        raise ValueError("A route must have at least two coordinates.")

    cumulative_meters = 0.0
    geometry_length_meters = 0.0
    best_distance_meters = math.inf
    best_along_meters = 0.0

    for start, end in pairwise(coordinates):
        start_lon, start_lat = start[:2]
        end_lon, end_lat = end[:2]
        segment_length = haversine_meters((start_lat, start_lon), (end_lat, end_lon))
        geometry_length_meters += segment_length
        mean_latitude = math.radians((start_lat + end_lat) / 2)
        x_scale = METERS_PER_DEGREE_LATITUDE * math.cos(mean_latitude)
        start_x = start_lon * x_scale
        start_y = start_lat * METERS_PER_DEGREE_LATITUDE
        end_x = end_lon * x_scale
        end_y = end_lat * METERS_PER_DEGREE_LATITUDE
        point_x = point[1] * x_scale
        point_y = point[0] * METERS_PER_DEGREE_LATITUDE
        segment_x = end_x - start_x
        segment_y = end_y - start_y
        squared_length = segment_x * segment_x + segment_y * segment_y
        if squared_length == 0:
            fraction = 0.0
        else:
            fraction = (
                (point_x - start_x) * segment_x + (point_y - start_y) * segment_y
            ) / squared_length
            fraction = min(1.0, max(0.0, fraction))
        projected = (
            start_lat + fraction * (end_lat - start_lat),
            start_lon + fraction * (end_lon - start_lon),
        )
        distance = haversine_meters(point, projected)
        if distance < best_distance_meters:
            best_distance_meters = distance
            best_along_meters = cumulative_meters + fraction * segment_length
        cumulative_meters += segment_length

    if geometry_length_meters <= 0:
        raise ValueError("Route geometry has no measurable length.")

    route_scale = route_distance_miles * METERS_PER_MILE / geometry_length_meters
    miles_from_start = best_along_meters * route_scale / METERS_PER_MILE
    return (
        min(route_distance_miles, max(0.0, miles_from_start)),
        best_distance_meters / METERS_PER_MILE,
    )
