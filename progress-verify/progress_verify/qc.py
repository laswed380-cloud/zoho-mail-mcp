"""Quality control: test results against the limits you give, and the defect register.

This part applies only the limits typed into the test limits table, so those must be
taken from the specification by a person. Cube and reinforcement results are judged
against IS 456 and IS 1786 in labchecks."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from difflib import get_close_matches

from . import photos
from .model import Defect, Issue, LabLimit, Project, key, qty_text


@dataclass
class Batch:
    """The latest set of results of one test at one location."""

    code: str
    location: str
    test: str
    tested: date
    values: list[Decimal]
    status: str  # "pass" | "fail" | "incomplete" | "no limit"
    why: str = ""


@dataclass
class DefectState:
    defect: Defect
    open: bool
    days: int  # open: age at the bill date; closed: days it took


@dataclass
class Quality:
    holds: dict[tuple[str, str], list[str]] = field(default_factory=dict)
    issues: list[Issue] = field(default_factory=list)
    batches: list[Batch] = field(default_factory=list)
    defects: list[DefectState] = field(default_factory=list)


def suggest(name: str, known: list[str]) -> str:
    """' Did you mean ...?' for a location name that matches nothing."""
    close = get_close_matches(key(name), [key(k) for k in known], n=1, cutoff=0.6)
    if not close:
        return ""
    return f" Did you mean '{next(k for k in known if key(k) == close[0])}'?"


def _limit_for(limits: list[LabLimit], test: str, code: str) -> LabLimit | None:
    named = [limit for limit in limits if key(limit.test) == key(test)]
    return next((l for l in named if code in l.items), next((l for l in named if not l.items), None))


def _judge(limit: LabLimit, values: list[Decimal]) -> tuple[str, str]:
    problems = []
    if limit.min_each is not None and min(values) < limit.min_each:
        problems.append(f"{qty_text(min(values))} is below the minimum {qty_text(limit.min_each)}")
    if limit.max_each is not None and max(values) > limit.max_each:
        problems.append(f"{qty_text(max(values))} is above the maximum {qty_text(limit.max_each)}")
    if len(values) < limit.samples:
        if problems:
            return "fail", "; ".join(problems)
        return "incomplete", f"{len(values)} of {limit.samples} samples"
    if limit.min_mean is not None:
        mean = sum(values) / len(values)
        if mean < limit.min_mean:
            shown = mean.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            problems.append(f"the average {qty_text(shown)} is below {qty_text(limit.min_mean)}")
    return ("fail" if problems else "pass"), "; ".join(problems)


def photo_uses(project: Project, as_of: date) -> list[photos.PhotoUse]:
    """Defect photos are site photos and get the same checks as the others."""
    uses = []
    for d in project.defects:
        if d.raised > as_of:
            continue
        code = d.code or f"defect {d.ref}"
        uses += [photos.PhotoUse(ref, code, d.location, d.raised, "defect") for ref in d.photos]
        if d.closed and d.closed <= as_of:
            uses += [photos.PhotoUse(ref, code, d.location, d.closed, "closure") for ref in d.closure_photos]
    return uses


def check_quality(project: Project, places: dict[tuple[str, str], str], as_of: date) -> Quality:
    """places: (item, location key) -> location name, for every measured location."""
    quality = Quality()
    _tests(project, places, as_of, quality)
    _defects(project, places, as_of, quality)
    return quality


def _tests(project: Project, places: dict, as_of: date, quality: Quality) -> None:
    def issue(severity, message, code="", location=""):
        quality.issues.append(Issue(severity, "test", message, code, location))

    def hold(place, text):
        quality.holds.setdefault(place, []).append(text)

    groups: dict[tuple, list] = {}
    for result in sorted(project.lab_results, key=lambda r: (r.date, r.row)):
        if result.date > as_of:
            continue
        if result.code not in project.boq:
            issue("warning", f"Test '{result.test}' mentions item '{result.code}', which is not in the BOQ", result.code)
            continue
        for ref in result.photos:
            if not photos.resolve(project.root, ref):
                issue("error", f"Test report file '{ref}' is not in the project folder", result.code, result.location)
        groups.setdefault((result.code, key(result.location), key(result.test)), []).append(result)

    unjudged = set()
    for (code, spot, _), results in groups.items():
        latest = results[-1]
        limit = _limit_for(project.lab_limits, latest.test, code)
        batch_of = lambda r: r.batch or r.date.isoformat()
        current = [r for r in results if batch_of(r) == batch_of(latest)]
        values = [r.value for r in current]
        status, why = _judge(limit, values) if limit else ("no limit", "")
        quality.batches.append(Batch(code, latest.location, latest.test, latest.date, values, status, why))
        if (code, spot) not in places:
            known = [name for (c, _), name in places.items() if c == code]
            issue("info", f"A test is recorded here but no measurement.{suggest(latest.location, known)}", code, latest.location)
        if status == "no limit":
            if latest.test.casefold() not in unjudged:
                unjudged.add(latest.test.casefold())
                issue("warning", f"No limit is set for test '{latest.test}': its results are listed, not judged", code)
            continue
        if status == "fail":
            issue("warning", f"Test '{latest.test}' failed: {why}", code, latest.location)
            if limit.hold_if_failed:
                hold((code, spot), f"test '{latest.test}' failed: {why}")
        elif status == "incomplete":
            issue("warning", f"Test '{latest.test}' is incomplete: {why}", code, latest.location)
            if limit.hold_if_missing:
                hold((code, spot), f"test '{latest.test}' incomplete: {why}")
        else:
            earlier = {batch_of(r): [] for r in results if batch_of(r) != batch_of(latest)}
            for r in results:
                if batch_of(r) in earlier:
                    earlier[batch_of(r)].append(r.value)
            if any(_judge(limit, v)[0] == "fail" for v in earlier.values()):
                issue("info", f"Test '{latest.test}' failed earlier and passed on the retest of {latest.date}", code, latest.location)

    # Tests a measured location should have and does not.
    for limit in project.lab_limits:
        missing: dict[str, list[str]] = {}
        for (code, spot), name in places.items():
            if code in limit.items and (code, spot, key(limit.test)) not in groups:
                missing.setdefault(code, []).append(name)
                if limit.hold_if_missing:
                    hold((code, spot), f"test '{limit.test}' not recorded")
        for code, names in missing.items():
            issue("warning", f"Test '{limit.test}' is not recorded yet at {', '.join(sorted(names))}", code)


def _defects(project: Project, places: dict, as_of: date, quality: Quality) -> None:
    def issue(severity, message, d: Defect):
        quality.issues.append(Issue(severity, "defect", message, d.code, d.location))

    for d in project.defects:
        if d.raised > as_of:
            continue
        if d.code and d.code not in project.boq:
            issue("warning", f"Defect {d.ref} mentions item '{d.code}', which is not in the BOQ", d)
        dated = d.closed is not None and d.closed <= as_of
        closed = dated and bool(d.closed_by)
        state = DefectState(d, not closed, ((d.closed if closed else as_of) - d.raised).days)
        quality.defects.append(state)
        if dated and not d.closed_by:
            issue("warning", f"Defect {d.ref} has a closing date but not who closed it, so it counts as open", d)
        if closed:
            _check_closure(project, d, issue)
            continue
        age = f"open {state.days} day(s)"
        if state.days > project.contract.defect_days:
            age += f", over the {project.contract.defect_days} allowed"
        held = []
        if d.hold and d.code:
            wanted = [(c, spot) for (c, spot) in places if c == d.code and (not d.location or spot == key(d.location))]
            for place in wanted:
                quality.holds.setdefault(place, []).append(f"defect {d.ref} open: {d.description}")
            held = wanted
        effect = "holds payment" if held else "holds nothing"
        if d.hold and d.code and d.location and not held:
            known = [name for (c, _), name in places.items() if c == d.code]
            effect = f"holds nothing: nothing is measured at '{d.location}'.{suggest(d.location, known)}"
        elif d.hold and not d.code:
            effect = "holds nothing: it has no item number"
        issue("warning", f"Defect {d.ref} ({d.severity}, {age}; {effect}): {d.description}", d)


def _check_closure(project: Project, d: Defect, issue) -> None:
    after = [p for ref in d.closure_photos if (p := photos.resolve(project.root, ref))]
    if not after:
        issue("warning", f"Defect {d.ref} was closed without a photo of the repair", d)
        return
    before = [p for ref in d.photos if (p := photos.resolve(project.root, ref))]
    found = {photos.same_picture(a, b) for a in after for b in before}
    if "identical" in found:
        issue("error", f"Defect {d.ref}: the closing photo is the defect photo itself", d)
    elif "alike" in found:
        issue("warning", f"Defect {d.ref}: the closing photo looks the same as the defect photo: please look", d)
