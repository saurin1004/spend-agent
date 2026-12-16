# spend-agent

A tool-using agent and an MCP server that categorize bank transactions and write
monthly spend reports, for one person or a small business. Accuracy is measured
against a labeled set of synthetic transactions.

Work in progress. See [docs/spec.md](docs/spec.md) for the plan.

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
cp .env.example .env
```

## Tests

```bash
.venv/bin/ruff check . && .venv/bin/pytest
```
