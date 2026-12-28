"""The on-screen logo: resized, faded and cached, ready for FFmpeg's overlay."""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

from PIL import Image

from .config import Config, LogoConfig, VideoConfig
from .stream.command import Overlay

log = logging.getLogger(__name__)
DEFAULT = Path(__file__).parents[1] / "assets" / "logo.png"


class Logo:
    def __init__(self, config: Config):
        self.config = config
        self._warned: str | None = None

    def file(self) -> Path | None:
        """The original picture, for players' channel lists and the web page."""
        path = self._path()
        return path if path.is_file() else None

    def _path(self) -> Path:
        path = self.config.resolve(self.config.logo.file)
        if not path.exists() and self.config.logo.file == LogoConfig.file:
            return DEFAULT               # config.toml is kept outside the project folder
        return path

    def overlay(self, video: VideoConfig | None = None) -> Overlay | None:
        """None when the logo is off or unusable: the channel goes on without it.
        The file is looked at again on every episode, so it can be replaced any time.
        ``video``: the frame it is for, when that is not the configured one."""
        options = self.config.logo
        if not options.enabled or options.opacity == 0:
            return None
        path = self._path()
        try:
            overlay = self._prepare(path, video or self.config.video)
        except Exception as exc:  # Pillow raises many different errors on bad files
            reason = "file not found" if isinstance(exc, FileNotFoundError) else str(exc)
            if self._warned != reason:
                log.warning("The logo %s cannot be used, continuing without it: %s", path, reason)
            self._warned = reason
            return None
        self._warned = None
        return overlay

    def _prepare(self, path: Path, video: VideoConfig) -> Overlay:
        options = self.config.logo
        margin, side = (round(m * video.height / self.config.video.height)
                        for m in (options.margin, options.margin_side))
        info = path.stat()
        material = [str(path), info.st_size, info.st_mtime_ns, options.size_percent, options.opacity,
                    video.width, video.height]
        name = hashlib.sha256(json.dumps(material).encode()).hexdigest()[:16]
        folder = self.config.data_dir / "cache"
        target = folder / f"logo-{name}.png"
        if not target.is_file():
            with Image.open(path) as original:
                picture = original.convert("RGBA")
            width = max(2, round(video.width * options.size_percent / 100))
            height = max(2, round(width * picture.height / picture.width))
            if height > video.height // 2:
                width, height = max(2, width * (video.height // 2) // height), video.height // 2
            picture = picture.resize((width, height), Image.Resampling.LANCZOS)
            picture.putalpha(picture.getchannel("A").point(lambda a: round(a * options.opacity)))
            folder.mkdir(parents=True, exist_ok=True)
            for old in folder.glob("logo-*.png"):
                old.unlink(missing_ok=True)
            picture.save(target)
        with Image.open(target) as picture:
            width, height = picture.size
        vertical, horizontal = options.corner.split("-")
        x = side if horizontal == "left" else video.width - width - side
        y = margin if vertical == "top" else video.height - height - margin
        return Overlay(target, max(0, min(x, video.width - width)), max(0, min(y, video.height - height)))
