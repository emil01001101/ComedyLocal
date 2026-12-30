"""Colours, sizes and icons: light or dark, as chosen in the system."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QByteArray, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication

IMAGES = Path(__file__).parent / "images"


@dataclass(frozen=True)
class Colours:
    page: str
    side: str
    card: str
    text: str
    quiet: str
    line: str
    edge: str
    field: str
    hover: str
    accent: str
    on_accent: str
    accent_hover: str
    chosen: str
    good: str
    wait: str
    bad: str
    bad_back: str


LIGHT = Colours("#f7f3eb", "#efeadf", "#ffffff", "#20283a", "#566070", "#e4dfd3", "#8b929d", "#ffffff", "#f1ede4",
                "#2f6a5d", "#ffffff", "#275a4f", "#dfe9e4", "#2e7d4f", "#a86400", "#b3362b", "#fbeae7")
DARK = Colours("#10151f", "#0c1019", "#1a2130", "#f7f3eb", "#aab4bf", "#2a3344", "#6d7889", "#121824", "#232c3e",
               "#9dbeb5", "#17202e", "#b3d0c8", "#22313a", "#6fcf97", "#f0b451", "#ff8d80", "#3a2124")

_PATHS = {
    "overview": '<rect x="3" y="5" width="18" height="12" rx="2"/><path d="M8 21h8M10 9l4.5 2.2L10 13.5z"/>',
    "folders": '<path d="M3 18V6a1 1 0 0 1 1-1h5l2 2.5h9a1 1 0 0 1 1 1V18a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1z"/>',
    "channel": '<path d="M4 7h10M18 7h2M4 12h3M11 12h9M4 17h8M16 17h4"/><circle cx="16" cy="7" r="2"/>'
               '<circle cx="9" cy="12" r="2"/><circle cx="14" cy="17" r="2"/>',
    "picture": '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="8.5" cy="9.5" r="1.5"/>'
               '<path d="M4 17l5-4 3.5 2.5L16 12l5 4.5"/>',
    "subtitles": '<rect x="3" y="5" width="18" height="14" rx="2"/>'
                 '<path d="M6.5 15.5h6M15 15.5h2.5M6.5 12h3M12 12h5.5"/>',
    "server": '<rect x="3" y="4" width="18" height="7" rx="1.5"/><rect x="3" y="13" width="18" height="7" rx="1.5"/>'
              '<path d="M7 7.5h.01M7 16.5h.01M11 7.5h6M11 16.5h6"/>',
    "log": '<path d="M6 3h9l4 4v13a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1z"/>'
           '<path d="M8.5 11h7M8.5 14.5h7M8.5 7.5h3"/>',
    "up": '<path d="M6 14.5l6-6 6 6"/>',
    "down": '<path d="M6 9.5l6 6 6-6"/>',
    "remove": '<path d="M6 6l12 12M18 6L6 18"/>',
    "add": '<path d="M12 5v14M5 12h14"/>',
    "copy": '<rect x="8" y="8" width="12" height="12" rx="2"/>'
            '<path d="M16 8V5a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h3"/>',
    "open": '<path d="M13 4h7v7M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/>',
    "key": '<circle cx="8" cy="15" r="4"/><path d="M11 12l8-8M16 7l3 3"/>',
}


def colours() -> Colours:
    return DARK if QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark else LIGHT


def _sharp(size: int) -> QPixmap:
    ratio = max((screen.devicePixelRatio() for screen in QGuiApplication.screens()), default=1.0)
    pixmap = QPixmap(QSize(round(size * ratio), round(size * ratio)))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    return pixmap


def icon(name: str, colour: str | None = None, size: int = 20) -> QIcon:
    pixmap = _sharp(size)
    drawing = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke-width="1.7" '
               f'stroke="{colour or colours().text}" stroke-linecap="round" stroke-linejoin="round">'
               f'{_PATHS[name]}</svg>')
    painter = QPainter(pixmap)
    QSvgRenderer(QByteArray(drawing.encode())).render(painter, QRectF(0, 0, size, size))
    painter.end()
    return QIcon(pixmap)


def app_icon() -> QIcon:
    return QIcon(str(IMAGES / "app.ico"))


def tray_icon(mood: str) -> QIcon:
    """The cat, with a dot that says how it goes; grey when the channel is off."""
    result = QIcon()
    dot = {"on air": "#35b36a", "ready": "#35b36a", "waiting": "#f0a830", "setup": "#f0a830", "problem": "#e5483a"}
    source = app_icon()
    for size in (16, 20, 24, 32, 48, 64):
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        source.paint(painter, 0, 0, size, size, Qt.AlignmentFlag.AlignCenter,
                     QIcon.Mode.Disabled if mood == "off" else QIcon.Mode.Normal)
        if mood in dot:
            radius = size * 0.21
            centre = QPointF(size - radius - 0.5, size - radius - 0.5)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(Qt.GlobalColor.black)
            painter.drawEllipse(centre, radius * 1.3, radius * 1.3)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            painter.setBrush(QColor(dot[mood]))
            painter.drawEllipse(centre, radius, radius)
        painter.end()
        result.addPixmap(pixmap)
    return result


def _arrow(name: str, colour: str) -> str:
    """Style sheets take pictures only from files."""
    import tempfile
    file = Path(tempfile.gettempdir()) / f"comedylocal-{name}-{colour.strip('#')}.png"
    pixmap = icon(name, colour, 32).pixmap(32, 32)
    pixmap.save(str(file))
    return file.as_posix()


def apply(app: QApplication) -> None:
    c = colours()
    app.setStyle("Fusion")
    font = QFont()
    font.setFamilies(["Segoe UI Variable Text", "Segoe UI", "Inter", "DejaVu Sans"])
    font.setPixelSize(14)
    app.setFont(font)
    palette = QPalette()
    for role, colour in (
        ("Window", c.page), ("WindowText", c.text), ("Base", c.field), ("AlternateBase", c.hover), ("Text", c.text),
        ("Button", c.card), ("ButtonText", c.text), ("ToolTipBase", c.card), ("ToolTipText", c.text),
        ("PlaceholderText", c.quiet), ("Highlight", c.accent), ("HighlightedText", c.on_accent), ("Link", c.accent),
        ("Accent", c.accent), ("BrightText", c.bad), ("Light", c.card), ("Mid", c.line), ("Dark", c.line),
    ):
        palette.setColor(getattr(QPalette.ColorRole, role), QColor(colour))
    for role in ("Text", "ButtonText", "WindowText"):
        palette.setColor(QPalette.ColorGroup.Disabled, getattr(QPalette.ColorRole, role), QColor(c.edge))
    app.setPalette(palette)
    app.setStyleSheet(f"""
    QWidget#side {{ background: {c.side}; }}
    QListWidget#menu {{ background: transparent; border: none; outline: none; }}
    QListWidget#menu::item {{ padding-left: 10px; margin: 1px 8px; border-radius: 6px; color: {c.text}; }}
    QListWidget#menu::item:hover {{ background: {c.hover}; }}
    QListWidget#menu::item:selected {{ background: {c.chosen}; color: {c.text}; font-weight: 600; }}
    QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; border: none; }}
    QFrame#card, QFrame#bar {{ background: {c.card}; border: 1px solid {c.line}; border-radius: 8px; }}
    QFrame#bar {{ border-radius: 0; border-width: 1px 0 0 0; }}
    QFrame#warning {{ background: {c.bad_back}; border: 1px solid {c.bad}; border-radius: 8px; }}
    QFrame#row {{ background: {c.page}; border: 1px solid {c.line}; border-radius: 6px; }}
    QFrame#line {{ background: {c.line}; border: none; }}
    QLabel {{ background: transparent; }}
    QLabel#title {{ font-size: 26px; font-weight: 600; }}
    QLabel#group {{ font-size: 15px; font-weight: 600; }}
    QLabel#show {{ font-size: 21px; font-weight: 600; }}
    QLabel#number {{ font-size: 20px; font-weight: 600; }}
    QLabel#quiet {{ color: {c.quiet}; font-size: 13px; }}
    QLabel#bad {{ color: {c.bad}; font-size: 13px; }}
    QPushButton {{ background: {c.field}; border: 1px solid {c.edge}; border-radius: 6px; padding: 6px 16px;
                   min-height: 20px; }}
    QPushButton:hover {{ background: {c.hover}; }}
    QPushButton:pressed {{ background: {c.line}; }}
    QPushButton:focus {{ border: 2px solid {c.accent}; padding: 5px 15px; }}
    QPushButton:disabled {{ border-color: {c.line}; }}
    QPushButton#main {{ background: {c.accent}; color: {c.on_accent}; border-color: {c.accent}; font-weight: 600; }}
    QPushButton#main:hover {{ background: {c.accent_hover}; }}
    QPushButton#main:focus {{ border: 2px solid {c.text}; }}
    QPushButton#main:disabled {{ background: {c.line}; color: {c.quiet}; border-color: {c.line}; }}
    QToolButton {{ background: transparent; border: 1px solid transparent; border-radius: 6px; padding: 5px; }}
    QToolButton:hover {{ background: {c.hover}; }}
    QToolButton:focus {{ border: 2px solid {c.accent}; padding: 4px; }}
    QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{ background: {c.field}; border: 1px solid {c.edge};
        border-radius: 6px; padding: 5px 10px; min-height: 22px; selection-background-color: {c.accent};
        selection-color: {c.on_accent}; }}
    QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{ border: 2px solid {c.accent};
        padding: 4px 9px; }}
    QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {{ border-color: {c.line}; }}
    QLineEdit[readOnly="true"] {{ background: {c.page}; border-color: {c.line}; }}
    *[wrong="true"] {{ border: 2px solid {c.bad}; }}
    QComboBox::drop-down {{ border: none; width: 28px; }}
    QComboBox::down-arrow {{ image: url("{_arrow("down", c.quiet)}"); width: 14px; height: 14px; }}
    QComboBox QAbstractItemView {{ background: {c.card}; border: 1px solid {c.line}; outline: none; padding: 4px;
        selection-background-color: {c.chosen}; selection-color: {c.text}; }}
    QComboBox QAbstractItemView::item {{ min-height: 30px; }}
    QSpinBox::up-button, QDoubleSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::down-button {{
        border: none; width: 24px; background: transparent; }}
    QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{ image: url("{_arrow("up", c.quiet)}"); width: 12px; height: 12px; }}
    QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{ image: url("{_arrow("down", c.quiet)}"); width: 12px;
        height: 12px; }}
    QProgressBar {{ background: {c.line}; border: none; border-radius: 3px; max-height: 6px; min-height: 6px; }}
    QProgressBar::chunk {{ background: {c.accent}; border-radius: 3px; }}
    QPlainTextEdit {{ background: {c.card}; border: 1px solid {c.line}; border-radius: 8px; padding: 6px;
        font-family: "Cascadia Mono", Consolas, "DejaVu Sans Mono"; font-size: 12px; }}
    QScrollBar:vertical {{ background: transparent; width: 12px; margin: 2px; }}
    QScrollBar:horizontal {{ background: transparent; height: 12px; margin: 2px; }}
    QScrollBar::handle {{ background: {c.edge}; border-radius: 4px; min-height: 32px; min-width: 32px; }}
    QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
    QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
    QMenu {{ background: {c.card}; border: 1px solid {c.line}; border-radius: 8px; padding: 4px; }}
    QMenu::item {{ padding: 7px 28px 7px 14px; border-radius: 4px; }}
    QMenu::item:selected {{ background: {c.chosen}; color: {c.text}; }}
    QMenu::item:disabled {{ color: {c.quiet}; }}
    QMenu::separator {{ height: 1px; background: {c.line}; margin: 4px 8px; }}
    QToolTip {{ background: {c.card}; color: {c.text}; border: 1px solid {c.line}; padding: 4px; }}
    """)
