"""A channel that shows the programme of the next hours as a page on the screen.

Many TV apps have no programme guide, or need it set up by hand; a channel works in
all of them. A page is a still picture: FFmpeg encodes two seconds of it, once, and
these are repeated until the next page.
"""

from __future__ import annotations

import asyncio
import io
import logging
from collections import OrderedDict
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .banner import fitted
from .config import Config
from .ffmpeg import candidates, run
from .schedule import Item
from .stream import ts
from .stream.channel import Channel
from .stream.live import Live
from .subtitles.render import BUNDLED_FONT

log = logging.getLogger(__name__)

CLIP_SECONDS = 2           # one key frame each, like the channel itself
PAGE_SECONDS = 12
ROWS = 9
AHEAD = 8                  # an HLS player wants three segments before it starts
MAX_LAG = 10
KEPT = 12                  # encoded pages; most come back within the same minute

# The colours of the logo: cream and sage green on dark blue.
_BACKGROUND, _ROW, _CURRENT, _BAR = (16, 21, 32), (26, 33, 48), (47, 66, 80), (157, 190, 181)
_TEXT, _DIM = (247, 243, 235), (176, 184, 192)


class GuideChannel(Live):
    def __init__(self, channel: Channel):
        config = channel.config
        self.channel, self.config = channel, config
        name = config.guide.name or f"{channel.name} Guide"
        super().__init__(
            f"{channel.id}-guide", name, ts.Layout(name, (config.audio.languages[0],), ()),
            config.video.fps, AHEAD, config.channel.idle_timeout, channel.clock)
        self._clips: OrderedDict[tuple, bytes] = OrderedDict()

    def _ending(self) -> None:
        self._clips.clear()

    async def _produce(self) -> None:
        head, page = self.clock(), 0
        while True:
            try:
                now = self.clock()
                if not now - MAX_LAG < head < now + AHEAD + MAX_LAG:     # too slow, or the clock was changed
                    head = now
                clip, page = await self._page(head, page)
                for _ in range(PAGE_SECONDS // CLIP_SECONDS):
                    self.splicer.begin(0, head)
                    self.splicer.feed(clip)
                    self.splicer.end()
                    self.state = "running"
                    head += CLIP_SECONDS
                    await asyncio.sleep(max(0, min(head - self.clock() - AHEAD, CLIP_SECONDS)))
            except Exception as exc:
                log.error("%s: the page cannot be made: %s", self.id, exc)
                await asyncio.sleep(5)

    async def _page(self, moment: float, page: int) -> tuple[bytes, int]:
        """The clip of this page (or of the first, after the last) and the number of the next."""
        # In "pause" mode the frozen programme is announced as if it went on right now.
        delay = self.channel.delay()
        start = moment - delay
        items = self.channel.schedule.between(start, start + self.config.guide.hours * 3600)
        count = max(1, -(-len(items) // ROWS))
        page %= count
        shown = items[page * ROWS:(page + 1) * ROWS]
        clock = datetime.fromtimestamp(moment).strftime("%H:%M")
        key = clock, page, count, tuple(item.id for item in shown), round(delay)
        if key not in self._clips:
            picture = await asyncio.to_thread(
                draw, self.config, self.channel.name, self.channel.logo.file(), clock, shown, start, delay, page, count)
            self._clips[key] = await self._encode(picture)
        self._clips.move_to_end(key)
        while len(self._clips) > KEPT:
            self._clips.popitem(last=False)
        return self._clips[key], page + 1

    async def _encode(self, picture: Image.Image) -> bytes:
        video, frames = self.config.video, self.config.video.fps * CLIP_SECONDS
        image = io.BytesIO()
        picture.save(image, "BMP")
        encoder = candidates("cpu", video)[0]        # so little work that the graphics card is not needed
        code, clip, error = await run([
            self.channel.tools.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error",
            "-f", "image2pipe", "-c:v", "bmp", "-framerate", str(video.fps), "-i", "pipe:0",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
            "-vf", f"scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,loop=loop=-1:size=1,"
                   f"setpts=N/{video.fps}/TB,"
                   "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709",
            "-map", "0:v", "-map", "1:a", *encoder.args(video),
            "-frames:v", str(frames), "-c:a", "aac", "-b:a", "64k", "-t", str(CLIP_SECONDS),
            "-pes_payload_size", "0", "-f", "mpegts", "pipe:1",
        ], 60, image.getvalue())
        if code or not clip:
            raise RuntimeError(f"FFmpeg: {error or 'no output'}")
        return clip


def draw(
    config: Config, name: str, logo: Path | None, clock: str, items: list[Item], start: float, delay: float,
    page: int, pages: int,
) -> Image.Image:
    """``start``: the moment of the schedule the page is for; ``delay`` is added to all times."""
    width, height = config.video.width, config.video.height
    try:
        font = config.resolve(config.subtitles.font) if config.subtitles.font else BUNDLED_FONT
        ImageFont.truetype(str(font), 20)
    except OSError:
        font = BUNDLED_FONT

    def sized(percent: float) -> ImageFont.FreeTypeFont:
        return ImageFont.truetype(str(font), max(9, round(height * percent / 100)))

    picture = Image.new("RGB", (width, height), _BACKGROUND)
    canvas = ImageDraw.Draw(picture)
    # Old televisions cut off the edges of the picture.
    left, right, top = round(width * 0.05), round(width * 0.95), round(height * 0.05)
    header, x = round(height * 0.1), left
    if config.logo.enabled and logo:
        try:
            with Image.open(logo) as original:
                small = original.convert("RGBA")
            small.thumbnail((round(width * 0.2), header), Image.Resampling.LANCZOS)
            picture.paste(small, (left, top + (header - small.height) // 2), small)
            x += small.width + round(width * 0.02)
        except Exception:                            # damaged; the channel's log already says so
            pass
    big, normal, little = sized(5), sized(3.4), sized(2.6)
    middle = top + header // 2
    space = right - x - big.getlength(clock) - width * 0.03
    canvas.text((x, middle), fitted(name, big, space), font=big, fill=_TEXT, anchor="lm")
    canvas.text((right, middle), clock, font=big, fill=_BAR, anchor="rm")

    first = top + header + round(height * 0.03)
    row = (round(height * 0.91) - first) // ROWS
    times = left + round(width * 0.015)
    text = times + round(normal.getlength("00:00") + width * 0.025)
    for index, item in enumerate(items):
        y = first + index * row
        current = item.start <= start + 0.02
        box = (left, y, right, y + row - max(2, round(row * 0.1)))
        canvas.rectangle(box, fill=_CURRENT if current else _ROW)
        if current:
            done = min(1, max(0, (start - item.start) / item.duration))
            canvas.rectangle((left, box[3] - max(2, row // 14), left + round((right - left) * done), box[3]), fill=_BAR)
        line = (box[1] + box[3]) // 2
        begin = datetime.fromtimestamp(round(item.start + delay)).strftime("%H:%M")
        canvas.text((times, line), begin, font=normal, fill=_BAR, anchor="lm")
        show = fitted(item.episode.show, normal, (right - text) * 0.5)
        canvas.text((text, line), show, font=normal, fill=_TEXT, anchor="lm")
        if not item.episode.text:
            continue
        after = text + normal.getlength(show) + width * 0.01
        episode = fitted("|  " + " ".join(item.episode.text.split()), little, right - width * 0.015 - after)
        canvas.text((after, line), episode, font=little, fill=_DIM, anchor="lm")
    if pages > 1:
        canvas.text((right, round(height * 0.935)), f"{page + 1} / {pages}", font=little, fill=_DIM, anchor="rm")
    return picture
