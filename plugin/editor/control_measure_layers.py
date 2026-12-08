"""The scenario's control measures on the QGIS map, drawn as the web app's tactical-draw
MapLibre adapter draws them.

The library renders each measure, at the map's current scale, into lines, areas and
label points carrying their style (FeaturePartProps). Those become features of three
memory layers whose symbols and labels read the style from attributes: stroke colour,
width and dash (MapLibre counts dashes in line widths), a fill colour or a pattern tile
(fill_patterns), and for labels their text, size, rotation, anchor and halo. The layers
sit above the scenario's plain features, as tactical-draw's do above the plain scenario
stack. All fills lie under all lines here, where MapLibre paints each measure's fill and
line before the next measure's; that only shows where measures overlap.
"""

from __future__ import annotations

import json
import math
import time
from collections.abc import Iterable

from qgis.core import (
    Qgis,
    QgsFeature,
    QgsFeatureRequest,
    QgsField,
    QgsFields,
    QgsFillSymbol,
    QgsGeometry,
    QgsJsonUtils,
    QgsLineSymbol,
    QgsMarkerSymbol,
    QgsNullSymbolRenderer,
    QgsPalLayerSettings,
    QgsPointXY,
    QgsProperty,
    QgsRasterFillSymbolLayer,
    QgsRectangle,
    QgsSimpleFillSymbolLayer,
    QgsSimpleLineSymbolLayer,
    QgsSingleSymbolRenderer,
    QgsSvgMarkerSymbolLayer,
    QgsSymbolLayer,
    QgsTextBufferSettings,
    QgsTextFormat,
    QgsUnitTypes,
    QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
)
from qgis.PyQt.QtCore import QBuffer, QByteArray, QIODevice, QRectF, Qt, QVariant
from qgis.PyQt.QtGui import QColor, QFont, QFontMetricsF, QIcon, QImage, QPainter, QPainterPath, QPen, QPixmap
from qgis.PyQt.QtSvg import QSvgRenderer

from plugin.editor import control_measure_library as library
from plugin.editor import symbols
from plugin.editor.feature_layers import css_color, rgba
from plugin.scenario.control_measures import point_symbol_pixels, to_control_measure
from plugin.utils.fields import make_field
from plugin.utils.geojson import geometry_from_geojson

#: The layers, top first.
KINDS = ("labels", "lines", "areas")
#: The point symbols (``pointSymbol`` items) draw over the measures' labels.
SYMBOLS = "symbols"
_LAYER_TYPES = {"labels": "Point", "lines": "MultiLineString", "areas": "MultiPolygon", SYMBOLS: "Point"}
_LAYER_NAMES = {
    SYMBOLS: "Control measures: symbols",
    "labels": "Control measures: labels",
    "lines": "Control measures: lines",
    "areas": "Control measures: areas",
}
_FIELDS = (
    ("id", QVariant.String),
    ("zorder", QVariant.Int),
    ("stroke", QVariant.String),
    ("width", QVariant.Double),
    ("dash", QVariant.String),
    ("fill", QVariant.String),
    ("pattern", QVariant.String),
    ("tile", QVariant.Double),
    ("text", QVariant.String),
    ("size", QVariant.Double),
    ("rotation", QVariant.Double),
    ("halign", QVariant.String),
    ("justify", QVariant.String),
    ("italic", QVariant.Int),
    ("light", QVariant.Int),
    ("halo", QVariant.Double),
    ("halo_color", QVariant.String),
    ("opacity", QVariant.Double),
    ("symbol", QVariant.String),
)
DEFAULT_COLOR = "#000000"
DEFAULT_WIDTH = 2
#: The adapter's label sizes: 14 px without a size; a ground size up to 24 px, fading
#: out from 4 px down to 0.8 of that, where the label hides (tactical-draw's
#: resolveTextAppearance and LABEL_FADE_END_RATIO).
DEFAULT_TEXT_SIZE = 14
TEXT_SIZE_BAND = (4, 24)
TEXT_FADE_END_RATIO = 0.8
#: Web Mercator's sphere, for moving a label by pixels.
EARTH_RADIUS_M = 6378137.0
#: TEXT_HALO_COLOR, and the white 3 px halo that stands in for a label's backdrop.
TEXT_HALO_COLOR = "#ffffff"
BACKGROUND_HALO = 3
#: MapLibre asks its glyph server for Open Sans; the machine's own font stands in.
LABEL_FONT = "Open Sans"
#: A pattern tile's edge on screen at a whole zoom: 64 px drawn at pixel ratio 2. MapLibre
#: stretches fill patterns with the zoom's fraction, up to twice that before the next.
PATTERN_TILE_PX = 32
#: MapLibre's zoom 0: the equator's metres per pixel with 512 px tiles.
ZOOM0_METRES_PER_PIXEL = 40075016.686 / 512
#: tactical-draw's highlightOutline around a picked measure.
HIGHLIGHT_COLOR = "#8ea3c9"
HIGHLIGHT_WIDTH = 1.5
#: BUILT_IN_INTERACTION_STYLE's edit handles, lowest first: radius, fill, stroke, width.
EDIT_HANDLE_STYLES = {
    "midpoint": (4, "#d1d5db", "#6b7280", 1.5),
    "vertex": (6, "#ffffff", "#1f2937", 2),
    "option": (6, "#f59e0b", "#ffffff", 2),
    "scale": (5, "#ffffff", "#4f7cff", 2),
    "rotate": (5, "#ffffff", "#4f7cff", 2),
    "label": (6, "#7c3aed", "#ffffff", 2),
}
#: The transform box's outline.
BOX_OUTLINE_COLOR = "#4f7cff"
#: tactical-draw's guide through a draw's clicks.
GUIDE_COLOR = "#6b7280"
#: The web app's pick tolerance for a mouse, in pixels.
PICK_TOLERANCE_PX = 4
#: mdi's vector-polyline, getGeometryIcon's icon for a control measure.
POLYLINE_ICON_PATH = (
    "M2,3V9H4.95L6.95,15H6V21H12V16.41L17.41,11H22V5H16V9.57L10.59,15H9.06L7.06,9H8V3"
    "M4,5H6V7H4M18,7H20V9H18M8,17H10V19H8Z"
)
_HALIGN = {"start": "Left", "end": "Right"}
_JUSTIFY = {"left": "Left", "right": "Right"}


def create_layer(kind: str, name: str | None = None) -> QgsVectorLayer:
    layer = QgsVectorLayer(f"{_LAYER_TYPES[kind]}?crs=EPSG:4326", name or _LAYER_NAMES[kind], "memory")
    fields = QgsFields()
    for name, field_type in _FIELDS:
        fields.append(make_field(name, field_type))
    layer.dataProvider().addAttributes(fields)
    layer.updateFields()
    if kind == SYMBOLS:
        marker = QgsSvgMarkerSymbolLayer("")
        marker.setSizeUnit(QgsUnitTypes.RenderPixels)
        marker.setDataDefinedProperty(QgsSymbolLayer.PropertyName, _field("symbol"))
        marker.setDataDefinedProperty(QgsSymbolLayer.PropertySize, _field("size"))
        marker.setDataDefinedProperty(QgsSymbolLayer.PropertyAngle, _field("rotation"))
        symbol = QgsMarkerSymbol()
        symbol.changeSymbolLayer(0, marker)
        layer.setRenderer(QgsSingleSymbolRenderer(symbol))
    elif kind == "labels":
        layer.setRenderer(QgsNullSymbolRenderer())
        layer.setLabeling(QgsVectorLayerSimpleLabeling(_labels()))
        layer.setLabelsEnabled(True)
    else:
        symbol = QgsFillSymbol() if kind == "areas" else QgsLineSymbol()
        symbol.deleteSymbolLayer(0)
        layers = [*_fills(), *_strokes()] if kind == "areas" else _strokes()
        for symbol_layer in layers:
            symbol.appendSymbolLayer(symbol_layer)
        renderer = QgsSingleSymbolRenderer(symbol)
        renderer.setOrderBy(QgsFeatureRequest.OrderBy([QgsFeatureRequest.OrderByClause("zorder", True)]))
        renderer.setOrderByEnabled(True)
        layer.setRenderer(renderer)
    return layer


def _field(name: str) -> QgsProperty:
    return QgsProperty.fromField(name)


def _fills() -> list:
    """A solid fill, or the pattern's tile repeated in screen space as MapLibre's
    fill-pattern repeats it."""
    solid = QgsSimpleFillSymbolLayer()
    solid.setStrokeStyle(Qt.PenStyle.NoPen)
    solid.setDataDefinedProperty(QgsSymbolLayer.PropertyFillColor, _field("fill"))
    solid.setDataDefinedProperty(
        QgsSymbolLayer.PropertyLayerEnabled, QgsProperty.fromExpression("\"fill\" <> '' AND \"pattern\" = ''")
    )
    pattern = QgsRasterFillSymbolLayer("")
    pattern.setWidth(PATTERN_TILE_PX)
    pattern.setSizeUnit(QgsUnitTypes.RenderPixels)
    pattern.setCoordinateMode(QgsRasterFillSymbolLayer.Viewport)
    pattern.setDataDefinedProperty(QgsSymbolLayer.PropertyFile, _field("pattern"))
    pattern.setDataDefinedProperty(QgsSymbolLayer.PropertyWidth, _field("tile"))
    pattern.setDataDefinedProperty(QgsSymbolLayer.PropertyLayerEnabled, QgsProperty.fromExpression("\"pattern\" <> ''"))
    return [solid, pattern]


def _strokes() -> list:
    """The line, round at its caps and joins; solid, or dashed by the "dash" field."""
    layers = []
    for dashed in (False, True):
        line = QgsSimpleLineSymbolLayer()
        line.setWidthUnit(QgsUnitTypes.RenderPixels)
        line.setPenCapStyle(Qt.PenCapStyle.RoundCap)
        line.setPenJoinStyle(Qt.PenJoinStyle.RoundJoin)
        line.setDataDefinedProperty(QgsSymbolLayer.PropertyStrokeColor, _field("stroke"))
        line.setDataDefinedProperty(QgsSymbolLayer.PropertyStrokeWidth, _field("width"))
        if dashed:
            line.setUseCustomDashPattern(True)
            line.setCustomDashPatternUnit(QgsUnitTypes.RenderPixels)
            line.setDataDefinedProperty(QgsSymbolLayer.PropertyCustomDash, _field("dash"))
        condition = "\"dash\" <> ''" if dashed else "\"dash\" = ''"
        line.setDataDefinedProperty(QgsSymbolLayer.PropertyLayerEnabled, QgsProperty.fromExpression(condition))
        layers.append(line)
    return layers


def _labels() -> QgsPalLayerSettings:
    """buildSymbolLayer's text: placed at the point by its anchor, turned with the map,
    never dropped for overlapping."""
    settings = QgsPalLayerSettings()
    settings.fieldName = "text"
    text_format = QgsTextFormat()
    text_format.setFont(QFont(LABEL_FONT))
    text_format.setSize(DEFAULT_TEXT_SIZE)
    text_format.setSizeUnit(QgsUnitTypes.RenderPixels)
    halo = QgsTextBufferSettings()
    halo.setSizeUnit(QgsUnitTypes.RenderPixels)
    text_format.setBuffer(halo)
    settings.setFormat(text_format)
    settings.placement = Qgis.LabelPlacement.OverPoint
    if hasattr(settings, "placementSettings"):
        placement = settings.placementSettings()
        placement.setOverlapHandling(Qgis.LabelOverlapHandling.AllowOverlapAtNoCost)
        settings.setPlacementSettings(placement)
    else:
        settings.displayAll = True
    obstacle = settings.obstacleSettings()
    obstacle.setIsObstacle(False)
    settings.setObstacleSettings(obstacle)
    properties = settings.dataDefinedProperties()
    for key, value in (
        (QgsPalLayerSettings.PositionX, QgsProperty.fromExpression("x($geometry)")),
        (QgsPalLayerSettings.PositionY, QgsProperty.fromExpression("y($geometry)")),
        (QgsPalLayerSettings.Hali, _field("halign")),
        (QgsPalLayerSettings.Vali, QgsProperty.fromValue("Half")),
        (QgsPalLayerSettings.LabelRotation, _field("rotation")),
        (QgsPalLayerSettings.MultiLineAlignment, _field("justify")),
        (QgsPalLayerSettings.Size, _field("size")),
        (QgsPalLayerSettings.Color, _field("stroke")),
        (QgsPalLayerSettings.Italic, _field("italic")),
        (QgsPalLayerSettings.FontStyle, QgsProperty.fromExpression("CASE WHEN \"light\" THEN 'Light' END")),
        (QgsPalLayerSettings.BufferDraw, QgsProperty.fromExpression('"halo" > 0')),
        (QgsPalLayerSettings.BufferSize, _field("halo")),
        (QgsPalLayerSettings.BufferColor, _field("halo_color")),
        (QgsPalLayerSettings.FontOpacity, _field("opacity")),
        (QgsPalLayerSettings.BufferOpacity, _field("opacity")),
    ):
        properties.setProperty(key, value)
    settings.setDataDefinedProperties(properties)
    return settings


def text_appearance(properties: dict, resolution: float, unclamped: bool = False) -> tuple[float, float] | None:
    """resolveTextAppearance: a label's (size in pixels, opacity) at ``resolution`` metres
    per pixel, or None when it draws nothing. A screen size is kept as it is. A ground
    size with a limit (the Text graphic) hides past the limit, unless ``unclamped``. Any
    other ground size scales with its graphic up to 24 px; under 4 px it keeps shrinking
    while it fades, and hides at 3.2 px."""
    pixels = properties.get("textSizePixels")
    if isinstance(pixels, (int, float)):
        return float(pixels), 1.0
    metres = properties.get("textSizeMeters")
    if not isinstance(metres, (int, float)) or resolution <= 0:
        return None
    size = metres / resolution
    limit = properties.get("textMaxSizePixels")
    if isinstance(limit, (int, float)):
        return (size, 1.0) if unclamped or size <= limit else None
    low, high = TEXT_SIZE_BAND
    if unclamped or size >= low:
        return (size if unclamped else min(high, size)), 1.0
    fade_end = low * TEXT_FADE_END_RATIO
    if size <= fade_end:
        return None
    return size, (size - fade_end) / (low - fade_end)


def label_offset_ems(properties: dict) -> tuple[float, float]:
    """labelTextOffsetEms: how far a label stands from its point, to its right and down
    in its own turned frame, in text heights. The library gives the gap past a start or
    end anchor and the baseline's shift up."""
    direction = {"start": 1, "end": -1}.get(properties.get("textAnchor"), 0)
    gap, shift = properties.get("textAnchorGap"), properties.get("textBaselineShift")
    right = direction * gap if direction and isinstance(gap, (int, float)) else 0.0
    down = -shift if isinstance(shift, (int, float)) else 0.0
    return right, down


def halo_width(size: float) -> float:
    """resolveTextHaloWidth: an eighth of the text's height, 1.5 px at least, a fifth of
    the height for text under 7.5 px."""
    return max(size / 8, min(1.5, size / 5))


def _label_point(lon: float, lat: float, properties: dict, size: float, resolution: float) -> tuple[float, float]:
    """Where a label's anchor goes on the map: its point moved by label_offset_ems in the
    label's turned frame, as the adapter's ``text-offset`` moves it."""
    right, down = label_offset_ems(properties)
    if (not right and not down) or resolution <= 0:
        return lon, lat
    turn = math.pi - (properties.get("rotation") or 0)
    x, y = right * size, down * size
    east = (x * math.cos(turn) - y * math.sin(turn)) * resolution
    south = (x * math.sin(turn) + y * math.cos(turn)) * resolution
    mercator_x = math.radians(lon) * EARTH_RADIUS_M + east
    mercator_y = EARTH_RADIUS_M * math.log(math.tan(math.pi / 4 + math.radians(lat) / 2)) - south
    return math.degrees(mercator_x / EARTH_RADIUS_M), math.degrees(
        2 * math.atan(math.exp(mercator_y / EARTH_RADIUS_M)) - math.pi / 2
    )


def ground_metres_per_pixel(points: list, resolution: float) -> float | None:
    """The map's Web Mercator metres per pixel made true at the measure's middle latitude,
    as renderMeasureForAdapter hands the library its scale."""
    latitudes = [point[1] for point in points]
    if not latitudes or resolution <= 0:
        return None
    return resolution * math.cos(math.radians((min(latitudes) + max(latitudes)) / 2))


def build_features(items: list[dict], fields: dict, resolution: float) -> tuple[dict, dict]:
    """The features of each layer for ``items``, the lowest first, rendered at
    ``resolution`` Web Mercator metres per pixel; and each measure's rendered parts by
    id, for picking and highlighting."""
    renders = [(item["id"], _render(to_control_measure(item), resolution)) for item in items]
    return render_features(renders, fields, resolution)


#: What the library drew for a measure at a scale. Any change to the scenario redraws
#: every measure, and the library takes some 6 ms each, so an edit with 150 on the map
#: cost a second before only the changed ones were rendered again.
_RENDER_CACHE: dict[tuple[str, float | None], dict | None] = {}
_RENDER_CACHE_SIZE = 8192


def _render(measure: dict, resolution: float) -> dict | None:
    ground = ground_metres_per_pixel(measure["controlPoints"], resolution)
    key = (json.dumps(measure, sort_keys=True, default=str), ground)
    if key not in _RENDER_CACHE:
        # Every zoom step fills it with a new set; start over rather than track ages.
        if len(_RENDER_CACHE) >= _RENDER_CACHE_SIZE:
            _RENDER_CACHE.clear()
        _RENDER_CACHE[key] = library.render(measure, ground)
    return _RENDER_CACHE[key]


def warm(measures: Iterable[dict], resolution: float, seconds: float) -> bool:
    """Render the next of ``measures`` (an iterator of to_control_measure's results) at
    ``resolution`` and work their parts out, for at most ``seconds``; True when the
    iterator is used up. The library takes a few milliseconds a measure the first time,
    so the measures that appear later in the scenario are rendered in idle moments
    rather than in the playback frame that first shows them, which stalled on it."""
    deadline = time.perf_counter() + seconds
    for measure in measures:
        render = _render(measure, resolution)
        if render is not None:
            _parts(render, resolution)
        if time.perf_counter() > deadline:
            return False
    return True


def _parts(render: dict, resolution: float) -> list[tuple]:
    """A render's drawable parts at ``resolution`` as (layer kind, geometry, attribute
    values), kept on the render: any change to the control measures builds every one's
    features again, and parsing each part's GeoJSON and style was most of that."""
    kept = render.get("_parts")
    if kept is not None and kept[0] == resolution:
        return kept[1]
    parts = []
    for part in render["features"]:
        geometry = part.get("geometry") or {}
        properties = part.get("properties") or {}
        kind = _kind(geometry, properties)
        if kind is None:
            continue
        values = _attributes(properties, resolution)
        if values is None:
            continue
        shape = geometry_from_geojson(geometry)
        if shape is None or shape.isNull():
            continue
        if kind == "labels":
            point = shape.asPoint()
            shape = QgsGeometry.fromPointXY(
                QgsPointXY(*_label_point(point.x(), point.y(), properties, values["size"], resolution))
            )
        else:
            shape.convertToMultiType()
        parts.append((kind, shape, values))
    render["_parts"] = (resolution, parts)
    return parts


def render_features(renders: list, fields: dict, resolution: float) -> tuple[dict, dict]:
    """The features of each layer for ``(id, render)`` pairs, the lowest first, and each
    render's parts by id."""
    built: dict[str, list[QgsFeature]] = {kind: [] for kind in KINDS}
    rendered: dict[str, list[dict]] = {}
    names = {kind: fields[kind].names() for kind in KINDS if kind in fields}
    order = 0
    for measure_id, render in renders:
        if render is None:
            continue
        rendered[measure_id] = render["features"]
        for kind, shape, values in _parts(render, resolution):
            feature = QgsFeature(fields[kind])
            feature.setGeometry(shape)
            order += 1
            feature.setAttributes(
                [
                    measure_id if name == "id" else order if name == "zorder" else values.get(name)
                    for name in names[kind]
                ]
            )
            built[kind].append(feature)
    return built, rendered


def symbol_features(point_symbols: list[dict], fields: QgsFields, resolution: float) -> tuple[list, dict]:
    """The features of the symbols layer for ``point_symbols`` (control_measures'), the
    lowest first, at ``resolution`` metres per pixel; and each one's point as a part, for
    picking and highlighting."""
    built, parts = [], {}
    for order, symbol in enumerate(point_symbols):
        pixels = point_symbol_pixels(symbol["size"], resolution)
        picture = symbols.point_symbol_svg(symbol["sidc"], pixels, symbol.get("textAmplifiers"))
        if picture is None:
            continue
        path, width, _height = picture
        lon, lat = symbol["position"][:2]
        feature = QgsFeature(fields)
        feature.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(lon, lat)))
        feature["id"] = symbol["id"]
        feature["zorder"] = order
        feature["symbol"] = path
        feature["size"] = width
        feature["width"] = width
        # Radians clockwise from north, as tactical-draw stores it.
        feature["rotation"] = math.degrees(symbol.get("rotation") or 0)
        built.append(feature)
        parts[symbol["id"]] = [{"geometry": {"type": "Point", "coordinates": [lon, lat]}, "properties": {}}]
    return built, parts


def _kind(geometry: dict, properties: dict) -> str | None:
    geometry_type = geometry.get("type")
    if geometry_type == "Point":
        return "labels" if isinstance(properties.get("text"), str) else None
    if geometry_type in ("LineString", "MultiLineString"):
        return "lines"
    if geometry_type in ("Polygon", "MultiPolygon"):
        return "areas"
    return None


def _attributes(properties: dict, resolution: float) -> dict | None:
    style = properties.get("style") or {}
    stroke = rgba(style.get("strokeColor"), 1.0, DEFAULT_COLOR)
    if isinstance(properties.get("text"), str):
        sized = text_appearance(properties, resolution)
        if sized is None:
            if properties.get("textSizePixels") is not None or properties.get("textSizeMeters") is not None:
                return None
            sized = (DEFAULT_TEXT_SIZE, 1.0)
        size, opacity = sized
        text = properties["text"]
        text_style = properties.get("textStyle")
        if properties.get("textHalo"):
            halo, halo_color = halo_width(size), properties.get("textHaloColor") or TEXT_HALO_COLOR
        elif properties.get("textBackground"):
            halo, halo_color = BACKGROUND_HALO, TEXT_HALO_COLOR
        else:
            halo, halo_color = 0.0, TEXT_HALO_COLOR
        return {
            "stroke": stroke,
            "text": text.upper() if text_style == "caps" else text,
            "size": size,
            "rotation": 180 - math.degrees(properties.get("rotation") or 0),
            "halign": _HALIGN.get(properties.get("textAnchor"), "Center"),
            "justify": _JUSTIFY.get(properties.get("textJustify"), "Center"),
            "italic": int(text_style == "italic"),
            "light": int(text_style == "light"),
            "halo": halo,
            "halo_color": rgba(halo_color, 1.0, TEXT_HALO_COLOR),
            "opacity": round(opacity * 100, 1),
        }
    width = float(style.get("strokeWidth") if style.get("strokeWidth") is not None else DEFAULT_WIDTH)
    dash = style.get("strokeDash") or []
    values = {
        "stroke": stroke,
        "width": width,
        "dash": ";".join(f"{value * width:g}" for value in dash),
        "fill": "",
        "pattern": "",
    }
    pattern = style.get("fillPattern")
    if pattern and pattern != "solid":
        color = properties.get("fillColor") or style.get("fillColor") or "rgba(0,0,0,0)"
        values["pattern"] = library.pattern_image(color, pattern)
        if resolution > 0:
            zoom = math.log2(ZOOM0_METRES_PER_PIXEL / resolution)
            values["tile"] = PATTERN_TILE_PX * 2 ** (zoom - math.floor(zoom))
    elif style.get("fillColor") is not None:
        values["fill"] = rgba(style["fillColor"], 1.0, DEFAULT_COLOR)
    return values


def parts_at(layers: dict, point, to_canvas, to_wgs84, per_pixel: float) -> list[str]:
    """The measures drawn under ``point`` (canvas coordinates), the topmost first: a label
    point, a line or an area outline within the pick tolerance, or inside an area."""
    reach = PICK_TOLERANCE_PX * per_pixel
    half = reach + 40 * per_pixel
    search = to_wgs84.transformBoundingBox(
        QgsRectangle(point.x() - half, point.y() - half, point.x() + half, point.y() + half)
    )
    click = QgsGeometry.fromPointXY(point)
    hits = []
    for kind in (SYMBOLS, *KINDS):
        layer = layers.get(kind)
        if layer is None:
            continue
        for feature in layer.getFeatures(QgsFeatureRequest().setFilterRect(search)):
            shape = QgsGeometry(feature.geometry())
            shape.transform(to_canvas)
            if kind == SYMBOLS:
                # Its picture reaches half its width from its point.
                if shape.distance(click) <= (feature["width"] or 0) / 2 * per_pixel:
                    hits.append((-1e9 - feature["zorder"], feature["id"]))
                continue
            if kind == "areas" and shape.contains(click):
                hits.append((-feature["zorder"], feature["id"]))
                continue
            outline = shape.convertToType(Qgis.GeometryType.Line, True) if kind == "areas" else shape
            drawn = 0.0 if kind == "labels" else (feature["width"] or 0) / 2
            if outline is not None and outline.distance(click) <= reach + drawn * per_pixel:
                hits.append((-feature["zorder"], feature["id"]))
    found: list[str] = []
    for _order, measure_id in sorted(hits):
        if measure_id not in found:
            found.append(measure_id)
    return found


def drawn_positions(parts: list[dict]) -> list[list[float]]:
    """Every [lon, lat] of a measure's rendered parts."""
    found: list[list[float]] = []

    def walk(coordinates) -> None:
        if isinstance(coordinates, list) and coordinates:
            if isinstance(coordinates[0], (int, float)):
                found.append(coordinates[:2])
            else:
                for each in coordinates:
                    walk(each)

    for part in parts:
        walk((part.get("geometry") or {}).get("coordinates"))
    return found


_MEASURE_ICONS: dict[tuple[int, int], QIcon] = {}


def measure_icon(color: QColor, size: int = 20) -> QIcon:
    """A control measure's polyline icon in ``color``, as the Layers tab tints it; one
    picture per colour, as the tab asks for every row's on each rebuild."""
    key = (color.rgba(), size)
    if key not in _MEASURE_ICONS:
        _MEASURE_ICONS[key] = _measure_icon(color, size)
    return _MEASURE_ICONS[key]


def _measure_icon(color: QColor, size: int) -> QIcon:
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
        f'<path fill="{color.name()}" fill-opacity="{color.alphaF():.3f}" d="{POLYLINE_ICON_PATH}"/></svg>'
    )
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    QSvgRenderer(QByteArray(svg.encode())).render(painter, QRectF(0, 0, size, size))
    painter.end()
    return QIcon(pixmap)


def kmz_label_png(image: dict) -> bytes | None:
    """renderControlMeasureLabelBlob: a KMZ's rendered label as the web app's canvas draws
    it, lines 1.2 high, a halo or a white backdrop stroked under the letters."""
    text = image["text"].upper() if image.get("textStyle") == "caps" else image["text"]
    lines = text.split("\n")
    size = float(image["fontSize"])
    face = QFont("sans-serif")
    face.setPixelSize(max(1, round(size)))
    face.setItalic(image.get("textStyle") == "italic")
    face.setWeight(QFont.Weight.Light if image.get("textStyle") == "light" else QFont.Weight.Normal)
    metrics = QFontMetricsF(face)
    line_height = math.ceil(size * 1.2)
    widest = max(1, *(math.ceil(metrics.horizontalAdvance(line)) for line in lines))
    if image.get("textBackground"):
        effect = max(3, size * 0.22)
    elif image.get("textHalo"):
        effect = max(2, size / 4)
    else:
        effect = 0
    padding = math.ceil(effect + 2)
    width, height = widest + padding * 2, line_height * max(1, len(lines)) + padding * 2
    picture = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    picture.fill(Qt.GlobalColor.transparent)
    painter = QPainter(picture)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    align = image.get("textJustify") or "center"
    for index, line in enumerate(lines):
        advance = metrics.horizontalAdvance(line)
        x = {"left": padding, "right": width - padding - advance}.get(align, (width - advance) / 2)
        path = QPainterPath()
        path.addText(x, padding + index * line_height + metrics.ascent(), face, line)
        if effect:
            color = "#ffffff" if image.get("textBackground") else image.get("textHaloColor") or "#ffffff"
            pen = QPen(css_color(color), effect)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.strokePath(path, pen)
        painter.fillPath(path, css_color(image.get("color")))
    painter.end()
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    return bytes(data) if picture.save(buffer, "PNG") else None
