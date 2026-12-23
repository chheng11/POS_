"""Business logic for the POS.

The server is the source of truth: prices, discounts, totals and stock are
recomputed here rather than trusted from the browser. All writes run inside
BEGIN IMMEDIATE transactions so a checkout either fully succeeds or rolls back.
"""
from __future__ import annotations

import re
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Iterator

from config import DB_PATH, SHOP
from db import connect
from security import decode_image_payload

PRODUCT_COLUMNS = """
    p.id, p.category_id, p.name, p.sku, p.isbn, p.price_cents, p.stock_qty,
    p.low_stock_threshold, p.is_active, p.image_version, p.created_at, p.updated_at,
    CASE WHEN p.image_data IS NOT NULL THEN 1 ELSE 0 END AS has_image,
    c.name AS category_name, c.slug AS category_slug, c.color AS category_color
"""


class POSError(Exception):
    """A safe, user-facing API error."""

    def __init__(self, message: str, status: int = 400, code: str = "invalid_request"):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


@contextmanager
def _transaction(conn: sqlite3.Connection) -> Iterator[None]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except Exception:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _today() -> str:
    return date.today().isoformat()


def _as_int(value: Any, label: str, minimum: int | None = None, maximum: int | None = None) -> int:
    if isinstance(value, bool) or value is None or value == "":
        raise POSError(f"{label} is required.")
    try:
        if isinstance(value, float) and not value.is_integer():
            raise ValueError
        number = int(value)
    except (TypeError, ValueError):
        raise POSError(f"{label} must be a whole number.") from None
    if minimum is not None and number < minimum:
        raise POSError(f"{label} must be at least {minimum}.")
    if maximum is not None and number > maximum:
        raise POSError(f"{label} is too large.")
    return number


def _as_text(
    value: Any,
    label: str,
    *,
    required: bool = True,
    maximum: int = 200,
) -> str | None:
    if value is None:
        if required:
            raise POSError(f"{label} is required.")
        return None
    text = str(value).strip()
    if not text:
        if required:
            raise POSError(f"{label} is required.")
        return None
    if len(text) > maximum:
        raise POSError(f"{label} must be {maximum} characters or fewer.")
    return text


def _as_decimal(value: Any) -> Decimal:
    if isinstance(value, bool) or value is None or value == "":
        raise POSError("Discount value is required.")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise POSError("Discount value is not a valid number.") from None
    if not number.is_finite():
        raise POSError("Discount value is not a valid number.")
    return number


def _normalise_isbn(value: Any) -> str | None:
    raw = _as_text(value, "ISBN", required=False, maximum=32)
    if raw is None:
        return None
    isbn = re.sub(r"[-\s]", "", raw).upper()
    if not re.fullmatch(r"\d{9}[\dX]|\d{13}", isbn):
        raise POSError("ISBN must be 10 or 13 digits (ISBN-10 may end in X).")
    return isbn


def _validate_email(value: Any) -> str | None:
    text = _as_text(value, "Email", required=False, maximum=160)
    if text is None:
        return None
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", text):
        raise POSError("Enter a valid email address.")
    return text


def _category_row(conn: sqlite3.Connection, category_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM categories WHERE id = ?", (category_id,)).fetchone()
    if row is None:
        raise POSError("Choose a valid category.", 422, "unknown_category")
    return row


def _generate_sku(conn: sqlite3.Connection, category: sqlite3.Row) -> str:
    # "stationery" -> STA, "daily-essentials" -> DAI, "cards-gifts" -> CAR.
    letters = "".join(character for character in category["slug"].upper() if character.isalpha())
    prefix = letters[:3] or "SKU"
    for _ in range(50):
        candidate = f"{prefix}-{secrets.randbelow(9000) + 1000}"
        exists = conn.execute(
            "SELECT 1 FROM products WHERE sku = ? COLLATE NOCASE", (candidate,)
        ).fetchone()
        if not exists:
            return candidate
    raise POSError("Could not generate a SKU. Please enter one manually.", 500)


class POSService:
    def __init__(self, db_path: str | None = None, shop: dict[str, str] | None = None):
        self.db_path = db_path or str(DB_PATH)
        self.shop = shop or SHOP

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = connect(self.db_path)
        try:
            yield conn
        finally:
            conn.close()

    # ------------------------------------------------------------------ read
    def bootstrap(self) -> dict[str, Any]:
        return {
            "shop": dict(self.shop),
            "categories": self.list_categories(),
            "products": self.list_products(),
        }

    def list_categories(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT c.*,
                       COUNT(CASE WHEN p.is_active = 1 THEN 1 END) AS product_count
                FROM categories c
                LEFT JOIN products p ON p.category_id = c.id
                GROUP BY c.id
                ORDER BY c.sort_order, c.name
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def create_category(self, payload: dict[str, Any]) -> dict[str, Any]:
        name = _as_text(payload.get("name"), "Category name", maximum=50)
        assert name is not None
        color = self._category_color(payload.get("color"))
        with self._conn() as conn:
            duplicate = conn.execute(
                "SELECT 1 FROM categories WHERE LOWER(name) = LOWER(?)", (name,)
            ).fetchone()
            if duplicate:
                raise POSError("A category with that name already exists.", 409, "duplicate_category")
            base_slug = self._slugify(name)
            slug = base_slug
            counter = 2
            while conn.execute(
                "SELECT 1 FROM categories WHERE slug = ?", (slug,)
            ).fetchone():
                slug = f"{base_slug}-{counter}"
                counter += 1
            with _transaction(conn):
                sort_order = conn.execute(
                    "SELECT COALESCE(MAX(sort_order), 0) + 10 FROM categories"
                ).fetchone()[0]
                cursor = conn.execute(
                    """
                    INSERT INTO categories (name, slug, color, sort_order)
                    VALUES (?, ?, ?, ?)
                    """,
                    (name, slug, color, sort_order),
                )
                category = self._category_details(conn, int(cursor.lastrowid))
        return category

    def update_category(self, category_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        with self._conn() as conn:
            current = conn.execute(
                "SELECT * FROM categories WHERE id = ?", (category_id,)
            ).fetchone()
            if current is None:
                raise POSError("Category not found.", 404, "not_found")
            name = _as_text(payload.get("name", current["name"]), "Category name", maximum=50)
            assert name is not None
            color = self._category_color(payload.get("color", current["color"]))
            duplicate = conn.execute(
                "SELECT 1 FROM categories WHERE LOWER(name) = LOWER(?) AND id <> ?",
                (name, category_id),
            ).fetchone()
            if duplicate:
                raise POSError("A category with that name already exists.", 409, "duplicate_category")
            with _transaction(conn):
                conn.execute(
                    "UPDATE categories SET name = ?, color = ? WHERE id = ?",
                    (name, color, category_id),
                )
                category = self._category_details(conn, category_id)
        return category

    def delete_category(self, category_id: int) -> dict[str, Any]:
        with self._conn() as conn:
            with _transaction(conn):
                category = conn.execute(
                    "SELECT * FROM categories WHERE id = ?", (category_id,)
                ).fetchone()
                if category is None:
                    raise POSError("Category not found.", 404, "not_found")
                products = conn.execute(
                    "SELECT COUNT(*) FROM products WHERE category_id = ?", (category_id,)
                ).fetchone()[0]
                if products:
                    raise POSError(
                        "Move or archive every product in this category before deleting it.",
                        409,
                        "category_in_use",
                    )
                remaining = conn.execute("SELECT COUNT(*) FROM categories").fetchone()[0]
                if remaining <= 1:
                    raise POSError(
                        "The shop must keep at least one category.",
                        409,
                        "last_category",
                    )
                conn.execute("DELETE FROM categories WHERE id = ?", (category_id,))
        return {"id": int(category["id"]), "name": category["name"]}

    @staticmethod
    def _category_color(value: Any) -> str:
        color = str(value or "#245C47").strip()
        if not re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
            raise POSError("Choose a valid category colour.", 422, "invalid_color")
        return color.upper()

    @staticmethod
    def _slugify(value: str) -> str:
        slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
        return slug or "category"

    def _category_details(self, conn: sqlite3.Connection, category_id: int) -> dict[str, Any]:
        row = conn.execute(
            """
            SELECT c.*, COUNT(CASE WHEN p.is_active = 1 THEN 1 END) AS product_count
            FROM categories c
            LEFT JOIN products p ON p.category_id = c.id
            WHERE c.id = ?
            GROUP BY c.id
            """,
            (category_id,),
        ).fetchone()
        if row is None:
            raise POSError("Category not found.", 404, "not_found")
        return dict(row)

    def list_products(
        self,
        *,
        category_id: int | None = None,
        query: str = "",
        include_inactive: bool = False,
    ) -> list[dict[str, Any]]:
        where = [] if include_inactive else ["p.is_active = 1"]
        params: list[Any] = []
        if category_id:
            where.append("p.category_id = ?")
            params.append(category_id)
        if query.strip():
            q = f"%{query.strip().lower()}%"
            where.append(
                "(LOWER(p.name) LIKE ? OR LOWER(p.sku) LIKE ? OR COALESCE(p.isbn, '') LIKE ?)"
            )
            params.extend([q, q, q])
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        with self._conn() as conn:
            rows = conn.execute(
                f"""
                SELECT {PRODUCT_COLUMNS}
                FROM products p
                JOIN categories c ON c.id = p.category_id
                {clause}
                ORDER BY c.sort_order, p.name COLLATE NOCASE
                """,
                params,
            ).fetchall()
        return [self._product(row) for row in rows]

    def lookup(self, code: str) -> dict[str, Any]:
        raw = _as_text(code, "Barcode", maximum=80)
        assert raw is not None
        sku_code = raw.strip()
        isbn_code = re.sub(r"[^0-9Xx]", "", raw).upper()
        with self._conn() as conn:
            row = conn.execute(
                f"""
                SELECT {PRODUCT_COLUMNS}
                FROM products p
                JOIN categories c ON c.id = p.category_id
                WHERE p.is_active = 1
                  AND (p.sku = ? COLLATE NOCASE OR p.isbn = ?)
                LIMIT 1
                """,
                (sku_code, isbn_code),
            ).fetchone()
        if row is None:
            raise POSError("No active product matches that barcode.", 404, "not_found")
        return self._product(row)

    def get_product(self, product_id: int) -> dict[str, Any]:
        with self._conn() as conn:
            row = self._product_row(conn, product_id)
        return self._product(row)

    def get_product_image(self, product_id: int) -> tuple[str, bytes] | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT image_mime, image_data FROM products WHERE id = ?",
                (product_id,),
            ).fetchone()
        if row is None or not row["image_data"] or not row["image_mime"]:
            return None
        return row["image_mime"], bytes(row["image_data"])

    def get_sale(self, sale_id: int) -> dict[str, Any]:
        with self._conn() as conn:
            sale = self._sale_from_conn(conn, sale_id)
        if sale is None:
            raise POSError("Sale not found.", 404, "not_found")
        return sale

    # ----------------------------------------------------------------- write
    def create_product(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._conn() as conn:
            category_id = _as_int(payload.get("category_id"), "Category")
            category = _category_row(conn, category_id)
            name = _as_text(payload.get("name"), "Item name", maximum=120)
            assert name is not None
            sku_raw = _as_text(payload.get("sku"), "SKU", required=False, maximum=64)
            isbn = _normalise_isbn(payload.get("isbn"))
            price_cents = _as_int(payload.get("price_cents"), "Price", 0, 10_000_000)
            stock_qty = _as_int(payload.get("stock_qty", 0), "Stock", 0, 1_000_000)
            low_stock = _as_int(
                payload.get("low_stock_threshold", 5), "Low-stock alert", 0, 100_000
            )
            sku = sku_raw.upper() if sku_raw else _generate_sku(conn, category)
            image_action, image = self._prepare_image(payload)

            try:
                with _transaction(conn):
                    if image_action == "replace" and image is not None:
                        image_mime, image_data = image
                        cursor = conn.execute(
                            """
                            INSERT INTO products
                                (category_id, name, sku, isbn, price_cents, stock_qty,
                                 low_stock_threshold, image_mime, image_data, image_version)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                            """,
                            (
                                category_id,
                                name,
                                sku,
                                isbn,
                                price_cents,
                                stock_qty,
                                low_stock,
                                image_mime,
                                sqlite3.Binary(image_data),
                            ),
                        )
                    else:
                        cursor = conn.execute(
                            """
                            INSERT INTO products
                                (category_id, name, sku, isbn, price_cents, stock_qty,
                                 low_stock_threshold)
                            VALUES (?, ?, ?, ?, ?, ?, ?)
                            """,
                            (category_id, name, sku, isbn, price_cents, stock_qty, low_stock),
                        )
                    product_id = int(cursor.lastrowid)
                    if stock_qty:
                        conn.execute(
                            """
                            INSERT INTO stock_movements
                                (product_id, delta, balance_after, reason, note)
                            VALUES (?, ?, ?, 'initial', 'Opening stock')
                            """,
                            (product_id, stock_qty, stock_qty),
                        )
                    row = self._product_row(conn, product_id)
            except sqlite3.IntegrityError as exc:
                self._raise_catalog_conflict(exc)
                raise

        return self._product(row)

    def update_product(self, product_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        with self._conn() as conn:
            current = self._product_row(conn, product_id)
            category_id = _as_int(
                payload.get("category_id", current["category_id"]), "Category"
            )
            _category_row(conn, category_id)
            name = _as_text(payload.get("name", current["name"]), "Item name", maximum=120)
            assert name is not None
            sku_raw = _as_text(
                payload.get("sku", current["sku"]), "SKU", required=False, maximum=64
            )
            sku = (sku_raw or current["sku"]).upper()
            isbn = (
                _normalise_isbn(payload["isbn"])
                if "isbn" in payload
                else current["isbn"]
            )
            price_cents = _as_int(
                payload.get("price_cents", current["price_cents"]),
                "Price",
                0,
                10_000_000,
            )
            stock_qty = _as_int(
                payload.get("stock_qty", current["stock_qty"]),
                "Stock",
                0,
                1_000_000,
            )
            low_stock = _as_int(
                payload.get("low_stock_threshold", current["low_stock_threshold"]),
                "Low-stock alert",
                0,
                100_000,
            )
            stock_delta = stock_qty - int(current["stock_qty"])
            image_action, image = self._prepare_image(payload)

            image_sql = ""
            image_params: list[Any] = []
            if image_action == "replace" and image is not None:
                image_mime, image_data = image
                image_sql = ", image_mime = ?, image_data = ?, image_version = image_version + 1"
                image_params = [image_mime, sqlite3.Binary(image_data)]
            elif image_action == "remove":
                image_sql = ", image_mime = NULL, image_data = NULL, image_version = image_version + 1"

            try:
                with _transaction(conn):
                    conn.execute(
                        f"""
                        UPDATE products
                        SET category_id = ?, name = ?, sku = ?, isbn = ?,
                            price_cents = ?, stock_qty = ?, low_stock_threshold = ?,
                            updated_at = ?{image_sql}
                        WHERE id = ?
                        """,
                        [
                            category_id,
                            name,
                            sku,
                            isbn,
                            price_cents,
                            stock_qty,
                            low_stock,
                            _now(),
                            *image_params,
                            product_id,
                        ],
                    )
                    if stock_delta:
                        conn.execute(
                            """
                            INSERT INTO stock_movements
                                (product_id, delta, balance_after, reason, note)
                            VALUES (?, ?, ?, 'adjustment', 'Stock corrected in item editor')
                            """,
                            (product_id, stock_delta, stock_qty),
                        )
                    row = self._product_row(conn, product_id)
            except sqlite3.IntegrityError as exc:
                self._raise_catalog_conflict(exc)
                raise
        return self._product(row)

    def adjust_stock(
        self, product_id: int, delta: int, note: str | None = None
    ) -> dict[str, Any]:
        delta = _as_int(delta, "Stock change", -100_000, 100_000)
        if delta == 0:
            raise POSError("Stock change cannot be zero.")
        clean_note = _as_text(note, "Note", required=False, maximum=200) or (
            "Stock restocked" if delta > 0 else "Stock corrected"
        )
        with self._conn() as conn:
            with _transaction(conn):
                current = self._product_row(conn, product_id)
                if not current["is_active"]:
                    raise POSError("This item is archived.", 409, "archived")
                new_balance = int(current["stock_qty"]) + delta
                if new_balance < 0:
                    raise POSError(
                        f"Only {current['stock_qty']} in stock; cannot remove {abs(delta)}.",
                        409,
                        "insufficient_stock",
                    )
                conn.execute(
                    "UPDATE products SET stock_qty = ?, updated_at = ? WHERE id = ?",
                    (new_balance, _now(), product_id),
                )
                conn.execute(
                    """
                    INSERT INTO stock_movements
                        (product_id, delta, balance_after, reason, note)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        product_id,
                        delta,
                        new_balance,
                        "restock" if delta > 0 else "adjustment",
                        clean_note,
                    ),
                )
                row = self._product_row(conn, product_id)
        return self._product(row)

    def archive_product(self, product_id: int) -> dict[str, Any]:
        with self._conn() as conn:
            with _transaction(conn):
                self._product_row(conn, product_id)
                conn.execute(
                    "UPDATE products SET is_active = 0, updated_at = ? WHERE id = ?",
                    (_now(), product_id),
                )
                archived = self._product_row(conn, product_id)
        return self._product(archived)

    def create_sale(self, payload: dict[str, Any]) -> dict[str, Any]:
        client_ref = _as_text(payload.get("client_ref"), "Sale reference", required=False, maximum=80)
        with self._conn() as conn:
            with _transaction(conn):
                if client_ref:
                    existing = conn.execute(
                        "SELECT id FROM sales WHERE client_ref = ?", (client_ref,)
                    ).fetchone()
                    if existing:
                        return {
                            "sale": self._sale_from_conn(conn, int(existing["id"])),
                            "duplicate": True,
                        }

                sale = self._build_sale(conn, payload, client_ref)
                sale_id = sale["id"]

            result = self.get_sale(sale_id)
        return {"sale": result, "duplicate": False}

    def _build_sale(
        self,
        conn: sqlite3.Connection,
        payload: dict[str, Any],
        client_ref: str | None,
    ) -> dict[str, Any]:
        raw_items = payload.get("items")
        if not isinstance(raw_items, list) or not raw_items:
            raise POSError("Add at least one item before taking payment.")
        if len(raw_items) > 100:
            raise POSError("This cart has too many lines.")

        merged: dict[int, int] = {}
        for raw in raw_items:
            if not isinstance(raw, dict):
                raise POSError("One of the cart lines is invalid.")
            product_id = _as_int(raw.get("product_id"), "Product")
            quantity = _as_int(raw.get("quantity"), "Quantity", 1, 999)
            merged[product_id] = merged.get(product_id, 0) + quantity
            if merged[product_id] > 999:
                raise POSError("Quantity for one item cannot exceed 999.")

        payment_method = _as_text(
            payload.get("payment_method"), "Payment method", maximum=16
        )
        if payment_method not in {"cash", "qr", "card"}:
            raise POSError("Choose Cash, QR / transfer, or Card.")

        placeholders = ",".join("?" for _ in merged)
        rows = conn.execute(
            f"""
            SELECT id, name, sku, isbn, price_cents, stock_qty, is_active
            FROM products WHERE id IN ({placeholders})
            """,
            list(merged),
        ).fetchall()
        products = {int(row["id"]): row for row in rows}
        if len(products) != len(merged):
            raise POSError("One of the items is no longer available.", 409, "unavailable")
        if any(row["is_active"] != 1 for row in rows):
            raise POSError("One of the items is no longer available.", 409, "unavailable")

        # Check availability before building totals so the message names the item.
        for product_id, requested in merged.items():
            product = products[product_id]
            if int(product["stock_qty"]) < requested:
                if int(product["stock_qty"]) == 0:
                    raise POSError(
                        f"{product['name']} is out of stock.", 409, "insufficient_stock"
                    )
                raise POSError(
                    f"Only {product['stock_qty']} of {product['name']} left in stock.",
                    409,
                    "insufficient_stock",
                )

        subtotal_cents = sum(
            int(products[product_id]["price_cents"]) * quantity
            for product_id, quantity in merged.items()
        )
        discount_cents, discount_label = self._discount(
            payload.get("discount"), subtotal_cents
        )
        total_cents = subtotal_cents - discount_cents

        cash_tendered_cents: int | None = None
        change_cents: int | None = None
        if payment_method == "cash":
            cash_tendered_cents = _as_int(
                payload.get("cash_tendered_cents"), "Cash received", 0, 100_000_000
            )
            if cash_tendered_cents < total_cents:
                raise POSError("Cash received is less than the total.")
            change_cents = cash_tendered_cents - total_cents

        email = _validate_email(payload.get("customer_email"))
        phone = _as_text(payload.get("customer_phone"), "Phone", required=False, maximum=40)
        note = _as_text(payload.get("note"), "Note", required=False, maximum=500)
        cashier = _as_text(
            payload.get("cashier", self.shop.get("cashier", "Front desk")),
            "Cashier",
            maximum=60,
        ) or "Front desk"
        cashier_user_id = (
            _as_int(payload.get("cashier_user_id"), "Cashier")
            if payload.get("cashier_user_id") not in (None, "")
            else None
        )
        shift_id: int | None = None
        if cashier_user_id is not None:
            open_shift = conn.execute(
                "SELECT id FROM shifts WHERE user_id = ? AND closed_at IS NULL",
                (cashier_user_id,),
            ).fetchone()
            if open_shift is not None:
                shift_id = int(open_shift["id"])

        business_date = _today()
        sequence = (
            conn.execute(
                "SELECT COUNT(*) FROM sales WHERE business_date = ?", (business_date,)
            ).fetchone()[0]
            + 1
        )
        receipt_no = f"{business_date.replace('-', '')}-{sequence:03d}"
        created_at = _now()
        cursor = conn.execute(
            """
            INSERT INTO sales
                (receipt_no, client_ref, business_date, cashier, cashier_user_id,
                 shift_id, subtotal_cents, discount_cents, discount_label, total_cents,
                 payment_method, cash_tendered_cents, change_cents, customer_email,
                 customer_phone, note, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                receipt_no,
                client_ref,
                business_date,
                cashier,
                cashier_user_id,
                shift_id,
                subtotal_cents,
                discount_cents,
                discount_label,
                total_cents,
                payment_method,
                cash_tendered_cents,
                change_cents,
                email,
                phone,
                note,
                created_at,
            ),
        )
        sale_id = int(cursor.lastrowid)

        for product_id, quantity in merged.items():
            product = products[product_id]
            unit_price = int(product["price_cents"])
            updated = conn.execute(
                """
                UPDATE products
                SET stock_qty = stock_qty - ?, updated_at = ?
                WHERE id = ? AND is_active = 1 AND stock_qty >= ?
                """,
                (quantity, created_at, product_id, quantity),
            ).rowcount
            if updated != 1:
                raise POSError(
                    f"Stock for {product['name']} changed. Please try again.",
                    409,
                    "insufficient_stock",
                )
            balance = int(product["stock_qty"]) - quantity
            conn.execute(
                """
                INSERT INTO sale_items
                    (sale_id, product_id, product_name, sku, isbn, unit_price_cents,
                     quantity, line_total_cents)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sale_id,
                    product_id,
                    product["name"],
                    product["sku"],
                    product["isbn"],
                    unit_price,
                    quantity,
                    unit_price * quantity,
                ),
            )
            conn.execute(
                """
                INSERT INTO stock_movements
                    (product_id, delta, balance_after, reason, sale_id, note)
                VALUES (?, ?, ?, 'sale', ?, ?)
                """,
                (product_id, -quantity, balance, sale_id, receipt_no),
            )

        return {"id": sale_id, "receipt_no": receipt_no}

    def _discount(
        self, raw: Any, subtotal_cents: int
    ) -> tuple[int, str | None]:
        if raw in (None, {}):
            return 0, None
        if not isinstance(raw, dict):
            raise POSError("Discount is invalid.")
        discount_type = raw.get("type")
        if discount_type == "percent":
            percent = _as_decimal(raw.get("value"))
            if percent <= 0 or percent > 100:
                raise POSError("Percentage discount must be between 0 and 100.")
            amount = int(
                (Decimal(subtotal_cents) * percent / Decimal(100)).quantize(
                    Decimal("1"), rounding=ROUND_HALF_UP
                )
            )
            label = f"{self._trim_decimal(percent)}% discount"
        elif discount_type == "amount":
            amount = _as_int(raw.get("value"), "Discount amount", 0, subtotal_cents)
            label = "Manual discount"
        else:
            raise POSError("Discount type must be percent or amount.")
        if amount <= 0:
            return 0, None
        if amount > subtotal_cents:
            raise POSError("Discount cannot be greater than the subtotal.")
        return amount, label

    # ---------------------------------------------------------------- shifts
    def get_active_shift(self, user_id: int) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute(
                """
                SELECT sh.*, u.name AS user_name, u.role AS user_role
                FROM shifts sh
                JOIN users u ON u.id = sh.user_id
                WHERE sh.user_id = ? AND sh.closed_at IS NULL
                """,
                (int(user_id),),
            ).fetchone()
            if row is None:
                return None
            return self._shift_summary(conn, row)

    def start_shift(self, user_id: int, opening_float_cents: Any) -> dict[str, Any]:
        opening = _as_int(opening_float_cents, "Opening float", 0, 100_000_000)
        now = _now()
        with self._conn() as conn:
            try:
                with _transaction(conn):
                    existing = conn.execute(
                        "SELECT id FROM shifts WHERE user_id = ? AND closed_at IS NULL",
                        (user_id,),
                    ).fetchone()
                    if existing:
                        raise POSError(
                            "You already have an open shift. End it before starting another.",
                            409,
                            "shift_already_open",
                        )
                    cursor = conn.execute(
                        """
                        INSERT INTO shifts
                            (user_id, business_date, opened_at, opening_float_cents)
                        VALUES (?, ?, ?, ?)
                        """,
                        (user_id, _today(), now, opening),
                    )
                    shift_id = int(cursor.lastrowid)
            except sqlite3.IntegrityError:
                raise POSError(
                    "You already have an open shift.", 409, "shift_already_open"
                ) from None
            row = self._shift_row(conn, shift_id)
            return self._shift_summary(conn, row)

    def close_shift(
        self,
        shift_id: int,
        user_id: int,
        counted_cash_cents: Any,
        notes: Any = None,
    ) -> dict[str, Any]:
        counted = _as_int(counted_cash_cents, "Counted cash", 0, 100_000_000)
        clean_notes = _as_text(notes, "Notes", required=False, maximum=500)
        with self._conn() as conn:
            with _transaction(conn):
                row = conn.execute(
                    """
                    SELECT sh.*, u.name AS user_name, u.role AS user_role
                    FROM shifts sh
                    JOIN users u ON u.id = sh.user_id
                    WHERE sh.id = ?
                    """,
                    (shift_id,),
                ).fetchone()
                if row is None:
                    raise POSError("Shift not found.", 404, "not_found")
                if int(row["user_id"]) != int(user_id):
                    raise POSError(
                        "You can only end your own shift.", 403, "forbidden"
                    )
                if row["closed_at"] is not None:
                    raise POSError("That shift is already closed.", 409, "shift_closed")
                conn.execute(
                    """
                    UPDATE shifts
                    SET closed_at = ?, counted_cash_cents = ?, notes = ?
                    WHERE id = ? AND closed_at IS NULL
                    """,
                    (_now(), counted, clean_notes, shift_id),
                )
                refreshed = self._shift_row(conn, shift_id)
                return self._shift_summary(conn, refreshed)

    def list_shifts(self, business_date: str | None = None) -> list[dict[str, Any]]:
        report_date = self._validate_date(business_date)
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT sh.*, u.name AS user_name, u.role AS user_role
                FROM shifts sh
                JOIN users u ON u.id = sh.user_id
                WHERE sh.business_date = ?
                ORDER BY sh.opened_at DESC, sh.id DESC
                """,
                (report_date,),
            ).fetchall()
            return [self._shift_summary(conn, row) for row in rows]

    @staticmethod
    def _shift_row(conn: sqlite3.Connection, shift_id: int) -> sqlite3.Row:
        row = conn.execute(
            """
            SELECT sh.*, u.name AS user_name, u.role AS user_role
            FROM shifts sh
            JOIN users u ON u.id = sh.user_id
            WHERE sh.id = ?
            """,
            (shift_id,),
        ).fetchone()
        if row is None:
            raise POSError("Shift not found.", 404, "not_found")
        return row

    def _shift_summary(self, conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        totals = conn.execute(
            """
            SELECT COUNT(*) AS orders,
                   COALESCE(SUM(total_cents), 0) AS revenue_cents,
                   COALESCE(SUM(CASE WHEN payment_method = 'cash' THEN total_cents ELSE 0 END), 0) AS cash_cents,
                   COALESCE(SUM(CASE WHEN payment_method = 'qr' THEN total_cents ELSE 0 END), 0) AS qr_cents,
                   COALESCE(SUM(CASE WHEN payment_method = 'card' THEN total_cents ELSE 0 END), 0) AS card_cents
            FROM sales WHERE shift_id = ?
            """,
            (row["id"],),
        ).fetchone()
        items_sold = conn.execute(
            """
            SELECT COALESCE(SUM(si.quantity), 0)
            FROM sale_items si
            JOIN sales s ON s.id = si.sale_id
            WHERE s.shift_id = ?
            """,
            (row["id"],),
        ).fetchone()[0]
        opened = datetime.fromisoformat(row["opened_at"])
        closed = datetime.fromisoformat(row["closed_at"]) if row["closed_at"] else None
        end = closed or datetime.now().astimezone()
        duration = max(0, int((end - opened).total_seconds()))
        opening = int(row["opening_float_cents"])
        cash_sales = int(totals["cash_cents"])
        expected = opening + cash_sales
        counted = int(row["counted_cash_cents"]) if row["counted_cash_cents"] is not None else None
        return {
            "id": int(row["id"]),
            "user_id": int(row["user_id"]),
            "user_name": row["user_name"],
            "user_role": row["user_role"],
            "business_date": row["business_date"],
            "opened_at": row["opened_at"],
            "closed_at": row["closed_at"],
            "opening_float_cents": opening,
            "counted_cash_cents": counted,
            "cash_sales_cents": cash_sales,
            "expected_cash_cents": expected,
            "variance_cents": (counted - expected if counted is not None else None),
            "notes": row["notes"],
            "status": "closed" if closed else "open",
            "duration_seconds": duration,
            "summary": {
                "orders": int(totals["orders"]),
                "revenue_cents": int(totals["revenue_cents"]),
                "cash_cents": cash_sales,
                "qr_cents": int(totals["qr_cents"]),
                "card_cents": int(totals["card_cents"]),
                "items_sold": int(items_sold),
            },
        }

    # -------------------------------------------------------------- reporting
    def daily_report(self, business_date: str | None = None) -> dict[str, Any]:
        report_date = self._validate_date(business_date)
        with self._conn() as conn:
            totals = conn.execute(
                """
                SELECT COUNT(*) AS orders,
                       COALESCE(SUM(total_cents), 0) AS revenue_cents,
                       COALESCE(SUM(discount_cents), 0) AS discounts_cents
                FROM sales WHERE business_date = ?
                """,
                (report_date,),
            ).fetchone()
            items_sold = conn.execute(
                """
                SELECT COALESCE(SUM(si.quantity), 0)
                FROM sale_items si
                JOIN sales s ON s.id = si.sale_id
                WHERE s.business_date = ?
                """,
                (report_date,),
            ).fetchone()[0]
            payment_rows = conn.execute(
                """
                SELECT payment_method, COUNT(*) AS orders,
                       COALESCE(SUM(total_cents), 0) AS total_cents
                FROM sales WHERE business_date = ?
                GROUP BY payment_method
                """,
                (report_date,),
            ).fetchall()
            top_rows = conn.execute(
                """
                SELECT si.product_id, si.product_name, si.sku,
                       SUM(si.quantity) AS quantity,
                       SUM(si.line_total_cents) AS revenue_cents
                FROM sale_items si
                JOIN sales s ON s.id = si.sale_id
                WHERE s.business_date = ?
                GROUP BY si.product_id, si.product_name, si.sku
                ORDER BY quantity DESC, revenue_cents DESC
                LIMIT 6
                """,
                (report_date,),
            ).fetchall()
            close = conn.execute(
                "SELECT * FROM cash_drawer_days WHERE business_date = ?",
                (report_date,),
            ).fetchone()

        orders = int(totals["orders"])
        revenue = int(totals["revenue_cents"])
        payment_map = {
            row["payment_method"]: {
                "method": row["payment_method"],
                "orders": int(row["orders"]),
                "total_cents": int(row["total_cents"]),
            }
            for row in payment_rows
        }
        payments = [
            payment_map.get(
                method, {"method": method, "orders": 0, "total_cents": 0}
            )
            for method in ("cash", "qr", "card")
        ]
        cash_sales_cents = payment_map.get("cash", {}).get("total_cents", 0)
        opening_float_cents = int(close["opening_float_cents"]) if close else 0
        counted_cash_cents = int(close["counted_cash_cents"]) if close else None
        expected_cash_cents = opening_float_cents + cash_sales_cents
        variance_cents = (
            counted_cash_cents - expected_cash_cents
            if counted_cash_cents is not None
            else None
        )

        return {
            "date": report_date,
            "summary": {
                "orders": orders,
                "revenue_cents": revenue,
                "discounts_cents": int(totals["discounts_cents"]),
                "items_sold": int(items_sold),
                "average_sale_cents": (
                    (revenue + orders // 2) // orders if orders else 0
                ),
            },
            "payments": payments,
            "top_items": [
                {
                    "product_id": row["product_id"],
                    "product_name": row["product_name"],
                    "sku": row["sku"],
                    "quantity": int(row["quantity"]),
                    "revenue_cents": int(row["revenue_cents"]),
                }
                for row in top_rows
            ],
            "cash_drawer": {
                "is_reconciled": close is not None,
                "opening_float_cents": opening_float_cents,
                "cash_sales_cents": cash_sales_cents,
                "expected_cash_cents": expected_cash_cents,
                "counted_cash_cents": counted_cash_cents,
                "variance_cents": variance_cents,
                "notes": close["notes"] if close else None,
                "closed_by": close["closed_by"] if close else None,
                "closed_at": close["closed_at"] if close else None,
            },
            "shifts": self.list_shifts(report_date),
        }

    def save_cash_drawer(
        self,
        business_date: str,
        opening_float_cents: Any,
        counted_cash_cents: Any,
        notes: Any = None,
        closed_by: Any = None,
    ) -> dict[str, Any]:
        report_date = self._validate_date(business_date)
        opening = _as_int(opening_float_cents, "Opening float", 0, 100_000_000)
        counted = _as_int(counted_cash_cents, "Counted cash", 0, 100_000_000)
        clean_notes = _as_text(notes, "Notes", required=False, maximum=500)
        cashier = _as_text(closed_by, "Closed by", required=False, maximum=60) or self.shop.get(
            "cashier", "Front desk"
        )
        now = _now()
        with self._conn() as conn:
            with _transaction(conn):
                conn.execute(
                    """
                    INSERT INTO cash_drawer_days
                        (business_date, opening_float_cents, counted_cash_cents,
                         notes, closed_by, closed_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(business_date) DO UPDATE SET
                        opening_float_cents = excluded.opening_float_cents,
                        counted_cash_cents = excluded.counted_cash_cents,
                        notes = excluded.notes,
                        closed_by = excluded.closed_by,
                        updated_at = excluded.updated_at
                    """,
                    (report_date, opening, counted, clean_notes, cashier, now, now),
                )
        return self.daily_report(report_date)

    # ---------------------------------------------------------------- helpers
    @staticmethod
    def _validate_date(value: str | None) -> str:
        if not value:
            return _today()
        try:
            parsed = datetime.strptime(value, "%Y-%m-%d").date()
        except (TypeError, ValueError):
            raise POSError("Date must use YYYY-MM-DD format.") from None
        if parsed > date.today():
            raise POSError("Reports are not available for future dates.")
        return parsed.isoformat()

    @staticmethod
    def _trim_decimal(number: Decimal) -> str:
        rendered = format(number.normalize(), "f")
        return rendered.rstrip("0").rstrip(".") if "." in rendered else rendered

    @staticmethod
    def _product(row: sqlite3.Row) -> dict[str, Any]:
        product = dict(row)
        has_image = bool(product.pop("has_image", 0))
        product.pop("image_data", None)
        image_version = int(product.pop("image_version", 0) or 0)
        product["is_active"] = bool(product["is_active"])
        product["low_stock"] = int(product["stock_qty"]) <= int(
            product["low_stock_threshold"]
        )
        product["has_image"] = has_image
        product["image_url"] = (
            f"/media/products/{product['id']}?v={image_version}" if has_image else None
        )
        return product

    @staticmethod
    def _product_row(conn: sqlite3.Connection, product_id: int) -> sqlite3.Row:
        row = conn.execute(
            f"""
            SELECT {PRODUCT_COLUMNS}
            FROM products p
            JOIN categories c ON c.id = p.category_id
            WHERE p.id = ?
            """,
            (product_id,),
        ).fetchone()
        if row is None:
            raise POSError("Item not found.", 404, "not_found")
        return row

    @staticmethod
    def _prepare_image(payload: dict[str, Any]) -> tuple[str, tuple[str, bytes] | None]:
        action = str(payload.get("image_action") or "keep").strip().lower()
        if action == "keep":
            return "keep", None
        if action == "remove":
            return "remove", None
        if action != "replace":
            raise POSError("Image action must be keep, replace, or remove.")
        try:
            image_data, image_mime = decode_image_payload(
                payload.get("image_data"), payload.get("image_mime")
            )
        except ValueError as exc:
            raise POSError(str(exc), 422, "invalid_image") from None
        return "replace", (image_mime, image_data)

    def _sale_from_conn(
        self, conn: sqlite3.Connection, sale_id: int
    ) -> dict[str, Any] | None:
        row = conn.execute("SELECT * FROM sales WHERE id = ?", (sale_id,)).fetchone()
        if row is None:
            return None
        items = conn.execute(
            """
            SELECT product_id, product_name, sku, isbn, unit_price_cents,
                   quantity, line_total_cents
            FROM sale_items WHERE sale_id = ? ORDER BY id
            """,
            (sale_id,),
        ).fetchall()
        sale = dict(row)
        sale["items"] = [dict(item) for item in items]
        return sale

    @staticmethod
    def _raise_catalog_conflict(exc: sqlite3.IntegrityError) -> None:
        message = str(exc)
        if "products.sku" in message:
            raise POSError("That SKU is already used by another item.", 409, "duplicate_sku")
        if "products.isbn" in message:
            raise POSError("That ISBN is already used by another item.", 409, "duplicate_isbn")
        raise POSError("The item could not be saved.", 409, "conflict")
