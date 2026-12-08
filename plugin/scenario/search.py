"""ORBAT Mapper's search palette behind the scenes (composables/searching.ts): units,
features and layers, map layers, events and the palette's actions found with fuzzysort
2.0.4, the best ten of each kind, the kinds ordered by their best hit."""

from __future__ import annotations

from html import escape
from typing import Any

from plugin.scenario.spreadsheet import _algorithm, _Search, _Target

HITS_PER_KIND = 10

#: The palette's actions (useActionSearch's actionItems) the plugin can do, in its order:
#: (action, label, icon). Sharing needs the web app's own service and the plugin has no
#: opened or saved baseline to revert to, so those four are left out.
ACTIONS: tuple[tuple[str, str, str], ...] = (
    ("save", "Save scenario", "save"),
    ("restoreOriginal", "Revert scenario to opened state", "history"),
    ("revertToSaved", "Revert scenario to saved version", "history"),
    ("loadNew", "Load scenario", "upload"),
    ("createNew", "Create new scenario", "add"),
    ("exportJson", "Download scenario", "download"),
    ("import", "Import data", "upload"),
    ("export", "Export scenario data", "download"),
    ("exportToImage", "Export map as image", "image"),
    ("addEquipment", "Add new equipment", "add"),
    ("addPersonnel", "Add new personnel category", "add"),
    ("exportToClipboard", "Copy scenario to clipboard", "default"),
    ("addSide", "Add side", "add"),
    ("addTileJSONLayer", "Add TileJSON map layer", "add"),
    ("addXYZLayer", "Add XYZ map layer", "add"),
    ("addImageLayer", "Add image layer", "add"),
    ("startPlayback", "Start playback", "play"),
    ("stopPlayback", "Pause playback", "pause"),
    ("increaseSpeed", "Speed up playback", "increaseSpeed"),
    ("decreaseSpeed", "slow down playback", "decreaseSpeed"),
)


def fuzzy_go(search: str, targets: list[tuple[Any, list[str | None]]]) -> list[tuple[float, Any, list]]:
    """fuzzysort.go with ``keys``: each object scored by the best of its texts (an empty
    or missing one skipped), the matches ordered by score, as (score, object, the texts'
    results, each (score, matched positions, text) or None)."""
    prepared = _Search(search)
    if not prepared.codes:
        return []
    hits = []
    for index, (obj, texts) in enumerate(targets):
        results = []
        for text in texts:
            result = _algorithm(prepared, _Target(text)) if text else None
            results.append((result[0], result[1], text) if result else None)
        scores = [result[0] for result in results if result]
        if scores:
            hits.append((max(scores), index, obj, results))
    hits.sort(key=lambda hit: (-hit[0], hit[1]))
    return [(score, obj, results) for score, _index, obj, results in hits]


def highlight(text: str, positions: list[int]) -> str:
    """fuzzysort.highlight: the text with its matched characters in ``<b>``, escaped for
    a rich-text label."""
    matched = set(positions)
    pieces = []
    opened = False
    for index, char in enumerate(text):
        if index in matched and not opened:
            pieces.append("<b>")
            opened = True
        elif index not in matched and opened:
            pieces.append("</b>")
            opened = False
        pieces.append(escape(char))
    if opened:
        pieces.append("</b>")
    return "".join(pieces)


def _hit(category: str, obj: dict, score: float, result: tuple | None, **fields: Any) -> dict:
    return {
        "category": category,
        "id": obj.get("id"),
        "name": obj.get("name") or "",
        "highlight": highlight(result[2], result[1]) if result else "",
        "score": score,
        **fields,
    }


def search_units(store, query: str, limit_to_position: bool = False) -> list[dict]:
    """searchUnits: by name or short name, the name's match highlighted; each with its
    symbol now, its parent's, and whether it is on the map."""
    state = store.state
    units = list(state.unit_map.values())
    hits = fuzzy_go(query, [(unit, [unit.get("name"), unit.get("shortName")]) for unit in units])
    if limit_to_position:
        hits = [hit for hit in hits if (hit[1].get("_state") or {}).get("location")]
    found = []
    for score, unit, results in hits[:HITS_PER_KIND]:
        parent = state.unit_map.get(unit.get("_pid") or "")
        found.append(
            _hit(
                "Units",
                unit,
                score,
                results[0],
                sidc=store.unit_sidc(unit),
                symbol_options=store.combined_symbol_options(unit["id"]),
                located=bool((unit.get("_state") or {}).get("location")),
                parent={
                    "id": parent["id"],
                    "name": parent.get("name") or "",
                    "sidc": store.unit_sidc(parent),
                    "symbol_options": store.combined_symbol_options(parent["id"]),
                }
                if parent
                else None,
            )
        )
    return found


def _item_type(item: dict) -> str:
    """itemsInfo's type: a geometry feature's kind, any other item's own kind."""
    if item.get("kind", "geometry") != "geometry":
        return item["kind"]
    return (item.get("geometryMeta") or {}).get("geometryKind") or (item.get("geometry") or {}).get("type") or "Polygon"


def search_features(state, query: str) -> list[dict]:
    """searchLayerFeatures: the feature layers and their items by name."""
    infos = []
    for layer_id in state.layer_stack:
        layer = state.layer_stack_map.get(layer_id) or {}
        if layer.get("kind") != "overlay":
            continue
        infos.append({"id": layer_id, "name": layer.get("name") or "", "type": "layer"})
        for item_id in layer.get("items") or []:
            item = state.layer_item_map.get(item_id)
            if item is not None:
                infos.append(
                    {"id": item_id, "name": item.get("name") or "", "type": _item_type(item), "layer": layer_id}
                )
    hits = fuzzy_go(query, [(info, [info["name"]]) for info in infos])
    return [
        _hit("Features", info, score, results[0], type=info["type"], layer=info.get("layer"))
        for score, info, results in hits[:HITS_PER_KIND]
    ]


def search_map_layers(state, query: str) -> list[dict]:
    """searchImageLayers: the map (reference) layers by name."""
    layers = [
        layer
        for layer_id in state.layer_stack
        if (layer := state.layer_stack_map.get(layer_id)) and layer.get("kind") == "reference"
    ]
    hits = fuzzy_go(query, [(layer, [layer.get("name")]) for layer in layers])
    return [
        _hit("Map layers", layer, score, results[0], type=(layer.get("source") or {}).get("type"))
        for score, layer, results in hits[:HITS_PER_KIND]
    ]


def search_events(state, query: str) -> list[dict]:
    """searchEvents: the scenario's events by title."""
    events = [state.event_map[event_id] for event_id in state.events if event_id in state.event_map]
    hits = fuzzy_go(query, [(event, [event.get("title")]) for event in events])
    return [
        _hit("Events", {**event, "name": event.get("title") or ""}, score, results[0], startTime=event.get("startTime"))
        for score, event, results in hits[:HITS_PER_KIND]
    ]


def search_actions(query: str, unavailable: set[str] = frozenset()) -> list[dict]:
    """searchActions: the palette's actions by label, ``unavailable`` ones left out;
    every one, in order, for no query."""
    actions = [entry for entry in ACTIONS if entry[0] not in unavailable]
    if not query.strip():
        return [
            {
                "category": "Actions",
                "id": index,
                "name": label,
                "highlight": "",
                "score": 0,
                "action": action,
                "icon": icon,
            }
            for index, (action, label, icon) in enumerate(actions)
        ]
    hits = fuzzy_go(query, [(entry, [entry[1]]) for entry in actions])
    return [
        {
            "category": "Actions",
            "id": index,
            "name": label,
            "highlight": highlight(results[0][2], results[0][1]),
            "score": score,
            "action": action,
            "icon": icon,
        }
        for index, (score, (action, label, icon), results) in enumerate(hits)
    ]


def search(store, query: str, unavailable: set[str] = frozenset()) -> list[tuple[str, list[dict]]]:
    """The palette's groups for ``query``: each kind's hits, the kinds ordered by their
    best hit (combineHits), those with none left out."""
    state = store.state
    groups = [
        search_units(store, query),
        search_features(state, query),
        search_events(state, query),
        search_map_layers(state, query),
        search_actions(query, unavailable) if query.strip() else [],
    ]
    groups = [hits for hits in groups if hits]
    groups.sort(key=lambda hits: -hits[0]["score"])
    return [(hits[0]["category"], hits) for hits in groups]
