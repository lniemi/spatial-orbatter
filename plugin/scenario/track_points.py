"""A unit's track as a chain of points (scenariostore/unitTrackConversions.ts): the
leg a timeline entry is travelled to from, the entry the path goes on to, a via point's
time from the leg's pace, and whether a waypoint and a via point can trade places."""

from __future__ import annotations

import math

EARTH_RADIUS_M = 6371008.8
DEFAULT_SPEED_KMH = 30
SPEED_IN_MPS = {"m/s": 1.0, "km/h": 1 / 3.6, "mph": 0.44704, "knots": 0.514444, "ft/s": 0.3048}


def unit_speed_mps(unit: dict) -> float:
    """``getUnitSpeedMps``: the average speed, else the maximum, else 30 km/h."""
    properties = unit.get("properties") or {}
    speed = properties.get("averageSpeed") or properties.get("maxSpeed")
    if speed:
        mps = float(speed.get("value") or 0) * SPEED_IN_MPS.get(speed.get("uom"), 1.0)
        if mps > 0:
            return mps
    return DEFAULT_SPEED_KMH / 3.6


def distance_m(a, b) -> float:
    """turf's distance: haversine on a sphere of EARTH_RADIUS_M."""
    lat1, lat2 = math.radians(a[1]), math.radians(b[1])
    dlat, dlon = lat2 - lat1, math.radians(b[0] - a[0])
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(min(1.0, h)))


def preceding_track_point(unit: dict, index: int) -> dict | None:
    """findPrecedingTrackPoint: where the entry at ``index`` is travelled to from: the
    nearest earlier entry with a location, else the unit's own location (with no time).
    None when the path is broken before it, since no leg leads to it then."""
    entries = unit.get("state") or []
    for earlier in range(index - 1, -1, -1):
        entry = entries[earlier]
        if "location" not in entry:
            continue
        if entry["location"] is None or entry.get("interpolate") is False:
            return None
        return {"location": entry["location"], "t": entry["t"]}
    return {"location": unit["location"]} if unit.get("location") else None


def following_location_state(unit: dict, index: int) -> tuple[int, dict] | None:
    """findFollowingLocationState: the entry the path goes on to after ``index``, None
    when it ends or breaks there."""
    entries = unit.get("state") or []
    for later in range(index + 1, len(entries)):
        entry = entries[later]
        if "location" not in entry:
            continue
        if entry["location"] is None or entry.get("interpolate") is False:
            return None
        return later, entry
    return None


def compute_via_point_time(previous: dict, entry: dict, via_index: int, fallback_speed_mps: float) -> int:
    """computeViaPointTime: when the unit passes the via point, the leg's time split by
    the distance travelled, or worked back from the arrival at the unit's own speed when
    the leg starts at the untimed initial location; kept strictly inside the leg."""
    path = [previous["location"], *(entry.get("via") or []), entry["location"]]
    lengths = [0.0]
    for a, b in zip(path, path[1:]):
        lengths.append(lengths[-1] + distance_m(a, b))
    total, travelled = lengths[-1], lengths[via_index + 1]
    start = entry.get("viaStartTime", previous.get("t"))
    if start is None or total <= 0 or entry["t"] <= start:
        t = entry["t"] - (total - travelled) / fallback_speed_mps * 1000
    else:
        t = start + (entry["t"] - start) * travelled / total
    upper = entry["t"] - 1
    clamped = min(math.floor(t + 0.5), upper)
    if start is not None:
        clamped = max(clamped, min(start + 1, upper))
    return clamped


def can_convert_via_point(unit: dict, index: int, via_index: int) -> bool:
    entries = unit.get("state") or []
    entry = entries[index] if 0 <= index < len(entries) else None
    if not entry or not entry.get("location") or entry.get("interpolate") is False:
        return False
    if not entry.get("via") or not 0 <= via_index < len(entry["via"]):
        return False
    return preceding_track_point(unit, index) is not None


def can_convert_waypoint(unit: dict, index: int) -> bool:
    """True when the waypoint can become a via point on the merged leg."""
    entries = unit.get("state") or []
    entry = entries[index] if 0 <= index < len(entries) else None
    if not entry or not entry.get("location") or entry.get("interpolate") is False:
        return False
    if preceding_track_point(unit, index) is None:
        return False
    return following_location_state(unit, index) is not None


#: A timeline entry that carries only these is nothing once its position is gone.
_POSITION_KEYS = {"id", "t", "location", "via", "viaStartTime", "interpolate"}


def is_empty_state(entry: dict) -> bool:
    return not any(key not in _POSITION_KEYS for key in entry)
