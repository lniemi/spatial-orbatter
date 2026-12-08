"""The Import data dialog's step for spreadsheets (CSV, TSV and XLSX): ImportGenericStep.
Columns are mapped to unit fields, guessed as the web app guesses them, and the rows
either become new units under a parent unit, in the hierarchy a parent id column gives, or
update the scenario's units matched by id or name. The rules are plugin.scenario.spreadsheet's."""

from __future__ import annotations

from typing import TYPE_CHECKING

from qgis.core import Qgis
from qgis.PyQt.QtCore import QSize, Qt
from qgis.PyQt.QtGui import QColor, QFont, QIcon, QPainter, QPalette, QPixmap
from qgis.PyQt.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qgis.utils import iface

from plugin.editor import symbols
from plugin.editor.export_dialog import root_unit_combo
from plugin.editor.feature_stats import format_position
from plugin.editor.style import PanelColors, font
from plugin.scenario import sheets, spreadsheet
from plugin.scenario.exports import _js_string

if TYPE_CHECKING:
    from plugin.editor.session import ScenarioSession

MODES = (("add-units", "Add units"), ("update-units", "Update existing"))
COORDINATE_MODES = (("none", "No position"), ("separate", "Lat/Lon columns"), ("combined", "Single column"))
COORDINATE_FORMATS = (
    ("LatLon", "Lat, Lon"),
    ("LonLat", "Lon, Lat"),
    ("MGRS", "MGRS"),
    ("DMS", "DMS"),
    ("JSON", "JSON array [lon, lat]"),
)
LABELS = {value: label for value, label, _aliases, _help in spreadsheet.FIELDS}
HELP = {value: help_text for value, _label, _aliases, help_text in spreadsheet.FIELDS}


def _cell(value) -> str:
    return "" if value is None else _js_string(value)


class _ModeCard(QFrame):
    """An import mode as the web app's cards show it: the title, then the radio on the
    right, outlined on the alternate base once chosen. A click anywhere chooses it."""

    def __init__(self, label: str, colors: PanelColors) -> None:
        super().__init__()
        self.setObjectName("ModeCard")
        self.colors = colors
        self.radio = QRadioButton()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        text = QLabel(label)
        text.setFont(font(self.font(), 14, QFont.Weight.Medium))
        layout.addWidget(text, 1)
        layout.addWidget(self.radio)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.radio.toggled.connect(self._restyle)
        self._restyle(False)

    def mousePressEvent(self, event) -> None:
        self.radio.setChecked(True)

    def _restyle(self, chosen: bool) -> None:
        border = (self.colors.text if chosen else self.colors.border).name()
        ground = self.palette().color(QPalette.ColorRole.AlternateBase if chosen else QPalette.ColorRole.Base).name()
        self.setStyleSheet(f"#ModeCard {{ border: 1px solid {border}; border-radius: 6px; background: {ground}; }}")


class SpreadsheetImportStep(QWidget):
    def __init__(self, session: ScenarioSession, workbook: sheets.Workbook, colors: PanelColors, action: QPushButton):
        super().__init__()
        self.session = session
        self.workbook = workbook
        self.colors = colors
        self.action = action
        self.mode = "add-units"
        self.id_mode = "autogenerate"
        self.match_mode = "id"
        self.match_field: str | None = None
        self.time_mode = "current"
        events = [session.store.state.event_map[event_id] for event_id in session.store.state.events]
        self.events = sorted(events, key=lambda event: event.get("startTime") or 0)
        self.event_id = self.events[0]["id"] if self.events else None
        #: Each mode's own mappings, kept while the other mode is shown (the web app's saved mappings).
        self.saved: dict[str, dict | None] = {"add-units": None, "update-units": None}
        self.mapped: list[dict] = []
        self.tree: list[dict] = []
        self.results: list[dict] = []
        self._updating = False
        self._combos: dict[str, QComboBox] = {}
        body = QHBoxLayout(self)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(24)
        body.addWidget(self._sidebar())
        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.VLine)
        divider.setStyleSheet(f"color: {colors.border.name()};")
        body.addWidget(divider)
        body.addWidget(self._main(), 1)
        self._load_sheet(workbook.sheet_names[0])

    # -- building ------------------------------------------------------------------------

    def _heading(self, text: str, size: int = 14, weight=QFont.Weight.Medium) -> QLabel:
        label = QLabel(text)
        label.setFont(font(self.font(), size, weight))
        return label

    def _muted(self, text: str, size: int = 12) -> QLabel:
        label = QLabel(text)
        label.setWordWrap(True)
        label.setFont(font(self.font(), size))
        label.setStyleSheet(f"color: {self.colors.muted_text.name()};")
        return label

    def _section(self, text: str) -> QLabel:
        """The web app's small capitals section labels."""
        label = self._muted(text.upper(), 11)
        label.setFont(font(self.font(), 11, QFont.Weight.DemiBold))
        return label

    def _divider(self) -> QFrame:
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setStyleSheet(f"color: {self.colors.border.name()};")
        return line

    def _field(self, layout: QVBoxLayout, title: str, widget: QWidget, note: str = "") -> QWidget:
        box = QWidget()
        inner = QVBoxLayout(box)
        inner.setContentsMargins(0, 0, 0, 0)
        inner.setSpacing(6)
        inner.addWidget(self._heading(title, 13))
        inner.addWidget(widget)
        if note:
            box.note = self._muted(note)
            inner.addWidget(box.note)
        layout.addWidget(box)
        return box

    def _column_combo(self, key: str, with_none: bool = True) -> QComboBox:
        """A column picker for a mapping: None (unless the web app has none) and the headers."""
        combo = QComboBox()
        combo.setObjectName(f"ImportColumn:{key}")
        combo.with_none = with_none
        combo.currentIndexChanged.connect(lambda _index, key=key, combo=combo: self._column_chosen(key, combo))
        self._combos[key] = combo
        return combo

    def _radios(self, name: str, choices: tuple, vertical: bool, chosen) -> tuple[QWidget, QButtonGroup]:
        box = QWidget()
        layout = QVBoxLayout(box) if vertical else QHBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8 if vertical else 16)
        group = QButtonGroup(box)
        for value, label in choices:
            radio = QRadioButton(label)
            radio.setObjectName(f"{name}:{value}")
            radio.value = value
            group.addButton(radio)
            layout.addWidget(radio)
            if value == chosen:
                radio.setChecked(True)
        if not vertical:
            layout.addStretch(1)
        return box, group

    def _sidebar(self) -> QScrollArea:
        column = QWidget()
        layout = QVBoxLayout(column)
        layout.setContentsMargins(0, 0, 12, 0)
        layout.setSpacing(12)
        layout.addWidget(self._heading("Import Mode"))
        cards = QHBoxLayout()
        cards.setSpacing(12)
        self.modes = QButtonGroup(self)
        for value, label in MODES:
            card = _ModeCard(label, self.colors)
            card.radio.setObjectName(f"ImportMode:{value}")
            card.radio.setChecked(value == self.mode)
            card.radio.toggled.connect(lambda on, value=value: on and self._set_mode(value))
            self.modes.addButton(card.radio)
            cards.addWidget(card)
        layout.addLayout(cards)
        layout.addWidget(self._divider())
        # Add mode: the parent unit.
        self.parent_box = QWidget()
        parent_layout = QVBoxLayout(self.parent_box)
        parent_layout.setContentsMargins(0, 0, 0, 0)
        parent_layout.setSpacing(6)
        parent_layout.addWidget(self._heading("Parent unit", 13))
        self.parent = root_unit_combo(self.session, "ImportParentUnit")
        self.parent.currentIndexChanged.connect(self._recompute)
        parent_layout.addWidget(self.parent)
        layout.addWidget(self.parent_box)
        # Update mode: how rows find their units.
        self.match_box = QWidget()
        match_layout = QVBoxLayout(self.match_box)
        match_layout.setContentsMargins(0, 0, 0, 0)
        match_layout.setSpacing(8)
        match_layout.addWidget(self._section("Match By"))
        radios, self.match_modes = self._radios(
            "ImportMatchBy", (("id", "Unit ID"), ("name", "Unit Name")), False, "id"
        )
        self.match_modes.buttonToggled.connect(lambda button, on: on and self._set_match_mode(button.value))
        match_layout.addWidget(radios)
        self.match_column = QComboBox()
        self.match_column.setObjectName("ImportMatchColumn")
        self.match_column.setPlaceholderText("Select column to match")
        self.match_column.currentIndexChanged.connect(self._match_column_chosen)
        self.match_field_box = self._field(
            match_layout, "Match Column", self.match_column, "Column containing unit IDs to match"
        )
        stats = QFrame()
        stats.setObjectName("ImportMatchStats")
        stats.setStyleSheet(
            f"#ImportMatchStats {{ border: 1px solid {self.colors.border.name()}; border-radius: 6px;"
            f" background: {self.colors.band.name()}; }}"
        )
        stats_layout = QVBoxLayout(stats)
        stats_layout.setContentsMargins(12, 10, 12, 10)
        row = QHBoxLayout()
        row.addWidget(self._muted("Matched units:", 13))
        self.matched_label = QLabel()
        self.matched_label.setObjectName("ImportMatchedCount")
        row.addStretch(1)
        row.addWidget(self.matched_label)
        stats_layout.addLayout(row)
        self.changes_row = QWidget()
        changes = QHBoxLayout(self.changes_row)
        changes.setContentsMargins(0, 0, 0, 0)
        green = "#15803d"
        with_changes = QLabel("With changes:")
        with_changes.setStyleSheet(f"color: {green};")
        changes.addWidget(with_changes)
        changes.addStretch(1)
        self.changes_label = QLabel()
        self.changes_label.setStyleSheet(f"color: {green};")
        changes.addWidget(self.changes_label)
        stats_layout.addWidget(self.changes_row)
        match_layout.addWidget(stats)
        layout.addWidget(self.match_box)
        layout.addWidget(self._divider())
        layout.addWidget(self._heading("Column Mappings", 15, QFont.Weight.DemiBold))
        self.mapping_tabs = QTabWidget()
        self.mapping_tabs.setObjectName("ImportMappingTabs")
        self.mapping_tabs.setDocumentMode(True)
        self.mapping_tabs.addTab(self._core_tab(), "Core")
        self.hierarchy_tab = self._hierarchy_tab()
        self.mapping_tabs.addTab(self.hierarchy_tab, "Hierarchy")
        self.mapping_tabs.addTab(self._location_tab(), "Location")
        layout.addWidget(self.mapping_tabs)
        layout.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidget(column)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFixedWidth(380)
        return scroll

    def _tab_page(self) -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 12, 0, 0)
        layout.setSpacing(12)
        return page, layout

    def _core_tab(self) -> QWidget:
        page, layout = self._tab_page()
        layout.addWidget(self._section("Unit Identification"))
        self._field(layout, "Name Column", self._column_combo("name"), "Required. Display name of the unit.")
        self.id_box = QWidget()
        id_layout = QVBoxLayout(self.id_box)
        id_layout.setContentsMargins(0, 0, 0, 0)
        id_layout.setSpacing(6)
        id_layout.addWidget(self._heading("Unit ID", 13))
        radios, self.id_modes = self._radios(
            "ImportIdMode", (("autogenerate", "Auto"), ("mapped", "From column")), False, self.id_mode
        )
        self.id_modes.buttonToggled.connect(lambda button, on: on and self._set_id_mode(button.value))
        id_layout.addWidget(radios)
        self.id_column = self._column_combo("idField", with_none=False)
        self.id_column.setPlaceholderText("Select ID column")
        id_layout.addWidget(self.id_column)
        layout.addWidget(self.id_box)
        layout.addWidget(self._section("Symbology"))
        layout.addWidget(self._muted("Map columns to construct the SIDC (Symbol ID Code).", 13))
        for key in ("icon", "echelon"):
            self._field(layout, LABELS[key], self._column_combo(key), HELP[key])
        layout.addWidget(self._section("Other Fields"))
        for key in ("shortName", "description", "externalUrl"):
            self._field(layout, LABELS[key], self._column_combo(key))
        return page

    def _hierarchy_tab(self) -> QWidget:
        page, layout = self._tab_page()
        self._field(layout, "Parent ID Column", self._column_combo("parentId"))
        self.parent_match_box = self._field(
            layout,
            "Match Parent By",
            self._column_combo("parentMatchField", with_none=False),
            "Column in this sheet that matches the Parent ID",
        )
        self._combos["parentMatchField"].setPlaceholderText("Select ID column")
        layout.addStretch(1)
        return page

    def _location_tab(self) -> QWidget:
        page, layout = self._tab_page()
        layout.addWidget(self._section("Coordinate Format"))
        radios, self.coordinate_modes = self._radios("ImportCoordinates", COORDINATE_MODES, True, "none")
        self.coordinate_modes.buttonToggled.connect(lambda button, on: on and self._set_coordinate_mode(button.value))
        layout.addWidget(radios)
        self.separate_box = QWidget()
        separate = QVBoxLayout(self.separate_box)
        separate.setContentsMargins(0, 0, 0, 0)
        separate.setSpacing(12)
        self._field(separate, "Latitude", self._column_combo("latitudeField"))
        self._field(separate, "Longitude", self._column_combo("longitudeField"))
        layout.addWidget(self.separate_box)
        self.combined_box = QWidget()
        combined = QVBoxLayout(self.combined_box)
        combined.setContentsMargins(0, 0, 0, 0)
        combined.setSpacing(12)
        self._field(combined, "Coordinate Column", self._column_combo("positionField"))
        self.coordinate_format = QComboBox()
        self.coordinate_format.setObjectName("ImportCoordinateFormat")
        self.coordinate_format.setPlaceholderText("Select format")
        for value, label in COORDINATE_FORMATS:
            self.coordinate_format.addItem(label, value)
        self.coordinate_format.currentIndexChanged.connect(self._format_chosen)
        self._field(combined, "Format", self.coordinate_format)
        layout.addWidget(self.combined_box)
        self.time_box = QWidget()
        time_layout = QVBoxLayout(self.time_box)
        time_layout.setContentsMargins(0, 0, 0, 0)
        time_layout.setSpacing(8)
        time_layout.addWidget(self._divider())
        time_layout.addWidget(self._section("Time"))
        now = self.session.format_time(self.session.store.state.current_time)
        radios, self.time_modes = self._radios(
            "ImportTimeMode", (("current", f"Current time ({now})"), ("event", "Use event")), True, "current"
        )
        self.time_modes.buttonToggled.connect(lambda button, on: on and self._set_time_mode(button.value))
        time_layout.addWidget(radios)
        self.event_combo = QComboBox()
        self.event_combo.setObjectName("ImportEvent")
        for event in self.events:
            self.event_combo.addItem(
                f"{self.session.format_time(event.get('startTime') or 0)} - {event.get('title') or ''}", event["id"]
            )
        self.event_combo.currentIndexChanged.connect(self._event_chosen)
        self.event_box = self._field(time_layout, "Select event", self.event_combo)
        layout.addWidget(self.time_box)
        layout.addStretch(1)
        return page

    def _card(self, title: str) -> tuple[QFrame, QHBoxLayout, QVBoxLayout]:
        """The web app's bordered card: a header row, then its content."""
        card = QFrame()
        card.setObjectName("SheetCard")
        card.setStyleSheet(f"#SheetCard {{ border: 1px solid {self.colors.border.name()}; border-radius: 8px; }}")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(1, 8, 1, 1)
        layout.setSpacing(8)
        header = QHBoxLayout()
        header.setContentsMargins(14, 0, 14, 0)
        heading = self._heading(title, 13)
        card.heading = heading
        header.addWidget(heading)
        header.addStretch(1)
        layout.addLayout(header)
        return card, header, layout

    def _main(self) -> QWidget:
        self.main_tabs = QTabWidget()
        self.main_tabs.setObjectName("ImportMainTabs")
        self.main_tabs.setDocumentMode(True)
        self.rows_label = self._muted("", 12)
        self.rows_label.setWordWrap(False)
        self.main_tabs.setCornerWidget(self.rows_label, Qt.Corner.TopRightCorner)
        preview_page = QWidget()
        preview_layout = QVBoxLayout(preview_page)
        preview_layout.setContentsMargins(0, 12, 0, 0)
        self.preview_card, header, card_layout = self._card("Mapped Units")
        self.preview_note = self._muted("", 12)
        self.preview_note.setWordWrap(False)
        header.addWidget(self.preview_note)
        self.preview = QTreeWidget()
        self.preview.setObjectName("ImportUnitPreview")
        self.preview.setIconSize(QSize(32, 26))
        self.preview.setFrameShape(QFrame.Shape.NoFrame)
        card_layout.addWidget(self.preview, 1)
        preview_layout.addWidget(self.preview_card, 1)
        self.main_tabs.addTab(preview_page, "Unit Preview")
        source_page = QWidget()
        source_layout = QVBoxLayout(source_page)
        source_layout.setContentsMargins(0, 12, 0, 0)
        source_card, header, card_layout = self._card("Raw Source Data")
        header.addWidget(self._muted("Sheet:", 12))
        self.sheet_combo = QComboBox()
        self.sheet_combo.setObjectName("ImportSheet")
        self.sheet_combo.setMinimumWidth(200)
        self.sheet_combo.addItems(self.workbook.sheet_names)
        self.sheet_combo.currentTextChanged.connect(self._load_sheet)
        header.addWidget(self.sheet_combo)
        self.source = QTableWidget()
        self.source.setObjectName("ImportSourceData")
        self.source.setFrameShape(QFrame.Shape.NoFrame)
        self.source.verticalHeader().hide()
        self.source.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        card_layout.addWidget(self.source, 1)
        source_layout.addWidget(source_card, 1)
        self.main_tabs.addTab(source_page, "Source Data")
        return self.main_tabs

    # -- data ------------------------------------------------------------------------------

    def _load_sheet(self, name: str) -> None:
        """A sheet chosen: its rows, and every mapping guessed again from its headers."""
        sheet = self.workbook.sheets.get(name)
        if sheet is None:
            return
        self.rows = sheets.sheet_to_json(sheet)
        self.headers = sheets.sheet_headers(sheet)
        self.generated: dict = {}
        self.mapping = spreadsheet.guess_mapping(self.headers, self.rows)
        self._default_match_field()
        self._fill_source()
        self._show_mapping()

    def _fill_source(self) -> None:
        self.source.clear()
        self.source.setColumnCount(len(self.headers))
        self.source.setHorizontalHeaderLabels(self.headers)
        self.source.setRowCount(len(self.rows))
        for row_index, row in enumerate(self.rows):
            for column, header in enumerate(self.headers):
                self.source.setItem(row_index, column, QTableWidgetItem(_cell(row.get(header))))
        for column in range(len(self.headers)):
            self.source.setColumnWidth(column, 150)
        self.rows_label.setText(f"{len(self.rows)} rows found  ")

    def _show_mapping(self) -> None:
        """Every picker, radio and section set from the mappings, then the preview."""
        self._updating = True
        fields = self.mapping["fields"]
        for key, combo in self._combos.items():
            combo.blockSignals(True)
            combo.clear()
            if combo.with_none:
                combo.addItem("None", None)
            for header in self.headers:
                combo.addItem(header, header)
            value = fields.get(key) if key in fields else self.mapping.get(key)
            index = combo.findData(value) if value is not None else (0 if combo.with_none else -1)
            combo.setCurrentIndex(index)
            combo.blockSignals(False)
        self.match_column.blockSignals(True)
        self.match_column.clear()
        for header in self.headers:
            self.match_column.addItem(header, header)
        self.match_column.setCurrentIndex(self.match_column.findData(self.match_field) if self.match_field else -1)
        self.match_column.blockSignals(False)
        for button in self.coordinate_modes.buttons():
            button.setChecked(button.value == self.mapping["coordinateMode"])
        self.coordinate_format.blockSignals(True)
        self.coordinate_format.setCurrentIndex(
            self.coordinate_format.findData(self.mapping["combinedCoordinateFormat"])
        )
        self.coordinate_format.blockSignals(False)
        self._updating = False
        self._recompute()

    def _column_chosen(self, key: str, combo: QComboBox) -> None:
        if self._updating:
            return
        value = combo.currentData()
        if key in self.mapping["fields"]:
            self.mapping["fields"][key] = value
        else:
            self.mapping[key] = value
        if key == "positionField" and value and self.mapping["coordinateMode"] == "combined":
            # Choosing another coordinate column guesses its format again.
            detected = spreadsheet.coordinates.detect_coordinate_format(
                spreadsheet.coordinate_samples(self.rows, value)
            )
            if detected:
                self.mapping["combinedCoordinateFormat"] = detected
                self.coordinate_format.blockSignals(True)
                self.coordinate_format.setCurrentIndex(self.coordinate_format.findData(detected))
                self.coordinate_format.blockSignals(False)
        if key in ("idField", "name"):
            self._default_match_field()
            self.match_column.blockSignals(True)
            self.match_column.setCurrentIndex(self.match_column.findData(self.match_field) if self.match_field else -1)
            self.match_column.blockSignals(False)
        self._recompute()

    def _format_chosen(self) -> None:
        if not self._updating:
            self.mapping["combinedCoordinateFormat"] = self.coordinate_format.currentData()
            self._recompute()

    def _set_coordinate_mode(self, value: str) -> None:
        if not self._updating:
            self.mapping["coordinateMode"] = value
        self._recompute()

    def _set_id_mode(self, value: str) -> None:
        self.id_mode = value
        self._recompute()

    def _set_time_mode(self, value: str) -> None:
        self.time_mode = value
        self._recompute()

    def _event_chosen(self) -> None:
        self.event_id = self.event_combo.currentData()
        self._recompute()

    def _set_match_mode(self, value: str) -> None:
        self.match_mode = value
        self._default_match_field()
        self._show_mapping()

    def _match_column_chosen(self) -> None:
        self.match_field = self.match_column.currentData()
        self._recompute()

    def _default_match_field(self) -> None:
        """The match column follows the id column, or the name column when matching by
        name; it is never cleared."""
        if self.mode != "update-units":
            return
        if self.match_mode == "id" and self.mapping.get("idField"):
            self.match_field = self.mapping["idField"]
        elif self.match_mode == "name" and self.mapping["fields"].get("name"):
            self.match_field = self.mapping["fields"]["name"]

    def _set_mode(self, mode: str) -> None:
        """Each mode keeps its own column mappings; the first visit to updating starts
        with none mapped and no position."""
        previous, self.mode = self.mode, mode
        self._default_match_field()
        self.saved[previous] = {
            "fields": dict(self.mapping["fields"]),
            "coordinateMode": self.mapping["coordinateMode"],
        }
        if self.saved[mode]:
            self.mapping["fields"] = dict(self.saved[mode]["fields"])
            self.mapping["coordinateMode"] = self.saved[mode]["coordinateMode"]
        elif mode == "update-units":
            self.mapping["fields"] = dict.fromkeys(self.mapping["fields"])
            self.mapping["coordinateMode"] = "none"
        self._show_mapping()

    # -- the preview --------------------------------------------------------------------------

    def _parent_unit(self) -> dict | None:
        return self.session.store.state.unit_map.get(self.parent.currentData())

    def _time(self) -> int | None:
        """When positions take effect: now, or the chosen event's time; none for an event
        choice without events."""
        state = self.session.store.state
        if self.time_mode == "event":
            if not self.event_id:
                return None
            return (state.event_map.get(self.event_id) or {}).get("startTime", state.current_time)
        return state.current_time

    def _update_fields(self) -> list[str]:
        fields = self.mapping["fields"]
        chosen = [
            key
            for key in ("name", "shortName", "sidc", "description", "externalUrl")
            if (fields.get("icon") if key == "sidc" else fields.get(key))
        ]
        return chosen + (["location"] if self.mapping["coordinateMode"] != "none" else [])

    def _recompute(self) -> None:
        if self._updating:
            return
        store = self.session.store
        parent = self._parent_unit()
        side_identity = None
        if parent is not None:
            side, _group, _parents = store.unit_hierarchy(parent["id"])
            side_identity = (side or {}).get("standardIdentity")
        identity = spreadsheet.parent_identity(parent.get("sidc") if parent else None, side_identity)
        options = store.combined_symbol_options(parent["id"]) if parent else None
        self.mapped = spreadsheet.map_rows(self.rows, self.mapping, self.id_mode, identity, options, self.generated)
        self.tree = spreadsheet.hierarchy(
            self.rows, self.mapped, self.mapping["fields"].get("parentId"), self.mapping.get("parentMatchField")
        )
        self.results = []
        if self.mode == "update-units":
            self.results = spreadsheet.match_updates(
                self.rows,
                self.mapped,
                self.match_mode,
                self.match_field,
                self._update_fields(),
                list(store.state.unit_map.values()),
                lambda position: format_position(position) if position else "",
            )
        self._refresh()

    def _refresh(self) -> None:
        adding = self.mode == "add-units"
        coordinate_mode = self.mapping["coordinateMode"]
        self.parent_box.setVisible(adding)
        self.match_box.setVisible(not adding)
        self.id_box.setVisible(adding)
        self.id_column.setVisible(self.id_mode == "mapped")
        hierarchy_index = self.mapping_tabs.indexOf(self.hierarchy_tab)
        self.mapping_tabs.setTabVisible(hierarchy_index, adding)
        self.parent_match_box.setVisible(bool(self.mapping["fields"].get("parentId")))
        self.separate_box.setVisible(coordinate_mode == "separate")
        self.combined_box.setVisible(coordinate_mode == "combined")
        self.time_box.setVisible(coordinate_mode != "none")
        self.event_box.setVisible(self.time_mode == "event")
        self.match_field_box.note.setText(
            f"Column containing {'unit IDs' if self.match_mode == 'id' else 'unit names'} to match"
        )
        matched = [result for result in self.results if result["matched"]]
        changed = [result for result in matched if result["changes"]]
        self.matched_label.setText(f"{len(matched)} / {len(self.rows)}")
        self.changes_label.setText(str(len(changed)))
        self.changes_row.setVisible(bool(changed))
        if adding:
            self._fill_add_preview()
            count = self._valid_rows()
            self.action.setText(f"Import {count} {'unit' if count == 1 else 'units'}")
            fields = self.mapping["fields"]
            self.action.setEnabled(
                bool(fields.get("name"))
                and bool(fields.get("icon") or fields.get("echelon"))
                and not (self.id_mode == "mapped" and not self.mapping.get("idField"))
                and count > 0
            )
        else:
            self._fill_update_preview(matched, changed)
            self.action.setText(f"Update {len(changed)} {'unit' if len(changed) == 1 else 'units'}")
            self.action.setEnabled(
                bool(self.match_field) and bool(self._update_fields()) and bool(matched) and bool(changed)
            )

    def _valid_rows(self) -> int:
        return sum(
            1 for unit in self.mapped if spreadsheet._truthy(unit.get("name")) and spreadsheet._truthy(unit.get("sidc"))
        )

    def _symbol(self, sidc: str, size: int, options: dict | None = None) -> QIcon | None:
        pixmap = symbols.symbol_pixmap(
            sidc, {"size": size, "outlineWidth": 8, **(options or {})}, self.devicePixelRatioF()
        )
        return QIcon(pixmap) if pixmap is not None else None

    def _fill_add_preview(self) -> None:
        """Mapped Units: the hierarchy when a parent id column is mapped, else every row."""
        fields = self.mapping["fields"]
        nested = bool(fields.get("parentId")) and bool(self.tree)
        columns: list[tuple[str, str]] = []
        if fields.get("name"):
            columns.append(("name", "Name"))
        if self.id_mode == "autogenerate" or self.mapping.get("idField"):
            columns.append(("id", "ID"))
        if fields.get("icon") or fields.get("echelon"):
            columns.append(("sidc", "SIDC"))
        columns += [(key, LABELS[key]) for key in ("shortName", "description", "externalUrl") if fields.get(key)]
        if self.mapping["coordinateMode"] != "none":
            columns.append(("_position", "Position"))
        self.preview_card.heading.setText("Mapped Units")
        self.preview_note.setText(f"Showing top {len(self.mapped)} rows")
        tree = self.preview
        tree.clear()
        tree.setColumnCount(max(1, len(columns)))
        tree.setHeaderLabels([title for _key, title in columns] or [""])
        tree.setRootIsDecorated(nested)
        bold = QFont(self.font())
        bold.setWeight(QFont.Weight.DemiBold)

        def add(unit: dict, under, path: set) -> None:
            if id(unit) in path:
                return
            texts = []
            for key, _title in columns:
                value = unit.get(key)
                texts.append(format_position(value) if key == "_position" and value else _cell(value))
            item = QTreeWidgetItem(under, texts)
            for column, (key, _title) in enumerate(columns):
                if key in ("name", "sidc") and unit.get("sidc"):
                    icon = self._symbol(str(unit["sidc"]), 20, unit.get("symbolOptions"))
                    if icon is not None:
                        item.setIcon(column, icon)
                if key == "name" and not unit.get("sidc"):
                    item.setFont(column, bold)
            for child in unit.get("subUnits") or []:
                add(child, item, path | {id(unit)})

        for unit in self.tree if nested else self.mapped:
            add(unit, tree, set())
        tree.expandAll()
        for column, (key, _title) in enumerate(columns):
            tree.setColumnWidth(column, {"name": 300, "id": 120, "_position": 200}.get(key, 150))

    def _transition(self, old: str, new: str) -> QIcon:
        """The web app's SIDC change: the old symbol, an arrow, the new symbol."""
        ratio = self.devicePixelRatioF()
        pictures = [symbols.symbol_pixmap(sidc, {"size": 20}, ratio) for sidc in (old, new)]
        width = 34
        canvas = QPixmap(int((width * 2 + 20) * ratio), int(26 * ratio))
        canvas.setDevicePixelRatio(ratio)
        canvas.fill(Qt.GlobalColor.transparent)
        painter = QPainter(canvas)
        for index, picture in enumerate(pictures):
            if picture is not None:
                size = picture.deviceIndependentSize() if hasattr(picture, "deviceIndependentSize") else picture.size()
                painter.drawPixmap(int(index * (width + 20)), int((26 - size.height()) / 2), picture)
        painter.setPen(QColor(self.colors.muted_text))
        painter.drawText(width, 0, 20, 26, Qt.AlignmentFlag.AlignCenter, "→")
        painter.end()
        return QIcon(canvas)

    def _fill_update_preview(self, matched: list, changed: list) -> None:
        """Update Preview: each matched unit with changes, its old and new values."""
        fields = self.mapping["fields"]
        keys = [
            key
            for key in ("name", "shortName", "sidc", "description", "externalUrl")
            if (fields.get("icon") if key == "sidc" else fields.get(key))
        ]
        time = self._time()
        location = f"Location ({self.session.format_time(time if time is not None else self.session.store.state.current_time)})"
        headers = ["Existing Unit", *(LABELS.get(key, key) for key in keys)]
        if self.mapping["coordinateMode"] != "none":
            headers.append(location)
        self.preview_card.heading.setText("Update Preview")
        self.preview_note.setText(f"{len(matched)} matched, {len(changed)} with changes")
        tree = self.preview
        tree.clear()
        tree.setRootIsDecorated(False)
        tree.setColumnCount(len(headers))
        tree.setHeaderLabels(headers)
        for result in changed:
            existing = result["existing"]
            texts = [existing.get("name") or "—"]
            for key in keys:
                change = result["changes"].get(key)
                if change is None:
                    texts.append("—")
                elif key == "sidc":
                    texts.append("")
                else:
                    texts.append(f'"{_cell(change["old"])}" → "{_cell(change["new"])}"')
            if self.mapping["coordinateMode"] != "none":
                change = result["changes"].get("location")
                texts.append(f"{change['old'] or '(none)'} → {change['new']}" if change else "—")
            item = QTreeWidgetItem(tree, texts)
            if existing.get("sidc"):
                icon = self._symbol(existing["sidc"], 20)
                if icon is not None:
                    item.setIcon(0, icon)
            if "sidc" in keys and result["changes"].get("sidc"):
                change = result["changes"]["sidc"]
                item.setIcon(1 + keys.index("sidc"), self._transition(str(change["old"] or ""), str(change["new"])))
        tree.setIconSize(QSize(88, 26))
        tree.setColumnWidth(0, 200)
        for column in range(1, len(headers)):
            tree.setColumnWidth(column, 280 if column == len(headers) - 1 and location in headers else 180)

    # -- importing ---------------------------------------------------------------------------

    def run(self) -> bool:
        """The import or update as one undo step; False when there is nothing to do, which
        keeps the dialog open."""
        store = self.session.store
        bar = iface.messageBar()
        if self.mode == "update-units":
            changed = [result for result in self.results if result["matched"] and result["changes"]]
            if not changed:
                bar.pushMessage("spatial-orbatter", "No changes to apply.", level=Qgis.Warning, duration=4)
                return False
            time = self._time()
            count = spreadsheet.apply_updates(
                store, changed, self._update_fields(), time if time is not None else store.state.current_time
            )
            bar.pushMessage("spatial-orbatter", f"Successfully updated {count} units.", level=Qgis.Success, duration=3)
            return True
        nested = bool(self.mapping["fields"].get("parentId")) and bool(self.tree)
        roots = self.tree if nested else self.mapped
        if not any(spreadsheet._truthy(unit.get("name")) and spreadsheet._truthy(unit.get("sidc")) for unit in roots):
            bar.pushMessage(
                "spatial-orbatter",
                "No valid units to import. Ensure name and symbol fields are mapped.",
                level=Qgis.Critical,
                duration=6,
            )
            return False
        time = self._time() if self.mapping["coordinateMode"] != "none" else None
        spreadsheet.import_units(store, roots, self.parent.currentData(), time)
        bar.pushMessage(
            "spatial-orbatter", f"Successfully imported {self._valid_rows()} units.", level=Qgis.Success, duration=3
        )
        return True
