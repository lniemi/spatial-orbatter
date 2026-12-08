"""Editing a control measure's shape on the map: ORBAT Mapper's control-measure edit
session (useControlMeasureEditSession on tactical-draw's runEdit).

The measure is drawn from the edit, with handles over it: a white dot on each control
point, grey ones halfway along its segments that add a point when dragged (for kinds
without a fixed number of points), orange ones for the options a kind shapes on the map,
and a blue box whose corners scale it, whose grip turns it and whose inside moves it.
Shift keeps a rule's angles square and a turn to 15° steps; Alt+click takes a point
away. With "Move labels" on, a purple dot over each label moves it, and a label clicked
gets its own box with a grip that turns it. Ctrl+Z and Ctrl+Shift+Z undo and redo inside
the edit. Enter, Escape, a click away from the measure, a time change or another tool
close the edit and keep its work, as one undo step or none when nothing changed; with
"Record feature geometry" on the points go into the measure's timed state instead.
"""

from __future__ import annotations

import copy
import math
from typing import TYPE_CHECKING

from qgis.core import QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsPointXY, QgsProject
from qgis.gui import QgsMapCanvas, QgsMapTool
from qgis.PyQt.QtCore import QPoint, Qt
from qgis.PyQt.QtGui import QCursor

from plugin.editor import control_measure_library as library
from plugin.editor.control_measure_draw import guide_lines
from plugin.editor.control_measure_layers import (
    ZOOM0_METRES_PER_PIXEL,
    drawn_positions,
    ground_metres_per_pixel,
    label_offset_ems,
    text_appearance,
)
from plugin.editor.map_layers import map_zoom
from plugin.scenario import control_measures

if TYPE_CHECKING:
    from plugin.editor.map_layers import ScenarioMapLayers
    from plugin.editor.session import ScenarioSession

#: How near, in pixels, a press must be to a handle to take it.
HIT_TOLERANCE_PX = 12
#: How far a press may move and still be a click.
CLICK_SLOP_PX = 3
#: The box's turning grip above its top edge, and a label's above its own.
ROTATE_GRIP_PX = 28
LABEL_GRIP_PX = 14
#: A label's handle sits this far above its anchor.
LABEL_HANDLE_OFFSET_PX = 14
MIN_SCALE_FACTOR = 0.05
CONSTRAINED_ROTATION_STEP = math.pi / 12
#: fitLabelTransformBox's guess at a label's size from its letters.
CHAR_WIDTH_FACTOR = 0.6
LINE_HEIGHT_FACTOR = 1.2
WGS84 = QgsCoordinateReferenceSystem("EPSG:4326")


# -- the box, in screen pixels --------------------------------------------------------------------


def _rotate(x: float, y: float, angle: float) -> tuple[float, float]:
    cos, sin = math.cos(angle), math.sin(angle)
    return x * cos - y * sin, x * sin + y * cos


def fit_transform_box(pixels: list, angle: float, padding: float = 0) -> dict | None:
    """fitTransformBox: the box at ``angle`` round the pixels, centred on their middle."""
    if not pixels:
        return None
    cx = sum(p[0] for p in pixels) / len(pixels)
    cy = sum(p[1] for p in pixels) / len(pixels)
    local = [_rotate(p[0] - cx, p[1] - cy, -angle) for p in pixels]
    min_x, max_x = min(p[0] for p in local), max(p[0] for p in local)
    min_y, max_y = min(p[1] for p in local), max(p[1] for p in local)
    ox, oy = _rotate((min_x + max_x) / 2, (min_y + max_y) / 2, angle)
    return {
        "center": [cx + ox, cy + oy],
        "halfWidth": max((max_x - min_x) / 2, 1) + padding,
        "halfHeight": max((max_y - min_y) / 2, 1) + padding,
        "angle": angle,
    }


def box_corners(box: dict) -> list:
    center, width, height, angle = box["center"], box["halfWidth"], box["halfHeight"], box["angle"]
    corners = []
    for x, y in ((-width, -height), (width, -height), (width, height), (-width, height)):
        rx, ry = _rotate(x, y, angle)
        corners.append([center[0] + rx, center[1] + ry])
    return corners


def rotate_grip(box: dict, offset: float = ROTATE_GRIP_PX) -> list:
    rx, ry = _rotate(0, -(box["halfHeight"] + offset), box["angle"])
    return [box["center"][0] + rx, box["center"][1] + ry]


def point_in_box(box: dict, pixel: list) -> bool:
    lx, ly = _rotate(pixel[0] - box["center"][0], pixel[1] - box["center"][1], -box["angle"])
    return abs(lx) <= box["halfWidth"] and abs(ly) <= box["halfHeight"]


def pick_box_handle(box: dict, pixel: list, tolerance: float) -> dict | None:
    """pickBoxHandle: a corner scales, the grip turns, the inside moves."""
    for index, corner in enumerate(box_corners(box)):
        if math.dist(corner, pixel) <= tolerance:
            return {"kind": "scale", "index": index}
    if math.dist(rotate_grip(box), pixel) <= tolerance:
        return {"kind": "rotate"}
    if point_in_box(box, pixel):
        return {"kind": "body"}
    return None


def _normalize_angle(angle: float) -> float:
    angle = math.fmod(angle, 2 * math.pi)
    if angle <= -math.pi:
        angle += 2 * math.pi
    elif angle > math.pi:
        angle -= 2 * math.pi
    return angle


def fit_label_box(properties: dict, anchor: list, resolution: float, bearing: float, unclamped: bool = False):
    """fitLabelTransformBox: a label's box guessed from its letters, turned as drawn and
    moved by the label's own offset; None for a label that is not drawn."""
    text = properties.get("text")
    if not isinstance(text, str) or not text:
        return None
    angle = _normalize_angle(math.pi - (properties.get("rotation") or 0) - bearing)
    height = 16.0
    if properties.get("textSizePixels") is not None or (
        properties.get("textSizeMeters") is not None and resolution > 0
    ):
        sized = text_appearance(properties, resolution, unclamped)
        if sized is None:
            return None
        height = max(1.0, sized[0])
    lines = text.split("\n")
    width = max(len(line) for line in lines) * CHAR_WIDTH_FACTOR * height
    right, down = label_offset_ems(properties)
    local_x = {"start": width / 2, "end": -width / 2}.get(properties.get("textAnchor"), 0) + right * height
    local_y = down * height
    center = list(anchor)
    if local_x or local_y:
        ox, oy = _rotate(local_x, local_y, angle)
        center = [anchor[0] + ox, anchor[1] + oy]
    return {
        "center": center,
        "halfWidth": width / 2 + 4,
        "halfHeight": len(lines) * LINE_HEIGHT_FACTOR * height / 2 + 4,
        "angle": angle,
    }


# -- label anchors ------------------------------------------------------------------------------------


def resolve_placement(raw) -> dict:
    """resolveAmplifierPlacement: a bare [lon, lat] or a ``{position, rotation}``."""
    if isinstance(raw, list):
        return {"position": raw}
    if isinstance(raw, dict):
        return {key: raw[key] for key in ("position", "rotation") if raw.get(key) is not None}
    return {}


def merge_placement(existing, incoming):
    """mergeAmplifierPlacementField."""
    merged = {**resolve_placement(existing), **resolve_placement(incoming)}
    if merged.get("rotation") is None:
        return list(merged["position"]) if merged.get("position") else None
    if merged.get("position"):
        return {"position": list(merged["position"]), "rotation": merged["rotation"]}
    return {"rotation": merged["rotation"]}


class ControlMeasureEditTool(QgsMapTool):
    """A control measure's shape edit on the QGIS canvas."""

    def __init__(self, canvas: QgsMapCanvas, session: ScenarioSession, map_layers: ScenarioMapLayers) -> None:
        super().__init__(canvas)
        self.session = session
        self.map_layers = map_layers
        self.snapper = None
        self.measure_id = ""
        self._previous_tool: QgsMapTool | None = None
        self._folding = False
        self._reset()
        self.setCursor(QCursor(Qt.CursorShape.ArrowCursor))
        session.controlMeasureEditRequested.connect(
            lambda measure_id: self.start(measure_id) if measure_id else self.close()
        )
        session.controlMeasureLabelDragChanged.connect(self._label_drag_changed)
        session.timeChanged.connect(lambda _t: self.close())
        session.scenarioReplaced.connect(self.abort)
        session.changed.connect(self._store_changed)

    def _label_drag_changed(self, on: bool) -> None:
        if not on:
            self.selected_label = None
        if self.measure_id:
            self._draw()

    def _reset(self) -> None:
        self.kind = ""
        self.rule: dict = {}
        self.points: list = []
        self.options: dict = {}
        self.style: dict = {}
        self.amplifiers: dict | None = None
        self.placements: dict | None = None
        self.size_anchor = "ground"
        self.box_angle = 0.0
        self.box: dict | None = None
        self.features: list = []
        self.history: list = []
        self.history_index = 0
        self.drag: dict | None = None
        self.selected_label: str | None = None
        self.label_box: dict | None = None
        self._press: QPoint | None = None
        self._press_hit = False
        self._body_click = False
        self._start_update: dict = {}

    # -- opening and closing -------------------------------------------------------------------

    def start(self, measure_id: str) -> bool:
        """Open the edit on a control measure; False when it cannot be edited: a kind the
        library does not know, or a lock."""
        store = self.session.store
        item = store.state.layer_item_map.get(measure_id) if store else None
        if not control_measures.is_control_measure(item) or item.get("graphicKind") not in library.catalog():
            return False
        layer = store.state.layer_stack_map.get(item.get("_pid")) or {}
        if item.get("locked") or layer.get("locked"):
            return False
        self.close()
        measure = control_measures.to_control_measure(item)
        self._reset()
        self.measure_id, self.kind = measure_id, measure["kind"]
        self.rule = library.edit_rule(self.kind)
        self.points = measure["controlPoints"]
        self.options = dict(measure.get("options") or {})
        self.style = measure["style"]
        self.amplifiers = dict(measure["textAmplifiers"]) if measure.get("textAmplifiers") else None
        self.placements = copy.deepcopy(measure["amplifierPlacements"]) if measure.get("amplifierPlacements") else None
        self.size_anchor = library.size_anchor(self.kind, self.options)
        self._start_update = self._update()
        self.history = [self._capture()]
        canvas = self.canvas()
        if canvas.mapTool() is not self:
            self._previous_tool = canvas.mapTool()
            canvas.setMapTool(self)
        self.map_layers.editing_control_measure_id = measure_id
        self.map_layers.refresh_control_measures()
        self._render()
        self.session.control_measure_edit_id = measure_id
        self.session.controlMeasureEditChanged.emit()
        return True

    def close(self, switch_tool: bool = True) -> None:
        """End the edit and keep its work: the one store write a changed edit makes. The
        map goes back to the tool it had, unless another is taking it anyway."""
        if not self.measure_id:
            return
        measure_id, kind = self.measure_id, self.kind
        update = self._update()
        if self.size_anchor == "ground" and "options" in update:
            update["options"] = library.bake_to_ground(kind, update["options"], self._resolution())
        changed = update != self._start_update
        self._end(switch_tool)
        if changed:
            self._fold(measure_id, update)

    def abort(self) -> None:
        """End the edit and write nothing, as when the scenario itself goes."""
        if self.measure_id:
            self._end()

    def _end(self, switch_tool: bool = True) -> None:
        self.measure_id = ""
        self._reset()
        self.map_layers.editing_control_measure_id = ""
        self.map_layers.clear_control_measure_preview()
        self.map_layers.clear_control_measure_handles()
        self.map_layers.refresh_control_measures()
        previous, self._previous_tool = self._previous_tool, None
        canvas = self.canvas()
        if switch_tool and canvas.mapTool() is self:
            if previous is not None:
                canvas.setMapTool(previous)
            else:
                canvas.unsetMapTool(self)
        self.session.control_measure_edit_id = ""
        self.session.controlMeasureEditChanged.emit()

    def _fold(self, measure_id: str, update: dict) -> None:
        """applyScenarioControlMeasureEdit: with recording on, the points go into the
        timed state and the rest stays timeless, in one undo step."""
        store = self.session.store
        self._folding = True
        try:
            if not self.session.record_geometry:
                store.update_control_measure(measure_id, update)
                return
            timeless = {key: value for key, value in update.items() if key != "controlPoints"}
            with store.transaction("Update feature geometry"):
                if timeless:
                    store.update_control_measure(measure_id, timeless)
                store.add_control_measure_state_points(measure_id, update["controlPoints"])
        finally:
            self._folding = False

    def deactivate(self) -> None:
        # Another tool taking the map closes the edit, keeping its work.
        if self.measure_id:
            self._previous_tool = None
            self.close(switch_tool=False)
        super().deactivate()

    def _store_changed(self, _changes) -> None:
        """A change made elsewhere closes the edit: it keeps its work when it has any."""
        if self.measure_id and not self._folding:
            item = self.session.store.state.layer_item_map.get(self.measure_id)
            if item is None or self._update() == self._start_update:
                self.abort()
            else:
                self.close()

    def dispose(self) -> None:
        self.abort()

    # -- the working measure --------------------------------------------------------------------

    def _update(self) -> dict:
        """toControlMeasureEditUpdate: what an edit writes."""
        update: dict = {"controlPoints": [list(point) for point in self.points]}
        if self.options:
            update["options"] = dict(self.options)
        if self.amplifiers:
            update["textAmplifiers"] = dict(self.amplifiers)
        if self.placements:
            update["amplifierPlacements"] = copy.deepcopy(self.placements)
        return update

    def _capture(self) -> dict:
        return copy.deepcopy(
            {
                "points": self.points,
                "options": self.options,
                "amplifiers": self.amplifiers,
                "placements": self.placements,
                "box_angle": self.box_angle,
            }
        )

    def _restore(self, snapshot: dict) -> None:
        snapshot = copy.deepcopy(snapshot)
        self.points, self.options = snapshot["points"], snapshot["options"]
        self.amplifiers, self.placements = snapshot["amplifiers"], snapshot["placements"]
        self.box_angle = snapshot["box_angle"]

    def _record(self) -> None:
        """A finished gesture into the edit's history, dropping what was undone."""
        snapshot = self._capture()
        if snapshot == self.history[self.history_index]:
            return
        del self.history[self.history_index + 1 :]
        self.history.append(snapshot)
        self.history_index += 1

    def undo(self) -> bool:
        if self.history_index == 0:
            return False
        self.history_index -= 1
        self._restore(self.history[self.history_index])
        self._render()
        return True

    def redo(self) -> bool:
        if self.history_index >= len(self.history) - 1:
            return False
        self.history_index += 1
        self._restore(self.history[self.history_index])
        self._render()
        return True

    def _modes(self) -> list[str]:
        modes = ["reshape", "transform"]
        return [*modes, "labeldrag"] if self.session.control_measure_label_drag else modes

    # -- the map ----------------------------------------------------------------------------------

    def _resolution(self) -> float:
        return ZOOM0_METRES_PER_PIXEL / 2 ** map_zoom(self.canvas())

    def _to_pixel(self, lon_lat) -> list[float]:
        """A position on screen, in fractional pixels as the web app's box math takes them."""
        crs = self.canvas().mapSettings().destinationCrs()
        point = QgsCoordinateTransform(WGS84, crs, QgsProject.instance()).transform(QgsPointXY(lon_lat[0], lon_lat[1]))
        pixel = self.canvas().getCoordinateTransform().transform(point)
        return [pixel.x(), pixel.y()]

    def _from_pixel(self, pixel) -> list[float]:
        point = self.canvas().getCoordinateTransform().toMapCoordinatesF(pixel[0], pixel[1])
        crs = self.canvas().mapSettings().destinationCrs()
        converted = QgsCoordinateTransform(crs, WGS84, QgsProject.instance()).transform(point)
        return [converted.x(), converted.y()]

    def _snapped(self, pixel) -> list[float]:
        """Where a dragged point goes: the drawn vertex or edge it snaps to with Snap on."""
        point = self.canvas().getCoordinateTransform().toMapCoordinatesF(pixel[0], pixel[1])
        snapped = self.snapper(point) if self.session.snap and self.snapper is not None else None
        return snapped or self._from_pixel(pixel)

    def _render(self) -> None:
        """The measure as edited, its guide, its box and handles."""
        working = {
            "id": self.measure_id,
            "kind": self.kind,
            "controlPoints": self.points,
            "options": self.options,
            "style": self.style,
        }
        if self.amplifiers:
            working["textAmplifiers"] = self.amplifiers
        if self.placements:
            working["amplifierPlacements"] = self.placements
        render = library.render(working, ground_metres_per_pixel(self.points, self._resolution()))
        self.features = render["features"] if render else []
        guide = []
        if self.rule.get("guide"):
            area = self.rule.get("geometry") == "area"
            guide = guide_lines(
                library.guide_points(self.kind, self.points), area, self.rule.get("trailingFixedSlots", 0)
            )
        self.map_layers.preview_control_measure(render, [], guide)
        self._refit_box()
        self._draw()

    def _option_transform_in_flight(self) -> bool:
        drag = self.drag or {}
        return drag.get("type") == "box" and self.rule.get("folds") and drag["kind"] in ("rotate", "scale")

    def _refit_box(self) -> None:
        drag = self.drag or {}
        if drag.get("type") == "box" and not self._option_transform_in_flight():
            return
        if self.kind == "text":
            label = next(
                (
                    f
                    for f in self.features
                    if f["geometry"]["type"] == "Point" and isinstance((f.get("properties") or {}).get("text"), str)
                ),
                None,
            )
            self.box = (
                fit_label_box(
                    label["properties"],
                    self._to_pixel(label["geometry"]["coordinates"]),
                    self._resolution(),
                    self._bearing(),
                    True,
                )
                if label
                else None
            )
            return
        pixels = [self._to_pixel(p) for p in drawn_positions(self.features)]
        angle = drag["last_box"]["angle"] if self._option_transform_in_flight() else self.box_angle
        self.box = fit_transform_box(pixels, angle)

    def _bearing(self) -> float:
        return math.radians(self.canvas().rotation())

    def _handle_set(self) -> list[dict]:
        """buildHandleSet with the option handles: vertices, then midpoints, then options."""
        handles: list[dict] = []
        if "reshape" not in self._modes():
            return handles
        hidden = self.rule.get("hidden") or []
        for index, point in enumerate(self.points):
            if index not in hidden:
                handles.append({"kind": "vertex", "index": index, "position": point})
        if self.rule.get("midpoints"):
            trailing = self.rule.get("trailingFixedSlots", 0)
            count = len(self.points)
            ring = self.rule.get("closedRing") and trailing == 0 and count >= 3
            edges = count if ring else count - 1 - trailing
            for index in range(max(0, edges)):
                a, b = self.points[index], self.points[(index + 1) % count]
                handles.append({"kind": "midpoint", "index": index, "position": [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2]})
        for index, handle in enumerate(library.option_handles(self.kind, self.points, self.options)):
            handles.append({"kind": "option", "index": index, "id": handle["id"], "position": handle["position"]})
        return handles

    def _live_box(self) -> dict | None:
        drag = self.drag or {}
        if drag.get("type") == "box" and not self._option_transform_in_flight():
            return drag["last_box"]
        return self.box

    def _draw(self) -> None:
        """The handles and the box outlines on the map."""
        handles: dict[str, list] = {}
        outlines: list = []
        for handle in self._handle_set():
            handles.setdefault(handle["kind"], []).append(handle["position"])
        if "labeldrag" in self._modes():
            self._label_handles(handles, outlines)
        box = self._live_box()
        if "transform" in self._modes() and box is not None:
            corners = [self._from_pixel(corner) for corner in box_corners(box)]
            outlines.append([*corners, corners[0]])
            handles.setdefault("scale", []).extend(corners)
            handles.setdefault("rotate", []).append(self._from_pixel(rotate_grip(box)))
        self.map_layers.show_control_measure_handles(handles, outlines)

    # -- labels ------------------------------------------------------------------------------------

    def _labels(self) -> list[dict]:
        return [
            f
            for f in self.features
            if isinstance((f.get("properties") or {}).get("labelPlacementKey"), str)
            and f["geometry"]["type"] == "Point"
        ]

    def _label(self, key: str | None) -> dict | None:
        return next((f for f in self._labels() if f["properties"]["labelPlacementKey"] == key), None)

    def _label_box(self, feature: dict) -> dict | None:
        return fit_label_box(
            feature["properties"],
            self._to_pixel(feature["geometry"]["coordinates"]),
            self._resolution(),
            self._bearing(),
        )

    def _label_handles(self, handles: dict, outlines: list) -> None:
        """A purple dot over each label but the picked one, which has a box and a grip."""
        drag = self.drag or {}
        self.label_box = drag.get("live_box") if drag.get("type") == "label-rotate" else None
        selected = self._label(self.selected_label)
        if self.selected_label and selected is None:
            self.selected_label = None
        if self.label_box is None and selected is not None:
            self.label_box = self._label_box(selected)
        for feature in self._labels():
            if feature["properties"]["labelPlacementKey"] == self.selected_label:
                continue
            x, y = self._to_pixel(feature["geometry"]["coordinates"])
            handles.setdefault("label", []).append(self._from_pixel([x, y - LABEL_HANDLE_OFFSET_PX]))
        if self.label_box is not None:
            corners = [self._from_pixel(corner) for corner in box_corners(self.label_box)]
            outlines.append([*corners, corners[0]])
            handles.setdefault("rotate", []).append(self._from_pixel(rotate_grip(self.label_box, LABEL_GRIP_PX)))

    def _labels_down(self, pixel: list, tolerance: float) -> bool:
        """createLabelPlacement's press: the picked label's grip or box, else any label's
        dot, anchor or box."""
        selected = self._label(self.selected_label)
        if self.label_box is not None and selected is not None:
            anchor = self._to_pixel(selected["geometry"]["coordinates"])
            if math.dist(rotate_grip(self.label_box, LABEL_GRIP_PX), pixel) <= tolerance:
                properties = selected["properties"]
                self.drag = {
                    "type": "label-rotate",
                    "key": self.selected_label,
                    "anchor": anchor,
                    "start_angle": math.atan2(pixel[1] - anchor[1], pixel[0] - anchor[0]),
                    "start_rotation": properties.get("rotation") or 0,
                    "placements": copy.deepcopy(self.placements),
                    "down": pixel,
                    "properties": properties,
                    "live_box": self.label_box,
                }
                return True
            if point_in_box(self.label_box, pixel):
                self.drag = self._label_move(self.selected_label, anchor, pixel)
                return True
        for feature in self._labels():
            anchor = self._to_pixel(feature["geometry"]["coordinates"])
            near = any(
                math.dist([anchor[0], anchor[1] - lift], pixel) <= tolerance for lift in (0, LABEL_HANDLE_OFFSET_PX)
            )
            box = self._label_box(feature)
            if near or (box is not None and point_in_box(box, pixel)):
                self.drag = self._label_move(feature["properties"]["labelPlacementKey"], anchor, pixel)
                return True
        return False

    def _label_move(self, key: str, anchor: list, pixel: list) -> dict:
        return {
            "type": "label-move",
            "key": key,
            "offset": [anchor[0] - pixel[0], anchor[1] - pixel[1]],
            "placements": copy.deepcopy(self.placements),
            "down": pixel,
        }

    def _place_label(self, key: str, value) -> None:
        merged = merge_placement((self.placements or {}).get(key), value)
        placements = dict(self.placements or {})
        if merged is None:
            placements.pop(key, None)
        else:
            placements[key] = merged
        self.placements = placements or None

    # -- the mouse --------------------------------------------------------------------------------

    def canvasPressEvent(self, event) -> None:
        if not self.measure_id or event.button() != Qt.MouseButton.LeftButton:
            return
        pixel = [float(event.pos().x()), float(event.pos().y())]
        self._press, self._press_hit, self._body_click = event.pos(), False, False
        alt = bool(event.modifiers() & Qt.KeyboardModifier.AltModifier)
        if "labeldrag" in self._modes() and self._labels_down(pixel, HIT_TOLERANCE_PX):
            self._press_hit = True
            return
        hit = next(
            (h for h in self._handle_set() if math.dist(self._to_pixel(h["position"]), pixel) <= HIT_TOLERANCE_PX), None
        )
        if hit is not None:
            self._press_hit = True
            if hit["kind"] == "vertex" and alt:
                if self._can_delete(hit["index"]):
                    self._delete_vertex(hit["index"])
                return
            if hit["kind"] == "option":
                self.drag = {"type": "option", "id": hit["id"], "options": dict(self.options)}
                return
            before = [list(point) for point in self.points]
            if hit["kind"] == "vertex":
                base, index = before, hit["index"]
            else:
                index = hit["index"] + 1
                a, b = before[hit["index"]], before[(hit["index"] + 1) % len(before)]
                base = [*before[:index], [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2], *before[index:]]
                self.points = [list(point) for point in base]
                self._render()
            self.drag = {"type": "handle", "before": before, "base": base, "index": index}
            return
        box = self.box
        if "transform" in self._modes() and box is not None:
            box_hit = pick_box_handle(box, pixel, HIT_TOLERANCE_PX)
            if box_hit is not None:
                self._press_hit = True
                options = dict(self.options)
                if box_hit["kind"] == "rotate":
                    patch = library.freeze_orientation(self.kind, self.points, self.options)
                    if patch:
                        self.options = {**self.options, **patch}
                        self._render()
                self.drag = {
                    "type": "box",
                    "kind": box_hit["kind"],
                    "corner": box_hit.get("index", 0),
                    "before": [list(point) for point in self.points],
                    "placements": copy.deepcopy(self.placements),
                    "box": dict(box),
                    "last_box": dict(box),
                    "down": pixel,
                    "options": options,
                }

    def canvasMoveEvent(self, event) -> None:
        if not self.measure_id:
            return
        pixel = [float(event.pos().x()), float(event.pos().y())]
        shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        drag = self.drag
        if drag is None:
            over = any(math.dist(self._to_pixel(h["position"]), pixel) <= HIT_TOLERANCE_PX for h in self._handle_set())
            over = over or (self.box is not None and pick_box_handle(self.box, pixel, HIT_TOLERANCE_PX) is not None)
            self.canvas().setCursor(QCursor(Qt.CursorShape.OpenHandCursor if over else Qt.CursorShape.ArrowCursor))
            return
        self.canvas().setCursor(QCursor(Qt.CursorShape.ClosedHandCursor))
        if drag["type"] == "handle":
            self.points = self._handle_points(drag, pixel, shift)
        elif drag["type"] == "option":
            patch = library.drag_option_handle(
                self.kind, self.points, drag["options"], drag["id"], self._from_pixel(pixel)
            )
            if patch:
                self.options = {**drag["options"], **patch}
        elif drag["type"] == "box":
            self._box_step(drag, pixel, shift)
        elif drag["type"] == "label-move":
            self._place_label(
                drag["key"], self._from_pixel([pixel[0] + drag["offset"][0], pixel[1] + drag["offset"][1]])
            )
        elif drag["type"] == "label-rotate":
            rotation = self._label_rotation(drag, pixel)
            live = fit_label_box(
                {**drag["properties"], "rotation": rotation}, drag["anchor"], self._resolution(), self._bearing()
            )
            if live is not None:
                drag["live_box"] = live
            self._place_label(drag["key"], {"rotation": rotation})
        self._render()

    def canvasReleaseEvent(self, event) -> None:
        if not self.measure_id or event.button() != Qt.MouseButton.LeftButton:
            return
        pixel = [float(event.pos().x()), float(event.pos().y())]
        shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        drag, self.drag = self.drag, None
        moved = self._press is not None and math.dist([self._press.x(), self._press.y()], pixel) > CLICK_SLOP_PX
        if drag is None:
            if not self._press_hit and not moved:
                self._click_away(event)
            return
        if drag["type"] == "handle":
            self.points = library.round_points(self._handle_points(drag, pixel, shift))
        elif drag["type"] == "option":
            patch = library.drag_option_handle(
                self.kind, self.points, drag["options"], drag["id"], self._from_pixel(pixel)
            )
            self.options = {**drag["options"], **(patch or {})}
        elif drag["type"] == "box":
            if drag["kind"] == "body" and not moved:
                self.points, self.placements = drag["before"], drag["placements"]
                self._render()
                return
            self.drag = drag
            final = self._box_step(drag, pixel, shift)
            self.drag = None
            if drag["kind"] == "rotate" and self.kind != "text":
                self.box_angle += final["angle"] - drag["box"]["angle"]
            self.points = library.round_points(self.points)
        elif drag["type"] == "label-move":
            self.placements = drag["placements"]
            if moved:
                self._place_label(
                    drag["key"], self._from_pixel([pixel[0] + drag["offset"][0], pixel[1] + drag["offset"][1]])
                )
            else:
                self.selected_label = None if self.selected_label == drag["key"] else drag["key"]
        elif drag["type"] == "label-rotate":
            self.placements = drag["placements"]
            if moved:
                self._place_label(drag["key"], {"rotation": self._label_rotation(drag, pixel)})
        self._render()
        self._record()

    def _handle_points(self, drag: dict, pixel: list, shift: bool) -> list:
        """beginHandleDrag's move: the point dragged, kept to the kind's shape by its rule."""
        index = drag["index"]
        points = [self._snapped(pixel) if i == index else list(point) for i, point in enumerate(drag["base"])]
        points = library.transform_points(self.kind, drag["before"], points, index)
        if shift and self.rule.get("constrains"):
            points = library.constrain(self.kind, points, index)
        return points

    def _box_step(self, drag: dict, pixel: list, shift: bool) -> dict:
        """beginBoxDrag's move: the points scaled from the far corner, turned about the
        middle or moved, all in screen pixels; a kind that folds a scale or turn into its
        options keeps its points. Returns the box as moved."""
        box, before = drag["box"], drag["before"]
        kind = drag["kind"]
        if kind == "scale":
            anchor = box_corners(box)[(drag["corner"] + 2) % 4]
            start = math.dist(drag["down"], anchor)
            factor = max(math.dist(pixel, anchor) / start if start else 1.0, MIN_SCALE_FACTOR)
            points = []
            for point in before:
                x, y = self._to_pixel(point)
                points.append(
                    self._from_pixel([anchor[0] + (x - anchor[0]) * factor, anchor[1] + (y - anchor[1]) * factor])
                )
            moved = {
                "center": [
                    anchor[0] + (box["center"][0] - anchor[0]) * factor,
                    anchor[1] + (box["center"][1] - anchor[1]) * factor,
                ],
                "halfWidth": box["halfWidth"] * factor,
                "halfHeight": box["halfHeight"] * factor,
                "angle": box["angle"],
            }
        elif kind == "rotate":
            center = box["center"]
            angle = math.atan2(pixel[1] - center[1], pixel[0] - center[0]) - math.atan2(
                drag["down"][1] - center[1], drag["down"][0] - center[0]
            )
            if shift:
                angle = (
                    round((box["angle"] + angle) / CONSTRAINED_ROTATION_STEP) * CONSTRAINED_ROTATION_STEP - box["angle"]
                )
            points = []
            for point in before:
                x, y = self._to_pixel(point)
                rx, ry = _rotate(x - center[0], y - center[1], angle)
                points.append(self._from_pixel([center[0] + rx, center[1] + ry]))
            moved = {**box, "center": list(center), "angle": box["angle"] + angle}
        else:
            origin, cursor = self._from_pixel(drag["down"]), self._from_pixel(pixel)
            points = [[p[0] + cursor[0] - origin[0], p[1] + cursor[1] - origin[1], *p[2:]] for p in before]
            moved = {
                **box,
                "center": [
                    box["center"][0] + pixel[0] - drag["down"][0],
                    box["center"][1] + pixel[1] - drag["down"][1],
                ],
            }
        drag["last_box"] = moved
        if self.rule.get("folds") and kind in ("rotate", "scale"):
            scale = (
                max(moved["halfWidth"] / box["halfWidth"], moved["halfHeight"] / box["halfHeight"])
                if kind == "scale"
                else 1
            )
            patch = library.box_transform_options(
                self.kind, drag["options"], scale, moved["angle"] - box["angle"] if kind == "rotate" else 0
            )
            self.points = [list(point) for point in before]
            self.options = {**drag["options"], **(patch or {})}
        else:
            self.points = points
            self.placements = self._transformed_placements(drag["placements"], box, moved)
        return moved

    def _transformed_placements(self, placements: dict | None, before: dict, after: dict) -> dict | None:
        """transformAmplifierPlacements: moved label anchors carried with the box."""
        if not placements:
            return placements
        scale_x, scale_y = after["halfWidth"] / before["halfWidth"], after["halfHeight"] / before["halfHeight"]
        turn = after["angle"] - before["angle"]
        result = {}
        for field, raw in placements.items():
            resolved = resolve_placement(raw)
            rotation = resolved["rotation"] - turn if resolved.get("rotation") is not None else None
            if not resolved.get("position"):
                if rotation is not None:
                    result[field] = {"rotation": rotation}
                continue
            x, y = self._to_pixel(resolved["position"])
            lx, ly = _rotate(x - before["center"][0], y - before["center"][1], -before["angle"])
            ox, oy = _rotate(lx * scale_x, ly * scale_y, after["angle"])
            position = self._from_pixel([after["center"][0] + ox, after["center"][1] + oy])
            result[field] = {"position": position, "rotation": rotation} if rotation is not None else position
        return result

    def _label_rotation(self, drag: dict, pixel: list) -> float:
        anchor = drag["anchor"]
        return drag["start_rotation"] - (math.atan2(pixel[1] - anchor[1], pixel[0] - anchor[0]) - drag["start_angle"])

    def _can_delete(self, index: int) -> bool:
        """canDeleteVertex: a spine point of a kind with midpoints, while enough remain."""
        if not self.rule.get("midpoints"):
            return False
        spine = len(self.points) - self.rule.get("trailingFixedSlots", 0)
        least = self.rule.get("minimumUserPoints")
        least = least if least is not None else (3 if self.rule.get("geometry") == "area" else 2)
        return 0 <= index < spine and spine - 1 >= least

    def _delete_vertex(self, index: int) -> None:
        before = [list(point) for point in self.points]
        remaining = [point for i, point in enumerate(before) if i != index]
        self.points = library.round_points(library.transform_points(self.kind, before, remaining, index))
        self._render()
        self._record()

    def _click_away(self, event) -> None:
        """A click beside the measure closes the edit and then picks as a click would."""
        point = event.mapPoint()
        if self.measure_id in self.map_layers.control_measures_at(point):
            return
        previous = self._previous_tool
        self.close()
        if previous is not None and hasattr(previous, "pick_at"):
            previous.pick_at(point, event.modifiers())

    # -- keys ----------------------------------------------------------------------------------------

    def keyPressEvent(self, event) -> None:
        if not self.measure_id:
            event.ignore()
            return
        key, modifiers = event.key(), event.modifiers()
        ctrl = bool(modifiers & Qt.KeyboardModifier.ControlModifier)
        if key in (Qt.Key.Key_Escape, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            event.accept()
            self.close()
        elif ctrl and key == Qt.Key.Key_Z:
            event.accept()
            if modifiers & Qt.KeyboardModifier.ShiftModifier:
                self.redo()
            else:
                self.undo()
        elif ctrl and key == Qt.Key.Key_Y:
            event.accept()
            self.redo()
        else:
            event.ignore()
