"""Page & Parcel POS — a zero-dependency local web server.

Run:
    python app.py
    python app.py --host 0.0.0.0 --port 8765

The application is intentionally single-tenant and offline-first. Bind to
127.0.0.1 unless you intentionally want tablets on the same LAN to connect.
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import re
import sqlite3
import sys
import threading
import time
import traceback
import webbrowser
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from auth import AuthService
from config import DB_PATH, ROOT, SESSION_COOKIE, SESSION_HOURS, SHOP
from db import init_db
from receipt import render_receipt
from service import POSError, POSService

STATIC_DIR = (ROOT / "static").resolve()
MAX_BODY_BYTES = 8_000_000
SAFE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "SAMEORIGIN",
}


class POSHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "PageAndParcelPOS/2.0"
    service: POSService
    auth_service: AuthService

    # --------------------------------------------------------------- routing
    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._dispatch("PUT")

    def do_DELETE(self) -> None:  # noqa: N802
        self._dispatch("DELETE")

    def _dispatch(self, method: str) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)
        self.session_token = self._read_cookie(SESSION_COOKIE)
        self.current_user: dict[str, Any] | None = None
        try:
            # The app shell and its static assets are public so the login screen
            # can load. Every piece of shop data is behind authentication below.
            if method == "GET" and path == "/":
                self._serve_static("index.html")
                return
            if method == "GET" and path.startswith("/static/"):
                self._serve_static(path.removeprefix("/static/"))
                return
            if method == "GET" and path == "/favicon.ico":
                self._send_bytes(b"", "image/x-icon", 204)
                return
            if method == "GET" and path == "/health":
                self._send_json({"ok": True})
                return

            if path == "/api/auth/me" and method == "GET":
                self.current_user = self.auth_service.get_session_user(self.session_token)
                self._send_json({"shop": SHOP, "user": self.current_user})
                return
            if path == "/api/auth/login" and method == "POST":
                self._handle_login()
                return
            if path == "/api/auth/logout" and method == "POST":
                self.auth_service.logout(self.session_token)
                self._send_json(
                    {"ok": True},
                    extra_headers={"Set-Cookie": self._clear_session_cookie()},
                )
                return

            self.current_user = self.auth_service.get_session_user(self.session_token)
            if self.current_user is None:
                self._deny_anonymous(path)
                return

            if path.startswith("/api/"):
                self._route_api(method, path, query)
            elif method == "GET" and re.fullmatch(r"/receipt/\d+", path):
                sale_id = int(path.rsplit("/", 1)[1])
                self._serve_receipt(sale_id, query)
            elif method == "GET" and re.fullmatch(r"/media/products/\d+", path):
                product_id = int(path.rsplit("/", 1)[1])
                self._serve_product_image(product_id)
            else:
                self._not_found(path)
        except POSError as exc:
            self._send_json(
                {"error": {"message": exc.message, "code": exc.code}}, exc.status
            )
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:
            traceback.print_exc()
            try:
                self._send_json(
                    {"error": {"message": "Something went wrong. Please try again.", "code": "server_error"}},
                    500,
                )
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _route_api(self, method: str, path: str, query: dict[str, list[str]]) -> None:
        if path.startswith("/api/reports"):
            self._require_permission("reports")

        if path.startswith("/api/products") and method in {"POST", "PUT", "DELETE"}:
            self._require_permission("inventory")

        if path.startswith("/api/categories") and method in {"POST", "PUT", "DELETE"}:
            self._require_permission("inventory")

        if path == "/api/users" or re.fullmatch(r"/api/users/\d+", path):
            self._require_permission("staff")
            if method == "GET" and path == "/api/users":
                self._send_json({"users": self.auth_service.list_users()})
                return
            if method == "POST" and path == "/api/users":
                user = self.auth_service.create_user(self._read_json())
                self._send_json({"user": user}, 201)
                return
            user_match = re.fullmatch(r"/api/users/(\d+)", path)
            if user_match and method == "PUT":
                user = self.auth_service.update_user(
                    int(user_match.group(1)), self._read_json(), self.current_user
                )
                self._send_json({"user": user})
                return
            raise POSError("User route not found.", 404, "not_found")

        if path == "/api/account/password" and method == "POST":
            payload = self._read_json()
            self.auth_service.change_password(
                self.current_user["id"],
                payload.get("current_password"),
                payload.get("new_password"),
                self.session_token,
            )
            self._send_json({"ok": True})
            return

        if method == "GET" and path == "/api/shifts/current":
            self._send_json(
                {"shift": self.service.get_active_shift(self.current_user["id"])}
            )
            return

        if method == "POST" and path == "/api/shifts/start":
            self._require_permission("sell")
            payload = self._read_json()
            shift = self.service.start_shift(
                self.current_user["id"], payload.get("opening_float_cents", 0)
            )
            self._send_json({"shift": shift}, 201)
            return

        shift_close_match = re.fullmatch(r"/api/shifts/(\d+)/close", path)
        if shift_close_match and method == "POST":
            self._require_permission("sell")
            payload = self._read_json()
            shift = self.service.close_shift(
                int(shift_close_match.group(1)),
                self.current_user["id"],
                payload.get("counted_cash_cents"),
                payload.get("notes"),
            )
            self._send_json({"shift": shift})
            return

        if method == "GET" and path == "/api/bootstrap":
            self._send_json(self.service.bootstrap())
            return

        if method == "GET" and path == "/api/categories":
            self._send_json({"categories": self.service.list_categories()})
            return

        if method == "POST" and path == "/api/categories":
            self._require_permission("inventory")
            category = self.service.create_category(self._read_json())
            self._send_json({"category": category}, 201)
            return

        category_match = re.fullmatch(r"/api/categories/(\d+)", path)
        if category_match:
            category_id = int(category_match.group(1))
            if method == "PUT":
                self._require_permission("inventory")
                category = self.service.update_category(category_id, self._read_json())
                self._send_json({"category": category})
                return
            if method == "DELETE":
                self._require_permission("inventory")
                self._send_json({"category": self.service.delete_category(category_id)})
                return

        if method == "GET" and path == "/api/products":
            category_raw = self._query_first(query, "category")
            category_id = int(category_raw) if category_raw and category_raw.isdigit() else None
            include_inactive = self._query_first(query, "include_inactive") == "1"
            products = self.service.list_products(
                category_id=category_id,
                query=self._query_first(query, "q") or "",
                include_inactive=include_inactive,
            )
            self._send_json({"products": products})
            return

        if method == "POST" and path == "/api/products":
            self._require_permission("inventory")
            product = self.service.create_product(self._read_json())
            self._send_json({"product": product}, 201)
            return

        product_match = re.fullmatch(r"/api/products/(\d+)", path)
        if product_match:
            product_id = int(product_match.group(1))
            if method == "GET":
                self._send_json({"product": self.service.get_product(product_id)})
                return
            if method == "PUT":
                self._require_permission("inventory")
                product = self.service.update_product(product_id, self._read_json())
                self._send_json({"product": product})
                return
            if method == "DELETE":
                self._require_permission("inventory")
                self._send_json({"product": self.service.archive_product(product_id)})
                return

        stock_match = re.fullmatch(r"/api/products/(\d+)/stock", path)
        if stock_match and method == "POST":
            self._require_permission("inventory")
            payload = self._read_json()
            product = self.service.adjust_stock(
                int(stock_match.group(1)),
                payload.get("delta"),
                payload.get("note"),
            )
            self._send_json({"product": product})
            return

        if method == "GET" and path == "/api/lookup":
            code = self._query_first(query, "code") or ""
            self._send_json({"product": self.service.lookup(code)})
            return

        if method == "POST" and path == "/api/sales":
            self._require_permission("sell")
            payload = self._read_json()
            # The server owns identity; never trust a cashier name from the browser.
            payload["cashier"] = self.current_user["name"]
            payload["cashier_user_id"] = self.current_user["id"]
            self._send_json(self.service.create_sale(payload), 201)
            return

        sale_match = re.fullmatch(r"/api/sales/(\d+)", path)
        if sale_match and method == "GET":
            self._send_json({"sale": self.service.get_sale(int(sale_match.group(1)))})
            return

        if method == "GET" and path == "/api/reports/daily":
            self._send_json(
                self.service.daily_report(self._query_first(query, "date"))
            )
            return

        if method == "POST" and path == "/api/reports/cash-drawer":
            payload = self._read_json()
            report = self.service.save_cash_drawer(
                payload.get("date"),
                payload.get("opening_float_cents"),
                payload.get("counted_cash_cents"),
                payload.get("notes"),
                self.current_user["name"],
            )
            self._send_json({"report": report})
            return

        raise POSError("API route not found.", 404, "not_found")

    # ------------------------------------------------------------------- auth
    def _handle_login(self) -> None:
        payload = self._read_json()
        token, user = self.auth_service.login(
            payload.get("username"), payload.get("password")
        )
        self._send_json(
            {"user": user},
            extra_headers={"Set-Cookie": self._session_cookie(token)},
        )

    def _require_permission(self, permission: str) -> None:
        if permission not in self.current_user.get("permissions", []):
            raise POSError(
                "Your account does not have permission for this action.",
                403,
                "forbidden",
            )

    def _deny_anonymous(self, path: str) -> None:
        if path.startswith("/api/"):
            raise POSError(
                "Please sign in to continue.", 401, "unauthorized"
            )
        if path.startswith("/receipt/"):
            self._redirect("/")
            return
        if path.startswith("/media/"):
            self._send_bytes(b"Sign in to view this image.", "text/plain; charset=utf-8", 401)
            return
        self._redirect("/")

    def _read_cookie(self, name: str) -> str | None:
        header = self.headers.get("Cookie")
        if not header:
            return None
        cookies = SimpleCookie()
        try:
            cookies.load(header)
        except Exception:
            return None
        morsel = cookies.get(name)
        return morsel.value if morsel else None

    @staticmethod
    def _session_cookie(token: str) -> str:
        return (
            f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; "
            f"Max-Age={SESSION_HOURS * 3600}"
        )

    @staticmethod
    def _clear_session_cookie() -> str:
        return f"{SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"

    # -------------------------------------------------------------- responses
    def _serve_product_image(self, product_id: int) -> None:
        image = self.service.get_product_image(product_id)
        if image is None:
            self._not_found(f"/media/products/{product_id}")
            return
        mime, body = image
        self.send_response(200)
        for name, value in SAFE_HEADERS.items():
            self.send_header(name, value)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "private, max-age=86400")
        self.end_headers()
        self.wfile.write(body)

    def _serve_receipt(self, sale_id: int, query: dict[str, list[str]]) -> None:
        sale = self.service.get_sale(sale_id)
        auto_print = self._query_first(query, "print") == "1"
        body = render_receipt(sale, SHOP, auto_print=auto_print).encode("utf-8")
        self.send_response(200)
        for name, value in SAFE_HEADERS.items():
            self.send_header(name, value)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _serve_static(self, relative: str) -> None:
        if not relative or "\x00" in relative:
            self._not_found(relative)
            return
        target = (STATIC_DIR / relative).resolve()
        if target != STATIC_DIR and STATIC_DIR not in target.parents:
            self._not_found(relative)
            return
        if not target.is_file():
            self._not_found(relative)
            return
        content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in {
            "application/javascript",
            "application/json",
            "image/svg+xml",
        }:
            content_type += "; charset=utf-8"
        body = target.read_bytes()
        self.send_response(200)
        for name, value in SAFE_HEADERS.items():
            self.send_header(name, value)
        if target.name == "index.html":
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; img-src 'self' data: blob:; "
                "style-src 'self' 'unsafe-inline'; script-src 'self'; "
                "connect-src 'self'; font-src 'self'; base-uri 'none'; "
                "form-action 'self'; frame-ancestors 'self'",
            )
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(
        self,
        payload: Any,
        status: int = 200,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        for name, value in SAFE_HEADERS.items():
            self.send_header(name, value)
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, location: str) -> None:
        self.send_response(302)
        for name, value in SAFE_HEADERS.items():
            self.send_header(name, value)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def _send_bytes(self, body: bytes, content_type: str, status: int = 200) -> None:
        self.send_response(status)
        for name, value in SAFE_HEADERS.items():
            self.send_header(name, value)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _not_found(self, path: str) -> None:
        if path.startswith("/api/"):
            raise POSError("API route not found.", 404, "not_found")
        body = b"Not found"
        self.send_response(404)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # ----------------------------------------------------------------- input
    def _read_json(self) -> dict[str, Any]:
        raw_length = self.headers.get("Content-Length")
        try:
            length = int(raw_length or 0)
        except ValueError:
            raise POSError("Invalid request length.") from None
        if length <= 0:
            raise POSError("Request body is required.")
        if length > MAX_BODY_BYTES:
            raise POSError("Request is too large.", 413, "payload_too_large")
        body = self.rfile.read(length)
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise POSError("Invalid JSON request.") from None
        if not isinstance(payload, dict):
            raise POSError("Request body must be a JSON object.")
        return payload

    @staticmethod
    def _query_first(query: dict[str, list[str]], key: str) -> str | None:
        values = query.get(key)
        return values[0] if values else None

    def log_message(self, fmt: str, *args: Any) -> None:
        # Keep the register's terminal quiet for normal traffic and expected
        # validation errors. Server faults are still reported by _dispatch.
        if len(args) > 1:
            try:
                if int(args[1]) < 500:
                    return
            except (TypeError, ValueError):
                pass
        sys.stderr.write(
            "%s - - [%s] %s\n"
            % (self.address_string(), self.log_date_time_string(), fmt % args)
        )


class POSServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def create_server(
    host: str, port: int, db_path: str | Path, seed_demo: bool | None = None
) -> POSServer:
    init_db(db_path, seed_demo=seed_demo)
    service = POSService(str(db_path), SHOP)
    auth_service = AuthService(str(db_path))
    handler = type(
        "BoundPOSHandler",
        (POSHandler,),
        {"service": service, "auth_service": auth_service},
    )
    return POSServer((host, port), handler)


def main() -> int:
    parser = argparse.ArgumentParser(description="Page & Parcel POS")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: localhost)")
    parser.add_argument("--port", type=int, default=8765, help="Port (default: 8765)")
    parser.add_argument("--db", default=str(DB_PATH), help="Path to the SQLite database")
    parser.add_argument(
        "--open",
        action="store_true",
        help="Open the register in the default browser once the server is ready",
    )
    args = parser.parse_args()

    try:
        server = create_server(args.host, args.port, args.db)
    except OSError as exc:
        print(f"Could not start the POS server: {exc}", file=sys.stderr)
        return 1
    except sqlite3.Error as exc:
        print(f"Could not open the POS database: {exc}", file=sys.stderr)
        return 1

    shown_host = "127.0.0.1" if args.host in {"0.0.0.0", "::"} else args.host
    print("")
    print(f"  {SHOP['name']} POS")
    print(f"  Local:   http://{shown_host}:{args.port}")
    if args.host in {"0.0.0.0", "::"}:
        print(f"  Network: http://<this-computer's-LAN-IP>:{args.port}")
    print(f"  Data:    {Path(args.db).resolve()}")
    print("  Stop:    Ctrl+C")
    print("")

    if args.open:
        browser_url = f"http://{shown_host}:{args.port}"

        def open_browser() -> None:
            time.sleep(0.8)
            try:
                webbrowser.open(browser_url)
            except Exception:
                pass

        threading.Thread(target=open_browser, daemon=True).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nClosing the register.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
