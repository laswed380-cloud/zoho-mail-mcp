"""Data types. Quantities and money are Decimal so that totals add up exactly."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

ZERO = Decimal(0)
HUNDRED = Decimal(100)


def money(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def qty_text(value: Decimal) -> str:
    text = f"{value:,f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def key(text: str) -> str:
    """Matching key for locations and step names: case and spacing do not matter."""
    return " ".join(str(text).split()).casefold()


@dataclass
class Issue:
    severity: str  # "error" | "warning" | "info"
    category: str
    message: str
    code: str = ""
    location: str = ""


@dataclass
class BoqItem:
    code: str
    description: str
    unit: str
    qty: Decimal
    rate: Decimal
    amount_stated: Decimal | None = None
    sop: str | None = None


@dataclass
class ClaimLine:
    code: str
    row: int
    qty_previous: Decimal | None = None
    qty_this: Decimal | None = None
    qty_cumulative: Decimal | None = None
    rate: Decimal | None = None
    amount_this: Decimal | None = None
    unit: str = ""


@dataclass
class Measurement:
    code: str
    location: str
    qty: Decimal  # total completed at this location as of `date`
    date: date
    source: str = "site"  # site | survey | drone | ai
    confirmed: bool = False
    photos: list[str] = field(default_factory=list)
    note: str = ""
    row: int = 0


@dataclass
class CheckRecord:
    code: str
    location: str
    step: str
    date: date
    result: str  # pass | fail | waived
    by: str = ""
    photos: list[str] = field(default_factory=list)
    note: str = ""
    row: int = 0


@dataclass
class SopStep:
    id: str
    name: str
    after: list[str] = field(default_factory=list)
    min_days_after: dict[str, int] = field(default_factory=dict)
    photo_required: bool = False
    blocking: bool = True  # an unmet blocking step holds payment for that location
    required: bool = True


@dataclass
class Sop:
    key: str
    name: str
    steps: list[SopStep]
    items: list[str] = field(default_factory=list)  # BOQ item numbers it applies to


@dataclass
class Milestone:
    name: str
    due: date
    items: list[str] = field(default_factory=list)  # empty means the whole BOQ
    required_pct: Decimal = HUNDRED


@dataclass
class Contract:
    contract_no: str = ""
    title: str = ""
    currency: str = "INR"
    value: Decimal | None = None
    start_date: date | None = None
    completion_date: date | None = None
    retention_pct: Decimal = ZERO
    retention_cap_pct: Decimal | None = None
    advance_paid: Decimal = ZERO
    advance_recovery_pct: Decimal = ZERO
    variation_tolerance_pct: Decimal = ZERO
    ld_pct_per_week: Decimal = ZERO
    ld_cap_pct: Decimal | None = None
    deduct_ld: bool = False
    apply_recoveries: bool = False
    milestones: list[Milestone] = field(default_factory=list)
    site_lat: float | None = None
    site_lon: float | None = None
    site_radius_m: float = 250.0
    ai_counts_without_confirmation: bool = False
    hold_on_photo_errors: bool = False
    max_photo_age_days: int = 30


@dataclass
class Bill:
    bill_no: str
    period_to: date
    period_from: date | None = None
    ld_deducted_previously: Decimal = ZERO


@dataclass
class Project:
    root: Path
    contract: Contract
    boq: dict[str, BoqItem]
    bill: Bill
    claim: list[ClaimLine]
    measurements: list[Measurement] = field(default_factory=list)
    checks: list[CheckRecord] = field(default_factory=list)
    sops: dict[str, Sop] = field(default_factory=dict)
    # code -> (quantity, amount or None). None = no previous certificate file was given.
    certified_previous: dict[str, tuple[Decimal, Decimal | None]] | None = None
    input_warnings: list[str] = field(default_factory=list)
