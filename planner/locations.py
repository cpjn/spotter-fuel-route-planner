import re

US_STATE_CODES = frozenset(
    [
        "AL",
        "AK",
        "AZ",
        "AR",
        "CA",
        "CO",
        "CT",
        "DE",
        "FL",
        "GA",
        "HI",
        "ID",
        "IL",
        "IN",
        "IA",
        "KS",
        "KY",
        "LA",
        "ME",
        "MD",
        "MA",
        "MI",
        "MN",
        "MS",
        "MO",
        "MT",
        "NE",
        "NV",
        "NH",
        "NJ",
        "NM",
        "NY",
        "NC",
        "ND",
        "OH",
        "OK",
        "OR",
        "PA",
        "RI",
        "SC",
        "SD",
        "TN",
        "TX",
        "UT",
        "VT",
        "VA",
        "WA",
        "WV",
        "WI",
        "WY",
        "DC",
    ]
)

_GAZETTEER_SUFFIXES = re.compile(
    r"\s+(city|town|cdp|borough|village|municipality|plantation|"
    r"urban county|metropolitan government)$",
    re.IGNORECASE,
)


def normalize_city(value):
    return " ".join(re.sub(r"[^a-z0-9]+", " ", value.casefold()).split())


def normalize_gazetteer_name(value):
    return normalize_city(_GAZETTEER_SUFFIXES.sub("", value.strip()))
