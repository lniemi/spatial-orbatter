"""The timeline dock: ORBAT Mapper's unit breadcrumbs over its time ruler.

The ruler keeps the current time at its centre under a red marker and moves the scale:
drag to scrub, click to jump to the nearest quarter hour, wheel to zoom. Day and hour
ticks are laid out in the scenario's time zone.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qgis.gui import QgsDockWidget
from qgis.PyQt.QtCore import QDateTime, QPointF, QRectF, Qt, QTime, QTimer, pyqtSignal
from qgis.PyQt.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap
from qgis.PyQt.QtWidgets import (
    QWIDGETSIZE_MAX,
    QHBoxLayout,
    QLabel,
    QMenu,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from plugin.editor import symbols
from plugin.editor.changes_panel import ChangesPanel
from plugin.editor.style import PanelColors, font

if TYPE_CHECKING:
    from plugin.editor.session import ScenarioSession

DAY_MS = 86_400_000
QUARTER_HOUR_MS = 900_000
DAY_WIDTH_DEFAULT = 100.0
ZOOM_STEP = 40.0
DAY_WIDTH_MIN = 5.0
#: A layout of the scale reaches this far past the window, so the window can slide
#: through a whole major before a new one is laid out.
LAYOUT_MARGIN_MS = {True: 32 * DAY_MS, False: DAY_MS}


class Breadcrumbs(QWidget):
    """Side > group > parents > active unit; each crumb lists its siblings, and a last
    ``…`` crumb lists the unit's subordinates."""

    def __init__(self, session: ScenarioSession, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self.row = QHBoxLayout(self)
        self.row.setContentsMargins(12, 8, 12, 8)
        self.row.setSpacing(6)
        session.selectionChanged.connect(self.rebuild)
        session.changed.connect(lambda _changes: self.rebuild())
        session.scenarioReplaced.connect(self.rebuild)

    def rebuild(self) -> None:
        while self.row.count():
            widget = self.row.takeAt(0).widget()
            if widget is not None:
                widget.deleteLater()
        store = self.session.store
        unit = store.state.unit_map.get(self.session.active_unit_id) if store else None
        self.setVisible(unit is not None)
        if unit is None:
            return
        state = store.state
        side, group, parents = store.unit_hierarchy(unit["id"])
        self.row.addStretch(1)
        if side:
            self._crumb(side["name"], None, [(state.side_map[s]["name"], None) for s in state.sides])
        if group:
            self._separator()
            self._crumb(
                group.get("name") or "Units", None, [(state.side_group_map[g]["name"], None) for g in side["groups"]]
            )
        for entity in [*parents, unit]:
            self._separator()
            siblings = (store.entity(entity.get("_pid")) or {}).get("subUnits") or [entity["id"]]
            self._crumb(
                entity.get("shortName") or entity.get("name") or "",
                entity,
                [(state.unit_map[s].get("name") or "", state.unit_map[s]) for s in siblings if s in state.unit_map],
            )
        if unit["subUnits"]:
            self._separator()
            self._crumb("…", None, [(state.unit_map[s].get("name") or "", state.unit_map[s]) for s in unit["subUnits"]])
        self.row.addStretch(1)

    def _separator(self) -> None:
        label = QLabel("›")
        label.setStyleSheet(f"color: {PanelColors(self.palette()).muted_text.name()};")
        self.row.addWidget(label)

    def _crumb(self, text: str, unit: dict | None, choices: list[tuple[str, dict | None]]) -> None:
        store = self.session.store
        button = QToolButton()
        button.setText(text)
        button.setAutoRaise(True)
        button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        if unit is not None:
            pixmap = symbols.symbol_pixmap(
                store.unit_sidc(unit),
                {**symbols.tree_symbol_options(store, unit), "size": 15},
                self.devicePixelRatioF(),
            )
            if pixmap is not None:
                button.setIcon(QIcon(pixmap))
        menu = QMenu(button)
        for label, choice in choices:
            action = menu.addAction(label)
            if choice is None:
                action.setEnabled(False)
            else:
                action.triggered.connect(lambda _checked=False, unit_id=choice["id"]: self.session.select_unit(unit_id))
        button.setMenu(menu)
        self.row.addWidget(button)


class TimelineRuler(QWidget):
    def __init__(self, session: ScenarioSession, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self.day_width = DAY_WIDTH_DEFAULT
        self.setFixedHeight(71)
        # The ruler paints all of itself, and says so: otherwise each frame of playback
        # repaints the dock behind it too, whose title bar measures its text and so waits
        # on Qt's font lock whenever a render thread is labelling the map.
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setMouseTracking(True)
        self._press: tuple[float, int] | None = None
        self._dragging = False
        self._hover_x: float | None = None
        self._histogram: tuple[dict, int] | None = None
        self._histogram_revision: int | None = None
        self._scale_key: tuple | None = None
        self._scale: list[tuple] = []
        self._scale_picture: tuple[tuple, int, QPixmap] | None = None
        session.timeChanged.connect(lambda _t: self.update())
        session.changed.connect(lambda _changes: self.update())
        session.scenarioReplaced.connect(self.update)

    # -- geometry ------------------------------------------------------------------------

    def _ms_per_px(self) -> float:
        return DAY_MS / self.day_width

    def _time_at(self, x: float) -> int:
        return int(self.session.store.state.current_time + (x - self.width() / 2) * self._ms_per_px())

    def _x_at(self, timestamp: int) -> float:
        return self.width() / 2 + (timestamp - self.session.store.state.current_time) / self._ms_per_px()

    def _histogram_data(self) -> tuple[dict, int]:
        store = self.session.store
        if self._histogram is None or self._histogram_revision != store.revision:
            self._histogram = store.time_histogram()
            self._histogram_revision = store.revision
        return self._histogram

    # -- painting -------------------------------------------------------------------------

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        colors = PanelColors(self.palette())
        width = self.width()
        painter.fillRect(self.rect(), colors.base)
        painter.fillRect(0, 0, width, 1, colors.border)
        if not self.session.is_open:
            painter.end()
            return
        state = self.session.store.state
        events_top, major_top, minor_top = 15, 31, 55

        histogram, _peak = self._histogram_data()
        bin_width = max(self.day_width / 24, 8)
        painter.setPen(QPen(QColor("#6b7280"), 1))
        painter.setBrush(colors.histogram)
        for hour, _count in histogram.items():
            x = self._x_at(hour)
            if -bin_width < x < width + bin_width:
                painter.drawRoundedRect(QRectF(x - bin_width / 2, events_top + 4, bin_width, 8), 3, 3)

        self._paint_scale(painter, colors, major_top, minor_top)

        painter.setPen(QPen(QColor("#6b7280"), 1))
        painter.setBrush(colors.event)
        for event_id in state.events:
            x = self._x_at(state.event_map[event_id]["startTime"])
            if -8 < x < width + 8:
                painter.drawEllipse(QPointF(x, events_top + 8), 8, 8)

        center = width / 2
        marker = QPainterPath()
        marker.moveTo(center - 9, 2)
        marker.lineTo(center + 9, 2)
        marker.lineTo(center, 13)
        marker.closeSubpath()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(colors.now_marker)
        painter.drawPath(marker)

        if self._hover_x is not None:
            hover_color = QColor(colors.now_marker)
            hover_color.setAlphaF(0.5)
            painter.fillRect(QRectF(self._hover_x - 1, 0, 2, self.height()), hover_color)
            painter.setFont(font(self.font(), 12))
            painter.setPen(colors.now_marker)
            text = self.session.format_time(self._time_at(self._hover_x))
            painter.drawText(QRectF(0, 0, width - 6, 14), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop, text)
        painter.end()

    def _scale_layout(self, left: int, right: int) -> list[tuple]:
        """The scale from the major (a day, or a month when zoomed out) holding ``left``
        to past ``right``: (start, end, label, minors), each minor (start, end, text or
        None). Laid out again only when another major holds ``left`` or the zoom, the
        width or the time zone changed: the labels cost locale calls, too many for every
        frame of playback."""
        zone = self.session.time_zone()
        start = QDateTime.fromMSecsSinceEpoch(left, zone)
        month_mode = self.day_width <= 55
        if month_mode:
            major = QDateTime(start.date().addDays(1 - start.date().day()), QTime(0, 0), zone)
        else:
            major = QDateTime(start.date(), QTime(0, 0), zone)
        key = (self.day_width, self.width(), bytes(zone.id()), major.toMSecsSinceEpoch())
        if key == self._scale_key:
            return self._scale
        hour_step = next(
            step
            for limit, step in ((100, 12), (180, 6), (300, 4), (500, 2), (float("inf"), 1))
            if self.day_width < limit
        )
        majors = []
        limit = right + LAYOUT_MARGIN_MS[month_mode]
        while major.toMSecsSinceEpoch() < limit:
            following = major.addMonths(1) if month_mode else major.addDays(1)
            if month_mode:
                label = self.session.format_pattern(major.toMSecsSinceEpoch(), "MMM yyyy")
            else:
                label = self.session.format_pattern(
                    major.toMSecsSinceEpoch(), "ddd dd MMM" if self.day_width >= 100 else "dd MMM"
                )
            minors = []
            minor = major
            while minor.toMSecsSinceEpoch() < following.toMSecsSinceEpoch():
                step_end = minor.addDays(1) if month_mode else minor.addSecs(hour_step * 3600)
                text = None
                if month_mode or self.day_width >= 50:
                    text = self.session.format_pattern(minor.toMSecsSinceEpoch(), "dd" if month_mode else "HH")
                minors.append((minor.toMSecsSinceEpoch(), step_end.toMSecsSinceEpoch(), text))
                minor = step_end
            majors.append((major.toMSecsSinceEpoch(), following.toMSecsSinceEpoch(), label, minors))
            major = following
        self._scale_key, self._scale = key, majors
        return majors

    def _paint_scale(self, painter: QPainter, colors: PanelColors, major_top: int, minor_top: int) -> None:
        """The scale blitted from a picture three views wide, drawn anew only when the
        view scrolls out of it or the zoom, height or colours change: playback scrolls
        the ruler on every frame, and drawing every tick and label each time cost as
        much as the frame itself."""
        width, height = self.width(), self.height()
        ms_per_px = self._ms_per_px()
        left, right = self._time_at(0), self._time_at(width)
        span = right - left
        ratio = self.devicePixelRatioF()
        key = (ms_per_px, width, height, ratio, colors.text.rgb(), colors.muted_text.rgb())
        cache = self._scale_picture
        if cache is None or cache[0] != key or not (cache[1] <= left and right <= cache[1] + 3 * span):
            origin = left - span
            picture = QPixmap(max(1, round(3 * width * ratio)), max(1, round(height * ratio)))
            picture.setDevicePixelRatio(ratio)
            picture.fill(Qt.GlobalColor.transparent)
            drawer = QPainter(picture)
            drawer.setRenderHint(QPainter.RenderHint.Antialiasing)
            self._draw_scale(drawer, origin, origin + 3 * span, ms_per_px, colors, major_top, minor_top)
            drawer.end()
            cache = self._scale_picture = (key, origin, picture)
        painter.drawPixmap(QPointF(round((cache[1] - left) / ms_per_px), 0), cache[2])

    def _draw_scale(
        self,
        painter: QPainter,
        origin: int,
        end: int,
        ms_per_px: float,
        colors: PanelColors,
        major_top: int,
        minor_top: int,
    ) -> None:
        """The ticks and labels from ``origin`` to ``end``, x measured from ``origin``."""
        width = (end - origin) / ms_per_px
        major_font, minor_font = font(self.font(), 14), font(self.font(), 12)
        tick_pen = QPen(colors.muted_text, 1)
        for start, stop, label, minors in self._scale_layout(origin, end):
            if start >= end:
                break
            x0, x1 = (start - origin) / ms_per_px, (stop - origin) / ms_per_px
            painter.setPen(tick_pen)
            painter.drawLine(QPointF(x1, major_top), QPointF(x1, major_top + 24))
            painter.drawLine(QPointF(x0, major_top + 24), QPointF(x1, major_top + 24))
            painter.setFont(major_font)
            painter.setPen(colors.text)
            painter.drawText(QRectF(x0 + 2, major_top, max(0, x1 - x0 - 2), 24), Qt.AlignmentFlag.AlignVCenter, label)
            for minor_start, minor_end, text in minors:
                mx0, mx1 = (minor_start - origin) / ms_per_px, (minor_end - origin) / ms_per_px
                if mx1 <= 0 or mx0 >= width:
                    continue
                painter.setPen(tick_pen)
                painter.drawLine(QPointF(mx1, minor_top), QPointF(mx1, minor_top + 16))
                if text is not None:
                    painter.setFont(minor_font)
                    painter.setPen(colors.muted_text)
                    painter.drawText(
                        QRectF(mx0 + 2, minor_top, max(0, mx1 - mx0 - 2), 16), Qt.AlignmentFlag.AlignVCenter, text
                    )

    # -- interaction ------------------------------------------------------------------------

    def _event_at(self, x: float, y: float) -> str | None:
        if not 15 <= y <= 31:
            return None
        state = self.session.store.state
        return next((e for e in state.events if abs(self._x_at(state.event_map[e]["startTime"]) - x) <= 8), None)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.session.is_open:
            self._press = (event.pos().x(), self.session.store.state.current_time)
            self._dragging = False

    def mouseMoveEvent(self, event) -> None:
        self._hover_x = event.pos().x()
        if self._press is not None:
            start_x, start_time = self._press
            offset = event.pos().x() - start_x
            if self._dragging or abs(offset) > 5:
                if not self._dragging:
                    self._dragging = True
                    self.session.set_time_animation("timeline", True)
                self.session.set_time(int(start_time - offset * self._ms_per_px()))
        self.update()

    def mouseReleaseEvent(self, event) -> None:
        if self._press is None:
            return
        if not self._dragging:
            event_id = self._event_at(event.pos().x(), event.pos().y())
            if event_id:
                self.session.store.go_to_scenario_event(event_id)
                self.session.select_event(event_id)
            else:
                clicked = self._time_at(event.pos().x())
                self.session.set_time(round(clicked / QUARTER_HOUR_MS) * QUARTER_HOUR_MS)
        else:
            self.session.set_time_animation("timeline", False)
        self._press = None
        self._dragging = False

    def leaveEvent(self, event) -> None:
        self._hover_x = None
        self.update()

    def wheelEvent(self, event) -> None:
        self.zoom(1 if event.angleDelta().y() > 0 else -1)

    def zoom(self, direction: int) -> None:
        self.day_width = max(DAY_WIDTH_MIN, self.day_width + direction * ZOOM_STEP)
        self.update()

    def contextMenuEvent(self, event) -> None:
        if not self.session.is_open:
            return
        hovered = round(self._time_at(event.pos().x()) / QUARTER_HOUR_MS) * QUARTER_HOUR_MS
        menu = QMenu(self)
        label = menu.addAction(self.session.format_time(hovered))
        label.setEnabled(False)
        menu.addSeparator()
        menu.addAction("Zoom In", lambda: self.zoom(1))
        menu.addAction("Zoom Out", lambda: self.zoom(-1))
        menu.addAction("Add scenario event", lambda: self._add_event(hovered))
        menu.addAction("Hide timeline", lambda: self.window().findChild(TimelineDock).hide())
        menu.exec(event.globalPos())

    def _add_event(self, timestamp: int) -> None:
        day = self.session.scenario_datetime(timestamp).date().day()
        event_id = self.session.store.add_scenario_event({"title": f"Event {day}", "startTime": timestamp})
        self.session.select_event(event_id)


#: The Unit changes list's height when it opens, the web app's panel height.
CHANGES_HEIGHT = 288
#: The least it can be dragged down to: its two header rows, a few rows and its footer.
CHANGES_MIN_HEIGHT = 170


class TimelineDock(QgsDockWidget):
    #: The Unit changes list was shown or hidden.
    changesToggled = pyqtSignal(bool)

    def __init__(self, session: ScenarioSession, parent: QWidget | None = None) -> None:
        super().__init__("Timeline", parent)
        self.setObjectName("SpatialOrbatterTimelineDock")
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.breadcrumbs = Breadcrumbs(session)
        self.ruler = TimelineRuler(session)
        # The Unit changes list, over the timeline as in the web app; shut until asked for.
        self.changes = ChangesPanel(session)
        self.changes.setMinimumHeight(CHANGES_MIN_HEIGHT)
        self.changes.hide()
        self.changes.closed.connect(lambda: self.set_changes_shown(False))
        layout.addWidget(self.changes, 1)
        layout.addWidget(self.breadcrumbs)
        layout.addWidget(self.ruler)
        # As tall as the breadcrumbs and the ruler, never stretched by the dock area.
        content.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.setWidget(content)
        self.breadcrumbs.setFont(font(self.font(), 14, QFont.Weight.Normal))

    def _free_changes_height(self) -> None:
        self.changes.setMinimumHeight(CHANGES_MIN_HEIGHT)
        self.setMaximumHeight(QWIDGETSIZE_MAX)

    def set_changes_shown(self, on: bool) -> None:
        """The Unit changes list opened above the timeline, the dock grown to hold it, or
        shut again, the dock back to the timeline's own height."""
        if on == self.changes.isVisible():
            return
        content = self.widget()
        self.changes.setVisible(on)
        content.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred if on else QSizePolicy.Policy.Fixed
        )
        if on and not self.isFloating():
            # The dock area gives a dock that may grow anything between the least it
            # can take and most of the window, and resizeDocks does not settle it. A
            # floor and a ceiling at the wanted height for one pass of the layout do;
            # both are lifted so the dock can be dragged smaller or taller.
            self.changes.setMinimumHeight(CHANGES_HEIGHT)
            self.setMaximumHeight(self.height() + CHANGES_HEIGHT)
            QTimer.singleShot(150, self._free_changes_height)
        self.changesToggled.emit(on)
