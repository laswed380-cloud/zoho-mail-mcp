"""Names typed by a person that become folder names, on Windows too."""

from __future__ import annotations

import re

RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(10)), *(f"LPT{i}" for i in range(10))}


def valid_title(name: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _-]{0,59}", name)) and name == name.strip() and name.upper() not in RESERVED
