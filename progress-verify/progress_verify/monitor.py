"""Progress monitoring: verified work against the plan, and against the last check."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

from .model import HUNDRED, ZERO, BoqItem, PlanLine, qty_text

HISTORY_FILE = "history.json"


@dataclass
class Behind:
    code: str
    description: str
    finish: date
    planned_pct: Decimal
    verified_pct: Decimal


@dataclass
class PlanStatus:
    covered_pct: Decimal  # share of the BOQ value that has planned dates
    planned_pct: Decimal  # of that value, how much should be done by now
    verified_pct: Decimal  # of that value, how much is verified
    behind: list[Behind] = field(default_factory=list)


def against_plan(
    boq: dict[str, BoqItem], plan: list[PlanLine], verified: dict[str, Decimal], as_of: date
) -> PlanStatus | None:
    """Work is taken as spread evenly between an item's planned start and finish."""
    value = lambda code: boq[code].qty * boq[code].rate
    covered = sum((value(p.code) for p in plan), ZERO)
    if not covered:
        return None
    planned_value = done_value = ZERO
    behind = []
    for line in plan:
        item = boq[line.code]
        days = (line.finish - line.start).days + 1
        planned = Decimal(min(max((as_of - line.start).days + 1, 0), days)) / days
        done = min(verified.get(line.code, ZERO), item.qty) / item.qty if item.qty else ZERO
        planned_value += planned * value(line.code)
        done_value += done * value(line.code)
        if planned - done > Decimal("0.10"):
            behind.append(Behind(line.code, item.description, line.finish, planned * HUNDRED, done * HUNDRED))
    total = sum((value(code) for code in boq), ZERO)
    behind.sort(key=lambda b: (b.verified_pct - b.planned_pct) * value(b.code))
    return PlanStatus(covered * HUNDRED / total, planned_value * HUNDRED / covered, done_value * HUNDRED / covered, behind)


@dataclass
class Since:
    """What changed since the previous check."""

    period_to: date
    progress_then: Decimal
    progress_now: Decimal
    moved: list[tuple[str, Decimal, Decimal]]  # item, verified then, verified now


def _read(folder: Path) -> dict:
    try:
        data = json.loads((folder / HISTORY_FILE).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def since_last(folder: Path, result) -> Since | None:
    """result: an engine.Result. Compares with the latest earlier bill date on record."""
    now = result.project.bill.period_to.isoformat()
    records = _read(folder)
    earlier = max((day for day in records if day < now), default=None)
    if earlier is None:
        return None
    then = records[earlier]
    moved = []
    for r in result.items:
        before = Decimal(then.get("items", {}).get(r.code, "0"))
        if before != r.verified:
            moved.append((r.code, before, r.verified))
    return Since(date.fromisoformat(earlier), Decimal(then.get("progress_pct", "0")), result.progress_pct, moved)


def save_history(folder: Path, result) -> None:
    records = _read(folder)
    records[result.project.bill.period_to.isoformat()] = {
        "bill_no": result.project.bill.bill_no,
        "progress_pct": f"{result.progress_pct:.4f}",
        "items": {r.code: qty_text(r.verified).replace(",", "") for r in result.items if r.in_boq},
    }
    folder.mkdir(parents=True, exist_ok=True)
    (folder / HISTORY_FILE).write_text(json.dumps(records, indent=1, sort_keys=True), encoding="utf-8")
