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
| Categorization agent with approval, step limit, retries, trace | done |
| Monthly spend report | done |
| Accuracy eval | done for both providers |
| Rule suggestions from repeated LLM decisions | not started |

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

## Agent

```bash
# one-time: free key from Google AI Studio into .env (GEMINI_API_KEY), or use the local model
.venv/bin/spend-agent categorize --import personal_bank.csv --profile personal
.venv/bin/spend-agent categorize --provider ollama --profile business
.venv/bin/spend-agent report --month 2025-03
```

The agent starts the MCP server as a subprocess and does every read and write
through its tools:

1. preview rules, ask, apply
2. load uncategorized rows and group them by merchant key
3. ask the LLM about each merchant once, in batches, with the category list and
   a "Needs Review" answer; low-confidence or off-list answers go to review
4. show the proposed changes as a table and ask before writing
   (`y`, `n`, or numbers to skip; `--yes` approves everything)
5. write approved changes with `source=llm`, grouped by merchant and category

Every tool and LLM call is one step; the run stops at `--max-steps` (default
200). LLM calls retry with exponential backoff on rate limits, server errors and
empty replies. A reply that is not valid JSON is split in half and retried
instead of being resent unchanged. Each step is written to `traces/*.jsonl` with
latency, token counts and errors. Design decisions are in
[docs/spec.md](docs/spec.md#agent-design-decisions).

Providers sit behind one `complete(system, user)` interface (`llm.py`):

- `gemini`: Gemini Flash over REST, free tier, calls spaced to `GEMINI_RPM`
- `ollama`: a local model (default `gemma3:4b`), no key and no cost
- `fake`: canned answers for tests

## Results

Labeled set: 264 synthetic rows (144 personal, 120 business), no rules, every
proposal approved. Accuracy counts a row sent to review as not correct;
precision leaves review rows out. Full output, per-category recall and every
error are in `results/`.

| Model | Profile | Accuracy | Precision | Review rate | LLM calls | Tokens in/out | Time |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| gemma3:4b (Ollama, M1 8 GB) | personal | 87.5% | 87.5% | 0.0% | 7 | 9,558 / 3,600 | 373 s |
| gemma3:4b (Ollama, M1 8 GB) | business | 78.3% | 79.7% | 1.7% | 6 | 8,088 / 3,104 | 278 s |
| Gemini 3.5 Flash (free tier) | personal | 100.0% | 100.0% | 0.0% | 2 | 7,358 / 3,570 | 182 s |
| Gemini 3.5 Flash (free tier) | business | 100.0% | 100.0% | 0.0% | 2 | 6,330 / 3,094 | 195 s |

264 rows took 13 LLM calls with the local model (12 merchant keys per call) and 4
with Gemini (40 per call), because rows are grouped into 147 merchant keys first.
Gemini time is mostly free-tier spacing (12 s between calls) and retries: 4 of 8
attempts got HTTP 503 "high demand" and succeeded on backoff. The request named
`gemini-3.5-flash`; the API reported `gemini-3.6-flash` as the serving version.

Gemini got every row right, including the cases the local model missed (business
Amazon and Best Buy, Stripe payouts, `VZWRLSS*APOCC VISB`). The set no longer
separates strong models: descriptors are clean, merchants are well known, and
the category definitions in the prompt settle the ambiguous cases. A harder set
is the next step: truncated and garbled descriptors, small local merchants with
no recognizable name, and rows whose category depends on the amount.

What the local model gets wrong:

- Profile context is ignored. Amazon and Best Buy for the business profile are
  Office & Supplies by the labeling rules; the model says Shopping on all 7 rows
  even though the prompt states the profile: 7 of the 24 wrong business rows.
- Payouts read as fees: `STRIPE TRANSFER` became Fees & Interest and a client
  payment from "HALCYON HEALTH" became Health. Income recall on business is
  1 of 6.
- Near-miss categories: airlines as Transportation instead of Travel, Steam as
  Subscriptions, Walgreens as Groceries, Clipper transit cards as Utilities,
  credit card autopay as Fees & Interest.
- Confidence is not useful for routing yet: the 0.5 review threshold sent 2 of
  264 rows to review while 12-22% of rows were wrong, so wrong answers came back
  with confidence above 0.5. Saving each proposal's confidence in the results is
  needed to pick a better threshold.

Next steps: a harder labeled set (above), store each proposal's confidence to
tune the review threshold, and rules generated from repeated LLM answers so
later months need fewer calls.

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
