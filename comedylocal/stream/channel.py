"""A channel: its viewers, and the FFmpeg process that exists only for them."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from typing import Callable

from ..banner import Banner, windows
from ..config import Config
from ..db import Database
from ..ffmpeg import Encoder, Tools, candidates, choose_encoder, spawn, terminate
from ..ident import Ident
from ..journal import Journal
from ..library import Library, ends_before, long_path
from ..logo import Logo
from ..schedule import Episode, Item, Schedule, number_text
from ..subtitles import prepare, render
from . import command, quality, still, ts
from .eit import Guide
from .live import Live, unless
from .splicer import Run

log = logging.getLogger(__name__)

MAX_LAG = 10               # when the computer cannot keep up, jump instead of drifting away
FIRST_LOOK = 4                  # seconds without a picture after which we look for the end of the file
STALL_TIMEOUT = 20
MAX_FAILURES = 3
HEARTBEAT = 10
QUALITY_RETRY = 30 * 60    # after lowering the quality; doubled each time the retry fails
QUALITY_RETRY_MAX = 24 * 3600


class Channel(Live):
    def __init__(
        self, config: Config, db: Database, tools: Tools, encoder: Encoder, library: Library,
        clock: Callable[[], float] = time.time, journal: Journal | None = None,
    ):
        self.config, self.db, self.tools, self.encoder = config, db, tools, encoder
        self.library, self.journal = library, journal or Journal()
        subtitles = config.subtitles
        ordered = sorted(subtitles.languages, key=lambda code: code != subtitles.default)
        layout = ts.Layout(config.channel.name, tuple(config.audio.languages), tuple(ordered), guide=True)
        super().__init__(config.channel.id, config.channel.name, layout, config.video.fps,
                         config.ffmpeg.buffer_seconds, config.channel.idle_timeout, clock)
        self.schedule = Schedule(config, db, self.id)
        self.schedule.delay = self.delay
        self.preparer = prepare.Preparer(config, tools)
        self.logo, self.banner = Logo(config), Banner(config)
        self.ident = Ident(config, tools)
        self.splicer.guide = Guide(self.schedule, config.audio.languages[0]).packets

        self.starts = 0                                      # FFmpeg processes started so far
        self.process: asyncio.subprocess.Process | None = None
        self.on_air: Item | None = None
        self.off_air = False                                 # the logo of the hours without programme is sent
        self._ends = 0.0                                     # where the FFmpeg process on air will stop
        self._stills: dict[tuple, bytes] = {}                # encoded pictures of the logo
        self.head: float | None = None                       # schedule time produced so far
        self._interruption = asyncio.Event()                 # ends the FFmpeg process on air...
        self._reason = ""                                    # ...to "skip" the episode or to "restart" it here
        self._drawn: tuple | None = None                     # settings visible in the picture on air
        self._announced: tuple[Item, int] | None = None      # on air, and the episode its banner names
        self._level = min(int(db.get_state(self.id, "quality", 0)), len(quality.levels(config, encoder)) - 1)
        self._raised_at, self._retry_wait = float("-inf"), QUALITY_RETRY
        self._retry_at = time.monotonic() + QUALITY_RETRY
        self._heartbeat = 0.0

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

    def guide_until(self) -> float:
        """The guide ends with the programme that is on at this moment of the schedule."""
        return self.present() + self.config.schedule.hours_ahead * 3600

    def delay(self) -> float:
        """How much later than stored the frozen programme would air if resumed now."""
        paused = self.paused_at
        return 0 if paused is None else self.clock() - paused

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

    async def load_ident(self) -> None:
        """The schedule follows at its next refresh."""
        await self.ident.load()
        self.schedule.ident_seconds = self.ident.seconds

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

    def reset_show(self, series: str) -> None:
        self.schedule.reset_show(series, self.settled_until())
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
        they are no longer right, it is started again at the same place. The same if the
        hours without programme now begin before the end of what it makes."""
        if self.process is not None and self.head is not None and self.head < self._ends - 0.1:
            item = self.schedule.at(self.head)
            if item is None or self.on_air is None or item.id != self.on_air.id or item.end < self._ends - 0.1:
                self._interrupt("restart")
                return
        if self._announced is None or self.head is None:
            return
        item, announced = self._announced
        times = windows(self.config, item)
        following = self.schedule.upcoming(item.start, 1)
        wrong = bool(times and following) and self.head < item.start + item.lead + times[-1][1] and (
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

    # --- start and stop ---

    def _starting(self) -> None:
        """Leave the frozen state: everything from that moment on moves to now."""
        if not self.pausing:
            return
        frozen = self.db.get_state(self.id, "paused_at")
        if frozen is not None:
            self.head = self.clock()                         # go on from here, however long the disk takes
            self.schedule.shift(frozen, self.head - frozen)
            self.db.set_state(self.id, "paused_at", None)
            if not self.library.scanning:                    # otherwise it is done after the scan
                self.schedule.extend(self.clock())           # perhaps it is prime time now, or no longer

    def _still_watched(self, now: float) -> None:
        if self.pausing and now - self._heartbeat > HEARTBEAT:
            self._heartbeat = now
            self.db.set_state(self.id, "watched_until", self._last_viewer_wall)

    def _ending(self) -> None:
        if self.pausing:
            self.db.set_state(self.id, "paused_at", self._last_viewer_wall)
            self.db.set_state(self.id, "watched_until", None)
        self.head, self.on_air, self._announced = None, None, None
        self.off_air = False
        self._stills.clear()

    async def close(self) -> None:
        await super().close()
        await self.preparer.close()

    def skip(self) -> bool:
        """Go on with the next episode. False if a change is already under way, or if there
        is no programme at this hour."""
        if self._task is None or self.head is None or self.on_air is None:
            moment = self.present()
            item = self.schedule.at(moment)
            if item is None or item.off_air:
                return False
            self.schedule.cut(item, moment, moment)
            return True
        visible = self.schedule.at(self.clock())
        if self._reason == "skip" or visible is None or visible.off_air or visible.id != self.on_air.id:
            return False
        self._interrupt("skip")
        return True

    # --- production ---

    async def _produce(self) -> None:
        failures, failed_item = 0, None
        if self.head is None:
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
                self.off_air = item.off_air
                if item.off_air:
                    await self._air_logo(item)
                    self._interrupted()                  # everything is read afresh all the time
                    if self.head >= item.end:
                        self.schedule.extend(self.head)
                    continue
                source = await asyncio.to_thread(self.library.path_of, item.episode.path)
                if not await asyncio.to_thread(long_path(source).is_file):
                    if not await asyncio.to_thread(self.library.available):
                        self.state = "media folders unavailable"
                        self._report("The media folders are not available", logging.ERROR)
                        await asyncio.sleep(5)
                        continue
                    log.warning("%s: %s is gone, moving on", self.id, item.episode.path)
                    self.journal.add(f"{_name(item.episode)} is gone, moving on", warning=True)
                    await self.library.mark_missing(item.episode)
                    self.schedule.cut(item, self.head, self.head)
                    self.schedule.refresh(self.head)
                    continue

                ident = self.head - item.start < item.lead - 0.5 / self.config.video.fps
                problem = await self._air(item, source, ident)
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
                if ident:
                    log.warning("%s: the ident cannot be played, moving on: %s", self.id, problem)
                    self.schedule.end_ident(item, self.head)
                    continue
                failures = failures + 1 if failed_item == item.id else 1
                failed_item = item.id
                log.error("%s: FFmpeg failed on %s (%d/%d): %s",
                          self.id, item.episode.path, failures, MAX_FAILURES, problem)
                if command.hardware_decoded(self.tools, item.episode.media):
                    self.tools.hevc_hardware = ()        # it can stop working, like any driver
                    self._report("H.265 files are decoded by the processor from now on")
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

    async def _air_logo(self, item: Item) -> None:
        """Send the next two seconds of the hours without programme."""
        frame = 1 / self.config.video.fps
        frames = min(round((item.end - self.head) / frame), round(still.SECONDS / frame))
        if frames < 1:
            self.head = item.end + 0.001
            return
        self.on_air, self._announced = item, None
        config, encoder, _ = self.quality()
        clip, encoder = await self._still(config, encoder, frames)
        self.hls.expect(encoder.args(config.video) + [config.video.width, config.video.height])
        self.splicer.begin(0, self.head)
        self.splicer.feed(clip)
        self.splicer.end()
        self.state = "running"
        self.head += frames * frame
        if abs(item.end - self.head) < frame:
            self.head = item.end
        ahead = self.head - self.clock() - self.config.ffmpeg.buffer_seconds
        await asyncio.sleep(max(0, min(ahead, still.SECONDS)))

    async def _still(self, config: Config, encoder: Encoder, frames: int) -> tuple[bytes, Encoder]:
        """The logo as a piece of the stream, encoded like the episodes, and the encoder that could do it."""
        video, key = config.video, (*self.logo.version(), repr(config.video), repr(encoder), frames)
        spare = candidates("cpu", video)[0]
        if key in self._stills:
            return self._stills[key], encoder
        if ("spare", *key) in self._stills:
            return self._stills["spare", *key], spare
        picture = await asyncio.to_thread(self.logo.screen, video, self.name)
        tracks, kbps = len(self.config.audio.languages), self.config.audio.bitrate_kbps
        while len(self._stills) >= 4:
            del self._stills[next(iter(self._stills))]
        try:
            self._stills[key] = clip = await still.encode(self.tools, video, encoder, picture, frames, tracks, kbps)
            return clip, encoder
        except RuntimeError as exc:
            if encoder.kind == "cpu":
                raise
            log.warning("%s: %s cannot encode the logo, the processor does it: %s", self.id, encoder.codec, exc)
        self._stills["spare", *key] = clip = await still.encode(self.tools, video, spare, picture, frames, tracks, kbps)
        return clip, spare

    async def _air(self, item: Item, source: Path, ident: bool) -> str | None:
        """Send (the rest of) one episode, or of the ident before it; returns what went wrong, if anything."""
        start = self.head
        position = max(0.0, round((start - item.start) * self.config.video.fps) / self.config.video.fps)
        end, remaining = item.end, item.duration - position
        if ident:
            end, remaining = item.start + item.lead, item.lead - position
        elif item.lead:
            position = max(0.0, position - item.lead)
        if remaining < 1.5 / self.config.video.fps:
            self.head = end + 0.001
            return None
        if self._reason == "restart":                    # everything is read afresh below anyway
            self._interrupted()
        if self._level and not position and time.monotonic() >= self._retry_at:
            self._raise_quality()
        config, encoder, _ = self.quality()
        episode, media, name = item.episode, item.episode.media, item.episode.path
        if ident:
            await self.load_ident()                      # it may have been replaced
            if not self.ident.seconds:
                return "no usable file"
            if abs(self.ident.seconds - item.lead) > 0.5 / self.config.video.fps:
                # Another clip than the one the programme was made for: it is still played in full.
                self.schedule.set_lead(item, self.ident.seconds)
                self.schedule.refresh(start)
                return None
            source, media, name = self.ident.path, self.ident.media, "ident"
        preparation = self.preparer.start(episode)
        following = self.schedule.upcoming(item.start, 2)
        for later in following:
            if not later.off_air:
                self.preparer.start(later.episode)
        self._drawn = self._picture_settings()
        self._announced = (item, following[0].episode.id) if following and not ident else None
        burn = logo = banner = None
        if not ident:                                    # the ident is shown as it is
            burn = await self._burn(episode, position, preparation)
            logo = await asyncio.to_thread(self.logo.overlay, config.video)
            if following and not following[0].off_air:
                banner = await asyncio.to_thread(
                    self.banner.overlay, item, following[0].episode, position, config, logo)
        burst = self.config.ffmpeg.buffer_seconds + self.clock() - start
        args = command.build(
            config, self.tools, encoder, source, media,
            position, remaining, burst, logo, burn, banner,
        )
        log.info("%s: %s from %.1f s", self.id, name, position)
        self.on_air, self._ends = item, end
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
        problem, short, patience = None, False, FIRST_LOOK if position and not ident else STALL_TIMEOUT
        try:
            attached = ident                             # which has no subtitles
            while True:
                if not attached and preparation.done():
                    self.splicer.attach(preparation.result())
                    attached = True
                try:
                    async with asyncio.timeout(patience):
                        data = await unless(interrupted, process.stdout.read(65536))
                except TimeoutError:
                    if patience < STALL_TIMEOUT:         # slow, or is there nothing to come?
                        patience = STALL_TIMEOUT
                        if not run.frames and await ends_before(self.tools, source, position):
                            short = True
                            break
                        continue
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
        missing = end - self.head
        reached = position + self.head - start
        if missing > 2 and not ident and (
                short or run.frames and await ends_before(self.tools, source, reached + 1)):
            log.warning("%s: %s is incomplete, it ends %.0f s too early; moving on", self.id, name, missing)
            self.journal.add(f"{_name(episode)} is an incomplete file, moving on", warning=True)
            if run.frames:
                self.library.shorten(episode, reached)
            self.schedule.cut(item, self.head, self.head)
            self.schedule.refresh(self.head)
            return None
        details = "; ".join(errors) or "no message"
        if process.returncode and missing > 0.5:
            return f"exit code {process.returncode}: {details}"
        if missing > 2:
            return f"the file ended {missing:.0f} s too early: {details}"
        self.head = end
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

def _name(episode: Episode) -> str:
    return " ".join(part for part in (episode.show, number_text(episode)) if part)


async def _read_errors(stream: asyncio.StreamReader, last: deque[str]) -> None:
    while chunk := await stream.read(4096):
        for line in chunk.decode("utf-8", "replace").replace("\r", "\n").split("\n"):
            if line.strip():
                last.append(line.strip()[:300])
                log.debug("ffmpeg: %s", line.strip())
