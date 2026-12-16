from collections import defaultdict

import pytest

from spend_agent.normalize import merchant_key
from spend_agent.synth import generate


@pytest.mark.parametrize(
    "desc,key",
    [
        ("SQ *BLUE BOTTLE COFFEE OAKLAND CA", "BLUE BOTTLE COFFEE"),
        ("SQ *BLUE BOTTLE CO", "BLUE BOTTLE CO"),
        ("TRADER JOE'S #874 SAN FRANCISCO CA", "TRADER JOE'S"),
        ("AMZN Mktp US*2K3L45TR1", "AMZN MKTP US"),
        ("UBER *TRIP HX7KQ2P9L", "UBER TRIP"),
        ("UBER   *EATS PENDING", "UBER EATS PENDING"),
        ("LYFT   *RIDE TUE 8122", "LYFT RIDE"),
        ("STARBUCKS STORE 62762", "STARBUCKS STORE"),
        ("SWEETGREEN AUSTIN", "SWEETGREEN"),
        ("COSTCO WHSE #9014 JERSEY CITY NJ", "COSTCO WHSE"),
        ("SHELL OIL 20585632277", "SHELL OIL"),
        ("NETFLIX.COM", "NETFLIX.COM"),
    ],
)
def test_merchant_key(desc, key):
    assert merchant_key(desc) == key


def test_never_merges_two_merchants():
    # Splitting a merchant costs an extra LLM call; merging two would mislabel rows.
    for profile in ("personal", "business"):
        merchants_per_key = defaultdict(set)
        for r in generate(profile):
            merchants_per_key[merchant_key(r.description)].add(r.merchant)
        merged = {k: v for k, v in merchants_per_key.items() if len(v) > 1}
        assert merged == {}


def test_far_fewer_keys_than_rows():
    rows = generate("personal")
    keys = {merchant_key(r.description) for r in rows}
    assert len(keys) < len(rows) / 5
