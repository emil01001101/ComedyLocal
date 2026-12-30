"""Asking Windows about the service, and starting and stopping it. An administrator's password
is not needed for that: the installation allows it to everybody who is signed in here."""

from __future__ import annotations

import time

import pywintypes
import win32api
import win32service

from . import places

MISSING, STOPPED, STARTING, RUNNING, STOPPING = "missing", "stopped", "starting", "running", "stopping"
_STATES = {
    win32service.SERVICE_STOPPED: STOPPED, win32service.SERVICE_START_PENDING: STARTING,
    win32service.SERVICE_RUNNING: RUNNING, win32service.SERVICE_STOP_PENDING: STOPPING,
}


class ServiceError(Exception):
    """Windows refused; the message is meant for the user."""


class _Open:
    def __init__(self, access: int):
        self.access = access

    def __enter__(self):
        self.manager = win32service.OpenSCManager(None, None, win32service.SC_MANAGER_CONNECT)
        try:
            self.service = win32service.OpenService(self.manager, places.SERVICE, self.access)
        except BaseException:
            win32service.CloseServiceHandle(self.manager)
            raise
        return self.service

    def __exit__(self, *_):
        win32service.CloseServiceHandle(self.service)
        win32service.CloseServiceHandle(self.manager)


def state() -> str:
    try:
        with _Open(win32service.SERVICE_QUERY_STATUS) as service:
            return _STATES.get(win32service.QueryServiceStatus(service)[1], STOPPED)
    except pywintypes.error:
        return MISSING


def _wait(wanted: str, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while (now := state()) != wanted:
        if time.monotonic() > end or (wanted == RUNNING and now == STOPPED):
            return False
        time.sleep(0.25)
    return True


def _explain(exc: pywintypes.error) -> ServiceError:
    return ServiceError(win32api.FormatMessage(exc.winerror).strip() or exc.strerror)


def start() -> None:
    try:
        with _Open(win32service.SERVICE_START) as service:
            win32service.StartService(service, None)
    except pywintypes.error as exc:
        if exc.winerror != 1056:                        # already running
            raise _explain(exc) from None
    _wait(RUNNING, 30)                                  # what went wrong then is in problem.txt


def stop() -> None:
    try:
        with _Open(win32service.SERVICE_STOP) as service:
            win32service.ControlService(service, win32service.SERVICE_CONTROL_STOP)
    except pywintypes.error as exc:
        if exc.winerror not in (1060, 1061, 1062):      # does not exist, stopping already, stopped
            raise _explain(exc) from None
    if not _wait(STOPPED, 30) and state() != MISSING:
        raise ServiceError("The service does not stop. Restart the computer.")


def restart() -> None:
    stop()
    start()
