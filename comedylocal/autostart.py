"""``--autostart``: run with the computer, through systemd or the Windows Task Scheduler."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape

from .config import Config, ConfigError
from .ffmpeg import IS_WINDOWS

NAME = "ComedyLocal"
PROJECT = Path(__file__).resolve().parent.parent
UNIT = Path("/etc/systemd/system/comedylocal.service")
MARK = "Written by ComedyLocal"


def systemd_unit(config_file: Path, data_dir: Path, user: str, groups: list[str]) -> str:
    def quoted(value: object) -> str:
        text = str(value).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
        return f'"{text}"'

    command = f"{quoted(sys.executable)} -m comedylocal --config {quoted(config_file)}".replace("$", "$$")
    return f"""\
# {MARK}: ./start.sh install-service writes it again.
[Unit]
Description=ComedyLocal TV channel
Wants=network-online.target
After=network-online.target
# Never give up, no matter how often it had to be started again.
StartLimitIntervalSec=0

[Service]
User={user}
WorkingDirectory={str(PROJECT).replace("%", "%%")}
ExecStart={command}
Restart=always
RestartSec=5
# 2 = wrong settings or no FFmpeg, which restarting does not fix.
RestartPreventExitStatus=2
TimeoutStopSec=20
# Access to the graphics card for hardware encoding.
SupplementaryGroups={" ".join(groups)}
NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths={quoted(data_dir)}
PrivateTmp=true

[Install]
WantedBy=multi-user.target
"""


def windows_task(config_file: Path, user: str) -> str:
    # The trigger repeats: if the server ever ends, it is started again within five minutes.
    # Priority 5 is normal; without it a task gets less processor time than other programs.
    return f"""\
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers>
    <BootTrigger>
      <Enabled>true</Enabled>
      <Repetition><Interval>PT5M</Interval></Repetition>
    </BootTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{escape(user)}</UserId>
      <LogonType>S4U</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>5</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(sys.executable)}</Command>
      <Arguments>-m comedylocal --config "{escape(str(config_file))}"</Arguments>
      <WorkingDirectory>{escape(str(PROJECT))}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


class NotAllowed(ConfigError):
    """The password was not given."""


# Everything that needs the administrator in one go, so that the desktop asks only once.
AT_ONCE = ('install -m 644 "$1" "$2" && systemctl daemon-reload && '
           'systemctl enable "$3" && systemctl restart "$3"')


def _run_in_window(file: Path) -> None:
    command = ["sh", "-c", AT_ONCE, "comedylocal", str(file), str(UNIT), UNIT.name]
    if os.geteuid():
        command.insert(0, "pkexec")
    try:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace")
    except OSError as exc:
        raise ConfigError(f"The service could not be set up: {exc}\n"
                          "  In a terminal it is:  ./start.sh install-service") from None
    if command[0] == "pkexec" and done.returncode in (126, 127):
        raise NotAllowed("The service was not set up: the system did not get your password.")
    if done.returncode:
        raise ConfigError(f"The service could not be set up: {done.stderr.strip()}")


def _run(commands: list[list[str]], hint: str) -> None:
    for command in commands:
        try:
            subprocess.run(command, check=True)
        except (OSError, subprocess.CalledProcessError) as exc:
            raise ConfigError(f"Automatic start could not be set up: {exc}\n  Hint: {hint}") from None


def install(config: Config, config_file: Path, in_window: bool = False) -> None:
    """Register the server and start it. Asks for the administrator's password on Linux, in the
    terminal or in a window."""
    config_file = config_file.resolve()
    with tempfile.TemporaryDirectory(prefix="comedylocal-") as folder:
        if IS_WINDOWS:
            file = Path(folder) / "task.xml"
            user = f"{os.environ.get('USERDOMAIN', '.')}\\{os.environ.get('USERNAME', '')}"
            file.write_text(windows_task(config_file, user), encoding="utf-16")
            _run([
                ["schtasks", "/Create", "/F", "/TN", NAME, "/XML", str(file)],
                ["schtasks", "/Run", "/TN", NAME],
            ], "open PowerShell with *Run as administrator* and try again.")
            undo = f"schtasks /Delete /TN {NAME}"
        else:
            if not Path("/run/systemd/system").is_dir():
                raise ConfigError("Automatic start needs systemd, which this computer does not use.")
            if UNIT.exists() and MARK not in UNIT.read_text(encoding="utf-8", errors="replace"):
                raise ConfigError(f"{UNIT} was not written by ComedyLocal, so it is left as it is.\n"
                                  "  Remove it first if you do not need it.")
            import grp
            import pwd

            root = os.geteuid() == 0
            # For root, whoever owns the data: the service must be able to write there.
            user = pwd.getpwuid(config.data_dir.stat().st_uid if root else os.geteuid()).pw_name
            known = {group.gr_name for group in grp.getgrall()}
            groups = [name for name in ("video", "render") if name in known]
            file = Path(folder) / UNIT.name
            file.write_text(systemd_unit(config_file, config.data_dir.resolve(), user, groups), encoding="utf-8")
            if in_window:
                return _run_in_window(file)
            sudo = [] if root else ["sudo"]
            _run([
                [*sudo, "install", "-m", "644", str(file), str(UNIT)],
                [*sudo, "systemctl", "daemon-reload"],
                [*sudo, "systemctl", "enable", UNIT.name],
                [*sudo, "systemctl", "restart", UNIT.name],
            ], "this user must be allowed to use sudo.")
            undo = "./start.sh uninstall-service\nOther commands: ./start.sh status, logs, stop, start, restart"
    print(f"{NAME} is running and will start with the computer.\n"
          f"If it is also open in another window, close that one.\nTo undo: {undo}")
