"""Starting with the computer. Nothing is installed here; only the descriptions are checked."""

import shutil
import subprocess
import xml.etree.ElementTree as ElementTree
from pathlib import Path

import pytest

from comedylocal import autostart
from comedylocal.config import Config, ConfigError


@pytest.mark.skipif(not shutil.which("systemd-analyze"), reason="needs systemd")
def test_systemd_accepts_the_service(tmp_path):
    folder = tmp_path / "Seriale 100% $HOME"
    folder.mkdir()
    file = tmp_path / "comedylocal.service"
    file.write_text(autostart.systemd_unit(folder / "config.toml", folder, "root", []), encoding="utf-8")
    result = subprocess.run(["systemd-analyze", "verify", str(file)], capture_output=True, text=True)
    assert "comedylocal" not in result.stderr


def test_the_windows_task_is_well_formed():
    task = ElementTree.fromstring(
        autostart.windows_task(Path("C:/Tom & Jerry/config.toml"), "PC\\Ana").split("\n", 1)[1])
    names = {element.tag.split("}")[1]: element.text for element in task.iter()}
    assert "Tom & Jerry" in names["Arguments"] and names["UserId"] == "PC\\Ana"
    assert names["ExecutionTimeLimit"] == "PT0S"         # never stopped for running too long


def test_the_service_never_gives_up():
    unit = autostart.systemd_unit(Path("/app/config.toml"), Path("/app/data"), "me", ["video"]).splitlines()
    assert {"Restart=always", "StartLimitIntervalSec=0", "RestartPreventExitStatus=2",
            "WantedBy=multi-user.target", "User=me"} <= set(unit)


@pytest.mark.skipif(not Path("/run/systemd/system").is_dir(), reason="needs systemd")
def test_a_service_of_somebody_else_is_left_alone(tmp_path, monkeypatch):
    unit = tmp_path / "comedylocal.service"
    unit.write_text("[Unit]\n")
    commands = []
    monkeypatch.setattr(autostart, "UNIT", unit)
    monkeypatch.setattr(autostart, "_run", lambda all_commands, hint: commands.extend(all_commands))
    config = Config(base_dir=tmp_path)
    config.data_dir.mkdir(parents=True)
    with pytest.raises(ConfigError, match="not written by ComedyLocal"):
        autostart.install(config, tmp_path / "config.toml")
    assert not commands
    unit.write_text(f"# {autostart.MARK}\n")
    autostart.install(config, tmp_path / "config.toml")
    assert [command[-1] for command in commands][1:] == ["daemon-reload", unit.name, unit.name]
