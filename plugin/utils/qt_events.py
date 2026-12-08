"""Pointer positions and modifiers of input events on both Qt 5 and Qt 6.

Qt 6 dropped ``globalPos()`` from mouse events, ``pos()`` from wheel and drag events and
``keyboardModifiers()`` from drop events; Qt 5 has no ``globalPosition()`` before 5.15.
"""

from qgis.PyQt.QtCore import QPoint


def event_pos(event) -> QPoint:
    """Where the pointer is in the widget that got the event."""
    if hasattr(event, "position"):
        return event.position().toPoint()
    return event.pos()


def event_global_pos(event) -> QPoint:
    """Where the pointer is on the screen."""
    if hasattr(event, "globalPosition"):
        return event.globalPosition().toPoint()
    return event.globalPos()


def drop_modifiers(event):
    """The keys held during a drag or drop."""
    if hasattr(event, "modifiers"):
        return event.modifiers()
    return event.keyboardModifiers()
