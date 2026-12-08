"""Drawing new features on the map: ORBAT Mapper's draw toolbar (MapEditorDrawToolbar,
DrawToolSplitButton) and its plain draw sessions.

Point, line, polygon, rectangle and circle, sketched in the web app's blue. A point is one
click; a line or polygon takes a click per vertex and finishes with a double click, a
right click, a click on the polygon's first vertex, or Enter; a rectangle and a circle
take two clicks. Backspace takes the last vertex back and Escape stops. The shape goes
into the active layer, or the topmost unlocked one, which becomes active; it is named and
styled as ORBAT Mapper names and styles it, and picked. Unless "Keep tool active" is on,
or the drawing ended with Enter, the map then goes back to the tool it had before.

Shapes are made as the web app's MapLibre map makes them (maplibreDrawInteraction): a
rectangle's corners in longitude and latitude from the first click round, a circle's
radius as the ground distance to the second click, and a vertex within a centimetre of
the one before dropped.
"""

from __future__ import annotations

import math
import time
from typing import TYPE_CHECKING

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
)
from qgis.gui import QgsMapCanvas, QgsMapTool, QgsRubberBand
from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor, QCursor
from qgis.utils import iface

from plugin.editor.feature_editing import rectangle_ring
from plugin.editor.feature_layers import geodesic_circle
from plugin.editor.feature_stats import EARTH_RADIUS_M
from plugin.scenario.control_measures import is_control_measure_layer

if TYPE_CHECKING:
    from plugin.editor.session import ScenarioSession

#: DrawToolSplitButton's shapes: draw type, label, QGIS icon.
DRAW_TYPES = (
    ("Point", "Point", "/mActionCapturePoint.svg"),
    ("LineString", "Line", "/mActionCaptureLine.svg"),
    ("Polygon", "Polygon", "/mActionCapturePolygon.svg"),
    ("Rectangle", "Rectangle", "/mActionRectangleExtent.svg"),
    ("Circle", "Circle", "/mActionCircleCenterPoint.svg"),
)
LABELS = {draw_type: label for draw_type, label, _icon in DRAW_TYPES}
#: DRAW_TYPE_POINT_LIMITS: the clicks each shape needs, and takes at most.
POINT_LIMITS = {"Point": (1, 1), "LineString": (2, None), "Polygon": (3, None), "Circle": (2, 2), "Rectangle": (2, 2)}
#: The sketch in maplibreDrawInteraction's renderPreview.
SKETCH_STROKE = QColor("#2563eb")
SKETCH_FILL = QColor(37, 99, 235, 41)
SKETCH_WIDTH = 2
VERTEX_SIZE = 10
#: How near, in pixels, a click must be to a vertex to finish on it.
FINISH_REACH_PX = 12
#: How soon after a double click its closing release comes.
DOUBLE_CLICK_S = 0.5
#: createCirclePreview's steps.
CIRCLE_SKETCH_STEPS = 128
#: ZERO_LENGTH_SEGMENT_TOLERANCE_METERS: vertices this close count as one.
ZERO_LENGTH_M = 0.01
#: appendFreehandVertex: how far the pointer goes before a freehand shape takes a vertex.
FREEHAND_STEP_M = 3
WGS84 = QgsCoordinateReferenceSystem("EPSG:4326")


def progress_text(draw_type: str, count: int) -> str:
    """DrawSessionActionBar's line: the shape and how far along it is."""
    name = LABELS[draw_type]
    if count == 0:
        return f"{name} · Click to start"
    points = f"{count} {'point' if count == 1 else 'points'}"
    remaining = POINT_LIMITS[draw_type][0] - count
    if remaining > 0:
        return f"{name} · {points} — add {'another' if remaining == 1 else f'{remaining} more'}"
    return f"{name} · {points}"


def _haversine_m(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    """turf's distance in metres: haversine on its sphere."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    half_lat = (phi2 - phi1) / 2
    half_lon = math.radians(lon2 - lon1) / 2
    a = math.sin(half_lat) ** 2 + math.sin(half_lon) ** 2 * math.cos(phi1) * math.cos(phi2)
    return 2 * EARTH_RADIUS_M * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _normalized(points: list[list[float]]) -> list[list[float]]:
    """normalizePathCoordinates: a vertex within a centimetre of the one before goes."""
    kept: list[list[float]] = []
    for point in points:
        if not kept or _haversine_m(*kept[-1], *point) > ZERO_LENGTH_M:
            kept.append(point)
    return kept


def _closed(path: list[list[float]]) -> list[list[float]]:
    """closeRing: the first vertex again at the end, unless the last is already there."""
    return path if _haversine_m(*path[0], *path[-1]) <= ZERO_LENGTH_M else [*path, list(path[0])]


class FeatureDrawTool(QgsMapTool):
    """ORBAT Mapper's plain draw session on the QGIS canvas."""

    #: The shape being drawn, or None once the tool stops.
    armedChanged = pyqtSignal(object)

    def __init__(self, canvas: QgsMapCanvas, session: ScenarioSession) -> None:
        super().__init__(canvas)
        self.session = session
        self.draw_type: str | None = None
        self.last_draw_type = "LineString"
        self.add_multiple = False
        # The draw toolbar's Freehand: a held button draws a line or polygon, and letting go
        # finishes it. Snapping (session.snap) goes through the editor's snapper.
        self.freehand = False
        self.snapper = None
        self._sketching = False
        # The shape's vertices so far and the pointer, in degrees, so that a point snapped
        # to a vertex keeps that vertex's coordinates exactly.
        self.vertices: list[list[float]] = []
        self._hover: list[float] | None = None
        self._previous_tool: QgsMapTool | None = None
        self._last_layer_id: str | None = None
        # When and where a double click last finished a shape, so that the release
        # which follows it does not start the next one.
        self._double_click: tuple[float, object] | None = None
        self._shape = QgsRubberBand(canvas, Qgis.GeometryType.Polygon)
        self._shape.setStrokeColor(SKETCH_STROKE)
        self._shape.setFillColor(SKETCH_FILL)
        self._shape.setWidth(SKETCH_WIDTH)
        self._shape.setLineStyle(Qt.PenStyle.DashLine)
        self._points = QgsRubberBand(canvas, Qgis.GeometryType.Point)
        self._points.setIcon(QgsRubberBand.ICON_CIRCLE)
        self._points.setIconSize(VERTEX_SIZE)
        self._points.setStrokeColor(QColor("white"))
        self._points.setFillColor(SKETCH_STROKE)
        self.setCursor(QCursor(Qt.CursorShape.CrossCursor))

    # -- arming ---------------------------------------------------------------------------

    def start(self, draw_type: str) -> bool:
        """Arm the tool with a shape; False when there is no layer to draw into."""
        if self.session.store is None:
            return False
        if self._authoring_layer() is None:
            iface.messageBar().pushMessage(
                "spatial-orbatter", "Add a feature layer, or unlock one, to draw on the map.", level=Qgis.Warning
            )
            return False
        self.draw_type = self.last_draw_type = draw_type
        self._reset_sketch()
        canvas = self.canvas()
        if canvas.mapTool() is not self:
            self._previous_tool = canvas.mapTool()
            canvas.setMapTool(self)
        self._show_progress()
        self.armedChanged.emit(draw_type)
        return True

    def stop(self) -> None:
        """Disarm and give the map back to the tool it had before."""
        previous, self._previous_tool = self._previous_tool, None
        canvas = self.canvas()
        if canvas.mapTool() is self:
            if previous is not None:
                canvas.setMapTool(previous)
            else:
                canvas.unsetMapTool(self)
        self._disarm()

    def deactivate(self) -> None:
        self._disarm()
        super().deactivate()

    def _disarm(self) -> None:
        self._reset_sketch()
        if self.draw_type is not None:
            self.draw_type = None
            iface.statusBarIface().clearMessage()
            self.armedChanged.emit(None)

    def _authoring_layer(self) -> str | None:
        """selectAuthoringLayer: the active layer when it can take features, else the one
        last drawn into, else the topmost unlocked one; the one chosen becomes active."""
        state = self.session.store.state

        def usable(layer_id: str | None) -> bool:
            layer = state.layer_stack_map.get(layer_id) if layer_id else None
            return (
                layer is not None
                and layer.get("kind") == "overlay"
                and not layer.get("locked")
                and not is_control_measure_layer(layer)
            )

        candidates = [self.session.active_layer_id, self._last_layer_id, *reversed(state.layer_stack)]
        chosen = next((each for each in candidates if usable(each)), None)
        if chosen is not None:
            self.session.set_active_layer(chosen)
            self._last_layer_id = chosen
        return chosen

    # -- the canvas -----------------------------------------------------------------------

    def _position(self, pos) -> list[float]:
        """getEventPosition: where the pointer is, in degrees; with Snap on, the drawn
        vertex or edge point it snaps to."""
        point = self.toMapCoordinates(pos)
        snapped = self.snapper(point) if self.session.snap and self.snapper is not None else None
        return snapped or self._lon_lat(point)

    def _freehand_shape(self) -> bool:
        return self.freehand and self.draw_type in ("LineString", "Polygon")

    def canvasPressEvent(self, event) -> None:
        if self._freehand_shape() and event.button() == Qt.MouseButton.LeftButton:
            self._sketching = True
            self.vertices = [self._position(event.pos())]
            self._hover = None
            self._redraw()

    def canvasMoveEvent(self, event) -> None:
        if self.draw_type is None:
            return
        position = self._position(event.pos())
        if self._sketching:
            # appendFreehandVertex: a vertex at least 3 m on from the last.
            if _haversine_m(*self.vertices[-1], *position) >= FREEHAND_STEP_M:
                self.vertices.append(position)
                self._redraw()
            return
        self._hover = position
        self._redraw()

    def canvasReleaseEvent(self, event) -> None:
        if self.draw_type is None:
            return
        if self._sketching:
            self._sketching = False
            if not self.finish(explicit=False):
                # Too short to keep, as a click without a drag is.
                self.vertices = []
                self._redraw()
            return
        if self._double_click is not None:
            at, pos = self._double_click
            self._double_click = None
            if time.monotonic() - at < DOUBLE_CLICK_S and self._pixels_apart(pos, event.pos()) <= FINISH_REACH_PX:
                return
        if event.button() == Qt.MouseButton.RightButton:
            # QGIS's own way to end a line or polygon.
            self.finish(explicit=False)
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        paths = self.draw_type in ("LineString", "Polygon")
        closes = self.draw_type == "Polygon" and len(self.vertices) >= 3 and self._near(event.pos(), self.vertices[0])
        # The second click of a double click lands on the vertex the first one made.
        repeats = paths and bool(self.vertices) and self._near(event.pos(), self.vertices[-1])
        if closes or repeats:
            self.finish(explicit=False)
            return
        self.vertices.append(self._position(event.pos()))
        most = POINT_LIMITS[self.draw_type][1]
        if most is not None and len(self.vertices) >= most:
            self._commit(keep_armed=self.add_multiple)
        else:
            self._redraw()
            self._show_progress()

    def canvasDoubleClickEvent(self, event) -> None:
        """A double click ends a line or polygon; its first click placed the last vertex."""
        if self.draw_type in ("LineString", "Polygon") and self.vertices:
            # Its first click placed the vertex, unless it came without one.
            if not self._near(event.pos(), self.vertices[-1]):
                self.vertices.append(self._position(event.pos()))
            self._double_click = (time.monotonic(), event.pos())
            self.finish(explicit=False)

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if self.draw_type is None:
            event.ignore()
        elif key == Qt.Key.Key_Escape:
            event.accept()
            self.stop()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            event.accept()
            self.finish(explicit=True)
        elif key in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete) and self.vertices:
            event.accept()
            self.vertices.pop()
            self._redraw()
            self._show_progress()
        else:
            event.ignore()

    def finish(self, explicit: bool) -> bool:
        """finishDrawSession: nothing drawn stops the tool, too little keeps it going.
        Enter always stops it afterwards; a double or right click keeps it armed when
        adding multiple."""
        if self.draw_type is None:
            return False
        if not self.vertices:
            self.stop()
            return True
        if self.draw_type not in ("LineString", "Polygon") or len(self.vertices) < POINT_LIMITS[self.draw_type][0]:
            return False
        return self._commit(keep_armed=self.add_multiple and not explicit)

    def _near(self, pos, lon_lat: list[float]) -> bool:
        return self._pixels_apart(self.toCanvasCoordinates(self._from_lon_lat(*lon_lat)), pos) <= FINISH_REACH_PX

    @staticmethod
    def _pixels_apart(first, second) -> float:
        return math.hypot(first.x() - second.x(), first.y() - second.y())

    # -- the shape ------------------------------------------------------------------------

    def _map_crs(self) -> QgsCoordinateReferenceSystem:
        return self.canvas().mapSettings().destinationCrs()

    def _transform(self, source: QgsCoordinateReferenceSystem, target: QgsCoordinateReferenceSystem):
        return QgsCoordinateTransform(source, target, QgsProject.instance())

    def _lon_lat(self, point: QgsPointXY) -> list[float]:
        converted = self._transform(self._map_crs(), WGS84).transform(point)
        return [converted.x(), converted.y()]

    def _from_lon_lat(self, lon: float, lat: float) -> QgsPointXY:
        return self._transform(WGS84, self._map_crs()).transform(QgsPointXY(lon, lat))

    def _geometry(self) -> tuple[dict, dict] | None:
        """The shape as the scenario stores it, with its geometryMeta; None for a line or
        polygon too short once repeated vertices are dropped."""
        kind = self.draw_type
        points = [list(each) for each in self.vertices]
        if kind == "Point":
            return {"type": "Point", "coordinates": points[0]}, {"geometryKind": "Point"}
        if kind == "Rectangle":
            ring = rectangle_ring(points[0], points[1])
            return {"type": "Polygon", "coordinates": [ring]}, {"geometryKind": "Polygon", "shape": "rectangle"}
        if kind == "Circle":
            radius = _haversine_m(*points[0], *points[1])
            return {"type": "Point", "coordinates": points[0]}, {"geometryKind": "Circle", "radius": radius}
        path = _normalized(points)
        if kind == "LineString":
            if len(path) < 2:
                return None
            return {"type": "LineString", "coordinates": path}, {"geometryKind": "LineString"}
        if len(path) < 3:
            return None
        return {"type": "Polygon", "coordinates": [_closed(path)]}, {"geometryKind": "Polygon"}

    def _commit(self, keep_armed: bool) -> bool:
        """Add the shape; False, and drawing goes on, when it is too short to keep."""
        shape = self._geometry()
        if shape is None:
            return False
        layer_id = self._authoring_layer()
        if layer_id is None:
            self.stop()
            return False
        self.vertices = []
        self._redraw()
        geometry, meta = shape
        feature_id = self.session.store.add_drawn_feature(layer_id, geometry, meta, self.session.draw_style)
        if feature_id:
            self.session.select_feature(feature_id)
        if keep_armed:
            self._show_progress()
        else:
            self.stop()
        return True

    # -- the sketch -----------------------------------------------------------------------

    def _reset_sketch(self) -> None:
        self.vertices = []
        self._hover = None
        self._shape.reset(Qgis.GeometryType.Polygon)
        self._points.reset(Qgis.GeometryType.Point)

    def _redraw(self) -> None:
        kind = self.draw_type
        placed = [self._from_lon_lat(*each) for each in self.vertices]
        shown = placed + ([self._from_lon_lat(*self._hover)] if self._hover is not None else [])
        self._points.reset(Qgis.GeometryType.Point)
        for point in shown if kind != "Circle" else shown[:1]:
            self._points.addPoint(point, True)
        outline: list[QgsPointXY] = []
        area = kind in ("Polygon", "Rectangle", "Circle")
        if kind in ("LineString", "Polygon"):
            outline = shown
        elif kind == "Rectangle" and len(shown) >= 2:
            corners = rectangle_ring(self._lon_lat(shown[0]), self._lon_lat(shown[-1]))
            outline = [self._from_lon_lat(lon, lat) for lon, lat in corners]
        elif kind == "Circle" and len(shown) >= 2:
            centre, edge = self._lon_lat(shown[0]), self._lon_lat(shown[-1])
            circle = geodesic_circle(centre[0], centre[1], _haversine_m(*centre, *edge), CIRCLE_SKETCH_STEPS)
            outline = [self._from_lon_lat(point.x(), point.y()) for point in circle.asPolygon()[0]]
        if area and len(outline) >= 3:
            self._shape.setToGeometry(QgsGeometry.fromPolygonXY([outline]), None)
        elif len(outline) >= 2:
            self._shape.reset(Qgis.GeometryType.Line)
            self._shape.setToGeometry(QgsGeometry.fromPolylineXY(outline), None)
        else:
            self._shape.reset(Qgis.GeometryType.Polygon)

    def dispose(self) -> None:
        """Take the sketch off the canvas, for when the plugin unloads."""
        self.stop()
        for band in (self._shape, self._points):
            self.canvas().scene().removeItem(band)

    def _show_progress(self) -> None:
        if self.draw_type is not None:
            hint = "Enter to finish, Backspace to undo a point, Esc to stop"
            iface.statusBarIface().showMessage(f"{progress_text(self.draw_type, len(self.vertices))}   ({hint})")
