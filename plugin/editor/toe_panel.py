"""The unit details' TO&E/S tab: ORBAT Mapper's UnitDetailsToe and UnitDetailsSupplies.

Its rows are the equipment, personnel or supplies of the selected units, and of all their
subordinates while "Include subordinates" is on, at the current scenario time: each
unit's ``_state`` values, so timed updates and diffs count, summed per item with
``onHand`` defaulting to ``count``. Like the rest of the details panel the tab is rebuilt
from the store after every change, so what has to outlive a rebuild lives in
:class:`ToeView`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable

from qgis.core import QgsSettings
from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtGui import QFont, QKeySequence
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QShortcut,
    QTabBar,
    QVBoxLayout,
    QWidget,
)

from plugin.editor.style import PanelColors, font
from plugin.editor.symbol_picker import primary_button_style
from plugin.editor.toe_grid import GridState, NumberField, ToeGrid, whole

if TYPE_CHECKING:
    from plugin.editor.session import ScenarioSession
    from plugin.scenario.store import ScenarioStore

KINDS = ("equipment", "personnel", "supplies")
TAB_LABELS = ("Equipment", "Personnel", "Supplies")


def _percent(value: int) -> str:
    return f"{value}%"


#: ToeGrid columns: (header, row key, width, right-aligned, value format).
ITEM_COLUMNS = (
    ("Name", "name", 0, False),
    ("Asgd.", "count", 64, True),
    ("Avail.", "onHand", 64, True),
    ("%", "percent", 56, True, _percent),
)
SUPPLY_COLUMNS = (
    ("Name", "name", 0, False),
    ("Class", "supplyClass", -1, False),
    ("Asgd.", "count", 56, True),
    ("Avail.", "onHand", 56, True),
    ("Unit", "uom", -1, False),
    ("%", "percent", 48, True, _percent),
)
CATALOGS = {"equipment": "equipment_map", "personnel": "personnel_map", "supplies": "supply_category_map"}
CATEGORY_LABELS = {"equipment": "Equipment category", "personnel": "Personnel category", "supplies": "Supply category"}
SETTINGS_GROUP = "spatial_orbatter/toe/"
#: The web app's table stores for the three tables (tableStores.ts).
UNIT_TABLE_STORES = {
    "equipment": "unitEquipmentTableStore",
    "personnel": "unitPersonnelTableStore",
    "supplies": "unitSupplyTableStore",
}


def _setting(name: str, default: bool) -> bool:
    return QgsSettings().value(SETTINGS_GROUP + name, default, type=bool)


def _store_setting(name: str, value: bool) -> None:
    QgsSettings().setValue(SETTINGS_GROUP + name, value)


def go_to_next() -> bool:
    """The "Go to next on save" switch, which ORBAT Mapper's row forms share."""
    return _setting("goToNextOnSubmit", True)


def set_go_to_next(on: bool) -> None:
    _store_setting("goToNextOnSubmit", on)


@dataclass
class ToeView:
    """What ORBAT Mapper's ui and TO&E stores keep: the open sub-tab, edit mode, the add
    forms and each sub-tab's grid, shared by every unit for the session. "Include
    subordinates", the equipment and personnel add forms, the row form's modes and "Go to
    next on save" are remembered between sessions, as ORBAT Mapper keeps them in local
    storage."""

    tab: int = 0
    edit_mode: bool = False
    include_before_edit: bool | None = None
    supplies_add_open: bool = False
    grids: dict = field(default_factory=lambda: {kind: GridState() for kind in KINDS})
    #: The last add/subtract amount per kind.
    diff_value: dict = field(default_factory=lambda: {kind: 1 for kind in KINDS})

    @property
    def include_subordinates(self) -> bool:
        return _setting("includeSubordinates", True)

    @include_subordinates.setter
    def include_subordinates(self, on: bool) -> None:
        _store_setting("includeSubordinates", on)

    @property
    def go_to_next(self) -> bool:
        return go_to_next()

    @go_to_next.setter
    def go_to_next(self, on: bool) -> None:
        set_go_to_next(on)

    def on_hand_mode(self, kind: str) -> bool:
        """Whether the row form sets the on-hand value at the current time rather than the
        assigned count."""
        return _setting(f"{kind}OnHandMode", False)

    def set_on_hand_mode(self, kind: str, on: bool) -> None:
        _store_setting(f"{kind}OnHandMode", on)

    def diff_mode(self, kind: str) -> bool:
        """Whether the on-hand value is added to rather than set."""
        return _setting(f"{kind}DiffMode", False)

    def set_diff_mode(self, kind: str, on: bool) -> None:
        _store_setting(f"{kind}DiffMode", on)

    def add_open(self, kind: str) -> bool:
        return self.supplies_add_open if kind == "supplies" else _setting(f"{kind}AddForm", False)

    def set_add_open(self, kind: str, on: bool) -> None:
        if kind == "supplies":
            self.supplies_add_open = on
        else:
            _store_setting(f"{kind}AddForm", on)

    def set_edit_mode(self, on: bool) -> None:
        """Edits go to the selected units only, so edit mode switches "Include
        subordinates" off while it lasts."""
        if on == self.edit_mode:
            return
        self.edit_mode = on
        if on:
            self.include_before_edit = self.include_subordinates
            self.include_subordinates = False
        else:
            if self.include_before_edit is not None:
                self.include_subordinates = self.include_before_edit
            for grid in self.grids.values():
                grid.leave_edit_mode()

    def form_open(self) -> bool:
        kind = KINDS[self.tab]
        return self.add_open(kind) or bool(self.grids[kind].edited)


def shown_unit_ids(store: ScenarioStore, unit_ids: list[str], include_subordinates: bool) -> list[str]:
    """The units whose items the rows sum: the given ones, and with
    ``include_subordinates`` every unit below them."""
    shown: dict[str, None] = {}
    for unit_id in unit_ids:
        if include_subordinates:
            shown.update((unit["id"], None) for unit in store.walk_sub_units(unit_id, include_parent=True))
        elif unit_id in store.state.unit_map:
            shown[unit_id] = None
    return list(shown)


def toe_rows(store: ScenarioStore, unit_ids: list[str], kind: str) -> list[dict]:
    """ORBAT Mapper's aggregated rows: ``id``, ``name``, ``description``, ``count``,
    ``onHand`` and ``percent``, and for supplies ``supplyClass`` and ``uom`` (the unit of
    measure's code, else its name)."""
    state = store.state
    totals: dict[str, list[int]] = {}
    for unit_id in unit_ids:
        unit = state.unit_map[unit_id]
        items = (unit.get("_state") or {}).get(kind)
        if items is None:
            items = unit.get(kind) or []
        for item in items:
            count = item.get("count") or 0
            on_hand = item.get("onHand")
            total = totals.setdefault(item["id"], [0, 0])
            total[0] += count
            total[1] += count if on_hand is None else on_hand
    catalog = getattr(state, CATALOGS[kind])
    rows = []
    for item_id, (count, on_hand) in totals.items():
        entry = catalog.get(item_id) or {}
        row = {
            "id": item_id,
            "name": entry.get("name") or item_id,
            "description": entry.get("description") or "",
            "count": count,
            "onHand": on_hand,
            # asPercent, except that nothing assigned shows nothing rather than Infinity%.
            "percent": math.floor(on_hand / count * 100) if count else None,
        }
        if kind == "supplies":
            row["supplyClass"] = (state.supply_class_map.get(entry.get("supplyClass") or "") or {}).get("name") or ""
            uom = state.supply_uom_map.get(entry.get("uom") or "") or {}
            row["uom"] = uom.get("code") or uom.get("name") or ""
        rows.append(row)
    return rows


class ToeTab(QWidget):
    """The TO&E/S tab of ``unit``, or of every selected unit when there are several.
    ``rebuild`` rebuilds the details page, which recreates this tab."""

    def __init__(
        self,
        session: ScenarioSession,
        unit: dict,
        view: ToeView,
        rebuild: Callable[[], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.session = session
        self.view = view
        self.rebuild = rebuild
        store = session.store
        selected = list(session.selected_unit_ids)
        self.multi = len(selected) > 1
        self.unit_ids = selected if self.multi else [unit["id"]]
        self.locked = store.is_unit_locked(unit["id"])
        self.colors = PanelColors(self.palette())

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 12, 0, 0)
        layout.setSpacing(12)
        tabs = QTabBar()
        tabs.setObjectName("ToeTabs")
        tabs.setExpanding(True)
        tabs.setDocumentMode(True)
        for label in TAB_LABELS:
            tabs.addTab(label)
        tabs.setCurrentIndex(view.tab)
        tabs.currentChanged.connect(self._tab_changed)
        layout.addWidget(tabs)

        kind = KINDS[view.tab]
        shown = shown_unit_ids(store, self.unit_ids, view.include_subordinates)
        rows = {each: toe_rows(store, shown, each) for each in KINDS}
        view.grids[kind].keep(rows[kind])
        layout.addLayout(self._header(kind))
        if view.add_open(kind):
            layout.addWidget(self._add_form(kind, rows[kind]))
        if rows[kind]:
            layout.addWidget(
                ToeGrid(
                    SUPPLY_COLUMNS if kind == "supplies" else ITEM_COLUMNS,
                    rows[kind],
                    view.grids[kind],
                    editing=view.edit_mode,
                    locked=self.locked,
                    rebuild=rebuild,
                    row_form=lambda row, following: self._row_form(kind, row, following),
                    ticks_changed=lambda: self._show_ticked(kind),
                    double_clicked=lambda item_id: self._double_clicked(kind, item_id),
                    name="ToeTable",
                    store=UNIT_TABLE_STORES[kind],
                )
            )
        # As in ORBAT Mapper this goes by equipment and personnel on every sub-tab.
        if not rows["equipment"] and not rows["personnel"]:
            message = QLabel(
                "No data about equipment or personnel available."
                if view.include_subordinates
                else "This unit does not have any equipment or personnel."
            )
            message.setWordWrap(True)
            message.setFont(font(self.font(), 16))
            layout.addWidget(message)
        layout.addStretch(1)

    # -- the header row --------------------------------------------------------------

    def _header(self, kind: str) -> QHBoxLayout:
        """ToeGridHeader: "Include subordinates", or "Delete (N)" while rows are ticked;
        then the Edit toggle and Add."""
        row = QHBoxLayout()
        self._delete = QPushButton()
        self._delete.setObjectName("ToeDelete")
        self._delete.clicked.connect(lambda: self._delete_ticked(kind))
        row.addWidget(self._delete)
        self._include = QCheckBox("Include subordinates")
        self._include.setObjectName("ToeIncludeSubordinates")
        self._include.setChecked(self.view.include_subordinates)
        self._include.setEnabled(not self.view.edit_mode)
        self._include.toggled.connect(self._include_toggled)
        row.addWidget(self._include)
        row.addStretch(1)
        edit = QPushButton("Done editing" if self.view.edit_mode else "Edit")
        edit.setObjectName("ToeEdit")
        edit.setCheckable(True)
        edit.setChecked(self.view.edit_mode)
        edit.setEnabled(not self.locked)
        edit.toggled.connect(self._edit_toggled)
        row.addWidget(edit)
        add = QPushButton("Hide form" if self.view.add_open(kind) else "Add")
        add.setObjectName("ToeAdd")
        add.setEnabled(not self.locked)
        add.clicked.connect(lambda: self._toggle_add(kind))
        row.addWidget(add)
        self._show_ticked(kind)
        return row

    def _show_ticked(self, kind: str) -> None:
        count = len(self.view.grids[kind].ticked)
        self._delete.setText(f"Delete ({count})")
        self._delete.setVisible(bool(count))
        self._include.setVisible(not count)

    def _tab_changed(self, index: int) -> None:
        self.view.tab = index
        self.rebuild()

    def _include_toggled(self, on: bool) -> None:
        self.view.include_subordinates = on
        self.rebuild()

    def _edit_toggled(self, on: bool) -> None:
        self.view.set_edit_mode(on)
        self.rebuild()

    def _toggle_add(self, kind: str) -> None:
        self.view.set_add_open(kind, not self.view.add_open(kind))
        self.rebuild()

    # -- adding and deleting -----------------------------------------------------------

    def _add_form(self, kind: str, rows: list[dict]) -> QFrame:
        """AddUnitToeItemForm and AddUnitSupplyForm: an item from the scenario's catalogue
        that the unit lacks yet (any item with several units selected), and its count."""
        catalog = getattr(self.session.store.state, CATALOGS[kind])
        used = set() if self.multi else {row["id"] for row in rows}
        choices = sorted(
            ((entry.get("name") or item_id, item_id) for item_id, entry in catalog.items() if item_id not in used),
            key=lambda choice: choice[0].casefold(),
        )
        form = QFrame()
        form.setObjectName("ToeAddForm")
        layout = QVBoxLayout(form)
        layout.setContentsMargins(0, 0, 0, 0)
        heading = QLabel("Add unit supply" if kind == "supplies" else "Add item")
        heading.setFont(font(self.font(), 14, QFont.Weight.DemiBold))
        layout.addWidget(heading)
        footer = QHBoxLayout()
        footer.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.setObjectName("ToeAddCancel")
        cancel.clicked.connect(lambda: self._toggle_add(kind))
        footer.addWidget(cancel)
        submit = QPushButton("Add")
        submit.setObjectName("ToeAddSubmit")
        submit.setStyleSheet(primary_button_style(self.palette()))
        footer.addWidget(submit)
        if choices:
            grid = QGridLayout()
            grid.setHorizontalSpacing(24)
            grid.addWidget(QLabel(CATEGORY_LABELS[kind]), 0, 0)
            grid.addWidget(QLabel("Initial value"), 0, 1)
            category = QComboBox()
            category.setObjectName("ToeAddCategory")
            for name, item_id in choices:
                category.addItem(name, item_id)
            grid.addWidget(category, 1, 0)
            count = NumberField(1, 0)
            count.setObjectName("ToeAddCount")
            grid.addWidget(count, 1, 1)
            grid.setColumnStretch(0, 1)
            grid.setColumnStretch(1, 1)
            layout.addLayout(grid)
            submit.clicked.connect(lambda: self._add(kind, category.currentData(), count.value()))
            count.lineEdit().returnPressed.connect(submit.click)
        else:
            empty = QLabel("No more supplies to add" if kind == "supplies" else "No items to add")
            empty.setStyleSheet(f"color: {self.colors.muted_text.name()};")
            layout.addWidget(empty)
            submit.setEnabled(False)
        layout.addLayout(footer)
        QShortcut(
            QKeySequence(Qt.Key.Key_Escape),
            form,
            lambda: self._toggle_add(kind),
            context=Qt.ShortcutContext.WidgetWithChildrenShortcut,
        )
        return form

    def _targets(self) -> list[str]:
        store = self.session.store
        return [unit_id for unit_id in self.unit_ids if not store.is_unit_locked(unit_id)]

    def _add(self, kind: str, item_id: str, count: float) -> None:
        store = self.session.store
        with store.transaction(f"Add unit {kind}"):
            for unit_id in self._targets():
                store.update_unit_resource(kind, unit_id, item_id, whole(count))

    def _delete_ticked(self, kind: str) -> None:
        """Remove the ticked items from the selected units, and the timed entries that
        then refer to nothing."""
        store = self.session.store
        grid = self.view.grids[kind]
        ticked = list(grid.ticked)
        grid.ticked.clear()
        with store.transaction(f"Delete unit {kind}"):
            for unit_id in self._targets():
                for item_id in ticked:
                    store.update_unit_resource(kind, unit_id, item_id, -1)
        self.rebuild()

    # -- the row form ------------------------------------------------------------------

    def _double_clicked(self, kind: str, item_id: str) -> None:
        """A double-click opens the row's form, in edit mode, unless the unit is locked."""
        if self.locked:
            return
        self.view.set_edit_mode(True)
        self.view.grids[kind].edited = item_id
        self.rebuild()

    def _leave_edit_mode(self) -> None:
        self.view.set_edit_mode(False)
        self.rebuild()

    def _set_go_to_next(self, on: bool) -> None:
        self.view.go_to_next = on

    def _badge(self, text: str) -> QLabel:
        badge = QLabel(text)
        badge.setFont(font(self.font(), 12, QFont.Weight.Medium))
        badge.setStyleSheet(
            f"background: {self.colors.band.name()}; color: {self.colors.muted_text.name()};"
            f" border: 1px solid {self.colors.border.name()}; border-radius: 6px; padding: 1px 6px;"
        )
        return badge

    def _row_form(self, kind: str, row: dict, following: str | None) -> QFrame:
        """ModifyUnitToeItemForm and ModifyUnitSupplyForm: the item's assigned count, or its
        on-hand value at the current time, set or added to. Saving moves on to the
        ``following`` row while "Go to next on save" is on."""
        view = self.view
        on_hand_mode, diff_mode = view.on_hand_mode(kind), view.diff_mode(kind)
        form = QFrame()
        form.setObjectName("ToeRowForm")
        form.setAutoFillBackground(True)
        layout = QVBoxLayout(form)
        layout.setContentsMargins(8, 12, 8, 12)
        layout.setSpacing(12)
        title_row = QHBoxLayout()
        title = QLabel(row["name"])
        title.setFont(font(self.font(), 14, QFont.Weight.DemiBold))
        title_row.addWidget(title)
        for text in (row.get("supplyClass"), row.get("uom")):
            if text:
                title_row.addWidget(self._badge(text))
        title_row.addStretch(1)
        layout.addLayout(title_row)
        now = self.session.format_time(self.session.store.state.current_time)
        at_time = QCheckBox(f"Edit {'supplies' if kind == 'supplies' else 'item'} at {now}")
        at_time.setObjectName("ToeRowOnHandMode")
        at_time.setChecked(on_hand_mode)
        layout.addWidget(at_time)

        grid = QGridLayout()
        grid.setHorizontalSpacing(24)
        grid.setVerticalSpacing(4)
        count = NumberField(row["count"], 0)
        count.setObjectName("ToeRowCount")
        count.setEnabled(not on_hand_mode)
        on_hand = NumberField(row["onHand"], 0)
        on_hand.setObjectName("ToeRowOnHand")
        on_hand.setEnabled(on_hand_mode and not diff_mode)
        for column, (label, box) in enumerate((("Initial value", count), ("Available / On hand", on_hand))):
            grid.addWidget(QLabel(label), 0, column)
            grid.addWidget(box, 1, column)
        amount = None
        if on_hand_mode:
            add_subtract = QCheckBox("Add/subtract mode")
            add_subtract.setObjectName("ToeRowDiffMode")
            add_subtract.setChecked(diff_mode)
            grid.addWidget(add_subtract, 2, 0)
            if diff_mode:
                amount = NumberField(view.diff_value[kind], -999_999_999)
                amount.setObjectName("ToeRowDiff")
                grid.addWidget(QLabel("Add/subtract"), 2, 1)
                grid.addWidget(amount, 3, 1)

            def switch_diff(on: bool) -> None:
                view.set_diff_mode(kind, on)
                self.rebuild()

            add_subtract.toggled.connect(switch_diff)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)

        footer = QHBoxLayout()
        next_on_save = QCheckBox("Go to next on save")
        next_on_save.setObjectName("ToeRowGoToNext")
        next_on_save.setChecked(view.go_to_next)
        next_on_save.toggled.connect(self._set_go_to_next)
        footer.addWidget(next_on_save)
        footer.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.setObjectName("ToeRowCancel")
        cancel.setFlat(True)
        cancel.clicked.connect(self._leave_edit_mode)
        footer.addWidget(cancel)
        save = QPushButton("Save")
        save.setObjectName("ToeRowSave")
        save.setStyleSheet(primary_button_style(self.palette()))
        footer.addWidget(save)
        layout.addLayout(footer)

        def submit() -> None:
            if not on_hand_mode:
                self._save_count(kind, row["id"], count.value(), following)
            elif amount is not None:
                view.diff_value[kind] = whole(amount.value())
                self._save_on_hand(kind, row["id"], "diff", amount.value(), following)
            else:
                self._save_on_hand(kind, row["id"], "update", on_hand.value(), following)

        def switch_on_hand(on: bool) -> None:
            view.set_on_hand_mode(kind, on)
            self.rebuild()

        save.clicked.connect(submit)
        at_time.toggled.connect(switch_on_hand)
        for box in (count, on_hand, amount):
            if box is not None:
                box.lineEdit().returnPressed.connect(submit)
        shortcut_context = Qt.ShortcutContext.WidgetWithChildrenShortcut
        QShortcut(QKeySequence("Ctrl+Return"), form, submit, context=shortcut_context)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), form, self._leave_edit_mode, context=shortcut_context)
        focus = amount if amount is not None else on_hand if on_hand_mode else count
        focus_later = QTimer(form)
        focus_later.setSingleShot(True)
        focus_later.timeout.connect(focus.setFocus)
        focus_later.timeout.connect(focus.selectAll)
        focus_later.start(0)
        return form

    def _move_on(self, kind: str, following: str | None) -> None:
        """The following row's form next, while "Go to next on save" is on."""
        self.view.grids[kind].edited = following if self.view.go_to_next else None

    def _save_count(self, kind: str, item_id: str, count: float, following: str | None) -> None:
        """The assigned count on every selected unit, as ORBAT Mapper writes it: units
        without the item get it."""
        store = self.session.store
        self._move_on(kind, following)
        with store.transaction(f"Update unit {kind}"):
            for unit_id in self._targets():
                store.update_unit_resource(kind, unit_id, item_id, whole(count))
        self.rebuild()

    def _save_on_hand(self, kind: str, item_id: str, block: str, value: float, following: str | None) -> None:
        """An entry at the current time that sets (``update``) or changes (``diff``) the
        on-hand value, on every selected unit that holds the item."""
        store = self.session.store
        self._move_on(kind, following)
        with store.transaction(f"Update unit {kind} on hand"):
            for unit_id in self._targets():
                if any(item.get("id") == item_id for item in store.state.unit_map[unit_id].get(kind) or []):
                    entry = {"t": store.state.current_time, block: {kind: [{"id": item_id, "onHand": whole(value)}]}}
                    store.add_unit_state_entry(unit_id, entry, merge=True)
        self.rebuild()
