"""Keeping the main thread off Qt's font lock while the clock moves.

Any question about a font, and so any text a widget draws, takes Qt's one font lock
(``QFontPrivate::engineForScript``). A render thread labelling a vector-tile base map
takes that lock again and again for most of the render, and the main thread then waits
for it: playback stood still 150 to 240 ms at every redraw of the map, which a scenario
causes whenever a feature or control measure appears, moves or goes. Nothing here makes
the render faster; it keeps the main thread from asking while one runs.

- ``RenderProgressText``: QGIS shows a busy bar in its status bar while the map renders,
  and every repaint of it measures its text, though a busy bar has none. With the text
  switched off it asks nothing, so the text is off while the clock moves. It also puts
  off the canvas's showing of a render's progress (every 250 ms of a render the whole
  map is repainted with what is drawn so far, and whatever lies over it with it): a
  render that playback caused shows when it is done.
- ``RefreshHold``: the panels follow a moving clock a few times a second and draw text
  when they do. A refresh that falls in a render waits until the render is done.

What moves on every frame draws no text at all: the map clock and the unit labels are
pictures made once, and the timeline ruler says it is opaque so the dock behind it, whose
title bar measures its text, is not repainted with it.

A widget that lies over the map is repainted whenever the map under it is, text and all.
QGIS's message bar lies over the map's top edge whenever it has something to say, so
what repaints the map on every frame leaves the strip under it alone (``covered_top``):
nothing there shows anyway. The pointer's location, which the map does show through,
keeps its text as a picture.
"""

from __future__ import annotations

from typing import Callable

from qgis.PyQt.QtCore import QObject, QPoint, QRectF, QTimer
from qgis.PyQt.QtWidgets import QProgressBar

#: The canvas's interval for showing a render's progress while the clock moves: longer
#: than any render.
NO_PROGRESS_UPDATES_MS = 600_000

#: A panel's refresh waits for the map no longer than this; renders that follow one
#: another without a pause would otherwise keep the panels still.
MAX_HOLD_MS = 1000


def covered_top(canvas, message_bar) -> int:
    """How many pixels of the canvas, from its top, QGIS's message bar covers: 0 when the
    bar is hidden or does not span the canvas."""
    if message_bar is None or not message_bar.isVisible():
        return 0
    top_left = canvas.mapFromGlobal(message_bar.mapToGlobal(QPoint(0, 0)))
    if top_left.x() > 0 or top_left.x() + message_bar.width() < canvas.width() or top_left.y() > 0:
        return 0
    return max(0, min(canvas.height(), top_left.y() + message_bar.height()))


def uncovered(canvas, message_bar) -> QRectF:
    """The canvas without what the message bar covers, for an item's ``update``."""
    top = covered_top(canvas, message_bar)
    return QRectF(0, top, canvas.width(), max(0, canvas.height() - top))


class RenderProgressText:
    def __init__(self, iface, session) -> None:
        self._iface = iface
        self._session = session
        self._silenced: list[QProgressBar] = []
        self._update_interval: int | None = None
        session.timeAnimationChanged.connect(self._on_time_animation)

    def dispose(self) -> None:
        self._session.timeAnimationChanged.disconnect(self._on_time_animation)
        self._on_time_animation(False)

    def _on_time_animation(self, active: bool) -> None:
        canvas = self._iface.mapCanvas()
        if not active:
            for bar in self._silenced:
                bar.setTextVisible(True)
            self._silenced = []
            if self._update_interval is not None:
                canvas.setMapUpdateInterval(self._update_interval)
                self._update_interval = None
            return
        if not self._silenced:
            bars = self._iface.mainWindow().statusBar().findChildren(QProgressBar)
            self._silenced = [bar for bar in bars if bar.isTextVisible()]
            for bar in self._silenced:
                bar.setTextVisible(False)
        if self._update_interval is None:
            self._update_interval = canvas.mapUpdateInterval()
            canvas.setMapUpdateInterval(NO_PROGRESS_UPDATES_MS)


class RefreshHold(QObject):
    """``session.refresh_hold``: see ``ScenarioSession.refresh_between_renders``."""

    def __init__(self, canvas, session) -> None:
        super().__init__(session)
        self._canvas = canvas
        self._session = session
        # Insertion-ordered, and a refresh asked for twice runs once.
        self._held: dict[Callable[[], None], None] = {}
        self._limit = QTimer(self)
        self._limit.setSingleShot(True)
        self._limit.setInterval(MAX_HOLD_MS)
        self._limit.timeout.connect(self._release)
        canvas.mapCanvasRefreshed.connect(self._release)
        session.timeAnimationChanged.connect(self._release)
        session.scenarioReplaced.connect(self._held.clear)

    def dispose(self) -> None:
        self._canvas.mapCanvasRefreshed.disconnect(self._release)
        self._held.clear()

    def hold(self, refresh: Callable[[], None]) -> bool:
        """True when ``refresh`` should not run now; it is then called when the map has
        finished rendering."""
        if not self._session.time_animation or not self._canvas.isDrawing():
            return False
        if not self._held:
            self._limit.start()
        self._held[refresh] = None
        return True

    def _release(self, *_args) -> None:
        self._limit.stop()
        held, self._held = self._held, {}
        for refresh in held:
            refresh()
