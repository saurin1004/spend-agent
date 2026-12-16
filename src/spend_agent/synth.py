"""Synthetic bank transactions with ground-truth labels.

Every merchant in the catalog has a true category and a few raw descriptor
templates that look like what card networks and banks print: processor prefixes
(SQ *, TST*, PAYPAL *), store numbers, reference codes and city/state suffixes.
Output is seeded, so the same arguments always give the same rows.
"""

from __future__ import annotations

import argparse
import csv
import random
import string
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from spend_agent.categories import CATEGORIES

CITIES = [
    ("OAKLAND", "CA"),
    ("SAN FRANCISCO", "CA"),
    ("AUSTIN", "TX"),
    ("BROOKLYN", "NY"),
    ("SEATTLE", "WA"),
    ("DENVER", "CO"),
    ("CHICAGO", "IL"),
    ("JERSEY CITY", "NJ"),
]


@dataclass(frozen=True)
class Merchant:
    name: str
    category: str
    descriptors: tuple[str, ...]
    amount: tuple[float, float]  # spend as positive dollars; income as positive dollars
    per_month: float = 0.0  # expected count per month for irregular spend
    day: int | None = None  # fixed day of month for recurring rows
    fixed: bool = False  # recurring rows charge the same amount every month
    credit: bool = False  # money in (income, refunds) rather than money out
    profiles: tuple[str, ...] = ("personal", "business")
    # Some merchants mean different things for different users: Amazon is
    # household shopping for a person and office supplies for a business.
    category_by_profile: dict[str, str] = field(default_factory=dict)

    def category_for(self, profile: str) -> str:
        return self.category_by_profile.get(profile, self.category)


P = ("personal",)
B = ("business",)

CATALOG: tuple[Merchant, ...] = (
    # Income
    Merchant(
        "Acme Corp Payroll",
        "Income",
        ("ACME CORP PAYROLL PPD ID: {n10}",),
        (2900, 2900),
        day=1,
        fixed=True,
        credit=True,
        profiles=P,
    ),
    Merchant(
        "Acme Corp Payroll",
        "Income",
        ("ACME CORP PAYROLL PPD ID: {n10}",),
        (2900, 2900),
        day=15,
        fixed=True,
        credit=True,
        profiles=P,
    ),
    Merchant(
        "Stripe",
        "Income",
        ("STRIPE TRANSFER ST-{ref}", "STRIPE PAYOUT {ref}"),
        (800, 4200),
        per_month=4,
        credit=True,
        profiles=B,
    ),
    Merchant(
        "Client Payment",
        "Income",
        ("ORIG CO NAME:{client} ENTRY DESCR:PAYMENT",),
        (1500, 6000),
        per_month=1.5,
        credit=True,
        profiles=B,
    ),
    # Transfers between own accounts and person-to-person
    Merchant(
        "Savings Transfer",
        "Transfers",
        ("ONLINE TRANSFER TO SAV ...{n4}", "TRANSFER TO SAVINGS {n4}"),
        (300, 300),
        day=2,
        fixed=True,
    ),
    Merchant(
        "Credit Card Payment",
        "Transfers",
        ("CHASE CREDIT CRD AUTOPAY {n6}", "PAYMENT TO CHASE CARD ENDING IN {n4}"),
        (400, 1800),
        day=20,
    ),
    Merchant(
        "Venmo",
        "Transfers",
        ("VENMO PAYMENT {n10}", "VENMO *{person}"),
        (15, 120),
        per_month=2,
        profiles=P,
    ),
    Merchant(
        "Zelle", "Transfers", ("ZELLE TO {person} ON {mmdd}",), (20, 250), per_month=1, profiles=P
    ),
    # Housing and utilities
    Merchant(
        "Greystar Rent",
        "Rent & Mortgage",
        ("GREYSTAR RENT PMT {n6}",),
        (2450, 2450),
        day=1,
        fixed=True,
        profiles=P,
    ),
    Merchant(
        "WeWork",
        "Rent & Mortgage",
        ("WEWORK {n8} NEW YORK NY", "WEWORK MEMBERSHIP"),
        (650, 650),
        day=1,
        fixed=True,
        profiles=B,
    ),
    Merchant(
        "PG&E", "Utilities", ("PGANDE WEB ONLINE {n8}", "PG&E/EZ-PAY {n8}"), (60, 190), day=18
    ),
    Merchant(
        "Comcast",
        "Utilities",
        ("COMCAST CABLE COMM {n4}", "COMCAST XFINITY {n8}"),
        (79.99, 79.99),
        day=12,
        fixed=True,
    ),
    Merchant(
        "Verizon",
        "Utilities",
        ("VZWRLSS*APOCC VISB", "VERIZON WIRELESS PAYMENTS"),
        (85, 140),
        day=24,
    ),
    # Groceries
    Merchant(
        "Trader Joe's",
        "Groceries",
        ("TRADER JOE'S #{n3} {city} {st}", "TRADER JOE S #{n3}"),
        (18, 95),
        per_month=4,
        profiles=P,
    ),
    Merchant(
        "Whole Foods",
        "Groceries",
        ("WHOLEFDS {abbr} #{n5}", "WHOLE FOODS MARKET #{n5}"),
        (25, 160),
        per_month=2,
        profiles=P,
    ),
    Merchant(
        "Safeway",
        "Groceries",
        ("SAFEWAY #{n4} {city} {st}", "SAFEWAY {n4}"),
        (15, 120),
        per_month=2,
        profiles=P,
    ),
    Merchant(
        "Costco",
        "Groceries",
        ("COSTCO WHSE #{n4} {city} {st}",),
        (80, 320),
        per_month=0.8,
        profiles=P,
    ),
    # Dining
    Merchant(
        "Blue Bottle Coffee",
        "Dining",
        ("SQ *BLUE BOTTLE COFFEE {city} {st}", "SQ *BLUE BOTTLE CO"),
        (4.5, 14),
        per_month=6,
    ),
    Merchant(
        "Starbucks",
        "Dining",
        ("STARBUCKS STORE {n5}", "STARBUCKS #{n5} {city} {st}"),
        (4, 12),
        per_month=4,
    ),
    Merchant("Chipotle", "Dining", ("CHIPOTLE {n4}", "CHIPOTLE ONLINE"), (11, 28), per_month=2),
    Merchant(
        "Sweetgreen",
        "Dining",
        ("SWEETGREEN {city}", "TST* SWEETGREEN {abbr}"),
        (13, 24),
        per_month=2,
    ),
    Merchant(
        "Uber Eats", "Dining", ("UBER *EATS PENDING", "UBER   *EATS {ref}"), (18, 55), per_month=2
    ),
    Merchant(
        "DoorDash",
        "Dining",
        ("DOORDASH*{restaurant}", "DD *DOORDASH {restaurant}"),
        (20, 60),
        per_month=1.5,
        profiles=P,
    ),
    Merchant(
        "Local Restaurant",
        "Dining",
        ("TST* {restaurant} {city} {st}", "SQ *{restaurant}"),
        (25, 140),
        per_month=2,
    ),
    # Transportation
    Merchant(
        "Uber",
        "Transportation",
        ("UBER *TRIP {ref}", "UBER   *TRIP HELP.UBER.COM"),
        (9, 48),
        per_month=3,
    ),
    Merchant(
        "Lyft",
        "Transportation",
        ("LYFT   *RIDE {weekday} {n4}", "LYFT *{n4}"),
        (8, 40),
        per_month=1.5,
    ),
    Merchant(
        "Shell",
        "Transportation",
        ("SHELL OIL {n11}", "SHELL SERVICE STATION"),
        (30, 70),
        per_month=2,
        profiles=P,
    ),
    Merchant(
        "BART Clipper",
        "Transportation",
        ("CLIPPER SERVICE {n8}", "CLIPPER CARD AUTOLOAD"),
        (20, 50),
        per_month=1,
        profiles=P,
    ),
    # Travel
    Merchant(
        "United Airlines",
        "Travel",
        ("UNITED {n13}", "UNITED AIRLINES {n10}"),
        (180, 640),
        per_month=0.3,
    ),
    Merchant("Delta", "Travel", ("DELTA AIR {n13}",), (160, 520), per_month=0.2),
    Merchant(
        "Marriott",
        "Travel",
        ("MARRIOTT {city} {st}", "COURTYARD BY MARRIOTT {n5}"),
        (160, 520),
        per_month=0.3,
    ),
    Merchant("Airbnb", "Travel", ("AIRBNB * {ref}", "AIRBNB HMQ{ref}"), (220, 900), per_month=0.2),
    # Shopping
    Merchant(
        "Amazon",
        "Shopping",
        ("AMZN Mktp US*{ref}", "AMAZON.COM*{ref} AMZN.COM/BILLWA", "Amazon.com*{ref}"),
        (12, 140),
        per_month=4,
        category_by_profile={"business": "Office & Supplies"},
    ),
    Merchant(
        "Target",
        "Shopping",
        ("TARGET {n8} {city} {st}", "TARGET.COM *{n6}"),
        (15, 160),
        per_month=1.5,
        profiles=P,
    ),
    Merchant(
        "Etsy",
        "Shopping",
        ("ETSY.COM - {shop}", "PAYPAL *ETSY {shop}"),
        (12, 80),
        per_month=0.5,
        profiles=P,
    ),
    Merchant(
        "Best Buy",
        "Shopping",
        ("BEST BUY {n8}", "BESTBUY.COM {n9}"),
        (30, 600),
        per_month=0.3,
        category_by_profile={"business": "Office & Supplies"},
    ),
    # Subscriptions
    Merchant(
        "Netflix",
        "Subscriptions",
        ("NETFLIX.COM", "NETFLIX.COM LOS GATOS CA"),
        (15.49, 15.49),
        day=7,
        fixed=True,
        profiles=P,
    ),
    Merchant(
        "Spotify",
        "Subscriptions",
        ("Spotify USA", "SPOTIFY P{ref}"),
        (11.99, 11.99),
        day=3,
        fixed=True,
        profiles=P,
    ),
    Merchant(
        "Apple",
        "Subscriptions",
        ("APPLE.COM/BILL", "APPLE.COM/BILL 866-712-7753 CA"),
        (2.99, 2.99),
        day=9,
        fixed=True,
        profiles=P,
    ),
    Merchant(
        "YouTube Premium",
        "Subscriptions",
        ("GOOGLE *YouTubePremium g.co/helppay#",),
        (13.99, 13.99),
        day=14,
        fixed=True,
        profiles=P,
    ),
    Merchant(
        "NYTimes",
        "Subscriptions",
        ("NYTIMES*NYTIMES {n4}", "NYT DIGITAL SUBSCR"),
        (4.0, 4.0),
        day=22,
        fixed=True,
        profiles=P,
    ),
    # Health
    Merchant(
        "Walgreens",
        "Health",
        ("WALGREENS #{n5}", "WALGREENS STORE {city} {st}"),
        (8, 60),
        per_month=1,
        profiles=P,
    ),
    Merchant(
        "CVS",
        "Health",
        ("CVS/PHARMACY #{n5}", "CVS/PHARM {n5}-{city} {st}"),
        (6, 55),
        per_month=1,
        profiles=P,
    ),
    Merchant(
        "One Medical",
        "Health",
        ("ONE MEDICAL {n6}", "1LIFE HEALTHCARE"),
        (199, 199),
        day=5,
        fixed=True,
        profiles=P,
    ),
    Merchant(
        "Equinox",
        "Health",
        ("EQUINOX {n3} {city}", "EQUINOX FITNESS CLUB"),
        (260, 260),
        day=6,
        fixed=True,
        profiles=P,
    ),
    # Insurance
    Merchant(
        "GEICO",
        "Insurance",
        ("GEICO *AUTO", "GEICO AUTO {n10}"),
        (142, 142),
        day=11,
        fixed=True,
        profiles=P,
    ),
    Merchant(
        "Lemonade",
        "Insurance",
        ("LEMONADE I* LEMONADE IN", "LEMONADE INSURANCE"),
        (18, 18),
        day=16,
        fixed=True,
        profiles=P,
    ),
    Merchant(
        "Hiscox",
        "Insurance",
        ("HISCOX INC {n8}", "HISCOX SMALL BUSINESS INS"),
        (52, 52),
        day=10,
        fixed=True,
        profiles=B,
    ),
    # Entertainment
    Merchant(
        "AMC Theatres",
        "Entertainment",
        ("AMC {n4} ONLINE", "AMC THEATRES {city} {st}"),
        (14, 45),
        per_month=0.6,
        profiles=P,
    ),
    Merchant(
        "Ticketmaster",
        "Entertainment",
        ("TM *TICKETMASTER", "TICKETMASTER {n8}"),
        (45, 260),
        per_month=0.25,
        profiles=P,
    ),
    Merchant(
        "Steam",
        "Entertainment",
        ("STEAMGAMES.COM {n10}", "STEAM PURCHASE"),
        (5, 60),
        per_month=0.4,
        profiles=P,
    ),
    # Fees and interest
    Merchant(
        "Bank Fee",
        "Fees & Interest",
        ("MONTHLY SERVICE FEE", "OVERDRAFT FEE FOR A {n6}"),
        (12, 35),
        per_month=0.2,
    ),
    Merchant(
        "Foreign Transaction Fee",
        "Fees & Interest",
        ("FOREIGN TRANSACTION FEE",),
        (1, 9),
        per_month=0.2,
    ),
    # Software and SaaS (business)
    Merchant(
        "Google Workspace",
        "Software & SaaS",
        ("GOOGLE *GSUITE_{domain}", "GOOGLE*WORKSPACE {domain}"),
        (14.4, 14.4),
        day=1,
        fixed=True,
        profiles=B,
    ),
    Merchant(
        "Slack",
        "Software & SaaS",
        ("SLACK T{ref} DUBLIN", "SLACK TECHNOLOGIES"),
        (8.75, 8.75),
        day=4,
        fixed=True,
        profiles=B,
    ),
    Merchant(
        "GitHub",
        "Software & SaaS",
        ("GITHUB, INC.", "GITHUB* {n6}"),
        (4, 4),
        day=8,
        fixed=True,
        profiles=B,
    ),
    Merchant(
        "AWS",
        "Software & SaaS",
        ("AWS EMEA aws.amazon.co", "Amazon web services"),
        (40, 260),
        day=3,
        profiles=B,
    ),
    Merchant(
        "Notion",
        "Software & SaaS",
        ("NOTION LABS, INC.", "NOTION.SO"),
        (10, 10),
        day=19,
        fixed=True,
        profiles=B,
    ),
    Merchant(
        "Adobe",
        "Software & SaaS",
        ("ADOBE *CREATIVE CLD", "ADOBE  *ACROPRO SUBS"),
        (59.99, 59.99),
        day=17,
        fixed=True,
        profiles=B,
    ),
    Merchant(
        "Zoom",
        "Software & SaaS",
        ("ZOOM.US 888-799-9666", "ZOOM.COM {n10}"),
        (15.99, 15.99),
        day=21,
        fixed=True,
        profiles=B,
    ),
    # Office and supplies (business)
    Merchant(
        "Staples",
        "Office & Supplies",
        ("STAPLES {n8}", "STAPLES DIRECT"),
        (12, 140),
        per_month=0.7,
        profiles=B,
    ),
    Merchant(
        "Office Depot",
        "Office & Supplies",
        ("OFFICE DEPOT #{n4}", "ODP {n6}"),
        (15, 180),
        per_month=0.4,
        profiles=B,
    ),
    # Advertising (business)
    Merchant(
        "Google Ads",
        "Advertising",
        ("GOOGLE *ADS{n10}", "GOOGLE ADS{n10}"),
        (120, 900),
        per_month=1,
        profiles=B,
    ),
    Merchant(
        "Meta Ads",
        "Advertising",
        ("FACEBK *{ref}", "META PLATFORMS ADS {ref}"),
        (80, 600),
        per_month=1,
        profiles=B,
    ),
    Merchant(
        "LinkedIn Ads",
        "Advertising",
        ("LINKEDIN {n10}", "LNKD.IN ADS {n8}"),
        (60, 400),
        per_month=0.4,
        profiles=B,
    ),
    # Professional services (business)
    Merchant(
        "Bench Accounting",
        "Professional Services",
        ("BENCH ACCOUNTING", "BENCH.CO {n6}"),
        (249, 249),
        day=26,
        fixed=True,
        profiles=B,
    ),
    Merchant(
        "LegalZoom",
        "Professional Services",
        ("LEGALZOOM*{n8}",),
        (99, 399),
        per_month=0.15,
        profiles=B,
    ),
    Merchant(
        "Upwork",
        "Professional Services",
        ("UPWORK -{n9}REF", "UPWORK ESCROW INC"),
        (150, 1200),
        per_month=0.8,
        profiles=B,
    ),
    # Shipping (business)
    Merchant(
        "USPS",
        "Shipping",
        ("USPS PO {n10} {city} {st}", "USPS.COM CLICKNSHIP"),
        (8, 45),
        per_month=1.5,
        profiles=B,
    ),
    Merchant(
        "UPS", "Shipping", ("UPS*{n10}", "THE UPS STORE {n4}"), (12, 80), per_month=0.8, profiles=B
    ),
    Merchant(
        "FedEx", "Shipping", ("FEDEX {n9}", "FEDEX.COM {n9}"), (14, 95), per_month=0.5, profiles=B
    ),
)

RESTAURANTS = [
    "NOPA",
    "TARTINE BAKERY",
    "ZUNI CAFE",
    "FLOUR + WATER",
    "LA TAQUERIA",
    "HOPDODDY",
    "JOES PIZZA",
    "SHAKE SHACK",
]
PEOPLE = ["J SMITH", "MARIA GARCIA", "A PATEL", "CHRIS LEE", "SAM NGUYEN"]
CLIENTS = ["NORTHWIND LLC", "BLUEFIN DESIGN", "HALCYON HEALTH"]
SHOPS = ["PaperAndInkCo", "CedarCandleWorks", "MossyStudio"]
WEEKDAYS = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]

# Chance that a shopping row comes back later as a refund (money in, same category).
REFUND_RATE = 0.06
REFUND_MERCHANTS = {"Amazon", "Target", "Best Buy", "Etsy"}


@dataclass(frozen=True)
class SynthTxn:
    date: date
    description: str
    amount_cents: int  # negative = money out, positive = money in
    merchant: str
    category: str


def _digits(rng: random.Random, n: int) -> str:
    return "".join(rng.choice(string.digits) for _ in range(n))


def render_descriptor(template: str, rng: random.Random, when: date) -> str:
    city, st = rng.choice(CITIES)
    values = {
        "city": city,
        "st": st,
        "abbr": city[:3],
        "ref": "".join(rng.choice(string.ascii_uppercase + string.digits) for _ in range(9)),
        "restaurant": rng.choice(RESTAURANTS),
        "person": rng.choice(PEOPLE),
        "client": rng.choice(CLIENTS),
        "shop": rng.choice(SHOPS),
        "weekday": WEEKDAYS[when.weekday()],
        "domain": "northbeamstudio.com",
        "mmdd": when.strftime("%m/%d"),
    }
    for n in (3, 4, 5, 6, 8, 9, 10, 11, 13):
        values[f"n{n}"] = _digits(rng, n)
    return template.format(**values)


def _amount_cents(m: Merchant, rng: random.Random) -> int:
    lo, hi = m.amount
    dollars = lo if m.fixed or lo == hi else rng.uniform(lo, hi)
    cents = round(dollars * 100)
    return cents if m.credit else -cents


def _month_starts(start: date, months: int) -> list[date]:
    out, y, mo = [], start.year, start.month
    for _ in range(months):
        out.append(date(y, mo, 1))
        mo += 1
        if mo == 13:
            y, mo = y + 1, 1
    return out


def _days_in_month(first: date) -> int:
    nxt = date(first.year + (first.month == 12), first.month % 12 + 1, 1)
    return (nxt - first).days


def _poisson(rng: random.Random, lam: float) -> int:
    # Knuth's method; fine for the small rates used here.
    if lam <= 0:
        return 0
    limit, k, p = pow(2.718281828459045, -lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


def generate(
    profile: str = "personal", start: date = date(2025, 1, 1), months: int = 12, seed: int = 7
) -> list[SynthTxn]:
    """Generate `months` months of transactions for a profile, sorted by date."""
    if profile not in ("personal", "business"):
        raise ValueError(f"unknown profile: {profile}")
    rng = random.Random(f"{seed}-{profile}")
    merchants = [m for m in CATALOG if profile in m.profiles]
    rows: list[SynthTxn] = []

    def add(m: Merchant, when: date) -> None:
        template = rng.choice(m.descriptors)
        cents = _amount_cents(m, rng)
        category = m.category_for(profile)
        rows.append(SynthTxn(when, render_descriptor(template, rng, when), cents, m.name, category))
        if m.name in REFUND_MERCHANTS and cents < 0 and rng.random() < REFUND_RATE:
            # Refunds post under the same descriptor as the purchase.
            back = when + timedelta(days=rng.randint(3, 20))
            rows.append(SynthTxn(back, rows[-1].description, -cents, m.name, category))

    for first in _month_starts(start, months):
        days = _days_in_month(first)
        for m in merchants:
            if m.day is not None:
                add(m, first.replace(day=min(m.day, days)))
            else:
                for _ in range(_poisson(rng, m.per_month)):
                    add(m, first + timedelta(days=rng.randrange(days)))

    end = _month_starts(start, months + 1)[-1]
    rows = [r for r in rows if r.date < end]  # refunds can spill past the window
    rows.sort(key=lambda r: (r.date, r.description))
    assert all(r.category in CATEGORIES for r in rows)
    return rows


def write_bank_csv(rows: list[SynthTxn], path: Path, fmt: str = "signed") -> None:
    """Write rows the way a bank export looks: no labels, just date/description/amount.

    fmt="signed": Date,Description,Amount (negative = debit).
    fmt="debit_credit": Date,Description,Debit,Credit (both positive).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        if fmt == "signed":
            w.writerow(["Date", "Description", "Amount"])
            for r in rows:
                w.writerow(
                    [r.date.strftime("%m/%d/%Y"), r.description, f"{r.amount_cents / 100:.2f}"]
                )
        elif fmt == "debit_credit":
            w.writerow(["Date", "Description", "Debit", "Credit"])
            for r in rows:
                amt = f"{abs(r.amount_cents) / 100:.2f}"
                debit, credit = (amt, "") if r.amount_cents < 0 else ("", amt)
                w.writerow([r.date.isoformat(), r.description, debit, credit])
        else:
            raise ValueError(f"unknown format: {fmt}")


def write_labels_csv(rows: list[SynthTxn], path: Path) -> None:
    """Ground truth: same rows as the bank CSV plus the true merchant and category."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "description", "amount", "merchant", "category"])
        for r in rows:
            w.writerow(
                [
                    r.date.isoformat(),
                    r.description,
                    f"{r.amount_cents / 100:.2f}",
                    r.merchant,
                    r.category,
                ]
            )


def sample_eval_set(seed: int = 101, per_merchant: int = 3) -> list[tuple[str, SynthTxn]]:
    """Stratified sample for the labeled eval set: up to `per_merchant` rows per merchant
    per profile, refunds kept, drawn from a seed the dev data does not use."""
    rng = random.Random(seed)
    picked: list[tuple[str, SynthTxn]] = []
    for profile in ("personal", "business"):
        by_merchant: dict[str, list[SynthTxn]] = {}
        for r in generate(profile, seed=seed):
            by_merchant.setdefault(r.merchant, []).append(r)
        for name in sorted(by_merchant):
            rows = by_merchant[name]
            refunds = [r for r in rows if name in REFUND_MERCHANTS and r.amount_cents > 0]
            chosen = rng.sample(rows, min(per_merchant, len(rows)))
            chosen += [r for r in refunds[:1] if r not in chosen]
            picked += [(profile, r) for r in sorted(chosen, key=lambda r: r.date)]
    return picked


def write_eval_csv(path: Path, seed: int = 101, per_merchant: int = 3) -> int:
    rows = sample_eval_set(seed, per_merchant)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["profile", "date", "description", "amount", "merchant", "category"])
        for profile, r in rows:
            w.writerow(
                [
                    profile,
                    r.date.isoformat(),
                    r.description,
                    f"{r.amount_cents / 100:.2f}",
                    r.merchant,
                    r.category,
                ]
            )
    return len(rows)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Generate synthetic bank transactions.")
    p.add_argument("--profile", choices=["personal", "business"], default="personal")
    p.add_argument("--months", type=int, default=12)
    p.add_argument("--start", type=date.fromisoformat, default=date(2025, 1, 1))
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--format", choices=["signed", "debit_credit"], default="signed")
    p.add_argument("--out", type=Path, default=Path("data/synthetic"))
    p.add_argument("--eval-set", type=Path, help="write the stratified labeled set here and exit")
    args = p.parse_args(argv)

    if args.eval_set:
        n = write_eval_csv(args.eval_set)
        print(f"wrote {n} labeled rows to {args.eval_set}")
        return 0

    rows = generate(args.profile, args.start, args.months, args.seed)
    bank = args.out / f"{args.profile}_bank.csv"
    labels = args.out / f"{args.profile}_labels.csv"
    write_bank_csv(rows, bank, args.format)
    write_labels_csv(rows, labels)
    print(f"wrote {len(rows)} rows to {bank} and {labels}")
    return 0
