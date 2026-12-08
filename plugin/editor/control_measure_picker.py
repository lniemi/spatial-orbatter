"""ORBAT Mapper's ControlMeasurePickerDialog: every kind the library has, found by typing.

The kinds come in the library's order under their entity's heading, each with its preview,
its name and its type; every word typed must appear in a kind's id, name, entity, type or
description. Arrow keys walk the list and Enter or a double click picks, which also pins
the kind to the toolbar's menu; a row's pin button pins or unpins it without picking.
"""

from __future__ import annotations

from functools import lru_cache

from qgis.core import QgsApplication
from qgis.PyQt.QtCore import QEvent, QSize, Qt
from qgis.PyQt.QtGui import QColor, QFont, QIcon
from qgis.PyQt.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from plugin.editor import control_measure_library as library
from plugin.editor.control_measure_amplifiers import preview_pixmap
from plugin.editor.control_measure_draw import pin_kind, pinned_kinds, toggle_pinned
from plugin.editor.style import PanelColors, font

KIND_ROLE = Qt.ItemDataRole.UserRole + 1


def kind_options() -> list[dict]:
    """controlMeasurePicker's options: each kind with its heading, its type line and the
    lowercase text a search looks through."""
    options = []
    for kind, meta in library.catalog().items():
        qualifier = " — ".join(part for part in (meta.get("entityType"), meta.get("entitySubtype")) if part)
        haystack = " ".join(
            (kind, meta.get("name") or "", meta.get("entity") or "", qualifier, meta.get("description") or "")
        )
        options.append(
            {
                "id": kind,
                "name": meta.get("name") or kind,
                "entity": meta.get("entity") or "",
                "qualifier": qualifier,
                "search": haystack.lower(),
            }
        )
    return options


def search(options: list[dict], query: str) -> list[dict]:
    terms = query.lower().split()
    return [option for option in options if all(term in option["search"] for term in terms)]


@lru_cache(maxsize=1024)
def kind_icon(kind: str, size: int, color: str, background: str, ratio: float) -> QIcon:
    """A kind's preview glyph as an icon, drawn once per colour and size."""
    return QIcon(preview_pixmap(kind, size, QColor(color), QColor(background), ratio))


class ControlMeasurePickerDialog(QDialog):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Control measures")
        self.setObjectName("ControlMeasurePicker")
        self.resize(520, 640)
        self.chosen: str | None = None
        self.colors = PanelColors(self.palette())
        self.options = kind_options()
        layout = QVBoxLayout(self)
        description = QLabel("Search for a control measure to draw...")
        description.setStyleSheet(f"color: {self.colors.muted_text.name()};")
        layout.addWidget(description)
        self.query = QLineEdit()
        self.query.setObjectName("ControlMeasurePickerSearch")
        self.query.setPlaceholderText("Search control measures...")
        self.query.installEventFilter(self)
        layout.addWidget(self.query)
        self.list = QListWidget()
        self.list.setObjectName("ControlMeasurePickerList")
        self.list.setIconSize(QSize(32, 32))
        self.list.itemActivated.connect(self._pick)
        layout.addWidget(self.list, 1)
        self.empty = QLabel("No control measures found")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setVisible(False)
        layout.addWidget(self.empty)
        self.query.textChanged.connect(self._fill)
        self.query.returnPressed.connect(lambda: self._pick(self.list.currentItem()))
        self._fill("")

    def _fill(self, query: str) -> None:
        self.list.clear()
        hits = search(self.options, query)
        self.empty.setVisible(not hits)
        self.list.setVisible(bool(hits))
        pinned = set(pinned_kinds())
        ratio = self.devicePixelRatioF()
        heading_font = font(self.font(), 12, QFont.Weight.Medium)
        entity = None
        for option in hits:
            if option["entity"] != entity:
                entity = option["entity"]
                heading = QListWidgetItem(entity)
                heading.setFlags(Qt.ItemFlag.NoItemFlags)
                heading.setFont(heading_font)
                heading.setForeground(self.colors.muted_text)
                self.list.addItem(heading)
            item = QListWidgetItem()
            item.setData(KIND_ROLE, option["id"])
            item.setSizeHint(QSize(0, 48))
            self.list.addItem(item)
            self.list.setItemWidget(item, self._row(option, option["id"] in pinned, ratio))
        first = next((self.list.item(i) for i in range(self.list.count()) if self.list.item(i).data(KIND_ROLE)), None)
        if first is not None:
            self.list.setCurrentItem(first)

    def _row(self, option: dict, pinned: bool, ratio: float) -> QWidget:
        row = QWidget()
        row.setObjectName(f"ControlMeasurePickerRow:{option['id']}")
        layout = QHBoxLayout(row)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(12)
        glyph = QLabel()
        glyph.setPixmap(
            kind_icon(option["id"], 32, self.colors.text.name(), self.colors.base.name(), ratio).pixmap(32, 32)
        )
        layout.addWidget(glyph)
        names = QVBoxLayout()
        names.setSpacing(0)
        names.addWidget(QLabel(option["name"]))
        if option["qualifier"]:
            qualifier = QLabel(option["qualifier"])
            qualifier.setFont(font(self.font(), 12))
            qualifier.setStyleSheet(f"color: {self.colors.muted_text.name()};")
            names.addWidget(qualifier)
        layout.addLayout(names, 1)
        pin = QToolButton()
        pin.setObjectName(f"ControlMeasurePin:{option['id']}")
        pin.setAutoRaise(True)
        pin.setCheckable(True)
        pin.setChecked(pinned)
        pin.setIcon(QgsApplication.getThemeIcon("/mActionPinLabels.svg"))
        pin.setToolTip("Remove from toolbar" if pinned else "Add to toolbar")

        def flip(on: bool) -> None:
            toggle_pinned(option["id"])
            pin.setToolTip("Remove from toolbar" if on else "Add to toolbar")

        pin.toggled.connect(flip)
        layout.addWidget(pin)
        return row

    def _pick(self, item: QListWidgetItem | None) -> None:
        kind = item.data(KIND_ROLE) if item is not None else None
        if kind:
            pin_kind(kind)
            self.chosen = kind
            self.accept()

    def eventFilter(self, watched, event) -> bool:
        """Up and Down walk the list while the search has the keyboard."""
        if (
            watched is self.query
            and event.type() == QEvent.Type.KeyPress
            and event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down)
        ):
            step = -1 if event.key() == Qt.Key.Key_Up else 1
            row = self.list.currentRow() + step
            while 0 <= row < self.list.count() and not self.list.item(row).data(KIND_ROLE):
                row += step
            if 0 <= row < self.list.count():
                self.list.setCurrentRow(row)
            return True
        return super().eventFilter(watched, event)
