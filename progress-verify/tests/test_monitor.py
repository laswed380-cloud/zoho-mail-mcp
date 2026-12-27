"""Cameras, alerts and phone messages from end to end, with a stand-in for the person detector."""

import email
import json
import smtplib
import threading
import time
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
import pytest
from PIL import Image, ImageDraw

pytest.importorskip("cv2")

from progress_verify.cameras import detect, notify, ppe, rules
from progress_verify.cameras.detect import Found
from progress_verify.cameras.engine import Monitor, Runner
from progress_verify.cameras.ppe import Worker
from progress_verify.cameras.store import Store

NOON = datetime(2026, 12, 28, 12, 0)
PERSON = Found("person", "person", 0.9, (0.4, 0.3, 0.55, 0.9))


def yard(seed=0, light=1.0):
    """A still scene with the small differences every live picture has."""
    image = Image.new("RGB", (640, 360), (90, 100, 90))
    pen = ImageDraw.Draw(image)
    for x in range(40, 600, 120):
        pen.rectangle([x, 90, x + 60, 300], fill=(180, 170, 160))
    noisy = np.asarray(image, dtype=np.float32) * light + np.random.default_rng(seed).normal(0, 4, (360, 640, 3))
    return Image.fromarray(np.clip(noisy, 0, 255).astype(np.uint8))


class Eyes:
    """Says there is a person whenever `there` is true."""

    def __init__(self, there=True):
        self.there, self.calls, self.sees = there, 0, [PERSON]

    def __call__(self, image):
        self.calls += 1
        return list(self.sees) if self.there else []


class Dresser:
    """Stands in for the helmet and vest checker: says what `wears` says about each person."""

    def __init__(self, helmet="on", vest="on"):
        self.wears, self.calls = (helmet, vest), 0

    def __call__(self, image, around=None):
        self.calls += 1
        return [Worker(box, 0.9, *self.wears) for box in around or []]


@pytest.fixture
def monitor(tmp_path):
    one = Monitor(tmp_path / "data", make_detector=Eyes, make_ppe=Dresser)
    yield one
    one.close()


def camera(monitor, name="gate", source="rtsp://10.0.0.9/live", **rule):
    monitor.save_camera(name, source)
    if rule:
        monitor.add_rule(name, {"type": "seen", "what": "person", "label": "Intruder", **rule})
    return Runner(monitor, name, monitor.cameras()[name])


def watch(runner, start, count, picture=yard, step=2):
    for i in range(count):
        runner.look(picture(i), start + timedelta(seconds=step * i))


def kinds(monitor, *wanted):
    return [(e["rule"], e["kind"], e["message"]) for e in monitor.store.events(kinds=wanted or ("alert",))][::-1]


def test_an_alert_is_kept_with_its_picture_and_sent(monitor, monkeypatch):
    sent = []
    monkeypatch.setattr(monitor.sender, "send", lambda number, name, text, picture: sent.append((name, text, picture)))
    runner = camera(monitor, hours="00:00-24:00")
    watch(runner, NOON, 30)
    assert kinds(monitor) == [("Intruder", "alert", "Intruder: a person seen")]
    event = monitor.store.events()[0]
    picture = monitor.folder / "gate" / "pictures" / event["picture"]
    assert picture.is_file() and sent == [("gate", "gate: Intruder: a person seen (28 Dec 12:00)", picture)]
    with Image.open(picture) as image:  # the person is marked in red
        red, green, blue = image.convert("RGB").getpixel((int(0.4 * 640), 200))
        assert red > 180 and green < 90
    runner.count(NOON)
    assert monitor.store.watched("2026-12-28")["gate"] == pytest.approx((60 / 3600, 0), abs=2 / 3600)
    assert (monitor.folder / "gate" / "latest.jpg").is_file()


def test_a_black_or_missing_picture_is_reported_and_not_judged(monitor):
    eyes = monitor.detector()
    runner = camera(monitor, hours="00:00-24:00")
    watch(runner, NOON, 20, picture=lambda i: yard(i, light=0.05))
    assert eyes.calls == 0 and runner.status == "picture cannot be judged"
    assert [m for _, _, m in kinds(monitor)] == ["The picture is black or the lens is covered"]
    watch(runner, NOON + timedelta(minutes=5), 60, picture=lambda i: None)
    assert kinds(monitor)[-1][2].startswith("No picture for")
    runner.count(NOON)
    seen, blind = monitor.store.watched("2026-12-28")["gate"]
    assert seen < 0.001 and blind > 0.03


def test_without_the_detector_the_reason_is_shown(tmp_path):
    def broken():
        raise ValueError("Person detection needs 'pip install onnxruntime'")

    monitor = Monitor(tmp_path, make_detector=broken)
    runner = camera(monitor, hours="00:00-24:00")
    watch(runner, NOON, 3)
    assert "onnxruntime" in runner.problem and runner.status == "watching" and not kinds(monitor)
    monitor.close()


def test_the_phone_is_told_when_rules_cannot_be_checked(tmp_path, monkeypatch):
    def broken():
        raise ValueError("The person detector could not be downloaded")

    monitor = Monitor(tmp_path, make_detector=broken)
    sent = []
    monkeypatch.setattr(monitor.sender, "send", lambda number, name, text, picture: sent.append(text))
    runner = camera(monitor, hours="00:00-24:00")
    watch(runner, NOON, 30)
    assert sent == ["gate: not everything is being checked. The person detector could not be downloaded"]
    monitor.close()


def test_a_fault_in_one_look_does_not_stop_the_camera(monitor, tmp_path, monkeypatch):
    snaps = tmp_path / "snaps"
    snaps.mkdir()
    looks = []

    def look(self, image, now):
        looks.append(now)
        if len(looks) == 1:
            raise OSError("No space left on device")

    monkeypatch.setattr(Runner, "look", look)
    monkeypatch.setattr(threading.Event, "wait", lambda self, timeout=None: time.sleep(0.01))
    monitor.save_camera("gate", str(snaps), every=0.5)
    monitor.start("gate")
    deadline = time.monotonic() + 10
    while len(looks) < 3 and time.monotonic() < deadline:
        time.sleep(0.02)
    assert len(looks) >= 3 and monitor.is_running("gate")
    assert "No space left on device" in monitor.running["gate"].problem


def test_the_phone_is_told_even_when_nothing_can_be_saved(monitor, monkeypatch):
    sent = []
    monkeypatch.setattr(monitor.sender, "send", lambda number, name, text, picture: sent.append((number, picture)))
    monkeypatch.setattr(monitor.store, "add", lambda *args: (_ for _ in ()).throw(OSError("disk full")))
    runner = camera(monitor, hours="00:00-24:00")
    with pytest.raises(OSError):
        runner.record("Person", rules.Event("alert", "A person"), yard(), NOON, None)
    assert [number for number, _ in sent] == [0] and sent[0][1].is_file()


def test_a_changed_address_drops_the_old_picture(monitor):
    monitor.save_camera("shed", "0")
    (monitor.folder / "shed").mkdir()
    yard().save(monitor.folder / "shed" / "latest.jpg")
    monitor.save_camera("shed", "0", every=5)
    assert (monitor.folder / "shed" / "latest.jpg").exists()
    monitor.save_camera("shed", "1")
    assert not (monitor.folder / "shed" / "latest.jpg").exists()


def test_a_new_camera_does_not_inherit_an_old_ones_teaching(monitor):
    monitor.save_camera("shed", "0")
    monitor.lessons_for("shed").add("birds", yard(), [[0.5, 0.5]], [[0.1, 0.1]])
    yard().save(monitor.folder / "shed" / "latest.jpg")
    monitor.delete_camera("shed")
    monitor.save_camera("shed", "0")
    assert monitor.lessons_for("shed").things() == [] and not (monitor.folder / "shed" / "latest.jpg").exists()


def test_changed_rules_are_taken_up_and_others_keep_their_memory(monitor):
    runner = camera(monitor, hours="00:00-24:00")
    watch(runner, NOON, 3)
    first = runner.rules[0]
    monitor.add_rule("gate", {"type": "crowd", "limit": 3})
    watch(runner, NOON + timedelta(seconds=6), 1)
    assert runner.rules[0] is first and len(runner.rules) == 2
    monitor.change_rule("gate", "r1", {"hours": "20:00-06:00"})
    watch(runner, NOON + timedelta(seconds=8), 1)
    assert runner.rules[0] is not first
    monitor.remove_rule("gate", "r1")
    watch(runner, NOON + timedelta(seconds=10), 1)
    assert [r.spec["type"] for r in runner.rules] == ["crowd"]
    with pytest.raises(ValueError):
        monitor.add_rule("gate", {"type": "seen", "hours": "late"})


def test_a_round_seen_before_a_restart_is_not_reported_missed(monitor):
    monitor.save_camera("shed", "rtsp://10.0.0.9/live")
    monitor.add_rule("shed", {"type": "visit", "label": "Feeding", "hours": "11:00-13:00"})
    monitor.store.add(NOON - timedelta(minutes=30), "shed", "Feeding", "visit", "Feeding: someone came at 11:30")
    monitor.make_detector = lambda: Eyes(there=False)
    runner = Runner(monitor, "shed", monitor.cameras()["shed"])
    watch(runner, NOON, 40, step=120)
    assert kinds(monitor, "alert", "done") == [("Feeding", "done", "Feeding: done at 11:30")]


def test_a_video_file_from_start_to_end(monitor, tmp_path):
    import cv2

    path = tmp_path / "gate.mp4"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 5, (640, 360))
    for i in range(100):  # 20 seconds
        writer.write(np.asarray(yard(i))[:, :, ::-1])
    writer.release()
    monitor.save_camera("clip", str(path))
    monitor.add_rule("clip", {"type": "seen", "what": "person", "label": "Intruder"})
    monitor.start("clip")
    monitor.running["clip"].thread.join(timeout=60)
    assert monitor.status("clip") == "finished: the end of the video file"
    assert kinds(monitor) == [("Intruder", "alert", "Intruder: a person seen")]
    assert monitor.cameras()["clip"]["on"] is False


def test_a_wrong_address_stops_with_the_reason(monitor):
    monitor.save_camera("bad", "/no/such/file")
    monitor.start("bad")
    monitor.running["bad"].thread.join(timeout=10)
    assert monitor.status("bad").startswith("stopped: ") and "not a camera address" in monitor.status("bad")
    assert monitor.cameras()["bad"]["on"] is True  # tried again at the next start


def test_camera_names_cannot_leave_the_folder(monitor):
    for name in ("", ".", "..", "a/b", "../x"):
        with pytest.raises(ValueError):
            monitor.save_camera(name, "0")
    with pytest.raises(ValueError):
        monitor.save_camera("a", "0", every=0.01)


def test_daily_summary_and_old_records(monitor, monkeypatch):
    sent = []
    monkeypatch.setattr(monitor.sender, "send", lambda number, name, text, picture: sent.append(text))
    monitor.save_camera("shed", "0")
    monitor.add_rule("shed", {"type": "cover", "label": "Piling", "thing": "birds"})
    old, yesterday = NOON - timedelta(days=40), NOON - timedelta(days=1)
    (monitor.folder / "shed" / "pictures").mkdir(parents=True)
    picture = monitor.folder / "shed" / "pictures" / "old.jpg"
    yard().save(picture)
    monitor.store.add(old, "shed", "r", "alert", "very old", "old.jpg")
    number = monitor.store.add(yesterday, "shed", "r", "alert", "Intruder: a person seen")
    monitor.store.mark(number, "feedback", "false")
    monitor.store.add(yesterday, "shed", "Feeding", "unchecked", "Feeding: could not be checked")
    monitor.store.count("shed", yesterday, 3600, blind=False)
    monitor.save_settings({"summary_at": "8:00", "keep_days": "30"})
    assert monitor.settings()["summary_at"] == "08:00"
    monitor.tidy(NOON.replace(hour=7))
    assert sent == [] and not picture.exists() and len(monitor.store.events()) == 2
    monitor.tidy(NOON)
    monitor.tidy(NOON + timedelta(hours=1))
    assert len(sent) == 1
    text = sent[0]
    assert "0 of 1 cameras watching now" in text and "Alerts: 1 (1 marked false)" in text
    assert "NOT CHECKED: shed: Feeding: could not be checked" in text and "shed: watched 1.0 h" in text
    assert "NOT SET UP: shed: Piling (draw the area)" in text


def test_what_usually_moves_is_kept_told_daily_and_forgotten_with_the_view(monitor):
    camera(monitor, type="activity", label="Quiet flock", percent=50)
    runner = Runner(monitor, "gate", monitor.cameras()["gate"])
    runner.refresh()
    rule = runner.rules[0]
    for back in range(1, 4):
        for minute in range(120):
            rule.notebook.add(datetime.combine(NOON.date() - timedelta(days=back), NOON.time()) + timedelta(minutes=minute), 0.06)
    yesterday = NOON.date() - timedelta(days=1)
    for minute in range(120):
        rule.notebook.add(datetime.combine(NOON.date(), NOON.time()) + timedelta(minutes=minute), 0.045)
    assert monitor.movement("gate", NOON.date()) == ["Quiet flock: movement was 75% of the usual"]
    assert "gate: Quiet flock: movement was 75% of the usual" in monitor.summary(NOON.date())
    assert monitor.movement("gate", yesterday) == []  # only two days came before it
    monitor.save_camera("gate", "rtsp://10.0.0.10/live")  # it looks elsewhere now
    assert monitor.movement("gate", NOON.date()) == []


def test_store(tmp_path):
    store = Store(tmp_path / "w.db")
    store.add(NOON, "a", "r", "alert", "one", "a.jpg")
    store.add(NOON + timedelta(minutes=1), "b", "r", "visit", "two")
    assert [e["message"] for e in store.events()] == ["two", "one"]
    assert [e["message"] for e in store.events(camera="a", day="2026-12-28", kinds=("alert",))] == ["one"]
    assert store.last("b", "r", "visit") == NOON + timedelta(minutes=1) and store.last("b", "r", "alert") is None
    store.count("a", NOON, 10, blind=False)
    store.count("a", NOON, 20, blind=True)
    store.count("a", NOON, 10, blind=False)
    assert store.watched("2026-12-28") == {"a": (20 / 3600, 20 / 3600)}
    assert store.purge(NOON + timedelta(seconds=30)) == [("a", "a.jpg")] and len(store.events()) == 1
    store.close()


# Phone alerts ------------------------------------------------------------------


class Inbox(BaseHTTPRequestHandler):
    got: list = []

    def do_POST(self):
        self.got.append((self.path, self.headers["Content-Type"], self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({"result": [{"message": {"chat": {"id": 42, "first_name": "Ram"}}}]}).encode())

    def log_message(self, *args):
        pass


@pytest.fixture
def inbox():
    Inbox.got = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), Inbox)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", Inbox.got
    server.shutdown()
    server.server_close()


def test_telegram(inbox, monkeypatch, tmp_path):
    address, got = inbox
    monkeypatch.setattr(notify, "TELEGRAM", address)
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    settings = {"telegram_token": "123:abc", "telegram_chat": "42"}
    picture = tmp_path / "p.jpg"
    yard().save(picture)
    assert notify.deliver(settings, "gate: a person seen", picture) == "Telegram: sent"
    assert notify.deliver(settings, "a summary") == "Telegram: sent"
    (path, kind, body), (second, _, plain) = got
    assert path == "/bot123:abc/sendPhoto" and kind.startswith("multipart/form-data")
    assert b'name="chat_id"\r\n\r\n42' in body and b"gate: a person seen" in body and picture.read_bytes() in body
    assert second == "/bot123:abc/sendMessage" and b'name="text"\r\n\r\na summary' in plain
    assert notify.telegram_chats("123:abc") == [("42", "Ram")]


def test_web_address_and_failures_do_not_show_secrets(inbox, monkeypatch):
    address, got = inbox
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    assert notify.deliver({"webhook": address + "/hook"}, "hello") == "Web address: sent"
    assert json.loads(got[0][2]) == {"text": "hello"}
    said = notify.deliver({"webhook": "http://127.0.0.1:1/secret-topic"}, "x")
    assert said.startswith("Web address: ") and "secret-topic" not in said
    assert notify.deliver({}, "x") == "no phone alerts set up"


class Mail:
    sent: list = []

    def __init__(self, host, port, **kwargs):
        self.where = (host, port)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def starttls(self, context):
        self.where += ("tls",)

    def login(self, user, password):
        if password != "right":
            raise smtplib.SMTPAuthenticationError(535, b"no")

    def send_message(self, message):
        self.sent.append((self.where, message))


def test_email(monkeypatch, tmp_path):
    Mail.sent = []
    monkeypatch.setattr(smtplib, "SMTP_SSL", Mail)
    monkeypatch.setattr(smtplib, "SMTP", Mail)
    picture = tmp_path / "p.jpg"
    yard().save(picture)
    settings = {"email_host": "smtp.example.com", "email_user": "a@example.com", "email_password": "right", "email_to": "b@example.com"}
    assert notify.deliver(settings, "gate: a person seen\nmore", picture) == "Email: sent"
    assert notify.deliver({**settings, "email_port": "587"}, "x") == "Email: sent"
    where, message = Mail.sent[0]
    assert where == ("smtp.example.com", 465) and message["Subject"] == "gate: a person seen"
    attached = email.message_from_bytes(message.as_bytes()).get_payload()[1]
    assert attached.get_content_type() == "image/jpeg" and attached.get_payload(decode=True) == picture.read_bytes()
    assert Mail.sent[1][0] == ("smtp.example.com", 587, "tls")
    said = notify.deliver({**settings, "email_password": "wrong"}, "x")
    assert said == "Email: the email user name or password was not accepted"


def test_sending_is_retried_and_limited(monkeypatch):
    tries, results = [], []

    def flaky(settings, text, picture):
        tries.append(text)
        if len(tries) == 1:
            raise OSError("no internet")

    monkeypatch.setitem(notify.CHANNELS, "Web address", (flaky, ("webhook",)))
    monkeypatch.setattr(notify, "RETRY_AFTER", (0, 0))
    sender = notify.Sender(lambda: {"webhook": "x"}, lambda number, said: results.append((number, said)), time.monotonic)
    sender.send(1, "gate", "first", None)
    deadline = time.monotonic() + 10
    while not results and time.monotonic() < deadline:
        time.sleep(0.05)
    assert results == [(1, "Web address: sent")] and tries == ["first", "first"]
    answers = [sender.send(n, "gate", "more", None) for n in range(2, 40)]
    assert answers.count("queued") == notify.PER_HOUR - 1 and answers[-1] == "limit"
    assert sender.send(99, "other camera", "x", None) == "queued"
    sender.close()
    assert notify.Sender(lambda: {}, None, time.monotonic).send(1, "gate", "x", None) == ""


def test_a_part_that_will_not_load_says_what_to_do():
    windows = detect.not_loaded("onnxruntime", ImportError("DLL load failed while importing onnxruntime_pybind11_state"))
    assert "Visual C++ Redistributable" in windows and "pip install" not in windows
    assert "pip install onnxruntime" in detect.not_loaded("onnxruntime", ImportError("No module named 'onnxruntime'"))


def test_a_wrong_download_is_thrown_away(inbox, monkeypatch, tmp_path):
    address, _ = inbox

    class Junk(Inbox):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"not the model")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Junk)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setattr(detect, "MODEL_URL", f"http://127.0.0.1:{server.server_address[1]}/m.onnx")
    with pytest.raises(ValueError, match="not the expected file"):
        detect.fetch_model(tmp_path, say=lambda text: None)
    assert list(tmp_path.iterdir()) == []
    server.shutdown()
    server.server_close()


# Helmets and vests -------------------------------------------------------------


def wearing_rule(monitor, wear="both", **spec):
    camera(monitor)
    monitor.add_rule("gate", {"type": "ppe", "label": "Site gear", "wear": wear, **spec})
    monitor.make_ppe()  # the fake needs no download
    monitor.ppe()
    monitor.ppe_thread.join(5)
    return Runner(monitor, "gate", monitor.cameras()["gate"])


def test_a_bare_head_is_reported_once_it_is_seen_twice(monitor):
    monitor.make_ppe = lambda: Dresser(helmet="off")
    runner = wearing_rule(monitor)
    watch(runner, NOON, 2)  # one check so far: one look is never enough
    assert not kinds(monitor)
    watch(runner, NOON + timedelta(seconds=4), 20)
    assert kinds(monitor) == [("Site gear", "alert", "Site gear: 1 person without a helmet")]
    assert monitor.ppe().calls <= 9  # checked about every five seconds, not at every look
    event = monitor.store.events()[0]
    assert event["boxes"] and '"ppe"' in event["boxes"]


def test_only_what_must_be_worn_is_checked(monitor):
    monitor.make_ppe = lambda: Dresser(helmet="on", vest="off")
    runner = wearing_rule(monitor, wear="helmet")
    watch(runner, NOON, 30)
    assert not kinds(monitor)
    monitor.change_rule("gate", "r1", {"wear": "both"})
    watch(runner, NOON + timedelta(minutes=2), 30)
    assert kinds(monitor) == [("Site gear", "alert", "Site gear: 1 person without a vest")]


def test_unsure_is_not_reported_and_nobody_needs_no_check(monitor):
    monitor.make_ppe = lambda: Dresser(helmet="unknown", vest="unknown")
    runner = wearing_rule(monitor)
    watch(runner, NOON, 30)
    assert not kinds(monitor)
    monitor.detector().there = False
    calls = monitor.ppe().calls
    watch(runner, NOON + timedelta(minutes=2), 30)
    assert monitor.ppe().calls == calls


def test_a_person_outside_the_area_is_not_checked(monitor):
    monitor.make_ppe = lambda: Dresser(helmet="off")
    runner = wearing_rule(monitor, area=[[0, 0], [0.2, 0], [0.2, 1], [0, 1]])
    watch(runner, NOON, 30)
    assert not kinds(monitor) and monitor.ppe().calls == 0


def test_an_ignored_helmet_alarm_does_not_hide_the_person_from_other_rules(monitor):
    monitor.make_ppe = lambda: Dresser(helmet="off")
    runner = wearing_rule(monitor)
    watch(runner, NOON, 30)
    monitor.ignore(monitor.store.events()[0]["id"])
    monitor.add_rule("gate", {"type": "seen", "label": "Intruder"})
    watch(runner, NOON + timedelta(minutes=20), 30)
    assert [rule for rule, _, _ in kinds(monitor)] == ["Site gear", "Intruder"]


def test_the_checker_is_fetched_beside_the_camera_and_a_failure_is_told(tmp_path, monkeypatch):
    def broken():
        raise ValueError("The helmet and vest checker could not be downloaded")

    monitor = Monitor(tmp_path, make_detector=Eyes, make_ppe=broken)
    sent = []
    monkeypatch.setattr(monitor.sender, "send", lambda number, name, text, picture: sent.append(text))
    camera(monitor)
    monitor.add_rule("gate", {"type": "ppe", "label": "Site gear"})
    runner = Runner(monitor, "gate", monitor.cameras()["gate"])
    watch(runner, NOON, 1)
    monitor.ppe_thread.join(5)
    watch(runner, NOON + timedelta(seconds=2), 30)
    assert "could not be downloaded" in runner.problem and runner.status == "watching"
    assert sent == ["gate: not everything is being checked. The helmet and vest checker could not be downloaded"]
    assert monitor.not_set_up("gate") == ["Site gear (the helmet and vest checker is not downloaded yet)"]
    monitor.close()


def test_the_checkers_answers_are_put_together_per_person():
    rows = np.array([
        [100, 50, 200, 400, 0.9, 0],  # a person, tall enough to judge
        [130, 55, 170, 100, 0.8, 1],  # their head
        [131, 56, 171, 101, 0.5, 1],  # the same head found twice
        [110, 140, 190, 250, 0.7, 2],  # their vest
        [400, 50, 500, 400, 0.6, 0],  # a second person with a head but no vest
        [430, 55, 470, 100, 0.6, 1],
        [600, 20, 604, 40, 0.9, 1],  # a head with nobody around it
        [700, 300, 720, 340, 0.45, 0],  # someone too small to say a vest is missing
        [705, 301, 712, 308, 0.4, 1],
        [800, 50, 900, 400, 0.2, 0],  # too unsure to be a person
    ], dtype=np.float32)
    seen = []

    def chance(boxes):
        seen.extend(boxes)
        return [0.9 if box[0] < 300 else 0.1 for box in boxes]

    people = ppe.put_together(rows, chance)
    assert [(helmet, vest) for _, _, helmet, vest in people] == [("on", "on"), ("off", "off"), ("off", "unknown")]
    assert len(seen) == 4  # the doubled head is judged once


def test_the_checker_looks_around_the_people_without_squeezing_them():
    assert ppe.frame_around([], 1920, 1080) == (0, 0, 1920, 1080)
    left, top, right, bottom = ppe.frame_around([(0.5, 0.1, 0.55, 0.9)], 1920, 1080)
    assert left < 960 and right > 1056 and top <= 108 and bottom >= 972
    assert 0.7 < (right - left) / (bottom - top) < 1.7
    left, top, right, bottom = ppe.frame_around([(0.0, 0.0, 0.02, 0.05)], 640, 360)
    assert 0 <= left < right <= 640 and 0 <= top < bottom <= 360
    assert ppe.frame_around([(0.1, 0.4, 0.9, 0.5)], 1000, 1000) == (0, 150, 1000, 750)


# The screen --------------------------------------------------------------------


@pytest.fixture
def site(tmp_path):
    from progress_verify.web import server
    from test_workbook_web import Client

    httpd, app = server(tmp_path / "data", 0)
    app.monitor.make_detector = Eyes
    app.monitor.make_ppe = Dresser
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield Client(httpd.server_address[1], app.token), app
    app.monitor.close()
    httpd.shutdown()
    httpd.server_close()


def test_setting_up_a_camera_from_the_screen(site, tmp_path):
    client, app = site
    snaps = tmp_path / "snaps"
    snaps.mkdir()
    yard().save(snaps / "one.jpg")
    assert "camera name may use" in client.post("/camera/save", name="../x", source=str(snaps))[1]
    assert "address, a video file or a folder" in client.post("/camera/save", name="gate", source="")[1]
    assert "must be from 0.5 to 60" in client.post("/camera/save", name="gate", source=str(snaps), every="0")[1]
    assert client.post("/camera/save", name="gate", source=str(snaps), preset="site")[1].startswith("/camera?name=gate")
    assert "already a camera" in client.post("/camera/save", name="gate", source="0")[1]
    assert [r["id"] for r in app.monitor.cameras()["gate"]["rules"]] == ["r1", "r2", "r3", "r4", "r5", "r6"]

    assert "no picture yet" in client.get("/area?name=gate&rule=r1")[1].lower()
    assert client.post("/camera/snapshot", name="gate")[1] == "/camera?name=gate"
    page = client.get("/camera?name=gate")[1]
    assert 'src="/picture?camera=gate&amp;file=latest.jpg"' in page and '<script src="/static/draw.js">' in page
    assert "Not running: draw the area" in page and "teach it what &#x27;dust net&#x27; looks like" not in page
    assert client.ask("GET", "/picture?camera=gate&file=latest.jpg")[2][:2] == b"\xff\xd8"

    status, headers, script = client.ask("GET", "/static/draw.js")
    assert status == 200 and headers["Content-Type"].startswith("text/javascript") and b"canvas" in script
    assert "script-src 'self';" in headers["Content-Security-Policy"] and "unsafe-inline'; img" in headers["Content-Security-Policy"]

    assert 'data-mode="area"' in client.get("/area?name=gate&rule=r4")[1]
    assert "at least three corners" in client.post("/rule/area", name="gate", rule="r4", points="[[0,0],[1,1]]")[1]
    assert "could not be read" in client.post("/rule/area", name="gate", rule="r4", points="[[0,0],[1]]")[1]
    client.post("/rule/area", name="gate", rule="r4", points="[[0,0],[1,0],[1,5]]")
    assert app.monitor.cameras()["gate"]["rules"][3]["area"] == [[0, 0], [1, 0], [1, 1]]
    assert "teach it what &#x27;dust net&#x27; looks like" in client.get("/camera?name=gate")[1]

    assert 'data-mode="teach"' in client.get("/teach?name=gate&thing=dust%20net")[1]
    assert "Click on the picture first" in client.post("/teach/save", name="gate", thing="dust net", yes="[]", no="[]")[1]
    assert "of the other kind" in client.post("/teach/save", name="gate", thing="dust net", yes="[[0.13,0.5]]", no="")[1]
    assert client.post("/teach/save", name="gate", thing="dust net", yes="", no="[[0.3,0.5]]")[1].endswith("msg=Saved.")
    assert "What it finds now" in client.get("/teach?name=gate&thing=dust%20net")[1]
    assert client.ask("GET", "/picture?camera=gate&file=teach-preview.jpg")[2][:2] == b"\xff\xd8"
    assert "Ready" in client.get("/camera?name=gate")[1]
    client.post("/teach/forget", name="gate", thing="dust net")
    assert app.monitor.lessons_for("gate").things() == []


def test_changing_rules_from_the_screen(site):
    client, app = site
    client.post("/camera/save", name="gate", source="rtsp://admin:hunter2@10.0.0.9/live")
    page = client.get("/camera?name=gate")[1]
    assert "admin:***@10.0.0.9" in page and "hunter2" not in page
    form = {"type": "crowd", "limit": "0", "minutes_crowd": "5", "minutes_idle": "99", "percent": "50", "thing": "x",
            "what": "vehicle", "sureness": "high", "hours": "09:00-18:00", "days": "mon-fri", "label": "Nobody in the pit"}
    assert client.post("/rule/add", name="gate", **form)[1].endswith("msg=Rule added.")
    rule = app.monitor.cameras()["gate"]["rules"][0]
    assert rule == {"type": "crowd", "label": "Nobody in the pit", "hours": "09:00-18:00", "days": "mon-fri",
                    "sureness": "high", "limit": 0, "minutes": 5, "id": "r1"}
    assert "Working hours must look like" in client.post("/rule/add", name="gate", type="seen", hours="night")[1]
    assert "short plain name" in client.post("/rule/add", name="gate", type="cover", thing="../x")[1]
    assert "must be from 1 to 99" in client.post("/rule/add", name="gate", type="cover", thing="birds", percent="100")[1]
    assert "Choose a kind" in client.post("/rule/add", name="gate", type="nothing")[1]
    assert 'value="Nobody in the pit"' in client.get("/rule?name=gate&rule=r1")[1]
    client.post("/rule/change", name="gate", rule="r1", label="Pit", limit="2", minutes="", hours="all day")
    assert app.monitor.cameras()["gate"]["rules"][0]["label"] == "Nobody in the pit"  # refused: wrong hours
    client.post("/rule/change", name="gate", rule="r1", label="Pit", limit="2", minutes="", hours="00:00-24:00", days="all")
    assert app.monitor.cameras()["gate"]["rules"][0]["limit"] == 2
    assert app.monitor.cameras()["gate"]["rules"][0]["minutes"] is None
    client.post("/rule/preset", name="gate", preset="poultry")
    client.post("/rule/preset", name="gate", preset="poultry")
    assert len(app.monitor.cameras()["gate"]["rules"]) == 7
    # The share of the usual has its own box: the box for "how much fills the area" is on the same form.
    client.post("/rule/add", name="gate", type="activity", usual="40", percent="70", minutes_activity="20", label="Quiet flock")
    quiet = app.monitor.cameras()["gate"]["rules"][-1]
    assert (quiet["percent"], quiet["minutes"]) == (40, 20)
    assert 'name="usual" type="number" min="1" max="99" value="40"' in client.get(f"/rule?name=gate&rule={quiet['id']}")[1]
    client.post("/rule/delete", name="gate", rule=quiet["id"])
    client.post("/rule/delete", name="gate", rule="r1")
    assert len(app.monitor.cameras()["gate"]["rules"]) == 6
    assert "No such rule" in client.post("/rule/delete", name="gate", rule="r1")[1]
    assert client.post("/camera/source", name="gate", source="rtsp://10.0.0.10/live", every="3")[1].endswith("msg=Address changed.")
    changed = app.monitor.cameras()["gate"]
    assert (changed["source"], changed["every"], len(changed["rules"])) == ("rtsp://10.0.0.10/live", 3.0, 6)
    client.post("/camera/delete", name="gate")
    assert app.monitor.cameras() == {}


def test_alerts_report_and_phone_settings_from_the_screen(site, monkeypatch):
    client, app = site
    client.post("/camera/save", name="gate", source="rtsp://10.0.0.9/live")
    app.monitor.add_rule("gate", {"type": "seen", "label": "<b>Intruder</b>"})
    runner = Runner(app.monitor, "gate", app.monitor.cameras()["gate"])
    watch(runner, NOON, 3)
    number = app.monitor.store.events()[0]["id"]
    assert client.post("/alert/feedback", id=str(number), value="false", back="/camera?name=gate")[1] == "/camera?name=gate"
    assert client.post("/alert/feedback", id=str(number), value="real", back="http://evil.example")[1] == "/cameras"
    client.post("/alert/feedback", id=str(number), value="false", back="/report?day=2026-12-28")
    report = client.get("/report?day=2026-12-28")[1]
    assert "&lt;b&gt;Intruder" in report and "<b>Intruder" not in report and "✓ False alarm" in report
    status, headers, data = client.ask("GET", "/report.csv?day=2026-12-28")
    assert status == 200 and "attachment" in headers["Content-Disposition"] and b"<b>Intruder</b>: a person seen,false" in data
    assert client.get("/report.csv?day=../x")[0] == 404
    assert "1 alert(s) today" not in client.get("/cameras")[1]  # that day is not today

    client.post("/settings/save", telegram_token="123:SECRET", telegram_chat="42", summary_at="7:30", keep_days="10")
    page = client.get("/settings")[1]
    assert "123:SECRET" not in page and "Alerts are sent by Telegram." in page and 'value="07:30"' in page
    client.post("/settings/save", telegram_chat="42")
    assert app.monitor.settings()["telegram_token"] == "123:SECRET"  # an empty box keeps it
    client.post("/settings/save", telegram_chat="42", remove_telegram_token="1")
    assert app.monitor.settings()["telegram_token"] == ""
    assert "start with http" in client.post("/settings/save", webhook="file:///etc/passwd")[1]
    assert "must be a number" in client.post("/settings/save", keep_days="0")[1]
    assert "Working hours must look like" in client.post("/settings/save", summary_at="morning")[1]
    assert "no phone alerts set up" in client.post("/settings/test")[1]
    assert "Save the bot key first" in client.post("/settings/chats")[1]


def test_a_spot_marked_false_is_not_flagged_again(site):
    client, app = site
    client.post("/camera/save", name="gate", source="rtsp://10.0.0.9/live")
    app.monitor.add_rule("gate", {"type": "seen", "label": "Intruder"})
    runner = Runner(app.monitor, "gate", app.monitor.cameras()["gate"])
    watch(runner, NOON, 3)
    first = app.monitor.store.events()[0]
    assert "False: ignore this spot" in client.get("/camera?name=gate")[1]
    where = client.post("/alert/feedback", id=str(first["id"]), value="ignore", back="/camera?name=gate")[1]
    assert where.startswith("/camera?name=gate") and "will be ignored" in where
    assert app.monitor.cameras()["gate"]["ignore"] == [[0.4, 0.3, 0.55, 0.9, "person"]]
    assert app.monitor.store.get(first["id"])["feedback"] == "false"
    watch(runner, NOON + timedelta(minutes=20), 5)
    assert len(app.monitor.store.events()) == 1  # the same thing in the same place
    app.monitor.detector().sees = [PERSON, Found("person", "person", 0.9, (0.1, 0.3, 0.25, 0.9))]  # and one elsewhere
    watch(runner, NOON + timedelta(minutes=30), 3)
    assert app.monitor.store.events()[0]["message"] == "Intruder: a person seen"
    assert "1 spot(s) are ignored" in client.get("/camera?name=gate")[1]
    client.post("/camera/unignore", name="gate")
    assert "ignore" not in app.monitor.cameras()["gate"]


def test_pictures_and_pages_cannot_be_misused(site):
    client, app = site
    client.post("/camera/save", name="gate", source="<script>alert(1)</script>")
    assert "<script>alert" not in client.get("/camera?name=gate")[1]
    for path in ("/picture?camera=..&file=cameras.jpg", "/picture?camera=gate&file=../../settings.json",
                 "/picture?camera=gate&file=nothing.jpg", "/picture?camera=gate%2F..&file=latest.jpg",
                 "/camera?name=nobody", "/area?name=gate&rule=r9", "/teach?name=gate&thing=../x", "/static/other.js"):
        assert client.get(path)[0] == 404, path
    for path in ("/camera/start", "/rule/add", "/teach/save", "/camera/delete"):
        assert "No such camera" in client.post(path, name="nobody", thing="birds")[1], path
    form = {"Content-Type": "application/x-www-form-urlencoded"}
    assert client.ask("POST", "/camera/delete", "name=gate&token=wrong", form)[0] == 403
    assert "gate" in app.monitor.cameras()


def test_a_second_start_only_opens_the_screen(site, tmp_path, monkeypatch, capsys):
    from progress_verify import web

    client, _ = site
    opened = []
    monkeypatch.setattr(web.webbrowser, "open", opened.append)
    assert web.serve(tmp_path / "other", client.port) == 0
    assert opened == [f"http://127.0.0.1:{client.port}/"] and "already running" in capsys.readouterr().out
    busy = ThreadingHTTPServer(("127.0.0.1", 0), Inbox)  # something else has the port
    threading.Thread(target=busy.serve_forever, daemon=True).start()
    assert web.serve(tmp_path / "other", busy.server_address[1], open_browser=False) == 2
    busy.shutdown()
    busy.server_close()


def test_the_report_of_another_day_is_empty_but_works(site):
    client, app = site
    assert "No camera" in client.get("/report?day=nonsense")[1]
    assert date.today().isoformat() in client.get("/report")[1]
