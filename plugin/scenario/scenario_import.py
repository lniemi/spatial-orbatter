"""Importing from another ORBAT Mapper scenario into the open one: the web app's
ImportOrbatMapperStep with scenarioImportPlan.ts, scenarioImportSummary.ts,
applyScenarioImport.ts and importScenarioLayers.ts.

A side or group is merged by planning it first, on scenario files (the open scenario's
being ``store.to_scenario()``), so the dialog can show what will change before anything
does; ``apply_scenario_import`` then commits the plan as one undo step. Catalogue
entries, custom symbols and overlay layers are copied across directly.
"""

from __future__ import annotations

import copy
import math
import re
from typing import Any, Callable

from plugin.scenario import codec
from plugin.scenario.codec import ScenarioState, new_id
from plugin.scenario.sidc import CUSTOM_SYMBOL_PREFIX
from plugin.timeline.projection import parse_time

#: JavaScript's undefined, which ``comparable`` makes of empty lists.
_ABSENT = object()
#: Where a custom symbol's id starts in its SIDC (CUSTOM_SYMBOL_SLICE).
_CUSTOM_SYMBOL_SLICE = len(CUSTOM_SYMBOL_PREFIX) + 20 + 1
#: The catalogues whose ids an import reuses by name (applyScenarioImport's catalogs).
_IMPORT_CATALOGS = (
    "equipment_map",
    "personnel_map",
    "supply_class_map",
    "supply_uom_map",
    "supply_category_map",
    "range_ring_group_map",
    "unit_status_map",
)
#: The fields that refer to a catalogue entry by id.
_REFERENCE_KEYS = ("id", "status", "group", "supplyClass", "uom")
_LABELS = {"sidc": "Symbol", "subUnits": "Child units", "symbolOptions": "Symbol appearance", "state": "History"}


def _text(value: Any) -> str:
    """``String(value)`` for what scenario fields hold."""
    if value is _ABSENT:
        return "undefined"
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, list):
        return ",".join("" if item is None or item is _ABSENT else _text(item) for item in value)
    if isinstance(value, dict):
        return "[object Object]"
    return str(value)


def _nullish(value: Any) -> bool:
    return value is None or value is _ABSENT


def _date(value: Any) -> float:
    """``+new Date(value)``, NaN for what is not a time."""
    ms = parse_time(value)
    return math.nan if ms is None else ms


def _name(node: dict) -> str:
    return _text(node.get("name", _ABSENT))


def _index(scenario: dict, errors: list | None = None) -> dict[str, dict]:
    """Every side, group and unit by id, with its parent's id, side and kind."""
    result: dict[str, dict] = {}

    def visit(node: dict, side: str, kind: str, parent: str | None = None) -> None:
        if errors is not None and (not node.get("id") or node.get("id") in result):
            errors.append(f"Missing or duplicate ID: {_name(node)} ({_text(node.get('id', _ABSENT))})")
        result[node.get("id")] = {"node": node, "parent": parent, "side": side, "kind": kind}
        if "groups" in node:
            for group in node["groups"] or []:
                visit(group, side, "group", node.get("id"))
        for unit in node.get("subUnits") or []:
            visit(unit, side, "unit", node.get("id"))

    for side in scenario.get("sides") or []:
        visit(side, side.get("id"), "side")
    return result


def _fields(entry: dict) -> dict:
    """What an entry holds for the diff: its own fields, children by id and its parent."""
    node = entry["node"]
    result = {
        key: value for key, value in node.items() if key not in ("subUnits", "groups") and not key.startswith("_")
    }
    result["subUnits"] = [unit.get("id") for unit in node.get("subUnits") or []]
    if "groups" in node:
        result["groups"] = [group.get("id") for group in node["groups"] or []]
    if entry["parent"] is not None:
        result["parent"] = entry["parent"]
    return result


def comparable(value: Any, key: str = "") -> Any:
    """File timestamps may be ISO strings where the store's are numbers; empty lists and
    generated state entry ids are not authored changes. The summary compares with it too."""
    if isinstance(value, list):
        if not value:
            return _ABSENT
        return [comparable(item, "stateEntry" if key == "state" else "") for item in value]
    if isinstance(value, dict):
        result = {}
        for name, item in value.items():
            if key == "stateEntry" and name == "id":
                continue
            item = comparable(item, name)
            if item is not _ABSENT:
                result[name] = item
        return result
    if key in ("t", "viaStartTime") and not _nullish(value):
        ms = _date(value)
        return "NaN" if math.isnan(ms) else ms
    return value


def _equal(first: Any, second: Any, key: str = "") -> bool:
    return comparable(first, key) == comparable(second, key)


def _within(entries: dict, entity_id: Any, scope: str) -> bool:
    seen = set()
    current = entity_id
    while current and current not in seen:
        if current == scope:
            return True
        seen.add(current)
        entry = entries.get(current)
        current = entry["parent"] if entry else None
    return False


def _rank(ids: list, entity_id: Any) -> int:
    return ids.index(entity_id) if entity_id in ids else len(ids)


def _custom_symbol_id(sidc: str) -> str | None:
    return sidc[_CUSTOM_SYMBOL_SLICE:] if sidc.startswith(CUSTOM_SYMBOL_PREFIX) else None


def plan_scenario_import(master: dict, incoming: dict, options: dict, generate_id: Callable[[], str] = new_id) -> dict:
    """``planScenarioImport``: the open scenario with the chosen side or group of
    ``incoming`` merged in, what changes, and why it cannot be applied if it cannot.

    ``options`` are ImportOptions: ``scopeId``, ``action`` (update, replace or copy),
    ``content`` (units-only, units-and-state or state-only), ``states`` (replace or
    add_new), ``selectedIds`` and ``targetSideId``. Included units take the file's
    fields, omitted ones keep theirs; it is not field by field conflict resolution.
    Neither scenario is changed."""
    errors: list[str] = []
    scope_id = options.get("scopeId")
    action = options.get("action")
    content = options.get("content")
    before = _index(master, errors)
    source = _index(copy.deepcopy(incoming), errors)
    merged = copy.deepcopy(master)
    after = _index(merged)
    scope = source.get(scope_id)
    target = before.get(scope_id)
    changes: list[dict] = []
    ignored: list[str] = []
    if not scope or scope["kind"] == "unit":
        errors.append("Select a side or group to import.")
    if action != "copy" and target and target["kind"] != (scope or {}).get("kind"):
        errors.append("Target ID belongs to another entity type.")
    selected = set(options.get("selectedIds") or [])
    included = [
        (entity_id, entry)
        for entity_id, entry in source.items()
        if _within(source, entity_id, scope_id)
        and (entry["kind"] != "unit" or (action == "replace" and content != "state-only") or entity_id in selected)
    ]
    if action == "copy" and content == "state-only":
        errors.append("State-only import cannot create a separate copy.")
    remap = {entity_id: generate_id() for entity_id, _entry in included} if action == "copy" else {}

    def mapped(entity_id: Any) -> Any:
        return remap.get(entity_id, entity_id)

    touched = set()
    if action == "replace" and content != "state-only":
        for entity_id in before:
            if _within(before, entity_id, scope_id):
                after.pop(entity_id, None)
                touched.add(entity_id)
    for entity_id, entry in included:
        old = before.get(entity_id)
        if action != "copy" and old and not _within(before, entity_id, scope_id):
            errors.append(f"{_name(entry['node'])} ({entity_id}) belongs outside the selected target scope.")
            continue
        if content == "state-only" and (entry["kind"] != "unit" or not old):
            if entry["kind"] == "unit":
                ignored.append(f"{_name(entry['node'])}: missing unit; state-only does not add units.")
            continue
        if old and action != "copy" and old["kind"] != entry["kind"]:
            errors.append(f"{_name(entry['node'])}: ID belongs to another entity type.")
            continue
        node = copy.deepcopy(entry["node"])
        parent = old["parent"] if entity_id == scope_id and old and action != "copy" else entry["parent"]
        if entry["kind"] == "unit":
            unit = node
            existing = None if action == "copy" or not old else old["node"]
            existing_states = (existing or {}).get("state") or []
            if content == "state-only":
                if existing is None:
                    # A copy has no unit to take the history; the error is already
                    # recorded. The web app's planner throws here instead.
                    continue
                node = copy.deepcopy(existing)
                parent = old["parent"]
            if content == "units-only":
                node["state"] = copy.deepcopy(existing_states)
            elif options.get("states") == "add_new":
                times = [_date(state.get("t")) for state in existing_states]
                latest = math.nan if any(math.isnan(t) for t in times) else max(times, default=-math.inf)
                additions = [state for state in unit.get("state") or [] if _date(state.get("t")) > latest]
                skipped = len(unit.get("state") or []) - len(additions)
                if skipped:
                    ignored.append(f"{_name(unit)}: {skipped} states at or before the latest timestamp ignored.")
                node["state"] = [*copy.deepcopy(existing_states), *additions]
            else:
                node["state"] = copy.deepcopy(unit.get("state") or [])
            if action == "copy":
                for state in node.get("state") or []:
                    state["id"] = generate_id()
                    hierarchy = state.get("hierarchy")
                    if hierarchy:
                        if "targetId" in hierarchy:
                            hierarchy["targetId"] = mapped(hierarchy["targetId"])
                        if hierarchy.get("parentId"):
                            hierarchy["parentId"] = mapped(hierarchy["parentId"])
        node["id"] = mapped(entity_id)
        if parent:
            parent = mapped(parent)
        if entity_id == scope_id and entry["kind"] == "group" and (action == "copy" or not target):
            parent = options.get("targetSideId")
        after[node["id"]] = {**entry, "node": node, "parent": parent}
        touched.add(node["id"])

    # Check the final graph before rebuilding it; this also catches references from kept
    # units to what an explicit replacement removes.
    mapped_scope = mapped(scope_id)
    for entity_id, entry in after.items():
        name = _name(entry["node"])
        parent = entry["parent"]
        if parent and parent not in after:
            errors.append(f"{name}: unresolved parent {parent}.")
        if entry["kind"] == "group" and parent and (after.get(parent) or {}).get("kind") != "side":
            errors.append(f"{name}: a group must belong to a side.")
        if entry["kind"] != "side" and not parent:
            errors.append(f"{name}: missing parent.")
        if entity_id in touched and parent and entity_id != mapped_scope and not _within(after, parent, mapped_scope):
            errors.append(f"{name}: parent lies outside selected scope.")
        seen = {entity_id}
        while parent and parent in after:
            if parent in seen:
                errors.append(f"{name}: hierarchy cycle.")
                break
            seen.add(parent)
            parent = after[parent]["parent"]
        if entry["kind"] == "unit":
            for state in entry["node"].get("state") or []:
                hierarchy = state.get("hierarchy")
                if not hierarchy:
                    continue
                for ref in [ref for ref in (hierarchy.get("targetId"), hierarchy.get("parentId")) if ref]:
                    if ref not in after or (entity_id in touched and not _within(after, ref, mapped_scope)):
                        errors.append(f"{name}: unresolved or out-of-scope hierarchy reference {ref}.")

    if not errors:
        merged["sides"] = []
        for entry in after.values():
            if entry["node"].get("subUnits") is not None:
                entry["node"]["subUnits"] = []
            if "groups" in entry["node"]:
                entry["node"]["groups"] = []
        for entry in after.values():
            if entry["kind"] == "side":
                merged["sides"].append(entry["node"])
                continue
            parent = after[entry["parent"]]["node"]
            if entry["kind"] == "group" and "groups" in parent:
                parent["groups"].append(entry["node"])
            else:
                if parent.get("subUnits") is None:
                    parent["subUnits"] = []
                parent["subUnits"].append(entry["node"])
        side_order = [side.get("id") for side in master.get("sides") or []]
        merged["sides"].sort(key=lambda side: _rank(side_order, side.get("id")))
        if scope and scope["kind"] == "group" and target and target["parent"] and action != "copy":
            order = [group.get("id") for group in before[target["parent"]]["node"]["groups"]]
            after[target["parent"]]["node"]["groups"].sort(key=lambda group: _rank(order, group.get("id")))
        if content != "state-only":
            for source_id, entry in included:
                destination = after.get(mapped(source_id))
                if not destination:
                    continue
                ordered = [
                    mapped(unit.get("id"))
                    for unit in entry["node"].get("subUnits") or []
                    if mapped(unit.get("id")) in touched
                ]
                if destination["node"].get("subUnits") is not None:
                    destination["node"]["subUnits"].sort(
                        key=lambda unit, ordered=ordered: _rank(ordered, unit.get("id"))
                    )
                if "groups" in destination["node"] and "groups" in entry["node"]:
                    order = [mapped(group.get("id")) for group in entry["node"]["groups"]]
                    destination["node"]["groups"].sort(key=lambda group, order=order: _rank(order, group.get("id")))

    for entity_id in dict.fromkeys([*before, *after]):
        old, new = before.get(entity_id), after.get(entity_id)
        old_fields = _fields(old) if old else None
        new_fields = _fields(new) if new else None
        same = _equal(old_fields, new_fields)
        if entity_id not in touched and not _within(before, entity_id, scope_id) and same:
            continue
        if not old:
            effect = "added"
        elif not new:
            effect = "removed"
        elif not same:
            effect = "changed"
        else:
            effect = "preserved" if entity_id not in touched else "unchanged"
        shown = new or old
        changes.append(
            {
                "id": entity_id,
                "name": shown["node"].get("name"),
                "kind": shown["kind"],
                "effect": effect,
                "before": old_fields,
                "after": new_fields,
            }
        )

    # Bring in the definitions additions need, without unrelated catalogues and without
    # overwriting the open scenario's own. Scenario files name a unit's resources.
    dependencies: list[dict] = []
    changed_units = [
        after[change["id"]]["node"]
        for change in changes
        if change["kind"] == "unit" and change["effect"] in ("added", "changed")
    ]

    def add_definitions(kind: str, existing: list, definitions: list, required: set) -> list:
        names = {entry.get("name") for entry in existing}
        added = [entry for entry in definitions if entry.get("name") in required and entry.get("name") not in names]
        dependencies.extend({"kind": kind, "name": entry.get("name"), "definition": entry} for entry in added)
        return [*existing, *copy.deepcopy(added)]

    def resource_names(key: str) -> set:
        names = set()
        for unit in changed_units:
            names.update(entry.get("name") for entry in unit.get(key) or [])
            for state in unit.get("state") or []:
                for block in ("update", "diff"):
                    names.update(entry.get("name") for entry in (state.get(block) or {}).get(key) or [])
        return names

    for key, kind, resource in (
        ("equipment", "Equipment", "equipment"),
        ("personnel", "Personnel", "personnel"),
        ("supplyCategories", "Supply", "supplies"),
    ):
        merged[key] = add_definitions(kind, merged.get(key) or [], incoming.get(key) or [], resource_names(resource))
    symbol_ids = {
        _custom_symbol_id(sidc)
        for unit in changed_units
        for sidc in [unit.get("sidc"), *[state.get("sidc") for state in unit.get("state") or []]]
        if sidc
    } - {None, ""}
    existing_symbols = (merged.get("settings") or {}).get("customSymbols") or []
    added_symbols = [
        symbol
        for symbol in (incoming.get("settings") or {}).get("customSymbols") or []
        if symbol.get("id") in symbol_ids and not any(each.get("id") == symbol.get("id") for each in existing_symbols)
    ]
    if added_symbols:
        if merged.get("settings") is None:
            merged["settings"] = {"rangeRingGroups": [], "statuses": [], "supplyClasses": [], "supplyUoMs": []}
        merged["settings"]["customSymbols"] = [*existing_symbols, *copy.deepcopy(added_symbols)]
        dependencies.extend(
            {"kind": "Symbol", "name": symbol.get("name"), "definition": symbol} for symbol in added_symbols
        )
    return {
        "scenario": merged,
        "changes": changes,
        "errors": list(dict.fromkeys(errors)),
        "ignored": ignored,
        "dependencies": dependencies,
        "options": copy.deepcopy(options),
        "hasChanges": any(change["effect"] in ("added", "changed", "removed") for change in changes),
    }


def scope_unit_ids(scenario: dict, scope_id: str) -> list[str]:
    """Every unit of a scenario file's side or group, depth first: what the web app
    ticks when a side or group is chosen."""
    ids: list[str] = []

    def walk(units) -> None:
        for unit in units or []:
            ids.append(unit.get("id"))
            walk(unit.get("subUnits"))

    for side in scenario.get("sides") or []:
        groups = side.get("groups") or []
        if side.get("id") == scope_id:
            walk(side.get("subUnits"))
            for group in groups:
                walk(group.get("subUnits"))
        for group in groups:
            if group.get("id") == scope_id:
                walk(group.get("subUnits"))
    return ids


# -- describing a plan (scenarioImportSummary.ts) ----------------------------------------


def _label(key: str) -> str:
    return _LABELS.get(key) or key[:1].upper() + re.sub(r"[A-Z]", lambda match: f" {match.group(0).lower()}", key[1:])


def _count(n: int) -> str:
    return f"{n} {'entry' if n == 1 else 'entries'}"


def describe_import_change(change: dict, name_for_id: Callable[[str], str]) -> list[str]:
    """``describeImportChange``: short sentences on what one change does."""
    effect, kind = change["effect"], change["kind"]
    if effect == "removed":
        return [f"This {kind} and its data will be removed."]
    if effect == "preserved":
        return ["Not included in this update; kept as it is."]
    if effect == "unchanged":
        return ["Already matches; no changes needed."]
    before = change.get("before") or {}
    after = change.get("after") or {}
    messages = [f"New {kind} will be added."] if effect == "added" else []
    for key in dict.fromkeys([*before, *after]):
        old, new = before.get(key, _ABSENT), after.get(key, _ABSENT)
        if key == "id" or (key == "name" and effect == "added") or _equal(old, new, key):
            continue
        if key == "parent":
            messages.append(
                f"Added under {name_for_id(_text(new))}."
                if _nullish(old)
                else f"Moved from {name_for_id(_text(old))} to {name_for_id(_text(new))}."
            )
        elif key == "state":
            remaining = list(old) if isinstance(old, list) else []
            # Identical entries pair off first, so a repeated entry cannot hide a removal.
            unmatched = []
            for entry in new if isinstance(new, list) else []:
                index = next((n for n, each in enumerate(remaining) if _equal(each, entry, "stateEntry")), -1)
                if index < 0:
                    unmatched.append(entry)
                else:
                    remaining.pop(index)
            updated = 0
            for entry in unmatched:
                index = next(
                    (
                        n
                        for n, each in enumerate(remaining)
                        if (each.get("id") and each.get("id") == entry.get("id"))
                        or _date(each.get("t")) == _date(entry.get("t"))
                    ),
                    -1,
                )
                if index >= 0:
                    updated += 1
                    remaining.pop(index)
            added = len(unmatched) - updated
            parts = [
                part
                for part in (
                    added and f"{_count(added)} added",
                    updated and f"{_count(updated)} updated",
                    remaining and f"{_count(len(remaining))} removed",
                )
                if part
            ]
            messages.append(f"History: {', '.join(parts)}." if parts else "History entries reordered.")
        elif key in ("subUnits", "groups"):
            old_ids = old if isinstance(old, list) else []
            new_ids = new if isinstance(new, list) else []
            added_ids = [each for each in new_ids if each not in old_ids]
            removed_ids = [each for each in old_ids if each not in new_ids]
            if added_ids:
                messages.append(f"{_label(key)} added: {', '.join(name_for_id(each) for each in added_ids)}.")
            if removed_ids:
                messages.append(
                    f"{_label(key)} moved or removed: {', '.join(name_for_id(each) for each in removed_ids)}."
                )
            if not added_ids and not removed_ids:
                messages.append(f"{_label(key)} reordered.")
        elif key == "sidc":
            messages.append("Symbol set." if _nullish(old) else "Symbol changed.")
        elif key == "location":
            messages.append(
                "Location removed." if _nullish(new) else "Location added." if _nullish(old) else "Location changed."
            )
        elif _nullish(new) or (isinstance(new, list) and not new):
            messages.append(f"{_label(key)} cleared.")
        elif isinstance(new, (str, int, float, bool)):
            messages.append(f"{_label(key)}: {'not set' if _nullish(old) else _text(old)} → {_text(new)}.")
        else:
            messages.append(f"{_label(key)} {'added' if _nullish(old) else 'changed'}.")
    return messages


def summarize_import_plan(changes: list[dict], options: dict) -> dict:
    """``summarizeImportPlan``: the verb for the action and the tally of units."""
    counts = dict.fromkeys(("added", "changed", "removed", "unchanged", "preserved"), 0)
    for change in changes:
        if change["kind"] == "unit":
            counts[change["effect"]] += 1
    parts = [f"{counts['changed']} {'unit' if counts['changed'] == 1 else 'units'} updated", f"{counts['added']} added"]
    if counts["removed"]:
        parts.append(f"{counts['removed']} removed")
    parts.append(f"{counts['unchanged'] + counts['preserved']} left unchanged")
    if options.get("content") == "state-only":
        verb = "Update history for"
    else:
        verb = {"replace": "Replace", "copy": "Create a separate copy of"}.get(options.get("action"), "Update")
    return {"counts": counts, "action": verb, "sentence": ", ".join(parts) + "."}


# -- applying a plan (applyScenarioImport.ts) -----------------------------------------------


def _prepare_import(plan: dict, current: ScenarioState) -> ScenarioState:
    """The planned scenario as store state, its catalogue entries taking the open
    scenario's ids where the names match: loading a file mints fresh ones. Only the known
    reference fields are remapped, never other text."""
    prepared = codec.state_from_scenario(plan["scenario"])
    ids = {}
    for map_name in _IMPORT_CATALOGS:
        by_name = {entry.get("name"): entry["id"] for entry in getattr(current, map_name).values()}
        for entry in getattr(prepared, map_name).values():
            ids[entry["id"]] = by_name.get(entry.get("name"), entry["id"])

    def remap(value: Any) -> None:
        if isinstance(value, list):
            for item in value:
                remap(item)
        elif isinstance(value, dict):
            for key, item in value.items():
                if key in _REFERENCE_KEYS and isinstance(item, str) and item in ids:
                    value[key] = ids[item]
                else:
                    remap(item)

    remap(prepared.unit_map)
    for map_name in _IMPORT_CATALOGS:
        entries = list(getattr(prepared, map_name).values())
        for entry in entries:
            remap(entry)
        setattr(prepared, map_name, {entry["id"]: entry for entry in entries})
    return prepared


def apply_scenario_import(store, plan: dict) -> None:
    """``applyScenarioImport``: the reviewed plan committed as one undo step."""
    if plan["errors"]:
        raise ValueError("Resolve import conflicts first.")
    if not plan["hasChanges"]:
        return
    modified = {change["id"] for change in plan["changes"] if change["effect"] in ("added", "changed")}
    store.merge_scenario_state(_prepare_import(plan, store.state), modified)


# -- layers, catalogues and symbols ------------------------------------------------------


def _without_internal(value: dict) -> dict:
    return {key: item for key, item in value.items() if not key.startswith("_")}


def _available_id(requested: str, occupied: set, generate_id: Callable[[], str]) -> str:
    entity_id = requested
    while entity_id in occupied:
        entity_id = generate_id()
    occupied.add(entity_id)
    return entity_id


def import_overlay_layers(
    store,
    source: ScenarioState,
    layer_ids: list[str],
    replace_layer_ids: list[str] = (),
    generate_id: Callable[[], str] = new_id,
) -> dict:
    """``importScenarioOverlayLayers``: the chosen overlay layers of a loaded scenario
    with their features, as one undo step. Layer and feature ids are kept unless taken;
    a layer in ``replace_layer_ids`` takes the place of the open scenario's layer with
    its id instead."""
    selected = set(layer_ids)
    replace = set(replace_layer_ids)
    target = store.state
    occupied_layers = set(target.layer_stack_map)
    occupied_items = set(target.layer_item_map)
    result = {"importedLayerIds": [], "importedItemIds": []}
    with store.transaction("Import layers"):
        for source_layer_id in source.layer_stack:
            if source_layer_id not in selected:
                continue
            layer = source.layer_stack_map.get(source_layer_id)
            if not layer or layer.get("kind") != "overlay":
                continue
            existing = target.layer_stack_map.get(layer["id"])
            replacing = layer["id"] in replace and existing is not None and existing.get("kind") == "overlay"
            previous_index = target.layer_stack.index(layer["id"]) if replacing else -1
            if replacing:
                occupied_items.difference_update(existing["items"])
                store.delete_layer(layer["id"])
                occupied_layers.discard(layer["id"])
            layer_id = _available_id(layer["id"], occupied_layers, generate_id)
            fields = _without_internal(layer)
            items = fields.pop("items", None) or []
            locked = fields.pop("locked", None)
            # A locked layer has to take its features before it is locked again.
            store.add_layer({**fields, "id": layer_id, "kind": "overlay", "items": [], "locked": False})
            if previous_index >= 0:
                store.move_layer(layer_id, previous_index)
            result["importedLayerIds"].append(layer_id)
            for source_item_id in items:
                item = source.layer_item_map.get(source_item_id)
                if not item:
                    continue
                item_id = _available_id(item["id"], occupied_items, generate_id)
                added = store.add_feature({**_without_internal(item), "id": item_id}, layer_id, allow_mismatch=True)
                if added is not None:
                    result["importedItemIds"].append(added)
            if locked:
                store.update_layer(layer_id, {"locked": True})
    return result


def preview_overlay_replacement(source: ScenarioState, target: ScenarioState, layer_id: str) -> dict | None:
    """``previewScenarioOverlayReplacement``: which features replacing a layer adds,
    changes, removes and leaves as they are."""
    incoming = source.layer_stack_map.get(layer_id)
    existing = target.layer_stack_map.get(layer_id)
    if (incoming or {}).get("kind") != "overlay" or (existing or {}).get("kind") != "overlay":
        return None
    old_ids = set(existing["items"])
    new_ids = set(incoming["items"])
    added, changed, unchanged = [], [], []
    for item_id in incoming["items"]:
        if item_id not in old_ids:
            added.append(item_id)
        elif _without_internal(source.layer_item_map.get(item_id) or {}) == _without_internal(
            target.layer_item_map.get(item_id) or {}
        ):
            unchanged.append(item_id)
        else:
            changed.append(item_id)
    removed = [item_id for item_id in existing["items"] if item_id not in new_ids]
    return {
        "layerId": layer_id,
        "name": existing.get("name"),
        "added": added,
        "removed": removed,
        "changed": changed,
        "unchanged": unchanged,
    }


def import_catalog_entries(store, catalog: str, entries: list[dict]) -> None:
    """Equipment, personnel or statuses from a scenario file, skipping names the open
    scenario already has, as one undo step. Custom symbols are copied as they are."""
    map_name = {
        "equipment": "equipment_map",
        "personnel": "personnel_map",
        "statuses": "unit_status_map",
        "customSymbols": "custom_symbol_map",
    }[catalog]
    names = set() if catalog == "customSymbols" else {e.get("name") for e in getattr(store.state, map_name).values()}
    with store.transaction("Import scenario data"):
        for entry in entries:
            if entry.get("name") in names:
                continue
            store.add_catalog_entry(catalog, entry)


def import_supply_categories(store, source: ScenarioState, categories: list[dict]) -> None:
    """``doSupplyCategoryImport``: supply categories of a loaded scenario, skipping names
    the open scenario has, their classes and units of measure matched by name or added."""
    state = store.state
    category_names = {entry.get("name") for entry in state.supply_category_map.values()}
    class_ids = {entry.get("name"): entry["id"] for entry in state.supply_class_map.values()}
    uom_ids = {entry.get("name"): entry["id"] for entry in state.supply_uom_map.values()}
    with store.transaction("Import scenario data"):
        for category in categories:
            if category.get("name") in category_names:
                continue
            fields = dict(category)
            supply_class = source.supply_class_map.get(category.get("supplyClass") or "")
            if supply_class:
                fields["supplyClass"] = class_ids.get(supply_class.get("name")) or store.add_catalog_entry(
                    "supplyClasses", supply_class
                )
            uom = source.supply_uom_map.get(category.get("uom") or "")
            if uom:
                fields["uom"] = uom_ids.get(uom.get("name")) or store.add_catalog_entry("supplyUoMs", uom)
            store.add_catalog_entry("supplies", fields)
