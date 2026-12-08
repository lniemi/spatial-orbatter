"""Colours and fonts the editor panels share.

ORBAT Mapper's sidebar is near-white with stone greys (spec section 9.1). Here the same tones
are blended from the widget palette, text into base, so the panels follow QGIS's light and
dark themes instead of hard-coding one.
"""

from __future__ import annotations

from qgis.PyQt.QtCore import QSize, Qt
from qgis.PyQt.QtGui import QColor, QFont, QPainter, QPalette
from qgis.PyQt.QtWidgets import QLabel, QWidget


def mix(first: QColor, second: QColor, amount: float) -> QColor:
    """``first`` moved ``amount`` of the way towards ``second``."""
    return QColor(
        round(first.red() + (second.red() - first.red()) * amount),
        round(first.green() + (second.green() - first.green()) * amount),
        round(first.blue() + (second.blue() - first.blue()) * amount),
    )


class PanelColors:
    def __init__(self, palette: QPalette) -> None:
        self.base = palette.color(QPalette.ColorRole.Base)
        self.text = palette.color(QPalette.ColorRole.Text)
        self.muted_text = mix(self.text, self.base, 0.45)
        self.band = mix(self.base, self.text, 0.04)
        self.border = mix(self.base, self.text, 0.09)
        self.hover = mix(self.base, self.text, 0.03)
        self.selected = mix(self.base, self.text, 0.10)
        self.drop = QColor("#1447e6")
        self.recording = QColor("#dc2626")
        self.now_marker = QColor("#7f1d1d")
        self.event = QColor("#f59e0b")
        self.histogram = QColor(251, 141, 61)


def font(base: QFont, pixel_size: int, weight: int = QFont.Weight.Normal) -> QFont:
    result = QFont(base)
    result.setPixelSize(pixel_size)
    result.setWeight(weight)
    return result


class ElidedLabel(QLabel):
    """A label for a name of any length in a narrow panel: it asks for little width,
    shows what fits with an ellipsis and keeps the whole text as its tooltip, so a long
    name cannot push a dock wider than it is."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setToolTip(text)

    def minimumSizeHint(self) -> QSize:
        return QSize(32, super().minimumSizeHint().height())

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        box = self.contentsRect()
        text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, box.width())
        painter.drawText(box, int(self.alignment() | Qt.AlignmentFlag.AlignVCenter), text)
        painter.end()
