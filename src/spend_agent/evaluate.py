"""Measure categorization accuracy on the labeled set.

For each profile, the labeled rows are written as a bank CSV, imported into a
fresh in-memory store, and categorized by the agent with no rules and every
change approved. Each stored row is then compared with its label.

Metrics:
- accuracy: correct / all rows (a row sent to review counts as not correct)
- precision: correct / rows the agent decided (review rows excluded)
- review rate: rows sent to review / all rows
- per-category recall, the most common confusions, LLM calls, tokens, wall time
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import tempfile
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

from dotenv import load_dotenv
from mcp import Client

from spend_agent.agent import NEEDS_REVIEW, Agent, Steps, Tools, Tracer
from spend_agent.llm import DEFAULT_BATCH, Provider, from_env
from spend_agent.server import build_server
from spend_agent.store import Store
from spend_agent.synth import SynthTxn, write_bank_csv

EVAL_DIR = Path(__file__).resolve().parents[2] / "eval"
LABELED = EVAL_DIR / "labeled.csv"
HARD = EVAL_DIR / "hard.csv"


@dataclass(frozen=True)
class LabeledTxn(SynthTxn):
    # What makes the row hard (hard set only). A label of "Needs Review" means the
    # descriptor does not say what was bought; the right outcome is review.
    kind: str = ""


def load_labeled(path: Path = LABELED) -> dict[str, list[LabeledTxn]]:
    by_profile: dict[str, list[LabeledTxn]] = defaultdict(list)
    with path.open() as f:
        for r in csv.DictReader(f):
            by_profile[r["profile"]].append(
                LabeledTxn(
                    date=date.fromisoformat(r["date"]),
                    description=r["description"],
                    amount_cents=round(float(r["amount"]) * 100),
                    merchant=r["merchant"],
                    category=r["category"],
                    kind=r.get("kind", ""),
                )
            )
    return dict(by_profile)


def _key(when: str, description: str, amount: float) -> tuple[str, str, int]:
    return when, " ".join(description.split()).upper(), round(amount * 100)


async def eval_profile(
    profile: str,
    rows: list[LabeledTxn],
    llm: Provider,
    batch_size: int,
    max_steps: int,
    trace: Path | None,
    llm_attempts: int = 4,
    llm_base_delay: float = 2.0,
) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        write_bank_csv(sorted(rows, key=lambda r: (r.date, r.description)), Path(tmp) / "bank.csv")
        store = Store()
        store.import_csv(Path(tmp) / "bank.csv")
        start = time.perf_counter()
        async with Client(build_server(store, tmp)) as client:
            steps = Steps(max_steps, Tracer(trace))
            agent = Agent(
                Tools(client, steps),
                llm,
                profile=profile,
                batch_size=batch_size,
                llm_attempts=llm_attempts,
                llm_base_delay=llm_base_delay,
            )
            result = await agent.run()
        seconds = time.perf_counter() - start

    labels: dict[tuple, list[LabeledTxn]] = defaultdict(list)
    for r in rows:
        labels[_key(r.date.isoformat(), r.description, r.amount_cents / 100)].append(r)
    stored = store.search(limit=500)
    assert len(stored) == len(rows), "every labeled row should be imported"

    correct = review = correct_decided = 0
    per_cat: dict[str, Counter] = defaultdict(Counter)
    per_kind: dict[str, Counter] = defaultdict(Counter)
    confusions: Counter = Counter()
    for t in stored:
        label = labels[_key(t.txn_date.isoformat(), t.description, t.amount_cents / 100)].pop()
        truth, got = label.category, t.category or NEEDS_REVIEW
        per_cat[truth]["rows"] += 1
        per_kind[label.kind]["rows"] += 1
        if got == NEEDS_REVIEW:
            review += 1
            per_cat[truth]["review"] += 1
        if got == truth:
            correct += 1
            correct_decided += got != NEEDS_REVIEW
            per_cat[truth]["correct"] += 1
            per_kind[label.kind]["correct"] += 1
        else:
            confusions[(truth, got, t.description)] += 1
    n = len(stored)
    decided = n - review
    return {
        "profile": profile,
        "rows": n,
        "merchant_keys": result.merchants,
        "accuracy": round(correct / n, 4),
        "precision": round(correct_decided / decided, 4) if decided else None,
        "review_rate": round(review / n, 4),
        "provider_failed_rows": result.provider_failed_rows,
        "llm_calls": result.llm_calls,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "steps": result.steps,
        "seconds": round(seconds, 1),
        "stopped": result.stopped,
        "per_category": {
            c: {
                "rows": v["rows"],
                "recall": round(v["correct"] / v["rows"], 3),
                "review": v["review"],
            }
            for c, v in sorted(per_cat.items())
        },
        "per_kind": {
            k: {"rows": v["rows"], "accuracy": round(v["correct"] / v["rows"], 3)}
            for k, v in sorted(per_kind.items())
            if k
        },
        "errors": [
            {"truth": t, "predicted": p, "description": d, "count": k}
            for (t, p, d), k in confusions.most_common()
        ],
    }


def to_markdown(run: dict) -> str:
    lines = [
        f"## {run.get('set', 'labeled')}: {run['provider']} / {run['model']} ({run['date']})",
        "",
        "| Profile | Rows | Accuracy | Precision | Review rate | LLM calls | Tokens in/out"
        " | Time |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for p in run["profiles"]:
        prec = f"{p['precision']:.1%}" if p["precision"] is not None else "n/a"
        lines.append(
            f"| {p['profile']} | {p['rows']} | {p['accuracy']:.1%} | {prec} | "
            f"{p['review_rate']:.1%} | {p['llm_calls']} | {p['input_tokens']}/"
            f"{p['output_tokens']} | {p['seconds']}s |"
        )
    kinds = sorted({k for p in run["profiles"] for k in p.get("per_kind", {})})
    if kinds:
        lines += [
            "",
            "| Kind | " + " | ".join(p["profile"] for p in run["profiles"]) + " |",
            "| --- |" + " ---: |" * len(run["profiles"]),
        ]
        for k in kinds:
            cells = []
            for p in run["profiles"]:
                v = p.get("per_kind", {}).get(k)
                cells.append(f"{v['accuracy']:.0%} of {v['rows']}" if v else "")
            lines.append(f"| {k} | " + " | ".join(cells) + " |")
    for p in run["profiles"]:
        if p.get("provider_failed_rows"):
            lines += [
                "",
                f"{p['profile']}: {p['provider_failed_rows']} rows were in batches the provider "
                "never answered; they count as review, not as model errors.",
            ]
    for p in run["profiles"]:
        if p["errors"]:
            lines += ["", f"Errors, {p['profile']}:", ""]
            lines += [
                f"- {e['description']}: expected {e['truth']}, got {e['predicted']}"
                for e in p["errors"][:15]
            ]
    return "\n".join(lines) + "\n"


async def _run(args) -> int:
    llm = from_env(args.provider)
    args.batch_size = args.batch_size or DEFAULT_BATCH.get(llm.name, 40)
    labeled = load_labeled(args.set)
    set_name = args.set.stem
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    profiles = []
    for profile in args.profiles:
        trace = Path("traces") / f"eval-{set_name}-{llm.name}-{profile}-{stamp}.jsonl"
        print(f"{profile}: {len(labeled[profile])} rows ...", flush=True)
        profiles.append(
            await eval_profile(
                profile,
                labeled[profile],
                llm,
                args.batch_size,
                args.max_steps,
                trace,
                llm_attempts=args.llm_attempts,
                llm_base_delay=args.llm_base_delay,
            )
        )
    run = {
        "provider": llm.name,
        "model": llm.model,
        "date": date.today().isoformat(),
        "set": set_name,
        "batch_size": args.batch_size,
        "profiles": profiles,
    }
    model = llm.model.replace(":", "_")
    out = Path(args.out) / f"{set_name}-{llm.name}-{model}-{stamp}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(run, indent=2))
    print(to_markdown(run))
    print(f"wrote {out}")
    return 0


def main(argv: list[str]) -> int:
    load_dotenv(Path.cwd() / ".env")
    p = argparse.ArgumentParser(prog="spend-agent eval")
    p.add_argument("--provider", choices=["gemini", "ollama"], default=None)
    p.add_argument(
        "--set", type=Path, default=LABELED, help="labeled CSV (eval/hard.csv for the hard set)"
    )
    p.add_argument(
        "--profiles", nargs="+", default=["personal", "business"], choices=["personal", "business"]
    )
    p.add_argument("--batch-size", type=int, help="merchants per LLM call (default per provider)")
    p.add_argument("--max-steps", type=int, default=300)
    p.add_argument("--llm-attempts", type=int, default=6, help="tries per LLM call")
    p.add_argument(
        "--llm-base-delay", type=float, default=10.0, help="first backoff in seconds, then doubles"
    )
    p.add_argument("--out", default="results")
    return asyncio.run(_run(p.parse_args(argv)))
