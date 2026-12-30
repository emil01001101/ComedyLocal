"""The window: a menu on the left, the pages, and a bar for changes that are not saved yet."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QSettings, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QCloseEvent, QDesktopServices, QGuiApplication, QPixmap
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QStackedWidget, QVBoxLayout, QWidget,
)

from ..__main__ import local_address
from ..config import Config, ConfigError
from . import channel_api, form, places, status, theme
from .backend import Backend, Cancelled
from .pages import Folders, Log, Overview, Settings
from .widgets import Card, Editor, Work, button, label

LOOK_SECONDS, LOOK_SECONDS_HIDDEN = 2, 10
HEALTH_EVERY = 5


class Window(QMainWindow):
    looked = Signal(object)                  # a new status.Snapshot
    stays_in_tray = Signal()

    def __init__(self, backend: Backend, settings: QSettings):
        super().__init__()
        self.backend, self.settings = backend, settings
        self.form = form.pages(backend.windows)
        self.work = Work(self)
        self.busy = ""                       # what we are doing to the service
        self.asked_to_stop = False
        self._failure = ""                   # of the last start or stop
        self.snapshot: status.Snapshot | None = None
        self.config = Config()
        self.editors: dict[tuple[str, str], Editor] = {}
        self._as_loaded: dict[tuple[str, str], Any] = {}
        self._folders_as_loaded: list[str] = []
        self._text_as_loaded: str | None = None
        self._unapplied = False              # changed by hand, and Windows does not know yet
        self._looking = False
        self._looks = 0

        self.setWindowTitle("ComedyLocal")
        self.setWindowIcon(theme.app_icon())
        self.setMinimumSize(780, 520)
        self.resize(1060, 740)
        if place := settings.value("window"):
            self.restoreGeometry(place)
        self._build()
        self.load()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.look)
        self.timer.start(LOOK_SECONDS_HIDDEN * 1000)
        self.look()

    # --- building -------------------------------------------------------------------------

    def _build(self) -> None:
        self.editors.clear()
        self.menu = QListWidget()
        self.menu.setObjectName("menu")
        self.menu.setIconSize(QSize(20, 20))
        self.menu.setAccessibleName("Pages")
        self.menu.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        side = QWidget()
        side.setObjectName("side")
        side.setFixedWidth(216)
        column = QVBoxLayout(side)
        column.setContentsMargins(0, 18, 0, 12)
        column.setSpacing(14)
        logo = label()
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ratio = self.devicePixelRatioF()
        picture = QPixmap(str(places.program_dir() / "assets" / "logo.png"))
        if not picture.isNull():
            picture = picture.scaledToWidth(round(160 * ratio), Qt.TransformationMode.SmoothTransformation)
            picture.setDevicePixelRatio(ratio)
            logo.setPixmap(picture)
        logo.setAccessibleName("ComedyLocal")
        column.addWidget(logo)
        column.addWidget(self.menu, 1)

        self.pages = QStackedWidget()
        self.overview = Overview(self)
        self.folders = Folders(self)
        self.folders.changed.connect(self._changed)
        self.log = Log(self.log_file, self)
        self.names: list[str] = []
        for name, title, page in (
            ("overview", "Overview", self.overview), ("folders", "Folders", self.folders),
            *((page.name, page.title, Settings(self, page)) for page in self.form), ("log", "Log", self.log),
        ):
            self.names.append(name)
            self.pages.addWidget(page)
            entry = QListWidgetItem(theme.icon(name), title)
            entry.setSizeHint(QSize(0, 40))
            self.menu.addItem(entry)
        self.menu.currentRowChanged.connect(self.pages.setCurrentIndex)
        self.menu.setCurrentRow(0)

        self.bar = QFrame()
        self.bar.setObjectName("bar")
        line = QHBoxLayout(self.bar)
        line.setContentsMargins(28, 10, 28, 10)
        self.bar_text = label("", "quiet")
        self.discard = button("Discard", self.load)
        self.save_button = button("Save", self.save, main=True)
        line.addWidget(self.bar_text, 1)
        line.addWidget(self.discard)
        line.addWidget(self.save_button)

        self.notice = Card(name="warning")
        self.notice.body.setContentsMargins(16, 10, 16, 10)
        self.notice_text = label()
        inside = QHBoxLayout()
        inside.addWidget(self.notice_text, 1)
        inside.addWidget(button("Close", self.notice.hide))
        self.notice.body.addLayout(inside)
        self.notice.hide()

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        right.addWidget(self.notice)
        right.addWidget(self.pages, 1)
        right.addWidget(self.bar)
        middle = QWidget()
        whole = QHBoxLayout(middle)
        whole.setContentsMargins(0, 0, 0, 0)
        whole.setSpacing(0)
        whole.addWidget(side)
        whole.addLayout(right, 1)
        self.setCentralWidget(middle)
        self.toast = label("", "", wrap=False)
        self.toast.setParent(middle)
        self.toast.hide()
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self.toast.hide)
        self.bar.hide()

    def make_group(self, body: QVBoxLayout, group: form.Group) -> None:
        card = Card(group.title, group.hint)
        for index, field in enumerate(group.fields):
            if index:
                line = QFrame()
                line.setObjectName("line")
                line.setFixedHeight(1)
                card.body.addWidget(line)
            editor = Editor(field)
            editor.changed.connect(self._changed)
            self.editors[field.name] = editor
            card.body.addWidget(editor)
        body.addWidget(card)

    def new_colours(self) -> None:
        """Light became dark, or the other way round: icons and pictures are drawn again."""
        kept = {name: editor.value() for name, editor in self.editors.items()}
        folders, accounts = list(self.folders.rows.values), self.folders.accounts
        signed_in, page = self.folders.signed_in, self.names[self.menu.currentRow()]
        self._build()
        for name, value in kept.items():
            self.editors[name].show_value(value)
        self.folders.show_values(folders, signed_in)
        self.folders.accounts = accounts
        self.show_page(page)
        self._show_base()
        self._changed()
        if self.snapshot:
            self.overview.show_snapshot(self.snapshot)

    # --- looking --------------------------------------------------------------------------

    def look(self) -> None:
        if self._looking:
            return
        self._looking = True
        self._looks += 1
        with_health = self.isVisible() and self._looks % HEALTH_EVERY == 1

        def job() -> tuple[status.Snapshot, Any]:
            look = self.backend.look()
            return look, self.backend.health() if with_health and look.answer else None

        def done(result: tuple[status.Snapshot, Any]) -> None:
            self._looking = False
            self.snapshot, health = result
            self._follow_file()
            self.overview.show_snapshot(self.snapshot)
            if with_health:
                self.overview.show_health(health)
            self.looked.emit(self.snapshot)

        def failed(_: Exception) -> None:
            self._looking = False

        self.work.do(job, done, failed)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._looks = 0
        self.timer.setInterval(LOOK_SECONDS * 1000)
        self.look()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self.timer.setInterval(LOOK_SECONDS_HIDDEN * 1000)

    # --- the service ----------------------------------------------------------------------

    def control(self, action: str) -> None:
        if self.busy:
            return
        self.busy = action
        self.asked_to_stop = action != "start"
        if self._failure and self.notice_text.text() == self._failure:
            self.notice.hide()
        self._failure = ""
        self._show_busy()

        def done(_: Any = None) -> None:
            self.busy = ""
            self._show_busy()
            self.look()

        def failed(exc: Exception) -> None:
            done()
            self._failure = str(exc)
            self.warn(self._failure)

        self.work.do(getattr(self.backend, action), done, failed)

    def _show_busy(self) -> None:
        if self.snapshot:
            self.overview.show_snapshot(self.snapshot)
        self._changed()

    def rescan(self) -> None:
        self.work.do(self.backend.rescan, lambda _: self.say("Looking for new episodes"),
                     lambda exc: self.warn(str(exc)))

    # --- settings -------------------------------------------------------------------------

    def load(self) -> None:
        """Show what is in config.toml."""
        self._text_as_loaded = self._text()
        try:
            _, self.config, problems = self.backend.config()
            self._unapplied = not problems and self.backend.unapplied(self.config)
        except ConfigError as exc:
            problems, self._unapplied = [str(exc)], False
        windows = self.backend.windows_settings()
        for name, value in form.read(self.config, windows).items():
            if name in self.editors:
                self.editors[name].show_value(value)
        self._as_loaded = {name: editor.value() for name, editor in self.editors.items()}
        self._folders_as_loaded = list(self.config.library.media_dirs)
        self.folders.show_values(self._folders_as_loaded, dict(windows["servers"]))
        self._show_problems([p for p in problems if self.config.library.media_dirs or "media_dirs" not in p])
        self._show_base()
        self._changed()

    def _text(self) -> str | None:
        try:
            return self.backend.text()
        except ConfigError:
            return None

    def _follow_file(self) -> None:
        """Somebody changed config.toml by hand: show that, unless there are changes here too."""
        if not self.busy and not self.request().keys() - {"again"} and self._text() != self._text_as_loaded:
            self.load()

    def _show_base(self) -> None:
        self.overview.show_addresses(channel_api.address(
            self.config, local_address() if self.config.server.host in ("0.0.0.0", "::", "") else None))

    def request(self) -> dict[str, Any]:
        """Only what was changed here: everything else in the file stays as it is."""
        changed = {
            name: editor.value() for name, editor in self.editors.items()
            if editor.value() != self._as_loaded.get(name)
        }
        config, windows = form.changes(changed)
        if self.folders.rows.values != self._folders_as_loaded:
            config.setdefault("library", {})["media_dirs"] = list(self.folders.rows.values)
        result = {"config": config, "windows": windows, "shares": dict(self.folders.accounts)}
        return {key: value for key, value in (result | {"again": self._unapplied}).items() if value}

    def _changed(self) -> None:
        for editor in self.editors.values():
            if needs := editor.field.needs:
                editor.setEnabled(self.editors[needs].value())
        if not self.busy and self._as_loaded and (request := self.request()):
            mine = bool(request.keys() - {"again"})
            viewers = self.snapshot.viewers if self.snapshot else 0
            people = "1 viewer has" if viewers == 1 else f"{viewers} viewers have"
            self.bar_text.setText((
                "Changes are not saved yet." if mine else
                "config.toml was changed by hand. Save, so that Windows allows the new port and folders.") + (
                f" {people} to wait a few seconds while the channel restarts." if viewers else
                " The channel restarts to use them." if self._running() else ""))
            self.save_button.setText("Save and restart" if self._running() else
                                     "Save and start" if self._first_time() else "Save")
            self.save_button.setEnabled(True)
            self.discard.setEnabled(mine)
            self.bar.show()
        elif self.busy == "save":
            self.save_button.setEnabled(False)
            self.discard.setEnabled(False)
        else:
            self.bar.hide()

    def _running(self) -> bool:
        return bool(self.snapshot and self.snapshot.can_stop)

    def _first_time(self) -> bool:
        """Nothing keeps the channel from starting any more once there are folders."""
        return not self._folders_as_loaded and bool(self.folders.rows.values)

    def save(self) -> None:
        request = self.request()
        if self.busy or not request:
            return
        from . import changes
        try:
            text = self.backend.text()
            if folders := request.get("config", {}).get("library"):
                there = changes.values(text, places.home())[0].library.media_dirs
                folders["media_dirs"] = changes.merge(self._folders_as_loaded, folders["media_dirs"], there)
            problems = changes.check(changes.edit(text, request.get("config", {})), places.home())
        except ConfigError as exc:
            self._show_problems([f"Nothing was saved. {exc}"])
            return
        if "shares" in request or any(folder[:2] == "\\\\" for folder in self.folders.rows.values):
            # Perhaps only the service can see it, with the name and password given here.
            problems = [p for p in problems if "folder not found: \\\\" not in p]
        # The channel would go on without it, which is not what somebody who just chose it expects.
        for section, content in request.get("config", {}).items():
            file = content.get("file")
            if file and file != getattr(Config(), section).file and not (places.home() / file).is_file():
                problems.append(f"[{section}] file: there is no file {file}")
        if problems:
            self._show_problems(problems, go_there=True)
            return
        self._show_problems([])
        request["start"] = self._running() or self._first_time() or (
            bool(self.snapshot) and self.snapshot.mood == status.PROBLEM)
        self.busy, self.asked_to_stop = "save", True
        self.bar_text.setText(f"Saving. {self.backend.asks}")
        self._show_busy()

        def done(notes: list[str]) -> None:
            self.busy = ""
            self.load()
            self.look()
            self.say("Saved")
            if notes:
                self.warn("\n".join(notes))
            if request.get("windows", {}).get("firewall") == "private" or "library" in request.get("config", {}):
                self.check_network()

        def failed(exc: Exception) -> None:
            self.busy = ""
            self._show_busy()
            if isinstance(exc, Cancelled):
                self.say(str(exc))
            else:
                self._show_problems(str(exc).splitlines(), go_there=True)

        self.work.do(lambda: self.backend.apply(request), done, failed)

    def _show_problems(self, problems: list[str], go_there: bool = False) -> None:
        for editor in self.editors.values():
            editor.show_problem("")
        self.folders.show_problem("")
        self.notice.hide()
        elsewhere, first = [], ""
        for problem in problems:
            name = form.field_of(problem)
            words = problem.partition(": ")[2]
            if name == ("library", "media_dirs"):
                self.folders.show_problem("\n".join(filter(None, (self.folders.problem.text(), words))))
                page = "folders"
            elif name in self.editors:
                self.editors[name].show_problem(words)
                page = next((page.name for page in self.form for group in page.groups
                             if self.editors[name].field in group.fields), "folders")
            else:
                elsewhere.append(problem)
                continue
            first = first or page
        if elsewhere:
            self.warn("\n".join(elsewhere))
        if go_there and first:
            self.show_page(first)

    def check_network(self) -> None:
        """The most common reason why a TV cannot connect, and hard to find."""
        def done(public: bool) -> None:
            if public and self.backend.windows_settings()["firewall"] == "private":
                self.warn("Windows treats this network as public, so televisions cannot connect. If it is your home "
                          "network, make it private in Windows: Settings > Network & internet > Properties. "
                          "Or allow public networks on the Server page.")
        self.work.do(self.backend.public_network, done)

    # --- small things ---------------------------------------------------------------------

    def show_page(self, name: str) -> None:
        self.menu.setCurrentRow(self.names.index(name))

    def present(self, page: str = "") -> None:
        if page in self.names:
            self.show_page(page)
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()

    def say(self, text: str) -> None:
        """A few words that go away by themselves."""
        c = theme.colours()
        self.toast.setStyleSheet(
            f"background: {c.text}; color: {c.page}; border-radius: 8px; padding: 9px 18px; font-weight: 600;")
        self.toast.setText(text)
        self.toast.adjustSize()
        middle = self.centralWidget()
        self.toast.move((middle.width() + 216 - self.toast.width()) // 2, middle.height() - self.toast.height() - 76)
        self.toast.show()
        self.toast.raise_()
        self._toast_timer.start(3000)

    def warn(self, text: str) -> None:
        self.notice_text.setText(text)
        self.notice.show()

    def log_file(self):
        return self.config.data_dir / "comedylocal.log" if self._as_loaded else self.backend.log_file()

    def _open(self, address: QUrl) -> None:
        if not QDesktopServices.openUrl(address):
            self.warn(f"Cannot open {address.toDisplayString()}")

    def open_web(self) -> None:
        if self.snapshot and self.snapshot.answer:
            self._open(QUrl(channel_api.address(self.config) + "/"))
        else:
            self.say("The channel is not running")

    def open_log_folder(self) -> None:
        self._open(QUrl.fromLocalFile(str(self.log_file().parent)))

    def copy_playlist(self) -> None:
        QGuiApplication.clipboard().setText(self.overview.playlist.text())
        self.say("Playlist address copied")

    def copy_report(self) -> None:
        look = self.snapshot
        QGuiApplication.clipboard().setText("\n".join((
            self.backend.system(), f"{look.headline}: {look.detail}" if look else "", "", self.log.last_lines())))
        self.say("Copied. It contains the names of your folders and episodes.")

    def edit_file(self) -> None:
        self.work.do(self.backend.edit_file, None, lambda exc: self.say(str(exc)))

    def tray_at_sign_in(self) -> bool:
        return self.settings.value("tray_at_sign_in", True, bool)

    def set_tray_at_sign_in(self, wanted: bool) -> None:
        self.settings.setValue("tray_at_sign_in", wanted)

    def may_leave(self) -> bool:
        if self.busy == "save":
            self.say("Saving. One moment, please.")
            return False
        if not self.request():
            return True
        box = QMessageBox(QMessageBox.Icon.NoIcon, "ComedyLocal", "Your changes are not saved yet.", parent=self)
        back = box.addButton("Keep editing", QMessageBox.ButtonRole.RejectRole)
        leave = box.addButton("Discard changes", QMessageBox.ButtonRole.DestructiveRole)
        box.setDefaultButton(back)
        box.exec()
        if box.clickedButton() is not leave:
            return False
        self.load()
        return True

    def closeEvent(self, event: QCloseEvent) -> None:
        """The icon beside the clock stays; the channel does not care at all."""
        if not self.may_leave():
            event.ignore()
            return
        self.settings.setValue("window", self.saveGeometry())
        event.accept()
        self.stays_in_tray.emit()
