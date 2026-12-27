"""Cube and reinforcement test results against IS 456 and IS 1786. The expected figures are worked
out by hand from the standards' own tables, and every name and result here is made up."""

from __future__ import annotations

import csv
import io
import re
import urllib.parse
from datetime import date, datetime
from decimal import Decimal
from html import unescape
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

from progress_verify import labchecks, labresults, standards
from progress_verify.loaders import InputError
from test_workbook_web import site  # noqa: F401  (the fixture: a running screen and a client for it)

D = Decimal
TODAY = date(2026, 12, 1)


def day(n: int, month: int = 3) -> datetime:
    return datetime(2026, month, n)


def test_figures_of_the_standards():
    # IS 456 Table 11: the greater of fck + 0.825 x SD (to the nearest 0.5) and fck + 3.
    assert standards.mean_required(20) == D("23.5")  # 20 + 3.3
    assert standards.mean_required(25) == D("28.5")  # 25 + 3.3
    assert standards.mean_required(30) == 34  # 30 + 4.125
    assert standards.mean_required(25, D("2")) == 28  # 25 + 1.65 is less than 25 + 3
    assert standards.mean_required(55) == 58  # no assumed deviation above M50
    assert standards.individual_required(25) == 22
    # Clause 15.2.2.
    assert [standards.samples_required(D(v)) for v in (1, 5, 6, 15, 16, 30, 31, 50, 51, 100, 101)] == [1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6]
    # Clause 15.4: no cube more than 15% from the average.
    assert standards.spread_ok([D(26), D(30), D(34)])[0]
    assert not standards.spread_ok([D("33.78"), D("22.22"), D("31.11")])[0]
    # IS 1786 Table 3 as amended, and Tables 1 and 2.
    steel = standards.STEEL["Fe500D"]
    assert (steel.proof_min, steel.ratio_min, steel.tensile_min, steel.elongation_min, steel.uniform_min) == (500, D("1.10"), 565, 16, 5)
    assert standards.STEEL["Fe415S"].proof_max == 540 and standards.STEEL["Fe500S"].proof_max == 625
    assert standards.MASS_PER_METRE[12] == D("0.888") and standards.mass_tolerance(12) == (5, 6)


def long_register(path: Path) -> Path:
    """One cube a row, sample details in merged cells, loads in kN, marks A, B, C."""
    book = Workbook()
    sheet = book.active
    sheet.title = "Cube register"
    sheet.append(["A Made Up Builder"])
    sheet.append(["CUBE TEST REGISTER"])
    sheet.append([])
    sheet.append(["S.No", "Date of Casting", "Location", "Grade", "Qty (cum)", "Cube Mark", "Date of Testing", "Age (days)",
                  "Load (kN)", "Compressive Strength (N/mm2)", "Average", "Remarks"])

    def sample(n, cast, location, qty, tested, loads):
        start = sheet.max_row + 1
        for i, load in enumerate(loads):
            sheet.append([n if i == 0 else None, cast if i == 0 else None, location if i == 0 else None, "M25" if i == 0 else None,
                          qty if i == 0 else None, "ABC"[i], tested if i == 0 else None, 28 if i == 0 else None, load,
                          round(load / 22.5, 2), round(sum(loads) / 3 / 22.5, 2) if i == 0 else None, "Pass" if i == 0 else None])
        for column in (1, 2, 3, 4, 5, 7, 8, 11, 12):
            sheet.merge_cells(start_row=start, end_row=start + 2, start_column=column, end_column=column)

    sample(1, day(2), "Footing", 18, day(30), [720, 700, 710])
    sample(2, day(5), "Columns", 9, day(2, 4), [690, 640, 660])
    sample(3, day(9), "Plinth beam", 4, day(6, 4), [560, 540, 550])
    sample(4, day(12), "Slab one", 4, day(9, 4), [760, 500, 700])  # 33.78, 22.22, 31.11: invalid
    sample(5, day(16), "Slab two", 4, day(13, 4), [650, 655, 660])
    sample(6, day(19), "Stairs", 4, day(16, 4), [720, 700, 710])  # the footing's figures again
    book.save(path)
    return path


def test_one_cube_a_row(tmp_path):
    read = labresults.read(long_register(tmp_path / "cubes.xlsx"), "cubes")
    assert [s.location for s in read.items] == ["Footing", "Columns", "Plinth beam", "Slab one", "Slab two", "Stairs"]
    assert read.items[0].values == [D("32.00"), D("31.11"), D("31.56")]
    assert (read.items[0].grade, read.items[0].age, read.items[0].cast, read.items[0].quantity) == (25, 28, date(2026, 3, 2), 18)
    report = labchecks.check_cubes(read.items, today=TODAY)
    assert [r.status for r in report.results] == ["pass", "pass", "pass", "invalid", "pass", "pass"]
    # The valid samples in casting order: (31.56 + 29.48 + 24.44 + 29.11) / 4 = 28.65, at least 28.5.
    (grade,) = report.grades
    assert [(round(g.mean, 2), g.required, g.passed) for g in grade.groups] == [(D("28.65"), D("28.5"), True)]
    assert (grade.samples, grade.invalid, grade.failed, len(grade.left)) == (6, 1, 0, 1)
    said = [i.message for i in report.issues]
    assert any("Invalid sample" in m for m in said)
    assert any("18 m3" in m and "needs 3 sample(s); 1 recorded" in m for m in said)
    assert any("same three strengths" in m for m in said)


def test_seven_and_twenty_eight_days_side_by_side(tmp_path):
    book = Workbook()
    sheet = book.active
    sheet.append(["Sl No", "Date of casting", "Member", "Grade", "Qty m3", "7 days strength (N/mm2)", None, None, None,
                  "28 days strength (N/mm2)", None, None, None])
    sheet.append([None, None, None, None, None, "1", "2", "3", "Avg", "1", "2", "3", "Avg"])
    for column in (1, 2, 3, 4, 5):
        sheet.merge_cells(start_row=1, end_row=2, start_column=column, end_column=column)
    sheet.merge_cells("F1:I1")
    sheet.merge_cells("J1:M1")
    for i, full in enumerate(((37, 36, 38), (36, 35, 37), (33, 32, 34), (34, 33, 35)), start=1):
        sheet.append([i, day(3), "Raft", "M30", 120, 24, 23, 25, 24, *full, sum(full) / 3])
    sheet.append([5, day(1, 9), "Wall", "M30", 10, 22, 22, 22, 22])
    book.save(tmp_path / "wide.xlsx")
    read = labresults.read(tmp_path / "wide.xlsx", "cubes")
    full = [s for s in read.items if s.age == 28]
    assert [s.values for s in full][0] == [37, 36, 38] and len(full) == 4 and len(read.items) == 9
    report = labchecks.check_cubes(read.items, today=TODAY)
    (grade,) = report.grades
    assert [(g.mean, g.required, g.passed) for g in grade.groups] == [(35, 34, True)]  # (37+36+33+34)/4
    said = [i.message for i in report.issues]
    assert any("120 m3" in m and "needs 6 sample(s); 4 recorded" in m for m in said)  # 4 + 70/50 rounded up
    assert any("No 28-day result" in m for m in said)
    # The same four fail when the established deviation asks for more: 30 + 0.825 x 8 = 36.6, taken as 36.5.
    strict = labchecks.check_cubes(read.items, sds={30: D(8)}, today=TODAY)
    assert not strict.grades[0].groups[0].passed


def test_a_laboratory_form_with_the_details_above_the_table(tmp_path):
    """The layout of a municipal laboratory's cube test form, filled with made-up entries."""
    book = Workbook()
    sheet = book.active
    for row in [["CEMENT CONCRETE CUBES TEST"], ["1.", "Name of Work", ":-", "A wall"], ["2.", "Details from where sample is collected :-", "", "Footing"],
                ["8.", "Date of Casting", ":-", datetime(2026, 2, 2)], ["9.", "Date of Testing", ":-", "02/03/2026"], ["10.", "Age of Days", ":-", "28"],
                ["11.", "Mix/ Grading of Cement Concrete", ":-", "M25"], ["14.", "Size of Specimens", ":-", "150mm cubes"],
                ["Certified that the cubes represent 12 cum of concrete."], ["RESULTS OF TEST"],
                ["Mark", "Sr. No.", "Wt. of the Specimen in Kgs", "Load in KN", "Days Compressive strength in N/mm2", "Average Strength in N/mm2"],
                ["F-1", "1.", 8.2, 640, 28.44, 29.04], [None, "2.", 8.3, 660, 29.33], [None, "3.", 8.1, 660, 29.33], [None, "4."]]:
        sheet.append(row)
    book.save(tmp_path / "form.xlsx")
    (sample,) = labresults.read(tmp_path / "form.xlsx", "cubes").items
    assert (sample.location, sample.grade, sample.cast, sample.tested, sample.age) == ("Footing", 25, date(2026, 2, 2), date(2026, 3, 2), 28)
    assert sample.values == [D("28.44"), D("29.33"), D("29.33")] and sample.quantity == 12 and sample.sample == "F-1"


def test_loads_in_a_csv_without_merged_cells(tmp_path):
    with (tmp_path / "loads.csv").open("w", newline="") as handle:
        out = csv.writer(handle)
        out.writerow(["Pour date", "Element", "Grade of concrete", "28 days load (kN)", "", "", "Remarks"])
        out.writerow(["", "", "", "1", "2", "3", ""])
        out.writerow(["02/04/2026", "Beam one", "M20", "540", "560", "550", "ok"])
    read = labresults.read(tmp_path / "loads.csv", "cubes")
    (sample,) = read.items
    assert sample.values == [D("24.00"), D("24.89"), D("24.44")]  # load x 1000 / (150 x 150)
    assert sample.cast == date(2026, 4, 2) and any("150 mm cubes were assumed" in w for w in read.warnings)


def cube_sheet(path: Path, rows: list, header=("Date of casting", "Date of testing", "Location", "Grade", "Qty m3",
                                               "Cube 1", "Cube 2", "Cube 3", "Remarks")) -> Path:
    book = Workbook()
    sheet = book.active
    sheet.append(list(header))
    for row in rows:
        sheet.append(row)
    for cells in sheet.iter_rows():
        for cell in cells:
            if isinstance(cell.value, str):
                cell.data_type = "s"  # typed text, even when it looks like a formula
    book.save(path)
    return path


def test_failures_and_results_that_cannot_be_right(tmp_path):
    path = cube_sheet(tmp_path / "bad.xlsx", [
        [day(2), day(30), "Low", "M25", None, 21, 21.5, 21, "OK"],  # 21.17, below 22
        [day(3), day(10), "Early", "M25", None, 30, 30, 31, None],  # "28-day" result after a week
        [day(9), day(1), "Backwards", "M25", None, 30, 31, 30, None],
    ], header=("Date of casting", "Date of testing", "Location", "Grade", "Qty m3", "28 days cube 1", "28 days cube 2",
               "28 days cube 3", "Remarks"))
    report = labchecks.check_cubes(labresults.read(path, "cubes").items, today=TODAY)
    said = " | ".join(f"{i.severity}: {i.location.split(',')[0]}: {i.message}" for i in report.issues)
    assert "error: Low: Failed: 21.17 N/mm2 is below 22" in said
    assert "Low: The register says 'OK', but the result fails" in said
    assert "Early: The 28-day result is dated 7 day(s) after casting" in said
    assert "Backwards: Dated as tested on 01-03-2026, before it was cast" in said
    future = labchecks.check_cubes(labresults.read(path, "cubes").items, today=date(2026, 3, 1))
    assert any(i.message == "A date in the future" for i in future.issues)


def test_a_small_lot(tmp_path):
    path = cube_sheet(tmp_path / "small.xlsx", [
        [day(2), day(30), "Kerb", "M20", 8, 24, 24.5, 25, None],
        [day(3), day(31), "Drain", "M20", 8, 17.5, 17.5, 17.5, None],
    ])
    report = labchecks.check_cubes(labresults.read(path, "cubes").items, today=TODAY)
    (grade,) = report.grades
    (group,) = grade.groups
    assert group.small_lot and group.required == 24 and group.mean == D("21") and not group.passed
    assert any("fck - 2 = 18" in i.message for i in report.issues)  # 17.5 is between 17 and 18
    # With more than 30 m3, or no quantity written, the rule is not applied.
    path = cube_sheet(tmp_path / "big.xlsx", [[day(2), day(30), "Kerb", "M20", 40, 24, 24.5, 25, None]])
    report = labchecks.check_cubes(labresults.read(path, "cubes").items, today=TODAY)
    assert report.grades[0].groups == [] and any("not possible yet" in i.message for i in report.issues)


def steel_register(path: Path) -> Path:
    book = Workbook()
    sheet = book.active
    sheet.title = "Steel"
    sheet.append(["Reinforcement test register"])
    sheet.append(["S.No", "Date", "Dia (mm)", "Grade", "Heat No", "0.2% Proof stress (N/mm2)", "Ultimate tensile strength (N/mm2)",
                  "Elongation (%)", "Total elongation at max force (%)", "Weight per metre (kg/m)", "Bend test", "Rebend test", "Remarks"])
    sheet.append([1, day(2), 8, "Fe 500D", "H1", 545, 640, 18.5, 7.1, 0.385, "Passed", "Passed", "OK"])
    sheet.append([2, day(2), 12, "Fe 500D", "H2", 492, 600, 17, 6, 0.880, "Passed", "Passed", "OK"])
    sheet.append([3, day(4), 16, "Fe500D", "H3", 530, 570, 16, 5.5, 1.45, "No crack", "No crack", "OK"])
    sheet.append([4, day(4), 20, "TMT 500D", "H4", 540, 640, 15, None, 2.52, "OK", "Cracked", ""])
    sheet.append([5, day(6), "25 mm", "Fe-415", "H5", 450, 520, 15, None, 3.80, "OK", "OK", ""])
    sheet.append([6, day(6), 10, "CRS", "H6", 450, 520, 15, None, 0.61, "OK", "OK", ""])
    book.save(path)
    return path


def test_reinforcement(tmp_path):
    read = labresults.read(steel_register(tmp_path / "steel.xlsx"), "steel")
    assert [(b.dia, b.grade) for b in read.items] == [(8, "Fe500D"), (12, "Fe500D"), (16, "Fe500D"), (20, "Fe500D"), (25, "Fe415"), (10, "CRS")]
    assert any("CRS" in w for w in read.warnings)
    report = labchecks.check_steel(read.items, today=TODAY)
    assert [r.status for r in report.results] == ["pass", "fail", "fail", "fail", "pass", "check"]
    said = " | ".join(i.message for i in report.issues)
    assert "yield stress 492 is below 500" in said
    assert "tensile to yield ratio 1.08 is below 1.10" in said  # 570 / 530
    assert "8.2% under the 1.58 of a 16 mm bar" in said  # (1.45 - 1.58) / 1.58, and one sample may be 6% under
    assert "elongation 15% is below 16%" in said and "rebend test: Cracked" in said
    assert "The register says 'OK', but the bar fails" in said


def test_weight_from_a_sample_and_missing_properties(tmp_path):
    with (tmp_path / "weights.csv").open("w", newline="") as handle:
        out = csv.writer(handle)
        out.writerow(["TMT bars Fe 500D - site results"])
        out.writerow(["Sample ID", "Bar size", "Sample length (mm)", "Sample weight (gm)", "Yield load (kN)", "Yield strength MPa"])
        out.writerow(["S1", "12", "600", "498", "62", "550"])  # 0.830 kg/m: 6.5% under 0.888
        out.writerow(["S2", "10", "600", "370", "43", "548"])  # 0.617: exact
    read = labresults.read(tmp_path / "weights.csv", "steel")
    assert [b.mass for b in read.items] == [D("0.830"), D("0.617")]
    report = labchecks.check_steel(read.items, today=TODAY)
    assert [r.status for r in report.results] == ["fail", "incomplete"]
    assert "no tensile strength, elongation recorded" in report.results[1].notes


def test_columns_pointed_out_by_hand_and_clear_refusals(tmp_path):
    path = cube_sheet(tmp_path / "odd.xlsx", [[day(2), "Footing", "M25", 30, 31, 32]], header=("D", "Where", "G", "X", "Y", "Z"))
    with pytest.raises(InputError, match="Nothing was read"):
        labresults.read(path, "cubes")
    chosen = {"Sheet": (1, {"cast": 0, "location": 1, "grade": 2, "c1": 3, "c2": 4, "c3": 5})}
    assert labresults.read(path, "cubes", chosen).items[0].values == [30, 31, 32]


def upload(client, kind: str, path: Path) -> str:
    mark = "----lab"
    body = b""
    for name, value in (("token", client.token), ("name", "Site"), ("kind", kind)):
        body += f'--{mark}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
    body += f'--{mark}\r\nContent-Disposition: form-data; name="files"; filename="{path.name}"\r\n\r\n'.encode()
    body += path.read_bytes() + f"\r\n--{mark}--\r\n".encode()
    status, headers, _ = client.ask("POST", "/lab/upload", body, {"Content-Type": f"multipart/form-data; boundary={mark}"})
    assert status == 303
    return urllib.parse.unquote_plus(headers["Location"])


def use(client, where: str) -> str:
    status, page = client.get(where.replace(" ", "%20"))
    assert status == 200, page
    form = re.search(r'<form method="post" action="/lab/use".*?</form>', page, re.S)[0]
    fields = {m[1]: unescape(m[2]) for m in re.finditer(r'<input[^>]*?name="([^"]+)"[^>]*?value="([^"]*)"', form)}
    fields.pop("token")
    return client.post("/lab/use", **fields)[1]


def test_checked_on_the_screen(site, tmp_path):  # noqa: F811
    client, app = site
    client.post("/project/new", name="Site")
    path = cube_sheet(tmp_path / "register.xlsx", [
        [day(2), day(30), '=HYPERLINK("http://x","<script>alert(1)</script>")', "M25", None, 20, 20, 20, "ok"]])
    assert "Concrete cube results loaded: 1 result(s)" in use(client, upload(client, "cubes", path))
    assert "Reinforcement bar results loaded: 6" in use(client, upload(client, "steel", steel_register(tmp_path / "steel.xlsx")))
    assert "not a standard deviation" in client.post("/lab/settings", name="Site", sd="M25=40")[1]
    assert "Saved" in client.post("/lab/settings", name="Site", sd="M25=3.2")[1]
    assert "Checked" in client.post("/lab/check", name="Site")[1]
    page = client.get("/lab?name=Site")[1]
    assert "failure(s) or error(s)" in page and "<script>alert" not in page and "IS 456" in page
    status, _, data = client.ask("GET", "/lab/excel?name=Site")
    assert status == 200
    book = load_workbook(io.BytesIO(data))
    assert book.sheetnames == ["To check", "Cube samples", "Steel"]
    cell = book["Cube samples"]["B2"]
    assert cell.value.startswith("=HYPERLINK") and cell.data_type == "s"  # text, not a formula
    status, report = client.get("/lab/report?name=Site")
    assert status == 200 and "What this is checked against" in report and "<script>alert" not in report
    assert "/lab?name=Site" in client.get("/project?name=Site")[1]
