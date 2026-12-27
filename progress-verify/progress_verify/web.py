"""The screen in the browser. It listens on this computer only.

No sign-in: anyone using this computer can use it. Every change needs the token
printed into the page, and requests that name another host are refused, so a
website open in the same browser cannot drive it."""

from __future__ import annotations

import html
import io
import os
import re
import secrets
import shutil
import urllib.parse
import urllib.request
import webbrowser
import zipfile
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import __version__, billscreen, buyscreen, contractscreen, labscreen, product
from .cameras import screen
from .cameras.engine import Monitor
from .document import page
from .loaders import InputError, to_date
from .names import RESERVED, valid_title
from .runner import run_checks

DEMO = Path(__file__).resolve().parent.parent / "samples" / "demo_project"
MAX_REQUEST = 300 * 1024 * 1024
MAX_UNZIPPED = 600 * 1024 * 1024
DATA_TYPES = (".xlsx", ".csv", ".json", ".xls")
PHOTO_TYPES = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".pdf")
DOWNLOADS = ("report.html", "report.md", "certificate.csv", "procurement.html", "procurement.md", "payables.csv")
CAMERA_PATHS = ("/camera/", "/rule/", "/teach/", "/alert/", "/settings/")
FORM_STYLE = """<style>
form { margin: .4rem 0; } input, select, button { font: inherit; padding: .3rem .5rem; }
button { cursor: pointer; } li { margin: .3rem 0; } form.inline { display: inline; } .msg { border: 1px solid #c90; padding: .5rem .8rem; }
.note { opacity: .75; } img.view { max-width: 100%; height: auto; border: 1px solid #8884; }
label { display: inline-block; min-width: 13rem; }
</style>"""


def e(value) -> str:
    return html.escape(str(value), quote=True)


def safe_name(name: str) -> str:
    """A file name without any path, safe on Windows too; '' if nothing usable is left."""
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r'[<>:"|?*\x00-\x1f]', "_", name).strip().strip(". ")
    if not name or name.split(".")[0].upper() in RESERVED:
        return ""
    return name[-150:]


def parse_multipart(body: bytes, content_type: str) -> tuple[dict[str, str], list[tuple[str, bytes]]]:
    """(fields, [(file name, content)])."""
    match = re.search(r'boundary="?([^";]+)', content_type)
    if not match:
        raise ValueError("bad upload")
    fields: dict[str, str] = {}
    files: list[tuple[str, bytes]] = []
    for part in body.split(b"--" + match.group(1).encode())[1:]:
        if part.startswith(b"--"):
            break
        head, _, data = part.removeprefix(b"\r\n").removesuffix(b"\r\n").partition(b"\r\n\r\n")
        headers = head.decode("utf-8", "replace")
        name = re.search(r'[;\s]name="([^"]*)"', headers)
        filename = re.search(r'[;\s]filename="([^"]*)"', headers)
        if filename and filename.group(1):
            files.append((filename.group(1), data))
        elif name and not filename:
            fields[name.group(1)] = data.decode("utf-8", "replace")
    return fields, files


def store(project: Path, name: str, data: bytes) -> list[str]:
    """Put one uploaded file in the project; returns what was skipped."""
    clean = safe_name(name)
    kind = Path(clean).suffix.casefold()
    if kind == ".zip":
        return _unzip(project, data)
    if kind in DATA_TYPES:
        (project / clean).write_bytes(data)
    elif kind in PHOTO_TYPES:
        (project / "photos").mkdir(exist_ok=True)
        (project / "photos" / clean).write_bytes(data)
    else:
        return [name]
    return []


def _unzip(project: Path, data: bytes) -> list[str]:
    skipped: list[str] = []
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        members = [m for m in archive.infolist() if not m.is_dir()]
        if len(members) > 5000 or sum(m.file_size for m in members) > MAX_UNZIPPED:
            raise InputError("The zip file is too large")
        for member in members:
            parts = [p for p in member.filename.replace("\\", "/").split("/") if p]
            kind = Path(parts[-1]).suffix.casefold()
            lower = [p.casefold() for p in parts]
            if "out" in lower[:-1] or parts[-1].startswith(("~$", ".")):
                continue
            if kind in DATA_TYPES:
                target = project / safe_name(parts[-1])
            elif kind in PHOTO_TYPES:
                # Keep folders below "photos", as the tables may name them.
                below = parts[len(lower) - 1 - lower[::-1].index("photos") + 1 :] if "photos" in lower[:-1] else parts[-1:]
                names = [safe_name(p) for p in below]
                if not all(names):
                    skipped.append(member.filename)
                    continue
                target = project.joinpath("photos", *names)
            else:
                skipped.append(member.filename)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read(member))
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError) as exc:
        raise InputError(f"The zip file could not be read ({exc})") from exc
    return skipped


class App:
    def __init__(self, data: str | Path):
        self.data = Path(data).expanduser().resolve()
        self.projects = self.data / "projects"
        self.projects.mkdir(parents=True, exist_ok=True)
        self.monitor = Monitor(self.data)
        self.gate = product.Gate(self.data)
        self.token = secrets.token_urlsafe(32)

    def project(self, name: str) -> Path:
        if not valid_title(name) or not (self.projects / name).is_dir():
            raise InputError("No such project")
        return self.projects / name

    # Pages ----------------------------------------------------------------

    def form(self, action: str, inner: str, upload: bool = False, inline: bool = False) -> str:
        kind = ' enctype="multipart/form-data"' if upload else ""
        css = ' class="inline"' if inline else ""
        return f'<form method="post" action="{action}"{kind}{css}><input type="hidden" name="token" value="{self.token}">{inner}</form>'

    def home(self) -> str:
        projects = sorted(p.name for p in self.projects.iterdir() if p.is_dir())
        items = "".join(f'<li><a href="/project?name={urllib.parse.quote(p)}">{e(p)}</a></li>' for p in projects)
        demo = self.form("/demo", "<button>Load the made-up demo project</button>") if DEMO.is_dir() else ""
        return (
            "<h1>Site checks</h1><p class='note'>Camera rules and alerts, and checks of progress, bills, quality and procurement. "
            "Runs on this computer only.</p>"
            "<h2>Cameras</h2><p><a href='/cameras'>Cameras and rules</a> · <a href='/report'>Daily report</a> · "
            "<a href='/settings'>Phone alerts</a></p>"
            "<p class='note'>Alerts when a rule you set is broken: someone where or when nobody should be, a round not done, "
            "too many people, birds piling up, feed running out. It does not recognise shoplifting, find dead or sick birds, "
            "or know who a person is.</p>"
            "<h2>Paperwork projects</h2>" + (f"<ul>{items}</ul>" if items else "<p>None yet.</p>")
            + self.form("/project/new", '<input name="name" placeholder="Project name" required maxlength="60"> <button>New project</button>')
            + demo
            + '<p><a href="/template">Download the blank workbook</a>: fill in the sheets you need and upload it to a project.</p>'
            + f"<hr><p><a href='/about'>Password, backup and privacy</a> <span class='note'>Version {__version__}</span></p>"
        )

    def project_page(self, name: str) -> str:
        folder, quoted = self.project(name), urllib.parse.quote(name)
        hidden = f'<input type="hidden" name="name" value="{e(name)}">'
        out = [f"<p><a href='/'>All projects</a></p><h1>{e(name)}</h1>",
               f"<p><a href='/bill?name={quoted}'><strong>Check a contractor's bill</strong></a>, step by step, "
               "from your own BOQ and bill spreadsheets.</p>",
               f"<p><a href='/buy?name={quoted}'><strong>Check purchases and invoices</strong></a> from your purchase "
               "orders, delivery notes and purchase register.</p>",
               f"<p><a href='/lab?name={quoted}'><strong>Check cube and steel test results</strong></a> against IS 456 "
               "and IS 1786.</p>",
               f"<p><a href='/contract?name={quoted}'><strong>Find the key terms in a contract</strong></a> (PDF or Word), "
               "each with the page and words it came from.</p>"]

        results = []
        for label, stem, table in (("Bill, progress and quality check", "report", "certificate.csv"),
                                   ("Procurement check", "procurement", "payables.csv")):
            if (folder / "out" / f"{stem}.html").exists():
                when = datetime.fromtimestamp((folder / "out" / f"{stem}.html").stat().st_mtime)
                link = lambda file, text: f'<a href="/download?name={quoted}&amp;file={file}">{text}</a>'
                results.append(f"<li>{link(stem + '.html', label)} ({when:%d %b %H:%M}), "
                               f"{link(table, table)}, {link(stem + '.md', stem + '.md')}</li>")
        if results:
            out.append(f"<h2>Results</h2><ul>{''.join(results)}</ul>")

        files = sorted(p for p in folder.iterdir() if p.is_file())
        size = lambda p: f"{max(1, round(p.stat().st_size / 1024)):,} KB"
        photos = sum(1 for p in (folder / "photos").rglob("*") if p.is_file()) if (folder / "photos").is_dir() else 0
        rows = "".join(
            f"<li>{e(p.name)} <span class='note'>{size(p)}</span> "
            + self.form("/project/delete-file", hidden + f'<input type="hidden" name="file" value="{e(p.name)}"><button>Remove</button>', inline=True)
            + "</li>" for p in files
        )
        out.append("<h2>Files</h2>" + (f"<ul>{rows}</ul>" if rows else "<p>None yet.</p>") + f"<p>{photos} photo file(s).</p>")
        out.append(self.form("/project/upload", hidden + '<input type="file" name="files" multiple required> <button>Upload</button>'
                             "<div class='note'>Excel, CSV or JSON files, photos, or a zip of a whole project folder. A file with the same name is replaced.</div>", upload=True))
        out.append("<h2>Check</h2>" + self.form("/project/run", hidden + '<label>Invoices payable as of</label><input type="date" name="as_of"> '
                                                  "<span class='note'>(empty means today)</span><br><button>Run the checks</button>"))
        return "".join(out)

    # Actions: each returns the page to go to next -----------------------------

    def act(self, path: str, fields: dict[str, str], files: list) -> tuple[str, str]:
        name = fields.get("name", "").strip()
        here = f"/project?name={urllib.parse.quote(name)}"
        if path == "/demo":
            shutil.copytree(DEMO, self.projects / "demo", dirs_exist_ok=True, ignore=shutil.ignore_patterns("out"))
            return "/project?name=demo", "The demo is loaded. Its data is made up. Press Run the checks."
        if path == "/project/new":
            if not valid_title(name):
                raise InputError("A project name may use letters, digits, spaces, - and _")
            (self.projects / name).mkdir(exist_ok=True)
            return here, ""
        if path == "/project/upload":
            folder = self.project(name)
            skipped = [s for filename, data in files for s in store(folder, filename, data)]
            return here, f"Not used (unknown file type): {', '.join(skipped[:10])}" if skipped else f"{len(files)} file(s) uploaded."
        if path == "/project/delete-file":
            target = self.project(name) / safe_name(fields.get("file", ""))
            if target.is_file():
                target.unlink()
            return here, ""
        if path == "/project/run":
            folder = self.project(name)
            as_of = to_date(fields["as_of"], "Invoices payable as of") if fields.get("as_of") else date.today()
            run = run_checks(folder, folder / "out", as_of=as_of)
            said = []
            if run.bill and run.bill.project.claim:
                said.append(f"Bill check: certifiable {run.bill.project.contract.currency} {run.bill.certified_gross + run.bill.tender:,.2f}, "
                            f"net {run.bill.net:,.2f}.")
            elif run.bill:
                said.append(f"Progress: {run.bill.progress_pct:.1f}% of BOQ value verified (no contractor's bill given).")
            if run.purchases:
                said.append(f"Procurement: payable {run.purchases.data.contract.currency} {run.purchases.payable:,.2f}, "
                            f"held {run.purchases.held:,.2f}.")
            return here, " ".join(said)
        if path.startswith("/bill/"):
            if result := billscreen.post(self, path, fields, files):
                return result
        if path.startswith("/buy/"):
            if result := buyscreen.post(self, path, fields, files):
                return result
        if path.startswith("/lab/"):
            if result := labscreen.post(self, path, fields, files):
                return result
        if path.startswith("/contract/"):
            if result := contractscreen.post(self, path, fields, files):
                return result
        if path.startswith(CAMERA_PATHS):
            if result := screen.post(self, path, fields):
                return result
        raise InputError("Unknown action")


def back(path: str, fields: dict) -> str:
    """Where to go after a refused change."""
    if path.startswith(CAMERA_PATHS):
        return screen.fallback(path, fields)
    if path.startswith("/bill/"):
        return billscreen.fallback(path, fields)
    if path.startswith("/buy/"):
        return buyscreen.fallback(path, fields)
    if path.startswith("/contract/"):
        return contractscreen.fallback(path, fields)
    if path.startswith("/about/"):
        return "/about"
    if path.startswith("/lab/"):
        return labscreen.fallback(path, fields)
    return "/" if path == "/project/new" else f"/project?name={urllib.parse.quote(fields.get('name', ''))}"


def handler(app: App, port: int):
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        server_version = "SiteChecks"
        sys_version = ""

        def log_message(self, format, *args):  # keep the window quiet
            pass

        def reply(self, status: int, body: bytes, kind: str = "text/html; charset=utf-8", extra: dict | None = None):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            # not "no-referrer": browsers then send "Origin: null" with the forms
            self.send_header("Referrer-Policy", "same-origin")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; img-src 'self'; form-action 'self'; "
                             "frame-ancestors 'none'; base-uri 'none'")
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def move(self, location: str, message: str = "", session: str | None = None):
            if message:
                location += ("&" if "?" in location else "?") + urllib.parse.urlencode({"msg": message[:1500]})
            extra = {"Location": location}
            if session is not None:
                extra["Set-Cookie"] = f"{product.COOKIE}={session}; Path=/; HttpOnly; SameSite=Strict"
            self.reply(303, b"", extra=extra)

        def show(self, body: str, message: str = "", status: int = 200, script: bool = False):
            note = f"<p class='msg'>{e(message)}</p>" if message else ""
            extra = '<script src="/static/draw.js"></script>' if script else ""
            self.reply(status, page("Site checks", FORM_STYLE + note + body + extra).encode())

        def do_GET(self):
            if self.headers.get("Host") not in hosts:
                return self.reply(403, b"Forbidden", "text/plain")
            url = urllib.parse.urlsplit(self.path)
            query = dict(urllib.parse.parse_qsl(url.query))
            try:
                if url.path == "/login":
                    if app.gate.open_to(self.headers.get("Cookie")):
                        return self.move("/")
                    return self.show(product.login_page(app), query.get("msg", ""))
                if not app.gate.open_to(self.headers.get("Cookie")) and not url.path.startswith("/static/"):
                    return self.move("/login")
                if url.path == "/about":
                    return self.show(product.about_page(app), query.get("msg", ""))
                if url.path == "/":
                    return self.show(app.home(), query.get("msg", ""))
                if url.path == "/project":
                    return self.show(app.project_page(query.get("name", "")), query.get("msg", ""))
                if url.path == "/template":
                    from .templates import workbook_bytes

                    return self.reply(200, workbook_bytes(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                      {"Content-Disposition": 'attachment; filename="project.xlsx"'})
                if url.path == "/download":
                    file = query.get("file", "")
                    path = app.project(query.get("name", "")) / "out" / file
                    if file not in DOWNLOADS or not path.is_file():
                        raise InputError("No such file")
                    if file.endswith(".html"):
                        return self.reply(200, path.read_bytes())
                    return self.reply(200, path.read_bytes(), "text/plain; charset=utf-8" if file.endswith(".md") else "text/csv; charset=utf-8",
                                      {"Content-Disposition": f'attachment; filename="{file}"'})
                pages = (billscreen if url.path.startswith("/bill") else buyscreen if url.path.startswith("/buy")
                         else labscreen if url.path == "/lab" or url.path.startswith("/lab/")
                         else contractscreen if url.path.startswith("/contract") else screen)
                found = pages.get(app, url.path, query)
                if isinstance(found, str):
                    script = url.path in ("/camera", "/area", "/teach")
                    return self.show(found, query.get("msg", ""), script=script)
                if found is not None:
                    body, kind, extra = found
                    return self.reply(200, body, kind, extra)
            except InputError as exc:
                return self.show("<p><a href='/'>Home</a></p>", str(exc), 404)
            except Exception as exc:  # show it rather than drop the connection
                return self.show("<p><a href='/'>Home</a></p>", f"That did not work: {type(exc).__name__}: {exc}", 500)
            self.show("<p><a href='/'>Home</a></p>", "No such page", 404)

        def do_POST(self):
            origin = self.headers.get("Origin")
            if self.headers.get("Host") not in hosts or (origin and origin.removeprefix("http://") not in hosts):
                return self.reply(403, b"Forbidden", "text/plain")
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                return self.reply(411, b"Length required", "text/plain")
            if not 0 <= length <= MAX_REQUEST:
                self.close_connection = True
                return self.reply(413, b"Too large: upload in smaller batches", "text/plain")
            body = self.rfile.read(length)
            kind = self.headers.get("Content-Type", "")
            try:
                if kind.startswith("multipart/form-data"):
                    fields, files = parse_multipart(body, kind)
                else:
                    fields, files = dict(urllib.parse.parse_qsl(body.decode("utf-8", "replace"))), []
            except ValueError:
                return self.reply(400, b"Bad request", "text/plain")
            if not secrets.compare_digest(fields.get("token", "").encode(), app.token.encode()):
                return self.show("<p><a href='/'>Home</a></p>", "This page is out of date (the program was restarted). Go back to Home and try again.", 403)
            path = urllib.parse.urlsplit(self.path).path
            cookies = self.headers.get("Cookie")
            try:
                if path == "/login":
                    return self.move("/", session=app.gate.enter(fields.get("password", "")))
                if not app.gate.open_to(cookies):
                    return self.move("/login", "Give the password first. Nothing was changed.")
                if path == "/logout":
                    app.gate.leave(cookies)
                    return self.move("/login", session="")
                if path == "/about/password":
                    said = app.gate.change(fields.get("old", ""), fields.get("new", ""), fields.get("again", ""))
                    session = app.gate.enter(fields.get("new", "")) if app.gate.locked() else ""
                    return self.move("/about", said, session)
                if path == "/about/backup":
                    made = product.backup(app.data)
                    try:
                        return self.reply(200, made.read_bytes(), "application/zip",
                                          {"Content-Disposition": f'attachment; filename="{product.backup_name()}"'})
                    finally:
                        made.unlink(missing_ok=True)
                target, message = app.act(path, fields, files)
            except InputError as exc:
                target, message = "/login" if path == "/login" else back(path, fields), str(exc)
            except PermissionError as exc:
                target = back(path, fields)
                message = f"{Path(exc.filename or 'A file').name} could not be written or read. If it is open in Excel, close it and try again."
            except Exception as exc:  # show it rather than drop the connection
                target, message = "/", f"That did not work: {type(exc).__name__}: {exc}"
            self.move(target, message)

    return Handler


class LocalServer(ThreadingHTTPServer):
    # On Windows "reuse" would let a second copy take a port that is already in use.
    allow_reuse_address = os.name != "nt"


def server(data: str | Path, port: int) -> tuple[ThreadingHTTPServer, App]:
    app = App(data)
    httpd = LocalServer(("127.0.0.1", port), BaseHTTPRequestHandler)
    httpd.RequestHandlerClass = handler(app, httpd.server_address[1])
    return httpd, app


def running_at(address: str) -> bool:
    """Is this program already answering there? Then a second start only has to open the screen."""
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(address, timeout=3) as response:
            return response.headers.get("Server", "").startswith("SiteChecks")
    except (OSError, ValueError):
        return False


def serve(data: str | Path, port: int = 8765, open_browser: bool = True) -> int:
    try:
        httpd, app = server(data, port)
    except OSError as exc:
        address = f"http://127.0.0.1:{port}/"
        if running_at(address):
            print(f"Site checks is already running at {address}")
            if open_browser:
                webbrowser.open(address)
            return 0
        print(f"Could not start on port {port} ({exc}). Try --port {port + 1}.")
        return 2
    address = f"http://127.0.0.1:{httpd.server_address[1]}/"
    print(f"Site checks is running at {address}\nProjects are kept in {app.data}\nClose this window or press Ctrl+C to stop.")
    if open_browser:
        webbrowser.open(address)
    try:
        app.monitor.start_saved()  # cameras that were being watched before
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        app.monitor.close()
        httpd.server_close()
    return 0
