# spend-agent

A tool-using agent and an MCP server that categorize bank transactions and write
monthly spend reports, for one person or a small business. Accuracy is measured
against a labeled set of synthetic transactions. No real bank data is used.

Work in progress. See [docs/spec.md](docs/spec.md) for the plan.

## Status

| Component | State |
| --- | --- |
| Synthetic data generator | done |
| Labeled eval set (264 rows, reviewed) | done |
| CSV import and SQLite store | done |
| Merchant normalization, rules, spend summaries | done |
| MCP server (9 tools, stdio) | done |
| Categorization agent | not started |
| Accuracy eval | not started |

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
cp .env.example .env
```

## Generate data

```bash
.venv/bin/spend-agent synth --profile personal --out data/synthetic
.venv/bin/spend-agent synth --profile business --format debit_credit --out data/synthetic
```

Each run writes a bank-style CSV (no labels) and a labels CSV with the true
merchant and category. A year of data is about 800 rows for the personal profile
and 650 for the business profile, from 48 and 43 merchants. Descriptors look like
real card statements: `SQ *BLUE BOTTLE COFFEE OAKLAND CA`, `AMZN Mktp US*2K3L45TR1`,
`VZWRLSS*APOCC VISB`. The labeled eval set is described in [eval/README.md](eval/README.md).

## MCP server

```bash
SPEND_DB=data/spend.db SPEND_IMPORT_DIR=data/synthetic .venv/bin/spend-agent serve
```

Speaks MCP over stdio. Point any MCP client at the command
`.venv/bin/spend-agent serve` with those two environment variables.

| Tool | What it does |
| --- | --- |
| `import_csv` | Import a bank export; rows already stored are skipped |
| `search_transactions` | Filter by text, category, uncategorized, date range, amount |
| `get_transaction` | One row plus its category change history |
| `list_categories` | The 19 fixed categories with a definition each |
| `set_category` | Set category and clean merchant name on up to 200 rows |
| `add_rule`, `list_rules` | Substring rules; the longest matching pattern wins |
| `apply_rules` | Preview by default; writes only with `dry_run=false` |
| `spend_summary` | Spend by category, merchant or month; income and transfers reported apart |

Design notes:

- Amounts are stored as integer cents.
- Each imported row gets a fingerprint from date, description, amount and its
  occurrence number in the file. Re-importing a file or an overlapping export
  adds only new rows, while two identical coffees on the same day are both kept.
- Every category change is written to an audit table with the old value, new
  value and source (`rule`, `llm`, `manual`).
- `import_csv` only reads files under `SPEND_IMPORT_DIR`. Bad input comes back
  as a tool error the model can read and correct; unexpected exceptions do not
  leak details.

## Merchant normalization

`merchant_key()` strips processor prefixes, store numbers, reference codes and
city/state from a descriptor so the agent can send each merchant to the LLM once.
On one year of synthetic data:

| Profile | Rows | True merchants | Keys | Keys covering 2+ merchants |
| --- | --- | --- | --- | --- |
| personal | 803 | 48 | 114 | 0 |
| business | 656 | 43 | 95 | 0 |

A merchant split across several keys costs extra LLM calls; two merchants merged
into one key would mislabel rows, so the rules favor splitting. A test checks
that no key covers two merchants.

## Tests

```bash
.venv/bin/ruff check . && .venv/bin/pytest
```

72 tests, including MCP calls through an in-process client and one through a
real stdio subprocess.
