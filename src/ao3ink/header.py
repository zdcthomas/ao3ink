"""The title band at the top of the main window: the name in inscription capitals,
a subtitle, and a gold Greek-key frieze along the bottom. The menu bar above it
shares its red, so the two read as one header."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from . import theme

TITLE = "AO3 Ink"
SUBTITLE = "Stories from the Archive, delivered to your reader"

BAND_H = 76     # the red band
FRIEZE_H = 22   # the Greek-key strip under it


def draw_meander(p: QPainter, rect: QRectF, color: QColor) -> None:
    """A running Greek key: one hook per period, joined by a rail along the bottom."""
    p.save()
    p.setClipRect(rect)
    g = (rect.height() - 4) / 8.0  # grid unit; the key is 8 units tall
    pen = QPen(color, max(1.2, g * 0.9))
    pen.setJoinStyle(Qt.MiterJoin)
    pen.setCapStyle(Qt.SquareCap)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    top = rect.top() + 2
    period = 8 * g
    x = rect.left() + g
    unit = [(0, 8), (0, 0), (6, 0), (6, 6), (2, 6), (2, 2), (4, 2), (4, 4)]
    while x < rect.right():
        path = QPainterPath(QPointF(x + unit[0][0] * g, top + unit[0][1] * g))
        for ux, uy in unit[1:]:
            path.lineTo(x + ux * g, top + uy * g)
        p.drawPath(path)
        p.drawLine(QPointF(x, top + 8 * g), QPointF(x + period, top + 8 * g))
        x += period
    p.restore()


class HeaderBand(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(BAND_H + FRIEZE_H)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setAccessibleName(f"{TITLE}. {SUBTITLE}")

    def paintEvent(self, _ev) -> None:
        c = theme.current
        gold, red, deep = QColor(c.gold), QColor(c.red), QColor(c.red_pressed)
        cream = QColor(c.on_red)
        w = self.width()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        # Red band, a little darker at the bottom, like light falling on cloth.
        grad = QLinearGradient(0, 0, 0, BAND_H)
        grad.setColorAt(0, red)
        grad.setColorAt(1, deep)
        p.fillRect(QRectF(0, 0, w, BAND_H), grad)

        # Frieze: dark red strip, gold rules above and below, Greek key between them.
        strip = QRectF(0, BAND_H, w, FRIEZE_H)
        p.fillRect(strip, deep.darker(125))
        p.setPen(QPen(gold, 1.5))
        p.drawLine(QPointF(0, BAND_H + 0.75), QPointF(w, BAND_H + 0.75))
        p.drawLine(QPointF(0, BAND_H + FRIEZE_H - 0.75), QPointF(w, BAND_H + FRIEZE_H - 0.75))
        draw_meander(p, strip.adjusted(0, 2.5, 0, -2.5), gold)

        # Name and subtitle.
        tx = 14  # lines up with the menu words and the buttons below
        title = theme.display_font(QFont(self.font()), 1.0)
        title.setPointSizeF(max(self.font().pointSizeF(), 9) * 1.9)
        title.setLetterSpacing(QFont.PercentageSpacing, 118)
        sub = QFont(title)
        sub.setCapitalization(QFont.MixedCase)
        sub.setLetterSpacing(QFont.PercentageSpacing, 100)
        sub.setWeight(QFont.Normal)
        sub.setItalic(True)
        sub.setPointSizeF(max(self.font().pointSizeF(), 9) * 1.05)
        tm, sm = QFontMetricsF(title), QFontMetricsF(sub)
        block = tm.height() + 2 + sm.height()
        y = (BAND_H - block) / 2
        p.setFont(title)
        p.setPen(cream)
        p.drawText(QPointF(tx, y + tm.ascent()), TITLE)
        p.setFont(sub)
        p.setPen(gold.lighter(115))
        p.drawText(QPointF(tx, y + tm.height() + 2 + sm.ascent()), SUBTITLE)

        # A thin gold rule under the name, ending in a small lozenge.
        rule_y = y + tm.height() - 1
        title_w = tm.horizontalAdvance(TITLE)
        p.setPen(QPen(gold, 1))
        p.drawLine(QPointF(tx, rule_y), QPointF(tx + title_w, rule_y))
        p.setPen(Qt.NoPen)
        p.setBrush(gold)
        d = 3.0
        lx = tx + title_w + d + 2
        p.drawPolygon([QPointF(lx - d, rule_y), QPointF(lx, rule_y - d), QPointF(lx + d, rule_y), QPointF(lx, rule_y + d)])
        p.end()
