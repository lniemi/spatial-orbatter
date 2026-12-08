"""The feature Transform tab's operations: ORBAT Mapper's geo/transformations.ts on turf
7.4, so a hull, centre or simplification makes the same shape as in the web app.

The turf code is ported line for line: clean-coords with simplify-js, the Bezier spline,
polygon smoothing, the centres, explode, and concaveman for both hulls. Checked against
turf itself on the Falklands demo, those give the same coordinates, with one exception:
a concave hull of more than 16 points can come out slightly different (see
``concaveman``). Buffers and unions go through GEOS, as turf's go through JSTS and
polyclip-ts, and match to about 1e-14 degrees.

A value is one geometry (a GeoJSON Feature in turf) or a list of them (a
FeatureCollection); a step with nothing to give returns None, where the web app would
stop with an error.
"""

from __future__ import annotations

import bisect
import json
import math
import sys
from collections import deque

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsGeometry,
    QgsJsonUtils,
    QgsProject,
)

from plugin.editor.feature_stats import EARTH_RADIUS_M
from plugin.scenario.codec import new_id
from plugin.utils.geojson import geometry_from_geojson

TRANSFORMATIONS = (
    ("Buffer", "buffer"),
    ("Bounding box", "boundingBox"),
    ("Convex hull", "convexHull"),
    ("Concave hull", "concaveHull"),
    ("Center (absolute)", "center"),
    ("Center of mass", "centerOfMass"),
    ("Centroid", "centroid"),
    ("Explode", "explode"),
    ("Simplify", "simplify"),
    ("Smooth", "smooth"),
    ("Union", "union"),
)
UNITS = (
    ("Kilometers", "kilometers"),
    ("Meters", "meters"),
    ("Miles", "miles"),
    ("Feet", "feet"),
    ("Nautical miles", "nauticalmiles"),
)
#: turf's factors: how many of each unit make a radian of the earth.
_FACTORS = {
    "meters": EARTH_RADIUS_M,
    "kilometers": EARTH_RADIUS_M / 1000,
    "miles": EARTH_RADIUS_M / 1609.344,
    "feet": EARTH_RADIUS_M * 3.28084,
    "nauticalmiles": EARTH_RADIUS_M / 1852,
}
#: TransformForm's options for a transformation switched to.
BUFFER_DEFAULTS = {"radius": 0, "units": "kilometers", "steps": 8}
SIMPLIFY_DEFAULTS = {"tolerance": 0.001}


def default_operation() -> dict:
    """createDefaultTransformationOperation: a 2 km buffer."""
    options = {"radius": 2, "units": "kilometers", "steps": 8}
    return {"id": new_id(), "transform": "buffer", "options": options, "disabled": False, "isOpen": True}


def feature_value(items: list[dict]):
    """The features as the Transform tab takes them: their shapes at the current time."""
    geometries = [(item.get("_state") or {}).get("geometry") or item.get("geometry") for item in items]
    geometries = [geometry for geometry in geometries if geometry]
    if not geometries:
        return None
    return geometries[0] if len(geometries) == 1 else geometries


def unit_value(units: list[dict]):
    """doUnitTransformations' input: the units' places as points, where they are now or,
    off the map now, where the scenario first puts them."""
    places = [(unit.get("_state") or {}).get("location") or unit.get("location") for unit in units]
    points = [{"type": "Point", "coordinates": list(place)} for place in places if place]
    if not points:
        return None
    return points[0] if len(points) == 1 else points


def transform(value, operations: list[dict]):
    """doTransformations: each enabled operation on what the one before made."""
    for operation in operations:
        if value is None:
            return None
        if operation and not operation.get("disabled"):
            value = _apply(value, operation)
    return value


def result_geometry(value) -> dict | None:
    """The geometry a new or updated feature takes: a collection as a GeometryCollection."""
    if isinstance(value, list):
        return {"type": "GeometryCollection", "geometries": value}
    return value


def submit_transform(
    store,
    feature_ids: list[str],
    operations: list[dict],
    layer_id: str | None = None,
    feature_id: str | None = None,
    at_time: bool = False,
    unit_ids: list[str] | None = None,
) -> str | None:
    """FeatureTransformations' onSubmit: the features' transformed shape as a new feature
    in ``layer_id``, named after the first feature and operation, or as the shape of
    ``feature_id``, from the current time on with ``at_time``. With ``unit_ids`` (the
    unit page's Transform tab) the shape is made from those units' places and named
    after the first of them. Returns the feature's id, or None when the operations made
    nothing."""
    operations = [each for each in operations if each]
    if unit_ids is not None:
        items = [store.state.unit_map[each] for each in unit_ids if each in store.state.unit_map]
        value = unit_value(items)
    else:
        items = [store.state.layer_item_map[each] for each in feature_ids if each in store.state.layer_item_map]
        value = feature_value(items)
    geometry = result_geometry(transform(value, operations)) if items and operations else None
    if geometry is None:
        return None
    meta = {"geometryKind": geometry["type"]}
    if feature_id is not None:
        if at_time:
            store.add_feature_state_geometry(feature_id, geometry)
        else:
            with store.transaction("Transform feature"):
                # The new shape replaces the old one; update_feature would merge the two.
                store.update_feature(feature_id, {"geometry": None})
                store.update_feature(feature_id, {"geometry": geometry, "geometryMeta": meta})
        return feature_id
    # The web app names several features' result "FeatureCollection"; several units'
    # takes the first unit's name, as there.
    name = "FeatureCollection" if len(items) > 1 and unit_ids is None else items[0].get("name") or ""
    data = {
        "name": f"{name} ({operations[0]['transform']})",
        "geometry": geometry,
        "geometryMeta": meta,
        "style": {},
        "userData": {},
    }
    return store.add_feature(data, layer_id)


def _apply(value, operation: dict):
    kind = operation.get("transform")
    options = operation.get("options") or {}
    if kind == "buffer":
        steps = int(options.get("steps") or 8)
        if steps <= 0:
            return None
        units = options.get("units") or "kilometers"
        distance = float(options.get("radius") or 0) / _FACTORS[units] * EARTH_RADIUS_M
        return _buffer(value, distance, steps)
    if kind == "boundingBox":
        corners = _bbox(value)
        if corners is None:
            return None
        west, south, east, north = corners
        ring = [[west, south], [east, south], [east, north], [west, north], [west, south]]
        return {"type": "Polygon", "coordinates": [ring]}
    if kind == "convexHull":
        return _hull(value, math.inf)
    if kind == "concaveHull":
        return _hull(value, 1)
    if kind == "simplify":
        tolerance = float(options.get("tolerance", 0.5))
        return (
            [_simplify(each, tolerance) for each in value] if isinstance(value, list) else _simplify(value, tolerance)
        )
    if kind == "smooth":
        if isinstance(value, dict) and value.get("type") == "LineString":
            return _bezier_spline(value["coordinates"])
        if isinstance(value, dict) and value.get("type") == "Polygon":
            return [_polygon_smooth(value["coordinates"], 4)]
        return None
    if kind == "center":
        corners = _bbox(value)
        if corners is None:
            return None
        return {"type": "Point", "coordinates": [(corners[0] + corners[2]) / 2, (corners[1] + corners[3]) / 2]}
    if kind == "centerOfMass":
        return _center_of_mass(value)
    if kind == "centroid":
        return _centroid(value)
    if kind == "explode":
        return [{"type": "Point", "coordinates": list(point)} for point in _coords(value)]
    if kind == "union":
        return _union(value)
    return None


# -- coordinates as turf's coordEach walks them -------------------------------------------


def _coords(value, exclude_wrap: bool = False):
    for geometry in value if isinstance(value, list) else [value]:
        yield from _geometry_coords(geometry, exclude_wrap)


def _geometry_coords(geometry: dict, exclude_wrap: bool):
    kind, coordinates = geometry.get("type"), geometry.get("coordinates")
    shrink = 1 if exclude_wrap and kind in ("Polygon", "MultiPolygon") else 0
    if kind == "Point":
        yield coordinates
    elif kind in ("LineString", "MultiPoint"):
        yield from coordinates
    elif kind in ("Polygon", "MultiLineString"):
        for line in coordinates:
            yield from line[: len(line) - shrink]
    elif kind == "MultiPolygon":
        for polygon in coordinates:
            for ring in polygon:
                yield from ring[: len(ring) - shrink]
    elif kind == "GeometryCollection":
        for part in geometry.get("geometries") or []:
            yield from _geometry_coords(part, exclude_wrap)


def _bbox(value) -> tuple[float, float, float, float] | None:
    points = list(_coords(value))
    if not points:
        return None
    return (
        min(point[0] for point in points),
        min(point[1] for point in points),
        max(point[0] for point in points),
        max(point[1] for point in points),
    )


def _centroid(value) -> dict | None:
    """turf's centroid: the mean of the points, a ring's closing point left out."""
    points = list(_coords(value, exclude_wrap=True))
    if not points:
        return None
    x_sum = y_sum = 0.0
    for point in points:
        x_sum += point[0]
        y_sum += point[1]
    return {"type": "Point", "coordinates": [x_sum / len(points), y_sum / len(points)]}


def _center_of_mass(value) -> dict | None:
    """turf's centerOfMass: a polygon's area centre, worked out around its centroid, and
    for anything else that of its convex hull."""
    kind = "FeatureCollection" if isinstance(value, list) else value.get("type")
    if kind == "Point":
        return value
    if kind != "Polygon":
        hull = _hull(value, math.inf)
        return _center_of_mass(hull) if hull else _centroid(value)
    points = list(_coords(value))
    centre = _centroid(value)
    tx, ty = centre["coordinates"]
    shifted = [(point[0] - tx, point[1] - ty) for point in points]
    sx = sy = area_sum = 0.0
    for index in range(len(points) - 1):
        xi, yi = shifted[index]
        xj, yj = shifted[index + 1]
        a = xi * yj - xj * yi
        area_sum += a
        sx += (xi + xj) * a
        sy += (yi + yj) * a
    if area_sum == 0:
        return centre
    factor = 1 / (6 * (area_sum * 0.5))
    return {"type": "Point", "coordinates": [tx + factor * sx, ty + factor * sy]}


# -- buffer and union through GEOS ------------------------------------------------------


def _to_qgis(geometry: dict) -> QgsGeometry:
    return geometry_from_geojson(geometry)


def _to_geojson(geometry: QgsGeometry) -> dict:
    return json.loads(geometry.asJson(17))


def _buffer(value, distance: float, steps: int):
    """turf's buffer: each feature on its own, a collection's parts each on theirs."""
    if not isinstance(value, list):
        return _buffer_feature(value, distance, steps)
    results = []
    for geometry in value:
        buffered = _buffer_feature(geometry, distance, steps)
        if isinstance(buffered, list):
            results.extend(buffered)
        elif buffered is not None:
            results.append(buffered)
    return results


def _buffer_feature(geometry: dict, distance: float, steps: int):
    """Buffered in an azimuthal equidistant projection on the shape's centre, as turf
    buffers in d3's, on turf's sphere."""
    if geometry.get("type") == "GeometryCollection":
        parts = [_buffer_feature(part, distance, steps) for part in geometry.get("geometries") or []]
        return [part for part in parts if part is not None]
    west, south, east, north = _bbox(geometry)
    lon, lat = (west + east) / 2, (south + north) / 2
    projection = QgsCoordinateReferenceSystem.fromProj(
        f"+proj=aeqd +lat_0={lat!r} +lon_0={lon!r} +R={EARTH_RADIUS_M!r} +units=m +no_defs"
    )
    to_plane = QgsCoordinateTransform(QgsCoordinateReferenceSystem("EPSG:4326"), projection, QgsProject.instance())
    shape = _to_qgis(geometry)
    shape.transform(to_plane)
    buffered = shape.buffer(distance, steps)
    if buffered.isEmpty():
        return None
    buffered.transform(to_plane, Qgis.TransformDirection.Reverse)
    return _to_geojson(buffered)


def _union(value):
    """turf's union of two or more areas; anything else passes through unchanged."""
    collection = value if isinstance(value, list) else [value]
    if len(collection) < 2 or any(each.get("type") not in ("Polygon", "MultiPolygon") for each in collection):
        return value
    merged = QgsGeometry.unaryUnion([_to_qgis(each) for each in collection])
    return None if merged.isEmpty() else _to_geojson(merged)


# -- hulls: turf's convex with concaveman -----------------------------------------------


def _hull(value, concavity: float) -> dict | None:
    points = [(point[0], point[1]) for point in _coords(value)]
    if not points:
        return None
    ring = concaveman(points, concavity)
    return {"type": "Polygon", "coordinates": [[list(point) for point in ring]]} if len(ring) > 3 else None


class _Node:
    __slots__ = ("index", "prev", "next", "min_x", "min_y", "max_x", "max_y")

    def __init__(self, index: int) -> None:
        self.index = index
        self.prev = self.next = self
        self.min_x = self.min_y = self.max_x = self.max_y = 0.0


def concaveman(points: list[tuple[float, float]], concavity: float = 2, length_threshold: float = 0) -> list:
    """mapbox/concaveman 1.2.1 with points tracked by index, as it tracks them by object.
    Its R-trees become a search over the points ordered by x and a scan of the hull's
    edges. That search sees every point; concaveman's does not quite: a point left alone
    in an R-tree leaf is measured from the edge's first end rather than from the edge,
    and can be passed over. With more than 16 points (one leaf) the two hulls can then
    differ a little; on the Falklands they differ by 0.15 % of the area."""
    concavity = max(0, concavity)
    hull = _fast_convex_hull(points)
    alive = [True] * len(points)
    by_x = sorted((point[0], index) for index, point in enumerate(points))
    xs = [x for x, _index in by_x]
    queue: deque[_Node] = deque()
    edges: list[_Node] = []
    last = None
    for index in hull:
        alive[index] = False
        last = _insert_node(index, last)
        queue.append(last)
    for node in queue:
        edges.append(_update_bbox(node, points))
    sq_concavity = concavity * concavity
    sq_length_threshold = length_threshold * length_threshold
    while queue:
        node = queue.popleft()
        a, b = points[node.index], points[node.next.index]
        sq_length = _sq_dist(a, b)
        if sq_length < sq_length_threshold:
            continue
        max_sq_length = sq_length / sq_concavity
        found = _find_candidate(points, alive, by_x, xs, node, max_sq_length, edges)
        if found is not None and min(_sq_dist(points[found], a), _sq_dist(points[found], b)) <= max_sq_length:
            queue.append(node)
            inserted = _insert_node(found, node)
            queue.append(inserted)
            alive[found] = False
            _update_bbox(node, points)
            edges.append(_update_bbox(inserted, points))
    ring = []
    node = last
    while True:
        ring.append(points[node.index])
        node = node.next
        if node is last:
            break
    ring.append(points[node.index])
    return ring


def _find_candidate(points, alive, by_x, xs, node: _Node, max_dist: float, edges: list[_Node]) -> int | None:
    """The point nearest the edge, within ``max_dist``, that is nearer it than the two
    edges beside it and joins its ends without crossing the hull."""
    a, b = points[node.prev.index], points[node.index]
    c, d = points[node.next.index], points[node.next.next.index]
    reach = math.sqrt(max_dist)
    low = bisect.bisect_left(xs, min(b[0], c[0]) - reach)
    high = bisect.bisect_right(xs, max(b[0], c[0]) + reach)
    candidates = []
    for _x, index in by_x[low:high]:
        if alive[index]:
            dist = _sq_seg_dist(points[index], b, c)
            if dist <= max_dist:
                candidates.append((dist, index))
    candidates.sort()
    for dist, index in candidates:
        p = points[index]
        if (
            dist < _sq_seg_dist(p, a, b)
            and dist < _sq_seg_dist(p, c, d)
            and _no_intersections(node.index, index, points, edges)
            and _no_intersections(node.next.index, index, points, edges)
        ):
            return index
    return None


def _no_intersections(first: int, second: int, points, edges: list[_Node]) -> bool:
    a, b = points[first], points[second]
    min_x, max_x = min(a[0], b[0]), max(a[0], b[0])
    min_y, max_y = min(a[1], b[1]), max(a[1], b[1])
    for edge in edges:
        if edge.min_x <= max_x and edge.min_y <= max_y and edge.max_x >= min_x and edge.max_y >= min_y:
            if _intersects(edge.index, edge.next.index, first, second, points):
                return False
    return True


def _cross(p1, p2, p3) -> float:
    """robust-predicates' orient2d, without its exact fallback for near-collinear points."""
    return (p1[1] - p3[1]) * (p2[0] - p3[0]) - (p1[0] - p3[0]) * (p2[1] - p3[1])


def _intersects(p1: int, q1: int, p2: int, q2: int, points) -> bool:
    if p1 == q2 or q1 == p2:
        return False
    a, b, c, d = points[p1], points[q1], points[p2], points[q2]
    return (_cross(a, b, c) > 0) != (_cross(a, b, d) > 0) and (_cross(c, d, a) > 0) != (_cross(c, d, b) > 0)


def _update_bbox(node: _Node, points) -> _Node:
    p1, p2 = points[node.index], points[node.next.index]
    node.min_x, node.min_y = min(p1[0], p2[0]), min(p1[1], p2[1])
    node.max_x, node.max_y = max(p1[0], p2[0]), max(p1[1], p2[1])
    return node


def _insert_node(index: int, prev: _Node | None) -> _Node:
    node = _Node(index)
    if prev is not None:
        node.next = prev.next
        node.prev = prev
        prev.next.prev = node
        prev.next = node
    return node


def _fast_convex_hull(points: list) -> list[int]:
    """The convex hull, as indices, of the points outside the quadrilateral of the four
    extreme ones."""
    left = top = right = bottom = 0
    for index, point in enumerate(points):
        if point[0] < points[left][0]:
            left = index
        if point[0] > points[right][0]:
            right = index
        if point[1] < points[top][1]:
            top = index
        if point[1] > points[bottom][1]:
            bottom = index
    cull = [left, top, right, bottom]
    quad = [points[index] for index in cull]
    filtered = cull + [index for index, point in enumerate(points) if not _point_in_polygon(point, quad)]
    return _convex_hull(filtered, points)


def _point_in_polygon(point, polygon) -> bool:
    x, y = point
    inside = False
    j = len(polygon) - 1
    for i in range(len(polygon)):
        xi, yi = polygon[i]
        xj, yj = polygon[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def _convex_hull(indices: list[int], points) -> list[int]:
    indices = sorted(indices, key=lambda index: (points[index][0], points[index][1]))
    lower: list[int] = []
    for index in indices:
        while len(lower) >= 2 and _cross(points[lower[-2]], points[lower[-1]], points[index]) <= 0:
            lower.pop()
        lower.append(index)
    upper: list[int] = []
    for index in reversed(indices):
        while len(upper) >= 2 and _cross(points[upper[-2]], points[upper[-1]], points[index]) <= 0:
            upper.pop()
        upper.append(index)
    upper.pop()
    lower.pop()
    return lower + upper


def _sq_dist(p1, p2) -> float:
    dx, dy = p1[0] - p2[0], p1[1] - p2[1]
    return dx * dx + dy * dy


def _sq_seg_dist(p, p1, p2) -> float:
    x, y = p1[0], p1[1]
    dx, dy = p2[0] - x, p2[1] - y
    if dx != 0 or dy != 0:
        t = ((p[0] - x) * dx + (p[1] - y) * dy) / (dx * dx + dy * dy)
        if t > 1:
            x, y = p2[0], p2[1]
        elif t > 0:
            x += dx * t
            y += dy * t
    dx, dy = p[0] - x, p[1] - y
    return dx * dx + dy * dy


# -- simplify: turf's clean-coords, then simplify-js at its highest quality ---------------


def _simplify(geometry: dict, tolerance: float) -> dict:
    kind = geometry.get("type")
    if kind == "GeometryCollection":
        return {**geometry, "geometries": [_simplify(part, tolerance) for part in geometry.get("geometries") or []]}
    if kind not in ("LineString", "MultiLineString", "Polygon", "MultiPolygon"):
        return geometry
    coordinates = _clean_coords(kind, geometry["coordinates"])
    if kind == "LineString":
        coordinates = _simplify_line(coordinates, tolerance)
    elif kind == "MultiLineString":
        coordinates = [_simplify_line(line, tolerance) for line in coordinates]
    elif kind == "Polygon":
        coordinates = _simplify_polygon(coordinates, tolerance)
    else:
        coordinates = [_simplify_polygon(rings, tolerance) for rings in coordinates]
    return {"type": kind, "coordinates": coordinates}


def _clean_coords(kind: str, coordinates: list) -> list:
    if kind == "LineString":
        return _clean_line(coordinates, kind)
    if kind in ("MultiLineString", "Polygon"):
        return [_clean_line(line, kind) for line in coordinates]
    return [[_clean_line(ring, kind) for ring in polygon] for polygon in coordinates]


def _clean_line(points: list, kind: str) -> list:
    """Points that lie on the line between their neighbours dropped; a ring that would
    fall below four points stays as it was, where turf gives up."""
    if len(points) < 2 or (len(points) == 2 and points[0][:2] != points[1][:2]):
        return points
    kept = [points[0]]
    a, b, c = 0, 1, 2
    while c < len(points):
        if _on_segment(points[b], points[a], points[c]):
            b = c
        else:
            kept.append(points[b])
            a = b
            b += 1
            c = b
        c += 1
    kept.append(points[b])
    if kind in ("Polygon", "MultiPolygon"):
        if len(kept) > 2 and _on_segment(kept[0], kept[1], kept[-2]):
            kept.pop(0)
            kept.pop()
            kept.append(kept[0])
        if len(kept) < 4 or kept[0][:2] != kept[-1][:2]:
            return points
    return kept


def _on_segment(point, start, end) -> bool:
    """booleanPointOnLine for one segment, ends included, no tolerance."""
    x, y = point[0], point[1]
    x1, y1, x2, y2 = start[0], start[1], end[0], end[1]
    dxl, dyl = x2 - x1, y2 - y1
    if (x - x1) * dyl - (y - y1) * dxl != 0:
        return False
    if dxl == 0 and dyl == 0:
        return x == x1 and y == y1
    if abs(dxl) >= abs(dyl):
        return x1 <= x <= x2 if dxl > 0 else x2 <= x <= x1
    return y1 <= y <= y2 if dyl > 0 else y2 <= y <= y1


def _simplify_line(points: list, tolerance: float) -> list:
    """Douglas-Peucker as simplify-js runs it, kept points in their order."""
    if len(points) <= 2:
        return points
    sq_tolerance = tolerance * tolerance
    last = len(points) - 1
    kept = {0, last}
    ranges = [(0, last)]
    while ranges:
        first, end = ranges.pop()
        max_sq, index = sq_tolerance, None
        for i in range(first + 1, end):
            sq = _sq_seg_dist(points[i], points[first], points[end])
            if sq > max_sq:
                index, max_sq = i, sq
        if index is not None:
            kept.add(index)
            if index - first > 1:
                ranges.append((first, index))
            if end - index > 1:
                ranges.append((index, end))
    return [points[i] for i in sorted(kept)]


def _simplify_polygon(rings: list, tolerance: float) -> list:
    """Each ring simplified, the tolerance eased 1 % at a time until it stays a ring."""
    result = []
    for ring in rings:
        if len(ring) < 4:
            result.append(ring)
            continue
        ring_tolerance = tolerance
        simple = _simplify_line(ring, ring_tolerance)
        while not _valid_ring(simple) and ring_tolerance >= sys.float_info.epsilon:
            ring_tolerance -= ring_tolerance * 0.01
            simple = _simplify_line(ring, ring_tolerance)
        if not _valid_ring(simple):
            result.append(ring)
            continue
        if simple[-1][0] != simple[0][0] or simple[-1][1] != simple[0][1]:
            simple.append(simple[0])
        result.append(simple)
    return result


def _valid_ring(ring: list) -> bool:
    if len(ring) < 3:
        return False
    return not (len(ring) == 3 and ring[2][0] == ring[0][0] and ring[2][1] == ring[0][1])


# -- smooth: turf's bezierSpline for lines, polygonSmooth for areas ----------------------


def _bezier_spline(coordinates: list, resolution: int = 10000, sharpness: float = 0.85) -> dict | None:
    points = [(point[0], point[1]) for point in coordinates]
    if len(points) < 2:
        return None
    centers = [((p1[0] + p2[0]) / 2, (p1[1] + p2[1]) / 2) for p1, p2 in zip(points, points[1:])]
    controls = [(points[0], points[0])]
    for i in range(len(centers) - 1):
        dx = points[i + 1][0] - (centers[i][0] + centers[i + 1][0]) / 2
        dy = points[i + 1][1] - (centers[i][1] + centers[i + 1][1]) / 2
        controls.append(
            (
                (
                    (1 - sharpness) * points[i + 1][0] + sharpness * (centers[i][0] + dx),
                    (1 - sharpness) * points[i + 1][1] + sharpness * (centers[i][1] + dy),
                ),
                (
                    (1 - sharpness) * points[i + 1][0] + sharpness * (centers[i + 1][0] + dx),
                    (1 - sharpness) * points[i + 1][1] + sharpness * (centers[i + 1][1] + dy),
                ),
            )
        )
    controls.append((points[-1], points[-1]))

    def position(time: float):
        t = max(time, 0)
        if t > resolution:
            t = resolution - 1
        t2 = t / resolution
        if t2 >= 1:
            return points[-1]
        n = math.floor((len(points) - 1) * t2)
        t1 = (len(points) - 1) * t2 - n
        p1, c1, c2, p2 = points[n], controls[n][1], controls[n + 1][0], points[n + 1]
        b = (t1 * t1 * t1, 3 * t1 * t1 * (1 - t1), 3 * t1 * (1 - t1) * (1 - t1), (1 - t1) * (1 - t1) * (1 - t1))
        return (
            p2[0] * b[0] + c2[0] * b[1] + c1[0] * b[2] + p1[0] * b[3],
            p2[1] * b[0] + c2[1] * b[1] + c1[1] * b[2] + p1[1] * b[3],
        )

    line = []
    for time in [*range(0, resolution, 10), resolution]:
        if math.floor(time / 100) % 2 == 0:
            line.append(list(position(time)))
    return {"type": "LineString", "coordinates": line}


def _polygon_smooth(rings: list, iterations: int) -> dict:
    """Each ring's every edge replaced by its quarter points, ``iterations`` times."""
    for _iteration in range(iterations):
        smoothed = []
        for ring in rings:
            out = []
            for p0, p1 in zip(ring, ring[1:]):
                out.append([0.75 * p0[0] + 0.25 * p1[0], 0.75 * p0[1] + 0.25 * p1[1]])
                out.append([0.25 * p0[0] + 0.75 * p1[0], 0.25 * p0[1] + 0.75 * p1[1]])
            out.append(out[0] if out else [])
            smoothed.append(out)
        rings = smoothed
    return {"type": "Polygon", "coordinates": rings}
