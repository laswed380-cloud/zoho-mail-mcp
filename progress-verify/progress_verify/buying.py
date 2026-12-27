"""The purchase check from a person's own registers: keep what was read, match items worded
differently to order lines, add the invoice checks and write the list of things to resolve."""

from __future__ import annotations

import csv
import io
import json
import re
from collections import Counter
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

from . import importer, loaders, registers
from .billing import _not_in_a_workbook, _set_aside
from .engine import unit_key
from .invoicechecks import Invoice, _number, check_invoices, gstin_problem
from .loaders import Folder, InputError
from .model import ZERO, Issue, Procurement
from .procurement import ProcurementResult, _supplier, _words

LINKS = "links.json"
SETTINGS = "buying.json"
HEADINGS = {
    "orders": ["po", "date", "supplier", "material", "unit", "qty", "rate", "due"],
    "deliveries": ["ref", "date", "po", "material", "unit", "qty", "rejected", "supplier"],
    "invoices": ["invoice", "date", "supplier", "po", "material", "unit", "qty", "rate", "amount", "paid"],
    "invoice_register": ["invoice", "date", "supplier", "gstin", "po", "taxable", "cgst", "sgst", "igst", "cess", "total", "items", "row"],
}


def _po(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(text).casefold())


def key(po: str, supplier: str, item: str) -> str:
    return json.dumps([_po(po), _supplier(supplier), _words(item)])


# Keeping what was read ------------------------------------------------------


def _rows(kind: str, read: registers.Register) -> list:
    if kind == "orders":
        return [[v.number, v.date, v.supplier, i.name, i.unit, i.qty, i.rate, v.due]
                for v, i in read.items if v.number and i.qty is not None and i.rate is not None]
    if kind == "deliveries":
        return [[v.number, v.date, v.po, i.name, i.unit, abs(i.qty), i.rejected, v.supplier]
                for v, i in read.items if v.number and v.date and i.qty is not None]
    return [[v.number, v.date, v.supplier, v.po, i.name, i.unit, i.qty, i.rate, i.amount, "yes" if v.paid else ""]
            for v, i in read.items if v.number and i.qty is not None and (i.rate is not None or i.amount is not None)]


def _register_rows(read: registers.Register) -> list:
    out = []
    for v in read.vouchers:
        taxable = v.taxable
        if taxable is None and any(i.amount is not None for i in v.items):
            taxable = sum((i.amount or ZERO for i in v.items), ZERO)
        out.append([v.number, v.date, v.supplier, v.gstin, v.po, taxable,
                    *(v.tax.get(t) for t in registers.TAXES), v.total, len(v.items), v.row])
    return out


def use(folder: Path, kind: str, read: registers.Register) -> str:
    folder = Path(folder)
    _not_in_a_workbook(folder, kind)
    rows = _rows(kind, read)
    if not rows and kind != "invoices":
        raise InputError("No line has everything needed: " + (
            "an order number, item, quantity and rate" if kind == "orders" else "a delivery note number, date, item and quantity"))
    for name in (f"{kind}.csv", f"{kind}.xlsx"):
        _set_aside(folder, name)
    if rows:
        importer._write(folder / f"{kind}.csv", HEADINGS[kind], rows)
    if kind == "orders":
        return f"Orders loaded: {len(rows)} line(s) on {len({row[0] for row in rows})} order(s)."
    if kind == "deliveries":
        return f"Delivery notes loaded: {len(rows)} line(s) on {len({row[0] for row in rows})} note(s)."
    _set_aside(folder, "invoice_register.csv")
    importer._write(folder / "invoice_register.csv", HEADINGS["invoice_register"], _register_rows(read))
    return f"Invoices loaded: {len(read.vouchers)} invoice(s), {len(rows)} item line(s)."


def load_register(folder: Path) -> list[Invoice]:
    path = Path(folder) / "invoice_register.csv"
    if not path.exists():
        return []
    out = []
    with path.open(newline="", encoding="utf-8-sig") as file:
        for rec in csv.DictReader(file):
            amount = lambda name: loaders.to_decimal(rec.get(name) or None, f"invoice_register.csv {name}")
            out.append(Invoice(
                number=(rec.get("invoice") or "").lstrip("'"), supplier=(rec.get("supplier") or "").lstrip("'"),
                date=loaders.to_date(rec["date"], "invoice_register.csv date") if rec.get("date") else None,
                gstin=rec.get("gstin") or "", po=rec.get("po") or "", taxable=amount("taxable"), total=amount("total"),
                tax={t: v for t in registers.TAXES if (v := amount(t)) is not None},
                row=int(rec["row"]) if (rec.get("row") or "").isdigit() else 0))
    return out


def current_orders(folder: Path) -> list:
    source = Folder(folder).find("orders")
    return loaders.load_orders(source) if source else []


# Matching items worded differently -------------------------------------------


def saved_links(folder: Path) -> dict[str, list | None]:
    path = Path(folder) / LINKS
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def save_links(folder: Path, choices: dict[str, str]) -> None:
    """`choices`: line key -> JSON [order number, item as ordered], or "" for none."""
    links = saved_links(folder)
    for line, chosen in choices.items():
        try:
            links[line] = json.loads(chosen) if chosen else None
        except ValueError:
            raise InputError("Choose the order line from the list") from None
    (Path(folder) / LINKS).write_text(json.dumps(links, indent=1), encoding="utf-8")


def _parts(text: str) -> list[str]:
    """Words and figures apart, so that "Fe500D 12mm" and "Fe 500 D, 12 mm" are alike."""
    return sorted(re.findall(r"[a-z]+|\d+(?:\.\d+)?", text.casefold()))


def likeness(one: str, other: str) -> float:
    """How alike two item names are, 0 to 1. Different sizes or grades are different things."""
    a, b = _parts(one), _parts(other)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    figures = [{p for p in parts if p[0].isdigit()} for parts in (a, b)]
    shared = 2 * len(set(a) & set(b)) / (len(set(a)) + len(set(b)))
    value = max(shared, importer._like(importer._words(one), importer._words(other)))
    if not (figures[0] <= figures[1] or figures[1] <= figures[0]):
        return min(value, 0.4)
    return min(value, 0.99)


class OrderBook:
    """The order lines, indexed so that a register of thousands of lines is matched quickly."""

    MOST = 200  # lines compared by likeness for one item

    def __init__(self, orders: list):
        self.lines = list(orders)
        self.by_po: dict[str, list] = {}
        self.by_supplier: dict[str, list] = {}
        self.by_name: dict[tuple, list] = {}
        self.by_word: dict[str, list] = {}
        self.sets: dict[tuple, set] = {}
        for n, line in enumerate(self.lines):
            parts = _parts(line.material)
            self.by_po.setdefault(_po(line.po), []).append(n)
            self.by_supplier.setdefault(_supplier(line.supplier), []).append(n)
            self.by_name.setdefault(tuple(parts), []).append(n)
            for word in set(parts):
                self.by_word.setdefault(word, []).append(n)

    def pool(self, po: str, supplier: str) -> tuple[set, str]:
        """(the order lines an item could belong to, why there are none)."""
        key = (_po(po), "" if po else _supplier(supplier))
        if key not in self.sets:
            if po:
                found = self.by_po.get(key[0], [])
            elif key[1]:
                found = self.by_supplier.get(key[1], []) + self.by_supplier.get("", [])
            else:
                found = range(len(self.lines))
            self.sets[key] = set(found)
        why = "" if self.sets[key] else f"order {po} is not in the orders" if po else "no order from this supplier"
        return self.sets[key], why

    def ranked(self, pool: set, item: str, unit: str = "", rate: Decimal | None = None) -> list[tuple[float, int]]:
        """(score, line) of the likeliest lines of the pool, best first."""
        candidates = pool
        if len(pool) > self.MOST:  # only lines that share a word with the item, the most shared first
            shared = Counter(n for word in set(_parts(item)) for n in self.by_word.get(word, ()))
            candidates = [n for n, _ in shared.most_common() if n in pool][: self.MOST]
        scored = []
        for n in candidates:
            line = self.lines[n]
            value = likeness(item, line.material)
            if unit and line.unit and unit_key(unit) != unit_key(line.unit):
                value -= 0.3
            if rate and line.rate and abs(rate - line.rate) <= line.rate * Decimal("0.02"):
                value += 0.15
            scored.append((value, n))
        return sorted(scored, key=lambda pair: (-pair[0], pair[1]))

    def best(self, po: str, supplier: str, item: str, unit: str = "", rate: Decimal | None = None) -> tuple[int | None, str, bool]:
        """(which order line this is, why, whether it needs no checking)."""
        pool, why = self.pool(po, supplier)
        if not pool:
            return None, why, False
        exact = [n for n in self.by_name.get(tuple(_parts(item)), []) if n in pool]
        if exact:
            if len({_po(self.lines[n].po) for n in exact}) > 1:
                return exact[0], f"on {len(exact)} orders: check which", False
            return exact[0], "same name" if po else "same name, found by supplier", True
        ranked = self.ranked(pool, item, unit, rate)
        top, first = ranked[0] if ranked else (0.0, None)
        second = ranked[1][0] if len(ranked) > 1 else 0.0
        if top >= 0.6 and top - second >= 0.15:
            return first, "the name differs: check it", False
        if po and len(pool) == 1 and top >= 0.3:
            return first, "the only item on that order: check it", False
        return None, "could be more than one item, or none: choose", False


def suggestions(folder: Path, read: registers.Register) -> list[dict]:
    """One entry for each different (order, supplier, item) of a delivery or invoice register.
    A doubtful one carries the likeliest order lines to choose from."""
    book = OrderBook(current_orders(folder))
    if not book.lines or read.kind == "orders":
        return []
    saved = saved_links(folder)
    out: dict[str, dict] = {}
    for voucher, item in read.items:
        line = key(voucher.po, voucher.supplier, item.name)
        if line in out:
            out[line]["count"] += 1
            continue
        if line in saved:
            chosen, how, sure = None, "as you chose before", True
        else:
            chosen, how, sure = book.best(voucher.po, voucher.supplier, item.name, item.unit, item.rate)
        choices = []
        if not sure:
            pool, _ = book.pool(voucher.po, voucher.supplier)
            choices = [n for _, n in book.ranked(pool, item.name, item.unit, item.rate)[:12]]
            if chosen is not None and chosen not in choices:
                choices.insert(0, chosen)
        out[line] = {"key": line, "po": voucher.po, "supplier": voucher.supplier, "name": item.name, "chosen": chosen,
                     "how": how, "sure": sure, "count": 1, "choices": [book.lines[n] for n in choices],
                     "guess": book.lines[chosen] if chosen is not None else None}
    return list(out.values())


def apply_links(data: Procurement, folder: Path) -> list[Issue]:
    """Give each delivery and invoice line the order number and item name of the order it belongs to.
    Only for registers loaded through the screen; returns what a person should know about it."""
    saved = saved_links(folder)
    book = OrderBook(data.orders)
    cache: dict[str, list | None] = {}
    without = 0
    for lines in (data.deliveries, data.invoices):
        for n, line in enumerate(lines):
            found = key(line.po, line.supplier, line.material)
            if found not in cache:
                if found in saved:
                    cache[found] = saved[found]
                else:  # never shown to a person: only take what needs no checking
                    chosen, _, sure = book.best(line.po, line.supplier, line.material, line.unit)
                    cache[found] = [book.lines[chosen].po, book.lines[chosen].material] if sure else None
            if cache[found]:
                without += not line.po
                lines[n] = replace(line, po=cache[found][0], material=cache[found][1])
    if not without:
        return []
    return [Issue("info", "order", f"{without} delivery or invoice line(s) quote no order number: each was put against an order "
                                   "by its supplier and item")]


# Settings, the invoice checks and the list to resolve ------------------------


def settings(folder: Path) -> dict[str, str]:
    files = Folder(folder)
    own = files.json(SETTINGS) or {}
    contract = files.json("contract.json") or {}
    return {"gstin": str(own.get("gstin") or ""), "over_delivery_pct": str(contract.get("over_delivery_pct") or ""),
            "rate_tolerance_pct": str(contract.get("rate_tolerance_pct") or "")}


def save_settings(folder: Path, fields: dict[str, str]) -> str:
    folder = Path(folder)
    gstin = re.sub(r"[\s-]", "", fields.get("gstin", "")).upper()
    if gstin and (problem := gstin_problem(gstin)):
        raise InputError(f"Your GSTIN {gstin} {problem}")
    files = Folder(folder)
    contract = files.json("contract.json") or {}
    for name in ("over_delivery_pct", "rate_tolerance_pct"):
        value = fields.get(name, "").strip().rstrip("%").strip()
        contract.pop(name, None)
        if value:
            number = loaders.to_decimal(value, name.replace("_pct", " %").replace("_", " "))
            if number is None or not 0 <= number <= 100:
                raise InputError("Give a percentage from 0 to 100")
            contract[name] = str(number)
    if contract or (folder / "contract.json").exists():
        _not_in_a_workbook(folder, "contract")
        loaders.load_contract(contract, "contract.json")
        (folder / "contract.json").write_text(json.dumps(contract, indent=2), encoding="utf-8")
    (folder / SETTINGS).write_text(json.dumps({"gstin": gstin}), encoding="utf-8")
    return "Saved."


def invoice_issues(folder: Path, data: Procurement, as_of: date) -> list[Issue]:
    register = load_register(folder)
    # A register often has no order number: use the order its lines were matched to.
    matched = {(_number(line.invoice), _supplier(line.supplier)): line.po for line in data.invoices if line.po}
    for invoice in register:
        invoice.po = invoice.po or matched.get((_number(invoice.number), _supplier(invoice.supplier)), "")
    return check_invoices(register, settings(folder)["gstin"], data.orders, as_of)


def exceptions_book(result: ProcurementResult) -> bytes:
    """What to resolve, as an Excel file a purchase team can work through."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    book = Workbook()
    sheet = book.active
    sheet.title = "To resolve"

    def write(tab, rows: list, widths: list) -> None:
        for r, row in enumerate(rows, start=1):
            for c, value in enumerate(row, start=1):
                cell = tab.cell(r, c, value)
                if isinstance(value, str):
                    cell.data_type = "s"  # text from the input files is never a formula
                cell.alignment = Alignment(wrap_text=True, vertical="top")
                if r == 1:
                    cell.font, cell.fill = Font(bold=True), PatternFill("solid", fgColor="DDDDDD")
                elif isinstance(value, Decimal):
                    cell.number_format = "#,##0.00"
                elif isinstance(value, date):
                    cell.number_format = "dd-mm-yyyy"
        for c, width in enumerate(widths):
            tab.column_dimensions[chr(65 + c)].width = width
        tab.freeze_panes = "A2"
        tab.auto_filter.ref = tab.dimensions

    wanted = {"error": "Resolve before paying", "warning": "Check"}
    write(sheet, [["How serious", "Area", "Reference", "What to resolve", "Done by / note"],
                  *([wanted[i.severity], i.category, i.code, i.message, ""] for i in result.issues if i.severity in wanted)],
          [22, 10, 18, 100, 24])
    if result.invoices:
        write(book.create_sheet("Invoice lines"),
              [["Invoice", "Date", "Supplier", "Order", "Item", "Billed", "Payable", "Held", "Why"],
               *([r.line.invoice, r.line.date, r.line.supplier, r.line.po, r.line.material, r.billed,
                  "paid" if r.line.paid else r.payable, "" if r.line.paid else r.held, "; ".join(r.reasons)] for r in result.invoices)],
              [16, 12, 28, 14, 40, 14, 14, 14, 60])
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()
