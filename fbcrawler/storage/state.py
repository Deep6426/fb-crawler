"""Crawl state in SQLite: which items we've already saved, the latest feed cursor, and job status.

This is what makes the crawler resumable: every post id is recorded the moment the post is written,
so after a crash/stop we know exactly what's done and never save a duplicate.
"""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from ..config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    profile_key TEXT PRIMARY KEY, user_id TEXT, url TEXT, status TEXT, reason TEXT,
    started_at REAL, updated_at REAL
);
CREATE TABLE IF NOT EXISTS seen (
    profile_key TEXT, section TEXT, item_id TEXT, seen_at REAL,
    PRIMARY KEY (profile_key, section, item_id)
);
CREATE TABLE IF NOT EXISTS cursors (
    profile_key TEXT, section TEXT, cursor TEXT, has_next INTEGER, updated_at REAL,
    PRIMARY KEY (profile_key, section)
);
CREATE TABLE IF NOT EXISTS sections (
    profile_key TEXT, section TEXT, status TEXT, reason TEXT, updated_at REAL,
    PRIMARY KEY (profile_key, section)
);
CREATE TABLE IF NOT EXISTS events (
    ts REAL, profile_key TEXT, section TEXT, kind TEXT, detail TEXT
);
"""


class State:
    def __init__(self, path: Path | None = None) -> None:
        path = path or settings.state_db
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path))
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.db.commit()

    # ---- seen items
    def is_seen(self, key: str, section: str, item_id: str) -> bool:
        return self.db.execute("SELECT 1 FROM seen WHERE profile_key=? AND section=? AND item_id=?",
                               (key, section, item_id)).fetchone() is not None

    def mark_seen(self, key: str, section: str, item_id: str) -> bool:
        """Returns True if the item is new."""
        cur = self.db.execute("INSERT OR IGNORE INTO seen VALUES (?,?,?,?)", (key, section, item_id, time.time()))
        self.db.commit()
        return cur.rowcount == 1

    def seen_ids(self, key: str, section: str) -> set[str]:
        return {r[0] for r in self.db.execute("SELECT item_id FROM seen WHERE profile_key=? AND section=?",
                                              (key, section))}

    def seen_count(self, key: str, section: str) -> int:
        return self.db.execute("SELECT COUNT(*) FROM seen WHERE profile_key=? AND section=?",
                               (key, section)).fetchone()[0]

    # ---- cursors
    def set_cursor(self, key: str, section: str, cursor: str | None, has_next: bool | None) -> None:
        self.db.execute("INSERT OR REPLACE INTO cursors VALUES (?,?,?,?,?)",
                        (key, section, cursor, None if has_next is None else int(has_next), time.time()))
        self.db.commit()

    def get_cursor(self, key: str, section: str) -> tuple[str | None, bool | None]:
        r = self.db.execute("SELECT cursor, has_next FROM cursors WHERE profile_key=? AND section=?",
                            (key, section)).fetchone()
        if not r:
            return None, None
        return r[0], (None if r[1] is None else bool(r[1]))

    # ---- jobs
    def set_job(self, key: str, status: str, reason: str | None = None, user_id: str | None = None,
                url: str | None = None) -> None:
        now = time.time()
        row = self.db.execute("SELECT started_at, user_id, url FROM jobs WHERE profile_key=?", (key,)).fetchone()
        started = row[0] if row else now
        self.db.execute("INSERT OR REPLACE INTO jobs VALUES (?,?,?,?,?,?,?)",
                        (key, user_id or (row[1] if row else None), url or (row[2] if row else None),
                         status, reason, started, now))
        self.db.commit()

    def jobs(self) -> list[tuple]:
        return list(self.db.execute("SELECT profile_key, status, reason, updated_at FROM jobs ORDER BY updated_at"))

    # ---- per-section status (profile / posts / reels / videos / media)
    def set_section(self, key: str, section: str, status: str, reason: str = "") -> None:
        self.db.execute("INSERT OR REPLACE INTO sections VALUES (?,?,?,?,?)", (key, section, status, reason, time.time()))
        self.db.commit()

    def get_section(self, key: str, section: str) -> tuple[str | None, str | None]:
        r = self.db.execute("SELECT status, reason FROM sections WHERE profile_key=? AND section=?",
                            (key, section)).fetchone()
        return (r[0], r[1]) if r else (None, None)

    def log_event(self, key: str, section: str, kind: str, detail: str = "") -> None:
        self.db.execute("INSERT INTO events VALUES (?,?,?,?,?)", (time.time(), key, section, kind, detail))
        self.db.commit()

    def reset(self, key: str, section: str | None = None) -> None:
        for table in ("seen", "cursors", "sections"):
            if section:
                self.db.execute(f"DELETE FROM {table} WHERE profile_key=? AND section=?", (key, section))
            else:
                self.db.execute(f"DELETE FROM {table} WHERE profile_key=?", (key,))
        self.db.commit()

    def close(self) -> None:
        self.db.close()
