"""Spreadsheets as they are: every sheet's cells with merged headings and number formats,
from .xlsx, the old .xls, or .csv."""

from __future__ import annotations

import csv
import io
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from .loaders import InputError

SPREADSHEETS = (".xlsx", ".xlsm", ".xls", ".csv", ".tsv")
MAX_CELLS = 2_000_000


@dataclass
class Sheet:
    name: str
    rows: list  # lists of values: str, int, float, bool, date or None
    decimals: dict = field(default_factory=dict)  # (row, column) -> places a number is shown with
    merged: list = field(default_factory=list)  # (first row, last row, first column, last column)
    unsaved: set = field(default_factory=set)  # (row, column) of formulas saved without a result
    hidden: bool = False
    hidden_columns: set = field(default_factory=set)
    units: dict = field(default_factory=dict)  # (row, column) -> a unit written by the number format: 10 shown as "10 Nos"


def _places(number_format: str) -> int | None:
    match = re.fullmatch(r"0\.(0+)", number_format or "")
    return len(match.group(1)) if match else None


def _unit(number_format: str) -> str:
    """The unit an accounting program puts in a number's format, such as 0.000" MT" or 0.00"/Nos"."""
    words = "".join(re.findall(r'"([^"]*)"', (number_format or "").split(";")[0])).strip(" /.-")
    if not re.fullmatch(r"[A-Za-z][A-Za-z .]{0,11}", words) or words.casefold() in ("dr", "cr", "rs", "inr", "usd"):
        return ""
    return words


def _xlsx(path: Path) -> list[Sheet]:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise InputError(f"{path.name}: reading Excel files needs 'pip install openpyxl'") from exc
    try:
        book = load_workbook(path, data_only=True)
        written = load_workbook(path, data_only=False)
    except Exception as exc:
        raise InputError(f"{path.name}: not a readable Excel file (is it password protected, or open in Excel?)") from exc
    sheets = []
    for tab in book.worksheets:
        if tab.max_row * tab.max_column > MAX_CELLS:
            raise InputError(f"{path.name}: sheet '{tab.title}' is too large. Delete the unused rows and columns and save it again")
        sheet = Sheet(tab.title, [], hidden=tab.sheet_state != "visible")
        for r, (cells, formulas) in enumerate(zip(tab.iter_rows(), written[tab.title].iter_rows())):
            values = []
            for c, (cell, formula) in enumerate(zip(cells, formulas)):
                values.append(cell.value)
                if isinstance(cell.value, float) and (places := _places(getattr(cell, "number_format", ""))):
                    sheet.decimals[r, c] = places
                if isinstance(cell.value, (int, float)) and (unit := _unit(getattr(cell, "number_format", ""))):
                    sheet.units[r, c] = unit
                if formula.data_type == "f" and cell.value is None and cell.data_type != "str":
                    sheet.unsaved.add((r, c))
            sheet.rows.append(values)
        sheet.merged = [(m.min_row - 1, m.max_row - 1, m.min_col - 1, m.max_col - 1) for m in tab.merged_cells.ranges]
        for dimension in tab.column_dimensions.values():
            if dimension.hidden and dimension.min and dimension.max:
                sheet.hidden_columns.update(range(dimension.min - 1, dimension.max))
        sheets.append(sheet)
    return sheets


def _xls(path: Path) -> list[Sheet]:
    try:
        import xlrd
    except ImportError as exc:
        raise InputError(f"{path.name}: reading old .xls files needs 'pip install xlrd'. Or save the file as .xlsx") from exc
    try:
        book = xlrd.open_workbook(str(path), formatting_info=True)
    except Exception as exc:
        # Some programs write an .xlsx, or a web page, under the name .xls.
        if zipfile.is_zipfile(path):
            return _xlsx_renamed(path)
        raise InputError(f"{path.name}: not a readable .xls file. Open it in Excel and save it as .xlsx") from exc
    sheets = []
    for tab in book.sheets():
        sheet = Sheet(tab.name, [], hidden=tab.visibility != 0)
        for r in range(tab.nrows):
            values = []
            for c in range(tab.ncols):
                kind, value = tab.cell_type(r, c), tab.cell_value(r, c)
                if kind in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK, xlrd.XL_CELL_ERROR):
                    value = None
                elif kind == xlrd.XL_CELL_BOOLEAN:
                    value = bool(value)
                elif kind == xlrd.XL_CELL_DATE:
                    value = xlrd.xldate_as_datetime(value, book.datemode)
                elif kind == xlrd.XL_CELL_NUMBER:
                    number_format = book.format_map.get(book.xf_list[tab.cell_xf_index(r, c)].format_key)
                    if number_format and (places := _places(number_format.format_str)):
                        sheet.decimals[r, c] = places
                    if number_format and (unit := _unit(number_format.format_str)):
                        sheet.units[r, c] = unit
                values.append(value)
            sheet.rows.append(values)
        sheet.merged = [(r1, r2 - 1, c1, c2 - 1) for r1, r2, c1, c2 in tab.merged_cells]
        sheet.hidden_columns = {c for c, info in tab.colinfo_map.items() if info.hidden}
        sheets.append(sheet)
    return sheets


def _xlsx_renamed(path: Path) -> list[Sheet]:
    import shutil
    import tempfile

    with tempfile.TemporaryDirectory() as folder:
        copy = Path(folder) / "renamed.xlsx"
        shutil.copyfile(path, copy)
        return _xlsx(copy)


def _text_file(path: Path) -> list[Sheet]:
    data = path.read_bytes()
    encodings = ["utf-16"] if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ["utf-8-sig", "cp1252"]
    for encoding in encodings:
        try:
            text = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        delimiter = "\t" if path.suffix.casefold() == ".tsv" else ","
        rows = [[value or None for value in row] for row in csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)]
        return [Sheet(path.stem, rows)]
    raise InputError(f"{path.name}: the text encoding is not readable; save it as 'CSV UTF-8'")


def read(path: str | Path) -> list[Sheet]:
    path = Path(path)
    kind = path.suffix.casefold()
    if kind not in SPREADSHEETS:
        raise InputError(f"{path.name}: give an Excel or CSV file ({', '.join(SPREADSHEETS)}). "
                         "A PDF or a photograph cannot be read: ask for the spreadsheet it was made from")
    if kind == ".xls":
        return _xls(path)
    return _text_file(path) if kind in (".csv", ".tsv") else _xlsx(path)
