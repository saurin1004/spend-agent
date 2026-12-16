"""Spend summaries over the store.

Spend is money out minus refunds, in categories that are spending: Income and
Transfers are reported separately so a credit card payment is not counted on top
of the purchases it pays for. Uncategorized rows are shown as their own group so
a report never silently drops them.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date

from spend_agent.categories import NON_SPEND
from spend_agent.normalize import merchant_key
from spend_agent.store import Store

GROUPS = ("category", "merchant", "month")
UNCATEGORIZED = "Uncategorized"


def spend_summary(
    store: Store,
    group_by: str = "category",
    date_from: date | None = None,
    date_to: date | None = None,
    category: str | None = None,
) -> dict:
    if group_by not in GROUPS:
        raise ValueError(f"group_by must be one of {GROUPS}")
    clauses, params = [], []
    if date_from:
        clauses.append("txn_date >= ?")
        params.append(date_from.isoformat())
    if date_to:
        clauses.append("txn_date <= ?")
        params.append(date_to.isoformat())
    if category:
        clauses.append("category = ?")
        params.append(category)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = store.conn.execute(
        f"SELECT txn_date, description, amount_cents, merchant, category FROM transactions {where}",
        params,
    ).fetchall()

    spend: dict[str, int] = defaultdict(int)
    counts: dict[str, int] = defaultdict(int)
    income = transfers = uncategorized = 0
    for r in rows:
        cat = r["category"]
        if cat == "Income":
            income += r["amount_cents"]
            continue
        if cat == "Transfers":
            transfers += r["amount_cents"]
            continue
        if cat is None:
            uncategorized += 1
        if group_by == "category":
            key = cat or UNCATEGORIZED
        elif group_by == "merchant":
            key = r["merchant"] or merchant_key(r["description"])
        else:
            key = r["txn_date"][:7]
        spend[key] -= r["amount_cents"]
        counts[key] += 1

    groups = [{group_by: k, "spend": round(spend[k] / 100, 2), "count": counts[k]} for k in spend]
    if group_by == "month":
        groups.sort(key=lambda g: g["month"])
    else:
        groups.sort(key=lambda g: (-g["spend"], g[group_by]))
    return {
        "group_by": group_by,
        "date_from": date_from.isoformat() if date_from else None,
        "date_to": date_to.isoformat() if date_to else None,
        "total_spend": round(sum(spend.values()) / 100, 2),
        "income": round(income / 100, 2),
        "net_transfers": round(transfers / 100, 2),
        "uncategorized_count": uncategorized,
        "excluded_categories": sorted(NON_SPEND),
        "groups": groups,
    }
