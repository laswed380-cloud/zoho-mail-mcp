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
    description: str = ""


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
    tax_pct: Decimal = ZERO  # added on the certifiable amount
    deductions: list[tuple[str, Decimal]] = field(default_factory=list)  # (name, percent) taken from this bill
    extension_days: int = 0  # granted extension of time
    tender_pct: Decimal = ZERO  # percentage-rate contracts: quoted above (+) or below (-) the BOQ rates
    defect_days: int = 14  # an open defect older than this is flagged
    rate_tolerance_pct: Decimal = ZERO
    over_delivery_pct: Decimal = ZERO
    delivery_photo_required: bool = False


@dataclass
class LabLimit:
    test: str
    items: list[str] = field(default_factory=list)  # empty: any item that has results
    min_each: Decimal | None = None
    max_each: Decimal | None = None
    min_mean: Decimal | None = None
    samples: int = 1
    hold_if_failed: bool = True
    hold_if_missing: bool = False


@dataclass
class LabResult:
    code: str
    location: str
    test: str
    date: date
    value: Decimal
    batch: str = ""  # results judged together; the date if not given
    report: str = ""
    photos: list[str] = field(default_factory=list)
    row: int = 0


@dataclass
class Defect:
    ref: str
    description: str
    raised: date
    code: str = ""
    location: str = ""
    severity: str = "minor"
    closed: date | None = None
    closed_by: str = ""
    hold: bool = True
    photos: list[str] = field(default_factory=list)
    closure_photos: list[str] = field(default_factory=list)
    row: int = 0


@dataclass
class PlanLine:
    code: str
    start: date
    finish: date


@dataclass
class OrderLine:
    po: str
    supplier: str
    material: str
    qty: Decimal
    rate: Decimal
    unit: str = ""
    date: date | None = None
    due: date | None = None
    row: int = 0


@dataclass
class Delivery:
    ref: str
    date: date
    po: str
    material: str
    qty: Decimal
    rejected: Decimal = ZERO
    unit: str = ""
    received_by: str = ""
    photos: list[str] = field(default_factory=list)
    row: int = 0
    supplier: str = ""


@dataclass
class InvoiceLine:
    invoice: str
    supplier: str
    po: str
    material: str
    qty: Decimal
    rate: Decimal | None = None
    amount: Decimal | None = None
    unit: str = ""
    date: date | None = None
    paid: bool = False
    row: int = 0


@dataclass
class Spec:
    material: str
    attribute: str
    required: list[str]  # any one of these is acceptable


@dataclass
class Reading:
    ref: str
    material: str
    attribute: str
    observed: str
    confirmed: bool = False
    photo: list[str] = field(default_factory=list)
    read_by: str = ""
    row: int = 0


@dataclass
class Norm:
    code: str
    material: str
    per_unit: Decimal
    wastage_pct: Decimal = ZERO
    unit: str = ""


@dataclass
class StockCount:
    material: str
    qty: Decimal
    date: date


@dataclass
class Procurement:
    root: Path
    contract: Contract
    orders: list[OrderLine] = field(default_factory=list)
    deliveries: list[Delivery] = field(default_factory=list)
    invoices: list[InvoiceLine] = field(default_factory=list)
    specs: list[Spec] = field(default_factory=list)
    readings: list[Reading] = field(default_factory=list)
    norms: list[Norm] = field(default_factory=list)
    stock: list[StockCount] = field(default_factory=list)
    input_warnings: list[str] = field(default_factory=list)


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
    lab_limits: list[LabLimit] = field(default_factory=list)
    lab_results: list[LabResult] = field(default_factory=list)
    defects: list[Defect] = field(default_factory=list)
    plan: list[PlanLine] = field(default_factory=list)
