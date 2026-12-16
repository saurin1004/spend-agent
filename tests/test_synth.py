import csv
from collections import Counter
from datetime import date

import pytest

from spend_agent.categories import CATEGORIES
from spend_agent.synth import CATALOG, generate, write_bank_csv, write_labels_csv


def test_same_seed_same_rows():
    assert generate("personal", seed=1) == generate("personal", seed=1)


def test_different_seed_different_rows():
    assert generate("personal", seed=1) != generate("personal", seed=2)


@pytest.mark.parametrize("profile", ["personal", "business"])
def test_rows_are_in_window_sorted_and_valid(profile):
    rows = generate(profile, start=date(2025, 1, 1), months=12)
    assert len(rows) > 300
    assert all(date(2025, 1, 1) <= r.date < date(2026, 1, 1) for r in rows)
    assert [r.date for r in rows] == sorted(r.date for r in rows)
    assert all(r.category in CATEGORIES for r in rows)
    assert all(r.amount_cents != 0 for r in rows)
    assert all("{" not in r.description for r in rows)


def test_recurring_rows_once_per_month():
    rows = generate("personal", months=12)
    rent = [r for r in rows if r.merchant == "Greystar Rent"]
    assert len(rent) == 12
    assert {r.amount_cents for r in rent} == {-245000}
    assert {r.date.day for r in rent} == {1}


def test_income_is_positive_spend_is_negative():
    rows = generate("business", months=6)
    income = [r for r in rows if r.category == "Income"]
    assert income and all(r.amount_cents > 0 for r in income)
    software = [r for r in rows if r.category == "Software & SaaS"]
    assert software and all(r.amount_cents < 0 for r in software)


def test_amazon_category_depends_on_profile():
    personal = {r.category for r in generate("personal") if r.merchant == "Amazon"}
    business = {r.category for r in generate("business") if r.merchant == "Amazon"}
    assert personal == {"Shopping"}
    assert business == {"Office & Supplies"}


def test_refunds_appear_as_credits_from_shopping_merchants():
    rows = generate("personal", months=12, seed=3)
    refunds = [
        r
        for r in rows
        if r.merchant in {"Amazon", "Target", "Best Buy", "Etsy"} and r.amount_cents > 0
    ]
    assert refunds, "expected at least one refund in a year of data"


def test_profiles_cover_expected_categories():
    personal = Counter(r.category for r in generate("personal"))
    business = Counter(r.category for r in generate("business"))
    assert {"Groceries", "Dining", "Rent & Mortgage", "Subscriptions"} <= personal.keys()
    assert {"Software & SaaS", "Advertising", "Shipping", "Office & Supplies"} <= business.keys()


def test_catalog_categories_valid():
    for m in CATALOG:
        assert m.category in CATEGORIES
        for c in m.category_by_profile.values():
            assert c in CATEGORIES


def test_bank_csv_has_no_labels_and_labels_csv_matches(tmp_path):
    rows = generate("personal", months=2)
    bank, labels = tmp_path / "bank.csv", tmp_path / "labels.csv"
    write_bank_csv(rows, bank)
    write_labels_csv(rows, labels)

    with bank.open() as f:
        bank_rows = list(csv.DictReader(f))
    assert list(bank_rows[0].keys()) == ["Date", "Description", "Amount"]
    with labels.open() as f:
        label_rows = list(csv.DictReader(f))
    assert len(bank_rows) == len(label_rows) == len(rows)
    assert bank_rows[0]["Description"] == label_rows[0]["description"]
    assert float(bank_rows[0]["Amount"]) == float(label_rows[0]["amount"])


def test_debit_credit_format(tmp_path):
    rows = generate("business", months=1)
    path = tmp_path / "bank.csv"
    write_bank_csv(rows, path, fmt="debit_credit")
    with path.open() as f:
        out = list(csv.DictReader(f))
    for src, row in zip(rows, out, strict=True):
        if src.amount_cents < 0:
            assert row["Debit"] and not row["Credit"]
        else:
            assert row["Credit"] and not row["Debit"]


def test_refund_reuses_purchase_descriptor():
    rows = generate("personal", months=12, seed=3)
    refunds = [
        r
        for r in rows
        if r.merchant in {"Amazon", "Target", "Best Buy", "Etsy"} and r.amount_cents > 0
    ]
    purchases = {(r.description, -r.amount_cents) for r in rows if r.amount_cents < 0}
    for r in refunds:
        assert (r.description, r.amount_cents) in purchases


def test_eval_set_covers_every_merchant_and_is_stable(tmp_path):
    from spend_agent.synth import sample_eval_set, write_eval_csv

    picked = sample_eval_set()
    assert picked == sample_eval_set()
    for profile in ("personal", "business"):
        merchants = {r.merchant for r in generate(profile, seed=101)}
        assert merchants == {r.merchant for p, r in picked if p == profile}
    n = write_eval_csv(tmp_path / "labeled.csv")
    assert n == len(picked)


def test_committed_eval_set_matches_generator(tmp_path):
    from pathlib import Path

    from spend_agent.synth import write_eval_csv

    write_eval_csv(tmp_path / "labeled.csv")
    committed = Path(__file__).parent.parent / "eval" / "labeled.csv"
    assert committed.read_text() == (tmp_path / "labeled.csv").read_text()
