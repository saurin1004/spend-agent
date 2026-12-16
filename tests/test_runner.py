import asyncio

import pytest
from mcp import Client

from spend_agent.agent import Proposal, Steps, Tools, Tracer
from spend_agent.runner import build_report, cli_approver
from spend_agent.server import build_server
from spend_agent.store import Store


def proposals(n):
    return [
        Proposal(
            key=f"K{i}",
            merchant=f"M{i}",
            category="Dining",
            confidence=0.9,
            ids=[i],
            total=-10.0,
            examples=[f"DESC {i}"],
        )
        for i in range(1, n + 1)
    ]


def approver(*answers):
    answers, shown = list(answers), []
    return cli_approver(ask=lambda prompt: answers.pop(0), show=shown.append), shown


@pytest.mark.parametrize(
    "answer,kept", [("y", [1, 2, 3, 4]), ("n", []), ("", []), ("2, 4", [1, 3])]
)
def test_cli_approver_answers(answer, kept):
    approve, shown = approver(answer)
    out = approve("Set categories?", proposals(4))
    assert [int(p.key[1:]) for p in out] == kept
    assert any("M3" in line for line in shown)


def test_cli_approver_reprompts_on_bad_input():
    approve, shown = approver("maybe", "9", "1")
    assert [p.key for p in approve("t", proposals(2))] == ["K2"]
    assert any("between 1 and 2" in line for line in shown)


CSV = """Date,Description,Amount
02/03/2025,STARBUCKS,-5.00
02/20/2025,AMZN Mktp US*1,-100.00
03/01/2025,ACME PAYROLL,2900.00
03/02/2025,STARBUCKS,-7.50
03/05/2025,AMZN Mktp US*2,-40.00
03/09/2025,CHASE CREDIT CRD AUTOPAY,-500.00
03/12/2025,MYSTERY 1,-3.00
"""


def test_build_report(tmp_path):
    (tmp_path / "bank.csv").write_text(CSV)
    store = Store()
    store.import_csv(tmp_path / "bank.csv")
    for pattern, cat, merchant in [
        ("STARBUCKS", "Dining", "Starbucks"),
        ("AMZN", "Shopping", "Amazon"),
        ("PAYROLL", "Income", None),
        ("CHASE", "Transfers", None),
    ]:
        store.add_rule(pattern, cat, merchant)
    store.apply_rules(dry_run=False)

    async def go():
        async with Client(build_server(store, tmp_path)) as client:
            return await build_report(Tools(client, Steps(10, Tracer())), "2025-03")

    text = asyncio.run(go())
    assert text.startswith("# Spend report 2025-03")
    assert "Total spend: $50.50 (previous month $105.00)" in text
    assert "Income: $2,900.00" in text
    assert "| Shopping | 40.00 | 1 | 100.00 | -60.00 |" in text
    assert "| Dining | 7.50 | 1 | 5.00 | +2.50 |" in text
    assert "1 transactions are still uncategorized" in text
    assert "| Amazon | 40.00 | 1 |" in text
