"""Checks on supplier invoices that need no purchase order: GSTIN numbers, invoices entered twice,
tax that does not fit, and invoices dated before their order."""

from __future__ import annotations

import re
import string
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from .model import ZERO, Issue

DIGITS = string.digits + string.ascii_uppercase
STATES = {f"{n:02d}" for n in range(1, 39)} | {"97", "99"}
GSTIN = re.compile(r"\d\d[A-Z]{5}\d{4}[A-Z][1-9A-Z][0-9A-Z]{2}")
ROUNDING = Decimal(1)


@dataclass
class Invoice:
    number: str
    date: date | None = None
    supplier: str = ""
    gstin: str = ""
    po: str = ""
    taxable: Decimal | None = None
    tax: dict = field(default_factory=dict)  # cgst, sgst, igst, cess
    total: Decimal | None = None
    row: int = 0

    @property
    def amount(self) -> Decimal | None:
        if self.total is not None:
            return self.total
        return None if self.taxable is None else self.taxable + sum(self.tax.values(), ZERO)


def check_digit(first: str) -> str:
    """The fifteenth character of a GSTIN, from the first fourteen (Luhn, to base 36)."""
    total = 0
    for place, character in enumerate(first):
        product = DIGITS.index(character) * (2 if place % 2 else 1)
        total += product // 36 + product % 36
    return DIGITS[-total % 36]


def gstin_problem(text: str) -> str:
    """What is wrong with a GSTIN as written; '' when it is well formed (not that it is registered)."""
    if not text:
        return ""
    if len(text) != 15:
        return f"has {len(text)} characters, not 15"
    if not GSTIN.fullmatch(text):
        return "is not in the form of a GSTIN"
    if text[:2] not in STATES:
        return f"starts with {text[:2]}, which is not a state code"
    if check_digit(text[:14]) != text[14]:
        return "has a wrong check digit: a character is mistyped"
    return ""


def _number(text: str) -> str:
    """"INV/007" and "inv-7" are the same number."""
    return re.sub(r"(?<!\d)0+(?=\d)", "", re.sub(r"[^A-Z0-9]+", "", text.upper()))


def _name(text: str) -> str:
    words = re.sub(r"^\s*m\s*/\s*s\.?\s*", "", text.casefold())
    return " ".join(w for w in re.findall(r"[a-z0-9]+", words) if w not in ("ltd", "limited", "pvt", "private", "llp", "co", "company", "the"))


def _year(day: date | None) -> int | None:
    """The financial year, April to March, in which invoice numbers must not repeat."""
    return None if day is None else day.year if day.month >= 4 else day.year - 1


def _some(items: list, most: int = 6) -> str:
    shown = ", ".join(dict.fromkeys(items[:most]))
    return shown + (f" and {len(items) - most} more" if len(items) > most else "")


def check_invoices(invoices: list[Invoice], own_gstin: str = "", orders: list = (), today: date | None = None) -> list[Issue]:
    today = today or date.today()
    issues: list[Issue] = []

    def issue(severity, message, code=""):
        issues.append(Issue(severity, "invoice", message, code))

    own = own_gstin if own_gstin and not gstin_problem(own_gstin) else ""
    if own_gstin and not own:
        issue("error", f"Your own GSTIN {own_gstin} {gstin_problem(own_gstin)}: correct it in the settings")

    bad: dict[str, list] = {}
    names: dict[str, dict] = {}  # GSTIN -> supplier name (normalised) -> as written
    numbers: dict[str, dict] = {}  # supplier name -> GSTIN -> as written
    for invoice in invoices:
        if not invoice.gstin:
            continue
        if problem := gstin_problem(invoice.gstin):
            bad.setdefault(invoice.gstin, [problem, invoice.supplier, []])[2].append(invoice.number)
            continue
        if invoice.supplier:
            names.setdefault(invoice.gstin, {}).setdefault(_name(invoice.supplier), invoice.supplier)
            numbers.setdefault(_name(invoice.supplier), {}).setdefault(invoice.gstin, invoice.supplier)
    for gstin, (problem, supplier, found) in bad.items():
        issue("error", f"GSTIN {gstin} of {supplier or 'a supplier'} {problem} (invoice {_some(found)}). "
                       "Get it corrected before claiming input tax credit", found[0])
    for gstin, seen in names.items():
        if len(seen) > 1:
            issue("warning", f"GSTIN {gstin} is used under different names: {_some(list(seen.values()))}. Check they are one business", gstin)
    for name, seen in numbers.items():
        if len(seen) > 1:
            states = {g[:2] for g in seen}
            why = "" if len(states) == len(seen) else " in the same state"
            if why:
                issue("warning", f"{next(iter(seen.values()))} has {len(seen)} different GSTINs{why}: {_some(list(seen))}", next(iter(seen)))

    has_gstins = any(i.gstin for i in invoices)
    same_number: dict[tuple, list] = {}
    same_money: dict[tuple, list] = {}
    order_dates: dict[str, date] = {}
    for line in orders:
        if line.date:
            key = re.sub(r"[^a-z0-9]+", "", line.po.casefold())
            order_dates[key] = min(line.date, order_dates.get(key, line.date))

    for invoice in invoices:
        who = _name(invoice.supplier) or invoice.gstin
        label = f"Invoice {invoice.number or '(no number)'}" + (f" from {invoice.supplier}" if invoice.supplier else "")
        if invoice.number and who:
            same_number.setdefault((who, _number(invoice.number), _year(invoice.date)), []).append(invoice)
        if who and invoice.date and invoice.amount:
            same_money.setdefault((who, invoice.date, invoice.amount), []).append(invoice)
        if invoice.date and invoice.date > today:
            issue("error", f"{label} is dated {invoice.date:%d-%m-%Y}, which is in the future", invoice.number)
        ordered = order_dates.get(re.sub(r"[^a-z0-9]+", "", invoice.po.casefold())) if invoice.po else None
        if ordered and invoice.date and invoice.date < ordered:
            issue("warning", f"{label} is dated {invoice.date:%d-%m-%Y}, before order {invoice.po} of {ordered:%d-%m-%Y}: "
                             "the order may have been written after the purchase", invoice.number)
        cgst, sgst, igst = (invoice.tax.get(k) or ZERO for k in ("cgst", "sgst", "igst"))
        if igst and (cgst or sgst):
            issue("warning", f"{label} charges both IGST and CGST/SGST", invoice.number)
        elif abs(cgst - sgst) > ROUNDING:
            issue("warning", f"{label}: CGST {cgst:,.2f} and SGST {sgst:,.2f} should be equal", invoice.number)
        tax = cgst + sgst + igst
        if invoice.taxable and abs(tax) > abs(invoice.taxable) * Decimal("0.4") + ROUNDING:
            issue("warning", f"{label}: GST of {tax:,.2f} is more than 40% of {invoice.taxable:,.2f}, above any GST rate", invoice.number)
        if tax and has_gstins and not invoice.gstin:
            issue("warning", f"{label} charges GST but no GSTIN is recorded: input tax credit needs one", invoice.number)
        if own and invoice.gstin and not gstin_problem(invoice.gstin):
            if invoice.gstin == own:
                issue("error", f"{label} carries your own GSTIN as the supplier's", invoice.number)
            elif invoice.gstin[:2] == own[:2] and igst:
                issue("warning", f"{label}: the supplier is registered in your state but charges IGST. Check the place of supply", invoice.number)
            elif invoice.gstin[:2] != own[:2] and (cgst or sgst):
                issue("warning", f"{label}: the supplier is registered in another state but charges CGST/SGST. Check the place of supply",
                      invoice.number)

    for (who, _, _), found in same_number.items():
        if len(found) > 1:
            amounts = [f"{i.amount:,.2f}" if i.amount is not None else "no amount" for i in found]
            issue("error", f"Invoice {found[0].number} from {found[0].supplier or who} is entered {len(found)} times "
                           f"(rows {_some([str(i.row) for i in found])}; amounts {_some(amounts)}). Pay it once", found[0].number)
    for (who, day, amount), found in same_money.items():
        different = {_number(i.number) for i in found}
        if len(different) > 1:
            issue("warning", f"{found[0].supplier or who}: {len(found)} invoices dated {day:%d-%m-%Y} for the same {amount:,.2f} "
                             f"({_some([i.number for i in found])}). Check it is not billed twice", found[0].number)
    return issues
