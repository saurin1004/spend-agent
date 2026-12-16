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


def is_valid(category: str) -> bool:
    return category in CATEGORIES
