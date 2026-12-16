"""Parse bank CSV exports into rows the store can insert.

Supported layouts, detected from the header row (case-insensitive):
- a single signed amount column: Date, Description, Amount
- separate Debit and Credit columns, both positive
Amounts may carry "$", thousands separators, or parentheses for negatives.
"""

from __future__ import annotations

import csv
import hashlib
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

DATE_COLUMNS = ("date", "transaction date", "trans. date", "posting date", "posted date")
DESC_COLUMNS = ("description", "memo", "payee", "name", "details")
AMOUNT_COLUMNS = ("amount", "amount (usd)")
DATE_FORMATS = ("%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y", "%d %b %Y")


@dataclass(frozen=True)
class ParsedRow:
    txn_date: date
    description: str
    amount_cents: int  # negative = money out
    fingerprint: str


@dataclass
class ParseResult:
    rows: list[ParsedRow] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)  # "line N: reason"
    rows_read: int = 0


class CsvFormatError(ValueError):
    pass


def parse_date(text: str) -> date:
    text = text.strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"unrecognized date {text!r}")


def parse_cents(text: str) -> int:
    """'1,234.50' -> 123450, '-$5' -> -500, '(12.00)' -> -1200."""
    s = text.strip().replace("$", "").replace(",", "")
    negative = s.startswith("(") and s.endswith(")")
    if negative:
        s = s[1:-1]
    try:
        value = Decimal(s)
    except InvalidOperation:
        raise ValueError(f"unrecognized amount {text!r}") from None
    cents = int((value * 100).to_integral_value())
    return -cents if negative else cents


def clean_description(text: str) -> str:
    return " ".join(text.split())


def fingerprint(txn_date: date, description: str, amount_cents: int, occurrence: int) -> str:
    """Stable id for a row, used to skip duplicates on re-import.

    Two identical rows in one file (two $5 coffees at the same shop on the same day)
    are both real, so the occurrence number within the file is part of the key.
    An overlapping export of the same account produces the same keys and is skipped.
    """
    key = f"{txn_date.isoformat()}|{description.upper()}|{amount_cents}|{occurrence}"
    return hashlib.sha256(key.encode()).hexdigest()[:32]


def _find(header: dict[str, str], names: tuple[str, ...]) -> str | None:
    for name in names:
        if name in header:
            return header[name]
    return None


def parse_csv(path: Path) -> ParseResult:
    with Path(path).open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames:
            raise CsvFormatError("empty file")
        header = {name.strip().lower(): name for name in reader.fieldnames if name}
        date_col = _find(header, DATE_COLUMNS)
        desc_col = _find(header, DESC_COLUMNS)
        amount_col = _find(header, AMOUNT_COLUMNS)
        debit_col, credit_col = header.get("debit"), header.get("credit")
        if not date_col or not desc_col:
            raise CsvFormatError(f"need date and description columns, got {reader.fieldnames}")
        if not amount_col and not (debit_col and credit_col):
            raise CsvFormatError(f"need Amount or Debit/Credit columns, got {reader.fieldnames}")

        result = ParseResult()
        seen: Counter[tuple[date, str, int]] = Counter()
        for line_no, raw in enumerate(reader, start=2):
            if not any((v or "").strip() for v in raw.values()):
                continue
            result.rows_read += 1
            try:
                when = parse_date(raw[date_col] or "")
                desc = clean_description(raw[desc_col] or "")
                if not desc:
                    raise ValueError("empty description")
                if amount_col:
                    cents = parse_cents(raw[amount_col] or "")
                else:
                    debit = (raw[debit_col] or "").strip()
                    credit = (raw[credit_col] or "").strip()
                    if bool(debit) == bool(credit):
                        raise ValueError("expected exactly one of Debit/Credit")
                    cents = -abs(parse_cents(debit)) if debit else abs(parse_cents(credit))
            except ValueError as e:
                result.errors.append(f"line {line_no}: {e}")
                continue
            key = (when, desc.upper(), cents)
            occurrence = seen[key]
            seen[key] += 1
            result.rows.append(
                ParsedRow(when, desc, cents, fingerprint(when, desc, cents, occurrence))
            )
        return result
