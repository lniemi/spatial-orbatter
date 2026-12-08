"""The Events tab: ORBAT Mapper's list of scenario events on a vertical time rail."""

from __future__ import annotations

from typing import TYPE_CHECKING

from qgis.PyQt.QtCore import QPointF, QRect, QSize, Qt, QTimer
from qgis.PyQt.QtGui import QFont, QFontMetrics, QPainter, QPen
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

from plugin.editor.session import ANIMATION_REPAINT_MS
from plugin.editor.style import PanelColors, font
from plugin.editor.time_dialog import ask_time

if TYPE_CHECKING:
    from plugin.editor.session import ScenarioSession

ID_ROLE = Qt.ItemDataRole.UserRole
TEXT_LEFT = 50


class _EventDelegate(QStyledItemDelegate):
    def __init__(self, panel: EventsPanel) -> None:
        super().__init__(panel)
        self.panel = panel

    def _lines(self, event: dict) -> list[tuple[str, QFont, str]]:
        base = self.panel.font()
        lines = [(self.panel.session.format_date(event["startTime"]), font(base, 12), "muted")]
        lines.append((event.get("title") or "", font(base, 14), "text"))
        if event.get("subTitle"):
            lines.append((event["subTitle"], font(base, 14), "muted"))
        return lines

    def sizeHint(self, option, index) -> QSize:
        event = self.panel.event_data(index.data(ID_ROLE))
        width = max(100, option.rect.width() - TEXT_LEFT - 16)
        height = 12
        for text, line_font, _role in self._lines(event):
            bounds = QFontMetrics(line_font).boundingRect(QRect(0, 0, width, 1000), Qt.TextFlag.TextWordWrap, text)
            height += bounds.height()
        return QSize(option.rect.width(), height + 12)

    def paint(self, painter: QPainter, option, index) -> None:
        panel = self.panel
        event_id = index.data(ID_ROLE)
        event = panel.event_data(event_id)
        colors = PanelColors(panel.palette())
        rect = option.rect
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if event_id == panel.session.active_event_id:
            painter.fillRect(rect, colors.selected)
        # The rail runs through every row; the circle marks this event.
        painter.setPen(QPen(colors.border, 2))
        painter.drawLine(QPointF(26, rect.top()), QPointF(26, rect.bottom() + 1))
        now = panel.session.store.state.current_time
        circle = QPointF(26, rect.top() + 18)
        painter.setBrush(colors.text if event["startTime"] <= now else colors.base)
        painter.setPen(QPen(colors.muted_text, 2))
        painter.drawEllipse(circle, 9, 9)
        y = rect.top() + 10
        width = rect.width() - TEXT_LEFT - 16
        for text, line_font, role in self._lines(event):
            painter.setFont(line_font)
            painter.setPen(colors.muted_text if role == "muted" else colors.text)
            bounds = painter.fontMetrics().boundingRect(QRect(0, 0, width, 1000), Qt.TextFlag.TextWordWrap, text)
            painter.drawText(QRect(rect.left() + TEXT_LEFT, y, width, bounds.height()), Qt.TextFlag.TextWordWrap, text)
            y += bounds.height()
        painter.restore()


class EventsPanel(QWidget):
    def __init__(self, session: ScenarioSession, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session = session
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 16, 0, 16)
        title = QLabel("Scenario events")
        title.setFont(font(self.font(), 16, QFont.Weight.DemiBold))
        title.setContentsMargins(18, 0, 16, 8)
        layout.addWidget(title)
        self.list = QListWidget()
        self.list.setFrameShape(QFrame.Shape.NoFrame)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.list.setItemDelegate(_EventDelegate(self))
        self.list.itemClicked.connect(self._on_clicked)
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._on_menu)
        layout.addWidget(self.list, 1)
        add_row = QHBoxLayout()
        add_row.setContentsMargins(18, 8, 16, 0)
        add_button = QPushButton("Add scenario event")
        add_button.clicked.connect(self._add_event)
        add_row.addWidget(add_button)
        add_row.addStretch(1)
        layout.addLayout(add_row)
        session.scenarioReplaced.connect(self.rebuild)
        session.changed.connect(lambda changes: self.rebuild() if changes.events or changes.everything else None)
        # While the clock moves the list follows it a few times a second, not every frame.
        self._time_repaint = QTimer(self)
        self._time_repaint.setSingleShot(True)
        self._time_repaint.setInterval(ANIMATION_REPAINT_MS)
        self._time_repaint.timeout.connect(lambda: session.refresh_between_renders(self.list.viewport().update))
        session.timeChanged.connect(self._on_time)
        session.selectionChanged.connect(lambda: self.list.viewport().update())

    def _on_time(self, _timestamp: int) -> None:
        if self.session.time_animation:
            self._time_repaint.isActive() or self._time_repaint.start()
        else:
            self.list.viewport().update()

    def event_data(self, event_id: str) -> dict:
        return self.session.store.state.event_map.get(event_id, {"startTime": 0})

    def rebuild(self) -> None:
        self.list.clear()
        for event_id in self.session.store.state.events:
            item = QListWidgetItem()
            item.setData(ID_ROLE, event_id)
            self.list.addItem(item)

    def _on_clicked(self, item: QListWidgetItem) -> None:
        event_id = item.data(ID_ROLE)
        self.session.store.go_to_scenario_event(event_id)
        self.session.select_event(event_id)

    def _on_menu(self, position) -> None:
        item = self.list.itemAt(position)
        if item is None:
            return
        event_id = item.data(ID_ROLE)
        store = self.session.store
        menu = QMenu(self)
        menu.addAction("Modify time", lambda: self._modify_time(event_id))
        menu.addAction("Delete", lambda: store.delete_scenario_event(event_id))
        menu.exec(self.list.viewport().mapToGlobal(position))

    def _modify_time(self, event_id: str) -> None:
        event = self.event_data(event_id)
        chosen = ask_time(self, self.session, "Set scenario event time", event["startTime"])
        if chosen is not None:
            self.session.store.update_scenario_event(event_id, {"startTime": chosen})

    def _add_event(self) -> None:
        store = self.session.store
        moment = self.session.scenario_datetime(store.state.current_time)
        event_id = store.add_scenario_event(
            {"title": f"Event {moment.date().day()}", "startTime": store.state.current_time}
        )
        self.session.select_event(event_id)
