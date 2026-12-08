"""ORBAT Mapper's ToeGrid (``src/modules/grid/ToeGrid.vue``), the table that the TO&E/S tab
and the scenario's catalogues share.

Striped rows with numbers on the right, and a header click sorts ascending, descending,
then back to the given order. In edit mode a first column of ticks, whose header ticks
every row, and a last one of Edit buttons; the row being edited gives its place to its
form, which spans every column. Grids are rebuilt with their page, so what has to outlive a
rebuild lives in a :class:`GridState`.

The header's last cell opens ToeGridTableMenu: the columns to show and "Reset column
widths". Columns are resized by dragging, a handle double-clicked puts its column back.
A grid given a ``store`` keeps its columns' visibility, widths and sort in the settings
under the web app's table store name (tableStores.ts), for every scenario.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable

from qgis.core import QgsSettings
from qgis.PyQt.QtCore import QLocale, QPoint, QRect, QSize, Qt, QTimer
from qgis.PyQt.QtGui import QFont, QIcon
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QDoubleSpinBox,
    QHeaderView,
    QMenu,
    QPushButton,
    QStyle,
    QStyleOptionButton,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

#: ToeGrid's max-h-96.
MAX_HEIGHT = 384
TICK_COLUMN_WIDTH = 28
EDIT_COLUMN_WIDTH = 48
MENU_COLUMN_WIDTH = 28
TABLE_SETTINGS = "spatial_orbatter/tables/"
#: The web app's table stores for the scenario's catalogues, by catalogue.
CATALOG_TABLE_STORES = {
    "equipment": "equipmentTableStore",
    "personnel": "personnelTableStore",
    "supplies": "supplyCategoryTableStore",
    "supplyClasses": "supplyClassTableStore",
    "supplyUoMs": "supplyUoMTableStore",
    "symbolFillColors": "fillColorTableStore",
    "customSymbols": "customSymbolTableStore",
}


def _load(store: str, name: str, default: Any) -> Any:
    try:
        value = json.loads(QgsSettings().value(f"{TABLE_SETTINGS}{store}/{name}", "", type=str) or "null")
    except ValueError:
        return default
    return default if value is None else value


def _save(store: str, name: str, value: Any) -> None:
    QgsSettings().setValue(f"{TABLE_SETTINGS}{store}/{name}", json.dumps(value))


class _StayOpenMenu(QMenu):
    """A menu whose check items toggle without closing it, as the web app's column
    checkboxes do (``@select.prevent``)."""

    def mouseReleaseEvent(self, event) -> None:
        action = self.activeAction()
        if action is not None and action.isEnabled() and action.isCheckable():
            action.trigger()
            return
        super().mouseReleaseEvent(event)


def whole(value: float) -> int | float:
    """A whole number as an int, as ORBAT Mapper's JSON writes it."""
    return int(value) if float(value).is_integer() else value


class NumberField(QDoubleSpinBox):
    """A number field like a web page's: whole numbers without decimals, and decimals only
    when there are some, since supplies need them and counts do not."""

    def __init__(self, value: float, minimum: float) -> None:
        super().__init__()
        self.setDecimals(3)
        self.setRange(minimum, 999_999_999)
        self.setValue(value)

    def textFromValue(self, value: float) -> str:
        locale = QLocale(self.locale())
        locale.setNumberOptions(locale.numberOptions() | QLocale.NumberOption.OmitGroupSeparator)
        text = locale.toString(value, "f", self.decimals())
        point = locale.decimalPoint()
        return text.rstrip("0").rstrip(point) if point in text else text


@dataclass
class GridState:
    """A grid's ticked rows, its sort and the row whose form is open."""

    ticked: set = field(default_factory=set)
    #: (row key, descending), once a column header was clicked.
    sort: tuple | None = None
    edited: str | None = None
    #: Whether the stored sort has been taken up, which happens once a session.
    restored: bool = False

    def keep(self, rows: list[dict]) -> None:
        """Forget the ticks and the form of rows that are gone."""
        ids = {row["id"] for row in rows}
        self.ticked.intersection_update(ids)
        if self.edited not in ids:
            self.edited = None

    def leave_edit_mode(self) -> None:
        self.ticked.clear()
        self.edited = None


def sorted_rows(rows: list[dict], sort: tuple | None) -> list[dict]:
    """Rows in the clicked column's order, blanks last either way."""
    if not sort:
        return rows
    key, descending = sort
    filled = [row for row in rows if row[key] not in (None, "")]
    blank = [row for row in rows if row[key] in (None, "")]
    filled.sort(key=lambda row: row[key].casefold() if isinstance(row[key], str) else row[key], reverse=descending)
    return filled + blank


class _TickHeader(QHeaderView):
    """A table header with a check box in its first section: ToeGrid's select-all."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.state = Qt.CheckState.Unchecked

    def set_state(self, state: Qt.CheckState) -> None:
        self.state = state
        self.viewport().update()

    def paintSection(self, painter, rect: QRect, index: int) -> None:
        painter.save()
        super().paintSection(painter, rect, index)
        painter.restore()
        if index != 0:
            return
        option = QStyleOptionButton()
        size = self.style().pixelMetric(QStyle.PixelMetric.PM_IndicatorWidth)
        option.rect = QRect(rect.center().x() - size // 2, rect.center().y() - size // 2, size, size)
        option.state = QStyle.StateFlag.State_Enabled | {
            Qt.CheckState.Checked: QStyle.StateFlag.State_On,
            Qt.CheckState.PartiallyChecked: QStyle.StateFlag.State_NoChange,
        }.get(self.state, QStyle.StateFlag.State_Off)
        self.style().drawPrimitive(QStyle.PrimitiveElement.PE_IndicatorCheckBox, option, painter)


class ToeGrid(QTableWidget):
    """The grid of ``rows``, dicts with an ``id``, a ``name`` and each column's key, in
    ``columns``: (header, row key, width, right-aligned, and optionally a function that
    formats the value), where a width of 0 stretches the column and -1 fits it to its
    contents. A click that changes ``state`` calls ``rebuild``. ``row_form(row, following)``
    makes the edited row's form, ``following`` being the next row's id, for "Go to next on
    save"."""

    def __init__(
        self,
        columns: tuple,
        rows: list[dict],
        state: GridState,
        *,
        editing: bool,
        locked: bool,
        rebuild: Callable[[], None],
        row_form: Callable[[dict, str | None], QWidget],
        ticks_changed: Callable[[], None],
        double_clicked: Callable[[str], None],
        name: str,
        icon_px: int = 0,
        store: str | None = None,
    ) -> None:
        keys = [column[1] for column in columns]
        visibility = _load(store, "columnVisibility", {}) if store else {}
        widths = _load(store, "columnWidth", {}) if store else {}
        if store and not state.restored:
            saved = _load(store, "sorting", None)
            if isinstance(saved, list) and len(saved) == 2 and saved[0] in keys:
                state.sort = (saved[0], bool(saved[1]))
            state.restored = True
        # In edit mode a column of ticks comes first and one of Edit buttons last; the
        # table menu's cell closes the header either way.
        offset = 1 if editing else 0
        super().__init__(len(rows), len(columns) + 2 * offset + 1)
        self.setObjectName(name)
        rows = sorted_rows(rows, state.sort)
        ticked = state.ticked
        edit_column = len(columns) + offset
        menu_column = self.columnCount() - 1
        column_keys = {index: column[1] for index, column in enumerate(columns, start=offset)}
        defaults = {column[1]: column[2] for column in columns}
        if editing:
            self.setHorizontalHeader(_TickHeader(self))
        self.setHorizontalHeaderLabels([""] * offset + [column[0] for column in columns] + [""] * offset + ["⋮"])
        self.verticalHeader().hide()
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAlternatingRowColors(True)
        self.setShowGrid(False)
        self.setWordWrap(False)
        if icon_px:
            # Colour swatches and symbols in the cells, as the Settings tab's lists show them.
            self.setIconSize(QSize(icon_px, icon_px))
            self.verticalHeader().setDefaultSectionSize(icon_px + 8)
        # Widths someone dragged can outgrow the panel; the web app's grid scrolls then too.
        resized_by_hand = any(key in widths for key in keys)
        self.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded if resized_by_hand else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        header = self.horizontalHeader()
        header.setSectionsClickable(True)
        header.setHighlightSections(False)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        if editing:
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
            header.resizeSection(0, TICK_COLUMN_WIDTH)
            self.horizontalHeaderItem(0).setToolTip("Select all")
            header.setSectionResizeMode(edit_column, QHeaderView.ResizeMode.Fixed)
            header.resizeSection(edit_column, EDIT_COLUMN_WIDTH)
        right_aligned = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter

        def size_column(index: int, key: str) -> None:
            """A dragged width, else the column's own: stretching, fitted, or dragable."""
            stored, width = widths.get(key), defaults[key]
            if isinstance(stored, (int, float)) and not isinstance(stored, bool) and stored > 0:
                header.setSectionResizeMode(index, QHeaderView.ResizeMode.Interactive)
                header.resizeSection(index, int(stored))
            elif width == 0:
                header.setSectionResizeMode(index, QHeaderView.ResizeMode.Stretch)
            elif width < 0:
                header.setSectionResizeMode(index, QHeaderView.ResizeMode.ResizeToContents)
            else:
                header.setSectionResizeMode(index, QHeaderView.ResizeMode.Interactive)
                header.resizeSection(index, width)

        for index, (_title, key, _width, right, *_format) in enumerate(columns, start=offset):
            if right:
                self.horizontalHeaderItem(index).setTextAlignment(right_aligned)
            size_column(index, key)
            self.setColumnHidden(index, visibility.get(key) is False)
        header.setSectionResizeMode(menu_column, QHeaderView.ResizeMode.Fixed)
        header.resizeSection(menu_column, MENU_COLUMN_WIDTH)
        self.horizontalHeaderItem(menu_column).setToolTip("Open options")
        self.horizontalHeaderItem(menu_column).setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        header.setSortIndicatorShown(bool(state.sort))
        if state.sort:
            header.setSortIndicator(
                keys.index(state.sort[0]) + offset,
                Qt.SortOrder.DescendingOrder if state.sort[1] else Qt.SortOrder.AscendingOrder,
            )

        def open_row(row_id: str) -> None:
            state.edited = row_id
            rebuild()

        for row_index, row in enumerate(rows):
            if editing and row["id"] == state.edited:
                following = rows[row_index + 1]["id"] if row_index + 1 < len(rows) else None
                form = row_form(row, following)
                self.setSpan(row_index, 0, 1, self.columnCount())
                self.setCellWidget(row_index, 0, form)
                self.setRowHeight(row_index, form.sizeHint().height())
                # A child of the grid, so a rebuild first cancels it.
                reveal = QTimer(self)
                reveal.setSingleShot(True)
                reveal.timeout.connect(lambda index=row_index: self.scrollTo(self.model().index(index, 0)))
                reveal.start(0)
                continue
            if editing:
                tick = QTableWidgetItem()
                tick.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
                tick.setCheckState(Qt.CheckState.Checked if row["id"] in ticked else Qt.CheckState.Unchecked)
                tick.setData(Qt.ItemDataRole.UserRole, row["id"])
                self.setItem(row_index, 0, tick)
            for column_index, (_title, key, _width, right, *formats) in enumerate(columns, start=offset):
                value = row[key]
                shown = "" if value is None else formats[0](value) if formats else f"{value}"
                # A format may give an icon, or text with an icon, as for colours and symbols.
                if isinstance(shown, QIcon):
                    shown = ("", shown)
                item = QTableWidgetItem(shown[0] if isinstance(shown, tuple) else shown)
                if isinstance(shown, tuple):
                    item.setIcon(shown[1])
                if right:
                    item.setTextAlignment(right_aligned)
                if key == "name" and row.get("description"):
                    item.setToolTip(row["description"])
                self.setItem(row_index, column_index, item)
            if editing:
                edit = QPushButton("Edit")
                edit.setObjectName(f"{name}:Edit:{row['name']}")
                edit.setFlat(True)
                edit.setEnabled(not locked)
                edit.clicked.connect(lambda _checked=False, row_id=row["id"]: open_row(row_id))
                self.setCellWidget(row_index, edit_column, edit)
        height = header.sizeHint().height() + self.verticalHeader().length() + 2 * self.frameWidth()
        if resized_by_hand:
            height += self.horizontalScrollBar().sizeHint().height()
        self.setFixedHeight(min(MAX_HEIGHT, height))
        every = {row["id"] for row in rows}

        def show_all_ticked() -> None:
            if editing:
                header.set_state(
                    Qt.CheckState.Checked
                    if ticked >= every
                    else Qt.CheckState.PartiallyChecked
                    if ticked
                    else Qt.CheckState.Unchecked
                )

        def tick_changed(item: QTableWidgetItem) -> None:
            if not editing or item.column() != 0:
                return
            row_id = item.data(Qt.ItemDataRole.UserRole)
            if item.checkState() == Qt.CheckState.Checked:
                ticked.add(row_id)
            else:
                ticked.discard(row_id)
            show_all_ticked()
            ticks_changed()

        def toggle_column(index: int, key: str, on: bool) -> None:
            self.setColumnHidden(index, not on)
            visibility[key] = on
            if store:
                _save(store, "columnVisibility", visibility)

        def reset_widths() -> None:
            widths.clear()
            if store:
                _save(store, "columnWidth", {})
            rebuild()

        def open_menu() -> None:
            """ToeGridTableMenu, opened from the header's last cell and aligned to its end."""
            menu = _StayOpenMenu(self)
            menu.setObjectName(f"{name}:TableMenu")
            title = menu.addAction("Table menu")
            title.setEnabled(False)
            bold = QFont(menu.font())
            bold.setBold(True)
            title.setFont(bold)
            menu.addSeparator()
            shown = _StayOpenMenu("Columns", menu)
            for index, key in column_keys.items():
                action = shown.addAction(self.horizontalHeaderItem(index).text())
                action.setObjectName(f"{name}:Column:{key}")
                action.setCheckable(True)
                action.setChecked(not self.isColumnHidden(index))
                action.toggled.connect(lambda on, index=index, key=key: toggle_column(index, key, on))
            menu.addMenu(shown)
            menu.addAction("Reset column widths", reset_widths)
            right = header.sectionViewportPosition(menu_column) + header.sectionSize(menu_column)
            where = header.mapToGlobal(QPoint(right - menu.sizeHint().width(), header.height()))
            menu.exec(where)

        ready = False

        def resized(index: int, _old: int, new: int) -> None:
            # Only a column someone can drag keeps its width; stretching ones follow the panel.
            key = column_keys.get(index)
            if not ready or key is None or header.sectionResizeMode(index) != QHeaderView.ResizeMode.Interactive:
                return
            widths[key] = new
            if store:
                _save(store, "columnWidth", widths)

        def reset_column(index: int) -> None:
            key = column_keys.get(index)
            if key is None:
                return
            widths.pop(key, None)
            if store:
                _save(store, "columnWidth", widths)
            size_column(index, key)

        def header_clicked(section: int) -> None:
            if section == menu_column:
                open_menu()
                return
            if editing and section == 0:
                if ticked >= every:
                    ticked.clear()
                else:
                    ticked.update(every)
                self.blockSignals(True)
                for row_index in range(self.rowCount()):
                    tick = self.item(row_index, 0)
                    if tick is None:  # the row whose form is open
                        continue
                    checked = tick.data(Qt.ItemDataRole.UserRole) in ticked
                    tick.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
                self.blockSignals(False)
                show_all_ticked()
                ticks_changed()
                return
            if not 0 <= section - offset < len(keys):
                return
            # Ascending, descending, then back to the given order, as TanStack sorts.
            key = keys[section - offset]
            if state.sort == (key, False):
                state.sort = (key, True)
            elif state.sort == (key, True):
                state.sort = None
            else:
                state.sort = (key, False)
            if store:
                _save(store, "sorting", list(state.sort) if state.sort else None)
            rebuild()

        show_all_ticked()
        self.itemChanged.connect(tick_changed)
        header.sectionClicked.connect(header_clicked)
        header.sectionResized.connect(resized)
        header.sectionHandleDoubleClicked.connect(reset_column)
        ready = True
        self.cellDoubleClicked.connect(lambda row_index, _column: double_clicked(rows[row_index]["id"]))
