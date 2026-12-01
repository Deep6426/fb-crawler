"""Writing output files. JSON is written to a temp file then renamed, so a crash never leaves half a file."""
from __future__ import annotations

import json
import os
from pathlib import Path

from pydantic import BaseModel

from ..config import settings


def profile_dir(key: str) -> Path:
    d = settings.output_dir / key
    d.mkdir(parents=True, exist_ok=True)
    return d


def write_json(path: Path, data) -> None:
    if isinstance(data, BaseModel):
        data = data.model_dump(mode="json")
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def append_jsonl(path: Path, record) -> None:
    if isinstance(record, BaseModel):
        record = record.model_dump(mode="json")
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())
