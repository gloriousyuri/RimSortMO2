"""
A small matching set of line icons for the MO2 toolbar, drawn with QPainter.

Drawn at run time in one stroke style and one colour so the toolbar buttons
match each other, instead of mixing icon files from different sets.
"""

import math
from collections.abc import Callable

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

ICON_COLOR = QColor("#d6d6d6")
DISABLED_COLOR = QColor("#6a6a6a")

Drawer = Callable[[QPainter], None]


def _arrow_head(painter: QPainter, tip: QPointF, angle: float, size: float) -> None:
    """Two short strokes forming an arrow head pointing along ``angle``."""
    for side in (-1, 1):
        a = angle + math.pi + side * math.radians(35)
        painter.drawLine(
            tip, QPointF(tip.x() + size * math.cos(a), tip.y() + size * math.sin(a))
        )


def _draw_refresh(p: QPainter) -> None:
    rect = QRectF(5, 5, 14, 14)
    p.drawArc(rect, 60 * 16, 290 * 16)
    tip = QPointF(
        12 + 7 * math.cos(math.radians(60)), 12 - 7 * math.sin(math.radians(60))
    )
    _arrow_head(p, tip, math.radians(-30), 4)


def _draw_restore(p: QPainter) -> None:
    rect = QRectF(5, 5, 14, 14)
    p.drawArc(rect, 200 * 16, -290 * 16)
    tip = QPointF(
        12 + 7 * math.cos(math.radians(200)), 12 - 7 * math.sin(math.radians(200))
    )
    _arrow_head(p, tip, math.radians(110), 4)
    p.drawLine(QPointF(12, 8.5), QPointF(12, 12))
    p.drawLine(QPointF(12, 12), QPointF(14.5, 13.5))


def _draw_clear(p: QPainter) -> None:
    p.drawLine(QPointF(5, 7), QPointF(19, 7))
    p.drawLine(QPointF(10, 7), QPointF(10.5, 4.5))
    p.drawLine(QPointF(10.5, 4.5), QPointF(13.5, 4.5))
    p.drawLine(QPointF(13.5, 4.5), QPointF(14, 7))
    path = QPainterPath(QPointF(6.5, 7))
    path.lineTo(7.5, 19.5)
    path.lineTo(16.5, 19.5)
    path.lineTo(17.5, 7)
    p.drawPath(path)
    p.drawLine(QPointF(10.5, 10), QPointF(10.5, 16.5))
    p.drawLine(QPointF(13.5, 10), QPointF(13.5, 16.5))


def _draw_swap(p: QPainter) -> None:
    # "Use this instead": one mod swapped for another
    p.drawLine(QPointF(5, 9), QPointF(18, 9))
    _arrow_head(p, QPointF(18.5, 9), 0, 4)
    p.drawLine(QPointF(19, 15), QPointF(6, 15))
    _arrow_head(p, QPointF(5.5, 15), math.pi, 4)


def _draw_dependencies(p: QPainter) -> None:
    p.drawRoundedRect(QRectF(9, 3.5, 6, 5), 1, 1)
    p.drawRoundedRect(QRectF(3.5, 15.5, 6, 5), 1, 1)
    p.drawRoundedRect(QRectF(14.5, 15.5, 6, 5), 1, 1)
    p.drawLine(QPointF(12, 8.5), QPointF(12, 12))
    p.drawLine(QPointF(6.5, 12), QPointF(17.5, 12))
    p.drawLine(QPointF(6.5, 12), QPointF(6.5, 15.5))
    p.drawLine(QPointF(17.5, 12), QPointF(17.5, 15.5))


def _draw_sort(p: QPainter) -> None:
    for y, width in ((7, 9), (12, 6.5), (17, 4)):
        p.drawLine(QPointF(4.5, y), QPointF(4.5 + width, y))
    p.drawLine(QPointF(17, 5), QPointF(17, 19))
    _arrow_head(p, QPointF(17, 19.5), math.pi / 2, 4)


def _draw_save(p: QPainter) -> None:
    path = QPainterPath(QPointF(5, 5))
    path.lineTo(16, 5)
    path.lineTo(19, 8)
    path.lineTo(19, 19)
    path.lineTo(5, 19)
    path.closeSubpath()
    p.drawPath(path)
    p.drawRect(QRectF(8, 5, 7, 4.5))
    p.drawRect(QRectF(8, 13, 8, 6))


def _draw_zip(p: QPainter) -> None:
    # A box with an arrow going in: install or update from a zip
    path = QPainterPath(QPointF(8, 10))
    path.lineTo(4.5, 10)
    path.lineTo(4.5, 19.5)
    path.lineTo(19.5, 19.5)
    path.lineTo(19.5, 10)
    path.lineTo(16, 10)
    p.drawPath(path)
    p.drawLine(QPointF(12, 3.5), QPointF(12, 15))
    _arrow_head(p, QPointF(12, 15.5), math.pi / 2, 4.5)


DRAWERS: dict[str, Drawer] = {
    "refresh": _draw_refresh,
    "restore": _draw_restore,
    "clear": _draw_clear,
    "swap": _draw_swap,
    "dependencies": _draw_dependencies,
    "sort": _draw_sort,
    "save": _draw_save,
    "zip": _draw_zip,
}


def _render(drawer: Drawer, color: QColor, size: int) -> QPixmap:
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(size / 24, size / 24)
    pen = QPen(color, 1.7)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    drawer(painter)
    painter.end()
    return pixmap


def line_icon(name: str) -> QIcon:
    """One of the toolbar icons, with a dimmed version for disabled buttons."""
    drawer = DRAWERS[name]
    icon = QIcon()
    for size in (16, 20, 24, 32, 48):
        icon.addPixmap(_render(drawer, ICON_COLOR, size), QIcon.Mode.Normal)
        icon.addPixmap(_render(drawer, DISABLED_COLOR, size), QIcon.Mode.Disabled)
    return icon
