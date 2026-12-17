"""Categorization agent.

The agent runs a fixed plan and does every read and write through the MCP
server's tools:

1. preview rules (apply_rules dry run), ask for approval, apply them
2. load the remaining uncategorized rows (search_transactions)
3. group rows by merchant key and ask the LLM about each merchant once,
   in batches, with the fixed category list and a "Needs Review" way out
4. show the proposed changes, ask for approval, write the approved ones
   (set_category, source="llm")

The LLM decides categories, not which tools to call. That keeps cost bounded
(one LLM call per batch of merchants), makes runs repeatable, and lets the eval
measure categorization rather than planning.

Guards: every tool and LLM call counts as a step and the run stops at
`max_steps`; LLM calls retry with backoff; a bad JSON reply is retried once and
then sent to review; every step is written to a JSONL trace.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from spend_agent.categories import CATEGORIES, GUIDE
from spend_agent.llm import LLMError, Provider, with_retries
from spend_agent.normalize import merchant_key

NEEDS_REVIEW = "Needs Review"
WRITE_CHUNK = 200  # the server's per-call limit for set_category
PAGE = 500  # the server's per-call limit for search_transactions


class StepLimitExceeded(RuntimeError):
    pass


class ToolCallError(RuntimeError):
    """The server rejected a tool call (bad input). Not retried."""


class Tracer:
    """Appends one JSON line per step. path=None keeps the events in memory only."""

    def __init__(self, path: Path | None = None):
        self.path = path
        self.events: list[dict] = []
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, event: dict) -> None:
        event = {"ts": datetime.now(UTC).isoformat(timespec="milliseconds"), **event}
        self.events.append(event)
        if self.path:
            with self.path.open("a") as f:
                f.write(json.dumps(event, default=str) + "\n")


def _short_args(args: dict) -> dict:
    out = {}
    for k, v in args.items():
        out[k] = f"<{len(v)} items>" if isinstance(v, list) and len(v) > 10 else v
    return out


class Steps:
    """Shared step budget and trace for tool and LLM calls."""

    def __init__(self, max_steps: int, tracer: Tracer):
        self.max_steps = max_steps
        self.used = 0
        self.tracer = tracer

    def take(self, kind: str, name: str) -> int:
        if self.used >= self.max_steps:
            self.tracer.write(
                {
                    "step": self.used,
                    "type": "stop",
                    "reason": "step limit",
                    "next": f"{kind}:{name}",
                }
            )
            raise StepLimitExceeded(f"step limit {self.max_steps} reached before {kind} {name}")
        self.used += 1
        return self.used


class Tools:
    """Calls MCP tools through a connected client, with tracing, a step budget and
    retries for transport failures. A tool error result raises ToolCallError."""

    def __init__(
        self,
        client: Any,
        steps: Steps,
        attempts: int = 3,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.client = client
        self.steps = steps
        self.attempts = attempts
        self.sleep = sleep

    async def call(self, name: str, args: dict | None = None) -> dict:
        args = args or {}
        step = self.steps.take("tool", name)
        for attempt in range(1, self.attempts + 1):
            start = time.perf_counter()
            event = {
                "step": step,
                "type": "tool",
                "name": name,
                "args": _short_args(args),
                "attempt": attempt,
            }
            try:
                res = await self.client.call_tool(name, args)
            except Exception as e:  # transport failure: the call may not have reached the server
                ms = round((time.perf_counter() - start) * 1000)
                self.steps.tracer.write({**event, "ok": False, "error": repr(e), "latency_ms": ms})
                if attempt == self.attempts:
                    raise
                self.sleep(0.5 * 2 ** (attempt - 1))
                continue
            ms = round((time.perf_counter() - start) * 1000)
            if res.is_error:
                text = res.content[0].text if res.content else "tool error"
                self.steps.tracer.write({**event, "ok": False, "error": text, "latency_ms": ms})
                raise ToolCallError(text)
            data = res.structured_content or {}
            self.steps.tracer.write(
                {
                    **event,
                    "ok": True,
                    "latency_ms": ms,
                    "result_bytes": len(json.dumps(data, default=str)),
                }
            )
            return data
        raise AssertionError("unreachable")


@dataclass
class Proposal:
    key: str
    merchant: str
    category: str
    confidence: float
    ids: list[int]
    total: float  # signed dollars across the rows
    examples: list[str]
    reason: str = ""


@dataclass
class RunResult:
    rules_matched: int = 0
    rules_applied: int = 0
    uncategorized: int = 0
    merchants: int = 0
    proposals: list[Proposal] = field(default_factory=list)
    approved_rows: int = 0
    written_rows: int = 0
    review_rows: int = 0
    provider_failed_rows: int = 0  # in batches the provider never answered (also in review)
    llm_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    steps: int = 0
    stopped: str | None = None

    def summary(self) -> dict:
        d = asdict(self)
        d.pop("proposals")
        return d


# approve(title, items) -> the items the human accepted
Approver = Callable[[str, list[Proposal]], list[Proposal]]


def approve_all(title: str, items: list[Proposal]) -> list[Proposal]:
    return items


def build_system_prompt(profile: str) -> str:
    lines = "\n".join(f"- {c}: {GUIDE[c]}" for c in CATEGORIES)
    who = "a small business" if profile == "business" else "one person's household"
    return f"""You categorize bank transactions for {who}.
Each item is one merchant, identified by a key built from its raw bank descriptors.

Categories (use the name exactly):
{lines}

For each item return:
- key: copied exactly from the input
- merchant: the merchant's common name, e.g. "Blue Bottle Coffee", "Amazon", "Verizon"
- category: one category name from the list, or "{NEEDS_REVIEW}" if the descriptors do
  not tell you what was bought
- confidence: 0 to 1

Money in from a merchant you would otherwise pay (a refund or a reversed fee) keeps
that merchant's category. Reply with only a JSON object: {{"results": [...]}}"""


def build_user_prompt(groups: list[dict]) -> str:
    items = [
        {
            "key": g["key"],
            "descriptors": g["examples"],
            "rows": len(g["ids"]),
            "amounts": g["amounts"],
        }
        for g in groups
    ]
    return json.dumps({"items": items}, indent=1)


def parse_reply(text: str, keys: set[str]) -> dict[str, dict]:
    """Map key -> {merchant, category, confidence}. Raises ValueError on unusable JSON.
    Unknown keys are dropped; unknown categories become Needs Review."""
    data = json.loads(text)
    results = data.get("results", data) if isinstance(data, dict) else data
    if not isinstance(results, list):
        raise ValueError("reply has no results list")
    out: dict[str, dict] = {}
    for r in results:
        if not isinstance(r, dict) or r.get("key") not in keys:
            continue
        category = str(r.get("category", ""))
        reason = ""
        if category not in CATEGORIES and category != NEEDS_REVIEW:
            reason = f"model answered unknown category {category!r}"
            category = NEEDS_REVIEW
        try:
            confidence = float(r.get("confidence", 0))
        except (TypeError, ValueError):
            confidence = 0.0
        out[r["key"]] = {
            "merchant": str(r.get("merchant") or r["key"]).strip()[:80],
            "category": category,
            "confidence": max(0.0, min(1.0, confidence)),
            "reason": reason,
        }
    return out


class Agent:
    def __init__(
        self,
        tools: Tools,
        llm: Provider,
        profile: str = "personal",
        approve: Approver = approve_all,
        batch_size: int = 40,
        min_confidence: float = 0.5,
        llm_attempts: int = 4,
        llm_base_delay: float = 2.0,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.tools = tools
        self.llm = llm
        self.profile = profile
        self.approve = approve
        self.batch_size = batch_size
        self.min_confidence = min_confidence
        self.llm_attempts = llm_attempts
        self.llm_base_delay = llm_base_delay
        self.sleep = sleep
        self.result = RunResult()

    @property
    def tracer(self) -> Tracer:
        return self.tools.steps.tracer

    async def run(self) -> RunResult:
        try:
            await self.apply_rules()
            groups = await self.load_uncategorized()
            proposals = self.categorize(groups)
            await self.write(proposals)
        except StepLimitExceeded as e:
            self.result.stopped = str(e)
        self.result.steps = self.tools.steps.used
        self.tracer.write({"type": "done", **self.result.summary()})
        return self.result

    async def apply_rules(self) -> None:
        preview = await self.tools.call("apply_rules", {"dry_run": True})
        self.result.rules_matched = preview["matched"]
        if not preview["matched"]:
            return
        items = [
            Proposal(
                key=f"rules -> {cat}",
                merchant="",
                category=cat,
                confidence=1.0,
                ids=[],
                total=0.0,
                examples=[p["description"] for p in preview["preview"] if p["to"] == cat][:3],
                reason=f"{n} rows",
            )
            for cat, n in preview["by_category"].items()
        ]
        accepted = self.approve(f"Apply rules to {preview['matched']} transactions?", items)
        if len(accepted) == len(items):
            applied = await self.tools.call("apply_rules", {"dry_run": False})
            self.result.rules_applied = applied["matched"]

    async def load_uncategorized(self) -> list[dict]:
        rows, offset = [], 0
        while True:
            page = await self.tools.call(
                "search_transactions", {"uncategorized_only": True, "limit": PAGE, "offset": offset}
            )
            rows += page["transactions"]
            offset += PAGE
            if offset >= page["total"]:
                break
        self.result.uncategorized = len(rows)
        groups: dict[str, dict] = {}
        for t in rows:
            g = groups.setdefault(
                merchant_key(t["description"]),
                {"ids": [], "examples": [], "amounts": [], "total": 0.0},
            )
            g["ids"].append(t["id"])
            g["total"] += t["amount"]
            if t["description"] not in g["examples"] and len(g["examples"]) < 3:
                g["examples"].append(t["description"])
            if len(g["amounts"]) < 4:
                g["amounts"].append(t["amount"])
        self.result.merchants = len(groups)
        return [{"key": k, **g} for k, g in sorted(groups.items())]

    def ask_llm(self, groups: list[dict]) -> dict[str, dict]:
        """Ask about a batch of merchants. Keys the model skipped are asked again once.
        A reply that is not usable JSON is not resent as is (at temperature 0 it would
        fail the same way, usually because the reply was too long): the batch is split
        in half and each half is asked separately, down to single merchants."""
        keys = {g["key"] for g in groups}
        try:
            answers = parse_reply(self._complete(groups), keys)
        except ValueError as e:
            self.tracer.write(
                {"type": "llm_parse_error", "error": str(e)[:200], "keys": len(groups)}
            )
            if len(groups) == 1:
                return {}
            mid = len(groups) // 2
            return self.ask_llm(groups[:mid]) | self.ask_llm(groups[mid:])
        missing = [g for g in groups if g["key"] not in answers]
        if missing:
            self.tracer.write({"type": "llm_missing_keys", "keys": len(missing)})
            try:
                answers |= parse_reply(self._complete(missing), {g["key"] for g in missing})
            except ValueError as e:
                self.tracer.write(
                    {"type": "llm_parse_error", "error": str(e)[:200], "keys": len(missing)}
                )
        return answers

    def _complete(self, groups: list[dict]) -> str:
        step = self.tools.steps.take("llm", self.llm.name)
        system, user = build_system_prompt(self.profile), build_user_prompt(groups)
        start = time.perf_counter()
        event = {
            "step": step,
            "type": "llm",
            "provider": self.llm.name,
            "model": self.llm.model,
            "items": len(groups),
        }

        def on_retry(attempt: int, err: LLMError) -> None:
            self.tracer.write({**event, "ok": False, "attempt": attempt, "error": str(err)[:300]})

        try:
            res = with_retries(
                lambda: self.llm.complete(system, user),
                attempts=self.llm_attempts,
                base_delay=self.llm_base_delay,
                sleep=self.sleep,
                on_retry=on_retry,
            )
        except LLMError as e:
            ms = round((time.perf_counter() - start) * 1000)
            self.tracer.write({**event, "ok": False, "error": str(e)[:300], "latency_ms": ms})
            raise
        ms = round((time.perf_counter() - start) * 1000)
        self.result.llm_calls += 1
        self.result.input_tokens += res.input_tokens
        self.result.output_tokens += res.output_tokens
        self.tracer.write(
            {
                **event,
                "ok": True,
                "latency_ms": ms,
                "model": res.model or self.llm.model,
                "input_tokens": res.input_tokens,
                "output_tokens": res.output_tokens,
            }
        )
        return res.text

    def categorize(self, groups: list[dict]) -> list[Proposal]:
        proposals = []
        for i in range(0, len(groups), self.batch_size):
            batch = groups[i : i + self.batch_size]
            try:
                answers = self.ask_llm(batch)
            except LLMError as e:
                # The provider is down or refusing: leave this batch for review, keep going.
                answers = {}
                self.result.provider_failed_rows += sum(len(g["ids"]) for g in batch)
                self.tracer.write(
                    {"type": "batch_skipped", "error": str(e)[:300], "keys": len(batch)}
                )
            for g in batch:
                a = answers.get(
                    g["key"],
                    {
                        "merchant": g["key"],
                        "category": NEEDS_REVIEW,
                        "confidence": 0.0,
                        "reason": "no answer from model",
                    },
                )
                category, reason = a["category"], a["reason"]
                if category != NEEDS_REVIEW and a["confidence"] < self.min_confidence:
                    reason = f"low confidence {a['confidence']:.2f} for {category}"
                    category = NEEDS_REVIEW
                proposals.append(
                    Proposal(
                        key=g["key"],
                        merchant=a["merchant"],
                        category=category,
                        confidence=a["confidence"],
                        ids=g["ids"],
                        total=round(g["total"], 2),
                        examples=g["examples"],
                        reason=reason,
                    )
                )
        self.result.proposals = proposals
        return proposals

    async def write(self, proposals: list[Proposal]) -> None:
        ready = [p for p in proposals if p.category != NEEDS_REVIEW]
        self.result.review_rows = sum(len(p.ids) for p in proposals if p.category == NEEDS_REVIEW)
        if not ready:
            return
        rows = sum(len(p.ids) for p in ready)
        accepted = self.approve(f"Set categories on {rows} transactions?", ready)
        self.result.approved_rows = sum(len(p.ids) for p in accepted)
        # Several keys often resolve to one merchant ("WHOLEFDS SAN", "WHOLE FOODS
        # MARKET"); write each (merchant, category) pair in as few calls as possible.
        grouped: dict[tuple[str, str], list[int]] = {}
        for p in accepted:
            grouped.setdefault((p.merchant, p.category), []).extend(p.ids)
        for (merchant, category), ids in grouped.items():
            for i in range(0, len(ids), WRITE_CHUNK):
                res = await self.tools.call(
                    "set_category",
                    {
                        "ids": ids[i : i + WRITE_CHUNK],
                        "category": category,
                        "source": "llm",
                        "merchant": merchant,
                    },
                )
                self.result.written_rows += res["changed"]
