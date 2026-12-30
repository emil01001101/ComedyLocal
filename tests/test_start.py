"""start.sh, with stand-ins for sudo, systemctl, apt-get and python: nothing is installed."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="start.bat is used there")
SCRIPT = Path(__file__).parent.parent / "start.sh"
OURS = "# Written by ComedyLocal"

PYTHON = """
case "$*" in
    *version_info*) exit ${OLD_PYTHON:-0} ;;
    *ensurepip*) [ -e "$BIN/venv-installed" ] ;;
    *"-m venv"*) mkdir -p .venv/bin; cp "$0" .venv/bin/python ;;
    *) exit 0 ;;
esac
"""
SYSTEMCTL = """
case "$1" in
    cat) [ -n "$SERVICE_FILE" ] && echo "$SERVICE_FILE" ;;
    is-active) [ -n "$ACTIVE" ] ;;
esac
"""


class Computer:
    """A folder with start.sh, and a PATH on which only harmless commands exist."""

    def __init__(self, folder: Path):
        self.app, self.bin, self.calls = folder / "app", folder / "bin", folder / "calls"
        self.app.mkdir()
        self.bin.mkdir()
        shutil.copy(SCRIPT, self.app)
        for name in ("sh", "cat", "cp", "dirname", "grep", "mkdir", "stat", "touch", "tr"):
            (self.bin / name).symlink_to(shutil.which(name))
        self.command("python3", PYTHON)
        self.command("sudo", '"$@"')
        self.command("systemctl", SYSTEMCTL)
        self.command("journalctl")
        self.command("rm")
        self.command("id", '[ "$1" = -u ] && echo 1000 || echo "me adm"')
        self.command("apt-get", 'case "$*" in *python3-venv*) touch "$BIN/venv-installed" ;; esac')

    def command(self, name: str, body: str = "") -> None:
        file = self.bin / name
        file.write_text(f'#!/bin/sh\necho "{name} $*" >>"$CALLS"\n{body}\n', encoding="utf-8")
        file.chmod(0o755)

    def start(self, *arguments: str, pi: str = "", **variables: str) -> tuple[int, str, list[str]]:
        model = self.app.parent / "model"
        model.write_bytes(pi.encode() + b"\0")
        self.calls.write_text("")
        done = subprocess.run(
            [str(self.app / "start.sh"), *arguments], capture_output=True, text=True, timeout=20,
            env={"PATH": str(self.bin), "BIN": str(self.bin), "CALLS": str(self.calls),
                 "PI_MODEL_FILE": str(model), "HOME": str(self.app), **variables})
        return done.returncode, done.stdout + done.stderr, [
            call.strip() for call in self.calls.read_text().splitlines()]


@pytest.fixture
def computer(tmp_path):
    return Computer(tmp_path)


def test_manual_start_passes_the_options_on(computer):
    code, _, calls = computer.start("--check", "--config", "my file.toml")
    assert code == 0 and calls[-1] == "python3 -m comedylocal --check --config my file.toml"
    assert any("pip install" in call for call in calls)
    assert not any(call.startswith(("sudo", "apt-get")) for call in calls)      # only on a Raspberry Pi


def test_manual_start_beside_the_service(computer):
    code, text, calls = computer.start(SERVICE_FILE=OURS, ACTIVE="1")
    assert code == 1 and "./start.sh stop" in text and not any("-m comedylocal" in call for call in calls)
    code, text, calls = computer.start()
    assert code == 0 and "install-service" in text and calls[-1] == "python3 -m comedylocal"


def test_install_and_control_the_service(computer):
    for _ in range(2):                                   # twice is as good as once
        code, _, calls = computer.start("install-service", "--media", "/shows")
        assert code == 0 and calls[-1] == "python3 -m comedylocal --autostart --media /shows"
    for word in ("start", "stop", "restart"):
        code, _, calls = computer.start(word, SERVICE_FILE=OURS)
        assert code == 0 and calls[-2:] == [f"sudo systemctl {word} comedylocal", f"systemctl {word} comedylocal"]
    assert computer.start("status", SERVICE_FILE=OURS)[2][-1] == "systemctl --no-pager status comedylocal"
    assert computer.start("logs", SERVICE_FILE=OURS)[2][-1] == "journalctl -u comedylocal -n 100"
    for word in ("start", "status", "logs", "uninstall-service"):
        code, text, _ = computer.start(word)
        assert code == 1 and "not installed" in text


def test_uninstall_removes_only_our_service(computer):
    code, _, calls = computer.start("uninstall-service", SERVICE_FILE=OURS)
    assert code == 0
    assert [c for c in calls if c.startswith("sudo")] == [
        "sudo systemctl disable --now comedylocal",
        "sudo rm -f /etc/systemd/system/comedylocal.service",
        "sudo systemctl daemon-reload",
    ]
    code, text, calls = computer.start("uninstall-service", SERVICE_FILE="[Unit]")
    assert code == 1 and "left as it is" in text and not any(c.startswith("sudo") for c in calls)


@pytest.mark.parametrize("pi", ["Raspberry Pi 4 Model B Rev 1.5", "Raspberry Pi 5 Model B Rev 1.0"])
def test_raspberry_pi_installs_what_is_missing_once(computer, pi):
    code, text, calls = computer.start(pi=pi)
    assert code == 0 and pi in text
    assert "sudo apt-get install -y ffmpeg python3-venv" in calls
    assert not any("apt-get" in call for call in computer.start(pi=pi)[2])


def test_clear_messages(computer):
    code, text, _ = computer.start(OLD_PYTHON="1", pi="Raspberry Pi 4 Model B")
    assert code == 1 and "3.11" in text and "Bookworm" in text
    code, text, _ = computer.start("instal")
    assert code == 1 and "Unknown command: instal" in text and "install-service" in text
    (computer.bin / "systemctl").unlink()
    code, text, _ = computer.start("install-service")
    assert code == 1 and "systemd" in text


def test_the_app_needs_a_desktop(computer):
    code, text, calls = computer.start("app")
    assert code == 1 and "config.toml" in text and not calls


def test_the_app_is_added_to_the_menu_and_opened(computer):
    (computer.bin / "nohup").symlink_to(shutil.which("nohup"))
    code, text, calls = computer.start("app", DISPLAY=":0")
    assert code == 0 and "in your menu" in text
    assert "python3 -m comedylocal.desktop.linux install" in calls
    assert "sudo apt-get install -y ffmpeg python3-venv" in calls
    for name in ("ffmpeg", "ffprobe"):
        computer.command(name)
    code, _, calls = computer.start("app", DISPLAY=":0")           # nothing is missing any more
    assert code == 0 and not any(call.startswith(("sudo", "python3 -m pip")) for call in calls)


def test_the_app_says_what_is_missing(computer):
    computer.command("python3", PYTHON.replace("*) exit 0", '*PySide6*|*"-r requirements-app"*) exit 1 ;;\n    *) exit 0'))
    code, text, calls = computer.start("app", DISPLAY=":0")
    assert code == 1 and "does not exist for this system" in text
    assert not any("desktop.linux install" in call for call in calls)


def test_uninstall_app_without_an_app(computer):
    computer.start("setup")
    computer.command("python3", PYTHON.replace("*) exit 0", '*tomlkit*) exit 1 ;;\n    *) exit 0'))
    (computer.app / ".venv/bin/python").write_bytes((computer.bin / "python3").read_bytes())
    code, text, _ = computer.start("uninstall-app")
    assert code == 1 and "There is no app here" in text


def test_uninstall_app(computer):
    computer.start("setup")
    assert computer.start("uninstall-app")[0] == 0
