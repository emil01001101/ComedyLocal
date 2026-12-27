"""Shared helpers. Every clip is generated with FFmpeg, nothing is downloaded."""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import pytest

from comedylocal import config as config_module
from comedylocal.ffmpeg import discover


@pytest.fixture(scope="session")
def tools():
    return asyncio.run(discover(config_module.Config()))


def ffmpeg(*args) -> None:
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *map(str, args)],
        check=True, capture_output=True, text=True,
    )


def srt(cues) -> str:
    def stamp(seconds: float) -> str:
        ms = round(seconds * 1000)
        return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"

    return "\n".join(
        f"{i}\n{stamp(start)} --> {stamp(end)}\n{text}\n" for i, (start, end, text) in enumerate(cues, 1)
    )


def make_clip(
    path: Path, seconds: float = 4, size: str = "320x240", fps: str = "25", color: str = "gray",
    vcodec=("libx264", "-preset", "ultrafast"), audio=(("ron", 440),), acodec=("aac",),
    subtitles=(), subtitle_codec: str = "srt", pattern: bool = False,
) -> Path:
    """``audio``: (language or None, frequency). ``subtitles``: (language, cues)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    source = (
        f"testsrc2=size={size}:rate={fps}:duration={seconds}" if pattern
        else f"color=c={color}:size={size}:rate={fps}:duration={seconds}"
    )
    args: list = ["-f", "lavfi", "-i", source]
    for _, frequency in audio:
        args += ["-f", "lavfi", "-i", f"sine=frequency={frequency}:sample_rate=44100:duration={seconds}"]
    temporary = []
    for index, (_, cues) in enumerate(subtitles):
        file = path.parent / f".{path.stem}.{index}.tmp.srt"
        file.write_text(srt(cues), encoding="utf-8")
        temporary.append(file)
        args += ["-i", file]
    for index in range(1 + len(audio) + len(subtitles)):
        args += ["-map", index]
    args += ["-c:v", *vcodec, "-pix_fmt", "yuv420p"]
    if audio:
        args += ["-c:a", *acodec]
    if subtitles:
        args += ["-c:s", subtitle_codec]
    for index, (language, _) in enumerate(audio):
        if language:
            args += [f"-metadata:s:a:{index}", f"language={language}"]
    for index, (language, _) in enumerate(subtitles):
        if language:
            args += [f"-metadata:s:s:{index}", f"language={language}"]
    ffmpeg(*args, path)
    for file in temporary:
        file.unlink()
    return path


def make_config(tmp_path: Path, **sections) -> config_module.Config:
    media = tmp_path / "media"
    media.mkdir(exist_ok=True)
    data = {
        "library": {"media_dirs": [str(media)]},
        "server": {"data_dir": str(tmp_path / "data")},
        "video": {"width": 640, "height": 360, "bitrate_kbps": 800, "encoder": "cpu",
                  "x264_preset": "ultrafast"},
        "logo": {"enabled": False},
        "ident": {"enabled": False},
    }
    for name, values in sections.items():
        data.setdefault(name, {}).update(values)
    return config_module.from_dict(data, tmp_path)
