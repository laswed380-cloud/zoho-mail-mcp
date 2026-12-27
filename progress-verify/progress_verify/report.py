"""Write the result as a readable report and a certificate table."""

from __future__ import annotations

import csv
from decimal import Decimal
from pathlib import Path

from .engine import Result
from .model import money, qty_text

CERTIFICATE_HEADER = [
    "item", "description", "unit", "boq_qty", "boq_rate", "previous_certified_qty",
    "claimed_to_date_qty", "verified_qty", "held_qty", "awaiting_check_qty",
    "certified_to_date_qty", "certified_this_bill_qty", "amount_this_bill",
    "claimed_amount_this_bill", "notes",
]


def _md(text) -> str:
    """Keep text from the input files from breaking tables or adding markup."""
    text = " ".join(str(text).split())
    for char in "\\`*_[]<>|":
        text = text.replace(char, "\\" + char)
    return text


def _money(value: Decimal) -> str:
    return f"{value:,.2f}"


def _table(header: list[str], rows: list[list[str]], right: int) -> list[str]:
    """right: how many of the last columns are numbers."""
    align = ["---"] * (len(header) - right) + ["---:"] * right
    return ["| " + " | ".join(row) + " |" for row in [header, align, *rows]] + [""]


def _where(issue) -> str:
    place = " ".join(p for p in (issue.code, issue.location) if p)
    return f"**{_md(place)}**: " if place else ""


def _progress_by_value(result: Result) -> list[str]:
    """Each item's share of the overall percentage: its value times how much of it is verified."""
    boq = result.project.boq
    total = sum((i.qty * i.rate for i in boq.values()), Decimal(0))
    if not total:
        return []
    verified = {r.code: r.verified for r in result.items if r.in_boq}
    rows, idle, idle_value = [], 0, Decimal(0)
    for code, item in boq.items():
        value = item.qty * item.rate
        if code not in verified:
            idle, idle_value = idle + 1, idle_value + value
            continue
        done = min(verified[code], item.qty) / item.qty if item.qty else Decimal(0)
        rows.append([_md(code), _money(value), f"{done * 100:.1f}%", f"{done * value / total * 100:.1f}%"])
    if idle:
        rows.append([f"{idle} other item(s), no records", _money(idle_value), "0.0%", "0.0%"])
    rows.append(["**Total**", f"**{_money(total)}**", "", f"**{result.progress_pct:.1f}%**"])
    return ["## Progress by contract value", ""] + _table(["Item", "Contract value", "Verified", "Adds"], rows, 3)


def markdown(result: Result) -> str:
    project = result.project
    contract, bill = project.contract, project.bill
    heading = [f"Bill {_md(bill.bill_no or '-')}", f"work up to {bill.period_to}"]
    if contract.contract_no:
        heading.append(f"contract {_md(contract.contract_no)}")
    lines = [
        f"# Progress check: {_md(contract.title or project.root.name)}", "",
        " · ".join(heading), f"Amounts in {_md(contract.currency)}, before taxes.", "",
        "## Payment this bill", "",
    ]
    rows = [
        ["Claimed", _money(result.claimed_gross)],
        ["Certifiable", _money(result.certified_gross)],
        ["Difference", _money(result.claimed_gross - result.certified_gross)],
        ["Less retention", _money(result.retention)],
        ["Less advance recovery", _money(result.advance_recovery)],
    ]
    if result.ld_exposure:
        rows.append(["Less delay damages", _money(result.ld_deducted)])
    rows.append(["**Net payable**", f"**{_money(result.net)}**"])
    lines += _table(["", "Amount"], rows, 1)
    if result.possible_recovery:
        lines += [f"Possible recovery of earlier payments, not deducted: **{_money(result.possible_recovery)}**", ""]
    if result.ld_exposure and not contract.deduct_ld:
        lines += [f"Delay damages exposure, not deducted: **{_money(result.ld_exposure)}**", ""]
    summary = f"Verified progress: {result.progress_pct:.1f}% of BOQ value."
    if result.unmeasured:
        boq = project.boq
        missing = sum((boq[c].qty * boq[c].rate for c in result.unmeasured), Decimal(0))
        whole = sum((i.qty * i.rate for i in boq.values()), Decimal(0))
        share = missing / whole * 100 if whole else Decimal(0)
        summary += f" {len(result.unmeasured)} item(s), {share:.1f}% of the value, have no measurement record and count as not done."
    if result.time_pct is not None:
        summary += f" Contract time used: {result.time_pct:.1f}%."
    lines += [summary, ""]

    for severity, title in (("error", "Errors to resolve before certifying"), ("warning", "Things to check")):
        found = [i for i in result.issues if i.severity == severity]
        if found:
            lines += [f"## {title} ({len(found)})", ""]
            lines += [f"- {_where(i)}{_md(i.message)}" for i in found] + [""]

    lines += ["## Payment by item", ""]
    lines += _table(
        ["Item", "Work", "Why not as claimed", "Claimed", "Certifiable"],
        [[_md(r.code), _md(r.description), _md("; ".join(r.reasons) or "-"), _money(r.claimed_amount), _money(r.amount)]
         for r in result.items],
        2,
    )
    lines += ["## Quantities to date", ""]
    lines += _table(
        ["Item", "Unit", "BOQ", "Claimed", "Verified", "Held", "Unconfirmed", "Certified"],
        [[_md(r.code), _md(r.unit), qty_text(r.boq_qty), qty_text(r.claimed_cumulative), qty_text(r.verified),
          qty_text(r.held), qty_text(r.awaiting), qty_text(r.certified_cumulative)] for r in result.items],
        6,
    )

    lines += _progress_by_value(result)

    held = [s for s in result.locations if s.holds]
    if held:
        lines += ["## Held until the checks are met", ""]
        lines += _table(
            ["Item", "Location", "Reason", "Quantity"],
            [[_md(s.code), _md(s.location), _md("; ".join(s.holds)), qty_text(s.quantity)] for s in held],
            1,
        )
    if result.milestones:
        lines += ["## Milestones", ""]
        lines += _table(
            ["Milestone", "Due", "Status", "Required %", "Verified %"],
            [[_md(m.name), str(m.due), m.status, qty_text(m.required_pct), f"{m.verified_pct:.1f}"]
             for m in result.milestones],
            2,
        )
    if result.vision_name:
        lines += ["## Model look at photos (advisory)", "", f"Model: {_md(result.vision_name)}", ""]
        if result.vision:
            lines += _table(
                ["Item", "Location", "Photo", "Verdict", "Model saw"],
                [[_md(v.code), _md(v.location), _md(v.photo), v.verdict, _md(v.said)] for v in result.vision],
                0,
            )

    notes = [i for i in result.issues if i.severity == "info"]
    if notes:
        lines += ["## Notes", ""] + [f"- {_where(i)}{_md(i.message)}" for i in notes] + [""]
    lines += [
        "## What this does not check", "",
        "- Quantities come from the measurement records. Nothing is measured from photos.",
        "- Photo dates and GPS can be edited; passing those checks is not proof.",
        "- Taxes, price escalation, extensions of time and material reconciliation are not computed.",
        "- The engineer certifying the bill decides; this is a worksheet for that decision.",
        "",
    ]
    return "\n".join(lines)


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
        totals = [("Certifiable this bill", result.certified_gross), ("Less retention", result.retention),
                  ("Less advance recovery", result.advance_recovery), ("Less delay damages", result.ld_deducted),
                  ("Net payable", result.net)]
        for label, amount in totals:
            out.writerow(["", label] + [""] * 10 + [money(amount), "", ""])


def write_outputs(result: Result, folder: Path) -> tuple[Path, Path]:
    folder.mkdir(parents=True, exist_ok=True)
    report, certificate = folder / "report.md", folder / "certificate.csv"
    report.write_text(markdown(result), encoding="utf-8")
    write_certificate(result, certificate)
    return report, certificate
