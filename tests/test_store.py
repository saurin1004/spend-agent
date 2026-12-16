from datetime import date

import pytest

from spend_agent.store import Store
from spend_agent.synth import generate, write_bank_csv

CSV = "Date,Description,Amount\n01/02/2025,SQ *BLUE BOTTLE,-8.50\n01/02/2025,SQ *BLUE BOTTLE,-8.50\n01/15/2025,ACME PAYROLL,2900.00\n02/03/2025,AMZN Mktp US*123,-150.00\n02/10/2025,AMZN Mktp US*456,150.00\n"


@pytest.fixture
def store(tmp_path):
    p = tmp_path / "bank.csv"
    p.write_text(CSV)
    s = Store(":memory:")
    s.import_csv(p)
    yield s
    s.close()


def test_import_counts_and_reimport_is_idempotent(tmp_path):
    p = tmp_path / "bank.csv"
    p.write_text(CSV)
    s = Store(tmp_path / "db" / "spend.db")
    first = s.import_csv(p)
    assert (first.rows_read, first.rows_inserted, first.rows_duplicate) == (5, 5, 0)
    second = s.import_csv(p)
    assert (second.rows_inserted, second.rows_duplicate) == (0, 5)
    assert s.count() == 5
    assert [i["rows_inserted"] for i in s.imports()] == [5, 0]


def test_overlapping_export_only_adds_new_rows(tmp_path):
    rows = generate("personal", months=3)
    jan_feb = [r for r in rows if r.date < date(2025, 3, 1)]
    feb_mar = [r for r in rows if r.date >= date(2025, 2, 1)]
    a, b = tmp_path / "a.csv", tmp_path / "b.csv"
    write_bank_csv(jan_feb, a)
    write_bank_csv(feb_mar, b, fmt="debit_credit")
    s = Store()
    s.import_csv(a)
    res = s.import_csv(b)
    assert s.count() == len(rows)
    assert res.rows_inserted == len(rows) - len(jan_feb)


def test_search_filters(store):
    assert store.count() == 5
    assert len(store.search(text="blue bottle")) == 2
    assert len(store.search(date_from=date(2025, 2, 1))) == 2
    assert len(store.search(date_to=date(2025, 1, 2))) == 2
    assert len(store.search(min_amount_cents=10000)) == 3
    assert len(store.search(max_amount_cents=1000)) == 2
    assert len(store.search(uncategorized_only=True)) == 5
    assert [t.txn_date for t in store.search(limit=2)] == [date(2025, 1, 2)] * 2
    assert len(store.search(limit=10, offset=4)) == 1


def test_set_category_writes_audit_log(store):
    ids = [t.id for t in store.search(text="AMZN")]
    assert store.set_category(ids, "Shopping", source="llm", merchant="Amazon") == 2
    t = store.get(ids[0])
    assert (t.category, t.category_source, t.merchant) == ("Shopping", "llm", "Amazon")
    assert store.set_category(ids[:1], "Office & Supplies", source="manual") == 1
    hist = store.history(ids[0])
    assert [(h["old_category"], h["new_category"], h["source"]) for h in hist] == [
        (None, "Shopping", "llm"),
        ("Shopping", "Office & Supplies", "manual"),
    ]
    assert store.get(ids[0]).merchant == "Amazon"  # merchant kept when not given
    assert len(store.search(category="Shopping")) == 1
    assert len(store.search(uncategorized_only=True)) == 3


def test_set_category_same_value_is_noop(store):
    tid = store.search(text="PAYROLL")[0].id
    assert store.set_category([tid], "Income") == 1
    assert store.set_category([tid], "Income") == 0
    assert len(store.history(tid)) == 1


def test_set_category_rejects_bad_input_without_partial_writes(store):
    tid = store.search()[0].id
    with pytest.raises(ValueError):
        store.set_category([tid], "Coffee")
    with pytest.raises(ValueError):
        store.set_category([tid], "Dining", source="robot")
    with pytest.raises(KeyError):
        store.set_category([tid, 9999], "Dining")
    assert store.get(tid).category is None


def test_get_missing_returns_none(store):
    assert store.get(12345) is None
