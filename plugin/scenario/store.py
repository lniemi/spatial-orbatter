"""The scenario store: ORBAT Mapper's scenario model and its editing operations.

A port of orbat-mapper 1.4.12's store (src/scenariostore/). The state is the
normalized form from :mod:`plugin.scenario.codec`; the operations keep ORBAT Mapper's
semantics (unitManipulations.ts, unitStateManipulations.ts, geo.ts, time.ts) under
snake_case names, and each one is a single undoable step. Pure Python: the QGIS side
subscribes and redraws.

Operations change authored data only through ``_set`` and ``_delete``, which record
the old value for undo. Derived fields (``_state``, ``_pid``/``_sid``/``_gid``, the
effective ``subUnits``) are recomputed by :mod:`plugin.scenario.projection` after
every change. Stored lists and dicts are never mutated in place, so a recorded old
value stays what it was.
"""

from __future__ import annotations

import calendar
import copy
import itertools
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterator

from plugin.scenario import codec, feature_state_geometry, projection, track_points, unit_filters
from plugin.scenario.codec import RESOURCE_KINDS, ScenarioState, new_id
from plugin.scenario.control_measures import (
    belongs_in_control_measure_layer,
    is_control_measure,
    is_control_measure_layer,
)
from plugin.scenario.sidc import CUSTOM_SYMBOL_PREFIX, SYMBOL_FILL_COLORS, set_sid, subordinate_sidc
from plugin.scenario.track_assignment import is_assignable_track, track_states
from plugin.timeline.projection import parse_time, resolve_time_zone

_MISSING = object()

#: The scenario's catalogues by the name the store's catalogue operations take: the state
#: map, the name a new entry gets in ORBAT Mapper, and what the undo steps call an entry.
CATALOGS = {
    "equipment": ("equipment_map", "Equipment", "equipment category"),
    "personnel": ("personnel_map", "Personnel", "personnel category"),
    "supplies": ("supply_category_map", "Supply", "supply category"),
    "supplyClasses": ("supply_class_map", "Supply Class", "supply class"),
    "supplyUoMs": ("supply_uom_map", "Supply UoM", "unit of measure"),
    "statuses": ("unit_status_map", "Status", "unit status"),
    "rangeRingGroups": ("range_ring_group_map", "Group", "range ring group"),
    "symbolFillColors": ("symbol_fill_color_map", "Custom color", "symbol fill color"),
    "customSymbols": ("custom_symbol_map", "Custom Symbol", "custom symbol"),
}


@dataclass
class Changes:
    """What one committed step, undo, redo or time change touched."""

    label: str = ""
    structure: bool = False  # sides, groups or the unit tree
    units: set = field(default_factory=set)  # units whose own fields or timeline changed
    events: bool = False
    layers: bool = False
    catalogs: bool = False
    info: bool = False
    time: bool = False  # the current time moved
    everything: bool = False  # undo, redo or a newly loaded scenario


@dataclass
class _Step:
    label: str
    changes: Changes
    #: (target, key, old value, new value, position of a deleted dict key or None)
    patches: list = field(default_factory=list)
    revision_before: int = 0
    revision_after: int = 0


def _read(target: Any, key: Any) -> Any:
    if isinstance(target, dict):
        return target.get(key, _MISSING)
    return getattr(target, key)


def _assign(target: Any, key: Any, value: Any) -> None:
    if isinstance(target, dict):
        if value is _MISSING:
            target.pop(key, None)
        else:
            target[key] = value
    else:
        setattr(target, key, value)


#: How far ``duplicate_feature`` shifts a copy when no map measured 24 px for it (geo.ts).
DUPLICATE_FALLBACK_DELTA = (0.0001, -0.0001)
#: What updateTacticalGraphic writes of a control measure (TACTICAL_GRAPHIC_UPDATE_FIELDS).
CONTROL_MEASURE_FIELDS = (
    "controlPoints",
    "options",
    "textAmplifiers",
    "amplifierPlacements",
    "style",
    "standardIdentity",
    "colorMode",
    "status",
)
#: Layer and feature fields that hold times.
LAYER_TIME_KEYS = ("visibleFromT", "visibleUntilT")
#: What a map layer keeps on its stack entry as well as in its source
#: (assignReferenceLayerSharedFields).
REFERENCE_SHARED_KEYS = ("name", "description", "attributions", "externalUrl", *LAYER_TIME_KEYS, "isHidden", "opacity")


def _duplicate_name(name: str | None, siblings: set) -> str:
    """``duplicateName``: "Obs post" gives "Obs post (2)", "Obs post (2)" the next free
    number, and a nameless feature "Untitled (2)"."""
    source = (name or "").strip() or "Untitled"
    match = re.fullmatch(r"(.*) \((\d+)\)", source)
    base = match.group(1) if match else source
    counter = int(match.group(2)) + 1 if match else 2
    while f"{base} ({counter})" in siblings:
        counter += 1
    return f"{base} ({counter})"


def _offset_positions(coordinates: Any, delta: tuple[float, float]) -> None:
    if not isinstance(coordinates, list) or not coordinates:
        return
    if isinstance(coordinates[0], (int, float)):
        coordinates[0] += delta[0]
        coordinates[1] += delta[1]
        return
    for part in coordinates:
        _offset_positions(part, delta)


def _offset_geometry(geometry: dict | None, delta: tuple[float, float]) -> None:
    """Every position of a GeoJSON geometry shifted by ``delta``, in place."""
    if not geometry:
        return
    for part in geometry.get("geometries") or []:
        _offset_geometry(part, delta)
    _offset_positions(geometry.get("coordinates"), delta)


def _offset_control_measure(source: dict, delta: tuple[float, float]) -> None:
    """A control measure's control points and moved label anchors, or a point symbol's
    position, shifted by ``delta``, in place; an anchor is a bare [lon, lat] or has a
    ``position``."""
    _offset_positions(source.get("controlPoints"), delta)
    _offset_positions(source.get("position"), delta)
    for placement in (source.get("amplifierPlacements") or {}).values():
        _offset_positions(placement.get("position") if isinstance(placement, dict) else placement, delta)


def _insert(target: dict, key: Any, value: Any, position: int) -> None:
    """A deleted key put back where it was, so an undo restores the order too: catalogues
    are saved in their maps' order."""
    items = list(target.items())
    items.insert(position, (key, value))
    target.clear()
    target.update(items)


def _moved(items: list, element: Any, delta: int) -> list:
    """``moveElement``: ``element`` swapped with its neighbour ``delta`` steps away."""
    result = list(items)
    if element not in result:
        return result
    index = result.index(element)
    other = index + delta
    if other < 0 or other >= len(result):
        return result
    result[index], result[other] = result[other], result[index]
    return result


def _merge_by_id(first: list, second: list) -> list:
    """``mergeArray(a, b, "id")``: entries of ``second`` replace those of ``first``."""
    merged = {entry.get("id"): entry for entry in first}
    for entry in second:
        merged[entry.get("id")] = entry
    return list(merged.values())


def _is_not_empty_entry(entry: dict) -> bool:
    return (
        any(
            entry.get(key) is not None
            for key in ("update", "diff", "location", "symbolOptions", "textAmplifiers", "hierarchy")
        )
        or "symbolRotation" in entry
        or bool(entry.get("sidc") or entry.get("status") or entry.get("reinforcedStatus"))
    )


def _pruned_entries(unit: dict, entries: list) -> list:
    """``removeUnusedUnitStateEntries``: drop references to resources the unit no
    longer holds, then every entry left with nothing in it."""
    held = {kind: {e["id"] for e in unit.get(kind) or []} for kind in RESOURCE_KINDS}
    pruned = []
    for entry in entries:
        entry = dict(entry)
        for block in ("update", "diff"):
            toe = entry.get(block)
            if not toe:
                continue
            kept = {
                kind: [e for e in toe[kind] if e.get("id") in held[kind]] for kind in RESOURCE_KINDS if toe.get(kind)
            }
            kept = {kind: values for kind, values in kept.items() if values}
            if kept:
                entry[block] = kept
            else:
                entry.pop(block)
        if _is_not_empty_entry(entry):
            pruned.append(entry)
    return pruned


class ScenarioStore:
    def __init__(self, state: ScenarioState) -> None:
        self.state = state
        self.revision = 0
        self._revision_counter = itertools.count(1)
        self._undo: list[_Step] = []
        self._redo: list[_Step] = []
        self._step: _Step | None = None
        self._listeners: list[Callable[[Changes], None]] = []
        # Told the scenario event the clock was sent to (onGoToScenarioEventEvent).
        self._event_listeners: list[Callable[[dict], None]] = []
        # ORBAT Mapper numbers unnamed new and cloned units with one running counter.
        self._name_counter = itertools.count(1)
        projection.project(state, state.current_time, force_hierarchy=True)

    @classmethod
    def from_scenario(cls, scenario: dict) -> ScenarioStore:
        return cls(codec.state_from_scenario(scenario))

    def to_scenario(self) -> dict:
        return codec.scenario_from_state(self.state)

    # -- change notification --------------------------------------------------

    def subscribe(self, listener: Callable[[Changes], None]) -> None:
        self._listeners.append(listener)

    def unsubscribe(self, listener: Callable[[Changes], None]) -> None:
        if listener in self._listeners:
            self._listeners.remove(listener)

    def _notify(self, changes: Changes) -> None:
        for listener in list(self._listeners):
            listener(changes)

    # -- transactions, undo and redo -------------------------------------------

    @contextmanager
    def transaction(self, label: str) -> Iterator[Changes]:
        """One undo step. A transaction opened inside another joins the outer one."""
        if self._step is not None:
            yield self._step.changes
            return
        step = _Step(label, Changes(label))
        self._step = step
        try:
            yield step.changes
        except BaseException:
            self._step = None
            self._revert(step)
            self._reproject()
            raise
        self._step = None
        if not step.patches:
            return
        step.revision_before = self.revision
        step.revision_after = self.revision = next(self._revision_counter)
        self._undo.append(step)
        self._redo.clear()
        self._reproject(step.changes)
        self._notify(step.changes)

    def _set(self, target: Any, key: Any, value: Any) -> None:
        if self._step is None:
            raise RuntimeError("scenario changes must happen inside store.transaction()")
        old = _read(target, key)
        if old is value or (isinstance(value, (str, int, float, bool)) and type(old) is type(value) and old == value):
            return
        _assign(target, key, value)
        self._step.patches.append((target, key, old, value, None))

    def _delete(self, target: dict, key: Any) -> None:
        if self._step is None:
            raise RuntimeError("scenario changes must happen inside store.transaction()")
        if key not in target:
            return
        position = list(target).index(key)
        old = target.pop(key)
        self._step.patches.append((target, key, old, _MISSING, position))

    def _revert(self, step: _Step) -> None:
        for target, key, old, _new, position in reversed(step.patches):
            if position is None:
                _assign(target, key, old)
            else:
                _insert(target, key, old, position)

    def _reproject(self, changes: Changes | None = None) -> None:
        only_layers = (
            changes is not None
            and (changes.layers or changes.events)
            and not (
                changes.structure
                or changes.units
                or changes.catalogs
                or changes.info
                or changes.time
                or changes.everything
            )
        )
        if only_layers:
            # A step that touched only layers, features or events leaves every unit and
            # the tree as projected: projecting 2,000 units again cost 36 ms a step.
            projection.project_layers(self.state, self.state.current_time)
            return
        only_units = (
            changes is not None
            and changes.units
            and not (changes.structure or changes.catalogs or changes.info or changes.time or changes.everything)
        )
        if only_units and projection.project_units(self.state, changes.units, self.state.current_time):
            # Likewise for a step that changed a few units' own fields or timelines.
            if changes.layers:
                projection.project_layers(self.state, self.state.current_time)
            return
        self.state.hierarchy_dirty = True
        projection.project(self.state, self.state.current_time)

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    @property
    def undo_label(self) -> str:
        return self._undo[-1].label if self._undo else ""

    @property
    def redo_label(self) -> str:
        return self._redo[-1].label if self._redo else ""

    def undo(self) -> bool:
        if self._step is not None or not self._undo:
            return False
        step = self._undo.pop()
        self._revert(step)
        self._redo.append(step)
        self.revision = step.revision_before
        self._reproject()
        self._notify(Changes(step.label, everything=True))
        return True

    def redo(self) -> bool:
        if self._step is not None or not self._redo:
            return False
        step = self._redo.pop()
        for target, key, _old, new, _position in step.patches:
            _assign(target, key, new)
        self._undo.append(step)
        self.revision = step.revision_after
        self._reproject()
        self._notify(Changes(step.label, everything=True))
        return True

    # -- queries ---------------------------------------------------------------

    def entity(self, entity_id: Any) -> dict | None:
        """The unit, side group or side with this id."""
        return projection._entity(self.state, entity_id)

    def walk_side(self, side_id: str) -> Iterator[tuple[dict, int, dict, dict | None, dict]]:
        """Every unit of a side in the effective tree, depth first, groups before the
        side's own units: ``(unit, level, parent, side_group, side)``."""
        side = self.state.side_map.get(side_id)
        if side is None:
            return

        def walk(unit_id: str, level: int, parent: dict, group: dict | None):
            unit = self.state.unit_map.get(unit_id)
            if unit is None:
                return
            yield unit, level, parent, group, side
            for child_id in unit["subUnits"]:
                yield from walk(child_id, level + 1, unit, group)

        for group_id in side["groups"]:
            group = self.state.side_group_map[group_id]
            for unit_id in group["subUnits"]:
                yield from walk(unit_id, 0, group, group)
        for unit_id in side["subUnits"]:
            yield from walk(unit_id, 0, side, None)

    def walk_sub_units(self, unit_id: str, include_parent: bool = False) -> Iterator[dict]:
        unit = self.state.unit_map.get(unit_id)
        if unit is None:
            return
        if include_parent:
            yield unit
        for child_id in unit["subUnits"]:
            yield from self.walk_sub_units(child_id, include_parent=True)

    def unit_hierarchy(self, entity_id: Any) -> tuple[dict | None, dict | None, list[dict]]:
        """``getUnitHierarchy``: (side, side group, parent units from the root down)."""
        state = self.state
        entity = self.entity(entity_id)
        parents: list[dict] = []
        current = state.unit_map.get(entity_id)
        while current is not None and current.get("_pid") in state.unit_map:
            current = state.unit_map[current["_pid"]]
            parents.append(current)
        parents.reverse()

        if parents:
            group_id = parents[0].get("_pid")
        elif entity is not None and "sidc" in entity:
            group_id = entity.get("_gid")
        elif entity is not None and entity_id in state.side_group_map:
            group_id = entity_id
        else:
            group_id = None
        group = state.side_group_map.get(group_id) if group_id else None

        if group is not None:
            side_id = group["_pid"]
        elif entity is not None and "sidc" in entity:
            side_id = entity.get("_sid")
        elif entity is not None and "_pid" in entity:
            side_id = entity["_pid"]
        else:
            side_id = entity_id if entity is not None else None
        return state.side_map.get(side_id), group, parents

    def combined_symbol_options(self, entity_id: str, ignore_unit: bool = False) -> dict:
        """``getCombinedSymbolOptions``: side, then group, then the unit's own options.

        ORBAT Mapper adds ``reinforcedReduced`` from the unit's current state; parent
        units do not cascade.
        """
        state = self.state
        if entity_id in state.unit_map:
            unit = state.unit_map[entity_id]
            side_id, group_id = unit.get("_sid"), unit.get("_gid")
            status = projection._coalesce(
                (unit.get("_state") or {}).get("reinforcedStatus"), unit.get("reinforcedStatus")
            )
        elif entity_id in state.side_group_map:
            unit = state.side_group_map[entity_id]
            side_id, group_id, status = unit["_pid"], entity_id, None
            ignore_unit = True
        else:
            return {}
        options = {
            **((state.side_map.get(side_id) or {}).get("symbolOptions") or {}),
            **((state.side_group_map.get(group_id) or {}).get("symbolOptions") or {}),
        }
        if not ignore_unit:
            options.update(unit.get("symbolOptions") or {})
            options["reinforcedReduced"] = {"Reinforced": "(+)", "Reduced": "(-)", "ReinforcedReduced": "(±)"}.get(
                status or "", ""
            )
        return options

    def unit_sidc(self, unit: dict) -> str:
        """The SIDC drawn now: the timeline's, restamped with the effective side's identity."""
        return projection._coalesce((unit.get("_state") or {}).get("sidc"), unit.get("sidc")) or ""

    def is_unit_locked(self, unit_id: str, exclude_unit: bool = False) -> bool:
        unit = self.state.unit_map.get(unit_id)
        if unit is None:
            return False
        locked = (self.state.side_map.get(unit.get("_sid")) or {}).get("locked") or (
            unit.get("_gid") and (self.state.side_group_map.get(unit["_gid"]) or {}).get("locked")
        )
        return bool(locked or (not exclude_unit and unit.get("locked")))

    def is_unit_hidden(self, unit_id: str) -> bool:
        unit = self.state.unit_map.get(unit_id)
        if unit is None:
            return False
        return bool(
            unit.get("isHidden")
            or (self.state.side_map.get(unit.get("_sid")) or {}).get("isHidden")
            or (unit.get("_gid") and (self.state.side_group_map.get(unit["_gid"]) or {}).get("isHidden"))
        )

    def visible_units(self) -> list[dict]:
        """``everyVisibleUnit``: units with a location now whose side and group show."""
        return [
            unit
            for unit in self.state.unit_map.values()
            if (unit.get("_state") or {}).get("location") and not self.is_unit_hidden(unit["id"])
        ]

    # -- scenario info and time ------------------------------------------------

    def update_scenario_info(self, data: dict) -> None:
        """Merge ``data`` into the scenario info; None removes a field."""
        info = dict(self.state.info)
        for key, value in data.items():
            if value is None:
                info.pop(key, None)
            else:
                info[key] = parse_time(value) if key == "startTime" else value
        with self.transaction("Update scenario info") as changes:
            self._set(self.state, "info", info)
            changes.info = True

    def time_zone(self):
        from zoneinfo import ZoneInfo

        try:
            return ZoneInfo(resolve_time_zone(self.state.info.get("timeZone") or "UTC"))
        except (KeyError, ValueError):
            return timezone.utc

    def set_current_time(self, timestamp: int) -> None:
        # Every edit projects what it touched, so only the time is new here.
        projection.project(self.state, int(timestamp), only_time=True)
        self._notify(Changes("Set time", time=True))

    def add_time(self, amount: int, unit: str, normalize: bool = False) -> None:
        """Step the clock like dayjs ``add``: seconds, minutes and hours as durations,
        days and longer on the scenario's calendar. ``normalize`` then sets the hour to
        12, which ORBAT Mapper does for its day steps."""
        if unit in ("second", "minute", "hour"):
            moment = datetime.fromtimestamp(self.state.current_time / 1000, timezone.utc)
            moment = (moment + timedelta(**{unit + "s": amount})).astimezone(self.time_zone())
        else:
            moment = datetime.fromtimestamp(self.state.current_time / 1000, self.time_zone())
            if unit in ("day", "week"):
                moment = moment + timedelta(days=amount * (7 if unit == "week" else 1))
            elif unit in ("month", "year"):
                months = moment.month - 1 + amount * (12 if unit == "year" else 1)
                year, month = moment.year + months // 12, months % 12 + 1
                moment = moment.replace(
                    year=year, month=month, day=min(moment.day, calendar.monthrange(year, month)[1])
                )
            else:
                raise ValueError(f"unknown time unit {unit!r}")
        if normalize:
            moment = moment.replace(hour=12)
        self.set_current_time(int(moment.timestamp() * 1000))

    def jump_to_next_state_change(self) -> None:
        """``jumpToNextEvent``: the earliest timeline entry of any unit after now."""
        now = self.state.current_time
        upcoming = [
            next((e["t"] for e in unit.get("state") or [] if e["t"] > now), None)
            for unit in self.state.unit_map.values()
        ]
        upcoming = [t for t in upcoming if t is not None]
        if upcoming:
            self.set_current_time(min(upcoming))

    def jump_to_prev_state_change(self) -> None:
        """``jumpToPrevEvent``, with its quirk: each unit offers its first earlier entry."""
        now = self.state.current_time
        earlier = [
            next((e["t"] for e in unit.get("state") or [] if e["t"] < now), None)
            for unit in self.state.unit_map.values()
        ]
        earlier = [t for t in earlier if t is not None]
        if earlier:
            self.set_current_time(max(earlier))

    def on_scenario_event_visited(self, listener: Callable[[dict], None]) -> None:
        self._event_listeners.append(listener)

    def go_to_scenario_event(self, event_id: str) -> dict | None:
        event = self.state.event_map.get(event_id)
        if event is not None:
            self.set_current_time(event["startTime"])
            for listener in list(self._event_listeners):
                listener(event)
        return event

    def go_to_next_scenario_event(self) -> dict | None:
        now = self.state.current_time
        event_id = next((e for e in self.state.events if self.state.event_map[e]["startTime"] > now), None)
        return self.go_to_scenario_event(event_id) if event_id else None

    def go_to_prev_scenario_event(self) -> dict | None:
        now = self.state.current_time
        event_id = next((e for e in reversed(self.state.events) if self.state.event_map[e]["startTime"] < now), None)
        return self.go_to_scenario_event(event_id) if event_id else None

    def time_histogram(self) -> tuple[dict[int, int], int]:
        """Timeline entries per hour (unit and layer-item states) and the peak count."""
        histogram: dict[int, int] = {}
        entries = [e for unit in self.state.unit_map.values() for e in unit.get("state") or []]
        entries += [e for item in self.state.layer_item_map.values() for e in item.get("state") or []]
        for entry in entries:
            hour = round(entry["t"] / 3600000) * 3600000
            histogram[hour] = histogram.get(hour, 0) + 1
        return histogram, max([1, *histogram.values()])

    # -- scenario settings -----------------------------------------------------

    def add_symbol_fill_color(self, code: str) -> None:
        """``addColorIfAbsent``: offer a picked fill colour in the scenario's list, unless a
        built-in or listed colour already has that code."""
        known = {color["code"].lower() for color in SYMBOL_FILL_COLORS}
        known |= {(color.get("code") or "").lower() for color in self.state.symbol_fill_color_map.values()}
        if not code or code.lower() in known:
            return
        color = {"id": new_id(), "text": f"Custom color ({code})", "code": code}
        with self.transaction("Add fill color") as changes:
            self._set(self.state.symbol_fill_color_map, color["id"], color)
            changes.catalogs = True

    # -- scenario events -------------------------------------------------------

    def _sorted_events(self) -> list:
        return sorted(self.state.events, key=lambda e: self.state.event_map[e]["startTime"])

    def add_scenario_event(self, event: dict) -> str:
        new_event = copy.deepcopy(event)
        if not new_event.get("id"):
            new_event["id"] = new_id()
        new_event["startTime"] = parse_time(new_event.get("startTime")) or self.state.current_time
        new_event.setdefault("_type", "scenario")
        with self.transaction("Add event") as changes:
            self._set(self.state.event_map, new_event["id"], new_event)
            self._set(self.state, "events", [*self.state.events, new_event["id"]])
            self._set(self.state, "events", self._sorted_events())
            changes.events = True
        return new_event["id"]

    def update_scenario_event(self, event_id: str, data: dict) -> None:
        event = self.state.event_map.get(event_id)
        if event is None or event.get("_type") != "scenario":
            return
        with self.transaction("Update event") as changes:
            for key, value in data.items():
                if value is None:
                    self._delete(event, key)
                else:
                    self._set(event, key, parse_time(value) if key == "startTime" else copy.deepcopy(value))
            if "startTime" in data:
                self._set(self.state, "events", self._sorted_events())
            changes.events = True

    def delete_scenario_event(self, event_id: str) -> None:
        if event_id not in self.state.event_map:
            return
        with self.transaction("Delete event") as changes:
            self._set(self.state, "events", [e for e in self.state.events if e != event_id])
            self._delete(self.state.event_map, event_id)
            changes.events = True

    # -- sides and side groups -------------------------------------------------

    def add_side(self, data: dict | None = None, add_default_group: bool = True) -> str:
        data = copy.deepcopy(data or {})
        side = {
            **data,
            "id": new_id(),
            "name": data.get("name") or "New side",
            "standardIdentity": data.get("standardIdentity") or "3",
            "symbolOptions": data.get("symbolOptions") or {},
            "groups": [],
            "subUnits": [],
            "_baseSubUnits": [],
        }
        with self.transaction("Add side") as changes:
            self._set(self.state.side_map, side["id"], side)
            self._set(self.state, "sides", [*self.state.sides, side["id"]])
            if add_default_group:
                self.add_side_group(side["id"], {"name": "Units"})
            changes.structure = True
        return side["id"]

    def add_side_group(self, side_id: str, data: dict | None = None) -> str | None:
        side = self.state.side_map.get(side_id)
        if side is None:
            return None
        data = copy.deepcopy(data or {})
        group = {
            **data,
            "id": new_id(),
            "name": data.get("name") or "New group",
            "subUnits": [],
            "_baseSubUnits": [],
            "_pid": side_id,
        }
        with self.transaction("Add group") as changes:
            self._set(self.state.side_group_map, group["id"], group)
            self._set(side, "groups", [*side["groups"], group["id"]])
            changes.structure = True
        return group["id"]

    def update_side(self, side_id: str, data: dict) -> None:
        """Change a side; its standard identity is stamped into every unit's SIDC."""
        side = self.state.side_map.get(side_id)
        if side is None:
            return
        with self.transaction("Update side") as changes:
            for key, value in data.items():
                if value is None:
                    self._delete(side, key)
                else:
                    self._set(side, key, copy.deepcopy(value))
            identity = side.get("standardIdentity")
            if identity:
                for unit, *_rest in list(self.walk_side(side_id)):
                    self._set(unit, "sidc", set_sid(unit["sidc"], identity))
            changes.structure = True

    def update_side_group(self, group_id: str, data: dict) -> None:
        group = self.state.side_group_map.get(group_id)
        if group is None:
            return
        with self.transaction("Update group") as changes:
            for key, value in data.items():
                if value is None:
                    self._delete(group, key)
                else:
                    self._set(group, key, copy.deepcopy(value))
            changes.structure = True

    def delete_side(self, side_id: str) -> None:
        side = self.state.side_map.get(side_id)
        if side is None:
            return
        with self.transaction("Delete side") as changes:
            self._remove_timed_hierarchy_references({side_id})
            for group_id in list(side["groups"]):
                self.delete_side_group(group_id)
            for unit_id in list(side["_baseSubUnits"]):
                self.delete_unit(unit_id)
            self._delete(self.state.side_map, side_id)
            self._set(self.state, "sides", [s for s in self.state.sides if s != side_id])
            changes.structure = True

    def delete_side_group(self, group_id: str) -> None:
        group = self.state.side_group_map.get(group_id)
        if group is None:
            return
        with self.transaction("Delete group") as changes:
            self._remove_timed_hierarchy_references({group_id})
            for unit_id in list(group["_baseSubUnits"]):
                self.delete_unit(unit_id)
            self._delete(self.state.side_group_map, group_id)
            side = self.state.side_map.get(group["_pid"])
            if side is not None:
                self._set(side, "groups", [g for g in side["groups"] if g != group_id])
            changes.structure = True

    def reorder_side(self, side_id: str, direction: str) -> None:
        with self.transaction("Move side") as changes:
            self._set(self.state, "sides", _moved(self.state.sides, side_id, -1 if direction == "up" else 1))
            changes.structure = True

    def move_side(self, side_id: str, to_side_id: str, target: str) -> None:
        """Place a side above or below another."""
        if side_id not in self.state.sides or to_side_id not in self.state.sides or side_id == to_side_id:
            return
        sides = [s for s in self.state.sides if s != side_id]
        index = sides.index(to_side_id) + (0 if target == "above" else 1)
        sides.insert(index, side_id)
        with self.transaction("Move side") as changes:
            self._set(self.state, "sides", sides)
            changes.structure = True

    def reorder_side_group(self, group_id: str, direction: str) -> None:
        group = self.state.side_group_map.get(group_id)
        side = self.state.side_map.get(group["_pid"]) if group else None
        if side is None:
            return
        with self.transaction("Move group") as changes:
            self._set(side, "groups", _moved(side["groups"], group_id, -1 if direction == "up" else 1))
            changes.structure = True

    def change_side_group_parent(self, group_id: str, target_id: str, target: str) -> None:
        """Move a group onto a side, or above or below another group, possibly on
        another side; the units take the new side's identity."""
        state = self.state
        group = state.side_group_map.get(group_id)
        if group is None:
            return
        target_group = state.side_group_map.get(target_id)
        original = state.side_map.get(group["_pid"])
        new_side = state.side_map.get(target_group["_pid"]) if target_group else state.side_map.get(target_id)
        if original is None or new_side is None or target_id == group_id:
            return
        groups = [g for g in new_side["groups"] if g != group_id]
        if target == "on":
            groups.append(group_id)
        elif target_id in groups:
            groups.insert(groups.index(target_id) + (1 if target == "below" else 0), group_id)
        else:
            return
        with self.transaction("Move group") as changes:
            if original is not new_side:
                self._set(original, "groups", [g for g in original["groups"] if g != group_id])
            self._set(new_side, "groups", groups)
            self._set(group, "_pid", new_side["id"])
            identity = new_side.get("standardIdentity")
            if identity:
                for unit, *_rest in list(self.walk_side(new_side["id"])):
                    self._set(unit, "sidc", set_sid(unit["sidc"], identity))
            changes.structure = True

    def clone_side_group(self, group_id: str, include_state: bool = False, modify_name: bool = True) -> str | None:
        group = self.state.side_group_map.get(group_id)
        if group is None:
            return None
        data = {k: v for k, v in group.items() if k not in ("id", "subUnits", "_baseSubUnits", "_pid")}
        data["name"] = f"{group['name']} (copy)" if modify_name else group["name"]
        with self.transaction("Duplicate group"):
            new_group_id = self.add_side_group(group["_pid"], data)
            for unit_id in list(group["_baseSubUnits"]):
                new_unit_id = self.clone_unit(
                    unit_id, target="end", include_subordinates=True, include_state=include_state
                )
                if new_unit_id and new_group_id:
                    self.change_unit_parent(new_unit_id, new_group_id)
        return new_group_id

    def clone_side(self, side_id: str, include_state: bool = False) -> str | None:
        side = self.state.side_map.get(side_id)
        if side is None:
            return None
        data = {k: v for k, v in side.items() if k not in ("id", "groups", "subUnits", "_baseSubUnits")}
        data["name"] = f"{side['name']} (copy)"
        with self.transaction("Duplicate side"):
            new_side_id = self.add_side(data, add_default_group=False)
            for unit_id in list(side["_baseSubUnits"]):
                new_unit_id = self.clone_unit(
                    unit_id, target="end", include_subordinates=True, include_state=include_state
                )
                if new_unit_id:
                    self.change_unit_parent(new_unit_id, new_side_id)
            for group_id in list(side["groups"]):
                new_group_id = self.clone_side_group(group_id, include_state=include_state, modify_name=False)
                if new_group_id:
                    self.change_side_group_parent(new_group_id, new_side_id, "on")
        return new_side_id

    # -- units -----------------------------------------------------------------

    def add_unit(self, unit: dict, parent_id: str, index: int | None = None) -> str | None:
        """Insert a unit (internal form: ``subUnits`` are ids) under a unit, group or side."""
        parent = self.entity(parent_id)
        if parent is None:
            return None
        new_unit = dict(unit)
        if not new_unit.get("id"):
            new_unit["id"] = new_id()
        side, group, _parents = self.unit_hierarchy(parent_id)
        new_unit["_pid"] = parent_id
        new_unit["_basePid"] = parent_id
        new_unit["_gid"] = group["id"] if group else None
        new_unit["_sid"] = side["id"] if side else None
        new_unit["subUnits"] = list(new_unit.get("subUnits") or [])
        if new_unit.get("_baseSubUnits") is None:
            new_unit["_baseSubUnits"] = list(new_unit["subUnits"])
        children = list(parent["_baseSubUnits"])
        if index is None:
            children.append(new_unit["id"])
        else:
            children.insert(index, new_unit["id"])
        with self.transaction("Add unit") as changes:
            self._set(self.state.unit_map, new_unit["id"], new_unit)
            self._set(parent, "_baseSubUnits", children)
            changes.structure = True
        return new_unit["id"]

    def create_subordinate_unit(self, parent_id: str, data: dict | None = None) -> str | None:
        """A new unit under ``parent_id``: one echelon below a parent unit, or a friendly
        land unit with the side's identity under a side or group."""
        parent = self.entity(parent_id)
        if parent is None:
            return None
        data = data or {}
        if data.get("sidc"):
            sidc = data["sidc"]
        elif "sidc" in parent:
            sidc = subordinate_sidc(parent["sidc"], None)
        else:
            side = self.state.side_map.get(parent["_pid"]) if parent_id in self.state.side_group_map else parent
            sidc = subordinate_sidc(None, (side or {}).get("standardIdentity"))
        unit = {
            "name": data.get("name") or f"{parent.get('name', '')}{next(self._name_counter)}",
            "sidc": sidc,
            "id": new_id(),
            "state": [],
            "_state": None,
            "_pid": parent_id,
            "_basePid": parent_id,
            "_gid": "",
            "_sid": "",
            "subUnits": [],
            "_baseSubUnits": [],
        }
        if parent.get("symbolOptions") is not None:
            unit["symbolOptions"] = copy.deepcopy(parent["symbolOptions"])
        return self.add_unit(unit, parent_id)

    def clone_unit(
        self,
        unit_id: str,
        target: str = "below",
        include_subordinates: bool = False,
        include_state: bool = False,
        modify_name: bool = False,
    ) -> str | None:
        """Duplicate a unit next to itself (``target`` below, above or end), optionally
        with its timeline and its whole subtree; every copy gets new ids."""
        state = self.state
        unit = state.unit_map.get(unit_id)
        if unit is None:
            return None

        def copied(source: dict, parent_id: str) -> dict:
            clone = copy.deepcopy(source)
            clone.update(
                {
                    "id": new_id(),
                    "state": [{**entry, "id": new_id()} for entry in clone.get("state") or []] if include_state else [],
                    "_state": None,
                    "subUnits": [],
                    "_baseSubUnits": [],
                    "_pid": parent_id,
                    "_basePid": parent_id,
                }
            )
            return clone

        parent_id = unit.get("_basePid", unit.get("_pid"))
        root = copied(unit, parent_id)
        root["name"] = f"{unit['name']}{next(self._name_counter)}" if modify_name else unit["name"]
        index = None
        parent = self.entity(parent_id)
        if target != "end" and parent is not None and unit_id in parent["_baseSubUnits"]:
            index = parent["_baseSubUnits"].index(unit_id) + (1 if target == "below" else 0)

        with self.transaction("Duplicate unit") as changes:
            self.add_unit(root, parent_id, index)

            def clone_children(source: dict, new_parent: dict) -> None:
                for child_id in source["_baseSubUnits"]:
                    child = state.unit_map[child_id]
                    clone = copied(child, new_parent["id"])
                    self._set(state.unit_map, clone["id"], clone)
                    self._set(new_parent, "_baseSubUnits", [*new_parent["_baseSubUnits"], clone["id"]])
                    clone_children(child, clone)

            if include_subordinates:
                clone_children(unit, state.unit_map[root["id"]])
            changes.structure = True
        return root["id"]

    def _base_subtree(self, unit_id: str) -> list[str]:
        ids = []
        stack = [unit_id]
        while stack:
            current = self.state.unit_map.get(stack.pop())
            if current is None:
                continue
            ids.append(current["id"])
            stack.extend(reversed(current["_baseSubUnits"]))
        return ids

    def delete_unit(self, unit_id: str) -> None:
        """Delete a unit, its whole subtree and every timed move that targets them."""
        if unit_id not in self.state.unit_map:
            return
        unit_ids = self._base_subtree(unit_id)
        with self.transaction("Delete unit") as changes:
            self._remove_timed_hierarchy_references(set(unit_ids))
            for doomed_id in reversed(unit_ids):
                unit = self.state.unit_map.get(doomed_id)
                if unit is None:
                    continue
                self._delete(self.state.unit_map, doomed_id)
                parent = self.entity(unit.get("_basePid"))
                if parent is not None and doomed_id in parent["_baseSubUnits"]:
                    self._set(parent, "_baseSubUnits", [c for c in parent["_baseSubUnits"] if c != doomed_id])
            changes.structure = True

    def _remove_timed_hierarchy_references(self, target_ids: set) -> None:
        for unit in list(self.state.unit_map.values()):
            entries = unit.get("state") or []
            if not any((e.get("hierarchy") or {}).get("targetId") in target_ids for e in entries):
                continue
            cleaned = [
                {k: v for k, v in e.items() if k != "hierarchy"}
                if (e.get("hierarchy") or {}).get("targetId") in target_ids
                else e
                for e in entries
            ]
            self._set(unit, "state", _pruned_entries(unit, cleaned))

    def change_unit_parent(self, unit_id: str, target_id: str, target: str = "on") -> bool:
        """Re-parent a unit in the authored tree: onto ``target_id`` (as its last child) or
        above or below it. The moved subtree takes the new side's identity."""
        state = self.state
        unit = state.unit_map.get(unit_id)
        parent_id = target_id
        if target in ("above", "below"):
            target_unit = state.unit_map.get(target_id)
            target_group = state.side_group_map.get(target_id)
            if target_unit is not None:
                parent_id = target_unit.get("_basePid", target_unit.get("_pid"))
            elif target_group is not None:
                parent_id = target_group["_pid"]
            else:
                parent_id = ""
        new_parent = self.entity(parent_id)
        if unit is None or new_parent is None or parent_id == unit_id:
            return False
        side, group, parents = self.unit_hierarchy(parent_id)
        if any(p["id"] == unit_id for p in parents):
            return False

        with self.transaction("Move unit") as changes:
            original = self.entity(unit.get("_basePid", unit.get("_pid")))
            self._set(unit, "_basePid", parent_id)
            if original is not None:
                self._set(original, "_baseSubUnits", [c for c in original["_baseSubUnits"] if c != unit_id])
            children = [c for c in new_parent["_baseSubUnits"] if c != unit_id]
            if target == "on" or target_id not in children:
                children.append(unit_id)
            else:
                children.insert(children.index(target_id) + (1 if target == "below" else 0), unit_id)
            self._set(new_parent, "_baseSubUnits", children)
            identity = (side or {}).get("standardIdentity")
            if identity:
                for sub_unit in list(self.walk_sub_units(unit_id, include_parent=True)):
                    self._set(sub_unit, "sidc", set_sid(sub_unit["sidc"], identity))
            changes.structure = True
        return True

    def record_unit_hierarchy_move(self, unit_id: str, target_id: str, target: str = "on") -> None:
        """Instead of re-parenting, record the move on the timeline at the current time."""
        if unit_id == target_id or unit_id not in self.state.unit_map:
            return
        if any(sub["id"] == target_id for sub in self.walk_sub_units(unit_id)):
            return
        hierarchy: dict[str, Any] = {"targetId": target_id, "placement": target}
        if target in ("above", "below"):
            target_unit = self.state.unit_map.get(target_id)
            target_group = self.state.side_group_map.get(target_id)
            hierarchy["parentId"] = (target_unit or {}).get("_pid") or (target_group or {}).get("_pid") or ""
        self.add_unit_state_entry(unit_id, {"t": self.state.current_time, "hierarchy": hierarchy}, merge=True)

    def reorder_unit(self, unit_id: str, direction: str) -> None:
        unit = self.state.unit_map.get(unit_id)
        parent = self.entity(unit.get("_basePid", unit.get("_pid"))) if unit else None
        if parent is None:
            return
        with self.transaction("Move unit") as changes:
            self._set(parent, "_baseSubUnits", _moved(parent["_baseSubUnits"], unit_id, -1 if direction == "up" else 1))
            changes.structure = True

    def update_unit(self, unit_id: str, data: dict, ignore_locked: bool = False) -> bool:
        """Change a unit's own fields; None removes a field. A locked unit, or one in a
        locked side or group, is left alone unless ``ignore_locked``."""
        unit = self.state.unit_map.get(unit_id)
        if unit is None or (not ignore_locked and self.is_unit_locked(unit_id)):
            return False
        with self.transaction("Update unit") as changes:
            self._update_fields(unit, data)
            changes.units.add(unit_id)
        return True

    def batch_update_unit(self, unit_ids: list[str], data: dict, ignore_locked: bool = False) -> None:
        with self.transaction("Update units") as changes:
            for unit_id in unit_ids:
                unit = self.state.unit_map.get(unit_id)
                if unit is None or (not ignore_locked and self.is_unit_locked(unit_id)):
                    continue
                self._update_fields(unit, data)
                changes.units.add(unit_id)

    def set_units_symbol(self, unit_ids: list[str], result: dict) -> None:
        """The symbol picker's result on one unit or several, one undo step. With several,
        each unit keeps its own side's standard identity. ``reinforcedStatus`` is written
        only when the picker returned one."""
        with self.transaction("Change symbol"):
            for unit_id in unit_ids:
                unit = self.state.unit_map.get(unit_id)
                if unit is None:
                    continue
                sidc = result["sidc"]
                identity = (self.state.side_map.get(unit.get("_sid")) or {}).get("standardIdentity")
                if len(unit_ids) > 1 and identity:
                    sidc = set_sid(sidc, identity)
                data = {"sidc": sidc, "symbolOptions": result.get("symbolOptions") or {}}
                if result.get("reinforcedStatus"):
                    data["reinforcedStatus"] = result["reinforcedStatus"]
                self.update_unit(unit_id, data)

    def set_units_hidden(self, unit_ids, hidden: bool) -> None:
        """``setUnitsHidden``: hide the units themselves on the map, or show them again,
        as one undo step. Hiding a unit does not hide its subordinates."""
        unit_map = self.state.unit_map
        changed = [uid for uid in unit_ids if uid in unit_map and bool(unit_map[uid].get("isHidden")) != hidden]
        if not changed:
            return
        with self.transaction("Hide units" if hidden else "Show units") as changes:
            for unit_id in changed:
                if hidden:
                    self._set(unit_map[unit_id], "isHidden", True)
                else:
                    self._delete(unit_map[unit_id], "isHidden")
            changes.units.update(changed)

    def set_branch_visibility(self, root_ids, max_depth: int | None = None, min_echelon: str | None = None) -> None:
        """``setBranchVisibility`` ("Hide subordinates below"): each root's branch stays
        on the map down to ``max_depth`` levels below it and to units of ``min_echelon``
        or larger; a unit deeper or smaller goes with everything under it, and the rest
        of the branch is shown. Units without an echelon follow their superior. One undo
        step."""
        unit_map = self.state.unit_map
        smallest = int(min_echelon) if min_echelon else 0
        show: set[str] = set()
        hide: set[str] = set()

        def cut(unit: dict, depth: int) -> bool:
            if max_depth is not None and depth > max_depth:
                return True
            if not smallest:
                return False
            sidc = unit_filters.full_unit_sidc(self.unit_sidc(unit))
            # Land units and land civilian units carry an echelon in positions 9 and 10.
            echelon = sidc[8:10] if sidc[4:6] in ("10", "11") else "00"
            return echelon != "00" and echelon.isdigit() and int(echelon) < smallest

        def walk(unit_id: str, depth: int, hidden: bool) -> None:
            unit = unit_map.get(unit_id)
            if unit is None:
                return
            is_hidden = hidden or (depth > 0 and cut(unit, depth))
            if is_hidden:
                hide.add(unit_id)
                show.discard(unit_id)
            elif unit_id not in hide:
                show.add(unit_id)
            for child_id in unit.get("subUnits") or []:
                walk(child_id, depth + 1, is_hidden)

        for root_id in root_ids:
            walk(root_id, 0, False)
        to_hide = [uid for uid in hide if not unit_map[uid].get("isHidden")]
        to_show = [uid for uid in show if unit_map[uid].get("isHidden")]
        if not to_hide and not to_show:
            return
        with self.transaction("Hide subordinates") as changes:
            for unit_id in to_hide:
                self._set(unit_map[unit_id], "isHidden", True)
            for unit_id in to_show:
                self._delete(unit_map[unit_id], "isHidden")
            changes.units.update(to_hide, to_show)

    def branch_unit_ids(self, unit_id: str) -> list[str]:
        """The unit and every unit under it, as the tree stands now."""
        found, stack = [], [unit_id]
        while stack:
            current = stack.pop()
            unit = self.state.unit_map.get(current)
            if unit is None:
                continue
            found.append(current)
            stack.extend(reversed(unit.get("subUnits") or []))
        return found

    def update_unit_properties(self, unit_id: str, properties: dict) -> None:
        """Merged into the unit's ``properties``. A key set to None is removed, as ORBAT
        Mapper's ``undefined`` is when the scenario is saved."""
        unit = self.state.unit_map.get(unit_id)
        if unit is None:
            return
        merged = {**(unit.get("properties") or {}), **copy.deepcopy(properties)}
        merged = {key: value for key, value in merged.items() if value is not None}
        if merged == (unit.get("properties") or {}):
            return
        with self.transaction("Update unit properties") as changes:
            self._set(unit, "properties", merged)
            changes.units.add(unit_id)

    def update_unit_resource(
        self, kind: str, unit_id: str, item_id: str, count: int, on_hand: int | None = None
    ) -> None:
        """``updateUnitEquipment``, ``updateUnitPersonnel`` and ``updateUnitSupply``: the
        unit's assigned ``count`` of an item and its base ``onHand`` (removed when None),
        adding the item if the unit lacks it. A count of -1 removes the item, and with it
        the timed entries that then refer to nothing."""
        unit = self.state.unit_map.get(unit_id)
        if unit is None or kind not in RESOURCE_KINDS:
            return
        items = [dict(item) for item in unit.get(kind) or []]
        index = next((i for i, item in enumerate(items) if item.get("id") == item_id), None)
        if count == -1:
            if index is None:
                return
            del items[index]
        else:
            if index is None:
                items.append({"id": item_id})
                index = len(items) - 1
            items[index]["count"] = count
            if on_hand is None:
                items[index].pop("onHand", None)
            else:
                items[index]["onHand"] = on_hand
        if unit.get(kind) is not None and items == unit[kind]:
            return
        with self.transaction(f"Update unit {kind}") as changes:
            self._set(unit, kind, items)
            if count == -1 and unit.get("state"):
                pruned = _pruned_entries(unit, unit["state"])
                if pruned != unit["state"]:
                    self._set(unit, "state", pruned)
            changes.units.add(unit_id)

    def _update_fields(self, unit: dict, data: dict) -> None:
        for key, value in data.items():
            if key in ("id", "subUnits", "state") or key.startswith("_"):
                continue
            if value is None:
                self._delete(unit, key)
            else:
                self._set(unit, key, copy.deepcopy(value))

    # -- range rings (rangeRingManipulations.ts) -------------------------------

    def add_range_ring(self, unit_id: str, ring: dict) -> None:
        """A ring on a unit; one with the same name is replaced, as names are unique."""
        unit = self.state.unit_map.get(unit_id)
        if unit is None:
            return
        rings = [dict(existing) for existing in unit.get("rangeRings") or []]
        index = next((i for i, existing in enumerate(rings) if existing.get("name") == ring.get("name")), None)
        if index is None:
            rings.append(copy.deepcopy(ring))
        else:
            rings[index] = copy.deepcopy(ring)
        with self.transaction("Add range ring") as changes:
            self._set(unit, "rangeRings", rings)
            changes.units.add(unit_id)

    def delete_range_ring(self, unit_id: str, index: int) -> None:
        unit = self.state.unit_map.get(unit_id)
        rings = list((unit or {}).get("rangeRings") or [])
        if not 0 <= index < len(rings):
            return
        del rings[index]
        with self.transaction("Delete range ring") as changes:
            self._set(unit, "rangeRings", rings)
            changes.units.add(unit_id)

    def delete_range_ring_by_name(self, unit_id: str, name: str) -> None:
        rings = (self.state.unit_map.get(unit_id) or {}).get("rangeRings") or []
        index = next((i for i, ring in enumerate(rings) if ring.get("name") == name), None)
        if index is not None:
            self.delete_range_ring(unit_id, index)

    def update_range_ring(self, unit_id: str, index: int, data: dict) -> None:
        """Change a ring's fields; its ``style`` is merged into the style it has."""
        unit = self.state.unit_map.get(unit_id)
        rings = [dict(ring) for ring in (unit or {}).get("rangeRings") or []]
        if not 0 <= index < len(rings):
            return
        fields = {key: value for key, value in data.items() if key != "style"}
        for key, value in fields.items():
            if value is None:
                rings[index].pop(key, None)
            else:
                rings[index][key] = copy.deepcopy(value)
        if data.get("style"):
            rings[index]["style"] = {**(rings[index].get("style") or {}), **copy.deepcopy(data["style"])}
        if rings == unit.get("rangeRings"):
            return  # nothing changed, so no undo step
        with self.transaction("Update range ring") as changes:
            self._set(unit, "rangeRings", rings)
            changes.units.add(unit_id)

    def update_range_ring_by_name(self, unit_id: str, name: str, data: dict, add_if_missing: bool = False) -> None:
        """``updateRangeRingByName``: a unit without the ring gets a new one only when
        ``add_if_missing``, 2 km unless ``data`` says otherwise."""
        unit = self.state.unit_map.get(unit_id)
        if unit is None or not unit.get("rangeRings"):
            return
        index = next((i for i, ring in enumerate(unit["rangeRings"]) if ring.get("name") == name), None)
        if index is not None:
            self.update_range_ring(unit_id, index, data)
        elif add_if_missing:
            self.add_range_ring(unit_id, {"name": name, "uom": "km", "range": 2, **data})

    def update_range_ring_group(self, group_id: str, data: dict) -> None:
        """Change a ring group; its ``style`` is merged into the style it has."""
        group = self.state.range_ring_group_map.get(group_id)
        if group is None:
            return
        with self.transaction("Update range ring group") as changes:
            for key, value in data.items():
                if key == "style":
                    self._set(group, "style", {**(group.get("style") or {}), **copy.deepcopy(value or {})})
                elif key == "hidden" and not value:
                    self._delete(group, "hidden")
                elif key != "id":
                    self._set(group, key, copy.deepcopy(value))
            changes.catalogs = True
            # The Layers tab lists the groups under the range rings.
            changes.layers = True

    def update_range_ring_visibility(self, data: dict) -> None:
        """``updateRangeRingVisibility``: hide or show every range ring (``hidden``) or
        those that belong to no group (``ungroupedHidden``)."""
        visibility = self.state.range_ring_visibility
        with self.transaction("Update range ring visibility") as changes:
            for key in ("hidden", "ungroupedHidden"):
                if key not in data:
                    continue
                if data[key]:
                    self._set(visibility, key, True)
                else:
                    self._delete(visibility, key)
            changes.catalogs = True
            changes.layers = True

    def is_range_ring_hidden(self, ring: dict) -> bool:
        """``isRangeRingHidden``: a ring draws only when it, its group (or the rings in no
        group) and the range rings as a whole are all shown."""
        visibility = self.state.range_ring_visibility
        if ring.get("hidden") or visibility.get("hidden"):
            return True
        if ring.get("group"):
            return bool((self.state.range_ring_group_map.get(ring["group"]) or {}).get("hidden"))
        return bool(visibility.get("ungroupedHidden"))

    def add_range_ring_group(self, data: dict | None = None) -> str:
        group = {"id": new_id(), "name": "Group", **copy.deepcopy(data or {})}
        with self.transaction("Add range ring group") as changes:
            self._set(self.state.range_ring_group_map, group["id"], group)
            changes.catalogs = True
        return group["id"]

    def delete_range_ring_group(self, group_id: str) -> bool:
        """Refused while a ring uses the group."""
        in_use = any(
            ring.get("group") == group_id
            for unit in self.state.unit_map.values()
            for ring in unit.get("rangeRings") or []
        )
        if in_use or group_id not in self.state.range_ring_group_map:
            return False
        with self.transaction("Delete range ring group") as changes:
            self._delete(self.state.range_ring_group_map, group_id)
            changes.catalogs = True
        return True

    # -- importing from another scenario (applyScenarioImport.ts) ---------------------

    def merge_scenario_state(self, prepared: ScenarioState, modified: set) -> None:
        """The side, group and unit tree of ``prepared``, a planned import loaded as
        state: entries in ``modified`` or new to the scenario are taken whole, others
        keep what they are and take only their children, and whatever ``prepared`` lacks
        is removed. Custom symbols and catalogue entries it adds come along."""
        state = self.state
        with self.transaction("Import scenario data") as changes:
            for symbol_id, symbol in prepared.custom_symbol_map.items():
                if symbol_id not in state.custom_symbol_map:
                    self._set(state.custom_symbol_map, symbol_id, symbol)
            for map_name in (
                "equipment_map",
                "personnel_map",
                "supply_class_map",
                "supply_uom_map",
                "supply_category_map",
                "range_ring_group_map",
                "unit_status_map",
            ):
                current, incoming = getattr(state, map_name), getattr(prepared, map_name)
                for entry_id, entry in incoming.items():
                    if entry_id not in current:
                        self._set(current, entry_id, entry)
            for map_name in ("unit_map", "side_group_map", "side_map"):
                current, incoming = getattr(state, map_name), getattr(prepared, map_name)
                for entity_id in [entity_id for entity_id in current if entity_id not in incoming]:
                    self._delete(current, entity_id)
                for entity_id, entry in incoming.items():
                    old = current.get(entity_id)
                    if entity_id in modified or old is None:
                        self._set(current, entity_id, entry)
                        continue
                    # A new group can extend a side outside the imported scope.
                    if old.get("_baseSubUnits") != entry.get("_baseSubUnits"):
                        self._set(old, "_baseSubUnits", entry.get("_baseSubUnits"))
                    if "groups" in old and "groups" in entry and old["groups"] != entry["groups"]:
                        self._set(old, "groups", entry["groups"])
            if state.sides != prepared.sides:
                self._set(state, "sides", list(prepared.sides))
            changes.everything = True

    # -- catalogues (toeManipulations.ts, supplyManipulations.ts, unitManipulations.ts) --

    def add_catalog_entry(self, catalog: str, data: dict | None = None) -> str:
        """``addEquipment``, ``addPersonnel``, ``addSupplyCategory``, ``addSupplyClass``,
        ``addSupplyUom`` and ``addUnitStatus``: a new entry in one of :data:`CATALOGS`,
        named as ORBAT Mapper names it when ``data`` has no name."""
        map_name, default_name, noun = CATALOGS[catalog]
        data = copy.deepcopy(data or {})
        if catalog == "symbolFillColors":
            # addSymbolFillColor: a fill colour has a text and a code rather than a name.
            entry = {"id": new_id(), "text": f"Custom color ({data.get('code', '')})", "code": "#FF0000", **data}
        elif catalog == "customSymbols":
            entry = {
                "id": new_id(),
                "name": default_name,
                "src": "custom1:xxxxxx",
                "sidc": "10031000001100000000",
                **data,
            }
        else:
            entry = {"id": new_id(), "name": default_name, **data}
        with self.transaction(f"Add {noun}") as changes:
            self._set(getattr(self.state, map_name), entry["id"], entry)
            changes.catalogs = True
        return entry["id"]

    def update_catalog_entry(self, catalog: str, entry_id: str, data: dict) -> None:
        """The entry's fields changed; a field set to None is removed."""
        map_name, _default_name, noun = CATALOGS[catalog]
        entry = getattr(self.state, map_name).get(entry_id)
        if entry is None:
            return
        with self.transaction(f"Update {noun}") as changes:
            for key, value in data.items():
                if key == "id":
                    continue
                if value is None:
                    self._delete(entry, key)
                else:
                    self._set(entry, key, copy.deepcopy(value))
            changes.catalogs = True

    def catalog_entry_in_use(self, catalog: str, entry_id: str) -> bool:
        """Whether a unit refers to the entry: through its equipment, personnel or
        supplies, a range ring, or its status now or at any time. Classes and units of
        measure are in use while a supply category refers to them."""
        units = self.state.unit_map.values()
        if catalog == "symbolFillColors":
            return False
        if catalog == "customSymbols":
            # deleteCustomSymbol: a unit shows the symbol through a sidc ending in ":<id>".
            tail = f":{entry_id}"

            def shows(sidc) -> bool:
                return isinstance(sidc, str) and sidc.startswith(CUSTOM_SYMBOL_PREFIX) and sidc.endswith(tail)

            return any(
                shows(unit.get("sidc")) or any(shows(entry.get("sidc")) for entry in unit.get("state") or [])
                for unit in units
            )
        if catalog in RESOURCE_KINDS:
            return any(item.get("id") == entry_id for unit in units for item in unit.get(catalog) or [])
        if catalog in ("supplyClasses", "supplyUoMs"):
            key = "supplyClass" if catalog == "supplyClasses" else "uom"
            return any(category.get(key) == entry_id for category in self.state.supply_category_map.values())
        if catalog == "rangeRingGroups":
            return any(ring.get("group") == entry_id for unit in units for ring in unit.get("rangeRings") or [])
        return any(
            unit.get("status") == entry_id or any(entry.get("status") == entry_id for entry in unit.get("state") or [])
            for unit in units
        )

    def delete_catalog_entry(self, catalog: str, entry_id: str) -> bool:
        """Refused while the entry is in use (``catalog_entry_in_use``)."""
        map_name, _default_name, noun = CATALOGS[catalog]
        entries = getattr(self.state, map_name)
        if entry_id not in entries or self.catalog_entry_in_use(catalog, entry_id):
            return False
        with self.transaction(f"Delete {noun}") as changes:
            self._delete(entries, entry_id)
            changes.catalogs = True
        return True

    # -- map settings and the bounding box (ScenarioMapSettings, ScenarioBoundingBox) -----

    def update_map_settings(self, data: dict) -> None:
        """The scenario's map settings (``baseMapId``, ``minZoom``, ``maxZoom``,
        ``maxExtent``); None removes one, as the web app's Clear buttons do."""
        settings = self.state.map_settings
        with self.transaction("Update map settings") as changes:
            for key, value in data.items():
                if value is None:
                    if key in settings:
                        self._delete(settings, key)
                else:
                    self._set(settings, key, copy.deepcopy(value))
            changes.info = True

    def set_bounding_box(self, bbox: list[float] | None) -> None:
        """The box the scenario opens on, [west, south, east, north], or None."""
        box = None if bbox is None else [float(value) for value in bbox]
        if box == self.state.bounding_box:
            return
        with self.transaction("Update bounding box") as changes:
            self._set(self.state, "bounding_box", box)
            changes.info = True

    # -- layers and features (geo.ts) --------------------------------------------------

    def _overlay(self, layer_id: str) -> dict | None:
        layer = self.state.layer_stack_map.get(layer_id)
        return layer if layer is not None and layer.get("kind") == "overlay" else None

    def _editable_feature(self, feature_id: str) -> tuple[dict, dict] | None:
        """The feature and its layer, unless either is locked."""
        feature = self.state.layer_item_map.get(feature_id)
        layer = self._overlay(feature["_pid"]) if feature is not None else None
        if feature is None or layer is None or feature.get("locked") or layer.get("locked"):
            return None
        return feature, layer

    def add_layer(self, data: dict | None = None) -> str:
        """``addLayer``: an overlay layer at the top of the stack, "New layer" unless named."""
        layer = {"name": "New layer", **copy.deepcopy(data or {}), "kind": "overlay"}
        layer["id"] = layer.get("id") or new_id()
        layer["items"] = list(layer.get("items") or [])
        with self.transaction("Add layer") as changes:
            self._set(self.state.layer_stack_map, layer["id"], layer)
            self._set(self.state, "layer_stack", [*self.state.layer_stack, layer["id"]])
            changes.layers = True
        return layer["id"]

    def duplicate_layer(self, layer_id: str) -> str | None:
        """``duplicateLayer``: a copy of an overlay layer and its map items, right above
        it in the stack, unlocked and named "… (copy)" or the next free "(copy n)"; one
        undo step."""
        source = self._overlay(layer_id)
        if source is None:
            return None
        base = (source.get("name") or "").strip() or "Untitled"
        match = re.fullmatch(r"(.*) \(copy(?: \d+)?\)", base)
        base = match.group(1) if match else base
        taken = {layer.get("name") for layer in self.state.layer_stack_map.values()}
        name, counter = f"{base} (copy)", 2
        while name in taken:
            name, counter = f"{base} (copy {counter})", counter + 1
        fields = {key: copy.deepcopy(value) for key, value in source.items() if key not in ("items", "locked")}
        copy_id = new_id()
        with self.transaction("Duplicate layer") as changes:
            item_ids = []
            for item_id in source["items"]:
                item = self.state.layer_item_map.get(item_id)
                if item is None:
                    continue
                duplicate = {
                    key: copy.deepcopy(value) for key, value in item.items() if key not in ("_state", "_hidden")
                }
                duplicate["id"] = new_id()
                duplicate["_pid"] = copy_id
                for entry in duplicate.get("state") or []:
                    entry["id"] = new_id()
                self._set(self.state.layer_item_map, duplicate["id"], duplicate)
                item_ids.append(duplicate["id"])
            self._set(self.state.layer_stack_map, copy_id, {**fields, "id": copy_id, "name": name, "items": item_ids})
            stack = list(self.state.layer_stack)
            stack.insert(stack.index(layer_id) + 1, copy_id)
            self._set(self.state, "layer_stack", stack)
            changes.layers = True
        return copy_id

    def update_layer(self, layer_id: str, data: dict) -> None:
        """``updateLayer``: an overlay layer's fields; None removes one."""
        layer = self._overlay(layer_id)
        if layer is None:
            return
        with self.transaction("Update layer") as changes:
            for key, value in data.items():
                if key in ("id", "kind", "items"):
                    continue
                if value is None:
                    self._delete(layer, key)
                else:
                    self._set(layer, key, parse_time(value) if key in LAYER_TIME_KEYS else copy.deepcopy(value))
            changes.layers = True

    def add_map_layer(self, data: dict) -> str:
        """``addMapLayer``: a map (reference) layer on top of the stack, ``data`` being its
        source, ORBAT Mapper's map layer, at opacity 0.7 unless it sets one."""
        source = {"opacity": 0.7, **copy.deepcopy(data)}
        source["id"] = source.get("id") or new_id()
        shared = {key: source[key] for key in REFERENCE_SHARED_KEYS if source.get(key) is not None}
        layer = {"id": source["id"], "kind": "reference", **shared, "source": source}
        with self.transaction("Add map layer") as changes:
            self._set(self.state.layer_stack_map, layer["id"], layer)
            self._set(self.state, "layer_stack", [*self.state.layer_stack, layer["id"]])
            changes.layers = True
        return layer["id"]

    def update_map_layer(self, layer_id: str, data: dict) -> None:
        """``updateMapLayer``: fields of a map layer's source, the shared ones on its stack
        entry too; None removes one."""
        layer = self.state.layer_stack_map.get(layer_id)
        if layer is None or layer.get("kind") != "reference":
            return
        with self.transaction("Update map layer") as changes:
            for key, value in data.items():
                if key == "id":
                    continue
                for target in (layer["source"], layer) if key in REFERENCE_SHARED_KEYS else (layer["source"],):
                    if value is None:
                        self._delete(target, key)
                    else:
                        self._set(target, key, parse_time(value) if key in LAYER_TIME_KEYS else copy.deepcopy(value))
            changes.layers = True

    def move_layer(self, layer_id: str, to_index: int) -> None:
        """``moveLayer``: to ``to_index`` in the stack, 0 being drawn lowest."""
        stack = [each for each in self.state.layer_stack if each != layer_id]
        if len(stack) == len(self.state.layer_stack):
            return
        stack.insert(max(0, min(to_index, len(stack))), layer_id)
        if stack == self.state.layer_stack:
            return
        with self.transaction("Move layer") as changes:
            self._set(self.state, "layer_stack", stack)
            changes.layers = True

    def delete_layer(self, layer_id: str) -> None:
        """``deleteLayer``: an overlay layer with its features; ``deleteMapLayer``: a map
        layer."""
        layer = self.state.layer_stack_map.get(layer_id)
        if layer is None or layer.get("kind") not in ("overlay", "reference"):
            return
        with self.transaction("Delete layer") as changes:
            for item_id in layer.get("items") or []:
                self._delete(self.state.layer_item_map, item_id)
            self._delete(self.state.layer_stack_map, layer_id)
            self._set(self.state, "layer_stack", [each for each in self.state.layer_stack if each != layer_id])
            changes.layers = True

    def add_feature(self, data: dict, layer_id: str, allow_mismatch: bool = False) -> str | None:
        """``addFeature``: a copy of ``data`` drawn above the layer's other features, or
        None when the layer is locked. A control measure goes only into a control-measure
        layer and nothing else does, unless ``allow_mismatch`` (an import keeps what the
        file has)."""
        layer = self._overlay(layer_id)
        if layer is None or layer.get("locked"):
            return None
        feature = copy.deepcopy(data)
        feature["id"] = feature.get("id") or new_id()
        feature.setdefault("kind", "geometry")
        if not allow_mismatch and belongs_in_control_measure_layer(feature) != is_control_measure_layer(layer):
            return None
        feature["_pid"] = layer_id
        with self.transaction("Add feature") as changes:
            self._set(self.state.layer_item_map, feature["id"], feature)
            self._set(layer, "items", [*layer["items"], feature["id"]])
            changes.layers = True
        return feature["id"]

    def add_drawn_feature(
        self, layer_id: str, geometry: dict, geometry_meta: dict, style: dict | None = None
    ) -> str | None:
        """``addScenarioDrawFeature``: a shape drawn on the map, on top of its layer, named
        after its kind and its place there ("Polygon 4") and in the style last set."""
        layer = self._overlay(layer_id)
        if layer is None or layer.get("locked"):
            return None
        items = layer["items"]
        last = self.state.layer_item_map.get(items[-1]) if items else None
        last_z = (last or {}).get("_zIndex")
        z_index = max(len(items), (-1 if last_z is None else last_z) + 1) if items else 0
        data = {
            "kind": "geometry",
            "geometry": copy.deepcopy(geometry),
            "geometryMeta": dict(geometry_meta),
            "userData": {},
            "name": f"{geometry_meta['geometryKind']} {z_index + 1}",
            "_zIndex": z_index,
            "style": copy.deepcopy(style or {}),
        }
        return self.add_feature(data, layer_id)

    def update_feature(self, feature_id: str, data: dict) -> None:
        """``updateFeature``: ``style``, ``geometry`` and ``userData`` merge into what the
        feature has and the other fields replace theirs, None removing one. A locked
        feature, or one on a locked layer, takes nothing but its lock being released."""
        feature = self.state.layer_item_map.get(feature_id)
        if feature is None or (set(data) - {"locked"} and self._editable_feature(feature_id) is None):
            return
        with self.transaction("Update feature") as changes:
            for key, value in data.items():
                if key in ("id", "kind", "_pid"):
                    continue
                if key in ("style", "geometry", "userData") and value is not None:
                    self._set(feature, key, {**(feature.get(key) or {}), **copy.deepcopy(value)})
                elif value is None:
                    self._delete(feature, key)
                else:
                    self._set(feature, key, parse_time(value) if key in LAYER_TIME_KEYS else copy.deepcopy(value))
            changes.layers = True

    def update_control_measure(self, feature_id: str, data: dict) -> None:
        """``updateTacticalGraphic``: a control measure's own fields, each replaced whole,
        None removing one; nothing on a locked one or in a locked layer."""
        editable = self._editable_feature(feature_id)
        if editable is None or not is_control_measure(editable[0]):
            return
        measure = editable[0]
        with self.transaction("Update feature") as changes:
            for key, value in data.items():
                if key not in CONTROL_MEASURE_FIELDS:
                    continue
                if value is None:
                    self._delete(measure, key)
                else:
                    self._set(measure, key, copy.deepcopy(value))
            changes.layers = True

    def delete_feature(self, feature_id: str) -> None:
        """``deleteFeature``, refused when the feature or its layer is locked."""
        editable = self._editable_feature(feature_id)
        if editable is None:
            return
        _feature, layer = editable
        with self.transaction("Delete feature") as changes:
            self._delete(self.state.layer_item_map, feature_id)
            self._set(layer, "items", [each for each in layer["items"] if each != feature_id])
            changes.layers = True

    def move_feature(self, feature_id: str, to_index: int) -> None:
        """``moveFeature``: to ``to_index`` among its layer's features, 0 being drawn
        lowest, with every feature's ``_zIndex`` following."""
        editable = self._editable_feature(feature_id)
        if editable is None:
            return
        _feature, layer = editable
        items = [each for each in layer["items"] if each != feature_id]
        items.insert(max(0, min(to_index, len(items))), feature_id)
        if items == layer["items"]:
            return
        with self.transaction("Move feature") as changes:
            self._set(layer, "items", items)
            for index, item_id in enumerate(items):
                item = self.state.layer_item_map.get(item_id)
                if item is not None and item.get("kind", "geometry") == "geometry" and item.get("_zIndex") != index:
                    self._set(item, "_zIndex", index)
            changes.layers = True

    def reorder_feature(self, feature_id: str, destination_id: str, target: str) -> None:
        """``reorderFeature``: a feature ``target`` ("above" or "below") another feature, or
        ("on") last in a layer, moving to that feature's or layer's layer when it is another.
        Nothing moves out of or into a locked layer, nor a locked feature. The web app puts a
        feature dropped on its own layer before that layer's last one; here it goes last."""
        feature = self.state.layer_item_map.get(feature_id)
        destination = self.state.layer_item_map.get(destination_id)
        layer = self._overlay(feature["_pid"]) if feature is not None else None
        to_layer = self._overlay(destination["_pid"] if destination is not None else destination_id)
        if layer is None or to_layer is None or layer.get("locked") or to_layer.get("locked") or feature.get("locked"):
            return
        if belongs_in_control_measure_layer(feature) != is_control_measure_layer(to_layer):
            return
        to_index = to_layer["items"].index(destination_id) if destination_id in to_layer["items"] else -1
        index = to_index + 1 if target == "below" else to_index
        if layer is to_layer:
            if to_index < 0:
                index = len(layer["items"]) - 1
            elif layer["items"].index(feature_id) < to_index:
                index -= 1
            self.move_feature(feature_id, index)
            return
        items = list(to_layer["items"])
        if to_index >= 0:
            items.insert(index, feature_id)
        else:
            items.append(feature_id)
        with self.transaction("Move feature") as changes:
            self._set(layer, "items", [each for each in layer["items"] if each != feature_id])
            self._set(to_layer, "items", items)
            self._set(feature, "_pid", to_layer["id"])
            changes.layers = True

    def duplicate_feature(self, feature_id: str, delta: tuple[float, float] | None = None) -> str | None:
        """``duplicateFeature``: a copy in the same layer named with the next free "(n)",
        shifted by ``delta`` degrees; ORBAT Mapper measures 24 px on the map for it."""
        editable = self._editable_feature(feature_id)
        if editable is None:
            return None
        feature, layer = editable
        duplicate = {key: copy.deepcopy(value) for key, value in feature.items() if key not in ("_state", "_hidden")}
        duplicate["id"] = new_id()
        siblings = {(self.state.layer_item_map.get(item_id) or {}).get("name") for item_id in layer["items"]}
        duplicate["name"] = _duplicate_name(feature.get("name"), siblings)
        shift = delta or DUPLICATE_FALLBACK_DELTA
        _offset_geometry(duplicate.get("geometry"), shift)
        _offset_control_measure(duplicate, shift)
        for entry in duplicate.get("state") or []:
            _offset_geometry(entry.get("geometry"), shift)
            _offset_geometry((entry.get("patch") or {}).get("geometry"), shift)
            _offset_control_measure(entry.get("patch") or {}, shift)
        return self.add_feature(duplicate, layer["id"])

    def clear_feature_state(self, feature_id: str) -> None:
        """``clearLayerItemState``: all of the feature's timed changes."""
        editable = self._editable_feature(feature_id)
        if editable is None or not editable[0].get("state"):
            return
        with self.transaction("Clear feature state") as changes:
            self._set(editable[0], "state", [])
            changes.layers = True

    def delete_feature_state_entry(self, feature_id: str, index: int) -> None:
        """``deleteLayerItemStateEntry``: one of the feature's timed changes."""
        editable = self._editable_feature(feature_id)
        entries = list((editable[0].get("state") if editable else None) or [])
        if not 0 <= index < len(entries):
            return
        del entries[index]
        with self.transaction("Delete feature state") as changes:
            self._set(editable[0], "state", entries)
            changes.layers = True

    def add_feature_state_geometry(self, feature_id: str, geometry: dict, at_time: int | None = None) -> None:
        """``addFeatureStateGeometry``: the feature takes this shape from ``at_time``, the
        current time unless given; an entry already at that time takes it instead."""
        editable = self._editable_feature(feature_id)
        if editable is None:
            return
        feature = editable[0]
        t = self.state.current_time if at_time is None else int(at_time)
        entries = list(feature.get("state") or [])
        position = next((index for index, entry in enumerate(entries) if t <= entry["t"]), len(entries))
        if position < len(entries) and entries[position]["t"] == t:
            entry = entries[position]
            entries[position] = {**entry, "patch": {**(entry.get("patch") or {}), "geometry": copy.deepcopy(geometry)}}
        else:
            entries.insert(position, {"id": new_id(), "t": t, "patch": {"geometry": copy.deepcopy(geometry)}})
        with self.transaction("Update feature state") as changes:
            self._set(feature, "state", entries)
            changes.layers = True

    def record_state_geometry(
        self, feature_id: str, data: Any, source_id: str | None = None, delete_source: bool = False
    ) -> str:
        """useFeatureStateGeometry: an outside shape as the feature's from the current
        time on. ``data`` is GeoJSON (a geometry, a feature or a collection of one);
        with ``source_id`` it is that feature's shape now instead, and ``delete_source``
        removes the lender in the same undo step. Returns why it could not be done, or
        "" when it was."""
        target = self.state.layer_item_map.get(feature_id)
        if target is None:
            return "Feature not found"
        if self._editable_feature(feature_id) is None:
            return "Feature is locked"
        if source_id is not None:
            source = self.state.layer_item_map.get(source_id)
            if source is None or source_id == feature_id:
                return "Select another feature"
            # delete_feature keeps a locked source without a word, so refuse first.
            if delete_source and self._editable_feature(source_id) is None:
                return "Feature is locked"
            data = (source.get("_state") or {}).get("geometry") or source.get("geometry")
        geometry, reason = feature_state_geometry.resolve(target, data)
        if geometry is None:
            return reason
        with self.transaction("Update feature state"):
            self.add_feature_state_geometry(feature_id, geometry)
            if source_id is not None and delete_source:
                self.delete_feature(source_id)
        return ""

    def add_control_measure_state_points(self, feature_id: str, points: list, at_time: int | None = None) -> None:
        """``addTacticalGraphicStateControlPoints``: the control measure takes these points
        from ``at_time``, the current time unless given; an entry already at that time
        takes them instead."""
        editable = self._editable_feature(feature_id)
        if editable is None or not is_control_measure(editable[0]):
            return
        measure = editable[0]
        t = self.state.current_time if at_time is None else int(at_time)
        entries = list(measure.get("state") or [])
        position = next((index for index, entry in enumerate(entries) if t <= entry["t"]), len(entries))
        if position < len(entries) and entries[position]["t"] == t:
            entry = entries[position]
            entries[position] = {
                **entry,
                "patch": {**(entry.get("patch") or {}), "controlPoints": copy.deepcopy(points)},
            }
        else:
            entries.insert(position, {"id": new_id(), "t": t, "patch": {"controlPoints": copy.deepcopy(points)}})
        with self.transaction("Update feature state") as changes:
            self._set(measure, "state", entries)
            changes.layers = True

    def assign_track(self, feature_id: str, unit_id: str, average_speed: float | None = None) -> tuple[int, int]:
        """``assignFeatureToUnit``: a line feature's points as the unit's track from the
        current time, one undo step. Returns how many entries were added and how many of
        the route's timed points were skipped; ``average_speed`` is in m/s."""
        feature = self.state.layer_item_map.get(feature_id)
        unit = self.state.unit_map.get(unit_id)
        if feature is None or unit is None or not is_assignable_track(feature):
            return 0, 0
        states, skipped = track_states(
            feature,
            self.state.current_time,
            add_start_position=not unit.get("location") and not (unit.get("_state") or {}).get("location"),
            average_speed=average_speed,
        )
        if states:
            with self.transaction("Assign track to unit"):
                for entry in states:
                    self.add_unit_state_entry(unit_id, entry, merge=True)
        return len(states), skipped

    # -- unit timelines --------------------------------------------------------

    def add_unit_position(
        self,
        unit_id: str,
        coordinates: list | None,
        at_time: int | None = None,
        via: list | None = None,
        via_start_time: int | None = None,
    ) -> None:
        """Place a unit at ``coordinates`` (None takes it off the map) at the current
        time or ``at_time``: a new entry, or the location of an entry at that time."""
        unit = self.state.unit_map.get(unit_id)
        if unit is None:
            return
        t = self.state.current_time if at_time is None else int(at_time)
        new_state: dict[str, Any] = {"t": t, "location": coordinates}
        if via:
            new_state["via"] = via
        if via_start_time is not None:
            new_state["viaStartTime"] = via_start_time
        entries = list(unit.get("state") or [])
        for index, entry in enumerate(entries):
            if t < entry["t"]:
                entries.insert(index, {"id": new_id(), **new_state})
                break
            if t == entry["t"]:
                entries[index] = {**entry, **new_state}
                break
        else:
            entries.append({"id": new_id(), **new_state})
        with self.transaction("Move unit") as changes:
            self._set(unit, "state", entries)
            changes.units.add(unit_id)

    def add_unit_state_entry(self, unit_id: str, entry: dict, merge: bool = False) -> None:
        """Insert a timeline entry in time order. With ``merge``, an entry already at the
        same time takes the new fields, and resource updates merge by resource."""
        unit = self.state.unit_map.get(unit_id)
        if unit is None:
            return
        new_entry = copy.deepcopy(entry)
        new_entry["id"] = new_id()
        new_entry["t"] = int(new_entry["t"])
        entries = list(unit.get("state") or [])
        t = new_entry["t"]
        for index, existing in enumerate(entries):
            if t > existing["t"]:
                continue
            if merge and existing["t"] == t:
                merged = {**existing, **{k: v for k, v in new_entry.items() if k not in ("id", "t", "update", "diff")}}
                for block in ("update", "diff"):
                    incoming = new_entry.get(block)
                    if incoming:
                        source = existing.get(block) or {}
                        merged[block] = {
                            kind: _merge_by_id(source.get(kind) or [], incoming.get(kind) or [])
                            for kind in RESOURCE_KINDS
                            if source.get(kind) or incoming.get(kind)
                        }
                entries[index] = merged
            else:
                entries.insert(index, new_entry)
            break
        else:
            entries.append(new_entry)
        with self.transaction("Update unit timeline") as changes:
            self._set(unit, "state", entries)
            changes.units.add(unit_id)
            if new_entry.get("hierarchy"):
                changes.structure = True

    def remove_unit_from_map(self, unit_id: str, t: int) -> None:
        """``removeUnitFromMap``: the unit off the map from ``t``. Its later planned moves
        go too, since they would put it back; what else those entries hold, such as a
        status, stays."""
        unit = self.state.unit_map.get(unit_id)
        if unit is None:
            return
        t = int(t)
        entries = [dict(entry) for entry in unit.get("state") or []]
        index = next((i for i, entry in enumerate(entries) if entry["t"] >= t), None)
        if index is not None and entries[index]["t"] == t:
            entries[index]["location"] = None
        else:
            gone = {"id": new_id(), "t": t, "location": None}
            entries.insert(len(entries) if index is None else index, gone)
        for entry in entries:
            if entry["t"] < t:
                continue
            if entry["t"] > t:
                entry.pop("location", None)
            for key in ("via", "viaStartTime", "interpolate"):
                entry.pop(key, None)
        # isNotEmptyState: an entry left with nothing but its id and time goes.
        kept = [entry for entry in entries if any(key not in ("id", "t") for key in entry)]
        with self.transaction("Remove from map") as changes:
            self._set(unit, "state", kept)
            changes.units.add(unit_id)

    def leg_departure_window(self, unit_id: str, index: int) -> dict | None:
        """getLegDepartureWindow: for the leg that ends at state entry ``index``, when the
        unit reaches its start (``earliest``, None from the untimed initial location), when
        it arrives (``arrival``) and the departure it was given (``departure``), or None
        when no leg ends there."""
        unit = self.state.unit_map.get(unit_id)
        entries = (unit or {}).get("state") or []
        if not 0 <= index < len(entries):
            return None
        entry = entries[index]
        if not entry.get("location") or entry.get("interpolate") is False:
            return None
        previous = track_points.preceding_track_point(unit, index)
        if previous is None:
            return None
        return {"earliest": previous.get("t"), "arrival": entry["t"], "departure": entry.get("viaStartTime")}

    def leg_after_waypoint(self, unit_id: str, index: int) -> tuple[int, dict] | None:
        """getLegAfterWaypoint: the leg that sets off from a waypoint (the initial location
        is index -1), as (the state entry it ends at, its departure window); None when
        the path ends or breaks there."""
        unit = self.state.unit_map.get(unit_id)
        following = track_points.following_location_state(unit, index) if unit else None
        window = self.leg_departure_window(unit_id, following[0]) if following else None
        return (following[0], window) if window else None

    def set_leg_departure_time(self, unit_id: str, index: int, t: int | None) -> bool:
        """setLegDepartureTime: the leg that ends at ``index`` sets off at ``t``, so the
        unit holds at the leg's start until then and travels the leg faster, arriving
        when it did. A time no later than its arrival at the start, or None, clears the
        hold. False when the leg cannot set off at ``t``."""
        window = self.leg_departure_window(unit_id, index)
        if window is None or (t is not None and t >= window["arrival"]):
            return False
        departure = t if t is not None and (window["earliest"] is None or t > window["earliest"]) else None
        if departure != window["departure"]:
            self.update_unit_state_entry(unit_id, index, {"viaStartTime": departure})
        return True

    def update_unit_state_entry(self, unit_id: str, index: int, data: dict) -> None:
        unit = self.state.unit_map.get(unit_id)
        entries = list((unit or {}).get("state") or [])
        if not 0 <= index < len(entries):
            return
        entry = dict(entries[index])
        for key, value in data.items():
            if value is None and key not in ("location", "status"):
                entry.pop(key, None)
            else:
                entry[key] = parse_time(value) if key == "t" else copy.deepcopy(value)
        entries[index] = entry
        entries.sort(key=lambda e: e["t"])
        with self.transaction("Update unit timeline") as changes:
            self._set(unit, "state", entries)
            changes.units.add(unit_id)
            changes.structure = True

    def delete_unit_state_entry(self, unit_id: str, index: int) -> None:
        unit = self.state.unit_map.get(unit_id)
        entries = list((unit or {}).get("state") or [])
        if not 0 <= index < len(entries):
            return
        del entries[index]
        with self.transaction("Delete timeline entry") as changes:
            self._set(unit, "state", entries)
            changes.units.add(unit_id)
            changes.structure = True

    def delete_unit_state_entry_by_id(self, unit_id: str, entry_id: str) -> None:
        unit = self.state.unit_map.get(unit_id)
        entries = (unit or {}).get("state") or []
        index = next((i for i, e in enumerate(entries) if e.get("id") == entry_id), -1)
        if index >= 0:
            self.delete_unit_state_entry(unit_id, index)

    def update_unit_state_via(
        self, unit_id: str, action: str, index: int, via_index: int, position: list | None = None
    ) -> None:
        """``updateUnitStateVia``: insert (``add``), replace (``modify``) or ``remove`` a via
        point of the timeline entry at ``index``."""
        unit = self.state.unit_map.get(unit_id)
        entries = list((unit or {}).get("state") or [])
        if not 0 <= index < len(entries):
            return
        via = list(entries[index].get("via") or [])
        if action == "add":
            via.insert(via_index, position)
        elif action == "modify" and 0 <= via_index < len(via):
            via[via_index] = position
        elif action == "remove" and 0 <= via_index < len(via):
            del via[via_index]
        else:
            return
        entries[index] = {**entries[index], "via": via}
        with self.transaction("Edit track") as changes:
            self._set(unit, "state", entries)
            changes.units.add(unit_id)

    def can_convert_waypoint_to_via_point(self, unit_id: str, index: int) -> bool:
        unit = self.state.unit_map.get(unit_id)
        return unit is not None and track_points.can_convert_waypoint(unit, index)

    def can_convert_via_point_to_waypoint(self, unit_id: str, index: int, via_index: int) -> bool:
        unit = self.state.unit_map.get(unit_id)
        return unit is not None and track_points.can_convert_via_point(unit, index, via_index)

    def convert_via_point_to_waypoint(self, unit_id: str, index: int, via_index: int) -> None:
        """convertViaPointToWaypoint: the via point becomes a waypoint of its own, timed
        from the leg's average pace, so the unit keeps to the same path at the same
        speed; the leg's earlier via points go with it, the later ones stay."""
        unit = self.state.unit_map.get(unit_id)
        if unit is None or not track_points.can_convert_via_point(unit, index, via_index):
            return
        entries = [dict(entry) for entry in unit.get("state") or []]
        entry = entries[index]
        previous = track_points.preceding_track_point(unit, index)
        t = track_points.compute_via_point_time(previous, entry, via_index, track_points.unit_speed_mps(unit))
        new_entry = {"id": new_id(), "t": t, "location": copy.deepcopy(entry["via"][via_index])}
        leading = copy.deepcopy(entry["via"][:via_index])
        if leading:
            new_entry["via"] = leading
        # The first half of the split leg keeps the original start time.
        if entry.get("viaStartTime") is not None:
            new_entry["viaStartTime"] = entry["viaStartTime"]
        trailing = entry["via"][via_index + 1 :]
        if trailing:
            entry["via"] = trailing
        else:
            entry.pop("via", None)
        # The second half now starts at the new waypoint.
        entry.pop("viaStartTime", None)
        # Rounding can put the new time before entries without a location, so it goes
        # where the list stays sorted.
        insert_at = index
        while insert_at > 0 and entries[insert_at - 1]["t"] > t:
            insert_at -= 1
        entries.insert(insert_at, new_entry)
        with self.transaction("Add unit position") as changes:
            self._set(unit, "state", entries)
            changes.units.add(unit_id)
            changes.structure = True

    def convert_waypoint_to_via_point(self, unit_id: str, index: int) -> None:
        """convertWaypointToViaPoint: the waypoint's legs merge and it becomes a via point
        on the merged leg, its own time dropped; an entry left with nothing else goes."""
        unit = self.state.unit_map.get(unit_id)
        if unit is None or not track_points.can_convert_waypoint(unit, index):
            return
        entries = [dict(entry) for entry in unit.get("state") or []]
        entry = entries[index]
        following_index, _following = track_points.following_location_state(unit, index)
        following = entries[following_index]
        following["via"] = copy.deepcopy([*(entry.get("via") or []), entry["location"], *(following.get("via") or [])])
        # The merged leg starts where the removed waypoint's leg did.
        if entry.get("viaStartTime") is not None:
            following["viaStartTime"] = entry["viaStartTime"]
        else:
            following.pop("viaStartTime", None)
        for key in ("location", "via", "viaStartTime"):
            entry.pop(key, None)
        if track_points.is_empty_state(entry) and not entry.get("title") and not entry.get("description"):
            del entries[index]
        with self.transaction("Add unit position") as changes:
            self._set(unit, "state", entries)
            changes.units.add(unit_id)
            changes.structure = True

    def clear_unit_state(self, unit_id: str) -> None:
        unit = self.state.unit_map.get(unit_id)
        if unit is None:
            return
        with self.transaction("Clear unit timeline") as changes:
            self._set(unit, "state", [])
            changes.units.add(unit_id)
            changes.structure = True

    def set_unit_state(self, unit_id: str, entries: list[dict]) -> None:
        unit = self.state.unit_map.get(unit_id)
        if unit is None:
            return
        normalized = [{**copy.deepcopy(e), "t": parse_time(e["t"]), "id": e.get("id") or new_id()} for e in entries]
        normalized.sort(key=lambda e: e["t"])
        with self.transaction("Set unit timeline") as changes:
            self._set(unit, "state", normalized)
            changes.units.add(unit_id)
            changes.structure = True

    def convert_state_entry_to_initial_location(self, unit_id: str, index: int) -> None:
        """Make a timeline position the unit's untimed base location."""
        unit = self.state.unit_map.get(unit_id)
        entries = (unit or {}).get("state") or []
        if not 0 <= index < len(entries) or not entries[index].get("location"):
            return
        location = list(entries[index]["location"])
        with self.transaction("Set initial location"):
            self.delete_unit_state_entry(unit_id, index)
            self.update_unit(unit_id, {"location": location})
