import argparse
import csv
import io
import sys
import zipfile
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from planner.locations import (
    US_STATE_CODES,
    normalize_city,
    normalize_gazetteer_name,
)


def main():
    parser = argparse.ArgumentParser(
        description="Build approximate station coordinates from a Census Gazetteer."
    )
    parser.add_argument("--fuel-csv", type=Path, required=True)
    parser.add_argument("--gazetteer-zip", type=Path, required=True)
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "data" / "city_coordinates.csv",
    )
    args = parser.parse_args()

    with args.fuel_csv.open(newline="", encoding="utf-8-sig") as file:
        fuel_rows = list(csv.DictReader(file))
    required_places = {
        (row["State"].strip().upper(), normalize_city(row["City"]))
        for row in fuel_rows
        if row["State"].strip().upper() in US_STATE_CODES
    }

    with zipfile.ZipFile(args.gazetteer_zip) as archive:
        gazetteer_name = next(
            (name for name in archive.namelist() if name.endswith(".txt")),
            None,
        )
        if gazetteer_name is None:
            raise ValueError("Gazetteer ZIP does not contain a text file.")
        with archive.open(gazetteer_name) as source:
            content = source.read().decode("utf-8")

    matches = defaultdict(set)
    for row in csv.DictReader(io.StringIO(content), delimiter="|"):
        state = row["USPS"].strip().upper()
        key = (state, normalize_gazetteer_name(row["NAME"]))
        if state in US_STATE_CODES and key in required_places:
            matches[key].add((row["INTPTLAT"], row["INTPTLONG"]))

    coordinates = {
        key: next(iter(points)) for key, points in matches.items() if len(points) == 1
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(("city", "state", "latitude", "longitude"))
        written = set()
        for row in fuel_rows:
            state = row["State"].strip().upper()
            key = (state, normalize_city(row["City"]))
            if key not in coordinates or key in written:
                continue
            latitude, longitude = coordinates[key]
            writer.writerow((row["City"].strip(), state, latitude, longitude))
            written.add(key)

    matched = sum(key in coordinates for key in required_places)
    print(
        f"Matched {matched} of {len(required_places)} unique U.S. city/state "
        f"pairs; wrote {args.output}."
    )


if __name__ == "__main__":
    main()
