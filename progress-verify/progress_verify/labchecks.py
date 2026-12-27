"""Judges cube and reinforcement test results against the Indian standards, and looks for the
signs of results that were not really tested."""

from __future__ import annotations

import io
import re
import statistics
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from .document import Bold, Doc
from .labresults import Bar, CubeSample
from .model import Issue, qty_text
from .standards import (CUBE_SOURCE, LOWEST_JUDGED, MASS_PER_METRE, SMALL_LOT, STEEL, STEEL_SOURCE, ASSUMED_SD, individual_required,
                        mass_tolerance, mean_required, samples_required, spread_ok)

VERDICTS = {"pass": "pass", "fail": "FAIL", "invalid": "INVALID", "check": "check", "early": "not judged", "incomplete": "incomplete"}
SAID_OK = re.compile(r"\b(pass(ed)?|ok|okay|satisfactory|satisfied|accept(ed|able)?|complies|complied)\b", re.I)
SAID_NOT = re.compile(r"\bnot\b|\bun|fail|reject", re.I)


def _two(value: Decimal) -> str:
    return qty_text(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _day(value: date | None) -> str:
    return value.strftime("%d-%m-%Y") if value else "no date"


def _claims_pass(remarks: str) -> bool:
    return bool(SAID_OK.search(remarks)) and not SAID_NOT.search(remarks)


def _where(sample: CubeSample) -> str:
    parts = [sample.location, sample.sample, f"cast {_day(sample.cast)}" if sample.cast else "", f"{sample.sheet} row {sample.row}"]
    return ", ".join(p for p in parts if p)


@dataclass
class SampleResult:
    cube: CubeSample
    mean: Decimal | None
    status: str
    notes: list = field(default_factory=list)


@dataclass
class Group:
    members: list
    mean: Decimal
    required: Decimal
    small_lot: bool = False

    @property
    def passed(self) -> bool:
        return self.mean >= self.required


@dataclass
class GradeSummary:
    grade: int
    sd: Decimal | None
    sd_given: bool
    samples: int = 0
    failed: int = 0
    invalid: int = 0
    groups: list = field(default_factory=list)
    left: list = field(default_factory=list)
    own_sd: Decimal | None = None


@dataclass
class Pour:
    cast: date | None
    grade: int
    location: str
    quantity: Decimal
    required: int
    taken: int


@dataclass
class CubeReport:
    results: list = field(default_factory=list)
    grades: list = field(default_factory=list)
    pours: list = field(default_factory=list)
    issues: list = field(default_factory=list)


def _judge_sample(sample: CubeSample, today: date, issue) -> SampleResult:
    values = sample.values
    result = SampleResult(sample, None, "check")
    if values:
        steady, mean = spread_ok(values)
    else:
        steady, mean = True, sample.stated
    result.mean = mean
    if sample.stated is not None and values:
        half = Decimal(1).scaleb(sample.stated.as_tuple().exponent) / 2 if sample.stated.as_tuple().exponent < 0 else Decimal("0.5")
        if abs(sample.stated - mean) > max(half, Decimal("0.2")):
            result.notes.append(f"the register says the average is {qty_text(sample.stated)}, the cubes average {_two(mean)}")
            issue("warning", f"The written average {qty_text(sample.stated)} is not the average of the cubes ({_two(mean)})", sample)
    if sample.tested and sample.cast and sample.tested < sample.cast:
        issue("error", f"Dated as tested on {_day(sample.tested)}, before it was cast", sample)
    if any(d and d > today for d in (sample.cast, sample.tested)):
        issue("error", "A date in the future", sample)

    if sample.age != 28:
        result.status = "early"
        result.notes.append(f"{sample.age}-day result: only the 28-day result decides acceptance" if sample.age else "age unknown")
        return result
    if sample.cast and sample.tested and (sample.tested - sample.cast).days < 27:
        issue("error", f"The 28-day result is dated {(sample.tested - sample.cast).days} day(s) after casting", sample)

    grade = sample.grade
    if grade is None:
        result.notes.append("no grade is written")
        return result
    if grade < LOWEST_JUDGED:
        result.notes.append(f"the standard's table starts at M{LOWEST_JUDGED}")
        return result
    least = individual_required(grade)
    short = mean < least
    if not values:
        result.notes.append("only the average is written, so the cubes cannot be checked")
        result.status = "fail" if short else "check"
    elif len(values) < 3:
        result.notes.append("one figure only: a sample is three cubes" if len(values) == 1 else "only 2 cubes: a sample is three")
        result.status = "fail" if short else "check"
    elif not steady:
        result.status = "invalid"
        result.notes.append("a cube differs from the average by more than 15%: the sample is invalid")
        issue("error", f"Invalid sample: cubes {', '.join(qty_text(v) for v in values)} differ from their average {_two(mean)} "
                       "by more than 15% (cl. 15.4). It proves nothing about this concrete", sample)
    else:
        result.status = "fail" if short else "pass"
    if short:
        result.notes.append(f"{_two(mean)} is below fck - 3 = {qty_text(least)}")
        if result.status != "invalid":
            issue("error", f"Failed: {_two(mean)} N/mm2 is below {qty_text(least)} (fck - 3) for M{grade}", sample)
            if _claims_pass(sample.remarks):
                issue("error", f"The register says '{sample.remarks}', but the result fails", sample)
    return result


def _grades(results: list, pours: list, sds: dict, issue_grade) -> list[GradeSummary]:
    out = []
    by_grade: dict[int, list] = {}
    for r in results:
        if r.cube.grade is not None and r.cube.grade >= LOWEST_JUDGED and r.cube.age == 28:
            by_grade.setdefault(r.cube.grade, []).append(r)
    for grade, members in sorted(by_grade.items()):
        given = sds.get(grade)
        sd = given if given is not None else ASSUMED_SD.get(grade)
        summary = GradeSummary(grade, sd, given is not None)
        counted = sorted((r for r in members if r.status != "invalid" and r.mean is not None),
                         key=lambda r: (r.cube.cast or date.max, r.cube.row))
        summary.samples = len(members)
        summary.failed = sum(r.status == "fail" for r in members)
        summary.invalid = sum(r.status == "invalid" for r in members)
        required = mean_required(grade, sd)
        if sd is None:
            issue_grade("info", f"The standard assumes no standard deviation above M50: the four-result mean is checked against fck + 3 only", grade)
        for i in range(0, len(counted) - len(counted) % 4, 4):
            four = counted[i:i + 4]
            group = Group(four, sum(r.mean for r in four) / 4, required)
            summary.groups.append(group)
            if not group.passed:
                issue_grade("error", f"Four results in a row ({_day(four[0].cube.cast)} to {_day(four[-1].cube.cast)}) average "
                                     f"{_two(group.mean)}, below the {qty_text(required)} needed", grade)
        summary.left = counted[len(counted) - len(counted) % 4:]
        if counted and len(counted) < 4:
            mine = [p.quantity for p in pours if p.grade == grade]
            total = sum(mine) if mine else None
            mean = sum(r.mean for r in counted) / len(counted)
            needed = Decimal(grade + 4)
            if total is not None and total <= SMALL_LOT:
                group = Group(counted, mean, needed, small_lot=True)
                summary.groups.append(group)
                summary.left = []
                if not group.passed:
                    issue_grade("error", f"Small lot ({qty_text(total)} m3, {len(counted)} sample(s)): the mean {_two(mean)} is below "
                                         f"{qty_text(needed)} (fck + 4)", grade)
                if any(individual_required(grade) <= r.mean < grade - 2 for r in counted):
                    issue_grade("warning", f"Small lot: a result is below fck - 2 = {grade - 2}. Some copies of the amended standard require "
                                           "that for small lots; CPWD 2019 does not state it. Check your copy or contract", grade)
            else:
                issue_grade("info", f"Only {len(counted)} result(s) so far, so the four-result test is not possible yet. If the whole "
                                    f"quantity of this grade is {qty_text(SMALL_LOT)} m3 or less, their mean must reach "
                                    f"{qty_text(needed)} (it is {_two(mean)})", grade)
        if len(counted) >= 30:
            summary.own_sd = Decimal(str(statistics.stdev(float(r.mean) for r in counted))).quantize(Decimal("0.01"))
            if given is None:
                issue_grade("info", f"Your {len(counted)} results give a standard deviation of {summary.own_sd}. The standard wants an "
                                    "established figure used in place of the assumed one: type it in if you have established it", grade)
        out.append(summary)
    return out


def _pours(samples: list) -> list[Pour]:
    groups: dict[tuple, list] = {}
    for s in samples:
        if s.grade is not None:
            groups.setdefault((s.cast, s.grade, s.location.casefold()), []).append(s)
    out = []
    for (cast, grade, _), members in groups.items():
        stated = {s.quantity for s in members if s.quantity}
        if not stated:
            continue
        volume = sum(stated)
        early = sum(s.age != 28 for s in members)
        out.append(Pour(cast, grade, members[0].location, volume, samples_required(volume), max(early, len(members) - early)))
    return sorted(out, key=lambda p: (p.cast or date.max, p.grade))


def _copies(results: list, issue) -> None:
    """The same three figures on concrete cast on different days."""
    same: dict[tuple, list] = {}
    for r in results:
        if r.cube.age == 28 and len(r.cube.values) == 3:
            same.setdefault(tuple(sorted(r.cube.values)), []).append(r.cube)
    for values, cubes in same.items():
        days = {c.cast for c in cubes}
        if len(days) < 2:
            continue
        listed = ", ".join(_day(d) for d in sorted(days, key=lambda d: d or date.max)[:6])
        figures = ", ".join(qty_text(v) for v in values)
        # Two can be chance, when loads are written to the nearest 10 kN; more is hard to explain.
        issue("warning" if len(days) > 2 else "info",
              f"The same three strengths ({figures}) appear for concrete cast on {listed}. Ask the laboratory for its own records", cubes[-1])


def check_cubes(samples: list, sds: dict | None = None, today: date | None = None) -> CubeReport:
    """sds: {grade: established standard deviation}, where there is one."""
    today = today or date.today()
    report = CubeReport()

    def issue(severity: str, message: str, sample: CubeSample) -> None:
        report.issues.append(Issue(severity, "cube", message, f"M{sample.grade}" if sample.grade else "", _where(sample)))

    def issue_grade(severity: str, message: str, grade: int) -> None:
        report.issues.append(Issue(severity, "cube", message, f"M{grade}", ""))

    report.results = [_judge_sample(s, today, issue) for s in samples]
    report.pours = _pours(samples)
    report.grades = _grades(report.results, report.pours, sds or {}, issue_grade)
    _copies(report.results, issue)
    for pour in report.pours:
        if pour.taken < pour.required:
            report.issues.append(Issue("warning", "cube",
                                       f"{qty_text(pour.quantity)} m3 cast on {_day(pour.cast)} needs {pour.required} sample(s); "
                                       f"{pour.taken} recorded (cl. 15.2.2)", f"M{pour.grade}", pour.location))
    if samples and not report.pours:
        report.issues.append(Issue("info", "cube", "No quantity of concrete is written, so the number of samples against each pour was not checked"))
    if missing := [s for s in samples if s.grade is None and s.age == 28]:
        report.issues.append(Issue("warning", "cube", f"{len(missing)} result(s) have no grade and were not judged"))

    done = {(s.cast, s.location.casefold(), s.grade) for s in samples if s.age == 28}
    for s in samples:
        key = (s.cast, s.location.casefold(), s.grade)
        if s.age == 7 and s.cast and s.cast <= today - timedelta(days=30) and key not in done:
            issue("warning", "No 28-day result is recorded, though it is due", s)
            done.add(key)
    order = ("error", "warning", "info")
    report.issues.sort(key=lambda i: order.index(i.severity))
    return report


# Reinforcement -----------------------------------------------------------------


@dataclass
class BarResult:
    bar: Bar
    status: str
    notes: list = field(default_factory=list)


@dataclass
class SteelReport:
    results: list = field(default_factory=list)
    issues: list = field(default_factory=list)


def _bar_name(bar: Bar) -> str:
    return " ".join(p for p in (f"{bar.dia} mm" if bar.dia else "", bar.grade) if p) or "bar"


def check_steel(bars: list, today: date | None = None) -> SteelReport:
    today = today or date.today()
    report = SteelReport()
    for bar in bars:
        where = ", ".join(p for p in (bar.sample, f"heat {bar.heat}" if bar.heat else "", bar.supplier,
                                      _day(bar.date) if bar.date else "", f"{bar.sheet} row {bar.row}") if p)
        spec = STEEL.get(bar.grade)
        nominal = MASS_PER_METRE.get(bar.dia)
        failed: list[str] = []
        notes: list[str] = []
        checked = 0

        def test(value, ok: bool, message: str) -> None:
            nonlocal checked
            if value is not None:
                checked += 1
                if not ok:
                    failed.append(message)

        if spec:
            test(bar.proof, bar.proof is None or bar.proof >= spec.proof_min,
                 f"yield stress {qty_text(bar.proof or 0)} is below {spec.proof_min}")
            if spec.proof_max and bar.proof and bar.proof > spec.proof_max:
                failed.append(f"yield stress {qty_text(bar.proof)} is above the {spec.proof_max} allowed for {bar.grade}")
            test(bar.tensile, bar.tensile is None or not spec.tensile_min or bar.tensile >= spec.tensile_min,
                 f"tensile strength {qty_text(bar.tensile or 0)} is below {spec.tensile_min}")
            if bar.tensile and bar.proof and bar.tensile / bar.proof < spec.ratio_min:
                failed.append(f"tensile to yield ratio {_two(bar.tensile / bar.proof)} is below {spec.ratio_min}")
            test(bar.elongation, bar.elongation is None or bar.elongation >= spec.elongation_min,
                 f"elongation {qty_text(bar.elongation or 0)}% is below {qty_text(spec.elongation_min)}%")
            if spec.uniform_min:
                test(bar.uniform, bar.uniform is None or bar.uniform >= spec.uniform_min,
                     f"total elongation at maximum force {qty_text(bar.uniform or 0)}% is below {spec.uniform_min}%")
        if nominal and bar.mass is not None:
            checked += 1
            deviation = ((bar.mass - nominal) / nominal * 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
            batch, one = mass_tolerance(bar.dia)
            if deviation < -one:
                failed.append(f"weighs {qty_text(bar.mass)} kg/m, {qty_text(-deviation)}% under the {qty_text(nominal)} of a "
                              f"{bar.dia} mm bar (one sample may be {qty_text(one)}% under)")
            elif deviation > batch:
                notes.append(f"{qty_text(deviation)}% heavier than a {bar.dia} mm bar: fewer metres for each tonne paid for")
        for word, what in ((bar.bend, "bend test"), (bar.rebend, "rebend test")):
            if word and (SAID_NOT.search(word) or re.search(r"crack|fract", word, re.I)) and not re.search(r"\bno (crack|fract)", word, re.I):
                failed.append(f"{what}: {word}")

        if not spec:
            status = "fail" if failed else "check"
            notes.append(f"grade '{bar.grade}' is not in the table used" if bar.grade else "no grade is written")
        elif failed:
            status = "fail"
        else:
            absent = [name for name, value in (("yield stress", bar.proof), ("tensile strength", bar.tensile),
                                               ("elongation", bar.elongation)) if value is None]
            status = "incomplete" if absent else "pass"
            if absent:
                notes.append(f"no {', '.join(absent)} recorded")
        if bar.dia and not nominal:
            notes.append(f"{bar.dia} mm is not a standard size, so its weight was not checked")
        report.results.append(BarResult(bar, status, failed + notes))
        for message in failed:
            report.issues.append(Issue("error", "steel", f"Failed: {message}", _bar_name(bar), where))
        if failed and _claims_pass(bar.remarks):
            report.issues.append(Issue("error", "steel", f"The register says '{bar.remarks}', but the bar fails", _bar_name(bar), where))
        if bar.date and bar.date > today:
            report.issues.append(Issue("error", "steel", "A date in the future", _bar_name(bar), where))

    same: dict[tuple, list] = {}
    for r in report.results:
        b = r.bar
        if b.proof is not None and b.tensile is not None and b.elongation is not None:
            same.setdefault((b.proof, b.tensile, b.elongation), []).append(b)
    for (proof, tensile, elongation), found in same.items():
        lots = {(b.heat, b.date, b.dia) for b in found}
        if len(lots) > 2:
            report.issues.append(Issue("warning", "steel",
                                       f"Identical figures (yield {qty_text(proof)}, tensile {qty_text(tensile)}, elongation "
                                       f"{qty_text(elongation)}) appear in {len(lots)} different lots. Ask the laboratory for its records",
                                       _bar_name(found[-1]), f"{found[-1].sheet} row {found[-1].row}"))
    order = ("error", "warning", "info")
    report.issues.sort(key=lambda i: order.index(i.severity))
    return report


# Reports -------------------------------------------------------------------------


def document(cubes: CubeReport | None, steel: SteelReport | None, title: str) -> Doc:
    doc = Doc()
    doc.title(f"Cube and steel test results: {title}")
    issues = [*(cubes.issues if cubes else []), *(steel.issues if steel else [])]
    for severity, heading in (("error", "Failures and errors"), ("warning", "Things to check"), ("info", "Notes")):
        found = [i for i in issues if i.severity == severity]
        if found:
            doc.section(f"{heading} ({len(found)})")
            doc.bullets([[Bold(" ".join(p for p in (i.code, i.location) if p)), ": " if i.code or i.location else "", i.message]
                         for i in found])
    if cubes:
        doc.section("Concrete, by grade")
        doc.table(["Grade", "Samples", "Failed alone", "Invalid", "Groups of four passed", "Not yet in a group", "Std. deviation used"],
                  [[f"M{g.grade}", str(g.samples), str(g.failed), str(g.invalid),
                    f"{sum(x.passed for x in g.groups)} of {len(g.groups)}" + (" (small lot)" if any(x.small_lot for x in g.groups) else ""),
                    str(len(g.left)), "none" if g.sd is None else f"{qty_text(g.sd)} ({'yours' if g.sd_given else 'assumed'})"]
                   for g in cubes.grades], 6)
        groups = [(g.grade, n, x) for g in cubes.grades for n, x in enumerate(g.groups, start=1)]
        if groups:
            doc.section("Groups of results")
            doc.table(["Grade", "Group", "Cast from", "to", "Mean", "Needed", "Result"],
                      [[f"M{grade}", "small lot" if x.small_lot else str(n), _day(x.members[0].cube.cast), _day(x.members[-1].cube.cast),
                        _two(x.mean), qty_text(x.required), "pass" if x.passed else "FAIL"] for grade, n, x in groups], 3)
        doc.section("Every sample")
        doc.table(["Grade", "Where", "Age", "Cubes (N/mm2)", "Average", "Result"],
                  [[f"M{r.cube.grade}" if r.cube.grade else "-", _where(r.cube), str(r.cube.age or "-"),
                    ", ".join(qty_text(v) for v in r.cube.values) or "-", _two(r.mean) if r.mean is not None else "-",
                    VERDICTS[r.status] + (f": {'; '.join(r.notes)}" if r.notes else "")] for r in cubes.results])
    if steel:
        doc.section("Reinforcement bars")
        doc.table(["Bar", "Sample, lot", "Yield", "Tensile", "Elongation %", "kg/m", "Result"],
                  [[_bar_name(r.bar), ", ".join(p for p in (r.bar.sample, r.bar.heat, f"{r.bar.sheet} row {r.bar.row}") if p),
                    *(qty_text(v) if v is not None else "-" for v in (r.bar.proof, r.bar.tensile, r.bar.elongation, r.bar.mass)),
                    VERDICTS[r.status] + (f": {'; '.join(r.notes)}" if r.notes else "")] for r in steel.results])
    doc.section("What this is checked against, and what it cannot tell")
    doc.bullets([
        *([[f"Concrete: {CUBE_SOURCE}."]] if cubes else []),
        *([[f"Steel: {STEEL_SOURCE}."]] if steel else []),
        ["A contract can ask for more, and later amendments can change these figures. The engineer in charge decides."],
        ["It judges the figures as written. It cannot tell whether a cube or a bar was really tested, or came from this work."],
    ])
    return doc


def book(cubes: CubeReport | None, steel: SteelReport | None) -> bytes:
    """The same as an Excel file, to work through and to file."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    workbook = Workbook()
    workbook.remove(workbook.active)

    def sheet(title: str, header: list, rows: list, widths: list) -> None:
        tab = workbook.create_sheet(title)
        for r, row in enumerate([header, *rows], start=1):
            for c, value in enumerate(row, start=1):
                cell = tab.cell(r, c, value)
                if isinstance(value, str):
                    cell.data_type = "s"  # text from the input files is never a formula
                cell.alignment = Alignment(wrap_text=True, vertical="top")
                if r == 1:
                    cell.font, cell.fill = Font(bold=True), PatternFill("solid", fgColor="DDDDDD")
                elif isinstance(value, date):
                    cell.number_format = "dd-mm-yyyy"
        for c, width in enumerate(widths):
            tab.column_dimensions[chr(65 + c)].width = width
        tab.freeze_panes = "A2"
        tab.auto_filter.ref = tab.dimensions

    wanted = {"error": "Failure or error", "warning": "Check", "info": "Note"}
    sheet("To check", ["How serious", "Reference", "Where", "What", "Action taken"],
          [[wanted[i.severity], i.code, i.location, i.message, ""]
           for i in [*(cubes.issues if cubes else []), *(steel.issues if steel else [])]], [18, 14, 44, 90, 24])
    if cubes:
        sheet("Cube samples", ["Grade", "Location", "Sample", "Cast", "Tested", "Age", "Cube 1", "Cube 2", "Cube 3", "Average", "Result", "Why"],
              [[f"M{r.cube.grade}" if r.cube.grade else "", r.cube.location, r.cube.sample, r.cube.cast, r.cube.tested, r.cube.age,
                *(r.cube.values + [None] * 3)[:3], None if r.mean is None else r.mean.quantize(Decimal("0.01")),
                VERDICTS[r.status], "; ".join(r.notes)] for r in cubes.results],
              [8, 30, 12, 12, 12, 6, 9, 9, 9, 10, 10, 60])
        groups = [[f"M{g.grade}" + (" small lot" if x.small_lot else ""), x.members[0].cube.cast, x.members[-1].cube.cast,
                   len(x.members), x.mean.quantize(Decimal("0.01")), x.required, "pass" if x.passed else "FAIL"]
                  for g in cubes.grades for x in g.groups]
        if groups:
            sheet("Groups", ["Grade", "Cast from", "to", "Samples", "Mean", "Needed", "Result"], groups, [16, 12, 12, 9, 10, 10, 8])
        if cubes.pours:
            sheet("Sampling", ["Cast", "Grade", "Location", "Concrete m3", "Samples needed", "Samples recorded"],
                  [[p.cast, f"M{p.grade}", p.location, p.quantity, p.required, p.taken] for p in cubes.pours], [12, 8, 34, 12, 16, 16])
    if steel:
        sheet("Steel", ["Bar", "Sample", "Heat or batch", "Supplier", "Date", "Yield", "Tensile", "Elongation %", "kg per m", "Result", "Why"],
              [[_bar_name(r.bar), r.bar.sample, r.bar.heat, r.bar.supplier, r.bar.date, r.bar.proof, r.bar.tensile, r.bar.elongation,
                r.bar.mass, VERDICTS[r.status], "; ".join(r.notes)] for r in steel.results],
              [16, 12, 16, 20, 12, 9, 9, 12, 9, 10, 60])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
