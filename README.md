# Page & Parcel POS

A fast, offline-first point of sale for a neighborhood shop selling **books, stationery, cards, and daily essentials** — now with **role-based staff accounts** and **product photos**.

**Admin · Manager · Staff.** Each role gets exactly the controls it needs. The server enforces permissions; hiding a button in the interface is only the visible half.

![Admin checkout](screenshots/role-photo.png)

**More screens:** [login](screenshots/login.png) · [team & roles](screenshots/role-team.png) · [product photo editor](screenshots/role-photo-editor.png) · [account](screenshots/role-account.png) · [staff view](screenshots/role-staff.png) · [receipt](screenshots/receipt.png) · [mobile](screenshots/mobile-role-admin.png)

## What is included

| Area | What works |
|---|---|
| Access control | Secure sign-in, server-side sessions, Admin / Manager / Staff permissions, Admin team page, activate/deactivate accounts, reset passwords |
| Sell | Instant search, keyboard-wedge barcode scanning, category filters, one-tap add, cart persistence, quantity controls, percentage or amount discounts |
| Payments | Cash with quick-tender chips and change calculation, QR / bank transfer, card; server-side totals and atomic stock updates |
| Receipts | 80 mm browser print layout, receipt re-print, email / SMS receipt text via the device's mail or messaging app |
| Catalog | Add/edit items, categories, price, SKU, ISBN, stock threshold, restock, archive, **product photo upload** |
| Photos | JPG/PNG/WebP, automatic resize, preview in the item editor, checkout cards, and inventory list; stored inside the SQLite backup |
| End of day | Revenue, transaction count, average basket, items sold, top sellers, payment mix, cash drawer reconciliation with variance |
| Design | Touch-sized controls, strong price hierarchy, warm high-contrast visual system, keyboard shortcuts, responsive bottom-sheet cart |
| Reliability | SQLite transactions, stock guards, integer-cent money, idempotent checkout retries, snapshot line items |

## Quick start

**Requirements:** Python 3.10+ (SQLite is built in). No third-party Python packages are used.

### Windows — easiest

1. Install Python 3.10+ from [python.org](https://www.python.org/downloads/windows/) and tick **“Add python.exe to PATH.”**
2. Open this folder in File Explorer.
3. Double-click **`START-POS.bat`**.
4. The server starts and opens **http://127.0.0.1:8765**.
5. Keep the black terminal window open while using the register. Press `Ctrl+C` there to stop it.

Do not double-click `static/index.html` directly — the UI must be served by the local Python server so it can reach the database.

### Manual command

```powershell
# Windows
py -3 app.py --open

# macOS / Linux
python3 app.py --open
```

Omit `--open` to open the URL yourself. Default: **http://127.0.0.1:8765**. Override with `--port 9000`.

On first launch the app creates `data/pos.db` and loads a fictional demo catalog of 26 items. Sales and accounts are real database records.

A beginner-friendly printable guide is included in [`START-HERE.txt`](START-HERE.txt).

## Starter accounts

The database is seeded once, when there are no users yet:

| Role | Username | Starter password | Name |
|---|---|---|---|
| Administrator | `admin` | `admin123` | Store Admin |
| Manager | `manager` | `manager123` | Shop Manager |
| Staff | `staff` | `staff123` | Front Counter |

> **Change all three passwords before real use.** Sign in, tap your name at the top right, then use **Your account → Change your password**. Admins can reset anyone’s password from **Team → Edit** and can deactivate accounts that should no longer sign in.

Initial credentials can be overridden before the first launch with environment variables:

```powershell
$env:POS_INITIAL_ADMIN_PASSWORD = "a-long-unique-password"
$env:POS_INITIAL_MANAGER_PASSWORD = "another-unique-password"
$env:POS_INITIAL_STAFF_PASSWORD = "a-third-unique-password"
py -3 app.py --open
```

These variables only matter when the `users` table is empty. Changing them later does **not** change existing passwords.

## Roles at a glance

| Capability | Administrator | Manager | Staff |
|---|:---:|:---:|:---:|
| Checkout / reprint receipt | ✓ | ✓ | ✓ |
| Inventory, restock, photos | ✓ | ✓ | — |
| Reports & cash reconciliation | ✓ | ✓ | — |
| Create/edit accounts & roles | ✓ | — | — |
| Change own password | ✓ | ✓ | ✓ |

The backend checks every request:
- Staff cannot read `/api/reports/*` or `/api/users`.
- Staff cannot create, edit, archive, or restock products.
- Managers cannot manage accounts.
- Sales are stamped with the signed-in person’s name and user ID; the browser is never allowed to choose a different cashier.
- The last active administrator is protected, and an administrator cannot demote or deactivate themselves by accident.

Sessions use an HTTP-only, SameSite cookie and last **12 hours** by default. Override with `POS_SESSION_HOURS`. Passwords are stored as salted PBKDF2-SHA256 hashes, never plain text.

## How to add product images

Photos are a normal part of the item editor. No image files need to be placed in a folder manually.

1. Sign in as **Administrator** or **Manager**.
2. Open **Inventory**.
3. Choose **Add item**, or click **Edit** on an existing item.
4. In the **Product photo** area, click **Choose photo**.
5. Pick a `.jpg`, `.png`, or `.webp` file from your computer.
6. The browser resizes the image automatically; check the preview.
7. Fill in the item details and click **Save item**.
8. The photo now appears on the Sell screen cards and in the Inventory list.

**Remove or change a photo:** open the item again, click **Change photo**, or click **Remove**, then save. The old image version is replaced immediately.

The image is stored as a BLOB in `data/pos.db` (max 1.5 MB after processing), so one database backup includes the product photos. The browser compresses to JPEG before sending.

The demo catalog starts **without** photos, so those cards show a category-colored placeholder until you add your own. The checkout screenshot above is illustrative of a catalog that already has a photo.

## The daily flow

### 1. Sign in and sell

- Sign in with your own account. The header shows your name and role.
- Scan a barcode with a USB/Bluetooth scanner (it behaves as a keyboard), or press **F2** and type a name, SKU, or ISBN.
- Tap any product card or scan again to add quantities.
- Use the cart's **− / +** controls. The trash icon removes a line.
- **Add a discount** → choose `%` or a fixed amount, or tap a preset.
- Press **F4** or the large green **Take payment** area.

### 2. Take payment

- **Cash:** type the cash received or tap a quick-tender amount. Change due is calculated instantly.
- **QR / Transfer:** confirm the transfer in the shop's banking app, then complete the sale.
- **Card:** confirm the terminal shows approved, then complete.

The server recomputes every price and total from the database, stamps the signed-in cashier, and updates stock in one transaction. A unique client reference prevents a double sale if a response is lost and the request retried.

### 3. Finish the receipt

- Change due, total, and receipt number stay on screen until **Done — start a new sale**.
- **Print receipt** opens the 80 mm thermal layout and triggers the browser print dialog.
- A customer email or mobile number can open the system mail / messaging app with a complete receipt summary.
- Past receipts remain available at `/receipt/<sale-id>` to signed-in staff.

### 4. Manage inventory

- **Inventory → Add item** or edit/restock an existing row.
- Categories are assignable; SKU can be auto-generated when blank.
- ISBN accepts ISBN-10 or ISBN-13, with hyphens removed.
- **+ Restock** records a stock-in movement and updates the count immediately.
- **Archive item** removes an item from checkout while preserving past line items and reports.
- Add a photo either while creating the item or when editing it.

### 5. Manage the team

Only an Administrator sees **Team**.

- **Add person:** full name, username, role, initial password.
- **Edit:** change name, username, role, optional new password, or active status.
- Deactivated accounts cannot sign in; their existing sessions are invalidated.
- Changing a role or resetting a password signs that person out of existing sessions.
- The interface prevents an Admin from changing their own role or deactivating themselves; use **Your account** for your own password.

Every signed-in account can open **Your account** from the top-right name chip to change its own password or sign out.

### 6. End of day

- Open **Reports** (Administrator/Manager only), choose the day.
- Review revenue, transactions, average sale, items sold, top sellers, and payment mix.
- Enter the opening float and counted cash. Expected cash = opening float + cash sales; variance is live.
- Save the reconciliation with optional notes. The closeout records who saved it.

## Keyboard shortcuts

| Key | Action |
|---|---|
| `F2` | Focus product search (also inventory search) |
| `F4` | Open payment from the Sell screen |
| `Esc` | Close a dialog / close the mobile cart |
| `Enter` | In search, add an exact SKU/ISBN match or the only visible result |
| Scanner `Enter` / `Tab` suffix | Adds the scanned item instantly |

Barcode scanners that emulate a keyboard need no setup. Scanner input is ignored on other screens and while a dialog is open.

## Receipt printer setup

The receipt page is designed for an **80 mm thermal roll**:

- CSS page size: `80 mm × 200 mm`, 3 mm margin. Adjust the `@page` rule in [`receipt.py`](receipt.py) if your roll or driver needs a different length.
- In the browser print dialog, choose the thermal printer, set scaling to **100%**, and turn off browser headers/footers.
- Test one receipt before the first shift. Drivers vary.
- The end-of-day report is designed for A4.

**Digital receipt note:** the starter uses `mailto:` and `sms:` deep links so it works without an API key. For automatic sending, add a provider adapter (Resend/Postmark/Twilio/etc.) behind the same “send receipt” action. Do not put provider secrets in the browser.

## Payments: what is wired up vs. what needs a provider

- The three payment methods, cash change, totals, and cash drawer accounting are fully implemented.
- No card processor or bank QR provider is connected. Card and QR screens confirm a payment in an existing terminal or shop QR.
- For production, call the provider from the server, verify a webhook/response, then complete the sale. Keep the server-side stock transaction as the source of truth.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `POS_SHOP_NAME` | `Page & Parcel` | Name on header and receipts |
| `POS_SHOP_TAGLINE` | `Books · Paper · Everyday` | Small descriptor |
| `POS_CURRENCY` | `USD` | ISO currency code |
| `POS_CURRENCY_SYMBOL` | `$` | Currency symbol |
| `POS_RECEIPT_FOOTER` | `Thank you for shopping local. See you soon!` | Receipt closing line |
| `POS_DB` | `data/pos.db` | SQLite database path |
| `POS_SEED_DEMO` | `1` | Set to `0` before first launch for categories without demo products |
| `POS_SESSION_HOURS` | `12` | Sign-in session length |
| `POS_INITIAL_ADMIN_PASSWORD` | `admin123` | First-seed admin password only |
| `POS_INITIAL_MANAGER_PASSWORD` | `manager123` | First-seed manager password only |
| `POS_INITIAL_STAFF_PASSWORD` | `staff123` | First-seed staff password only |

For a different shop identity, edit [`config.py`](config.py). Restart after environment changes.

To use the register on a tablet on the shop LAN:

```powershell
py -3 app.py --host 0.0.0.0 --port 8765
```

Then open `http://<register-computer-LAN-IP>:8765`. The default bind is `127.0.0.1`.

## Start a real shop

1. Stop the app.
2. Remove the demo database **only if it contains no data you need**: `data/pos.db` (and `-wal` / `-shm` if present).
3. Start with demo products disabled:

   **PowerShell (Windows)**
   ```powershell
   $env:POS_SEED_DEMO = "0"
   py -3 app.py --open
   ```

   **macOS / Linux**
   ```bash
   POS_SEED_DEMO=0 python3 app.py --open
   ```

   This creates the four standard categories and the three starter accounts, with no demo products.
4. Sign in as `admin`, add your real items and photos, then change all starter passwords.
5. Configure shop name/currency/receipt footer in environment variables or [`config.py`](config.py).

## Architecture

```
Browser (vanilla SPA)
   │  Cookie session + fetch JSON
   ▼
Python ThreadingHTTPServer
   │  auth.py: users, roles, sessions
   │  service.py: pricing, stock, sales, reports
   ▼
SQLite (WAL)  data/pos.db
   ├─ users / sessions
   ├─ categories / products (photos stored as BLOBs)
   ├─ sales / sale_items
   ├─ stock_movements
   └─ cash_drawer_days
```

No CDN assets, webfonts, or JS packages are used, so a register keeps working offline. The browser only needs the local server.

### Project map

```
START-POS.bat          Windows double-click launcher (starts server + browser)
START-HERE.txt         plain-language setup, accounts, photos, first-run guide
app.py                 HTTP auth gate, API routes, static/receipt/media serving
auth.py                users, roles, permissions, sessions, password changes
security.py            PBKDF2 password hashing, session tokens, image validation
service.py             catalog + checkout business rules, image storage, reports
db.py                  SQLite connection, schema migration, seeding
schema.sql             canonical database schema (version 2)
seed.py                categories, demo products, starter accounts
receipt.py             server-rendered 80 mm receipt
config.py              shop identity, starter accounts, session length, DB path
run.ps1 / run.sh       optional command-line wrappers
static/
  index.html           login, register, dialogs
  styles.css           design system, role UI, responsive layout
  app.js               auth gate, register, roles, photos, reports
tests/test_pos.py      service and HTTP integration tests
docs/
  database-schema.md   step-by-step schema rationale
  ui-flow.md           layout, roles, photos, interaction flows
  api.md               JSON API reference
```

## Data, backup, and safety

- **Money is integer cents.** Float rounding never touches a stored total.
- **Sales are transactional:** sale header, immutable line snapshots, stock decrements, and stock-ledger entries either all succeed or roll back.
- **Product history is preserved.** Line items copy the product name, SKU, ISBN, and price at sale time.
- **Photos are in the database**, so a single backup captures catalog, accounts, sales, and images.
- **Stock cannot go negative.** Checkout and adjustments use guarded updates.
- **Passwords** are salted PBKDF2-SHA256 hashes. Sessions are stored hashed; cookies are HTTP-only and SameSite=Lax.
- **Backups:** stop the register first, then copy `data/pos.db` (plus `-wal`/`-shm` if present). For a live database, use SQLite's backup API or a filesystem snapshot that includes WAL.
- **Local network warning:** there is no TLS or enterprise SSO. Bind to `127.0.0.1` unless the machine is on a trusted shop network; do not expose directly to the public internet. Change default passwords immediately.
- **Upgrade from v1:** the app automatically adds the users/sessions/product-image columns to an existing database. Existing products are preserved (without photos) and three starter accounts are created if no users exist.

## Testing

```powershell
# Windows
py -3 -m unittest discover -s tests -v

# macOS / Linux
python3 -m unittest discover -s tests -v
```

17 tests cover seeded data, roles/permissions, login/session behavior, password policy, last-admin safety, product creation/edit/archive, SKU and ISBN uniqueness, product photos, atomic stock rollback, idempotent checkout, cash change, server-authoritative pricing, barcode lookup, reporting, reconciliation, JSON errors, static delivery, and receipt HTML.

The UI was additionally exercised in headless Chrome at desktop and 390 px widths: login, Admin and Staff views, team creation, account settings, photo upload, checkout, payment, receipts, and mobile cart.

## Extending it

- provider adapters for email, SMS, card, and bank QR
- refunds / exchanges (add a `refunds` table; never delete a sale)
- tax fields and tax-inclusive/exclusive pricing
- category management UI
- shift-level timekeeping and audit log
- barcode label printing
- CSV/accounting export
- HTTPS/reverse proxy and role-based API tokens for integrations

The application is a robust starter/MVP, not a certified payment or accounting system. Check local tax, privacy, and payment regulations before production use.

---

See [docs/database-schema.md](docs/database-schema.md), [docs/ui-flow.md](docs/ui-flow.md), and [docs/api.md](docs/api.md) for deeper design notes.
