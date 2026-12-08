"""State-timeline projection — a faithful port of ORBAT Mapper's engine.

This module is pure Python (no QGIS imports) and ports
``updateCurrentUnitState`` from orbat-mapper ``src/scenariostore/time.ts``
plus the turf.js geodesy it relies on. Fidelity notes, verified against the
source:

* The projection is a single forward fold over ``state[]`` (sorted by ``t``):
  every entry with ``t <= now`` merges last-wins onto the current state; the
  first future entry is the interpolation target.
* Only ``location`` interpolates. ``sidc`` / ``symbolRotation`` /
  ``reinforcedStatus`` are pure step (carry-forward) values.
* Interpolation runs at **one constant speed over the whole leg** — the
  polyline ``[from, *via, to]`` measured great-circle (haversine, sphere
  R = 6 371 008.8 m, turf's constant) and walked by arc length
  (``@turf/length`` + ``@turf/along``). Via points bend the path; they carry
  no times of their own.
* The leg's start time is the **last folded entry's ``t``** even when that
  entry carried no location (a status-only entry resets the departure clock).
* Before the first entry the seed sits at ``t = MIN_TIME`` (JavaScript's
  ``Number.MIN_SAFE_INTEGER``), so a unit with a base location renders
  essentially *at its first waypoint* for all earlier times — the travelled
  fraction ``(now - MIN)/(t1 - MIN)`` is ~1. That pin is what the web app
  shows; the sanctioned escape is ``interpolate: false`` on the first entry.
* ``interpolate`` blocks interpolation only as the literal ``false`` on the
  *arriving* (target) entry. ``viaStartTime`` both gates the leg (hold in
  place until it) and replaces the leg's start time.
* After the last entry the state holds forever — no extrapolation.

Timestamps are epoch milliseconds in memory. On disk ORBAT Mapper writes
``t`` (and ``startTime`` / ``visibleFromT`` / ``visibleUntilT``) as ISO-8601
strings with the scenario timezone's offset at second precision — but
``viaStartTime`` as a raw epoch-ms number (it is missing from their
serializer's ``TIMESTAMP_NAMES``). :func:`parse_time` accepts both forms for
every field.
"""

import bisect
import contextlib
import math
import re
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any, Dict, List, NamedTuple, Optional, Sequence

#: JavaScript's Number.MIN_SAFE_INTEGER — the seed timestamp ORBAT Mapper uses.
MIN_TIME = -(2**53 - 1)

#: turf.js's earth radius (metres) — a sphere, not an ellipsoid. Matching the
#: web app means matching this constant; do not substitute QgsDistanceArea.
EARTH_RADIUS_KM = 6371008.8 / 1000.0

_OFFSET_NO_COLON = re.compile(r"^(.*[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)([+-]\d{2})(\d{2})$")

#: NATO military timezone names -> IANA zones, as ORBAT Mapper resolves them
#: (note the deliberate POSIX sign inversion: Alpha is UTC+1 = Etc/GMT-1).
MILITARY_TIME_ZONES: Dict[str, str] = {
    "Alpha": "Etc/GMT-1",
    "Bravo": "Etc/GMT-2",
    "Charlie": "Etc/GMT-3",
    "Delta": "Etc/GMT-4",
    "Echo": "Etc/GMT-5",
    "Foxtrot": "Etc/GMT-6",
    "Golf": "Etc/GMT-7",
    "Hotel": "Etc/GMT-8",
    "India": "Etc/GMT-9",
    "Kilo": "Etc/GMT-10",
    "Lima": "Etc/GMT-11",
    "Mike": "Etc/GMT-12",
    "November": "Etc/GMT+1",
    "Oscar": "Etc/GMT+2",
    "Papa": "Etc/GMT+3",
    "Quebec": "Etc/GMT+4",
    "Romeo": "Etc/GMT+5",
    "Sierra": "Etc/GMT+6",
    "Tango": "Etc/GMT+7",
    "Uniform": "Etc/GMT+8",
    "Victor": "Etc/GMT+9",
    "Whiskey": "Etc/GMT+10",
    "X-ray": "Etc/GMT+11",
    "Yankee": "Etc/GMT+12",
    "Zulu": "UTC",
}


# ---------------------------------------------------------------------------
# Time parsing / formatting
# ---------------------------------------------------------------------------


def parse_time(value: Any) -> Optional[int]:
    """Any on-disk time form -> epoch milliseconds, or None.

    Accepts epoch-ms numbers (``viaStartTime``'s wire form), numeric strings,
    and ISO-8601 with or without an offset (naive times are read as UTC).
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if math.isnan(value) or math.isinf(value):
            return None
        return int(value)
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    with contextlib.suppress(ValueError):
        return int(float(text))
    iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    match = _OFFSET_NO_COLON.match(iso)
    if match:
        iso = f"{match.group(1)}{match.group(2)}:{match.group(3)}"
    try:
        parsed = datetime.fromisoformat(iso)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp() * 1000)


def resolve_time_zone(name: Optional[str]) -> str:
    """A scenario ``timeZone`` string -> IANA zone name (military names map)."""
    if not name:
        return "UTC"
    return MILITARY_TIME_ZONES.get(name, name)


def format_time(ms: int, tz_name: Optional[str] = None) -> str:
    """Epoch ms -> ISO-8601 at second precision with the zone's offset.

    Matches ORBAT Mapper's ``dayjs(v).tz(zone).format()`` output shape.
    Unknown zones fall back to UTC.
    """
    return datetime.fromtimestamp(ms / 1000.0, _zone(tz_name)).isoformat(timespec="seconds")


@lru_cache(maxsize=64)
def _zone(tz_name: Optional[str]) -> Any:
    """The zone a scenario's ``timeZone`` names, UTC when it names none that exists.
    Looked up once: a save writes a time for every state of every unit, and building
    the zone each time (with the import QGIS wraps) was a third of the save."""
    resolved = resolve_time_zone(tz_name)
    if resolved == "UTC":
        return timezone.utc
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(resolved)
    except Exception:
        return timezone.utc


# ---------------------------------------------------------------------------
# Spherical geodesy (the @turf/length + @turf/along algorithms, verbatim)
# ---------------------------------------------------------------------------


def _radians(degrees: float) -> float:
    """turf's degreesToRadians: modulo 360, times pi, over 180, in that order, which rounds
    differently from math.radians' multiplication by pi/180."""
    return math.fmod(degrees, 360) * math.pi / 180


def _degrees(radians: float) -> float:
    """turf's radiansToDegrees: modulo 2 pi, times 180, over pi."""
    return math.fmod(radians, 2 * math.pi) * 180 / math.pi


#: Segment lengths by their end points. Playback asks for every moving unit's legs again
#: on each tick, and the legs do not change: a lookup instead of the trigonometry, which
#: was a third of a tick with a thousand units moving. The same floats in, the same out.
_SEGMENT_KM: dict = {}
_SEGMENT_KM_LIMIT = 200_000


def _haversine_km(a: Sequence[float], b: Sequence[float]) -> float:
    key = (a[0], a[1], b[0], b[1])
    known = _SEGMENT_KM.get(key)
    if known is not None:
        return known
    d_lat = _radians(b[1] - a[1])
    d_lon = _radians(b[0] - a[0])
    lat1 = _radians(a[1])
    lat2 = _radians(b[1])
    h = math.sin(d_lat / 2) ** 2 + math.sin(d_lon / 2) ** 2 * math.cos(lat1) * math.cos(lat2)
    length = 2 * math.atan2(math.sqrt(h), math.sqrt(1 - h)) * EARTH_RADIUS_KM
    if len(_SEGMENT_KM) >= _SEGMENT_KM_LIMIT:
        _SEGMENT_KM.clear()
    _SEGMENT_KM[key] = length
    return length


def _bearing(a: Sequence[float], b: Sequence[float]) -> float:
    lon1, lat1 = _radians(a[0]), _radians(a[1])
    lon2, lat2 = _radians(b[0]), _radians(b[1])
    y = math.sin(lon2 - lon1) * math.cos(lat2)
    x = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(lon2 - lon1)
    return _degrees(math.atan2(y, x))


def _destination(origin: Sequence[float], distance_km: float, bearing_deg: float) -> List[float]:
    lon1, lat1 = _radians(origin[0]), _radians(origin[1])
    brg = _radians(bearing_deg)
    rad = distance_km / EARTH_RADIUS_KM
    lat2 = math.asin(math.sin(lat1) * math.cos(rad) + math.cos(lat1) * math.sin(rad) * math.cos(brg))
    lon2 = lon1 + math.atan2(
        math.sin(brg) * math.sin(rad) * math.cos(lat1),
        math.cos(rad) - math.sin(lat1) * math.sin(lat2),
    )
    return [_degrees(lon2), _degrees(lat2)]


def sphere_length(coords: Sequence[Sequence[float]]) -> float:
    """Great-circle polyline length in kilometres (turf's ``length``)."""
    total = 0.0
    for i in range(len(coords) - 1):
        total += _haversine_km(coords[i], coords[i + 1])
    return total


def sphere_along(coords: Sequence[Sequence[float]], distance_km: float) -> List[float]:
    """The point ``distance_km`` along the polyline (turf's ``along``).

    Mirrors the turf loop exactly, including its walk *backwards* from the
    first overshot vertex — the same maths gives the same coordinates.
    """
    travelled = 0.0
    last = len(coords) - 1
    for i in range(len(coords)):
        if distance_km >= travelled and i == last:
            break
        if travelled >= distance_km:
            overshot = distance_km - travelled
            if not overshot:
                return [coords[i][0], coords[i][1]]
            direction = _bearing(coords[i], coords[i - 1]) - 180.0
            return _destination(coords[i], overshot, direction)
        travelled += _haversine_km(coords[i], coords[i + 1])
    return [coords[last][0], coords[last][1]]


class Along:
    """``sphere_along`` for one polyline asked again and again: playback asks where
    every moving unit is on every frame, and walking the path from its start each time,
    with a bearing and a dozen sines, was most of a frame with a thousand units moving.
    What does not depend on the distance is worked out once; the same operations on the
    same floats in the same order give the same coordinates as ``sphere_along``."""

    __slots__ = ("coords", "length", "_marks", "_turns")

    def __init__(self, coords: Sequence[Sequence[float]]) -> None:
        self.coords = coords
        # The distance travelled on reaching each vertex, added up as sphere_length does.
        marks = [0.0]
        travelled = 0.0
        for i in range(len(coords) - 1):
            travelled += _haversine_km(coords[i], coords[i + 1])
            marks.append(travelled)
        self._marks = marks
        self.length = travelled
        # Per vertex, what _destination needs of it and of the bearing back along the
        # path: (longitude in radians, sin and cos of the latitude, sin and cos of the
        # bearing). Made when first walked back from.
        self._turns: list = [None] * len(coords)

    def at(self, distance_km: float) -> List[float]:
        coords = self.coords
        index = bisect.bisect_left(self._marks, distance_km)
        if index >= len(coords):
            last = coords[-1]
            return [last[0], last[1]]
        overshot = distance_km - self._marks[index]
        if not overshot:
            return [coords[index][0], coords[index][1]]
        turn = self._turns[index]
        if turn is None:
            origin = coords[index]
            lat1 = _radians(origin[1])
            brg = _radians(_bearing(origin, coords[index - 1]) - 180.0)
            turn = self._turns[index] = (
                _radians(origin[0]),
                math.sin(lat1),
                math.cos(lat1),
                math.sin(brg),
                math.cos(brg),
            )
        lon1, sin_lat1, cos_lat1, sin_brg, cos_brg = turn
        rad = overshot / EARTH_RADIUS_KM
        sin_rad, cos_rad = math.sin(rad), math.cos(rad)
        lat2 = math.asin(sin_lat1 * cos_rad + cos_lat1 * sin_rad * cos_brg)
        lon2 = lon1 + math.atan2(sin_brg * sin_rad * cos_lat1, cos_rad - sin_lat1 * math.sin(lat2))
        return [
            math.fmod(lon2, 2 * math.pi) * 180 / math.pi,
            math.fmod(lat2, 2 * math.pi) * 180 / math.pi,
        ]


# ---------------------------------------------------------------------------
# State normalization
# ---------------------------------------------------------------------------


def _valid_location(value: Any) -> Optional[List[float]]:
    if isinstance(value, (list, tuple)) and len(value) >= 2:
        try:
            return [float(value[0]), float(value[1])]
        except (TypeError, ValueError):
            return None
    return None


def normalize_states(raw_states: Any) -> List[Dict[str, Any]]:
    """Wire-form ``state[]`` -> projection-ready entries, sorted by ``t``.

    Each entry is a shallow copy with ``t`` (and ``viaStartTime`` when
    present) parsed to epoch ms. Entries without a parseable ``t`` are
    dropped. ORBAT Mapper's writers all insert-sort, so the sort is a no-op
    on well-formed files and a repair on malformed ones.
    """
    entries: List[Dict[str, Any]] = []
    for raw in raw_states or []:
        if not isinstance(raw, dict):
            continue
        t = parse_time(raw.get("t"))
        if t is None:
            continue
        entry = dict(raw)
        entry["t"] = t
        if "viaStartTime" in entry:
            via_start = parse_time(entry.get("viaStartTime"))
            if via_start is None:
                entry.pop("viaStartTime", None)
            else:
                entry["viaStartTime"] = via_start
        entries.append(entry)
    entries.sort(key=lambda e: e["t"])
    return entries


# ---------------------------------------------------------------------------
# Projection
# ---------------------------------------------------------------------------


class ProjectedState(NamedTuple):
    """A unit's state at one timestamp (the fields the renderers consume)."""

    t: int
    location: Optional[List[float]]
    sidc: Optional[str]
    symbol_rotation: float
    reinforced_status: Optional[str]
    kind: str  # "initial" (seed/step) | "interpolated" (mid-leg)


def project(
    states: Sequence[Dict[str, Any]],
    base: Optional[Dict[str, Any]] = None,
    now: int = 0,
) -> ProjectedState:
    """Project normalized ``states`` (see :func:`normalize_states`) to ``now``.

    ``base`` carries the unit's top-level ``location`` / ``sidc`` /
    ``reinforcedStatus`` (the ``createInitialState`` seed). We always seed —
    ORBAT Mapper skips the seed for units with no base location or
    reinforcedStatus, but the only observable difference is which ``sidc``
    fills in before the first entry, where its renderer falls back to the
    base SIDC anyway.
    """
    base = base or {}
    current: Dict[str, Any] = {
        "t": MIN_TIME,
        "location": _valid_location(base.get("location")),
        "sidc": base.get("sidc"),
        "symbolRotation": 0,
        "reinforcedStatus": base.get("reinforcedStatus"),
        "type": "initial",
    }

    for entry in states:
        if entry["t"] <= now:
            # Step fold: last-wins for every present key; absent keys carry
            # forward, an explicit null overwrites (JS spread semantics).
            merged = dict(current)
            for key, value in entry.items():
                if key in ("diff", "update"):
                    continue
                merged[key] = value
            current = merged
        else:
            target_loc = _valid_location(entry.get("location"))
            origin_loc = _valid_location(current.get("location"))
            via_start = entry.get("viaStartTime")
            gate = via_start if via_start is not None else MIN_TIME
            if (
                origin_loc is not None
                and target_loc is not None
                and entry.get("interpolate") is not False
                and gate <= now
            ):
                coords: List[List[float]] = [origin_loc]
                for via_point in entry.get("via") or []:
                    valid = _valid_location(via_point)
                    if valid is not None:
                        coords.append(valid)
                coords.append(target_loc)
                start_t = via_start if via_start is not None else current["t"]
                time_diff = entry["t"] - start_t
                if time_diff > 0:
                    path_km = sphere_length(coords)
                    speed = path_km / time_diff  # km per ms, exactly as the web app
                    position = sphere_along(coords, speed * (now - start_t))
                    current = dict(current)
                    current.update({"t": now, "location": position, "type": "interpolated"})
            break

    rotation = current.get("symbolRotation")
    try:
        rotation_value = float(rotation) if rotation is not None else 0.0
    except (TypeError, ValueError):
        rotation_value = 0.0

    sidc = current.get("sidc")
    reinforced = current.get("reinforcedStatus")
    return ProjectedState(
        t=int(current.get("t") or MIN_TIME),
        location=_valid_location(current.get("location")),
        sidc=str(sidc) if sidc else None,
        symbol_rotation=rotation_value,
        reinforced_status=str(reinforced) if reinforced else None,
        kind=str(current.get("type") or "initial"),
    )
