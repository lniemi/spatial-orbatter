"""The web app's Export scenario dialog (ExportScenarioModal): a format and its settings,
then the file to write or the clipboard: ORBAT Mapper's own file, GeoJSON, KML, KMZ,
XLSX, CSV/TSV, MilX and the Spatial Illusions ORBAT builder's hierarchy. The choices are
kept for next time, as the web app keeps its exportSettings."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from qgis.core import QgsApplication, QgsSettings
from qgis.PyQt.QtCore import QSize, Qt, QTimer
from qgis.PyQt.QtGui import QBrush, QFont, QIcon, QPalette, QStandardItem, QStandardItemModel
from qgis.PyQt.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from plugin.editor import control_measure_library, symbols
from plugin.editor.control_measure_layers import kmz_label_png
from plugin.editor.style import PanelColors, font
from plugin.editor.symbol_picker import primary_button_style
from plugin.scenario import exports, kml_export
from plugin.ui.responsive_layout import FlowLayout

if TYPE_CHECKING:
    from plugin.editor.session import ScenarioSession

#: formatItems: the value, label, description and file extension of each format.
FORMATS = (
    ("orbatmapper", "ORBAT Mapper", "Native scenario data", "json"),
    ("geojson", "GeoJSON", "Geographic JSON data", "geojson"),
    ("kml", "KML", "Data for Google Earth", "kml"),
    ("kmz", "KMZ", "Compressed KML with unit icons", "kmz"),
    ("xlsx", "XLSX", "Spreadsheet workbook", "xlsx"),
    ("csv", "CSV/TSV", "Delimited tabular data", "csv"),
    ("milx", "MilX", "MilX layers", "milxly"),
    ("unitgenerator", "Spatial Illusions ORBAT builder", "Unit hierarchy data", "json"),
)
#: ExportSettingsGeoJson's switches, with the web app's defaults.
GEOJSON_OPTIONS = (
    ("includeUnits", "Include units", "Units with a location at current scenario time", True),
    ("includeFeatures", "Include scenario features", "", False),
    ("includeId", "Include ID", "", True),
    ("includeIdInProperties", "Include ID in properties", "", False),
)
#: canCopyToClipboard: the binary formats, which Copy does not offer.
UNCOPYABLE = frozenset({"xlsx", "kmz"})
SETTINGS_KEY = "spatial_orbatter/export/settings"


def _remembered() -> dict:
    try:
        return json.loads(QgsSettings().value(SETTINGS_KEY, "{}", type=str) or "{}")
    except ValueError:
        return {}


class ChoiceCard(QFrame):
    """A format as the web app lists it: its name and description with the radio on the
    right, outlined on the alternate base once chosen. A click anywhere chooses it."""

    def __init__(self, label: str, description: str, colors: PanelColors) -> None:
        super().__init__()
        self.setObjectName("FormatCard")
        self.colors = colors
        self.radio = QRadioButton()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        texts = QVBoxLayout()
        texts.setSpacing(4)
        title = QLabel(label)
        title.setFont(font(self.font(), 14, QFont.Weight.Medium))
        note = QLabel(description)
        note.setStyleSheet(f"color: {colors.muted_text.name()};")
        texts.addWidget(title)
        texts.addWidget(note)
        layout.addLayout(texts, 1)
        layout.addWidget(self.radio, 0, Qt.AlignmentFlag.AlignTop)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.radio.toggled.connect(self._restyle)
        self._restyle(False)

    def mousePressEvent(self, event) -> None:
        self.radio.setChecked(True)

    def _restyle(self, chosen: bool) -> None:
        border = (self.colors.text if chosen else self.colors.border).name()
        ground = self.palette().color(QPalette.ColorRole.AlternateBase if chosen else QPalette.ColorRole.Base).name()
        self.setStyleSheet(f"#FormatCard {{ border: 1px solid {border}; border-radius: 6px; background: {ground}; }}")


def root_unit_combo(session: ScenarioSession, name: str) -> QComboBox:
    """useRootUnits as SymbolCodeSelect shows them: each side's and side group's own units
    under its heading, with their symbols, the first unit chosen."""
    combo = QComboBox()
    combo.setObjectName(name)
    combo.setIconSize(QSize(32, 32))
    muted = PanelColors(combo.palette()).muted_text
    model = QStandardItemModel(combo)
    store = session.store
    ratio = combo.devicePixelRatioF()
    first = -1
    for heading_text, units in exports.root_unit_groups(store):
        heading = QStandardItem(heading_text)
        heading.setFlags(Qt.ItemFlag.NoItemFlags)
        heading.setForeground(QBrush(muted))
        heading.setFont(font(combo.font(), 12, QFont.Weight.Normal))
        model.appendRow(heading)
        for unit in units:
            pixmap = symbols.symbol_pixmap(unit["sidc"], symbols.tree_symbol_options(store, unit), ratio)
            item = QStandardItem(QIcon(pixmap) if pixmap is not None else QIcon(), unit.get("name", ""))
            item.setData(unit["id"], Qt.ItemDataRole.UserRole)
            model.appendRow(item)
            first = model.rowCount() - 1 if first < 0 else first
    combo.setModel(model)
    combo.setCurrentIndex(first)
    return combo


class ExportDialog(QDialog):
    def __init__(self, session: ScenarioSession, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self.setWindowTitle("Export scenario")
        self.setObjectName("SpatialOrbatterExportDialog")
        self.colors = PanelColors(self.palette())
        muted = f"color: {self.colors.muted_text.name()};"
        settings = _remembered()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        title = QLabel("Export scenario")
        title.setFont(font(self.font(), 18, QFont.Weight.DemiBold))
        layout.addWidget(title)
        subtitle = QLabel("Export scenario data for use with other software applications and tools")
        subtitle.setStyleSheet(muted)
        layout.addWidget(subtitle)
        layout.addSpacing(12)
        body = QHBoxLayout()
        body.setSpacing(24)
        choices = QVBoxLayout()
        choices.setSpacing(8)
        heading = QLabel("Export Format")
        heading.setFont(font(self.font(), 14, QFont.Weight.Medium))
        choices.addWidget(heading)
        hint = QLabel("Select the format for your exported data")
        hint.setStyleSheet(muted)
        choices.addWidget(hint)
        self.formats = QButtonGroup(self)
        for index, (value, label, description, _extension) in enumerate(FORMATS):
            card = ChoiceCard(label, description, self.colors)
            card.radio.setObjectName(f"ExportFormat:{value}")
            self.formats.addButton(card.radio, index)
            choices.addWidget(card)
        choices.addStretch(1)
        self.keep_open = QCheckBox("Keep dialog open on export")
        self.keep_open.setObjectName("ExportKeepOpen")
        self.keep_open.setChecked(bool(settings.get("keepOpen")))
        choices.addWidget(self.keep_open)
        left = QWidget()
        left.setLayout(choices)
        left.setFixedWidth(320)
        body.addWidget(left)
        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.VLine)
        divider.setStyleSheet(f"color: {self.colors.border.name()};")
        body.addWidget(divider)
        self.pages = QStackedWidget()
        pages = {
            "orbatmapper": self._orbat_mapper_page,
            "geojson": self._geojson_page,
            "kml": self._kml_page,
            # KMZ shows the KML page with its own options added (_chosen).
            "kmz": lambda _settings: QWidget(),
            "xlsx": self._xlsx_page,
            "csv": self._csv_page,
            "milx": self._milx_page,
            "unitgenerator": self._spatial_illusions_page,
        }
        for value, *_rest in FORMATS:
            self.pages.addWidget(pages[value](settings))
        # The web app has one "Include units" and one "Include scenario features" for
        # every format that offers them.
        for key, twin in (
            ("includeUnits", self.milx_units),
            ("includeUnits", self.kml_units),
            ("includeFeatures", self.kml_features),
        ):
            self.switches[key].toggled.connect(twin.setChecked)
            twin.toggled.connect(self.switches[key].setChecked)
        self.location_format.currentIndexChanged.connect(self.xlsx_location_format.setCurrentIndex)
        self.xlsx_location_format.currentIndexChanged.connect(self.location_format.setCurrentIndex)
        body.addWidget(self.pages, 1)
        layout.addLayout(body, 1)
        footer = QHBoxLayout()
        footer.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        footer.addWidget(cancel)
        self.copy = QPushButton(QgsApplication.getThemeIcon("/mActionEditCopy.svg"), "Copy")
        self.copy.setObjectName("ExportDialogCopy")
        self.copy.clicked.connect(self._copy)
        footer.addWidget(self.copy)
        export = QPushButton("Export")
        export.setObjectName("ExportDialogExport")
        export.setStyleSheet(primary_button_style(self.palette()))
        export.setDefault(True)
        export.clicked.connect(self._export)
        footer.addWidget(export)
        layout.addLayout(footer)
        values = [value for value, *_rest in FORMATS]
        chosen = values.index(settings["format"]) if settings.get("format") in values else 0
        self.formats.idToggled.connect(self._chosen)
        self.formats.button(chosen).setChecked(True)
        self._chosen(chosen, True)
        # The web app's modal takes most of the window; the KML page needs the width.
        self.resize(1100, 700)

    def _chosen(self, index: int, on: bool) -> None:
        if not on:
            return
        value = FORMATS[index][0]
        if value in ("kml", "kmz"):
            # One settings page for both, as ExportSettingsKmlKmz; plain KML has only native labels.
            self.pages.setCurrentWidget(self.kml_scroll)
            for widget in self.kmz_only:
                widget.setVisible(value == "kmz")
            self.kml_label_mode.button(1).setEnabled(value == "kmz")
            if value == "kml":
                self.kml_label_mode.button(0).setChecked(True)
        else:
            self.pages.setCurrentIndex(index)
        self.copy.setVisible(value not in UNCOPYABLE)

    # -- option pages ----------------------------------------------------------------------

    @staticmethod
    def _page() -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        return page, layout

    def _field(self, label: str, content: QWidget | QLayout) -> QVBoxLayout:
        """A control as the web app's Field lays one out: its label above it."""
        field = QVBoxLayout()
        field.setSpacing(8)
        title = QLabel(label)
        title.setFont(font(self.font(), 14, QFont.Weight.Medium))
        field.addWidget(title)
        if isinstance(content, QLayout):
            field.addLayout(content)
        else:
            title.setBuddy(content)
            field.addWidget(content)
        return field

    @staticmethod
    def _choices(name: str, choices: tuple, current: str) -> QComboBox:
        box = QComboBox()
        box.setObjectName(name)
        for value, label in choices:
            box.addItem(label, value)
        box.setCurrentIndex(max(box.findData(current), 0))
        return box

    def _orbat_mapper_page(self, _settings: dict) -> QWidget:
        # The ORBAT Mapper file is the whole scenario, as Save scenario writes it.
        whole = QLabel("The whole scenario, as ORBAT Mapper saves it.")
        whole.setAlignment(Qt.AlignmentFlag.AlignTop)
        return whole

    def _geojson_page(self, settings: dict) -> QWidget:
        page = QWidget()
        options = QVBoxLayout(page)
        options.setContentsMargins(0, 0, 0, 0)
        self.switches: dict[str, QCheckBox] = {}
        for key, label, description, default in GEOJSON_OPTIONS:
            box = QCheckBox(label)
            box.setObjectName(f"ExportOption:{key}")
            box.setChecked(bool(settings.get(key, default)))
            options.addWidget(box)
            if description:
                note = QLabel(description)
                note.setStyleSheet(f"color: {self.colors.muted_text.name()}; margin-left: 24px;")
                options.addWidget(note)
            self.switches[key] = box
        options.addStretch(1)
        return page

    def _option(self, name: str, label: str, checked: bool, description: str = "") -> tuple[QWidget, QCheckBox]:
        """A checkbox with the web app's muted description under it."""
        box = QCheckBox(label)
        box.setObjectName(name)
        box.setChecked(checked)
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(2)
        column.addWidget(box)
        if description:
            note = QLabel(description)
            note.setWordWrap(True)
            note.setStyleSheet(f"color: {self.colors.muted_text.name()}; margin-left: 24px;")
            column.addWidget(note)
        return holder, box

    def _radios(self, name: str, choices: tuple, current: str) -> tuple[FlowLayout, QButtonGroup]:
        """A row of radio buttons that wraps when narrow, the chosen one ``current``, their
        ids the choices' order."""
        row = FlowLayout(spacing=16)
        group = QButtonGroup(self)
        for index, (value, label) in enumerate(choices):
            button = QRadioButton(label)
            button.setObjectName(f"{name}:{value}")
            button.setChecked(value == current)
            group.addButton(button, index)
            row.addWidget(button)
        return row, group

    def _scale(
        self, name: str, label: str, span: tuple[float, float], value: float, description: str
    ) -> tuple[QVBoxLayout, QSlider]:
        """A labelled slider in tenths with its value shown as the web app shows it, 1.5x."""
        column = QVBoxLayout()
        column.setSpacing(8)
        head = QHBoxLayout()
        title = QLabel(label)
        title.setFont(font(self.font(), 14, QFont.Weight.Medium))
        shown = QLabel()
        shown.setFont(font(self.font(), 14, QFont.Weight.Medium))
        head.addWidget(title)
        head.addStretch(1)
        head.addWidget(shown)
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setObjectName(name)
        slider.setRange(round(span[0] * 10), round(span[1] * 10))
        slider.valueChanged.connect(lambda tenths: shown.setText(f"{exports._js_number(tenths / 10)}x"))
        slider.setValue(round(value * 10))
        shown.setText(f"{exports._js_number(slider.value() / 10)}x")
        note = QLabel(description)
        note.setStyleSheet(f"color: {self.colors.muted_text.name()};")
        column.addLayout(head)
        column.addWidget(slider)
        column.addWidget(note)
        return column, slider

    def _kml_page(self, settings: dict) -> QWidget:
        """ExportSettingsKmlKmz: what to include, the folders, the label and icon scales (for
        KMZ's styles), and the time: now, an event's, or a folder for each chosen event."""
        session, state = self.session, self.session.store.state
        page, layout = self._page()
        grid = QGridLayout()
        grid.setHorizontalSpacing(32)
        grid.setVerticalSpacing(16)
        holder, self.kml_units = self._option(
            "ExportKmlOption:includeUnits",
            "Include units",
            bool(settings.get("includeUnits", True)),
            "Units with a location at current scenario time",
        )
        grid.addWidget(holder, 0, 0)
        selected, self.kml_selected = self._option(
            "ExportKmlOption:includeSelectedUnitsOnly",
            f"Include selected units only ({len(session.selected_unit_ids)})",
            bool(settings.get("includeSelectedUnitsOnly")),
            "Selected units with a location",
        )
        grid.addWidget(selected, 0, 1)
        self.kml_units.toggled.connect(selected.setVisible)
        selected.setVisible(self.kml_units.isChecked())
        holder, self.kml_features = self._option(
            "ExportKmlOption:includeFeatures", "Include scenario features", bool(settings.get("includeFeatures"))
        )
        grid.addWidget(holder, 1, 0)
        holder, self.kml_short_names = self._option(
            "ExportKmlOption:useShortName", "Use short unit names", bool(settings.get("useShortName", True))
        )
        grid.addWidget(holder, 1, 1)
        icons, self.kmz_icons = self._option(
            "ExportKmzOption:embedIcons",
            "Include unit icons",
            bool(settings.get("embedIcons", True)),
            "Embed icons as images",
        )
        grid.addWidget(icons, 2, 0)
        layout.addLayout(grid)
        modes = dict(kml_export.FOLDER_MODES)
        folders, self.kml_folders = self._radios(
            "ExportKmlFolder",
            kml_export.FOLDER_MODES,
            settings.get("folderMode") if settings.get("folderMode") in modes else "side",
        )
        layout.addLayout(self._field("Folder settings", folders))
        # The web app asks this whenever features are included; plain KML has only native labels.
        labels = QWidget()
        column = QVBoxLayout(labels)
        column.setContentsMargins(0, 0, 0, 0)
        row, self.kml_label_mode = self._radios(
            "ExportKmlLabels",
            (
                ("native", "Native — searchable, always upright"),
                ("rendered", "Rendered — preserve appearance and orientation (KMZ)"),
            ),
            "native",
        )
        self.kml_label_mode.button(1).setEnabled(False)
        column.addLayout(self._field("Control-measure labels", row))
        note = QLabel(
            "Rendered labels are embedded as images. Plain KML uses native labels because it cannot package image assets."
        )
        note.setWordWrap(True)
        note.setStyleSheet(f"color: {self.colors.muted_text.name()};")
        column.addWidget(note)
        layout.addWidget(labels)
        self.kml_features.toggled.connect(labels.setVisible)
        labels.setVisible(self.kml_features.isChecked())
        scales = QHBoxLayout()
        scales.setSpacing(32)
        column, self.kml_label_scale = self._scale(
            "ExportKmlLabelScale",
            "Label scale",
            (0, 2),
            float(settings.get("labelScale", 1)),
            "Setting it to 0 will hide the label",
        )
        scales.addLayout(column, 1)
        column, self.kml_icon_scale = self._scale(
            "ExportKmlIconScale",
            "Icon scale",
            (0.5, 3),
            float(settings.get("iconScale", 1.5)),
            "A scale of 1 is approximately 32x32 pixels",
        )
        scales.addLayout(column, 1)
        layout.addLayout(scales)
        events = sorted(state.events, key=lambda each: state.event_map[each]["startTime"])
        labelled = [
            (each, f"{session.format_time(state.event_map[each]['startTime'])} - {state.event_map[each].get('title')}")
            for each in events
        ]
        mode = settings.get("timeMode") if settings.get("timeMode") in kml_export.TIME_MODES else "current"
        times, self.kml_time = self._radios(
            "ExportKmlTime",
            (
                ("current", f"Current time ({session.format_time(state.current_time)})"),
                ("event", "Event"),
                ("multiple", "Multiple events"),
            ),
            mode,
        )
        layout.addLayout(self._field("Time mode", times))
        self.kml_event = QComboBox()
        self.kml_event.setObjectName("ExportKmlEvent")
        # Long event titles would otherwise widen the page past the dialog.
        self.kml_event.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.kml_event.setMinimumContentsLength(24)
        for event_id, label in labelled:
            self.kml_event.addItem(label, event_id)
        remembered = self.kml_event.findData(settings["exportEventId"]) if settings.get("exportEventId") else -1
        self.kml_event.setCurrentIndex(max(remembered, 0))
        one_event = QWidget()
        column = QVBoxLayout(one_event)
        column.setContentsMargins(0, 0, 0, 0)
        column.addLayout(self._field("Select event", self.kml_event))
        layout.addWidget(one_event)
        several = QWidget()
        column = QVBoxLayout(several)
        column.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        toggle = QPushButton("Toggle all")
        toggle.setObjectName("ExportKmlToggleEvents")
        row.addWidget(toggle, 0, Qt.AlignmentFlag.AlignTop)
        holder, self.kml_radio_folder = self._option(
            "ExportKmlOption:useRadioFolder",
            "Use radio folder",
            bool(settings.get("useRadioFolder", True)),
            "Only one event visible at a time",
        )
        row.addWidget(holder, 1)
        column.addLayout(row)
        chosen = set(settings.get("exportEventIds") or [])
        self.kml_events: dict[str, QCheckBox] = {}
        for event_id, label in labelled:
            box = QCheckBox(label)
            box.setObjectName(f"ExportKmlEvent:{event_id}")
            box.setChecked(event_id in chosen)
            column.addWidget(box)
            self.kml_events[event_id] = box

        def toggle_all() -> None:
            every = all(box.isChecked() for box in self.kml_events.values())
            for box in self.kml_events.values():
                box.setChecked(not every)

        toggle.clicked.connect(toggle_all)
        layout.addWidget(several)

        def show_time(index: int, on: bool) -> None:
            if on:
                one_event.setVisible(kml_export.TIME_MODES[index] == "event")
                several.setVisible(kml_export.TIME_MODES[index] == "multiple")

        self.kml_time.idToggled.connect(show_time)
        show_time(kml_export.TIME_MODES.index(mode), True)
        advanced = QWidget()
        column = QVBoxLayout(advanced)
        column.setContentsMargins(0, 0, 0, 0)
        advanced_grid = QGridLayout()
        advanced_grid.setHorizontalSpacing(32)
        advanced_grid.setVerticalSpacing(16)
        holder, self.kmz_outline = self._option(
            "ExportKmzOption:drawSymbolOutline",
            "Draw symbol outline",
            bool(settings.get("drawSymbolOutline", True)),
            "Improves visibility",
        )
        advanced_grid.addWidget(holder, 0, 0)
        holder, self.kmz_amplifiers = self._option(
            "ExportKmzOption:renderAmplifiers",
            "Render symbol amplifiers",
            bool(settings.get("renderAmplifiers")),
            "Warning: will increase file size",
        )
        advanced_grid.addWidget(holder, 0, 1)
        holder, self.kmz_custom_labels = self._option(
            "ExportKmzOption:renderCustomIconLabels",
            "Render custom icon labels",
            bool(settings.get("renderCustomIconLabels")),
            "Draw unit labels into custom icon images",
        )
        advanced_grid.addWidget(holder, 1, 0)
        column.addLayout(self._field("Advanced settings", advanced_grid))
        layout.addWidget(advanced)
        self.kmz_only = [icons, advanced]
        self.kmz_warnings: list[str] = []
        note = QLabel(
            "Please note that the export functionality is experimental. Scenario feature export is currently "
            "limited to geometries (no styles)."
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch(1)
        # Taller than the dialog, so it scrolls as the web app's settings pane does.
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(page)
        self.kml_scroll = scroll
        return scroll

    def _kml_options(self) -> dict:
        return {
            "include_units": self.kml_units.isChecked(),
            "include_features": self.kml_features.isChecked(),
            "use_short_name": self.kml_short_names.isChecked(),
            "folder_mode": kml_export.FOLDER_MODES[self.kml_folders.checkedId()][0],
            "selected_units": set(self.session.selected_unit_ids) if self.kml_selected.isChecked() else None,
            "time_mode": kml_export.TIME_MODES[self.kml_time.checkedId()],
            "event_id": self.kml_event.currentData(),
            "event_ids": [event_id for event_id, box in self.kml_events.items() if box.isChecked()],
            # The web app hashes the amplifiers into the style keys even of plain KML.
            "render_amplifiers": self.kmz_amplifiers.isChecked(),
            "render_control_measure": control_measure_library.render_for_export,
            "control_measure_label_mode": "rendered" if self.kml_label_mode.checkedId() == 1 else "native",
        }

    @staticmethod
    def _columns_grid(prefix: str) -> tuple[QGridLayout, dict[str, QCheckBox]]:
        """The unit attributes four to a row, all ticked, as the web app ticks them each
        time the page opens."""
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(12)
        boxes = {}
        for index, (label, field) in enumerate(exports.CSV_COLUMNS):
            box = QCheckBox(label)
            box.setObjectName(f"{prefix}:{field}")
            box.setChecked(True)
            grid.addWidget(box, index // 4, index % 4)
            boxes[field] = box
        return grid, boxes

    def _xlsx_page(self, settings: dict) -> QWidget:
        """ExportSettingsXlsx: a sheet per side or one for all, the unit attributes to write
        as columns, and the location format, which the CSV page shares."""
        page, layout = self._page()
        self.one_sheet_per_side = QCheckBox("Use one sheet per side")
        self.one_sheet_per_side.setObjectName("ExportXlsxOneSheetPerSide")
        self.one_sheet_per_side.setChecked(bool(settings.get("oneSheetPerSide", True)))
        layout.addWidget(self.one_sheet_per_side)
        grid, self.xlsx_columns = self._columns_grid("ExportXlsxColumn")
        layout.addLayout(self._field("Unit attributes to export", grid))
        self.xlsx_location_format = self._choices(
            "ExportXlsxLocationFormat", exports.LOCATION_FORMATS, settings.get("locationFormat", "json")
        )
        layout.addLayout(self._field("Location format", self.xlsx_location_format))
        layout.addStretch(1)
        return page

    def _csv_page(self, settings: dict) -> QWidget:
        """ExportSettingsCsv: separator, the unit attributes to write as columns, location
        format. Every attribute starts ticked, as the web app ticks them each time."""
        page, layout = self._page()
        self.separator = self._choices("ExportCsvSeparator", exports.SEPARATORS, settings.get("separator", ","))
        layout.addLayout(self._field("Separator", self.separator))
        grid, self.columns = self._columns_grid("ExportCsvColumn")
        layout.addLayout(self._field("Unit attributes to export", grid))
        self.location_format = self._choices(
            "ExportCsvLocationFormat", exports.LOCATION_FORMATS, settings.get("locationFormat", "json")
        )
        layout.addLayout(self._field("Location format", self.location_format))
        layout.addStretch(1)
        return page

    def _milx_page(self, settings: dict) -> QWidget:
        """The web app's plain settings for MilX: whether to write the units, a layer per
        side or one for all, and its note that the export is experimental."""
        page = QWidget()
        options = QVBoxLayout(page)
        options.setContentsMargins(0, 0, 0, 0)
        self.milx_units = QCheckBox("Include units")
        self.milx_units.setObjectName("ExportMilxOption:includeUnits")
        self.milx_units.setChecked(bool(settings.get("includeUnits", True)))
        options.addWidget(self.milx_units)
        note = QLabel("Units with a location at current scenario time")
        note.setStyleSheet(f"color: {self.colors.muted_text.name()}; margin-left: 24px;")
        options.addWidget(note)
        self.one_layer_per_side = QCheckBox("Use one layer per side")
        self.one_layer_per_side.setObjectName("ExportMilxOption:oneFolderPerSide")
        self.one_layer_per_side.setChecked(bool(settings.get("oneFolderPerSide", True)))
        options.addWidget(self.one_layer_per_side)
        options.addSpacing(16)
        warning = QLabel(
            "Please note that the MilX export is experimental. It is currently limited and has several bugs."
        )
        warning.setWordWrap(True)
        options.addWidget(warning)
        options.addStretch(1)
        return page

    def _spatial_illusions_page(self, settings: dict) -> QWidget:
        """ExportSettingsSpatialIllusions: the root unit, one of the sides' and side groups'
        own units listed under their headings, and how many levels below it."""
        page, layout = self._page()
        intro = QLabel(
            "Export a unit hierarchy for use with the "
            '<a href="https://spatialillusions.com/unitgenerator/">Spatial Illusions Orbat builder</a>'
        )
        intro.setWordWrap(True)
        intro.setOpenExternalLinks(True)
        layout.addWidget(intro)
        self.root_unit = root_unit_combo(self.session, "ExportRootUnit")
        remembered = self.root_unit.findData(settings["rootUnit"]) if settings.get("rootUnit") else -1
        if remembered >= 0:
            self.root_unit.setCurrentIndex(remembered)
        layout.addLayout(self._field("Root unit", self.root_unit))
        self.max_levels = QSpinBox()
        self.max_levels.setObjectName("ExportMaxLevels")
        self.max_levels.setRange(1, 10)
        self.max_levels.setValue(int(settings.get("maxLevels", 3)))
        layout.addLayout(self._field("Max levels/depth", self.max_levels))
        layout.addStretch(1)
        return page

    # -- export ----------------------------------------------------------------------------

    def _format(self) -> tuple:
        return FORMATS[max(self.formats.checkedId(), 0)]

    def content(self) -> str | bytes:
        """The file in the chosen format with its settings: text, or a workbook's bytes."""
        value = self._format()[0]
        store = self.session.store
        if value == "geojson":
            checked = {key: box.isChecked() for key, box in self.switches.items()}
            return exports.geojson(
                store,
                render_control_measure=control_measure_library.render_for_export,
                include_units=checked["includeUnits"],
                include_features=checked["includeFeatures"],
                include_id=checked["includeId"],
                include_id_in_properties=checked["includeIdInProperties"],
            )
        if value == "kml":
            return kml_export.kml(store, use_radio_folder=self.kml_radio_folder.isChecked(), **self._kml_options())
        if value == "kmz":
            package, self.kmz_warnings = kml_export.kmz(
                store,
                symbols.kmz_icon,
                symbols.kmz_custom_icon,
                embed_icons=self.kmz_icons.isChecked(),
                draw_symbol_outline=self.kmz_outline.isChecked(),
                label_scale=self.kml_label_scale.value() / 10,
                icon_scale=self.kml_icon_scale.value() / 10,
                use_radio_folder=self.kml_radio_folder.isChecked(),
                render_custom_icon_labels=self.kmz_custom_labels.isChecked(),
                label_image=kmz_label_png,
                **self._kml_options(),
            )
            return package
        if value == "xlsx":
            return exports.xlsx(
                store,
                columns=[column for column in exports.CSV_COLUMNS if self.xlsx_columns[column[1]].isChecked()],
                location_format=self.xlsx_location_format.currentData(),
                one_sheet_per_side=self.one_sheet_per_side.isChecked(),
            )
        if value == "csv":
            return exports.csv(
                store,
                columns=[column for column in exports.CSV_COLUMNS if self.columns[column[1]].isChecked()],
                separator=self.separator.currentData(),
                location_format=self.location_format.currentData(),
            )
        if value == "milx":
            return exports.milx(
                store,
                symbols.letter_sidc,
                include_units=self.milx_units.isChecked(),
                one_layer_per_side=self.one_layer_per_side.isChecked(),
            )
        if value == "unitgenerator":
            return exports.spatial_illusions(store, self.root_unit.currentData(), self.max_levels.value())
        return self.session.to_json()

    def _checked_content(self) -> str | bytes | None:
        """The content, or None once the user is told why there is none: MGRS has no
        polar regions, a scenario without units has no hierarchy, and MilX needs the
        JavaScript engine's SIDC converter."""
        try:
            return self.content()
        except ValueError as error:
            QMessageBox.warning(self, "Export scenario", f"Could not export: {error}")
            return None

    def _remember(self) -> None:
        remembered = {
            "format": self._format()[0],
            "keepOpen": self.keep_open.isChecked(),
            **{key: box.isChecked() for key, box in self.switches.items()},
            "separator": self.separator.currentData(),
            "locationFormat": self.location_format.currentData(),
            "oneFolderPerSide": self.one_layer_per_side.isChecked(),
            "oneSheetPerSide": self.one_sheet_per_side.isChecked(),
            "includeSelectedUnitsOnly": self.kml_selected.isChecked(),
            "useShortName": self.kml_short_names.isChecked(),
            "folderMode": kml_export.FOLDER_MODES[self.kml_folders.checkedId()][0],
            "labelScale": self.kml_label_scale.value() / 10,
            "iconScale": self.kml_icon_scale.value() / 10,
            "timeMode": kml_export.TIME_MODES[self.kml_time.checkedId()],
            "exportEventId": self.kml_event.currentData(),
            "exportEventIds": [event_id for event_id, box in self.kml_events.items() if box.isChecked()],
            "useRadioFolder": self.kml_radio_folder.isChecked(),
            "embedIcons": self.kmz_icons.isChecked(),
            "drawSymbolOutline": self.kmz_outline.isChecked(),
            "renderAmplifiers": self.kmz_amplifiers.isChecked(),
            "renderCustomIconLabels": self.kmz_custom_labels.isChecked(),
            "rootUnit": self.root_unit.currentData(),
            "maxLevels": self.max_levels.value(),
        }
        QgsSettings().setValue(SETTINGS_KEY, json.dumps(remembered))

    def _copy(self) -> None:
        content = self._checked_content()
        if content is None:
            return
        QApplication.clipboard().setText(content)
        self._remember()
        self.copy.setText("Copied!")
        QTimer.singleShot(2000, lambda: self.copy.setText("Copy"))

    def _export(self) -> None:
        value, label, _description, extension = self._format()
        if value == "csv" and self.separator.currentData() == "\t":
            extension = "tsv"
        content = self._checked_content()
        if content is None:
            return
        name = (self.session.store.state.info.get("name") or "scenario").replace("/", "-")
        path, _filter = QFileDialog.getSaveFileName(
            self, "Export scenario", f"{name}.{extension}", f"{label} (*.{extension});;All files (*)"
        )
        if not path:
            return
        with open(path, "wb") as file:
            file.write(content if isinstance(content, bytes) else content.encode("utf-8"))
        self._remember()
        if value == "kmz" and self.kmz_warnings:
            more = f" (+{len(self.kmz_warnings) - 2} more)" if len(self.kmz_warnings) > 2 else ""
            QMessageBox.warning(self, "Export used compatibility fallbacks", " ".join(self.kmz_warnings[:2]) + more)
        if not self.keep_open.isChecked():
            self.accept()
