"""ORBAT Mapper's Unit changes panel behind the scenes (timelineChanges.ts,
timelineChangeFormat.ts): every timed state of every unit and map item as a change with
its time, what it changes and where, indexed once per edit so that the changes in a
time range are found without walking every unit."""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass, field

#: What a timed state changes, with the web app's label. "moving" is not a state field
#: but a unit travelling along a leg, and "layerItem" a timed state on a map item.
KIND_LABELS = {
    "location": "Location",
    "removed": "Removed from map",
    "symbol": "Symbol",
    "status": "Status",
    "hierarchy": "Hierarchy",
    "resources": "Resources",
    "amplifiers": "Amplifiers",
    "other": "Other",
    "moving": "Moving",
    "layerItem": "Map item",
}
#: The dot of each kind: the web app's Tailwind colours (sky, zinc, violet, amber,
#: emerald, rose, slate, zinc, cyan, teal).
KIND_COLORS = {
    "location": "#0ea5e9",
    "removed": "#71717a",
    "symbol": "#8b5cf6",
    "status": "#f59e0b",
    "hierarchy": "#10b981",
    "resources": "#f43f5e",
    "amplifiers": "#94a3b8",
    "other": "#a1a1aa",
    "moving": "#06b6d4",
    "layerItem": "#14b8a6",
}


@dataclass
class ChangeIndex:
    """Every change in a scenario, in time order. Built once per edit, queried as the
    clock moves."""

    #: Timed states of units and map items, oldest first, and their times.
    states: list[dict] = field(default_factory=list)
    state_times: list[int] = field(default_factory=list)
    #: Interpolated legs by start time, and those start times.
    legs: list[dict] = field(default_factory=list)
    leg_times: list[int] = field(default_factory=list)
    #: The longest leg, which bounds how long before a range a leg into it can start.
    max_leg_ms: int = 0


def describe_unit_state(entry: dict) -> dict:
    """describeUnitState: the kinds of change a unit's timed state makes, with the
    figures the list shows for them."""
    description: dict = {"kinds": []}
    kinds = description["kinds"]
    if "location" in entry and entry["location"] is None:
        kinds.append("removed")
    elif entry.get("location") or entry.get("via"):
        kinds.append("location")
        if entry.get("via"):
            description["viaCount"] = len(entry["via"])
    if entry.get("sidc") or "symbolRotation" in entry:
        kinds.append("symbol")
    if "status" in entry or entry.get("reinforcedStatus"):
        kinds.append("status")
        if "status" in entry:
            description["status"] = entry["status"]
        if entry.get("reinforcedStatus"):
            description["reinforcedStatus"] = entry["reinforcedStatus"]
    hierarchy = entry.get("hierarchy")
    if hierarchy:
        kinds.append("hierarchy")
        description["hierarchyParentId"] = hierarchy.get("parentId") or hierarchy.get("targetId")
    if entry.get("update") or entry.get("diff"):
        kinds.append("resources")
        lines = 0
        for part in (entry.get("update"), entry.get("diff")):
            for name in ("equipment", "personnel", "supplies"):
                lines += len((part or {}).get(name) or [])
        if lines:
            description["resourceLineCount"] = lines
    if entry.get("textAmplifiers") or entry.get("symbolOptions"):
        kinds.append("amplifiers")
    if not kinds:
        kinds.append("other")
    return description


def _unit_states(unit: dict, out: list[dict]) -> None:
    # The effective parent follows the clock, so start from the ORBAT's.
    parent_id = unit.get("_basePid", unit.get("_pid"))
    for number, entry in enumerate(unit.get("state") or []):
        description = describe_unit_state(entry)
        if description.get("hierarchyParentId"):
            description["hierarchyFromId"] = parent_id
            parent_id = description["hierarchyParentId"]
        state_id = entry.get("id") or str(number)
        out.append(
            {
                "id": f"{unit['id']}:{state_id}",
                "t": entry["t"],
                "entityType": "unit",
                "entityId": unit["id"],
                "stateId": state_id,
                "title": entry.get("title"),
                **description,
                "positions": [entry["location"]] if entry.get("location") else [],
            }
        )


def _unit_legs(unit: dict, out: list[dict]) -> None:
    """indexUnitLegs: a unit moves from its last known location towards the next state
    that has one, unless that state says not to interpolate; it sets off at the previous
    state's time, or at ``viaStartTime`` when that is later."""
    last_location = unit.get("location")
    last_t: int | None = None
    entries = unit.get("state") or []
    for number, entry in enumerate(entries):
        if "location" in entry:
            location = entry["location"]
            if last_location and location and entry.get("interpolate") is not False and last_t is not None:
                start = max(entry.get("viaStartTime") or last_t, last_t)
                state_id = entry.get("id") or str(number)
                later = entries[number + 1]["t"] if number + 1 < len(entries) else None
                out.append(
                    {
                        "id": f"{unit['id']}:{state_id}:leg",
                        "t": start,
                        "entityType": "unit",
                        "entityId": unit["id"],
                        "stateId": state_id,
                        "kinds": ["moving"],
                        "leg": {"start": start, "end": entry["t"], "earliest": last_t, "latest": later},
                        "positions": [last_location, location],
                    }
                )
            last_location = location
        last_t = entry["t"]


def _positions(geometry) -> list:
    """coordAll: every position of a GeoJSON geometry."""
    found: list = []

    def walk(coordinates) -> None:
        if isinstance(coordinates, list) and coordinates:
            if isinstance(coordinates[0], (int, float)):
                found.append(coordinates)
            else:
                for part in coordinates:
                    walk(part)

    if isinstance(geometry, dict):
        if geometry.get("type") == "GeometryCollection":
            for part in geometry.get("geometries") or []:
                found.extend(_positions(part))
        else:
            walk(geometry.get("coordinates"))
    return found


def item_positions(item: dict, current: bool = True) -> list:
    """getLayerItemPositions: where a map item is drawn, its timed shape now or, with
    ``current`` off, its base shape."""
    now = (item.get("_state") or {}) if current else {}
    if item.get("controlPoints") is not None:
        return now.get("controlPoints") or item.get("controlPoints") or []
    if item.get("kind") == "pointSymbol":
        position = now.get("position") or item.get("position")
        return [position] if position else []
    return _positions(now.get("geometry") or item.get("geometry"))


def build_index(state) -> ChangeIndex:
    """buildChangeIndex."""
    index = ChangeIndex()
    for unit in state.unit_map.values():
        if unit.get("state"):
            _unit_states(unit, index.states)
            _unit_legs(unit, index.legs)
    for item in state.layer_item_map.values():
        entries = item.get("state") or []
        if not entries:
            continue
        # The base shape: the index changes with edits only, where the item is now is
        # the in-view filter's business.
        positions = item_positions(item, current=False)
        for number, entry in enumerate(entries):
            state_id = entry.get("id") or str(number)
            index.states.append(
                {
                    "id": f"{item['id']}:{state_id}",
                    "t": entry["t"],
                    "entityType": "layerItem",
                    "entityId": item["id"],
                    "stateId": state_id,
                    "kinds": ["layerItem"],
                    "positions": positions,
                }
            )
    index.states.sort(key=lambda change: change["t"])
    index.legs.sort(key=lambda change: change["t"])
    index.state_times = [change["t"] for change in index.states]
    index.leg_times = [change["t"] for change in index.legs]
    index.max_leg_ms = max((leg["leg"]["end"] - leg["leg"]["start"] for leg in index.legs), default=0)
    return index


def query(
    index: ChangeIndex, start: int, end: int, include_moving: bool = False, skip_arrivals: bool = True
) -> list[dict]:
    """queryChangeIndex: every change in [start, end), oldest first. A leg under way when
    the range starts is listed at the range's start; one that arrives inside the range is
    left out unless asked for, since its arrival is a "location" change already."""
    states = index.states[bisect_left(index.state_times, start) : bisect_left(index.state_times, end)]
    if not include_moving:
        return states
    legs = []
    for position in range(bisect_left(index.leg_times, start - index.max_leg_ms), len(index.legs)):
        change = index.legs[position]
        leg = change["leg"]
        if leg["start"] >= end:
            break
        if leg["end"] <= start or (skip_arrivals and leg["end"] < end):
            continue
        legs.append({**change, "t": max(leg["start"], start)})
    # Both are in time order, legs still so after the clamp: merge them, a leg first only
    # when it is strictly earlier.
    merged = []
    i = j = 0
    while i < len(states) and j < len(legs):
        if legs[j]["t"] < states[i]["t"]:
            merged.append(legs[j])
            j += 1
        else:
            merged.append(states[i])
            i += 1
    return merged + states[i:] + legs[j:]


def merge_departures(changes: list[dict]) -> list[dict]:
    """mergeDepartures: a leg that sets off at a listed change of its unit goes on that
    change, as its ``departure``, so the unit has one row at that time, not two. Legs
    under way when the range starts keep their row."""
    rows = {
        (change["entityId"], change["t"]): position
        for position, change in enumerate(changes)
        if "leg" not in change and change["entityType"] == "unit"
    }
    departures: dict[int, dict] = {}
    for change in changes:
        if "leg" not in change or change["leg"]["start"] != change["t"]:
            continue
        position = rows.get((change["entityId"], change["t"]))
        if position is not None and position not in departures:
            departures[position] = change
    if not departures:
        return changes
    merged = {id(change) for change in departures.values()}
    out = []
    for position, change in enumerate(changes):
        if id(change) in merged:
            continue
        leg = departures.get(position)
        if leg is None:
            out.append(change)
        else:
            out.append(
                {
                    **change,
                    "kinds": [*change["kinds"], "moving"],
                    "departure": leg["leg"],
                    "positions": [*change["positions"], *leg["positions"]],
                }
            )
    return out


#: How many changes outside the window are tried against the filters before giving up.
END_SCAN_LIMIT = 5000


def next_change(index: ChangeIndex, t: int, accept) -> dict | None:
    """findNextChange: the first timed state at or after ``t`` that ``accept`` takes.
    Legs are left out, since each ends at a state."""
    first = bisect_left(index.state_times, t)
    for change in index.states[first : first + END_SCAN_LIMIT]:
        if accept(change):
            return change
    return None


def previous_change(index: ChangeIndex, t: int, accept) -> dict | None:
    """findPreviousChange: the last timed state before ``t`` that ``accept`` takes."""
    last = bisect_left(index.state_times, t)
    for change in reversed(index.states[max(0, last - END_SCAN_LIMIT) : last]):
        if accept(change):
            return change
    return None


def shown_time(change: dict) -> int:
    """atStart: when the change happens; a leg under way, when it set off."""
    leg = change.get("leg")
    return leg["start"] if leg and leg["start"] < change["t"] else change["t"]


def in_view(change: dict, bbox: tuple[float, float, float, float], current_positions: list | None = None) -> bool:
    """isChangeInView: the change happens inside ``bbox`` (west, south, east, north), or
    its unit or map item is there now."""
    west, south, east, north = bbox

    def inside(position) -> bool:
        lon, lat = position[0], position[1]
        if lat < south or lat > north:
            return False
        # A view across the antimeridian reports west or east beyond 180.
        return any(west <= value <= east for value in (lon, lon - 360, lon + 360))

    return any(inside(position) for position in current_positions or []) or any(
        inside(position) for position in change["positions"]
    )


def count_kinds(changes: list[dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for change in changes:
        for kind in change["kinds"]:
            counts[kind] = counts.get(kind, 0) + 1
    return counts


def details(change: dict, unit_name, status_name, format_time) -> list[str]:
    """formatChangeDetails: short notes on what the change does."""
    notes = []
    if change.get("leg"):
        notes.append(f"{format_time(change['leg']['start'])} → {format_time(change['leg']['end'])}")
    if change.get("departure"):
        notes.append(f"until {format_time(change['departure']['end'])}")
    via = change.get("viaCount")
    if via:
        notes.append(f"via {via} waypoint{'' if via == 1 else 's'}")
    if change.get("status"):
        notes.append(f"status {status_name(change['status'])}")
    if change.get("reinforcedStatus"):
        notes.append(f"reinforced {change['reinforcedStatus']}")
    origin, target = change.get("hierarchyFromId"), change.get("hierarchyParentId")
    if target:
        name = unit_name(target)
        notes.append(f"{unit_name(origin)} → {name}" if origin and origin != target else f"→ {name}")
    lines = change.get("resourceLineCount")
    if lines:
        notes.append(f"{lines} resource line{'' if lines == 1 else 's'}")
    return notes
