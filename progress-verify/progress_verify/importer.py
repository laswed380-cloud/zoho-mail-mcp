"""Reads a bill of quantities, or a contractor's running bill, from a spreadsheet as people make them:
titles above the headings, headings in two rows, section and sub-item rows, numbering that starts
again, "Rate only" items, totals, several sheets.

It reports what it took, what it left out and why, and checks its sums against the file's own
totals, so that a person can see whether the whole document was read."""

from __future__ import annotations

import csv
import difflib
import re
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import sheets
from .engine import unit_key
from .loaders import InputError
from .model import money

PERIODS = ("previous", "this", "cumulative")
ROLES = ("serial", "description", "unit", "qty", "rate", "amount", "qty_previous", "qty_this", "qty_cumulative",
         "amount_previous", "amount_this", "amount_cumulative")
NAMES = {"serial": "Item no", "description": "Description", "unit": "Unit", "qty": "Quantity", "rate": "Rate", "amount": "Amount",
         "qty_previous": "Quantity: previous", "qty_this": "Quantity: this bill", "qty_cumulative": "Quantity: to date",
         "amount_previous": "Amount: previous", "amount_this": "Amount: this bill", "amount_cumulative": "Amount: to date"}
HEADING_ROWS = 60
ZERO = Decimal(0)


@dataclass
class Line:
    code: str
    description: str
    unit: str
    sheet: str
    row: int  # as Excel numbers it
    qty: Decimal | None = None
    rate: Decimal | None = None
    stated: Decimal | None = None  # amount as written in the file
    rate_only: bool = False
    bill: dict = field(default_factory=dict)  # qty_previous, qty_this, qty_cumulative, amount_this

    @property
    def amount(self) -> Decimal:
        """What the line is worth: for a bill line, what it asks for this time."""
        if self.bill:
            if (asked := self.bill.get("amount_this")) is not None:
                return asked
            qty = self.bill.get("qty_this", self.bill.get("qty_cumulative"))
            if qty is not None and self.rate:
                return money(qty * self.rate)
            return self.stated or ZERO
        if self.qty is not None and self.rate is not None:
            return money(self.qty * self.rate)
        return self.stated or ZERO


@dataclass
class Total:
    sheet: str
    row: int
    label: str
    stated: Decimal
    agrees: bool


@dataclass
class SheetRead:
    name: str
    used: bool
    note: str  # why it was left out, or what was read
    heading_row: int = 0
    columns: dict = field(default_factory=dict)  # role -> column number (0 = A)
    preview: list = field(default_factory=list)  # first rows, for choosing columns by hand


@dataclass
class Reading:
    lines: list = field(default_factory=list)
    totals: list = field(default_factory=list)
    sheets: list = field(default_factory=list)
    skipped: list = field(default_factory=list)  # (sheet, row, why, text)
    warnings: list = field(default_factory=list)

    @property
    def total(self) -> Decimal:
        return sum((line.amount for line in self.lines), ZERO)

    @property
    def priced(self) -> int:
        return sum(1 for line in self.lines if line.rate)


def column_letter(number: int) -> str:
    letters = ""
    number += 1
    while number:
        number, rest = divmod(number - 1, 26)
        letters = chr(65 + rest) + letters
    return letters


def plain(value) -> str:
    return "" if value is None else " ".join(str(value).split())


def normal(heading) -> str:
    text = re.sub(r"\(.*?\)|\[.*?\]", " ", str(heading or "").casefold())
    return " ".join(re.sub(r"[^a-z0-9#]+", " ", text).split())


SERIAL = re.compile(r"(s|sl|sr|si|srl) ?no|sno|srno|slno|sn|s n|sl|sr|no|serial( (no|number))?|item ?(no|number|code|sl no)|"
                    r"(boq )?(item )?(no|ref|sr no|sl no)|ref( no)?|code|item sr no|number")
DESCRIPTION = re.compile(r"descri|particular|nomenclature|scope of work|name of (the )?(item|work)|(item|items) of (the )?work|details? of|work item")
UNIT = re.compile(r"units?|uom|u o m|unit of (measure|measurement)s?|per|unit uom|u m")


def classify(heading) -> tuple[str, str]:
    """(role, period) of a column heading; ('', '') when it is none we use."""
    text = normal(heading)
    if not text or re.search(r"\bin words\b|words$|\bremarks?\b|\bmake\b|\bspecification no\b", text):
        return "", ""
    period = ""
    if re.search(r"\bsince\b|\bthis (bill|period|month)\b|\bcurrent\b|\bpresent\b", text):
        period = "this"
    elif re.search(r"\bprev|\bearlier\b|\blast bill\b", text):
        period = "previous"
    elif re.search(r"\bup ?to ?date\b|\bupto\b|\bcumulative\b|\bto date\b|\bexecuted\b|\bprogressive\b", text):
        period = "cumulative"
    if SERIAL.fullmatch(text):
        return "serial", ""
    if DESCRIPTION.search(text):
        return "description", ""
    if text in ("item", "items"):
        return "item", ""
    if UNIT.fullmatch(text):
        return "unit", ""
    if re.search(r"\bamount|\bamt\b|\bvalue\b", text):
        return "amount", period
    if re.search(r"\brates?\b|\bunit price\b|\bunit cost\b|\bprice\b", text):
        return "rate", ""
    if re.search(r"\bqty|\bquantit|\bqnty\b", text):
        return "qty", period
    if re.search(r"\btotal\b", text):
        return "amount", period
    if period:
        return "qty", period
    if re.search(r"\bunits\b|\buom\b", text):
        return "unit", ""
    return "", ""


def map_columns(headings: list) -> dict[str, int]:
    """Which column plays which part, from the heading texts."""
    seen: dict[str, list] = {}
    for col, heading in enumerate(headings):
        role, period = classify(heading)
        if role:
            seen.setdefault(f"{role}_{period}" if period and role in ("qty", "amount") else role, []).append(col)
    columns = {role: cols[0] for role, cols in seen.items() if role in ROLES}
    if "description" not in columns and "item" in seen:
        columns["description"] = seen["item"][0]  # "S.No | Item | Unit": there "Item" is the description
    elif "serial" not in columns and "item" in seen:
        columns["serial"] = seen["item"][0]
    for col in seen.get("qty", []):  # the contract quantity, where a sheet has several kinds
        if re.search(r"boq|contract|agreement|tender|estimat|tentative|as per", normal(headings[col])):
            columns["qty"] = col
            break
    return columns


def usable(columns: dict, bill: bool) -> bool:
    if not ({"description", "serial"} & set(columns)):
        return False
    if bill:
        return bool({"qty_this", "qty_cumulative"} & set(columns))
    return "qty" in columns and bool({"rate", "amount"} & set(columns))


def _grid(sheet: sheets.Sheet) -> list:
    """The cells as text, with a merged heading repeated over every column it covers."""
    grid = [[plain(v) for v in row] for row in sheet.rows[: HEADING_ROWS + 2]]
    for r1, r2, c1, c2 in sheet.merged:
        # A long merged line is a title, not a heading over several columns.
        if r1 < len(grid) and c1 < len(grid[r1]) and len(grid[r1][c1]) <= 40:
            for r in range(r1, min(r2 + 1, len(grid))):
                for c in range(c1, min(c2 + 1, len(grid[r]))):
                    grid[r][c] = grid[r1][c1]
    return grid


def _number_text(text: str) -> bool:
    return bool(re.fullmatch(r"-?[\d,]+(\.\d+)?", text))


def find_heading(sheet: sheets.Sheet, bill: bool) -> tuple[int, int, dict] | None:
    """(heading row, first data row, columns). A heading may take one row or two."""
    grid = _grid(sheet)
    for r, row in enumerate(grid[:HEADING_ROWS]):
        best = None
        one = map_columns(row)
        if usable(one, bill):
            best, headings = (r, r + 1, one), row
        below = grid[r + 1] if r + 1 < len(grid) else []
        if below and any(below) and not any(_number_text(t) for t in below) and any(classify(t)[0] for t in below):
            both = [f"{a} {b}".strip() if a != b else a for a, b in zip(row, below + [""] * len(row))]
            two, alone = map_columns(both), map_columns(below)
            # Not when the second row is the whole heading and the first only a title.
            if usable(two, bill) and (best is None or len(two) > len(best[2])) and not (usable(alone, bill) and len(alone) >= len(two)):
                best, headings = (r, r + 2, two), both
        if best:
            columns = best[2]
            for role in ("rate", "amount"):
                if role in columns:
                    columns[role] = _filled(sheet, best[1], headings, columns, role)
            if "description" not in columns and (found := _wordiest(sheet, best[1], set(columns.values()))) is not None:
                columns["description"] = found
            return best
    return None


def _filled(sheet: sheets.Sheet, start: int, headings: list, columns: dict, role: str) -> int:
    """Of several rate or amount columns, the one that has figures against the most items."""
    text = columns.get("description")
    items = [row for row in sheet.rows[start : start + 300]
             if text is None or (text < len(row) and isinstance(row[text], str) and number(row[text]) is None)]
    filled = lambda col: sum(1 for row in items if col < len(row) and number(row[col]))
    others = [c for c, heading in enumerate(headings) if classify(heading) == (role, "") and c != columns[role]]
    return max([columns[role], *others], key=filled)


def as_seen(sheet: sheets.Sheet, bill: bool) -> tuple[sheets.Sheet, tuple | None]:
    """The sheet without its hidden columns, as a person sees it, unless something needed is hidden."""
    heading = find_heading(sheet, bill)
    if not sheet.hidden_columns:
        return sheet, heading
    shown = replace(sheet, rows=[[None if c in sheet.hidden_columns else v for c, v in enumerate(row)] for row in sheet.rows])
    seen = find_heading(shown, bill)
    if seen and (heading is None or set(seen[2]) >= set(heading[2])):
        return shown, seen
    return sheet, heading


def _wordiest(sheet: sheets.Sheet, start: int, taken: set) -> int | None:
    """The column with the longest texts: the descriptions, where their heading is blank."""
    length: dict[int, int] = {}
    for row in sheet.rows[start : start + 60]:
        for col, value in enumerate(row):
            if col not in taken and isinstance(value, str):
                length[col] = length.get(col, 0) + len(value.strip())
    best = max(length, key=length.get, default=None)
    return best if best is not None and length[best] > 60 else None


def number(value) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        text = f"{value:.6f}".rstrip("0").rstrip(".")
    else:
        text = re.sub(r"^\s*(rs\.?|inr|₹|\$|€|£)\s*|\s*/-\s*$|,|\s+(?=\d)", "", str(value).strip(), flags=re.I)
    if not re.fullmatch(r"-?\d+(\.\d+)?|-?\.\d+", text):
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


RATE_ONLY = re.compile(r"\s*(r\.?\s*/?\s*o\.?|rate\s*only)\s*", re.I)
LUMPSUM = re.compile(r"\s*(l\.?\s*s\.?|lump\s*-?\s*sum)\s*", re.I)
TOTAL = re.compile(r"(sub[\s\-]*total|grand[\s\-]*total|g\.?\s*total|(net|gross|over\s*all)\s*total|total)\b.*|"
                   r".*\btotal\s+(carried|brought|of|amount|price|cost|rs)\b.*|(carried|brought)\s*(over|forward|to)\b.*|[bc]\s*/\s*[fo]\b.*|"
                   r"round(ed)?\s*(off|up|down)?( .*)?|say", re.I)
TAX = re.compile(r"(add\s*:?\s*)?(gst|g\.s\.t|cgst|sgst|igst|vat|service tax|labour cess|cess|contingenc|work contract tax)\b.*|taxes?\b.*|gstextra.*", re.I)
NOTES = re.compile(r"(notes?|terms(\s*(and|&)\s*conditions)?|general (notes|conditions)|remarks)\s*[:\-.]*", re.I)
SECTION = re.compile(r"((part|section|sub ?head)\s*[-:.]?\s*)?([A-Z]|[IVX]{1,4})\s*[.):]?", re.I)
MARKER = re.compile(r"^\s*(\(\s*([ivxl]{1,6}|[a-z])\s*\)|([ivxl]{1,6}|[a-z])\s*\))\s*", re.I)
CHILD = re.compile(r"\(?\s*([a-z]|[ivxl]{1,6}|[A-Z])\s*\)?\.?")
WHOLE = re.compile(r"(\d+)(\.0+)?")


def item_code(value, places: int | None) -> str:
    """An item number as it shows in the sheet: "1.10" stays apart from "1.1"."""
    if value is None:
        return ""
    if isinstance(value, float):
        if places:
            return f"{value:.{places}f}"
        value = int(value) if value.is_integer() else round(value, 6)
    return plain(value).rstrip(".").strip()


class Codes:
    """Gives every priced line a number of its own, close to the one in the file."""

    def __init__(self) -> None:
        self.used: set = set()
        self.section = self.head = self.head_text = self.top = self.last = ""
        self.head_taken = False
        self.restart = ""  # the heading under which numbering started again at 1
        self.highest = self.here = 0  # main item numbers seen in earlier sections, and in this one
        self.prefix: str | None = ""  # the section letter when its numbers start over; None until seen

    def new_sheet(self) -> None:
        self.section = self.head = self.head_text = self.top = self.last = self.restart = ""
        self.highest = self.here = 0
        self.prefix = ""

    def _section(self, raw: str, text: str) -> None:
        self.section, self.head, self.top, self.head_text = raw, "", "", text
        self.highest, self.here, self.prefix = max(self.highest, self.here), 0, None

    def _numbered(self, raw: str) -> None:
        """Note a main number, and on a section's first one see whether numbering has started over."""
        if found := re.match(r"(\d+)", raw):
            if self.prefix is None:
                letter = re.sub(r"(?i)^(part|section|sub ?head)\W*", "", self.section).strip(" .):")
                self.prefix = letter if letter and int(found[1]) <= self.highest else ""
            self.here = max(self.here, int(found[1]))

    def heading(self, raw: str, text: str) -> None:
        if raw and (SECTION.fullmatch(raw) and not raw.islower()):
            self._section(raw, text)
        elif raw and re.fullmatch(r"\(?[a-z]\)?|\(?[ivx]{1,4}\)?", raw) and self.top:
            self.head, self.head_text, self.head_taken = f"{self.top}({raw.strip('()')})", text, False
        elif raw:
            self._numbered(raw)
            self.head = self.top = raw
            self.head_text, self.head_taken, self.last = text, False, ""
        elif text and SECTION.fullmatch(text):
            self._section(text, "")
        elif text:
            self.head_text = text

    def item(self, raw: str, text: str, row: int) -> tuple[str, str, bool]:
        """(number, description, whether the number had to be changed)."""
        marker = MARKER.match(text)
        # Excel shows a typed 1.10 as 1.1: after 1.9 it can only be 1.10.
        if part := re.fullmatch(r"(.*)\.([1-9])", raw):
            if self.last.endswith(f"{part[1]}.{int(part[2]) * 10 - 1}"):
                raw += "0"
        code = raw
        whole_head, whole = WHOLE.fullmatch(self.head or ""), WHOLE.fullmatch(raw)
        if raw:
            self._numbered(raw)
            before = re.fullmatch(r"(.*\d)([a-y])", self.last.split("-", 1)[-1] if self.prefix else self.last)
            if len(raw) == 1 and before and raw == chr(ord(before[2]) + 1):
                code = before[1] + raw  # "7a" then "b" is 7b
            elif CHILD.fullmatch(raw) and self.head:
                code = f"{self.head}({raw.strip('(). ')})"
            elif whole and whole_head and (self.restart == self.head or (whole[1] == "1" and whole_head[1] != "1")):
                self.restart = self.head
                code = f"{whole_head[1]}.{whole[1]}"
        elif marker and (self.last or self.head):
            code = f"{self.last or self.head}({marker.group(1).strip('() ')})"
        elif self.head and not self.head_taken:
            code = self.head
        elif self.head:
            code = self._next(self.head)
        elif self.last:
            code = self._next(self.last)
        else:
            code = f"row {row}"
        changed = False
        if self.prefix and not code.startswith((f"{self.prefix}-", "row ")):
            code = f"{self.prefix}-{code}"
        if code in self.used:
            letter = re.sub(r"(?i)^(part|section|sub ?head)\W*", "", self.section).strip(" .):")
            changed = True
            if letter and not code.startswith(f"{letter}-") and f"{letter}-{code}" not in self.used:
                code = f"{letter}-{code}"
            else:
                code = self._next(code, "({})")
        self.used.add(code)
        plain_code = code.removeprefix(f"{self.prefix}-") if self.prefix else code
        if plain_code == self.head or (self.head and plain_code.startswith((f"{self.head}(", f"{self.head}-"))):
            self.head_taken = True
        if not marker or raw:
            self.last = code
        # A sub-item on its own says too little: "3 core 185 sq.mm" of what?
        under = self.head_text and (not raw or CHILD.fullmatch(raw) or len(text) < 30)
        if under and self.head_text != text:
            text = f"{self.head_text[:100].rstrip(' ,.:;-')}: {text}"
        return code, text, changed

    def _next(self, base: str, form: str = "-{}") -> str:
        count = 2
        while base + form.format(count) in self.used:
            count += 1
        return base + form.format(count)


def read_sheet(sheet: sheets.Sheet, bill: bool, codes: Codes, out: Reading, heading: tuple) -> int:
    """Take the lines of one sheet; returns how many."""
    head_row, start, columns = heading
    headings = _grid(sheet)[head_row]
    taken = 0
    since_total = sheet_sum = tax = ZERO
    since_stated = sheet_stated = ZERO  # by the file's own amount column
    money_columns = [role for role in ("amount", "amount_previous", "amount_this", "amount_cumulative") if role in columns]
    column_sums = {role: ZERO for role in money_columns}
    differ = []  # (row, quantity x rate, the file's amount)
    in_notes = False

    def cell(row: list, role: str):
        col = columns.get(role)
        return row[col] if col is not None and col < len(row) else None

    width = max(columns.values()) + 3  # what lies far to the right of the table is not part of it
    for r in range(start, len(sheet.rows)):
        row = sheet.rows[r][:width]
        texts = [plain(v) for v in row]
        if not any(texts):
            continue
        shown = " | ".join(t for t in texts if t)[:200]
        number_row = [t for t in texts if t]
        if len(number_row) >= 3 and all(re.fullmatch(r"\d{1,2}(\.0)?", t) for t in number_row) and taken == 0:
            continue  # the column numbers printed under the headings
        if any("#" in t for t in texts) and all(re.fullmatch(r"(number|text)\s*#.*|#|", t, re.I) for t in texts):
            continue  # the type row of e-procurement templates
        if len(map_columns(texts)) >= 3:
            continue  # the headings again, on a new page
        description = plain(cell(row, "description"))
        serial_col = columns.get("serial")
        raw = item_code(cell(row, "serial"), sheet.decimals.get((r, serial_col)) if serial_col is not None else None)
        unit = plain(cell(row, "unit"))
        values = {role: cell(row, role) for role in ROLES if role not in ("serial", "description", "unit")}
        for role, value in values.items():
            if (r, columns.get(role, -1)) in sheet.unsaved and not role.startswith("amount"):
                raise InputError(f"Sheet '{sheet.name}' row {r + 1}: the {NAMES[role].lower()} is a formula with no saved result. "
                                 "Open the file in Excel, save it and try again")
        # Totals and taxes carry no unit; an item always does, or a quantity and its own words.
        label = next((t for t in texts if t and (TOTAL.fullmatch(t) or TAX.fullmatch(t))), "")
        if label and not unit and bill:
            stated = {role: number(cell(row, role)) for role in money_columns}
            if TAX.fullmatch(label):
                for role, value in stated.items():
                    column_sums[role] += value or ZERO
            elif any(stated.values()):
                agrees = all(abs(value - column_sums[role]) <= max(Decimal(1), abs(value) / 10000)
                             for role, value in stated.items() if value)
                out.totals.append(Total(sheet.name, r + 1, label[:80], next(v for v in reversed(list(stated.values())) if v), agrees))
            continue
        if label and not unit:
            found = number(values.get("amount"))
            if found is None:
                found = next((n for n in (number(v) for v in reversed(row)) if n is not None), None)
            if TAX.fullmatch(label):
                tax += found or ZERO
            elif found:
                sums = (since_total, sheet_sum, since_total + tax, sheet_sum + tax, out.total, out.total + tax,
                        since_stated, sheet_stated)
                out.totals.append(Total(sheet.name, r + 1, label[:80], found,
                                        any(abs(found - s) <= max(Decimal(1), abs(s) / 10000) for s in sums)))
                since_total = since_stated = ZERO
            continue
        qty, rate_only = number(values.get("qty")), False
        rate = number(values.get("rate")) or None
        if any(isinstance(v, str) and RATE_ONLY.fullmatch(v) for v in (values.get("qty"), values.get("rate"), values.get("amount"))):
            rate_only, qty = True, ZERO
        if qty is None and (LUMPSUM.fullmatch(plain(values.get("qty"))) or (LUMPSUM.fullmatch(unit) and rate is not None)):
            qty = Decimal(1)
        billed = {role: number(values.get(role)) for role in ("qty_previous", "qty_this", "qty_cumulative", "amount_this")} if bill else {}
        is_line = any(billed.get(k) is not None for k in ("qty_this", "qty_cumulative")) if bill else qty is not None
        if NOTES.fullmatch(raw or description or shown):
            in_notes = True
        if in_notes and not (is_line and unit):
            out.skipped.append((sheet.name, r + 1, "note", shown))
            continue
        in_notes = False
        if not is_line:
            if re.match(r"\s*note\b", description, re.I):
                continue
            codes.heading(raw, description)
            if bill and qty is not None:
                pass  # an item of the BOQ that this bill does not claim
            elif raw or description:
                out.skipped.append((sheet.name, r + 1, "heading", shown))
            continue
        if not (description or unit):
            out.skipped.append((sheet.name, r + 1, "a number with no item against it", shown))
            continue
        code, description, changed = codes.item(raw, description, r + 1)
        line = Line(code, description, unit, sheet.name, r + 1, qty, rate, number(values.get("amount")), rate_only,
                    {k: v for k, v in billed.items() if v is not None})
        if changed:
            out.warnings.append(f"Sheet '{sheet.name}' row {r + 1}: item number '{raw or code}' is used twice; this one is called {code}")
        if not bill and line.stated and qty is not None and rate and abs(qty * rate - line.stated) > 1:
            differ.append((r + 1, qty * rate, line.stated))
        out.lines.append(line)
        taken += 1
        since_total += line.amount
        sheet_sum += line.amount
        since_stated += line.stated or ZERO
        sheet_stated += line.stated or ZERO
        for role in money_columns:
            column_sums[role] += number(cell(row, role)) or ZERO
    out.warnings += _differences(sheet.name, differ)
    return taken


def _differences(sheet: str, differ: list) -> list[str]:
    """What to say where the file's amounts are not quantity x rate."""
    ratios = [stated / worked for _, worked, stated in differ]
    if len(differ) > 2 and max(ratios) - min(ratios) < Decimal("0.001"):
        return [f"Sheet '{sheet}': the amounts in the file are {ratios[0]:.2f} times quantity x rate on {len(differ)} rows, "
                "probably with tax or a percentage added. Bills are checked at the rate alone."]
    return [f"Sheet '{sheet}' row {row}: quantity x rate is {worked:,.2f} but the file says {stated:,.2f}" for row, worked, stated in differ]


def _preview(sheet: sheets.Sheet) -> list:
    """The first rows as text, for choosing columns by hand."""
    return [[plain(v)[:60] for v in row[:60]] for row in sheet.rows[:60]]


def outline(path: str | Path) -> list[SheetRead]:
    """The sheets of a file in which nothing was recognised, so that a person can point out the columns."""
    return [SheetRead(s.name, False, "no table of items recognised", preview=_preview(s)) for s in sheets.read(path)]


def read(path: str | Path, bill: bool = False, choose: dict | None = None) -> Reading:
    """Read a BOQ, or with `bill` a contractor's running bill.

    `choose` overrides what was found: {sheet name: None to leave it out, or
    (heading row as Excel numbers it, {role: column number})}."""
    out, codes = Reading(), Codes()
    choose = choose or {}
    tabs = sheets.read(path)
    # The government e-tender template hides its own BOQ behind an "enable macros" page.
    look_in_hidden = not any(find_heading(s, bill) for s in tabs if not s.hidden)
    for sheet in tabs:
        entry = SheetRead(sheet.name, False, "", preview=_preview(sheet))
        out.sheets.append(entry)
        if sheet.name in choose:
            if choose[sheet.name] is None:
                entry.note = "left out as you chose"
                continue
            head, columns = choose[sheet.name]
            heading = (head - 1, head, dict(columns))
            if not usable(heading[2], bill):
                entry.note = "the chosen columns are not enough: it needs a description or item number, and " + (
                    "a quantity for this bill or to date" if bill else "a quantity and a rate or amount")
                continue
        elif sheet.hidden and not look_in_hidden:
            entry.note = "a hidden sheet"
            continue
        else:
            sheet, heading = as_seen(sheet, bill)
        if heading is None:
            entry.note = ("no heading row with a quantity for this bill or to date" if bill
                          else "no heading row with a quantity and a rate or amount")
            continue
        entry.heading_row, entry.columns = heading[0] + 1, heading[2]
        before = out.total
        codes.new_sheet()
        taken = read_sheet(sheet, bill, codes, out, heading)
        entry.used = taken > 0
        entry.note = f"{taken} item(s), {out.total - before:,.2f}" if taken else "no items under its headings"
        if taken and sheet.hidden:
            entry.note += " (a hidden sheet, as in the government e-tender template)"
    if not out.lines:
        reasons = "; ".join(f"{s.name}: {s.note}" for s in out.sheets)
        raise InputError(f"No items were found. {reasons}")
    by_sheet: dict = {}
    for line in out.lines:
        by_sheet.setdefault(line.sheet, set()).add((line.description.casefold(), line.qty))
    names = list(by_sheet)
    for i, first in enumerate(names):
        for second in names[i + 1 :]:
            shared = len(by_sheet[first] & by_sheet[second])
            if shared > 2 and shared >= 0.8 * min(len(by_sheet[first]), len(by_sheet[second])):
                out.warnings.insert(0, f"Sheets '{first}' and '{second}' list the same items. If one is a copy, leave it out, "
                                       "or everything in it is counted twice.")
    unpriced = len(out.lines) - out.priced
    if unpriced and not bill:
        out.warnings.insert(0, "This file has no rates: it looks like a blank tender BOQ. For checking bills, use the priced one "
                               "from the award." if out.priced == 0 else f"{unpriced} item(s) have no rate.")
    if wrong := [t for t in out.totals if not t.agrees]:
        out.warnings.insert(0, f"{len(wrong)} of {len(out.totals)} total(s) written in the file differ from the sum of the items read "
                               f"(first: sheet '{wrong[0].sheet}' row {wrong[0].row}, {wrong[0].stated:,.2f}). Check the items below.")
    return out


# Writing the tables the checks read ------------------------------------------


def _write(path: Path, heading: list, rows: list) -> None:
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.writer(file)
        writer.writerow(heading)
        # A cell that starts like a formula would be run by Excel.
        writer.writerows([[f"'{v}" if isinstance(v, str) and v.startswith(("=", "+", "@")) else "" if v is None else v for v in row] for row in rows])


def write_boq(reading: Reading, path: Path) -> None:
    _write(path, ["item", "description", "unit", "qty", "rate", "amount", "sheet", "row"],
           [[line.code, line.description, line.unit, line.qty, line.rate if line.rate is not None else ZERO,
             line.stated if line.rate is not None else None, line.sheet, line.row] for line in reading.lines])


def _words(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.casefold()))


UNSURE = "number, but the description differs: check it"


def _like(said: str, words: str) -> float:
    """How alike two descriptions are, 0 to 1. A bill often cuts a long description short."""
    if not said or not words:
        return 0.0
    if said == words:
        return 1.0
    if len(said) >= 20 and words.startswith(said):
        return 0.97
    if len(words) >= 20 and said.startswith(words):
        return 0.95
    return difflib.SequenceMatcher(None, said, words, autojunk=False).ratio()


def match(reading: Reading, boq: dict) -> list[tuple]:
    """(bill line, BOQ item number or None, how it was matched) for each line of a bill.

    Item numbers count only where the bill evidently uses the BOQ's; many contractors number
    their lines 1, 2, 3. Otherwise the wording, rate, quantity and unit decide, and a line that
    could be either of two items is left unmatched for a person."""
    words = {code: _words(item.description) for code, item in boq.items()}
    bags = {code: set(text.split()) for code, text in words.items()}
    by_rate: dict = {}
    for code, item in boq.items():
        by_rate.setdefault(item.rate, []).append(code)

    def judge(line, code: str) -> tuple[float, float, bool, bool, bool]:
        """(score, likeness of words, same rate, same quantity, unit agrees)."""
        item = boq[code]
        text = _like(_words(line.description), words[code])
        rate = bool(line.rate) and abs(line.rate - item.rate) < Decimal("0.005")
        qty = line.qty is not None and line.qty != 0 and abs(line.qty - item.qty) < Decimal("0.001")
        unit = not line.unit or not item.unit or unit_key(line.unit) == unit_key(item.unit)
        return text + 0.35 * rate + 0.25 * qty + (0.05 if unit else -0.4), text, rate, qty, unit

    numbered = [line for line in reading.lines if line.code in boq]
    backed = [line for line in numbered if (j := judge(line, line.code))[4] and (j[1] >= 0.6 or j[2])]
    same_numbering = bool(backed) and len(backed) >= 0.6 * len(numbered) and len(numbered) >= 0.5 * len(reading.lines)

    found: dict[int, tuple] = {}
    taken: set = set()
    if same_numbering:
        for index, line in enumerate(reading.lines):
            if line.code in boq and line.code not in taken:
                _, text, rate, _, _ = judge(line, line.code)
                found[index] = (line.code, "number" if text >= 0.45 or rate or not line.description else UNSURE)
                taken.add(line.code)

    options = []
    for index, line in enumerate(reading.lines):
        if index in found:
            continue
        said = set(_words(line.description).split())
        near = sorted(boq, key=lambda c: len(said & bags[c]) / (len(said | bags[c]) or 1), reverse=True)[:15]
        near += by_rate.get(line.rate, [])[:40] + ([line.code] if line.code in boq else [])
        options.append((index, sorted(((*judge(line, c), c) for c in dict.fromkeys(near)), key=lambda o: o[0], reverse=True)))
    # The surest lines take their items first.
    for index, judged in sorted(options, key=lambda o: o[1][0][0] if o[1] else 0, reverse=True):
        free = [o for o in judged if o[5] not in taken]
        if not free:
            continue
        score, text, rate, qty, unit, code = free[0]
        clear = len(free) == 1 or score - free[1][0] > 0.015
        sure = unit and (text >= 0.9 or (rate and text >= 0.45) or (rate and qty and text >= 0.3))
        if clear and sure:
            found[index] = (code, "description" + (" and rate" if rate else ""))
            taken.add(code)
        elif sure:
            found[index] = (None, f"could be item {code} or item {free[1][5]}: choose")
    return [(line, *found.get(index, (None, "not in the BOQ"))) for index, line in enumerate(reading.lines)]


def write_claim(matched: list, boq: dict, path: Path) -> None:
    rows = []
    for line, found, _ in matched:
        # A line matched to nothing must not be taken for the BOQ item that shares its number.
        code = found or f"{line.code} (bill row {line.row})"
        rows.append([code, line.unit, line.bill.get("qty_previous"), line.bill.get("qty_this"), line.bill.get("qty_cumulative"),
                     line.rate, line.bill.get("amount_this"), line.description, line.row])
    _write(path, ["item", "unit", "qty previous", "qty this", "qty cumulative", "rate", "amount this", "description", "row"], rows)
