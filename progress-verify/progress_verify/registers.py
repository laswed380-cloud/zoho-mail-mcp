"""Reads purchase orders, delivery notes and supplier invoices from spreadsheets as they are kept:
accounting-program exports with the company's name above the headings, one line per voucher with its
items below it, or one line per item; quantities with their unit written in, lakh commas, totals."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from . import sheets
from .importer import SheetRead, _preview, number, plain
from .loaders import InputError, to_date
from .model import ZERO, money

KINDS = {"orders": "Purchase orders", "deliveries": "Delivery notes (GRN)", "invoices": "Supplier invoices"}
ROLES = {
    "orders": ("po", "voucher", "date", "supplier", "particulars", "item", "unit", "qty", "rate", "amount", "due", "voucher_type"),
    "deliveries": ("ref", "voucher", "date", "supplier", "particulars", "po", "item", "unit", "qty", "accepted", "rejected", "voucher_type"),
    "invoices": ("invoice", "voucher", "date", "supplier", "particulars", "gstin", "po", "item", "unit", "qty", "rate", "amount",
                 "cgst", "sgst", "igst", "cess", "total", "paid", "voucher_type"),
}
NAMES = {
    "po": "Order no", "ref": "Delivery note no", "invoice": "Invoice no", "voucher": "Voucher no", "date": "Date",
    "supplier": "Supplier", "particulars": "Particulars (supplier, then items)", "gstin": "Supplier GSTIN", "item": "Item",
    "unit": "Unit", "qty": "Quantity", "accepted": "Accepted quantity", "rejected": "Rejected or short", "rate": "Rate",
    "amount": "Amount before tax", "cgst": "CGST", "sgst": "SGST or UTGST", "igst": "IGST", "cess": "Cess",
    "total": "Invoice total", "paid": "Paid", "due": "Due date", "voucher_type": "Voucher type",
}
NUMBER_OF = {"orders": "po", "deliveries": "ref", "invoices": "invoice"}
TAXES = ("cgst", "sgst", "igst", "cess")
TOTAL_ROW = re.compile(r"(grand |sub )?totals?\b.*|closing balance.*|opening balance.*|carried (over|forward).*|brought forward.*", re.I)
LEDGER_ROW = re.compile(r"(input |add )?(c ?gst|s ?gst|ut ?gst|i ?gst|gst|cess|tds|tcs|round(ed|ing)? ?off|freight|discount|packing|"
                        r"loading|transport)\b.*|purchase.*(account|a/c|ledger|@).*", re.I)


def _norm(heading) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", str(heading or "").casefold()))


def classify(heading, kind: str) -> tuple[str, int]:
    """(role, preference: 0 is best) of a column heading; ('', 0) when it is none we use."""
    text = _norm(heading)
    if not text:
        return "", 0

    def like(pattern: str) -> bool:
        return re.search(pattern, text) is not None

    if like(r"\bgstin\b|\bgst (no|number|reg)|\buin\b"):
        return "gstin", 0
    if text == "particulars":
        return "particulars", 0
    if like(r"^(voucher|vch) type$|^document type$"):
        return "voucher_type", 0
    if like(r"^(voucher|vch) ?(no|number)$"):
        return "voucher", 0
    if like(r"^(name of )?(the )?(supplier|vendor|party)( s)?( a c)?( name)?$|trade ?name|legal name"):
        return "supplier", 0
    if like(r"\b(cgst|central tax)\b|\b(sgst|utgst)\b|\bstate( ut)? tax\b|\b(igst|integrated tax)\b|^(input )?cess\b"):
        if like(r"\brate\b|%|percent"):
            return "", 0
        if like(r"\b(igst|integrated)\b"):
            return "igst", 0
        if like(r"\b(cgst|central)\b"):
            return "cgst", 0
        return ("cess", 0) if like(r"cess") else ("sgst", 0)
    if like(r"^(supplier|vendor|party) ?(s )?(invoice|bill|inv) ?(no|number)\b"):
        return "invoice", 0
    if like(r"^(invoice|inv|bill|document) ?(no|number)\b|^(invoice|bill)$") and kind == "invoices":
        return "invoice", 1
    if like(r"^(grn|mrn|receipt note|delivery note|delivery challan|challan|dc|gate entry) ?(no|number)?$") and kind == "deliveries":
        return "ref", 0
    if like(r"^(purchase )?(order|po|p o) ?(no|number|ref|reference)?$|^order reference"):
        return "po", 0
    if kind == "orders" and like(r"due date|delivery date|deliver by|required (by|date)|expected( delivery)? date|^due( on)?$"):
        return "due", 0
    if like(r"^(supplier |vendor |party )?(invoice|bill|inv) date$") and kind == "invoices":
        return "date", 0
    if like(r"^(po|purchase order|order) date$") and kind == "orders":
        return "date", 0
    if like(r"^purchase date$") and kind == "orders":
        return "date", 1
    if like(r"^(grn|mrn|receipt|delivery|challan) date$|^received (on|date)$") and kind == "deliveries":
        return "date", 0
    if like(r"^(voucher |vch |document )?date$"):
        return "date", 1
    if like(r"^(unit|units|uom|u o m|per|unit of measure(ment)?)$"):
        return "unit", 0
    if like(r"\b(rejected|short|shortage|damaged)\b"):
        return "rejected", 0
    if like(r"\baccepted\b") and like(r"qty|quantity|^accepted$"):
        return "accepted", 0
    if like(r"\b(qty|quantity|qnty)\b") and not like(r"pending|balance|free|alternate|alt "):
        wanted = {"orders": r"order", "deliveries": r"receiv", "invoices": r"bill|invoic"}[kind]
        return "qty", 0 if like(wanted) else 1
    if like(r"\b(rate|price)\b") and not like(r"\btax\b(?!.*incl)|gst rate|rate of"):
        return "rate", 5 if like(r"incl|with tax|\bmrp\b") else (0 if like(r"^(basic |unit |item )?(rate|price)( per( unit)?)?$") else 2)
    if like(r"^rate$"):
        return "rate", 0
    if like(r"^taxable (value|amount)( rs| inr)?$"):
        return "amount", 0
    if like(r"^(basic |item )?(amount|value)( rs| inr)?$"):
        return "amount", 1
    if like(r"^gross total$|^(invoice|bill) (value|amount|total)( rs| inr)?$|^total (invoice |bill )?(value|amount)( rs| inr)?$|"
            r"^grand total$|^net (amount|payable|total)$|^total( rs| inr)?$"):
        return "total", 0 if like(r"gross|invoice|bill") else 1
    if like(r"\bpurchases?\b") and not like(r"order|date|type|no\b|number|voucher|register"):
        return "ledger", 0
    if like(r"^(paid|already paid|payment status)$") and kind == "invoices":
        return "paid", 0
    if kind != "orders" or not like(r"date"):
        if like(r"^(stock )?items?( name| description)?$|^name of (the )?(stock )?(item|goods|material|product)s?$|"
                r"^description( of)?( the)?( goods| items?| materials?| services| goods and services)?$|"
                r"^(material|product)( name| description)?$|^goods( description)?$"):
            return "item", 0
    return "", 0


def map_columns(headings: list, kind: str) -> tuple[dict[str, int], list[int]]:
    """(role -> column, columns of purchase ledgers, which together are the amount before tax)."""
    best: dict[str, tuple] = {}
    ledgers = []
    for col, heading in enumerate(headings):
        role, rank = classify(heading, kind)
        if role == "ledger":
            ledgers.append(col)
        elif role and role in ROLES[kind] and (role not in best or rank < best[role][0]):
            best[role] = (rank, col)
    columns = {role: col for role, (_, col) in best.items()}
    # A voucher number stands in where the document's own number has no column.
    if NUMBER_OF[kind] not in columns and "voucher" in columns:
        columns[NUMBER_OF[kind]] = columns.pop("voucher")
    return columns, ledgers


def usable(columns: dict, kind: str, ledgers: list = ()) -> bool:
    named = bool({"item", "particulars"} & set(columns))
    if kind == "orders":
        return named and "po" in columns and "qty" in columns and bool({"rate", "amount"} & set(columns))
    if kind == "deliveries":
        return named and "ref" in columns and bool({"qty", "accepted"} & set(columns))
    figures = bool({"amount", "total", "qty"} & set(columns)) or bool(ledgers)
    return "invoice" in columns and bool({"supplier", "particulars", "item"} & set(columns)) and figures


def find_heading(sheet: sheets.Sheet, kind: str) -> tuple[int, int, dict, list] | None:
    """(heading row, first data row, columns, ledger columns). A heading may take one row or two."""
    best = None
    rows = [[plain(v) for v in row] for row in sheet.rows[:42]]
    for r, row in enumerate(rows[:40]):
        options = [(row, r + 1)]
        below = rows[r + 1] if r + 1 < len(rows) else []
        if any(below) and not any(number(t) is not None for t in below):
            width = max(len(row), len(below))
            row_, below_ = row + [""] * (width - len(row)), below + [""] * (width - len(below))
            options.append(([b or a for a, b in zip(row_, below_)], r + 2))
        for headings, start in options:
            columns, ledgers = map_columns(headings, kind)
            score = len(columns) + bool(ledgers)
            if usable(columns, kind, ledgers) and (best is None or score > best[0]):
                best = (score, (r, start, columns, ledgers))
        if best and r > best[1][0] + 2:
            break
    return best[1] if best else None


@dataclass
class Item:
    row: int
    name: str
    unit: str = ""
    qty: Decimal | None = None
    rate: Decimal | None = None
    amount: Decimal | None = None
    rejected: Decimal = ZERO


@dataclass
class Voucher:
    number: str = ""
    date: date | None = None
    supplier: str = ""
    gstin: str = ""
    po: str = ""
    due: date | None = None
    row: int = 0
    sheet: str = ""
    paid: bool = False
    credit: bool = False  # a return or debit note: takes money off
    items: list = field(default_factory=list)
    tax: dict = field(default_factory=dict)  # cgst, sgst, igst, cess
    taxable: Decimal | None = None
    total: Decimal | None = None


@dataclass
class Register:
    kind: str
    vouchers: list = field(default_factory=list)
    sheets: list = field(default_factory=list)
    skipped: list = field(default_factory=list)  # (sheet, row, why, text)
    warnings: list = field(default_factory=list)

    @property
    def items(self) -> list[tuple]:
        return [(voucher, item) for voucher in self.vouchers for item in voucher.items]


def quantity(value) -> tuple[Decimal | None, str]:
    """A number as it is written, with any unit beside it: "8.640 MTS.", "50.00/Nos", "(1,200.50)", "500 Cr"."""
    if not isinstance(value, str):
        return number(value), ""
    text = value.strip()
    negative = text.startswith("(") and text.endswith(")")
    if negative:
        text = text[1:-1]
    text = re.sub(r"(?i)\s*\b(dr|cr)\b\.?\s*$", "", text)
    match = re.fullmatch(r"(?i)\s*((?:rs\.?|inr|₹|\$|€|£)?\s*-?[\d,]*\.?\d+(?:\s*/-)?)\s*/?\s*([a-z][a-z .]{0,11})?\s*", text)
    if not match:
        return None, ""
    found = number(match[1])
    unit = (match[2] or "").strip(" .")
    return (-found if negative and found is not None else found), unit


def _day(value) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    for pattern in ("%d/%m/%y", "%d-%m-%y", "%d.%m.%y"):
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            pass
    try:
        return to_date(text, "")
    except InputError:
        return None


def _number_and_date(value) -> tuple[str, date | None]:
    """"INV-12 dt. 3-Apr-26", as some programs write a supplier's invoice number and date together."""
    text = plain(value)
    if match := re.fullmatch(r"(?i)(.*?)\s*\b(?:dt\.?|dated)\s*(.+)", text):
        if day := _day(match[2]):
            return match[1].strip(" ,&-"), day
    return text, None


def _add(one: Decimal | None, two: Decimal | None) -> Decimal | None:
    return two if one is None else one if two is None else one + two


def read_sheet(sheet: sheets.Sheet, kind: str, heading: tuple, out: Register) -> int:
    """Add a sheet's vouchers to the register; returns the number of rows taken."""
    head, start, columns, ledgers = heading
    # An export with one "Particulars" column names the supplier on a voucher's line and its items below.
    stacked = "particulars" in columns and "item" not in columns
    stated: dict[str, Decimal] = {}
    lines: dict[int, list] = {}  # voucher -> its rows' (amount, total), to settle what the totals mean
    voucher: Voucher | None = None
    taken = 0

    def cell(row: list, role: str):
        col = columns.get(role)
        value = row[col] if col is not None and col < len(row) else None
        return value.strip() if isinstance(value, str) else value

    for r in range(start, len(sheet.rows)):
        row = sheet.rows[r]
        if not any(v not in (None, "") for v in row):
            continue
        label = next((plain(row[c]) for c in (columns.get("particulars"), columns.get("item"), columns.get("supplier"), 0)
                      if c is not None and c < len(row) and plain(row[c])), "")
        figures = {role: quantity(cell(row, role))[0] for role in ("qty", "accepted", "rejected", "rate", "amount", "total", *TAXES)}
        if ledgers:
            found = [quantity(row[c])[0] for c in ledgers if c < len(row)]
            if any(f is not None for f in found) and figures["amount"] is None:
                figures["amount"] = sum((f for f in found if f is not None), ZERO)
        name_number, name_date = _number_and_date(cell(row, NUMBER_OF[kind]))
        day = _day(cell(row, "date")) or name_date
        number_text = name_number or plain(cell(row, "voucher"))
        if TOTAL_ROW.fullmatch(label) and not number_text and not day:
            for role in ("amount", "total"):
                if figures[role] is not None and not label.casefold().startswith(("opening", "closing", "sub")):
                    stated[role] = figures[role]
            continue
        kind_text = plain(cell(row, "voucher_type")).casefold()
        if kind_text and not re.search(r"purchase|debit note|credit note|receipt note|order|grn|invoice|bill|regular|r\b", kind_text):
            out.skipped.append((sheet.name, r + 1, f"a {kind_text} voucher, not a purchase", label))
            voucher = None
            continue
        supplier = plain(cell(row, "supplier")) or (label if stacked else "")
        starts = bool(number_text or day)
        if starts and voucher and not stacked:
            # One line per item: the same document goes on while its number, date and supplier do.
            same = ((not number_text or number_text == voucher.number) and (not day or day == voucher.date)
                    and (not supplier or supplier == voucher.supplier))
            starts = not same
        if starts:
            voucher = Voucher(
                number=number_text, date=day, supplier=supplier, gstin=re.sub(r"[\s-]", "", plain(cell(row, "gstin"))).upper(),
                po=plain(cell(row, "po")), due=_day(cell(row, "due")), row=r + 1, sheet=sheet.name,
                paid=plain(cell(row, "paid")).casefold() in ("yes", "y", "paid", "true", "1"),
                credit=bool(re.search(r"debit note|credit note|return", kind_text)),
            )
            out.vouchers.append(voucher)
        elif voucher is None:
            if number_text or label:
                out.skipped.append((sheet.name, r + 1, "a line before any voucher", label))
            continue
        if not stacked and voucher:
            voucher.gstin = voucher.gstin or re.sub(r"[\s-]", "", plain(cell(row, "gstin"))).upper()
            voucher.po = voucher.po or plain(cell(row, "po"))
        taken += 1
        for tax in TAXES:
            if figures[tax] is not None:
                voucher.tax[tax] = _add(voucher.tax.get(tax), figures[tax])
        name = plain(cell(row, "item")) if not stacked else ("" if starts else label)
        qty, rate = figures["qty"], figures["rate"]
        if qty is None and figures["accepted"] is not None:
            qty = figures["accepted"]
        if stacked and starts:  # the voucher's own line: totals, not an item
            voucher.taxable, voucher.total = figures["amount"], figures["total"]
            continue
        if stacked and name and qty is None and LEDGER_ROW.fullmatch(name):
            continue
        is_item = bool(name) and (qty is not None or (not stacked and figures["amount"] is None and figures["total"] is None))
        if stacked:
            is_item = bool(name) and qty is not None
        if not stacked:
            lines.setdefault(len(out.vouchers) - 1, []).append((figures["amount"], figures["total"]))
        if not is_item:
            continue
        qty_cell = columns.get("qty", columns.get("accepted"))
        unit = plain(cell(row, "unit")) or quantity(cell(row, "qty"))[1] or sheet.units.get((r, qty_cell), "") or quantity(cell(row, "rate"))[1] \
            or sheet.units.get((r, columns.get("rate")), "")
        rejected = figures["rejected"] or ZERO
        if figures["rejected"] is None and figures["accepted"] is not None and figures["qty"] is not None:
            rejected = max(ZERO, figures["qty"] - figures["accepted"])
        voucher.items.append(Item(row=r + 1, name=name, unit=unit, qty=qty, rate=rate, amount=figures["amount"], rejected=rejected))
    _settle(out, lines)
    for role, value in stated.items():
        summed = sum((abs((v.total if role == "total" else v.taxable) or ZERO) for v in out.vouchers if v.sheet == sheet.name), ZERO)
        if summed and abs(summed - abs(value)) > 2:
            out.warnings.append(f"Sheet '{sheet.name}': its total line says {abs(value):,.2f} {NAMES[role].lower()}, but the rows read "
                                f"add up to {summed:,.2f}. Check the rows below.")
    return taken


def _settle(out: Register, lines: dict) -> None:
    """With one line per item: add the lines up, and tell a total repeated on each line from one per line."""
    for index, rows in lines.items():
        voucher = out.vouchers[index]
        amounts = [a for a, _ in rows if a is not None]
        totals = [t for _, t in rows if t is not None]
        if amounts:
            voucher.taxable = sum(amounts, ZERO)
        if totals:
            tax = sum(voucher.tax.values(), ZERO)
            repeated = len(totals) > 1 and len(set(totals)) == 1 and abs(totals[0] - sum(amounts, ZERO) - tax) <= 2
            voucher.total = totals[0] if repeated or (len(totals) > 1 and len(set(totals)) == 1 and not amounts) else sum(totals, ZERO)


def outline(path: str | Path) -> list[SheetRead]:
    return [SheetRead(s.name, False, "no table recognised", preview=_preview(s)) for s in sheets.read(path)]


def read(path: str | Path, kind: str, choose: dict | None = None) -> Register:
    """`choose` overrides what was found: {sheet: None to leave it out, or (heading row, {role: column})}."""
    out = Register(kind)
    choose = choose or {}
    for sheet in sheets.read(path):
        entry = SheetRead(sheet.name, False, "", preview=_preview(sheet))
        out.sheets.append(entry)
        if sheet.name in choose:
            if choose[sheet.name] is None:
                entry.note = "left out as you chose"
                continue
            head, columns = choose[sheet.name]
            heading = (head - 1, head, dict(columns), [])
            if not usable(heading[2], kind):
                entry.note = "the chosen columns are not enough"
                continue
        elif sheet.hidden:
            entry.note = "a hidden sheet"
            continue
        else:
            heading = find_heading(sheet, kind)
        if heading is None:
            entry.note = "no heading row with the columns needed"
            continue
        entry.heading_row, entry.columns = heading[0] + 1, heading[2]
        before = len(out.vouchers)
        taken = read_sheet(sheet, kind, heading, out)
        entry.used = taken > 0
        entry.note = f"{len(out.vouchers) - before} voucher(s), {taken} row(s)"
    if not out.vouchers:
        reasons = "; ".join(f"{s.name}: {s.note}" for s in out.sheets)
        wanted = {"orders": "an order number, the item, its quantity and rate",
                  "deliveries": "a delivery note number, the item and the quantity received",
                  "invoices": "an invoice number, the supplier or item, and an amount or quantity"}[kind]
        raise InputError(f"Nothing was read: it needs columns for {wanted}. {reasons}")
    for voucher in out.vouchers:
        for item in voucher.items:
            if item.amount is None and item.qty is not None and item.rate is not None:
                item.amount = money(item.qty * item.rate)
            if item.rate is None and item.qty and item.amount is not None:
                item.rate = money(item.amount / item.qty)
        if voucher.credit:
            for item in voucher.items:
                item.qty = -abs(item.qty) if item.qty is not None else None
                item.amount = -abs(item.amount) if item.amount is not None else None
    _notes(out)
    return out


def _notes(out: Register) -> None:
    """What the reader should know before using it."""
    bare = [v for v in out.vouchers if not v.items]
    if out.kind == "invoices":
        if bare:
            out.warnings.append(f"{len(bare)} invoice(s) show no items, so their quantities and rates cannot be matched to deliveries "
                                "and orders. To match them, export the register with stock item details.")
        if undated := sum(1 for v in out.vouchers if not v.date):
            out.warnings.append(f"{undated} invoice(s) have no date that could be read.")
        return
    if not any(v.items for v in out.vouchers):
        raise InputError("The file shows no items: export it with stock item details")
    if bare:
        out.warnings.append(f"{len(bare)} voucher(s) show no items and are left out.")
    if out.kind == "orders" and (unpriced := sum(1 for _, i in out.items if i.rate is None or i.qty is None)):
        out.warnings.append(f"{unpriced} order line(s) lack a quantity or rate and are left out.")
    if out.kind == "deliveries" and (undated := sum(1 for v in out.vouchers if v.items and not v.date)):
        out.warnings.append(f"{undated} delivery note(s) have no date that could be read and are left out.")
