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
