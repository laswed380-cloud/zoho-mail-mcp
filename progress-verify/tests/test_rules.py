"""Camera rules and teaching, with made-up times, people and pictures."""

from datetime import date, datetime, timedelta

import numpy as np
import pytest
from PIL import Image, ImageDraw

pytest.importorskip("cv2")

from progress_verify.cameras import rules, teach
from progress_verify.cameras.detect import Detector, Found, without_doubles

MONDAY = datetime(2026, 12, 28, 10, 0)


def person(score=0.6, x=0.5, feet=0.9, kind="person"):
    return Found(kind, kind, score, (x - 0.05, feet - 0.4, x + 0.05, feet))


def rule(kind, every=2.0, **spec):
    return rules.make({"type": kind, **spec}, every)


def look(when, found=None, image=None, lesson=None, seconds=2.0):
    blank = image if image is not None else Image.new("RGB", (640, 360), (90, 90, 90))
    return rules.Look(when, blank, [] if found is None else found, lesson or (lambda thing: None), seconds)


def messages(events, kind="alert"):
    return [e.message for e in events if e.kind == kind]


def run(one, start, seconds, step=2, **kwargs):
    """Step a rule every `step` seconds; returns (time, message) of its alerts."""
    out = []
    for offset in range(0, seconds, step):
        when = start + timedelta(seconds=offset)
        found = kwargs.get("found", lambda s: [])(offset)
        for event in one.step(look(when, found, seconds=step)):
            out.append((offset, event.kind, event.message))
    return out


def test_a_night_rule_belongs_to_the_day_it_began():
    hours, days = rules.parse_hours("22:00-05:00"), rules.parse_days("mon")
    window = (MONDAY.replace(hour=22), datetime(2026, 12, 29, 5, 0))
    assert rules.window_of(MONDAY.replace(hour=23), hours, days) == window
    assert rules.window_of(datetime(2026, 12, 29, 4, 59), hours, days) == window
    assert rules.window_of(datetime(2026, 12, 29, 5, 0), hours, days) is None
    assert rules.window_of(datetime(2026, 12, 29, 23, 0), hours, days) is None  # Tuesday night


def test_areas():
    square = [[0, 0.5], [0.5, 0.5], [0.5, 1], [0, 1]]
    assert rules.inside((0.25, 0.75), square) and not rules.inside((0.75, 0.75), square)
    assert rules.standing_in(person(x=0.25).box, square)  # by the feet, not the head
    assert not rules.standing_in(person(x=0.25, feet=0.45).box, square)
    assert rules.area_mask(square, 100, 100).sum() == pytest.approx(2500, rel=0.05)


def test_nobody_here_alerts_once_then_again_after_they_left():
    one = rule("seen", hours="20:00-06:00", label="Night")
    night = MONDAY.replace(hour=23)
    assert messages(one.step(look(night, [person()]))) == []  # one look is not enough
    assert messages(one.step(look(night + timedelta(seconds=2), [person()]))) == ["Night: a person seen"]
    stays = run(one, night + timedelta(seconds=4), 400, found=lambda s: [person()])
    assert stays == []
    assert run(one, night + timedelta(seconds=500), 120) == []  # gone
    back = run(one, night + timedelta(seconds=700), 20, found=lambda s: [person(), person(x=0.2)])
    assert [m for _, _, m in back] == ["Night: 2 people seen"]


def test_nobody_here_ignores_the_day_other_kinds_weak_sightings_and_other_places():
    one = rule("seen", hours="20:00-06:00", area=[[0, 0], [0.4, 0], [0.4, 1], [0, 1]])
    night = MONDAY.replace(hour=23)
    for offset, found in enumerate(([person(x=0.8)], [person(x=0.8)], [person(0.4, x=0.2)], [person(0.4, x=0.2)],
                                    [person(0.9, x=0.2, kind="vehicle")], [person(0.9, x=0.2, kind="vehicle")])):
        assert one.step(look(night + timedelta(seconds=2 * offset), found)) == []
    assert one.step(look(MONDAY, [person(0.99, x=0.2)])) == []  # daytime
    assert messages(one.step(look(night + timedelta(hours=1), [person(0.9, x=0.2)])))  # one very clear look is enough


def test_too_many_people_and_a_limit_of_nobody():
    two = rule("crowd", limit=2, minutes=0)
    assert run(two, MONDAY, 20, found=lambda s: [person(x=0.2), person(x=0.5)]) == []
    three = run(two, MONDAY + timedelta(minutes=10), 20, found=lambda s: [person(x=0.2), person(x=0.5), person(x=0.8)])
    assert [m for _, _, m in three] == ["Not more than so many people: 3 people here (limit 2)"]
    assert rule("crowd", limit=0).limit == 0
    assert run(rule("crowd", limit=0), MONDAY, 20, found=lambda s: [person()])


def test_a_condition_must_last_not_just_come_back():
    one = rule("crowd", limit=0, minutes=10)
    on_and_off = run(one, MONDAY, 1800, step=10, found=lambda s: [person()] if s % 60 == 0 else [])
    assert on_and_off == []
    steady = run(rule("crowd", limit=0, minutes=10), MONDAY, 900, step=10, found=lambda s: [person()])
    assert [offset for offset, _, _ in steady] == [600]


def test_a_round_is_judged_more_strictly_than_an_alarm():
    assert rule("seen").least == 0.5 and rule("visit").least == 0.65
    assert run(rule("visit", hours="00:00-24:00"), MONDAY, 60, found=lambda s: [person(0.6)]) == []
    assert run(rule("seen"), MONDAY, 60, found=lambda s: [person(0.6)])


def test_round_done_missed_or_not_checked():
    spec = {"label": "Feeding", "hours": "06:00-08:00"}
    six = MONDAY.replace(hour=6)
    came = run(rule("visit", every=60, **spec), six, 3 * 3600, step=60, found=lambda s: [person(0.9)] if s == 1800 else [])
    assert [(k, m) for _, k, m in came] == [("visit", "Feeding: someone came at 06:30"), ("done", "Feeding: done at 06:30")]
    missed = run(rule("visit", every=60, **spec), six, 3 * 3600, step=60)
    assert [(k, m) for _, k, m in missed] == [("alert", "Feeding: nobody came between 06:00 and 08:00")]
    off = rule("visit", every=60, **spec)
    events = []
    for offset in range(0, 3 * 3600, 60):
        when = six + timedelta(seconds=offset)
        blind = rules.Look(when, None, None, seconds=60) if offset >= 600 else look(when, seconds=60)
        events += off.step(blind)
    assert [(e.kind, "could not be checked" in e.message) for e in events] == [("unchecked", True)]


def test_round_remembers_a_visit_from_before_a_restart():
    six = MONDAY.replace(hour=6)
    one = rule("visit", every=60, hours="06:00-08:00")
    one.remember(six + timedelta(minutes=10))
    events = run(one, six + timedelta(minutes=20), 2 * 3600, step=60)
    assert [k for _, k, _ in events] == ["done"]


def test_round_every_so_often():
    one = rule("visit", every=60, label="Watchman", minutes=60, hours="22:00-05:00")
    start = MONDAY.replace(hour=22)
    events = run(one, start, 4 * 3600, step=60, found=lambda s: [person(0.9)] if s == 2 * 3600 else [])
    assert [(offset // 60, k) for offset, k, _ in events] == [(60, "alert"), (120, "visit"), (180, "alert")]


def frame(x, brightness=100):
    image = Image.new("RGB", (640, 360), (brightness,) * 3)
    ImageDraw.Draw(image).rectangle([x, 100, x + 80, 200], fill=(min(255, brightness * 2),) * 3)
    return image


def test_something_that_should_keep_moving():
    one = rule("idle", minutes=5, label="Fan")
    moving = [e for i in range(60) for e in one.step(look(MONDAY + timedelta(seconds=10 * i), image=frame(100 + 40 * (i % 2))))]
    assert moving == []
    start = MONDAY + timedelta(seconds=600)
    # Standing still while the light changes must still count as standing still.
    still = [(i * 10, e.message) for i in range(60)
             for e in one.step(look(start + timedelta(seconds=10 * i), image=frame(300, 80 + i)))]
    assert still == [(300, "Fan: nothing has moved for 5 minutes")]


class Bright:
    """A stand-in for a taught model: the bright parts are the thing."""

    def mask(self, image):
        return np.asarray(teach.shrink(image).convert("L")) > 150


def flock(movers, seed=1, birds=30):
    """A shed floor with birds as dark squares; `movers` of them are somewhere else each time."""
    rng = np.random.default_rng(seed)
    places = [(int(rng.integers(0, 600)), int(rng.integers(0, 330))) for _ in range(birds)]

    def picture():
        for i in range(movers):
            places[i] = (int(rng.integers(0, 600)), int(rng.integers(0, 330)))
        image = Image.new("RGB", (640, 360), (170, 150, 120))
        draw = ImageDraw.Draw(image)
        for x, y in places:
            draw.rectangle([x, y, x + 24, y + 18], fill=(60, 40, 30))
        return image

    return picture


def over_time(one, start, minutes, picture):
    """Watch for some minutes, a look every 10 seconds; returns the alerts and the minutes they came at."""
    out = []
    for offset in range(0, minutes * 60, 10):
        when = start + timedelta(seconds=offset)
        out += [(offset // 60, event.message) for event in one.step(look(when, image=picture(), seconds=10))]
    return out


@pytest.fixture(scope="module")
def usual():
    """How much of the picture changes when 12 of the birds are on the move."""
    one = rule("activity", every=10)
    over_time(one, MONDAY, 5, flock(12))
    return float(np.mean([value for _, value in one.notebook.between(MONDAY, MONDAY + timedelta(minutes=5))]))


def past(one, days, level, start=MONDAY.replace(hour=9), minutes=180):
    for back in range(1, days + 1):
        for minute in range(minutes):
            when = start - timedelta(days=back) + timedelta(minutes=minute)
            one.notebook.add(when, level(when) if callable(level) else level)


def test_a_flock_quieter_than_usual(usual):
    assert usual > 0.01
    new = rule("activity", every=10, label="Quiet")
    past(new, 2, usual)  # two days are not enough to say what is usual
    assert over_time(new, MONDAY, 40, flock(0)) == [] and new.state.startswith("learning what is usual")

    one = rule("activity", every=10, label="Quiet")
    past(one, 3, usual)
    assert over_time(one, MONDAY, 40, flock(12)) == []
    assert one.state.startswith("movement is ") and 80 <= int(one.state.split()[2].rstrip("%")) <= 120
    said = over_time(one, MONDAY + timedelta(minutes=40), 90, flock(1))
    assert len(said) == 1 and said[0][1].startswith("Quiet: only ") and "of the usual movement" in said[0][1]
    assert 5 < said[0][0] <= 30  # once the half hour averaged over is mostly quiet


def test_birds_asleep_and_lights_coming_on_are_not_a_quiet_flock(usual):
    night = MONDAY.replace(hour=1)
    one = rule("activity", every=10)
    past(one, 3, 0.0002, start=night)
    assert over_time(one, night, 45, flock(0)) == [] and one.state == "usually still at this time: not judged"

    lit = MONDAY.replace(hour=5, minute=30)  # the lights come on at half past five, every day
    two = rule("activity", every=10)
    past(two, 3, lambda when: usual if when.time() >= lit.time() else 0.0002, start=MONDAY.replace(hour=4), minutes=180)
    dark, light = flock(0), flock(12)
    assert over_time(two, MONDAY.replace(hour=4, minute=45), 45, dark) == []
    assert over_time(two, lit, 45, light) == []


def test_the_usual_is_still_known_after_a_restart(usual):
    first = rule("activity", every=10)
    past(first, 3, usual)
    over_time(first, MONDAY, 29, flock(12))
    again = rule("activity", every=10)  # the program is started again
    again.notebook = first.notebook
    assert over_time(again, MONDAY + timedelta(minutes=29), 3, flock(12)) == []
    assert again.state.startswith("movement is ")  # no half hour of waiting
    assert rule("activity", every=10).key() != rule("activity", every=10, area=[[0, 0], [1, 0], [1, 1]]).key()
    assert rule("activity", every=2).key() != rule("activity", every=10).key()


def test_how_much_of_an_area_is_filled():
    lesson = lambda thing: Bright()
    one = rule("cover", thing="birds", mode="above", percent=30, minutes=0, area=[[0, 0], [0.5, 0], [0.5, 1], [0, 1]])
    image = Image.new("RGB", (640, 360), (60, 60, 60))
    ImageDraw.Draw(image).rectangle([0, 0, 200, 360], fill=(230, 230, 230))
    events = one.step(look(MONDAY, image=image, lesson=lesson))
    assert messages(events) == ["How much of the area something fills: birds fills 63% of the area (more than 30%)"]
    assert events[0].mask.shape == (270, 480) and one.state == "birds fills 63% now"
    below = rule("cover", thing="feed", mode="below", percent=20, minutes=1)
    empty = Image.new("RGB", (640, 360), (60, 60, 60))
    got = [(s, e.message) for s in range(0, 200, 20) for e in below.step(look(MONDAY + timedelta(seconds=s), image=empty, lesson=lesson))]
    assert [s for s, _ in got] == [60] and "less than 20%" in got[0][1]
    assert rule("cover", thing="birds").missing([]) == "draw the area"
    assert one.missing(["feed"]) == "teach it what 'birds' looks like" and one.missing(["birds"]) == ""


def test_a_wrong_rule_is_refused():
    with pytest.raises(ValueError, match="Unknown kind"):
        rules.make({"type": "magic"}, 2)
    with pytest.raises(ValueError, match="Working hours"):
        rule("seen", hours="night")
    with pytest.raises(ValueError, match="Unknown choice"):
        rule("seen", sureness="maybe")


# Teaching ---------------------------------------------------------------------


def scene():
    image = Image.new("RGB", (640, 360), (90, 110, 80))
    pen = ImageDraw.Draw(image)
    for x in (80, 300, 500):
        pen.ellipse([x, 140, x + 70, 210], fill=(225, 215, 200))
    return image


def test_teaching_by_clicking(tmp_path):
    lessons = teach.Lessons(tmp_path)
    assert lessons.model("birds") is None and lessons.things() == []
    lessons.add("birds", scene(), [[115 / 640, 175 / 360], [335 / 640, 175 / 360]], [])
    assert lessons.model("birds") is None  # it must also learn what is not a bird
    lessons.add("birds", scene(), [], [[0.05, 0.1], [0.9, 0.9], [0.4, 0.2]])
    model = lessons.model("birds")
    found = model.mask(scene())
    assert found[131, 401] and not found[30, 30]
    share = found.mean()
    assert 0.03 < share < 0.08  # three circles of 70 in 640x360 are 5 percent
    assert lessons.things() == ["birds"] and len(lessons.read("birds")) == 2
    lessons.forget("birds")
    assert lessons.model("birds") is None and lessons.things() == []


# Detector -----------------------------------------------------------------------


class Session:
    def run(self, names, feed):
        assert feed["pixel_values"].shape == (1, 3, 640, 640) and feed["pixel_values"].max() <= 1
        logits = np.full((1, 4, 80), -10.0, dtype=np.float32)
        logits[0, 0, 0] = 2.0  # person, 0.88
        logits[0, 1, 0] = 0.5  # the same person again, 0.62
        logits[0, 2, 7] = -0.4  # truck, 0.40
        logits[0, 3, 60] = 5.0  # a dining table: not wanted
        boxes = np.array([[[0.5, 0.5, 0.2, 0.6], [0.51, 0.5, 0.2, 0.6], [0.1, 0.1, 0.4, 0.4], [0.5, 0.5, 1, 1]]], dtype=np.float32)
        return [logits, boxes]


def test_reading_the_detector_answers():
    detector = object.__new__(Detector)
    detector.session, detector.input, detector.lock = Session(), "pixel_values", __import__("threading").Lock()
    found = detector(Image.new("RGB", (1920, 1080), "white"))
    assert [(f.kind, f.name, round(f.score, 2)) for f in found] == [("person", "person", 0.88), ("vehicle", "truck", 0.4)]
    assert found[1].box[:2] == (0.0, 0.0) and found[0].box == pytest.approx((0.4, 0.2, 0.6, 0.8))
    assert without_doubles([person(), person(x=0.8)]) == [person(), person(x=0.8)]
