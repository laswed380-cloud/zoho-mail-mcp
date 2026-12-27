"""Purchase registers as accounting programs export them, and the purchase check on the screen. All data is made up."""

from __future__ import annotations

import io
import json
import re
import urllib.parse
from datetime import date, datetime
from decimal import Decimal
from html import unescape
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

from progress_verify import buying, importer, registers
from progress_verify.invoicechecks import Invoice, check_digit, check_invoices, gstin_problem
from progress_verify.loaders import InputError
from test_bill_import import rows_book
from test_workbook_web import site  # noqa: F401  (the fixture: a running screen and a client for it)


def gstin(body: str) -> str:
    return body + check_digit(body)


ALPHA, BHARAT = gstin("08AAACA1111B1Z"), gstin("27AAACB2222C1Z")


@pytest.mark.parametrize("number, wrong", [
    ("27AAPFU0939F1ZV", ""),  # the usual published examples
    ("06AAGCH6000C1Z9", ""),
    ("27AAPFU0939F1ZW", "check digit"),
    ("27AAPFU0993F1ZV", "check digit"),  # two figures swapped
    ("55AAPFU0939F1ZV", "not a state code"),
    ("27AAPFU0939F1Z", "14 characters"),
    ("27AAPF00939F1ZV", "not in the form"),
])
def test_gstin(number, wrong):
    problem = gstin_problem(number)
    assert (wrong in problem) if wrong else problem == ""


# Reading ---------------------------------------------------------------------


def tally(path: Path, grand_total: int | None = None) -> Path:
    """A columnar purchase register: the company above the headings, a line per voucher and its items below."""
    book = Workbook()
    sheet = book.active
    sheet.title = "Purchase Register"
    for text in ("Sample Constructions Pvt Ltd", "12 Station Road", "Purchase Register", "1-Apr-26 to 30-Jun-26"):
        sheet.append([text])
    sheet.append(["Date", "Particulars", "Voucher Type", "Voucher No.", "Supplier Invoice No.", "Supplier Invoice Date", "GSTIN/UIN",
                  "Quantity", "Rate", "Value", "Gross Total", "Purchase @18%", "Input CGST", "Input SGST", "Input IGST"])
    total = 0

    def voucher(day, party, invoice, number, items, cgst=0, sgst=0, igst=0, kind="Purchase"):
        nonlocal total
        value = sum(q * r for _, q, r, _ in items)
        total += value
        sheet.append([datetime(2026, 5, day), party, kind, len(sheet["A"]), invoice, datetime(2026, 5, day), number, None, None,
                      value, value + cgst + sgst + igst, value, cgst or None, sgst or None, igst or None])
        for name, qty, rate, unit in items:
            sheet.append([None, name, None, None, None, None, None, qty, rate, qty * rate])
            sheet.cell(sheet.max_row, 8).number_format = f'0.000" {unit}"'
            sheet.cell(sheet.max_row, 9).number_format = f'0.00"/{unit}"'

    voucher(5, "Alpha Cement Traders", "AC/101", ALPHA, [("Cement OPC 53 Grade (50 Kg Bag)", 200, 380, "Bags")], 6840, 6840)
    voucher(12, "Bharat Steels", "BS-77", BHARAT, [("TMT Bar Fe500D 12mm", 5, 61000, "MT"), ("TMT Bar Fe500D 16mm", 2, 60500, "MT")],
            igst=76680)
    voucher(20, "Alpha Cement Traders", "AC/118", ALPHA, [("Cement OPC 53 Grade (50 Kg Bag)", 100, 395, "Bags")], 3555, 3555)
    voucher(20, "Alpha Cement Traders", "AC-0118", ALPHA, [("Cement OPC 53 Grade (50 Kg Bag)", 100, 395, "Bags")], 3555, 3555)
    voucher(25, "Gamma Sand", "G-9", "08AAACG3333D1Z0", [("River Sand", 40, 1200, "CUM")], 1200, 1100)
    sheet.append([None, "Grand Total", None, None, None, None, None, None, None, grand_total or total])
    book.save(path)
    return path


def orders_book(path: Path) -> Path:
    return rows_book(
        path, ["PURCHASE ORDER REGISTER"], [],
        ["PO No.", "PO Date", "Supplier Name", "Item Description", "Qty", "UOM", "Rate", "Delivery Date"],
        ["PO-1", "01-05-2026", "M/s Alpha Cement Traders", "OPC 53 grade cement, 50 kg bag", 300, "Bags", 380, "15-05-2026"],
        ["PO-2", "10-05-2026", "Bharat Steels", "TMT bar 12 mm Fe 500D", 5, "MT", 61000, "25-05-2026"],
        ["PO-2", "10-05-2026", "Bharat Steels", "TMT bar 16 mm Fe 500D", 2, "MT", 60500, "25-05-2026"],
        ["PO-3", "28-05-2026", "Gamma Sand", "Sand from the river bed, washed", 40, "CUM", 1200, None])


def grn_book(path: Path) -> Path:
    return rows_book(
        path, ["GRN No", "GRN Date", "PO No", "Vendor", "Material", "UOM", "Received Qty", "Accepted Qty"],
        ["GRN-1", "06-05-2026", "PO-1", "Alpha Cement Traders", "OPC 53 grade cement, 50 kg bag", "Bags", 200, 190],
        ["GRN-2", "13-05-2026", "PO-2", "Bharat Steels", "TMT bar 12 mm Fe 500D", "MT", 5, 5],
        ["GRN-2", "13-05-2026", "PO-2", "Bharat Steels", "TMT bar 16 mm Fe 500D", "MT", 2, 2],
        ["GRN-3", "21-05-2026", "PO-1", "Alpha Cement Traders", "OPC 53 grade cement, 50 kg bag", "Bags", 100, 100],
        ["GRN-4", "26-05-2026", None, "Gamma Sand", "Washed river sand", "CUM", 40, 40])


def test_an_accounting_export(tmp_path):
    read = registers.read(tally(tmp_path / "t.xlsx"), "invoices")
    assert [(v.number, v.date.day, v.supplier) for v in read.vouchers] == [
        ("AC/101", 5, "Alpha Cement Traders"), ("BS-77", 12, "Bharat Steels"), ("AC/118", 20, "Alpha Cement Traders"),
        ("AC-0118", 20, "Alpha Cement Traders"), ("G-9", 25, "Gamma Sand")]
    assert [(i.name, i.qty, i.unit, i.rate) for v, i in read.items][1:3] == [
        ("TMT Bar Fe500D 12mm", 5, "MT", 61000), ("TMT Bar Fe500D 16mm", 2, "MT", 60500)]
    assert read.vouchers[1].tax == {"igst": 76680} and read.vouchers[1].total == 502680 and read.vouchers[1].gstin == BHARAT
    assert not read.warnings


def test_a_total_that_does_not_add_up_is_pointed_out(tmp_path):
    read = registers.read(tally(tmp_path / "t.xlsx", grand_total=999999), "invoices")
    assert "total line says 999,999.00" in read.warnings[0]


def test_one_line_per_item_with_the_invoice_value_repeated(tmp_path):
    path = rows_book(tmp_path / "flat.xlsx",
                     ["Invoice No", "Invoice Date", "Vendor", "Item", "Qty", "Rate", "Taxable Value", "CGST", "SGST", "Invoice Value"],
                     ["7 dt. 3-Apr-26", None, "A Traders", "Nails", "8.500 Kgs.", "100.00/Kgs", 850, 76.5, 76.5, "1,23,456.00"],
                     [None, None, None, "Wire", "2 Kgs", "(50)", 100, 9, 9, "1,23,456.00"])
    voucher, = registers.read(path, "invoices").vouchers
    assert (voucher.number, voucher.date, voucher.taxable, voucher.tax["cgst"]) == ("7", date(2026, 4, 3), 950, Decimal("85.5"))
    assert [(i.qty, i.unit) for i in voucher.items] == [(Decimal("8.500"), "Kgs"), (2, "Kgs")]
    assert voucher.total == Decimal("246912.00")  # not the taxable and tax of the lines, so read as one figure a line


def test_columns_can_be_pointed_out_and_unreadable_files_say_why(tmp_path):
    path = rows_book(tmp_path / "hindi.xlsx", ["Bill", "Kisse", "Kya", "Kitna"], ["5", "A", "Sand", 4])
    with pytest.raises(InputError, match="needs columns"):
        registers.read(path, "invoices")
    read = registers.read(path, "invoices", {"Sheet1": (1, {"invoice": 0, "supplier": 1, "item": 2, "qty": 3})})
    assert [(v.number, v.supplier, i.name, i.qty) for v, i in read.items] == [("5", "A", "Sand", 4)]


def test_blank_cells_stay_blank_in_what_is_written(tmp_path):
    importer._write(tmp_path / "x.csv", ["a", "b"], [["", "=1+1"]])
    assert (tmp_path / "x.csv").read_text("utf-8-sig").splitlines()[1] == ",'=1+1"


# The checks that need only the invoices ----------------------------------------


def test_invoice_checks():
    found = check_invoices([
        Invoice("INV/007", date(2026, 5, 1), "A Traders", ALPHA, taxable=Decimal(100), tax={"cgst": Decimal(9), "sgst": Decimal(9)}),
        Invoice("inv-7", date(2026, 6, 1), "A Traders", ALPHA, taxable=Decimal(100)),  # the same number again
        Invoice("7", date(2027, 5, 1), "A Traders", ALPHA, taxable=Decimal(100)),  # next year: a different invoice
        Invoice("B-1", date(2030, 1, 1), "B Traders", "", taxable=Decimal(100), tax={"igst": Decimal(18)}),
        Invoice("B-2", date(2026, 5, 2), "B Traders", BHARAT, po="PO-9", tax={"cgst": Decimal(5), "sgst": Decimal(5)}),
    ], own_gstin=gstin("08AAACS9999E1Z"), orders=[type("O", (), {"po": "PO9", "date": date(2026, 5, 10)})], today=date(2027, 6, 1))
    said = " | ".join(i.message for i in found)
    assert "INV/007 from A Traders is entered 2 times" in said
    assert "B-1 from B Traders is dated 01-01-2030, which is in the future" in said
    assert "B-1 from B Traders charges GST but no GSTIN" in said
    assert "another state but charges CGST/SGST" in said
    assert "before order PO-9" in said
    assert len([i for i in found if i.severity == "error"]) == 2


# Through the screen --------------------------------------------------------------


def send(client, kind: str, path: Path) -> str:
    mark = "----buy"
    body = b""
    for name, value in (("token", client.token), ("name", "Store"), ("kind", kind)):
        body += f'--{mark}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
    body += f'--{mark}\r\nContent-Disposition: form-data; name="files"; filename="{path.name}"\r\n\r\n'.encode()
    body += path.read_bytes() + f"\r\n--{mark}--\r\n".encode()
    status, headers, _ = client.ask("POST", "/buy/upload", body, {"Content-Type": f"multipart/form-data; boundary={mark}"})
    assert status == 303
    return urllib.parse.unquote_plus(headers["Location"])


def preview(client, where: str) -> tuple[str, dict]:
    """The preview page, and its "Use" form as a person would send it unchanged."""
    status, page = client.get(where.replace(" ", "%20"))
    assert status == 200, page
    form = re.search(r'<form method="post" action="/buy/use".*?</form>', page, re.S)[0]
    fields = {m[1]: unescape(m[2]) for m in re.finditer(r'<input[^>]*?name="([^"]+)"[^>]*?value="([^"]*)"', form)}
    for m in re.finditer(r'<select name="(v\d+)">(.*?)</select>', form, re.S):
        chosen = re.search(r'<option value="([^"]*)" selected', m[2])
        fields[m[1]] = unescape(chosen[1]) if chosen else ""
    fields.pop("token")
    return page, fields


def test_purchases_checked_on_the_screen(site, tmp_path):  # noqa: F811
    client, app = site
    client.post("/project/new", name="Store")
    folder = app.projects / "Store"
    assert client.get("/buy?name=Store")[1].count("Not done yet") == 3

    for kind, book in (("orders", orders_book(tmp_path / "po.xlsx")), ("deliveries", grn_book(tmp_path / "grn.xlsx"))):
        page, fields = preview(client, send(client, kind, book))
        assert "loaded" in client.post("/buy/use", **fields)[1]

    page, fields = preview(client, send(client, "invoices", tally(tmp_path / "reg.xlsx")))
    assert "5 invoice(s), 6 item line(s)" in page
    # Same words in another order are matched; "River Sand" against a longer wording is put to a person.
    assert "3 of 4 different item(s) match" in page and "1 need your eye" in page
    key = buying.key("", "Gamma Sand", "River Sand")
    number = next(name[1:] for name, value in fields.items() if name.startswith("k") and value == key)
    fields[f"v{number}"] = json.dumps(["PO-3", "Sand from the river bed, washed"])
    assert "5 invoice(s), 6 item line(s)" in client.post("/buy/use", **fields)[1]

    assert "has 3 characters, not 15" in client.post("/buy/settings", name="Store", gstin="abc")[1]
    assert "Saved" in client.post("/buy/settings", name="Store", gstin=gstin("08AAACS9999E1Z").lower())[1]
    assert "Checked" in client.post("/buy/check", name="Store")[1]

    page = client.get("/buy?name=Store")[1]
    # 6,29,000 billed; 5,300 (rate and short delivery) and the 39,500 repeat held.
    assert "629,000.00" in page and "44,800.00" in page and "584,200.00" in page
    status, headers, data = client.ask("GET", "/buy/exceptions?name=Store")
    assert status == 200 and "to-resolve.xlsx" in headers["Content-Disposition"]
    book = load_workbook(io.BytesIO(data))
    said = " | ".join(str(row[3]) for row in book["To resolve"].iter_rows(min_row=2, values_only=True))
    for expected in ("entered twice", "wrong check digit", "CGST 1,200.00 and SGST 1,100.00 should be equal", "10 of 200 Bags",
                     "billed at 395.00, ordered at 380.00", "G-9 from Gamma Sand is dated 25-05-2026, before order PO-3"):
        assert expected in said, expected
    assert book["Invoice lines"].max_row == 7
    assert not any(cell.data_type == "f" for tab in book.worksheets for row in tab.iter_rows() for cell in row)
    assert "no order number" in client.get("/download?name=Store&file=procurement.html")[1]
    assert (folder / "sources" / "invoices-reg.xlsx").exists()


def test_invoices_alone_are_checked_without_orders(site, tmp_path):  # noqa: F811
    client, app = site
    client.post("/project/new", name="Store")
    page, fields = preview(client, send(client, "invoices", tally(tmp_path / "reg.xlsx")))
    client.post("/buy/use", **fields)
    assert "Checked" in client.post("/buy/check", name="Store")[1]
    page = client.get("/buy?name=Store")[1]
    assert "quantities and rates were not matched" in page and "entered 2 times" in page
    assert client.get("/buy?name=..")[0] == 404
