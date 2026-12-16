from datetime import date

import pytest

from spend_agent.csv_import import CsvFormatError, parse_cents, parse_csv, parse_date


@pytest.mark.parametrize(
    "text,cents",
    [
        ("12.34", 1234),
        ("-12.34", -1234),
        ("$1,234.50", 123450),
        ("(12.00)", -1200),
        ("-$5", -500),
        (" 0.1 ", 10),
    ],
)
def test_parse_cents(text, cents):
    assert parse_cents(text) == cents


def test_parse_cents_rejects_garbage():
    with pytest.raises(ValueError):
        parse_cents("twelve")


@pytest.mark.parametrize("text", ["03/05/2025", "2025-03-05", "03/05/25", "05 Mar 2025"])
def test_parse_date_formats(text):
    assert parse_date(text) == date(2025, 3, 5)


def write(tmp_path, text, name="bank.csv"):
    p = tmp_path / name
    p.write_text(text)
    return p


def test_signed_amount_layout(tmp_path):
    p = write(
        tmp_path,
        "Date,Description,Amount\n01/02/2025,  SQ *BLUE   BOTTLE ,-8.50\n01/03/2025,PAYROLL,2900.00\n",
    )
    res = parse_csv(p)
    assert res.errors == []
    assert [(r.txn_date, r.description, r.amount_cents) for r in res.rows] == [
        (date(2025, 1, 2), "SQ *BLUE BOTTLE", -850),
        (date(2025, 1, 3), "PAYROLL", 290000),
    ]


def test_debit_credit_layout_and_header_aliases(tmp_path):
    p = write(
        tmp_path,
        "Posting Date,Memo,Debit,Credit\n2025-01-02,COFFEE,8.50,\n2025-01-03,REFUND,,20.00\n",
    )
    res = parse_csv(p)
    assert [r.amount_cents for r in res.rows] == [-850, 2000]


def test_bad_rows_are_reported_not_fatal(tmp_path):
    p = write(
        tmp_path,
        "Date,Description,Amount\nnot a date,X,1.00\n01/02/2025,,1.00\n01/02/2025,OK,abc\n01/02/2025,GOOD,-1.00\n,,\n",
    )
    res = parse_csv(p)
    assert len(res.rows) == 1
    assert res.rows_read == 4
    assert [e.split(":")[0] for e in res.errors] == ["line 2", "line 3", "line 4"]


def test_debit_and_credit_both_set_is_an_error(tmp_path):
    p = write(tmp_path, "Date,Description,Debit,Credit\n2025-01-02,X,1.00,2.00\n")
    assert parse_csv(p).errors


def test_missing_columns_raise(tmp_path):
    with pytest.raises(CsvFormatError):
        parse_csv(write(tmp_path, "When,What\n1,2\n"))


def test_identical_rows_get_distinct_fingerprints(tmp_path):
    p = write(
        tmp_path, "Date,Description,Amount\n01/02/2025,COFFEE,-5.00\n01/02/2025,COFFEE,-5.00\n"
    )
    rows = parse_csv(p).rows
    assert rows[0].fingerprint != rows[1].fingerprint


def test_fingerprint_ignores_layout_and_case(tmp_path):
    a = parse_csv(
        write(tmp_path, "Date,Description,Amount\n01/02/2025,Coffee Shop,-5.00\n", "a.csv")
    ).rows
    b = parse_csv(
        write(tmp_path, "Date,Description,Debit,Credit\n2025-01-02,COFFEE  SHOP,5.00,\n", "b.csv")
    ).rows
    assert a[0].fingerprint == b[0].fingerprint
