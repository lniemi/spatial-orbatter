"""ORBAT Mapper's ControlMeasureDefaultsPopover: the draw toolbar's styling of the next
control measures, or of the picked ones.

With no control measure picked it holds what a new measure of the last kind drawn is
born with, for this QGIS session. With some picked it styles them together: a field
changed on the first reaches each of them as that one change, in one undo step, and the
defaults take it too. Style, the doctrinal choices and Reset size, as on the web.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qgis.PyQt.QtCore import QPoint, Qt
from qgis.PyQt.QtGui import QFont
from qgis.PyQt.QtWidgets import QFrame, QLabel, QVBoxLayout, QWidget

from plugin.editor.control_measure_details import map_resolution
from plugin.editor.control_measure_draw import last_kind
from plugin.editor.control_measure_style import ControlMeasureStyleTab
from plugin.editor.style import font
from plugin.scenario import control_measures

if TYPE_CHECKING:
    from plugin.editor.control_measure_draw import ControlMeasureDrawTool
    from plugin.editor.session import ScenarioSession

WIDTH = 340


def merge_changed(base: dict | None, before: dict | None, after: dict) -> dict:
    """mergeChanged: ``base`` with what changed from ``before`` to ``after``, a key gone
    from ``after`` removed."""
    merged = dict(base or {})
    before = before or {}
    for key in {*before, *after}:
        if key in before and key in after and before[key] == after[key]:
            continue
        if key not in after:
            merged.pop(key, None)
        else:
            merged[key] = after[key]
    return merged


class ControlMeasureDefaults(QFrame):
    """The popover, shown under its button and closed by a click outside it."""

    def __init__(self, session: ScenarioSession, tool: ControlMeasureDrawTool, parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.WindowType.Popup)
        self.setObjectName("ControlMeasureDefaults")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setFixedWidth(WIDTH)
        self.session = session
        self.tool = tool
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(16, 16, 16, 16)
        session.changed.connect(lambda _changes: self.isVisible() and self.rebuild())

    def picked(self) -> list[dict]:
        """The picked control measures, when every picked item is one."""
        store = self.session.store
        if store is None:
            return []
        items = [store.state.layer_item_map.get(each) for each in self.session.selected_feature_ids]
        return items if items and all(map(control_measures.is_control_measure, items)) else []

    def open_below(self, anchor: QWidget) -> None:
        self.rebuild()
        self.move(anchor.mapToGlobal(QPoint(0, anchor.height())))
        self.show()

    def rebuild(self) -> None:
        while self.body.count():
            item = self.body.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        picked = self.picked()
        header = QLabel(
            ("Selected control measure" if len(picked) == 1 else f"{len(picked)} selected control measures")
            if picked
            else "New control measures"
        )
        header.setFont(font(self.font(), 14, QFont.Weight.Bold))
        self.body.addWidget(header)
        if picked:
            primary = picked[0]
            source = {**primary, "options": control_measures.projection_inputs(primary).get("options")}
        else:
            source = {**self.tool.defaults, "id": "", "graphicKind": last_kind()}
        tab = ControlMeasureStyleTab(
            source,
            False,
            self._write,
            map_resolution,
            {},
            extended=False,
            doctrinal=True,
            note=None if picked else "These settings apply to new graphics of this kind.",
            kinds=[each["graphicKind"] for each in picked] or None,
        )
        self.body.addWidget(tab)
        self.adjustSize()

    def _write(self, data: dict) -> None:
        """updateSettings: the defaults, and the picked measures when there are some."""
        picked = self.picked()
        defaults = self.tool.defaults
        if not picked:
            self.tool.defaults = {**defaults, **data}
            self.rebuild()
            return
        primary = picked[0]
        primary_options = control_measures.projection_inputs(primary).get("options")
        sticky = dict(data)
        if "style" in data:
            sticky["style"] = merge_changed(defaults.get("style"), primary.get("style"), data["style"])
        if "options" in data:
            sticky["options"] = merge_changed(defaults.get("options"), primary_options, data["options"])
        self.tool.defaults = {**defaults, **sticky}
        store = self.session.store
        with store.transaction("Update feature"):
            for measure in picked:
                update = dict(data)
                if "style" in data:
                    update["style"] = merge_changed(measure.get("style"), primary.get("style"), data["style"])
                if "options" in data:
                    options = control_measures.projection_inputs(measure).get("options")
                    update["options"] = merge_changed(options, primary_options, data["options"])
                store.update_control_measure(measure["id"], update)
