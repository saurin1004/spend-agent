"""SQLite store for transactions, imports, rules and the category audit log.

Amounts are integer cents (negative = money out) so sums never drift. Every
category change goes through `set_category`, which writes an audit row with the
old value, the new value and who made the change (rule, llm or manual).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

from spend_agent.categories import is_valid
from spend_agent.csv_import import ParsedRow, parse_csv

SCHEMA = """
CREATE TABLE IF NOT EXISTS imports (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    imported_at TEXT NOT NULL,
    rows_read INTEGER NOT NULL,
    rows_inserted INTEGER NOT NULL,
    rows_duplicate INTEGER NOT NULL,
    rows_error INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY,
    txn_date TEXT NOT NULL,
    description TEXT NOT NULL,
    amount_cents INTEGER NOT NULL,
    merchant TEXT,
    category TEXT,
    category_source TEXT CHECK (category_source IN ('rule', 'llm', 'manual')),
    fingerprint TEXT NOT NULL UNIQUE,
    import_id INTEGER REFERENCES imports(id)
);
CREATE INDEX IF NOT EXISTS idx_txn_date ON transactions(txn_date);
CREATE INDEX IF NOT EXISTS idx_txn_category ON transactions(category);

CREATE TABLE IF NOT EXISTS rules (
    id INTEGER PRIMARY KEY,
    pattern TEXT NOT NULL UNIQUE COLLATE NOCASE,
    category TEXT NOT NULL,
    merchant TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS category_changes (
    id INTEGER PRIMARY KEY,
    txn_id INTEGER NOT NULL REFERENCES transactions(id),
    old_category TEXT,
    new_category TEXT NOT NULL,
    source TEXT NOT NULL,
    rule_id INTEGER REFERENCES rules(id),
    changed_at TEXT NOT NULL
);
"""

SOURCES = ("rule", "llm", "manual")
MAX_LIMIT = 500


@dataclass(frozen=True)
class Transaction:
    id: int
    txn_date: date
    description: str
    amount_cents: int
    merchant: str | None
    category: str | None
    category_source: str | None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "date": self.txn_date.isoformat(),
            "description": self.description,
            "amount": round(self.amount_cents / 100, 2),
            "merchant": self.merchant,
            "category": self.category,
            "category_source": self.category_source,
        }


@dataclass(frozen=True)
class ImportResult:
    import_id: int
    rows_read: int
    rows_inserted: int
    rows_duplicate: int
    errors: list[str]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _row_to_txn(row: sqlite3.Row) -> Transaction:
    return Transaction(
        id=row["id"],
        txn_date=date.fromisoformat(row["txn_date"]),
        description=row["description"],
        amount_cents=row["amount_cents"],
        merchant=row["merchant"],
        category=row["category"],
        category_source=row["category_source"],
    )


class Store:
    def __init__(self, path: str | Path = ":memory:"):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    # Import

    def import_csv(self, path: str | Path) -> ImportResult:
        parsed = parse_csv(Path(path))
        return self.insert_rows(
            parsed.rows, source=str(path), rows_read=parsed.rows_read, errors=parsed.errors
        )

    def insert_rows(
        self,
        rows: list[ParsedRow],
        source: str,
        rows_read: int | None = None,
        errors: list[str] | None = None,
    ) -> ImportResult:
        errors = errors or []
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO imports (source, imported_at, rows_read, rows_inserted,"
                " rows_duplicate, rows_error) VALUES (?, ?, 0, 0, 0, 0)",
                (source, _now()),
            )
            import_id = cur.lastrowid
            inserted = 0
            for r in rows:
                cur = self.conn.execute(
                    "INSERT OR IGNORE INTO transactions"
                    " (txn_date, description, amount_cents, fingerprint, import_id)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (
                        r.txn_date.isoformat(),
                        r.description,
                        r.amount_cents,
                        r.fingerprint,
                        import_id,
                    ),
                )
                inserted += cur.rowcount
            read = len(rows) + len(errors) if rows_read is None else rows_read
            duplicate = len(rows) - inserted
            self.conn.execute(
                "UPDATE imports SET rows_read = ?, rows_inserted = ?, rows_duplicate = ?,"
                " rows_error = ? WHERE id = ?",
                (read, inserted, duplicate, len(errors), import_id),
            )
        return ImportResult(import_id, read, inserted, duplicate, errors)

    # Read

    def get(self, txn_id: int) -> Transaction | None:
        row = self.conn.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone()
        return _row_to_txn(row) if row else None

    def search(
        self,
        text: str | None = None,
        category: str | None = None,
        uncategorized_only: bool = False,
        date_from: date | None = None,
        date_to: date | None = None,
        min_amount_cents: int | None = None,
        max_amount_cents: int | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Transaction]:
        """Filter transactions. Amount bounds apply to the absolute value, so
        "over $100" matches a $150 charge and a $150 refund. Dates are inclusive."""
        where, params = self._filters(
            text,
            category,
            uncategorized_only,
            date_from,
            date_to,
            min_amount_cents,
            max_amount_cents,
        )
        limit = max(1, min(limit, MAX_LIMIT))
        sql = f"SELECT * FROM transactions {where} ORDER BY txn_date, id LIMIT ? OFFSET ?"
        rows = self.conn.execute(sql, (*params, limit, max(0, offset))).fetchall()
        return [_row_to_txn(r) for r in rows]

    def count(self, **filters) -> int:
        where, params = self._filters(**filters)
        return self.conn.execute(f"SELECT COUNT(*) FROM transactions {where}", params).fetchone()[0]

    @staticmethod
    def _filters(
        text: str | None = None,
        category: str | None = None,
        uncategorized_only: bool = False,
        date_from: date | None = None,
        date_to: date | None = None,
        min_amount_cents: int | None = None,
        max_amount_cents: int | None = None,
    ) -> tuple[str, list]:
        clauses, params = [], []
        if text:
            clauses.append("(description LIKE ? OR merchant LIKE ?)")
            params += [f"%{text}%", f"%{text}%"]
        if category:
            clauses.append("category = ?")
            params.append(category)
        if uncategorized_only:
            clauses.append("category IS NULL")
        if date_from:
            clauses.append("txn_date >= ?")
            params.append(date_from.isoformat())
        if date_to:
            clauses.append("txn_date <= ?")
            params.append(date_to.isoformat())
        if min_amount_cents is not None:
            clauses.append("ABS(amount_cents) >= ?")
            params.append(min_amount_cents)
        if max_amount_cents is not None:
            clauses.append("ABS(amount_cents) <= ?")
            params.append(max_amount_cents)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        return where, params

    # Write

    def set_category(
        self,
        txn_ids: list[int],
        category: str,
        source: str = "manual",
        merchant: str | None = None,
        rule_id: int | None = None,
    ) -> int:
        """Set the category (and optionally the normalized merchant) on transactions.

        Returns how many rows changed. Unknown ids raise before anything is written,
        so a bad batch never half-applies.
        """
        if not is_valid(category):
            raise ValueError(f"unknown category: {category!r}")
        if source not in SOURCES:
            raise ValueError(f"source must be one of {SOURCES}")
        ids = list(dict.fromkeys(txn_ids))
        if not ids:
            return 0
        marks = ",".join("?" * len(ids))
        rows = self.conn.execute(
            f"SELECT id, category, merchant FROM transactions WHERE id IN ({marks})", ids
        ).fetchall()
        missing = set(ids) - {r["id"] for r in rows}
        if missing:
            raise KeyError(f"unknown transaction ids: {sorted(missing)}")

        changed = 0
        now = _now()
        with self.conn:
            for r in rows:
                new_merchant = merchant if merchant is not None else r["merchant"]
                if r["category"] == category and r["merchant"] == new_merchant:
                    continue
                self.conn.execute(
                    "UPDATE transactions SET category = ?, category_source = ?, merchant = ?"
                    " WHERE id = ?",
                    (category, source, new_merchant, r["id"]),
                )
                if r["category"] != category:
                    self.conn.execute(
                        "INSERT INTO category_changes (txn_id, old_category, new_category,"
                        " source, rule_id, changed_at) VALUES (?, ?, ?, ?, ?, ?)",
                        (r["id"], r["category"], category, source, rule_id, now),
                    )
                changed += 1
        return changed

    def history(self, txn_id: int) -> list[dict]:
        rows = self.conn.execute(
            "SELECT old_category, new_category, source, rule_id, changed_at"
            " FROM category_changes WHERE txn_id = ? ORDER BY id",
            (txn_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def imports(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM imports ORDER BY id")]

    # Rules

    def add_rule(self, pattern: str, category: str, merchant: str | None = None) -> int:
        """Add a rule: descriptors containing `pattern` (case-insensitive) get `category`."""
        pattern = " ".join(pattern.split())
        if len(pattern) < 3:
            raise ValueError("pattern must be at least 3 characters")
        if not is_valid(category):
            raise ValueError(f"unknown category: {category!r}")
        try:
            with self.conn:
                cur = self.conn.execute(
                    "INSERT INTO rules (pattern, category, merchant, created_at)"
                    " VALUES (?, ?, ?, ?)",
                    (pattern, category, merchant, _now()),
                )
        except sqlite3.IntegrityError:
            raise ValueError(f"a rule for {pattern!r} already exists") from None
        return cur.lastrowid

    def list_rules(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM rules ORDER BY id")]

    def delete_rule(self, rule_id: int) -> bool:
        with self.conn:
            return self.conn.execute("DELETE FROM rules WHERE id = ?", (rule_id,)).rowcount == 1

    def match_rules(self, include_categorized: bool = False) -> list[dict]:
        """Which rule each transaction would get. The longest matching pattern wins, so
        "UBER *EATS" beats "UBER"; ties go to the older rule."""
        rules = sorted(self.list_rules(), key=lambda r: (-len(r["pattern"]), r["id"]))
        if not rules:
            return []
        sql = "SELECT * FROM transactions"
        if not include_categorized:
            sql += " WHERE category IS NULL"
        matches = []
        for row in self.conn.execute(sql + " ORDER BY txn_date, id"):
            desc = " ".join(row["description"].upper().split())
            for rule in rules:
                if rule["pattern"].upper() in desc:
                    if rule["category"] != row["category"]:
                        matches.append({"txn": _row_to_txn(row), "rule": rule})
                    break
        return matches

    def apply_rules(self, dry_run: bool = True, include_categorized: bool = False) -> list[dict]:
        """Match rules and, unless dry_run, write the categories (source='rule')."""
        matches = self.match_rules(include_categorized)
        if not dry_run:
            by_rule: dict[int, list[int]] = {}
            for m in matches:
                by_rule.setdefault(m["rule"]["id"], []).append(m["txn"].id)
            rules = {r["id"]: r for r in self.list_rules()}
            for rule_id, ids in by_rule.items():
                rule = rules[rule_id]
                self.set_category(
                    ids, rule["category"], source="rule", merchant=rule["merchant"], rule_id=rule_id
                )
        return matches
