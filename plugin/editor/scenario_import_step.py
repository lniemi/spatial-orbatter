"""The Import data dialog's step for another ORBAT Mapper scenario: ImportOrbatMapperStep
with ScenarioImportContribution. A side or group of the file is merged into the open
scenario after a preview of every change; its equipment, personnel, statuses, supply
categories, custom symbols or overlay layers are copied across as they are."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from qgis.core import Qgis
from qgis.PyQt.QtCore import QSize, Qt, pyqtSignal
from qgis.PyQt.QtGui import QFont, QIcon, QPalette
from qgis.PyQt.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QStackedWidget,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qgis.utils import iface

from plugin.editor import symbols
from plugin.editor.style import PanelColors, font
from plugin.scenario import codec, scenario_import
from plugin.scenario.exports import REINFORCED_MARKS
from plugin.timeline.projection import parse_time

if TYPE_CHECKING:
    from plugin.editor.session import ScenarioSession

#: The import types (sources).
SOURCES = (
    ("side", "Side"),
    ("group", "Group"),
    ("equipment", "Equipment"),
    ("personnel", "Personnel"),
    ("statuses", "Statuses"),
    ("supplyCategories", "Supply"),
    ("customSymbols", "Symbols"),
    ("layers", "Layers"),
)
ACTIONS = (
    ("update", "Update included units"),
    ("replace", "Replace entire side/group"),
    ("copy", "Import as a separate copy"),
)
CONTENTS = (
    ("units-and-state", "Units with state"),
    ("units-only", "Units only (preserve existing history)"),
    ("state-only", "State only (existing units)"),
)
STATES = (
    ("replace", "Replace state history"),
    ("add_new", "Append states after latest existing timestamp"),
)
LAYER_ACTIONS = (("copy", "Import as a separate copy"), ("replace", "Replace existing layer"))
EFFECT_LABELS = {
    "added": "Added",
    "changed": "Updated",
    "removed": "Removed",
    "unchanged": "Already matches",
    "preserved": "Not included; kept unchanged",
}
#: Each table's columns and their widths (the web app's column sizes).
TABLE_COLUMNS = {
    "equipment": (("Name", 400), ("Description", 150)),
    "personnel": (("Name", 400), ("Description", 150)),
    "statuses": (("Name", 400), ("Description", 150)),
    "supplyCategories": (("Name", 200), ("Class", 150), ("Unit", 80), ("Description", 100)),
    "customSymbols": (("Name", 400), ("Icon", 100), ("Id", 150), ("Exists?", 90)),
    "layers": (("Name", 400), ("Type", 180), ("Items", 90)),
}
REPLACEMENT_NOTE = (
    "Replacement preview: incoming properties and all contents replace the existing layer, including lock "
    "state and history. Missing items are removed. Undo reverts the whole import in one step."
)


def _walk(units, visit) -> None:
    for unit in units or []:
        visit(unit)
        _walk(unit.get("subUnits"), visit)


def _json(value) -> str:
    return "Absent" if value is None else json.dumps(value, indent=2, ensure_ascii=False)


class _TypeCard(QFrame):
    """An import type as the web app's radio cards show it: the radio, then the label,
    outlined on the alternate base once chosen. A click anywhere chooses it."""

    def __init__(self, label: str, colors: PanelColors) -> None:
        super().__init__()
        self.setObjectName("TypeCard")
        self.colors = colors
        self.radio = QRadioButton()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(12)
        layout.addWidget(self.radio)
        text = QLabel(label)
        text.setFont(font(self.font(), 14, QFont.Weight.Medium))
        layout.addWidget(text, 1)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.radio.toggled.connect(self._restyle)
        self._restyle(False)

    def mousePressEvent(self, event) -> None:
        self.radio.setChecked(True)

    def _restyle(self, chosen: bool) -> None:
        border = (self.colors.text if chosen else self.colors.border).name()
        ground = self.palette().color(QPalette.ColorRole.AlternateBase if chosen else QPalette.ColorRole.Base).name()
        self.setStyleSheet(f"#TypeCard {{ border: 1px solid {border}; border-radius: 6px; background: {ground}; }}")


class ScenarioImportStep(QWidget):
    #: The file was opened as the scenario instead; the dialog closes.
    opened = pyqtSignal()

    def __init__(self, session: ScenarioSession, data: dict, colors: PanelColors, action: QPushButton) -> None:
        super().__init__()
        self.session = session
        self.data = data
        self.colors = colors
        self.action = action
        self.imported = codec.state_from_scenario(data)
        self.mode = "side"
        self.scope_id = ""
        self.selected_ids: list[str] = []
        self.layer_actions: dict[str, str] = {}
        self._master: dict | None = None
        self._master_revision: int | None = None
        self._comparison: dict | None = None
        self._comparison_key: tuple | None = None
        self._rows: dict[str, tuple[QTreeWidgetItem, dict, bool]] = {}
        self._table_rows: list[tuple[QTreeWidgetItem, dict]] = []
        self._checkable = False
        self._updating = False
        body = QHBoxLayout(self)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(24)
        body.addWidget(self._sidebar())
        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.VLine)
        divider.setStyleSheet(f"color: {colors.border.name()};")
        body.addWidget(divider)
        self.pages = QStackedWidget()
        self.pages.addWidget(self._units_page())
        self.pages.addWidget(self._table_page())
        body.addWidget(self.pages, 1)
        self.types.button(0).setChecked(True)

    # -- building ------------------------------------------------------------------------

    def _heading(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setFont(font(self.font(), 14, QFont.Weight.Medium))
        return label

    def _muted(self, text: str, size: int = 0) -> QLabel:
        label = QLabel(text)
        label.setWordWrap(True)
        label.setStyleSheet(f"color: {self.colors.muted_text.name()};")
        if size:
            label.setFont(font(self.font(), size))
        return label

    def _field(self, title: str, widget: QWidget, note: str = "") -> QWidget:
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(self._heading(title))
        layout.addWidget(widget)
        if note:
            layout.addWidget(self._muted(note))
        return box

    def _combo(self, name: str, choices: tuple) -> QComboBox:
        combo = QComboBox()
        combo.setObjectName(name)
        for value, label in choices:
            combo.addItem(label, value)
        combo.currentIndexChanged.connect(self._options_changed)
        return combo

    def _alert(self, name: str) -> tuple[QFrame, QLabel, QLabel]:
        """The web app's destructive Alert: a title and text in red inside a red outline."""
        frame = QFrame()
        frame.setObjectName(name)
        red = self.colors.recording.name()
        frame.setStyleSheet(
            f"#{name} {{ border: 1px solid {red}; border-radius: 6px; }} #{name} QLabel {{ color: {red}; border: none; }}"
        )
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(4)
        title = self._heading("")
        text = QLabel()
        text.setWordWrap(True)
        layout.addWidget(title)
        layout.addWidget(text)
        frame.hide()
        return frame, title, text

    def _source_card(self) -> QFrame:
        """The file's name and description, its size, and a way to open it instead."""
        card = QFrame()
        card.setObjectName("ScenarioCard")
        card.setStyleSheet(
            f"#ScenarioCard {{ border: 1px solid {self.colors.border.name()}; border-radius: 8px;"
            f" background: {self.colors.base.name()}; }}"
        )
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 12)
        layout.setSpacing(6)
        name = QLabel(str(self.data.get("name") or ""))
        name.setFont(font(self.font(), 14, QFont.Weight.DemiBold))
        name.setWordWrap(True)
        layout.addWidget(name)
        if self.data.get("description"):
            layout.addWidget(self._muted(str(self.data["description"]), 12))
        layout.addSpacing(8)
        row = QHBoxLayout()
        layers = sum(1 for layer in self.data.get("layerStack") or [] if layer.get("kind") == "overlay")
        row.addWidget(self._muted(f"{len(self.imported.unit_map)} units · {layers} layers", 12), 1)
        open_button = QPushButton("Open as new scenario")
        open_button.setObjectName("ImportOpenAsNew")
        open_button.setFlat(True)
        open_button.setCursor(Qt.CursorShape.PointingHandCursor)
        open_button.setFont(font(self.font(), 12, QFont.Weight.Medium))
        open_button.clicked.connect(self._open_as_new)
        row.addWidget(open_button)
        layout.addLayout(row)
        return card

    def _sidebar(self) -> QScrollArea:
        column = QWidget()
        layout = QVBoxLayout(column)
        layout.setContentsMargins(0, 0, 12, 0)
        layout.setSpacing(8)
        layout.addWidget(self._source_card())
        layout.addSpacing(16)
        layout.addWidget(self._heading("Import type"))
        layout.addWidget(self._muted("Select the type of data to import."))
        grid = QGridLayout()
        grid.setSpacing(8)
        self.types = QButtonGroup(self)
        for index, (value, label) in enumerate(SOURCES):
            card = _TypeCard(label, self.colors)
            card.radio.setObjectName(f"ImportType:{value}")
            card.radio.toggled.connect(lambda on, value=value: on and self._set_mode(value))
            self.types.addButton(card.radio, index)
            grid.addWidget(card, index // 2, index % 2)
        layout.addLayout(grid)
        layout.addSpacing(16)
        self.unit_options = QWidget()
        options = QVBoxLayout(self.unit_options)
        options.setContentsMargins(0, 0, 0, 0)
        options.setSpacing(16)
        self.action_combo = self._combo("ImportAction", ACTIONS)
        self.content_combo = self._combo("ImportContent", CONTENTS)
        self.states_combo = self._combo("ImportStates", STATES)
        self.target_side = QComboBox()
        self.target_side.setObjectName("ImportTargetSide")
        state = self.session.store.state
        for side_id in state.sides:
            self.target_side.addItem(state.side_map[side_id].get("name") or "", side_id)
        self.target_side.currentIndexChanged.connect(self._options_changed)
        options.addWidget(self._field("Action", self.action_combo))
        options.addWidget(self._field("Content to import", self.content_combo))
        self.states_field = self._field("State history", self.states_combo)
        options.addWidget(self.states_field)
        self.target_field = self._field("Target side for new group", self.target_side)
        options.addWidget(self.target_field)
        layout.addWidget(self.unit_options)
        self.layer_options = QWidget()
        self.layer_options_layout = QVBoxLayout(self.layer_options)
        self.layer_options_layout.setContentsMargins(0, 0, 0, 0)
        self.layer_options_layout.setSpacing(16)
        layout.addWidget(self.layer_options)
        layout.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidget(column)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFixedWidth(340)
        return scroll

    def _units_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.scope_label = self._heading("Side")
        layout.addWidget(self.scope_label)
        row = QHBoxLayout()
        self.scope = QComboBox()
        self.scope.setObjectName("ImportScope")
        self.scope.setMinimumWidth(380)
        self.scope.currentIndexChanged.connect(self._scope_changed)
        row.addWidget(self.scope)
        row.addSpacing(12)
        self.changed_only = QCheckBox("Show changed entries only")
        self.changed_only.setObjectName("ImportChangedOnly")
        self.changed_only.setToolTip("Includes added entries and parent rows for context. Selection is unchanged.")
        self.changed_only.toggled.connect(self.refresh)
        row.addWidget(self.changed_only)
        row.addStretch(1)
        layout.addLayout(row)
        self.no_scope = self._muted("Select a side or group from the file to import.")
        layout.addWidget(self.no_scope)
        self.select_all_units = QCheckBox("Select all")
        self.select_all_units.setObjectName("ImportSelectAllUnits")
        self.select_all_units.toggled.connect(self._select_all_units)
        layout.addWidget(self.select_all_units)
        self.unit_tree = QTreeWidget()
        self.unit_tree.setObjectName("ImportUnitTree")
        self.unit_tree.setHeaderLabels(["Name", "Changes", "Exists?", "Last state entry"])
        self.unit_tree.setIconSize(QSize(32, 26))
        # Changes takes what the other three leave, eliding with the text in its tooltip.
        header = self.unit_tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for column, width in ((0, 280), (2, 70), (3, 180)):
            self.unit_tree.setColumnWidth(column, width)
        self.unit_tree.itemChanged.connect(self._unit_checked)
        layout.addWidget(self.unit_tree, 1)
        self.summary = QLabel()
        self.summary.setObjectName("ImportSummary")
        self.summary.setWordWrap(True)
        self.summary.setFont(font(self.font(), 14))
        layout.addWidget(self.summary)
        self.preserved = self._muted("", 14)
        layout.addWidget(self.preserved)
        self.destination = QLabel()
        layout.addWidget(self.destination)
        self.replace_alert, self.replace_title, self.replace_text = self._alert("ImportReplaceAlert")
        layout.addWidget(self.replace_alert)
        self.error_alert, self.error_title, self.error_text = self._alert("ImportErrors")
        self.error_title.setText("Cannot import this selection")
        layout.addWidget(self.error_alert)
        self.review_toggle = QToolButton()
        self.review_toggle.setObjectName("ImportReviewToggle")
        self.review_toggle.setText("Review changes")
        self.review_toggle.setCheckable(True)
        self.review_toggle.setAutoRaise(True)
        self.review_toggle.setArrowType(Qt.ArrowType.RightArrow)
        self.review_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.review_toggle.setFont(font(self.font(), 14))
        # A disclosure triangle, not a button that stays pressed.
        self.review_toggle.setStyleSheet("QToolButton { border: none; background: transparent; }")
        self.review_toggle.toggled.connect(self._toggle_review)
        layout.addWidget(self.review_toggle)
        self.review = QTreeWidget()
        self.review.setObjectName("ImportReview")
        self.review.setHeaderHidden(True)
        self.review.setUniformRowHeights(False)
        self.review.setWordWrap(True)
        self.review.setMaximumHeight(260)
        self.review.hide()
        layout.addWidget(self.review)
        return page

    def _table_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.layer_preview_note = QLabel(REPLACEMENT_NOTE)
        self.layer_preview_note.setWordWrap(True)
        layout.addWidget(self.layer_preview_note)
        self.layer_preview = QTreeWidget()
        self.layer_preview.setObjectName("ImportLayerPreview")
        self.layer_preview.setHeaderHidden(True)
        self.layer_preview.setMaximumHeight(200)
        layout.addWidget(self.layer_preview)
        self.select_all = QCheckBox("Select all")
        self.select_all.setObjectName("ImportSelectAll")
        self.select_all.toggled.connect(self._select_all_rows)
        layout.addWidget(self.select_all)
        self.table = QTreeWidget()
        self.table.setObjectName("ImportDataTable")
        self.table.setRootIsDecorated(False)
        self.table.setIconSize(QSize(32, 32))
        # The web app's grid rows are 40 px tall.
        self.table.setStyleSheet("QTreeView::item { padding: 6px 0; }")
        self.table.itemChanged.connect(self._row_checked)
        layout.addWidget(self.table, 1)
        return page

    # -- choosing ------------------------------------------------------------------------

    def _set_mode(self, mode: str) -> None:
        self.mode = mode
        units = mode in ("side", "group")
        self.unit_options.setVisible(units)
        self.pages.setCurrentIndex(0 if units else 1)
        if units:
            self._fill_scopes()
        else:
            self._fill_table()
        self._refresh_layer_options()
        self.refresh()

    def _fill_scopes(self) -> None:
        side_mode = self.mode == "side"
        self.scope_label.setText("Side" if side_mode else "Group")
        previous = self.scope_id
        self.scope.blockSignals(True)
        self.scope.clear()
        for side in self.data.get("sides") or []:
            if side_mode:
                self.scope.addItem(side.get("name") or "", side.get("id"))
                continue
            for group in side.get("groups") or []:
                self.scope.addItem(f"{side.get('name')} / {group.get('name')}", group.get("id"))
        index = self.scope.findData(previous)
        self.scope.setCurrentIndex(index if index >= 0 else 0)
        self.scope.blockSignals(False)
        self._scope_changed()

    def _scope_changed(self) -> None:
        self.scope_id = self.scope.currentData() or ""
        self.selected_ids = self._scope_unit_ids()
        self._build_unit_tree()
        self.refresh()

    def _options(self) -> dict:
        return {
            "scopeId": self.scope_id,
            "action": self.action_combo.currentData(),
            "content": self.content_combo.currentData(),
            "states": self.states_combo.currentData(),
            "targetSideId": self.target_side.currentData(),
        }

    def _selectable(self) -> bool:
        options = self._options()
        return options["action"] != "replace" or options["content"] == "state-only"

    def _options_changed(self) -> None:
        if self.mode in ("side", "group") and self._selectable() != self._checkable:
            self._build_unit_tree()
        self.refresh()

    # -- the side or group -----------------------------------------------------------------

    def _source_side(self) -> dict | None:
        return next(
            (
                side
                for side in self.data.get("sides") or []
                if side.get("id") == self.scope_id
                or any(group.get("id") == self.scope_id for group in side.get("groups") or [])
            ),
            None,
        )

    def _scope_unit_ids(self) -> list[str]:
        return scenario_import.scope_unit_ids(self.data, self.scope_id)

    def _symbol_options(self) -> dict[str, dict]:
        """Each unit's symbol options as the web app's grid draws it: its side's and
        group's, then its own, with the reinforced mark."""
        result: dict[str, dict] = {}

        def collect(roots, inherited: dict) -> None:
            _walk(
                roots,
                lambda unit: result.__setitem__(
                    unit.get("id"),
                    {
                        **inherited,
                        **(unit.get("symbolOptions") or {}),
                        "reinforcedReduced": REINFORCED_MARKS.get(unit.get("reinforcedStatus") or "", ""),
                    },
                ),
            )

        for side in self.data.get("sides") or []:
            side_options = side.get("symbolOptions") or {}
            collect(side.get("subUnits"), side_options)
            for group in side.get("groups") or []:
                collect(group.get("subUnits"), {**side_options, **(group.get("symbolOptions") or {})})
        return result

    def _build_unit_tree(self) -> None:
        self._updating = True
        tree = self.unit_tree
        tree.clear()
        self._rows = {}
        self._checkable = self._selectable()
        side = self._source_side()
        if side is not None:
            if self.mode == "side":
                roots = [*(side.get("groups") or []), *(side.get("subUnits") or [])]
            else:
                group = next((g for g in side.get("groups") or [] if g.get("id") == self.scope_id), {})
                roots = list(group.get("subUnits") or [])
            options = self._symbol_options()
            ratio = self.devicePixelRatioF()
            selected = set(self.selected_ids)
            bold = QFont(self.font())
            bold.setWeight(QFont.Weight.DemiBold)

            def add(node: dict, under) -> None:
                is_unit = "sidc" in node
                item = QTreeWidgetItem(under, [str(node.get("name") or ""), "", "", ""])
                item.setData(0, Qt.ItemDataRole.UserRole, node.get("id"))
                if is_unit:
                    pixmap = symbols.symbol_pixmap(
                        node.get("sidc") or "",
                        {"size": symbols.ORBAT_ICON_SIZE, "outlineWidth": 8, **options.get(node.get("id"), {})},
                        ratio,
                    )
                    if pixmap is not None:
                        item.setIcon(0, QIcon(pixmap))
                else:
                    item.setFont(0, bold)
                if self._checkable:
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    checked = not is_unit or node.get("id") in selected
                    item.setCheckState(0, Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
                self._rows[node.get("id")] = (item, node, is_unit)
                for child in node.get("subUnits") or []:
                    add(child, item)

            for root in roots:
                add(root, tree)
        self.select_all_units.blockSignals(True)
        self.select_all_units.setChecked(set(self.selected_ids) >= set(self._scope_unit_ids()))
        self.select_all_units.blockSignals(False)
        self._updating = False

    def _unit_checked(self, item: QTreeWidgetItem, column: int) -> None:
        """A row ticked or cleared, and with it the rows below, as the web app's grid
        selects a row's sub rows."""
        if column != 0 or self._updating:
            return
        self._updating = True
        state = item.checkState(0)
        stack = [item.child(index) for index in range(item.childCount())]
        while stack:
            child = stack.pop()
            child.setCheckState(0, state)
            stack.extend(child.child(index) for index in range(child.childCount()))
        self._updating = False
        self._read_selection()

    def _select_all_units(self, on: bool) -> None:
        if not self._checkable:
            return
        self._updating = True
        for item, _node, _is_unit in self._rows.values():
            item.setCheckState(0, Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
        self._updating = False
        self._read_selection()

    def _read_selection(self) -> None:
        self.selected_ids = [
            entity_id
            for entity_id, (item, _node, is_unit) in self._rows.items()
            if is_unit and item.checkState(0) == Qt.CheckState.Checked
        ]
        self.refresh()

    def _master_scenario(self) -> dict:
        """The open scenario as a file, written again only when the store has changed."""
        store = self.session.store
        if self._master is None or self._master_revision != store.revision:
            self._master = store.to_scenario()
            self._master_revision = store.revision
            self._comparison_key = None
        return self._master

    def _plans(self) -> tuple[dict, dict]:
        """The plan with every unit included, which the changed-only filter compares
        with, and the plan for the ticked units, the same one when all are ticked."""
        master = self._master_scenario()
        options = self._options()
        every = self._scope_unit_ids()
        key = (self._master_revision, *options.values())
        if self._comparison_key != key:
            self._comparison = scenario_import.plan_scenario_import(
                master, self.data, {**options, "selectedIds": every}
            )
            self._comparison_key = key
        if set(self.selected_ids) == set(every):
            return self._comparison, self._comparison
        plan = scenario_import.plan_scenario_import(master, self.data, {**options, "selectedIds": self.selected_ids})
        return self._comparison, plan

    def _target_name(self) -> str:
        state = self.session.store.state
        target = state.side_map.get(self.scope_id) or state.side_group_map.get(self.scope_id)
        group = state.side_group_map.get(self.scope_id)
        owner = (state.side_map.get(group.get("_pid")) or {}).get("name") if group else None
        if target:
            return f"{owner + ' / ' if owner else ''}{target.get('name')}"
        side = self._source_side()
        if side:
            source_group = next((g for g in side.get("groups") or [] if g.get("id") == self.scope_id), None)
            return f"{side.get('name')} / {source_group.get('name')}" if source_group else str(side.get("name"))
        return f"New {'side' if self.mode == 'side' else 'group'}"

    def _row_changes(self, node: dict, is_unit: bool, plan: dict, changes: dict) -> str:
        """rowChanges: what happens to one row."""
        options = self._options()
        selected = not is_unit or node.get("id") in self.selected_ids
        if options["action"] == "copy" and options["content"] != "state-only":
            return "Added as a separate copy" if selected else "Not selected"
        change = changes.get(node.get("id"))
        if change and change[0]["effect"] == "unchanged":
            return "No changes"
        if change and change[0]["effect"] == "preserved":
            return "Not selected" if is_unit else "No changes"
        if change:
            return " ".join(change[1])
        if not selected and (options["action"] != "replace" or options["content"] == "state-only"):
            return "Not selected"
        if options["content"] == "state-only" and is_unit and node.get("id") not in self.session.store.state.unit_map:
            return "Skipped: unit does not exist"
        return "Not applied — see review" if plan["errors"] else "No changes"

    def _last_state(self, node: dict) -> str:
        times = [parse_time(entry.get("t")) for entry in node.get("state") or []]
        times = [t for t in times if t is not None]
        if "sidc" not in node or not times:
            return "—"
        return f"{self.session.format_time(max(times), 'short')} ({len(node['state'])})"

    def refresh(self) -> None:
        """The rows, summary, alerts and review for the current choices, and whether the
        Import button can be pressed."""
        if self.mode not in ("side", "group"):
            self._refresh_layer_preview()
            self.action.setEnabled(True)
            return
        options = self._options()
        store = self.session.store
        self.states_field.setVisible(options["content"] != "units-only")
        self.target_field.setVisible(
            (options["action"] == "copy" or self.scope_id not in store.state.side_group_map) and self.mode != "side"
        )
        has_scope = bool(self.scope_id)
        for widget in (self.unit_tree, self.changed_only, self.summary, self.review_toggle):
            widget.setVisible(has_scope)
        self.select_all_units.setVisible(has_scope and self._checkable)
        self.no_scope.setVisible(not has_scope)
        if not has_scope:
            for widget in (self.preserved, self.destination, self.replace_alert, self.error_alert, self.review):
                widget.hide()
            self.action.setEnabled(False)
            return
        comparison, plan = self._plans()
        state = store.state
        names = {change["id"]: change["name"] for change in plan["changes"]}

        def name_for_id(entity_id: str) -> str:
            known = (
                state.unit_map.get(entity_id) or state.side_group_map.get(entity_id) or state.side_map.get(entity_id)
            )
            return str(names.get(entity_id) or (known or {}).get("name") or entity_id)

        readable = [(change, scenario_import.describe_import_change(change, name_for_id)) for change in plan["changes"]]
        by_id = {change["id"]: (change, descriptions) for change, descriptions in readable}
        self._updating = True
        for item, node, is_unit in self._rows.values():
            text = self._row_changes(node, is_unit, plan, by_id)
            item.setText(1, text)
            item.setToolTip(1, text)
            exists = node.get("id") in state.unit_map or node.get("id") in state.side_group_map
            item.setText(2, "Yes" if exists else "No")
            item.setText(3, self._last_state(node))
        self._filter_rows(comparison, options)
        self._updating = False
        summary = scenario_import.summarize_import_plan(plan["changes"], options)
        self.summary.setText(f"{summary['action']} {self._target_name()}: {summary['sentence']}")
        preserved = summary["counts"]["preserved"]
        self.preserved.setText(
            f"{preserved} {'unit is' if preserved == 1 else 'units are'} not included and will be kept."
        )
        self.preserved.setVisible(bool(preserved))
        new_group = options["action"] == "copy" or self.scope_id not in state.side_group_map
        destination = (state.side_map.get(options["targetSideId"]) or {}).get("name")
        self.destination.setText(f"Destination: {destination or ''}")
        self.destination.setVisible(self.mode != "side" and new_group)
        replacing = options["action"] == "replace" and options["content"] != "state-only"
        self.replace_title.setText(f"Replace entire {'side' if self.mode == 'side' else 'group'}")
        self.replace_text.setText(
            f"Units and groups missing from the file will be removed. {summary['counts']['removed']} units will be removed."
        )
        self.replace_alert.setVisible(replacing)
        self.error_text.setText("\n".join(f"• {error}" for error in plan["errors"]))
        self.error_alert.setVisible(bool(plan["errors"]))
        self._fill_review(plan, readable, options)
        self.action.setEnabled(not plan["errors"] and plan["hasChanges"])

    def _filter_rows(self, comparison: dict, options: dict) -> None:
        """Show changed entries only: rows the file adds or changes, and the rows above
        them for context."""
        everything = not self.changed_only.isChecked() or (
            options["action"] == "copy" and options["content"] != "state-only"
        )
        changed = {change["id"] for change in comparison["changes"] if change["effect"] in ("added", "changed")}

        def visit(item: QTreeWidgetItem) -> bool:
            below = [visit(item.child(index)) for index in range(item.childCount())]
            shown = everything or any(below) or item.data(0, Qt.ItemDataRole.UserRole) in changed
            item.setHidden(not shown)
            return shown

        for index in range(self.unit_tree.topLevelItemCount()):
            visit(self.unit_tree.topLevelItem(index))

    def _toggle_review(self, on: bool) -> None:
        self.review_toggle.setArrowType(Qt.ArrowType.DownArrow if on else Qt.ArrowType.RightArrow)
        self.review.setVisible(on)

    def _fill_review(self, plan: dict, readable: list, options: dict) -> None:
        """Review changes: the definitions the import brings, what it ignores, each
        change with its before and after, what stays as it is, and how it works."""
        review = self.review
        review.clear()
        bold = font(self.font(), 13, QFont.Weight.Medium)
        for dependency in plan["dependencies"]:
            item = QTreeWidgetItem(review, [f"Added {dependency['kind']} definition: {dependency['name']}"])
            details = QTreeWidgetItem(item, ["Advanced details"])
            QTreeWidgetItem(details, [_json(dependency["definition"])])
        for message in plan["ignored"]:
            QTreeWidgetItem(review, [message])
        unchanged = []
        for change, descriptions in readable:
            if change["effect"] in ("unchanged", "preserved"):
                unchanged.append(change)
                continue
            item = QTreeWidgetItem(
                review, [f"{EFFECT_LABELS[change['effect']]} {change['kind']}: {change['name'] or ''}"]
            )
            item.setFont(0, bold)
            for description in descriptions:
                QTreeWidgetItem(item, [f"• {description}"])
            details = QTreeWidgetItem(item, ["Advanced details"])
            QTreeWidgetItem(details, [f"ID: {change['id']}"])
            QTreeWidgetItem(details, [f"Before\n{_json(change.get('before'))}"])
            QTreeWidgetItem(details, [f"After\n{_json(change.get('after'))}"])
            item.setExpanded(True)
        if unchanged:
            item = QTreeWidgetItem(review, [f"Left unchanged ({len(unchanged)} sides, groups and units)"])
            for change in unchanged:
                QTreeWidgetItem(item, [f"{change['name'] or ''} — {EFFECT_LABELS[change['effect']]} ({change['id']})"])
        if not plan["hasChanges"] and not plan["errors"]:
            QTreeWidgetItem(review, ["No content changes."])
        how = QTreeWidgetItem(review, ["How this import works"])
        if options["content"] == "state-only":
            QTreeWidgetItem(how, ["Only history of existing selected units changes. Missing units are skipped."])
        else:
            QTreeWidgetItem(
                how,
                [
                    "Included units and groups take the file's fields and hierarchy, including cleared fields. "
                    "Updates preserve units not included."
                ],
            )
        if options["content"] != "units-only" and options["states"] == "add_new":
            QTreeWidgetItem(how, ["Only states after each unit's latest existing timestamp are appended."])
        QTreeWidgetItem(how, ["Use Undo to revert the import in one step."])

    # -- catalogues, symbols and layers ------------------------------------------------------

    def _table_data(self) -> list[tuple[dict, list]]:
        """The rows of the current table: each entry with its cells."""
        mode = self.mode
        if mode in ("equipment", "personnel", "statuses"):
            entries = (self.data.get("settings") or {}).get("statuses") if mode == "statuses" else self.data.get(mode)
            return [(entry, [entry.get("name"), entry.get("description")]) for entry in entries or []]
        if mode == "supplyCategories":
            imported = self.imported

            def name(catalog: dict, entry_id) -> str | None:
                return (catalog.get(entry_id) or {}).get("name", entry_id) if entry_id else None

            return [
                (
                    category,
                    [
                        category.get("name"),
                        name(imported.supply_class_map, category.get("supplyClass")),
                        name(imported.supply_uom_map, category.get("uom")),
                        category.get("description"),
                    ],
                )
                for category in imported.supply_category_map.values()
            ]
        if mode == "customSymbols":
            existing = self.session.store.state.custom_symbol_map
            return [
                (symbol, [symbol.get("name"), None, symbol.get("id"), "Yes" if symbol.get("id") in existing else "No"])
                for symbol in self.imported.custom_symbol_map.values()
            ]
        return [
            (
                layer,
                [
                    layer.get("name"),
                    "Control measures" if layer.get("specialization") == "controlMeasure" else "Features",
                    str(len(layer.get("items") or [])),
                ],
            )
            for layer in self.data.get("layerStack") or []
            if layer.get("kind") == "overlay"
        ]

    def _fill_table(self) -> None:
        self._updating = True
        table = self.table
        table.clear()
        columns = TABLE_COLUMNS[self.mode]
        table.setHeaderLabels([title for title, _width in columns])
        for column, (_title, width) in enumerate(columns):
            table.setColumnWidth(column, width)
        ratio = self.devicePixelRatioF()
        self._table_rows = []
        for entry, cells in self._table_data():
            item = QTreeWidgetItem(table, ["" if cell is None else str(cell) for cell in cells])
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0, Qt.CheckState.Checked)
            if self.mode == "customSymbols" and entry.get("src"):
                item.setIcon(1, QIcon(symbols._picture_pixmap(entry["src"], 32, ratio)))
            self._table_rows.append((item, entry))
        self.select_all.blockSignals(True)
        self.select_all.setChecked(True)
        self.select_all.blockSignals(False)
        self._updating = False

    def _select_all_rows(self, on: bool) -> None:
        self._updating = True
        for item, _entry in self._table_rows:
            item.setCheckState(0, Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
        self._updating = False
        self._row_checked(None, 0)

    def _row_checked(self, _item, column: int) -> None:
        if column != 0 or self._updating or self.mode != "layers":
            return
        self._refresh_layer_options()
        self._refresh_layer_preview()

    def _checked_entries(self) -> list[dict]:
        return [entry for item, entry in self._table_rows if item.checkState(0) == Qt.CheckState.Checked]

    def _matching_layers(self) -> list[dict]:
        """The ticked layers the open scenario has an overlay layer with the same id for."""
        if self.mode != "layers":
            return []
        stack = self.session.store.state.layer_stack_map
        return [
            layer for layer in self._checked_entries() if (stack.get(layer.get("id")) or {}).get("kind") == "overlay"
        ]

    def _refresh_layer_options(self) -> None:
        """A copy or replace choice for each matching layer, in the sidebar."""
        layout = self.layer_options_layout
        while layout.count():
            widget = layout.takeAt(0).widget()
            if widget is not None:
                widget.deleteLater()
        matching = self._matching_layers()
        for layer in matching:
            layer_id = layer.get("id")
            self.layer_actions.setdefault(layer_id, "copy")
            combo = QComboBox()
            combo.setObjectName(f"ImportLayerAction:{layer_id}")
            for value, label in LAYER_ACTIONS:
                combo.addItem(label, value)
            combo.setCurrentIndex(combo.findData(self.layer_actions[layer_id]))
            combo.currentIndexChanged.connect(
                lambda _index, combo=combo, layer_id=layer_id: self._choose_layer_action(layer_id, combo.currentData())
            )
            layout.addWidget(self._field(str(layer.get("name") or ""), combo, "Matched by layer ID."))
        self.layer_options.setVisible(bool(matching))

    def _choose_layer_action(self, layer_id: str, value: str) -> None:
        self.layer_actions[layer_id] = value
        self._refresh_layer_preview()

    def _refresh_layer_preview(self) -> None:
        store = self.session.store
        previews = [
            preview
            for layer in self._matching_layers()
            if self.layer_actions.get(layer.get("id")) == "replace"
            for preview in [scenario_import.preview_overlay_replacement(self.imported, store.state, layer.get("id"))]
            if preview
        ]
        self.layer_preview_note.setVisible(bool(previews))
        self.layer_preview.setVisible(bool(previews))
        self.layer_preview.clear()
        for preview in previews:
            counts = ", ".join(f"{len(preview[kind])} {kind}" for kind in ("added", "changed", "removed", "unchanged"))
            item = QTreeWidgetItem(self.layer_preview, [f"{preview['name']} ({preview['layerId']}): {counts}"])
            for kind in ("added", "changed", "removed"):
                group = QTreeWidgetItem(item, [kind])
                for item_id in preview[kind]:
                    feature = (store.state if kind == "removed" else self.imported).layer_item_map.get(item_id) or {}
                    QTreeWidgetItem(group, [f"{feature['name']} ({item_id})" if feature.get("name") else item_id])

    # -- importing ---------------------------------------------------------------------------

    def run(self) -> bool:
        """The import for the chosen type, as one undo step; False when nothing can be
        imported, which keeps the dialog open."""
        store = self.session.store
        if self.mode in ("side", "group"):
            if not self.scope_id:
                return False
            _comparison, plan = self._plans()
            if plan["errors"] or not plan["hasChanges"]:
                return False
            scenario_import.apply_scenario_import(store, plan)
            message = "Imported scenario data. Use Undo to revert the import in one step."
        elif self.mode == "layers":
            chosen = self._checked_entries()
            replace = [
                layer.get("id")
                for layer in self._matching_layers()
                if self.layer_actions.get(layer.get("id")) == "replace"
            ]
            scenario_import.import_overlay_layers(store, self.imported, [layer.get("id") for layer in chosen], replace)
            message = (
                "Imported layers. Use Undo to revert the replacement." if replace else "Imported data from scenario"
            )
        elif self.mode == "supplyCategories":
            scenario_import.import_supply_categories(store, self.imported, self._checked_entries())
            message = "Imported data from scenario"
        else:
            scenario_import.import_catalog_entries(store, self.mode, self._checked_entries())
            message = "Imported data from scenario"
        iface.messageBar().pushMessage("spatial-orbatter", message, level=Qgis.Success, duration=3)
        return True

    def store_changed(self, _changes) -> None:
        """After an import with the dialog kept open: what exists now, and the plan anew."""
        if self.mode in ("side", "group"):
            self._build_unit_tree()
        elif self.mode == "customSymbols":
            existing = self.session.store.state.custom_symbol_map
            for item, entry in self._table_rows:
                item.setText(3, "Yes" if entry.get("id") in existing else "No")
        self._refresh_layer_options()
        self.refresh()

    def _open_as_new(self) -> None:
        if self.session.is_dirty:
            answer = QMessageBox.question(
                self,
                "ORBAT Mapper",
                "The open scenario has unsaved changes. Discard them?",
                QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            )
            if answer != QMessageBox.StandardButton.Discard:
                return
        self.session.open_scenario(self.data)
        self.opened.emit()
