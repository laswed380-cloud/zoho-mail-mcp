"""Optional: a local vision model names the kind of work it sees in a photo, and that
is compared with the BOQ item the photo was offered for.

The model is asked to pick a trade, not "does this photo show X?": a small model
answers yes to almost any such question. The result is advisory. It never changes
a quantity or an amount, and it cannot measure. The model also reads text written
on a picture, so a caption can sway it."""

from __future__ import annotations

import re
from pathlib import Path

# trade: (pattern in the model's answer, words that mean this trade in a BOQ description)
TRADES = {
    "excavation": (r"excavat", ["excavat", "earthwork", "earth work", "trench"]),
    "concreting": (r"concret", ["concrete", "rcc", "pcc"]),
    "reinforcement steel": (r"reinforc|rebar", ["reinforcement", "rebar", "tmt", "fe415", "fe500", "fe550"]),
    "shuttering or formwork": (r"shutter|formwork", ["shuttering", "formwork", "centering"]),
    "brick or block masonry": (r"masonry|brick", ["brick", "masonry", "blockwork"]),
    "plastering": (r"plaster", ["plaster"]),
    "tiling": (r"til(e|ing)", ["tile", "tiling", "flooring", "granite", "marble"]),
    "painting": (r"paint", ["paint", "putty", "distemper", "primer"]),
    "waterproofing": (r"waterproof", ["waterproof", "water proof", "damp proof"]),
    "plumbing": (r"plumb", ["plumbing", "pipe", "sanitary", "water supply"]),
    "electrical work": (r"electric", ["electric", "wiring", "conduit", "cable"]),
    "steel welding": (r"weld", ["structural steel", "welding", "fabrication", "truss"]),
    "carpentry": (r"carpent", ["carpentry", "joinery", "wood", "timber", "plywood", "door", "window"]),
}
NONE = "none of these"
PROMPT = (
    "Which one kind of construction work does this photo mainly show? Choose exactly one from "
    f"this list: {', '.join(TRADES)}, {NONE}. Reply with the choice only."
)


def expected_trades(description: str) -> set[str]:
    """The trades whose photos would be reasonable evidence for this BOQ item."""
    text = description.casefold()
    found = {trade for trade, (_, words) in TRADES.items()
             if any(re.search(r"\b" + re.escape(word), text) for word in words)}
    if "concreting" in found:  # steel and shuttering are visible before the pour
        found |= {"reinforcement steel", "shuttering or formwork"}
    elif "reinforcement steel" in found:
        found.add("concreting")
    return found


def read_trade(answer: str) -> str | None:
    """The single trade named in the model's answer, or None."""
    text = answer.casefold()
    named = [trade for trade, (pattern, _) in TRADES.items() if re.search(r"\b(?:" + pattern + ")", text)]
    if re.search(r"\bnone\b", text):
        named.append(NONE)
    return named[0] if len(named) == 1 else None


def check(backend, image_path: Path, description: str) -> tuple[str, str]:
    """Returns (verdict, what the model saw). backend: anything with ask(image_path, prompt) -> str."""
    wanted = expected_trades(description)
    if not wanted:
        return "not checked", "no trade recognised in the item description"
    answer = backend.ask(image_path, PROMPT)
    seen = read_trade(answer)
    if seen is None:
        return "unclear", " ".join(answer.split())[:120]
    return ("matches" if seen in wanted else "does not match"), seen


class OpenVinoBackend:
    """A vision-language model in OpenVINO format, run on this computer."""

    def __init__(self, model_dir: str | Path, device: str = "CPU", max_side: int = 768):
        import openvino_genai  # optional dependency

        self.pipeline = openvino_genai.VLMPipeline(str(model_dir), device)
        self.name = f"{Path(model_dir).name} on {device}"
        self.max_side = max_side

    def ask(self, image_path: Path, prompt: str) -> str:
        import numpy as np
        import openvino
        from PIL import Image, ImageOps

        with Image.open(image_path) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
        image.thumbnail((self.max_side, self.max_side))
        tensor = openvino.Tensor(np.array(image, dtype=np.uint8)[None])
        result = self.pipeline.generate(prompt, images=[tensor], max_new_tokens=20, do_sample=False)
        return result.texts[0]
