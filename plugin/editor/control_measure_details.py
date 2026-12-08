"""ORBAT Mapper's ControlMeasureDetails: the details panel of a picked control measure.

Its header (the kind's polyline icon in the measure's colour, its name, its kind), the
actions, then the Style tab (control_measure_style), the Amplifiers tab
(control_measure_amplifiers), the Details tab (the kind, its entity and type, the
library's description of it, the measure's own description) and the State tab of its
timed changes. Several measures picked together show how many, their sizes set together,
Clear and Delete selected.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qgis.core import QgsApplication
from qgis.PyQt.QtCore import QSize, Qt, QTimer
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from qgis.utils import iface

from plugin.editor import control_measure_library
from plugin.editor.control_measure_amplifiers import ControlMeasureAmplifiersTab
from plugin.editor.control_measure_layers import ZOOM0_METRES_PER_PIXEL, measure_icon
from plugin.editor.control_measure_style import ControlMeasureStyleTab, SizeFields
from plugin.editor.details_panel import FeaturePage, _clear
from plugin.editor.feature_layers import css_color
from plugin.editor.map_layers import map_zoom
from plugin.scenario import control_measures

if TYPE_CHECKING:
    from plugin.editor.session import ScenarioSession

STYLE_TAB, AMPLIFIERS_TAB, DETAILS_TAB, STATE_TAB = range(4)


def map_resolution() -> float:
    """The map's Web Mercator metres per pixel, the scale sizes are converted at."""
    return ZOOM0_METRES_PER_PIXEL / 2 ** map_zoom(iface.mapCanvas())


class ControlMeasurePage(FeaturePage):
    STATE_HEADING = "Control measure state"

    def __init__(self, session: ScenarioSession, parent: QWidget | None = None) -> None:
        super().__init__(session, parent)
        self.tab_index = STYLE_TAB
        # Whether the Style tab's Advanced section is open, kept across rebuilds.
        self.ui_state: dict = {}
        session.controlMeasureEditChanged.connect(self._shape_edit_changed)
        session.controlMeasureLabelDragChanged.connect(lambda _on: self._shape_edit_changed())

    def _shape_edit_changed(self) -> None:
        if self.isVisible() and self.feature_id:
            self.build()

    def build(self) -> None:
        scroll = self.verticalScrollBar().value()
        _clear(self.body)
        store = self.session.store
        measure = store.state.layer_item_map.get(self.feature_id) if store else None
        if measure is None:
            return
        picked = [f for f in self.session.selected_feature_ids if f in store.state.layer_item_map]
        if len(picked) > 1:
            self._several(picked)
            return
        catalog = control_measure_library.catalog()
        meta = catalog.get(measure.get("graphicKind"))
        layer = store.state.layer_stack_map.get(measure.get("_pid")) or {}
        header = QHBoxLayout()
        icon = QLabel()
        color = control_measures.resolved_color(control_measures.projection_inputs(measure))
        icon.setPixmap(measure_icon(css_color(color) if meta else self.colors.muted_text, 24).pixmap(24, 24))
        header.addWidget(icon, 0, Qt.AlignmentFlag.AlignVCenter)
        names = QVBoxLayout()
        names.addWidget(self.heading(control_measures.label(measure, catalog)))
        kind = self.muted((meta or {}).get("name") or str(measure.get("graphicKind") or ""), 12)
        if meta is None:
            kind.setText(f"{kind.text()}  ⚠")
            kind.setToolTip(
                f"Unsupported control measure kind '{measure.get('graphicKind')}' — kept in the scenario, but not drawn"
            )
        names.addWidget(kind)
        header.addLayout(names, 1)
        self.body.addLayout(header)
        locked = bool(measure.get("locked") or layer.get("locked"))
        editing = self.session.control_measure_edit_id == self.feature_id
        actions = [
            (
                "/mActionZoomToSelected.svg",
                "Zoom to control measure",
                lambda: self.zoomRequested.emit([self.feature_id]),
            )
        ]
        if not locked:
            actions += [
                ("/mActionDuplicateFeature.svg", "Duplicate control measure", self._duplicate),
                ("/propertyicons/symbology.svg", "Change control measure style", lambda: self._show_tab(STYLE_TAB)),
            ]
            if meta is not None:
                actions += [("/mActionVertexTool.svg", "Edit shape", self._toggle_shape_edit)]
                if control_measure_library.can_reverse(measure.get("graphicKind")):
                    actions += [("/mActionReverseLine.svg", "Reverse direction", self._reverse)]
            actions += [("/mActionToggleEditing.svg", "Edit data", self._start_edit)]
        row = QHBoxLayout()
        row.setSpacing(4)
        for icon, tip, handler in actions:
            button = QToolButton()
            button.setObjectName(f"ControlMeasureAction:{tip}")
            button.setIcon(QgsApplication.getThemeIcon(icon))
            button.setIconSize(QSize(20, 20))
            button.setAutoRaise(True)
            button.setToolTip(tip)
            button.setCheckable(tip == "Edit shape")
            button.setChecked(tip == "Edit shape" and editing)
            button.clicked.connect(lambda _checked=False, run=handler: run())
            row.addWidget(button)
        row.addStretch(1)
        self.body.addLayout(row)
        if editing:
            self.body.addWidget(self._shape_edit_box())
        tabs = QTabWidget()
        tabs.setDocumentMode(True)
        tabs.addTab(ControlMeasureStyleTab(measure, locked, self._write, map_resolution, self.ui_state), "Style")
        tabs.addTab(ControlMeasureAmplifiersTab(measure, locked, self._write), "Text labels")
        tabs.addTab(self._measure_details_tab(measure, meta, locked), "Details")
        tabs.addTab(self._state_tab(measure, locked), "State")
        tabs.setCurrentIndex(self.tab_index)
        tabs.currentChanged.connect(self._tab_changed)
        self.body.addWidget(tabs, 1)
        # A write rebuilds the page under the control that made it; keep the place.
        QTimer.singleShot(0, lambda: self.verticalScrollBar().setValue(scroll))

    def _write(self, data: dict) -> None:
        """A change from the tabs; a shape edit open on the measure closes, keeping its
        work, and opens again over the change."""
        editing = self.session.control_measure_edit_id == self.feature_id
        if editing:
            self.session.edit_control_measure("")
        self.session.store.update_control_measure(self.feature_id, data)
        if editing:
            self.session.edit_control_measure(self.feature_id)

    def _reverse(self) -> None:
        """Reverse direction: the line or arrow run the other way, as one undo step."""
        store = self.session.store
        measure = store.state.layer_item_map.get(self.feature_id)
        if measure is None:
            return
        inputs = control_measures.projection_inputs(measure)
        turned = control_measure_library.reverse(
            inputs.get("graphicKind"), inputs.get("controlPoints") or [], inputs.get("options")
        )
        if turned:
            store.update_control_measure(
                self.feature_id,
                {key: turned[key] for key in ("controlPoints", "options") if turned.get(key) is not None},
            )

    def _toggle_shape_edit(self) -> None:
        editing = self.session.control_measure_edit_id == self.feature_id
        self.session.edit_control_measure("" if editing else self.feature_id)

    def _shape_edit_box(self) -> QFrame:
        """The strip under the actions while the shape is edited: what to do, Done, "Move
        labels" and "Reset positions"."""
        box = QFrame()
        box.setObjectName("ControlMeasureShapeEdit")
        box.setStyleSheet(
            f"QFrame#ControlMeasureShapeEdit {{ border: 1px solid {self.colors.border.name()}; border-radius: 6px;"
            f" background: {self.colors.band.name()}; }}"
        )
        column = QVBoxLayout(box)
        column.setContentsMargins(8, 8, 8, 8)
        top = QHBoxLayout()
        label_drag = self.session.control_measure_label_drag
        hint = "Click a label to select it, then drag or rotate it." if label_drag else "Drag the handles to reshape."
        top.addWidget(self.muted(f"{hint} Ctrl+Z undoes within the edit."), 1)
        done = QPushButton("Done")
        done.clicked.connect(lambda: self.session.edit_control_measure(""))
        top.addWidget(done, 0, Qt.AlignmentFlag.AlignTop)
        column.addLayout(top)
        bottom = QHBoxLayout()
        move = QCheckBox("Move labels")
        move.setChecked(label_drag)
        move.toggled.connect(self.session.set_control_measure_label_drag)
        bottom.addWidget(move, 1)
        reset = QPushButton("Reset positions")
        reset.setToolTip("Reset label positions to their default placement")
        reset.clicked.connect(lambda: self._write({"amplifierPlacements": {}}))
        bottom.addWidget(reset)
        column.addLayout(bottom)
        return box

    def _show_tab(self, index: int) -> None:
        self.tab_index = index
        self.build()

    def _several(self, picked: list[str]) -> None:
        """The multi-select view: how many, Clear, their sizes together, Delete selected."""
        store = self.session.store
        header = QHBoxLayout()
        header.addWidget(self.heading(f"{len(picked)} control measures selected"), 1)
        clear = QPushButton("Clear")
        clear.clicked.connect(lambda: self.session.clear_selection())
        header.addWidget(clear)
        self.body.addLayout(header)
        targets = []
        for measure_id in picked:
            measure = store.state.layer_item_map[measure_id]
            if measure.get("graphicKind") in control_measure_library.catalog():
                options = control_measures.projection_inputs(measure).get("options")
                targets.append((measure_id, measure["graphicKind"], options))
        sizes = SizeFields(targets, map_resolution, self.colors)
        sizes.edited.connect(self._write_sizes)
        if sizes.count:
            self.body.addWidget(sizes)
        delete = QPushButton("Delete selected")
        delete.clicked.connect(lambda: self._delete(picked))
        self.body.addWidget(delete)
        self.body.addStretch(1)

    def _write_sizes(self, updates: list) -> None:
        store = self.session.store
        with store.transaction("Control measure sizes"):
            for measure_id, options in updates:
                store.update_control_measure(measure_id, {"options": options})

    def _measure_details_tab(self, measure: dict, meta: dict | None, locked: bool) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 16, 0, 0)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(1, 1)
        rows = [("Kind", (meta or {}).get("name") or str(measure.get("graphicKind") or ""))]
        if meta:
            rows += [("Entity", meta.get("entity") or ""), ("Type", meta.get("entityType") or "")]
        for row, (term, value) in enumerate(rows):
            grid.addWidget(self.muted(term), row, 0)
            text = QLabel(value)
            text.setWordWrap(True)
            grid.addWidget(text, row, 1)
        layout.addLayout(grid)
        if meta and meta.get("description"):
            layout.addWidget(self.muted(meta["description"]))
        if self.editing and not locked:
            self._edit_form(measure, layout)
        elif measure.get("description"):
            self.field(layout, "Description", measure["description"], markdown=True)
        layout.addStretch(1)
        return page

    def _start_edit(self) -> None:
        self.editing = True
        self.tab_index = DETAILS_TAB
        self.build()

    def follows_time(self) -> bool:
        store = self.session.store
        measure = store.state.layer_item_map.get(self.feature_id) if store else None
        return bool(measure and measure.get("state")) and self.tab_index == STATE_TAB and not self.editing
