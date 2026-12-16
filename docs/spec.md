# spend-agent spec

## Problem

Bank and card exports are a list of cryptic descriptors ("SQ *BLUE BOTTLE CO 0412
OAKLAND CA", "AMZN Mktp US*2K3L45TR1"). Turning them into "how much did we spend
on software last quarter" means categorizing every row by hand, every month.
Freelancers and small businesses do this in spreadsheets or pay a bookkeeper.

Goal: an agent that categorizes transactions through a narrow set of tools, asks
before it makes bulk changes, and writes a monthly spend report, with
categorization accuracy measured against a labeled set.

## Scope (v1)

- Input: CSV exports in common bank formats (one signed Amount column, or
  separate Debit/Credit columns).
- Storage: local SQLite file. Amounts stored as integer cents.
- Data: synthetic transactions only, generated with realistic merchant
  descriptors. No real bank data is used or committed.
- Users: one person or small business, one database file.

Out of scope for v1: bank API connections (Plaid etc.), multi-currency, splits
(one transaction across two categories), tax advice.

## Components

1. **Synthetic data** – generator for a year of transactions for a personal
   profile and a small-business profile. Merchants come from a catalog with a
   true category and several raw descriptor variants each (payment processor
   prefixes, store numbers, city/state suffixes, truncation). Writes a bank-style
   CSV plus a ground-truth labels file. Seeded, so output is reproducible.
2. **Store** – SQLite schema for transactions, imports, categorization rules and
   an audit log of every category change (old value, new value, source, time).
   CSV import deduplicates rows, so re-importing an overlapping export does not
   double count.
3. **MCP server** – exposes the store as tools (official `mcp` Python SDK, stdio
   transport):
   - `import_csv(path)`
   - `search_transactions(text, category, uncategorized_only, date_from, date_to, min_amount, max_amount, limit)`
   - `get_transaction(id)`
   - `list_categories()`
   - `set_category(ids, category, source)`
   - `add_rule(pattern, category)`, `list_rules()`
   - `apply_rules(dry_run)` – previews by default; writes only when `dry_run=false`
   - `spend_summary(group_by, date_from, date_to)` – by category, merchant or month
4. **Agent** – categorizes uncategorized transactions:
   1. apply rules (deterministic, free),
   2. normalize merchant names and send the rest to an LLM in batches, with a
      fixed category list and a "needs review" option,
   3. show proposed bulk changes and wait for human approval before writing,
   4. optionally propose new rules from repeated LLM decisions,
   5. write a monthly spend report (Markdown).
   Guards: a step limit, retries with backoff on tool and LLM errors, and a
   JSONL trace of every tool call (name, arguments, result size, latency, error).
   The LLM provider sits behind a small interface so a fake provider can be used
   in tests and other providers can be swapped in.
5. **Evaluate** – run the agent on the labeled set and report accuracy overall
   and per category, the share decided by rules vs LLM, the "needs review" rate,
   LLM calls and cost per 100 transactions.

## Categories

Fixed list, so outputs are comparable across runs:

Income, Transfers, Rent & Mortgage, Utilities, Groceries, Dining, Transportation,
Travel, Shopping, Subscriptions, Health, Insurance, Entertainment, Fees & Interest,
Software & SaaS, Office & Supplies, Advertising, Professional Services, Shipping.

## Evaluation plan

- A fixed labeled set (`eval/labeled.csv`) of a few hundred synthetic rows, each
  label checked by hand, including hard cases: marketplaces that could be several
  categories, refunds, transfers between own accounts, descriptors that only
  carry a processor prefix and a number.
- Metrics: accuracy overall and per category, review rate, rules-only accuracy as
  the baseline, LLM calls and cost per 100 transactions.
- Each change to the agent is run against the same set and recorded in `results/`.

## Non-goals

- Financial or tax advice. Reports state what was spent, nothing more.
