"""Key terms of a contract in the browser: add the documents, read them, check each figure against
the words it came from, and pass the chosen ones to the bill check."""

from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path

from . import billing, contracts, document
from .billscreen import STYLE, e, q, table
from .loaders import InputError

STORE = "contract-documents.json"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_BYTES = 60 * 1024 * 1024
MAX_FILES = 12
SETTABLE = ("retention_pct", "retention_cap_pct", "advance_recovery_pct", "ld_pct_per_week", "ld_cap_pct", "variation_tolerance_pct")
QUOTES = """<style>
blockquote { margin: .25rem 0 .5rem; padding: .35rem .7rem; border-left: 3px solid var(--line); background: var(--soft);
  overflow-wrap: anywhere; font-size: .92rem; }
blockquote footer { opacity: .7; margin-top: .25rem; font-size: .85rem; } mark { background: #fd05; color: inherit; font-weight: 600; }
h3 { font-size: 1rem; margin: 1.1rem 0 .1rem; } .figure { margin: 0; font-size: 1.15rem; }
</style>"""


def listed(folder: Path) -> list[str]:
    """The contract documents in this project, as stored."""
    path = Path(folder) / STORE
    if not path.exists():
        return []
    try:
        names = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(names, list):
            raise ValueError
    except (ValueError, OSError) as exc:
        raise InputError(f"{STORE} cannot be read: remove it on the project page") from exc
    return [n for n in names if isinstance(n, str) and Path(n).name == n and (Path(folder) / "sources" / n).is_file()]


def _save(folder: Path, names: list[str]) -> None:
    (Path(folder) / STORE).write_text(json.dumps(names, indent=2), encoding="utf-8")


def keep(folder: Path, name: str, data: bytes) -> str:
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    stem, suffix = Path(name).stem, Path(name).suffix.casefold()
    if suffix == ".doc":
        raise InputError(f"{name} is an old-style Word file. Open it in Word and save it as .docx or PDF")
    if suffix not in contracts.DOCUMENTS:
        raise InputError(f"{name}: give the contract as a PDF or a Word (.docx) file")
    if len(data) > MAX_BYTES:
        raise InputError(f"{name} is larger than {MAX_BYTES // 2**20} MB. Save a smaller copy (without scanned drawings)")
    stored = f"contract-{billing.clean_stem(stem)}{suffix}"
    (billing.sources(folder) / stored).write_bytes(data)
    return stored


def shown_name(stored: str) -> str:
    return stored.removeprefix("contract-")


def read(folder: Path) -> contracts.Findings:
    names = listed(folder)
    if not names:
        raise InputError("Add the contract first (step 1)")
    return contracts.find([contracts.read_document(billing.kept(folder, n), shown_name(n)) for n in names])


def _as_data(found: contracts.Findings, names: list[str]) -> dict:
    terms = []
    for term in found.terms:
        choices = [{"says": contracts.says(group[0]), "found": len(group),
                    "hits": [[h.doc, h.page, h.before, h.match, h.after] for h in group[:4]]} for group in term.choices[:5]]
        terms.append({"label": term.label, "status": term.status, "note": term.note, "choices": choices})
    return {"files": names, "terms": terms, "clauses": found.clauses, "documents": found.documents,
            "warnings": found.warnings, "bill": contracts.for_the_bill_check(found)}


def _saved(folder: Path) -> dict | None:
    path = Path(folder) / "out" / "terms.json"
    if not path.is_file():
        return None
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
        if not all(key in found for key in ("files", "terms", "clauses", "warnings", "bill")):
            raise ValueError
    except (ValueError, TypeError, OSError) as exc:
        raise InputError("The last reading cannot be opened. Read the documents again") from exc
    return found


def _quote(hit: list) -> str:
    doc, page, before, match, after = hit
    where = f"{doc}, page {page}" if page else doc
    return f"<blockquote>{e(before)}<mark>{e(match)}</mark>{e(after)}<footer>{e(where)}</footer></blockquote>"


def _findings(found: dict) -> str:
    out = [f'<p class="warn">{e(w)}</p>' for w in found["warnings"]]
    for term in found["terms"]:
        if not term["choices"]:
            continue
        first, others = term["choices"][0], term["choices"][1:]
        out.append(f"<h3>{e(term['label'])}</h3><p class='figure'><strong>{e(first['says'])}</strong></p>" + _quote(first["hits"][0]))
        if others:
            out.append("<p class='warn'>Another figure is also given: " + e("; ".join(c["says"] for c in others))
                       + ". Read both.</p><details><summary>Show the other figure(s)</summary>"
                       + "".join(f"<p><strong>{e(c['says'])}</strong></p>" + _quote(c["hits"][0]) for c in others) + "</details>")
        if len(first["hits"]) > 1:
            more = "".join(_quote(h) for h in first["hits"][1:])
            out.append(f"<details><summary>Also on {first['found'] - 1} other page(s)</summary>{more}</details>")
    missing = [f"<tr><td>{e(t['label'])}</td><td>{e(t['note'])}</td></tr>" for t in found["terms"] if not t["choices"]]
    if missing:
        out.append("<h3>No figure found</h3>" + table(["Term", "What the documents show"], missing))
    rows = []
    for name, file, page, pages in found["clauses"]:
        if not pages:
            where = "no mention found"
        else:
            where = f"{file}, page {page}" + (f" and {pages - 1} more" if pages > 1 else "") if page else file
        rows.append(f"<tr><td>{e(name)}</td><td>{e(where)}</td></tr>")
    out.append("<h3>Other clauses: where to look</h3>" + table(["Subject", "Mentioned"], rows)
               + "<p class='note'>A mention is not a proper clause, and “no mention” can be a different wording. "
                 "Have a contract you will sign read by someone who knows contracts.</p>")
    return "".join(out)


def _use_form(app, name: str, found: dict) -> str:
    if not found["bill"]:
        return "<p class='note'>No figure for the bill check was found in these documents.</p>"
    rows = [f'<input type="hidden" name="name" value="{e(name)}">']
    for setting, value, label, caution, ticked in found["bill"]:
        rows.append(f'<p><label><input type="checkbox" name="use_{e(setting)}" value="1"{" checked" if ticked else ""}> {e(label)}</label> '
                    f'<input name="value_{e(setting)}" value="{e(value)}" inputmode="decimal" size="8" aria-label="{e(label)}">'
                    + (f"<br><span class='note'>{e(caution)}</span>" if caution else "") + "</p>")
    return app.form("/contract/use", "".join(rows) + "<button>Put the ticked figures into the bill check</button>")


def contract_page(app, name: str) -> str:
    folder, quoted = app.project(name), q(name)
    hidden = f'<input type="hidden" name="name" value="{e(name)}">'
    out = [STYLE, QUOTES, f'<p><a href="/project?name={quoted}">← {e(name)}</a></p><h1>Find the key terms in a contract</h1>',
           "<p class='note'>Add the tender or agreement, its schedules and the general conditions, as PDF or Word. Each figure is "
           "shown with the page and the words it came from. It matches wording and does not read as a lawyer does, so check "
           "each one before you rely on it.</p>", "<h2>1. The documents</h2>"]
    try:
        names = listed(folder)
    except InputError as exc:
        return "".join(out) + f'<p class="warn">{e(exc)}</p>'
    if names:
        items = "".join(f"<li>{e(shown_name(n))} " + app.form("/contract/remove", hidden + f'<input type="hidden" name="file" value="{e(n)}">'
                        "<button>Remove</button>", inline=True) + "</li>" for n in names)
        out.append(f"<ul>{items}</ul>")
    out.append(app.form("/contract/upload", hidden + '<input type="file" name="files" accept=".pdf,.docx,.txt" multiple required> '
                        "<button>Add</button>", upload=True))
    out.append("<h2>2. Read them</h2>" + app.form("/contract/read", hidden + "<button>Find the key terms</button> "
                                                   "<span class='note'>A large document takes up to a minute.</span>"))
    try:
        found = _saved(folder)
        if found:
            if sorted(found["files"]) != sorted(names):
                out.append('<p class="warn">The documents changed after this reading. Read them again.</p>')
            out.append(_findings(found))
            out.append(f'<p><a href="/contract/excel?name={quoted}">The terms as Excel</a> · <a href="/contract/report?name={quoted}">As a page to print</a></p>')
            out.append("<h2>3. Use in the bill check</h2>" + _use_form(app, name, found))
            out.append(f'<p><a href="/bill?name={quoted}">Go to the bill check</a></p>')
    except (InputError, KeyError, TypeError, ValueError, IndexError) as exc:
        out.append(f'<p class="warn">{e(exc) if isinstance(exc, InputError) else "The last reading cannot be shown. Read the documents again."}</p>')
    return "".join(out)


def book(found: dict) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    workbook = Workbook()
    workbook.remove(workbook.active)

    def sheet(title: str, header: list, rows: list, widths: list) -> None:
        tab = workbook.create_sheet(title)
        for r, row in enumerate([header, *rows], start=1):
            for c, value in enumerate(row, start=1):
                cell = tab.cell(r, c, value)
                if isinstance(value, str):
                    cell.data_type = "s"  # words from the documents are never a formula
                cell.alignment = Alignment(wrap_text=True, vertical="top")
                if r == 1:
                    cell.font, cell.fill = Font(bold=True), PatternFill("solid", fgColor="DDDDDD")
        for c, width in enumerate(widths):
            tab.column_dimensions[chr(65 + c)].width = width
        tab.freeze_panes = "A2"

    rows = []
    for term in found["terms"]:
        if not term["choices"]:
            rows.append([term["label"], "", "", "", "", term["note"]])
        for i, choice in enumerate(term["choices"]):
            doc, page, before, match, after = choice["hits"][0]
            rows.append([term["label"], choice["says"], doc, page or "", before + match + after, "another figure" if i else ""])
    sheet("Terms", ["Term", "Figure", "Document", "Page", "Words it came from", "Note"], rows, [40, 28, 30, 8, 90, 34])
    sheet("Clauses", ["Subject", "Document", "First page", "Pages that mention it"],
          [[name, file, page or "", pages] for name, file, page, pages in found["clauses"]], [40, 30, 12, 22])
    out = BytesIO()
    workbook.save(out)
    return out.getvalue()


def get(app, path: str, query: dict):
    name = query.get("name", "")
    if path == "/contract":
        return contract_page(app, name)
    if path in ("/contract/excel", "/contract/report"):
        found = _saved(app.project(name))
        if not found:
            raise InputError("Read the documents first")
        if path == "/contract/excel":
            return book(found), XLSX, {"Content-Disposition": 'attachment; filename="contract-terms.xlsx"'}
        body = QUOTES + f"<h1>Key terms: {e(name)}</h1>" + _findings(found).replace("<details>", "<details open>")
        return document.page(f"Key terms: {name}", body).encode("utf-8"), "text/html; charset=utf-8", {}
    return None


def post(app, path: str, fields: dict, files: list) -> tuple[str, str] | None:
    name = fields.get("name", "").strip()
    here = f"/contract?name={q(name)}"
    if path not in ("/contract/upload", "/contract/remove", "/contract/read", "/contract/use"):
        return None
    folder = app.project(name)
    if path == "/contract/upload":
        if not files:
            raise InputError("Choose a file")
        names = listed(folder)
        added = [keep(folder, filename, data) for filename, data in files]
        names += [n for n in dict.fromkeys(added) if n not in names]
        if len(names) > MAX_FILES:
            raise InputError(f"At most {MAX_FILES} documents: remove some first")
        _save(folder, names)
        return here, f"{len(added)} document(s) added. Now press Find the key terms."
    if path == "/contract/remove":
        _save(folder, [n for n in listed(folder) if n != fields.get("file")])
        return here, "Removed from the list. The file itself is kept in the project's sources folder."
    if path == "/contract/read":
        names = listed(folder)
        found = _as_data(read(folder), names)
        out = folder / "out"
        out.mkdir(parents=True, exist_ok=True)
        (out / "terms.json").write_text(json.dumps(found), encoding="utf-8")
        got = sum(1 for t in found["terms"] if t["choices"])
        return here, f"Read. Figures found for {got} of {len(found['terms'])} terms: check each against its words below."
    chosen = {s: fields.get(f"value_{s}", "") for s in SETTABLE if fields.get(f"use_{s}")}
    if not chosen:
        raise InputError("Tick at least one figure")
    billing.set_terms(folder, chosen)
    return f"/bill?name={q(name)}", f"{len(chosen)} term(s) put into the bill check. See step 4."


def fallback(path: str, fields: dict) -> str:
    return f"/contract?name={q(fields.get('name', ''))}"
