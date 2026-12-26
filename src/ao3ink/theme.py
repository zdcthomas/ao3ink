"""Roman Senate theme: Pompeian red, aged gold, marble, and inscription-style serif capitals.

A light (marble) and a dark (porphyry) variant follow the system setting.

The app uses Qt's Fusion style so that the same colours show on macOS and Linux;
the native macOS style ignores most palette colours.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from platformdirs import user_cache_dir

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPalette, QPen
from PySide6.QtWidgets import QApplication


@dataclass(frozen=True)
class Colors:
    window: str
    base: str
    alt: str        # cards, alternate table rows
    button: str
    text: str
    muted: str
    red: str        # main accent: primary button, selection, headings bar
    red_hover: str
    red_pressed: str
    on_red: str     # text on red
    gold: str       # borders, focus, progress
    gold_soft: str  # quiet gold lines
    link: str


# Light: travertine marble, Pompeian red, aged gold.
LIGHT = Colors(
    window="#F3EEE4", base="#FBF8F2", alt="#EDE4D3", button="#E9DFCB",
    text="#2A1E19", muted="#7B6A5F",
    red="#8B1E1E", red_hover="#A32626", red_pressed="#6E1616", on_red="#FBF3DF",
    gold="#B8922E", gold_soft="#D6C08A", link="#7A5E14",
)

# Dark: porphyry and oxblood, with brighter gold.
DARK = Colors(
    window="#170D0C", base="#1F1211", alt="#2A1716", button="#351D1B",
    text="#F1E6D2", muted="#B29F8E",
    red="#9E2424", red_hover="#B72C2C", red_pressed="#7D1B1B", on_red="#FBF1DA",
    gold="#C9A23A", gold_soft="#8A7232", link="#E2C063",
)

# The colours in use now; custom-painted widgets read this.
current: Colors = LIGHT

# Status dots, in Roman pigments: lapis, verdigris, gold, laurel, cinnabar, stone.
DOTS = {
    "new": "#3A66B0",
    "update available": "#1F8A7A",
    "ready to send": "#C9A23A",
    "on reader": "#557F2E",
    "error": "#C8372D",
    "off": "#9C8F84",
}

# Inscription-like faces first (Optima ships with macOS), then good book serifs.
DISPLAY_FAMILIES = [
    "Cinzel", "Trajan Pro", "Optima", "Palatino", "Palatino Linotype", "Book Antiqua",
    "TeX Gyre Pagella", "URW Palladio L", "P052", "Noto Serif Display", "Noto Serif",
    "Georgia", "DejaVu Serif", "serif",
]
_QSS_FAMILIES = ", ".join(f'"{f}"' if f != "serif" else f for f in DISPLAY_FAMILIES)


def display_font(base: QFont, scale: float = 1.0, caps: bool = True) -> QFont:
    """A heading font: serif, spaced capitals, like letters cut in stone."""
    f = QFont(base)
    f.setFamilies(DISPLAY_FAMILIES)
    if base.pointSizeF() > 0:
        f.setPointSizeF(base.pointSizeF() * scale)
    f.setWeight(QFont.DemiBold)
    if caps:
        f.setCapitalization(QFont.AllUppercase)
        f.setLetterSpacing(QFont.PercentageSpacing, 108)
    return f


def _palette(c: Colors) -> QPalette:
    p = QPalette()
    roles = {
        QPalette.Window: c.window, QPalette.WindowText: c.text,
        QPalette.Base: c.base, QPalette.AlternateBase: c.alt,
        QPalette.Text: c.text, QPalette.PlaceholderText: c.muted,
        QPalette.Button: c.button, QPalette.ButtonText: c.text,
        QPalette.ToolTipBase: c.alt, QPalette.ToolTipText: c.text,
        QPalette.Highlight: c.red, QPalette.HighlightedText: c.on_red,
        QPalette.Link: c.link, QPalette.LinkVisited: c.link,
        QPalette.BrightText: c.on_red,
        QPalette.Mid: c.gold_soft, QPalette.Midlight: c.alt,
        QPalette.Dark: c.muted, QPalette.Shadow: "#000000",
        QPalette.Light: c.base,
    }
    for role, color in roles.items():
        p.setColor(role, QColor(color))
    disabled = QColor(c.muted)
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, disabled)
    return p


def _check_image(c: Colors) -> str:
    """Draw the tick mark for checked boxes as a PNG and return its path (style sheets need a file)."""
    folder = Path(user_cache_dir("ao3ink"))
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"check-{c.on_red.lstrip('#')}.png"
    if not path.exists():
        img = QImage(14, 14, QImage.Format_ARGB32)
        img.fill(Qt.transparent)
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing)
        pen = QPen(QColor(c.on_red), 2.0)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.drawPolyline([QPointF(3, 7.4), QPointF(5.6, 10), QPointF(11, 4.4)])
        p.end()
        img.save(str(path), "PNG")
    return path.as_posix()


def _style(c: Colors) -> str:
    check = _check_image(c)
    return f"""
QLineEdit, QPlainTextEdit, QDoubleSpinBox, QSpinBox {{
    background: {c.base}; border: 1px solid {c.gold_soft}; border-radius: 2px; padding: 3px 5px;
}}
QCheckBox::indicator, QRadioButton::indicator {{
    width: 14px; height: 14px; background: {c.base}; border: 1px solid {c.gold};
}}
QCheckBox::indicator {{ border-radius: 2px; }}
QRadioButton::indicator {{ border-radius: 8px; }}
QCheckBox::indicator:checked {{ background: {c.red}; border-color: {c.gold}; image: url({check}); }}
QRadioButton::indicator:checked {{ background: {c.red}; border: 3px solid {c.base}; outline: 1px solid {c.gold}; }}
QCheckBox::indicator:disabled {{ border-color: {c.gold_soft}; }}
QPushButton#primary {{
    background: {c.red}; color: {c.on_red};
    border: 2px solid {c.gold}; border-radius: 2px; padding: 8px 20px;
    font-family: {_QSS_FAMILIES}; font-weight: 600;
}}
QPushButton#primary:hover {{ background: {c.red_hover}; }}
QPushButton#primary:pressed {{ background: {c.red_pressed}; }}
QPushButton#primary:disabled {{ background: {c.button}; color: {c.muted}; border-color: {c.gold_soft}; }}
QPushButton {{
    background: {c.button}; color: {c.text};
    border: 1px solid {c.gold_soft}; border-radius: 2px; padding: 5px 14px;
}}
QPushButton:hover {{ border-color: {c.gold}; }}
QPushButton:pressed {{ background: {c.alt}; }}
QPushButton:disabled {{ color: {c.muted}; }}
QPushButton:flat {{ background: transparent; border: none; color: {c.link}; padding: 4px 6px; }}
QPushButton:flat:hover {{ text-decoration: underline; }}
QPushButton[hasMenu="true"] {{ padding-right: 26px; }}
QPushButton::menu-indicator {{ subcontrol-origin: padding; subcontrol-position: right center; right: 8px; }}
QPushButton:focus, QLineEdit:focus, QPlainTextEdit:focus {{ border: 1px solid {c.gold}; }}
QFrame#card {{
    background: {c.alt}; border: 3px double {c.gold}; border-radius: 2px;
}}
QHeaderView::section {{
    background: {c.red}; color: {c.on_red}; padding: 5px 8px;
    border: none; border-right: 1px solid {c.red_pressed}; border-bottom: 3px double {c.gold};
    font-family: {_QSS_FAMILIES}; font-weight: 600;
}}
QHeaderView::up-arrow, QHeaderView::down-arrow {{ image: none; width: 0; height: 0; }}
QTableWidget {{ gridline-color: {c.alt}; border: 1px solid {c.gold_soft}; }}
QProgressBar {{
    border: 1px solid {c.gold}; border-radius: 1px; background: {c.base};
    text-align: center; max-height: 12px;
}}
QProgressBar::chunk {{ background: {c.red}; }}
QMenuBar {{
    background: {c.red}; color: {c.on_red}; border: none; padding: 3px 12px 0 8px; spacing: 0;  /* menu words line up with the title */
}}
QMenuBar::item {{ background: transparent; padding: 4px 14px 4px 6px; border-bottom: 1px solid transparent; }}
QMenuBar::item:selected, QMenuBar::item:pressed {{ color: {c.gold}; border-bottom: 1px solid {c.gold}; }}
QMenu {{ background: {c.base}; color: {c.text}; border: 1px solid {c.gold}; padding: 4px 0; }}
QMenu::item {{ padding: 5px 22px; }}
QMenu::item:selected {{ background: {c.red}; color: {c.on_red}; }}
QMenu::separator {{ height: 1px; background: {c.gold_soft}; margin: 4px 10px; }}
QDialog, QWizard {{ background: {c.window}; }}
"""


def is_dark(app: QApplication) -> bool:
    try:
        return app.styleHints().colorScheme() == Qt.ColorScheme.Dark
    except AttributeError:  # Qt older than 6.5
        return app.palette().color(QPalette.Window).lightness() < 128


def colors(dark: bool) -> Colors:
    return DARK if dark else LIGHT


def apply_theme(app: QApplication, dark: bool | None = None) -> Colors:
    """Set the red and gold palette and style sheet on the whole app."""
    if dark is None:
        dark = is_dark(app)
    global current
    c = current = colors(dark)
    app.setStyle("Fusion")
    app.setPalette(_palette(c))
    app.setStyleSheet(_style(c))
    return c


def follow_system(app: QApplication) -> None:
    """Apply the theme now and again whenever the system switches light or dark mode."""
    apply_theme(app)
    try:
        app.styleHints().colorSchemeChanged.connect(lambda _scheme: apply_theme(app))
    except AttributeError:
        pass
