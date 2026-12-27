"""The "Up next" banner: shown for a moment a quarter of an hour into every episode, next to the logo."""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .config import Config
from .schedule import Episode, Item
from .stream.command import Overlay
from .subtitles.render import BUNDLED_FONT

log = logging.getLogger(__name__)
_LABEL, _TEXT, _BACKGROUND = (255, 194, 71, 255), (255, 255, 255, 255), (16, 15, 12, 205)
_SIZES = 2.0, 3.2, 2.3     # of the label, the show and the episode: percentages of the picture height


def windows(config: Config, item: Item) -> list[tuple[float, float]]:
    """When it is visible, in seconds from the beginning of the episode."""
    options = config.banner
    length = item.duration - item.lead
    latest = length - options.seconds
    if not options.enabled or latest < 0:
        return []
    begins = []
    if options.every_minutes:
        # Counted from the beginning of the episode, so never right after it has begun.
        step = moment = options.every_minutes * 60
        while moment < length:
            begins.append(moment)
            moment += step
    if options.before_end:
        begins.append(max(0.0, length - options.before_end))
    # Never cut short by the end of the episode: rather a few seconds early.
    return [(begin, begin + options.seconds) for begin in sorted({min(b, latest) for b in begins})]


class Banner:
    def __init__(self, config: Config):
        self.config = config
        self._warned = False

    def overlay(self, item: Item, following: Episode, position: float, config: Config,
                logo: Overlay | None = None) -> Overlay | None:
        """``position``: where in the episode the picture begins. None: nothing to show."""
        times = [(max(0.0, begin - position), end - position)
                 for begin, end in windows(config, item) if end - position >= 1]
        if not times:
            return None
        try:
            overlay = self._prepare(following, config, logo)
        except Exception as exc:                     # an unusable font: the channel goes on without it
            if not self._warned:
                log.warning("The \"up next\" banner cannot be drawn: %s", exc)
            self._warned = True
            return None
        return Overlay(*overlay, visible=tuple(times))

    def _prepare(self, following: Episode, config: Config, logo: Overlay | None) -> tuple[Path, int, int]:
        video, font = config.video, config.subtitles.font
        show = following.show
        episode = following.text
        material = [config.banner.text, show, episode, video.width, video.height, font, _SIZES]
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
        # At the top, where it never covers subtitles, and right beside the logo if that is there too.
        margin = round(self.config.logo.margin * video.height / self.config.video.height)
        vertical, side = self.config.logo.corner.split("-")
        taken = margin
        if logo is not None and vertical == "top":
            with Image.open(logo.file) as picture:
                taken += picture.width + round(video.height * 0.015)
        x = taken if side == "left" else video.width - width - taken
        return target, max(0, min(x, video.width - width)), margin


def draw(label: str, show: str, episode: str, width: int, height: int, font: Path) -> Image.Image:
    def sized(percent: float) -> ImageFont.FreeTypeFont:
        return ImageFont.truetype(str(font), max(9, round(height * percent / 100)))

    limit = width * 0.45
    rows = []
    for text, face, colour in (
        (label, sized(_SIZES[0]), _LABEL), (show, sized(_SIZES[1]), _TEXT), (episode, sized(_SIZES[2]), _TEXT),
    ):
        text = " ".join(text.split())
        if text:
            rows.append((fitted(text, face, limit), face, colour))
    pad = round(height * 0.018)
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


def fitted(text: str, face: ImageFont.FreeTypeFont, limit: float) -> str:
    if face.getlength(text) <= limit:
        return text
    while text and face.getlength(text + "…") > limit:
        text = text[:-1].rstrip()
    return text + "…"
