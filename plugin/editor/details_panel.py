"""The details dock: ORBAT Mapper's right panel.

It shows the scenario's info when nothing is selected, otherwise the active unit or event,
and edits them through the store. Each page rebuilds its widgets from the store when the
session says something changed.
"""

from __future__ import annotations

import json
import math
from typing import TYPE_CHECKING, Callable

from qgis.core import (
    Qgis,
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCsException,
    QgsNetworkAccessManager,
    QgsProject,
)
from qgis.gui import QgsColorButton, QgsDockWidget, QgsRangeSlider
from qgis.PyQt.QtCore import QDateTime, QEvent, QPoint, QSize, Qt, QTimer, QTimeZone, QUrl, pyqtSignal
from qgis.PyQt.QtGui import QBrush, QColor, QFont, QFontDatabase, QIcon, QPainter, QPen, QPixmap
from qgis.PyQt.QtNetwork import QNetworkRequest
from qgis.PyQt.QtWidgets import (
    QActionGroup,
    QApplication,
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)
from qgis.utils import iface

from plugin.core.field_schema import SID_INDEX
from plugin.core.settings import SpatialOrbatterSettings as Settings
from plugin.editor import symbols
from plugin.editor.control_measure_layers import ZOOM0_METRES_PER_PIXEL
from plugin.editor.feature_layers import feature_kind, first_position, geometry_icon, reference_position
from plugin.editor.feature_stats import geometry_rows
from plugin.editor.feature_style import FeatureStyleTab
from plugin.editor.feature_transform_tab import FeatureTransformTab, TransformPreview, TransformSettings
from plugin.editor.map_layers import map_zoom, screen_offset
from plugin.editor.style import ElidedLabel, PanelColors, font
from plugin.editor.symbol_picker import get_modal_sidc
from plugin.editor.time_dialog import ask_time
from plugin.editor.toe_panel import ToeTab, ToeView
from plugin.editor.track_layers import unit_speed_mps
from plugin.extensions import registry as extensions
from plugin.scenario import feature_state_geometry
from plugin.scenario.codec import new_id
from plugin.scenario.control_measures import (
    DEFAULT_POINT_SYMBOL_SIZE,
    converted_point_symbol,
    is_control_measure,
    is_point_symbol,
    resized_point_symbol,
)
from plugin.scenario.coordinates import parse_coordinate_string
from plugin.scenario.short_names import MAX_LENGTHS as SHORT_NAME_MAX_LENGTHS
from plugin.scenario.short_names import create_short_unit_name
from plugin.scenario.sidc import CUSTOM_SYMBOL_PREFIX, SYMBOL_FILL_COLORS, set_sid
from plugin.scenario.symbology import STANDARD_IDENTITY_VALUES
from plugin.scenario.track_assignment import is_assignable_track

if TYPE_CHECKING:
    from plugin.editor.session import ScenarioSession

SYMBOLOGY_STANDARDS = {"2525d": "MIL-STD-2525D", "2525e": "MIL-STD-2525E", "app6d": "APP-6D"}
#: ORBAT Mapper's text amplifiers by letter, and where each sits in the 3 x 5 grid around
#: the frame, as (column, row, letter, name): land and everything else, then sea surface,
#: sea subsurface and air, the sets in SEA_AND_AIR_SETS.
TEXT_AMPLIFIERS = {"G": "staffComments", "H": "additionalInformation", "T": "uniqueDesignation", "M": "higherFormation"}
LAND_AMPLIFIER_FIELDS = (
    (3, 2, "G", "Staff Comments"),
    (3, 3, "H", "Additional Information"),
    (1, 4, "T", "Unique Designation"),
    (3, 4, "M", "Higher Formation"),
)
SEA_AND_AIR_AMPLIFIER_FIELDS = ((3, 1, "T", "Unique Designation"), (3, 4, "G", "Staff Comments"))
SEA_AND_AIR_SETS = ("01", "30", "35")
MIN_MAP_SYMBOL_SIZE, MAX_MAP_SYMBOL_SIZE = 8, 120
#: How long a size or rotation control sits still before its value is written.
SYMBOL_COMMIT_MS = 120
MIXED_VALUES = "Mixed values in current selection."
RING_UNITS = ("m", "km", "mi", "nmi")
#: RingStylePopover's defaults for what a ring's style leaves out.
RING_STYLE_DEFAULTS = {"fill": None, "fill-opacity": 0.5, "stroke": "#f43f5e", "stroke-width": 2, "stroke-opacity": 1}
SPEED_UNITS = ("m/s", "km/h", "mph", "knots", "ft/s")
#: The Properties tab's rows: the key in ``unit.properties`` and its label.
UNIT_SPEED_PROPERTIES = (("averageSpeed", "Average speed"), ("maxSpeed", "Maximum speed"))


def _clear(layout) -> None:
    while layout.count():
        child = layout.takeAt(0)
        if child.widget() is not None:
            child.widget().deleteLater()
        elif child.layout() is not None:
            _clear(child.layout())


def _format_speed(speed: dict | None) -> str:
    """``formatSpeed``: one decimal and the unit, m/s for an unknown one."""
    if not speed:
        return "Not set"
    uom = speed.get("uom")
    return f"{float(speed.get('value') or 0):.1f} {uom if uom in SPEED_UNITS else 'm/s'}"


class _Picture(QLabel):
    """A unit's picture, as wide as the page leaves room for and as tall as its proportions
    make it. It never sets the page's width: scaled once to a fixed width, it made the page
    scroll sideways as soon as the vertical scroll bar took its share."""

    def __init__(self) -> None:
        super().__init__()
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._source = QPixmap()
        self._fitted_width = -1

    def set_source(self, pixmap: QPixmap) -> None:
        self._source = pixmap
        self._fitted_width = -1
        self._fit()

    def clear(self) -> None:
        self._source = QPixmap()
        self._fitted_width = -1
        super().clear()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()

    def _fit(self) -> None:
        width = self.width()
        # Setting the height below resizes the label again, at the same width.
        if self._source.isNull() or width <= 0 or width == self._fitted_width:
            return
        self._fitted_width = width
        ratio = self.devicePixelRatioF()
        scaled = self._source.scaledToWidth(round(width * ratio), Qt.TransformationMode.SmoothTransformation)
        scaled.setDevicePixelRatio(ratio)
        self.setPixmap(scaled)
        self.setFixedHeight(round(scaled.height() / ratio))


class _Page(QScrollArea):
    """A scrolling page whose content is rebuilt by ``build``."""

    def __init__(self, session: ScenarioSession, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        # A click on the background takes the focus, so an input that commits when it loses
        # the focus does so, as on the web.
        content.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.body = QVBoxLayout(content)
        self.body.setContentsMargins(16, 16, 16, 16)
        self.body.setSpacing(12)
        self.setWidget(content)
        self.colors = PanelColors(self.palette())

    def heading(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setWordWrap(True)
        label.setFont(font(self.font(), 16, QFont.Weight.DemiBold))
        return label

    def muted(self, text: str, size: int = 14) -> QLabel:
        label = QLabel(text)
        label.setWordWrap(True)
        label.setFont(font(self.font(), size))
        label.setStyleSheet(f"color: {self.colors.muted_text.name()};")
        return label

    def field(self, layout, label: str, value: str, markdown: bool = False, link: bool = False) -> None:
        """One ``DescriptionItem``: a muted term over its value."""
        term = self.muted(label)
        term.setFont(font(self.font(), 14, QFont.Weight.Medium))
        layout.addWidget(term)
        if link:
            value_label = QLabel(f'<a href="{value}">{value}</a>')
            value_label.setOpenExternalLinks(True)
        else:
            value_label = QLabel(value)
        if markdown:
            value_label.setTextFormat(Qt.TextFormat.MarkdownText)
            value_label.setOpenExternalLinks(True)
        value_label.setWordWrap(True)
        value_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        value_label.setFont(font(self.font(), 14))
        value_label.setContentsMargins(0, 0, 0, 8)
        layout.addWidget(value_label)

    def buttons(self, *pairs) -> QHBoxLayout:
        row = QHBoxLayout()
        for text, handler in pairs:
            button = QPushButton(text)
            button.clicked.connect(lambda _checked=False, h=handler: h())
            row.addWidget(button)
        row.addStretch(1)
        return row


class ScenarioInfoPage(_Page):
    def __init__(self, session: ScenarioSession, parent: QWidget | None = None) -> None:
        super().__init__(session, parent)
        self.editing = False

    def build(self) -> None:
        _clear(self.body)
        if not self.session.is_open:
            self.body.addWidget(self.muted("No scenario is open."))
            self.body.addStretch(1)
            return
        state = self.session.store.state
        info = state.info
        self.body.addWidget(self.heading(info.get("name") or "Untitled scenario"))
        tabs = QTabWidget()
        tabs.setDocumentMode(True)
        details = QWidget()
        layout = QVBoxLayout(details)
        layout.setContentsMargins(0, 12, 0, 0)
        if self.editing:
            self._edit_form(layout)
        else:
            self.field(layout, "Description", info.get("description") or "", markdown=True)
            start = info.get("startTime")
            if start is not None:
                self.field(layout, "Start time", self.session.format_pattern(start, "yyyy-MM-ddTHH:mm:sst"))
            self.field(layout, "Time zone name", info.get("timeZone") or "UTC")
            self.field(
                layout, "Symbology standard", SYMBOLOGY_STANDARDS.get(info.get("symbologyStandard") or "2525d", "")
            )
            self.field(layout, "Number of units", str(len(state.unit_map)))
            layout.addLayout(self.buttons(("Edit", self._start_edit)))
        layout.addStretch(1)
        tabs.addTab(details, "Details")
        self.body.addWidget(tabs, 1)

    def _start_edit(self) -> None:
        self.editing = True
        self.build()

    def _edit_form(self, layout) -> None:
        info = self.session.store.state.info
        form = QFormLayout()
        name = QLineEdit(info.get("name") or "")
        description = QPlainTextEdit(info.get("description") or "")
        zone = QComboBox()
        zone.setEditable(True)
        zone.addItems(sorted(bytes(z).decode() for z in QTimeZone.availableTimeZoneIds()))
        zone.setCurrentText(info.get("timeZone") or "UTC")
        start = QDateTimeEdit()
        start.setDisplayFormat("yyyy-MM-dd HH:mm")
        start.setCalendarPopup(True)
        shown = self.session.scenario_datetime(info.get("startTime") or 0)
        start.setDateTime(QDateTime(shown.date(), shown.time()))
        standard = QComboBox()
        for code, label in SYMBOLOGY_STANDARDS.items():
            standard.addItem(label, code)
        standard.setCurrentIndex(max(0, standard.findData(info.get("symbologyStandard") or "2525d")))
        form.addRow("Name", name)
        form.addRow("Description", description)
        form.addRow("Start time", start)
        form.addRow("Time zone", zone)
        form.addRow("Symbology standard", standard)
        layout.addLayout(form)

        def save() -> None:
            chosen_zone = QTimeZone(zone.currentText().encode())
            if not chosen_zone.isValid():
                chosen_zone = QTimeZone(b"UTC")
            moment = QDateTime(start.date(), start.time(), chosen_zone)
            self.session.store.update_scenario_info(
                {
                    "name": name.text(),
                    "description": description.toPlainText(),
                    "startTime": moment.toMSecsSinceEpoch(),
                    "timeZone": zone.currentText(),
                    "symbologyStandard": standard.currentData(),
                }
            )
            self.editing = False
            self.build()

        def cancel() -> None:
            self.editing = False
            self.build()

        layout.addLayout(self.buttons(("Save", save), ("Cancel", cancel)))


class _SpeedInput(QWidget):
    """ORBAT Mapper's PropertyInput: a number and its unit of measure. It finishes when the
    focus leaves both, or on Enter or Esc, as the web input does on blur."""

    finished = pyqtSignal(str, str)

    def __init__(self, speed: dict | None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        value = (speed or {}).get("value")
        self.value = QLineEdit("" if value is None else f"{value}")
        self.value.setObjectName("UnitPropertyValue")
        self.uom = QComboBox()
        self.uom.setObjectName("UnitPropertyUom")
        self.uom.addItems(SPEED_UNITS)
        self.uom.setCurrentText((speed or {}).get("uom") or "km/h")
        layout.addWidget(self.value, 1)
        layout.addWidget(self.uom)
        self._done = False
        for widget in (self.value, self.uom):
            widget.installEventFilter(self)
        self.value.returnPressed.connect(self._finish)

    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.Type.FocusOut:
            # Wait until the focus has landed: moving between the number and its unit, or
            # opening the list of units, keeps the input open.
            QTimer.singleShot(0, self._focus_left)
        elif event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            self._finish()
            return True
        return False

    def _focus_left(self) -> None:
        focus = QApplication.focusWidget()
        if focus is None or focus in (self.value, self.uom) or self.uom.view().isVisible():
            return
        self._finish()

    def _finish(self) -> None:
        if not self._done:
            self._done = True
            self.finished.emit(self.value.text(), self.uom.currentText())


#: The unit page's Transform tab, after Details, Map symbol, Unit state, TO&E/S, Map
#: display and Properties.
UNIT_TRANSFORM_TAB = 6


class UnitPage(_Page):
    zoomRequested = pyqtSignal(list)
    #: Centre the map on these units, keeping its zoom.
    panRequested = pyqtSignal(list)

    def __init__(self, session: ScenarioSession, parent: QWidget | None = None) -> None:
        super().__init__(session, parent)
        self.unit_id = ""
        self.editing = False
        self.image_editing = False
        self.tab_index = 0
        self._image_url = ""
        self._image = _Picture()
        # Unsaved text amplifiers survive rebuilds, which the clock causes during playback.
        self.amplifier_draft: dict | None = None
        self._preview: QLabel | None = None
        # Set while the Map symbol tab writes its own size or rotation: its controls already
        # show the value, and a rebuild would cut off a drag. The other tabs catch up when
        # the user switches to them.
        self._keep_widgets = False
        self._stale = False
        self._pending: dict = {}
        self._commit_timer = QTimer(self)
        self._commit_timer.setSingleShot(True)
        self._commit_timer.setInterval(SYMBOL_COMMIT_MS)
        self._commit_timer.timeout.connect(self._commit_pending)
        #: (unit id, ring name) of the range ring whose edit form is open.
        self._edited_ring: tuple | None = None
        #: (unit id, property key) of the Properties tab value whose input is open.
        self._edited_property: tuple | None = None
        self.toe_view = ToeView()
        self._toe_index = -1
        # The Transform tab's operations and its preview on the map, kept across units.
        self.transform_settings = TransformSettings()
        self.transform_preview = TransformPreview(iface.mapCanvas())
        self._transform_tab: FeatureTransformTab | None = None

    def show_unit(self, unit_id: str, editing: bool = False, image_editing: bool = False) -> None:
        """Show a unit; ``editing`` opens the edit form and ``image_editing`` the image
        form, both on the Details tab. Otherwise the open tab stays open, as in ORBAT
        Mapper, where every unit shares it."""
        if editing or image_editing:
            self.tab_index = 0
        if unit_id != self.unit_id:
            self._edited_ring = self._edited_property = None
        self.unit_id = unit_id
        self.editing = editing
        self.image_editing = image_editing and not editing
        self.build()

    def build(self) -> None:
        if self._keep_widgets:
            self._stale = True
            return
        self._stale = False
        # The image label survives rebuilds, so a loaded picture is not fetched again.
        self.body.removeWidget(self._image)
        self._image.setParent(None)
        self._transform_tab = None
        self.transform_preview.clear()
        _clear(self.body)
        store = self.session.store
        unit = store.state.unit_map.get(self.unit_id) if store else None
        if unit is None:
            return
        multi = self._multi()
        media = unit.get("media") or []
        # With several units selected the picture is left out, as in the web app.
        url = media[0].get("url") if media and not multi else ""
        if url:
            self.body.addWidget(self._image)
            if url != self._image_url:
                self._load_image(url)
        self._image_url = url
        if multi:
            self._multi_header()
        else:
            self._unit_header(unit)
        self.body.addLayout(self._actions(unit))

        tabs = QTabWidget()
        tabs.setDocumentMode(True)
        tabs.addTab(self._multi_note() if multi else self._details_tab(unit), "Details")
        tabs.addTab(self._symbol_tab(unit), "Map symbol")
        tabs.addTab(self._multi_state_tab(unit) if multi else self._state_tab(unit), "Unit state")
        # "&&" because Qt takes a single ampersand for a keyboard mnemonic.
        self._toe_index = tabs.addTab(ToeTab(self.session, unit, self.toe_view, self.build), "TO&&E/S")
        tabs.addTab(self._display_tab(unit), "Map display")
        tabs.addTab(self._properties_tab(unit), "Properties")
        # The selected units' places as a feature: buffered, hulled and so on. Built when
        # it is the tab showing: its lists of layers and features cost 7 ms a selection.
        if self.tab_index == UNIT_TRANSFORM_TAB:
            self._transform_tab = FeatureTransformTab(
                self.session, self.transform_settings, self.transform_preview, True, unit_mode=True
            )
            tabs.addTab(self._transform_tab, "Transform")
        else:
            tabs.addTab(QWidget(), "Transform")
        tabs.setCurrentIndex(self.tab_index)
        tabs.currentChanged.connect(self._tab_changed)
        self.body.addWidget(tabs, 1)

    def _multi_note(self) -> QWidget:
        """A tab the web app does not offer for several units at once."""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 12, 0, 0)
        layout.addWidget(self.muted("Multi edit mode not supported yet."))
        layout.addStretch(1)
        return page

    def _multi_header(self) -> None:
        """UnitDetails with several units selected: how many, Clear, and their symbols in
        a strip, the first 50 unless shown all, a red ° by those with a position now."""
        store = self.session.store
        ids = [unit_id for unit_id in self.session.selected_unit_ids if unit_id in store.state.unit_map]
        header = QHBoxLayout()
        header.addWidget(self.heading(f"{len(ids)} units selected"), 1)
        clear = QPushButton("Clear")
        clear.setObjectName("DetailsClearSelection")
        clear.clicked.connect(self.session.clear_selection)
        header.addWidget(clear)
        self.body.addLayout(header)
        shown = ids[: self.SELECTION_STRIP_LIMIT] if self._truncate_selection else ids
        strip = QGridLayout()
        strip.setSpacing(4)
        ratio = self.devicePixelRatioF()
        for index, unit_id in enumerate(shown):
            unit = store.state.unit_map[unit_id]
            pixmap = symbols.symbol_pixmap(
                store.unit_sidc(unit), {**store.combined_symbol_options(unit_id), "size": 24}, ratio
            )
            # UnitSelectionSummary: each symbol opens a menu for that one unit. The menu
            # is made when asked for: a QMenu each for fifty symbols cost 100 ms a selection.
            label = QToolButton()
            label.setObjectName(f"SelectedUnit:{unit_id}")
            label.setAutoRaise(True)
            label.setToolTip(unit.get("name") or "")
            label.setStyleSheet("QToolButton { border: none; padding: 0; }")
            located = bool((unit.get("_state") or {}).get("location"))
            if pixmap is not None:
                if located:
                    pixmap = self._located(pixmap)
                label.setIcon(QIcon(pixmap))
                label.setIconSize(pixmap.size() / pixmap.devicePixelRatio())
            name = unit.get("name") or ""
            label.clicked.connect(
                lambda _checked=False, b=label, u=unit_id, n=name, on_map=located: self._selected_menu(b, u, n, on_map)
            )
            strip.addWidget(label, index // 10, index % 10)
        if len(shown) < len(ids):
            more = QToolButton()
            more.setObjectName("DetailsShowAllSelected")
            more.setText(f"+{len(ids) - len(shown)}")
            more.clicked.connect(self._show_all_selected)
            strip.addWidget(more, len(shown) // 10, len(shown) % 10)
        strip.setColumnStretch(10, 1)
        self.body.addLayout(strip)

    def _selected_menu(self, button: QToolButton, unit_id: str, name: str, on_map: bool) -> None:
        session = self.session
        menu = QMenu(button)
        menu.addSection(name)
        menu.addAction("Select only this unit", lambda: session.select_units([unit_id]))
        menu.addAction(
            "Remove from selection",
            lambda: session.select_units([each for each in session.selected_unit_ids if each != unit_id]),
        )
        if not on_map:
            menu.addAction("Not on the map at the current time").setEnabled(False)
        menu.exec(button.mapToGlobal(button.rect().bottomLeft()))

    #: How many of the selected units' symbols the strip shows before "+N".
    SELECTION_STRIP_LIMIT = 50
    _truncate_selection = True

    def _show_all_selected(self) -> None:
        self._truncate_selection = False
        self.build()

    @staticmethod
    def _located(pixmap: QPixmap) -> QPixmap:
        """The symbol with the web app's red degree mark at its top right."""
        marked = QPixmap(pixmap)
        painter = QPainter(marked)
        painter.setPen(QColor("#dc2626"))
        typeface = QFont(painter.font())
        typeface.setBold(True)
        typeface.setPixelSize(14)
        painter.setFont(typeface)
        ratio = marked.devicePixelRatio() or 1
        painter.drawText(
            0, 0, int(marked.width() / ratio), int(marked.height() / ratio), Qt.AlignmentFlag.AlignRight, "°"
        )
        painter.end()
        return marked

    def _unit_header(self, unit: dict) -> None:
        store = self.session.store
        header = QHBoxLayout()
        ratio = self.devicePixelRatioF()
        pixmap = symbols.symbol_pixmap(
            store.unit_sidc(unit), {**store.combined_symbol_options(unit["id"]), "outlineWidth": 8, "size": 34}, ratio
        )
        symbol = QToolButton()
        symbol.setObjectName("SpatialOrbatterUnitSymbolButton")
        symbol.setAutoRaise(True)
        symbol.setFixedWidth(64)
        symbol.setToolTip("Change symbol")
        symbol.setEnabled(not store.is_unit_locked(unit["id"]))
        if pixmap is not None:
            # A locked unit's symbol stays in colour although the button is disabled.
            icon = QIcon(pixmap)
            icon.addPixmap(pixmap, QIcon.Mode.Disabled)
            symbol.setIcon(icon)
            symbol.setIconSize(QSize(round(pixmap.width() / ratio), round(pixmap.height() / ratio)))
        symbol.clicked.connect(self._change_symbol)
        header.addWidget(symbol)
        names = QVBoxLayout()
        names.addWidget(self.heading(unit.get("name") or ""))
        if unit.get("shortName"):
            names.addWidget(self.muted(unit["shortName"]))
        header.addLayout(names, 1)
        self.body.addLayout(header)

    def _tab_changed(self, index: int) -> None:
        self.tab_index = index
        if self._transform_tab is not None:
            self._transform_tab.set_active(index == UNIT_TRANSFORM_TAB)
        if self._stale or (index == UNIT_TRANSFORM_TAB and self._transform_tab is None):
            # The Transform tab is a blank until it is opened.
            QTimer.singleShot(0, self.build)

    def hideEvent(self, event) -> None:
        # The preview belongs to the Transform tab, which goes with the page.
        self.transform_preview.clear()
        super().hideEvent(event)

    def form_open(self) -> bool:
        """Whether a form is open whose typing a rebuild would throw away."""
        return bool(
            self.editing
            or self.image_editing
            or self._edited_ring
            or self._edited_property
            or (self.tab_index == self._toe_index and self.toe_view.form_open())
        )

    # -- the Map symbol tab ---------------------------------------------------------

    def _symbol_tab(self, unit: dict) -> QWidget:
        """ORBAT Mapper's Map symbol tab: text amplifiers around the frame, a preview, the
        symbol's size on the map, and its rotation at the current time."""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 12, 0, 0)
        locked = self.session.store.is_unit_locked(unit["id"])
        draft = self._amplifier_draft(unit)
        if unit["sidc"].startswith(CUSTOM_SYMBOL_PREFIX):
            layout.addWidget(self.muted("Text amplifiers are not available for custom symbols."))
        else:
            self._amplifier_editor(layout, unit, draft, locked)
        layout.addWidget(self._section_title("Preview"))
        self._preview = QLabel()
        self._preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._preview)
        self._refresh_preview()
        self._size_section(layout, unit, locked)
        self._fill_color_section(layout, unit, locked)
        self._rotation_section(layout, unit, locked)
        layout.addStretch(1)
        return page

    def _fill_color_section(self, layout: QVBoxLayout, unit: dict, locked: bool) -> None:
        """The Map symbol tab's Fill color: the symbol fill colour of the unit, or of every
        selected unit as one undo step, picked from the scenario's colours; each unit's
        symbol and reinforced or reduced mark stay as they are. Clear custom colors takes
        the units' own colours away, so their side's or group's shows again."""
        store = self.session.store
        targets = self._targets(unit, unlocked=False)
        own = {(store.state.unit_map[uid].get("symbolOptions") or {}).get("fillColor") for uid in targets}
        layout.addWidget(self._section_title("Fill color"))
        row = QHBoxLayout()
        choice = QComboBox()
        choice.setObjectName("UnitFillColor")
        choice.addItem("Default", None)
        colors = [*SYMBOL_FILL_COLORS, *store.state.symbol_fill_color_map.values()]
        for color in colors:
            swatch = QPixmap(14, 14)
            swatch.fill(QColor(color["code"]))
            choice.addItem(QIcon(swatch), color.get("text") or color["code"], color["code"])
        current = next(iter(own)) if len(own) == 1 else None
        index = choice.findData(current) if current else 0
        if current and index < 0:
            choice.addItem(current, current)
            index = choice.count() - 1
        choice.setCurrentIndex(max(index, 0))
        choice.setEnabled(not locked)
        choice.activated.connect(lambda _index: self._set_fill_color(unit, choice.currentData()))
        row.addWidget(choice, 1)
        clear = QPushButton("Clear custom colors")
        clear.setObjectName("UnitClearFillColors")
        clear.setEnabled(not locked and any(own))
        clear.clicked.connect(lambda: self._set_fill_color(unit, None))
        row.addWidget(clear)
        layout.addLayout(row)
        if len(own) > 1:
            layout.addWidget(self._mixed_warning())

    def _set_fill_color(self, unit: dict, code: str | None) -> None:
        store = self.session.store
        with store.transaction("Update fill color"):
            for unit_id in self._targets(unit):
                options = dict(store.state.unit_map[unit_id].get("symbolOptions") or {})
                if code:
                    options["fillColor"] = code
                else:
                    options.pop("fillColor", None)
                store.update_unit(unit_id, {"symbolOptions": options or None})

    def _section_title(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setFont(font(self.font(), 14, QFont.Weight.DemiBold))
        label.setContentsMargins(0, 12, 0, 0)
        return label

    def _multi(self) -> bool:
        return len(self.session.selected_unit_ids) > 1

    def _targets(self, unit: dict, unlocked: bool = True) -> list[str]:
        """The units a change applies to: every selected unit when there are several."""
        ids = list(self.session.selected_unit_ids) if self._multi() else [unit["id"]]
        store = self.session.store
        return [unit_id for unit_id in ids if not (unlocked and store.is_unit_locked(unit_id))]

    def _amplifier_draft(self, unit: dict) -> dict:
        if self.amplifier_draft is None or self.amplifier_draft["unit"] != unit["id"]:
            amplifiers = dict(unit.get("textAmplifiers") or {})
            self.amplifier_draft = {
                "unit": unit["id"],
                "override": "uniqueDesignation" in amplifiers,
                "values": amplifiers,
            }
        return self.amplifier_draft

    def _amplifier_editor(self, layout: QVBoxLayout, unit: dict, draft: dict, locked: bool) -> None:
        header = QHBoxLayout()
        header.addStretch(1)
        override = QCheckBox("Override name")
        override.setChecked(draft["override"])
        override.setEnabled(not locked)
        override.toggled.connect(lambda on: self._override_name(unit, on))
        header.addWidget(override)
        layout.addLayout(header)

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)
        for column in range(3):
            grid.setColumnStretch(column, 1)
        spacer = QWidget()
        spacer.setFixedHeight(36)
        grid.addWidget(spacer, 0, 0)
        fields = SEA_AND_AIR_AMPLIFIER_FIELDS if unit["sidc"][4:6] in SEA_AND_AIR_SETS else LAND_AMPLIFIER_FIELDS
        for column, row, letter, title in fields:
            key = TEXT_AMPLIFIERS[letter]
            edit = QLineEdit()
            edit.setPlaceholderText(letter)
            edit.setToolTip(title)
            if letter == "T" and not draft["override"]:
                # Without the override the symbol shows the unit's short name or name.
                edit.setText("..." if self._multi() else unit.get("shortName") or unit.get("name") or "")
                edit.setEnabled(False)
            else:
                edit.setText(str(draft["values"].get(key) or ""))
                edit.setEnabled(not locked)
            edit.textEdited.connect(lambda value, name=key: self._amplifier_typed(name, value))
            grid.addWidget(edit, row - 1, column - 1)
        frame = QLabel()
        frame.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pixmap = symbols.symbol_pixmap(
            self._frame_sidc(unit["sidc"]),
            {"frame": True, "monoColor": self.colors.muted_text.name(), "size": 75},
            self.devicePixelRatioF(),
        )
        if pixmap is not None:
            frame.setPixmap(pixmap)
        grid.addWidget(frame, 1, 1, 3, 1)
        layout.addLayout(grid)

        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setStyleSheet(f"color: {self.colors.border.name()};")
        layout.addWidget(line)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        for label, reset in (("Reset", True), ("Update", False)):
            button = QPushButton(label)
            button.setEnabled(not locked)
            button.clicked.connect(lambda _checked=False, clear=reset: self._apply_amplifiers(unit, clear))
            buttons.addWidget(button)
        layout.addLayout(buttons)

    def _frame_sidc(self, sidc: str) -> str:
        """The frame the amplifier grid surrounds: no echelon or headquarters mark, and with
        several units selected no icon either."""
        code = sidc[:7] + "000" + sidc[10:]
        return code[:10] + "0" * 10 + code[20:] if self._multi() else code

    def _override_name(self, unit: dict, on: bool) -> None:
        draft = self._amplifier_draft(unit)
        draft["override"] = on
        if on:
            draft["values"]["uniqueDesignation"] = unit.get("shortName") or unit.get("name") or ""
        else:
            draft["values"].pop("uniqueDesignation", None)
        self.build()

    def _amplifier_typed(self, key: str, value: str) -> None:
        if self.amplifier_draft is not None:
            self.amplifier_draft["values"][key] = value
            self._refresh_preview()

    def _refresh_preview(self) -> None:
        """The symbol as the map will draw it with the amplifiers typed so far."""
        store = self.session.store
        unit = store.state.unit_map.get(self.unit_id) if store else None
        if unit is None or self._preview is None:
            return
        values = self.amplifier_draft["values"] if self.amplifier_draft else {}
        options = {
            **store.combined_symbol_options(unit["id"]),
            "uniqueDesignation": unit.get("shortName") or unit.get("name") or "",
            **values,
            "outlineWidth": 4,
            "size": (unit.get("style") or {}).get("mapSymbolSize") or symbols.MAP_SYMBOL_SIZE,
        }
        pixmap = symbols.symbol_pixmap(unit["sidc"], options, self.devicePixelRatioF())
        self._preview.setPixmap(pixmap if pixmap is not None else QPixmap())

    def _apply_amplifiers(self, unit: dict, reset: bool) -> None:
        """Update writes the amplifiers to the unit, or to every selected unit; Reset
        clears them."""
        values = {} if reset else dict(self._amplifier_draft(unit)["values"])
        self.amplifier_draft = None
        store = self.session.store
        with store.transaction("Update text amplifiers"):
            for unit_id in self._targets(unit, unlocked=False):
                store.update_unit(unit_id, {"textAmplifiers": values})

    def _mixed_warning(self) -> QLabel:
        label = QLabel(MIXED_VALUES)
        label.setStyleSheet("color: #b45309;")
        label.setFont(font(self.font(), 12))
        return label

    def _size_section(self, layout: QVBoxLayout, unit: dict, locked: bool) -> None:
        store = self.session.store
        sizes = [
            (store.state.unit_map[unit_id].get("style") or {}).get("mapSymbolSize")
            for unit_id in self._targets(unit, unlocked=False)
        ]
        overridden = [size for size in sizes if isinstance(size, (int, float))]
        layout.addWidget(self._section_title("Map symbol size"))
        override = QCheckBox("Override size")
        override.setChecked(bool(overridden))
        override.setEnabled(not locked)
        layout.addWidget(override)
        row = QHBoxLayout()
        row.addWidget(QLabel("Size"))
        spin = QSpinBox()
        spin.setObjectName("UnitSymbolSize")
        spin.setRange(MIN_MAP_SYMBOL_SIZE, MAX_MAP_SYMBOL_SIZE)
        spin.setKeyboardTracking(False)
        # Without a size of its own: what it draws at now, its echelon's size when the
        # display settings size units by echelon.
        default = symbols.default_unit_symbol_size(store.unit_sidc(unit))
        spin.setValue(int(overridden[0]) if overridden else max(MIN_MAP_SYMBOL_SIZE, min(MAX_MAP_SYMBOL_SIZE, default)))
        spin.setEnabled(override.isChecked() and not locked)
        row.addWidget(spin, 1)
        layout.addLayout(row)
        if len({size if isinstance(size, (int, float)) else None for size in sizes}) > 1:
            layout.addWidget(self._mixed_warning())
        reset = QPushButton("Reset")
        reset.setEnabled(override.isChecked() and not locked)
        reset_row = QHBoxLayout()
        reset_row.addStretch(1)
        reset_row.addWidget(reset)
        layout.addLayout(reset_row)
        override.toggled.connect(lambda on: self._commit_size(self._targets(unit), spin.value() if on else None))
        spin.valueChanged.connect(lambda value: self._schedule("size", self._targets(unit), value))
        reset.clicked.connect(lambda: self._commit_size(self._targets(unit), None))

    def _rotation_section(self, layout: QVBoxLayout, unit: dict, locked: bool) -> None:
        store = self.session.store
        rotations = [
            float((store.state.unit_map[unit_id].get("_state") or {}).get("symbolRotation") or 0) % 360
            for unit_id in self._targets(unit, unlocked=False)
        ]
        layout.addWidget(self._section_title("Rotation"))
        grid = QGridLayout()
        grid.addWidget(QLabel("Angle (deg)"), 0, 0)
        angle = QSpinBox()
        angle.setObjectName("UnitRotationAngle")
        angle.setRange(0, 360)
        angle.setKeyboardTracking(False)
        angle.setValue(round(rotations[0]) if rotations else 0)
        grid.addWidget(angle, 0, 1)
        grid.addWidget(QLabel("Adjust"), 1, 0)
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(0, 360)
        slider.setValue(angle.value())
        grid.addWidget(slider, 1, 1)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)
        if len(set(rotations)) > 1:
            layout.addWidget(self._mixed_warning())
        reset = QPushButton("Reset")
        reset_row = QHBoxLayout()
        reset_row.addStretch(1)
        reset_row.addWidget(reset)
        layout.addLayout(reset_row)
        for widget in (angle, slider, reset):
            widget.setEnabled(not locked)

        def follow(source, target, value: int) -> None:
            target.blockSignals(True)
            target.setValue(value)
            target.blockSignals(False)
            self._schedule("rotation", self._targets(unit), value % 360)

        angle.valueChanged.connect(lambda value: follow(angle, slider, value))
        slider.valueChanged.connect(lambda value: follow(slider, angle, value))

        def reset_rotation() -> None:
            for widget in (angle, slider):
                widget.blockSignals(True)
                widget.setValue(0)
                widget.blockSignals(False)
            self._pending.pop("rotation", None)
            self._commit_rotation(self._targets(unit), 0, quiet=True)

        reset.clicked.connect(reset_rotation)

    def _schedule(self, kind: str, unit_ids: list[str], value) -> None:
        self._pending[kind] = (unit_ids, value)
        self._commit_timer.start()

    def _commit_pending(self) -> None:
        pending, self._pending = self._pending, {}
        if "size" in pending:
            self._commit_size(*pending["size"], quiet=True)
        if "rotation" in pending:
            self._commit_rotation(*pending["rotation"], quiet=True)
        if "visibility" in pending:
            self._commit_visibility(*pending["visibility"], quiet=True)

    def _quietly(self, action) -> None:
        self._keep_widgets = True
        try:
            action()
        finally:
            self._keep_widgets = False

    def _commit_size(self, unit_ids: list[str], size: int | None, quiet: bool = False) -> None:
        """The map symbol size override of every unit, or none (the global size)."""
        store = self.session.store

        def write() -> None:
            with store.transaction("Change map symbol size"):
                for unit_id in unit_ids:
                    unit = store.state.unit_map.get(unit_id)
                    if unit is None:
                        continue
                    style = {key: value for key, value in (unit.get("style") or {}).items() if key != "mapSymbolSize"}
                    if size is not None:
                        style["mapSymbolSize"] = size
                    store.update_unit(unit_id, {"style": style})

        self._quietly(write) if quiet else write()

    def _commit_rotation(self, unit_ids: list[str], rotation: float, quiet: bool = False) -> None:
        """A timed entry at the current time, merged into one already there."""
        store = self.session.store

        def write() -> None:
            with store.transaction("Rotate symbol"):
                for unit_id in unit_ids:
                    store.add_unit_state_entry(
                        unit_id, {"t": store.state.current_time, "symbolRotation": rotation}, merge=True
                    )

        self._quietly(write) if quiet else write()

    def _load_image(self, url: str) -> None:
        self._image.clear()
        reply = QgsNetworkAccessManager.instance().get(extensions.request(url))

        def loaded() -> None:
            pixmap = QPixmap()
            if pixmap.loadFromData(bytes(reply.readAll())) and url == self._image_url:
                self._image.set_source(pixmap)
            reply.deleteLater()

        reply.finished.connect(loaded)

    def _actions(self, unit: dict) -> QHBoxLayout:
        store = self.session.store
        unit_id = unit["id"]
        locked = store.is_unit_locked(unit_id)
        multi = self._multi()
        # The split button acts on every selected unit, a locked one skipped, in one step.
        targets = (
            [each for each in self.session.selected_unit_ids if each in store.state.unit_map] if multi else [unit_id]
        )

        def on_each(label: str, operation) -> Callable[[], None]:
            def run() -> None:
                with store.transaction(label):
                    for target in targets:
                        if target in store.state.unit_map and not store.is_unit_locked(target):
                            operation(target)

            return run

        row = QHBoxLayout()
        zoom = QToolButton()
        zoom.setText("Zoom")
        zoom.setEnabled(any((store.state.unit_map[each].get("_state") or {}).get("location") for each in targets))
        zoom.clicked.connect(lambda: self.zoomRequested.emit(list(targets)))
        # Pan to as a choice on the Zoom to button: the units centred, the zoom kept.
        zoom.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        zoom_menu = QMenu(zoom)
        zoom_menu.addAction("Zoom to", lambda: self.zoomRequested.emit(list(targets)))
        zoom_menu.addAction("Pan to", lambda: self.panRequested.emit(list(targets)))
        zoom.setMenu(zoom_menu)
        # The eye: the units themselves hidden on the map or shown, their subordinates not.
        hidden = [each for each in targets if store.state.unit_map[each].get("isHidden")]
        eye = QToolButton()
        eye.setObjectName("UnitHideOnMap")
        eye.setIcon(QgsApplication.getThemeIcon("/mActionHideAllLayers.svg" if hidden else "/mActionShowAllLayers.svg"))
        eye.setToolTip("Show on map" if hidden else "Hide on map")
        eye.clicked.connect(lambda: store.set_units_hidden(list(targets), not hidden))
        edit = QToolButton()
        edit.setText("Edit")
        edit.setCheckable(True)
        edit.setChecked(self.editing)
        edit.setEnabled(not locked and not multi)
        edit.toggled.connect(lambda on: self.show_unit(unit_id, editing=on))
        duplicate = QToolButton()
        duplicate.setText("Duplicate")
        duplicate.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        duplicate.setEnabled(not locked)
        duplicate.clicked.connect(on_each("Duplicate unit", store.clone_unit))
        menu = QMenu(duplicate)
        for label, operation in (
            ("Duplicate (with state)", lambda each: store.clone_unit(each, include_state=True)),
            ("Duplicate hierarchy", lambda each: store.clone_unit(each, include_subordinates=True)),
            (
                "Duplicate hierarchy (with state)",
                lambda each: store.clone_unit(each, include_subordinates=True, include_state=True),
            ),
            ("Move up", lambda each: store.reorder_unit(each, "up")),
            ("Move down", lambda each: store.reorder_unit(each, "down")),
            ("Create subordinate", store.create_subordinate_unit),
            ("Delete", store.delete_unit),
            ("Clear state", store.clear_unit_state),
        ):
            menu.addAction(label, on_each(label, operation))
        duplicate.setMenu(menu)
        more = QToolButton()
        more.setText("⋮")
        more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        more_menu = QMenu(more)
        for label, handler in (
            ("Change symbol", self._change_symbol),
            ("Edit unit data", lambda: self.show_unit(unit_id, editing=True)),
            ("Add or change image", lambda: self.show_unit(unit_id, image_editing=True)),
            ("Remove unit image", lambda: store.update_unit(unit_id, {"media": []})),
        ):
            more_menu.addAction(label, handler).setEnabled(not locked)
        container_locked = store.is_unit_locked(unit_id, exclude_unit=True)
        lock_action = more_menu.addAction(
            "Unlock unit" if unit.get("locked") else "Lock unit",
            lambda: store.update_unit(unit_id, {"locked": not unit.get("locked")}, ignore_locked=True),
        )
        lock_action.setEnabled(not container_locked)
        more_menu.addAction(
            "Clear custom colors",
            on_each(
                "Update fill color",
                lambda each: store.update_unit(
                    each,
                    {
                        "symbolOptions": {
                            key: value
                            for key, value in (store.state.unit_map[each].get("symbolOptions") or {}).items()
                            if key != "fillColor"
                        }
                        or None
                    },
                ),
            ),
        ).setEnabled(any((store.state.unit_map[each].get("symbolOptions") or {}).get("fillColor") for each in targets))
        more.setMenu(more_menu)
        for button in (zoom, eye, edit, duplicate, more):
            row.addWidget(button)
        row.addStretch(1)
        return row

    def _details_tab(self, unit: dict) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 12, 0, 0)
        if self.image_editing:
            self._image_form(layout, unit)
        elif self.editing:
            form = QFormLayout()
            name = QLineEdit(unit.get("name") or "")
            short_name = QLineEdit(unit.get("shortName") or "")
            url = QLineEdit(unit.get("externalUrl") or "")
            description = QPlainTextEdit(unit.get("description") or "")
            form.addRow("Name", name)
            form.addRow("Short name", self._short_name_row(name, short_name))
            form.addRow("External URL", url)
            form.addRow("Description", description)
            layout.addLayout(form)

            def save() -> None:
                self.session.store.update_unit(
                    unit["id"],
                    {
                        "name": name.text(),
                        "shortName": short_name.text() or None,
                        "externalUrl": url.text() or None,
                        "description": description.toPlainText() or None,
                    },
                )
                self.show_unit(unit["id"], editing=False)

            layout.addLayout(self.buttons(("Save", save), ("Cancel", lambda: self.show_unit(unit["id"]))))
        else:
            self.field(layout, "Name", unit.get("name") or "")
            if unit.get("shortName"):
                self.field(layout, "Short name", unit["shortName"])
            if unit.get("externalUrl"):
                self.field(layout, "External URL", unit["externalUrl"], link=True)
            if unit.get("description"):
                self.field(layout, "Description", unit["description"], markdown=True)
            status = self._current_status(unit)
            if status:
                self.field(layout, "Status", status)
        layout.addStretch(1)
        return page

    def _short_name_row(self, name: QLineEdit, short_name: QLineEdit) -> QHBoxLayout:
        """EditMetaForm's short name field: the box, "Generate short name" (the name
        abbreviated as createShortUnitName does it) and the generator's settings, kept
        for this computer as the web app keeps them for the browser."""
        row = QHBoxLayout()
        row.addWidget(short_name, 1)
        short_name.setObjectName("UnitShortName")
        keys = (
            (Settings.SHORT_NAME_UPPERCASE, "Uppercase output"),
            (Settings.SHORT_NAME_ALLOW_WHITESPACE, "Allow whitespace"),
            (Settings.SHORT_NAME_FORCE_LENGTH, "Force length"),
        )

        def flag(key: str) -> bool:
            return bool(Settings.get_setting(key))

        def generate() -> None:
            made = create_short_unit_name(
                name.text(),
                max_length=int(Settings.get_setting(Settings.SHORT_NAME_MAX_LENGTH) or 8),
                uppercase=flag(Settings.SHORT_NAME_UPPERCASE),
                allow_whitespace=flag(Settings.SHORT_NAME_ALLOW_WHITESPACE),
                force_length=flag(Settings.SHORT_NAME_FORCE_LENGTH),
            )
            if made:
                short_name.setText(made)

        wand = QToolButton()
        wand.setObjectName("UnitShortNameGenerate")
        wand.setText("Generate")
        wand.setToolTip("Generate short name")
        wand.clicked.connect(generate)
        row.addWidget(wand)
        options = QToolButton()
        options.setObjectName("UnitShortNameSettings")
        options.setText("⋮")
        options.setToolTip("Short name settings")
        options.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(options)
        for key, label in keys:
            action = menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(flag(key))
            action.toggled.connect(lambda on, k=key: Settings.set_setting(k, on))
        menu.addSection("Max length")
        lengths = QActionGroup(menu)
        current = int(Settings.get_setting(Settings.SHORT_NAME_MAX_LENGTH) or 8)
        for length in SHORT_NAME_MAX_LENGTHS:
            action = menu.addAction(str(length))
            action.setCheckable(True)
            action.setChecked(length == current)
            action.triggered.connect(
                lambda _checked=False, value=length: Settings.set_setting(Settings.SHORT_NAME_MAX_LENGTH, value)
            )
            lengths.addAction(action)
        options.setMenu(menu)
        row.addWidget(options)
        return row

    def _image_form(self, layout: QVBoxLayout, unit: dict) -> None:
        """ORBAT Mapper's image form: one image per unit, merged into ``media[0]``."""
        media = (unit.get("media") or [{}])[0]
        form = QFormLayout()
        fields = {}
        for key, label in (
            ("url", "Image URL"),
            ("caption", "Caption"),
            ("credits", "Credits"),
            ("creditsUrl", "Credits URL"),
        ):
            fields[key] = QLineEdit(media.get(key) or "")
            form.addRow(label, fields[key])
        layout.addLayout(form)

        def save() -> None:
            entered = {key: field.text() for key, field in fields.items()}
            self.session.store.update_unit(unit["id"], {"media": [{**media, **entered}]})
            self.show_unit(unit["id"])

        layout.addLayout(self.buttons(("Save", save), ("Cancel", lambda: self.show_unit(unit["id"]))))

    def _change_symbol(self) -> None:
        """The symbol picker on this unit, or on every selected unit when there are several."""
        store = self.session.store
        unit = store.state.unit_map.get(self.unit_id)
        if unit is None or store.is_unit_locked(self.unit_id):
            return
        result = get_modal_sidc(
            self,
            self.session,
            unit["sidc"],
            symbol_options=unit.get("symbolOptions"),
            inherited_options=store.combined_symbol_options(self.unit_id, ignore_unit=True),
            reinforced_status=unit.get("reinforcedStatus"),
        )
        if result is not None:
            selected = self.session.selected_unit_ids
            store.set_units_symbol(selected if len(selected) > 1 else [self.unit_id], result)

    def _current_status(self, unit: dict) -> str:
        state = self.session.store.state
        status_id = (unit.get("_state") or {}).get("status", unit.get("status"))
        return (state.unit_status_map.get(status_id) or {}).get("name", "") if status_id else ""

    # -- the Map display tab ----------------------------------------------------------

    def _display_tab(self, unit: dict) -> QWidget:
        """ORBAT Mapper's Map display tab: the zoom levels the unit shows at, and its range
        rings; with several units selected, every change goes to all of them."""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 12, 0, 0)
        locked = self.session.store.is_unit_locked(unit["id"])
        self._visibility_section(layout, unit, locked)
        self._rings_section(layout, unit, locked)
        layout.addStretch(1)
        return page

    def _visibility_section(self, layout: QVBoxLayout, unit: dict, locked: bool) -> None:
        style = unit.get("style") or {}
        layout.addWidget(self._section_title("Visibility"))
        limit = QCheckBox("Limit")
        limit.setObjectName("UnitVisibilityLimit")
        limit.setChecked(bool(style.get("limitVisibility")))
        limit.setEnabled(not locked)
        limit.toggled.connect(lambda on: self._commit_visibility(self._targets(unit), {"limitVisibility": on}))
        layout.addWidget(limit)
        if not limit.isChecked():
            return
        low, high = int(style.get("minZoom", 0)), int(style.get("maxZoom", 24))
        row = QHBoxLayout()
        row.addWidget(QLabel("Zoom levels"))
        zoom = QgsRangeSlider(Qt.Orientation.Horizontal)
        zoom.setObjectName("UnitZoomRange")
        zoom.setRangeLimits(0, 24)
        zoom.setRange(low, high)
        zoom.setEnabled(not locked)
        row.addWidget(zoom, 1)
        values = QLabel(f"{low} to {high}")
        row.addWidget(values)
        layout.addLayout(row)
        layout.addWidget(self.muted(f"The map is at zoom {map_zoom(iface.mapCanvas()):.1f}.", 12))

        def moved(minimum: int, maximum: int) -> None:
            values.setText(f"{minimum} to {maximum}")
            self._schedule("visibility", self._targets(unit), {"minZoom": minimum, "maxZoom": maximum})

        zoom.rangeChanged.connect(moved)

    def _commit_visibility(self, unit_ids: list[str], patch: dict, quiet: bool = False) -> None:
        """Merged into each unit's style (``limitVisibility``, ``minZoom``, ``maxZoom``)."""
        store = self.session.store

        def write() -> None:
            with store.transaction("Change unit visibility"):
                for unit_id in unit_ids:
                    unit = store.state.unit_map.get(unit_id)
                    if unit is not None:
                        store.update_unit(unit_id, {"style": {**(unit.get("style") or {}), **patch}})

        self._quietly(write) if quiet else write()

    def _shown_rings(self, unit: dict) -> list[tuple[dict, int | None]]:
        """(ring, how many selected units have it): with several units selected, every ring
        name among them once."""
        if not self._multi():
            return [(ring, None) for ring in unit.get("rangeRings") or []]
        counts: dict[str, int] = {}
        first: dict[str, dict] = {}
        for unit_id in self.session.selected_unit_ids:
            for ring in (self.session.store.state.unit_map.get(unit_id) or {}).get("rangeRings") or []:
                counts[ring["name"]] = counts.get(ring["name"], 0) + 1
                first.setdefault(ring["name"], ring)
        return [(ring, counts[name]) for name, ring in first.items()]

    def _rings_section(self, layout: QVBoxLayout, unit: dict, locked: bool) -> None:
        header = QHBoxLayout()
        header.addWidget(self._section_title("Range rings"))
        header.addStretch(1)
        add = QPushButton("+ Add")
        add.setEnabled(not locked)
        add.clicked.connect(lambda: self._add_ring(unit))
        header.addWidget(add, 0, Qt.AlignmentFlag.AlignBottom)
        layout.addLayout(header)
        rings = self._shown_rings(unit)
        if not rings:
            return
        groups = self.session.store.state.range_ring_group_map
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setColumnStretch(0, 3)
        grid.setColumnStretch(3, 2)
        for column, title in enumerate(("Name", "Range", "Visible", "Group")):
            label = QLabel(title)
            label.setFont(font(self.font(), 14, QFont.Weight.DemiBold))
            grid.addWidget(label, 0, column)
        for row, (ring, counter) in enumerate(rings, start=1):
            if self._edited_ring == (unit["id"], ring["name"]):
                grid.addWidget(self._ring_form(unit, ring), row, 0, 1, 6)
                continue
            # Names and groups of any length: elided, or a long one widens the dock.
            name = ElidedLabel(ring["name"] + (f" ({counter})" if counter else ""))
            if not locked:
                name.setToolTip(f"{name.text()}\nDouble-click to edit")
            grid.addWidget(name, row, 0)
            grid.addWidget(QLabel(f"{ring.get('range')} {ring.get('uom') or 'km'}"), row, 1)
            visible = QCheckBox()
            # Named, like the rest of this tab, for the remote-control API's development tools.
            visible.setObjectName(f"RingVisible:{ring['name']}")
            visible.setChecked(not ring.get("hidden"))
            visible.setEnabled(not locked)
            visible.toggled.connect(lambda on, r=ring: self._update_ring(unit, r["name"], {"hidden": not on}))
            grid.addWidget(visible, row, 2)
            grid.addWidget(ElidedLabel((groups.get(ring.get("group")) or {}).get("name") or "None"), row, 3)
            swatch = QToolButton()
            swatch.setObjectName(f"RingStyle:{ring['name']}")
            swatch.setAutoRaise(True)
            swatch.setToolTip("Change style")
            swatch.setIcon(self._ring_swatch(self._ring_style(ring)))
            swatch.setEnabled(not locked)
            swatch.clicked.connect(lambda _checked=False, r=ring, b=swatch: self._ring_style_menu(b, unit, r))
            grid.addWidget(swatch, row, 4)
            more = QToolButton()
            more.setObjectName(f"RingMenu:{ring['name']}")
            more.setText("⋮")
            more.setAutoRaise(True)
            more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
            menu = QMenu(more)
            menu.addAction("Edit", lambda r=ring: self._edit_ring(unit, r)).setEnabled(not locked)
            menu.addAction("Delete", lambda r=ring: self._delete_ring(unit, r["name"])).setEnabled(not locked)
            more.setMenu(menu)
            grid.addWidget(more, row, 5)
            if not locked:
                for label in (name,):
                    label.mouseDoubleClickEvent = lambda _event, r=ring: self._edit_ring(unit, r)
        layout.addLayout(grid)

    def _edit_ring(self, unit: dict, ring: dict) -> None:
        self._edited_ring = (unit["id"], ring["name"])
        self.build()

    def _ring_form(self, unit: dict, ring: dict) -> QWidget:
        """The ring's edit form: name, range and its unit, and group."""
        store = self.session.store
        form = QFrame()
        form.setFrameShape(QFrame.Shape.StyledPanel)
        grid = QGridLayout(form)
        name = QLineEdit(ring["name"])
        grid.addWidget(QLabel("Name"), 0, 0)
        grid.addWidget(name, 0, 1, 1, 2)
        grid.addWidget(QLabel("Range"), 1, 0)
        distance = QLineEdit(f"{ring.get('range', '')}")
        grid.addWidget(distance, 1, 1)
        uom = QComboBox()
        uom.addItems(RING_UNITS)
        uom.setCurrentText(ring.get("uom") or "km")
        grid.addWidget(uom, 1, 2)
        grid.addWidget(QLabel("Group"), 2, 0)
        group = QComboBox()
        group.addItem("None", None)
        for group_id, entry in store.state.range_ring_group_map.items():
            group.addItem(entry.get("name") or group_id, group_id)
        group.setCurrentIndex(max(0, group.findData(ring.get("group"))))
        grid.addWidget(group, 2, 1, 1, 2)
        buttons = QHBoxLayout()
        new_group = QPushButton("+ Add new group")
        new_group.setFlat(True)
        buttons.addWidget(new_group)
        buttons.addStretch(1)
        update = QPushButton("Update")
        cancel = QPushButton("Cancel")
        buttons.addWidget(update)
        buttons.addWidget(cancel)
        grid.addLayout(buttons, 3, 0, 1, 3)

        def add_group() -> None:
            text, ok = QInputDialog.getText(self, "New range ring group", "Name")
            if ok and text.strip():
                created = []
                self._quietly(lambda: created.append(store.add_range_ring_group({"name": text.strip()})))
                group.addItem(text.strip(), created[0])
                group.setCurrentIndex(group.count() - 1)

        def save() -> None:
            try:
                value = float(distance.text().replace(",", "."))
            except ValueError:
                distance.setFocus()
                return
            self._edited_ring = None
            # A whole number stays one, as ORBAT Mapper writes it.
            data = {
                "name": name.text().strip() or ring["name"],
                "range": int(value) if value.is_integer() else value,
                "uom": uom.currentText(),
            }
            data["group"] = group.currentData()
            self._update_ring(unit, ring["name"], data)

        def close() -> None:
            self._edited_ring = None
            self.build()

        new_group.clicked.connect(add_group)
        update.clicked.connect(save)
        cancel.clicked.connect(close)
        for field in (name, distance):
            field.returnPressed.connect(save)
        # Not yet in the dock's window, where a focus request would be ignored.
        QTimer.singleShot(0, name.setFocus)
        return form

    def _update_ring(self, unit: dict, name: str, data: dict, quiet: bool = False) -> None:
        """A ring changed by name on the unit, or on every selected unit that has it."""
        store = self.session.store

        def write() -> None:
            with store.transaction("Update range ring"):
                for unit_id in self._targets(unit, unlocked=False):
                    store.update_range_ring_by_name(unit_id, name, data)

        self._quietly(write) if quiet else write()

    def _add_ring(self, unit: dict) -> None:
        """ORBAT Mapper's new ring, 20 km, opened for editing."""
        store = self.session.store
        ring = {"name": f"New range ring-3 {new_id()[:3]}", "range": 20, "uom": "km", "group": None}
        self._edited_ring = (unit["id"], ring["name"])
        with store.transaction("Add range ring"):
            for unit_id in self._targets(unit, unlocked=False):
                store.add_range_ring(unit_id, dict(ring))

    def _delete_ring(self, unit: dict, name: str) -> None:
        store = self.session.store
        with store.transaction("Delete range ring"):
            for unit_id in self._targets(unit, unlocked=False):
                store.delete_range_ring_by_name(unit_id, name)

    def _ring_style(self, ring: dict) -> dict:
        """The style the popover shows: the group's for a grouped ring, else the ring's."""
        own = ring.get("style") or {}
        if ring.get("group"):
            own = (self.session.store.state.range_ring_group_map.get(ring["group"]) or {}).get("style") or {}
        return {**RING_STYLE_DEFAULTS, **{key: value for key, value in own.items() if value is not None}}

    @staticmethod
    def _ring_swatch(style: dict) -> QIcon:
        pixmap = QPixmap(22, 22)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        stroke = QColor(style["stroke"])
        stroke.setAlphaF(max(0.0, min(1.0, float(style["stroke-opacity"]))))
        painter.setPen(QPen(stroke, min(3.0, float(style["stroke-width"]))))
        if style.get("fill"):
            fill = QColor(style["fill"])
            fill.setAlphaF(max(0.0, min(1.0, float(style["fill-opacity"]))))
            painter.setBrush(QBrush(fill))
        painter.drawEllipse(3, 3, 16, 16)
        painter.end()
        return QIcon(pixmap)

    def _ring_style_menu(self, button: QToolButton, unit: dict, ring: dict) -> None:
        """``RingStylePopover``: stroke colour, width and opacity, fill colour or none and
        opacity. Each change is written at once, to the group as well for a grouped ring."""
        style = self._ring_style(ring)
        menu = QMenu(button)
        panel = QWidget()
        grid = QGridLayout(panel)
        grid.setContentsMargins(12, 12, 12, 12)
        title = QLabel("Set range ring style")
        title.setFont(font(self.font(), 14, QFont.Weight.Bold))
        grid.addWidget(title, 0, 0, 1, 3)

        def write(patch: dict) -> None:
            store = self.session.store

            def apply() -> None:
                with store.transaction("Change range ring style"):
                    if ring.get("group"):
                        store.update_range_ring_group(ring["group"], {"style": patch})
                    for unit_id in self._targets(unit, unlocked=False):
                        store.update_range_ring_by_name(unit_id, ring["name"], {"style": patch})

            self._quietly(apply)

        def slider_row(row: int, label: str, value: int, low: int, high: int, suffix: str, key: str, scale: float):
            grid.addWidget(QLabel(label), row, 0)
            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setRange(low, high)
            slider.setValue(value)
            shown = QLabel(f"{value}{suffix}")
            slider.valueChanged.connect(lambda v: shown.setText(f"{v}{suffix}"))
            slider.sliderReleased.connect(
                lambda: write({key: slider.value() / scale if scale != 1 else slider.value()})
            )
            grid.addWidget(slider, row, 1)
            grid.addWidget(shown, row, 2)

        heading = QLabel("Stroke")
        heading.setFont(font(self.font(), 14, QFont.Weight.DemiBold))
        grid.addWidget(heading, 1, 0, 1, 3)
        grid.addWidget(QLabel("Color"), 2, 0)
        stroke = QgsColorButton()
        stroke.setColor(QColor(style["stroke"]))
        stroke.colorChanged.connect(lambda color: write({"stroke": color.name()}))
        grid.addWidget(stroke, 2, 1, 1, 2)
        slider_row(3, "Width", int(style["stroke-width"]), 1, 10, " px", "stroke-width", 1)
        slider_row(4, "Opacity", round(float(style["stroke-opacity"]) * 100), 0, 100, "%", "stroke-opacity", 100.0)
        heading = QLabel("Fill")
        heading.setFont(font(self.font(), 14, QFont.Weight.DemiBold))
        grid.addWidget(heading, 5, 0, 1, 3)
        grid.addWidget(QLabel("Color"), 6, 0)
        fill = QgsColorButton()
        fill.setShowNoColor(True)
        fill.setNoColorString("None")
        if style.get("fill"):
            fill.setColor(QColor(style["fill"]))
        else:
            fill.setToNoColor()
        fill.colorChanged.connect(lambda color: write({"fill": color.name() if color.alpha() else None}))
        grid.addWidget(fill, 6, 1, 1, 2)
        slider_row(7, "Opacity", round(float(style["fill-opacity"]) * 100), 0, 100, "%", "fill-opacity", 100.0)
        action = QWidgetAction(menu)
        action.setDefaultWidget(panel)
        menu.addAction(action)
        menu.aboutToHide.connect(lambda: self._stale and QTimer.singleShot(0, self.build))
        menu.exec(button.mapToGlobal(QPoint(0, button.height())))

    # -- the Properties tab -----------------------------------------------------------

    def _properties_tab(self, unit: dict) -> QWidget:
        """ORBAT Mapper's Properties tab: the unit's average and maximum speed, each edited
        by clicking its value."""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 12, 0, 0)
        store = self.session.store
        # With several units selected a speed goes to every unlocked one of them, and
        # reads "Mixed" where they differ.
        targets = self._targets(unit, unlocked=False)
        locked = not self._targets(unit)
        properties = [store.state.unit_map[each].get("properties") or {} for each in targets]
        if any(
            other.get(key) != properties[0].get(key) for other in properties for key, _title in UNIT_SPEED_PROPERTIES
        ):
            layout.addWidget(self._mixed_warning())
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(6)
        grid.setColumnStretch(0, 1)
        grid.setColumnMinimumWidth(1, 170)
        for column, title in enumerate(("Unit property", "Value")):
            label = QLabel(title)
            label.setFont(font(self.font(), 14, QFont.Weight.DemiBold))
            grid.addWidget(label, 0, column)
        for row, (key, title) in enumerate(UNIT_SPEED_PROPERTIES):
            grid.addWidget(self._rule(), 2 * row + 1, 0, 1, 2)
            grid.addWidget(QLabel(title), 2 * row + 2, 0)
            speeds = [each.get(key) for each in properties]
            speed = speeds[0] if speeds else None
            mixed = any(other != speed for other in speeds)
            text = "Mixed" if mixed else _format_speed(speed)
            if locked:
                value = QLabel(text)
            elif self._edited_property == (unit["id"], key):
                # Unlike ORBAT Mapper the maximum speed opens with its value too: there it
                # opens empty, and leaving it untouched clears the speed.
                value = _SpeedInput(None if mixed else speed)
                value.finished.connect(lambda text, uom, k=key: self._commit_speed(unit["id"], k, text, uom))
                QTimer.singleShot(0, value.value.setFocus)
            else:
                value = QPushButton(text)
                value.setObjectName(f"UnitProperty:{key}")
                value.setFlat(True)
                value.setCursor(Qt.CursorShape.PointingHandCursor)
                value.setStyleSheet("text-align: left; padding: 4px 0;")
                value.clicked.connect(lambda _checked=False, k=key: self._edit_property(unit["id"], k))
            grid.addWidget(value, 2 * row + 2, 1)
        layout.addLayout(grid)
        layout.addStretch(1)
        return page

    def _rule(self) -> QFrame:
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFrameShadow(QFrame.Shadow.Plain)
        line.setStyleSheet(f"color: {self.colors.border.name()};")
        return line

    def _edit_property(self, unit_id: str, key: str) -> None:
        self._edited_property = (unit_id, key)
        self.build()

    def _commit_speed(self, unit_id: str, key: str, text: str, uom: str) -> None:
        """An empty value clears the speed; anything that is not a number changes nothing."""
        self._edited_property = None
        text = text.strip()
        speed = None
        if text:
            try:
                value = float(text.replace(",", "."))
            except ValueError:
                value = math.nan
            if not math.isfinite(value):
                self.build()
                return
            speed = {"value": int(value) if value.is_integer() else value, "uom": uom}
        store = self.session.store
        targets = self._targets(store.state.unit_map[unit_id])

        def write() -> None:
            with store.transaction("Update unit properties"):
                for target in targets:
                    store.update_unit_properties(target, {key: speed})

        self._quietly(write)
        self.build()

    def _state_tab(self, unit: dict) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 12, 0, 0)
        layout.addLayout(self._state_changes(unit))
        entries = QListWidget()
        entries.setFrameShape(QFrame.Shape.NoFrame)
        if unit.get("location"):
            item = QListWidgetItem("Initial position")
            item.setData(Qt.ItemDataRole.UserRole, -1)
            entries.addItem(item)
        for index, entry in enumerate(unit.get("state") or []):
            item = QListWidgetItem(f"{self.session.format_time(entry['t'], 'short')}  {self._summary(entry)}")
            item.setData(Qt.ItemDataRole.UserRole, index)
            item.setToolTip("Double-click to go to this time")
            entries.addItem(item)
        entries.itemDoubleClicked.connect(lambda item: self._go_to(unit["id"], item.data(Qt.ItemDataRole.UserRole)))
        entries.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        entries.customContextMenuRequested.connect(lambda pos: self._state_menu(entries, unit["id"], pos))
        layout.addWidget(entries, 1)
        return page

    @staticmethod
    def _summary(entry: dict) -> str:
        parts = []
        if entry.get("title"):
            parts.append(entry["title"])
        if "location" in entry:
            parts.append("off map" if entry["location"] is None else "position")
        if entry.get("via"):
            parts.append(f"via {len(entry['via'])}")
        for key, label in (
            ("sidc", "symbol"),
            ("symbolRotation", "rotation"),
            ("status", "status"),
            ("reinforcedStatus", "reinforced"),
            ("hierarchy", "hierarchy move"),
        ):
            if entry.get(key) is not None:
                parts.append(label)
        # UnitPanelState's badges: each resource kind an entry sets, or changes (±).
        for block, sign in (("update", ""), ("diff", "±")):
            for kind in ("equipment", "personnel", "supplies"):
                if (entry.get(block) or {}).get(kind):
                    parts.append(f"{sign}{kind.capitalize()}")
        if entry.get("interpolate") is False:
            parts.append("no interpolation")
        return " · ".join(parts)

    def _go_to(self, unit_id: str, index: int) -> None:
        unit = self.session.store.state.unit_map.get(unit_id)
        if unit and index >= 0:
            self.session.set_time(unit["state"][index]["t"])

    def _state_menu(self, entries: QListWidget, unit_id: str, position) -> None:
        item = entries.itemAt(position)
        if item is None:
            return
        index = item.data(Qt.ItemDataRole.UserRole)
        store = self.session.store
        locked = store.is_unit_locked(unit_id)
        menu = QMenu(self)
        if index < 0:
            menu.addAction("Delete", lambda: store.update_unit(unit_id, {"location": None})).setEnabled(not locked)
            menu.addAction("Edit initial position", lambda: self._edit_location(unit_id, index)).setEnabled(not locked)
        else:
            entry = store.state.unit_map[unit_id]["state"][index]
            menu.addAction("Delete", lambda: store.delete_unit_state_entry(unit_id, index)).setEnabled(not locked)
            # The same change again at the current time.
            copied = {key: value for key, value in entry.items() if key != "id"}
            menu.addAction(
                "Duplicate",
                lambda: store.add_unit_state_entry(unit_id, {**copied, "t": store.state.current_time}),
            ).setEnabled(not locked)
            menu.addAction("Change time", lambda: self._change_time(unit_id, index)).setEnabled(not locked)
            menu.addAction("Edit title", lambda: self._edit_title(unit_id, index)).setEnabled(not locked)
            menu.addAction("Edit location", lambda: self._edit_location(unit_id, index)).setEnabled(
                not locked and bool(entry.get("location"))
            )
            menu.addAction(
                "Hide until next move", lambda: store.update_unit_state_entry(unit_id, index, {"location": None})
            ).setEnabled(not locked and bool(entry.get("location")))
            menu.addAction(
                "Convert to initial position", lambda: store.convert_state_entry_to_initial_location(unit_id, index)
            ).setEnabled(not locked and bool(entry.get("location")))
            # An entry that ends a leg can say when the unit leaves for it.
            window = store.leg_departure_window(unit_id, index)
            if window is not None:
                menu.addAction("Set departure time…", lambda: self._set_departure(unit_id, index)).setEnabled(
                    not locked
                )
                if entry.get("viaStartTime") is not None:
                    menu.addAction(
                        "Clear departure time", lambda: store.set_leg_departure_time(unit_id, index, None)
                    ).setEnabled(not locked)
        menu.exec(entries.viewport().mapToGlobal(position))

    def _edit_title(self, unit_id: str, index: int) -> None:
        entry = self.session.store.state.unit_map[unit_id]["state"][index]
        title, accepted = QInputDialog.getText(self, "Edit title", "Title", text=entry.get("title") or "")
        if accepted:
            self.session.store.update_unit_state_entry(unit_id, index, {"title": title.strip() or None})

    def _edit_location(self, unit_id: str, index: int) -> None:
        """A state entry's place, or the initial position with index -1, typed as
        "latitude, longitude", an MGRS reference or degrees, minutes and seconds."""
        store = self.session.store
        unit = store.state.unit_map[unit_id]
        place = unit.get("location") if index < 0 else unit["state"][index].get("location")
        shown = f"{place[1]:.6f}, {place[0]:.6f}" if place else ""
        heading = "Edit initial position" if index < 0 else "Edit location"
        text, accepted = QInputDialog.getText(self, heading, "Latitude, longitude (or MGRS, DMS)", text=shown)
        if not accepted or not text.strip():
            return
        location = next(filter(None, (parse_coordinate_string(text, kind) for kind in ("LatLon", "MGRS", "DMS"))), None)
        if location is None:
            iface.messageBar().pushMessage(
                "spatial-orbatter", f"“{text}” is not a position", level=Qgis.Warning, duration=4
            )
        elif index < 0:
            store.update_unit(unit_id, {"location": location[:2]})
        else:
            store.update_unit_state_entry(unit_id, index, {"location": location[:2]})

    def _set_departure(self, unit_id: str, index: int) -> None:
        store = self.session.store
        window = store.leg_departure_window(unit_id, index)
        if window is None:
            return
        start = window["departure"] if window["departure"] is not None else window["earliest"]
        chosen = ask_time(self, self.session, "Set departure time", start if start is not None else window["arrival"])
        if chosen is not None and not store.set_leg_departure_time(unit_id, index, chosen):
            iface.messageBar().pushMessage(
                "spatial-orbatter", "The unit cannot leave after it arrives", level=Qgis.Warning, duration=4
            )

    def _change_time(self, unit_id: str, index: int) -> None:
        entry = self.session.store.state.unit_map[unit_id]["state"][index]
        chosen = ask_time(self, self.session, "Set event time", entry["t"])
        if chosen is not None:
            self.session.store.update_unit_state_entry(unit_id, index, {"t": chosen})

    def _multi_state_tab(self, unit: dict) -> QWidget:
        """Unit state with several units selected: the "Change" row, each change made to
        all of them as one undo step (the web app's editing of many units at once)."""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 12, 0, 0)
        layout.addLayout(self._state_changes(unit))
        layout.addWidget(self.muted(f"A change here goes to the {len(self._targets(unit))} selected units."))
        layout.addStretch(1)
        return page

    def _state_changes(self, unit: dict) -> QHBoxLayout:
        """The "Change" row: a status, a symbol or leaving the map, at the current time;
        for every selected unit when there are several."""
        store = self.session.store
        unit_id = unit["id"]
        locked = not self._targets(unit) if self._multi() else store.is_unit_locked(unit_id)
        row = QHBoxLayout()
        row.addWidget(self.muted("Change"))
        status = QToolButton()
        status.setText("Set status")
        status.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        status.setEnabled(not locked)
        status_menu = QMenu(status)
        status_menu.addSection("Set unit status")
        statuses = sorted(store.state.unit_status_map.values(), key=lambda entry: (entry.get("name") or "").lower())
        for entry in [{"id": None, "name": "None"}, *statuses]:
            status_menu.addAction(
                entry.get("name") or "", lambda status_id=entry["id"]: self._add_state(unit_id, {"status": status_id})
            )
        status.setMenu(status_menu)
        symbol = QToolButton()
        symbol.setText("Change symbol")
        symbol.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        symbol.setEnabled(not locked)
        symbol.clicked.connect(lambda: self._change_symbol_at_time(unit_id))
        symbol_menu = QMenu(symbol)
        symbol_menu.addAction("Change symbol", lambda: self._change_symbol_at_time(unit_id))
        symbol_menu.addAction("Remove from map", lambda: self._remove_from_map(unit_id))
        # Unlike "Remove from map", later moves stay, so the unit comes back at its next one.
        symbol_menu.addAction("Hide until next move", lambda: self._add_state(unit_id, {"location": None}))
        symbol.setMenu(symbol_menu)
        row.addWidget(status)
        row.addWidget(symbol)
        row.addStretch(1)
        return row

    def _state_targets(self, unit_id: str) -> list[str]:
        unit = self.session.store.state.unit_map.get(unit_id)
        return self._targets(unit) if unit is not None else []

    def _add_state(self, unit_id: str, data: dict) -> None:
        store = self.session.store
        with store.transaction("Update unit timeline"):
            for target in self._state_targets(unit_id):
                entry = {"t": store.state.current_time, **data}
                if "sidc" in entry and self._multi():
                    # Each unit keeps its own side's identity when several change symbol.
                    side = store.state.side_map.get(store.state.unit_map[target].get("_sid")) or {}
                    if side.get("standardIdentity"):
                        entry["sidc"] = set_sid(entry["sidc"], side["standardIdentity"])
                store.add_unit_state_entry(target, entry, merge=True)

    def _remove_from_map(self, unit_id: str) -> None:
        store = self.session.store
        with store.transaction("Remove from map"):
            for target in self._state_targets(unit_id):
                store.remove_unit_from_map(target, store.state.current_time)

    def _change_symbol_at_time(self, unit_id: str) -> None:
        """A timed symbol change, titled with the time as ORBAT Mapper prints it (ISO 8601
        with the scenario zone's offset)."""
        store = self.session.store
        unit = store.state.unit_map.get(unit_id)
        if unit is None:
            return
        moment = self.session.scenario_datetime(store.state.current_time)
        offset = moment.offsetFromUtc() // 60
        stamp = moment.toString("yyyy-MM-ddTHH:mm:ss") + (
            f"{'-' if offset < 0 else '+'}{abs(offset) // 60:02d}:{abs(offset) % 60:02d}"
        )
        result = get_modal_sidc(
            self,
            self.session,
            unit["sidc"],
            title=f"Change symbol at {stamp}",
            symbol_options=store.combined_symbol_options(unit_id),
            reinforced_status=(unit.get("_state") or {}).get("reinforcedStatus")
            or unit.get("reinforcedStatus")
            or "None",
        )
        if result is not None:
            self._add_state(unit_id, result)


class FeaturePage(_Page):
    """ORBAT Mapper's feature details: the header and the actions, then the Style and
    Details tabs of the feature picked in the Layers tab, or how many are picked."""

    zoomRequested = pyqtSignal(list)
    #: A point symbol's Move: its id, for the editor to take the next map click.
    moveRequested = pyqtSignal(str)
    STATE_HEADING = "Feature state"

    def __init__(self, session: ScenarioSession, parent: QWidget | None = None) -> None:
        super().__init__(session, parent)
        self.feature_id = ""
        self.editing = False
        # As in ORBAT Mapper, a feature opens on the tab the last one was left on.
        self.tab_index = 0
        # The unit last picked to take a line as its track, kept across rebuilds.
        self.assign_unit_id: str | None = None
        # The Transform tab's operations and its preview on the map, kept across features.
        self.transform_settings = TransformSettings()
        self.transform_preview = TransformPreview(iface.mapCanvas())
        self._transform_tab: FeatureTransformTab | None = None
        # Set while the Style tab writes a zoom range, which its slider already shows.
        self._keep_widgets = False
        self._stale = False

    def show_feature(self, feature_id: str) -> None:
        if feature_id != self.feature_id:
            self.editing = False
        self.feature_id = feature_id
        self.build()

    def build(self) -> None:
        if self._keep_widgets:
            self._stale = True
            return
        self._stale = False
        _clear(self.body)
        store = self.session.store
        feature = store.state.layer_item_map.get(self.feature_id) if store else None
        self._transform_tab = None
        self.transform_preview.clear()
        if feature is None:
            return
        picked = [f for f in self.session.selected_feature_ids if f in store.state.layer_item_map]
        if len(picked) > 1:
            self.body.addWidget(self.heading(f"{len(picked)} features selected"))
            self.body.addLayout(
                self.buttons(
                    ("Zoom", lambda: self.zoomRequested.emit(picked)), ("Delete", lambda: self._delete(picked))
                )
            )
            # Picked together, features transform together, as into a union.
            tabs = QTabWidget()
            tabs.setDocumentMode(True)
            self._transform_tab = FeatureTransformTab(
                self.session, self.transform_settings, self.transform_preview, True
            )
            tabs.addTab(self._transform_tab, "Transform")
            self.body.addWidget(tabs, 1)
            return
        if is_point_symbol(feature):
            self._point_symbol(feature)
            return
        kind = feature_kind(feature)
        layer = store.state.layer_stack_map.get(feature.get("_pid")) or {}
        header = QHBoxLayout()
        icon = QLabel()
        icon.setPixmap(geometry_icon(kind).pixmap(24, 24))
        header.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        names = QVBoxLayout()
        names.addWidget(self.heading(feature.get("name") or kind))
        names.addWidget(self.muted(layer.get("name") or "", 12))
        header.addLayout(names, 1)
        self.body.addLayout(header)
        locked = bool(feature.get("locked") or layer.get("locked"))
        actions = [("Zoom", lambda: self.zoomRequested.emit([self.feature_id]))]
        if not locked:
            actions += [("Duplicate", self._duplicate), ("Edit", self._start_edit)]
            actions += [("Delete", lambda: self._delete([self.feature_id]))]
        self.body.addLayout(self.buttons(*actions))
        tabs = QTabWidget()
        tabs.setDocumentMode(True)
        tabs.addTab(FeatureStyleTab(self.session, feature, locked, self._quietly), "Style")
        tabs.addTab(self._details_tab(feature, locked), "Details")
        tabs.addTab(self._state_tab(feature, locked), "State")
        self._transform_tab = FeatureTransformTab(
            self.session, self.transform_settings, self.transform_preview, self.tab_index == 3
        )
        tabs.addTab(self._transform_tab, "Transform")
        tabs.setCurrentIndex(self.tab_index)
        tabs.currentChanged.connect(self._feature_tab_changed)
        self.body.addWidget(tabs, 1)

    def _tab_changed(self, index: int) -> None:
        self.tab_index = index
        if self._stale:
            QTimer.singleShot(0, self.build)

    def _quietly(self, action) -> None:
        self._keep_widgets = True
        try:
            action()
        finally:
            self._keep_widgets = False

    def _point_symbol(self, symbol: dict) -> None:
        """PointSymbolDetails: a point symbol's name, picture and layer; Zoom, Duplicate,
        Move (a click on the map takes it there, where the web app drags it), a new
        symbol and Delete; then its identity and status, which live in the symbol code,
        its size on screen or on the ground, its rotation, the text fields its layout
        has room for and a description. Every change is one undo step. A locked symbol,
        or one in a locked layer, is shown as it is."""
        store = self.session.store
        symbol_id = self.feature_id
        layer = store.state.layer_stack_map.get(symbol.get("_pid")) or {}
        locked = bool(symbol.get("locked") or layer.get("locked"))
        current = {**symbol, **{k: v for k, v in (symbol.get("_state") or {}).items() if v is not None}}
        sidc = current.get("sidc") or ""

        def update(data: dict) -> None:
            store.update_feature(symbol_id, data)

        header = QHBoxLayout()
        icon = QLabel()
        pixmap = symbols.symbol_pixmap(sidc, {"size": 20})
        if pixmap is not None:
            icon.setPixmap(pixmap)
        header.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        names = QVBoxLayout()
        if locked:
            names.addWidget(self.heading(symbol.get("name") or "Point symbol"))
        else:
            name = QLineEdit(symbol.get("name") or "")
            name.setObjectName("PointSymbolName")
            name.setPlaceholderText("Point symbol")
            name.setFont(font(self.font(), 16, QFont.Weight.DemiBold))
            name.editingFinished.connect(
                lambda: (
                    name.text().strip() != (symbol.get("name") or "") and update({"name": name.text().strip() or None})
                )
            )
            names.addWidget(name)
        names.addWidget(self.muted(layer.get("name") or "", 12))
        header.addLayout(names, 1)
        self.body.addLayout(header)

        def change_symbol() -> None:
            picked = get_modal_sidc(self, self.session, sidc, title="Point symbol", hide_symbol_color=True)
            if picked and picked.get("sidc") and picked["sidc"] != sidc:
                update({"sidc": picked["sidc"]})

        actions = [("Zoom", lambda: self.zoomRequested.emit([symbol_id]))]
        if not locked:
            actions += [("Duplicate", self._duplicate), ("Delete", lambda: self._delete([symbol_id]))]
        self.body.addLayout(self.buttons(*actions))
        if not locked:
            # A row of their own: five buttons are wider than the dock.
            self.body.addLayout(
                self.buttons(("Move…", lambda: self.moveRequested.emit(symbol_id)), ("Symbol…", change_symbol))
            )

        size = dict(current.get("size") or DEFAULT_POINT_SYMBOL_SIZE)
        position = current.get("position") or []
        rotation = round(math.degrees(current.get("rotation") or 0)) % 360
        if locked:
            rows = [
                ("Symbol code", sidc),
                ("Position", ", ".join(f"{value:.5f}" for value in reversed(position[:2]))),
                ("Rotation", f"{rotation}°"),
                ("Size", f"{size.get('value'):g} {'m' if size.get('unit') == 'meters' else 'px'}"),
            ]
            rows += [(f"Field {code}", str(value)) for code, value in (current.get("textAmplifiers") or {}).items()]
            if current.get("description"):
                rows.append(("Description", current["description"]))
            for label, value in rows:
                self.field(self.body, label, value)
            self.body.addStretch(1)
            return

        form = QFormLayout()
        # Long field names go over their box rather than widening the dock.
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        identity = QComboBox()
        identity.setObjectName("PointSymbolIdentity")
        identity.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        for code, text in STANDARD_IDENTITY_VALUES:
            identity.addItem(text, code)
        identity.setCurrentIndex(max(0, identity.findData(sidc[SID_INDEX : SID_INDEX + 1])))
        identity.activated.connect(lambda _index: update({"sidc": set_sid(sidc, identity.currentData())}))
        form.addRow("Identity", identity)

        status = QComboBox()
        status.setObjectName("PointSymbolStatus")
        status.addItem("Present", "0")
        status.addItem("Planned", "1")
        status.setCurrentIndex(1 if sidc[6:7] == "1" else 0)
        status.activated.connect(lambda _index: update({"sidc": sidc[:6] + status.currentData() + sidc[7:]}))
        form.addRow("Status", status)

        size_row = QHBoxLayout()
        size_value = QDoubleSpinBox()
        size_value.setObjectName("PointSymbolSize")
        size_value.setRange(1, 1_000_000)
        size_value.setDecimals(1)
        size_value.setKeyboardTracking(False)
        size_value.setValue(float(size.get("value") or DEFAULT_POINT_SYMBOL_SIZE["value"]))
        size_value.valueChanged.connect(lambda value: update({"size": resized_point_symbol(size, value)}))
        size_unit = QComboBox()
        size_unit.setObjectName("PointSymbolSizeUnit")
        size_unit.addItem("px", "pixels")
        size_unit.addItem("m", "meters")
        size_unit.setItemData(0, "Screen size: stays the same as you zoom", Qt.ItemDataRole.ToolTipRole)
        size_unit.setItemData(1, "Ground size: scales with the map", Qt.ItemDataRole.ToolTipRole)
        size_unit.setCurrentIndex(1 if size.get("unit") == "meters" else 0)

        def switch_unit(_index: int) -> None:
            if size_unit.currentData() != (size.get("unit") or "pixels"):
                resolution = ZOOM0_METRES_PER_PIXEL / 2 ** map_zoom(iface.mapCanvas())
                update({"size": converted_point_symbol(size, size_unit.currentData(), resolution)})

        size_unit.activated.connect(switch_unit)
        size_row.addWidget(size_value, 1)
        size_row.addWidget(size_unit)
        form.addRow("Size", size_row)

        turn = QSpinBox()
        turn.setObjectName("PointSymbolRotation")
        turn.setRange(0, 359)
        turn.setWrapping(True)
        turn.setSuffix("°")
        turn.setKeyboardTracking(False)
        turn.setValue(rotation)
        turn.valueChanged.connect(lambda degrees: update({"rotation": math.radians(degrees) if degrees else None}))
        form.addRow("Rotation", turn)

        amplifiers = dict(current.get("textAmplifiers") or {})

        def set_amplifier(code: str, value: str) -> None:
            value = value.strip()
            if value == (amplifiers.get(code) or ""):
                return
            changed = {key: text for key, text in amplifiers.items() if key != code}
            if value:
                changed[code] = value
            update({"textAmplifiers": changed or None})

        for code, label, _option in symbols.point_amplifier_fields(sidc):
            if code == "N":
                # A flag on the standard's examples: there as "ENY", or absent.
                hostile = QCheckBox()
                hostile.setObjectName("PointSymbolField:N")
                hostile.setChecked(bool(amplifiers.get("N")))
                hostile.clicked.connect(lambda on: set_amplifier("N", "ENY" if on else ""))
                form.addRow(label, hostile)
                continue
            entry = QLineEdit(str(amplifiers.get(code) or ""))
            entry.setObjectName(f"PointSymbolField:{code}")
            entry.editingFinished.connect(lambda c=code, e=entry: set_amplifier(c, e.text()))
            form.addRow(f"{label} ({code})", entry)

        description = QLineEdit(symbol.get("description") or "")
        description.setObjectName("PointSymbolDescription")
        description.editingFinished.connect(
            lambda: (
                description.text().strip() != (symbol.get("description") or "")
                and update({"description": description.text().strip() or None})
            )
        )
        form.addRow("Description", description)
        self.body.addLayout(form)
        self.field(self.body, "Symbol code", sidc)
        self.field(self.body, "Position", ", ".join(f"{value:.5f}" for value in reversed(position[:2])))
        self.body.addStretch(1)

    def follows_time(self) -> bool:
        """Whether a time change alters the page: only the State tab of a feature with
        timed changes does, and never under the edit form."""
        store = self.session.store
        feature = store.state.layer_item_map.get(self.feature_id) if store else None
        return bool(feature and feature.get("state")) and self.tab_index in (2, 3) and not self.editing

    def _feature_tab_changed(self, index: int) -> None:
        self._tab_changed(index)
        if self._transform_tab is not None:
            self._transform_tab.set_active(index == 3)

    def hideEvent(self, event) -> None:
        # The preview belongs to the Transform tab, which goes with the page.
        self.transform_preview.clear()
        super().hideEvent(event)

    def _details_tab(self, feature: dict, locked: bool) -> QWidget:
        """The feature's geometry figures, description, link and time window, or the form
        that edits its name, description and link."""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 16, 0, 0)
        if self.editing and not locked:
            self._edit_form(feature, layout)
        else:
            layout.addLayout(self._geometry_grid(feature))
            if feature.get("description"):
                self.field(layout, "Description", feature["description"], markdown=True)
            if feature.get("externalUrl"):
                self.field(layout, "External URL", feature["externalUrl"], link=True)
            for label, key in (("Visible from", "visibleFromT"), ("Visible until", "visibleUntilT")):
                if feature.get(key) is not None:
                    self.field(layout, label, self._time_text(feature[key]))
            self._tags(layout, feature)
        layout.addStretch(1)
        return page

    def _tags(self, layout, feature: dict) -> None:
        """ScenarioFeatureTags: the properties a feature brought with it from an imported
        file, such as GeoJSON attributes, each key over its value."""

        def shown_value(value) -> str:
            # formatTagValue: text as it is, the rest as JSON writes it.
            if isinstance(value, str):
                return value
            return "" if value is None else json.dumps(value, ensure_ascii=False)

        tags = [(key, shown_value(value)) for key, value in (feature.get("userData") or {}).items()]
        if not tags:
            return
        heading = QLabel("Tags")
        heading.setFont(font(self.font(), 14, QFont.Weight.DemiBold))
        layout.addWidget(heading)
        grid = QGridLayout()
        grid.setColumnStretch(1, 1)
        grid.setHorizontalSpacing(12)
        for row, (key, value) in enumerate(tags):
            term = self.muted(str(key), 13)
            shown = QLabel(value)
            shown.setWordWrap(True)
            shown.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            grid.addWidget(term, row, 0, Qt.AlignmentFlag.AlignTop)
            grid.addWidget(shown, row, 1)
        layout.addLayout(grid)

    def _geometry_grid(self, feature: dict) -> QGridLayout:
        """ScenarioFeatureGeometryStats: muted terms in a 10ch column, positions in
        monospace."""
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)
        grid.setColumnMinimumWidth(0, 80)
        grid.setColumnStretch(1, 1)
        title = QLabel("Geometry")
        title.setFont(font(self.font(), 14, QFont.Weight.DemiBold))
        grid.addWidget(title, 0, 0, 1, 2)
        mono = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        mono.setPixelSize(12)
        for row, (label, text, monospaced) in enumerate(geometry_rows(feature), start=1):
            grid.addWidget(self.muted(label), row, 0, Qt.AlignmentFlag.AlignTop)
            value = QLabel(text)
            value.setObjectName(f"FeatureGeometry:{label}")
            value.setWordWrap(True)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            value.setFont(mono if monospaced else font(self.font(), 14))
            grid.addWidget(value, row, 1)
        return grid

    def _state_tab(self, feature: dict, locked: bool) -> QWidget:
        """ScenarioLayerItemState: the feature's timed changes, the one in force now in
        bold, each with a jump to its time; and for a line, making it a unit's track."""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 16, 0, 0)
        title = QLabel(self.STATE_HEADING)
        title.setFont(font(self.font(), 14, QFont.Weight.DemiBold))
        layout.addWidget(title)
        clear = QPushButton("Clear state")
        clear.setObjectName("FeatureStateClear")
        clear.setEnabled(not locked and bool(feature.get("state")))
        clear.clicked.connect(lambda: self.session.store.clear_feature_state(self.feature_id))
        layout.addWidget(clear, 0, Qt.AlignmentFlag.AlignRight)
        entries = feature.get("state") or []
        now = self.session.store.state.current_time
        layout.addWidget(self._rule())
        for index, entry in enumerate(entries):
            following = entries[index + 1]["t"] if index + 1 < len(entries) else math.inf
            layout.addLayout(self._state_row(entry, index, entry["t"] <= now < following, locked))
            layout.addWidget(self._rule())
        if not locked and not is_control_measure(feature):
            self._state_geometry_section(layout, feature)
        if is_assignable_track(feature):
            self._assign_section(layout)
        layout.addStretch(1)
        return page

    def _state_geometry_section(self, layout: QVBoxLayout, feature: dict) -> None:
        """FeatureStateGeometryForm: a new shape for the feature at the current time, out
        of GeoJSON on the clipboard or lent by another feature of the same kind of
        shape, which can be deleted in the same step."""
        store = self.session.store
        state = store.state
        reason = feature_state_geometry.blocker(feature)
        layout.addWidget(self.muted(reason or "Record a new shape for this feature at the current time.", 12))
        if reason:
            return

        def report(problem: str) -> None:
            if problem:
                iface.messageBar().pushMessage("spatial-orbatter", problem, level=Qgis.Warning, duration=5)
            else:
                iface.messageBar().pushMessage(
                    "spatial-orbatter",
                    f"Recorded a new shape at {self.session.format_time(state.current_time)}",
                    level=Qgis.Info,
                    duration=3,
                )

        def paste() -> None:
            try:
                data = json.loads(QApplication.clipboard().text())
            except ValueError:
                report("Clipboard does not contain GeoJSON")
                return
            report(store.record_state_geometry(self.feature_id, data))

        paste_button = QPushButton("Paste GeoJSON geometry")
        paste_button.setObjectName("FeatureStatePaste")
        paste_button.clicked.connect(paste)
        layout.addWidget(paste_button, 0, Qt.AlignmentFlag.AlignLeft)

        kind = feature_state_geometry.geometry_kind(feature)
        sources = QComboBox()
        sources.setObjectName("FeatureStateSource")
        sources.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        sources.setMinimumContentsLength(12)
        sources.addItem("Select feature…", None)
        for layer_id in state.layer_stack:
            layer = state.layer_stack_map.get(layer_id) or {}
            for item_id in layer.get("items") or []:
                other = state.layer_item_map.get(item_id)
                # Only a feature of the same kind of shape can lend its own.
                if other is None or item_id == self.feature_id or other.get("kind", "geometry") != "geometry":
                    continue
                if feature_state_geometry.geometry_kind(other) == kind:
                    sources.addItem(f"{other.get('name') or 'Feature'}  ({layer.get('name') or 'Layer'})", item_id)
        layout.addWidget(self.muted("Use geometry from feature", 12))
        layout.addWidget(sources)
        delete_source = QCheckBox("Delete source feature")
        delete_source.setObjectName("FeatureStateDeleteSource")
        layout.addWidget(delete_source)
        use = QPushButton("Use geometry")
        use.setObjectName("FeatureStateUse")
        use.setEnabled(False)
        sources.currentIndexChanged.connect(lambda _index: use.setEnabled(sources.currentData() is not None))
        use.clicked.connect(
            lambda: report(
                store.record_state_geometry(
                    self.feature_id, None, source_id=sources.currentData(), delete_source=delete_source.isChecked()
                )
            )
        )
        layout.addWidget(use, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self._rule())

    def _rule(self) -> QFrame:
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFrameShadow(QFrame.Shadow.Plain)
        line.setStyleSheet(f"color: {PanelColors(self.palette()).border.name()};")
        return line

    def _state_row(self, entry: dict, index: int, current: bool, locked: bool) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setContentsMargins(0, 10, 0, 10)
        when = QLabel(self.session.format_time(entry["t"]))
        when.setObjectName(f"FeatureState:{index}")
        when.setFont(font(self.font(), 14, QFont.Weight.Bold if current else QFont.Weight.Medium))
        if not current:
            when.setStyleSheet(f"color: {PanelColors(self.palette()).muted_text.name()};")
        row.addWidget(when, 1)
        jump = QToolButton()
        jump.setObjectName(f"FeatureStateGo:{index}")
        jump.setIcon(QgsApplication.getThemeIcon("/gpsicons/mActionRecenter.svg"))
        jump.setToolTip("Goto Time and Place")
        jump.setAutoRaise(True)
        jump.clicked.connect(lambda: self.session.set_time(entry["t"]))
        row.addWidget(jump)
        more = QToolButton()
        more.setObjectName(f"FeatureStateMenu:{index}")
        more.setText("⋮")
        more.setAutoRaise(True)
        more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        more.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0; }")
        menu = QMenu(more)
        delete = menu.addAction("Delete", lambda: self.session.store.delete_feature_state_entry(self.feature_id, index))
        delete.setEnabled(not locked)
        more.setMenu(menu)
        row.addWidget(more)
        return row

    def _assign_section(self, layout: QVBoxLayout) -> None:
        """ "Assign track/route to unit", any unit of any side, the first top-level one
        picked to begin with as in ORBAT Mapper."""
        store = self.session.store
        state = store.state
        layout.addSpacing(16)
        layout.addWidget(self.muted("Assign track/route to unit"))
        units = QComboBox()
        units.setObjectName("FeatureAssignUnit")
        for side_id in state.sides:
            for unit, level, _parent, _group, _side in store.walk_side(side_id):
                units.addItem("    " * level + (unit.get("name") or ""), unit["id"])
        roots = [unit_id for side in state.side_map.values() for unit_id in side.get("subUnits") or []]
        roots += [unit_id for group in state.side_group_map.values() for unit_id in group.get("subUnits") or []]
        chosen = self.assign_unit_id if self.assign_unit_id in state.unit_map else (roots or [None])[0]
        units.setCurrentIndex(max(0, units.findData(chosen)))
        units.currentIndexChanged.connect(lambda _index: setattr(self, "assign_unit_id", units.currentData()))
        layout.addWidget(units)
        assign = QPushButton("Assign to unit")
        assign.setObjectName("FeatureAssign")
        assign.setEnabled(units.count() > 0)
        assign.clicked.connect(lambda: self._assign_to_unit(units.currentData()))
        layout.addWidget(assign, 0, Qt.AlignmentFlag.AlignLeft)

    def _assign_to_unit(self, unit_id: str | None) -> None:
        store = self.session.store
        unit = store.state.unit_map.get(unit_id) if unit_id else None
        if unit is None:
            return
        added, skipped = store.assign_track(self.feature_id, unit["id"], unit_speed_mps(unit))
        bar = iface.messageBar()
        if not added:
            bar.pushMessage("spatial-orbatter", "No track positions were available to assign.", level=Qgis.Warning)
            return
        note = f" {skipped} route points were skipped." if skipped else ""
        bar.pushMessage(
            "spatial-orbatter", f"Assigned {added} track positions to unit.{note}", level=Qgis.Success, duration=6
        )

    def _time_text(self, timestamp) -> str:
        return self.session.format_time(timestamp) if timestamp is not None else "Not set"

    def _edit_form(self, feature: dict, layout: QVBoxLayout) -> None:
        form = QFormLayout()
        name = QLineEdit(feature.get("name") or "")
        description = QPlainTextEdit(feature.get("description") or "")
        url = QLineEdit(feature.get("externalUrl") or "")
        form.addRow("Name", name)
        form.addRow("Description", description)
        form.addRow("External URL", url)
        layout.addLayout(form)

        def save() -> None:
            self.editing = False
            self.session.store.update_feature(
                self.feature_id,
                {
                    "name": name.text().strip() or None,
                    "description": description.toPlainText() or None,
                    "externalUrl": url.text().strip() or None,
                },
            )
            self.build()

        layout.addLayout(self.buttons(("Save", save), ("Cancel", self._stop_edit)))
        # Not yet in the dock's window, where a focus request would be ignored.
        QTimer.singleShot(0, name.setFocus)

    def _start_edit(self) -> None:
        """ "Edit feature data": the form, on the Details tab."""
        self.editing = True
        self.tab_index = 1
        self.build()

    def _stop_edit(self) -> None:
        self.editing = False
        self.build()

    def _duplicate(self) -> None:
        """A copy 24 px right of and below the feature on the map, as ORBAT Mapper makes it,
        which becomes the picked feature."""
        position = reference_position(self.session.store.state.layer_item_map[self.feature_id])
        delta = screen_offset(iface.mapCanvas(), position[1]) if position else None
        copy_id = self.session.store.duplicate_feature(self.feature_id, delta)
        if copy_id:
            self.session.select_feature(copy_id)

    def _delete(self, feature_ids: list[str]) -> None:
        store = self.session.store
        with store.transaction("Delete features"):
            for feature_id in feature_ids:
                store.delete_feature(feature_id)


def choose_entry(parent: QWidget, title: str, entries: list[tuple[str, str]]) -> str | None:
    """One of ``entries`` (id, label) picked from a list with a filter over it, the tree
    selects of the web app's forms. Shows the first 300 matches: a scenario can hold
    thousands of units, and a list of them all takes a second to build."""
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.resize(380, 460)
    layout = QVBoxLayout(dialog)
    query = QLineEdit()
    query.setPlaceholderText("Filter…")
    query.setClearButtonEnabled(True)
    found = QListWidget()
    layout.addWidget(query)
    layout.addWidget(found, 1)

    def fill(text: str) -> None:
        needle = text.strip().lower()
        found.clear()
        for entry_id, label in entries:
            if needle in label.lower():
                row = QListWidgetItem(label)
                row.setData(Qt.ItemDataRole.UserRole, entry_id)
                found.addItem(row)
                if found.count() == 300:
                    break
        found.setCurrentRow(0)

    query.textChanged.connect(fill)
    query.returnPressed.connect(dialog.accept)
    found.itemActivated.connect(lambda _item: dialog.accept())
    found.itemDoubleClicked.connect(lambda _item: dialog.accept())
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    fill("")
    accepted = dialog.exec() and found.currentItem() is not None
    chosen = found.currentItem().data(Qt.ItemDataRole.UserRole) if accepted else None
    # It has a parent, which would otherwise keep every one of these until it goes itself.
    dialog.deleteLater()
    return chosen


class EventPage(_Page):
    def __init__(self, session: ScenarioSession, parent: QWidget | None = None) -> None:
        super().__init__(session, parent)
        self.event_id = ""
        self.editing = False
        #: The media form is open (EditMediaForm), in place of the event's text.
        self.media_editing = False
        # The event's picture survives rebuilds, so it is fetched once.
        self._image = _Picture()
        self._image_url = ""

    def show_event(self, event_id: str) -> None:
        if event_id != self.event_id:
            self.editing = False
            self.media_editing = False
        self.event_id = event_id
        self.build()

    def _load_image(self, url: str) -> None:
        self._image.clear()
        reply = QgsNetworkAccessManager.instance().get(extensions.request(url))

        def loaded() -> None:
            pixmap = QPixmap()
            if pixmap.loadFromData(bytes(reply.readAll())) and url == self._image_url:
                self._image.set_source(pixmap)
            reply.deleteLater()

        reply.finished.connect(loaded)

    def _media_form(self, event: dict) -> None:
        """EditMediaForm: the event's one picture, merged into ``media[0]``."""
        store = self.session.store
        media = (event.get("media") or [{}])[0]
        form = QFormLayout()
        fields = {}
        for key, label in (
            ("url", "Image URL"),
            ("caption", "Caption"),
            ("credits", "Credits"),
            ("creditsUrl", "Credits URL"),
        ):
            fields[key] = QLineEdit(media.get(key) or "")
            fields[key].setObjectName(f"EventMedia:{key}")
            form.addRow(label, fields[key])
        self.body.addLayout(form)

        def save() -> None:
            entered = {key: field.text().strip() for key, field in fields.items()}
            merged = {key: value for key, value in {**media, **entered}.items() if value}
            self.media_editing = False
            # No address, no picture: the entry goes rather than staying empty.
            store.update_scenario_event(self.event_id, {"media": [merged] if merged.get("url") else None})
            self.build()

        def cancel() -> None:
            self.media_editing = False
            self.build()

        self.body.addLayout(self.buttons(("Save", save), ("Cancel", cancel)))

    def _start_media_edit(self) -> None:
        self.media_editing = True
        self.editing = False
        self.build()

    def build(self) -> None:
        self.body.removeWidget(self._image)
        self._image.setParent(None)
        _clear(self.body)
        store = self.session.store
        event = store.state.event_map.get(self.event_id) if store else None
        if event is None:
            return
        # The event's picture over its text, with its caption and credits, as the web
        # app's panel header shows it.
        media = (event.get("media") or [{}])[0]
        url = media.get("url") or ""
        if url:
            self.body.addWidget(self._image)
            if url != self._image_url:
                self._load_image(url)
            notes = [text for text in (media.get("caption"), media.get("credits")) if text]
            if notes:
                credit = self.muted(" · ".join(notes), 11)
                if media.get("creditsUrl"):
                    credit.setToolTip(media["creditsUrl"])
                self.body.addWidget(credit)
        self._image_url = url
        self.body.addWidget(self.muted(self.session.format_time(event["startTime"]), 12))
        if self.media_editing:
            self.body.addWidget(self.heading(event.get("title") or ""))
            self._media_form(event)
        elif self.editing:
            form = QFormLayout()
            title = QLineEdit(event.get("title") or "")
            subtitle = QLineEdit(event.get("subTitle") or "")
            description = QPlainTextEdit(event.get("description") or "")
            form.addRow("Title", title)
            form.addRow("Subtitle", subtitle)
            form.addRow("Description", description)
            self.body.addLayout(form)

            def save() -> None:
                store.update_scenario_event(
                    self.event_id,
                    {
                        "title": title.text(),
                        "subTitle": subtitle.text() or None,
                        "description": description.toPlainText() or None,
                    },
                )
                self.editing = False
                self.build()

            self.body.addLayout(self.buttons(("Save", save), ("Cancel", self._stop_edit)))
        else:
            self.body.addWidget(self.heading(event.get("title") or ""))
            if event.get("subTitle"):
                self.body.addWidget(self.muted(event["subTitle"]))
            if event.get("description"):
                description = QLabel(event["description"])
                description.setTextFormat(Qt.TextFormat.MarkdownText)
                description.setWordWrap(True)
                description.setOpenExternalLinks(True)
                self.body.addWidget(description)
            self.body.addLayout(
                self.buttons(
                    ("Edit", self._start_edit),
                    ("Edit media", self._start_media_edit),
                    ("Modify time", self._modify_time),
                    ("Delete", lambda: store.delete_scenario_event(self.event_id)),
                )
            )
            self._location(event)
        self.body.addStretch(1)

    def _location(self, event: dict) -> None:
        """ScenarioEventLocation: where the map moves when the event is reached. A map
        area, or units and map items framed where they are then; a missing one stays
        listed, as the web app lists it. Each change saves at once, as one undo step."""
        store = self.session.store
        state = store.state
        where = event.get("where")
        kind = (where or {}).get("type")
        known = where is None or kind in ("units", "geometry", "items")
        units = list((where or {}).get("units") or []) if kind in ("units", "items") else []
        features = list((where or {}).get("features") or []) if kind == "items" else []

        def save(new_where: dict | None) -> None:
            store.update_scenario_event(self.event_id, {"where": new_where})

        def camera() -> dict:
            return {key: where[key] for key in ("maxZoom", "mapAnimation") if where and key in where}

        def set_items(unit_ids: list, feature_ids: list) -> None:
            # eventLocationFromItems: units alone stay "units", for older builds.
            if not unit_ids and not feature_ids:
                save(None)
            elif not feature_ids:
                save({"type": "units", "units": unit_ids, **camera()})
            else:
                save(
                    {"type": "items", **({"units": unit_ids} if unit_ids else {}), "features": feature_ids, **camera()}
                )

        term = self.muted("Location")
        term.setFont(font(self.font(), 14, QFont.Weight.Medium))
        self.body.addWidget(term)
        if where is None:
            self.body.addWidget(self.muted("Not set. The map stays where it is when this event is reached."))
        elif not known:
            self.body.addWidget(self.muted("Set by a newer version of ORBAT Mapper. Clear it to set a new location."))
        elif kind == "geometry":
            self.body.addWidget(QLabel(f"Map area ({(where.get('geometry') or {}).get('type') or 'shape'})"))

        def chip(label: str, missing: bool, remove) -> None:
            row = QHBoxLayout()
            text = QLabel(label)
            if missing:
                slanted = font(self.font(), 14)
                slanted.setItalic(True)
                text.setFont(slanted)
                text.setStyleSheet(f"color: {self.colors.muted_text.name()};")
            row.addWidget(text, 1)
            drop = QToolButton()
            drop.setText("×")
            drop.setAutoRaise(True)
            drop.setToolTip(f"Remove {label}")
            drop.setAccessibleName(f"Remove {label}")
            drop.clicked.connect(lambda _checked=False: remove())
            row.addWidget(drop)
            self.body.addLayout(row)

        for unit_id in units:
            unit = state.unit_map.get(unit_id)
            label = (unit.get("shortName") or unit.get("name") or "Unit") if unit else "Missing unit"
            chip(label, unit is None, lambda u=unit_id: set_items([i for i in units if i != u], features))
        for feature_id in features:
            item = state.layer_item_map.get(feature_id)
            label = (item.get("name") or "Map item") if item else "Missing item"
            chip(label, item is None, lambda f=feature_id: set_items(units, [i for i in features if i != f]))

        def add_unit() -> None:
            entries = [
                (unit["id"], "    " * level + (unit.get("name") or "Unit"))
                for side_id in state.sides
                for unit, level, _parent, _group, _side in store.walk_side(side_id)
                if unit["id"] not in units
            ]
            chosen = choose_entry(self, "Add unit", entries)
            if chosen is not None:
                set_items([*units, chosen], features)

        def add_feature() -> None:
            entries = []
            for layer_id in state.layer_stack:
                layer = state.layer_stack_map.get(layer_id) or {}
                for item_id in layer.get("items") or []:
                    item = state.layer_item_map.get(item_id)
                    if item is not None and item_id not in features:
                        entries.append((item_id, f"{item.get('name') or 'Map item'}  ({layer.get('name') or 'Layer'})"))
            chosen = choose_entry(self, "Add feature or control measure", entries)
            if chosen is not None:
                set_items(units, [*features, chosen])

        def use_view() -> None:
            canvas = iface.mapCanvas()
            to_degrees = QgsCoordinateTransform(
                canvas.mapSettings().destinationCrs(), QgsCoordinateReferenceSystem("EPSG:4326"), QgsProject.instance()
            )
            try:
                view = to_degrees.transformBoundingBox(canvas.extent())
            except QgsCsException:
                iface.messageBar().pushMessage(
                    "spatial-orbatter", "This view cannot be stored as an area", level=Qgis.Warning, duration=4
                )
                return
            west, south, east, north = (
                round(value, 5) for value in (view.xMinimum(), view.yMinimum(), view.xMaximum(), view.yMaximum())
            )
            ring = [[west, south], [east, south], [east, north], [west, north], [west, south]]
            save({"type": "geometry", "geometry": {"type": "Polygon", "coordinates": [ring]}, **camera()})

        if known:
            replacing = kind == "geometry"
            self.body.addLayout(
                self.buttons(
                    ("Replace with a unit…" if replacing else "Add unit…", add_unit),
                    ("Replace with a feature…" if replacing else "Add feature…", add_feature),
                )
            )
        row = self.buttons(("Use current map view", use_view))
        if where is not None:
            # Auto (0) leaves the limit to the kind: none for an area, 15 for units and items.
            zoom = QSpinBox()
            zoom.setRange(0, 22)
            zoom.setSpecialValueText("Auto")
            zoom.setObjectName("EventLocationMaxZoom")
            zoom.setValue(int(where.get("maxZoom") or 0))
            zoom.setEnabled(known)
            zoom.setKeyboardTracking(False)

            def set_zoom(value: int) -> None:
                changed = {key: v for key, v in where.items() if key != "maxZoom"}
                if value:
                    changed["maxZoom"] = value
                save(changed)

            zoom.valueChanged.connect(set_zoom)
            row.insertWidget(row.count() - 1, QLabel("Max zoom"))
            row.insertWidget(row.count() - 1, zoom)
        self.body.addLayout(row)
        if where is not None:
            actions = [("Clear", lambda: save(None))]
            if known:
                actions.insert(0, ("Show area", lambda: self.session.scenarioEventVisited.emit(event)))
            self.body.addLayout(self.buttons(*actions))

    def _start_edit(self) -> None:
        self.editing = True
        self.media_editing = False
        self.build()

    def _stop_edit(self) -> None:
        self.editing = False
        self.build()

    def _modify_time(self) -> None:
        event = self.session.store.state.event_map[self.event_id]
        chosen = ask_time(self, self.session, "Set scenario event time", event["startTime"])
        if chosen is not None:
            self.session.store.update_scenario_event(self.event_id, {"startTime": chosen})


class DetailsDock(QgsDockWidget):
    zoomRequested = pyqtSignal(list)
    panRequested = pyqtSignal(list)
    featureZoomRequested = pyqtSignal(list)
    #: A point symbol's Move, which needs a click on the map: its id.
    pointSymbolMoveRequested = pyqtSignal(str)

    def __init__(self, session: ScenarioSession, parent: QWidget | None = None) -> None:
        super().__init__("Details", parent)
        self.setObjectName("SpatialOrbatterDetailsDock")
        self.session = session
        self.info_page = ScenarioInfoPage(session)
        self.unit_page = UnitPage(session)
        self.event_page = EventPage(session)
        self.feature_page = FeaturePage(session)
        # Imported here: the control-measure page builds on FeaturePage.
        from plugin.editor.control_measure_details import ControlMeasurePage

        self.control_measure_page = ControlMeasurePage(session)
        self.unit_page.zoomRequested.connect(self.zoomRequested)
        self.unit_page.panRequested.connect(self.panRequested)
        self.feature_page.zoomRequested.connect(self.featureZoomRequested)
        self.feature_page.moveRequested.connect(self.pointSymbolMoveRequested)
        self.control_measure_page.zoomRequested.connect(self.featureZoomRequested)
        self.stack = QStackedWidget()
        for page in (self.info_page, self.unit_page, self.event_page, self.feature_page, self.control_measure_page):
            self.stack.addWidget(page)
        self.setWidget(self.stack)
        session.scenarioReplaced.connect(self.show_current)
        session.selectionChanged.connect(self.show_current)
        session.changed.connect(lambda _changes: self.stack.currentWidget().build())
        # During playback the clock moves 30 times a second; rebuilding the unit page on
        # every tick would stall the map, so it follows at most four times a second.
        self._time_refresh = QTimer(self)
        self._time_refresh.setSingleShot(True)
        self._time_refresh.setInterval(250)
        self._time_refresh.timeout.connect(lambda: session.refresh_between_renders(self._on_time))
        session.timeChanged.connect(lambda _t: self._time_refresh.isActive() or self._time_refresh.start())

    def show_current(self) -> None:
        # Features come first, as in ORBAT Mapper's details panel.
        if self.session.active_feature_id:
            # Control measures have their own page when they are all that is picked.
            items = self.session.store.state.layer_item_map
            picked = [items.get(each) for each in self.session.selected_feature_ids]
            page = self.control_measure_page if picked and all(map(is_control_measure, picked)) else self.feature_page
            page.show_feature(self.session.active_feature_id)
            self.stack.setCurrentWidget(page)
        elif self.session.active_unit_id:
            self.unit_page.show_unit(self.session.active_unit_id)
            self.stack.setCurrentWidget(self.unit_page)
        elif self.session.active_event_id:
            self.event_page.show_event(self.session.active_event_id)
            self.stack.setCurrentWidget(self.event_page)
        else:
            self.info_page.build()
            self.stack.setCurrentWidget(self.info_page)

    def _on_time(self) -> None:
        # Unit details depend on the unit's state at the current time, and a feature's
        # State tab on which of its timed changes is in force.
        current = self.stack.currentWidget()
        if current is self.unit_page and not self.unit_page.form_open():
            self.unit_page.build()
        elif current in (self.feature_page, self.control_measure_page) and current.follows_time():
            current.build()

    def edit(self, entity_id: str) -> None:
        if entity_id in self.session.store.state.unit_map:
            self.session.select_unit(entity_id)
            self.unit_page.show_unit(entity_id, editing=True)
            self.stack.setCurrentWidget(self.unit_page)
        self.show()
        self.raise_()
