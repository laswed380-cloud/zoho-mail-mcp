"""The screen password and the backup."""

from __future__ import annotations

import http.client
import io
import json
import sqlite3
import threading
import urllib.parse
import zipfile
from datetime import datetime

import pytest

from progress_verify import product
from progress_verify.web import server


@pytest.fixture
def site(tmp_path):
    httpd, app = server(tmp_path / "data", 0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield Browser(httpd.server_address[1], app.token), app
    app.monitor.close()
    httpd.shutdown()
    httpd.server_close()


class Browser:
    """Keeps the cookie it is given, as a browser does."""

    def __init__(self, port, token):
        self.port, self.token, self.cookie = port, token, ""

    def ask(self, method, path, fields=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        headers = {"Host": f"127.0.0.1:{self.port}", **({"Cookie": self.cookie} if self.cookie else {})}
        body = None
        if fields is not None:
            body = urllib.parse.urlencode({"token": self.token, **fields})
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        connection.request(method, path, body, headers)
        response = connection.getresponse()
        data = response.read()
        connection.close()
        given = response.headers.get("Set-Cookie")
        if given is not None:
            self.cookie = given.split(";")[0]
            assert "HttpOnly" in given and "SameSite=Strict" in given
        return response.status, urllib.parse.unquote_plus(response.headers.get("Location", "")), data

    def get(self, path):
        return self.ask("GET", path)

    def post(self, path, **fields):
        return self.ask("POST", path, fields)


def test_the_screen_is_open_until_a_password_is_set(site):
    browser, app = site
    assert browser.get("/")[0] == 200 and browser.get("/login")[1] == "/"
    assert b"No password is set" in browser.get("/about")[2]
    for new, again, said in (("short", "short", "at least 8"), ("long enough", "something else", "not the same"), ("", "", "at least 8")):
        assert said in browser.post("/about/password", new=new, again=again)[1]
    assert not app.gate.locked()

    assert "password is set" in browser.post("/about/password", new="open sesame", again="open sesame")[1]
    assert browser.get("/")[0] == 200  # who set it stays in
    kept = (app.data / "password.json").read_text(encoding="utf-8")
    assert "open sesame" not in kept and len(json.loads(kept)["hash"]) == 64

    stranger = Browser(browser.port, browser.token)
    for path in ("/", "/about", "/cameras", "/settings", "/download?name=x&file=report.html", "/project?name=x"):
        assert stranger.get(path)[:2] == (303, "/login"), path
    for path in ("/project/new", "/about/backup", "/about/password", "/camera/save"):
        status, where, data = stranger.post(path, name="x", new="", again="", old="open sesame")
        assert (status, where.split("?")[0], data) == (303, "/login", b""), path
    assert list(app.projects.iterdir()) == [] and app.monitor.cameras() == {} and app.gate.locked()

    assert b'name="password"' in stranger.get("/login")[2]
    assert stranger.post("/login", password="open sesam")[1] == "/login?msg=Wrong password"
    assert stranger.post("/login", password="open sesame")[1] == "/"
    assert stranger.get("/")[0] == 200

    stranger.post("/logout")
    assert stranger.get("/")[1] == "/login" and browser.get("/")[0] == 200  # only that one left


def test_guessing_is_slowed_down_and_the_password_can_be_changed(site, monkeypatch):
    browser, app = site
    browser.post("/about/password", new="open sesame", again="open sesame")
    clock = [1000.0]
    monkeypatch.setattr(product.time, "monotonic", lambda: clock[0])
    stranger = Browser(browser.port, browser.token)
    for _ in range(product.TRIES):
        assert "Wrong password" in stranger.post("/login", password="guess")[1]
    assert "Too many wrong passwords" in stranger.post("/login", password="open sesame")[1]  # even the right one must wait
    clock[0] += product.PAUSE + 1
    assert stranger.post("/login", password="open sesame")[1] == "/"

    assert "Wrong password" in browser.post("/about/password", old="guess", new="", again="")[1] and app.gate.locked()
    assert "password is set" in browser.post("/about/password", old="open sesame", new="a new one here", again="a new one here")[1]
    assert stranger.get("/")[1] == "/login"  # the old session ends with the old password
    assert "removed" in browser.post("/about/password", old="a new one here", new="", again="")[1]
    assert not app.gate.locked() and stranger.get("/")[0] == 200


def test_a_damaged_password_file_does_not_open_the_screen(site):
    browser, app = site
    (app.data / "password.json").write_text("{", encoding="utf-8")
    assert browser.get("/")[1] == "/login"
    assert "password file is damaged" in browser.post("/login", password="anything")[1]


def test_a_backup_holds_the_work_and_not_the_pictures(site, tmp_path):
    browser, app = site
    browser.post("/project/new", name="Wall")
    (app.projects / "Wall" / "contract.json").write_text('{"retention_pct": "5"}', encoding="utf-8")
    app.monitor.save_camera("Shed", "rtsp://user:secret@10.0.0.9/live")
    app.monitor.store.add(datetime(2026, 12, 27, 10, 0), "Shed", "Night", "alert", "a person seen")
    for file in ("Shed/pictures/a.jpg", "Shed/latest.jpg", "Shed/teach/birds.json", "pictures/teach/x.json"):
        path = app.data / "cameras" / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
    (app.data / "models").mkdir(exist_ok=True)
    (app.data / "models" / "detector.onnx").write_bytes(b"big")

    status, _, data = browser.post("/about/backup")
    assert status == 200
    with zipfile.ZipFile(io.BytesIO(data)) as made:
        names = set(made.namelist())
        assert {"projects/Wall/contract.json", "cameras.json", "watch.db", "cameras/Shed/teach/birds.json",
                "cameras/pictures/teach/x.json"} <= names  # a camera may be called "pictures"
        assert not {n for n in names if n.startswith("models/") or n.endswith(".jpg") or n.startswith("watch.db-")}
        made.extract("watch.db", tmp_path / "restored")
    database = sqlite3.connect(tmp_path / "restored" / "watch.db")
    assert database.execute("SELECT message FROM events").fetchall() == [("a person seen",)]
    database.close()


def test_about_says_where_things_are(site):
    browser, app = site
    page = browser.get("/about")[2].decode()
    assert str(app.data) in page and "pypdf" in page and "version 0." in page.lower()
    assert "/about" in browser.get("/")[2].decode()
