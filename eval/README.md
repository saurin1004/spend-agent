# Labeled set

`labeled.csv` has 264 synthetic transactions with their true merchant and category:
up to 3 rows per merchant for each profile (personal, business), plus one refund
per shopping merchant where the year had one. It comes from seed 101; the
development data uses seed 7, so the agent is never tuned on these rows.

Rebuild it with:

```bash
.venv/bin/spend-agent synth --eval-set eval/labeled.csv
```

A test checks that the committed file matches the generator output.

## Labeling rules

Categories follow `GUIDE` in `src/spend_agent/categories.py`. Decisions made
during the row-by-row review:

- Amazon and Best Buy are Shopping for the personal profile and Office & Supplies
  for the business profile. The descriptor alone cannot tell them apart, so the
  agent needs the profile as context.
- Refunds keep the category of the purchase and post as credits, which lowers
  that category's spend.
- Credit card payments, savings transfers, Venmo and Zelle are Transfers, not
  spending, so a card payment is not counted twice.
- Gyms are Health. Coworking rent is Rent & Mortgage.
- FedEx Office (a print shop) descriptors were removed from the catalog because
  they did not clearly belong to Shipping.

Hard cases kept on purpose: `VZWRLSS*APOCC VISB` (Verizon), `1LIFE HEALTHCARE`
(One Medical), `FACEBK *<ref>` (Meta ads), `UBER *TRIP` vs `UBER *EATS`,
`GOOGLE *YouTubePremium` vs `GOOGLE *ADS` vs `GOOGLE *GSUITE`.

# Hard set

`hard.csv` has 94 rows (58 personal, 36 business), written and labeled by hand,
for cases the generated set does not cover. Gemini 3.5 Flash scored 100% on the
generated set, so it no longer separated strong models. Each row has a `kind`:

| Kind | Rows | What makes it hard |
| --- | ---: | --- |
| truncated | 20 | Card-network abbreviations: `TRDR JOE #552 OAKLND`, `WLGRNS 04471`, `BNCH ACCTG` |
| unknown | 13 | Nothing identifiable: `SQ *JMC LLC`, `CHECK 1043`, `ACH DEBIT WEB 77120934`. Label is `Needs Review` |
| amount | 14 | Same merchant family, different category: `APPLE.COM/BILL` $2.99 vs `APPLE STORE` $1,299, `COSTCO GAS` vs `COSTCO WHSE`, `AMAZON PRIME` vs `AMZN Mktp` |
| profile | 11 | Same descriptor, category set by the profile: Adobe, Zoom, Dropbox are Subscriptions for a person and Software & SaaS for a business |
| credit | 9 | Interest earned, card rewards, a reversed fee, refunds, a tax refund, a refund paid out to a customer |
| foreign | 9 | A trip abroad: `PRET A MANGER LONDON GBR`, `SNCF INTERNET PARIS FRA`, `BOLT.EU/O/...` |
| aggregator | 10 | The processor hides the merchant: `SP * ALLBIRDS` (Shopify), `TST* 0423` (Toast, a restaurant POS), `PADDLE.NET* LINEAR`, `FS *SKETCH`, `2CO.COM*NORDVPN` |
| transfer | 8 | Looks like a merchant but moves money: `CASH APP*JOHN D`, `ATM WITHDRAWAL`, `ROBINHOOD DEBITS` |

Scoring: a `Needs Review` label is correct only when the agent sends the row to
review, so the `unknown` rows measure whether the model admits it cannot tell.
Guessing a category there counts as an error.

The category definitions in `src/spend_agent/categories.py` were extended so
every label follows from a written rule: interest earned, rewards and tax refunds
are Income; ATM cash and brokerage contributions are Transfers; long-distance
trains are Travel; software paid by a person is Subscriptions and by a business
is Software & SaaS. A test checks that no merchant key covers two labels, since
the agent assigns one category per key.

One label was corrected after the first run: `TST* 0423` was labeled Needs
Review, and Gemini answered Dining. `TST*` is the prefix of Toast, a payment
system used almost only by restaurants, so Dining is right and the row moved
from `unknown` to `aggregator`. Results in `results/` from before that change
are not kept.

```bash
.venv/bin/spend-agent eval --set eval/hard.csv --provider gemini
```
