"""Fixed category list shared by the generator, store, server and agent."""

CATEGORIES: tuple[str, ...] = (
    "Income",
    "Transfers",
    "Rent & Mortgage",
    "Utilities",
    "Groceries",
    "Dining",
    "Transportation",
    "Travel",
    "Shopping",
    "Subscriptions",
    "Health",
    "Insurance",
    "Entertainment",
    "Fees & Interest",
    "Software & SaaS",
    "Office & Supplies",
    "Advertising",
    "Professional Services",
    "Shipping",
)

# Categories that move money but are not spending. Spend summaries leave them out.
NON_SPEND: frozenset[str] = frozenset({"Income", "Transfers"})


# One line per category. The labeled set follows these, and the agent prompt uses them.
GUIDE: dict[str, str] = {
    "Income": (
        "Payroll, client payments, payment processor payouts (and refunds paid back to"
        " customers), interest earned, card rewards, tax refunds."
    ),
    "Transfers": (
        "Moves between own accounts, credit card payments, money sent to people (Venmo,"
        " Zelle, Cash App), ATM cash, brokerage contributions."
    ),
    "Rent & Mortgage": "Home rent or mortgage; office or coworking rent for a business.",
    "Utilities": "Power, gas, water, internet, phone.",
    "Groceries": "Supermarkets and warehouse clubs.",
    "Dining": "Restaurants, cafes, food delivery.",
    "Transportation": "Rideshare, transit, fuel, parking.",
    "Travel": "Flights, long-distance trains, hotels, short-term rentals.",
    "Shopping": "General retail, electronics and marketplaces for personal use.",
    "Subscriptions": "Personal media, app and software subscriptions, memberships.",
    "Health": "Pharmacy, doctors, gyms.",
    "Insurance": "Auto, renters, home, business insurance premiums.",
    "Entertainment": "Movies, events, games.",
    "Fees & Interest": "Bank fees, overdraft, foreign transaction fees, interest charged.",
    "Software & SaaS": "Software, cloud hosting and developer tools paid by a business.",
    "Office & Supplies": (
        "Office supplies, electronics and equipment for a business, incl. marketplace orders."
    ),
    "Advertising": "Paid ads on search and social platforms.",
    "Professional Services": "Accounting, legal, contractors and freelancers.",
    "Shipping": "Postage and parcel carriers.",
}
assert set(GUIDE) == set(CATEGORIES)


def is_valid(category: str) -> bool:
    return category in CATEGORIES
