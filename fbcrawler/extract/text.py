"""Small parsing helpers."""
from __future__ import annotations

import re

_MULT = {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000, "lakh": 100_000, "lakhs": 100_000,
         "lac": 100_000, "cr": 10_000_000, "crore": 10_000_000}
_NUM_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(k|m|b|lakhs?|lac|cr|crore)?\b", re.I)


def parse_count(text: str | None) -> int | None:
    """'86K followers' -> 86000, '1.2M' -> 1200000, '3,456 friends' -> 3456, '2.5 lakh' -> 250000."""
    if not text:
        return None
    m = _NUM_RE.search(text.replace(" ", " "))
    if not m:
        return None
    num = float(m.group(1).replace(",", ""))
    mult = _MULT.get((m.group(2) or "").lower(), 1)
    return int(round(num * mult))


def text_of(obj) -> str | None:
    """Facebook wraps text as {"text": "..."} (TextWithEntities). Accept either form."""
    if isinstance(obj, str):
        return obj
    if isinstance(obj, dict) and isinstance(obj.get("text"), str):
        return obj["text"]
    return None
