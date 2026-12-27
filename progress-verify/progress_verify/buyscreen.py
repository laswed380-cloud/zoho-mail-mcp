"""The purchase check in the browser: orders, delivery notes and invoices from a person's own
spreadsheets, each shown back before it is used, then one list of what to resolve."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

from . import billing, buying, registers
from .billscreen import STYLE, _choices, _sheet_choosers, _status, _upload, e, number, q, table
from .loaders import Folder, InputError, load_procurement
from .runner import run_checks

SHOWN = 60
ASKED = 200  # doubtful items put to a person on one page
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def buy_page(app, name: str) -> str:
    folder, quoted = app.project(name), q(name)
    hidden = f'<input type="hidden" name="name" value="{e(name)}">'

    def orders() -> str:
        lines = buying.current_orders(folder)
        return f"{len(lines)} line(s) on {len({l.po for l in lines})} order(s)." if lines else ""

    def deliveries() -> str:
        if Folder(folder).find("deliveries") is None:
            return ""
        lines = load_procurement(folder).deliveries if Folder(folder).find("orders") else []
        return f"{len(lines)} line(s) on {len({d.ref for d in lines})} delivery note(s)." if lines else "Delivery notes loaded."

    def invoices() -> str:
        found = buying.load_register(folder)
        return f"{len(found)} invoice(s)." if found else "Invoices loaded." if Folder(folder).find("invoices") else ""

    try:
        settings = buying.settings(folder)
        warn = ""
    except InputError as exc:
        settings, warn = {}, f'<p class="warn">{e(exc)}</p>'

    def field(label: str, key: str, hint: str = "") -> str:
        return (f'<span class="field"><label for="{key}">{e(label)}</label>'
                f'<input id="{key}" name="{key}" value="{e(settings.get(key, ""))}" placeholder="{e(hint)}"></span>')

    form = app.form("/buy/settings", hidden + field("Your GSTIN", "gstin", "optional")
                    + field("Over-delivery allowed %", "over_delivery_pct", "0")
                    + field("Rate above order allowed %", "rate_tolerance_pct", "0") + "<br><button>Save</button>")
    out = [STYLE, f'<p><a href="/project?name={quoted}">← {e(name)}</a></p><h1>Check purchases and invoices</h1>',
           "<p class='note'>Works from your own spreadsheets, such as your accounting program's registers exported to Excel. "
           "Each file is shown back to you before it is used, and the originals are kept.</p>",
           "<h2>1. Purchase orders</h2>", _status(orders), _upload(app, name, "orders", "Read the orders", "/buy/upload"),
           "<p class='note'>Needed to check quantities and rates. Without them only the invoices themselves are checked.</p>",
           "<h2>2. What was delivered (GRN)</h2>", _status(deliveries), _upload(app, name, "deliveries", "Read the delivery notes", "/buy/upload"),
           "<p class='note'>With orders loaded, nothing is payable that has not arrived.</p>",
           "<h2>3. Supplier invoices</h2>", _status(invoices), _upload(app, name, "invoices", "Read the invoices", "/buy/upload"),
           "<h2>4. Your GSTIN and allowances</h2>", warn, form,
           "<h2>5. Check</h2>", app.form("/buy/check", hidden + "<button>Check the purchases</button>"), _results(app, name)]
    return "".join(out)


def _results(app, name: str) -> str:
    folder, quoted = app.project(name), q(name)
    saved = folder / "out" / "procurement.json"
    if not saved.exists():
        return ""
    try:
        found = json.loads(saved.read_text(encoding="utf-8"))
        rows = [("Billed, not yet paid", found["billed"]), ("Held back", found["held"]),
                ("Payable by order and delivery, once the points below are settled", found["payable"])]
        out = []
        made = saved.stat().st_mtime
        if any(p.stat().st_mtime > made for p in folder.iterdir() if p.is_file()):
            out.append('<p class="warn">Something changed after this check. Check again before using these figures.</p>')
        if found["orders"]:
            out.append(table(["", f"Amount ({found['currency']}, before tax)"],
                             [f'<tr><td>{e(label)}</td><td class="n">{Decimal(value):,.2f}</td></tr>' for label, value in rows]))
        else:
            out.append("<p>No purchase orders are loaded, so quantities and rates were not matched.</p>")
        out.append(f"<p>{int(found['errors'])} thing(s) to resolve before paying and {int(found['warnings'])} to check.</p>")
        out.append("<ul>" + "".join(f"<li>{e(message)}</li>" for message in found["first"]) + "</ul>")
    except (ValueError, KeyError, TypeError, ArithmeticError, OSError):
        return '<p class="warn">The last check cannot be read. Check again.</p>'
    out.append(f'<p><a href="/buy/exceptions?name={quoted}">The list to resolve (Excel)</a> · '
               f'<a href="/download?name={quoted}&amp;file=procurement.html">Full report</a></p>')
    return "".join(out)


def _read(folder: Path, kind: str, stored: str, query: dict):
    """(what was read with the person's choices, what was found without them, why nothing was read)."""
    path = billing.kept(folder, stored)
    roles = registers.ROLES[kind]
    try:
        auto, why = registers.read(path, kind), ""
    except InputError as exc:
        auto, why = registers.Register(kind, sheets=registers.outline(path)), str(exc)
    choose = _choices(query, auto, roles)
    if not choose or (why and all(v is None for v in choose.values())):
        return (None if why else auto), auto, why
    try:
        return registers.read(path, kind, choose), auto, ""
    except InputError as exc:
        return None, auto, str(exc)


def _short(day) -> str:
    return f'<span style="white-space:nowrap">{day:%d %b %y}</span>' if day else ""


def _listing(read: registers.Register) -> str:
    kind = read.kind
    rows = []
    shown = [(v, i) for v, i in read.items][:SHOWN]
    for v, i in shown:
        rows.append(f"<tr><td>{e(v.number)}</td><td>{_short(v.date)}</td><td>{e(v.supplier[:40])}</td>"
                    + (f"<td>{e(v.po)}</td>" if kind != "orders" else "")
                    + f"<td>{e(i.name[:60])}</td><td class='n'>{number(i.qty)}</td><td>{e(i.unit)}</td>"
                    + (f"<td class='n'>{number(i.rejected) if i.rejected else ''}</td>" if kind == "deliveries" else
                       f"<td class='n'>{number(i.rate)}</td><td class='n'>{number(i.amount)}</td>") + "</tr>")
    heading = ["Number", "Date", "Supplier"] + (["Order"] if kind != "orders" else []) + ["Item", "Quantity", "Unit"] + (
        ["Rejected"] if kind == "deliveries" else ["Rate", "Amount"])
    out = table(heading, rows) if rows else ""
    if len(read.items) > SHOWN:
        out += f"<p class='note'>…and {len(read.items) - SHOWN} more lines.</p>"
    if kind == "invoices" and (bare := [v for v in read.vouchers if not v.items]):
        rows = [f"<tr><td>{e(v.number)}</td><td>{_short(v.date)}</td><td>{e(v.supplier[:40])}</td><td>{e(v.gstin)}</td>"
                f"<td class='n'>{number(v.total if v.total is not None else v.taxable)}</td></tr>" for v in bare[:SHOWN]]
        out += "<h3>Invoices without item lines</h3>" + table(["Number", "Date", "Supplier", "GSTIN", "Amount"], rows)
    return out


def _linking(folder: Path, read: registers.Register) -> str:
    """For lines not plainly on an order: which order line are they?"""
    entries = buying.suggestions(folder, read)
    if not entries:
        return ""
    doubtful = [x for x in entries if not x["sure"]]
    out = f"<p>{len(entries) - len(doubtful)} of {len(entries)} different item(s) match an order line by name.</p>"
    if not doubtful:
        return out

    def value(line) -> str:
        return json.dumps([line.po, line.material]) if line is not None else ""

    hidden, rows = [], []
    for n, entry in enumerate(doubtful[:ASKED]):
        options = '<option value="">not on any order</option>' + "".join(
            f'<option value="{e(value(o))}"{" selected" if o is entry["guess"] else ""}>'
            f"{e(o.po)} · {e(o.material[:50])} · {number(o.qty)} {e(o.unit)} @ {number(o.rate)}</option>" for o in entry["choices"])
        hidden.append(f'<input type="hidden" name="k{n}" value="{e(entry["key"])}">'
                      f'<input type="hidden" name="g{n}" value="{e(value(entry["guess"]))}">')
        rows.append(f'<tr class="ask"><td>{e(entry["name"][:70])}</td><td>{e(entry["po"] or "-")}</td><td>{e(entry["supplier"][:30])}</td>'
                    f'<td class="n">{entry["count"]}</td><td><select name="v{n}">{options}</select><div class="note">{e(entry["how"])}</div></td></tr>')
    out += f'<input type="hidden" name="links" value="{len(rows)}">' + "".join(hidden)
    more = f" The first {ASKED} are shown; the rest stay unmatched." if len(doubtful) > ASKED else ""
    out += (f'<p class="warn">{len(doubtful)} need your eye. Pick the order line each one is; the names are often worded '
            f"differently.{more}</p>" + table(["The register says", "Order quoted", "Supplier", "Lines", "Order line"], rows))
    return out


def preview_page(app, name: str, query: dict) -> str:
    folder, quoted = app.project(name), q(name)
    kind, stored = query.get("kind", ""), query.get("file", "")
    if kind not in registers.KINDS:
        raise InputError("No such page")
    read, auto, why = _read(folder, kind, stored, query)
    base = f'<input type="hidden" name="name" value="{e(name)}"><input type="hidden" name="kind" value="{kind}"><input type="hidden" name="file" value="{e(stored)}">'
    out = [STYLE, f'<p><a href="/buy?name={quoted}">← Back, without using this</a></p>',
           f"<h1>What was read: {registers.KINDS[kind]}</h1><p class='note'>{e(stored.partition('-')[2])}</p>"]
    adjust = (f'<form method="get" action="/buy/preview">{base}<input type="hidden" name="custom" value="1">'
              + _sheet_choosers(auto, query, registers.ROLES[kind], registers.NAMES) + "<button>Read again with these choices</button></form>")
    if read is None:
        out.append(f'<p class="warn">{e(why)}</p><p>Tick the sheet that holds the table, say which row has the headings and '
                   "which column is which, then read again.</p>" + adjust)
        return "".join(out)
    noun = {"orders": "order(s)", "deliveries": "delivery note(s)", "invoices": "invoice(s)"}[kind]
    out.append(f"<p><strong>{len(read.vouchers)} {noun}, {len(read.items)} item line(s).</strong></p>")
    out += [f'<p class="warn">{e(w)}</p>' for w in read.warnings[:8]]
    use = [base, '<input type="hidden" name="custom" value="1">' if query.get("custom") else ""]
    use += [f'<input type="hidden" name="{e(k)}" value="{e(v)}">' for k, v in query.items() if k.startswith(("use_", "head_", "c_"))]
    try:
        linking = _linking(folder, read)
    except InputError as exc:
        linking = f'<p class="warn">{e(exc)}</p>'
    out.append(app.form("/buy/use", "".join(use) + linking + "<button>Use these</button>") + _listing(read))
    out.append("<details><summary>Sheets and columns (open if something looks wrong)</summary>" + adjust + "</details>")
    if read.skipped:
        rows = [f"<tr><td>{e(sheet)}</td><td>{row}</td><td>{e(reason)}</td><td>{e(text[:100])}</td></tr>"
                for sheet, row, reason, text in read.skipped[:300]]
        out.append(f"<details><summary>{len(read.skipped)} row(s) left out</summary>" + table(["Sheet", "Row", "Why", "Text"], rows) + "</details>")
    return "".join(out)


def get(app, path: str, query: dict):
    name = query.get("name", "")
    if path == "/buy":
        return buy_page(app, name)
    if path == "/buy/preview":
        return preview_page(app, name, query)
    if path == "/buy/exceptions":
        folder = app.project(name)
        result = run_checks(folder, folder / "out").purchases
        if result is None:
            raise InputError("Nothing to check yet")
        return buying.exceptions_book(result), XLSX, {"Content-Disposition": 'attachment; filename="to-resolve.xlsx"'}
    return None


def post(app, path: str, fields: dict, files: list) -> tuple[str, str] | None:
    name = fields.get("name", "").strip()
    here = f"/buy?name={q(name)}"
    if path not in ("/buy/upload", "/buy/use", "/buy/settings", "/buy/check"):
        return None
    folder = app.project(name)
    if path == "/buy/upload":
        kind = fields.get("kind", "")
        if kind not in registers.KINDS or len(files) != 1:
            raise InputError("Choose one file")
        stored = billing.keep(folder, kind, *files[0])
        return f"/buy/preview?name={q(name)}&kind={kind}&file={q(stored)}", ""
    if path == "/buy/use":
        kind = fields.get("kind", "")
        if kind not in registers.KINDS:
            raise InputError("Unknown action")
        read, _, why = _read(folder, kind, fields.get("file", ""), fields)
        if read is None:
            raise InputError(why or "Nothing was read")
        message = buying.use(folder, kind, read)
        count = min(int(fields["links"]), ASKED) if fields.get("links", "").isdigit() else 0
        # An answer is kept, including "none" where a guess was offered; a line left as it was is not.
        choices = {fields[f"k{n}"]: fields.get(f"v{n}", "") for n in range(count)
                   if fields.get(f"k{n}") and (fields.get(f"v{n}") or fields.get(f"g{n}"))}
        if choices:
            buying.save_links(folder, choices)
        return here, message
    if path == "/buy/settings":
        return here, buying.save_settings(folder, fields)
    run = run_checks(folder, folder / "out")
    if run.purchases is None:
        raise InputError("Load orders or invoices first")
    return here, "Checked. The results are under step 5."


def fallback(path: str, fields: dict) -> str:
    if path == "/buy/use" and fields.get("kind") in registers.KINDS:
        return f"/buy/preview?name={q(fields.get('name', ''))}&kind={fields['kind']}&file={q(fields.get('file', ''))}"
    return f"/buy?name={q(fields.get('name', ''))}"
