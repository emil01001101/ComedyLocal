"""The ident: a short clip of the channel itself, played in full between two episodes."""

from __future__ import annotations

import asyncio
import logging
import math
from pathlib import Path

from .config import Config, IdentConfig
from .ffmpeg import Tools
from .library import long_path, probe

log = logging.getLogger(__name__)
DEFAULT = Path(__file__).parents[1] / "assets" / "ident.mp4"


class Ident:
    def __init__(self, config: Config, tools: Tools):
        self.config, self.tools = config, tools
        self.path, self.media = DEFAULT, {}
        self.seconds: float | None = None            # None: not looked at yet; 0: off or unusable
        self._seen: tuple | None = None

    def _file(self) -> tuple[Path, tuple]:
        path = self.config.resolve(self.config.ident.file)
        if not path.exists() and self.config.ident.file == IdentConfig.file:
            path = DEFAULT                           # config.toml is kept outside the project folder
        info = long_path(path).stat()
        return path, (path, info.st_size, info.st_mtime_ns)

    async def load(self) -> None:
        """Look at the file, again only if it has changed. Without a usable one there is no ident."""
        if not self.config.ident.enabled:
            self.seconds = 0
            return
        try:
            path, seen = await asyncio.to_thread(self._file)
            if seen == self._seen:
                return
            duration, media = await probe(self.tools, path)
            fps = self.config.video.fps
            self.path, self.media, self.seconds = path, media, math.floor(duration * fps + 1e-6) / fps
            self._seen = seen
        except (OSError, ValueError, KeyError) as exc:
            if self.seconds != 0:
                log.warning("The ident %s cannot be used, continuing without it: %s", self.config.ident.file, exc)
            self.seconds, self._seen = 0, None
