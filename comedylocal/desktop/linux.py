"""The app on a Linux desktop: the channel is a systemd service, and the settings belong to the user.

    python -m comedylocal.desktop.linux check       can windows be shown here?
    python -m comedylocal.desktop.linux install     put the app in the menu, and its icon in the panel
    python -m comedylocal.desktop.linux uninstall
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from .. import autostart
from ..config import Config, ConfigError, load
from . import changes, channel_api, places
from .backend import Backend, BackendError, Cancelled
from .status import Snapshot

UNIT = autostart.UNIT.name
BY_HAND = "The channel was started in a terminal, not as a service. End it there with Ctrl+C."


def run(*command: str, timeout: float = 180) -> subprocess.CompletedProcess[str]:
    """Without a terminal, so that the desktop asks for a password in a window of its own."""
    try:
        return subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=timeout,
            env=os.environ | {"LC_ALL": "C"}, cwd=places.program_dir())
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BackendError(f"{command[0]} did not work: {exc}") from None


def last_error(log: str) -> str:
    """What the log says at last about something that went wrong; it may have several lines."""
    found: list[str] = []
    reading = False
    for line in log.splitlines():
        level = line[20:28].strip()
        if level in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
            reading = level in ("ERROR", "CRITICAL")
            if reading:
                found = [line[28:].strip()]
        elif reading:
            found.append(line)
    return "\n".join(found).strip()


class LinuxBackend(Backend):
    windows = False
    asks = "The system may ask for your password."
    _by_hand: Config | None = None         # of a channel in a terminal, if the file says otherwise by now

    def text(self) -> str:
        if not places.config_file().exists():
            from ..__main__ import EXAMPLE
            return EXAMPLE.read_text(encoding="utf-8")
        return super().text()

    def _unit(self) -> dict[str, str]:
        try:
            said = run("systemctl", "show", UNIT, "--property=LoadState,ActiveState,SubState,UnitFileState", timeout=10)
        except BackendError:                                      # a system without systemd
            return {}
        return dict(line.split("=", 1) for line in said.stdout.splitlines() if "=" in line)

    def _installed(self) -> bool:
        return self._unit().get("LoadState") == "loaded"

    def windows_settings(self) -> dict[str, Any]:
        unit = self._unit()
        automatic = unit.get("LoadState") != "loaded" or unit.get("UnitFileState") == "enabled"
        return {"firewall": "private", "automatic": automatic, "servers": {}}

    def state(self) -> str:
        return {"active": "running", "reloading": "running", "activating": "starting", "deactivating": "stopping",
                }.get(self._unit().get("ActiveState", ""), "stopped")

    def look(self) -> Snapshot:
        look = super().look()
        if look.service == "stopped":
            try:                                                  # perhaps ./start.sh runs in a terminal
                look.answer = self._in_terminal()
            except ConfigError:
                pass
            if look.answer:
                look.service = "running"
        if not look.answer and not look.problem:
            unit = self._unit()
            if unit.get("ActiveState") == "failed" or unit.get("SubState") == "auto-restart":
                look.problem = self._why()
        return look

    def _why(self) -> str:
        try:
            with open(self.log_file(), "rb") as stream:
                stream.seek(max(0, self.log_file().stat().st_size - 50_000))
                found = last_error(stream.read().decode("utf-8", "replace"))
        except OSError:
            found = ""
        return found or f"The system says why in:  journalctl -u {UNIT}"

    def _systemctl(self, action: str) -> None:
        done = run("systemctl", action, UNIT)
        if done.returncode:
            said = done.stderr.strip()
            if any(words in said for words in ("Access denied", "authentication required", "not authorized")):
                raise Cancelled("Nothing was changed: the system did not get your password.")
            raise BackendError(said or f"systemctl {action} did not work.")

    def start(self) -> None:
        if self._installed():
            self._systemctl("start")
        else:
            self._install()

    def stop(self) -> None:
        self._only_service()
        self._systemctl("stop")

    def restart(self) -> None:
        self._only_service()
        self._systemctl("restart")

    def _only_service(self) -> None:
        if self.state() == "stopped" and self._in_terminal():
            raise BackendError(BY_HAND)

    def _in_terminal(self) -> dict[str, Any] | None:
        """What a channel says that is not the service; its port may have been changed since it began."""
        config = self.config()[1]
        if answer := channel_api.ask(config, "/api/status"):
            self._by_hand = config
        elif self._by_hand:
            answer = channel_api.ask(self._by_hand, "/api/status")
            if not answer:
                self._by_hand = None
        return answer

    def _install(self) -> None:
        """The first start, or a new place for the data: what "./start.sh install-service" does."""
        file = places.config_file()
        done = run(sys.executable, "-m", "comedylocal", "--config", str(file), "--check")
        if done.returncode:
            raise BackendError(done.stderr.strip() or "The settings could not be checked.")
        try:
            autostart.install(load(file), file, in_window=True)
        except autostart.NotAllowed as exc:
            raise Cancelled(str(exc)) from None
        except ConfigError as exc:
            raise BackendError(str(exc)) from None

    def apply(self, request: dict[str, Any]) -> list[str]:
        before = self.config()[1].data_dir
        text = changes.edit(self.text(), request.get("config", {}))
        if problems := changes.check(text, places.home()):
            raise BackendError("\n".join(problems))
        file = places.config_file()
        if request.get("start") and self.state() == "stopped":
            self._in_terminal()                                   # remembered with the port it has now
        try:
            changes.write(file, text)
        except OSError as exc:
            raise BackendError(f"Cannot write {file}: {exc.strerror}") from None
        notes = []
        try:
            if request.get("start"):
                self._only_service()
                # The service may write only where its unit says.
                new = not self._installed()
                if new or self.config()[1].data_dir != before:
                    self._install()
                else:
                    self._systemctl("restart")
                if new and firewall_is_on():
                    port = self.config()[1].server.port
                    notes.append("The firewall ufw is on. If televisions cannot connect, allow your own network, for "
                                 f"example:  sudo ufw allow from 192.168.0.0/16 to any port {port} proto tcp")
            automatic = request.get("windows", {}).get("automatic")
            if automatic is not None and self._installed() and automatic != self.windows_settings()["automatic"]:
                self._systemctl("enable" if automatic else "disable")
        except BackendError as exc:
            notes.append(f"The settings are saved, but the rest did not work.\n{exc}")
        return notes

    def edit_file(self) -> None:
        file = places.config_file()
        if not file.exists():
            changes.write(file, self.text())
        if run("xdg-open", str(file), timeout=30).returncode:
            raise BackendError(f"Open it with an editor: {file}")


def firewall_is_on(file: Path = Path("/etc/ufw/ufw.conf")) -> bool:
    try:
        return "enabled=yes" in file.read_text(encoding="utf-8").lower()
    except OSError:
        return False


def entry(*options: str) -> str:
    """A menu entry, by the rules of freedesktop.org."""
    def text(value: object) -> str:
        return str(value).replace("\\", "\\\\")

    def quoted(value: str) -> str:
        for letter in '\\"`$':
            value = value.replace(letter, "\\" + letter)
        return f'"{value}"'.replace("%", "%%")

    command = " ".join([quoted(sys.executable), "-m", "comedylocal.desktop.app", *options])
    return f"""\
[Desktop Entry]
Type=Application
Name=ComedyLocal
Comment=Look after your TV channel
Exec={text(command)}
Path={text(places.program_dir())}
Icon={text(Path(__file__).parent / "images" / "app.png")}
Terminal=false
Categories=AudioVideo;Video;TV;
StartupWMClass=comedylocal
"""


def entries() -> dict[Path, str]:
    home = Path.home()
    data = Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share")
    settings = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    return {data / "applications/comedylocal.desktop": entry(),
            settings / "autostart/comedylocal.desktop": entry("--tray")}


def main(arguments: list[str]) -> int:
    match arguments:
        case ["check"]:
            from PySide6.QtWidgets import QApplication      # ends the program if there is no way
            QApplication([])
        case ["install"]:
            for file, content in entries().items():
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(content, encoding="utf-8")
        case ["uninstall"]:
            for file in entries():
                file.unlink(missing_ok=True)
        case _:
            print(__doc__, file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
