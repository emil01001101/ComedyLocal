"""The programme: blocks of consecutive episodes, rotating between shows.

The generator works one episode at a time on a small JSON-friendly *state*:

    positions  show -> sort key of the last episode scheduled
    queue      shows still to come in the current round
    current    show whose block is being filled
    left       episodes left in that block

The state reached after each item is stored next to it, so the future can be
regenerated from any point without losing anybody's place. Positions are sort
keys, not indexes: adding or deleting files never shifts them.
"""

from __future__ import annotations

import bisect
import copy
import json
import logging
import math
import random
from collections import Counter
from dataclasses import dataclass, field

from . import naming
from .config import Config
from .db import Database

log = logging.getLogger(__name__)

KEEP_HISTORY = 24 * 3600


@dataclass
class Episode:
    id: int
    path: str
    series: str
    season: int | None
    number: int | None
    title: str
    sort_key: list
    duration: float
    media: dict
    status: str

    @property
    def show(self) -> str:
        """The name for viewers; ``series`` is the folder, which identifies the show."""
        return naming.show_title(self.series)

    @property
    def text(self) -> str:
        """S01E03 – The First Day, or as much of it as is known."""
        return " – ".join(part for part in (number_text(self), real_title(self.title, self.number)) if part)

    @property
    def line(self) -> str:
        """Sample Show | S01E03 – The First Day"""
        return " | ".join(part for part in (self.show, self.text) if part)

    @classmethod
    def from_row(cls, row) -> "Episode":
        return cls(
            row["episode_id"], row["path"], row["series"], row["season"], row["episode"],
            row["title"], json.loads(row["sort_key"]), row["file_duration"],
            json.loads(row["media"]), row["status"],
        )


def real_title(title: str, number: int | None) -> str:
    """Empty for "Episode 3", which only stands for a title that the file name does not have."""
    return "" if number is not None and title == f"Episode {number}" else title


def number_text(episode: Episode) -> str:
    """S01E02, or as much of it as is known."""
    season = f"S{episode.season:02}" if episode.season is not None else ""
    return season + f"E{episode.number:02}" if episode.number is not None else season


@dataclass
class Item:
    id: int
    start: float
    duration: float
    episode: Episode
    lead: float = 0            # the ident comes first and takes this much of the duration

    @property
    def end(self) -> float:
        return self.start + self.duration


@dataclass
class Rotation:
    """Pure rotation logic, independent of the clock and of the database."""
    catalogue: dict[str, list[Episode]]          # sorted episodes of every show
    block_size: int = 4
    order: str = "alphabetical"
    manual_order: list[str] = field(default_factory=list)
    rng: random.Random = field(default_factory=random.Random)

    def __post_init__(self) -> None:
        self.catalogue = {name: eps for name, eps in self.catalogue.items() if eps}
        self._keys = {name: [e.sort_key for e in eps] for name, eps in self.catalogue.items()}

    def new_round(self, previous: str | None) -> list[str]:
        shows = sorted(self.catalogue, key=naming.natural_key)
        if self.order == "manual":
            wanted = {naming.show_key(name): i for i, name in enumerate(self.manual_order)}
            shows.sort(key=lambda name: wanted.get(naming.show_key(name), len(wanted)))
        elif self.order == "random":
            self.rng.shuffle(shows)
            if len(shows) > 1 and shows[0] == previous:
                shows.append(shows.pop(0))
        return shows

    def step(self, state: dict) -> tuple[Episode, dict]:
        """Choose the next episode; returns it with the new state."""
        state = {
            "positions": dict(state.get("positions", {})), "queue": list(state.get("queue", [])),
            "current": state.get("current"), "left": state.get("left", 0),
        }
        if not self.catalogue:
            raise LookupError("no episodes")
        show = state["current"]
        if show in self.catalogue and state["left"] > 0:
            index = self._after(show, state)
            if index < len(self.catalogue[show]):
                return self._take(show, index, state)
        while True:  # the block is complete, or the show ran out of episodes: next show
            if not state["queue"]:
                state["queue"] = self.new_round(state["current"])
            show = state["queue"].pop(0)
            if show in self.catalogue:
                break
        state["current"], state["left"] = show, self.block_size
        index = self._after(show, state)
        return self._take(show, index if index < len(self.catalogue[show]) else 0, state)

    def _after(self, show: str, state: dict) -> int:
        position = state["positions"].get(show)
        return 0 if position is None else bisect.bisect_right(self._keys[show], position)

    def _take(self, show: str, index: int, state: dict) -> tuple[Episode, dict]:
        episode = self.catalogue[show][index]
        state["positions"][show] = episode.sort_key
        state["left"] -= 1
        return episode, state


_ITEM_SQL = """
SELECT s.id, s.start, s.duration, s.lead, s.episode_id, e.path, e.series, e.season, e.episode, e.title,
       e.sort_key, e.media, e.status, e.duration AS file_duration
FROM schedule s JOIN episodes e ON e.id = s.episode_id
"""


class Schedule:
    """The programme of one channel, stored in SQLite. All times are Unix times."""

    def __init__(self, config: Config, db: Database, channel: str):
        self.config = config
        self.db = db
        self.channel = channel
        self.ident_seconds: float | None = None      # None: not known yet

    # --- generation ---

    def _episodes(self) -> dict[str, list[Episode]]:
        excluded = {naming.show_key(name) for name in self.config.library.exclude}
        catalogue: dict[str, list[Episode]] = {}
        for row in self.db.query(
            "SELECT id AS episode_id, path, series, season, episode, title, sort_key, media, status,"
            " duration AS file_duration FROM episodes WHERE status='ok'"
        ):
            if naming.show_key(row["series"]) in excluded:
                continue
            if row["season"] == 0 and not self.config.library.include_specials:
                continue
            catalogue.setdefault(row["series"], []).append(Episode.from_row(row))
        for episodes in catalogue.values():
            episodes.sort(key=lambda e: e.sort_key)
        return catalogue

    def shows(self) -> list[dict]:
        """Every show that could be aired, also the excluded ones."""
        specials = "" if self.config.library.include_specials else " AND (season IS NULL OR season<>0)"
        rows = self.db.query(
            "SELECT series, COUNT(*) AS episodes, SUM(duration) AS seconds FROM episodes"
            f" WHERE status='ok'{specials} GROUP BY series"
        )
        excluded = {naming.show_key(name) for name in self.config.library.exclude}
        titles = Counter(naming.show_title(row["series"]) for row in rows)
        return [
            # Two folders of the same show are told apart by their own names.
            {"name": row["series"],
             "title": title if titles[title := naming.show_title(row["series"])] == 1 else row["series"],
             "episodes": row["episodes"], "seconds": round(row["seconds"]),
             "on_air": naming.show_key(row["series"]) not in excluded}
            for row in sorted(rows, key=lambda row: naming.natural_key(row["series"]))
        ]

    def _rotation(self) -> Rotation:
        options = self.config.schedule
        return Rotation(self._episodes(), options.block_size, options.order, options.manual_order)

    def _airtime(self, seconds: float) -> float:
        """Whole number of frames, so that episodes join exactly."""
        fps = self.config.video.fps
        return max(1, math.floor(seconds * fps + 1e-6)) / fps

    def _lead(self, previous: str | None, show: str) -> float:
        """Seconds of ident before an episode of ``show`` that follows one of ``previous``."""
        if not self.ident_seconds or previous is None:
            return 0
        return self.ident_seconds if previous != show or self.config.ident.between == "episodes" else 0

    def _settings_signature(self) -> str:
        options, library = self.config.schedule, self.config.library
        return json.dumps([
            options.block_size, options.order, options.manual_order,
            sorted(library.exclude), library.include_specials,
        ])

    def prepare(self, now: float) -> None:
        """At startup and after a change: honours the settings, then fills the programme."""
        signature = self._settings_signature()
        stored = self.db.get_state(self.channel, "settings")
        if stored is not None and stored != signature:
            log.info("Schedule settings changed: regenerating everything after the current episode")
            self.regenerate(now)
        self.db.set_state(self.channel, "settings", signature)
        self.refresh(now)

    def replan(self, now: float) -> None:
        """Plan again everything after the block on air: to air a new show sooner, or
        because files that had vanished are back."""
        self.regenerate(now)
        self.refresh(now)

    def regenerate(self, now: float) -> None:
        if self.at(now) is None and self.upcoming(now, 1):
            self.refresh(now)                            # the clock was wrong: close the gap first
        with self.db.transaction():
            current = self.at(now)
            if current is None:
                return
            row = self.db.one("SELECT state_after FROM schedule WHERE id=?", current.id)
            state = json.loads(row["state_after"])
            # Complete the block on air (with its new size), then go on with the
            # shows that follow it in the new order.
            show = current.episode.series
            rotation = self._rotation()
            rotation.catalogue.setdefault(show, [current.episode])      # it may just have been excluded
            queue = rotation.new_round(show)
            if self.config.schedule.order != "random" and show in queue:
                queue = queue[queue.index(show) + 1:]
            state["queue"] = queue
            state["left"] = max(0, self.config.schedule.block_size - self._aired_in_block(current))
            self.db.execute(
                "DELETE FROM schedule WHERE channel=? AND start>?", self.channel, current.start
            )
            self.db.set_state(self.channel, "rotation", state)

    def reset_show(self, series: str, now: float) -> None:
        """``series`` starts again from its first episode after the one on air. The other shows
        stay where they are, and so does the order in which the shows follow each other."""
        if self.at(now) is None and self.upcoming(now, 1):
            self.refresh(now)                            # the clock was wrong: close the gap first
        episodes = self._episodes().get(series, [])
        # Specials come before season 1 in the order of a show, but a show does not begin with them.
        first = next((i for i, e in enumerate(episodes) if e.season != 0), 0)

        def reset(state: dict) -> dict:
            state.get("positions", {}).pop(series, None)
            if first:
                state.setdefault("positions", {})[series] = episodes[first - 1].sort_key
            return state
        with self.db.transaction():
            current = self.at(now)
            state = self.db.get_state(self.channel, "rotation", {})
            if current is not None:
                row = self.db.one("SELECT state_after FROM schedule WHERE id=?", current.id)
                state = json.loads(row["state_after"])
                self.db.execute("DELETE FROM schedule WHERE channel=? AND start>?", self.channel, current.start)
            # Also in what has aired: a later change may go back to the state after one of those.
            for row in self.db.query("SELECT id, state_after FROM schedule WHERE channel=?", self.channel):
                self.db.execute("UPDATE schedule SET state_after=? WHERE id=?",
                                json.dumps(reset(json.loads(row["state_after"]))), row["id"])
            self.db.set_state(self.channel, "rotation", reset(state))
        self.refresh(now)

    def _aired_in_block(self, current: Item) -> int:
        count = 0
        for row in self.db.query(
            _ITEM_SQL + " WHERE s.channel=? AND s.start<=? ORDER BY s.start DESC, s.id DESC LIMIT ?",
            self.channel, current.start, self.config.schedule.block_size,
        ):
            if row["series"] != current.episode.series:
                break
            count += 1
        return count

    def extend(self, now: float) -> int:
        """Generate the programme up to the configured horizon."""
        horizon = now + self.config.schedule.hours_ahead * 3600
        last = self.db.one(
            "SELECT MAX(start+duration) AS finish FROM schedule WHERE channel=?", self.channel
        )["finish"]
        start = max(last, now) if last is not None else now
        if start >= horizon:
            return 0
        rotation = self._rotation()
        if not rotation.catalogue:
            return 0
        state = self.db.get_state(self.channel, "rotation", {})
        added = 0
        with self.db.transaction():
            while start < horizon:
                previous = state.get("current")
                episode, state = rotation.step(state)
                lead = self._lead(previous, episode.series)
                duration = lead + self._airtime(episode.duration)
                self.db.execute(
                    "INSERT INTO schedule(channel, start, duration, lead, episode_id, state_after)"
                    " VALUES(?,?,?,?,?,?)",
                    self.channel, start, duration, lead, episode.id, json.dumps(state),
                )
                start += duration
                added += 1
            self.db.set_state(self.channel, "rotation", state)
            self.db.execute(
                "DELETE FROM schedule WHERE channel=? AND start+duration<?",
                self.channel, now - KEEP_HISTORY,
            )
        return added

    # --- queries ---

    def _items(self, where: str, *args) -> list[Item]:
        return [
            Item(row["id"], row["start"], row["duration"], Episode.from_row(row), row["lead"])
            for row in self.db.query(f"{_ITEM_SQL} WHERE s.channel=? AND {where}", self.channel, *args)
        ]

    def at(self, moment: float) -> Item | None:
        # The tolerance absorbs floating point noise where two items meet.
        moment += 0.001
        items = self._items(
            "s.start<=? AND s.start+s.duration>? ORDER BY s.start DESC LIMIT 1", moment, moment
        )
        return items[0] if items else None

    def between(self, start: float, end: float) -> list[Item]:
        return self._items("s.start+s.duration>? AND s.start<? ORDER BY s.start, s.id", start, end)

    def upcoming(self, moment: float, limit: int) -> list[Item]:
        return self._items("s.start>? ORDER BY s.start, s.id LIMIT ?", moment + 0.001, limit)

    def get(self, item_id: int) -> Item | None:
        items = self._items("s.id=?", item_id)
        return items[0] if items else None

    # --- changes ---

    def _retime(self, moment: float) -> None:
        """Close gaps and overlaps in everything that starts after ``moment``."""
        current = self.at(moment)
        cursor = current.end if current else moment
        for item in self.upcoming(current.start if current else moment - 0.002, 1_000_000):
            if abs(item.start - cursor) > 1e-6:
                self.db.execute("UPDATE schedule SET start=? WHERE id=?", cursor, item.id)
            cursor += item.duration

    def refresh(self, now: float) -> None:
        """After a library scan: follow changed durations and idents, plan again without vanished files, top up."""
        with self.db.transaction():
            current = self.at(now)
            previous = current.episode.series if current else None
            for item in self.upcoming(current.start if current else now - 0.002, 1_000_000):
                if item.episode.status != "ok":
                    # Everything from here on is planned again, not just taken out: otherwise the
                    # show's place would stay where the vanished episodes had already brought it.
                    self._forget_from(item)
                    log.warning("Scheduled episodes are gone; the programme was planned again without them")
                    break
                lead = item.lead if self.ident_seconds is None else self._lead(previous, item.episode.series)
                duration = lead + self._airtime(item.episode.duration)
                if abs(duration - item.duration) > 0.001 or abs(lead - item.lead) > 0.001:
                    self.db.execute("UPDATE schedule SET duration=?, lead=? WHERE id=?", duration, lead, item.id)
                previous = item.episode.series
            self._retime(now)
        self.extend(now)

    def _forget_from(self, item: Item) -> None:
        before = self.db.one(
            "SELECT state_after FROM schedule WHERE channel=? AND start<? ORDER BY start DESC, id DESC LIMIT 1",
            self.channel, item.start,
        )
        self.db.execute("DELETE FROM schedule WHERE channel=? AND start>=?", self.channel, item.start)
        self.db.set_state(self.channel, "rotation", json.loads(before["state_after"]) if before else {})

    def cut(self, item: Item, moment: float, now: float) -> None:
        """End ``item`` at ``moment`` (skip, failure, vanished file); the rest moves up."""
        with self.db.transaction():
            moment = min(moment, item.end)
            if moment - item.start < 0.04:
                self.db.execute("DELETE FROM schedule WHERE id=?", item.id)
                moment = item.start
            else:
                self.db.execute(
                    "UPDATE schedule SET duration=? WHERE id=?", moment - item.start, item.id
                )
            cursor = moment
            for following in self.upcoming(item.start, 1_000_000):
                self.db.execute("UPDATE schedule SET start=? WHERE id=?", cursor, following.id)
                cursor += following.duration
        self.extend(now)

    def set_lead(self, item: Item, seconds: float) -> None:
        """The ident before ``item`` is now this long (the file was replaced); the rest moves."""
        with self.db.transaction():
            self.db.execute("UPDATE schedule SET duration=?, lead=? WHERE id=?",
                            item.duration - item.lead + seconds, seconds, item.id)
            self._retime(item.start)

    def end_ident(self, item: Item, moment: float) -> None:
        """The ident before ``item`` ends at ``moment`` (it cannot be played); the rest moves up."""
        lead = min(item.lead, max(0.0, moment - item.start))
        with self.db.transaction():
            self.db.execute("UPDATE schedule SET duration=?, lead=? WHERE id=?",
                            item.duration - item.lead + lead, lead, item.id)
            self._retime(item.start)

    def shift(self, since: float, delta: float) -> None:
        """Move everything not finished at ``since`` later by ``delta`` ("pause" mode)."""
        self.db.execute(
            "UPDATE schedule SET start=start+? WHERE channel=? AND start+duration>?",
            delta, self.channel, since,
        )
