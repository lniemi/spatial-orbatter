"""ORBAT Mapper's keyboard shortcuts (components/keyboardShortcuts.ts), and its "?"
dialog listing them.

The web app's hotkeys work wherever the focus is, except in a text field. Here they
work while the focus is in the editor's own widgets, the map canvas included, and not
in a text field: an application-wide event filter catches the keys before QGIS's own
shortcuts and the focused widget see them.
"""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING

from qgis.PyQt.QtCore import QEvent, QObject, Qt
from qgis.PyQt.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QKeySequenceEdit,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QScrollArea,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from plugin.editor.style import PanelColors, font

if TYPE_CHECKING:
    from plugin.editor.editor import ScenarioEditor

#: mapEditModeShortcuts: (category, [(description, [each way to press it, as its keys])]).
SHORTCUTS: list[tuple[str, list[tuple[str, list[list[str]]]]]] = [
    (
        "Generic",
        [
            ("Show this help dialog", [["?"]]),
            ("Open search", [["ctrl", "k"], ["s"]]),
            ("Undo", [["ctrl", "z"]]),
            ("Redo", [["ctrl", "shift", "z"], ["ctrl", "y"]]),
        ],
    ),
    (
        "Unit editing and manipulation",
        [
            ("Delete selected units", [["del"]]),
            ("Create subordinate unit", [["c"]]),
            ("Edit active unit", [["e"]]),
            ("Duplicate unit", [["d"]]),
            ("Zoom to unit", [["z"]]),
            ("Pan to unit", [["p"]]),
            ("Toggle move unit/feature mode", [["m"]]),
            ("Locate unit in the ORBAT", [["l"]]),
        ],
    ),
    (
        "Unit track editing",
        [
            ("Add waypoint for the selected units", [["ctrl", "click"]]),
            ("Delete a waypoint or via point", [["alt", "click"]]),
            ("Move a waypoint or via point", [["drag"]]),
            ("Add a via point (drag a midpoint handle)", [["drag"]]),
        ],
    ),
    (
        "Time manipulation",
        [
            ("Set scenario time", [["t"]]),
            ("Play/pause", [["alt", "p"], ["k"]]),
            ("Increase playback speed", [[">"]]),
            ("Decrease playback speed", [["<"]]),
        ],
    ),
]

TEXT_WIDGETS = (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox, QKeySequenceEdit)


class EditorShortcuts(QObject):
    def __init__(self, editor: ScenarioEditor) -> None:
        super().__init__(editor)
        self.editor = editor
        # The filter sits on the widget that has the focus, which is where key presses
        # go first, and moves with it. An application-wide filter would do the same but
        # is handed every object that gets an event, and Ubuntu 24.04's bindings (sip
        # 6.7) crash QGIS converting some of them for Python.
        self._watched = None
        QApplication.instance().focusChanged.connect(self._follow_focus)
        self._follow_focus(None, QApplication.focusWidget())

    def _follow_focus(self, _old, new) -> None:
        if self._watched is not None:
            with contextlib.suppress(RuntimeError):  # the widget is gone
                self._watched.removeEventFilter(self)
        self._watched = new
        if new is not None:
            new.installEventFilter(self)

    def dispose(self) -> None:
        with contextlib.suppress(TypeError, RuntimeError):
            QApplication.instance().focusChanged.disconnect(self._follow_focus)
        self._follow_focus(None, None)

    def eventFilter(self, watched, event) -> bool:
        kind = event.type()
        if kind not in (QEvent.Type.KeyPress, QEvent.Type.ShortcutOverride):
            return False
        if not self.editor.session.is_open or not self._in_scope():
            return False
        handler = self._handler(event)
        if handler is None:
            return False
        # Accepting the override keeps QGIS's own shortcut for the key from firing and
        # brings the key press here.
        event.accept()
        if kind == QEvent.Type.KeyPress:
            handler()
        return True

    def _in_scope(self) -> bool:
        """The focus is in the editor's widgets or on the map, and not in a text field."""
        widget = QApplication.focusWidget()
        if widget is None or isinstance(widget, TEXT_WIDGETS):
            return False
        if isinstance(widget, QComboBox) and widget.isEditable():
            return False
        editor = self.editor
        homes = (editor.iface.mapCanvas(), editor.orbat_dock, editor.details_dock, editor.timeline_dock, editor.toolbar)
        while widget is not None:
            if widget in homes:
                return True
            widget = widget.parentWidget()
        return False

    def _handler(self, event):
        editor = self.editor
        session = editor.session
        key, text = event.key(), event.text()
        modifiers = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        ctrl, shift, alt = (
            Qt.KeyboardModifier.ControlModifier,
            Qt.KeyboardModifier.ShiftModifier,
            Qt.KeyboardModifier.AltModifier,
        )
        if modifiers == ctrl and key == Qt.Key.Key_Z:
            return session.store.undo
        if (modifiers == ctrl | shift and key == Qt.Key.Key_Z) or (modifiers == ctrl and key == Qt.Key.Key_Y):
            return session.store.redo
        if modifiers == ctrl and key == Qt.Key.Key_K:
            return editor.open_search
        if modifiers == ctrl and key == Qt.Key.Key_C:
            return editor.copy_units
        if modifiers == ctrl and key == Qt.Key.Key_V:
            return editor.paste_clipboard
        if modifiers == alt and key == Qt.Key.Key_P:
            return editor.playback.toggle
        if text == "?":
            return editor.show_shortcuts
        if text == ">":
            return editor.playback.faster
        if text == "<":
            return editor.playback.slower
        if modifiers not in (Qt.KeyboardModifier.NoModifier, shift):
            return None
        selected = list(session.selected_unit_ids)
        active = session.active_unit_id
        if key == Qt.Key.Key_S:
            return editor.open_search
        if key == Qt.Key.Key_K:
            return editor.playback.toggle
        if key == Qt.Key.Key_T:
            return editor._set_time
        if key == Qt.Key.Key_M:
            tool = editor.map_tool
            return lambda: tool.set_mode("select" if tool.mode == "move" else "move")
        if key == Qt.Key.Key_C and active:
            return lambda: session.store.create_subordinate_unit(active)
        if key == Qt.Key.Key_E and active:
            return lambda: editor.details_dock.edit(active)
        if key == Qt.Key.Key_D and active:
            return lambda: session.store.clone_unit(active)
        if key == Qt.Key.Key_L and active:
            return editor.locate_in_orbat
        if key == Qt.Key.Key_Z and selected:
            return lambda: editor.map_layers.zoom_to_units(selected)
        if key == Qt.Key.Key_P and selected:
            return lambda: editor.map_layers.pan_to_units(selected)
        return None


def key_chip(text: str, colors: PanelColors, parent: QWidget | None = None) -> QLabel:
    """The web app's Kbd: a key in a small bordered box."""
    chip = QLabel(text, parent)
    chip.setStyleSheet(
        f"QLabel {{ border: 1px solid {colors.border.name()}; border-radius: 4px; padding: 0 5px;"
        f" background: {colors.band.name()}; color: {colors.text.name()}; }}"
    )
    chip.setFont(font(chip.font(), 12))
    return chip


class ShortcutsDialog(QDialog):
    """ShortcutsModal: the map editing mode's shortcuts by category."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Keyboard shortcuts")
        self.setObjectName("SpatialOrbatterShortcuts")
        self.resize(560, 720)
        colors = PanelColors(self.palette())
        layout = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        rows = QVBoxLayout(body)
        rows.setContentsMargins(0, 0, 8, 0)
        rows.setSpacing(0)
        for category, entries in SHORTCUTS:
            heading = QLabel(category)
            heading.setFont(font(self.font(), 16, 500))
            heading.setStyleSheet(f"border-bottom: 2px solid {colors.border.name()}; padding: 12px 0 4px 0;")
            rows.addWidget(heading)
            for description, ways in entries:
                row = QWidget()
                line = QHBoxLayout(row)
                line.setContentsMargins(0, 8, 0, 8)
                line.addWidget(QLabel(description), 1)
                for index, keys in enumerate(ways):
                    if index:
                        divider = QFrame()
                        divider.setFrameShape(QFrame.Shape.VLine)
                        divider.setStyleSheet(f"color: {colors.border.name()};")
                        line.addWidget(divider)
                    for key in keys:
                        line.addWidget(key_chip(key, colors))
                row.setStyleSheet(f"QWidget {{ border-bottom: 1px solid {colors.border.name()}; }}")
                rows.addWidget(row)
        rows.addStretch(1)
        scroll.setWidget(body)
        layout.addWidget(scroll, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
