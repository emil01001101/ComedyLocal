"""Scanning the media folder and probing files with ffprobe."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from . import languages, naming
from .config import Config
from .db import Database
from .ffmpeg import Tools, run
from .schedule import Episode

log = logging.getLogger(__name__)

TEXT_CODECS = {"subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text"}
IMAGE_CODECS = {"hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle"}
PROBE_CONCURRENCY = 4
MAX_EXTRA_SECONDS = 300


@dataclass
class Found:
    """A video file seen on disk."""
    relative: str
    series: str
    name: naming.EpisodeName
    signature: str
    sidecars: list[dict]
    maybe_extra: bool


@dataclass
class ScanResult:
    total: int = 0
    probed: int = 0
    broken: int = 0
    missing: int = 0
    returned: int = 0
    series: int = 0
    finished_at: float = field(default_factory=time.time)


def long_path(path: Path) -> Path:
    """Lift the 260 character limit of Windows. FFmpeg does this by itself."""
    text = str(path)
    if os.name != "nt" or text.startswith("\\\\?\\"):
        return path
    text = os.path.abspath(text)
    if text.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + text[2:])
    return Path("\\\\?\\" + text)


def _storable(name: str) -> bool:
    """File names that are not valid Unicode cannot be stored or displayed."""
    try:
        name.encode("utf-8")
        return True
    except UnicodeEncodeError:
        log.warning("Skipping a file whose name is not valid Unicode: %r", name)
        return False


def _sidecars(path: Path, listing: dict[Path, list[os.DirEntry]]) -> list[dict]:
    """External subtitles next to the episode or in its Subs/ folder."""
    result = []
    folders = [path.parent] + [
        path.parent / e.name for e in listing.get(path.parent, [])
        if e.name.casefold() in naming.SUBTITLE_FOLDERS and e.is_dir()
    ]
    for folder in folders:
        if folder not in listing:
            try:
                listing[folder] = list(os.scandir(folder))
            except OSError:
                listing[folder] = []
        for entry in listing[folder]:
            stem, extension = os.path.splitext(entry.name)
            if extension.lower() not in naming.SUBTITLE_EXTENSIONS or not _storable(stem):
                continue
            match = naming.match_subtitle(path.stem, stem)
            if match is None:
                continue
            try:
                info = entry.stat()
            except OSError:
                continue
            relative = os.path.relpath(folder / entry.name, path.parent).replace(os.sep, "/")
            result.append({
                "file": relative, "language": match.language, "forced": match.forced,
                "sdh": match.hearing_impaired, "stamp": f"{info.st_size}:{info.st_mtime_ns}",
            })
    return sorted(result, key=lambda s: s["file"])


def walk(media_dir: Path, include_specials: bool, quiet: bool = False) -> list[Found]:
    """List every candidate episode. Raises OSError if the folder is unreadable."""
    found: list[Found] = []
    media_dir = long_path(media_dir)
    shows = [e for e in os.scandir(media_dir) if e.is_dir() and not e.name.startswith((".", "$", "@"))]
    for show in sorted(shows, key=lambda e: naming.natural_key(e.name)):
        listing: dict[Path, list[os.DirEntry]] = {}

        def failed(exc: OSError) -> None:
            log.log(logging.DEBUG if quiet else logging.WARNING,
                    "Cannot read a folder of %s: %s", show.name, exc.strerror)

        for folder, subfolders, files in os.walk(show.path, onerror=failed):
            subfolders[:] = sorted(
                d for d in subfolders if not d.startswith((".", "@")) and not naming.is_extra_folder(d)
            )
            videos = [
                f for f in files
                if os.path.splitext(f)[1].lower() in naming.VIDEO_EXTENSIONS and not f.startswith(".")
            ]
            if not videos:
                continue
            here = Path(folder)
            try:
                listing[here] = list(os.scandir(here))
            except OSError:
                continue
            for file in videos:
                path = here / file
                kind = naming.extra_kind(path.stem)
                relative_text = str(path.relative_to(media_dir))
                if kind == "extra" or not _storable(relative_text):
                    continue
                relative = PurePosixPath(path.relative_to(media_dir).as_posix())
                name = naming.parse_episode(relative)
                if name.season == 0 and not include_specials:
                    continue
                try:
                    info = path.stat()
                except OSError:
                    continue
                sidecars = _sidecars(path, listing)
                stamps = "|".join(f"{s['file']}={s['stamp']}" for s in sidecars)
                found.append(Found(
                    str(relative), show.name, name, f"{info.st_size}:{info.st_mtime_ns}|{stamps}",
                    sidecars, kind == "maybe",
                ))
    return found


def fingerprint(found: list[Found]) -> int:
    """Changes whenever a file is added, removed, or still growing."""
    return hash(frozenset((item.relative, item.signature) for item in found))


def parse_probe(data: dict) -> tuple[float, dict]:
    """Reduce ffprobe's JSON to (duration, media description)."""
    video, audio, subtitles = None, [], []
    counters = {"audio": 0, "subtitle": 0}
    for stream in data.get("streams", []):
        kind = stream.get("codec_type")
        tags = {k.lower(): v for k, v in (stream.get("tags") or {}).items()}
        flags = stream.get("disposition") or {}
        title = str(tags.get("title") or "")
        if kind == "video":
            if not flags.get("attached_pic") and video is None and stream.get("width"):
                video = {
                    "index": stream["index"], "codec": stream.get("codec_name"),
                    "width": stream["width"], "height": stream["height"],
                    "fps": stream.get("avg_frame_rate"), "transfer": stream.get("color_transfer"),
                    "pixels": stream.get("pix_fmt"), "matrix": stream.get("color_space"),
                }
            continue
        if kind not in counters:
            continue
        position = counters[kind]
        counters[kind] += 1
        entry = {
            "position": position, "codec": stream.get("codec_name"),
            "language": languages.normalize(tags.get("language")),
            "default": bool(flags.get("default")),
        }
        lowered = title.casefold()
        if kind == "audio":
            if not stream.get("channels") or not stream.get("codec_name"):
                continue
            entry["channels"] = stream["channels"]
            entry["commentary"] = bool(
                flags.get("comment") or flags.get("visual_impaired")
                or "comment" in lowered or "comentari" in lowered
            )
            audio.append(entry)
        else:
            entry["kind"] = (
                "text" if entry["codec"] in TEXT_CODECS
                else "image" if entry["codec"] in IMAGE_CODECS else None
            )
            if entry["kind"] is None:
                continue
            entry["forced"] = bool(flags.get("forced") or "forced" in lowered)
            entry["sdh"] = bool(flags.get("hearing_impaired") or "sdh" in lowered)
            entry["commentary"] = bool(flags.get("comment") or "comment" in lowered)
            subtitles.append(entry)
    if video is None:
        raise ValueError("no video track")
    try:
        duration = float(data["format"]["duration"])
    except (KeyError, ValueError):
        raise ValueError("unknown duration") from None
    if duration < 1:
        raise ValueError("shorter than one second")
    return duration, {"video": video, "audio": audio, "subtitles": subtitles}


def _outdated(row) -> bool:
    """Analysed by an earlier version, which did not note everything needed now."""
    return row["status"] == "ok" and "matrix" not in json.loads(row["media"])["video"]


async def probe(tools: Tools, path: Path) -> tuple[float, dict]:
    code, out, error = await run([
        tools.ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
        "-i", str(path),
    ], 60)
    if code != 0:
        reason = (error.splitlines() or ["ffprobe failed"])[-1]
        raise ValueError(reason.replace(str(path), path.name))
    return parse_probe(json.loads(out))


class Library:
    def __init__(self, config: Config, db: Database, tools: Tools):
        self.config = config
        self.db = db
        self.tools = tools
        self.scanning = False
        self.last_result: ScanResult | None = None
        self.scanned: int | None = None              # fingerprint of the folder at the last scan
        self._lock = asyncio.Lock()

    def path_of(self, relative: str) -> Path:
        return self.config.media_dir / PurePosixPath(relative)

    def available(self) -> bool:
        """False without the disk or network share. Its empty mount point may well exist."""
        try:
            with os.scandir(long_path(self.config.media_dir)) as entries:
                return any(True for _ in entries)
        except OSError:
            return False

    def look(self) -> int | None:
        """The fingerprint of the folder right now, without opening any file."""
        try:
            return fingerprint(walk(self.config.media_dir, self.config.library.include_specials, quiet=True))
        except OSError:
            return None

    def problems(self, limit: int = 50) -> list[dict]:
        """The files that cannot be aired, by the name of the episode."""
        rows = self.db.query(
            "SELECT series, season, episode, title FROM episodes WHERE status='broken'"
            " ORDER BY series, season, episode, title LIMIT ?", limit)
        return [dict(row) for row in rows]

    async def scan(self) -> ScanResult:
        """Bring the database up to date; only new or changed files are probed."""
        async with self._lock:
            self.scanning = True
            try:
                self.last_result = await self._scan()
                return self.last_result
            finally:
                self.scanning = False

    async def _scan(self) -> ScanResult:
        result = ScanResult()
        started = time.monotonic()
        found = await asyncio.to_thread(
            walk, self.config.media_dir, self.config.library.include_specials
        )
        self.scanned = fingerprint(found)
        known = {row["path"]: row for row in self.db.query("SELECT * FROM episodes")}
        if not found and any(row["status"] == "ok" for row in known.values()):
            # Most likely an unplugged disk or an unmounted share.
            log.warning("The media folder looks empty; keeping the existing library untouched")
            result.total = sum(row["status"] == "ok" for row in known.values())
            return result

        limit = asyncio.Semaphore(PROBE_CONCURRENCY)

        async def examine(item: Found) -> None:
            async with limit:
                error, duration, media, status = None, 0.0, {}, "ok"
                try:
                    duration, media = await probe(self.tools, self.path_of(item.relative))
                    media["sidecars"] = item.sidecars
                    if item.maybe_extra and duration < MAX_EXTRA_SECONDS:
                        status = "ignored"
                except (ValueError, OSError) as exc:
                    status, error = "broken", str(exc)
                    before = known.get(item.relative)
                    again = self.last_result and before and before["status"] == "broken"
                    log.log(logging.DEBUG if again else logging.WARNING,
                            "Skipping a broken file: %s (%s)", item.relative, error)
                result.probed += 1
                before = known.get(item.relative)
                if status == "ok" and before and (before["status"] == "missing" or (
                        before["status"] == "broken" and before["signature"] == item.signature)):
                    result.returned += 1             # not a new file: a disk or a share was away
                name = item.name
                self.db.execute(
                    "INSERT INTO episodes(path, series, season, episode, title, sort_key, signature,"
                    " duration, media, status, error) VALUES(?,?,?,?,?,?,?,?,?,?,?)"
                    " ON CONFLICT(path) DO UPDATE SET series=excluded.series, season=excluded.season,"
                    " episode=excluded.episode, title=excluded.title, sort_key=excluded.sort_key,"
                    " signature=excluded.signature, duration=excluded.duration, media=excluded.media,"
                    " status=excluded.status, error=excluded.error",
                    item.relative, item.series, name.season, name.episode, name.title,
                    json.dumps(name.sort_key), item.signature, duration, json.dumps(media), status, error,
                )

        changed = [
            item for item in found
            if item.relative not in known
            or known[item.relative]["signature"] != item.signature
            # "broken" may have been a disk or a network share that did not answer in time.
            or known[item.relative]["status"] in ("missing", "broken")
            or _outdated(known[item.relative])
        ]
        await asyncio.gather(*(examine(item) for item in changed))

        present = {item.relative for item in found}
        for path, row in known.items():
            if path not in present and row["status"] != "missing":
                self.db.execute("UPDATE episodes SET status='missing' WHERE id=?", row["id"])
                result.missing += 1
        row = self.db.one(
            "SELECT COUNT(*) AS total, COUNT(DISTINCT series) AS series FROM episodes WHERE status='ok'"
        )
        result.broken = self.db.one("SELECT COUNT(*) AS n FROM episodes WHERE status='broken'")["n"]
        result.total, result.series = row["total"], row["series"]
        result.finished_at = time.time()
        log.info(
            "Library: %d episodes in %d shows (%d analysed, %d broken, %d gone) in %.1f s",
            result.total, result.series, result.probed, result.broken, result.missing,
            time.monotonic() - started,
        )
        return result

    async def mark_missing(self, episode: Episode) -> None:
        """A file is gone when it should be aired. Often the whole show is, so look at all of
        it: finding out one episode at a time would cost the show its place."""
        rows = self.db.query("SELECT id, path FROM episodes WHERE series=? AND status='ok'", episode.series)
        gone = await asyncio.to_thread(lambda: [
            row["id"] for row in rows if not long_path(self.path_of(row["path"])).is_file()])
        for episode_id in {episode.id, *gone}:
            self.db.execute("UPDATE episodes SET status='missing' WHERE id=?", episode_id)
