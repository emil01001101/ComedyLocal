"""The app: a window to look after the channel, and an icon beside the clock.

    ComedyLocal.exe              open the window; on Linux: python -m comedylocal.desktop.app
    ComedyLocal.exe --tray       only the icon, as after signing in
    ComedyLocal.exe --quit       end the app that is running (the channel goes on)
    ComedyLocal.exe --admin ...  see admin.py
"""

from __future__ import annotations

import logging
import os
import sys
import time
from typing import TYPE_CHECKING

from ..ffmpeg import IS_WINDOWS
from . import places

if TYPE_CHECKING:
    from PySide6.QtWidgets import QApplication

    from .tray import Tray
    from .window import Window

log = logging.getLogger(__name__)


def wait_for_panel(app: QApplication, window: Window, tray: Tray, seconds: int = 60) -> None:
    """Right after signing in, the desktop may not be ready for icons. Some never are: then we end."""
    from PySide6.QtCore import QTimer
    timer, left = QTimer(app), [seconds]

    def look() -> None:
        left[0] -= 1
        if tray.isSystemTrayAvailable():
            timer.stop()
            tray.hide()
            tray.show()
        elif not left[0]:
            timer.stop()
            if not window.isVisible():
                app.quit()

    timer.timeout.connect(look)
    timer.start(1000)


def main(arguments: list[str]) -> int:
    if sys.stderr is None or sys.stdout is None:                  # a program with windows has neither
        sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")
    if arguments[:1] == ["--admin"]:
        from . import admin
        return admin.main(arguments[1:])
    if IS_WINDOWS:
        import ctypes
        # One button on the taskbar, with our own icon.
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ComedyLocal.App")

    from PySide6.QtCore import QDir, QLockFile, QSettings, QTimer
    from PySide6.QtNetwork import QLocalServer, QLocalSocket
    from PySide6.QtWidgets import QApplication

    app = QApplication(sys.argv[:1])
    app.setApplicationName(places.TITLE)
    app.setOrganizationName(places.TITLE)
    app.setDesktopFileName("comedylocal")                         # the menu entry, for the icon on Linux
    app.setQuitOnLastWindowClosed(False)
    word = "quit" if "--quit" in arguments else "tray" if "--tray" in arguments else "show"

    # Only one per person: a second one tells the first what was wanted, and ends.
    name = "ComedyLocal-" + (os.environ.get("USERNAME") or os.environ.get("USER") or "user")
    settings = QSettings()
    lock = QLockFile(QDir(QDir.tempPath()).filePath(name + ".lock"))
    lock.setStaleLockTime(0)                                      # however old, it counts while its owner runs
    # Without a lock file (a full disk, say), whoever answers is the first.
    first = lock.tryLock(0) or lock.error() != QLockFile.LockError.LockFailedError
    socket = QLocalSocket()
    until = time.monotonic() + (0 if first else 5)                # the other one may just be starting
    socket.connectToServer(name)
    while not (connected := socket.waitForConnected(500)) and time.monotonic() < until:
        time.sleep(0.1)
        socket.connectToServer(name)
    if connected:
        if IS_WINDOWS:
            ctypes.windll.user32.AllowSetForegroundWindow(ctypes.c_uint(0xFFFFFFFF))
        socket.write(word.encode())
        # The first one hangs up when it has read this. On Windows it would be lost if we left before.
        socket.waitForBytesWritten(1000)                          # not true either if it went at once
        if socket.state() == QLocalSocket.LocalSocketState.ConnectedState:
            socket.waitForDisconnected(10_000)
        return 0
    if word == "quit" or (word == "tray" and not settings.value("tray_at_sign_in", True, bool)):
        return 0
    server = QLocalServer()                                       # before the window, which takes a while
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    QLocalServer.removeServer(name)
    server.listen(name)

    from . import theme
    from .backend import create
    from .tray import Tray
    from .window import Window

    theme.apply(app)
    app.setWindowIcon(theme.app_icon())
    window = Window(create(), settings)
    tray = Tray(window)

    def spoken_to() -> None:
        while other := server.nextPendingConnection():
            other.waitForReadyRead(500)
            said = bytes(other.readAll().data()).decode("ascii", "replace")
            other.disconnectFromServer()
            other.deleteLater()
            if said == "quit":
                app.quit()
            elif said == "show":
                window.present()

    server.newConnection.connect(spoken_to)
    QTimer.singleShot(0, spoken_to)                               # those who came before

    def new_colours() -> None:
        theme.apply(app)
        window.new_colours()
        tray.new_colours()

    app.styleHints().colorSchemeChanged.connect(lambda _: new_colours())
    app.commitDataRequest.connect(lambda _: None)                 # signing out never has to wait for us
    # Without a place for the icon, nothing would be left on the screen.
    window.stays_in_tray.connect(lambda: tray.isSystemTrayAvailable() or app.quit())
    if word == "show" or IS_WINDOWS and not tray.isSystemTrayAvailable():
        window.present()
    elif not tray.isSystemTrayAvailable():
        wait_for_panel(app, window, tray)
    try:
        return app.exec()
    finally:
        tray.hide()
        window.work.close()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
