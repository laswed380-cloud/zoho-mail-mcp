"""Orders against deliveries against invoices, labels, and material not accounted for.

The base case: 100 bags ordered at 400; 60 delivered, 5 rejected, so 55 accepted;
60 billed at 400. Payable is 55 x 400 = 22,000 and 2,000 is held."""

import json
from datetime import date
from decimal import Decimal as D

import pytest

from progress_verify.loaders import InputError
from progress_verify.runner import run_checks
from test_verify import make, measure, picture, table


def order(**changes):
    return {"order no": "PO1", "date": "2026-03-01", "supplier": "ABC Traders", "material": "Cement",
            "unit": "bag", "quantity": 100, "rate": 400, "due date": "2026-03-20", **changes}


def delivery(**changes):
    return {"delivery note": "DN1", "date": "2026-03-10", "order no": "PO1", "material": "Cement",
            "unit": "bag", "quantity": 60, "rejected": 5, "photos": "", **changes}


def invoice(**changes):
    return {"invoice no": "INV1", "date": "2026-03-12", "supplier": "ABC Traders", "order no": "PO1",
            "material": "Cement", "unit": "bag", "quantity": 60, "rate": 400, "amount": "", "paid": "", **changes}


def check(root, orders=None, deliveries=None, invoices=None, contract=None, specs=None, labels=None,
          norms=None, stock=None, as_of=date(2026, 3, 31)):
    root.mkdir(exist_ok=True)
    if contract:
        (root / "contract.json").write_text(json.dumps(contract), encoding="utf-8")
    for name, rows in (("orders", orders or [order()]), ("deliveries", deliveries or [delivery()]),
                       ("invoices", invoices or [invoice()]), ("specifications", specs), ("labels", labels),
                       ("norms", norms), ("stock", stock)):
        if rows:
            table(root / f"{name}.csv", rows)
    return run_checks(root, as_of=as_of).purchases


def said(result, text):
    return any(text in i.message for i in result.issues)


def test_only_what_was_accepted_is_payable(tmp_path):
    result = check(tmp_path / "p")
    assert (result.billed, result.payable, result.held) == (24000, 22000, 2000)
    assert said(result, "only 55 bag accepted and not yet billed") and said(result, "5 of 60 bag Cement rejected")
    report = (tmp_path / "p" / "out" / "procurement.md").read_text(encoding="utf-8")
    assert "| **Payable now** | **22,000.00** |" in report
    assert "INV1" in (tmp_path / "p" / "out" / "payables.csv").read_text(encoding="utf-8-sig")


@pytest.mark.parametrize("changes, payable, text", [
    ({"quantity": 50}, 20000, None),
    ({"rate": 420, "quantity": 50}, 20000, "billed at 420.00, ordered at 400.00"),
    ({"rate": 380, "quantity": 50}, 19000, None),
    ({"supplier": "M/s ABC Traders Pvt. Ltd.", "quantity": 50}, 20000, None),
    ({"supplier": "XYZ Supplies"}, 0, "is with ABC Traders, not XYZ Supplies"),
    ({"order no": ""}, 0, "no purchase order number"),
    ({"order no": "PO9"}, 0, "order PO9 is not in the orders"),
    ({"material": "Sand"}, 0, "Sand is not on order PO1"),
    ({"unit": "t"}, 0, "differs from the order's"),
    ({"quantity": 50, "amount": 25000}, 20000, "is not quantity x rate"),
    ({"quantity": 50, "amount": 19000}, 19000, "is not quantity x rate"),  # never more than billed
    ({"date": "2026-04-05"}, 0, None),  # after the check date: not looked at
])
def test_one_invoice_line(tmp_path, changes, payable, text):
    result = check(tmp_path / "p", invoices=[invoice(**changes)])
    assert result.payable == payable
    if text:
        assert said(result, text) or text in "; ".join(result.invoices[0].reasons), [i.message for i in result.issues]


def test_the_same_delivery_cannot_be_billed_twice(tmp_path):
    two = [invoice(quantity=55), invoice(**{"invoice no": "INV2", "quantity": 55, "date": "2026-03-13"})]
    result = check(tmp_path / "p", invoices=two)
    assert result.payable == 22000 and said(result, "only 0 bag accepted and not yet billed")
    again = check(tmp_path / "q", invoices=[invoice(quantity=20), invoice(quantity=20)])
    assert again.payable == 8000 and said(again, "entered twice")
    paid_first = check(tmp_path / "r", invoices=[invoice(quantity=50, date="2026-03-11"),
                                                  invoice(**{"invoice no": "INV0", "quantity": 40, "paid": "yes", "date": "2026-03-15"})])
    assert paid_first.payable == 6000  # the 40 already paid use up 40 of the 55
    over_paid = check(tmp_path / "s", invoices=[invoice(quantity=60, paid="yes")])
    assert over_paid.payable == 0 and said(over_paid, "paid for, only 55 accepted")


def test_delivery_note_entered_twice_counts_once(tmp_path):
    result = check(tmp_path / "p", deliveries=[delivery(), delivery()])
    assert result.payable == 22000 and said(result, "entered twice")


def test_order_limit_lateness_and_missing_photos(tmp_path):
    deliveries = [delivery(quantity=130, rejected=0, date="2026-03-25")]
    result = check(tmp_path / "p", deliveries=deliveries, invoices=[invoice(quantity=130)],
                   contract={"delivery_photo_required": True})
    assert result.payable == 40000 and said(result, "above the ordered quantity")
    for text in ("130 bag Cement delivered against 100 ordered", "5 day(s) after the due date", "has no photo"):
        assert said(result, text), text
    tolerant = check(tmp_path / "q", deliveries=deliveries, invoices=[invoice(quantity=130)],
                     contract={"over_delivery_pct": 10})
    assert tolerant.payable == 44000
    short = check(tmp_path / "r")
    assert said(short, "45 bag Cement still to come")  # 100 ordered, 55 accepted, past the due date


SPEC = [{"material": "Cement", "property": "grade", "required": "OPC 53"}]


def reading(value, confirmed="yes"):
    return [{"delivery note": "DN1", "material": "Cement", "property": "grade", "label says": value, "confirmed": confirmed}]


@pytest.mark.parametrize("labels, payable, outcome", [
    (reading("opc-53"), 22000, "matches"),
    (reading("OPC 43"), 0, "DOES NOT MATCH"),
    (reading("OPC 43", "no"), 22000, "not confirmed"),  # nobody has checked it: flagged, not held
    (None, 22000, "no reading"),
])
def test_label_against_specification(tmp_path, labels, payable, outcome):
    result = check(tmp_path / "p", specs=SPEC, labels=labels)
    assert result.payable == payable and result.labels[0].result == outcome


def test_reused_delivery_photo_is_noticed(tmp_path):
    root = tmp_path / "p"
    picture(root / "photos" / "lorry.jpg", 1)
    result = check(root, deliveries=[delivery(quantity=30, rejected=0, photos="lorry.jpg"),
                                     delivery(**{"delivery note": "DN2", "quantity": 30, "rejected": 0, "photos": "lorry.jpg"})])
    assert said(result, "The same photo 'lorry.jpg' is used for")


def bill(root, day="2026-03-10"):
    """50 m3 of item 1 measured: at 0.4 bag a m3 the work needs 20 bags."""
    make(root, measurements=[measure(50, day=day)])


NORM = [{"item": "1", "material": "Cement", "quantity per unit": "0.4", "unit": "bag", "wastage %": 5}]


def test_material_that_cannot_be_accounted_for(tmp_path):
    root = tmp_path / "p"
    bill(root)
    stock = [{"material": "Cement", "quantity": 30, "date": "2026-03-12"}]
    result = check(root, norms=NORM, stock=stock)  # 55 received - 20 used - 30 in stock = 5 missing, 1 allowed
    use = result.materials[0]
    assert (use.received, use.used, use.stock, use.missing, use.allowed) == (55, 20, 30, 5, D("1.0"))
    assert any(i.severity == "error" and "5 bag not accounted for" in i.message for i in result.issues)


def test_material_check_says_when_it_cannot_be_sure(tmp_path):
    root = tmp_path / "p"
    bill(root, "2026-03-01")
    stale = check(root, norms=NORM, stock=[{"material": "Cement", "quantity": 30, "date": "2026-03-30"}])
    assert any(i.severity == "warning" and "not accounted for" in i.message and "work done after it" in i.message
               for i in stale.issues)
    bill(root)
    (root / "stock.csv").unlink()
    uncounted = check(root, norms=NORM)
    assert uncounted.materials[0].missing is None and said(uncounted, "no stock count")
    more_than_received = check(root, norms=NORM, stock=[{"material": "Cement", "quantity": 50, "date": "2026-03-12"}])
    assert said(more_than_received, "more than was received")
    alone = check(tmp_path / "q", norms=NORM)
    assert not alone.materials and said(alone, "needs the BOQ")


def test_procurement_needs_orders(tmp_path):
    root = tmp_path / "p"
    root.mkdir()
    table(root / "invoices.csv", [invoice()])
    with pytest.raises(InputError, match="orders"):
        run_checks(root)
    with pytest.raises(InputError, match="Nothing to check"):
        run_checks(tmp_path)


def test_rounding_on_the_invoice_is_not_held(tmp_path):
    exact = check(tmp_path / "p", orders=[order(rate="333.34")],
                  invoices=[invoice(quantity=3, rate="", amount=1000)])
    assert (exact.payable, exact.held) == (1000, 0)
    over = check(tmp_path / "q", invoices=[invoice(quantity=50, amount="20000.60")])
    assert (over.payable, over.held) == (D("20000.60"), 0)


def test_two_different_lines_of_one_invoice_are_both_counted(tmp_path):
    result = check(tmp_path / "p", invoices=[invoice(quantity=30), invoice(quantity=25)])
    assert result.payable == 22000 and not said(result, "entered twice")


def test_a_slightly_different_material_name_is_suggested(tmp_path):
    result = check(tmp_path / "p", invoices=[invoice(material="Cemnt")])
    assert result.payable == 0 and said(result, "Did you mean 'Cement'?")


@pytest.mark.parametrize("quantity, amount", [(-5, -2000), (-5, 2000), (5, -2000)])
def test_a_credit_note_takes_money_off_however_it_is_typed(tmp_path, quantity, amount):
    result = check(tmp_path / "p", invoices=[invoice(quantity=50), invoice(**{"invoice no": "INV-2"}, quantity=quantity, rate="", amount=amount)])
    assert (result.billed, result.payable, result.held) == (18000, 18000, 0)
