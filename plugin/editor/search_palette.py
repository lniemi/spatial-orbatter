"""ORBAT Mapper's search palette (components/commandPalette): Ctrl+K or ``s`` opens it
over the map; typing finds units, features and layers, map layers, events and actions
in the scenario (scenario/search.py), ``@`` or "Place mode" finds places through
Photon, ``#`` or ``>`` lists the actions, ``?`` explains. Arrow keys walk the hits and
Enter or a click picks one.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING
from urllib.parse import quote

from qgis.core import (
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsNetworkAccessManager,
    QgsProject,
)
from qgis.PyQt.QtCore import QEvent, QSize, Qt, QTimer, QUrl, pyqtSignal
from qgis.PyQt.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from qgis.PyQt.QtNetwork import QNetworkReply, QNetworkRequest
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from qgis.utils import iface

from plugin.editor import symbols
from plugin.editor.feature_layers import geometry_icon
from plugin.editor.feature_stats import format_length
from plugin.editor.shortcuts import key_chip
from plugin.editor.style import PanelColors, font
from plugin.scenario import search
from plugin.timeline.projection import sphere_length

if TYPE_CHECKING:
    from plugin.editor.session import ScenarioSession

WIDTH = 576
TOP_OFFSET = 56
LIST_MAX_HEIGHT = 600
SEARCH_DELAY_MS = 200
PLACE_SEARCH_DELAY_MS = 500
PHOTON_URL = "https://photon.komoot.io/api/"
HIT_ROLE = Qt.ItemDataRole.UserRole + 1
WGS84 = QgsCoordinateReferenceSystem("EPSG:4326")

#: QGIS theme icons standing in for the web app's.
ICONS = {
    "search": "/search.svg",
    "event": "/propertyicons/temporal.svg",
    "layer": "/mIconFolder.svg",
    "mapLayer": "/mIconRaster.svg",
    "place": "/mActionAddMarker.svg",
    "extent": "/mActionSelectRectangle.svg",
    "warning": "/mIconWarning.svg",
    "add": "/mActionAdd.svg",
    "save": "/mActionFileSave.svg",
    "upload": "/mActionSharingImport.svg",
    "download": "/mActionSharingExport.svg",
    "history": "/mActionHistory.svg",
    "image": "/mActionSaveMapAsImage.svg",
    "play": "/mActionPlay.svg",
    "pause": "/temporal_navigation/pause.svg",
    "increaseSpeed": "/temporal_navigation/forward.svg",
    "decreaseSpeed": "/temporal_navigation/back.svg",
    "default": "/mIconPolygonLayer.svg",
}


def theme_icon(key: str) -> QIcon:
    return QgsApplication.getThemeIcon(ICONS[key])


def fix_extent(extent) -> list[float] | None:
    """fixExtent: Photon's [west, north, east, south] as [west, south, east, north]."""
    if not isinstance(extent, list) or len(extent) != 4:
        return None
    west, north, east, south = extent
    return [min(west, east), min(south, north), max(west, east), max(south, north)]


def place_hits(features: list, center: list[float] | None) -> list[dict]:
    """photonSearch's results as the palette's hits: name, kind, where, and how far from
    the map's centre."""
    hits = []
    for feature in features:
        properties = feature.get("properties") or {}
        coordinates = (feature.get("geometry") or {}).get("coordinates")
        if not coordinates:
            continue
        distance = sphere_length([center, coordinates]) * 1000 if center else None
        hits.append(
            {
                "category": "Places",
                "id": properties.get("osm_id"),
                "name": properties.get("name") or "",
                "highlight": "",
                "score": 0,
                "kind": properties.get("osm_key") or "",
                "where": [properties.get(key) for key in ("city", "state", "country") if properties.get(key)],
                "coordinates": coordinates,
                "extent": fix_extent(properties.get("extent")),
                "distance": format_length(distance) if distance else "",
            }
        )
    return hits


class SearchPalette(QDialog):
    unitPicked = pyqtSignal(str)
    featurePicked = pyqtSignal(str)
    layerPicked = pyqtSignal(str)
    mapLayerPicked = pyqtSignal(str)
    eventPicked = pyqtSignal(str)
    placePicked = pyqtSignal(dict)
    actionPicked = pyqtSignal(str)

    def __init__(self, session: ScenarioSession, parent: QWidget | None = None, unavailable=None) -> None:
        super().__init__(parent, Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.session = session
        # The actions there is nothing for right now, as useActionSearch leaves them out.
        self.unavailable = unavailable or (lambda: set())
        self.setObjectName("SpatialOrbatterSearch")
        self.setModal(True)
        self.setFixedWidth(WIDTH)
        self.colors = PanelColors(self.palette())
        self.place_mode = False
        self._reply: QNetworkReply | None = None
        self.setStyleSheet(
            f"QDialog#SpatialOrbatterSearch {{ background: {self.colors.base.name()};"
            f" border: 1px solid {self.colors.border.name()}; border-radius: 8px; }}"
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        head = QWidget()
        head_row = QHBoxLayout(head)
        head_row.setContentsMargins(24, 8, 16, 8)
        head_row.setSpacing(8)
        glass = QLabel()
        glass.setPixmap(theme_icon("search").pixmap(16, 16))
        head_row.addWidget(glass)
        self.input = QLineEdit()
        self.input.setObjectName("SpatialOrbatterSearchInput")
        self.input.setFrame(False)
        self.input.setFont(font(self.font(), 14))
        self.input.setStyleSheet("background: transparent;")
        self.input.installEventFilter(self)
        self.input.textChanged.connect(self._on_query)
        head_row.addWidget(self.input, 1)
        close = QToolButton()
        close.setAutoRaise(True)
        close.setText("×")
        close.setToolTip("Close")
        close.clicked.connect(self.reject)
        head_row.addWidget(close)
        head.setStyleSheet(f"border-bottom: 1px solid {self.colors.border.name()};")
        layout.addWidget(head)

        self.list = QListWidget()
        self.list.setObjectName("SpatialOrbatterSearchList")
        self.list.setFrameShape(QFrame.Shape.NoFrame)
        self.list.setIconSize(QSize(24, 24))
        self.list.setMaximumHeight(LIST_MAX_HEIGHT)
        self.list.itemClicked.connect(self._pick)
        self.list.itemActivated.connect(self._pick)
        self.list.hide()
        layout.addWidget(self.list)

        self.notice = QLabel()
        self.notice.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.notice.setContentsMargins(24, 56, 24, 56)
        self.notice.setWordWrap(True)
        self.notice.hide()
        layout.addWidget(self.notice)

        foot = QWidget()
        foot_row = QHBoxLayout(foot)
        foot_row.setContentsMargins(16, 8, 16, 10)
        foot_row.setSpacing(4)
        for text, chip in (
            ("Type", "@"),
            ("to search for places,", "#"),
            ("/", ">"),
            ("for actions", "?"),
            ("for help.", ""),
        ):
            label = QLabel(text)
            label.setFont(font(self.font(), 12))
            label.setStyleSheet(f"color: {self.colors.muted_text.name()};")
            foot_row.addWidget(label)
            if chip:
                foot_row.addWidget(key_chip(chip, self.colors))
        foot_row.addStretch(1)
        self.place_toggle = QCheckBox("Place mode")
        self.place_toggle.setObjectName("SpatialOrbatterSearchPlaceMode")
        self.place_toggle.setFont(font(self.font(), 13))
        self.place_toggle.toggled.connect(self._set_place_mode)
        foot_row.addWidget(self.place_toggle)
        foot.setStyleSheet(f"border-top: 1px solid {self.colors.border.name()};")
        layout.addWidget(foot)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._search)

    # -- opening --------------------------------------------------------------------

    def open_over(self, window: QWidget) -> None:
        """Shown 56 px under the top of ``window``, centred, with the query cleared."""
        self.input.clear()
        self._show_hits([])
        top_left = window.mapToGlobal(window.rect().topLeft())
        self.move(top_left.x() + (window.width() - WIDTH) // 2, top_left.y() + TOP_OFFSET)
        self.show()
        self.input.setFocus()

    def _set_place_mode(self, on: bool) -> None:
        self.place_mode = on
        self._on_query(self.input.text())

    # -- searching ------------------------------------------------------------------

    def _on_query(self, raw: str) -> None:
        self._timer.stop()
        # A place lookup still under way answers a query that is gone.
        if self._reply is not None:
            self._reply.abort()
            self._reply = None
        if raw == "?":
            self._show_notice(
                "<p><b>Help with searching</b></p><p>Use the command palette to quickly search for units and "
                "features in the currently loaded scenario.</p>"
            )
            return
        if raw.startswith(("#", ">")):
            self._show_hits([("Actions", search.search_actions(raw[1:], self.unavailable()))], raw[1:])
            return
        if not raw.strip():
            self._show_hits([])
            return
        self._timer.start(PLACE_SEARCH_DELAY_MS if self._place_search(raw) else SEARCH_DELAY_MS)

    def _place_search(self, raw: str) -> bool:
        return self.place_mode or raw.startswith("@")

    def _search(self) -> None:
        raw = self.input.text()
        query = raw[1:] if raw.startswith("@") else raw
        if not query.strip():
            self._show_hits([])
        elif self._place_search(raw):
            self._search_places(query.strip())
        else:
            self._show_hits(search.search(self.session.store, query, self.unavailable()), query)

    def _map_center(self) -> list[float] | None:
        canvas = iface.mapCanvas()
        to_wgs84 = QgsCoordinateTransform(canvas.mapSettings().destinationCrs(), WGS84, QgsProject.instance())
        center = to_wgs84.transform(canvas.center())
        return [center.x(), center.y()]

    def _search_places(self, query: str) -> None:
        """photonSearch: ten places near the map's centre, in English."""
        if self._reply is not None:
            self._reply.abort()
        center = self._map_center()
        url = f"{PHOTON_URL}?q={quote(query)}&limit=10&lang=en"
        if center:
            url += f"&lon={center[0]}&lat={center[1]}"
        reply = QgsNetworkAccessManager.instance().get(QNetworkRequest(QUrl(url)))
        self._reply = reply
        reply.finished.connect(lambda: self._on_places(reply, center, query))

    def _on_places(self, reply: QNetworkReply, center: list[float] | None, query: str) -> None:
        if reply is not self._reply:
            reply.deleteLater()
            return
        self._reply = None
        features = []
        if reply.error() == QNetworkReply.NetworkError.NoError:
            try:
                features = json.loads(bytes(reply.readAll()).decode("utf-8")).get("features") or []
            except ValueError:
                features = []
        reply.deleteLater()
        hits = place_hits(features, center)
        self._show_hits([("Places", hits)] if hits else [], query)

    # -- the hits -------------------------------------------------------------------

    def _show_notice(self, html: str) -> None:
        self.list.hide()
        self.notice.setText(html)
        self.notice.show()
        self.adjustSize()

    def _show_hits(self, groups: list[tuple[str, list[dict]]], query: str = "") -> None:
        self.list.clear()
        if not any(hits for _category, hits in groups):
            self.list.hide()
            if query.strip():
                self._show_notice("<p>No results found</p>")
            else:
                self.notice.hide()
                self.adjustSize()
            return
        self.notice.hide()
        heading_font = font(self.font(), 12, QFont.Weight.Medium)
        ratio = self.devicePixelRatioF()
        for category, hits in groups:
            heading = QListWidgetItem(category)
            heading.setFlags(Qt.ItemFlag.NoItemFlags)
            heading.setFont(heading_font)
            heading.setForeground(self.colors.muted_text)
            heading.setSizeHint(QSize(0, 28))
            self.list.addItem(heading)
            for hit in hits:
                item = QListWidgetItem()
                item.setData(HIT_ROLE, hit)
                item.setSizeHint(QSize(0, 40 if category in ("Units", "Places") else 36))
                self.list.addItem(item)
                self.list.setItemWidget(item, self._row(hit, ratio))
        self.list.show()
        first = next((self.list.item(i) for i in range(self.list.count()) if self.list.item(i).data(HIT_ROLE)), None)
        if first is not None:
            self.list.setCurrentItem(first)
        rows = sum(item.sizeHint().height() for item in (self.list.item(i) for i in range(self.list.count())))
        self.list.setFixedHeight(min(LIST_MAX_HEIGHT, rows + 8))
        self.adjustSize()

    def _row(self, hit: dict, ratio: float) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(8, 2, 8, 2)
        layout.setSpacing(12)
        category = hit["category"]
        icon = QLabel()
        icon.setFixedWidth(28)
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if category == "Units":
            icon.setPixmap(self._unit_pixmap(hit["sidc"], hit["symbol_options"], 20, 8, ratio, hit["located"]))
        elif category == "Features":
            kind = hit["type"]
            icon.setPixmap((theme_icon("layer") if kind == "layer" else geometry_icon(kind)).pixmap(20, 20))
        elif category == "Map layers":
            icon.setPixmap(theme_icon("mapLayer").pixmap(20, 20))
        elif category == "Events":
            icon.setPixmap(theme_icon("event").pixmap(20, 20))
        elif category == "Places":
            icon.setPixmap(theme_icon("extent" if hit["extent"] else "place").pixmap(20, 20))
        else:
            icon.setPixmap(theme_icon(hit.get("icon") or "default").pixmap(24, 24))
        layout.addWidget(icon)
        name = QLabel(hit["highlight"] or hit["name"])
        name.setTextFormat(Qt.TextFormat.RichText)
        name.setFont(font(self.font(), 14, QFont.Weight.Medium if category == "Places" else QFont.Weight.Normal))
        if category == "Places":
            column = QVBoxLayout()
            column.setSpacing(0)
            column.addWidget(name)
            where = QHBoxLayout()
            where.setSpacing(4)
            kind = QLabel(hit["kind"].upper())
            kind.setFont(font(self.font(), 11))
            kind.setStyleSheet(f"color: {self.colors.muted_text.name()};")
            where.addWidget(kind)
            place = QLabel(" ".join(hit["where"]))
            place.setFont(font(self.font(), 13))
            where.addWidget(place)
            where.addStretch(1)
            distance = QLabel(hit["distance"])
            distance.setFont(font(self.font(), 11))
            distance.setStyleSheet(f"color: {self.colors.muted_text.name()};")
            where.addWidget(distance)
            column.addLayout(where)
            layout.addLayout(column, 1)
            return row
        layout.addWidget(name, 1)
        if category == "Units" and hit.get("parent"):
            parent = hit["parent"]
            parent_icon = QLabel()
            parent_icon.setPixmap(self._unit_pixmap(parent["sidc"], parent["symbol_options"], 12, 4, ratio, False))
            layout.addWidget(parent_icon)
            parent_name = QLabel(parent["name"])
            parent_name.setFont(font(self.font(), 12))
            parent_name.setStyleSheet(f"color: {self.colors.muted_text.name()};")
            layout.addWidget(parent_name)
        elif category == "Events" and hit.get("startTime") is not None:
            date = QLabel(self.session.format_pattern(hit["startTime"], "yyyy-MM-dd"))
            date.setFont(font(self.font(), 12, QFont.Weight.Medium))
            layout.addWidget(date)
        return row

    def _unit_pixmap(self, sidc: str, options: dict, size: int, outline: int, ratio: float, located: bool) -> QPixmap:
        """UnitSymbol as the palette draws it, a red dot at the corner of one on the map."""
        drawn = {**options, "outlineColor": "white", "outlineWidth": outline, "size": size}
        pixmap = symbols.symbol_pixmap(sidc, drawn, ratio)
        if pixmap is None:
            pixmap = QPixmap(int(size * ratio), int(size * ratio))
            pixmap.setDevicePixelRatio(ratio)
            pixmap.fill(Qt.GlobalColor.transparent)
        if not located:
            return pixmap
        width, height = pixmap.width() / ratio, pixmap.height() / ratio
        dotted = QPixmap(int((width + 4) * ratio), int((height + 4) * ratio))
        dotted.setDevicePixelRatio(ratio)
        dotted.fill(Qt.GlobalColor.transparent)
        painter = QPainter(dotted)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.drawPixmap(0, 0, pixmap)
        painter.setPen(QColor("white"))
        painter.setBrush(QColor("#991b1b"))
        painter.drawEllipse(int(width - 4), int(height - 4), 7, 7)
        painter.end()
        return dotted

    # -- picking --------------------------------------------------------------------

    def _pick(self, item: QListWidgetItem | None) -> None:
        hit = item.data(HIT_ROLE) if item is not None else None
        if not hit:
            return
        category = hit["category"]
        self.accept()
        if category == "Units":
            self.unitPicked.emit(hit["id"])
        elif category == "Features":
            (self.layerPicked if hit["type"] == "layer" else self.featurePicked).emit(hit["id"])
        elif category == "Map layers":
            self.mapLayerPicked.emit(hit["id"])
        elif category == "Events":
            self.eventPicked.emit(hit["id"])
        elif category == "Places":
            self.placePicked.emit(hit)
        elif category == "Actions":
            self.actionPicked.emit(hit["action"])

    def eventFilter(self, watched, event) -> bool:
        """Up and Down walk the hits and Enter picks while the field has the keyboard;
        Escape clears the query, or closes when it is empty."""
        if watched is self.input and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
                step = -1 if key == Qt.Key.Key_Up else 1
                row = self.list.currentRow() + step
                while 0 <= row < self.list.count() and not self.list.item(row).data(HIT_ROLE):
                    row += step
                if 0 <= row < self.list.count():
                    self.list.setCurrentRow(row)
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._pick(self.list.currentItem())
                return True
            if key == Qt.Key.Key_Escape:
                if self.input.text():
                    self.input.clear()
                else:
                    self.reject()
                return True
        return super().eventFilter(watched, event)
