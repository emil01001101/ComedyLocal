"""HLS, cut in memory from the very same encoded stream (nothing is encoded twice).

Video segments hold only the picture. Every audio language is a separate playlist
of AAC segments, every subtitle language a playlist of WebVTT segments, so the
player can switch languages on its own.
"""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field

from .. import languages
from ..subtitles.text import Cue
from . import ts
from .splicer import Run
from .ts import AUDIO_FRAME, CLOCK

WINDOW = 15
TARGET_DURATION = 3        # key frames come every 2 s, so segments never exceed it
AUDIO_PATIENCE = CLOCK     # how long a finished video segment waits for its sound


@dataclass
class Segment:
    number: int
    start: int
    run: Run
    video: bytearray = field(default_factory=bytearray)
    audio: list[list[tuple[int, bytes]]] = field(default_factory=list)
    end: int = 0
    era: int = 0               # grows whenever the format of the picture changes

    @property
    def duration(self) -> float:
        return (self.end - self.start) / CLOCK


class Packager:
    def __init__(self, layout: ts.Layout):
        self.layout = layout
        self.segments: deque[Segment] = deque(maxlen=WINDOW)
        self._tables = layout.video_tables()
        self._next = self._era = 0
        self._format: object = None
        self._open: Segment | None = None
        self._waiting: Segment | None = None
        self._sound: list[deque[tuple[int, bytes]]] = [deque() for _ in layout.audio]
        self._sound_until = [0] * len(layout.audio)
        self._news = asyncio.Event()

    def expect(self, format: object) -> None:
        """Call before every run: players must be told when the picture's format changes."""
        if self._format not in (None, format):
            self._era += 1
        self._format = format

    # --- fed by the splicer ---

    def video(self, packets: bytes, pts: int | None, key: bool, run: Run) -> None:
        if key and pts is not None:
            if self._open is not None:
                self._publish()
                self._open.end = pts
                self._waiting = self._open
            self._open = Segment(self._next, pts, run, era=self._era)
            self._next += 1
            self._open.video += self._numbered_tables(self._open.number)
        if self._open is not None:
            self._open.video += packets
        if pts is not None and self._waiting is not None:
            wanted = self._waiting.end
            if pts > wanted + AUDIO_PATIENCE or all(t >= wanted for t in self._sound_until):
                self._publish()

    def audio(self, index: int, pts: int, frame: bytes) -> None:
        self._sound[index].append((pts, frame))
        self._sound_until[index] = pts + AUDIO_FRAME
        if self._waiting and all(t >= self._waiting.end for t in self._sound_until):
            self._publish()

    def reset(self) -> None:
        """The channel stopped: nothing old may be served to the next viewer."""
        self.segments.clear()
        self._open = self._waiting = self._format = None
        for frames in self._sound:
            frames.clear()

    def _numbered_tables(self, number: int) -> bytes:
        data = bytearray(self._tables)
        for at in range(3, len(data), ts.PACKET):
            data[at] = data[at] & 0xF0 | number & 15
        return bytes(data)

    def _publish(self) -> None:
        segment, self._waiting = self._waiting, None
        if segment is None:
            return
        for frames in self._sound:
            mine = []
            while frames and frames[0][0] < segment.end:
                frame = frames.popleft()
                if frame[0] >= segment.start - CLOCK:
                    mine.append(frame)
            segment.audio.append(mine)
        self.segments.append(segment)
        news, self._news = self._news, asyncio.Event()
        news.set()

    async def wait_ready(self, count: int, timeout: float) -> bool:
        """Wait for a comfortable start; true if there is anything to play."""
        try:
            async with asyncio.timeout(timeout):
                while len(self.segments) < count:
                    await self._news.wait()
        except TimeoutError:
            pass
        return bool(self.segments)

    # --- served over HTTP ---

    def master(self, name: str, prefix: str, token: str, default_subtitle: str, video) -> str:
        lines = ["#EXTM3U", "#EXT-X-VERSION:6", "#EXT-X-INDEPENDENT-SEGMENTS"]
        for index, language in enumerate(self.layout.audio):
            lines.append(
                f'#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="{languages.display_name(language)}",'
                f'LANGUAGE="{languages.two_letter(language)}",DEFAULT={"NO" if index else "YES"},'
                f'AUTOSELECT=YES,CHANNELS="2",URI="{prefix}/audio-{language}.m3u8?s={token}"'
            )
        for language in self.layout.subtitles:
            chosen = "YES" if language == default_subtitle else "NO"
            # Otherwise players may turn them on by themselves, by the language of the device.
            automatic = "NO" if default_subtitle == "none" else "YES"
            lines.append(
                f'#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="{languages.display_name(language)}",'
                f'LANGUAGE="{languages.two_letter(language)}",DEFAULT={chosen},'
                f'AUTOSELECT={automatic},FORCED=NO,URI="{prefix}/subs-{language}.m3u8?s={token}"'
            )
        rate = video.bitrate_kbps * 1250 + 300_000
        subtitles = ',SUBTITLES="subs"' if self.layout.subtitles else ""
        lines.append(
            f'#EXT-X-STREAM-INF:BANDWIDTH={rate},RESOLUTION={video.width}x{video.height},'
            f'FRAME-RATE={video.fps:.3f},CODECS="avc1.640028,mp4a.40.2",AUDIO="audio"{subtitles}'
        )
        lines.append(f"{prefix}/video.m3u8?s={token}")
        return "\n".join(lines) + "\n"

    def playlist(self, track: str, extension: str, token: str) -> str:
        lines = [
            "#EXTM3U", "#EXT-X-VERSION:6", f"#EXT-X-TARGETDURATION:{TARGET_DURATION}",
            f"#EXT-X-MEDIA-SEQUENCE:{self.segments[0].number if self.segments else self._next}",
        ]
        era = self.segments[0].era if self.segments else self._era
        if era:
            lines.append(f"#EXT-X-DISCONTINUITY-SEQUENCE:{era}")
        for segment in self.segments:
            if segment.era != era:
                era = segment.era
                lines.append("#EXT-X-DISCONTINUITY")
            lines += [f"#EXTINF:{segment.duration:.5f},", f"{track}-{segment.number}.{extension}?s={token}"]
        return "\n".join(lines) + "\n"

    def find(self, number: int) -> Segment | None:
        return next((s for s in self.segments if s.number == number), None)

    def audio_segment(self, segment: Segment, language: str) -> bytes:
        frames = segment.audio[self.layout.audio.index(language)]
        first = frames[0][0] if frames else segment.start
        return _timestamp_tag(first) + b"".join(frame for _, frame in frames)

    def subtitle_segment(self, segment: Segment, language: str) -> str:
        """Cues keep their time within the episode, so a cue that spans two segments
        is identical in both and players recognise it as one."""
        run = segment.run
        track = run.tracks.get(language)
        begin, end = run.media_time(segment.start), run.media_time(segment.end)
        cues = [c for c in track.cues if c.start < end and c.end > begin] if track else []
        origin = run.place(0) % ts.WRAP
        head = f"WEBVTT\nX-TIMESTAMP-MAP=MPEGTS:{origin},LOCAL:00:00:00.000\n\n"
        return head + "".join(_vtt_cue(cue) for cue in cues)


def _timestamp_tag(pts: int) -> bytes:
    """ID3 tag that tells the player where packed audio belongs on the timeline."""
    body = b"com.apple.streaming.transportStreamTimestamp\0" + (pts % ts.WRAP).to_bytes(8, "big")
    frame = b"PRIV" + len(body).to_bytes(4, "big") + b"\0\0" + body
    assert len(body) < 128 and len(frame) < 128      # "syncsafe" sizes need no conversion
    return b"ID3\x04\0\0" + len(frame).to_bytes(4, "big") + frame


def _vtt_time(seconds: float) -> str:
    ms = round(seconds * 1000)
    return f"{ms // 3_600_000:02}:{ms // 60_000 % 60:02}:{ms // 1000 % 60:02}.{ms % 1000:03}"


def _vtt_cue(cue: Cue) -> str:
    body = cue.text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return f"{_vtt_time(cue.start)} --> {_vtt_time(cue.end)}\n{body}\n\n"
