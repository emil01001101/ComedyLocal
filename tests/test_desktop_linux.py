"""The app's way to systemd, with stand-ins for systemctl and pkexec: nothing is installed."""

import os
import sys

import pytest

pytest.importorskip("tomlkit")
if sys.platform == "win32":
    pytest.skip("only on Linux", allow_module_level=True)

from comedylocal import autostart  # noqa: E402
from comedylocal.desktop import changes, channel_api, form, linux, places  # noqa: E402
from comedylocal.desktop.backend import BackendError, Cancelled  # noqa: E402

SYSTEMCTL = """
case "$1" in
    show) cat "$UNIT_STATE" ;;
    *) if [ -e "$REFUSED" ]; then echo "Failed to $1 comedylocal.service: Access denied" >&2; exit 4; fi ;;
esac
"""


class Computer:
    def __init__(self, folder):
        self.bin, self.calls, self.unit = folder / "bin", folder / "calls", folder / "unit"
        self.refused = folder / "refused"
        self.bin.mkdir()
        self.calls.write_text("")
        self.command("systemctl", SYSTEMCTL)
        self.command("pkexec", 'if [ -e "$REFUSED" ]; then exit 126; fi')
        self.command("xdg-open")
        self.is_now("not-found", "inactive")

    def command(self, name, body=""):
        file = self.bin / name
        file.write_text(f'#!/bin/sh\necho "{name} $*" >>"$CALLS"\n{body}\n')
        file.chmod(0o755)

    def is_now(self, load, active, sub="", file=""):
        self.unit.write_text(f"LoadState={load}\nActiveState={active}\nSubState={sub}\nUnitFileState={file}\n")

    def called(self):
        """What was asked for since the last time, without the questions about the state."""
        calls = [call for call in self.calls.read_text().splitlines() if not call.startswith("systemctl show")]
        self.calls.write_text("")
        return calls


@pytest.fixture
def computer(tmp_path, monkeypatch):
    computer = Computer(tmp_path)
    for name, value in {"PATH": f"{computer.bin}:{os.environ['PATH']}", "CALLS": computer.calls,
                        "UNIT_STATE": computer.unit, "REFUSED": computer.refused,
                        "COMEDYLOCAL_HOME": tmp_path / "home"}.items():
        monkeypatch.setenv(name, str(value))
    (tmp_path / "media").mkdir()
    places.home().mkdir()
    monkeypatch.setattr(autostart, "UNIT", tmp_path / "comedylocal.service")
    monkeypatch.setattr(channel_api, "ask", lambda *_: None)
    return computer


@pytest.fixture
def backend(computer, tmp_path):
    changes.write(places.config_file(), f"# mine\n[library]\nmedia_dirs = ['{tmp_path / 'media'}']\n")
    return linux.LinuxBackend()


@pytest.mark.parametrize("unit, service, mood", [
    (("not-found", "inactive"), "stopped", "off"),
    (("loaded", "active", "running", "enabled"), "running", "waiting"),
    (("loaded", "activating", "auto-restart", "enabled"), "starting", "waiting"),
    (("loaded", "deactivating"), "stopping", "waiting"),
    (("loaded", "failed", "failed", "enabled"), "stopped", "problem"),
])
def test_the_state_of_the_service(computer, backend, unit, service, mood):
    computer.is_now(*unit)
    look = backend.look()
    assert (look.service, look.mood) == (service, mood)


def test_the_log_says_why_it_failed(computer, backend):
    computer.is_now("loaded", "failed", "failed", "enabled")
    assert "journalctl" in backend.look().problem
    places.state_dir().mkdir()
    (places.state_dir() / "comedylocal.log").write_text(
        "2026-01-01 10:00:00 ERROR   Something older\n"
        "2026-01-01 11:00:00 ERROR   FFmpeg was not found.\n  Install it.\n"
        "2026-01-01 11:00:00 INFO    Stopping\n")
    assert backend.look().problem == "FFmpeg was not found.\n  Install it."


def test_the_first_folder_sets_up_the_service(computer, tmp_path, monkeypatch):
    backend = linux.LinuxBackend()
    assert not places.config_file().exists() and backend.look().mood == "setup"
    monkeypatch.setattr(sys, "executable", "true")                # the check of the settings and FFmpeg
    notes = backend.apply({"config": {"library": {"media_dirs": [str(tmp_path / "media")]}}, "start": True})
    assert not any("did not work" in note for note in notes)
    assert "# " in places.config_file().read_text() and backend.look().folders == 1
    asked, = [call for call in computer.called() if call.startswith("pkexec")]
    assert "systemctl enable" in asked and str(autostart.UNIT) in asked and "sudo" not in asked


def test_saving_restarts_the_service(computer, backend):
    computer.is_now("loaded", "active", "running", "enabled")
    assert backend.apply({"config": {"server": {"port": 9000}}, "start": True}) == []
    assert computer.called() == ["systemctl restart comedylocal.service"]
    assert backend.config()[1].server.port == 9000 and "# mine" in places.config_file().read_text()
    assert backend.apply({"windows": {"automatic": False}}) == []
    assert computer.called() == ["systemctl disable comedylocal.service"]
    computer.is_now("loaded", "active", "running", "disabled")
    assert backend.windows_settings()["automatic"] is False


def test_another_place_for_the_data_needs_another_unit(computer, backend, monkeypatch):
    computer.is_now("loaded", "active", "running", "enabled")
    monkeypatch.setattr(sys, "executable", "true")
    assert backend.apply({"config": {"server": {"data_dir": "elsewhere"}}, "start": True}) == []
    assert [call.split()[0] for call in computer.called()] == ["pkexec"]


def test_wrong_settings_are_not_saved(computer, backend):
    before = places.config_file().read_text()
    with pytest.raises(BackendError, match=r"\[server\] port"):
        backend.apply({"config": {"server": {"port": 0}}, "start": True})
    assert places.config_file().read_text() == before and not computer.called()


def test_no_password(computer, backend, monkeypatch):
    computer.refused.touch()
    computer.is_now("loaded", "active", "running", "enabled")
    with pytest.raises(Cancelled):
        backend.stop()
    note, = backend.apply({"config": {"server": {"port": 9000}}, "start": True})
    assert "are saved" in note and backend.config()[1].server.port == 9000
    computer.is_now("not-found", "inactive")
    monkeypatch.setattr(sys, "executable", "true")
    with pytest.raises(Cancelled):
        backend.start()


def test_a_channel_started_in_a_terminal(computer, backend, monkeypatch):
    monkeypatch.setattr(channel_api, "ask", lambda *_: {"now": {"title": ""}, "viewers": {"total": 1}})
    assert backend.look().mood == "on air"
    for action in (backend.stop, backend.restart):
        with pytest.raises(BackendError, match="Ctrl"):
            action()
    assert not computer.called()


def test_another_port_while_it_runs_in_a_terminal(computer, backend, monkeypatch):
    port = backend.config()[1].server.port
    monkeypatch.setattr(channel_api, "ask", lambda config, *_: {"now": None} if config.server.port == port else None)
    notes = backend.apply({"config": {"server": {"port": port + 1}}, "start": True})
    assert "Ctrl+C" in notes[0] and not computer.called()
    assert backend.config()[1].server.port == port + 1 and backend.look().service == "running"
    monkeypatch.setattr(channel_api, "ask", lambda *_: None)
    assert backend.look().service == "stopped"


def test_a_broken_file_is_not_a_missing_folder(computer, backend):
    places.config_file().write_text("[library\n", encoding="utf-8")
    look = linux.LinuxBackend().look()
    assert look.mood == "problem" and "line 1" in look.detail


def test_only_what_exists_on_linux_is_offered():
    fields = {field.name for page in form.pages(False) for group in page.groups for field in group.fields}
    everything = {field.name for page in form.pages(True) for group in page.groups for field in group.fields}
    assert everything - fields == {("windows", "firewall"), ("server", "keep_awake")}


def test_the_menu_entry(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(sys, "executable", '/home/me/100% "TV"/python')
    assert linux.main(["install"]) == 0
    menu, start = tmp_path / "data/applications/comedylocal.desktop", tmp_path / "config/autostart/comedylocal.desktop"
    assert r'Exec="/home/me/100%% \\"TV\\"/python" -m comedylocal.desktop.app' in menu.read_text()
    assert "--tray\n" in start.read_text() and "--tray" not in menu.read_text()
    assert linux.main(["uninstall"]) == 0 and not menu.exists() and not start.exists()
    assert linux.main([]) == 2 and "install" in capsys.readouterr().err
