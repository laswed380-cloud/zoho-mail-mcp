"""Finds people, vehicles and animals in a picture (D-FINE nano, Apache-2.0 licence)."""

from __future__ import annotations

import hashlib
import os
import threading
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

MODEL_NAME = "dfine_n_coco.onnx"
MODEL_URL = ("https://huggingface.co/onnx-community/dfine-nano-coco-ONNX/resolve/"
             "89df95b0e8575ff9879f13351bafe69bbe8e6823/onnx/model.onnx")
MODEL_SHA256 = "f7febe9695cd6f71120abbeb0642d3d6b6c6bcc36f0ba1d79b66d302b5860814"
MODEL_BYTES = 15434994
SIDE = 640
NAMES = {0: "person", 1: "bicycle", 2: "car", 3: "motorbike", 5: "bus", 7: "truck",
         14: "bird", 15: "cat", 16: "dog", 17: "horse", 18: "sheep", 19: "cow"}
KINDS = {number: "person" if number == 0 else "vehicle" if number < 14 else "animal" for number in NAMES}


@dataclass(frozen=True)
class Found:
    kind: str  # person, vehicle, animal
    name: str
    score: float
    box: tuple[float, float, float, float]  # left, top, right, bottom, as shares of the picture


def not_loaded(package: str, exc: ImportError) -> str:
    """Why a part could not be loaded, and what to do about it."""
    if "DLL load failed" in str(exc):  # Windows without Microsoft's C++ runtime
        return (f"{package} could not start ({exc}). Install the Microsoft Visual C++ Redistributable from "
                "https://aka.ms/vs/17/release/vc_redist.x64.exe and start Site checks again.")
    return f"{package} could not be loaded ({exc}). Try: pip install {package}"


def file_ok(path: Path, size: int = MODEL_BYTES, sha256: str = MODEL_SHA256) -> bool:
    if not path.is_file() or path.stat().st_size != size:
        return False
    digest = hashlib.sha256()
    with path.open("rb") as file:
        while chunk := file.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest() == sha256


def fetch_file(path: Path, url: str, size: int, sha256: str, what: str, say=print) -> Path:
    """Download a file once. A file that is not exactly the expected one is thrown away."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if file_ok(path, size, sha256):
        return path
    part = path.with_name(path.name + ".part")
    say(f"Downloading the {what} ({size / 1e6:.0f} MB, once)...")
    try:
        with urllib.request.urlopen(url, timeout=60) as response, part.open("wb") as out:
            while (chunk := response.read(1 << 20)) and out.tell() <= size:
                out.write(chunk)
    except OSError as exc:
        part.unlink(missing_ok=True)
        raise ValueError(f"The {what} could not be downloaded ({exc}). Check the internet connection.") from exc
    if not file_ok(part, size, sha256):
        part.unlink(missing_ok=True)
        raise ValueError(f"The downloaded {what} is not the expected file, so it was not used.")
    os.replace(part, path)
    return path


def fetch_model(folder: Path, say=print) -> Path:
    return fetch_file(folder / MODEL_NAME, MODEL_URL, MODEL_BYTES, MODEL_SHA256, "person detector", say)


def overlap(a: tuple, b: tuple) -> float:
    """Share of the two boxes' joint area that they have in common."""
    wide = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    high = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    both = wide * high
    total = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - both
    return both / total if total > 0 else 0.0


def without_doubles(found: list[Found]) -> list[Found]:
    """Keep the surest of two boxes that cover the same thing, so people are not counted twice."""
    kept: list[Found] = []
    for one in sorted(found, key=lambda f: -f.score):
        if not any(one.kind == other.kind and overlap(one.box, other.box) > 0.7 for other in kept):
            kept.append(one)
    return kept


class Detector:
    def __init__(self, path: Path, threads: int | None = None):
        try:
            import onnxruntime
        except ImportError as exc:
            raise ValueError(not_loaded("onnxruntime", exc)) from exc
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = threads or max(1, (os.cpu_count() or 2) // 2)
        self.session = onnxruntime.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])
        self.input = self.session.get_inputs()[0].name
        self.lock = threading.Lock()  # one picture at a time, so cameras share the processor

    def __call__(self, image: Image.Image, least: float = 0.3) -> list[Found]:
        rgb = image.convert("RGB").resize((SIDE, SIDE), Image.BILINEAR)
        data = np.asarray(rgb, dtype=np.float32).transpose(2, 0, 1)[None] / 255.0
        with self.lock:
            logits, boxes = self.session.run(["logits", "pred_boxes"], {self.input: data})
        chance = 1 / (1 + np.exp(-logits[0]))
        found = []
        for number, score, (cx, cy, w, h) in zip(chance.argmax(1), chance.max(1), boxes[0]):
            number = int(number)
            if score >= least and number in NAMES:
                box = tuple(float(np.clip(v, 0, 1)) for v in (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2))
                found.append(Found(KINDS[number], NAMES[number], float(score), box))
        return without_doubles(found)
