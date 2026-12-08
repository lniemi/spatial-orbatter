"""Unit symbols drawn straight on the map canvas while the clock moves.

QGIS redraws the map whenever a layer changes, so a Units layer refreshed on every
playback tick moves the units at the map's render rate, in jumps. While the clock moves
(playback, timeline scrubbing) the units are drawn over the map the canvas last
rendered, moved on every tick with no render at all, as ORBAT Mapper's MapLibre map
moves them; when the clock rests the Units layer takes over again.

``UnitSpriteLayer`` draws all of them as one canvas item: a canvas item per unit
(``UnitSprites``, which still draws the few selected or dragged units over the layer)
cost a Python call and Qt's scene bookkeeping per unit per frame, 18 ms a frame at 5,000
units.
"""

from __future__ import annotations

import math
import time
from operator import itemgetter

from qgis.core import QgsApplication, QgsCoordinateTransform, QgsPointXY
from qgis.gui import QgsMapCanvasItem
from qgis.PyQt.QtCore import QPointF, QRectF, Qt, QTimer
from qgis.PyQt.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter, QPainterPath, QPen, QPixmap

from plugin.editor import symbols
from plugin.editor.font_lock import uncovered

LABEL_COLOR = QColor("#111827")
LABEL_HALO = QColor(255, 255, 255, 230)
LABEL_HALO_WIDTH = 1.75
#: Labels still to draw as pictures are made for this long in one repaint, the rest in the
#: next.
LABEL_BUDGET_S = 0.008
#: A unit this far outside the canvas, in pixels, is not drawn; no symbol reaches further.
OFF_CANVAS_PX = 150
#: Added to a selected unit's place down the canvas, so it sorts over every other unit.
SELECTED_OVER = 1e7
#: The pile is put in order again at most this often while units move, in seconds.
STACK_SORT_S = 0.15
WEB_MERCATOR_RADIUS = 6378137.0
_WEB_MERCATOR_PER_DEGREE = math.radians(1) * WEB_MERCATOR_RADIUS
_QUARTER_TURN = math.pi / 4
_HALF_RADIAN = math.radians(1) / 2


def label_pixmap(text: str, typeface: QFont, ratio: float) -> tuple[QPixmap, float]:
    """The web map's unit label as a picture: near-black on a white halo, each line
    centred; and its width. Drawn once per label: stroking the text's outline on every
    frame cost more than the symbol, and any text drawn while the map renders waits on
    Qt's font lock (font_lock.py)."""
    metrics = QFontMetricsF(typeface)
    lines = text.split("\n")
    pad = LABEL_HALO_WIDTH + 1
    width = max(metrics.horizontalAdvance(line) for line in lines) + 2 * pad
    height = metrics.height() * len(lines) + 2 * pad
    pixmap = QPixmap(max(1, math.ceil(width * ratio)), max(1, math.ceil(height * ratio)))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    path = QPainterPath()
    for index, line in enumerate(lines):
        left = (width - metrics.horizontalAdvance(line)) / 2
        path.addText(left, pad + index * metrics.height() + metrics.ascent(), typeface, line)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    halo = QPen(
        LABEL_HALO, 2 * LABEL_HALO_WIDTH, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin
    )
    painter.strokePath(path, halo)
    painter.fillPath(path, LABEL_COLOR)
    painter.end()
    return pixmap, width


# A drawn unit in UnitSpriteLayer, a list so that a move changes it in place: its entry
# as ``show`` took it, where it is (degrees, map coordinates, the picture's top left corner
# on the canvas), whether that is on the canvas, its picture, how far it is turned, its
# label, its place in the order given and in the pile, and how far left of and above its
# point its picture starts, in device pixels.
_ENTRY, _LON, _LAT, _MAP_X, _MAP_Y, _LEFT, _TOP, _SHOWN, _IMAGE, _HEADING, _LABEL, _RANK, _STACK, _HALF = range(14)

_stack_of = itemgetter(_STACK)


def _new_record(rank: int) -> list:
    return [None, None, None, 0.0, 0.0, 0, 0, False, None, 0.0, None, rank, (0.0, 0), (0, 0)]


class UnitSpriteLayer(QgsMapCanvasItem):
    """Every unit of ``show``'s list, drawn by one item, piled as the Units layer piles
    them.

    Each unit keeps its place in map coordinates and in canvas pixels; a tick changes the
    places of the units that moved (``shift``, or ``move`` for those that also look
    different), a pan or zoom works all of them out again, and a repaint is one pass that
    blits pictures.

    A unit's picture is the one QGIS's SVG cache holds for the Units layer's marker, put
    where the marker puts it: the same pixels as the layer draws, so nothing shifts when
    the clock starts or stops, and as a rule nothing is rasterised here. A look the
    layer never drew (a unit whose symbol the clock has just changed) is not in that
    cache, and drawing it means drawing its designation, text, which waits on the font
    lock while the map renders (font_lock.py): such a picture is fetched once the render
    is done, the unit keeping its old one meanwhile."""

    def __init__(self, canvas, z_value: float = 0, message_bar=None) -> None:
        self._canvas = canvas
        # QGIS's message bar, which lies over the top of the canvas when it shows.
        self._message_bar = message_bar
        # By unit id, and in the order drawn.
        self._units: dict[str, list] = {}
        self._drawn: list[list] = []
        self._sorted = True
        self._sorted_at = 0.0
        self._placed = False
        self._crs = ""
        self._to_canvas: QgsCoordinateTransform | None = None
        # What the Units layer's marker asks the SVG cache for besides the file and size.
        self._marker: tuple = (QColor(), QColor(), 0.0, 1.0)
        # Each look's picture, by (SVG path, width, height).
        self._images: dict[tuple, QImage] = {}
        # The units whose picture is still to fetch, by the record's address.
        self._awaiting: dict[int, list] = {}
        # Fetched whatever the map is doing: the clock has just started to move.
        self._eager = False
        self._labels: dict[tuple, tuple[QPixmap, float]] = {}
        self._label_font = QFont()
        self._deadline: float | None = None
        self._again_asked = False
        self._labels_waiting = False
        self._matrix = (1.0, 0.0, 0.0, 0.0, -1.0, 0.0)
        self._ratio = 1.0
        self._right = self._bottom = 0.0
        super().__init__(canvas)
        self.setZValue(z_value)
        self.setVisible(False)
        canvas.mapCanvasRefreshed.connect(self._on_map_rendered)

    def dispose(self) -> None:
        self._canvas.mapCanvasRefreshed.disconnect(self._on_map_rendered)
        self._canvas.scene().removeItem(self)

    def __len__(self) -> int:
        return len(self._units)

    # -- what is drawn ---------------------------------------------------------------------

    def show(self, drawn: list[tuple], to_canvas: QgsCoordinateTransform, marker: tuple) -> None:
        """Draw the units of ``drawn`` (as ScenarioMapLayers.drawn_units lists them) and
        no others, with the pictures the Units layer's ``marker`` draws (its fill and
        stroke colours, its stroke width in pixels and the render's pixels per
        millimetre). A unit drawn as before keeps its picture and place."""
        self._set_transform(to_canvas)
        if marker != self._marker:
            self._marker = marker
            self._images.clear()
            for record in self._drawn:
                record[_IMAGE] = None
            self._eager = True
        typeface = symbols.label_font()
        if typeface != self._label_font:
            self._label_font = typeface
            self._labels.clear()
        before = self._units
        if not before:
            self._eager = True
        # Every unit is placed again in the next repaint, which also puts the pile in
        # order: a unit's place in the list may have changed.
        self._placed = False
        units: dict[str, list] = {}
        order = []
        for rank, entry in enumerate(drawn):
            unit_id = entry[0]
            record = before.get(unit_id) or _new_record(rank)
            record[_RANK] = rank
            self._fill(record, entry)
            units[unit_id] = record
            order.append(record)
        self._units = units
        self._drawn = order
        self.setVisible(bool(order))
        self._refresh()

    def move(self, entries: list[tuple], gone: list[str]) -> None:
        """Change the units of ``entries`` (as ``show`` takes them), which a move of the
        clock restyled or brought onto the map, and take the units of ``gone`` away."""
        for entry in entries:
            record = self._units.get(entry[0])
            if record is None:
                record = _new_record(len(self._drawn))
                self._units[entry[0]] = record
                self._drawn.append(record)
            self._fill(record, entry)
        if gone:
            removed = {id(self._units.pop(unit_id)) for unit_id in gone if unit_id in self._units}
            if removed:
                self._drawn = [record for record in self._drawn if id(record) not in removed]
        self.setVisible(bool(self._drawn))
        self._refresh()

    def shift(self, places: list[tuple]) -> None:
        """Move the units of ``places``, each (unit id, lon, lat) of a unit drawn now,
        and nothing else about them: what a tick of playback does to most units that
        change at all, so it is one loop with no call per unit."""
        units = self._units
        placed = self._placed
        web = self._crs == "EPSG:3857"
        to_map = self._to_map
        xx, xy, x0, yx, yy, y0 = self._matrix
        right, bottom, ratio = self._right, self._bottom, self._ratio
        floor = math.floor
        unsorted = False
        for unit_id, lon, lat in places:
            record = units[unit_id]
            record[_LON], record[_LAT] = lon, lat
            if web and -85.06 < lat < 85.06:
                map_x = lon * _WEB_MERCATOR_PER_DEGREE
                map_y = math.log(math.tan(_QUARTER_TURN + lat * _HALF_RADIAN)) * WEB_MERCATOR_RADIUS
            else:
                map_x, map_y = to_map(lon, lat)
            record[_MAP_X], record[_MAP_Y] = map_x, map_y
            image = record[_IMAGE]
            if not placed or image is None:
                if placed:
                    self._place(record)
                continue
            x = xx * map_x + xy * map_y + x0
            y = yx * map_x + yy * map_y + y0
            half_width, half_height = record[_HALF]
            left = floor(x * ratio - half_width + 0.5)
            top = floor(y * ratio - half_height + 0.5)
            if ratio != 1.0:
                left, top = left / ratio, top / ratio
            record[_LEFT], record[_TOP] = left, top
            record[_SHOWN] = -OFF_CANVAS_PX < left < right and -OFF_CANVAS_PX < top < bottom
            stack = (y + (SELECTED_OVER if record[_ENTRY][1] else 0.0), record[_RANK])
            if stack != record[_STACK]:
                record[_STACK] = stack
                unsorted = True
        if unsorted:
            self._sorted = False
        self._refresh()

    def _refresh(self) -> None:
        """Repaint, but not what the message bar covers: repainting the map under it
        repaints the bar, whose text waits on the font lock while the map renders."""
        self.update(uncovered(self._canvas, self._message_bar))

    def clear(self) -> None:
        self._units = {}
        self._drawn = []
        self._awaiting.clear()
        # The pictures are QGIS's while its cache holds them and ours alone after: let go.
        self._images.clear()
        self.setVisible(False)

    def labelled(self, unit_id: str) -> bool:
        """Whether the unit is drawn with a label under it."""
        record = self._units.get(unit_id)
        return record is not None and record[_LABEL] is not None

    def _fill(self, record: list, entry: tuple) -> None:
        previous = record[_ENTRY]
        if previous is entry:
            return
        _unit_id, _selected, look, _size, lon, lat, heading, label, label_dy, *_rest = entry
        restyled = previous is None or previous[2] != look or previous[1] != entry[1]
        if restyled:
            self._awaiting[id(record)] = record
        record[_ENTRY] = entry
        record[_HEADING] = heading
        record[_LABEL] = (label, label_dy) if label else None
        if record[_LON] != lon or record[_LAT] != lat:
            record[_LON], record[_LAT] = lon, lat
            record[_MAP_X], record[_MAP_Y] = self._to_map(lon, lat)
            restyled = True
        if restyled and self._placed:
            self._place(record)

    # -- where ---------------------------------------------------------------------------------

    def _set_transform(self, to_canvas: QgsCoordinateTransform) -> None:
        crs = to_canvas.destinationCrs().authid()
        self._to_canvas = to_canvas
        if crs != self._crs:
            self._crs = crs
            # Every unit's map coordinates are in the old system: all of them again.
            for record in self._drawn:
                record[_LON] = None
            self._placed = False

    def _to_map(self, lon: float, lat: float) -> tuple[float, float]:
        if self._crs == "EPSG:3857" and -85.06 < lat < 85.06:
            # The usual case, worked out here: a call into PROJ per unit per tick was a
            # quarter of moving a unit. The same formula, good to under a millimetre.
            return (
                lon * _WEB_MERCATOR_PER_DEGREE,
                math.log(math.tan(_QUARTER_TURN + lat * _HALF_RADIAN)) * WEB_MERCATOR_RADIUS,
            )
        point = self._to_canvas.transform(QgsPointXY(lon, lat))
        return point.x(), point.y()

    def updatePosition(self) -> None:
        """The view moved: every unit's place in pixels is worked out at the next repaint."""
        self.prepareGeometryChange()
        self.setPos(0, 0)
        self._placed = False
        self._refresh()

    def boundingRect(self) -> QRectF:
        return QRectF(0, 0, self._canvas.width(), self._canvas.height())

    def _view(self) -> None:
        """What turns map coordinates into canvas pixels now, as six numbers, from three
        points the canvas places: any rotation of the map is in them."""
        to_pixel = self._canvas.getCoordinateTransform()
        centre = self._canvas.center()
        step = self._canvas.mapUnitsPerPixel() * 1000 or 1.0
        origin = to_pixel.transform(centre.x(), centre.y())
        east = to_pixel.transform(centre.x() + step, centre.y())
        north = to_pixel.transform(centre.x(), centre.y() + step)
        xx, yx = (east.x() - origin.x()) / step, (east.y() - origin.y()) / step
        xy, yy = (north.x() - origin.x()) / step, (north.y() - origin.y()) / step
        self._matrix = (
            xx,
            xy,
            origin.x() - xx * centre.x() - xy * centre.y(),
            yx,
            yy,
            origin.y() - yx * centre.x() - yy * centre.y(),
        )
        ratio = self._canvas.devicePixelRatioF()
        if ratio != self._ratio:
            self._ratio = ratio
            self._images.clear()
            for record in self._drawn:
                record[_IMAGE] = None
            self._eager = True
        self._right = self._canvas.width() + OFF_CANVAS_PX
        self._bottom = self._canvas.height() + OFF_CANVAS_PX

    def _picture(self, look: tuple) -> QImage:
        """The picture of a look, (SVG path, width, height): the image QGIS's SVG cache
        holds for the Units layer's marker at that size, which is the one the layer
        draws and costs nothing to ask for again. A symbol too large for that cache is
        drawn here instead, as the layer draws it as a vector."""
        image = self._images.get(look)
        if image is None:
            path, width, height = look
            fill, stroke, stroke_width, per_millimetre = self._marker
            ratio = self._ratio
            image, fits = QgsApplication.svgCache().svgAsImage(
                path, width * ratio, fill, stroke, stroke_width, per_millimetre
            )
            if not fits or image.width() <= 1:
                image = symbols.svg_pixmap(path, width, height, ratio).toImage()
            if ratio != 1.0:
                image.setDevicePixelRatio(ratio)
            self._images[look] = image
        return image

    def _take_picture(self, record: list) -> None:
        """Give the unit the picture of its look, unless that would mean drawing one
        while the map renders: then it stays as it is, without one or with its old one,
        until the render is done (_on_map_rendered)."""
        look = record[_ENTRY][2]
        image = self._images.get(look)
        if image is None:
            if self._canvas.isDrawing() and not self._eager:
                self._awaiting[id(record)] = record
                return
            image = self._picture(look)
        self._awaiting.pop(id(record), None)
        record[_IMAGE] = image
        # Where QGIS's marker puts its image (QgsSvgMarkerSymbolLayer.renderPoint): at
        # minus half its size from the point, which for one device pixel per pixel is a
        # whole number, rounded towards the point, so an image an odd number of pixels
        # wide sits half a pixel right of centre; then on the nearest whole pixel.
        if self._ratio == 1.0:
            record[_HALF] = (image.width() // 2, image.height() // 2)
        else:
            record[_HALF] = (image.width() / 2.0, image.height() / 2.0)

    def _place(self, record: list) -> None:
        ratio = self._ratio
        if record[_IMAGE] is None or (self._awaiting and id(record) in self._awaiting):
            self._take_picture(record)
            if record[_IMAGE] is None:
                record[_SHOWN] = False
                return
        xx, xy, x0, yx, yy, y0 = self._matrix
        map_x, map_y = record[_MAP_X], record[_MAP_Y]
        x = xx * map_x + xy * map_y + x0
        y = yx * map_x + yy * map_y + y0
        half_width, half_height = record[_HALF]
        left = math.floor(x * ratio - half_width + 0.5)
        top = math.floor(y * ratio - half_height + 0.5)
        if ratio != 1.0:
            left, top = left / ratio, top / ratio
        record[_LEFT], record[_TOP] = left, top
        record[_SHOWN] = -OFF_CANVAS_PX < left < self._right and -OFF_CANVAS_PX < top < self._bottom
        # Where it comes in the pile: selected units over the others, then the further
        # down the canvas the later, as the Units layer orders them (_unit_renderer), and
        # units at one place in the order given.
        stack = (y + (SELECTED_OVER if record[_ENTRY][1] else 0.0), record[_RANK])
        if stack != record[_STACK]:
            record[_STACK] = stack
            self._sorted = False

    # -- painting --------------------------------------------------------------------------------

    def paint(self, painter, option=None, widget=None) -> None:
        drawn = self._drawn
        if not drawn:
            return
        if not self._placed:
            self._view()
            place = self._place
            for record in drawn:
                place(record)
            self._placed = True
            self._eager = False
            self._sorted_at = 0.0
        if not self._sorted:
            # Units that move change places in the pile now and then, not on each frame:
            # sorting 5,000 of them costs as much as drawing them.
            now = time.monotonic()
            if now - self._sorted_at > STACK_SORT_S:
                drawn.sort(key=_stack_of)
                self._sorted = True
                self._sorted_at = now
        whole = self._ratio == 1.0
        draw = painter.drawImage
        waiting = False
        for record in drawn:
            if not record[_SHOWN]:
                continue
            if record[_HEADING]:
                self._paint_turned(painter, record)
            elif whole:
                draw(record[_LEFT], record[_TOP], record[_IMAGE])
            else:
                draw(QPointF(record[_LEFT], record[_TOP]), record[_IMAGE])
            if record[_LABEL] is not None and not self._paint_label(painter, record):
                waiting = True
        self._deadline = None
        self._labels_waiting = waiting
        if waiting and not self._again_asked and not self._canvas.isDrawing():
            # More labels than one repaint's share: the rest in the next.
            self._again_asked = True
            QTimer.singleShot(0, self._again)

    def _again(self) -> None:
        self._again_asked = False
        self._refresh()

    def _on_map_rendered(self) -> None:
        if self._awaiting and self._placed:
            waiting, self._awaiting = self._awaiting, {}
            for record in waiting.values():
                entry = record[_ENTRY]
                if entry is not None and self._units.get(entry[0]) is record:
                    self._place(record)
            self._refresh()
        elif self._labels_waiting and self._drawn:
            self._refresh()

    def _paint_turned(self, painter, record: list) -> None:
        image = record[_IMAGE]
        ratio = self._ratio
        half_width, half_height = image.width() / ratio / 2, image.height() / ratio / 2
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.translate(record[_LEFT] + half_width, record[_TOP] + half_height)
        painter.rotate(record[_HEADING])
        painter.drawImage(QPointF(-half_width, -half_height), image)
        painter.restore()

    def _paint_label(self, painter, record: list) -> bool:
        """The label under the symbol, its top the label's offset below the unit's point.
        False when its picture is still to be made: a label is text, so none is made
        while the map renders, and only a few milliseconds' worth in one repaint."""
        text, label_dy = record[_LABEL]
        ratio = self._ratio
        picture = self._labels.get((text, ratio))
        if picture is None:
            now = time.perf_counter()
            if self._deadline is None:
                self._deadline = now + LABEL_BUDGET_S
            if now > self._deadline or self._canvas.isDrawing():
                return False
            if len(self._labels) > 20000:
                self._labels.clear()
            picture = self._labels[(text, ratio)] = label_pixmap(text, self._label_font, ratio)
        pixmap, label_width = picture
        image = record[_IMAGE]
        centre_x = record[_LEFT] + image.width() / ratio / 2
        centre_y = record[_TOP] + image.height() / ratio / 2
        pad = LABEL_HALO_WIDTH + 1
        painter.drawPixmap(QPointF(centre_x - label_width / 2, centre_y + label_dy - pad), pixmap)
        return True


class UnitSprite(QgsMapCanvasItem):
    def __init__(self, canvas) -> None:
        super().__init__(canvas)
        self.look: tuple | None = None
        self.pixmap = QPixmap()
        self.center = QgsPointXY()
        self.heading = 0.0
        self._half = (0.0, 0.0)
        self.label = ""
        self.label_dy = 0.0
        self._label_font = QFont()
        self._label_rect = QRectF()
        self._bounds = QRectF()

    def set_look(self, look: tuple, pixmap: QPixmap, width: float, height: float) -> None:
        self.prepareGeometryChange()
        self.look = look
        self.pixmap = pixmap
        self._half = (width / 2, height / 2)
        self._measure()

    def set_label(self, text: str, dy: float, typeface: QFont) -> None:
        """The label under the symbol, its top ``dy`` pixels below the unit's point."""
        if (text, dy, typeface) == (self.label, self.label_dy, self._label_font):
            return
        self.prepareGeometryChange()
        self.label, self.label_dy, self._label_font = text, dy, typeface
        metrics = QFontMetricsF(typeface)
        lines = text.split("\n") if text else []
        width = max((metrics.horizontalAdvance(line) for line in lines), default=0)
        pad = LABEL_HALO_WIDTH + 1
        self._label_rect = QRectF(-width / 2 - pad, dy - pad, width + 2 * pad, metrics.height() * len(lines) + 2 * pad)
        self._measure()
        self.update()

    def set_place(self, center: QgsPointXY, heading: float) -> None:
        self.center = center
        if heading != self.heading:
            self.heading = heading
            self.update()
        self.updatePosition()

    def updatePosition(self) -> None:
        self.setPos(self.toCanvasCoordinates(self.center))

    def _measure(self) -> None:
        # Any heading fits inside the diagonal. Kept, as the scene asks several times a
        # frame of every sprite.
        reach = math.hypot(*self._half)
        rect = QRectF(-reach, -reach, 2 * reach, 2 * reach)
        self._bounds = rect.united(self._label_rect) if self.label else rect

    def boundingRect(self) -> QRectF:
        return self._bounds

    def paint(self, painter, option=None, widget=None) -> None:
        painter.save()
        painter.rotate(self.heading)
        painter.drawPixmap(QPointF(-self._half[0], -self._half[1]), self.pixmap)
        painter.restore()
        if not self.label:
            return
        # The web map's label: near-black on a white halo, each line centred.
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        metrics = QFontMetricsF(self._label_font)
        path = QPainterPath()
        for index, line in enumerate(self.label.split("\n")):
            top = self.label_dy + index * metrics.height()
            path.addText(-metrics.horizontalAdvance(line) / 2, top + metrics.ascent(), self._label_font, line)
        halo = QPen(
            LABEL_HALO, 2 * LABEL_HALO_WIDTH, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin
        )
        painter.setPen(halo)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
        painter.fillPath(path, LABEL_COLOR)


class UnitSprites:
    """The sprites of the units drawn now, by unit id."""

    def __init__(self, canvas, base_z: float = 0) -> None:
        self.canvas = canvas
        self.base_z = base_z
        self.sprites: dict[str, UnitSprite] = {}
        # What each sprite was last shown as (show).
        self._shown: dict[str, tuple] = {}

    def show(self, drawn: list[tuple], to_canvas: QgsCoordinateTransform) -> None:
        """A sprite per unit of ``drawn`` (as ScenarioMapLayers.drawn_units lists them),
        its picture made anew only when its symbol changed, selected ones on top."""
        ratio = self.canvas.devicePixelRatioF()
        typeface = symbols.label_font()
        seen = set()
        shown = self._shown
        crs = to_canvas.destinationCrs().authid()
        for entry in drawn:
            unit_id, selected, (path, width, height), _size, lon, lat, heading, label, label_dy, *_rest = entry
            seen.add(unit_id)
            # Most units stand still on most ticks: one that is drawn as last time is left
            # alone (its place on the map is map coordinates, which a pan does not change).
            signature = (entry, typeface, crs)
            if shown.get(unit_id) == signature and unit_id in self.sprites:
                continue
            shown[unit_id] = signature
            sprite = self.sprites.get(unit_id)
            if sprite is None:
                sprite = self.sprites[unit_id] = UnitSprite(self.canvas)
            look = (path, width, height)
            if sprite.look != look:
                sprite.set_look(look, symbols.svg_pixmap(path, width, height, ratio), width, height)
            sprite.set_label(label, label_dy, typeface)
            sprite.setZValue(self.base_z + (1 if selected else 0))
            sprite.set_place(to_canvas.transform(QgsPointXY(lon, lat)), heading)
        for unit_id in [unit_id for unit_id in self.sprites if unit_id not in seen]:
            self.canvas.scene().removeItem(self.sprites.pop(unit_id))
            shown.pop(unit_id, None)

    def clear(self) -> None:
        scene = self.canvas.scene()
        for sprite in self.sprites.values():
            scene.removeItem(sprite)
        self.sprites.clear()
        self._shown.clear()
