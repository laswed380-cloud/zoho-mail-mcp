"""Key terms of a contract. The documents are made up, worded as public works tenders word them."""

from __future__ import annotations

import io
import json
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from decimal import Decimal as D
from xml.sax.saxutils import escape

import pytest
from openpyxl import load_workbook

from progress_verify import contracts, contractscreen, web
from progress_verify.loaders import InputError

SCHEDULE = [
    ["NOTICE INVITING TENDER", "Name of Work : Boundary wall", "Performance Guarantee 5% of tendered amount",
     "Security Deposit 2.5% of the tendered value", "(iii) Time allowed for execution of work 45 days",
     "(i) Time allowed for submission of performance guarantee 07 days", "Maximum allowable extension with late fee @ 0.1%",
     "per day of performance guarantee amount beyond the period above"],
    ["Clause 1A The contractor shall permit Government to deduct a sum at the rate of 2.5% of the gross amount of each running",
     "and final bill till the sum deducted will amount to security deposit of 2.5% of the tendered amount of the work.",
     "Clause 2 Compensation for delay of work: with maximum rate @ 1% (one percent) maximum per month of delay.",
     "The total amount of compensation for delay shall not exceed 10 % of the accepted Tendered Value of work.",
     "Mobilization advances not exceeding 10% of the tendered amount may be given.",
     "The mobilization advance bears simple interest at the rate of 8 percent per annum.",
     "The advance shall be recovered from each running bill at the rate of 15% until repaid.",
     "Either party may close the contract within 1/8th of the stipulated time for completion of work or one month."],
    ["Clause 17 If any defect or other faults appear in the work within twelve months (six months in the case of work",
     "costing Rs. Ten lacs and below) after a certificate of its completion, the contractor shall make good the same.",
     "Clause-10-CA:- Whether clause 10CA to be applicable : Not applicable",
     "Clause 10CC to be applicable in contracts with stipulated period of completion Not Applicable exceeding the period",
     "shown. Deviation limit beyond which clause 12.2 shall apply for building work 100%",
     "An ad-hoc payment of 75% of the bill shall be made within 10 working days of submission of the bill.",
     "The final bill shall be submitted within three months of physical completion of the work.",
     "Disputes are settled by arbitration. Extension of time is given under Clause 5."],
]


def make_pdf(pages: list[list[str]]) -> bytes:
    """A small real PDF: one column of text on each page."""
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(len(pages)))
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>",
               "<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>"]
    for i, lines in enumerate(pages):
        text = "".join("(" + line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ") Tj T* " for line in lines)
        stream = f"BT /F1 7 Tf 9 TL 30 800 Td {text}ET"
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> >> /Contents {5 + 2 * i} 0 R >>")
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    out, offsets = io.BytesIO(), []
    out.write(b"%PDF-1.4\n")
    for number, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1"))
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    out.write("".join(f"{o:010d} 00000 n \n" for o in offsets).encode())
    out.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


def make_docx(path, body: list) -> None:
    """body: paragraphs as text, a table as a list of rows of cells, "PAGE" for a page break."""
    def paragraph(text):
        return f"<w:p><w:r><w:t xml:space='preserve'>{escape(text)}</w:t></w:r></w:p>"

    out = []
    for part in body:
        if part == "PAGE":
            out.append("<w:p><w:r><w:br w:type='page'/></w:r></w:p>")
        elif isinstance(part, str):
            out.append(paragraph(part))
        else:
            out.append("<w:tbl>" + "".join("<w:tr>" + "".join(f"<w:tc>{paragraph(c)}</w:tc>" for c in row) + "</w:tr>" for row in part) + "</w:tbl>")
    xml = ("<?xml version='1.0' encoding='UTF-8'?><w:document xmlns:w='http://schemas.openxmlformats.org/wordprocessingml/2006/main'>"
           f"<w:body>{''.join(out)}</w:body></w:document>")
    with zipfile.ZipFile(path, "w") as book:
        book.writestr("word/document.xml", xml)


def top(found: contracts.Findings) -> dict:
    return {t.key: [contracts.says(g[0]) for g in t.choices] if t.choices else t.status for t in found.terms}


def test_filled_tender_in_pdf(tmp_path):
    (tmp_path / "nit.pdf").write_bytes(make_pdf(SCHEDULE))
    found = contracts.find([contracts.read_document(tmp_path / "nit.pdf")])
    assert top(found) == {
        "performance": ["5%"], "security": ["2.5%"], "security_cap": ["2.5%"],
        "advance": ["10%"],  # the 8% is interest on it
        "advance_recovery": ["15%"],
        "delay": ["1% per month"], "delay_cap": ["10%"],
        "completion": ["45 days"],  # not the 07 days for a guarantee, nor the "one month" for closing
        "deviation": ["100%"],
        "escalation": ["Does not apply (clause 10CA)", "Does not apply (clause 10CC)"],
        "defects": ["12 months"],  # "Rs." does not end the sentence
        "payment": ["10 days"], "final_bill": ["3 months"],
    }
    delay = next(t for t in found.terms if t.key == "delay").choices[0][0]
    assert (delay.page, delay.doc) == (2, "nit.pdf") and "1%" in delay.match
    assert contracts.per_week(delay) == D("0.2333")
    bill = {setting: (value, ticked) for setting, value, _, _, ticked in contracts.for_the_bill_check(found)}
    assert bill == {"retention_pct": ("2.5", True), "retention_cap_pct": ("2.5", True), "ld_pct_per_week": ("0.2333", True),
                    "advance_recovery_pct": ("15", True), "ld_cap_pct": ("10", True), "variation_tolerance_pct": ("100", False)}
    clauses = {name: (page, pages) for name, _, page, pages in found.clauses}
    assert clauses["Disputes and arbitration"] == (3, 1) and clauses["Insurance"] == (0, 0)


def test_blank_forms_and_references_are_not_terms(tmp_path):
    make_docx(tmp_path / "form.docx", [
        "Percentage of retention ________% [Insert percentage of retention, normally 5% and not exceeding 10%]",
        [["Delay damages payable for each day of delay", "14.2", "% of the Accepted Contract Amount"]],
        "Performance security at the percentage as specified in Schedule 'E'.",
        "Clause 10CC –Applicable / Not Applicable (one option to be kept)",
        "The security deposit of each bidder is returned.",
    ])
    found = contracts.find([contracts.read_document(tmp_path / "form.docx")])
    state = top(found)
    assert state["delay"] == "blank" and state["escalation"] == "blank" and state["security"] == "blank"
    assert state["performance"] == "elsewhere" and "Schedule" in next(t for t in found.terms if t.key == "performance").note
    assert state["completion"] == "absent" and contracts.for_the_bill_check(found) == []


def test_word_file_with_table_and_pages(tmp_path):
    make_docx(tmp_path / "agreement.docx", [
        "AGREEMENT", [["Retention Money", "5% of each running bill"], ["Defects Liability Period", "12 months"]], "PAGE",
        "Liquidated damages shall be levied at 0.5% of the contract value per week of delay, subject to a maximum of 7.5%.",
        "No mobilization advance shall be paid. The rates shall remain firm and fixed till completion.",
    ])
    found = contracts.find([contracts.read_document(tmp_path / "agreement.docx")])
    state = top(found)
    assert state["security"] == ["5%"] and state["defects"] == ["12 months"] and state["delay"] == ["0.5% per week"]
    assert state["delay_cap"] == ["7.5%"] and state["advance"] == ["None"] and state["escalation"] == ["Does not apply"]
    assert next(t for t in found.terms if t.key == "delay").choices[0][0].page == 2


def test_wording_that_was_first_read_wrongly(tmp_path):
    """Each line stands for a mistake made on a real contract the finder had not seen."""
    make_docx(tmp_path / "hard.docx", [
        "Performance Security for an amount equal to 3% (three percent) of its Bid Price. Maximum limit of additional performance security "
        "shall be limited to 4% of the bid price. Performance Security at 2.5% from running bills Deposit.",
        "A retention amount of 8% of each Interim Bill will be retained until the total Security Deposit amounts to 5% of the Contract Value.",
        "The Employer may recover liquidated damages up to ten percent (10%) of the contract value and forfeit the Security Deposit.",
        "Damages at the rate of 0.05% (zero point zero five percent) of the Contract Price for delay of each day. The total amount of Damages "
        "shall not exceed 10% (ten percent) of the Contract Price.",
        "Aggregate Damages payable by the Authority shall not exceed 1% of the Contract Price.",
        "No adjustment of prices for works which have a period of completion up to 18 (eighteen) months. Time of completion of 6 months.",
        "The Contractor is bound to execute up to 25% over the agreed quantity. Defects Liability 5 years Period.",
        "The [120th (One Hundred and Twentieth) day] from the Appointed Date shall be the scheduled completion date.",
        "An Advance Payment equal to 10 % (ten percent) of the Contract Price, exclusively for mobilisation expenses.",
    ])
    make_docx(tmp_path / "hard2.docx", [
        "Clause 10B(ii) : Mobilisation Advance Not appicable Clause 10C : Applicable. Labour component 25 % of work.",
        "Say, the liquidated damages is 0.25% per week of delay. Liquidated Damages Rs. 1,376 per day for delay.",
        "Security Deposit Retention percentage 5% from every bill subject to 5% of the contract price. Compensation for Delay of work.",
        "Price adjustment clause will not be applicable to any extra variation items. The price adjustment clause shall be applicable only "
        "for work executed during the contract period.",
        "The bank guarantee shall be valid till end of defect liability period (DLP) + 60 days.",
        "75% of the amount payable on the RA bills will be released within 7 working days from the date of certification, pending "
        "verification. (Not Applicable)",
        "Time for Completion: the entire work is to be completed in all respects within 60 days from the Date of Commencement.",
        "The work executed shall be measured as given in the schedule of quantities for each running account bill.",
    ])
    state = top(contracts.find([contracts.read_document(tmp_path / "hard2.docx")]))
    assert state["advance"] == ["None"] and state["delay"] == ["Rs. 1,376 per day"] and state["escalation"] == ["Applies"]
    assert state["completion"] == ["60 days"] and state["delay_cap"] == "mentioned" and state["defects"] == "mentioned"
    assert state["payment"] == "mentioned"

    make_docx(tmp_path / "later.docx", ["The price adjustment clause shall be applicable only for work executed during the contract period.",
                                        "Clauses not applicable for this tender: Price Adjustment – Not Applicable since the work is within one year."])
    state = top(contracts.find([contracts.read_document(tmp_path / "later.docx")]))
    assert state["escalation"] == ["Does not apply", "Applies"]  # both shown, the contract's own line first
    state = top(contracts.find([contracts.read_document(tmp_path / "hard.docx")]))
    assert state["performance"] == ["3%"] and state["security"] == ["8%"] and state["security_cap"] == ["5%"]
    assert state["delay"] == ["0.05% per day"] and state["delay_cap"] == ["10%"] and state["advance"] == ["10%"]
    assert set(state["completion"]) == {"6 months", "120 days"} and state["deviation"] == ["25%"] and state["defects"] == ["5 years"]


def test_two_documents_that_disagree(tmp_path):
    make_docx(tmp_path / "a.docx", ["Defects Liability Period: 12 months"])
    make_docx(tmp_path / "b.docx", ["Defect liability period: 24 months"])
    found = contracts.find([contracts.read_document(tmp_path / n) for n in ("a.docx", "b.docx")])
    term = next(t for t in found.terms if t.key == "defects")
    assert [contracts.says(g[0]) for g in term.choices] == ["12 months", "24 months"]
    assert term.choices[0][0].page == 0  # this Word file has no page numbers to give


def test_files_that_cannot_be_read(tmp_path):
    (tmp_path / "scan.pdf").write_bytes(make_pdf([[""], [""], ["x"]]))
    with pytest.raises(InputError, match="looks like a scan"):
        contracts.read_document(tmp_path / "scan.pdf")
    (tmp_path / "broken.pdf").write_bytes(b"not a pdf")
    with pytest.raises(InputError, match="could not be read as a PDF"):
        contracts.read_document(tmp_path / "broken.pdf")
    (tmp_path / "old.doc").write_bytes(b"\xd0\xcf\x11\xe0")
    with pytest.raises(InputError, match="old-style Word"):
        contracts.read_document(tmp_path / "old.doc")
    (tmp_path / "bad.docx").write_bytes(b"PK not really")
    with pytest.raises(InputError, match="not a readable Word"):
        contracts.read_document(tmp_path / "bad.docx")


@pytest.fixture()
def site(tmp_path):
    httpd, app = web.server(tmp_path / "data", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_port}"
    yield base, app
    httpd.shutdown()


def post(base, app, path, fields=None, files=()):
    fields = {"token": app.token, **(fields or {})}
    boundary = "x-boundary"
    body = b"".join(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode() for k, v in fields.items())
    for name, data in files:
        body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"{name}\"\r\n\r\n".encode() + data + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    request = urllib.request.Request(base + path, data=body, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(request) as reply:
        return reply.read().decode()


def get(base, path):
    with urllib.request.urlopen(base + path) as reply:
        return reply.read()


def test_the_screen(site, tmp_path):
    base, app = site
    post(base, app, "/project/new", {"name": "Wall"})
    assert "/contract?name=Wall" in get(base, "/project?name=Wall").decode()
    pages = [*SCHEDULE, ["=HYPERLINK(1) <script>alert(1)</script> Performance Guarantee 5% of the contract value"]]
    shown = post(base, app, "/contract/upload", {"name": "Wall"}, [("tender.pdf", make_pdf(pages))])
    assert "tender.pdf" in shown and "1 document(s) added" in shown
    shown = post(base, app, "/contract/read", {"name": "Wall"})
    assert "<strong>5%</strong>" in shown and "<mark>" in shown and "tender.pdf, page 1" in shown
    assert "<script>alert" not in shown
    excel = load_workbook(io.BytesIO(get(base, "/contract/excel?name=Wall")))
    assert excel.sheetnames == ["Terms", "Clauses"]
    assert all(cell.data_type != "f" for row in excel["Terms"].iter_rows() for cell in row)
    report = get(base, "/contract/report?name=Wall").decode()
    assert "Key terms: Wall" in report and "<details open>" in report or "<h3>" in report
    assert "<script>alert" not in report

    ticked = dict(re.findall(r'name="use_(\w+)" value="1" (checked)', shown.replace('" checked', '" checked').replace('value="1" checked', 'value="1" checked')))
    assert "variation_tolerance_pct" not in ticked  # a deviation limit is shown but not chosen for the person
    values = dict(re.findall(r'name="value_(\w+)" value="([^"]*)"', shown))
    fields = {"name": "Wall", **{f"value_{k}": v for k, v in values.items()},
              **{f"use_{k}": "1" for k in values if k != "variation_tolerance_pct"}}
    shown = post(base, app, "/contract/use", fields)
    assert "5 term(s) put into the bill check" in shown
    saved = json.loads((app.project("Wall") / "contract.json").read_text(encoding="utf-8"))
    assert saved == {"retention_pct": "2.5", "retention_cap_pct": "2.5", "advance_recovery_pct": "15", "ld_pct_per_week": "0.2333", "ld_cap_pct": "10"}
    page = get(base, "/bill?name=Wall").decode()
    assert 'name="ld_pct_per_week" type="text" value="0.2333"' in page

    # Saving the bill's terms afterwards keeps them, and a completion date can be added there.
    post(base, app, "/bill/terms", {"name": "Wall", "period_to": "2026-05-31", "retention_pct": "2.5", "retention_cap_pct": "2.5",
                                     "ld_pct_per_week": "0.2333", "ld_cap_pct": "10", "completion_date": "2026-04-30", "extension_days": "14"})
    saved = json.loads((app.project("Wall") / "contract.json").read_text(encoding="utf-8"))
    assert saved["completion_date"] == "2026-04-30" and saved["ld_pct_per_week"] == "0.2333" and saved["extension_days"] == 14
    assert 'name="extension_days" type="text" value="14"' in get(base, "/bill?name=Wall").decode()
    refused = post(base, app, "/bill/terms", {"name": "Wall", "period_to": "2026-05-31", "extension_days": "2.5"})
    assert "whole number of days" in refused

    shown = post(base, app, "/contract/remove", {"name": "Wall", "file": "contract-tender.pdf"})
    assert "The documents changed" in shown


def test_the_screen_refuses_what_it_should(site):
    base, app = site
    post(base, app, "/project/new", {"name": "P"})
    assert "give the contract as a PDF" in post(base, app, "/contract/upload", {"name": "P"}, [("x.xlsx", b"PK")])
    assert "Add the contract first" in post(base, app, "/contract/read", {"name": "P"})
    assert "Tick at least one" in post(base, app, "/contract/use", {"name": "P"})
    (app.project("P") / "contract.csv").write_text("field,value\nretention_pct,5\n", encoding="utf-8")
    assert "spreadsheet" in post(base, app, "/contract/use", {"name": "P", "use_retention_pct": "1", "value_retention_pct": "5"})
    with pytest.raises(urllib.error.HTTPError):
        get(base, "/contract/excel?name=P")
    with pytest.raises(InputError):
        contractscreen.keep(app.project("P"), "old.doc", b"x")
