"""Remote-control methods: what other programs, and the development tooling in
``dev/remote``, can ask the running plugin to do.

The server starts when ``SPATIAL_ORBATTER_RC_TOKEN`` is set in the environment
(the development container does this) or when remote control is switched on in
the Settings tab. The ``dev.*`` methods (widget inspection, plugin reload, QGIS
restart) exist only when ``SPATIAL_ORBATTER_RC_DEV=1`` is set as well. No method
evaluates code sent by the caller.
"""

from __future__ import annotations

import json
import os
import platform
import secrets
import sys
import time
from collections import deque
from typing import Any

from qgis.core import (
    Qgis,
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import (
    QT_VERSION_STR,
    QBuffer,
    QByteArray,
    QEvent,
    QIODevice,
    QMimeData,
    QObject,
    QPoint,
    QPointF,
    Qt,
    QTimer,
)
from qgis.PyQt.QtGui import (
    QCursor,
    QDragEnterEvent,
    QDragMoveEvent,
    QDropEvent,
    QGuiApplication,
    QMouseEvent,
    QPixmap,
)
from qgis.PyQt.QtTest import QTest
from qgis.PyQt.QtWidgets import (
    QAbstractButton,
    QAbstractScrollArea,
    QAction,
    QApplication,
    QDialog,
    QMessageBox,
    QTabBar,
    QTreeWidget,
    QTreeWidgetItemIterator,
    QWidget,
)
from qgis.utils import iface, pluginMetadata

from plugin.core.settings import SpatialOrbatterSettings
from plugin.extensions import registry as extensions
from plugin.remote.events import register_scenario_events
from plugin.remote.profiling import Profiler
from plugin.remote.scenario_methods import register_scenario_methods
from plugin.remote.server import RemoteControlServer, RpcError
from plugin.utils.debug_logger import log_info

DEFAULT_PORT = 8765


class _Active:
    """The running server and the editor it drives. The Settings tab restarts the server,
    so the plugin stops whichever one is current instead of keeping its own."""

    server: RemoteControlServer | None = None
    editor = None
    error = ""
    #: The add-ons' methods the running server has (plugin/extensions.py).
    extension_methods: set = set()


def start_remote_control(editor) -> RemoteControlServer | None:
    """Start the API if the environment or the settings ask for it. ``editor`` is the
    plugin's ScenarioEditor, whose session the scenario methods drive."""
    _Active.editor = editor
    return restart_remote_control()


def restart_remote_control() -> RemoteControlServer | None:
    """Stop the API if it runs and start it again as the environment or the settings now
    say, for instance after the Settings tab changed them."""
    stop_remote_control()
    token = os.environ.get("SPATIAL_ORBATTER_RC_TOKEN", "")
    if token:
        port = int(os.environ.get("SPATIAL_ORBATTER_RC_PORT") or DEFAULT_PORT)
    elif SpatialOrbatterSettings.get_setting(SpatialOrbatterSettings.REMOTE_CONTROL_ENABLED):
        port = SpatialOrbatterSettings.get_setting(SpatialOrbatterSettings.REMOTE_CONTROL_PORT)
        token = remote_control_token()
    else:
        return None

    server = RemoteControlServer(port, token)
    register_methods(server, dev=os.environ.get("SPATIAL_ORBATTER_RC_DEV") == "1")
    register_scenario_methods(server, _Active.editor)
    register_scenario_events(server, _Active.editor.session)
    _Active.extension_methods = set()
    if not server.start():
        _Active.error = server.error
        server.deleteLater()
        return None
    _Active.server = server
    _sync_extension_methods()
    return server


def _extension_method(handler):
    """An add-on's method (plugin/extensions.py): its ValueError is the caller's message."""

    def call(params: dict):
        try:
            return handler(params)
        except ValueError as error:
            raise RpcError(str(error)) from error

    return call


def _sync_extension_methods() -> None:
    """A running server takes up what an add-on registered after it started, and drops
    what an add-on took back."""
    server = _Active.server
    if server is None:
        return
    wanted = extensions.remote_methods()
    for name in [name for name in _Active.extension_methods if name not in wanted]:
        server.unregister(name)
    for name, handler in wanted.items():
        server.register(name, _extension_method(handler))
    _Active.extension_methods = set(wanted)


extensions.remoteMethodsChanged.connect(_sync_extension_methods)


def stop_remote_control() -> None:
    _Active.error = ""
    if _Active.server is not None:
        _Active.server.stop()
        _Active.server.deleteLater()
        _Active.server = None


def remote_control_state() -> dict:
    """What the Settings tab shows: whether the API runs and on which port, whether the
    environment controls it, and why it could not start."""
    server = _Active.server
    return {
        "running": server is not None,
        "port": server.port if server is not None else None,
        "environment": bool(os.environ.get("SPATIAL_ORBATTER_RC_TOKEN")),
        "error": _Active.error,
    }


def new_remote_control_token() -> str:
    """Replace the token; programs that hold the old one lose access at the next restart."""
    token = secrets.token_hex(16)
    SpatialOrbatterSettings.set_setting(SpatialOrbatterSettings.REMOTE_CONTROL_AUTH, token)
    return token


def remote_control_token() -> str:
    """The token clients must send, created on first use and kept in QGIS settings."""
    token = SpatialOrbatterSettings.get_setting(SpatialOrbatterSettings.REMOTE_CONTROL_AUTH)
    if not token:
        token = secrets.token_hex(16)
        SpatialOrbatterSettings.set_setting(SpatialOrbatterSettings.REMOTE_CONTROL_AUTH, token)
    return token


def register_methods(server: RemoteControlServer, dev: bool) -> None:
    server.register("status", lambda _params: _status(server))
    server.register("screenshot", _screenshot_base64)
    server.route("/status", lambda _query: _json(_status(server)))
    server.route("/screenshot", lambda query: ("image/png", _png(_grab(query))))
    if dev:
        message_log = _MessageLog(server)
        server.register("dev.messages", message_log.recent)
        server.register("dev.widgets", _widgets)
        server.register("dev.locate", _locate)
        server.register("dev.click", _click)
        server.register("dev.action", _trigger_action)
        server.register("dev.mouse", _mouse)
        server.register("dev.popup.close", _close_popup)
        server.register("dev.dialog.close", _close_dialog)
        server.register("dev.tree.drop", _tree_drop)
        server.register("dev.type", _type)
        server.register("dev.map_pixel", _map_pixel)
        server.register("dev.map_view", _map_view)
        server.register("dev.timeline_zoom", _timeline_zoom)
        server.register("dev.map_layers", _map_layers)
        server.register("dev.reload", _schedule_reload)
        server.register("dev.restart", _schedule_restart)
        profiler = Profiler(server, _Active.editor)
        server.register("dev.profile", profiler.report)
        server.register("dev.paint", profiler.paint)
        server.register("dev.repaints", profiler.repaints)
        server.register("dev.repaints.report", profiler.repaints_report)
        server.register("dev.stacks", profiler.stacks)
        server.register("dev.stacks.report", profiler.stacks_report)
        server.register("dev.sample", profiler.sample)
        server.register("dev.sample.report", profiler.sample_report)
        server.register("dev.memory", profiler.memory)
        server.register("dev.theme_icons", _theme_icons)


class _MessageLog(QObject):
    """The latest QGIS message-log entries. Exceptions raised in the plugin's slots are
    reported there (tag "Python error"), not on the console, so this is how a remote
    developer sees them. A child of the server, so a plugin reload disconnects it."""

    def __init__(self, server: RemoteControlServer) -> None:
        super().__init__(server)
        self._entries: deque[dict] = deque(maxlen=200)
        QgsApplication.messageLog().messageReceived.connect(self._add)

    def _add(self, message: str, tag: str, level) -> None:
        self._entries.append({"time": time.strftime("%H:%M:%S"), "tag": tag, "level": int(level), "message": message})

    def recent(self, params: dict) -> list[dict]:
        """``tag`` filters by tag; ``since`` drops entries before an HH:MM:SS time."""
        entries = list(self._entries)
        if params.get("tag"):
            entries = [e for e in entries if e["tag"] == params["tag"]]
        if params.get("since"):
            entries = [e for e in entries if e["time"] >= params["since"]]
        return entries[-int(params.get("limit") or 50) :]


def _theme_icons(params: dict) -> list[str]:
    """The QGIS theme's icon files whose names contain ``text`` (all without), the
    names QgsApplication.getThemeIcon takes; ``folder`` looks in a subfolder."""
    from qgis.PyQt.QtCore import QDir

    folder = params.get("folder") or ""
    entries = QDir(f":/images/themes/default/{folder}").entryList(
        QDir.Filter.Files | QDir.Filter.Dirs | QDir.Filter.NoDotAndDotDot
    )
    text = (params.get("text") or "").lower()
    return [f"/{folder}/{name}" if folder else f"/{name}" for name in entries if text in name.lower()]


def _package_name() -> str:
    # The folder QGIS loaded the plugin from; `plugin` is only an alias (see __init__.py).
    return sys.modules["plugin"].__name__


def _status(server: RemoteControlServer) -> dict:
    project = QgsProject.instance()
    canvas = iface.mapCanvas()
    extent = canvas.extent()
    return {
        "plugin": _package_name(),
        "version": pluginMetadata(_package_name(), "version"),
        "qgis": Qgis.version(),
        "qt": QT_VERSION_STR,
        "python": platform.python_version(),
        "project": project.fileName(),
        "crs": project.crs().authid(),
        "layers": len(project.mapLayers()),
        "mapLayers": [
            {"name": layer.name(), "crs": layer.crs().authid(), "valid": layer.isValid()}
            # As the layer tree has them, the topmost first.
            for layer in project.layerTreeRoot().layerOrder()
        ],
        # Answered without waiting for a render, unlike a screenshot.
        "map": {
            "crs": canvas.mapSettings().destinationCrs().authid(),
            "scale": round(canvas.scale()),
            "extent": [extent.xMinimum(), extent.yMinimum(), extent.xMaximum(), extent.yMaximum()],
            "drawing": canvas.isDrawing(),
        },
        "methods": server.method_names(),
    }


def _json(value: Any) -> tuple[str, bytes]:
    return "application/json", json.dumps(value, default=str).encode("utf-8")


def _grab(params: dict) -> QPixmap:
    """Render a window or widget to a pixmap.

    Targets: ``screen`` (the whole display, menus and dialogs included), ``main``
    (the QGIS main window, the default), ``map``, ``active`` (the modal dialog,
    popup or window that has focus) and ``widget:<objectName>``. ``width`` scales
    the image down.
    """
    target = params.get("target") or "main"
    canvas = iface.mapCanvas()
    if _Active.editor is not None:
        # A layer changed a moment ago has not asked for its redraw yet.
        _Active.editor.map_layers.flush_repaints()
        QApplication.processEvents()
    canvas.waitWhileRendering()
    QApplication.processEvents()

    if target == "screen":
        pixmap = QGuiApplication.primaryScreen().grabWindow(0)
    elif target == "map":
        pixmap = canvas.grab()
    elif target == "main":
        pixmap = iface.mainWindow().grab()
    else:
        widget = _find_widget(target)
        if widget is None:
            raise RpcError(f"no visible widget for target {target!r}")
        pixmap = widget.grab()

    width = int(params.get("width") or 0)
    if 0 < width < pixmap.width():
        pixmap = pixmap.scaledToWidth(width, Qt.TransformationMode.SmoothTransformation)
    return pixmap


def _find_widget(target: str) -> QWidget | None:
    if target == "active":
        return QApplication.activeModalWidget() or QApplication.activePopupWidget() or QApplication.activeWindow()
    if target.startswith("widget:"):
        name = target.split(":", 1)[1]
        return next((w for w in QApplication.allWidgets() if w.objectName() == name and w.isVisible()), None)
    return None


def _png(pixmap: QPixmap) -> bytes:
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    pixmap.save(buffer, "PNG")
    return bytes(data)


def _screenshot_base64(params: dict) -> dict:
    pixmap = _grab(params)
    return {
        "width": pixmap.width(),
        "height": pixmap.height(),
        "png_base64": bytes(QByteArray(_png(pixmap)).toBase64()).decode("ascii"),
    }


def _widgets(params: dict) -> Any:
    """Describe the widget tree: class, objectName, text and on-screen rectangle.

    ``root`` is ``top`` (every visible top-level window, the default), ``main``,
    ``active`` or ``widget:<objectName>``; ``depth`` limits the descent.
    """
    root = params.get("root") or "top"
    depth = int(params.get("depth", 4))
    if root == "top":
        return [_describe(w, depth) for w in QApplication.topLevelWidgets() if w.isVisible()]
    widget = iface.mainWindow() if root == "main" else _find_widget(root)
    if widget is None:
        raise RpcError(f"no visible widget for root {root!r}")
    return _describe(widget, depth)


def _global_rect(widget: QWidget) -> list[int]:
    top_left = widget.mapToGlobal(widget.rect().topLeft())
    return [top_left.x(), top_left.y(), widget.width(), widget.height()]


def _texts(widget: QWidget) -> dict[str, str]:
    texts = {}
    for getter_name in ("windowTitle", "title", "text", "placeholderText"):
        getter = getattr(widget, getter_name, None)
        if not callable(getter):
            continue
        try:
            value = getter()
        except TypeError:
            continue
        if isinstance(value, str) and value:
            texts[getter_name] = value[:120]
    return texts


def _describe(widget: QWidget, depth: int) -> dict:
    node: dict[str, Any] = {"class": type(widget).__name__, "name": widget.objectName(), "rect": _global_rect(widget)}
    node.update(_texts(widget))
    if depth > 0:
        # children() rather than findChildren: the latter missed a scroll area's viewport,
        # which cut the tree off at every scrolling panel.
        children = [child for child in widget.children() if isinstance(child, QWidget) and child.isVisible()]
        if children:
            node["children"] = [_describe(child, depth - 1) for child in children]
    return node


def _matching(params: dict) -> list[tuple[QWidget, int | None]]:
    """Visible widgets whose ``name`` (objectName) or ``text`` matches, as (widget, None),
    and tab titles as (tab bar, tab index). Mnemonic ampersands are ignored, so "Yes"
    matches a button labelled "&Yes"."""
    name = params.get("name")
    text = (params.get("text") or "").replace("&", "")
    if not name and not text:
        raise RpcError("give 'name' or 'text'", code=-32602)
    matches: list[tuple[QWidget, int | None]] = []
    for widget in QApplication.allWidgets():
        if not widget.isVisible():
            continue
        if (
            name
            and widget.objectName() == name
            or text
            and text in [value.replace("&", "") for value in _texts(widget).values()]
        ):
            matches.append((widget, None))
        if text and isinstance(widget, QTabBar):
            matches.extend(
                (widget, index) for index in range(widget.count()) if widget.tabText(index).replace("&", "") == text
            )
    return matches


def _locate(params: dict) -> list[dict]:
    """Screen rectangles of the widgets and tabs ``_matching`` finds."""
    located = []
    for widget, tab in _matching(params):
        if tab is None:
            located.append({"class": type(widget).__name__, "name": widget.objectName(), "rect": _global_rect(widget)})
            continue
        rect = widget.tabRect(tab)
        top_left = widget.mapToGlobal(rect.topLeft())
        located.append(
            {
                "class": "tab",
                "name": widget.objectName(),
                "rect": [top_left.x(), top_left.y(), rect.width(), rect.height()],
            }
        )
    return located


def _click(params: dict) -> dict:
    """Click the first match, or the one at ``index`` in dev.locate's order where a text is
    on screen twice, inside Qt once the reply is sent: a button is clicked, a tab
    selected, any other widget gets a left click at its centre. Unlike xdotool this needs
    no screen coordinates, which a window manager's placement can make stale. ``at``,
    a screen point from dev.widgets' rectangles, picks the widget there instead, for the
    many buttons that have neither a name nor a text."""
    if params.get("at"):
        point = QPoint(*params["at"])
        widget = QApplication.widgetAt(point)
        if widget is None:
            raise RpcError(f"no widget at {params['at']}")
        if isinstance(widget, QAbstractButton):
            QTimer.singleShot(0, widget.click)
        else:
            local = widget.mapFromGlobal(point)
            QTimer.singleShot(
                0,
                lambda: QTest.mouseClick(widget, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, local),
            )
        return {"class": type(widget).__name__, "name": widget.objectName(), "tab": None}
    matches = _matching(params)
    if not matches:
        raise RpcError(f"nothing visible matches {params.get('name') or params.get('text')!r}")
    index = int(params.get("index") or 0)
    if not 0 <= index < len(matches):
        raise RpcError(f"'index' {index} is past the {len(matches)} matches", code=-32602)
    widget, tab = matches[index]
    if tab is not None:
        QTimer.singleShot(0, lambda: widget.setCurrentIndex(tab))
    elif isinstance(widget, QAbstractButton):
        QTimer.singleShot(0, widget.click)
    else:
        QTimer.singleShot(
            0,
            lambda: QTest.mouseClick(
                widget, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, widget.rect().center()
            ),
        )
    return {"class": type(widget).__name__, "name": widget.objectName(), "tab": tab}


def _trigger_action(params: dict) -> dict:
    """Trigger a menu or toolbar action by its text, or by its object ``name`` where two
    share a text, once the reply is sent. Menu entries are actions, not widgets, so
    ``dev.click`` cannot reach them. Mnemonic ampersands are ignored."""
    name = params.get("name")
    text = (params.get("text") or "").replace("&", "")
    for action in iface.mainWindow().findChildren(QAction):
        matches = action.objectName() == name if name else action.text().replace("&", "") == text
        if matches and action.isEnabled():
            QTimer.singleShot(0, action.trigger)
            return {"text": action.text()}
    raise RpcError(f"no enabled action {name or text!r}")


def _tree_drop(params: dict) -> dict:
    """A drag and drop onto a tree row, as the tree's own drags deliver it: ``tree`` is the
    tree widget's class name, ``mime`` and ``payload`` what the drag carries, ``itemId`` the
    row (an id any of its item roles holds) and ``placement`` above, on or below it.
    ``modifiers`` as for dev.mouse. A real drag runs its own event loop inside the mouse
    move that starts it, which QTest cannot drive."""
    tree = next(
        (w for w in QApplication.allWidgets() if type(w).__name__ == params.get("tree") and w.isVisible()), None
    )
    if not isinstance(tree, QTreeWidget):
        raise RpcError(f"no visible tree of class {params.get('tree')!r}", code=-32602)
    wanted = params.get("itemId")
    target = None
    items = QTreeWidgetItemIterator(tree)
    while items.value() is not None:
        item = items.value()
        held = [item.data(0, Qt.ItemDataRole.UserRole + offset) for offset in range(6)]
        if any(value == wanted or (isinstance(value, (list, tuple)) and wanted in value) for value in held):
            target = item
            break
        items += 1
    if target is None:
        raise RpcError(f"no row holds the id {wanted!r}", code=-32602)
    tree.scrollToItem(target)
    rect = tree.visualItemRect(target)
    y = {"above": rect.top() + 1, "on": rect.center().y(), "below": rect.bottom() - 1}.get(params.get("placement"))
    if y is None:
        raise RpcError("'placement' must be above, on or below", code=-32602)
    pos = QPointF(rect.left() + 40, y)
    mime = QMimeData()
    mime.setData(str(params.get("mime")), json.dumps(params.get("payload")).encode())
    modifiers = Qt.KeyboardModifier.NoModifier
    for modifier in params.get("modifiers") or []:
        modifiers |= _MODIFIERS[modifier]
    move, left = Qt.DropAction.MoveAction, Qt.MouseButton.LeftButton
    viewport = tree.viewport()
    QApplication.sendEvent(viewport, QDragEnterEvent(pos.toPoint(), move, mime, left, modifiers))
    moved = QDragMoveEvent(pos.toPoint(), move, mime, left, modifiers)
    QApplication.sendEvent(viewport, moved)
    if moved.isAccepted():
        QApplication.sendEvent(viewport, QDropEvent(pos, move, mime, left, modifiers))
    return {"accepted": moved.isAccepted()}


def _type(params: dict) -> dict:
    """Keyboard input inside Qt, for a display xdotool cannot reach: ``text`` typed and
    then each of ``keys`` (Qt key names such as Return, Escape, Down) pressed, in the
    widget ``name`` or ``placeholder`` picks, else the one that has the focus. ``clear``
    empties the widget first."""
    if params.get("name") or params.get("placeholder"):
        matches = _matching({"name": params.get("name"), "text": params.get("placeholder")})
        widget = matches[0][0] if matches else None
    else:
        widget = QApplication.focusWidget()
    if widget is None:
        raise RpcError("no widget to type into")
    widget.setFocus()
    if params.get("clear") and hasattr(widget, "clear"):
        widget.clear()
    if params.get("text"):
        QTest.keyClicks(widget, str(params["text"]))
    for name in params.get("keys") or []:
        key = getattr(Qt.Key, f"Key_{name}", None)
        if key is None:
            raise RpcError(f"unknown key {name!r}", code=-32602)
        QTest.keyClick(widget, key)
    return {"class": type(widget).__name__, "name": widget.objectName()}


def _close_dialog(_params: dict) -> dict:
    """What the open modal dialog is, and dismiss it as Escape would."""
    dialog = QApplication.activeModalWidget()
    if dialog is None:
        raise RpcError("no modal dialog is open")
    described = {"class": type(dialog).__name__, "title": dialog.windowTitle()}
    described["text"] = dialog.text() if isinstance(dialog, QMessageBox) else ""
    QTimer.singleShot(0, dialog.reject if isinstance(dialog, QDialog) else dialog.close)
    return described


def _close_popup(_params: dict) -> dict:
    """The open popup menu's entries, and close it. A context menu holds the call that
    opened it until it closes, so this comes in on a second connection."""
    popup = QApplication.activePopupWidget()
    if popup is None:
        raise RpcError("no popup is open")
    entries = [action.text() for action in popup.actions() if not action.isSeparator()]
    popup.close()
    return {"entries": entries}


_BUTTONS = {
    "left": Qt.MouseButton.LeftButton,
    "right": Qt.MouseButton.RightButton,
    "middle": Qt.MouseButton.MiddleButton,
}
_MODIFIERS = {
    "shift": Qt.KeyboardModifier.ShiftModifier,
    "ctrl": Qt.KeyboardModifier.ControlModifier,
    "alt": Qt.KeyboardModifier.AltModifier,
}


def _mouse(params: dict) -> dict:
    """Mouse input to a widget in its own pixel coordinates.

    ``target`` is ``map`` (the canvas, the default) or ``widget:<objectName>``;
    ``action`` is click, double, press, move, release or drag; ``pos`` is [x, y] and a
    drag also takes ``to``. ``button`` (left, right, middle) and ``modifiers`` (a list of
    shift, ctrl, alt) are optional.
    """
    target = params.get("target") or "map"
    widget = iface.mapCanvas().viewport() if target == "map" else _find_widget(target)
    if widget is None:
        raise RpcError(f"no visible widget for target {target!r}")
    if isinstance(widget, QAbstractScrollArea):
        # A tree or list takes its mouse on the viewport, as the map does.
        widget = widget.viewport()
    button = _BUTTONS[params.get("button") or "left"]
    modifiers = Qt.KeyboardModifier.NoModifier
    for modifier in params.get("modifiers") or []:
        modifiers |= _MODIFIERS[modifier]
    pos = QPoint(*params["pos"])
    action = params.get("action") or "click"
    if action == "click":
        QTest.mouseClick(widget, button, modifiers, pos)
    elif action == "double":
        QTest.mouseDClick(widget, button, modifiers, pos)
    elif action == "press":
        QTest.mousePress(widget, button, modifiers, pos)
    elif action == "release":
        QTest.mouseRelease(widget, button, modifiers, pos)
    elif action in ("move", "drag"):
        end = QPoint(*params["to"]) if action == "drag" else pos
        start = pos if action == "drag" else widget.mapFromGlobal(QCursor.pos())
        if action == "drag":
            QTest.mousePress(widget, button, modifiers, start)
        held = button if action == "drag" else Qt.MouseButton.NoButton
        # QTest.mouseMove carries no button state, so a drag's moves are sent by hand.
        steps = 10
        for step in range(1, steps + 1):
            point = start + (end - start) * step / steps
            event = QMouseEvent(QEvent.Type.MouseMove, QPointF(point), Qt.MouseButton.NoButton, held, modifiers)
            QApplication.sendEvent(widget, event)
            QApplication.processEvents()
        if action == "drag":
            QTest.mouseRelease(widget, button, modifiers, end)
    else:
        raise RpcError(f"unknown mouse action {action!r}", code=-32602)
    return {"target": target, "action": action}


def _map_pixel(params: dict) -> list[float]:
    """Canvas pixel [x, y] of ``lon``/``lat``, for aiming ``dev.mouse`` at a map position."""
    canvas = iface.mapCanvas()
    transform = QgsCoordinateTransform(
        QgsCoordinateReferenceSystem("EPSG:4326"), canvas.mapSettings().destinationCrs(), QgsProject.instance()
    )
    pixel = canvas.getCoordinateTransform().transform(transform.transform(QgsPointXY(params["lon"], params["lat"])))
    return [pixel.x(), pixel.y()]


def _timeline_zoom(params: dict) -> dict:
    """Zoom the timeline by ``steps`` wheel notches (positive in, negative out), which a
    script has no wheel for."""
    ruler = _Active.editor.timeline_dock.ruler
    steps = int(params.get("steps") or 0)
    for _ in range(abs(steps)):
        ruler.zoom(1 if steps > 0 else -1)
    return {"dayWidth": ruler.day_width}


def _map_view(params: dict) -> dict:
    """Show ``bbox`` ([west, south, east, north] in degrees) on the map, for a test that
    needs a known view; without it, just say what the map shows."""
    canvas = iface.mapCanvas()
    to_canvas = QgsCoordinateTransform(
        QgsCoordinateReferenceSystem("EPSG:4326"), canvas.mapSettings().destinationCrs(), QgsProject.instance()
    )
    if params.get("bbox"):
        west, south, east, north = params["bbox"]
        canvas.setExtent(to_canvas.transformBoundingBox(QgsRectangle(west, south, east, north)))
        canvas.refresh()
    to_degrees = QgsCoordinateTransform(
        canvas.mapSettings().destinationCrs(), QgsCoordinateReferenceSystem("EPSG:4326"), QgsProject.instance()
    )
    shown = to_degrees.transformBoundingBox(canvas.extent())
    return {
        "bbox": [shown.xMinimum(), shown.yMinimum(), shown.xMaximum(), shown.yMaximum()],
        "scale": canvas.scale(),
        "metresPerPixel": canvas.mapUnitsPerPixel(),
    }


def _map_layers(params: dict) -> list[dict]:
    """The project's layers as the layer tree has them, the topmost first, and whether
    each is drawn; with ``visible`` (true or false), switch the layers whose names are
    in ``names`` (all of them without it) on or off first. For finding which layer a
    cost or a leak on every redraw belongs to."""
    root = QgsProject.instance().layerTreeRoot()
    if isinstance(params.get("visible"), bool):
        names = params.get("names")
        for node in root.findLayers():
            if names is None or node.name() in names:
                node.setItemVisibilityChecked(params["visible"])
    return [
        {"name": node.name(), "visible": node.isVisible(), "features": _feature_count(node.layer())}
        for node in root.findLayers()
    ]


def _feature_count(layer) -> int | None:
    return layer.featureCount() if isinstance(layer, QgsVectorLayer) else None


def _schedule_reload(params: dict) -> dict:
    # After the reply is sent: unloading the plugin stops this server.
    QTimer.singleShot(50, _reload_plugin)
    return {"reloading": _package_name()}


def _reload_plugin() -> None:
    """Reload every module of the plugin from disk, not only the ones QGIS tracks.

    qgis.utils.reloadPlugin() forgets modules imported through the ``plugin``
    alias, so a plain reload would keep running the old code.
    """
    from qgis import utils

    package = _package_name()
    utils.unloadPlugin(package)
    stale = [name for name in sys.modules if name in ("plugin", package) or name.startswith(("plugin.", package + "."))]
    for name in stale:
        del sys.modules[name]
    utils.loadPlugin(package)
    utils.startPlugin(package)
    log_info(f"Reloaded {package} ({len(stale)} modules)")


def _schedule_restart(params: dict) -> dict:
    # A hard exit: QgsApplication.exit() can hang in shutdown with network-backed layers
    # open. The development container's entrypoint starts QGIS again.
    QTimer.singleShot(50, lambda: os._exit(0))
    return {"restarting": True}
