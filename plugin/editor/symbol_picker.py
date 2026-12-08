"""ORBAT Mapper's symbol picker (SymbolPickerModal.vue): compose a unit symbol and see it.

The Select tab builds the SIDC from symbol set, status, headquarters/task force/dummy,
echelon or mobility, main icon and two modifiers, and picks a fill colour. The standard
identity is never chosen here: it stays the one the dialog opened with, because a unit
takes its identity from its side. Browse shows a set's icons and modifiers as a grid,
Custom symbol the scenario's own images, and Legacy convert translates letter SIDCs.

The lists are ORBAT Mapper's own tables (``plugin.scenario.symbology``), one per
standard, so symbol sets, icon names and modifiers read as they do there. As in ORBAT
Mapper, control measures (set 25) offer only their point symbols.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import TYPE_CHECKING

from qgis.core import QgsApplication, QgsNetworkAccessManager, QgsSettings
from qgis.PyQt.QtCore import QByteArray, QEvent, QPoint, QRect, QRectF, QSize, Qt, QTimer, QUrl, pyqtSignal
from qgis.PyQt.QtGui import QColor, QFont, QFontMetrics, QIcon, QImage, QKeySequence, QPainter, QPalette, QPixmap
from qgis.PyQt.QtNetwork import QNetworkRequest
from qgis.PyQt.QtSvg import QSvgRenderer
from qgis.PyQt.QtWidgets import (
    QAbstractButton,
    QActionGroup,
    QApplication,
    QColorDialog,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QScrollArea,
    QShortcut,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionComboBox,
    QStylePainter,
    QTabWidget,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from plugin.core.symbol_generator_core import get_symbol_generator_core
from plugin.editor import symbols
from plugin.editor.style import PanelColors, font, mix
from plugin.scenario import symbology
from plugin.scenario.sidc import CUSTOM_SYMBOL_PREFIX, SYMBOL_FILL_COLORS
from plugin.scenario.symbology import ECHELON_VALUES, HQTFD_VALUES, STATUS_VALUES

if TYPE_CHECKING:
    from plugin.editor.session import ScenarioSession

DEFAULT_PICKER_SIDC = "10031000001211000000"
EDITION_E_VERSIONS = ("13", "15")
STANDARD_NAMES = {"2525d": "MIL-STD-2525D", "2525e": "MIL-STD-2525E", "app6d": "APP-6D"}
MOBILITY_VALUES = (
    ("00", "Unspecified"),
    ("31", "Wheeled limited cross country"),
    ("32", "Wheeled cross country"),
    ("33", "Tracked"),
    ("34", "Wheeled and tracked combination"),
    ("35", "Towed"),
    ("36", "Railway"),
    ("37", "Pack animals"),
    ("41", "Over snow (prime mover)"),
    ("42", "Sled"),
    ("51", "Barge"),
    ("52", "Amphibious"),
)
REINFORCED_VALUES = (
    ("None", "Not Applicable"),
    ("Reinforced", "Reinforced"),
    ("Reduced", "Reduced"),
    ("ReinforcedReduced", "Reinforced and reduced"),
)
REINFORCED_MARKS = {"Reinforced": "(+)", "Reduced": "(-)", "ReinforcedReduced": "(±)"}
#: ``PopoverColorPicker``'s palette.
PALETTE = (
    ("Black", "Black"),
    ("Slate", "#64748b"),
    ("Purple", "#a855f7"),
    ("Blue", "#3b82f6"),
    ("Green", "#22c55e"),
    ("Yellow", "#eab308"),
    ("Pink", "#ec4899"),
    ("Rose", "#f43f5e"),
)
#: ORBAT Mapper's ``--color-army``, the highlight of a search hit.
ARMY = QColor("#4b5320")
BASE_SYMBOL_OPTIONS = {"outlineWidth": 8, "outlineColor": "rgba(255,255,255,0.80)"}
CUSTOM_SYMBOLS_HELP = "https://docs.orbat-mapper.app/guide/custom-symbols"


def is_edition_e(version: str) -> bool:
    return version in EDITION_E_VERSIONS


def build_sidc(
    version: str,
    sid: str,
    symbol_set: str = "10",
    status: str = "0",
    hqtfd: str = "0",
    emt: str = "00",
    main_icon: str = "000000",
    mod1: str = "00",
    mod2: str = "00",
) -> str:
    """``buildSidc``: 20 characters, or 30 in Edition E, where the modifiers' hundreds
    digits follow and the frame, reserved and nationality digits are reset."""
    head = f"{version}0{sid}{symbol_set}{status}{hqtfd}{emt}{main_icon}"
    if is_edition_e(version):
        mod1, mod2 = mod1.zfill(3)[-3:], mod2.zfill(3)[-3:]
        return f"{head}{mod1[1:]}{mod2[1:]}{mod1[0]}{mod2[0]}00000000"
    return f"{head}{mod1[-2:].zfill(2)}{mod2[-2:].zfill(2)}"


def set_preview_sidc(version: str, sid: str, symbol_set: str) -> str:
    """The symbol a symbol set is listed with: its bare frame, or a point for control measures."""
    return build_sidc(version, sid, symbol_set, main_icon="160205" if symbol_set == "25" else "000000")


def parse_sidc(sidc: str) -> dict:
    """The picker's fields of a numeric SIDC (ORBAT Mapper's ``Sidc``); in Edition E a
    modifier with a hundreds digit becomes its three-digit code."""
    values = {
        "version": sidc[0:2] or "10",
        "sid": sidc[3:4] or "0",
        "symbolSet": sidc[4:6] or "10",
        "status": sidc[6:7] or "0",
        "hqtfd": sidc[7:8] or "0",
        "emt": sidc[8:10] or "00",
        "mainIcon": sidc[10:16] or "000000",
        "mod1": sidc[16:18] or "00",
        "mod2": sidc[18:20] or "00",
    }
    if is_edition_e(values["version"]):
        for key, digit in (("mod1", sidc[20:21]), ("mod2", sidc[21:22])):
            if digit and digit != "0":
                values[key] = digit + values[key]
    return values


def picker_standard(version: str, scenario_standard: str) -> str:
    """``standardForSidcVersion``: Edition E codes use 2525E; others the scenario's
    standard, with 2525E read as 2525D."""
    if is_edition_e(version):
        return "2525e"
    return scenario_standard if scenario_standard in ("2525d", "app6d") else "2525d"


def amplifier_values(symbol_set: str) -> tuple:
    """Echelons for land units, mobility for equipment, leadership for dismounted
    individuals, towed arrays at sea; other sets have none."""
    if symbol_set == "10":
        return ECHELON_VALUES
    if symbol_set == "15":
        return MOBILITY_VALUES
    if symbol_set == "27":
        return (("00", "Unspecified"), ("71", "Leader"))
    if symbol_set in ("30", "35"):
        return (("00", "Unspecified"), ("61", "Short towed array"), ("62", "Long towed array"))
    return (("00", "Unspecified"),)


def icon_labels(entry: dict) -> tuple[str, str]:
    """(context, label) of a main icon: the label is the most specific of subtype, type
    and entity; the context names what it belongs to."""
    entity = entry.get("entity") or ""
    entity_type = entry.get("entityType") or ""
    subtype = entry.get("entitySubtype") or ""
    if subtype:
        return f"{entity} / {entity_type}", subtype
    if entity_type:
        return entity, entity_type
    return "", entity


def clean_options(options: dict) -> dict:
    """ORBAT Mapper's ``cleanObject``: empty strings and missing values dropped."""
    return {key: value for key, value in options.items() if value not in ("", None)}


def _paint_row(
    painter: QPainter,
    rect: QRect,
    pixmap: QPixmap | None,
    label: str,
    context: str,
    color: QColor,
    muted: QColor,
    base_font: QFont,
    bold: bool = False,
    box: int = 32,
) -> None:
    """One option of a symbol select: the symbol centred in a ``box`` px square, then the
    label, with its muted context line above when there is one."""
    painter.save()
    if pixmap is not None and not pixmap.isNull():
        ratio = pixmap.devicePixelRatio()
        width, height = pixmap.width() / ratio, pixmap.height() / ratio
        scale = min(1.0, box / width, (rect.height() - 4) / height)
        target = QRectF(
            rect.left() + (box - width * scale) / 2,
            rect.top() + (rect.height() - height * scale) / 2,
            width * scale,
            height * scale,
        )
        painter.drawPixmap(target, pixmap, QRectF(pixmap.rect()))
    text_rect = rect.adjusted(box + 12, 0, 0, 0)
    label_font = font(base_font, 14, QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
    if context:
        context_font = font(base_font, 12)
        top = rect.top() + (rect.height() - 34) // 2
        painter.setFont(context_font)
        painter.setPen(muted)
        elided = QFontMetrics(context_font).elidedText(context, Qt.TextElideMode.ElideRight, text_rect.width())
        painter.drawText(QRect(text_rect.left(), top, text_rect.width(), 16), Qt.AlignmentFlag.AlignVCenter, elided)
        text_rect = QRect(text_rect.left(), top + 16, text_rect.width(), 18)
    painter.setFont(label_font)
    painter.setPen(color)
    elided = QFontMetrics(label_font).elidedText(label, Qt.TextElideMode.ElideRight, text_rect.width())
    painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided)
    painter.restore()


class _SymbolRows(QStyledItemDelegate):
    """The open list of a :class:`SymbolSelect`; the chosen option is semibold."""

    def __init__(self, select: SymbolSelect) -> None:
        super().__init__(select)
        self.select = select

    def sizeHint(self, _option, _index) -> QSize:
        return QSize(160, 48 if self.select.two_line else 40)

    def paint(self, painter, option, index) -> None:
        colors = PanelColors(option.palette)
        chosen = index.row() == self.select.currentIndex()
        # ORBAT Mapper highlights in a light grey (``bg-accent``), not the selection colour.
        if option.state & QStyle.StateFlag.State_Selected:
            painter.fillRect(option.rect, mix(colors.base, colors.text, 0.06))
        _paint_row(
            painter,
            option.rect.adjusted(8, 0, -32, 0),
            self.select.item_pixmap(index.row()),
            index.data(Qt.ItemDataRole.DisplayRole) or "",
            index.data(SymbolSelect.ROLE_CONTEXT) or "",
            colors.text,
            colors.muted_text,
            option.font,
            bold=chosen,
        )
        if chosen:
            painter.save()
            painter.setPen(colors.text)
            painter.setFont(font(option.font, 14))
            painter.drawText(
                option.rect.adjusted(0, 0, -12, 0), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, "✓"
            )
            painter.restore()


class SymbolSelect(QComboBox):
    """ORBAT Mapper's ``SymbolCodeSelect``: every option shows its symbol at size 20 in a
    32 px box. With ``two_line`` (``SymbolCodeMultilineSelect``, the main icon) a muted
    context line sits above each label.

    Like ORBAT Mapper it can hold a value that none of its options has, for instance a
    main icon kept after the symbol set changed; it then shows nothing chosen.
    """

    #: The user chose an option.
    valueChanged = pyqtSignal()

    ROLE_SIDC = Qt.ItemDataRole.UserRole + 1
    ROLE_OPTIONS = Qt.ItemDataRole.UserRole + 2
    ROLE_CONTEXT = Qt.ItemDataRole.UserRole + 3

    def __init__(self, two_line: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.two_line = two_line
        #: Options every symbol in the list is drawn with, under each option's own.
        self.base_options: dict = {}
        self._orphan: str | None = None
        self.setItemDelegate(_SymbolRows(self))
        self.setFixedHeight(48 if two_line else 40)
        self.setMaxVisibleItems(10)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(12)
        self.activated.connect(self._chosen)

    def set_items(self, items: list[tuple]) -> None:
        """Replace the options, each ``(code, label, context, sidc, options)``, keeping the value."""
        value = self.value()
        self.blockSignals(True)
        self.clear()
        for code, label, context, sidc, options in items:
            self.addItem(label, code)
            row = self.count() - 1
            self.setItemData(row, sidc, self.ROLE_SIDC)
            self.setItemData(row, options or {}, self.ROLE_OPTIONS)
            self.setItemData(row, context, self.ROLE_CONTEXT)
        self.blockSignals(False)
        self.set_value(value)

    def value(self) -> str | None:
        return self.currentData() if self.currentIndex() >= 0 else self._orphan

    def set_value(self, code: str | None) -> None:
        index = self.findData(code) if code is not None else -1
        self.blockSignals(True)
        self.setCurrentIndex(index)
        self.blockSignals(False)
        self._orphan = None if index >= 0 else code
        self.update()

    def _chosen(self, _index: int) -> None:
        self._orphan = None
        self.valueChanged.emit()

    def item_pixmap(self, row: int) -> QPixmap | None:
        sidc = self.itemData(row, self.ROLE_SIDC)
        if not sidc:
            return None
        options = {**self.base_options, **(self.itemData(row, self.ROLE_OPTIONS) or {}), "size": 20}
        return symbols.symbol_pixmap(sidc, options, self.devicePixelRatioF())

    def paintEvent(self, _event) -> None:
        painter = QStylePainter(self)
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        option.currentText = ""
        option.currentIcon = QIcon()
        painter.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, option)
        row = self.currentIndex()
        if row < 0:
            return
        rect = self.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxEditField, self
        )
        colors = PanelColors(self.palette())
        _paint_row(
            painter,
            rect.adjusted(4, 0, 0, 0),
            self.item_pixmap(row),
            self.itemText(row),
            self.itemData(row, self.ROLE_CONTEXT) or "",
            colors.text,
            colors.muted_text,
            self.font(),
        )


def _notify(widget: QWidget, message: str) -> None:
    """ORBAT Mapper's toast, as a tooltip under the widget that caused it."""
    QToolTip.showText(widget.mapToGlobal(QPoint(0, widget.height())), message, widget)


def _menu_heading(menu: QMenu, text: str) -> None:
    label = QLabel(text)
    label.setFont(font(menu.font(), 12, QFont.Weight.DemiBold))
    label.setContentsMargins(10, 6, 10, 2)
    action = QWidgetAction(menu)
    action.setDefaultWidget(label)
    menu.addAction(action)


SIDC_PARTS = (
    (0, 2, "Ver", "A", "Version (edition of the standard)"),
    (2, 4, "ID", "A", "Standard identity — context & affiliation"),
    (4, 6, "Set", "A", "Symbol set (operational domain)"),
    (6, 7, "St", "A", "Status / operational condition"),
    (7, 8, "HQ", "A", "HQ / Task force / Dummy"),
    (8, 10, "Amp", "A", "Amplifying descriptor — echelon / mobility / towed array"),
    (10, 16, "Icon", "B", "Main icon — entity / type / subtype hierarchy"),
    (16, 18, "M1", "B", "Sector 1 modifier"),
    (18, 20, "M2", "B", "Sector 2 modifier"),
    (20, 21, "C1", "C", "Sector 1 common modifier identifier"),
    (21, 22, "C2", "C", "Sector 2 common modifier identifier"),
    (22, 23, "Frame", "C", "Frame shape identifier"),
    (23, 27, "Rsvd", "C", "Reserved for future use"),
    (27, 30, "Nat", "C", "Nationality — GENC country code"),
)


def _monospace(base: QFont, pixel_size: int) -> QFont:
    mono = font(base, pixel_size)
    mono.setFamily("monospace")
    mono.setStyleHint(QFont.StyleHint.Monospace)
    return mono


class _CodeViewer(QWidget):
    """``SymbolCodeViewer``: the SIDC as labelled chips in sets A, B and C, with buttons to
    edit it as text and to copy it."""

    edited = pyqtSignal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.sidc = ""
        colors = PanelColors(self.palette())
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.chips = QFrame()
        self.chips.setObjectName("sidcChips")
        self.chips.setStyleSheet(
            f"#sidcChips {{ border: 1px solid {colors.border.name()}; border-radius: 6px;"
            f" background: {colors.band.name()}; }}"
        )
        self.chip_row = QHBoxLayout(self.chips)
        self.chip_row.setContentsMargins(4, 4, 4, 4)
        self.chip_row.setSpacing(1)
        self.editor = QLineEdit()
        self.editor.setPlaceholderText("Symbol code")
        self.editor.setFont(_monospace(self.font(), 14))
        self.editor.setMinimumWidth(300)
        self.editor.returnPressed.connect(self._apply)
        self.edit_button = self._button("Edit symbol code", self._start_edit, "/mActionToggleEditing.svg")
        self.copy_button = self._button("Copy symbol code", self._copy, "/mActionEditCopy.svg")
        self.apply_button = self._button("Apply", self._apply, text="✓")
        self.cancel_button = self._button("Cancel", self._stop_edit, text="✕")
        for widget in (
            self.chips,
            self.editor,
            self.edit_button,
            self.copy_button,
            self.apply_button,
            self.cancel_button,
        ):
            layout.addWidget(widget)
        self._stop_edit()

    @staticmethod
    def _button(tooltip: str, handler, icon: str = "", text: str = "") -> QToolButton:
        button = QToolButton()
        button.setAutoRaise(True)
        button.setToolTip(tooltip)
        if icon:
            button.setIcon(QgsApplication.getThemeIcon(icon))
        else:
            button.setText(text)
        button.clicked.connect(handler)
        return button

    def set_sidc(self, sidc: str) -> None:
        self.sidc = sidc
        while self.chip_row.count():
            item = self.chip_row.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        colors = PanelColors(self.palette())
        previous_set = ""
        for start, end, label, part_set, title in SIDC_PARTS:
            if end > len(sidc):
                break
            if previous_set and part_set != previous_set:
                divider = QFrame()
                divider.setFixedWidth(1)
                divider.setStyleSheet(f"background: {colors.border.name()};")
                self.chip_row.addSpacing(2)
                self.chip_row.addWidget(divider)
                self.chip_row.addSpacing(2)
            previous_set = part_set
            chip = QWidget()
            chip.setToolTip(f"Set {part_set} · {title}")
            box = QVBoxLayout(chip)
            box.setContentsMargins(6, 2, 6, 2)
            box.setSpacing(1)
            value = QLabel(sidc[start:end])
            value.setFont(_monospace(self.font(), 14))
            value.setFixedHeight(17)
            caption = QLabel(label.upper())
            caption.setFont(font(self.font(), 9, QFont.Weight.Medium))
            caption.setFixedHeight(10)
            caption.setStyleSheet(f"color: {colors.muted_text.name()};")
            for part in (value, caption):
                part.setAlignment(Qt.AlignmentFlag.AlignCenter)
                box.addWidget(part)
            self.chip_row.addWidget(chip)

    def _set_editing(self, editing: bool) -> None:
        for widget in (self.chips, self.edit_button, self.copy_button):
            widget.setVisible(not editing)
        for widget in (self.editor, self.apply_button, self.cancel_button):
            widget.setVisible(editing)

    def _start_edit(self) -> None:
        self.editor.setText(self.sidc)
        self._set_editing(True)
        self.editor.setFocus()
        self.editor.selectAll()

    def _stop_edit(self) -> None:
        self._set_editing(False)

    def _apply(self) -> None:
        text = self.editor.text().strip()
        self._stop_edit()
        self.edited.emit(text)

    def _copy(self) -> None:
        QApplication.clipboard().setText(self.sidc)
        _notify(self.copy_button, f"Copied {self.sidc} to the clipboard")


EXPORT_SETTINGS_KEY = "spatial_orbatter/symbol_export_settings"
EXPORT_DEFAULTS = {
    "size": 256,
    "outlineWidth": 8,
    "showOutline": False,
    "showFrame": True,
    "showIcon": True,
    "showFill": True,
}
EXPORT_SIZES = ((64, "Small"), (128, "Medium"), (256, "Large"), (512, "Extra Large"))


def export_settings() -> dict:
    """ORBAT Mapper's ``symbolExportSettings``, kept in the QGIS settings."""
    try:
        stored = json.loads(QgsSettings().value(EXPORT_SETTINGS_KEY, "", type=str) or "{}")
    except ValueError:
        stored = {}
    return {**EXPORT_DEFAULTS, **{key: value for key, value in stored.items() if key in EXPORT_DEFAULTS}}


class _ExportButtons(QWidget):
    """``SymbolExportMenu``: copy or save the symbol as SVG or PNG, the export settings,
    and the standard whose lists the picker offers."""

    standardChosen = pyqtSignal(str)

    def __init__(self, picker: SymbolPickerDialog) -> None:
        super().__init__(picker)
        self.picker = picker
        self.settings = export_settings()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(
            self._menu_button(
                "Copy", "/mActionEditCopy.svg", (("Copy as SVG", self.copy_svg), ("Copy as PNG", self.copy_png))
            )
        )
        layout.addWidget(
            self._menu_button(
                "Save", "/mActionFileSave.svg", (("Save as SVG", self.save_svg), ("Save as PNG", self.save_png))
            )
        )
        gear = QToolButton()
        gear.setAutoRaise(True)
        gear.setIcon(QgsApplication.getThemeIcon("/propertyicons/settings.svg"))
        gear.setToolTip("Export settings")
        gear.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(gear)
        menu.aboutToShow.connect(lambda: self._fill_settings(menu))
        gear.setMenu(menu)
        layout.addWidget(gear)
        # Copy and Save look like ORBAT Mapper's outline buttons, chevron on the right.
        border = PanelColors(self.palette()).border.name()
        self.setStyleSheet(
            f'QToolButton[popupMode="2"][toolButtonStyle="2"] {{ border: 1px solid {border}; border-radius: 6px;'
            " padding: 4px 20px 4px 8px; }"
            ' QToolButton[popupMode="2"]::menu-indicator { subcontrol-position: center right; right: 6px; }'
        )

    @staticmethod
    def _menu_button(text: str, icon: str, entries: tuple) -> QToolButton:
        button = QToolButton()
        button.setText(text)
        button.setIcon(QgsApplication.getThemeIcon(icon))
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(button)
        for label, handler in entries:
            menu.addAction(label, handler)
        button.setMenu(menu)
        return button

    def _fill_settings(self, menu: QMenu) -> None:
        menu.clear()
        _menu_heading(menu, "Symbology standard")
        standards = QActionGroup(menu)
        for code in ("2525d", "app6d"):
            action = menu.addAction(STANDARD_NAMES[code])
            action.setCheckable(True)
            action.setChecked(code == self.picker.standard)
            standards.addAction(action)
            action.triggered.connect(lambda _checked=False, chosen=code: self.standardChosen.emit(chosen))
        menu.addSeparator()
        _menu_heading(menu, "Export settings")
        menu.addSeparator()
        _menu_heading(menu, "Symbol size")
        sizes = QActionGroup(menu)
        for size, label in EXPORT_SIZES:
            action = menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(self.settings["size"] == size)
            sizes.addAction(action)
            action.triggered.connect(lambda _checked=False, chosen=size: self._set("size", chosen))
        menu.addSeparator()
        _menu_heading(menu, "Options")
        for key, label in (
            ("showFrame", "Frame"),
            ("showIcon", "Icon"),
            ("showFill", "Fill"),
            ("showOutline", "Outline"),
        ):
            action = menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(bool(self.settings[key]))
            action.toggled.connect(lambda checked, chosen=key: self._set(chosen, checked))

    def _set(self, key: str, value) -> None:
        self.settings[key] = value
        QgsSettings().setValue(EXPORT_SETTINGS_KEY, json.dumps(self.settings))

    def _svg(self) -> str:
        settings = self.settings
        options = {
            **self.picker.combined_options(),
            "size": settings["size"],
            "outlineWidth": settings["outlineWidth"] if settings["showOutline"] else 0,
            "frame": settings["showFrame"],
            "icon": settings["showIcon"],
            "fill": settings["showFill"],
        }
        _path, svg = get_symbol_generator_core().generate_symbol(self.picker.sidc(), options)
        return svg or ""

    def _png(self) -> QImage:
        renderer = QSvgRenderer(QByteArray(self._svg().encode()))
        image = QImage(renderer.defaultSize(), QImage.Format.Format_ARGB32_Premultiplied)
        if image.isNull():
            return image
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        renderer.render(painter)
        painter.end()
        return image

    def copy_svg(self) -> None:
        svg = self._svg()
        if svg:
            QApplication.clipboard().setText(svg)
        _notify(self, "SVG copied to clipboard" if svg else "Failed to copy SVG")

    def copy_png(self) -> None:
        image = self._png()
        if not image.isNull():
            QApplication.clipboard().setImage(image)
        _notify(self, "Failed to copy PNG" if image.isNull() else "PNG copied to clipboard")

    def save_svg(self) -> None:
        path, _filter = QFileDialog.getSaveFileName(
            self, "Save as SVG", f"{self.picker.sidc()}.svg", "SVG image (*.svg)"
        )
        if path:
            Path(path).write_text(self._svg(), encoding="utf-8")

    def save_png(self) -> None:
        path, _filter = QFileDialog.getSaveFileName(
            self, "Save as PNG", f"{self.picker.sidc()}.png", "PNG image (*.png)"
        )
        if path:
            self._png().save(path, "PNG")


_custom_images: dict[str, QPixmap] = {}


def load_custom_image(src: str, loaded) -> None:
    """A custom symbol's image (a data URI or a web address) to ``loaded(pixmap)``,
    fetched once per address."""
    if src in _custom_images:
        loaded(_custom_images[src])
        return
    if src.startswith("data:"):
        header, _comma, payload = src.partition(",")
        data = base64.b64decode(payload) if header.endswith(";base64") else QUrl.fromPercentEncoding(payload.encode())
        pixmap = QPixmap()
        pixmap.loadFromData(data if isinstance(data, bytes) else data.encode())
        _custom_images[src] = pixmap
        loaded(pixmap)
        return
    reply = QgsNetworkAccessManager.instance().get(QNetworkRequest(QUrl(src)))

    def finished() -> None:
        pixmap = QPixmap()
        pixmap.loadFromData(bytes(reply.readAll()))
        _custom_images[src] = pixmap
        reply.deleteLater()
        loaded(pixmap)

    reply.finished.connect(finished)


def _field(label: str, widget: QWidget) -> QWidget:
    """A ``Field``: its label above the control."""
    field = QWidget()
    layout = QVBoxLayout(field)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(8)
    title = QLabel(label)
    title.setFont(font(field.font(), 14, QFont.Weight.Medium))
    layout.addWidget(title)
    layout.addWidget(widget)
    return field


class SymbolPickerDialog(QDialog):
    """ORBAT Mapper's ``SymbolPickerModal``. After it is accepted, :meth:`result_value`
    is what ORBAT Mapper's picker resolves to: ``{sidc, reinforcedStatus, symbolOptions}``,
    or just ``{sidc}`` for a custom symbol."""

    def __init__(
        self,
        parent: QWidget | None,
        session: ScenarioSession,
        sidc: str = "",
        title: str = "Symbol picker",
        symbol_options: dict | None = None,
        inherited_options: dict | None = None,
        reinforced_status: str | None = None,
        initial_tab: int = 0,
        hide_modifiers: bool = False,
        hide_symbol_color: bool = False,
        hide_custom_symbols: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title or "Symbol picker")
        self.setObjectName("SpatialOrbatterSymbolPicker")
        self.session = session
        self.core = get_symbol_generator_core()
        self.inherited_options = dict(inherited_options or {})
        self.hide_modifiers = hide_modifiers
        self.hide_symbol_color = hide_symbol_color
        initial = sidc or DEFAULT_PICKER_SIDC
        #: The custom symbol chosen, by id; its code lives in ``values`` like any other.
        self.custom_id: str | None = None
        if initial.startswith(CUSTOM_SYMBOL_PREFIX):
            numeric = initial[len(CUSTOM_SYMBOL_PREFIX) :]
            self.custom_id = numeric[21:] or None
            initial = numeric[:20]
        self.values = parse_sidc(initial)
        self.reinforced = reinforced_status or "None"
        self.fill_color: str | None = (symbol_options or {}).get("fillColor") or None
        scenario_standard = (session.store.state.info.get("symbologyStandard") if session.store else None) or "2525d"
        self.standard = picker_standard(self.values["version"], scenario_standard)
        self._tables: dict[tuple, tuple[list, list, list]] = {}
        self._list_key: tuple | None = None
        self._search_index: dict[str, list] | None = None

        colors = PanelColors(self.palette())
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 16, 24, 20)
        header = QHBoxLayout()
        header.setContentsMargins(0, 8, 0, 8)
        self.symbol_header = QWidget()
        left = QHBoxLayout(self.symbol_header)
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(4)
        self.preview = QLabel()
        self.preview.setMinimumSize(64, 64)
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        left.addWidget(self.preview)
        self.export_buttons = _ExportButtons(self)
        self.export_buttons.standardChosen.connect(self._choose_standard)
        left.addWidget(self.export_buttons)
        self.badge = QLabel()
        self.badge.setFont(font(self.font(), 10, QFont.Weight.DemiBold))
        self.badge.setStyleSheet(
            f"color: {colors.muted_text.name()}; background: {mix(colors.base, colors.muted_text, 0.15).name()};"
            " border-radius: 4px; padding: 2px 6px;"
        )
        left.addWidget(self.badge)
        header.addWidget(self.symbol_header)
        self.custom_image = QLabel()
        self.custom_image.setFixedWidth(64)
        self.custom_image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header.addWidget(self.custom_image)
        header.addStretch(1)
        self.code_viewer = _CodeViewer()
        self.code_viewer.edited.connect(self._code_typed)
        header.addWidget(self.code_viewer)
        layout.addLayout(header)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(self._select_tab(), "Select")
        self.browse_tab = _BrowseTab(self)
        self.browse_tab.sidcPicked.connect(self._browse_picked)
        self.tabs.addTab(self.browse_tab, "Browse")
        if not hide_custom_symbols:
            self.custom_tab = _CustomSymbolTab(self)
            self.custom_tab.symbolPicked.connect(self._custom_picked)
            self.tabs.addTab(self.custom_tab, "Custom symbol")
        self.tabs.addTab(_LegacyConvertTab(self), "Legacy convert")
        self.tabs.currentChanged.connect(self._tab_changed)
        layout.addWidget(self.tabs, 1)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 16, 0, 0)
        footer.addStretch(1)
        clear = QPushButton("Clear modifiers")
        clear.clicked.connect(self._clear_modifiers)
        select = QPushButton("Select symbol")
        select.setStyleSheet(primary_button_style(self.palette()))
        select.clicked.connect(self.accept)
        footer.addWidget(clear)
        footer.addWidget(select)
        layout.addLayout(footer)
        # Enter belongs to the search boxes and the code editor; Ctrl+Enter submits.
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
        for keys in ("Ctrl+Return", "Ctrl+Enter"):
            QShortcut(QKeySequence(keys), self, self.accept)

        screen = self.screen().availableGeometry() if self.screen() else QRect(0, 0, 1280, 900)
        self.resize(min(1024, screen.width() - 32), min(860, screen.height() - 48))
        self._refresh()
        self.tabs.setCurrentIndex(initial_tab)
        self.search.setFocus()

    # -- the state -------------------------------------------------------------------

    def sidc(self) -> str:
        values = self.values
        return build_sidc(
            values["version"],
            values["sid"],
            values["symbolSet"],
            values["status"],
            values["hqtfd"],
            values["emt"],
            values["mainIcon"],
            values["mod1"],
            values["mod2"],
        )

    def combined_options(self) -> dict:
        """``combinedSymbolOptions``: the picker's outline, the inherited options and the fill."""
        return {**BASE_SYMBOL_OPTIONS, **self.inherited_options, **clean_options({"fillColor": self.fill_color})}

    def final_options(self) -> dict:
        """The preview's options: the combined ones and the reinforced/reduced mark."""
        mark = REINFORCED_MARKS.get(self.reinforced, "")
        return {**self.combined_options(), **clean_options({"reinforcedReduced": mark})}

    def result_value(self) -> dict:
        if self.custom_id:
            return {"sidc": f"{CUSTOM_SYMBOL_PREFIX}{self.sidc()}:{self.custom_id}"}
        return {
            "sidc": self.sidc(),
            "reinforcedStatus": self.reinforced,
            "symbolOptions": {"fillColor": self.fill_color} if self.fill_color else {},
        }

    def set_sidc(self, sidc: str) -> None:
        """Every field from a code (``csidc = value``)."""
        self.values = parse_sidc(sidc)
        self._refresh()

    def _set(self, key: str, value: str | None) -> None:
        if value is not None:
            self.values[key] = value
            self._refresh()

    def _choose_standard(self, standard: str) -> None:
        """A standard from the export menu: its lists, and the code version it uses."""
        self.standard = standard
        self.values["version"] = "15" if standard == "2525e" else "10"
        self._refresh()

    def _code_typed(self, text: str) -> None:
        """``updateFromSidcInput``: a hexadecimal code, upper-cased, keeping the identity."""
        if not text or any(ch not in "0123456789abcdefABCDEF" for ch in text):
            return
        sid = self.values["sid"]
        self.values = {**parse_sidc(text.upper()), "sid": sid}
        self._refresh()

    def _browse_picked(self, sidc: str) -> None:
        self.custom_id = None
        self.set_sidc(sidc)

    def _custom_picked(self, symbol_id: str) -> None:
        """``updateFromCustomSymbol``: the symbol's corresponding code, in this identity."""
        symbol = self.session.store.state.custom_symbol_map.get(symbol_id) if self.session.store else None
        sid = self.values["sid"]
        self.values = {**parse_sidc((symbol or {}).get("sidc") or "10031000001100000000"), "sid": sid}
        self.custom_id = symbol_id
        self._refresh()

    def _clear_modifiers(self) -> None:
        self.values.update({"mod1": "00", "mod2": "00", "emt": "00", "hqtfd": "0"})
        self._refresh()

    def _tab_changed(self, index: int) -> None:
        widget = self.tabs.widget(index)
        if widget is self.browse_tab:
            self.browse_tab.activate(self.sidc())
        elif index == 0:
            self.search.setFocus()

    def _table(self, symbol_set: str) -> tuple[list, list, list]:
        """(main icons, first modifiers, second modifiers) of a symbol set in the current
        standard: control measures only as points, three-digit modifier codes only in
        Edition E."""
        edition_e = is_edition_e(self.values["version"])
        key = (self.standard, symbol_set, edition_e)
        if key not in self._tables:
            data = symbology.symbol_sets(self.standard).get(symbol_set) or {}
            icons = [
                entry
                for entry in data.get("mainIcon") or []
                if symbol_set != symbology.CONTROL_MEASURE_SET or entry.get("geometry") == "Point"
            ]

            def usable(entries):
                return [
                    (entry["code"], entry.get("modifier") or "")
                    for entry in entries or []
                    if edition_e or len(entry["code"]) <= 2
                ]

            self._tables[key] = (icons, usable(data.get("modifierOne")), usable(data.get("modifierTwo")))
        return self._tables[key]

    def symbol_set_names(self) -> list[tuple[str, str]]:
        return [(code, data.get("name") or code) for code, data in symbology.symbol_sets(self.standard).items()]

    def _custom_symbol(self) -> dict | None:
        if not self.custom_id or self.session.store is None:
            return None
        return self.session.store.state.custom_symbol_map.get(self.custom_id)

    def _refresh(self) -> None:
        """Bring the lists, the fields, the preview and the code in line with the state."""
        values = self.values
        self.standard = picker_standard(values["version"], self.standard)
        key = (values["version"], values["sid"], values["symbolSet"], self.standard)
        if key != self._list_key:
            self._list_key = key
            self._fill_lists()
        combined = self.combined_options()
        for select in (
            self.symbol_set,
            self.status,
            self.reinforced_select,
            self.hqtfd,
            self.emt,
            self.mod1,
            self.mod2,
        ):
            select.base_options = combined
        self.main_icon.base_options = {**combined, "outlineWidth": 4}
        for select, name in (
            (self.symbol_set, "symbolSet"),
            (self.status, "status"),
            (self.hqtfd, "hqtfd"),
            (self.emt, "emt"),
            (self.main_icon, "mainIcon"),
            (self.mod1, "mod1"),
            (self.mod2, "mod2"),
        ):
            select.set_value(values[name])
        self.reinforced_select.set_value(self.reinforced)
        self._fill_colors()
        self.reinforced_field.setVisible(values["symbolSet"] in ("10", "11") and not self.hide_modifiers)
        self._update_header()

    def _update_header(self) -> None:
        custom = self._custom_symbol()
        self.symbol_header.setVisible(custom is None)
        self.code_viewer.setVisible(custom is None)
        self.custom_image.setVisible(custom is not None)
        self.fill_field.setVisible(not self.hide_symbol_color and not self.custom_id)
        if custom is not None:
            load_custom_image(
                custom.get("src") or "",
                lambda pixmap: self.custom_image.setPixmap(
                    pixmap.scaledToWidth(64, Qt.TransformationMode.SmoothTransformation)
                ),
            )
            return
        sidc = self.sidc()
        pixmap = symbols.symbol_pixmap(sidc, {**self.final_options(), "size": 34}, self.devicePixelRatioF())
        self.preview.setPixmap(pixmap if pixmap is not None else QPixmap())
        self.code_viewer.set_sidc(sidc)
        name = STANDARD_NAMES[self.standard]
        self.badge.setText(name.replace("MIL-STD-", ""))
        self.badge.setToolTip(f"Symbology standard: {name}")

    # -- the Select tab -----------------------------------------------------------------

    def _select_tab(self) -> QWidget:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 16, 0, 0)
        outer.setSpacing(8)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search...")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(QgsApplication.getThemeIcon("/search.svg"), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setFixedHeight(48)
        self.search.setFont(font(self.font(), 14))
        self.search.installEventFilter(self)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(100)
        self._search_timer.timeout.connect(self._run_search)
        self.search.textChanged.connect(lambda _text: self._search_timer.start())
        outer.addWidget(self.search)

        form = QWidget()
        rows = QVBoxLayout(form)
        rows.setContentsMargins(2, 2, 2, 2)
        rows.setSpacing(16)
        self.symbol_set = SymbolSelect()
        self.status = SymbolSelect()
        self.reinforced_select = SymbolSelect()
        self.hqtfd = SymbolSelect()
        self.emt = SymbolSelect()
        self.main_icon = SymbolSelect(two_line=True)
        self.mod1 = SymbolSelect()
        self.mod2 = SymbolSelect()
        self.fill_select = SymbolSelect()
        self.main_icon.setMaxVisibleItems(12)
        # Named so the remote-control API's development tools can find them.
        for widget, name in (
            (self.search, "Search"),
            (self.symbol_set, "SymbolSet"),
            (self.status, "Status"),
            (self.reinforced_select, "Reinforced"),
            (self.hqtfd, "Headquarters"),
            (self.emt, "Amplifier"),
            (self.main_icon, "MainIcon"),
            (self.mod1, "Modifier1"),
            (self.mod2, "Modifier2"),
            (self.fill_select, "FillColor"),
        ):
            widget.setObjectName(f"SymbolPicker{name}")

        set_row = QHBoxLayout()
        set_row.setSpacing(4)
        set_row.addWidget(_field("Symbol set", self.symbol_set), 1)
        browse = QPushButton("Browse")
        browse.setFixedHeight(40)
        browse.clicked.connect(lambda: self.tabs.setCurrentWidget(self.browse_tab))
        set_row.addWidget(browse, 0, Qt.AlignmentFlag.AlignBottom)
        rows.addLayout(set_row)

        modifiers = QWidget()
        modifier_rows = QVBoxLayout(modifiers)
        modifier_rows.setContentsMargins(0, 0, 0, 0)
        modifier_rows.setSpacing(16)
        status_row = QHBoxLayout()
        status_row.setSpacing(16)
        status_row.addWidget(_field("Status", self.status), 1)
        self.reinforced_field = _field("Reinforced / Reduced", self.reinforced_select)
        status_row.addWidget(self.reinforced_field, 1)
        modifier_rows.addLayout(status_row)
        amplifier_row = QHBoxLayout()
        amplifier_row.setSpacing(16)
        amplifier_row.addWidget(_field("Headquarters / Task force / Dummy", self.hqtfd), 1)
        amplifier_row.addWidget(_field("Echelon / Mobility / Towed array", self.emt), 1)
        modifier_rows.addLayout(amplifier_row)
        modifiers.setVisible(not self.hide_modifiers)
        rows.addWidget(modifiers)

        rows.addWidget(_field("Main icon", self.main_icon))
        modifier_row = QHBoxLayout()
        modifier_row.setSpacing(16)
        modifier_row.addWidget(_field("Modifier 1", self.mod1), 1)
        modifier_row.addWidget(_field("Modifier 2", self.mod2), 1)
        rows.addLayout(modifier_row)

        self.fill_field = QWidget()
        fill_row = QHBoxLayout(self.fill_field)
        fill_row.setContentsMargins(0, 0, 0, 0)
        fill_row.setSpacing(8)
        fill_row.addWidget(_field("Fill color", self.fill_select), 1)
        custom = QPushButton("Custom color")
        custom.setFixedHeight(40)
        custom.clicked.connect(lambda: self._custom_color_menu(custom))
        fill_row.addWidget(custom, 0, Qt.AlignmentFlag.AlignBottom)
        rows.addWidget(self.fill_field)
        rows.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(form)
        outer.addWidget(scroll, 1)

        for select, key in (
            (self.symbol_set, "symbolSet"),
            (self.status, "status"),
            (self.hqtfd, "hqtfd"),
            (self.emt, "emt"),
            (self.main_icon, "mainIcon"),
            (self.mod1, "mod1"),
            (self.mod2, "mod2"),
        ):
            select.valueChanged.connect(lambda chosen=select, name=key: self._set(name, chosen.value()))
        self.reinforced_select.valueChanged.connect(self._reinforced_chosen)
        self.fill_select.valueChanged.connect(lambda: self._fill_chosen(self.fill_select.value() or None))

        # The search hits float over the form, like ORBAT Mapper's combobox popup.
        self.hits = QListWidget(page)
        self.hits.hide()
        self.hits.setItemDelegate(_HitRows(self))
        self.hits.setMouseTracking(True)
        self.hits.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.hits.itemClicked.connect(self._hit_chosen)
        QApplication.instance().focusChanged.connect(self._focus_moved)
        return page

    def _fill_lists(self) -> None:
        """The options of every select, whose symbols depend on version, identity and set."""
        values = self.values
        version, sid, symbol_set = values["version"], values["sid"], values["symbolSet"]

        def code(**fields) -> str:
            return build_sidc(version, sid, **{"symbol_set": symbol_set, **fields})

        self.symbol_set.set_items(
            [
                (set_code, name, "", set_preview_sidc(version, sid, set_code), {})
                for set_code, name in self.symbol_set_names()
            ]
        )
        self.status.set_items([(value, text, "", code(status=value), {}) for value, text in STATUS_VALUES])
        self.reinforced_select.set_items(
            [
                (value, text, "", code(), {"reinforcedReduced": REINFORCED_MARKS.get(value, "")})
                for value, text in REINFORCED_VALUES
            ]
        )
        self.hqtfd.set_items([(value, text, "", code(hqtfd=value), {}) for value, text in HQTFD_VALUES])
        self.emt.set_items([(value, text, "", code(emt=value), {}) for value, text in amplifier_values(symbol_set)])
        icons, first, second = self._table(symbol_set)
        main_icons = []
        for entry in icons:
            context, label = icon_labels(entry)
            main_icons.append((entry["code"], label, context, code(main_icon=entry["code"]), {}))
        self.main_icon.set_items(main_icons)
        self.mod1.set_items([(value, text, "", code(mod1=value), {}) for value, text in first])
        self.mod2.set_items([(value, text, "", code(mod2=value), {}) for value, text in second])

    def _reinforced_chosen(self) -> None:
        self.reinforced = self.reinforced_select.value() or "None"
        self._refresh()

    def _fill_chosen(self, color: str | None) -> None:
        self.fill_color = color or None
        self._refresh()

    def _fill_colors(self) -> None:
        """``SymbolFillColorSelect``: Default, the built-in colours, the scenario's colours,
        and the chosen colour when it is none of those, each on a friendly frame."""
        inherited = self.inherited_options.get("fillColor")
        scenario = list(self.session.store.state.symbol_fill_color_map.values()) if self.session.store else []
        entries = [("", "Default")] + [
            (color["code"], color.get("text") or color["code"]) for color in [*SYMBOL_FILL_COLORS, *scenario]
        ]
        if self.fill_color and all(code != self.fill_color for code, _text in entries):
            entries.append((self.fill_color, f"Custom ({self.fill_color})"))
        frame = "10031000000000000000"
        items = []
        for code, text in entries:
            fill = code or inherited
            items.append((code, text, "", frame, {"outlineWidth": 8, **({"fillColor": fill} if fill else {})}))
        self.fill_select.set_items(items)
        self.fill_select.set_value(self.fill_color or "")

    def _custom_color_menu(self, button: QPushButton) -> None:
        """``PopoverColorPicker``: the palette and this session's picks, any colour, or a
        hex value."""
        menu = QMenu(button)
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        swatches = QGridLayout()
        swatches.setSpacing(6)

        def choose(color: str) -> None:
            menu.close()
            self._fill_chosen(color)

        def choose_new(color: str) -> None:
            if color not in _picked_colors:
                _picked_colors.append(color)
            choose(color)

        for index, (name, value) in enumerate([*PALETTE, *((color, color) for color in _picked_colors)]):
            swatch = QToolButton()
            swatch.setFixedSize(28, 28)
            swatch.setToolTip(name)
            ring = "#1c1917" if value == self.fill_color else "transparent"
            swatch.setStyleSheet(f"background: {value}; border: 2px solid {ring}; border-radius: 14px;")
            swatch.clicked.connect(lambda _checked=False, color=value: choose(color))
            swatches.addWidget(swatch, index // 8, index % 8)
        layout.addLayout(swatches)
        other = QPushButton("Custom color")

        def pick_other() -> None:
            chosen = QColorDialog.getColor(QColor(self.fill_color or "#ffffff"), self, "Custom color")
            if chosen.isValid():
                choose_new(chosen.name())

        other.clicked.connect(pick_other)
        layout.addWidget(other)
        layout.addWidget(QLabel("Hex value"))
        hex_value = QLineEdit(self.fill_color if (self.fill_color or "").startswith("#") else "")
        hex_value.setPlaceholderText("#000000")

        def typed() -> None:
            text = hex_value.text().strip()
            digits = text[1:]
            if text.startswith("#") and len(digits) in (3, 6) and all(ch in "0123456789abcdefABCDEF" for ch in digits):
                choose_new(text)

        hex_value.returnPressed.connect(typed)
        layout.addWidget(hex_value)
        action = QWidgetAction(menu)
        action.setDefaultWidget(panel)
        menu.addAction(action)
        menu.exec(button.mapToGlobal(QPoint(0, button.height() + 4)))

    # -- search -------------------------------------------------------------------------

    def _index(self) -> dict[str, list]:
        """``symbolSearching``: every main icon and modifier of the standard, as text."""
        key = (self.standard, is_edition_e(self.values["version"]))
        if self._search_index is None or self._search_index[0] != key:
            icons, first, second = [], [], []
            for symbol_set, _name in self.symbol_set_names():
                set_icons, set_first, set_second = self._table(symbol_set)
                for entry in set_icons:
                    parts = [entry.get(name) or "" for name in ("entity", "entityType", "entitySubtype")]
                    text = " - ".join(part for part in parts if part).replace("/", " / ")
                    icons.append((text, symbol_set, entry["code"]))
                first += [(text, symbol_set, code) for code, text in set_first]
                second += [(text, symbol_set, code) for code, text in set_second]
            self._search_index = (key, {"Main icon": icons, "Modifier 1": first, "Modifier 2": second})
        return self._search_index[1]

    def _hit_sidc(self, category: str, symbol_set: str, code: str) -> str:
        version, sid = self.values["version"], self.values["sid"]
        if category == "Main icon":
            return build_sidc(version, sid, symbol_set, main_icon=code)
        if category == "Modifier 1":
            return build_sidc(version, sid, symbol_set, mod1=code)
        return build_sidc(version, sid, symbol_set, mod2=code)

    def _run_search(self) -> None:
        """Up to ten hits per group; every word must occur, earlier and shorter first, and
        modifiers rank below main icons as in ORBAT Mapper."""
        words = self.search.text().lower().split()
        self.hits.clear()
        if not words:
            self.hits.hide()
            return
        groups = []
        for category, entries in self._index().items():
            found = []
            for text, symbol_set, code in entries:
                lower = text.lower()
                spans = [(lower.find(word), lower.find(word) + len(word)) for word in words]
                if any(start < 0 for start, _end in spans):
                    continue
                found.append((sum(start for start, _end in spans) + len(text) / 100, text, spans, symbol_set, code))
            if found:
                found.sort(key=lambda hit: hit[0])
                groups.append(((found[0][0] + 1) * (1 if category == "Main icon" else 10), category, found[:10]))
        groups.sort(key=lambda group: group[0])
        for _score, category, found in groups:
            heading = QListWidgetItem(category)
            heading.setFlags(Qt.ItemFlag.NoItemFlags)
            heading.setData(_HitRows.ROLE_HEADING, True)
            self.hits.addItem(heading)
            for ordinal, (_rank, text, spans, symbol_set, code) in enumerate(found):
                item = QListWidgetItem(text)
                item.setData(Qt.ItemDataRole.UserRole, (category, symbol_set, code))
                item.setData(_HitRows.ROLE_SPANS, spans)
                item.setData(_HitRows.ROLE_SIDC, self._hit_sidc(category, symbol_set, code))
                item.setData(_HitRows.ROLE_ORDINAL, ordinal)
                self.hits.addItem(item)
        if not groups:
            self.hits.hide()
            return
        area = self.search.geometry()
        height = sum(self.hits.sizeHintForRow(row) for row in range(self.hits.count())) + 2 * self.hits.frameWidth() + 8
        self.hits.setGeometry(area.left(), area.bottom() + 2, area.width(), min(320, height))
        self.hits.setCurrentRow(1)
        self.hits.show()
        self.hits.raise_()

    def _move_hit(self, step: int) -> None:
        row = self.hits.currentRow() + step
        while 0 <= row < self.hits.count() and self.hits.item(row).data(_HitRows.ROLE_HEADING):
            row += step
        if 0 <= row < self.hits.count():
            self.hits.setCurrentRow(row)

    def _hit_chosen(self, item: QListWidgetItem) -> None:
        """``onSelect``: the hit's symbol set, and only the field the hit is for."""
        choice = item.data(Qt.ItemDataRole.UserRole)
        if not choice:
            return
        category, symbol_set, code = choice
        field = {"Main icon": "mainIcon", "Modifier 1": "mod1", "Modifier 2": "mod2"}[category]
        self.values.update({"symbolSet": symbol_set, field: code})
        self.search.clear()
        self.hits.hide()
        self._refresh()

    def _focus_moved(self, _old: QWidget | None, new: QWidget | None) -> None:
        if new is not self.search and new is not self.hits:
            self.hits.hide()

    def eventFilter(self, watched, event) -> bool:
        if watched is self.search and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if self.hits.isVisible() and key in (Qt.Key.Key_Down, Qt.Key.Key_Up):
                self._move_hit(1 if key == Qt.Key.Key_Down else -1)
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not event.modifiers():
                if self.hits.isVisible() and self.hits.currentItem() is not None:
                    self._hit_chosen(self.hits.currentItem())
                return True
            if key == Qt.Key.Key_Escape and self.search.text():
                self.search.clear()
                return True
        return super().eventFilter(watched, event)


class _Tile(QAbstractButton):
    """A button of the Browse and Custom symbol grids: a picture above its labels, an
    outline on hover, and the chosen one's label inverted."""

    def __init__(self, label: str, context: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.label = label
        self.context = context
        self.code = ""
        self.kind = ""
        self.search_text = ""
        self.selected = False
        #: Red label: the custom symbol in use (``text-red-900``).
        self.marked = False
        #: Height of the picture area.
        self.box = 52
        #: Called the first time the tile is painted, so a large grid draws only what is seen.
        self.pixmap_source = None
        self._pixmap: QPixmap | None = None
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"{context} / {label}" if context else label)
        self.setFixedHeight(128)
        self.setMinimumWidth(96)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        colors = PanelColors(self.palette())
        if self.underMouse():
            painter.setPen(QColor("#6b7280"))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 4, 4)
        if self._pixmap is None and self.pixmap_source is not None:
            self._pixmap = self.pixmap_source() or QPixmap()
        top, box = 12, self.box
        if self._pixmap is not None and not self._pixmap.isNull():
            ratio = self._pixmap.devicePixelRatio()
            width, height = self._pixmap.width() / ratio, self._pixmap.height() / ratio
            scale = min(1.0, (self.width() - 16) / width, box / height)
            painter.drawPixmap(
                QRectF(
                    (self.width() - width * scale) / 2, top + (box - height * scale) / 2, width * scale, height * scale
                ),
                self._pixmap,
                QRectF(self._pixmap.rect()),
            )
        y = top + box + 4
        text_width = self.width() - 16
        if self.context:
            context_font = font(self.font(), 14)
            painter.setFont(context_font)
            painter.setPen(colors.muted_text)
            elided = QFontMetrics(context_font).elidedText(self.context, Qt.TextElideMode.ElideRight, text_width)
            painter.drawText(QRect(8, y, text_width, 20), Qt.AlignmentFlag.AlignCenter, elided)
            y += 20
        label_font = font(self.font(), 14, QFont.Weight.Medium)
        painter.setFont(label_font)
        area = QRect(8, y, text_width, self.height() - y - 4)
        flags = Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap
        if self.selected:
            used = QFontMetrics(label_font).boundingRect(area, flags, self.label).intersected(area)
            painter.fillRect(used.adjusted(-4, 0, 4, 0), colors.muted_text)
            painter.setPen(colors.base)
        else:
            painter.setPen(QColor("#7f1d1d") if self.marked else colors.text)
        painter.drawText(area, flags, self.label)


def _grid_heading(text: str, colors: PanelColors, band: bool) -> QLabel:
    """An entity or modifier heading of the Browse grid."""
    heading = QLabel(text)
    background = colors.band if band else colors.base
    heading.setStyleSheet(
        f"background: {background.name()}; border-top: 1px solid {colors.border.name()};"
        f" border-bottom: 1px solid {colors.border.name()}; padding: 8px 16px; font-size: 14px; font-weight: 500;"
    )
    return heading


def _link_button(text: str, color: QColor) -> QPushButton:
    link = QPushButton(text)
    link.setFlat(True)
    link.setCursor(Qt.CursorShape.PointingHandCursor)
    link.setStyleSheet(
        f"text-align: left; border: none; padding: 0; font-size: 14px; font-weight: 400; color: {color.name()};"
    )
    return link


class _BrowseTab(QWidget):
    """``SymbolBrowseTab``: a symbol set's icons in a grid under their entity headings,
    then its modifiers. It keeps its own symbol set until an icon or modifier is clicked;
    the click hands the picker the whole code."""

    sidcPicked = pyqtSignal(str)

    def __init__(self, picker: SymbolPickerDialog) -> None:
        super().__init__(picker)
        self.picker = picker
        self.values = dict(picker.values)
        self._built_key: tuple | None = None
        #: (heading, grid widget, grid layout, tiles, aside link)
        self._sections: list[tuple] = []
        colors = PanelColors(self.palette())
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 16, 0, 0)
        layout.setSpacing(8)

        aside = QWidget()
        aside_layout = QVBoxLayout(aside)
        aside_layout.setContentsMargins(0, 0, 8, 0)
        aside_layout.setSpacing(6)
        for text, links in (("Entity type", "entity_links"), ("Modifiers", "modifier_links")):
            title = QLabel(text)
            title.setFont(font(self.font(), 14, QFont.Weight.Bold))
            title.setContentsMargins(0, 0 if links == "entity_links" else 16, 0, 0)
            aside_layout.addWidget(title)
            box = QVBoxLayout()
            box.setSpacing(6)
            setattr(self, links, box)
            aside_layout.addLayout(box)
        aside_layout.addStretch(1)
        aside_scroll = QScrollArea()
        aside_scroll.setWidgetResizable(True)
        aside_scroll.setFrameShape(QFrame.Shape.NoFrame)
        aside_scroll.setWidget(aside)
        aside_scroll.setFixedWidth(240)
        layout.addWidget(aside_scroll)

        main = QVBoxLayout()
        main.setSpacing(8)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search symbol set...")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(QgsApplication.getThemeIcon("/search.svg"), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setFixedHeight(48)
        self.search.setFont(font(self.font(), 14))
        self.search.installEventFilter(self)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(100)
        self._search_timer.timeout.connect(self._filter)
        self.search.textChanged.connect(lambda _text: self._search_timer.start())
        main.addWidget(self.search)
        self.symbol_set = SymbolSelect()
        self.symbol_set.valueChanged.connect(self._set_changed)
        main.addWidget(_field("Symbol set", self.symbol_set))
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        self.content_layout = QVBoxLayout(content)
        self.content_layout.setContentsMargins(0, 0, 0, 0)
        self.content_layout.setSpacing(0)
        self.scroll.setWidget(content)
        main.addWidget(self.scroll, 1)
        layout.addLayout(main, 1)
        self._colors = colors

    def sidc(self) -> str:
        values = self.values
        return build_sidc(
            values["version"],
            values["sid"],
            values["symbolSet"],
            values["status"],
            values["hqtfd"],
            values["emt"],
            values["mainIcon"],
            values["mod1"],
            values["mod2"],
        )

    def activate(self, sidc: str) -> None:
        """Seeded from the picker's code: the query clears, the search takes the focus and
        the chosen icon scrolls to the middle."""
        self.values = parse_sidc(sidc)
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self._rebuild()
        self.search.setFocus()
        QTimer.singleShot(0, self._show_selected)

    def _set_changed(self) -> None:
        self.values["symbolSet"] = self.symbol_set.value() or self.values["symbolSet"]
        self._rebuild()
        self.scroll.verticalScrollBar().setValue(0)

    def _rebuild(self) -> None:
        values, picker = self.values, self.picker
        version, sid, symbol_set = values["version"], values["sid"], values["symbolSet"]
        options = {**picker.combined_options(), "size": 32}
        self.symbol_set.base_options = picker.combined_options()
        self.symbol_set.set_items(
            [(code, name, "", set_preview_sidc(version, sid, code), {}) for code, name in picker.symbol_set_names()]
        )
        self.symbol_set.set_value(symbol_set)
        key = (version, sid, symbol_set, json.dumps(options, sort_keys=True))
        if key != self._built_key:
            self._built_key = key
            self._build_grid(version, sid, symbol_set, options)
        self._mark_selected()
        self._filter()

    def _build_grid(self, version: str, sid: str, symbol_set: str, options: dict) -> None:
        while self.content_layout.count():
            item = self.content_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        for links in (self.entity_links, self.modifier_links):
            while links.count():
                links.takeAt(0).widget().deleteLater()
        self._sections = []
        ratio = self.devicePixelRatioF()
        icons, first, second = self.picker._table(symbol_set)
        by_entity: dict[str, list] = {}
        for entry in icons:
            by_entity.setdefault(entry.get("entity") or "", []).append(entry)
        sections = []
        for entity, entries in by_entity.items():
            tiles = []
            for entry in entries:
                entity_type = entry.get("entityType") or ""
                subtype = entry.get("entitySubtype") or ""
                tile = _Tile(subtype or entity_type or entity, entity_type if subtype else "")
                tile.code, tile.kind = entry["code"], "mainIcon"
                tile.search_text = f"{entity_type}\n{subtype}".lower()
                sidc = build_sidc(version, sid, symbol_set, main_icon=entry["code"])
                tile.pixmap_source = lambda code=sidc: symbols.symbol_pixmap(code, options, ratio)
                tiles.append(tile)
            sections.append((entity, tiles, False, self.entity_links))
        for title, kind, entries in (("Modifier 1", "mod1", first), ("Modifier 2", "mod2", second)):
            tiles = []
            for code, text in entries:
                tile = _Tile(text)
                tile.code, tile.kind, tile.search_text = code, kind, text.lower()
                sidc = build_sidc(version, sid, symbol_set, **{kind: code})
                tile.pixmap_source = lambda value=sidc: symbols.symbol_pixmap(value, options, ratio)
                tiles.append(tile)
            sections.append((title, tiles, True, self.modifier_links))
        for title, tiles, band, links in sections:
            heading = _grid_heading(title, self._colors, band)
            grid_widget = QWidget()
            grid = QGridLayout(grid_widget)
            grid.setContentsMargins(4, 16, 4, 16)
            grid.setHorizontalSpacing(8)
            grid.setVerticalSpacing(16)
            for column in range(3):
                grid.setColumnStretch(column, 1)
            for tile in tiles:
                tile.clicked.connect(lambda _checked=False, chosen=tile: self._picked(chosen))
            link = _link_button(title, self._colors.muted_text if band else self._colors.text)
            link.clicked.connect(
                lambda _checked=False, target=heading: self.scroll.verticalScrollBar().setValue(target.y())
            )
            links.addWidget(link)
            self.content_layout.addWidget(heading)
            self.content_layout.addWidget(grid_widget)
            self._sections.append((heading, grid_widget, grid, tiles, link))
        self.content_layout.addStretch(1)

    def _filter(self) -> None:
        """Icons whose type or subtype contains the query, modifiers whose text does; the
        grids close up around what is left."""
        query = self.search.text().strip().lower()
        for heading, grid_widget, grid, tiles, link in self._sections:
            shown = [tile for tile in tiles if not query or query in tile.search_text]
            for tile in tiles:
                grid.removeWidget(tile)
                tile.setVisible(tile in shown)
            for index, tile in enumerate(shown):
                grid.addWidget(tile, index // 3, index % 3)
            for widget in (heading, grid_widget, link):
                widget.setVisible(bool(shown))

    def _mark_selected(self) -> None:
        for _heading, _grid_widget, _grid, tiles, _link in self._sections:
            for tile in tiles:
                selected = tile.kind == "mainIcon" and tile.code == self.values["mainIcon"]
                if tile.selected != selected:
                    tile.selected = selected
                    tile.update()

    def _show_selected(self) -> None:
        for _heading, _grid_widget, _grid, tiles, _link in self._sections:
            for tile in tiles:
                if tile.selected and tile.isVisible():
                    margin = max(0, (self.scroll.viewport().height() - tile.height()) // 2)
                    self.scroll.ensureWidgetVisible(tile, 0, margin)
                    return

    def _picked(self, tile: _Tile) -> None:
        self.values[tile.kind] = tile.code
        self._mark_selected()
        self.sidcPicked.emit(self.sidc())

    def eventFilter(self, watched, event) -> bool:
        if (
            watched is self.search
            and event.type() == QEvent.Type.KeyPress
            and event.key() == Qt.Key.Key_Escape
            and self.search.text()
        ):
            self.search.clear()
            return True
        return super().eventFilter(watched, event)


class _HitRows(QStyledItemDelegate):
    """Search hits: group labels, then rows with a 30 px symbol and the words found in
    bold. Every second row is banded; the highlighted one is army green."""

    ROLE_HEADING = Qt.ItemDataRole.UserRole + 10
    ROLE_SPANS = Qt.ItemDataRole.UserRole + 11
    ROLE_SIDC = Qt.ItemDataRole.UserRole + 12
    ROLE_ORDINAL = Qt.ItemDataRole.UserRole + 13

    def __init__(self, picker: SymbolPickerDialog) -> None:
        super().__init__(picker)
        self.picker = picker

    def sizeHint(self, _option, index) -> QSize:
        return QSize(200, 30 if index.data(self.ROLE_HEADING) else 46)

    def paint(self, painter, option, index) -> None:
        # The picker's palette: group labels are disabled items, whose own palette is greyed.
        colors = PanelColors(self.picker.palette())
        rect = option.rect
        text = index.data(Qt.ItemDataRole.DisplayRole) or ""
        painter.save()
        if index.data(self.ROLE_HEADING):
            painter.setFont(font(option.font, 12, QFont.Weight.DemiBold))
            painter.setPen(colors.text)
            painter.drawText(
                rect.adjusted(16, 8, -16, 0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text
            )
            painter.restore()
            return
        highlighted = bool(option.state & (QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver))
        if highlighted:
            painter.fillRect(rect, ARMY)
        elif (index.data(self.ROLE_ORDINAL) or 0) % 2:
            painter.fillRect(rect, colors.band)
        options = {**self.picker.combined_options(), "outlineColor": "white", "outlineWidth": 4, "size": 30}
        pixmap = symbols.symbol_pixmap(index.data(self.ROLE_SIDC), options, self.picker.devicePixelRatioF())
        if pixmap is not None and not pixmap.isNull():
            ratio = pixmap.devicePixelRatio()
            width, height = pixmap.width() / ratio, pixmap.height() / ratio
            scale = min(1.0, 44 / width, (rect.height() - 4) / height)
            painter.drawPixmap(
                QRectF(
                    rect.left() + 16 + (48 - width * scale) / 2,
                    rect.top() + (rect.height() - height * scale) / 2,
                    width * scale,
                    height * scale,
                ),
                pixmap,
                QRectF(pixmap.rect()),
            )
        found = [False] * len(text)
        for start, end in index.data(self.ROLE_SPANS) or []:
            for position in range(max(0, start), min(len(text), end)):
                found[position] = True
        regular = font(option.font, 14, QFont.Weight.Medium)
        strong = font(option.font, 14, QFont.Weight.Bold)
        metrics = QFontMetrics(regular)
        baseline = rect.top() + (rect.height() + metrics.ascent() - metrics.descent()) // 2
        painter.setPen(QColor("white") if highlighted else colors.text)
        x, right, position = rect.left() + 76, rect.right() - 16, 0
        while position < len(text) and x < right:
            end = position
            while end < len(text) and found[end] == found[position]:
                end += 1
            chunk_font = strong if found[position] else regular
            chunk_metrics = QFontMetrics(chunk_font)
            chunk = chunk_metrics.elidedText(text[position:end], Qt.TextElideMode.ElideRight, right - x)
            painter.setFont(chunk_font)
            painter.drawText(QPoint(x, baseline), chunk)
            x += chunk_metrics.horizontalAdvance(chunk)
            position = end
        painter.restore()


class _CustomSymbolTab(QWidget):
    """``SymbolPickerCustomSymbol``: the scenario's custom symbols in a grid; the one in
    use has a red name."""

    symbolPicked = pyqtSignal(str)

    def __init__(self, picker: SymbolPickerDialog) -> None:
        super().__init__(picker)
        self.picker = picker
        self.tiles: list[_Tile] = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 16, 0, 0)
        store = picker.session.store
        entries = list(store.state.custom_symbol_map.values()) if store else []
        if not entries:
            layout.addWidget(self._empty_state(), 0, Qt.AlignmentFlag.AlignTop)
            return
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search custom symbol...")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(QgsApplication.getThemeIcon("/search.svg"), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setFixedHeight(48)
        self.search.setFont(font(self.font(), 14))
        self.search.textChanged.connect(self._filter)
        layout.addWidget(self.search)
        grid_widget = QWidget()
        self.grid = QGridLayout(grid_widget)
        self.grid.setContentsMargins(4, 16, 4, 4)
        self.grid.setHorizontalSpacing(8)
        self.grid.setVerticalSpacing(16)
        for column in range(3):
            self.grid.setColumnStretch(column, 1)
        for entry in entries:
            tile = _Tile(entry.get("name") or "")
            tile.code = entry["id"]
            tile.search_text = (entry.get("name") or "").lower()
            tile.box = 96
            tile.setFixedHeight(150)
            tile.marked = entry["id"] == picker.custom_id
            load_custom_image(entry.get("src") or "", lambda pixmap, target=tile: self._loaded(target, pixmap))
            tile.clicked.connect(lambda _checked=False, chosen=tile: self._picked(chosen))
            self.tiles.append(tile)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(grid_widget)
        layout.addWidget(scroll, 1)
        self._filter("")

    @staticmethod
    def _loaded(tile: _Tile, pixmap: QPixmap) -> None:
        tile._pixmap = pixmap
        tile.update()

    def _empty_state(self) -> QWidget:
        colors = PanelColors(self.palette())
        frame = QFrame()
        frame.setObjectName("noCustomSymbols")
        frame.setStyleSheet(f"#noCustomSymbols {{ border: 1px dashed {colors.border.name()}; border-radius: 8px; }}")
        box = QVBoxLayout(frame)
        box.setContentsMargins(24, 32, 24, 32)
        box.setSpacing(8)
        title = QLabel("No custom symbols available")
        title.setFont(font(self.font(), 16, QFont.Weight.Medium))
        text = QLabel(
            "Go to <b>Settings -&gt; Custom unit symbols</b> in the ORBAT panel to add new"
            " symbols/icons to your scenario."
        )
        text.setWordWrap(True)
        text.setStyleSheet(f"color: {colors.muted_text.name()};")
        link = QLabel(f'<a href="{CUSTOM_SYMBOLS_HELP}">Documentation ↗</a>')
        link.setOpenExternalLinks(True)
        for label in (title, text, link):
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            box.addWidget(label)
        return frame

    def _filter(self, query: str) -> None:
        query = query.strip().lower()
        shown = [tile for tile in self.tiles if not query or query in tile.search_text]
        for tile in self.tiles:
            self.grid.removeWidget(tile)
            tile.setVisible(tile in shown)
        for index, tile in enumerate(shown):
            self.grid.addWidget(tile, index // 3, index % 3)

    def _picked(self, tile: _Tile) -> None:
        for other in self.tiles:
            other.marked = other is tile
            other.update()
        self.symbolPicked.emit(tile.code)


class _LegacyConvertTab(QWidget):
    """``LegacyConverter``: letter codes (2525C, APP-6C) to number codes and back. Nothing
    here changes the picker's code."""

    UNKNOWN = "Unknown value"

    def __init__(self, picker: SymbolPickerDialog) -> None:
        super().__init__(picker)
        self.core = picker.core
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 24, 4, 32)
        layout.setSpacing(16)
        layout.addWidget(QLabel("Convert from and to legacy letter based symbol identification codes"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(32)
        grid.setVerticalSpacing(16)
        grid.setColumnStretch(0, 3)
        grid.setColumnStretch(1, 1)
        self.letter = QLineEdit("SFGPUCRH----")
        self.number = QLineEdit()
        self.letter_preview = QLabel()
        self.number_preview = QLabel()
        for row, (label, field, preview) in enumerate(
            (
                ("Letter based SIDC", self.letter, self.letter_preview),
                ("Number based SIDC", self.number, self.number_preview),
            )
        ):
            field.setFixedHeight(36)
            preview.setMinimumSize(64, 48)
            grid.addWidget(_field(label, field), row, 0)
            grid.addWidget(preview, row, 1, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom)
        layout.addLayout(grid)
        layout.addStretch(1)
        self.letter.textEdited.connect(self._letter_edited)
        self.number.textEdited.connect(self._number_edited)
        self._letter_edited(self.letter.text())

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.letter.setFocus()

    def _letter_edited(self, text: str) -> None:
        number = (self.core.convert_letter_sidc(text) or {}).get("sidc") or self.UNKNOWN
        self.number.setText(number)
        self._preview(self.letter_preview, text)
        self._preview(self.number_preview, number)

    def _number_edited(self, text: str) -> None:
        letter = (self.core.convert_number_sidc(text) or {}).get("sidc") or self.UNKNOWN
        self.letter.setText(letter)
        self._preview(self.letter_preview, letter)
        self._preview(self.number_preview, text)

    def _preview(self, label: QLabel, sidc: str) -> None:
        pixmap = None
        if sidc and sidc != self.UNKNOWN:
            pixmap = symbols.symbol_pixmap(sidc, {"size": 30}, self.devicePixelRatioF())
        label.setPixmap(pixmap if pixmap is not None else QPixmap())


_picked_colors: list[str] = []


def primary_button_style(palette: QPalette) -> str:
    """shadcn's primary button in ORBAT Mapper's stone theme: the text colour as its
    background, so it follows light and dark QGIS themes."""
    colors = PanelColors(palette)
    return (
        f"QPushButton {{ background: {colors.text.name()}; color: {colors.base.name()}; border: none;"
        " border-radius: 6px; padding: 7px 14px; font-weight: 500; }"
        f" QPushButton:hover {{ background: {mix(colors.text, colors.base, 0.1).name()}; }}"
        # shadcn fades a disabled button to half its opacity.
        f" QPushButton:disabled {{ background: {mix(colors.text, colors.base, 0.5).name()}; }}"
    )


def get_modal_sidc(
    parent: QWidget | None,
    session: ScenarioSession,
    sidc: str = "",
    *,
    title: str = "Symbol picker",
    symbol_options: dict | None = None,
    inherited_options: dict | None = None,
    reinforced_status: str | None = None,
    initial_tab: int = 0,
    hide_modifiers: bool = False,
    hide_symbol_color: bool = False,
) -> dict | None:
    """``getModalSidc``: the picker as a modal dialog, None when it is dismissed. A chosen
    fill colour joins the scenario's colours (``addColorIfAbsent``). As in ORBAT Mapper
    the Custom symbol tab is always offered here."""
    dialog = SymbolPickerDialog(
        parent,
        session,
        sidc,
        title,
        symbol_options,
        inherited_options,
        reinforced_status,
        initial_tab,
        hide_modifiers,
        hide_symbol_color,
    )
    try:
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        result = dialog.result_value()
    finally:
        dialog.deleteLater()
    fill = (result.get("symbolOptions") or {}).get("fillColor")
    if fill and session.store is not None:
        session.store.add_symbol_fill_color(fill)
    return result
