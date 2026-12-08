"""Drawing control measures on the map: ORBAT Mapper's control-measure draw session
(useControlMeasureDrawSession on tactical-draw's runFixedLengthDraw and
runVariableLengthDraw) and the toolbar's remembered kinds (controlMeasureToolStore).

A kind with a fixed number of points finishes itself on its last click. Any other takes
clicks until it has enough, then finishes on a click on its last point (or an area's
first), a double or right click, or Enter. The library's draw rule shapes the points as
they come, Shift squares the angles of a rule that has them, and the preview is the
measure as it will be drawn, over a dashed guide through the clicks. The measure goes
into the control-measure layer chosen when the tool was armed, made with the kind's
default options and the toolbar's defaults, its pixel sizes turned into metres at the
scale it was finished at; it is named after its kind and numbered in its layer, and
picked. Escape gives up; Ctrl+Z does nothing while drawing, as there.
"""

from __future__ import annotations

import json
import math
import time
from typing import TYPE_CHECKING, Callable

from qgis.core import Qgis, QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsPointXY, QgsProject
from qgis.gui import QgsMapCanvas, QgsMapTool
from qgis.PyQt.QtCore import QSettings, Qt, pyqtSignal
from qgis.PyQt.QtGui import QCursor
from qgis.utils import iface

from plugin.editor import control_measure_library as library
from plugin.editor.control_measure_layers import ZOOM0_METRES_PER_PIXEL, ground_metres_per_pixel
from plugin.editor.control_measure_style import GENERIC_GRAPHICS_ENTITY
from plugin.editor.map_layers import map_zoom
from plugin.scenario import control_measures
from plugin.scenario.codec import new_id

if TYPE_CHECKING:
    from plugin.editor.map_layers import ScenarioMapLayers
    from plugin.editor.session import ScenarioSession

#: The kinds the toolbar offers before any is picked; picks go first, twelve at most.
DEFAULT_PINNED_KINDS = ("phase-line", "boundary", "main-attack", "area")
MAX_PINNED_KINDS = 12
DEFAULT_KIND = "main-attack"
_SETTINGS = "spatial_orbatter/control_measures/"
#: What a new control measure is born with until the defaults are changed: Friend, as
#: a control measure is nearly always one's own.
NEW_MEASURE_DEFAULTS = {"standardIdentity": "3", "colorMode": "identity", "status": "present"}
#: How near, in pixels, a click must be to a point to finish on it (a mouse's reach).
FINISH_REACH_PX = 4
#: How soon after a double click its closing release comes.
DOUBLE_CLICK_S = 0.5
WGS84 = QgsCoordinateReferenceSystem("EPSG:4326")


# -- the toolbar's remembered kinds ------------------------------------------------------------


def pinned_kinds() -> list[str]:
    raw = QSettings().value(_SETTINGS + "pinned", "")
    try:
        kinds = json.loads(raw) if raw else list(DEFAULT_PINNED_KINDS)
    except (TypeError, ValueError):
        kinds = list(DEFAULT_PINNED_KINDS)
    return [kind for kind in kinds if isinstance(kind, str)]


def _save_pinned(kinds: list[str]) -> None:
    QSettings().setValue(_SETTINGS + "pinned", json.dumps(kinds))


def pin_kind(kind: str) -> None:
    """Most recently used first, the oldest dropped once there are twelve."""
    _save_pinned([kind, *(each for each in pinned_kinds() if each != kind)][:MAX_PINNED_KINDS])


def toggle_pinned(kind: str) -> None:
    kinds = pinned_kinds()
    if kind in kinds:
        _save_pinned([each for each in kinds if each != kind])
    else:
        pin_kind(kind)


def reset_pinned() -> None:
    _save_pinned(list(DEFAULT_PINNED_KINDS))


def last_kind() -> str:
    kind = str(QSettings().value(_SETTINGS + "last", DEFAULT_KIND))
    return kind if kind in library.catalog() else DEFAULT_KIND


# -- a new measure ---------------------------------------------------------------------------------


def narrow_defaults(defaults: dict, kind: str) -> dict:
    """newControlMeasureDefaults: the toolbar's defaults cut to what ``kind`` may be born
    with. Stroke width where it paints a stroke; colour and a fill only for Generic
    Graphics; smoothing where it smooths; and its doctrinal choices."""
    meta = library.catalog().get(kind) or {}
    paints = meta.get("paints") or {}
    generic = meta.get("entity") == GENERIC_GRAPHICS_ENTITY
    fill = generic and paints.get("fill") == "user"
    narrowed = {key: value for key, value in defaults.items() if key not in ("style", "options")}
    style = defaults.get("style") or {}
    authored = {}
    if paints.get("stroke") and style.get("strokeWidth") is not None:
        authored["strokeWidth"] = style["strokeWidth"]
    if generic and style.get("color") is not None:
        authored["color"] = style["color"]
    if fill and style.get("fillPattern") is not None:
        authored["fillPattern"] = style["fillPattern"]
    if authored:
        narrowed["style"] = authored
    options = defaults.get("options") or {}
    chosen = {}
    params = {each["key"]: each for each in meta.get("params") or []}
    if fill and isinstance(options.get("filled"), bool):
        chosen["filled"] = options["filled"]
    if (params.get("smooth") or {}).get("type") == "boolean":
        if isinstance(options.get("smooth"), bool):
            chosen["smooth"] = options["smooth"]
        if (params.get("smoothResolution") or {}).get("type") == "number" and isinstance(
            options.get("smoothResolution"), (int, float)
        ):
            chosen["smoothResolution"] = options["smoothResolution"]
    if options:
        for parameter in library.panel(kind, None)["params"]:
            if (
                parameter["type"] != "text"
                and parameter["role"] == "doctrinal"
                and options.get(parameter["key"]) is not None
            ):
                chosen[parameter["key"]] = options[parameter["key"]]
    if chosen:
        narrowed["options"] = chosen
    return narrowed


def new_item(kind: str, defaults: dict) -> dict:
    """The item a set of defaults makes, before it has any points."""
    item = {"kind": "tacticalGraphic", "id": "", "graphicKind": kind, "controlPoints": []}
    for key in ("standardIdentity", "colorMode", "status"):
        if defaults.get(key) is not None:
            item[key] = defaults[key]
    for key in ("style", "options"):
        if defaults.get(key) is not None:
            item[key] = dict(defaults[key])
    return item


def next_name(state, layer_id: str, kind: str) -> str:
    """nextControlMeasureName: the kind's name and the first number free in the layer."""
    base = (library.catalog().get(kind) or {}).get("name") or kind
    layer = state.layer_stack_map.get(layer_id) or {}
    names = {(state.layer_item_map.get(item_id) or {}).get("name") for item_id in layer.get("items") or []}
    number = 1
    while f"{base} {number}" in names:
        number += 1
    return f"{base} {number}"


def progress_text(kind: str, count: int, least: int, most: int | None) -> str:
    """DrawSessionActionBar's line for a control measure."""
    name = (library.catalog().get(kind) or {}).get("name") or kind
    if count == 0:
        return f"{name} · Click to start"
    goal = most if most is not None else least
    if count < goal:
        return f"{name} · {count} of {goal} points"
    return f"{name} · {count} {'point' if count == 1 else 'points'}"


class ControlMeasureDrawTool(QgsMapTool):
    """A control-measure draw session on the QGIS canvas."""

    #: The kind being drawn, or None once the tool stops.
    armedChanged = pyqtSignal(object)

    def __init__(self, canvas: QgsMapCanvas, session: ScenarioSession, map_layers: ScenarioMapLayers) -> None:
        super().__init__(canvas)
        self.session = session
        self.map_layers = map_layers
        self.kind: str | None = None
        self.rule: dict = {}
        # The toolbar's defaults for new measures, for this QGIS session, as in the web app.
        self.defaults = dict(NEW_MEASURE_DEFAULTS)
        # "Keep tool active to add multiple", which the draw button's menu holds.
        self.keep_active: Callable[[], bool] = lambda: False
        self.snapper = None
        self.committed: list[list[float]] = []
        self.rubber: list[float] | None = None
        self._born: dict = {}
        self._options: dict = {}
        self._style: dict = {}
        self._layer_id: str | None = None
        self._last_layer_id: str | None = None
        self._previous_tool: QgsMapTool | None = None
        self._double_click: tuple[float, object] | None = None
        self.setCursor(QCursor(Qt.CursorShape.CrossCursor))

    # -- arming ---------------------------------------------------------------------------

    def start(self, kind: str) -> bool:
        """Arm the tool with a kind; False when the library does not have it or there is
        no control-measure layer to draw into."""
        if self.session.store is None or kind not in library.catalog():
            return False
        layer_id = self.authoring_layer()
        if layer_id is None:
            return False
        QSettings().setValue(_SETTINGS + "last", kind)
        self.kind, self.rule, self._layer_id = kind, library.draw_rule(kind), layer_id
        self._born = narrow_defaults(self.defaults, kind)
        self._options = {**library.default_options(kind), **(self._born.get("options") or {})}
        self._style = control_measures.resolved_style(control_measures.projection_inputs(new_item(kind, self._born)))
        self.committed, self.rubber = [], None
        self.map_layers.clear_control_measure_preview()
        canvas = self.canvas()
        if canvas.mapTool() is not self:
            self._previous_tool = canvas.mapTool()
            canvas.setMapTool(self)
        self._show_progress()
        self.armedChanged.emit(kind)
        return True

    def stop(self) -> None:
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
        self.committed, self.rubber = [], None
        self.map_layers.clear_control_measure_preview()
        if self.kind is not None:
            self.kind = None
            iface.statusBarIface().clearMessage()
            self.armedChanged.emit(None)

    def authoring_layer(self) -> str | None:
        """selectAuthoringLayer for control measures: the active layer when it takes them,
        else the one last drawn into, else the topmost unlocked one; with none, a new
        "Control measures" layer, unless the ones there are all locked."""
        store = self.session.store
        state = store.state

        def usable(layer_id: str | None) -> bool:
            layer = state.layer_stack_map.get(layer_id) if layer_id else None
            return (
                layer is not None
                and layer.get("kind") == "overlay"
                and control_measures.is_control_measure_layer(layer)
                and not layer.get("locked")
            )

        layers = [
            i for i in state.layer_stack if control_measures.is_control_measure_layer(state.layer_stack_map.get(i))
        ]
        chosen = next(
            (each for each in (self.session.active_layer_id, self._last_layer_id, *reversed(layers)) if usable(each)),
            None,
        )
        if chosen is None and layers:
            iface.messageBar().pushMessage(
                "spatial-orbatter", "Unlock or add a control-measure layer to draw.", level=Qgis.Warning
            )
            return None
        if chosen is None:
            chosen = store.add_layer(
                {"name": control_measures.LAYER_NAME, "specialization": control_measures.LAYER_SPECIALIZATION}
            )
        self.session.set_active_layer(chosen)
        self._last_layer_id = chosen
        return chosen

    # -- the rule -----------------------------------------------------------------------------

    def _required(self) -> int:
        """A fixed-length kind's clicks: its rule's, else its point count."""
        least = self.rule.get("minimumUserPoints")
        return least if self.rule.get("hasRule") and least is not None else self.rule.get("min") or 1

    def _trailing(self) -> int:
        return self.rule.get("trailingFixedSlots") or 0

    def _insertion_index(self, count: int) -> int:
        """Where a variable-length kind's next click goes: before its trailing fixed
        points once its spine is formed."""
        least = self.rule.get("minimumUserPoints")
        formed = self.rule.get("hasRule") and least is not None and count >= self._trailing() + least
        return count - self._trailing() if formed else count

    def can_commit(self) -> bool:
        count = len(self.committed)
        if self.rule.get("fixed"):
            return count >= self._required()
        most, least = self.rule.get("max"), self.rule.get("min") or 0
        if most is not None and count > most or count < least:
            return False
        rule_least = self.rule.get("minimumUserPoints")
        return not (self.rule.get("hasRule") and rule_least is not None and count - self._trailing() < rule_least)

    # -- the canvas -----------------------------------------------------------------------

    def _position(self, pos) -> list[float]:
        point = self.toMapCoordinates(pos)
        snapped = self.snapper(point) if self.session.snap and self.snapper is not None else None
        return snapped or self._lon_lat(point)

    def _lon_lat(self, point: QgsPointXY) -> list[float]:
        converted = self._transform(self.canvas().mapSettings().destinationCrs(), WGS84).transform(point)
        return [converted.x(), converted.y()]

    def _pixel(self, lon_lat: list[float]):
        crs = self.canvas().mapSettings().destinationCrs()
        return self.toCanvasCoordinates(self._transform(WGS84, crs).transform(QgsPointXY(lon_lat[0], lon_lat[1])))

    @staticmethod
    def _transform(source, target) -> QgsCoordinateTransform:
        return QgsCoordinateTransform(source, target, QgsProject.instance())

    def canvasMoveEvent(self, event) -> None:
        if self.kind is None or not self.committed:
            return
        position = self._position(event.pos())
        shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        count = len(self.committed)
        index = count if self.rule.get("fixed") else self._insertion_index(count)
        points = list(self.committed)
        points.insert(index, position)
        if shift and self.rule.get("constrains"):
            points = library.constrain(self.kind, points, index)
        self.rubber = points[index] if index < len(points) else position
        self._render()

    def canvasReleaseEvent(self, event) -> None:
        if self.kind is None:
            return
        if self._double_click is not None:
            at, pos = self._double_click
            self._double_click = None
            if time.monotonic() - at < DOUBLE_CLICK_S and _apart(pos, event.pos()) <= FINISH_REACH_PX * 3:
                return
        if event.button() == Qt.MouseButton.RightButton:
            # QGIS's own way to end a line or an area.
            if not self.rule.get("fixed") and self.can_commit():
                self._commit()
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        position = self._position(event.pos())
        if self.rule.get("fixed"):
            self._fixed_click(position, shift)
        else:
            self._variable_click(position, event.pos(), shift)

    def canvasDoubleClickEvent(self, event) -> None:
        if self.kind is not None and not self.rule.get("fixed") and self.can_commit():
            self._double_click = (time.monotonic(), event.pos())
            self._commit()

    def _fixed_click(self, position: list[float], shift: bool) -> None:
        required = self._required()
        count = len(self.committed)
        early = self.rule.get("minimumPreviewPoints") or required
        if (
            self.rule.get("finishOnLastPointRepeat")
            and early <= count < required
            and library.round_points([position]) == library.round_points([self.committed[-1]])
        ):
            self._commit()
            return
        self.committed.append(position)
        if shift and self.rule.get("constrains"):
            self.committed = library.constrain(self.kind, self.committed, count)
        self.rubber = None
        if len(self.committed) >= required:
            self._commit()
            return
        self._render()
        self._show_progress()

    def _variable_click(self, position: list[float], pos, shift: bool) -> None:
        [point] = library.round_points([position])
        last_spine = len(self.committed) - 1 - self._trailing()
        finish = [last_spine, 0] if self.rule.get("closedRing") and last_spine > 0 else [last_spine]
        for index, placed in enumerate(self.committed):
            if placed[:2] == point[:2]:
                if index in finish and self.can_commit():
                    self._commit()
                return
        if last_spine >= 0 and self.can_commit():
            for index in finish:
                if _apart(self._pixel(self.committed[index]), pos) <= FINISH_REACH_PX:
                    self._commit()
                    return
        most = self.rule.get("max")
        if most is not None and len(self.committed) >= most:
            return
        index = self._insertion_index(len(self.committed))
        self.committed.insert(index, point)
        if self.rule.get("hasRule"):
            points = self.committed
            if shift and self.rule.get("constrains"):
                points = library.constrain(self.kind, points, index)
            self.committed = library.derive(self.kind, points)
        self.committed = library.round_points(self.committed)
        self.rubber = None
        self._render()
        self._show_progress()

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if self.kind is None:
            event.ignore()
        elif key == Qt.Key.Key_Escape:
            event.accept()
            self.stop()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            event.accept()
            if not self.committed:
                self.stop()
            elif self.can_commit():
                self._commit(explicit=True)
        elif key == Qt.Key.Key_Z and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            # A draw has no history, and scenario undo would undo what came before it.
            event.accept()
        else:
            event.ignore()

    # -- the preview and the commit --------------------------------------------------------

    def _render(self) -> None:
        kind = self.kind
        extra = [self.rubber] if self.rubber is not None else []
        if self.rule.get("fixed"):
            raw = [*self.committed, *extra]
            threshold = self.rule.get("minimumPreviewPoints") or self._required()
            points = library.derive(kind, raw) if self.rule.get("hasRule") and len(raw) >= threshold else raw
            guide_points, trailing = library.guide_points(kind, raw) if raw else [], 0
        else:
            raw = list(self.committed)
            if extra:
                raw.insert(self._insertion_index(len(raw)), extra[0])
            points = library.derive(kind, raw) if self.rule.get("hasRule") and raw else raw
            guide_points, trailing = points, self._trailing()
        render = None
        if points:
            resolution = ZOOM0_METRES_PER_PIXEL / 2 ** map_zoom(self.canvas())
            measure = {
                "id": "__td_preview__",
                "kind": kind,
                "controlPoints": points,
                "options": self._options,
                "style": self._style,
            }
            render = library.render(measure, ground_metres_per_pixel(points, resolution), "throw")
        guide = (
            guide_lines(guide_points, self.rule.get("geometry") == "area", trailing) if self.rule.get("guide") else []
        )
        self.map_layers.preview_control_measure(render, points if render is None else [], guide)

    def _commit(self, explicit: bool = False) -> None:
        """The measure into its layer, picked; drawing goes on after a click when adding
        several, and stops after Enter."""
        kind, store = self.kind, self.session.store
        resolution = ZOOM0_METRES_PER_PIXEL / 2 ** map_zoom(self.canvas())
        snapshot = library.commit_measure(kind, self.committed, bool(self.rule.get("fixed")), self._options, resolution)
        self.committed, self.rubber = [], None
        self.map_layers.clear_control_measure_preview()
        layer_id = self._layer_id if self._layer_id in store.state.layer_stack_map else self.authoring_layer()
        added = None
        if snapshot is not None and layer_id is not None:
            item = new_item(kind, self._born)
            item.update(id=new_id(), controlPoints=snapshot["controlPoints"], options=snapshot["options"])
            item["name"] = next_name(store.state, layer_id, kind)
            added = store.add_feature(item, layer_id)
        if added:
            self.session.select_feature(added)
        if added and self.keep_active() and not explicit:
            self.start(kind)
            return
        self.stop()
        if added:
            # As in the web app, a measure just drawn opens for its shape to be edited.
            self.session.edit_control_measure(added)

    def _show_progress(self) -> None:
        if self.kind is None:
            return
        if self.rule.get("fixed"):
            least = most = self._required()
        else:
            least, most = self.rule.get("min") or 1, self.rule.get("max")
        text = progress_text(self.kind, len(self.committed), least, most)
        iface.statusBarIface().showMessage(f"{text}   (Enter to finish, Esc to stop)")

    def dispose(self) -> None:
        self.stop()


def _apart(first, second) -> float:
    return math.hypot(first.x() - second.x(), first.y() - second.y())


def guide_lines(points: list, area: bool, trailing: int) -> list:
    """buildGuideFeatures: a line through the clicks, and for an area the closing one."""
    spine = points[: len(points) - trailing] if trailing > 0 else points
    lines = [spine] if len(spine) >= 2 else []
    closed = len(spine) >= 2 and spine[0][:2] == spine[-1][:2]
    if area and len(spine) >= 3 and not closed:
        lines.append([spine[-1], spine[0]])
    return lines
