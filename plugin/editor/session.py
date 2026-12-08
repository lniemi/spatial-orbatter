"""The scenario open in QGIS: its store, the selection, and file handling.

One session per plugin instance. The docks, the map layers and the remote-control API all
read it and listen to its signals, the way ORBAT Mapper's components share one scenario
store and its selection stores.
"""

from __future__ import annotations

import contextlib
import copy
import json
import os
import shutil
import time
from collections import deque

from qgis.PyQt.QtCore import QDateTime, QLocale, QObject, QTimer, QTimeZone, pyqtSignal

from plugin.core.settings import SpatialOrbatterSettings as Settings
from plugin.editor import recovery, symbols, time_formats
from plugin.interop.orbat_scenario import load_scenario
from plugin.scenario import codec
from plugin.scenario.store import Changes, ScenarioStore
from plugin.timeline.projection import resolve_time_zone
from plugin.utils import heap

#: Freed memory goes back to the system this often, in a quiet moment (heap.py).
HEAP_TRIM_MS = 180_000
HEAP_TRIM_QUIET_S = 3.0

#: How often a panel follows the clock while it moves continuously, in milliseconds.
ANIMATION_REPAINT_MS = 200


class ScenarioSession(QObject):
    #: A different scenario was opened or created.
    scenarioReplaced = pyqtSignal()
    #: The open scenario was edited, undone or redone (a ``Changes``).
    changed = pyqtSignal(object)
    #: The scenario clock moved (epoch milliseconds).
    timeChanged = pyqtSignal(int)
    #: The clock started, or stopped, moving continuously (playback, timeline scrubbing).
    timeAnimationChanged = pyqtSignal(bool)
    selectionChanged = pyqtSignal()
    #: The track waypoints picked on the map changed (``selected_waypoints``).
    waypointSelectionChanged = pyqtSignal()
    #: The clock was sent to this scenario event; the map moves to its location.
    scenarioEventVisited = pyqtSignal(object)
    dirtyChanged = pyqtSignal(bool)
    #: The file just opened has a newer recovery draft with work the file lacks: the
    #: draft's meta (``scenarioId``, ``name``, ``filePath``, ``savedAt``), to offer.
    draftFound = pyqtSignal(dict)
    #: Position or hierarchy recording was switched on or off.
    recordingChanged = pyqtSignal()
    #: Something asked for a control measure's shape to be edited (an id), or for the
    #: open edit to close ("").
    controlMeasureEditRequested = pyqtSignal(str)
    #: A control measure's shape edit opened or closed (``control_measure_edit_id``).
    controlMeasureEditChanged = pyqtSignal()
    #: The shape edit's "Move labels" was switched.
    controlMeasureLabelDragChanged = pyqtSignal(bool)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.store: ScenarioStore | None = None
        self.file_path = ""
        self.saved_revision = 0
        # The scenario as opened and as last saved (io.ts's baselines), to revert to; the
        # same object until a save tells them apart.
        self.opened_scenario: dict | None = None
        self.saved_scenario: dict | None = None
        self.selected_unit_ids: list[str] = []
        self.active_unit_id = ""
        # Where "Add unit" puts new units: the last clicked unit, group or side.
        self.active_parent_id = ""
        self.active_event_id = ""
        # Ids of the timeline entries whose waypoints are picked on the map, for Delete.
        self.selected_waypoints: set[str] = set()
        # Features picked in the Layers tab; picking one drops the unit selection, and
        # picking a unit drops these, so the details show what was picked last.
        self.selected_feature_ids: list[str] = []
        self.active_feature_id = ""
        # The overlay layer new features go into (ORBAT Mapper's active layer).
        self.active_layer_id = ""
        # The style drawn features take: the last one set in a feature's Style tab
        # (ORBAT Mapper's currentDrawStyle).
        self.draw_style: dict = {}
        # The Rec control. ORBAT Mapper's defaults, not persisted.
        self.record_position = True
        self.record_hierarchy = False
        # The draw toolbar's "Record feature geometry": a reshaped feature takes its new
        # shape from the current time on instead of for good.
        self.record_geometry = False
        # The draw toolbar's Snap: drawn points and dragged vertices go to the nearest
        # drawn vertex or edge within reach.
        self.snap = False
        # The control measure whose shape is being edited, and whether its labels can be
        # dragged, which lasts from one edit to the next as in the web app.
        self.control_measure_edit_id = ""
        self.control_measure_label_drag = False
        # The last clock moves, (started, seconds taken), for the development profiler.
        self.time_moves: deque[tuple[float, float]] = deque(maxlen=1000)
        # What moves the clock continuously now, "playback" or "timeline".
        self._time_movers: set[str] = set()
        #: The editor's font_lock.RefreshHold; None outside QGIS, where nothing renders.
        self.refresh_hold = None
        # Recovery drafts (recovery.py): unsaved work written to the QGIS profile a moment
        # after the last edit. The folder is None until first used, so a session made
        # outside QGIS (tests) touches no disk.
        self._drafts: recovery.DraftStore | None = None
        self._draft_timer = QTimer(self)
        self._draft_timer.setSingleShot(True)
        self._draft_timer.timeout.connect(self._write_draft)
        self._draft_cost = 0.0
        self._draft_waiting_since: float | None = None
        self._has_draft = False
        #: The open scenario was decrypted from an encrypted one: it gets no draft.
        self.confidential = False
        # When the user last edited, selected or moved the clock, for the draft's timing.
        self._last_activity = 0.0
        self._trim_timer = QTimer(self)
        self._trim_timer.setInterval(HEAP_TRIM_MS)
        self._trim_timer.timeout.connect(self._trim_heap)
        self._trim_timer.start()
        self.selectionChanged.connect(self._note_activity)
        self.timeChanged.connect(self._note_activity)
        self.changed.connect(self._note_activity)

    def edit_control_measure(self, measure_id: str) -> None:
        """Open a shape edit on ``measure_id``, or close the open one, keeping its work,
        with ""."""
        self.controlMeasureEditRequested.emit(measure_id)

    def set_control_measure_label_drag(self, on: bool) -> None:
        if on != self.control_measure_label_drag:
            self.control_measure_label_drag = on
            self.controlMeasureLabelDragChanged.emit(on)

    # -- opening and saving -----------------------------------------------------

    @property
    def is_open(self) -> bool:
        return self.store is not None

    def new_scenario(self) -> None:
        zone = bytes(QTimeZone.systemTimeZoneId()).decode() or None
        self.open_scenario(codec.empty_scenario(time_zone=zone))

    def open_file(self, path: str) -> None:
        """Open an ORBAT Mapper scenario file. Raises ``ScenarioError`` with a message
        meant for the user when the file is not a readable scenario."""
        scenario = load_scenario(path)
        self._replace(ScenarioStore.from_scenario(copy.deepcopy(scenario)), path, scenario)
        self._offer_draft(path)

    # -- recovery drafts ----------------------------------------------------------

    @property
    def drafts(self) -> recovery.DraftStore:
        if self._drafts is None:
            self._drafts = recovery.DraftStore(recovery.default_folder())
        return self._drafts

    def _note_activity(self, *_arguments) -> None:
        self._last_activity = time.monotonic()

    def _trim_heap(self) -> None:
        """Every few minutes, and a moment after a scenario is replaced: unused memory
        back to the system, if the user is not in the middle of something."""
        if self.time_animation or time.monotonic() - self._last_activity < HEAP_TRIM_QUIET_S:
            QTimer.singleShot(int(HEAP_TRIM_QUIET_S * 1000), self._trim_heap_if_quiet)
            return
        heap.trim()

    def _trim_heap_if_quiet(self) -> None:
        if not self.time_animation and time.monotonic() - self._last_activity >= HEAP_TRIM_QUIET_S:
            heap.trim()

    def _schedule_draft(self) -> None:
        """After an edit: a draft a moment from now, or none when the edit (an undo) took
        the scenario back to what is saved."""
        if not self.is_dirty:
            self._draft_timer.stop()
            self._draft_waiting_since = None
            self._drop_draft()
            return
        now = time.monotonic()
        if self._draft_waiting_since is None:
            self._draft_waiting_since = now
        # Each edit puts the draft off a little, but steady editing not for ever.
        if not self._draft_timer.isActive() or now - self._draft_waiting_since < recovery.DRAFT_MAX_WAIT_S:
            self._draft_timer.start(recovery.next_delay_ms(self._draft_cost))

    def _write_draft(self) -> None:
        if self.store is None or not self.is_dirty or self.confidential:
            return
        if self.time_animation or self.drafts.busy:
            # Not in the middle of playback or a scrub, nor over a draft still being written.
            self._draft_timer.start(1000)
            return
        now = time.monotonic()
        waited = now - (self._draft_waiting_since or now)
        if now - self._last_activity < recovery.DRAFT_QUIET_S and waited < recovery.DRAFT_MAX_WAIT_S:
            # In the middle of work: wait for a pause, though not for ever.
            self._draft_timer.start(500)
            return
        started = time.perf_counter()
        scenario = self.store.to_scenario()
        # The export, and the encoding of the last one, which holds the interpreter too.
        self._draft_cost = time.perf_counter() - started + self.drafts.last_encode_s
        self._draft_waiting_since = None
        if not self._has_draft and not self._clear_of_foreign_draft(scenario["id"]):
            return
        self.drafts.write(scenario, self.file_path)
        self._has_draft = True

    def _clear_of_foreign_draft(self, scenario_id: str) -> bool:
        """Before this session's first draft of a scenario: one already there is someone's
        unanswered work and is set aside. False when it could not be moved, in which
        case nothing is written over it."""
        if not self.drafts.exists(scenario_id):
            return True
        self.drafts.set_aside(scenario_id)
        return not self.drafts.exists(scenario_id)

    def flush_draft(self) -> None:
        """The pending draft written now and waited for: before QGIS closes."""
        if self._draft_timer.isActive():
            self._draft_timer.stop()
            if self.store is not None and self.is_dirty and not self.confidential:
                self.drafts.wait()
                if self._has_draft or self._clear_of_foreign_draft(self.store.state.id):
                    self.drafts.write(self.store.to_scenario(), self.file_path, wait=True)
                    self._has_draft = True
        elif self._drafts is not None:
            self._drafts.wait()

    def _drop_draft(self) -> None:
        """The draft of the work in hand goes; those set aside for an offer stay."""
        if self._has_draft and self.store is not None:
            self.drafts.remove(self.store.state.id)
        self._has_draft = False
        self._draft_waiting_since = None

    def set_aside_left_drafts(self, scenario_id: str | None = None) -> list[dict]:
        """Drafts that an earlier session left (of one scenario, or of all), each set
        aside so that nothing written from now on can go over it: the metas to offer.
        The open scenario's own draft is not one of them."""
        own = self.store.state.id if self.store is not None and self._has_draft else None
        kept = []
        for meta in self.drafts.drafts(scenario_id):
            if meta.get("offered"):
                kept.append(meta)
            elif meta.get("scenarioId") != own:
                moved = self.drafts.set_aside(meta.get("scenarioId") or "")
                if moved is not None:
                    kept.append(moved)
        return kept

    def _offer_draft(self, path: str) -> None:
        """getNewerDraft: after opening a file, each draft of its scenario that holds
        other work than the file. One that holds the same is stale and goes. One older
        than the file is offered all the same, and says so: a sync or a copy can touch a
        file without anyone having saved the work in the draft."""
        scenario_id = self.store.state.id
        try:
            written = os.path.getmtime(path) * 1000
        except OSError:
            written = 0
        current = None
        for meta in self.set_aside_left_drafts(scenario_id):
            draft = self.drafts.load(scenario_id, meta["offered"])
            if draft is None:
                continue
            if current is None:
                current = self.store.to_scenario()
            if recovery.same_work(draft, current):
                self.drafts.remove(scenario_id, meta["offered"])
                continue
            self.draftFound.emit({**meta, "olderThanFile": (meta.get("savedAt") or 0) < written})

    def restore_draft(self, scenario_id: str, offered: int | None = None) -> bool:
        """A draft opened as the scenario, unsaved, over the file it belongs to when that
        still exists: the one set aside at ``offered``, or without it the scenario's
        newest. It becomes the draft of the work in hand, and the set-aside copy goes
        once that is on disk."""
        if offered is None:
            # Whatever is there for this scenario is set aside first, the newest taken.
            metas = self.set_aside_left_drafts(scenario_id)
            offered = metas[0]["offered"] if metas else None
        meta = self.drafts.draft(scenario_id, offered) if offered else None
        draft = self.drafts.load(scenario_id, offered) if offered else None
        if meta is None or draft is None:
            return False
        path = meta.get("filePath") or ""
        same_file = bool(path) and path == self.file_path and self.store is not None
        baselines = (self.opened_scenario, self.saved_scenario) if same_file else (None, None)
        self._replace(ScenarioStore.from_scenario(load_scenario(draft)), path if os.path.exists(path) else "", None)
        self.opened_scenario, self.saved_scenario = baselines
        self.saved_revision = -1
        # A draft still there is not this session's (that one went with what was open).
        if self._clear_of_foreign_draft(scenario_id):
            self.drafts.write(draft, path, wait=True)
            if self.drafts.exists(scenario_id):
                self.drafts.remove(scenario_id, offered)
                self._has_draft = True
        self.dirtyChanged.emit(True)
        return True

    def discard_draft(self, scenario_id: str, offered: int | None = None) -> None:
        """Delete a draft: the one set aside at ``offered``; without it the scenario's
        newest set-aside one, or failing that the draft of the work in hand."""
        if offered is None:
            kept = [meta for meta in self.drafts.drafts(scenario_id) if meta.get("offered")]
            offered = kept[0]["offered"] if kept else None
        self.drafts.remove(scenario_id, offered)
        if offered is None and self.store is not None and self.store.state.id == scenario_id:
            self._has_draft = False

    def open_scenario(self, scenario: dict, confidential: bool = False) -> None:
        """Open a scenario that has no file of its own. ``confidential`` says it came out
        of an encrypted one: no recovery draft of it is written, which would put its
        content on disk in the clear."""
        scenario = load_scenario(scenario)
        self._replace(ScenarioStore.from_scenario(copy.deepcopy(scenario)), "", scenario)
        self.confidential = confidential

    @property
    def has_saved_baseline(self) -> bool:
        return self.saved_scenario is not None

    @property
    def has_distinct_opened_baseline(self) -> bool:
        """The scenario was saved since it was opened, so there are two states to go back to."""
        return self.opened_scenario is not None and self.saved_scenario is not self.opened_scenario

    def revert_to_saved(self) -> bool:
        """revertToSaved: the scenario as last saved (or opened), nothing left to undo."""
        return self._reopen(self.saved_scenario, dirty=False)

    def restore_opened(self) -> bool:
        """restoreLoadedBaseline: the scenario as opened, unsaved again when it was saved since."""
        return self._reopen(self.opened_scenario, dirty=self.has_distinct_opened_baseline)

    def _reopen(self, scenario: dict | None, dirty: bool) -> bool:
        if scenario is None:
            return False
        opened, saved, confidential = self.opened_scenario, self.saved_scenario, self.confidential
        self._replace(ScenarioStore.from_scenario(load_scenario(copy.deepcopy(scenario))), self.file_path, None)
        self.opened_scenario, self.saved_scenario = opened, saved
        # Still the decrypted scenario it was: still no draft of it.
        self.confidential = confidential
        if dirty:
            self.saved_revision = -1
            self.dirtyChanged.emit(True)
        return True

    def duplicate(self) -> None:
        """duplicateScenario: the scenario again as a new, unsaved one called "(copy)"."""
        scenario = self.store.to_scenario()
        scenario.update({"id": codec.new_id(), "name": f"{scenario.get('name') or ''} (copy)"})
        scenario.pop("meta", None)
        # A copy of a decrypted scenario is as confidential as the original.
        self.open_scenario(scenario, confidential=self.confidential)

    def save_file(self, path: str = "") -> str:
        """The scenario written to ``path`` (the open file's by default). Written beside
        the file first and moved over it, so a full disk or a crash in the middle leaves
        the old file whole."""
        path = path or self.file_path
        scenario = self.store.to_scenario()
        # Through a link to the file itself, which the swap would otherwise replace
        # with a plain file, leaving what the link pointed at as it was.
        target = os.path.realpath(path)
        partial = f"{target}.saving"
        try:
            with open(partial, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(scenario, indent=2, ensure_ascii=False))
                handle.flush()
                os.fsync(handle.fileno())
            if os.path.exists(target):
                # The file keeps who may read it; a new file would take the defaults.
                with contextlib.suppress(OSError):
                    shutil.copymode(target, partial)
            os.replace(partial, target)
        except BaseException:
            with contextlib.suppress(OSError):
                os.remove(partial)
            raise
        self.file_path = path
        self.saved_revision = self.store.revision
        self.saved_scenario = scenario
        self._draft_timer.stop()
        self._drop_draft()
        self.dirtyChanged.emit(False)
        return path

    def to_json(self) -> str:
        return json.dumps(self.store.to_scenario(), indent=2, ensure_ascii=False)

    @property
    def is_dirty(self) -> bool:
        return self.store is not None and self.store.revision != self.saved_revision

    def _replace(self, store: ScenarioStore, path: str, baseline: dict | None) -> None:
        # Another scenario takes this one's place: its unsaved changes were dropped on
        # purpose (the editor asks first), so its draft goes with them.
        self._draft_timer.stop()
        self._drop_draft()
        self.confidential = False
        if self.store is not None:
            self.store.unsubscribe(self._on_store_changed)
        self.store = store
        self.file_path = path
        self.saved_revision = store.revision
        self.opened_scenario = self.saved_scenario = baseline
        self.selected_unit_ids = []
        self.active_unit_id = ""
        self.active_parent_id = ""
        self.active_event_id = ""
        self.selected_waypoints = set()
        self.selected_feature_ids = []
        self.active_feature_id = ""
        self.active_layer_id = ""
        symbols.use_custom_symbols(store.state.custom_symbol_map)
        store.subscribe(self._on_store_changed)
        store.on_scenario_event_visited(self.scenarioEventVisited.emit)
        self.scenarioReplaced.emit()
        self.dirtyChanged.emit(False)
        # The scenario that went was most of what the process held.
        QTimer.singleShot(5000, self._trim_heap_if_quiet)

    def _on_store_changed(self, changes: Changes) -> None:
        if changes.time:
            self.timeChanged.emit(self.store.state.current_time)
            return
        units = self.store.state.unit_map
        kept = [unit_id for unit_id in self.selected_unit_ids if unit_id in units]
        selection_lost = kept != self.selected_unit_ids or bool(
            self.active_unit_id and self.active_unit_id not in units
        )
        self.selected_unit_ids = kept
        if self.active_unit_id not in units:
            self.active_unit_id = ""
        if self.active_event_id and self.active_event_id not in self.store.state.event_map:
            self.active_event_id = ""
        features = self.store.state.layer_item_map
        kept_features = [feature_id for feature_id in self.selected_feature_ids if feature_id in features]
        if kept_features != self.selected_feature_ids or (
            self.active_feature_id and self.active_feature_id not in features
        ):
            selection_lost = True
            self.selected_feature_ids = kept_features
            if self.active_feature_id not in features:
                self.active_feature_id = kept_features[-1] if kept_features else ""
        if self.active_layer_id and self.active_layer_id not in self.store.state.layer_stack_map:
            self.active_layer_id = ""
        if changes.catalogs or changes.everything:
            symbols.use_custom_symbols(self.store.state.custom_symbol_map)
        self.changed.emit(changes)
        self.dirtyChanged.emit(self.is_dirty)
        self._schedule_draft()
        if selection_lost:
            self.selectionChanged.emit()

    # -- selection ----------------------------------------------------------------

    def select_unit(self, unit_id: str, toggle: bool = False) -> None:
        """A plain click makes the unit active and the only selection; ``toggle``
        (Shift or Ctrl) adds it to or removes it from the selection."""
        if toggle:
            if unit_id in self.selected_unit_ids:
                self.selected_unit_ids = [u for u in self.selected_unit_ids if u != unit_id]
                if self.active_unit_id == unit_id:
                    self.active_unit_id = self.selected_unit_ids[-1] if self.selected_unit_ids else ""
            else:
                self.selected_unit_ids = [*self.selected_unit_ids, unit_id]
                self.active_unit_id = unit_id
        else:
            self.selected_unit_ids = [unit_id]
            self.active_unit_id = unit_id
        if self.active_unit_id:
            self.active_parent_id = self.active_unit_id
        self.active_event_id = ""
        self._drop_features()
        self.selectionChanged.emit()

    def select_units(self, unit_ids: list[str]) -> None:
        self.selected_unit_ids = [u for u in unit_ids if u in self.store.state.unit_map]
        self.active_unit_id = self.selected_unit_ids[0] if self.selected_unit_ids else ""
        self.active_event_id = ""
        self._drop_features()
        self.selectionChanged.emit()

    def select_feature(self, feature_id: str, toggle: bool = False) -> None:
        """A feature picked in the Layers tab becomes the active and only selected one, or
        with ``toggle`` (Ctrl) joins or leaves the selection."""
        if toggle and feature_id in self.selected_feature_ids:
            self.selected_feature_ids = [f for f in self.selected_feature_ids if f != feature_id]
            if self.active_feature_id == feature_id:
                self.active_feature_id = self.selected_feature_ids[-1] if self.selected_feature_ids else ""
        else:
            self.selected_feature_ids = [*self.selected_feature_ids, feature_id] if toggle else [feature_id]
            self.active_feature_id = feature_id
        self._drop_units_and_event()
        self.selectionChanged.emit()

    def select_features(self, feature_ids: list[str]) -> None:
        """Features picked together, as Shift+click picks a range; the last is active."""
        features = self.store.state.layer_item_map
        self.selected_feature_ids = [f for f in feature_ids if f in features]
        self.active_feature_id = self.selected_feature_ids[-1] if self.selected_feature_ids else ""
        self._drop_units_and_event()
        self.selectionChanged.emit()

    def set_active_layer(self, layer_id: str) -> None:
        self.active_layer_id = layer_id

    def _drop_features(self) -> None:
        self.selected_feature_ids = []
        self.active_feature_id = ""

    def _drop_units_and_event(self) -> None:
        self.selected_unit_ids = []
        self.active_unit_id = ""
        self.active_event_id = ""

    def set_active_parent(self, entity_id: str) -> None:
        self.active_parent_id = entity_id

    def select_event(self, event_id: str) -> None:
        self.selected_unit_ids = []
        self.active_unit_id = ""
        self.active_event_id = event_id
        self._drop_features()
        self.selectionChanged.emit()

    def clear_selection(self) -> None:
        if not (self.selected_unit_ids or self.active_unit_id or self.active_event_id or self.selected_feature_ids):
            return
        self._drop_units_and_event()
        self._drop_features()
        self.selectionChanged.emit()

    def toggle_waypoint(self, entry_id: str) -> None:
        self.selected_waypoints ^= {entry_id}
        self.waypointSelectionChanged.emit()

    def clear_waypoints(self) -> None:
        if self.selected_waypoints:
            self.selected_waypoints = set()
            self.waypointSelectionChanged.emit()

    def set_recording(self, position: bool | None = None, hierarchy: bool | None = None) -> None:
        if position is not None:
            self.record_position = position
        if hierarchy is not None:
            self.record_hierarchy = hierarchy
        self.recordingChanged.emit()

    # -- time -------------------------------------------------------------------------

    @property
    def time_animation(self) -> bool:
        return bool(self._time_movers)

    def set_time_animation(self, mover: str, active: bool) -> None:
        """``mover`` started or stopped moving the clock continuously; the map draws the
        units as sprites while anything does (see unit_sprites)."""
        before = self.time_animation
        if active:
            self._time_movers.add(mover)
        else:
            self._time_movers.discard(mover)
        if self.time_animation != before:
            self.timeAnimationChanged.emit(self.time_animation)

    def refresh_between_renders(self, refresh) -> None:
        """Run a panel's ``refresh`` (a bound method, so that asking twice runs it once)
        for a clock that is moving: now, or once the map has finished rendering when it
        is rendering. Drawing text during a render stalls playback (font_lock.py)."""
        if self.refresh_hold is None or not self.refresh_hold.hold(refresh):
            refresh()

    def set_time(self, timestamp: int) -> None:
        started = time.monotonic()
        self.store.set_current_time(timestamp)
        # For the development profiler: when the clock moved and how long the move took,
        # every panel's and layer's refresh included.
        self.time_moves.append((started, time.monotonic() - started))

    def time_zone(self) -> QTimeZone:
        zone = QTimeZone(resolve_time_zone(self.store.state.info.get("timeZone") or "UTC").encode())
        return zone if zone.isValid() else QTimeZone(b"UTC")

    def scenario_datetime(self, timestamp: int) -> QDateTime:
        return QDateTime.fromMSecsSinceEpoch(int(timestamp), self.time_zone())

    def format_time(self, timestamp: int, style: str = "medium") -> str:
        """The time as the display settings' scenario format writes it ("medium", by
        default ``Mar 11, 1982, 10:00 AM``) or the map format ("short", by default
        ``3/11/82, 10:00 AM``), in the scenario's time zone."""
        key = Settings.TRACK_TIME_FORMAT if style == "short" else Settings.SCENARIO_TIME_FORMAT
        return time_formats.format_moment(timestamp, self._zone_name(), time_formats.load(key))

    def format_date(self, timestamp: int) -> str:
        return time_formats.format_moment(
            timestamp, self._zone_name(), time_formats.load(Settings.SCENARIO_TIME_FORMAT), date_only=True
        )

    def _zone_name(self) -> str:
        return resolve_time_zone(self.store.state.info.get("timeZone") or "UTC")

    def format_pattern(self, timestamp: int, pattern: str) -> str:
        """``timestamp`` in the scenario's zone with a Qt date pattern, in US English
        like ORBAT Mapper's default browser locale."""
        return QLocale(QLocale.Language.English, QLocale.Country.UnitedStates).toString(
            self.scenario_datetime(timestamp), pattern
        )
