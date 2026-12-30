"""What the app needs from the system, in one place, so that everything else is the same everywhere.

For Linux see linux.py."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

from .. import __version__
from ..config import Config, ConfigError
from ..ffmpeg import IS_WINDOWS
from . import changes, channel_api, places
from .status import Snapshot


class BackendError(Exception):
    """Something did not work; the message is meant for the user."""


class Cancelled(BackendError):
    """The user said no to Windows' question."""


class Backend:
    """Everything that is the same on every system. All of it may take time: never call it from
    the thread of the window."""

    windows = True                         # offer what only exists there
    asks = "Windows asks for your permission."
    _good: Config | None = None            # what the channel runs with while the file is being corrected

    def text(self) -> str:
        """Of config.toml."""
        return changes.read(places.config_file())

    def config(self) -> tuple[str, Config, list[str]]:
        text = self.text()
        config, problems = changes.values(text, places.home())
        if not (problems and problems[0].startswith(changes.BROKEN)):
            self._good = config
        return text, self._good or config, problems

    def unapplied(self, config: Config) -> bool:
        """Was something changed in the file by hand that needs more than a restart?"""
        return False

    def windows_settings(self) -> dict[str, Any]:
        return places.windows_settings()

    def look(self) -> Snapshot:
        service, answer, problem, folders = self.state(), None, "", 0
        try:
            _, config, problems = self.config()
            folders = len(config.library.media_dirs)
            if problems and problems[0].startswith(changes.BROKEN):
                folders = max(1, folders)            # nobody knows, but choosing them is not what helps
            if service in ("running", "starting"):
                answer = channel_api.ask(config, "/api/status")
            problem = "\n".join(problems)
        except ConfigError as exc:
            problem, folders = str(exc), 1
            if self._good and service in ("running", "starting"):
                answer = channel_api.ask(self._good, "/api/status")
        try:
            problem = places.problem_file().read_text(encoding="utf-8") or problem
        except OSError:
            pass
        return Snapshot(service, answer, problem, folders)

    def rescan(self) -> str:
        said = channel_api.tell(self.config()[1], "/api/rescan")
        if not said:
            raise BackendError("The channel does not respond.")
        return said

    def health(self) -> dict[str, Any] | None:
        return channel_api.ask(self.config()[1], "/api/health")

    def log_file(self) -> Path:
        try:
            return self.config()[1].data_dir / "comedylocal.log"
        except ConfigError:
            return places.state_dir() / "comedylocal.log"

    def system(self) -> str:
        import platform
        return f"ComedyLocal {__version__}, {platform.platform()}, Python {platform.python_version()}"

    # What differs between systems; these stand-ins keep the state in memory.

    _state = "stopped"

    def state(self) -> str:
        return self._state

    def start(self) -> None:
        self._state = "running"

    def stop(self) -> None:
        self._state = "stopped"

    def restart(self) -> None:
        self._state = "running"

    def apply(self, request: dict[str, Any]) -> list[str]:
        """Save the changes; returns what the user should know."""
        text = changes.read(places.config_file())
        wanted = changes.edit(text, request.get("config", {}))
        if problems := changes.check(wanted, places.home()):
            raise BackendError("\n".join(problems))
        changes.write(places.config_file(), wanted)
        places.windows_file().write_text(
            json.dumps(places.windows_settings() | request.get("windows", {})), encoding="utf-8")
        if request.get("start"):
            self.restart()
        return []

    def seal(self, password: str) -> str:
        return ""

    def universal(self, folder: str) -> str:
        return folder

    def public_network(self) -> bool:
        return False

    def edit_file(self) -> None:
        """Open config.toml in an editor that may change it."""


class WindowsBackend(Backend):  # pragma: no cover - Windows only
    def unapplied(self, config: Config) -> bool:
        return places.unapplied(config)

    def state(self) -> str:
        from . import control
        return control.state()

    def _control(self, action: str) -> None:
        from . import control
        try:
            getattr(control, action)()
        except control.ServiceError as exc:
            raise BackendError(str(exc)) from None

    def start(self) -> None:
        self._control("start")

    def stop(self) -> None:
        self._control("stop")

    def restart(self) -> None:
        self._control("restart")

    @staticmethod
    def _as_administrator(program: str, arguments: list[str], wait: bool) -> None:
        import subprocess

        import pythoncom
        import pywintypes
        import win32api
        import win32event
        from win32com.shell import shell

        no_close_process, no_async, normal, hidden = 0x40, 0x100, 1, 0
        pythoncom.CoInitialize()
        try:
            started = shell.ShellExecuteEx(
                fMask=no_close_process | no_async, lpVerb="runas", lpFile=program,
                lpParameters=subprocess.list2cmdline(arguments), nShow=hidden if wait else normal)
            if wait:
                win32event.WaitForSingleObject(started["hProcess"], win32event.INFINITE)
            win32api.CloseHandle(started["hProcess"])
        except pywintypes.error as exc:
            if exc.winerror == 1223:
                raise Cancelled("Nothing was changed.") from None
            raise BackendError(exc.strerror) from None
        finally:
            pythoncom.CoUninitialize()

    def apply(self, request: dict[str, Any]) -> list[str]:
        content = json.dumps(request).encode("utf-8")
        handle, name = tempfile.mkstemp(prefix="comedylocal-", suffix=".json")
        before = self._result().get("time")
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(content)
            program, *arguments = places.command("ComedyLocal")
            self._as_administrator(
                program, [*arguments, "--admin", "apply", name, hashlib.sha256(content).hexdigest()], wait=True)
        finally:
            Path(name).unlink(missing_ok=True)
        result = self._result()
        if result.get("time") == before:
            raise BackendError("The settings were not saved, and Windows does not say why. Please try again.")
        if result["problem"]:
            raise BackendError(result["problem"])
        return result["notes"]

    @staticmethod
    def _result() -> dict[str, Any]:
        try:
            return json.loads(places.result_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def seal(self, password: str) -> str:
        from . import shares
        return shares.seal(password)

    def universal(self, folder: str) -> str:
        from . import shares
        return shares.universal(folder)

    def public_network(self) -> bool:
        """Does Windows treat the network we are in as a public one, such as in a café?"""
        import pythoncom
        import win32com.client

        pythoncom.CoInitialize()
        try:
            manager = win32com.client.Dispatch("{DCB00C01-570F-4A9B-8D69-199FDBA5723B}")   # NetworkListManager
            return any(network.GetCategory() == 0 for network in manager.GetNetworks(1))   # the connected ones
        except (pythoncom.com_error, AttributeError):
            return False
        finally:
            pythoncom.CoUninitialize()

    def edit_file(self) -> None:
        self._as_administrator(places.system_tool("notepad.exe"), [str(places.config_file())], wait=False)


def create() -> Backend:
    if "--demo" in sys.argv:
        return Backend()
    if IS_WINDOWS:
        return WindowsBackend()
    from .linux import LinuxBackend
    return LinuxBackend()
