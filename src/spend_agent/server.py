"""MCP server exposing the transaction store as tools.

Run over stdio with `spend-agent serve`. The database path comes from SPEND_DB
and CSV imports are limited to files under SPEND_IMPORT_DIR (default: the
working directory), so a model cannot ask the server to read arbitrary files.

Write tools are bounded: `set_category` takes at most MAX_BATCH ids per call and
`apply_rules` previews by default. Approval of bulk changes is the agent's job;
these limits cap the damage if an agent skips it.
"""

from __future__ import annotations

import functools
import os
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations

from spend_agent.categories import CATEGORIES, GUIDE
from spend_agent.reports import spend_summary as build_summary
from spend_agent.store import Store

MAX_BATCH = 200
PREVIEW_ROWS = 25

READ_ONLY = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)

INSTRUCTIONS = """Tools over a local SQLite store of bank transactions.
Amounts are in dollars; negative means money out. Categories must come from list_categories.
Preview with apply_rules(dry_run=true) before writing. set_category accepts at most
200 ids per call."""


def _expected_errors(fn: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    """Run the tool on the event loop thread (the SQLite connection belongs to it) and
    turn bad input into a ToolError, whose message the model gets to read and correct.
    Anything else is a crash and the SDK hides its details from the client."""

    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (ValueError, KeyError) as e:
            raise ToolError(str(e.args[0]) if e.args else repr(e)) from None

    return wrapper


def _date(value: str | None, name: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{name} must be YYYY-MM-DD, got {value!r}") from None


def _cents(dollars: float | None) -> int | None:
    return None if dollars is None else round(abs(dollars) * 100)


def build_server(store: Store, import_dir: str | Path = ".") -> MCPServer:
    import_root = Path(import_dir).resolve()
    mcp = MCPServer("spend-agent", instructions=INSTRUCTIONS)

    @mcp.tool(annotations=WRITE)
    @_expected_errors
    def import_csv(path: str) -> dict[str, Any]:
        """Import a bank CSV export (Date, Description, Amount or Debit/Credit columns).
        Rows already in the store are skipped. Path is relative to the import directory."""
        target = (import_root / path).resolve()
        if not target.is_relative_to(import_root):
            raise ValueError("path must be inside the import directory")
        if not target.is_file():
            raise ValueError(f"no such file: {path}")
        res = store.import_csv(target)
        return {
            "import_id": res.import_id,
            "rows_read": res.rows_read,
            "rows_inserted": res.rows_inserted,
            "rows_duplicate": res.rows_duplicate,
            "errors": res.errors[:20],
            "error_count": len(res.errors),
        }

    @mcp.tool(annotations=READ_ONLY)
    @_expected_errors
    def search_transactions(
        text: str | None = None,
        category: str | None = None,
        uncategorized_only: bool = False,
        date_from: str | None = None,
        date_to: str | None = None,
        min_amount: float | None = None,
        max_amount: float | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Find transactions. text matches description or merchant. Dates are YYYY-MM-DD,
        inclusive. Amount bounds compare absolute dollar values. Returns at most 500 rows;
        use offset to page."""
        filters = dict(
            text=text,
            category=category,
            uncategorized_only=uncategorized_only,
            date_from=_date(date_from, "date_from"),
            date_to=_date(date_to, "date_to"),
            min_amount_cents=_cents(min_amount),
            max_amount_cents=_cents(max_amount),
        )
        rows = store.search(**filters, limit=limit, offset=offset)
        return {
            "total": store.count(**filters),
            "offset": offset,
            "transactions": [t.to_dict() for t in rows],
        }

    @mcp.tool(annotations=READ_ONLY)
    @_expected_errors
    def get_transaction(id: int) -> dict[str, Any]:
        """One transaction with its category change history."""
        t = store.get(id)
        if t is None:
            raise ValueError(f"no transaction with id {id}")
        return {**t.to_dict(), "history": store.history(id)}

    @mcp.tool(annotations=READ_ONLY)
    @_expected_errors
    def list_categories() -> dict[str, Any]:
        """The fixed category list with a one-line definition of each."""
        return {"categories": [{"name": c, "definition": GUIDE[c]} for c in CATEGORIES]}

    @mcp.tool(annotations=WRITE)
    @_expected_errors
    def set_category(
        ids: list[int], category: str, source: str = "manual", merchant: str | None = None
    ) -> dict[str, Any]:
        """Set the category (and optionally a clean merchant name) on up to 200
        transactions. source is 'manual', 'llm' or 'rule'. Every change is logged."""
        if len(ids) > MAX_BATCH:
            raise ValueError(f"at most {MAX_BATCH} ids per call, got {len(ids)}")
        changed = store.set_category(ids, category, source=source, merchant=merchant)
        return {"changed": changed, "category": category}

    @mcp.tool(annotations=WRITE)
    @_expected_errors
    def add_rule(pattern: str, category: str, merchant: str | None = None) -> dict[str, Any]:
        """Add a rule: descriptions containing pattern (case-insensitive) get category.
        When several rules match, the longest pattern wins."""
        rule_id = store.add_rule(pattern, category, merchant)
        return {"rule_id": rule_id, "pattern": pattern, "category": category}

    @mcp.tool(annotations=READ_ONLY)
    @_expected_errors
    def list_rules() -> dict[str, Any]:
        """All categorization rules."""
        return {"rules": store.list_rules()}

    @mcp.tool(annotations=WRITE)
    @_expected_errors
    def apply_rules(dry_run: bool = True, include_categorized: bool = False) -> dict[str, Any]:
        """Apply rules to uncategorized transactions. With dry_run=true (the default)
        nothing is written and the result shows what would change."""
        matches = store.apply_rules(dry_run=dry_run, include_categorized=include_categorized)
        by_category: dict[str, int] = {}
        for m in matches:
            by_category[m["rule"]["category"]] = by_category.get(m["rule"]["category"], 0) + 1
        return {
            "dry_run": dry_run,
            "matched": len(matches),
            "by_category": by_category,
            "preview": [
                {
                    "id": m["txn"].id,
                    "description": m["txn"].description,
                    "from": m["txn"].category,
                    "to": m["rule"]["category"],
                    "rule": m["rule"]["pattern"],
                }
                for m in matches[:PREVIEW_ROWS]
            ],
        }

    @mcp.tool(annotations=READ_ONLY)
    @_expected_errors
    def spend_summary(
        group_by: str = "category",
        date_from: str | None = None,
        date_to: str | None = None,
        category: str | None = None,
    ) -> dict[str, Any]:
        """Spend totals grouped by 'category', 'merchant' or 'month'. Spend is money out
        minus refunds; Income and Transfers are reported separately, not as spend."""
        return build_summary(
            store,
            group_by=group_by,
            date_from=_date(date_from, "date_from"),
            date_to=_date(date_to, "date_to"),
            category=category,
        )

    return mcp


def main() -> int:
    load_dotenv(Path.cwd() / ".env")
    store = Store(os.environ.get("SPEND_DB", "data/spend.db"))
    server = build_server(store, os.environ.get("SPEND_IMPORT_DIR", "."))
    server.run("stdio")
    return 0
