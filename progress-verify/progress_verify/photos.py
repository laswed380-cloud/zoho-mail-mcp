"""Photo evidence: missing files, reuse, capture date and capture place.

These catch careless or lazy evidence. EXIF date and GPS can be edited, so a
photo that passes is not proof."""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from .model import Contract, Issue, key

try:
    import numpy as np
    from PIL import Image
except ImportError:  # the other checks still run without them
    np = Image = None

NEAR_DUPLICATE_BITS = 6  # out of 63


@dataclass
class PhotoUse:
    ref: str
    code: str
    location: str
    date: date
    kind: str  # "measurement" | "check"

    @property
    def place(self) -> tuple[str, str]:
        return (self.code, key(self.location))

    @property
    def label(self) -> str:
        return f"{self.code} {self.location}"


def resolve(root: Path, ref: str) -> Path | None:
    """The file for a photo reference. Only files inside the project folder count."""
    for candidate in (root / ref, root / "photos" / ref):
        try:
            path = candidate.resolve()
            if path.is_relative_to(root) and path.is_file():
                return path
        except (OSError, ValueError):  # not a possible file name
            pass
    return None


def perceptual_hash(image) -> int | None:
    """DCT hash: stays close after resizing, recompression or a brightness change."""
    pixels = np.asarray(image.convert("L").resize((32, 32), Image.LANCZOS), dtype=float)
    if pixels.std() < 4:  # nearly blank images would all look alike
        return None
    n = np.arange(32)
    basis = np.cos(np.pi * (2 * n[None, :] + 1) * n[:, None] / 64)
    low = (basis @ pixels @ basis.T)[:8, :8].ravel()[1:]
    return int("".join("1" if bit else "0" for bit in low > np.median(low)), 2)


def same_picture(a: Path, b: Path) -> str | None:
    """'identical' (the same file), 'alike' (nearly the same picture) or None."""
    if a.read_bytes() == b.read_bytes():
        return "identical"
    if Image is None:
        return None
    try:
        with Image.open(a) as one, Image.open(b) as two:
            first, second = perceptual_hash(one), perceptual_hash(two)
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        return None
    if first is None or second is None or bin(first ^ second).count("1") > NEAR_DUPLICATE_BITS:
        return None
    return "alike"


def _degrees(values, ref) -> float:
    d, m, s = (float(v) for v in values)
    return (-1 if str(ref).upper() in ("S", "W") else 1) * (d + m / 60 + s / 3600)


def read_metadata(image) -> tuple[date | None, tuple[float, float] | None]:
    exif = image.getexif()
    captured = location = None
    if taken := exif.get_ifd(0x8769).get(36867) or exif.get(306):
        try:
            captured = datetime.strptime(str(taken)[:10], "%Y:%m:%d").date()
        except ValueError:
            pass
    gps = exif.get_ifd(0x8825)
    if 2 in gps and 4 in gps:
        try:
            location = (_degrees(gps[2], gps.get(1, "N")), _degrees(gps[4], gps.get(3, "E")))
        except (TypeError, ValueError, ZeroDivisionError):
            pass
    return captured, location


def distance_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6_371_000 * math.asin(math.sqrt(h))


def check_photos(root: Path, uses: list[PhotoUse], contract: Contract) -> tuple[list[Issue], set[tuple[str, str]]]:
    """Returns the issues and the (item, location) places whose photo evidence has a problem."""
    issues: list[Issue] = []
    bad: set[tuple[str, str]] = set()

    def flag(severity: str, message: str, affected: list[PhotoUse]) -> None:
        issues.append(Issue(severity, "photo", message, affected[0].code, affected[0].location))
        bad.update(u.place for u in affected)

    files: dict[Path, list[PhotoUse]] = {}
    for use in uses:
        if path := resolve(root, use.ref):
            files.setdefault(path, []).append(use)
        else:
            flag("error", f"Photo '{use.ref}' is not in the project folder", [use])
    if files and Image is None:
        issues.append(Issue("warning", "photo", "Photo checks were skipped: install pillow and numpy"))
        return issues, bad

    seen: dict[str, tuple] = {}  # file content -> (capture date, gps, hash)
    by_content: dict[str, list[PhotoUse]] = {}
    for path, path_uses in files.items():
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest not in seen:
            try:
                with Image.open(path) as image:
                    seen[digest] = (*read_metadata(image), perceptual_hash(image))
            except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
                flag("error", f"'{path.name}' could not be opened as a photo", path_uses)
                continue
        by_content.setdefault(digest, []).extend(path_uses)

    undated = 0
    for digest, same in by_content.items():
        captured, gps, _ = seen[digest]
        first = min(same, key=lambda u: u.date)
        labels = " and ".join(sorted({u.label for u in same}))
        measured_on = sorted({u.date for u in same if u.kind == "measurement"})
        if len({u.place for u in same}) > 1:
            flag("warning", f"The same photo '{first.ref}' is used for {labels}", same)
        elif len(measured_on) > 1:
            days = ", ".join(map(str, measured_on))
            flag("warning", f"Photo '{first.ref}' is offered again as new evidence ({days})", same)
        if captured is None:
            undated += 1
        elif (age := (first.date - captured).days) > contract.max_photo_age_days:
            flag("warning", f"Photo '{first.ref}' was taken on {captured}, {age} days before the record it supports", same)
        elif age < -1:
            flag("warning", f"Photo '{first.ref}' was taken on {captured}, after the record dated {first.date}", same)
        if gps and contract.site_lat is not None:
            away = distance_m(gps, (contract.site_lat, contract.site_lon))
            if away > contract.site_radius_m:
                flag("warning", f"Photo '{first.ref}' was taken {away:,.0f} m from the site", same)

    hashed = [d for d in by_content if seen[d][2] is not None]
    for index, a in enumerate(hashed):
        for b in hashed[index + 1 :]:
            if bin(seen[a][2] ^ seen[b][2]).count("1") > NEAR_DUPLICATE_BITS:
                continue
            one, two = by_content[a], by_content[b]
            if {u.place for u in one} != {u.place for u in two}:
                flag("warning", f"Photos '{one[0].ref}' ({one[0].label}) and '{two[0].ref}' ({two[0].label}) look almost the same", one + two)

    if undated:
        issues.append(Issue("info", "photo", f"{undated} photo(s) have no capture date inside the file (chat apps often remove it), so their date was not checked"))
    return issues, bad
