"""The program around the checks: an optional password for the screen, a backup of everything
it keeps, and a page saying what is kept and what leaves the computer."""

from __future__ import annotations

import hashlib
import hmac
import html
import json
import secrets
import sqlite3
import tempfile
import threading
import time
import zipfile
from datetime import date
from pathlib import Path

from . import __version__
from .loaders import InputError

COOKIE = "sitechecks"
ROUNDS = 300_000  # of password hashing
SHORTEST = 8
TRIES, PAUSE = 5, 30.0  # wrong passwords in a row, and the wait they earn
NOTICE = Path(__file__).resolve().parent.parent / "NOTICE.md"
# Under a camera's folder: pictures that are deleted after some days anyway.
LEFT_OUT = ("pictures", "latest.jpg", "teach-shot.jpg", "teach-preview.jpg")


class Gate:
    """An optional password for the screen. It keeps people at the keyboard out; it does not lock the files."""

    def __init__(self, data: Path):
        self.file = data / "password.json"
        self.sessions: set[str] = set()  # forgotten when the program stops
        self.wrong, self.held_until = 0, 0.0
        self.lock = threading.Lock()

    def locked(self) -> bool:
        return self.file.exists()

    @staticmethod
    def session(cookies: str | None) -> str:
        for part in (cookies or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == COOKIE:
                return value
        return ""

    def open_to(self, cookies: str | None) -> bool:
        return not self.locked() or self.session(cookies) in self.sessions

    def _check(self, password: str) -> None:
        with self.lock:  # one guess at a time
            if time.monotonic() < self.held_until:
                raise InputError(f"Too many wrong passwords. Wait {PAUSE:.0f} seconds and try again")
            try:
                kept = json.loads(self.file.read_text(encoding="utf-8"))
                digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(kept["salt"]), int(kept["rounds"]))
                right = hmac.compare_digest(digest.hex(), kept["hash"])
            except (OSError, ValueError, KeyError, TypeError):
                raise InputError(f"The password file is damaged. Close the program and delete {self.file}") from None
            if not right:
                self.wrong += 1
                if self.wrong >= TRIES:
                    self.wrong, self.held_until = 0, time.monotonic() + PAUSE
                raise InputError("Wrong password")
            self.wrong = 0

    def enter(self, password: str) -> str:
        """A new session for who knows the password."""
        if self.locked():
            self._check(password)
        session = secrets.token_urlsafe(32)
        self.sessions.add(session)
        return session

    def leave(self, cookies: str | None) -> None:
        self.sessions.discard(self.session(cookies))

    def change(self, old: str, new: str, again: str) -> str:
        if self.locked():
            self._check(old)
            if not new and not again:
                self.file.unlink(missing_ok=True)
                self.sessions.clear()
                return "The password was removed."
        if new != again:
            raise InputError("The two new passwords are not the same")
        if len(new) < SHORTEST:
            raise InputError(f"Use at least {SHORTEST} characters")
        salt = secrets.token_bytes(16)
        kept = {"salt": salt.hex(), "rounds": ROUNDS, "hash": hashlib.pbkdf2_hmac("sha256", new.encode(), salt, ROUNDS).hex()}
        self.file.write_text(json.dumps(kept), encoding="utf-8")
        self.sessions.clear()  # every other browser has to give the new one
        return "The password is set."


def backup(data: Path) -> Path:
    """Everything needed to set the program up again, as a zip in a temporary file the caller removes.

    Left out: the downloaded checkers, and the alert pictures."""
    with tempfile.NamedTemporaryFile(prefix="site-checks-", suffix=".zip", delete=False) as target:
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as out, tempfile.TemporaryDirectory() as temp:
            for path in sorted(data.rglob("*")):
                parts = path.relative_to(data).parts
                if parts[0] == "models" or (len(parts) == 1 and parts[0].startswith("watch.db")) or path.suffix == ".part":
                    continue
                if parts[0] == "cameras" and any(part in LEFT_OUT for part in parts[2:]):
                    continue
                if path.is_file() and not path.is_symlink():
                    out.write(path, "/".join(parts))
            if (data / "watch.db").is_file():  # copied through the database, which may be in use
                copy = Path(temp) / "watch.db"
                source, destination = sqlite3.connect(data / "watch.db", timeout=30), sqlite3.connect(copy)
                try:
                    source.backup(destination)
                finally:
                    source.close()
                    destination.close()
                out.write(copy, "watch.db")
    return Path(target.name)


def backup_name() -> str:
    return f"site-checks-backup-{date.today():%Y-%m-%d}.zip"


def _box(label: str, name: str, extra: str = "") -> str:
    return f'<div><label>{label}</label><input name="{name}" type="password" maxlength="200" {extra}></div>'


def login_page(app) -> str:
    return ("<h1>Site checks</h1>"
            + app.form("/login", _box("Password", "password", 'autocomplete="current-password" required autofocus') + "<button>Open</button>"))


def about_page(app) -> str:
    locked = app.gate.locked()
    old = _box("Present password", "old", 'autocomplete="current-password" required') if locked else ""
    try:
        notice = NOTICE.read_text(encoding="utf-8")
    except OSError:
        notice = "NOTICE.md is missing from the program folder."
    return (
        f"<p><a href='/'>Home</a></p><h1>Password, backup and privacy</h1><p class='note'>Site checks version {__version__}</p>"
        "<h2>Screen password</h2><p class='note'>" + ("A password is set." if locked else "No password is set: whoever uses this computer can open the screen.")
        + " It asks before the screen opens in a browser. It does not lock the files themselves.</p>"
        + app.form("/about/password", old + _box("New password", "new", 'autocomplete="new-password"')
                   + _box("New password again", "again", 'autocomplete="new-password"') + "<button>Set password</button>")
        + (("<p class='note'>To remove the password, give the present one and leave the new ones empty.</p>"
            + app.form("/logout", "<button>Lock the screen now</button>")) if locked else "")
        + "<p class='note'>Forgotten it? Close the program and delete the file password.json in the data folder.</p>"
        "<h2>Backup</h2><p>Your projects, cameras, rules, settings and alert history in one file. Alert pictures are not in it.</p>"
        + app.form("/about/backup", "<button>Download a backup</button>")
        + "<p class='note'>It holds your camera and email passwords: keep it as you would a key. To restore, close the program, "
        f"unzip the backup into <code>{html.escape(str(app.data))}</code> and start the program again.</p>"
        "<h2>What is kept, and what leaves this computer</h2><ul>"
        "<li>Projects, camera addresses, settings, alerts and their pictures are kept in the data folder above, not encrypted.</li>"
        "<li>Alerts and pictures are deleted after the number of days set under Phone alerts (30 if you set none).</li>"
        "<li>Alerts go only where you set them up: Telegram and email get the text and the picture, a web address the text.</li>"
        "<li>Setting up downloads the program's parts and its checkers from the internet. Your files and pictures are not sent.</li>"
        "<li>The screen is served to this computer only.</li></ul>"
        "<p class='note'>It helps a person check. It is not a safety system, and its figures are not legal or accounting advice.</p>"
        "<h2>Licences of the parts it uses</h2><details><summary>Show</summary>"
        f"<pre style='white-space:pre-wrap'>{html.escape(notice)}</pre></details>"
    )
