"""The day/night terminator over the map (composables/maplibreDayNightTerminator.ts):
ORBAT Mapper's four twilight bands at the scenario's time, drawn as a canvas item
above the map so that the clock moving never asks QGIS to render. The bands are
computed anew when the scenario minute changes, at most five times a second while the
clock moves, and painted from a cached picture until the view or the bands change."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from qgis.core import QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsCsException, QgsPointXY, QgsProject
from qgis.gui import QgsMapCanvasItem
from qgis.PyQt.QtCore import QRectF, Qt, QTimer
from qgis.PyQt.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap, QPolygonF

from plugin.editor.font_lock import uncovered
from plugin.scenario import day_night

if TYPE_CHECKING:
    from plugin.editor.session import ScenarioSession

WGS84 = QgsCoordinateReferenceSystem("EPSG:4326")
Z_VALUE = -6
ANIMATION_INTERVAL_MS = 200


class DayNightItem(QgsMapCanvasItem):
    def __init__(self, canvas, session: ScenarioSession, message_bar=None) -> None:
        self._canvas = canvas
        # QGIS's message bar: what it covers of the map is not repainted for the clock.
        self._message_bar = message_bar
        self.session = session
        self._bands: list[dict] = []
        self._minute: int | None = None
        self._picture: QPixmap | None = None
        self._shown = False
        self._pending: int | None = None
        #: What the terminator costs, for dev.profile: computes and their time, pictures
        #: drawn and their time, paints and the time blitting the picture.
        self.stats = {"computes": 0, "computeMs": 0.0, "draws": 0, "drawMs": 0.0, "paints": 0, "blitMs": 0.0}
        super().__init__(canvas)
        self.setZValue(Z_VALUE)
        self.setVisible(False)
        self._throttle = QTimer()
        self._throttle.setSingleShot(True)
        self._throttle.setInterval(ANIMATION_INTERVAL_MS)
        self._throttle.timeout.connect(self._flush)
        session.timeChanged.connect(self.set_time)
        session.scenarioReplaced.connect(self._on_scenario)

    def dispose(self) -> None:
        self._throttle.stop()
        self.session.timeChanged.disconnect(self.set_time)
        self.session.scenarioReplaced.disconnect(self._on_scenario)
        self._canvas.scene().removeItem(self)

    def set_visible(self, shown: bool) -> None:
        self._shown = shown
        self.setVisible(shown)
        if shown:
            self._on_scenario()

    def _on_scenario(self) -> None:
        self._minute = None
        if self._shown and self.session.is_open:
            self._compute(self.session.store.state.current_time)

    def set_time(self, time_ms: int) -> None:
        if not self._shown or int(time_ms // 60_000) == self._minute:
            return
        if self.session.time_animation:
            self._pending = time_ms
            if not self._throttle.isActive():
                self._throttle.start()
            return
        self._compute(time_ms)

    def _flush(self) -> None:
        if self._pending is not None and self._shown:
            self._compute(self._pending)
        self._pending = None

    def _compute(self, time_ms: int) -> None:
        started = time.perf_counter()
        self._minute = int(time_ms // 60_000)
        self._bands = day_night.terminator_bands(time_ms)
        self.stats["computes"] += 1
        self.stats["computeMs"] += (time.perf_counter() - started) * 1000
        self._picture = None
        self.update(uncovered(self._canvas, self._message_bar))

    def updatePosition(self) -> None:
        self.prepareGeometryChange()
        self.setPos(0, 0)
        self._picture = None
        self.update()

    def boundingRect(self) -> QRectF:
        return QRectF(0, 0, self._canvas.width(), self._canvas.height())

    def paint(self, painter, option=None, widget=None) -> None:
        if not self._bands:
            return
        if self._picture is None:
            started = time.perf_counter()
            self._picture = self._draw()
            self.stats["draws"] += 1
            self.stats["drawMs"] += (time.perf_counter() - started) * 1000
        started = time.perf_counter()
        painter.drawPixmap(0, 0, self._picture)
        self.stats["paints"] += 1
        self.stats["blitMs"] += (time.perf_counter() - started) * 1000

    def _draw(self) -> QPixmap:
        """The bands on a picture the canvas's size, each polygon's vertices carried from
        lon/lat to the canvas."""
        ratio = self._canvas.devicePixelRatioF()
        picture = QPixmap(max(1, round(self._canvas.width() * ratio)), max(1, round(self._canvas.height() * ratio)))
        picture.setDevicePixelRatio(ratio)
        picture.fill(Qt.GlobalColor.transparent)
        transform = QgsCoordinateTransform(WGS84, self._canvas.mapSettings().destinationCrs(), QgsProject.instance())
        painter = QPainter(picture)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        for band in self._bands:
            path = QPainterPath()
            path.setFillRule(Qt.FillRule.WindingFill)
            for polygon in band["polygons"]:
                for ring in polygon:
                    try:
                        points = [
                            self.toCanvasCoordinates(transform.transform(QgsPointXY(lon, lat))) for lon, lat in ring
                        ]
                    except QgsCsException:
                        continue
                    path.addPolygon(QPolygonF(points))
            painter.setPen(QPen(QColor(*band["stroke"]), 1))
            painter.setBrush(QColor(*band["fill"]))
            painter.drawPath(path)
        painter.end()
        return picture
