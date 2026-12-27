"""Everything that lives as long as the server: library, schedules, channels."""

from __future__ import annotations

import asyncio
import logging

from .config import Config
from .db import Database
from .ffmpeg import Encoder, Tools, choose_encoder, discover
from .library import Library
from .stream.channel import Channel

log = logging.getLogger(__name__)

UPKEEP_SECONDS = 600
MEDIA_CHECK_SECONDS = 15


class Station:
    """Holds a dictionary of channels. One is created today; the rest of the code
    (URLs, playlist, guide, status) already works with any number of them."""

    def __init__(self, config: Config, tools: Tools, encoder: Encoder):
        self.config, self.tools, self.encoder = config, tools, encoder
        self.db = Database(config.database)
        self.library = Library(config, self.db, tools)
        channel = Channel(config, self.db, tools, encoder, self.library)
        self.channels: dict[str, Channel] = {channel.id: channel}
        self._tasks: list[asyncio.Task] = []
        self._closed = False
        self._scan: asyncio.Task | None = None

    @staticmethod
    async def check(config: Config) -> tuple[Tools, Encoder]:
        """Find FFmpeg and an encoder that really works."""
        tools = await discover(config)
        log.info("FFmpeg %s", tools.version)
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

    def rescan(self) -> asyncio.Task:
        """Start a scan, unless one is already running."""
        if self._scan is None or self._scan.done():
            self._scan = asyncio.create_task(self._scan_once())
        return self._scan

    async def _scan_once(self) -> None:
        try:
            await self.library.scan()
            for channel in self.channels.values():
                channel.refresh()
        except OSError as exc:
            log.error("The media folder cannot be read: %s", exc)
        except Exception:
            log.exception("The library scan failed")

    async def _scan_regularly(self) -> None:
        minutes = self.config.library.rescan_minutes
        while True:
            await asyncio.shield(self.rescan())
            if not await asyncio.to_thread(self.library.available):
                log.warning("The media folder is missing or empty; waiting for it")
                while not await asyncio.to_thread(self.library.available):
                    await asyncio.sleep(MEDIA_CHECK_SECONDS)
                log.info("The media folder is back")
            elif minutes:
                await asyncio.sleep(minutes * 60)
            else:
                return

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

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        tasks = [t for t in (*self._tasks, self._scan) if t is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks, self._scan = [], None
        for channel in self.channels.values():
            await channel.close()
        self.db.close()
