"""The web app's MapLibre base maps in QGIS.

ORBAT Mapper's map offers the base maps of its ``public/config/maplibreConfig.json``: five
OpenFreeMap styles and VersaTiles Eclipse drawn from vector tiles, and six raster tile
services. QGIS reads the same styles with two adjustments. A style's tile URL can carry a
build date, so it comes from the source's TileJSON at load time. And QGIS evaluates the
style's ``["geometry-type"]`` filters to nothing, which hides the sea; they only restate
what a MapLibre fill or line layer draws anyway, so they are dropped before conversion. A
style's raster layers (Liberty's shaded relief) are left out.

Which base map shows is the user's choice, kept between sessions as the web app keeps its
``maplibreBaseLayerName``; the scenario's ``baseMapId`` does not change it there either.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from qgis.core import (
    QgsBlockingNetworkRequest,
    QgsMapBoxGlStyleConversionContext,
    QgsMapBoxGlStyleConverter,
    QgsMapLayer,
    QgsRasterLayer,
    QgsSettings,
    QgsVectorTileLayer,
)
from qgis.PyQt.QtCore import QUrl
from qgis.PyQt.QtNetwork import QNetworkRequest

from plugin.utils.debug_logger import log_warning

try:
    from qgis.core import QgsVectorTileUtils
except ImportError:  # QGIS 3.34 has no Python binding: the style converts without its icons
    QgsVectorTileUtils = None


@dataclass(frozen=True)
class BaseMap:
    title: str
    #: A MapLibre style drawn from vector tiles, or else an XYZ raster tile URL.
    style_url: str = ""
    tiles: str = ""
    max_zoom: int = 19
    attribution: str = ""


OPENFREEMAP = "OpenFreeMap © OpenMapTiles Data from OpenStreetMap"
OSM = "© OpenStreetMap contributors"
ESRI = "https://server.arcgisonline.com/ArcGIS/rest/services"
#: maplibreConfig.json's base maps, in its order, with their attributions as plain text.
BASE_MAPS = {
    "openFreeMapPositron": BaseMap(
        "OpenFreeMap Positron", style_url="https://tiles.openfreemap.org/styles/positron", attribution=OPENFREEMAP
    ),
    "openFreeMapLiberty": BaseMap(
        "OpenFreeMap Liberty", style_url="https://tiles.openfreemap.org/styles/liberty", attribution=OPENFREEMAP
    ),
    "openFreeMapBright": BaseMap(
        "OpenFreeMap Bright", style_url="https://tiles.openfreemap.org/styles/bright", attribution=OPENFREEMAP
    ),
    "openFreeMapDark": BaseMap(
        "OpenFreeMap Dark", style_url="https://tiles.openfreemap.org/styles/dark", attribution=OPENFREEMAP
    ),
    "openFreeMapFiord": BaseMap(
        "OpenFreeMap Fiord", style_url="https://tiles.openfreemap.org/styles/fiord", attribution=OPENFREEMAP
    ),
    "versaTilesEclipse": BaseMap(
        "VersaTiles Eclipse (dark)",
        style_url="https://tiles.versatiles.org/assets/styles/eclipse/style.json",
        attribution=OSM,
    ),
    "osm": BaseMap("OSM", tiles="https://tile.openstreetmap.org/{z}/{x}/{y}.png", attribution=OSM),
    "osm-de": BaseMap("OSM (DE)", tiles="https://tile.openstreetmap.de/{z}/{x}/{y}.png", attribution=OSM),
    "grayBasemap": BaseMap(
        "Gray Basemap",
        tiles=f"{ESRI}/Canvas/World_Light_Gray_Base/MapServer/tile/{{z}}/{{y}}/{{x}}",
        attribution="Tiles © ArcGIS",
    ),
    "openTopoMap": BaseMap(
        "Open topo map",
        tiles="https://a.tile.opentopomap.org/{z}/{x}/{y}.png",
        max_zoom=14,
        attribution="Map data: © OpenStreetMap contributors, SRTM | Map style: © OpenTopoMap (CC-BY-SA)",
    ),
    "esriWorldImagery": BaseMap(
        "ESRI World imagery",
        tiles=f"{ESRI}/World_Imagery/MapServer/tile/{{z}}/{{y}}/{{x}}",
        attribution="Tiles © Esri, Source: Esri, i-cubed, USDA, USGS, AEX, GeoEye, Getmapping, Aerogrid, IGN, IGP,"
        " UPR-EGP, and the GIS User Community",
    ),
    "kartverketTopo4": BaseMap(
        "Topographic Map Norway",
        tiles="https://cache.kartverket.no/v1/wmts/1.0.0/topo/default/webmercator/{z}/{y}/{x}.png",
        attribution="Kartverket",
    ),
}
DEFAULT_BASE_MAP = "openFreeMapPositron"
NO_BASE_MAP = "None"
#: What the map's "Map base layer" menu and the Settings tab's "Default base map" offer.
CHOICES = (
    *((base_map_id, base_map.title) for base_map_id, base_map in BASE_MAPS.items()),
    (NO_BASE_MAP, "No base map"),
)
SETTINGS_KEY = "spatial_orbatter/map/baseMap"


def remembered_base_map() -> str:
    """The base map picked last, Positron at first."""
    base_map_id = QgsSettings().value(SETTINGS_KEY, DEFAULT_BASE_MAP, type=str)
    return base_map_id if base_map_id in BASE_MAPS or base_map_id == NO_BASE_MAP else DEFAULT_BASE_MAP


def remember_base_map(base_map_id: str) -> None:
    QgsSettings().setValue(SETTINGS_KEY, base_map_id)


def fetch_bytes(url: str) -> bytes:
    request = QgsBlockingNetworkRequest()
    if request.get(QNetworkRequest(QUrl(url))) != QgsBlockingNetworkRequest.NoError:
        raise OSError(f"{url}: {request.errorMessage()}")
    return bytes(request.reply().content())


def fetch_json(url: str) -> dict:
    return json.loads(fetch_bytes(url).decode("utf-8"))


def _without_geometry_type(expression):
    """The filter minus its ``["match", ["geometry-type"], ...]`` clauses, or None when
    nothing else is left."""
    if isinstance(expression, list) and len(expression) > 1 and expression[:2] == ["match", ["geometry-type"]]:
        return None
    if isinstance(expression, list) and expression and expression[0] == "all":
        kept = [clause for clause in map(_without_geometry_type, expression[1:]) if clause is not None]
        if not kept:
            return None
        return kept[0] if len(kept) == 1 else ["all", *kept]
    return expression


def base_map_layer(base_map_id: str) -> QgsMapLayer | None:
    """The base map as a layer, or None for "No base map" and when its service cannot be
    reached."""
    base_map = BASE_MAPS.get(base_map_id)
    if base_map is None:
        return None
    if base_map.style_url:
        layer = _style_layer(base_map)
    else:
        uri = f"type=xyz&url={base_map.tiles}&zmin=0&zmax={base_map.max_zoom}"
        layer = QgsRasterLayer(uri, base_map.title, "wms")
    if layer is None or not layer.isValid():
        log_warning(f"No base map: {base_map.title} did not load")
        return None
    properties = layer.serverProperties()
    if hasattr(properties, "setAttribution"):
        properties.setAttribution(base_map.attribution)
    else:  # QGIS 3.34 keeps it on the layer
        layer.setAttribution(base_map.attribution)
    return layer


def _style_layer(base_map: BaseMap) -> QgsVectorTileLayer | None:
    try:
        style = fetch_json(base_map.style_url)
        source = next(source for source in style.get("sources", {}).values() if source.get("type") == "vector")
        tilejson = fetch_json(source["url"]) if "url" in source else source
    except (OSError, ValueError, StopIteration) as error:
        log_warning(f"No base map: {base_map.title}: {error}")
        return None
    for style_layer in style.get("layers", []):
        if "filter" in style_layer:
            kept = _without_geometry_type(style_layer["filter"])
            if kept is None:
                del style_layer["filter"]
            else:
                style_layer["filter"] = kept
    context = QgsMapBoxGlStyleConversionContext()
    if QgsVectorTileUtils is not None:
        QgsVectorTileUtils.loadSprites(style, context, base_map.style_url)
    converter = QgsMapBoxGlStyleConverter()
    if converter.convert(style, context) != QgsMapBoxGlStyleConverter.Success:
        log_warning(f"No base map: the {base_map.title} style did not convert: {converter.errorMessage()}")
        return None
    uri = f"type=xyz&url={tilejson['tiles'][0]}&zmax={tilejson.get('maxzoom', 14)}"
    layer = QgsVectorTileLayer(uri, base_map.title)
    if layer.isValid():
        layer.setRenderer(converter.renderer())
        layer.setLabeling(converter.labeling())
    return layer
