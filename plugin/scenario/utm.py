"""UTM and MGRS grid zones as ORBAT Mapper's reference grid uses GeographicLib's UTMUPS
(lib/grid/projection.ts, lib/grid/mgrs.ts): a position projected into a chosen zone and
back, the zone a position falls in with Norway's and Svalbard's exceptions, and the
100 km square lettering the CSV export already writes. The polar UPS zones are named
but not projected: the grid draws only their outlines."""

from __future__ import annotations

import math

from plugin.scenario.exports import _band, _square

ECC_SQUARED = 0.00669438
SCALE_FACTOR = 0.9996
SEMI_MAJOR_AXIS = 6378137
FALSE_NORTHING = 10_000_000
UTM_MIN_LATITUDE, UTM_MAX_LATITUDE = -80, 84


def zone_number(lon: float, lat: float) -> int:
    """The UTM zone of a position, with the Norway and Svalbard exceptions."""
    zone = math.floor((lon + 180) / 6) + 1
    if lon == 180:
        zone = 60
    if 56 <= lat < 64 and 3 <= lon < 12:
        zone = 32
    if 72 <= lat < 84:
        if 0 <= lon < 9:
            zone = 31
        elif 9 <= lon < 21:
            zone = 33
        elif 21 <= lon < 33:
            zone = 35
        elif 33 <= lon < 42:
            zone = 37
    return zone


def forward(lon: float, lat: float, zone: int | None = None) -> tuple[float, float, int, bool]:
    """UTMUPS.forward: easting, northing (the false northing added south of the
    equator), the zone and whether the position is north of the equator; ``zone``
    forces a zone other than the position's own."""
    if zone is None:
        zone = zone_number(lon, lat)
    a, e2 = SEMI_MAJOR_AXIS, ECC_SQUARED
    lat_rad, lon_rad = math.radians(lat), math.radians(lon)
    origin_rad = math.radians((zone - 1) * 6 - 180 + 3)
    ep2 = e2 / (1 - e2)
    sin_lat, cos_lat, tan_lat = math.sin(lat_rad), math.cos(lat_rad), math.tan(lat_rad)
    n = a / math.sqrt(1 - e2 * sin_lat * sin_lat)
    t = tan_lat * tan_lat
    c = ep2 * cos_lat * cos_lat
    x = cos_lat * (lon_rad - origin_rad)
    m = a * (
        (1 - e2 / 4 - 3 * e2 * e2 / 64 - 5 * e2 * e2 * e2 / 256) * lat_rad
        - (3 * e2 / 8 + 3 * e2 * e2 / 32 + 45 * e2 * e2 * e2 / 1024) * math.sin(2 * lat_rad)
        + (15 * e2 * e2 / 256 + 45 * e2 * e2 * e2 / 1024) * math.sin(4 * lat_rad)
        - (35 * e2 * e2 * e2 / 3072) * math.sin(6 * lat_rad)
    )
    easting = (
        SCALE_FACTOR * n * (x + (1 - t + c) * x**3 / 6 + (5 - 18 * t + t * t + 72 * c - 58 * ep2) * x**5 / 120) + 500000
    )
    northing = SCALE_FACTOR * (
        m
        + n
        * tan_lat
        * (
            x * x / 2
            + (5 - t + 9 * c + 4 * c * c) * x**4 / 24
            + (61 - 58 * t + t * t + 600 * c - 330 * ep2) * x**6 / 720
        )
    )
    north = lat >= 0
    if not north:
        northing += FALSE_NORTHING
    return easting, northing, zone, north


def reverse(zone: int, north: bool, easting: float, northing: float) -> tuple[float, float]:
    """UTMUPS.reverse: longitude and latitude of a zone's easting and northing."""
    a, e2 = SEMI_MAJOR_AXIS, ECC_SQUARED
    e1 = (1 - math.sqrt(1 - e2)) / (1 + math.sqrt(1 - e2))
    x = easting - 500000
    y = northing if north else northing - FALSE_NORTHING
    long_origin = (zone - 1) * 6 - 180 + 3
    ep2 = e2 / (1 - e2)
    m = y / SCALE_FACTOR
    mu = m / (a * (1 - e2 / 4 - 3 * e2 * e2 / 64 - 5 * e2 * e2 * e2 / 256))
    phi1 = (
        mu
        + (3 * e1 / 2 - 27 * e1**3 / 32) * math.sin(2 * mu)
        + (21 * e1 * e1 / 16 - 55 * e1**4 / 32) * math.sin(4 * mu)
        + (151 * e1**3 / 96) * math.sin(6 * mu)
    )
    sin1, cos1, tan1 = math.sin(phi1), math.cos(phi1), math.tan(phi1)
    n1 = a / math.sqrt(1 - e2 * sin1 * sin1)
    t1 = tan1 * tan1
    c1 = ep2 * cos1 * cos1
    r1 = a * (1 - e2) / math.pow(1 - e2 * sin1 * sin1, 1.5)
    d = x / (n1 * SCALE_FACTOR)
    lat = phi1 - (n1 * tan1 / r1) * (
        d * d / 2
        - (5 + 3 * t1 + 10 * c1 - 4 * c1 * c1 - 9 * ep2) * d**4 / 24
        + (61 + 90 * t1 + 298 * c1 + 45 * t1 * t1 - 252 * ep2 - 3 * c1 * c1) * d**6 / 720
    )
    lon = (
        d - (1 + 2 * t1 + c1) * d**3 / 6 + (5 - 2 * c1 + 28 * t1 - 3 * c1 * c1 + 8 * ep2 + 24 * t1 * t1) * d**5 / 120
    ) / cos1
    return long_origin + math.degrees(lon), math.degrees(lat)


def select_grid_crs(lon: float, lat: float) -> dict:
    """selectGridCrs: the UTM zone and hemisphere of a position, or a UPS hemisphere
    beyond 84° north or 80° south."""
    if lat > UTM_MAX_LATITUDE or lat < UTM_MIN_LATITUDE:
        return {"kind": "ups", "hemisphere": "north" if lat >= 0 else "south"}
    return {"kind": "utm", "zone": zone_number(lon, lat), "hemisphere": "north" if lat >= 0 else "south"}


def project_to_grid(crs: dict, lon: float, lat: float) -> tuple[float, float]:
    """projectToGrid: a position in the zone's metres, the northing continued past the
    equator when the zone's hemisphere is the other one."""
    if crs["kind"] != "utm":
        raise ValueError("UPS is not projected")
    easting, northing, _zone, north = forward(lon, lat, crs["zone"])
    wanted_north = crs["hemisphere"] == "north"
    if wanted_north != north:
        northing += -FALSE_NORTHING if wanted_north else FALSE_NORTHING
    return easting, northing


def unproject_from_grid(crs: dict, easting: float, northing: float) -> tuple[float, float]:
    if crs["kind"] != "utm":
        raise ValueError("UPS is not projected")
    return reverse(crs["zone"], crs["hemisphere"] == "north", easting, northing)


def mgrs_forward(lon: float, lat: float) -> tuple[str, str] | None:
    """mgrsForward: the grid zone designation (21F) and 100 km square (UC) of a position,
    None where MGRS has none (the poles)."""
    if lat < UTM_MIN_LATITUDE or lat > UTM_MAX_LATITUDE or not -180 <= lon <= 180:
        return None
    easting, northing, zone, _north = forward(lon, lat)
    return f"{zone}{_band(lat)}", _square(math.trunc(easting), math.trunc(northing), zone)
