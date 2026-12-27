"""Cube and reinforcement test results in the browser: upload the register as it is kept, see what
was read, then judge it against IS 456 and IS 1786."""

from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import billing, labchecks, labresults
from .billscreen import STYLE, _choices, _sheet_choosers, _status, _upload, e, number, q, table
from .loaders import InputError
from .standards import CUBE_SOURCE, STEEL_SOURCE

SHOWN = 60
SETTINGS = "lab.json"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def settings(folder: Path) -> dict:
    path = Path(folder) / SETTINGS
    if not path.exists():
        return {}
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(found, dict):
            raise ValueError
    except (ValueError, OSError) as exc:
        raise InputError(f"{SETTINGS} cannot be read: remove it on the project page") from exc
    return found


def _save(folder: Path, found: dict) -> None:
    (Path(folder) / SETTINGS).write_text(json.dumps(found, indent=2), encoding="utf-8")


def deviations(text: str) -> dict[int, Decimal]:
    """"M25=3.2, M30 = 4" -> {25: 3.2, 30: 4}."""
    out: dict[int, Decimal] = {}
    for part in re.split(r"[,;\n]+", text or ""):
        if not part.strip():
            continue
        match = re.fullmatch(r"\s*M\s*-?\s*(\d{2})\s*[=:]\s*(\d+(?:\.\d+)?)\s*", part, re.I)
        try:
            value = Decimal(match[2]) if match else None
        except InvalidOperation:
            value = None
        if value is None or not Decimal(1) <= value <= Decimal(10):
            raise InputError(f"'{part.strip()}' is not a standard deviation such as M25=3.5 (between 1 and 10 N/mm2)")
        out[int(match[1])] = value
    return out


def _chosen(found: dict) -> dict:
    """The sheet and column choices as they were saved."""
    return {sheet: None if value is None else (value[0], value[1]) for sheet, value in (found.get("choose") or {}).items()}


def load(folder: Path, kind: str) -> labresults.LabRead | None:
    """The register in use, read again from the file as it was uploaded."""
    used = settings(folder).get(kind)
    if not used:
        return None
    return labresults.read(billing.kept(folder, used["file"]), kind, _chosen(used))


def run(folder: Path) -> tuple[labchecks.CubeReport | None, labchecks.SteelReport | None]:
    cubes, steel = load(folder, "cubes"), load(folder, "steel")
    if cubes is None and steel is None:
        raise InputError("Upload a cube register or reinforcement test results first")
    sds = deviations(settings(folder).get("sd", ""))
    return (labchecks.check_cubes(cubes.items, sds) if cubes else None), (labchecks.check_steel(steel.items) if steel else None)


def lab_page(app, name: str) -> str:
    folder, quoted = app.project(name), q(name)
    hidden = f'<input type="hidden" name="name" value="{e(name)}">'
    try:
        saved, warn = settings(folder), ""
    except InputError as exc:
        saved, warn = {}, f'<p class="warn">{e(exc)}</p>'

    def loaded(kind: str):
        def work() -> str:
            found = load(folder, kind)
            return f"{len(found.items)} result(s) from {saved[kind]['file'].partition('-')[2]}." if found else ""
        return work

    out = [STYLE, f'<p><a href="/project?name={quoted}">← {e(name)}</a></p><h1>Check cube and steel test results</h1>', warn,
           "<p class='note'>Concrete cubes are judged by IS 456 and reinforcement bars by IS 1786. Upload the register as it is "
           "kept; it is shown back to you before it is used.</p>",
           "<h2>1. Cube test register</h2>", _status(loaded("cubes")), _upload(app, name, "cubes", "Read the cube results", "/lab/upload"),
           "<p class='note'>One row per cube or per sample, with strengths or loads in kN. Dates, grade, location and the quantity "
           "poured are used where written.</p>",
           "<h2>2. Reinforcement test results</h2>", _status(loaded("steel")), _upload(app, name, "steel", "Read the steel results", "/lab/upload"),
           "<p class='note'>Yield or proof stress, tensile strength, elongation and weight per metre, with the bar size and grade.</p>",
           "<h2>3. Standard deviation (optional)</h2>",
           app.form("/lab/settings", hidden + f'<input name="sd" value="{e(saved.get("sd", ""))}" placeholder="M25=3.5, M30=4.2"> '
                    "<button>Save</button><div class='note'>Only if one has been established from 30 or more results. Otherwise the "
                    "standard's assumed values are used.</div>"),
           "<h2>4. Check</h2>", app.form("/lab/check", hidden + "<button>Check the results</button>"), _results(app, name)]
    return "".join(out)


def _results(app, name: str) -> str:
    folder, quoted = app.project(name), q(name)
    path = folder / "out" / "lab.json"
    if not path.exists():
        return ""
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
        out = []
        made = path.stat().st_mtime
        if any(p.is_file() and p.stat().st_mtime > made for p in [*folder.iterdir(), *(folder / "sources").glob("*")]):
            out.append('<p class="warn">Something changed after this check. Check again before using these results.</p>')
        out.append(f"<p><strong>{int(found['errors'])} failure(s) or error(s) and {int(found['warnings'])} thing(s) to check.</strong></p>")
        if found["grades"]:
            rows = [f"<tr><td>{e(g[0])}</td>" + "".join(f'<td class="n">{e(v)}</td>' for v in g[1:]) + "</tr>" for g in found["grades"]]
            out.append(table(["Grade", "Samples", "Failed", "Invalid", "Groups of four passed"], rows))
        if found["bars"]:
            out.append(f"<p>Reinforcement: {e(found['bars'])}.</p>")
        out.append("<ul>" + "".join(f"<li>{e(message)}</li>" for message in found["first"]) + "</ul>")
    except (ValueError, KeyError, TypeError, IndexError, OSError):
        return '<p class="warn">The last check cannot be read. Check again.</p>'
    out.append(f'<p><a href="/lab/excel?name={quoted}">Results as Excel</a> · <a href="/lab/report?name={quoted}">Full report</a></p>')
    out.append(f"<p class='note'>Checked against {e(CUBE_SOURCE)}; {e(STEEL_SOURCE)}. A contract can ask for more: the engineer in charge decides.</p>")
    return "".join(out)


def _check(folder: Path, name: str) -> str:
    cubes, steel = run(folder)
    issues = [*(cubes.issues if cubes else []), *(steel.issues if steel else [])]
    out = folder / "out"
    out.mkdir(parents=True, exist_ok=True)
    (out / "lab.html").write_text(labchecks.document(cubes, steel, name).html(), encoding="utf-8")
    grades = [[f"M{g.grade}", g.samples, g.failed, g.invalid, f"{sum(x.passed for x in g.groups)} of {len(g.groups)}"]
              for g in (cubes.grades if cubes else [])]
    bars = ""
    if steel:
        counts = {status: sum(r.status == status for r in steel.results) for status in ("pass", "fail", "incomplete", "check")}
        bars = f"{len(steel.results)} bar(s): " + ", ".join(f"{n} {labchecks.VERDICTS[s].lower()}" for s, n in counts.items() if n)
    order = {"error": 0, "warning": 1}
    first = [f"{i.code} {i.location.split(',')[0]}: {i.message}".strip(": ")
             for i in sorted((i for i in issues if i.severity in order), key=lambda i: order[i.severity])][:12]
    summary = {"errors": sum(i.severity == "error" for i in issues), "warnings": sum(i.severity == "warning" for i in issues),
               "grades": grades, "bars": bars, "first": first}
    (out / "lab.json").write_text(json.dumps(summary), encoding="utf-8")
    return "Checked. The results are under step 4."


def _listing(read: labresults.LabRead) -> str:
    def day(value) -> str:
        return f'<span style="white-space:nowrap">{value:%d %b %y}</span>' if value else ""

    rows = []
    if read.kind == "cubes":
        for s in read.items[:SHOWN]:
            rows.append(f"<tr><td>{e(f'M{s.grade}' if s.grade else '?')}</td><td>{e(s.location[:50])}</td><td>{day(s.cast)}</td>"
                        f"<td class='n'>{e(s.age or '?')}</td><td>{e(', '.join(number(v) for v in s.values))}</td>"
                        f"<td class='n'>{number(s.quantity)}</td><td>{e(s.sheet)} {s.row}</td></tr>")
        out = table(["Grade", "Location", "Cast", "Age", "Cubes (N/mm2)", "Concrete m3", "Row"], rows)
    else:
        for b in read.items[:SHOWN]:
            figures = "".join(f"<td class='n'>{number(v)}</td>" for v in (b.proof, b.tensile, b.elongation, b.mass))
            rows.append(f"<tr><td>{e(b.dia or '?')}</td><td>{e(b.grade or '?')}</td><td>{e(b.heat or b.sample)}</td>{figures}"
                        f"<td>{e(b.sheet)} {b.row}</td></tr>")
        out = table(["Size", "Grade", "Lot", "Yield", "Tensile", "Elongation %", "kg/m", "Row"], rows)
    if len(read.items) > SHOWN:
        out += f"<p class='note'>…and {len(read.items) - SHOWN} more.</p>"
    return out


def _read(folder: Path, kind: str, stored: str, query: dict):
    """(what was read with the person's choices, what was found without them, why nothing was read)."""
    path = billing.kept(folder, stored)
    try:
        auto, why = labresults.read(path, kind), ""
    except InputError as exc:
        auto, why = labresults.LabRead(kind, sheets=labresults.outline(path)), str(exc)
    choose = _choices(query, auto, labresults.ROLES[kind])
    if not choose or (why and all(v is None for v in choose.values())):
        return (None if why else auto), auto, why, {}
    try:
        return labresults.read(path, kind, choose), auto, "", choose
    except InputError as exc:
        return None, auto, str(exc), {}


def preview_page(app, name: str, query: dict) -> str:
    folder, quoted = app.project(name), q(name)
    kind, stored = query.get("kind", ""), query.get("file", "")
    if kind not in labresults.KINDS:
        raise InputError("No such page")
    read, auto, why, _ = _read(folder, kind, stored, query)
    base = (f'<input type="hidden" name="name" value="{e(name)}"><input type="hidden" name="kind" value="{kind}">'
            f'<input type="hidden" name="file" value="{e(stored)}">')
    out = [STYLE, f'<p><a href="/lab?name={quoted}">← Back, without using this</a></p>',
           f"<h1>What was read: {labresults.KINDS[kind]}</h1><p class='note'>{e(stored.partition('-')[2])}</p>"]
    adjust = (f'<form method="get" action="/lab/preview">{base}<input type="hidden" name="custom" value="1">'
              + _sheet_choosers(auto, query, labresults.ROLES[kind], labresults.NAMES) + "<button>Read again with these choices</button></form>")
    if read is None:
        out.append(f'<p class="warn">{e(why)}</p><p>Tick the sheet that holds the table, say which row has the headings and '
                   "which column is which, then read again.</p>" + adjust)
        return "".join(out)
    out.append(f"<p><strong>{len(read.items)} {'sample result(s)' if kind == 'cubes' else 'bar result(s)'}.</strong> "
               "Compare a few with the register before using them.</p>")
    out += [f'<p class="warn">{e(w)}</p>' for w in read.warnings[:8]]
    use = [base, '<input type="hidden" name="custom" value="1">' if query.get("custom") else ""]
    use += [f'<input type="hidden" name="{e(k)}" value="{e(v)}">' for k, v in query.items() if k.startswith(("use_", "head_", "c_"))]
    out.append(app.form("/lab/use", "".join(use) + "<button>Use these results</button>") + _listing(read))
    out.append("<details><summary>Sheets and columns (open if something looks wrong)</summary>" + adjust + "</details>")
    if read.skipped:
        rows = [f"<tr><td>{e(sheet)}</td><td>{row}</td><td>{e(reason)}</td><td>{e(text[:100])}</td></tr>"
                for sheet, row, reason, text in read.skipped[:300]]
        out.append(f"<details><summary>{len(read.skipped)} row(s) left out</summary>" + table(["Sheet", "Row", "Why", "Text"], rows) + "</details>")
    return "".join(out)


def get(app, path: str, query: dict):
    name = query.get("name", "")
    if path == "/lab":
        return lab_page(app, name)
    if path == "/lab/preview":
        return preview_page(app, name, query)
    if path == "/lab/excel":
        folder = app.project(name)
        return labchecks.book(*run(folder)), XLSX, {"Content-Disposition": 'attachment; filename="test-results.xlsx"'}
    if path == "/lab/report":
        report = app.project(name) / "out" / "lab.html"
        if not report.is_file():
            raise InputError("Check the results first")
        return report.read_bytes(), "text/html; charset=utf-8", {}
    return None


def post(app, path: str, fields: dict, files: list) -> tuple[str, str] | None:
    name = fields.get("name", "").strip()
    here = f"/lab?name={q(name)}"
    if path not in ("/lab/upload", "/lab/use", "/lab/settings", "/lab/check"):
        return None
    folder = app.project(name)
    if path == "/lab/upload":
        kind = fields.get("kind", "")
        if kind not in labresults.KINDS or len(files) != 1:
            raise InputError("Choose one file")
        stored = billing.keep(folder, kind, *files[0])
        return f"/lab/preview?name={q(name)}&kind={kind}&file={q(stored)}", ""
    if path == "/lab/use":
        kind = fields.get("kind", "")
        if kind not in labresults.KINDS:
            raise InputError("Unknown action")
        read, _, why, choose = _read(folder, kind, fields.get("file", ""), fields)
        if read is None:
            raise InputError(why or "Nothing was read")
        found = settings(folder)
        found[kind] = {"file": fields.get("file", ""), "choose": choose}
        _save(folder, found)
        return here, f"{labresults.KINDS[kind]} loaded: {len(read.items)} result(s)."
    if path == "/lab/settings":
        sd = fields.get("sd", "").strip()
        deviations(sd)
        found = settings(folder)
        found["sd"] = sd
        _save(folder, found)
        return here, "Saved."
    return here, _check(folder, name)


def fallback(path: str, fields: dict) -> str:
    if path == "/lab/use" and fields.get("kind") in labresults.KINDS:
        return f"/lab/preview?name={q(fields.get('name', ''))}&kind={fields['kind']}&file={q(fields.get('file', ''))}"
    return f"/lab?name={q(fields.get('name', ''))}"
