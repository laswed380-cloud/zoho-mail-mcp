"""Camera faults and movement, on drawn pictures."""

import csv
import functools
import os
import random
import threading
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter

from progress_verify import watch
from progress_verify.watch import Settings, Watcher, parse_days, parse_hours

NIGHT = datetime(2026, 3, 7, 22, 0)  # a Saturday evening, outside 08:00-18:00
NOON = datetime(2026, 3, 9, 11, 0)  # a Monday, at work


def scene(seed=1, box=None, noise=0):
    """A still view with plenty of edges; box puts a dark 'something' at that x position."""
    rng = random.Random(seed)
    image = Image.new("L", (320, 240), 130)
    pen = ImageDraw.Draw(image)
    for _ in range(30):
        x, y = rng.randrange(0, 300), rng.randrange(0, 220)
        pen.rectangle([x, y, x + rng.randrange(10, 70), y + rng.randrange(10, 60)], fill=rng.randrange(60, 230))
    if box is not None:
        pen.rectangle([box, 90, box + 45, 200], fill=10)
    if noise:  # a live camera never gives the very same picture twice
        pen.point((noise % 320, 0), fill=rng.randrange(256))
        pen.point((noise % 317, 1), fill=noise % 256)
    return image.convert("RGB")


def feed(watcher, start, pictures, every=2):
    alerts = []
    for index, picture in enumerate(pictures):
        alerts += watcher.feed(picture, start + timedelta(seconds=index * every))
    return [a.kind for a in alerts], start + timedelta(seconds=len(pictures) * every)


def still(count, **kwargs):
    return [scene(noise=i + 1, **kwargs) for i in range(count)]


def walk(count=6):
    return [scene(box=20 + 40 * i, noise=i + 1) for i in range(count)]


def test_camera_that_stops_and_returns(tmp_path):
    watcher = Watcher(Settings(), tmp_path)
    kinds, now = feed(watcher, NOON, still(3) + [None] * 40)
    assert kinds == ["offline"]
    kinds, _ = feed(watcher, now, still(2))
    assert kinds == ["online"]
    never = Watcher(Settings(), tmp_path / "n")
    assert feed(never, NOON, [None] * 40)[0] == ["offline"]


def test_frozen_dark_blurred_and_moved(tmp_path):
    watcher = Watcher(Settings(), tmp_path)
    kinds, now = feed(watcher, NOON, still(5) + [scene(noise=9)] * 70)
    assert kinds == ["frozen"]
    kinds, now = feed(watcher, now, still(3))
    assert kinds == ["restored"]
    black = [Image.new("RGB", (320, 240), (i % 3, 0, 0)) for i in range(15)]
    kinds, now = feed(watcher, now, black)
    assert kinds == ["dark"]
    kinds, now = feed(watcher, now, still(3))
    assert kinds == ["restored"]
    blurry = [p.filter(ImageFilter.GaussianBlur(2.5)) for p in still(30)]
    kinds, now = feed(watcher, now, blurry)
    assert kinds == ["blurred"]
    kinds, now = feed(watcher, now, still(3))
    assert kinds == ["restored"]
    turned = [scene(seed=2, noise=i + 1) for i in range(30)]
    kinds, now = feed(watcher, now, turned)
    assert kinds == ["moved"]
    kinds, _ = feed(watcher, now, [scene(seed=2, noise=i + 1) for i in range(320)])
    assert kinds == ["restored"]  # it stayed that way, so it is now the usual view


def test_movement_outside_working_hours_alerts_once(tmp_path):
    watcher = Watcher(Settings(), tmp_path)
    kinds, now = feed(watcher, NIGHT, still(5) + walk() + walk())
    assert kinds == ["movement"]
    saved = next(csv.DictReader((tmp_path / "alerts.csv").open(encoding="utf-8")))
    assert saved["kind"] == "movement" and (tmp_path / "pictures" / saved["picture"]).is_file()
    kinds, _ = feed(watcher, now + timedelta(minutes=10), still(5) + walk())
    assert kinds == ["movement"]  # a new visit
    by_day = Watcher(Settings(), tmp_path / "d")
    assert feed(by_day, NOON, still(5) + walk())[0] == []
    by_day.flush()
    row = next(csv.DictReader((tmp_path / "d" / "activity.csv").open(encoding="utf-8")))
    assert row["hour"] == "2026-03-09 11:00" and float(row["minutes_with_movement"]) > 0


@pytest.mark.parametrize("level", [0.8, 0.6])
def test_a_light_switching_on_is_not_movement(tmp_path, level):
    watcher = Watcher(Settings(), tmp_path)
    dim = [ImageEnhance.Brightness(p).enhance(level) for p in still(5)]
    kinds, _ = feed(watcher, NIGHT, dim + still(5) + dim + still(5))
    assert kinds == []


def test_only_the_watched_zone_counts(tmp_path):
    above = Watcher(Settings(zones=[[0, 0, 100, 30]]), tmp_path)  # the walker stays lower down
    assert feed(above, NIGHT, still(5) + walk())[0] == []
    below = Watcher(Settings(zones=[["0", "30", "100", "100"]]), tmp_path / "b")
    assert feed(below, NIGHT, still(5) + walk())[0] == ["movement"]
    with pytest.raises(ValueError, match="percent"):
        Watcher(Settings(zones=[[0, 0, 0, 10]]), tmp_path)


@pytest.mark.parametrize("hours, days, when, working", [
    ("08:00-18:00", "mon-sat", datetime(2026, 3, 7, 9), True),
    ("08:00-18:00", "mon-fri", datetime(2026, 3, 7, 9), False),
    ("08:00-18:00", "mon-sat", datetime(2026, 3, 7, 18), False),
    ("20:00-06:00", "fri", datetime(2026, 3, 7, 5), True),  # Friday's night shift, Saturday morning
    ("20:00-06:00", "fri", datetime(2026, 3, 7, 21), False),
    ("00:00-24:00", "all", datetime(2026, 3, 8, 23, 59), True),
])
def test_working_hours(hours, days, when, working):
    assert watch.is_working(when, parse_hours(hours), parse_days(days)) is working


@pytest.mark.parametrize("bad", [("8 to 6", "mon"), ("08:00-18:00", "monday-funday")])
def test_bad_hours_or_days_are_refused(bad):
    with pytest.raises(ValueError):
        parse_hours(bad[0]), parse_days(bad[1])


def test_folder_of_snapshots(tmp_path):
    source = watch.FolderSource(tmp_path)
    assert source.read() is None
    scene().save(tmp_path / "a.jpg")
    assert source.read().size == (320, 240) and source.read() is None  # the same file is not looked at twice
    (tmp_path / "b.jpg").write_bytes(b"half written")
    os.utime(tmp_path / "b.jpg", (4e9, 4e9))
    assert source.read() is None


def test_snapshot_address(tmp_path):
    scene().save(tmp_path / "snap.jpg")

    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(tmp_path)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        address = f"http://127.0.0.1:{httpd.server_address[1]}"
        assert watch.SnapshotSource(f"{address}/snap.jpg").read().size == (320, 240)
        assert watch.SnapshotSource(f"http://user:secret@127.0.0.1:{httpd.server_address[1]}/snap.jpg").read() is not None
        assert watch.SnapshotSource(f"{address}/missing.jpg").read() is None
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_recorded_video(tmp_path):
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    video = tmp_path / "night.mp4"
    writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"mp4v"), 5, (320, 240))
    base = np.asarray(scene())[:, :, ::-1]
    for frame in range(150):  # 30 seconds; something crosses the view from second 12 to 22
        picture = base.copy()
        if 60 <= frame < 110:
            left = 20 + (frame - 60) * 5
            picture[90:200, left : left + 45] = 10
        picture[0:4, frame % 300 : frame % 300 + 4] = 255
        writer.write(picture)
    writer.release()
    count = watch.run(Settings(source=str(video), every=1), tmp_path / "out", start=NIGHT)
    rows = list(csv.DictReader((tmp_path / "out" / "alerts.csv").open(encoding="utf-8")))
    assert count == 1 and rows[0]["kind"] == "movement" and rows[0]["time"].startswith("2026-03-07 22:00:1")


def test_alert_text_is_sent_where_asked(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(watch, "send_note", lambda url, text: sent.append((url, text)))
    folder = tmp_path / "snaps"
    folder.mkdir()
    stop = threading.Event()
    settings = Settings(name="gate", source=str(folder), every=0.01, offline_after=0.05, notify="http://example.invalid/t")
    watch.run(settings, tmp_path / "out", stop, on_alert=lambda alert: stop.set())
    assert sent and sent[0][0] == "http://example.invalid/t" and sent[0][1].startswith("gate: No picture")


def test_an_address_that_gives_video_is_read_as_video(tmp_path, monkeypatch):
    class Camera(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Camera)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    opened = []

    class Video:
        def __init__(self, url, stop):
            opened.append(url)

        def read(self):
            return "a frame"

    monkeypatch.setattr(watch, "StreamSource", Video)
    source = watch.open_source(f"http://127.0.0.1:{httpd.server_address[1]}/video", threading.Event())
    assert source.read() == "a frame" == source.read() and len(opened) == 1
    httpd.shutdown()
    httpd.server_close()


def test_an_alert_is_kept_while_the_log_is_open_in_excel(tmp_path, monkeypatch):
    real, locked = watch._append, [True]

    def append(path, header, rows):
        if locked[0] and path.name == "alerts.csv":
            raise PermissionError(13, "locked", str(path))
        real(path, header, rows)

    monkeypatch.setattr(watch, "_append", append)
    watcher = Watcher(Settings(), tmp_path)
    kinds, _ = feed(watcher, NIGHT, still(3) + [None] * 40)
    assert kinds == ["offline"] and not (tmp_path / "alerts.csv").exists()
    locked[0] = False
    watcher.close()
    assert [row["kind"] for row in csv.DictReader((tmp_path / "alerts.csv").open(encoding="utf-8"))] == ["offline"]
