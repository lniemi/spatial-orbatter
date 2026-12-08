"""ORBAT Mapper's measurement toolbar on the map (MapEditorMeasurementToolbar.vue,
composables/maplibreMeasurement.ts).

A click adds a vertex (snapped to drawn features when snapping is on), a double click or
Enter finishes the length or area; a range circle follows the pointer while a length is
drawn. Finished measurements keep vertex and midpoint handles to drag. The totals and
segment lengths stand in the unit the display settings choose.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Callable

from qgis.core import Qgis, QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsGeometry, QgsPointXY, QgsProject
from qgis.gui import QgsMapCanvasItem, QgsMapTool, QgsRubberBand, QgsVertexMarker
from qgis.PyQt.QtCore import QPointF, QRectF, Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen

from plugin.core.settings import SpatialOrbatterSettings as Settings
from plugin.scenario import measurements

if TYPE_CHECKING:
    from plugin.editor.display_settings import DisplaySettings

WGS84 = QgsCoordinateReferenceSystem("EPSG:4326")
HANDLE_REACH_PX = 12
FILL = QColor(255, 255, 255, 51)
LINE_BACK = QColor(255, 255, 255, 178)
LINE = QColor(0, 0, 0)
POINT_FILL = QColor(255, 255, 255, 51)
POINT_STROKE = QColor(0, 0, 0, 178)
VERTEX_HANDLE = (5, QColor(0, 0, 0, 102), QColor(0, 0, 0, 178), 1)
MIDPOINT_HANDLE = (4, QColor(255, 255, 255, 230), QColor(0, 0, 0, 140), 2)
LABEL_TEXT = QColor("#ffffff")
LABEL_HALO = QColor(0, 0, 0, 178)


class _Label(QgsMapCanvasItem):
    """A measurement's figure over its point: white text on the web app's dark halo,
    lifted above the point."""

    def __init__(self, canvas, center: QgsPointXY, text: str, size: int) -> None:
        super().__init__(canvas)
        self.center = center
        self.text = text
        self._font = QFont()
        self._font.setPixelSize(size)
        metrics = QFontMetricsF(self._font)
        self._width = metrics.horizontalAdvance(text) + 12
        self._height = metrics.height() + 6
        self._lift = size * 1.15
        self.updatePosition()

    def updatePosition(self) -> None:
        self.setPos(self.toCanvasCoordinates(self.center))

    def boundingRect(self) -> QRectF:
        return QRectF(-self._width / 2, -self._lift - self._height, self._width, self._height + self._lift)

    def paint(self, painter, option=None, widget=None) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        box = QRectF(-self._width / 2, -self._lift - self._height, self._width, self._height)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(LABEL_HALO)
        painter.drawRoundedRect(box, 3, 3)
        painter.setFont(self._font)
        painter.setPen(LABEL_TEXT)
        painter.drawText(box, Qt.AlignmentFlag.AlignCenter, self.text)


class MeasureTool(QgsMapTool):
    #: Escape: the toolbar closes, as the web app's does.
    escaped = pyqtSignal()
    #: What is measured changed, for the toolbar.
    changed = pyqtSignal()

    def __init__(self, canvas, settings: DisplaySettings, snapper: Callable | None = None) -> None:
        super().__init__(canvas)
        self.settings = settings
        self.snapper = snapper
        self.kind = "LineString"
        self.show_segments = True
        self.clear_previous = True
        self.snap = True
        self.measurements: list[dict] = []
        self._vertices: list[list] = []
        self._pointer: list | None = None
        self._drawing = False
        self._drag: dict | None = None
        self._press = None
        self._next_id = 0
        self._fill = QgsRubberBand(canvas, Qgis.GeometryType.Polygon)
        self._fill.setFillColor(FILL)
        self._fill.setStrokeColor(QColor(0, 0, 0, 0))
        self._fill.setWidth(0)
        self._back = QgsRubberBand(canvas, Qgis.GeometryType.Line)
        self._back.setStrokeColor(LINE_BACK)
        self._back.setWidth(5)
        self._line = QgsRubberBand(canvas, Qgis.GeometryType.Line)
        self._line.setStrokeColor(LINE)
        self._line.setWidth(2)
        self._line.setLineStyle(Qt.PenStyle.DashLine)
        self._point = QgsRubberBand(canvas, Qgis.GeometryType.Point)
        self._point.setIcon(QgsRubberBand.ICON_CIRCLE)
        self._point.setIconSize(10)
        self._point.setFillColor(POINT_FILL)
        self._point.setStrokeColor(POINT_STROKE)
        self._point.setWidth(1)
        self._labels: list[_Label] = []
        self._handles: list[tuple[QgsVertexMarker, dict]] = []
        settings.changed.connect(self.render)

    @property
    def show_circle(self) -> bool:
        return bool(Settings.get_setting(Settings.MEASURE_SHOW_CIRCLE))

    @property
    def geodesic(self) -> bool:
        return bool(Settings.get_setting(Settings.MEASURE_GEODESIC))

    def set_option(self, name: str, on: bool) -> None:
        """The toolbar's switches; the circle and great-circle ones last between sessions,
        as in the web app."""
        if name == "show_circle":
            Settings.set_setting(Settings.MEASURE_SHOW_CIRCLE, on)
        elif name == "geodesic":
            Settings.set_setting(Settings.MEASURE_GEODESIC, on)
        else:
            setattr(self, name, on)
        self.render()

    def set_kind(self, kind: str) -> None:
        if kind != self.kind:
            self.kind = kind
            self._cancel()
            self.render()

    # -- the tool ---------------------------------------------------------------------

    def activate(self) -> None:
        super().activate()
        self.canvas().setCursor(Qt.CursorShape.CrossCursor)
        self.render()

    def deactivate(self) -> None:
        self.clear()
        self.canvas().unsetCursor()
        super().deactivate()

    def dispose(self) -> None:
        self.clear()
        scene = self.canvas().scene()
        for band in (self._fill, self._back, self._line, self._point):
            scene.removeItem(band)

    def clear(self) -> None:
        self.measurements = []
        self._cancel()
        self._drag = None
        self.render()

    def _cancel(self) -> None:
        self._drawing = False
        self._vertices = []
        self._pointer = None

    # -- positions --------------------------------------------------------------------

    def _to_wgs84(self, point: QgsPointXY) -> list:
        transform = QgsCoordinateTransform(self.canvas().mapSettings().destinationCrs(), WGS84, QgsProject.instance())
        position = transform.transform(point)
        return [position.x(), position.y()]

    def _to_map(self, position: list) -> QgsPointXY:
        transform = QgsCoordinateTransform(WGS84, self.canvas().mapSettings().destinationCrs(), QgsProject.instance())
        return transform.transform(QgsPointXY(position[0], position[1]))

    def _to_pixel(self, position: list) -> QPointF:
        return self.canvas().getCoordinateTransform().transform(self._to_map(position)).toQPointF()

    def _event_position(self, event) -> list:
        """getEventPosition: the pointer, snapped to a drawn feature when snapping is on."""
        if self.snap and self.snapper is not None:
            snapped = self.snapper(event.mapPoint())
            if snapped:
                return [snapped[0], snapped[1]]
        return self._to_wgs84(event.mapPoint())

    def _unwrap(self, position: list) -> list:
        return measurements.unwrap_position(self._vertices[-1], position) if self._vertices else position

    # -- mouse and keys ---------------------------------------------------------------

    def canvasPressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        self._press = event.pos()
        if self._drawing:
            return
        handle = self._handle_at(event.pos())
        if handle is not None:
            self._drag = {**handle, "position": None}
            self.canvas().setCursor(Qt.CursorShape.ClosedHandCursor)

    def canvasMoveEvent(self, event) -> None:
        if self._drag is not None:
            self._move_handle(self._event_position(event))
            self.render()
            return
        if self._drawing:
            self._pointer = self._unwrap(self._event_position(event))
            self.render()
            return
        over = self._handle_at(event.pos()) is not None
        self.canvas().setCursor(Qt.CursorShape.OpenHandCursor if over else Qt.CursorShape.CrossCursor)

    def canvasReleaseEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        press, self._press = self._press, None
        if self._drag is not None:
            self._commit_handle()
            self._drag = None
            self.canvas().setCursor(Qt.CursorShape.CrossCursor)
            self.render()
            self.changed.emit()
            return
        if press is None:
            return
        if not self._drawing:
            self._drawing = True
            if self.clear_previous:
                self.measurements = []
        position = self._unwrap(self._event_position(event))
        if not self._vertices or not measurements.is_zero_length(self._vertices[-1], position):
            self._vertices.append(position)
        self._pointer = position
        self.render()

    def canvasDoubleClickEvent(self, event) -> None:
        """The double click's own point counts, as the web app's click before it does."""
        if self._drawing:
            position = self._unwrap(self._event_position(event))
            if not self._vertices or not measurements.is_zero_length(self._vertices[-1], position):
                self._vertices.append(position)
        self._finish()

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._finish()
        elif event.key() == Qt.Key.Key_Escape:
            self.escaped.emit()
        else:
            event.ignore()
            return
        event.accept()

    def _finish(self) -> None:
        """finishDrawing: a length of two points or more, an area of three or more."""
        coordinates = measurements.normalize_path(self._vertices)
        if self.kind == "LineString" and len(coordinates) >= 2:
            self._next_id += 1
            self.measurements.append({"id": self._next_id, "kind": "LineString", "coordinates": coordinates})
        elif self.kind == "Polygon" and len(coordinates) >= 3:
            self._next_id += 1
            self.measurements.append(
                {"id": self._next_id, "kind": "Polygon", "coordinates": measurements.close_ring(coordinates)}
            )
        self._cancel()
        self.render()
        self.changed.emit()

    # -- handles ----------------------------------------------------------------------

    def _handle_at(self, pos) -> dict | None:
        """getTopHandle: the nearest handle within reach; a vertex before a midpoint on a
        near tie, as dragging a vertex is the more common."""
        candidates = []
        for marker, handle in self._handles:
            pixel = self._to_pixel(handle["position"])
            distance = math.hypot(pixel.x() - pos.x(), pixel.y() - pos.y())
            if distance <= HANDLE_REACH_PX:
                candidates.append((distance, 0 if handle["kind"] == "vertex" else 1, handle))
        if not candidates:
            return None
        candidates.sort(key=lambda each: (round(each[0]), each[1], each[0]))
        return candidates[0][2]

    def _measurement(self, measurement_id: int) -> dict | None:
        return next((each for each in self.measurements if each["id"] == measurement_id), None)

    def _move_handle(self, position: list) -> None:
        drag = self._drag
        measurement = self._measurement(drag["measurement"])
        if measurement is None:
            return
        if drag["kind"] == "midpoint":
            drag["position"] = position
            return
        coordinates = measurement["coordinates"]
        index = drag["index"]
        coordinates[index] = position
        if measurement["kind"] == "Polygon" and index == 0:
            coordinates[-1] = list(position)

    def _commit_handle(self) -> None:
        drag = self._drag
        measurement = self._measurement(drag["measurement"])
        if measurement is None or drag["kind"] != "midpoint" or drag["position"] is None:
            return
        measurement["coordinates"].insert(drag["index"], drag["position"])

    def _rendered_measurements(self) -> list[dict]:
        """getRenderedMeasurements: a dragged midpoint shows as the vertex it will be."""
        drag = self._drag
        if drag is None or drag["kind"] != "midpoint" or drag["position"] is None:
            return self.measurements
        rendered = []
        for measurement in self.measurements:
            if measurement["id"] == drag["measurement"]:
                coordinates = list(measurement["coordinates"])
                coordinates.insert(drag["index"], drag["position"])
                rendered.append({**measurement, "coordinates": coordinates})
            else:
                rendered.append(measurement)
        return rendered

    # -- drawing ----------------------------------------------------------------------

    def _preview(self) -> tuple[str, list] | None:
        """getPreviewGeometry: what is drawn so far, the pointer as the next point."""
        if not self._drawing:
            return None
        coordinates = [*self._vertices, self._pointer] if self._pointer else list(self._vertices)
        path = measurements.normalize_path(coordinates)
        if self.kind == "LineString" and len(path) >= 2:
            return "LineString", path
        if self.kind == "Polygon":
            if len(path) >= 3:
                return "Polygon", measurements.close_ring(path)
            if len(path) >= 2:
                return "LineString", path
        if len(coordinates) == 1:
            return "Point", coordinates[0]
        return None

    def _range_circle(self) -> tuple[str, list] | None:
        if not self._drawing or self.kind != "LineString" or not self.show_circle or not self._vertices:
            return None
        endpoints = measurements.range_circle_endpoints(self._vertices, self._pointer)
        if endpoints is None:
            return None
        radius_km = measurements.distance_m(*endpoints) / 1000
        return measurements.geodesic_circle(endpoints[0], radius_km) if radius_km else None

    def _labels_for(self, kind: str, coordinates: list) -> list[tuple[list, str, int]]:
        """getLabelsForGeometry: the total at a length's end or an area's centre, the
        legs' lengths at their midpoints when asked."""
        unit = self.settings.measurement_unit
        labels = []
        if kind == "LineString":
            labels.append(
                (coordinates[-1], measurements.format_length(measurements.line_length_m(coordinates), unit), 14)
            )
        else:
            labels.append(
                (
                    _center_of_mass(coordinates),
                    measurements.format_area(measurements.ring_area_m2(coordinates), unit),
                    14,
                )
            )
        if self.show_segments and len(coordinates) > 2:
            middle = measurements.great_circle_midpoint if self.geodesic else measurements.mercator_midpoint
            for a, b in zip(coordinates, coordinates[1:]):
                if measurements.is_zero_length(a, b):
                    continue
                labels.append((middle(a, b), measurements.format_length(measurements.distance_m(a, b), unit), 12))
        return labels

    def _vertex_handles(self, measurement: dict) -> list[dict]:
        """getVertexHandles: every vertex, and a midpoint on every leg."""
        middle = measurements.great_circle_midpoint if self.geodesic else measurements.mercator_midpoint
        coordinates = measurement["coordinates"]
        if measurement["kind"] == "Polygon":
            coordinates = coordinates[:-1]
        handles = [
            {"measurement": measurement["id"], "kind": "vertex", "index": index, "position": position}
            for index, position in enumerate(coordinates)
        ]
        legs = (
            zip(coordinates, coordinates[1:])
            if measurement["kind"] == "LineString"
            else zip(coordinates, [*coordinates[1:], coordinates[0]])
        )
        handles += [
            {"measurement": measurement["id"], "kind": "midpoint", "index": index + 1, "position": middle(a, b)}
            for index, (a, b) in enumerate(legs)
        ]
        return handles

    def render(self) -> None:
        canvas = self.canvas()
        self._fill.reset(Qgis.GeometryType.Polygon)
        self._back.reset(Qgis.GeometryType.Line)
        self._line.reset(Qgis.GeometryType.Line)
        self._point.reset(Qgis.GeometryType.Point)
        scene = canvas.scene()
        for label in self._labels:
            scene.removeItem(label)
        for marker, _handle in self._handles:
            scene.removeItem(marker)
        self._labels, self._handles = [], []
        shapes = [(each["kind"], each["coordinates"]) for each in self._rendered_measurements()]
        preview = self._preview()
        if preview:
            shapes.append(preview)
        circle = self._range_circle()
        if circle:
            shapes.append(circle)
        for kind, coordinates in shapes:
            if kind == "Point":
                self._point.addPoint(self._to_map(coordinates))
                continue
            drawn = measurements.densify(coordinates) if self.geodesic else coordinates
            points = [self._to_map(each) for each in drawn]
            if kind == "Polygon":
                self._fill.addGeometry(QgsGeometry.fromPolygonXY([points]))
            self._back.addGeometry(QgsGeometry.fromPolylineXY(points))
            self._line.addGeometry(QgsGeometry.fromPolylineXY(points))
        labelled = [(each["kind"], each["coordinates"]) for each in self._rendered_measurements()]
        if preview and preview[0] in ("LineString", "Polygon"):
            labelled.append(preview)
        for kind, coordinates in labelled:
            for position, text, size in self._labels_for(kind, coordinates):
                self._labels.append(_Label(canvas, self._to_map(position), text, size))
        if not self._drawing:
            for measurement in self._rendered_measurements():
                for handle in self._vertex_handles(measurement):
                    radius, fill, stroke, width = VERTEX_HANDLE if handle["kind"] == "vertex" else MIDPOINT_HANDLE
                    marker = QgsVertexMarker(canvas)
                    marker.setIconType(QgsVertexMarker.ICON_CIRCLE)
                    marker.setIconSize(radius * 2)
                    marker.setFillColor(fill)
                    marker.setColor(stroke)
                    marker.setPenWidth(width)
                    marker.setCenter(self._to_map(handle["position"]))
                    self._handles.append((marker, handle))


def _center_of_mass(ring: list) -> list:
    """turf's centerOfMass of a ring: the area-weighted centre, the centroid of the
    vertices when the area is nought."""
    points = ring[:-1] if len(ring) > 1 and ring[0] == ring[-1] else ring
    if not points:
        return [0.0, 0.0]
    centroid = [sum(each[0] for each in points) / len(points), sum(each[1] for each in points) / len(points)]
    area = 0.0
    x = y = 0.0
    for index in range(len(points)):
        ax, ay = points[index][0] - centroid[0], points[index][1] - centroid[1]
        bx, by = points[(index + 1) % len(points)][0] - centroid[0], points[(index + 1) % len(points)][1] - centroid[1]
        cross = ax * by - bx * ay
        area += cross
        x += (ax + bx) * cross
        y += (ay + by) * cross
    if area == 0:
        return centroid
    return [centroid[0] + x / (3 * area), centroid[1] + y / (3 * area)]
