"""The "Up next" banner shown for a moment towards the end of every episode."""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .config import Config
from .schedule import Episode, Item, number_text
from .stream.command import Overlay
from .subtitles.render import BUNDLED_FONT

log = logging.getLogger(__name__)
_LABEL, _TEXT, _BACKGROUND = (255, 194, 71, 255), (255, 255, 255, 255), (16, 15, 12, 205)


def window(config: Config, item: Item) -> tuple[float, float] | None:
    """When it is visible, in seconds from the beginning of the episode."""
    options = config.banner
    begin = item.duration - options.before_end
    # Not in something so short that it would come right after the previous one.
    if not options.enabled or begin < options.seconds:
        return None
    return begin, min(begin + options.seconds, item.duration)


class Banner:
    def __init__(self, config: Config):
        self.config = config
        self._warned = False

    def overlay(self, item: Item, following: Episode, position: float, config: Config) -> Overlay | None:
        """``position``: where in the episode the picture begins. None: nothing to show."""
        times = window(config, item)
        if times is None or times[1] - position < 1:
            return None
        try:
            overlay = self._prepare(following, config)
        except Exception as exc:                     # an unusable font: the channel goes on without it
            if not self._warned:
                log.warning("The \"up next\" banner cannot be drawn: %s", exc)
            self._warned = True
            return None
        return Overlay(*overlay, visible=(max(0.0, times[0] - position), times[1] - position))

    def _prepare(self, following: Episode, config: Config) -> tuple[Path, int, int]:
        video, font = config.video, config.subtitles.font
        show = following.series
        episode = "  ".join(part for part in (number_text(following), following.title) if part)
        material = [config.banner.text, show, episode, video.width, video.height, font]
        name = hashlib.sha256(json.dumps(material).encode()).hexdigest()[:16]
        folder = self.config.data_dir / "cache"
        target = folder / f"next-{name}.png"
        if not target.is_file():
            picture = draw(config.banner.text, show, episode, video.width, video.height,
                           config.resolve(font) if font else BUNDLED_FONT)
            folder.mkdir(parents=True, exist_ok=True)
            for old in folder.glob("next-*.png"):
                old.unlink(missing_ok=True)
            picture.save(target)
        with Image.open(target) as picture:
            width = picture.width
        # At the top, where it never covers subtitles, and away from the logo.
        margin = round(self.config.logo.margin * video.height / self.config.video.height)
        left = not (config.logo.enabled and config.logo.corner == "top-left")
        x = margin if left else video.width - width - margin
        return target, max(0, min(x, video.width - width)), margin


def draw(label: str, show: str, episode: str, width: int, height: int, font: Path) -> Image.Image:
    def sized(percent: float) -> ImageFont.FreeTypeFont:
        return ImageFont.truetype(str(font), max(9, round(height * percent / 100)))

    limit = width * 0.45
    rows = []
    for text, face, colour in (
        (label, sized(2.4), _LABEL), (show, sized(4), _TEXT), (episode, sized(2.8), _TEXT),
    ):
        text = " ".join(text.split())
        if text:
            rows.append((_fitted(text, face, limit), face, colour))
    pad = round(height * 0.022)
    heights = [round(face.size * 1.35) for _, face, _ in rows]
    size = (round(max(face.getlength(text) for text, face, _ in rows)) + 2 * pad, sum(heights) + 2 * pad)
    picture = Image.new("RGBA", size, (0, 0, 0, 0))
    canvas = ImageDraw.Draw(picture)
    canvas.rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=pad // 2, fill=_BACKGROUND)
    y = pad
    for (text, face, colour), row in zip(rows, heights):
        canvas.text((pad, y), text, font=face, fill=colour)
        y += row
    return picture


def _fitted(text: str, face: ImageFont.FreeTypeFont, limit: float) -> str:
    if face.getlength(text) <= limit:
        return text
    while text and face.getlength(text + "…") > limit:
        text = text[:-1].rstrip()
    return text + "…"
