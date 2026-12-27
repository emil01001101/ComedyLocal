"""Joining the output of successive FFmpeg runs into one endless MPEG-TS stream.

Every episode is a separate FFmpeg process whose timestamps start from zero. A
player would see that as an interruption. The splicer therefore:

* replaces FFmpeg's tables with its own, identical for the whole life of the server;
* moves all timestamps (PTS, DTS, PCR) onto one timeline that only goes forward;
  an episode starts exactly one frame after the last frame of the previous one;
* keeps the packet counters of every track continuous;
* drops the few audio frames that would overlap at the joint;
* inserts the DVB subtitles, prepared in advance, at the right moments.

So for the player an episode change is just another key frame.
"""

from __future__ import annotations

import bisect
import logging
from dataclasses import dataclass, field
from typing import Callable, Protocol

from ..subtitles.prepare import Track
from . import dvb, ts
from .ts import AUDIO_FRAME, CLOCK, PACKET

log = logging.getLogger(__name__)

TABLE_INTERVAL = CLOCK * 4 // 10
SUBTITLE_LEAD = CLOCK // 2             # subtitles are sent this much ahead of their time
SUBTITLE_KEEPALIVE = 5 * CLOCK
FIRST_BASE = 4 * 3600 * CLOCK          # leaves room for positions before the starting point


@dataclass
class Run:
    """One FFmpeg process: a piece of an episode."""
    base: int                          # place on the timeline of its first frame
    position: float                    # second of the episode that frame shows
    wall: float                        # schedule time of that frame
    tracks: dict[str, Track] = field(default_factory=dict)
    offset: int | None = None          # added to FFmpeg's timestamps
    audio_shift: dict[int, int] = field(default_factory=dict)
    last_pts: int = 0
    frames: int = 0

    def media_time(self, pts: int) -> float:
        return self.position + (pts - self.base) / CLOCK

    def place(self, seconds: float) -> int:
        """Timeline position of a moment of the episode."""
        return self.base + round((seconds - self.position) * CLOCK)


class Sink(Protocol):
    def data(self, packets: bytes, key: bool, wall: float) -> None:
        """Complete multiplex; ``key``: a player can start here."""

    def video(self, packets: bytes, pts: int | None, key: bool, run: Run) -> None:
        """Video packets only; ``pts`` is given with the first packet of a frame."""

    def audio(self, index: int, pts: int, frame: bytes) -> None:
        """One AAC frame (ADTS)."""


class Splicer:
    def __init__(self, layout: ts.Layout, fps: int, sink: Sink):
        self.layout, self.sink = layout, sink
        self.frame = CLOCK // fps
        self.base = FIRST_BASE
        self.run: Run | None = None
        self._tables = layout.tables()
        self.guide: Callable[[float], bytes] | None = None   # tables to send along, given the schedule time
        self._counters: dict[int, int] = {}
        self._audio_end: dict[int, int] = {}
        self._versions = dict.fromkeys(layout.subtitles, 0)
        self._next_event: dict[str, int] = {}
        self._last_subtitle: dict[str, int] = {}
        self._last_tables = 0
        self._clock = 0                # DTS of the latest video frame
        self._rest = b""
        self._held: list[bytes] = []
        self._out = bytearray()
        self._out_key, self._out_wall = False, 0.0
        self._skipping: dict[int, bool] = {}
        self._sound: dict[int, list[bytes]] = {}   # audio packets whose PES is not complete yet
        self._frames: dict[int, tuple[int, bytearray]] = {}
        self._headers = b""            # of the current run's H.264 stream

    # --- runs ---

    def begin(self, position: float, wall: float) -> Run:
        self.run = Run(self.base, position, wall)
        self._rest, self._held = b"", []
        self._skipping, self._frames, self._sound = {}, {}, {}
        self._next_event = {}
        self._headers = b""
        return self.run

    def attach(self, tracks: dict[str, Track]) -> None:
        """Give the subtitles of the current episode; may come at any moment."""
        assert self.run is not None
        self.run.tracks = tracks
        if self.run.offset is not None:
            self._start_subtitles(self._clock)

    def end(self) -> None:
        """The FFmpeg process is gone; the next run continues from its last frame."""
        run = self.run
        if run is None:
            return
        for index in list(self._frames):
            self._finish_audio(index)
        self._flush()
        if run.frames:
            self.base = run.last_pts + self.frame
        self.run = None

    # --- packets ---

    def feed(self, data: bytes) -> None:
        data = self._rest + data
        usable = len(data) - len(data) % PACKET
        self._rest = data[usable:]
        for at in range(0, usable, PACKET):
            packet = data[at:at + PACKET]
            if packet[0] != 0x47:
                raise ValueError("FFmpeg's output lost its packet alignment")
            self._packet(packet)
        self._flush()

    def _packet(self, packet: bytes) -> None:
        run = self.run
        assert run is not None
        pid = (packet[1] & 0x1F) << 8 | packet[2]
        index = pid - ts.FFMPEG_AUDIO
        if pid != ts.FFMPEG_VIDEO and not 0 <= index < len(self.layout.audio):
            return                                   # FFmpeg's own tables, padding
        if run.offset is None:
            # Nothing can be placed on the timeline before the first video frame.
            if pid != ts.FFMPEG_VIDEO or not packet[1] & 0x40:
                self._held.append(packet)
                return
            at = ts.payload_offset(packet)
            run.offset = run.base - ts.read_timestamp(packet, at + 9)
            held, self._held = self._held, []
            self._video(packet)
            for earlier in held:
                self._packet(earlier)
        elif pid == ts.FFMPEG_VIDEO:
            self._video(packet)
        else:
            if packet[1] & 0x40:
                self._sound[index] = []
            if (sound := self._sound.get(index)) is not None:
                sound.append(packet)
                if complete := ts.audio_packets(sound):
                    del self._sound[index]
                    for one in complete:
                        self._audio(one, index)

    def _count(self, pid: int, packet: bytearray) -> None:
        """New PID and continuity counter, in place."""
        packet[1] = packet[1] & 0xE0 | pid >> 8
        packet[2] = pid & 255
        counter = self._counters.get(pid, 0)
        packet[3] = packet[3] & 0xF0 | counter
        if packet[3] & 0x10:                         # only packets with payload are counted
            self._counters[pid] = (counter + 1) & 15
        else:
            packet[3] = packet[3] & 0xF0 | (counter - 1) & 15

    def _shift_pes(self, packet: bytearray, at: int, delta: int) -> tuple[int, int]:
        """Move PTS and DTS; returns them on the (unwrapped) timeline."""
        reference = self._clock or self.run.base
        pts = dts = ts.nearest(ts.read_timestamp(packet, at + 9) + delta, reference)
        both = packet[at + 7] & 0xC0 == 0xC0
        packet[at + 9:at + 14] = ts.write_timestamp(pts, 3 if both else 2)
        if both:
            dts = ts.nearest(ts.read_timestamp(packet, at + 14) + delta, reference)
            packet[at + 14:at + 19] = ts.write_timestamp(dts, 1)
        return pts, dts

    def _key_frame(self, packet: bytes) -> list[bytes]:
        """Make sure that players can start here.

        Some encoders (Raspberry Pi) describe the video only once, before the first picture.
        """
        at = ts.payload_offset(packet)
        at += 9 + packet[at + 8]
        picture = packet[at:]
        if headers := ts.video_headers(picture):
            self._headers = headers
        elif self._headers and len(self._headers) < 160 and not ts.has_headers(picture):
            if picture[:5] == b"\0\0\0\x01\x09":       # an access unit delimiter stays first
                at += 6
            return ts.insert_payload(packet, at, self._headers)
        return [packet]

    def _video(self, original: bytes) -> None:
        if original[1] & 0x40 and original[3] & 0x20 and original[4] and original[5] & 0x40:
            for packet in self._key_frame(original):
                self._video_packet(packet)
        else:
            self._video_packet(original)

    def _video_packet(self, original: bytes) -> None:
        run, packet = self.run, bytearray(original)
        key, pts = False, None
        if packet[3] & 0x20 and packet[4]:
            key = bool(packet[5] & 0x40) and bool(packet[1] & 0x40)
            if packet[5] & 0x10:                     # PCR: 33 bits at 90 kHz + 9 bits at 27 MHz
                clock = int.from_bytes(packet[6:10], "big") << 1 | packet[10] >> 7
                clock = (clock + run.offset) % ts.WRAP
                packet[6:10] = (clock >> 1).to_bytes(4, "big")
                packet[10] = packet[10] & 0x7F | (clock & 1) << 7
        if packet[1] & 0x40:
            pts, dts = self._shift_pes(packet, ts.payload_offset(packet), run.offset)
            first = not run.frames
            run.frames += 1
            run.last_pts = max(run.last_pts, pts)
            self._clock = dts
            if key:
                self._flush()
                self._out_key = True
            if key or dts - self._last_tables >= TABLE_INTERVAL:
                self._write_tables(self._tables)
                self._last_tables = dts
            self._out_wall = run.wall + (pts - run.base) / CLOCK
            if key and self.guide:
                self._write_tables(self.guide(self._out_wall))
            if first:
                self._start_subtitles(run.base)
            else:
                self._send_subtitles(dts + SUBTITLE_LEAD)
        self._count(ts.PID_VIDEO, packet)
        self._out += packet
        self.sink.video(bytes(packet), pts, key, run)

    def _write_tables(self, tables: bytes) -> None:
        for at in range(0, len(tables), PACKET):
            packet = bytearray(tables[at:at + PACKET])
            self._count((packet[1] & 0x1F) << 8 | packet[2], packet)
            self._out += packet

    def _audio(self, original: bytes, index: int) -> None:
        packet, run = bytearray(original), self.run
        at = ts.payload_offset(packet)
        if packet[1] & 0x40:
            self._finish_audio(index)
            # The clock only advances with the video, so reference it for unwrapping.
            pts = ts.nearest(
                ts.read_timestamp(packet, at + 9) + run.offset, self._clock or run.base
            )
            end = self._audio_end.get(index, run.base)
            if index not in run.audio_shift:
                if pts < end - AUDIO_FRAME // 2:
                    self._skipping[index] = True     # already covered by the previous episode
                    return
                # Continue exactly where the previous episode stopped (at most 11 ms away).
                close = pts <= end + AUDIO_FRAME // 2 and index in self._audio_end
                run.audio_shift[index] = end - pts if close else 0
            self._skipping[index] = False
            pts, _ = self._shift_pes(packet, at, run.offset + run.audio_shift[index])
            self._audio_end[index] = pts + AUDIO_FRAME
            self._frames[index] = (pts, bytearray(packet[at + 9 + packet[at + 8]:]))
        elif self._skipping.get(index, True):
            return
        elif at < PACKET:
            self._frames[index][1].extend(packet[at:])
        self._count(self.layout.audio_pid(index), packet)
        self._out += packet

    def _finish_audio(self, index: int) -> None:
        if index in self._frames:
            pts, frame = self._frames.pop(index)
            self.sink.audio(index, pts, bytes(frame))

    def _flush(self) -> None:
        if self._out:
            self.sink.data(bytes(self._out), self._out_key, self._out_wall)
            self._out.clear()
            self._out_key = False

    # --- subtitles ---

    def _write_subtitle(self, language: str, pts: int, payload: bytes | None) -> None:
        # A cut episode may have announced a subtitle that lies beyond the cut.
        pts = max(pts, self._last_subtitle.get(language, -1) + 1)
        version = self._versions[language] = (self._versions[language] + 1) & 15
        payload = dvb.with_version(payload, version) if payload else dvb.clear(version)
        pid = self.layout.subtitle_pid(language)
        packets, self._counters[pid] = ts.pes_packets(pid, pts, payload, self._counters.get(pid, 0))
        self._out += packets
        self._last_subtitle[language] = pts

    def _start_subtitles(self, pts: int) -> None:
        """Show what should be on the screen right now, which may well be nothing."""
        run = self.run
        for language in self.layout.subtitles:
            track = run.tracks.get(language)
            events = track.events if track else []
            following = bisect.bisect_right([e.time for e in events], run.media_time(pts) + 0.001)
            payload = track.read(events[following - 1]) if following else None
            self._write_subtitle(language, pts, payload)
            self._next_event[language] = following
        self._send_subtitles(pts + SUBTITLE_LEAD)

    def _send_subtitles(self, until: int) -> None:
        run = self.run
        for language in self.layout.subtitles:
            track = run.tracks.get(language)
            events = track.events if track else []
            following = self._next_event[language]
            while following < len(events) and run.place(events[following].time) <= until:
                event = events[following]
                try:
                    data = track.read(event)
                except OSError as exc:               # never at the expense of the picture
                    log.warning("No %s subtitles for the rest of this episode: %s", language, exc)
                    following = len(events)
                    break
                self._write_subtitle(language, run.place(event.time), data)
                following += 1
            self._next_event[language] = following
            if not events and self._clock - self._last_subtitle[language] > SUBTITLE_KEEPALIVE:
                self._write_subtitle(language, self._clock, None)
