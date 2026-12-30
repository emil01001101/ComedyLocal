"""The parts that the pages are made of."""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from PySide6.QtCore import Property, QEasingCurve, QObject, QPropertyAnimation, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton, QComboBox, QDoubleSpinBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QMenu,
    QPushButton, QScrollArea, QSizePolicy, QToolButton, QVBoxLayout, QWidget,
)

from . import form, theme

log = logging.getLogger(__name__)


class Work(QObject):
    """Runs functions beside the window, which never freezes, and hands back what they return."""

    _ready = Signal(object)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._threads = ThreadPoolExecutor(4, "work")
        self._closed = threading.Event()
        self._ready.connect(lambda call: call(), Qt.ConnectionType.QueuedConnection)

    def do(self, job: Callable[[], Any], then: Callable[[Any], None] | None = None,
           failed: Callable[[Exception], None] | None = None) -> None:
        def run() -> None:
            try:
                result, action = job(), then
            except Exception as exc:
                result, action = exc, failed
                if failed is None:
                    log.exception("Background work failed")
            if action and not self._closed.is_set():
                self._ready.emit(lambda: action(result))

        if not self._closed.is_set():
            self._threads.submit(run)

    def close(self) -> None:
        self._closed.set()
        self._threads.shutdown(wait=False, cancel_futures=True)


class Label(QLabel):
    """Lets the long names of files and folders continue on the next line, which Qt does only at spaces."""

    def __init__(self, text: str = ""):
        super().__init__()
        self._text = ""
        self.setText(text)

    def setText(self, text: str) -> None:
        self._text = text
        super().setText(re.sub(r"[^\s/-]{30,}", _breakable, text))

    def text(self) -> str:
        return self._text


def _breakable(long: re.Match) -> str:
    pieces = re.findall(r"[^\\_.]{1,30}[\\_.]*|[\\_.]+", long[0])
    return "\u200b".join(pieces)                           # a space without width


def label(text: str = "", name: str = "", wrap: bool = True) -> QLabel:
    result = Label(text)
    result.setObjectName(name)
    result.setWordWrap(wrap)
    result.setTextFormat(Qt.TextFormat.PlainText)         # names of episodes are never markup
    return result


def button(text: str, action: Callable[[], Any], main: bool = False, icon: str = "") -> QPushButton:
    result = QPushButton(f" {text}" if icon else text)
    result.setObjectName("main" if main else "")
    result.clicked.connect(lambda: action())
    result.setCursor(Qt.CursorShape.PointingHandCursor)
    if icon:
        result.setIcon(theme.icon(icon, theme.colours().on_accent if main else None))
    return result


def tool(icon: str, tip: str, action: Callable[[], Any]) -> QToolButton:
    result = QToolButton()
    result.setIcon(theme.icon(icon))
    result.setIconSize(QSize(18, 18))
    result.setToolTip(tip)
    result.setAccessibleName(tip)
    result.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    result.clicked.connect(lambda: action())
    return result


def row(*parts: QWidget | None, spacing: int = 8) -> QHBoxLayout:
    """Side by side; None takes all the space that is left."""
    result = QHBoxLayout()
    result.setSpacing(spacing)
    result.setContentsMargins(0, 0, 0, 0)
    for part in parts:
        if part is None:
            result.addStretch(1)
        else:
            result.addWidget(part)
    return result


class Card(QFrame):
    def __init__(self, title: str = "", hint: str = "", name: str = "card"):
        super().__init__()
        self.setObjectName(name)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(20, 16, 20, 16)
        self.body.setSpacing(12)
        if title:
            self.body.addWidget(label(title, "group"))
        if hint:
            self.body.addWidget(label(hint, "quiet"))


class Page(QScrollArea):
    """A title and cards below it, never wider than is comfortable to read."""

    def __init__(self, title: str, hint: str = ""):
        super().__init__()
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inside = QWidget()
        outer = QHBoxLayout(inside)
        outer.setContentsMargins(28, 20, 28, 28)
        column = QWidget()
        column.setMaximumWidth(860)
        column.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        outer.addWidget(column, 1000)
        outer.addStretch(1)
        self.body = QVBoxLayout(column)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(14)
        self.body.addWidget(label(title, "title"))
        if hint:
            self.body.addWidget(label(hint, "quiet"))
        self.setWidget(inside)


class Switch(QAbstractButton):
    """On or off, as in the settings of Windows 11."""

    def __init__(self) -> None:
        super().__init__()
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(46, 26)
        self._place = 0.0
        self._slide = QPropertyAnimation(self, b"place", self)
        self._slide.setDuration(120)
        self._slide.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.toggled.connect(self._toggled)

    def _toggled(self, on: bool) -> None:
        self._slide.stop()
        if self.isVisible():
            self._slide.setEndValue(1.0 if on else 0.0)
            self._slide.start()
        else:
            self._move(1.0 if on else 0.0)

    def _move(self, value: float) -> None:
        self._place = value
        self.update()

    place = Property(float, lambda self: self._place, _move)

    def paintEvent(self, _event) -> None:
        c, painter = theme.colours(), QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.hasFocus():
            painter.setPen(QPen(QColor(c.text), 1.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(1, 1, 44, 24), 12, 12)
        on, usable = self.isChecked(), self.isEnabled()
        track = QRectF(4, 4, 38, 18)
        painter.setPen(QPen(QColor(c.line if not usable else c.accent if on else c.edge), 1.2))
        painter.setBrush(QColor(c.line if not usable and on else c.accent if on else c.field))
        painter.drawRoundedRect(track, 9, 9)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(c.on_accent if on else c.edge))
        painter.drawEllipse(QRectF(7 + 20 * self._place, 7, 12, 12))


class Choice(QComboBox):
    def __init__(self, choices: tuple[tuple[Any, str], ...]):
        super().__init__()
        for value, text in choices:
            self.addItem(text, value)
        self.setMinimumWidth(230)

    def wheelEvent(self, event) -> None:
        event.ignore()                   # scrolling the page must not change settings


class Number(QDoubleSpinBox):
    def wheelEvent(self, event) -> None:
        event.ignore()


class Rows(QWidget):
    """An ordered list of texts, each with buttons to move and remove it."""

    changed = Signal()

    def __init__(self, noun: str, names: Callable[[str], str] = str, movable: bool = True):
        super().__init__()
        self.noun, self.names, self.movable = noun, names, movable
        self.values: list[str] = []
        self.extra: Callable[[str], list[QWidget]] = lambda value: []
        self._box = QVBoxLayout(self)
        self._box.setContentsMargins(0, 0, 0, 0)
        self._box.setSpacing(6)

    def show_values(self, values: list[str]) -> None:
        self.values = list(values)
        while self._box.count():
            old = self._box.takeAt(0).widget()
            old.hide()
            old.deleteLater()
        for index, value in enumerate(self.values):
            frame = QFrame()
            frame.setObjectName("row")
            line = QHBoxLayout(frame)
            line.setContentsMargins(12, 4, 6, 4)
            line.setSpacing(2)
            text = label(self.names(value))
            if QLabel.text(text) == text.text():             # otherwise the copy would not be exact
                text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            line.addWidget(text, 1)
            for part in self.extra(value):
                line.addWidget(part)
            if self.movable:
                for icon, tip, step in (("up", "Move up", -1), ("down", "Move down", 1)):
                    move = tool(icon, f"{tip}: {self.names(value)}", lambda i=index, s=step: self._move(i, s))
                    move.setEnabled(0 <= index + step < len(self.values))
                    line.addWidget(move)
            line.addWidget(tool("remove", f"Remove {self.names(value)}", lambda i=index: self._remove(i)))
            self._box.addWidget(frame)

    def _move(self, index: int, step: int) -> None:
        self.values.insert(index + step, self.values.pop(index))
        self.show_values(self.values)
        self.changed.emit()

    def _remove(self, index: int) -> None:
        del self.values[index]
        self.show_values(self.values)
        self.changed.emit()

    def add(self, value: str) -> None:
        self.show_values([*self.values, value])
        self.changed.emit()


class Editor(QWidget):
    """One setting: its name, a few words about it, and what changes it."""

    changed = Signal()

    def __init__(self, field: form.Field):
        super().__init__()
        self.field = field
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 2, 0, 2)
        column.setSpacing(4)
        words = QVBoxLayout()
        words.setSpacing(1)
        name = label(field.label)
        words.addWidget(name)
        if field.hint:
            words.addWidget(label(field.hint, "quiet"))
        self.control = self._control()
        self.control.setAccessibleName(field.label)
        self.control.setAccessibleDescription(field.hint)
        name.setBuddy(self.control)
        if field.kind == form.LANGUAGES:
            column.setSpacing(8)
            column.addLayout(words)
            column.addWidget(self.rows)
            column.addLayout(row(self.control, None))
        else:
            line = QHBoxLayout()
            line.setSpacing(20)
            line.addLayout(words, 1)
            if field.kind == form.FILE:
                line.addWidget(self.control)
                line.addWidget(tool("folders", f"Choose a file: {field.label}", self._choose_file))
            else:
                line.addWidget(self.control, 0, Qt.AlignmentFlag.AlignVCenter)
            column.addLayout(line)
        self.problem = label("", "bad")
        self.problem.hide()
        column.addWidget(self.problem)

    def _control(self) -> QWidget:
        field, told = self.field, lambda *_: self.changed.emit()
        if field.kind == form.SWITCH:
            control: QWidget = Switch()
            control.toggled.connect(told)
        elif field.kind == form.CHOICE:
            control = Choice(field.choices)
            control.currentIndexChanged.connect(told)
        elif field.kind == form.NUMBER:
            control = Number()
            control.setDecimals(field.decimals)
            control.setRange(field.low, field.high)
            control.setSingleStep(field.step)
            control.setSuffix(field.unit)
            control.setSpecialValueText(field.zero)
            control.setMinimumWidth(140)
            control.valueChanged.connect(told)
        elif field.kind == form.LANGUAGES:
            names = dict(field.choices)
            self.rows = Rows("language", lambda code: names.get(code, code))
            self.rows.changed.connect(told)
            control = button("Add a language", self._offer_languages, icon="add")
        else:
            control = QLineEdit()
            control.setMinimumWidth(300)
            control.textEdited.connect(told)
        return control

    def _offer_languages(self) -> None:
        menu = QMenu(self)
        for code, name in self.field.choices:
            if code not in self.rows.values:
                menu.addAction(name, lambda code=code: self.rows.add(code))
        menu.exec(self.control.mapToGlobal(self.control.rect().bottomLeft()))

    def _choose_file(self) -> None:
        file, _ = QFileDialog.getOpenFileName(self, self.field.label, "", self.field.files)
        if file:
            from PySide6.QtCore import QDir
            self.control.setText(QDir.toNativeSeparators(file))
            self.changed.emit()

    def value(self) -> Any:
        kind, control = self.field.kind, self.control
        if kind == form.SWITCH:
            return control.isChecked()
        if kind == form.CHOICE:
            return control.currentData()
        if kind == form.NUMBER:
            return round(control.value(), self.field.decimals)
        if kind == form.LANGUAGES:
            return list(self.rows.values)
        return control.text().strip()

    def show_value(self, value: Any) -> None:
        """Never counts as a change made by the user."""
        kind, control = self.field.kind, self.control
        control.blockSignals(True)
        if kind == form.SWITCH:
            control.setChecked(bool(value))
            control._move(1.0 if value else 0.0)
        elif kind == form.CHOICE:
            if control.findData(value) < 0:              # written into the file by hand
                control.addItem(str(value).replace("x", " x "), value)
            control.setCurrentIndex(control.findData(value))
        elif kind == form.NUMBER:
            control.setValue(value)
        elif kind == form.LANGUAGES:
            self.rows.show_values(value)
        else:
            control.setText(value)
        control.blockSignals(False)

    def show_problem(self, text: str) -> None:
        self.problem.setText(text)
        self.problem.setVisible(bool(text))
        self.control.setProperty("wrong", bool(text))
        self.control.style().unpolish(self.control)
        self.control.style().polish(self.control)
