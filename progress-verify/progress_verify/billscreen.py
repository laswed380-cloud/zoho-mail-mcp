"""The bill check in the browser: five steps on one page, and a preview of what was read from a
spreadsheet before it is used."""

from __future__ import annotations

import html
import urllib.parse
from datetime import date
from decimal import Decimal
from pathlib import Path

from . import billing, importer, loaders
from .loaders import Folder, InputError
from .model import ZERO, money
from .runner import run_checks

SHOWN_ITEMS = 60
ROLES = {
    "boq": ("serial", "description", "unit", "qty", "rate", "amount"),
    "claim": ("serial", "description", "unit", "qty", "rate", "qty_previous", "qty_this", "qty_cumulative", "amount_this"),
}
STYLE = """<style>
.done { color: #2a7a2a; font-weight: 600; } .todo { opacity: .75; } .warn { border-left: 4px solid #c90; padding-left: .6rem; }
.ask { background: #cc990022; } td input { width: 7rem; } details { margin: .5rem 0; } summary { cursor: pointer; }
.field { display: inline-block; margin: 0 1rem .5rem 0; vertical-align: bottom; } .field label { display: block; min-width: 0; }
.field input { width: 11rem; } h2 { border-top: 1px solid var(--line); padding-top: .8rem; }
</style>"""


def e(value) -> str:
    return html.escape(str(value), quote=True)


def q(value) -> str:
    return urllib.parse.quote(str(value))


def number(value) -> str:
    if value is None:
        return ""
    text = f"{Decimal(value):,f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def table(headings: list[str], rows: list[str]) -> str:
    head = "".join(f"<th>{e(h)}</th>" for h in headings)
    return f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'


# The five steps --------------------------------------------------------------


def _upload(app, name: str, kind: str, button: str, action: str = "/bill/upload") -> str:
    inner = (f'<input type="hidden" name="name" value="{e(name)}"><input type="hidden" name="kind" value="{kind}">'
             f'<input type="file" name="files" accept="{".xlsx,.csv" if kind == "measurements" else ".xlsx,.xlsm,.xls,.csv"}" required> '
             f"<button>{button}</button>")
    return app.form(action, inner, upload=True)


def _status(work) -> str:
    """One step's state, or what is wrong with its file."""
    try:
        text = work()
    except InputError as exc:
        return f'<p class="warn">{e(exc)}</p>'
    except Exception as exc:  # a file changed by hand must not take the page down
        return f'<p class="warn">{e(type(exc).__name__)}: {e(exc)}</p>'
    return f'<p class="done">✓ {e(text)}</p>' if text else '<p class="todo">Not done yet.</p>'


def bill_page(app, name: str) -> str:
    folder, quoted = app.project(name), q(name)
    hidden = f'<input type="hidden" name="name" value="{e(name)}">'

    def boq() -> str:
        if Folder(folder).find("boq") is None:
            return ""
        items = billing.current_boq(folder)
        return f"{len(items)} items, total {sum((money(i.qty * i.rate) for i in items.values()), ZERO):,.2f} at BOQ rates."

    def claim() -> str:
        source = Folder(folder).find("claim")
        if source is None:
            return ""
        lines = loaders.load_claim(source)
        return f"{len(lines)} claimed line(s)."

    def measured() -> str:
        source = Folder(folder).find("measurements")
        if source is None:
            return ""
        records = loaders.load_measurements(source, date.today())
        return f"{len(records)} measurement(s) for {len({r.code for r in records})} item(s)."

    try:
        terms = billing.terms(folder)
        terms_status = (f'<p class="done">✓ Bill {e(terms["bill_no"] or "-")}, work up to {e(terms["period_to"])}.</p>'
                        if terms["period_to"] else '<p class="todo">Give at least the date the work runs up to.</p>')
    except InputError as exc:
        terms, terms_status = {}, f'<p class="warn">{e(exc)}</p>'

    def field(label: str, key: str, hint: str = "", kind: str = "text") -> str:
        value = terms.get(key, "")
        return (f'<span class="field"><label for="{e(key)}">{e(label)}</label>'
                f'<input id="{e(key)}" name="{e(key)}" type="{kind}" value="{e(value)}" placeholder="{e(hint)}"></span>')

    side = "".join(f'<option value="{v}"{" selected" if terms.get("tender_side") == v else ""}>{v}</option>' for v in ("above", "below"))
    terms_form = app.form("/bill/terms", hidden + field("Bill number", "bill_no") + field("Work up to", "period_to", kind="date")
                          + "<br>" + field("Name of work", "title") + field("Agreement no", "contract_no")
                          + "<br>" + field("Tender percentage %", "tender_pct", "percentage-rate only")
                          + f'<span class="field"><label for="tender_side">above or below BOQ rates</label><select id="tender_side" name="tender_side">{side}</select></span>'
                          + "<br>" + field("Retention %", "retention_pct") + field("Retention limit % of contract", "retention_cap_pct")
                          + field("GST % to add", "tax_pct") + field("TDS %", "TDS") + field("Labour cess %", "Labour cess")
                          + "<br>" + field("Advance paid (amount)", "advance_paid") + field("Advance recovery %", "advance_recovery_pct")
                          + field("Quantity allowed above BOQ %", "variation_tolerance_pct")
                          + "<br>" + field("Completion date", "completion_date", kind="date")
                          + field("Extension of time granted, days", "extension_days")
                          + field("Delay damages % per week", "ld_pct_per_week") + field("Delay damages limit %", "ld_cap_pct")
                          + "<br><button>Save terms</button>")

    out = [STYLE, f'<p><a href="/project?name={quoted}">← {e(name)}</a></p><h1>Check a contractor\'s bill</h1>',
           "<p class='note'>Works from your own spreadsheets. Each file is shown back to you before it is used, "
           "and the originals are kept.</p>",
           "<h2>1. The BOQ, with rates</h2>", _status(boq), _upload(app, name, "boq", "Read the BOQ"),
           "<h2>2. The contractor's bill</h2>", _status(claim), _upload(app, name, "claim", "Read the bill"),
           "<p class='note'>Without a bill the check shows progress only and certifies nothing.</p>",
           "<h2>3. What was measured on site</h2>", _status(measured)]
    try:
        has_boq = Folder(folder).find("boq") is not None
    except InputError:
        has_boq = False
    if has_boq:
        out.append(f'<p><a href="/bill/sheet?name={quoted}">Download the measurement sheet</a>: your engineer fills in the '
                   "total done to date against each item they measured.</p>")
    out += [_upload(app, name, "measurements", "Upload the filled sheet"),
            "<p class='note'>Only measured work is certified. An item with no measurement is certified as nothing.</p>",
            "<h2>4. Terms and the bill's date</h2>",
            f"<p class='note'>Have the tender or agreement as a PDF or Word file? <a href='/contract?name={quoted}'>Read these terms from it</a>.</p>",
            terms_status, terms_form,
            "<h2>5. Check</h2>", app.form("/bill/check", hidden + "<button>Check the bill</button>"), _results(app, name)]
    return "".join(out)


def _results(app, name: str) -> str:
    folder, quoted = app.project(name), q(name)
    report = folder / "out" / "report.html"
    if not report.exists():
        return ""
    try:
        dated = billing.terms(folder)["period_to"]
    except InputError as exc:
        return f'<p class="warn">{e(exc)}</p>'
    if not dated:
        return (f'<p>The last bill is closed. <a href="/download?name={quoted}&amp;file=report.html">Its report</a> is kept, '
                "with its certificate in the project's sources folder.</p>")
    made = report.stat().st_mtime
    changed = any(p.stat().st_mtime > made for p in folder.iterdir() if p.is_file())
    out = []
    if changed:
        out.append('<p class="warn">Something changed after this check. Check again before using these figures.</p>')
    try:
        result = billing.certify(folder)
    except Exception as exc:  # the message says which file to correct
        return "".join(out) + f'<p class="warn">{e(exc)}</p>'
    currency = result.project.contract.currency
    if result.project.claim:
        errors = sum(i.severity == "error" for i in result.issues)
        warnings = sum(i.severity == "warning" for i in result.issues)
        rows = [("Claimed (at the bill's rates)", result.claimed_gross), ("Certifiable at BOQ rates", result.certified_gross)]
        if result.tender:
            rows.append(("Tender percentage", result.tender))
        rows.append(("Net payable after tax, retention and deductions", result.net))
        out.append(table(["", f"Amount ({currency})"],
                         [f'<tr><td>{e(label)}</td><td class="n">{value:,.2f}</td></tr>' for label, value in rows]))
        out.append(f"<p>{errors} error(s) to resolve and {warnings} thing(s) to check. They are listed in the report.</p>")
        out.append(f'<p><a href="/download?name={quoted}&amp;file=report.html">Full report</a> · '
                   f'<a href="/bill/certificate?name={quoted}">Payment certificate (Excel)</a> · '
                   f'<a href="/download?name={quoted}&amp;file=certificate.csv">certificate.csv</a></p>')
        out.append("<details><summary>This bill is approved: start the next one</summary>"
                   "<p>What was certified becomes “certified before”, so it cannot be paid twice. Do this once, "
                   "after the engineer has approved the bill.</p>"
                   + app.form("/bill/carry", f'<input type="hidden" name="name" value="{e(name)}"><button>Close this bill</button>')
                   + "</details>")
    else:
        out.append(f"<p>Verified progress: {result.progress_pct:.1f}% of the BOQ value. "
                   f'<a href="/download?name={quoted}&amp;file=report.html">Full report</a></p>')
    return "".join(out)


# Showing what was read ---------------------------------------------------


def _choices(query: dict, auto, roles: tuple) -> dict:
    """The sheets and columns a person changed in the preview."""
    if not query.get("custom"):
        return {}
    choose: dict = {}
    for i, entry in enumerate(auto.sheets):
        if not query.get(f"use_{i}"):
            choose[entry.name] = None
            continue
        head = query.get(f"head_{i}", "")
        columns = {role: int(query[f"c_{i}_{role}"]) for role in roles if query.get(f"c_{i}_{role}", "").isdigit()}
        if head.isdigit() and int(head) and (int(head) != entry.heading_row or columns != entry.columns):
            choose[entry.name] = (int(head), columns)
    return choose


def _read(folder: Path, kind: str, stored: str, query: dict) -> tuple[importer.Reading | None, importer.Reading | None, str]:
    """(what was read with the person's choices, what was found without them, why nothing was read)."""
    path = billing.kept(folder, stored)
    bill = kind == "claim"
    try:
        auto = importer.read(path, bill)
    except InputError as exc:
        auto, why = None, str(exc)
    else:
        why = ""
    if auto is None:
        # Still offer the column choosers, so a layout we did not recognise can be pointed out.
        auto = importer.Reading(sheets=importer.outline(path))
        choose = _choices(query, auto, ROLES[kind])
        if not choose or all(v is None for v in choose.values()):
            return None, auto, why
    else:
        choose = _choices(query, auto, ROLES[kind])
        if not choose:
            return auto, auto, ""
    try:
        return importer.read(path, bill, choose), auto, ""
    except InputError as exc:
        return None, auto, str(exc)


def _sheet_choosers(auto, query: dict, roles: tuple, names: dict = importer.NAMES) -> str:
    custom = bool(query.get("custom"))
    out = []
    for i, entry in enumerate(auto.sheets):
        checked = bool(query.get(f"use_{i}")) if custom else entry.used
        head = query.get(f"head_{i}") if custom and query.get(f"head_{i}") else str(entry.heading_row or "")
        columns = entry.columns
        if custom:
            columns = {role: int(query[f"c_{i}_{role}"]) for role in roles if query.get(f"c_{i}_{role}", "").isdigit()}
        headings = entry.preview[int(head) - 1] if head.isdigit() and 0 < int(head) <= len(entry.preview) else []
        width = max([len(row) for row in entry.preview] + [c + 1 for c in columns.values()] + [1])

        def option(col: int, chosen: int | None) -> str:
            text = headings[col][:30] if col < len(headings) else ""
            return (f'<option value="{col}"{" selected" if chosen == col else ""}>{importer.column_letter(col)}'
                    f'{": " + e(text) if text else ""}</option>')

        selects = "".join(
            f'<span class="field"><label>{e(names[role])}</label><select name="c_{i}_{role}"><option value="">—</option>'
            + "".join(option(c, columns.get(role)) for c in range(min(width, 60))) + "</select></span>"
            for role in roles)
        sample = "".join("<tr><td>" + str(n) + "</td>" + "".join(f"<td>{e(v[:30])}</td>" for v in row[:14]) + "</tr>"
                         for n, row in enumerate(entry.preview[:14], start=1) if any(row))
        out.append(
            f'<p><input type="checkbox" name="use_{i}" id="use_{i}"{" checked" if checked else ""}> '
            f'<label for="use_{i}">Use sheet “{e(entry.name)}”</label> <span class="note">{e(entry.note)}</span></p>'
            f"<details><summary>Columns of “{e(entry.name)}”</summary>"
            f'<span class="field"><label>Headings are in row</label><input name="head_{i}" type="number" min="1" value="{e(head)}"></span><br>'
            f"{selects}<div class='scroll'><table>{sample}</table></div></details>")
    return "".join(out)


def preview_page(app, name: str, query: dict) -> str:
    folder, quoted = app.project(name), q(name)
    kind, stored = query.get("kind", ""), query.get("file", "")
    if kind not in ("boq", "claim"):
        raise InputError("No such page")
    reading, auto, why = _read(folder, kind, stored, query)
    base = f'<input type="hidden" name="name" value="{e(name)}"><input type="hidden" name="kind" value="{kind}"><input type="hidden" name="file" value="{e(stored)}">'
    out = [STYLE, f'<p><a href="/bill?name={quoted}">← Back, without using this</a></p>',
           f"<h1>What was read: {billing.KINDS[kind]}</h1><p class='note'>{e(stored.partition('-')[2])}</p>"]
    adjust = (f'<form method="get" action="/bill/preview">{base}<input type="hidden" name="custom" value="1">'
              + _sheet_choosers(auto, query, ROLES[kind]) + "<button>Read again with these choices</button></form>")
    if reading is None:
        out.append(f'<p class="warn">{e(why)}</p><p>Tick the sheet that holds the table, say which row has the headings and '
                   "which column is which, then read again.</p>" + adjust)
        return "".join(out)

    agreeing = sum(t.agrees for t in reading.totals)
    totals = (f" The file's own totals agree ({agreeing} of {len(reading.totals)})." if reading.totals and agreeing == len(reading.totals)
              else "" if reading.totals else " The file has no total to check the items against.")
    out.append(f"<p><strong>{len(reading.lines)} {'items' if kind == 'boq' else 'lines'}, {reading.total:,.2f}"
               f"{'' if kind == 'boq' else ' claimed this bill'}.</strong>{e(totals)}</p>")
    out += [f'<p class="warn">{e(w)}</p>' for w in reading.warnings[:8]]
    if len(reading.warnings) > 8:
        out.append("<details><summary>" + f"{len(reading.warnings) - 8} more note(s)</summary>"
                   + "".join(f"<p>{e(w)}</p>" for w in reading.warnings[8:200]) + "</details>")

    use = [base, '<input type="hidden" name="custom" value="1">' if query.get("custom") else ""]
    use += [f'<input type="hidden" name="{e(k)}" value="{e(v)}">' for k, v in query.items() if k.startswith(("use_", "head_", "c_"))]
    if kind == "boq":
        rows = [f"<tr><td>{e(line.code)}</td><td>{e(line.description[:110])}</td><td>{e(line.unit)}</td>"
                f'<td class="n">{"rate only" if line.rate_only else number(line.qty)}</td><td class="n">{number(line.rate)}</td>'
                f'<td class="n">{line.amount:,.2f}</td></tr>' for line in reading.lines[:SHOWN_ITEMS]]
        listing = table(["Item", "Description", "Unit", "Quantity", "Rate", "Amount"], rows)
        if len(reading.lines) > SHOWN_ITEMS:
            listing += f"<p class='note'>…and {len(reading.lines) - SHOWN_ITEMS} more.</p>"
        out.append(app.form("/bill/use", "".join(use) + "<button>Use these items</button>") + listing)
    else:
        try:
            boq = billing.current_boq(folder)
        except InputError as exc:
            out.append(f'<p class="warn">{e(exc)}</p>')
            return "".join(out) + "<details><summary>Sheets and columns</summary>" + adjust + "</details>"
        matched = importer.match(reading, boq)
        ask = [how for _, code, how in matched if code is None or how == importer.UNSURE]
        if ask:
            out.append(f'<p class="warn">{len(ask)} line(s) need your eye: they are shaded, at the top. Type the BOQ item number, '
                       "or leave it empty if the work is not in the BOQ.</p>")
        rows = []
        doubtful = lambda pair: not (pair[1][1] is None or pair[1][2] == importer.UNSURE)
        for i, (line, code, how) in sorted(enumerate(matched), key=doubtful):  # those needing a decision first
            shade = ' class="ask"' if code is None or how == importer.UNSURE else ""
            item = boq[code].description[:70] if code else ""
            rows.append(f"<tr{shade}><td>{line.row}</td><td>{e(line.description[:80] or line.code)}</td>"
                        f'<td class="n">{number(line.bill.get("qty_this"))}</td><td class="n">{number(line.bill.get("qty_cumulative"))}</td>'
                        f'<td class="n">{number(line.rate)}</td><td><input name="m{i}" list="boqitems" value="{e(code or "")}"></td>'
                        f'<td>{e(item)}<div class="note">{e(how)}</div></td></tr>')
        options = "".join(f'<option value="{e(code)}">{e(item.description[:70])}</option>' for code, item in boq.items())
        listing = table(["Row", "The bill says", "This bill", "To date", "Rate", "BOQ item", "Matched to"], rows)
        out.append(app.form("/bill/use", "".join(use) + f'<input type="hidden" name="lines" value="{len(matched)}">'
                            f'<datalist id="boqitems">{options}</datalist><button>Use this bill</button>' + listing
                            + "<button>Use this bill</button>"))
    out.append("<details><summary>Sheets and columns (open if something looks wrong)</summary>" + adjust + "</details>")
    if reading.skipped:
        rows = [f"<tr><td>{e(sheet)}</td><td>{row}</td><td>{e(reason)}</td><td>{e(text[:120])}</td></tr>"
                for sheet, row, reason, text in reading.skipped[:300]]
        out.append(f"<details><summary>{len(reading.skipped)} row(s) read as headings or notes, not as items</summary>"
                   + table(["Sheet", "Row", "Taken as", "Text"], rows) + "</details>")
    return "".join(out)


# Addresses -------------------------------------------------------------------


def get(app, path: str, query: dict):
    """A page's inside as text, or (bytes, type, extra headers); None when the address is not ours."""
    name = query.get("name", "")
    if path == "/bill":
        return bill_page(app, name)
    if path == "/bill/preview":
        return preview_page(app, name, query)
    sheet_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    if path == "/bill/sheet":
        folder = app.project(name)
        return billing.measurement_sheet(folder), sheet_type, {"Content-Disposition": 'attachment; filename="measurements.xlsx"'}
    if path == "/bill/certificate":
        folder = app.project(name)
        book = billing.certificate_book(billing.certify(folder))
        return book, sheet_type, {"Content-Disposition": 'attachment; filename="certificate.xlsx"'}
    return None


def post(app, path: str, fields: dict, files: list) -> tuple[str, str] | None:
    """(where to go next, message); None when the address is not ours."""
    name = fields.get("name", "").strip()
    here = f"/bill?name={q(name)}"
    if path not in ("/bill/upload", "/bill/use", "/bill/terms", "/bill/check", "/bill/carry"):
        return None
    folder = app.project(name)
    if path == "/bill/upload":
        kind = fields.get("kind", "")
        if kind not in billing.KINDS or len(files) != 1:
            raise InputError("Choose one file")
        stored = billing.keep(folder, kind, *files[0])
        if kind == "measurements":
            return here, billing.use_measurements(folder, stored)
        return f"/bill/preview?name={q(name)}&kind={kind}&file={q(stored)}", ""
    if path == "/bill/use":
        kind = fields.get("kind", "")
        if kind not in ("boq", "claim"):
            raise InputError("Unknown action")
        reading, _, why = _read(folder, kind, fields.get("file", ""), fields)
        if reading is None:
            raise InputError(why or "Nothing was read")
        if kind == "boq":
            return here, billing.use_boq(folder, reading)
        lines = int(fields["lines"]) if fields.get("lines", "").isdigit() else 0
        return here, billing.use_claim(folder, reading, {i: fields.get(f"m{i}", "") for i in range(min(lines, len(reading.lines)))})
    if path == "/bill/terms":
        return here, billing.save_terms(folder, fields)
    if path == "/bill/check":
        run = run_checks(folder, folder / "out")
        if run.bill and run.bill.project.claim:
            return here, "Checked. The figures are under step 5."
        return here, "Checked progress. No contractor's bill is loaded, so nothing is certified."
    return here, billing.carry_forward(folder)


def fallback(path: str, fields: dict) -> str:
    """Where to go after a refused action."""
    here = f"/bill?name={q(fields.get('name', ''))}"
    if path == "/bill/use" and fields.get("kind") in ("boq", "claim"):
        return f"/bill/preview?name={q(fields.get('name', ''))}&kind={fields['kind']}&file={q(fields.get('file', ''))}"
    return here
