"""Camera watch: camera faults and movement, from a camera, a video file or a folder of snapshots.

It notices that the picture changed, not what changed. It does not recognise
people or theft."""

from __future__ import annotations

import csv
import io
import threading
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from pathlib import Path

try:
    import numpy as np
    from PIL import Image
except ImportError as exc:  # pragma: no cover
    raise ImportError("Camera watch needs 'pip install pillow numpy'") from exc

SIZE = (320, 240)
DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
IMAGE_TYPES = (".jpg", ".jpeg", ".png", ".bmp", ".webp")
ALERT_HEADER = ["time", "camera", "kind", "message", "picture"]
ACTIVITY_HEADER = ["hour", "camera", "minutes_watched", "minutes_with_movement"]


@dataclass
class Settings:
    name: str = "camera"
    source: str = ""
    every: float = 2.0  # seconds between looks
    hours: str = "08:00-18:00"  # working hours; movement outside them raises an alert
    days: str = "mon-sat"
    movement: float = 1.0  # percent of the watched area that must change
    zones: list[list[float]] = field(default_factory=list)  # [left, top, right, bottom] in percent
    offline_after: float = 60.0
    frozen_after: float = 120.0
    notify: str = ""  # web address that is sent the text of each alert


def parse_hours(text: str) -> tuple[time, time]:
    try:
        start, end = (part.strip() for part in text.split("-"))
        read = lambda t: time.max if t == "24:00" else datetime.strptime(t, "%H:%M").time()
        return read(start), read(end)
    except ValueError as exc:
        raise ValueError(f"Working hours must look like 08:00-18:00, not '{text}'") from exc


def parse_days(text: str) -> set[int]:
    days: set[int] = set()
    for part in text.casefold().replace(" ", "").split(","):
        if part in ("all", "daily"):
            return set(range(7))
        ends = [p[:3] for p in part.split("-")]
        if not part or len(ends) > 2 or any(e not in DAY_NAMES for e in ends):
            raise ValueError(f"Working days must look like mon-sat or mon,wed,fri, not '{text}'")
        first, last = DAY_NAMES.index(ends[0]), DAY_NAMES.index(ends[-1])
        days |= {(first + i) % 7 for i in range((last - first) % 7 + 1)}
    return days


def is_working(now: datetime, hours: tuple[time, time], days: set[int]) -> bool:
    start, end = hours
    at = now.time()
    if start <= end:
        return now.weekday() in days and start <= at < end
    if at >= start:  # a night shift belongs to the day it began
        return now.weekday() in days
    return at < end and (now - timedelta(days=1)).weekday() in days


@dataclass
class Alert:
    time: datetime
    camera: str
    kind: str  # offline, online, frozen, dark, blurred, moved, restored, movement
    message: str
    picture: str = ""


def _edges(gray: np.ndarray) -> np.ndarray:
    return np.abs(np.diff(gray, axis=0))[:, :-1] + np.abs(np.diff(gray, axis=1))[:-1, :]


def _sharpness(gray: np.ndarray) -> float:
    inner = 4 * gray[1:-1, 1:-1] - gray[:-2, 1:-1] - gray[2:, 1:-1] - gray[1:-1, :-2] - gray[1:-1, 2:]
    return float(inner.var())


def _alike(one: np.ndarray, two: np.ndarray) -> float:
    a, b = one - one.mean(), two - two.mean()
    size = float(np.sqrt((a * a).sum() * (b * b).sum()))
    return float((a * b).sum()) / size if size else 1.0


def _safe_cell(text: str) -> str:
    return "'" + text if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


def _append(path: Path, header: list[str], rows: list[list]) -> None:
    new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as handle:
        out = csv.writer(handle)
        if new:
            out.writerow(header)
        out.writerows(rows)


class Watcher:
    """Feed it pictures (or None when there is none) with the time; it returns the new alerts."""

    def __init__(self, settings: Settings, out: str | Path):
        self.settings = settings
        self.out = Path(out)
        (self.out / "pictures").mkdir(parents=True, exist_ok=True)
        self.hours, self.days = parse_hours(settings.hours), parse_days(settings.days)
        self.mask = self._zone_mask(settings.zones)
        self.started: datetime | None = None
        self.last_seen: datetime | None = None
        self.offline = False
        self.since: dict[str, datetime] = {}  # condition -> when it began
        self.raised: set[str] = set()
        self.previous: np.ndarray | None = None
        self.reference: np.ndarray | None = None  # edges of the normal view
        self.sharp = 0.0
        self.moves: list[datetime] = []
        self.last_after_hours: datetime | None = None
        self.hour: datetime | None = None
        self.looks = self.moving = 0
        self.daily: str = ""
        self.unwritten: dict[str, tuple[list[str], list[list]]] = {}  # file -> header, rows
        self.saved_latest: datetime | None = None

    @staticmethod
    def _zone_mask(zones: list) -> np.ndarray:
        height, width = SIZE[1] // 2, SIZE[0] // 2
        if not zones:
            return np.ones((height, width), dtype=bool)
        mask = np.zeros((height, width), dtype=bool)
        for zone in zones:
            left, top, right, bottom = (float(v) / 100 for v in zone)
            if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
                raise ValueError("A zone is left,top,right,bottom in percent, for example 0,30,100,100")
            mask[int(top * height) : int(np.ceil(bottom * height)), int(left * width) : int(np.ceil(right * width))] = True
        return mask

    def _sustain(self, condition: str, now: datetime, present: bool, seconds: float) -> str | None:
        """'start' once the condition has lasted, 'end' when a raised one is over."""
        if present:
            began = self.since.setdefault(condition, now)
            if condition not in self.raised and (now - began).total_seconds() >= seconds:
                self.raised.add(condition)
                return "start"
            return None
        self.since.pop(condition, None)
        if condition in self.raised:
            self.raised.discard(condition)
            return "end"
        return None

    def _alert(self, now: datetime, kind: str, message: str, image=None) -> Alert:
        picture = ""
        if image is not None:
            picture = f"{now:%Y%m%d-%H%M%S}-{kind}.jpg"
            small = image.convert("RGB")
            small.thumbnail((960, 960))
            small.save(self.out / "pictures" / picture, "JPEG", quality=80)
        alert = Alert(now, self.settings.name, kind, message, picture)
        self._log("alerts.csv", ALERT_HEADER,
                  [f"{now:%Y-%m-%d %H:%M:%S}", _safe_cell(alert.camera), kind, _safe_cell(message), picture])
        return alert

    def feed(self, image, now: datetime) -> list[Alert]:
        s = self.settings
        self.started = self.started or now
        self._count_hour(now)
        if image is None:
            quiet = (now - (self.last_seen or self.started)).total_seconds()
            if not self.offline and quiet >= s.offline_after:
                self.offline = True
                return [self._alert(now, "offline", f"No picture for {quiet:.0f} seconds")]
            return []
        alerts = []
        if self.offline:
            self.offline = False
            alerts.append(self._alert(now, "online", "Picture is back", image))
        self.last_seen = now

        gray = np.asarray(image.convert("L").resize(SIZE, Image.BILINEAR), dtype=np.float32)
        small = (gray[0::2, 0::2] + gray[1::2, 0::2] + gray[0::2, 1::2] + gray[1::2, 1::2]) / 4
        frozen = self.previous is not None and np.array_equal(small, self.previous)
        state = self._sustain("frozen", now, frozen, s.frozen_after)
        if state == "start":
            alerts.append(self._alert(now, "frozen", f"The picture has not changed at all for {s.frozen_after:.0f} seconds", image))
        elif state == "end":
            alerts.append(self._alert(now, "restored", "The picture is moving again", image))

        dark = bool(gray.mean() < 20 or gray.std() < 5)
        state = self._sustain("dark", now, dark, max(10, 3 * s.every))
        if state == "start":
            alerts.append(self._alert(now, "dark", "The picture is black or the lens is covered", image))
        elif state == "end":
            alerts.append(self._alert(now, "restored", "The picture can be seen again", image))

        moved = blurred = False
        if not dark:
            edges, sharp = _edges(gray), _sharpness(gray)
            if self.reference is None:
                self.reference, self.sharp = edges, sharp
            moved = _alike(edges, self.reference) < 0.35
            blurred = not moved and sharp < 0.25 * self.sharp
            state = self._sustain("moved", now, moved, max(30, 3 * s.every))
            if state == "start":
                alerts.append(self._alert(now, "moved", "The view changed a lot: camera moved, something in front of it, or a badly smeared lens", image))
            elif state == "end":
                alerts.append(self._alert(now, "restored", "The usual view is back", image))
            elif "moved" in self.raised and (now - self.since["moved"]).total_seconds() > 600:
                self.reference, self.sharp = edges, sharp  # it stayed: this is the view now
                self.raised.discard("moved")
                self.since.pop("moved")
                alerts.append(self._alert(now, "restored", "The changed view is now taken as the usual one", image))
                moved = False
            state = self._sustain("blurred", now, blurred, max(30, 3 * s.every))
            if state == "start":
                alerts.append(self._alert(now, "blurred", "The picture is blurred: check the lens", image))
            elif state == "end":
                alerts.append(self._alert(now, "restored", "The picture is sharp again", image))
            if not moved and not blurred:  # follow slow change: daylight, the work itself
                weight = min(1.0, s.every / 600)
                self.reference = (1 - weight) * self.reference + weight * edges
                self.sharp = (1 - weight) * self.sharp + weight * sharp

        movement = False
        if self.previous is not None and not dark and not moved:
            # A light switching on scales the whole picture: allow for that before comparing.
            gain = np.median((small + 1) / (self.previous + 1))
            change = (small + 1) - (self.previous + 1) * gain
            change -= np.median(change)
            share = float((np.abs(change) > 25)[self.mask].mean()) * 100
            movement = s.movement <= share < 60
        self.previous = small
        self.looks += 1
        self.moving += movement
        if movement:
            alerts += self._movement(now, image)
        self._keep(image, now)
        return alerts

    def _movement(self, now: datetime, image) -> list[Alert]:
        """One alert per visit: two moving looks close together, outside working hours."""
        if is_working(now, self.hours, self.days):
            self.moves = []
            return []
        window = max(10.0, 3 * self.settings.every)
        self.moves = [t for t in self.moves if (now - t).total_seconds() <= window] + [now]
        if len(self.moves) < 2:
            return []
        quiet = self.last_after_hours is None or (now - self.last_after_hours).total_seconds() > 300
        self.last_after_hours = now
        return [self._alert(now, "movement", "Movement outside working hours", image)] if quiet else []

    def _count_hour(self, now: datetime) -> None:
        hour = now.replace(minute=0, second=0, microsecond=0)
        if self.hour is not None and hour != self.hour:
            self.flush()
        self.hour = hour

    def _log(self, file: str, header: list[str], row: list | None = None) -> None:
        """Add a row. A file that is open in Excel is locked on Windows: keep the row and try again later."""
        if row is not None:
            self.unwritten.setdefault(file, (header, []))[1].append(row)
        for name, (head, rows) in list(self.unwritten.items()):
            try:
                _append(self.out / name, head, rows)
            except PermissionError:
                continue
            del self.unwritten[name]

    def close(self) -> None:
        """Write what is left when watching stops."""
        self.flush()
        self._log("", [])
        for name, (head, rows) in self.unwritten.items():
            _append(self.out / f"{Path(name).stem}-{datetime.now():%Y%m%d-%H%M%S}.csv", head, rows)
        self.unwritten = {}

    def flush(self) -> None:
        """Write the current hour's totals."""
        if self.hour is not None and self.looks:
            minutes = lambda looks: f"{min(60.0, looks * self.settings.every / 60):.1f}"
            self._log("activity.csv", ACTIVITY_HEADER,
                      [f"{self.hour:%Y-%m-%d %H:00}", _safe_cell(self.settings.name), minutes(self.looks), minutes(self.moving)])
        self.looks = self.moving = 0

    def _keep(self, image, now: datetime) -> None:
        """latest.jpg for the screen, and one picture a day as a record of the site."""
        day = f"{now:%Y-%m-%d}"
        if now.hour >= 12 and self.daily != day:
            self.daily = day
            picture = image.convert("RGB")
            picture.thumbnail((1280, 1280))
            picture.save(self.out / "pictures" / f"daily-{day}.jpg", "JPEG", quality=85)
        if self.saved_latest is None or (now - self.saved_latest).total_seconds() >= 10:
            self.saved_latest = now
            picture = image.convert("RGB")
            picture.thumbnail((640, 640))
            picture.save(self.out / "latest.jpg", "JPEG", quality=75)


# Sources -------------------------------------------------------------------


class FolderSource:
    """A folder a camera or recorder drops snapshots into."""

    def __init__(self, folder: Path):
        self.folder, self.seen = folder, None

    def read(self):
        files = [p for p in self.folder.iterdir() if p.suffix.casefold() in IMAGE_TYPES]
        if not files:
            return None
        newest = max(files, key=lambda p: p.stat().st_mtime_ns)
        stamp = (newest.name, newest.stat().st_mtime_ns)
        if stamp == self.seen:
            return None
        try:
            with Image.open(newest) as image:
                image.load()
                picture = image.copy()
        except (OSError, SyntaxError, ValueError):
            return None  # probably still being written: try again
        self.seen = stamp
        return picture


class SnapshotSource:
    """A web address that returns one picture each time, as most network cameras have."""

    def __init__(self, url: str):
        parts = urllib.parse.urlsplit(url)
        handlers = []
        if parts.username:
            url = urllib.parse.urlunsplit(parts._replace(netloc=parts.netloc.rsplit("@", 1)[1]))
            passwords = urllib.request.HTTPPasswordMgrWithDefaultRealm()
            passwords.add_password(None, url, urllib.parse.unquote(parts.username), urllib.parse.unquote(parts.password or ""))
            handlers = [urllib.request.HTTPBasicAuthHandler(passwords), urllib.request.HTTPDigestAuthHandler(passwords)]
        self.url = url
        self.continuous = False  # set when the address turns out to give video, not pictures
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), *handlers)

    def read(self):
        try:
            with self.opener.open(self.url, timeout=10) as response:
                kind = response.headers.get_content_type()
                if kind.startswith(("multipart/", "video/")) or "mpegurl" in kind:
                    self.continuous = True
                    return None
                data = response.read(20_000_000)
            image = Image.open(io.BytesIO(data))
            image.load()
            return image
        except (OSError, SyntaxError, ValueError):
            return None


def _cv2():
    try:
        import cv2
    except ImportError as exc:
        from .cameras.detect import not_loaded

        raise ValueError(not_loaded("opencv-python-headless", exc)) from exc
    return cv2


class StreamSource:
    """A live stream (RTSP and the like) or a webcam number. A thread keeps only the newest picture."""

    def __init__(self, address: str, stop: threading.Event):
        self.cv2 = _cv2()
        self.address = int(address) if address.isdigit() else address
        self.stop = stop
        self.latest = None
        self.lock = threading.Lock()
        threading.Thread(target=self._grab, daemon=True).start()

    def _grab(self):
        capture = None
        while not self.stop.is_set():
            if capture is None or not capture.isOpened():
                capture = self.cv2.VideoCapture(self.address)
            ok, frame = capture.read()
            if ok:
                with self.lock:
                    self.latest = frame
            else:
                capture.release()
                capture = None
                self.stop.wait(5)
        if capture is not None:
            capture.release()

    def read(self):
        with self.lock:
            frame, self.latest = self.latest, None
        return None if frame is None else Image.fromarray(frame[:, :, ::-1])


def video_frames(path: Path, every: float) -> Iterator[tuple[float, object]]:
    """(seconds into the recording, picture), one every `every` seconds."""
    cv2 = _cv2()
    capture = cv2.VideoCapture(str(path))
    rate = capture.get(cv2.CAP_PROP_FPS) or 0
    if not capture.isOpened() or rate <= 0:
        raise ValueError(f"{path.name}: not a readable video")
    step, index, due = max(1.0, rate * every), 0, 0.0
    while capture.grab():
        if index >= due:
            ok, frame = capture.retrieve()
            if ok:
                yield index / rate, Image.fromarray(frame[:, :, ::-1])
            due += step
        index += 1
    capture.release()


class HttpSource:
    """A web address: one picture each time, or else continuous video."""

    def __init__(self, url: str, stop: threading.Event):
        self.url, self.stop = url, stop
        self.pictures, self.video = SnapshotSource(url), None

    def read(self):
        if self.video is None:
            image = self.pictures.read()
            if not self.pictures.continuous:
                return image
            self.video = StreamSource(self.url, self.stop)
        return self.video.read()


def open_source(address: str, stop: threading.Event):
    path = Path(address).expanduser()
    if address.isdigit():
        return StreamSource(address, stop)
    scheme = urllib.parse.urlsplit(address).scheme.casefold()
    if scheme in ("http", "https"):
        return HttpSource(address, stop)
    if scheme in ("rtsp", "rtsps", "rtmp"):
        return StreamSource(address, stop)
    if path.is_dir():
        return FolderSource(path)
    if path.is_file():
        return path
    raise ValueError(f"'{address}' is not a camera address, a video file or a folder")


def send_note(url: str, text: str) -> None:
    """Post the alert text (never a picture) to the address the user gave."""
    def post():
        try:
            request = urllib.request.Request(url, data=text.encode(), headers={"Content-Type": "text/plain; charset=utf-8"})
            urllib.request.urlopen(request, timeout=10).close()
        except (OSError, ValueError) as exc:
            print(f"Alert could not be sent: {exc}")

    threading.Thread(target=post, daemon=True).start()


def run(
    settings: Settings, out: str | Path, stop: threading.Event | None = None,
    start: datetime | None = None, on_alert: Callable[[Alert], None] | None = None,
) -> int:
    """Watch until stopped, or to the end of a video file. Returns the number of alerts."""
    stop = stop or threading.Event()
    watcher = Watcher(settings, out)
    source = open_source(settings.source, stop)
    count = 0

    def take(alerts):
        nonlocal count
        for alert in alerts:
            count += 1
            if settings.notify and alert.kind not in ("online", "restored"):
                send_note(settings.notify, f"{alert.camera}: {alert.message} ({alert.time:%d %b %H:%M})")
            if on_alert:
                on_alert(alert)

    try:
        if isinstance(source, Path):  # a recording: its own clock, as fast as it can be read
            begin = start or datetime.fromtimestamp(source.stat().st_mtime)
            for offset, image in video_frames(source, settings.every):
                if stop.is_set():
                    break
                take(watcher.feed(image, begin + timedelta(seconds=offset)))
        else:
            while not stop.is_set():
                take(watcher.feed(source.read(), datetime.now()))
                stop.wait(settings.every)
    finally:
        watcher.close()
        stop.set()
    return count
