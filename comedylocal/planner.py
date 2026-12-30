"""Which show begins now: prime time, the rules of single shows, and the ordinary rotation.

The hours without programme come before all of this (see schedule.py): no show begins in them.
At every other moment, in this order:

1. In a prime time only its shows count, otherwise only the shows outside all prime times.
2. A show with a number of episodes a day is aired when its next one is due. These are spread
   over the hours in which the show may begin.
3. The other shows take turns; one with hours of its own waits for them, and is the next when they begin.
4. If that leaves nothing, shows are aired beyond their rules, for there is never an empty channel:
   those within their hours if there are any, and of these the ones with the most episodes a day.
"""

from __future__ import annotations

import datetime
import itertools
import math
import time
from typing import TYPE_CHECKING, Callable

from . import naming
from .config import MINUTES_A_DAY, Config, Slot, parse_hours

if TYPE_CHECKING:
    from .schedule import Episode, Rotation

SPREAD_MARGIN = 60              # minutes kept free at the end of the hours, because episodes begin late


def day_of(moment: time.struct_time, begin: int) -> int:
    """A number for the day of a show whose day begins at minute ``begin``."""
    today = datetime.date(*moment[:3]).toordinal()
    return today if moment.tm_hour * 60 + moment.tm_min >= begin else today - 1


class Daily:
    """The episodes a day of one show, spread over the minutes in which it may begin.

    Its day begins with its hours, so that hours across midnight are not cut in two.
    ``phase`` (0 to 1) moves everything: shows without hours are not all due at midnight."""

    def __init__(self, count: int, minutes: list[bool], begin: int, phase: float = 0):
        self.count, self.begin = count, begin
        turned = minutes[begin:] + minutes[:begin]
        self._passed = list(itertools.accumulate(turned, initial=0))
        self.total = self._passed[-1]
        self.rule = f"{count} in {self.total} from {begin}"
        self._open = turned
        spread = self.total - min(SPREAD_MARGIN, self.total / 2)
        self._due = [(number + phase) * spread / count for number in range(count)]

    def _since(self, minute: int) -> int:
        return (minute - self.begin) % MINUTES_A_DAY

    def is_open(self, minute: int) -> bool:
        return self._open[self._since(minute)]

    def wanted(self, minute: int) -> int:
        """How many should have begun by now."""
        passed = self._passed[self._since(minute)]
        return sum(due <= passed for due in self._due)

    def urgency(self, minute: int, done: int) -> tuple[float, float]:
        """Smallest first: the time that is left today, then when it was due."""
        return self.total - self._passed[self._since(minute)], self._due[done]


class Planner:
    def __init__(self, config: Config, episodes: dict[str, list[Episode]], delay: Callable[[], float]):
        from .schedule import Rotation
        self.delay = delay
        slots = config.prime_time.slots()
        options = config.schedule

        def rotation(shows: list[str]) -> Rotation:
            return Rotation({name: episodes[name] for name in shows},
                            options.block_size, options.order, options.manual_order)
        rules = {naming.show_key(rule["show"]): rule for rule in options.rules}
        in_slots: dict[str, list[Slot]] = {}
        for slot in slots:
            for name in {naming.show_key(name) for name in slot.shows}:
                in_slots.setdefault(name, []).append(slot)

        prime = {name for name in episodes if naming.show_key(name) in in_slots}
        # If prime time has all the shows, they fill the rest of the day too.
        self.outside = set(episodes) - prime or set(episodes)
        limited = {name for name in episodes if rules.get(naming.show_key(name), {}).get("per_day")}
        self.hours: dict[str, Slot] = {}
        for name in set(episodes) - prime:
            if hours := parse_hours(rules.get(naming.show_key(name), {}).get("hours", "")):
                self.hours[name] = Slot("", *hours, [])

        self.everything = rotation(list(episodes))
        self.order = {name: place for place, name in enumerate(self.everything.places())}
        self.rotations = {"": rotation([name for name in self.outside if name not in limited]),
                          "any": rotation(list(self.outside))}
        self.slots: list[Slot] = []                               # those that have something to air
        for slot in slots:
            if chosen := [name for name in episodes if slot in in_slots.get(naming.show_key(name), [])]:
                self.slots.append(slot)
                self.rotations[slot.key] = rotation([name for name in chosen if name not in limited])

        minutes, off_air = range(MINUTES_A_DAY), config.off_air.slot()
        on_air = [not (off_air and off_air.covers(minute)) for minute in minutes]
        ordinary = [on_air[minute] and not any(slot.covers(minute) for slot in self.slots) for minute in minutes]
        free = sorted((name for name in limited - prime if name not in self.hours), key=self.order.__getitem__)
        self.daily: dict[str, Daily] = {}
        for name in limited:
            count, phase = rules[naming.show_key(name)]["per_day"], 0.0
            if name in prime:
                own = in_slots[naming.show_key(name)]
                allowed = [on_air[minute] and any(slot.covers(minute) for slot in own) for minute in minutes]
                begin = min(slot.begin for slot in own)
            elif name in self.hours:
                hours = self.hours[name]
                allowed = [ordinary[minute] and hours.covers(minute) for minute in minutes]
                begin = hours.begin
            else:
                allowed, begin = ordinary, 0
                phase = (free.index(name) + 0.5) / len(free)
            self.daily[name] = Daily(count, allowed, begin, phase)

    def _clock(self, moment: float) -> tuple[time.struct_time, int]:
        local = time.localtime(moment + self.delay())
        return local, local.tm_hour * 60 + local.tm_min

    def _slot(self, minute: int) -> str:
        """The prime time at that minute, or ""."""
        return next((slot.key for slot in self.slots if slot.covers(minute)), "")

    def _open(self, minute: int) -> Callable[[str], bool]:
        return lambda show: show not in self.hours or self.hours[show].covers(minute)

    def _source(self, slot: str, minute: int) -> str:
        """The rotation that has something to air."""
        is_open = self._open(minute)
        for key in dict.fromkeys((slot, "")):
            if any(is_open(show) for show in self.rotations[key].catalogue):
                return key
        return "any"

    def choose(self, moment: float, state: dict) -> tuple[Episode, dict]:
        """The episode that begins at ``moment``, and the state after it."""
        local, minute = self._clock(moment)
        slot = self._slot(minute)
        state = {**state, "plan": slot, "source": ""}
        if self.daily:
            done = state["days"] = self._done(local, minute, state.get("days", {}))
            due = [name for name, daily in self.daily.items()
                   if daily.is_open(minute) and done[name][1] < daily.wanted(minute)]
            if due:
                show = min(due, key=lambda name: (*self.daily[name].urgency(minute, done[name][1]), self.order[name]))
                done[show][1] += 1
                state["positions"] = dict(state.get("positions", {}))
                episode = self.everything.following(show, state["positions"])
                return episode, {**state, "source": "daily", "last": show}

        source = self._source(slot, minute)
        rotation, is_open = self.rotations[source], self._open(minute)
        if source == "any":
            is_open = self._fillers(minute).__contains__
        others = state.get("prime", {})
        own = {**others.get(source, {}), "positions": state.get("positions", {})} if source else state
        first = None
        if not source and self.hours:
            state["begun"] = dict(state.get("begun", {}))
            first = self._not_yet_today(local, minute, state)
        episode, own = rotation.step(own, is_open, first)
        if not source and episode.series in self.hours:
            state["begun"][episode.series] = day_of(local, self.hours[episode.series].begin)
        if source:
            own = {"positions": own.pop("positions"), "prime": {**others, source: own}}
        return episode, {**state, **own, "source": source, "last": episode.series}

    def _not_yet_today(self, local: time.struct_time, minute: int, state: dict) -> str | None:
        """A show whose hours have begun without it. It does not wait for the end of another show's
        block, which could last longer than its hours, unless that one's own hours end no later."""
        def left(show: str) -> int:
            hours = self.hours.get(show)
            return (hours.end - minute) % MINUTES_A_DAY if hours and hours.covers(minute) else MINUTES_A_DAY

        limit = left(state.get("current")) if state.get("left") else MINUTES_A_DAY
        waiting = [show for show in self.rotations[""].catalogue if left(show) < limit
                   and state["begun"].get(show) != day_of(local, self.hours[show].begin)]
        queue = state.get("queue", [])
        return min(waiting, default=None, key=lambda show: (
            queue.index(show) if show in queue else len(queue), self.order[show]))

    def _fillers(self, minute: int) -> set[str]:
        shows = set(filter(self._open(minute), self.outside)) or self.outside
        counts = {show: self.daily[show].count if show in self.daily else math.inf for show in shows}
        return {show for show in shows if counts[show] == max(counts.values())}

    def _done(self, local: time.struct_time, minute: int, before: dict) -> dict[str, list]:
        """Show -> its day, how many episodes it has had, and its rule. One that is new or different in the
        middle of the day begins with the episode that is due now: those missed are not made up for."""
        done = {}
        for name, daily in self.daily.items():
            day = day_of(local, daily.begin)
            count, *rule = before[name][1:] if name in before and before[name][0] == day else (0,)
            if rule != [daily.rule]:
                count = max(count, daily.wanted(minute) - 1)
            done[name] = [day, count, daily.rule]
        return done

    def fits(self, moment: float, state: dict, show: str) -> bool:
        """Whether ``show``, chosen with ``state`` as the result, may still begin at ``moment``."""
        _, minute = self._clock(moment)
        slot = self._slot(minute)
        if state.get("plan", "") != slot:
            return False
        source = state.get("source", "")
        if source == "daily":
            return show in self.daily and self.daily[show].is_open(minute)
        if source == "any":
            return self._source(slot, minute) == "any"
        return self._open(minute)(show)
