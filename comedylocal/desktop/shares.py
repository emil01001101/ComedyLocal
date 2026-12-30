"""Signing in to network folders. The service has an account of its own, which a NAS does not
know, so it needs the name and the password that you use there."""

from __future__ import annotations

import base64
import json
import logging
import re

import pywintypes
import win32crypt
import win32wnet

from . import places

log = logging.getLogger(__name__)

_MACHINE = 0x4                        # CRYPTPROTECT_LOCAL_MACHINE: written by the app, read by the service
_DISK = 1                             # RESOURCETYPE_DISK
_ALREADY = {85, 1202, 1219}           # connected before, perhaps with another name
_last: dict[str, int] = {}


def share_of(folder: str) -> str | None:
    r"""\\server\share\Series -> \\server\share"""
    match = re.match(r"[\\/]{2}([^\\/?.][^\\/]*)[\\/]+([^\\/]+)", folder)
    return rf"\\{match[1]}\{match[2]}" if match else None


def server_of(folder: str) -> str | None:
    share = share_of(folder)
    return share.split("\\")[2].lower() if share else None


def load() -> dict[str, dict[str, str]]:
    try:
        return json.loads(places.shares_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def seal(password: str) -> str:
    """Encrypted by Windows, so that it is never in any file as it is."""
    secret = win32crypt.CryptProtectData(password.encode("utf-8"), "ComedyLocal", None, None, None, _MACHINE)
    return base64.b64encode(secret).decode("ascii")


def universal(folder: str) -> str:
    r"""Z:\Series -> \\server\share\Series: the letters of network drives exist only for you."""
    try:
        return win32wnet.WNetGetUniversalName(folder, 1)
    except pywintypes.error:
        return folder


def save(changes: dict[str, dict[str, str] | None]) -> dict[str, str]:
    """Only as administrator: {server: {"user", "secret"}}, or None to forget a server.
    Returns the names in use, by server."""
    known = load()
    for server, account in changes.items():
        if account is None:
            known.pop(server.lower(), None)
            continue
        known[server.lower()] = {"user": account["user"], "secret": account["secret"]}
    places.shares_file().write_text(json.dumps(known, indent=1), encoding="utf-8")
    return {server: account["user"] for server, account in known.items()}


def connect(folders: list[str]) -> None:
    """Sign in to the servers of these folders; what fails is logged once and tried again later."""
    known = load()
    for share in dict.fromkeys(filter(None, map(share_of, folders))):
        account = known.get(server_of(share) or "")
        if not account:
            continue
        code = 0
        try:
            password = win32crypt.CryptUnprotectData(base64.b64decode(account["secret"]), None, None, None, 0)[1]
            resource = win32wnet.NETRESOURCE()
            resource.dwType, resource.lpRemoteName = _DISK, share
            win32wnet.WNetAddConnection2(resource, password.decode("utf-8"), account["user"], 0)
        except pywintypes.error as exc:
            code = 0 if exc.winerror in _ALREADY else exc.winerror
            if code and _last.get(share) != code:
                log.warning("Cannot sign in to %s as %s: %s", share, account["user"], exc.strerror)
        except (KeyError, ValueError) as exc:
            log.warning("The stored password for %s cannot be read: %s", share, exc)
        if _last.get(share, 0) and not code:
            log.info("Signed in to %s", share)
        _last[share] = code
