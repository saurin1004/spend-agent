import asyncio
import json

from spend_agent.evaluate import eval_profile, load_labeled, to_markdown
from spend_agent.llm import FakeProvider


def by_desc(rows):
    return {" ".join(r.description.split()): r for r in rows}


def oracle(rows, wrong=None):
    truth = by_desc(rows)

    def respond(system, user):
        out = []
        for item in json.loads(user)["items"]:
            r = truth[item["descriptors"][0]]
            out.append(
                {
                    "key": item["key"],
                    "merchant": r.merchant,
                    "category": (wrong or {}).get(r.merchant, r.category),
                    "confidence": 0.9,
                }
            )
        return json.dumps({"results": out})

    return respond


def test_labeled_set_loads_both_profiles():
    labeled = load_labeled()
    assert set(labeled) == {"personal", "business"}
    assert sum(len(v) for v in labeled.values()) == 264


def test_perfect_model_scores_100_percent():
    rows = load_labeled()["business"]
    res = asyncio.run(eval_profile("business", rows, FakeProvider(oracle(rows)), 40, 300, None))
    assert res["accuracy"] == 1.0 and res["review_rate"] == 0.0 and res["errors"] == []
    assert res["rows"] == len(rows)


def test_errors_and_review_are_counted_separately():
    rows = load_labeled()["personal"]
    wrong = {"Netflix": "Entertainment", "Venmo": "Coffee"}  # Coffee is not a category -> review
    res = asyncio.run(
        eval_profile("personal", rows, FakeProvider(oracle(rows, wrong)), 40, 300, None)
    )
    netflix = sum(r.merchant == "Netflix" for r in rows)
    venmo = sum(r.merchant == "Venmo" for r in rows)
    n = len(rows)
    assert res["accuracy"] == round((n - netflix - venmo) / n, 4)
    assert res["review_rate"] == round(venmo / n, 4)
    assert res["precision"] == round((n - netflix - venmo) / (n - venmo), 4)
    assert {e["predicted"] for e in res["errors"]} == {"Entertainment"}
    assert res["per_category"]["Transfers"]["review"] == venmo
    md = to_markdown({"provider": "fake", "model": "fake", "date": "2026-12-16", "profiles": [res]})
    assert "expected Subscriptions, got Entertainment" in md
