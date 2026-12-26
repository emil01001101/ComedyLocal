"""Drawing text cues and storing them as PGS (.sup), an image format FFmpeg reads.

FFmpeg refuses to convert text subtitles to ``dvbsub`` ("only possible from text
to text or bitmap to bitmap"), so this module provides the missing bitmap step.
"""

from __future__ import annotations

import re
import struct
from pathlib import Path
from typing import Iterable, Iterator

from PIL import Image, ImageDraw, ImageFont

from .text import Cue

BUNDLED_FONT = Path(__file__).parent.parent / "fonts" / "DejaVuSans-Bold.ttf"

# 16 grey/alpha steps: transparent -> black outline -> white fill.
# DVB subtitles with at most 16 colours are accepted by the widest range of players.
_OUTLINE_STEPS, _FILL_STEPS = 4, 11
PALETTE: list[tuple[int, int]] = (  # (luma 0-255, alpha 0-255)
    [(0, 0)]
    + [(0, 255 * i // _OUTLINE_STEPS) for i in range(1, _OUTLINE_STEPS + 1)]
    + [(255 * i // _FILL_STEPS, 255) for i in range(1, _FILL_STEPS + 1)]
)


class Renderer:
    def __init__(self, width: int, height: int, size_percent: float = 5.0, font: Path | None = None):
        self.width, self.height = width, height
        size = max(10, round(height * size_percent / 100))
        self.font = ImageFont.truetype(str(font or BUNDLED_FONT), size)
        self.stroke = max(1, round(size / 14))
        self.line_height = round(size * 1.25)
        self.bottom_margin = round(height * 0.06)

    def _wrap(self, text: str) -> list[str]:
        limit, lines = self.width * 0.86, []
        for line in text.split("\n"):
            if self.font.getlength(line) <= limit:
                lines.append(line)
                continue
            current = ""
            for word in line.split():
                candidate = f"{current} {word}".strip()
                if current and self.font.getlength(candidate) > limit:
                    lines.append(current)
                    current = word
                else:
                    current = candidate
            lines.append(current)
        return lines[:8]

    def draw(self, text: str) -> tuple[int, int, Image.Image]:
        """Returns (x, y, image); the image is indexed with PALETTE."""
        lines = self._wrap(text)
        pad = self.stroke + 2
        widths = [self.font.getlength(line) for line in lines]
        width = min(self.width, int(max(widths)) + 2 * pad + 2)
        height = min(self.height, self.line_height * len(lines) + 2 * pad)
        fill = Image.new("L", (width, height), 0)
        outline = Image.new("L", (width, height), 0)
        for index, (line, line_width) in enumerate(zip(lines, widths)):
            position = ((width - line_width) / 2, pad + index * self.line_height)
            ImageDraw.Draw(outline).text(
                position, line, font=self.font, fill=255, stroke_width=self.stroke, stroke_fill=255
            )
            ImageDraw.Draw(fill).text(position, line, font=self.font, fill=255)
        outline_index = outline.point([round(v * _OUTLINE_STEPS / 255) for v in range(256)])
        fill_index = fill.point(
            [_OUTLINE_STEPS + round(v * _FILL_STEPS / 255) if v >= 12 else 0 for v in range(256)]
        )
        outline_index.paste(fill_index, mask=fill_index.point(lambda v: 255 if v else 0))
        x = (self.width - width) // 2
        y = max(0, self.height - self.bottom_margin - height)
        return x, y, outline_index


# --- PGS ("Blu-ray") writer ------------------------------------------------------------------

# Runs worth encoding; one or two equal pixels of a visible colour are stored as they are.
_RUNS = re.compile(rb"\0+|([^\0])\1{2,}")


class _RunCodes(dict):
    """run of equal pixels -> its PGS code. The same runs come back all the time."""

    def __missing__(self, run: bytes) -> bytes:
        color, count, out = run[0], len(run), bytearray()
        while count:
            n = min(count, 0x3FFF)
            count -= n
            if color == 0:
                out += bytes((0, n)) if n < 64 else bytes((0, 0x40 | n >> 8, n & 255))
            else:
                out += bytes((0, 0x80 | n, color)) if n < 64 else bytes((0, 0xC0 | n >> 8, n & 255, color))
        self[run] = bytes(out)
        return self[run]


def _rle(image: Image.Image) -> bytes:
    data, width, codes = image.tobytes(), image.width, _RunCodes()
    replace = lambda match: codes[match[0]]  # noqa: E731
    rows = (_RUNS.sub(replace, data[i:i + width]) for i in range(0, len(data), width))
    return b"\0\0".join(rows) + b"\0\0"


def _segment(pts: int, kind: int, payload: bytes) -> bytes:
    return struct.pack(">2sIIBH", b"PG", pts & 0xFFFFFFFF, 0, kind, len(payload)) + payload


def _palette() -> bytes:
    entries = b"".join(
        bytes((index, 16 + luma * 219 // 255, 128, 128, alpha))
        for index, (luma, alpha) in enumerate(PALETTE)
    )
    return b"\0\0" + entries


def _display_set(renderer: Renderer, number: int, cue: Cue) -> bytes:
    pts = round(cue.start * 90000)
    x, y, image = renderer.draw(cue.text)
    size = struct.pack(">HH", renderer.width, renderer.height)
    number &= 0xFFFF
    composition = size + struct.pack(">BHBBBB", 0x10, number, 0x80, 0, 0, 1)
    composition += struct.pack(">HBBHH", 0, 0, 0, x, y)
    window = struct.pack(">BBHHHH", 1, 0, x, y, image.width, image.height)
    out = _segment(pts, 0x16, composition) + _segment(pts, 0x17, window)
    out += _segment(pts, 0x14, _palette())
    data = struct.pack(">HH", image.width, image.height) + _rle(image)
    pieces = [data[i:i + 65000] for i in range(0, len(data), 65000)]
    for index, piece in enumerate(pieces):
        flags = (0x80 if index == 0 else 0) | (0x40 if index == len(pieces) - 1 else 0)
        header = struct.pack(">HBB", 0, 0, flags)
        if index == 0:
            header += len(data).to_bytes(3, "big")
        out += _segment(pts, 0x15, header + piece)
    return out + _segment(pts, 0x80, b"")


def clear_screen(width: int, height: int, number: int = 0, moment: float = 0) -> bytes:
    pts = round(moment * 90000)
    size = struct.pack(">HH", width, height)
    composition = size + struct.pack(">BHBBBB", 0x10, number & 0xFFFF, 0, 0, 0, 0)
    window = struct.pack(">BBHHHH", 1, 0, 0, 0, 0, 0)
    return _segment(pts, 0x16, composition) + _segment(pts, 0x17, window) + _segment(pts, 0x80, b"")


def pgs(cues: Iterable[Cue], renderer: Renderer) -> Iterator[bytes]:
    """The display sets of a .sup file, in order."""
    number, previous_end = 0, None
    for cue in cues:
        if previous_end is not None and cue.start - previous_end > 0.001:
            yield clear_screen(renderer.width, renderer.height, number, previous_end)
            number += 1
        yield _display_set(renderer, number, cue)
        number += 1
        previous_end = cue.end
    if previous_end is not None:
        yield clear_screen(renderer.width, renderer.height, number, previous_end)
