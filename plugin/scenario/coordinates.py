"""Positions read from text as ORBAT Mapper's geo/utils.ts reads them: MGRS through the
mgrs package's toPoint, degrees, minutes and seconds, latitude and longitude as two values
or one, and a JSON array, each rounded to six decimals as turf's truncate does; and the
guess of which of these a column holds. Positions are [lon, lat]. Pure Python.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

from plugin.scenario.exports import (
    _A,
    _COLUMN_ORIGINS,
    _ECC_SQUARED,
    _I,
    _O,
    _ROW_ORIGINS,
    _SCALE_FACTOR,
    _SEMI_MAJOR_AXIS,
    _V,
    _Z,
)

#: CombinedCoordinateFormat.
FORMATS = ("MGRS", "LatLon", "LonLat", "DMS", "JSON")
_FLOAT_PREFIX = re.compile(r"[+-]?(?:Infinity|(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)")
_DMS = re.compile(
    r"([NSEW])?\s*([0-9]+(?:\.[0-9]+)?)[°\s]*(?:([0-9]+(?:\.[0-9]+)?)[′'ʹ\s]*)?"
    r"(?:([0-9]+(?:\.[0-9]+)?)[″\"ʺ\s]*)?([NSEW])?",
    re.IGNORECASE,
)
_MIN_NORTHING = dict(
    zip(
        "CDEFGHJKLMNPQRSTUVWX",
        (
            1100000,
            2000000,
            2800000,
            3700000,
            4600000,
            5500000,
            6400000,
            7300000,
            8200000,
            9100000,
            0,
            800000,
            1700000,
            2600000,
            3500000,
            4400000,
            5300000,
            6200000,
            7000000,
            7900000,
        ),
    )
)


def parse_float(value: Any) -> float:
    """parseFloat(String(value)): the number the text starts with, NaN if none."""
    if value is None:
        text = "null"
    elif isinstance(value, bool):
        text = "true" if value else "false"
    else:
        text = str(value)
    match = _FLOAT_PREFIX.match(text.lstrip(" \t\n\v\f\r   ﻿"))
    if not match:
        return math.nan
    number = match.group(0)
    if number.lstrip("+-") == "Infinity":
        return -math.inf if number.startswith("-") else math.inf
    return float(number)


def _truncate(position: list[float]) -> list[float]:
    """turf truncate at six decimals: Math.round(c * 1e6) / 1e6."""
    return [math.floor(c * 1e6 + 0.5) / 1e6 for c in position]


# -- MGRS: the mgrs package's decode, UTMtoLL and toPoint -----------------------------------


def _easting_from_char(letter: str, set_number: int) -> int:
    column = ord(_COLUMN_ORIGINS[set_number - 1])
    easting = 100000
    rewound = False
    while column != (ord(letter) if letter else -1):
        column += 1
        if column == _I:
            column += 1
        if column == _O:
            column += 1
        if column > _Z:
            if rewound:
                raise ValueError(f"Bad character: {letter}")
            column = _A
            rewound = True
        easting += 100000
    return easting


def _northing_from_char(letter: str, set_number: int) -> int:
    if letter > "V":
        raise ValueError(f"MGRSPoint given invalid Northing {letter}")
    row = ord(_ROW_ORIGINS[set_number - 1])
    northing = 0
    rewound = False
    while row != (ord(letter) if letter else -1):
        row += 1
        if row == _I:
            row += 1
        if row == _O:
            row += 1
        if row > _V:
            if rewound:
                raise ValueError(f"Bad character: {letter}")
            row = _A
            rewound = True
        northing += 100000
    return northing


def _decode(text: str) -> tuple[float, float, str, int, float]:
    """decode: easting, northing, zone letter, zone number and accuracy in metres."""
    text = text.replace(" ", "")
    length = len(text)
    index = 0
    digits = ""
    while not re.fullmatch(r"[A-Z]", text[index : index + 1]):
        if index >= 2:
            raise ValueError(f"MGRSPoint bad conversion from: {text}")
        digits += text[index : index + 1]
        index += 1
    if index == 0 or index + 3 > length:
        raise ValueError(f"MGRSPoint bad conversion from {text}")
    zone_number = int(digits) if digits.isdigit() else math.nan
    zone_letter = text[index]
    index += 1
    if zone_letter <= "A" or zone_letter in "BYIO" or zone_letter >= "Z":
        raise ValueError(f"MGRSPoint zone letter {zone_letter} not handled: {text}")
    square = text[index : index + 2]
    index += 2
    set_number = zone_number % 6 if not math.isnan(zone_number) else math.nan
    set_number = 6 if set_number == 0 else int(set_number)
    easting_100k = _easting_from_char(square[:1], set_number)
    northing_100k = _northing_from_char(square[1:2], set_number)
    if zone_letter not in _MIN_NORTHING:
        raise ValueError(f"Invalid zone letter: {zone_letter}")
    while northing_100k < _MIN_NORTHING[zone_letter]:
        northing_100k += 2000000
    remainder = length - index
    if remainder % 2 != 0:
        raise ValueError(f"MGRSPoint has to have an even number of digits {text}")
    separator = remainder // 2
    accuracy = 100000 / math.pow(10, separator)
    easting = northing = 0.0
    if separator > 0:
        easting = parse_float(text[index : index + separator]) * accuracy
        northing = parse_float(text[index + separator :]) * accuracy
    return easting + easting_100k, northing + northing_100k, zone_letter, zone_number, accuracy


def _utm_to_ll(northing: float, easting: float, zone_letter: str, zone_number: int) -> tuple[float, float]:
    """UTMtoLL for a point: latitude and longitude, the package's expressions in its order."""
    a = _SEMI_MAJOR_AXIS
    e2 = _ECC_SQUARED
    e1 = (1 - math.sqrt(1 - e2)) / (1 + math.sqrt(1 - e2))
    x = easting - 500000
    y = northing
    if zone_letter < "N":
        y -= 10000000
    long_origin = (zone_number - 1) * 6 - 180 + 3
    ep2 = e2 / (1 - e2)
    m = y / _SCALE_FACTOR
    mu = m / (a * (1 - e2 / 4 - 3 * e2 * e2 / 64 - 5 * e2 * e2 * e2 / 256))
    phi1 = (
        mu
        + (3 * e1 / 2 - 27 * e1 * e1 * e1 / 32) * math.sin(2 * mu)
        + (21 * e1 * e1 / 16 - 55 * e1 * e1 * e1 * e1 / 32) * math.sin(4 * mu)
        + (151 * e1 * e1 * e1 / 96) * math.sin(6 * mu)
    )
    n1 = a / math.sqrt(1 - e2 * math.sin(phi1) * math.sin(phi1))
    t1 = math.tan(phi1) * math.tan(phi1)
    c1 = ep2 * math.cos(phi1) * math.cos(phi1)
    r1 = a * (1 - e2) / math.pow(1 - e2 * math.sin(phi1) * math.sin(phi1), 1.5)
    d = x / (n1 * _SCALE_FACTOR)
    lat = phi1 - (n1 * math.tan(phi1) / r1) * (
        d * d / 2
        - (5 + 3 * t1 + 10 * c1 - 4 * c1 * c1 - 9 * ep2) * d * d * d * d / 24
        + (61 + 90 * t1 + 298 * c1 + 45 * t1 * t1 - 252 * ep2 - 3 * c1 * c1) * d * d * d * d * d * d / 720
    )
    lon = (
        d
        - (1 + 2 * t1 + c1) * d * d * d / 6
        + (5 - 2 * c1 + 28 * t1 - 3 * c1 * c1 + 8 * ep2 + 24 * t1 * t1) * d * d * d * d * d / 120
    ) / math.cos(phi1)
    return 180 * (lat / math.pi), long_origin + 180 * (lon / math.pi)


def mgrs_to_point(text: str) -> list[float]:
    """toPoint: the middle of the square an MGRS reference names, [lon, lat]."""
    if text == "":
        raise ValueError("toPoint received a blank string")
    easting, northing, zone_letter, zone_number, accuracy = _decode(text.upper())
    if math.isnan(zone_number) or zone_number < 0 or zone_number > 60:
        raise ValueError("zone number out of range")
    bottom, left = _utm_to_ll(northing, easting, zone_letter, zone_number)
    top, right = _utm_to_ll(northing + accuracy, easting + accuracy, zone_letter, zone_number)
    return [(left + right) / 2, (top + bottom) / 2]


def parse_mgrs(value: Any) -> list[float] | None:
    if not value or not isinstance(value, str):
        return None
    text = re.sub(r"\s+", "", value.strip().upper())
    if not text:
        return None
    try:
        position = mgrs_to_point(text)
    except (ValueError, IndexError, ZeroDivisionError, OverflowError):
        return None
    if any(math.isnan(c) for c in position):
        return None
    return _truncate(position)


# -- the other formats ---------------------------------------------------------------------


def parse_dms(value: Any) -> list[float] | None:
    """parseDMS: 40°26'46"N 79°58'56"W, N40°26'46" W79°58'56" and the like."""
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    results = []
    for match in _DMS.finditer(text):
        direction = (match.group(1) or match.group(5) or "").upper()
        degrees = float(match.group(2))
        minutes = float(match.group(3)) if match.group(3) else 0
        seconds = float(match.group(4)) if match.group(4) else 0
        decimal = degrees + minutes / 60 + seconds / 3600
        if direction in ("S", "W"):
            decimal = -decimal
        results.append((decimal, direction in ("N", "S")))
    if len(results) < 2:
        return None
    lat = next((v for v, is_lat in results if is_lat), None)
    lon = next((v for v, is_lat in results if not is_lat), None)
    if lat is None or lon is None or lat < -90 or lat > 90 or lon < -180 or lon > 180:
        return None
    return _truncate([lon, lat])


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def parse_lat_lon_pair(lat: Any, lon: Any) -> list[float] | None:
    """parseLatLonPair: two values, numbers or text, in range."""
    lat_number = lat if _is_number(lat) else parse_float(lat)
    lon_number = lon if _is_number(lon) else parse_float(lon)
    if math.isnan(lat_number) or math.isnan(lon_number):
        return None
    if lat_number < -90 or lat_number > 90 or lon_number < -180 or lon_number > 180:
        return None
    return _truncate([lon_number, lat_number])


def _reject_constant(name: str) -> None:
    raise ValueError(name)


def parse_json(value: Any) -> list[float] | None:
    """parseJSON: a [lon, lat] array."""
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if not text.startswith("[") or not text.endswith("]"):
        return None
    try:
        parsed = json.loads(text, parse_constant=_reject_constant)
    except ValueError:
        return None
    if isinstance(parsed, list) and len(parsed) >= 2 and _is_number(parsed[0]) and _is_number(parsed[1]):
        return _truncate([parsed[0], parsed[1]])
    return None


def _parts(text: str) -> list[str]:
    return [part for part in re.split(r"[,;\s]+", text) if part]


def parse_coordinate_string(value: Any, kind: str) -> list[float] | None:
    """parseCoordinateString: one cell in the chosen format."""
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if kind == "MGRS":
        return parse_mgrs(text)
    if kind == "DMS":
        return parse_dms(text)
    if kind == "JSON":
        return parse_json(text)
    parts = _parts(text)
    if len(parts) < 2:
        return None
    first, second = parse_float(parts[0]), parse_float(parts[1])
    if math.isnan(first) or math.isnan(second):
        return None
    return parse_lat_lon_pair(first, second) if kind == "LatLon" else parse_lat_lon_pair(second, first)


def detect_coordinate_format(samples: list) -> str | None:
    """detectCoordinateFormat: JSON, MGRS or DMS when more than half the samples read as
    it, otherwise the order of two numbers that fits the most samples."""
    if not samples:
        return None
    counts = dict.fromkeys(("json", "mgrs", "dms", "latlon", "lonlat"), 0)
    for sample in samples:
        if not sample or not isinstance(sample, str) or not sample.strip():
            continue
        counts["json"] += parse_json(sample) is not None
        counts["mgrs"] += parse_mgrs(sample) is not None
        counts["dms"] += parse_dms(sample) is not None
        parts = _parts(sample)
        if len(parts) >= 2:
            a, b = parse_float(parts[0]), parse_float(parts[1])
            if not math.isnan(a) and not math.isnan(b):
                if abs(a) <= 90 and abs(b) <= 180:
                    counts["latlon"] += 1
                if abs(a) <= 180 and abs(b) <= 90:
                    counts["lonlat"] += 2 if abs(a) > 90 else 1
    half = len(samples) / 2
    if counts["json"] > half:
        return "JSON"
    if counts["mgrs"] > half:
        return "MGRS"
    if counts["dms"] > half:
        return "DMS"
    if counts["lonlat"] > counts["latlon"]:
        return "LonLat"
    if counts["latlon"] > 0:
        return "LatLon"
    return None
