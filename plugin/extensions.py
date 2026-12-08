"""Extension points: what another QGIS plugin may add to this one.

An add-on is an ordinary QGIS plugin. In its ``initGui`` it takes this plugin from
``qgis.utils.plugins["spatial_orbatter"]`` and registers on its ``extensions``::

    main = qgis.utils.plugins["spatial_orbatter"]
    entry = main.extensions.add_menu_entry("Open from my server…", open_dialog)
    main.extensions.add_request_headers(
        headers_for
    )  # headers_for(url) -> dict or None
    main.extensions.add_remote_method("myserver.status", status)

and hands the editor what it fetched with
``main.scenario_editor.open_external_scenario(scenario, "my server")``. In its ``unload``
it takes back what it added. ``API_VERSION`` goes up when something here changes in a way
an add-on has to follow; an add-on checks it before registering.
"""

from __future__ import annotations

from typing import Callable

from qgis.PyQt.QtCore import QObject, QUrl, pyqtSignal
from qgis.PyQt.QtNetwork import QNetworkRequest

from plugin.utils.debug_logger import log_warning

API_VERSION = 1


class MenuEntry:
    """One entry an add-on put into the scenario menu and the plugin's menu."""

    def __init__(self, text: str, callback: Callable[[], None], object_name: str = "", status_tip: str = "") -> None:
        self.text = text
        self.callback = callback
        self.object_name = object_name
        self.status_tip = status_tip


class Extensions(QObject):
    #: The menu entries changed: the menus that show them rebuild.
    menuChanged = pyqtSignal()
    #: A remote-control method was added or removed: a running server follows.
    remoteMethodsChanged = pyqtSignal()

    API_VERSION = API_VERSION

    def __init__(self) -> None:
        super().__init__()
        self._menu_entries: list[MenuEntry] = []
        self._header_providers: list[Callable[[str], dict | None]] = []
        self._remote_methods: dict[str, Callable[[dict], object]] = {}

    # Menu entries.

    def add_menu_entry(
        self, text: str, callback: Callable[[], None], object_name: str = "", status_tip: str = ""
    ) -> MenuEntry:
        """An entry in the scenario toolbar's menu and in the plugin's own menu. The
        returned entry is what ``remove_menu_entry`` takes."""
        entry = MenuEntry(text, callback, object_name, status_tip)
        self._menu_entries.append(entry)
        self.menuChanged.emit()
        return entry

    def remove_menu_entry(self, entry: MenuEntry) -> None:
        if entry in self._menu_entries:
            self._menu_entries.remove(entry)
            self.menuChanged.emit()

    def menu_entries(self) -> list[MenuEntry]:
        return list(self._menu_entries)

    # Headers for what the editor fetches (a unit's or an event's picture).

    def add_request_headers(self, provider: Callable[[str], dict | None]) -> None:
        """``provider(url)`` returns the headers a request to ``url`` should carry, or
        None when the URL is not its own. A provider answers only for its own server: what
        it returns goes out with the request."""
        if provider not in self._header_providers:
            self._header_providers.append(provider)

    def remove_request_headers(self, provider: Callable[[str], dict | None]) -> None:
        if provider in self._header_providers:
            self._header_providers.remove(provider)

    def request(self, url: str) -> QNetworkRequest:
        """The request for ``url``, with what the providers add for it."""
        request = QNetworkRequest(QUrl(url))
        for provider in self._header_providers:
            try:
                headers = provider(url)
            except Exception as error:  # an add-on's fault must not cost the picture
                log_warning(f"Extension request headers failed: {error!r}")
                continue
            for name, value in (headers or {}).items():
                request.setRawHeader(str(name).encode(), str(value).encode())
        return request

    # Remote-control methods.

    def add_remote_method(self, name: str, handler: Callable[[dict], object]) -> None:
        """A method of the remote-control API, named with the add-on's own prefix
        (``myserver.status``). ``handler(params)`` returns what JSON can carry and raises
        ``ValueError`` with the message the caller should read."""
        self._remote_methods[name] = handler
        self.remoteMethodsChanged.emit()

    def remove_remote_method(self, name: str) -> None:
        if self._remote_methods.pop(name, None) is not None:
            self.remoteMethodsChanged.emit()

    def remote_methods(self) -> dict[str, Callable[[dict], object]]:
        return dict(self._remote_methods)


#: The one registry: plugin.py hands it out as ``Plugin.extensions``.
registry = Extensions()
