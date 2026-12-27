"""Run whichever checks a project folder has the files for."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from functools import partial
from pathlib import Path

from . import buying, procurement, report
from .engine import Result, installed_at, verify
from .loaders import PROCUREMENT_TABLES, Folder, InputError, load_procurement, load_project


@dataclass
class Run:
    bill: Result | None = None
    purchases: procurement.ProcurementResult | None = None
    files: list[Path] = field(default_factory=list)


def run_checks(folder: str | Path, out: str | Path | None = None, vision=None, as_of: date | None = None) -> Run:
    """Both checks are read first, so a mistake in one file writes nothing."""
    files = Folder(folder)
    wants_bill = files.has("boq", "claim")
    registered = (files.root / "invoice_register.csv").exists()
    wants_purchases = files.has(*PROCUREMENT_TABLES) or registered
    if not wants_bill and not wants_purchases:
        raise InputError("Nothing to check: add a BOQ with a claim, or orders with deliveries and invoices")
    project = load_project(files.root) if wants_bill else None
    data = load_procurement(files.root) if wants_purchases else None
    out = Path(out) if out else files.root / "out"
    matched = buying.apply_links(data, files.root) if data and registered else []

    run = Run()
    if project:
        run.bill = verify(project, vision)
        run.files += [*report.write_outputs(run.bill, out), out / "report.html"]
    if data:
        measured_until = max((m.date for m in project.measurements), default=None) if project else None
        run.purchases = procurement.check_procurement(
            data, as_of or date.today(),
            installed_at=partial(installed_at, project) if project else None,
            measured_until=measured_until,
        )
        if registered:
            run.purchases.issues += matched + buying.invoice_issues(files.root, data, as_of or date.today())
            run.purchases.issues.sort(key=lambda i: ("error", "warning", "info").index(i.severity))
        run.files += [*procurement.write_outputs(run.purchases, out), out / "procurement.html"]
    return run
