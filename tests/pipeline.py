"""Runs episodes through FFmpeg and the splicer at full speed, without a server."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

from comedylocal.config import Config
from comedylocal.ffmpeg import choose_encoder, spawn
from comedylocal.library import probe
from comedylocal.logo import Logo
from comedylocal.schedule import Episode
from comedylocal.stream import command, ts
from comedylocal.stream.hls import Packager
from comedylocal.stream.splicer import Splicer
from comedylocal.subtitles import render
from comedylocal.subtitles.prepare import Preparer, trim_sup

FAST = 10_000


class Recorder:
    """Keeps everything the splicer emits; also feeds a real HLS packager."""

    def __init__(self, layout: ts.Layout):
        self.chunks: list[tuple[bytes, bool, float]] = []
        self.packager = Packager(layout)
        self.packager.segments = type(self.packager.segments)()   # no window: keep it all

    def data(self, packets, key, wall):
        self.chunks.append((packets, key, wall))

    def video(self, *args):
        self.packager.video(*args)

    def audio(self, *args):
        self.packager.audio(*args)

    def bytes(self) -> bytes:
        return b"".join(c[0] for c in self.chunks)


def layout_of(config: Config) -> ts.Layout:
    return ts.Layout(config.channel.name, tuple(config.audio.languages), tuple(config.subtitles.languages))


async def episode_of(tools, config: Config, path: Path, sidecars=()) -> Episode:
    duration, media = await probe(tools, path)
    media["sidecars"] = list(sidecars)
    relative = path.relative_to(config.media_dirs[0]).as_posix()
    return Episode(1, relative, path.parent.name, 1, 1, path.stem, [1, 0, 1, []], duration, media, "ok")


def play(tools, config: Config, parts, late_subtitles: bool = False, burn: str = "") -> tuple[Recorder, list]:
    """``parts``: (episode, position, seconds). Returns the recorder and the runs."""
    async def go():
        encoder = await choose_encoder(tools, config.video)
        preparer, recorder = Preparer(config, tools), Recorder(layout_of(config))
        splicer, logo = Splicer(recorder.packager.layout, config.video.fps, recorder), Logo(config)
        runs, wall = [], 0.0
        for episode, position, seconds in parts:
            tracks = await preparer.start(episode)
            drawn = None
            if burn:
                drawn = command.Burn(file=config.media_dirs[0] / "burn.sup")
                clear = render.clear_screen(config.video.width, config.video.height)
                drawn.file.write_bytes(trim_sup(tracks[burn].sup_file.read_bytes(), position, clear))
            args = command.build(
                config, tools, encoder, config.media_dirs[0] / episode.path, episode.media,
                position, seconds, FAST, logo.overlay(), drawn,
            )
            process = await spawn(args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            errors = asyncio.create_task(process.stderr.read())
            run = splicer.begin(position, wall)
            runs.append(run)
            if not late_subtitles:
                splicer.attach(tracks)
            while data := await process.stdout.read(65536):
                splicer.feed(data)
                if late_subtitles and run.frames > 25 and not run.tracks:
                    splicer.attach(tracks)
            assert await process.wait() == 0, (await errors).decode()
            splicer.end()
            wall += seconds
        return recorder, runs

    return asyncio.run(go())


def ffprobe(path: Path, *args) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", *args, str(path)],
        check=True, capture_output=True, text=True,
    )
    return json.loads(out.stdout)


def packets(path: Path, selector: str) -> list[dict]:
    return ffprobe(path, "-select_streams", selector, "-show_packets")["packets"]
