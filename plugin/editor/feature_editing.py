"""Reshaping and moving picked features on the map: ORBAT Mapper's MapLibre modify and
translate (maplibreDrawInteraction), as pure functions over GeoJSON geometry.

A handle is a dict of the feature's id, its kind, its path into the coordinates and its
position. "vertex" handles sit on every vertex, a ring's closing one left out; "midpoint"
handles sit halfway along every edge as the Web Mercator map draws it, and dragging one
inserts a vertex there. A rectangle has only its four corners, so it stays a box, and a
point or circle one handle at its centre. As in the web app, handles and drags work on
the feature's own geometry.
"""

from __future__ import annotations

import copy
import math
from functools import cmp_to_key

#: HANDLE_HIT_TOLERANCE_PX: how far a press may be from a handle and still grab it.
HANDLE_REACH_PX = 12
#: The handles' radii as the web app draws them.
HANDLE_RADIUS_PX = {"vertex": 6, "midpoint": 4}
#: Web Mercator's latitude limit.
MERCATOR_LAT = 85.0511287798


def is_rectangle(item: dict) -> bool:
    return (item.get("geometryMeta") or {}).get("shape") == "rectangle"


def rectangle_ring(corner, opposite) -> list[list[float]]:
    """createRectanglePolygon: a box in longitude and latitude, from the first corner round."""
    (x1, y1), (x2, y2) = corner[:2], opposite[:2]
    return [[x1, y1], [x2, y1], [x2, y2], [x1, y2], [x1, y1]]


def _wrap_longitude(longitude: float) -> float:
    wrapped = (longitude + 180) % 360 - 180
    return 180.0 if wrapped == -180 and longitude > 0 else wrapped


def unwrapped(reference, position) -> list[float]:
    """unwrapPositionRelative: the longitude moved by whole turns to within half a turn
    of the reference's, so a drag across the antimeridian stays a short one."""
    wrapped = _wrap_longitude(position[0])
    # Math.round: halves go up.
    turns = math.floor((reference[0] - wrapped) / 360 + 0.5)
    return [wrapped + turns * 360, position[1]]


def mercator_midpoint(a, b) -> list[float]:
    """getRenderedMidpoint on a flat Web Mercator map: halfway along the drawn segment."""

    def y(lat: float) -> float:
        lat = max(-MERCATOR_LAT, min(MERCATOR_LAT, lat))
        return math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))

    middle = (y(a[1]) + y(b[1])) / 2
    return [(a[0] + b[0]) / 2, math.degrees(2 * math.atan(math.exp(middle)) - math.pi / 2)]


def shape(item: dict) -> dict:
    """What Edit and Translate move: a feature's geometry, or a point symbol's place as a
    point (it has a ``position``, not a geometry)."""
    if item.get("kind") == "pointSymbol":
        return {"type": "Point", "coordinates": list(item.get("position") or [])}
    return item.get("geometry") or {}


def edit_handles(item: dict) -> list[dict]:
    """getEditHandles: vertex handles, and midpoint handles unless it is a rectangle. A
    point symbol has the one handle, where it stands."""
    geometry = shape(item)
    handles = [
        {"feature": item["id"], "kind": "vertex", "path": path, "position": vertex_at(geometry, path)}
        for path in _vertex_paths(geometry)
    ]
    if not is_rectangle(item):
        handles += [
            {"feature": item["id"], "kind": "midpoint", "path": path, "position": mercator_midpoint(a, b)}
            for path, a, b in _edges(geometry)
        ]
    return [handle for handle in handles if handle["position"] is not None]


def pick_handle(candidates: list[tuple[float, dict]]) -> dict | None:
    """getTopDrawHandle's choice among (pixel distance, handle): the nearest, but a vertex
    before a midpoint less than a pixel further, since moving a vertex is commoner than
    splitting an edge."""

    def order(first, second) -> int:
        (d1, h1), (d2, h2) = first, second
        if abs(d1 - d2) < 1 and h1["kind"] != h2["kind"]:
            return -1 if h1["kind"] == "vertex" else 1
        return (d1 > d2) - (d1 < d2)

    ranked = sorted(candidates, key=cmp_to_key(order))
    return ranked[0][1] if ranked else None


def dragged(item: dict, handle: dict, position) -> dict:
    """getDragUpdates for a handle: the feature's geometry with the handle moved."""
    geometry = shape(item)
    target = unwrapped(vertex_at(geometry, handle["path"]) or position, position)
    if handle["kind"] == "midpoint":
        return insert_vertex(geometry, handle["path"], target)
    if is_rectangle(item):
        return resize_rectangle(geometry, handle["path"], target)
    return update_vertex(geometry, handle["path"], target)


def translated(geometry: dict, start, position) -> dict:
    """getDragUpdates for a translate: every coordinate moved as far as the pointer."""
    end = unwrapped(start, position)
    dx, dy = end[0] - start[0], end[1] - start[1]
    return _map_coordinates(geometry, lambda point: [point[0] + dx, point[1] + dy])


def vertex_at(geometry: dict, path: list[int]) -> list[float] | None:
    """getVertexAtPath."""
    if geometry.get("type") == "Point":
        return geometry.get("coordinates")
    if geometry.get("type") == "GeometryCollection":
        return None
    current = geometry.get("coordinates")
    for index in path:
        if not isinstance(current, list) or index >= len(current):
            return None
        current = current[index]
    return current if isinstance(current, list) and current and isinstance(current[0], (int, float)) else None


def update_vertex(geometry: dict, path: list[int], position) -> dict:
    """updateVertexAtPath; a polygon ring's closing vertex follows its first."""
    if geometry["type"] == "Point":
        return {**geometry, "coordinates": list(position)}
    clone = copy.deepcopy(geometry)
    current = clone["coordinates"]
    for index in path[:-1]:
        current = current[index]
    current[path[-1]] = list(position)
    if clone["type"] == "Polygon":
        ring = clone["coordinates"][path[0]]
        if len(ring) > 1 and path[1] == 0:
            ring[-1] = list(position)
    elif clone["type"] == "MultiPolygon":
        ring = clone["coordinates"][path[0]][path[1]]
        if len(ring) > 1 and path[2] == 0:
            ring[-1] = list(position)
    return clone


def insert_vertex(geometry: dict, path: list[int], position) -> dict:
    """insertVertexAtPath: a new vertex where a midpoint handle was dragged to."""
    if geometry["type"] not in ("LineString", "Polygon", "MultiLineString", "MultiPolygon"):
        return update_vertex(geometry, path, position)
    clone = copy.deepcopy(geometry)
    target = clone["coordinates"]
    for index in path[:-1]:
        target = target[index]
    target.insert(path[-1], list(position))
    return clone


def resize_rectangle(geometry: dict, path: list[int], position) -> dict:
    """resizeRectangleByCorner: rebuilt from the dragged corner and the opposite one, so it
    stays a box; anything but a four-cornered ring takes a plain vertex move."""
    if geometry["type"] != "Polygon":
        return update_vertex(geometry, path, position)
    ring = geometry["coordinates"][0]
    corner = path[-1]
    if len(ring) != 5 or not 0 <= corner <= 3:
        return update_vertex(geometry, path, position)
    anchor = unwrapped(position, ring[(corner + 2) % 4])
    return {**geometry, "coordinates": [rectangle_ring(position, anchor)]}


def _vertex_paths(geometry: dict) -> list[list[int]]:
    """visitGeometryVertices: every vertex, a ring's closing one left out."""
    kind, coordinates = geometry.get("type"), geometry.get("coordinates") or []
    if kind == "Point":
        return [[]]
    if kind in ("LineString", "MultiPoint"):
        return [[index] for index in range(len(coordinates))]
    if kind == "Polygon":
        return [[ring, index] for ring, points in enumerate(coordinates) for index in range(len(points) - 1)]
    if kind == "MultiLineString":
        return [[line, index] for line, points in enumerate(coordinates) for index in range(len(points))]
    if kind == "MultiPolygon":
        return [
            [polygon, ring, index]
            for polygon, rings in enumerate(coordinates)
            for ring, points in enumerate(rings)
            for index in range(len(points) - 1)
        ]
    return []


def _edges(geometry: dict) -> list[tuple[list[int], list[float], list[float]]]:
    """visitGeometryEdges: each edge's two ends, with the path a vertex inserted on it takes."""
    kind, coordinates = geometry.get("type"), geometry.get("coordinates") or []
    if kind == "LineString":
        return [([index + 1], a, b) for index, (a, b) in enumerate(zip(coordinates, coordinates[1:]))]
    if kind in ("Polygon", "MultiLineString"):
        return [
            ([line, index + 1], a, b)
            for line, points in enumerate(coordinates)
            for index, (a, b) in enumerate(zip(points, points[1:]))
        ]
    if kind == "MultiPolygon":
        return [
            ([polygon, ring, index + 1], a, b)
            for polygon, rings in enumerate(coordinates)
            for ring, points in enumerate(rings)
            for index, (a, b) in enumerate(zip(points, points[1:]))
        ]
    return []


def _map_coordinates(geometry: dict, move) -> dict:
    if geometry.get("type") == "GeometryCollection":
        return {**geometry, "geometries": [_map_coordinates(part, move) for part in geometry.get("geometries") or []]}

    def walk(value):
        if value and isinstance(value[0], (int, float)):
            return move(value)
        return [walk(each) for each in value]

    return {**geometry, "coordinates": walk(geometry.get("coordinates") or [])}
