"""Workflow recorder: captures what the user does inside QGIS as semantic events.

The point of this module is to let you *show* an assistant (or a colleague) a manual
workflow instead of describing it from memory. It does not record pixels or mouse paths;
it records the things automation code would have to reproduce:

- clicks on *named* widgets (Qt ``objectName``, button text, menu item, tab, list row,
  combo choice) together with the window / dock / tab they live in;
- QGIS actions that fire (``mActionAddFeature``, plugin menu entries), however triggered;
- map-canvas clicks as map coordinates plus the active map tool and layer;
- values committed to text fields, spin boxes and combos (never keystrokes, never
  password fields);
- keyboard shortcuts (modifier combinations and special keys only);
- windows and dialogs opening/closing, including attribute forms with their layer and
  feature id;
- QGIS state changes: active layer, map tool, selection, extent (debounced), project,
  layers added/removed, editing sessions, features added/deleted/moved, attribute edits;
- the plugin's own log stream (minus call tracing), so internal events such as "symbol
  generated" are interleaved with the UI events that caused them;
- free-text notes you add while recording (the *why*, which no recorder can capture).

Everything is appended to ``events.jsonl`` in a fresh session folder, with an optional
annotated screenshot per click and a human-readable ``transcript.md`` written when the
recording stops. Output lives under the user's home directory, never inside the plugin.

Usage from the QGIS Python console::

    from plugin.utils.activity_recorder import get_activity_recorder

    rec = get_activity_recorder()
    rec.start(screenshots=True)  # ... do the workflow ...
    rec.note("Checking the date field because upstream sometimes sends US format")
    rec.stop()  # prints the session folder

The Debug Log Viewer and the *Record Workflow* entry in the plugin menu drive the same
singleton. While recording, Ctrl+Alt+N opens a prompt for a note from anywhere in QGIS.
"""

from __future__ import annotations

import json
import os
import platform
import sys
import time
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from qgis.core import Qgis, QgsMapLayer, QgsProject, QgsVectorLayer, QgsWkbTypes
from qgis.PyQt.QtCore import QEvent, QObject, QPoint, Qt, QTimer, pyqtSignal
from qgis.PyQt.QtGui import QColor, QKeySequence, QPainter, QPen
from qgis.PyQt.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QDialog,
    QDockWidget,
    QGroupBox,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QTabBar,
    QTabWidget,
    QTextEdit,
    QToolButton,
    QWidget,
)

try:  # Qt5 keeps these in QtWidgets, Qt6 moved them to QtGui
    from qgis.PyQt.QtWidgets import QAction, QShortcut
except ImportError:  # pragma: no cover
    from qgis.PyQt.QtGui import QAction, QShortcut

from plugin.utils.debug_logger import LogMessage, get_logger, log_info, log_warning
from plugin.utils.signal_registry import SignalRegistry

try:
    from qgis.gui import QgsAttributeForm, QgsMapCanvas
except Exception:  # pragma: no cover - headless test environments
    QgsAttributeForm = None
    QgsMapCanvas = None


# ---------------------------------------------------------------------------
# Qt5 / Qt6 compatibility helpers
# ---------------------------------------------------------------------------
def _qt_enum(owner, scope_name: str, member: str):
    """Return ``owner.scope_name.member`` (Qt6 scoped enums) or ``owner.member`` (Qt5)."""
    scope = getattr(owner, scope_name, None)
    value = getattr(scope, member, None) if scope is not None else None
    if value is None:
        value = getattr(owner, member, None)
    return value


def _int(value) -> int:
    try:
        return int(value)
    except Exception:
        return int(getattr(value, "value", 0))


def _global_pos(event) -> QPoint:
    if hasattr(event, "globalPosition"):
        return event.globalPosition().toPoint()
    return event.globalPos()


def _local_pos(event) -> QPoint:
    if hasattr(event, "position"):
        return event.position().toPoint()
    return event.pos()


_EV_PRESS = _qt_enum(QEvent, "Type", "MouseButtonPress")
_EV_DBLCLICK = _qt_enum(QEvent, "Type", "MouseButtonDblClick")
_EV_KEY = _qt_enum(QEvent, "Type", "KeyPress")
#: How often the recorder looks for windows that opened or closed.
_WINDOW_WATCH_MS = 100

_MOD_CTRL = _int(_qt_enum(Qt, "KeyboardModifier", "ControlModifier"))
_MOD_ALT = _int(_qt_enum(Qt, "KeyboardModifier", "AltModifier"))
_MOD_META = _int(_qt_enum(Qt, "KeyboardModifier", "MetaModifier"))
_MODIFIER_KEYS = {
    _int(_qt_enum(Qt, "Key", name))
    for name in ("Key_Control", "Key_Shift", "Key_Alt", "Key_Meta", "Key_AltGr", "Key_CapsLock")
}
_ECHO_NORMAL = _qt_enum(QLineEdit, "EchoMode", "Normal")
_HORIZONTAL = _qt_enum(Qt, "Orientation", "Horizontal")
_SMOOTH = _qt_enum(Qt, "TransformationMode", "SmoothTransformation")
_ANTIALIAS = _qt_enum(QPainter, "RenderHint", "Antialiasing")
_BUTTON_NAMES = {
    _int(_qt_enum(Qt, "MouseButton", "LeftButton")): "left",
    _int(_qt_enum(Qt, "MouseButton", "RightButton")): "right",
    _int(_qt_enum(Qt, "MouseButton", "MiddleButton")): "middle",
}

_MAX_TEXT = 300
_CLICK_DEDUPE_S = 0.03
_ACTION_DEDUPE_S = 0.25
_SHOT_MIN_INTERVAL_S = 0.25
_EXTENT_DEBOUNCE_MS = 1200


def _clean(text: Any) -> str:
    """Strip accelerator ampersands and whitespace; truncate long values."""
    if text is None:
        return ""
    text = str(text).replace("&&", "\x00").replace("&", "").replace("\x00", "&").strip()
    if len(text) > _MAX_TEXT:
        text = text[: _MAX_TEXT - 1] + "…"
    return text


def _jsonable(value: Any) -> Any:
    """Coerce arbitrary values (QVariant leftovers, layers, ...) into JSON-safe data."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value if len(value) <= _MAX_TEXT else value[: _MAX_TEXT - 1] + "…"
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(v) for v in list(value)[:50]]
    if isinstance(value, QgsMapLayer):
        return _describe_layer(value)
    return _clean(repr(value) if not hasattr(value, "__str__") else value)


def _describe_layer(layer: Optional[QgsMapLayer]) -> Optional[Dict[str, Any]]:
    if layer is None:
        return None
    info: Dict[str, Any] = {"name": layer.name(), "id": layer.id()}
    try:
        if isinstance(layer, QgsVectorLayer):
            info["geometry"] = QgsWkbTypes.geometryDisplayString(layer.geometryType())
            info["features"] = layer.featureCount()
            info["editable"] = layer.isEditable()
        else:
            info["kind"] = type(layer).__name__
    except Exception:
        pass
    return info


def _plugin_version() -> str:
    try:
        meta = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "metadata.txt")
        with open(meta, encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("version="):
                    return line.split("=", 1)[1].strip()
    except Exception:
        pass
    return "unknown"


def _iface():
    try:
        from qgis.utils import iface

        return iface
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Widget description
# ---------------------------------------------------------------------------
def _unwrap_viewport(widget: QWidget, pos: QPoint) -> Tuple[QWidget, QPoint]:
    """Scroll areas deliver events to an internal viewport; step up to the real view."""
    parent = widget.parentWidget()
    if widget.objectName() == "qt_scrollarea_viewport" and parent is not None:
        return parent, widget.mapTo(parent, pos)
    return widget, pos


def _ancestry(widget: QWidget) -> List[QWidget]:
    chain: List[QWidget] = []
    w: Optional[QWidget] = widget
    while w is not None and len(chain) < 40:
        chain.append(w)
        w = w.parentWidget()
    return chain


def _path_tokens(widget: QWidget) -> List[str]:
    """Named ancestors from the root window down to ``widget``, most useful first.

    Uses the vocabulary automation code needs: dock titles, tab labels, group boxes
    and Qt objectNames (which match the names in the plugin's ``.ui`` files).
    """
    chain = _ancestry(widget)
    tokens: List[str] = []
    for i, w in enumerate(reversed(chain)):
        child = list(reversed(chain))[i + 1] if i + 1 < len(chain) else None
        token = None
        if isinstance(w, QTabWidget) and child is not None:
            idx = w.indexOf(child)
            if idx >= 0:
                token = f"tab:{_clean(w.tabText(idx))}"
        elif isinstance(w, QDockWidget):
            token = f"dock:{_clean(w.windowTitle())}"
        elif isinstance(w, QGroupBox) and w.title():
            token = f"group:{_clean(w.title())}"
        elif w.isWindow():
            title = _clean(w.windowTitle())
            if title:
                token = f"window:{title}"
        if token is None and w.objectName() and not w.objectName().startswith("qt_"):
            token = w.objectName()
        if token and (not tokens or tokens[-1] != token):
            tokens.append(token)
    return tokens[-10:]


def _root_window(widget: QWidget) -> QWidget:
    chain = _ancestry(widget)
    return chain[-1] if chain else widget


def describe_widget(widget: QWidget, pos: QPoint) -> Dict[str, Any]:
    """Build the semantic description of a click at ``pos`` (local to ``widget``)."""
    widget, pos = _unwrap_viewport(widget, pos)
    desc: Dict[str, Any] = {
        "class": type(widget).__name__,
        "name": widget.objectName() or None,
        "path": _path_tokens(widget),
        "window": _clean(_root_window(widget).windowTitle()) or None,
    }

    # Walk up a few levels to the first widget we know how to describe semantically.
    target = widget
    for _ in range(6):
        if target is None:
            break
        if QgsMapCanvas is not None and isinstance(target, QgsMapCanvas):
            desc["kind"] = "map_canvas"
            try:
                vp_pos = widget.mapTo(target.viewport(), pos) if widget is not target.viewport() else pos
                p = target.getCoordinateTransform().toMapCoordinates(vp_pos)
                desc["map_xy"] = [round(p.x(), 6), round(p.y(), 6)]
                desc["crs"] = target.mapSettings().destinationCrs().authid()
                desc["scale"] = round(target.scale(), 1)
                tool = target.mapTool()
                desc["map_tool"] = _describe_tool(tool)
            except Exception:
                pass
            break
        if isinstance(target, QMenu):
            action = target.actionAt(widget.mapTo(target, pos))
            desc["kind"] = "menu_item"
            desc["menu"] = _clean(target.title()) or target.objectName() or None
            if action is not None:
                desc["text"] = _clean(action.text())
                desc["action"] = action.objectName() or None
                desc["checked"] = action.isChecked() if action.isCheckable() else None
            break
        if isinstance(target, QTabBar):
            idx = target.tabAt(widget.mapTo(target, pos))
            desc["kind"] = "tab"
            desc["text"] = _clean(target.tabText(idx)) if idx >= 0 else None
            break
        if isinstance(target, QAbstractItemView):
            index = target.indexAt(widget.mapTo(target, pos))
            desc["kind"] = "item"
            if index.isValid():
                desc["text"] = _clean(index.data())
                desc["row"] = index.row()
                desc["column"] = index.column()
                header = target.model().headerData(index.column(), _HORIZONTAL) if target.model() else None
                if header:
                    desc["column_name"] = _clean(header)
            combo = next((a for a in _ancestry(target) if isinstance(a, QComboBox)), None)
            if combo is not None:
                desc["kind"] = "combo_pick"
                desc["combo"] = combo.objectName() or None
                desc["combo_path"] = _path_tokens(combo)
            break
        if isinstance(target, QToolButton):
            desc["kind"] = "tool_button"
            action = target.defaultAction()
            desc["text"] = _clean(action.text() if action else target.text()) or _clean(target.toolTip()) or None
            if action is not None:
                desc["action"] = action.objectName() or None
            if target.isCheckable():
                desc["checked_before"] = target.isChecked()
            break
        if isinstance(target, QAbstractButton):
            desc["kind"] = "button"
            desc["text"] = _clean(target.text()) or _clean(target.toolTip()) or None
            if target.isCheckable():
                desc["checked_before"] = target.isChecked()
            break
        if isinstance(target, QComboBox):
            desc["kind"] = "combo"
            desc["value"] = _clean(target.currentText())
            break
        if isinstance(target, QAbstractSpinBox):
            desc["kind"] = "spinbox"
            desc["value"] = _clean(target.text())
            break
        if isinstance(target, QLineEdit):
            desc["kind"] = "text_field"
            desc["value"] = _field_value(target)
            break
        if isinstance(target, (QTextEdit, QPlainTextEdit)):
            desc["kind"] = "text_area"
            break
        if isinstance(target, QGroupBox):
            desc["kind"] = "group"
            desc["text"] = _clean(target.title())
            break
        if isinstance(target, QLabel):
            desc["kind"] = "label"
            desc["text"] = _clean(target.text())
            break
        target = target.parentWidget()

    desc.setdefault("kind", "widget")
    if desc["kind"] == "widget" and desc["name"] is None:
        # Nothing semantic was hit: report the nearest *named* ancestor, not an arbitrary one.
        named = next(
            (a for a in _ancestry(widget)[1:] if a.objectName() and not a.objectName().startswith("qt_")), None
        )
        if named is not None:
            desc["name"] = named.objectName()
            desc["class"] = type(named).__name__
    return desc


def _field_value(widget: QWidget) -> Optional[str]:
    """Current value of an editable widget, or a redaction marker for secrets."""
    try:
        if isinstance(widget, QLineEdit):
            if _ECHO_NORMAL is not None and widget.echoMode() != _ECHO_NORMAL:
                return "<redacted>"
            return _clean(widget.text())
        if isinstance(widget, QComboBox):
            return _clean(widget.currentText())
        if isinstance(widget, QAbstractSpinBox):
            return _clean(widget.text())
        if isinstance(widget, QPlainTextEdit):
            return _clean(widget.toPlainText())
        if isinstance(widget, QTextEdit):
            return _clean(widget.toPlainText())
    except Exception:
        return None
    return None


def _describe_tool(tool) -> Optional[Dict[str, Any]]:
    if tool is None:
        return None
    info: Dict[str, Any] = {"class": type(tool).__name__}
    try:
        name = tool.toolName()
        if name:
            info["name"] = _clean(name)
    except Exception:
        pass
    try:
        action = tool.action()
        if action is not None:
            info["action"] = action.objectName() or _clean(action.text())
    except Exception:
        pass
    return info


# ---------------------------------------------------------------------------
# The recorder
# ---------------------------------------------------------------------------
class ActivityRecorder(QObject, SignalRegistry):
    """Records semantic UI/QGIS events to a JSONL session folder. Singleton via
    :func:`get_activity_recorder`."""

    stateChanged = pyqtSignal(bool)  # recording started / stopped
    eventRecorded = pyqtSignal(dict)  # every event, after it is written

    DEFAULT_BASE_DIR = os.path.join(os.path.expanduser("~"), ".qgis_symbols", "workflow_recordings")
    NOTE_SHORTCUT = "Ctrl+Alt+N"

    def __init__(self, parent: Optional[QObject] = None):
        super().__init__(parent)
        self.recording = False
        self.session_dir: Optional[str] = None
        self.screenshots = True
        self.screenshot_max_width = 1600
        self.events: List[Dict[str, Any]] = []
        self._file = None
        self._t0 = 0.0
        self._seq = 0
        self._shot_seq = 0
        self._last_shot_time = 0.0
        self._last_click: Tuple[float, int, int] = (0.0, 0, 0)
        self._last_key: Tuple[float, int] = (0.0, 0)
        self._last_action: Tuple[float, str] = (0.0, "")
        self._focus_values: Dict[int, str] = {}
        SignalRegistry.__init__(self)
        self._extent_timer = QTimer(self)
        self._extent_timer.setSingleShot(True)
        self._extent_timer.setInterval(_EXTENT_DEBOUNCE_MS)
        self._extent_timer.timeout.connect(self._log_extent)
        self._note_shortcut: Optional[QShortcut] = None
        self._filter_errors = 0
        self._interesting = {e for e in (_EV_PRESS, _EV_DBLCLICK, _EV_KEY) if e is not None}
        # The top-level windows being listened to, by id: the widget and its native window.
        self._windows: Dict[int, Tuple[QWidget, Any]] = {}
        self._window_timer = QTimer(self)
        self._window_timer.setInterval(_WINDOW_WATCH_MS)
        self._window_timer.timeout.connect(self._watch_windows)

    # ---- lifecycle ---------------------------------------------------------
    def start(self, screenshots: bool = True, base_dir: Optional[str] = None, label: str = "") -> str:
        """Start a new recording session; returns the session folder path."""
        if self.recording:
            return self.session_dir or ""
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        folder = stamp + (f"-{_slug(label)}" if label else "")
        self.session_dir = os.path.join(base_dir or self.DEFAULT_BASE_DIR, folder)
        os.makedirs(os.path.join(self.session_dir, "shots"), exist_ok=True)
        self._file = open(os.path.join(self.session_dir, "events.jsonl"), "a", encoding="utf-8")
        self.screenshots = screenshots
        self.events = []
        self._seq = 0
        self._shot_seq = 0
        self._t0 = time.monotonic()
        self._focus_values.clear()
        self._filter_errors = 0
        self.recording = True

        self._write_session_file(label)
        app = QApplication.instance()
        if app is not None:
            app.focusChanged.connect(self._on_focus_changed)
            self._watch_windows(announce=False)
            self._window_timer.start()
        self._connect_qgis_signals()
        self._connect_plugin_log()
        self._install_note_shortcut()
        self._log("session_start", state=self._snapshot_state())
        log_info("Workflow recording started", folder=self.session_dir, screenshots=screenshots)
        self.stateChanged.emit(True)
        return self.session_dir

    def stop(self) -> Optional[str]:
        """Stop recording, write the transcript and return the session folder."""
        if not self.recording:
            return None
        self._log("session_stop", events=self._seq, state=self._snapshot_state())
        self.recording = False
        self._window_timer.stop()
        app = QApplication.instance()
        if app is not None:
            try:
                app.focusChanged.disconnect(self._on_focus_changed)
            except (TypeError, RuntimeError):
                pass
        for _widget, window in self._windows.values():
            try:
                window.removeEventFilter(self)
            except RuntimeError:  # the window is gone
                pass
        self._windows.clear()
        self._extent_timer.stop()
        self._disconnect_all()
        self._remove_note_shortcut()
        folder = self.session_dir
        try:
            if self._file:
                self._file.close()
        finally:
            self._file = None
        try:
            self._write_transcript()
        except Exception as exc:  # never let the transcript break the stop
            log_warning(f"Could not write workflow transcript: {exc}")
        log_info("Workflow recording stopped", folder=folder, events=self._seq)
        self.stateChanged.emit(False)
        return folder

    def toggle(self) -> bool:
        if self.recording:
            self.stop()
        else:
            self.start(screenshots=self.screenshots)
        return self.recording

    def note(self, text: str) -> None:
        """Add a free-text narration entry (the *why* behind the next steps)."""
        if self.recording and text and text.strip():
            self._log("note", text=text.strip())

    def prompt_note(self) -> None:
        """Ask for a note in a small dialog (bound to Ctrl+Alt+N while recording)."""
        if not self.recording:
            return
        iface = _iface()
        parent = iface.mainWindow() if iface is not None else None
        text, ok = QInputDialog.getMultiLineText(parent, "Workflow note", "What are you doing, and why?")
        if ok:
            self.note(text)

    # ---- event filter ------------------------------------------------------
    # ---- listening ---------------------------------------------------------
    # Not an application-wide event filter: that is handed every object that gets an
    # event, and on Ubuntu 24.04's bindings (sip 6.7) QGIS crashes converting some of them
    # for Python. Mouse and key presses pass through the native window of the top-level
    # widget they are for, so the filter sits on those; focus comes from the
    # application's signal; windows opening and closing are seen by looking.

    def _watch_windows(self, announce: bool = True) -> None:
        """Listen to the top-level windows that have appeared and let go of the ones that
        are gone, logging both unless this is the first look."""
        try:
            shown = {}
            for widget in QApplication.topLevelWidgets():
                window = widget.windowHandle() if widget.isVisible() else None
                if window is not None:
                    shown[id(widget)] = (widget, window)
            for key in [key for key in self._windows if key not in shown]:
                widget, window = self._windows.pop(key)
                try:
                    window.removeEventFilter(self)
                    self._on_close(widget)
                except RuntimeError:  # deleted with its window: nothing left to describe
                    pass
            for key, (widget, window) in shown.items():
                if key not in self._windows:
                    self._windows[key] = (widget, window)
                    window.installEventFilter(self)
                    if announce:
                        self._on_show(widget)
        except Exception as exc:
            self._count_error(exc)

    def _on_focus_changed(self, old, new) -> None:
        try:
            if old is not None:
                self._on_focus_out(old)
            if new is not None:
                self._on_focus_in(new)
        except Exception as exc:
            self._count_error(exc)

    def _count_error(self, exc: Exception) -> None:
        self._filter_errors += 1
        if self._filter_errors <= 3:
            log_warning(f"Workflow recorder event error: {exc!r}")

    def eventFilter(self, obj, event):
        """A press in one of the watched native windows: ``obj`` is the window, and the
        widget it was for is the one under the cursor, or the one with the focus."""
        try:
            et = event.type()
            if et not in self._interesting:
                return False
            if et == _EV_KEY:
                widget = QApplication.focusWidget() or QApplication.activeWindow()
                if widget is not None:
                    self._on_key_press(widget, event)
            else:
                widget = QApplication.widgetAt(_global_pos(event))
                if widget is not None:
                    self._on_mouse_press(widget, event, double=(et == _EV_DBLCLICK))
        except Exception as exc:
            self._count_error(exc)
        return False

    def _on_mouse_press(self, widget: QWidget, event, double: bool) -> None:
        gp = _global_pos(event)
        now = time.monotonic()
        last_t, last_x, last_y = self._last_click
        if not double and now - last_t < _CLICK_DEDUPE_S and (last_x, last_y) == (gp.x(), gp.y()):
            return  # same press propagating to a parent widget
        self._last_click = (now, gp.x(), gp.y())

        # The filter may first see the press on an ancestor (QGIS's main window for canvas
        # clicks); the deepest visible widget under the cursor is the one the user meant.
        deepest = QApplication.widgetAt(gp)
        if deepest is not None and (deepest is widget or widget.isAncestorOf(deepest)):
            widget = deepest
        desc = describe_widget(widget, widget.mapFromGlobal(gp))
        button = _BUTTON_NAMES.get(_int(event.button()), "other")
        ev: Dict[str, Any] = {"button": button, "double": double, "screen_xy": [gp.x(), gp.y()], **desc}
        ident = desc.get("action") or (desc.get("text") if desc.get("kind") in ("tool_button", "menu_item") else None)
        if ident:
            self._last_action = (now, ident)
        if self.screenshots:
            shot = self._take_screenshot(gp)
            if shot:
                ev["shot"] = shot
        self._log("click", **ev)

    def _on_key_press(self, widget: QWidget, event) -> None:
        key = event.key()
        if key in _MODIFIER_KEYS or event.isAutoRepeat():
            return
        mods = _int(event.modifiers())
        text = event.text()
        has_cmd_mod = bool(mods & (_MOD_CTRL | _MOD_ALT | _MOD_META))
        if not has_cmd_mod and text and text.isprintable():
            return  # plain typing: captured as a committed field value instead
        now = time.monotonic()
        if now - self._last_key[0] < 0.02 and self._last_key[1] == key:
            return
        self._last_key = (now, key)
        try:
            seq = QKeySequence(_int(key) | mods).toString()
        except Exception:
            seq = QKeySequence(key).toString()
        focus = QApplication.focusWidget()
        self._log(
            "shortcut",
            keys=seq,
            focus=(focus.objectName() or type(focus).__name__) if focus is not None else None,
            window=_clean(_root_window(widget).windowTitle()) or None,
        )

    def _on_focus_in(self, widget: QWidget) -> None:
        if isinstance(widget, (QLineEdit, QComboBox, QAbstractSpinBox, QTextEdit, QPlainTextEdit)):
            value = _field_value(widget)
            if value is not None:
                self._focus_values[id(widget)] = value

    def _on_focus_out(self, widget: QWidget) -> None:
        before = self._focus_values.pop(id(widget), None)
        if before is None:
            return
        after = _field_value(widget)
        if after is None or after == before:
            return
        label = _label_for(widget)
        self._log(
            "set_value",
            field=widget.objectName() or type(widget).__name__,
            label=label,
            kind=type(widget).__name__,
            before=before,
            after=after,
            path=_path_tokens(widget),
            window=_clean(_root_window(widget).windowTitle()) or None,
        )

    def _is_real_window(self, widget: QWidget) -> bool:
        """Windows worth logging: dialogs, floating docks, and titled top-levels — not the
        parentless helper widgets (labels, tooltips, popups) Qt also treats as windows."""
        if not widget.isWindow() or isinstance(widget, QMenu):
            return False
        iface = _iface()
        if iface is not None and widget is iface.mainWindow():
            return False
        flags = _int(widget.windowFlags())
        popup = _int(_qt_enum(Qt, "WindowType", "Popup"))
        tooltip = _int(_qt_enum(Qt, "WindowType", "ToolTip"))
        if (popup and (flags & popup) == popup) or (tooltip and (flags & tooltip) == tooltip):
            return False
        return isinstance(widget, (QDialog, QDockWidget)) or bool(widget.windowTitle())

    def _on_show(self, widget: QWidget) -> None:
        if not self._is_real_window(widget):
            return
        ev: Dict[str, Any] = {
            "window": _clean(widget.windowTitle()) or None,
            "class": type(widget).__name__,
            "name": widget.objectName() or None,
            "modal": widget.isModal() if isinstance(widget, QDialog) else False,
        }
        if isinstance(widget, QMessageBox):
            ev["text"] = _clean(widget.text())
        form = self._attribute_form_in(widget)
        if form is not None:
            ev["attribute_form"] = form
        if self.screenshots:
            # Grab after the window has actually painted.
            QTimer.singleShot(150, lambda w=widget, e=ev: self._late_window_shot(w, e))
        self._log("window_opened", **ev)

    def _late_window_shot(self, widget: QWidget, ev: Dict[str, Any]) -> None:
        if not self.recording:
            return
        try:
            if widget.isVisible():
                shot = self._take_screenshot(widget.frameGeometry().center())
                if shot:
                    self._log("window_shot", window=ev.get("window"), shot=shot)
        except RuntimeError:
            pass  # widget already deleted

    def _on_close(self, widget: QWidget) -> None:
        if not self._is_real_window(widget):
            return
        ev: Dict[str, Any] = {"window": _clean(widget.windowTitle()) or None, "class": type(widget).__name__}
        if isinstance(widget, QDialog):
            ev["result"] = {0: "rejected", 1: "accepted"}.get(widget.result(), widget.result())
        self._log("window_closed", **ev)

    def _attribute_form_in(self, widget: QWidget) -> Optional[Dict[str, Any]]:
        if QgsAttributeForm is None:
            return None
        form = widget if isinstance(widget, QgsAttributeForm) else widget.findChild(QgsAttributeForm)
        if form is None:
            return None
        info: Dict[str, Any] = {}
        try:
            info["layer"] = _describe_layer(form.layer())
            feature = form.feature()
            info["feature_id"] = feature.id() if feature.isValid() else None
            info["mode"] = str(form.mode()).split(".")[-1]
        except Exception:
            pass
        return info

    # ---- QGIS signals ------------------------------------------------------
    # _connect / _connect_layer / _disconnect_all come from SignalRegistry.

    def _connect_qgis_signals(self) -> None:
        iface = _iface()
        project = QgsProject.instance()
        self._connect(project.layersAdded, self._on_layers_added)
        self._connect(project.layersWillBeRemoved, self._on_layers_removed)
        self._connect(project.readProject, lambda _doc: self._log("project_opened", file=project.fileName()))
        self._connect(project.cleared, lambda: self._log("project_cleared"))
        for layer in project.mapLayers().values():
            self._watch_layer(layer)
        if iface is None:
            return
        self._connect(iface.currentLayerChanged, lambda layer: self._log("active_layer", layer=_describe_layer(layer)))
        canvas = iface.mapCanvas()
        if canvas is not None:
            self._connect(canvas.mapToolSet, lambda new, _old: self._log("map_tool", tool=_describe_tool(new)))
            self._connect(canvas.extentsChanged, self._extent_timer.start)
        main = iface.mainWindow()
        if main is not None:
            for action in main.findChildren(QAction):
                if not (action.objectName() or action.text()):
                    continue
                slot = self._action_slot(action)
                self._connect(action.triggered, slot)

    def _action_slot(self, action: QAction) -> Callable:
        def _on_triggered(checked=False, _action=action):
            ident = _action.objectName() or _clean(_action.text())
            now = time.monotonic()
            if self._last_action[1] == ident and now - self._last_action[0] < _ACTION_DEDUPE_S:
                return  # already recorded as the click that triggered it
            self._log(
                "action",
                action=_action.objectName() or None,
                text=_clean(_action.text()),
                checked=_action.isChecked() if _action.isCheckable() else None,
                shortcut=_action.shortcut().toString() or None,
            )

        return _on_triggered

    def _watch_layer(self, layer: QgsMapLayer) -> None:
        if not isinstance(layer, QgsVectorLayer):
            return
        name = layer.name()
        self._connect_layer(
            layer,
            "selectionChanged",
            lambda selected, deselected, _clear, _n=name: self._log(
                "selection", layer=_n, selected=len(selected), deselected=len(deselected), ids=sorted(selected)[:20]
            ),
        )
        self._connect_layer(layer, "editingStarted", lambda _n=name: self._log("editing_started", layer=_n))
        self._connect_layer(layer, "editingStopped", lambda _n=name: self._log("editing_stopped", layer=_n))
        self._connect_layer(layer, "featureAdded", lambda fid, _n=name: self._log("feature_added", layer=_n, fid=fid))
        self._connect_layer(
            layer,
            "featuresDeleted",
            lambda fids, _n=name: self._log("features_deleted", layer=_n, fids=list(fids)[:50]),
        )
        self._connect_layer(
            layer, "geometryChanged", lambda fid, _geom, _n=name: self._log("geometry_changed", layer=_n, fid=fid)
        )
        self._connect_layer(
            layer,
            "attributeValueChanged",
            lambda fid, idx, value, _l=layer, _n=name: self._log(
                "attribute_changed", layer=_n, fid=fid, field=self._field_name(_l, idx), value=_jsonable(value)
            ),
        )

    @staticmethod
    def _field_name(layer: QgsVectorLayer, idx: int) -> Any:
        try:
            return layer.fields()[idx].name()
        except Exception:
            return idx

    def _on_layers_added(self, layers) -> None:
        self._log("layers_added", layers=[_describe_layer(lyr) for lyr in layers])
        for layer in layers:
            self._watch_layer(layer)

    def _on_layers_removed(self, layer_ids) -> None:
        project = QgsProject.instance()
        names = [project.mapLayer(lid).name() if project.mapLayer(lid) else lid for lid in layer_ids]
        self._log("layers_removed", layers=names)

    def _log_extent(self) -> None:
        iface = _iface()
        if iface is None or not self.recording:
            return
        canvas = iface.mapCanvas()
        ext = canvas.extent()
        self._log(
            "view",
            extent=[
                round(ext.xMinimum(), 4),
                round(ext.yMinimum(), 4),
                round(ext.xMaximum(), 4),
                round(ext.yMaximum(), 4),
            ],
            scale=round(canvas.scale(), 1),
            crs=canvas.mapSettings().destinationCrs().authid(),
        )

    # ---- plugin log tee ----------------------------------------------------
    def _connect_plugin_log(self) -> None:
        self._connect(get_logger().signals.messageLogged, self._on_plugin_log)

    def _on_plugin_log(self, msg: LogMessage) -> None:
        text = msg.message
        if text.startswith(("→ ", "← ", "Workflow ")):
            return  # call tracing, and our own messages (which must never feed back into the log)
        self._log(
            "plugin_log",
            level=msg.level,
            where=msg.context,
            message=_clean(text),
            details=_jsonable(msg.details) or None,
        )

    # ---- notes shortcut ----------------------------------------------------
    def _install_note_shortcut(self) -> None:
        iface = _iface()
        if iface is None or iface.mainWindow() is None:
            return
        try:
            self._note_shortcut = QShortcut(QKeySequence(self.NOTE_SHORTCUT), iface.mainWindow())
            ctx = _qt_enum(Qt, "ShortcutContext", "ApplicationShortcut")
            if ctx is not None:
                self._note_shortcut.setContext(ctx)
            self._note_shortcut.activated.connect(self.prompt_note)
        except Exception as exc:
            log_warning(f"Could not install note shortcut: {exc}")

    def _remove_note_shortcut(self) -> None:
        if self._note_shortcut is not None:
            try:
                self._note_shortcut.setParent(None)
                self._note_shortcut.deleteLater()
            except Exception:
                pass
            self._note_shortcut = None

    # ---- screenshots -------------------------------------------------------
    def _take_screenshot(self, global_pos: QPoint) -> Optional[str]:
        now = time.monotonic()
        if now - self._last_shot_time < _SHOT_MIN_INTERVAL_S:
            return None
        try:
            screen = QApplication.screenAt(global_pos) or QApplication.primaryScreen()
            if screen is None:
                return None
            pixmap = screen.grabWindow(0)
            geo = screen.geometry()
            local = global_pos - geo.topLeft()
            scale = 1.0
            if pixmap.width() > self.screenshot_max_width:
                scale = self.screenshot_max_width / pixmap.width()
                pixmap = pixmap.scaledToWidth(self.screenshot_max_width, _SMOOTH)
            painter = QPainter(pixmap)
            painter.setRenderHint(_ANTIALIAS)
            pen = QPen(QColor(255, 40, 40))
            pen.setWidth(3)
            painter.setPen(pen)
            cx, cy = int(local.x() * scale), int(local.y() * scale)
            painter.drawEllipse(QPoint(cx, cy), 14, 14)
            painter.drawLine(cx - 22, cy, cx + 22, cy)
            painter.drawLine(cx, cy - 22, cx, cy + 22)
            painter.end()
            self._shot_seq += 1
            rel = os.path.join("shots", f"{self._shot_seq:05d}.png")
            pixmap.save(os.path.join(self.session_dir, rel), "PNG")
            self._last_shot_time = now
            return rel.replace(os.sep, "/")
        except Exception as exc:
            log_warning(f"Workflow screenshot failed: {exc}")
            return None

    # ---- writing -----------------------------------------------------------
    def _log(self, event: str, **fields: Any) -> None:
        if not self.recording or self._file is None:
            return
        self._seq += 1
        record: Dict[str, Any] = {
            "seq": self._seq,
            "t": round(time.monotonic() - self._t0, 3),
            "ts": datetime.now().isoformat(timespec="milliseconds"),
            "event": event,
        }
        record.update({k: _jsonable(v) for k, v in fields.items() if v is not None})
        self.events.append(record)
        try:
            self._file.write(json.dumps(record, ensure_ascii=False) + "\n")
            self._file.flush()
        except Exception as exc:
            log_warning(f"Workflow recorder write failed: {exc}")
        self.eventRecorded.emit(record)

    def _snapshot_state(self) -> Dict[str, Any]:
        iface = _iface()
        state: Dict[str, Any] = {"project": QgsProject.instance().fileName() or None}
        if iface is None:
            return state
        try:
            state["active_layer"] = _describe_layer(iface.activeLayer())
            canvas = iface.mapCanvas()
            state["map_tool"] = _describe_tool(canvas.mapTool())
            state["crs"] = canvas.mapSettings().destinationCrs().authid()
            state["scale"] = round(canvas.scale(), 1)
            state["layers"] = [lyr.name() for lyr in QgsProject.instance().mapLayers().values()]
            state["open_windows"] = [
                _clean(w.windowTitle())
                for w in QApplication.topLevelWidgets()
                if w.isVisible() and w.windowTitle() and w is not iface.mainWindow()
            ]
        except Exception:
            pass
        return state

    def _write_session_file(self, label: str) -> None:
        iface = _iface()
        screen = QApplication.primaryScreen()
        meta = {
            "label": label or None,
            "started": datetime.now().isoformat(timespec="seconds"),
            "qgis": Qgis.QGIS_VERSION,
            "plugin_version": _plugin_version(),
            "python": sys.version.split()[0],
            "os": f"{platform.system()} {platform.release()}",
            "screen": [screen.size().width(), screen.size().height()] if screen else None,
            "screens": len(QApplication.screens()),
            "screenshots": self.screenshots,
            "project": QgsProject.instance().fileName() or None,
            "qgis_profile": iface.mainWindow().windowTitle() if iface and iface.mainWindow() else None,
        }
        with open(os.path.join(self.session_dir, "session.json"), "w", encoding="utf-8") as fh:
            json.dump(meta, fh, indent=2, ensure_ascii=False)

    # ---- transcript --------------------------------------------------------
    def _write_transcript(self) -> None:
        if not self.session_dir:
            return
        lines = [
            "# Workflow recording",
            "",
            f"Folder: `{self.session_dir}`  ",
            f"Events: {len(self.events)}  ",
            "",
            "Each line is `[mm:ss.s] event  details — location`. Screenshots are in `shots/`;",
            "the full structured log is `events.jsonl`. Lines marked **note** are the author's own",
            "narration of intent.",
            "",
        ]
        for ev in self.events:
            line = format_event(ev)
            if line:
                lines.append(line)
        with open(os.path.join(self.session_dir, "transcript.md"), "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")


def _label_for(widget: QWidget) -> Optional[str]:
    """Best-effort human label for an input: its buddy QLabel, else its tooltip/placeholder."""
    try:
        root = _root_window(widget)
        for label in root.findChildren(QLabel):
            if label.buddy() is widget and label.text():
                return _clean(label.text())
        if isinstance(widget, QLineEdit) and widget.placeholderText():
            return _clean(widget.placeholderText())
        if widget.toolTip():
            return _clean(widget.toolTip())
    except Exception:
        pass
    return None


def _slug(text: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "-" for c in text.strip())[:40].strip("-")


def _stamp(ev: Dict[str, Any]) -> str:
    t = float(ev.get("t", 0.0))
    return f"[{int(t // 60):02d}:{t % 60:04.1f}]"


def _where(ev: Dict[str, Any]) -> str:
    path = ev.get("path") or ev.get("combo_path") or []
    if path:
        return " › ".join(path)
    return ev.get("window") or ""


def format_event(ev: Dict[str, Any]) -> Optional[str]:
    """One human-readable transcript line for an event, or None to skip it."""
    kind = ev.get("event")
    stamp = _stamp(ev)
    where = _where(ev)
    shot = f"  (shot {ev['shot'].split('/')[-1].split('.')[0]})" if ev.get("shot") else ""

    if kind == "note":
        return f"{stamp} **note**  {ev.get('text', '')}"
    if kind == "click":
        k = ev.get("kind", "widget")
        text = ev.get("text")
        if k == "map_canvas":
            tool = (ev.get("map_tool") or {}).get("name") or (ev.get("map_tool") or {}).get("class") or "no tool"
            xy = ev.get("map_xy")
            target = f"map canvas at {xy} ({ev.get('crs')}), tool: {tool}"
        elif k == "menu_item":
            target = f'menu item "{text}"' + (f" [{ev['action']}]" if ev.get("action") else "")
        elif k == "combo_pick":
            target = f'picked "{text}" in combo {ev.get("combo") or ""}'.rstrip()
        elif k in ("button", "tool_button"):
            target = f'button "{text}"' + (f" [{ev['action']}]" if ev.get("action") else "")
            if ev.get("checked_before") is not None:
                target += f" (was {'on' if ev['checked_before'] else 'off'})"
        elif k == "tab":
            target = f'tab "{text}"'
        elif k == "item":
            target = f'row "{text}"'
        elif k in ("combo", "spinbox", "text_field", "text_area"):
            target = f"{k.replace('_', ' ')} {ev.get('name') or ''} (value: {ev.get('value')})"
        else:
            target = f"{ev.get('class')} {ev.get('name') or ''}".strip() + (f' "{text}"' if text else "")
        button = "" if ev.get("button") == "left" else f" ({ev.get('button')}-click)"
        dbl = " (double)" if ev.get("double") else ""
        return f"{stamp} click{button}{dbl}  {target} — {where}{shot}"
    if kind == "set_value":
        label = ev.get("label") or ev.get("field")
        return f'{stamp} set  {label}: "{ev.get("before")}" → "{ev.get("after")}" — {where}'
    if kind == "shortcut":
        return f"{stamp} keys  {ev.get('keys')} (focus: {ev.get('focus')}) — {ev.get('window') or ''}"
    if kind == "action":
        return f'{stamp} action  "{ev.get("text")}" [{ev.get("action") or "-"}]' + (
            f" via {ev['shortcut']}" if ev.get("shortcut") else ""
        )
    if kind == "window_opened":
        extra = ""
        form = ev.get("attribute_form")
        if form:
            layer = (form.get("layer") or {}).get("name")
            extra = f' — attribute form for layer "{layer}", feature {form.get("feature_id")}'
        if ev.get("text"):
            extra += f' — "{ev["text"]}"'
        return f'{stamp} window opened  "{ev.get("window") or ev.get("class")}"{extra}'
    if kind == "window_shot":
        return f"{stamp}   ↳ screenshot{shot}"
    if kind == "window_closed":
        res = f" ({ev['result']})" if ev.get("result") else ""
        return f'{stamp} window closed  "{ev.get("window") or ev.get("class")}"{res}'
    if kind == "map_tool":
        tool = ev.get("tool") or {}
        return f"{stamp} map tool  {tool.get('name') or tool.get('class')}"
    if kind == "active_layer":
        return f"{stamp} active layer  {(ev.get('layer') or {}).get('name')}"
    if kind == "selection":
        return f'{stamp} selection  {ev.get("selected")} selected in "{ev.get("layer")}" (ids {ev.get("ids")})'
    if kind == "view":
        return f"{stamp} view  extent {ev.get('extent')} @ 1:{ev.get('scale')}"
    if kind in ("editing_started", "editing_stopped"):
        return f'{stamp} {kind.replace("_", " ")}  "{ev.get("layer")}"'
    if kind == "feature_added":
        return f'{stamp} feature added  fid {ev.get("fid")} in "{ev.get("layer")}"'
    if kind == "features_deleted":
        return f'{stamp} features deleted  {ev.get("fids")} in "{ev.get("layer")}"'
    if kind == "geometry_changed":
        return f'{stamp} geometry changed  fid {ev.get("fid")} in "{ev.get("layer")}"'
    if kind == "attribute_changed":
        return f'{stamp} attribute  "{ev.get("layer")}" fid {ev.get("fid")}: {ev.get("field")} = {ev.get("value")}'
    if kind == "layers_added":
        return f"{stamp} layers added  {[lyr.get('name') for lyr in ev.get('layers', [])]}"
    if kind == "layers_removed":
        return f"{stamp} layers removed  {ev.get('layers')}"
    if kind == "project_opened":
        return f"{stamp} project opened  {ev.get('file')}"
    if kind == "project_cleared":
        return f"{stamp} project cleared"
    if kind == "plugin_log":
        details = ev.get("details")
        det = "  " + ", ".join(f"{k}={v}" for k, v in details.items()) if details else ""
        return f"{stamp} plugin  [{ev.get('level')}] {ev.get('message')}{det}"
    if kind == "session_start":
        st = ev.get("state") or {}
        return (
            f"{stamp} session start  project={st.get('project')}, active layer="
            f"{(st.get('active_layer') or {}).get('name')}, layers={st.get('layers')}"
        )
    if kind == "session_stop":
        return f"{stamp} session stop  ({ev.get('events')} events)"
    return f"{stamp} {kind}  {json.dumps({k: v for k, v in ev.items() if k not in ('seq', 't', 'ts', 'event')}, ensure_ascii=False)}"


# ---------------------------------------------------------------------------
# Singleton + console conveniences
# ---------------------------------------------------------------------------
_recorder: Optional[ActivityRecorder] = None


def get_activity_recorder() -> ActivityRecorder:
    global _recorder
    if _recorder is None:
        _recorder = ActivityRecorder()
    return _recorder


def start_recording(screenshots: bool = True, label: str = "") -> str:
    return get_activity_recorder().start(screenshots=screenshots, label=label)


def stop_recording() -> Optional[str]:
    return get_activity_recorder().stop()


def note(text: str) -> None:
    get_activity_recorder().note(text)
