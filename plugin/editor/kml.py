"""KML read as ORBAT Mapper reads a KML map layer (src/geo/kml): @tmcw/togeojson's
placemarks and ground overlays with their shared and inline styles, then the fields the
web app draws them by. Pure Python, no QGIS: geometries are GeoJSON dicts.
"""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET  # nosec B405 - expat: no external entities, expansion capped

_NUMBER = re.compile(r"\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)")
_HEX = re.compile(r"[0-9a-fA-F]+")
#: getKmlLabelMinZoom: more names than these start them at a closer zoom.
LABEL_MIN_ZOOMS = ((5000, 12), (2000, 10), (500, 8))
_SCHEMA_TYPES = {"int": float, "uint": float, "short": float, "ushort": float, "float": float, "double": float}


def _name(element) -> str:
    """An element's name without its namespace, so gx:Track is Track."""
    return element.tag.rsplit("}", 1)[-1] if isinstance(element.tag, str) else ""


def _all(element, name: str) -> list:
    """getElementsByTagName: the elements called ``name`` inside ``element``."""
    return [child for child in element.iter() if child is not element and _name(child) == name]


def _first(element, name: str):
    if element is None:
        return None
    return next((child for child in element.iter() if child is not element and _name(child) == name), None)


def _text(element) -> str:
    return "".join(element.itertext()) if element is not None else ""


def _float(text: str) -> float | None:
    """parseFloat: the number the text starts with."""
    match = _NUMBER.match(text)
    return float(match.group(1)) if match else None


def _put(properties: dict, key: str, value) -> None:
    if value is not None:
        properties[key] = value


def _color(value: str, prefix: str) -> dict:
    """fixColor: KML's aabbggrr, or #rrggbb and #rgb, as the colour and opacity of ``prefix``."""
    key = prefix if prefix in ("stroke", "fill") else f"{prefix}-color"
    value = value.strip().removeprefix("#")
    if not _HEX.fullmatch(value):
        return {}
    if len(value) in (3, 6):
        return {key: f"#{value}"}
    if len(value) == 8:
        return {f"{prefix}-opacity": int(value[:2], 16) / 255, key: f"#{value[6:8]}{value[4:6]}{value[2:4]}"}
    return {}


def _style(element) -> dict:
    """extractStyle: the first PolyStyle, LineStyle, LabelStyle and IconStyle inside
    ``element``, a later one's fields winning."""
    properties: dict = {}
    poly = _first(element, "PolyStyle")
    if poly is not None:
        properties.update(_color(_text(_first(poly, "color")), "fill"))
        if _text(_first(poly, "fill")) == "0":
            properties["fill-opacity"] = 0
        if _text(_first(poly, "outline")) == "0":
            properties["stroke-opacity"] = 0
    line = _first(element, "LineStyle")
    if line is not None:
        properties.update(_color(_text(_first(line, "color")), "stroke"))
        _put(properties, "stroke-width", _float(_text(_first(line, "width"))))
    label = _first(element, "LabelStyle")
    if label is not None:
        properties.update(_color(_text(_first(label, "color")), "label"))
        _put(properties, "label-scale", _float(_text(_first(label, "scale"))))
    icon = _first(element, "IconStyle")
    if icon is not None:
        properties.update(_color(_text(_first(icon, "color")), "icon"))
        _put(properties, "icon-scale", _float(_text(_first(icon, "scale"))))
        _put(properties, "icon-heading", _float(_text(_first(icon, "heading"))))
        href = _text(_first(_first(icon, "Icon"), "href"))
        if href:
            properties["icon"] = href
    return properties


def _position(text: str) -> list[float]:
    """coord1: one position, its first three numbers."""
    numbers = [_float(part) for part in re.sub(r"\s", "", text).split(",")]
    return [number for number in numbers if number is not None][:3]


def _positions(text: str) -> list[list[float]]:
    return [position for position in map(_position, text.strip().split()) if len(position) >= 2]


def _closed(ring: list) -> list:
    return ring + [ring[0]] if ring and ring[0] != ring[-1] else ring


def _geometries(element) -> list[dict]:
    """getGeometry: the geometries among ``element``'s children, a MultiGeometry's too."""
    found = []
    for child in element:
        kind = _name(child)
        if kind in ("MultiGeometry", "MultiTrack"):
            found += _geometries(child)
        elif kind == "Point":
            position = _position(_text(_first(child, "coordinates")))
            if len(position) >= 2:
                found.append({"type": "Point", "coordinates": position})
        elif kind in ("LinearRing", "LineString"):
            positions = _positions(_text(_first(child, "coordinates")))
            if len(positions) >= 2:
                found.append({"type": "LineString", "coordinates": positions})
        elif kind == "Polygon":
            rings = [_closed(_positions(_text(_first(ring, "coordinates")))) for ring in _all(child, "LinearRing")]
            rings = [ring for ring in rings if len(ring) >= 4]
            if rings:
                found.append({"type": "Polygon", "coordinates": rings})
        elif kind == "Track":
            track = [[_float(part) for part in _text(coord).split()] for coord in _all(child, "coord")]
            track = [[number for number in position if number is not None] for position in track]
            if len(track) > 2:
                found.append({"type": "LineString", "coordinates": track})
            elif track:
                found.append({"type": "Point", "coordinates": track[0]})
    return found


def _style_map(root) -> dict:
    """buildStyleMap: every Style by its id, and every StyleMap as its first style."""
    styles = {}
    for style in root.iter():
        if _name(style) == "Style":
            styles[_style_id(style.get("id") or "")] = _style(style)
    for style_map in root.iter():
        if _name(style_map) == "StyleMap":
            url = _text(_first(style_map, "styleUrl"))
            if url and _style_id(url) in styles:
                styles[_style_id(style_map.get("id") or "")] = styles[_style_id(url)]
    return styles


def _style_id(value: str) -> str:
    return value if value.startswith("#") else f"#{value}"


def _schema(root) -> dict:
    return {
        field.get("name") or "": _SCHEMA_TYPES.get(field.get("type") or "", str)
        for field in root.iter()
        if _name(field) == "SimpleField"
    }


def _properties(element, styles: dict, schema: dict) -> dict:
    """A placemark's or overlay's fields, cascaded style, inline style and extended data."""
    properties = {}
    for key in ("name", "address", "visibility", "open", "phoneNumber", "description"):
        value = _text(_first(element, key))
        if value:
            properties[key] = value
    url = _text(_first(element, "styleUrl"))
    if url:
        properties["styleUrl"] = _style_id(url)
        properties.update(styles.get(_style_id(url), {}))
    properties.update(_style(element))
    extended = _first(element, "ExtendedData")
    if extended is not None:
        for data in _all(extended, "Data"):
            properties[data.get("name") or ""] = _text(_first(data, "value"))
        for data in _all(extended, "SimpleData"):
            name = data.get("name") or ""
            convert = schema.get(name, str)
            properties[name] = convert(_text(data)) if convert is str else _float(_text(data))
    if "visibility" in properties:
        properties["visibility"] = properties["visibility"] != "0"
    return properties


def _overlay_geometry(element) -> dict | None:
    """getGroundOverlayBox: a gx:LatLonQuad, or a LatLonBox turned by its rotation."""
    if _first(element, "LatLonQuad") is not None:
        return {"type": "Polygon", "coordinates": [_closed(_positions(_text(_first(element, "coordinates"))))]}
    box = _first(element, "LatLonBox")
    sides = [_float(_text(_first(box, side))) for side in ("north", "west", "east", "south")] if box else []
    if len(sides) != 4 or None in sides:
        return None
    north, west, east, south = sides
    ring = [[west, north], [east, north], [east, south], [west, south], [west, north]]
    rotation = _float(_text(_first(box, "rotation")))
    if rotation is not None:
        x, y = (west + east) / 2, (south + north) / 2
        turned = []
        for lon, lat in ring:
            angle = math.atan2(lat - y, lon - x) + math.radians(rotation)
            distance = math.hypot(lat - y, lon - x)
            turned.append([x + math.cos(angle) * distance, y + math.sin(angle) * distance])
        ring = turned
    return {"type": "Polygon", "coordinates": [ring]}


def parse_kml(data: bytes) -> list[dict]:
    """togeojson's kml() with skipNullGeometry: the placemarks, then the ground overlays,
    each ``{"type": "Feature", "geometry", "properties"}`` and an ``id`` when it has one."""
    root = ET.fromstring(data)  # nosec B314
    styles, schema = _style_map(root), _schema(root)
    features = []
    for element in root.iter():
        kind = _name(element)
        if kind == "Placemark":
            geometries = _geometries(element)
            if not geometries:
                continue
            geometry = (
                geometries[0] if len(geometries) == 1 else {"type": "GeometryCollection", "geometries": geometries}
            )
            feature = {"type": "Feature", "geometry": geometry, "properties": _properties(element, styles, schema)}
        elif kind == "GroundOverlay":
            geometry = _overlay_geometry(element)
            if geometry is None:
                continue
            properties = {"@geometry-type": "groundoverlay", **_properties(element, styles, schema)}
            href = _text(_first(_first(element, "Icon"), "href"))
            if href:
                properties["icon"] = href
            feature = {"type": "Feature", "geometry": geometry, "properties": properties}
        else:
            continue
        if element.get("id"):
            feature["id"] = element.get("id")
        features.append(feature)
    # togeojson yields every placemark before any ground overlay.
    return sorted(features, key=lambda feature: "@geometry-type" in feature["properties"])


def _is_point(geometry: dict) -> bool:
    if geometry["type"] in ("Point", "MultiPoint"):
        return True
    return geometry["type"] == "GeometryCollection" and any(map(_is_point, geometry["geometries"]))


def _css(value) -> str | None:
    return value if isinstance(value, str) and value else None


def _finite(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) and math.isfinite(value) else None


def _opacity(value) -> float | None:
    number = _finite(value)
    return None if number is None else max(0.0, min(1.0, number))


def drawn_features(data: bytes, extract_styles: bool, show_point_names: bool) -> list[dict]:
    """loadKmlLayerData: each feature's ``geometry`` with the fields the web app draws it
    by, its __kml* properties without the prefix and only when set: ``name``, ``label``
    (a point's name when names are shown), and with ``extract_styles`` ``icon``,
    ``icon_color``, ``icon_scale``, ``icon_heading``, ``stroke_color``,
    ``stroke_opacity``, ``stroke_width``, ``fill_color``, ``fill_opacity``,
    ``label_color``, ``label_opacity`` and ``label_scale``."""
    drawn = []
    for feature in parse_kml(data):
        properties = feature["properties"]
        name = (
            properties.get("name") if isinstance(properties.get("name"), str) and properties["name"].strip() else None
        )
        fields = {"name": name, "label": name if show_point_names and _is_point(feature["geometry"]) else None}
        if extract_styles:
            href = properties.get("icon")
            fields.update(
                icon=href.strip() if isinstance(href, str) and href.strip() else None,
                icon_color=_css(properties.get("icon-color")),
                icon_scale=_finite(properties.get("icon-scale")),
                icon_heading=_finite(properties.get("icon-heading")),
                stroke_color=_css(properties.get("stroke")),
                stroke_opacity=_opacity(properties.get("stroke-opacity")),
                stroke_width=_finite(properties.get("stroke-width")),
                fill_color=_css(properties.get("fill")),
                fill_opacity=_opacity(properties.get("fill-opacity")),
                label_color=_css(properties.get("label-color")),
                label_opacity=_opacity(properties.get("label-opacity")),
                label_scale=_finite(properties.get("label-scale")),
            )
        drawn.append(
            {"geometry": feature["geometry"], **{key: value for key, value in fields.items() if value is not None}}
        )
    return drawn


def label_min_zoom(drawn: list[dict]) -> int:
    """getKmlLabelMinZoom: the zoom a layer's names start at."""
    count = sum(1 for feature in drawn if feature.get("label"))
    return next((zoom for threshold, zoom in LABEL_MIN_ZOOMS if count > threshold), 0)
