"""The channel as the Windows service runs it: without a window, and stopped from outside."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import threading
from collections.abc import Callable
from pathlib import Path

from ..__main__ import PortError, Server, log_to_file, serve, set_up_logging
from ..config import Config, ConfigError, load
from ..db import StorageError
from ..ffmpeg import IS_WINDOWS, FFmpegError
from . import places

log = logging.getLogger("comedylocal")

STOPPED, FAILED, NEEDS_CORRECTION = 0, 1, 2
RECONNECT_SECONDS = 60


def use_bundled_ffmpeg(config: Config) -> None:
    for tool in ("ffmpeg", "ffprobe"):
        if not getattr(config.ffmpeg, tool):
            setattr(config.ffmpeg, tool, places.bundled(tool))


class Runner:
    """``run`` until ``stop``, which any thread may call at any moment."""

    def __init__(self, config_file: Path, connect: Callable[[list[str]], None] | None = None):
        self.config_file, self.connect = config_file, connect
        self._lock = threading.Lock()
        self._stopping = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task | None = None
        self._server: Server | None = None

    def stop(self) -> None:
        with self._lock:
            self._stopping = True
            if self._loop:
                self._loop.call_soon_threadsafe(self._stop_here)

    def _stop_here(self) -> None:
        if self._server:
            self._server.should_exit = True
        elif self._task:
            self._task.cancel()

    def run(self) -> int:
        """0 = stopped as asked, 1 = worth trying again, 2 = something must be corrected first."""
        if sys.stderr is None or sys.stdout is None:             # a service has neither
            sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")
        set_up_logging()
        log_file = log_to_file(Config(base_dir=places.home()))   # until the settings are known
        try:
            if self.connect:
                self._connect_first()
                if self._stopping:
                    return STOPPED
            config = load(self.config_file)
            self._note(None)                                     # whatever it was, it is corrected
            use_bundled_ffmpeg(config)
            if config.data_dir != places.state_dir():
                self._close(log_file)
                log_file = log_to_file(config)
            with asyncio.Runner(loop_factory=asyncio.ProactorEventLoop if IS_WINDOWS else None) as runner:
                return runner.run(self._serve(config))
        except (ConfigError, FFmpegError, StorageError, PortError) as exc:
            log.error("%s", exc)
            self._note(str(exc))
            return NEEDS_CORRECTION if isinstance(exc, (ConfigError, FFmpegError)) else FAILED
        except Exception:
            log.exception("The server failed")
            self._note("Something unexpected happened. The log says more.")
            return FAILED
        finally:
            self._close(log_file)

    def _connect_first(self) -> None:
        """A server that is switched off can take long to say nothing; stopping does not wait for it."""
        work = threading.Thread(target=self.connect, args=(self._folders(),), daemon=True)
        work.start()
        while work.is_alive() and not self._stopping:
            work.join(0.1)

    @staticmethod
    def _close(handler: logging.Handler | None) -> None:
        if handler:
            logging.getLogger().removeHandler(handler)
            handler.close()

    def _folders(self) -> list[str]:
        """The folders in the settings, even if something else in them is wrong."""
        import tomllib
        try:
            library = tomllib.loads(self.config_file.read_text(encoding="utf-8-sig")).get("library", {})
            return [folder for folder in library.get("media_dirs", []) if isinstance(folder, str)]
        except (OSError, ValueError, AttributeError, TypeError):
            return []

    async def _serve(self, config: Config) -> int:
        with self._lock:
            if self._stopping:
                return STOPPED
            self._loop, self._task = asyncio.get_running_loop(), asyncio.current_task()
        helpers: list[asyncio.Task] = []

        def running(server: Server) -> None:
            self._server = server
            if self.connect:
                helpers.append(asyncio.create_task(self._stay_connected(config)))

        try:
            code = await serve(config, running)
            return STOPPED if self._stopping else code or FAILED
        except asyncio.CancelledError:
            if not self._stopping:
                raise
            return STOPPED
        finally:
            with self._lock:
                self._loop = None
            for helper in helpers:
                helper.cancel()

    async def _stay_connected(self, config: Config) -> None:
        """A network drive that was switched off is signed in to again once it is back."""
        while True:
            await asyncio.sleep(RECONNECT_SECONDS)
            await asyncio.to_thread(self.connect, config.library.media_dirs)

    @staticmethod
    def _note(problem: str | None) -> None:
        try:
            if problem is None:
                places.problem_file().unlink(missing_ok=True)
            else:
                places.problem_file().parent.mkdir(parents=True, exist_ok=True)
                places.problem_file().write_text(problem, encoding="utf-8")
        except OSError as exc:
            log.warning("Cannot write %s: %s", places.problem_file(), exc)
