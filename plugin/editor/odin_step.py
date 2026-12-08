"""The Import data dialog's step for ODIN's DRAGON exports: ImportOdinStep. The export's
units in their hierarchy under a parent unit, with their templates' subunits, equipment
and personnel when asked."""

from __future__ import annotations

from typing import TYPE_CHECKING

from qgis.PyQt.QtCore import QSize, Qt
from qgis.PyQt.QtGui import QFont, QIcon
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from plugin.editor import symbols
from plugin.editor.export_dialog import root_unit_combo
from plugin.editor.style import PanelColors, font
from plugin.scenario import odin_dragon, sheets

if TYPE_CHECKING:
    from plugin.editor.session import ScenarioSession

HELP = (
    'Import units exported from <a href="https://odin.tradoc.army.mil/DATEWORLD">https://odin.tradoc.army.mil/DATEWORLD</a>. '
    "Only the DRAGON Excel export format is currently supported."
)


class OdinImportStep(QWidget):
    def __init__(self, session: ScenarioSession, workbook: sheets.Workbook, colors: PanelColors) -> None:
        super().__init__()
        self.session = session
        self.workbook = workbook
        self.colors = colors
        body = QHBoxLayout(self)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(24)
        side = QVBoxLayout()
        side.setSpacing(12)
        note = QLabel(HELP)
        note.setWordWrap(True)
        note.setOpenExternalLinks(True)
        note.setStyleSheet(f"color: {colors.muted_text.name()};")
        side.addWidget(note)
        self.expand = QCheckBox("Expand unit templates")
        self.expand.setObjectName("ImportExpandTemplates")
        self.expand.setChecked(True)
        side.addWidget(self.expand)
        warning = QLabel("This will create a lot of units!")
        warning.setStyleSheet(f"color: {colors.muted_text.name()}; margin-left: 24px;")
        side.addWidget(warning)
        self.equipment = QCheckBox("Include equipment")
        self.equipment.setObjectName("ImportIncludeEquipment")
        self.equipment.setChecked(True)
        self.personnel = QCheckBox("Include personnel")
        self.personnel.setObjectName("ImportIncludePersonnel")
        self.personnel.setChecked(True)
        side.addWidget(self.equipment)
        side.addWidget(self.personnel)
        self.expand.toggled.connect(lambda on: (self.equipment.setVisible(on), self.personnel.setVisible(on)))
        heading = QLabel("Select parent unit")
        heading.setFont(font(self.font(), 13, QFont.Weight.Medium))
        side.addSpacing(8)
        side.addWidget(heading)
        self.parent = root_unit_combo(session, "ImportParentUnit")
        side.addWidget(self.parent)
        side.addStretch(1)
        left = QWidget()
        left.setLayout(side)
        left.setFixedWidth(340)
        body.addWidget(left)
        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.VLine)
        divider.setStyleSheet(f"color: {colors.border.name()};")
        body.addWidget(divider)
        main = QVBoxLayout()
        filter_row = QHBoxLayout()
        self.filter = QLineEdit()
        self.filter.setObjectName("ImportFilterRows")
        self.filter.setPlaceholderText("Filter rows")
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(self._filter)
        filter_row.addWidget(self.filter, 1)
        self.count = QLabel()
        self.count.setStyleSheet(f"color: {colors.muted_text.name()};")
        filter_row.addWidget(self.count)
        main.addLayout(filter_row)
        self.tree = QTreeWidget()
        self.tree.setObjectName("ImportUnitTree")
        self.tree.setHeaderLabels(["Unit", "Template"])
        self.tree.setIconSize(QSize(32, 26))
        self.tree.setColumnWidth(0, 450)
        main.addWidget(self.tree, 1)
        body.addLayout(main, 1)
        self._fill()

    def _fill(self) -> None:
        """The export's units as they come, templates not expanded (the web app's preview)."""
        roots = odin_dragon.parse(self.workbook, symbols.number_sidc, expand_templates=False)
        templates = odin_dragon.template_names(self.workbook)
        ratio = self.devicePixelRatioF()
        self.rows = 0

        def add(unit: dict, under) -> None:
            item = QTreeWidgetItem(under, [unit["name"], templates.get(unit["id"], "")])
            pixmap = symbols.symbol_pixmap(unit["sidc"], {"size": symbols.ORBAT_ICON_SIZE, "outlineWidth": 8}, ratio)
            if pixmap is not None:
                item.setIcon(0, QIcon(pixmap))
            self.rows += 1
            for child in unit.get("subUnits") or []:
                add(child, item)

        for root in roots:
            add(root, self.tree)
        self.tree.expandAll()
        self._filter("")

    def _filter(self, text: str) -> None:
        """The global filter: rows whose unit or template has the text, with the rows
        above them for context."""
        needle = text.strip().casefold()
        shown = 0

        def visit(item: QTreeWidgetItem) -> bool:
            nonlocal shown
            below = [visit(item.child(index)) for index in range(item.childCount())]
            match = not needle or needle in item.text(0).casefold() or needle in item.text(1).casefold()
            item.setHidden(not (match or any(below)))
            shown += match
            return match or any(below)

        for index in range(self.tree.topLevelItemCount()):
            visit(self.tree.topLevelItem(index))
        self.count.setText(f"({shown} / {self.rows})")

    def run(self) -> bool:
        roots = odin_dragon.parse(
            self.workbook,
            symbols.number_sidc,
            self.expand.isChecked(),
            self.equipment.isChecked(),
            self.personnel.isChecked(),
        )
        odin_dragon.import_units(self.session.store, roots, self.parent.currentData())
        return True
