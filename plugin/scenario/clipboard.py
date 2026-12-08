"""Units through the clipboard as ORBAT Mapper's ORBAT panel copies and pastes them
(OrbatPanel.vue, importexport/convertUtils.ts): the copied units in file form under
``application/orbat``, their names indented as text, and pasted units added under a
parent with new ids, no timeline, and the catalogue names they carry resolved or made."""

from __future__ import annotations

import copy
import json
from typing import Any

from plugin.scenario import codec
from plugin.scenario.sidc import set_sid

MIME_TYPE = "application/orbat"
RESOURCE_CATALOGS = (("equipment", "equipment_map", "equipment"), ("personnel", "personnel_map", "personnel"))


def _with_new_ids(unit: dict) -> dict:
    unit = dict(unit)
    unit["id"] = codec.new_id()
    unit["subUnits"] = [_with_new_ids(child) for child in unit.get("subUnits") or []]
    return unit


def units_to_clipboard(state, unit_ids: list[str], time_zone: str) -> tuple[str, str]:
    """serializeUnit with new ids, written as io.stringifyObject writes it, and the
    orbatToText lines: each name on its own line, a tab per level."""
    units = [_with_new_ids(codec.unit_to_external(state, unit_id)) for unit_id in unit_ids]
    finalized = codec._finalize(units, time_zone)
    lines = []

    def walk(unit: dict, depth: int) -> None:
        lines.append("\t" * depth + (unit.get("name") or "") + "\n")
        for child in unit.get("subUnits") or []:
            walk(child, depth + 1)

    for unit in units:
        walk(unit, 0)
    return json.dumps(finalized, indent=2, ensure_ascii=False), "".join(lines)


def parse_units(text: str) -> list[dict] | None:
    """parseApplicationOrbat: a JSON list, else None."""
    if not text or not text.strip():
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, list) and all(isinstance(each, dict) for each in data) else None


def _resource_ids(store, kind: str, entries: Any) -> list[dict]:
    """The unit's equipment or personnel by catalogue id, entries minted by name."""
    catalog = getattr(store.state, f"{kind}_map")
    result = []
    for entry in entries or []:
        name = entry.get("name")
        if not name:
            continue
        found = next((each["id"] for each in catalog.values() if each.get("name") == name), None)
        if found is None:
            found = store.add_catalog_entry(kind, {"name": name})
        result.append({"id": found, **{k: v for k, v in entry.items() if k in ("count", "onHand")}})
    return result


def _supply_ids(store, entries: Any) -> list[dict]:
    result = []
    for entry in entries or []:
        name = entry.get("name")
        if not name:
            continue
        found = next(
            (each["id"] for each in store.state.supply_category_map.values() if each.get("name") == name), None
        )
        if found is None:
            found = store.add_catalog_entry("supplies", {"name": name})
        result.append({"id": found, **{k: v for k, v in entry.items() if k in ("count", "onHand")}})
    return result


def paste_units(store, units: list[dict], parent_id: str) -> list[str]:
    """addUnitHierarchy for each pasted root under ``parent_id``: new ids, the parent
    side's identity, catalogue entries and range ring groups by name, no timeline (the
    web app's paste leaves it out). The roots' new ids; one undo step."""
    side, _group, _parents = store.unit_hierarchy(parent_id)
    identity = (side or {}).get("standardIdentity") or "3"
    added = []

    def status_id(name: str) -> str:
        found = next((each["id"] for each in store.state.unit_status_map.values() if each.get("name") == name), None)
        return found if found is not None else store.add_catalog_entry("statuses", {"name": name})

    def ring_group_id(name: str) -> str:
        found = next(
            (each["id"] for each in store.state.range_ring_group_map.values() if each.get("name") == name), None
        )
        return found if found is not None else store.add_range_ring_group({"name": name})

    def add(unit: dict, under: str) -> str | None:
        internal = {
            key: copy.deepcopy(value)
            for key, value in unit.items()
            if key
            not in (
                "id",
                "subUnits",
                "equipment",
                "personnel",
                "supplies",
                "rangeRings",
                "status",
                "state",
                "_pid",
                "_sid",
                "_gid",
            )
        }
        internal["sidc"] = set_sid(str(unit.get("sidc") or ""), identity)
        internal["equipment"] = _resource_ids(store, "equipment", unit.get("equipment"))
        internal["personnel"] = _resource_ids(store, "personnel", unit.get("personnel"))
        internal["supplies"] = _supply_ids(store, unit.get("supplies"))
        internal["state"] = []
        rings = []
        for ring in unit.get("rangeRings") or []:
            rest = {k: v for k, v in ring.items() if k != "group"}
            rings.append({**rest, "group": ring_group_id(ring["group"])} if ring.get("group") else rest)
        if rings:
            internal["rangeRings"] = rings
        if unit.get("status"):
            internal["status"] = status_id(str(unit["status"]))
        unit_id = store.add_unit(internal, under)
        if unit_id:
            for child in unit.get("subUnits") or []:
                add(child, unit_id)
        return unit_id

    with store.transaction("Paste units"):
        for root in units:
            unit_id = add(root, parent_id)
            if unit_id:
                added.append(unit_id)
    return added
