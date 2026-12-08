"""ORBAT Mapper's day/night terminator (geo/dayNightTerminator.ts): the parts of the
world where the sun is below the horizon at a moment, as four nested twilight bands
(civil, nautical, astronomical, night), each a circle of the sphere around the
antisolar point, clipped to the world's longitudes or closed over a pole it contains.
The sun's position is SunCalc's (aa.quae.nl's formulas)."""

from __future__ import annotations

import math

import numpy as np

RAD = math.pi / 180
DEG = 180 / math.pi
WEB_MERCATOR_MAX_LAT = 85.051129
BEARING_STEP_DEG = 4
BEARING_SAMPLES = 360 // BEARING_STEP_DEG
POLAR_LON_STEP_DEG = 4
#: (title, solar altitude the band starts at, fill RGBA, stroke RGBA), 0 to 255.
TWILIGHT_BANDS = (
    ("Civil twilight", 0, (20, 35, 80, 41), (120, 150, 210, 51)),
    ("Nautical twilight", -6, (10, 20, 65, 46), (105, 130, 190, 61)),
    ("Astronomical twilight", -12, (5, 10, 45, 51), (90, 110, 170, 71)),
    ("Night", -18, (0, 0, 25, 66), (75, 90, 145, 82)),
)
_SIN_BEARINGS = [math.sin(i * BEARING_STEP_DEG * RAD) for i in range(BEARING_SAMPLES)]
_COS_BEARINGS = [math.cos(i * BEARING_STEP_DEG * RAD) for i in range(BEARING_SAMPLES)]

# -- SunCalc.getPosition -----------------------------------------------------------------

_DAY_MS = 86_400_000
_J1970 = 2440588
_J2000 = 2451545
_OBLIQUITY = RAD * 23.4397


def _to_days(time_ms: float) -> float:
    return time_ms / _DAY_MS - 0.5 + _J1970 - _J2000


def _right_ascension(longitude: float, latitude: float) -> float:
    return math.atan2(
        math.sin(longitude) * math.cos(_OBLIQUITY) - math.tan(latitude) * math.sin(_OBLIQUITY), math.cos(longitude)
    )


def _declination(longitude: float, latitude: float) -> float:
    return math.asin(
        math.sin(latitude) * math.cos(_OBLIQUITY) + math.cos(latitude) * math.sin(_OBLIQUITY) * math.sin(longitude)
    )


def _sun_coords(d: float) -> tuple[float, float]:
    mean_anomaly = RAD * (357.5291 + 0.98560028 * d)
    center = RAD * (
        1.9148 * math.sin(mean_anomaly) + 0.02 * math.sin(2 * mean_anomaly) + 0.0003 * math.sin(3 * mean_anomaly)
    )
    longitude = mean_anomaly + center + RAD * 102.9372 + math.pi
    return _declination(longitude, 0), _right_ascension(longitude, 0)


def sun_position(time_ms: float, lat: float, lon: float) -> tuple[float, float]:
    """(azimuth from the south, clockwise; altitude), in radians, as SunCalc gives them."""
    lw = RAD * -lon
    phi = RAD * lat
    d = _to_days(time_ms)
    dec, ra = _sun_coords(d)
    hour_angle = RAD * (280.16 + 360.9856235 * d) - lw - ra
    azimuth = math.atan2(math.sin(hour_angle), math.cos(hour_angle) * math.sin(phi) - math.tan(dec) * math.cos(phi))
    altitude = math.asin(math.sin(phi) * math.sin(dec) + math.cos(phi) * math.cos(dec) * math.cos(hour_angle))
    return azimuth, altitude


# -- the terminator ----------------------------------------------------------------------


def _clamp_lat(lat: float) -> float:
    return max(-WEB_MERCATOR_MAX_LAT, min(WEB_MERCATOR_MAX_LAT, lat))


def _normalize_degrees(lon: float) -> float:
    return ((((lon + 180) % 360) + 360) % 360) - 180


def subsolar_point(time_ms: float) -> tuple[float, float]:
    """(lat, lon) of the point the sun stands over."""
    # Solar declination: the sun's altitude seen from the north pole.
    _azimuth, declination = sun_position(time_ms, 90, 0)
    # Subsolar longitude: the sun's position seen from (0, 0) carried onto the sphere
    # with the destination formula; SunCalc's azimuth runs from the south.
    azimuth, altitude = sun_position(time_ms, 0, 0)
    bearing = azimuth + math.pi
    arc = math.pi / 2 - altitude
    lon = math.atan2(math.sin(bearing) * math.sin(arc), math.cos(arc))
    return declination * DEG, _normalize_degrees(lon * DEG)


def _close_ring(ring: list) -> list:
    if ring and ring[0] != ring[-1]:
        return [*ring, ring[0]]
    return ring


def _interpolate_at_longitude(start: tuple, end: tuple, lon: float) -> tuple:
    # Clipping happens in lon/lat, as the web app clips: the crossings are linear.
    ratio = (lon - start[0]) / (end[0] - start[0])
    return (lon, start[1] + (end[1] - start[1]) * ratio)


def _clip_positions(positions: list, inside, clip_lon: float) -> list:
    if not positions:
        return []
    clipped = []
    for index, current in enumerate(positions):
        previous = positions[index - 1]
        current_inside, previous_inside = inside(current), inside(previous)
        if current_inside != previous_inside:
            clipped.append(_interpolate_at_longitude(previous, current, clip_lon))
        if current_inside:
            clipped.append(current)
    return clipped


def _clip_ring_to_longitudes(ring: list, min_lon: float, max_lon: float) -> list:
    return _close_ring(
        _clip_positions(
            _clip_positions(ring[:-1], lambda point: point[0] >= min_lon, min_lon),
            lambda point: point[0] <= max_lon,
            max_lon,
        )
    )


def _angular_distance(from_lat: float, from_lon: float, to_lat: float, to_lon: float) -> float:
    a, b = from_lat * RAD, to_lat * RAD
    delta = (to_lon - from_lon) * RAD
    return math.acos(max(-1.0, min(1.0, math.sin(a) * math.sin(b) + math.cos(a) * math.cos(b) * math.cos(delta)))) * DEG


def _contained_pole(center_lat: float, center_lon: float, radius: float) -> float | None:
    if _angular_distance(center_lat, center_lon, 90, 0) <= radius:
        return 90.0
    if _angular_distance(center_lat, center_lon, -90, 0) <= radius:
        return -90.0
    return None


def _polar_boundary_lat(center_lat: float, center_lon: float, radius: float, lon: float, pole_lat: float) -> float:
    cap_lat = WEB_MERCATOR_MAX_LAT if pole_lat > 0 else -WEB_MERCATOR_MAX_LAT
    opposite_lat = -cap_lat
    if _angular_distance(center_lat, center_lon, cap_lat, lon) > radius:
        return cap_lat
    if _angular_distance(center_lat, center_lon, opposite_lat, lon) <= radius:
        return opposite_lat
    inside_lat, outside_lat = cap_lat, opposite_lat
    for _ in range(32):
        mid_lat = (inside_lat + outside_lat) / 2
        if _angular_distance(center_lat, center_lon, mid_lat, lon) <= radius:
            inside_lat = mid_lat
        else:
            outside_lat = mid_lat
    return inside_lat


def _polar_boundary_lats(center_lat: float, center_lon: float, radius: float, lons, pole_lat: float):
    """``_polar_boundary_lat`` for every longitude of ``lons`` at once: the bisections
    run as array steps, which costs a millisecond where one longitude at a time cost
    forty on every playback frame that moved the clock a minute."""
    cap_lat = WEB_MERCATOR_MAX_LAT if pole_lat > 0 else -WEB_MERCATOR_MAX_LAT
    opposite_lat = -cap_lat
    sin_c, cos_c = math.sin(center_lat * RAD), math.cos(center_lat * RAD)
    cos_delta = np.cos((lons - center_lon) * RAD)

    def distance(lats):
        lat_rad = lats * RAD
        return np.degrees(np.arccos(np.clip(sin_c * np.sin(lat_rad) + cos_c * np.cos(lat_rad) * cos_delta, -1.0, 1.0)))

    inside = np.full(lons.shape, cap_lat)
    outside = np.full(lons.shape, opposite_lat)
    cap_outside = distance(inside) > radius
    opposite_inside = distance(outside) <= radius
    for _ in range(32):
        mid = (inside + outside) / 2
        within = distance(mid) <= radius
        inside = np.where(within, mid, inside)
        outside = np.where(within, outside, mid)
    return np.where(cap_outside, cap_lat, np.where(opposite_inside, opposite_lat, inside))


def _polar_cap_polygons(center_lat: float, center_lon: float, radius: float, pole_lat: float) -> list:
    cap_lat = WEB_MERCATOR_MAX_LAT if pole_lat > 0 else -WEB_MERCATOR_MAX_LAT
    lons = np.arange(-180, 181, POLAR_LON_STEP_DEG, dtype=float)
    boundary = [
        (lon, lat)
        for lon, lat in zip(
            lons.tolist(), _polar_boundary_lats(center_lat, center_lon, radius, lons, pole_lat).tolist()
        )
    ]
    if boundary[-1][0] != 180:
        boundary.append((180.0, _polar_boundary_lat(center_lat, center_lon, radius, 180, pole_lat)))
    return [[_close_ring([*boundary, (180.0, cap_lat), (0.0, cap_lat), (-180.0, cap_lat)])]]


def _band_ring(center_lat: float, center_lon: float, radius_deg: float) -> list:
    """The circle of the sphere ``radius_deg`` around the centre, one vertex per
    bearing step (the destination formula)."""
    radius = radius_deg * RAD
    sin_r, cos_r = math.sin(radius), math.cos(radius)
    sin_c, cos_c = math.sin(center_lat * RAD), math.cos(center_lat * RAD)
    center_lon_rad = center_lon * RAD
    ring = []
    for sin_b, cos_b in zip(_SIN_BEARINGS, _COS_BEARINGS):
        sin_lat = sin_c * cos_r + cos_c * sin_r * cos_b
        lat = math.asin(sin_lat)
        lon = center_lon_rad + math.atan2(sin_b * sin_r * cos_c, cos_r - sin_c * sin_lat)
        ring.append((center_lon + _normalize_degrees(lon * DEG - center_lon), _clamp_lat(lat * DEG)))
    return ring


def _darkness_polygons(center_lat: float, center_lon: float, solar_altitude: float) -> list:
    """The polygons (each a list of rings of (lon, lat)) where the sun is below
    ``solar_altitude`` degrees."""
    radius = 90 + solar_altitude
    pole = _contained_pole(center_lat, center_lon, radius)
    if pole is not None:
        return _polar_cap_polygons(center_lat, center_lon, radius, pole)
    ring = _close_ring(_band_ring(center_lat, center_lon, radius))
    min_lon = min(lon for lon, _lat in ring)
    max_lon = max(lon for lon, _lat in ring)
    polygons = []
    for world in range(math.floor((min_lon + 180) / 360), math.floor((max_lon + 180) / 360) + 1):
        clipped = _clip_ring_to_longitudes(ring, world * 360 - 180, world * 360 + 180)
        if len(clipped) < 4:
            continue
        polygons.append([[(lon - world * 360, _clamp_lat(lat)) for lon, lat in clipped]])
    return polygons


def terminator_bands(time_ms: float) -> list[dict]:
    """getDayNightTerminatorGeoJson: each twilight band with its title, colours and
    polygons at ``time_ms``."""
    subsolar_lat, subsolar_lon = subsolar_point(time_ms)
    center_lat, center_lon = -subsolar_lat, _normalize_degrees(subsolar_lon + 180)
    return [
        {
            "title": title,
            "solarAltitude": altitude,
            "fill": fill,
            "stroke": stroke,
            "polygons": _darkness_polygons(center_lat, center_lon, altitude),
        }
        for title, altitude, fill, stroke in TWILIGHT_BANDS
    ]
