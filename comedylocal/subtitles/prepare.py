"""Choosing, extracting and caching the subtitles of an episode.

For every subtitle language of the channel the result is a :class:`Track`:

* ``cues``   text, used for WebVTT (empty when the source is an image track);
* ``events`` ready-made DVB subtitle packets, used for MPEG-TS.

All the slow work happens here, in the background and ahead of time. The stream
never waits for it: subtitles simply start appearing once they are ready.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import shutil
import struct
import time
import zlib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from ..config import Config
from ..ffmpeg import Tools, run
from ..library import locate, long_path
from ..schedule import Episode
from ..stream import ts
from . import render, text

log = logging.getLogger(__name__)

CACHE_VERSION = 2
CACHE_LIMIT = 2 * 1024 ** 3
EXTRACT_TIMEOUT = 900


@dataclass(frozen=True)
class Event:
    """A DVB display set, shown at ``time`` (seconds from the start of the episode)."""
    time: float
    offset: int
    size: int


@dataclass
class Track:
    language: str
    source: str                                  # "text" or "image"
    cues: list[text.Cue] = field(default_factory=list)
    events: list[Event] = field(default_factory=list)
    data_file: Path | None = None
    sup_file: Path | None = None

    def read(self, event: Event) -> bytes:
        assert self.data_file is not None
        with self.data_file.open("rb") as handle:
            handle.seek(event.offset)
            return zlib.decompress(handle.read(event.size))

    def lost(self) -> bool:
        """Somebody emptied the cache folder; it has to be prepared again."""
        return bool(self.events) and not (self.data_file and self.data_file.is_file())


def select(media: dict, language: str, untagged: str) -> dict | None:
    """The best subtitle source of an episode for one language, or None.

    External files win over internal tracks, text over images, and complete
    subtitles over "forced" ones (only signs) or those for the hearing impaired.
    """
    options = []
    for sidecar in media.get("sidecars", []):
        if (sidecar["language"] or untagged) == language:
            rank = (sidecar["forced"], 0, sidecar["sdh"], sidecar["language"] is None)
            options.append((rank, {"type": "file", "kind": "text", **sidecar}))
    for track in media.get("subtitles", []):
        if (track["language"] or untagged) == language and not track.get("commentary"):
            rank = (
                track["forced"], 1 if track["kind"] == "text" else 2, track["sdh"],
                track["language"] is None,
            )
            options.append((rank, {"type": "track", **track}))
    return min(options, key=lambda o: o[0])[1] if options else None


def trim_sup(data: bytes, start: float, clear: bytes) -> bytes:
    """A .sup file that begins at ``start``. ``clear`` is an empty display set at 0,
    which also keeps FFmpeg from moving the first subtitle to the beginning."""
    first, out, carried = round(start * ts.CLOCK), bytearray(clear), b""
    position = begin = 0
    while position + 13 <= len(data):
        pts, _, kind, size = struct.unpack_from(">IIBH", data, position + 2)
        position += 13 + size
        if kind != 0x80:
            continue
        chunk = bytearray(data[begin:position])
        shifted, at = max(0, pts - first), 0
        while at < len(chunk):
            struct.pack_into(">I", chunk, at + 2, shifted)
            at += 13 + struct.unpack_from(">H", chunk, at + 11)[0]
        if pts <= first:
            carried = bytes(chunk)     # still on screen at the starting point
        else:
            out += carried + chunk
            carried = b""
        begin = position
    return bytes(out + carried)


class Preparer:
    def __init__(self, config: Config, tools: Tools):
        self.config = config
        self.tools = tools
        self.cache = config.data_dir / "cache" / "subtitles"
        self._ready: dict[str, dict[str, Track]] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._one_at_a_time = asyncio.Lock()

    # --- public ---

    def key(self, episode: Episode) -> str:
        options = self.config.subtitles
        video = self.config.video
        media = {k: episode.media.get(k) for k in ("sidecars", "subtitles")}
        material = json.dumps([
            CACHE_VERSION, episode.path, episode.duration, media, options.languages, options.burn,
            options.untagged_language, options.font_size_percent, options.font, video.width, video.height,
        ], sort_keys=True)
        return hashlib.sha256(material.encode()).hexdigest()[:24]

    def ready(self, episode: Episode) -> dict[str, Track] | None:
        return self._ready.get(self.key(episode))

    def start(self, episode: Episode) -> asyncio.Task:
        """Prepare in the background; repeated calls share the same work."""
        key = self.key(episode)
        task = self._tasks.get(key)
        if task is not None and any(track.lost() for track in self._ready.get(key, {}).values()):
            self._ready.pop(key)
            self._tasks.pop(key)
            task = None
        if task is None:
            task = asyncio.create_task(self._prepare(key, episode))
            self._tasks[key] = task
            for old in list(self._tasks)[:-6]:   # current and next episodes are enough
                if self._tasks[old].done():
                    self._tasks.pop(old)
                    self._ready.pop(old, None)
        return task

    async def close(self) -> None:
        tasks = [t for t in self._tasks.values() if not t.done()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # --- work ---

    def languages(self) -> list[str]:
        options = self.config.subtitles
        extra = [options.burn] if options.burn not in ("none", *options.languages) else []
        return options.languages + extra

    async def _prepare(self, key: str, episode: Episode) -> dict[str, Track]:
        async with self._one_at_a_time:
            folder = self.cache / key
            try:
                tracks = await asyncio.to_thread(self._load, folder)
                if tracks is None:
                    started = time.monotonic()
                    await self._build(folder, episode)
                    tracks = await asyncio.to_thread(self._load, folder) or {}
                    log.info("Subtitles of %s: %s (%.1f s)", episode.path,
                             ", ".join(f"{t.language} {t.source}" for t in tracks.values()) or "none",
                             time.monotonic() - started)
                    await asyncio.to_thread(self._prune, folder)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Could not prepare the subtitles of %s", episode.path)
                tracks = {}
            self._ready[key] = tracks
            return tracks

    def _load(self, folder: Path) -> dict[str, Track] | None:
        index = folder / "index.json"
        try:
            content = json.loads(index.read_text(encoding="utf-8"))
            index.touch()                        # least recently used goes first
        except (OSError, ValueError):
            return None
        tracks = {}
        for language, entry in content.items():
            sup = folder / f"{language}.sup"
            tracks[language] = Track(
                language, entry["source"], [text.Cue(*c) for c in entry["cues"]],
                [Event(*e) for e in entry["events"]], folder / f"{language}.dvb",
                sup if sup.is_file() else None,
            )
        return tracks

    async def _build(self, folder: Path, episode: Episode) -> None:
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(parents=True)
        options = self.config.subtitles
        sources = {}
        for language in self.languages():
            source = select(episode.media, language, options.untagged_language)
            if source:
                sources[language] = source
        internal = {lang: s for lang, s in sources.items() if s["type"] == "track"}
        media_file = await asyncio.to_thread(locate, self.config.media_dirs, episode.path)
        if internal:
            await self._extract(folder, media_file, internal)
        index = {}
        for language, source in sources.items():
            try:
                index[language] = await self._convert(folder, media_file, language, source)
            except (OSError, ValueError) as exc:
                log.warning("Subtitle %s of %s cannot be used: %s", language, episode.path, exc)
        for leftover in (*folder.glob("*.srt"), *folder.glob("*.ts")):
            leftover.unlink()
        partial = folder / "index.tmp"
        partial.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
        partial.replace(folder / "index.json")   # its presence means "complete"

    async def _extract(self, folder: Path, media_file: Path, internal: dict[str, dict]) -> None:
        """Read the file once, for all the internal tracks that are needed."""
        head = [self.tools.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y"]
        outputs = []
        for language, source in internal.items():
            position = source["position"]
            if source["kind"] == "text":
                outputs += ["-map", f"0:s:{position}", "-c:s", "srt", str(folder / f"{language}.srt")]
            else:
                head += [f"-fix_sub_duration:s:{position}"]
                outputs += ["-map", f"0:s:{position}", *_DVB_OUTPUT, str(folder / f"{language}.ts")]
        code, _, error = await run([*head, "-i", str(media_file), *outputs], EXTRACT_TIMEOUT)
        if code != 0:
            log.warning("Subtitle extraction reported: %s", (error.splitlines() or ["unknown"])[-1])

    async def _convert(self, folder: Path, media_file: Path, language: str, source: dict) -> dict:
        cues: list[text.Cue] = []
        stream_file = folder / f"{language}.ts"
        if source["kind"] == "text":
            if source["type"] == "file":
                file = long_path(media_file).parent / PurePosixPath(source["file"])
            else:
                file = folder / f"{language}.srt"
            cues = await asyncio.to_thread(lambda: text.parse(file.read_bytes(), language))
            if not cues:
                raise ValueError("no text found in it")
            sup = folder / f"{language}.sup"
            await asyncio.to_thread(self._render, cues, sup)
            # -copyts: do not move the first subtitle to 0.
            # -fix_sub_duration: PGS has no end times, they come from the next picture.
            code, _, error = await run([
                self.tools.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
                "-copyts", "-fix_sub_duration", "-i", str(sup), *_DVB_OUTPUT, str(stream_file),
            ], EXTRACT_TIMEOUT)
            if code != 0:
                raise ValueError(f"FFmpeg: {error}")
            if self.config.subtitles.burn != language:
                sup.unlink()
        events = await asyncio.to_thread(_index_dvb, stream_file, folder / f"{language}.dvb")
        return {
            "source": source["kind"], "cues": [[c.start, c.end, c.text] for c in cues], "events": events,
        }

    def renderer(self) -> render.Renderer:
        options, video = self.config.subtitles, self.config.video
        font = self.config.resolve(options.font) if options.font else None
        return render.Renderer(video.width, video.height, options.font_size_percent, font)

    def _render(self, cues: list[text.Cue], target: Path) -> None:
        with target.open("wb") as handle:
            for display_set in render.pgs(cues, self.renderer()):
                handle.write(display_set)
                time.sleep(0)                    # let the streaming thread breathe

    def _prune(self, keep: Path) -> None:
        folders, total = [], 0
        for folder in self.cache.iterdir():
            if not folder.is_dir():
                continue
            size = sum(f.stat().st_size for f in folder.iterdir() if f.is_file())
            total += size
            index = folder / "index.json"
            folders.append((index.stat().st_mtime if index.exists() else 0, size, folder))
        for _, size, folder in sorted(folders, key=lambda f: f[0]):
            if total <= CACHE_LIMIT:
                break
            if folder != keep:
                shutil.rmtree(folder, ignore_errors=True)
                total -= size


_DVB_OUTPUT = ["-c:s", "dvbsub", "-muxdelay", "0", "-muxpreload", "0", "-f", "mpegts"]


def _index_dvb(stream_file: Path, target: Path) -> list[list]:
    """Unpack FFmpeg's transport stream into DVB payloads plus their times. They are compressed
    to about a fifth, which spares the memory card of a Raspberry Pi."""
    events, offset = [], 0
    data = stream_file.read_bytes() if stream_file.is_file() else b""
    with target.open("wb") as handle:
        for pts, payload in ts.read_pes(data):
            payload = zlib.compress(payload)
            handle.write(payload)
            events.append([pts / ts.CLOCK, offset, len(payload)])
            offset += len(payload)
    if not events:
        raise ValueError("no pictures found in it")
    return events
