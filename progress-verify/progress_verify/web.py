"""The screen in the browser. It listens on this computer only.

No sign-in: anyone using this computer can use it. Every change needs the token
printed into the page, and requests that name another host are refused, so a
website open in the same browser cannot drive it."""

from __future__ import annotations

import csv
import html
import io
import json
import os
import re
import secrets
import shutil
import threading
import time
import urllib.parse
import webbrowser
import zipfile
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .document import page
from .loaders import InputError, to_date
from .runner import run_checks

DEMO = Path(__file__).resolve().parent.parent / "samples" / "demo_project"
MAX_REQUEST = 300 * 1024 * 1024
MAX_UNZIPPED = 600 * 1024 * 1024
DATA_TYPES = (".xlsx", ".csv", ".json", ".xls")
PHOTO_TYPES = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".pdf")
DOWNLOADS = ("report.html", "report.md", "certificate.csv", "procurement.html", "procurement.md", "payables.csv")
RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(10)), *(f"LPT{i}" for i in range(10))}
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


def valid_title(name: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _-]{0,59}", name)) and name == name.strip() and name.upper() not in RESERVED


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


class Cameras:
    """The saved cameras and the threads watching them."""

    def __init__(self, data: Path):
        self.folder = data / "cameras"
        self.folder.mkdir(parents=True, exist_ok=True)
        self.file = data / "cameras.json"
        self.running: dict[str, tuple[threading.Thread, threading.Event]] = {}
        self.errors: dict[str, str] = {}
        self.lock = threading.Lock()

    def saved(self) -> dict[str, dict]:
        try:
            return json.loads(self.file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def save(self, name: str, settings: dict) -> None:
        from .watch import Settings, Watcher

        if not valid_title(name):
            raise InputError("A camera name may use letters, digits, spaces, - and _")
        if not settings.get("source"):
            raise InputError("Give the camera's address, a video file or a folder")
        try:
            settings["movement"] = float(settings.get("movement") or 1.0)
            Watcher(Settings(name=name, **settings), self.folder / name)  # checks hours, days and zones
        except ValueError as exc:
            raise InputError(str(exc)) from exc
        with self.lock:
            cameras = self.saved()
            cameras[name] = settings
            self.file.write_text(json.dumps(cameras, indent=1), encoding="utf-8")

    def delete(self, name: str) -> None:
        self.stop(name)
        with self.lock:
            cameras = self.saved()
            cameras.pop(name, None)
            self.file.write_text(json.dumps(cameras, indent=1), encoding="utf-8")

    def is_running(self, name: str) -> bool:
        return name in self.running and self.running[name][0].is_alive()

    def start(self, name: str) -> None:
        from .watch import Settings, run

        settings = self.saved().get(name)
        if settings is None or self.is_running(name):
            return
        stop = threading.Event()
        self.errors.pop(name, None)

        def work():
            try:
                run(Settings(name=name, **settings), self.folder / name, stop)
            except Exception as exc:  # shown on the camera page
                self.errors[name] = str(exc)

        thread = threading.Thread(target=work, daemon=True)
        self.running[name] = (thread, stop)
        thread.start()

    def stop(self, name: str) -> None:
        if name in self.running:
            thread, stop = self.running.pop(name)
            stop.set()
            thread.join(timeout=15)


def _rows(path: Path, last: int) -> list[list[str]]:
    try:
        with path.open(newline="", encoding="utf-8") as handle:
            return list(csv.reader(handle))[1:][-last:][::-1]
    except OSError:
        return []


class App:
    def __init__(self, data: str | Path):
        self.data = Path(data).expanduser().resolve()
        self.projects = self.data / "projects"
        self.projects.mkdir(parents=True, exist_ok=True)
        self.cameras = Cameras(self.data)
        self.token = secrets.token_urlsafe(32)

    def project(self, name: str) -> Path:
        if not valid_title(name) or not (self.projects / name).is_dir():
            raise InputError("No such project")
        return self.projects / name

    def camera(self, name: str) -> dict:
        settings = self.cameras.saved().get(name)
        if settings is None:
            raise InputError("No such camera")
        return settings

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
            "<h1>Site checks</h1><p class='note'>Progress, bills, quality, procurement and camera watch. Runs on this computer only.</p>"
            "<h2>Projects</h2>" + (f"<ul>{items}</ul>" if items else "<p>None yet.</p>")
            + self.form("/project/new", '<input name="name" placeholder="Project name" required maxlength="60"> <button>New project</button>')
            + demo
            + '<p><a href="/template">Download the blank workbook</a>: fill in the sheets you need and upload it to a project.</p>'
            "<h2>Camera watch</h2><p><a href='/cameras'>Cameras and alerts</a></p>"
            "<p class='note'>Theft detection is not part of this program.</p>"
        )

    def project_page(self, name: str) -> str:
        folder, quoted = self.project(name), urllib.parse.quote(name)
        hidden = f'<input type="hidden" name="name" value="{e(name)}">'
        out = [f"<p><a href='/'>All projects</a></p><h1>{e(name)}</h1>"]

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

    def cameras_page(self) -> str:
        rows = "".join(
            f'<li><a href="/camera?name={urllib.parse.quote(n)}">{e(n)}</a>: '
            f"{'watching' if self.cameras.is_running(n) else 'stopped'}</li>"
            for n in sorted(self.cameras.saved())
        )
        return (
            "<p><a href='/'>Home</a></p><h1>Camera watch</h1>"
            "<p class='note'>Raises an alert when a camera stops, freezes, goes dark, blurs or is moved, and when something "
            "moves outside working hours. It cannot tell what moved. It is not theft detection.</p>"
            + (f"<ul>{rows}</ul>" if rows else "<p>No camera saved.</p>")
            + "<h2>Add or change a camera</h2>"
            + self.form(
                "/camera/save",
                '<label>Name</label><input name="name" required maxlength="60"><br>'
                '<label>Address, video file or folder</label><input name="source" required size="40" placeholder="rtsp://user:password@192.168.1.20/stream"><br>'
                '<label>Working hours</label><input name="hours" value="08:00-18:00"><br>'
                '<label>Working days</label><input name="days" value="mon-sat"><br>'
                '<label>Movement needed (% of picture)</label><input name="movement" value="1.0" size="5"><br>'
                '<label>Send alerts to (optional)</label><input name="notify" size="40" placeholder="https://ntfy.sh/a-long-secret-topic"><br>'
                "<div class='note'>Only the alert's text is sent there, never a picture. Addresses with passwords are kept in a plain file on this computer.</div>"
                "<button>Save</button>",
            )
        )

    def camera_page(self, name: str) -> str:
        settings, quoted = self.camera(name), urllib.parse.quote(name)
        hidden = f'<input type="hidden" name="name" value="{e(name)}">'
        folder = self.cameras.folder / name
        running = self.cameras.is_running(name)
        out = ["<p><a href='/cameras'>All cameras</a></p>", f"<h1>{e(name)}</h1>"]
        source = re.sub(r"(//[^/@:]+:)[^/@]*@", r"\1***@", settings["source"])
        out.append(f"<p>{e(source)}<br>Working {e(settings.get('hours'))}, {e(settings.get('days'))}.</p>")
        if error := self.cameras.errors.get(name):
            out.append(f"<p class='msg'>Stopped: {e(error)}</p>")
        out.append(f"<p>{'Watching' if running else 'Not watching'}. "
                   + self.form("/camera/stop" if running else "/camera/start", hidden + f"<button>{'Stop' if running else 'Start'}</button>", inline=True)
                   + " " + self.form("/camera/delete", hidden + "<button>Delete camera</button>", inline=True) + "</p>")
        latest = folder / "latest.jpg"
        if latest.exists():
            seen = datetime.fromtimestamp(latest.stat().st_mtime)
            out.append(f"<p class='note'>Last picture saved {seen:%d %b %H:%M:%S}</p>"
                       f'<img class="view" alt="latest picture" src="/picture?camera={quoted}&amp;file=latest.jpg">')
        alerts = _rows(folder / "alerts.csv", 50)
        out.append("<h2>Alerts</h2>")
        if alerts:
            body = "".join(
                f"<tr><td>{e(r[0])}</td><td>{e(r[3])}</td><td>"
                + (f'<a href="/picture?camera={quoted}&amp;file={urllib.parse.quote(r[4])}">picture</a>' if r[4] else "")
                + "</td></tr>" for r in alerts if len(r) == 5
            )
            out.append(f'<div class="scroll"><table><tr><th>Time</th><th>Alert</th><th></th></tr>{body}</table></div>')
        else:
            out.append("<p>None.</p>")
        activity = _rows(folder / "activity.csv", 48)
        if activity:
            body = "".join(f'<tr><td>{e(r[0])}</td><td class="n">{e(r[2])}</td><td class="n">{e(r[3])}</td></tr>' for r in activity if len(r) == 4)
            out.append("<h2>Movement by hour</h2><div class='scroll'><table><tr><th>Hour</th><th class='n'>Minutes watched</th>"
                       f"<th class='n'>Minutes with movement</th></tr>{body}</table></div>")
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
                said.append(f"Bill check: certifiable {run.bill.project.contract.currency} {run.bill.certified_gross:,.2f}, "
                            f"net {run.bill.net:,.2f}.")
            elif run.bill:
                said.append(f"Progress: {run.bill.progress_pct:.1f}% of BOQ value verified (no contractor's bill given).")
            if run.purchases:
                said.append(f"Procurement: payable {run.purchases.data.contract.currency} {run.purchases.payable:,.2f}, "
                            f"held {run.purchases.held:,.2f}.")
            return here, " ".join(said)
        if path.startswith("/camera/"):
            there = f"/camera?name={urllib.parse.quote(name)}"
            if path == "/camera/save":
                self.cameras.stop(name)
                self.cameras.save(name, {k: fields.get(k, "").strip() for k in ("source", "hours", "days", "movement", "notify")})
                return there, "Saved. Press Start to watch."
            self.camera(name)
            if path == "/camera/start":
                self.cameras.start(name)
                time.sleep(1)  # long enough to report a wrong address
                return there, ""
            if path == "/camera/stop":
                self.cameras.stop(name)
                return there, ""
            if path == "/camera/delete":
                self.cameras.delete(name)
                return "/cameras", f"Camera '{name}' removed. Its alerts and pictures were kept."
        raise InputError("Unknown action")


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
                             "default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; form-action 'self'; "
                             "frame-ancestors 'none'; base-uri 'none'")
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def show(self, body: str, message: str = "", status: int = 200, refresh: bool = False):
            note = f"<p class='msg'>{e(message)}</p>" if message else ""
            extra = '<meta http-equiv="refresh" content="20">' if refresh else ""
            self.reply(status, page("Site checks", FORM_STYLE + extra + note + body).encode())

        def do_GET(self):
            if self.headers.get("Host") not in hosts:
                return self.reply(403, b"Forbidden", "text/plain")
            url = urllib.parse.urlsplit(self.path)
            query = dict(urllib.parse.parse_qsl(url.query))
            try:
                if url.path == "/":
                    return self.show(app.home(), query.get("msg", ""))
                if url.path == "/project":
                    return self.show(app.project_page(query.get("name", "")), query.get("msg", ""))
                if url.path == "/cameras":
                    return self.show(app.cameras_page(), query.get("msg", ""))
                if url.path == "/camera":
                    name = query.get("name", "")
                    return self.show(app.camera_page(name), query.get("msg", ""), refresh=app.cameras.is_running(name))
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
                if url.path == "/picture":
                    app.camera(query.get("camera", ""))
                    folder, file = app.cameras.folder / query["camera"], query.get("file", "")
                    path = folder / file if file == "latest.jpg" else folder / "pictures" / safe_name(file)
                    if not path.is_file():
                        raise InputError("No such picture")
                    return self.reply(200, path.read_bytes(), "image/jpeg")
            except InputError as exc:
                return self.show("<p><a href='/'>Home</a></p>", str(exc), 404)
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
            try:
                target, message = app.act(path, fields, files)
            except InputError as exc:
                back = {"/camera/save": "/cameras", "/project/new": "/"}.get(path)
                name = urllib.parse.quote(fields.get("name", ""))
                target = back or (f"/camera?name={name}" if path.startswith("/camera") else f"/project?name={name}")
                message = str(exc)
            except PermissionError as exc:
                target = f"/project?name={urllib.parse.quote(fields.get('name', ''))}"
                message = f"{Path(exc.filename or 'A file').name} could not be written or read. If it is open in Excel, close it and try again."
            except Exception as exc:  # show it rather than drop the connection
                target, message = "/", f"That did not work: {type(exc).__name__}: {exc}"
            if message:
                target += ("&" if "?" in target else "?") + urllib.parse.urlencode({"msg": message[:1500]})
            self.reply(303, b"", extra={"Location": target})

    return Handler


class LocalServer(ThreadingHTTPServer):
    # On Windows "reuse" would let a second copy take a port that is already in use.
    allow_reuse_address = os.name != "nt"


def server(data: str | Path, port: int) -> tuple[ThreadingHTTPServer, App]:
    app = App(data)
    httpd = LocalServer(("127.0.0.1", port), BaseHTTPRequestHandler)
    httpd.RequestHandlerClass = handler(app, httpd.server_address[1])
    return httpd, app


def serve(data: str | Path, port: int = 8765, open_browser: bool = True) -> int:
    try:
        httpd, app = server(data, port)
    except OSError as exc:
        print(f"Could not start on port {port} ({exc}). Is it already running? Try --port {port + 1}.")
        return 2
    address = f"http://127.0.0.1:{httpd.server_address[1]}/"
    print(f"Site checks is running at {address}\nProjects are kept in {app.data}\nClose this window or press Ctrl+C to stop.")
    if open_browser:
        webbrowser.open(address)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        for name in list(app.cameras.running):
            app.cameras.stop(name)
        httpd.server_close()
    return 0
