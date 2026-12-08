"""ORBAT Mapper's Unit changes panel (TimelineChangesPanel.vue, TimelineChangesList.vue)
as a list: what changes around the current time.

Every timed state of a unit or map item within the chosen window around the clock is a
row: when, who, which side, what changed. Scenario events are listed among them and a
red line marks the present; what is still to come is muted. The chips above the list
hide a kind of change, Trips adds the units under way, Only in map view keeps what
happens in view (or whose unit is in view now), and the filter matches names. A click on
a row goes to its time and picks its unit; a double click also zooms to it.

The web app's other view of the same changes, the lanes with their draggable bars, is
not here.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from qgis.core import QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsCsException, QgsProject
from qgis.PyQt.QtCore import QAbstractTableModel, QModelIndex, QSize, Qt, QTimer, pyqtSignal
from qgis.PyQt.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QTableView,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from qgis.utils import iface

from plugin.editor import symbols
from plugin.editor.style import PanelColors, font
from plugin.scenario import timeline_changes

if TYPE_CHECKING:
    from plugin.editor.session import ScenarioSession

HOUR_MS = 3_600_000
#: (hours either side of the clock, label); the web app opens on a day.
WINDOWS = ((1, "±1 h"), (3, "±3 h"), (12, "±12 h"), (24, "±24 h"), (48, "±2 d"), (168, "±7 d"))
DEFAULT_WINDOW_HOURS = 24
COLUMNS = ("Time", "Unit", "Side", "What changed")
COLUMN_WIDTHS = (150, 220, 160)
#: The list follows a moving clock this often, not every frame.
REFRESH_MS = 200
NOW_COLOR = QColor("#b91c1c")
EVENT_COLOR = QColor("#f59e0b")


def _dot(color: QColor, ratio: float, size: int = 8) -> QIcon:
    pixmap = QPixmap(int(size * ratio), int(size * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawEllipse(0, 0, size, size)
    painter.end()
    return QIcon(pixmap)


class _ChangesModel(QAbstractTableModel):
    """The rows of the list: ("change", change), ("event", event) or ("now", None), in
    time order. Texts are made as rows come into view."""

    def __init__(self, panel: ChangesPanel) -> None:
        super().__init__(panel)
        self.panel = panel
        self.rows: list[tuple[str, dict | None]] = []
        self.now = 0
        self._dots: dict[str, QIcon] = {}

    def set_rows(self, rows: list[tuple[str, dict | None]], now: int) -> None:
        self.beginResetModel()
        self.rows = rows
        self.now = now
        self.endResetModel()

    def rowCount(self, parent: QModelIndex | None = None) -> int:
        return 0 if parent is not None and parent.isValid() else len(self.rows)

    def columnCount(self, parent: QModelIndex | None = None) -> int:
        return 0 if parent is not None and parent.isValid() else len(COLUMNS)

    def headerData(self, section: int, orientation, role: int = Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return COLUMNS[section]
        return None

    def _dot_for(self, key: str, color: QColor) -> QIcon:
        if key not in self._dots:
            self._dots[key] = _dot(color, self.panel.devicePixelRatioF())
        return self._dots[key]

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row() >= len(self.rows):
            return None
        kind, entry = self.rows[index.row()]
        column = index.column()
        panel = self.panel
        if kind == "now":
            if role == Qt.ItemDataRole.DisplayRole and column == 0:
                return "now"
            if role == Qt.ItemDataRole.ForegroundRole:
                return NOW_COLOR
            if role == Qt.ItemDataRole.TextAlignmentRole:
                return int(Qt.AlignmentFlag.AlignCenter)
            return None
        moment = entry["startTime"] if kind == "event" else timeline_changes.shown_time(entry)
        if role == Qt.ItemDataRole.ForegroundRole:
            # What is still to come is muted.
            return panel.colors.muted_text if entry_time(kind, entry) > self.now else None
        if role == Qt.ItemDataRole.BackgroundRole:
            return panel.colors.selected if entry_time(kind, entry) == self.now else None
        if role == Qt.ItemDataRole.ToolTipRole:
            return f"Go to {panel.session.format_time(moment)}"
        if kind == "event":
            if role == Qt.ItemDataRole.DisplayRole:
                return (panel.session.format_time(moment), "Scenario event", "", entry.get("title") or "")[column]
            if role == Qt.ItemDataRole.DecorationRole and column == 3:
                return self._dot_for("event", EVENT_COLOR)
            if role == Qt.ItemDataRole.FontRole and column == 3:
                return font(panel.font(), 12, QFont.Weight.Medium)
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            if column == 0:
                return panel.session.format_time(moment)
            if column == 1:
                return panel.entity_name(entry)
            if column == 2:
                return panel.side_name(entry)
            return panel.what_changed(entry)
        if role == Qt.ItemDataRole.DecorationRole:
            if column == 1:
                return panel.entity_icon(entry)
            if column == 3:
                first = entry["kinds"][0]
                return self._dot_for(first, QColor(timeline_changes.KIND_COLORS[first]))
        return None


def entry_time(kind: str, entry: dict) -> int:
    """Where a row stands in the list: an event at its start, a change at its time (a
    leg under way, at the start of the range it was found for)."""
    return entry["startTime"] if kind == "event" else entry["t"]


class ChangesPanel(QWidget):
    #: A double click on a row: the units, or the map items, to zoom to.
    unitZoomRequested = pyqtSignal(list)
    featureZoomRequested = pyqtSignal(list)
    #: The close button.
    closed = pyqtSignal()

    def __init__(self, session: ScenarioSession, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self.colors = PanelColors(self.palette())
        self.hidden_kinds: set[str] = set()
        self.show_events = True
        self._index: timeline_changes.ChangeIndex | None = None
        self._indexed_for: tuple | None = None
        self._icons: dict[str, QIcon] = {}
        self._kind_buttons: dict[str, QToolButton] = {}
        self._listed: tuple | None = None
        # The row a click went to: its list moves under the pointer when the clock
        # does, so a double click zooms to this one, not to what is there now.
        self._clicked: tuple[str, dict | None] = ("now", None)
        self._hold_until = 0.0
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        top = QHBoxLayout()
        top.setContentsMargins(12, 6, 8, 2)
        top.setSpacing(8)
        title = QLabel("Unit changes")
        title.setFont(font(self.font(), 14, QFont.Weight.DemiBold))
        top.addWidget(title)
        self.window_box = QComboBox()
        self.window_box.setObjectName("ChangesWindow")
        self.window_box.setToolTip("Time window")
        for hours, label in WINDOWS:
            self.window_box.addItem(label, hours)
        self.window_box.setCurrentIndex(self.window_box.findData(DEFAULT_WINDOW_HOURS))
        self.window_box.currentIndexChanged.connect(lambda _index: self.refresh())
        top.addWidget(self.window_box)
        self.trips = QCheckBox("Trips")
        self.trips.setObjectName("ChangesTrips")
        self.trips.setToolTip(
            "Show units travelling between positions: trips under way when the time range starts, "
            "and when trips that start in it arrive."
        )
        self.trips.toggled.connect(lambda _on: self.refresh())
        top.addWidget(self.trips)
        self.only_in_view = QCheckBox("Only in map view")
        self.only_in_view.setObjectName("ChangesOnlyInView")
        self.only_in_view.toggled.connect(lambda _on: self.refresh())
        top.addWidget(self.only_in_view)
        self.range_label = QLabel()
        self.range_label.setObjectName("ChangesRange")
        self.range_label.setStyleSheet(f"color: {self.colors.muted_text.name()};")
        top.addWidget(self.range_label)
        top.addStretch(1)
        close = QToolButton()
        close.setObjectName("ChangesClose")
        close.setAutoRaise(True)
        close.setText("×")
        close.setToolTip("Close")
        close.clicked.connect(self.closed)
        top.addWidget(close)
        layout.addLayout(top)

        second = QHBoxLayout()
        second.setContentsMargins(12, 2, 8, 6)
        second.setSpacing(6)
        self.chips = QHBoxLayout()
        self.chips.setSpacing(4)
        second.addLayout(self.chips)
        second.addStretch(1)
        self.name_filter = QLineEdit()
        self.name_filter.setObjectName("ChangesNameFilter")
        self.name_filter.setPlaceholderText("Filter by name…")
        self.name_filter.setClearButtonEnabled(True)
        self.name_filter.setMaximumWidth(220)
        self.name_filter.textChanged.connect(lambda _text: self.refresh())
        second.addWidget(self.name_filter)
        layout.addLayout(second)

        self.model = _ChangesModel(self)
        self.view = QTableView()
        self.view.setObjectName("ChangesList")
        self.view.setModel(self.model)
        self.view.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.view.setShowGrid(False)
        self.view.setIconSize(QSize(18, 14))
        self.view.setWordWrap(False)
        self.view.verticalHeader().hide()
        self.view.verticalHeader().setDefaultSectionSize(25)
        self.view.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        header = self.view.horizontalHeader()
        header.setStretchLastSection(True)
        header.setHighlightSections(False)
        for column, width in enumerate(COLUMN_WIDTHS):
            header.resizeSection(column, width)
        self.view.clicked.connect(self._jump)
        self.view.doubleClicked.connect(self._zoom)
        layout.addWidget(self.view, 1)

        # TimelineChangesEnd: what the window lacks, and the nearest change either side.
        ends = QHBoxLayout()
        ends.setContentsMargins(12, 3, 8, 3)
        ends.setSpacing(8)
        self.empty_note = QLabel()
        self.empty_note.setStyleSheet(f"color: {self.colors.muted_text.name()};")
        ends.addWidget(self.empty_note)
        self.clear_filters = QToolButton()
        self.clear_filters.setObjectName("ChangesClearFilters")
        self.clear_filters.setText("Clear filters")
        self.clear_filters.setAutoRaise(True)
        self.clear_filters.clicked.connect(self._clear_filters)
        ends.addWidget(self.clear_filters)
        ends.addStretch(1)
        self._ends: dict[str, dict | None] = {"previous": None, "next": None}
        self.end_buttons: dict[str, QToolButton] = {}
        for which, tip in (("previous", "Go to the previous change"), ("next", "Go to the next change")):
            button = QToolButton()
            button.setObjectName(f"ChangesEnd:{which}")
            button.setAutoRaise(True)
            button.setToolTip(tip)
            button.clicked.connect(lambda _checked=False, w=which: self._go_to_end(w))
            ends.addWidget(button)
            self.end_buttons[which] = button
        layout.addLayout(ends)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(REFRESH_MS)
        self._timer.timeout.connect(lambda: session.refresh_between_renders(self.refresh))
        session.scenarioReplaced.connect(self._scenario_replaced)
        session.changed.connect(lambda _changes: self._later())
        session.timeChanged.connect(lambda _t: self._later())
        iface.mapCanvas().extentsChanged.connect(self._view_moved)

    def dispose(self) -> None:
        iface.mapCanvas().extentsChanged.disconnect(self._view_moved)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()

    def _scenario_replaced(self) -> None:
        # Not by the store's address alone: a new store can be given the old one's.
        self._index = None
        self._indexed_for = None
        self._listed = None
        self._hold_until = 0.0
        self._later()

    def _later(self) -> None:
        if self.isVisible() and not self._timer.isActive():
            # With its interval: a start for a hold's remainder would otherwise stay.
            self._timer.start(REFRESH_MS)

    def _view_moved(self) -> None:
        if self.only_in_view.isChecked():
            self._later()

    # -- names and pictures ------------------------------------------------------------

    def entity_name(self, change: dict) -> str:
        state = self.session.store.state
        if change["entityType"] == "unit":
            unit = state.unit_map.get(change["entityId"]) or {}
            return unit.get("name") or ""
        item = state.layer_item_map.get(change["entityId"]) or {}
        return item.get("name") or "Map item"

    def side_name(self, change: dict) -> str:
        if change["entityType"] != "unit":
            return ""
        state = self.session.store.state
        unit = state.unit_map.get(change["entityId"]) or {}
        return (state.side_map.get(unit.get("_sid")) or {}).get("name") or ""

    def entity_icon(self, change: dict) -> QIcon | None:
        if change["entityType"] != "unit":
            return None
        unit = self.session.store.state.unit_map.get(change["entityId"]) or {}
        sidc = (unit.get("_state") or {}).get("sidc") or unit.get("sidc") or ""
        if sidc not in self._icons:
            pixmap = symbols.symbol_pixmap(sidc, {"size": 12}, self.devicePixelRatioF())
            self._icons[sidc] = QIcon(pixmap) if pixmap is not None else QIcon()
        return self._icons[sidc]

    def what_changed(self, change: dict) -> str:
        store = self.session.store
        state = store.state

        def unit_name(unit_id) -> str:
            entity = store.entity(unit_id) or {}
            return entity.get("name") or str(unit_id)

        def status_name(status_id) -> str:
            return (state.unit_status_map.get(status_id) or {}).get("name") or str(status_id)

        parts = [", ".join(timeline_changes.KIND_LABELS[kind] for kind in change["kinds"])]
        if change.get("title"):
            parts.append(change["title"])
        parts += timeline_changes.details(change, unit_name, status_name, self.session.format_time)
        return " · ".join(parts)

    # -- the list ------------------------------------------------------------------------

    def _view_bbox(self) -> tuple[float, float, float, float]:
        canvas = iface.mapCanvas()
        to_degrees = QgsCoordinateTransform(
            canvas.mapSettings().destinationCrs(), QgsCoordinateReferenceSystem("EPSG:4326"), QgsProject.instance()
        )
        try:
            view = to_degrees.transformBoundingBox(canvas.extent())
        except QgsCsException:
            # A view its projection cannot turn into degrees (zoomed out past the
            # world's edge): everything counts as in view.
            return -180.0, -90.0, 180.0, 90.0
        return view.xMinimum(), view.yMinimum(), view.xMaximum(), view.yMaximum()

    def refresh(self) -> None:
        """The changes in the window around the clock, filtered, as the list's rows."""
        store = self.session.store
        if not self.isVisible():
            return
        wait = self._hold_until - time.monotonic()
        if wait > 0:
            # A click has just moved the clock: the rows stay where they are until a
            # second click could have come, or it would land on another row.
            self._timer.start(int(wait * 1000) + 10)
            return
        if store is None:
            self._listed = None
            self.model.set_rows([], 0)
            self.range_label.setText("")
            self._sync_chips({}, 0)
            return
        state = store.state
        indexed_for = (id(store), store.revision)
        if self._index is None or indexed_for != self._indexed_for:
            self._index = timeline_changes.build_index(state)
            self._indexed_for = indexed_for
            self._icons.clear()
        now = state.current_time
        half = int(self.window_box.currentData() or DEFAULT_WINDOW_HOURS) * HOUR_MS
        start, end = now - half, now + half
        trips = self.trips.isChecked()
        changes = timeline_changes.query(self._index, start, end, include_moving=trips)
        if trips:
            changes = timeline_changes.merge_departures(changes)
        events = [state.event_map[event_id] for event_id in state.events if event_id in state.event_map]
        events = [event for event in events if start <= event["startTime"] < end]
        needle = self.name_filter.text().strip().lower()
        bbox = self._view_bbox() if self.only_in_view.isChecked() else None
        # Which rows the list holds: when nothing here changed (the clock moved inside
        # the same changes), only the present line and the muting move.
        listed_for = (
            self._indexed_for,
            tuple(change["id"] for change in changes),
            tuple(event["id"] for event in events),
            needle,
            bbox,
            frozenset(self.hidden_kinds),
            self.show_events,
            now,
            half,
        )
        if listed_for == self._listed:
            return
        self._listed = listed_for

        def current_positions(change: dict) -> list:
            if change["entityType"] == "unit":
                location = ((state.unit_map.get(change["entityId"]) or {}).get("_state") or {}).get("location")
                return [location] if location else []
            item = state.layer_item_map.get(change["entityId"])
            return timeline_changes.item_positions(item) if item else []

        in_scope = []
        for change in changes:
            if needle and needle not in self.entity_name(change).lower():
                continue
            if bbox is not None and not timeline_changes.in_view(change, bbox, current_positions(change)):
                continue
            in_scope.append(change)
        counts = timeline_changes.count_kinds(in_scope)
        listed = [change for change in in_scope if not all(kind in self.hidden_kinds for kind in change["kinds"])]

        def passes(change: dict) -> bool:
            """Whether the filters let a change outside the window through."""
            if all(kind in self.hidden_kinds for kind in change["kinds"]):
                return False
            if needle and needle not in self.entity_name(change).lower():
                return False
            return bbox is None or timeline_changes.in_view(change, bbox, current_positions(change))

        self._ends = {
            "previous": timeline_changes.previous_change(self._index, start, passes),
            "next": timeline_changes.next_change(self._index, end, passes),
        }
        hidden = len(changes) - len(listed)
        if listed:
            self.empty_note.setText("")
        elif hidden:
            self.empty_note.setText(
                ("1 change in this time range is" if hidden == 1 else f"All {hidden} changes in this time range are")
                + " hidden by filters."
            )
        else:
            self.empty_note.setText("No changes in this time range")
        self.clear_filters.setVisible(not listed and bool(hidden))
        for which, label in (("previous", "Previous change"), ("next", "Next change")):
            change = self._ends[which]
            button = self.end_buttons[which]
            button.setVisible(change is not None)
            if change is not None:
                name = self.entity_name(change) or "Unnamed map item"
                button.setText(f"{label}: {self.session.format_time(change['t'], 'short')} · {name}")
        rows: list[tuple[str, dict | None]] = [("change", change) for change in listed]
        if self.show_events:
            rows += [("event", event) for event in events]
            # An event comes before the changes at its time.
            rows.sort(key=lambda row: (entry_time(*row), row[0] != "event"))
        now_row = next((number for number, row in enumerate(rows) if entry_time(*row) > now), len(rows))
        rows.insert(now_row, ("now", None))
        scroll = self.view.verticalScrollBar().value()
        self.view.clearSpans()
        self.model.set_rows(rows, now)
        self.view.setSpan(now_row, 0, 1, len(COLUMNS))
        self.view.verticalScrollBar().setValue(scroll)
        if self._centre_on_now:
            self.view.scrollTo(self.model.index(now_row, 0), QAbstractItemView.ScrollHint.PositionAtCenter)
        self.range_label.setText(
            f"{self.session.format_time(start, 'short')} – {self.session.format_time(end, 'short')}"
            f" · {len(listed)} of {len(changes)}"
        )
        self._sync_chips(counts, len(events))

    #: The present line is brought to the middle on each refresh, as the web app does
    #: when the window follows the clock.
    _centre_on_now = True

    def _sync_chips(self, counts: dict[str, int], events: int) -> None:
        """One chip per kind of change in the range, with its count; a click hides or
        shows that kind. Rebuilt only when the kinds or counts differ."""
        wanted = [(kind, counts[kind]) for kind in timeline_changes.KIND_LABELS if kind in counts]
        if events:
            wanted.append(("events", events))
        signature = (tuple(wanted), frozenset(self.hidden_kinds), self.show_events)
        if signature == getattr(self, "_chips_shown", None):
            return
        self._chips_shown = signature
        while self.chips.count():
            widget = self.chips.takeAt(0).widget()
            if widget is not None:
                widget.deleteLater()
        self._kind_buttons = {}
        ratio = self.devicePixelRatioF()
        for kind, count in wanted:
            is_events = kind == "events"
            shown = self.show_events if is_events else kind not in self.hidden_kinds
            chip = QToolButton()
            chip.setObjectName(f"ChangesKind:{kind}")
            chip.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            chip.setIconSize(QSize(8, 8))
            color = EVENT_COLOR if is_events else QColor(timeline_changes.KIND_COLORS[kind])
            chip.setIcon(_dot(color, ratio))
            chip.setText(f"{'Events' if is_events else timeline_changes.KIND_LABELS[kind]} {count}")
            chip.setToolTip("Hide" if shown else "Show")
            look = font(self.font(), 12)
            look.setStrikeOut(not shown)
            chip.setFont(look)
            chip.setStyleSheet(
                f"QToolButton {{ border: 1px solid {self.colors.border.name()}; border-radius: 9px; padding: 1px 7px;"
                f" color: {(self.colors.text if shown else self.colors.muted_text).name()}; }}"
            )
            chip.clicked.connect(lambda _checked=False, k=kind: self._toggle_kind(k))
            self.chips.addWidget(chip)
            self._kind_buttons[kind] = chip

    def _clear_filters(self) -> None:
        self.hidden_kinds.clear()
        self.only_in_view.setChecked(False)
        self.name_filter.clear()
        self.refresh()

    def _go_to_end(self, which: str) -> None:
        change = self._ends.get(which)
        if change is not None:
            self._go_to(("change", change))

    def _toggle_kind(self, kind: str) -> None:
        if kind == "events":
            self.show_events = not self.show_events
        elif kind in self.hidden_kinds:
            self.hidden_kinds.discard(kind)
        else:
            self.hidden_kinds.add(kind)
        self.refresh()

    # -- going to a row --------------------------------------------------------------------

    def _row(self, index: QModelIndex) -> tuple[str, dict | None]:
        if not index.isValid() or index.row() >= len(self.model.rows):
            return ("now", None)
        return self.model.rows[index.row()]

    def _jump(self, index: QModelIndex) -> None:
        """The clock goes to the row's time and its unit or map item is picked."""
        self._clicked = self._row(index)
        self._hold_until = time.monotonic() + QApplication.doubleClickInterval() / 1000
        self._go_to(self._clicked)

    def _go_to(self, row: tuple[str, dict | None]) -> None:
        kind, entry = row
        session, store = self.session, self.session.store
        if entry is None or store is None:
            return
        if kind == "event":
            store.go_to_scenario_event(entry["id"])
            session.select_event(entry["id"])
            return
        store.set_current_time(timeline_changes.shown_time(entry))
        if entry["entityType"] == "unit":
            if entry["entityId"] in store.state.unit_map:
                session.select_units([entry["entityId"]])
        elif entry["entityId"] in store.state.layer_item_map:
            session.select_feature(entry["entityId"])

    def _zoom(self, _index: QModelIndex) -> None:
        kind, entry = self._clicked
        if kind != "change" or entry is None:
            return
        if entry["entityType"] == "unit":
            self.unitZoomRequested.emit([entry["entityId"]])
        else:
            self.featureZoomRequested.emit([entry["entityId"]])
