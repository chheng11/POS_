-- Page & Parcel POS — canonical SQLite schema.
-- All monetary values are integer minor units (cents) to avoid floating-point drift.
-- The application sets PRAGMA foreign_keys = ON for every connection.

PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------------------
-- 1. Catalog categories
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS categories (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT    NOT NULL UNIQUE,
    slug        TEXT    NOT NULL UNIQUE,
    color       TEXT    NOT NULL DEFAULT '#245C47',
    sort_order  INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime'))
);

-- ---------------------------------------------------------------------------
-- 2. People and sessions
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS users (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    name           TEXT    NOT NULL,
    username       TEXT    NOT NULL UNIQUE COLLATE NOCASE,
    role           TEXT    NOT NULL CHECK (role IN ('admin', 'manager', 'staff')),
    password_hash  TEXT    NOT NULL,
    is_active      INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    last_login_at  TEXT,
    created_at     TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    updated_at     TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash  TEXT    PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at  TEXT    NOT NULL,
    expires_at  TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_sessions_user
    ON sessions (user_id);

CREATE INDEX IF NOT EXISTS ix_sessions_expiry
    ON sessions (expires_at);

-- ---------------------------------------------------------------------------
-- 3. Products / inventory
--    Photos are stored as a BLOB so a single database backup includes them.
--    image_version is bumped whenever a photo changes and makes the media URL
--    cache-bustable without exposing a filename or a large data URL in JSON.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS products (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    category_id          INTEGER NOT NULL REFERENCES categories(id) ON DELETE RESTRICT,
    name                 TEXT    NOT NULL,
    sku                  TEXT    NOT NULL COLLATE NOCASE,
    isbn                 TEXT    COLLATE NOCASE,
    price_cents          INTEGER NOT NULL CHECK (price_cents >= 0),
    stock_qty            INTEGER NOT NULL DEFAULT 0 CHECK (stock_qty >= 0),
    low_stock_threshold  INTEGER NOT NULL DEFAULT 5 CHECK (low_stock_threshold >= 0),
    is_active            INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    image_mime           TEXT,
    image_data           BLOB,
    image_version        INTEGER NOT NULL DEFAULT 0,
    created_at           TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    updated_at           TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime'))
);

-- SKUs are the first barcode fallback; ISBN is a second lookup key.
CREATE UNIQUE INDEX IF NOT EXISTS ux_products_sku
    ON products (sku);

CREATE UNIQUE INDEX IF NOT EXISTS ux_products_isbn
    ON products (isbn)
    WHERE isbn IS NOT NULL AND isbn <> '';

CREATE INDEX IF NOT EXISTS ix_products_category
    ON products (category_id, is_active);

CREATE INDEX IF NOT EXISTS ix_products_name
    ON products (name);

-- ---------------------------------------------------------------------------
-- 4. Register shifts
--    A shift is one person's clock-in / clock-out period. Sales reference the
--    shift that was open when they were completed. A partial unique index
--    ensures a person can only have one open shift at a time.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS shifts (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id              INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    business_date        TEXT    NOT NULL,
    opened_at            TEXT    NOT NULL,
    closed_at            TEXT,
    opening_float_cents  INTEGER NOT NULL DEFAULT 0 CHECK (opening_float_cents >= 0),
    counted_cash_cents   INTEGER CHECK (counted_cash_cents IS NULL OR counted_cash_cents >= 0),
    notes                TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_shifts_one_open_per_user
    ON shifts (user_id) WHERE closed_at IS NULL;

CREATE INDEX IF NOT EXISTS ix_shifts_business_date
    ON shifts (business_date, opened_at);

-- ---------------------------------------------------------------------------
-- 5. Sales header
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS sales (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    receipt_no           TEXT    NOT NULL UNIQUE,
    client_ref           TEXT    UNIQUE,              -- idempotency key from the register
    business_date        TEXT    NOT NULL,            -- local day used for end-of-day reports
    cashier              TEXT    NOT NULL DEFAULT 'Front desk',
    cashier_user_id      INTEGER REFERENCES users(id) ON DELETE SET NULL,
    shift_id             INTEGER REFERENCES shifts(id) ON DELETE SET NULL,
    subtotal_cents       INTEGER NOT NULL CHECK (subtotal_cents >= 0),
    discount_cents       INTEGER NOT NULL DEFAULT 0 CHECK (discount_cents >= 0),
    discount_label       TEXT,
    total_cents          INTEGER NOT NULL CHECK (total_cents >= 0),
    payment_method       TEXT    NOT NULL CHECK (payment_method IN ('cash', 'qr', 'card')),
    cash_tendered_cents  INTEGER CHECK (cash_tendered_cents IS NULL OR cash_tendered_cents >= 0),
    change_cents         INTEGER CHECK (change_cents IS NULL OR change_cents >= 0),
    customer_email       TEXT,
    customer_phone       TEXT,
    note                 TEXT,
    created_at           TEXT    NOT NULL,             -- ISO-8601 with local offset
    CHECK (discount_cents <= subtotal_cents),
    CHECK (total_cents = subtotal_cents - discount_cents)
);

CREATE INDEX IF NOT EXISTS ix_sales_business_date
    ON sales (business_date, created_at);

-- ---------------------------------------------------------------------------
-- 6. Immutable line-item snapshots
--    Product name, SKU, and price are copied at checkout so old receipts do not
--    change when the catalog is edited later.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS sale_items (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    sale_id           INTEGER NOT NULL REFERENCES sales(id) ON DELETE CASCADE,
    product_id        INTEGER REFERENCES products(id) ON DELETE SET NULL,
    product_name      TEXT    NOT NULL,
    sku               TEXT    NOT NULL,
    isbn              TEXT,
    unit_price_cents  INTEGER NOT NULL CHECK (unit_price_cents >= 0),
    quantity          INTEGER NOT NULL CHECK (quantity > 0),
    line_total_cents  INTEGER NOT NULL CHECK (line_total_cents = unit_price_cents * quantity)
);

CREATE INDEX IF NOT EXISTS ix_sale_items_sale
    ON sale_items (sale_id);

CREATE INDEX IF NOT EXISTS ix_sale_items_product
    ON sale_items (product_id);

-- ---------------------------------------------------------------------------
-- 7. Stock ledger — every stock change is traceable
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS stock_movements (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id    INTEGER NOT NULL REFERENCES products(id) ON DELETE RESTRICT,
    delta         INTEGER NOT NULL CHECK (delta <> 0),
    balance_after INTEGER NOT NULL CHECK (balance_after >= 0),
    reason        TEXT    NOT NULL CHECK (reason IN ('initial', 'sale', 'restock', 'adjustment', 'return')),
    sale_id       INTEGER REFERENCES sales(id) ON DELETE SET NULL,
    note          TEXT,
    created_at    TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime'))
);

CREATE INDEX IF NOT EXISTS ix_stock_movements_product
    ON stock_movements (product_id, created_at);

-- ---------------------------------------------------------------------------
-- 8. Daily cash-drawer reconciliation
--    Expected cash and variance are deliberately derived at read time:
--    opening float + net cash sales - counted cash. This avoids a stale stored
--    variance if a sale is edited or entered late.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cash_drawer_days (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    business_date        TEXT    NOT NULL UNIQUE,
    opening_float_cents  INTEGER NOT NULL DEFAULT 0 CHECK (opening_float_cents >= 0),
    counted_cash_cents   INTEGER NOT NULL CHECK (counted_cash_cents >= 0),
    notes                TEXT,
    closed_by            TEXT    NOT NULL DEFAULT 'Front desk',
    closed_at            TEXT    NOT NULL,
    updated_at           TEXT    NOT NULL
);

-- Schema version is set programmatically by db.init_db after migrations run.
-- Current version: 3

