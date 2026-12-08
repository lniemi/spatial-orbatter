"""The scenario's drawn features on the QGIS map, styled as ORBAT Mapper styles them.

Every geometry item of the visible overlay layers becomes a feature in one of the memory
layers for points, lines and areas, and a line's end arrows points in a fourth. Its
simplestyle properties (``stroke``, ``fill``, ``marker-symbol``, ``showLabel``…) become
attributes that the layers' symbols and labels read, with ORBAT Mapper's defaults where a
property is absent (spec section 6.3). A circle is a point with a radius in ORBAT Mapper
and is drawn here, as there, as a 48-step geodesic polygon.

Not drawn yet: reference layers (images, XYZ, TileJSON, KML).
"""

from __future__ import annotations

import json
import math
import re
from typing import TYPE_CHECKING

from qgis.core import (
    Qgis,
    QgsApplication,
    QgsFeature,
    QgsFeatureRequest,
    QgsField,
    QgsFields,
    QgsFillSymbol,
    QgsGeometry,
    QgsJsonUtils,
    QgsLineSymbol,
    QgsMarkerSymbol,
    QgsPalLayerSettings,
    QgsPointXY,
    QgsProperty,
    QgsSimpleFillSymbolLayer,
    QgsSimpleLineSymbolLayer,
    QgsSimpleMarkerSymbolLayer,
    QgsSingleSymbolRenderer,
    QgsSvgMarkerSymbolLayer,
    QgsSymbolLayer,
    QgsTextBufferSettings,
    QgsTextFormat,
    QgsUnitTypes,
    QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
    QgsWkbTypes,
)
from qgis.PyQt.QtCore import Qt, QVariant
from qgis.PyQt.QtGui import QColor, QFont, QIcon

from plugin.editor import arrow_symbols
from plugin.utils.fields import make_field
from plugin.utils.geojson import geometry_from_geojson

if TYPE_CHECKING:
    from plugin.scenario.codec import ScenarioState

#: The layers, top first: markers over line-end arrows over lines over areas.
KINDS = ("points", "arrows", "lines", "areas")
_LAYER_TYPES = {"points": "MultiPoint", "arrows": "Point", "lines": "MultiLineString", "areas": "MultiPolygon"}
_LAYER_NAMES = {
    "points": "Features: points",
    "arrows": "Features: arrows",
    "lines": "Features: lines",
    "areas": "Features: areas",
}

DEFAULT_STROKE = "#555555"
DEFAULT_FILL = "#555555"
DEFAULT_FILL_OPACITY = 0.25
DEFAULT_MARKER_COLOR = "#7e7e7e"
MARKER_RADIUS = {"small": 3.75, "medium": 5.0, "large": 7.5}
#: ORBAT Mapper's marker symbols as QGIS simple-marker shapes, with a rotation for "x".
MARKER_SHAPES = {
    "circle": ("circle", 0),
    "square": ("square", 0),
    "triangle": ("equilateral_triangle", 0),
    "star": ("star", 0),
    "cross": ("cross_fill", 0),
    "x": ("cross_fill", 45),
    "hexagon": ("hexagon", 0),
    "pentagon": ("pentagon", 0),
}
PEN_STYLES = {"solid": "solid", "dashed": "dash", "dotted": "dot"}
#: QGIS theme icons for ORBAT Mapper's feature kinds (getGeometryIcon); areas otherwise.
GEOMETRY_ICONS = {
    "Point": "/mIconPointLayer.svg",
    "MultiPoint": "/mIconPointLayer.svg",
    "LineString": "/mIconLineLayer.svg",
    "MultiLineString": "/mIconLineLayer.svg",
    "Circle": "/mActionCircleCenterPoint.svg",
}
#: Where a label sits by its point, in QGIS's quadrant numbers (3 left of it, 4 over it,
#: 5 right of it): ORBAT Mapper's default text-align, left, puts the text on the right.
LABEL_QUADRANTS = {"center": 4, "right": 3, "end": 3}
QUADRANT_RIGHT = 5
EARTH_RADIUS_M = 6371008.8
CIRCLE_STEPS = 48
#: simplestyle's defaultTextSize: a feature label's size without a ``text-size``.
DEFAULT_TEXT_SIZE = 13.0

_FIELDS = (
    ("id", QVariant.String),
    ("layer", QVariant.String),
    ("name", QVariant.String),
    ("label", QVariant.String),
    ("zorder", QVariant.Int),
    ("stroke", QVariant.String),
    ("stroke_width", QVariant.Double),
    ("stroke_style", QVariant.String),
    ("fill", QVariant.String),
    ("marker_color", QVariant.String),
    ("marker_size", QVariant.Double),
    ("marker_shape", QVariant.String),
    ("marker_angle", QVariant.Double),
    ("quadrant", QVariant.Int),
    ("label_dx", QVariant.Double),
    ("label_dy", QVariant.Double),
    ("label_size", QVariant.Double),
    ("selected", QVariant.Int),
    ("highlight", QVariant.String),
    ("highlight_size", QVariant.Double),
    ("arrow_svg", QVariant.String),
    ("arrow_size", QVariant.Double),
    ("arrow_angle", QVariant.Double),
)
#: The yellow under a picked feature: 5 px wider than its line, or 5 px more radius.
HIGHLIGHT = "#facc15"
HIGHLIGHT_GROWTH = 5


def create_layer(kind: str) -> QgsVectorLayer:
    """An empty memory layer for one geometry kind, with its symbol and labels."""
    layer = QgsVectorLayer(f"{_LAYER_TYPES[kind]}?crs=EPSG:4326", _LAYER_NAMES[kind], "memory")
    fields = QgsFields()
    for name, field_type in _FIELDS:
        fields.append(make_field(name, field_type))
    layer.dataProvider().addAttributes(fields)
    layer.updateFields()
    renderer = QgsSingleSymbolRenderer(_symbol(kind))
    renderer.setOrderBy(QgsFeatureRequest.OrderBy([QgsFeatureRequest.OrderByClause("zorder", True)]))
    renderer.setOrderByEnabled(True)
    layer.setRenderer(renderer)
    layer.setLabeling(QgsVectorLayerSimpleLabeling(_labels(kind)))
    layer.setLabelsEnabled(True)
    return layer


def _field(name: str) -> QgsProperty:
    return QgsProperty.fromField(name)


def _symbol(kind: str):
    if kind == "arrows":
        return _arrow_symbol()
    symbol = _plain_symbol(kind)
    symbol.insertSymbolLayer(0, _highlight(kind))
    return symbol


def _arrow_symbol():
    """A line end's arrow: its shape, size, heading and the line's colour from the fields."""
    marker = QgsSvgMarkerSymbolLayer("")
    marker.setSizeUnit(QgsUnitTypes.RenderPixels)
    marker.setDataDefinedProperty(QgsSymbolLayer.PropertyName, _field("arrow_svg"))
    marker.setDataDefinedProperty(QgsSymbolLayer.PropertySize, _field("arrow_size"))
    marker.setDataDefinedProperty(QgsSymbolLayer.PropertyAngle, _field("arrow_angle"))
    marker.setDataDefinedProperty(QgsSymbolLayer.PropertyFillColor, _field("stroke"))
    marker.setDataDefinedProperty(QgsSymbolLayer.PropertyStrokeColor, _field("stroke"))
    symbol = QgsMarkerSymbol()
    symbol.changeSymbolLayer(0, marker)
    return symbol


def _highlight(kind: str):
    """ORBAT Mapper's highlight layers: a yellow disc under a picked point, a wider yellow
    line under a picked line or area outline, switched on by the "selected" field."""
    if kind == "points":
        layer = QgsSimpleMarkerSymbolLayer()
        layer.setSizeUnit(QgsUnitTypes.RenderPixels)
        layer.setStrokeStyle(Qt.PenStyle.NoPen)
        layer.setDataDefinedProperty(QgsSymbolLayer.PropertySize, _field("highlight_size"))
        layer.setDataDefinedProperty(QgsSymbolLayer.PropertyFillColor, _field("highlight"))
    else:
        layer = QgsSimpleLineSymbolLayer()
        layer.setWidthUnit(QgsUnitTypes.RenderPixels)
        layer.setPenCapStyle(Qt.PenCapStyle.RoundCap)
        layer.setPenJoinStyle(Qt.PenJoinStyle.RoundJoin)
        layer.setDataDefinedProperty(
            QgsSymbolLayer.PropertyStrokeWidth, QgsProperty.fromExpression(f'"stroke_width" + {HIGHLIGHT_GROWTH}')
        )
        layer.setDataDefinedProperty(QgsSymbolLayer.PropertyStrokeColor, _field("highlight"))
    layer.setDataDefinedProperty(QgsSymbolLayer.PropertyLayerEnabled, QgsProperty.fromExpression('"selected" = 1'))
    return layer


def _plain_symbol(kind: str):
    if kind == "points":
        marker = QgsSimpleMarkerSymbolLayer()
        marker.setSizeUnit(QgsUnitTypes.RenderPixels)
        marker.setStrokeColor(QColor("#fafafa"))
        marker.setStrokeWidth(2)
        marker.setStrokeWidthUnit(QgsUnitTypes.RenderPixels)
        marker.setDataDefinedProperty(QgsSymbolLayer.PropertyName, _field("marker_shape"))
        marker.setDataDefinedProperty(QgsSymbolLayer.PropertyFillColor, _field("marker_color"))
        marker.setDataDefinedProperty(QgsSymbolLayer.PropertySize, _field("marker_size"))
        marker.setDataDefinedProperty(QgsSymbolLayer.PropertyAngle, _field("marker_angle"))
        symbol = QgsMarkerSymbol()
        symbol.changeSymbolLayer(0, marker)
        return symbol
    if kind == "lines":
        line = QgsSimpleLineSymbolLayer()
        line.setWidthUnit(QgsUnitTypes.RenderPixels)
        line.setPenCapStyle(Qt.PenCapStyle.RoundCap)
        line.setPenJoinStyle(Qt.PenJoinStyle.RoundJoin)
        line.setDataDefinedProperty(QgsSymbolLayer.PropertyStrokeColor, _field("stroke"))
        line.setDataDefinedProperty(QgsSymbolLayer.PropertyStrokeWidth, _field("stroke_width"))
        line.setDataDefinedProperty(QgsSymbolLayer.PropertyStrokeStyle, _field("stroke_style"))
        symbol = QgsLineSymbol()
        symbol.changeSymbolLayer(0, line)
        return symbol
    fill = QgsSimpleFillSymbolLayer()
    fill.setStrokeWidthUnit(QgsUnitTypes.RenderPixels)
    fill.setPenJoinStyle(Qt.PenJoinStyle.RoundJoin)
    fill.setDataDefinedProperty(QgsSymbolLayer.PropertyFillColor, _field("fill"))
    fill.setDataDefinedProperty(QgsSymbolLayer.PropertyStrokeColor, _field("stroke"))
    fill.setDataDefinedProperty(QgsSymbolLayer.PropertyStrokeWidth, _field("stroke_width"))
    fill.setDataDefinedProperty(QgsSymbolLayer.PropertyStrokeStyle, _field("stroke_style"))
    symbol = QgsFillSymbol()
    symbol.changeSymbolLayer(0, fill)
    return symbol


def _labels(kind: str) -> QgsPalLayerSettings:
    """ORBAT Mapper's feature labels: Noto Sans Italic, 13 px unless the feature's style
    sets a ``text-size``, #333333 on a 2 px halo."""
    settings = QgsPalLayerSettings()
    settings.fieldName = "label"
    text_format = QgsTextFormat()
    label_font = QFont("Noto Sans")
    label_font.setItalic(True)
    text_format.setFont(label_font)
    text_format.setSize(DEFAULT_TEXT_SIZE)
    text_format.setSizeUnit(QgsUnitTypes.RenderPixels)
    text_format.setColor(QColor("#333333"))
    halo = QgsTextBufferSettings()
    halo.setEnabled(True)
    halo.setSize(2)
    halo.setSizeUnit(QgsUnitTypes.RenderPixels)
    halo.setColor(QColor("#FBFCFB"))
    text_format.setBuffer(halo)
    settings.setFormat(text_format)
    properties = settings.dataDefinedProperties()
    properties.setProperty(QgsPalLayerSettings.Size, _field("label_size"))
    if kind == "lines":
        settings.placement = Qgis.LabelPlacement.Horizontal
        settings.setDataDefinedProperties(properties)
        return settings
    settings.placement = Qgis.LabelPlacement.OverPoint
    settings.offsetUnits = QgsUnitTypes.RenderPixels
    properties.setProperty(
        QgsPalLayerSettings.OffsetXY, QgsProperty.fromExpression('"label_dx" || \',\' || "label_dy"')
    )
    properties.setProperty(QgsPalLayerSettings.OffsetQuad, _field("quadrant"))
    settings.setDataDefinedProperties(properties)
    return settings


def text_size(style: dict) -> float:
    """getTextSize: the feature's label size in pixels, ``defaultTextSize`` unless its
    style sets a positive ``text-size``."""
    size = style.get("text-size")
    return (
        float(size) if isinstance(size, (int, float)) and not isinstance(size, bool) and size > 0 else DEFAULT_TEXT_SIZE
    )


def _color(value, default: str) -> QColor:
    """A CSS colour: a name, #rgb, #rrggbb, or rgb()/rgba()."""
    if isinstance(value, str) and value.strip():
        color = QColor(value.strip())
        if color.isValid():
            return color
        match = re.fullmatch(
            r"rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*(?:,\s*([\d.]+)\s*)?\)", value.strip()
        )
        if match:
            red, green, blue = (min(255, round(float(part))) for part in match.groups()[:3])
            alpha = float(match.group(4)) if match.group(4) is not None else 1.0
            return QColor(red, green, blue, round(255 * min(1.0, alpha)))
    return QColor(default)


def css_color(value, default: str = "#000000") -> QColor:
    """A CSS colour as a QColor, which reads names and hex but not rgb()."""
    return _color(value, default)


def rgba(value, opacity: float, default: str) -> str:
    """The colour as QGIS reads it, ``r,g,b,a``, its alpha times ``opacity``."""
    color = _color(value, default)
    alpha = round(color.alpha() * max(0.0, min(1.0, opacity)))
    return f"{color.red()},{color.green()},{color.blue()},{alpha}"


def _number(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def shown_at_zoom(style: dict | None, zoom: float | None) -> bool:
    """ORBAT Mapper's ``limitVisibility``: with it on, drawn only from ``minZoom`` to
    ``maxZoom``. Units and features both have it."""
    style = style or {}
    if zoom is None or not style.get("limitVisibility"):
        return True
    return _number(style.get("minZoom"), 0.0) <= zoom <= _number(style.get("maxZoom"), 24.0)


def _label_shown(style: dict, zoom: float | None) -> bool:
    """A label has its own zoom range, ``textMinZoom`` to ``textMaxZoom``."""
    return zoom is None or _number(style.get("textMinZoom"), 0.0) <= zoom <= _number(style.get("textMaxZoom"), 24.0)


def feature_kind(item: dict) -> str:
    """What ORBAT Mapper calls a feature's shape: its geometryKind, else its GeoJSON type."""
    return (item.get("geometryMeta") or {}).get("geometryKind") or (item.get("geometry") or {}).get("type") or "Polygon"


def geometry_icon(kind: str) -> QIcon:
    return QgsApplication.getThemeIcon(GEOMETRY_ICONS.get(kind, "/mIconPolygonLayer.svg"))


def _positions(geometry: dict | None, found: list) -> list:
    """Every [lon, lat] of a GeoJSON geometry, collections included."""
    for part in (geometry or {}).get("geometries") or []:
        _positions(part, found)

    def walk(coordinates) -> None:
        if isinstance(coordinates, list) and coordinates:
            if isinstance(coordinates[0], (int, float)):
                found.append(coordinates[:2])
            else:
                for each in coordinates:
                    walk(each)

    walk((geometry or {}).get("coordinates"))
    return found


def positions(geometry: dict | None) -> list:
    """Every [lon, lat] of a GeoJSON geometry."""
    return _positions(geometry, [])


def first_position(geometry: dict | None) -> list | None:
    positions = _positions(geometry, [])
    return positions[0] if positions else None


def reference_position(item: dict) -> list | None:
    """duplicateReference: a control measure's first control point, else the feature's
    first position."""
    if item.get("kind") == "tacticalGraphic":
        points = {**item, **(item.get("_state") or {})}.get("controlPoints") or []
        return points[0] if points else None
    if item.get("kind") == "pointSymbol":
        return {**item, **(item.get("_state") or {})}.get("position")
    return first_position(item.get("geometry"))


def feature_bounds(items: list[dict]) -> tuple[float, float, float, float] | None:
    """(west, south, east, north) of the items as they are now, circles out to their radius."""
    lons, lats = [], []
    for item in items:
        current = {**item, **(item.get("_state") or {})}
        if current.get("kind") == "tacticalGraphic":
            # controlMeasureExtentFeature: its control points frame it, drawn or not.
            for lon, lat, *_rest in current.get("controlPoints") or []:
                lons.append(lon)
                lats.append(lat)
            continue
        if current.get("kind") == "pointSymbol":
            if current.get("position"):
                lons.append(current["position"][0])
                lats.append(current["position"][1])
            continue
        meta = current.get("geometryMeta") or {}
        radius = float(meta.get("radius") or 0) if meta.get("geometryKind") == "Circle" else 0.0
        for lon, lat in _positions(current.get("geometry"), []):
            dlat = math.degrees(radius / EARTH_RADIUS_M)
            dlon = dlat / max(math.cos(math.radians(lat)), 0.01)
            lons += [lon - dlon, lon + dlon]
            lats += [lat - dlat, lat + dlat]
    return (min(lons), min(lats), max(lons), max(lats)) if lons else None


def geodesic_circle(lon: float, lat: float, radius_m: float, steps: int = CIRCLE_STEPS) -> QgsGeometry:
    """turf's circle: a geodesic polygon of ``steps`` points around the centre."""
    phi1, lambda1 = math.radians(lat), math.radians(lon)
    delta = radius_m / EARTH_RADIUS_M
    ring = []
    for step in range(steps):
        bearing = math.radians(-360 * step / steps)
        phi2 = math.asin(math.sin(phi1) * math.cos(delta) + math.cos(phi1) * math.sin(delta) * math.cos(bearing))
        lambda2 = lambda1 + math.atan2(
            math.sin(bearing) * math.sin(delta) * math.cos(phi1), math.cos(delta) - math.sin(phi1) * math.sin(phi2)
        )
        ring.append(QgsPointXY(math.degrees(lambda2), math.degrees(phi2)))
    ring.append(ring[0])
    return QgsGeometry.fromPolygonXY([ring])


def _geometry(item: dict) -> QgsGeometry | None:
    geometry = item.get("geometry")
    if not isinstance(geometry, dict):
        return None
    meta = item.get("geometryMeta") or {}
    if meta.get("geometryKind") == "Circle" and geometry.get("type") == "Point" and meta.get("radius"):
        lon, lat = geometry["coordinates"][:2]
        return geodesic_circle(lon, lat, float(meta["radius"]))
    built = geometry_from_geojson(geometry)
    return None if built is None or built.isNull() else built


def _parts(geometry: QgsGeometry) -> list[tuple[str, QgsGeometry]]:
    """(kind, geometry) of each part, a geometry collection split by type."""
    if QgsWkbTypes.flatType(geometry.wkbType()) == QgsWkbTypes.GeometryCollection:
        return [part for child in geometry.asGeometryCollection() for part in _parts(child)]
    kinds = {
        QgsWkbTypes.PointGeometry: "points",
        QgsWkbTypes.LineGeometry: "lines",
        QgsWkbTypes.PolygonGeometry: "areas",
    }
    kind = kinds.get(geometry.type())
    if kind is None:
        return []
    geometry.convertToMultiType()
    return [(kind, geometry)]


def _attributes(
    item: dict, layer_id: str, order: int, opacity: float, zoom: float | None = None, selected: bool = False
) -> dict:
    style = item.get("style") or {}
    user_data = item.get("userData") or {}
    radius = MARKER_RADIUS.get(style.get("marker-size") or "medium", MARKER_RADIUS["medium"])
    symbol = style.get("marker-symbol") or "circle"
    shape, angle = MARKER_SHAPES.get(symbol, MARKER_SHAPES["circle"])
    # A circle marker is drawn at its radius; the other shapes in ORBAT Mapper's icon
    # canvas of max(20, 2.4 r) px, with the shape filling size / 2.6 of it.
    size = 2 * radius if shape == "circle" else 2 * max(20.0, 2.4 * radius) / 2.6
    fill = style.get("fill", DEFAULT_FILL)
    fill_opacity = _number(style.get("fill-opacity"), DEFAULT_FILL_OPACITY)
    label = ""
    if style.get("showLabel") and _label_shown(style, zoom):
        label = item.get("name") or user_data.get("title") or user_data.get("name") or ""
    return {
        "id": item["id"],
        "layer": layer_id,
        "name": item.get("name") or "",
        "label": label,
        "zorder": order,
        "stroke": rgba(style.get("stroke"), _number(style.get("stroke-opacity"), 1.0) * opacity, DEFAULT_STROKE),
        "stroke_width": _number(style.get("stroke-width"), 2.0),
        "stroke_style": PEN_STYLES.get(style.get("stroke-style") or "solid", "solid"),
        "fill": "0,0,0,0" if fill is None or fill_opacity <= 0 else rgba(fill, fill_opacity * opacity, DEFAULT_FILL),
        "marker_color": rgba(style.get("marker-color"), opacity, DEFAULT_MARKER_COLOR),
        "marker_size": size,
        "marker_shape": shape,
        "marker_angle": angle,
        "quadrant": LABEL_QUADRANTS.get(style.get("text-align") or "left", QUADRANT_RIGHT),
        "label_dx": _number(style.get("text-offset-x"), 15.0),
        "label_dy": _number(style.get("text-offset-y"), 0.0),
        "label_size": text_size(style),
        "selected": int(selected),
        "highlight": rgba(HIGHLIGHT, opacity, HIGHLIGHT),
        # The web app grows the marker's radius, whatever shape its icon draws.
        "highlight_size": 2 * (radius + HIGHLIGHT_GROWTH),
    }


def _visible_items(state: ScenarioState, zoom: float | None = None):
    """(layer id, layer opacity, stack order, item as it is now) of every item to draw
    at this zoom, bottom layer first."""
    order = 0
    for layer_id in state.layer_stack:
        layer = state.layer_stack_map.get(layer_id) or {}
        if layer.get("kind") != "overlay" or layer.get("_hidden") or layer.get("isHidden"):
            continue
        opacity = _number(layer.get("opacity"), 1.0)
        for item_id in layer.get("items") or []:
            item = state.layer_item_map.get(item_id)
            order += 1
            if item is None or item.get("kind", "geometry") != "geometry" or item.get("_hidden"):
                continue
            current = {**item, **(item.get("_state") or {})}
            if shown_at_zoom(current.get("style"), zoom):
                yield layer_id, opacity, order, current


def signature(state: ScenarioState, zoom: float | None = None, selected: set | frozenset = frozenset()) -> str:
    """What the feature layers would show now, so an unchanged view is not rebuilt."""
    shown = [
        (
            layer_id,
            opacity,
            order,
            item["id"],
            item.get("geometry"),
            item.get("geometryMeta"),
            item.get("style"),
            _label_shown(item.get("style") or {}, zoom),
            item["id"] in selected,
        )
        for layer_id, opacity, order, item in _visible_items(state, zoom)
    ]
    return json.dumps(shown, sort_keys=True, default=str)


def build_features(
    state: ScenarioState,
    fields: dict[str, QgsFields],
    zoom: float | None = None,
    selected: set | frozenset = frozenset(),
) -> dict[str, list[QgsFeature]]:
    """The features of each kind for the items visible at the current time and zoom,
    the ``selected`` ones highlighted."""
    built: dict[str, list[QgsFeature]] = {kind: [] for kind in KINDS}
    for layer_id, opacity, order, item in _visible_items(state, zoom):
        geometry = _geometry(item)
        if geometry is None:
            continue
        attributes = _attributes(item, layer_id, order, opacity, zoom, item["id"] in selected)
        for kind, part in _parts(geometry):
            feature = QgsFeature(fields[kind])
            feature.setGeometry(part)
            for name, value in attributes.items():
                feature.setAttribute(name, value)
            built[kind].append(feature)
        for point, arrow in _arrows(item):
            feature = QgsFeature(fields["arrows"])
            feature.setGeometry(point)
            for name, value in {**attributes, **arrow}.items():
                feature.setAttribute(name, value)
            built["arrows"].append(feature)
    return built


def _arrows(item: dict) -> list[tuple[QgsGeometry, dict]]:
    """ORBAT Mapper's line-end arrows: at a line's first and last vertex (of the first
    part with two, for several), turned to the great-circle heading of the end segment
    as getLineRotation turns them."""
    geometry = item.get("geometry") or {}
    style = item.get("style") or {}
    coordinates = geometry.get("coordinates") or []
    if geometry.get("type") == "LineString":
        line = coordinates
    elif geometry.get("type") == "MultiLineString":
        line = next((part for part in coordinates if len(part) > 1), [])
    else:
        return []
    if len(line) < 2:
        return []
    width = _number(style.get("stroke-width"), 2.0)
    ends = []
    for key, tip, adjacent in (("arrow-start", line[0], line[1]), ("arrow-end", line[-1], line[-2])):
        arrow = style.get(key)
        if arrow in arrow_symbols.ARROWS:
            attributes = {
                "arrow_svg": arrow_symbols.svg_path(arrow),
                "arrow_size": arrow_symbols.marker_size_px(arrow, width),
                "arrow_angle": _bearing(adjacent, tip) - 90,
            }
            ends.append((QgsGeometry.fromPointXY(QgsPointXY(tip[0], tip[1])), attributes))
    return ends


def _bearing(start, end) -> float:
    """turf's bearing: the initial great-circle heading from ``start`` to ``end``."""
    lon1, lat1, lon2, lat2 = (math.radians(value) for value in (start[0], start[1], end[0], end[1]))
    east = math.sin(lon2 - lon1) * math.cos(lat2)
    north = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(lon2 - lon1)
    return math.degrees(math.atan2(east, north))
