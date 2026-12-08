import csv
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path

from .algorithms import FuelStation
from .locations import US_STATE_CODES, normalize_city


class FuelDataError(Exception):
    pass


@dataclass(frozen=True)
class StationDataset:
    stations: tuple
    unmapped_city_count: int
    source_row_count: int
    states_with_price_records: frozenset = frozenset()


def _read_city_coordinates(path):
    try:
        with path.open(newline="", encoding="utf-8-sig") as file:
            rows = csv.DictReader(file)
            required_columns = {"city", "state", "latitude", "longitude"}
            if not required_columns.issubset(rows.fieldnames or ()):
                raise FuelDataError("City coordinate data is missing required columns.")
            locations = {}
            for row in rows:
                if not all(row.get(column) for column in required_columns):
                    raise FuelDataError(
                        "City coordinate data contains an incomplete row."
                    )
                key = (row["state"].strip().upper(), normalize_city(row["city"]))
                try:
                    point = (float(row["latitude"]), float(row["longitude"]))
                except (TypeError, ValueError) as error:
                    raise FuelDataError(
                        "City coordinate data contains invalid coordinates."
                    ) from error
                if not (-90 <= point[0] <= 90 and -180 <= point[1] <= 180):
                    raise FuelDataError(
                        "City coordinate data contains invalid coordinates."
                    )
                if key in locations and locations[key] != point:
                    raise FuelDataError(
                        "City coordinate data contains conflicting locations."
                    )
                locations[key] = point
    except OSError as error:
        raise FuelDataError(
            "City coordinate data is missing or cannot be read."
        ) from error
    return locations


@lru_cache(maxsize=1)
def _load_station_dataset_cached(
    fuel_csv_path,
    city_coordinates_path,
    _fuel_signature,
    _coordinates_signature,
):
    fuel_csv_path = Path(fuel_csv_path)
    city_coordinates_path = Path(city_coordinates_path)
    locations = _read_city_coordinates(city_coordinates_path)
    required_columns = {
        "OPIS Truckstop ID",
        "Truckstop Name",
        "Address",
        "City",
        "State",
        "Retail Price",
    }
    try:
        with fuel_csv_path.open(newline="", encoding="utf-8-sig") as file:
            rows = csv.DictReader(file)
            if not required_columns.issubset(rows.fieldnames or ()):
                raise FuelDataError("Fuel-price CSV is missing required columns.")

            city_stations = {}
            unmapped_cities = set()
            states_with_price_records = set()
            source_row_count = 0
            for row in rows:
                source_row_count += 1
                if not all(
                    row.get(column)
                    for column in (
                        "OPIS Truckstop ID",
                        "Truckstop Name",
                        "Address",
                        "City",
                        "State",
                        "Retail Price",
                    )
                ):
                    raise FuelDataError("Fuel-price CSV contains an incomplete row.")
                state = row["State"].strip().upper()
                if state not in US_STATE_CODES:
                    continue
                states_with_price_records.add(state)
                city = row["City"].strip()
                key = (state, normalize_city(city))
                coordinates = locations.get(key)
                if coordinates is None:
                    unmapped_cities.add(key)
                    continue
                try:
                    price = Decimal(row["Retail Price"].strip())
                except (InvalidOperation, AttributeError) as error:
                    raise FuelDataError(
                        "Fuel-price CSV contains an invalid retail price."
                    ) from error
                if not price.is_finite() or price <= 0:
                    raise FuelDataError(
                        "Fuel-price CSV contains a nonpositive retail price."
                    )

                station = FuelStation(
                    station_id=row["OPIS Truckstop ID"].strip(),
                    name=row["Truckstop Name"].strip(),
                    address=row["Address"].strip(),
                    city=city,
                    state=state,
                    price_per_gallon=price,
                    latitude=coordinates[0],
                    longitude=coordinates[1],
                    route_position_miles=0.0,
                    off_route_distance_miles=0.0,
                )
                existing = city_stations.get(key)
                if (
                    existing is None
                    or station.price_per_gallon < existing.price_per_gallon
                ):
                    city_stations[key] = station
    except OSError as error:
        raise FuelDataError("Fuel-price CSV is missing or cannot be read.") from error

    if not city_stations:
        raise FuelDataError("No U.S. fuel-price locations could be loaded.")

    return StationDataset(
        stations=tuple(city_stations.values()),
        unmapped_city_count=len(unmapped_cities),
        source_row_count=source_row_count,
        states_with_price_records=frozenset(states_with_price_records),
    )


def load_station_dataset(fuel_csv_path, city_coordinates_path):
    fuel_csv_path = Path(fuel_csv_path)
    city_coordinates_path = Path(city_coordinates_path)
    try:
        fuel_stat = fuel_csv_path.stat()
        coordinates_stat = city_coordinates_path.stat()
    except OSError as error:
        raise FuelDataError("Fuel data files are missing or cannot be read.") from error

    return _load_station_dataset_cached(
        fuel_csv_path,
        city_coordinates_path,
        (fuel_stat.st_mtime_ns, fuel_stat.st_size),
        (coordinates_stat.st_mtime_ns, coordinates_stat.st_size),
    )
