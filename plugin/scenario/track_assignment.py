"""ORBAT Mapper's unitTrackAssignment: a line feature turned into a unit's track.

A route whose ``coordinateProperties.times`` time its points (GPX and GeoJSON tracks
carry them) becomes one position per timed point. Any other line becomes one move from
the current time to the line's end through its inner points, arriving when the unit's
average speed gets it there, and starting from the line's start when the unit has no
position yet.
"""

from __future__ import annotations

import math

from plugin.timeline.projection import parse_time, sphere_length


def is_assignable_track(feature: dict) -> bool:
    """isAssignableTrackFeature: a line of at least two points."""
    geometry = feature.get("geometry") or {}
    coordinates = geometry.get("coordinates") or []
    if geometry.get("type") == "LineString":
        return len(coordinates) >= 2
    if geometry.get("type") == "MultiLineString":
        return any(len(line) >= 2 for line in coordinates)
    return False


def track_states(
    feature: dict, current_time: int, add_start_position: bool = False, average_speed: float | None = None
) -> tuple[list[dict], int]:
    """createUnitTrackStatesFromFeature: the unit state entries to add, and how many of
    the route's timed points had to be skipped. ``average_speed`` is in m/s."""
    geometry = feature.get("geometry") or {}
    coordinates = geometry.get("coordinates") or []
    lines = coordinates if geometry.get("type") == "MultiLineString" else [coordinates]
    points = [point for line in lines for point in line]
    timed, skipped = _timed_states(feature, points)
    if timed:
        return timed, skipped
    if not points:
        return [], 0
    end_time = current_time
    if average_speed and average_speed > 0:
        metres = sum(sphere_length(line) for line in lines) * 1000
        # Math.round: halves go up.
        end_time = math.floor(current_time + metres / average_speed * 1000 + 0.5)
    arrival: dict = {"t": end_time, "location": points[-1]}
    if len(points) > 2:
        arrival["via"] = points[1:-1]
    if not add_start_position:
        return [arrival], 0
    arrival["viaStartTime"] = current_time
    return [{"t": current_time, "location": points[0], "interpolate": False}, arrival], 0


def _timed_states(feature: dict, points: list) -> tuple[list[dict], int]:
    """A position per point that ``coordinateProperties.times`` times; the web app keeps
    a feature's GeoJSON properties in its ``userData``."""
    properties = (feature.get("userData") or {}).get("coordinateProperties")
    times = properties.get("times") if isinstance(properties, dict) else None
    if not times:
        return [], 0
    flat = list(_flatten(times)) if isinstance(times, list) else []
    skipped = abs(len(points) - len(flat))
    states = []
    for point, time in zip(points, flat):
        t = parse_time(time) if isinstance(time, str) else None
        if t is None:
            skipped += 1
            continue
        states.append({"t": t, "location": point})
    return states, skipped


def _flatten(values: list):
    for value in values:
        if isinstance(value, list):
            yield from _flatten(value)
        else:
            yield value
