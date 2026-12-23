"""Server-rendered 80 mm receipt, printable from any browser."""
from __future__ import annotations

import html
from datetime import datetime
from typing import Any

PAYMENT_LABELS = {"cash": "Cash", "qr": "QR / transfer", "card": "Card"}


def _money(cents: int, symbol: str) -> str:
    return f"{symbol}{cents / 100:,.2f}"


def _e(value: Any) -> str:
    return html.escape(str(value if value is not None else ""))


def render_receipt(
    sale: dict[str, Any],
    shop: dict[str, str],
    *,
    auto_print: bool = False,
) -> str:
    symbol = shop.get("currency_symbol", "$")
    try:
        created = datetime.fromisoformat(sale["created_at"])
        timestamp = created.strftime("%d %b %Y, %I:%M %p").replace(" 0", " ")
    except (TypeError, ValueError):
        timestamp = str(sale.get("created_at", ""))

    item_rows = []
    for item in sale["items"]:
        sku = f'<span class="sku">{_e(item["sku"])}</span>' if item.get("sku") else ""
        item_rows.append(
            f"""
            <tr>
              <td>
                <span class="item-name">{_e(item['product_name'])}</span>{sku}
              </td>
              <td class="qty">{int(item['quantity'])} × {_money(int(item['unit_price_cents']), symbol)}</td>
              <td class="amount">{_money(int(item['line_total_cents']), symbol)}</td>
            </tr>
            """
        )

    discount_row = ""
    if int(sale.get("discount_cents") or 0) > 0:
        label = sale.get("discount_label") or "Discount"
        discount_row = f"""
          <div class="row"><span>{_e(label)}</span>
          <span>−{_money(int(sale['discount_cents']), symbol)}</span></div>
        """

    payment_row = ""
    if sale["payment_method"] == "cash":
        payment_row = f"""
          <div class="row"><span>Cash received</span><span>{_money(int(sale['cash_tendered_cents'] or 0), symbol)}</span></div>
          <div class="row change"><span>Change due</span><span>{_money(int(sale['change_cents'] or 0), symbol)}</span></div>
        """

    auto_print_script = (
        "<script>window.addEventListener('load', () => setTimeout(() => window.print(), 200));</script>"
        if auto_print
        else ""
    )

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="light">
  <title>Receipt {_e(sale['receipt_no'])} · {_e(shop['name'])}</title>
  <style>
    :root {{ --ink: #171b18; --muted: #5e665f; --line: #d9d6ce; }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      min-height: 100vh;
      background: #e9e5da;
      color: var(--ink);
      font-family: "Courier New", Courier, monospace;
      font-size: 12px;
      line-height: 1.45;
    }}
    .receipt {{
      width: 80mm;
      min-height: 120mm;
      margin: 28px auto;
      padding: 8mm 7mm 9mm;
      background: #fff;
      box-shadow: 0 24px 60px -30px rgba(23, 27, 24, .55);
    }}
    .brand {{ text-align: center; padding-bottom: 14px; border-bottom: 1px dashed var(--line); }}
    .mark {{
      width: 34px; height: 34px; display: inline-grid; place-items: center;
      border: 1.5px solid var(--ink); border-radius: 50%;
      font-family: Georgia, serif; font-size: 16px; margin-bottom: 6px;
    }}
    h1 {{
      margin: 0; font-family: Georgia, "Times New Roman", serif;
      font-size: 23px; font-weight: 600; letter-spacing: -.03em;
    }}
    .tagline {{ margin: 3px 0 0; color: var(--muted); font-size: 9px; text-transform: uppercase; letter-spacing: .15em; }}
    .meta {{ display: flex; justify-content: space-between; padding: 12px 0; border-bottom: 1px dashed var(--line); font-size: 10px; }}
    .meta span {{ color: var(--muted); display: block; font-size: 8px; text-transform: uppercase; letter-spacing: .12em; margin-bottom: 2px; }}
    .meta strong {{ font-weight: 700; }}
    .items {{ width: 100%; border-collapse: collapse; padding: 6px 0; }}
    .items td {{ padding: 6px 0; vertical-align: top; }}
    .items .qty {{ white-space: nowrap; color: var(--muted); padding: 6px 4px; text-align: right; font-size: 10px; }}
    .items .amount {{ white-space: nowrap; text-align: right; padding-left: 8px; }}
    .item-name {{ display: block; font-family: "Segoe UI", Arial, sans-serif; font-size: 11px; font-weight: 600; max-width: 34mm; }}
    .sku {{ color: var(--muted); font-size: 8px; letter-spacing: .05em; }}
    .totals {{ border-top: 1px dashed var(--line); margin-top: 6px; padding-top: 9px; }}
    .row {{ display: flex; justify-content: space-between; gap: 16px; padding: 2px 0; font-size: 10.5px; }}
    .row span:last-child {{ white-space: nowrap; }}
    .grand {{ align-items: baseline; border-top: 1px solid var(--ink); margin-top: 8px; padding-top: 9px; font-size: 15px; font-weight: 700; }}
    .payment {{ margin-top: 12px; padding-top: 9px; border-top: 1px dashed var(--line); }}
    .change {{ font-weight: 700; font-size: 12px; }}
    .footer {{ text-align: center; margin-top: 18px; padding-top: 14px; border-top: 1px dashed var(--line); }}
    .footer p {{ margin: 0 0 5px; font-family: Georgia, "Times New Roman", serif; font-size: 12px; }}
    .footer small {{ display: block; color: var(--muted); font-size: 8px; }}
    .no-print {{ display: flex; justify-content: center; gap: 10px; margin: 0 0 30px; }}
    .no-print button {{ border: 0; background: #1f4d3c; color: #fff; padding: 12px 20px; font: 600 13px "Segoe UI", Arial, sans-serif; border-radius: 8px; cursor: pointer; }}
    @media print {{
      @page {{ size: 80mm 200mm; margin: 3mm; }}
      body {{ background: #fff; }}
      .receipt {{ width: auto; min-height: 0; margin: 0; padding: 1mm 0; box-shadow: none; }}
      .no-print {{ display: none; }}
      .item-name {{ font-size: 10.5px; }}
    }}
  </style>
</head>
<body>
  <main class="receipt">
    <header class="brand">
      <div class="mark"><span>P·P</span></div>
      <h1>{_e(shop['name'])}</h1>
      <p class="tagline">{_e(shop['tagline'])}</p>
    </header>

    <section class="meta">
      <div><span>Receipt</span><strong>{_e(sale['receipt_no'])}</strong></div>
      <div style="text-align:right"><span>{_e(timestamp)}</span><strong>Cashier · {_e(sale['cashier'])}</strong></div>
    </section>

    <table class="items" aria-label="Items purchased">
      <tbody>{''.join(item_rows)}</tbody>
    </table>

    <section class="totals">
      <div class="row"><span>Subtotal</span><span>{_money(int(sale['subtotal_cents']), symbol)}</span></div>
      {discount_row}
      <div class="row grand"><span>Total</span><span>{_money(int(sale['total_cents']), symbol)}</span></div>
    </section>

    <section class="payment">
      <div class="row"><span>Paid by</span><span>{_e(PAYMENT_LABELS.get(sale['payment_method'], sale['payment_method']))}</span></div>
      {payment_row}
    </section>

    <footer class="footer">
      <p>{_e(shop['receipt_footer'])}</p>
      <small>Items: {sum(int(item['quantity']) for item in sale['items'])} · Thanks for stopping by.</small>
      <small>{_e(sale['receipt_no'])}</small>
    </footer>
  </main>

  <div class="no-print">
    <button type="button" onclick="window.print()">Print 80 mm receipt</button>
  </div>
  {auto_print_script}
</body>
</html>
"""
