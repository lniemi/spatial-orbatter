"""The editor's map tool: ORBAT Mapper's select, move and rotate interactions on the canvas.

One QgsMapTool with three modes, like the Select, Move and Rotate buttons of ORBAT
Mapper's map toolbar. In every mode a click on a unit selects it (Shift or Ctrl toggles),
a click on empty map clears the selection, dragging empty map pans and Ctrl+drag selects
the units in a box. Move drags units to new positions at the current scenario time and
Rotate turns their symbols. Both leave locked units alone, and Move also needs position
recording on, as in ORBAT Mapper.

While the selected units' tracks show, clicks on a track come first: a click picks a
waypoint (Delete deletes the picked ones), Alt+click deletes one, and Ctrl+click on the map
adds a waypoint to every selected unit, timed by the unit's speed from its last position.
With "Edit track" on, waypoints and via points can be dragged, dragging a leg or its
midpoint handle inserts a via point there, and Alt+click removes a via point. A press on a
leg that is not dragged inserts nothing, where the web app already adds the via point.

A click on no unit picks a scenario feature (map_layers.features_at). With the draw
toolbar's Edit on, the picked features' handles can be dragged: a vertex moves, a midpoint
becomes a new vertex, a rectangle's corner resizes it. With Translate on, dragging moves
the picked features whole. Either change is one undo step, or with "Record feature
geometry" on a change from the current time on.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
)
from qgis.gui import QgsMapTool, QgsRubberBand, QgsVertexMarker
from qgis.PyQt.QtCore import QPoint, Qt, QTimer, pyqtSignal
from qgis.PyQt.QtGui import QColor, QCursor
from qgis.PyQt.QtWidgets import QActionGroup, QApplication, QMenu, QToolTip

from plugin.core.settings import SpatialOrbatterSettings as Settings
from plugin.editor import basemap, feature_editing, track_layers
from plugin.editor.display_settings import COORDINATE_FORMATS, format_position
from plugin.editor.time_dialog import ask_time
from plugin.scenario.measurements import UNITS
from plugin.utils.qt_events import event_global_pos

if TYPE_CHECKING:
    from plugin.editor.map_layers import ScenarioMapLayers
    from plugin.editor.session import ScenarioSession

WGS84 = QgsCoordinateReferenceSystem("EPSG:4326")


#: MlMapLogic's HOVER_HIT_TOLERANCE_PX: how near a feature the cursor turns to a hand.
FEATURE_HOVER_PX = 6


def feature_tooltip_name(item: dict, language: str | None = None) -> str:
    """getGeometryLayerItemTooltipName: the name a hovered feature shows. With a language
    code such as "en", its ``name:en`` tag wins when it has one; else its own name."""
    code = (language or "").strip().lower()
    localized = (item.get("userData") or {}).get(f"name:{code}") if code else None
    if isinstance(localized, str) and localized.strip():
        return localized.strip()
    return (item.get("name") or "").strip()


class UnitMapTool(QgsMapTool):
    #: The mode changed ("select", "move" or "rotate"), for the toolbar buttons.
    modeChanged = pyqtSignal(str)
    #: ``t`` was pressed: ORBAT Mapper opens its time dialog.
    timeDialogRequested = pyqtSignal()

    def __init__(self, canvas, session: ScenarioSession, map_layers: ScenarioMapLayers) -> None:
        super().__init__(canvas)
        self.session = session
        self.map_layers = map_layers
        self.mode = "select"
        # Set by the editor; the map's play and speed keys drive it.
        self.playback = None
        # (screen position, map point, units under the cursor, keyboard modifiers, and the
        # track's waypoints and via points under it)
        self._press: tuple | None = None
        self._drag: dict | None = None
        # A dragged waypoint or via point, under the cursor until it is dropped.
        self._marker: QgsVertexMarker | None = None
        self._box = QgsRubberBand(canvas)
        # The feature tooltip waits 150 ms, as the web app's does.
        self._feature_tip = QTimer(self)
        self._feature_tip.setSingleShot(True)
        self._feature_tip.setInterval(150)
        self._feature_tip.timeout.connect(self._show_feature_tip)
        self._feature_tip_at: tuple = (QPoint(), "")
        self._box.setColor(QColor(20, 71, 230, 40))
        self._box.setStrokeColor(QColor("#1447e6"))
        self._box.setWidth(1)

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        self.modeChanged.emit(mode)

    def deactivate(self) -> None:
        self._box.reset()
        self._press = None
        self._drag = None
        self._hide_marker()
        self.map_layers.clear_feature_preview()
        self.map_layers.clear_track_preview()
        super().deactivate()

    # -- coordinates ----------------------------------------------------------------------

    def _canvas_crs(self) -> QgsCoordinateReferenceSystem:
        return self.canvas().mapSettings().destinationCrs()

    def _to_canvas(self, lon_lat: list[float]) -> QgsPointXY:
        transform = QgsCoordinateTransform(WGS84, self._canvas_crs(), QgsProject.instance())
        return transform.transform(QgsPointXY(lon_lat[0], lon_lat[1]))

    def _to_lon_lat(self, point: QgsPointXY) -> list[float]:
        transform = QgsCoordinateTransform(self._canvas_crs(), WGS84, QgsProject.instance())
        result = transform.transform(point)
        return [result.x(), result.y()]

    # -- mouse -----------------------------------------------------------------------------

    def canvasPressEvent(self, event) -> None:
        if not self.session.is_open:
            return
        if event.button() == Qt.MouseButton.RightButton:
            self._context_menu(event)
            return
        if event.button() == Qt.MouseButton.LeftButton:
            point = event.mapPoint()
            shown = track_layers.show_unit_track()
            track = {
                "waypoints": self.map_layers.waypoints_at(point) if shown else [],
                "vias": self.map_layers.via_at(point) if shown and self.map_layers.edit_track else [],
                "feature_handle": self.map_layers.feature_handle_at(point),
                # A leg's midpoint handle, else the leg: dragging one inserts a via point.
                "insert": (self.map_layers.midpoint_at(point) or self.map_layers.leg_at(point))
                if shown and self.map_layers.edit_track
                else None,
            }
            self._press = (event.pos(), point, self.map_layers.units_at(point), event.modifiers(), track)
            self._drag = None

    def canvasMoveEvent(self, event) -> None:
        if self._press is None:
            self._hover(event)
            return
        start_pos, start_point, hits, modifiers, track = self._press
        if self._drag is None:
            if (event.pos() - start_pos).manhattanLength() < QApplication.startDragDistance():
                return
            self._drag = self._start_drag(start_pos, hits, modifiers, track)
        kind = self._drag["kind"]
        if kind == "pan":
            self.canvas().panAction(event)
        elif kind == "box":
            self._box.setToGeometry(QgsGeometry.fromRect(QgsRectangle(start_point, event.mapPoint())))
        elif kind == "move":
            self.map_layers.preview_positions(self._moved_positions(self._drag, start_point, event.mapPoint()))
        elif kind == "rotate":
            heading = self._heading(self._drag, event.pos())
            self.map_layers.preview_rotation(dict.fromkeys(self._drag["units"], heading))
        elif kind in ("waypoint", "via", "insert_via"):
            self._show_marker("waypoint" if kind == "waypoint" else "via", event.mapPoint())
            self.map_layers.preview_track(kind, self._drag["handle"], self._to_lon_lat(event.mapPoint()))
        elif kind in ("feature_handle", "translate"):
            self.canvas().setCursor(QCursor(Qt.CursorShape.ClosedHandCursor))
            self.map_layers.preview_feature_edit(
                list(self._feature_edit(self._drag, start_point, event.mapPoint()).values())
            )

    def canvasReleaseEvent(self, event) -> None:
        if self._press is None:
            return
        _start_pos, start_point, hits, modifiers, track = self._press
        drag, self._press, self._drag = self._drag, None, None
        if drag is None:
            if not self._track_click(track, modifiers, start_point):
                self._click(hits, modifiers, start_point)
        elif drag["kind"] in ("waypoint", "via", "insert_via"):
            self._hide_marker()
            self.map_layers.clear_track_preview()
            self._drop_handle(drag, self._to_lon_lat(event.mapPoint()))
        elif drag["kind"] in ("feature_handle", "translate"):
            self.map_layers.clear_feature_preview()
            self._commit_feature_edit(self._feature_edit(drag, start_point, event.mapPoint()))
        elif drag["kind"] == "pan":
            self.canvas().panActionEnd(event.pos())
        elif drag["kind"] == "box":
            self._box.reset()
            self.session.select_units(self.map_layers.units_in(QgsRectangle(start_point, event.mapPoint())))
        elif drag["kind"] == "move":
            store = self.session.store
            with store.transaction("Move units"):
                for unit_id, location in self._moved_positions(drag, start_point, event.mapPoint()).items():
                    store.add_unit_position(unit_id, location)
        elif drag["kind"] == "rotate":
            heading = self._heading(drag, event.pos())
            store = self.session.store
            with store.transaction("Rotate units"):
                for unit_id in drag["units"]:
                    store.add_unit_state_entry(
                        unit_id, {"t": store.state.current_time, "symbolRotation": heading}, merge=True
                    )

    def _click(self, hits: list[str], modifiers, point: QgsPointXY) -> None:
        toggle = bool(modifiers & (Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.ControlModifier))
        if hits:
            self.session.select_unit(hits[0], toggle=toggle)
            return
        if self.mode == "move":
            # ORBAT Mapper's Move mode is about units: a click beside them keeps the
            # selection and picks no feature.
            return
        # Units come first, then control measures, then the scenario's plain features, as
        # ORBAT Mapper's clicks go. A click on the one picked control measure edits it.
        measures = self.map_layers.control_measures_at(point)
        if measures and not toggle and self.session.selected_feature_ids == [measures[0]]:
            self.session.edit_control_measure(measures[0])
            return
        features = measures or self.map_layers.features_at(point)
        if features:
            self.session.select_feature(features[0], toggle=toggle)
        elif not toggle:
            self.session.clear_selection()

    def pick_at(self, point: QgsPointXY, modifiers) -> None:
        """What a plain click at ``point`` picks, for a tool that hands a click on."""
        self._click(self.map_layers.units_at(point), modifiers, point)

    def _track_click(self, track: dict, modifiers, point: QgsPointXY) -> bool:
        """ORBAT Mapper's track clicks, which come before selection. True when the click
        was one."""
        if not track_layers.show_unit_track():
            return False
        store = self.session.store
        shift = bool(modifiers & Qt.KeyboardModifier.ShiftModifier)
        alt = bool(modifiers & Qt.KeyboardModifier.AltModifier) and not shift
        ctrl = bool(modifiers & Qt.KeyboardModifier.ControlModifier) and not (shift or alt)
        if track["waypoints"]:
            unit_id, entry_id, index, _lon, _lat = track["waypoints"][0]
            if alt:
                # The initial position is the unit's own location, not a timeline entry.
                if index >= 0 and not store.is_unit_locked(unit_id):
                    store.delete_unit_state_entry(unit_id, index)
            elif entry_id:
                self.session.toggle_waypoint(entry_id)
            return True
        # Via points are only found with "Edit track" on.
        if alt and track["vias"]:
            unit_id, index, via_index, _lon, _lat = track["vias"][0]
            if not store.is_unit_locked(unit_id):
                store.update_unit_state_via(unit_id, "remove", index, via_index)
            return True
        if ctrl and self.session.selected_unit_ids:
            self._add_waypoints(self._to_lon_lat(point))
            return True
        # A click on a leg keeps the unit and its track; only a drag inserts a via point.
        return track.get("insert") is not None

    def _add_waypoints(self, location: list[float]) -> None:
        """A waypoint at ``location`` for every selected unit, reached from the unit's last
        timed position at its speed, or at the current time without one (handleCtrlClick)."""
        store = self.session.store
        with store.transaction("Add waypoint"):
            for unit_id in self.session.selected_unit_ids:
                if store.is_unit_locked(unit_id):
                    continue
                unit = store.state.unit_map[unit_id]
                located = [entry for entry in unit.get("state") or [] if entry.get("location")]
                at_time = None
                if located:
                    metres = track_layers.distance_m(located[-1]["location"], location)
                    at_time = round(located[-1]["t"] + metres / track_layers.unit_speed_mps(unit) * 1000)
                store.add_unit_position(unit_id, location, at_time)

    def _delete_waypoints(self) -> None:
        """ORBAT Mapper's Delete with waypoints picked: those entries leave the selected
        units."""
        store = self.session.store
        picked = self.session.selected_waypoints
        with store.transaction("Delete waypoints"):
            for unit_id in self.session.selected_unit_ids:
                if store.is_unit_locked(unit_id):
                    continue
                for entry in list(store.state.unit_map[unit_id].get("state") or []):
                    if entry.get("id") in picked:
                        store.delete_unit_state_entry_by_id(unit_id, entry["id"])
        self.session.clear_waypoints()

    def _start_drag(self, start_pos, hits: list[str], modifiers, track: dict) -> dict:
        keys = Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
        # The draw toolbar's edit handles come first, then Translate, which drags the
        # picked features from anywhere, as the web app's modify and translate do.
        if track.get("feature_handle") is not None:
            return {"kind": "feature_handle", "handle": track["feature_handle"]}
        movable = self.map_layers.editable_feature_ids() if self.map_layers.translate_features else []
        if movable and not modifiers & keys:
            return {"kind": "translate", "features": movable}
        if self.map_layers.edit_track and not modifiers & keys:
            # A waypoint drawn over a via point wins, as in ORBAT Mapper.
            for kind, handles in (("waypoint", track["waypoints"]), ("via", track["vias"])):
                if handles and not self.session.store.is_unit_locked(handles[0][0]):
                    return {"kind": kind, "handle": handles[0]}
            insert = track.get("insert")
            if insert is not None and not self.session.store.is_unit_locked(insert[0]):
                return {"kind": "insert_via", "handle": insert}
        if modifiers & Qt.KeyboardModifier.ControlModifier:
            return {"kind": "box"}
        if hits and self.mode in ("move", "rotate") and (self.mode == "rotate" or self.session.record_position):
            # The unit under the cursor brings the rest of the selection along, as in
            # ORBAT Mapper; locked units stay where they are.
            group = self.session.selected_unit_ids if hits[0] in self.session.selected_unit_ids else [hits[0]]
            store = self.session.store
            units = [unit_id for unit_id in group if not store.is_unit_locked(unit_id)]
            if units:
                unit_map = store.state.unit_map
                origins = {unit_id: self._to_canvas(unit_map[unit_id]["_state"]["location"]) for unit_id in units}
                return {"kind": self.mode, "units": units, "origins": origins, "anchor": hits[0]}
        return {"kind": "pan"}

    def _feature_edit(self, drag: dict, start_point: QgsPointXY, point: QgsPointXY) -> dict[str, dict]:
        """getDragUpdates: each feature the drag changes, with its new geometry."""
        items = self.session.store.state.layer_item_map
        position = self._to_lon_lat(point)
        if drag["kind"] == "translate":
            start = self._to_lon_lat(start_point)
            return {
                feature_id: feature_editing.translated(feature_editing.shape(items[feature_id]), start, position)
                for feature_id in drag["features"]
                if feature_id in items
            }
        handle = drag["handle"]
        item = items.get(handle["feature"])
        if item is not None and self.session.snap:
            # getDragEventPosition: a dragged vertex snaps, though not to its own feature.
            snapped = self.map_layers.snap_point(point, frozenset((item["id"],)))
            position = snapped or position
        return {} if item is None else {item["id"]: feature_editing.dragged(item, handle, position)}

    def _commit_feature_edit(self, updates: dict[str, dict]) -> None:
        """The new shapes as one undo step; with "Record feature geometry" on, as changes
        from the current time on (updateScenarioFeatureGeometry)."""
        if not updates:
            return
        store = self.session.store
        with store.transaction("Edit features"):
            for feature_id, geometry in updates.items():
                if (store.state.layer_item_map.get(feature_id) or {}).get("kind") == "pointSymbol":
                    # A point symbol keeps its place in ``position``; its drag is not
                    # recorded as a timed change here.
                    store.update_feature(
                        feature_id, {"position": [round(value, 6) for value in geometry["coordinates"][:2]]}
                    )
                elif self.session.record_geometry:
                    store.add_feature_state_geometry(feature_id, geometry)
                else:
                    store.update_feature(feature_id, {"geometry": geometry})

    def _show_marker(self, kind: str, point: QgsPointXY) -> None:
        if self._marker is None:
            self._marker = QgsVertexMarker(self.canvas())
            self._marker.setIconType(QgsVertexMarker.ICON_CIRCLE)
        fill, stroke, size, stroke_width, _order = (
            track_layers.WAYPOINT_STYLE if kind == "waypoint" else track_layers.VIA_STYLE
        )
        self._marker.setFillColor(QColor(*(int(part) for part in fill.split(","))))
        self._marker.setColor(QColor(*(int(part) for part in stroke.split(","))))
        self._marker.setIconSize(round(size))
        self._marker.setPenWidth(round(stroke_width))
        self._marker.setCenter(point)

    def _hide_marker(self) -> None:
        if self._marker is not None:
            self.canvas().scene().removeItem(self._marker)
            self._marker = None

    def _drop_handle(self, drag: dict, location: list[float]) -> None:
        """A dragged waypoint or via point dropped at ``location``, or a via point inserted
        there. The initial position is the unit's own location; every other waypoint is a
        timeline entry's."""
        store = self.session.store
        if drag["kind"] == "insert_via":
            unit_id, index, via_index, _leg, _segment = drag["handle"]
            store.update_unit_state_via(unit_id, "add", index, via_index, location)
            return
        if drag["kind"] == "via":
            unit_id, index, via_index, _lon, _lat = drag["handle"]
            store.update_unit_state_via(unit_id, "modify", index, via_index, location)
            return
        unit_id, _entry_id, index, _lon, _lat = drag["handle"]
        if index < 0:
            store.update_unit(unit_id, {"location": location})
        else:
            store.update_unit_state_entry(unit_id, index, {"location": location})

    def _moved_positions(self, drag: dict, start: QgsPointXY, end: QgsPointXY) -> dict[str, list[float]]:
        dx, dy = end.x() - start.x(), end.y() - start.y()
        return {
            unit_id: self._to_lon_lat(QgsPointXY(origin.x() + dx, origin.y() + dy))
            for unit_id, origin in drag["origins"].items()
        }

    def _heading(self, drag: dict, pos) -> int:
        """Whole degrees clockwise from screen up, from the grabbed unit to ``pos``."""
        anchor = drag["anchor"]
        center = self.toCanvasCoordinates(drag["origins"].get(anchor) or next(iter(drag["origins"].values())))
        return round(math.degrees(math.atan2(pos.x() - center.x(), center.y() - pos.y()))) % 360

    def _hover(self, event) -> None:
        if self.map_layers.feature_handle_at(event.mapPoint()) is not None:
            # A hand, as over the web app's edit handles.
            self.canvas().setCursor(QCursor(Qt.CursorShape.OpenHandCursor))
            QToolTip.hideText()
            return
        hits = self.map_layers.units_at(event.mapPoint())
        on_track = track_layers.show_unit_track() and bool(self.map_layers.waypoints_at(event.mapPoint()))
        # A feature a click would pick shows the hand too, within ORBAT Mapper's hover reach.
        on_feature = (
            not (hits or on_track)
            and self.mode != "move"
            and bool(
                self.map_layers.control_measures_at(event.mapPoint())
                or self.map_layers.features_at(event.mapPoint(), FEATURE_HOVER_PX)
            )
        )
        pointing = bool(hits) or on_track or on_feature
        self.canvas().setCursor(QCursor(Qt.CursorShape.PointingHandCursor if pointing else Qt.CursorShape.ArrowCursor))
        if hits:
            self._feature_tip.stop()
            names = [self.session.store.state.unit_map[u].get("name") or "" for u in hits[:5]]
            QToolTip.showText(event_global_pos(event), "\n".join(names), self.canvas())
        elif on_feature and Settings.get_setting(Settings.SHOW_FEATURE_TOOLTIP):
            # MapHoverFeatureTooltip: the first named feature under the pointer, after 150 ms.
            items = self.session.store.state.layer_item_map
            ids = self.map_layers.control_measures_at(event.mapPoint()) + self.map_layers.features_at(
                event.mapPoint(), FEATURE_HOVER_PX
            )
            language = Settings.get_setting(Settings.FEATURE_TOOLTIP_LANGUAGE)
            name = next(filter(None, (feature_tooltip_name(items.get(each) or {}, language) for each in ids)), "")
            if name:
                self._feature_tip_at = (event_global_pos(event), name)
                self._feature_tip.start()
            else:
                self._feature_tip.stop()
                QToolTip.hideText()
        else:
            self._feature_tip.stop()
            QToolTip.hideText()

    def _show_feature_tip(self) -> None:
        position, name = self._feature_tip_at
        QToolTip.showText(position + QPoint(12, 12), name, self.canvas())

    # -- context menu ------------------------------------------------------------------------

    def _context_menu(self, event) -> None:
        store = self.session.store
        lon, lat = self._to_lon_lat(event.mapPoint())
        text = format_position([lon, lat], Settings.get_setting(Settings.COORDINATE_FORMAT)) or f"{lat:.5f}, {lon:.5f}"
        menu = QMenu(self.canvas())
        menu.addAction(text, lambda: QApplication.clipboard().setText(text))
        menu.addSeparator()
        self._track_point_menu(menu, event.mapPoint())
        hits = self.map_layers.units_at(event.mapPoint())
        if hits:
            units_menu = menu.addMenu(f"Units ({len(hits)})")
            for unit_id in hits:
                name = store.state.unit_map[unit_id].get("name") or unit_id
                units_menu.addAction(name, lambda u=unit_id: self.session.select_unit(u))
        parent_id = self._add_parent()
        add_menu = menu.addMenu("Add")
        add_unit = add_menu.addAction("Unit", lambda: self._add_unit(parent_id, [lon, lat]))
        add_unit.setEnabled(bool(parent_id) and self.session.record_position)
        self._base_map_menu(menu)
        self._map_settings_menu(menu)
        menu.exec(event_global_pos(event))

    def _track_point_menu(self, menu: QMenu, point) -> None:
        """MaplibreContextMenu's conversions for the drawn waypoint or via point clicked."""
        store = self.session.store
        if not track_layers.show_unit_track():
            return
        waypoint = next((each for each in self.map_layers.waypoints_at(point) if each[2] >= 0), None)
        via = next(iter(self.map_layers.via_at(point)), None) if self.map_layers.edit_track else None
        # A hold at a waypoint is the departure time of the leg that sets off from it; the
        # initial location (index -1) is a waypoint for this too.
        held_at = next(iter(self.map_layers.waypoints_at(point)), None)
        if held_at is not None:
            unit_id, index = held_at[0], held_at[2]
            leg = store.leg_after_waypoint(unit_id, index)
            hold = menu.addAction("Hold here until…", lambda: self._hold_until(unit_id, leg))
            hold.setEnabled(leg is not None and not store.is_unit_locked(unit_id))
            if leg is not None and leg[1]["departure"] is not None:
                menu.addAction("Clear hold", lambda: store.set_leg_departure_time(unit_id, leg[0], None))
        if waypoint is not None:
            unit_id, _entry_id, index = waypoint[0], waypoint[1], waypoint[2]
            action = menu.addAction(
                "Convert waypoint to via point", lambda: store.convert_waypoint_to_via_point(unit_id, index)
            )
            action.setEnabled(store.can_convert_waypoint_to_via_point(unit_id, index))
            menu.addSeparator()
        elif via is not None:
            unit_id, index, via_index = via[0], via[1], via[2]
            action = menu.addAction(
                "Convert via point to waypoint", lambda: store.convert_via_point_to_waypoint(unit_id, index, via_index)
            )
            action.setEnabled(store.can_convert_via_point_to_waypoint(unit_id, index, via_index))
            menu.addSeparator()

    def _hold_until(self, unit_id: str, leg: tuple | None) -> None:
        """The waypoint menu's "Hold here until…": the unit stays at the waypoint until the
        time picked, then still reaches the next waypoint on time."""
        if leg is None:
            return
        index, window = leg
        start = window["departure"] if window["departure"] is not None else window["earliest"]
        chosen = ask_time(
            self.canvas(), self.session, "Hold here until", start if start is not None else window["arrival"]
        )
        if chosen is not None:
            self.session.store.set_leg_departure_time(unit_id, index, chosen)

    def _base_map_menu(self, menu: QMenu) -> None:
        """ORBAT Mapper's "Map base layer": its MapLibre base maps, the one shown checked."""
        base_menu = menu.addMenu("Map base layer")
        group = QActionGroup(base_menu)
        current = self.map_layers.base_map_id()
        for base_map_id, title in basemap.CHOICES:
            action = base_menu.addAction(title, lambda _checked=False, b=base_map_id: self.map_layers.set_base_map(b))
            action.setCheckable(True)
            action.setChecked(base_map_id == current)
            group.addAction(action)

    def _map_settings_menu(self, menu: QMenu) -> None:
        """ORBAT Mapper's "Map settings": the coordinate format and measurement unit,
        the pointer location, feature tooltip and day/night terminator, unit labels below
        the icons and their wrapping (the scale line is QGIS's own)."""
        settings = getattr(self, "display_settings", None)
        if settings is None:
            return
        sub = menu.addMenu("Map settings")
        for title, choices, key in (
            (
                "Coordinate format",
                [(value, name) for value, name, _description in COORDINATE_FORMATS],
                Settings.COORDINATE_FORMAT,
            ),
            ("Measurement units", list(UNITS), Settings.MEASUREMENT_UNIT),
        ):
            choice_menu = sub.addMenu(title)
            group = QActionGroup(choice_menu)
            current = Settings.get_setting(key)
            for value, name in choices:
                action = choice_menu.addAction(name, lambda _checked=False, k=key, v=value: settings.set(k, v))
                action.setCheckable(True)
                action.setChecked(value == current)
                group.addAction(action)
        toggles = [
            ("Pointer location", Settings.SHOW_POINTER_LOCATION),
            ("Feature tooltip", Settings.SHOW_FEATURE_TOOLTIP),
            ("Day/night terminator", Settings.SHOW_DAY_NIGHT_TERMINATOR),
            (None, None),
            ("Unit labels below icons", Settings.MAP_UNIT_LABEL_BELOW),
        ]
        if Settings.get_setting(Settings.MAP_UNIT_LABEL_BELOW):
            toggles.append(("Wrap long unit labels", Settings.MAP_WRAP_UNIT_LABELS))
        for text, key in toggles:
            if text is None:
                sub.addSeparator()
                continue
            action = sub.addAction(text, lambda checked, k=key: settings.set(k, checked))
            action.setCheckable(True)
            action.setChecked(bool(Settings.get_setting(key)))

    def _add_parent(self) -> str:
        """Where a unit added on the map goes: the active unit, group or side, else the first
        group (or the side itself) of the first side."""
        store = self.session.store
        if store.entity(self.session.active_parent_id):
            return self.session.active_parent_id
        for side_id in store.state.sides:
            groups = store.state.side_map[side_id]["groups"]
            return groups[0] if groups else side_id
        return ""

    def _add_unit(self, parent_id: str, location: list[float]) -> None:
        """ORBAT Mapper's "Add unit here": a subordinate of the parent named by its number
        among the parent's children, placed at ``location`` at the current time."""
        store = self.session.store
        parent = store.entity(parent_id)
        if parent is None or (parent_id in store.state.unit_map and store.is_unit_locked(parent_id)):
            return
        with store.transaction("Add unit"):
            unit_id = store.create_subordinate_unit(parent_id, {"name": str(len(parent["_baseSubUnits"]) + 1)})
            store.add_unit_position(unit_id, location)
        self.session.select_unit(unit_id)

    # -- keys ------------------------------------------------------------------------------------

    def keyPressEvent(self, event) -> None:
        """Delete and Escape; the other keys are the editor's shortcuts (shortcuts.py)."""
        store = self.session.store
        if store is None:
            event.ignore()
            return
        key = event.key()
        selected = list(self.session.selected_unit_ids)
        if key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and self.session.selected_waypoints:
            self._delete_waypoints()
        elif key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and selected:
            # ORBAT Mapper's Delete: a unit with a timeline loses the timeline, one without is deleted.
            with store.transaction("Delete"):
                for unit_id in selected:
                    if store.is_unit_locked(unit_id):
                        continue
                    if store.state.unit_map[unit_id].get("state"):
                        store.clear_unit_state(unit_id)
                    else:
                        store.delete_unit(unit_id)
        elif key == Qt.Key.Key_Escape:
            self.session.clear_selection()
        else:
            event.ignore()
            return
        event.accept()
