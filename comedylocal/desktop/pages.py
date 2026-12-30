"""What the window shows: the channel at a glance, the folders, the settings and the log."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QDir, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFileDialog, QGridLayout, QHBoxLayout, QLineEdit, QPlainTextEdit, QProgressBar,
    QVBoxLayout, QWidget,
)

from . import form, status, theme
from .widgets import Card, Page, Rows, Switch, button, label, row, tool

if TYPE_CHECKING:
    from .window import Window

LOG_LINES = 2000


class Fact(QWidget):
    """A number and what it means."""

    def __init__(self, title: str):
        super().__init__()
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(2)
        self.value, self.more = label("–", "number"), label("", "quiet")
        for part in (label(title, "quiet"), self.value, self.more):
            box.addWidget(part)
        box.addStretch(1)

    def show_fact(self, value: str, more: str = "") -> None:
        self.value.setText(value)
        self.more.setText(more)


class Overview(Page):
    def __init__(self, window: Window):
        super().__init__("Overview")
        self.window_ = window
        state = Card()
        self.dot, self.headline, self.detail = label(), label("", "show"), label("", "quiet")
        self.dot.setFixedSize(44, 44)
        words = QVBoxLayout()
        words.setSpacing(2)
        words.addWidget(self.headline)
        words.addWidget(self.detail)
        self.start = button("Start", lambda: window.control("start"), main=True)
        self.restart = button("Restart", lambda: window.control("restart"))
        self.stop = button("Stop", lambda: window.control("stop"))
        self.setup = button("Choose folders", lambda: window.show_page("folders"), main=True)
        line = QHBoxLayout()
        line.setSpacing(14)
        line.addWidget(self.dot)
        line.addLayout(words, 1)
        for part in (self.setup, self.start, self.restart, self.stop):
            line.addWidget(part)
        state.body.addLayout(line)
        self.body.addWidget(state)

        self.now = Card()
        self.show_name, self.episode = label("", "show"), label()
        self.bar, self.begin, self.left = QProgressBar(), label("", "quiet"), label("", "quiet")
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.setAccessibleName("How much of the episode has passed")
        self.next = label("", "quiet")
        self.now.body.setSpacing(6)
        self.now.body.addWidget(label("On now", "quiet"))
        self.now.body.addWidget(self.show_name)
        self.now.body.addWidget(self.episode)
        self.now.body.addSpacing(4)
        self.now.body.addWidget(self.bar)
        self.now.body.addLayout(row(self.begin, None, self.left))
        self.now.body.addWidget(self.next)
        self.begin.setWordWrap(False)
        self.left.setWordWrap(False)
        self.body.addWidget(self.now)

        self.facts = Card()
        grid = QGridLayout()
        grid.setHorizontalSpacing(20)
        self.viewers, self.library = Fact("Viewers"), Fact("Library")
        self.picture, self.since = Fact("Picture"), Fact("Running since")
        for column, fact in enumerate((self.viewers, self.library, self.picture, self.since)):
            grid.addWidget(fact, 0, column)
            grid.setColumnStretch(column, 1)
        self.facts.body.addLayout(grid)
        self.body.addWidget(self.facts)

        self.addresses = Card("Add it to your players", "Enter the playlist in a player such as VLC, Kodi or "
                              "TiviMate, on any device in your network.")
        self.playlist, self.guide, self.web = (self._address(name) for name in ("Playlist", "TV guide", "Web page"))
        self.addresses.body.addLayout(row(button("Open the web page", window.open_web, icon="open"), None))
        self.body.addWidget(self.addresses)

        self.events = Card("Lately")
        self.event_lines = label("", "quiet")
        self.events.body.addWidget(self.event_lines)
        self.body.addWidget(self.events)
        self.body.addStretch(1)
        for part in (self.now, self.facts, self.events, self.setup, self.start, self.restart, self.stop):
            part.hide()

    def _address(self, name: str) -> QLineEdit:
        field = QLineEdit()
        field.setReadOnly(True)
        field.setAccessibleName(name)
        title = label(name)
        title.setFixedWidth(80)

        def copy() -> None:
            QGuiApplication.clipboard().setText(field.text())
            self.window_.say(f"{name} address copied")

        self.addresses.body.addLayout(row(title, field, tool("copy", f"Copy the address: {name}", copy)))
        return field

    def show_addresses(self, base: str) -> None:
        for field, path in ((self.playlist, "/playlist.m3u"), (self.guide, "/epg.xml"), (self.web, "/")):
            field.setText(base + path)

    def show_snapshot(self, look: status.Snapshot) -> None:
        colours, answer = theme.colours(), look.answer
        self.dot.setPixmap(theme.tray_icon(look.mood).pixmap(44, 44))
        self.headline.setText(look.headline)
        self.detail.setText(look.detail)
        self.detail.setStyleSheet(f"color: {colours.bad};" if look.mood == status.PROBLEM else "")
        busy = self.window_.busy
        self.setup.setVisible(look.mood == status.SETUP)
        self.start.setVisible(look.can_start)
        self.restart.setVisible(look.can_stop)
        self.stop.setVisible(look.can_stop)
        for part in (self.start, self.restart, self.stop):
            part.setEnabled(not busy)
        self.now.setVisible(bool(answer and answer["now"]))
        self.facts.setVisible(bool(answer))
        if not answer:
            self.events.hide()
            return
        if now := answer["now"]:
            self.show_name.setText(now["show"])
            self.episode.setText(status.episode_line(now))
            self.bar.setValue(round(1000 * status.progress(now, answer["time"])))
            self.begin.setText(status.clock(now["start"]))
            self.left.setText(status.clock(now["end"]))
            following = answer["next"]
            self.next.setVisible(bool(following))
            if following:
                self.next.setText("Next: " + ", ".join(filter(None, (following["show"], status.episode_line(following)))))
        library, work = answer["library"], answer["ffmpeg"]
        self.viewers.show_fact(str(look.viewers), "" if look.viewers else "The computer rests")
        episodes = "–" if library["episodes"] is None else f"{library['episodes']} episodes"
        more = "Looking for changes" if library["scanning"] else f"{library['shows'] or 0} shows"
        if library["broken"]:
            more += f", {library['broken']} files cannot be played"
        self.library.show_fact(episodes, more)
        self.picture.show_fact(f"{work['width']} x {work['height']}",
                               "Lowered: the computer is too slow" if work["lowered"]
                               else status.ENCODERS.get(work["encoder"], work["encoder"]))
        started = time.localtime(answer["started"])
        self.since.show_fact(time.strftime("%H:%M", started), time.strftime("%d.%m.%Y", started))

    def show_health(self, health: dict[str, Any] | None) -> None:
        events = (health or {}).get("events", [])[:6]
        self.events.setVisible(bool(events))
        self.event_lines.setText("\n".join(
            f"{time.strftime('%d.%m. %H:%M', time.localtime(event['time']))}   {event['text']}" for event in events))


class SignIn(QDialog):
    """Name and password for a network folder."""

    def __init__(self, parent: QWidget, server: str, user: str):
        super().__init__(parent)
        self.setWindowTitle(f"Sign in to {server}")
        self.setMinimumWidth(420)
        box = QVBoxLayout(self)
        box.setContentsMargins(24, 20, 24, 20)
        box.setSpacing(10)
        box.addWidget(label(f"The channel runs by itself, also when nobody is signed in to Windows. It needs its own "
                            f"access to {server}.", "quiet"))
        self.user, self.password = QLineEdit(user), QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        for name, field in (("User name there", self.user), ("Password", self.password)):
            title = label(name)
            title.setBuddy(field)
            field.setAccessibleName(name)
            box.addWidget(title)
            box.addWidget(field)
        box.addWidget(label("The password is encrypted by Windows and stays on this computer.", "quiet"))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
        ok.setObjectName("main")
        ok.setEnabled(bool(user))
        self.user.textChanged.connect(lambda text: ok.setEnabled(bool(text.strip())))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        box.addWidget(buttons)
        (self.password if user else self.user).setFocus()


def server_of(folder: str) -> str:
    r"""\\server\share\Series -> server"""
    parts = folder.replace("/", "\\").split("\\")
    return parts[2].lower() if folder[:2] in ("\\\\", "//") and len(parts) > 3 and parts[2] not in ("?", ".") else ""


class Folders(Page):
    changed = Signal()

    def __init__(self, window: Window):
        super().__init__("Folders", "Each folder inside these is one show. Seasons can be in folders of their own.")
        self.window_ = window
        self.accounts: dict[str, dict[str, str]] = {}         # new ones, not saved yet
        self.signed_in: dict[str, str] = {}
        card = Card("Folders with your shows")
        self.rows = Rows("folder", movable=False)
        self.rows.extra = self._extra
        self.rows.changed.connect(self._changed)
        self.empty = label("No folder yet. Add the one that contains your shows, for example "
                           f"{'D:\\\\Series' if window.backend.windows else '/media/series'}.", "quiet")
        self.problem = label("", "bad")
        card.body.addWidget(self.empty)
        card.body.addWidget(self.rows)
        card.body.addWidget(self.problem)
        card.body.addLayout(row(
            button("Add a folder", self._choose, main=True, icon="add"),
            button("Look for new episodes now", window.rescan), None))
        # Elsewhere the system connects them, and they look like any other folder.
        network = QWidget()
        network.setVisible(window.backend.windows)
        typing = QVBoxLayout(network)
        typing.setContentsMargins(0, 0, 0, 0)
        typing.addWidget(label("You can also type a network folder:", "quiet"))
        self.typed = QLineEdit()
        self.typed.setPlaceholderText("\\\\server\\share\\Series")
        self.typed.setAccessibleName("Network folder")
        self.typed.returnPressed.connect(self._add_typed)
        typing.addLayout(row(self.typed, button("Add", self._add_typed)))
        card.body.addWidget(network)
        self.body.addWidget(card)
        self.editors = window.make_group(self.body, form.LIBRARY)
        self.body.addStretch(1)

    def _extra(self, folder: str) -> list[QWidget]:
        server = server_of(folder)
        if not server:
            return []
        user = self.accounts.get(server, {}).get("user") or self.signed_in.get(server)
        return [button(f"Signs in as {user}" if user else "Sign in", lambda: self._sign_in(server), icon="key")]

    def _sign_in(self, server: str) -> None:
        dialog = SignIn(self, server, self.accounts.get(server, {}).get("user") or self.signed_in.get(server, ""))
        if dialog.exec():
            self.accounts[server] = {
                "user": dialog.user.text().strip(), "secret": self.window_.backend.seal(dialog.password.text())}
            self.rows.show_values(self.rows.values)
            self._changed()

    def _choose(self) -> None:
        if folder := QFileDialog.getExistingDirectory(self, "The folder with your shows"):
            self.add(QDir.toNativeSeparators(folder))

    def _add_typed(self) -> None:
        if folder := self.typed.text().strip().strip('"'):
            self.typed.clear()
            self.add(folder)

    def add(self, folder: str) -> None:
        folder = self.window_.backend.universal(folder)
        same = str.casefold if self.window_.backend.windows else str
        if same(folder) in map(same, self.rows.values):
            self.window_.say("This folder is already in the list")
            return
        self.rows.add(folder)
        server = server_of(folder)
        if server and server not in self.signed_in and server not in self.accounts:
            self._sign_in(server)

    def _changed(self) -> None:
        self.empty.setVisible(not self.rows.values)
        self.changed.emit()

    def show_values(self, folders: list[str], signed_in: dict[str, str]) -> None:
        self.accounts, self.signed_in = {}, signed_in
        self.rows.show_values(folders)
        self.empty.setVisible(not folders)
        self.show_problem("")

    def show_problem(self, text: str) -> None:
        self.problem.setText(text)
        self.problem.setVisible(bool(text))


class Settings(Page):
    """One page of the form, exactly as form.py describes it."""

    def __init__(self, window: Window, page: form.Page):
        super().__init__(page.title, page.hint)
        if page.name == "channel":
            self.body.addLayout(row(button("Open the web page", window.open_web, icon="open"), None))
        for group in page.groups:
            window.make_group(self.body, group)
        if page.name == "server":
            card = Card("This app")
            self.tray = Switch()
            self.tray.setAccessibleName("Show the icon beside the clock after signing in")
            self.tray.setChecked(window.tray_at_sign_in())
            self.tray.toggled.connect(window.set_tray_at_sign_in)
            words = QVBoxLayout()
            words.setSpacing(1)
            words.addWidget(label("Show the icon beside the clock after signing in"))
            words.addWidget(label("The channel runs without it too. Applies at once.", "quiet"))
            line = QHBoxLayout()
            line.addLayout(words, 1)
            line.addWidget(self.tray)
            card.body.addLayout(line)
            self.body.addWidget(card)
            more = Card("Everything else", "All settings, also rare ones, are explained in the file config.toml. "
                        "Restart the channel after changing it.")
            more.body.addLayout(row(button("Edit the file", window.edit_file, icon="open"), None))
            self.body.addWidget(more)
        self.body.addStretch(1)


class Log(QWidget):
    """The end of the log, following it as it grows."""

    def __init__(self, file: Callable[[], Path], window: Window):
        super().__init__()
        self.file, self.window_ = file, window
        self._seen: tuple[str, int] = ("", 0)
        self._rest = b""
        box = QVBoxLayout(self)
        box.setContentsMargins(28, 20, 28, 28)
        box.setSpacing(12)
        self.only = Switch()
        self.only.setAccessibleName("Only problems")
        self.only.toggled.connect(self.reload)
        box.addWidget(label("Log", "title"))
        box.addLayout(row(self.only, label("Only problems", wrap=False), None,
                          button("Open its folder", window.open_log_folder, icon="folders"),
                          button("Copy for support", window.copy_report, icon="copy")))
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setMaximumBlockCount(LOG_LINES)
        self.text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.text.setAccessibleName("Log")
        box.addWidget(self.text, 1)
        self.timer = QTimer(self)
        self.timer.setInterval(1500)
        self.timer.timeout.connect(self.follow)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.reload()
        self.timer.start()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self.timer.stop()

    def reload(self) -> None:
        self._seen, self._rest = ("", 0), b""
        self.text.clear()
        self.follow()

    def follow(self) -> None:
        file = self.file()
        try:
            size = file.stat().st_size
            name, position = self._seen
            if name != str(file) or size < position:         # another file, or it began anew
                position, self._rest = max(0, size - 300_000), b""
            if size == position:
                return
            with open(file, "rb") as stream:
                stream.seek(position)
                content = self._rest + stream.read(1_000_000)
                self._seen = str(file), stream.tell()
        except OSError:
            if not self._seen[0]:
                self.text.setPlaceholderText("There is no log yet. It begins when the channel starts.")
            return
        whole, _, self._rest = content.rpartition(b"\n")
        if whole:
            self._append(whole.decode("utf-8", "replace").splitlines())

    def _append(self, lines: list[str]) -> None:
        c, bar = theme.colours(), self.text.verticalScrollBar()
        at_end = bar.value() >= bar.maximum() - 4
        cursor = QTextCursor(self.text.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.beginEditBlock()
        style, bad = QTextCharFormat(), False
        first = self.text.document().isEmpty()
        for line in lines[-LOG_LINES:]:
            level = line[20:28].strip()
            if level in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):      # others continue the line above
                bad = level not in ("DEBUG", "INFO")
                style.setForeground(QColor(c.bad if level in ("ERROR", "CRITICAL") else c.wait if bad else c.text))
            if self.only.isChecked() and not bad:
                continue
            if not first:
                cursor.insertBlock()
            first = False
            cursor.insertText(line, style)
        cursor.endEditBlock()
        if at_end:
            bar.setValue(bar.maximum())

    def last_lines(self, count: int = 200) -> str:
        try:
            return "\n".join(self.file().read_text(encoding="utf-8", errors="replace").splitlines()[-count:])
        except OSError:
            return "(no log)"


