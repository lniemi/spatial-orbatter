"""The feature details' Style tab: ORBAT Mapper's ScenarioFeature{Visibility,Marker,Stroke,
Arrow,Fill,Text}Settings.

Each control writes its part of the feature's ``style`` as one undo step, merged into what
the style has; what it lacks shows ORBAT Mapper's defaults (``src/geo/simplestyle.ts``).
Which sections show depends on the feature's shape: points get Symbol, lines Stroke and
Arrows, areas and circles Stroke and Fill, and everything but circles Text. Sliders write
once they are let go; a zoom range writes after it rests, without rebuilding the page
under the mouse.

The map draws all of it except line-end arrows, which are kept for ORBAT Mapper but not
drawn yet.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Callable

from qgis.gui import QgsRangeSlider
from qgis.PyQt.QtCore import QPointF, QRectF, QSize, Qt, QTimer, pyqtSignal
from qgis.PyQt.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap
from qgis.PyQt.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QSlider,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from qgis.utils import iface

from plugin.editor.feature_layers import css_color, feature_kind, text_size
from plugin.editor.map_layers import map_zoom
from plugin.editor.style import PanelColors, font, mix
from plugin.editor.toe_grid import whole

if TYPE_CHECKING:
    from plugin.editor.session import ScenarioSession

#: PopoverColorPicker's colours (src/components/colors.ts).
COLORS = (
    ("Black", "Black"),
    ("Slate", "#64748b"),
    ("Purple", "#a855f7"),
    ("Blue", "#3b82f6"),
    ("Green", "#22c55e"),
    ("Yellow", "#eab308"),
    ("Pink", "#ec4899"),
    ("Rose", "#f43f5e"),
)
SIZES = (("S", "small"), ("M", "medium"), ("L", "large"))
SHAPES = (
    ("Circle", "circle"),
    ("Cross", "cross"),
    ("Hexagon", "hexagon"),
    ("Pentagon", "pentagon"),
    ("Star", "star"),
    ("Square", "square"),
    ("Triangle", "triangle"),
    ("X", "x"),
)
STROKE_STYLES = (("Solid", "solid"), ("Dashed", "dashed"), ("Dotted", "dotted"))
ARROWS = (
    ("None", "none"),
    ("Arrow", "arrow"),
    ("Arrow (open)", "arrow-open"),
    ("Arrow (curved)", "arrow-curved"),
    ("Arrow (stealth)", "arrow-stealth"),
    ("Arrow (double)", "arrow-double"),
    ("Hand drawn", "arrow-hand-drawn"),
    ("Hand drawn (double)", "arrow-double-hand-drawn"),
    ("Dot", "dot"),
    ("Square", "square"),
    ("Diamond", "diamond"),
    ("Bar", "bar"),
)
PLACEMENTS = (("Point", "point"), ("Line", "line"))
ALIGNMENTS = (("Left", "left"), ("Center", "center"), ("Right", "right"), ("Start", "start"), ("End", "end"))
#: How long a zoom range rests before it is written, as for units' zoom limits.
ZOOM_COMMIT_MS = 120
#: RadioGroupItem's padding around 14 px text (px-5 py-3) and a 20 px marker (px-2 py-2).
SIZE_BUTTON = (50, 44)
SHAPE_BUTTON = (36, 36)
#: The text settings' selects and number inputs are max-w-[10rem].
TEXT_FIELD_WIDTH = 160
#: A slider's readout: 5ch after a 16 px gap (grid-cols-[1fr_5ch] gap-4).
READOUT_WIDTH = 56
#: DrawMarker's shapes: corners, the inner radius of stars and crosses, and the turn.
MARKER_SHAPES = {
    "square": (4, None, math.pi / 4),
    "pentagon": (5, None, 0.0),
    "hexagon": (6, None, math.pi / 2),
    "triangle": (3, None, 0.0),
    "star": (5, 4, 0.0),
    "cross": (4, 0, 0.0),
    "x": (4, 0, math.pi / 4),
}


def _swatch(colour: str | None, size: int = 16) -> QIcon:
    """A round swatch of the colour; None is white with a red stroke through it."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor("#a1a1aa"), 1))
    painter.setBrush(css_color(colour) if colour else QColor("white"))
    painter.drawEllipse(QRectF(1.5, 1.5, size - 3, size - 3))
    if not colour:
        painter.setPen(QPen(QColor("#dc2626"), 1.5))
        painter.drawLine(QPointF(4, size - 4), QPointF(size - 4, 4))
    painter.end()
    return QIcon(pixmap)


def _marker_icon(shape: str, colour: str) -> QIcon:
    """DrawMarker, point for point: the shape in its colour with a near-white edge, which
    only shows on a checked button; crosses are strokes of the colour."""
    pixmap = QPixmap(20, 20)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.translate(10, 10)
    path = QPainterPath()
    if shape in MARKER_SHAPES:
        corners, inner, turn = MARKER_SHAPES[shape]
        points = corners if inner is None else corners * 2
        for index in range(points):
            reach = 10 if inner is None or index % 2 == 0 else inner
            angle = turn - math.pi / 2 + index * 2 * math.pi / points
            point = QPointF(reach * math.cos(angle), reach * math.sin(angle))
            if index == 0:
                path.moveTo(point)
            else:
                path.lineTo(point)
        path.closeSubpath()
    else:
        path.addEllipse(QPointF(0, 0), 5, 5)
    painter.fillPath(path, QColor(colour))
    edge = QPen(QColor(colour if shape in ("cross", "x") else "#fafafa"), 2)
    edge.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.strokePath(path, edge)
    painter.end()
    return QIcon(pixmap)


class _ColorPicker(QToolButton):
    """PopoverColorPicker: a swatch and the colour's name, and a menu of ORBAT Mapper's
    colours, None where it is allowed, and a custom colour."""

    picked = pyqtSignal(object)

    def __init__(self, value: str | None, none: bool = False) -> None:
        super().__init__()
        self._value = value
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.setIcon(_swatch(value, 24))
        self.setIconSize(QSize(24, 24))
        # ORBAT Mapper's ghost button: the swatch and the name, no frame and no menu arrow.
        self.setStyleSheet(
            "QToolButton { border: none; border-radius: 6px; padding: 4px 8px 4px 4px; }"
            f"QToolButton:hover {{ background: {PanelColors(self.palette()).selected.name()}; }}"
            "QToolButton::menu-indicator { image: none; width: 0; }"
        )
        name = next((label for label, colour in COLORS if value and colour.lower() == value.lower()), None)
        self.setText((name or value or "None").upper())
        menu = QMenu(self)
        if none:
            menu.addAction(_swatch(None), "None", lambda _checked=False: self.picked.emit(None))
        for label, colour in COLORS:
            menu.addAction(_swatch(colour), label, lambda _checked=False, chosen=colour: self.picked.emit(chosen))
        menu.addSeparator()
        menu.addAction("Custom color…", self._custom)
        self.setMenu(menu)

    def _custom(self) -> None:
        chosen = QColorDialog.getColor(QColor(self._value or "#555555"), self, "Custom color")
        if chosen.isValid():
            self.picked.emit(chosen.name())


class FeatureStyleTab(QWidget):
    """The Style tab of one feature. ``quietly(action)`` runs a write without the details
    page rebuilding under the control that made it."""

    def __init__(
        self,
        session: ScenarioSession,
        feature: dict,
        locked: bool,
        quietly: Callable[[Callable[[], None]], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.session = session
        self.feature_id = feature["id"]
        self.quietly = quietly
        self.colors = PanelColors(self.palette())
        style = feature.get("style") or {}
        kind = feature_kind(feature)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 8, 0, 0)
        self._layout.setSpacing(6)
        self._visibility(style)
        if kind in ("Point", "MultiPoint", "GeometryCollection"):
            self._symbol(style)
        if kind != "Point":
            self._stroke(style)
        if kind == "LineString":
            self._arrows(style)
        if kind not in ("Point", "LineString"):
            self._fill(style)
        if kind != "Circle":
            self._text(style)
        self._layout.addStretch(1)
        self.setEnabled(not locked)

    def _write(self, patch: dict) -> None:
        store = self.session.store
        store.update_feature(self.feature_id, {"style": patch})
        # The next drawn feature takes this one's style, as in ORBAT Mapper.
        self.session.draw_style = dict((store.state.layer_item_map.get(self.feature_id) or {}).get("style") or {})

    def _grid(self, title: str) -> QGridLayout:
        heading = QLabel(title)
        heading.setFont(font(self.font(), 14, QFont.Weight.DemiBold))
        heading.setContentsMargins(0, 10, 0, 2)
        self._layout.addWidget(heading)
        grid = QGridLayout()
        # ORBAT Mapper's controls start 84 px in, the gap included, and a slider leaves
        # room for its readout, which selects below it leave empty. Seven 36 px shapes a
        # row need both columns.
        grid.setHorizontalSpacing(0)
        grid.setColumnMinimumWidth(0, 84)
        grid.setColumnStretch(1, 1)
        grid.setColumnMinimumWidth(2, READOUT_WIDTH)
        grid.setVerticalSpacing(8)
        self._layout.addLayout(grid)
        return grid

    # -- controls --------------------------------------------------------------------------

    def _picker(self, key: str, value: str | None, none: bool = False, keys: tuple = ()) -> _ColorPicker:
        """A colour for ``key``, and the same colour for every key in ``keys``."""
        picker = _ColorPicker(value, none)
        picker.setObjectName(f"FeatureStyle:{key}")
        picker.picked.connect(lambda colour: self._write(dict.fromkeys((key, *keys), colour)))
        return picker

    def _choices(self, key: str, options: tuple, current: str, per_row: int, colour: str | None = None) -> QGridLayout:
        """RadioGroupItems: text on a framed muted face, or marker shapes drawn in
        ``colour`` on a plain one; the checked one takes the text colour."""
        shapes = colour is not None
        colors = self.colors
        checked = mix(colors.text, colors.base, 0.2 if shapes else 0.0).name()
        frame = colors.band.name() if shapes else colors.border.name()
        sheet = (
            f"QToolButton {{ background: {colors.band.name()}; border: 1px solid {frame}; border-radius: 6px;"
            " font-size: 14px; font-weight: 600; }"
            f"QToolButton:hover {{ background: {colors.selected.name()}; }}"
            f"QToolButton:checked {{ background: {checked}; border-color: {checked}; color: {colors.base.name()}; }}"
        )
        grid = QGridLayout()
        grid.setSpacing(4 if shapes else 8)
        group = QButtonGroup(self)
        for index, (label, value) in enumerate(options):
            button = QToolButton()
            button.setObjectName(f"FeatureStyle:{key}:{value}")
            button.setCheckable(True)
            button.setChecked(value == current)
            button.setToolTip(label)
            button.setFixedSize(QSize(*(SHAPE_BUTTON if shapes else SIZE_BUTTON)))
            button.setStyleSheet(sheet)
            if colour is None:
                button.setText(label)
            else:
                button.setIcon(_marker_icon(value, colour))
                button.setIconSize(QSize(20, 20))
            button.clicked.connect(lambda _checked=False, chosen=value: self._write({key: chosen}))
            group.addButton(button)
            grid.addWidget(button, index // per_row, index % per_row)
        grid.setColumnStretch(per_row, 1)
        return grid

    def _slider(self, grid: QGridLayout, row: int, label: str, key: str, span: tuple, value: int, scale: int) -> None:
        """A slider whose value, divided by ``scale``, is written once the handle is let
        go; the readout follows the handle."""
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setObjectName(f"FeatureStyle:{key}")
        slider.setRange(*span)
        slider.setValue(value)
        slider.setTracking(False)
        readout = QLabel()
        readout.setIndent(16)

        def show(position: int) -> None:
            readout.setText(f"{position} px" if scale == 1 else f"{position}%")

        show(value)
        slider.sliderMoved.connect(show)
        slider.valueChanged.connect(show)
        slider.valueChanged.connect(lambda position: self._write({key: whole(position / scale)}))
        grid.addWidget(QLabel(label), row, 0)
        grid.addWidget(slider, row, 1)
        grid.addWidget(readout, row, 2)

    def _combo(self, key: str, options: tuple, current: str) -> QComboBox:
        combo = QComboBox()
        combo.setObjectName(f"FeatureStyle:{key}")
        for label, value in options:
            combo.addItem(label, value)
        combo.setCurrentIndex(max(0, combo.findData(current)))
        combo.activated.connect(lambda index: self._write({key: combo.itemData(index)}))
        return combo

    def _zoom_row(self, grid: QGridLayout, row: int, low_key: str, high_key: str, style: dict) -> None:
        """ZoomSelector: the zoom levels a feature or its label shows at, written quietly
        once the range rests."""
        low, high = int(style.get(low_key, 0)), int(style.get(high_key, 24))
        slider = QgsRangeSlider(Qt.Orientation.Horizontal)
        slider.setObjectName(f"FeatureStyle:{low_key}")
        slider.setRangeLimits(0, 24)
        slider.setRange(low, high)
        values = QLabel(f"{low} to {high}")
        now = QLabel(f"The map is at zoom {map_zoom(iface.mapCanvas()):.1f}.")
        now.setStyleSheet(f"color: {self.colors.muted_text.name()};")
        column = QVBoxLayout()
        line = QHBoxLayout()
        line.addWidget(slider, 1)
        line.addWidget(values)
        column.addLayout(line)
        column.addWidget(now)
        grid.addWidget(QLabel("Zoom levels"), row, 0, Qt.AlignmentFlag.AlignTop)
        grid.addLayout(column, row, 1, 1, 2)
        rest = QTimer(slider)
        rest.setSingleShot(True)
        rest.setInterval(ZOOM_COMMIT_MS)
        rest.timeout.connect(
            lambda: self.quietly(lambda: self._write({low_key: slider.lowerValue(), high_key: slider.upperValue()}))
        )

        def moved(minimum: int, maximum: int) -> None:
            values.setText(f"{minimum} to {maximum}")
            rest.start()

        slider.rangeChanged.connect(moved)

    # -- sections --------------------------------------------------------------------------

    def _visibility(self, style: dict) -> None:
        grid = self._grid("Visibility")
        limit = QCheckBox()
        limit.setObjectName("FeatureStyle:limitVisibility")
        limit.setChecked(bool(style.get("limitVisibility")))
        limit.toggled.connect(lambda on: self._write({"limitVisibility": on}))
        grid.addWidget(QLabel("Limit"), 0, 0)
        grid.addWidget(limit, 0, 1)
        if limit.isChecked():
            self._zoom_row(grid, 1, "minZoom", "maxZoom", style)

    def _symbol(self, style: dict) -> None:
        """The point marker. Its colour is also the stroke and fill, as in ORBAT Mapper."""
        grid = self._grid("Symbol")
        colour = style.get("marker-color") or "black"
        grid.addWidget(QLabel("Color"), 0, 0)
        grid.addWidget(self._picker("marker-color", colour, keys=("fill", "stroke")), 0, 1, Qt.AlignmentFlag.AlignLeft)
        grid.addWidget(QLabel("Size"), 1, 0)
        grid.addLayout(self._choices("marker-size", SIZES, style.get("marker-size") or "medium", 3), 1, 1, 1, 2)
        grid.addWidget(QLabel("Shape"), 2, 0, Qt.AlignmentFlag.AlignTop)
        shapes = self._choices("marker-symbol", SHAPES, style.get("marker-symbol") or "circle", 7, colour)
        grid.addLayout(shapes, 2, 1, 1, 2)

    def _stroke(self, style: dict) -> None:
        grid = self._grid("Stroke")
        grid.addWidget(QLabel("Color"), 0, 0)
        grid.addWidget(self._picker("stroke", style.get("stroke") or "#555555"), 0, 1, Qt.AlignmentFlag.AlignLeft)
        self._slider(grid, 1, "Width", "stroke-width", (1, 10), int(style.get("stroke-width", 2)), 1)
        self._slider(
            grid, 2, "Opacity", "stroke-opacity", (0, 100), round(float(style.get("stroke-opacity", 1)) * 100), 100
        )
        grid.addWidget(QLabel("Style"), 3, 0)
        grid.addWidget(self._combo("stroke-style", STROKE_STYLES, style.get("stroke-style") or "solid"), 3, 1)

    def _arrows(self, style: dict) -> None:
        grid = self._grid("Arrows")
        for row, (label, key) in enumerate((("Start", "arrow-start"), ("End", "arrow-end"))):
            grid.addWidget(QLabel(label), row, 0)
            grid.addWidget(self._combo(key, ARROWS, style.get(key) or "none"), row, 1)

    def _fill(self, style: dict) -> None:
        """The area's fill; None, as ORBAT Mapper's null, leaves it unfilled."""
        grid = self._grid("Fill")
        grid.addWidget(QLabel("Color"), 0, 0)
        colour = style["fill"] if "fill" in style else "#555555"
        grid.addWidget(self._picker("fill", colour, none=True), 0, 1, Qt.AlignmentFlag.AlignLeft)
        self._slider(
            grid, 1, "Opacity", "fill-opacity", (0, 100), round(float(style.get("fill-opacity", 0.25)) * 100), 100
        )

    def _text(self, style: dict) -> None:
        grid = self._grid("Text")
        label = QCheckBox()
        label.setObjectName("FeatureStyle:showLabel")
        label.setChecked(bool(style.get("showLabel")))
        label.toggled.connect(lambda on: self._write({"showLabel": on}))
        grid.addWidget(QLabel("Label"), 0, 0)
        grid.addWidget(label, 0, 1)
        if not label.isChecked():
            return
        self._zoom_row(grid, 1, "textMinZoom", "textMaxZoom", style)
        fields = [
            ("Placement", self._combo("text-placement", PLACEMENTS, style.get("text-placement") or "point")),
            ("Alignment", self._combo("text-align", ALIGNMENTS, style.get("text-align") or "center")),
        ]
        size = QSpinBox()
        size.setObjectName("FeatureStyle:text-size")
        size.setRange(6, 72)
        size.setValue(round(text_size(style)))
        size.editingFinished.connect(lambda: self._write({"text-size": size.value()}))
        fields.insert(0, ("Size", size))
        for text, key, default in (("Offset X", "text-offset-x", 15), ("Offset Y", "text-offset-y", 0)):
            box = QSpinBox()
            box.setObjectName(f"FeatureStyle:{key}")
            box.setRange(-500, 500)
            box.setValue(int(style.get(key, default)))
            box.editingFinished.connect(lambda field=box, name=key: self._write({name: field.value()}))
            fields.append((text, box))
        for row, (text, field) in enumerate(fields, start=2):
            field.setFixedWidth(TEXT_FIELD_WIDTH)
            grid.addWidget(QLabel(text), row, 0)
            grid.addWidget(field, row, 1, Qt.AlignmentFlag.AlignLeft)
