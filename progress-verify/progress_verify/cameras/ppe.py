"""Says which people in a picture wear a safety helmet and a high-visibility vest.

Two models from the Hugging Face project infra-intelligence/ppe-rfdetr-small
(Apache-2.0), downloaded once: a detector for people, heads and vests, and a
classifier that says whether a head wears a safety helmet. The way their answers
are put together is a shortened form of that project's post-processing code
(Apache-2.0, Copyright 2026 Infra Intelligence)."""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

from . import detect
from .teach import cv

_AT = ("https://huggingface.co/infra-intelligence/ppe-rfdetr-small/resolve/"
       "9e01a6f2b8d434df6ca9c664711eb0d07e18c076/")
FILES = (  # name, bytes, sha256
    ("ppe_rfdetr_small_v1.onnx", 114291832, "bda7b9bc61290d315ad37fb272e50b0c97d37cd678b6083a77fa662f3ab45670"),
    ("ppe_head_cls_v1.onnx", 94689524, "a741e51e698a02d1611cd86bf7cbc0badc1784e0ac607791f124c5d203048c38"),
)
MEGABYTES = round(sum(size for _, size, _ in FILES) / 1e6)
PERSON, HEAD, VEST = 0, 1, 2
# The thresholds the model's authors chose; not tuned again here.
PERSON_LEAST, PART_LEAST, HELMET_LEAST, SMALLEST = 0.4, 0.3, 0.5, 64


@dataclass(frozen=True)
class Worker:
    box: tuple[float, float, float, float]  # left, top, right, bottom, as shares of the picture
    score: float
    helmet: str  # on, off, unknown
    vest: str


def files_there(folder: Path) -> bool:
    """A quick look, without reading the files through."""
    return all((folder / name).is_file() and (folder / name).stat().st_size == size for name, size, _ in FILES)


def fetch(folder: Path, say=print) -> None:
    """Download both models once, each checked against the expected file."""
    for name, size, sha256 in FILES:
        detect.fetch_file(folder / name, _AT + name, size, sha256, "helmet and vest checker", say)


def frame_around(boxes: list, wide: int, high: int) -> tuple[int, int, int, int]:
    """The part of the picture to look at: around the people, and never a narrow strip,
    which the model would have to stretch out of shape."""
    if not boxes:
        return 0, 0, wide, high
    left, top = min(b[0] for b in boxes) * wide, min(b[1] for b in boxes) * high
    right, bottom = max(b[2] for b in boxes) * wide, max(b[3] for b in boxes) * high
    across, down = (right - left) * 1.3 + 16, (bottom - top) * 1.3 + 16
    across = min(wide, max(across, down * 0.8))
    down = min(high, max(down, across * 0.6))
    left = min(max(0.0, (left + right - across) / 2), wide - across)
    top = min(max(0.0, (top + bottom - down) / 2), high - down)
    return int(left), int(top), int(round(left + across)), int(round(top + down))


def _centre(box) -> tuple[float, float]:
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def _in_band(part, person, top: float, bottom: float) -> bool:
    """Is the middle of the part inside this band of the person's box (a tenth of play at the sides)?"""
    x, y = _centre(part)
    wide, high = person[2] - person[0], person[3] - person[1]
    return (person[0] - 0.1 * wide <= x <= person[2] + 0.1 * wide
            and person[1] + (top - 0.1) * high <= y <= person[1] + bottom * high)


def put_together(rows: np.ndarray, helmet_chance) -> list[tuple]:
    """(box in pixels, score, helmet, vest) for each person.

    `rows` are the detector's [left, top, right, bottom, score, kind] in pixels;
    `helmet_chance(boxes)` gives, for each head box, the chance that it wears a helmet."""
    rows = sorted(rows.tolist(), key=lambda r: -r[4])
    people = [(r[:4], r[4]) for r in rows if int(r[5]) == PERSON and r[4] >= PERSON_LEAST]
    heads: list = []
    for r in rows:
        if int(r[5]) == HEAD and r[4] >= PART_LEAST and all(detect.overlap(r[:4], h[0]) <= 0.5 for h in heads):
            heads.append((r[:4], r[4]))
    for box, _ in people:  # no head found: judge the top middle of the person instead
        wide, high = box[2] - box[0], box[3] - box[1]
        if high >= SMALLEST and not any(_in_band(h, box, 0.0, 0.35) for h, _ in heads):
            side = min(wide * 0.7, high * 0.2)
            middle = (box[0] + box[2]) / 2
            heads.append(([middle - side / 2, box[1], middle + side / 2, box[1] + side], PART_LEAST))
    vests = [(r[:4], r[4]) for r in rows if int(r[5]) == VEST and r[4] >= PART_LEAST]
    helmets = helmet_chance([h for h, _ in heads]) if heads else []
    out, heads_used, vests_used = [], set(), set()
    for box, score in sorted(people, key=lambda p: p[0][1] - p[0][3]):  # tallest first: nearest the camera
        head = max((i for i, (h, _) in enumerate(heads) if i not in heads_used and _in_band(h, box, 0.0, 0.35)),
                   key=lambda i: heads[i][1], default=None)
        vest = max((i for i, (v, _) in enumerate(vests) if i not in vests_used and _in_band(v, box, 0.15, 0.75)),
                   key=lambda i: vests[i][1], default=None)
        helmet = "unknown"
        if head is not None:
            heads_used.add(head)
            helmet = "on" if helmets[head] >= HELMET_LEAST else "off"
        if vest is not None:
            vests_used.add(vest)
        # A missing vest is only said of someone seen well enough for the head to show.
        vest_state = "on" if vest is not None else "off" if head is not None and box[3] - box[1] >= SMALLEST else "unknown"
        out.append((box, score, helmet, vest_state))
    return out


class Checker:
    def __init__(self, folder: Path, threads: int | None = None):
        try:
            import onnxruntime
        except ImportError as exc:
            raise ValueError(detect.not_loaded("onnxruntime", exc)) from exc
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = threads or max(1, (os.cpu_count() or 2) // 2)
        cv()
        self.detector, self.classifier = (onnxruntime.InferenceSession(str(folder / name), options, providers=["CPUExecutionProvider"])
                                          for name, _, _ in FILES)
        self.lock = threading.Lock()  # one picture at a time, so cameras share the processor

    def _helmets(self, image: Image.Image, boxes: list) -> list[float]:
        crops = []
        for left, top, right, bottom in boxes[:40]:
            side = max(right - left, bottom - top) * 1.3
            x, y = (left + right) / 2, (top + bottom) / 2
            square = image.crop((int(x - side / 2), int(y - side / 2), int(x + side / 2), int(y + side / 2)))
            crops.append(np.asarray(square.resize((224, 224), Image.BICUBIC), dtype=np.float32))
        chances = self.classifier.run(["p_helmet"], {"image": np.stack(crops).transpose(0, 3, 1, 2)})[0]
        return [float(c) for c in chances] + [1.0] * max(0, len(boxes) - 40)  # beyond forty heads: not judged bare

    def __call__(self, image: Image.Image, around: list | None = None) -> list[Worker]:
        """`around` are boxes of people, as shares of the picture, to look at closely."""
        image = image.convert("RGB")
        wide, high = image.size
        frame = frame_around(around or [], wide, high)
        part = image.crop(frame)
        small = cv().resize(np.asarray(part), (512, 512), interpolation=cv().INTER_LINEAR)
        data = small.astype(np.float32).transpose(2, 0, 1)[None]
        with self.lock:
            rows = self.detector.run(["dets6"], {"image": data})[0][0]
            rows = rows[rows[:, 4] >= 0.05]
            rows = rows * np.array([part.width, part.height, part.width, part.height, 1, 1], dtype=np.float32)
            people = put_together(rows, lambda boxes: self._helmets(part, boxes))
        return [Worker(((box[0] + frame[0]) / wide, (box[1] + frame[1]) / high,
                        (box[2] + frame[0]) / wide, (box[3] + frame[1]) / high), float(score), helmet, vest)
                for box, score, helmet, vest in people]
