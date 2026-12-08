"""ORBAT Mapper's measurements behind the scenes (composables/maplibreMeasurement.ts and
geo/utils.ts): lengths and areas written in the unit chosen, the range circle drawn while
a length is measured, segment midpoints and great-circle sampling."""

from __future__ import annotations

import math

# Qt-free, like this module; turf's area lives there with the other geometry figures.
from plugin.editor.feature_stats import _polygon_area
from plugin.scenario.exports import _js_number, _to_fixed
from plugin.timeline.projection import EARTH_RADIUS_KM, sphere_along, sphere_length

UNITS = (("metric", "Metric"), ("imperial", "Imperial"), ("nautical", "Nautical"))
#: Segments shorter than this are one point (isZeroLengthSegment).
ZERO_LENGTH_M = 0.01
GEODESIC_SAMPLE_M = 100_000
MAX_GEODESIC_SAMPLES = 256
CIRCLE_STEPS = 128
EARTH_RADIUS_KM_PER_DEGREE = math.pi / 180 * 6371
MERCATOR_MAX_LATITUDE = 85.05112878


def _round2(value: float) -> str:
    return _js_number(math.floor(value * 100 + 0.5) / 100)


def format_length(metres: float, unit: str = "metric") -> str:
    """formatLength: metres and kilometres, miles and feet, or nautical miles."""
    if unit == "imperial":
        miles = metres * 0.000621371192
        return f"{_to_fixed(miles, 2)} mi" if miles > 0.1 else f"{_to_fixed(miles * 5280, 2)} ft"
    if unit == "nautical":
        nautical = metres * 0.000539956803
        return f"{_to_fixed(nautical, 2 if nautical > 0.1 else 3)} nm"
    return f"{_round2(metres / 1000)} km" if metres > 100 else f"{_round2(metres)} m"


def format_area(square_metres: float, unit: str = "metric") -> str:
    """formatArea: square metres and kilometres, miles and feet, or nautical miles."""
    if unit == "imperial":
        square_miles = square_metres * 0.0000003861021585424458
        if square_miles > 0.1:
            return f"{_to_fixed(square_miles, 2)} mi²"
        return f"{_to_fixed(square_metres * 10.7639104167097, 2)} ft²"
    if unit == "nautical":
        square_nautical = square_metres * 0.0000003599999999999999
        if square_nautical > 0.1:
            return f"{_to_fixed(square_nautical, 2)} nm²"
        return f"{_to_fixed(square_metres * 10.7639104167097, 2)} ft²"
    if square_metres > 10000:
        return f"{_round2(square_metres / 1000000)} km²"
    return f"{_round2(square_metres)} m²"


def distance_m(a: list, b: list) -> float:
    """turf's distance, in metres."""
    return sphere_length([a, b]) * 1000


def is_zero_length(a: list, b: list) -> bool:
    return distance_m(a, b) <= ZERO_LENGTH_M


def line_length_m(coordinates: list) -> float:
    return sphere_length(coordinates) * 1000 if len(coordinates) >= 2 else 0.0


def ring_area_m2(ring: list) -> float:
    """turf's area of one closed ring."""
    return _polygon_area([ring])


def wrap_longitude(longitude: float) -> float:
    wrapped = math.fmod(math.fmod(longitude + 180, 360) + 360, 360) - 180
    if wrapped == -180 and longitude > 0:
        wrapped = 180
    return wrapped


def unwrap_longitude(reference: float, longitude: float) -> float:
    """unwrapLongitude: the copy of ``longitude`` nearest ``reference``."""
    wrapped = wrap_longitude(longitude)
    return wrapped + round((reference - wrapped) / 360) * 360


def unwrap_position(reference: list, position: list) -> list:
    return [unwrap_longitude(reference[0], position[0]), position[1]]


def unwind(coordinates: list) -> list:
    """unwindCoordinates: each longitude the copy nearest the one before."""
    if len(coordinates) <= 1:
        return [list(each) for each in coordinates]
    result = [list(coordinates[0])]
    for each in coordinates[1:]:
        result.append([unwrap_longitude(result[-1][0], each[0]), *each[1:]])
    return result


def normalize_path(coordinates: list) -> list:
    """normalizePathCoordinates: a point within a centimetre of the one before is dropped."""
    normalized: list = []
    for each in coordinates:
        if normalized and is_zero_length(normalized[-1], each):
            continue
        normalized.append(each)
    return normalized


def previous_distinct_vertex(coordinates: list, before: int) -> list | None:
    """getPreviousDistinctVertex: the last vertex before ``before`` not on top of it."""
    if before >= len(coordinates):
        return None
    vertex = coordinates[before]
    for index in range(before - 1, -1, -1):
        if not is_zero_length(coordinates[index], vertex):
            return coordinates[index]
    return None


def close_ring(coordinates: list) -> list:
    """closeRing: the first point again at the end unless it is there already."""
    if not coordinates:
        return coordinates
    if len(coordinates) > 1 and is_zero_length(coordinates[0], coordinates[-1]):
        return coordinates
    return [*coordinates, list(coordinates[0])]


def destination(origin: list, distance_km: float, bearing: float) -> list:
    """turf's destination on the sphere: from ``origin`` along ``bearing`` (degrees
    clockwise from north) for ``distance_km``."""
    lon1, lat1 = math.radians(origin[0]), math.radians(origin[1])
    angle = math.radians(bearing)
    radians = distance_km / EARTH_RADIUS_KM
    lat2 = math.asin(math.sin(lat1) * math.cos(radians) + math.cos(lat1) * math.sin(radians) * math.cos(angle))
    lon2 = lon1 + math.atan2(
        math.sin(angle) * math.sin(radians) * math.cos(lat1), math.cos(radians) - math.sin(lat1) * math.sin(lat2)
    )
    return [math.degrees(lon2), math.degrees(lat2)]


def geodesic_circle(center: list, radius_km: float, steps: int = CIRCLE_STEPS) -> tuple[str, list]:
    """geodesicCircleGeometry: ("Polygon", the closed ring) as turf's circle draws it, or
    ("LineString", the unwound outline) for a circle enclosing a pole, which no single
    ring of longitudes between -180 and 180 can hold."""
    to_north = (90 - center[1]) * EARTH_RADIUS_KM_PER_DEGREE
    to_south = (90 + center[1]) * EARTH_RADIUS_KM_PER_DEGREE
    if radius_km < to_north and radius_km < to_south:
        ring = [destination(center, radius_km, index * -360 / steps) for index in range(steps)]
        ring.append(list(ring[0]))
        return "Polygon", ring
    raw = [destination(center, radius_km, index * 360 / steps) for index in range(steps + 1)]
    return "LineString", unwind(raw)


def great_circle_points(start: list, end: list) -> list:
    """sampleGeodesicCoordinates: the great circle from ``start`` to ``end`` sampled
    about every 100 km (up to 256 points), the longitudes unwound; two points when
    the leg is shorter than that."""
    wrapped_start = [wrap_longitude(start[0]), start[1]]
    wrapped_end = [wrap_longitude(end[0]), end[1]]
    length_km = sphere_length([wrapped_start, wrapped_end])
    if length_km * 1000 <= GEODESIC_SAMPLE_M:
        return [list(start), list(end)]
    count = min(max(2, math.ceil(length_km * 1000 / GEODESIC_SAMPLE_M)), MAX_GEODESIC_SAMPLES)
    points = [list(start)]
    for index in range(1, count - 1):
        along = sphere_along([wrapped_start, wrapped_end], length_km * index / (count - 1))
        points.append([unwrap_longitude(points[-1][0], along[0]), along[1]])
    points.append(list(end))
    return unwind(points)


def densify(coordinates: list) -> list:
    """densifyLineCoordinates: every leg sampled along its great circle."""
    if len(coordinates) < 2:
        return list(coordinates)
    result = [list(coordinates[0])]
    for index in range(len(coordinates) - 1):
        result.extend(great_circle_points(coordinates[index], coordinates[index + 1])[1:])
    return result


def midpoint(a: list, b: list) -> list:
    return [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2]


def great_circle_midpoint(a: list, b: list) -> list:
    arc = great_circle_points(a, b)
    return midpoint(a, b) if len(arc) <= 2 else arc[len(arc) // 2]


def _mercator_y(latitude: float) -> float:
    clamped = max(-MERCATOR_MAX_LATITUDE, min(MERCATOR_MAX_LATITUDE, latitude))
    return math.log(math.tan(math.pi / 4 + math.radians(clamped) / 2))


def _mercator_latitude(y: float) -> float:
    return math.degrees(math.atan(math.exp(y)) * 2 - math.pi / 2)


def mercator_midpoint(a: list, b: list) -> list:
    """mercatorMidpoint: halfway on the screen of a Mercator map."""
    end = unwrap_position(a, b)
    return [(a[0] + end[0]) / 2, _mercator_latitude((_mercator_y(a[1]) + _mercator_y(end[1])) / 2)]


def range_circle_endpoints(vertices: list, pointer: list | None) -> tuple[list, list] | None:
    """getRangeCircleEndpoints: the circle's centre and a point on it while a length is
    drawn: the last vertex to the pointer, or the leg before when the pointer sits on
    the last vertex."""
    if not vertices:
        return None
    last = vertices[-1]
    previous = previous_distinct_vertex(vertices, len(vertices) - 1)
    if pointer is None:
        return (previous, last) if previous else None
    if previous and is_zero_length(last, pointer):
        return previous, last
    return None if is_zero_length(last, pointer) else (last, pointer)
