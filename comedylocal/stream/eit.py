"""The programme guide inside the MPEG-TS stream, as digital television sends it.

Event information tables (ETSI EN 300 468): what is on now and next, and the coming
hours. Players that read them need no separate guide file.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from ..schedule import Item, Schedule, number_text
from . import ts

log = logging.getLogger(__name__)

HOURS = 24
MAX_EVENTS = 300           # tables must stay small, also with very short episodes
REPEAT = 8                 # seconds until the coming hours are sent again
SEGMENT = 3 * 3600         # the schedule table is divided into these, from midnight UTC on...
SECTIONS = 8               # ...each with this many sections at most
MAX_BODY = 4000
NOW_NEXT, COMING = 0x4E, 0x50
RUNNING, NOT_RUNNING = 4, 1


class Guide:
    def __init__(self, schedule: Schedule, language: str):
        self.schedule, self.language = schedule, language
        self._sent: dict[int, tuple[object, int]] = {}      # table -> its contents, version
        self._coming: tuple[object, bytes] = (None, b"")     # what it was made from, packets
        self._last = float("-inf")
        self._warned = False

    def packets(self, moment: float) -> bytes:
        """What to send at this moment of the schedule; packet counters start at 0."""
        try:
            return self._packets(moment)
        except Exception:                            # never at the expense of the picture
            if not self._warned:
                log.exception("The guide inside the stream cannot be made")
            self._warned = True
            return b""

    def _packets(self, moment: float) -> bytes:
        # The picture may begin a fraction of a frame before its episode does.
        moment += 0.02
        now = self.schedule.at(moment)
        following = self.schedule.upcoming(moment, 1)
        tables = self._table(NOW_NEXT, [
            [self._event(now, RUNNING)] if now else [], [self._event(i, NOT_RUNNING) for i in following]])
        if not 0 <= moment - self._last < REPEAT:
            self._last = moment
            tables = ts.section_packets(ts.PID_TDT, _time_table(moment)) + tables + self._hours(moment, now)
        return tables

    def _hours(self, moment: float, now: Item | None) -> bytes:
        midnight = int(moment // 86400) * 86400
        items = [now] if now else []
        items += (i for i in self.schedule.upcoming(moment, MAX_EVENTS) if i.start < moment + HOURS * 3600)
        source = midnight, now, items
        if source != self._coming[0]:
            self._coming = source, self._hours_table(midnight, now, items)
        return self._coming[1]

    def _hours_table(self, midnight: int, now: Item | None, items: list[Item]) -> bytes:
        count = int((round(items[-1].start) - midnight) // SEGMENT) + 1 if items else 1
        count = max(1, count)
        segments: list[list[bytes]] = [[] for _ in range(count)]
        for item in items:
            # An episode that began before midnight belongs to the first segment.
            index = max(0, int((round(item.start) - midnight) // SEGMENT))
            segments[index].append(self._event(item, RUNNING if item is now else NOT_RUNNING))
        return self._table(COMING, segments, SECTIONS)

    def _event(self, item: Item, status: int) -> bytes:
        start = round(item.start)
        details = " ".join(part for part in (number_text(item.episode), item.episode.title) if part)
        name, text = _text(item.episode.series, 100), _text(details, 140)
        short = self.language.encode() + bytes((len(name),)) + name + bytes((len(text),)) + text
        # short event descriptor, then content descriptor: comedy
        descriptors = b"\x4d" + bytes((len(short),)) + short + b"\x54\x02\x14\x00"
        return (
            (item.id & 0xFFFF).to_bytes(2, "big") + _moment(start) + _clock(max(1, round(item.end) - start))
            + (status << 13 | len(descriptors)).to_bytes(2, "big") + descriptors
        )

    def _table(self, table: int, segments: list[list[bytes]], room: int = 1) -> bytes:
        """One table. Every segment gets ``room`` section numbers, but only the used ones are sent."""
        contents, version = self._sent.get(table, (None, 31))
        if contents != segments:
            version = (version + 1) & 31
            self._sent[table] = segments, version
        sections = []
        for index, events in enumerate(segments):
            bodies = [b""]
            for event in events:
                if len(bodies[-1]) + len(event) > MAX_BODY:
                    bodies.append(b"")
                bodies[-1] += event
            bodies = bodies[:room]                   # hundreds of tiny files: the rest is left out
            sections += [(index * room + i, index * room + len(bodies) - 1, b) for i, b in enumerate(bodies)]
        last = sections[-1][0]
        return b"".join(ts.section_packets(ts.PID_EIT, ts.section(
            table, ts.SERVICE,
            ts.STREAM.to_bytes(2, "big") + ts.NETWORK.to_bytes(2, "big")
            # For "now and next" the two sections form a single segment.
            + bytes((last if room == 1 else segment_last, table)) + body,
            private=True, version=version, number=number, last=last,
        )) for number, segment_last, body in sections)


def _text(value: str, limit: int) -> bytes:
    data = " ".join("".join(c if c.isprintable() else " " for c in value).split()).encode()
    if not data:
        return b""
    return b"\x15" + data[:limit].decode("utf-8", "ignore").encode()     # 0x15 = UTF-8


def _clock(seconds: int) -> bytes:
    """hh mm ss, two decimal digits per byte."""
    seconds = min(seconds, 99 * 3600)
    return bytes.fromhex(f"{seconds // 3600:02}{seconds // 60 % 60:02}{seconds % 60:02}")


def _moment(when: float) -> bytes:
    """Day (Modified Julian Date) and time, UTC."""
    moment = datetime.fromtimestamp(when, timezone.utc)
    return (moment.toordinal() - 678_576).to_bytes(2, "big") + _clock(int(when) % 86400)


def _time_table(when: float) -> bytes:
    return b"\x70\x70\x05" + _moment(when)
