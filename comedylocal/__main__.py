"""Command line: ``python -m comedylocal``."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import logging.handlers
import socket
import sys
from collections.abc import Callable
from pathlib import Path

import uvicorn

from . import __version__, autostart
from .config import Config, ConfigError, load
from .db import Database, StorageError
from .ffmpeg import IS_WINDOWS, FFmpegError
from .station import Station
from .web import create_app

log = logging.getLogger("comedylocal")
EXAMPLE = Path(__file__).parent / "config.example.toml"
LOG_FORMAT = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", datefmt="%Y-%m-%d %H:%M:%S")


class PortError(Exception):
    """The web address cannot be used."""


class Server(uvicorn.Server):
    """Ends the streams and FFmpeg first; otherwise uvicorn would wait for viewers."""

    def __init__(self, config: uvicorn.Config, station: Station, ready: Callable[[], None] | None = None):
        super().__init__(config)
        self.station, self.ready = station, ready

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        try:
            await super().startup(sockets)
        except SystemExit:                           # uvicorn has already logged the reason
            raise PortError(
                f"Port {self.config.port} cannot be used. ComedyLocal is probably already running;\n"
                "  otherwise choose another port under [server] in the settings."
            ) from None
        if self.ready:
            self.ready()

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


def first_configuration(path: Path, media: list[str] | None) -> bool:
    """Create config.toml from the example. True if it can be used right away."""
    text = EXAMPLE.read_text(encoding="utf-8")
    if media:
        folders = [json.dumps(str(Path(m).expanduser().resolve()), ensure_ascii=False) for m in media]
        lines = "".join(f"    {folder},\n" for folder in folders)
        text = text.replace("\nmedia_dirs = []", f"\nmedia_dirs = [\n{lines}]", 1)
    try:
        path.write_text(text, encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"Cannot create {path}: {exc.strerror}") from None
    print(f"Created {path.resolve()}")
    return bool(media)


def log_to_file(config: Config) -> logging.Handler | None:
    """A server started with the computer has no window where its messages could be read."""
    try:
        config.data_dir.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(
            config.data_dir / "comedylocal.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    except OSError as exc:
        log.warning("No log file: %s", exc)
        return None
    handler.setFormatter(LOG_FORMAT)
    logging.getLogger().addHandler(handler)
    return handler


def set_up_logging(verbose: bool = False) -> None:
    console = logging.StreamHandler()
    console.setFormatter(LOG_FORMAT)
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, handlers=[console])
    for noisy in ("asyncio", "PIL"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    logging.getLogger("uvicorn").setLevel(logging.INFO if verbose else logging.WARNING)


async def serve(config: Config, running: Callable[[Server], None] | None = None) -> int:
    """Run until stopped. ``running`` is told once the channel can be watched."""
    station = await Station.create(config)

    def ready() -> None:
        # Only now: a second copy, started by mistake, must not touch the schedule of the first.
        station.start()
        address = config.server.host if config.server.host not in ("0.0.0.0", "::") else local_address()
        log.info("Web page:       http://%s:%d/", address, config.server.port)
        log.info("Add in player:  http://%s:%d/playlist.m3u", address, config.server.port)
        if running:
            running(server)

    app = create_app(station)
    server = Server(uvicorn.Config(
        app, host=config.server.host, port=config.server.port, log_config=None, access_log=False,
        lifespan="off", timeout_graceful_shutdown=3, server_header=False, ws="none",
    ), station, ready)
    logging.getLogger("uvicorn.error").addFilter(_NoKickedViewers())
    try:
        await server.serve()
        return 0 if server.started else 1
    finally:
        await station.close()


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="comedylocal", description="Your shows as a live IPTV channel.")
    parser.add_argument("--config", type=Path, default=Path("config.toml"), help="settings file (config.toml)")
    parser.add_argument("--media", metavar="FOLDER", action="append",
                        help="folder with shows; repeat it for more folders (overrides media_dirs)")
    parser.add_argument("--check", action="store_true", help="check settings and FFmpeg, then exit")
    parser.add_argument("--autostart", action="store_true", help="start now and with the computer")
    parser.add_argument("--verbose", action="store_true", help="log more, including FFmpeg's messages")
    parser.add_argument("--version", action="version", version=f"ComedyLocal {__version__}")
    options = parser.parse_args(arguments)

    for stream in (sys.stdout, sys.stderr):      # old Windows consoles: never fail on a letter
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    set_up_logging(options.verbose)

    log_file = None
    try:
        if not options.config.exists():
            if not first_configuration(options.config, options.media):
                print("Open it, write the folders with your shows at media_dirs, then start again.")
                return 1
        elif options.autostart and options.media:
            raise ConfigError(f"--media is for one start only. Set media_dirs in {options.config} instead.")
        config = load(options.config, options.media)
        loop_factory = asyncio.ProactorEventLoop if IS_WINDOWS else None
        with asyncio.Runner(loop_factory=loop_factory) as runner:
            if options.check or options.autostart:
                runner.run(Station.check(config))
                Database(config.database).close()
                for folder in config.media_dirs:
                    if not folder.is_dir():
                        print(f"Not found now: {folder}")
                print("Settings and FFmpeg are fine.")
                if options.autostart:
                    autostart.install(config, options.config)
                return 0
            log_file = log_to_file(config)
            return runner.run(serve(config))
    except (ConfigError, FFmpegError, StorageError, PortError) as exc:
        print(f"\n{exc}\n", file=sys.stderr)
        if log_file:
            log_file.handle(log.makeRecord(log.name, logging.ERROR, __file__, 0, str(exc), (), None))
        return 2 if isinstance(exc, (ConfigError, FFmpegError)) else 1
    except KeyboardInterrupt:
        return 0
    finally:
        if log_file:
            logging.getLogger().removeHandler(log_file)
            log_file.close()


if __name__ == "__main__":
    sys.exit(main())
