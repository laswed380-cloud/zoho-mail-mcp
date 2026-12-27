"""The filled-in blank workbook, and the screen in the browser."""

import csv
import http.client
import io
import json
import shutil
import threading
import time
import urllib.parse
import zipfile
from datetime import date, datetime

import pytest
from openpyxl import load_workbook

from progress_verify import templates
from progress_verify.loaders import InputError, load_project
from progress_verify.runner import run_checks
from progress_verify.web import parse_multipart, safe_name, server
from test_verify import DEMO, picture

SHEETS = {
    "BOQ": "boq", "Claim": "claim", "Measurements": "measurements", "Checks": "checks",
    "Certified before": "certified_previous", "Test limits": "test_limits", "Tests": "tests", "Defects": "defects",
    "Plan": "plan", "Orders": "orders", "Deliveries": "deliveries", "Invoices": "invoices",
    "Specifications": "specifications", "Labels": "labels", "Norms": "norms", "Stock": "stock",
}


def typed(column, text):
    """As a person typing into Excel: numbers and dates become numbers and dates."""
    if text == "":
        return None
    if column in templates.DATE_COLUMNS:
        return datetime.fromisoformat(text)
    if column not in templates.TEXT_COLUMNS:
        try:
            return float(text) if "." in text else int(text)
        except ValueError:
            pass
    return text


def fill(book, demo=DEMO):
    for title, name in SHEETS.items():
        sheet = book[title]
        headings = [c.value for c in sheet[1]]
        with (demo / f"{name}.csv").open(newline="", encoding="utf-8") as handle:
            for number, row in enumerate(csv.DictReader(handle), start=2):
                assert set(row) <= set(headings), (title, set(row) - set(headings))
                for column, value in row.items():
                    sheet.cell(number, headings.index(column) + 1).value = typed(column, value)
    sops = json.loads((demo / "sops.json").read_text(encoding="utf-8"))["sops"]
    number = 2
    for key, sop in sops.items():
        for step in sop["steps"]:
            row = [key, sop["name"], step["id"], step["name"], "; ".join(step.get("after", [])),
                   "; ".join(f"{k}:{v}" for k, v in step.get("min_days_after", {}).items()),
                   "yes" if step.get("photo_required") else None, None if step.get("blocking", True) else "no", None, None]
            for index, value in enumerate(row, start=1):
                book["SOPs"].cell(number, index).value = value or None
            number += 1

    contract = json.loads((demo / "contract.json").read_text(encoding="utf-8"))
    terms = {
        "Title": contract["title"], "Contract no": contract["contract_no"], "Currency": contract["currency"],
        "Start date": datetime.fromisoformat(contract["start_date"]),
        "Completion date": datetime.fromisoformat(contract["completion_date"]),
        "Retention %": 0.05, "Retention cap %": contract["retention_cap_pct"], "Advance paid": contract["advance_paid"],
        "Advance recovery %": contract["advance_recovery_pct"],
        "Variation tolerance %": contract["variation_tolerance_pct"],
        "LD % per week": contract["ld_pct_per_week"], "LD cap %": contract["ld_cap_pct"],
        "Site latitude": contract["site"]["lat"], "Site longitude": contract["site"]["lon"],
    }
    bill = json.loads((demo / "bill.json").read_text(encoding="utf-8"))
    values = {**terms, "Bill no": bill["bill_no"], "Period from": datetime.fromisoformat(bill["period_from"]),
              "Period to": datetime.fromisoformat(bill["period_to"])}
    for title in ("Contract", "Bill"):
        for row in book[title].iter_rows(min_row=2):
            if row[0].value in values:
                row[1].value = values[row[0].value]
                if row[0].value == "Retention %":
                    row[1].number_format = "0%"  # typed as 5%, stored by Excel as 0.05
    for number, milestone in enumerate(contract["milestones"], start=2):
        for index, value in enumerate([milestone["name"], datetime.fromisoformat(milestone["due"]),
                                       "; ".join(milestone["items"])], start=1):
            book["Milestones"].cell(number, index).value = value


def workbook_project(root, name="project.xlsx"):
    root.mkdir()
    book = templates.workbook()
    fill(book)
    book.save(root / name)
    shutil.copytree(DEMO / "photos", root / "photos")
    return root


def outcome(run):
    return (run.bill.certified_gross, run.bill.net, run.bill.retention, run.purchases.payable, run.purchases.held,
            sorted(i.message for i in run.bill.issues), sorted(i.message for i in run.purchases.issues))


@pytest.mark.parametrize("name", ["project.xlsx", "bill.xlsx"])
def test_one_workbook_gives_the_same_answers_as_separate_files(tmp_path, name):
    day = date(2026, 12, 27)
    separate = run_checks(DEMO, tmp_path / "a", as_of=day)
    together = run_checks(workbook_project(tmp_path / "p", name), tmp_path / "b", as_of=day)
    assert (together.bill.net, together.purchases.payable) == (931515, 1456100)
    assert outcome(together) == outcome(separate)


def test_blank_workbook_and_doubled_tables(tmp_path):
    templates.write(tmp_path / "project.xlsx")
    with pytest.raises(InputError, match="Nothing to check"):
        run_checks(tmp_path)
    root = workbook_project(tmp_path / "p")
    shutil.copy(DEMO / "boq.csv", root / "boq.csv")
    with pytest.raises(InputError, match="given twice"):
        load_project(root)


def test_demo_terms_typed_as_percent_are_read_as_percent(tmp_path):
    contract = load_project(workbook_project(tmp_path / "p")).contract
    assert contract.retention_pct == 5 and contract.site_lat == 12.9716


def test_workbook_saved_by_excel_as_percent_in_tables(tmp_path):
    root = workbook_project(tmp_path / "p")
    book = load_workbook(root / "project.xlsx")
    cell = book["Norms"]["E2"]
    cell.value, cell.number_format = 0.03, "0%"
    book.save(root / "project.xlsx")
    result = run_checks(root, tmp_path / "out", as_of=date(2026, 12, 27))
    assert round(float(result.purchases.materials[0].allowed), 3) == 30.156


# The screen ------------------------------------------------------------------


@pytest.fixture
def site(tmp_path):
    httpd, app = server(tmp_path / "data", 0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield Client(httpd.server_address[1], app.token), app
    for name in list(app.cameras.running):
        app.cameras.stop(name)
    httpd.shutdown()
    httpd.server_close()


class Client:
    def __init__(self, port, token):
        self.port, self.token = port, token

    def ask(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        connection.request(method, path, body, {"Host": f"127.0.0.1:{self.port}", **(headers or {})})
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response.status, dict(response.getheaders()), data

    def get(self, path):
        status, _, data = self.ask("GET", path)
        return status, data.decode("utf-8", "replace")

    def post(self, path, **fields):
        body = urllib.parse.urlencode({"token": self.token, **fields})
        status, headers, _ = self.ask("POST", path, body, {"Content-Type": "application/x-www-form-urlencoded"})
        return status, urllib.parse.unquote_plus(headers.get("Location", ""))

    def upload(self, project, files):
        mark = "----test-boundary"
        body = b""
        for name, value in (("token", self.token), ("name", project)):
            body += f'--{mark}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
        for name, data in files:
            body += (f'--{mark}\r\nContent-Disposition: form-data; name="files"; filename="{name}"\r\n'
                     "Content-Type: application/octet-stream\r\n\r\n").encode() + data + b"\r\n"
        body += f"--{mark}--\r\n".encode()
        status, headers, _ = self.ask("POST", "/project/upload", body, {"Content-Type": f"multipart/form-data; boundary={mark}"})
        return status, urllib.parse.unquote_plus(headers.get("Location", ""))


def test_demo_from_the_screen(site):
    client, app = site
    assert client.post("/demo")[1].startswith("/project?name=demo")
    status, where = client.post("/project/run", name="demo", as_of="2026-12-27")
    assert status == 303 and "1,095,900.00" in where and "1,456,100.00" in where
    status, text = client.get("/project?name=demo")
    assert status == 200 and "payables.csv" in text
    assert "Payable now" in client.get("/download?name=demo&file=procurement.html")[1]
    assert "931,515.00" in client.get("/download?name=demo&file=report.html")[1]
    assert client.get("/download?name=demo&file=certificate.csv")[0] == 200
    for bad in ("/download?name=demo&file=../contract.json", "/download?name=demo&file=history.json",
                "/download?name=..&file=report.md", "/project?name=nothing", "/anything"):
        assert client.get(bad)[0] == 404, bad


def test_other_sites_cannot_drive_it(site):
    client, app = site
    assert client.ask("GET", "/", headers={"Host": "evil.example:80"})[0] == 403
    form = {"Content-Type": "application/x-www-form-urlencoded"}
    assert client.ask("POST", "/project/new", "name=x", form)[0] == 403
    assert client.ask("POST", "/project/new", "name=x&token=wrong", form)[0] == 403
    body = urllib.parse.urlencode({"token": app.token, "name": "x"})
    assert client.ask("POST", "/project/new", body, {**form, "Origin": "http://evil.example"})[0] == 403
    assert not list(app.projects.iterdir())
    headers = client.ask("GET", "/")[1]
    assert "default-src 'none'" in headers["Content-Security-Policy"]
    # With "no-referrer" a real browser sends "Origin: null" and every button is refused.
    assert headers["Referrer-Policy"] == "same-origin"
    own = {**form, "Origin": f"http://127.0.0.1:{client.port}"}
    assert client.ask("POST", "/project/new", urllib.parse.urlencode({"token": app.token, "name": "y"}), own)[0] == 303


def test_upload_and_check(site, tmp_path):
    client, app = site
    assert client.post("/project/new", name="Tower A")[0] == 303
    book = templates.workbook()
    fill(book)
    buffer = io.BytesIO()
    book.save(buffer)
    bundle = io.BytesIO()
    with zipfile.ZipFile(bundle, "w") as archive:
        for photo in (DEMO / "photos").iterdir():
            archive.write(photo, f"site folder/photos/{photo.name}")
        archive.writestr("../../escape.csv", "Item\n")
        archive.writestr("photos/../../../escape.jpg", "x")
        archive.writestr("photos/bay 1/inner.jpg", "x")
        archive.writestr("readme.exe", "x")
    status, where = client.upload("Tower A", [("My site.xlsx", buffer.getvalue()), ("photos.zip", bundle.getvalue())])
    assert status == 303 and "readme.exe" in where
    folder = app.projects / "Tower A"
    assert (folder / "photos" / "dc11.jpg").is_file() and (folder / "photos" / "bay 1" / "inner.jpg").is_file()
    assert {p.name for p in app.data.rglob("escape*")} <= {"escape.csv", "escape.jpg"}
    assert all(folder in p.parents for p in app.data.rglob("escape*"))
    assert not list(tmp_path.glob("escape*"))
    (folder / "escape.csv").unlink(missing_ok=True)
    status, where = client.post("/project/run", name="Tower A", as_of="2026-12-27")
    assert "1,095,900.00" in where and "1,456,100.00" in where
    assert client.post("/project/delete-file", name="Tower A", file="My site.xlsx")[0] == 303
    assert not (folder / "My site.xlsx").exists()
    assert "Nothing to check" in client.post("/project/run", name="Tower A")[1]


def test_mistakes_are_explained(site):
    client, app = site
    assert "project name may use" in client.post("/project/new", name="../x")[1]
    client.post("/project/new", name="p")
    client.upload("p", [("boq.csv", b"Item,Description,Unit,Quantity,Rate\n1,Concrete,m3,10,$5\n"),
                        ("claim.csv", b"Item,This bill qty\n1,1\n"),
                        ("contract.json", b"{}"), ("bill.json", b'{"period_to": "2026-03-31"}')])
    assert "not in the contract currency" in client.post("/project/run", name="p")[1]
    assert client.upload("p", [("broken.zip", b"not a zip")])[1].count("could not be read") == 1


def test_names_are_made_safe():
    assert safe_name("..\\..\\windows\\a:b?.xlsx") == "a_b_.xlsx"
    assert safe_name("../.hidden") == "hidden" and safe_name("CON.txt") == "" and safe_name("..") == ""
    fields, files = parse_multipart(
        b'--b\r\nContent-Disposition: form-data; name="name"\r\n\r\nx\r\n--b\r\n'
        b'Content-Disposition: form-data; name="files"; filename="a.jpg"\r\n\r\n\x00\r\n\xff\r\n--b--\r\n',
        "multipart/form-data; boundary=b")
    assert fields == {"name": "x"} and files == [("a.jpg", b"\x00\r\n\xff")]


def test_template_download(site):
    status, headers, data = site[0].ask("GET", "/template")
    assert status == 200 and data[:2] == b"PK" and "project.xlsx" in headers["Content-Disposition"]
    assert "Deliveries" in load_workbook(io.BytesIO(data)).sheetnames


def test_camera_from_the_screen(site, tmp_path):
    client, app = site
    snaps = tmp_path / "snaps"
    picture(snaps / "one.jpg", 5)
    assert "08:00-18:00" in client.post("/camera/save", name="gate", source=str(snaps), hours="all day", days="mon")[1]
    assert "gate" not in app.cameras.saved()
    assert client.post("/camera/save", name="gate", source=str(snaps), hours="08:00-18:00", days="mon-sat")[0] == 303
    client.post("/camera/save", name="door", source="rtsp://admin:hunter2@10.0.0.9/live", hours="08:00-18:00", days="mon")
    door = client.get("/camera?name=door")[1]
    assert "admin:***@10.0.0.9" in door and "hunter2" not in door
    assert client.post("/camera/start", name="gate")[0] == 303
    for _ in range(50):
        if (app.cameras.folder / "gate" / "latest.jpg").exists():
            break
        time.sleep(0.1)
    assert "Watching" in client.get("/camera?name=gate")[1]
    assert client.ask("GET", "/picture?camera=gate&file=latest.jpg")[2][:2] == b"\xff\xd8"
    assert client.get("/picture?camera=gate&file=../../cameras.json")[0] == 404
    assert client.get("/picture?camera=nobody&file=latest.jpg")[0] == 404
    client.post("/camera/stop", name="gate")
    assert not app.cameras.is_running("gate")
    client.post("/camera/delete", name="gate")
    assert "gate" not in app.cameras.saved()


# Files laid out the way people actually type them -----------------------------


def rows(path, data):
    with path.open("w", newline="", encoding="utf-8") as handle:
        csv.writer(handle).writerows(data)


def real_world(root, boq_head=("S.No.", "Item", "Unit", "Qty.", "Rate in Rs.", "Amount (Rs)")):
    root.mkdir()
    (root / "contract.json").write_text('{"currency": "INR", "retention_pct": 5}', encoding="utf-8")
    (root / "bill.json").write_text('{"period_to": "20-Dec-26"}', encoding="utf-8")
    rows(root / "boq.csv", [boq_head, ["", "EARTHWORK", "", "", "", ""], [1, "Excavation", "cum", "1,200", "Rs. 350/-", "4,20,000"],
                             [2, "Backfilling", "cum", 800, 150, "1,20,000"], ["", "Total", "", "", "", "5,40,000"]])
    rows(root / "claim.csv", [["S.No.", "Item", "Unit", "Qty Since Last Bill", "Qty Upto Date"], [1, "Excavation", "cum", 500, 500]])
    rows(root / "measurements.csv", [["S.No", "Location", "Qty", "Date"], [1, "Zone A", 500, "15 December 2026"]])
    return root


def test_a_boq_as_people_type_it(tmp_path):
    result = run_checks(real_world(tmp_path / "p"), tmp_path / "out").bill
    assert [(i.code, i.description, i.qty * i.rate) for i in result.project.boq.values()] == [
        ("1", "Excavation", 420000), ("2", "Backfilling", 120000)]
    assert result.certified_gross == 175000 and result.claimed_gross == 175000
    assert round(float(result.progress_pct), 1) == 32.4  # 175,000 of 540,000


def test_item_numbers_win_over_row_numbers_when_there_is_a_description(tmp_path):
    root = tmp_path / "p"
    root.mkdir()
    (root / "contract.json").write_text("{}", encoding="utf-8")
    (root / "bill.json").write_text('{"period_to": "2026-12-20"}', encoding="utf-8")
    rows(root / "boq.csv", [["S.No", "Item", "Description", "Unit", "Qty", "Rate"], [1, "A.1", "Excavation", "cum", 10, 5]])
    assert list(load_project(root).boq) == ["A.1"]


def test_a_boq_split_over_sheets_is_refused_not_half_read(tmp_path):
    from openpyxl import Workbook

    root = real_world(tmp_path / "p")
    (root / "boq.csv").unlink()
    book = Workbook()
    book.active.title = "Summary"
    book.active.append(["S.No", "Part", "Amount"])
    for title, code in (("Civil", 1), ("Electrical", 2)):
        sheet = book.create_sheet(title)
        sheet.append(["Item No", "Description", "Unit", "Qty", "Rate"])
        sheet.append([code, "Work", "nos", 10, 100])
    book.save(root / "boq.xlsx")
    with pytest.raises(InputError, match=r"more than one sheet \(Civil, Electrical\)"):
        load_project(root)
    book.remove(book["Electrical"])
    book.save(root / "boq.xlsx")
    assert list(load_project(root).boq) == ["1"]


def test_an_impossibly_large_number_is_explained(tmp_path):
    root = workbook_project(tmp_path / "p")
    book = load_workbook(root / "project.xlsx")
    book["Norms"]["C5"] = 1.5e30
    book.save(root / "project.xlsx")
    with pytest.raises(InputError, match="too large"):
        run_checks(root, tmp_path / "out", as_of=date(2026, 12, 27))


def test_text_from_outside_cannot_become_part_of_the_page(site):
    client, app = site
    client.post("/project/new", name="p")
    client.upload("p", [('<img src=x>.csv', b"a,b\n")])
    for path in ("/?msg=%3Cscript%3Ealert(1)%3C/script%3E", "/project?name=p&msg=%22%3E%3Cscript%3E", "/project?name=p",
                 "/cameras?msg=%3Cscript%3E", "/project?name=%3Cscript%3E"):
        text = client.get(path)[1]
        assert "<script" not in text and "<img src=x" not in text, path
