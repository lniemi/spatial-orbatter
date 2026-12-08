"""The selected units' tracks on the map, as ORBAT Mapper's "Show unit track" draws them.

A track runs from the unit's initial location through every timed position, its via points
included. A position that takes the unit off the map, or one that does not interpolate,
breaks the track, and the second is not drawn at all (``splitLocationStateIntoParts``).
Legs longer than 100 km follow great circles. Waypoints are orange ringed in green, via
points green, and the line is red at 65 %. As in ORBAT Mapper only selected units that are
on the map now show a track. Waypoints are numbered along it, and "Show timestamps" labels
them with their times in ORBAT Mapper's map format. "Show unit track" and "Show timestamps"
are kept in QGIS settings.

Not here yet: editing tracks on the map.
"""

from __future__ import annotations

import json
import math
from typing import TYPE_CHECKING, Callable

from qgis.core import (
    Qgis,
    QgsFeature,
    QgsFeatureRequest,
    QgsField,
    QgsFields,
    QgsGeometry,
    QgsLineSymbol,
    QgsMarkerSymbol,
    QgsPalLayerSettings,
    QgsPointXY,
    QgsProperty,
    QgsSettings,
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
from qgis.PyQt.QtGui import QColor, QFont

from plugin.scenario.track_points import DEFAULT_SPEED_KMH, EARTH_RADIUS_M, SPEED_IN_MPS, distance_m, unit_speed_mps
from plugin.utils.fields import make_field

if TYPE_CHECKING:
    from plugin.scenario.codec import ScenarioState

#: Line and point layers; the points draw over the line.
KINDS = ("points", "lines")
_LAYER_TYPES = {"points": "Point", "lines": "MultiLineString"}
_LAYER_NAMES = {"points": "Unit track: points", "lines": "Unit track"}

TRACK_COLOR = QColor(255, 0, 0, 166)
#: (fill, stroke, diameter px, stroke width px, drawing order)
WAYPOINT_STYLE = ("255,165,0,255", "0,128,0,255", 10.0, 3.0, 1)
VIA_STYLE = ("101,213,57,186", "0,128,0,255", 8.0, 1.0, 0)
SELECTED_WAYPOINT_STYLE = ("255,0,0,255", "255,255,0,255", 10.0, 3.0, 2)
#: Legs longer than this follow a great circle, at one point per ARC_STEP_M, at most 50.
ARC_THRESHOLD_M = 100000
ARC_STEP_M = 200000
ARC_MAX_POINTS = 50
#: What times a new waypoint when a unit has no speed (unitTrackConversions.ts).

_POINT_FIELDS = (
    ("unit", QVariant.String),
    ("kind", QVariant.String),
    ("fill", QVariant.String),
    ("stroke", QVariant.String),
    ("size", QVariant.Double),
    ("stroke_width", QVariant.Double),
    ("zorder", QVariant.Int),
    ("label", QVariant.String),
)
SETTINGS_GROUP = "spatial_orbatter/map/"


def show_unit_track() -> bool:
    """ORBAT Mapper's "Show unit track", on until switched off."""
    return QgsSettings().value(SETTINGS_GROUP + "showUnitTrack", True, type=bool)


def set_show_unit_track(on: bool) -> None:
    QgsSettings().setValue(SETTINGS_GROUP + "showUnitTrack", on)


def show_waypoint_timestamps() -> bool:
    """ORBAT Mapper's "Show timestamps", off until switched on."""
    return QgsSettings().value(SETTINGS_GROUP + "showWaypointTimestamps", False, type=bool)


def set_show_waypoint_timestamps(on: bool) -> None:
    QgsSettings().setValue(SETTINGS_GROUP + "showWaypointTimestamps", on)


def _waypoint_labels() -> QgsPalLayerSettings:
    """ORBAT Mapper's waypoint labels: Noto Sans Italic 12 px, #aa3300 on a white 2 px halo,
    one em to the right of and above the waypoint."""
    settings = QgsPalLayerSettings()
    settings.fieldName = "label"
    text_format = QgsTextFormat()
    label_font = QFont("Noto Sans")
    label_font.setItalic(True)
    text_format.setFont(label_font)
    text_format.setSize(12)
    text_format.setSizeUnit(QgsUnitTypes.RenderPixels)
    text_format.setColor(QColor("#aa3300"))
    halo = QgsTextBufferSettings()
    halo.setEnabled(True)
    halo.setSize(2)
    halo.setSizeUnit(QgsUnitTypes.RenderPixels)
    halo.setColor(QColor("white"))
    text_format.setBuffer(halo)
    settings.setFormat(text_format)
    settings.placement = Qgis.LabelPlacement.OverPoint
    settings.quadOffset = Qgis.LabelQuadrantPosition.Right
    settings.offsetUnits = QgsUnitTypes.RenderPixels
    settings.xOffset = 12
    settings.yOffset = -12
    return settings


def create_layer(kind: str) -> QgsVectorLayer:
    layer = QgsVectorLayer(f"{_LAYER_TYPES[kind]}?crs=EPSG:4326", _LAYER_NAMES[kind], "memory")
    fields = QgsFields()
    for name, field_type in _POINT_FIELDS if kind == "points" else (("unit", QVariant.String),):
        fields.append(make_field(name, field_type))
    layer.dataProvider().addAttributes(fields)
    layer.updateFields()
    if kind == "points":
        marker = QgsSimpleMarkerSymbolLayer()
        marker.setSizeUnit(QgsUnitTypes.RenderPixels)
        marker.setStrokeWidthUnit(QgsUnitTypes.RenderPixels)
        for key, field in (
            (QgsSymbolLayer.PropertyFillColor, "fill"),
            (QgsSymbolLayer.PropertyStrokeColor, "stroke"),
            (QgsSymbolLayer.PropertySize, "size"),
            (QgsSymbolLayer.PropertyStrokeWidth, "stroke_width"),
        ):
            marker.setDataDefinedProperty(key, QgsProperty.fromField(field))
        symbol = QgsMarkerSymbol()
        symbol.changeSymbolLayer(0, marker)
        renderer = QgsSingleSymbolRenderer(symbol)
        renderer.setOrderBy(QgsFeatureRequest.OrderBy([QgsFeatureRequest.OrderByClause("zorder", True)]))
        renderer.setOrderByEnabled(True)
        # Enabled while "Show timestamps" is on.
        layer.setLabeling(QgsVectorLayerSimpleLabeling(_waypoint_labels()))
    else:
        line = QgsSimpleLineSymbolLayer(TRACK_COLOR, 2)
        line.setWidthUnit(QgsUnitTypes.RenderPixels)
        line.setPenCapStyle(Qt.PenCapStyle.RoundCap)
        line.setPenJoinStyle(Qt.PenJoinStyle.RoundJoin)
        symbol = QgsLineSymbol()
        symbol.changeSymbolLayer(0, line)
        renderer = QgsSingleSymbolRenderer(symbol)
    layer.setRenderer(renderer)
    return layer


def _great_circle(a, b, points: int) -> list[tuple[float, float]]:
    """arc.js's interpolation along the great circle from ``a`` to ``b``, ends included."""
    if points <= 2:
        return [(a[0], a[1]), (b[0], b[1])]
    x1, y1, x2, y2 = (math.radians(value) for value in (a[0], a[1], b[0], b[1]))
    g = 2 * math.asin(
        math.sqrt(math.sin((y1 - y2) / 2) ** 2 + math.cos(y1) * math.cos(y2) * math.sin((x1 - x2) / 2) ** 2)
    )
    coords = []
    for index in range(points):
        f = index / (points - 1)
        first, second = math.sin((1 - f) * g) / math.sin(g), math.sin(f * g) / math.sin(g)
        x = first * math.cos(y1) * math.cos(x1) + second * math.cos(y2) * math.cos(x2)
        y = first * math.cos(y1) * math.sin(x1) + second * math.cos(y2) * math.sin(x2)
        z = first * math.sin(y1) + second * math.sin(y2)
        coords.append((math.degrees(math.atan2(y, x)), math.degrees(math.atan2(z, math.hypot(x, y)))))
    return coords


def _arc_coords(leg: list) -> list[tuple[float, float]]:
    """``createArcCoords``: long legs as great circles, short ones straight."""
    coords: list[tuple[float, float]] = []
    for start, end in zip(leg, leg[1:]):
        distance = distance_m(start, end)
        if distance > ARC_THRESHOLD_M:
            coords.extend(_great_circle(start, end, min(math.ceil(distance / ARC_STEP_M), ARC_MAX_POINTS)))
        else:
            coords.extend([(start[0], start[1]), (end[0], end[1])])
    return coords


def _unwind(coords: list) -> list[tuple[float, float]]:
    """Longitudes made continuous, so a track across the antimeridian stays one line."""
    if not coords:
        return []
    result = [(coords[0][0], coords[0][1])]
    for lon, lat in ((point[0], point[1]) for point in coords[1:]):
        previous = result[-1][0]
        while lon - previous > 180:
            lon -= 360
        while lon - previous < -180:
            lon += 360
        result.append((lon, lat))
    return result


def _parts(unit: dict) -> list[list[dict]]:
    """The located entries in runs that a track joins: the initial location first, then
    every timed entry with a ``location`` key, split where one is null or does not
    interpolate."""
    entries = []
    if unit.get("location") is not None:
        entries.append({"location": unit["location"]})
    entries.extend(entry for entry in unit.get("state") or [] if "location" in entry)
    parts, current = [], []
    for entry in entries:
        if entry.get("location") is None or entry.get("interpolate") is False:
            if current:
                parts.append(current)
            current = []
        else:
            current.append(entry)
    if current:
        parts.append(current)
    return parts


def _tracked_units(state: ScenarioState, unit_ids: list[str]):
    for unit_id in unit_ids:
        unit = state.unit_map.get(unit_id)
        if unit is not None and (unit.get("_state") or {}).get("location"):
            yield unit


def signature(state: ScenarioState, unit_ids: list[str], selected: set | frozenset = frozenset()) -> str:
    """What the track layers would show, so an unchanged view is not rebuilt."""
    tracks = [(unit["id"], _parts(unit)) for unit in _tracked_units(state, unit_ids)]
    return json.dumps([tracks, sorted(selected)], default=str)


def waypoints(state: ScenarioState, unit_ids: list[str]) -> list[tuple]:
    """(unit id, entry id, index in the unit's timeline, lon, lat) of every waypoint the
    tracks draw, for hit tests; the initial position has no entry and index -1."""
    found = []
    for unit in _tracked_units(state, unit_ids):
        entries = unit.get("state") or []
        for part in _parts(unit):
            for entry in part:
                index = next((i for i, candidate in enumerate(entries) if candidate is entry), -1)
                lon, lat = entry["location"][0], entry["location"][1]
                found.append((unit["id"], entry.get("id") if index >= 0 else None, index, lon, lat))
    return found


def via_points(state: ScenarioState, unit_ids: list[str]) -> list[tuple]:
    """(unit id, index of the timeline entry that owns it, via index, lon, lat) of every via
    point the tracks draw, for hit tests."""
    found = []
    for unit in _tracked_units(state, unit_ids):
        entries = unit.get("state") or []
        for part in _parts(unit):
            for entry in part:
                index = next((i for i, candidate in enumerate(entries) if candidate is entry), -1)
                for via_index, via in enumerate(entry.get("via") or []):
                    found.append((unit["id"], index, via_index, via[0], via[1]))
    return found


def legs(state: ScenarioState, unit_ids: list[str]) -> list[dict]:
    """createUnitPathGeoJson's legs, drawn while the track is edited: per unit and run, the
    straight path through its waypoints and via points (``coords``); where a via point
    inserted on each segment goes (``segments``: the index in the timeline of the entry
    that ends the segment, and the index in its via list); and the point each vertex is
    (``vertices``: the entry's index and the via index, None for a waypoint, with the
    initial position as entry -1)."""
    found = []
    for unit in _tracked_units(state, unit_ids):
        positions = {id(entry): index for index, entry in enumerate(unit.get("state") or [])}
        for part in _parts(unit):
            if len(part) < 2:
                continue
            coords = [tuple(part[0]["location"][:2])]
            segments, vertices = [], [(positions.get(id(part[0]), -1), None)]
            for entry in part[1:]:
                index, via = positions.get(id(entry), -1), entry.get("via") or []
                for via_index, point in enumerate(via):
                    coords.append(tuple(point[:2]))
                    segments.append((index, via_index))
                    vertices.append((index, via_index))
                coords.append(tuple(entry["location"][:2]))
                segments.append((index, len(via)))
                vertices.append((index, None))
            found.append({"unit": unit["id"], "coords": _unwind(coords), "segments": segments, "vertices": vertices})
    return found


def build_features(
    state: ScenarioState,
    unit_ids: list[str],
    fields: dict[str, QgsFields],
    format_time: Callable[[int], str] | None = None,
    selected: set | frozenset = frozenset(),
) -> dict[str, list]:
    """The tracks' features. Waypoints are labelled "#n" along each unit's track, and all
    but the initial position add their time in ``format_time`` (history.ts). Waypoints of
    the entries in ``selected`` show as picked."""
    built: dict[str, list[QgsFeature]] = {kind: [] for kind in KINDS}

    def point(unit_id: str, coordinate, style, label: str = "") -> None:
        fill, stroke, size, stroke_width, order = style
        feature = QgsFeature(fields["points"])
        feature.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(coordinate[0], coordinate[1])))
        kind = "via" if style is VIA_STYLE else "waypoint"
        for name, value in zip(
            ("unit", "kind", "fill", "stroke", "size", "stroke_width", "zorder", "label"),
            (unit_id, kind, fill, stroke, size, stroke_width, order, label),
        ):
            feature.setAttribute(name, value)
        built["points"].append(feature)

    for unit in _tracked_units(state, unit_ids):
        number = 0
        for part in _parts(unit):
            leg = []
            for index, entry in enumerate(part):
                number += 1
                label = f"#{number}"
                if "t" in entry and format_time is not None:
                    label = f"{label} {format_time(entry['t'])}"
                picked = entry.get("id") in selected and "t" in entry
                point(unit["id"], entry["location"], SELECTED_WAYPOINT_STYLE if picked else WAYPOINT_STYLE, label)
                for via in entry.get("via") or []:
                    point(unit["id"], via, VIA_STYLE)
                    # A via point lies on the leg that ends at its entry.
                    if index > 0:
                        leg.append(via)
                leg.append(entry["location"])
            if len(part) < 2:
                continue
            coords = _unwind(_arc_coords(leg))
            feature = QgsFeature(fields["lines"])
            geometry = QgsGeometry.fromPolylineXY([QgsPointXY(lon, lat) for lon, lat in coords])
            geometry.convertToMultiType()
            feature.setGeometry(geometry)
            feature.setAttribute("unit", unit["id"])
            built["lines"].append(feature)
    return built
