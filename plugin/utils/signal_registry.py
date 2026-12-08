"""Bookkept Qt signal connections that can all be torn down at once.

Shared by the recorders (workflow activity, unit movement): anything that
hooks project/layer signals while armed must disconnect *everything* on
disarm, including signals on layers that may already be deleted — hence the
per-connection try/except on teardown.
"""

from typing import Any, Callable, List, Tuple


class SignalRegistry:
    """Mixin: ``_connect`` / ``_connect_layer`` register, ``_disconnect_all`` tears down."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        # Cooperative: QObject subclasses mix this in, and the explicit
        # SignalRegistry.__init__(self) call must not upset either MRO.
        super().__init__(*args, **kwargs)
        self._connections: List[Tuple[Any, Callable]] = []
        self._layer_connections: List[Tuple[Any, str, Callable]] = []

    def _connect(self, signal: Any, slot: Callable) -> None:
        signal.connect(slot)
        self._connections.append((signal, slot))

    def _connect_layer(self, layer: Any, signal_name: str, slot: Callable) -> None:
        signal = getattr(layer, signal_name, None)
        if signal is None:
            return
        signal.connect(slot)
        self._layer_connections.append((layer, signal_name, slot))

    def _disconnect_all(self) -> None:
        for signal, slot in self._connections:
            try:
                signal.disconnect(slot)
            except Exception:
                pass
        self._connections.clear()
        for layer, signal_name, slot in self._layer_connections:
            try:
                getattr(layer, signal_name).disconnect(slot)
            except Exception:
                pass
        self._layer_connections.clear()
