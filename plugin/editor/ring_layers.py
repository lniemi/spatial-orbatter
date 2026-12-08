"""Range rings on the QGIS map, as ORBAT Mapper draws them (``maplibreRangeRings.ts``).

Every ring that is not hidden, of every visible unit that is on the map now, is a 64-step
geodesic circle around the unit's current position (turf's ``circle``). Rings in a group
are merged into one shape per group across all units and take the group's style; the
others keep their own. The stroke defaults to #f43f5e at 2 px, and there is a fill only
when one is set, at half opacity unless given. Rings follow their units and draw below
them and their tracks.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from qgis.core import (
    QgsFeature,
    QgsField,
    QgsFields,
    QgsFillSymbol,
    QgsGeometry,
    QgsProperty,
    QgsSimpleFillSymbolLayer,
    QgsSingleSymbolRenderer,
    QgsSymbolLayer,
    QgsUnitTypes,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import Qt, QVariant

from plugin.editor.feature_layers import geodesic_circle, rgba
from plugin.utils.fields import make_field

if TYPE_CHECKING:
    from plugin.scenario.store import ScenarioStore

DEFAULT_STROKE = "#f43f5e"
RING_STEPS = 64
#: ``convertToMetric``: metres per unit of a ring's range.
METRES_PER_UNIT = {"m": 1.0, "km": 1000.0, "ft": 0.3048, "mi": 1609.34, "nmi": 1852.0}
_FIELDS = (
    ("id", QVariant.String),
    ("stroke", QVariant.String),
    ("stroke_width", QVariant.Double),
    ("fill", QVariant.String),
)


def create_layer() -> QgsVectorLayer:
    layer = QgsVectorLayer("MultiPolygon?crs=EPSG:4326", "Range rings", "memory")
    fields = QgsFields()
    for name, field_type in _FIELDS:
        fields.append(make_field(name, field_type))
    layer.dataProvider().addAttributes(fields)
    layer.updateFields()
    fill = QgsSimpleFillSymbolLayer()
    fill.setStrokeWidthUnit(QgsUnitTypes.RenderPixels)
    fill.setPenJoinStyle(Qt.PenJoinStyle.RoundJoin)
    for key, field in (
        (QgsSymbolLayer.PropertyFillColor, "fill"),
        (QgsSymbolLayer.PropertyStrokeColor, "stroke"),
        (QgsSymbolLayer.PropertyStrokeWidth, "stroke_width"),
    ):
        fill.setDataDefinedProperty(key, QgsProperty.fromField(field))
    symbol = QgsFillSymbol()
    symbol.changeSymbolLayer(0, fill)
    layer.setRenderer(QgsSingleSymbolRenderer(symbol))
    return layer


#: The units with range rings, and the store and revision they were listed for.
_ringed: tuple = (None, [])


def _rings(store: ScenarioStore):
    """(key, grouped, unit, ring index, lon, lat, radius in metres) of every ring to draw.
    The key is the ring's group, or its unit and index when it has none."""
    # store.visible_units' units that have rings, without asking of every unit whether
    # its side and group show: the signature runs on every change and every move of the
    # clock, so which units have rings at all is kept until the next edit.
    global _ringed
    edited = (id(store), store.revision)
    if _ringed[0] != edited:
        _ringed = (edited, [unit for unit in store.state.unit_map.values() if unit.get("rangeRings")])
    for unit in _ringed[1]:
        rings = unit.get("rangeRings")
        if not rings:
            continue
        location = (unit.get("_state") or {}).get("location")
        if not location or store.is_unit_hidden(unit["id"]):
            continue
        for index, ring in enumerate(rings):
            if store.is_range_ring_hidden(ring):
                continue
            radius = float(ring.get("range") or 0) * METRES_PER_UNIT.get(ring.get("uom") or "km", -1)
            if radius <= 0:
                continue
            group = ring.get("group")
            yield group or f"{unit['id']}-{index}", bool(group), unit, index, location[0], location[1], radius


def _style(store: ScenarioStore, key: str, grouped: bool, unit: dict, index: int) -> dict:
    """``resolveRingStyle``: the group's style for a grouped ring, else the ring's own."""
    if grouped:
        style = (store.state.range_ring_group_map.get(key) or {}).get("style") or {}
    else:
        style = (unit["rangeRings"][index] or {}).get("style") or {}
    has_fill = style.get("fill") not in (None, "")
    return {
        "stroke": rgba(style.get("stroke"), float(style.get("stroke-opacity", 1)), DEFAULT_STROKE),
        "stroke_width": float(style.get("stroke-width", 2)),
        "fill": rgba(style.get("fill"), float(style.get("fill-opacity", 0.5)), DEFAULT_STROKE)
        if has_fill
        else "0,0,0,0",
    }


def signature(store: ScenarioStore) -> str:
    """What the ring layer would show now, so an unchanged view is not rebuilt."""
    shown = [
        (key, grouped, round(lon, 7), round(lat, 7), radius, _style(store, key, grouped, unit, index))
        for key, grouped, unit, index, lon, lat, radius in _rings(store)
    ]
    return json.dumps(shown, sort_keys=True)


def build_features(store: ScenarioStore, fields: QgsFields) -> list[QgsFeature]:
    """The groups' merged rings, then the ungrouped ones, which draw on top."""
    groups: dict[str, tuple[dict, int, list[QgsGeometry]]] = {}
    ungrouped = []
    for key, grouped, unit, index, lon, lat, radius in _rings(store):
        circle = geodesic_circle(lon, lat, radius, RING_STEPS)
        if grouped:
            groups.setdefault(key, (unit, index, []))[2].append(circle)
        else:
            ungrouped.append((key, circle, _style(store, key, False, unit, index)))
    shapes = [
        (
            key,
            QgsGeometry.unaryUnion(circles) if len(circles) > 1 else circles[0],
            _style(store, key, True, unit, index),
        )
        for key, (unit, index, circles) in groups.items()
    ]
    features = []
    for key, geometry, style in [*shapes, *ungrouped]:
        geometry.convertToMultiType()
        feature = QgsFeature(fields)
        feature.setGeometry(geometry)
        feature.setAttribute("id", key)
        for name, value in style.items():
            feature.setAttribute(name, value)
        features.append(feature)
    return features
