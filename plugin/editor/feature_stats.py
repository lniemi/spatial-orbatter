"""The feature Details tab's Geometry figures: ORBAT Mapper's ScenarioFeatureGeometryStats.

Lengths and areas are turf's (7.4) on its sphere of radius 6371008.8 m, and the text is
formatLength, formatArea and formatDecimalDegrees at the web app's defaults (metric,
three decimals), so both apps print the same figures for the same feature.
"""

from __future__ import annotations

import math

from plugin.timeline.projection import EARTH_RADIUS_KM, sphere_length

EARTH_RADIUS_M = EARTH_RADIUS_KM * 1000
TYPE_LABELS = {
    "Point": "Point",
    "MultiPoint": "Multi point",
    "LineString": "Line",
    "MultiLineString": "Multi line",
    "Polygon": "Polygon",
    "MultiPolygon": "Multi polygon",
    "GeometryCollection": "Geometry collection",
}
MULTI_PART = ("MultiPoint", "MultiLineString", "MultiPolygon", "GeometryCollection")


def geometry_rows(feature: dict) -> list[tuple[str, str, bool]]:
    """(label, text, monospaced) in the order ORBAT Mapper lists them."""
    geometry = feature.get("geometry") or {}
    meta = feature.get("geometryMeta") or {}
    kind = geometry.get("type", "")
    circle = meta.get("geometryKind") == "Circle"
    radius = meta.get("radius") if circle else None
    rows = [("Type", "Circle" if circle else TYPE_LABELS.get(kind, kind), False)]
    if radius is not None:
        rows.append(("Radius", format_length(radius), False))
    if kind == "Point":
        rows.append(("Center" if circle else "Position", format_position(geometry["coordinates"]), True))
    if kind in MULTI_PART:
        rows.append(("Parts", str(_parts(geometry)), False))
    if rings := _rings(geometry):
        rows.append(("Rings", str(rings), False))
    if kind in ("LineString", "Polygon", *MULTI_PART):
        rows.append(("Vertices", str(_vertices(geometry)), False))
    length = _length(geometry)
    if length is not None:
        rows.append(("Length", format_length(length), False))
    perimeter = 2 * math.pi * radius if radius is not None else _perimeter(geometry)
    if perimeter is not None:
        rows.append(("Circumference" if circle else "Perimeter", format_length(perimeter), False))
    area = math.pi * radius * radius if radius is not None else _area(geometry)
    if area is not None:
        rows.append(("Area", format_area(area), False))
    if kind != "Point" and not circle and (corners := _bounds(geometry)):
        west, south, east, north = corners
        rows.append(("Bounds", f"{format_position((west, south))} — {format_position((east, north))}", True))
    return rows


def format_position(position) -> str:
    """formatDecimalDegrees(p, 3): ``51.692° S 59.123° W``."""
    lon, lat = position[0], position[1]
    return f"{abs(lat):.3f}° {'N' if lat >= 0 else 'S'} {abs(lon):.3f}° {'E' if lon >= 0 else 'W'}"


def format_length(metres: float) -> str:
    """formatLength, metric: metres up to 100, then kilometres to two places."""
    if metres > 100:
        return f"{_js_number(_round2(metres / 1000))} km"
    return f"{_js_number(_round2(metres))} m"


def format_area(square_metres: float) -> str:
    """formatArea, metric: square metres up to a hectare, then square kilometres."""
    if square_metres > 10000:
        return f"{_js_number(_round2(square_metres / 1_000_000))} km²"
    return f"{_js_number(_round2(square_metres))} m²"


def _round2(value: float) -> float:
    """Math.round(value * 100) / 100, halves rounding up."""
    return math.floor(value * 100 + 0.5) / 100


def _js_number(value: float) -> str:
    """A number as JavaScript prints it: 12.5, 3, 0.07."""
    text = repr(value)
    return text[:-2] if text.endswith(".0") else text


def _parts(geometry: dict) -> int:
    if geometry.get("type") == "GeometryCollection":
        return len(geometry.get("geometries") or [])
    return len(geometry.get("coordinates") or [])


def _rings(geometry: dict) -> int:
    kind = geometry.get("type")
    if kind == "Polygon":
        return len(geometry["coordinates"])
    if kind == "MultiPolygon":
        return sum(len(polygon) for polygon in geometry["coordinates"])
    if kind == "GeometryCollection":
        return sum(_rings(each) for each in geometry.get("geometries") or [])
    return 0


def _vertices(geometry: dict) -> int:
    """Points, with a ring's closing point counted once."""
    kind, coordinates = geometry.get("type"), geometry.get("coordinates") or []
    if kind == "Point":
        return 1
    if kind in ("MultiPoint", "LineString"):
        return len(coordinates)
    if kind == "MultiLineString":
        return sum(len(line) for line in coordinates)
    if kind == "Polygon":
        return sum(max(len(ring) - 1, 0) for ring in coordinates)
    if kind == "MultiPolygon":
        return sum(max(len(ring) - 1, 0) for polygon in coordinates for ring in polygon)
    if kind == "GeometryCollection":
        return sum(_vertices(each) for each in geometry.get("geometries") or [])
    return 0


def _lines(geometry: dict) -> list:
    """Every run of segments turf's length walks: lines and all polygon rings."""
    kind, coordinates = geometry.get("type"), geometry.get("coordinates") or []
    if kind == "LineString":
        return [coordinates]
    if kind in ("MultiLineString", "Polygon"):
        return list(coordinates)
    if kind == "MultiPolygon":
        return [ring for polygon in coordinates for ring in polygon]
    if kind == "GeometryCollection":
        return [line for each in geometry.get("geometries") or [] for line in _lines(each)]
    return []


def _length(geometry: dict) -> float | None:
    kind = geometry.get("type")
    if kind not in ("LineString", "MultiLineString", "GeometryCollection"):
        return None
    total = sum(sphere_length(line) for line in _lines(geometry)) * 1000
    return None if kind == "GeometryCollection" and total <= 0 else total


def _outer_rings(geometry: dict) -> list:
    kind = geometry.get("type")
    if kind == "Polygon":
        return geometry["coordinates"][:1]
    if kind == "MultiPolygon":
        return [polygon[0] for polygon in geometry["coordinates"]]
    if kind == "GeometryCollection":
        return [ring for each in geometry.get("geometries") or [] for ring in _outer_rings(each)]
    return []


def _perimeter(geometry: dict) -> float | None:
    kind = geometry.get("type")
    rings = _outer_rings(geometry)
    if kind not in ("Polygon", "MultiPolygon", "GeometryCollection") or (kind == "GeometryCollection" and not rings):
        return None
    return sum(sphere_length(ring) for ring in rings) * 1000


def _ring_area(ring: list) -> float:
    """turf's ringArea, signed by the ring's winding."""
    count = len(ring) - 1
    if count <= 2:
        return 0.0
    total = 0.0
    for index in range(count):
        lower = ring[index]
        middle = ring[0 if index + 1 == count else index + 1]
        upper = ring[(index + 2) % count if index + 2 >= count else index + 2]
        total += (math.radians(upper[0]) - math.radians(lower[0])) * math.sin(math.radians(middle[1]))
    return total * EARTH_RADIUS_M * EARTH_RADIUS_M / 2


def _polygon_area(rings: list) -> float:
    if not rings:
        return 0.0
    return abs(_ring_area(rings[0])) - sum(abs(_ring_area(ring)) for ring in rings[1:])


def _area(geometry: dict) -> float | None:
    kind = geometry.get("type")
    if kind == "Polygon":
        return _polygon_area(geometry["coordinates"])
    if kind == "MultiPolygon":
        return sum(_polygon_area(polygon) for polygon in geometry["coordinates"])
    if kind == "GeometryCollection":
        total = sum(_area(each) or 0.0 for each in geometry.get("geometries") or [])
        return total if total > 0 else None
    return None


def _bounds(geometry: dict) -> tuple[float, float, float, float] | None:
    """turf's bbox: (west, south, east, north) over every point."""
    points = [point for line in _lines(geometry) for point in line]
    if geometry.get("type") == "MultiPoint":
        points = list(geometry.get("coordinates") or [])
    if not points:
        return None
    lons = [point[0] for point in points]
    lats = [point[1] for point in points]
    return min(lons), min(lats), max(lons), max(lats)
