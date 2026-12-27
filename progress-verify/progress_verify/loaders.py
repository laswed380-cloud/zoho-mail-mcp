"""Read a project folder.

Each table may be its own .xlsx or .csv file, or a sheet of one project workbook
(see templates.py). Headers are matched by common names."""

from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .model import (
    Bill,
    BoqItem,
    CheckRecord,
    ClaimLine,
    Contract,
    Defect,
    Delivery,
    InvoiceLine,
    LabLimit,
    LabResult,
    Measurement,
    Milestone,
    Norm,
    OrderLine,
    PlanLine,
    Procurement,
    Project,
    Reading,
    Sop,
    SopStep,
    Spec,
    StockCount,
    ZERO,
)


class InputError(Exception):
    """A problem in the input files, worded for the person who prepared them."""


SERIALS = ["s no", "sl no", "sr no", "sno", "slno", "srno", "sn"]
CODE = ["item", "item no", "item number", "item code", "boq item", "boq item no", *SERIALS, "code"]
DESCRIPTIONS = ["description", "description of item", "description of items", "description of work", "item description",
                "particulars", "work description"]
UNIT = ["unit", "uom"]
QTY = ["quantity", "qty"]
RATE = ["rate", "unit rate", "unit price", "price"]
LOCATION = ["location", "area", "block", "where"]
PHOTOS = ["photos", "photo"]
PO = ["po", "po no", "po number", "purchase order", "order", "order no"]
SUPPLIER = ["supplier", "vendor", "supplier name"]
MATERIAL = ["material code", "material", "item code", "item", "description"]
DELIVERY_REF = ["delivery note", "delivery note no", "dn no", "grn", "grn no", "challan", "challan no", "ref"]
ATTRIBUTE = ["attribute", "property", "what"]

BOQ_COLUMNS = {
    "code": CODE,
    "description": DESCRIPTIONS,
    "unit": UNIT,
    "qty": [*QTY, "boq qty", "boq quantity", "contract qty", "contract quantity"],
    "rate": RATE,
    "amount": ["amount", "total", "total amount", "value"],
    "sop": ["sop", "sop ref"],
}
CLAIM_COLUMNS = {
    "code": CODE,
    "description": DESCRIPTIONS,
    "unit": UNIT,
    "qty_previous": ["qty previous", "previous qty", "previous quantity", "upto previous bill", "up to previous bill", "previous"],
    "qty_this": ["qty this", "qty this bill", "this bill qty", "this bill", "current qty", "this period",
                 "qty since last bill", "since last bill", "since previous bill"],
    "qty_cumulative": ["qty cumulative", "cumulative qty", "cumulative", "upto date qty", "up to date qty", "upto date", "up to date",
                       "qty upto date", "qty up to date", "qty to date", "total qty to date"],
    "rate": RATE,
    "amount_this": ["amount this", "amount this bill", "this bill amount", "current amount"],
}
MEASUREMENT_COLUMNS = {
    "code": CODE,
    "location": LOCATION,
    "qty": [*QTY, "measured qty", "completed qty", "total done to date"],
    "date": ["date", "measured on"],
    "source": ["source", "method"],
    "confirmed": ["confirmed", "checked"],
    "photos": PHOTOS,
    "note": ["note", "remarks"],
}
CHECK_COLUMNS = {
    "code": CODE,
    "location": LOCATION,
    "step": ["step", "check", "checkpoint"],
    "date": ["date", "checked on"],
    "result": ["result", "status"],
    "by": ["by", "checked by", "inspector"],
    "photos": PHOTOS,
    "note": ["note", "remarks"],
}
PREVIOUS_COLUMNS = {
    "code": CODE,
    "qty": ["qty certified", "certified qty", *QTY],
    "amount": ["amount certified", "certified amount", "amount"],
}
SOP_COLUMNS = {
    "sop": ["sop"],
    "sop_name": ["sop name"],
    "id": ["step", "step id"],
    "name": ["step name", "name"],
    "after": ["after"],
    "min_days": ["min days after", "days after"],
    "photo_required": ["photo required"],
    "blocking": ["blocking", "holds payment"],
    "required": ["required"],
    "items": ["items", "boq items"],
}
MILESTONE_COLUMNS = {
    "name": ["name", "milestone"],
    "due": ["due", "due date"],
    "items": ["items", "boq items"],
    "required_pct": ["required", "required pct", "required percent"],
}
DEDUCTION_COLUMNS = {"name": ["name", "deduction"], "pct": ["percent", "pct", "rate"]}
TEST_COLUMNS = {
    "code": CODE,
    "location": LOCATION,
    "test": ["test", "test name"],
    "date": ["date", "tested on"],
    "value": ["value", "result", "reading"],
    "batch": ["batch", "set", "sample set"],
    "report": ["report", "report no", "lab report"],
    "photos": PHOTOS,
}
LIMIT_COLUMNS = {
    "test": ["test", "test name"],
    "items": ["items", "item", "boq items"],
    "min_each": ["min each", "minimum each", "min"],
    "max_each": ["max each", "maximum each", "max"],
    "min_mean": ["min average", "minimum average", "min mean"],
    "samples": ["samples", "samples required", "min samples"],
    "hold_if_failed": ["hold if failed"],
    "hold_if_missing": ["hold if missing"],
}
DEFECT_COLUMNS = {
    "ref": ["ref", "ncr", "ncr no", "defect no", "no"],
    "code": CODE,
    "location": LOCATION,
    "description": ["description", "defect", "observation"],
    "raised": ["raised", "raised on", "date"],
    "severity": ["severity"],
    "closed": ["closed", "closed on"],
    "closed_by": ["closed by"],
    "hold": ["hold payment", "hold"],
    "photos": PHOTOS,
    "closure_photos": ["closure photos", "closure photo", "after photos"],
}
PLAN_COLUMNS = {"code": CODE, "start": ["start", "planned start"], "finish": ["finish", "planned finish", "end"]}
ORDER_COLUMNS = {
    "po": PO,
    "date": ["date", "po date", "order date"],
    "supplier": SUPPLIER,
    "material": MATERIAL,
    "unit": UNIT,
    "qty": [*QTY, "ordered qty"],
    "rate": RATE,
    "due": ["due", "due date", "delivery date", "deliver by"],
}
DELIVERY_COLUMNS = {
    "ref": DELIVERY_REF,
    "date": ["date", "received on"],
    "po": PO,
    "supplier": SUPPLIER,
    "material": MATERIAL,
    "unit": UNIT,
    "qty": [*QTY, "received qty", "quantity received"],
    "rejected": ["rejected", "rejected qty", "damaged"],
    "received_by": ["received by"],
    "photos": PHOTOS,
}
INVOICE_COLUMNS = {
    "invoice": ["invoice", "invoice no", "invoice number", "bill no"],
    "date": ["date", "invoice date"],
    "supplier": SUPPLIER,
    "po": PO,
    "material": MATERIAL,
    "unit": UNIT,
    "qty": [*QTY, "billed qty"],
    "rate": RATE,
    "amount": ["amount", "total", "value"],
    "paid": ["paid", "already paid"],
}
SPEC_COLUMNS = {"material": MATERIAL, "attribute": ATTRIBUTE, "required": ["required", "required value", "specification"]}
LABEL_COLUMNS = {
    "ref": DELIVERY_REF,
    "material": MATERIAL,
    "attribute": ATTRIBUTE,
    "observed": ["observed", "observed value", "label says", "reading"],
    "photo": PHOTOS,
    "read_by": ["read by", "checked by"],
    "confirmed": ["confirmed", "checked"],
}
NORM_COLUMNS = {
    "code": CODE,
    "material": ["material", "material code"],
    "per_unit": ["per unit", "quantity per unit", "norm"],
    "wastage": ["wastage", "wastage allowed", "wastage pct"],
    "unit": ["material unit", "unit"],
}
STOCK_COLUMNS = {
    "material": ["material", "material code", "item code", "item"],
    "qty": [*QTY, "in stock", "stock"],
    "date": ["date", "counted on"],
}

# Table name -> the sheet titles that hold it in a project workbook.
SHEET_NAMES = {
    "contract": ["contract", "contract terms"],
    "bill": ["bill", "bill details"],
    "boq": ["boq"],
    "claim": ["claim", "contractor claim"],
    "measurements": ["measurements", "measurement"],
    "checks": ["checks", "inspections"],
    "sops": ["sops", "sop"],
    "milestones": ["milestones"],
    "deductions": ["deductions"],
    "certified_previous": ["certified previous", "certified before"],
    "tests": ["tests", "test results"],
    "test_limits": ["test limits"],
    "defects": ["defects", "ncr", "ncrs"],
    "plan": ["plan", "programme"],
    "orders": ["orders", "purchase orders"],
    "deliveries": ["deliveries", "goods received"],
    "invoices": ["invoices"],
    "specifications": ["specifications", "specs"],
    "labels": ["labels", "label readings"],
    "norms": ["norms", "consumption"],
    "stock": ["stock", "stock count"],
}

# Contract terms as field -> the names accepted in a Contract sheet.
CONTRACT_FIELDS = {
    "contract_no": ["contract no", "contract number"],
    "title": ["title", "project", "project name"],
    "currency": ["currency"],
    "value": ["value", "contract value"],
    "start_date": ["start date"],
    "completion_date": ["completion date", "end date"],
    "extension_days": ["extension days", "eot days"],
    "retention_pct": ["retention pct", "retention"],
    "retention_cap_pct": ["retention cap pct", "retention cap"],
    "advance_paid": ["advance paid", "advance"],
    "advance_recovery_pct": ["advance recovery pct", "advance recovery"],
    "variation_tolerance_pct": ["variation tolerance pct", "variation tolerance", "variation allowed"],
    "ld_pct_per_week": ["ld pct per week", "ld per week", "delay damages per week"],
    "ld_cap_pct": ["ld cap pct", "ld cap", "delay damages cap"],
    "deduct_ld": ["deduct ld", "deduct delay damages"],
    "apply_recoveries": ["apply recoveries"],
    "tax_pct": ["tax pct", "tax", "gst"],
    "tender_pct": ["tender pct", "tender percentage", "percentage above below", "percentage above or below"],
    "defect_days": ["defect days", "days to close a defect"],
    "site_lat": ["site lat", "site latitude"],
    "site_lon": ["site lon", "site longitude"],
    "site_radius_m": ["site radius m", "site radius"],
    "ai_counts_without_confirmation": ["ai counts without confirmation"],
    "hold_on_photo_errors": ["hold on photo errors"],
    "max_photo_age_days": ["max photo age days"],
    "rate_tolerance_pct": ["rate tolerance pct", "rate tolerance"],
    "over_delivery_pct": ["over delivery pct", "over delivery", "over delivery allowed"],
    "delivery_photo_required": ["delivery photo required"],
}
BILL_FIELDS = {
    "bill_no": ["bill no", "bill number"],
    "period_to": ["period to", "work up to"],
    "period_from": ["period from", "work from"],
    "ld_deducted_previously": ["ld deducted previously", "delay damages deducted before"],
}
PERCENT_FIELDS = (
    "retention_pct", "retention_cap_pct", "advance_recovery_pct", "variation_tolerance_pct",
    "ld_pct_per_week", "ld_cap_pct", "tax_pct", "rate_tolerance_pct", "over_delivery_pct",
)
EVIDENCE_FIELDS = ("ai_counts_without_confirmation", "hold_on_photo_errors", "max_photo_age_days")
SITE_FIELDS = {"site_lat": "lat", "site_lon": "lon", "site_radius_m": "radius_m"}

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


def contract_currency(contract: Contract) -> str:
    return next(iter(currency_marks(contract.currency)), contract.currency.strip().upper())


def _foreign(marks: set[str], currency: str) -> list[str]:
    return sorted(m for m in marks if m != currency and not (m == "USD" and currency in DOLLAR_CURRENCIES))


def _format_marks(number_format: str) -> set[str]:
    """Currencies named in an Excel number format such as '[$₹-4009]#,##0' or '"$"#,##0'."""
    inside = re.findall(r"\[\$([^\-\]]*)", number_format or "")
    outside = re.sub(r"\[[^\]]*\]", "", number_format or "")
    return currency_marks(" ".join([*inside, outside]))


def _norm_header(cell) -> str:
    text = re.sub(r"\(.*?\)", " ", str(cell or "").casefold())  # drop "(INR)" etc.
    text = " ".join(re.sub(r"[^a-z0-9]+", " ", text).split())
    return re.sub(r"(?<=[a-z]) (?:in )?(?:rs|inr|rupees|usd|aed|sar|eur|gbp)$", "", text)  # "Rate in Rs."


def _match_header(row, spec) -> dict[str, int]:
    found: dict[str, int] = {}
    names = [_norm_header(c) for c in row]
    # "S.No | Item | Unit ...": there "Item" is the description and the serial number names the line.
    if spec.get("code") is CODE and "item" in names and set(SERIALS) & set(names) and not set(DESCRIPTIONS) & set(names):
        spec = {**spec, "code": SERIALS, **({"description": ["item"]} if "description" in spec else {})}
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


def _percent_value(cell, value):
    """Excel keeps a typed 5% as 0.05; "5%" as text means 5."""
    if isinstance(value, str):
        return value.rstrip().removesuffix("%")
    number_format = getattr(cell, "number_format", "") or ""
    if "%" in number_format and isinstance(value, (int, float)):
        return Decimal(str(value)) * 100
    return value


def _raw_sheets(path: Path):
    """Yield (sheet name, rows, unsaved) where each row is a list of cells.

    'unsaved' holds the (row, column) of formulas saved without a result, as
    files written by a program often are. They would otherwise look empty.
    """
    if path.suffix.casefold() == ".csv":
        data = path.read_bytes()
        encodings = ["utf-16"] if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ["utf-8-sig", "cp1252"]
        for encoding in encodings:  # Excel on Windows saves plain CSV in the local code page
            try:
                text = data.decode(encoding)
            except UnicodeDecodeError:
                continue
            yield path.name, [list(r) for r in csv.reader(io.StringIO(text, newline=""))], set()
            return
        raise InputError(f"{path.name}: the text encoding is not readable; save it as 'CSV UTF-8'")
    try:
        from openpyxl import load_workbook
        from openpyxl.utils.exceptions import InvalidFileException
    except ImportError as exc:
        raise InputError(f"{path.name}: reading Excel files needs 'pip install openpyxl'") from exc
    try:
        book = load_workbook(path, data_only=True)
        source = load_workbook(path, data_only=False)
    except (zipfile.BadZipFile, InvalidFileException, KeyError, OSError) as exc:
        raise InputError(f"{path.name}: not a readable .xlsx file (is it password protected or open in Excel?)") from exc
    for sheet in book.worksheets:
        rows = list(sheet.iter_rows())
        unsaved = set()
        for values, formulas in zip(rows, source[sheet.title].iter_rows()):
            for value, formula in zip(values, formulas):
                # A formula whose saved result is empty text reads as None with data_type "str".
                if formula.data_type == "f" and value.value is None and value.data_type != "str":
                    unsaved.add((value.row, value.column))
        yield sheet.title, rows, unsaved


class Source:
    """One table: a whole file, or one sheet of the project workbook."""

    def __init__(self, path: Path, sheet: str | None = None, sheets: list | None = None):
        self.path, self.sheet, self._sheets = path, sheet, sheets
        self.name = f"{path.name} [{sheet}]" if sheet else path.name
        self.excel = path.suffix.casefold() != ".csv"

    @property
    def sheets(self) -> list:
        if self._sheets is None:
            self._sheets = list(_raw_sheets(self.path))
        return self._sheets


def _sheet_table(title: str) -> str | None:
    name = _norm_header(title)
    return next((table for table, titles in SHEET_NAMES.items() if name in titles), None)


def _cells(source: Source, row) -> list:
    return [c.value for c in row] if source.excel else row


def _table_sheets(path: Path) -> int:
    """How many of a workbook's sheets are named after tables."""
    try:
        from openpyxl import load_workbook

        book = load_workbook(path, read_only=True)
    except Exception:  # an unreadable file is reported when its table is read
        return 0
    try:
        return len({_sheet_table(title) for title in book.sheetnames} - {None})
    finally:
        book.close()


class Folder:
    """The files of one project."""

    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        if not self.root.is_dir():
            raise InputError(f"{root} is not a folder")
        self.book_sheets: dict[str, Source] = {}
        self.book: Path | None = None
        books = []
        for path in sorted(self.root.glob("*.xlsx")):
            # A file named like a table is that table, unless it clearly holds several.
            if path.name.startswith("~$") or (path.stem.casefold() in SHEET_NAMES and _table_sheets(path) < 3):
                continue
            sheets = list(_raw_sheets(path))
            tables = {}
            for title, rows, unsaved in sheets:
                if table := _sheet_table(title):
                    if table in tables:
                        raise InputError(f"{path.name}: two sheets hold the {table} table")
                    tables[table] = Source(path, title, [(title, rows, unsaved)])
            if tables:
                books.append((path, tables))
        if len(books) > 1:
            raise InputError(f"More than one project workbook: {', '.join(p.name for p, _ in books)}. Keep only one")
        if books:
            self.book, self.book_sheets = books[0]

    def find(self, table: str, required: bool = False) -> Source | None:
        paths = [self.root / f"{table}{ext}" for ext in (".xlsx", ".csv")]
        hits = [Source(path) for path in paths if path.exists() and path != self.book]
        if sheet := self.book_sheets.get(table):
            _, rows, _ = sheet.sheets[0]
            filled = [r for r in rows if any(c.value not in (None, "") for c in r)]
            # A heading alone means the sheet of the blank template was not used.
            two_column = table in ("contract", "bill")
            used = any(len(r) > 1 and r[1].value not in (None, "") for r in filled[1:]) if two_column else len(filled) > 1
            if used:
                hits.append(sheet)
        if len(hits) > 1:
            raise InputError(f"The {table} table is given twice: {' and '.join(h.name for h in hits)}. Keep only one")
        if not hits and required:
            if (self.root / f"{table}.xls").exists():
                raise InputError(f"{table}.xls is the old Excel format: save it as .xlsx")
            raise InputError(f"Missing the {table} table: add {table}.xlsx, {table}.csv or a sheet in the project workbook")
        return hits[0] if hits else None

    def has(self, *tables: str) -> bool:
        return any(self.find(t) is not None for t in tables)

    def json(self, name: str) -> dict | None:
        path = self.root / name
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8-sig"), parse_float=Decimal)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise InputError(f"{name}: not valid JSON ({exc})") from exc


def read_table(
    source: Source, spec: dict, required: list[str], money: tuple[str, ...] = (),
    currency: str | None = None, warnings: list[str] | None = None, percent: tuple[str, ...] = (),
) -> list[tuple[int, dict]]:
    found: list[tuple[str, list]] = []  # sheet name, records
    for sheet, rows, unsaved in source.sheets:
        for head_index, row in enumerate(rows[:30]):
            columns = _match_header(_cells(source, row), spec)
            if not all(name in columns for name in required):
                continue
            if currency:
                numbered = list(enumerate(rows[head_index:], start=head_index + 1))
                _check_currency(source, numbered, [columns[n] for n in money if n in columns], currency, warnings)
            records = []
            for offset, data in enumerate(rows[head_index + 1 :], start=head_index + 2):
                record = {}
                for name, col in columns.items():
                    if name not in ("description", "note") and (offset, col + 1) in unsaved:
                        raise InputError(
                            f"{source.name} row {offset}: the {name} cell is a formula with no saved result. "
                            "Open the file in Excel, save it and run again"
                        )
                    cell = data[col] if col < len(data) else None
                    if source.excel:
                        value = _xlsx_value(cell, name in ("code", "items", "po", "ref", "invoice", "material")) if cell is not None else None
                    else:
                        value = cell
                    if isinstance(value, str):
                        value = value.strip()
                    if name in percent and value not in (None, ""):
                        value = _percent_value(cell, value)
                    record[name] = None if value == "" else value
                if any(v is not None for v in record.values()):
                    records.append((offset, record))
            found.append((sheet, records))
            break
    if not found:
        wanted = ", ".join(f"{n} (e.g. '{spec[n][0]}')" for n in required)
        raise InputError(f"{source.name}: no header row with the columns: {wanted}")
    # Reading one sheet and dropping the rest would lose items without a word.
    filled = [(sheet, records) for sheet, records in found
              if any(all(r.get(n) is not None for n in required) for _, r in records)]
    if len(filled) > 1:
        raise InputError(f"{source.name}: the table is on more than one sheet ({', '.join(s for s, _ in filled)}). "
                         "Put it all on one sheet and delete the others")
    return filled[0][1] if filled else found[0][1]


def _check_currency(source: Source, rows: list, columns: list[int], currency: str, warnings: list[str] | None) -> None:
    """A price in another currency would otherwise be read as the contract's currency."""
    formatted: set[str] = set()
    for number, row in rows:
        for col in columns:
            if col >= len(row):
                continue
            value = row[col].value if source.excel else row[col]
            if isinstance(value, str) and _foreign(currency_marks(value), currency):
                raise InputError(f"{source.name} row {number}: '{value.strip()}' is not in the contract currency ({currency})")
            if source.excel:
                formatted.update(_foreign(_format_marks(row[col].number_format), currency))
    if formatted and warnings is not None:
        warnings.append(f"{source.name}: cells are formatted as {', '.join(sorted(formatted))} but the contract currency is {currency}: check which is right")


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
    if abs(number) >= 10**13:  # no quantity or price is this large; sums would overflow
        raise InputError(f"{where}: '{value}' is too large to be a real quantity or amount")
    return number


def to_date(value, where: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    for pattern in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y-%m-%d %H:%M:%S", "%d-%b-%Y", "%d %b %Y",
                    "%d-%b-%y", "%d %b %y", "%d-%B-%Y", "%d %B %Y"):
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            pass
    raise InputError(f"{where}: '{value}' is not a date (use YYYY-MM-DD or DD/MM/YYYY)")


def to_bool(value) -> bool:
    return str(value or "").strip().casefold() in ("yes", "y", "true", "1", "confirmed")


def yes_no(value, where: str, default: bool = False) -> bool:
    """A setting: anything that is not clearly yes or no is refused."""
    if value is None or value == "":
        return default
    text = str(value).strip().casefold()
    if text in ("yes", "y", "true", "1"):
        return True
    if text in ("no", "n", "false", "0"):
        return False
    raise InputError(f"{where}: '{value}' must be yes or no")


def _percent(value, where: str) -> Decimal | None:
    number = to_decimal(value.rstrip().removesuffix("%") if isinstance(value, str) else value, where)
    if number is not None and not 0 <= number <= 100:
        raise InputError(f"{where}: {number} is not a percentage from 0 to 100")
    return number


def _whole(value, where: str) -> int:
    number = to_decimal(value, where)
    if number is None or number != int(number) or number < 0:
        raise InputError(f"{where}: '{value}' is not a whole number")
    return int(number)


def _list(value) -> list[str]:
    return [p.strip() for p in re.split(r"[;,]", str(value)) if p.strip()] if value is not None else []


def _photos(value) -> list[str]:
    return [p.strip() for p in str(value or "").split(";") if p.strip()]


def _text(value) -> str:
    return "" if value is None else str(value)


def _required(rec: dict, names: tuple[str, ...], where: str) -> None:
    missing = [n for n in names if rec.get(n) is None]
    if missing:
        raise InputError(f"{where}: {', '.join(missing)} missing")


def _fields(source: Source, known: dict) -> dict:
    """A two-column sheet: field name, value."""
    aliases = {alias: name for name, names in known.items() for alias in [_norm_header(name), *names]}
    out, unknown = {}, []
    _, rows, unsaved = source.sheets[0]
    for number, row in enumerate(rows, start=1):
        cells = _cells(source, row)
        if len(cells) < 2:
            continue
        label = _norm_header(cells[0])
        if (number, 2) in unsaved:
            raise InputError(f"{source.name} row {number}: formula with no saved result. Open the file in Excel, save it and run again")
        value = cells[1].strip() if isinstance(cells[1], str) else cells[1]
        if not label or value in (None, "") or label in ("field", "term", "setting"):
            continue
        name = aliases.get(label)
        if name is None:
            unknown.append(str(cells[0]))
            continue
        if name in PERCENT_FIELDS or name == "tender_pct":
            value = _percent_value(row[1] if source.excel else None, value)
        out[name] = value
    if unknown:
        raise InputError(f"{source.name}: unknown field(s): {', '.join(unknown)}")
    return out


def load_contract(data: dict, label: str = "contract.json") -> Contract:
    contract = Contract()
    site = data.get("site") or {}
    evidence = data.get("evidence") or {}
    known = (set(CONTRACT_FIELDS) - set(EVIDENCE_FIELDS) - set(SITE_FIELDS)) | {"milestones", "site", "evidence", "deductions"}
    unknown = sorted(set(data) - known) + sorted(f"evidence.{k}" for k in set(evidence) - set(EVIDENCE_FIELDS))
    if unknown:  # a misspelt term would otherwise be ignored silently
        raise InputError(f"{label}: unknown field(s): {', '.join(unknown)}")
    for name in ("contract_no", "title", "currency"):
        if name in data:
            setattr(contract, name, str(data[name]))
    for name in ("value", "advance_paid"):
        if data.get(name) is not None:
            setattr(contract, name, to_decimal(data[name], f"{label} {name}"))
    for name in PERCENT_FIELDS:
        if data.get(name) is not None:
            setattr(contract, name, _percent(data[name], f"{label} {name}"))
    if data.get("tender_pct") not in (None, ""):
        value = data["tender_pct"]
        number = to_decimal(value.rstrip().removesuffix("%") if isinstance(value, str) else value, f"{label} tender_pct")
        if number is not None and not -99 <= number <= 500:
            raise InputError(f"{label} tender_pct: {number} is not a sensible percentage above (+) or below (-) the BOQ rates")
        contract.tender_pct = number or ZERO
    for name in ("start_date", "completion_date"):
        if data.get(name):
            setattr(contract, name, to_date(data[name], f"{label} {name}"))
    for name in ("extension_days", "defect_days"):
        if data.get(name) is not None:
            setattr(contract, name, _whole(data[name], f"{label} {name}"))
    for name in ("deduct_ld", "apply_recoveries", "delivery_photo_required"):
        setattr(contract, name, yes_no(data.get(name), f"{label} {name}"))
    for index, item in enumerate(data.get("milestones") or [], start=1):
        where = f"{label} milestone {index}"
        if "due" not in item:
            raise InputError(f"{where}: missing 'due' date")
        contract.milestones.append(Milestone(
            name=str(item.get("name") or f"Milestone {index}"),
            due=to_date(item["due"], where),
            items=[str(c) for c in item.get("items") or []],
            required_pct=_percent(item.get("required_pct", 100), where),
        ))
    for index, item in enumerate(data.get("deductions") or [], start=1):
        where = f"{label} deduction {index}"
        if not item.get("name") or item.get("pct") is None:
            raise InputError(f"{where}: needs 'name' and 'pct'")
        contract.deductions.append((str(item["name"]), _percent(item["pct"], where)))
    if site:
        try:
            contract.site_lat = float(site["lat"])
            contract.site_lon = float(site["lon"])
            contract.site_radius_m = float(site.get("radius_m", contract.site_radius_m))
        except (KeyError, TypeError, ValueError) as exc:
            raise InputError(f"{label}: the site needs a latitude and a longitude as numbers") from exc
    for name in ("ai_counts_without_confirmation", "hold_on_photo_errors"):
        setattr(contract, name, yes_no(evidence.get(name), f"{label} {name}"))
    if evidence.get("max_photo_age_days") is not None:
        contract.max_photo_age_days = _whole(evidence["max_photo_age_days"], f"{label} max_photo_age_days")
    return contract


def read_contract(files: Folder, required: bool = True) -> Contract:
    data, label = files.json("contract.json"), "contract.json"
    if sheet := files.find("contract"):
        if data is not None:
            raise InputError(f"Contract terms are given twice: contract.json and {sheet.name}. Keep only one")
        flat, label = _fields(sheet, CONTRACT_FIELDS), sheet.name
        data = {k: v for k, v in flat.items() if k not in EVIDENCE_FIELDS and k not in SITE_FIELDS}
        data["evidence"] = {k: v for k, v in flat.items() if k in EVIDENCE_FIELDS}
        data["site"] = {SITE_FIELDS[k]: v for k, v in flat.items() if k in SITE_FIELDS}
    if data is None:
        if required and not files.book_sheets:
            raise InputError("Missing contract.json (or a Contract sheet in the project workbook)")
        data = {}
    for table, column, spec, needed in (
        ("milestones", "milestones", MILESTONE_COLUMNS, ["due"]),
        ("deductions", "deductions", DEDUCTION_COLUMNS, ["name", "pct"]),
    ):
        if source := files.find(table):
            if data.get(column):
                raise InputError(f"{table} are given twice: in the contract terms and in {source.name}")
            percent = ("required_pct", "pct")
            data[column] = [
                {k: (_list(v) if k == "items" else v) for k, v in rec.items() if v is not None}
                for _, rec in read_table(source, spec, needed, percent=percent)
            ]
    return load_contract(data, label)


def read_bill(files: Folder) -> Bill:
    data, label = files.json("bill.json"), "bill.json"
    if sheet := files.find("bill"):
        if data is not None:
            raise InputError(f"Bill details are given twice: bill.json and {sheet.name}. Keep only one")
        data, label = _fields(sheet, BILL_FIELDS), sheet.name
    if data is None:
        raise InputError("Missing bill.json (or a Bill sheet with 'period to' in the project workbook)")
    if not data.get("period_to"):
        raise InputError(f"{label}: missing 'period_to' date")
    return Bill(
        bill_no=str(data.get("bill_no") or ""),
        period_to=to_date(data["period_to"], f"{label} period_to"),
        period_from=to_date(data["period_from"], f"{label} period_from") if data.get("period_from") else None,
        ld_deducted_previously=to_decimal(data.get("ld_deducted_previously"), label) or ZERO,
    )


def load_boq(source: Source, currency: str | None = None, warnings: list[str] | None = None) -> dict[str, BoqItem]:
    boq: dict[str, BoqItem] = {}
    for row, rec in read_table(source, BOQ_COLUMNS, ["code", "description", "qty", "rate"], ("rate", "amount"), currency, warnings):
        where = f"{source.name} row {row}"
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
        raise InputError(f"{source.name}: no BOQ items found")
    return boq


def load_claim(source: Source, currency: str | None = None, warnings: list[str] | None = None) -> list[ClaimLine]:
    lines = []
    for row, rec in read_table(source, CLAIM_COLUMNS, ["code"], ("rate", "amount_this"), currency, warnings):
        where = f"{source.name} row {row}"
        numbers = {n: to_decimal(rec.get(n), where) for n in
                   ("qty_previous", "qty_this", "qty_cumulative", "rate", "amount_this")}
        if numbers["qty_this"] is None and numbers["qty_cumulative"] is None:
            continue  # heading, total or an item not claimed
        if rec.get("code") is None:
            raise InputError(f"{where}: a claimed quantity has no item number")
        lines.append(ClaimLine(code=str(rec["code"]), row=row, unit=str(rec.get("unit") or ""),
                               description=str(rec.get("description") or ""), **numbers))
    if not lines:
        raise InputError(f"{source.name}: no claimed quantities found")
    return lines


def load_measurements(source: Source, default_date: date | None = None) -> list[Measurement]:
    out = []
    for row, rec in read_table(source, MEASUREMENT_COLUMNS, ["code", "location", "qty", "date"]):
        where = f"{source.name} row {row}"
        if rec.get("qty") is None and not rec.get("photos") and not rec.get("note"):
            continue  # a line of the measurement sheet that was not filled in
        if rec.get("date") is None:
            rec["date"] = default_date
        if rec.get("code") is None or rec.get("location") is None:
            raise InputError(f"{where}: item and location are required")
        qty = to_decimal(rec.get("qty"), where)
        if qty is None or qty < 0:
            raise InputError(f"{where}: quantity must be zero or more")
        kind = str(rec.get("source") or "site").casefold()
        if kind not in ("site", "survey", "drone", "ai"):
            raise InputError(f"{where}: source must be site, survey, drone or ai, not '{kind}'")
        out.append(Measurement(
            code=str(rec["code"]), location=str(rec["location"]), qty=qty,
            date=to_date(rec.get("date"), where), source=kind,
            confirmed=to_bool(rec.get("confirmed")), photos=_photos(rec.get("photos")),
            note=str(rec.get("note") or ""), row=row,
        ))
    return out


def load_checks(source: Source) -> list[CheckRecord]:
    out = []
    for row, rec in read_table(source, CHECK_COLUMNS, ["code", "location", "step", "date", "result"]):
        where = f"{source.name} row {row}"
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


def load_sops(data: dict, label: str = "sops.json") -> dict[str, Sop]:
    sops = {}
    for sop_key, body in (data.get("sops") or {}).items():
        steps = []
        for item in body.get("steps") or []:
            if "id" not in item:
                raise InputError(f"{label} '{sop_key}': every step needs an 'id'")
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
                raise InputError(f"{label} '{sop_key}' step '{step.id}': unknown step(s) {', '.join(missing)}")
        sops[str(sop_key)] = Sop(
            key=str(sop_key), name=str(body.get("name") or sop_key), steps=steps,
            items=[str(c) for c in body.get("items") or []],
        )
    return sops


def _sop_sheet(source: Source) -> dict:
    sops: dict[str, dict] = {}
    for row, rec in read_table(source, SOP_COLUMNS, ["sop", "id"]):
        where = f"{source.name} row {row}"
        _required(rec, ("sop", "id"), where)
        body = sops.setdefault(str(rec["sop"]), {"name": None, "steps": [], "items": []})
        body["name"] = body["name"] or rec.get("sop_name")
        body["items"] += _list(rec.get("items"))
        after = _list(rec.get("after"))
        waits = {}
        for part in _list(rec.get("min_days")):
            step, _, days = part.rpartition(":")
            if not step and len(after) == 1:
                step = after[0]
            if not step:
                raise InputError(f"{where}: write 'Min days after' as step:days, for example pour:7")
            waits[step.strip()] = _whole(days, where)
        body["steps"].append({
            "id": str(rec["id"]), "name": rec.get("name"), "after": after, "min_days_after": waits,
            "photo_required": yes_no(rec.get("photo_required"), where),
            "blocking": yes_no(rec.get("blocking"), where, True),
            "required": yes_no(rec.get("required"), where, True),
        })
    return {"sops": {k: {**v, "items": list(dict.fromkeys(v["items"]))} for k, v in sops.items()}}


def load_previous(
    source: Source, currency: str | None = None, warnings: list[str] | None = None
) -> dict[str, tuple[Decimal, Decimal | None]]:
    out = {}
    for row, rec in read_table(source, PREVIOUS_COLUMNS, ["code", "qty"], ("amount",), currency, warnings):
        where = f"{source.name} row {row}"
        if rec.get("code") is None:
            continue
        code = str(rec["code"])
        if code in out:
            raise InputError(f"{where}: item '{code}' appears twice")
        out[code] = (to_decimal(rec.get("qty"), where) or ZERO, to_decimal(rec.get("amount"), where))
    return out


def load_limits(source: Source) -> list[LabLimit]:
    out: list[LabLimit] = []
    for row, rec in read_table(source, LIMIT_COLUMNS, ["test"]):
        where = f"{source.name} row {row}"
        _required(rec, ("test",), where)
        limit = LabLimit(
            test=str(rec["test"]), items=_list(rec.get("items")),
            min_each=to_decimal(rec.get("min_each"), where),
            max_each=to_decimal(rec.get("max_each"), where),
            min_mean=to_decimal(rec.get("min_mean"), where),
            samples=1 if rec.get("samples") is None else _whole(rec["samples"], where),
            hold_if_failed=yes_no(rec.get("hold_if_failed"), where, True),
            hold_if_missing=yes_no(rec.get("hold_if_missing"), where, False),
        )
        if limit.min_each is None and limit.max_each is None and limit.min_mean is None:
            raise InputError(f"{where}: give at least one of min each, max each or min average")
        for other in out:
            same = other.test.casefold() == limit.test.casefold()
            if same and (set(other.items) & set(limit.items) or (not other.items and not limit.items)):
                raise InputError(f"{where}: the limits for '{limit.test}' are given twice")
        out.append(limit)
    return out


def load_tests(source: Source) -> list[LabResult]:
    out = []
    for row, rec in read_table(source, TEST_COLUMNS, ["code", "location", "test", "date", "value"]):
        where = f"{source.name} row {row}"
        _required(rec, ("code", "location", "test", "date", "value"), where)
        value = to_decimal(rec["value"], where)
        if value is None:
            raise InputError(f"{where}: value missing")
        out.append(LabResult(
            code=str(rec["code"]), location=str(rec["location"]), test=str(rec["test"]),
            date=to_date(rec["date"], where), value=value, batch=_text(rec.get("batch")),
            report=_text(rec.get("report")), photos=_photos(rec.get("photos")), row=row,
        ))
    return out


def load_defects(source: Source) -> list[Defect]:
    out: list[Defect] = []
    seen = set()
    for row, rec in read_table(source, DEFECT_COLUMNS, ["ref", "description", "raised"]):
        where = f"{source.name} row {row}"
        _required(rec, ("ref", "description", "raised"), where)
        ref = str(rec["ref"])
        if ref.casefold() in seen:
            raise InputError(f"{where}: defect '{ref}' appears twice")
        seen.add(ref.casefold())
        severity = str(rec.get("severity") or "minor").casefold()
        if severity not in ("minor", "major", "critical"):
            raise InputError(f"{where}: severity must be minor, major or critical")
        out.append(Defect(
            ref=ref, description=str(rec["description"]), raised=to_date(rec["raised"], where),
            code=_text(rec.get("code")), location=_text(rec.get("location")), severity=severity,
            closed=to_date(rec["closed"], where) if rec.get("closed") is not None else None,
            closed_by=_text(rec.get("closed_by")), hold=yes_no(rec.get("hold"), where, True),
            photos=_photos(rec.get("photos")), closure_photos=_photos(rec.get("closure_photos")), row=row,
        ))
    return out


def load_plan(source: Source, boq: dict) -> list[PlanLine]:
    out = []
    for row, rec in read_table(source, PLAN_COLUMNS, ["code", "start", "finish"]):
        where = f"{source.name} row {row}"
        _required(rec, ("code", "start", "finish"), where)
        line = PlanLine(str(rec["code"]), to_date(rec["start"], where), to_date(rec["finish"], where))
        if line.code not in boq:
            raise InputError(f"{where}: item '{line.code}' is not in the BOQ")
        if line.finish < line.start:
            raise InputError(f"{where}: finish is before start")
        if any(p.code == line.code for p in out):
            raise InputError(f"{where}: item '{line.code}' appears twice in the plan")
        out.append(line)
    return out


def _link_sops(project: Project) -> None:
    """An item gets its SOP from the BOQ's SOP column or from the SOP's own item list."""
    for sop in project.sops.values():
        for code in sop.items:
            item = project.boq.get(code)
            if item is None:
                raise InputError(f"SOP '{sop.key}': item '{code}' is not in the BOQ")
            if item.sop and item.sop != sop.key:
                raise InputError(f"BOQ item '{code}' has two SOPs: '{item.sop}' and '{sop.key}'")
            item.sop = sop.key
    for item in project.boq.values():
        if item.sop and item.sop not in project.sops:
            raise InputError(f"BOQ item '{item.code}' refers to SOP '{item.sop}', which is not in the SOPs")


def load_project(folder: str | Path) -> Project:
    files = Folder(folder)
    contract = read_contract(files)
    bill = read_bill(files)
    currency = contract_currency(contract)
    warnings: list[str] = []
    data = files.json("sops.json")
    if sheet := files.find("sops"):
        if data is not None:
            raise InputError(f"SOPs are given twice: sops.json and {sheet.name}. Keep only one")
        sops = load_sops(_sop_sheet(sheet), sheet.name)
    else:
        sops = load_sops(data or {})
    claim = files.find("claim")  # without one, only progress and quality are checked
    project = Project(
        root=files.root,
        contract=contract,
        boq=load_boq(files.find("boq", True), currency, warnings),
        bill=bill,
        claim=load_claim(claim, currency, warnings) if claim else [],
        sops=sops,
        input_warnings=warnings,
    )
    _link_sops(project)
    for milestone in contract.milestones:
        if unknown := [c for c in milestone.items if c not in project.boq]:
            raise InputError(f"Milestone '{milestone.name}': item(s) not in the BOQ: {', '.join(unknown)}")
    if source := files.find("measurements"):
        project.measurements = load_measurements(source, bill.period_to)
    if source := files.find("checks"):
        project.checks = load_checks(source)
    if source := files.find("certified_previous"):
        project.certified_previous = load_previous(source, currency, warnings)
    if source := files.find("test_limits"):
        project.lab_limits = load_limits(source)
        for limit in project.lab_limits:
            if unknown := [c for c in limit.items if c not in project.boq]:
                raise InputError(f"Test limit '{limit.test}': item(s) not in the BOQ: {', '.join(unknown)}")
    if source := files.find("tests"):
        project.lab_results = load_tests(source)
    if source := files.find("defects"):
        project.defects = load_defects(source)
    if source := files.find("plan"):
        project.plan = load_plan(source, project.boq)
    return project


PROCUREMENT_TABLES = ("orders", "deliveries", "invoices")


def load_orders(source: Source, currency: str | None = None, warnings: list[str] | None = None) -> list[OrderLine]:
    orders = []
    for row, rec in read_table(source, ORDER_COLUMNS, ["po", "material", "qty", "rate"], ("rate",), currency, warnings):
        where = f"{source.name} row {row}"
        if rec.get("qty") is None and rec.get("rate") is None:
            continue
        _required(rec, ("po", "material", "qty", "rate"), where)
        orders.append(OrderLine(
            po=str(rec["po"]), supplier=_text(rec.get("supplier")), material=str(rec["material"]),
            qty=to_decimal(rec["qty"], where), rate=to_decimal(rec["rate"], where), unit=_text(rec.get("unit")),
            date=to_date(rec["date"], where) if rec.get("date") is not None else None,
            due=to_date(rec["due"], where) if rec.get("due") is not None else None, row=row,
        ))
    return orders


def load_procurement(folder: str | Path) -> Procurement:
    files = Folder(folder)
    contract = read_contract(files, required=False)
    currency = contract_currency(contract)
    warnings: list[str] = []
    data = Procurement(root=files.root, contract=contract, input_warnings=warnings)

    # A register of invoices can be checked by itself; matching it to quantities and rates needs the orders.
    registered = (files.root / "invoice_register.csv").exists()
    orders = files.find("orders", required=files.has("invoices", "deliveries") and not registered)
    if orders:
        data.orders = load_orders(orders, currency, warnings)
    elif registered:
        return data
    if source := files.find("deliveries"):
        for row, rec in read_table(source, DELIVERY_COLUMNS, ["ref", "date", "material", "qty"]):
            where = f"{source.name} row {row}"
            if rec.get("qty") is None:
                continue
            _required(rec, ("ref", "date", "material"), where)
            qty, rejected = to_decimal(rec["qty"], where), to_decimal(rec.get("rejected"), where) or ZERO
            if qty is None or qty < 0 or rejected < 0 or rejected > qty:
                raise InputError(f"{where}: received and rejected quantities must be zero or more, and rejected not above received")
            data.deliveries.append(Delivery(
                ref=str(rec["ref"]), date=to_date(rec["date"], where), po=_text(rec.get("po")),
                material=str(rec["material"]), qty=qty, rejected=rejected, unit=_text(rec.get("unit")),
                received_by=_text(rec.get("received_by")), photos=_photos(rec.get("photos")), row=row,
                supplier=_text(rec.get("supplier")),
            ))
    if source := files.find("invoices"):
        for row, rec in read_table(source, INVOICE_COLUMNS, ["invoice", "material", "qty"], ("rate", "amount"), currency, warnings):
            where = f"{source.name} row {row}"
            if rec.get("qty") is None and rec.get("amount") is None:
                continue
            if rec.get("invoice") is None and str(rec.get("material") or "").casefold().startswith(("total", "grand total", "sub total")):
                continue
            _required(rec, ("invoice", "material", "qty"), where)
            line = InvoiceLine(
                invoice=str(rec["invoice"]), supplier=_text(rec.get("supplier")), po=_text(rec.get("po")),
                material=str(rec["material"]), qty=to_decimal(rec["qty"], where),
                rate=to_decimal(rec.get("rate"), where), amount=to_decimal(rec.get("amount"), where),
                unit=_text(rec.get("unit")),
                date=to_date(rec["date"], where) if rec.get("date") is not None else None,
                paid=yes_no(rec.get("paid"), where), row=row,
            )
            if line.qty is None or (line.rate is None and line.amount is None):
                raise InputError(f"{where}: an invoice line needs a quantity and a rate or an amount")
            data.invoices.append(line)
    if source := files.find("specifications"):
        for row, rec in read_table(source, SPEC_COLUMNS, ["material", "attribute", "required"]):
            _required(rec, ("material", "attribute", "required"), f"{source.name} row {row}")
            alternatives = [p.strip() for p in str(rec["required"]).split(";") if p.strip()]
            data.specs.append(Spec(str(rec["material"]), str(rec["attribute"]), alternatives))
    if source := files.find("labels"):
        for row, rec in read_table(source, LABEL_COLUMNS, ["ref", "material", "attribute", "observed"]):
            _required(rec, ("ref", "material", "attribute", "observed"), f"{source.name} row {row}")
            data.readings.append(Reading(
                ref=str(rec["ref"]), material=str(rec["material"]), attribute=str(rec["attribute"]),
                observed=str(rec["observed"]), confirmed=to_bool(rec.get("confirmed")),
                photo=_photos(rec.get("photo")), read_by=_text(rec.get("read_by")), row=row,
            ))
    if source := files.find("norms"):
        for row, rec in read_table(source, NORM_COLUMNS, ["code", "material", "per_unit"], percent=("wastage",)):
            where = f"{source.name} row {row}"
            _required(rec, ("code", "material", "per_unit"), where)
            data.norms.append(Norm(
                code=str(rec["code"]), material=str(rec["material"]), per_unit=to_decimal(rec["per_unit"], where),
                wastage_pct=_percent(rec.get("wastage"), where) or ZERO, unit=_text(rec.get("unit")),
            ))
    if source := files.find("stock"):
        for row, rec in read_table(source, STOCK_COLUMNS, ["material", "qty", "date"]):
            where = f"{source.name} row {row}"
            _required(rec, ("material", "qty", "date"), where)
            data.stock.append(StockCount(str(rec["material"]), to_decimal(rec["qty"], where), to_date(rec["date"], where)))
    return data
