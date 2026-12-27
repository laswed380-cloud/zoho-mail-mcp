"""Runs the cameras: looks, applies the rules, keeps what happened and sends alerts."""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path

from PIL import Image, ImageDraw

from ..watch import Alert, Settings, Watcher, open_source, parse_hours, video_frames
from . import detect, ppe, rules
from .notify import Sender
from .presets import PRESETS
from .store import Store
from .teach import Lessons, cv

PICTURE_EVERY = 3  # seconds between saves of the latest picture
PPE_WAIT = f"Getting the helmet and vest checker ready (a {ppe.MEGABYTES} MB download the first time)."
COUNT_EVERY = 30  # seconds of watching gathered before writing it down


class Health(Watcher):
    """The camera-fault checks of the plain camera watch, without its own files."""

    def __init__(self, name: str, folder: Path, every: float):
        super().__init__(Settings(name=name, every=every, hours="00:00-24:00", days="all", movement=1000), folder)

    def _alert(self, now, kind, message, image=None):
        return Alert(now, self.settings.name, kind, message)

    def _log(self, *args) -> None:
        pass

    def _keep(self, image, now) -> None:
        pass

    @property
    def unusable(self) -> bool:
        """Rules must not judge a picture that is black, stuck or pointing elsewhere."""
        return "dark" in self.since or bool(self.raised & {"frozen", "moved"})


def keep_awake(on: bool) -> None:
    """Ask Windows not to go to sleep while cameras are being watched."""
    if os.name == "nt":
        import ctypes

        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | (0x00000001 if on else 0))


def draw(image: Image.Image, area: list | None, boxes: list, mask) -> Image.Image:
    """The picture of an alert: the area in yellow and what was found in red."""
    picture = image.convert("RGB")
    picture.thumbnail((1280, 1280))
    wide, high = picture.size
    if mask is not None:
        colour = Image.new("RGB", picture.size, (230, 40, 40))
        cover = Image.fromarray(mask.astype("uint8") * 140).resize(picture.size, Image.NEAREST)
        picture = Image.composite(colour, picture, cover)
    pen = ImageDraw.Draw(picture)
    if area:
        pen.line([(x * wide, y * high) for x, y in area + area[:1]], fill=(255, 210, 0), width=3)
    for found in boxes:
        left, top, right, bottom = found.box
        pen.rectangle([left * wide, top * high, right * wide, bottom * high], outline=(235, 30, 30), width=3)
        pen.text((left * wide + 3, max(0, top * high - 12)), found.name, fill=(235, 30, 30))
    return picture


class Runner:
    """One camera."""

    def __init__(self, monitor: "Monitor", name: str, spec: dict):
        self.monitor, self.name = monitor, name
        self.source = spec["source"]
        self.every = float(spec.get("every") or 2)
        self.folder = monitor.folder / name
        (self.folder / "pictures").mkdir(parents=True, exist_ok=True)
        self.health = Health(name, self.folder, self.every)
        self.lessons = monitor.lessons_for(name)
        self.rules: list[rules.Rule] = []
        self.ignored: list = []
        self.version = None
        self.status = "starting"
        self.problem = ""
        self.saved: datetime | None = None
        self.looked: datetime | None = None
        self.seen_seconds = self.blind_seconds = 0.0
        self.number = 0
        self.told: float | None = None  # when the phone was last told that something is wrong
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._work, daemon=True)

    def refresh(self) -> None:
        """Take up changed rules without stopping the camera; unchanged rules keep their memory."""
        version = self.monitor.version
        if version == self.version:
            return
        self.version = version
        old = {(r.id, json.dumps(r.spec, sort_keys=True)): r for r in self.rules}
        camera = self.monitor.cameras().get(self.name, {})
        self.ignored = camera.get("ignore", [])
        wanted = camera.get("rules", [])
        self.rules = [old.get((s.get("id", ""), json.dumps(s, sort_keys=True))) or self._new(s) for s in wanted]

    def _new(self, spec: dict) -> rules.Rule:
        rule = rules.make(spec, self.every)
        if isinstance(rule, rules.Activity):
            rule.notebook = self.monitor.store.notebook(self.name, rule.key())
        if isinstance(rule, rules.Visit):
            last = self.monitor.store.last(self.name, rule.label, "visit")
            if last:
                rule.remember(last)
        return rule

    def trouble(self, what: str) -> None:
        """Something stops the rules being checked: show it, and tell the phone at most once an hour."""
        self.problem = what
        if self.told is None or time.monotonic() - self.told >= 3600:
            self.told = time.monotonic()
            self.monitor.sender.send(0, self.name, f"{self.name}: not everything is being checked. {what}", None)

    def look(self, image: Image.Image | None, now: datetime) -> None:
        self.refresh()
        for alert in self.health.feed(image, now):
            kind = "note" if alert.kind in ("online", "restored") else "alert"
            self.record("Camera", rules.Event(kind, alert.message), image, now, None)
        usable = image is not None and not self.health.unusable
        self.status = "watching" if usable else "no picture" if image is None else "picture cannot be judged"
        # The time since the last look, but never counting a long stall as watched.
        seconds = self.every if self.looked is None else min(max((now - self.looked).total_seconds(), 0.0), 5 * self.every)
        self.looked = now
        if usable:
            self.seen_seconds += seconds
        else:
            self.blind_seconds += seconds
        if self.seen_seconds + self.blind_seconds >= COUNT_EVERY:
            self.count(now)
        taught = self.lessons.things()
        ready = [r for r in self.rules if not r.missing(taught)]
        found = None
        self.problem = ""
        if usable and any(isinstance(r, rules.Ppe) and r.active(now) for r in ready) and self.monitor.ppe() is None:
            if self.monitor.ppe_error:
                self.trouble(self.monitor.ppe_error)
            else:
                self.problem = PPE_WAIT
        if usable and any(r.looks_for_people and r.active(now) for r in ready):
            detector = self.monitor.detector()
            if detector is None:
                self.trouble(self.monitor.detector_error)
            else:
                found = [f for f in detector(image) if not any(f.kind == spot[4] and detect.overlap(f.box, spot[:4]) > 0.6
                                                                for spot in self.ignored)]
        checked: dict = {}

        def wearing(people: list) -> list | None:
            checker = self.monitor.ppe()
            if checker is None:
                return None
            around = tuple(f.box for f in people)
            if around not in checked:  # two rules watching the same people share one check
                checked[around] = [w for w in checker(image, list(around)) if not any(
                    spot[4] == "ppe" and detect.overlap(w.box, spot[:4]) > 0.6 for spot in self.ignored)]
            return checked[around]

        seen = rules.Look(now, image if usable else None, found, self.lessons.model, seconds, wearing)
        for rule in ready:
            try:
                events = rule.step(seen)
            except Exception as exc:  # one broken rule must not stop the others
                self.trouble(f"{rule.label}: {exc}")
                continue
            for event in events:
                self.record(rule.label, event, image, now, rule.area)
        if image is not None and (self.saved is None or not 0 <= (now - self.saved).total_seconds() < PICTURE_EVERY):
            self.saved = now
            self.save_latest(image)

    def save_latest(self, image: Image.Image) -> None:
        picture = image.convert("RGB")
        picture.thumbnail((960, 960))
        part = self.folder / "latest.part"
        picture.save(part, "JPEG", quality=80)
        try:
            os.replace(part, self.folder / "latest.jpg")
        except PermissionError:  # Windows: the screen is reading it just now
            pass

    def record(self, label: str, event: rules.Event, image, now: datetime, area) -> None:
        picture, number = "", 0
        try:
            if image is not None and event.kind in ("alert", "visit", "note"):
                self.number += 1
                file = f"{now:%Y%m%d-%H%M%S}-{self.number}.jpg"
                draw(image, area, event.boxes, event.mask).save(self.folder / "pictures" / file, "JPEG", quality=82)
                picture = file
            number = self.monitor.store.add(now, self.name, label, event.kind, event.message, picture,
                                            [[*(round(v, 4) for v in f.box), f.kind] for f in event.boxes])
        finally:  # the phone is told even when the computer cannot save it
            if event.kind == "alert":
                text = f"{self.name}: {event.message} ({now:%d %b %H:%M})"
                self.monitor.sender.send(number, self.name, text, self.folder / "pictures" / picture if picture else None)

    def count(self, now: datetime) -> None:
        if self.seen_seconds:
            self.monitor.store.count(self.name, now, self.seen_seconds, blind=False)
        if self.blind_seconds:
            self.monitor.store.count(self.name, now, self.blind_seconds, blind=True)
        self.seen_seconds = self.blind_seconds = 0.0

    def _work(self) -> None:
        last = datetime.now()
        try:
            source = open_source(self.source, self.stop)
            if isinstance(source, Path):  # a recording: read as fast as possible, on its own clock
                cv2 = cv()
                clip = cv2.VideoCapture(str(source))
                length = clip.get(cv2.CAP_PROP_FRAME_COUNT) / (clip.get(cv2.CAP_PROP_FPS) or 25)
                clip.release()
                begin = datetime.fromtimestamp(source.stat().st_mtime) - timedelta(seconds=max(0, length))
                for offset, image in video_frames(source, self.every):
                    if self.stop.is_set():
                        break
                    last = begin + timedelta(seconds=offset)
                    self.look(image, last)
                self.status = "finished: the end of the video file"
                if not self.stop.is_set():
                    self.monitor.finished(self.name)
            else:
                while not self.stop.is_set():
                    started = time.monotonic()
                    last = datetime.now()
                    try:
                        self.look(source.read(), last)
                    except Exception as exc:  # a full disk, a locked file: keep watching, and say so
                        self.status = "watching, with a fault"
                        self.trouble(f"{type(exc).__name__}: {exc}")
                        self.stop.wait(5)
                    self.stop.wait(max(0.2, self.every - (time.monotonic() - started)))
                self.status = "stopped"
        except Exception as exc:  # shown on the screen
            self.status = f"stopped: {exc}"
        finally:
            try:
                self.count(last)
            except Exception as exc:
                self.problem = f"Watching time could not be saved: {exc}"


class Monitor:
    """All the saved cameras, their rules and the threads watching them."""

    def __init__(self, data: Path, make_detector: Callable | None = None, make_ppe: Callable | None = None):
        self.data = data
        self.folder = data / "cameras"
        self.folder.mkdir(parents=True, exist_ok=True)
        self.file = data / "cameras.json"
        self.settings_file = data / "settings.json"
        self.store = Store(data / "watch.db")
        self.sender = Sender(self.settings, lambda event, result: self.store.mark(event, "sent", result), time.monotonic)
        self.lock = threading.RLock()
        self.running: dict[str, Runner] = {}
        self.lessons: dict[str, Lessons] = {}
        self.version = 0
        self.make_detector = make_detector or (lambda: detect.Detector(detect.fetch_model(data / "models")))
        self._detector = None
        self.detector_error = ""
        self.detector_tried: float | None = None
        self.detector_lock = threading.Lock()
        self.make_ppe = make_ppe or self._make_ppe
        self._ppe = None
        self.ppe_error = ""
        self.ppe_tried: float | None = None
        self.ppe_thread: threading.Thread | None = None
        self.ppe_lock = threading.Lock()
        self.closing = threading.Event()
        self.purged: date | None = None

    # Saved cameras and rules ------------------------------------------------

    def cameras(self) -> dict[str, dict]:
        with self.lock:
            try:
                return json.loads(self.file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return {}

    def _write(self, path: Path, value: dict) -> None:
        part = path.with_suffix(".part")
        part.write_text(json.dumps(value, indent=1), encoding="utf-8")
        os.replace(part, path)

    def _change(self, name: str, edit: Callable[[dict], None]) -> None:
        with self.lock:
            cameras = self.cameras()
            if name not in cameras:
                raise ValueError("No such camera")
            edit(cameras[name])
            self._write(self.file, cameras)
            self.version += 1

    def save_camera(self, name: str, source: str, every: float = 2.0, preset: str = "") -> None:
        if not name or name != Path(name).name or name in (".", ".."):
            raise ValueError("Give the camera a plain name")
        if not source:
            raise ValueError("Give the camera's address, a video file or a folder")
        if not 0.5 <= every <= 60:
            raise ValueError("Seconds between looks must be from 0.5 to 60")
        with self.lock:
            cameras = self.cameras()
            camera = cameras.get(name, {"rules": [], "on": False})
            if camera.get("source", source) != source:  # the old picture and ignored spots belong to the old view
                camera.pop("ignore", None)
                self.store.forget_movement(name)  # what is usual was learnt on the old view
                for file in ("latest.jpg", "teach-shot.jpg", "teach-preview.jpg"):
                    (self.folder / name / file).unlink(missing_ok=True)
            camera.update(source=source, every=every)
            cameras[name] = camera
            self._write(self.file, cameras)
            self.version += 1
        if preset:
            self.add_preset(name, preset)

    def delete_camera(self, name: str) -> None:
        self.stop(name)
        with self.lock:
            cameras = self.cameras()
            if cameras.pop(name, None) is None:
                return
            self._write(self.file, cameras)
            self.version += 1
            # A new camera with this name must not inherit the old one's teaching or picture.
            self.lessons.pop(name, None)
            self.store.forget_movement(name)
            shutil.rmtree(self.folder / name / "teach", ignore_errors=True)
            for file in ("latest.jpg", "teach-shot.jpg", "teach-preview.jpg"):
                (self.folder / name / file).unlink(missing_ok=True)

    def not_set_up(self, name: str) -> list[str]:
        """Rules of a camera that are not running yet, each with what it still needs."""
        taught = self.lessons_for(name).things()
        waiting = []
        for spec in self.cameras().get(name, {}).get("rules", []):
            rule = rules.make(spec, 2)
            if missing := rule.missing(taught):
                waiting.append(f"{rule.label} ({missing})")
            elif isinstance(rule, rules.Ppe) and self._ppe is None and not ppe.files_there(self.data / "models"):
                waiting.append(f"{rule.label} (the helmet and vest checker is not downloaded yet)")
        return waiting

    def add_rule(self, name: str, spec: dict) -> str:
        rules.make(spec, 2)  # refuses a wrong rule before it is saved

        def edit(camera: dict) -> None:
            used = [int(r["id"][1:]) for r in camera.get("rules", [])]
            spec["id"] = f"r{max(used, default=0) + 1}"
            camera.setdefault("rules", []).append(spec)

        self._change(name, edit)
        return spec["id"]

    def add_preset(self, name: str, preset: str) -> None:
        if preset not in PRESETS:
            raise ValueError("No such ready-made set")
        have = {r.get("label") for r in self.cameras().get(name, {}).get("rules", [])}
        for spec in PRESETS[preset][1]:
            if spec["label"] not in have:
                self.add_rule(name, dict(spec))

    def remove_rule(self, name: str, rule: str) -> None:
        self._change(name, lambda camera: camera.update(rules=[r for r in camera.get("rules", []) if r["id"] != rule]))

    def change_rule(self, name: str, rule: str, values: dict) -> None:
        def edit(camera: dict) -> None:
            for spec in camera.get("rules", []):
                if spec["id"] == rule:
                    new = {**spec, **values}
                    rules.make(new, 2)
                    spec.update(new)
                    return
            raise ValueError("No such rule")

        self._change(name, edit)

    def ignore(self, event: int) -> int:
        """Never again take what caused this event for a person or vehicle in that very spot."""
        row = self.store.get(event)
        spots = json.loads(row["boxes"]) if row and row["boxes"] else []
        if spots:
            self._change(row["camera"], lambda camera: camera.update(ignore=(camera.get("ignore", []) + spots)[-50:]))
        return len(spots)

    def clear_ignored(self, name: str) -> None:
        self._change(name, lambda camera: camera.pop("ignore", None))

    # Settings, teaching, detector --------------------------------------------

    def settings(self) -> dict:
        with self.lock:  # Windows cannot replace a file while it is being read
            try:
                return json.loads(self.settings_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return {}

    def save_settings(self, values: dict) -> None:
        with self.lock:
            settings = {**self.settings(), **values}
            if settings.get("summary_at"):  # written as 08:00 so that times compare correctly
                settings["summary_at"] = f"{parse_hours(settings['summary_at'] + '-24:00')[0]:%H:%M}"
            self._write(self.settings_file, settings)

    def lessons_for(self, name: str) -> Lessons:
        with self.lock:
            if name not in self.lessons:
                self.lessons[name] = Lessons(self.folder / name / "teach")
            return self.lessons[name]

    def detector(self):
        """The person detector, or None with the reason in detector_error. Tried again after a minute."""
        with self.detector_lock:
            if self._detector is None and (self.detector_tried is None or time.monotonic() - self.detector_tried >= 60):
                try:
                    self._detector = self.make_detector()
                    self.detector_error = ""
                except Exception as exc:
                    self.detector_error = str(exc)
                    self.detector_tried = time.monotonic()
            return self._detector

    def ppe(self):
        """The helmet and vest checker, or None while it is being got ready or with the reason in ppe_error.

        The first time it is a large download, so that happens beside the cameras, not in them.
        A download that did not work is tried again after five minutes."""
        with self.ppe_lock:
            due = self.ppe_tried is None or time.monotonic() - self.ppe_tried >= 300
            if self._ppe is None and due and not (self.ppe_thread and self.ppe_thread.is_alive()):
                self.ppe_thread = threading.Thread(target=self._load_ppe, daemon=True)
                self.ppe_thread.start()
            return self._ppe

    def _make_ppe(self):
        ppe.fetch(self.data / "models")
        return ppe.Checker(self.data / "models")

    def _load_ppe(self) -> None:
        try:
            checker = self.make_ppe()
        except Exception as exc:
            with self.ppe_lock:
                self.ppe_error, self.ppe_tried = str(exc), time.monotonic()
        else:
            with self.ppe_lock:
                self._ppe, self.ppe_error = checker, ""

    # Running -----------------------------------------------------------------

    def is_running(self, name: str) -> bool:
        return name in self.running and self.running[name].thread.is_alive()

    def status(self, name: str) -> str:
        return self.running[name].status if name in self.running else "stopped"

    def start(self, name: str) -> None:
        with self.lock:
            spec = self.cameras().get(name)
            if spec is None:
                raise ValueError("No such camera")
            self._change(name, lambda camera: camera.update(on=True))
            if not self.is_running(name):
                runner = self.running[name] = Runner(self, name, spec)
                runner.thread.start()

    def stop(self, name: str, remember: bool = True) -> None:
        with self.lock:
            runner = self.running.pop(name, None)
            if remember and name in self.cameras():
                self._change(name, lambda camera: camera.update(on=False))
        if runner:
            runner.stop.set()
            runner.thread.join(timeout=20)

    def finished(self, name: str) -> None:
        """A video file has been read to the end: do not read it again at the next start."""
        with self.lock:
            if name in self.cameras():
                self._change(name, lambda camera: camera.update(on=False))

    def start_saved(self) -> None:
        """Take up watching again after the computer or the program was restarted."""
        for name, spec in self.cameras().items():
            if spec.get("on"):
                self.start(name)
        threading.Thread(target=self._housekeeping, daemon=True).start()

    def close(self) -> None:
        self.closing.set()
        for name in list(self.running):
            self.stop(name, remember=False)
        self.sender.close()
        self.store.close()

    # Daily work ---------------------------------------------------------------

    def _housekeeping(self) -> None:
        while not self.closing.wait(30):
            try:
                keep_awake(any(self.is_running(name) for name in list(self.running)))
                self.tidy(datetime.now())
            except Exception as exc:
                print(f"Daily tidy-up did not work: {exc}")

    def tidy(self, now: datetime) -> None:
        settings = self.settings()
        if self.purged != now.date():
            self.purged = now.date()
            keep = int(settings.get("keep_days") or 30)
            for camera, picture in self.store.purge(now - timedelta(days=keep)):
                (self.folder / camera / "pictures" / Path(picture).name).unlink(missing_ok=True)
            # What is usual needs the last week, however short the pictures are kept.
            self.store.forget_movement(before=now - timedelta(days=max(keep, rules.USUAL_DAYS + 1)))
        at = settings.get("summary_at")
        if at and f"{now:%H:%M}" >= at and settings.get("summary_sent") != f"{now:%Y-%m-%d}":
            self.save_settings({"summary_sent": f"{now:%Y-%m-%d}"})
            self.sender.send(0, "daily summary", self.summary(now.date() - timedelta(days=1)), None)

    def movement(self, name: str, day: date) -> list[str]:
        """How much moved that day against the days before, for each rule that learns what is usual."""
        camera = self.cameras().get(name, {})
        said = []
        for spec in camera.get("rules", []):
            if spec.get("type") != "activity":
                continue
            rule = rules.make(spec, float(camera.get("every") or 2))
            rule.notebook = self.store.notebook(name, rule.key())
            if (ratio := rule.day_ratio(day)) is not None:
                said.append(f"{rule.label}: movement was {ratio:.0%} of the usual")
        return said

    def summary(self, day: date) -> str:
        """The day in a few lines, so that no message is not mistaken for no problem."""
        events = self.store.events(day=f"{day:%Y-%m-%d}", limit=2000)[::-1]
        alerts = [e for e in events if e["kind"] == "alert"]
        watched = self.store.watched(f"{day:%Y-%m-%d}")
        cameras = self.cameras()
        running = sum(1 for name in cameras if self.is_running(name))
        lines = [f"Site checks, {day:%d %b}: {running} of {len(cameras)} cameras watching now."]
        # What was not watched comes first: a long message may be cut short at the end.
        for name in cameras:
            seen, blind = watched.get(name, (0.0, 0.0))
            lines.append(f"{name}: watched {seen:.1f} h" + (f", no usable picture {blind:.1f} h" if blind >= 0.1 else ""))
            lines += [f"NOT SET UP: {name}: {text}" for text in self.not_set_up(name)]
            lines += [f"{name}: {text}" for text in self.movement(name, day)]
        lines += [f"NOT CHECKED: {e['camera']}: {e['message']}" for e in events if e["kind"] == "unchecked"][:10]
        lines.append(f"Alerts: {len(alerts)} ({sum(1 for e in alerts if e['feedback'] == 'false')} marked false).")
        lines += [f"- {e['time'][11:16]} {e['camera']}: {e['message']}" for e in alerts[:15]]
        lines += [f"Done: {e['camera']}: {e['message']}" for e in events if e["kind"] == "done"][:15]
        return "\n".join(lines)
