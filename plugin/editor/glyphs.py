"""Small line icons painted with QPainter, in the style of the heroicons and Material
Design icons ORBAT Mapper's panels use. Each draws inside ``rect`` in ``color``."""

from __future__ import annotations

from qgis.PyQt.QtCore import QPointF, QRectF, Qt
from qgis.PyQt.QtGui import QColor, QPainter, QPainterPath, QPen


def _pen(color: QColor, width: float) -> QPen:
    pen = QPen(color, width)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return pen


def chevron(painter: QPainter, rect: QRectF, direction: str, color: QColor, width: float = 1.8) -> None:
    """A chevron pointing ``right``, ``down`` or ``up``."""
    c = rect.center()
    h = min(rect.width(), rect.height()) / 4
    if direction == "right":
        points = [QPointF(c.x() - h / 2, c.y() - h), QPointF(c.x() + h / 2, c.y()), QPointF(c.x() - h / 2, c.y() + h)]
    elif direction == "down":
        points = [QPointF(c.x() - h, c.y() - h / 2), QPointF(c.x(), c.y() + h / 2), QPointF(c.x() + h, c.y() - h / 2)]
    else:
        points = [QPointF(c.x() - h, c.y() + h / 2), QPointF(c.x(), c.y() - h / 2), QPointF(c.x() + h, c.y() + h / 2)]
    painter.setPen(_pen(color, width))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPolyline(*points)


def dots_vertical(painter: QPainter, rect: QRectF, color: QColor) -> None:
    c = rect.center()
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    for dy in (-5, 0, 5):
        painter.drawEllipse(QPointF(c.x(), c.y() + dy), 1.5, 1.5)


def eye(painter: QPainter, rect: QRectF, color: QColor, crossed: bool = False) -> None:
    c = rect.center()
    w, h = rect.width() * 0.42, rect.height() * 0.26
    path = QPainterPath()
    path.moveTo(c.x() - w, c.y())
    path.quadTo(c.x(), c.y() - 2 * h, c.x() + w, c.y())
    path.quadTo(c.x(), c.y() + 2 * h, c.x() - w, c.y())
    painter.setPen(_pen(color, 1.5))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(path)
    painter.setBrush(color)
    painter.drawEllipse(c, h * 0.8, h * 0.8)
    if crossed:
        painter.drawLine(QPointF(c.x() - w, c.y() - w * 0.8), QPointF(c.x() + w, c.y() + w * 0.8))


def lock(painter: QPainter, rect: QRectF, color: QColor) -> None:
    c = rect.center()
    body = QRectF(c.x() - 5, c.y() - 1, 10, 7)
    painter.setPen(_pen(color, 1.5))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawRoundedRect(body, 1.5, 1.5)
    painter.drawArc(QRectF(c.x() - 3.5, c.y() - 7, 7, 8), 0, 180 * 16)


def dot(painter: QPainter, center: QPointF, radius: float, color: QColor) -> None:
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawEllipse(center, radius, radius)


def filter_lines(painter: QPainter, rect: QRectF, color: QColor, plus: bool = False) -> None:
    """mdi's filter-variant: three lines narrowing downwards; with ``plus`` (a filter is
    on) a small plus at the lower right."""
    painter.setPen(_pen(color, 2.0))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
    for index, (inset, dy) in enumerate(((0.16, 0.3), (0.3, 0.5), (0.42, 0.7))):
        right = x + w * (1 - inset)
        if plus and index == 2:
            right = x + w * 0.5
        painter.drawLine(QPointF(x + w * inset, y + h * dy), QPointF(right, y + h * dy))
    if plus:
        painter.setPen(_pen(color, 1.6))
        cx, cy, arm = x + w * 0.76, y + h * 0.72, w * 0.14
        painter.drawLine(QPointF(cx - arm, cy), QPointF(cx + arm, cy))
        painter.drawLine(QPointF(cx, cy - arm), QPointF(cx, cy + arm))
