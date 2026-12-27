"""Compare the claim with the BOQ, the contract, the measurements and the SOP checks.

The rule for each BOQ item: certified to date is the least of
  what is claimed, what is measured and passes its checks, and the BOQ quantity plus tolerance.
Payment is always at the BOQ rate."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from . import monitor, photos, qc
from . import sop as sop_rules
from . import vision as vision_rules
from .model import HUNDRED, ZERO, BoqItem, ClaimLine, Issue, Project, key, money, qty_text

EPSILON = Decimal("0.001")
SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}
UNIT_NAMES = {
    "m2": ["m2", "sqm", "sqmt", "sqmtr", "squaremetre", "squaremeter"],
    "m3": ["m3", "cum", "cumt", "cumtr", "cubicmetre", "cubicmeter"],
    "m": ["m", "rm", "rmt", "mtr", "metre", "meter", "runningmetre", "runningmeter"],
    "nos": ["no", "nos", "nr", "each", "number"],
    "t": ["t", "mt", "ton", "tonne", "tonnes"],
    "kg": ["kg", "kgs"],
    "ls": ["ls", "lumpsum", "job"],
    "sqft": ["sqft", "sft", "squarefeet", "squarefoot"],
    "cft": ["cft", "cuft", "cubicfeet", "cubicfoot"],
    "rft": ["rft", "runningfeet", "runningfoot"],
    "quintal": ["quintal", "qtl"],
    "bag": ["bag", "bags"],
}


@dataclass
class ItemResult:
    code: str
    description: str
    unit: str
    boq_qty: Decimal
    rate: Decimal
    in_boq: bool = True
    claimed: bool = False
    claimed_cumulative: Decimal = ZERO
    claimed_this: Decimal = ZERO
    claimed_amount: Decimal = ZERO
    previous: Decimal = ZERO
    verified: Decimal = ZERO  # measured and passing its checks
    held: Decimal = ZERO  # measured but failing a check
    awaiting: Decimal = ZERO  # only an unconfirmed AI reading
    certified_this: Decimal = ZERO
    certified_cumulative: Decimal = ZERO
    amount: Decimal = ZERO
    reasons: list[str] = field(default_factory=list)


@dataclass
class LocationResult:
    code: str
    location: str
    quantity: Decimal
    awaiting: Decimal
    holds: list[str] = field(default_factory=list)


@dataclass
class MilestoneResult:
    name: str
    due: date
    required_pct: Decimal
    verified_pct: Decimal
    status: str  # "met" | "missed" | "not yet due"


@dataclass
class VisionResult:
    code: str
    location: str
    photo: str
    verdict: str
    said: str


@dataclass
class Result:
    project: Project
    items: list[ItemResult]
    locations: list[LocationResult]
    issues: list[Issue]
    milestones: list[MilestoneResult]
    vision: list[VisionResult]
    vision_name: str
    claimed_gross: Decimal
    certified_gross: Decimal
    retention: Decimal
    advance_recovery: Decimal
    ld_exposure: Decimal
    ld_deducted: Decimal
    net: Decimal
    possible_recovery: Decimal
    progress_pct: Decimal
    time_pct: Decimal | None
    unmeasured: list[str]  # BOQ items with no measurement record
    tax: Decimal = ZERO
    tender: Decimal = ZERO  # tender percentage applied to the certifiable amount; negative when quoted below
    deductions: list[tuple[str, Decimal, Decimal]] = field(default_factory=list)  # name, percent, amount
    quality: qc.Quality = field(default_factory=qc.Quality)
    plan: monitor.PlanStatus | None = None


def unit_key(unit: str) -> str:
    text = re.sub(r"[^a-z0-9]", "", unit.casefold().replace("²", "2").replace("³", "3"))
    return next((name for name, aliases in UNIT_NAMES.items() if text in aliases), text)


def installed_at(project: Project, day: date) -> dict[str, Decimal]:
    """Work measured on site by `day`, per BOQ item, whether or not it is payable."""
    latest: dict[tuple, Decimal] = {}
    for m in sorted(project.measurements, key=lambda m: (m.date, m.row)):
        trusted = m.source != "ai" or m.confirmed or project.contract.ai_counts_without_confirmation
        if m.date <= day and m.code in project.boq and trusted:
            latest[(m.code, key(m.location))] = m.qty
    totals: dict[str, Decimal] = {}
    for (code, _), qty in latest.items():
        totals[code] = totals.get(code, ZERO) + qty
    return totals


def verify(project: Project, vision=None) -> Result:
    contract, bill = project.contract, project.bill
    issues: list[Issue] = []

    def issue(severity, category, message, code="", location=""):
        issues.append(Issue(severity, category, message, code, location))

    for text in project.input_warnings:
        issue("warning", "input", text)

    boq_total = sum((money(i.qty * i.rate) for i in project.boq.values()), ZERO)
    factor = (HUNDRED + contract.tender_pct) / HUNDRED  # items stay at BOQ rates; this applies to the totals
    for item in project.boq.values():
        computed = money(item.qty * item.rate)
        if item.amount_stated is not None and abs(computed - item.amount_stated) > 1:
            issue("warning", "boq", f"BOQ amount {item.amount_stated:,.2f} is not quantity x rate ({computed:,.2f})", item.code)
    if contract.value is not None and abs(contract.value - money(boq_total * factor)) > 1:
        after = f" after the tender percentage ({money(boq_total * factor):,.2f})" if contract.tender_pct else ""
        issue("warning", "contract", f"Contract value {contract.value:,.2f} differs from the BOQ total {boq_total:,.2f}{after}")

    # Evidence up to the bill date.
    measurements = [m for m in project.measurements if m.date <= bill.period_to]
    checks = [c for c in project.checks if c.date <= bill.period_to]
    if later := len(project.measurements) - len(measurements) + len(project.checks) - len(checks):
        issue("info", "evidence", f"{later} record(s) dated after {bill.period_to} are not counted in this bill")
    for kind, records in (("Measurements", measurements), ("Checks", checks)):
        for code in sorted({r.code for r in records} - set(project.boq)):
            issue("warning", "evidence", f"{kind} mention item '{code}', which is not in the BOQ", code)

    uses = [photos.PhotoUse(ref, m.code, m.location, m.date, "measurement") for m in measurements for ref in m.photos]
    uses += [photos.PhotoUse(ref, c.code, c.location, c.date, "check") for c in checks for ref in c.photos]
    uses += qc.photo_uses(project, bill.period_to)
    photo_issues, photo_problems = photos.check_photos(project.root, uses, contract)
    issues += photo_issues

    # Quantity at each location: the latest measurement, then the SOP checks.
    measured: dict[tuple, list] = {}
    for m in sorted(measurements, key=lambda m: (m.date, m.row)):
        if m.code in project.boq:
            measured.setdefault((m.code, key(m.location)), []).append(m)
    checked: dict[tuple, list] = {}
    for record in checks:
        checked.setdefault((record.code, key(record.location)), []).append(record)

    def has_photo(record) -> bool:
        return any(photos.resolve(project.root, ref) for ref in record.photos)

    places = {place: history[-1].location for place, history in measured.items()}
    for (code, place), records in checked.items():
        if code in project.boq and (code, place) not in measured:
            known = [name for (c, _), name in places.items() if c == code]
            issue("info", "sop", f"Checks are recorded here but no measurement: is the location name the same in both files?{qc.suggest(records[0].location, known)}", code, records[0].location)
    quality = qc.check_quality(project, places, bill.period_to)
    issues += quality.issues

    locations: list[LocationResult] = []
    for place, history in measured.items():
        code, latest = place[0], history[-1]
        item = project.boq[code]
        countable = [m for m in history if m.source != "ai" or m.confirmed or contract.ai_counts_without_confirmation]
        spot = LocationResult(code, latest.location, countable[-1].qty if countable else ZERO, ZERO)
        if not countable or countable[-1] is not latest:
            spot.awaiting = max(ZERO, latest.qty - spot.quantity)
            if latest.qty < spot.quantity:
                issue("warning", "evidence", f"An unconfirmed AI reading of {latest.date} shows {qty_text(latest.qty)} {item.unit}, less than the measured {qty_text(spot.quantity)}: check on site", code, spot.location)
        if spot.awaiting:
            issue("warning", "evidence", f"{qty_text(spot.awaiting)} {item.unit} rests only on an AI reading nobody has confirmed", code, spot.location)
        if item.sop:
            status = sop_rules.evaluate(project.sops[item.sop], checked.get(place, []), bill.period_to, has_photo)
            spot.holds = status.holds
            for text in status.warnings:
                issue("warning", "sop", text, code, spot.location)
            for text in status.waivers:
                issue("warning", "sop", text, code, spot.location)
        spot.holds += quality.holds.get(place, [])
        if contract.hold_on_photo_errors and place in photo_problems:
            spot.holds.append("photo evidence has a problem (see the photo findings)")
        locations.append(spot)

    claim: dict[str, ClaimLine] = {}
    for line in project.claim:
        if line.code in claim:
            issue("error", "claim", f"Claimed twice (rows {claim[line.code].row} and {line.row}): only the first line is used", line.code)
        else:
            claim[line.code] = line

    certified_before = project.certified_previous
    if certified_before is None and project.claim:
        issue("warning", "claim", "No certified_previous file: earlier quantities are taken from the claim itself and are not checked")
    items: list[ItemResult] = []
    previous_gross = possible_recovery = ZERO
    for code, (_, amount) in (certified_before or {}).items():
        if code not in project.boq:
            previous_gross += amount or ZERO
            issue("warning", "claim", "Certified earlier but not in the BOQ: add approved variations to the BOQ", code)
    for code, boq in project.boq.items():
        line = claim.get(code)
        spots = [s for s in locations if s.code == code]
        if certified_before is None:
            previous = line.qty_previous if line and line.qty_previous is not None else ZERO
            previous_amount = None
        else:
            previous, previous_amount = certified_before.get(code, (ZERO, None))
        previous_gross += previous_amount if previous_amount is not None else money(previous * boq.rate)
        if not (line or previous or spots):
            continue

        r = ItemResult(code, boq.description, boq.unit, boq.qty, boq.rate, previous=previous, claimed=bool(line))
        r.verified = sum((s.quantity for s in spots if not s.holds), ZERO)
        r.held = sum((s.quantity for s in spots if s.holds), ZERO)
        r.awaiting = sum((s.awaiting for s in spots), ZERO)
        limit = boq.qty * (1 + contract.variation_tolerance_pct / HUNDRED)
        if r.verified + r.held > limit:
            issue("warning", "evidence", f"Measurements add up to {qty_text(r.verified + r.held)} {boq.unit}, above the BOQ limit: check that no area is recorded under two names", code)

        if line:
            base = line.qty_previous if line.qty_previous is not None else previous
            r.claimed_cumulative = line.qty_cumulative if line.qty_cumulative is not None else base + line.qty_this
            r.claimed_this = line.qty_this if line.qty_this is not None else r.claimed_cumulative - base
            rate = line.rate if line.rate is not None else boq.rate
            r.claimed_amount = line.amount_this if line.amount_this is not None else money(r.claimed_this * rate)
            # A percentage-rate bill may already show the rates with the percentage applied.
            quoted = bool(contract.tender_pct) and line.rate is not None and line.rate != boq.rate and abs(line.rate - boq.rate * factor) <= Decimal("0.01")
            if quoted:
                r.claimed_amount = money(r.claimed_amount / factor)
            _check_line(line, boq, previous, certified_before is not None, r, issue, quoted)
        else:
            r.claimed_cumulative = previous
            if r.verified > previous and project.claim:
                issue("info", "claim", f"{qty_text(r.verified)} {boq.unit} verified and {qty_text(previous)} certified, but nothing is claimed", code)

        certifiable = min(r.claimed_cumulative, r.verified, limit)
        change = certifiable - previous
        if change >= 0:
            r.certified_this = min(change, max(r.claimed_this, ZERO))
        else:
            r.certified_this = max(change, min(r.claimed_this, ZERO))  # the contractor's own reduction
            if contract.apply_recoveries and spots:
                r.certified_this = change
            if not spots:
                issue("warning", "evidence", f"{qty_text(previous)} {boq.unit} was certified earlier but there is no measurement record for it", code)
            elif r.certified_this > change:
                amount = money((r.certified_this - change) * boq.rate)
                possible_recovery += amount
                issue("warning", "claim", f"{qty_text(previous)} {boq.unit} was certified earlier but the records now support {qty_text(certifiable)}: {contract.currency} {amount:,.2f} may need to be recovered", code)
        if line and line.unit and boq.unit and unit_key(line.unit) != unit_key(boq.unit):
            r.certified_this = min(r.certified_this, ZERO)  # quantities in another unit cannot be compared
        r.certified_cumulative = previous + r.certified_this
        r.amount = money(r.certified_this * boq.rate)

        if line:
            disputed = line.qty_previous is not None and certified_before is not None and abs(line.qty_previous - previous) > EPSILON
            if disputed and change > r.certified_this:
                r.reasons.append(f"{qty_text(change - r.certified_this)} more is verified: certify it once the earlier figure is settled")
            if r.claimed_cumulative > limit:
                issue("error", "claim", f"Claimed to date {qty_text(r.claimed_cumulative)} {boq.unit} is above the limit {qty_text(limit)} (BOQ {qty_text(boq.qty)} plus {qty_text(contract.variation_tolerance_pct)}%): a variation order is needed", code)
                r.reasons.append("above BOQ limit")
            elif r.claimed_cumulative > boq.qty:
                issue("info", "claim", f"Claimed to date is above the BOQ quantity {qty_text(boq.qty)} but within tolerance", code)
            if r.claimed_cumulative - r.verified > EPSILON:
                issue("warning", "claim", f"Claimed to date {qty_text(r.claimed_cumulative)} {boq.unit}, verified {qty_text(r.verified)}", code)
                r.reasons.append(f"only {qty_text(r.verified)} verified")
            if r.held:
                r.reasons.append(f"{qty_text(r.held)} held by checks")
            if r.awaiting:
                r.reasons.append(f"{qty_text(r.awaiting)} awaiting a person's check")
        items.append(r)

    for code, line in claim.items():
        if code in project.boq:
            continue
        quantity = line.qty_this if line.qty_this is not None else line.qty_cumulative - (line.qty_previous or ZERO)
        amount = line.amount_this if line.amount_this is not None else money(quantity * (line.rate or ZERO))
        items.append(ItemResult(
            code, f"(not in BOQ) {line.description}".strip(), line.unit, ZERO, line.rate or ZERO, in_boq=False, claimed=True,
            claimed_cumulative=line.qty_cumulative if line.qty_cumulative is not None else quantity,
            claimed_this=quantity, claimed_amount=amount, reasons=["not in BOQ"],
        ))
        issue("error", "claim", f"Not in the BOQ: nothing is certified until a variation is approved (claimed {contract.currency} {amount:,.2f})", code)

    # Money.
    claimed_gross = sum((r.claimed_amount for r in items), ZERO)
    certified_gross = sum((r.amount for r in items), ZERO)
    certified = money(certified_gross * factor)  # what retention, tax and deductions are worked on
    value = contract.value if contract.value is not None else money(boq_total * factor)

    def this_bill(pct: Decimal, cap: Decimal | None) -> Decimal:
        """Share of this bill when a percentage is taken on the running total up to a cap."""
        def to_date(gross):
            total = gross * pct / HUNDRED
            return money(total if cap is None else min(total, cap))

        return to_date(money((previous_gross + certified_gross) * factor)) - to_date(money(previous_gross * factor))

    cap = None if contract.retention_cap_pct is None else value * contract.retention_cap_pct / HUNDRED
    retention = this_bill(contract.retention_pct, cap)
    advance = this_bill(contract.advance_recovery_pct, contract.advance_paid)

    tax = money(certified * contract.tax_pct / HUNDRED)
    deductions = [(name, pct, money(certified * pct / HUNDRED)) for name, pct in contract.deductions]

    # Schedule.
    verified = {r.code: r.verified for r in items if r.in_boq}
    completion = contract.completion_date
    if completion:
        completion += timedelta(days=contract.extension_days)
    plan = monitor.against_plan(project.boq, project.plan, verified, bill.period_to)
    if plan and plan.planned_pct - plan.verified_pct > 5:
        issue("warning", "schedule", f"Behind plan: {plan.planned_pct:.1f}% of the planned work was due by {bill.period_to}, {plan.verified_pct:.1f}% is verified")

    def progress(codes) -> Decimal:
        total = sum((project.boq[c].qty * project.boq[c].rate for c in codes), ZERO)
        done = sum((min(verified.get(c, ZERO), project.boq[c].qty) * project.boq[c].rate for c in codes), ZERO)
        return done * HUNDRED / total if total else ZERO

    progress_pct = progress(project.boq)
    milestones = []
    for m in contract.milestones:
        pct = progress(m.items or project.boq)
        status = "met" if pct >= m.required_pct else "missed" if m.due <= bill.period_to else "not yet due"
        milestones.append(MilestoneResult(m.name, m.due, m.required_pct, pct, status))
        if status == "missed":
            issue("warning", "schedule", f"Milestone '{m.name}' was due {m.due}: {pct:.1f}% verified, {qty_text(m.required_pct)}% required")

    time_pct = None
    if contract.start_date and completion and completion > contract.start_date:
        elapsed = (bill.period_to - contract.start_date).days
        time_pct = max(ZERO, Decimal(elapsed) * HUNDRED / (completion - contract.start_date).days)

    ld_exposure = ld_deducted = ZERO
    if completion and bill.period_to > completion and progress_pct < HUNDRED:
        weeks = math.ceil((bill.period_to - completion).days / 7)
        pct = contract.ld_pct_per_week * weeks
        if contract.ld_cap_pct is not None:
            pct = min(pct, contract.ld_cap_pct)
        ld_exposure = money(value * pct / HUNDRED)
        if contract.deduct_ld:
            ld_deducted = max(ZERO, ld_exposure - bill.ld_deducted_previously)
        allowed = f"{contract.extension_days} day(s) of extension included" if contract.extension_days else "no extension of time entered"
        issue("warning", "schedule", f"Completion date {completion} passed {weeks} week(s) ago with {progress_pct:.1f}% verified. Delay damages exposure {contract.currency} {ld_exposure:,.2f}, {'deducted' if contract.deduct_ld else 'not deducted'} ({allowed})")

    # Optional model look at the photos behind each claimed location.
    seen: list[VisionResult] = []
    if vision is not None:
        for (code, _), history in measured.items():
            if code not in claim:
                continue
            latest = history[-1]
            for ref in latest.photos:
                if not (path := photos.resolve(project.root, ref)):
                    continue
                try:
                    found, said = vision_rules.check(vision, path, project.boq[code].description)
                except Exception as exc:  # one unreadable photo must not stop the bill
                    issue("warning", "vision", f"The model could not check photo '{ref}' ({exc})", code, latest.location)
                    continue
                seen.append(VisionResult(code, latest.location, ref, found, said))
                if found == "does not match":
                    issue("warning", "vision", f"Photo '{ref}' may not show this work (the model sees: {said}): please look at it", code, latest.location)

    seen.sort(key=lambda v: (v.code, v.location))
    issues.sort(key=lambda i: (SEVERITY_ORDER[i.severity], i.code))
    return Result(
        project=project, items=items, locations=locations, issues=issues, milestones=milestones,
        vision=seen, vision_name=getattr(vision, "name", "") if vision is not None else "",
        claimed_gross=claimed_gross, certified_gross=certified_gross, retention=retention,
        advance_recovery=advance, ld_exposure=ld_exposure, ld_deducted=ld_deducted,
        net=certified + tax - retention - advance - ld_deducted - sum((d[2] for d in deductions), ZERO),
        tender=certified - certified_gross,
        possible_recovery=money(possible_recovery * factor), progress_pct=progress_pct, time_pct=time_pct,
        unmeasured=[c for c in project.boq if c not in {code for code, _ in measured}],
        tax=tax, deductions=deductions, quality=quality, plan=plan,
    )


def _check_line(line: ClaimLine, boq: BoqItem, previous: Decimal, previous_known: bool, r: ItemResult, issue, quoted: bool = False) -> None:
    """Errors in the claim document itself."""
    code = line.code
    if None not in (line.qty_previous, line.qty_this, line.qty_cumulative):
        if abs(line.qty_previous + line.qty_this - line.qty_cumulative) > EPSILON:
            issue("error", "claim", f"Previous {qty_text(line.qty_previous)} + this bill {qty_text(line.qty_this)} is not the cumulative {qty_text(line.qty_cumulative)}", code)
    if None not in (line.qty_this, line.rate, line.amount_this):
        computed = money(line.qty_this * line.rate)
        if abs(computed - line.amount_this) > 1:
            issue("error", "claim", f"Claimed amount {line.amount_this:,.2f} is not quantity x rate ({computed:,.2f})", code)
            r.reasons.append("claim amount miscalculated")
    if line.rate is not None and line.rate != boq.rate and not quoted:
        issue("error", "claim", f"Claimed rate {line.rate:,.2f} differs from the BOQ rate {boq.rate:,.2f}; the BOQ rate is used", code)
        r.reasons.append("paid at BOQ rate")
    if line.unit and boq.unit and unit_key(line.unit) != unit_key(boq.unit):
        issue("error", "claim", f"Claimed unit '{line.unit}' differs from the BOQ unit '{boq.unit}': nothing new is certified until it is corrected", code)
        r.reasons.append("unit differs from BOQ")
    if previous_known and line.qty_previous is not None and abs(line.qty_previous - previous) > EPSILON:
        issue("error", "claim", f"Claim says {qty_text(line.qty_previous)} was certified before; the record says {qty_text(previous)}", code)
        r.reasons.append("claim's previous quantity is wrong")
