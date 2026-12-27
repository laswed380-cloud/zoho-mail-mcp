"""Test results, defects, money terms, the plan and the history."""

import json

import pytest

from progress_verify.engine import verify
from progress_verify.loaders import InputError, load_project
from progress_verify.report import write_outputs
from test_verify import make, measure, picture, said, table


def limit(test="cube", items="", min_each=20, min_average="", samples=1, hold_if_failed="", hold_if_missing=""):
    return {"test": test, "items": items, "min each": min_each, "min average": min_average, "samples": samples,
            "hold if failed": hold_if_failed, "hold if missing": hold_if_missing}


def sample(value, day="2026-03-05", location="A", test="cube"):
    return dict(item="1", location=location, test=test, date=day, value=value)


def defect(ref="N1", item="1", location="A", raised="2026-03-01", closed="", by="", hold="", photos="", after=""):
    return {"ncr": ref, "item": item, "location": location, "description": "honeycombing", "raised": raised,
            "severity": "major", "closed": closed, "closed by": by, "hold payment": hold,
            "photos": photos, "closure photos": after}


def project(root, limits=None, tests=None, defects=None, **kwargs):
    make(root, **kwargs)
    for name, rows in (("test_limits", limits), ("tests", tests), ("defects", defects)):
        if rows:
            table(root / f"{name}.csv", rows)
    return verify(load_project(root))


@pytest.mark.parametrize("limits, tests, certified, text", [
    ([limit()], [sample(18)], 0, "18 is below the minimum 20"),
    ([limit()], [sample(25)], 500, None),
    ([limit()], [sample(18), sample(25, "2026-03-09")], 500, "passed on the retest"),
    ([limit()], [sample(25), sample(18, "2026-03-09")], 0, "failed"),
    ([limit(min_average=24, samples=3)], [sample(22), sample(23), sample(24)], 0, "average 23 is below 24"),
    ([limit(samples=3)], [sample(22), sample(23)], 500, "2 of 3 samples"),
    ([limit(samples=3, hold_if_missing="yes")], [sample(22), sample(23)], 0, "2 of 3 samples"),
    ([limit(hold_if_failed="no")], [sample(18)], 500, "failed"),
    ([limit(items="1")], None, 500, "not recorded yet at A"),
    ([limit(items="1", hold_if_missing="yes")], None, 0, "not recorded yet"),
    ([limit(test="slump")], [sample(18)], 500, "No limit is set"),
    ([limit()], [sample(18, "2026-04-02")], 500, None),  # after the bill date
])
def test_test_results_against_limits(tmp_path, limits, tests, certified, text):
    result = project(tmp_path / "p", limits, tests)
    assert result.certified_gross == certified
    if text:
        assert said(result, text), [i.message for i in result.issues]


def test_a_limit_given_twice_is_refused(tmp_path):
    with pytest.raises(InputError, match="given twice"):
        project(tmp_path / "p", [limit(), limit(min_each=25)])


@pytest.mark.parametrize("row, certified, text", [
    (defect(), 0, "holds payment"),
    (defect(closed="2026-03-10", by="QA"), 500, "without a photo of the repair"),
    (defect(closed="2026-03-10"), 0, "not who closed it"),
    (defect(closed="2026-04-10", by="QA"), 0, "holds payment"),  # closed after the bill date
    (defect(hold="no"), 500, "holds nothing"),
    (defect(location="B"), 500, "nothing is measured at 'B'"),
    (defect(location=""), 0, "holds payment"),
    (defect(item=""), 500, "no item number"),
    (defect(raised="2026-04-02"), 500, None),
])
def test_open_defects_hold_payment(tmp_path, row, certified, text):
    result = project(tmp_path / "p", defects=[row])
    assert result.certified_gross == certified
    if text:
        assert said(result, text), [i.message for i in result.issues]


def test_old_defects_are_pointed_out_and_repair_photos_compared(tmp_path):
    root = tmp_path / "p"
    picture(root / "photos" / "crack.jpg", 1)
    picture(root / "photos" / "same.jpg", 1)
    picture(root / "photos" / "fixed.jpg", 2)
    old = project(root, defects=[defect(photos="crack.jpg")])
    assert said(old, "open 30 day(s), over the 14 allowed")
    cheated = project(root, defects=[defect(closed="2026-03-10", by="QA", photos="crack.jpg", after="same.jpg")])
    assert said(cheated, "the closing photo is the defect photo itself")
    honest = project(root, defects=[defect(closed="2026-03-10", by="QA", photos="crack.jpg", after="fixed.jpg")])
    assert not said(honest, "closing photo")


def test_location_names_that_nearly_match_are_suggested(tmp_path):
    result = project(tmp_path / "p", [limit()], [sample(25, location="Floor1")], measurements=[measure(50, "Floor 1")])
    assert said(result, "Did you mean 'Floor 1'?")


def test_tax_and_other_deductions(tmp_path):
    terms = {"tax_pct": 18, "retention_pct": "5%", "deductions": [{"name": "TDS", "pct": 2}]}
    result = project(tmp_path / "p", contract=terms)
    assert (result.certified_gross, result.tax, result.retention, result.net) == (500, 90, 25, 555)
    report, certificate = write_outputs(result, tmp_path / "out")
    assert "| Less TDS (2%) | 10.00 |" in report.read_text(encoding="utf-8")
    assert "Add tax" in certificate.read_text(encoding="utf-8-sig")


def test_extension_of_time_moves_the_delay_damages(tmp_path):
    terms = {"completion_date": "2026-03-10", "ld_pct_per_week": 1}
    assert project(tmp_path / "p", contract=terms).ld_exposure == 30
    assert project(tmp_path / "q", contract={**terms, "extension_days": 14}).ld_exposure == 10
    assert project(tmp_path / "r", contract={**terms, "extension_days": 30}).ld_exposure == 0


def test_settings_that_are_not_yes_or_no_are_refused(tmp_path):
    assert not load_project(make(tmp_path / "p", contract={"deduct_ld": "no"})).contract.deduct_ld
    with pytest.raises(InputError, match="yes or no"):
        load_project(make(tmp_path / "q", contract={"deduct_ld": "maybe"}))


def test_progress_is_compared_with_the_plan(tmp_path):
    root = make(tmp_path / "p")
    table(root / "plan.csv", [{"item": "1", "planned start": "2026-03-01", "planned finish": "2026-04-29"}])
    on_time = verify(load_project(root))
    assert round(float(on_time.plan.planned_pct), 2) == 51.67 and on_time.plan.verified_pct == 50  # day 31 of 60
    assert not said(on_time, "Behind plan") and not on_time.plan.behind
    table(root / "measurements.csv", [measure(10)])
    late = verify(load_project(root))
    assert said(late, "Behind plan") and [b.code for b in late.plan.behind] == ["1"]
    table(root / "plan.csv", [{"item": "9", "planned start": "2026-03-01", "planned finish": "2026-04-29"}])
    with pytest.raises(InputError, match="not in the BOQ"):
        load_project(root)


def test_each_check_is_compared_with_the_one_before(tmp_path):
    root, out = tmp_path / "p", tmp_path / "out"

    def bill(day, qty):
        make(root, bill={"period_to": day}, measurements=[measure(qty)])
        return write_outputs(verify(load_project(root)), out)[0].read_text(encoding="utf-8")

    assert "Since the check" not in bill("2026-03-15", 30)
    later = bill("2026-03-31", 50)
    assert "## Since the check of 2026-03-15" in later and "| 1 | 30 | 50 | +20 |" in later
    assert "from 30.0% to 50.0%" in later
    assert "| 1 | 30 | 50 | +20 |" in bill("2026-03-31", 50)  # running it again changes nothing
    assert "Went down" in bill("2026-04-30", 40)
    assert set(json.loads((out / "history.json").read_text(encoding="utf-8"))) == {"2026-03-15", "2026-03-31", "2026-04-30"}


def test_progress_can_be_checked_without_a_contractors_bill(tmp_path):
    root = make(tmp_path / "p")
    (root / "claim.csv").unlink()
    result = verify(load_project(root))
    assert (result.progress_pct, result.net) == (50, 0) and not result.issues
    report = write_outputs(result, tmp_path / "out")[0].read_text(encoding="utf-8")
    assert "No contractor's bill was given" in report and "Payment" not in report


def test_an_impossible_photo_name_is_just_a_missing_photo(tmp_path):
    result = verify(load_project(make(tmp_path / "p", measurements=[measure(50, photos="x" * 300)])))
    assert said(result, "Photo 'xxx") and result.certified_gross == 500
