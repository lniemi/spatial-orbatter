"""ORBAT Mapper's Graphics tab (ControlMeasuresTabPanel.vue): the control-measure
catalogue beside the map.

Every kind the library draws, under its entity's heading with its preview, narrowed by
typing (every word must appear in a kind's id, name, entity, type or description) and by
a filter: points, lines, areas, the mission tasks or the generic graphics. A click on a
kind starts drawing it. The point symbols of symbol set 25, which the web app lists as
tiles here too, are placed from "Point symbol…", through the symbol picker.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qgis.PyQt.QtCore import QSize, Qt, pyqtSignal
from qgis.PyQt.QtGui import QFont
from qgis.PyQt.QtWidgets import (
    QButtonGroup,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from plugin.core.settings import SpatialOrbatterSettings as Settings
from plugin.editor import control_measure_library as library
from plugin.editor.control_measure_picker import kind_icon, kind_options, search
from plugin.editor.style import PanelColors, font

if TYPE_CHECKING:
    from plugin.editor.session import ScenarioSession

KIND_ROLE = Qt.ItemDataRole.UserRole + 1
#: (filter, chip text); a geometry, or one entity of the catalogue.
FILTERS = (
    ("all", "All"),
    ("point", "Points"),
    ("line", "Lines"),
    ("area", "Areas"),
    ("tasks", "Tasks"),
    ("generic", "Generic"),
)
ENTITY_FILTERS = {"tasks": "Mission Tasks", "generic": "Generic Graphics"}


class GraphicsTab(QWidget):
    #: A kind was clicked: start drawing it.
    measurePicked = pyqtSignal(str)
    #: "Point symbol…": pick one of the standard's point symbols and place it.
    pointSymbolRequested = pyqtSignal()

    def __init__(self, session: ScenarioSession, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self.colors = PanelColors(self.palette())
        self.filter = "all"
        self._options: list[dict] | None = None
        self._shown: tuple | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 8)
        layout.setSpacing(8)
        self.query = QLineEdit()
        self.query.setObjectName("GraphicsSearch")
        self.query.setPlaceholderText("Search control measures…")
        self.query.setClearButtonEnabled(True)
        self.query.textChanged.connect(lambda _text: self._fill())
        layout.addWidget(self.query)

        chips = QHBoxLayout()
        chips.setSpacing(4)
        self.chips: dict[str, QToolButton] = {}
        # A group each for the filters and the size units: left to themselves, checkable
        # buttons of one parent exclude each other across both rows.
        filters = QButtonGroup(self)
        for value, text in FILTERS:
            chip = QToolButton()
            chip.setObjectName(f"GraphicsFilter:{value}")
            chip.setText(text)
            chip.setCheckable(True)
            filters.addButton(chip)
            chip.setChecked(value == self.filter)
            chip.setStyleSheet(
                f"QToolButton {{ border: 1px solid {self.colors.border.name()}; border-radius: 4px; padding: 2px 7px; }}"
                f" QToolButton:checked {{ background: {self.colors.text.name()}; color: {self.colors.base.name()}; }}"
            )
            chip.clicked.connect(lambda _checked=False, v=value: self._set_filter(v))
            chips.addWidget(chip)
            self.chips[value] = chip
        chips.addStretch(1)
        layout.addLayout(chips)

        hint_row = QHBoxLayout()
        hint = QLabel("Click to draw.")
        hint.setFont(font(self.font(), 12))
        hint.setStyleSheet(f"color: {self.colors.muted_text.name()};")
        hint_row.addWidget(hint, 1)
        point = QPushButton("Point symbol…")
        point.setObjectName("GraphicsPointSymbol")
        point.setToolTip("Place one of the standard's point symbols: checkpoints, contact points and the like")
        point.clicked.connect(self.pointSymbolRequested)
        hint_row.addWidget(point)
        # Size of new point symbols: on screen, or on the ground at what they measure now.
        current = Settings.get_setting(Settings.POINT_SYMBOL_SIZE_UNIT)
        units = QButtonGroup(self)
        for unit, text, tip in (
            ("pixels", "px", "New point symbols keep their size on screen"),
            ("meters", "m", "New point symbols are sized on the ground and scale with the map"),
        ):
            chip = QToolButton()
            chip.setObjectName(f"GraphicsPointUnit:{unit}")
            chip.setText(text)
            chip.setToolTip(tip)
            chip.setCheckable(True)
            units.addButton(chip)
            chip.setChecked(unit == current)
            chip.clicked.connect(
                lambda _checked=False, u=unit: Settings.set_setting(Settings.POINT_SYMBOL_SIZE_UNIT, u)
            )
            hint_row.addWidget(chip)
        layout.addLayout(hint_row)

        self.list = QListWidget()
        self.list.setObjectName("GraphicsList")
        self.list.setIconSize(QSize(32, 32))
        self.list.setFrameShape(QListWidget.Shape.NoFrame)
        self.list.itemClicked.connect(self._pick)
        self.list.itemActivated.connect(self._pick)
        layout.addWidget(self.list, 1)
        self.empty = QLabel("No matching control measures.")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setStyleSheet(f"color: {self.colors.muted_text.name()};")
        self.empty.hide()
        layout.addWidget(self.empty)
        self.total = QLabel()
        self.total.setObjectName("GraphicsTotal")
        self.total.setFont(font(self.font(), 12))
        self.total.setStyleSheet(f"color: {self.colors.muted_text.name()};")
        layout.addWidget(self.total)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        # Filled when first shown: 175 previews are not drawn for a tab nobody opens.
        self._fill()

    def _set_filter(self, value: str) -> None:
        self.filter = value
        self._fill()

    def _hits(self) -> list[dict]:
        if self._options is None:
            catalog = library.catalog()
            self._options = [{**option, "geometry": catalog[option["id"]].get("geometry")} for option in kind_options()]
        hits = search(self._options, self.query.text())
        if self.filter == "all":
            return hits
        entity = ENTITY_FILTERS.get(self.filter)
        if entity:
            return [option for option in hits if option["entity"] == entity]
        return [option for option in hits if option["geometry"] == self.filter]

    def _fill(self) -> None:
        if not self.isVisible():
            return
        hits = self._hits()
        shown = (self.filter, tuple(option["id"] for option in hits))
        if shown == self._shown:
            return
        self._shown = shown
        self.list.clear()
        self.empty.setVisible(not hits)
        self.list.setVisible(bool(hits))
        ratio = self.devicePixelRatioF()
        heading_font = font(self.font(), 12, QFont.Weight.Medium)
        text, base = self.colors.text.name(), self.colors.base.name()
        entity = None
        for option in hits:
            if option["entity"] != entity:
                entity = option["entity"]
                heading = QListWidgetItem(entity)
                heading.setFlags(Qt.ItemFlag.NoItemFlags)
                heading.setFont(heading_font)
                heading.setForeground(self.colors.muted_text)
                self.list.addItem(heading)
            item = QListWidgetItem(kind_icon(option["id"], 32, text, base, ratio), option["name"])
            item.setData(KIND_ROLE, option["id"])
            item.setSizeHint(QSize(0, 40))
            item.setToolTip(option["qualifier"] or option["name"])
            self.list.addItem(item)
        total = len(self._options or [])
        self.total.setText(
            f"{len(hits)} of {total} control measures" if len(hits) != total else f"{total} control measures"
        )

    def _pick(self, item: QListWidgetItem | None) -> None:
        kind = item.data(KIND_ROLE) if item is not None else None
        if kind and self.session.is_open:
            self.measurePicked.emit(kind)
