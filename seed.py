"""Demo catalog for a neighborhood books / stationery / daily-goods shop.

These products are intentionally fictional. Replace them through the Inventory
screen when setting up a real shop. The seed only runs against an empty database.
"""
from __future__ import annotations

import sqlite3

from config import INITIAL_ACCOUNTS
from security import hash_password

CATEGORIES = [
    ("Books", "books", "#2F6B5E", 10),
    ("Stationery", "stationery", "#C76B3F", 20),
    ("Daily Essentials", "daily-essentials", "#426F90", 30),
    ("Cards & Gifts", "cards-gifts", "#8A5A7C", 40),
]

# name, sku, isbn, price_cents, stock_qty, low_stock_threshold, category_id
PRODUCTS = [
    ("The Quiet Hour", "BK-001", "9781739500015", 1890, 8, 3, 1),
    ("Salt & Cedar", "BK-002", "9781739500022", 1450, 11, 3, 1),
    ("A Field Guide to Small Joys", "BK-003", "9781739500039", 2200, 5, 3, 1),
    ("Milo & the Moon", "BK-004", "9781739500046", 990, 14, 4, 1),
    ("Kitchen Table Stories", "BK-005", "9781739500053", 1680, 3, 3, 1),
    ("Every Day Botany", "BK-006", "9781739500060", 2400, 0, 3, 1),
    ("A5 Dot-Grid Notebook", "STA-001", None, 650, 24, 6, 2),
    ("Gel Pen Trio · 0.5 mm", "STA-002", None, 420, 31, 8, 2),
    ("Brass Pocket Ruler", "STA-003", None, 890, 6, 3, 2),
    ("Kraft Index Cards · 50", "STA-004", None, 380, 18, 5, 2),
    ("Washi Tape Duo", "STA-005", None, 350, 12, 5, 2),
    ("Fountain Pen Ink · Forest", "STA-006", None, 1200, 4, 3, 2),
    ("A4 Clipboard · Natural", "STA-007", None, 740, 9, 3, 2),
    ("Lavender Hand Soap", "DAY-001", None, 590, 16, 5, 3),
    ("Cotton Hand Towel", "DAY-002", None, 750, 7, 3, 3),
    ("Beeswax Candle · Amber", "DAY-003", None, 1100, 10, 4, 3),
    ("Insulated Water Bottle", "DAY-004", None, 1800, 5, 3, 3),
    ("Herbal Tea Sachets", "DAY-005", None, 680, 13, 5, 3),
    ("Canvas Market Tote", "DAY-006", None, 1250, 8, 3, 3),
    ("Citrus Lip Balm", "DAY-007", None, 320, 22, 6, 3),
    ("Birthday Card · Pressed Flowers", "GFT-001", None, 450, 15, 5, 4),
    ("Thank-You Card Set · 6", "GFT-002", None, 800, 9, 3, 4),
    ("Linen Bookmark", "GFT-003", None, 280, 26, 6, 4),
    ("Small Ceramic Dish", "GFT-004", None, 1400, 2, 3, 4),
    ("Wrapping Paper Sheet", "GFT-005", None, 250, 17, 6, 4),
    ("Kraft Gift Bag", "GFT-006", None, 180, 30, 8, 4),
]


def seed_database(conn: sqlite3.Connection, include_demo_products: bool = True) -> None:
    """Insert categories and, on a demo run, the sample catalog."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.executemany(
            """
            INSERT INTO categories (name, slug, color, sort_order)
            VALUES (?, ?, ?, ?)
            """,
            CATEGORIES,
        )
        if include_demo_products:
            conn.executemany(
                """
                INSERT INTO products
                    (name, sku, isbn, price_cents, stock_qty, low_stock_threshold, category_id)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                PRODUCTS,
            )
            conn.executemany(
                """
                INSERT INTO stock_movements
                    (product_id, delta, balance_after, reason, note)
                VALUES (?, ?, ?, 'initial', 'Opening stock')
                """,
                [
                    (index, product[4], product[4])
                    for index, product in enumerate(PRODUCTS, start=1)
                    if product[4] > 0
                ],
            )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def seed_default_users(conn: sqlite3.Connection) -> None:
    """Create the three starter accounts when no users exist yet."""
    count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    if count:
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        for account in INITIAL_ACCOUNTS:
            conn.execute(
                """
                INSERT INTO users (name, username, role, password_hash)
                VALUES (?, ?, ?, ?)
                """,
                (
                    account["name"],
                    account["username"],
                    account["role"],
                    hash_password(account["password"]),
                ),
            )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
