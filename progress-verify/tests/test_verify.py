import csv
import json
import random
import zipfile
from decimal import Decimal as D
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageEnhance

from progress_verify.__main__ import main
from progress_verify.engine import verify
from progress_verify.loaders import InputError, load_project
from progress_verify.report import write_outputs
from progress_verify.vision import expected_trades, read_trade

DEMO = Path(__file__).parent.parent / "samples" / "demo_project"


def table(path, rows):
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def measure(qty, location="A", day="2026-03-10", source="site", confirmed="yes", photos="", item="1"):
    return dict(item=item, location=location, quantity=qty, date=day, source=source, confirmed=confirmed, photos=photos)


def check(step, day="2026-03-05", result="pass", location="A", photos=""):
    return dict(item="1", location=location, step=step, date=day, result=result, by="QA", photos=photos)


def claim(cumulative, previous=0, rate=10, item="1"):
    this = cumulative - previous
    return {"item": item, "previous qty": previous, "this bill qty": this, "cumulative qty": cumulative,
            "rate": rate, "amount this bill": this * rate}


def make(root, *, contract=None, bill=None, boq=None, claims=None, measurements=None, checks=None,
         sops=None, previous=None):
    """A one-item project: BOQ item 1 is 100 m3 at 10; 50 is claimed and measured."""
    root.mkdir(exist_ok=True)
    (root / "contract.json").write_text(json.dumps(contract or {}), encoding="utf-8")
    (root / "bill.json").write_text(json.dumps(bill or {"period_to": "2026-03-31"}), encoding="utf-8")
    table(root / "boq.csv", boq or [dict(item="1", description="Concrete", unit="m3", quantity=100, rate=10, sop="s" if sops else "")])
    table(root / "claim.csv", claims or [claim(50)])
    table(root / "measurements.csv", [measure(50)] if measurements is None else measurements)
    if checks:
        table(root / "checks.csv", checks)
    if sops:
        (root / "sops.json").write_text(json.dumps({"sops": {"s": {"steps": sops}}}), encoding="utf-8")
    if previous:
        table(root / "certified_previous.csv", previous)
    return root


def run(root, **kwargs):
    return verify(load_project(make(root, **kwargs)))


def said(result, text):
    return any(text in issue.message for issue in result.issues)


def picture(path, seed, brightness=1.0):
    rng = random.Random(seed)
    image = Image.new("RGB", (320, 240), (120, 120, 120))
    pen = ImageDraw.Draw(image)
    for _ in range(12):
        x, y = rng.randrange(0, 280), rng.randrange(0, 200)
        pen.rectangle([x, y, x + rng.randrange(20, 120), y + rng.randrange(20, 90)],
                      fill=tuple(rng.randrange(256) for _ in range(3)))
    path.parent.mkdir(parents=True, exist_ok=True)
    ImageEnhance.Brightness(image).enhance(brightness).save(path, "JPEG", quality=80)


def test_demo_project():
    result = verify(load_project(DEMO))
    assert (result.claimed_gross, result.certified_gross) == (D("1555300"), D("1095900"))
    assert (result.retention, result.advance_recovery, result.net) == (D("54795"), D("109590"), D("931515"))
    certified = {r.code: r.certified_this for r in result.items}
    assert certified == {"1.1": D("72.5"), "2.1": 18, "2.2": D("3.5"), "3.1": 38, "4.1": 380,
                         "5.1": 150, "6.1": 160, "9.1": 0}
    assert {s.location for s in result.locations if s.holds} == {"Footings F7-F9", "Terrace B"}
    assert sorted(i.code for i in result.issues if i.severity == "error") == ["1.1", "2.2", "4.1", "5.1", "9.1"]
    for text in ("same photo 'brick_f2.jpg'", "m from the site", "103 days before", "Milestone 'Substructure complete'"):
        assert said(result, text), text
    assert [m.status for m in result.milestones] == ["missed", "not yet due"]


def test_ai_reading_is_not_paid_until_a_person_confirms(tmp_path):
    readings = [measure(20, day="2026-03-01"), measure(50, source="ai", confirmed="no")]
    result = run(tmp_path / "p", measurements=readings)
    assert (result.items[0].verified, result.items[0].awaiting, result.certified_gross) == (20, 30, 200)
    readings[1]["confirmed"] = "yes"
    assert run(tmp_path / "q", measurements=readings).certified_gross == 500
    readings[1]["confirmed"] = "no"
    allowed = {"evidence": {"ai_counts_without_confirmation": True}}
    assert run(tmp_path / "r", measurements=readings, contract=allowed).certified_gross == 500


STEPS = [
    {"id": "a", "name": "Inspection"},
    {"id": "b", "name": "Test", "after": ["a"], "min_days_after": {"a": 2}},
    {"id": "n", "name": "Later test", "blocking": False},
]


@pytest.mark.parametrize("checks, held, reason", [
    ([check("a", "2026-03-01"), check("b", "2026-03-04")], False, None),
    ([check("a", "2026-03-01")], True, "not recorded"),
    ([check("a", "2026-03-01"), check("b", "2026-03-02")], True, "needs 2"),
    ([check("a", "2026-03-05"), check("b", "2026-03-04")], True, "before 'Inspection'"),
    ([check("a", "2026-03-01"), check("b", "2026-03-04", "fail")], True, "failed"),
    ([check("a", "2026-03-01"), check("b", "2026-03-04", "fail"), check("b", "2026-03-08")], False, None),
    ([check("a", "2026-03-01"), check("b", "2026-03-04", "fail"), check("b", "2026-03-08", "waived")], False, None),
    ([check("a", "2026-03-01"), check("Test", "2026-03-04")], False, None),  # step given by name
])
def test_sop_checks_hold_payment(tmp_path, checks, held, reason):
    result = run(tmp_path / "p", sops=STEPS, checks=checks)
    assert result.certified_gross == (0 if held else 500)
    assert result.items[0].held == (50 if held else 0)
    if reason:
        assert reason in "; ".join(result.locations[0].holds)


def test_required_photo_must_exist(tmp_path):
    steps = [{"id": "a", "name": "Inspection", "photo_required": True}]
    assert run(tmp_path / "p", sops=steps, checks=[check("a")]).certified_gross == 0
    named = run(tmp_path / "q", sops=steps, checks=[check("a", photos="gone.jpg")])
    assert named.certified_gross == 0 and said(named, "not in the project folder")
    picture(tmp_path / "r" / "photos" / "here.jpg", 1)
    assert run(tmp_path / "r", sops=steps, checks=[check("a", photos="here.jpg")]).certified_gross == 500


def test_certificate_record_overrides_the_claims_previous_quantity(tmp_path):
    result = run(tmp_path / "p", claims=[claim(50, previous=45)],
                 previous=[{"item": "1", "qty certified": 30}])
    # claimed 5 this bill: never pay more than that, even though 20 more is verified
    assert result.certified_gross == 50 and said(result, "certified before")


def test_over_certification_is_flagged_and_recovered_only_if_enabled(tmp_path):
    previous = [{"item": "1", "qty certified": 60}]
    kwargs = dict(claims=[claim(60, previous=60)], previous=previous)
    kept = run(tmp_path / "p", **kwargs)
    assert (kept.certified_gross, kept.possible_recovery) == (0, 100)
    recovered = run(tmp_path / "q", contract={"apply_recoveries": True, "retention_pct": 5}, **kwargs)
    assert (recovered.certified_gross, recovered.retention, recovered.net) == (-100, -5, -95)


def test_retention_and_advance_stop_at_their_caps(tmp_path):
    result = run(tmp_path / "p", contract={"retention_pct": 10, "retention_cap_pct": 3,
                                           "advance_paid": 60, "advance_recovery_pct": 20},
                 claims=[claim(50, previous=20)], previous=[{"item": "1", "qty certified": 20}])
    # earlier bills (200) already gave retention 20 and advance 40; the caps are 30 and 60
    assert (result.retention, result.advance_recovery, result.net) == (10, 20, 270)


def test_delay_damages_are_shown_and_deducted_only_if_enabled(tmp_path):
    terms = {"completion_date": "2026-03-10", "ld_pct_per_week": 1, "ld_cap_pct": 2}
    shown = run(tmp_path / "p", contract=terms)  # 21 days late = 3 weeks, capped at 2% of 1000
    assert (shown.ld_exposure, shown.ld_deducted, shown.net) == (20, 0, 500)
    taken = run(tmp_path / "q", contract={**terms, "deduct_ld": True})
    assert taken.net == 480


def test_double_claim_extra_item_and_quantity_beyond_boq(tmp_path):
    result = run(tmp_path / "p", claims=[claim(130), claim(130), claim(5, item="7")],
                 measurements=[measure(130)], contract={"variation_tolerance_pct": 10})
    assert result.certified_gross == 1100  # BOQ 100 + 10%, once
    for text in ("Claimed twice", "Not in the BOQ", "variation order is needed"):
        assert said(result, text), text


def test_records_after_the_bill_date_are_ignored(tmp_path):
    result = run(tmp_path / "p", measurements=[measure(30), measure(50, day="2026-04-02")])
    assert result.certified_gross == 300 and said(result, "are not counted")


def test_excel_input_keeps_item_numbers_apart(tmp_path):
    from openpyxl import Workbook

    root = make(tmp_path / "p")
    (root / "boq.csv").unlink()
    book = Workbook()
    sheet = book.active
    sheet.append(["BILL OF QUANTITIES"])
    sheet.append(["Item No.", "Description of work", "Unit", "Qty", "Rate (INR)", "Amount (INR)"])
    sheet.append([None, "Concrete work"])
    for code, qty in ((1.1, 10), (1.10, 100)):
        sheet.append([code, "Concrete", "cum", qty, 10, qty * 10])
    sheet["A4"].number_format, sheet["A5"].number_format = "0.0", "0.00"
    sheet.append([None, "Total", None, None, None, 1100])
    book.save(root / "boq.xlsx")
    table(root / "claim.csv", [claim(50, item="1.10")])
    table(root / "measurements.csv", [measure(50, item="1.10")])
    result = verify(load_project(root))
    assert set(result.project.boq) == {"1.1", "1.10"} and result.certified_gross == 500


def test_a_reused_picture_is_noticed_after_editing(tmp_path):
    root = tmp_path / "p"
    picture(root / "photos" / "one.jpg", 1)
    picture(root / "photos" / "two.jpg", 1, brightness=1.15)
    picture(root / "photos" / "other.jpg", 2)
    readings = [measure(25, "A", photos="one.jpg"), measure(25, "B", photos="two.jpg"), measure(25, "C", photos="other.jpg")]
    result = run(root, claims=[claim(75)], measurements=readings)
    alike = [i for i in result.issues if "look almost the same" in i.message]
    assert len(alike) == 1 and "other.jpg" not in alike[0].message
    assert result.certified_gross == 750  # a warning only
    held = run(root, claims=[claim(75)], measurements=readings, contract={"evidence": {"hold_on_photo_errors": True}})
    assert held.certified_gross == 250


def test_photos_outside_the_project_folder_are_not_read(tmp_path):
    picture(tmp_path / "secret.jpg", 3)
    result = run(tmp_path / "p", measurements=[measure(50, photos="../secret.jpg")])
    assert said(result, "not in the project folder")


def test_model_look_at_photos_never_changes_money(tmp_path):
    class Fake:
        name = "fake"

        def ask(self, image_path, prompt):
            assert "Concrete" not in prompt  # the model is not told what is claimed
            return "Painting."

    root = make(tmp_path / "p", measurements=[measure(50, photos="one.jpg")])
    picture(root / "photos" / "one.jpg", 1)
    result = verify(load_project(root), Fake())
    assert result.certified_gross == 500 and [v.verdict for v in result.vision] == ["does not match"]
    assert said(result, "may not show this work")


def test_reading_the_models_answer():
    assert read_trade("Brick or block masonry.") == "brick or block masonry"
    assert read_trade("none of these") == "none of these"
    assert read_trade("plumbing or painting") is None
    assert read_trade("a cat") is None


@pytest.mark.parametrize("description, trades", [
    ("RCC M25 in isolated footings", {"concreting", "reinforcement steel", "shuttering or formwork"}),
    ("Reinforcement steel Fe500, cut and bent", {"reinforcement steel", "concreting"}),
    ("Brick masonry 230 mm in cement mortar", {"brick or block masonry"}),
    ("Internal cement plaster 12 mm", {"plastering"}),
    ("Vitrified tile flooring", {"tiling"}),
    ("Earthwork excavation in ordinary soil", {"excavation"}),
    ("Indoor signage", set()),
])
def test_boq_description_to_trade(description, trades):
    assert expected_trades(description) == trades


def test_misspelt_contract_term_is_rejected(tmp_path):
    with pytest.raises(InputError, match="retention_percent"):
        load_project(make(tmp_path / "p", contract={"retention_percent": 5}))


def test_certificate_text_cannot_become_a_spreadsheet_formula(tmp_path):
    boq = [dict(item="1", description="=HYPERLINK(1)|x", unit="m3", quantity=100, rate=10, sop="")]
    report, certificate = write_outputs(run(tmp_path / "p", boq=boq), tmp_path / "out")
    with certificate.open(encoding="utf-8-sig") as handle:
        assert list(csv.reader(handle))[1][1] == "'=HYPERLINK(1)|x"
    assert "=HYPERLINK(1)\\|x" in report.read_text(encoding="utf-8")


def test_command_line(tmp_path, capsys):
    assert main([str(DEMO), "--out", str(tmp_path / "out")]) == 0
    assert "931,515.00" in capsys.readouterr().out
    assert (tmp_path / "out" / "report.md").is_file() and (tmp_path / "out" / "certificate.csv").is_file()
    assert main([str(tmp_path / "nothing")]) == 2


def test_paid_work_without_any_record_is_flagged_but_not_called_a_recovery(tmp_path):
    result = run(tmp_path / "p", claims=[claim(60, previous=60)], measurements=[measure(5, location="B", day="2026-04-09")],
                 previous=[{"item": "1", "qty certified": 60}], contract={"apply_recoveries": True})
    assert (result.certified_gross, result.possible_recovery) == (0, 0)
    assert said(result, "no measurement record")


def test_one_area_under_two_names_is_pointed_out(tmp_path):
    result = run(tmp_path / "p", claims=[claim(100)], measurements=[measure(60, "Floor 1"), measure(60, "1st floor")])
    assert said(result, "recorded under two names")


def test_claimed_quantity_without_item_number_is_an_input_error(tmp_path):
    with pytest.raises(InputError, match="no item number"):
        load_project(make(tmp_path / "p", claims=[claim(50), claim(5, item="")]))


@pytest.mark.parametrize("unit, certified", [("Cu.M.", 500), ("cft", 0)])
def test_claim_in_another_unit_is_not_certified(tmp_path, unit, certified):
    result = run(tmp_path / "p", claims=[{**claim(50), "unit": unit}])
    assert result.certified_gross == certified


@pytest.mark.parametrize("rate", ["$10", "USD 10", "AED10"])
def test_price_in_another_currency_is_refused(tmp_path, rate):
    boq = [dict(item="1", description="Concrete", unit="m3", quantity=100, rate=rate, sop="")]
    with pytest.raises(InputError, match="not in the contract currency"):
        load_project(make(tmp_path / "p", boq=boq))


def test_currency_in_a_column_heading_counts_too(tmp_path):
    boq = [{"item": "1", "description": "Concrete", "unit": "m3", "quantity": 100, "rate (USD)": 10}]
    with pytest.raises(InputError, match="not in the contract currency"):
        load_project(make(tmp_path / "p", boq=boq))


@pytest.mark.parametrize("currency, rate", [("INR", "Rs. 10/-"), ("USD", "$10"), ("AED", "AED 10")])
def test_price_in_the_contract_currency_is_read(tmp_path, currency, rate):
    boq = [dict(item="1", description="Concrete", unit="m3", quantity=100, rate=rate, sop="")]
    assert run(tmp_path / "p", boq=boq, contract={"currency": currency}).certified_gross == 500


def test_excel_currency_format_is_pointed_out(tmp_path):
    from openpyxl import Workbook

    root = make(tmp_path / "p")
    (root / "boq.csv").unlink()
    book = Workbook()
    book.active.append(["Item", "Description", "Unit", "Quantity", "Rate"])
    book.active.append(["1", "Concrete", "m3", 100, 10])
    book.active["E2"].number_format = '"$"#,##0.00'
    book.save(root / "boq.xlsx")
    result = verify(load_project(root))
    assert result.certified_gross == 500 and said(result, "formatted as USD")


def test_items_without_records_are_disclosed_in_progress(tmp_path):
    boq = [dict(item="1", description="Concrete", unit="m3", quantity=100, rate=10, sop=""),
           dict(item="2", description="Paint", unit="m2", quantity=100, rate=30, sop="")]
    result = run(tmp_path / "p", boq=boq)
    assert result.progress_pct == D("12.5") and result.unmeasured == ["2"]
    report, _ = write_outputs(result, tmp_path / "out")
    text = report.read_text(encoding="utf-8")
    assert "1 item(s), 75.0% of the value, have no measurement record" in text
    assert "| 1 | 1,000.00 | 50.0% | 12.5% |" in text


def excel_boq(root, *line):
    from openpyxl import Workbook

    (root / "boq.csv").unlink()
    book = Workbook()
    book.active.append(["Item", "Description", "Unit", "Quantity", "Rate", "Amount"])
    book.active.append(list(line))
    book.save(root / "boq.xlsx")


@pytest.mark.parametrize("line", [
    ("1", "Concrete", "m3", "=10*10", "=2*5", None),  # would read as a heading and vanish
    ("1", "Concrete", "m3", 100, 10, "=D2*E2"),
])
def test_formula_without_a_saved_result_is_refused(tmp_path, line):
    root = make(tmp_path / "p")
    excel_boq(root, *line)
    with pytest.raises(InputError, match="no saved result"):
        load_project(root)


def test_formula_that_saved_empty_text_is_accepted(tmp_path):
    root = make(tmp_path / "p")
    excel_boq(root, "1", "Concrete", "m3", 100, 10, '=""')
    written = root / "boq.xlsx"
    with zipfile.ZipFile(written) as before:
        parts = {name: before.read(name) for name in before.namelist()}
    sheet = "xl/worksheets/sheet1.xml"
    marked = parts[sheet].replace(b'<c r="F2">', b'<c r="F2" t="str">')  # as Excel saves it
    assert marked != parts[sheet]
    parts[sheet] = marked
    with zipfile.ZipFile(written, "w") as after:
        for name, data in parts.items():
            after.writestr(name, data)
    assert verify(load_project(root)).certified_gross == 500
