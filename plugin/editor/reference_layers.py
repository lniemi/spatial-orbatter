"""The scenario's map (reference) layers as QGIS layers, drawn as the web app's MapLibre map
draws them (mapLibreScenarioLayerController and its KML renderer).

XYZ and TileJSON layers are raster tiles, a TileJSON layer's address read from its
TileJSON. An image is placed by its centre, its scale in Web Mercator metres per image
pixel and its rotation, or else stretched over its extent; it is kept on disk as a PNG
with a world file that places it. A KML layer is read as the web app reads it (kml.py)
and drawn in its look, blue areas, lines and dots with the points' names under them, or
in the file's own styles and icons when the layer extracts them. An address that starts
with a slash is the web app's own, as the demo scenarios' images are. Every layer takes
the web app's opacity, 0.7 unless the layer sets one.
"""

from __future__ import annotations

import hashlib
import math
import os
from functools import lru_cache
from xml.etree.ElementTree import ParseError  # nosec B405 - only the exception type

from qgis.core import (
    Qgis,
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsFeature,
    QgsField,
    QgsFields,
    QgsFillSymbol,
    QgsGeometry,
    QgsLineSymbol,
    QgsMapLayer,
    QgsMarkerSymbol,
    QgsPalLayerSettings,
    QgsPointXY,
    QgsProject,
    QgsProperty,
    QgsRasterLayer,
    QgsRasterMarkerSymbolLayer,
    QgsSimpleFillSymbolLayer,
    QgsSimpleLineSymbolLayer,
    QgsSimpleMarkerSymbolLayer,
    QgsSingleSymbolRenderer,
    QgsSymbolLayer,
    QgsTextBufferSettings,
    QgsTextFormat,
    QgsUnitTypes,
    QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
)
from qgis.PyQt.QtCore import Qt, QVariant
from qgis.PyQt.QtGui import QColor, QFont, QImage
from qgis.utils import iface

from plugin.editor import basemap, kml, symbols
from plugin.editor.feature_layers import rgba
from plugin.utils.debug_logger import log_warning
from plugin.utils.fields import make_field

#: The web app's opacity for a map layer that sets none.
DEFAULT_OPACITY = 0.7
WGS84 = QgsCoordinateReferenceSystem("EPSG:4326")
WEB_MERCATOR = QgsCoordinateReferenceSystem("EPSG:3857")
#: Where an address that starts with a slash lives: the web app's own files, such as the
#: demo scenarios' images.
ORBAT_MAPPER_ORIGIN = "https://orbat-mapper.app"
#: The web app's KML look (createMapLibreKmlLayerRenderer): blue areas filled at a
#: quarter, 2 px lines, 10 px dots with a 1.5 px white rim, names 12 px under the points
#: on a white halo, and icons at most 32 px across at scale 1.
KML_COLOR = "#3388ff"
KML_FILL_OPACITY = 0.25
KML_LINE_WIDTH = 2.0
KML_DOT_PX = 10
KML_LABEL_COLOR = "#111827"
KML_LABEL_PX = 12
KML_ICON_PX = 32
#: MapLibre's zoom 0 as a QGIS scale at 96 DPI, for the zoom a KML layer's names start at.
ZOOM0_SCALE = 40075016.686 / 512 / (0.0254 / 96)
_KML_GEOMETRY = {"areas": "Polygon", "lines": "LineString", "points": "Point"}
_KML_FIELDS = {
    "areas": (
        ("name", QVariant.String),
        ("fill", QVariant.String),
        ("stroke", QVariant.String),
        ("stroke_width", QVariant.Double),
    ),
    "lines": (("name", QVariant.String), ("stroke", QVariant.String), ("stroke_width", QVariant.Double)),
    "points": (
        ("name", QVariant.String),
        ("color", QVariant.String),
        ("icon", QVariant.String),
        ("icon_size", QVariant.Double),
        ("icon_angle", QVariant.Double),
        ("label", QVariant.String),
        ("label_color", QVariant.String),
        ("label_size", QVariant.Double),
    ),
}


def _address(url: str) -> str:
    if url.startswith("//"):
        return "https:" + url
    return ORBAT_MAPPER_ORIGIN + url if url.startswith("/") else url


def _cache_dir() -> str:
    path = os.path.join(QgsApplication.qgisSettingsDirPath(), "spatial_orbatter", "map_images")
    os.makedirs(path, exist_ok=True)
    return path


def _download(url: str) -> bytes | None:
    """The bytes of a data URI, or of a web address; None for anything else."""
    data = symbols.data_uri_bytes(url)
    if data is None and url.startswith(("http://", "https://")):
        data = basemap.fetch_bytes(url)
    return data


def opacity(layer: dict) -> float:
    source = layer.get("source") or {}
    value = source.get("opacity") if source.get("opacity") is not None else layer.get("opacity")
    return DEFAULT_OPACITY if value is None else float(value)


def _tiles(url: str, name: str) -> QgsRasterLayer:
    return QgsRasterLayer(f"type=xyz&url={url}&zmin=0&zmax=19", name, "wms")


def _to_mercator(lon_lat) -> QgsPointXY:
    transform = QgsCoordinateTransform(WGS84, WEB_MERCATOR, QgsProject.instance())
    return transform.transform(QgsPointXY(lon_lat[0], lon_lat[1]))


def _extent(extent) -> tuple | None:
    """normalizeMapLayerExtent: an extent in degrees, or one in Web Mercator metres."""
    if not extent or len(extent) != 4:
        return None
    west, south, east, north = (float(value) for value in extent)
    if max(abs(west), abs(east)) <= 180 and max(abs(south), abs(north)) <= 90:
        low, high = _to_mercator((west, south)), _to_mercator((east, north))
        return low.x(), low.y(), high.x(), high.y()
    return west, south, east, north


def world_file(source: dict, width: int, height: int) -> tuple | None:
    """The world file (A, D, B, E, C, F) that places an image of ``width`` by ``height``
    pixels in Web Mercator as getImageLayerCoordinates does: by centre, scale and rotation
    (turned clockwise by ``imageRotate`` radians), else over its extent."""
    center, scale = source.get("imageCenter"), source.get("imageScale")
    extent = _extent(source.get("extent"))
    if (center is None or scale is None) and extent is not None:
        west, south, east, north = extent
        a, e = (east - west) / width, -(north - south) / height
        return a, 0.0, 0.0, e, west + a / 2, north + e / 2
    if center is None and extent is not None:
        middle = QgsPointXY((extent[0] + extent[2]) / 2, (extent[1] + extent[3]) / 2)
    else:
        middle = _to_mercator(center or (0, 0))
    scale_x, scale_y = (
        (scale[0], scale[1] if len(scale) > 1 else scale[0]) if isinstance(scale, list) else (scale or 1,) * 2
    )
    turn = -(source.get("imageRotate") or 0)
    a, d = scale_x * math.cos(turn), scale_x * math.sin(turn)
    b, e = scale_y * math.sin(turn), -scale_y * math.cos(turn)
    # The world file names the centre of the top-left pixel.
    column, row = 0.5 - width / 2, 0.5 - height / 2
    return a, d, b, e, middle.x() + column * a + row * b, middle.y() + column * d + row * e


def image_size(url: str) -> tuple[int, int] | None:
    """An image's width and height in pixels, or None when it cannot be read."""
    try:
        data = _download(_address(url))
    except OSError:
        return None
    image = QImage()
    return (image.width(), image.height()) if data and image.loadFromData(data) else None


def middle_of_map(url: str) -> dict:
    """Where the web app's OpenLayers map puts an image given no place: over the middle of
    the map, as wide as 960 screen pixels (its imageScale of res * 96 * 10 / width); nothing
    when the image cannot be read."""
    size = image_size(url)
    if size is None:
        return {}
    canvas = iface.mapCanvas()
    crs = canvas.mapSettings().destinationCrs()
    project = QgsProject.instance()
    centre = QgsCoordinateTransform(crs, QgsCoordinateReferenceSystem("EPSG:4326"), project).transform(
        canvas.extent().center()
    )
    metres = QgsCoordinateTransform(crs, QgsCoordinateReferenceSystem("EPSG:3857"), project).transformBoundingBox(
        canvas.extent()
    )
    scale = metres.width() / max(canvas.mapSettings().outputSize().width(), 1) * 96 * 10 / size[0]
    return {"imageCenter": [centre.x(), centre.y()], "imageScale": [scale, scale], "imageRotate": 0}


def _image(source: dict, name: str, url: str) -> QgsRasterLayer | None:
    try:
        data = _download(url)
    except OSError as error:
        log_warning(f"Map layer {name}: {error}")
        return None
    image = QImage()
    if not data or not image.loadFromData(data):
        log_warning(f"Map layer {name}: the image could not be read")
        return None
    placement = world_file(source, image.width(), image.height())
    if placement is None:
        return None
    key = hashlib.sha1(url.encode() + repr(placement).encode(), usedforsecurity=False).hexdigest()
    path = os.path.join(_cache_dir(), f"{key}.png")
    if not os.path.exists(path):
        image.save(path, "PNG")
        with open(f"{path[:-4]}.pgw", "w", encoding="ascii") as file:
            file.write("\n".join(f"{value:.10f}" for value in placement) + "\n")
    layer = QgsRasterLayer(path, name, "gdal")
    layer.setCrs(WEB_MERCATOR)
    return layer


# -- KML ---------------------------------------------------------------------------------


@lru_cache(maxsize=256)
def _kml_icon(href: str) -> tuple[str, float] | None:
    """A KML icon on disk and its width at scale 1, no more than 32 px on its longer side
    (getKmlIconPixelRatio)."""
    url = _address(href)
    try:
        data = _download(url)
    except OSError:
        return None
    image = QImage()
    if not data or not image.loadFromData(data):
        return None
    path = os.path.join(_cache_dir(), f"{hashlib.sha1(url.encode(), usedforsecurity=False).hexdigest()}.png")
    if not os.path.exists(path):
        image.save(path, "PNG")
    return path, image.width() / max(1.0, max(image.width(), image.height()) / KML_ICON_PX)


def _parts(geometry: dict):
    """(kind, QGIS geometry) of each part of a togeojson geometry."""
    kind, coordinates = geometry["type"], geometry.get("coordinates")
    if kind == "Point":
        yield "points", QgsGeometry.fromPointXY(QgsPointXY(coordinates[0], coordinates[1]))
    elif kind == "LineString":
        yield "lines", QgsGeometry.fromPolylineXY([QgsPointXY(p[0], p[1]) for p in coordinates])
    elif kind == "Polygon":
        yield "areas", QgsGeometry.fromPolygonXY([[QgsPointXY(p[0], p[1]) for p in ring] for ring in coordinates])
    elif kind == "GeometryCollection":
        for part in geometry["geometries"]:
            yield from _parts(part)


def _kml_values(kind: str, drawn: dict) -> list:
    """A feature's fields in the web app's KML look, its own style fields where it has them."""
    stroke_opacity = drawn.get("stroke_opacity", 1.0)
    stroke = rgba(drawn.get("stroke_color"), stroke_opacity, KML_COLOR)
    width = drawn.get("stroke_width", KML_LINE_WIDTH)
    if kind == "areas":
        fill = rgba(drawn.get("fill_color"), drawn.get("fill_opacity", KML_FILL_OPACITY), KML_COLOR)
        return [drawn.get("name"), fill, stroke, width]
    if kind == "lines":
        return [drawn.get("name"), stroke, width]
    icon = _kml_icon(drawn["icon"]) if drawn.get("icon") else None
    return [
        drawn.get("name"),
        rgba(drawn.get("icon_color"), 1.0, KML_COLOR),
        icon[0] if icon else "",
        icon[1] * drawn.get("icon_scale", 1.0) if icon else 0.0,
        drawn.get("icon_heading", 0.0),
        drawn.get("label", ""),
        rgba(drawn.get("label_color"), drawn.get("label_opacity", 1.0), KML_LABEL_COLOR),
        KML_LABEL_PX * drawn.get("label_scale", 1.0),
    ]


def _kml_symbol(kind: str):
    field = QgsProperty.fromField
    if kind == "points":
        dot = QgsSimpleMarkerSymbolLayer()
        dot.setShape(Qgis.MarkerShape.Circle)
        dot.setSize(KML_DOT_PX)
        dot.setSizeUnit(QgsUnitTypes.RenderPixels)
        dot.setStrokeColor(QColor("#ffffff"))
        dot.setStrokeWidth(1.5)
        dot.setStrokeWidthUnit(QgsUnitTypes.RenderPixels)
        dot.setDataDefinedProperty(QgsSymbolLayer.PropertyFillColor, field("color"))
        dot.setDataDefinedProperty(QgsSymbolLayer.PropertyLayerEnabled, QgsProperty.fromExpression("\"icon\" = ''"))
        icon = QgsRasterMarkerSymbolLayer("")
        icon.setSizeUnit(QgsUnitTypes.RenderPixels)
        icon.setDataDefinedProperty(QgsSymbolLayer.PropertyName, field("icon"))
        icon.setDataDefinedProperty(QgsSymbolLayer.PropertySize, field("icon_size"))
        icon.setDataDefinedProperty(QgsSymbolLayer.PropertyAngle, field("icon_angle"))
        icon.setDataDefinedProperty(QgsSymbolLayer.PropertyLayerEnabled, QgsProperty.fromExpression("\"icon\" <> ''"))
        symbol = QgsMarkerSymbol()
        symbol.changeSymbolLayer(0, dot)
        symbol.appendSymbolLayer(icon)
        return symbol
    if kind == "lines":
        line = QgsSimpleLineSymbolLayer()
        line.setWidthUnit(QgsUnitTypes.RenderPixels)
        # MapLibre's line defaults: butt caps, mitred joins.
        line.setPenCapStyle(Qt.PenCapStyle.FlatCap)
        line.setPenJoinStyle(Qt.PenJoinStyle.MiterJoin)
        line.setDataDefinedProperty(QgsSymbolLayer.PropertyStrokeColor, field("stroke"))
        line.setDataDefinedProperty(QgsSymbolLayer.PropertyStrokeWidth, field("stroke_width"))
        symbol = QgsLineSymbol()
        symbol.changeSymbolLayer(0, line)
        return symbol
    fill = QgsSimpleFillSymbolLayer()
    fill.setStrokeWidthUnit(QgsUnitTypes.RenderPixels)
    fill.setPenJoinStyle(Qt.PenJoinStyle.MiterJoin)
    fill.setDataDefinedProperty(QgsSymbolLayer.PropertyFillColor, field("fill"))
    fill.setDataDefinedProperty(QgsSymbolLayer.PropertyStrokeColor, field("stroke"))
    fill.setDataDefinedProperty(QgsSymbolLayer.PropertyStrokeWidth, field("stroke_width"))
    symbol = QgsFillSymbol()
    symbol.changeSymbolLayer(0, fill)
    return symbol


def _kml_labels(min_zoom: int) -> QgsPalLayerSettings:
    """The points' names: Noto Sans 12 px times the label scale, 1.2 of that under the
    point, on a 1.5 px white halo; from ``min_zoom`` on."""
    settings = QgsPalLayerSettings()
    settings.fieldName = "label"
    text_format = QgsTextFormat()
    text_format.setFont(QFont("Noto Sans"))
    text_format.setSize(KML_LABEL_PX)
    text_format.setSizeUnit(QgsUnitTypes.RenderPixels)
    text_format.setColor(QColor(KML_LABEL_COLOR))
    halo = QgsTextBufferSettings()
    halo.setEnabled(True)
    halo.setSize(1.5)
    halo.setSizeUnit(QgsUnitTypes.RenderPixels)
    halo.setColor(QColor(255, 255, 255, 230))
    text_format.setBuffer(halo)
    settings.setFormat(text_format)
    settings.placement = Qgis.LabelPlacement.OverPoint
    settings.quadOffset = Qgis.LabelQuadrantPosition.Below
    settings.offsetUnits = QgsUnitTypes.RenderPixels
    properties = settings.dataDefinedProperties()
    properties.setProperty(QgsPalLayerSettings.Size, QgsProperty.fromField("label_size"))
    properties.setProperty(QgsPalLayerSettings.Color, QgsProperty.fromField("label_color"))
    properties.setProperty(QgsPalLayerSettings.OffsetXY, QgsProperty.fromExpression("'0,' || (\"label_size\" * 0.2)"))
    settings.setDataDefinedProperties(properties)
    if min_zoom > 0:
        settings.scaleVisibility = True
        settings.minimumScale = ZOOM0_SCALE / 2**min_zoom
    return settings


def _kml_layer(kind: str, items: list, name: str, min_zoom: int) -> QgsVectorLayer:
    layer = QgsVectorLayer(f"{_KML_GEOMETRY[kind]}?crs=EPSG:4326", f"{name}: {kind}", "memory")
    fields = QgsFields()
    for field_name, field_type in _KML_FIELDS[kind]:
        fields.append(make_field(field_name, field_type))
    layer.dataProvider().addAttributes(fields)
    layer.updateFields()
    features = []
    for geometry, drawn in items:
        feature = QgsFeature(layer.fields())
        feature.setGeometry(geometry)
        feature.setAttributes(_kml_values(kind, drawn))
        features.append(feature)
    layer.dataProvider().addFeatures(features)
    layer.updateExtents()
    layer.setRenderer(QgsSingleSymbolRenderer(_kml_symbol(kind)))
    if kind == "points":
        layer.setLabeling(QgsVectorLayerSimpleLabeling(_kml_labels(min_zoom)))
        layer.setLabelsEnabled(True)
    layer.setCustomProperty("skipMemoryLayersCheck", 1)
    return layer


def _kml(source: dict, name: str, url: str) -> list[QgsVectorLayer]:
    """A KML layer's areas, lines and points, those it has, from the KML text itself or
    from its address."""
    try:
        data = url.encode("utf-8") if url.lstrip().startswith("<") else _download(url)
        drawn = kml.drawn_features(
            data or b"", bool(source.get("extractStyles")), source.get("showPointNames") is not False
        )
    except (OSError, ParseError) as error:
        log_warning(f"Map layer {name}: {error}")
        return []
    parts = {kind: [] for kind in _KML_GEOMETRY}
    for feature in drawn:
        for kind, geometry in _parts(feature["geometry"]):
            parts[kind].append((geometry, feature))
    min_zoom = kml.label_min_zoom(drawn)
    return [_kml_layer(kind, items, name, min_zoom) for kind, items in parts.items() if items]


def build(layer: dict) -> list[QgsMapLayer]:
    """The QGIS layers for a scenario reference layer, whose ``source`` is ORBAT Mapper's
    map layer: one, or a KML layer's areas, lines and points (drawn in that order); none
    when it cannot be read."""
    source = layer.get("source") or {}
    name = layer.get("name") or source.get("name") or "Map layer"
    kind, url = source.get("type"), _address(source.get("url") or "")
    if not url:
        return []
    if kind == "KMLLayer":
        built = _kml(source, name, url)
    elif kind == "XYZLayer":
        built = [_tiles(url, name)]
    elif kind == "TileJSONLayer":
        try:
            tilejson = basemap.fetch_json(url)
        except (OSError, ValueError) as error:
            log_warning(f"Map layer {name}: {error}")
            return []
        built = [_tiles(tilejson["tiles"][0], name)] if tilejson.get("tiles") else []
    elif kind == "ImageLayer":
        built = [_image(source, name, url)]
    else:
        return []
    built = [drawn for drawn in built if drawn is not None and drawn.isValid()]
    attribution = source.get("attributions") or layer.get("attributions")
    for drawn in built:
        drawn.setOpacity(opacity(layer))
        if attribution:
            drawn.serverProperties().setAttribution(attribution)
    return built
