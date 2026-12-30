"""A still picture as a short piece of the stream, with silence: encoded once, then sent again and again."""

from __future__ import annotations

import io

from PIL import Image

from ..config import VideoConfig
from ..ffmpeg import Encoder, Tools, run

SECONDS = 2                # one key frame each, like the channel itself


async def encode(
    tools: Tools, video: VideoConfig, encoder: Encoder, picture: Image.Image,
    frames: int, tracks: int = 1, kbps: int = 64,
) -> bytes:
    """``tracks``: how many silent audio tracks there are."""
    image = io.BytesIO()
    picture.save(image, "BMP")
    code, clip, error = await run([
        tools.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", *encoder.global_args,
        "-f", "image2pipe", "-c:v", "bmp", "-framerate", str(video.fps), "-i", "pipe:0",
        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
        "-vf", f"scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,loop=loop=-1:size=1,"
               f"setpts=N/{video.fps}/TB,"
               f"setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709{encoder.filter_suffix}",
        "-map", "0:v", *["-map", "1:a"] * tracks, *encoder.args(video),
        "-frames:v", str(frames), "-c:a", "aac", "-b:a", f"{kbps}k", "-t", f"{frames / video.fps:.3f}",
        "-pes_payload_size", "0", "-f", "mpegts", "pipe:1",
    ], 60, image.getvalue())
    if code or not clip:
        raise RuntimeError(f"FFmpeg: {error or 'no output'}")
    return clip
