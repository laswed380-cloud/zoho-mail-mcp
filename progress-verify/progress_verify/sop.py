"""SOP checks: which steps of a work item's procedure are met at one location."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta

from .model import CheckRecord, Sop, key


@dataclass
class SopStatus:
    holds: list[str] = field(default_factory=list)  # stop payment for this location
    warnings: list[str] = field(default_factory=list)
    waivers: list[str] = field(default_factory=list)


def evaluate(
    sop: Sop, records: list[CheckRecord], as_of: date, has_photo: Callable[[CheckRecord], bool]
) -> SopStatus:
    """records: the checks for one item at one location, none dated after as_of."""
    status = SopStatus()
    names = {step.id: step.name for step in sop.steps}
    aliases = {key(alias): step.id for step in sop.steps for alias in (step.name, step.id)}
    history: dict[str, list[CheckRecord]] = {step.id: [] for step in sop.steps}
    for record in sorted(records, key=lambda r: (r.date, r.row)):
        step_id = aliases.get(key(record.step))
        if step_id is None:
            status.warnings.append(f"check '{record.step}' is not a step of SOP '{sop.name}'")
        else:
            history[step_id].append(record)

    def passed_by(step_id: str, on: date) -> CheckRecord | None:
        earlier = [r for r in history[step_id] if r.date <= on]
        return earlier[-1] if earlier and earlier[-1].result != "fail" else None

    def not_yet_due(step) -> bool:
        for needed, days in step.min_days_after.items():
            before = passed_by(needed, as_of)
            if before and before.date + timedelta(days=days) > as_of:
                return True
        return False

    for step in sop.steps:
        problems = status.holds if step.blocking and step.required else status.warnings
        if not history[step.id]:
            blocks = step.blocking and step.required
            if step.required and (blocks or not not_yet_due(step)):
                problems.append(f"{step.name}: not recorded")
            continue
        last = history[step.id][-1]
        if last.result == "waived":
            by = f" by {last.by}" if last.by else ""
            status.waivers.append(f"{step.name}: waived on {last.date}{by}")
            continue
        if last.result == "fail":
            problems.append(f"{step.name}: failed on {last.date}")
            continue
        for needed in dict.fromkeys([*step.after, *step.min_days_after]):
            before = passed_by(needed, last.date)
            if before is None:
                problems.append(f"{step.name}: done on {last.date} before '{names[needed]}' had passed")
                continue
            gap, wanted = (last.date - before.date).days, step.min_days_after.get(needed, 0)
            if gap < wanted:
                problems.append(f"{step.name}: done {gap} day(s) after '{names[needed]}', needs {wanted}")
        if step.photo_required and not has_photo(last):
            problems.append(f"{step.name}: no photo")
    return status
