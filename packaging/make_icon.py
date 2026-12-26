"""Draw packaging/icon.png: a gold ink drop over a Greek key, on the app's red.

Run it again only to change the icon:
    QT_QPA_PLATFORM=offscreen python packaging/make_icon.py
"""
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QLinearGradient, QPainter, QPainterPath, QPen

from ao3ink.header import draw_meander

GOLD, CREAM = QColor("#D9B24C"), QColor("#FBF3DF")
app = QGuiApplication([])
img = QImage(1024, 1024, QImage.Format_ARGB32)
img.fill(Qt.transparent)
p = QPainter(img)
p.setRenderHint(QPainter.Antialiasing)

# macOS icons leave a margin: an 824-pixel tile in a 1024-pixel picture.
tile = QRectF(100, 100, 824, 824)
grad = QLinearGradient(tile.topLeft(), tile.bottomLeft())
grad.setColorAt(0, QColor("#A32626"))
grad.setColorAt(1, QColor("#6E1414"))
p.setPen(Qt.NoPen)
p.setBrush(grad)
p.drawRoundedRect(tile, 185, 185)
p.setBrush(Qt.NoBrush)
p.setPen(QPen(GOLD, 14))
p.drawRoundedRect(tile.adjusted(34, 34, -34, -34), 152, 152)

drop = QPainterPath(QPointF(512, 210))
drop.cubicTo(545, 330, 672, 410, 672, 535)
drop.cubicTo(672, 625, 600, 690, 512, 690)
drop.cubicTo(424, 690, 352, 625, 352, 535)
drop.cubicTo(352, 410, 479, 330, 512, 210)
fill = QLinearGradient(352, 210, 672, 690)
fill.setColorAt(0, QColor("#EBCB74"))
fill.setColorAt(1, QColor("#B8922E"))
p.setPen(Qt.NoPen)
p.setBrush(fill)
p.drawPath(drop)
shine = QPainterPath(QPointF(415, 530))
shine.cubicTo(415, 590, 455, 628, 505, 636)
p.setBrush(Qt.NoBrush)
p.setPen(QPen(CREAM, 20, Qt.SolidLine, Qt.RoundCap))
p.drawPath(shine)

draw_meander(p, QRectF(280, 745, 458, 80), GOLD)
p.end()
img.save(str(Path(__file__).with_name("icon.png")))
