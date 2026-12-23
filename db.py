"""SQLite connection, schema migration, and bootstrap helpers."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from config import DB_PATH, SEED_DEMO
from seed import seed_database, seed_default_users

SCHEMA_PATH = Path(__file__).resolve().with_name("schema.sql")
SCHEMA_VERSION = 3


def connect(db_path: Path | str = DB_PATH) -> sqlite3.Connection:
    """Open a connection with the safety settings this POS relies on."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=8, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def _column_names(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}


def _migrate(conn: sqlite3.Connection) -> None:
    """Bring a version-1 database up to the current schema in place."""
    product_columns = _column_names(conn, "products")
    additions = {
        "image_mime": "TEXT",
        "image_data": "BLOB",
        "image_version": "INTEGER NOT NULL DEFAULT 0",
    }
    for column, definition in additions.items():
        if column not in product_columns:
            conn.execute(f"ALTER TABLE products ADD COLUMN {column} {definition}")

    sale_columns = _column_names(conn, "sales")
    if "cashier_user_id" not in sale_columns:
        conn.execute(
            "ALTER TABLE sales ADD COLUMN cashier_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL"
        )
    if "shift_id" not in sale_columns:
        conn.execute(
            "ALTER TABLE sales ADD COLUMN shift_id INTEGER REFERENCES shifts(id) ON DELETE SET NULL"
        )

    conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_shift ON sales (shift_id)")
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def init_db(db_path: Path | str = DB_PATH, seed_demo: bool | None = None) -> None:
    """Create or migrate the schema, then seed categories/products and users."""
    conn = connect(db_path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        _migrate(conn)

        category_count = conn.execute("SELECT COUNT(*) FROM categories").fetchone()[0]
        if category_count == 0:
            seed_database(
                conn,
                include_demo_products=SEED_DEMO if seed_demo is None else seed_demo,
            )
        seed_default_users(conn)
    finally:
        conn.close()
