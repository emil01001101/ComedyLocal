"""Lowering the quality of the picture when the computer cannot keep up with it."""

from __future__ import annotations

from collections import deque
from dataclasses import replace

from ..config import Config, VideoConfig
from ..ffmpeg import Encoder

SMALLEST_WIDTH = 480
# The stream falls behind by at least this much (seconds), over this long (seconds).
_FALLING_BEHIND = ((10, 0.5), (60, 1.0))


def _smaller(video: VideoConfig, factor: float) -> VideoConfig:
    return replace(
        video, width=round(video.width * factor / 2) * 2, height=round(video.height * factor / 2) * 2)


def levels(config: Config, encoder: Encoder) -> list[tuple[Config, Encoder]]:
    """From the configured quality down to the lightest one."""
    result = [(config, encoder)]
    if not config.video.adapt:
        return result
    if encoder.kind == "cpu" and config.video.x264_preset != "ultrafast":
        options = list(encoder.options)
        options[options.index("-preset") + 1] = "ultrafast"
        encoder = replace(encoder, options=options)
        result.append((config, encoder))
    for factor in (2 / 3, 1 / 2):
        video = _smaller(config.video, factor)
        if video.width >= SMALLEST_WIDTH and video.height >= 120:
            result.append((replace(config, video=video), encoder))
    return result


class Pace:
    """Notices that FFmpeg is slower than real time, as opposed to a short hiccup."""

    def __init__(self, reserve: float):
        self.limit = min(2.0, reserve / 4)     # nothing is wrong while more than this is ready
        self._samples: deque[tuple[float, float]] = deque()

    def too_slow(self, now: float, ahead: float) -> bool:
        """``ahead``: seconds of programme produced in advance. Call it often."""
        samples = self._samples
        if samples and now - samples[-1][0] < 1:
            return False
        samples.append((now, ahead))
        while now - samples[0][0] > 61:
            samples.popleft()
        for span, drop in _FALLING_BEHIND:
            window = [s for s in samples if now - s[0] <= span + 1]
            if (now - window[0][0] >= span and len(window) > span / 2
                    and all(a < self.limit for _, a in window) and ahead < window[0][1] - drop):
                return True
        return False
