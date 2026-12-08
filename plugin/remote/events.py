"""Change events for programs connected to the remote-control API.

The editor session's signals become events on the server's stream (GET /events) and in
``events.poll``:

- ``scenario``: another scenario was opened or created;
- ``changed``: an edit, undo or redo, with what it touched;
- ``selection``: the selected units or the active event;
- ``dirty``: the scenario gained or lost unsaved changes;
- ``time``: the scenario clock moved.

During playback the clock moves thirty times a second, so after a ``time`` event the
next one waits a quarter of a second and carries the latest time.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qgis.PyQt.QtCore import QObject, QTimer

if TYPE_CHECKING:
    from plugin.editor.session import ScenarioSession
    from plugin.remote.server import RemoteControlServer
    from plugin.scenario.store import Changes

TIME_EVENT_INTERVAL_MS = 250


def register_scenario_events(server: RemoteControlServer, session: ScenarioSession) -> None:
    _EventHub(server, session)


class _EventHub(QObject):
    """A child of the server, so its connections to the session end with the server."""

    def __init__(self, server: RemoteControlServer, session: ScenarioSession) -> None:
        super().__init__(server)
        self.server = server
        self.session = session
        self._dirty = session.is_dirty
        self._time_pending = False
        self._time_timer = QTimer(self)
        self._time_timer.setSingleShot(True)
        self._time_timer.setInterval(TIME_EVENT_INTERVAL_MS)
        self._time_timer.timeout.connect(self._time_due)
        session.scenarioReplaced.connect(self._scenario)
        session.changed.connect(self._changed)
        session.selectionChanged.connect(self._selection)
        session.dirtyChanged.connect(self._dirty_changed)
        session.timeChanged.connect(self._time)

    def _scenario(self) -> None:
        state = self.session.store.state
        self.server.publish(
            "scenario",
            {"id": state.id, "name": state.info.get("name"), "time": state.current_time, "units": len(state.unit_map)},
        )

    def _changed(self, changes: Changes) -> None:
        self.server.publish(
            "changed",
            {
                "label": changes.label,
                "units": sorted(changes.units),
                "structure": changes.structure,
                "events": changes.events,
                "layers": changes.layers,
                "catalogs": changes.catalogs,
                "info": changes.info,
                "everything": changes.everything,
                "revision": self.session.store.revision,
            },
        )

    def _selection(self) -> None:
        session = self.session
        self.server.publish(
            "selection",
            {
                "unitIds": list(session.selected_unit_ids),
                "active": session.active_unit_id or None,
                "event": session.active_event_id or None,
            },
        )

    def _dirty_changed(self, dirty: bool) -> None:
        # The session reports the flag after every change; only a flip is news.
        if dirty != self._dirty:
            self._dirty = dirty
            self.server.publish("dirty", {"dirty": dirty})

    def _time(self, _timestamp: int) -> None:
        if self._time_timer.isActive():
            self._time_pending = True
        else:
            self._publish_time()

    def _time_due(self) -> None:
        if self._time_pending:
            self._publish_time()

    def _publish_time(self) -> None:
        self._time_pending = False
        if self.session.store is None:
            return
        timestamp = self.session.store.state.current_time
        self.server.publish("time", {"t": timestamp, "timeText": self.session.format_time(timestamp)})
        self._time_timer.start()
