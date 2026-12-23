"""Users, roles, and cookie-session authentication."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

from config import SESSION_HOURS
from db import connect
from security import (
    generate_session_token,
    hash_password,
    hash_session_token,
    normalize_username,
    validate_password,
    verify_password,
)
from service import POSError

ROLE_LABELS = {
    "admin": "Administrator",
    "manager": "Manager",
    "staff": "Staff",
}
ROLE_PERMISSIONS = {
    "admin": ("sell", "inventory", "reports", "staff"),
    "manager": ("sell", "inventory", "reports"),
    "staff": ("sell",),
}
ROLES = tuple(ROLE_LABELS)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def _text(value: Any, label: str, *, minimum: int = 1, maximum: int = 120) -> str:
    text = str(value or "").strip()
    if len(text) < minimum:
        raise POSError(f"{label} is required.")
    if len(text) > maximum:
        raise POSError(f"{label} must be {maximum} characters or fewer.")
    return text


def _role(value: Any) -> str:
    role = str(value or "").strip().lower()
    if role not in ROLES:
        raise POSError("Choose Administrator, Manager, or Staff.")
    return role


def _boolean(value: Any, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if value in (0, 1):
        return bool(value)
    raise POSError("Active status must be true or false.")


class AuthService:
    def __init__(self, db_path: str):
        self.db_path = db_path

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = connect(self.db_path)
        try:
            yield conn
        finally:
            conn.close()

    # ------------------------------------------------------------------ login
    def login(self, username: Any, password: Any) -> tuple[str, dict[str, Any]]:
        raw_username = str(username or "").strip()
        raw_password = str(password or "")
        if not raw_username or not raw_password:
            raise POSError("Enter your username and password.", 401, "invalid_credentials")
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE username = ? COLLATE NOCASE",
                (raw_username,),
            ).fetchone()
            if row is None or not verify_password(raw_password, row["password_hash"]):
                raise POSError("Incorrect username or password.", 401, "invalid_credentials")
            if not row["is_active"]:
                raise POSError(
                    "This account is inactive. Ask an administrator for help.",
                    403,
                    "inactive_account",
                )

            now = _utc_now()
            token = generate_session_token()
            expires = now + timedelta(hours=SESSION_HOURS)
            conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (_iso(now),))
            conn.execute(
                "INSERT INTO sessions (token_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                (hash_session_token(token), row["id"], _iso(now), _iso(expires)),
            )
            conn.execute(
                "UPDATE users SET last_login_at = ? WHERE id = ?",
                (_iso(now), row["id"]),
            )
            refreshed = conn.execute("SELECT * FROM users WHERE id = ?", (row["id"],)).fetchone()
        return token, self.public_user(refreshed)

    def get_session_user(self, token: str | None) -> dict[str, Any] | None:
        if not token:
            return None
        now = _iso(_utc_now())
        with self._conn() as conn:
            row = conn.execute(
                """
                SELECT u.*
                FROM sessions s
                JOIN users u ON u.id = s.user_id
                WHERE s.token_hash = ? AND s.expires_at > ? AND u.is_active = 1
                """,
                (hash_session_token(token), now),
            ).fetchone()
        return self.public_user(row) if row else None

    def logout(self, token: str | None) -> None:
        if not token:
            return
        with self._conn() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (hash_session_token(token),))

    # ------------------------------------------------------------------ users
    def list_users(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT * FROM users
                ORDER BY CASE role WHEN 'admin' THEN 0 WHEN 'manager' THEN 1 ELSE 2 END,
                         is_active DESC, name COLLATE NOCASE
                """
            ).fetchall()
        return [self.public_user(row) for row in rows]

    def create_user(self, payload: dict[str, Any]) -> dict[str, Any]:
        name = _text(payload.get("name"), "Full name", minimum=2, maximum=80)
        try:
            username = normalize_username(payload.get("username"))
            password = validate_password(payload.get("password"))
        except ValueError as exc:
            raise POSError(str(exc)) from None
        role = _role(payload.get("role"))
        active = _boolean(payload.get("is_active"), True)
        now = _iso(_utc_now())
        try:
            with self._conn() as conn:
                cursor = conn.execute(
                    """
                    INSERT INTO users
                        (name, username, role, password_hash, is_active, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (name, username, role, hash_password(password), int(active), now, now),
                )
                row = conn.execute(
                    "SELECT * FROM users WHERE id = ?", (cursor.lastrowid,)
                ).fetchone()
        except sqlite3.IntegrityError:
            raise POSError("That username is already in use.", 409, "duplicate_username") from None
        return self.public_user(row)

    def update_user(
        self, user_id: int, payload: dict[str, Any], acting_user: dict[str, Any]
    ) -> dict[str, Any]:
        with self._conn() as conn:
            existing = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            if existing is None:
                raise POSError("That person was not found.", 404, "not_found")
            name = _text(payload.get("name", existing["name"]), "Full name", minimum=2, maximum=80)
            try:
                username = normalize_username(payload.get("username", existing["username"]))
            except ValueError as exc:
                raise POSError(str(exc)) from None
            role = _role(payload.get("role", existing["role"]))
            active = _boolean(payload.get("is_active"), bool(existing["is_active"]))
            new_password = payload.get("password")
            new_password = str(new_password) if new_password not in (None, "") else None

            self._check_admin_safety(conn, existing, role, active, acting_user)
            if new_password:
                try:
                    validate_password(new_password)
                except ValueError as exc:
                    raise POSError(str(exc)) from None

            now = _iso(_utc_now())
            password_changed = bool(new_password)
            try:
                if password_changed:
                    conn.execute(
                        """
                        UPDATE users
                        SET name = ?, username = ?, role = ?, is_active = ?,
                            password_hash = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            name,
                            username,
                            role,
                            int(active),
                            hash_password(new_password),
                            now,
                            user_id,
                        ),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE users
                        SET name = ?, username = ?, role = ?, is_active = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (name, username, role, int(active), now, user_id),
                    )
                if password_changed or role != existing["role"] or not active:
                    conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
                row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            except sqlite3.IntegrityError:
                raise POSError("That username is already in use.", 409, "duplicate_username") from None
        return self.public_user(row)

    def _check_admin_safety(
        self,
        conn: sqlite3.Connection,
        existing: sqlite3.Row,
        new_role: str,
        new_active: bool,
        acting_user: dict[str, Any],
    ) -> None:
        is_self = int(existing["id"]) == int(acting_user["id"])
        losing_admin = existing["role"] == "admin" and existing["is_active"] and (
            new_role != "admin" or not new_active
        )
        if is_self and (new_role != existing["role"] or bool(new_active) != bool(existing["is_active"])):
            raise POSError(
                "You cannot change your own role or deactivate your own account.",
                409,
                "self_access_change",
            )
        if losing_admin:
            active_admins = conn.execute(
                "SELECT COUNT(*) FROM users WHERE role = 'admin' AND is_active = 1"
            ).fetchone()[0]
            if active_admins <= 1:
                raise POSError(
                    "At least one active administrator is required.",
                    409,
                    "last_admin",
                )

    def change_password(
        self,
        user_id: int,
        current_password: Any,
        new_password: Any,
        current_token: str,
    ) -> None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            if row is None:
                raise POSError("Account not found.", 404, "not_found")
            if not verify_password(str(current_password or ""), row["password_hash"]):
                raise POSError("Your current password is incorrect.", 400, "wrong_password")
            try:
                clean = validate_password(new_password)
            except ValueError as exc:
                raise POSError(str(exc)) from None
            if verify_password(clean, row["password_hash"]):
                raise POSError("Choose a password different from your current one.")
            conn.execute(
                "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?",
                (hash_password(clean), _iso(_utc_now()), user_id),
            )
            conn.execute(
                "DELETE FROM sessions WHERE user_id = ? AND token_hash <> ?",
                (user_id, hash_session_token(current_token)),
            )

    # ---------------------------------------------------------------- helpers
    @classmethod
    def public_user(cls, row: sqlite3.Row | None) -> dict[str, Any]:
        if row is None:
            raise POSError("User not found.", 404, "not_found")
        role = row["role"]
        return {
            "id": int(row["id"]),
            "name": row["name"],
            "username": row["username"],
            "role": role,
            "role_label": ROLE_LABELS.get(role, role.title()),
            "permissions": list(ROLE_PERMISSIONS.get(role, ())),
            "is_active": bool(row["is_active"]),
            "last_login_at": row["last_login_at"],
            "created_at": row["created_at"],
        }
