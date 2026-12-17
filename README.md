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
| Accuracy eval (generated and hard sets) | done |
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

Two labeled sets, no rules, every proposal approved:

- **generated**: 264 synthetic rows (144 personal, 120 business), see
  [eval/README.md](eval/README.md)
- **hard**: 94 hand-written rows (58 personal, 36 business) with truncated
  descriptors, unidentifiable charges, profile- and amount-dependent categories,
  credits, transfers, foreign and processor-hidden merchants

Accuracy counts a row as correct only if it got its label; for rows labeled
Needs Review that means the agent sent them to review. Precision is accuracy on
the rows the agent decided. Full output, per-category and per-kind scores, and
every error are in `results/`.

| Set | Model | Profile | Accuracy | Precision | Review rate | LLM calls |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| generated | gemma3:4b (local) | personal | 87.5% | 87.5% | 0.0% | 8 |
| generated | gemma3:4b (local) | business | 75.8% | 77.1% | 1.7% | 6 |
| generated | Gemini 3.5 Flash | personal | 100.0% | 100.0% | 0.0% | 2 |
| generated | Gemini 3.5 Flash | business | 100.0% | 100.0% | 0.0% | 2 |
| hard | gemma3:4b (local) | personal | 67.2% | 67.2% | 0.0% | 5 |
| hard | gemma3:4b (local) | business | 50.0% | 51.4% | 2.8% | 3 |
| hard | Gemini 3.5 Flash | personal | 96.5% | 96.1% | 12.1% | 2 |
| hard | Gemini 3.5 Flash | business | 97.2% | 96.8% | 13.9% | 1 |

Hard set by kind (share of rows right):

| Kind | gemma3:4b personal | gemma3:4b business | Gemini personal | Gemini business |
| --- | ---: | ---: | ---: | ---: |
| truncated | 67% of 12 | 88% of 8 | 100% of 12 | 100% of 8 |
| unknown (should go to review) | 0% of 7 | 0% of 6 | 100% of 7 | 83% of 6 |
| amount | 89% of 9 | 60% of 5 | 100% of 9 | 100% of 5 |
| profile | 67% of 6 | 60% of 5 | 67% of 6 | 100% of 5 |
| credit | 67% of 6 | 33% of 3 | 100% of 6 | 100% of 3 |
| foreign | 86% of 7 | 50% of 2 | 100% of 7 | 100% of 2 |
| aggregator | 60% of 5 | 20% of 5 | 100% of 5 | 100% of 5 |
| transfer | 100% of 6 | 100% of 2 | 100% of 6 | 100% of 2 |

What the results show:

- **The hard set separates the models; the generated one does not.** Gemini
  gets the generated set right, so it can no longer show progress. On the hard
  set the local model drops to 50-67%.
- **Knowing when not to answer is the biggest gap.** Gemini sent all 7
  unidentifiable personal charges (`SQ *JMC LLC`, `CHECK 1043`, ...) to review.
  The local model guessed a category for all 13 across both profiles, mostly
  Fees & Interest or Income, which would quietly misfile them.
- **Gemini's one business error was also a should-review row.** It sent 5 of
  6 unidentifiable business charges to review and filed
  `WIRE TYPE:INTL OUT ID:88213` as Transfers.
- **The profile rule is the one Gemini also misses.** Its two errors were
  `STAPLES` and `ZOOM.US` for a person, labeled Shopping and Subscriptions,
  answered as business categories. On an earlier complete run it missed
  `STAPLES` and labeled `TST* 0423` Dining, which turned out right and led to a
  label fix (see eval/README.md). Answers vary between runs at temperature 0, so
  one run per setting is a rough number.
- **Local model on the generated set:** all 7 business Amazon and Best Buy rows
  went to Shopping instead of Office & Supplies (7 of its 29 business errors);
  Stripe payouts and client payments read as fees or Health (Income recall 1 of
  6); airlines as Transportation, Walgreens as Groceries, card autopay as fees.
- **Confidence is not a usable signal for the local model.** Its 0.5 review
  threshold caught none of the 13 should-review rows on the hard set; the one
  row it did send to review was `GTHB INC` (GitHub), which it could have named.

Running on the free tier: Gemini answered HTTP 503 "high demand" often enough
that two profiles lost whole batches after 6 retries, and repeated retries then
used up the daily quota (HTTP 429). The eval reports rows lost to provider
failures separately from model errors; those two runs were not scored and were
rerun the next day with 8 attempts, with no rows lost. Quota errors now fail fast instead of retrying. The request
names `gemini-3.5-flash`; the API reports `gemini-3.6-flash` as the serving
version.

Next steps: run each setting several times
and report the spread, store each proposal's confidence to tune the review
threshold, and generate rules from repeated LLM answers so later months need
fewer calls.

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
