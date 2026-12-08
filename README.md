# Spotter Fuel Route Planner

A small Django JSON API that returns a driving route and a cost-conscious
fuel-stop plan for locations in the United States.

## Assessment assumptions and data limits

- The vehicle starts with a full 50-gallon tank (500 miles at 10 MPG). Fuel
  already in the tank has an unknown purchase cost. En-route purchases are
  reported separately; total trip fuel expenditure is `null` because the
  starting fuel price is unavailable.
- The provided fuel-price CSV contains city/state and highway-exit addresses,
  but no station coordinates. Exact coordinates could not be resolved for a
  representative exit address. Fuel locations therefore use approximate
  representative points from the U.S. Census Bureau's 2026 Places Gazetteer.
- The generated `data/city_coordinates.csv` maps 3,490 of 3,808 unique U.S.
  city/state pairs in the supplied CSV. Unmatched cities and Canadian
  provinces are excluded from route candidates; the response reports the
  number of unmatched U.S. cities.
- The candidate data covers 47 states. It has no price records for Alaska,
  D.C., or Hawaii, and Rhode Island records currently have no mapped city
  points. The API reports states with source price records separately from
  states with mapped candidates.
- The supplied prices do not cover every U.S. state (including Alaska and
  Hawaii), so a route through areas without listed fuel locations may have no
  feasible plan.
- A candidate is included when its representative point is within 25 straight-
  line miles of the route. Stop positions, station pins, route fuel use, and
  cost are estimates: exact station access roads and detours are not included.
  The response labels station coordinates as city representatives.
- Consequently, results are the least-cost feasible plan among the available
  approximate city-level candidate points under the supplied price values,
  not a guarantee that a named truckstop is at the marker, reachable, or the
  exact cheapest physical station. The CSV has no price timestamp; the current
  loader chooses the minimum supplied price for each city, which may be stale.

The Census file is public reference data. To regenerate the coordinate mapping,
download the [2026 Places Gazetteer ZIP](https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2026_Gazetteer/2026_Gaz_place_national.zip)
and run:

```bash
.venv/bin/python scripts/build_city_coordinates.py \
  --fuel-csv fuel-prices-for-be-assessment.csv \
  --gazetteer-zip /path/to/2026_Gaz_place_national.zip
```

## Architecture

- Django 6.1.4 on Python 3.12.16. The API uses Django's `JsonResponse`; DRF is unnecessary for
  this single endpoint.
- `planner.views` validates HTTP/JSON input and maps domain/provider errors to
  HTTP statuses.
- `planner.services` coordinates geocoding, routing, local station matching,
  and fuel planning.
- `planner.algorithms` contains the refueling algorithm and cost calculation.
- The supplied CSV and generated city-coordinate index are read locally. No
  database, Redis, or external fuel-price service is required.
- Django's in-process cache stores successful geocoding results for 24 hours
  and route results for 15 minutes. Cache keys include provider URL and query
  options; the local fuel dataset cache invalidates when file size or mtime
  changes.

## External services and request count

- [Nominatim](https://nominatim.org/release-docs/latest/api/Search/) geocodes
  the two input locations. Requests use a descriptive User-Agent, are spaced
  by at least one second, serialized, and successful results are cached.
  Follow the [public service usage policy](https://operations.osmfoundation.org/policies/nominatim/).
- [OSRM](https://project-osrm.org/docs/v5.24.0/api/#route-service) calculates
  the driving route and returns simplified GeoJSON geometry in one request.
- The [OSRM demo-server policy](https://github.com/Project-OSRM/osrm-backend/wiki/Api-usage-policy)
  provides no quality guarantees and allows access to be withdrawn. Treat
  `router.project-osrm.org` as a best-effort demo service, not a production SLA.
- A cold API request makes at most three external calls: two geocoding requests
  and one routing request. Coordinates for the fuel-price cities are local,
  so station records do not trigger per-station API calls. Cached requests
  reduce the count, which is returned as `external_api_calls`.
- The public Nominatim service limit is one request per second per application.
  The current limiter and single-flight guard are process-local; run one app
  process when using the public service. Multi-process deployments require a
  shared cache and distributed limiter/proxy. Configure provider URLs and
  identify the app with a contact in `GEOCODER_USER_AGENT`.
- The response includes OSRM route-source, OpenStreetMap data, and Census
  attribution metadata. Any client that renders the map must display it as
  appropriate.

## Fuel-stop algorithm

The optimizer uses the optimal continuous-refueling rule for a single ordered
route with known station positions and linear per-gallon prices:

1. The initial fuel is sunk and cannot be changed at the origin. If another
   stop is needed, drive to the cheapest candidate reachable on the starting
   fuel (farthest among equal-price candidates).
2. At a candidate, if a strictly cheaper candidate is reachable within a full
   500-mile tank, buy only enough to reach the nearest such candidate.
3. If no cheaper candidate is reachable, fill the tank (or buy only enough to
   finish when the destination is within range); continue to the farthest
   candidate that the full tank can reach.

The exchange argument is that buying fuel at a more expensive intermediate
candidate cannot improve cost when the vehicle can reach a cheaper candidate:
the same gallons can be bought at the cheaper point, within the same tank
capacity. If no cheaper point is reachable, fuel bought now can replace fuel
that would otherwise have to be bought at an equal-or-higher price before the
next cheaper point. Repeating this argument at each stop yields a minimum-cost
purchase plan **for the ordered candidates and prices supplied to the
algorithm**, assuming continuous purchases, no fixed stop cost, and no detour
cost. It does not prove physical station optimality for this dataset.

Sorting candidates and building the next-cheaper lookup take `O(n log n)` and
`O(n)` time respectively; the refueling pass is `O(n log n)` due to binary
search and uses `O(n)` auxiliary memory. Route-to-city matching is
`O(c * v)`, where `c` is the number of city candidates and `v` is the number
of route vertices.

The response distinguishes route fuel consumption (`route_distance / 10 MPG`),
starting fuel, gallons purchased after departure, and ending fuel. It reports
the cost of the modeled en-route purchases. Starting-fuel acquisition price is
not present in the assessment data, so `starting_fuel_cost_usd` and
`total_trip_fuel_expenditure_usd` are `null`; no price is invented. Station
detours and their fuel are also unknown and excluded.

## Setup

Python 3.12 or newer supported by Django 6.1 is required. The validated
environment uses Python 3.12.16 and Django 6.1.4.

```bash
/path/to/python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp .env.example .env
set -a
. ./.env
set +a
.venv/bin/python manage.py check
.venv/bin/python manage.py runserver
```

The `.env` file is a template and is not loaded automatically; the commands
above source it into the shell. Replace the placeholder contact User-Agent
before using the public Nominatim service. For deployment, provide a unique
`SECRET_KEY`, set `DEBUG=false`, and configure restrictive `ALLOWED_HOSTS`.

The supported environment values are listed in `.env.example`:

| Variable | Purpose |
|---|---|
| `DEBUG` | Enable Django debug mode locally; use `false` for deployment. |
| `SECRET_KEY` | Django secret; replace the example value before deployment. |
| `ALLOWED_HOSTS` | Comma-separated allowed host names. |
| `FUEL_PRICE_CSV` | Path to the supplied fuel-price data. |
| `CITY_COORDINATES_CSV` | Path to the generated Census representative-point data. |
| `GEOCODER_URL` | Nominatim-compatible geocoder endpoint. |
| `GEOCODER_USER_AGENT` | Identifies this app; enter your genuine contact URL or email. |
| `ROUTER_URL` | OSRM-compatible routing endpoint. |
| `ROUTER_USER_AGENT` | Identifies this app to the routing service. |

## API

`POST /api/route-plan/`

Request:

```json
{
  "start": "Dallas, TX",
  "finish": "Los Angeles, CA"
}
```

Example response excerpt (deterministic mocked fixture for `Start` to `Finish`;
not a live route or a response to the Dallas-to-Los-Angeles request above):

```json
{
  "route": {
    "distance_miles": 700.0,
    "geometry": {
      "type": "LineString",
      "coordinates": [[-97.0, 32.0], [-96.0, 32.0]]
    }
  },
  "fuel_plan": {
    "fuel_economy_mpg": 10.0,
    "maximum_range_miles": 500.0,
    "tank_capacity_gallons": 50.0,
    "starting_fuel_gallons": 50.0,
    "starting_fuel_cost_usd": null,
    "route_fuel_consumption_gallons": 70.0,
    "gallons_purchased_after_departure": "20.000",
    "en_route_purchase_cost_usd": "60.00",
    "ending_fuel_gallons": 0.0,
    "total_trip_fuel_expenditure_usd": null,
    "stops": [
      {
        "sequence": 1,
        "miles_from_start": 350.0,
        "fuel_price_record": {
          "opis_id": "midpoint",
          "name": "Station midpoint",
          "city": "Test City",
          "state": "TX"
        },
        "candidate_location": {
          "coordinates": [-96.5, 32.0],
          "coordinate_source": "census_place_representative_point",
          "is_actual_station_coordinate": false
        },
        "price_per_gallon_usd": "3.00",
        "gallons_to_add": "20.000",
        "estimated_cost_usd": "60.00"
      }
    ]
  },
  "map": {
    "type": "FeatureCollection",
    "features": [
      {
        "type": "Feature",
        "geometry": {
          "type": "LineString",
          "coordinates": [[-97.0, 32.0], [-96.0, 32.0]]
        },
        "properties": {
          "kind": "route",
          "route_source": "OSRM"
        }
      },
      {
        "type": "Feature",
        "geometry": {
          "type": "Point",
          "coordinates": [-96.5, 32.0]
        },
        "properties": {
          "kind": "approximate_fuel_candidate",
          "is_actual_station_coordinate": false
        }
      }
    ],
    "attribution": "Route calculated by OSRM using © OpenStreetMap contributors; approximate city points from the U.S. Census Bureau Gazetteer"
  },
  "external_api_calls": 3
}
```

Both values are location strings. They must resolve to U.S. locations. The
response includes route GeoJSON, a GeoJSON FeatureCollection (`map`) with
approximate city-candidate markers, ordered candidate stops, estimated fuel
and en-route purchase cost, data quality notes, and the number of external
calls. Candidate coordinates are explicitly marked
`is_actual_station_coordinate: false`. A `performance` object reports
service planning time, geocoding/routing and local planning timings, external
network latency, cache hits/misses, and the database query count (zero; this
implementation has no database reads).

Error responses use an `error` object and return the external call count:

- `400`: invalid JSON or missing/invalid location input
- `413`: request body exceeds the 16 KiB limit
- `415`: unsupported content type
- `422`: location/route not found or no feasible fueling plan
- `502`: mapping provider error
- `503`: local fuel data unavailable or invalid

## Tests and measurements

Run the focused automated suite:

```bash
set -a
. ./.env
set +a
.venv/bin/python manage.py test planner
```

Provider tests mock external HTTP calls. They verify cache behavior and route
response parsing without consuming public API quota. `external_api_calls` in a
successful live response measures actual mapping requests for that request.
`performance.planning_elapsed_ms` measures service work through response
construction; measure client-observed end-to-end response time separately.

Run reproducible benchmarks using synthetic station candidates and mocked
mapping services (no public API calls):

```bash
.venv/bin/python scripts/benchmark.py --iterations 3 --workers 8 \
  --candidate-counts 1000 10000
```

The script reports measured cold and cached service requests, concurrent cold
requests, mocked-provider failures, and timings at each synthetic candidate
count. These timings describe the local environment and are not public API or
production-performance guarantees.

One recorded run on Python 3.12.16 / Django 6.1.4 used 5 ms mocked latency per
external call, 3 timing iterations, 8 workers, and synthetic 1,000/10,000-point
datasets. The cold 10,000-point request took 132.824 ms and made 3 external
calls (3 cache misses); the cached request took 94.414 ms and made 0 calls
(3 cache hits). Eight concurrent cold requests took 863.999 ms and coalesced
to 3 external calls total. Across three concurrent runs, median was 737.663 ms
and p95 was 809.672 ms. Synthetic candidate planning medians were 28.755 ms
(1,000) and 134.631 ms (10,000); the mocked 502 failure path had a 0.887 ms
median. These are measurements from one run, not service-level guarantees.

## Loom outline (5 minutes maximum)

1. Show the POST request and response in Postman (route geometry, approximate
   stop plan, fuel accounting, and external-call count).
2. Walk through the view/service/algorithm separation and the starting-full
   assumption.
3. Show the CSV and explain why city representative coordinates are
   approximate.
4. Run `manage.py test planner`; report the actual test result.
5. Explain the three-call cold path and cache behavior, then show the GitHub
   repository after it is ready for submission.

Do not push or publish this workspace without approval.
