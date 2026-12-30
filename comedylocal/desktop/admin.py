"""Everything that needs an administrator. The app starts this program with Windows' question
"Do you want to allow this app to make changes?", and the installer without it.

    ComedyLocal.exe --admin install
    ComedyLocal.exe --admin uninstall
    ComedyLocal.exe --admin apply FILE SHA256
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pywintypes
import win32api
import win32con
import win32security
import win32service

from ..__main__ import EXAMPLE
from ..config import ConfigError
from . import changes, control, places, shares

log = logging.getLogger(__name__)

DESCRIPTION = "Your shows as a live TV channel in your home network."
FIREWALL = ("off", "private", "all")
SYSTEM, ADMINISTRATORS, USERS = "S-1-5-18", "S-1-5-32-544", "S-1-5-32-545"
# What Windows gives every service, plus: whoever is signed in here (IU) may start and stop it.
RIGHTS = ("D:(A;;CCLCSWRPWPDTLOCRRC;;;SY)(A;;CCDCLCSWRPWPDTLOCRSDRCWDWO;;;BA)"
          "(A;;CCLCSWRPWPLOCRRC;;;IU)(A;;CCLCSWLOCRRC;;;SU)")
# Whoever has one of these may read what is allowed to them; the service has them all.
_EVERY_SERVICE = {"S-1-1-0", "S-1-5-11", "S-1-5-6", USERS}


def _run(*command: str, may_fail: bool = False) -> None:
    result = subprocess.run(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode and not may_fail:
        said = result.stdout.decode("mbcs", "replace").strip()
        raise ConfigError(f"{Path(command[0]).name} failed: {said or result.returncode}")


# --- folders -------------------------------------------------------------------------------

def _prepare_home() -> None:
    home, data = places.home(), places.state_dir()
    if home.exists() and not _ours(home):
        # Every user may create folders in ProgramData, and could have prepared this one, with
        # settings that make the service run a program of theirs.
        home.rename(home.with_name(f"{home.name}.old-{int(time.time())}"))
    if not home.exists():
        home.mkdir(mode=0o700)                           # closed from its first moment
    data.mkdir(exist_ok=True)
    # Not inherited: otherwise every user could put files here that the service then trusts.
    _run(places.system_tool("icacls.exe"), str(home), "/inheritance:r", "/grant:r",
         f"*{SYSTEM}:(OI)(CI)F", f"*{ADMINISTRATORS}:(OI)(CI)F", f"*{USERS}:(OI)(CI)RX", "/Q")
    _allow_writing(data)
    if not places.config_file().exists():
        changes.write(places.config_file(), EXAMPLE.read_text(encoding="utf-8"))


def _ours(home: Path) -> bool:
    """Made by an administrator or Windows, and a real folder?"""
    if home.is_symlink() or home.is_junction():
        return False
    owner = win32security.GetNamedSecurityInfo(
        str(home), win32security.SE_FILE_OBJECT, win32security.OWNER_SECURITY_INFORMATION,
    ).GetSecurityDescriptorOwner()
    if win32security.ConvertSidToStringSid(owner) in (SYSTEM, ADMINISTRATORS):
        return True
    # Some computers give what an administrator makes to that person instead of the group.
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    return owner == win32security.GetTokenInformation(token, win32security.TokenUser)[0]


def _allow_writing(folder: Path) -> None:
    _run(places.system_tool("icacls.exe"), str(folder), "/grant", f"*{places.service_sid()}:(OI)(CI)M", "/Q")


def _readable(path: Path) -> bool:
    """Do the permissions of this folder or file let every service read it?"""
    access = win32security.GetNamedSecurityInfo(
        str(path), win32security.SE_FILE_OBJECT, win32security.DACL_SECURITY_INFORMATION,
    ).GetSecurityDescriptorDacl()
    if access is None:                                   # no permissions at all: everybody may
        return True
    allowed = _EVERY_SERVICE | {places.service_sid()}
    for index in range(access.GetAceCount()):
        (kind, flags), mask, sid = access.GetAce(index)[:3]
        if (kind == win32security.ACCESS_ALLOWED_ACE_TYPE and win32security.ConvertSidToStringSid(sid) in allowed
                and (mask & 0x1 or mask & 0x90000000)    # list the folder, or generic read / all
                and (flags & win32security.OBJECT_INHERIT_ACE or path.is_file())):
            return True
    return False


def _allow_reading(paths: list[Path]) -> list[str]:
    """What belongs to a single person, such as Videos, is closed to a service until it is let in."""
    notes = []
    for path in paths:
        if shares.share_of(str(path)):
            continue                                     # the server decides, by name and password
        try:
            if path.exists() and not _readable(path):
                below = "(OI)(CI)" if path.is_dir() else ""
                _run(places.system_tool("icacls.exe"), str(path), "/grant",
                     f"*{places.service_sid()}:{below}RX", "/Q", "/C")
        except (ConfigError, pywintypes.error, OSError) as exc:
            notes.append(f"The service may not be allowed to read {path}: {exc}")
    return notes


# --- the service ---------------------------------------------------------------------------

def _register(automatic: bool = True) -> None:
    path = subprocess.list2cmdline(places.command("ComedyLocalService"))
    if not path.startswith('"'):                         # a path with spaces and no quotes is a known trap
        path = f'"{path}"' if len(places.command("ComedyLocalService")) == 1 else path
    start = win32service.SERVICE_AUTO_START if automatic else win32service.SERVICE_DEMAND_START
    manager = win32service.OpenSCManager(None, None, win32service.SC_MANAGER_ALL_ACCESS)
    try:
        for attempt in range(20):
            try:
                service = win32service.CreateService(
                    manager, places.SERVICE, places.TITLE, win32service.SERVICE_ALL_ACCESS,
                    win32service.SERVICE_WIN32_OWN_PROCESS, start, win32service.SERVICE_ERROR_NORMAL,
                    path, None, 0, None, places.ACCOUNT, None)
                break
            except pywintypes.error as exc:
                if exc.winerror == 1073:                 # there from an earlier version
                    service = win32service.OpenService(manager, places.SERVICE, win32service.SERVICE_ALL_ACCESS)
                    win32service.ChangeServiceConfig(
                        service, win32service.SERVICE_WIN32_OWN_PROCESS, win32service.SERVICE_NO_CHANGE,
                        win32service.SERVICE_ERROR_NORMAL, path, None, 0, None, places.ACCOUNT, None, places.TITLE)
                    break
                if exc.winerror != 1072 or attempt == 19:  # being deleted; soon gone
                    raise
                time.sleep(0.5)
        try:
            win32service.ChangeServiceConfig2(service, win32service.SERVICE_CONFIG_DESCRIPTION, DESCRIPTION)
            again = win32service.SC_ACTION_RESTART
            win32service.ChangeServiceConfig2(service, win32service.SERVICE_CONFIG_FAILURE_ACTIONS, {
                "ResetPeriod": 86400, "RebootMsg": None, "Command": None,
                "Actions": [(again, 5_000), (again, 15_000), (again, 60_000)],      # the last one for ever
            })
            win32service.SetServiceObjectSecurity(
                service, win32security.DACL_SECURITY_INFORMATION,
                win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
                    RIGHTS, win32security.SDDL_REVISION_1))
        finally:
            win32service.CloseServiceHandle(service)
    finally:
        win32service.CloseServiceHandle(manager)


def _service(access: int, action: Callable[[Any], Any]) -> None:
    manager = win32service.OpenSCManager(None, None, win32service.SC_MANAGER_CONNECT)
    try:
        service = win32service.OpenService(manager, places.SERVICE, access)
        try:
            action(service)
        finally:
            win32service.CloseServiceHandle(service)
    finally:
        win32service.CloseServiceHandle(manager)


def _start_with_windows(automatic: bool) -> None:
    same = win32service.SERVICE_NO_CHANGE
    start = win32service.SERVICE_AUTO_START if automatic else win32service.SERVICE_DEMAND_START
    _service(win32service.SERVICE_CHANGE_CONFIG, lambda service: win32service.ChangeServiceConfig(
        service, same, start, same, None, None, 0, None, None, None, None))


# --- the firewall --------------------------------------------------------------------------

def _firewall(mode: str, port: int) -> None:
    netsh, rule = places.system_tool("netsh.exe"), f"name={places.SERVICE}"
    _run(netsh, "advfirewall", "firewall", "delete", "rule", rule, may_fail=True)
    if mode != "off":
        profile = "any" if mode == "all" else "private,domain"
        # Only for the same network, whatever the kind: never for the internet.
        _run(netsh, "advfirewall", "firewall", "add", "rule", rule, "dir=in", "action=allow", "protocol=TCP",
             f"localport={port}", f"profile={profile}", "remoteip=localsubnet",
             "description=Televisions and players in the home network can open the channel")


def _open_port(mode: str, port: int) -> list[str]:
    """Where another program looks after the firewall, Windows' own may be switched off."""
    try:
        _firewall(mode, port)
        return []
    except ConfigError as exc:
        return [f"The Windows firewall could not be set. If televisions cannot connect, allow port {port}. ({exc})"]


# --- commands ------------------------------------------------------------------------------

def install() -> None:
    _prepare_home()
    settings = places.windows_settings()
    _register(settings["automatic"])
    config, problems = changes.values(changes.read(places.config_file()), places.home())
    for note in _open_port(settings["firewall"], config.server.port) + _allow_reading(config.media_dirs):
        log.warning("%s", note)
    _remember(settings | {"applied": places.applied(config)})
    if not problems:                                     # an update: on air again at once
        control.start()


def uninstall() -> None:
    try:
        control.stop()
    finally:
        _firewall("off", 0)
        if control.state() != control.MISSING:
            _service(win32con.DELETE, win32service.DeleteService)


def apply(request: dict[str, Any]) -> list[str]:
    """Change what the app asks for; returns what did not work, in words."""
    if not isinstance(request, dict) or not all(
            isinstance(request.get(part, {}), dict) for part in ("config", "windows", "shares")) or not all(
            isinstance(content, dict) for content in request.get("config", {}).values()):
        raise ConfigError("The request is not one of this app")
    settings = places.windows_settings()
    chosen = settings | request.get("windows", {})
    if chosen.keys() != settings.keys() or chosen["firewall"] not in FIREWALL or not isinstance(
            chosen["automatic"], bool):
        raise ConfigError("Unknown Windows setting")
    text = changes.read(places.config_file())
    wanted = changes.edit(text, request.get("config", {}))
    accounts, file = request.get("shares"), places.shares_file()
    before = file.read_bytes() if file.exists() else b"{}"
    try:
        return _apply(request, text, wanted, chosen, accounts)
    except _Refused:
        if accounts:
            file.write_bytes(before)
        raise


class _Refused(ConfigError):
    """Before anything else was changed."""


def _apply(request: dict[str, Any], text: str, wanted: str, chosen: dict[str, Any],
           accounts: dict[str, Any] | None) -> list[str]:
    if accounts:
        places.shares_file().touch()                     # closed to others before anything is in it
        _run(places.system_tool("icacls.exe"), str(places.shares_file()), "/inheritance:r", "/grant:r",
             f"*{SYSTEM}:F", f"*{ADMINISTRATORS}:F", f"*{places.service_sid()}:R", "/Q")
        chosen["servers"] = shares.save(accounts)
        folders = changes.values(wanted, places.home())[0].library.media_dirs
        shares.connect(folders)                          # or a folder there would seem to be missing
    config, problems = changes.values(wanted, places.home())
    if problems:
        raise _Refused("\n".join(problems))
    if wanted != text:
        changes.write(places.config_file(), wanted)
    notes = _allow_reading(config.media_dirs + [
        config.resolve(file) for file in (config.logo.file, config.ident.file) if file])
    if config.data_dir != places.state_dir():
        config.data_dir.mkdir(parents=True, exist_ok=True)
        _allow_writing(config.data_dir)

    notes += _open_port(chosen["firewall"], config.server.port)
    if chosen["automatic"] != places.windows_settings()["automatic"]:
        _start_with_windows(chosen["automatic"])
    _remember(chosen | {"applied": places.applied(config)})
    if request.get("start"):
        control.restart()
    return notes


def _remember(settings: dict[str, Any]) -> None:
    places.windows_file().write_text(json.dumps(settings), encoding="utf-8")


def _report(problem: str | None, notes: list[str]) -> None:
    text = json.dumps({"time": time.time(), "problem": problem, "notes": notes})
    try:
        places.result_file().write_text(text, encoding="utf-8")
    except OSError:
        log.exception("Cannot write %s", places.result_file())


def main(arguments: list[str]) -> int:
    logging.basicConfig(level=logging.INFO)
    notes: list[str] = []
    try:
        if arguments == ["install"]:
            install()
        elif arguments == ["uninstall"]:
            uninstall()
            return 0
        elif len(arguments) == 3 and arguments[0] == "apply" and re.fullmatch("[0-9a-f]{64}", arguments[2]):
            content = Path(arguments[1]).read_bytes()
            # The one that was agreed to in Windows' question, not one put there meanwhile.
            if hashlib.sha256(content).hexdigest() != arguments[2]:
                raise ConfigError("The request was changed on its way. Please try again.")
            notes = apply(json.loads(content))
        else:
            print(__doc__)
            return 2
    except (ConfigError, control.ServiceError, OSError, ValueError, KeyError, TypeError,
            pywintypes.error) as exc:
        log.error("%s", exc)
        _report(exc.strerror if isinstance(exc, pywintypes.error) else str(exc), notes)
        return 1
    _report(None, notes)
    return 0
