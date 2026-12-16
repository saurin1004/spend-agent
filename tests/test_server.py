import asyncio

import pytest
from mcp import Client

from spend_agent.server import MAX_BATCH, build_server
from spend_agent.store import Store

CSV = """Date,Description,Amount
01/02/2025,UBER *TRIP ABC123,-20.00
01/03/2025,UBER *EATS PENDING,-30.00
01/15/2025,ACME PAYROLL,2900.00
02/03/2025,AMZN Mktp US*123,-150.00
02/10/2025,NETFLIX.COM,-15.49
"""


@pytest.fixture
def env(tmp_path):
    imports = tmp_path / "imports"
    imports.mkdir()
    (imports / "bank.csv").write_text(CSV)
    (tmp_path / "secret.csv").write_text(CSV)
    store = Store()
    yield store, build_server(store, imports)
    store.close()


def call(server, *calls):
    """Run tool calls in order through an in-process MCP client; return the results."""

    async def run():
        async with Client(server) as client:
            return [await client.call_tool(name, args) for name, args in calls]

    return asyncio.run(run())


def test_lists_all_tools_with_read_only_hints(env):
    _, server = env

    async def run():
        async with Client(server) as client:
            return (await client.list_tools()).tools

    tools = {t.name: t for t in asyncio.run(run())}
    assert set(tools) == {
        "import_csv",
        "search_transactions",
        "get_transaction",
        "list_categories",
        "set_category",
        "add_rule",
        "list_rules",
        "apply_rules",
        "spend_summary",
    }
    assert tools["search_transactions"].annotations.read_only_hint is True
    assert tools["set_category"].annotations.read_only_hint is False


def test_import_then_search(env):
    _, server = env
    imp, again, found = call(
        server,
        ("import_csv", {"path": "bank.csv"}),
        ("import_csv", {"path": "bank.csv"}),
        ("search_transactions", {"text": "uber", "date_to": "2025-01-02"}),
    )
    assert imp.structured_content["rows_inserted"] == 5
    assert again.structured_content["rows_duplicate"] == 5
    out = found.structured_content
    assert out["total"] == 1
    assert out["transactions"][0]["amount"] == -20.0


def test_import_refuses_paths_outside_import_dir(env):
    _, server = env
    (res,) = call(server, ("import_csv", {"path": "../secret.csv"}))
    assert res.is_error
    assert "inside the import directory" in res.content[0].text


def test_categorize_flow_with_rules_preview_and_audit(env):
    store, server = env
    results = call(
        server,
        ("import_csv", {"path": "bank.csv"}),
        ("add_rule", {"pattern": "UBER *EATS", "category": "Dining", "merchant": "Uber Eats"}),
        ("add_rule", {"pattern": "UBER", "category": "Transportation"}),
        ("apply_rules", {}),
        ("apply_rules", {"dry_run": False}),
        (
            "set_category",
            {"ids": [4], "category": "Shopping", "source": "llm", "merchant": "Amazon"},
        ),
        ("get_transaction", {"id": 4}),
    )
    preview, applied, setcat, txn = (r.structured_content for r in results[3:])
    assert preview["dry_run"] and preview["matched"] == 2
    assert preview["by_category"] == {"Dining": 1, "Transportation": 1}
    assert applied["matched"] == 2
    assert setcat == {"changed": 1, "category": "Shopping"}
    assert txn["merchant"] == "Amazon"
    assert txn["history"][0]["source"] == "llm"
    assert store.count(uncategorized_only=True) == 2


def test_bad_input_comes_back_as_readable_error(env):
    _, server = env
    results = call(
        server,
        ("import_csv", {"path": "bank.csv"}),
        ("set_category", {"ids": [1], "category": "Coffee"}),
        ("set_category", {"ids": [1, 999], "category": "Dining"}),
        ("set_category", {"ids": list(range(MAX_BATCH + 1)), "category": "Dining"}),
        ("search_transactions", {"date_from": "Jan 5"}),
        ("get_transaction", {"id": 42}),
        ("spend_summary", {"group_by": "weekday"}),
    )
    errors = [r.content[0].text for r in results[1:]]
    assert all(r.is_error for r in results[1:])
    assert "unknown category" in errors[0]
    assert "999" in errors[1]
    assert f"at most {MAX_BATCH}" in errors[2]
    assert "YYYY-MM-DD" in errors[3]
    assert "no transaction" in errors[4]
    assert "group_by" in errors[5]


def test_spend_summary_and_categories(env):
    _, server = env
    _, rule, _, summary, cats = call(
        server,
        ("import_csv", {"path": "bank.csv"}),
        ("add_rule", {"pattern": "PAYROLL", "category": "Income"}),
        ("apply_rules", {"dry_run": False}),
        ("spend_summary", {"group_by": "month"}),
        ("list_categories", {}),
    )
    s = summary.structured_content
    assert s["income"] == 2900.0
    assert [(g["month"], g["spend"]) for g in s["groups"]] == [
        ("2025-01", 50.0),
        ("2025-02", 165.49),
    ]
    names = [c["name"] for c in cats.structured_content["categories"]]
    assert "Software & SaaS" in names and len(names) == 19


def test_serve_over_stdio(tmp_path):
    """The `spend-agent serve` command speaks MCP over stdio as a real subprocess."""
    import os
    import sys

    from mcp import StdioServerParameters

    (tmp_path / "bank.csv").write_text(CSV)
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "spend_agent.cli", "serve"],
        env={
            **os.environ,
            "SPEND_DB": str(tmp_path / "spend.db"),
            "SPEND_IMPORT_DIR": str(tmp_path),
        },
        cwd=str(tmp_path),
    )

    async def run():
        async with Client(params) as client:
            await client.call_tool("import_csv", {"path": "bank.csv"})
            return await client.call_tool("spend_summary", {})

    res = asyncio.run(run())
    assert res.structured_content["uncategorized_count"] == 5
    assert (tmp_path / "spend.db").exists()
