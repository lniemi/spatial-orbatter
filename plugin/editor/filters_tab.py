"""ORBAT Mapper's Select tab (ScenarioFiltersTabPanel.vue, FilterTree.vue): "Select by
category", by what the units are at the current time.

Up to nine sections, each a tree of what the scenario's units have in common with a
count: side (and groups), main unit icon (symbol set, entity, entity type), command
level, unit status, map visibility, standard identity, symbol status, headquarters, task
force or dummy, symbol modifiers; a section that could only pick every unit is left out.
In Add mode a row's click selects every unit counted under it, or drops them when some
are selected; in Narrow mode it keeps only the selected units that are in it. The minus
excludes a row's units from every later click, the cross lets them back. The footer acts
on the selection: zoom to it, hide or show it on the map, clear it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qgis.core import QgsApplication
from qgis.PyQt.QtCore import QPointF, QRectF, QSize, Qt, QTimer, pyqtSignal
from qgis.PyQt.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap
from qgis.PyQt.QtWidgets import (
    QButtonGroup,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from plugin.editor import glyphs, symbols
from plugin.editor.style import PanelColors, font
from plugin.scenario import unit_filters

if TYPE_CHECKING:
    from plugin.editor.session import ScenarioSession

KEY_ROLE = Qt.ItemDataRole.UserRole + 1
ROW_HEIGHT = 32
OPEN_AT_START = {"icon"}
#: (mode, button text, tooltip, the help line under the heading).
MODES = (
    (
        "add",
        "Add",
        "Clicking a category adds its units to the selection",
        "Click a category to add or remove its units.",
    ),
    (
        "narrow",
        "Narrow",
        "Clicking a category keeps only the selected units in it",
        "Click a category to keep only its selected units.",
    ),
)


def _minus_circle(color: QColor, ratio: float, size: int = 18) -> QIcon:
    """mdi's minus-circle-outline, the web app's exclude control."""
    pixmap = QPixmap(int(size * ratio), int(size * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(color, 1.6)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    painter.drawEllipse(2, 2, size - 4, size - 4)
    painter.drawLine(int(size * 0.32), size // 2, int(size * 0.68), size // 2)
    painter.end()
    return QIcon(pixmap)


def _badge_style(colors: PanelColors, share: str) -> str:
    """The web app's Badge, a count in a small rounded box: outlined when none of the
    row's units are selected, banded when some are, filled when all are."""
    background = {"none": "transparent", "some": colors.band.name(), "all": colors.text.name()}[share]
    color = colors.base.name() if share == "all" else colors.text.name()
    return (
        f"QLabel {{ border: 1px solid {colors.border.name()}; border-radius: 8px; padding: 0 6px;"
        f" background: {background}; color: {color}; }}"
    )


def _picture(kind: str, color: QColor, ratio: float, size: int = 16) -> QPixmap:
    """A Map visibility row's picture: a map marker (one, several, struck out, starred)
    or an eye, plain or struck out."""
    pixmap = QPixmap(int(size * ratio), int(size * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(color, 1.4)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    if kind.startswith("eye"):
        glyphs.eye(painter, QRectF(0, 0, size, size), color, crossed=kind == "eye-off")
    else:

        def marker(x: float, top: float, width: float) -> None:
            # A pin: a round head tapering to its point.
            radius = width / 2
            path = QPainterPath()
            path.moveTo(x, top + width * 1.6)
            path.lineTo(x - radius * 0.9, top + radius * 1.4)
            path.arcTo(QRectF(x - radius, top, width, width), 205, -230)
            path.closeSubpath()
            painter.drawPath(path)

        if kind == "markers":
            marker(size * 0.36, 2.5, size * 0.42)
            marker(size * 0.66, 1.0, size * 0.42)
        else:
            marker(size / 2, 1.5, size * 0.56)
            if kind == "marker-off":
                painter.drawLine(QPointF(2, 2), QPointF(size - 2, size - 2))
            elif kind == "marker-star":
                painter.setBrush(color)
                painter.drawEllipse(QPointF(size / 2, 1.5 + size * 0.28), 1.6, 1.6)
            else:
                painter.drawEllipse(QPointF(size / 2, 1.5 + size * 0.28), 1.4, 1.4)
    painter.end()
    return pixmap


def _swatch(color: str | None, colors: PanelColors, ratio: float, size: int = 12) -> QPixmap:
    """A unit status's dot: its colour inside a thin ring, or the ring alone."""
    pixmap = QPixmap(int(size * ratio), int(size * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(colors.muted_text, 1))
    if color and QColor(color).isValid():
        painter.setBrush(QColor(color))
    painter.drawEllipse(QRectF(0.5, 0.5, size - 1, size - 1))
    painter.end()
    return pixmap


def _units(count: int) -> str:
    return f"{count} {'unit' if count == 1 else 'units'}"


class _Row(QWidget):
    """One line of a filter tree: picture, label, then the count (with the selected
    share before it) and the exclude control."""

    clicked = pyqtSignal(str)
    excludeRequested = pyqtSignal(str)
    includeRequested = pyqtSignal(str)

    def __init__(self, item: dict, look: tuple, colors: PanelColors, ratio: float) -> None:
        super().__init__()
        self.key = item["key"]
        self.colors = colors
        self.ratio = ratio
        self.look: tuple | None = None
        self.setObjectName(f"FilterRow:{self.key}")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 2, 8, 2)
        layout.setSpacing(6)
        symbol = QLabel()
        symbol.setFixedWidth(28)
        symbol.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if item.get("sidc"):
            pixmap = symbols.symbol_pixmap(item["sidc"], {"size": 16, "monoColor": colors.text.name()}, ratio)
        elif item.get("picture"):
            pixmap = _picture(item["picture"], colors.muted_text, ratio)
        else:
            pixmap = _swatch(item.get("color"), colors, ratio)
        if pixmap is not None:
            symbol.setPixmap(pixmap)
        layout.addWidget(symbol)
        label = QLabel(item["label"])
        label.setFont(font(self.font(), 14))
        layout.addWidget(label)
        layout.addStretch(1)
        self.badge = QLabel()
        self.badge.setFont(font(self.badge.font(), 11, QFont.Weight.Medium))
        layout.addWidget(self.badge)
        # A slot of fixed width, so the counts line up where the control is absent.
        self.control = QToolButton()
        self.control.setAutoRaise(True)
        self.control.setIconSize(QSize(18, 18))
        self.control.setFixedSize(22, 22)
        self.control.clicked.connect(self._control_clicked)
        layout.addWidget(self.control)
        self.set_look(look)

    def set_look(self, look: tuple) -> None:
        """The parts that follow the selection, the mode and the exclusions, changed in
        place: a click repaints a few rows instead of building every row again."""
        if look == self.look:
            return
        before, self.look = self.look, look
        count, selected, excluded, dimmed, can_exclude, tip = look
        self.setToolTip(tip)
        share = "none" if not selected else "all" if selected >= count else "some"
        self.badge.setText(f"{selected}/{count}" if selected else str(count))
        if before is None or share != self._share:
            self._share = share
            self.badge.setStyleSheet(_badge_style(self.colors, share))
        slot = "include" if excluded else "exclude" if can_exclude else ""
        if before is None or slot != self._slot:
            self._slot = slot
            control = self.control
            control.setEnabled(bool(slot))
            if slot == "include":
                control.setObjectName(f"FilterInclude:{self.key}")
                control.setIcon(QgsApplication.getThemeIcon("/mIconClose.svg"))
                control.setToolTip("Clear exclude")
            elif slot == "exclude":
                control.setObjectName(f"FilterExclude:{self.key}")
                control.setIcon(_minus_circle(self.colors.muted_text, self.ratio))
                control.setToolTip("Exclude")
            else:
                control.setObjectName("")
                control.setIcon(QIcon())
                control.setToolTip("")
        if before is None or dimmed != before[3]:
            if dimmed:
                effect = QGraphicsOpacityEffect(self)
                effect.setOpacity(0.5)
                self.setGraphicsEffect(effect)
            else:
                self.setGraphicsEffect(None)

    def _control_clicked(self) -> None:
        if self._slot == "include":
            self.includeRequested.emit(self.key)
        elif self._slot == "exclude":
            self.excludeRequested.emit(self.key)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.key)
        super().mousePressEvent(event)


class FilterTree(QTreeWidget):
    rowClicked = pyqtSignal(str)
    excludeRequested = pyqtSignal(str)
    includeRequested = pyqtSignal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setHeaderHidden(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setIndentation(16)
        self.setSelectionMode(QTreeWidget.SelectionMode.NoSelection)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizeAdjustPolicy(QTreeWidget.SizeAdjustPolicy.AdjustToContents)
        self.expanded_keys: set[str] = set()
        self.itemExpanded.connect(lambda item: self.expanded_keys.add(item.data(0, KEY_ROLE)))
        self.itemCollapsed.connect(lambda item: self.expanded_keys.discard(item.data(0, KEY_ROLE)))
        self.itemExpanded.connect(lambda _item: self.updateGeometry())
        self.itemCollapsed.connect(lambda _item: self.updateGeometry())
        # The tree the rows were built for, and the rows by key.
        self._shown: list | None = None
        self._rows: dict[str, _Row] = {}

    def fill(self, tree: list[dict], look, colors: PanelColors, ratio: float) -> None:
        """The rows of ``tree``; ``look(row)`` is what a row shows besides its label. The
        rows are built again only when the tree itself changed: a selection of thousands
        of units changes counts, and building 400 row widgets takes a quarter of a
        second."""

        def described(entries: list[dict]) -> list:
            return [
                (e["key"], e["label"], e.get("sidc") or e.get("picture") or e.get("color"), described(e["children"]))
                for e in entries
            ]

        shown = described(tree)
        if shown == self._shown:

            def update(entries: list[dict]) -> None:
                for entry in entries:
                    self._rows[entry["key"]].set_look(look(entry))
                    update(entry["children"])

            update(tree)
            return
        self._shown = shown
        self._rows = {}
        self.clear()

        def add(parent: QTreeWidgetItem | None, entry: dict) -> None:
            item = QTreeWidgetItem()
            item.setData(0, KEY_ROLE, entry["key"])
            item.setSizeHint(0, QSize(0, ROW_HEIGHT))
            if parent is None:
                self.addTopLevelItem(item)
            else:
                parent.addChild(item)
            row = self._rows[entry["key"]] = _Row(entry, look(entry), colors, ratio)
            row.clicked.connect(self.rowClicked)
            row.excludeRequested.connect(self.excludeRequested)
            row.includeRequested.connect(self.includeRequested)
            self.setItemWidget(item, 0, row)
            for child in entry["children"]:
                add(item, child)
            item.setExpanded(entry["key"] in self.expanded_keys)

        for entry in tree:
            add(None, entry)
        self.updateGeometry()

    def empty(self) -> None:
        self._shown = None
        self._rows = {}
        self.clear()

    def sizeHint(self) -> QSize:
        # The rows as tall as their widgets make them, which can be over ROW_HEIGHT.
        height = 0
        item = self.topLevelItem(0)
        while item is not None:
            height += max(ROW_HEIGHT, self.visualItemRect(item).height())
            item = self.itemBelow(item)
        return QSize(super().sizeHint().width(), height + 4)

    def minimumSizeHint(self) -> QSize:
        # Its rows, all of them: with every section open the panel scrolls rather than
        # squeezing each tree to two rows.
        return QSize(0, self.sizeHint().height())

    def expand_or_collapse_all(self) -> None:
        """expandAllIcons: everything opened, or everything closed when it all is."""
        openable = [
            each
            for each in self.findItems("*", Qt.MatchFlag.MatchWildcard | Qt.MatchFlag.MatchRecursive)
            if each.childCount()
        ]
        if openable and all(each.isExpanded() for each in openable):
            self.collapseAll()
        else:
            self.expandAll()
        self.updateGeometry()


class _Section(QWidget):
    """NewAccordionPanel: a heading that opens and closes its tree."""

    toggled = pyqtSignal(bool)

    def __init__(self, label: str, tree: FilterTree, colors: PanelColors, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.tree = tree
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.header = QWidget()
        self.header.setCursor(Qt.CursorShape.PointingHandCursor)
        self.header.setStyleSheet(f"border-bottom: 1px solid {colors.border.name()};")
        head = QHBoxLayout(self.header)
        head.setContentsMargins(0, 12, 0, 12)
        title = QLabel(label)
        title.setFont(font(self.font(), 14, QFont.Weight.Medium))
        head.addWidget(title)
        head.addStretch(1)
        self.extra = QToolButton()
        self.extra.setAutoRaise(True)
        self.extra.hide()
        head.addWidget(self.extra)
        self.toggle = QLabel()
        self.toggle.setFont(font(self.font(), 16))
        head.addWidget(self.toggle)
        layout.addWidget(self.header)
        layout.addWidget(tree)
        self.header.mousePressEvent = lambda _event: self.set_open(not self.tree.isVisible())
        self.set_open(False)

    def set_open(self, on: bool) -> None:
        self.tree.setVisible(on)
        self.toggle.setText("−" if on else "+")
        self.toggled.emit(on)

    @property
    def is_open(self) -> bool:
        return not self.tree.isHidden()


class FiltersTab(QWidget):
    #: The footer's Zoom to: the selected units' ids.
    zoomRequested = pyqtSignal(list)

    def __init__(self, session: ScenarioSession, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self.colors = PanelColors(self.palette())
        self.excluded: set[str] = set()
        self.mode = "add"
        self._categories: unit_filters.Categories | None = None
        self._sorted_for: tuple | None = None
        self._selected_stats: dict[str, int] = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        header = QWidget()
        head = QHBoxLayout(header)
        head.setContentsMargins(16, 8, 16, 4)
        title = QLabel("Select by category")
        title.setFont(font(self.font(), 16, QFont.Weight.DemiBold))
        head.addWidget(title)
        head.addStretch(1)
        self.fold_button = QToolButton()
        self.fold_button.setObjectName("FiltersFoldAll")
        self.fold_button.setAutoRaise(True)
        self.fold_button.clicked.connect(self._fold_all)
        head.addWidget(self.fold_button)
        layout.addWidget(header)

        self.help = QLabel()
        self.help.setWordWrap(True)
        self.help.setContentsMargins(16, 0, 16, 6)
        self.help.setFont(font(self.font(), 12))
        self.help.setStyleSheet(f"color: {self.colors.muted_text.name()};")
        layout.addWidget(self.help)

        controls = QWidget()
        bar = QHBoxLayout(controls)
        bar.setContentsMargins(16, 0, 16, 6)
        bar.setSpacing(4)
        self.mode_buttons: dict[str, QToolButton] = {}
        modes = QButtonGroup(self)
        for mode, text, tip, _help in MODES:
            button = QToolButton()
            button.setObjectName(f"SelectMode:{mode}")
            button.setText(text)
            button.setToolTip(tip)
            button.setCheckable(True)
            modes.addButton(button)
            button.setChecked(mode == self.mode)
            # A segmented control: the mode in force stands out.
            button.setStyleSheet(
                f"QToolButton {{ border: 1px solid {self.colors.border.name()}; border-radius: 4px; padding: 3px 10px; }}"
                f" QToolButton:checked {{ background: {self.colors.text.name()}; color: {self.colors.base.name()}; }}"
            )
            button.clicked.connect(lambda _checked=False, m=mode: self._set_mode(m))
            bar.addWidget(button)
            self.mode_buttons[mode] = button
        bar.addStretch(1)
        self.invert_button = QPushButton("Invert")
        self.invert_button.setObjectName("SelectInvert")
        self.invert_button.setToolTip("Select all units that are not selected, skipping excluded categories")
        self.invert_button.clicked.connect(self._invert_selection)
        bar.addWidget(self.invert_button)
        self.clear_button = QPushButton("Clear")
        self.clear_button.setObjectName("SelectClear")
        self.clear_button.setToolTip("Clear the selection")
        self.clear_button.clicked.connect(lambda: session.select_units([]))
        bar.addWidget(self.clear_button)
        layout.addWidget(controls)

        # Exclusions change what a click adds, so they are said above the list.
        self.excluded_row = QWidget()
        note = QHBoxLayout(self.excluded_row)
        note.setContentsMargins(16, 0, 16, 6)
        note.setSpacing(6)
        self.excluded_note = QLabel()
        self.excluded_note.setFont(font(self.font(), 12))
        note.addWidget(self.excluded_note)
        clear_excluded = QPushButton("Clear")
        clear_excluded.setObjectName("SelectClearExcluded")
        clear_excluded.setFlat(True)
        clear_excluded.setToolTip("Stop excluding categories")
        clear_excluded.clicked.connect(self._clear_excluded)
        note.addWidget(clear_excluded)
        note.addStretch(1)
        layout.addWidget(self.excluded_row)

        self.show_hidden_row = QWidget()
        hidden_bar = QHBoxLayout(self.show_hidden_row)
        hidden_bar.setContentsMargins(16, 0, 16, 6)
        self.show_hidden_button = QPushButton()
        self.show_hidden_button.setObjectName("SelectShowAllHidden")
        self.show_hidden_button.setToolTip("Show every hidden unit on the map")
        self.show_hidden_button.clicked.connect(self._show_all_hidden)
        hidden_bar.addWidget(self.show_hidden_button)
        hidden_bar.addStretch(1)
        layout.addWidget(self.show_hidden_row)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        rows = QVBoxLayout(body)
        rows.setContentsMargins(16, 0, 16, 16)
        rows.setSpacing(0)
        self.empty_note = QLabel("No categories to select from.")
        self.empty_note.setFont(font(self.font(), 14))
        self.empty_note.setStyleSheet(f"color: {self.colors.muted_text.name()};")
        self.empty_note.setContentsMargins(0, 16, 0, 16)
        rows.addWidget(self.empty_note)
        self.sections: dict[str, _Section] = {}
        for name, label in unit_filters.SECTIONS:
            tree = FilterTree()
            tree.setObjectName(f"FilterTree:{name}")
            tree.rowClicked.connect(self._toggle)
            tree.excludeRequested.connect(self._exclude)
            tree.includeRequested.connect(self._include)
            section = _Section(label, tree, self.colors)
            section.set_open(name in OPEN_AT_START)
            # A closed section's rows wait until it opens.
            section.toggled.connect(lambda on: on and self.rebuild())
            if name == "icon":
                section.extra.setIcon(QgsApplication.getThemeIcon("/mActionExpandTree.svg"))
                section.extra.setToolTip("Expand or collapse every icon group")
                section.extra.clicked.connect(tree.expand_or_collapse_all)
                section.extra.show()
            self.sections[name] = section
            rows.addWidget(section)
        rows.addStretch(1)
        scroll.setWidget(body)
        layout.addWidget(scroll, 1)

        # What to do with the selection, shown while there is one.
        self.footer = QWidget()
        foot = QHBoxLayout(self.footer)
        foot.setContentsMargins(16, 6, 16, 6)
        foot.setSpacing(6)
        self.selected_note = QLabel()
        foot.addWidget(self.selected_note, 1)
        self.footer_buttons: dict[str, QPushButton] = {}
        for name, text, tip, handler in (
            ("zoom", "Zoom to", "Zoom the map to the selected units", self._zoom_to_selected),
            ("hide", "Hide", "Hide the selected units on the map", lambda: self._set_hidden(True)),
            ("show", "Show", "Show the selected units on the map", lambda: self._set_hidden(False)),
            ("clear", "×", "Clear the selection", lambda: session.select_units([])),
        ):
            button = QPushButton(text)
            button.setObjectName(f"SelectFooter:{name}")
            button.setToolTip(tip)
            if name == "clear":
                button.setFlat(True)
                button.setFixedWidth(28)
            button.clicked.connect(lambda _checked=False, run=handler: run())
            foot.addWidget(button)
            self.footer_buttons[name] = button
        layout.addWidget(self.footer)

        # The counts follow the clock (where a unit is, what it is now) a few times a second.
        self._time_rebuild = QTimer(self)
        self._time_rebuild.setSingleShot(True)
        self._time_rebuild.setInterval(250)
        self._time_rebuild.timeout.connect(lambda: session.refresh_between_renders(self.rebuild))
        session.scenarioReplaced.connect(self._reset)
        session.changed.connect(lambda _changes: self.rebuild())
        session.selectionChanged.connect(self.rebuild)
        session.timeChanged.connect(lambda _t: self._time_rebuild.isActive() or self._time_rebuild.start())
        self._sync_header()

    def _reset(self) -> None:
        self.excluded.clear()
        # Not by the store's address alone: a new store can be given the old one's.
        self._categories = None
        self._sorted_for = None
        for section in self.sections.values():
            section.tree.expanded_keys.clear()
        self.rebuild()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.rebuild()

    @property
    def narrowing(self) -> bool:
        """Narrow mode with a selection; with nothing selected a click starts from the
        category itself, as in Add."""
        return self.mode == "narrow" and bool(self.session.selected_unit_ids)

    def rebuild(self) -> None:
        store = self.session.store
        if not self.isVisible():
            return
        if store is None:
            self._categories = None
            for section in self.sections.values():
                section.tree.empty()
                section.hide()
            self.empty_note.show()
            self._sync_header()
            return
        standard = store.state.info.get("symbologyStandard") or "2525d"
        # Sorting every unit is the cost here (60 ms at 5,000 units); a click that only
        # changes the selection, the mode or the exclusions sorts nothing again.
        sorted_for = (id(store), store.revision, store.state.current_time, standard)
        if self._categories is None or sorted_for != self._sorted_for:
            self._categories = unit_filters.Categories(store.state, standard)
            self._sorted_for = sorted_for
        categories = self._categories
        stats = categories.stats
        selected_ids = self.session.selected_unit_ids
        selected = self._selected_stats = categories.counts(selected_ids)
        addable = categories.addable(self.excluded)
        narrowing, total = self.narrowing, len(selected_ids)

        def look(row: dict) -> tuple:
            """A row's count, selected share, whether it is excluded, dimmed (a click
            cannot change anything) and can be excluded, and what a click will do."""
            key, label = row["key"], row["label"]
            count, picked, excluded = stats.get(key, 0), selected.get(key, 0), key in self.excluded
            dimmed = not count or excluded or (narrowing and not picked)
            if not count:
                tip = f"{label}: no units"
            elif narrowing:
                if not picked:
                    tip = f"{label}: no selected units, so clicking keeps the selection"
                elif picked == total:
                    tip = f"{label}: every selected unit is already in this category"
                else:
                    tip = f"{label}: click to keep only the {_units(picked)} selected in this category"
            elif picked:
                tip = f"{label}: click to remove {_units(picked)} from the selection"
            elif excluded:
                tip = f"{label}: excluded, so clicking selects nothing"
            elif not addable.get(key):
                tip = f"{label}: every unit is in an excluded category"
            else:
                skipped = count - addable[key]
                tip = f"{label}: click to add {_units(addable[key])} to the selection"
                tip += f" ({skipped} excluded)" if skipped else ""
            return (count, picked, excluded, dimmed, not narrowing and bool(count) and not picked, tip)

        ratio = self.devicePixelRatioF()
        any_section = False
        for name, section in self.sections.items():
            useful = categories.useful(name)
            section.setVisible(useful)
            if useful:
                any_section = True
                if section.is_open:
                    section.tree.fill(categories.trees[name], look, self.colors, ratio)
        self.empty_note.setVisible(not any_section)
        self._sync_header()

    def _sync_header(self) -> None:
        any_open = any(section.is_open for section in self.sections.values())
        self.fold_button.setIcon(
            QgsApplication.getThemeIcon("/mActionCollapseTree.svg" if any_open else "/mActionExpandTree.svg")
        )
        self.fold_button.setToolTip("Collapse all sections" if any_open else "Expand all sections")
        mode_help = next(text for mode, _label, _tip, text in MODES if mode == self.mode)
        self.help.setText(f"{mode_help} Uses the current scenario time.")
        excluded = len(self.excluded)
        self.excluded_note.setText(f"{excluded} {'category' if excluded == 1 else 'categories'} excluded ·")
        self.excluded_row.setVisible(bool(excluded))
        store = self.session.store
        units = store.state.unit_map if store is not None else {}
        selected_ids = self.session.selected_unit_ids
        selected = len(selected_ids)
        hidden = sum(1 for unit in units.values() if unit.get("isHidden"))
        picked_hidden = sum(1 for unit_id in selected_ids if (units.get(unit_id) or {}).get("isHidden"))
        self.show_hidden_button.setText(f"Show all hidden  {hidden}")
        self.show_hidden_row.setVisible(hidden > 0)
        self.invert_button.setEnabled(bool(units))
        self.clear_button.setEnabled(selected > 0)
        self.footer.setVisible(selected > 0)
        self.selected_note.setText(f"{selected} selected" + (f"\n{picked_hidden} hidden" if picked_hidden else ""))
        can_zoom = any(((units.get(unit_id) or {}).get("_state") or {}).get("location") for unit_id in selected_ids)
        self.footer_buttons["zoom"].setEnabled(can_zoom)
        self.footer_buttons["zoom"].setToolTip(
            "Zoom the map to the selected units" if can_zoom else "No selected unit has a location at the current time"
        )
        self.footer_buttons["hide"].setVisible(selected > picked_hidden)
        self.footer_buttons["show"].setVisible(picked_hidden > 0)

    def _set_mode(self, mode: str) -> None:
        self.mode = mode
        self.rebuild()

    def _zoom_to_selected(self) -> None:
        self.zoomRequested.emit(list(self.session.selected_unit_ids))

    def _invert_selection(self) -> None:
        if self._categories is not None:
            self.session.select_units(self._categories.inverted(self.session.selected_unit_ids, self.excluded))

    def _set_hidden(self, hidden: bool) -> None:
        if self.session.store is not None:
            self.session.store.set_units_hidden(list(self.session.selected_unit_ids), hidden)

    def _show_all_hidden(self) -> None:
        store = self.session.store
        if store is not None:
            store.set_units_hidden([uid for uid, unit in store.state.unit_map.items() if unit.get("isHidden")], False)

    def _fold_all(self) -> None:
        open_all = not any(section.is_open for section in self.sections.values())
        for section in self.sections.values():
            section.set_open(open_all)
        self._sync_header()

    # -- selecting ------------------------------------------------------------------

    def _toggle(self, key: str) -> None:
        """onSelect: in Add mode the row's units selected, or dropped when some of them
        are; narrowing, only the selected units in the row kept. Narrowing to a row with
        no selected units would clear the selection, so it does nothing."""
        categories = self._categories
        if categories is None:
            return
        selected_ids = self.session.selected_unit_ids
        picked = self._selected_stats.get(key)
        if self.narrowing:
            if picked:
                self.session.select_units(categories.narrowed(key, selected_ids))
        elif picked:
            self.session.select_units(categories.without(key, selected_ids))
        else:
            self.session.select_units(list(dict.fromkeys([*selected_ids, *categories.to_add(key, self.excluded)])))

    def _exclude(self, key: str) -> None:
        self.excluded.add(key)
        self.rebuild()

    def _include(self, key: str) -> None:
        self.excluded.discard(key)
        self.rebuild()

    def _clear_excluded(self) -> None:
        self.excluded.clear()
        self.rebuild()
