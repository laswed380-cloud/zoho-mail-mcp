"""Teach by clicking: learns what a thing looks like to one camera (birds, feed, a dust net).

It goes by colour and texture, so a new kind of light (hard sun, night) may need
a few more clicks on a picture taken in that light."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import numpy as np
from PIL import Image

from .detect import not_loaded

WIDTH = 480  # pictures are worked on at this width
STEPS = 16
WEIGHTS = np.array([1.0, 0.94, 0.94, 0.3], dtype=np.float32)


def cv():
    try:
        import cv2
    except ImportError as exc:
        raise ValueError(not_loaded("opencv-python-headless", exc)) from exc
    return cv2


def shrink(image: Image.Image) -> Image.Image:
    wide, high = image.size
    return image.convert("RGB").resize((WIDTH, max(1, round(high * WIDTH / wide))), Image.BILINEAR)


def features(image: Image.Image) -> np.ndarray:
    """For every point: lightness, two colour values and roughness, each 0..1."""
    cv2 = cv()
    lab = cv2.cvtColor(np.asarray(shrink(image)), cv2.COLOR_RGB2LAB).astype(np.float32)
    light = lab[..., 0]
    mean = cv2.blur(light, (9, 9))
    rough = np.sqrt(np.maximum(cv2.blur(light * light, (9, 9)) - mean * mean, 0))
    smooth = cv2.blur(lab, (5, 5))
    colour = [np.clip(smooth[..., i] - 128, -40, 40) / 80 + 0.5 for i in (1, 2)]
    return np.dstack([smooth[..., 0] / 255, *colour, np.clip(rough / 50, 0, 1)]).astype(np.float32)


def _patches(values: np.ndarray, points: list) -> np.ndarray:
    high, wide = values.shape[:2]
    out = [np.empty((0, 4), np.float32)]
    for x, y in points:
        cx, cy = min(wide - 1, max(0, int(x * wide))), min(high - 1, max(0, int(y * high)))
        out.append(values[max(cy - 2, 0) : cy + 3, max(cx - 2, 0) : cx + 3].reshape(-1, 4))
    return np.vstack(out)


class Model:
    """A look-up table made from the clicked examples."""

    def __init__(self, yes: np.ndarray, no: np.ndarray, neighbours: int = 9):
        if not len(yes) or not len(no):
            raise ValueError("Click at least one place that is it, and one place that is not")
        rng = np.random.default_rng(0)
        cap = 1500
        yes, no = (a if len(a) <= cap else a[rng.choice(len(a), cap, replace=False)] for a in (yes, no))
        known = np.vstack([yes, no]) * WEIGHTS
        answer = np.r_[np.ones(len(yes)), np.zeros(len(no))]
        axis = (np.arange(STEPS, dtype=np.float32) + 0.5) / STEPS
        grid = np.stack(np.meshgrid(axis, axis, axis, axis, indexing="ij"), -1).reshape(-1, 4) * WEIGHTS
        k = min(neighbours, len(known))
        square = (known * known).sum(1)
        table = np.empty(len(grid), dtype=bool)
        for start in range(0, len(grid), 4096):
            part = grid[start : start + 4096]
            distance = (part * part).sum(1)[:, None] + square[None] - 2 * part @ known.T
            nearest = np.argpartition(distance, k - 1, axis=1)[:, :k]
            table[start : start + 4096] = answer[nearest].mean(1) > 0.55
        self.table = table

    def mask(self, image: Image.Image) -> np.ndarray:
        """Where the taught thing is, on the shrunk picture."""
        cv2 = cv()
        step = np.minimum((features(image) * STEPS).astype(np.int32), STEPS - 1)
        index = ((step[..., 0] * STEPS + step[..., 1]) * STEPS + step[..., 2]) * STEPS + step[..., 3]
        found = self.table[index].astype(np.uint8)
        return cv2.morphologyEx(found, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8)).astype(bool)


class Lessons:
    """The pictures and clicks saved for one camera."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.cache: dict[str, tuple[int, Model]] = {}

    def _file(self, thing: str) -> Path:
        return self.folder / thing / "clicks.json"

    def read(self, thing: str) -> list[dict]:
        try:
            return json.loads(self._file(thing).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []

    def things(self) -> list[str]:
        return sorted(p.parent.name for p in self.folder.glob("*/clicks.json"))

    def add(self, thing: str, image: Image.Image, yes: list, no: list) -> None:
        lessons = self.read(thing)
        folder = self.folder / thing
        folder.mkdir(parents=True, exist_ok=True)
        name = f"picture-{len(lessons) + 1:03d}.jpg"
        picture = image.convert("RGB")
        picture.thumbnail((960, 960))
        picture.save(folder / name, "JPEG", quality=90)
        lessons.append({"picture": name, "yes": yes, "no": no})
        self._file(thing).write_text(json.dumps(lessons), encoding="utf-8")
        self.cache.pop(thing, None)

    def forget(self, thing: str) -> None:
        self.cache.pop(thing, None)
        shutil.rmtree(self.folder / thing, ignore_errors=True)

    def model(self, thing: str) -> Model | None:
        """None until it has been taught both what is and what is not the thing."""
        try:
            stamp = self._file(thing).stat().st_mtime_ns
        except OSError:
            return None
        if thing not in self.cache or self.cache[thing][0] != stamp:
            yes, no = [np.empty((0, 4), np.float32)], [np.empty((0, 4), np.float32)]
            for lesson in self.read(thing):
                with Image.open(self.folder / thing / lesson["picture"]) as picture:
                    values = features(picture)
                yes.append(_patches(values, lesson["yes"]))
                no.append(_patches(values, lesson["no"]))
            try:
                self.cache[thing] = (stamp, Model(np.vstack(yes), np.vstack(no)))
            except ValueError:
                return None
        return self.cache[thing][1]
