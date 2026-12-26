"""Command line: ``python -m comedylocal``."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import socket
import sys
from pathlib import Path

import uvicorn

from . import __version__
from .config import Config, ConfigError, load
from .ffmpeg import IS_WINDOWS, FFmpegError
from .station import Station
from .web import create_app

log = logging.getLogger("comedylocal")
EXAMPLE = Path(__file__).parent / "config.example.toml"


class Server(uvicorn.Server):
    """Ends the streams and FFmpeg first; otherwise uvicorn would wait for viewers."""

    def __init__(self, config: uvicorn.Config, station: Station):
        super().__init__(config)
        self.station = station

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        log.info("Stopping")
        await self.station.close()
        await super().shutdown(sockets)


class _NoKickedViewers(logging.Filter):
    """Disconnecting a stuck player is normal here, not a server error."""

    def filter(self, record: logging.LogRecord) -> bool:
        return "without completing response" not in record.getMessage()


def local_address() -> str:
    """The address of this computer on the local network (no packet is sent)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.168.0.1", 9))
            return probe.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def first_configuration(path: Path, media: str | None) -> bool:
    """Create config.toml from the example. True if it can be used right away."""
    text = EXAMPLE.read_text(encoding="utf-8")
    if media:
        folder = str(Path(media).expanduser().resolve())
        text = text.replace('media_dir = ""', f"media_dir = {json.dumps(folder, ensure_ascii=False)}", 1)
    path.write_text(text, encoding="utf-8")
    print(f"Created {path.resolve()}")
    return bool(media)


async def serve(config: Config) -> int:
    station = await Station.create(config)
    app = create_app(station)
    server = Server(uvicorn.Config(
        app, host=config.server.host, port=config.server.port, log_config=None, access_log=False,
        lifespan="off", timeout_graceful_shutdown=3, server_header=False, ws="none",
    ), station)
    logging.getLogger("uvicorn.error").addFilter(_NoKickedViewers())
    try:
        station.start()
        address = config.server.host if config.server.host not in ("0.0.0.0", "::") else local_address()
        log.info("Web page:       http://%s:%d/", address, config.server.port)
        log.info("Add in player:  http://%s:%d/playlist.m3u", address, config.server.port)
        await server.serve()
        return 0 if server.started else 1
    finally:
        await station.close()


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="comedylocal", description="Your shows as a live IPTV channel.")
    parser.add_argument("--config", type=Path, default=Path("config.toml"), help="settings file (config.toml)")
    parser.add_argument("--media", metavar="FOLDER", help="folder with the shows (overrides media_dir)")
    parser.add_argument("--check", action="store_true", help="check settings and FFmpeg, then exit")
    parser.add_argument("--verbose", action="store_true", help="log more, including FFmpeg's messages")
    parser.add_argument("--version", action="version", version=f"ComedyLocal {__version__}")
    options = parser.parse_args(arguments)

    for stream in (sys.stdout, sys.stderr):      # old Windows consoles: never fail on a letter
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    logging.basicConfig(
        level=logging.DEBUG if options.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%Y-%m-%d %H:%M:%S",
    )
    for noisy in ("asyncio", "PIL"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    logging.getLogger("uvicorn").setLevel(logging.INFO if options.verbose else logging.WARNING)

    try:
        if not options.config.exists() and not first_configuration(options.config, options.media):
            print("Open it, set media_dir to the folder with your shows, then start again.")
            return 1
        config = load(options.config, options.media)
        loop_factory = asyncio.ProactorEventLoop if IS_WINDOWS else None
        with asyncio.Runner(loop_factory=loop_factory) as runner:
            if options.check:
                runner.run(Station.check(config))
                print("Settings and FFmpeg are fine.")
                return 0
            return runner.run(serve(config))
    except (ConfigError, FFmpegError) as exc:
        print(f"\n{exc}\n", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
