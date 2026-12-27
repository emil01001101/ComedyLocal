"""A channel: its viewers, and the FFmpeg process that exists only for them."""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import AsyncIterator, Callable

from ..banner import Banner, window
from ..config import Config
from ..db import Database
from ..ffmpeg import Encoder, Tools, choose_encoder, spawn, terminate
from ..journal import Journal
from ..library import Library, long_path
from ..logo import Logo
from ..schedule import Episode, Item, Schedule, number_text
from ..subtitles import prepare, render
from . import command, quality, ts
from .hls import Packager
from .ring import Chunk, Lagging, Ring
from .splicer import Run, Splicer

log = logging.getLogger(__name__)

RING_SECONDS = 30          # how far behind a slow viewer may fall
HLS_TIMEOUT = 30           # an HLS viewer is gone after this long without a segment request
MAX_LAG = 10               # when the computer cannot keep up, jump instead of drifting away
STALL_TIMEOUT = 20
MAX_FAILURES = 3
MAX_HLS_VIEWERS = 500
HEARTBEAT = 10
QUALITY_RETRY = 30 * 60    # after lowering the quality; doubled each time the retry fails
QUALITY_RETRY_MAX = 24 * 3600


@dataclass(eq=False)
class Viewer:
    """Somebody reading the MPEG-TS stream."""
    address: str
    position: int | None = None
    gone: asyncio.Event = field(default_factory=asyncio.Event)
    reason: str = "closed"


class Channel:
    def __init__(
        self, config: Config, db: Database, tools: Tools, encoder: Encoder, library: Library,
        clock: Callable[[], float] = time.time, journal: Journal | None = None,
    ):
        self.config, self.db, self.tools, self.encoder = config, db, tools, encoder
        self.library, self.clock, self.journal = library, clock, journal or Journal()
        self.id, self.name = config.channel.id, config.channel.name
        self.schedule = Schedule(config, db, self.id)
        self.preparer = prepare.Preparer(config, tools)
        self.logo, self.banner = Logo(config), Banner(config)
        subtitles = config.subtitles
        ordered = sorted(subtitles.languages, key=lambda code: code != subtitles.default)
        self.layout = ts.Layout(self.name, tuple(config.audio.languages), tuple(ordered))
        self.ring = Ring(RING_SECONDS + config.ffmpeg.buffer_seconds)
        self.hls = Packager(self.layout)
        self.splicer = Splicer(self.layout, config.video.fps, self)

        self.viewers: set[Viewer] = set()
        self._hls_viewers: dict[str, float] = {}             # token -> last segment request
        self._hls_expired: OrderedDict[str, None] = OrderedDict()
        self._last_viewer = 0.0                              # monotonic: when somebody last watched
        self._last_viewer_wall = 0.0

        self.state = "stopped"
        self.starts = 0                                      # FFmpeg processes started so far
        self.process: asyncio.subprocess.Process | None = None
        self.on_air: Item | None = None
        self.head: float | None = None                       # schedule time produced so far
        self._task: asyncio.Task | None = None
        self._watcher: asyncio.Task | None = None
        self._interruption = asyncio.Event()                 # ends the FFmpeg process on air...
        self._reason = ""                                    # ...to "skip" the episode or to "restart" it here
        self._drawn: tuple | None = None                     # settings visible in the picture on air
        self._announced: tuple[Item, int] | None = None      # on air, and the episode its banner names
        self._level = min(int(db.get_state(self.id, "quality", 0)), len(quality.levels(config, encoder)) - 1)
        self._raised_at, self._retry_wait = float("-inf"), QUALITY_RETRY
        self._retry_at = time.monotonic() + QUALITY_RETRY
        self._closing = self._stopping = False

    # --- the clock of the schedule ---

    @property
    def pausing(self) -> bool:
        return self.config.channel.mode == "pause"

    @property
    def paused_at(self) -> float | None:
        """In "pause" mode: the frozen moment of the schedule, while nobody watches."""
        if self.pausing and self._task is None:
            return self.db.get_state(self.id, "paused_at")
        return None

    def present(self) -> float:
        """The schedule time shown right now (frozen while paused)."""
        paused = self.paused_at
        return self.clock() if paused is None else paused

    def settled_until(self) -> float:
        """Up to here the programme is already produced and must not change."""
        return max(self.present(), self.head or 0)

    def delay(self) -> float:
        """How much later than stored the frozen programme would air if resumed now."""
        return self.clock() - self.present()

    def prepare(self) -> None:
        """At startup."""
        if self.pausing:
            # "watched_until" exists if the server died while somebody was watching.
            frozen = self.db.get_state(self.id, "watched_until") or self.db.get_state(self.id, "paused_at")
            self.db.set_state(self.id, "paused_at", frozen or self.clock())
        else:
            self.db.set_state(self.id, "paused_at", None)
        self.db.set_state(self.id, "watched_until", None)
        self.schedule.prepare(self.settled_until())

    def refresh(self) -> None:
        """After a library scan, and from time to time."""
        self.schedule.refresh(self.settled_until())
        self._keep_picture_right()

    def settings_changed(self) -> None:
        self.schedule.prepare(self.settled_until())
        self._keep_picture_right()

    def replan(self) -> None:
        self.schedule.replan(self.settled_until())
        self._keep_picture_right()

    # --- the picture ---

    def quality(self) -> tuple[Config, Encoder, bool]:
        """The settings to encode with; True if they are lower than configured."""
        levels = quality.levels(self.config, self.encoder)
        level = max(0, min(self._level, len(levels) - 1))
        return *levels[level], level > 0

    def _set_level(self, level: int) -> str:
        self._level = level
        self.db.set_state(self.id, "quality", level)
        config, encoder, _ = self.quality()
        fast = " with less compression" if encoder is not self.encoder else ""
        return f"{config.video.width}x{config.video.height}{fast}"

    def _lower_quality(self) -> bool:
        if self._level + 1 >= len(quality.levels(self.config, self.encoder)):
            return False
        now = time.monotonic()
        failed = now - self._raised_at < 3600
        self._retry_wait = min(self._retry_wait * 2, QUALITY_RETRY_MAX) if failed else QUALITY_RETRY
        self._retry_at = now + self._retry_wait
        self._report(f"The computer cannot keep up: lowering the picture to {self._set_level(self._level + 1)}")
        return True

    def _raise_quality(self) -> None:
        self._raised_at = time.monotonic()
        self._retry_at = self._raised_at + self._retry_wait
        self._report(f"Trying a better picture again: {self._set_level(self._level - 1)}", logging.INFO)

    def _picture_settings(self) -> tuple:
        return repr(self.config.logo), repr(self.config.banner)

    def _keep_picture_right(self) -> None:
        """The logo and the banner are part of the picture FFmpeg is already making: if
        they are no longer right, it is started again at the same place."""
        if self._announced is None or self.head is None:
            return
        item, announced = self._announced
        times = window(self.config, item)
        following = self.schedule.upcoming(item.start, 1)
        wrong = bool(times and following) and self.head < item.start + times[1] and (
            following[0].episode.id != announced)
        if (wrong or self._drawn != self._picture_settings()) and item.end - self.head > 5:
            self._interrupt("restart")

    def _interrupt(self, reason: str) -> None:
        if self._reason != "skip":
            self._reason = reason
        self._interruption.set()

    def _interrupted(self) -> str:
        """Why the episode on air was interrupted, if it was; ready for the next time."""
        reason, self._reason = self._reason, ""
        self._interruption.clear()
        return reason

    def _report(self, text: str, level: int = logging.WARNING) -> None:
        log.log(level, "%s: %s", self.id, text)
        self.journal.add(text, level >= logging.WARNING)

    # --- viewers ---

    @property
    def viewer_count(self) -> int:
        return len(self.viewers) + len(self._hls_viewers)

    async def watch(self, viewer: Viewer) -> AsyncIterator[bytes]:
        """The endless MPEG-TS stream for one viewer; starts FFmpeg if needed."""
        self.viewers.add(viewer)
        log.info("%s: %s started watching (viewers: %d)", self.id, viewer.address, self.viewer_count)
        self._somebody_watches()
        gone = asyncio.create_task(viewer.gone.wait())
        try:
            viewer.position = await _unless(gone, self.ring.wait_entry(self.clock))
            while viewer.position is not None:
                result = await _unless(gone, self.ring.read(viewer.position))
                if result is None:
                    break
                data, viewer.position = result
                yield data
        except Lagging:
            viewer.reason = "too slow"
        finally:
            gone.cancel()
            self.viewers.discard(viewer)
            self._note_viewers()
            log.info("%s: %s stopped watching, %s (viewers: %d)",
                     self.id, viewer.address, viewer.reason, self.viewer_count)

    def new_token(self) -> str:
        return secrets.token_urlsafe(9)

    def hls_open(self, token: str) -> bool:
        """An HLS playlist was requested. False if this viewer was already given up
        on: a paused player keeps refreshing playlists and must not count for ever."""
        if token in self._hls_expired:
            return False
        if token not in self._hls_viewers:
            if len(self._hls_viewers) >= MAX_HLS_VIEWERS:    # invented by somebody; real ones come back
                del self._hls_viewers[min(self._hls_viewers, key=self._hls_viewers.__getitem__)]
            self._hls_viewers[token] = time.monotonic()
            log.info("%s: an HLS viewer started watching (viewers: %d)", self.id, self.viewer_count)
        self._somebody_watches()
        return True

    async def hls_ready(self, token: str, timeout: float) -> bool:
        """Wait for the first segments; that time is not held against the viewer."""
        started = time.monotonic()
        waiting = asyncio.create_task(self.hls.wait_ready(3, timeout))
        try:
            while not (await asyncio.wait([waiting], timeout=1))[0]:
                self.hls_segment(token)
        finally:
            waiting.cancel()
        if time.monotonic() - started > 0.5:
            self.hls_segment(token)
        return waiting.result()

    def hls_segment(self, token: str) -> None:
        if token in self._hls_viewers:
            self._hls_viewers[token] = time.monotonic()

    def _somebody_watches(self) -> None:
        self._note_viewers()
        if self._task is None and not self._closing and not self._stopping:
            self._resume()
            self.state = "starting"
            self._task = asyncio.create_task(self._produce())
            self._watcher = asyncio.create_task(self._watch_viewers())

    def _note_viewers(self) -> None:
        self._last_viewer, self._last_viewer_wall = time.monotonic(), self.clock()

    async def _watch_viewers(self) -> None:
        """Runs only together with FFmpeg: ends it when nobody has watched for a while."""
        heartbeat = 0.0
        while True:
            await asyncio.sleep(0.25)
            now = time.monotonic()
            for viewer in list(self.viewers):
                if viewer.position is not None and viewer.position < self.ring.first:
                    viewer.reason = "too slow"
                    viewer.gone.set()
            for token, seen in list(self._hls_viewers.items()):
                if now - seen > HLS_TIMEOUT:
                    del self._hls_viewers[token]
                    self._hls_expired[token] = None
                    while len(self._hls_expired) > 1000:
                        self._hls_expired.popitem(last=False)
                    log.info("%s: an HLS viewer left (viewers: %d)", self.id, self.viewer_count)
            if self.viewer_count:
                self._note_viewers()
            if self.pausing and now - heartbeat > HEARTBEAT:
                heartbeat = now
                self.db.set_state(self.id, "watched_until", self._last_viewer_wall)
            if not self.viewer_count and now - self._last_viewer >= self.config.channel.idle_timeout:
                log.info("%s: nobody is watching, stopping FFmpeg", self.id)
                self._watcher = None                 # do not cancel ourselves
                await self._stop()
                return

    # --- start and stop ---

    def _resume(self) -> None:
        """Leave the frozen state: everything from that moment on moves to now."""
        if not self.pausing:
            return
        frozen = self.db.get_state(self.id, "paused_at")
        if frozen is not None:
            self.schedule.shift(frozen, self.clock() - frozen)
            self.db.set_state(self.id, "paused_at", None)

    async def _stop(self) -> None:
        task, self._task = self._task, None
        watcher, self._watcher = self._watcher, None
        if watcher:
            watcher.cancel()
        if task is None:
            return
        if self.pausing:
            self.db.set_state(self.id, "paused_at", self._last_viewer_wall)
            self.db.set_state(self.id, "watched_until", None)
        self.state, self.head, self.on_air, self._announced = "stopping", None, None, None
        self._stopping = True
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        self.ring.clear()
        self.hls.reset()
        self._stopping, self.state = False, "stopped"
        # Somebody who arrived during those moments still waits for a picture.
        if self.viewer_count:
            self._somebody_watches()

    async def close(self) -> None:
        self._closing = True
        for viewer in self.viewers:
            viewer.reason = "server is stopping"
            viewer.gone.set()
        if self.viewer_count:
            self._note_viewers()
        await self._stop()
        await self.preparer.close()

    def skip(self) -> bool:
        """Go on with the next episode. False if a change is already under way."""
        if self._task is None or self.head is None or self.on_air is None:
            moment = self.present()
            item = self.schedule.at(moment)
            if item is None:
                return False
            self.schedule.cut(item, moment, moment)
            return True
        visible = self.schedule.at(self.clock())
        if self._reason == "skip" or visible is None or visible.id != self.on_air.id:
            return False
        self._interrupt("skip")
        return True

    # --- production ---

    async def _produce(self) -> None:
        failures, failed_item = 0, None
        self.head = self.clock()
        self._interrupted()
        while True:
            try:
                now = self.clock()
                if self.head < now - MAX_LAG:
                    self._report("Behind the schedule, jumping to the present")
                    self.head = now
                elif self.head > now + self.config.ffmpeg.buffer_seconds + MAX_LAG:
                    self._report("The computer's clock was set back, following it")
                    self.head = now
                item = self.schedule.at(self.head)
                if item is None and not self.library.scanning:   # never plan with half a library
                    self.schedule.refresh(self.head)     # also closes a gap left by a wrong clock
                    item = self.schedule.at(self.head)
                if item is None:
                    self.state = "nothing to air"
                    await asyncio.sleep(0.2 if self.library.scanning else 2)
                    # The first schedule begins after the scan, so later than this moment.
                    self.head = self.clock()
                    continue
                source = self.library.path_of(item.episode.path)
                if not await asyncio.to_thread(long_path(source).is_file):
                    if not await asyncio.to_thread(self.library.available):
                        self.state = "media folder unavailable"
                        self._report("The media folder is not available", logging.ERROR)
                        await asyncio.sleep(5)
                        continue
                    log.warning("%s: %s is gone, moving on", self.id, item.episode.path)
                    self.journal.add(f"{_name(item.episode)} is gone, moving on", warning=True)
                    await self.library.mark_missing(item.episode)
                    self.schedule.cut(item, self.head, self.head)
                    self.schedule.refresh(self.head)
                    continue

                problem = await self._air(item)
                reason = self._interrupted()
                if reason == "restart":
                    continue
                if reason == "skip":
                    log.info("%s: skipping the rest of %s", self.id, item.episode.path)
                    self.schedule.cut(item, self.head, self.head)
                    problem = None
                if problem is None:
                    failures = 0
                    self.schedule.extend(self.head)
                    continue
                failures = failures + 1 if failed_item == item.id else 1
                failed_item = item.id
                log.error("%s: FFmpeg failed on %s (%d/%d): %s",
                          self.id, item.episode.path, failures, MAX_FAILURES, problem)
                if failures == MAX_FAILURES - 1 and self.encoder.kind != "cpu":
                    # Perhaps it is not the file: graphics drivers can stop working at any time.
                    self.encoder = await choose_encoder(self.tools, self.config.video)
                    self._level = 0
                    self._report(f"FFmpeg failed repeatedly; the encoder is now {self.encoder.codec}")
                if failures >= MAX_FAILURES:
                    log.error("%s: giving up on %s", self.id, item.episode.path)
                    self.journal.add(f"{_name(item.episode)} cannot be aired, moving on", warning=True)
                    self.schedule.cut(item, self.head, self.head)
                await asyncio.sleep(0.5 * failures)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("%s: unexpected error, trying again", self.id)
                await asyncio.sleep(2)

    async def _air(self, item: Item) -> str | None:
        """Send (the rest of) one episode; returns what went wrong, if anything."""
        start = self.head
        position = max(0.0, round((start - item.start) * self.config.video.fps) / self.config.video.fps)
        remaining = item.duration - position
        if remaining < 1.5 / self.config.video.fps:
            self.head = item.end + 0.001
            return None
        if self._reason == "restart":                    # everything is read afresh below anyway
            self._interrupted()
        if self._level and not position and time.monotonic() >= self._retry_at:
            self._raise_quality()
        config, encoder, _ = self.quality()
        episode = item.episode
        preparation = self.preparer.start(episode)
        following = self.schedule.upcoming(item.start, 2)
        for later in following:
            self.preparer.start(later.episode)
        self._drawn = self._picture_settings()
        self._announced = (item, following[0].episode.id) if following else None
        burn = await self._burn(episode, position, preparation)
        logo = await asyncio.to_thread(self.logo.overlay, config.video)
        banner = await asyncio.to_thread(
            self.banner.overlay, item, following[0].episode, position, config) if following else None
        burst = self.config.ffmpeg.buffer_seconds + self.clock() - start
        args = command.build(
            config, self.tools, encoder, self.library.path_of(episode.path), episode.media,
            position, remaining, burst, logo, burn, banner,
        )
        log.info("%s: %s from %.1f s", self.id, episode.path, position)
        self.on_air = item
        process = await spawn(
            args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        self.process = process
        self.starts += 1
        errors: deque[str] = deque(maxlen=5)
        reader = asyncio.create_task(_read_errors(process.stderr, errors))
        interrupted = asyncio.create_task(self._interruption.wait())
        self.hls.expect(encoder.args(config.video) + [config.video.width, config.video.height])
        run = self.splicer.begin(position, start)
        pace: quality.Pace | None = quality.Pace(config.ffmpeg.buffer_seconds)
        problem = None
        try:
            attached = False
            while True:
                if not attached and preparation.done():
                    self.splicer.attach(preparation.result())
                    attached = True
                try:
                    async with asyncio.timeout(STALL_TIMEOUT):
                        data = await _unless(interrupted, process.stdout.read(65536))
                except TimeoutError:
                    problem = f"no output for {STALL_TIMEOUT} s"
                    break
                if not data:
                    break
                self.splicer.feed(data)
                if run.frames:
                    self.state = "running"
                    self.head = self._wall_after(run)
                    if pace and pace.too_slow(time.monotonic(), self.head - self.clock()):
                        pace = None
                        if self._lower_quality():
                            self._interrupt("restart")
                        else:
                            self._report("The computer cannot keep up, and the picture cannot be lowered further")
        finally:
            interrupted.cancel()
            self.splicer.end()
            await asyncio.shield(terminate(
                process, 0.5 if self._reason or problem else 2, (process.stdout,)))
            self.process = None
            await asyncio.gather(reader, return_exceptions=True)
        if run.frames:
            self.head = self._wall_after(run)
        if self._reason or problem:
            return problem
        missing = item.end - self.head
        details = "; ".join(errors) or "no message"
        if process.returncode and missing > 0.5:
            return f"exit code {process.returncode}: {details}"
        if missing > 2:
            return f"the file ended {missing:.0f} s too early: {details}"
        self.head = item.end
        return None

    def _wall_after(self, run: Run) -> float:
        return run.wall + (run.last_pts - run.base + self.splicer.frame) / ts.CLOCK

    async def _burn(self, episode: Episode, position: float, preparation: asyncio.Task) -> command.Burn | None:
        language = self.config.subtitles.burn
        if language == "none":
            return None
        source = prepare.select(episode.media, language, self.config.subtitles.untagged_language)
        if source is None:
            return None
        if source["kind"] == "image":
            return command.Burn(track=source["position"])
        # Drawing into the picture needs the text before the picture: wait, but not for ever.
        await asyncio.wait([preparation], timeout=STALL_TIMEOUT)
        track = preparation.result().get(language) if preparation.done() else None
        if track is None or track.sup_file is None:
            log.warning("%s: the subtitles of %s are not ready, airing without", self.id, episode.path)
            return None

        def trim() -> command.Burn:
            target = self.config.data_dir / "cache" / f"burn-{self.id}.sup"
            clear = render.clear_screen(self.config.video.width, self.config.video.height)
            target.write_bytes(prepare.trim_sup(track.sup_file.read_bytes(), position, clear))
            return command.Burn(file=target, size=(self.config.video.width, self.config.video.height))

        return await asyncio.to_thread(trim)

    # --- called by the splicer ---

    def data(self, packets: bytes, key: bool, wall: float) -> None:
        self.ring.append(Chunk(packets, key, wall))

    def video(self, packets: bytes, pts: int | None, key: bool, run: Run) -> None:
        self.hls.video(packets, pts, key, run)

    def audio(self, index: int, pts: int, frame: bytes) -> None:
        self.hls.audio(index, pts, frame)


def _name(episode: Episode) -> str:
    return " ".join(part for part in (episode.series, number_text(episode)) if part)


async def _unless(stop: asyncio.Task, work):
    """Await ``work``, or return None as soon as ``stop`` finishes."""
    task = asyncio.ensure_future(work)
    try:
        await asyncio.wait([stop, task], return_when=asyncio.FIRST_COMPLETED)
        return task.result() if task.done() else None
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def _read_errors(stream: asyncio.StreamReader, last: deque[str]) -> None:
    while chunk := await stream.read(4096):
        for line in chunk.decode("utf-8", "replace").replace("\r", "\n").split("\n"):
            if line.strip():
                last.append(line.strip()[:300])
                log.debug("ffmpeg: %s", line.strip())
