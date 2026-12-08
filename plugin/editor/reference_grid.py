"""ORBAT Mapper's reference grid over the map (ReferenceGridControl.vue,
referenceGridLayersRuntime.ts): MGRS or latitude and longitude lines with labels along
the map's bottom and left edges, drawn as a canvas item from scenario/reference_grid's
portrayal, laid out again a moment after the view settles; the toolbar's toggle with the
grid settings under its arrow, kept for this user in QGIS's settings."""

from __future__ import annotations

import math

from qgis.core import QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsPointXY, QgsProject
from qgis.gui import QgsColorButton, QgsMapCanvasItem
from qgis.PyQt.QtCore import QObject, QPointF, QRectF, Qt, QTimer, pyqtSignal
from qgis.PyQt.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPen
from qgis.PyQt.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from plugin.core.settings import SpatialOrbatterSettings as Settings
from plugin.editor.style import PanelColors, font
from plugin.scenario import reference_grid

WGS84 = QgsCoordinateReferenceSystem("EPSG:4326")
LAYOUT_DELAY_MS = 60
LABEL_HALO = QColor(255, 255, 255, 235)
MGRS_INTERVAL_LABELS = ((100, "100 m"), (1_000, "1 km"), (10_000, "10 km"), (100_000, "100 km"))


class GridSettings(QObject):
    """The reference grid store: shown for the session, the rest kept."""

    changed = pyqtSignal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.visible = False

    @property
    def mode(self) -> str:
        return Settings.get_setting(Settings.GRID_MODE)

    @property
    def mgrs_interval(self) -> int:
        value = int(Settings.get_setting(Settings.GRID_MGRS_INTERVAL))
        return value if value in reference_grid.MGRS_INTERVALS else 1_000

    @property
    def latlong_interval(self) -> float:
        value = float(Settings.get_setting(Settings.GRID_LATLONG_INTERVAL))
        return value if math.isfinite(value) and value > 0 else 0.01

    @property
    def color(self) -> str:
        return Settings.get_setting(Settings.GRID_COLOR)

    @property
    def opacity(self) -> float:
        return max(0.0, min(1.0, float(Settings.get_setting(Settings.GRID_OPACITY))))

    @property
    def stroke_width(self) -> float:
        return max(0.1, min(8.0, float(Settings.get_setting(Settings.GRID_STROKE_WIDTH))))

    def set_visible(self, on: bool) -> None:
        self.visible = on
        self.changed.emit()

    def set(self, key: str, value) -> None:
        Settings.set_setting(key, value)
        self.changed.emit()


class _CanvasView:
    """scenario/reference_grid's view of the map canvas: pixels to positions and back,
    none beyond Web Mercator's latitudes."""

    def __init__(self, canvas) -> None:
        self.canvas = canvas
        self.width = float(canvas.width())
        self.height = float(canvas.height())
        self.to_pixels = canvas.getCoordinateTransform()
        crs = canvas.mapSettings().destinationCrs()
        project = QgsProject.instance()
        self._to_wgs84 = QgsCoordinateTransform(crs, WGS84, project)
        self._to_map = QgsCoordinateTransform(WGS84, crs, project)

    def to_lonlat(self, x: float, y: float) -> tuple[float, float] | None:
        try:
            position = self._to_wgs84.transform(self.to_pixels.toMapCoordinatesF(x, y))
        except Exception:
            return None
        lon, lat = position.x(), position.y()
        if not (math.isfinite(lon) and math.isfinite(lat)) or abs(lat) > reference_grid.WEB_MERCATOR_MAX_LATITUDE:
            return None
        return lon, lat

    def to_pixel(self, lon: float, lat: float) -> tuple[float, float] | None:
        if abs(lat) > reference_grid.WEB_MERCATOR_MAX_LATITUDE:
            return None
        try:
            pixel = self.to_pixels.transform(self._to_map.transform(QgsPointXY(lon, lat)))
        except Exception:
            return None
        return pixel.x(), pixel.y()

    def to_map(self, lon: float, lat: float) -> tuple[float, float]:
        point = self._to_map.transform(QgsPointXY(lon, lat))
        return point.x(), point.y()


class ReferenceGridItem(QgsMapCanvasItem):
    """The grid as drawn: its lines kept in map coordinates so they slide with a pan
    until the view rests and the portrayal is laid out again."""

    def __init__(self, canvas, settings: GridSettings) -> None:
        # The scene asks for the bounding rectangle while the item is still being made.
        self._canvas = canvas
        self._lines: list[tuple[list, bool]] = []
        self._labels: list[dict] = []
        super().__init__(canvas)
        self.settings = settings
        self._level: str | None = None
        self._laid_out_for: tuple | None = None
        self.setZValue(-5)
        self._timer = QTimer()
        self._timer.setSingleShot(True)
        self._timer.setInterval(LAYOUT_DELAY_MS)
        self._timer.timeout.connect(self.layout)
        settings.changed.connect(self._on_settings)
        self.updatePosition()

    def dispose(self) -> None:
        self._timer.stop()
        self._canvas.scene().removeItem(self)

    def _on_settings(self) -> None:
        self._level = None
        self.layout()

    def updatePosition(self) -> None:
        """The view moved: the item stays over the whole viewport (never setRect, which
        calls back here) and the layout follows once the view rests."""
        self.prepareGeometryChange()
        self.setPos(0, 0)
        if self.settings.visible and not self._timer.isActive():
            self._timer.start()
        self.update()

    def boundingRect(self) -> QRectF:
        canvas = self._canvas
        return QRectF(0, 0, canvas.width(), canvas.height())

    def layout(self) -> None:
        """buildGridPortrayal for the view as it is."""
        canvas = self._canvas
        self._lines, self._labels = [], []
        if self.settings.visible and canvas.width() > 0 and canvas.height() > 0:
            view = _CanvasView(canvas)
            if self.settings.mode == "mgrs":
                portrayal = reference_grid.build_mgrs_portrayal(view, self.settings.mgrs_interval, self._level)
                self._level = portrayal["level"] if portrayal else None
            else:
                portrayal = reference_grid.build_latlong_portrayal(view, self.settings.latlong_interval)
            if portrayal:
                self._lines = [
                    ([view.to_map(*point) for point in coordinates], major)
                    for coordinates, major in portrayal["features"]
                ]
                self._labels = portrayal["labels"]
        self._laid_out_for = (canvas.extent().toString(), canvas.width(), canvas.height())
        self.update()

    def paint(self, painter, option=None, widget=None) -> None:
        if not getattr(self, "settings", None) or not self.settings.visible or not self._lines and not self._labels:
            return
        canvas = self._canvas
        extent = canvas.extent()
        per_pixel = canvas.mapUnitsPerPixel()
        left, top = extent.xMinimum(), extent.yMaximum()
        color = QColor(self.settings.color)
        opacity = self.settings.opacity
        width = self.settings.stroke_width
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pens = {}
        for major in (False, True):
            pen_color = QColor(color)
            pen_color.setAlphaF(opacity if major else reference_grid.subdivision_opacity(opacity))
            pens[major] = QPen(pen_color, width * (reference_grid.MAJOR_STROKE_FACTOR if major else 1))
        for points, major in self._lines:
            painter.setPen(pens[major])
            painter.drawPolyline(*[QPointF((x - left) / per_pixel, (top - y) / per_pixel) for x, y in points])
        if self._laid_out_for != (extent.toString(), canvas.width(), canvas.height()):
            return
        label_font = QFont()
        label_font.setPixelSize(reference_grid.LABEL_FONT_PX)
        label_font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(label_font)
        metrics = QFontMetricsF(label_font)
        text_color = QColor(color)
        text_color.setAlphaF(opacity)
        for label in self._labels:
            x, y = label["pixel"]
            text = label["text"]
            advance = metrics.horizontalAdvance(text)
            if label["anchor"] == "bottom":
                origin = QPointF(x - advance / 2, y - reference_grid.LABEL_BASELINE_OFFSET_PX - metrics.descent())
            elif label["anchor"] == "zone":
                origin = QPointF(
                    x + reference_grid.LABEL_ZONE_INSET_PX, y - reference_grid.LABEL_ZONE_INSET_PX - metrics.descent()
                )
            else:
                origin = QPointF(
                    x + reference_grid.LABEL_EDGE_OFFSET_PX, y + metrics.ascent() / 2 - metrics.descent() / 2
                )
            painter.setPen(LABEL_HALO)
            for dx, dy in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
                painter.drawText(origin + QPointF(dx, dy), text)
            painter.setPen(text_color)
            painter.drawText(origin, text)


class ReferenceGridPopover(QWidget):
    """The grid settings under the toolbar button's arrow."""

    def __init__(self, settings: GridSettings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.setObjectName("SpatialOrbatterGridSettings")
        self.setFixedWidth(300)
        colors = PanelColors(self.palette())
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 16)
        layout.setSpacing(6)
        title = QLabel("Reference grid")
        title.setFont(font(self.font(), 14, QFont.Weight.DemiBold))
        layout.addWidget(title)
        subtitle = QLabel("Display settings for this device")
        subtitle.setFont(font(self.font(), 12))
        subtitle.setStyleSheet(f"color: {colors.muted_text.name()};")
        layout.addWidget(subtitle)

        layout.addWidget(self._label("Grid mode", colors))
        self.mode = QComboBox()
        self.mode.setObjectName("GridMode")
        self.mode.addItem("MGRS", "mgrs")
        self.mode.addItem("Latitude/longitude", "latlong")
        self.mode.setCurrentIndex(0 if settings.mode == "mgrs" else 1)
        self.mode.currentIndexChanged.connect(lambda index: self._set_mode(self.mode.itemData(index)))
        layout.addWidget(self.mode)

        self.mgrs_label = self._label("Finest interval", colors)
        layout.addWidget(self.mgrs_label)
        self.mgrs = QComboBox()
        self.mgrs.setObjectName("GridMgrsInterval")
        for value, text in MGRS_INTERVAL_LABELS:
            self.mgrs.addItem(text, value)
        self.mgrs.setCurrentIndex([value for value, _text in MGRS_INTERVAL_LABELS].index(settings.mgrs_interval))
        self.mgrs.currentIndexChanged.connect(
            lambda index: settings.set(Settings.GRID_MGRS_INTERVAL, self.mgrs.itemData(index))
        )
        layout.addWidget(self.mgrs)

        self.latlong_label = self._label("Finest interval (°)", colors)
        layout.addWidget(self.latlong_label)
        self.latlong = QLineEdit(str(settings.latlong_interval))
        self.latlong.setObjectName("GridLatLongInterval")
        self.latlong.editingFinished.connect(self._commit_latlong)
        layout.addWidget(self.latlong)

        note = QLabel("The map automatically thins subdivisions as you zoom out.")
        note.setFont(font(self.font(), 12))
        note.setWordWrap(True)
        note.setStyleSheet(f"color: {colors.muted_text.name()};")
        layout.addWidget(note)

        layout.addWidget(self._label("Line colour", colors))
        self.color = QgsColorButton()
        self.color.setObjectName("GridColor")
        self.color.setColor(QColor(settings.color))
        self.color.setShowNoColor(False)
        self.color.setAllowOpacity(False)
        self.color.colorChanged.connect(lambda color: settings.set(Settings.GRID_COLOR, color.name().lower()))
        layout.addWidget(self.color)

        self.opacity_value = QLabel()
        layout.addLayout(self._slider_head("Opacity", self.opacity_value, colors))
        self.opacity = QSlider(Qt.Orientation.Horizontal)
        self.opacity.setObjectName("GridOpacity")
        self.opacity.setRange(0, 100)
        self.opacity.setValue(round(settings.opacity * 100))
        self.opacity.valueChanged.connect(lambda value: settings.set(Settings.GRID_OPACITY, value / 100))
        layout.addWidget(self.opacity)

        self.width_value = QLabel()
        layout.addLayout(self._slider_head("Line width", self.width_value, colors))
        self.width = QSlider(Qt.Orientation.Horizontal)
        self.width.setObjectName("GridStrokeWidth")
        # Quarter pixels from 0.1 to 8, as the web app's slider steps.
        self.width.setRange(10, 800)
        self.width.setSingleStep(25)
        self.width.setValue(round(settings.stroke_width * 100))
        self.width.valueChanged.connect(lambda value: settings.set(Settings.GRID_STROKE_WIDTH, value / 100))
        layout.addWidget(self.width)
        settings.changed.connect(self._sync)
        self._sync()

    def _label(self, text: str, colors: PanelColors) -> QLabel:
        label = QLabel(text)
        label.setFont(font(self.font(), 12))
        label.setContentsMargins(0, 8, 0, 0)
        return label

    def _slider_head(self, text: str, value: QLabel, colors: PanelColors) -> QHBoxLayout:
        row = QHBoxLayout()
        row.addWidget(self._label(text, colors))
        row.addStretch(1)
        value.setFont(font(self.font(), 12))
        value.setStyleSheet(f"color: {colors.muted_text.name()};")
        row.addWidget(value)
        return row

    def _set_mode(self, mode: str) -> None:
        self.settings.set(Settings.GRID_MODE, mode)

    def _commit_latlong(self) -> None:
        try:
            value = float(self.latlong.text())
        except ValueError:
            value = math.nan
        if math.isfinite(value) and value > 0:
            self.settings.set(Settings.GRID_LATLONG_INTERVAL, value)
        self.latlong.setText(str(self.settings.latlong_interval))

    def _sync(self) -> None:
        mgrs = self.settings.mode == "mgrs"
        for widget in (self.mgrs_label, self.mgrs):
            widget.setVisible(mgrs)
        for widget in (self.latlong_label, self.latlong):
            widget.setVisible(not mgrs)
        self.opacity_value.setText(f"{round(self.settings.opacity * 100)}%")
        self.width_value.setText(f"{self.settings.stroke_width:.2f} px")
        self.adjustSize()
