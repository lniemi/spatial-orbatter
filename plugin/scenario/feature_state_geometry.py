"""A shape from outside a feature (pasted GeoJSON, or another feature's) as that feature's
shape from the current time on: ORBAT Mapper's featureStateGeometry.ts."""

from __future__ import annotations

from typing import Any


def _is_geometry(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    if data.get("type") == "GeometryCollection":
        return isinstance(data.get("geometries"), list)
    return isinstance(data.get("type"), str) and isinstance(data.get("coordinates"), list)


def _features(data: Any) -> list[dict] | None:
    """getGeoJSONFeatures: the features of a Feature or a FeatureCollection."""
    if not isinstance(data, dict):
        return None
    if data.get("type") == "Feature":
        return [data]
    if data.get("type") == "FeatureCollection" and isinstance(data.get("features"), list):
        return [feature for feature in data["features"] if isinstance(feature, dict)]
    return None


def _without_elevation(coordinates: Any) -> Any:
    if not isinstance(coordinates, list):
        return coordinates
    if coordinates and isinstance(coordinates[0], (int, float)):
        return coordinates[:2]
    return [_without_elevation(part) for part in coordinates]


def _flat(geometry: dict) -> dict:
    if geometry.get("type") == "GeometryCollection":
        return {**geometry, "geometries": [_flat(part) for part in geometry.get("geometries") or []]}
    return {**geometry, "coordinates": _without_elevation(geometry.get("coordinates"))}


def geometry_kind(feature: dict) -> str | None:
    """What kind of shape the feature is: its ``geometryMeta``'s, else its geometry's."""
    return (feature.get("geometryMeta") or {}).get("geometryKind") or (feature.get("geometry") or {}).get("type")


def blocker(target: dict) -> str | None:
    """getStateGeometryBlocker: why ``target`` cannot take an outside shape. A circle and
    a rectangle keep theirs in ``geometryMeta``, which plain GeoJSON cannot carry."""
    meta = target.get("geometryMeta") or {}
    if meta.get("geometryKind") == "Circle":
        return "Circles cannot take a pasted geometry"
    if meta.get("geometryKind") == "Polygon" and meta.get("shape") == "rectangle":
        return "Rectangles cannot take a pasted geometry"
    return None


def resolve(target: dict, data: Any) -> tuple[dict | None, str]:
    """resolveStateGeometry: the geometry to record for ``target`` out of ``data`` (a
    geometry, a feature or a collection of exactly one), or None and why not."""
    reason = blocker(target)
    if reason:
        return None, reason
    if _is_geometry(data):
        geometry = data
    else:
        features = _features(data)
        if features is not None and len(features) != 1:
            return None, f"Expected one feature, got {len(features)}"
        geometry = features[0].get("geometry") if features else None
        # A feature can carry anything under "geometry": only a real one is recorded.
        if not _is_geometry(geometry):
            return None, "No GeoJSON geometry found"
    kind = geometry_kind(target)
    if geometry.get("type") != kind:
        return None, f"Expected a {kind} geometry, got {geometry.get('type')}"
    return _flat(geometry), ""
