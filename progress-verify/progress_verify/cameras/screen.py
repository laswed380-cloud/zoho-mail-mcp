"""The browser pages for cameras, rules, teaching, alerts, the daily report and phone alerts."""

from __future__ import annotations

import csv
import html
import io
import json
import re
import threading
import time
import urllib.parse
from datetime import date, datetime, timedelta
from pathlib import Path

from PIL import Image

from ..loaders import InputError
from ..names import valid_title
from ..watch import _safe_cell, open_source
from . import notify, rules
from .engine import PPE_WAIT, draw
from .presets import PRESETS
from .store import WHEN
from .teach import cv

SCRIPT = Path(__file__).with_name("draw.js")
STYLE = """<style>
.board { position: relative; display: inline-block; max-width: 100%; } .board img { display: block; max-width: 100%; height: auto; }
.board canvas { position: absolute; left: 0; top: 0; width: 100%; height: 100%; cursor: crosshair; touch-action: manipulation; }
.thumb { width: 220px; max-width: 45vw; height: auto; display: block; }
.rule { border: 1px solid #8884; border-radius: 6px; padding: .5rem .7rem; margin: .5rem 0; }
.todo { color: #b45309; font-weight: 600; } .ok { color: #15803d; } [hidden] { display: none !important; }
</style>"""
# The boxes on the form that belong to each kind of rule
BOXES = {"seen": ("what", "sureness"), "visit": ("sureness", "minutes"), "crowd": ("sureness", "limit", "minutes"),
         "idle": ("minutes",), "cover": ("thing", "mode", "percent", "minutes"), "ppe": ("wear",), "activity": ("percent", "minutes")}


def e(value) -> str:
    return html.escape(str(value), quote=True)


def q(value) -> str:
    return urllib.parse.quote(str(value), safe="")


def hide_password(source: str) -> str:
    return re.sub(r"(//[^/@:]+:)[^/@]*@", r"\1***@", source)


def camera_of(app, name: str) -> dict:
    spec = app.monitor.cameras().get(name)
    if spec is None:
        raise InputError("No such camera")
    return spec


def rule_of(app, name: str, rule: str) -> dict:
    for spec in camera_of(app, name).get("rules", []):
        if spec["id"] == rule:
            return spec
    raise InputError("No such rule")


def field(label: str, inner: str, when: str = "") -> str:
    only = f' data-for="{when}"' if when else ""
    return f"<div{only}><label>{label}</label>{inner}</div>"


def options(name: str, choices: list[tuple[str, str]], chosen: str = "", ident: str = "") -> str:
    marked = "".join(f'<option value="{e(v)}"{" selected" if v == chosen else ""}>{e(t)}</option>' for v, t in choices)
    return f'<select name="{name}"{f" id={ident}" if ident else ""}>{marked}</select>'


def rule_fields(spec: dict, new: bool) -> str:
    value = lambda key, default="": e(spec.get(key, default))
    kinds = field("Kind of rule", options("type", [(k, v[0]) for k, v in rules.TYPES.items()], spec.get("type", "seen"), "rule-type")) if new else ""
    only = lambda types: types if new else ""
    shows = lambda *types: new or spec["type"] in types
    out = [kinds, field("Name for this rule", f'<input name="label" value="{value("label")}" maxlength="60">')]
    out.append(field("Hours it applies", f'<input name="hours" value="{value("hours", "00:00-24:00")}" size="12">'))
    out.append(field("Days", f'<input name="days" value="{value("days", "all")}" size="12">'))
    if shows("seen"):
        out.append(field("What should not be here", options("what", [("person", "A person"), ("vehicle", "A vehicle"), ("animal", "An animal")],
                                                           spec.get("what", "person")), only("seen")))
    if shows("ppe"):
        out.append(field("What everyone there must wear", options("wear", [("both", "Helmet and vest"), ("helmet", "Helmet"),
                                                                          ("vest", "High-visibility vest")], spec.get("wear", "both")), only("ppe")))
    if shows("seen", "visit", "crowd"):
        out.append(field("How easily it is recognised", options("sureness", [("normal", "Normal"), ("high", "Catch more (more false sightings)"),
                                                               ("low", "Stricter (may miss some)")], spec.get("sureness", "normal")), only("seen visit crowd")))
    if shows("crowd"):
        out.append(field("Most people allowed", f'<input name="limit" type="number" min="0" value="{value("limit", 1)}" size="5">', only("crowd")))
    if shows("cover"):
        out.append(field("The thing (your word for it)", f'<input name="thing" value="{value("thing")}" placeholder="birds, feed, dust net" maxlength="30">', only("cover")))
    if shows("cover"):
        out.append(field("Alert when it fills", options("mode", [("above", "more than"), ("below", "less than")], spec.get("mode", "above"))
                         + f' <input name="percent" type="number" min="1" max="99" value="{value("percent", 50)}" size="5"> % of the area', only("cover")))
    if shows("activity"):
        out.append(field("Alert when movement falls below", f'<input name="usual" type="number" min="1" max="99" value="{value("percent", 50)}" size="5">'
                         " % of what is usual at that time of day", only("activity")))
    hint = {"visit": "at least every (empty = once in these hours)", "idle": "alert after standing still", "cover": "only if it lasts",
            "crowd": "only if it lasts", "activity": "averaged over (empty = 30)"}
    for kind, text in hint.items():
        if shows(kind):
            out.append(field(f"Minutes: {text}", f'<input name="minutes{("_" + kind) if new else ""}" type="number" min="0" step="any" value="{value("minutes")}" size="6">', only(kind)))
    return "".join(out)


def rule_values(fields: dict, kind: str) -> dict:
    """The rule as typed, checked."""
    if kind not in BOXES:
        raise InputError("Choose a kind of rule")
    spec = {"type": kind}
    for key in ("label", "hours", "days", "what", "sureness", "thing", "mode", "wear"):
        if key in ("label", "hours", "days") + BOXES[kind] and fields.get(key, "").strip():
            spec[key] = fields[key].strip()[:60]
    if "thing" in BOXES[kind]:
        spec["thing"] = spec.get("thing", "").casefold()
        if not valid_title(spec["thing"]):
            raise InputError("Give the thing a short plain name, such as birds or dust net")
    minutes = fields.get(f"minutes_{kind}", fields.get("minutes", ""))
    share = fields.get("usual" if kind == "activity" else "percent", "")  # both forms are on the page at once
    for key, typed, low, high in (("limit", fields.get("limit", ""), 0, 1000), ("percent", share, 1, 99),
                                  ("minutes", minutes, 0, 24 * 60)):
        if key in BOXES[kind] and typed.strip():
            try:
                number = float(typed)
            except ValueError:
                raise InputError(f"'{typed}' is not a number") from None
            if not low <= number <= high:
                raise InputError(f"{key.capitalize()} must be from {low} to {high}")
            spec[key] = int(number) if number == int(number) else number
    try:
        rules.make(spec, 2)
    except ValueError as exc:
        raise InputError(str(exc)) from exc
    spec.setdefault("label", rules.TYPES[kind][0])
    return spec


# Pages ------------------------------------------------------------------------


def cameras_page(app) -> str:
    monitor = app.monitor
    today = f"{date.today():%Y-%m-%d}"
    rows = []
    for name, spec in sorted(monitor.cameras().items()):
        alerts = len(monitor.store.events(camera=name, day=today, kinds=("alert",), limit=999))
        rows.append(f'<li><a href="/camera?name={q(name)}">{e(name)}</a>: {e(monitor.status(name))}'
                    f", {len(spec.get('rules', []))} rule(s), {alerts} alert(s) today</li>")
    presets = [("", "None, I will add my own")] + [(key, title) for key, (title, _) in PRESETS.items()]
    return (
        "<p><a href='/'>Home</a> · <a href='/report'>Daily report</a> · <a href='/settings'>Phone alerts and settings</a></p>"
        "<h1>Cameras and rules</h1>"
        + (f"<ul>{''.join(rows)}</ul>" if rows else "<p>No camera yet. Add one below.</p>")
        + "<h2>Add a camera</h2>"
        + app.form("/camera/save",
                   field("Name", '<input name="name" required maxlength="60" placeholder="Shed 1">')
                   + field("Camera address, video file or folder", '<input name="source" required size="44" placeholder="rtsp://user:password@192.168.1.64:554/stream">')
                   + field("Start with these rules", options("preset", presets))
                   + field("Seconds between looks", '<input name="every" value="2" size="4">')
                   + "<button>Add camera</button>")
        + "<p class='note'>Most network cameras give an address starting rtsp:// (see the camera's or recorder's manual). "
          "A webcam on this computer is 0. To try the program without a camera, give the full path of a video file.</p>"
    )


def camera_page(app, name: str) -> str:
    spec, monitor = camera_of(app, name), app.monitor
    hidden = f'<input type="hidden" name="name" value="{e(name)}">'
    folder = monitor.folder / name
    running = monitor.is_running(name)
    out = [f"<p><a href='/cameras'>All cameras</a></p><h1>{e(name)}</h1>",
           f"<p class='note'>{e(hide_password(spec['source']))}</p>",
           f"<p><strong>{e(monitor.status(name)).capitalize()}</strong> "
           + app.form("/camera/stop" if running else "/camera/start", hidden + f"<button>{'Stop' if running else 'Start watching'}</button>", inline=True)
           + " " + app.form("/camera/snapshot", hidden + "<button>Take a picture now</button>", inline=True) + "</p>"]
    runner = monitor.running.get(name)
    if runner and runner.problem:
        out.append(f"<p class='msg'>{e(runner.problem)}</p>")
    if (folder / "latest.jpg").exists():
        seen = datetime.fromtimestamp((folder / "latest.jpg").stat().st_mtime)
        out.append(f'<p><img class="view" alt="latest picture" src="/picture?camera={q(name)}&amp;file=latest.jpg"{" data-fresh" if running else ""}></p>'
                   f"<p class='note'>Picture saved {seen:%d %b %H:%M:%S}</p>")
    else:
        out.append("<p class='note'>No picture yet: press Take a picture now.</p>")

    out.append("<h2>Rules</h2>")
    taught = monitor.lessons_for(name).things()
    live = {rule.id: rule for rule in runner.rules} if runner else {}
    for rule in spec.get("rules", []):
        checker = rules.make(rule, 2)
        missing = checker.missing(taught)
        what, needs = rules.TYPES[rule["type"]]
        links = [f'<a href="/rule?name={q(name)}&amp;rule={rule["id"]}">change</a>',
                 f'<a href="/area?name={q(name)}&amp;rule={rule["id"]}">{"area: drawn" if rule.get("area") else "area: whole picture"}</a>']
        if "teach" in needs:
            links.append(f'<a href="/teach?name={q(name)}&amp;thing={q(rule.get("thing", ""))}">teach "{e(rule.get("thing", ""))}"</a>')
        state = live[rule["id"]].state if rule["id"] in live else ""
        status = f"<span class='todo'>Not running: {e(missing)}</span>" if missing else f"<span class='ok'>Ready</span> {e(state)}"
        if rule["type"] == "ppe" and monitor.ppe() is None:  # also starts getting it
            status = f"<span class='todo'>Not running yet: {e(monitor.ppe_error or PPE_WAIT)}</span>"
        out.append(f"<div class='rule'><strong>{e(checker.label)}</strong><br><span class='note'>{e(what)} · {e(rule.get('hours') or 'all day')}"
                   f" · {e(rule.get('days') or 'all days')}</span><br>{status}<br>{' · '.join(links)} "
                   + app.form("/rule/delete", hidden + f'<input type="hidden" name="rule" value="{rule["id"]}"><button>Remove</button>', inline=True)
                   + "</div>")
    if not spec.get("rules"):
        out.append("<p>No rules yet. The camera itself is still checked: off, stuck, black, blurred or moved.</p>")
    presets = [(key, title) for key, (title, _) in PRESETS.items()]
    out.append("<h3>Add a ready-made set</h3>" + app.form("/rule/preset", hidden + options("preset", presets) + " <button>Add these rules</button>"))
    out.append("<h3>Add one rule</h3>" + app.form("/rule/add", hidden + rule_fields({}, new=True) + "<button>Add rule</button>"))

    if spec.get("ignore"):
        out.append(f"<p>{len(spec['ignore'])} spot(s) are ignored because you marked them. "
                   + app.form("/camera/unignore", hidden + "<button>Stop ignoring them</button>", inline=True) + "</p>")
    out.append("<h2>Alerts</h2>" + alerts_table(app, monitor.store.events(camera=name, kinds=("alert", "visit", "note", "unchecked"), limit=40),
                                                 f"/camera?name={q(name)}"))
    out.append("<h2>Change the address</h2>" + app.form(
        "/camera/source", hidden + field("New address", '<input name="source" required size="44" placeholder="rtsp://..., a video file or a folder">')
        + field("Seconds between looks", f'<input name="every" value="{e(spec.get("every", 2))}" size="4">') + "<button>Change</button>")
        + "<p class='note'>The rules, areas and teaching stay. If the new camera looks somewhere else, draw and teach again.</p>")
    out.append("<h2>Remove this camera</h2>" + app.form("/camera/delete", hidden + "<button>Delete camera</button>")
               + "<p class='note'>Its saved alerts and pictures are kept until they are old.</p>")
    return "".join(out)


def alerts_table(app, events: list, back: str) -> str:
    if not events:
        return "<p>Nothing yet.</p>"
    rows = []
    for event in events:
        camera = q(event["camera"])
        picture = (f'<a href="/picture?camera={camera}&amp;file={q(event["picture"])}"><img class="thumb" alt="picture" loading="lazy" '
                   f'src="/picture?camera={camera}&amp;file={q(event["picture"])}"></a>') if event["picture"] else ""
        verdict = ""
        if event["kind"] in ("alert", "visit"):
            hidden = f'<input type="hidden" name="id" value="{event["id"]}"><input type="hidden" name="back" value="{e(back)}">'
            chosen = event["feedback"]
            choices = [("real", "Real"), ("false", "False alarm")]
            if event["boxes"]:
                choices.append(("ignore", "False: ignore this spot"))
            verdict = "".join(app.form("/alert/feedback", hidden + f'<input type="hidden" name="value" value="{v}"><button>{"✓ " if chosen == v else ""}{t}</button>', inline=True)
                              for v, t in choices)
        sent = f"<div class='note'>{e(event['sent'])}</div>" if event["sent"] else ""
        kind = {"alert": "", "visit": "Visit: ", "note": "", "unchecked": "Not checked: ", "done": "Done: "}[event["kind"]]
        rows.append(f"<tr><td>{datetime.strptime(event['time'], WHEN):%d %b %H:%M}<br>{e(event['camera'])}</td><td>{e(kind + event['message'])}{sent}{verdict}</td><td>{picture}</td></tr>")
    return f"<div class='scroll'><table><tr><th>When</th><th>What</th><th>Picture</th></tr>{''.join(rows)}</table></div>"


def rule_page(app, name: str, rule: str) -> str:
    spec = rule_of(app, name, rule)
    hidden = f'<input type="hidden" name="name" value="{e(name)}"><input type="hidden" name="rule" value="{e(rule)}">'
    return (f"<p><a href='/camera?name={q(name)}'>Back to {e(name)}</a></p><h1>Change a rule</h1>"
            f"<p>{e(rules.TYPES[spec['type']][0])}</p>" + app.form("/rule/change", hidden + rule_fields(spec, new=False) + "<button>Save</button>"))


def area_page(app, name: str, rule: str) -> str:
    spec = rule_of(app, name, rule)
    if not (app.monitor.folder / name / "latest.jpg").exists():
        return f"<p><a href='/camera?name={q(name)}'>Back</a></p><p>There is no picture yet. Go back and press Take a picture now.</p>"
    hidden = f'<input type="hidden" name="name" value="{e(name)}"><input type="hidden" name="rule" value="{e(rule)}">'
    area = e(json.dumps(spec.get("area") or []))
    return (
        f"<p><a href='/camera?name={q(name)}'>Back to {e(name)}</a></p><h1>Area for: {e(spec.get('label', ''))}</h1>"
        "<p>Click the corners of the area, going round it. For people and vehicles, mark the floor or ground they stand on.</p>"
        f'<div><div class="board" data-mode="area" data-form="area-form" data-area="{area}">'
        f'<img alt="camera" src="/picture?camera={q(name)}&amp;file=latest.jpg"><canvas></canvas></div>'
        '<p><button type="button" data-do="undo">Undo last point</button> <button type="button" data-do="clear">Clear (whole picture)</button></p></div>'
        + app.form("/rule/area", hidden + '<input type="hidden" name="points"><button>Save area</button>').replace("<form ", '<form id="area-form" ', 1)
    )


def teach_page(app, name: str, thing: str) -> str:
    camera_of(app, name)
    if not valid_title(thing):
        raise InputError("No such thing to teach")
    folder = app.monitor.folder / name
    back = f"<p><a href='/camera?name={q(name)}'>Back to {e(name)}</a></p><h1>Teach: {e(thing)}</h1>"
    latest = folder / "latest.jpg"
    if not latest.exists():
        return back + "<p>There is no picture yet. Go back and press Take a picture now.</p>"
    (folder / "teach-shot.jpg").write_bytes(latest.read_bytes())  # the clicks belong to this exact picture
    lessons = app.monitor.lessons_for(name)
    model = lessons.model(thing)
    hidden = f'<input type="hidden" name="name" value="{e(name)}"><input type="hidden" name="thing" value="{e(thing)}">'
    out = [back,
           f"<p>1. With <b>This is it</b> chosen, click on several places that are <b>{e(thing)}</b>.<br>"
           f"2. Choose <b>This is not it</b> and click on the floor, walls and equipment.<br>3. Press Save, then check the red colour below.</p>",
           '<div><div class="board" data-mode="teach" data-form="teach-form">'
           f'<img alt="camera" src="/picture?camera={q(name)}&amp;file=teach-shot.jpg&amp;at={int(time.time())}"><canvas></canvas></div>'
           '<p><button type="button" data-do="undo">Undo last click</button> <button type="button" data-do="clear">Clear</button> <span id="count" class="note"></span></p></div>',
           app.form("/teach/save", hidden + '<p><label><input type="radio" name="side" value="yes" checked> This is it</label>'
                    '<label><input type="radio" name="side" value="no"> This is not it</label></p>'
                    '<input type="hidden" name="yes"><input type="hidden" name="no"><button>Save</button>').replace("<form ", '<form id="teach-form" ', 1)]
    if model is not None:
        # Show what the rule will count: only the drawn area, if a rule for this thing has one.
        area = next((r["area"] for r in camera_of(app, name).get("rules", []) if r.get("thing") == thing and r.get("area")), None)
        with Image.open(folder / "teach-shot.jpg") as shot:
            found = model.mask(shot)
            inside = rules.area_mask(area, found.shape[1], found.shape[0])
            draw(shot, area, [], found & inside).save(folder / "teach-preview.jpg", "JPEG", quality=80)
        out.append(f"<h2>What it finds now: {100 * found[inside].mean():.0f}% of {'the area' if area else 'the picture'}</h2>"
                   "<p class='note'>Red is what it takes to be the thing. Where it is wrong, click there above and save again. "
                   "Also teach it once in different light (morning, night).</p>"
                   f'<img class="view" alt="what it finds" src="/picture?camera={q(name)}&amp;file=teach-preview.jpg&amp;at={int(time.time())}">')
        out.append(app.form("/teach/forget", hidden + "<button>Forget and start again</button>"))
    return "".join(out)


def report_page(app, day: str) -> str:
    try:
        chosen = datetime.strptime(day, "%Y-%m-%d").date() if day else date.today()
    except ValueError:
        chosen = date.today()
    text = f"{chosen:%Y-%m-%d}"
    store = app.monitor.store
    events = store.events(day=text, limit=2000)
    watched = store.watched(text)
    out = ["<p><a href='/cameras'>Cameras</a></p><h1>Daily report</h1>",
           f'<form method="get" action="/report"><input type="date" name="day" value="{text}"> <button>Show</button></form>']
    cameras = sorted(set(app.monitor.cameras()) | set(watched) | {ev["camera"] for ev in events})
    rows = []
    for name in cameras:
        mine = [ev for ev in events if ev["camera"] == name]
        seen, blind = watched.get(name, (0.0, 0.0))
        alerts = [ev for ev in mine if ev["kind"] == "alert"]
        rows.append(f"<tr><td>{e(name)}</td><td class='n'>{seen:.1f}</td><td class='n'>{blind:.1f}</td><td class='n'>{len(alerts)}</td>"
                    f"<td class='n'>{sum(1 for a in alerts if a['feedback'] == 'real')}</td><td class='n'>{sum(1 for a in alerts if a['feedback'] == 'false')}</td></tr>")
    if not rows:
        return "".join(out) + "<p>No camera.</p>"
    out.append("<div class='scroll'><table><tr><th>Camera</th><th class='n'>Hours watched</th><th class='n'>Hours blind</th><th class='n'>Alerts</th>"
               f"<th class='n'>Marked real</th><th class='n'>Marked false</th></tr>{''.join(rows)}</table></div>")
    out.append("<p class='note'>Blind hours are when the picture was missing, black, stuck or moved. Time when this program or the computer "
               "was off is not counted in either column.</p>")
    rounds = [ev for ev in events if ev["kind"] in ("done", "unchecked")]
    if rounds:
        out.append("<h2>Rounds</h2>" + alerts_table(app, rounds, f"/report?day={text}"))
    out.append(f"<h2>Everything that day</h2><p><a href='/report.csv?day={text}'>Download for Excel</a></p>"
               + alerts_table(app, [ev for ev in events if ev["kind"] != "done"][:200], f"/report?day={text}"))
    return "".join(out)


def report_csv(app, day: str) -> bytes:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["time", "camera", "rule", "kind", "message", "verdict", "phone"])
    for ev in app.monitor.store.events(day=day, limit=100000)[::-1]:
        writer.writerow([ev["time"], _safe_cell(ev["camera"]), _safe_cell(ev["rule"]), ev["kind"], _safe_cell(ev["message"]), ev["feedback"], ev["sent"]])
    return out.getvalue().encode("utf-8-sig")


def settings_page(app) -> str:
    settings = app.monitor.settings()
    value = lambda key, default="": e(settings.get(key, default))
    secret = lambda key: (f'<input name="{key}" type="password" autocomplete="off" size="40" placeholder="{"saved: leave empty to keep" if settings.get(key) else ""}">'
                          + (f' <label><input type="checkbox" name="remove_{key}" value="1"> remove</label>' if settings.get(key) else ""))
    ways = notify.chosen(settings)
    return (
        "<p><a href='/cameras'>Cameras</a></p><h1>Phone alerts and settings</h1>"
        f"<p>{'Alerts are sent by ' + ' and '.join(ways) + '.' if ways else 'No phone alerts are set up: alerts only show on this computer.'}</p>"
        + app.form("/settings/save",
                   "<h2>Telegram (free, simplest)</h2><ol><li>In Telegram, open <b>@BotFather</b>, send <code>/newbot</code>, follow the steps and copy the key.</li>"
                   "<li>Paste the key below and press Save.</li><li>Open your new bot in Telegram, press Start and send it any word.</li>"
                   "<li>Press <b>Find my chat number</b> at the bottom, then put that number below and Save.</li></ol>"
                   + field("Bot key", secret("telegram_token"))
                   + field("Chat number", f'<input name="telegram_chat" value="{value("telegram_chat")}">')
                   + "<h2>Email</h2><p class='note'>Use an app password, not your normal password. Zoho India: smtp.zoho.in, port 465. Gmail: smtp.gmail.com, port 465.</p>"
                   + field("Mail server", f'<input name="email_host" value="{value("email_host")}" placeholder="smtp.zoho.in">')
                   + field("Port", f'<input name="email_port" value="{value("email_port", "465")}" size="5">')
                   + field("Your address", f'<input name="email_user" value="{value("email_user")}">')
                   + field("App password", secret("email_password"))
                   + field("Send alerts to", f'<input name="email_to" value="{value("email_to")}">')
                   + "<h2>Web address (for other services)</h2>"
                   + field("Address", f'<input name="webhook" value="{value("webhook")}" size="44" placeholder="https://...">')
                   + "<h2>Daily summary and storage</h2>"
                   + field("Send the daily summary at", f'<input name="summary_at" value="{value("summary_at", "08:00")}" size="6">')
                   + field("Keep alerts and pictures for", f'<input name="keep_days" type="number" min="1" max="365" value="{value("keep_days", 30)}" size="5"> days')
                   + "<button>Save</button>")
        + "<p>" + app.form("/settings/test", "<button>Send a test message</button>", inline=True)
        + " " + app.form("/settings/chats", "<button>Find my chat number</button>", inline=True) + "</p>"
        "<p class='note'>These keys and passwords are kept in a plain file, settings.json, in this program's data folder on this computer. "
        "Text and the alert picture are sent through the service you choose.</p>"
    )


def get(app, path: str, query: dict):
    """A page's inside as text, or (bytes, type, extra headers); None when the address is not ours."""
    name = query.get("name", "")
    if path == "/cameras":
        return STYLE + cameras_page(app)
    if path == "/camera":
        return STYLE + camera_page(app, name)
    if path == "/rule":
        return STYLE + rule_page(app, name, query.get("rule", ""))
    if path == "/area":
        return STYLE + area_page(app, name, query.get("rule", ""))
    if path == "/teach":
        return STYLE + teach_page(app, name, query.get("thing", ""))
    if path == "/report":
        return STYLE + report_page(app, query.get("day", ""))
    if path == "/settings":
        return STYLE + settings_page(app)
    if path == "/report.csv":
        day = query.get("day", "")
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            raise InputError("No such day")
        return report_csv(app, day), "text/csv; charset=utf-8", {"Content-Disposition": f'attachment; filename="alerts-{day}.csv"'}
    if path == "/static/draw.js":
        return SCRIPT.read_bytes(), "text/javascript; charset=utf-8", {}
    if path == "/picture":
        camera, file = query.get("camera", ""), query.get("file", "")
        folder = app.monitor.folder / camera
        if camera != Path(camera).name or camera in ("", ".", "..") or file != Path(file).name or not file.endswith(".jpg"):
            raise InputError("No such picture")
        picture = folder / file if file in ("latest.jpg", "teach-shot.jpg", "teach-preview.jpg") else folder / "pictures" / file
        if not picture.is_file():
            raise InputError("No such picture")
        return picture.read_bytes(), "image/jpeg", {}
    return None


def snapshot(app, name: str) -> None:
    """One picture from the camera now, for setting up before it is started."""
    source = camera_of(app, name)["source"]
    stop = threading.Event()
    image = None
    try:
        opened = open_source(source, stop)
        if isinstance(opened, Path):
            cv2 = cv()
            clip = cv2.VideoCapture(str(opened))
            clip.set(cv2.CAP_PROP_POS_FRAMES, int(clip.get(cv2.CAP_PROP_FRAME_COUNT)) // 3)
            found, frame = clip.read()
            clip.release()
            image = Image.fromarray(frame[:, :, ::-1]) if found else None
        else:
            end = time.monotonic() + 15
            while image is None and time.monotonic() < end:
                image = opened.read()
                if image is None:
                    time.sleep(0.3)
    except (OSError, ValueError) as exc:
        raise InputError(str(exc)) from exc
    finally:
        stop.set()
    if image is None:
        raise InputError("No picture came from the camera. Check the address, the password and that the camera is on.")
    folder = app.monitor.folder / name
    folder.mkdir(parents=True, exist_ok=True)
    picture = image.convert("RGB")
    picture.thumbnail((960, 960))
    picture.save(folder / "latest.jpg", "JPEG", quality=85)


def _points(text: str) -> list:
    try:
        points = json.loads(text or "[]")
        assert isinstance(points, list) and len(points) <= 500
        return [[min(1.0, max(0.0, float(x))), min(1.0, max(0.0, float(y)))] for x, y in points]
    except (ValueError, TypeError, AssertionError):
        raise InputError("The points could not be read. Try again.") from None


def post(app, path: str, fields: dict) -> tuple[str, str] | None:
    """(where to go next, message); None when the address is not ours."""
    monitor, name = app.monitor, fields.get("name", "").strip()
    here = f"/camera?name={q(name)}"
    try:
        if path == "/camera/save":
            if not valid_title(name):
                raise InputError("A camera name may use letters, digits, spaces, - and _")
            if name in monitor.cameras():
                raise InputError("There is already a camera with that name")
            monitor.save_camera(name, fields.get("source", "").strip(), float(fields.get("every") or 2), fields.get("preset", ""))
            return here, "Camera added. Press Take a picture now to check the address, then draw areas."
        if path == "/camera/source":
            camera_of(app, name)
            was_on = monitor.is_running(name)
            monitor.save_camera(name, fields.get("source", "").strip(), float(fields.get("every") or 2))
            if was_on:
                monitor.stop(name)
                monitor.start(name)
            return here, "Address changed."
        if path == "/camera/start":
            monitor.start(name)
            time.sleep(1.5)  # long enough to report a wrong address
            return here, ""
        if path == "/camera/stop":
            camera_of(app, name)
            monitor.stop(name)
            return here, ""
        if path == "/camera/snapshot":
            camera_of(app, name)
            if monitor.is_running(name):
                return here, "The camera is being watched: its picture updates by itself."
            snapshot(app, name)
            return here, ""
        if path == "/camera/delete":
            camera_of(app, name)
            monitor.delete_camera(name)
            return "/cameras", f"Camera '{name}' removed."
        if path == "/rule/add":
            camera_of(app, name)
            monitor.add_rule(name, rule_values(fields, fields.get("type", "")))
            return here, "Rule added."
        if path == "/rule/preset":
            camera_of(app, name)
            monitor.add_preset(name, fields.get("preset", ""))
            return here, "Rules added. Set their hours, draw their areas and teach them where asked."
        if path == "/rule/change":
            old = rule_of(app, name, fields.get("rule", ""))
            new = rule_values(fields, old["type"])
            for key in ("minutes", "limit", "percent"):
                new.setdefault(key, None)
            monitor.change_rule(name, old["id"], new)
            return here, "Saved."
        if path == "/rule/delete":
            monitor.remove_rule(name, rule_of(app, name, fields.get("rule", ""))["id"])
            return here, ""
        if path == "/rule/area":
            spec = rule_of(app, name, fields.get("rule", ""))
            points = _points(fields.get("points", ""))
            if points and len(points) < 3:
                raise InputError("An area needs at least three corners")
            monitor.change_rule(name, spec["id"], {"area": points or None})
            return here, "Area saved." if points else "The rule now covers the whole picture."
        if path in ("/teach/save", "/teach/forget"):
            camera_of(app, name)
            thing = fields.get("thing", "")
            if not valid_title(thing):
                raise InputError("No such thing to teach")
            there = f"/teach?name={q(name)}&thing={q(thing)}"
            lessons = monitor.lessons_for(name)
            if path == "/teach/forget":
                lessons.forget(thing)
                return there, "Forgotten."
            yes, no = _points(fields.get("yes", "")), _points(fields.get("no", ""))
            shot = monitor.folder / name / "teach-shot.jpg"
            if not (yes or no) or not shot.is_file():
                raise InputError("Click on the picture first")
            with Image.open(shot) as picture:
                lessons.add(thing, picture, yes, no)
            monitor.version += 1
            return there, "Saved." if lessons.model(thing) else "Saved. Now also click places of the other kind."
        if path == "/camera/unignore":
            camera_of(app, name)
            monitor.clear_ignored(name)
            return here, ""
        if path == "/alert/feedback":
            value = fields.get("value", "")
            if value not in ("real", "false", "ignore") or not fields.get("id", "").isdigit():
                raise InputError("Unknown choice")
            number, said = int(fields["id"]), ""
            if value == "ignore":
                if monitor.ignore(number):
                    said = "That spot will be ignored from now on. You can undo this at the bottom of the camera's rules."
                value = "false"
            monitor.store.mark(number, "feedback", value)
            back = fields.get("back", "")
            return back if re.fullmatch(r"/(camera|report)\?[\w%=&.-]*", back) else "/cameras", said
        if path == "/settings/save":
            values = {key: fields.get(key, "").strip() for key in ("telegram_chat", "email_host", "email_port", "email_user", "email_to",
                                                                  "webhook", "summary_at", "keep_days")}
            for key in ("telegram_token", "email_password"):
                if fields.get(key, "").strip():
                    values[key] = fields[key].strip()
                elif fields.get(f"remove_{key}"):
                    values[key] = ""
            if values["webhook"] and not values["webhook"].startswith(("http://", "https://")):
                raise InputError("The web address must start with http:// or https://")
            for key, low, high in (("email_port", 1, 65535), ("keep_days", 1, 365)):
                if values[key] and not (values[key].isdigit() and low <= int(values[key]) <= high):
                    raise InputError(f"{key.replace('_', ' ').capitalize()} must be a number from {low} to {high}")
            monitor.save_settings(values)
            return "/settings", "Saved."
        if path == "/settings/test":
            return "/settings", notify.deliver(monitor.settings(), "Site checks: this is a test message.")
        if path == "/settings/chats":
            token = monitor.settings().get("telegram_token")
            if not token:
                raise InputError("Save the bot key first")
            try:
                chats = notify.telegram_chats(token)
            except Exception as exc:
                raise InputError(f"Telegram could not be asked: {notify.why(exc, monitor.settings())}") from exc
            found = ", ".join(f"{number} ({who})" for number, who in chats)
            return "/settings", f"Chat numbers found: {found}" if chats else "None yet. Send your bot a message in Telegram, then press this again."
    except InputError:
        raise
    except ValueError as exc:
        raise InputError(str(exc)) from exc
    return None


def fallback(path: str, fields: dict) -> str:
    """Where to go after a refused change."""
    if path == "/camera/save":
        return "/cameras"
    if path.startswith("/settings"):
        return "/settings"
    if path.startswith("/teach"):
        return f"/teach?name={q(fields.get('name', ''))}&thing={q(fields.get('thing', ''))}"
    return f"/camera?name={q(fields.get('name', ''))}"
