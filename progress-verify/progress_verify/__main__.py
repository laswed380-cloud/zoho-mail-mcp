"""python -m progress_verify PROJECT_FOLDER   check the files in a folder
python -m progress_verify serve            the screen in your browser: cameras, rules, alerts, projects
python -m progress_verify setup            download the person detector the camera rules use
python -m progress_verify setup --helmets  also download the helmet and vest checker now
python -m progress_verify watch ADDRESS    only the camera-fault and movement watch, without rules
python -m progress_verify templates FILE   write the blank project workbook"""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime
from pathlib import Path

from .loaders import InputError, to_date
from .runner import run_checks


def _check(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="progress_verify",
        description="Check a contractor's bill and supplier invoices against the records. "
                    "Other commands: serve, setup, watch, templates.",
    )
    parser.add_argument("project", help="folder with the project workbook, or one file for each table")
    parser.add_argument("--out", help="where to write the reports (default: PROJECT/out)")
    parser.add_argument("--as-of", help="date invoices are payable on (default: today)")
    parser.add_argument("--vision-model", help="folder of an OpenVINO vision model, for an advisory look at photos")
    parser.add_argument("--device", default="CPU", help="device for the vision model (default: CPU)")
    args = parser.parse_args(argv)

    try:
        vision = None
        if args.vision_model:
            if not Path(args.vision_model).is_dir():
                raise InputError(f"vision model folder not found: {args.vision_model}")
            from .vision import OpenVinoBackend

            vision = OpenVinoBackend(args.vision_model, args.device)
        as_of = to_date(args.as_of, "--as-of") if args.as_of else date.today()
        run = run_checks(args.project, args.out, vision, as_of)
    except InputError as exc:
        print(f"Input problem: {exc}", file=sys.stderr)
        return 2
    except PermissionError as exc:
        print(f"Could not write or read {exc.filename}. If it is open in Excel, close it and run again.", file=sys.stderr)
        return 2
    except ImportError as exc:
        print(f"The vision check needs 'pip install openvino-genai pillow numpy' ({exc})", file=sys.stderr)
        return 2

    found = []
    if result := run.bill:
        currency = result.project.contract.currency
        if result.project.claim:
            print(f"Claimed this bill:     {currency} {result.claimed_gross:,.2f}")
            print(f"Certifiable this bill: {currency} {result.certified_gross + result.tender:,.2f}")
            print(f"Net payable:           {currency} {result.net:,.2f}")
        print(f"Verified progress:     {result.progress_pct:.1f}% of BOQ value")
        found += result.issues
    if purchases := run.purchases:
        currency = purchases.data.contract.currency
        print(f"Invoices to pay:       {currency} {purchases.billed:,.2f} billed, "
              f"{purchases.payable:,.2f} payable, {purchases.held:,.2f} held")
        found += purchases.issues
    errors = sum(i.severity == "error" for i in found)
    warnings = sum(i.severity == "warning" for i in found)
    print(f"Errors: {errors}   Things to check: {warnings}")
    for path in run.files:
        print(f"Written: {path}")
    return 0


def _serve(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="progress_verify serve", description="The screen in your browser.")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--data", default="~/progress-verify-data", help="where projects are kept")
    parser.add_argument("--no-browser", action="store_true", help="do not open the browser")
    args = parser.parse_args(argv)
    from .web import serve

    return serve(args.data, args.port, not args.no_browser)


def _setup(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="progress_verify setup", description="Get what the camera rules need, once.")
    parser.add_argument("--data", default="~/progress-verify-data", help="where projects are kept")
    parser.add_argument("--helmets", action="store_true", help="also get the helmet and vest checker (a large download)")
    args = parser.parse_args(argv)
    from .cameras import detect, ppe, teach

    try:
        teach.cv()
        models = Path(args.data).expanduser() / "models"
        detect.Detector(detect.fetch_model(models))  # downloads, checks and loads it
        if args.helmets:
            ppe.fetch(models)
            ppe.Checker(models)
    except (ValueError, OSError) as exc:
        print(f"The camera rules are not ready: {exc}", file=sys.stderr)
        return 2
    print("The camera rules are ready.")
    return 0


def _watch(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="progress_verify watch", description="Watch a camera for faults and movement.")
    parser.add_argument("source", help="rtsp:// or http:// address, webcam number, video file or folder of pictures")
    parser.add_argument("--name", default="camera")
    parser.add_argument("--out", help="where alerts and pictures go (default: watch-NAME)")
    parser.add_argument("--hours", default="08:00-18:00", help="working hours (default: 08:00-18:00)")
    parser.add_argument("--days", default="mon-sat", help="working days (default: mon-sat)")
    parser.add_argument("--every", type=float, default=2.0, help="seconds between looks")
    parser.add_argument("--movement", type=float, default=1.0, help="percent of the picture that must change")
    parser.add_argument("--zone", action="append", default=[], metavar="L,T,R,B", help="watch only this part, in percent")
    parser.add_argument("--notify", default="", help="web address that is sent each alert's text")
    parser.add_argument("--start", help="for a video file: when it was recorded, YYYY-MM-DD HH:MM")
    args = parser.parse_args(argv)
    try:
        from .watch import Settings, run

        settings = Settings(
            name=args.name, source=args.source, every=args.every, hours=args.hours, days=args.days,
            movement=args.movement, zones=[z.split(",") for z in args.zone], notify=args.notify,
        )
        out = Path(args.out or f"watch-{args.name}")
        start = datetime.strptime(args.start, "%Y-%m-%d %H:%M") if args.start else None
        print(f"Watching {args.name}. Alerts go to {out / 'alerts.csv'}. Press Ctrl+C to stop.")
        count = run(settings, out, start=start,
                    on_alert=lambda a: print(f"{a.time:%d %b %H:%M:%S}  {a.message}"))
    except KeyboardInterrupt:
        return 0
    except (ValueError, ImportError) as exc:
        print(f"Input problem: {exc}", file=sys.stderr)
        return 2
    print(f"{count} alert(s).")
    return 0


def _templates(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="progress_verify templates", description="Write the blank project workbook.")
    parser.add_argument("file", nargs="?", default="project.xlsx")
    args = parser.parse_args(argv)
    from .templates import write

    if Path(args.file).exists():
        print(f"{args.file} already exists; choose another name", file=sys.stderr)
        return 2
    write(args.file)
    print(f"Written: {args.file}")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    for stream in (sys.stdout, sys.stderr):  # a Windows code page cannot print every character
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    commands = {"serve": _serve, "setup": _setup, "watch": _watch, "templates": _templates}
    if argv and argv[0] in commands:
        return commands[argv[0]](argv[1:])
    return _check(argv)


if __name__ == "__main__":
    sys.exit(main())
