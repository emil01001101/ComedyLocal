"""The hours without programme: only the logo is on the screen. They come before every other rule."""

from __future__ import annotations

import datetime
from typing import NamedTuple

from .config import MINUTES_A_DAY, Slot

EARLY = 300            # an episode that would be cut after less than this many seconds is not begun
TOLERANCE = 0.1        # items last a whole number of frames, so they meet the clock only almost


class Window(NamedTuple):
    begin: float
    end: float


def window(hours: Slot, moment: float) -> Window:
    """The hours without programme that ``moment`` is in or, if it is in none, the next ones."""
    today = datetime.date.fromtimestamp(moment)
    for days in range(-1, 4):
        day = today + datetime.timedelta(days)
        begin = _at(day, hours.begin)
        end = _at(day if hours.begin < hours.end else day + datetime.timedelta(1), hours.end)
        # In spring, when the clock is put forward, short ones may not exist.
        if end - begin > 2 * TOLERANCE and moment < end - TOLERANCE:
            return Window(begin, end)
    raise AssertionError("every day has its hours")


def includes(found: Window | None, moment: float) -> bool:
    return found is not None and found.begin - TOLERANCE <= moment < found.end - TOLERANCE


def length(hours: Slot) -> int:
    """In seconds."""
    return (hours.end - hours.begin) % MINUTES_A_DAY * 60


def _at(day: datetime.date, minute: int) -> float:
    """That time of the day on the clock on the wall."""
    return datetime.datetime.combine(day, datetime.time(minute // 60, minute % 60)).timestamp()
