"""A small dialog for picking a scenario time, in the scenario's own time zone."""

from __future__ import annotations

from typing import TYPE_CHECKING

from qgis.PyQt.QtCore import QDateTime
from qgis.PyQt.QtWidgets import QDateTimeEdit, QDialog, QDialogButtonBox, QLabel, QVBoxLayout, QWidget

if TYPE_CHECKING:
    from plugin.editor.session import ScenarioSession


def ask_time(parent: QWidget, session: ScenarioSession, title: str, timestamp: int) -> int | None:
    """The chosen time in epoch milliseconds, or None when cancelled.

    The editor shows wall-clock time in the scenario's zone; the zone turns it back into
    an instant, so a scenario set in the Falklands is edited in Falklands time.
    """
    zone = session.time_zone()
    shown = session.scenario_datetime(timestamp)
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    layout = QVBoxLayout(dialog)
    layout.addWidget(QLabel(f"Time zone: {bytes(zone.id()).decode()}"))
    edit = QDateTimeEdit(QDateTime(shown.date(), shown.time()))
    edit.setDisplayFormat("yyyy-MM-dd HH:mm")
    edit.setCalendarPopup(True)
    layout.addWidget(edit)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    chosen = edit.dateTime()
    return QDateTime(chosen.date(), chosen.time(), zone).toMSecsSinceEpoch()
