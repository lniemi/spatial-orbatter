"""The details page's Style tab for a control measure: ORBAT Mapper's
ControlMeasureStyleSettings, ControlMeasureEchelonSelect and
ControlMeasureExtendedStyleSettings with its size and parameter fields.

What each kind offers comes from the library's own metadata through
control_measure_library.panel: stroke width where the kind paints a stroke, colour and
fill only for Generic Graphics, smoothing and a multiline label where the kind declares
them, then its size pairs and the appearance parameters the tab does not already hold,
the advanced ones folded away. Every control writes one settled change, one undo step;
sliders write when they are let go.
"""

from __future__ import annotations

import math
from typing import Callable

from qgis.PyQt.QtCore import QPointF, QSize, Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor, QFont, QIcon, QPainter, QPen, QPixmap
from qgis.PyQt.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSlider,
    QToolButton,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from plugin.editor import control_measure_library as library
from plugin.editor import symbols
from plugin.editor.feature_style import _ColorPicker
from plugin.editor.style import PanelColors, font
from plugin.scenario import control_measures
from plugin.scenario.symbology import STANDARD_IDENTITY_VALUES as IDENTITIES

STROKE_WIDTH_DEFAULT = 2
STROKE_WIDTHS = (("Thin", 1), ("Medium", STROKE_WIDTH_DEFAULT), ("Heavy", 4))
#: The registry entity whose kinds carry no doctrinal colour, the only ones the UI colours.
GENERIC_GRAPHICS_ENTITY = "Generic Graphics"
#: Options the Style grid already holds, left out of the extended settings.
STYLE_OWNED_OPTION_KEYS = ("smooth", "smoothResolution", "multilineLabel")
#: The label size pair's bounds, which the web app keeps rather than the registry's.
LABEL_SIZE_PARAMS = {
    "m": {
        "label": "Label size",
        "description": "Label text height in meters.",
        "type": "number",
        "min": 50,
        "max": 20000,
        "step": 50,
        "unit": "m",
    },
    "px": {
        "label": "Label size",
        "description": "Label text height in screen pixels.",
        "type": "number",
        "min": 8,
        "max": 48,
        "step": 1,
        "unit": "px",
    },
}
#: ControlMeasureEchelonSelect's echelon codes, for the friendly unit symbol beside each.
ECHELON_CODES = {
    "none": "00",
    "team": "11",
    "squad": "12",
    "section": "13",
    "platoon": "14",
    "company": "15",
    "battalion": "16",
    "regiment": "17",
    "brigade": "18",
    "division": "21",
    "corps": "22",
    "army": "23",
    "army-group": "24",
    "region": "25",
    "command": "26",
}
#: The grid's label column, the gap included, as in the plain features' Style tab.
LABEL_COLUMN = 84


def fill_pattern_label(pattern: str) -> str:
    """ "reverse-hatch" as "Reverse hatch"."""
    words = pattern.replace("-", " ")
    return words[:1].upper() + words[1:]


def fill_patterns() -> list[str]:
    return ["solid", *(pattern["id"] for pattern in library.preview_patterns()["patterns"])]


def number_text(value) -> str:
    """A number as JavaScript prints it: 750, 0.3, 18.75."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    if float(value).is_integer() and abs(value) < 1e21:
        return str(int(value))
    return repr(float(value))


def size_pair_parameter(meta: dict, pair: dict, unit: str) -> dict:
    """sizePairParameter: the label pair with the web app's bounds, else the registry's
    parameter for the pair's key in that unit."""
    key = pair["pixels"] if unit == "px" else pair["meters"]
    if pair.get("captureOnDraw") and pair.get("rendering") == "text":
        return {**LABEL_SIZE_PARAMS[unit], "key": key, "label": pair["label"]}
    found = next((each for each in meta.get("params") or [] if each["key"] == key), None)
    return found or {"key": key, "label": pair["label"], "type": "number", "unit": unit, "min": 1, "step": 1}


def reset_sizes(kind: str, options: dict | None, metres_per_pixel: float | None) -> dict | None:
    """resetControlMeasureSizesForResolution: every size pair back to its default pixels
    at this scale, in metres; None when there is none or no scale."""
    meta = library.catalog().get(kind)
    if not meta or not metres_per_pixel or not math.isfinite(metres_per_pixel) or metres_per_pixel <= 0:
        return None
    defaults = library.default_options(kind)
    result = dict(options or {})
    reset = False
    for pair in meta.get("sizePairs") or []:
        chosen = pair.get("defaultValue") if pair.get("defaultUnit") == "px" else None
        pixels = chosen if chosen is not None else defaults.get(pair["pixels"])
        if isinstance(pixels, bool) or not isinstance(pixels, (int, float)) or not math.isfinite(pixels) or pixels <= 0:
            continue
        result.pop(pair["pixels"], None)
        result[pair["meters"]] = pixels * metres_per_pixel
        reset = True
    if not reset:
        return None
    result.pop("metersPerPixel", None)
    return result


def edit_sizes(targets: list, dimension: str, unit: str, metres_per_pixel: float | None, value=None) -> list | None:
    """editControlMeasureSizes: ``(id, options)`` for each ``(id, kind, options)`` target
    with the pair in ``unit``, set to ``value`` when given; None when any fails."""
    if value is not None and (not math.isfinite(value) or value <= 0):
        return None
    updates = []
    for target_id, kind, options in targets:
        pair = next(
            (each for each in (library.catalog().get(kind) or {}).get("sizePairs") or [] if each["id"] == dimension),
            None,
        )
        if pair is None:
            return None
        source = options
        if value is not None:
            source = {key: each for key, each in (options or {}).items() if key not in (pair["pixels"], pair["meters"])}
            source[pair["pixels"] if unit == "px" else pair["meters"]] = value
        result = library.switch_size(kind, dimension, source, unit, metres_per_pixel)
        if result.get("status") != "converted":
            return None
        updates.append((target_id, result["options"]))
    return updates


def _toggle_sheet(colors: PanelColors) -> str:
    checked = colors.selected.name()
    return (
        f"QToolButton {{ border: 1px solid {colors.border.name()}; border-radius: 6px; padding: 4px 6px;"
        " font-size: 12px; }"
        f"QToolButton:hover {{ background: {colors.hover.name()}; }}"
        f"QToolButton:checked {{ background: {checked}; }}"
    )


def _line_icon(width: int, color: QColor) -> QIcon:
    """ControlMeasureStrokeWidthChoices' face: a 40 px line that thick."""
    pixmap = QPixmap(40, 12)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setPen(QPen(color, width))
    painter.drawLine(QPointF(0, 6), QPointF(40, 6))
    painter.end()
    return QIcon(pixmap)


class Toggles(QWidget):
    """A ToggleGroup: one of a few choices, the picked one shaded."""

    chosen = pyqtSignal(object)

    def __init__(self, choices: list, current, colors: PanelColors, per_row: int | None = None) -> None:
        super().__init__()
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(4)
        per_row = per_row or (len(choices) if len(choices) <= 4 else math.ceil(len(choices) / 2))
        self.group = QButtonGroup(self)
        for index, choice in enumerate(choices):
            text, value, icon = (*choice, None)[:3]
            button = QToolButton()
            button.setCheckable(True)
            button.setChecked(value == current)
            button.setStyleSheet(_toggle_sheet(colors))
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            if icon is None:
                button.setText(text)
            else:
                button.setIcon(icon)
                button.setIconSize(QSize(40, 12))
                button.setToolTip(text)
            button.setMinimumHeight(32)
            button.clicked.connect(lambda _checked=False, picked=value: self.chosen.emit(picked))
            self.group.addButton(button)
            grid.addWidget(button, index // per_row, index % per_row)


class _CommitOnLeave(QPlainTextEdit):
    left = pyqtSignal(str)

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self.left.emit(self.toPlainText())


def text_area(value: str, placeholder: str = "", max_length: int | None = None) -> _CommitOnLeave:
    """A textarea that commits when it loses focus, as the web's change event does."""
    area = _CommitOnLeave(value)
    area.setPlaceholderText(placeholder)
    area.setFixedHeight(64)
    if max_length:

        def trim() -> None:
            if len(area.toPlainText()) > max_length:
                area.setPlainText(area.toPlainText()[:max_length])

        area.textChanged.connect(trim)
    return area


def echelon_select(kind: str, options: dict | None) -> QComboBox | None:
    """ControlMeasureEchelonSelect: None and the kind's echelons, each with its friendly
    unit symbol; None when the kind has no echelon."""
    parameter = next(
        (
            each
            for each in (library.catalog().get(kind) or {}).get("params") or []
            if each["key"] == "echelon" and each["type"] == "enum"
        ),
        None,
    )
    if parameter is None:
        return None
    combo = QComboBox()
    combo.setIconSize(QSize(32, 22))
    items = [("none", "None")] + [(str(each["value"]), each["label"]) for each in parameter["options"]]
    seen = set()
    for value, text in items:
        if value in seen:
            continue
        seen.add(value)
        pixmap = symbols.symbol_pixmap(f"10031000{ECHELON_CODES.get(value, '00')}0000000000", {"size": 16})
        combo.addItem(QIcon(pixmap) if pixmap is not None else QIcon(), text, value)
    current = (options or {}).get("echelon") or library.default_options(kind).get("echelon") or "none"
    combo.setCurrentIndex(max(0, combo.findData(str(current))))
    return combo


class ParameterField(QWidget):
    """ControlMeasureParameterField: the label with an optional unit switch and a bounded
    number's readout, the description, and the control its type calls for."""

    committed = pyqtSignal(object)

    def __init__(self, parameter: dict, value, colors: PanelColors, unit: QWidget | None = None) -> None:
        super().__init__()
        self.parameter = parameter
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        header = QHBoxLayout()
        label = QLabel(parameter["label"])
        label.setFont(font(self.font(), 14, QFont.Weight.Medium))
        header.addWidget(label)
        header.addStretch(1)
        if unit is not None:
            header.addWidget(unit)
            header.addStretch(1)
        kind = parameter["type"]
        bounded = kind == "number" and parameter.get("min") is not None and parameter.get("max") is not None
        readout = None
        if bounded:
            readout = QLabel()
            readout.setFont(font(self.font(), 12))
            readout.setStyleSheet(f"color: {colors.muted_text.name()};")
            header.addWidget(readout)
        layout.addLayout(header)
        if parameter.get("description"):
            description = QLabel(parameter["description"])
            description.setWordWrap(True)
            description.setFont(font(self.font(), 13))
            description.setStyleSheet(f"color: {colors.muted_text.name()};")
            layout.addWidget(description)
        layout.addWidget(self._control(parameter, value, colors, readout))

    def _control(self, parameter: dict, value, colors: PanelColors, readout: QLabel | None) -> QWidget:
        kind = parameter["type"]
        if kind == "enum":
            options = parameter["options"]
            current = next((each["value"] for each in options if each["value"] == value), options[0]["value"])
            if len(options) <= 7:
                toggles = Toggles([(each["label"], each["value"]) for each in options], current, colors)
                toggles.chosen.connect(self.committed)
                return toggles
            combo = QComboBox()
            for each in options:
                combo.addItem(each["label"], each["value"])
            combo.setCurrentIndex(max(0, [each["value"] for each in options].index(current)))
            combo.activated.connect(lambda index: self.committed.emit(options[index]["value"]))
            return combo
        if kind == "boolean":
            box = QCheckBox()
            box.setChecked(bool(value))
            box.toggled.connect(lambda on: self.committed.emit(bool(on)))
            return box
        if kind == "number" and readout is not None:
            return self._slider(parameter, value, readout)
        if kind == "number":
            spin = QDoubleSpinBox()
            spin.setDecimals(6)
            spin.setRange(
                parameter["min"] if parameter.get("min") is not None else -1e12,
                parameter["max"] if parameter.get("max") is not None else 1e12,
            )
            spin.setSingleStep(parameter.get("step") or 1)
            spin.setValue(float(value) if isinstance(value, (int, float)) else 0.0)
            spin.editingFinished.connect(lambda: self.committed.emit(spin.value()))
            return spin
        if kind == "color":
            picker = _ColorPicker(str(value) if value else None)
            picker.picked.connect(self.committed)
            return picker
        stored = str(value or "")

        def changed(text: str) -> None:
            if text != stored:
                self.committed.emit(text)

        if parameter.get("multiline"):
            area = text_area(stored, parameter.get("placeholder") or "", parameter.get("maxLength"))
            area.left.connect(changed)
            return area
        line = QLineEdit(stored)
        line.setPlaceholderText(parameter.get("placeholder") or "")
        if parameter.get("maxLength"):
            line.setMaxLength(int(parameter["maxLength"]))
        line.editingFinished.connect(lambda: changed(line.text()))
        return line

    def _slider(self, parameter: dict, value, readout: QLabel) -> QSlider:
        low, high = float(parameter["min"]), float(parameter["max"])
        step = float(parameter.get("step") or 1)
        count = max(1, round((high - low) / step))
        unit = f" {parameter['unit']}" if parameter.get("unit") else ""

        def at(position: int) -> float:
            number = round(low + position * step, 10)
            return int(number) if number == int(number) else number

        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(0, count)
        current = float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else low
        slider.setValue(round((min(max(current, low), high) - low) / step))
        slider.setTracking(False)
        readout.setText(f"{number_text(value if isinstance(value, (int, float)) else at(slider.value()))}{unit}")
        slider.sliderMoved.connect(lambda position: readout.setText(f"{number_text(at(position))}{unit}"))
        slider.valueChanged.connect(lambda position: self.committed.emit(at(position)))
        return slider


class SizeFields(QWidget):
    """ControlMeasureSizeSettings: each size pair of the first target in its unit, with
    the m/px switch that converts every target at the map's scale; a value typed in sets
    it in that unit for all of them."""

    edited = pyqtSignal(list)

    def __init__(self, targets: list, resolution: Callable[[], float | None], colors: PanelColors) -> None:
        super().__init__()
        self.targets = targets
        self.resolution = resolution
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        self.error = QLabel("Size conversion needs a valid size and map resolution.")
        self.error.setStyleSheet("color: #dc2626;")
        self.error.setVisible(False)
        self.count = 0
        if not targets:
            return
        first_kind = targets[0][1]
        meta = library.catalog().get(first_kind) or {}
        panels = [library.panel(kind, options) for _id, kind, options in targets]
        for pair in meta.get("sizePairs") or []:
            resolutions = [
                next((size["resolved"] for size in each["sizes"] if size["pair"]["id"] == pair["id"]), None)
                for each in panels
            ]
            if any((resolved or {}).get("status") != "resolved" for resolved in resolutions):
                continue
            first = resolutions[0]
            mixed_unit = any(resolved["unit"] != first["unit"] for resolved in resolutions)
            mixed = mixed_unit or any(resolved["value"] != first["value"] for resolved in resolutions)
            unit = Toggles([("m", "m"), ("px", "px")], "" if mixed_unit else first["unit"], colors)
            unit.setFixedWidth(80)
            unit.chosen.connect(lambda chosen, dimension=pair["id"]: self._edit(dimension, chosen))
            field = ParameterField(size_pair_parameter(meta, pair, first["unit"]), first["value"], colors, unit)
            field.committed.connect(
                lambda value, dimension=pair["id"], current=first["unit"]: self._edit(dimension, current, value)
            )
            layout.addWidget(field)
            if mixed:
                note = QLabel(
                    "Mixed sizes; showing the first selected graphic. Changing units preserves each graphic's size."
                )
                note.setWordWrap(True)
                note.setStyleSheet(f"color: {colors.muted_text.name()}; font-size: 12px;")
                layout.addWidget(note)
            self.count += 1
        layout.addWidget(self.error)

    def _edit(self, dimension: str, unit: str, value=None) -> None:
        updates = edit_sizes(self.targets, dimension, unit, self.resolution(), value)
        self.error.setVisible(updates is None)
        if updates is not None:
            self.edited.emit(updates)


class ControlMeasureStyleTab(QWidget):
    """The Style tab of one control measure. ``write`` takes an update of its fields;
    ``state`` keeps the Advanced section open across rebuilds. The toolbar's defaults
    use it too: without the ``extended`` settings, with the ``doctrinal`` choices in the
    grid, a ``note``, and each control offered only where every one of ``kinds`` takes
    it."""

    def __init__(
        self,
        measure: dict,
        locked: bool,
        write: Callable[[dict], None],
        resolution: Callable[[], float | None],
        state: dict,
        parent: QWidget | None = None,
        *,
        extended: bool = True,
        doctrinal: bool = False,
        note: str | None = None,
        kinds: list[str] | None = None,
    ) -> None:
        super().__init__(parent)
        self.measure = measure
        self.write = write
        self.resolution = resolution
        self.colors = PanelColors(self.palette())
        kind = measure.get("graphicKind")
        self.meta = library.catalog().get(kind)
        self.doctrinal, self.note = doctrinal, note
        self.kinds = kinds or [kind]
        self.options = control_measures.projection_inputs(measure).get("options") or {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 16, 0, 0)
        layout.setSpacing(12)
        grid = QGridLayout()
        grid.setHorizontalSpacing(0)
        grid.setVerticalSpacing(10)
        grid.setColumnMinimumWidth(0, LABEL_COLUMN)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)
        self.panel = library.panel(kind, self.options) if self.meta else {"effective": {}, "params": [], "sizes": []}
        self._settings(grid)
        if self.meta and extended:
            self._extended(layout, state)
        layout.addStretch(1)
        self.setEnabled(not locked)

    # -- ControlMeasureStyleSettings ---------------------------------------------------------

    def _row(self, grid: QGridLayout, label: str, widget) -> None:
        row = grid.rowCount()
        if label:
            text = QLabel(label)
            text.setWordWrap(True)
            grid.addWidget(text, row, 0, Qt.AlignmentFlag.AlignVCenter)
        if isinstance(widget, QWidget):
            grid.addWidget(widget, row, 1)
        else:
            grid.addLayout(widget, row, 1)

    def _style(self, patch: dict) -> dict:
        """The stored style with ``patch`` on it, None removing a key; written whole."""
        style = dict(self.measure.get("style") or {})
        for key, value in patch.items():
            if value is None:
                style.pop(key, None)
            else:
                style[key] = value
        return {"style": style}

    def _option(self, key: str, value) -> None:
        self.write({"options": {**self.options, key: value}})

    def _every(self, test: Callable[[dict], bool]) -> bool:
        """gatedOnEveryKind: whether every kind edited takes a control."""
        catalog = library.catalog()
        return all(test(catalog.get(kind) or {}) for kind in self.kinds)

    @staticmethod
    def _declares(meta: dict, key: str, kind: str) -> bool:
        return any(each["key"] == key and each["type"] == kind for each in meta.get("params") or [])

    def _settings(self, grid: QGridLayout) -> None:
        measure, meta = self.measure, self.meta or {}
        params = {each["key"]: each for each in meta.get("params") or []}
        identity = QComboBox()
        identity.setObjectName("ControlMeasureIdentity")
        for code, text in IDENTITIES:
            identity.addItem(text, code)
        identity.setCurrentIndex(identity.findData(measure.get("standardIdentity")))
        identity.activated.connect(lambda index: self.write({"standardIdentity": identity.itemData(index)}))
        self._row(grid, "Identity", identity)
        monochrome = QCheckBox("Monochrome")
        monochrome.setChecked(measure.get("colorMode") == "monochrome")
        monochrome.toggled.connect(lambda on: self.write({"colorMode": "monochrome" if on else "identity"}))
        self._row(grid, "", monochrome)
        status = QComboBox()
        status.setObjectName("ControlMeasureStatus")
        status.addItem("Present", "present")
        status.addItem("Planned", "planned")
        status.setCurrentIndex(max(0, status.findData(measure.get("status") or "present")))
        status.activated.connect(lambda index: self.write({"status": status.itemData(index)}))
        self._row(grid, "Status", status)
        style = measure.get("style") or {}
        if self._every(lambda each: bool((each.get("paints") or {}).get("stroke"))):
            widths = Toggles(
                [(label, value, _line_icon(value, self.colors.text)) for label, value in STROKE_WIDTHS],
                style.get("strokeWidth", STROKE_WIDTH_DEFAULT),
                self.colors,
            )
            widths.chosen.connect(lambda value: self.write(self._style({"strokeWidth": value})))
            self._row(grid, "Stroke width", widths)
        if self._every(lambda each: each.get("entity") == GENERIC_GRAPHICS_ENTITY):
            row = QHBoxLayout()
            color = control_measures.resolved_color(
                {key: measure.get(key) for key in ("style", "colorMode", "standardIdentity")}
            )
            picker = _ColorPicker(color)
            picker.setObjectName("ControlMeasureColor")
            picker.picked.connect(lambda chosen: self.write(self._style({"color": chosen})))
            row.addWidget(picker)
            if style.get("color") is not None:
                auto = QPushButton("Auto")
                auto.setFlat(True)
                auto.setToolTip("Use the color the standard identity resolves to")
                auto.clicked.connect(lambda: self.write(self._style({"color": None})))
                row.addWidget(auto)
            row.addStretch(1)
            self._row(grid, "Color", row)
        if self._every(
            lambda each: (
                each.get("entity") == GENERIC_GRAPHICS_ENTITY and (each.get("paints") or {}).get("fill") == "user"
            )
        ):
            filled = QCheckBox("Filled")
            filled.setChecked(self.options.get("filled") is True)
            filled.toggled.connect(lambda on: self._option("filled", on))
            self._row(grid, "", filled)
            patterns = QComboBox()
            patterns.addItem("Default", "")
            for pattern in fill_patterns():
                patterns.addItem(fill_pattern_label(pattern), pattern)
            patterns.setCurrentIndex(max(0, patterns.findData(style.get("fillPattern") or "")))
            patterns.setEnabled(self.options.get("filled") is True)
            patterns.activated.connect(
                lambda index: self.write(self._style({"fillPattern": patterns.itemData(index) or None}))
            )
            self._row(grid, "Fill pattern", patterns)
        effective = self.panel["effective"]
        if self._every(lambda each: self._declares(each, "multilineLabel", "boolean")):
            multiline = QCheckBox()
            multiline.setChecked(effective.get("multilineLabel") is True)
            multiline.setToolTip("Place the doctrinal label above Field T on separate centered lines")
            multiline.toggled.connect(lambda on: self._option("multilineLabel", on))
            self._row(grid, "Multiline label", multiline)
        if self._every(lambda each: self._declares(each, "smooth", "boolean")):
            self._row(grid, "Smooth", self._smooth(effective.get("smooth") is True, params.get("smoothResolution")))
        if self.note:
            note = QLabel(self.note)
            note.setWordWrap(True)
            note.setStyleSheet(f"color: {self.colors.muted_text.name()}; font-size: 12px;")
            grid.addWidget(note, grid.rowCount(), 0, 1, 2)
        if self.doctrinal:
            self._doctrinal_rows(grid)
        else:
            echelon = echelon_select(measure.get("graphicKind"), self.options)
            if echelon is not None:
                echelon.activated.connect(lambda index: self._option("echelon", echelon.itemData(index)))
                self._row(grid, "Echelon", echelon)
        reset = reset_sizes(measure.get("graphicKind"), self.options, self.resolution())
        if reset is not None:
            button = QPushButton("Reset size")
            button.setObjectName("ControlMeasureResetSize")
            button.setToolTip("Reset size for current zoom")
            button.clicked.connect(lambda: self.write({"options": reset}))
            self._row(grid, "", button)

    def _doctrinal_rows(self, grid: QGridLayout) -> None:
        """ControlMeasureDoctrinalParameters in the grid: the kind's doctrinal choices
        other than text, the echelon with its symbols."""
        for parameter in self.panel["params"]:
            if parameter["role"] != "doctrinal" or not parameter["visible"] or parameter["type"] == "text":
                continue
            key, kind = parameter["key"], parameter["type"]
            if key == "echelon" and kind == "enum":
                combo = echelon_select(self.measure.get("graphicKind"), self.options)
                combo.activated.connect(lambda index, box=combo: self._option("echelon", box.itemData(index)))
                self._row(grid, "Echelon", combo)
                continue
            value = self.panel["effective"].get(key)
            if kind == "enum":
                control = QComboBox()
                for each in parameter["options"]:
                    control.addItem(each["label"], each["value"])
                values = [each["value"] for each in parameter["options"]]
                control.setCurrentIndex(values.index(value) if value in values else 0)
                control.activated.connect(lambda index, name=key, box=control: self._option(name, box.itemData(index)))
            elif kind == "boolean":
                control = QCheckBox()
                control.setChecked(bool(value))
                control.toggled.connect(lambda on, name=key: self._option(name, on))
            elif kind == "number":
                control = QDoubleSpinBox()
                control.setDecimals(6)
                control.setRange(
                    parameter["min"] if parameter.get("min") is not None else -1e12,
                    parameter["max"] if parameter.get("max") is not None else 1e12,
                )
                control.setSingleStep(parameter.get("step") or 1)
                control.setValue(float(value) if isinstance(value, (int, float)) else 0.0)
                control.editingFinished.connect(lambda name=key, box=control: self._option(name, box.value()))
            else:
                control = _ColorPicker(str(value) if value else None)
                control.picked.connect(lambda chosen, name=key: self._option(name, chosen))
            control.setToolTip(parameter.get("description") or "")
            unit = f" ({parameter['unit']})" if kind == "number" and parameter.get("unit") else ""
            self._row(grid, parameter["label"] + unit, control)

    def _smooth(self, smoothed: bool, resolution: dict | None) -> QHBoxLayout:
        """The Smooth switch and, beside it, the popover with its resolution slider."""
        row = QHBoxLayout()
        box = QCheckBox()
        box.setObjectName("ControlMeasureSmooth")
        box.setChecked(smoothed)
        box.setToolTip("Round the corners by curving through the control points")
        box.toggled.connect(lambda on: self._option("smooth", on))
        row.addWidget(box)
        if resolution is not None and resolution.get("type") == "number":
            gear = QToolButton()
            gear.setText("⚙")
            gear.setAutoRaise(True)
            gear.setToolTip("Smooth resolution")
            gear.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
            gear.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0; }")
            menu = QMenu(gear)
            content = QWidget()
            column = QVBoxLayout(content)
            column.setContentsMargins(12, 12, 12, 12)
            authored = self.options.get("smoothResolution")
            current = authored if isinstance(authored, (int, float)) else resolution.get("min", 2)
            field = ParameterField(
                {**resolution, "label": "Smooth resolution", "description": None}, current, self.colors
            )
            field.setEnabled(smoothed)
            field.setMinimumWidth(200)
            field.committed.connect(lambda value: self._option("smoothResolution", value))
            column.addWidget(field)
            action = QWidgetAction(menu)
            action.setDefaultWidget(content)
            menu.addAction(action)
            gear.setMenu(menu)
            row.addWidget(gear)
        row.addStretch(1)
        return row

    # -- ControlMeasureExtendedStyleSettings -------------------------------------------------

    def _extended(self, layout: QVBoxLayout, state: dict) -> None:
        kind = self.measure.get("graphicKind")
        sizes = SizeFields([(self.measure["id"], kind, self.options)], self.resolution, self.colors)
        sizes.edited.connect(lambda updates: self.write({"options": updates[0][1]}))
        if sizes.count:
            layout.addWidget(sizes)
        size_keys = {key for pair in self.meta.get("sizePairs") or [] for key in (pair["pixels"], pair["meters"])}
        shown = [
            each
            for each in self.panel["params"]
            if each["role"] == "appearance"
            and each["key"] not in STYLE_OWNED_OPTION_KEYS
            and each["key"] not in size_keys
            and each["visible"]
            and not each["transformBox"]
        ]
        standard = [each for each in shown if each["tier"] != "advanced"]
        advanced = [each for each in shown if each["tier"] == "advanced"]
        for parameter in standard:
            layout.addWidget(self._field(parameter))
        if advanced:
            toggle = QToolButton()
            toggle.setObjectName("ControlMeasureAdvanced")
            toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            toggle.setAutoRaise(True)
            toggle.setCheckable(True)
            toggle.setChecked(bool(state.get("advanced")))
            toggle.setText(f"Advanced  {len(advanced)}")
            toggle.setFont(font(self.font(), 14, QFont.Weight.Medium))
            toggle.setArrowType(Qt.ArrowType.DownArrow if toggle.isChecked() else Qt.ArrowType.RightArrow)
            layout.addWidget(toggle)
            body = QWidget()
            column = QVBoxLayout(body)
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(16)
            description = QLabel("Fine-tune how this control measure is constructed and labelled.")
            description.setWordWrap(True)
            description.setStyleSheet(f"color: {self.colors.muted_text.name()};")
            column.addWidget(description)
            for parameter in advanced:
                column.addWidget(self._field(parameter))
            body.setVisible(toggle.isChecked())
            layout.addWidget(body)

            def flip(on: bool) -> None:
                state["advanced"] = on
                body.setVisible(on)
                toggle.setArrowType(Qt.ArrowType.DownArrow if on else Qt.ArrowType.RightArrow)

            toggle.toggled.connect(flip)
        if not standard and not advanced and not sizes.count:
            empty = QLabel("This control measure has no extended styling settings.")
            empty.setStyleSheet(f"color: {self.colors.muted_text.name()};")
            layout.addWidget(empty)

    def _field(self, parameter: dict) -> ParameterField:
        field = ParameterField(parameter, self.panel["effective"].get(parameter["key"]), self.colors)
        field.setObjectName(f"ControlMeasureParameter:{parameter['key']}")
        field.committed.connect(lambda value, key=parameter["key"]: self._option(key, value))
        return field
