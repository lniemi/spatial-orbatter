"""A layout that wraps its widgets onto as many rows as the width needs."""

from __future__ import annotations

from typing import List, Optional

from qgis.PyQt.QtCore import QPoint, QRect, QSize, Qt
from qgis.PyQt.QtWidgets import (
    QLayout,
    QLayoutItem,
    QSizePolicy,
    QWidget,
)


def _enum(owner, scope: str, member: str):
    """``owner.scope.member`` on Qt6, ``owner.member`` on Qt5."""
    scoped = getattr(owner, scope, None)
    value = getattr(scoped, member, None) if scoped is not None else None
    return value if value is not None else getattr(owner, member)


_NO_ORIENTATION = None
try:
    _NO_ORIENTATION = Qt.Orientations()  # Qt5
except Exception:  # pragma: no cover - Qt6
    _NO_ORIENTATION = Qt.Orientation(0)


def _policy_bits(policy) -> int:
    """Integer value of a QSizePolicy.Policy on both Qt5 (int-like) and Qt6 (enum)."""
    try:
        return int(policy)
    except Exception:
        return int(getattr(policy, "value", 0))


_EXPAND_FLAG = _policy_bits(_enum(QSizePolicy, "PolicyFlag", "ExpandFlag"))


class FlowLayout(QLayout):
    """Lays items out left-to-right and wraps to a new line when the width runs out.

    Port of Qt's "Flow Layout" example, plus one addition: an item whose widget has a
    horizontally *expanding* size policy is stretched to the end of its line (used for
    the layer combo so it fills the row it lands on).
    """

    def __init__(self, parent: Optional[QWidget] = None, margin: int = -1, spacing: int = 6):
        super().__init__(parent)
        self._items: List[QLayoutItem] = []
        if margin >= 0:
            self.setContentsMargins(margin, margin, margin, margin)
        self.setSpacing(spacing)

    # -- QLayout interface ------------------------------------------------------
    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> Optional[QLayoutItem]:
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> Optional[QLayoutItem]:
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        return _NO_ORIENTATION

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, apply=True)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        left, top, right, bottom = self.getContentsMargins()
        return size + QSize(left + right, top + bottom)

    # -- layout algorithm -------------------------------------------------------
    def _do_layout(self, rect: QRect, apply: bool) -> int:
        left, top, right, bottom = self.getContentsMargins()
        area = rect.adjusted(left, top, -right, -bottom)
        spacing = max(self.spacing(), 0)
        x, y, line_height = area.x(), area.y(), 0
        line: List[tuple] = []  # (item, QRect) for the current line

        def flush_line() -> None:
            if not line or not apply:
                return
            item, geometry = line[-1]
            widget = item.widget()
            if widget is not None and _policy_bits(widget.sizePolicy().horizontalPolicy()) & _EXPAND_FLAG:
                geometry.setRight(area.right())
            for it, geo in line:
                it.setGeometry(geo)

        for item in self._items:
            hint = item.sizeHint()
            next_x = x + hint.width() + spacing
            if next_x - spacing > area.right() + 1 and line_height > 0:
                flush_line()
                line.clear()
                x = area.x()
                y += line_height + spacing
                next_x = x + hint.width() + spacing
                line_height = 0
            line.append((item, QRect(QPoint(x, y), hint)))
            x = next_x
            line_height = max(line_height, hint.height())
        flush_line()
        return y + line_height - rect.y() + bottom
