"""The Windows service. Windows starts this program; by hand it does nothing useful."""

from __future__ import annotations

import os
import sys

import servicemanager
import win32service
import win32serviceutil

from . import places, shares
from .runner import FAILED, Runner

STOP_MILLISECONDS = 20_000


class Service(win32serviceutil.ServiceFramework):
    _svc_name_ = places.SERVICE
    _svc_display_name_ = places.TITLE

    def __init__(self, arguments):
        super().__init__(arguments)
        self.runner = Runner(places.config_file(), shares.connect)

    def SvcStop(self) -> None:
        self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING, STOP_MILLISECONDS)
        self.runner.stop()

    SvcShutdown = SvcStop

    def SvcDoRun(self) -> None:
        if self.runner.run() == FAILED:
            # Ending without a word is what Windows takes for a crash, and starts the service again.
            # With wrong settings that would be pointless: then the service just stops.
            os._exit(FAILED)


def main() -> int:
    servicemanager.Initialize(places.SERVICE, None)
    servicemanager.PrepareToHostSingle(Service)
    try:
        servicemanager.StartServiceCtrlDispatcher()
    except win32service.error as exc:
        if exc.winerror != 1063:             # not started by Windows as a service
            raise
        print("This is the service of ComedyLocal. Windows starts it; open ComedyLocal instead.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
