from bisect import bisect_right
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal

MILES_PER_GALLON = 10.0
TANK_CAPACITY_GALLONS = 50.0
INITIAL_FUEL_GALLONS = 50.0
_EPSILON = 1e-7


@dataclass(frozen=True)
class FuelStation:
    station_id: str
    name: str
    address: str
    city: str
    state: str
    price_per_gallon: Decimal
    latitude: float
    longitude: float
    route_position_miles: float
    off_route_distance_miles: float


@dataclass(frozen=True)
class FuelStop:
    station: FuelStation
    gallons_to_add: Decimal
    estimated_cost: Decimal
    miles_from_start: float


@dataclass(frozen=True)
class FuelPlan:
    stops: tuple
    gallons_purchased: Decimal
    total_cost: Decimal
    ending_fuel_gallons: float


class NoFeasibleFuelPlan(ValueError):
    pass


def _rounded_gallons(value):
    return Decimal(str(value)).quantize(Decimal("0.001"), rounding=ROUND_CEILING)


def _rounded_cost(price, gallons):
    return (price * gallons).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _stations_by_position(stations, route_distance_miles):
    ordered = sorted(
        (
            station
            for station in stations
            if _EPSILON < station.route_position_miles
            and station.route_position_miles <= route_distance_miles + _EPSILON
        ),
        key=lambda station: (station.route_position_miles, station.price_per_gallon),
    )
    collapsed = []
    for station in ordered:
        if (
            collapsed
            and abs(collapsed[-1].route_position_miles - station.route_position_miles)
            <= 0.01
        ):
            if station.price_per_gallon < collapsed[-1].price_per_gallon:
                collapsed[-1] = station
        else:
            collapsed.append(station)
    return collapsed


def optimize_refueling_plan(
    route_distance_miles,
    stations,
    initial_fuel_gallons=INITIAL_FUEL_GALLONS,
    tank_capacity_gallons=TANK_CAPACITY_GALLONS,
    miles_per_gallon=MILES_PER_GALLON,
):
    if route_distance_miles <= 0:
        raise ValueError("Route distance must be positive.")
    if miles_per_gallon <= 0 or tank_capacity_gallons <= 0:
        raise ValueError("Fuel economy and tank capacity must be positive.")
    if not 0 <= initial_fuel_gallons <= tank_capacity_gallons:
        raise ValueError("Initial fuel must be between zero and tank capacity.")

    ordered_stations = _stations_by_position(stations, route_distance_miles)
    positions = [station.route_position_miles for station in ordered_stations]
    next_cheaper = [None] * len(ordered_stations)
    cheaper_stack = []
    for index in range(len(ordered_stations) - 1, -1, -1):
        while (
            cheaper_stack
            and ordered_stations[cheaper_stack[-1]].price_per_gallon
            >= ordered_stations[index].price_per_gallon
        ):
            cheaper_stack.pop()
        if cheaper_stack:
            next_cheaper[index] = cheaper_stack[-1]
        cheaper_stack.append(index)

    max_range_miles = tank_capacity_gallons * miles_per_gallon
    position = 0.0
    fuel_remaining = initial_fuel_gallons
    current_index = None
    stops = []

    def buy_fuel(gallons_needed, current_station):
        nonlocal fuel_remaining
        gallons_to_add = max(0.0, gallons_needed)
        if gallons_to_add <= _EPSILON:
            return

        rounded_gallons = _rounded_gallons(gallons_to_add)
        available_capacity = Decimal(str(tank_capacity_gallons)) - Decimal(
            str(fuel_remaining)
        )
        if rounded_gallons > available_capacity:
            if Decimal(str(gallons_to_add)) > available_capacity + Decimal(
                str(_EPSILON)
            ):
                raise NoFeasibleFuelPlan(
                    "A required leg exceeds the vehicle's tank capacity."
                )
            rounded_gallons = available_capacity

        cost = _rounded_cost(current_station.price_per_gallon, rounded_gallons)
        stops.append(
            FuelStop(
                current_station,
                rounded_gallons,
                cost,
                position,
            )
        )
        fuel_remaining += float(rounded_gallons)

    while (
        route_distance_miles - position > fuel_remaining * miles_per_gallon + _EPSILON
    ):
        if current_index is None:
            last_reachable_index = (
                bisect_right(positions, fuel_remaining * miles_per_gallon + _EPSILON)
                - 1
            )
            if last_reachable_index < 0:
                raise NoFeasibleFuelPlan(
                    "No fuel station is reachable with the starting fuel."
                )
            next_index = min(
                range(last_reachable_index + 1),
                key=lambda index: (
                    ordered_stations[index].price_per_gallon,
                    -ordered_stations[index].route_position_miles,
                ),
            )
            next_station = ordered_stations[next_index]
            distance = next_station.route_position_miles - position
            fuel_remaining -= distance / miles_per_gallon
            position = next_station.route_position_miles
            current_index = next_index
            continue

        current_station = ordered_stations[current_index]
        cheaper_index = next_cheaper[current_index]
        if (
            cheaper_index is not None
            and ordered_stations[cheaper_index].route_position_miles - position
            > max_range_miles + _EPSILON
        ):
            cheaper_index = None

        if cheaper_index is not None:
            next_index = cheaper_index
            next_position = ordered_stations[next_index].route_position_miles
            gallons_needed = (next_position - position) / miles_per_gallon
            buy_fuel(gallons_needed - fuel_remaining, current_station)
        else:
            if route_distance_miles - position <= max_range_miles + _EPSILON:
                gallons_needed = (route_distance_miles - position) / miles_per_gallon
                buy_fuel(gallons_needed - fuel_remaining, current_station)
                fuel_remaining -= gallons_needed
                position = route_distance_miles
                break

            buy_fuel(tank_capacity_gallons - fuel_remaining, current_station)
            next_position = position + max_range_miles
            next_index = bisect_right(positions, next_position + _EPSILON) - 1
            if next_index <= current_index:
                raise NoFeasibleFuelPlan(
                    "No sequence of listed fuel stations can cover the route."
                )

        distance = ordered_stations[next_index].route_position_miles - position
        fuel_remaining -= distance / miles_per_gallon
        position = ordered_stations[next_index].route_position_miles
        current_index = next_index

    if position < route_distance_miles:
        fuel_remaining -= (route_distance_miles - position) / miles_per_gallon

    total_cost = sum((stop.estimated_cost for stop in stops), Decimal("0.00"))
    gallons_purchased = sum((stop.gallons_to_add for stop in stops), Decimal("0.000"))
    return FuelPlan(
        stops=tuple(stops),
        gallons_purchased=gallons_purchased,
        total_cost=total_cost,
        ending_fuel_gallons=max(0.0, fuel_remaining),
    )
