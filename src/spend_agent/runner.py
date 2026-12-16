"""Command-line entry points for the agent: `categorize` and `report`.

Both start the MCP server as a stdio subprocess and talk to it through an MCP
client, the same way any other MCP host would.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from pathlib import Path

from dotenv import load_dotenv
from mcp import Client, StdioServerParameters

from spend_agent.agent import Agent, Proposal, Steps, Tools, Tracer, approve_all
from spend_agent.llm import DEFAULT_BATCH, from_env


def cli_approver(
    ask: Callable[[str], str] = input, show: Callable[[str], None] = print
) -> Callable[[str, list[Proposal]], list[Proposal]]:
    """Show proposed changes as a numbered table and ask the user.
    Answers: y = all, n = none, or numbers to skip ("3,7")."""

    def approve(title: str, items: list[Proposal]) -> list[Proposal]:
        show(f"\n{title}")
        show(f"{'#':>3}  {'merchant':<28} {'category':<22} {'rows':>4} {'total':>10}  example")
        for i, p in enumerate(items, 1):
            rows = len(p.ids) if p.ids else p.reason
            example = p.examples[0] if p.examples else ""
            show(
                f"{i:>3}  {p.merchant[:28]:<28} {p.category:<22} {rows!s:>4} {p.total:>10.2f}"
                f"  {example[:40]}"
            )
        while True:
            answer = ask("Apply? [y]es / [n]o / numbers to skip (e.g. 3,7): ").strip().lower()
            if answer in ("y", "yes"):
                return items
            if answer in ("n", "no", ""):
                return []
            try:
                skip = {int(x) for x in answer.replace(" ", "").split(",") if x}
            except ValueError:
                show("Enter y, n, or comma-separated numbers.")
                continue
            if all(1 <= n <= len(items) for n in skip):
                return [p for i, p in enumerate(items, 1) if i not in skip]
            show(f"Numbers must be between 1 and {len(items)}.")

    return approve


def server_params(db: str, import_dir: str) -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "spend_agent.cli", "serve"],
        env={**os.environ, "SPEND_DB": db, "SPEND_IMPORT_DIR": import_dir},
    )


@asynccontextmanager
async def connect(db: str, import_dir: str):
    async with Client(server_params(db, import_dir)) as client:
        yield client


def _month_bounds(month: str) -> tuple[date, date]:
    first = date.fromisoformat(f"{month}-01")
    nxt = date(first.year + first.month // 12, first.month % 12 + 1, 1)
    return first, date.fromordinal(nxt.toordinal() - 1)


def _prev_month(month: str) -> str:
    first = date.fromisoformat(f"{month}-01")
    prev = date.fromordinal(first.toordinal() - 1)
    return prev.strftime("%Y-%m")


async def build_report(tools: Tools, month: str, top_merchants: int = 10) -> str:
    """Monthly spend report in Markdown, built only from spend_summary tool calls."""
    start, end = _month_bounds(month)
    pstart, pend = _month_bounds(_prev_month(month))
    cur = await tools.call(
        "spend_summary",
        {"group_by": "category", "date_from": start.isoformat(), "date_to": end.isoformat()},
    )
    prev = await tools.call(
        "spend_summary",
        {"group_by": "category", "date_from": pstart.isoformat(), "date_to": pend.isoformat()},
    )
    merchants = await tools.call(
        "spend_summary",
        {"group_by": "merchant", "date_from": start.isoformat(), "date_to": end.isoformat()},
    )
    before = {g["category"]: g["spend"] for g in prev["groups"]}

    lines = [f"# Spend report {month}", ""]
    lines += [
        f"- Total spend: ${cur['total_spend']:,.2f} (previous month ${prev['total_spend']:,.2f})",
        f"- Income: ${cur['income']:,.2f}",
        f"- Net transfers: ${cur['net_transfers']:,.2f} (not counted as spend)",
    ]
    if cur["uncategorized_count"]:
        lines.append(
            f"- {cur['uncategorized_count']} transactions are still uncategorized and "
            "appear as Uncategorized below."
        )
    lines += [
        "",
        "## By category",
        "",
        "| Category | Spend | Rows | Previous month | Change |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for g in cur["groups"]:
        p = before.get(g["category"], 0.0)
        lines.append(
            f"| {g['category']} | {g['spend']:,.2f} | {g['count']} | {p:,.2f} | "
            f"{g['spend'] - p:+,.2f} |"
        )
    lines += [
        "",
        f"## Top {top_merchants} merchants",
        "",
        "| Merchant | Spend | Rows |",
        "| --- | ---: | ---: |",
    ]
    for g in merchants["groups"][:top_merchants]:
        lines.append(f"| {g['merchant']} | {g['spend']:,.2f} | {g['count']} |")
    return "\n".join(lines) + "\n"


def _default_trace() -> Path:
    return Path("traces") / f"run-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S')}.jsonl"


async def _categorize(args) -> int:
    llm = from_env(args.provider)
    tracer = Tracer(args.trace or _default_trace())
    async with connect(args.db, args.import_dir) as client:
        steps = Steps(args.max_steps, tracer)
        tools = Tools(client, steps)
        if args.import_csv:
            res = await tools.call("import_csv", {"path": args.import_csv})
            print(
                f"imported {res['rows_inserted']} new rows ({res['rows_duplicate']} already "
                f"stored, {res['error_count']} errors)"
            )
        approve = approve_all if args.yes else cli_approver()
        agent = Agent(
            tools,
            llm,
            profile=args.profile,
            approve=approve,
            batch_size=args.batch_size or DEFAULT_BATCH.get(llm.name, 40),
        )
        result = await agent.run()
    s = result.summary()
    print(
        f"\nrules applied: {s['rules_applied']}, sent to LLM: {s['uncategorized']} rows in "
        f"{s['merchants']} merchants, written: {s['written_rows']}, needs review: "
        f"{s['review_rows']}"
    )
    print(
        f"LLM calls: {s['llm_calls']} ({s['input_tokens']} in / {s['output_tokens']} out "
        f"tokens), steps: {s['steps']}, trace: {tracer.path}"
    )
    if result.stopped:
        print(f"stopped early: {result.stopped}")
        return 1
    return 0


async def _report(args) -> int:
    async with connect(args.db, args.import_dir) as client:
        tools = Tools(client, Steps(20, Tracer()))
        text = await build_report(tools, args.month)
    out = Path(args.out) / f"{args.month}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)
    print(text)
    print(f"wrote {out}")
    return 0


def _common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--db", default=os.environ.get("SPEND_DB", "data/spend.db"))
    p.add_argument("--import-dir", default=os.environ.get("SPEND_IMPORT_DIR", "."))


def categorize_main(argv: list[str]) -> int:
    load_dotenv(Path.cwd() / ".env")
    p = argparse.ArgumentParser(prog="spend-agent categorize")
    _common(p)
    p.add_argument("--import", dest="import_csv", help="CSV to import first (in the import dir)")
    p.add_argument("--profile", choices=["personal", "business"], default="personal")
    p.add_argument(
        "--provider",
        choices=["gemini", "ollama"],
        default=None,
        help="default: LLM_PROVIDER from the environment, else gemini",
    )
    p.add_argument("--yes", action="store_true", help="approve all changes without asking")
    p.add_argument("--max-steps", type=int, default=200)
    p.add_argument("--batch-size", type=int, help="merchants per LLM call (default per provider)")
    p.add_argument("--trace", type=Path)
    return asyncio.run(_categorize(p.parse_args(argv)))


def report_main(argv: list[str]) -> int:
    load_dotenv(Path.cwd() / ".env")
    p = argparse.ArgumentParser(prog="spend-agent report")
    _common(p)
    p.add_argument("--month", required=True, help="YYYY-MM")
    p.add_argument("--out", default="reports")
    return asyncio.run(_report(p.parse_args(argv)))
