"""Store-level configuration.

Edit SHOP once for a new shop, or override the common values with environment
variables. No build step or external services are required.
"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _env(name: str, default: str) -> str:
    value = os.environ.get(name, "").strip()
    return value or default


SHOP = {
    "name": _env("POS_SHOP_NAME", "Page & Parcel"),
    "tagline": _env("POS_SHOP_TAGLINE", "Books · Paper · Everyday"),
    "cashier": _env("POS_CASHIER", "Front desk"),
    "currency_code": _env("POS_CURRENCY", "USD"),
    "currency_symbol": _env("POS_CURRENCY_SYMBOL", "$"),
    "receipt_footer": _env(
        "POS_RECEIPT_FOOTER", "Thank you for shopping local. See you soon!"
    ),
}

_db_override = os.environ.get("POS_DB", "").strip()
DB_PATH = Path(_db_override).expanduser() if _db_override else ROOT / "data" / "pos.db"

# A new database starts with the demo catalog so the UI is immediately usable.
# For a real shop, set POS_SEED_DEMO=0 before the first launch: the standard
# categories are created but no products are inserted.
SEED_DEMO = os.environ.get("POS_SEED_DEMO", "1").strip().lower() not in {"0", "false", "no"}

# These are only used when the users table is empty (first launch / upgrade).
# Change the passwords after signing in. Environment overrides are useful when
# preparing a fresh installation for a real shop.
INITIAL_ACCOUNTS = [
    {
        "name": "Store Admin",
        "username": "admin",
        "role": "admin",
        "password": _env("POS_INITIAL_ADMIN_PASSWORD", "admin123"),
    },
    {
        "name": "Shop Manager",
        "username": "manager",
        "role": "manager",
        "password": _env("POS_INITIAL_MANAGER_PASSWORD", "manager123"),
    },
    {
        "name": "Front Counter",
        "username": "staff",
        "role": "staff",
        "password": _env("POS_INITIAL_STAFF_PASSWORD", "staff123"),
    },
]

try:
    SESSION_HOURS = max(1, min(24 * 30, int(os.environ.get("POS_SESSION_HOURS", "12"))))
except ValueError:
    SESSION_HOURS = 12

SESSION_COOKIE = "page_parcel_session"
