"""Procurement verification: what was ordered, what arrived and what is billed.

An invoice line is payable for no more than what was accepted on delivery and is
on the order, at no more than the order rate. Label readings are compared with
the required values, and material received can be set against the work done."""

from __future__ import annotations

import csv
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import photos
from .document import Bold, Doc
from .engine import unit_key
from .qc import suggest
from .invoicechecks import _number
from .model import HUNDRED, ZERO, InvoiceLine, Issue, OrderLine, Procurement, money, qty_text

SUPPLIER_NOISE = {"ltd", "limited", "pvt", "private", "llp", "llc", "co", "company", "inc", "the"}
EPSILON = Decimal("0.001")


def _words(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text.casefold()).split())


def _compact(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.casefold())


def _supplier(text: str) -> str:
    words = _words(re.sub(r"^\s*m\s*/\s*s\.?\s*", "", text, flags=re.IGNORECASE))
    return " ".join(w for w in words.split() if w not in SUPPLIER_NOISE)


def _same_value(observed: str, required: str) -> bool:
    try:
        return Decimal(observed.strip()) == Decimal(required.strip())
    except InvalidOperation:
        return _compact(observed) == _compact(required)


def _fine(value: Decimal) -> str:
    """A worked-out quantity, to three decimals at most."""
    return qty_text(value.quantize(Decimal("0.001")))


def _units_differ(one: str, other: str) -> bool:
    return bool(one and other) and unit_key(one) != unit_key(other)


@dataclass
class InvoiceResult:
    line: InvoiceLine
    billed: Decimal
    rate: Decimal
    payable_qty: Decimal = ZERO
    payable: Decimal = ZERO
    held: Decimal = ZERO
    reasons: list[str] = field(default_factory=list)


@dataclass
class OrderStatus:
    order: OrderLine
    accepted: Decimal = ZERO
    blocked: Decimal = ZERO  # delivered but the label does not match
    rejected: Decimal = ZERO
    billed_qty: Decimal = ZERO
    used_up: Decimal = ZERO  # quantity already paid or payable


@dataclass
class LabelCheck:
    ref: str
    material: str
    attribute: str
    required: str
    observed: str
    result: str


@dataclass
class MaterialUse:
    material: str
    unit: str
    received: Decimal
    used: Decimal
    allowed: Decimal  # wastage allowed on the quantity used
    stock: Decimal | None = None
    stock_date: date | None = None
    missing: Decimal | None = None


@dataclass
class ProcurementResult:
    data: Procurement
    as_of: date
    invoices: list[InvoiceResult]
    orders: list[OrderStatus]
    labels: list[LabelCheck]
    materials: list[MaterialUse]
    issues: list[Issue]

    @property
    def billed(self) -> Decimal:
        return sum((r.billed for r in self.invoices if not r.line.paid), ZERO)

    @property
    def payable(self) -> Decimal:
        return sum((r.payable for r in self.invoices if not r.line.paid), ZERO)

    @property
    def held(self) -> Decimal:
        return self.billed - self.payable


def check_procurement(
    data: Procurement, as_of: date, installed_at: Callable[[date], dict] | None = None,
    measured_until: date | None = None,
) -> ProcurementResult:
    """installed_at(day): BOQ item -> quantity of work measured by that day (engine.installed_at).
    measured_until: the date of the latest measurement."""
    contract = data.contract
    issues: list[Issue] = []

    def issue(severity, category, message, code=""):
        issues.append(Issue(severity, category, message, code))

    for text in data.input_warnings:
        issue("warning", "input", text)

    orders: dict[tuple, OrderStatus] = {}
    for line in data.orders:
        spot = (_compact(line.po), _words(line.material))
        if spot not in orders:
            orders[spot] = OrderStatus(line)
        elif orders[spot].order.rate == line.rate:
            orders[spot] = OrderStatus(replace(orders[spot].order, qty=orders[spot].order.qty + line.qty))
        else:
            issue("error", "order", f"{line.material} is on order {line.po} at two rates: only the first is used", line.po)
    numbers = {po for po, _ in orders}

    specs: dict[str, list] = {}
    for spec in data.specs:
        specs.setdefault(_words(spec.material), []).append(spec)
    readings: dict[tuple, list] = {}
    for reading in data.readings:
        readings.setdefault((_compact(reading.ref), _words(reading.material), _words(reading.attribute)), []).append(reading)

    labels: list[LabelCheck] = []
    received: dict[str, list] = {}  # material -> (date, quantity, unit) physically kept
    seen_notes: set[tuple] = set()
    uses: list[photos.PhotoUse] = []
    for d in sorted(data.deliveries, key=lambda d: (d.date, d.row)):
        if d.date > as_of:
            continue
        material, po = _words(d.material), _compact(d.po)
        note = (_compact(d.ref), po, material)
        if note in seen_notes:
            issue("error", "delivery", f"Delivery note {d.ref} for {d.material} is entered twice: counted once", d.ref)
            continue
        seen_notes.add(note)
        status = orders.get((po, material))
        good = d.qty - d.rejected
        if status is None:
            why = "has no order number" if not po else f"is not on order {d.po}" if po in numbers else f"quotes order {d.po}, which is not in the orders"
            issue("warning", "delivery", f"Delivery note {d.ref} ({d.material}) {why}", d.ref)
        elif _units_differ(d.unit, status.order.unit):
            issue("error", "delivery", f"Delivery note {d.ref}: unit '{d.unit}' differs from the order's '{status.order.unit}', so it is not counted", d.ref)
            continue
        received.setdefault(material, []).append((d.date, good, d.unit or (status.order.unit if status else "")))
        uses += [photos.PhotoUse(ref, d.material, d.ref, d.date, "delivery") for ref in d.photos]
        if contract.delivery_photo_required and not any(photos.resolve(data.root, ref) for ref in d.photos):
            issue("warning", "delivery", f"Delivery note {d.ref} ({d.material}) has no photo", d.ref)

        wrong = False
        for spec in specs.get(material, []):
            found = readings.get((_compact(d.ref), material, _words(spec.attribute)), [])
            sure = [r for r in found if r.confirmed]
            required = " or ".join(spec.required)
            observed = (sure or found)[-1].observed if found else "-"
            matches = any(_same_value(observed, alternative) for alternative in spec.required)
            if sure and matches:
                result = "matches"
            elif sure:
                result, wrong = "DOES NOT MATCH", True
                issue("error", "label", f"Delivery note {d.ref}: {d.material} {spec.attribute} reads '{observed}', required {required}. Its quantity is not payable", d.ref)
            elif found:
                result = "not confirmed"
                message = "no one has confirmed the reading" if matches else f"an unconfirmed reading says '{observed}', required {required}"
                issue("warning", "label", f"Delivery note {d.ref}: {d.material} {spec.attribute}: {message}", d.ref)
            else:
                result = "no reading"
                issue("warning", "label", f"Delivery note {d.ref}: {d.material} {spec.attribute} was not checked", d.ref)
            labels.append(LabelCheck(d.ref, d.material, spec.attribute, required, observed, result))
            for reading in found:
                uses += [photos.PhotoUse(ref, d.material, d.ref, d.date, "label") for ref in reading.photo]

        if d.rejected:
            issue("warning", "delivery", f"Delivery note {d.ref}: {qty_text(d.rejected)} of {qty_text(d.qty)} {d.unit} {d.material} rejected", d.ref)
        if status:
            order = status.order
            status.rejected += d.rejected
            if wrong:
                status.blocked += good
            else:
                status.accepted += good
            if order.date and d.date < order.date:
                issue("warning", "delivery", f"Delivery note {d.ref} is dated before order {order.po} ({order.date})", d.ref)
            if order.due and d.date > order.due:
                issue("warning", "delivery", f"Delivery note {d.ref}: {d.material} arrived {(d.date - order.due).days} day(s) after the due date", d.ref)

    known_notes = {(ref, material) for ref, _, material in seen_notes}
    for (ref, material, _), found in readings.items():
        if (ref, material) not in known_notes:
            issue("warning", "label", f"A label reading quotes delivery note {found[0].ref} ({found[0].material}), which is not in the deliveries", found[0].ref)
    photo_issues, _ = photos.check_photos(data.root, uses, contract)
    issues += photo_issues

    for status in orders.values():
        order = status.order
        arrived = status.accepted + status.blocked
        limit = order.qty * (1 + contract.over_delivery_pct / HUNDRED)
        if arrived > limit:
            issue("warning", "order", f"Order {order.po}: {qty_text(arrived)} {order.unit} {order.material} delivered against {qty_text(order.qty)} ordered", order.po)
        if order.due and order.due < as_of and arrived < order.qty:
            issue("warning", "order", f"Order {order.po}: {qty_text(order.qty - arrived)} {order.unit} {order.material} still to come, due {order.due}", order.po)

    invoices = _invoices(data, as_of, orders, numbers, issue)
    materials = _materials(data, received, installed_at, measured_until, as_of, issue)
    order_of = {"error": 0, "warning": 1, "info": 2}
    issues.sort(key=lambda i: order_of[i.severity])
    return ProcurementResult(data, as_of, invoices, list(orders.values()), labels, materials, issues)


def _invoices(data: Procurement, as_of: date, orders: dict, numbers: set, issue) -> list[InvoiceResult]:
    contract = data.contract
    results: list[InvoiceResult] = []
    entered: set[tuple] = set()
    alike: dict[tuple, str] = {}
    lines = [l for l in data.invoices if l.date is None or l.date <= as_of]
    # Money already paid uses up the delivered quantity first, then invoices in date order.
    for line in sorted(lines, key=lambda l: (not l.paid, l.date or as_of, l.row)):
        rate = line.rate if line.rate is not None else (money(line.amount / line.qty) if line.qty else ZERO)
        billed = line.amount if line.amount is not None else money(line.qty * rate)
        credit = line.qty < 0 or billed < 0
        if credit:  # a credit note takes money off, however its signs were typed
            billed = -abs(billed)
        r = InvoiceResult(line, billed, rate)
        results.append(r)
        wrong_sum = line.rate is not None and line.amount is not None and abs(abs(money(line.qty * line.rate)) - abs(line.amount)) > 1
        if wrong_sum:
            issue("error", "invoice", f"Invoice {line.invoice}: amount {line.amount:,.2f} is not quantity x rate ({money(line.qty * line.rate):,.2f}). Amounts are entered before tax", line.invoice)
            r.reasons.append("amount miscalculated")
        material, po, who = _words(line.material), _compact(line.po), _supplier(line.supplier)
        status = orders.get((po, material))
        if status and not who:
            who = _supplier(status.order.supplier)
        same = (who, _number(line.invoice), po, material, line.qty, billed)
        duplicate = same in entered
        entered.add(same)
        signature = (who, material, line.qty, billed, line.date)
        other = alike.setdefault(signature, line.invoice)
        if _number(other) != _number(line.invoice):
            issue("warning", "invoice", f"Invoice {line.invoice} has the same supplier, material, quantity, amount and date as {other}: check it is not billed twice", line.invoice)
        quantity = -abs(line.qty) if credit else line.qty
        if status:
            status.billed_qty += ZERO if duplicate else quantity

        stop = None
        if duplicate:
            stop = "this invoice line is entered twice"
        elif not po:
            stop = "no purchase order number"
        elif status is None and po in numbers:
            known = [s.order.material for (number, _), s in orders.items() if number == po]
            stop = f"{line.material} is not on order {line.po}.{suggest(line.material, known)}".rstrip(".")
        elif status is None:
            stop = f"order {line.po} is not in the orders"
        elif line.supplier and status.order.supplier and _supplier(line.supplier) != _supplier(status.order.supplier):
            stop = f"order {line.po} is with {status.order.supplier}, not {line.supplier}"
        elif _units_differ(line.unit, status.order.unit):
            stop = f"unit '{line.unit}' differs from the order's '{status.order.unit}'"

        if line.paid:
            if stop:
                issue("warning", "invoice", f"Paid invoice {line.invoice}: {stop}", line.invoice)
                r.reasons.append(stop)
            if status and not duplicate:
                status.used_up += quantity
                if status.used_up > status.accepted + EPSILON:
                    issue("warning", "invoice", f"Order {line.po}: {qty_text(status.used_up)} {status.order.unit} {line.material} paid for, only {qty_text(status.accepted)} accepted on delivery", line.invoice)
            r.reasons.insert(0, "already paid")
            continue

        if stop:
            r.reasons.append(stop)
        elif credit:
            r.payable_qty, r.payable = quantity, billed
            status.used_up += quantity
        else:
            order = status.order
            limit = order.qty * (1 + contract.over_delivery_pct / HUNDRED)
            available = max(ZERO, min(status.accepted, limit) - status.used_up)
            r.payable_qty = min(line.qty, available)
            price = rate
            if rate > order.rate * (1 + contract.rate_tolerance_pct / HUNDRED):
                price = order.rate
                r.reasons.append(f"billed at {rate:,.2f}, ordered at {order.rate:,.2f}")
            if line.qty - r.payable_qty > EPSILON:
                why = f"only {qty_text(available)} {order.unit} accepted and not yet billed"
                if status.accepted > limit:
                    why = f"above the ordered quantity: {qty_text(available)} {order.unit} left to bill"
                if status.rejected:
                    why += f"; {qty_text(status.rejected)} rejected"
                if status.blocked:
                    why += f"; {qty_text(status.blocked)} held by the label check"
                r.reasons.append(why)
            payable = money(r.payable_qty * price)
            if r.payable_qty == line.qty and price == rate and abs(billed - payable) <= 1:
                payable = billed  # the invoice's own rounding
            r.payable = min(payable, billed)
            status.used_up += r.payable_qty
        r.held = billed - r.payable
        if r.held > 0:
            issue("error", "invoice", f"Invoice {line.invoice} ({line.material}): {contract.currency} {r.held:,.2f} held: {'; '.join(r.reasons)}", line.invoice)
    return results


def _materials(
    data: Procurement, received: dict, installed_at: Callable | None, measured_until: date | None, as_of: date, issue
) -> list[MaterialUse]:
    """Each material is reconciled on the day of its latest stock count, else at as_of."""
    if not data.norms:
        return []
    if installed_at is None:
        issue("warning", "material", "Material use was not worked out: it needs the BOQ, claim and measurements of the bill check")
        return []
    norms: dict[str, list] = {}
    for norm in data.norms:
        norms.setdefault(_words(norm.material), []).append(norm)
    out = []
    for material, rows in norms.items():
        name, unit = rows[0].material, rows[0].unit
        counts = sorted((s for s in data.stock if _words(s.material) == material and s.date <= as_of), key=lambda s: s.date)
        count = counts[-1] if counts else None
        day = count.date if count else as_of
        arrived = [(qty, u) for when, qty, u in received.get(material, []) if when <= day]
        if any(_units_differ(unit, u) for _, u in arrived):
            issue("warning", "material", f"{name}: deliveries and the quantity per unit use different units, so it is not reconciled", name)
            continue
        if not arrived:
            issue("warning", "material", f"{name}: no delivery is recorded under this name up to {day}", name)
        unit = unit or next((u for _, u in arrived if u), "")
        installed = installed_at(day)
        used = sum((installed.get(n.code, ZERO) * n.per_unit for n in rows), ZERO)
        allowed = sum((installed.get(n.code, ZERO) * n.per_unit * n.wastage_pct / HUNDRED for n in rows), ZERO)
        entry = MaterialUse(name, unit, sum((qty for qty, _ in arrived), ZERO), used, allowed)
        if count:
            entry.stock, entry.stock_date = count.qty, count.date
            entry.missing = entry.received - used - entry.stock
            stale = measured_until is None or (day - measured_until).days > 7
            if entry.missing > allowed + EPSILON:
                text = f"{name}: {_fine(entry.missing)} {unit} not accounted for on {day} (received {qty_text(entry.received)}, work done needs {_fine(used)}, stock counted {qty_text(entry.stock)}; allowed wastage {_fine(allowed)})"
                if stale:
                    text += f". The last measurement is {measured_until or 'missing'}: work done after it shows up here"
                issue("warning" if stale else "error", "material", text, name)
            elif entry.missing < -EPSILON:
                issue("warning", "material", f"{name}: the work done and the stock add up to {_fine(-entry.missing)} {unit} more than was received: check the delivery notes and the measurements", name)
        elif used > entry.received + EPSILON:
            issue("warning", "material", f"{name}: the work done needs {_fine(used)} {unit}, only {qty_text(entry.received)} received", name)
        else:
            issue("info", "material", f"{name}: no stock count, so loss or waste cannot be worked out", name)
        out.append(entry)
    return out


def document(result: ProcurementResult) -> Doc:
    contract = result.data.contract
    doc = Doc()
    doc.title(f"Procurement check: {contract.title or result.data.root.name}")
    doc.text(f"Records up to {result.as_of}. Amounts in {contract.currency}, before taxes.")
    if not result.orders:
        doc.text("No purchase orders are loaded, so quantities and rates were not matched: only the invoices themselves were checked.")
    else:
        doc.section("Invoices not yet paid")
        doc.table(["", "Amount"], [
            ["Billed", f"{result.billed:,.2f}"],
            ["Held", f"{result.held:,.2f}"],
            [Bold("Payable now"), Bold(f"{result.payable:,.2f}")],
        ], 1)
    for severity, title in (("error", "Errors to resolve before paying"), ("warning", "Things to check"), ("info", "Notes")):
        if found := [i for i in result.issues if i.severity == severity]:
            doc.section(f"{title} ({len(found)})")
            doc.bullets([[i.message] for i in found])
    if result.invoices:
        doc.section("Invoices")
        doc.table(
            ["Invoice", "Supplier", "Material", "Why", "Billed qty", "Payable qty", "Billed", "Payable"],
            [[r.line.invoice, r.line.supplier or "-", r.line.material, "; ".join(r.reasons) or "-",
              qty_text(r.line.qty), "-" if r.line.paid else qty_text(r.payable_qty),
              f"{r.billed:,.2f}", "-" if r.line.paid else f"{r.payable:,.2f}"] for r in result.invoices],
            4,
        )
    if result.orders:
        doc.section("Orders")
        doc.table(
            ["Order", "Supplier", "Material", "Unit", "Ordered", "Accepted", "Held by label", "Rejected", "Billed"],
            [[s.order.po, s.order.supplier or "-", s.order.material, s.order.unit, qty_text(s.order.qty),
              qty_text(s.accepted), qty_text(s.blocked), qty_text(s.rejected), qty_text(s.billed_qty)]
             for s in result.orders],
            5,
        )
    if result.labels:
        doc.section("Labels against the specification")
        doc.table(
            ["Delivery note", "Material", "Property", "Required", "Label says", "Result"],
            [[c.ref, c.material, c.attribute, c.required, c.observed, c.result] for c in result.labels],
        )
    if result.materials:
        doc.section("Material received against work done")
        doc.table(
            ["Material", "Unit", "Received", "Work done needs", "Stock counted", "Not accounted for", "Wastage allowed"],
            [[m.material, m.unit, qty_text(m.received), _fine(m.used),
              "-" if m.stock is None else f"{qty_text(m.stock)} ({m.stock_date})",
              "-" if m.missing is None else _fine(m.missing), _fine(m.allowed)] for m in result.materials],
            5,
        )
    doc.section("What this does not check")
    doc.bullets([
        ["Only what is typed into the tables is compared. Invoices and delivery notes are not read from pictures."],
        ["Label readings are typed in by a person. A matching label does not prove the material inside."],
        ["Material use is theoretical: it depends on the quantity per unit you give."],
        ["Taxes, freight, discounts and payment terms are not checked."],
    ])
    return doc


def _safe_cell(text: str) -> str:
    return "'" + text if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


def write_outputs(result: ProcurementResult, folder: Path) -> tuple[Path, Path]:
    """Writes procurement.md, procurement.html, payables.csv and a summary for the screen."""
    folder.mkdir(parents=True, exist_ok=True)
    report, payables = folder / "procurement.md", folder / "payables.csv"
    doc = document(result)
    report.write_text(doc.markdown(), encoding="utf-8")
    (folder / "procurement.html").write_text(doc.html(), encoding="utf-8")
    (folder / "procurement.json").write_text(json.dumps({
        "orders": bool(result.orders), "currency": result.data.contract.currency,
        "billed": str(result.billed), "held": str(result.held), "payable": str(result.payable),
        "errors": sum(i.severity == "error" for i in result.issues), "warnings": sum(i.severity == "warning" for i in result.issues),
        "first": [i.message for i in result.issues if i.severity != "info"][:8],
    }), encoding="utf-8")
    with payables.open("w", newline="", encoding="utf-8-sig") as handle:
        out = csv.writer(handle)
        out.writerow(["invoice", "date", "supplier", "order", "material", "billed_qty", "billed_rate", "billed_amount",
                      "already_paid", "payable_qty", "payable_amount", "held_amount", "notes"])
        for r in result.invoices:
            line = r.line
            out.writerow([
                _safe_cell(line.invoice), line.date or "", _safe_cell(line.supplier), _safe_cell(line.po),
                _safe_cell(line.material), f"{line.qty:f}", money(r.rate), money(r.billed),
                "yes" if line.paid else "no", f"{r.payable_qty:f}", money(r.payable), money(r.held),
                _safe_cell("; ".join(r.reasons)),
            ])
    return report, payables
