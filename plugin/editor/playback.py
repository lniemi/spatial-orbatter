"""Scenario playback: ORBAT Mapper's play button, speed keys and loop markers.

ORBAT Mapper sets the playback speed as scenario time per real second, 15 hours by
default, whatever the frame rate. ``>`` doubles the speed and ``<`` halves it. With
looping on and both markers set, the clock jumps back to the start marker when it reaches
the end marker. Here a timer ticks up to 60 times a second and advances the clock by the
real time passed; the units move as sprites meanwhile (see unit_sprites).
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from qgis.PyQt.QtCore import QObject, QTimer, pyqtSignal

if TYPE_CHECKING:
    from plugin.editor.session import ScenarioSession

#: Scenario milliseconds per 60 fps frame: ``playbackSpeed``'s default of 15 hours of
#: scenario time a second.
DEFAULT_SPEED = 15 * 60 * 1000
FRAME_INTERVAL_MS = 16
#: The speed is the default doubled or halved this many times: from about 13 scenario
#: seconds a second to 160 days a second.
MIN_EXPONENT, MAX_EXPONENT = -12, 8


class Playback(QObject):
    #: Playing, speed, looping or a marker changed.
    stateChanged = pyqtSignal()

    def __init__(self, session: ScenarioSession, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self.exponent = 0
        self.loop = False
        self.start_marker: int | None = None
        self.end_marker: int | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(FRAME_INTERVAL_MS)
        self._timer.timeout.connect(self._tick)
        self._last_tick = 0.0
        session.scenarioReplaced.connect(self.stop)

    @property
    def playing(self) -> bool:
        return self._timer.isActive()

    def toggle(self) -> None:
        if self.playing:
            self.stop()
        else:
            self.play()

    def play(self) -> None:
        if self.session.is_open and not self.playing:
            self._last_tick = time.monotonic()
            self.session.set_time_animation("playback", True)
            self._timer.start()
            self.stateChanged.emit()

    def stop(self) -> None:
        if self.playing:
            self._timer.stop()
            self.session.set_time_animation("playback", False)
            self.stateChanged.emit()

    @property
    def speed(self) -> float:
        """Scenario milliseconds per 60 fps frame."""
        return DEFAULT_SPEED * 2.0**self.exponent

    def set_exponent(self, exponent: int) -> None:
        exponent = max(MIN_EXPONENT, min(MAX_EXPONENT, int(exponent)))
        if exponent != self.exponent:
            self.exponent = exponent
            self.stateChanged.emit()

    def faster(self) -> None:
        self.set_exponent(self.exponent + 1)

    def slower(self) -> None:
        self.set_exponent(self.exponent - 1)

    def set_loop(self, loop: bool) -> None:
        self.loop = loop
        self.stateChanged.emit()

    def add_marker(self, timestamp: int) -> None:
        """The first marker is the start, the second the end; after that a marker before
        the end moves the start and any other moves the end."""
        if self.start_marker is None:
            self.start_marker = timestamp
        elif self.end_marker is None:
            self.end_marker = timestamp
        elif timestamp < self.end_marker:
            self.start_marker = timestamp
        else:
            self.end_marker = timestamp
        if self.end_marker is not None and self.start_marker > self.end_marker:
            self.start_marker, self.end_marker = self.end_marker, self.start_marker
        self.stateChanged.emit()

    def clear_markers(self) -> None:
        self.start_marker = self.end_marker = None
        self.stateChanged.emit()

    def speed_text(self) -> str:
        """Scenario time per real second, as ORBAT Mapper plays it."""
        per_second = self.speed * 60 / 1000
        for unit, seconds in (("d", 86400), ("h", 3600), ("min", 60)):
            if per_second >= seconds:
                return f"{per_second / seconds:g} {unit}/s"
        return f"{per_second:g} s/s"

    def _tick(self) -> None:
        now = time.monotonic()
        elapsed_ms = (now - self._last_tick) * 1000
        self._last_tick = now
        timestamp = self.session.store.state.current_time + round(self.speed * elapsed_ms * 60 / 1000)
        if self.loop and self.start_marker is not None and self.end_marker is not None and timestamp >= self.end_marker:
            timestamp = self.start_marker
        self.session.set_time(timestamp)
