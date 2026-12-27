"""Write the bill check as a report (Markdown and web page) and a certificate table."""

from __future__ import annotations

import csv
from decimal import Decimal
from pathlib import Path

from . import monitor
from .document import Bold, Doc
from .engine import Result
from .model import money, qty_text

CERTIFICATE_HEADER = [
    "item", "description", "unit", "boq_qty", "boq_rate", "previous_certified_qty",
    "claimed_to_date_qty", "verified_qty", "held_qty", "awaiting_check_qty",
    "certified_to_date_qty", "certified_this_bill_qty", "amount_this_bill",
    "claimed_amount_this_bill", "notes",
]


def _money(value: Decimal) -> str:
    return f"{value:,.2f}"


def _issues(doc: Doc, heading: str, found: list) -> None:
    if not found:
        return
    doc.section(heading)
    items = []
    for i in found:
        place = " ".join(p for p in (i.code, i.location) if p)
        items.append([Bold(place), ": ", i.message] if place else [i.message])
    doc.bullets(items)


def _progress_by_value(doc: Doc, result: Result) -> None:
    """Each item's share of the overall percentage: its value times how much of it is verified."""
    boq = result.project.boq
    total = sum((i.qty * i.rate for i in boq.values()), Decimal(0))
    if not total:
        return
    verified = {r.code: r.verified for r in result.items if r.in_boq}
    rows, idle, idle_value = [], 0, Decimal(0)
    for code, item in boq.items():
        value = item.qty * item.rate
        if code not in verified:
            idle, idle_value = idle + 1, idle_value + value
            continue
        done = min(verified[code], item.qty) / item.qty if item.qty else Decimal(0)
        rows.append([code, _money(value), f"{done * 100:.1f}%", f"{done * value / total * 100:.1f}%"])
    if idle:
        rows.append([f"{idle} other item(s), no records", _money(idle_value), "0.0%", "0.0%"])
    rows.append([Bold("Total"), Bold(_money(total)), "", Bold(f"{result.progress_pct:.1f}%")])
    doc.section("Progress by contract value")
    doc.table(["Item", "Contract value", "Verified", "Adds"], rows, 3)


def _plan(doc: Doc, result: Result) -> None:
    plan = result.plan
    if not plan:
        return
    doc.section("Progress against plan")
    doc.text(
        f"Items with planned dates hold {plan.covered_pct:.1f}% of the BOQ value. Of that work, "
        f"{plan.planned_pct:.1f}% was due by {result.project.bill.period_to} and {plan.verified_pct:.1f}% is verified."
    )
    if plan.behind:
        doc.table(
            ["Item", "Work", "Planned finish", "Due by now", "Verified"],
            [[b.code, b.description, str(b.finish), f"{b.planned_pct:.0f}%", f"{b.verified_pct:.0f}%"] for b in plan.behind],
            2,
        )


def _since(doc: Doc, since: monitor.Since | None) -> None:
    if not since:
        return
    doc.section(f"Since the check of {since.period_to}")
    doc.text(f"Verified progress by value went from {since.progress_then:.1f}% to {since.progress_now:.1f}%.")
    if not since.moved:
        doc.text("No item's verified quantity changed.")
        return
    doc.table(
        ["Item", "Then", "Now", "Change"],
        [[code, qty_text(then), qty_text(now), ("+" if now > then else "") + qty_text(now - then)]
         for code, then, now in since.moved],
        3,
    )
    if down := [code for code, then, now in since.moved if now < then]:
        doc.text(Bold("Went down: "), f"{', '.join(down)}. Find out why before certifying.")


def _quality(doc: Doc, result: Result) -> None:
    quality = result.quality
    if quality.batches:
        doc.section("Test results")
        verdicts = {"pass": "pass", "fail": "FAIL", "incomplete": "incomplete", "no limit": "not judged"}
        doc.table(
            ["Item", "Location", "Test", "Date", "Results", "Verdict"],
            [[b.code, b.location, b.test, str(b.tested), "; ".join(qty_text(v) for v in b.values),
              verdicts[b.status] + (f": {b.why}" if b.why else "")] for b in quality.batches],
        )
    if quality.defects:
        doc.section("Defect register")
        states = sorted(quality.defects, key=lambda s: (not s.open, {"critical": 0, "major": 1, "minor": 2}[s.defect.severity]))
        doc.table(
            ["Ref", "Item", "Location", "Severity", "Raised", "State", "Defect"],
            [[s.defect.ref, s.defect.code or "-", s.defect.location or "-", s.defect.severity, str(s.defect.raised),
              f"open {s.days} d" if s.open else f"closed after {s.days} d by {s.defect.closed_by}", s.defect.description]
             for s in states],
        )


def _tender_label(pct: Decimal) -> str:
    return f"Tender percentage ({qty_text(abs(pct))}% {'above' if pct > 0 else 'below'} BOQ rates)"


def _payment(doc: Doc, result: Result) -> None:
    contract = result.project.contract
    doc.section("Payment this bill")
    rows = [
        ["Claimed", _money(result.claimed_gross)],
        ["Certifiable", _money(result.certified_gross)],
        ["Difference", _money(result.claimed_gross - result.certified_gross)],
    ]
    if contract.tender_pct:
        rows.append([_tender_label(contract.tender_pct), _money(result.tender)])
    if contract.tax_pct:
        rows.append([f"Add tax ({qty_text(contract.tax_pct)}%)", _money(result.tax)])
    rows += [["Less retention", _money(result.retention)], ["Less advance recovery", _money(result.advance_recovery)]]
    if result.ld_exposure:
        rows.append(["Less delay damages", _money(result.ld_deducted)])
    rows += [[f"Less {name} ({qty_text(pct)}%)", _money(amount)] for name, pct, amount in result.deductions]
    rows.append([Bold("Net payable"), Bold(_money(result.net))])
    doc.table(["", "Amount"], rows, 1)
    if result.possible_recovery:
        doc.text("Possible recovery of earlier payments, not deducted: ", Bold(_money(result.possible_recovery)))
    if result.ld_exposure and not contract.deduct_ld:
        doc.text("Delay damages exposure, not deducted: ", Bold(_money(result.ld_exposure)))


def document(result: Result, since: monitor.Since | None = None) -> Doc:
    project = result.project
    contract, bill = project.contract, project.bill
    doc = Doc()
    doc.title(f"Progress check: {contract.title or project.root.name}")
    heading = [f"Bill {bill.bill_no or '-'}", f"work up to {bill.period_to}"]
    if contract.contract_no:
        heading.append(f"contract {contract.contract_no}")
    doc.text(" · ".join(heading))
    taxes = "item amounts are before tax" if contract.tax_pct else "before taxes"
    doc.text(f"Amounts in {contract.currency}, {taxes}.")

    if project.claim:
        _payment(doc, result)
    else:
        doc.text(Bold("No contractor's bill was given: "), "nothing is certified. This shows progress and quality only.")
    summary = f"Verified progress: {result.progress_pct:.1f}% of BOQ value."
    if result.unmeasured:
        boq = project.boq
        missing = sum((boq[c].qty * boq[c].rate for c in result.unmeasured), Decimal(0))
        whole = sum((i.qty * i.rate for i in boq.values()), Decimal(0))
        share = missing / whole * 100 if whole else Decimal(0)
        summary += f" {len(result.unmeasured)} item(s), {share:.1f}% of the value, have no measurement record and count as not done."
    if result.time_pct is not None:
        summary += f" Contract time used: {result.time_pct:.1f}%."
    doc.text(summary)

    for severity, title in (("error", "Errors to resolve before certifying"), ("warning", "Things to check")):
        found = [i for i in result.issues if i.severity == severity]
        _issues(doc, f"{title} ({len(found)})", found)

    if project.claim:
        doc.section("Payment by item")
        doc.table(
            ["Item", "Work", "Why not as claimed", "Claimed", "Certifiable"],
            [[r.code, r.description, "; ".join(r.reasons) or "-", _money(r.claimed_amount), _money(r.amount)]
             for r in result.items],
            2,
        )
    doc.section("Quantities to date")
    doc.table(
        ["Item", "Unit", "BOQ", "Claimed", "Verified", "Held", "Unconfirmed", "Certified"],
        [[r.code, r.unit, qty_text(r.boq_qty), qty_text(r.claimed_cumulative), qty_text(r.verified),
          qty_text(r.held), qty_text(r.awaiting), qty_text(r.certified_cumulative)] for r in result.items],
        6,
    )
    _progress_by_value(doc, result)
    _plan(doc, result)
    _since(doc, since)

    if held := [s for s in result.locations if s.holds]:
        doc.section("Held until the checks are met")
        doc.table(
            ["Item", "Location", "Reason", "Quantity"],
            [[s.code, s.location, "; ".join(s.holds), qty_text(s.quantity)] for s in held],
            1,
        )
    _quality(doc, result)
    if result.milestones:
        doc.section("Milestones")
        doc.table(
            ["Milestone", "Due", "Status", "Required %", "Verified %"],
            [[m.name, str(m.due), m.status, qty_text(m.required_pct), f"{m.verified_pct:.1f}"]
             for m in result.milestones],
            2,
        )
    if result.vision_name:
        doc.section("Model look at photos (advisory)")
        doc.text(f"Model: {result.vision_name}")
        if result.vision:
            doc.table(
                ["Item", "Location", "Photo", "Verdict", "Model saw"],
                [[v.code, v.location, v.photo, v.verdict, v.said] for v in result.vision],
            )
    _issues(doc, "Notes", [i for i in result.issues if i.severity == "info"])
    doc.section("What this does not check")
    doc.bullets([
        ["Quantities come from the measurement records. Nothing is measured from photos."],
        ["Photo dates and GPS can be edited; passing those checks is not proof."],
        ["Tax and deductions are simple percentages of this bill. Price escalation and new rates for extra quantities are not computed."],
        ["Test results here are judged only against the limits typed in. Cube and steel results are checked against IS 456 and "
         "IS 1786 on the project's 'Check cube and steel test results' page."],
        ["The engineer certifying the bill decides; this is a worksheet for that decision."],
    ])
    return doc


def markdown(result: Result, since: monitor.Since | None = None) -> str:
    return document(result, since).markdown()


def _safe_cell(text: str) -> str:
    """Stop a spreadsheet from running text from the input files as a formula."""
    return "'" + text if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


def _num(value: Decimal) -> str:
    """A quantity without trailing zeros or thousands separators, so spreadsheets read it as a number."""
    text = f"{value:f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def write_certificate(result: Result, path: Path) -> None:
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        out = csv.writer(handle)
        out.writerow(CERTIFICATE_HEADER)
        for r in result.items:
            quantities = [r.previous, r.claimed_cumulative, r.verified, r.held, r.awaiting,
                          r.certified_cumulative, r.certified_this]
            out.writerow([
                _safe_cell(r.code), _safe_cell(r.description), _safe_cell(r.unit), _num(r.boq_qty), money(r.rate),
                *map(_num, quantities), money(r.amount), money(r.claimed_amount),
                _safe_cell("; ".join(r.reasons)),
            ])
        totals = [("Certifiable this bill", result.certified_gross)]
        if result.project.contract.tender_pct:
            totals.append((_tender_label(result.project.contract.tender_pct), result.tender))
        if result.project.contract.tax_pct:
            totals.append(("Add tax", result.tax))
        totals += [("Less retention", result.retention), ("Less advance recovery", result.advance_recovery),
                   ("Less delay damages", result.ld_deducted)]
        totals += [(_safe_cell(f"Less {name}"), amount) for name, _, amount in result.deductions]
        totals.append(("Net payable", result.net))
        for label, amount in totals:
            out.writerow(["", label] + [""] * 10 + [money(amount), "", ""])


def write_outputs(result: Result, folder: Path) -> tuple[Path, Path]:
    """Writes report.md, report.html and certificate.csv and records this check in the history."""
    folder.mkdir(parents=True, exist_ok=True)
    report, certificate = folder / "report.md", folder / "certificate.csv"
    doc = document(result, monitor.since_last(folder, result))
    report.write_text(doc.markdown(), encoding="utf-8")
    (folder / "report.html").write_text(doc.html(), encoding="utf-8")
    write_certificate(result, certificate)
    monitor.save_history(folder, result)
    return report, certificate
