from datetime import date

import pytest

from spend_agent.reports import spend_summary
from spend_agent.store import Store

CSV = """Date,Description,Amount
01/02/2025,UBER *TRIP ABC123,-20.00
01/03/2025,UBER *EATS PENDING,-30.00
01/15/2025,ACME PAYROLL,2900.00
01/20/2025,CHASE CREDIT CRD AUTOPAY 1234,-500.00
02/03/2025,AMZN Mktp US*123,-150.00
02/10/2025,AMZN Mktp US*456,40.00
02/11/2025,MYSTERY SHOP 77,-12.00
"""


@pytest.fixture
def store(tmp_path):
    p = tmp_path / "bank.csv"
    p.write_text(CSV)
    s = Store()
    s.import_csv(p)
    yield s
    s.close()


def test_add_rule_validates(store):
    store.add_rule("uber *trip", "Transportation")
    with pytest.raises(ValueError):
        store.add_rule("UBER *TRIP", "Transportation")  # duplicate, case-insensitive
    with pytest.raises(ValueError):
        store.add_rule("ab", "Dining")
    with pytest.raises(ValueError):
        store.add_rule("STARBUCKS", "Coffee")


def test_longest_pattern_wins(store):
    store.add_rule("UBER", "Transportation", merchant="Uber")
    store.add_rule("UBER *EATS", "Dining", merchant="Uber Eats")
    matches = {m["txn"].description: m["rule"]["category"] for m in store.match_rules()}
    assert matches["UBER *TRIP ABC123"] == "Transportation"
    assert matches["UBER *EATS PENDING"] == "Dining"


def test_apply_rules_dry_run_writes_nothing(store):
    store.add_rule("AMZN MKTP", "Shopping", merchant="Amazon")
    preview = store.apply_rules()
    assert len(preview) == 2
    assert store.count(uncategorized_only=True) == 7


def test_apply_rules_writes_with_source_and_audit(store):
    rule_id = store.add_rule("AMZN MKTP", "Shopping", merchant="Amazon")
    store.apply_rules(dry_run=False)
    rows = store.search(category="Shopping")
    assert len(rows) == 2
    assert all(t.category_source == "rule" and t.merchant == "Amazon" for t in rows)
    assert store.history(rows[0].id)[0]["rule_id"] == rule_id
    assert store.apply_rules() == []  # already categorized


def test_apply_rules_skips_manual_unless_asked(store):
    tid = store.search(text="AMZN")[0].id
    store.set_category([tid], "Office & Supplies", source="manual")
    store.add_rule("AMZN MKTP", "Shopping")
    assert [m["txn"].id for m in store.apply_rules()] != [tid]
    assert tid in [m["txn"].id for m in store.apply_rules(include_categorized=True)]


def test_delete_rule(store):
    rid = store.add_rule("MYSTERY", "Shopping")
    assert store.delete_rule(rid)
    assert not store.delete_rule(rid)
    assert store.list_rules() == []


def categorize_all(store):
    for pattern, cat in [
        ("UBER *TRIP", "Transportation"),
        ("UBER *EATS", "Dining"),
        ("PAYROLL", "Income"),
        ("CHASE CREDIT", "Transfers"),
        ("AMZN", "Shopping"),
    ]:
        store.add_rule(pattern, cat)
    store.apply_rules(dry_run=False)


def test_summary_by_category_excludes_income_and_transfers(store):
    categorize_all(store)
    s = spend_summary(store, "category")
    by = {g["category"]: g["spend"] for g in s["groups"]}
    assert by == {"Shopping": 110.0, "Dining": 30.0, "Transportation": 20.0, "Uncategorized": 12.0}
    assert s["total_spend"] == 172.0
    assert s["income"] == 2900.0
    assert s["net_transfers"] == -500.0
    assert s["uncategorized_count"] == 1
    assert [g["category"] for g in s["groups"]][0] == "Shopping"  # sorted by spend


def test_summary_by_month_and_date_filter(store):
    categorize_all(store)
    s = spend_summary(store, "month")
    assert [(g["month"], g["spend"]) for g in s["groups"]] == [
        ("2025-01", 50.0),
        ("2025-02", 122.0),
    ]
    s = spend_summary(store, "category", date_from=date(2025, 2, 1), date_to=date(2025, 2, 28))
    assert s["total_spend"] == 122.0


def test_summary_by_merchant_uses_normalized_key_when_unset(store):
    s = spend_summary(store, "merchant")
    by = {g["merchant"]: (g["spend"], g["count"]) for g in s["groups"]}
    assert by["AMZN MKTP US"] == (110.0, 2)
    assert by["MYSTERY SHOP"] == (12.0, 1)


def test_summary_rejects_bad_group(store):
    with pytest.raises(ValueError):
        spend_summary(store, "weekday")
