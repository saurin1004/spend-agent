import asyncio
import json

import pytest
from mcp import Client

from spend_agent.agent import (
    NEEDS_REVIEW,
    Agent,
    Steps,
    ToolCallError,
    Tools,
    Tracer,
    parse_reply,
)
from spend_agent.llm import FakeProvider, LLMError
from spend_agent.server import build_server
from spend_agent.store import Store
from spend_agent.synth import generate, write_bank_csv


def truth_by_descriptor(rows):
    # Import collapses repeated spaces, so key on the cleaned descriptor.
    return {" ".join(r.description.split()): (r.merchant, r.category) for r in rows}


def oracle(truth, confidence=0.9, drop=(), category_override=None):
    """A fake LLM that answers from the generator's ground truth."""

    def respond(system, user):
        results = []
        for item in json.loads(user)["items"]:
            if item["key"] in drop:
                continue
            merchant, category = truth[item["descriptors"][0]]
            results.append(
                {
                    "key": item["key"],
                    "merchant": merchant,
                    "category": (category_override or {}).get(merchant, category),
                    "confidence": confidence,
                }
            )
        return json.dumps({"results": results})

    return respond


@pytest.fixture
def setup(tmp_path):
    rows = generate("personal", months=2)
    write_bank_csv(rows, tmp_path / "bank.csv")
    store = Store()
    store.import_csv(tmp_path / "bank.csv")
    return store, build_server(store, tmp_path), rows, tmp_path


def run_agent(server, llm, max_steps=200, trace=None, **kw):
    async def go():
        async with Client(server) as client:
            steps = Steps(max_steps, Tracer(trace))
            agent = Agent(
                Tools(client, steps, sleep=lambda s: None), llm, sleep=lambda s: None, **kw
            )
            return await agent.run(), steps.tracer

    return asyncio.run(go())


def test_categorizes_everything_with_one_llm_call_per_batch(setup):
    store, server, rows, tmp = setup
    llm = FakeProvider(oracle(truth_by_descriptor(rows)))
    result, tracer = run_agent(server, llm, batch_size=25, trace=tmp / "trace.jsonl")

    assert result.stopped is None
    assert result.uncategorized == len(rows)
    assert result.merchants < len(rows) / 2
    assert result.llm_calls == len(llm.calls) == -(-result.merchants // 25)
    assert result.written_rows == len(rows)
    assert store.count(uncategorized_only=True) == 0
    truth = truth_by_descriptor(rows)
    stored = store.search(limit=500)
    assert len(stored) == len(rows)
    assert all(t.category == truth[t.description][1] for t in stored)

    lines = [json.loads(line) for line in (tmp / "trace.jsonl").read_text().splitlines()]
    assert len(lines) == len(tracer.events)
    assert {e["type"] for e in lines} >= {"tool", "llm", "done"}
    assert all("latency_ms" in e for e in lines if e["type"] in ("tool", "llm"))
    assert lines[-1]["written_rows"] == len(rows)
    # Writes are grouped by (merchant, category), so fewer calls than merchant keys.
    writes = sum(e["type"] == "tool" and e["name"] == "set_category" for e in lines)
    assert writes == len({(p.merchant, p.category) for p in result.proposals})
    assert writes < result.merchants


def test_rules_run_first_and_shrink_llm_work(setup):
    store, server, rows, _ = setup
    store.add_rule("STARBUCKS", "Dining", merchant="Starbucks")
    store.add_rule("TRADER JOE", "Groceries", merchant="Trader Joe's")
    expected = sum("STARBUCKS" in r.description or "TRADER JOE" in r.description for r in rows)
    llm = FakeProvider(oracle(truth_by_descriptor(rows)))
    result, _ = run_agent(server, llm)
    assert result.rules_applied == expected > 0
    assert result.uncategorized == len(rows) - expected
    assert "STARBUCKS" not in "".join(u for _, u in llm.calls)


def test_nothing_written_without_approval(setup):
    store, server, rows, _ = setup
    asked = []

    def deny(title, items):
        asked.append((title, len(items)))
        return []

    result, _ = run_agent(server, FakeProvider(oracle(truth_by_descriptor(rows))), approve=deny)
    assert asked and asked[-1][0].startswith("Set categories on")
    assert result.written_rows == 0
    assert store.count(uncategorized_only=True) == len(rows)


def test_partial_approval_writes_only_accepted(setup):
    store, server, rows, _ = setup

    def only_dining(title, items):
        return [p for p in items if p.category == "Dining"]

    result, _ = run_agent(
        server, FakeProvider(oracle(truth_by_descriptor(rows))), approve=only_dining
    )
    dining = sum(r.category == "Dining" for r in rows)
    assert result.written_rows == dining
    assert store.count(category="Dining") == dining
    assert store.count(uncategorized_only=True) == len(rows) - dining


def test_low_confidence_and_unknown_categories_go_to_review(setup):
    store, server, rows, _ = setup
    llm = FakeProvider(oracle(truth_by_descriptor(rows), confidence=0.3))
    result, _ = run_agent(server, llm)
    assert result.written_rows == 0
    assert result.review_rows == len(rows)
    assert all(
        p.category == NEEDS_REVIEW and "low confidence" in p.reason for p in result.proposals
    )

    llm = FakeProvider(
        oracle(truth_by_descriptor(rows), category_override={"Netflix": "Streaming"})
    )
    result, _ = run_agent(server, llm)
    netflix = [p for p in result.proposals if p.merchant == "Netflix"]
    assert netflix and all(p.category == NEEDS_REVIEW for p in netflix)


def test_skipped_keys_are_asked_again_once(setup):
    store, server, rows, _ = setup
    truth = truth_by_descriptor(rows)
    first = {"done": False}

    def flaky(system, user):
        keys = [i["key"] for i in json.loads(user)["items"]]
        if not first["done"]:
            first["done"] = True
            return oracle(truth, drop=set(keys[:3]))(system, user)
        return oracle(truth)(system, user)

    llm = FakeProvider(flaky)
    result, _ = run_agent(server, llm, batch_size=1000)
    assert len(llm.calls) == 2
    assert len(json.loads(llm.calls[1][1])["items"]) == 3
    assert store.count(uncategorized_only=True) == 0


def test_unparseable_reply_bisects_down_to_single_merchants(setup):
    store, server, rows, _ = setup
    llm = FakeProvider(lambda s, u: "not json")
    result, tracer = run_agent(server, llm, batch_size=1000, max_steps=400)
    # A batch of n merchants that never parses takes 2n - 1 calls, then goes to review.
    assert len(llm.calls) == 2 * result.merchants - 1
    assert result.review_rows == len(rows)
    assert result.written_rows == 0


def test_long_replies_cut_off_recover_by_splitting(setup):
    store, server, rows, _ = setup
    good = oracle(truth_by_descriptor(rows))

    def truncates_big_batches(system, user):
        reply = good(system, user)
        return reply[: len(reply) // 2] if len(json.loads(user)["items"]) > 8 else reply

    llm = FakeProvider(truncates_big_batches)
    result, tracer = run_agent(server, llm, batch_size=30)
    assert store.count(uncategorized_only=True) == 0
    assert result.review_rows == 0
    assert any(e["type"] == "llm_parse_error" for e in tracer.events)


def test_provider_failure_skips_batch_and_continues(setup):
    store, server, rows, _ = setup
    calls = []

    def respond(system, user):
        calls.append(1)
        if len(calls) == 1:
            raise LLMError("quota exhausted", retryable=False)
        return oracle(truth_by_descriptor(rows))(system, user)

    result, tracer = run_agent(server, FakeProvider(respond), batch_size=10)
    assert any(e["type"] == "batch_skipped" for e in tracer.events)
    assert result.provider_failed_rows == result.review_rows > 0
    assert result.review_rows > 0
    assert result.written_rows == len(rows) - result.review_rows


def test_step_limit_stops_the_run(setup):
    store, server, rows, _ = setup
    llm = FakeProvider(oracle(truth_by_descriptor(rows)))
    result, tracer = run_agent(server, llm, max_steps=4, batch_size=5)
    assert result.stopped and "step limit 4" in result.stopped
    assert result.steps == 4
    assert tracer.events[-2]["type"] == "stop"
    assert result.written_rows == 0


class FlakyClient:
    def __init__(self, client, failures):
        self.client, self.failures = client, failures

    async def call_tool(self, name, args):
        if self.failures:
            self.failures -= 1
            raise ConnectionError("pipe closed")
        return await self.client.call_tool(name, args)


def test_tools_retry_transport_errors_but_not_tool_errors(setup):
    _, server, _, _ = setup

    async def go():
        async with Client(server) as client:
            steps = Steps(10, Tracer())
            tools = Tools(FlakyClient(client, failures=2), steps, sleep=lambda s: None)
            out = await tools.call("list_categories")
            with pytest.raises(ToolCallError):
                await tools.call("get_transaction", {"id": 99999})
            return out, steps.tracer.events

    out, events = asyncio.run(go())
    assert len(out["categories"]) == 19
    assert [e["ok"] for e in events] == [False, False, True, False]


def test_parse_reply_handles_messy_output():
    keys = {"A", "B"}
    out = parse_reply(
        '{"results": [{"key": "A", "category": "Dining", "confidence": "0.8", "merchant": "X"},'
        ' {"key": "Z", "category": "Dining"}, {"key": "B", "category": "Coffee"}]}',
        keys,
    )
    assert out["A"]["confidence"] == 0.8
    assert "Z" not in out
    assert out["B"]["category"] == NEEDS_REVIEW and "Coffee" in out["B"]["reason"]
    assert (
        parse_reply('[{"key": "A", "category": "Income", "confidence": 2}]', keys)["A"][
            "confidence"
        ]
        == 1.0
    )
    with pytest.raises(ValueError):
        parse_reply('"text"', keys)
