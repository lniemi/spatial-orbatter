"""GPX read as the web app reads it to import: togeojson's gpx (7.1.2) turns tracks, routes
and waypoints into GeoJSON, then convertGpxToGeoJSON (src/importexport/gpx.ts) gives each
track and route the times of all its points. Pure Python, no QGIS. minidom finds elements
by their tag name as written, prefix and all, as a browser's getElementsByTagName does.
"""

from __future__ import annotations

import re
from typing import Any
from xml.dom import Node, minidom  # nosec B408 - expat: no external entities, expansion capped
from xml.parsers.expat import ExpatError

GPXX_URI = "http://www.garmin.com/xmlschemas/GpxExtensions/v3"
_FLOAT = re.compile(r"\s*([+-]?(?:Infinity|(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?))")


def _parse_float(text: str) -> float | None:
    """Number.parseFloat: the number the text starts with, or None for NaN."""
    match = _FLOAT.match(text)
    return float(match.group(1).replace("Infinity", "inf")) if match else None


def _text(node: Any) -> str:
    """nodeVal: the text in the node and all it holds."""
    if node is None:
        return ""
    if node.nodeType in (Node.TEXT_NODE, Node.CDATA_SECTION_NODE):
        return node.data
    return "".join(_text(child) for child in node.childNodes if child.nodeType != Node.COMMENT_NODE)


def _first(node: Any, name: str) -> Any:
    found = node.getElementsByTagName(name)
    return found[0] if found else None


def _multi(node: Any, names: tuple[str, ...]) -> dict:
    """getMulti: the named children's text, those that have any."""
    return {name: value for name in names if (value := _text(_first(node, name)))}


def _extensions(node: Any) -> list:
    """getExtensions: (name, value) of an extensions element's children, heart rate
    under one name and Garmin's TrackPointExtension opened up."""
    if node is None:
        return []
    values = []
    for child in node.childNodes:
        if child.nodeType != Node.ELEMENT_NODE:
            continue
        name = "heart" if child.nodeName in ("heart", "gpxtpx:hr", "hr") else child.nodeName
        if name == "gpxtpx:TrackPointExtension":
            values += _extensions(child)
        else:
            text = _text(child)
            number = _parse_float(text)
            values.append((name, text if number is None else number))
    return values


def _coord_pair(node: Any) -> dict | None:
    """coordPair: longitude, latitude and elevation, the time, and the extensions."""
    lon, lat = _parse_float(node.getAttribute("lon")), _parse_float(node.getAttribute("lat"))
    if lon is None or lat is None:
        return None
    coordinates = [lon, lat]
    elevation = _parse_float(_text(_first(node, "ele")))
    if elevation is not None:
        coordinates.append(elevation)
    time = _first(node, "time")
    return {
        "coordinates": coordinates,
        "time": _text(time) if time is not None else None,
        "extended": _extensions(_first(node, "extensions")),
    }


def _line_style(node: Any) -> dict:
    """getLineStyle: a Garmin line extension's colour, opacity and width (millimetres at
    96 pixels to the inch)."""
    line = _first(node, "line") if node is not None else None
    if line is None:
        return {}
    style = {}
    if color := _text(_first(line, "color")):
        style["stroke"] = f"#{color}"
    if opacity := _parse_float(_text(_first(line, "opacity"))):
        style["stroke-opacity"] = opacity
    if width := _parse_float(_text(_first(line, "width"))):
        style["stroke-width"] = width * 96 / 25.4
    return style


def _properties(namespaces: list, node: Any) -> dict:
    """extractProperties: the usual children, every element in a declared namespace, and
    the links."""
    properties = _multi(node, ("name", "cmt", "desc", "type", "time", "keywords"))
    for _prefix, uri in namespaces:
        for child in node.getElementsByTagNameNS(uri, "*"):
            properties[child.tagName.replace(":", "_", 1)] = _text(child).strip()
    links = node.getElementsByTagName("link")
    if links:
        properties["links"] = [
            {"href": link.getAttribute("href") if link.hasAttribute("href") else None, **_multi(link, ("text", "type"))}
            for link in links
        ]
    return properties


def _points(node: Any, point_name: str) -> dict | None:
    """getPoints: a segment's or route's line, its points' times and extension values."""
    points = node.getElementsByTagName(point_name)
    line, times, extended = [], [], {}
    for index, point in enumerate(points):
        pair = _coord_pair(point)
        if pair is None:
            continue
        line.append(pair["coordinates"])
        if pair["time"]:
            times.append(pair["time"])
        for name, value in pair["extended"]:
            plural = name if name == "heart" else name.replace("gpxtpx:", "", 1) + "s"
            extended.setdefault(plural, [None] * len(points))[index] = value
    if len(line) < 2:
        return None
    return {"line": line, "times": times, "extended": extended}


def _route(namespaces: list, node: Any) -> dict | None:
    line = _points(node, "rtept")
    if line is None:
        return None
    return {
        "type": "Feature",
        "properties": {"_gpxType": "rte", **_properties(namespaces, node), **_line_style(_first(node, "extensions"))},
        "geometry": {"type": "LineString", "coordinates": line["line"]},
    }


def _track(namespaces: list, node: Any) -> dict | None:
    lines = [line for segment in node.getElementsByTagName("trkseg") if (line := _points(segment, "trkpt"))]
    if not lines:
        return None
    multi = len(lines) > 1
    times = [line["times"] for line in lines if line["times"]]
    properties = {"_gpxType": "trk", **_properties(namespaces, node), **_line_style(_first(node, "extensions"))}
    if times:
        properties["coordinateProperties"] = {"times": times if multi else times[0]}
    for index, line in enumerate(lines):
        extra = properties.setdefault("coordinateProperties", {})
        for name, values in line["extended"].items():
            if multi:
                extra.setdefault(name, [[None] * len(each["line"]) for each in lines])[index] = values
            else:
                extra[name] = values
    geometry = (
        {"type": "MultiLineString", "coordinates": [line["line"] for line in lines]}
        if multi
        else {"type": "LineString", "coordinates": lines[0]["line"]}
    )
    return {"type": "Feature", "properties": properties, "geometry": geometry}


def _waypoint(namespaces: list, node: Any) -> dict | None:
    pair = _coord_pair(node)
    if pair is None:
        return None
    properties = {**_properties(namespaces, node), **_multi(node, ("sym",))}
    return {
        "type": "Feature",
        "properties": properties,
        "geometry": {"type": "Point", "coordinates": pair["coordinates"]},
    }


def _point_times(element: Any, point_name: str) -> list:
    """getChildPointTimes: each point's time, or None."""
    return [_text(_first(point, "time")).strip() or None for point in element.getElementsByTagName(point_name)]


def _has_time(times: Any) -> bool:
    if isinstance(times, list):
        return any(_has_time(time) for time in times)
    return isinstance(times, str) and bool(times)


def convert(text: str) -> dict:
    """convertGpxToGeoJSON: the tracks, routes and waypoints as a FeatureCollection, each
    track and route with the time of every point it has (None where a point has none)."""
    try:
        # Expat fetches no external entities and caps expansion; the plugin reads KML and
        # MilX with ElementTree on the same terms (S314 is ignored project-wide).
        document = minidom.parseString(text.encode("utf-8"))  # noqa: S318  # nosec B318
    except ExpatError as error:
        raise ValueError("Could not parse GPX XML") from error
    gpx = _first(document, "gpx")
    namespaces = [("gpxx", GPXX_URI)]
    if gpx is not None:
        for name, value in gpx.attributes.items():
            if name.startswith("xmlns:") and value != GPXX_URI:
                namespaces.append((name, value))
    features = [feature for track in document.getElementsByTagName("trk") if (feature := _track(namespaces, track))]
    features += [feature for route in document.getElementsByTagName("rte") if (feature := _route(namespaces, route))]
    features += [
        point for waypoint in document.getElementsByTagName("wpt") if (point := _waypoint(namespaces, waypoint))
    ]
    if not features:
        raise ValueError("GPX did not contain any importable features")
    # Positional matching is only safe when there is one feature per element.
    for kind, element_name, point_name in (("trk", "trk", "trkpt"), ("rte", "rte", "rtept")):
        lines = [
            feature
            for feature in features
            if feature["properties"].get("_gpxType") == kind
            and feature["geometry"]["type"] in ("LineString", "MultiLineString")
        ]
        elements = document.getElementsByTagName(element_name)
        if not lines or len(lines) != len(elements):
            continue
        for feature, element in zip(lines, elements):
            if kind == "trk":
                segments = [_point_times(segment, point_name) for segment in element.getElementsByTagName("trkseg")]
                times = (
                    segments
                    if feature["geometry"]["type"] == "MultiLineString"
                    else (segments[0] if segments else None)
                )
            else:
                times = _point_times(element, point_name)
            if _has_time(times):
                coordinate_properties = feature["properties"].get("coordinateProperties")
                if not isinstance(coordinate_properties, dict):
                    coordinate_properties = feature["properties"]["coordinateProperties"] = {}
                coordinate_properties["times"] = times
    return {"type": "FeatureCollection", "features": features}
