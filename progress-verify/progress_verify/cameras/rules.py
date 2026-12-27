"""The rules: what should, or should not, be seen in an area, and when.

A rule is given one look at a time and returns what it has to say. It keeps no
files and reads no clock, so the same pictures and times give the same answers."""

from __future__ import annotations

import hashlib
import json
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

import numpy as np
from PIL import Image

from ..watch import is_working, parse_days, parse_hours
from .detect import Found
from .teach import Model, cv

SURENESS = {"low": 0.65, "normal": 0.5, "high": 0.35}
SURE = 0.8  # one look is enough for a person or vehicle this clear
SEEN = {"person": ("a person", "people"), "vehicle": ("a vehicle", "vehicles"), "animal": ("an animal", "animals")}
WEAR = {"both": ("helmet", "vest"), "helmet": ("helmet",), "vest": ("vest",)}
CHECK_EVERY = 5.0  # seconds between checks of what people wear: it takes more work than finding them
USUAL_DAYS, NEEDED_DAYS, AROUND = 7, 3, 10  # days looked back; days needed; minutes either side of a time of day
STILL = 0.003  # where this little usually moves (as when birds sleep in the dark) there is nothing to miss
# type -> (name on the screen, what it needs before it can run)
TYPES = {
    "seen": ("Nobody should be here", ""),
    "visit": ("Someone must come here", ""),
    "crowd": ("Not more than so many people", ""),
    "idle": ("Something must keep moving here", "area"),
    "cover": ("How much of the area something fills", "area teach"),
    "ppe": ("Helmet and vest must be worn", ""),
    "activity": ("Much less movement than usual", ""),
}


@dataclass
class Look:
    now: datetime
    image: Image.Image | None  # None when there is no picture that can be judged
    found: list[Found] | None = None  # None when the person detector did not run
    lesson: Callable[[str], Model | None] = lambda thing: None
    seconds: float = 2.0  # how much watching this look stands for
    # What the given people wear (ppe.Worker), or None while the checker is not ready.
    wearing: Callable[[list[Found]], list | None] = lambda people: None


@dataclass
class Event:
    kind: str  # alert, visit (someone came), done, unchecked
    message: str
    boxes: list = field(default_factory=list)
    mask: np.ndarray | None = None  # part of the picture to colour in


def window_of(now: datetime, hours: tuple, days: set[int]) -> tuple[datetime, datetime] | None:
    """Start and end of the set hours that `now` falls in. A night belongs to the day it began."""
    start, end = hours
    for day in (now.date(), now.date() - timedelta(days=1)):
        begin = datetime.combine(day, start)
        finish = datetime.combine(day if end > start else day + timedelta(days=1), end)
        if begin <= now < finish and day.weekday() in days:
            return begin, finish
    return None


def inside(point: tuple[float, float], area: list | None) -> bool:
    if not area:
        return True
    x, y = point
    crossed = False
    for (x1, y1), (x2, y2) in zip(area, area[1:] + area[:1]):
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            crossed = not crossed
    return crossed


def standing_in(box: tuple, area: list | None) -> bool:
    """Is the bottom middle of the box, where the feet are, inside the area?"""
    return inside(((box[0] + box[2]) / 2, min(box[3], 0.999)), area)


def area_mask(area: list | None, wide: int, high: int) -> np.ndarray:
    if not area:
        return np.ones((high, wide), dtype=bool)
    mask = np.zeros((high, wide), dtype=np.uint8)
    cv().fillPoly(mask, [np.array([[x * wide, y * high] for x, y in area], dtype=np.int32)], 1)
    return mask.astype(bool)


class Latch:
    """Turns a flickering yes/no into one alert.

    It alerts when the answer was yes in `need` of the last `of` looks (one look is
    enough when very sure) and, with `hold` set, in most looks of the last `hold`
    seconds. It does not alert again until the answer has been no for `clear`
    seconds, nor within `gap` seconds of its last alert."""

    def __init__(self, hold: float = 0.0, clear: float = 60.0, gap: float = 300.0, need: int = 2, of: int = 3):
        self.hold, self.clear, self.gap, self.need, self.of = hold, clear, gap, need, of
        self.reset()
        self.last_alert: datetime | None = None

    def reset(self) -> None:
        self.recent: list[bool] = []
        self.window: deque[tuple[datetime, bool]] = deque()
        self.since: datetime | None = None
        self.last_yes: datetime | None = None
        self.raised = False

    def update(self, now: datetime, yes: bool, sure: bool = False) -> bool:
        self.since = self.since or now
        self.recent = (self.recent + [yes])[-self.of :]
        self.window.append((now, yes))
        while (now - self.window[0][0]).total_seconds() > self.hold:
            self.window.popleft()
        if yes:
            self.last_yes = now
        elif self.last_yes is None or (now - self.last_yes).total_seconds() >= self.clear:
            self.raised = False
        if not yes or self.raised or (sum(self.recent) < self.need and not sure):
            return False
        if self.hold and ((now - self.since).total_seconds() < self.hold
                          or sum(answer for _, answer in self.window) < 0.7 * len(self.window)):
            return False
        if self.last_alert is not None and (now - self.last_alert).total_seconds() < self.gap:
            return False
        self.raised, self.last_alert = True, now
        return True


class Rule:
    looks_for_people = False
    sureness = SURENESS

    def __init__(self, spec: dict, every: float):
        self.spec, self.every = spec, every
        self.id = spec.get("id", "")
        self.label = spec.get("label") or TYPES[spec["type"]][0]
        self.area = spec.get("area") or None
        self.hours = parse_hours(spec.get("hours") or "00:00-24:00")
        self.days = parse_days(spec.get("days") or "all")
        self.least = self.sureness[spec.get("sureness") or "normal"]
        self.minutes = float(spec.get("minutes") or 0)
        self.state = ""  # a few words for the screen

    def active(self, now: datetime) -> bool:
        return is_working(now, self.hours, self.days)

    def missing(self, taught: list[str]) -> str:
        """What still has to be set before this rule runs."""
        needs = TYPES[self.spec["type"]][1]
        if "area" in needs and not self.area:
            return "draw the area"
        if "teach" in needs and self.spec.get("thing") not in taught:
            return f"teach it what '{self.spec.get('thing')}' looks like"
        return ""

    def step(self, look: Look) -> list[Event]:
        raise NotImplementedError


class Seen(Rule):
    looks_for_people = True

    def __init__(self, spec: dict, every: float):
        super().__init__(spec, every)
        self.what = spec.get("what") or "person"
        self.latch = Latch()

    def step(self, look: Look) -> list[Event]:
        if not self.active(look.now):
            self.latch.reset()
            return []
        if look.found is None:
            return []
        hits = [f for f in look.found if f.kind == self.what and f.score >= self.least and standing_in(f.box, self.area)]
        if not self.latch.update(look.now, bool(hits), sure=any(f.score >= SURE for f in hits)):
            return []
        one, many = SEEN[self.what]
        return [Event("alert", f"{self.label}: {one if len(hits) == 1 else f'{len(hits)} {many}'} seen", hits)]


class Crowd(Rule):
    looks_for_people = True

    def __init__(self, spec: dict, every: float):
        super().__init__(spec, every)
        self.limit = 1 if spec.get("limit") is None else int(spec["limit"])
        self.latch = Latch(hold=self.minutes * 60)

    def step(self, look: Look) -> list[Event]:
        if not self.active(look.now):
            self.latch.reset()
            return []
        if look.found is None:
            return []
        hits = [f for f in look.found if f.kind == "person" and f.score >= self.least and standing_in(f.box, self.area)]
        self.state = f"{len(hits)} people now"
        if not self.latch.update(look.now, len(hits) > self.limit):
            return []
        return [Event("alert", f"{self.label}: {len(hits)} people here (limit {self.limit})", hits)]


class Visit(Rule):
    """A round that must be done: once within the hours, or at least every so many minutes."""

    looks_for_people = True
    # Stricter than for alarms: a hen taken for a person would mark a missed round as done.
    sureness = {"low": 0.75, "normal": 0.65, "high": 0.5}

    def __init__(self, spec: dict, every: float):
        super().__init__(spec, every)
        self.window: tuple[datetime, datetime] | None = None
        self.last: datetime | None = None  # a visit from before the program was restarted

    def remember(self, when: datetime) -> None:
        self.last = when

    def _open(self, window: tuple, now: datetime) -> None:
        self.window, self.seconds, self.streak = window, 0.0, 0
        self.came: datetime | None = None
        self.mark, self.marked_seconds, self.warned = now, 0.0, False
        if self.last and window[0] <= self.last <= now:
            self.came = self.mark = self.last

    def _close(self) -> list[Event]:
        (start, end), self.window = self.window, None
        if self.minutes:
            return []
        between = f"between {start:%H:%M} and {end:%H:%M}"
        if self.came:
            return [Event("done", f"{self.label}: done at {self.came:%H:%M}")]
        watched = min(1.0, self.seconds / (end - start).total_seconds())
        if watched >= 0.5:
            return [Event("alert", f"{self.label}: nobody came {between}")]
        return [Event("unchecked", f"{self.label}: could not be checked {between} (watched {watched:.0%} of the time)")]

    def step(self, look: Look) -> list[Event]:
        window = window_of(look.now, self.hours, self.days)
        events = self._close() if self.window and window != self.window else []
        if window is None:
            self.state = "waiting for its hours"
            return events
        if self.window is None:
            self._open(window, look.now)
        if look.found is None:
            return events
        self.seconds += look.seconds
        self.marked_seconds += look.seconds
        hits = [f for f in look.found if f.kind == "person" and f.score >= self.least and standing_in(f.box, self.area)]
        self.streak = self.streak + 1 if hits else 0
        if self.streak >= 2 or any(f.score >= SURE for f in hits):
            if self.came is None or (look.now - self.came).total_seconds() > 600:
                events.append(Event("visit", f"{self.label}: someone came at {look.now:%H:%M}", hits))
            self.came = self.mark = look.now
            self.marked_seconds, self.warned = 0.0, False
        self.state = f"last visit {self.came:%H:%M}" if self.came else "nobody yet"
        if self.minutes and not self.warned:
            gone = (look.now - self.mark).total_seconds()
            # Only when the camera saw enough of that time: a camera that was off proves nothing.
            if gone >= self.minutes * 60 and self.marked_seconds >= gone / 2:
                self.warned = True
                events.append(Event("alert", f"{self.label}: nobody has come for {gone / 60:.0f} minutes"))
        return events


def _gray(image: Image.Image, wide: int = 480) -> np.ndarray:
    high = max(1, round(image.height * wide / image.width))
    small = np.asarray(image.convert("L").resize((wide, high), Image.BILINEAR), dtype=np.float32)
    return cv().GaussianBlur(small, (5, 5), 0)


def _change(now: np.ndarray, before: np.ndarray) -> np.ndarray:
    """How much each point changed, after allowing for the light getting brighter or dimmer."""
    gain = float(np.median((now + 1) / (before + 1)))
    return np.abs((now + 1) - (before + 1) * gain)


class Idle(Rule):
    """A fan, gun, conveyor or worker that should keep moving."""

    def __init__(self, spec: dict, every: float):
        super().__init__(spec, every)
        self.minutes = self.minutes or 30.0
        self.reset()

    def reset(self) -> None:
        self.before = self.moved_at = None
        self.warned = False

    def step(self, look: Look) -> list[Event]:
        if not self.active(look.now):
            self.reset()
            return []
        if look.image is None:
            self.before = self.moved_at = None
            return []
        gray = _gray(look.image)
        if self.before is None or self.before.shape != gray.shape:
            self.before, self.moved_at = gray, look.now
            return []
        area = area_mask(self.area, gray.shape[1], gray.shape[0])
        moving = float((_change(gray, self.before)[area] > 20).mean()) > 0.005
        self.before = gray
        if moving:
            self.moved_at, self.warned = look.now, False
        still = (look.now - self.moved_at).total_seconds()
        self.state = "moving" if still < 60 else f"still for {still / 60:.0f} minutes"
        if self.warned or still < self.minutes * 60:
            return []
        self.warned = True
        return [Event("alert", f"{self.label}: nothing has moved for {still / 60:.0f} minutes")]


class Cover(Rule):
    """The share of an area filled by a taught thing: birds, feed, a dust net, water."""

    def __init__(self, spec: dict, every: float):
        super().__init__(spec, every)
        self.thing = spec.get("thing") or "thing"
        self.above = spec.get("mode") != "below"
        self.percent = float(spec.get("percent") or 50)
        self.latch = Latch(hold=self.minutes * 60, clear=120, need=1, of=1)
        self.looked: datetime | None = None
        self.share: float | None = None

    def step(self, look: Look) -> list[Event]:
        if not self.active(look.now):
            self.latch.reset()
            return []
        if look.image is None or (self.looked and 0 <= (look.now - self.looked).total_seconds() < 15):
            return []
        model = look.lesson(self.thing)
        if model is None:
            return []
        self.looked = look.now
        found = model.mask(look.image)
        area = area_mask(self.area, found.shape[1], found.shape[0])
        self.share = 100.0 * float(found[area].mean()) if area.any() else 0.0
        self.state = f"{self.thing} fills {self.share:.0f}% now"
        wrong = self.share > self.percent if self.above else self.share < self.percent
        if not self.latch.update(look.now, wrong):
            return []
        limit = f"more than {self.percent:.0f}%" if self.above else f"less than {self.percent:.0f}%"
        return [Event("alert", f"{self.label}: {self.thing} fills {self.share:.0f}% of the area ({limit})", mask=found & area)]


class Ppe(Rule):
    """People in the area must wear a safety helmet, a high-visibility vest, or both."""

    looks_for_people = True

    def __init__(self, spec: dict, every: float):
        super().__init__(spec, every)
        self.items = WEAR[spec.get("wear") or "both"]
        self.latch = Latch(gap=600)
        self.checked: datetime | None = None

    def step(self, look: Look) -> list[Event]:
        if not self.active(look.now):
            self.latch.reset()
            return []
        if look.found is None or (self.checked and 0 <= (look.now - self.checked).total_seconds() < CHECK_EVERY):
            return []
        # A low bar for "someone is here": the checker looks again, closely.
        there = [f for f in look.found if f.kind == "person" and f.score >= 0.35 and standing_in(f.box, self.area)]
        workers = look.wearing(there) if there else []
        if workers is None:
            return []
        self.checked = look.now
        here = [w for w in workers if standing_in(w.box, self.area)]
        short = {item: sum(getattr(w, item) == "off" for w in here) for item in self.items}
        bad = [Found("ppe", " and ".join(f"no {item}" for item in self.items if getattr(w, item) == "off"), w.score, w.box)
               for w in here if any(getattr(w, item) == "off" for item in self.items)]
        self.state = f"{len(here)} in view, {len(bad)} not wearing what they should" if here else "nobody here now"
        if not self.latch.update(look.now, bool(bad)):
            return []
        said = [f"{count} {'person' if count == 1 else 'people'} without a {item}" for item, count in short.items() if count]
        return [Event("alert", f"{self.label}: {', '.join(said)}", bad)]


class Memory:
    """What moved, minute by minute. A real camera keeps this on disk (store.Notebook)."""

    def __init__(self):
        self.minutes: dict[datetime, float] = {}

    def add(self, minute: datetime, value: float) -> None:
        self.minutes[minute] = value

    def between(self, first: datetime, last: datetime) -> list[tuple[datetime, float]]:
        return sorted((m, v) for m, v in self.minutes.items() if first <= m <= last)


class Activity(Rule):
    """Much less movement than this camera usually shows at this time of day, as when a flock is
    ill, too hot or has no light. What is usual is learnt from the camera's own last days."""

    def __init__(self, spec: dict, every: float):
        super().__init__(spec, every)
        self.minutes = max(5.0, self.minutes or 30.0)
        self.percent = float(spec.get("percent") or 50)
        self.notebook = Memory()
        self.latch = Latch(gap=2 * 3600, clear=900, need=1, of=1)
        self.days_before: dict[date, dict[int, list[tuple[date, float]]]] = {}
        self.recent: deque[tuple[datetime, float]] | None = None
        self.reset()

    def reset(self) -> None:
        self.before: tuple[datetime, np.ndarray] | None = None
        self.minute: datetime | None = None
        self.moved: list[float] = []

    def key(self) -> str:
        """Another area or pace of looking gives figures that cannot be compared with these."""
        return f"{self.id}-{hashlib.sha1(json.dumps([self.area, float(self.every)]).encode()).hexdigest()[:10]}"

    def step(self, look: Look) -> list[Event]:
        if not self.active(look.now):
            self.reset()
            self.latch.reset()
            return []
        minute = look.now.replace(second=0, microsecond=0)
        events = self._minute_over() if self.minute not in (None, minute) else []
        self.minute = minute
        if look.image is None:
            self.before = None
            return events
        gray = _gray(look.image)
        if self.before:
            when, before = self.before
            if before.shape == gray.shape and 0 < (look.now - when).total_seconds() <= 3 * self.every + 1:
                area = area_mask(self.area, gray.shape[1], gray.shape[0])
                if area.any():  # the share of the area that changed since the last look
                    self.moved.append(float((_change(gray, before)[area] > 20).mean()))
        self.before = (look.now, gray)
        return events

    def _minute_over(self) -> list[Event]:
        moved, self.moved = self.moved, []
        if len(moved) * self.every < 30:  # a minute counts when at least half of it was seen
            return []
        minute, value = self.minute, sum(moved) / len(moved)
        self.notebook.add(minute, value)
        start = minute - timedelta(minutes=self.minutes - 1)
        if self.recent is None:  # just started: what was seen before a restart still counts
            self.recent = deque(self.notebook.between(start, minute))
        else:
            self.recent.append((minute, value))
        while self.recent and self.recent[0][0] < start:
            self.recent.popleft()
        return self._judge(minute)

    def _usual(self, when: datetime) -> float | None:
        """The middle value around this time of day on the days before; None until there are enough days."""
        history = self.days_before.get(when.date())
        if history is None:
            today = datetime.combine(when.date(), time())
            history = {}
            for seen, value in self.notebook.between(today - timedelta(days=USUAL_DAYS), today - timedelta(minutes=1)):
                history.setdefault(seen.hour * 60 + seen.minute, []).append((seen.date(), value))
            self.days_before = {day: kept for day, kept in self.days_before.items() if (when.date() - day).days == 1}
            self.days_before[when.date()] = history
        now = when.hour * 60 + when.minute
        near = [item for at in range(now - AROUND, now + AROUND + 1) for item in history.get(at % 1440, ())]
        if len({day for day, _ in near}) < NEEDED_DAYS:
            return None
        return float(np.median([value for _, value in near]))

    def _against_usual(self, rows) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
        """(value, usual) for the minutes where the usual is known, and for those where birds usually move."""
        known = [(value, usual) for when, value in rows if (usual := self._usual(when)) is not None]
        return known, [(value, usual) for value, usual in known if usual >= STILL]

    def _judge(self, minute: datetime) -> list[Event]:
        if len(self.recent) < self.minutes * 2 / 3:
            self.state = "watching"
            return []
        known, moving = self._against_usual(self.recent)
        if len(known) < len(self.recent) * 2 / 3:
            self.state = f"learning what is usual at this time of day (it takes {NEEDED_DAYS} days)"
        elif len(moving) < len(known) / 2:
            self.state = "usually still at this time: not judged"
        else:
            ratio = sum(value for value, _ in moving) / sum(usual for _, usual in moving)
            self.state = f"movement is {ratio:.0%} of what is usual now"
            if not self.latch.update(minute, ratio * 100 < self.percent):
                return []
            return [Event("alert", f"{self.label}: only {ratio:.0%} of the usual movement for this time of day, "
                                   f"over the last {self.minutes:.0f} minutes")]
        self.latch.reset()  # not judged now: a drop that is still there later is told again
        return []

    def day_ratio(self, day: date) -> float | None:
        """A whole day against what was usual before it: a slow decline shows here."""
        first = datetime.combine(day, time())
        _, moving = self._against_usual(self.notebook.between(first, first + timedelta(minutes=1439)))
        if len(moving) < 60:
            return None
        return sum(value for value, _ in moving) / sum(usual for _, usual in moving)


KINDS = {"seen": Seen, "visit": Visit, "crowd": Crowd, "idle": Idle, "cover": Cover, "ppe": Ppe, "activity": Activity}


def make(spec: dict, every: float) -> Rule:
    if spec.get("type") not in KINDS:
        raise ValueError(f"Unknown kind of rule '{spec.get('type')}'")
    try:
        return KINDS[spec["type"]](spec, every)
    except KeyError as exc:
        raise ValueError(f"Unknown choice {exc} in the rule '{spec.get('label', '')}'") from exc
