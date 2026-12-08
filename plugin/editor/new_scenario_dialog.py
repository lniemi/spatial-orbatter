"""ORBAT Mapper's Create new scenario page (NewScenarioView.vue) as a dialog: name and
description, the initial ORBAT (sides with their identity and root units with a main
icon and echelon, or none yet), the start time and time zone, the symbology standard.
Everything can be changed later, as the page says."""

from __future__ import annotations

from typing import TYPE_CHECKING

from qgis.PyQt.QtCore import QDate, QDateTime, Qt, QTime, QTimeZone
from qgis.PyQt.QtGui import QFont
from qgis.PyQt.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from plugin.editor import symbols
from plugin.editor.style import PanelColors, font
from plugin.editor.symbol_picker import STANDARD_NAMES
from plugin.scenario import codec
from plugin.scenario.symbology import ECHELON_VALUES, STANDARD_IDENTITY_VALUES

if TYPE_CHECKING:
    from plugin.editor.session import ScenarioSession

#: The page's main icons for a root unit.
ICONS = (
    ("000000", "Unspecified"),
    ("110000", "Command and Control"),
    ("121100", "Infantry"),
    ("121000", "Combined Arms"),
    ("121102", "Mechanized"),
    ("130300", "Artillery"),
    ("120500", "Armor"),
    ("160600", "Combat Service Support"),
)
DEFAULT_UNIT = {"name": "HQ", "echelon": "18", "icon": "121100"}
ADDED_UNIT = {"name": "HQ", "echelon": "18", "icon": "121000"}


def unit_sidc(identity: str, echelon: str, icon: str) -> str:
    return "100" + identity + "10" + "00" + echelon + icon + "0000"


class _RootUnitRow(QWidget):
    def __init__(self, unit: dict, side: _SideCard) -> None:
        super().__init__()
        self.side = side
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 4, 0, 4)
        self.name = QLineEdit(unit["name"])
        self.name.setObjectName("NewScenarioRootUnitName")
        grid.addWidget(QLabel("Root unit name"), 0, 0)
        grid.addWidget(self.name, 1, 0)
        self.preview = QLabel()
        self.preview.setFixedSize(40, 40)
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        grid.addWidget(self.preview, 1, 1)
        self.icon = QComboBox()
        for code, text in ICONS:
            self.icon.addItem(text, code)
        self.icon.setCurrentIndex([code for code, _text in ICONS].index(unit["icon"]))
        grid.addWidget(QLabel("Main icon"), 2, 0)
        grid.addWidget(self.icon, 3, 0)
        self.echelon = QComboBox()
        for code, text in ECHELON_VALUES:
            self.echelon.addItem(text, code)
        self.echelon.setCurrentIndex([code for code, _text in ECHELON_VALUES].index(unit["echelon"]))
        grid.addWidget(QLabel("Echelon"), 2, 1)
        grid.addWidget(self.echelon, 3, 1)
        self.icon.currentIndexChanged.connect(lambda _index: self.refresh())
        self.echelon.currentIndexChanged.connect(lambda _index: self.refresh())
        self.refresh()

    def values(self) -> dict:
        return {"name": self.name.text(), "echelon": self.echelon.currentData(), "icon": self.icon.currentData()}

    def refresh(self) -> None:
        sidc = unit_sidc(self.side.identity.currentData(), self.echelon.currentData(), self.icon.currentData())
        pixmap = symbols.symbol_pixmap(sidc, {"size": 32, "outlineWidth": 8}, self.devicePixelRatioF())
        if pixmap is not None:
            self.preview.setPixmap(pixmap)


class _SideCard(QFrame):
    def __init__(self, name: str, identity: str, units: list[dict], colors: PanelColors) -> None:
        super().__init__()
        self.setFrameShape(QFrame.Shape.StyledPanel)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        top = QGridLayout()
        top.addWidget(QLabel("Side name"), 0, 0)
        self.name = QLineEdit(name)
        self.name.setObjectName("NewScenarioSideName")
        top.addWidget(self.name, 1, 0)
        top.addWidget(QLabel("Standard identity"), 0, 1)
        self.identity = QComboBox()
        for code, text in STANDARD_IDENTITY_VALUES:
            self.identity.addItem(text, code)
        self.identity.setCurrentIndex([code for code, _text in STANDARD_IDENTITY_VALUES].index(identity))
        top.addWidget(self.identity, 1, 1)
        layout.addLayout(top)
        heading = QLabel("Root units")
        heading.setFont(font(self.font(), 12, QFont.Weight.Medium))
        heading.setStyleSheet(f"color: {colors.muted_text.name()};")
        layout.addWidget(heading)
        self.units_box = QVBoxLayout()
        layout.addLayout(self.units_box)
        self.rows: list[_RootUnitRow] = []
        for unit in units:
            self._add_unit(unit)
        note = QLabel("Don't worry if you can't find the right icon. You can change it later.")
        note.setFont(font(self.font(), 12))
        note.setStyleSheet(f"color: {colors.muted_text.name()};")
        layout.addWidget(note)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        remove = QPushButton("Remove unit")
        remove.setFlat(True)
        remove.clicked.connect(self._remove_unit)
        buttons.addWidget(remove)
        add = QPushButton("+ Add root unit")
        add.setFlat(True)
        add.clicked.connect(lambda: self._add_unit(ADDED_UNIT))
        buttons.addWidget(add)
        layout.addLayout(buttons)
        self.identity.currentIndexChanged.connect(lambda _index: [row.refresh() for row in self.rows])

    def _add_unit(self, unit: dict) -> None:
        row = _RootUnitRow(unit, self)
        self.rows.append(row)
        self.units_box.addWidget(row)

    def _remove_unit(self) -> None:
        if self.rows:
            row = self.rows.pop()
            self.units_box.removeWidget(row)
            row.deleteLater()

    def values(self) -> dict:
        return {
            "name": self.name.text(),
            "standardIdentity": self.identity.currentData(),
            "units": [row.values() for row in self.rows],
        }


class NewScenarioDialog(QDialog):
    def __init__(self, session: ScenarioSession, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Create new scenario")
        self.setObjectName("SpatialOrbatterNewScenario")
        self.resize(640, 760)
        self.scenario: dict | None = None
        colors = PanelColors(self.palette())
        outer = QVBoxLayout(self)
        intro = QLabel(
            "Here you can provide some initial data for your scenario if you want. You can always change "
            "these settings later."
        )
        intro.setWordWrap(True)
        outer.addWidget(intro)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setSpacing(12)

        layout.addWidget(self._heading("Basic scenario info", colors))
        layout.addWidget(QLabel("Name"))
        self.name = QLineEdit("New scenario")
        self.name.setObjectName("NewScenarioName")
        layout.addWidget(self.name)
        layout.addWidget(QLabel("Description"))
        self.description = QPlainTextEdit()
        self.description.setObjectName("NewScenarioDescription")
        self.description.setPlaceholderText("Use markdown syntax for formatting")
        self.description.setFixedHeight(80)
        layout.addWidget(self.description)

        layout.addWidget(self._heading("Initial ORBAT", colors))
        self.later = QCheckBox("Add sides and root units later")
        self.later.setObjectName("NewScenarioLater")
        layout.addWidget(self.later)
        self.sides_box = QVBoxLayout()
        self.sides_box.setSpacing(8)
        layout.addLayout(self.sides_box)
        self.sides: list[_SideCard] = []
        self.colors = colors
        for name, identity in (("Side 1", "3"), ("Side 2", "6")):
            self._add_side(name, identity, [DEFAULT_UNIT])
        side_buttons = QHBoxLayout()
        side_buttons.addStretch(1)
        remove_side = QPushButton("Remove side")
        remove_side.setFlat(True)
        remove_side.clicked.connect(self._remove_side)
        side_buttons.addWidget(remove_side)
        add_side = QPushButton("+ Add side")
        add_side.setFlat(True)
        add_side.clicked.connect(lambda: self._add_side("Side", "3", [ADDED_UNIT]))
        side_buttons.addWidget(add_side)
        layout.addLayout(side_buttons)
        self.later.toggled.connect(self._sync_later)

        layout.addWidget(self._heading("Scenario start time", colors))
        layout.addWidget(QLabel("Time zone"))
        self.zone = QComboBox()
        self.zone.setObjectName("NewScenarioTimeZone")
        self.zone.addItems(sorted(bytes(zone).decode() for zone in QTimeZone.availableTimeZoneIds()))
        system_zone = bytes(QTimeZone.systemTimeZoneId()).decode()
        self.zone.setCurrentText(system_zone if self.zone.findText(system_zone) >= 0 else "UTC")
        layout.addWidget(self.zone)
        now = QDateTime.currentDateTime()
        clock = QGridLayout()
        self.fields: dict[str, QSpinBox] = {}
        for column, (key, label, low, high, value) in enumerate(
            (
                ("year", "Year", 1, 9999, now.date().year()),
                ("month", "Month", 1, 12, now.date().month()),
                ("day", "Day", 1, 31, now.date().day()),
                ("hour", "Hour", 0, 23, 12),
                ("minute", "Minute", 0, 59, 0),
            )
        ):
            clock.addWidget(QLabel(label), 0, column)
            box = QSpinBox()
            box.setObjectName(f"NewScenario:{key}")
            box.setRange(low, high)
            box.setValue(value)
            box.valueChanged.connect(lambda _value: self._sync_time())
            clock.addWidget(box, 1, column)
            self.fields[key] = box
        layout.addLayout(clock)
        self.time_text = QLabel()
        self.time_text.setFont(QFont("monospace"))
        self.time_text.setStyleSheet(f"color: {colors.muted_text.name()};")
        layout.addWidget(self.time_text)
        self.zone.currentTextChanged.connect(lambda _text: self._sync_time())

        layout.addWidget(self._heading("Symbology standard", colors))
        self.standards = QButtonGroup(self)
        for code, text in STANDARD_NAMES.items():
            radio = QRadioButton(text)
            radio.setObjectName(f"NewScenarioStandard:{code}")
            radio.setChecked(code == "app6d")
            self.standards.addButton(radio)
            radio.setProperty("code", code)
            layout.addWidget(radio)
        layout.addStretch(1)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        create = buttons.addButton("Create scenario", QDialogButtonBox.ButtonRole.AcceptRole)
        create.setObjectName("NewScenarioCreate")
        create.setDefault(True)
        buttons.accepted.connect(self._create)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)
        self._sync_time()

    def _heading(self, text: str, colors: PanelColors) -> QLabel:
        label = QLabel(text)
        label.setFont(font(self.font(), 15, QFont.Weight.DemiBold))
        label.setContentsMargins(0, 12, 0, 0)
        return label

    def _add_side(self, name: str, identity: str, units: list[dict]) -> None:
        card = _SideCard(name, identity, units, self.colors)
        self.sides.append(card)
        self.sides_box.addWidget(card)

    def _remove_side(self) -> None:
        if self.sides:
            card = self.sides.pop()
            self.sides_box.removeWidget(card)
            card.deleteLater()

    def _sync_later(self, later: bool) -> None:
        for card in self.sides:
            card.setVisible(not later)

    def start_time(self) -> QDateTime:
        fields = {key: box.value() for key, box in self.fields.items()}
        date = QDate(
            fields["year"], fields["month"], min(fields["day"], QDate(fields["year"], fields["month"], 1).daysInMonth())
        )
        zone = QTimeZone(self.zone.currentText().encode())
        return QDateTime(date, QTime(fields["hour"], fields["minute"]), zone if zone.isValid() else QTimeZone(b"UTC"))

    def _sync_time(self) -> None:
        self.time_text.setText(self.start_time().toString(Qt.DateFormat.ISODate))

    def _create(self) -> None:
        """The scenario file the page builds: sides with a Units group holding the root
        units, the start time, the Features layer an empty scenario has."""
        standard = next((button.property("code") for button in self.standards.buttons() if button.isChecked()), "app6d")
        zone = self.zone.currentText()
        scenario = codec.empty_scenario(time_zone=zone, symbology_standard=standard)
        scenario["name"] = self.name.text()
        scenario["description"] = self.description.toPlainText()
        scenario["startTime"] = self.start_time().toMSecsSinceEpoch()
        if not self.later.isChecked():
            for card in self.sides:
                side = card.values()
                units = [
                    {
                        "id": codec.new_id(),
                        "name": unit["name"] or "test",
                        "sidc": unit_sidc(side["standardIdentity"], unit["echelon"] or "00", unit["icon"] or "000000"),
                        "subUnits": [],
                    }
                    for unit in side["units"]
                ]
                scenario["sides"].append(
                    {
                        "id": codec.new_id(),
                        "name": side["name"],
                        "standardIdentity": side["standardIdentity"],
                        "symbolOptions": {},
                        "groups": [{"id": codec.new_id(), "name": "Units", "subUnits": units}],
                    }
                )
        self.scenario = scenario
        self.accept()
