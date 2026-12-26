"""SQLite storage: library, schedule and playback state."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS episodes (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,          -- relative to the media folder, '/' separated
    series TEXT NOT NULL,
    season INTEGER,
    episode INTEGER,
    title TEXT NOT NULL,
    sort_key TEXT NOT NULL,             -- JSON list, see naming.py
    signature TEXT NOT NULL,            -- size, mtime and sidecar subtitles
    duration REAL NOT NULL DEFAULT 0,
    media TEXT NOT NULL DEFAULT '{}',   -- JSON: codecs, audio and subtitle tracks
    status TEXT NOT NULL,               -- ok / ignored / broken / missing
    error TEXT
);
CREATE INDEX IF NOT EXISTS episodes_series ON episodes(series, status);
CREATE TABLE IF NOT EXISTS schedule (
    id INTEGER PRIMARY KEY,
    channel TEXT NOT NULL,
    start REAL NOT NULL,                -- Unix time
    duration REAL NOT NULL,
    episode_id INTEGER NOT NULL,
    state_after TEXT NOT NULL           -- rotation state once this item is scheduled
);
CREATE INDEX IF NOT EXISTS schedule_start ON schedule(channel, start);
CREATE TABLE IF NOT EXISTS state (
    channel TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    PRIMARY KEY (channel, key)
);
"""


class Database:
    """A single connection shared by the server and its worker threads."""

    def __init__(self, path: Path | str):
        if isinstance(path, Path):
            path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._depth = 0
        self._connection = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute("PRAGMA synchronous=NORMAL")
        self._connection.executescript(SCHEMA)
        self._connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self._lock:
            if self._depth == 0:
                self._connection.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield
            except BaseException:
                self._depth -= 1
                if self._depth == 0:
                    self._connection.execute("ROLLBACK")
                raise
            self._depth -= 1
            if self._depth == 0:
                self._connection.execute("COMMIT")

    def query(self, sql: str, *args: Any) -> list[sqlite3.Row]:
        with self._lock:
            return self._connection.execute(sql, args).fetchall()

    def one(self, sql: str, *args: Any) -> sqlite3.Row | None:
        with self._lock:
            return self._connection.execute(sql, args).fetchone()

    def execute(self, sql: str, *args: Any) -> int:
        """Run a statement; returns the id of an inserted row."""
        with self._lock:
            return self._connection.execute(sql, args).lastrowid or 0

    def get_state(self, channel: str, key: str, default: Any = None) -> Any:
        row = self.one("SELECT value FROM state WHERE channel=? AND key=?", channel, key)
        return json.loads(row["value"]) if row else default

    def set_state(self, channel: str, key: str, value: Any) -> None:
        self.execute(
            "INSERT INTO state(channel, key, value) VALUES(?,?,?) "
            "ON CONFLICT(channel, key) DO UPDATE SET value=excluded.value",
            channel, key, json.dumps(value),
        )

    def close(self) -> None:
        with self._lock:
            self._connection.close()
