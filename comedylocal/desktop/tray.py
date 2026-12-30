"""The icon beside the clock."""

from __future__ import annotations

from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from . import status, theme
from .window import Window

TOOLTIP = 120                            # Windows shows no more


class Tray(QSystemTrayIcon):
    def __init__(self, window: Window):
        super().__init__(theme.tray_icon("waiting"))
        self.window = window
        self._before: status.Snapshot | None = None
        self._told = window.settings.value("told_about_tray", False, bool)
        self.setToolTip("ComedyLocal")
        self.menu = QMenu()
        self.state = self.menu.addAction("ComedyLocal")
        self.state.setEnabled(False)
        self.playing = self.menu.addAction("")
        self.playing.setEnabled(False)
        self.menu.addSeparator()
        opened = self.menu.addAction("Open ComedyLocal", lambda: window.present("overview"))
        font = opened.font()
        font.setBold(True)
        opened.setFont(font)
        self.web = self.menu.addAction("Open the web page", window.open_web)
        self.copy = self.menu.addAction("Copy the playlist address", self._copy)
        self.menu.addSeparator()
        self.settings = self.menu.addMenu("Settings")
        for name, title in (("folders", "Folders"), ("channel", "Channel"), ("picture", "Picture && sound"),
                            ("subtitles", "Subtitles"), ("server", "Server")):
            self.settings.addAction(title, lambda name=name: window.present(name))
        self.rescan = self.menu.addAction("Look for new episodes", window.rescan)
        self.menu.addAction("Log", lambda: window.present("log"))
        self.menu.addSeparator()
        self.start = self.menu.addAction("Start the channel", lambda: window.control("start"))
        self.restart = self.menu.addAction("Restart the channel", lambda: window.control("restart"))
        self.stop = self.menu.addAction("Stop the channel", lambda: window.control("stop"))
        self.menu.addSeparator()
        self.menu.addAction("Close this icon", self._leave)
        self.setContextMenu(self.menu)
        self.activated.connect(self._clicked)
        self.messageClicked.connect(lambda: window.present())
        window.looked.connect(self.show_snapshot)
        window.stays_in_tray.connect(self._explain)
        self.show()

    def _clicked(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.window.present()

    def _copy(self) -> None:
        self.window.copy_playlist()
        if not self.window.isVisible():
            self.showMessage("Address copied", self.window.overview.playlist.text(), theme.app_icon(), 4000)

    def _leave(self) -> None:
        if not self.window.isVisible() or self.window.close():
            QApplication.quit()

    def _explain(self) -> None:
        """Once in a lifetime."""
        if not self._told:
            self._told = True
            self.window.settings.setValue("told_about_tray", True)
            self.showMessage("ComedyLocal is still here", "The icon beside the clock opens it again. The channel runs "
                             "with or without it.", theme.app_icon(), 8000)

    def new_colours(self) -> None:
        if self._before:
            self.setIcon(theme.tray_icon(self._before.mood))

    def show_snapshot(self, look: status.Snapshot) -> None:
        if self._before is None or look.mood != self._before.mood:
            self.setIcon(theme.tray_icon(look.mood))
        now = look.answer["now"] if look.answer else None
        playing = f"{now['show']}, {status.episode_line(now)}" if now else ""
        first = f"{look.headline}, {look.viewers} watching" if look.viewers else look.headline
        self.state.setText(first)
        self.playing.setText(playing.replace("&", "&&"))
        self.playing.setVisible(bool(playing))
        tip = "\n".join(filter(None, (f"ComedyLocal: {first}", playing)))
        self.setToolTip(tip if len(tip) <= TOOLTIP else tip[:TOOLTIP - 1] + "…")
        self.start.setVisible(not look.can_stop)
        self.start.setEnabled(look.can_start and not self.window.busy)
        for action in (self.restart, self.stop):
            action.setVisible(look.can_stop)
            action.setEnabled(not self.window.busy)
        for action in (self.web, self.rescan):
            action.setEnabled(bool(look.answer))
        if status.unexpected_stop(self._before, look, self.window.asked_to_stop):
            self.showMessage("The channel stopped", look.problem or "Open ComedyLocal to see why and start it again.",
                             QSystemTrayIcon.MessageIcon.Warning, 15000)
        if look.service == "running" and not self.window.busy:
            self.window.asked_to_stop = False
        self._before = look
