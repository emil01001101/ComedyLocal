"""Everything that lives as long as the server: library, schedules, channels."""

from __future__ import annotations

import asyncio
import logging
import time

from . import hardware, power
from .config import Config
from .db import Database
from .ffmpeg import Encoder, Tools, choose_encoder, discover, check_hevc_decoder
from .guide_channel import GuideChannel
from .journal import Journal
from .library import Library, ScanResult
from .settings import Settings
from .stream.channel import Channel
from .stream.live import Live

log = logging.getLogger(__name__)

UPKEEP_SECONDS = 600
MEDIA_CHECK_SECONDS = 15
POWER_SECONDS = 20


class Station:
    """Holds a dictionary of channels. One is created today; the rest of the code
    (URLs, playlist, guide, status) already works with any number of them."""

    def __init__(self, config: Config, tools: Tools, encoder: Encoder):
        self.config, self.tools, self.encoder = config, tools, encoder
        self.db = Database(config.database)
        self.settings = Settings(config, self.db, config.channel.id)
        self.journal = Journal()
        self.started_at = time.time()
        self.library = Library(config, self.db, tools)
        channel = Channel(config, self.db, tools, encoder, self.library, journal=self.journal)
        self.channels: dict[str, Channel] = {channel.id: channel}
        self.guides: dict[str, GuideChannel] = {}
        if config.guide.channel:
            self.guides = {g.id: g for g in map(GuideChannel, self.channels.values())}
        self._tasks: list[asyncio.Task] = []
        self._closed = False
        self._scan: asyncio.Task | None = None

    @property
    def streams(self) -> dict[str, Live]:
        """Everything that can be watched."""
        return {**self.channels, **self.guides}

    @staticmethod
    async def check(config: Config) -> tuple[Tools, Encoder]:
        """Find FFmpeg and an encoder that really works."""
        tools = await discover(config)
        log.info("FFmpeg %s", tools.version)
        if hardware.raspberry_pi():
            log.info("%s: using settings that suit it", hardware.model())
            tools.hevc_hardware = await check_hevc_decoder(tools)
        return tools, await choose_encoder(tools, config.video)

    @classmethod
    async def create(cls, config: Config) -> "Station":
        return cls(config, *await cls.check(config))

    def start(self) -> None:
        # A known library is on air at once; the scan then runs in the background.
        for channel in self.channels.values():
            channel.prepare()
        self.rescan()
        self._tasks = [asyncio.create_task(self._scan_regularly()), asyncio.create_task(self._upkeep())]
        if power.AVAILABLE:
            self._tasks.append(asyncio.create_task(self._keep_awake()))

    def rescan(self) -> asyncio.Task:
        """Start a scan, unless one is already running."""
        if self._scan is None or self._scan.done():
            self._scan = asyncio.create_task(self._scan_once())
        return self._scan

    def change_settings(self, changes: object) -> None:
        """From the web page; raises ConfigError. Aired after the episodes already on their way."""
        self.settings.change(changes)
        for channel in self.channels.values():
            channel.settings_changed()

    async def _scan_once(self) -> None:
        before = self.library.last_result
        try:
            for channel in self.channels.values():
                known = channel.schedule.ident_seconds
                await channel.load_ident()
                if channel.schedule.ident_seconds != known:
                    channel.refresh()                # already now: a scan can take many minutes
            result = await self.library.scan()
            if before and result.total != before.total:
                difference = result.total - before.total
                self.journal.add(f"{abs(difference)} {'new' if difference > 0 else 'fewer'} episodes in the library")
            away, folders = len(result.away), len(self.config.media_dirs)
            if away != (len(before.away) if before else 0) and away < folders:    # all: _scan_regularly
                self.journal.add(
                    f"{away} of the {folders} media folders missing or empty" if away
                    else "All the media folders are available", warning=away > 0)
            for channel in self.channels.values():
                if self._new_folders(channel, result) or result.returned or result.regrouped:
                    channel.replan()                 # on air after the present block, not in a day
                else:
                    channel.refresh()
        except OSError as exc:
            log.error("The media folders cannot be read: %s", exc)
            self.journal.add("The media folders cannot be read", warning=True)
        except Exception:
            log.exception("The library scan failed")

    def _new_folders(self, channel: Channel, result: ScanResult) -> bool:
        """True the first time that something is found in a folder added to the settings."""
        folders = [str(folder) for folder in self.config.media_dirs]
        away = {str(folder) for folder in result.away}
        known = self.db.get_state(channel.id, "folders", [])
        seen = [folder for folder in folders if folder in known or folder not in away]
        if seen != known:
            self.db.set_state(channel.id, "folders", seen)
        return not set(seen) <= set(known)

    async def _scan_regularly(self) -> None:
        minutes = self.config.library.rescan_minutes
        while True:
            await asyncio.shield(self.rescan())
            if not await asyncio.to_thread(self.library.available):
                log.warning("The media folders are missing or empty; waiting for them")
                self.journal.add("The media folders are missing or empty; waiting for them", warning=True)
                while not await asyncio.to_thread(self.library.available):
                    await asyncio.sleep(MEDIA_CHECK_SECONDS)
                log.info("A media folder is back")
                self.journal.add("A media folder is back")
            elif minutes or self.config.library.watch_seconds:
                await self._wait_for_changes(minutes * 60)
            else:
                return

    async def _wait_for_changes(self, limit: float) -> None:
        """Return when the folders have changed and are quiet again, so that files still being
        copied are left alone; at the latest after ``limit`` seconds (0 = no limit)."""
        end = time.monotonic() + limit if limit else float("inf")
        pause = self.config.library.watch_seconds or float("inf")
        previous = self.library.scanned
        while True:
            left = end - time.monotonic()
            if pause >= left:
                await asyncio.sleep(max(0, left))
                return
            await asyncio.sleep(pause)
            started = time.monotonic()
            current = await asyncio.to_thread(self.library.look)
            if current != self.library.scanned and current == previous:
                log.info("The media folders have changed")
                return
            previous = current
            # A big library on a slow network share is not looked at all the time.
            pause = max(self.config.library.watch_seconds, 20 * (time.monotonic() - started))

    async def _upkeep(self) -> None:
        """Keep the guide filled even if nobody watches and nothing is rescanned."""
        while True:
            await asyncio.sleep(UPKEEP_SECONDS)
            if not self.library.scanning:
                try:
                    for channel in self.channels.values():
                        channel.refresh()
                except Exception:                    # e.g. a full disk; it may have room next time
                    log.exception("The schedule could not be updated")

    async def _keep_awake(self) -> None:
        when = self.config.server.keep_awake
        try:
            while True:
                watched = any(stream.viewer_count for stream in self.streams.values())
                power.stay_awake(when == "always" or (when == "viewers" and watched))
                await asyncio.sleep(POWER_SECONDS)
        finally:
            power.stay_awake(False)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        tasks = [t for t in (*self._tasks, self._scan) if t is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks, self._scan = [], None
        for stream in self.streams.values():
            await stream.close()
        self.db.close()
