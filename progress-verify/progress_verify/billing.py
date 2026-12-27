"""The step-by-step bill check: bring in a BOQ and a contractor's bill from whatever spreadsheets
people have, record what was measured and the contract's terms, certify, and carry the certified
quantities to the next bill. Every file it replaces is kept in the project's "sources" folder."""

from __future__ import annotations

import csv
import io
import json
import shutil
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from . import importer, loaders, sheets
from .engine import Result, verify
from .loaders import Folder, InputError, Source
from .model import ZERO, money
from .names import RESERVED

KINDS = {"boq": "BOQ", "claim": "contractor's bill", "measurements": "measurement sheet"}
DEDUCTIONS = ("TDS", "Labour cess")
HEAD = PatternFill("solid", fgColor="DDE7F3")


def sources(folder: Path) -> Path:
    path = Path(folder) / "sources"
    path.mkdir(exist_ok=True)
    return path


def clean_stem(stem: str) -> str:
    """A file name that is safe on any computer."""
    clean = "".join(c if c.isalnum() or c in " -_.()" else "_" for c in stem).strip(" .")[:80] or "file"
    return "file_" + clean if clean.split(".")[0].upper() in RESERVED else clean


def keep(folder: Path, kind: str, name: str, data: bytes) -> str:
    """Store an uploaded file as it came; returns the name it was stored under."""
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    stem, suffix = Path(name).stem, Path(name).suffix.casefold()
    if suffix not in sheets.SPREADSHEETS:
        raise InputError(f"{name}: give an Excel or CSV file. A PDF or photograph cannot be read: ask for the spreadsheet")
    stored = f"{kind}-{clean_stem(stem)}{suffix}"
    (sources(folder) / stored).write_bytes(data)
    return stored


def kept(folder: Path, stored: str) -> Path:
    path = Path(folder) / "sources" / stored
    if Path(stored).name != stored or not path.is_file():
        raise InputError("That file is no longer in the project: upload it again")
    return path


def _set_aside(folder: Path, name: str) -> None:
    """Move a file the project uses out of the way, keeping it."""
    path = Path(folder) / name
    if path.is_file():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        path.replace(sources(folder) / f"replaced-{stamp}-{name}")


def _not_in_a_workbook(folder: Path, table: str) -> None:
    files = Folder(folder)
    if table in files.book_sheets and files.find(table) is not None and files.find(table).path == files.book:
        raise InputError(f"The workbook {files.book.name} in this project already has a filled {table} sheet. "
                         "Remove that file (on the project page) or clear the sheet, then try again")


# Reading what was uploaded --------------------------------------------------


def current_boq(folder: Path) -> dict:
    source = Folder(folder).find("boq")
    if source is None:
        raise InputError("Load the BOQ first (step 1)")
    return loaders.load_boq(source)


def use_boq(folder: Path, reading: importer.Reading) -> str:
    if not reading.priced:
        raise InputError("This BOQ has no rates, so no amount could be worked out. Load the priced BOQ from the contract "
                         "(the quoted or estimate rates), not the blank tender form")
    _not_in_a_workbook(folder, "boq")
    for name in ("boq.csv", "boq.xlsx"):
        _set_aside(folder, name)
    importer.write_boq(reading, Path(folder) / "boq.csv")
    return f"BOQ loaded: {len(reading.lines)} items, {reading.total:,.2f}."


def use_claim(folder: Path, reading: importer.Reading, choices: dict[int, str]) -> str:
    """`choices` holds the item a person picked for a line, by the line's place in the reading."""
    boq = current_boq(folder)
    _not_in_a_workbook(folder, "claim")
    matched = importer.match(reading, boq)
    for index, code in choices.items():
        if not 0 <= index < len(matched):
            continue
        code = code.strip()
        if code and code not in boq:
            raise InputError(f"'{code}' is not an item of the BOQ")
        line = matched[index][0]
        matched[index] = (line, code or None, "chosen by you" if code else "not in the BOQ")
    for name in ("claim.csv", "claim.xlsx"):
        _set_aside(folder, name)
    importer.write_claim(matched, boq, Path(folder) / "claim.csv")
    missing = sum(1 for _, code, _ in matched if code is None)
    return (f"Bill loaded: {len(matched)} lines, {reading.total:,.2f} claimed."
            + (f" {missing} line(s) match no BOQ item; they will not be certified." if missing else ""))


# Measurements ---------------------------------------------------------------


def measurement_sheet(folder: Path) -> bytes:
    boq = current_boq(folder)
    try:
        period_to = loaders.read_bill(Folder(folder)).period_to
    except InputError:
        period_to = None
    book = Workbook()
    sheet = book.active
    sheet.title = "Measurements"
    headings = ["Item", "Description", "Unit", "BOQ qty", "Location", "Total done to date", "Date", "Note"]
    sheet.append(headings)
    for item in boq.values():
        sheet.append([item.code, item.description, item.unit, float(item.qty), "Whole work", None, period_to, None])
    for row in sheet.iter_rows(min_row=2):
        row[0].number_format = "@"
        row[0].value = str(row[0].value)
        row[0].data_type = "s"  # an item number starting with "=" must not become a formula
        for cell in (row[1], row[4]):
            cell.alignment = Alignment(wrap_text=True, vertical="top")
            if isinstance(cell.value, str):
                cell.data_type = "s"
        row[6].number_format = "yyyy-mm-dd"
    for cell in sheet[1]:
        cell.font, cell.fill = Font(bold=True), HEAD
    for index, width in enumerate((10, 70, 9, 11, 18, 18, 12, 30), start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    sheet.freeze_panes = "A2"
    help_sheet = book.create_sheet("Read me")
    for text in ("Fill in 'Total done to date' for each item you have measured: the total so far, not only this month.",
                 "Leave the others empty. They are then treated as not measured and nothing is certified for them.",
                 "To record an item at several places, copy its row and give each place its own name in 'Location'.",
                 "Measure on site. Do not copy the contractor's figures."):
        help_sheet.append([text])
    help_sheet.column_dimensions["A"].width = 110
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def use_measurements(folder: Path, stored: str) -> str:
    path = kept(folder, stored)
    if path.suffix.casefold() not in (".xlsx", ".csv"):
        raise InputError("Save the measurement sheet as .xlsx or CSV and upload that")
    try:
        period_to = loaders.read_bill(Folder(folder)).period_to
    except InputError:
        period_to = None
    # Rows left without a date take the bill's date, which may not have been given yet.
    records = loaders.load_measurements(Source(path), period_to or date.today())
    if not records:
        raise InputError("No quantities are filled in on that sheet")
    _not_in_a_workbook(folder, "measurements")
    for name in ("measurements.csv", "measurements.xlsx"):
        _set_aside(folder, name)
    shutil.copyfile(path, Path(folder) / f"measurements{path.suffix.casefold()}")
    boq = current_boq(folder)
    unknown = sorted({r.code for r in records} - set(boq))
    return (f"Measurements loaded: {len(records)} entries for {len({r.code for r in records})} item(s)."
            + (f" Not in the BOQ: {', '.join(unknown[:5])}." if unknown else ""))


# Contract terms and the bill's date -----------------------------------------


def terms(folder: Path) -> dict:
    """What is on file, as the form shows it."""
    files = Folder(folder)
    contract = files.json("contract.json") or {}
    bill = files.json("bill.json") or {}
    deductions = {d.get("name"): d.get("pct") for d in contract.get("deductions") or []}
    tender = str(contract.get("tender_pct") if contract.get("tender_pct") is not None else "").strip().rstrip("%")
    below = tender.startswith("-")
    return {
        "title": contract.get("title", ""), "contract_no": contract.get("contract_no", ""),
        "retention_pct": contract.get("retention_pct", ""), "retention_cap_pct": contract.get("retention_cap_pct", ""),
        "advance_paid": contract.get("advance_paid", ""), "advance_recovery_pct": contract.get("advance_recovery_pct", ""),
        "variation_tolerance_pct": contract.get("variation_tolerance_pct", ""), "tax_pct": contract.get("tax_pct", ""),
        "tender_pct": tender.lstrip("+-"), "tender_side": "below" if below else "above",
        "completion_date": contract.get("completion_date", ""), "ld_pct_per_week": contract.get("ld_pct_per_week", ""),
        "ld_cap_pct": contract.get("ld_cap_pct", ""), "extension_days": contract.get("extension_days", ""),
        **{name: deductions.get(name, "") for name in DEDUCTIONS},
        "bill_no": bill.get("bill_no", ""), "period_to": bill.get("period_to", ""),
    }


def _plain_json(value):
    return float(value) if isinstance(value, Decimal) else str(value)


PERCENTS = ("retention_pct", "retention_cap_pct", "advance_recovery_pct", "variation_tolerance_pct", "tax_pct", "ld_pct_per_week", "ld_cap_pct")


def _terms_are_ours(folder: Path, *tables: str) -> None:
    """Terms kept in a spreadsheet are changed there, not behind its back."""
    for table in tables:
        _not_in_a_workbook(folder, table)
        if any((Path(folder) / f"{table}{ext}").exists() for ext in (".xlsx", ".csv")):
            raise InputError(f"This project has a {table} spreadsheet. Change the terms there, or remove it first")


def _write_terms(folder: Path, contract: dict) -> None:
    loaders.load_contract(json.loads(json.dumps(contract, default=_plain_json), parse_float=Decimal), "Contract terms")
    (Path(folder) / "contract.json").write_text(json.dumps(contract, indent=2, default=_plain_json), encoding="utf-8")


def set_terms(folder: Path, values: dict[str, str]) -> None:
    """Change the given percentages and leave every other term as it is."""
    _terms_are_ours(folder, "contract")
    contract = Folder(folder).json("contract.json") or {}
    for name, value in values.items():
        if name not in PERCENTS:
            raise InputError(f"Unknown term: {name}")
        value = str(value).strip().rstrip("%").replace(",", "").strip()
        if not value:
            raise InputError("A ticked figure is empty")
        contract[name] = value
    _write_terms(folder, contract)


def save_terms(folder: Path, fields: dict[str, str]) -> str:
    files = Folder(folder)
    _terms_are_ours(folder, "contract", "bill")
    contract = files.json("contract.json") or {}
    bill = files.json("bill.json") or {}
    given = {name: str(fields.get(name, "")).strip().rstrip("%").replace(",", "").strip() for name in (
        *PERCENTS, "advance_paid", "tender_pct", *DEDUCTIONS)}
    for name in ("title", "contract_no"):
        value = fields.get(name, "").strip()
        contract.pop(name, None)
        if value:
            contract[name] = value[:200]
    for name in (*PERCENTS, "advance_paid"):
        contract.pop(name, None)
        if given[name]:
            contract[name] = given[name]
    if "completion_date" in fields:  # a screen opened before this field existed leaves it alone
        contract.pop("completion_date", None)
        if fields["completion_date"].strip():
            contract["completion_date"] = loaders.to_date(fields["completion_date"].strip(), "Completion date").isoformat()
    if "extension_days" in fields:
        contract.pop("extension_days", None)
        if days := str(fields["extension_days"]).strip():
            number = loaders.to_decimal(days, "Extension of time, days")
            if number != int(number) or not 0 <= number <= 3650:
                raise InputError("Give the extension of time as a whole number of days")
            contract["extension_days"] = int(number)
    contract.pop("tender_pct", None)
    if given["tender_pct"]:
        number = loaders.to_decimal(given["tender_pct"], "Tender percentage")
        contract["tender_pct"] = str(-abs(number) if fields.get("tender_side") == "below" else abs(number))
    others = [d for d in contract.get("deductions") or [] if d.get("name") not in DEDUCTIONS]
    contract["deductions"] = others + [{"name": name, "pct": given[name]} for name in DEDUCTIONS if given[name]]
    if not contract["deductions"]:
        del contract["deductions"]
    loaders.load_contract(json.loads(json.dumps(contract, default=_plain_json), parse_float=Decimal), "Contract terms")

    period = fields.get("period_to", "").strip()
    if not period:
        raise InputError("Give the date the bill's work runs up to")
    bill["period_to"] = loaders.to_date(period, "Work up to").isoformat()
    bill.pop("bill_no", None)
    if fields.get("bill_no", "").strip():
        bill["bill_no"] = fields["bill_no"].strip()[:40]
    _write_terms(folder, contract)
    (Path(folder) / "bill.json").write_text(json.dumps(bill, indent=2, default=_plain_json), encoding="utf-8")
    return "Terms saved."


# The certificate and the next bill ------------------------------------------


def certify(folder: Path) -> Result:
    return verify(loaders.load_project(folder))


def certificate_book(result: Result) -> bytes:
    """A payment certificate with its sums as formulas, so anyone can follow them in Excel."""
    project = result.project
    contract, bill = project.contract, project.bill
    book = Workbook()
    sheet = book.active
    sheet.title = "Certificate"

    def text(row: int, column: int, value: str, bold: bool = False):
        cell = sheet.cell(row, column, value)
        cell.data_type = "s"  # text from the input files is never a formula
        if bold:
            cell.font = Font(bold=True)
        return cell

    text(1, 1, "Payment certificate (worksheet for the certifying engineer)", True)
    text(2, 1, " · ".join(p for p in (contract.title or project.root.name, contract.contract_no and f"Contract {contract.contract_no}") if p))
    text(3, 1, f"Bill {bill.bill_no or '-'} · work up to {bill.period_to} · amounts in {contract.currency}")
    headings = ["Item", "Description", "Unit", "BOQ qty", "Rate", "Certified before", "Claimed to date", "Verified",
                "Certified to date", "This bill", "Amount this bill", "Amount claimed", "Remarks"]
    for column, heading in enumerate(headings, start=1):
        cell = text(5, column, heading, True)
        cell.fill, cell.alignment = HEAD, Alignment(wrap_text=True, vertical="top")
    row = 5
    for item in result.items:
        row += 1
        text(row, 1, item.code)
        text(row, 2, item.description).alignment = Alignment(wrap_text=True, vertical="top")
        text(row, 3, item.unit)
        for column, value in ((4, item.boq_qty), (5, item.rate), (6, item.previous), (7, item.claimed_cumulative),
                              (8, item.verified), (9, item.certified_cumulative), (10, item.certified_this), (12, item.claimed_amount)):
            sheet.cell(row, column, float(value))
        sheet.cell(row, 11, f"=ROUND(J{row}*E{row},2)")
        text(row, 13, "; ".join(item.reasons)).alignment = Alignment(wrap_text=True, vertical="top")
        for column in (5, 11, 12):
            sheet.cell(row, column).number_format = "#,##0.00"
    last = row

    def line(label: str, value, bold: bool = False) -> str:
        nonlocal row
        row += 1
        text(row, 10, label, bold)
        cell = sheet.cell(row, 11, value)
        cell.number_format = "#,##0.00"
        if bold:
            cell.font = Font(bold=True)
        return f"K{row}"

    work = line("Certifiable at BOQ rates", f"=SUM(K6:K{last})" if last > 5 else 0, True)
    sheet.cell(row, 12, f"=SUM(L6:L{last})" if last > 5 else 0).number_format = "#,##0.00"
    if contract.tender_pct:
        side = "above" if contract.tender_pct > 0 else "below"
        adjust = line(f"Tender percentage {abs(contract.tender_pct)}% {side}", f"=ROUND({work}*{contract.tender_pct}/100,2)")
        work = line("Value of work this bill", f"={work}+{adjust}", True)
    plus, minus = [], []
    if contract.tax_pct:
        plus.append(line(f"Add tax {contract.tax_pct}%", f"=ROUND({work}*{contract.tax_pct}/100,2)"))
    minus.append(line("Less retention", float(result.retention)))
    minus.append(line("Less advance recovery", float(result.advance_recovery)))
    if result.ld_exposure:
        minus.append(line("Less delay damages", float(result.ld_deducted)))
    for name, pct, _ in result.deductions:
        minus.append(line(f"Less {name} {pct}%", f"=ROUND({work}*{pct}/100,2)"))
    line("Net payable", "=" + work + "".join(f"+{c}" for c in plus) + "".join(f"-{c}" for c in minus), True)
    errors = [i for i in result.issues if i.severity == "error"]
    if errors:
        row += 2
        text(row, 1, f"{len(errors)} error(s) to resolve before approving:", True)
        for issue in errors[:40]:
            row += 1
            text(row, 2, f"{issue.code}: {issue.message}" if issue.code else issue.message).alignment = Alignment(wrap_text=True)
    row += 3
    text(row, 1, "Prepared by:")
    text(row, 5, "Checked by:")
    text(row, 10, "Approved by:")
    for column, width in enumerate((10, 60, 8, 10, 11, 11, 11, 10, 11, 10, 16, 15, 40), start=1):
        sheet.column_dimensions[get_column_letter(column)].width = width
    sheet.freeze_panes = "C6"
    sheet.page_setup.orientation, sheet.page_setup.fitToWidth, sheet.page_setup.fitToHeight = "landscape", 1, 0
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def carry_forward(folder: Path) -> str:
    """The bill is approved: what it certified becomes "certified before" for the next one."""
    folder = Path(folder)
    result = certify(folder)
    if not result.project.claim:
        raise InputError("There is no contractor's bill to close")
    _not_in_a_workbook(folder, "certified_previous")
    if (folder / "certified_previous.xlsx").exists():
        raise InputError("This project keeps 'certified before' in its own spreadsheet. Update it there")
    bill = Folder(folder).json("bill.json")
    if bill is None:
        raise InputError("The bill's details are kept in a spreadsheet, so this cannot be done from the screen")
    number = str(result.project.bill.bill_no or "1")
    safe = "".join(c for c in number if c.isalnum())[:20] or "1"
    (sources(folder) / f"certificate-bill-{safe}.xlsx").write_bytes(certificate_book(result))
    rows = [[r.code, r.certified_cumulative, money(r.certified_cumulative * r.rate)]
            for r in result.items if r.in_boq and r.certified_cumulative]
    # Items certified earlier that this check did not list stay as they were.
    listed = {r.code for r in result.items}
    for code, (qty, amount) in (result.project.certified_previous or {}).items():
        if code not in listed:
            rows.append([code, qty, amount if amount is not None else ZERO])
    _set_aside(folder, "certified_previous.csv")
    with (folder / "certified_previous.csv").open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(["item", "qty certified", "amount certified"])
        writer.writerows([[("'" + c) if str(c).startswith(("=", "+", "@")) else c, q, a] for c, q, a in rows])
    _set_aside(folder, "claim.csv")
    _set_aside(folder, "claim.xlsx")
    bill["ld_deducted_previously"] = str(result.project.bill.ld_deducted_previously + result.ld_deducted)
    bill["bill_no"] = str(int(number) + 1) if number.isdigit() else ""
    bill["period_from"] = (result.project.bill.period_to + timedelta(days=1)).isoformat()
    bill.pop("period_to", None)
    (folder / "bill.json").write_text(json.dumps(bill, indent=2, default=_plain_json), encoding="utf-8")
    return (f"Bill {number} closed. Its certified quantities are now 'certified before'. "
            "For the next bill: load it, update the measurements and give the new date.")
