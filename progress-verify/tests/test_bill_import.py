"""Reading BOQs and bills as people make them, and the step-by-step bill check. All data is made up."""

from __future__ import annotations

import io
import json
import re
import urllib.parse
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

from progress_verify import billing, importer, loaders
from progress_verify.loaders import Folder, InputError
from test_workbook_web import site  # noqa: F401  (the fixture: a running screen and a client for it)

FIXTURES = Path(__file__).parent / "fixtures"


def rows_book(path: Path, *rows: list, title: str = "Sheet1") -> Path:
    book = Workbook()
    sheet = book.active
    sheet.title = title
    for row in rows:
        sheet.append(row)
    book.save(path)
    return path


def school_boq(path: Path) -> Path:
    """Titles, sections, sub-items, numbering that starts again, a rate-only item, totals and notes."""
    book = Workbook()
    sheet = book.active
    sheet.title = "BOQ"
    for text in ("SAMPLE PUBLIC SCHOOL", "Bill of quantities"):
        sheet.append([text])
        sheet.merge_cells(start_row=sheet.max_row, start_column=1, end_row=sheet.max_row, end_column=6)
    sheet.append([])
    sheet.append(["S.No.", "Description of item", "Unit", "Quantity", "Rate (Rs.)", "Amount (Rs.)"])
    for row in (
        ["A", "CIVIL WORK"],
        [1, "Dismantling works"],
        ["1.1", "Dismantling of old floor", "sqm", 10, 100, 1000],
        ["1.2", "Carting away the debris", "trip", 5, 200, 1000],
        [2, "Concrete work of grade"],
        [None, "(a) 1:2:4 mix", "cum", 2, 5000, 10000],
        [None, "(b) 1:3:6 mix", "cum", "Rate Only", 4000],
        [None, "Sub Total", None, None, None, 12000],
        ["B", "PLUMBING"],
        [1, "UPVC pipe with all fittings, complete", "m", 30, 50, 1500],
        [None, "GST @ 18%", None, None, None, 2430],
        [None, "Grand Total", None, None, None, 15930],
        ["Notes:"],
        [1, "The rates include all leads and lifts"],
    ):
        sheet.append(row)
    make = book.create_sheet("Make list")
    make.append(["Sl", "Material", "Approved make"])
    make.append([1, "Cement", "Any"])
    book.save(path)
    return path


def test_a_boq_with_sections_sub_items_and_totals(tmp_path):
    read = importer.read(school_boq(tmp_path / "b.xlsx"))
    assert [line.code for line in read.lines] == ["1.1", "1.2", "2(a)", "2(b)", "B-1"]
    assert [line.qty for line in read.lines] == [10, 5, 2, 0, 30]
    assert read.lines[3].rate_only and read.lines[3].rate == 4000
    assert read.lines[2].description == "Concrete work of grade: (a) 1:2:4 mix"
    assert read.total == Decimal("13500.00")
    assert [(t.stated, t.agrees) for t in read.totals] == [(12000, True), (15930, True)]
    assert [s.name for s in read.sheets if s.used] == ["BOQ"]
    assert not read.warnings


def test_a_wrong_total_is_pointed_out(tmp_path):
    path = rows_book(tmp_path / "b.xlsx", ["Item", "Description", "Unit", "Qty", "Rate", "Amount"],
                     ["1", "Excavation in all kinds of soil", "cum", 10, 100, 1000], [None, "Total", None, None, None, 1500])
    read = importer.read(path)
    assert not read.totals[0].agrees and "differ from the sum" in read.warnings[0]


def test_the_government_portal_template(tmp_path):
    """The BOQ sits on a very hidden sheet, unused columns are hidden, and dummy rows lie far to the right."""
    book = Workbook()
    book.active.title = "Macros"
    book.active.append(["Please Enable Macros to View BoQ information"])
    sheet = book.create_sheet("BoQ1")
    sheet.sheet_state = "veryHidden"
    for row in (
        ["Item Rate BoQ"],
        ["NUMBER #", "TEXT #", "TEXT #", "NUMBER #", "TEXT #", "NUMBER #", "NUMBER", "NUMBER"],
        ["Sl. No.", "Item Description", "Item Code / Make", "Quantity", "Units", "Estimated Rate in Rs.", "BASIC RATE In Figures", "TOTAL AMOUNT"],
        [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0],
        [1, "PAINTING WORKS"],
        [1.01, "Scraping and painting walls with two coats", "item1", 100, "sqm", 0, 55.5, 5550],
        [1.1, "Painting steel doors with enamel, two coats", "item2", 20, "sqm", 0, 80, 1600],
        ["Total in Figures", None, None, None, None, None, None, 7150] + [None] * 12 + [4, "left-over template row", "item5", 10, "Nos"],
        ["Quoted Rate in Words", None, "INR Zero Only"],
    ):
        sheet.append(row)
    for row in (6, 7):
        sheet.cell(row, 1).number_format = "0.00"
    sheet.column_dimensions["F"].hidden = True
    book.save(tmp_path / "portal.xlsx")
    read = importer.read(tmp_path / "portal.xlsx")
    assert [(line.code, line.qty, line.rate) for line in read.lines] == [("1.01", 100, Decimal("55.5")), ("1.10", 20, 80)]
    assert [(t.stated, t.agrees) for t in read.totals] == [(7150, True)]
    assert "hidden sheet" in read.sheets[1].note


def test_the_old_xls_format():
    read = importer.read(FIXTURES / "old_format.xls")
    assert [(line.code, line.qty, line.rate) for line in read.lines] == [("1.09", 10, 20), ("1.10", 5, 30)]
    assert read.totals[0].agrees and read.total == 350


def test_files_that_cannot_be_read_say_why(tmp_path):
    (tmp_path / "scan.pdf").write_bytes(b"%PDF-1.4")
    with pytest.raises(InputError, match="spreadsheet it was made from"):
        importer.read(tmp_path / "scan.pdf")
    (tmp_path / "broken.xls").write_bytes(b"not a spreadsheet")
    with pytest.raises(InputError, match="save it as .xlsx"):
        importer.read(tmp_path / "broken.xls")
    with pytest.raises(InputError, match="No items were found"):
        importer.read(rows_book(tmp_path / "list.xlsx", ["Name", "Phone"], ["A", "1"]))


def test_columns_can_be_pointed_out_by_hand(tmp_path):
    path = rows_book(tmp_path / "odd.xlsx", ["Kaam", "Matra", "Dar"], ["Excavation", 10, 100])
    with pytest.raises(InputError):
        importer.read(path)
    read = importer.read(path, choose={"Sheet1": (1, {"description": 0, "qty": 1, "rate": 2})})
    assert [(line.description, line.qty, line.rate) for line in read.lines] == [("Excavation", 10, 100)]


# Bills --------------------------------------------------------------------

ITEMS = [  # item, description, unit, quantity, rate
    ("1.1", "Earth work in excavation by mechanical means in foundation trenches including dressing", "cum", 100, 250),
    ("1.2", "Providing and laying cement concrete 1:4:8 in foundation including curing", "cum", 20, 5000),
    ("2.1", "Providing wooden door shutter of 35 mm thickness with stainless steel hinges, block A", "nos", 4, 3000),
    ("2.2", "Providing wooden door shutter of 35 mm thickness with stainless steel hinges, block B", "nos", 4, 3000),
    ("3", "Clearing the site of rubbish and disposing it as directed", "job", 1, 900),
]


def boq_of(tmp_path: Path) -> dict:
    rows_book(tmp_path / "boq.xlsx", ["Item", "Description", "Unit", "Quantity", "Rate"], *[list(i) for i in ITEMS], title="BOQ")
    return loaders.load_boq(Folder(tmp_path).find("boq"))


def test_a_bill_with_its_own_line_numbers(tmp_path):
    boq = boq_of(tmp_path)
    lines = [["S.No", "Particulars", "UOM", "BOQ Qty", "Previous Qty", "Present Qty", "Cumulative Qty", "Rate", "Present Amount"]]
    for number, (_, text, unit, qty, rate) in enumerate([ITEMS[4], ITEMS[0], ITEMS[1], ITEMS[2]], start=1):
        lines.append([number, text[:60], unit, qty, 0, 1, 1, rate, rate])
    lines += [[None, "Sub Total", None, None, None, None, None, None, 9150], [None, "GST @ 18%", None, None, None, None, None, None, 1647],
              [None, "Grand Total", None, None, None, None, None, None, 10797]]
    read = importer.read(rows_book(tmp_path / "bill.xlsx", *lines), bill=True)
    assert all(t.agrees for t in read.totals) and len(read.totals) == 2 and read.total == 9150
    found = [(line.code, code, how) for line, code, how in importer.match(read, boq)]
    # The bill's "3" is its third line, the BOQ's item 3 is its first: numbers are not to be trusted here.
    assert [code for _, code, _ in found] == ["3", "1.1", "1.2", None]
    assert "could be item 2.1 or item 2.2" in found[3][2]


def test_a_bill_that_keeps_the_boq_numbers(tmp_path):
    boq = boq_of(tmp_path)
    book = Workbook()
    sheet = book.active
    sheet.append(["RA Bill 2"])
    sheet.append(["Item No.", "Description of work", "Unit", "Rate", "Quantity", None, None, "Amount", None, None])
    sheet.append([None, None, None, None, "Upto previous bill", "Since previous bill", "Total upto date", "Upto previous bill", "This bill", "Upto date"])
    for column in (1, 2, 3, 4):
        sheet.merge_cells(start_row=2, start_column=column, end_row=3, end_column=column)
    sheet.merge_cells("E2:G2")
    sheet.merge_cells("H2:J2")
    sheet.append(["1.1", "Excavation", "cum", 250, 10, 5, 15, 2500, 1250, 3750])
    sheet.append(["1.2", "PCC", "cum", 5000, 0, 2, 2, 0, 10000, 10000])
    sheet.append(["2.1", "Flush door with frame", "nos", 3500, 0, 1, 1, 0, 3500, 3500])
    sheet.append([None, "Total", None, None, None, None, None, 2500, 14750, 17250])
    book.save(tmp_path / "bill.xlsx")
    read = importer.read(tmp_path / "bill.xlsx", bill=True)
    assert [(l.bill["qty_previous"], l.bill["qty_this"], l.bill["qty_cumulative"]) for l in read.lines] == [(10, 5, 15), (0, 2, 2), (0, 1, 1)]
    assert read.totals[0].agrees and read.total == 14750
    assert [(code, how) for _, code, how in importer.match(read, boq)] == [
        ("1.1", "number"), ("1.2", "number"), ("2.1", importer.UNSURE)]


def test_an_unmatched_line_is_not_taken_for_the_item_with_its_number(tmp_path):
    boq = boq_of(tmp_path)
    read = importer.read(rows_book(tmp_path / "bill.xlsx", ["Item", "Description", "Qty this bill", "Rate"],
                                   ["3", "Supplying ceiling fans of 1200 mm sweep", 6, 2000]), bill=True)
    matched = importer.match(read, boq)
    assert matched[0][1] is None
    importer.write_claim(matched, boq, tmp_path / "claim.csv")
    assert loaders.load_claim(Folder(tmp_path).find("claim"))[0].code == "3 (bill row 2)"


def test_a_boq_without_rates_is_not_accepted(tmp_path):
    path = rows_book(tmp_path / "b.xlsx", ["Item", "Description", "Unit", "Qty", "Rate", "Amount"], ["1", "Excavation", "cum", 5, None, 0])
    read = importer.read(path)
    assert "no rates" in read.warnings[0]
    with pytest.raises(InputError, match="no rates"):
        billing.use_boq(tmp_path, read)


# Through the screen --------------------------------------------------------


def worked_out(sheet, ref: str) -> Decimal:
    """A cell's value, calculating the few kinds of formula the certificate uses."""
    value = sheet[ref].value
    if not (isinstance(value, str) and value.startswith("=")):
        return Decimal(str(value or 0))
    formula = re.sub(r"SUM\(([A-Z]+)(\d+):[A-Z]+(\d+)\)",
                     lambda m: "(" + "+".join(f"{m[1]}{row}" for row in range(int(m[2]), int(m[3]) + 1)) + ")", value[1:])
    formula = re.sub(r"ROUND|[A-Z]+\d+|(?<![\w.])\d+(?:\.\d+)?",
                     lambda m: "rounded" if m[0] == "ROUND" else f"cell('{m[0]}')" if m[0][0].isalpha() else f"Decimal('{m[0]}')", formula)
    return eval(formula, {"cell": lambda name: worked_out(sheet, name), "Decimal": Decimal,
                          "rounded": lambda x, places: x.quantize(Decimal(1).scaleb(-int(places)), rounding=ROUND_HALF_UP)})


def send(client, kind: str, filename: str, content: bytes) -> str:
    mark = "----bill"
    body = b""
    for name, value in (("token", client.token), ("name", "Work"), ("kind", kind)):
        body += f'--{mark}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
    body += (f'--{mark}\r\nContent-Disposition: form-data; name="files"; filename="{filename}"\r\n\r\n').encode()
    body += content + f"\r\n--{mark}--\r\n".encode()
    status, headers, _ = client.ask("POST", "/bill/upload", body, {"Content-Type": f"multipart/form-data; boundary={mark}"})
    assert status == 303
    return urllib.parse.unquote_plus(headers["Location"])


def use_form(client, where: str, **changes) -> str:
    """Open the preview and press its "Use" button, as a person would."""
    status, page = client.get(where.replace(" ", "%20"))
    assert status == 200, page
    form = re.search(r'<form method="post" action="/bill/use".*?</form>', page, re.S)[0]
    fields = {m[1]: m[2].replace("&amp;", "&") for m in re.finditer(r'<input[^>]*?name="([^"]+)"[^>]*?value="([^"]*)"', form)}
    fields.pop("token")
    fields.update(changes)
    return client.post("/bill/use", **fields)[1]


def test_a_bill_checked_on_the_screen_from_start_to_finish(site, tmp_path):  # noqa: F811
    client, app = site
    client.post("/project/new", name="Work")
    folder = app.projects / "Work"
    status, page = client.get("/bill?name=Work")
    assert status == 200 and page.count("Not done yet") == 3

    where = send(client, "boq", "school boq.xlsx", school_boq(tmp_path / "b.xlsx").read_bytes())
    assert "What was read: BOQ" in client.get(where.replace(" ", "%20"))[1]
    assert "BOQ loaded: 5 items, 13,500.00" in use_form(client, where)

    heading = ["Item No", "Description", "Unit", "Rate", "Qty previous bill", "Qty this bill", "Qty up to date", "Amount this bill"]
    bill = rows_book(tmp_path / "bill.xlsx", heading,
                     ["1.1", "Dismantling of old floor", "sqm", 100, 0, 8, 8, 800],
                     ["1.2", "Carting away the debris", "trip", 200, 0, 5, 5, 1000],
                     ["2(a)", "1:2:4 mix", "cum", 5000, 0, 2, 2, 10000],
                     ["B-1", "UPVC pipe <script>alert(1)</script>", "m", 50, 0, 30, 30, 1500],
                     ["E-1", "Extra painting of the gate", "sqm", 40, 0, 10, 10, 400]).read_bytes()
    where = send(client, "claim", "ra1.xlsx", bill)
    page = client.get(where.replace(" ", "%20"))[1]
    assert "<script>alert" not in page
    assert "1 line(s) need your eye" in page
    assert "5 lines, 13,700.00 claimed" in use_form(client, where)

    status, _, data = client.ask("GET", "/bill/sheet?name=Work")
    sheet_book = load_workbook(io.BytesIO(data))
    sheet = sheet_book["Measurements"]
    done = {"1.1": 6, "1.2": 5, "2(a)": 2}
    for row in sheet.iter_rows(min_row=2):
        row[5].value = done.get(row[0].value)
    buffer = io.BytesIO()
    sheet_book.save(buffer)
    assert "3 entries for 3 item(s)" in send(client, "measurements", "filled.xlsx", buffer.getvalue())

    assert "date the bill's work runs up to" in client.post("/bill/terms", name="Work", bill_no="1")[1]
    saved = client.post("/bill/terms", name="Work", bill_no="1", period_to="2026-11-30", tender_pct="10",
                        tender_side="below", retention_pct="5", tax_pct="18%", TDS="2")[1]
    assert "Terms saved" in saved
    assert json.loads((folder / "contract.json").read_text())["tender_pct"] == "-10"
    assert "Checked" in client.post("/bill/check", name="Work")[1]

    result = billing.certify(folder)
    assert (result.claimed_gross, result.certified_gross, result.tender) == (13700, 11600, -1160)
    assert result.net == Decimal("11588.40")  # 10440 + 18% - 5% retention - 2% TDS
    page = client.get("/bill?name=Work")[1]
    assert "11,588.40" in page and "Payment certificate (Excel)" in page
    assert "Tender percentage (10% below BOQ rates)" in client.get("/download?name=Work&file=report.html")[1]

    status, headers, data = client.ask("GET", "/bill/certificate?name=Work")
    assert status == 200 and "certificate.xlsx" in headers["Content-Disposition"]
    certificate = load_workbook(io.BytesIO(data))["Certificate"]
    net = next(row for row in certificate.iter_rows() if row[9].value == "Net payable")
    assert worked_out(certificate, net[10].coordinate) == result.net
    assert not any(cell.data_type == "f" for row in certificate.iter_rows() for cell in row[:4])

    assert "Bill 1 closed" in client.post("/bill/carry", name="Work")[1]
    assert not (folder / "claim.csv").exists() and (folder / "certified_previous.csv").exists()
    assert list((folder / "sources").glob("certificate-bill-1.xlsx"))
    assert "The last bill is closed" in client.get("/bill?name=Work")[1]

    # The same bill sent in again is not paid again.
    use_form(client, send(client, "claim", "ra1-again.xlsx", bill))
    client.post("/bill/terms", name="Work", bill_no="2", period_to="2026-12-15", tender_pct="10", tender_side="below")
    again = billing.certify(folder)
    assert again.certified_gross == 0 and again.net == 0
    assert any("certified before" in issue.message for issue in again.issues if issue.severity == "error")


def test_the_preview_only_reads_files_of_its_project(site):  # noqa: F811
    client, app = site
    client.post("/project/new", name="Work")
    (app.projects / "Work" / "contract.json").write_text("{}")
    for bad in ("../contract.json", "..%2Fcontract.json", "nothing.xlsx"):
        status, page = client.get(f"/bill/preview?name=Work&kind=boq&file={bad}")
        assert status == 404 and "upload it again" in page
    assert client.get("/bill?name=..")[0] == 404
    assert client.ask("POST", "/bill/terms", "name=Work&period_to=2026-01-01",
                      {"Content-Type": "application/x-www-form-urlencoded"})[0] == 403
    assert "Choose one file" in client.post("/bill/upload", name="Work", kind="boq")[1]
    assert "A PDF or photograph cannot be read" in send(client, "boq", "boq.pdf", b"%PDF")


def test_a_percentage_rate_bill_that_shows_the_reduced_rates(tmp_path):
    rows_book(tmp_path / "boq.xlsx", ["Item", "Description", "Unit", "Quantity", "Rate"], ["1", "Plaster", "sqm", 100, 200], title="BOQ")
    (tmp_path / "contract.json").write_text(json.dumps({"tender_pct": "-10"}))
    (tmp_path / "bill.json").write_text(json.dumps({"period_to": "2026-10-31"}))
    (tmp_path / "claim.csv").write_text("item,qty this,rate,amount this\n1,10,180,1800\n")
    (tmp_path / "measurements.csv").write_text("item,location,qty,date\n1,Hall,10,2026-10-01\n")
    result = billing.certify(tmp_path)
    assert (result.claimed_gross, result.certified_gross, result.net) == (2000, 2000, 1800)
    assert not [i for i in result.issues if i.severity == "error"]
