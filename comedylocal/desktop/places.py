"""Where things are. On Linux everything is in the folder of the project."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import struct
import sys
from pathlib import Path
from typing import Any

from ..config import Config
from ..ffmpeg import IS_WINDOWS

SERVICE = "ComedyLocal"                    # the internal name; also of the firewall rule
TITLE = "ComedyLocal"
ACCOUNT = rf"NT SERVICE\{SERVICE}"         # an account of its own, which may only do what a service must


def home() -> Path:
    """Settings, database and log. Everybody may read it, only administrators change it."""
    if not IS_WINDOWS:                     # the variable is for tests
        return Path(os.environ.get("COMEDYLOCAL_HOME") or program_dir()).absolute()
    # Windows is asked, not the environment: that one belongs to the user, and we may be administrator.
    path = ctypes.create_unicode_buffer(260)                                   # CSIDL_COMMON_APPDATA
    if ctypes.windll.shell32.SHGetFolderPathW(None, 0x23, None, 0, path):
        raise OSError("Windows does not say where its ProgramData folder is")
    return Path(path.value) / "ComedyLocal"


def system_tool(name: str) -> str:
    """From Windows' own folder, never from wherever we happen to have been started."""
    path = ctypes.create_unicode_buffer(260)
    ctypes.windll.kernel32.GetSystemDirectoryW(path, len(path))
    return str(Path(path.value) / name)


def config_file() -> Path:
    return home() / "config.toml"


def state_dir() -> Path:
    """The only folder here in which the service may write."""
    return home() / "data"


def problem_file() -> Path:
    """Why the service could not start, in words; missing if all is well."""
    return state_dir() / "problem.txt"


def shares_file() -> Path:
    """Names and passwords for network folders, encrypted; ordinary users cannot read it."""
    return home() / "shares.json"


def windows_file() -> Path:
    """What was chosen about Windows itself: firewall, starting with it."""
    return home() / "windows.json"


def windows_settings() -> dict[str, Any]:
    known = {"firewall": "private", "automatic": True, "servers": {}, "applied": None}
    try:
        stored = json.loads(windows_file().read_text(encoding="utf-8"))
        return known | {key: stored[key] for key in known if key in stored}
    except (OSError, ValueError, TypeError):
        return known


def applied(config: Config) -> dict[str, Any]:
    """What the firewall and the permissions of folders were last set for."""
    return {"port": config.server.port, "folders": config.library.media_dirs}


def unapplied(config: Config) -> bool:
    last = windows_settings()["applied"]
    return bool(last) and (last["port"] != config.server.port
                           or not set(config.library.media_dirs) <= set(last["folders"]))


def result_file() -> Path:
    """What the last change made as administrator has to say."""
    return home() / "last-change.json"


def program_dir() -> Path:
    """The installed folder, with ComedyLocal.exe, or the project."""
    return Path(__file__).resolve().parents[2]


def bundled(tool: str) -> str:
    """The FFmpeg that was installed together with us, or "" if there is none."""
    file = program_dir() / "ffmpeg" / f"{tool}.exe"
    return str(file) if file.is_file() else ""


def command(name: str) -> list[str]:
    """Starts "ComedyLocal" (the app) or "ComedyLocalService"."""
    executable = program_dir() / f"{name}.exe"
    if executable.is_file():
        return [str(executable)]
    module = "service" if name.endswith("Service") else "app"
    return [sys.executable, "-m", f"comedylocal.desktop.{module}"]


def service_sid(name: str = SERVICE) -> str:
    """The identity of a service in permissions: made from its name, so it needs no question."""
    digest = hashlib.sha1(name.upper().encode("utf-16-le")).digest()
    return "S-1-5-80-" + "-".join(map(str, struct.unpack("<5I", digest)))
