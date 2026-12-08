"""ORBAT Mapper's reference grid behind the scenes (lib/grid: mgrs.ts, latLong.ts,
labels.ts, projected.ts, appearance.ts): the MGRS lattice of the zones on screen at the
interval the zoom allows, or a latitude and longitude graticule, as lines to draw and
labels along the map's bottom and left edges, the 100 km squares and the grid zones.

A ``view`` is what the map gives: ``width`` and ``height`` in pixels,
``to_lonlat(x, y)`` for a pixel and ``to_pixel(lon, lat)`` for a position, each None
where the map has no such place.
"""

from __future__ import annotations

import math
from functools import cache, lru_cache
from typing import Protocol

from plugin.scenario import utm

MGRS_INTERVALS = (100, 1_000, 10_000, 100_000)
MAX_MGRS_LINES = 500
MAX_LATLONG_LINES = 2_000
MGRS_ZONE_CELL_METERS = 100_000
DETAIL_ENTER_PX, DETAIL_EXIT_PX, DETAIL_INITIAL_PX = 12, 8, 10
LATITUDE_BANDS = "CDEFGHJKLMNPQRSTUVWX"
MGRS_MIN_CELL_PIXELS = {100: 28, 1_000: 40, 10_000: 20, 100_000: 18}
MIN_VISIBLE_CELL_PX = 24
LABEL_LINE_SEGMENTS = 48
BISECT_STEPS = 18
WEB_MERCATOR_MAX_LATITUDE = 85.05112878
MAJOR_EVERY = 5
#: GRID_LABEL_METRICS: what the collision boxes are laid out with.
LABEL_FONT_PX, LABEL_LINE_HEIGHT_PX, LABEL_CHAR_WIDTH_PX, LABEL_PADDING_PX = 12, 16, 7, 6
LABEL_EDGE_OFFSET_PX, LABEL_BASELINE_OFFSET_PX, LABEL_ZONE_INSET_PX = 4, 2, 4
SUBDIVISION_OPACITY_RATIO = 0.24 / 0.52
MAJOR_STROKE_FACTOR = 1.25


class View(Protocol):
    width: float
    height: float

    def to_lonlat(self, x: float, y: float) -> tuple[float, float] | None: ...

    def to_pixel(self, lon: float, lat: float) -> tuple[float, float] | None: ...


# -- shared helpers -------------------------------------------------------------------


def clamp_mercator_latitude(latitude: float) -> float:
    return max(-WEB_MERCATOR_MAX_LATITUDE, min(WEB_MERCATOR_MAX_LATITUDE, latitude))


def wrap_longitude(longitude: float) -> float:
    wrapped = math.fmod(math.fmod(longitude + 180, 360) + 360, 360) - 180
    if wrapped == -180 and longitude > 0:
        wrapped = 180
    return wrapped


def unwrap_longitude(reference: float, longitude: float) -> float:
    wrapped = wrap_longitude(longitude)
    return wrapped + round((reference - wrapped) / 360) * 360


def is_major_index(index: int) -> bool:
    return index % MAJOR_EVERY == 0


def subdivision_opacity(opacity: float) -> float:
    return opacity * SUBDIVISION_OPACITY_RATIO


def viewport_center(view: View) -> tuple[float, float] | None:
    if view.width <= 0 or view.height <= 0:
        return None
    center = view.to_lonlat(view.width / 2, view.height / 2)
    if center is None or not all(math.isfinite(value) for value in center):
        return None
    return center


def viewport_sample_pixels(width: float, height: float) -> list[tuple[float, float]]:
    """Corners, edge midpoints and the centre."""
    return [
        (0, 0),
        (width / 2, 0),
        (width, 0),
        (width, height / 2),
        (width, height),
        (width / 2, height),
        (0, height),
        (0, height / 2),
        (width / 2, height / 2),
    ]


def grid_resolution(view: View, crs: dict) -> float | None:
    """gridResolutionForAdapter: the zone's metres in one pixel at the centre."""
    if view.width <= 1 or view.height <= 1:
        return None
    center = view.to_lonlat(view.width / 2, view.height / 2)
    adjacent = view.to_lonlat(view.width / 2 + 1, view.height / 2)
    if center is None or adjacent is None:
        return None
    try:
        a = utm.project_to_grid(crs, *center)
        b = utm.project_to_grid(crs, *adjacent)
    except ValueError:
        return None
    value = math.hypot(b[0] - a[0], b[1] - a[1])
    return value if math.isfinite(value) and value > 0 else None


# -- labels ----------------------------------------------------------------------------


def edge_intersection(
    coordinates: list, view: View, edge: str, width: float, height: float
) -> tuple[float, float] | None:
    """gridEdgeIntersection: where a line crosses the bottom or left edge, on screen."""
    previous = view.to_pixel(*coordinates[0]) if coordinates else None
    for coordinate in coordinates[1:]:
        current = view.to_pixel(*coordinate)
        before, previous = previous, current
        if before is None or current is None:
            continue
        av = before[1] - height if edge == "bottom" else before[0]
        bv = current[1] - height if edge == "bottom" else current[0]
        if av == bv or av * bv > 0:
            continue
        ratio = av / (av - bv)
        x = before[0] + (current[0] - before[0]) * ratio
        y = before[1] + (current[1] - before[1]) * ratio
        if 0 <= x <= width and 0 <= y <= height:
            return x, y
    return None


def _label_box(label: dict) -> tuple[float, float, float, float]:
    width = len(label["text"]) * LABEL_CHAR_WIDTH_PX + LABEL_PADDING_PX
    height = LABEL_LINE_HEIGHT_PX
    x, y = label["pixel"]
    if label["anchor"] == "bottom":
        return x - width / 2, y - height, x + width / 2, y
    if label["anchor"] == "zone":
        return x, y - height, x + width, y
    return x, y - height / 2, x + width, y + height / 2


def resolve_label_collisions(candidates: list[dict]) -> list[dict]:
    """resolveGridLabelCollisions: the higher priority wins a spot, ids settle ties."""
    accepted = []
    boxes = []
    for candidate in sorted(candidates, key=lambda label: (-label["priority"], label["id"])):
        box = _label_box(candidate)
        if any(box[0] < other[2] and box[2] > other[0] and box[1] < other[3] and box[3] > other[1] for other in boxes):
            continue
        accepted.append(candidate)
        boxes.append(box)
    return accepted


# -- MGRS ------------------------------------------------------------------------------


def mgrs_reference_digits(value: float, spacing: int) -> str | None:
    precision = {10_000: 1, 1_000: 2, 100: 3}.get(spacing)
    if not precision:
        return None
    within = (round(value) % 100_000 + 100_000) % 100_000
    return str(math.floor(within / spacing)).rjust(precision, "0")


def mgrs_visible_spacing(configured: int, resolution: float | None) -> int:
    """mgrsVisibleSpacing: the interval, coarsened tenfold until its cells are wide
    enough on screen."""
    if not resolution or resolution <= 0:
        return configured
    spacing = configured
    while spacing < 100_000:
        if spacing / resolution >= MGRS_MIN_CELL_PIXELS[spacing]:
            break
        spacing *= 10
    return spacing


def resolve_mgrs_level(view: View, crs: dict, previous: str | None) -> str:
    """resolveMgrsPortrayalLevel: detail once a 100 km cell spans 12 px, overview again
    under 8, so the level does not flicker at the edge."""
    resolution = grid_resolution(view, crs)
    cell_pixels = MGRS_ZONE_CELL_METERS / resolution if resolution else 0
    if previous == "overview":
        return "detail" if cell_pixels >= DETAIL_ENTER_PX else "overview"
    if previous == "detail":
        return "overview" if cell_pixels < DETAIL_EXIT_PX else "detail"
    return "detail" if cell_pixels >= DETAIL_INITIAL_PX else "overview"


def _longitude_zones(band: str) -> list[tuple[int, float, float]]:
    zones = [(index + 1, -180 + index * 6, -174 + index * 6) for index in range(60)]
    if band == "V":
        return [
            (z, w, 3 if z == 31 else e) if z == 31 else (z, 3 if z == 32 else w, 12 if z == 32 else e)
            for z, w, e in zones
        ]
    if band == "X":
        exceptions = {31: (None, 9), 33: (9, 21), 35: (21, 33), 37: (33, 42)}
        result = []
        for zone, west, east in zones:
            if zone in (32, 34, 36):
                continue
            if zone in exceptions:
                new_west, new_east = exceptions[zone]
                result.append((zone, west if new_west is None else new_west, new_east))
            else:
                result.append((zone, west, east))
        return result
    return zones


@lru_cache(maxsize=1)
def mgrs_zone_bounds() -> tuple[dict, ...]:
    """mgrsZoneBounds: every grid zone designation's box, the UTM exceptions and the
    four polar UPS zones included."""
    zones = []
    for band_index, band in enumerate(LATITUDE_BANDS):
        south = -80 + band_index * 8
        north = 84 if band == "X" else south + 8
        for zone, west, east in _longitude_zones(band):
            zones.append({"designation": f"{zone}{band}", "west": west, "east": east, "south": south, "north": north})
    zones += [
        {"designation": "A", "west": -180, "east": 0, "south": -90, "north": -80},
        {"designation": "B", "west": 0, "east": 180, "south": -90, "north": -80},
        {"designation": "Y", "west": -180, "east": 0, "south": 84, "north": 90},
        {"designation": "Z", "west": 0, "east": 180, "south": 84, "north": 90},
    ]
    return tuple(zones)


@cache
def _zone_by_designation(designation: str) -> dict | None:
    return next((zone for zone in mgrs_zone_bounds() if zone["designation"] == designation), None)


def zone_edge_segments(zone: dict) -> list[list[list[float]]]:
    south, north = clamp_mercator_latitude(zone["south"]), clamp_mercator_latitude(zone["north"])
    west, east = zone["west"], zone["east"]
    return [
        [[west, south], [east, south]],
        [[east, south], [east, north]],
        [[east, north], [west, north]],
        [[west, north], [west, south]],
    ]


def collect_zone_edges(zones: list[dict]) -> list[tuple[str, list]]:
    """Each boundary once, though two zones share it."""
    collected = []
    keys = set()
    for zone in zones:
        for a, b in zone_edge_segments(zone):
            ordered = [a, b] if a[0] < b[0] or (a[0] == b[0] and a[1] <= b[1]) else [b, a]
            key = ":".join(str(value) for point in ordered for value in point)
            if key in keys:
                continue
            keys.add(key)
            collected.append((key, ordered))
    return collected


def mgrs_designation(lon: float, lat: float) -> str | None:
    forward = utm.mgrs_forward(lon, lat)
    return forward[0] if forward else None


def active_mgrs_definition(position: tuple[float, float], interval: int) -> dict | None:
    designation = mgrs_designation(*position)
    if not designation:
        return None
    return {"crs": utm.select_grid_crs(*position), "designation": designation, "interval": interval}


def _in_zone(zone: dict, lon: float, lat: float) -> bool:
    lon = wrap_longitude(lon)
    return zone["west"] <= lon < zone["east"] and zone["south"] <= lat < zone["north"]


def _projection_limits(crs: dict) -> tuple[float, float, float, float]:
    if crs["kind"] == "utm":
        return 100_000, 900_000, 0, 10_000_000
    return 800_000, 3_200_000, 800_000, 3_200_000


def _definition_key(definition: dict) -> str:
    crs = definition["crs"]
    tail = f"{crs['zone']}:{crs['hemisphere']}" if crs["kind"] == "utm" else crs["hemisphere"]
    return f"{definition['designation']}:{crs['kind']}:{tail}"


_zone_envelopes: dict[str, tuple[float, float, float, float]] = {}


def projected_zone_envelope(definition: dict) -> tuple[float, float, float, float]:
    """projectedZoneEnvelope: the zone's box in its own metres, its edges sampled."""
    key = _definition_key(definition)
    if key in _zone_envelopes:
        return _zone_envelopes[key]
    limits = _projection_limits(definition["crs"])
    zone = _zone_by_designation(definition["designation"])
    if zone is None:
        return limits
    west, east = zone["west"], zone["east"]
    south, north = clamp_mercator_latitude(zone["south"]), clamp_mercator_latitude(zone["north"])
    min_x = min_y = math.inf
    max_x = max_y = -math.inf
    for index in range(17):
        ratio = index / 16
        lon = west + (east - west) * ratio
        lat = south + (north - south) * ratio
        for coordinate in ((lon, south), (lon, north), (west, lat), (east, lat)):
            try:
                x, y = utm.project_to_grid(definition["crs"], *coordinate)
            except ValueError:
                continue
            min_x, max_x, min_y, max_y = min(min_x, x), max(max_x, x), min(min_y, y), max(max_y, y)
    if not math.isfinite(min_x):
        return limits
    envelope = (max(limits[0], min_x), min(limits[1], max_x), max(limits[2], min_y), min(limits[3], max_y))
    _zone_envelopes[key] = envelope
    return envelope


_square_labels: dict[str, list[dict]] = {}


def mgrs_square_labels(definition: dict) -> list[dict]:
    """mgrsSquareLabelData: every 100 km square of a zone with its identifier, its
    south-west corner and its centre."""
    key = _definition_key(definition)
    if key in _square_labels:
        return _square_labels[key]
    envelope = projected_zone_envelope(definition)
    limits = _projection_limits(definition["crs"])
    min_x = max(limits[0], math.floor(envelope[0] / 100_000) * 100_000)
    max_x = min(limits[1], math.ceil(envelope[1] / 100_000) * 100_000)
    min_y = max(limits[2], math.floor(envelope[2] / 100_000) * 100_000)
    max_y = min(limits[3], math.ceil(envelope[3] / 100_000) * 100_000)
    squares = []
    for x in range(int(min_x), int(max_x), 100_000):
        for y in range(int(min_y), int(max_y), 100_000):
            try:
                center = utm.unproject_from_grid(definition["crs"], x + 50_000, y + 50_000)
                reference = utm.mgrs_forward(*center)
                if not reference or reference[0] != definition["designation"]:
                    continue
                southwest = utm.unproject_from_grid(definition["crs"], x, y)
            except ValueError:
                continue
            squares.append(
                {
                    "id": f"mgrs-square-{definition['designation']}-{x}-{y}",
                    "designation": reference[0],
                    "identifier": reference[1],
                    "center": center,
                    "southwest": southwest,
                    "easting": x,
                    "northing": y,
                }
            )
    _square_labels[key] = squares
    return squares


def _clipped_grid_line(
    definition: dict, start: tuple[float, float], end: tuple[float, float], spacing: float
) -> list[list]:
    """clippedGridLine: the runs of a projected line that stay inside the zone, the ends
    found by bisection."""
    crs = definition["crs"]
    zone = _zone_by_designation(definition["designation"])
    length = math.hypot(end[0] - start[0], end[1] - start[1])
    count = max(8, min(512, math.ceil(length / max(500, spacing * 5))))
    unproject = utm.unproject_from_grid

    def lerp(a, b, ratio):
        return a[0] + (b[0] - a[0]) * ratio, a[1] + (b[1] - a[1]) * ratio

    def valid(coordinate) -> bool:
        return zone is not None and _in_zone(zone, *coordinate)

    def boundary(valid_point, invalid_point):
        for _ in range(BISECT_STEPS):
            middle = lerp(valid_point, invalid_point, 0.5)
            if valid(unproject(crs, *middle)):
                valid_point = middle
            else:
                invalid_point = middle
        return list(unproject(crs, *valid_point))

    samples = []
    for index in range(count + 1):
        point = lerp(start, end, index / count)
        coordinate = unproject(crs, *point)
        samples.append((point, coordinate, valid(coordinate)))
    segments = []
    current: list = []
    for index, (point, coordinate, is_valid) in enumerate(samples):
        previous = samples[index - 1] if index else None
        if is_valid:
            if previous and not previous[2]:
                current.append(boundary(point, previous[0]))
            current.append(list(coordinate))
        elif previous and previous[2]:
            current.append(boundary(previous[0], point))
            if len(current) >= 2:
                segments.append(current)
            current = []
    if len(current) >= 2:
        segments.append(current)
    return segments


def _viewport_envelope(view: View) -> dict | None:
    if view.width <= 0 or view.height <= 0:
        return None
    center = viewport_center(view)
    if center is None:
        return None
    coordinates = [view.to_lonlat(x, y) for x, y in viewport_sample_pixels(view.width, view.height)]
    coordinates = [each for each in coordinates if each]
    if not coordinates:
        return None
    longitudes = [unwrap_longitude(center[0], each[0]) for each in coordinates]
    west, east = min(longitudes), max(longitudes)
    if east - west > 360:
        west, east = center[0] - 180, center[0] + 180
    return {
        "width": view.width,
        "height": view.height,
        "center": center,
        "west": west,
        "east": east,
        "south": clamp_mercator_latitude(min(each[1] for each in coordinates)),
        "north": clamp_mercator_latitude(max(each[1] for each in coordinates)),
    }


def _visible_mgrs_zones(envelope: dict) -> list[dict]:
    visible = []
    for zone in mgrs_zone_bounds():
        if zone["north"] <= envelope["south"] or zone["south"] >= envelope["north"]:
            continue
        midpoint = (zone["west"] + zone["east"]) / 2
        nearest = round((envelope["center"][0] - midpoint) / 360)
        for copy in (nearest - 1, nearest, nearest + 1):
            west, east = zone["west"] + copy * 360, zone["east"] + copy * 360
            if east <= envelope["west"] or west >= envelope["east"]:
                continue
            visible.append({**zone, "west": west, "east": east, "copy": copy})
    return visible


def _detail_definitions(view: View, active: dict) -> list[dict]:
    envelope = _viewport_envelope(view)
    if envelope is None:
        return [active]
    definitions = {active["designation"]: active}
    for zone in _visible_mgrs_zones(envelope):
        if zone["designation"] in definitions:
            continue
        longitude = wrap_longitude((zone["west"] + zone["east"]) / 2)
        latitude = (clamp_mercator_latitude(zone["south"]) + clamp_mercator_latitude(zone["north"])) / 2
        definitions[zone["designation"]] = {
            "crs": utm.select_grid_crs(longitude, latitude),
            "designation": zone["designation"],
            "interval": active["interval"],
        }
    return list(definitions.values())


def _build_detailed_mgrs(view: View, definition: dict, rendered_spacing: int | None = None) -> dict | None:
    """buildDetailedMgrsGridPortrayal: one zone's lattice at the visible spacing, with
    the edge digits and the 100 km square names."""
    if definition["crs"]["kind"] != "utm":
        return None
    width, height = view.width, view.height
    if width <= 0 or height <= 0:
        return None
    samples = [view.to_lonlat(x, y) for x, y in viewport_sample_pixels(width, height)]
    samples = [each for each in samples if each]
    if not samples:
        return None
    try:
        projected = [utm.project_to_grid(definition["crs"], *each) for each in samples]
    except ValueError:
        return None
    limits = projected_zone_envelope(definition)
    min_x = max(limits[0], min(point[0] for point in projected))
    max_x = min(limits[1], max(point[0] for point in projected))
    min_y = max(limits[2], min(point[1] for point in projected))
    max_y = min(limits[3], max(point[1] for point in projected))
    resolution = grid_resolution(view, definition["crs"])
    empty = {
        "features": [],
        "labels": [],
        "spacing": definition["interval"],
        "level": "detail",
        "active": definition,
        "definitions": [definition],
    }
    if not resolution or min_x > max_x or min_y > max_y:
        return empty
    spacing = rendered_spacing or mgrs_visible_spacing(definition["interval"], resolution)
    first_x, last_x = math.floor(min_x / spacing), math.ceil(max_x / spacing)
    first_y, last_y = math.floor(min_y / spacing), math.ceil(max_y / spacing)
    if last_x - first_x + last_y - first_y > MAX_MGRS_LINES:
        return None
    features = []
    candidates = []
    for index in range(first_x, last_x + 1):
        easting = index * spacing
        digits = mgrs_reference_digits(easting, spacing)
        segments = _clipped_grid_line(definition, (easting, min_y), (easting, max_y), spacing)
        features += [(segment, easting % 100_000 == 0) for segment in segments]
        if digits:
            pixel = next(
                (each for each in (edge_intersection(s, view, "bottom", width, height) for s in segments) if each), None
            )
            if pixel:
                candidates.append(
                    {
                        "id": f"mgrs-{definition['designation']}-label-x-{index}",
                        "text": digits,
                        "pixel": pixel,
                        "anchor": "bottom",
                        "priority": spacing,
                    }
                )
    for index in range(first_y, last_y + 1):
        northing = index * spacing
        digits = mgrs_reference_digits(northing, spacing)
        segments = _clipped_grid_line(definition, (min_x, northing), (max_x, northing), spacing)
        features += [(segment, northing % 100_000 == 0) for segment in segments]
        if digits:
            pixel = next(
                (each for each in (edge_intersection(s, view, "left", width, height) for s in segments) if each), None
            )
            if pixel:
                candidates.append(
                    {
                        "id": f"mgrs-{definition['designation']}-label-y-{index}",
                        "text": digits,
                        "pixel": pixel,
                        "anchor": "left",
                        "priority": spacing,
                    }
                )
    for square in mgrs_square_labels(definition):
        if square["easting"] + 100_000 < min_x or square["easting"] > max_x:
            continue
        if square["northing"] + 100_000 < min_y or square["northing"] > max_y:
            continue
        corner = view.to_pixel(*square["southwest"])
        center = view.to_pixel(*square["center"])
        if corner is None or center is None:
            continue
        length = math.hypot(center[0] - corner[0], center[1] - corner[1]) or 1
        pixel = (corner[0] + (center[0] - corner[0]) / length * 7, corner[1] + (center[1] - corner[1]) / length * 7)
        if not (0 <= pixel[0] <= width and 0 <= pixel[1] <= height):
            continue
        candidates.append(
            {
                "id": f"mgrs-{definition['designation']}-{square['id']}",
                "text": f"{square['designation']} {square['identifier']}",
                "pixel": pixel,
                "anchor": "square",
                "priority": 1_000_000_000,
            }
        )
    return {**empty, "features": features, "labels": resolve_label_collisions(candidates), "spacing": spacing}


def _clip_polygon_edge(polygon: list, inside, intersect) -> list:
    output = []
    for index, current in enumerate(polygon):
        previous = polygon[index - 1]
        current_inside, previous_inside = inside(current), inside(previous)
        if current_inside != previous_inside:
            output.append(intersect(previous, current))
        if current_inside:
            output.append(current)
    return output


def _clip_screen_polygon(polygon: list, width: float, height: float) -> list:
    def at_x(x):
        return lambda a, b: (x, a[1] + (b[1] - a[1]) * (0 if b[0] == a[0] else (x - a[0]) / (b[0] - a[0])))

    def at_y(y):
        return lambda a, b: (a[0] + (b[0] - a[0]) * (0 if b[1] == a[1] else (y - a[1]) / (b[1] - a[1])), y)

    clipped = _clip_polygon_edge(polygon, lambda p: p[0] >= 0, at_x(0))
    clipped = _clip_polygon_edge(clipped, lambda p: p[0] <= width, at_x(width))
    clipped = _clip_polygon_edge(clipped, lambda p: p[1] >= 0, at_y(0))
    return _clip_polygon_edge(clipped, lambda p: p[1] <= height, at_y(height))


def _zone_label_pixel(view: View, zone: dict, width: float, height: float) -> tuple[float, float] | None:
    """zoneLabelPixel: the lower-left corner of the zone's box as far as it shows."""
    edges = zone_edge_segments(zone)
    polygon = [view.to_pixel(*coordinate) for coordinate in (edges[0][0], edges[0][1], edges[2][0], edges[2][1])]
    if any(pixel is None for pixel in polygon):
        return None
    clipped = _clip_screen_polygon(polygon, width, height)
    if not clipped:
        return None
    min_x, max_x = min(p[0] for p in clipped), max(p[0] for p in clipped)
    min_y, max_y = min(p[1] for p in clipped), max(p[1] for p in clipped)
    span_x, span_y = max(1, max_x - min_x), max(1, max_y - min_y)
    return sorted(clipped, key=lambda p: ((p[0] - min_x) / span_x + (max_y - p[1]) / span_y, p[0], -p[1]))[0]


def _build_mgrs_overview(view: View) -> dict | None:
    envelope = _viewport_envelope(view)
    if envelope is None:
        return None
    zones = _visible_mgrs_zones(envelope)
    features = [(coordinates, True) for _key, coordinates in collect_zone_edges(zones)]
    labels = []
    for zone in zones:
        pixel = _zone_label_pixel(view, zone, envelope["width"], envelope["height"])
        if pixel:
            labels.append(
                {
                    "id": f"mgrs-zone-label-{zone['designation']}-{zone['copy']}",
                    "text": zone["designation"],
                    "pixel": pixel,
                    "anchor": "zone",
                    "priority": 1_000_000,
                }
            )
    return {
        "features": features,
        "labels": resolve_label_collisions(labels),
        "spacing": MGRS_ZONE_CELL_METERS,
        "level": "overview",
        "active": None,
        "definitions": [],
    }


def build_mgrs_portrayal(view: View, interval: int, previous_level: str | None = None) -> dict | None:
    """buildMgrsGridPortrayal: the zone outlines when zoomed out, else the lattices of
    every zone on screen at the centre zone's spacing, with the zone outlines too."""
    center = viewport_center(view)
    if center is None:
        return None
    active = active_mgrs_definition(center, interval)
    if active is None:
        return _build_mgrs_overview(view)
    level = resolve_mgrs_level(view, active["crs"], previous_level)
    if level == "detail":
        detail = _build_detailed_mgrs(view, active)
        if detail is not None:
            others = [
                _build_detailed_mgrs(view, each, detail["spacing"])
                for each in _detail_definitions(view, active)
                if each["designation"] != active["designation"]
            ]
            portrayals = [detail, *[each for each in others if each]]
            overview = _build_mgrs_overview(view) or {"features": []}
            return {
                "features": overview["features"] + [feature for each in portrayals for feature in each["features"]],
                "labels": resolve_label_collisions([label for each in portrayals for label in each["labels"]]),
                "spacing": detail["spacing"],
                "level": "detail",
                "active": active,
                "definitions": [definition for each in portrayals for definition in each["definitions"]],
            }
    return _build_mgrs_overview(view)


# -- latitude and longitude -----------------------------------------------------------


def visible_angular_interval(configured: float, degrees_per_pixel: float | None) -> float:
    """visibleAngularInterval: the interval, coarsened in 1, 2, 5 steps until its cells
    are wide enough on screen."""
    if not configured or configured <= 0:
        return 0
    if not degrees_per_pixel or degrees_per_pixel <= 0:
        return configured
    required = degrees_per_pixel * MIN_VISIBLE_CELL_PX / configured
    if required <= 1:
        return configured
    exponent = math.floor(math.log10(required))
    scaled = required / 10**exponent
    factor = 1 if scaled <= 1 else 2 if scaled <= 2 else 5 if scaled <= 5 else 10
    return configured * factor * 10**exponent


def _decimal_places(value: float) -> int:
    for places in range(9):
        if abs(value * 10**places - round(value * 10**places)) < 1e-9:
            return places
    return 8


def format_angular_reference(value: float, axis: str, spacing: float) -> str:
    normalized = wrap_longitude(value) if axis == "longitude" else value
    suffix = ("W" if normalized < 0 else "E") if axis == "longitude" else ("S" if normalized < 0 else "N")
    number = f"{abs(normalized):.{_decimal_places(spacing)}f}"
    if "." in number:
        number = number.rstrip("0").rstrip(".")
    return f"{number}°{suffix}"


def angular_resolution(view: View) -> float | None:
    center = view.to_lonlat(view.width / 2, view.height / 2)
    if center is None:
        return None
    values = []
    for dx, dy in ((1, 0), (0, 1)):
        coordinate = view.to_lonlat(view.width / 2 + dx, view.height / 2 + dy)
        if coordinate:
            values.append(math.hypot(unwrap_longitude(center[0], coordinate[0]) - center[0], coordinate[1] - center[1]))
    resolution = max(values, default=0)
    return resolution if resolution > 0 and math.isfinite(resolution) else None


def _visible_segments(view: View, coordinates: list) -> list[list]:
    """visibleSegments: the runs the map can show, split where it cannot."""
    samples = [(coordinate, view.to_pixel(*coordinate) is not None) for coordinate in coordinates]
    segments = []
    current: list = []

    def boundary(visible, hidden):
        accepted, rejected = visible, hidden
        for _ in range(16):
            middle = ((accepted[0] + rejected[0]) / 2, (accepted[1] + rejected[1]) / 2)
            if view.to_pixel(*middle) is not None:
                accepted = middle
            else:
                rejected = middle
        return list(accepted)

    for index, (coordinate, visible) in enumerate(samples):
        previous = samples[index - 1] if index else None
        if visible:
            if previous and not previous[1]:
                current.append(boundary(coordinate, previous[0]))
            current.append(list(coordinate))
        elif previous and previous[1]:
            current.append(boundary(previous[0], coordinate))
            if len(current) >= 2:
                segments.append(current)
            current = []
    if len(current) >= 2:
        segments.append(current)
    return segments


def split_at_antimeridian(coordinates: list) -> list[list]:
    segments = []
    current: list = []
    for coordinate in coordinates:
        normalized = [wrap_longitude(coordinate[0]), coordinate[1]]
        if current and abs(normalized[0] - current[-1][0]) > 180:
            eastward = current[-1][0] > 0
            current.append([180 if eastward else -180, coordinate[1]])
            if len(current) >= 2:
                segments.append(current)
            current = [[-180 if eastward else 180, coordinate[1]]]
        current.append(normalized)
    if len(current) >= 2:
        segments.append(current)
    return segments


def _samples_between(axis: str, value: float, minimum: float, maximum: float, count: int) -> list:
    return [
        (value, minimum + (maximum - minimum) * index / count)
        if axis == "longitude"
        else (minimum + (maximum - minimum) * index / count, value)
        for index in range(count + 1)
    ]


def _viewport_coordinates(view: View) -> list:
    """viewportCoordinates: a lattice of the screen's positions, the horizon's found
    between a shown and an unshown probe; in Mercator every probe shows."""
    steps = 10
    coordinates = []
    for row in range(steps + 1):
        for column in range(steps + 1):
            coordinate = view.to_lonlat(view.width * column / steps, view.height * row / steps)
            if coordinate:
                coordinates.append(coordinate)
    return coordinates


def _reference_edge_point(segments: list, view: View, edge: str, width: float, height: float):
    for segment in segments:
        intersection = edge_intersection(segment, view, edge, width, height)
        if intersection:
            return intersection
    pixels = [view.to_pixel(*coordinate) for segment in segments for coordinate in segment]
    pixels = [p for p in pixels if p and 0 <= p[0] <= width and 0 <= p[1] <= height]
    if not pixels:
        return None
    return sorted(pixels, key=lambda p: -p[1] if edge == "bottom" else p[0])[0]


def build_latlong_portrayal(view: View, interval: float) -> dict | None:
    """buildLatLongGridPortrayal: meridians and parallels at the visible interval, every
    fifth one major, labelled where they leave the screen at the bottom and left."""
    width, height = view.width, view.height
    coordinates = _viewport_coordinates(view)
    if not coordinates or width <= 0 or height <= 0:
        return None
    center = view.to_lonlat(width / 2, height / 2) or coordinates[0]
    longitudes = [unwrap_longitude(center[0], each[0]) for each in coordinates]
    min_longitude, max_longitude = min(longitudes), max(longitudes)
    if max_longitude - min_longitude > 360:
        min_longitude, max_longitude = center[0] - 180, center[0] + 180
    min_latitude = max(-90, min(each[1] for each in coordinates))
    max_latitude = min(90, max(each[1] for each in coordinates))
    resolution = angular_resolution(view)
    if not resolution:
        return None
    spacing = visible_angular_interval(interval, resolution)
    first_lon, last_lon = math.floor(min_longitude / spacing), math.ceil(max_longitude / spacing)
    first_lat, last_lat = math.floor(min_latitude / spacing), math.ceil(max_latitude / spacing)
    if last_lon - first_lon + last_lat - first_lat > MAX_LATLONG_LINES:
        return None
    meridian_samples = max(2, math.ceil(max_latitude - min_latitude))
    parallel_samples = max(2, math.ceil(max_longitude - min_longitude))
    features = []
    labels = []
    for index in range(first_lon, last_lon + 1):
        longitude = index * spacing
        segments = _visible_segments(
            view, _samples_between("longitude", longitude, min_latitude, max_latitude, meridian_samples)
        )
        for segment in segments:
            features += [(part, is_major_index(index)) for part in split_at_antimeridian(segment)]
        pixel = _reference_edge_point(segments, view, "bottom", width, height)
        if pixel:
            labels.append(
                {
                    "id": f"latlong-label-lon-{index}",
                    "text": format_angular_reference(longitude, "longitude", spacing),
                    "pixel": pixel,
                    "anchor": "bottom",
                    "priority": spacing,
                }
            )
    for index in range(first_lat, last_lat + 1):
        latitude = index * spacing
        if latitude < -90 or latitude > 90:
            continue
        segments = _visible_segments(
            view, _samples_between("latitude", latitude, min_longitude, max_longitude, parallel_samples)
        )
        for segment in segments:
            features += [(part, is_major_index(index)) for part in split_at_antimeridian(segment)]
        pixel = _reference_edge_point(segments, view, "left", width, height)
        if pixel and abs(latitude) < 90:
            labels.append(
                {
                    "id": f"latlong-label-lat-{index}",
                    "text": format_angular_reference(latitude, "latitude", spacing),
                    "pixel": pixel,
                    "anchor": "left",
                    "priority": spacing,
                }
            )
    return {"features": features, "labels": resolve_label_collisions(labels), "spacing": spacing}
