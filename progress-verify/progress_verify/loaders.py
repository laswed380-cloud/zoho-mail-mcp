"""Read a project folder. Tables may be .xlsx or .csv; headers are matched by common names."""

from __future__ import annotations

import csv
import json
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .model import (
    Bill,
    BoqItem,
    CheckRecord,
    ClaimLine,
    Contract,
    Measurement,
    Milestone,
    Project,
    Sop,
    SopStep,
    ZERO,
)


class InputError(Exception):
    """A problem in the input files, worded for the person who prepared them."""


BOQ_COLUMNS = {
    "code": ["item", "item no", "item code", "boq item", "boq item no", "s no", "sl no", "sr no", "code"],
    "description": ["description", "description of item", "description of work", "item description", "particulars"],
    "unit": ["unit", "uom"],
    "qty": ["quantity", "qty", "boq qty", "boq quantity", "contract qty", "contract quantity"],
    "rate": ["rate", "unit rate", "unit price", "price"],
    "amount": ["amount", "total", "total amount", "value"],
    "sop": ["sop", "sop ref"],
}
CLAIM_COLUMNS = {
    "code": BOQ_COLUMNS["code"],
    "unit": BOQ_COLUMNS["unit"],
    "qty_previous": ["qty previous", "previous qty", "previous quantity", "upto previous bill", "previous"],
    "qty_this": ["qty this", "qty this bill", "this bill qty", "this bill", "current qty", "this period"],
    "qty_cumulative": ["qty cumulative", "cumulative qty", "cumulative", "upto date qty", "up to date qty", "upto date", "up to date"],
    "rate": BOQ_COLUMNS["rate"],
    "amount_this": ["amount this", "amount this bill", "this bill amount", "current amount"],
}
MEASUREMENT_COLUMNS = {
    "code": BOQ_COLUMNS["code"],
    "location": ["location", "area", "block", "where"],
    "qty": ["quantity", "qty", "measured qty", "completed qty"],
    "date": ["date", "measured on"],
    "source": ["source", "method"],
    "confirmed": ["confirmed", "checked"],
    "photos": ["photos", "photo"],
    "note": ["note", "remarks"],
}
CHECK_COLUMNS = {
    "code": BOQ_COLUMNS["code"],
    "location": MEASUREMENT_COLUMNS["location"],
    "step": ["step", "check", "checkpoint"],
    "date": ["date", "checked on"],
    "result": ["result", "status"],
    "by": ["by", "checked by", "inspector"],
    "photos": MEASUREMENT_COLUMNS["photos"],
    "note": MEASUREMENT_COLUMNS["note"],
}
PREVIOUS_COLUMNS = {
    "code": BOQ_COLUMNS["code"],
    "qty": ["qty certified", "certified qty", "quantity", "qty"],
    "amount": ["amount certified", "certified amount", "amount"],
}


_WORD = r"(?<![A-Za-z])(?:{})(?![A-Za-z])"  # "AED1200" counts, "Rst" does not
CURRENCY_MARKS = {
    "INR": "₹|" + _WORD.format(r"INR|Rs\.?"),
    "USD": r"\$|" + _WORD.format("USD"),
    "EUR": "€|" + _WORD.format("EUR"),
    "GBP": "£|" + _WORD.format("GBP"),
    **{code: _WORD.format(code) for code in ("SAR", "AED", "QAR", "OMR", "KWD", "BHD")},
}
DOLLAR_CURRENCIES = {"USD", "AUD", "CAD", "SGD", "NZD", "HKD"}


def currency_marks(text: str) -> set[str]:
    return {code for code, pattern in CURRENCY_MARKS.items() if re.search(pattern, text, re.IGNORECASE)}


def _foreign(marks: set[str], currency: str) -> list[str]:
    return sorted(m for m in marks if m != currency and not (m == "USD" and currency in DOLLAR_CURRENCIES))


def _format_marks(number_format: str) -> set[str]:
    """Currencies named in an Excel number format such as '[$₹-4009]#,##0' or '"$"#,##0'."""
    inside = re.findall(r"\[\$([^\-\]]*)", number_format or "")
    outside = re.sub(r"\[[^\]]*\]", "", number_format or "")
    return currency_marks(" ".join([*inside, outside]))


def _check_currency(path: Path, rows: list, columns: list[int], currency: str, warnings: list[str] | None) -> None:
    """A price in another currency would otherwise be read as the contract's currency."""
    excel = path.suffix != ".csv"
    formatted: set[str] = set()
    for number, row in rows:
        for col in columns:
            if col >= len(row):
                continue
            value = row[col].value if excel else row[col]
            if isinstance(value, str) and _foreign(currency_marks(value), currency):
                raise InputError(f"{path.name} row {number}: '{value.strip()}' is not in the contract currency ({currency})")
            if excel:
                formatted.update(_foreign(_format_marks(row[col].number_format), currency))
    if formatted and warnings is not None:
        warnings.append(f"{path.name}: cells are formatted as {', '.join(sorted(formatted))} but the contract currency is {currency}: check which is right")


def _norm_header(cell) -> str:
    text = re.sub(r"\(.*?\)", " ", str(cell or "").casefold())  # drop "(INR)" etc.
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text).split())


def _match_header(row, spec) -> dict[str, int]:
    found: dict[str, int] = {}
    names = [_norm_header(c) for c in row]
    for field_name, synonyms in spec.items():
        for synonym in synonyms:
            if synonym in names and names.index(synonym) not in found.values():
                found[field_name] = names.index(synonym)
                break
    return found


def _xlsx_value(cell, is_code: bool):
    value = cell.value
    # Item numbers typed as numbers: keep "1.10" distinct from "1.1".
    if is_code and isinstance(value, float):
        decimals = re.search(r"0\.(0+)", cell.number_format or "")
        if decimals:
            return f"{value:.{len(decimals.group(1))}f}"
        if value.is_integer():
            return str(int(value))
    return value


def _raw_sheets(path: Path):
    """Yield (sheet name, rows, unsaved) where each row is a list of cells.

    'unsaved' holds the (row, column) of formulas saved without a result, as
    files written by a program often are. They would otherwise look empty.
    """
    if path.suffix == ".csv":
        with path.open(newline="", encoding="utf-8-sig") as handle:
            yield path.name, [list(r) for r in csv.reader(handle)], set()
        return
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise InputError(f"{path.name}: reading Excel files needs 'pip install openpyxl'") from exc
    book = load_workbook(path, data_only=True)
    source = load_workbook(path, data_only=False)
    for sheet in book.worksheets:
        rows = list(sheet.iter_rows())
        unsaved = set()
        for values, formulas in zip(rows, source[sheet.title].iter_rows()):
            for value, formula in zip(values, formulas):
                # A formula whose saved result is empty text reads as None with data_type "str".
                if formula.data_type == "f" and value.value is None and value.data_type != "str":
                    unsaved.add((value.row, value.column))
        yield sheet.title, rows, unsaved


def read_table(
    path: Path, spec: dict, required: list[str], money: tuple[str, ...] = (),
    currency: str | None = None, warnings: list[str] | None = None,
) -> list[tuple[int, dict]]:
    for _sheet, rows, unsaved in _raw_sheets(path):
        excel = path.suffix != ".csv"
        for head_index, row in enumerate(rows[:30]):
            values = [c.value for c in row] if excel else row
            columns = _match_header(values, spec)
            if not all(name in columns for name in required):
                continue
            if currency:
                numbered = list(enumerate(rows[head_index:], start=head_index + 1))
                _check_currency(path, numbered, [columns[n] for n in money if n in columns], currency, warnings)
            records = []
            for offset, data in enumerate(rows[head_index + 1 :], start=head_index + 2):
                record = {}
                for name, col in columns.items():
                    if name not in ("description", "note") and (offset, col + 1) in unsaved:
                        raise InputError(
                            f"{path.name} row {offset}: the {name} cell is a formula with no saved result. "
                            "Open the file in Excel, save it and run again"
                        )
                    cell = data[col] if col < len(data) else None
                    if excel:
                        value = _xlsx_value(cell, name == "code") if cell is not None else None
                    else:
                        value = cell
                    if isinstance(value, str):
                        value = value.strip()
                    record[name] = None if value == "" else value
                if any(v is not None for v in record.values()):
                    records.append((offset, record))
            return records
    wanted = ", ".join(f"{n} (e.g. '{spec[n][0]}')" for n in required)
    raise InputError(f"{path.name}: no header row with the columns: {wanted}")


def to_decimal(value, where: str) -> Decimal | None:
    if value is None:
        return None
    text = str(value)
    for pattern in CURRENCY_MARKS.values():
        text = re.sub(pattern, "", text, flags=re.IGNORECASE)
    text = re.sub(r"[,\s]|/-$", "", text)
    if text in ("", "-"):
        return None
    try:
        number = Decimal(text)
    except InvalidOperation as exc:
        raise InputError(f"{where}: '{value}' is not a number") from exc
    if not number.is_finite():
        raise InputError(f"{where}: '{value}' is not a number")
    return number


def to_date(value, where: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    for pattern in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            pass
    raise InputError(f"{where}: '{value}' is not a date (use YYYY-MM-DD or DD/MM/YYYY)")


def to_bool(value) -> bool:
    return str(value or "").strip().casefold() in ("yes", "y", "true", "1", "confirmed")


def _photos(value) -> list[str]:
    return [p.strip() for p in str(value or "").split(";") if p.strip()]


def _find(root: Path, stem: str, required: bool) -> Path | None:
    hits = [root / f"{stem}{ext}" for ext in (".xlsx", ".csv") if (root / f"{stem}{ext}").exists()]
    if len(hits) > 1:
        raise InputError(f"Both {stem}.xlsx and {stem}.csv are present; keep only one")
    if not hits and required:
        raise InputError(f"Missing {stem}.xlsx or {stem}.csv in {root}")
    return hits[0] if hits else None


def _json(root: Path, name: str, required: bool) -> dict:
    path = root / name
    if not path.exists():
        if required:
            raise InputError(f"Missing {name} in {root}")
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"), parse_float=Decimal)
    except json.JSONDecodeError as exc:
        raise InputError(f"{name}: not valid JSON ({exc})") from exc


def load_contract(data: dict) -> Contract:
    contract = Contract()
    site = data.get("site") or {}
    known = {
        "contract_no", "title", "currency", "value", "start_date", "completion_date",
        "retention_pct", "retention_cap_pct", "advance_paid", "advance_recovery_pct",
        "variation_tolerance_pct", "ld_pct_per_week", "ld_cap_pct", "deduct_ld",
        "apply_recoveries", "milestones", "site", "evidence",
    }
    evidence = data.get("evidence") or {}
    unknown = sorted(set(data) - known) + sorted(
        f"evidence.{k}" for k in set(evidence) - {"ai_counts_without_confirmation", "hold_on_photo_errors", "max_photo_age_days"}
    )
    if unknown:  # a misspelt term would otherwise be ignored silently
        raise InputError(f"contract.json: unknown field(s): {', '.join(unknown)}")
    for name in ("contract_no", "title", "currency"):
        if name in data:
            setattr(contract, name, str(data[name]))
    for name in ("value", "retention_pct", "retention_cap_pct", "advance_paid", "advance_recovery_pct",
                 "variation_tolerance_pct", "ld_pct_per_week", "ld_cap_pct"):
        if data.get(name) is not None:
            setattr(contract, name, to_decimal(data[name], f"contract.json {name}"))
    for name in ("start_date", "completion_date"):
        if data.get(name):
            setattr(contract, name, to_date(data[name], f"contract.json {name}"))
    contract.deduct_ld = bool(data.get("deduct_ld", False))
    contract.apply_recoveries = bool(data.get("apply_recoveries", False))
    for index, item in enumerate(data.get("milestones") or [], start=1):
        where = f"contract.json milestone {index}"
        if "due" not in item:
            raise InputError(f"{where}: missing 'due' date")
        contract.milestones.append(Milestone(
            name=str(item.get("name") or f"Milestone {index}"),
            due=to_date(item["due"], where),
            items=[str(c) for c in item.get("items") or []],
            required_pct=to_decimal(item.get("required_pct", 100), where),
        ))
    if site:
        contract.site_lat = float(site["lat"])
        contract.site_lon = float(site["lon"])
        contract.site_radius_m = float(site.get("radius_m", contract.site_radius_m))
    contract.ai_counts_without_confirmation = bool(evidence.get("ai_counts_without_confirmation", False))
    contract.hold_on_photo_errors = bool(evidence.get("hold_on_photo_errors", False))
    contract.max_photo_age_days = int(evidence.get("max_photo_age_days", contract.max_photo_age_days))
    return contract


def load_boq(path: Path, currency: str | None = None, warnings: list[str] | None = None) -> dict[str, BoqItem]:
    boq: dict[str, BoqItem] = {}
    for row, rec in read_table(path, BOQ_COLUMNS, ["code", "description", "qty", "rate"], ("rate", "amount"), currency, warnings):
        where = f"{path.name} row {row}"
        if rec.get("qty") is None and rec.get("rate") is None:
            continue  # section heading or note
        if rec.get("code") is None:
            if str(rec.get("description") or "").casefold().startswith(("total", "sub total", "subtotal", "grand total")):
                continue
            if rec.get("qty") is None:
                continue
            raise InputError(f"{where}: a priced line has no item number")
        code = str(rec["code"])
        if code in boq:
            raise InputError(f"{where}: item '{code}' appears twice in the BOQ")
        qty, rate = to_decimal(rec.get("qty"), where), to_decimal(rec.get("rate"), where)
        if qty is None or rate is None:
            raise InputError(f"{where}: item '{code}' needs both quantity and rate")
        boq[code] = BoqItem(
            code=code,
            description=str(rec.get("description") or ""),
            unit=str(rec.get("unit") or ""),
            qty=qty,
            rate=rate,
            amount_stated=to_decimal(rec.get("amount"), where),
            sop=str(rec["sop"]) if rec.get("sop") else None,
        )
    if not boq:
        raise InputError(f"{path.name}: no BOQ items found")
    return boq


def load_claim(path: Path, currency: str | None = None, warnings: list[str] | None = None) -> list[ClaimLine]:
    lines = []
    for row, rec in read_table(path, CLAIM_COLUMNS, ["code"], ("rate", "amount_this"), currency, warnings):
        where = f"{path.name} row {row}"
        numbers = {n: to_decimal(rec.get(n), where) for n in
                   ("qty_previous", "qty_this", "qty_cumulative", "rate", "amount_this")}
        if numbers["qty_this"] is None and numbers["qty_cumulative"] is None:
            continue  # heading, total or an item not claimed
        if rec.get("code") is None:
            raise InputError(f"{where}: a claimed quantity has no item number")
        lines.append(ClaimLine(code=str(rec["code"]), row=row, unit=str(rec.get("unit") or ""), **numbers))
    if not lines:
        raise InputError(f"{path.name}: no claimed quantities found")
    return lines


def load_measurements(path: Path) -> list[Measurement]:
    out = []
    for row, rec in read_table(path, MEASUREMENT_COLUMNS, ["code", "location", "qty", "date"]):
        where = f"{path.name} row {row}"
        if rec.get("code") is None or rec.get("location") is None:
            raise InputError(f"{where}: item and location are required")
        qty = to_decimal(rec.get("qty"), where)
        if qty is None or qty < 0:
            raise InputError(f"{where}: quantity must be zero or more")
        source = str(rec.get("source") or "site").casefold()
        if source not in ("site", "survey", "drone", "ai"):
            raise InputError(f"{where}: source must be site, survey, drone or ai, not '{source}'")
        out.append(Measurement(
            code=str(rec["code"]), location=str(rec["location"]), qty=qty,
            date=to_date(rec.get("date"), where), source=source,
            confirmed=to_bool(rec.get("confirmed")), photos=_photos(rec.get("photos")),
            note=str(rec.get("note") or ""), row=row,
        ))
    return out


def load_checks(path: Path) -> list[CheckRecord]:
    out = []
    for row, rec in read_table(path, CHECK_COLUMNS, ["code", "location", "step", "date", "result"]):
        where = f"{path.name} row {row}"
        if not all(rec.get(n) is not None for n in ("code", "location", "step")):
            raise InputError(f"{where}: item, location and step are required")
        result = str(rec.get("result") or "").casefold()
        result = {"passed": "pass", "ok": "pass", "failed": "fail", "waive": "waived"}.get(result, result)
        if result not in ("pass", "fail", "waived"):
            raise InputError(f"{where}: result must be pass, fail or waived")
        out.append(CheckRecord(
            code=str(rec["code"]), location=str(rec["location"]), step=str(rec["step"]),
            date=to_date(rec.get("date"), where), result=result, by=str(rec.get("by") or ""),
            photos=_photos(rec.get("photos")), note=str(rec.get("note") or ""), row=row,
        ))
    return out


def load_sops(data: dict) -> dict[str, Sop]:
    sops = {}
    for sop_key, body in (data.get("sops") or {}).items():
        steps = []
        for item in body.get("steps") or []:
            if "id" not in item:
                raise InputError(f"sops.json '{sop_key}': every step needs an 'id'")
            steps.append(SopStep(
                id=str(item["id"]),
                name=str(item.get("name") or item["id"]),
                after=[str(a) for a in item.get("after") or []],
                min_days_after={str(k): int(v) for k, v in (item.get("min_days_after") or {}).items()},
                photo_required=bool(item.get("photo_required", False)),
                blocking=bool(item.get("blocking", True)),
                required=bool(item.get("required", True)),
            ))
        ids = {s.id for s in steps}
        for step in steps:
            missing = [a for a in [*step.after, *step.min_days_after] if a not in ids]
            if missing:
                raise InputError(f"sops.json '{sop_key}' step '{step.id}': unknown step(s) {', '.join(missing)}")
        sops[str(sop_key)] = Sop(
            key=str(sop_key), name=str(body.get("name") or sop_key), steps=steps,
            items=[str(c) for c in body.get("items") or []],
        )
    return sops


def load_previous(
    path: Path, currency: str | None = None, warnings: list[str] | None = None
) -> dict[str, tuple[Decimal, Decimal | None]]:
    out = {}
    for row, rec in read_table(path, PREVIOUS_COLUMNS, ["code", "qty"], ("amount",), currency, warnings):
        where = f"{path.name} row {row}"
        if rec.get("code") is None:
            continue
        code = str(rec["code"])
        if code in out:
            raise InputError(f"{where}: item '{code}' appears twice")
        out[code] = (to_decimal(rec.get("qty"), where) or ZERO, to_decimal(rec.get("amount"), where))
    return out


def _link_sops(project: Project) -> None:
    """An item gets its SOP from the BOQ's SOP column or from the SOP's own item list."""
    for sop in project.sops.values():
        for code in sop.items:
            item = project.boq.get(code)
            if item is None:
                raise InputError(f"sops.json '{sop.key}': item '{code}' is not in the BOQ")
            if item.sop and item.sop != sop.key:
                raise InputError(f"BOQ item '{code}' has two SOPs: '{item.sop}' and '{sop.key}'")
            item.sop = sop.key
    for item in project.boq.values():
        if item.sop and item.sop not in project.sops:
            raise InputError(f"BOQ item '{item.code}' refers to SOP '{item.sop}', which is not in sops.json")


def load_project(folder: str | Path) -> Project:
    root = Path(folder).resolve()
    if not root.is_dir():
        raise InputError(f"{folder} is not a folder")
    contract = load_contract(_json(root, "contract.json", required=True))
    bill_data = _json(root, "bill.json", required=True)
    if "period_to" not in bill_data:
        raise InputError("bill.json: missing 'period_to' date")
    bill = Bill(
        bill_no=str(bill_data.get("bill_no") or ""),
        period_to=to_date(bill_data["period_to"], "bill.json period_to"),
        period_from=to_date(bill_data["period_from"], "bill.json period_from") if bill_data.get("period_from") else None,
        ld_deducted_previously=to_decimal(bill_data.get("ld_deducted_previously"), "bill.json") or ZERO,
    )
    currency = next(iter(currency_marks(contract.currency)), contract.currency.strip().upper())
    warnings: list[str] = []
    project = Project(
        root=root,
        contract=contract,
        boq=load_boq(_find(root, "boq", True), currency, warnings),
        bill=bill,
        claim=load_claim(_find(root, "claim", True), currency, warnings),
        sops=load_sops(_json(root, "sops.json", required=False)),
        input_warnings=warnings,
    )
    _link_sops(project)
    for milestone in contract.milestones:
        if unknown := [c for c in milestone.items if c not in project.boq]:
            raise InputError(f"contract.json milestone '{milestone.name}': item(s) not in the BOQ: {', '.join(unknown)}")
    if path := _find(root, "measurements", False):
        project.measurements = load_measurements(path)
    if path := _find(root, "checks", False):
        project.checks = load_checks(path)
    if path := _find(root, "certified_previous", False):
        project.certified_previous = load_previous(path, currency, warnings)
    return project
