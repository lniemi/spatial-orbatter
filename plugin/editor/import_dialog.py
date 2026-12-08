"""The web app's Import data dialog (ImportModal): where the data comes from and which
format it is, then that format's step, which adds it to the open scenario as one undo step.
ORBAT Mapper scenario, Spatial Illusions, Order of Battle Generator, GeoJSON and GPX, KML
and KMZ, MilX and image steps so far; spreadsheets and encrypted scenarios are recognised
and named. The web app's third source, scenarios saved in the browser, has no place in QGIS."""

from __future__ import annotations

import json
import os
import re
import zipfile
from collections.abc import Callable
from typing import TYPE_CHECKING

from qgis.core import QgsSettings
from qgis.PyQt.QtCore import QSize, Qt, QUrl, pyqtSignal
from qgis.PyQt.QtGui import QFont, QIcon, QPixmap
from qgis.PyQt.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from plugin.editor import basemap, reference_layers, symbols
from plugin.editor.crypto_dialogs import decrypt_interactively
from plugin.editor.export_dialog import ChoiceCard, root_unit_combo
from plugin.editor.odin_step import OdinImportStep
from plugin.editor.scenario_import_step import ScenarioImportStep
from plugin.editor.spreadsheet_step import SpreadsheetImportStep
from plugin.editor.style import PanelColors, font
from plugin.editor.symbol_picker import primary_button_style
from plugin.scenario import gpx, imports, milx, odin_dragon, sheets
from plugin.scenario.track_assignment import is_assignable_track

if TYPE_CHECKING:
    from plugin.editor.session import ScenarioSession

#: sourceItems, but for the browser's saved scenarios.
SOURCES = (
    ("file", "Local file", "Upload from your computer"),
    ("url", "URL", "Load from a web address"),
    ("string", "Paste text", "Paste raw data directly"),
)
#: The load step's word on the chosen format.
FORMAT_NOTES = {
    "milx": 'Basic support for importing MilX layers from <a href="https://www.map.army/">map.army</a>',
    "geojson": "Import units and features.",
    "gpx": "Import GPX tracks, routes, and waypoints.",
    "unitgenerator": "Import ORBAT generated with "
    '<a href="https://spatialillusions.com/unitgenerator2/">Spatial Illusions Orbat builder</a>.',
    "orbatgenerator": 'Import ORBAT generated with <a href="https://www.orbatgenerator.com/">Order of Battle Generator</a>.',
}
#: What a detected format not in the override list is called.
OTHER_FORMATS = {
    "orbatmapper": "ORBAT Mapper",
    "orbatmapper-encrypted": "Encrypted ORBAT Mapper",
    "image": "Image",
    "csv": "CSV",
    "tsv": "TSV",
}
#: ImportGeojsonStep's modes.
GEOJSON_MODES = (
    ("features", "Scenario features"),
    ("units", "Units"),
    ("unit-tracks", "Assign tracks/routes to unit"),
)
SOURCE_KEY = "spatial_orbatter/import/source"
#: The scenario step's Keep dialog open, remembered as the web app's import store does.
KEEP_OPEN_KEY = "spatial_orbatter/import/keep_open"


def _cell_text(value) -> str:
    """A property as the web app's table shows it: text as it is, anything else as JSON."""
    if value is None:
        return ""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _pasted_name(text: str) -> str:
    """A file name for pasted text that says which XML it is: the web app tells KML and
    GPX by their names alone, and a pasted KML's commas would pass it off as CSV."""
    head = re.sub(r"^\s*(<\?xml[^>]*>\s*)?(<!--.*?-->\s*)*", "", text[:4000], flags=re.DOTALL)
    roots = (("<kml", "pasted.kml"), ("<gpx", "pasted.gpx"), ("<MilXDocument_Layer", "pasted.milxly"))
    return next((name for root, name in roots if head.startswith(root)), "")


def _pretty_bytes(size: int) -> str:
    """pretty-bytes: decimal units to three significant digits, 1.23 kB."""
    if size < 1000:
        return f"{size} B"
    value = float(size)
    for unit in ("kB", "MB", "GB", "TB"):
        value /= 1000
        if value < 1000 or unit == "TB":
            return f"{float(f'{value:.3g}'):g} {unit}"
    return f"{size} B"


def _muted(label: QLabel, colors: PanelColors) -> QLabel:
    label.setStyleSheet(f"color: {colors.muted_text.name()};")
    return label


def _heading(text: str, base: QFont) -> QLabel:
    label = QLabel(text)
    label.setFont(font(base, 14, QFont.Weight.Medium))
    return label


class _DropZone(QFrame):
    """The dashed area a file is dropped on, or clicked to choose one."""

    fileChosen = pyqtSignal(str)

    def __init__(self, colors: PanelColors) -> None:
        super().__init__()
        self.setObjectName("ImportDropZone")
        self.colors = colors
        self.setAcceptDrops(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(240)
        layout = QVBoxLayout(self)
        prompt = QLabel("Drag a file here or click to select local file")
        prompt.setFont(font(self.font(), 16, QFont.Weight.Normal))
        prompt.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.current = QLabel()
        self.current.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addStretch(1)
        layout.addWidget(prompt)
        layout.addWidget(self.current)
        layout.addStretch(1)
        self._restyle(False)

    def _restyle(self, over: bool) -> None:
        border = "#22c55e" if over else self.colors.border.name()
        self.setStyleSheet(f"#ImportDropZone {{ border: 2px dashed {border}; border-radius: 8px; }}")

    def mousePressEvent(self, event) -> None:
        path, _filter = QFileDialog.getOpenFileName(self, "Import data", "", "All files (*)")
        if path:
            self.fileChosen.emit(path)

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            self._restyle(True)

    def dragLeaveEvent(self, event) -> None:
        self._restyle(False)

    def dropEvent(self, event) -> None:
        self._restyle(False)
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            self.fileChosen.emit(paths[0])


class ImportDialog(QDialog):
    def __init__(self, session: ScenarioSession, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self.setWindowTitle("Import data")
        self.setObjectName("SpatialOrbatterImportDialog")
        self.colors = PanelColors(self.palette())
        self.loaded: dict | None = None
        self.importer: Callable[[], object] | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        self.title = QLabel()
        self.title.setFont(font(self.font(), 18, QFont.Weight.DemiBold))
        layout.addWidget(self.title)
        self.subtitle = _muted(QLabel(), self.colors)
        layout.addWidget(self.subtitle)
        layout.addSpacing(12)
        self.steps = QStackedWidget()
        self.steps.addWidget(self._load_page())
        layout.addWidget(self.steps, 1)
        footer = QHBoxLayout()
        footer.addStretch(1)
        self.keep_open = QCheckBox("Keep dialog open")
        self.keep_open.setObjectName("ImportKeepOpen")
        self.keep_open.setChecked(QgsSettings().value(KEEP_OPEN_KEY, False, type=bool))
        self.keep_open.toggled.connect(lambda on: QgsSettings().setValue(KEEP_OPEN_KEY, on))
        self.keep_open.hide()
        footer.addWidget(self.keep_open)
        footer.addSpacing(12)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        footer.addWidget(cancel)
        self.action = QPushButton()
        self.action.setObjectName("ImportDialogAction")
        self.action.setStyleSheet(primary_button_style(self.palette()))
        self.action.setDefault(True)
        self.action.clicked.connect(self._act)
        footer.addWidget(self.action)
        layout.addLayout(footer)
        self._titles("Import data", "Import data for use in your scenario", "Load")
        self._refresh_action()
        self.resize(1100, 700)

    def _titles(self, title: str, subtitle: str, action: str) -> None:
        self.title.setText(title)
        self.subtitle.setText(subtitle)
        self.subtitle.setVisible(bool(subtitle))
        self.action.setText(action)

    # -- loading -------------------------------------------------------------------------

    def _load_page(self) -> QWidget:
        """ImportLoadStep: the source on the left and, once there is data, its detected
        format with a choice to override it; the file, address or text on the right."""
        page = QWidget()
        body = QHBoxLayout(page)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(24)
        side = QVBoxLayout()
        side.setSpacing(8)
        side.addWidget(_heading("Input Source", self.font()))
        side.addWidget(_muted(QLabel("Select where to load your data from"), self.colors))
        self.sources = QButtonGroup(self)
        for index, (value, label, description) in enumerate(SOURCES):
            card = ChoiceCard(label, description, self.colors)
            card.radio.setObjectName(f"ImportSource:{value}")
            self.sources.addButton(card.radio, index)
            side.addWidget(card)
        self.format_box = QWidget()
        column = QVBoxLayout(self.format_box)
        column.setContentsMargins(0, 16, 0, 0)
        column.setSpacing(8)
        column.addWidget(_heading("Import Format", self.font()))
        self.detected = _muted(QLabel(), self.colors)
        column.addWidget(self.detected)
        column.addWidget(_heading("Override format", self.font()))
        self.format = QComboBox()
        self.format.setObjectName("ImportFormat")
        for value, label in imports.FORMAT_CHOICES:
            self.format.addItem(label, value)
        self.format.currentIndexChanged.connect(self._note_format)
        column.addWidget(self.format)
        self.format_note = QLabel()
        self.format_note.setWordWrap(True)
        self.format_note.setOpenExternalLinks(True)
        column.addWidget(self.format_note)
        self.milx_note = _muted(QLabel("Please note that the import functionality is experimental."), self.colors)
        self.milx_note.setWordWrap(True)
        column.addWidget(self.milx_note)
        side.addWidget(self.format_box)
        self.format_box.hide()
        side.addStretch(1)
        left = QWidget()
        left.setLayout(side)
        left.setFixedWidth(320)
        body.addWidget(left)
        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.VLine)
        divider.setStyleSheet(f"color: {self.colors.border.name()};")
        body.addWidget(divider)
        right = QVBoxLayout()
        self.inputs = QStackedWidget()
        self.drop = _DropZone(self.colors)
        self.drop.fileChosen.connect(self._load_file)
        self.inputs.addWidget(self.drop)
        address = QWidget()
        column = QVBoxLayout(address)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(_heading("URL", self.font()))
        row = QHBoxLayout()
        self.url = QLineEdit()
        self.url.setObjectName("ImportUrl")
        self.url.returnPressed.connect(self._load_url)
        row.addWidget(self.url, 1)
        fetch = QPushButton("Load from URL")
        fetch.setObjectName("ImportUrlLoad")
        fetch.clicked.connect(self._load_url)
        row.addWidget(fetch)
        column.addLayout(row)
        column.addStretch(1)
        self.inputs.addWidget(address)
        pasted = QWidget()
        column = QVBoxLayout(pasted)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(_heading("Raw text", self.font()))
        self.text = QPlainTextEdit()
        self.text.setObjectName("ImportText")
        self.text.textChanged.connect(self._refresh_action)
        column.addWidget(self.text, 1)
        column.addWidget(
            _muted(QLabel("Paste any of the supported text based sources into the text field"), self.colors)
        )
        self.inputs.addWidget(pasted)
        right.addWidget(self.inputs, 1)
        self.error = QLabel()
        self.error.setObjectName("ImportError")
        self.error.setWordWrap(True)
        self.error.setStyleSheet("color: #dc2626;")
        self.error.hide()
        right.addWidget(self.error)
        self.preview = QLabel()
        self.preview.hide()
        right.addWidget(self.preview)
        body.addLayout(right, 1)
        self.sources.idToggled.connect(self._source_chosen)
        values = [value for value, *_rest in SOURCES]
        remembered = QgsSettings().value(SOURCE_KEY, "file", type=str)
        self.sources.button(values.index(remembered) if remembered in values else 0).setChecked(True)
        return page

    def _source_chosen(self, index: int, on: bool) -> None:
        if on:
            self.inputs.setCurrentIndex(index)
            QgsSettings().setValue(SOURCE_KEY, SOURCES[index][0])
            self._refresh_action()

    def _source(self) -> str:
        return SOURCES[max(self.sources.checkedId(), 0)][0]

    def _refresh_action(self) -> None:
        if self.steps.currentIndex() == 0:
            has_text = self._source() == "string" and bool(self.text.toPlainText().strip())
            self.action.setEnabled(self.loaded is not None or has_text)

    def _note_format(self) -> None:
        value = self.format.currentData()
        self.format_note.setText(FORMAT_NOTES.get(value, ""))
        self.format_note.setVisible(value in FORMAT_NOTES)
        self.milx_note.setVisible(value == "milx")

    def _show_error(self, message: str) -> None:
        self.error.setText(message)
        self.error.setVisible(bool(message))

    def _load_file(self, path: str) -> None:
        try:
            with open(path, "rb") as file:
                data = file.read()
        except OSError as error:
            self._show_error(f"Could not read {path}: {error.strerror}")
            return
        self._take(os.path.basename(path), data)

    def _load_url(self) -> None:
        url = self.url.text().strip()
        if not url:
            return
        if QUrl(url).scheme() not in ("http", "https"):
            self._show_error(f"The url {url} is not a valid url.")
            return
        try:
            data = basemap.fetch_bytes(url)
        except OSError as error:
            self._show_error(f"Failed to load {url}: {error}")
            return
        self._take(url.split("/")[-1], data)

    def _take(self, name: str, data: bytes) -> None:
        """handleFiles: the guess, shown; a format it knows goes straight on to its step."""
        guess = imports.guess_format(name, data)
        self.drop.current.setText(f"Current file {name}" if name else "")
        if guess["errors"]:
            self._show_error(" ".join(guess["errors"]))
            return
        self._show_error("")
        self.loaded = {**guess, "data": data}
        self.detected.setText(f"Detected format: {guess['format']}")
        self._choose_format(guess["format"])
        self.format_box.show()
        image = QPixmap()
        if guess["format"] == "image" and image.loadFromData(data):
            self.preview.setPixmap(
                image.scaledToHeight(min(image.height(), 256), Qt.TransformationMode.SmoothTransformation)
            )
        self.preview.setVisible(not image.isNull())
        self._refresh_action()
        if guess["format"] != "unknown":
            self._proceed()

    def _choose_format(self, value: str) -> None:
        if value != "unknown" and self.format.findData(value) < 0:
            self.format.addItem(OTHER_FORMATS.get(value, value), value)
        index = self.format.findData(value)
        if index >= 0:
            self.format.setCurrentIndex(index)
        self._note_format()

    def _act(self) -> None:
        if self.steps.currentIndex() > 0:
            # A step returns False when there is nothing it can import yet.
            if self.importer is not None and self.importer() is not False:
                if not (self.keep_open.isVisible() and self.keep_open.isChecked()):
                    self.accept()
            return
        if self._source() == "string" and self.text.toPlainText().strip():
            text = self.text.toPlainText()
            if self.loaded is None or self.loaded.get("fileName") != "" or self.loaded.get("text") != text:
                guess = {**imports.guess_format(_pasted_name(text), text.encode("utf-8")), "fileName": ""}
                self.loaded = {**guess, "text": text, "data": text.encode("utf-8")}
                self.detected.setText(f"Detected format: {guess['format']}")
                self.format_box.show()
                if guess["format"] != "unknown":
                    self._choose_format(guess["format"])
                    self._proceed()
                return
        if self.loaded is not None:
            self._proceed()

    def _proceed(self) -> None:
        """onLoad: the chosen format's step for the data."""
        value = self.format.currentData()
        text = self.loaded.get("text") or ""
        if value == "kml":
            self._kml_step(text, self.loaded.get("fileName") or "", self.loaded.get("files") or {})
            return
        if value == "image":
            self._image_step(self.loaded.get("data") or b"", self.loaded.get("fileName") or "")
            return
        if value == "milx":
            try:
                layers = milx.read_layers(text, symbols.number_sidc)
            except ValueError as error:
                self._show_error(str(error))
                return
            self._milx_step(layers)
            return
        if value in ("geojson", "gpx"):
            # The web app turns GPX into GeoJSON and goes on to the GeoJSON step.
            try:
                data = gpx.convert(text) if value == "gpx" else json.loads(text)
            except ValueError as error:
                self._show_error(str(error) if value == "gpx" else f"The data is not JSON: {error}")
                return
            if imports.geojson_features(data) is None:
                self._show_error("The data is not GeoJSON: it has no feature or feature collection.")
                return
            self._geojson_step(data)
            return
        if value in ("xlsx", "csv", "tsv"):
            # Pasted text is read as the web app reads a string; a file by its bytes.
            data = self.loaded.get("data") or b""
            try:
                workbook = sheets.read_text(text) if self.loaded.get("fileName") == "" else sheets.read_workbook(data)
            except (ValueError, KeyError, zipfile.BadZipFile) as error:
                self._show_error(f"The spreadsheet could not be read: {error}")
                return
            if not workbook.sheet_names:
                self._show_error("The spreadsheet has no sheets.")
                return
            if odin_dragon.is_odin_dragon(workbook):
                step = OdinImportStep(self.session, workbook, self.colors)
                self._step("Import units from ODIN", "Import units from ODIN DRAGON export", step, step.run)
                return
            self._spreadsheet_step(workbook)
            return
        if value == "orbatmapper-encrypted":
            # DecryptScenarioModal first; cancelling it leaves the load step as it was.
            try:
                data = json.loads(text)
            except ValueError as error:
                self._show_error(f"The data is not JSON: {error}")
                return
            scenario = decrypt_interactively(data, self)
            if scenario is not None:
                self._orbat_mapper_step(scenario)
            return
        if value in ("unitgenerator", "orbatgenerator", "orbatmapper"):
            try:
                data = json.loads(text)
            except ValueError as error:
                self._show_error(f"The data is not JSON: {error}")
                return
            steps = {
                "unitgenerator": self._spatial_illusions_step,
                "orbatgenerator": self._orbat_generator_step,
                "orbatmapper": self._orbat_mapper_step,
            }
            steps[value](data)
            return
        label = dict(imports.FORMAT_CHOICES).get(value) or OTHER_FORMATS.get(value, value)
        page = QLabel(f"Importing {label} data is not available in the plugin yet.")
        page.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._step(f"Import {label}", "", page, None)

    # -- the format steps ------------------------------------------------------------------

    def _step(self, title: str, subtitle: str, page: QWidget, importer: Callable[[], object] | None) -> None:
        self.steps.addWidget(page)
        self.steps.setCurrentWidget(page)
        self.importer = importer
        self._titles(title, subtitle, "Import")
        self.action.setVisible(importer is not None)
        self.action.setEnabled(True)
        self.keep_open.hide()

    def _spreadsheet_step(self, workbook) -> None:
        """ImportGenericStep: columns mapped to unit fields, then new units or updates."""
        step = SpreadsheetImportStep(self.session, workbook, self.colors, self.action)
        self._step("Import units from tabular data", "Map your columns to unit properties", step, step.run)
        self.resize(max(self.width(), 1280), max(self.height(), 760))
        step._refresh()

    def _orbat_mapper_step(self, data: dict) -> None:
        """ImportOrbatMapperStep: a side or group merged in after a preview, or the
        file's catalogues, symbols or layers copied across."""
        step = ScenarioImportStep(self.session, data, self.colors, self.action)
        step.opened.connect(self.accept)
        self.session.changed.connect(step.store_changed)
        # The dialog outlives exec(); the step must stop following the scenario with it.
        self.finished.connect(lambda _result: self.session.changed.disconnect(step.store_changed))
        self._step("Import scenario data", "Import data from another Orbat Mapper scenario", step, step.run)
        # The unit grid's four columns need more room than the other steps.
        self.resize(max(self.width(), 1280), max(self.height(), 760))
        self.keep_open.show()
        step.refresh()

    def _sidebar(self, page: QWidget) -> tuple[QVBoxLayout, QVBoxLayout, QComboBox]:
        """A step's left column, opening with its parent unit (a root unit, as in the web
        app), its main area, and the parent unit's combo."""
        body = QHBoxLayout(page)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(24)
        side = QVBoxLayout()
        side.setSpacing(8)
        side.addWidget(_heading("Parent unit", self.font()))
        parent = root_unit_combo(self.session, "ImportParentUnit")
        side.addWidget(parent)
        left = QWidget()
        left.setLayout(side)
        left.setFixedWidth(320)
        body.addWidget(left)
        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.VLine)
        divider.setStyleSheet(f"color: {self.colors.border.name()};")
        body.addWidget(divider)
        main = QVBoxLayout()
        body.addLayout(main, 1)
        return side, main, parent

    def _spatial_illusions_step(self, orbat: dict) -> None:
        """ImportSpatialIllusionsStep: the parent unit, whether to keep the fill colours
        and repeat stacked units, and the hierarchy to come."""
        page = QWidget()
        side, main, parent = self._sidebar(page)
        fill = QCheckBox("Use custom fill color")
        fill.setObjectName("ImportUseFillColor")
        fill.setChecked(True)
        stacked = QCheckBox("Expand stacked units")
        stacked.setObjectName("ImportExpandStacked")
        stacked.setChecked(True)
        side.addSpacing(16)
        side.addWidget(fill)
        side.addWidget(stacked)
        side.addStretch(1)
        tree = QTreeWidget()
        tree.setObjectName("ImportUnitTree")
        tree.setHeaderLabels(["Unit", "Additional information", "Stack", "Fill color", "Reinforced"])
        tree.setIconSize(QSize(32, 26))
        ratio = self.devicePixelRatioF()

        def fill_tree() -> None:
            tree.clear()

            def add(node: dict, under) -> None:
                options = node.get("options") or {}
                texts = [
                    options.get(key)
                    for key in ("uniqueDesignation", "additionalInformation", "stack", "fillColor", "reinforced")
                ]
                item = QTreeWidgetItem(under, ["" if text is None else str(text) for text in texts])
                colour = {"fillColor": options["fillColor"]} if fill.isChecked() and options.get("fillColor") else {}
                pixmap = symbols.symbol_pixmap(
                    options.get("sidc") or "", {"size": symbols.ORBAT_ICON_SIZE, "outlineWidth": 8, **colour}, ratio
                )
                if pixmap is not None:
                    item.setIcon(0, QIcon(pixmap))
                for child in node.get("subOrganizations") or []:
                    add(child, item)

            add(orbat, tree)
            tree.expandAll()
            tree.setColumnWidth(0, 350)

        fill.toggled.connect(fill_tree)
        fill_tree()
        main.addWidget(tree, 1)
        self._step(
            "Import from Spatial Illusions",
            "",
            page,
            lambda: imports.import_spatial_illusions(
                self.session.store, orbat, parent.currentData(), fill.isChecked(), stacked.isChecked()
            ),
        )
        self.action.setEnabled(parent.currentData() is not None)

    def _geojson_step(self, data: dict) -> None:
        """ImportGeojsonStep: the ticked features as scenario features in a layer, as units
        where their points stand, or as tracks and routes given to units. No row starts
        ticked, as in the web app."""
        store = self.session.store
        features = imports.geojson_features(data) or []
        names = imports.property_names(data)
        page = QWidget()
        body = QHBoxLayout(page)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(24)
        side = QVBoxLayout()
        side.setSpacing(8)
        side.addWidget(_heading("Import GeoJSON as", self.font()))
        modes = QButtonGroup(page)
        for index, (value, label) in enumerate(GEOJSON_MODES):
            button = QRadioButton(label)
            button.setObjectName(f"ImportGeojsonMode:{value}")
            modes.addButton(button, index)
            side.addWidget(button)
        modes.button(0).setChecked(True)

        def column_combo(name: str, current: str | None) -> QComboBox:
            combo = QComboBox()
            combo.setObjectName(name)
            for key in names:
                combo.addItem(key, key)
            combo.setCurrentIndex(combo.findData(current) if current is not None else -1)
            return combo

        name_combo = column_combo("ImportNameColumn", imports.likely_name_column(names))
        symbol_combo = column_combo("ImportSymbolColumn", imports.likely_symbol_column(names))
        layer_combo = QComboBox()
        layer_combo.setObjectName("ImportLayer")
        for layer_id in store.state.layer_stack:
            layer = store.state.layer_stack_map.get(layer_id)
            if layer and layer.get("kind") == "overlay":
                layer_combo.addItem(layer.get("name", ""), layer_id)
        parent = root_unit_combo(self.session, "ImportParentUnit")
        controls = {
            "name": [_heading("Name column", self.font()), name_combo],
            "symbol": [_heading("Symbol column", self.font()), symbol_combo],
            "layer": [
                _heading("Layer", self.font()),
                _muted(QLabel("Which layer should the features be added to?"), self.colors),
                layer_combo,
            ],
            "parent": [_heading("Parent unit", self.font()), parent],
        }
        for widgets in controls.values():
            side.addSpacing(8)
            for widget in widgets:
                side.addWidget(widget)
        tracks_box = QWidget()
        tracks = QVBoxLayout(tracks_box)
        tracks.setContentsMargins(0, 8, 0, 0)
        tracks.addWidget(_heading("Track assignments", self.font()))
        tracks_hint = _muted(QLabel("Select tracks or routes to choose target units."), self.colors)
        tracks.addWidget(tracks_hint)
        track_rows = QVBoxLayout()
        tracks.addLayout(track_rows)
        side.addWidget(tracks_box)
        side.addStretch(1)
        left = QWidget()
        left.setLayout(side)
        left.setFixedWidth(320)
        body.addWidget(left)
        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.VLine)
        divider.setStyleSheet(f"color: {self.colors.border.name()};")
        body.addWidget(divider)
        main = QVBoxLayout()
        main.addWidget(_muted(QLabel("Select which features you want to import"), self.colors))
        row = QHBoxLayout()
        select_all = QCheckBox("Select all")
        select_all.setObjectName("ImportSelectAll")
        row.addWidget(select_all)
        search = QLineEdit()
        search.setObjectName("ImportFilter")
        search.setPlaceholderText("Filter")
        row.addWidget(search, 1)
        main.addLayout(row)
        table = QTableWidget()
        table.setObjectName("ImportFeatureTable")
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.verticalHeader().hide()
        table.setIconSize(QSize(32, 26))
        main.addWidget(table, 1)
        warning = QLabel()
        warning.setWordWrap(True)
        warning.setStyleSheet("color: #b45309;")
        main.addWidget(warning)
        body.addLayout(main, 1)
        # Every unit, indented under its superior, for the track assignments.
        units = [
            ("    " * level + (unit.get("name") or ""), unit["id"])
            for side_id in store.state.side_map
            for unit, level, *_rest in store.walk_side(side_id)
        ]
        first_root = parent.itemData(parent.currentIndex()) if parent.currentIndex() >= 0 else None
        shown: list[int] = []
        track_units: dict[int, QComboBox] = {}
        ratio = self.devicePixelRatioF()

        def mode() -> str:
            return GEOJSON_MODES[max(modes.checkedId(), 0)][0]

        def ticked() -> list[int]:
            return [
                shown[row]
                for row in range(table.rowCount())
                if table.item(row, 0) and table.item(row, 0).checkState() == Qt.CheckState.Checked
            ]

        def fill_table() -> None:
            kept = set(ticked())
            current = mode()
            if current == "units":
                indices = [i for i, f in enumerate(features) if (f.get("geometry") or {}).get("type") == "Point"]
            elif current == "unit-tracks":
                indices = [i for i, f in enumerate(features) if is_assignable_track(f)]
            else:
                indices = list(range(len(features)))
            shown[:] = indices
            headers = ["", "Geometry", *(["Icon"] if current == "units" else []), "Name", *names]
            table.blockSignals(True)
            table.clear()
            table.setColumnCount(len(headers))
            table.setHorizontalHeaderLabels(headers)
            table.setRowCount(len(indices))
            for row, index in enumerate(indices):
                feature = features[index]
                properties = feature.get("properties") or {}
                check = QTableWidgetItem()
                check.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
                check.setCheckState(Qt.CheckState.Checked if index in kept else Qt.CheckState.Unchecked)
                table.setItem(row, 0, check)
                cells = [(feature.get("geometry") or {}).get("type") or ""]
                if current == "units":
                    icon = QTableWidgetItem()
                    pixmap = symbols.symbol_pixmap(
                        imports.feature_symbol(feature, symbol_combo.currentData()), {"size": 20}, ratio
                    )
                    if pixmap is not None:
                        icon.setIcon(QIcon(pixmap))
                    cells.append(icon)
                column = name_combo.currentData()
                cells.append(imports.imported_name(properties.get(column) if column else None, "Feature"))
                cells += [_cell_text(properties.get(key)) for key in names]
                for offset, cell in enumerate(cells, start=1):
                    table.setItem(row, offset, cell if isinstance(cell, QTableWidgetItem) else QTableWidgetItem(cell))
            table.blockSignals(False)
            table.resizeColumnsToContents()
            filter_rows(search.text())
            points = current == "units" and not indices
            lines = current == "unit-tracks" and not indices
            warning.setText(
                "No point geometries found. A unit must have a point geometry to be imported."
                if points
                else "No line geometries found. A unit track must have a LineString or MultiLineString geometry "
                "to be assigned."
                if lines
                else ""
            )
            warning.setVisible(points or lines)
            refresh_tracks()

        def filter_rows(text: str) -> None:
            needle = text.strip().lower()
            for row in range(table.rowCount()):
                cells = [
                    table.item(row, column).text()
                    for column in range(1, table.columnCount())
                    if table.item(row, column)
                ]
                table.setRowHidden(row, bool(needle) and not any(needle in cell.lower() for cell in cells))

        def refresh_tracks() -> None:
            while track_rows.count():
                item = track_rows.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()
            chosen = (
                [index for index in ticked() if is_assignable_track(features[index])] if mode() == "unit-tracks" else []
            )
            tracks_hint.setVisible(not chosen)
            for index in chosen:
                properties = features[index].get("properties") or {}
                column = name_combo.currentData()
                track_rows.addWidget(
                    QLabel(imports.imported_name(properties.get(column) if column else None, "Track/route"))
                )
                combo = track_units.get(index)
                if combo is None:
                    combo = QComboBox()
                    combo.setObjectName(f"ImportTrackUnit:{index}")
                    for label, unit_id in units:
                        combo.addItem(label, unit_id)
                    combo.setCurrentIndex(max(combo.findData(first_root), 0))
                    track_units[index] = combo
                # A new holder each time, so the combo keeps its choice across refreshes.
                holder = QWidget()
                QVBoxLayout(holder).addWidget(combo)
                holder.layout().setContentsMargins(0, 0, 0, 0)
                track_rows.addWidget(holder)

        def show_controls() -> None:
            current = mode()
            visible = {
                "name": current != "unit-tracks",
                "symbol": current == "units",
                "layer": current != "units",
                "parent": current == "units",
            }
            for key, widgets in controls.items():
                for widget in widgets:
                    widget.setVisible(visible[key])
            tracks_box.setVisible(current == "unit-tracks")
            fill_table()
            ready = parent.currentData() is not None if current == "units" else layer_combo.count() > 0
            self.action.setEnabled(ready)

        def tick_all(on: bool) -> None:
            state = Qt.CheckState.Checked if on else Qt.CheckState.Unchecked
            table.blockSignals(True)
            for row in range(table.rowCount()):
                if not table.isRowHidden(row):
                    table.item(row, 0).setCheckState(state)
            table.blockSignals(False)
            refresh_tracks()

        def run() -> None:
            current, indices = mode(), ticked()
            chosen = [features[index] for index in indices]
            if current == "features":
                imports.import_geojson_features(store, chosen, layer_combo.currentData(), name_combo.currentData())
            elif current == "units":
                imports.import_geojson_units(
                    store, chosen, parent.currentData(), name_combo.currentData(), symbol_combo.currentData()
                )
            else:
                assigned = {
                    position: track_units[index].currentData()
                    for position, index in enumerate(indices)
                    if index in track_units
                }
                positions, skipped = imports.import_geojson_tracks(
                    store, chosen, layer_combo.currentData(), assigned, name_combo.currentData()
                )
                more = f" {skipped} route points were skipped." if skipped else ""
                QMessageBox.information(self, "Import data", f"Assigned {positions} track positions to unit.{more}")

        modes.idToggled.connect(lambda _index, on: on and show_controls())
        name_combo.currentIndexChanged.connect(fill_table)
        symbol_combo.currentIndexChanged.connect(fill_table)
        table.itemChanged.connect(lambda item: item.column() == 0 and refresh_tracks())
        select_all.toggled.connect(tick_all)
        search.textChanged.connect(filter_rows)
        self._step("Import GeoJSON", "Import units and features from GeoJSON", page, run)
        show_controls()

    def _kml_step(self, text: str, file_name: str, pictures: dict[str, bytes]) -> None:
        """ImportKMLStep: the map layer's name, which folders to take (all at first;
        unticking one unticks those inside it and marks its parent part-ticked), and whether
        to draw the file's styles and name its points. The web app's layer is gone when the
        page reloads; this one keeps the KML, and a KMZ's pictures, in the scenario."""
        try:
            document = imports.kml_document(text)
        except ValueError as error:
            self._show_error(str(error))
            return
        folders = imports.kml_folders(document)
        selected = {folder for folder, _name in folders}
        partial: set = set()
        page = QWidget()
        body = QHBoxLayout(page)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(24)
        side = QVBoxLayout()
        side.setSpacing(8)
        side.addWidget(_heading("Vector layer name", self.font()))
        name = QLineEdit(imports.layer_name(file_name) if file_name else "")
        name.setObjectName("ImportKmlLayerName")
        name.setPlaceholderText("KML Layer 1")
        side.addWidget(name)
        if file_name:
            side.addWidget(_muted(QLabel(file_name), self.colors))
        row = QHBoxLayout()
        opener = QPushButton("Select/toggle folders to import")
        opener.setObjectName("ImportKmlFolders")
        opener.setCheckable(True)
        toggle = QPushButton("Toggle all")
        toggle.setObjectName("ImportKmlToggleAll")
        toggle.hide()
        row.addWidget(opener)
        row.addWidget(toggle)
        row.addStretch(1)
        side.addLayout(row)
        folder_box = QWidget()
        column = QVBoxLayout(folder_box)
        column.setContentsMargins(0, 8, 0, 0)
        boxes = []
        for index, (folder, label) in enumerate(folders):
            box = QCheckBox(label)
            box.setObjectName(f"ImportKmlFolder:{index}")
            column.addWidget(box)
            boxes.append((folder, box))
        folder_box.hide()
        side.addWidget(folder_box)
        opener.toggled.connect(folder_box.setVisible)
        opener.toggled.connect(toggle.setVisible)

        def show() -> None:
            for folder, box in boxes:
                box.blockSignals(True)
                if folder in partial:
                    box.setCheckState(Qt.CheckState.PartiallyChecked)
                else:
                    box.setCheckState(Qt.CheckState.Checked if folder in selected else Qt.CheckState.Unchecked)
                box.blockSignals(False)

        def clicked(folder) -> None:
            # updateSelectedFolders: a part-ticked box becomes ticked, as the web app's does,
            # and the parent is marked part-ticked whichever way it went.
            inside = imports.child_folders(folder)
            if folder in partial or folder not in selected:
                selected.update([folder, *inside])
                partial.difference_update([folder, *inside])
            else:
                selected.difference_update([folder, *inside])
                partial.difference_update(inside)
            if folder.parentNode is not None:
                partial.add(folder.parentNode)
            show()

        def toggle_all() -> None:
            if selected:
                selected.clear()
                partial.clear()
            else:
                selected.update(folder for folder, _name in folders)
            show()

        for folder, box in boxes:
            box.clicked.connect(lambda _checked, chosen=folder: clicked(chosen))
        toggle.clicked.connect(toggle_all)
        show()
        side.addSpacing(16)
        extract = QCheckBox("Extract styles from KML")
        extract.setObjectName("ImportKmlExtractStyles")
        extract.setChecked(True)
        side.addWidget(extract)
        side.addWidget(_muted(QLabel("Apply KML styling to features"), self.colors))
        point_names = QCheckBox("Show names as labels")
        point_names.setObjectName("ImportKmlPointNames")
        point_names.setChecked(True)
        side.addWidget(point_names)
        note = _muted(QLabel("Show names as labels for placemarks which contain points."), self.colors)
        note.setWordWrap(True)
        side.addWidget(note)
        side.addStretch(1)
        left = QWidget()
        left.setLayout(side)
        left.setFixedWidth(320)
        body.addWidget(left)
        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.VLine)
        divider.setStyleSheet(f"color: {self.colors.border.name()};")
        body.addWidget(divider)
        main = QVBoxLayout()
        main.addWidget(_heading("Loaded files", self.font()))
        size = len(self.loaded.get("data") or b"")
        main.addWidget(QLabel(f"{file_name or 'Pasted text'}    {_pretty_bytes(size)}    kml"))
        kept = _muted(QLabel("The layer keeps the KML inside the scenario, so it is saved with it."), self.colors)
        main.addWidget(kept)
        main.addStretch(1)
        body.addLayout(main, 1)
        self._step(
            "Import KML",
            "",
            page,
            lambda: imports.import_kml(
                self.session.store,
                imports.kml_layer_url(document, selected | partial, pictures),
                name.text() or "KML Layer 1",
                extract.isChecked(),
                point_names.isChecked(),
            ),
        )

    def _image_step(self, data: bytes, file_name: str) -> None:
        """ImportImageStep: the image layer's name and the picture with its size. The web
        app's layer points at the local file and is gone on reload; this one keeps the
        picture in the scenario. With no place given it lies over the middle of the map."""
        page = QWidget()
        body = QHBoxLayout(page)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(24)
        side = QVBoxLayout()
        side.addWidget(_heading("Image layer name", self.font()))
        name = QLineEdit(imports.layer_name(file_name))
        name.setObjectName("ImportImageLayerName")
        side.addWidget(name)
        side.addStretch(1)
        left = QWidget()
        left.setLayout(side)
        left.setFixedWidth(320)
        body.addWidget(left)
        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.VLine)
        divider.setStyleSheet(f"color: {self.colors.border.name()};")
        body.addWidget(divider)
        main = QVBoxLayout()
        picture = QPixmap()
        picture.loadFromData(data)
        shown = QLabel()
        shown.setPixmap(picture)
        view = QScrollArea()
        view.setWidget(shown)
        view.setFrameShape(QFrame.Shape.NoFrame)
        main.addWidget(view, 1)
        if not picture.isNull():
            main.addWidget(_muted(QLabel(f"Image dimensions {picture.width()}x{picture.height()}"), self.colors))
        main.addWidget(
            _muted(QLabel("The layer keeps the image inside the scenario, so it is saved with it."), self.colors)
        )
        body.addLayout(main, 1)
        self._step(
            "Import Image",
            "",
            page,
            lambda: self._place_image(data, file_name, name.text()),
        )

    def _place_image(self, data: bytes, file_name: str, name: str) -> None:
        """The image layer where the web app's map puts an image given no place: over the
        middle of the map."""
        url = imports.image_url(data, file_name)
        imports.import_image(self.session.store, url, name, reference_layers.middle_of_map(url))

    def _milx_step(self, layers: list[dict]) -> None:
        """ImportMilxStep: the layers' point graphics grouped by layer, with the symbol and
        fields the web app makes of them beside the original attributes; the ticked ones
        become units under the parent unit. No row starts ticked, as in the web app."""
        page = QWidget()
        side, main, parent = self._sidebar(page)
        side.addStretch(1)
        features = [(layer["name"], feature) for layer in layers for feature in layer["features"]]
        converted: dict[str, None] = {}
        original: dict[str, None] = {}
        for _layer, feature in features:
            converted.update(dict.fromkeys(feature["properties"]["convertedProperties"]))
            original.update(dict.fromkeys(feature["properties"]["originalProperties"]))
        converted.pop("sidc", None)
        converted.pop("name", None)
        main.addWidget(_muted(QLabel("Select which units you want to import"), self.colors))
        select_all = QCheckBox("Select all")
        select_all.setObjectName("ImportSelectAll")
        main.addWidget(select_all)
        tree = QTreeWidget()
        tree.setObjectName("ImportUnitTree")
        tree.setHeaderLabels(["Symbol", "Name", *converted, "Layer", *original])
        tree.setIconSize(QSize(32, 26))
        ratio = self.devicePixelRatioF()
        rows: list[tuple[QTreeWidgetItem, dict]] = []
        groups: dict[str, QTreeWidgetItem] = {}
        for layer_name, feature in features:
            if layer_name not in groups:
                groups[layer_name] = QTreeWidgetItem(tree, [layer_name])
                groups[layer_name].setFirstColumnSpanned(True)
            values = feature["properties"]["convertedProperties"]
            item = QTreeWidgetItem(
                groups[layer_name],
                [
                    "",
                    values.get("name") or "NN",
                    *[_cell_text(values.get(key)) for key in converted],
                    layer_name,
                    *[_cell_text(feature["properties"]["originalProperties"].get(key)) for key in original],
                ],
            )
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0, Qt.CheckState.Unchecked)
            pixmap = symbols.symbol_pixmap(values.get("sidc") or "", {"size": 20}, ratio)
            if pixmap is not None:
                item.setIcon(0, QIcon(pixmap))
            rows.append((item, feature))
        tree.expandAll()
        main.addWidget(tree, 1)
        select_all.toggled.connect(
            lambda on: [
                item.setCheckState(0, Qt.CheckState.Checked if on else Qt.CheckState.Unchecked) for item, _ in rows
            ]
        )
        self._step(
            "Import MilX",
            "",
            page,
            lambda: imports.import_milx_units(
                self.session.store,
                [feature for item, feature in rows if item.checkState(0) == Qt.CheckState.Checked],
                parent.currentData(),
            ),
        )
        self.action.setEnabled(parent.currentData() is not None)

    def _orbat_generator_step(self, rows: list) -> None:
        """ImportOrbatGeneratorStep: the parent unit and where the data comes from."""
        page = QWidget()
        side, main, parent = self._sidebar(page)
        side.addStretch(1)
        note = _muted(
            QLabel(
                'Import ORBAT generated with <a href="https://www.orbatgenerator.com/">Order of Battle Generator</a>.'
            ),
            self.colors,
        )
        note.setOpenExternalLinks(True)
        main.addWidget(note)
        main.addStretch(1)
        self._step(
            "Import from Orbat Generator",
            "",
            page,
            lambda: imports.import_orbat_generator(self.session.store, rows, parent.currentData()),
        )
        self.action.setEnabled(parent.currentData() is not None)
