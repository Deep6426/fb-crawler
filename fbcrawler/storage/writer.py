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


def last_jsonl_record(path: Path) -> dict | None:
    """Read only the last line of a (possibly huge) JSONL file."""
    if not path.exists() or path.stat().st_size == 0:
        return None
    with path.open("rb") as f:
        f.seek(0, os.SEEK_END)
        pos = f.tell()
        buf = b""
        while pos > 0:
            step = min(65536, pos)
            pos -= step
            f.seek(pos)
            buf = f.read(step) + buf
            lines = [l for l in buf.splitlines() if l.strip()]
            if len(lines) >= 2 or pos == 0:
                break
    try:
        return json.loads(lines[-1].decode("utf-8")) if lines else None
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None


def since_ts() -> int | None:
    """settings.since ("YYYY-MM-DD") as a unix timestamp (UTC), or None."""
    from datetime import datetime, timezone
    if not settings.since:
        return None
    return int(datetime.strptime(settings.since, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
