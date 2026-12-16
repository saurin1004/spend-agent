"""Deterministic merchant keys from raw bank descriptors.

The key strips the parts of a descriptor that change from one charge to the next
(processor prefixes, store numbers, reference codes, city/state) so that charges
from one merchant group together. It is a grouping key, not a display name: the
agent uses it to send each distinct merchant to the LLM once instead of once per
row. Splitting one merchant into two keys only costs an extra LLM call; merging
two merchants into one key would mislabel rows, so the rules lean toward splitting.
"""

from __future__ import annotations

import re

PREFIXES = (
    "SQ *",
    "TST*",
    "TST *",
    "PAYPAL *",
    "PP*",
    "DD *",
    "SP *",
    "PY *",
    "POS ",
    "DEBIT CARD PURCHASE ",
    "RECURRING PAYMENT ",
)

US_STATES = frozenset(
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ "
    "NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC".split()
)

# Major US cities as they appear in descriptors. Not exhaustive; an unknown city
# only splits a merchant into an extra key.
CITIES = frozenset(
    {
        "NEW YORK",
        "SAN FRANCISCO",
        "LOS ANGELES",
        "LOS GATOS",
        "OAKLAND",
        "BERKELEY",
        "SAN JOSE",
        "SAN DIEGO",
        "SEATTLE",
        "PORTLAND",
        "AUSTIN",
        "DALLAS",
        "HOUSTON",
        "CHICAGO",
        "BOSTON",
        "DENVER",
        "BROOKLYN",
        "JERSEY CITY",
        "MIAMI",
        "ATLANTA",
        "PHOENIX",
        "PHILADELPHIA",
        "WASHINGTON",
        "NASHVILLE",
        "MINNEAPOLIS",
        "DETROIT",
        "SALT LAKE CITY",
        "LAS VEGAS",
    }
)
WEEKDAYS = frozenset("MON TUE WED THU FRI SAT SUN".split())

_VOWELS = set("AEIOUY")
_TOKEN = re.compile(r"[A-Z0-9&'.\-]+")


def _is_noise(token: str) -> bool:
    if any(c.isdigit() for c in token):
        return True  # store numbers, reference codes, phone numbers, dates
    letters = [c for c in token if c.isalpha()]
    # Random reference codes without digits, e.g. "KCXSWRPLM": long and nearly vowel-free.
    return len(letters) >= 8 and sum(c in _VOWELS for c in letters) <= 1


def merchant_key(description: str) -> str:
    s = " ".join(description.upper().split())
    for prefix in PREFIXES:
        if s.startswith(prefix):
            s = s[len(prefix) :]
            break
    s = s.replace("*", " ").replace("#", " ")
    tokens = [t.strip(".-'") for t in _TOKEN.findall(s)]
    tokens = [t for t in tokens if t and not _is_noise(t)]
    tokens = _strip_location(tokens)
    while len(tokens) > 1 and tokens[-1] in WEEKDAYS:
        tokens = tokens[:-1]
    return " ".join(tokens[:4]) or description.upper().strip()


def _trailing_city(tokens: list[str]) -> int:
    """Number of trailing tokens that form a known city name (0 if none)."""
    for n in (3, 2, 1):
        if len(tokens) > n and " ".join(tokens[-n:]) in CITIES:
            return n
    return 0


def _strip_location(tokens: list[str]) -> list[str]:
    if len(tokens) >= 3 and tokens[-1] in US_STATES:
        city = _trailing_city(tokens[:-1])
        if city:
            return tokens[: -1 - city]
        if len(tokens) >= 4:
            # "MERCHANT NAME TOWN ST" with a town we do not know.
            return tokens[:-2]
        # "BLUE BOTTLE CO": a short name ending in what looks like a state is left alone.
        return tokens
    city = _trailing_city(tokens)
    return tokens[:-city] if city else tokens
