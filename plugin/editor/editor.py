"""ORBAT Mapper's scenario editor assembled in QGIS: the session, its map layers, the
ORBAT, details and timeline docks, and the ORBAT Mapper toolbar."""

from __future__ import annotations

import json

from qgis.core import Qgis, QgsApplication, QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsProject
from qgis.gui import QgsMapToolEmitPoint
from qgis.PyQt.QtCore import QDateTime, QMimeData, QObject, QPoint, QSignalBlocker, Qt, QTimer
from qgis.PyQt.QtWidgets import (
    QAction,
    QActionGroup,
    QApplication,
    QDialog,
    QDockWidget,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QSlider,
    QToolButton,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from plugin.core.settings import SpatialOrbatterSettings as Settings
from plugin.editor import control_measure_library, track_layers
from plugin.editor.control_measure_defaults import ControlMeasureDefaults
from plugin.editor.control_measure_draw import ControlMeasureDrawTool, last_kind, pinned_kinds, reset_pinned
from plugin.editor.control_measure_edit import ControlMeasureEditTool
from plugin.editor.control_measure_layers import ZOOM0_METRES_PER_PIXEL
from plugin.editor.control_measure_picker import ControlMeasurePickerDialog, kind_icon
from plugin.editor.crypto_dialogs import EncryptDialog, decrypt_interactively
from plugin.editor.day_night import DayNightItem
from plugin.editor.details_panel import DetailsDock
from plugin.editor.display_settings import DisplaySettings, PointerLocation, SettingsDialog
from plugin.editor.draw_tool import DRAW_TYPES, FeatureDrawTool
from plugin.editor.export_dialog import ExportDialog
from plugin.editor.font_lock import RefreshHold, RenderProgressText
from plugin.editor.import_dialog import ImportDialog
from plugin.editor.map_layers import ScenarioMapLayers, map_zoom
from plugin.editor.map_tools import UnitMapTool
from plugin.editor.measure_tool import MeasureTool
from plugin.editor.new_scenario_dialog import NewScenarioDialog
from plugin.editor.orbat_panel import OrbatDock
from plugin.editor.playback import MAX_EXPONENT, MIN_EXPONENT, Playback
from plugin.editor.reference_grid import GridSettings, ReferenceGridItem, ReferenceGridPopover
from plugin.editor.search_palette import SearchPalette
from plugin.editor.session import ScenarioSession
from plugin.editor.shortcuts import EditorShortcuts, ShortcutsDialog
from plugin.editor.symbol_picker import get_modal_sidc
from plugin.editor.time_dialog import ask_time
from plugin.editor.timeline_panel import TimelineDock
from plugin.extensions import registry as extensions
from plugin.interop.orbat_scenario import ScenarioError
from plugin.scenario import clipboard, control_measures, crypto, imports
from plugin.scenario.control_measures import is_control_measure, is_control_measure_layer

FILE_FILTER = "ORBAT Mapper scenario (*.json);;All files (*)"


#: What the point symbol picker opens on: a friendly action point, symbol set 25.
POINT_SYMBOL_START = "10032500001301000000"


#: Recovery drafts left untouched this many days are deleted when the editor starts.
LEFT_DRAFT_DAYS = 30


class ScenarioEditor(QObject):
    def __init__(self, iface) -> None:
        super().__init__(iface.mainWindow())
        self.iface = iface
        window = iface.mainWindow()
        self.session = ScenarioSession(self)
        self.map_layers = ScenarioMapLayers(self.session, iface, self)
        self.orbat_dock = OrbatDock(self.session, window)
        self.details_dock = DetailsDock(self.session, window)
        self.timeline_dock = TimelineDock(self.session, window)
        self.orbat_dock.tree.zoomRequested.connect(self.map_layers.zoom_to_units)
        self.orbat_dock.tree.panRequested.connect(self.map_layers.pan_to_units)
        self.orbat_dock.tree.editRequested.connect(self.details_dock.edit)
        self.details_dock.zoomRequested.connect(self.map_layers.zoom_to_units)
        self.details_dock.panRequested.connect(self.map_layers.pan_to_units)
        self.details_dock.featureZoomRequested.connect(self.map_layers.zoom_to_features)
        self.details_dock.pointSymbolMoveRequested.connect(self.move_point_symbol)
        self.timeline_dock.changes.unitZoomRequested.connect(self.map_layers.zoom_to_units)
        self.timeline_dock.changes.featureZoomRequested.connect(self.map_layers.zoom_to_features)
        self.orbat_dock.layers.zoomRequested.connect(self.map_layers.zoom_to_features)
        self.orbat_dock.layers.panRequested.connect(self.map_layers.pan_to_features)
        self.orbat_dock.layers.mapLayerZoomRequested.connect(self.map_layers.zoom_to_reference_layer)
        self._docks_added = False
        self.map_tool = UnitMapTool(iface.mapCanvas(), self.session, self.map_layers)
        self.playback = Playback(self.session, self)
        self.map_tool.playback = self.playback
        self.render_progress = RenderProgressText(iface, self.session)
        self.session.refresh_hold = RefreshHold(iface.mapCanvas(), self.session)

        self.toolbar = iface.addToolBar("ORBAT Mapper")
        self.toolbar.setObjectName("SpatialOrbatterScenarioToolbar")
        self.shortcuts = EditorShortcuts(self)
        #: The recovery offers on the message bar, by scenario id.
        self._draft_offers: dict[tuple, QWidget] = {}
        self.session.draftFound.connect(self._offer_draft)
        QgsApplication.instance().aboutToQuit.connect(self.session.flush_draft)
        self.search_palette: SearchPalette | None = None
        self.actions: dict[str, QAction] = {}
        self._action("new", "New scenario", "/mActionFileNew.svg", self.new_scenario)
        self._action("open", "Open scenario…", "/mActionFileOpen.svg", self.open_file_dialog)
        self._action("save", "Save scenario", "/mActionFileSave.svg", self.save)
        self._action("save_as", "Save scenario as…", "/mActionFileSaveAs.svg", self.save_as)
        self._action("export", "Export scenario…", "/mActionSharingExport.svg", self.export_dialog)
        self._action("export_encrypted", "Download encrypted scenario…", "/locked.svg", self.export_encrypted)
        self._action("import", "Import data…", "/mActionSharingImport.svg", self.import_dialog)
        self._add_scenario_menu()
        self.toolbar.addSeparator()
        self._action("undo", "Undo", "/mActionUndo.svg", lambda: self.session.store.undo())
        self._action("redo", "Redo", "/mActionRedo.svg", lambda: self.session.store.redo())
        self.toolbar.addSeparator()
        # ORBAT Mapper's map toolbar modes. All three select and pan; Move and Rotate also
        # drag units.
        for mode, text_label, icon in (
            ("select", "Select unit", "/mActionPan.svg"),
            ("move", "Move unit", "/mActionMoveFeature.svg"),
            ("rotate", "Rotate unit", "/mActionRotatePointSymbols.svg"),
        ):
            action = self._action(f"{mode}_tool", text_label, icon, lambda m=mode: self.activate_tool(m))
            action.setCheckable(True)
        self.map_tool.modeChanged.connect(lambda _mode: self._sync_tool_actions())
        iface.mapCanvas().mapToolSet.connect(self._map_tool_set)
        self.draw_tool = FeatureDrawTool(iface.mapCanvas(), self.session)
        self.draw_tool.snapper = self.map_layers.snap_point
        self.control_measure_tool = ControlMeasureDrawTool(iface.mapCanvas(), self.session, self.map_layers)
        self.orbat_dock.graphics.measurePicked.connect(self.control_measure_tool.start)
        self.orbat_dock.graphics.pointSymbolRequested.connect(self.place_point_symbol)
        self.control_measure_tool.snapper = self.map_layers.snap_point
        self.control_measure_tool.keep_active = lambda: self.draw_tool.add_multiple
        self.control_measure_edit_tool = ControlMeasureEditTool(iface.mapCanvas(), self.session, self.map_layers)
        self.control_measure_edit_tool.snapper = self.map_layers.snap_point
        self.display_settings = DisplaySettings(self)
        self.map_tool.display_settings = self.display_settings
        self.day_night = DayNightItem(iface.mapCanvas(), self.session, iface.messageBar())
        self.day_night.set_visible(bool(Settings.get_setting(Settings.SHOW_DAY_NIGHT_TERMINATOR)))
        self.display_settings.changed.connect(self._on_display_changed)
        self.display_settings.unitsChanged.connect(self._on_units_display)
        self.display_settings.timeFormatChanged.connect(self._on_time_format)
        self.settings_dialog: SettingsDialog | None = None
        #: Where an add-on's scenario came from (open_external_scenario), None for any other.
        self.opened_from: dict | None = None
        self.session.scenarioReplaced.connect(self._forget_source)
        self.pointer_location = PointerLocation(iface.mapCanvas(), self.display_settings)
        self.measure_tool = MeasureTool(iface.mapCanvas(), self.display_settings, self.map_layers.snap_point)
        self.measure_tool.escaped.connect(lambda: self.activate_tool(self.map_tool.mode))
        self._add_draw_button()
        self._add_control_measure_button()
        self._add_edit_button()
        self._add_track_button()
        self._add_measure_button()
        self.grid_settings = GridSettings(self)
        self.grid = ReferenceGridItem(iface.mapCanvas(), self.grid_settings)
        self._add_grid_button()
        self.toolbar.addSeparator()
        self._action("previous_event", "Previous event", "/mActionAtlasFirst.svg", self._previous_event)
        self._action(
            "previous_day",
            "Previous day",
            "/mActionAtlasPrev.svg",
            lambda: self.session.store.add_time(-1, "day", normalize=True),
        )
        self._action("set_time", "Set scenario time…", "/propertyicons/temporal.svg", self._set_time)
        self._action(
            "next_day",
            "Next day",
            "/mActionAtlasNext.svg",
            lambda: self.session.store.add_time(1, "day", normalize=True),
        )
        self._action("next_event", "Next event", "/mActionAtlasLast.svg", self._next_event)
        # The web app's "Unit changes": what changes around the current time, listed
        # over the timeline.
        changes = QAction(QgsApplication.getThemeIcon("/mActionOpenTable.svg"), "Unit changes", self.iface.mainWindow())
        changes.setCheckable(True)
        changes.setToolTip("Unit changes: what changes around the current time")
        changes.toggled.connect(self.timeline_dock.set_changes_shown)
        self.timeline_dock.changesToggled.connect(changes.setChecked)
        self.toolbar.addAction(changes)
        self.actions["unit_changes"] = changes
        self.toolbar.addSeparator()
        self._add_playback_button()
        self._add_record_button()
        self.toolbar.addSeparator()
        self._add_display_settings_button()
        self.toolbar.hide()
        self._sync_actions()
        self.session.scenarioReplaced.connect(self._sync_actions)
        self.session.changed.connect(lambda _changes: self._sync_actions())
        self.session.dirtyChanged.connect(lambda _dirty: self._sync_actions())

    def _action(self, key: str, text: str, icon: str, handler) -> QAction:
        action = QAction(QgsApplication.getThemeIcon(icon), text, self.iface.mainWindow())
        action.triggered.connect(lambda _checked=False: handler())
        self.toolbar.addAction(action)
        self.actions[key] = action
        return action

    def _add_draw_button(self) -> None:
        """ORBAT Mapper's draw split button: it draws the shape drawn last, and its menu
        picks another and holds "Keep tool active to add multiple"."""
        button = QToolButton()
        button.setObjectName("SpatialOrbatterDrawButton")
        button.setCheckable(True)
        button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        menu = QMenu(button)
        menu.setToolTipsVisible(True)
        for draw_type, label, icon in DRAW_TYPES:
            action = menu.addAction(QgsApplication.getThemeIcon(icon), label)
            action.setObjectName(f"Draw:{draw_type}")
            action.triggered.connect(lambda _checked=False, kind=draw_type: self.draw_tool.start(kind))
        menu.addSeparator()
        keep = menu.addAction("Keep tool active to add multiple")
        keep.setCheckable(True)
        keep.toggled.connect(lambda on: setattr(self.draw_tool, "add_multiple", on))
        # The draw toolbar's Snap (titled "Snap to grid" there, though it snaps to the
        # features) and Freehand.
        snap = menu.addAction("Snap to features")
        snap.setCheckable(True)
        snap.setToolTip("Put drawn points and dragged vertices on the nearest vertex or edge within 12 px")
        snap.toggled.connect(lambda on: setattr(self.session, "snap", on))
        freehand = menu.addAction("Freehand")
        freehand.setCheckable(True)
        freehand.setToolTip("Draw a line or polygon by holding the mouse button down")
        freehand.toggled.connect(lambda on: setattr(self.draw_tool, "freehand", on))
        button.setMenu(menu)
        icons = {draw_type: (label, icon) for draw_type, label, icon in DRAW_TYPES}

        def show(armed) -> None:
            label, icon = icons[armed or self.draw_tool.last_draw_type]
            button.setIcon(QgsApplication.getThemeIcon(icon))
            button.setToolTip(f"Draw: {label}")
            button.setChecked(armed is not None)

        def clicked(on: bool) -> None:
            if not on:
                self.draw_tool.stop()
            elif not self.draw_tool.start(self.draw_tool.last_draw_type):
                button.setChecked(False)

        button.clicked.connect(clicked)
        self.draw_tool.armedChanged.connect(show)
        show(None)
        self.actions["draw"] = self.toolbar.addWidget(button)

    def _add_control_measure_button(self) -> None:
        """ControlMeasureSplitButton: it draws the control measure drawn last, and its
        menu holds the pinned kinds, "More control measures…" and "Reset pinned to
        defaults"."""
        tool = self.control_measure_tool
        button = QToolButton()
        button.setObjectName("SpatialOrbatterControlMeasureButton")
        button.setCheckable(True)
        button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        menu = QMenu(button)

        def icon(kind: str):
            palette = button.palette()
            return kind_icon(kind, 20, palette.text().color().name(), palette.base().color().name(), 1.0)

        def fill() -> None:
            menu.clear()
            menu.addSection("Choose a control measure")
            catalog = control_measure_library.catalog()
            for kind in pinned_kinds():
                if kind in catalog:
                    action = menu.addAction(icon(kind), catalog[kind]["name"])
                    action.setObjectName(f"ControlMeasure:{kind}")
                    action.triggered.connect(lambda _checked=False, chosen=kind: tool.start(chosen))
            menu.addSeparator()
            menu.addAction("More control measures…", self._pick_control_measure)
            menu.addAction("Point symbol…", self.place_point_symbol)
            menu.addAction("Reset pinned to defaults", reset_pinned)

        menu.aboutToShow.connect(fill)
        button.setMenu(menu)

        def show(armed) -> None:
            catalog = control_measure_library.catalog()
            kind = armed or last_kind()
            button.setEnabled(bool(catalog))
            if kind in catalog:
                button.setIcon(icon(kind))
                button.setToolTip(catalog[kind]["name"])
            else:
                button.setToolTip("Control measures are not available: the JavaScript engine did not load")
            button.setChecked(armed is not None)

        def clicked(on: bool) -> None:
            if not on:
                tool.stop()
            elif not tool.start(last_kind()):
                button.setChecked(False)

        button.clicked.connect(clicked)
        tool.armedChanged.connect(show)
        # The library loads with the first scenario rather than with QGIS.
        self.session.scenarioReplaced.connect(lambda: (show(tool.kind), fill()))
        self.actions["control_measure"] = self.toolbar.addWidget(button)
        # ControlMeasureDefaultsPopover beside it.
        popover = ControlMeasureDefaults(self.session, tool, self.iface.mainWindow())
        defaults = QToolButton()
        defaults.setObjectName("SpatialOrbatterControlMeasureDefaults")
        defaults.setIcon(QgsApplication.getThemeIcon("/propertyicons/symbology.svg"))

        def titled() -> None:
            picked = popover.picked()
            defaults.setToolTip("Style selected control measures" if picked else "Control measure defaults")

        titled()
        self.session.selectionChanged.connect(titled)
        defaults.clicked.connect(lambda: popover.open_below(defaults))
        self.actions["control_measure_defaults"] = self.toolbar.addWidget(defaults)

    def _pick_control_measure(self) -> None:
        dialog = ControlMeasurePickerDialog(self.iface.mainWindow())
        if dialog.exec() and dialog.chosen:
            self.control_measure_tool.start(dialog.chosen)

    def place_point_symbol(self) -> None:
        """A point symbol, one of the symbol set 25 control measures the library does not
        draw (checkpoints, contact points): picked in the symbol picker, then placed with
        a click on the map, in the layer a drawn control measure would go to and at the
        web app's 30 px."""
        if not self.session.is_open:
            return
        picked = get_modal_sidc(
            self.iface.mainWindow(), self.session, POINT_SYMBOL_START, title="Point symbol", hide_symbol_color=True
        )
        if picked is None or not picked.get("sidc"):
            return
        canvas = self.iface.mapCanvas()
        previous = self._tool_before_placing()
        tool = QgsMapToolEmitPoint(canvas)

        def placed(point, _button) -> None:
            layer_id = self.control_measure_tool.authoring_layer()
            if layer_id is not None:
                to_degrees = QgsCoordinateTransform(
                    canvas.mapSettings().destinationCrs(),
                    QgsCoordinateReferenceSystem("EPSG:4326"),
                    QgsProject.instance(),
                )
                position = to_degrees.transform(point)
                # newPointSymbolSize: the default size, on screen or (the Graphics tab's
                # choice) on the ground at what that measures at this zoom.
                size = dict(control_measures.DEFAULT_POINT_SYMBOL_SIZE)
                if Settings.get_setting(Settings.POINT_SYMBOL_SIZE_UNIT) == "meters":
                    resolution = ZOOM0_METRES_PER_PIXEL / 2 ** map_zoom(canvas)
                    size = control_measures.converted_point_symbol(size, "meters", resolution)
                symbol_id = self.session.store.add_feature(
                    {
                        "kind": "pointSymbol",
                        "sidc": picked["sidc"],
                        "position": [round(position.x(), 6), round(position.y(), 6)],
                        "size": size,
                    },
                    layer_id,
                )
                if symbol_id:
                    self.session.select_feature(symbol_id)
            canvas.setMapTool(previous if previous is not None else self.map_tool)
            self._place_tool = None
            self.iface.statusBarIface().clearMessage()

        tool.canvasClicked.connect(placed)
        # Kept, or the tool goes with this call.
        self._place_tool = tool
        canvas.setMapTool(tool)
        self.iface.statusBarIface().showMessage("Click on the map to place the point symbol")

    def _tool_before_placing(self):
        """The map tool to go back to after a click places or moves a point symbol: the
        one in use, unless that is an earlier placing tool still waiting for its click
        (the picker opened twice), which would otherwise come back and place again."""
        current = self.iface.mapCanvas().mapTool()
        waiting = getattr(self, "_place_tool", None)
        return self.map_tool if waiting is not None and current is waiting else current

    def move_point_symbol(self, symbol_id: str) -> None:
        """A point symbol taken to the next click on the map, where the web app drags it;
        Escape or another tool leaves it where it is."""
        canvas = self.iface.mapCanvas()
        previous = self._tool_before_placing()
        tool = QgsMapToolEmitPoint(canvas)

        def moved(point, _button) -> None:
            to_degrees = QgsCoordinateTransform(
                canvas.mapSettings().destinationCrs(), QgsCoordinateReferenceSystem("EPSG:4326"), QgsProject.instance()
            )
            position = to_degrees.transform(point)
            self.session.store.update_feature(symbol_id, {"position": [round(position.x(), 6), round(position.y(), 6)]})
            canvas.setMapTool(previous if previous is not None else self.map_tool)
            self._place_tool = None
            self.iface.statusBarIface().clearMessage()

        tool.canvasClicked.connect(moved)
        self._place_tool = tool
        canvas.setMapTool(tool)
        self.iface.statusBarIface().showMessage("Click on the map where the point symbol goes")

    def _add_edit_button(self) -> None:
        """ORBAT Mapper's draw toolbar Edit: the picked features' handles to drag, with
        Translate and "Record feature geometry" in its menu. Turning Translate on turns
        Edit off, and arming a draw tool ends both, as in the web app."""
        button = QToolButton()
        button.setObjectName("SpatialOrbatterEditButton")
        button.setIcon(QgsApplication.getThemeIcon("/mActionVertexTool.svg"))
        button.setToolTip("Edit features")
        button.setCheckable(True)
        button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        menu = QMenu(button)
        edit = menu.addAction("Edit features")
        translate = menu.addAction("Translate features")
        menu.addSeparator()
        record = menu.addAction("Record feature geometry")
        for action in (edit, translate, record):
            action.setCheckable(True)
        button.setMenu(menu)

        def apply(edit_on: bool, translate_on: bool) -> None:
            layers = self.map_layers
            layers.edit_features, layers.translate_features = edit_on, translate_on
            for widget, on in ((edit, edit_on), (translate, translate_on), (button, edit_on or translate_on)):
                widget.blockSignals(True)
                widget.setChecked(on)
                widget.blockSignals(False)
            if edit_on or translate_on:
                self.draw_tool.stop()
                self.control_measure_tool.stop()
                self.activate_tool(self.map_tool.mode)
            layers.refresh_edit_handles()

        def drawing(armed) -> None:
            if armed:
                apply(False, False)

        def clicked(_on: bool) -> None:
            """The button turns editing on, or whichever mode is on off; with only control
            measures picked it edits the first one's shape instead, as the web app does."""
            items = self.session.store.state.layer_item_map if self.session.store else {}
            picked = [items.get(each) for each in self.session.selected_feature_ids]
            if picked and all(map(is_control_measure, picked)):
                button.setChecked(False)
                self.session.edit_control_measure(picked[0]["id"])
                return
            apply(not (self.map_layers.edit_features or self.map_layers.translate_features), False)

        button.clicked.connect(clicked)
        edit.toggled.connect(lambda on: apply(on, self.map_layers.translate_features))
        translate.toggled.connect(lambda on: apply(False if on else self.map_layers.edit_features, on))
        record.toggled.connect(lambda on: setattr(self.session, "record_geometry", on))
        self.draw_tool.armedChanged.connect(drawing)
        self.control_measure_tool.armedChanged.connect(drawing)
        self.actions["edit_features"] = self.toolbar.addWidget(button)

    def _add_track_button(self) -> None:
        """ORBAT Mapper's track toolbar as one button: it shows or hides the selected
        units' tracks, and its menu also holds "Edit track" and the waypoints' timestamps."""
        button = QToolButton()
        button.setObjectName("SpatialOrbatterTrackButton")
        # Not the line icon, which the draw button shows for lines.
        button.setIcon(QgsApplication.getThemeIcon("/gpsicons/mActionAddTrackPoint.svg"))
        button.setToolTip("Show unit track")
        button.setCheckable(True)
        button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        menu = QMenu(button)
        show = menu.addAction("Show unit track")
        show.setCheckable(True)
        show.setChecked(track_layers.show_unit_track())
        edit = menu.addAction("Edit track")
        edit.setCheckable(True)
        stamps = menu.addAction("Show timestamps")
        stamps.setCheckable(True)
        stamps.setChecked(track_layers.show_waypoint_timestamps())
        button.setChecked(show.isChecked())

        def show_track(on: bool) -> None:
            track_layers.set_show_unit_track(on)
            show.setChecked(on)
            button.setChecked(on)
            self.map_layers.refresh_tracks()

        def show_stamps(on: bool) -> None:
            track_layers.set_show_waypoint_timestamps(on)
            self.map_layers.refresh_tracks()

        def edit_track(on: bool) -> None:
            # Editing needs the track, so it switches the track on, as in ORBAT Mapper.
            self.map_layers.edit_track = on
            if on:
                show_track(True)
            self.map_layers.refresh_tracks()

        button.toggled.connect(show_track)
        show.toggled.connect(show_track)
        edit.toggled.connect(edit_track)
        stamps.toggled.connect(show_stamps)
        button.setMenu(menu)
        self.actions["track"] = self.toolbar.addWidget(button)

    def _add_scenario_menu(self) -> None:
        """The main menu's remaining scenario items: duplicate, the reverts, the clipboard."""
        button = QToolButton()
        button.setObjectName("SpatialOrbatterScenarioMenu")
        button.setIcon(QgsApplication.getThemeIcon("/mIconFolderProject.svg"))
        button.setToolTip("Scenario")
        button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(button)
        menu.addAction("Duplicate scenario", self.duplicate_scenario).setObjectName("ScenarioDuplicate")
        restore = menu.addAction("Revert scenario to opened state", lambda: self.revert_scenario(False))
        restore.setObjectName("ScenarioRestoreOpened")
        revert = menu.addAction("Revert scenario to saved version", lambda: self.revert_scenario(True))
        revert.setObjectName("ScenarioRevertSaved")
        menu.addSeparator()
        clipboard = menu.addAction(
            "Copy scenario to clipboard", lambda: QApplication.clipboard().setText(self.session.to_json())
        )
        menu.addAction("Paste from clipboard", self.paste_clipboard).setObjectName("ScenarioPaste")
        added: list = []

        def about_to_show() -> None:
            restore.setVisible(self.session.has_distinct_opened_baseline)
            revert.setEnabled(self.session.has_saved_baseline)
            # What add-ons put here (plugin/extensions.py), above the clipboard entries.
            for action in added:
                menu.removeAction(action)
                action.deleteLater()
            added.clear()
            for entry in extensions.menu_entries():
                action = QAction(entry.text, menu)
                action.setObjectName(entry.object_name)
                action.setStatusTip(entry.status_tip)
                action.triggered.connect(lambda _checked=False, run=entry.callback: run())
                menu.insertAction(clipboard, action)
                added.append(action)
            if added:
                added.append(menu.insertSeparator(clipboard))

        menu.aboutToShow.connect(about_to_show)
        button.setMenu(menu)
        self.actions["scenario_menu"] = self.toolbar.addWidget(button)

    def _add_measure_button(self) -> None:
        """ORBAT Mapper's Measure toolbar: the button puts the measure tool on the map or
        takes it off, its menu holds the toolbar's choices."""
        button = QToolButton()
        button.setObjectName("SpatialOrbatterMeasureButton")
        button.setIcon(QgsApplication.getThemeIcon("/mActionMeasure.svg"))
        button.setToolTip("Measurements")
        button.setCheckable(True)
        button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        menu = QMenu(button)
        tool = self.measure_tool
        kinds = QActionGroup(menu)
        for kind, text in (("LineString", "Length"), ("Polygon", "Area")):
            action = menu.addAction(text)
            action.setObjectName(f"Measure{text}")
            action.setCheckable(True)
            action.setChecked(kind == tool.kind)
            action.triggered.connect(lambda _on, kind=kind: tool.set_kind(kind))
            kinds.addAction(action)
        menu.addSeparator()
        for name, text, on in (
            ("show_segments", "Show segment lengths", tool.show_segments),
            ("multiple", "Show multiple measurements", not tool.clear_previous),
            ("show_circle", "Show range circle", tool.show_circle),
            ("geodesic", "Show great-circle paths", tool.geodesic),
            ("snap", "Snap", tool.snap),
        ):
            action = menu.addAction(text)
            action.setObjectName(f"MeasureOption:{name}")
            action.setCheckable(True)
            action.setChecked(on)
            if name == "multiple":
                action.toggled.connect(lambda on: tool.set_option("clear_previous", not on))
            else:
                action.toggled.connect(lambda on, name=name: tool.set_option(name, on))
        menu.addSeparator()
        menu.addAction("Clear measurements", tool.clear).setObjectName("MeasureClear")
        button.setMenu(menu)

        def clicked(on: bool) -> None:
            if on:
                self.draw_tool.stop()
                self.control_measure_tool.stop()
                self.iface.mapCanvas().setMapTool(tool)
            else:
                self.activate_tool(self.map_tool.mode)

        button.clicked.connect(clicked)
        self.measure_button = button
        self.actions["measure"] = self.toolbar.addWidget(button)

    def _add_grid_button(self) -> None:
        """ORBAT Mapper's reference grid control: the button shows or hides the grid, its
        arrow opens the grid settings."""
        button = QToolButton()
        button.setObjectName("SpatialOrbatterGridButton")
        button.setIcon(QgsApplication.getThemeIcon("/grid.svg"))
        button.setToolTip("Toggle reference grid")
        button.setCheckable(True)
        button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        menu = QMenu(button)
        panel = QWidgetAction(menu)
        panel.setDefaultWidget(ReferenceGridPopover(self.grid_settings, menu))
        menu.addAction(panel)
        button.setMenu(menu)
        button.toggled.connect(self.grid_settings.set_visible)
        self.actions["grid"] = self.toolbar.addWidget(button)

    def _add_display_settings_button(self) -> None:
        """The map display settings (MapSettingsPanel) under a gear."""
        button = QToolButton()
        button.setObjectName("SpatialOrbatterDisplaySettingsButton")
        button.setIcon(QgsApplication.getThemeIcon("/mActionMapSettings.svg"))
        button.setToolTip("Map display settings")
        button.clicked.connect(lambda: self._show_display_settings(button))
        self.actions["display_settings"] = self.toolbar.addWidget(button)

    def _show_display_settings(self, _button: QToolButton) -> None:
        if self.settings_dialog is None:
            self.settings_dialog = SettingsDialog(self.display_settings, self.session, self.iface.mainWindow())
        self.settings_dialog.show()
        self.settings_dialog.raise_()
        self.settings_dialog.activateWindow()

    def _on_display_changed(self) -> None:
        self.day_night.set_visible(bool(Settings.get_setting(Settings.SHOW_DAY_NIGHT_TERMINATOR)))

    def _on_units_display(self) -> None:
        """A symbol or label setting changed: the units drawn anew on the map and in the ORBAT."""
        self.map_layers.apply_display_settings()
        self.orbat_dock.tree.apply_display_settings()

    def _on_time_format(self) -> None:
        """Every time shown, written in the new format."""
        if self.session.is_open:
            self.session.timeChanged.emit(self.session.store.state.current_time)

    def _add_playback_button(self) -> None:
        """ORBAT Mapper's play button with its playback menu."""
        button = QToolButton()
        button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        button.clicked.connect(self.playback.toggle)
        menu = QMenu(button)
        self.play_action = menu.addAction("Play", self.playback.toggle)
        menu.addAction("Speed up", self.playback.faster).setShortcut(">")
        menu.addAction("Slow down", self.playback.slower).setShortcut("<")
        menu.addAction(self._speed_slider_action(menu))
        self.loop_action = menu.addAction("Loop playback")
        self.loop_action.setCheckable(True)
        self.loop_action.toggled.connect(self.playback.set_loop)
        self.marker_action = menu.addAction(
            "Add marker", lambda: self.playback.add_marker(self.session.store.state.current_time)
        )
        self.clear_markers_action = menu.addAction("Clear markers", self.playback.clear_markers)
        button.setMenu(menu)
        button.setObjectName("SpatialOrbatterPlayButton")
        self.play_button = button
        self.actions["play"] = self.toolbar.addWidget(button)
        self.playback.stateChanged.connect(self._sync_playback)
        self._sync_playback()

    def _speed_slider_action(self, menu: QMenu) -> QWidgetAction:
        """A slider over the speed's doublings (``>`` and ``<`` step it too), reading what
        the scenario plays at; ORBAT Mapper shows its speed nowhere."""
        box = QWidget(menu)
        layout = QVBoxLayout(box)
        layout.setContentsMargins(28, 4, 12, 6)
        layout.setSpacing(2)
        header = QHBoxLayout()
        header.addWidget(QLabel("Speed"))
        header.addStretch(1)
        self.speed_value = QLabel()
        self.speed_value.setObjectName("SpatialOrbatterSpeedValue")
        header.addWidget(self.speed_value)
        layout.addLayout(header)
        self.speed_slider = QSlider(Qt.Orientation.Horizontal)
        self.speed_slider.setObjectName("SpatialOrbatterSpeedSlider")
        self.speed_slider.setRange(MIN_EXPONENT, MAX_EXPONENT)
        self.speed_slider.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.speed_slider.setTickInterval(1)
        self.speed_slider.setMinimumWidth(220)
        self.speed_slider.valueChanged.connect(self.playback.set_exponent)
        layout.addWidget(self.speed_slider)
        action = QWidgetAction(menu)
        action.setDefaultWidget(box)
        return action

    def _sync_playback(self) -> None:
        playback = self.playback
        self.speed_value.setText(playback.speed_text())
        with QSignalBlocker(self.speed_slider):
            self.speed_slider.setValue(playback.exponent)
        icon = "/temporal_navigation/pause.svg" if playback.playing else "/mActionPlay.svg"
        self.play_button.setIcon(QgsApplication.getThemeIcon(icon))
        self.play_button.setToolTip(f"{'Pause' if playback.playing else 'Play'} (k) · {playback.speed_text()}")
        self.play_action.setText("Pause" if playback.playing else "Play")
        markers = sum(marker is not None for marker in (playback.start_marker, playback.end_marker))
        self.marker_action.setText(f"Add marker ({markers} / 2)")
        self.clear_markers_action.setEnabled(markers > 0)
        self.loop_action.setChecked(playback.loop)

    def _add_record_button(self) -> None:
        """ORBAT Mapper's Rec control: the button stops all recording or brings back the
        last mix; its menu chooses what is recorded at the current scenario time."""
        button = QToolButton()
        button.setText("Rec")
        button.setIcon(QgsApplication.getThemeIcon("/mActionRecord.svg"))
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        button.setCheckable(True)
        button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        button.clicked.connect(self._toggle_recording)
        menu = QMenu(button)
        self.record_hierarchy_action = menu.addAction("Unit hierarchy")
        self.record_hierarchy_action.setCheckable(True)
        self.record_hierarchy_action.toggled.connect(lambda on: self.session.set_recording(hierarchy=on))
        self.record_position_action = menu.addAction("Unit position")
        self.record_position_action.setCheckable(True)
        self.record_position_action.toggled.connect(lambda on: self.session.set_recording(position=on))
        button.setMenu(menu)
        button.setObjectName("SpatialOrbatterRecordButton")
        self.record_button = button
        self._last_recording = (True, False)
        self.actions["record"] = self.toolbar.addWidget(button)
        self.session.recordingChanged.connect(self._sync_recording)
        self._sync_recording()

    def _toggle_recording(self) -> None:
        session = self.session
        if session.record_position or session.record_hierarchy:
            self._last_recording = (session.record_position, session.record_hierarchy)
            session.set_recording(position=False, hierarchy=False)
        else:
            position, hierarchy = self._last_recording
            session.set_recording(position=position, hierarchy=hierarchy)

    def _sync_recording(self) -> None:
        session = self.session
        self.record_button.setChecked(session.record_position or session.record_hierarchy)
        self.record_position_action.setChecked(session.record_position)
        self.record_hierarchy_action.setChecked(session.record_hierarchy)

    def _sync_actions(self) -> None:
        store = self.session.store
        is_open = store is not None
        for key in (
            "save",
            "save_as",
            "undo",
            "redo",
            "previous_event",
            "previous_day",
            "set_time",
            "next_day",
            "next_event",
        ):
            self.actions[key].setEnabled(is_open)
        if is_open:
            self.actions["undo"].setEnabled(store.can_undo)
            self.actions["redo"].setEnabled(store.can_redo)
            self.actions["undo"].setText(f"Undo {store.undo_label}".strip())
            self.actions["redo"].setText(f"Redo {store.redo_label}".strip())
            self.actions["save"].setEnabled(self.session.is_dirty or not self.session.file_path)

    def activate_tool(self, mode: str) -> None:
        self.map_tool.set_mode(mode)
        self.iface.mapCanvas().setMapTool(self.map_tool)
        self._sync_tool_actions()

    def _map_tool_set(self, new, _old) -> None:
        self.measure_button.setChecked(new is self.measure_tool)
        self._sync_tool_actions()

    def _sync_tool_actions(self) -> None:
        active = self.iface.mapCanvas().mapTool() is self.map_tool
        for mode in ("select", "move", "rotate"):
            self.actions[f"{mode}_tool"].setChecked(active and self.map_tool.mode == mode)

    # -- showing ---------------------------------------------------------------------------

    def show(self) -> None:
        window = self.iface.mainWindow()
        if not self._docks_added:
            left = Qt.DockWidgetArea.LeftDockWidgetArea
            # One full-height left panel like ORBAT Mapper's: QGIS's own Browser and
            # Layers panels become tabs beside the ORBAT instead of splitting the height.
            # The ORBAT joins the first of them where it already sits: adding it to the
            # area first and tabbing the others onto it crashes Qt 6.10 on about every
            # second start.
            anchor = None
            for name in ("Browser", "Layers"):
                dock = window.findChild(QDockWidget, name)
                if dock is None or not dock.isVisible() or window.dockWidgetArea(dock) != left:
                    continue
                if anchor is None:
                    anchor = dock
                    window.tabifyDockWidget(anchor, self.orbat_dock)
                else:
                    window.tabifyDockWidget(anchor, dock)
            if anchor is None:
                window.addDockWidget(left, self.orbat_dock)
            window.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.details_dock)
            window.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self.timeline_dock)
            window.resizeDocks([self.orbat_dock, self.details_dock], [400, 400], Qt.Orientation.Horizontal)
            self._docks_added = True
            # Work a crash left behind, offered once the editor is up.
            QTimer.singleShot(0, self._offer_left_drafts)
            self.map_tool.timeDialogRequested.connect(self._set_time)
            # ORBAT Mapper opens in select mode.
            self.activate_tool("select")
        for dock in (self.orbat_dock, self.details_dock, self.timeline_dock):
            dock.show()
            dock.raise_()
        self.toolbar.show()
        if not self.session.is_open:
            self.session.new_scenario()

    def unload(self) -> None:
        window = self.iface.mainWindow()
        canvas = self.iface.mapCanvas()
        self.shortcuts.dispose()
        if canvas.mapTool() is self.map_tool:
            canvas.unsetMapTool(self.map_tool)
        self.draw_tool.dispose()
        self.control_measure_tool.dispose()
        self.control_measure_edit_tool.dispose()
        if canvas.mapTool() is self.measure_tool:
            canvas.unsetMapTool(self.measure_tool)
        self.measure_tool.dispose()
        self.measure_tool.deleteLater()
        self.pointer_location.deleteLater()
        self.day_night.dispose()
        self.render_progress.dispose()
        self.session.refresh_hold.dispose()
        self.session.refresh_hold = None
        if self.settings_dialog is not None:
            self.settings_dialog.close()
            self.settings_dialog.deleteLater()
        self.grid.dispose()
        self.timeline_dock.changes.dispose()
        # The draft of unsaved work, written before the session goes.
        QgsApplication.instance().aboutToQuit.disconnect(self.session.flush_draft)
        self.session.flush_draft()
        canvas.mapToolSet.disconnect(self._map_tool_set)
        # The actions belong to the main window and the tools to the canvas, both of
        # which outlive the plugin: left behind, a reloaded plugin's old select action
        # would put the old tool, with the old session, back on the map.
        for action in self.actions.values():
            action.deleteLater()
        self.map_tool.deleteLater()
        self.draw_tool.deleteLater()
        self.control_measure_tool.deleteLater()
        self.control_measure_edit_tool.deleteLater()
        for dock in (self.orbat_dock, self.details_dock, self.timeline_dock):
            window.removeDockWidget(dock)
            dock.deleteLater()
        self.map_layers.remove_layers()
        self.map_layers.clock.deleteLater()
        self.iface.mainWindow().removeToolBar(self.toolbar)
        self.toolbar.deleteLater()
        self.deleteLater()

    # -- search and shortcuts ---------------------------------------------------------------

    def open_search(self) -> None:
        if self.search_palette is None:
            palette = self.search_palette = SearchPalette(
                self.session, self.iface.mainWindow(), self._unavailable_actions
            )
            palette.unitPicked.connect(self._search_unit)
            palette.featurePicked.connect(self._search_feature)
            palette.layerPicked.connect(self._search_layer)
            palette.mapLayerPicked.connect(self._search_map_layer)
            palette.eventPicked.connect(self._search_event)
            palette.placePicked.connect(self._search_place)
            palette.actionPicked.connect(self.run_action)
        self.search_palette.open_over(self.iface.mainWindow())

    def show_shortcuts(self) -> None:
        ShortcutsDialog(self.iface.mainWindow()).exec()

    def show_tab(self, index: int) -> None:
        """The left panel's tab, the panel shown and raised."""
        self.orbat_dock.show()
        self.orbat_dock.raise_()
        self.orbat_dock.tabs.setCurrentIndex(index)

    def locate_in_orbat(self) -> None:
        """The web app's "Locate in ORBAT": the ORBAT tab opened down to the active unit."""
        self.show_tab(0)
        self.orbat_dock.tree.reveal_active_unit()

    def _search_unit(self, unit_id: str) -> None:
        """onUnitSelect: picked, shown in the ORBAT and zoomed to."""
        self.session.select_unit(unit_id)
        self.locate_in_orbat()
        self.map_layers.zoom_to_units([unit_id])

    def _search_feature(self, feature_id: str) -> None:
        self.session.select_feature(feature_id)
        self.map_layers.zoom_to_features([feature_id])

    def _search_layer(self, layer_id: str) -> None:
        """onLayerSelect: the Layers tab with the layer active, the map on its features."""
        self.show_tab(2)
        self.session.set_active_layer(layer_id)
        layer = self.session.store.state.layer_stack_map.get(layer_id) or {}
        self.map_layers.zoom_to_features(list(layer.get("items") or []))

    def _search_map_layer(self, layer_id: str) -> None:
        self.show_tab(2)
        self.map_layers.zoom_to_reference_layer(layer_id)

    def _search_event(self, event_id: str) -> None:
        self.session.store.go_to_scenario_event(event_id)
        self.session.select_event(event_id)
        self.show_tab(1)

    def _search_place(self, place: dict) -> None:
        """onPlaceSelect: the map fitted to the place's extent, no closer than zoom 15,
        or centred on it at zoom 15."""
        self.map_layers.show_place(place["coordinates"], place.get("extent"))

    def run_action(self, action: str) -> None:
        """The palette's actions (useScenarioMapSearchActions and the app's own)."""
        layers = self.orbat_dock.layers

        def add_map_layer(kind: str) -> None:
            self.show_tab(2)
            layers.add_map_layer(kind)

        def add_catalog_entry(catalog: str) -> None:
            self.show_tab(self.orbat_dock.tabs.indexOf(self.orbat_dock.settings))
            self.orbat_dock.settings.start_adding(catalog)

        handlers = {
            "save": self.save,
            "restoreOriginal": lambda: self.revert_scenario(False),
            "revertToSaved": lambda: self.revert_scenario(True),
            "loadNew": self.open_file_dialog,
            "createNew": self.new_scenario,
            "exportJson": self.save_as,
            "import": self.import_dialog,
            "export": self.export_dialog,
            "exportToImage": self.iface.actionSaveMapAsImage().trigger,
            "addEquipment": lambda: add_catalog_entry("equipment"),
            "addPersonnel": lambda: add_catalog_entry("personnel"),
            "exportToClipboard": lambda: QApplication.clipboard().setText(self.session.to_json()),
            "addSide": lambda: self.session.store.add_side(),
            "addTileJSONLayer": lambda: add_map_layer("TileJSONLayer"),
            "addXYZLayer": lambda: add_map_layer("XYZLayer"),
            "addImageLayer": lambda: add_map_layer("ImageLayer"),
            "startPlayback": self.playback.play,
            "stopPlayback": self.playback.stop,
            "increaseSpeed": self.playback.faster,
            "decreaseSpeed": self.playback.slower,
        }
        handler = handlers.get(action)
        if handler is not None:
            handler()

    # -- files -------------------------------------------------------------------------------

    def _confirm_discard(self) -> bool:
        if not self.session.is_dirty:
            return True
        answer = QMessageBox.question(
            self.iface.mainWindow(),
            "ORBAT Mapper",
            "The open scenario has unsaved changes. Discard them?",
            QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
        )
        return answer == QMessageBox.StandardButton.Discard

    # -- recovery drafts ------------------------------------------------------------------

    #: How many drafts left by earlier sessions are offered when the editor starts.
    LEFT_DRAFTS_OFFERED = 3

    def _offer_left_drafts(self) -> None:
        """Unsaved work from a session that ended without saving (a crash, QGIS closed):
        the newest drafts, each with Restore and Discard. They are set aside first, so
        that nothing done before answering can write over them."""
        drafts = self.session.drafts
        # A draft nobody took in a month is not coming back.
        expired = QDateTime.currentMSecsSinceEpoch() - LEFT_DRAFT_DAYS * 86_400_000
        offered = []
        for meta in self.session.set_aside_left_drafts():
            if (meta.get("savedAt") or 0) < expired:
                drafts.remove(meta.get("scenarioId") or "", meta.get("offered"))
            else:
                offered.append(meta)
        for meta in offered[: self.LEFT_DRAFTS_OFFERED]:
            self._offer_draft(meta, left_behind=True)

    def _offer_draft(self, meta: dict, left_behind: bool = False) -> None:
        """The web app's "Recover draft", as a message that waits for an answer instead
        of a dialog in the way: Restore draft opens it, unsaved; Discard draft drops it."""
        scenario_id = meta.get("scenarioId") or ""
        stamp = meta.get("offered") or None
        offer = (scenario_id, stamp)
        if offer in self._draft_offers:
            # Already asked, by the offer made when the editor started.
            return
        name = meta.get("name") or "Untitled scenario"
        when = QDateTime.fromMSecsSinceEpoch(int(meta.get("savedAt") or 0)).toString("d MMM yyyy HH:mm")
        if left_behind:
            text = f"Unsaved work on “{name}” from {when} can be recovered."
        elif meta.get("olderThanFile"):
            text = f"A recovery draft of “{name}” from {when}, older than the file, holds other work."
        else:
            text = f"A newer recovery draft of “{name}” from {when} is available."
        bar = self.iface.messageBar()
        widget = bar.createMessage("Recover draft", text)

        def answered() -> None:
            self._draft_offers.pop(offer, None)
            bar.popWidget(widget)

        def restore() -> None:
            if not self._confirm_discard():
                return
            try:
                restored = self.session.restore_draft(scenario_id, stamp)
            except ScenarioError as error:
                # A draft that cannot be read stays where it is, for a look by hand.
                QMessageBox.warning(self.iface.mainWindow(), "Recover draft", str(error))
                return
            if restored:
                self.show()
            answered()

        def discard() -> None:
            self.session.discard_draft(scenario_id, stamp)
            answered()

        for label, handler, kind in (("Restore draft", restore, "restore"), ("Discard draft", discard, "discard")):
            button = QPushButton(label)
            button.setObjectName(f"Draft:{kind}:{scenario_id}:{stamp or ''}")
            button.clicked.connect(lambda _checked=False, run=handler: run())
            widget.layout().addWidget(button)
        # Closed with its own cross, the offer can be made again; the draft stays.
        widget.destroyed.connect(lambda _widget=None: self._draft_offers.pop(offer, None))
        self._draft_offers[offer] = widget
        bar.pushWidget(widget, Qgis.MessageLevel.Warning, 0)

    def new_scenario(self) -> None:
        """The web app's Create new scenario page: its dialog builds the scenario."""
        if not self._confirm_discard():
            return
        dialog = NewScenarioDialog(self.session, self.iface.mainWindow())
        if dialog.exec() and dialog.scenario:
            self.session.open_scenario(dialog.scenario)
            self.session.set_time(dialog.scenario["startTime"])
            self.show()

    def duplicate_scenario(self) -> None:
        if self._confirm_discard():
            self.session.duplicate()
            self.show()

    def revert_scenario(self, to_saved: bool) -> None:
        reverted = self.session.revert_to_saved() if to_saved else self.session.restore_opened()
        if reverted:
            message = "Reverted scenario to the saved version" if to_saved else "Reverted scenario to the opened state"
            self.iface.messageBar().pushMessage("spatial-orbatter", message, level=Qgis.Info, duration=3)

    # -- the clipboard -----------------------------------------------------------------------

    def copy_units(self) -> None:
        """OrbatPanel's copy: the selected units (else the active one) in file form under
        application/orbat, and their names as text."""
        session = self.session
        unit_ids = list(session.selected_unit_ids) or ([session.active_unit_id] if session.active_unit_id else [])
        if not unit_ids:
            return
        zone = session.store.state.info.get("timeZone") or "UTC"
        text, plain = clipboard.units_to_clipboard(session.store.state, unit_ids, zone)
        data = QMimeData()
        data.setData(clipboard.MIME_TYPE, text.encode("utf-8"))
        data.setText(plain)
        QApplication.clipboard().setMimeData(data)

    def paste_clipboard(self) -> None:
        """Ctrl+V: units under the active unit when the clipboard holds units, else a
        scenario, an encrypted one, or GeoJSON features (useScenarioClipboardImport)."""
        session = self.session
        data = QApplication.clipboard().mimeData()
        orbat = (
            bytes(data.data(clipboard.MIME_TYPE)).decode("utf-8", "replace")
            if data.hasFormat(clipboard.MIME_TYPE)
            else ""
        )
        units = clipboard.parse_units(orbat) or clipboard.parse_units(data.text())
        parent_id = session.active_unit_id or (
            session.selected_unit_ids[0] if len(session.selected_unit_ids) == 1 else ""
        )
        if units and parent_id:
            added = clipboard.paste_units(session.store, units, parent_id)
            if added:
                session.select_units(added)
                self.locate_in_orbat()
            return
        if not self._handle_pasted_text(data.text()):
            self.iface.messageBar().pushMessage(
                "spatial-orbatter", "Clipboard does not contain a supported scenario or GeoJSON", level=Qgis.Warning
            )

    def _handle_pasted_text(self, text: str) -> bool:
        """handlePastedText: a scenario file loads (after the usual discard question), an
        encrypted one after its password, GeoJSON goes into the active feature layer."""
        try:
            data = json.loads(text) if text and text.strip() else None
        except ValueError:
            return False
        if not isinstance(data, dict):
            return False
        kind = data.get("type")
        if kind == "ORBAT-mapper":
            if self._confirm_discard():
                self.open_scenario_data(data)
            return True
        if kind == "ORBAT-mapper-encrypted":
            scenario = decrypt_interactively(data, self.iface.mainWindow())
            if scenario is not None and self._confirm_discard():
                self.open_scenario_data(scenario, confidential=True)
            return True
        return self._paste_geojson(data)

    def open_scenario_data(self, data: dict, confidential: bool = False) -> None:
        try:
            self.session.open_scenario(data, confidential=confidential)
        except ScenarioError as error:
            QMessageBox.warning(self.iface.mainWindow(), "spatial-orbatter", str(error))
            return
        self.show()

    def confirm_discard(self) -> bool:
        """Whether the open scenario may be replaced: asks when it has unsaved changes."""
        return self._confirm_discard()

    def open_external_scenario(self, data: dict, source: str, details: dict | None = None) -> bool:
        """Open a scenario an add-on fetched from somewhere else (plugin/extensions.py).
        ``source`` says where from, for the message bar; ``details`` is the add-on's own
        note, kept with it in ``opened_from``. False when the scenario did not open."""
        before = self.session.store
        self.open_scenario_data(data)
        if self.session.store is before:
            return False
        self.opened_from = {
            "source": source,
            "details": details or {},
            "at": QDateTime.currentDateTimeUtc().toString(Qt.DateFormat.ISODate),
        }
        self.iface.messageBar().pushMessage("spatial-orbatter", f"Opened from {source}", level=Qgis.Info, duration=4)
        return True

    def _forget_source(self) -> None:
        self.opened_from = None

    def _paste_geojson(self, data: dict) -> bool:
        features = imports.geojson_features(data)
        if not features:
            return False
        state = self.session.store.state

        def writable(layer_id: str) -> bool:
            layer = state.layer_stack_map.get(layer_id) or {}
            return layer.get("kind") == "overlay" and not is_control_measure_layer(layer) and not layer.get("locked")

        layer_id = self.session.active_layer_id if writable(self.session.active_layer_id) else None
        layer_id = layer_id or next((each for each in state.layer_stack if writable(each)), None)
        if layer_id is None:
            self.iface.messageBar().pushMessage(
                "spatial-orbatter", "No scenario feature layer available for pasted GeoJSON", level=Qgis.Warning
            )
            return False
        name_column = imports.likely_name_column(
            imports.property_names({"type": "FeatureCollection", "features": features})
        )
        added = imports.import_geojson_features(self.session.store, features, layer_id, name_column)
        if not added:
            self.iface.messageBar().pushMessage(
                "spatial-orbatter", "Clipboard GeoJSON has no importable features", level=Qgis.Warning
            )
            return False
        self.session.select_features(added)
        self.iface.messageBar().pushMessage(
            "spatial-orbatter",
            f"Pasted {len(added)} GeoJSON feature{'' if len(added) == 1 else 's'}",
            level=Qgis.Info,
            duration=3,
        )
        return True

    def _unavailable_actions(self) -> set[str]:
        """useActionSearch: the reverts only when there is something to go back to."""
        unavailable = set()
        if not self.session.has_distinct_opened_baseline:
            unavailable.add("restoreOriginal")
        if not self.session.has_saved_baseline:
            unavailable.add("revertToSaved")
        return unavailable

    def open_file_dialog(self) -> None:
        if not self._confirm_discard():
            return
        path, _filter = QFileDialog.getOpenFileName(self.iface.mainWindow(), "Open scenario", "", FILE_FILTER)
        if path:
            self.open_file(path)

    def open_file(self, path: str) -> None:
        """A scenario file; an encrypted one once its password is given. A decrypted
        scenario has no file, so Save asks where to write it rather than overwriting the
        encrypted file with a plain one."""
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            data = None
        try:
            if crypto.is_encrypted(data):
                scenario = decrypt_interactively(data, self.iface.mainWindow())
                if scenario is None:
                    return
                self.session.open_scenario(scenario, confidential=True)
            else:
                self.session.open_file(path)
        except ScenarioError as error:
            QMessageBox.warning(self.iface.mainWindow(), "Open scenario", str(error))
            return
        self.show()

    def save(self) -> None:
        if not self.session.file_path:
            self.save_as()
        else:
            self._save_to("")

    def _save_to(self, path: str) -> None:
        """Save, and say so when it cannot be done (a full disk, a folder that is gone):
        the scenario stays unsaved, and the file as it was."""
        try:
            self.session.save_file(path)
        except OSError as error:
            QMessageBox.warning(self.iface.mainWindow(), "Save scenario", f"The scenario could not be saved: {error}")

    def save_as(self) -> None:
        name = (self.session.store.state.info.get("name") or "scenario").replace("/", "-")
        path, _filter = QFileDialog.getSaveFileName(
            self.iface.mainWindow(), "Save scenario", f"{name}.json", FILE_FILTER
        )
        if path:
            self._save_to(path)

    def export_dialog(self) -> None:
        """The web app's Export scenario data."""
        if self.session.store is not None:
            ExportDialog(self.session, self.iface.mainWindow()).exec()

    def export_encrypted(self) -> None:
        """The web app's Download encrypted scenario."""
        if self.session.store is None:
            return
        dialog = EncryptDialog(self.session.store.to_scenario(), self.iface.mainWindow())
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.iface.messageBar().pushMessage(
                "spatial-orbatter", "Encrypted scenario downloaded", level=Qgis.Info, duration=3
            )

    def import_dialog(self) -> None:
        """The web app's Import data."""
        if self.session.store is not None:
            ImportDialog(self.session, self.iface.mainWindow()).exec()

    # -- time ----------------------------------------------------------------------------------

    def _previous_event(self) -> None:
        event = self.session.store.go_to_prev_scenario_event()
        if event:
            self.session.select_event(event["id"])

    def _next_event(self) -> None:
        event = self.session.store.go_to_next_scenario_event()
        if event:
            self.session.select_event(event["id"])

    def _set_time(self) -> None:
        chosen = ask_time(
            self.iface.mainWindow(), self.session, "Set scenario time", self.session.store.state.current_time
        )
        if chosen is not None:
            self.session.set_time(chosen)
