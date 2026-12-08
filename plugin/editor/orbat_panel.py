"""The ORBAT dock: ORBAT Mapper's left panel.

The ORBAT tab is a painted tree of sides, groups and units that mirrors the store's
effective hierarchy at the current time: a grey band per side, group headers, and 44 px
unit rows with a chevron, the unit's symbol, its name and a ``°`` when it has a position.
Clicks select through the session, drag and drop re-parents through the store, and the
tree rebuilds itself from the store after every change instead of editing items.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

from qgis.core import QgsApplication
from qgis.gui import QgsDockWidget
from qgis.PyQt.QtCore import QMimeData, QPointF, QRect, QRectF, QSize, Qt, QTimer, pyqtSignal
from qgis.PyQt.QtGui import QDrag, QFont, QPainter, QPixmap, QRegion
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QStyledItemDelegate,
    QTabWidget,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from plugin.core.settings import SpatialOrbatterSettings as Settings
from plugin.editor import glyphs, symbols
from plugin.editor.events_panel import EventsPanel
from plugin.editor.filters_tab import FiltersTab
from plugin.editor.graphics_tab import GraphicsTab
from plugin.editor.layers_tab import LayersTab
from plugin.editor.session import ANIMATION_REPAINT_MS
from plugin.editor.settings_tab import SettingsTab
from plugin.editor.style import PanelColors, font
from plugin.scenario import symbology
from plugin.utils.qt_events import drop_modifiers, event_global_pos, event_pos

if TYPE_CHECKING:
    from plugin.editor.session import ScenarioSession

KIND_ROLE = Qt.ItemDataRole.UserRole
ID_ROLE = Qt.ItemDataRole.UserRole + 1
DEPTH_ROLE = Qt.ItemDataRole.UserRole + 2

UNIT_ROW_HEIGHT = 44
SIDE_ROW_HEIGHT = 40
GROUP_ROW_HEIGHT = 36
FILTER_ROW_HEIGHT = 48
INDENT = 24
PANEL_INSET = 16
MIME_TYPE = "application/x-spatial-orbatter-orbat"
REINFORCED_MARKS = {"Reinforced": "+", "Reduced": "-", "ReinforcedReduced": "±"}


def _icon_column() -> int:
    """The symbol's column: the ORBAT symbol size in points, as the web's tree gives it."""
    return max(28, round(symbols.orbat_icon_size() * 4 / 3))


_drawn_parts: dict[int, QPixmap] = {}


def _drawn_part(pixmap: QPixmap) -> QPixmap:
    """The pixmap without its transparent margins."""
    key = pixmap.cacheKey()
    part = _drawn_parts.get(key)
    if part is None:
        if len(_drawn_parts) > 256:
            _drawn_parts.clear()
        part = pixmap.copy(QRegion(pixmap.mask()).boundingRect())
        _drawn_parts[key] = part
    return part


def unit_row_height() -> int:
    return max(UNIT_ROW_HEIGHT, _icon_column() + 16)


def _unit_left(rect: QRect, depth: int) -> int:
    return rect.left() + PANEL_INSET + INDENT * depth


def _chevron_rect(rect: QRect, depth: int) -> QRect:
    return QRect(_unit_left(rect, depth) + 3, rect.center().y() - 12, 24, 24)


def _menu_rect(rect: QRect) -> QRect:
    return QRect(rect.right() - 44, rect.center().y() - 18, 36, 36)


def _header_icon_rect(rect: QRect, slot: int) -> QRect:
    """Header icons right to left: slot 0 is the menu, then the eye, a side's filter
    toggle, then the chevron."""
    return QRect(rect.right() - 38 - 28 * slot, rect.center().y() - 12, 24, 24)


class _FilterRow(QWidget):
    """FilterQueryInput: the text, a cross clearing it and the location switch, the
    side's filter state written as they change (the text after 100 ms, as there)."""

    changed = pyqtSignal()

    def __init__(self, state: dict, colors: PanelColors, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state = state
        layout = QHBoxLayout(self)
        layout.setContentsMargins(PANEL_INSET + 8, 6, 44, 6)
        layout.setSpacing(4)
        self.edit = QLineEdit(state.get("query") or "")
        self.edit.setObjectName("OrbatFilterQuery")
        self.edit.setPlaceholderText("Filter")
        self.edit.setClearButtonEnabled(True)
        layout.addWidget(self.edit, 1)
        self.location = QToolButton()
        self.location.setObjectName("OrbatFilterLocation")
        self.location.setAutoRaise(True)
        self.location.setCheckable(True)
        self.location.setChecked(bool(state.get("location")))
        self.location.setIcon(QgsApplication.getThemeIcon("/mIconGps.svg"))
        self.location.setToolTip("Toggle location filter")
        layout.addWidget(self.location)
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(100)
        self._debounce.timeout.connect(self._commit)
        self.edit.textChanged.connect(lambda _text: self._debounce.start())
        self.location.toggled.connect(self._commit)

    def _commit(self) -> None:
        self.state["query"] = self.edit.text()
        self.state["location"] = self.location.isChecked()
        self.changed.emit()


class _Delegate(QStyledItemDelegate):
    def __init__(self, tree: OrbatTree) -> None:
        super().__init__(tree)
        self.tree = tree

    def sizeHint(self, option, index) -> QSize:
        kind = index.data(KIND_ROLE)
        height = {"side": SIDE_ROW_HEIGHT, "group": GROUP_ROW_HEIGHT, "filter": FILTER_ROW_HEIGHT}.get(
            kind, unit_row_height()
        )
        return QSize(option.rect.width(), height)

    def paint(self, painter: QPainter, option, index) -> None:
        if index.data(KIND_ROLE) != "filter":
            self.tree.paint_row(painter, option.rect, index)


class OrbatTree(QTreeWidget):
    zoomRequested = pyqtSignal(list)
    #: Centre the map on these units without changing its scale.
    panRequested = pyqtSignal(list)
    editRequested = pyqtSignal(str)

    def __init__(self, session: ScenarioSession, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self.setHeaderHidden(True)
        self.setIndentation(0)
        self.setRootIsDecorated(False)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setExpandsOnDoubleClick(False)
        self.setMouseTracking(True)
        self.setAcceptDrops(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setItemDelegate(_Delegate(self))
        self._colors = PanelColors(self.palette())
        self._items: dict[str, QTreeWidgetItem] = {}
        self._hover_item: QTreeWidgetItem | None = None
        self._press: tuple | None = None
        self._drop: tuple[QTreeWidgetItem, str] | None = None
        self._built_bucket: int | None = None
        # ORBAT Mapper's per-side filter (OrbatSide.vue): whether its box shows, the
        # text typed and whether only units with a location now are listed.
        self._filters: dict[str, dict] = {}
        self._filter_rows: dict[str, _FilterRow] = {}
        # While the clock moves the rows follow it a few times a second, not every frame.
        self._time_repaint = QTimer(self)
        self._time_repaint.setSingleShot(True)
        self._time_repaint.setInterval(ANIMATION_REPAINT_MS)
        self._time_repaint.timeout.connect(lambda: session.refresh_between_renders(self.viewport().update))
        session.scenarioReplaced.connect(lambda: self.rebuild(reset=True))
        session.changed.connect(self._on_changed)
        session.timeChanged.connect(self._on_time)
        session.selectionChanged.connect(self._on_selection)

    # -- building -------------------------------------------------------------------

    def rebuild(self, reset: bool = False) -> None:
        store = self.session.store
        expanded = set() if reset else {key for key, item in self._items.items() if item.isExpanded()}
        known = set() if reset else set(self._items)
        scroll = self.verticalScrollBar().value()
        self.clear()
        self._items = {}
        self._hover_item = None
        if store is None:
            return
        state = store.state
        self._filter_rows = {}
        for side_id in state.sides:
            side = state.side_map[side_id]
            side_item = self._add_item(None, "side", side_id, 0)
            if (self._filters.get(side_id) or {}).get("shown"):
                self._add_filter_row(side_item, side_id)
            for unit_id in side["subUnits"]:
                self._add_units(side_item, unit_id, 0)
            for group_id in side["groups"]:
                group_item = self._add_item(side_item, "group", group_id, 0)
                for unit_id in state.side_group_map[group_id]["subUnits"]:
                    self._add_units(group_item, unit_id, 0)
        for key, item in self._items.items():
            if key in known:
                item.setExpanded(key in expanded)
            elif item.data(0, KIND_ROLE) in ("side", "group"):
                entity = state.side_map.get(key) or state.side_group_map.get(key) or {}
                item.setExpanded(entity.get("initiallyOpen") is not False)
        self._built_bucket = state.hierarchy_bucket
        for side_id in self._filters:
            self._apply_filter(side_id)
        self.verticalScrollBar().setValue(scroll)

    # -- the per-side filter ---------------------------------------------------------

    def _toggle_filter(self, side_id: str) -> None:
        """The header's filter icon: the side's filter box shown or put away, its text
        and location switch kept, as the web app keeps them."""
        state = self._filters.setdefault(side_id, {"shown": False, "query": "", "location": False})
        state["shown"] = not state["shown"]
        focus = state["shown"]
        self.rebuild()
        if focus and side_id in self._filter_rows:
            self._filter_rows[side_id].edit.setFocus()

    def _add_filter_row(self, side_item: QTreeWidgetItem, side_id: str) -> None:
        item = QTreeWidgetItem()
        item.setData(0, KIND_ROLE, "filter")
        item.setData(0, ID_ROLE, side_id)
        item.setFlags(Qt.ItemFlag.ItemIsEnabled)
        side_item.addChild(item)
        row = _FilterRow(self._filters[side_id], self._colors)
        row.changed.connect(lambda side=side_id: self._apply_filter(side))
        self._filter_rows[side_id] = row
        self.setItemWidget(item, 0, row)

    def _apply_filter(self, side_id: str) -> None:
        """filterUnits: under the side only units whose name matches the text (a
        regular expression, case-insensitive) and, with the location switch, have a
        location now; a matched unit's subordinates stay unless the switch is on, and a
        match's ancestors open."""
        state = self._filters.get(side_id) or {}
        side_item = self._items.get(side_id)
        if side_item is None:
            return
        query, location = (state.get("query") or "") if state.get("shown") else "", bool(state.get("location"))
        try:
            pattern = re.compile(query, re.IGNORECASE)
        except re.error:
            pattern = re.compile(re.escape(query), re.IGNORECASE)
        units = self.session.store.state.unit_map
        active = bool(query) or (location and state.get("shown"))

        def walk(item: QTreeWidgetItem, parent_matched: bool) -> bool:
            kind = item.data(0, KIND_ROLE)
            if kind == "filter":
                return True
            if kind == "group":
                shown = False
                for index in range(item.childCount()):
                    shown = walk(item.child(index), False) or shown
                item.setHidden(active and not shown)
                if active and shown:
                    item.setExpanded(True)
                return shown
            unit = units.get(item.data(0, ID_ROLE)) or {}
            matched = False
            if pattern.search(unit.get("name") or ""):
                matched = bool((unit.get("_state") or {}).get("location")) if location else True
            child_matched = False
            for index in range(item.childCount()):
                child_matched = walk(item.child(index), matched or parent_matched) or child_matched
            shown = not active or matched or child_matched or (parent_matched and not location)
            item.setHidden(not shown)
            if active and child_matched:
                item.setExpanded(True)
            return matched or child_matched

        for index in range(side_item.childCount()):
            walk(side_item.child(index), False)
        self.viewport().update()

    def _add_item(self, parent: QTreeWidgetItem | None, kind: str, entity_id: str, depth: int) -> QTreeWidgetItem:
        item = QTreeWidgetItem()
        item.setData(0, KIND_ROLE, kind)
        item.setData(0, ID_ROLE, entity_id)
        item.setData(0, DEPTH_ROLE, depth)
        if parent is None:
            self.addTopLevelItem(item)
        else:
            parent.addChild(item)
        self._items[entity_id] = item
        return item

    def _add_units(self, parent: QTreeWidgetItem, unit_id: str, depth: int) -> None:
        unit = self.session.store.state.unit_map.get(unit_id)
        if unit is None:
            return
        item = self._add_item(parent, "unit", unit_id, depth)
        for child_id in unit["subUnits"]:
            self._add_units(item, child_id, depth + 1)

    def _on_changed(self, changes) -> None:
        if changes.structure or changes.everything:
            self.rebuild()
        else:
            self.viewport().update()

    def _on_time(self, _timestamp: int) -> None:
        # A timed hierarchy move changes the tree only when the clock crosses one.
        if self.session.store.state.hierarchy_bucket != self._built_bucket:
            self.session.refresh_between_renders(self._rebuild_for_time)
        elif self.session.time_animation:
            self._time_repaint.isActive() or self._time_repaint.start()
        else:
            self.viewport().update()

    def _rebuild_for_time(self) -> None:
        # Asked for when the clock crossed a hierarchy change; it may have crossed back.
        if self.session.is_open and self.session.store.state.hierarchy_bucket != self._built_bucket:
            self.rebuild()

    def _on_selection(self) -> None:
        self.reveal_active_unit()
        self.viewport().update()

    def reveal_active_unit(self) -> None:
        """Open the tree down to the active unit and scroll it into view."""
        item = self._items.get(self.session.active_unit_id)
        if item is not None:
            parent = item.parent()
            while parent is not None:
                parent.setExpanded(True)
                parent = parent.parent()
            self.scrollToItem(item)

    # -- painting -------------------------------------------------------------------------

    def paint_row(self, painter: QPainter, rect: QRect, index) -> None:
        item = self.itemFromIndex(index)
        kind, entity_id = index.data(KIND_ROLE), index.data(ID_ROLE)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if kind == "side":
            self._paint_side(painter, rect, item, entity_id)
        elif kind == "group":
            self._paint_group(painter, rect, item, entity_id)
        else:
            self._paint_unit(painter, rect, item, entity_id, index.data(DEPTH_ROLE) or 0)
        painter.restore()

    def _paint_header_text(self, painter: QPainter, rect: QRect, text: str, right: int) -> None:
        painter.setFont(font(self.font(), 14, QFont.Weight.Medium))
        painter.setPen(self._colors.text)
        text_rect = QRect(
            rect.left() + PANEL_INSET + 12, rect.top(), right - rect.left() - PANEL_INSET - 16, rect.height()
        )
        elided = painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, text_rect.width())
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided)

    def _paint_side(self, painter: QPainter, rect: QRect, item: QTreeWidgetItem, side_id: str) -> None:
        side = self.session.store.state.side_map.get(side_id, {})
        colors = self._colors
        painter.fillRect(rect, colors.band)
        painter.fillRect(QRect(rect.left(), rect.top(), rect.width(), 2), colors.border)
        painter.fillRect(QRect(rect.left(), rect.bottom() - 1, rect.width(), 2), colors.border)
        chevron = _header_icon_rect(rect, 3)
        self._paint_header_text(painter, rect, side.get("name", ""), chevron.left())
        glyphs.chevron(painter, QRectF(chevron), "down" if item.isExpanded() else "up", colors.muted_text)
        state = self._filters.get(side_id) or {}
        glyphs.filter_lines(
            painter,
            QRectF(_header_icon_rect(rect, 2)),
            colors.text if state.get("shown") else colors.muted_text,
            plus=bool(state.get("shown")),
        )
        glyphs.eye(painter, QRectF(_header_icon_rect(rect, 1)), colors.muted_text, crossed=bool(side.get("isHidden")))
        glyphs.dots_vertical(painter, QRectF(_header_icon_rect(rect, 0)), colors.muted_text)
        if side.get("locked"):
            glyphs.lock(painter, QRectF(_header_icon_rect(rect, 4)), colors.muted_text)

    def _paint_group(self, painter: QPainter, rect: QRect, item: QTreeWidgetItem, group_id: str) -> None:
        group = self.session.store.state.side_group_map.get(group_id, {})
        colors = self._colors
        hidden = bool(group.get("isHidden"))
        chevron = _header_icon_rect(rect, 2 if hidden else 1)
        self._paint_header_text(painter, rect, group.get("name") or "Units", chevron.left())
        glyphs.chevron(painter, QRectF(chevron), "down" if item.isExpanded() else "up", colors.muted_text)
        if hidden:
            glyphs.eye(painter, QRectF(_header_icon_rect(rect, 1)), colors.muted_text, crossed=True)
        glyphs.dots_vertical(painter, QRectF(_header_icon_rect(rect, 0)), colors.muted_text)
        if group.get("locked"):
            glyphs.lock(painter, QRectF(chevron.translated(-28, 0)), colors.muted_text)

    def _paint_unit(self, painter: QPainter, rect: QRect, item: QTreeWidgetItem, unit_id: str, depth: int) -> None:
        store = self.session.store
        unit = store.state.unit_map.get(unit_id)
        if unit is None:
            return
        colors = self._colors
        left = _unit_left(rect, depth)
        row = QRect(left, rect.top(), rect.right() - left + 1, rect.height())
        active = unit_id == self.session.active_unit_id
        if active or unit_id in self.session.selected_unit_ids:
            painter.fillRect(row, colors.selected)
        elif item is self._hover_item:
            painter.fillRect(row, colors.hover)
        if active:
            painter.fillRect(QRect(left, rect.top(), 2, rect.height()), colors.text)
        if store.is_unit_hidden(unit_id):
            painter.setOpacity(0.5)

        if item.childCount():
            glyphs.chevron(
                painter,
                QRectF(_chevron_rect(rect, depth)),
                "down" if item.isExpanded() else "right",
                colors.text if item is self._hover_item else colors.muted_text,
            )

        column = _icon_column()
        center = QPointF(left + 3 + 24 + 4 + column / 2, rect.center().y())
        ratio = self.devicePixelRatioF()
        pixmap = symbols.symbol_pixmap(store.unit_sidc(unit), symbols.tree_symbol_options(store, unit), ratio)
        if pixmap is not None:
            if pixmap.height() / ratio > rect.height():
                # A headquarters' picture is padded to keep the foot of its staff in the
                # middle, for the map; here that would put the frame on the row above.
                pixmap = _drawn_part(pixmap)
            size = pixmap.size() / ratio
            painter.drawPixmap(QPointF(center.x() - size.width() / 2, center.y() - size.height() / 2), pixmap)
        state = unit.get("_state") or {}
        mark = REINFORCED_MARKS.get(state.get("reinforcedStatus") or unit.get("reinforcedStatus") or "")
        if mark:
            painter.setFont(font(self.font(), 12, QFont.Weight.Medium))
            painter.setPen(colors.text)
            painter.drawText(QPointF(center.x() + column / 2 - 2, center.y() - 6), mark)

        label_left = left + 3 + 24 + 4 + column + 8
        right = _menu_rect(rect).left() - (24 if unit.get("locked") else 0)
        label = unit.get("name") or ""
        if symbols.display().orbat_short_name:
            label = unit.get("shortName") or label
        if state.get("location"):
            label += " °"
        painter.setFont(font(self.font(), 14, QFont.Weight.Medium if active else QFont.Weight.Normal))
        painter.setPen(colors.text)
        label_rect = QRect(label_left, rect.top(), max(0, right - label_left), rect.height())
        elided = painter.fontMetrics().elidedText(label, Qt.TextElideMode.ElideRight, label_rect.width())
        painter.drawText(label_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided)
        if unit.get("locked"):
            glyphs.lock(painter, QRectF(right, rect.center().y() - 12, 24, 24), colors.muted_text)
        if item is self._hover_item or active:
            glyphs.dots_vertical(painter, QRectF(_menu_rect(rect)), colors.muted_text)

    def apply_display_settings(self) -> None:
        """Rows laid out again for the settings' symbol size and names."""
        self.doItemsLayout()
        self.viewport().update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self._drop is None:
            return
        target, placement = self._drop
        rect = self.visualItemRect(target)
        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(self._colors.drop)
        if placement == "on":
            painter.drawRoundedRect(QRectF(rect).adjusted(1, 1, -2, -2), 3, 3)
        else:
            y = rect.top() if placement == "above" else rect.bottom()
            left = _unit_left(rect, target.data(0, DEPTH_ROLE) or 0)
            painter.fillRect(QRect(left + 4, y - 1, rect.right() - left - 4, 2), self._colors.drop)
            painter.drawEllipse(QPointF(left, y), 4, 4)
        painter.end()

    # -- mouse ------------------------------------------------------------------------------

    def _zone(self, item: QTreeWidgetItem, pos) -> str:
        rect = self.visualItemRect(item)
        kind = item.data(0, KIND_ROLE)
        if kind == "unit":
            if item.childCount() and _chevron_rect(rect, item.data(0, DEPTH_ROLE) or 0).contains(pos):
                return "chevron"
            return "menu" if _menu_rect(rect).contains(pos) else "body"
        if _header_icon_rect(rect, 0).contains(pos):
            return "menu"
        hidden_group = kind == "group" and self._entity(item).get("isHidden")
        if (kind == "side" or hidden_group) and _header_icon_rect(rect, 1).contains(pos):
            return "eye"
        if kind == "side" and _header_icon_rect(rect, 2).contains(pos):
            return "filter"
        return "body"

    def _entity(self, item: QTreeWidgetItem) -> dict:
        return self.session.store.entity(item.data(0, ID_ROLE)) or {}

    def mousePressEvent(self, event) -> None:
        item = self.itemAt(event.pos())
        if item is None:
            return
        self.setCurrentItem(item)
        kind, entity_id = item.data(0, KIND_ROLE), item.data(0, ID_ROLE)
        if kind == "filter":
            return
        if event.button() == Qt.MouseButton.RightButton:
            self._show_menu(item, event_global_pos(event))
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        zone = self._zone(item, event.pos())
        if zone == "chevron":
            item.setExpanded(not item.isExpanded())
        elif zone == "menu":
            self._show_menu(item, self.viewport().mapToGlobal(_menu_rect(self.visualItemRect(item)).bottomLeft()))
        elif zone == "eye":
            self._toggle_hidden(kind, entity_id)
        elif zone == "filter":
            self._toggle_filter(entity_id)
        elif kind == "unit":
            modifiers = event.modifiers()
            if modifiers & Qt.KeyboardModifier.ShiftModifier and self.session.active_unit_id:
                self._select_range(entity_id)
            else:
                self.session.select_unit(entity_id, toggle=bool(modifiers & Qt.KeyboardModifier.ControlModifier))
            self._press = (event.pos(), item)
        else:
            self.session.set_active_parent(entity_id)
            item.setExpanded(not item.isExpanded())
            self._press = (event.pos(), item)

    def mouseDoubleClickEvent(self, event) -> None:
        item = self.itemAt(event.pos())
        if item is not None and item.data(0, KIND_ROLE) == "unit" and self._zone(item, event.pos()) == "body":
            item.setExpanded(not item.isExpanded())

    def mouseMoveEvent(self, event) -> None:
        hover = self.itemAt(event.pos())
        if hover is not self._hover_item:
            self._hover_item = hover
            self.viewport().update()
        if self._press and event.buttons() & Qt.MouseButton.LeftButton:
            start, item = self._press
            if (event.pos() - start).manhattanLength() >= QApplication.startDragDistance():
                self._press = None
                self._start_drag(item)

    def mouseReleaseEvent(self, event) -> None:
        self._press = None

    def leaveEvent(self, event) -> None:
        self._hover_item = None
        self.viewport().update()
        super().leaveEvent(event)

    def _select_range(self, unit_id: str) -> None:
        """Shift-click: every visible unit row between the active unit and this one."""
        rows = []
        iterator_item = self.topLevelItem(0)
        while iterator_item is not None:
            if iterator_item.data(0, KIND_ROLE) == "unit":
                rows.append(iterator_item.data(0, ID_ROLE))
            iterator_item = self.itemBelow(iterator_item)
        if self.session.active_unit_id not in rows or unit_id not in rows:
            return
        first, last = sorted((rows.index(self.session.active_unit_id), rows.index(unit_id)))
        active = self.session.active_unit_id
        self.session.select_units(rows[first : last + 1])
        self.session.active_unit_id = active
        self.viewport().update()

    def _toggle_hidden(self, kind: str, entity_id: str) -> None:
        store = self.session.store
        entity = store.entity(entity_id) or {}
        data = {"isHidden": not entity.get("isHidden")}
        if kind == "side":
            store.update_side(entity_id, data)
        else:
            store.update_side_group(entity_id, data)

    # -- drag and drop ---------------------------------------------------------------------

    def _start_drag(self, item: QTreeWidgetItem) -> None:
        kind, entity_id = item.data(0, KIND_ROLE), item.data(0, ID_ROLE)
        ids = [entity_id]
        if kind == "unit" and entity_id in self.session.selected_unit_ids:
            ids = list(self.session.selected_unit_ids)
        mime = QMimeData()
        mime.setData(MIME_TYPE, json.dumps({"kind": kind, "ids": ids}).encode())
        drag = QDrag(self)
        drag.setMimeData(mime)
        if kind == "unit":
            unit = self.session.store.state.unit_map[entity_id]
            store = self.session.store
            pixmap = symbols.symbol_pixmap(
                store.unit_sidc(unit), symbols.tree_symbol_options(store, unit), self.devicePixelRatioF()
            )
            if pixmap is not None:
                drag.setPixmap(pixmap)
        drag.exec(Qt.DropAction.MoveAction | Qt.DropAction.CopyAction, Qt.DropAction.MoveAction)
        self._drop = None
        self.viewport().update()

    @staticmethod
    def _payload(event) -> dict | None:
        if not event.mimeData().hasFormat(MIME_TYPE):
            return None
        return json.loads(bytes(event.mimeData().data(MIME_TYPE)).decode())

    def _drop_target(self, payload: dict, pos) -> tuple[QTreeWidgetItem, str] | None:
        target = self.itemAt(pos)
        if target is None:
            return None
        target_kind, target_id = target.data(0, KIND_ROLE), target.data(0, ID_ROLE)
        if target_id in payload["ids"]:
            return None
        rect = self.visualItemRect(target)
        third = rect.height() / 3
        kind = payload["kind"]
        if kind == "side":
            return (target, "above" if pos.y() < rect.center().y() else "below") if target_kind == "side" else None
        if kind == "group":
            if target_kind == "side":
                return target, "on"
            if target_kind == "group":
                return target, "above" if pos.y() < rect.center().y() else "below"
            return None
        if target_kind == "unit":
            if pos.y() < rect.top() + third:
                return target, "above"
            if pos.y() > rect.bottom() - third:
                return target, "below"
        return target, "on"

    def dragEnterEvent(self, event) -> None:
        if self._payload(event) is not None:
            event.acceptProposedAction()

    def dragMoveEvent(self, event) -> None:
        payload = self._payload(event)
        drop = self._drop_target(payload, event_pos(event)) if payload else None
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
        payload = self._payload(event)
        drop = self._drop
        self._drop = None
        if payload is None or drop is None:
            return
        # The store moves things; Qt's own item move must not happen.
        event.setDropAction(Qt.DropAction.IgnoreAction)
        event.accept()
        target, placement = drop
        target_id = target.data(0, ID_ROLE)
        store = self.session.store
        kind = payload["kind"]
        if kind == "side":
            store.move_side(payload["ids"][0], target_id, placement)
            return
        if kind == "group":
            store.change_side_group_parent(payload["ids"][0], target_id, placement)
            return
        copy = bool(drop_modifiers(event) & Qt.KeyboardModifier.ControlModifier)
        with_state = bool(drop_modifiers(event) & Qt.KeyboardModifier.AltModifier)
        # Placing each unit right below the target reverses their order, so go backwards.
        unit_ids = list(reversed(payload["ids"])) if placement == "below" else payload["ids"]
        with store.transaction("Copy units" if copy else "Move units"):
            for unit_id in unit_ids:
                if copy:
                    unit_id = store.clone_unit(
                        unit_id, target="end", include_subordinates=True, include_state=with_state
                    )
                if self.session.record_hierarchy and not copy:
                    store.record_unit_hierarchy_move(unit_id, target_id, placement)
                else:
                    store.change_unit_parent(unit_id, target_id, placement)
        if placement == "on" and target_id in self._items:
            self._items[target_id].setExpanded(True)

    # -- menus --------------------------------------------------------------------------------

    def _show_menu(self, item: QTreeWidgetItem, position) -> None:
        kind, entity_id = item.data(0, KIND_ROLE), item.data(0, ID_ROLE)
        menu = {"unit": self._unit_menu, "side": self._side_menu, "group": self._group_menu}[kind](entity_id)
        menu.exec(position)

    @staticmethod
    def _add(menu: QMenu, label: str, handler, enabled: bool = True):
        action = menu.addAction(label)
        action.triggered.connect(lambda _checked=False: handler())
        action.setEnabled(enabled)
        return action

    def _set_branch_expanded(self, entity_id: str, expanded: bool) -> None:
        root = self._items.get(entity_id)
        stack = [root] if root else []
        while stack:
            current = stack.pop()
            current.setExpanded(expanded)
            stack.extend(current.child(i) for i in range(current.childCount()))

    def _add_subordinate(self, parent_id: str) -> None:
        self.session.store.create_subordinate_unit(parent_id)
        if parent_id in self._items:
            self._items[parent_id].setExpanded(True)

    def _hide_subordinates(self, unit_id: str) -> None:
        """HideSubordinatesDialog: which part of the unit's branch stays on the map, by a
        depth below the unit, a smallest echelon or both. With the unit among several
        selected ones, all of their branches."""
        store = self.session.store
        unit = store.state.unit_map.get(unit_id)
        if unit is None:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Hide subordinates below")
        layout = QVBoxLayout(dialog)
        note = QLabel(
            f"Choose which subordinates of {unit.get('name') or 'the unit'} stay on the map. A unit deeper or "
            "smaller than the limits is hidden together with its own subordinates; the rest of the branch is shown."
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        form = QFormLayout()
        depth = QComboBox()
        depth.setObjectName("HideSubordinatesDepth")
        depth.addItem("Any depth", None)
        for levels in range(1, 6):
            depth.addItem("1 level" if levels == 1 else f"{levels} levels", levels)
        depth.setCurrentIndex(1)
        echelon = QComboBox()
        echelon.setObjectName("HideSubordinatesEchelon")
        echelon.addItem("Any echelon", None)
        for code, text in reversed(symbology.ECHELON_VALUES):
            if code != "00":
                echelon.addItem(text, code)
        form.addRow("Levels below", depth)
        form.addRow("Smallest echelon", echelon)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Apply | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Apply).clicked.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec():
            picked = self.session.selected_unit_ids
            roots = list(picked) if unit_id in picked else [unit_id]
            store.set_branch_visibility(roots, depth.currentData(), echelon.currentData())

    def _unit_menu(self, unit_id: str) -> QMenu:
        store = self.session.store
        unit = store.state.unit_map[unit_id]
        locked = store.is_unit_locked(unit_id)
        parent = store.entity(unit.get("_basePid"))
        siblings = parent["_baseSubUnits"] if parent else [unit_id]
        menu = QMenu(self)
        add = self._add
        add(menu, "Add subordinate", lambda: self._add_subordinate(unit_id), not locked)
        add(menu, "Delete", lambda: store.delete_unit(unit_id), not locked)
        add(menu, "Clear state", lambda: store.clear_unit_state(unit_id), not locked)
        add(menu, "Edit", lambda: (self.session.select_unit(unit_id), self.editRequested.emit(unit_id)), not locked)
        add(menu, "Expand branch", lambda: self._set_branch_expanded(unit_id, True), bool(unit["subUnits"]))
        add(menu, "Collapse branch", lambda: self._set_branch_expanded(unit_id, False), bool(unit["subUnits"]))
        add(
            menu,
            "Zoom to",
            lambda: self.zoomRequested.emit([unit_id]),
            bool((unit.get("_state") or {}).get("location")),
        )
        add(
            menu,
            "Pan to",
            lambda: self.panRequested.emit([unit_id]),
            bool((unit.get("_state") or {}).get("location")),
        )
        # Per-unit hiding: the unit itself, or it and everything under it.
        if unit.get("isHidden"):
            add(menu, "Show on map", lambda: store.set_units_hidden([unit_id], False))
        else:
            add(menu, "Hide on map", lambda: store.set_units_hidden([unit_id], True))
        if unit["subUnits"]:
            branch = store.branch_unit_ids(unit_id)
            add(menu, "Hide branch on map", lambda: store.set_units_hidden(branch, True))
            add(menu, "Show branch on map", lambda: store.set_units_hidden(branch, False))
            add(menu, "Hide subordinates below…", lambda: self._hide_subordinates(unit_id))
        add(menu, "Duplicate", lambda: store.clone_unit(unit_id), not locked)
        add(menu, "Duplicate (with state)", lambda: store.clone_unit(unit_id, include_state=True), not locked)
        add(menu, "Duplicate hierarchy", lambda: store.clone_unit(unit_id, include_subordinates=True), not locked)
        add(
            menu,
            "Duplicate hierarchy (with state)",
            lambda: store.clone_unit(unit_id, include_subordinates=True, include_state=True),
            not locked,
        )
        add(menu, "Move up", lambda: store.reorder_unit(unit_id, "up"), not locked and siblings[0] != unit_id)
        add(menu, "Move down", lambda: store.reorder_unit(unit_id, "down"), not locked and siblings[-1] != unit_id)
        add(
            menu,
            "Move up in hierarchy",
            lambda: store.change_unit_parent(unit_id, unit["_pid"], "below"),
            not locked and unit.get("_pid") in store.state.unit_map,
        )
        container_locked = store.is_unit_locked(unit_id, exclude_unit=True)
        if unit.get("locked"):
            add(
                menu,
                "Unlock",
                lambda: store.update_unit(unit_id, {"locked": False}, ignore_locked=True),
                not container_locked,
            )
        else:
            add(
                menu,
                "Lock",
                lambda: store.update_unit(unit_id, {"locked": True}, ignore_locked=True),
                not container_locked,
            )
        return menu

    def _side_menu(self, side_id: str) -> QMenu:
        store = self.session.store
        side = store.state.side_map[side_id]
        locked = bool(side.get("locked"))
        menu = QMenu(self)
        add = self._add
        add_menu = menu.addMenu("Add")
        add_menu.setEnabled(not locked)
        add(add_menu, "Add side", store.add_side)
        add(add_menu, "Add group", lambda: store.add_side_group(side_id))
        add(add_menu, "Add root unit", lambda: self._add_subordinate(side_id))
        add(menu, "Edit", lambda: self.editRequested.emit(side_id), not locked)
        add(menu, "Move up", lambda: store.reorder_side(side_id, "up"), not locked and store.state.sides[0] != side_id)
        add(
            menu,
            "Move down",
            lambda: store.reorder_side(side_id, "down"),
            not locked and store.state.sides[-1] != side_id,
        )
        add(menu, "Duplicate", lambda: store.clone_side(side_id), not locked)
        add(menu, "Duplicate (with state)", lambda: store.clone_side(side_id, include_state=True), not locked)
        add(menu, "Unlock side" if locked else "Lock side", lambda: store.update_side(side_id, {"locked": not locked}))
        hidden = bool(side.get("isHidden"))
        add(menu, "Show side" if hidden else "Hide side", lambda: store.update_side(side_id, {"isHidden": not hidden}))
        add(menu, "Expand units", lambda: self._set_branch_expanded(side_id, True), not locked)
        add(menu, "Collapse units", lambda: self._set_branch_expanded(side_id, False), not locked)
        add(menu, "Delete side", lambda: store.delete_side(side_id), not locked)
        closed = menu.addAction("Initially closed")
        closed.setCheckable(True)
        closed.setChecked(side.get("initiallyOpen") is False)
        closed.setEnabled(not locked)
        closed.toggled.connect(
            lambda checked: store.update_side(side_id, {"initiallyOpen": False if checked else None})
        )
        return menu

    def _group_menu(self, group_id: str) -> QMenu:
        store = self.session.store
        group = store.state.side_group_map[group_id]
        side = store.state.side_map.get(group["_pid"], {})
        locked = bool(group.get("locked") or side.get("locked"))
        groups = side.get("groups") or [group_id]
        menu = QMenu(self)
        add = self._add
        add(menu, "Add root unit", lambda: self._add_subordinate(group_id), not locked)
        add(menu, "Edit group", lambda: self.editRequested.emit(group_id), not locked)
        add(menu, "Delete group", lambda: store.delete_side_group(group_id), not locked)
        add(menu, "Move up", lambda: store.reorder_side_group(group_id, "up"), not locked and groups[0] != group_id)
        add(
            menu, "Move down", lambda: store.reorder_side_group(group_id, "down"), not locked and groups[-1] != group_id
        )
        add(menu, "Duplicate", lambda: store.clone_side_group(group_id), not locked)
        add(menu, "Duplicate (with state)", lambda: store.clone_side_group(group_id, include_state=True), not locked)
        own_lock = bool(group.get("locked"))
        add(
            menu,
            "Unlock group" if own_lock else "Lock group",
            lambda: store.update_side_group(group_id, {"locked": not own_lock}),
            not side.get("locked"),
        )
        hidden = bool(group.get("isHidden"))
        add(
            menu,
            "Show group" if hidden else "Hide group",
            lambda: store.update_side_group(group_id, {"isHidden": not hidden}),
            not side.get("isHidden"),
        )
        add(menu, "Expand units", lambda: self._set_branch_expanded(group_id, True))
        add(menu, "Collapse units", lambda: self._set_branch_expanded(group_id, False))
        closed = menu.addAction("Initially closed")
        closed.setCheckable(True)
        closed.setChecked(group.get("initiallyOpen") is False)
        closed.toggled.connect(
            lambda checked: store.update_side_group(group_id, {"initiallyOpen": False if checked else None})
        )
        return menu


class _RecordToggle(QToolButton):
    """A footer toggle with ORBAT Mapper's recording dot: red while recording."""

    def __init__(self, text: str, tooltip: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setText(text)
        self.setToolTip(tooltip)
        self.setCheckable(True)
        self.setAutoRaise(True)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.setStyleSheet("QToolButton { padding: 4px 8px 4px 20px; }")

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        colors = PanelColors(self.palette())
        glyphs.dot(
            painter, QPointF(10, self.height() / 2), 3.5, colors.recording if self.isChecked() else colors.border
        )
        painter.end()


class OrbatDock(QgsDockWidget):
    def __init__(self, session: ScenarioSession, parent: QWidget | None = None) -> None:
        super().__init__("ORBAT", parent)
        self.setObjectName("SpatialOrbatterOrbatDock")
        self.session = session
        self.tree = OrbatTree(session)

        orbat_page = QWidget()
        layout = QVBoxLayout(orbat_page)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.tree, 1)
        self.add_side_button = QPushButton("Add side")
        self.add_side_button.clicked.connect(lambda: session.store.add_side())
        side_row = QHBoxLayout()
        side_row.setContentsMargins(16, 8, 16, 8)
        side_row.addWidget(self.add_side_button)
        side_row.addStretch(1)
        layout.addLayout(side_row)

        footer = QFrame()
        footer.setFrameShape(QFrame.Shape.NoFrame)
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(12, 6, 12, 6)
        footer_layout.addStretch(1)
        self.record_hierarchy = _RecordToggle("Hierarchy", "Record unit hierarchy changes at the current scenario time")
        self.record_position = _RecordToggle("Position", "Record unit positions at the current scenario time")
        self.record_hierarchy.toggled.connect(lambda on: session.set_recording(hierarchy=on))
        self.record_position.toggled.connect(lambda on: session.set_recording(position=on))
        footer_layout.addWidget(self.record_hierarchy)
        footer_layout.addWidget(self.record_position)
        layout.addWidget(footer)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(orbat_page, "ORBAT")
        self.events = EventsPanel(session)
        self.tabs.addTab(self.events, "Events")
        self.layers = LayersTab(session)
        self.tabs.addTab(self.layers, "Layers")
        # Select sits between Layers and Settings, as in the web app.
        self.filters = FiltersTab(session)
        self.filters.zoomRequested.connect(self.tree.zoomRequested)
        self.tabs.addTab(self.filters, "Select")
        # Graphics after Select, as in the web app.
        self.graphics = GraphicsTab(session)
        self.tabs.addTab(self.graphics, "Graphics")
        self.settings = SettingsTab(session)
        self.tabs.addTab(self.settings, "Settings")
        self.setWidget(self.tabs)

        session.scenarioReplaced.connect(self._sync)
        session.recordingChanged.connect(self._sync)
        session.changed.connect(lambda _changes: self._sync())

    def _sync(self) -> None:
        store = self.session.store
        self.add_side_button.setVisible(store is not None and len(store.state.sides) < 2)
        self.record_hierarchy.setChecked(self.session.record_hierarchy)
        self.record_position.setChecked(self.session.record_position)
