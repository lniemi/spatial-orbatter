"""ORBAT Mapper's display settings that QGIS has none of its own for (the settings
slide-over's Map view, ORBAT and Time and date tabs; MapSettingsPanel.vue,
MainViewSlideOver.vue, TimeDateSettingsPanel.vue): the pointer's location over the map
and its format, the measurement unit, the symbols' sizes and labels on the map and in
the ORBAT, and how times are written. Kept in QGIS's settings for this user, as the web
app keeps them in the browser."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from qgis.core import QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsPointXY, QgsProject
from qgis.PyQt.QtCore import QObject, Qt, QTimer, pyqtSignal
from qgis.PyQt.QtGui import QColor, QFont, QFontMetrics, QPainter, QPixmap
from qgis.PyQt.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGridLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from plugin.core.settings import SpatialOrbatterSettings as Settings
from plugin.editor import symbols, time_formats
from plugin.editor.style import PanelColors, font
from plugin.scenario.exports import _hdms, _mgrs
from plugin.scenario.measurements import UNITS
from plugin.scenario.symbology import ECHELON_VALUES

if TYPE_CHECKING:
    from plugin.editor.session import ScenarioSession

COORDINATE_FORMATS = (
    ("DecimalDegrees", "DG", "Decimal degrees"),
    ("DegreeMinuteSeconds", "DMS", "Degree Minutes Seconds"),
    ("MGRS", "MGRS", "Military grid reference system"),
)
WGS84 = QgsCoordinateReferenceSystem("EPSG:4326")
#: The settings that change how units are drawn on the map or in the ORBAT.
UNIT_KEYS = frozenset(
    {
        Settings.MAP_ICON_SIZE,
        Settings.MAP_SIZE_UNITS_BY_ECHELON,
        Settings.MAP_ECHELON_SIZE_RATIOS,
        Settings.MAP_CUSTOM_ICON_SCALE,
        Settings.MAP_UNIT_LABEL_BELOW,
        Settings.MAP_LABEL_SIZE,
        Settings.MAP_WRAP_UNIT_LABELS,
        Settings.MAP_WRAP_LABEL_WIDTH,
        Settings.ORBAT_ICON_SIZE,
        Settings.ORBAT_SHORT_NAME,
        Settings.SIMPLE_STATUS_MODIFIER,
    }
)


def format_position(position: list, kind: str) -> str:
    """getCoordinateFormatFunction: the position as the pointer readout writes it."""
    lon, lat = position[0], position[1]
    if kind == "DegreeMinuteSeconds":
        return f"{_hdms('NS', lat)} {_hdms('EW', lon)}"
    if kind == "MGRS":
        try:
            code = _mgrs([lon, lat], 4)
        except ValueError:
            return ""
        east_at = len(code) - 8
        return f"{code[: east_at - 2]} {code[east_at - 2 : east_at]} {code[east_at:-4]} {code[-4:]}"
    return f"{abs(lat):.3f}° {'N' if lat >= 0 else 'S'} {abs(lon):.3f}° {'E' if lon >= 0 else 'W'}"


class DisplaySettings(QObject):
    changed = pyqtSignal()
    unitsChanged = pyqtSignal()
    timeFormatChanged = pyqtSignal()

    @property
    def show_location(self) -> bool:
        return bool(Settings.get_setting(Settings.SHOW_POINTER_LOCATION))

    @property
    def coordinate_format(self) -> str:
        return Settings.get_setting(Settings.COORDINATE_FORMAT)

    @property
    def measurement_unit(self) -> str:
        return Settings.get_setting(Settings.MEASUREMENT_UNIT)

    def set(self, key: str, value) -> None:
        Settings.set_setting(key, value)
        symbols.forget_display()
        self.changed.emit()
        if key in UNIT_KEYS:
            self.unitsChanged.emit()

    def set_time_format(self, key: str, values: dict) -> None:
        time_formats.save(key, values)
        self.timeFormatChanged.emit()


# -- the dialog ----------------------------------------------------------------------------


def _toggle(text: str, key: str, settings: DisplaySettings, name: str) -> QCheckBox:
    box = QCheckBox(text)
    box.setObjectName(name)
    box.setChecked(bool(Settings.get_setting(key)))
    box.toggled.connect(lambda on: settings.set(key, on))
    return box


def _number(text: str, key: str, settings: DisplaySettings, name: str, low: int, high: int) -> QWidget:
    """NumberInputGroup: the label over its field."""
    field = QWidget()
    layout = QVBoxLayout(field)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(4)
    layout.addWidget(QLabel(text))
    spin = QSpinBox()
    spin.setObjectName(name)
    spin.setRange(low, high)
    spin.setValue(int(Settings.get_setting(key)))
    spin.setKeyboardTracking(False)
    spin.valueChanged.connect(lambda value: settings.set(key, value))
    layout.addWidget(spin)
    return field


def _text(text: str, key: str, settings: DisplaySettings, name: str, hint: str) -> QWidget:
    """A label over a short text field."""
    field = QWidget()
    layout = QVBoxLayout(field)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(4)
    layout.addWidget(QLabel(text))
    edit = QLineEdit(str(Settings.get_setting(key) or ""))
    edit.setObjectName(name)
    edit.setPlaceholderText(hint)
    edit.setMaximumWidth(120)
    edit.editingFinished.connect(lambda: settings.set(key, edit.text().strip()))
    layout.addWidget(edit)
    return field


def _radios(parent: QWidget, layout: QVBoxLayout, heading: str, choices, key: str, settings: DisplaySettings) -> None:
    label = QLabel(heading)
    label.setFont(font(parent.font(), 13, QFont.Weight.Medium))
    label.setContentsMargins(0, 8, 0, 0)
    layout.addWidget(label)
    group = QButtonGroup(parent)
    current = Settings.get_setting(key)
    for value, text in choices:
        radio = QRadioButton(text)
        radio.setObjectName(f"Display:{key}:{value}")
        radio.setChecked(value == current)
        radio.toggled.connect(lambda on, value=value: on and settings.set(key, value))
        group.addButton(radio)
        layout.addWidget(radio)


def _subheading(parent: QWidget, text: str) -> QLabel:
    label = QLabel(text)
    label.setFont(font(parent.font(), 14, QFont.Weight.DemiBold))
    label.setContentsMargins(0, 12, 0, 0)
    return label


class EchelonSizesDialog(QDialog):
    """EchelonSizesDialog: the size each echelon draws at on the map, typed in pixels and
    kept as a ratio of the map symbol size, so that changing that size moves them all.
    Edits a draft that Apply writes to the display settings; only the rows that differ
    from the seed table are stored."""

    def __init__(self, settings: DisplaySettings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.setWindowTitle("Echelon sizes")
        self.setObjectName("EchelonSizesDialog")
        self.base = int(Settings.get_setting(Settings.MAP_ICON_SIZE))
        self.ratios = dict(symbols.echelon_ratios_setting())
        layout = QVBoxLayout(self)
        note = QLabel(
            "The size each echelon draws at on the map. A unit with a size of its own keeps it. "
            "Sizes are kept as ratios of the map symbol size."
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        base_row = QGridLayout()
        base_row.addWidget(QLabel("Map symbol size, in px"), 0, 0)
        self.base_spin = QSpinBox()
        self.base_spin.setObjectName("EchelonBaseSize")
        # The range the display settings give the map symbol size, so it shows as it is.
        self.base_spin.setRange(5, 200)
        self.base_spin.setValue(self.base)
        self.base_spin.valueChanged.connect(self._base_changed)
        base_row.addWidget(self.base_spin, 0, 1)
        layout.addLayout(base_row)
        # Biggest first, like an ORBAT read top-down; "No echelon" last.
        codes = [code for code, _text in reversed(ECHELON_VALUES) if code != symbols.NO_ECHELON]
        names = dict(ECHELON_VALUES)
        rows = [(code, names[code]) for code in codes] + [(symbols.NO_ECHELON, "No echelon")]
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        self.spins: dict[str, QSpinBox] = {}
        self.ratio_labels: dict[str, QLabel] = {}
        ratio = self.devicePixelRatioF()
        half = (len(rows) + 1) // 2
        for position, (code, name) in enumerate(rows):
            row, column = position % half, (position // half) * 4
            picture = QLabel()
            # A friendly infantry unit of that echelon, as the web app's line-up shows it.
            pixmap = symbols.symbol_pixmap("10031000" + code + "1211000000", {"size": 16, "outlineWidth": 4}, ratio)
            if pixmap is not None:
                picture.setPixmap(pixmap)
            grid.addWidget(picture, row, column)
            grid.addWidget(QLabel(name), row, column + 1)
            spin = QSpinBox()
            spin.setObjectName(f"EchelonSize:{code}")
            # From the least an echelon draws at to twice the largest map symbol size.
            spin.setRange(symbols.MIN_ECHELON_SIZE_PX, 2 * symbols.MAX_MAP_SYMBOL_SIZE)
            spin.setSuffix(" px")
            spin.valueChanged.connect(lambda value, c=code: self._size_changed(c, value))
            grid.addWidget(spin, row, column + 2)
            label = QLabel()
            label.setStyleSheet("color: gray;")
            grid.addWidget(label, row, column + 3)
            self.spins[code], self.ratio_labels[code] = spin, label
        layout.addLayout(grid)
        buttons = QDialogButtonBox()
        reset = buttons.addButton("Reset sizes", QDialogButtonBox.ButtonRole.ResetRole)
        reset.setObjectName("EchelonSizesReset")
        reset.clicked.connect(self._reset)
        buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        apply = buttons.addButton("Apply", QDialogButtonBox.ButtonRole.AcceptRole)
        apply.setObjectName("EchelonSizesApply")
        buttons.accepted.connect(self._apply)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._show_sizes()

    def _show_sizes(self) -> None:
        for code, spin in self.spins.items():
            value = symbols.echelon_ratio(self.ratios, code)
            spin.blockSignals(True)
            spin.setValue(symbols.size_for_ratio(value, self.base))
            spin.blockSignals(False)
            self.ratio_labels[code].setText(f"×{value:.2f}".rstrip("0").rstrip("."))

    def _base_changed(self, value: int) -> None:
        self.base = value
        self._show_sizes()

    def _size_changed(self, code: str, pixels: int) -> None:
        # ratioForSize: enough places that the typed size comes back as itself.
        self.ratios[code] = round(pixels / self.base * 1000) / 1000
        self.ratio_labels[code].setText(f"×{self.ratios[code]:.2f}".rstrip("0").rstrip("."))

    def _reset(self) -> None:
        self.ratios = {}
        self._show_sizes()

    def _apply(self) -> None:
        changed = {
            code: value
            for code, value in self.ratios.items()
            if abs(value - symbols.SEED_ECHELON_RATIOS.get(code, 1)) > 1e-9
        }
        self.settings.set(Settings.MAP_ECHELON_SIZE_RATIOS, json.dumps(changed, sort_keys=True))
        if self.base != int(Settings.get_setting(Settings.MAP_ICON_SIZE)):
            self.settings.set(Settings.MAP_ICON_SIZE, self.base)
        self.accept()


class MapSettingsTab(QWidget):
    """MapSettingsPanel, less the panels and scale line QGIS shows on its own, plus the
    main menu's day/night terminator."""

    def __init__(self, settings: DisplaySettings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)
        layout.addWidget(
            _toggle("Show location of mouse cursor", Settings.SHOW_POINTER_LOCATION, settings, "DisplayShowLocation")
        )
        layout.addWidget(
            _toggle(
                "Show scenario feature tooltip", Settings.SHOW_FEATURE_TOOLTIP, settings, "DisplayShowFeatureTooltip"
            )
        )
        # The web app's Feature tooltip language: with a code such as "en" the tooltip shows
        # a feature's "name:en" tag when it has one.
        layout.addWidget(
            _text(
                "Feature tooltip language",
                Settings.FEATURE_TOOLTIP_LANGUAGE,
                settings,
                "DisplayFeatureTooltipLanguage",
                "en, fi, …",
            )
        )
        layout.addWidget(
            _toggle("Show day/night terminator", Settings.SHOW_DAY_NIGHT_TERMINATOR, settings, "DisplayDayNight")
        )
        layout.addWidget(_subheading(self, "Map unit symbol settings"))
        base_size = _number("Map symbol size", Settings.MAP_ICON_SIZE, settings, "DisplayMapIconSize", 5, 200)
        layout.addWidget(base_size)
        # The web app's Labs switch: a unit without a size of its own takes its echelon's
        # ratio of the map symbol size, a brigade drawn larger than a company.
        by_echelon = _toggle(
            "Size units by echelon", Settings.MAP_SIZE_UNITS_BY_ECHELON, settings, "DisplaySizeByEchelon"
        )
        layout.addWidget(by_echelon)
        sizes = QPushButton("Echelon sizes…")
        sizes.setObjectName("DisplayEchelonSizes")
        sizes.setEnabled(by_echelon.isChecked())
        by_echelon.toggled.connect(sizes.setEnabled)

        def edit_sizes() -> None:
            dialog = EchelonSizesDialog(settings, self)
            dialog.exec()
            dialog.deleteLater()
            # Apply can change the map symbol size too: the field above says so.
            spin = base_size.findChild(QSpinBox)
            spin.blockSignals(True)
            spin.setValue(int(Settings.get_setting(Settings.MAP_ICON_SIZE)))
            spin.blockSignals(False)

        sizes.clicked.connect(edit_sizes)
        layout.addWidget(sizes, 0, Qt.AlignmentFlag.AlignLeft)
        below = _toggle(
            "Show map unit labels below icons", Settings.MAP_UNIT_LABEL_BELOW, settings, "DisplayUnitLabelBelow"
        )
        layout.addWidget(below)
        labels = QWidget()
        rows = QVBoxLayout(labels)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(10)
        rows.addWidget(
            _number("Unit label font size(px)", Settings.MAP_LABEL_SIZE, settings, "DisplayLabelSize", 6, 72)
        )
        rows.addWidget(_toggle("Wrap long unit labels", Settings.MAP_WRAP_UNIT_LABELS, settings, "DisplayWrapLabels"))
        rows.addWidget(_number("Label wrap width", Settings.MAP_WRAP_LABEL_WIDTH, settings, "DisplayWrapWidth", 4, 100))
        labels.setVisible(below.isChecked())
        below.toggled.connect(labels.setVisible)
        layout.addWidget(labels)
        _radios(
            self,
            layout,
            "Coordinate format",
            [(value, f"{name} — {description}") for value, name, description in COORDINATE_FORMATS],
            Settings.COORDINATE_FORMAT,
            settings,
        )
        _radios(self, layout, "Measurement unit", list(UNITS), Settings.MEASUREMENT_UNIT, settings)
        layout.addStretch(1)


class SymbolSettingsTab(QWidget):
    """The slide-over's ORBAT tab: the symbols' sizes and the ORBAT's names."""

    def __init__(self, settings: DisplaySettings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)
        layout.addWidget(_number("Map symbol size", Settings.MAP_ICON_SIZE, settings, "SymbolsMapIconSize", 5, 200))
        layout.addWidget(
            _number("ORBAT symbol size", Settings.ORBAT_ICON_SIZE, settings, "SymbolsOrbatIconSize", 8, 60)
        )
        layout.addWidget(
            _toggle("Use short names in ORBAT", Settings.ORBAT_SHORT_NAME, settings, "SymbolsOrbatShortName")
        )
        layout.addWidget(
            _toggle(
                "Use simple status modifier", Settings.SIMPLE_STATUS_MODIFIER, settings, "SymbolsSimpleStatusModifier"
            )
        )
        layout.addStretch(1)


class _TimeFormatEditor(QWidget):
    """TimeDateSettingsDetails: one formatter's settings, with a sample of its output."""

    def __init__(self, key: str, settings: DisplaySettings, session: ScenarioSession, parent: QWidget | None = None):
        super().__init__(parent)
        self.key = key
        self.settings = settings
        self.session = session
        self.values = time_formats.load(key)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        group = QButtonGroup(self)
        for value, name in time_formats.TIME_FORMATS:
            radio = QRadioButton(name)
            radio.setObjectName(f"TimeFormat:{key}:{value}")
            radio.setChecked(self.values["timeFormat"] == value)
            radio.toggled.connect(lambda on, value=value: on and self._set("timeFormat", value))
            group.addButton(radio)
            layout.addWidget(radio)
        self.local = QWidget()
        local = QVBoxLayout(self.local)
        local.setContentsMargins(0, 4, 0, 0)
        local.setSpacing(4)
        local.addWidget(QLabel("Language"))
        local.addWidget(self._combo("locale", time_formats.LANGUAGES))
        note = QLabel("Default locale is English (en-US)")
        note.setFont(font(self.font(), 12))
        note.setStyleSheet(f"color: {PanelColors(self.palette()).muted_text.name()};")
        local.addWidget(note)
        styles = QGridLayout()
        styles.setContentsMargins(0, 8, 0, 0)
        styles.addWidget(QLabel("Date style"), 0, 0)
        styles.addWidget(QLabel("Time style"), 0, 1)
        styles.addWidget(self._combo("dateStyle", time_formats.STYLES), 1, 0)
        styles.addWidget(self._combo("timeStyle", time_formats.STYLES), 1, 1)
        local.addLayout(styles)
        self.local.setVisible(self.values["timeFormat"] == "local")
        layout.addWidget(self.local)
        preview = QLabel("Preview:")
        preview.setFont(font(self.font(), 13, QFont.Weight.DemiBold))
        layout.addWidget(preview)
        self.sample = QLabel()
        self.sample.setObjectName(f"TimePreview:{key}")
        layout.addWidget(self.sample)
        self._show_sample()

    def _combo(self, field: str, choices) -> QComboBox:
        combo = QComboBox()
        combo.setObjectName(f"TimeFormat:{self.key}:{field}")
        for value, name in choices:
            combo.addItem(name, value)
        combo.setCurrentIndex(max(0, combo.findData(self.values.get(field) or "")))
        combo.currentIndexChanged.connect(lambda index: self._set(field, combo.itemData(index)))
        return combo

    def _set(self, field: str, value) -> None:
        self.values[field] = value
        self.local.setVisible(self.values["timeFormat"] == "local")
        self.settings.set_time_format(self.key, self.values)
        self._show_sample()

    def _show_sample(self) -> None:
        if not self.session.is_open:
            self.sample.setText("")
            return
        style = "short" if self.key == Settings.TRACK_TIME_FORMAT else "medium"
        self.sample.setText(self.session.format_time(self.session.store.state.current_time, style))


class TimeDateSettingsTab(QWidget):
    """TimeDateSettingsPanel: the scenario's format and the map's."""

    def __init__(self, settings: DisplaySettings, session: ScenarioSession, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)
        description = QLabel("Choose how you want to format the scenario's time and date.")
        description.setWordWrap(True)
        description.setStyleSheet(f"color: {PanelColors(self.palette()).muted_text.name()};")
        layout.addWidget(description)
        for heading, key in (
            ("Scenario datetime format", Settings.SCENARIO_TIME_FORMAT),
            ("Map format", Settings.TRACK_TIME_FORMAT),
        ):
            layout.addWidget(_subheading(self, heading))
            layout.addWidget(_TimeFormatEditor(key, settings, session))
        layout.addStretch(1)


class SettingsDialog(QDialog):
    """MainViewSlideOver: the settings in tabs (its Map layers tab is QGIS's layer panel)."""

    def __init__(self, settings: DisplaySettings, session: ScenarioSession, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setObjectName("SpatialOrbatterSettings")
        self.resize(440, 660)
        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        tabs.setObjectName("SettingsTabs")
        for title, page in (
            ("Map view", MapSettingsTab(settings)),
            ("ORBAT", SymbolSettingsTab(settings)),
            ("Time and date", TimeDateSettingsTab(settings, session)),
        ):
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setWidget(page)
            tabs.addTab(scroll, title)
        layout.addWidget(tabs, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class PointerLocation(QWidget):
    """The pointer's location at the map's bottom left, as the web app's location control
    shows it, following the pointer at most every 16 ms."""

    def __init__(self, canvas, settings: DisplaySettings) -> None:
        super().__init__(canvas)
        self.canvas = canvas
        self.settings = settings
        self._text = ""
        self._picture: QPixmap | None = None
        self._position: list | None = None
        self._font = font(self.font(), 12)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._refresh)
        canvas.xyCoordinates.connect(self._on_pointer)
        settings.changed.connect(self._refresh)
        self.hide()

    def _on_pointer(self, point: QgsPointXY) -> None:
        to_wgs84 = QgsCoordinateTransform(self.canvas.mapSettings().destinationCrs(), WGS84, QgsProject.instance())
        position = to_wgs84.transform(point)
        self._position = [position.x(), position.y()]
        if not self._timer.isActive():
            self._timer.start()

    def _refresh(self) -> None:
        if not self.settings.show_location or self._position is None:
            self.hide()
            return
        self._text = format_position(self._position, self.settings.coordinate_format)
        if not self._text:
            self.hide()
            return
        metrics = QFontMetrics(self._font)
        self.resize(metrics.horizontalAdvance(self._text) + 12, metrics.height() + 6)
        self.move(8, self.canvas.height() - self.height() - 8)
        self._picture = None
        self.show()
        self.raise_()
        self.update()

    def paintEvent(self, event) -> None:
        # Drawn once per text and blitted after: the map under this is repainted on every
        # frame of playback and this with it, and drawing text then waits on Qt's font
        # lock whenever the map is rendering (font_lock.py).
        if self._picture is None:
            ratio = self.devicePixelRatioF()
            self._picture = QPixmap(round(self.width() * ratio), round(self.height() * ratio))
            self._picture.setDevicePixelRatio(ratio)
            self._picture.fill(Qt.GlobalColor.transparent)
            painter = QPainter(self._picture)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, 200))
            painter.drawRoundedRect(self.rect(), 4, 4)
            painter.setFont(self._font)
            painter.setPen(QColor("#1f2937"))
            painter.drawText(self.rect().adjusted(6, 0, -6, 0), Qt.AlignmentFlag.AlignVCenter, self._text)
            painter.end()
        painter = QPainter(self)
        painter.drawPixmap(0, 0, self._picture)
        painter.end()
