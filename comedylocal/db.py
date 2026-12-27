"""SQLite storage: library, schedule and playback state."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

log = logging.getLogger(__name__)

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
    state_after TEXT NOT NULL,          -- rotation state once this item is scheduled
    lead REAL NOT NULL DEFAULT 0        -- seconds of "duration" that the ident before it takes
);
CREATE INDEX IF NOT EXISTS schedule_start ON schedule(channel, start);
CREATE TABLE IF NOT EXISTS state (
    channel TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    PRIMARY KEY (channel, key)
);
"""


class StorageError(Exception):
    """The database cannot be opened; the message is for the user."""


class Database:
    """A single connection shared by the server and its worker threads."""

    def __init__(self, path: Path | str):
        self._lock = threading.RLock()
        self._depth = 0
        try:
            if isinstance(path, Path):
                path.parent.mkdir(parents=True, exist_ok=True)
            try:
                self._open(path)
            except sqlite3.DatabaseError as exc:
                damaged = getattr(exc, "sqlite_errorcode", None) in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)
                if not damaged or not isinstance(path, Path):
                    raise
                # E.g. after a power cut. The channel matters more than its place in the schedule.
                log.error("The database is damaged (%s). It is kept as %s.damaged; starting a new one, so"
                          " the schedule begins again", exc, path.name)
                for suffix in ("-wal", "-shm"):
                    Path(f"{path}{suffix}").unlink(missing_ok=True)
                os.replace(path, f"{path}.damaged")
                self._open(path)
        except (OSError, sqlite3.Error) as exc:
            raise StorageError(
                f"Cannot use the database {path}: {exc}\n"
                "  Hint: this user must be able to write in that folder, and the disk must not be full."
            ) from None

    def _open(self, path: Path | str) -> None:
        self._connection = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        try:
            self._connection.row_factory = sqlite3.Row
            self._connection.execute("PRAGMA journal_mode=WAL")
            self._connection.execute("PRAGMA synchronous=NORMAL")
            if (result := self._connection.execute("PRAGMA quick_check(1)").fetchone()[0]) != "ok":
                error = sqlite3.DatabaseError(result)
                error.sqlite_errorcode = sqlite3.SQLITE_CORRUPT
                raise error
            self._connection.executescript(SCHEMA)
            columns = {row["name"] for row in self._connection.execute("PRAGMA table_info(schedule)")}
            if "lead" not in columns:                # made by an earlier version
                self._connection.execute("ALTER TABLE schedule ADD COLUMN lead REAL NOT NULL DEFAULT 0")
            self._connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        except sqlite3.Error:
            self._connection.close()
            raise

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
