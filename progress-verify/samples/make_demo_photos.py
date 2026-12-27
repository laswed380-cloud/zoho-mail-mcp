"""Draw the stand-in photos of the demo project (coloured blocks with a label, not real photos).

    python samples/make_demo_photos.py

Each photo gets the date of the first record that uses it and the site's GPS
position, apart from the faults planted below."""

from __future__ import annotations

import csv
import random
from datetime import date
from pathlib import Path

from PIL import Image, ImageDraw

PROJECT = Path(__file__).parent / "demo_project"
SITE = (12.9716, 77.5946)
PLANTED_DATE = {"wp_b_membrane.jpg": date(2026, 9, 2)}  # an old photo offered for December work
PLANTED_PLACE = {"exc_bay2.jpg": (13.0500, 77.5946)}  # about 9 km from the site
NO_METADATA = {"plaster_f2.jpg"}  # as after forwarding through a chat app


def _dms(value):
    degrees = int(value)
    minutes = int((value - degrees) * 60)
    return (float(degrees), float(minutes), round((value - degrees - minutes / 60) * 3600, 3))


def draw(path: Path, taken: date | None, place=SITE) -> None:
    rng = random.Random(path.name)
    image = Image.new("RGB", (320, 240), (rng.randrange(80, 200),) * 3)
    pen = ImageDraw.Draw(image)
    for _ in range(14):
        x, y = rng.randrange(0, 280), rng.randrange(0, 180)
        colour = (rng.randrange(256), rng.randrange(256), rng.randrange(256))
        pen.rectangle([x, y, x + rng.randrange(20, 120), y + rng.randrange(20, 90)], fill=colour)
    pen.rectangle([0, 218, 320, 240], fill=(0, 0, 0))
    pen.text((6, 224), "DEMO, NOT A REAL PHOTO", fill=(255, 255, 255))
    exif = Image.Exif()
    if taken:
        exif[0x8769] = {36867: taken.strftime("%Y:%m:%d 10:00:00")}
        exif[0x8825] = {1: "N", 2: _dms(place[0]), 3: "E", 4: _dms(place[1])}
    image.save(path, "JPEG", quality=80, exif=exif)


# table, column naming the photos, column with the date
SOURCES = [
    ("measurements.csv", "Photos", "Date"), ("checks.csv", "Photos", "Date"), ("deliveries.csv", "Photos", "Date"),
    ("defects.csv", "Photos", "Raised"), ("defects.csv", "Closure photos", "Closed"), ("labels.csv", "Photo", None),
]


def rows(name: str) -> list[dict]:
    with (PROJECT / name).open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def main() -> None:
    first_used: dict[str, date] = {}
    delivered = {row["Delivery note"]: row["Date"] for row in rows("deliveries.csv")}
    for name, column, dated in SOURCES:
        for row in rows(name):
            for photo in filter(None, row[column].split(";")):
                day = date.fromisoformat(row[dated] if dated else delivered[row["Delivery note"]])
                first_used[photo] = min(day, first_used.get(photo, day))
    (PROJECT / "photos").mkdir(exist_ok=True)
    for photo, day in first_used.items():
        taken = None if photo in NO_METADATA else PLANTED_DATE.get(photo, day)
        draw(PROJECT / "photos" / photo, taken, PLANTED_PLACE.get(photo, SITE))
    print(f"{len(first_used)} demo photos written to {PROJECT / 'photos'}")


if __name__ == "__main__":
    main()
