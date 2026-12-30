"""The programme: blocks of consecutive episodes, rotating between shows.

The generator works one episode at a time on a small JSON-friendly *state*:

    positions  show -> sort key of the last episode scheduled
    queue      shows still to come in the current round
    current    show whose block is being filled
    left       episodes left in that block

Every prime time has a rotation of its own, with only its shows, which the ordinary
rotation then leaves out. Which one is asked depends on the time of day at which an
episode begins, and single shows may have rules: see planner.py. For this the state also holds:

    prime      prime time -> its own queue, current and left; positions are common
    plan       the prime time in which the last episode began, or ""
    source     what chose it: "" (the ordinary rotation), a prime time, "daily" or "any"
    days       show with a number of episodes a day -> its day, and how many it has had
    begun      show with only hours -> the last day on which it was aired in them
    last       show of the last episode, "" after the hours without programme

The hours without programme come before every other rule: they begin and end exactly by the
clock. They are an item without an episode (episode_id 0). An episode that is still running when
they begin is cut there, and what is stored next to it is the state before it, so that it is aired
again in full; that of the whole episode is kept in it as "again".

The state reached after each item is stored next to it, so the future can be
regenerated from any point without losing anybody's place. Positions are sort
keys, not indexes: adding or deleting files never shifts them.
"""

from __future__ import annotations

import bisect
import json
import logging
import math
import random
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable

from . import naming, off_air
from .config import Config
from .db import Database
from .planner import Planner

log = logging.getLogger(__name__)

KEEP_HISTORY = 24 * 3600
NO_PROGRAMME = "No programme"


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
        return naming.show_title(self.series) if self.path else NO_PROGRAMME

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
        if not row["episode_id"]:
            return NOTHING
        return cls(
            row["episode_id"], row["path"], row["series"], row["season"], row["episode"],
            row["title"], json.loads(row["sort_key"]), row["file_duration"],
            json.loads(row["media"]), row["status"],
        )


NOTHING = Episode(0, "", "", None, None, "", [], 0, {}, "ok")      # in the hours without programme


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
    cut: bool = False          # the hours without programme begin before the end of the episode

    @property
    def end(self) -> float:
        return self.start + self.duration

    @property
    def off_air(self) -> bool:
        """These are the hours without programme."""
        return not self.episode.path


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

    def places(self) -> list[str]:
        """The shows in their order; by name if it is random."""
        shows = sorted(self.catalogue, key=naming.natural_key)
        if self.order == "manual":
            wanted = {naming.show_key(name): i for i, name in enumerate(self.manual_order)}
            shows.sort(key=lambda name: wanted.get(naming.show_key(name), len(wanted)))
        return shows

    def new_round(self, previous: str | None) -> list[str]:
        shows = self.places()
        if self.order == "random":
            self.rng.shuffle(shows)
            if len(shows) > 1 and shows[0] == previous:
                shows.append(shows.pop(0))
        return shows

    def step(self, state: dict, is_open: Callable[[str], bool] | None = None,
             first: str | None = None) -> tuple[Episode, dict]:
        """Choose the next episode; returns it with the new state. Shows that are not ``is_open``
        keep their place in the queue until they are. ``first`` does not wait for the end of a block."""
        state = {
            "positions": dict(state.get("positions", {})), "queue": list(state.get("queue", [])),
            "current": state.get("current"), "left": state.get("left", 0),
        }
        ready = {show for show in self.catalogue if is_open is None or is_open(show)}
        if not ready:
            raise LookupError("no episodes")
        show = state["current"]
        if show in ready and state["left"] > 0 and first in (None, show):
            index = self._after(show, state)
            if index < len(self.catalogue[show]):
                return self._take(show, index, state)
        # The block is complete, or the show ran out of episodes, or its hours are over: next show.
        queue = [show for show in state["queue"] if show in self.catalogue]
        if not ready.intersection(queue):
            queue += [show for show in self.new_round(state["current"]) if show not in queue]
        show = first or next(show for show in queue if show in ready)
        if show in queue:
            queue.remove(show)
        state["queue"], state["current"], state["left"] = queue, show, self.block_size
        index = self._after(show, state)
        return self._take(show, index if index < len(self.catalogue[show]) else 0, state)

    def following(self, show: str, positions: dict) -> Episode:
        """The next episode of ``show``, outside any round; moves its place in ``positions``."""
        index = self._after(show, {"positions": positions})
        episode = self.catalogue[show][index if index < len(self.catalogue[show]) else 0]
        positions[show] = episode.sort_key
        return episode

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
       e.sort_key, e.media, e.status, e.duration AS file_duration, instr(s.state_after, '"again": {') AS cut
FROM schedule s LEFT JOIN episodes e ON e.id = s.episode_id
WHERE (e.id IS NOT NULL OR s.episode_id = 0) AND s.channel=? AND
"""


def _place(state: dict) -> dict:
    """The state from which the programme goes on after an item."""
    return {key: value for key, value in state.items() if key != "again"}


class Schedule:
    """The programme of one channel, stored in SQLite. All times are Unix times."""

    def __init__(self, config: Config, db: Database, channel: str):
        self.config = config
        self.db = db
        self.channel = channel
        self.ident_seconds: float | None = None      # None: not known yet
        # How much later than stored everything would air ("pause" mode, while nobody watches).
        self.delay: Callable[[], float] = lambda: 0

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

    def _planner(self) -> Planner:
        return Planner(self.config, self._episodes(), lambda: self.delay())

    def _airtime(self, seconds: float) -> float:
        """Whole number of frames, so that episodes join exactly."""
        fps = self.config.video.fps
        return max(1, math.floor(seconds * fps + 1e-6)) / fps

    def _whole_length(self, item: Item) -> float:
        return item.lead + self._airtime(item.episode.duration)

    def _lead(self, previous: str | None, show: str) -> float:
        """Seconds of ident before an episode of ``show`` that follows one of ``previous``."""
        if not self.ident_seconds or previous is None:
            return 0
        return self.ident_seconds if previous != show or self.config.ident.between == "episodes" else 0

    def _settings_signature(self) -> str:
        options, library = self.config.schedule, self.config.library
        settings = [
            options.block_size, options.order, options.manual_order,
            sorted(library.exclude), library.include_specials,
        ]
        slots = [[slot.key, slot.begin, slot.end, sorted(slot.shows)] for slot in self.config.prime_time.slots()]
        if slots or options.rules:
            settings.append(slots)
        if options.rules:
            settings.append(options.rules)
        if self.config.off_air.slot():
            settings.append({"off_air": self.config.off_air.hours})
        return json.dumps(settings)

    def prepare(self, now: float) -> None:
        """At startup and after a change: honours the settings, then fills the programme."""
        signature = self._settings_signature()
        stored = self.db.get_state(self.channel, "settings")
        if stored is not None and stored != signature:
            log.info("Schedule settings changed: regenerating everything after the current episode")
            self.regenerate(now, json.loads(stored)[0])
        self.db.set_state(self.channel, "settings", signature)
        self.refresh(now)

    def replan(self, now: float) -> None:
        """Plan again everything after the block on air: to air a new show sooner, or
        because files that had vanished are back."""
        self.regenerate(now)
        self.refresh(now)

    def regenerate(self, now: float, block_size: int | None = None) -> None:
        """Forget everything after the current episode and begin new rounds. ``block_size`` is
        the one until now, if it has changed."""
        if self.at(now) is None and self.upcoming(now, 1):
            self.refresh(now)                            # the clock was wrong: close the gap first
        with self.db.transaction():
            ended = self._mind_the_hours(now)
            current = self.at(now)
            if current is None and not ended:
                return
            state = _place(self._stored(current)) if current else self.db.get_state(self.channel, "rotation", {})
            size = self.config.schedule.block_size
            more = size - (block_size or size)

            def again(rotation: Rotation, own: dict) -> dict:
                """Complete the last block (with its new size), then go on with the shows
                that follow it in the new order."""
                show = own.get("current")
                if show is not None:
                    rotation.catalogue.setdefault(show, [])      # it may just have been excluded
                queue = rotation.new_round(show)
                if self.config.schedule.order != "random" and show in queue:
                    queue = queue[queue.index(show) + 1:]
                return {**own, "queue": queue, "left": max(0, own.get("left", 0) + more)}
            rotations = self._planner().rotations
            prime = {key: again(rotations[key], own) for key, own in state.get("prime", {}).items()
                     if key in rotations}
            state = {**again(rotations[""], state), "prime": prime}
            if current:
                self.db.execute("DELETE FROM schedule WHERE channel=? AND start>?", self.channel, current.start)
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
            if "again" in state:
                reset(state["again"])
            state.get("positions", {}).pop(series, None)
            if first:
                state.setdefault("positions", {})[series] = episodes[first - 1].sort_key
            return state
        with self.db.transaction():
            current = self.at(now)
            state = self.db.get_state(self.channel, "rotation", {})
            if current is not None:
                state = _place(self._stored(current))
                self.db.execute("DELETE FROM schedule WHERE channel=? AND start>?", self.channel, current.start)
            # Also in what has aired: a later change may go back to the state after one of those.
            for row in self.db.query("SELECT id, state_after FROM schedule WHERE channel=?", self.channel):
                self.db.execute("UPDATE schedule SET state_after=? WHERE id=?",
                                json.dumps(reset(json.loads(row["state_after"]))), row["id"])
            self.db.set_state(self.channel, "rotation", reset(state))
        self.refresh(now)

    def _follow_the_clock(self, after: float, planner: Planner) -> None:
        """Times move (a skipped episode, another ident, the clock): plan again from the first
        item after ``after`` that is no longer in the hours it was chosen for."""
        rules = bool(self.config.prime_time.slots() or self.config.schedule.rules)
        if not rules and not self.config.off_air.slot():
            return
        for row in self.db.query(
            "SELECT start, duration, episode_id, state_after FROM schedule WHERE channel=? AND start>?"
            " ORDER BY start, id", self.channel, after,
        ):
            state = json.loads(row["state_after"])
            whole = state.get("again")
            right = self._minds_the_hours(row, whole is not None)
            if right and rules and row["episode_id"]:
                state = whole or state
                right = planner.fits(row["start"], state, state.get("last", ""))
            if not right:
                self._forget_from(row["start"])
                return

    # --- the hours without programme ---

    def _hours_off(self, moment: float) -> off_air.Window | None:
        """The hours without programme at that moment of the schedule, or else the next ones."""
        slot = self.config.off_air.slot()
        if slot is None:
            return None
        delay = self.delay()
        begin, end = off_air.window(slot, moment + delay)
        return off_air.Window(begin - delay, end - delay)

    def _until(self, start: float, end: float) -> float:
        """The length of the hours without programme: up to ``end``, and not a frame less."""
        fps = self.config.video.fps
        return max(1, math.ceil((end - start) * fps - 1e-3)) / fps

    def _minds_the_hours(self, row, cut: bool) -> bool:
        """Whether a stored item is still where the hours without programme want it."""
        start, end, near = row["start"], row["start"] + row["duration"], off_air.TOLERANCE
        hours = self._hours_off(start)
        if not row["episode_id"]:
            return hours is not None and start >= hours.begin - off_air.EARLY - near and abs(end - hours.end) < near
        if hours is None:
            return not cut
        if off_air.includes(hours, start) or end > hours.begin + near:
            return False
        return not cut or end > hours.begin - near

    def _mind_the_hours(self, now: float) -> bool:
        """The same for the current item, whose end may still change: the hours are others, or times have
        moved. True if it was changed; then everything after it is forgotten."""
        item = self.at(now)
        if item is None:
            return False
        hours, end = self._hours_off(now), item.end
        if item.off_air:
            if hours and now >= hours.begin - off_air.EARLY - off_air.TOLERANCE:
                end = item.start + self._until(item.start, hours.end)
            else:
                end = now
        elif self.delay() > 0:
            return False                                 # frozen: what time it will be then is not known
        else:
            if item.cut:
                end = item.start + self._whole_length(item)
            if hours and end > hours.begin + off_air.TOLERANCE:
                end = max(item.start + self._airtime(hours.begin - item.start), now)
        if abs(end - item.end) < off_air.TOLERANCE:
            return False
        state = self._stored(item)
        if not item.off_air:
            whole = state.get("again", state)
            before = self.db.one(
                "SELECT state_after FROM schedule WHERE channel=? AND start<? ORDER BY start DESC, id DESC LIMIT 1",
                self.channel, item.start)
            state = whole
            if end < item.start + self._whole_length(item) - off_air.TOLERANCE:
                state = self._when_cut(item, whole, _place(json.loads(before["state_after"])) if before else {})
        self.db.execute("DELETE FROM schedule WHERE channel=? AND start>?", self.channel, item.start)
        if end - item.start < 0.04:
            self.db.execute("DELETE FROM schedule WHERE id=?", item.id)
        else:
            self.db.execute("UPDATE schedule SET duration=?, state_after=? WHERE id=?",
                            end - item.start, json.dumps(state), item.id)
        self.db.set_state(self.channel, "rotation", _place(state))
        return True

    def _when_cut(self, item: Item, whole: dict, before: dict) -> dict:
        """What to store next to an episode that the hours without programme cut. It is aired again after
        them, unless it is longer than all the hours that have a programme."""
        slot = self.config.off_air.slot()
        possible = slot is not None and self._whole_length(item) <= 24 * 3600 - off_air.length(slot)
        return {**(before if possible else whole), "again": whole}

    def _stored(self, item: Item) -> dict:
        return json.loads(self.db.one("SELECT state_after FROM schedule WHERE id=?", item.id)["state_after"])

    # --- filling ---

    def _begun(self, now: float) -> float:
        """Whatever begins later than this may still change."""
        current = self.at(now)
        return current.start if current else now - 0.002

    def extend(self, now: float, after: float | None = None) -> int:
        """Generate the programme up to the configured horizon. ``after``: see _follow_the_clock."""
        planner = self._planner()
        if not planner.everything.catalogue:
            return 0
        with self.db.transaction():
            if after is None:
                self._mind_the_hours(now)
                after = self._begun(now)
            self._follow_the_clock(after, planner)
            return self._fill(now, planner)

    def _fill(self, now: float, planner: Planner) -> int:
        horizon = now + self.config.schedule.hours_ahead * 3600
        last = self.db.one(
            "SELECT MAX(start+duration) AS finish FROM schedule WHERE channel=?", self.channel
        )["finish"]
        start = max(last, now) if last is not None else now
        if start >= horizon:
            return 0
        state = self.db.get_state(self.channel, "rotation", {})
        added = 0
        while start < horizon:
            item, stored = self._next(start, state, planner)
            self.db.execute(
                "INSERT INTO schedule(channel, start, duration, lead, episode_id, state_after)"
                " VALUES(?,?,?,?,?,?)",
                self.channel, start, item.duration, item.lead, item.episode.id, json.dumps(stored),
            )
            state = _place(stored)
            start += item.duration
            added += 1
        self.db.set_state(self.channel, "rotation", state)
        # The last one that has ended stays however old it is: it tells where the current one began.
        self.db.execute(
            "DELETE FROM schedule WHERE channel=? AND start+duration<?"
            " AND start<(SELECT MAX(start) FROM schedule WHERE channel=? AND start+duration<=?)",
            self.channel, now - KEEP_HISTORY, self.channel, now,
        )
        return added

    def _next(self, start: float, state: dict, planner: Planner) -> tuple[Item, dict]:
        """What begins at ``start``, and the state to store next to it."""
        hours = self._hours_off(start)
        if not off_air.includes(hours, start):
            episode, after = planner.choose(start, state)
            lead = self._lead(state.get("last", state.get("current")), episode.series)
            item = Item(0, start, lead + self._airtime(episode.duration), episode, lead)
            if hours is None or item.end <= hours.begin + off_air.TOLERANCE:
                return item, after
            if hours.begin - start >= off_air.EARLY:
                item.duration = self._airtime(hours.begin - start)
                return item, self._when_cut(item, after, state)
        return Item(0, start, self._until(start, hours.end), NOTHING), {**state, "last": ""}

    # --- queries ---

    def _items(self, where: str, *args) -> list[Item]:
        return [
            Item(row["id"], row["start"], row["duration"], Episode.from_row(row), row["lead"], bool(row["cut"]))
            for row in self.db.query(f"{_ITEM_SQL} {where}", self.channel, *args)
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
                if item.off_air:
                    previous = ""
                    continue
                if item.episode.status != "ok":
                    # Everything from here on is planned again, not just taken out: otherwise the
                    # show's place would stay where the vanished episodes had already brought it.
                    self._forget_from(item.start)
                    log.warning("Scheduled episodes are gone; the programme was planned again without them")
                    break
                lead = item.lead if self.ident_seconds is None else self._lead(previous, item.episode.series)
                duration = lead + self._airtime(item.episode.duration)
                if item.cut:
                    duration = min(duration, item.duration)
                if abs(duration - item.duration) > 0.001 or abs(lead - item.lead) > 0.001:
                    self.db.execute("UPDATE schedule SET duration=?, lead=? WHERE id=?", duration, lead, item.id)
                previous = item.episode.series
            self._retime(now)
            # More than the guide has: the time ahead was longer, or the clock was wrong.
            beyond = self.upcoming(now + self.config.schedule.hours_ahead * 3600 + 3600, 1)
            if beyond:
                self._forget_from(beyond[0].start)
        self.extend(now)

    def _forget_from(self, start: float) -> None:
        before = self.db.one(
            "SELECT state_after FROM schedule WHERE channel=? AND start<? ORDER BY start DESC, id DESC LIMIT 1",
            self.channel, start,
        )
        self.db.execute("DELETE FROM schedule WHERE channel=? AND start>=?", self.channel, start)
        self.db.set_state(self.channel, "rotation", _place(json.loads(before["state_after"])) if before else {})

    def cut(self, item: Item, moment: float, now: float) -> None:
        """End ``item`` at ``moment`` (skip, failure, vanished file); the rest moves up."""
        with self.db.transaction():
            item = self.get(item.id) or item             # its end may have changed since it began
            moment = min(moment, item.end)
            if moment - item.start < 0.04:
                self.db.execute("DELETE FROM schedule WHERE id=?", item.id)
                moment = item.start
            else:
                self.db.execute(
                    "UPDATE schedule SET duration=? WHERE id=?", moment - item.start, item.id
                )
                if item.cut:                             # it is over now, not to be aired again
                    self.db.execute("UPDATE schedule SET state_after=? WHERE id=?",
                                    json.dumps(self._stored(item)["again"]), item.id)
            cursor = moment
            for following in self.upcoming(item.start, 1_000_000):
                self.db.execute("UPDATE schedule SET start=? WHERE id=?", cursor, following.id)
                cursor += following.duration
        self.extend(now, moment - 0.002)

    def set_lead(self, item: Item, seconds: float) -> None:
        """The ident before ``item`` is now this long (the file was replaced); the rest moves."""
        self._change_lead(item, seconds)

    def end_ident(self, item: Item, moment: float) -> None:
        """The ident before ``item`` ends at ``moment`` (it cannot be played); the rest moves up."""
        self._change_lead(item, min(item.lead, max(0.0, moment - item.start)))

    def _change_lead(self, item: Item, lead: float) -> None:
        with self.db.transaction():
            item = self.get(item.id) or item             # its end may have changed since it began
            duration = item.duration if item.cut else item.duration - item.lead + lead
            self.db.execute("UPDATE schedule SET duration=?, lead=? WHERE id=?", duration, lead, item.id)
            self._retime(item.start)

    def shift(self, since: float, delta: float) -> None:
        """Move everything not finished at ``since`` later by ``delta`` ("pause" mode)."""
        self.db.execute(
            "UPDATE schedule SET start=start+? WHERE channel=? AND start+duration>?",
            delta, self.channel, since,
        )
