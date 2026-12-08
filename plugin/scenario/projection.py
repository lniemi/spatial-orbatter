"""Scenario time: what every unit, layer and layer item looks like at one instant.

Ports of orbat-mapper 1.35.0's ``setCurrentTime`` and ``computeUnitStateAt``
(src/scenariostore/time.ts), ``syncTimedHierarchyProjection`` (hierarchy.ts) and the
layer-item fold (src/types/scenarioLayerItems.ts). These functions write only derived
data: ``_state``, ``_hidden``, a unit's effective ``_pid``/``_sid``/``_gid`` and the
effective ``subUnits`` lists. Authored data is never touched, so none of this belongs
in the undo history.
"""

from __future__ import annotations

import bisect
from typing import Any

from plugin.scenario.codec import RESOURCE_KINDS, ScenarioState
from plugin.scenario.sidc import set_sid
from plugin.timeline.projection import MIN_TIME, Along

MAX_TIME = 2**53 - 1


def _coalesce(*values: Any) -> Any:
    """JavaScript's ``a ?? b``: the first value that is not None."""
    return next((value for value in values if value is not None), None)


def create_initial_state(unit: dict) -> dict | None:
    """The state before any timeline entry, or None for a unit with nothing to show."""
    if not (
        unit.get("location")
        or "reinforcedStatus" in unit
        or unit.get("equipment")
        or unit.get("personnel")
        or unit.get("supplies")
    ):
        return None
    return {
        "t": MIN_TIME,
        "location": unit.get("location"),
        "type": "initial",
        "sidc": unit.get("sidc"),
        "symbolRotation": 0,
        "reinforcedStatus": unit.get("reinforcedStatus"),
        "equipment": list(unit["equipment"]) if unit.get("equipment") is not None else None,
        "personnel": list(unit["personnel"]) if unit.get("personnel") is not None else None,
        "supplies": list(unit["supplies"]) if unit.get("supplies") is not None else None,
    }


def _apply_resource_update(target: list | None, updates: list | None) -> None:
    """``update`` replaces fields on the entries it names."""
    if not updates or target is None:
        return
    for update in updates:
        for index, entry in enumerate(target):
            if entry.get("id") == update.get("id"):
                target[index] = {**entry, **update}
                break


def _apply_resource_diff(target: list | None, diffs: list | None) -> None:
    """``diff`` adds an ``onHand`` delta; ``onHand`` starts from ``count``."""
    if not diffs or target is None:
        return
    for diff in diffs:
        for index, entry in enumerate(target):
            if entry.get("id") == diff.get("id"):
                on_hand = _coalesce(entry.get("onHand"), entry.get("count"), 0) + (diff.get("onHand") or 0)
                target[index] = {**entry, "onHand": on_hand}
                break


def _leg_ending_at(origin: Any, origin_time: int | None, leg_end: dict) -> tuple[int, int, list] | None:
    """``legEndingAt``: (start, end, path) of the movement that ends at the entry
    ``leg_end``, from ``origin``, the location the unit has before it, which an entry at
    ``origin_time`` set. There is none when either end has no location, when the entry
    says not to interpolate, or when there is no start time: the base location has no
    time, so a leg from it only exists when the entry gives a ``viaStartTime``."""
    start = leg_end.get("viaStartTime")
    if start is None:
        start = origin_time
    if not origin or not leg_end.get("location") or leg_end.get("interpolate") is False or start is None:
        return None
    return start, leg_end["t"], [origin, *(leg_end.get("via") or []), leg_end["location"]]


def unit_state_at(unit: dict, timestamp: int, legs: dict | None = None) -> tuple[dict | None, float, float]:
    """``computeUnitStateAt``: the unit's state at ``timestamp`` and the span, from
    inclusive to until exclusive, over which that state stays the same (empty for an
    interpolated one, which changes with every timestamp).

    Every field steps except ``location``, which moves at constant speed along the
    great circle through the via points. A leg runs between the entries that set or
    remove the location: one without a location, such as a status change, neither starts
    nor ends it. A unit found on a leg leaves in ``legs`` what moving it along that leg
    takes (unit_on_leg)."""
    since, until = float("-inf"), float("inf")
    current = create_initial_state(unit)
    # When the entry that set the current location did so.
    location_time: int | None = None
    entries = unit.get("state") or []
    for index, entry in enumerate(entries):
        if entry["t"] <= timestamp:
            since = entry["t"]
            update, diff = entry.get("update"), entry.get("diff")
            if update or diff:
                for kind in RESOURCE_KINDS:
                    target = current.get(kind) if current else None
                    _apply_resource_update(target, (update or {}).get(kind))
                    _apply_resource_diff(target, (diff or {}).get(kind))
            current = {**(current or {}), **{k: v for k, v in entry.items() if k not in ("diff", "update")}}
            if "location" in entry:
                location_time = entry["t"]
            continue
        # The leg ends at the next entry that sets or removes the location.
        leg_end = next((later for later in entries[index:] if "location" in later), None)
        leg = _leg_ending_at(current.get("location") if current else None, location_time, leg_end) if leg_end else None
        if leg is not None and leg[0] <= timestamp and leg[1] > leg[0]:
            start, end, path = leg
            along = Along(path)
            speed = along.length / (end - start)
            position = along.at(speed * (timestamp - start))
            if legs is not None:
                # Good from the later of the leg's start and the last entry applied, until
                # the next entry of any kind.
                legs[unit["id"]] = (max(start, since), entry["t"], start, along, speed)
            current = {**current, "t": timestamp, "location": position, "type": "interpolated"}
            until = since
        else:
            via_start = leg_end.get("viaStartTime") if leg_end else None
            until = min(entry["t"], via_start) if via_start is not None and via_start > timestamp else entry["t"]
        break
    return current, since, until


def unit_on_leg(unit: dict, timestamp: int, leg: tuple) -> bool:
    """Move a unit along the leg unit_state_at found it on, when ``timestamp`` is still
    within it: the state it has, which is that leg's with its side's identity already on
    the symbol, with the new place, without walking its timeline again. Playback moves a
    thousand units a tick this way."""
    since, until, start, along, speed = leg
    if not since <= timestamp < until:
        return False
    unit["_state"] = {**unit["_state"], "t": timestamp, "location": along.at(speed * (timestamp - start))}
    return True


def project_unit(unit: dict, timestamp: int, windows: dict | None = None, legs: dict | None = None) -> None:
    """Set ``unit["_state"]`` for ``timestamp`` (unit_state_at) and, in ``windows``, note
    the span over which it holds, so a later time inside it need not project the unit;
    in ``legs``, the leg it is moving along, if it is."""
    if legs is not None:
        legs.pop(unit["id"], None)
    current, since, until = unit_state_at(unit, timestamp, legs)
    unit["_state"] = current
    if windows is not None:
        if since < until:
            windows[unit["id"]] = (since, until)
        else:
            windows.pop(unit["id"], None)


def _project_item_state(item: dict, timestamp: int) -> dict:
    current: dict[str, Any] = {"t": MIN_TIME}
    if item.get("kind") == "geometry":
        current["geometry"] = item.get("geometry")
    for entry in item.get("state") or []:
        if entry["t"] > timestamp:
            break
        rest = {k: v for k, v in entry.items() if k not in ("id", "patch")}
        current = {**current, **rest, **(entry.get("patch") or {})}
    return current


def _item_hidden(item: dict, timestamp: int) -> bool:
    """Hidden outside the ``visibleFromT`` (inclusive) to ``visibleUntilT`` (exclusive)
    window or when ``isHidden``; a timed patch of any of the three wins over the item's
    own. Inclusive from, so an item stamped with an event's time shows at that event."""
    projected = item.get("_state") or {}
    visible_from = _coalesce(projected.get("visibleFromT"), item.get("visibleFromT"), MIN_TIME)
    visible_until = _coalesce(projected.get("visibleUntilT"), item.get("visibleUntilT"), MAX_TIME)
    is_hidden = _coalesce(projected.get("isHidden"), item.get("isHidden"))
    return timestamp < visible_from or timestamp >= visible_until or bool(is_hidden)


def project_layers(state: ScenarioState, timestamp: int) -> None:
    """Project every layer and layer item, and note in ``state.layer_time_marks`` the
    times at which any of them shows, goes or changes: a move of the clock that crosses
    none of them leaves the layers as they are (project)."""
    marks = set()
    for layer in state.layer_stack_map.values():
        if layer.get("kind") != "overlay":
            continue
        visible_from = _coalesce(layer.get("visibleFromT"), MIN_TIME)
        visible_until = _coalesce(layer.get("visibleUntilT"), MAX_TIME)
        marks.add(visible_from)
        marks.add(visible_until)
        layer["_hidden"] = timestamp < visible_from or timestamp >= visible_until
        for item_id in layer.get("items") or []:
            item = state.layer_item_map.get(item_id)
            if item is None:
                continue
            entries = item.get("state")
            if entries:
                item["_state"] = _project_item_state(item, timestamp)
                for entry in entries:
                    marks.add(entry["t"])
                    # A timed change can move the times the item shows from and until.
                    for timed in (entry, entry.get("patch") or {}):
                        marks.add(timed.get("visibleFromT"))
                        marks.add(timed.get("visibleUntilT"))
            else:
                # A cleared state leaves nothing projected, not the last entry's geometry.
                item.pop("_state", None)
            marks.add(item.get("visibleFromT"))
            marks.add(item.get("visibleUntilT"))
            item["_hidden"] = _item_hidden(item, timestamp)
    state.layer_time_marks = sorted(mark for mark in marks if isinstance(mark, (int, float)))
    state.layers_projection += 1


# ---------------------------------------------------------------------------
# Timed hierarchy (hierarchy.ts)
# ---------------------------------------------------------------------------


def _entity(state: ScenarioState, entity_id: Any) -> dict | None:
    if entity_id in state.unit_map:
        return state.unit_map[entity_id]
    if entity_id in state.side_group_map:
        return state.side_group_map[entity_id]
    return state.side_map.get(entity_id)


def _context_from_parent(state: ScenarioState, parent: dict) -> tuple[dict, dict | None] | None:
    if "groups" in parent:
        return parent, None
    if "sidc" not in parent:
        side = state.side_map.get(parent.get("_pid"))
        return (side, parent) if side else None
    side = state.side_map.get(parent.get("_sid"))
    if side is None:
        return None
    group = state.side_group_map.get(parent.get("_gid")) if parent.get("_gid") else None
    return side, group


def _sync_projected_sidc(unit: dict, side: dict) -> None:
    """A unit wears its effective side's identity from the moment it belongs to it."""
    identity = side.get("standardIdentity")
    current = unit.get("_state")
    previous = _coalesce((current or {}).get("sidc"), unit.get("sidc"))
    if not identity or not previous:
        return
    projected = set_sid(previous, identity)
    if projected == previous:
        return
    current = current or {}
    unit["_state"] = {
        "t": _coalesce(current.get("t"), MIN_TIME),
        **current,
        "sidc": projected,
        "symbolRotation": _coalesce(current.get("symbolRotation"), 0),
        "type": _coalesce(current.get("type"), "initial"),
    }


def _set_subtree_context(state: ScenarioState, unit_id: str, parent_id: str, side: dict, group: dict | None) -> None:
    unit = state.unit_map.get(unit_id)
    if unit is None:
        return
    unit["_pid"] = parent_id
    unit["_sid"] = side["id"]
    unit["_gid"] = group["id"] if group else None
    _sync_projected_sidc(unit, side)
    for child_id in unit["subUnits"]:
        _set_subtree_context(state, child_id, unit_id, side, group)


def reset_effective_hierarchy(state: ScenarioState) -> None:
    for side in state.side_map.values():
        side["subUnits"] = list(side["_baseSubUnits"])
    for group in state.side_group_map.values():
        group["subUnits"] = list(group["_baseSubUnits"])
    for unit in state.unit_map.values():
        unit["_pid"] = unit.get("_basePid", unit.get("_pid"))
        unit["subUnits"] = list(unit["_baseSubUnits"])
    for side_id in state.sides:
        side = state.side_map.get(side_id)
        if side is None:
            continue
        for group_id in side["groups"]:
            group = state.side_group_map.get(group_id)
            if group is None:
                continue
            for unit_id in group["subUnits"]:
                _set_subtree_context(state, unit_id, group_id, side, group)
        for unit_id in side["subUnits"]:
            _set_subtree_context(state, unit_id, side_id, side, None)


def _is_descendant(state: ScenarioState, candidate_id: Any, ancestor_id: str) -> bool:
    stack = list((state.unit_map.get(ancestor_id) or {}).get("subUnits") or [])
    while stack:
        current_id = stack.pop()
        if current_id == candidate_id:
            return True
        current = state.unit_map.get(current_id)
        if current:
            stack.extend(current["subUnits"])
    return False


def _resolve_destination(
    state: ScenarioState, target_id: Any, placement: Any, parent_id: Any
) -> tuple[dict, int] | None:
    target = _entity(state, target_id)
    if target is None:
        if not parent_id:
            return None
        fallback = _entity(state, parent_id)
        return (fallback, len(fallback["subUnits"])) if fallback else None
    if placement == "on":
        return target, len(target["subUnits"])
    if "sidc" not in target:
        return None
    parent = _entity(state, _coalesce(parent_id, target.get("_pid")))
    if parent is None:
        return None
    if target_id not in parent["subUnits"]:
        return parent, len(parent["subUnits"])
    index = parent["subUnits"].index(target_id)
    return parent, index + 1 if placement == "below" else index


def _apply_timed_move(state: ScenarioState, unit_id: str, hierarchy: dict) -> None:
    unit = state.unit_map.get(unit_id)
    if unit is None:
        return
    target_id = hierarchy.get("targetId")
    # A move into the unit itself or its own subtree, or to a place that no longer
    # exists, is skipped; ORBAT Mapper logs it and does the same.
    if target_id == unit_id or _is_descendant(state, target_id, unit_id):
        return
    destination = _resolve_destination(state, target_id, hierarchy.get("placement"), hierarchy.get("parentId"))
    if destination is None:
        return
    parent, index = destination
    context = _context_from_parent(state, parent)
    if context is None:
        return
    old_parent = _entity(state, unit.get("_pid"))
    if old_parent is not None and unit_id in old_parent["subUnits"]:
        old_parent["subUnits"].remove(unit_id)
    parent["subUnits"].insert(max(0, min(index, len(parent["subUnits"]))), unit_id)
    _set_subtree_context(state, unit_id, parent["id"], *context)


def _timed_moves(state: ScenarioState) -> list[tuple]:
    """Every timed move in the tree, in the order ORBAT Mapper applies them: by time,
    then the entry's place in its unit's timeline, then the unit's id."""
    moves = []
    for unit in state.unit_map.values():
        for index, entry in enumerate(unit.get("state") or []):
            if entry.get("hierarchy"):
                moves.append((entry["t"], index, str(unit["id"]).casefold(), str(unit["id"]), entry["hierarchy"]))
    moves.sort(key=lambda move: move[:4])
    return moves


def sync_timed_hierarchy(state: ScenarioState, timestamp: int, force: bool = False, units: list | None = None) -> bool:
    """Re-project the effective tree when ``timestamp`` crosses a hierarchy change, and
    say so with True. When it does not, ``units`` names the only ones whose symbol may
    need its side's identity again: those just projected, on a move of the clock with no
    edit before it."""
    if state.hierarchy_dirty or state.hierarchy_moves is None:
        state.hierarchy_moves = _timed_moves(state)
        state.hierarchy_change_timestamps = [move[0] for move in state.hierarchy_moves]
        state.hierarchy_unit_ids = {move[3] for move in state.hierarchy_moves}
        state.hierarchy_dirty = True
    # How many of the moves have happened by now: they are in time order.
    bucket = bisect.bisect_right(state.hierarchy_change_timestamps, timestamp)
    if not force and not state.hierarchy_dirty and bucket == state.hierarchy_bucket:
        for unit in state.unit_map.values() if units is None else units:
            side = state.side_map.get(unit.get("_sid"))
            if side:
                _sync_projected_sidc(unit, side)
        return False
    if force or state.hierarchy_dirty or bucket < state.hierarchy_bucket:
        # From the tree as authored: after an edit, or when the clock went back.
        reset_effective_hierarchy(state)
        applied = 0
    else:
        # The clock went forward over more moves: they go on top of the tree as it
        # stands, which has every earlier one. Laying the whole tree out again for each
        # was 15 ms of a playback frame at 2,000 units. The units just projected take
        # their side's identity first, as the full layout would give it to every unit.
        applied = state.hierarchy_bucket
        for unit in state.unit_map.values() if units is None else units:
            side = state.side_map.get(unit.get("_sid"))
            if side:
                _sync_projected_sidc(unit, side)
    for move in state.hierarchy_moves[applied:bucket]:
        _apply_timed_move(state, move[3], move[4])
    state.hierarchy_bucket = bucket
    state.hierarchy_dirty = False
    return True


def project_units(state: ScenarioState, unit_ids, timestamp: int) -> bool:
    """Project only ``unit_ids``, for a step that changed nothing else: each unit's state
    comes from its own fields. False, with nothing done, when the tree may have to move
    too: a changed unit whose timeline moves it in the tree, or did when last scanned."""
    if state.hierarchy_dirty or not state.hierarchy_unit_ids.isdisjoint(unit_ids):
        return False
    units = [state.unit_map.get(unit_id) for unit_id in unit_ids]
    if any(unit is None or any(entry.get("hierarchy") for entry in unit.get("state") or []) for unit in units):
        return False
    # Their timelines may have other times now.
    state.unit_time_index = None
    state.time_changed_units = None
    for unit in units:
        project_unit(unit, timestamp, state.unit_state_windows, state.unit_legs)
        side = state.side_map.get(unit.get("_sid"))
        if side:
            _sync_projected_sidc(unit, side)
    return True


def _unit_time_index(state: ScenarioState) -> tuple[list, list]:
    """Every time at which a unit's state changes other than by moving along a leg, in
    order, with the unit of each: its timeline entries' times and the times their
    movements start (unit_state_at's windows and legs begin and end at no others)."""
    marks = []
    for unit in state.unit_map.values():
        unit_id = unit["id"]
        for entry in unit.get("state") or []:
            marks.append((entry["t"], unit_id))
            via_start = entry.get("viaStartTime")
            if via_start is not None:
                marks.append((via_start, unit_id))
    marks.sort(key=lambda mark: mark[0])
    return [mark[0] for mark in marks], [mark[1] for mark in marks]


def _crossed(marks: list, earlier: float, later: float) -> tuple[int, int]:
    """The slice of ``marks`` (in order) after ``earlier`` up to and including ``later``:
    what a move of the clock between the two, either way, takes effect or undoes."""
    return bisect.bisect_right(marks, earlier), bisect.bisect_right(marks, later)


def project(state: ScenarioState, timestamp: int, force_hierarchy: bool = False, only_time: bool = False) -> None:
    """``setCurrentTime``: project every unit, the tree, then layers and their items.
    With ``only_time``, for a move of the clock with no edit since the last projection,
    only what the move changes is projected: the units on a leg, which move along it,
    the units one of whose times the clock crossed (``canKeepCurrentState`` for the
    rest), and the layers when it crossed one of theirs. ``state.time_changed_units``
    then lists the units it changed."""
    windows, legs = state.unit_state_windows, state.unit_legs
    earlier, later = sorted((state.current_time, timestamp))
    index = state.unit_time_index if only_time else None
    if index is None:
        if not only_time:
            # An edit may have removed units and changed any timeline.
            windows.clear()
            legs.clear()
        rebuilt = moved = []
        for unit in state.unit_map.values():
            if only_time:
                window = windows.get(unit["id"])
                if window is not None and window[0] <= timestamp < window[1]:
                    continue
                leg = legs.get(unit["id"])
                if leg is not None and unit_on_leg(unit, timestamp, leg):
                    continue
            project_unit(unit, timestamp, windows, legs)
            rebuilt.append(unit)
        state.unit_time_index = _unit_time_index(state) if only_time else None
        state.time_changed_units = None
    else:
        times, unit_ids = index
        first, last = _crossed(times, earlier, later)
        unit_map = state.unit_map
        rebuilt = []
        crossed = set()
        for unit_id in unit_ids[first:last]:
            if unit_id not in crossed:
                crossed.add(unit_id)
                unit = unit_map[unit_id]
                project_unit(unit, timestamp, windows, legs)
                rebuilt.append(unit)
        moved = list(rebuilt)
        for unit_id, leg in list(legs.items()):
            if unit_id in crossed:
                continue
            unit = unit_map[unit_id]
            if not unit_on_leg(unit, timestamp, leg):
                project_unit(unit, timestamp, windows, legs)
                rebuilt.append(unit)
            moved.append(unit)
        state.time_changed_units = moved
    # Each unit's state, side and group before the tree may be laid out again, to tell
    # afterwards which units that changed (only looked at when it was).
    moved = state.time_changed_units
    replays = moved is not None and (
        force_hierarchy
        or state.hierarchy_dirty
        or bisect.bisect_right(state.hierarchy_change_timestamps, timestamp) != state.hierarchy_bucket
    )
    before = (
        {unit["id"]: (unit.get("_state"), unit.get("_sid"), unit.get("_gid")) for unit in state.unit_map.values()}
        if replays
        else None
    )
    state.time_rehomed_units = ()
    if sync_timed_hierarchy(state, timestamp, force=force_hierarchy, units=rebuilt if only_time else None):
        # The tree was laid out again: a unit may wear another side's identity now.
        # Replaying the moves stamps a unit with each side it passed through, and a unit
        # on a leg carries its state from one move of the clock to the next, so each
        # starts again from its timeline and its side now.
        for unit_id in list(legs):
            unit = state.unit_map[unit_id]
            project_unit(unit, timestamp, windows, legs)
            side = state.side_map.get(unit.get("_sid"))
            if side:
                _sync_projected_sidc(unit, side)
        if before is None:
            state.time_changed_units = None
        else:
            listed = {id(unit) for unit in moved}
            rehomed = set()
            for unit in state.unit_map.values():
                state_before, side_before, group_before = before[unit["id"]]
                if unit.get("_sid") != side_before or unit.get("_gid") != group_before:
                    rehomed.add(unit["id"])
                elif unit.get("_state") is state_before:
                    continue
                if id(unit) not in listed:
                    moved.append(unit)
            state.time_rehomed_units = rehomed
    marks = state.layer_time_marks
    if not only_time or marks is None or len(set(_crossed(marks, earlier, later))) > 1:
        project_layers(state, timestamp)
    state.current_time = timestamp
