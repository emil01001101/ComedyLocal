"""The on-screen logo: resized, faded and cached, ready for FFmpeg's overlay."""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .config import Config, LogoConfig, VideoConfig
from .stream.command import Overlay
from .subtitles.render import BUNDLED_FONT

log = logging.getLogger(__name__)
BACKGROUND, CREAM = (16, 21, 32), (247, 243, 235)      # the logo is made for this dark blue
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

    def screen(self, video: VideoConfig, name: str) -> Image.Image:
        """The whole picture for the hours without programme: the logo in the middle and nothing else.
        If there is no usable one, the ``name`` of the channel."""
        picture = Image.new("RGB", (video.width, video.height), BACKGROUND)
        middle = video.width // 2, video.height // 2
        try:
            with Image.open(self._path()) as original:
                logo = original.convert("RGBA")
            scale = min(video.width * 0.4 / logo.width, video.height * 0.45 / logo.height)
            logo = logo.resize((max(1, round(logo.width * scale)), max(1, round(logo.height * scale))),
                               Image.Resampling.LANCZOS)
            picture.paste(logo, (middle[0] - logo.width // 2, middle[1] - logo.height // 2), logo)
        except Exception as exc:                         # Pillow raises many different errors on bad files
            log.warning("The logo cannot be shown, using the name of the channel: %s", exc)
            font = ImageFont.truetype(str(BUNDLED_FONT), max(9, video.height // 12))
            ImageDraw.Draw(picture).text(middle, name, font=font, fill=CREAM, anchor="mm")
        return picture

    def version(self) -> tuple:
        """Another value when the file is another one."""
        path = self._path()
        try:
            info = path.stat()
            return str(path), info.st_size, info.st_mtime_ns
        except OSError:
            return str(path), 0, 0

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
