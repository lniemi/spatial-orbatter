"""The ORBAT dock's Settings tab: ORBAT Mapper's ScenarioSettingsPanel.

A link to the scenario description, then one section per catalogue the scenario keeps,
closed at first as in ORBAT Mapper. Each is a ToeGrid list: Add opens the add form, which
stays open for the next entry; the Edit toggle adds tick boxes and an Edit button per row,
and a double-click edits a row in place; "Delete (N)" deletes the ticked entries that
nothing uses and names the others. ORBAT Mapper shows sensor groups and unit statuses as
plainer tables with a menu per row; here they are lists like the rest. Symbol fill colours
list a swatch with each colour, custom unit symbols their picture and SIDC symbol.

Map settings and the bounding box are forms instead: the default base map and the view
constraints (zoom range, max extent), and the box the scenario opens on. While either is
open its box shows on the map in dashed blue, and "Draw on map" takes a box dragged out
with QGIS's extent tool. The settings are kept in the scenario; the map does not apply
the base map or the view constraints yet.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsGeometry,
    QgsProject,
    QgsRectangle,
)
from qgis.gui import QgsColorButton, QgsMapToolExtent, QgsRubberBand
from qgis.PyQt.QtCore import Qt, QTimer, QUrl
from qgis.PyQt.QtGui import QColor, QDesktopServices, QFont, QIcon, QKeySequence, QPainter, QPixmap
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QShortcut,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)
from qgis.utils import iface

from plugin.editor import basemap, symbols
from plugin.editor.map_layers import map_zoom
from plugin.editor.style import PanelColors, font
from plugin.editor.symbol_picker import get_modal_sidc, primary_button_style
from plugin.editor.toe_grid import CATALOG_TABLE_STORES, GridState, ToeGrid
from plugin.editor.toe_panel import go_to_next, set_go_to_next
from plugin.scenario.store import CATALOGS
from plugin.ui.responsive_layout import FlowLayout

if TYPE_CHECKING:
    from plugin.editor.session import ScenarioSession
    from plugin.scenario.store import Changes

UOM_TYPES = (
    ("Unspecified", None),
    ("Quantity", "quantity"),
    ("Volume", "volume"),
    ("Weight", "weight"),
    ("Distance", "distance"),
)
FIELD_LABELS = {
    "name": "Name",
    "description": "Description",
    "supplyClass": "Class",
    "uom": "Unit of measure/issue",
    "code": "Abbreviation",
    "type": "Type",
    "text": "Name",
    "src": "URL/URI",
    "sidc": "Corresponding SIDC",
}
#: The swatch and symbol cells, as ORBAT Mapper's grids show them.
SWATCH_PX = 32
SYMBOL_CELL_PX = 40
#: A symbol's SIDC in its list: milsymbol in one grey, as NewMilitarySymbol draws it there.
SIDC_CELL_OPTIONS = {"size": SYMBOL_CELL_PX, "monoColor": "#7a7575"}


def _swatch(code: str) -> QIcon:
    """ScenarioSymbolColorSettings' colour cell: a square of the colour in a black border."""
    pixmap = QPixmap(SWATCH_PX, SWATCH_PX)
    colour = QColor(code)
    pixmap.fill(colour if colour.isValid() else QColor(0, 0, 0, 0))
    painter = QPainter(pixmap)
    painter.setPen(QColor("black"))
    painter.drawRect(0, 0, SWATCH_PX - 1, SWATCH_PX - 1)
    painter.end()
    return QIcon(pixmap)


def _data_uri_pixmap(src: str) -> QPixmap | None:
    """The picture in a data: URI; None for any other address."""
    data = symbols.data_uri_bytes(src)
    pixmap = QPixmap()
    return pixmap if data is not None and pixmap.loadFromData(data) else None


def _picture(src: str):
    """A custom symbol's picture cell: the picture of a data URI, the address otherwise."""
    pixmap = _data_uri_pixmap(src)
    return QIcon(pixmap) if pixmap is not None else src


def _sidc_symbol(sidc: str):
    pixmap = symbols.symbol_pixmap(sidc, SIDC_CELL_OPTIONS)
    return QIcon(pixmap) if pixmap is not None else sidc


@dataclass(frozen=True)
class _Catalog:
    """One section: the store's catalogue, ORBAT Mapper's texts for it, its ToeGrid
    columns and the fields of its forms."""

    catalog: str
    label: str
    description: str
    edit_label: str
    add_heading: str
    edit_heading: str
    empty: str
    exists: str
    #: The refusal for an entry in use; ``{name}`` is the entry's name.
    in_use: str
    columns: tuple
    fields: tuple = ("name", "description")
    go_to_next: bool = False
    #: The field a new entry must not share with another, and the one it must have.
    unique: str = "name"
    required: str = "name"
    #: Labels of this section's fields where they differ from FIELD_LABELS, and what a
    #: new entry's form starts with, as (field, text) pairs.
    labels: tuple = ()
    defaults: tuple = ()
    #: The size of the pictures in its list, and a link under it as (text, address).
    icon_px: int = 0
    link: tuple = ()


NAME_DESCRIPTION = (("Name", "name", 0, False), ("Description", "description", 0, False))
SECTIONS = (
    _Catalog(
        "equipment",
        "Equipment categories",
        "A list of equipment categories available in this scenario.",
        "Edit equipment",
        "Add new item",
        "Edit equipment category",
        "Use the Add button to add equipment categories to this scenario.",
        "Equipment category with this name already exists.",
        "{name}: Cannot delete an equipment category that is in use.",
        NAME_DESCRIPTION,
        go_to_next=True,
    ),
    _Catalog(
        "personnel",
        "Personnel categories",
        "A list of personnel categories available in this scenario.",
        "Edit personnel",
        "Add new personnel category",
        "Edit personnel category",
        "Use the Add button to add personnel categories to this scenario.",
        "Personnel category with this name already exists.",
        "{name}: Cannot delete a personnel category that is in use.",
        NAME_DESCRIPTION,
        go_to_next=True,
    ),
    _Catalog(
        "supplies",
        "Supply categories",
        "A list of supply categories available in this scenario.",
        "Edit supply categories",
        "Add new supply category",
        "Edit supply category",
        "Use the Add button to add supply categories to this scenario.",
        "Supply category with this name already exists.",
        "{name}: Cannot delete a supply category that is in use.",
        (
            ("Name", "name", 0, False),
            ("Class", "supplyClass", -1, False),
            ("Unit", "uom", -1, False),
            ("Description", "description", 0, False),
        ),
        ("name", "supplyClass", "description", "uom"),
        go_to_next=True,
    ),
    _Catalog(
        "supplyClasses",
        "Supply classes",
        "A list of supply classes available in this scenario.",
        "Edit supply classes",
        "Add new item",
        "Edit supply class",
        "Use the Add button to add supply classes to this scenario.",
        "Supply class with this name already exists.",
        "{name}: Cannot delete a supply class that is in use.",
        NAME_DESCRIPTION,
    ),
    _Catalog(
        "supplyUoMs",
        "Supply unit of measure/issue",
        "A list of unit of measures/issues available in this scenario.",
        "Edit UoM/UI",
        "Add new unit of measure/issue",
        "Edit unit of measure/issue",
        "Use the Add button to add a new unit of measure/issue to this scenario.",
        "Unit of measure/issue with this name already exists.",
        "{name}: Cannot delete an item that is in use.",
        (
            ("Name", "name", 0, False),
            ("Abbrev.", "code", -1, False),
            ("Type", "type", -1, False),
            ("Description", "description", 0, False),
        ),
        ("name", "code", "type", "description"),
    ),
    _Catalog(
        "rangeRingGroups",
        "Range ring groups",
        "Range ring groups available in this scenario.",
        "Edit groups",
        "Add new group",
        "Edit group",
        "Use the Add button to add range ring groups to this scenario.",
        "A group with this name already exists.",
        "Cannot delete a group that is in use.",
        (("Name", "name", 0, False),),
        ("name",),
    ),
    _Catalog(
        "statuses",
        "Unit statuses",
        "A list of unit statuses available in this scenario.",
        "Edit statuses",
        "Add new unit status",
        "Edit unit status",
        "Use the Add button to add unit statuses to this scenario.",
        "Unit status with this name already exists.",
        "Cannot delete unit status that is in use.",
        # A status can have a colour, which the web app shows beside it.
        (
            ("Name", "name", 0, False),
            ("Color", "color", 100, False, _swatch),
            ("Value", "color", -1, False),
            ("Description", "description", 0, False),
        ),
        ("name", "color", "description"),
        labels=(("color", "Color"),),
    ),
    _Catalog(
        "symbolFillColors",
        "Symbol fill colors",
        "Additional symbol fill colors",
        "Edit Colors",
        "Add new symbol fill color",
        "Add new symbol fill color",
        "Use the Add button to add additional symbol fill colors to this scenario.",
        "Color with same value already exists.",
        "",
        (("Name", "text", 200, False), ("Color", "code", 100, False, _swatch), ("Value", "code", 0, False)),
        ("text", "code"),
        unique="code",
        required="text",
        labels=(("code", "Fill Color"),),
        defaults=(("code", "#ffaabb"),),
        icon_px=SWATCH_PX,
    ),
    _Catalog(
        "customSymbols",
        "Custom unit symbols",
        "",
        "Edit symbols",
        "Add custom symbol",
        "Edit custom symbol",
        "Use the Add button to add additional symbols to this scenario.",
        "Custom symbol with this name already exists.",
        "{name}: Cannot delete a symbol that is in use.",
        (
            ("Icon", "src", 100, False, _picture),
            ("Name", "name", 200, False),
            ("SIDC", "sidc", 80, False, _sidc_symbol),
            ("SIDC Code", "sidc", 0, False),
        ),
        ("name", "src", "sidc"),
        defaults=(("name", "Name"), ("sidc", "10031000001100000000")),
        icon_px=SYMBOL_CELL_PX,
        link=("Documentation ↗", "https://docs.orbat-mapper.app/guide/custom-symbols"),
    ),
)


@dataclass(frozen=True)
class _Panel:
    """A section that is not a list: the map settings and the bounding box."""

    key: str
    label: str


#: ScenarioSettingsPanel's order: the map settings and the bounding box come between the
#: unit statuses and the symbol fill colours.
ORDER = (*SECTIONS[:7], _Panel("map", "Map settings"), _Panel("boundingBox", "Bounding box"), *SECTIONS[7:])
#: How the two sections draw their box on the map while open.
BOX_STROKE = QColor("#3b82f6")
BOX_FILL = QColor(59, 130, 246, 26)
WGS84 = QgsCoordinateReferenceSystem("EPSG:4326")


def _key(section) -> str:
    return section.key if isinstance(section, _Panel) else section.catalog


@dataclass
class _SectionView:
    """A section's state for the session: open, edit mode, the add form, its grid, and
    the class and unit of measure the add form keeps for the next supply category."""

    open: bool = False
    editing: bool = False
    adding: bool = False
    grid: GridState = field(default_factory=GridState)
    kept: dict = field(default_factory=dict)


def _clear(layout) -> None:
    while layout.count():
        child = layout.takeAt(0)
        if child.widget() is not None:
            child.widget().deleteLater()
        elif child.layout() is not None:
            _clear(child.layout())


class SettingsTab(QScrollArea):
    def __init__(self, session: ScenarioSession, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        content.setObjectName("SettingsContent")
        content.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.body = QVBoxLayout(content)
        self.body.setContentsMargins(16, 16, 16, 16)
        self.body.setSpacing(4)
        self.setWidget(content)
        self.colors = PanelColors(self.palette())
        self.views = {_key(section): _SectionView() for section in ORDER}
        self._delete_buttons: dict[str, QPushButton] = {}
        # The map settings' and bounding box's boxes on the map, and the extent tool that
        # draws one, with the map tool it took over from.
        self._boxes: dict[str, QgsRubberBand] = {}
        self._drawing: str | None = None
        self._extent_tool: QgsMapToolExtent | None = None
        self._previous_tool = None
        session.scenarioReplaced.connect(self._replaced)
        session.changed.connect(self._changed)
        self.build()

    def _replaced(self) -> None:
        # Entry ids are the new scenario's, so no tick or open form carries over.
        for view in self.views.values():
            view.editing = False
            view.grid = GridState(sort=view.grid.sort)
        self.build()

    def _changed(self, changes: Changes) -> None:
        if changes.catalogs or changes.info or changes.everything:
            self.build()

    def build(self) -> None:
        _clear(self.body)
        self._delete_buttons.clear()
        link = QPushButton("View scenario description →")
        link.setObjectName("SettingsScenarioDescription")
        link.setFlat(True)
        link.setCursor(Qt.CursorShape.PointingHandCursor)
        link.clicked.connect(self.session.clear_selection)
        self.body.addWidget(link, 0, Qt.AlignmentFlag.AlignRight)
        heading = QLabel("Scenario settings")
        heading.setFont(font(self.font(), 16, QFont.Weight.DemiBold))
        self.body.addWidget(heading)
        self.body.addWidget(self._muted("Scenario settings are saved as part of the scenario."))
        if self.session.store is not None:
            for section in ORDER:
                self._section(section)
        self.body.addStretch(1)
        self._draw_boxes()

    def _muted(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setWordWrap(True)
        label.setStyleSheet(f"color: {self.colors.muted_text.name()};")
        return label

    def _rule(self) -> QFrame:
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFrameShadow(QFrame.Shadow.Plain)
        line.setStyleSheet(f"color: {self.colors.border.name()};")
        return line

    # -- a section ---------------------------------------------------------------------

    def _section(self, section: _Catalog | _Panel) -> None:
        """AccordionPanel: the label with a plus or minus sign on a full-width button,
        then when open the section's list or panel."""
        view = self.views[_key(section)]
        toggle = QPushButton()
        toggle.setObjectName(f"SettingsSection:{_key(section)}")
        toggle.setFlat(True)
        toggle.setMinimumHeight(52)
        row = QHBoxLayout(toggle)
        row.setContentsMargins(0, 0, 4, 0)
        label = QLabel(section.label)
        label.setFont(font(self.font(), 14, QFont.Weight.DemiBold))
        sign = QLabel("−" if view.open else "+")
        sign.setFont(font(self.font(), 18))
        for part in (label, sign):
            part.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        row.addWidget(label)
        row.addStretch(1)
        row.addWidget(sign)
        toggle.clicked.connect(lambda: self._toggle_section(section))
        self.body.addWidget(toggle)
        if view.open and isinstance(section, _Panel):
            self._panel_body(section)
        elif view.open:
            self._section_body(section, view)
        self.body.addWidget(self._rule())

    def _toggle_section(self, section: _Catalog | _Panel) -> None:
        view = self.views[_key(section)]
        view.open = not view.open
        if not view.open and self._drawing == _key(section):
            self._stop_drawing()
        self.build()

    # -- the map settings and the bounding box ----------------------------------------------

    def _panel_body(self, panel: _Panel) -> None:
        if panel.key == "map":
            self._map_settings_body()
        else:
            self._bounding_box_body()

    def _map_settings_body(self) -> None:
        """ScenarioMapSettings: the default base map and the view constraints."""
        store = self.session.store
        settings = store.state.map_settings
        self.body.addWidget(self._subheading("Default base map"))
        base = QComboBox()
        base.setObjectName("SettingsBaseMap")
        # The web app's MapLibre base maps. Its own select reads the OpenLayers list, which
        # stays empty under MapLibre, so there it offers only "No base map" and shows a blank
        # for any other id.
        for value, text in basemap.CHOICES:
            base.addItem(text, value)
        base.setCurrentIndex(base.findData(settings.get("baseMapId")))
        base.activated.connect(lambda index: store.update_map_settings({"baseMapId": base.itemData(index)}))
        self.body.addWidget(base)
        self.body.addSpacing(12)
        self.body.addWidget(self._subheading("View constraints"))
        zoom = map_zoom(iface.mapCanvas())
        text = f"Limit the map view to a specific area and zoom range. Current zoom: {zoom:.1f}."
        self.body.addWidget(self._muted(text))
        for key, label in (("minZoom", "Min zoom"), ("maxZoom", "Max zoom")):
            self.body.addWidget(self._subheading(label))
            row = QHBoxLayout()
            box = QSpinBox()
            box.setObjectName(f"Settings:{key}")
            # One below the range stands for no limit, which Clear also sets.
            box.setRange(-1, 28)
            box.setSpecialValueText("Not set")
            box.setValue(int(settings[key]) if settings.get(key) is not None else -1)
            box.editingFinished.connect(
                lambda field=box, name=key: store.update_map_settings(
                    {name: field.value() if field.value() >= 0 else None}
                )
            )
            clear = QPushButton("Clear")
            clear.setObjectName(f"SettingsClear:{key}")
            clear.setFlat(True)
            clear.setEnabled(settings.get(key) is not None)
            clear.clicked.connect(lambda _checked=False, name=key: store.update_map_settings({name: None}))
            row.addWidget(box, 1)
            row.addWidget(clear)
            self.body.addLayout(row)
        self.body.addSpacing(8)
        self.body.addWidget(self._subheading("Max extent"))
        extent = settings.get("maxExtent")
        self.body.addWidget(self._box_text(extent, "SW: {s:.4f}, {w:.4f} — NE: {n:.4f}, {e:.4f}"))
        self.body.addLayout(
            self._box_buttons(
                "map",
                (
                    self._draw_button("map", lambda box: store.update_map_settings({"maxExtent": box})),
                    ("Set from map view", lambda: store.update_map_settings({"maxExtent": self._view_box()}), True),
                    ("Clear", lambda: store.update_map_settings({"maxExtent": None}), extent is not None),
                ),
            )
        )

    def _bounding_box_body(self) -> None:
        """ScenarioBoundingBox: the box the scenario opens on, and the ways to set it."""
        store = self.session.store
        state = store.state
        box = state.bounding_box
        self.body.addWidget(
            self._muted("Define a bounding box to set the initial map view when the scenario is loaded.")
        )
        current = self._muted("Current bounding box")
        current.setFont(font(self.font(), 14, QFont.Weight.Medium))
        self.body.addWidget(current)
        self.body.addWidget(self._box_text(box, "SW: {s:.4f}°, {w:.4f}° — NE: {n:.4f}°, {e:.4f}°"))
        picked = [state.unit_map[unit_id] for unit_id in self.session.selected_unit_ids if unit_id in state.unit_map]
        self.body.addLayout(
            self._box_buttons(
                "boundingBox",
                (
                    self._draw_button("boundingBox", store.set_bounding_box),
                    ("Set from map view", lambda: store.set_bounding_box(self._view_box()), True),
                    ("Set from units", lambda: self._set_box_from(state.unit_map.values()), True),
                    ("Set from selected units", lambda: self._set_box_from(picked), bool(picked)),
                    ("Zoom to bbox", lambda: self._zoom_to(box), box is not None),
                    ("Clear", lambda: store.set_bounding_box(None), box is not None),
                ),
            )
        )

    def _subheading(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setFont(font(self.font(), 14, QFont.Weight.Medium))
        return label

    def _box_text(self, box, pattern: str) -> QLabel:
        if not box:
            return self._muted("Not set")
        west, south, east, north = box
        return QLabel(pattern.format(w=west, s=south, e=east, n=north))

    def _box_buttons(self, key: str, buttons: tuple) -> FlowLayout:
        """The web app's wrapping row of small outline buttons; "Cancel drawing" is its
        primary button."""
        row = FlowLayout(spacing=8)
        for text, handler, enabled in buttons:
            button = QPushButton(text)
            button.setObjectName(f"SettingsBox:{key}:{text}")
            button.setEnabled(enabled)
            if text == "Cancel drawing":
                # A small button like its neighbours, only in the primary colours.
                button.setStyleSheet(primary_button_style(self.palette()) + " QPushButton { padding: 4px 8px; }")
            button.clicked.connect(lambda _checked=False, act=handler: act())
            row.addWidget(button)
        return row

    def _draw_button(self, key: str, done) -> tuple:
        """ "Draw on map", or "Cancel drawing" while the box is being dragged out."""
        if self._drawing == key:
            return ("Cancel drawing", self._stop_drawing, True)
        return ("Draw on map", lambda: self._start_drawing(key, done), True)

    def _start_drawing(self, key: str, done) -> None:
        """A box dragged on the map with QGIS's extent tool, then the map's tool back."""
        canvas = iface.mapCanvas()
        self._stop_drawing()
        self._previous_tool = canvas.mapTool()
        tool = QgsMapToolExtent(canvas)

        def drawn(extent: QgsRectangle) -> None:
            box = self._to_lon_lat_box(extent)
            self._stop_drawing()
            done(box)

        tool.extentChanged.connect(drawn)
        self._extent_tool, self._drawing = tool, key
        canvas.setMapTool(tool)
        self.build()

    def _stop_drawing(self) -> None:
        canvas = iface.mapCanvas()
        tool, self._extent_tool, self._drawing = self._extent_tool, None, None
        if tool is not None and canvas.mapTool() is tool:
            if self._previous_tool is not None:
                canvas.setMapTool(self._previous_tool)
            else:
                canvas.unsetMapTool(tool)
        self._previous_tool = None
        if tool is not None:
            tool.deleteLater()
            self.build()

    def _to_lon_lat_box(self, extent: QgsRectangle) -> list[float]:
        canvas = iface.mapCanvas()
        to_wgs84 = QgsCoordinateTransform(canvas.mapSettings().destinationCrs(), WGS84, QgsProject.instance())
        box = to_wgs84.transformBoundingBox(extent)
        return [box.xMinimum(), box.yMinimum(), box.xMaximum(), box.yMaximum()]

    def _view_box(self) -> list[float]:
        """getMapViewBbox: what the map shows now."""
        return self._to_lon_lat_box(iface.mapCanvas().extent())

    def _set_box_from(self, units) -> None:
        """setFromUnits: the units' positions now, the box grown a tenth each way (0.01°
        where it has no width or height)."""
        points = [(unit.get("_state") or {}).get("location") for unit in units]
        points = [point for point in points if point]
        if not points:
            return
        west, east = min(p[0] for p in points), max(p[0] for p in points)
        south, north = min(p[1] for p in points), max(p[1] for p in points)
        dx = 0.01 if east == west else (east - west) * 0.1
        dy = 0.01 if north == south else (north - south) * 0.1
        self.session.store.set_bounding_box([west - dx, south - dy, east + dx, north + dy])

    def _zoom_to(self, box) -> None:
        canvas = iface.mapCanvas()
        to_canvas = QgsCoordinateTransform(WGS84, canvas.mapSettings().destinationCrs(), QgsProject.instance())
        canvas.setExtent(to_canvas.transformBoundingBox(QgsRectangle(*box)))
        canvas.refresh()

    def _draw_boxes(self) -> None:
        """The max extent and the bounding box on the map while their sections are open,
        in the web app's dashed blue."""
        state = self.session.store.state if self.session.store is not None else None
        shown = {
            "map": state.map_settings.get("maxExtent") if state else None,
            "boundingBox": state.bounding_box if state else None,
        }
        canvas = iface.mapCanvas()
        for key, box in shown.items():
            band = self._boxes.get(key)
            if band is None:
                band = self._boxes[key] = QgsRubberBand(canvas, Qgis.GeometryType.Polygon)
                band.setStrokeColor(BOX_STROKE)
                band.setFillColor(BOX_FILL)
                band.setWidth(2)
                band.setLineStyle(Qt.PenStyle.DashLine)
            band.reset(Qgis.GeometryType.Polygon)
            if box and self.views[key].open and self.isVisible():
                band.setToGeometry(QgsGeometry.fromRect(QgsRectangle(*box)), WGS84)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._draw_boxes()

    def hideEvent(self, event) -> None:
        # The boxes belong to the open sections, which are out of sight now.
        for band in self._boxes.values():
            band.reset(Qgis.GeometryType.Polygon)
        super().hideEvent(event)

    def _entries(self, section: _Catalog) -> dict:
        return getattr(self.session.store.state, CATALOGS[section.catalog][0])

    def _rows(self, section: _Catalog) -> list[dict]:
        state = self.session.store.state
        rows = []
        for entry_id, entry in self._entries(section).items():
            # A fill colour's name is its text.
            name = entry.get("name") or entry.get("text") or ""
            row = {"id": entry_id, "name": name, "description": entry.get("description") or ""}
            for key in section.fields:
                row.setdefault(key, entry.get(key) or "")
            if section.catalog == "supplies":
                row["supplyClass"] = (state.supply_class_map.get(entry.get("supplyClass") or "") or {}).get(
                    "name"
                ) or ""
                uom = state.supply_uom_map.get(entry.get("uom") or "") or {}
                row["uom"] = uom.get("code") or uom.get("name") or ""
            elif section.catalog == "supplyUoMs":
                row["code"] = entry.get("code") or ""
                row["type"] = entry.get("type") or ""
            rows.append(row)
        return rows

    def _section_body(self, section: _Catalog, view: _SectionView) -> None:
        rows = self._rows(section)
        view.grid.keep(rows)
        if section.description:
            self.body.addWidget(self._muted(section.description))
        header = QHBoxLayout()
        delete = QPushButton()
        delete.setObjectName(f"SettingsDelete:{section.catalog}")
        delete.clicked.connect(lambda: self._delete_ticked(section))
        self._delete_buttons[section.catalog] = delete
        header.addWidget(delete)
        header.addStretch(1)
        edit = QPushButton("Done editing" if view.editing else section.edit_label)
        edit.setObjectName(f"SettingsEdit:{section.catalog}")
        edit.setCheckable(True)
        edit.setChecked(view.editing)
        edit.setVisible(bool(rows))
        edit.toggled.connect(lambda on: self._set_editing(section, on))
        header.addWidget(edit)
        add = QPushButton("Hide form" if view.adding else "Add")
        add.setObjectName(f"SettingsAdd:{section.catalog}")
        add.clicked.connect(lambda: self._toggle_adding(section))
        header.addWidget(add)
        self.body.addLayout(header)
        self._show_ticked(section)
        if view.adding:
            self.body.addWidget(self._form(section, view))
        if rows:
            self.body.addWidget(
                ToeGrid(
                    section.columns,
                    rows,
                    view.grid,
                    editing=view.editing,
                    locked=False,
                    rebuild=self.build,
                    row_form=lambda row, following: self._form(section, view, row, following),
                    ticks_changed=lambda: self._show_ticked(section),
                    double_clicked=lambda entry_id: self._edit_row(section, entry_id),
                    name=f"SettingsGrid:{section.catalog}",
                    icon_px=section.icon_px,
                    store=CATALOG_TABLE_STORES.get(section.catalog),
                )
            )
        else:
            self.body.addWidget(self._muted(section.empty))
        if section.link:
            text, address = section.link
            link = QPushButton(text)
            link.setObjectName(f"SettingsLink:{section.catalog}")
            link.setFlat(True)
            link.setCursor(Qt.CursorShape.PointingHandCursor)
            link.setStyleSheet(f"color: {self.colors.muted_text.name()};")
            link.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(address)))
            self.body.addWidget(link, 0, Qt.AlignmentFlag.AlignHCenter)

    def _show_ticked(self, section: _Catalog) -> None:
        count = len(self.views[section.catalog].grid.ticked)
        button = self._delete_buttons[section.catalog]
        button.setText(f"Delete ({count})")
        button.setVisible(bool(count))

    def _set_editing(self, section: _Catalog, on: bool) -> None:
        view = self.views[section.catalog]
        view.editing = on
        if not on:
            view.grid.leave_edit_mode()
        self.build()

    def _toggle_adding(self, section: _Catalog) -> None:
        view = self.views[section.catalog]
        view.adding = not view.adding
        self.build()

    def start_adding(self, catalog: str) -> None:
        """Open the add form of ``catalog`` ("equipment", "personnel", ...)."""
        self.views[catalog].adding = True
        self.build()

    def _edit_row(self, section: _Catalog, entry_id: str) -> None:
        view = self.views[section.catalog]
        view.editing = True
        view.grid.edited = entry_id
        self.build()

    # -- forms ---------------------------------------------------------------------------

    def _input(self, section: _Catalog, name: str, entry: dict, kept: dict) -> tuple[QWidget, object]:
        """A form field and the function that reads its value; a new entry's fields start
        from the section's defaults."""
        entry = entry or dict(section.defaults)
        value = entry.get(name)
        if section.catalog == "symbolFillColors" and name == "code":
            button = QgsColorButton()
            button.setObjectName("Settings:code")
            button.setColor(QColor(value or "#ffaabb"))
            return button, lambda: button.color().name()
        if name == "src":
            text = QPlainTextEdit(value or "")
            text.setObjectName("Settings:src")
            text.setPlaceholderText("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAA...")
            text.setToolTip("Data URIs are supported")
            text.setFixedHeight(56)
            return text, lambda: text.toPlainText().strip()
        if name == "sidc":
            return self._sidc_input(value or "")
        widget = self._plain_input(name, entry, kept)
        read = (lambda: widget.currentData()) if isinstance(widget, QComboBox) else (lambda: widget.text().strip())
        return widget, read

    def _sidc_input(self, sidc: str) -> tuple[QWidget, object]:
        """AddCustomSymbolForm's SIDC: its symbol, the code, and the symbol picker."""
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        preview = QLabel()
        line = QLineEdit(sidc)
        line.setObjectName("Settings:sidc")
        picker = QPushButton("Open picker")
        picker.setObjectName("SettingsSidcPicker")

        def show(code: str) -> None:
            pixmap = symbols.symbol_pixmap(code, {"size": 32, "fillColor": "#f7f7f7"}) if len(code) >= 20 else None
            preview.setPixmap(pixmap if pixmap is not None else QPixmap())

        def pick() -> None:
            chosen = get_modal_sidc(self, self.session, line.text())
            if chosen and chosen.get("sidc"):
                line.setText(chosen["sidc"])

        line.textChanged.connect(show)
        picker.clicked.connect(pick)
        show(sidc)
        row.addWidget(preview)
        row.addWidget(line, 1)
        row.addWidget(picker)
        return box, lambda: line.text().strip()

    def _plain_input(self, name: str, entry: dict, kept: dict) -> QWidget:
        state = self.session.store.state
        if name in ("supplyClass", "uom"):
            widget = QComboBox()
            widget.addItem("Unspecified", None)
            entries = state.supply_class_map if name == "supplyClass" else state.supply_uom_map
            detail = "description" if name == "supplyClass" else "code"
            for entry_id, choice in entries.items():
                text = choice.get("name") or ""
                widget.addItem(f"{text} ({choice[detail]})" if choice.get(detail) else text, entry_id)
            widget.setCurrentIndex(max(0, widget.findData(entry.get(name) or kept.get(name))))
        elif name == "type":
            widget = QComboBox()
            for text, value in UOM_TYPES:
                widget.addItem(text, value)
            widget.setCurrentIndex(max(0, widget.findData(entry.get("type") or None)))
        else:
            widget = QLineEdit(entry.get(name) or "")
        widget.setObjectName(f"Settings:{name}")
        return widget

    def _form(self, section: _Catalog, view: _SectionView, row: dict | None = None, following: str | None = None):
        """AddNameDescriptionForm, AddSupplyCategoryForm and AddSupplyUoMForm: a new entry,
        or ``row``'s entry edited in place of the row."""
        store = self.session.store
        entries = self._entries(section)
        entry = (entries.get(row["id"]) or {}) if row else {}
        form = QFrame()
        form.setObjectName("SettingsRowForm" if row else "SettingsAddForm")
        form.setAutoFillBackground(bool(row))
        layout = QVBoxLayout(form)
        layout.setContentsMargins(*((8, 12, 8, 12) if row else (0, 8, 0, 8)))
        layout.setSpacing(12)
        heading = QLabel(section.edit_heading if row else section.add_heading)
        heading.setFont(font(self.font(), 14, QFont.Weight.DemiBold))
        layout.addWidget(heading)
        grid = QGridLayout()
        grid.setHorizontalSpacing(24)
        grid.setVerticalSpacing(4)
        inputs, readers = {}, {}
        labels = {**FIELD_LABELS, **dict(section.labels)}
        for index, name in enumerate(section.fields):
            widget, read = self._input(section, name, entry, {} if row else view.kept)
            inputs[name], readers[name] = widget, read
            line, column = divmod(index, 2)
            grid.addWidget(QLabel(labels[name]), 2 * line, column)
            grid.addWidget(widget, 2 * line + 1, column)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)

        footer = QHBoxLayout()
        if row and section.go_to_next:
            next_on_save = QCheckBox("Go to next on save")
            next_on_save.setObjectName("SettingsGoToNext")
            next_on_save.setChecked(go_to_next())
            next_on_save.toggled.connect(set_go_to_next)
            footer.addWidget(next_on_save)
        footer.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.setObjectName("SettingsCancel")
        cancel.setFlat(True)
        footer.addWidget(cancel)
        save = QPushButton("Save")
        save.setObjectName("SettingsSave")
        save.setStyleSheet(primary_button_style(self.palette()))
        footer.addWidget(save)
        layout.addLayout(footer)

        def values() -> dict:
            return {name: read() or None for name, read in readers.items()}

        def submit() -> None:
            data = values()
            if not data[section.required]:
                inputs[section.required].setFocus()
                return
            clash = any(
                other.get(section.unique) == data[section.unique] and other_id != (row or {}).get("id")
                for other_id, other in entries.items()
            )
            if clash:
                self._notify(section.exists)
                return
            if row:
                view.grid.edited = following if section.go_to_next and go_to_next() else None
                store.update_catalog_entry(section.catalog, row["id"], data)
            else:
                view.kept = {key: data.get(key) for key in ("supplyClass", "uom")}
                store.add_catalog_entry(section.catalog, {key: value for key, value in data.items() if value})
            self.build()

        def cancel_form() -> None:
            if row:
                self._set_editing(section, False)
            else:
                self._toggle_adding(section)

        save.clicked.connect(submit)
        cancel.clicked.connect(cancel_form)
        for widget in inputs.values():
            if isinstance(widget, QLineEdit):
                widget.returnPressed.connect(submit)
        context = Qt.ShortcutContext.WidgetWithChildrenShortcut
        QShortcut(QKeySequence("Ctrl+Return"), form, submit, context=context)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), form, cancel_form, context=context)
        focus_later = QTimer(form)
        focus_later.setSingleShot(True)
        focus_later.timeout.connect(inputs[section.required].setFocus)
        focus_later.start(0)
        return form

    # -- deleting ------------------------------------------------------------------------

    def _delete_ticked(self, section: _Catalog) -> None:
        """One undo step for every entry that nothing uses; the others stay ticked, and
        each is named in a message."""
        store = self.session.store
        view = self.views[section.catalog]
        entries = self._entries(section)
        refused = []
        with store.transaction(f"Delete {section.label.lower()}"):
            for entry_id in list(view.grid.ticked):
                name = (entries.get(entry_id) or {}).get("name") or entry_id
                if store.delete_catalog_entry(section.catalog, entry_id):
                    view.grid.ticked.discard(entry_id)
                else:
                    refused.append(name)
        for name in refused:
            self._notify(section.in_use.format(name=name))
        self.build()

    def _notify(self, text: str) -> None:
        iface.messageBar().pushMessage("spatial-orbatter", text, level=Qgis.Critical, duration=6)
