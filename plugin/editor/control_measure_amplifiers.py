"""The details page's Amplifiers tab for a control measure: ORBAT Mapper's
ControlMeasureAmplifiers with ControlMeasureDoctrinalParameters, and the kind previews
(ControlMeasurePreview) the tab and the picker draw.

A preview is the library's representative sample of the kind fitted into a box
(control_measure_library.preview), painted here with QPainter as the web app's SVG paints
it: lines in the text colour, filled arrowheads, patterned fills, and labels centred on
their point by the middle of the letters.
"""

from __future__ import annotations

import math
import re
from typing import Callable

from qgis.PyQt.QtCore import QPointF, QRectF, Qt
from qgis.PyQt.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontDatabase,
    QFontMetricsF,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QTransform,
)
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from plugin.editor import control_measure_library as library
from plugin.editor.control_measure_style import echelon_select, text_area
from plugin.editor.feature_style import _ColorPicker
from plugin.editor.style import PanelColors, font, mix
from plugin.scenario import control_measures

#: The Amplifiers tab's preview: its box, the sizes it gives labels, its fine strokes.
AMPLIFIER_PREVIEW = {"width": 232, "height": 116, "pad": 14}
AMPLIFIER_FALLBACK_FONT = 10
AMPLIFIER_MAX_FONT = 16
AMPLIFIER_PREVIEW_HEIGHT = 144
#: PREVIEW_VERTEX_RADIUS, a circle shape's radius.
VERTEX_RADIUS = 3
#: The hostile marker's value when its descriptor names none.
HOSTILE_MARKER = "ENY"
_PATH_TOKENS = re.compile(r"[MLHVCZmlhvcz]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_ROTATE = re.compile(r"rotate\(\s*([-+.\deE]+)(?:[\s,]+([-+.\deE]+)[\s,]+([-+.\deE]+))?\s*\)")


def svg_path(d: str) -> QPainterPath:
    """SVG path data's M, L, H, V, C and Z, absolute or relative, as a QPainterPath."""
    path = QPainterPath()
    tokens = _PATH_TOKENS.findall(d or "")
    index, command = 0, "M"
    x = y = start_x = start_y = 0.0

    def number() -> float:
        nonlocal index
        value = float(tokens[index])
        index += 1
        return value

    while index < len(tokens):
        if tokens[index].isalpha():
            command = tokens[index]
            index += 1
            if command in "Zz":
                path.closeSubpath()
                x, y = start_x, start_y
                continue
        relative, kind = command.islower(), command.upper()
        dx, dy = (x, y) if relative else (0.0, 0.0)
        try:
            if kind == "M":
                x, y = number() + dx, number() + dy
                path.moveTo(x, y)
                start_x, start_y = x, y
                command = "l" if relative else "L"
            elif kind == "L":
                x, y = number() + dx, number() + dy
                path.lineTo(x, y)
            elif kind == "H":
                x = number() + dx
                path.lineTo(x, y)
            elif kind == "V":
                y = number() + dy
                path.lineTo(x, y)
            elif kind == "C":
                x1, y1, x2, y2 = number() + dx, number() + dy, number() + dx, number() + dy
                x, y = number() + dx, number() + dy
                path.cubicTo(x1, y1, x2, y2, x, y)
            else:
                index += 1
        except (IndexError, ValueError):
            break
    return path


def _pattern_brush(pattern_id: str, color: QColor, scale: float) -> QBrush | None:
    """ControlMeasurePreview's <pattern>: the library's 8-unit tile of the pattern in
    ``color``, anchored at the preview's origin."""
    patterns = library.preview_patterns()
    pattern = next((each for each in patterns["patterns"] if each["id"] == pattern_id), None)
    if pattern is None:
        return None
    tile = patterns["tile"]
    pixels = max(2, round(tile * scale * 2))
    pixmap = QPixmap(pixels, pixels)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(pixels / tile, pixels / tile)
    painter.setPen(QPen(color, 1))
    for d in pattern.get("paths") or []:
        painter.drawPath(svg_path(d))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    for cx, cy in pattern.get("dots") or []:
        painter.drawEllipse(QPointF(cx, cy), patterns["dot"], patterns["dot"])
    painter.end()
    brush = QBrush(pixmap)
    brush.setTransform(QTransform.fromScale(tile / pixels, tile / pixels))
    return brush


def paint_preview(
    painter: QPainter,
    rect: QRectF,
    kind: str,
    model: dict,
    color: QColor,
    background: QColor,
    stroke_width: float = 4,
    non_scaling: bool = False,
) -> None:
    """ControlMeasurePreview: ``model`` (control_measure_library.preview) fitted into
    ``rect`` as an SVG viewBox is, centred and whole."""
    min_x, min_y, width, height = (float(part) for part in model["viewBox"].split())
    if width <= 0 or height <= 0:
        return
    scale = min(rect.width() / width, rect.height() / height)
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.translate(
        rect.x() + (rect.width() - width * scale) / 2 - min_x * scale,
        rect.y() + (rect.height() - height * scale) / 2 - min_y * scale,
    )
    painter.scale(scale, scale)
    pen = QPen(color, stroke_width)
    pen.setCosmetic(non_scaling)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    for shape in model["shapes"]:
        kind_of = shape["type"]
        if kind_of in ("polyline", "polygon"):
            painter.setPen(pen)
            brush = Qt.BrushStyle.NoBrush
            if kind_of == "polygon" and shape.get("fillPattern"):
                brush = _pattern_brush(shape["fillPattern"], color, scale) or brush
            elif kind_of == "polygon" and shape.get("filled"):
                brush = QBrush(color)
            painter.setBrush(brush)
            painter.drawPath(svg_path(shape.get("d") or ""))
        elif kind_of == "circle":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawEllipse(QPointF(shape["cx"], shape["cy"]), VERTEX_RADIUS, VERTEX_RADIUS)
        elif kind_of == "text" and shape.get("cx") is not None:
            _paint_text(painter, shape, color, background)
    if not model.get("ok"):
        geometry = (library.catalog().get(kind) or {}).get("geometry")
        dashed = QPen(pen)
        dashed.setDashPattern([10 / max(stroke_width, 0.1), 8 / max(stroke_width, 0.1)])
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if geometry == "point":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawEllipse(QPointF(50, 50), VERTEX_RADIUS * 3, VERTEX_RADIUS * 3)
        elif geometry == "area":
            painter.setPen(dashed)
            painter.drawRect(QRectF(12, 12, 76, 76))
        else:
            painter.setPen(dashed)
            painter.drawLine(QPointF(12, 74), QPointF(88, 26))
    painter.restore()


def _paint_text(painter: QPainter, shape: dict, color: QColor, background: QColor) -> None:
    """A label at its point: anchored by its start, middle or end, centred on the point
    by the middle of the letters (dominant-baseline: central), in 600-weight sans."""
    size = float(shape.get("fontSize") or AMPLIFIER_FALLBACK_FONT)
    cx, cy = float(shape["cx"]), float(shape["cy"])
    painter.save()
    match = _ROTATE.search(shape.get("transform") or "")
    if match:
        about_x = float(match.group(2)) if match.group(2) else 0.0
        about_y = float(match.group(3)) if match.group(3) else 0.0
        painter.translate(about_x, about_y)
        painter.rotate(float(match.group(1)))
        painter.translate(-about_x, -about_y)
    if shape.get("textBackground"):
        box_width = float(shape.get("backgroundWidth") or size)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(background)
        painter.drawRoundedRect(QRectF(cx - box_width / 2, cy - (size + 4) / 2, box_width, size + 4), 1.5, 1.5)
    # Drawn at 100 px and scaled down, as QFont sizes are whole pixels.
    face = QFont("sans-serif")
    face.setPixelSize(100)
    face.setWeight(QFont.Weight.DemiBold)
    face.setItalic(shape.get("textStyle") == "italic")
    metrics = QFontMetricsF(face)
    text = shape.get("text") or ""
    advance = metrics.horizontalAdvance(text)
    left = {"start": 0.0, "end": -advance}.get(shape.get("textAnchor"), -advance / 2)
    painter.translate(cx, cy)
    painter.scale(size / 100, size / 100)
    painter.setFont(face)
    painter.setPen(color)
    painter.drawText(QPointF(left, (metrics.ascent() - metrics.descent()) / 2), text)
    painter.restore()


class PreviewCanvas(QWidget):
    def __init__(self, kind: str, model: dict, stroke_width: float, non_scaling: bool, height: int) -> None:
        super().__init__()
        self.kind, self.model = kind, model
        self.stroke_width, self.non_scaling = stroke_width, non_scaling
        self.setFixedHeight(height)

    def paintEvent(self, _event) -> None:
        colors = PanelColors(self.palette())
        painter = QPainter(self)
        paint_preview(
            painter,
            QRectF(self.rect()),
            self.kind,
            self.model,
            colors.text,
            colors.base,
            self.stroke_width,
            self.non_scaling,
        )
        painter.end()


class ControlMeasureAmplifiersTab(QWidget):
    """The Amplifiers tab of one control measure: the preview of where its fields sit, its
    doctrinal choices, a Text kind's text, and each text amplifier field it takes."""

    def __init__(
        self, measure: dict, locked: bool, write: Callable[[dict], None], parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.measure = measure
        self.write = write
        self.colors = PanelColors(self.palette())
        kind = measure.get("graphicKind")
        meta = library.catalog().get(kind)
        self.options = control_measures.projection_inputs(measure).get("options") or {}
        self.values = dict(measure.get("textAmplifiers") or {})
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 16, 0, 0)
        layout.setSpacing(20)
        if meta is None:
            layout.addWidget(self._muted("Amplifiers are unavailable for this unsupported control measure.", 14))
            layout.addStretch(1)
            return
        descriptors = meta.get("textAmplifiers") or []
        panel = library.panel(kind, self.options)
        layout.addLayout(self._preview(kind, descriptors))
        doctrinal = [each for each in panel["params"] if each["role"] == "doctrinal" and each["visible"]]
        for parameter in doctrinal:
            layout.addWidget(self._doctrinal(kind, parameter, panel["effective"].get(parameter["key"])))
        generic_text = kind == "text"
        if generic_text:
            layout.addWidget(self._generic_text(kind))
        for descriptor in descriptors:
            layout.addWidget(self._amplifier(descriptor))
        if not descriptors and not generic_text and not doctrinal:
            layout.addWidget(self._muted("This control measure has no doctrinal amplifier fields.", 14))
        layout.addStretch(1)
        self.setEnabled(not locked)

    def _muted(self, text: str, size: int = 12) -> QLabel:
        label = QLabel(text)
        label.setWordWrap(True)
        label.setFont(font(self.font(), size))
        label.setStyleSheet(f"color: {self.colors.muted_text.name()};")
        return label

    def _label(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setWordWrap(True)
        label.setFont(font(self.font(), 14, QFont.Weight.Medium))
        return label

    def _preview(self, kind: str, descriptors: list) -> QVBoxLayout:
        column = QVBoxLayout()
        column.setSpacing(8)
        column.addWidget(self._muted("Preview of the doctrinal field positions."))
        if kind == "text":
            options = {"text": str(self.options.get("text", library.default_options(kind).get("text", "")))}
        else:
            options = {"echelon": self.options["echelon"]} if self.options.get("echelon") is not None else None
        model = library.preview(
            kind,
            AMPLIFIER_PREVIEW,
            text_amplifiers={each["key"]: f"<{each['key']}>" for each in descriptors},
            options=options,
            fallback_font_size=AMPLIFIER_FALLBACK_FONT,
            max_font_size=AMPLIFIER_MAX_FONT,
        )
        box = QFrame()
        box.setObjectName("ControlMeasurePreviewBox")
        box.setStyleSheet(
            f"QFrame#ControlMeasurePreviewBox {{ border: 1px solid {self.colors.border.name()}; border-radius: 6px;"
            f" background: {mix(self.colors.base, self.colors.band, 0.3).name()}; }}"
        )
        inner = QVBoxLayout(box)
        inner.setContentsMargins(12, 12, 12, 12)
        canvas = PreviewCanvas(kind, model, 1, True, AMPLIFIER_PREVIEW_HEIGHT)
        canvas.setObjectName("ControlMeasurePreview")
        inner.addWidget(canvas)
        column.addWidget(box)
        return column

    def _option(self, key: str, value) -> None:
        self.write({"options": {**self.options, key: value}})

    def _doctrinal(self, kind: str, parameter: dict, value) -> QWidget:
        """ControlMeasureDoctrinalParameters in its field layout: the label, the unit of a
        number, the description, then the echelon select or the control for its type."""
        field = QWidget()
        field.setObjectName(f"ControlMeasureDoctrinal:{parameter['key']}")
        column = QVBoxLayout(field)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(6)
        if parameter["key"] == "echelon" and parameter["type"] == "enum":
            column.addWidget(self._label("Echelon"))
            combo = echelon_select(kind, self.options)
            combo.activated.connect(lambda index: self._option("echelon", combo.itemData(index)))
            column.addWidget(combo)
            return field
        unit = f" ({parameter['unit']})" if parameter["type"] == "number" and parameter.get("unit") else ""
        column.addWidget(self._label(parameter["label"] + unit))
        if parameter.get("description"):
            column.addWidget(self._muted(parameter["description"]))
        key = parameter["key"]
        kind_of = parameter["type"]
        if kind_of == "enum":
            combo = QComboBox()
            for each in parameter["options"]:
                combo.addItem(each["label"], each["value"])
            values = [each["value"] for each in parameter["options"]]
            combo.setCurrentIndex(values.index(value) if value in values else 0)
            combo.activated.connect(lambda index: self._option(key, parameter["options"][index]["value"]))
            column.addWidget(combo)
        elif kind_of == "boolean":
            box = QCheckBox()
            box.setChecked(bool(value))
            box.toggled.connect(lambda on: self._option(key, on))
            column.addWidget(box)
        elif kind_of == "number":
            spin = QDoubleSpinBox()
            spin.setDecimals(6)
            spin.setRange(
                parameter["min"] if parameter.get("min") is not None else -1e12,
                parameter["max"] if parameter.get("max") is not None else 1e12,
            )
            spin.setSingleStep(parameter.get("step") or 1)
            spin.setValue(float(value) if isinstance(value, (int, float)) else 0.0)
            spin.editingFinished.connect(lambda: self._option(key, spin.value()))
            column.addWidget(spin)
        elif kind_of == "color":
            picker = _ColorPicker(str(value) if value else None)
            picker.picked.connect(lambda chosen: self._option(key, chosen))
            column.addWidget(picker)
        elif parameter.get("multiline"):
            area = text_area(str(value or ""), parameter.get("placeholder") or "", parameter.get("maxLength"))
            area.left.connect(lambda text: self._option(key, text) if text != str(value or "") else None)
            column.addWidget(area)
        else:
            line = QLineEdit(str(value or ""))
            line.setPlaceholderText(parameter.get("placeholder") or "")
            if parameter.get("maxLength"):
                line.setMaxLength(int(parameter["maxLength"]))
            line.editingFinished.connect(
                lambda: self._option(key, line.text()) if line.text() != str(value or "") else None
            )
            column.addWidget(line)
        return field

    def _generic_text(self, kind: str) -> QWidget:
        field = QWidget()
        column = QVBoxLayout(field)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(6)
        column.addWidget(self._label("Text"))
        column.addWidget(self._muted("The text to render. Explicit line breaks are preserved."))
        stored = str(self.options.get("text", library.default_options(kind).get("text", "")))
        area = text_area(stored, "Text")
        area.setObjectName("ControlMeasureText")
        area.left.connect(lambda text: self._option("text", text) if text != stored else None)
        column.addWidget(area)
        return field

    def _amplifier(self, descriptor: dict) -> QWidget:
        """One text amplifier field: its label and code, what it is for, and the input,
        or for N the hostile marker's switch."""
        key = descriptor["key"]
        field = QWidget()
        field.setObjectName(f"ControlMeasureAmplifier:{key}")
        column = QVBoxLayout(field)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(6)
        header = QHBoxLayout()
        header.addWidget(self._label(descriptor["label"]), 1)
        code = QLabel(key)
        mono = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        mono.setPixelSize(12)
        code.setFont(mono)
        code.setStyleSheet(f"color: {self.colors.muted_text.name()};")
        header.addWidget(code, 0, Qt.AlignmentFlag.AlignTop)
        column.addLayout(header)
        if descriptor.get("description"):
            column.addWidget(self._muted(descriptor["description"]))
        marker = descriptor.get("placeholder") or HOSTILE_MARKER
        if key == "N":
            box = QCheckBox()
            box.setChecked(self.values.get(key) == marker)
            box.toggled.connect(lambda on: self._commit(key, marker if on else ""))
            column.addWidget(box)
            return field
        line = QLineEdit(self.values.get(key) or "")
        line.setPlaceholderText(descriptor.get("placeholder") or "")
        if descriptor.get("maxLength"):
            line.setMaxLength(int(descriptor["maxLength"]))
        line.editingFinished.connect(
            lambda: self._commit(key, line.text()) if line.text() != (self.values.get(key) or "") else None
        )
        column.addWidget(line)
        return field

    def _commit(self, key: str, value: str) -> None:
        """The fields with this one's value, the empty ones dropped, written together."""
        self.values[key] = value
        self.values = {each: text for each, text in self.values.items() if text.strip()}
        self.write({"textAmplifiers": dict(self.values)})


def preview_pixmap(kind: str, size: int, color: QColor, background: QColor, ratio: float = 1.0) -> QPixmap:
    """A kind's preview glyph in a square, as the toolbar and the picker draw it: 100-unit
    box, 8 units of padding, 4-unit strokes."""
    model = library.preview(kind, {"width": 100, "height": 100, "pad": 8})
    pixmap = QPixmap(math.ceil(size * ratio), math.ceil(size * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    paint_preview(painter, QRectF(0, 0, size, size), kind, model, color, background, 4)
    painter.end()
    return pixmap
