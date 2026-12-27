"""What happened lately, in words for the web page. File names stay in the log file."""

from __future__ import annotations

import time
from collections import deque
from dataclasses import asdict, dataclass


@dataclass
class Event:
    time: float                    # the last time it happened
    text: str
    warning: bool
    count: int = 1


class Journal:
    def __init__(self, size: int = 50):
        self._events: deque[Event] = deque(maxlen=size)

    def add(self, text: str, warning: bool = False) -> None:
        if self._events and self._events[-1].text == text:
            self._events[-1].count += 1
            self._events[-1].time = time.time()
        else:
            self._events.append(Event(time.time(), text, warning))

    def latest(self) -> list[dict]:
        return [asdict(event) for event in reversed(self._events)]
