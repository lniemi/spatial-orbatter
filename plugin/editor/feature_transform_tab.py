"""The feature details' Transform tab: ORBAT Mapper's FeatureTransformations and
TransformForm.

Operations run in order on the picked features, each a card that can be switched off,
removed or folded. The result shows on the map as a red preview and becomes a new
feature in a layer, or the new shape of an existing feature, from the current time on if
asked. The operations and choices last for the session whichever feature is picked, as
the web app keeps them in its transform settings store.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from qgis.core import Qgis, QgsApplication, QgsCoordinateReferenceSystem, QgsGeometry, QgsJsonUtils
from qgis.gui import QgsMapCanvas, QgsRubberBand
from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtGui import QColor, QFont
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QTabBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from plugin.editor.feature_transforms import (
    BUFFER_DEFAULTS,
    SIMPLIFY_DEFAULTS,
    TRANSFORMATIONS,
    UNITS,
    default_operation,
    feature_value,
    result_geometry,
    submit_transform,
    transform,
    unit_value,
)
from plugin.editor.style import PanelColors, font
from plugin.scenario.control_measures import is_control_measure_layer
from plugin.utils.geojson import geometry_from_geojson

if TYPE_CHECKING:
    from plugin.editor.session import ScenarioSession

#: The preview overlay's style in FeatureTransformations.
PREVIEW_STROKE = QColor("red")
PREVIEW_FILL = QColor(188, 35, 65, 51)
PREVIEW_WIDTH = 3
PREVIEW_POINT_SIZE = 10
PREVIEW_DELAY_MS = 200
#: The simplify tolerance slider: 0 to 0.15 degrees in steps of 0.00001.
TOLERANCE_STEPS = 100_000
TOLERANCE_MAX = 0.15


@dataclass
class TransformSettings:
    """useTransformSettingsStore, and which of the two targets is showing."""

    operations: list = field(default_factory=lambda: [default_operation()])
    show_preview: bool = True
    update_at_time: bool = False
    update_feature_id: str | None = None
    target: str = "add"
    add_layer_id: str | None = None


class TransformPreview:
    """The red preview on the map: a band each for the areas, lines and points."""

    def __init__(self, canvas: QgsMapCanvas) -> None:
        self.canvas = canvas
        self.bands: list[QgsRubberBand] = []

    def show(self, geometry: dict | None) -> None:
        self.clear()
        if not geometry:
            return
        shape = geometry_from_geojson(geometry)
        groups: dict = {}
        for part in shape.asGeometryCollection():
            groups.setdefault(part.type(), []).append(part)
        wgs84 = QgsCoordinateReferenceSystem("EPSG:4326")
        for kind, parts in groups.items():
            band = QgsRubberBand(self.canvas, kind)
            band.setStrokeColor(PREVIEW_STROKE)
            band.setFillColor(PREVIEW_STROKE if kind == Qgis.GeometryType.Point else PREVIEW_FILL)
            band.setWidth(PREVIEW_WIDTH)
            if kind == Qgis.GeometryType.Point:
                # A circle takes the fill as well as the stroke; QGIS has no "full" circle.
                band.setIcon(QgsRubberBand.ICON_CIRCLE)
                band.setIconSize(PREVIEW_POINT_SIZE)
            else:
                band.setLineStyle(Qt.PenStyle.DashLine)
            band.setToGeometry(QgsGeometry.collectGeometry(parts), wgs84)
            self.bands.append(band)

    def clear(self) -> None:
        for band in self.bands:
            self.canvas.scene().removeItem(band)
        self.bands = []


class FeatureTransformTab(QWidget):
    """The Transform tab for the picked features. ``active`` says whether it is the tab
    showing, which is when its preview is on the map."""

    def __init__(
        self,
        session: ScenarioSession,
        settings: TransformSettings,
        preview: TransformPreview,
        active: bool,
        parent: QWidget | None = None,
        unit_mode: bool = False,
    ) -> None:
        super().__init__(parent)
        self.session = session
        #: The unit page's tab: the selected units' places are what is transformed.
        self.unit_mode = unit_mode
        self.settings = settings
        self.preview = preview
        self.active = False
        self.colors = PanelColors(self.palette())
        self._delay = QTimer(self)
        self._delay.setSingleShot(True)
        self._delay.setInterval(PREVIEW_DELAY_MS)
        self._delay.timeout.connect(self.refresh_preview)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 16, 0, 0)
        self._cards = QVBoxLayout()
        self._cards.setSpacing(4)
        layout.addLayout(self._cards)
        layout.addLayout(self._add_row())
        layout.addSpacing(12)
        layout.addWidget(self._targets())
        layout.addStretch(1)
        self._fill_cards()
        self.set_active(active)

    def picked(self) -> list[str]:
        state = self.session.store.state
        if self.unit_mode:
            return [each for each in self.session.selected_unit_ids if each in state.unit_map]
        return [each for each in self.session.selected_feature_ids if each in state.layer_item_map]

    def set_active(self, active: bool) -> None:
        self.active = active
        if active:
            self.refresh_preview()
        else:
            self._delay.stop()
            self.preview.clear()

    def refresh_preview(self) -> None:
        if not (self.active and self.settings.show_preview):
            self.preview.clear()
            return
        state = self.session.store.state
        if self.unit_mode:
            value = unit_value([state.unit_map[each] for each in self.picked()])
        else:
            value = feature_value([state.layer_item_map[each] for each in self.picked()])
        value = transform(value, self.settings.operations) if value is not None else None
        self.preview.show(result_geometry(value))

    def _changed(self) -> None:
        self._delay.start()

    # -- the operation cards ---------------------------------------------------------------

    def _fill_cards(self) -> None:
        while self._cards.count():
            widget = self._cards.takeAt(0).widget()
            if widget is not None:
                widget.deleteLater()
        for index, operation in enumerate(self.settings.operations):
            self._cards.addWidget(self._card(index, operation))

    def _card(self, index: int, operation: dict) -> QFrame:
        """TransformForm: a folding card with an on switch and a delete button."""
        card = QFrame()
        card.setObjectName(f"TransformOp:{index}")
        card.setStyleSheet(f".QFrame {{ border: 1px solid {self.colors.border.name()}; border-radius: 6px; }}")
        column = QVBoxLayout(card)
        column.setContentsMargins(12, 6, 6, 6)
        header = QHBoxLayout()
        labels = {value: text for text, value in TRANSFORMATIONS}
        label = labels.get(operation["transform"], operation["transform"])
        title = QToolButton()
        title.setText(label)
        title.setAutoRaise(True)
        title.setFont(font(self.font(), 14, QFont.Weight.Bold))
        title.clicked.connect(lambda: self._fold(operation))
        header.addWidget(title)
        header.addStretch(1)
        switch = QCheckBox()
        switch.setObjectName(f"TransformOp:{index}:enabled")
        switch.setToolTip("Use this transformation")
        switch.setChecked(not operation.get("disabled"))
        switch.toggled.connect(lambda on: self._set(operation, "disabled", not on))
        header.addWidget(switch)
        delete = QToolButton()
        delete.setObjectName(f"TransformOp:{index}:delete")
        delete.setIcon(QgsApplication.getThemeIcon("/mActionDeleteSelected.svg"))
        delete.setToolTip("Remove")
        delete.setAutoRaise(True)
        delete.clicked.connect(lambda: self._remove(operation))
        header.addWidget(delete)
        fold = QToolButton()
        fold.setArrowType(Qt.ArrowType.UpArrow if operation.get("isOpen", True) else Qt.ArrowType.DownArrow)
        fold.setAutoRaise(True)
        fold.clicked.connect(lambda: self._fold(operation))
        header.addWidget(fold)
        column.addLayout(header)
        if operation.get("isOpen", True):
            column.addLayout(self._form(index, operation))
        return card

    def _form(self, index: int, operation: dict) -> QVBoxLayout:
        form = QVBoxLayout()
        form.setContentsMargins(0, 4, 6, 8)
        form.addWidget(QLabel("Transformation"))
        kind = QComboBox()
        kind.setObjectName(f"TransformOp:{index}:transform")
        for text, value in TRANSFORMATIONS:
            kind.addItem(text, value)
        kind.setCurrentIndex(max(0, kind.findData(operation["transform"])))
        kind.activated.connect(lambda position: self._switch(operation, kind.itemData(position)))
        form.addWidget(kind)
        options = operation.setdefault("options", {})
        if operation["transform"] == "buffer":
            grid = QGridLayout()
            grid.setHorizontalSpacing(16)
            radius = QDoubleSpinBox()
            radius.setObjectName(f"TransformOp:{index}:radius")
            radius.setRange(-1_000_000, 1_000_000)
            radius.setDecimals(3)
            radius.setValue(float(options.get("radius", 0)))
            radius.valueChanged.connect(lambda value: self._option(operation, "radius", value))
            units = QComboBox()
            units.setObjectName(f"TransformOp:{index}:units")
            for text, value in UNITS:
                units.addItem(text, value)
            units.setCurrentIndex(max(0, units.findData(options.get("units", "kilometers"))))
            units.activated.connect(lambda position: self._option(operation, "units", units.itemData(position)))
            steps = QSpinBox()
            steps.setObjectName(f"TransformOp:{index}:steps")
            steps.setRange(1, 100)
            steps.setValue(int(options.get("steps", 8)))
            steps.valueChanged.connect(lambda value: self._option(operation, "steps", value))
            grid.addWidget(QLabel("Radius"), 0, 0)
            grid.addWidget(QLabel("Units"), 0, 1)
            grid.addWidget(radius, 1, 0)
            grid.addWidget(units, 1, 1)
            grid.addWidget(QLabel("Steps"), 2, 0)
            grid.addWidget(steps, 3, 0)
            form.addLayout(grid)
        elif operation["transform"] == "simplify":
            heading = QLabel("Simplify")
            heading.setFont(font(self.font(), 14, QFont.Weight.DemiBold))
            form.addWidget(heading)
            form.addWidget(QLabel("Tolerance"))
            line = QHBoxLayout()
            tolerance = QSlider(Qt.Orientation.Horizontal)
            tolerance.setObjectName(f"TransformOp:{index}:tolerance")
            tolerance.setRange(0, round(TOLERANCE_MAX * TOLERANCE_STEPS))
            tolerance.setValue(round(float(options.get("tolerance", 0)) * TOLERANCE_STEPS))
            readout = QLabel(f"{float(options.get('tolerance', 0)):g}")
            tolerance.valueChanged.connect(lambda value: readout.setText(f"{value / TOLERANCE_STEPS:g}"))
            tolerance.valueChanged.connect(lambda value: self._option(operation, "tolerance", value / TOLERANCE_STEPS))
            line.addWidget(tolerance, 1)
            line.addWidget(readout)
            form.addLayout(line)
        return form

    def _set(self, operation: dict, key: str, value) -> None:
        operation[key] = value
        self._changed()

    def _option(self, operation: dict, key: str, value) -> None:
        operation.setdefault("options", {})[key] = value
        self._changed()

    def _switch(self, operation: dict, kind: str) -> None:
        """Another transformation for the card, with TransformForm's starting options."""
        if kind == operation["transform"]:
            return
        operation["transform"] = kind
        defaults = {"buffer": BUFFER_DEFAULTS, "simplify": SIMPLIFY_DEFAULTS}.get(kind, {})
        operation["options"] = dict(defaults)
        # The form below the select changes with it; rebuild once this signal is done.
        QTimer.singleShot(0, self._fill_cards)
        self._changed()

    def _fold(self, operation: dict) -> None:
        operation["isOpen"] = not operation.get("isOpen", True)
        QTimer.singleShot(0, self._fill_cards)

    def _remove(self, operation: dict) -> None:
        self.settings.operations = [each for each in self.settings.operations if each is not operation]
        QTimer.singleShot(0, self._fill_cards)
        self._changed()

    def _add(self) -> None:
        self.settings.operations.append(default_operation())
        self._fill_cards()
        self._changed()

    def _add_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        add = QPushButton("+ Add")
        add.setObjectName("TransformAdd")
        add.clicked.connect(self._add)
        row.addWidget(add)
        row.addStretch(1)
        preview = QCheckBox("Show preview")
        preview.setObjectName("TransformPreview")
        preview.setChecked(self.settings.show_preview)
        preview.toggled.connect(lambda on: (setattr(self.settings, "show_preview", on), self.refresh_preview()))
        row.addWidget(preview)
        return row

    # -- where the result goes ------------------------------------------------------------

    def _targets(self) -> QWidget:
        """ "New feature" in a layer, or "Update existing" feature."""
        box = QWidget()
        column = QVBoxLayout(box)
        column.setContentsMargins(0, 0, 0, 0)
        bar = QTabBar()
        bar.setObjectName("TransformTarget")
        bar.setExpanding(True)
        bar.setDocumentMode(True)
        bar.addTab("New feature")
        bar.addTab("Update existing")
        pages = QStackedWidget()
        pages.addWidget(self._new_page())
        pages.addWidget(self._update_page())
        index = 1 if self.settings.target == "update" else 0
        bar.setCurrentIndex(index)
        pages.setCurrentIndex(index)
        bar.currentChanged.connect(lambda position: self._target_changed(position, pages))
        column.addWidget(bar)
        column.addWidget(pages)
        return box

    def _target_changed(self, index: int, pages: QStackedWidget) -> None:
        self.settings.target = "update" if index else "add"
        if index and self.picked() and not self.unit_mode:
            # As in the web app, updating starts from the first picked feature.
            self.settings.update_feature_id = self.picked()[0]
            pages.removeWidget(pages.widget(1))
            pages.insertWidget(1, self._update_page())
        pages.setCurrentIndex(index)

    def _new_page(self) -> QWidget:
        page = QWidget()
        column = QVBoxLayout(page)
        column.setContentsMargins(0, 8, 0, 0)
        column.addWidget(QLabel("Select layer"))
        layers = QComboBox()
        layers.setObjectName("TransformLayer")
        # A long name must not widen the dock: the box shows what fits.
        layers.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        layers.setMinimumContentsLength(12)
        state = self.session.store.state
        for layer_id in reversed(state.layer_stack):
            layer = state.layer_stack_map.get(layer_id) or {}
            if layer.get("kind") == "overlay" and not is_control_measure_layer(layer):
                layers.addItem(layer.get("name") or "", layer_id)
        chosen = next(
            (each for each in (self.settings.add_layer_id, self.session.active_layer_id) if layers.findData(each) >= 0),
            None,
        )
        layers.setCurrentIndex(max(0, layers.findData(chosen)))
        layers.activated.connect(lambda position: setattr(self.settings, "add_layer_id", layers.itemData(position)))
        column.addWidget(layers)
        create = QPushButton("Create feature")
        create.setObjectName("TransformCreate")
        create.setEnabled(layers.count() > 0)
        create.clicked.connect(lambda: self._submit(layer_id=layers.currentData()))
        column.addWidget(create, 0, Qt.AlignmentFlag.AlignRight)
        return page

    def _update_page(self) -> QWidget:
        page = QWidget()
        column = QVBoxLayout(page)
        column.setContentsMargins(0, 8, 0, 0)
        column.addWidget(QLabel("Select feature"))
        features = QComboBox()
        features.setObjectName("TransformFeature")
        # A long name must not widen the dock: the box shows what fits.
        features.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        features.setMinimumContentsLength(12)
        state = self.session.store.state
        for layer_id in reversed(state.layer_stack):
            layer = state.layer_stack_map.get(layer_id) or {}
            if layer.get("kind") != "overlay" or not layer.get("items"):
                continue
            if features.count():
                features.insertSeparator(features.count())
            for item_id in layer["items"]:
                item = state.layer_item_map.get(item_id) or {}
                features.addItem(item.get("name") or item_id, item_id)
        features.setCurrentIndex(features.findData(self.settings.update_feature_id))
        features.activated.connect(
            lambda position: setattr(self.settings, "update_feature_id", features.itemData(position))
        )
        column.addWidget(features)
        at_time = QCheckBox(f"Update geometry at {self.session.format_time(state.current_time)}")
        at_time.setObjectName("TransformAtTime")
        at_time.setChecked(self.settings.update_at_time)
        at_time.toggled.connect(lambda on: setattr(self.settings, "update_at_time", on))
        column.addWidget(at_time)
        update = QPushButton("Update feature")
        update.setObjectName("TransformUpdate")
        update.setEnabled(features.currentIndex() >= 0)
        features.currentIndexChanged.connect(lambda position: update.setEnabled(position >= 0))
        update.clicked.connect(lambda: self._submit(feature_id=features.currentData()))
        column.addWidget(update, 0, Qt.AlignmentFlag.AlignRight)
        return page

    def _submit(self, layer_id: str | None = None, feature_id: str | None = None) -> None:
        submit_transform(
            self.session.store,
            [] if self.unit_mode else self.picked(),
            self.settings.operations,
            layer_id=layer_id,
            feature_id=feature_id,
            at_time=self.settings.update_at_time,
            unit_ids=self.picked() if self.unit_mode else None,
        )
        self.preview.clear()
