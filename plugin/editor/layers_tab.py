"""The ORBAT dock's Layers tab: ORBAT Mapper's ScenarioLayersTabPanel.

The scenario's layers in stack order, the first drawn lowest: map (reference) layers as
single rows, overlay layers as open headers with their features beneath. A name is greyed
while its layer or feature is hidden, by its eye or outside its time window, and a clock
marks the ones that have a window. The active layer, where new features go, is red; a
double-click on a layer makes it active. A click on a feature picks it for the details
panel (Ctrl toggles, Shift picks a range) and a double-click zooms to it. The star, the
eye and the menu show on the row under the mouse, as in ORBAT Mapper.

Map layers are added from the Add button's menu and edited in their own form, which holds
what ORBAT Mapper's map layer details do; an image given no place is laid over the middle
of the map, as the web app's OpenLayers map did. Rows are dragged as in ORBAT Mapper: a
feature above or below another or into a layer, a layer or map layer to another place in
the stack. Control-measure layers come after all the others, as the web app lists them
apart because tactical-draw draws them over everything else; their rows are tinted with
each measure's colour, and a measure of a kind this plugin's library does not know is
kept but marked. Not here yet: placing an image by dragging it on the map.
"""

from __future__ import annotations

import json
import math
from typing import TYPE_CHECKING, Callable

from qgis.core import Qgis, QgsApplication
from qgis.PyQt.QtCore import QEvent, QMimeData, QPointF, QRect, QRectF, QSize, Qt, QTimer, pyqtSignal
from qgis.PyQt.QtGui import QBrush, QColor, QDrag, QFont, QIcon, QKeySequence, QPainter, QPalette, QPixmap
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QShortcut,
    QSlider,
    QStyledItemDelegate,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qgis.utils import iface

from plugin.editor import control_measure_library, reference_layers, symbols
from plugin.editor.control_measure_layers import measure_icon
from plugin.editor.feature_layers import css_color, feature_kind, geometry_icon, reference_position
from plugin.editor.map_layers import screen_offset
from plugin.editor.style import PanelColors, font
from plugin.editor.symbol_picker import primary_button_style
from plugin.editor.time_dialog import ask_time
from plugin.scenario import control_measures
from plugin.scenario.control_measures import is_control_measure, is_control_measure_layer, is_point_symbol
from plugin.utils.qt_events import event_pos

if TYPE_CHECKING:
    from plugin.editor.session import ScenarioSession
    from plugin.scenario.store import Changes

ROW_ROLE = Qt.ItemDataRole.UserRole
#: The range rings' rows: the layer's own, a ring group's, and the rings in no group.
RING_ROWS = ("rings", "ring-group", "ring-ungrouped")
#: On a feature row's second column: whether it has a time window, for the clock.
TIMED_ROLE = Qt.ItemDataRole.UserRole + 1
ACTIONS_WIDTH = 92
#: ORBAT Mapper's text-red-800 for the active layer, and its yellow-100 for picked rows.
ACTIVE_LAYER_COLOR = "#991b1b"
PICKED_ROW_COLOR = "#fef9c3"
CLOCK_ICON = "/propertyicons/temporal.svg"
#: The eye while hidden and while shown.
EYE_ICONS = ("/mActionHideAllLayers.svg", "/mActionShowAllLayers.svg")
MAP_LAYER_ICON = "/mIconRaster.svg"
#: The Add button's map layers (addMapLayer): the menu's text and a new one's name.
NEW_MAP_LAYERS = (
    ("ImageLayer", "Add image layer", "New image layer"),
    ("XYZLayer", "Add XYZ tile layer", "New XYZ map layer"),
    ("TileJSONLayer", "Add TileJSON layer", "New TileJSON map layer"),
)
#: What a map layer's address is called in its form (TileMapLayerSettingsForm).
URL_LABELS = {
    "ImageLayer": "Image URL",
    "XYZLayer": "XYZ tile URL template",
    "TileJSONLayer": "TileJSON URL",
    "KMLLayer": "KML URL",
}
EARTH_RADIUS_M = 6378137


def georeferenced(text: str) -> dict | None:
    """loadAdvanced: Map-georeferencer's settings, with or without their braces, as an
    image layer's imageCenter (given in Web Mercator), imageScale and imageRotate, and its
    url when they name one; None when they are not that."""
    if not all(key in text for key in ("imageCenter", "imageScale", "imageRotate")):
        return None
    for candidate in (text, f"{{{text}}}"):
        try:
            raw = json.loads(candidate)
            break
        except ValueError:
            continue
    else:
        return None
    x, y = raw["imageCenter"][:2]
    lon = math.degrees(x / EARTH_RADIUS_M)
    lat = math.degrees(2 * math.atan(math.exp(y / EARTH_RADIUS_M)) - math.pi / 2)
    data = {"imageCenter": [lon, lat], "imageRotate": raw["imageRotate"], "imageScale": raw["imageScale"]}
    if raw.get("url"):
        data["url"] = raw["url"].replace(" ", "", 1)
    return data


class _RowActions(QWidget):
    """A row's buttons: a clock when it has a time window, always shown, then the buttons
    that show while the mouse is on the row."""

    def __init__(self, timed: bool) -> None:
        super().__init__()
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 4, 0)
        self._layout.setSpacing(0)
        self._layout.addStretch(1)
        self.hover_buttons: list[QWidget] = []
        if timed:
            clock = QLabel()
            clock.setPixmap(_clock_pixmap())
            clock.setToolTip("Visible for a time window only")
            self._layout.addWidget(clock)

    def add(self, button: QToolButton) -> None:
        button.setVisible(False)
        self._layout.addWidget(button)
        self.hover_buttons.append(button)

    def set_hovered(self, on: bool) -> None:
        for button in self.hover_buttons:
            button.setVisible(on)


class _OwnTextColour(QStyledItemDelegate):
    """Picked rows keep their own text colour: a hidden feature stays grey on the yellow,
    where Qt would paint every picked row in the palette's highlighted-text colour. A row
    with a time window gets its clock here until the mouse has made its buttons."""

    def initStyleOption(self, option, index) -> None:
        super().initStyleOption(option, index)
        option.palette.setBrush(QPalette.ColorRole.HighlightedText, option.palette.brush(QPalette.ColorRole.Text))

    def paint(self, painter, option, index) -> None:
        super().paint(painter, option, index)
        if index.column() == 1 and index.data(TIMED_ROLE) and self.parent().indexWidget(index) is None:
            # Where _RowActions puts it: 4 px in from the right, centred.
            rect = option.rect
            painter.drawPixmap(rect.right() - 19, rect.center().y() - 7, _clock_pixmap())


def _clock_pixmap() -> QPixmap:
    if not _CLOCK:
        _CLOCK.append(QgsApplication.getThemeIcon(CLOCK_ICON).pixmap(16, 16))
    return _CLOCK[0]


_CLOCK: list[QPixmap] = []


MIME_TYPE = "application/x-spatial-orbatter-layers"


class _LayersTree(QTreeWidget):
    """The tab's tree with ScenarioLayersTabPanel's drag and drop: a feature onto another
    (above or below it) or onto a layer, a layer or map layer onto another in the stack, a
    feature layer only among feature layers. The store makes the move; the tab rebuilds."""

    def __init__(self, dropped: Callable[[dict, str, str, str], None], color: QColor) -> None:
        super().__init__()
        self._dropped = dropped
        self._color = color
        self._press: tuple | None = None
        self._drop: tuple[QTreeWidgetItem, str] | None = None
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)

    def mousePressEvent(self, event) -> None:
        item = self.itemAt(event.pos())
        row = item.data(0, ROW_ROLE) if item is not None else None
        left = event.button() == Qt.MouseButton.LeftButton
        self._press = (event.pos(), row) if left and row and row[0] not in ("form", *RING_ROWS) else None
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._press is not None and event.buttons() & Qt.MouseButton.LeftButton:
            start, (kind, row_id) = self._press
            if (event.pos() - start).manhattanLength() >= QApplication.startDragDistance():
                self._press = None
                mime = QMimeData()
                mime.setData(MIME_TYPE, json.dumps({"kind": kind, "id": row_id}).encode())
                drag = QDrag(self)
                drag.setMimeData(mime)
                drag.exec(Qt.DropAction.MoveAction)
                self._drop = None
                self.viewport().update()
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._press = None
        super().mouseReleaseEvent(event)

    def _target(self, payload: dict, pos) -> tuple[QTreeWidgetItem, str] | None:
        target = self.itemAt(pos)
        if target is None:
            return None
        kind, target_id = target.data(0, ROW_ROLE)
        if target_id == payload["id"] or kind == "form":
            return None
        half = "above" if pos.y() < self.visualItemRect(target).center().y() else "below"
        if payload["kind"] == "feature":
            if kind == "feature":
                return target, half
            return (target, "on") if kind == "layer" else None
        if kind == "layer" or (kind == "map" and payload["kind"] == "map"):
            return target, half
        return None

    @staticmethod
    def _payload(event) -> dict | None:
        if not event.mimeData().hasFormat(MIME_TYPE):
            return None
        return json.loads(bytes(event.mimeData().data(MIME_TYPE)).decode())

    def dragEnterEvent(self, event) -> None:
        if self._payload(event) is not None:
            event.acceptProposedAction()

    def dragMoveEvent(self, event) -> None:
        payload = self._payload(event)
        drop = self._target(payload, event_pos(event)) if payload else None
        if drop != self._drop:
            self._drop = drop
            self.viewport().update()
        if drop is None:
            event.ignore()
        else:
            event.acceptProposedAction()

    def dragLeaveEvent(self, event) -> None:
        self._drop = None
        self.viewport().update()

    def dropEvent(self, event) -> None:
        payload, drop = self._payload(event), self._drop
        self._drop = None
        self.viewport().update()
        if payload is None or drop is None:
            return
        # The store moves things; Qt's own item move must not happen.
        event.setDropAction(Qt.DropAction.IgnoreAction)
        event.accept()
        target, placement = drop
        kind, target_id = target.data(0, ROW_ROLE)
        self._dropped(payload, kind, target_id, placement)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self._drop is None:
            return
        target, placement = self._drop
        rect = self.visualItemRect(target)
        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(self._color)
        if placement == "on":
            painter.drawRoundedRect(QRectF(rect).adjusted(1, 1, -2, -2), 3, 3)
        else:
            y = rect.top() if placement == "above" else rect.bottom()
            painter.fillRect(QRect(rect.left() + 8, y - 1, rect.width() - 8, 2), self._color)
            painter.drawEllipse(QPointF(rect.left() + 4, y), 4, 4)
        painter.end()


class LayersTab(QWidget):
    #: Feature ids for the map to zoom or pan to.
    zoomRequested = pyqtSignal(list)
    panRequested = pyqtSignal(list)
    #: A map layer for the map to zoom to.
    mapLayerZoomRequested = pyqtSignal(str)

    def __init__(self, session: ScenarioSession, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self.colors = PanelColors(self.palette())
        #: Overlay layers the user closed; the others show their features.
        self._closed: set[str] = set()
        # What the clock hid when the tree was last built (_time_hidden).
        self._shown_hidden: tuple = ()
        # The range rings row opens closed, as in the web app; here once opened.
        self._open_rings: set[str] = set()
        #: The layer whose edit form is open.
        self._editing = ""
        self._hovered: _RowActions | None = None
        # How to make the eye and menu of each feature row that has none yet.
        self._row_actions: dict[str, Callable[[], _RowActions]] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 8, 0, 8)
        # The web app's switch over the list: a feature the clock hides is left out of it
        # unless this is on.
        self.show_time_hidden = QCheckBox("Show time-hidden items")
        self.show_time_hidden.setObjectName("LayersShowTimeHidden")
        self.show_time_hidden.setContentsMargins(16, 0, 0, 0)
        self.show_time_hidden.toggled.connect(lambda _on: self.rebuild())
        switch_row = QHBoxLayout()
        switch_row.setContentsMargins(16, 0, 16, 4)
        switch_row.addWidget(self.show_time_hidden)
        switch_row.addStretch(1)
        layout.addLayout(switch_row)
        self.tree = _LayersTree(self._dropped, self.colors.drop)
        self.tree.setObjectName("LayersTree")
        self.tree.setColumnCount(2)
        self.tree.setHeaderHidden(True)
        self.tree.setFrameShape(QFrame.Shape.NoFrame)
        self.tree.setIndentation(16)
        self.tree.setIconSize(QSize(18, 18))
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.setMouseTracking(True)
        # Through the palette rather than a style sheet, so the yellow fills the indentation
        # too; the delegate keeps each row's own text colour on it.
        palette = self.tree.palette()
        palette.setColor(QPalette.ColorRole.Highlight, QColor(PICKED_ROW_COLOR))
        self.tree.setPalette(palette)
        self.tree.setItemDelegate(_OwnTextColour(self.tree))
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        header.resizeSection(1, ACTIONS_WIDTH)
        layout.addWidget(self.tree, 1)
        footer = QHBoxLayout()
        footer.setContentsMargins(16, 8, 16, 0)
        footer.addStretch(1)
        # ORBAT Mapper's split button: a feature layer, or from its menu a map layer.
        add = QToolButton()
        add.setObjectName("LayersAddLayer")
        add.setText("Add feature layer")
        add.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        add.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        add.clicked.connect(lambda _checked=False: self._add_layer())
        add_menu = QMenu(add)
        add_menu.addAction("Add feature layer", lambda: self._add_layer())
        add_menu.addAction("Add control-measure layer", lambda: self._add_layer(control_measure=True))
        for kind, label, _name in NEW_MAP_LAYERS:
            add_menu.addAction(label, lambda _checked=False, k=kind: self.add_map_layer(k))
        add.setMenu(add_menu)
        footer.addWidget(add)
        layout.addLayout(footer)

        self.tree.itemExpanded.connect(self._expanded)
        self.tree.itemCollapsed.connect(self._collapsed)
        self.tree.itemSelectionChanged.connect(self._picked)
        self.tree.itemDoubleClicked.connect(self._double_clicked)
        self.tree.itemEntered.connect(self._hover)
        self.tree.viewport().installEventFilter(self)
        # Features hide and show as the clock moves; during playback at most four times a
        # second, as the details panel follows.
        self._time_refresh = QTimer(self)
        self._time_refresh.setSingleShot(True)
        self._time_refresh.setInterval(250)
        self._time_refresh.timeout.connect(lambda: session.refresh_between_renders(self._time_rebuild))
        session.scenarioReplaced.connect(self._replaced)
        session.changed.connect(self._changed)
        session.timeChanged.connect(lambda _t: self._time_refresh.isActive() or self._time_refresh.start())
        session.selectionChanged.connect(self._sync_selection)
        self.rebuild()

    def _expanded(self, item: QTreeWidgetItem) -> None:
        kind, row_id = item.data(0, ROW_ROLE)
        if kind == "rings":
            self._open_rings.add(row_id)
        else:
            self._closed.discard(row_id)

    def _collapsed(self, item: QTreeWidgetItem) -> None:
        kind, row_id = item.data(0, ROW_ROLE)
        if kind == "rings":
            self._open_rings.discard(row_id)
        else:
            self._closed.add(row_id)

    def _replaced(self) -> None:
        self._closed.clear()
        self._open_rings.clear()
        self._editing = ""
        self.rebuild()

    def _time_rebuild(self) -> None:
        """A hidden tab waits until it shows: rebuilding costs as much as a playback frame.
        A shown one rebuilds only when the clock hid or showed a layer or a feature, which
        is all the time changes in it."""
        if not self.isVisible():
            self._stale = True
        elif self._time_hidden() != self._shown_hidden:
            self.rebuild()

    def _time_hidden(self) -> tuple:
        """The layers and features the clock hides now."""
        store = self.session.store
        if store is None:
            return ()
        state = store.state
        return (
            tuple(layer_id for layer_id, layer in state.layer_stack_map.items() if layer.get("_hidden")),
            tuple(item_id for item_id, item in state.layer_item_map.items() if item.get("_hidden")),
        )

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if getattr(self, "_stale", False):
            self._stale = False
            self.rebuild()

    def _changed(self, changes: Changes) -> None:
        if changes.layers or changes.everything:
            self.rebuild()

    # -- the tree ----------------------------------------------------------------------

    def rebuild(self) -> None:
        store = self.session.store
        self._shown_hidden = self._time_hidden()
        scroll = self.tree.verticalScrollBar().value()
        self._hovered = None
        self._row_actions = {}
        self.tree.blockSignals(True)
        self.tree.clear()
        if store is not None:
            state = store.state
            overlays = [i for i in state.layer_stack if (state.layer_stack_map.get(i) or {}).get("kind") == "overlay"]
            if self.session.active_layer_id not in overlays:
                self.session.set_active_layer(overlays[0] if overlays else "")
            control_measure_layers = []
            for layer_id in state.layer_stack:
                layer = state.layer_stack_map.get(layer_id) or {}
                if is_control_measure_layer(layer):
                    control_measure_layers.append(layer)
                elif layer.get("kind") == "overlay":
                    self._layer_row(layer)
                elif layer.get("kind") == "rangeRings":
                    self._range_rings_row(layer)
                else:
                    self._map_layer_row(layer)
            for layer in control_measure_layers:
                self._layer_row(layer)
        self.tree.blockSignals(False)
        self._sync_selection()
        self.tree.verticalScrollBar().setValue(scroll)

    def _brush(self, hidden: bool) -> QBrush:
        return QBrush(self.colors.muted_text if hidden else self.colors.text)

    def _layer_row(self, layer: dict) -> None:
        store = self.session.store
        layer_id = layer["id"]
        item = QTreeWidgetItem(self.tree, [layer.get("name") or "Layer"])
        item.setData(0, ROW_ROLE, ("layer", layer_id))
        item.setFlags(Qt.ItemFlag.ItemIsEnabled)
        item.setFont(0, font(self.font(), 14, QFont.Weight.DemiBold))
        item.setSizeHint(0, QSize(0, 36))
        hidden = bool(layer.get("isHidden") or layer.get("_hidden"))
        active = layer_id == self.session.active_layer_id
        item.setForeground(0, QBrush(QColor(ACTIVE_LAYER_COLOR)) if active else self._brush(hidden))
        actions = _RowActions(bool(layer.get("visibleFromT") or layer.get("visibleUntilT")))
        actions.setObjectName(f"LayerRow:{layer_id}")
        star = self._button(f"LayerStar:{layer_id}", "Set as active layer", lambda: self._set_active(layer_id))
        star.setText("★" if active else "☆")
        actions.add(star)
        actions.add(
            self._eye(
                f"LayerEye:{layer_id}",
                not layer.get("isHidden"),
                lambda: store.update_layer(layer_id, {"isHidden": None if layer.get("isHidden") else True}),
            )
        )
        actions.add(self._menu_button(f"LayerMenu:{layer_id}", lambda menu: self._layer_menu(menu, layer)))
        self.tree.setItemWidget(item, 1, actions)
        if self._editing == layer_id:
            self._form_row(item, layer_id, self._layer_form(layer))
        reveal = self.show_time_hidden.isChecked()
        for item_id in layer.get("items") or []:
            feature = store.state.layer_item_map.get(item_id)
            # Hidden by the clock, not by its own eye.
            if feature is not None and feature.get("_hidden") and not feature.get("isHidden") and not reveal:
                continue
            if is_control_measure(feature):
                self._control_measure_row(item, feature, layer, hidden)
            elif is_point_symbol(feature):
                self._point_symbol_row(item, feature, layer, hidden)
            elif feature is not None and not is_control_measure_layer(layer):
                self._feature_row(item, feature, layer, hidden)
        item.setExpanded(layer_id not in self._closed)

    def _feature_row(self, parent: QTreeWidgetItem, feature: dict, layer: dict, layer_hidden: bool) -> None:
        feature_id = feature["id"]
        kind = feature_kind(feature)
        item = QTreeWidgetItem(parent, [feature.get("name") or kind])
        item.setData(0, ROW_ROLE, ("feature", feature_id))
        item.setIcon(0, geometry_icon(kind))
        item.setSizeHint(0, QSize(0, 32))
        item.setForeground(0, self._brush(layer_hidden or bool(feature.get("_hidden"))))
        self._feature_actions(item, feature, layer)

    def _control_measure_row(self, parent: QTreeWidgetItem, measure: dict, layer: dict, layer_hidden: bool) -> None:
        """ControlMeasureListItem: its polyline icon in the colour it is drawn in, its name
        or its kind's, and a warning when this library cannot draw its kind."""
        measure_id = measure["id"]
        catalog = control_measure_library.catalog()
        supported = measure.get("graphicKind") in catalog
        item = QTreeWidgetItem(parent, [control_measures.label(measure, catalog) + ("" if supported else "  ⚠")])
        item.setData(0, ROW_ROLE, ("feature", measure_id))
        color = control_measures.resolved_color(control_measures.projection_inputs(measure))
        item.setIcon(0, measure_icon(css_color(color) if supported else self.colors.muted_text))
        if not supported:
            item.setToolTip(
                0,
                f"Unsupported control measure kind '{measure.get('graphicKind')}' — kept in the scenario, but not drawn",
            )
        item.setSizeHint(0, QSize(0, 32))
        item.setForeground(0, self._brush(layer_hidden or bool(measure.get("_hidden") or measure.get("isHidden"))))
        self._feature_actions(item, measure, layer)

    def _point_symbol_row(self, parent: QTreeWidgetItem, symbol: dict, layer: dict, layer_hidden: bool) -> None:
        """A point symbol (a ``pointSymbol`` item) in its control-measure layer: its own
        picture and its name."""
        item = QTreeWidgetItem(parent, [symbol.get("name") or "Point symbol"])
        item.setData(0, ROW_ROLE, ("feature", symbol["id"]))
        current = symbol.get("_state") or {}
        pixmap = symbols.symbol_pixmap(current.get("sidc") or symbol.get("sidc") or "", {"size": 14})
        if pixmap is not None:
            item.setIcon(0, QIcon(pixmap))
        item.setSizeHint(0, QSize(0, 32))
        item.setForeground(0, self._brush(layer_hidden or bool(symbol.get("_hidden") or symbol.get("isHidden"))))
        self._feature_actions(item, symbol, layer)

    def _feature_actions(self, item: QTreeWidgetItem, feature: dict, layer: dict) -> None:
        """A feature's or control measure's eye and menu. They show only under the mouse,
        so a row gets them when the mouse first reaches it: making them for every row cost
        most of a rebuild, 170 ms with 270 features. Until then the delegate draws the
        clock of a row with a time window."""
        store = self.session.store
        feature_id = feature["id"]
        timed = bool(feature.get("visibleFromT") or feature.get("visibleUntilT"))

        def build() -> _RowActions:
            actions = _RowActions(timed)
            actions.setObjectName(f"FeatureRow:{feature_id}")
            eye = self._eye(
                f"FeatureEye:{feature_id}",
                not feature.get("isHidden"),
                lambda: store.update_feature(feature_id, {"isHidden": None if feature.get("isHidden") else True}),
            )
            eye.setEnabled(not (feature.get("locked") or layer.get("locked")))
            actions.add(eye)
            actions.add(self._menu_button(f"FeatureMenu:{feature_id}", lambda menu: self._feature_menu(menu, feature)))
            return actions

        item.setData(1, TIMED_ROLE, timed)
        self._row_actions[feature_id] = build

    def _range_rings_row(self, layer: dict) -> None:
        """RangeRingLayer: where the range rings stand in the stack, with their count and
        an eye for all of them; under it the ring groups and the rings in no group, each
        with its count and eye. Closed at first, as in the web app. Its groups' styles
        and names are edited in a unit's Map display tab."""
        store = self.session.store
        state = store.state
        counts: dict[str, int] = {}
        for unit in state.unit_map.values():
            for ring in unit.get("rangeRings") or []:
                counts[ring.get("group") or ""] = counts.get(ring.get("group") or "", 0) + 1
        visibility = state.range_ring_visibility
        all_hidden = bool(visibility.get("hidden"))

        def row(parent, kind: str, row_id: str, text: str, hidden: bool, dimmed: bool, toggle) -> QTreeWidgetItem:
            item = QTreeWidgetItem(parent, [text])
            item.setData(0, ROW_ROLE, (kind, row_id))
            item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            item.setForeground(0, self._brush(dimmed))
            actions = _RowActions(False)
            actions.add(self._eye(f"RingsEye:{row_id or kind}", not hidden, toggle))
            self.tree.setItemWidget(item, 1, actions)
            return item

        top = row(
            self.tree,
            "rings",
            layer["id"],
            f"Range rings  {sum(counts.values())}",
            all_hidden,
            all_hidden,
            lambda: store.update_range_ring_visibility({"hidden": not all_hidden}),
        )
        top.setFont(0, font(self.font(), 14, QFont.Weight.DemiBold))
        top.setSizeHint(0, QSize(0, 36))
        for group_id, group in state.range_ring_group_map.items():
            hidden = bool(group.get("hidden"))
            row(
                top,
                "ring-group",
                group_id,
                f"{group.get('name') or 'Group'}  {counts.get(group_id, 0)}",
                hidden,
                hidden or all_hidden,
                lambda group_id=group_id, hidden=hidden: store.update_range_ring_group(
                    group_id, {"hidden": not hidden}
                ),
            ).setSizeHint(0, QSize(0, 32))
        if counts.get(""):
            ungrouped_hidden = bool(visibility.get("ungroupedHidden"))
            row(
                top,
                "ring-ungrouped",
                "",
                f"Ungrouped  {counts['']}",
                ungrouped_hidden,
                ungrouped_hidden or all_hidden,
                lambda: store.update_range_ring_visibility({"ungroupedHidden": not ungrouped_hidden}),
            ).setSizeHint(0, QSize(0, 32))
        top.setExpanded(layer["id"] in self._open_rings)

    def _form_row(self, item: QTreeWidgetItem, layer_id: str, form: QFrame) -> None:
        """A layer's edit form in a row of its own under the layer."""
        form_item = QTreeWidgetItem(item)
        form_item.setData(0, ROW_ROLE, ("form", layer_id))
        form_item.setFlags(Qt.ItemFlag.ItemIsEnabled)
        form_item.setFirstColumnSpanned(True)
        form_item.setSizeHint(0, form.sizeHint())
        self.tree.setItemWidget(form_item, 0, form)
        # A new layer comes last, so its form would open below the fold. A child of the
        # form, so a rebuild first cancels it.
        reveal = QTimer(form)
        reveal.setSingleShot(True)
        reveal.timeout.connect(lambda: self.tree.scrollToItem(form_item))
        reveal.start(0)

    def _map_layer_row(self, layer: dict) -> None:
        """A map (reference) layer, such as an image overlay: its eye and menu, and its form
        while it is edited."""
        store = self.session.store
        layer_id = layer["id"]
        source = layer.get("source") or {}
        item = QTreeWidgetItem(self.tree, [layer.get("name") or source.get("name") or "Map layer"])
        item.setData(0, ROW_ROLE, ("map", layer_id))
        item.setFlags(Qt.ItemFlag.ItemIsEnabled)
        item.setIcon(0, QgsApplication.getThemeIcon(MAP_LAYER_ICON))
        item.setFont(0, font(self.font(), 14, QFont.Weight.DemiBold))
        item.setSizeHint(0, QSize(0, 36))
        switched_off = bool(source.get("isHidden") or layer.get("isHidden"))
        item.setForeground(0, self._brush(switched_off or bool(layer.get("_hidden"))))
        actions = _RowActions(bool(layer.get("visibleFromT") or layer.get("visibleUntilT")))
        actions.setObjectName(f"MapLayerRow:{layer_id}")
        actions.add(
            self._eye(
                f"LayerEye:{layer_id}",
                not switched_off,
                lambda: store.update_map_layer(layer_id, {"isHidden": None if switched_off else True}),
            )
        )
        actions.add(self._menu_button(f"LayerMenu:{layer_id}", lambda menu: self._map_layer_menu(menu, layer)))
        self.tree.setItemWidget(item, 1, actions)
        if self._editing == layer_id:
            self._form_row(item, layer_id, self._map_layer_form(layer))
            item.setExpanded(True)

    def _button(self, name: str, tip: str, handler: Callable[[], None]) -> QToolButton:
        button = QToolButton()
        button.setObjectName(name)
        button.setAutoRaise(True)
        button.setToolTip(tip)
        button.clicked.connect(lambda _checked=False: handler())
        return button

    def _eye(self, name: str, shown: bool, handler: Callable[[], None]) -> QToolButton:
        button = self._button(name, "Toggle visibility", handler)
        button.setIcon(QgsApplication.getThemeIcon(EYE_ICONS[1 if shown else 0]))
        return button

    def _menu_button(self, name: str, fill: Callable[[QMenu], None]) -> QToolButton:
        button = QToolButton()
        button.setObjectName(name)
        button.setAutoRaise(True)
        button.setText("⋮")
        button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(button)
        fill(menu)
        button.setMenu(menu)
        return button

    # -- the mouse and the selection -----------------------------------------------------

    def _hover(self, item: QTreeWidgetItem) -> None:
        actions = self.tree.itemWidget(item, 1)
        if actions is None:
            row = item.data(0, ROW_ROLE)
            build = self._row_actions.pop(row[1], None) if row and row[0] == "feature" else None
            if build is not None:
                actions = build()
                self.tree.setItemWidget(item, 1, actions)
        if actions is self._hovered:
            return
        if self._hovered is not None:
            self._hovered.set_hovered(False)
        self._hovered = actions if isinstance(actions, _RowActions) else None
        if self._hovered is not None:
            self._hovered.set_hovered(True)

    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.Type.Leave and self._hovered is not None:
            self._hovered.set_hovered(False)
            self._hovered = None
        return False

    def _feature_items(self):
        for top in range(self.tree.topLevelItemCount()):
            layer_item = self.tree.topLevelItem(top)
            for child in range(layer_item.childCount()):
                item = layer_item.child(child)
                if item.data(0, ROW_ROLE)[0] == "feature":
                    yield item

    def _picked(self) -> None:
        """The tree's selection as the session's: the clicked feature becomes the active
        one."""
        picked = [item.data(0, ROW_ROLE)[1] for item in self.tree.selectedItems()]
        current = self.tree.currentItem()
        clicked = current.data(0, ROW_ROLE)[1] if current is not None and current.isSelected() else None
        if clicked in picked:
            picked = [feature_id for feature_id in picked if feature_id != clicked] + [clicked]
        if picked == self.session.selected_feature_ids:
            return
        if picked:
            self.session.select_features(picked)
        else:
            self.session.clear_selection()

    def _sync_selection(self) -> None:
        picked = set(self.session.selected_feature_ids)
        self.tree.blockSignals(True)
        for item in self._feature_items():
            feature_id = item.data(0, ROW_ROLE)[1]
            item.setSelected(feature_id in picked)
            bold = item.font(0)
            bold.setBold(feature_id == self.session.active_feature_id)
            item.setFont(0, bold)
        self.tree.blockSignals(False)

    def _double_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        kind, item_id = item.data(0, ROW_ROLE)
        if kind == "feature":
            self.zoomRequested.emit([item_id])
        elif kind == "layer":
            self._set_active(item_id)
        elif kind == "map":
            self.mapLayerZoomRequested.emit(item_id)

    def _dropped(self, payload: dict, target_kind: str, target_id: str, placement: str) -> None:
        """onDrop: a feature above or below another or into a layer; a layer or map layer
        before or after another in the stack, the tree listing it lowest first."""
        store = self.session.store
        if payload["kind"] == "feature":
            store.reorder_feature(payload["id"], target_id, placement)
            return
        stack = store.state.layer_stack
        from_index, to_index = stack.index(payload["id"]), stack.index(target_id)
        if placement == "below":
            to_index += 1
        if from_index < to_index:
            to_index -= 1
        store.move_layer(payload["id"], to_index)

    # -- menus ---------------------------------------------------------------------------

    def _move_actions(self, menu: QMenu, layer_id: str) -> None:
        store = self.session.store
        stack = store.state.layer_stack
        index = stack.index(layer_id)
        menu.addAction("Move up", lambda: store.move_layer(layer_id, index - 1)).setEnabled(index > 0)
        menu.addAction("Move down", lambda: store.move_layer(layer_id, index + 1)).setEnabled(index < len(stack) - 1)

    def _layer_menu(self, menu: QMenu, layer: dict) -> None:
        layer_id = layer["id"]
        menu.addAction("Zoom to", lambda: self.zoomRequested.emit(list(layer.get("items") or [])))
        menu.addAction("Set as active", lambda: self._set_active(layer_id))
        menu.addAction("Edit", lambda: self._edit_layer(layer_id))
        menu.addAction("Duplicate", lambda: self.session.store.duplicate_layer(layer_id))
        self._move_actions(menu, layer_id)
        menu.addAction("Copy as GeoJSON", lambda: self._copy_geojson(list(layer.get("items") or [])))
        menu.addAction("Delete", lambda: self._delete_layer(layer_id))

    def _map_layer_menu(self, menu: QMenu, layer: dict) -> None:
        """onMapLayerAction: zoom, edit, move and delete. Only an image or a KML layer has
        an extent to zoom to."""
        layer_id = layer["id"]
        zoom = menu.addAction("Zoom to", lambda: self.mapLayerZoomRequested.emit(layer_id))
        zoom.setEnabled((layer.get("source") or {}).get("type") in ("ImageLayer", "KMLLayer"))
        menu.addAction("Edit", lambda: self._edit_layer(layer_id))
        self._move_actions(menu, layer_id)
        menu.addAction("Delete", lambda: self.session.store.delete_layer(layer_id))

    def _feature_menu(self, menu: QMenu, feature: dict) -> None:
        """ORBAT Mapper's feature actions. Zoom, pan, delete and copy take every picked
        feature when this one is among them."""
        store = self.session.store
        feature_id = feature["id"]
        layer = store.state.layer_stack_map.get(feature["_pid"]) or {}
        items = layer.get("items") or []
        index = items.index(feature_id) if feature_id in items else 0
        locked = bool(feature.get("locked") or layer.get("locked"))

        def targets() -> list[str]:
            picked = self.session.selected_feature_ids
            return list(picked) if feature_id in picked else [feature_id]

        menu.addAction("Zoom to", lambda: self.zoomRequested.emit(targets()))
        menu.addAction("Pan to", lambda: self.panRequested.emit(targets()))
        up = menu.addAction("Move up", lambda: store.move_feature(feature_id, index - 1))
        up.setEnabled(index > 0 and not locked)
        down = menu.addAction("Move down", lambda: store.move_feature(feature_id, index + 1))
        down.setEnabled(index < len(items) - 1 and not locked)
        menu.addAction("Delete", lambda: self._delete_features(targets())).setEnabled(not locked)
        menu.addAction("Duplicate", lambda: self._duplicate(feature_id)).setEnabled(not locked)
        menu.addAction("Copy as GeoJSON", lambda: self._copy_geojson(targets()))

    # -- actions -------------------------------------------------------------------------

    def _set_active(self, layer_id: str) -> None:
        self.session.set_active_layer(layer_id)
        self.rebuild()

    def _edit_layer(self, layer_id: str) -> None:
        self._editing = layer_id
        self._closed.discard(layer_id)
        self.rebuild()

    def _add_layer(self, control_measure: bool = False) -> None:
        """A new layer on top that becomes the active one, with its edit form open; with
        ``control_measure``, a layer for control measures."""
        store = self.session.store
        if store is None:
            return
        data = (
            {"name": control_measures.NEW_LAYER_NAME, "specialization": control_measures.LAYER_SPECIALIZATION}
            if control_measure
            else {"name": "New layer"}
        )
        layer_id = store.add_layer(data)
        self.session.set_active_layer(layer_id)
        self._edit_layer(layer_id)

    def add_map_layer(self, kind: str) -> None:
        """addNewMapLayer: a new map layer on top, its form open for the address."""
        store = self.session.store
        if store is None:
            return
        name = next(name for each, _label, name in NEW_MAP_LAYERS if each == kind)
        data = {"type": kind, "name": name, "url": ""}
        if kind == "ImageLayer":
            data["attributions"] = ""
        self._edit_layer(store.add_map_layer(data))

    def _delete_layer(self, layer_id: str) -> None:
        """Without asking, as ORBAT Mapper does; when it was the active layer, the nearest
        overlay layer after it becomes active, else the nearest before it."""
        state = self.session.store.state
        if self.session.active_layer_id == layer_id:
            overlays = [i for i in state.layer_stack if (state.layer_stack_map.get(i) or {}).get("kind") == "overlay"]
            index = overlays.index(layer_id)
            rest = overlays[index + 1 :] + overlays[:index][::-1]
            self.session.set_active_layer(rest[0] if rest else "")
        self.session.store.delete_layer(layer_id)

    def _delete_features(self, feature_ids: list[str]) -> None:
        store = self.session.store
        with store.transaction("Delete features"):
            for feature_id in feature_ids:
                store.delete_feature(feature_id)

    def _duplicate(self, feature_id: str) -> None:
        position = reference_position(self.session.store.state.layer_item_map[feature_id])
        delta = screen_offset(iface.mapCanvas(), position[1]) if position else None
        copy_id = self.session.store.duplicate_feature(feature_id, delta)
        if copy_id:
            self.session.select_feature(copy_id)

    def _copy_geojson(self, feature_ids: list[str]) -> None:
        """A FeatureCollection of the features to the clipboard, with their properties as
        ORBAT Mapper writes them: kind and shape, texts, window, style, then user data."""
        items = self.session.store.state.layer_item_map
        features = []
        omitted = False
        for feature_id in feature_ids:
            item = items.get(feature_id)
            if item is None:
                continue
            if is_control_measure(item):
                # layerItemsToGeoJsonString: a control measure's drawn parts, labels too.
                drawn = control_measures.geojson_features(
                    item, control_measure_library.render_for_export, include_id=True, include_labels=True
                )
                omitted = omitted or not drawn
                features += drawn
                continue
            meta = item.get("geometryMeta") or {}
            properties = {"type": meta.get("geometryKind")}
            for key in ("radius", "shape"):
                if meta.get(key) is not None:
                    properties[key] = meta[key]
            for key in ("name", "description", "externalUrl", "locked", "isHidden", "visibleFromT", "visibleUntilT"):
                if item.get(key) is not None:
                    properties[key] = item[key]
            properties.update(item.get("style") or {})
            for key, value in (item.get("userData") or {}).items():
                properties.setdefault(key, value)
            features.append(
                {"type": "Feature", "id": feature_id, "geometry": item.get("geometry"), "properties": properties}
            )
        QApplication.clipboard().setText(json.dumps({"type": "FeatureCollection", "features": features}))
        iface.messageBar().pushMessage("spatial-orbatter", "Copied GeoJSON to clipboard", level=Qgis.Info, duration=3)
        if omitted:
            iface.messageBar().pushMessage(
                "spatial-orbatter",
                "The unsupported control measure was omitted from GeoJSON copy.",
                level=Qgis.Warning,
                duration=5,
            )

    # -- the layer form ------------------------------------------------------------------

    def _layer_form(self, layer: dict) -> QFrame:
        """EditLayerInlineForm: the layer's name and the time window it shows in."""
        form = QFrame()
        form.setObjectName("LayerForm")
        form.setAutoFillBackground(True)
        layout = QVBoxLayout(form)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)
        title = QLabel("Edit layer")
        title.setFont(font(self.font(), 14, QFont.Weight.DemiBold))
        layout.addWidget(title)
        layout.addWidget(QLabel("Layer name"))
        name = QLineEdit(layer.get("name") or "")
        name.setObjectName("LayerFormName")
        layout.addWidget(name)
        window = {"visibleFromT": layer.get("visibleFromT"), "visibleUntilT": layer.get("visibleUntilT")}
        grid = QGridLayout()
        self._window_row(grid, 0, "visibleFromT", "Visible from", window)
        self._window_row(grid, 1, "visibleUntilT", "Visible until", window)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)
        footer = QHBoxLayout()
        footer.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.setObjectName("LayerFormCancel")
        cancel.setFlat(True)
        footer.addWidget(cancel)
        save = QPushButton("Save")
        save.setObjectName("LayerFormSave")
        save.setStyleSheet(primary_button_style(self.palette()))
        footer.addWidget(save)
        layout.addLayout(footer)

        def submit() -> None:
            self._editing = ""
            self.session.store.update_layer(layer["id"], {"name": name.text().strip() or layer.get("name"), **window})
            self.rebuild()

        def close() -> None:
            self._editing = ""
            self.rebuild()

        save.clicked.connect(submit)
        cancel.clicked.connect(close)
        name.returnPressed.connect(submit)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), form, close, context=Qt.ShortcutContext.WidgetWithChildrenShortcut)
        focus_later = QTimer(form)
        focus_later.setSingleShot(True)
        focus_later.timeout.connect(name.setFocus)
        focus_later.start(0)
        return form

    def _map_layer_form(self, layer: dict) -> QFrame:
        """The map layer details' settings in one form: the name, description and external
        address (MapLayerMetaSettingsForm), the address and attributions
        (TileMapLayerSettingsForm), the opacity, a KML layer's two switches, and for an
        image the placement pasted from Map-georeferencer."""
        source = layer.get("source") or {}
        kind = source.get("type")
        form = QFrame()
        form.setObjectName("MapLayerForm")
        form.setAutoFillBackground(True)
        layout = QVBoxLayout(form)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)
        title = QLabel("Edit map layer")
        title.setFont(font(self.font(), 14, QFont.Weight.DemiBold))
        layout.addWidget(title)
        lines: dict[str, QLineEdit] = {}

        def line(key: str, label: str, value) -> QLineEdit:
            layout.addWidget(QLabel(label))
            edit = QLineEdit(value or "")
            edit.setObjectName(f"MapLayerForm:{key}")
            layout.addWidget(edit)
            lines[key] = edit
            return edit

        name = line("name", "Layer name", layer.get("name") or source.get("name"))
        url = source.get("url") or ""
        # A KML layer can hold the KML itself, which is no address to edit.
        if not (kind == "KMLLayer" and url.lstrip().startswith("<")):
            line("url", URL_LABELS.get(kind, "URL"), url)
        line("attributions", "Attributions", source.get("attributions") or layer.get("attributions"))
        layout.addWidget(QLabel("Opacity"))
        opacity_row = QHBoxLayout()
        opacity = QSlider(Qt.Orientation.Horizontal)
        opacity.setObjectName("MapLayerForm:opacity")
        opacity.setRange(0, 100)
        opacity.setValue(round(reference_layers.opacity(layer) * 100))
        percent = QLabel(f"{opacity.value()}%")
        percent.setMinimumWidth(40)
        opacity.valueChanged.connect(lambda value: percent.setText(f"{value}%"))
        opacity_row.addWidget(opacity, 1)
        opacity_row.addWidget(percent)
        layout.addLayout(opacity_row)
        switches = {}
        if kind == "KMLLayer":
            for key, label, on in (
                ("extractStyles", "Extract styles", bool(source.get("extractStyles"))),
                ("showPointNames", "Show point names", source.get("showPointNames") is not False),
            ):
                switches[key] = QCheckBox(label)
                switches[key].setObjectName(f"MapLayerForm:{key}")
                switches[key].setChecked(on)
                layout.addWidget(switches[key])
        layout.addWidget(QLabel("Description"))
        description = QPlainTextEdit(source.get("description") or layer.get("description") or "")
        description.setObjectName("MapLayerForm:description")
        description.setFixedHeight(64)
        layout.addWidget(description)
        line("externalUrl", "External URL", source.get("externalUrl") or layer.get("externalUrl"))
        pasted = None
        if kind == "ImageLayer":
            reveal = QPushButton("+ Add image from Map-georeferencer")
            reveal.setObjectName("MapLayerForm:georeferencer")
            reveal.setFlat(True)
            pasted = QPlainTextEdit()
            pasted.setObjectName("MapLayerForm:pasted")
            pasted.setPlaceholderText('"imageCenter": [...], "imageScale": [...], "imageRotate": ...')
            pasted.setFixedHeight(80)
            pasted.setVisible(False)
            reveal.clicked.connect(lambda _checked=False: pasted.setVisible(not pasted.isVisible()))
            layout.addWidget(reveal, 0, Qt.AlignmentFlag.AlignRight)
            layout.addWidget(pasted)
        footer = QHBoxLayout()
        footer.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.setObjectName("MapLayerFormCancel")
        cancel.setFlat(True)
        footer.addWidget(cancel)
        save = QPushButton("Save")
        save.setObjectName("MapLayerFormSave")
        save.setStyleSheet(primary_button_style(self.palette()))
        footer.addWidget(save)
        layout.addLayout(footer)

        def submit() -> None:
            values = {key: edit.text().strip() for key, edit in lines.items()}
            values["name"] = values["name"] or layer.get("name")
            values["description"] = description.toPlainText().strip()
            values["opacity"] = opacity.value() / 100
            values.update({key: box.isChecked() for key, box in switches.items()})
            if pasted is not None and pasted.toPlainText().strip():
                values.update(georeferenced(pasted.toPlainText()) or {})
            # An emptied text field goes; an emptied address stays, as in the web app.
            changes = {
                key: None if value == "" and key != "url" else value
                for key, value in values.items()
                if value != (source.get(key, layer.get(key)) if key != "opacity" else reference_layers.opacity(layer))
                and not (value == "" and source.get(key, layer.get(key)) is None)
            }
            placed = {**source, **{key: value for key, value in changes.items() if value is not None}}
            if kind == "ImageLayer" and placed.get("url") and not self._is_placed(placed):
                changes.update(reference_layers.middle_of_map(placed["url"]))
            self._editing = ""
            if changes:
                self.session.store.update_map_layer(layer["id"], changes)
            self.rebuild()

        def close() -> None:
            self._editing = ""
            self.rebuild()

        save.clicked.connect(submit)
        cancel.clicked.connect(close)
        name.returnPressed.connect(submit)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), form, close, context=Qt.ShortcutContext.WidgetWithChildrenShortcut)
        focus_later = QTimer(form)
        focus_later.setSingleShot(True)
        focus_later.timeout.connect(name.setFocus)
        focus_later.start(0)
        return form

    @staticmethod
    def _is_placed(source: dict) -> bool:
        return bool((source.get("imageCenter") and source.get("imageScale")) or source.get("extent"))

    def _window_row(self, grid: QGridLayout, row: int, key: str, label: str, window: dict) -> None:
        """ "Visible from" or "Visible until": the time with Change and a clear button."""
        grid.addWidget(QLabel(label), row, 0)
        value = QLabel()
        grid.addWidget(value, row, 1)
        change = QPushButton("Change")
        change.setObjectName(f"LayerForm:{key}")
        grid.addWidget(change, row, 2)
        clear = QToolButton()
        clear.setText("✕")
        clear.setAutoRaise(True)
        clear.setToolTip("Clear")
        grid.addWidget(clear, row, 3)

        def show() -> None:
            value.setText(self.session.format_time(window[key]) if window[key] is not None else "Not set")

        def pick() -> None:
            start = window[key] if window[key] is not None else self.session.store.state.current_time
            chosen = ask_time(self, self.session, label, start)
            if chosen is not None:
                window[key] = chosen
                show()

        def unset() -> None:
            window[key] = None
            show()

        change.clicked.connect(lambda _checked=False: pick())
        clear.clicked.connect(lambda _checked=False: unset())
        show()
