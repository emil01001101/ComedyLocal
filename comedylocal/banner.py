"""The "Up next" note: fades in beside the logo when a quarter of an hour of the episode is left."""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFont

from .config import Config
from .schedule import Episode, Item
from .stream.command import Overlay
from .subtitles.render import BUNDLED_FONT

log = logging.getLogger(__name__)
# The colours of the logo: sage green and cream on dark blue.
_LABEL, _TEXT, _DIM = (157, 190, 181, 255), (247, 243, 235, 255), (205, 210, 214, 255)
_BACKGROUND = (20, 27, 41, 172)
_SIZES = 1.6, 2.2, 1.75    # of the label, the show and the episode: percentages of the picture height
_WIDTH = 0.32              # at most, of the picture
_DESIGN = 2                # to be raised with every change of the drawing: it is cached
FIRST_MINUTE = 60          # not sooner than this, in an episode shorter than ``before_end``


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
        begins.append(max(length - options.before_end, min(FIRST_MINUTE, length / 2)))
    # Never cut short by the end of the episode: rather a few seconds early.
    return [(begin, begin + options.seconds) for begin in sorted({min(b, latest) for b in begins})]


class Banner:
    def __init__(self, config: Config):
        self.config = config
        self._warned = False

    def overlay(self, item: Item, following: Episode, position: float, config: Config,
                logo: Overlay | None = None) -> Overlay | None:
        """``position``: where in the episode the picture begins. None: nothing to show."""
        times = [(begin - position, end - position)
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
        fade = min(config.banner.fade_seconds, config.banner.seconds / 3)
        return Overlay(*overlay, visible=tuple(times), fade=fade)

    def _prepare(self, following: Episode, config: Config, logo: Overlay | None) -> tuple[Path, int, int]:
        video, font = config.video, config.subtitles.font
        show = following.show
        episode = following.text
        material = [config.banner.text, show, episode, video.width, video.height, font, _DESIGN]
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
            width, height = picture.size
        # At the top, where it never covers subtitles, and right beside the logo if that is there too.
        y, taken = (round(m * video.height / self.config.video.height)
                    for m in (self.config.logo.margin, self.config.logo.margin_side))
        vertical, side = self.config.logo.corner.split("-")
        if logo is not None and vertical == "top":
            with Image.open(logo.file) as picture:
                taken += picture.width + round(video.height * 0.015)
                y = max(0, logo.y + (picture.height - height) // 2)
        x = taken if side == "left" else video.width - width - taken
        return target, max(0, min(x, video.width - width)), y


def draw(label: str, show: str, episode: str, width: int, height: int, font: Path) -> Image.Image:
    """Two lines on a small dark card: the label with the show, and the episode below."""
    def sized(percent: float) -> ImageFont.FreeTypeFont:
        return ImageFont.truetype(str(font), max(9, round(height * percent / 100)))

    small, big, medium = (sized(percent) for percent in _SIZES)
    pad, gap, bar = round(height * 0.0085), round(height * 0.009), max(2, round(height * 0.003))
    limit = width * _WIDTH - bar - 3 * pad
    label, show, episode = (" ".join(text.split()) for text in (label, show, episode))
    label = fitted(label, small, limit / 2)
    beside = small.getlength(label) + gap if label else 0
    show, episode = fitted(show, big, limit - beside), fitted(episode, medium, limit)
    rows = [round(big.size * 1.25)] + ([round(medium.size * 1.3)] if episode else [])
    text_width = max(beside + big.getlength(show), medium.getlength(episode))
    size = round(bar + 3 * pad + text_width), sum(rows) + 2 * pad
    # Drawn four times larger, so that the round corners are smooth.
    shape = Image.new("L", (size[0] * 4, size[1] * 4), 0)
    ImageDraw.Draw(shape).rounded_rectangle((0, 0, shape.width - 1, shape.height - 1), radius=4 * pad, fill=255)
    shape = shape.resize(size, Image.Resampling.LANCZOS)
    picture = Image.new("RGBA", size, _BACKGROUND)
    canvas = ImageDraw.Draw(picture)
    canvas.rounded_rectangle((pad, pad, pad + bar - 1, size[1] - pad - 1), radius=bar // 2, fill=_LABEL)
    x = bar + 2 * pad
    line = pad + rows[0] * 0.78                      # both texts of the first row stand on it
    canvas.text((x, line), label, font=small, fill=_LABEL, anchor="ls")
    canvas.text((x + beside, line), show, font=big, fill=_TEXT, anchor="ls")
    if episode:
        canvas.text((x, pad + rows[0] + rows[1] * 0.75), episode, font=medium, fill=_DIM, anchor="ls")
    picture.putalpha(ImageChops.multiply(picture.getchannel("A"), shape))
    return picture


def fitted(text: str, face: ImageFont.FreeTypeFont, limit: float) -> str:
    if face.getlength(text) <= limit:
        return text
    while text and face.getlength(text + "…") > limit:
        text = text[:-1].rstrip()
    return text + "…"
