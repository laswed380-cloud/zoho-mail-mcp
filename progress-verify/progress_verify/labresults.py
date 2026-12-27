"""Reads a concrete cube register or a reinforcement test register from a spreadsheet as it is kept:
headings on one to three rows, one row per cube or per sample, loads in kN or strengths."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from . import sheets
from .importer import SheetRead, _preview, number, plain
from .loaders import InputError
from .registers import _day, quantity
from .standards import MASS_PER_METRE, STEEL

KINDS = {"cubes": "Concrete cube results", "steel": "Reinforcement bar results"}
CUBE_COLUMNS = ("c1", "c2", "c3", "c4", "c5", "c6", "c0")
EARLY_COLUMNS = ("e1", "e2", "e3", "e4", "e5", "e6", "e0")
ROLES = {
    "cubes": ("cast", "tested", "age", "grade", "location", "sample", "quantity", "size",
              "c0", "c1", "c2", "c3", "average", "e0", "e1", "e2", "e3", "early_average", "remarks"),
    "steel": ("date", "dia", "grade", "heat", "sample", "supplier", "proof", "tensile", "elongation", "uniform",
              "mass_per_m", "weight", "length", "bend", "rebend", "remarks"),
}
NAMES = {
    "cast": "Date of casting", "tested": "Date of testing", "age": "Age in days", "grade": "Grade", "location": "Location or member",
    "sample": "Sample or cube mark", "quantity": "Concrete poured (m3)", "size": "Cube size", "c0": "28-day strength or load, one cube a row",
    "c1": "28-day cube 1", "c2": "28-day cube 2", "c3": "28-day cube 3", "average": "28-day average as written",
    "e0": "7-day strength or load, one cube a row", "e1": "7-day cube 1", "e2": "7-day cube 2", "e3": "7-day cube 3",
    "early_average": "7-day average as written", "remarks": "Remarks", "date": "Date", "dia": "Bar size (mm)", "heat": "Heat, batch or coil",
    "supplier": "Make or supplier", "proof": "Yield / 0.2% proof stress", "tensile": "Tensile strength", "elongation": "Elongation %",
    "uniform": "Total elongation at maximum force %", "mass_per_m": "Weight per metre (kg)", "weight": "Sample weight (kg)",
    "length": "Sample length", "bend": "Bend test", "rebend": "Rebend test",
}
AGE = re.compile(r"\b(7|28)\s*(?:th\s*)?-?\s*(?:d|days?)\b")
GRADE = re.compile(r"\bm\s*-?\s*(\d{2})\b", re.I)
INDEX = re.compile(r"(?:(?:cube|specimen|sample|c|s|no|strength|load|result)\s*)*(?:no\s*)?([1-6]|i{1,3}|a|b|c)(?:\s*(?:st|nd|rd|th)?\s*(?:cube|specimen))?")
KG_CM2 = Decimal("0.0980665")
TONNE_KN = Decimal("9.80665")
WRITTEN_UNIT = re.compile(r"(?i)\s*(n\s*/\s*(sq\.?\s*)?mm\s*(2|²)?|mpa|kg\s*/\s*m|%)\s*$")


@dataclass
class CubeSample:
    """The cubes of one sample tested at one age."""

    sheet: str
    row: int
    sample: str = ""
    location: str = ""
    grade: int | None = None
    cast: date | None = None
    tested: date | None = None
    age: int | None = None
    values: list = field(default_factory=list)  # N/mm2, one per cube
    stated: Decimal | None = None  # the average written in the register
    quantity: Decimal | None = None  # m3 of concrete the sample stands for
    remarks: str = ""


@dataclass
class Bar:
    sheet: str
    row: int
    sample: str = ""
    date: date | None = None
    dia: int | None = None
    grade: str = ""  # a key of standards.STEEL, or what was written
    heat: str = ""
    supplier: str = ""
    proof: Decimal | None = None
    tensile: Decimal | None = None
    elongation: Decimal | None = None
    uniform: Decimal | None = None
    mass: Decimal | None = None  # kg per metre
    bend: str = ""
    rebend: str = ""
    remarks: str = ""


@dataclass
class LabRead:
    kind: str
    items: list = field(default_factory=list)
    sheets: list = field(default_factory=list)
    skipped: list = field(default_factory=list)  # (sheet, row, why, text)
    warnings: list = field(default_factory=list)


# Headings ------------------------------------------------------------------


def _norm(text) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", str(text or "").casefold()))


def headings(sheet: sheets.Sheet, start: int, span: int) -> list[list[str]]:
    """For each column, its heading words from each of the `span` rows: a heading over several
    columns (merged, or written once with blanks after it) belongs to each of them."""
    rows = [[plain(v) for v in row] for row in sheet.rows[start:start + span]]
    width = max((len(r) for r in rows), default=0)
    rows = [r + [""] * (width - len(r)) for r in rows]
    for k, row in enumerate(rows):
        r = start + k
        for r1, r2, c1, c2 in sheet.merged:
            if r1 <= r <= r2 and r1 >= start:
                for c in range(c1, min(c2 + 1, width)):
                    row[c] = rows[r1 - start][c1]
        if k < len(rows) - 1:  # a heading spanning columns with nothing merged, as in a CSV file
            carried = ""
            for c in range(width):
                if row[c]:
                    carried = row[c]
                elif carried and rows[k + 1][c]:
                    row[c] = carried
    out = []
    for c in range(width):
        parts: list[str] = []
        for row in rows:
            if row[c] and (not parts or row[c] != parts[-1]):
                parts.append(row[c])
        out.append(parts)
    return out


def _index(text: str) -> int:
    """The cube number a heading ends in: "2", "cube 2", "28 days cube 2 (N/mm2)", "II"."""
    text = " ".join(re.sub(r"\b(n ?mm ?2?|n sq mm|mpa|kn|load|strength)\b", " ", AGE.sub(" ", text)).split())
    match = INDEX.fullmatch(text)
    if not match:
        return 0
    return {"i": 1, "ii": 2, "iii": 3, "a": 1, "b": 2, "c": 3}.get(match[1], 0) or int(match[1])


def cube_role(parts: list[str]) -> tuple[str, int]:
    """(role, preference: 0 is best) of a column of a cube register."""
    if not parts:
        return "", 0
    full, last = _norm(" ".join(parts)), _norm(parts[-1])
    raw = " ".join(parts).casefold()
    if re.fullmatch(r"(s|sl|sr|si|srl) ?no|sno|serial( (no|number))?|s n", last):
        return "", 0
    if re.search(r"\b(remarks?|conclusion|status|pass|fail)\b|^(test )?result$", last):
        return "remarks", 0
    ages = AGE.findall(full)
    age = int(ages[-1]) if ages else None
    loaded = bool(re.search(r"\bkn\b|\bload\b|\btonn?es?\b", full))
    strong = bool(re.search(r"strength|n ?mm|n sq mm|mpa|kg cm|kg sq cm|test results?|compressive", full)) or "n/mm" in raw
    if re.search(r"\b(specified|required|design|target|characteristic|expected)\b", full) and not ages:
        return "", 0
    if re.search(r"%|percent|achieved|\bratio\b", raw) and not re.search(r"\bgrade\b|\bmix\b", full):
        return "", 0
    if re.search(r"\b(average|avg|mean)\b", full):
        return ("early_average" if age == 7 else "average"), 0 if strong else 1
    index = _index(last)
    if index and (age or loaded or strong or re.search(r"\b(cube|specimen)", full)):
        return f"{'e' if age == 7 else 'c'}{index}", 1 if loaded and not strong else 0
    if re.search(r"\bdate\b|^(dt|date)\b|cast(ing|ed)? on|tested on", full):
        if re.search(r"cast|concret|pour|laid|filling|mou?ld|sampl", full):
            return "cast", 0
        if re.search(r"test|crush|break", full):
            return "tested", 0
        return "cast", 2
    if re.search(r"\bage\b|^no of days$|^days$", last) and "date" not in full:
        return "age", 0
    if re.search(r"\bgrade\b|^mix$|grade of mix|class of concrete|concrete mix|mix proportion", full) and "mix design no" not in full:
        return "grade", 0 if "grade" in full else 1
    if re.search(r"\b(qty|quantity|volume|cum|m3|cu m|cft)\b", full) and not re.search(r"cement|steel|admixture|water|\bkg\b", full):
        return ("", 0) if "cft" in full else ("quantity", 0)
    if loaded or strong:
        return ("e0" if age == 7 else "c0"), 1 if loaded and not strong else 0
    if re.search(r"\bsize\b|dimension", full) and not re.search(r"aggregate", full):
        return "size", 0
    if re.search(r"sample|identification|id mark|cube (id|no|mark|number|ref)|\bmarking\b|lab (ref|id)|report no|^mark( on \w+)?$", full):
        return "sample", 0 if "sample" in full else 1
    if re.search(r"location|member|structur|element|portion|part of|description|component|place|floor|particular|name of (the )?item", full):
        return "location", 0
    return "", 0


def steel_role(parts: list[str]) -> tuple[str, int]:
    if not parts:
        return "", 0
    full, last = _norm(" ".join(parts)), _norm(parts[-1])
    if re.fullmatch(r"(s|sl|sr|si|srl) ?no|sno|serial( (no|number))?|s n", last):
        return "", 0
    if re.search(r"\b(remarks?|conclusion|status)\b|^(test )?result$", last):
        return "remarks", 0
    if re.search(r"re ?bend", full):
        return "rebend", 0
    if re.search(r"\bbend\b", full):
        return "bend", 0
    if re.search(r"(max|maximum) (tensile )?(force|load)|uniform elong|\bagt\b|total elong", full):
        return "uniform", 0
    if re.search(r"elong", full):
        return "elongation", 0
    if re.search(r"ratio|uts ys|ts ys|\bvariation\b|deviation|rolling margin|tolerance|%.*weight", full):
        return "", 0
    stress = not re.search(r"\bload\b|\bkn\b", full)
    if re.search(r"proof|yield|\bys\b|\b0 2\b", full):
        return ("proof", 0 if re.search(r"n ?mm|mpa|stress", full) else 1) if stress else ("", 0)
    if re.search(r"ultimate|\buts\b|tensile", full):
        return ("tensile", 0) if stress else ("", 0)
    if re.search(r"nominal (unit )?(weight|mass|wt)|(weight|mass|wt)\b.*\b(nominal|standard|theoretical)|theoretical|standard (weight|mass|wt)", full):
        return "", 0
    if re.search(r"(weight|mass|wt)\b.*\b(per|met(er|re))|\bkg ?m\b|kg per m|unit (weight|mass)", full) or re.search(r"(kg|wt|weight|mass)\s*/\s*m", " ".join(parts), re.I):
        return "mass_per_m", 0
    if re.search(r"\blength\b", full):
        return ("", 0) if re.search(r"gauge|final|initial|original|elongated|after", full) else ("length", 0)
    if re.search(r"\b(weight|wt|mass)\b", full):
        return "weight", 0
    if re.search(r"\bgrade\b", full):
        return "grade", 0
    if re.search(r"\b(dia|diameter)\b|nominal size|bar size|^size( mm)?$|\bmm dia\b", full):
        return "dia", 0 if "dia" in full else 1
    if re.search(r"\b(heat|batch|coil|lot|cast)\b", full):
        return "heat", 0
    if re.search(r"sample|specimen|identification|report no|lab ref|test (id|no|ref)", full):
        return "sample", 0
    if re.search(r"supplier|make\b|manufacturer|brand|\bmill\b|source", full):
        return "supplier", 0
    if re.search(r"\bdate\b", full):
        return "date", 1 if re.search(r"invoice|receipt|received", full) else 0
    return "", 0


def map_columns(column_parts: list[list[str]], kind: str) -> dict[str, int]:
    best: dict[str, tuple] = {}
    role_of = cube_role if kind == "cubes" else steel_role
    for col, parts in enumerate(column_parts):
        role, rank = role_of(parts)
        if role and role in ROLES[kind] + (("c4", "c5", "c6", "e4", "e5", "e6") if kind == "cubes" else ()):
            if role not in best or rank < best[role][0]:
                best[role] = (rank, col)
    return {role: col for role, (_, col) in best.items()}


def usable(columns: dict, kind: str, above: dict | None = None) -> bool:
    if kind == "steel":
        figures = {"proof", "tensile", "elongation", "mass_per_m"} & set(columns) or {"weight", "length"} <= set(columns)
        return bool(figures) and bool({"dia", "grade"} & set(columns))
    values = set(CUBE_COLUMNS + EARLY_COLUMNS + ("average", "early_average")) & set(columns)
    # What identifies the sample is in a column, or written above the table as on a laboratory's form.
    named = {"cast", "tested", "grade", "location", "sample"} & (set(columns) | set(above or {}))
    return bool(values) and len(columns) >= 2 and bool(named)


def _sub_heading(row: list) -> bool:
    """Whether a row can be a lower line of a heading: no dates and no figures but small cube numbers."""
    for value in row:
        if isinstance(value, date):
            return False
        found = number(value)
        if found is not None and (found > 9 or found != found.to_integral_value()):
            return False
        if isinstance(value, str) and _day(value) is not None:
            return False
    return any(v not in (None, "") for v in row)


def _column_numbers(row: list) -> bool:
    """A row of column numbers, (1) (2) (3) ..., as government registers print under the headings."""
    found = [number(str(v).strip("() .")) for v in row if v not in (None, "")]
    return len(found) > 2 and None not in found and all(b - a == 1 for a, b in zip(found, found[1:]))


def _figures_below(sheet: sheets.Sheet, start: int, columns: dict, kind: str) -> bool:
    """A heading has figures under its figure columns; a title or a form's labels have none."""
    wanted = CUBE_COLUMNS + EARLY_COLUMNS + ("average", "early_average") if kind == "cubes" else (
        "proof", "tensile", "elongation", "mass_per_m", "weight")
    cols = [columns[r] for r in wanted if r in columns]
    return any(col < len(row) and _figure(row[col])[0] is not None for row in sheet.rows[start:start + 60] for col in cols)


def find_heading(sheet: sheets.Sheet, kind: str) -> tuple[int, int, dict, list] | None:
    """(first heading row, first data row, columns, heading words of each column)."""
    best = None
    above: dict = {}
    for r in range(min(len(sheet.rows), 40)):
        if not any(plain(v) for v in sheet.rows[r]):
            continue
        for span in (1, 2, 3):
            if r + span > len(sheet.rows) or (span > 1 and not _sub_heading(sheet.rows[r + span - 1])):
                break
            parts = headings(sheet, r, span)
            columns = map_columns(parts, kind)
            if kind == "cubes":
                above = _labelled(sheet, r)
            if usable(columns, kind, above) and _figures_below(sheet, r + span, columns, kind):
                score = (len(columns), -span, -r)
                if best is None or score > best[0]:
                    best = (score, (r, r + span, columns, parts))
        if best and r > best[1][0] + 12:
            break
    return best[1] if best else None


# Rows ----------------------------------------------------------------------


def _figure(value) -> tuple[Decimal | None, str]:
    """A test figure as typed, with or without its unit: 32.4, "32.4 N/mm2", "18%", "720 kN"."""
    return quantity(WRITTEN_UNIT.sub("", value) if isinstance(value, str) else value)


def _grade(value) -> int | None:
    text = plain(value)
    if match := GRADE.search(text):
        return int(match[1])
    found = number(value)
    if found is not None and found == found.to_integral_value() and 10 <= found <= 80:
        return int(found)
    return None


def _age(value) -> int | None:
    text = plain(value)
    if match := re.match(r"\s*(\d{1,3})", text):
        return int(match[1])
    return None


def _age_between(cast: date | None, tested: date | None) -> int | None:
    if cast is None or tested is None:
        return None
    days = (tested - cast).days
    if days <= 0:
        return None  # the dates are wrong; the check says so
    return 7 if 6 <= days <= 8 else 28 if 27 <= days <= 31 else days


LABELS = {
    "cast": r"date of (cast|concret)|cast(ing)? date|date of pour|pour date",
    "tested": r"date of test|test(ing)? date",
    "age": r"^age\b|\bage (of|in) ",
    "location": r"^location\b|details from where sample|portion of (the )?work|structur(e|al) member|^member\b|^element\b",
    "quantity": r"(quantity|qty)\b.*(concrete|cum|m3)|concrete (quantity|qty)",
}


def _labelled(sheet: sheets.Sheet, head: int) -> dict:
    """"Date of casting :- 12/03/2026" and the like written above a table, in one cell or two."""
    found: dict = {}
    for row in sheet.rows[:head]:
        for c, value in enumerate(row):
            text = plain(value)
            label, _, rest = text.partition(":")
            words = _norm(label)
            if not words or len(words) > 60:
                continue
            for role, pattern in LABELS.items():
                if role in found or not re.search(pattern, words):
                    continue
                written = rest.strip(" :-") or next((v for v in row[c + 1:] if plain(v).strip(" :-")), None)
                if isinstance(written, str):
                    written = written.strip(" :-")
                if written not in (None, ""):
                    found[role] = written
    text = " ".join(plain(v) for row in sheet.rows[:head] for v in row)
    if "quantity" not in found and (match := re.search(r"represent\w*\D{0,25}?(\d+(?:\.\d+)?)\s*(cum|m3|m³|cu\.? ?m)\b", text, re.I)):
        found["quantity"] = match[1]
    return found


def _preamble(sheet: sheets.Sheet, head: int) -> tuple[int | None, int | None]:
    """(grade, cube size in mm) written above the table or in the sheet's name."""
    text = " ".join(plain(v) for row in sheet.rows[:head] for v in row) + " " + sheet.name
    grades = {int(g) for g in GRADE.findall(text)}
    size = re.search(r"\b(100|150)\s*(?:mm)?\s*(?:x|×|\*)\s*(?:100|150)\b|\bcube size\D{0,6}(100|150)\b|\b(100|150)\s*mm cubes?\b", text, re.I)
    return (grades.pop() if len(grades) == 1 else None), (int(next(g for g in size.groups() if g)) if size else None)


def _cube_sheet(sheet: sheets.Sheet, heading: tuple, out: LabRead) -> int:
    head, start, columns, parts = heading
    preamble_grade, preamble_size = _preamble(sheet, head)
    above = _labelled(sheet, head)
    words = {role: " ".join(parts[col]).casefold() if col < len(parts) else "" for role, col in columns.items()}
    values = [r for r in CUBE_COLUMNS + EARLY_COLUMNS if r in columns]
    wide = any(r[1] != "0" for r in values) or not values
    carried: dict = {"cast": _day(above.get("cast")), "location": plain(above.get("location")), "tested": _day(above.get("tested")),
                     "age": _age(above.get("age")), "quantity": quantity(above.get("quantity"))[0]}
    stated_above = dict(carried)
    rows: list = []  # one cube a row: collected, then put into samples
    taken = 0
    assumed_load = assumed_age = assumed_size = False

    def strength(value, role: str, size: int) -> Decimal | None:
        nonlocal assumed_load, assumed_size
        found, unit = _figure(value)
        if found is None:
            return None
        heading_words = words.get(role, "")
        unit = unit.casefold().replace(" ", "")
        if unit in ("kn",) or ("kn" in re.findall(r"[a-z]+", heading_words) or "load" in heading_words) and "n/mm" not in unit:
            load = found
        elif re.search(r"tonn?e|\bmt\b", heading_words):
            load = found * TONNE_KN
        elif "kg/cm" in heading_words.replace(" ", "") or "kg/sq" in heading_words.replace(" ", ""):
            return (found * KG_CM2).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        elif found > 150:  # no concrete is this strong: it is the load on the cube
            load, assumed_load = found, True
        else:
            return found
        if not carried.get("size_given"):
            assumed_size = True
        return (load * 1000 / (size * size)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    for r in range(start, len(sheet.rows)):
        row = sheet.rows[r]
        if not any(v not in (None, "") for v in row) or _column_numbers(row):
            continue

        def cell(role: str):
            col = columns.get(role)
            value = row[col] if col is not None and col < len(row) else None
            return value.strip() if isinstance(value, str) else value

        figures = [cell(role) for role in values + [a for a in ("average", "early_average") if a in columns]]
        if not any(_figure(v)[0] is not None for v in figures):
            text = " ".join(plain(v) for v in row if v not in (None, ""))
            if (found := GRADE.search(text)) and len(text) < 60:  # "M30 concrete" over the rows that follow
                carried["grade"] = int(found[1])
            out.skipped.append((sheet.name, r + 1, "no strength or load", text[:120]))
            continue
        label = " ".join(plain(cell(k)) for k in ("location", "sample", "remarks") if k in columns).casefold()
        if re.match(r"\s*(grand )?(total|average|mean|summary)\b", label):
            out.skipped.append((sheet.name, r + 1, "a total or summary row", label[:120]))
            continue

        cast = _day(cell("cast")) if "cast" in columns else None
        location = plain(cell("location")) if "location" in columns else ""
        if "cast" in columns and cell("cast") not in (None, "") and cast is None:
            out.warnings.append(f"{sheet.name} row {r + 1}: '{plain(cell('cast'))}' was not read as a date")
        same = (cast is None or cast == carried.get("cast") or cast == stated_above["cast"]) and (
            not location or location == carried.get("location") or location == stated_above["location"])
        if not same:  # a new pour: nothing of the last one carries over
            for key in ("tested", "age", "quantity", "sample", "size"):
                carried.pop(key, None)
        cast = cast or carried.get("cast")
        location = location or carried.get("location", "")
        carried.update(cast=cast, location=location)

        written_grade = cell("grade") if "grade" in columns else None
        grade = _grade(written_grade) if written_grade not in (None, "") else None
        if written_grade not in (None, "") and grade is None:
            out.skipped.append((sheet.name, r + 1, f"the grade '{plain(written_grade)}' is not M15, M20 and so on", label[:120]))
            continue
        grade = grade or carried.get("grade") or preamble_grade
        if grade:
            carried["grade"] = grade
        tested = _day(cell("tested")) if "tested" in columns else None
        age = _age(cell("age")) if "age" in columns else None
        if age is None:
            age = _age_between(cast, tested)
        sample = plain(cell("sample")) if "sample" in columns else ""
        volume = quantity(cell("quantity"))[0] if "quantity" in columns else None
        size_text = plain(cell("size")) if "size" in columns else ""
        size_found = re.search(r"\b(100|150)\b", size_text)
        size = int(size_found[1]) if size_found else carried.get("size") or preamble_size or 150
        if size_found or preamble_size:
            carried.update(size=size, size_given=True)
        tested, age = tested or carried.get("tested"), age if age is not None else carried.get("age")
        volume, sample = volume if volume is not None else carried.get("quantity"), sample or carried.get("sample", "")
        carried.update(tested=tested, age=age, quantity=volume, sample=sample)
        remarks = plain(cell("remarks")) if "remarks" in columns else ""

        def made(age_, values_, stated, only: bool = True) -> CubeSample:
            # One date of testing on a row with both ages belongs to the one whose age it fits. On a
            # row with one age it is that result's date, even if it does not fit: that gets reported.
            when = tested if only or _age_between(cast, tested) == age_ else None
            return CubeSample(sheet.name, r + 1, sample, location, grade, cast, when, age_, values_, stated, volume, remarks)

        if wide:
            present = []
            for group, average, default in ((CUBE_COLUMNS, "average", 28), (EARLY_COLUMNS, "early_average", 7)):
                found = [v for role in group if role in columns and (v := strength(cell(role), role, size)) is not None]
                stated = strength(cell(average), average, size) if average in columns else None
                if found or stated is not None:
                    present.append((group, average, default, found, stated))
            for group, average, default, found, stated in present:
                has_heading_age = any(AGE.search(_norm(words.get(role, ""))) for role in group + (average,) if role in columns)
                age_ = default if has_heading_age or "early_average" in columns or any(e in columns for e in EARLY_COLUMNS) else age
                if age_ is None:
                    age_, assumed_age = default, True
                out.items.append(made(age_, found, stated, only=len(present) == 1))
                taken += 1
        else:
            present = [(role, default, value) for role, default in (("c0", 28), ("e0", 7))
                       if role in columns and (value := strength(cell(role), role, size)) is not None]
            for role, default, value in present:
                by_heading = "e0" in columns or AGE.search(_norm(words.get(role, "")))
                age_ = default if by_heading else age
                if age_ is None:
                    age_, assumed_age = default, True
                average = "average" if role == "c0" else "early_average"
                stated = strength(cell(average), average, size) if average in columns else None
                rows.append((made(age_, [value], stated, only=len(present) == 1), sample))
                taken += 1

    if rows:
        out.items += _samples(rows)
    if assumed_load:
        out.warnings.append(f"{sheet.name}: figures above 150 in the strength column were read as the load on the cube in kN")
    if assumed_size:
        out.warnings.append(f"{sheet.name}: no cube size is written, so 150 mm cubes were assumed for turning load into strength")
    if assumed_age:
        out.warnings.append(f"{sheet.name}: no age or test date on some rows: those strengths were taken as 28-day results")
    return taken


def _samples(rows: list) -> list[CubeSample]:
    """Put one-cube-a-row entries into samples of three, keeping the register's order."""
    groups: dict[tuple, list] = {}
    for one, mark in rows:
        groups.setdefault((one.cast, one.location.casefold(), one.grade, one.age), []).append((one, mark.casefold()))
    out = []
    for group in groups.values():
        marks = [mark for _, mark in group]
        if all(marks) and len(set(marks)) < len(marks):  # one mark on several rows names a sample, not a cube
            split: dict[str, list] = {}
            for one, mark in group:
                split.setdefault(mark, []).append(one)
            parts = list(split.values())
        else:
            parts = [[one for one, _ in group]]
        for part in parts:
            for i in range(0, len(part), 3):
                chunk = part[i:i + 3]
                first = chunk[0]
                first.values = [v for one in chunk for v in one.values]
                first.stated = next((one.stated for one in chunk if one.stated is not None), None)
                first.quantity = next((one.quantity for one in chunk if one.quantity is not None), None)
                first.tested = next((one.tested for one in chunk if one.tested), None)
                first.remarks = "; ".join(dict.fromkeys(one.remarks for one in chunk if one.remarks))
                out.append(first)
    return sorted(out, key=lambda s: s.row)


def steel_grade(text: str) -> str:
    """"Fe 500D", "FE-500 D", "TMT 500D", "500 D" as the standard writes it; else what was written."""
    match = re.search(r"(?:fe|tmt|grade)?[\s-]*\b(415|500|550|600|650|700)\s*-?\s*(d|s)?\b", text, re.I)
    if not match:
        return text.strip()
    return f"Fe{match[1]}{(match[2] or '').upper()}"


def _dia(value) -> int | None:
    found, _ = quantity(value)
    if found is None:
        match = re.search(r"\b(\d{1,2})\s*mm\b|^\s*(?:t|y|#|ø|φ)\s*(\d{1,2})\b|\b(\d{1,2})\s*(?:dia|ø)", plain(value), re.I)
        if not match:
            return None
        found = Decimal(next(g for g in match.groups() if g))
    return int(found) if found == found.to_integral_value() and 3 < found <= 60 else None


def _steel_sheet(sheet: sheets.Sheet, heading: tuple, out: LabRead) -> int:
    head, start, columns, parts = heading
    words = {role: " ".join(parts[col]).casefold() if col < len(parts) else "" for role, col in columns.items()}
    above = " ".join(plain(v) for row in sheet.rows[:head] for v in row) + " " + sheet.name
    named = re.findall(r"\bfe\s*-?\s*\d{3}\s*-?\s*(?:d\b|s\b)?", above, re.I)
    default_grade = steel_grade(named[0]) if len({steel_grade(n) for n in named}) == 1 else ""
    carried: dict = {}
    taken = 0
    for r in range(start, len(sheet.rows)):
        row = sheet.rows[r]
        if not any(v not in (None, "") for v in row) or _column_numbers(row):
            continue

        def cell(role: str):
            col = columns.get(role)
            value = row[col] if col is not None and col < len(row) else None
            return value.strip() if isinstance(value, str) else value

        def figure(role: str) -> Decimal | None:
            return _figure(cell(role))[0] if role in columns else None

        proof, tensile, elongation, uniform = (figure(k) for k in ("proof", "tensile", "elongation", "uniform"))
        mass = figure("mass_per_m")
        if mass is None and (weight := figure("weight")) is not None and (length := figure("length")):
            unit = words.get("length", "")
            if "mm" in unit or length > 20:
                length = length / 1000
            elif "cm" in unit:
                length = length / 100
            if "gm" in words.get("weight", "") or "(g)" in words.get("weight", "") or weight > 100:
                weight = weight / 1000
            mass = (weight / length).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
        if proof is None and tensile is None and elongation is None and mass is None:
            text = " ".join(plain(v) for v in row if v not in (None, ""))
            out.skipped.append((sheet.name, r + 1, "no test figure", text[:120]))
            continue
        for key, value in (("grade", steel_grade(plain(cell("grade"))) if "grade" in columns else ""),
                           ("supplier", plain(cell("supplier")) if "supplier" in columns else ""),
                           ("heat", plain(cell("heat")) if "heat" in columns else ""),
                           ("date", _day(cell("date")) if "date" in columns else None),
                           ("dia", _dia(cell("dia")) if "dia" in columns else None)):
            if value:
                carried[key] = value
        dia = _dia(cell("dia")) if "dia" in columns else None
        dia = dia or carried.get("dia")
        grade = carried.get("grade") or default_grade
        out.items.append(Bar(
            sheet.name, r + 1, plain(cell("sample")) if "sample" in columns else "", carried.get("date"), dia, grade,
            carried.get("heat", ""), carried.get("supplier", ""), proof, tensile, elongation, uniform, mass,
            plain(cell("bend")) if "bend" in columns else "", plain(cell("rebend")) if "rebend" in columns else "",
            plain(cell("remarks")) if "remarks" in columns else ""))
        taken += 1
    return taken


def outline(path: str | Path) -> list[SheetRead]:
    return [SheetRead(s.name, False, "no table of results recognised", preview=_preview(s)) for s in sheets.read(path)]


def read(path: str | Path, kind: str, choose: dict | None = None) -> LabRead:
    """`choose` overrides what was found: {sheet: None to leave it out, or (heading row, {role: column})}."""
    out = LabRead(kind)
    choose = choose or {}
    for sheet in sheets.read(path):
        entry = SheetRead(sheet.name, False, "", preview=_preview(sheet))
        out.sheets.append(entry)
        if sheet.name in choose:
            if choose[sheet.name] is None:
                entry.note = "left out as you chose"
                continue
            row, columns = choose[sheet.name]
            auto = find_heading(sheet, kind)
            # Keep the heading's full depth when the chosen row is the one that was found.
            span = auto[1] - auto[0] if auto and auto[0] == row - 1 else 1
            heading = (row - 1, row - 1 + span, dict(columns), headings(sheet, row - 1, span))
            if not usable(heading[2], kind, _labelled(sheet, row - 1) if kind == "cubes" else None):
                entry.note = "the chosen columns are not enough"
                continue
        elif sheet.hidden:
            entry.note = "a hidden sheet"
            continue
        else:
            heading = find_heading(sheet, kind)
        if heading is None:
            entry.note = "no heading row with the columns needed"
            continue
        entry.heading_row, entry.columns = heading[0] + 1, heading[2]
        taken = (_cube_sheet if kind == "cubes" else _steel_sheet)(sheet, heading, out)
        entry.used = taken > 0
        entry.note = f"{taken} result(s)"
    if not out.items:
        reasons = "; ".join(f"{s.name}: {s.note}" for s in out.sheets)
        wanted = ("columns for the cube strengths or loads, and the date of casting, grade or location" if kind == "cubes"
                  else "the bar size or grade, and yield stress, tensile strength, elongation or weight per metre")
        raise InputError(f"Nothing was read: it needs {wanted}. {reasons}")
    if kind == "steel":
        unknown = sorted({b.grade or "(blank)" for b in out.items if b.grade not in STEEL})
        if unknown:
            out.warnings.append(f"Grade not covered by the standard's table here, so not judged: {', '.join(unknown)}")
        sizes = sorted({b.dia for b in out.items if b.dia and b.dia not in MASS_PER_METRE})
        if sizes:
            out.warnings.append(f"Not a standard bar size: {', '.join(f'{d} mm' for d in sizes)}")
    return out
