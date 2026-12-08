"""ORBAT Mapper scenario files and the store's normalized state.

Ports of orbat-mapper's upgrader (src/scenariostore/upgrade.ts), ``prepareScenario``
(newScenarioStore.ts), the unit codec (scenarioCodec.ts) and the writer (io.ts
``toObject`` through ``stringifyReplacer``), as of 1.35.0 for the file format (3.7.0). The normalized state has
ORBAT Mapper's shape: flat maps keyed by id, catalog references by id, timestamps in
epoch milliseconds and ``_``-prefixed runtime fields. Files refer to catalogs by name
and carry ISO 8601 timestamps in the scenario's time zone.

Dict key order follows ORBAT Mapper's object spreads, so a file written here lists its
keys in the order ORBAT Mapper would write them. Two deliberate differences: units,
sides and groups without an id get one before anything refers to them, and a state
entry that clears the unit status keeps its ``"status": null`` instead of losing it.
"""

from __future__ import annotations

import copy
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from plugin.scenario.sidc import SYMBOL_FILL_COLORS
from plugin.timeline.projection import format_time, parse_time

#: 3.5.0 turned Classic Arrow control points tip-first; 3.6.0 and 3.7.0 only signal
#: content an older reader would mishandle (hidden range rings, point symbols).
SCENARIO_FILE_VERSION = "3.7.0"
#: The layer that says where the range rings draw among the others (scenarioStackLayers).
RANGE_RINGS_LAYER_ID = "rangeRings"
SYMBOLOGY_STANDARDS = ("2525d", "2525e", "app6d")
DEFAULT_BASEMAP_ID = "osm"

#: Runtime-only keys, dropped when writing (internalModels.ts INTERNAL_NAMES). Reading
#: drops them too: ORBAT Mapper's partial exports carry stale copies.
INTERNAL_NAMES = frozenset(
    {
        "_state",
        "_pid",
        "_isOpen",
        "_isNew",
        "_zIndex",
        "_hidden",
        "_gid",
        "_sid",
        "_type",
        "_status",
        "_isTemporary",
        "_counter",
        "_ikey",
        "_lkey",
        "_basePid",
        "_baseSubUnits",
    }
)

#: Keys written as ISO 8601 at any depth (TIMESTAMP_NAMES). ``viaStartTime`` is not
#: one of them and stays an epoch-millisecond number in files.
TIMESTAMP_NAMES = frozenset({"t", "visibleFromT", "visibleUntilT", "startTime"})

RESOURCE_KINDS = ("equipment", "personnel", "supplies")

_ID_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"

#: A value JavaScript would leave undefined: the key is not written at all.
_OMIT = object()


def new_id() -> str:
    """Ten characters from ORBAT Mapper's nanoid alphabet (src/utils/ids.ts)."""
    return "".join(secrets.choice(_ID_ALPHABET) for _ in range(10))


def now_iso() -> str:
    """``new Date().toISOString()``: UTC with milliseconds and a ``Z``."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def now_ms() -> int:
    return int(datetime.now(timezone.utc).timestamp() * 1000)


@dataclass
class ScenarioState:
    """ORBAT Mapper's ``ScenarioState`` (newScenarioStore.ts), in snake_case."""

    id: str
    meta: dict
    info: dict
    sides: list = field(default_factory=list)
    side_map: dict = field(default_factory=dict)
    side_group_map: dict = field(default_factory=dict)
    unit_map: dict = field(default_factory=dict)
    events: list = field(default_factory=list)
    event_map: dict = field(default_factory=dict)
    layer_stack: list = field(default_factory=list)
    layer_stack_map: dict = field(default_factory=dict)
    layer_item_map: dict = field(default_factory=dict)
    equipment_map: dict = field(default_factory=dict)
    personnel_map: dict = field(default_factory=dict)
    supply_category_map: dict = field(default_factory=dict)
    supply_class_map: dict = field(default_factory=dict)
    supply_uom_map: dict = field(default_factory=dict)
    unit_status_map: dict = field(default_factory=dict)
    range_ring_group_map: dict = field(default_factory=dict)
    symbol_fill_color_map: dict = field(default_factory=dict)
    custom_symbol_map: dict = field(default_factory=dict)
    #: ``hidden`` hides every range ring, ``ungroupedHidden`` those in no group.
    range_ring_visibility: dict = field(default_factory=dict)
    map_settings: dict = field(default_factory=lambda: {"baseMapId": DEFAULT_BASEMAP_ID})
    bounding_box: Any = None
    current_time: int = 0
    # Timed-hierarchy projection cache (hierarchy.ts); not part of the scenario.
    hierarchy_change_timestamps: list = field(default_factory=list)
    #: Per unit, the span of time over which its projected state holds (projection).
    unit_state_windows: dict = field(default_factory=dict)
    #: Per unit moving between two places, the leg it is on (projection.unit_on_leg).
    unit_legs: dict = field(default_factory=dict)
    #: Every time at which some unit's state changes, in order, and the unit of each:
    #: a move of the clock projects the units of the times it crossed and no others.
    #: None until a move of the clock builds it, and again after any edit to a unit.
    unit_time_index: Any = None
    #: The units whose projected state the last move of the clock changed, or None when
    #: it may have been any of them (an edit, or the first move after one).
    time_changed_units: Any = None
    #: The ids of those among them that the move put under another side or group.
    time_rehomed_units: Any = ()
    #: Every timed move in the tree, in the order they apply (projection); None until
    #: the tree is next projected.
    hierarchy_moves: Any = None
    #: Every time at which a layer or a layer item shows, goes or changes, in order; None
    #: until layers are projected.
    layer_time_marks: Any = None
    #: Counts the projections of the layers: unchanged, what they show is unchanged.
    layers_projection: int = 0
    #: The units whose timelines move them in the tree, as last scanned.
    hierarchy_unit_ids: set = field(default_factory=set)
    hierarchy_bucket: int = -1
    hierarchy_dirty: bool = True


def empty_scenario(time_zone: str | None = None, symbology_standard: str = "app6d") -> dict:
    """A new scenario file as ``createEmptyScenario`` (io.ts) builds it."""
    noon = datetime.now().astimezone().replace(hour=12, minute=0, second=0, microsecond=0)
    scenario: dict[str, Any] = {
        "id": new_id(),
        "type": "ORBAT-mapper",
        "version": SCENARIO_FILE_VERSION,
        "meta": {"createdDate": now_iso(), "lastModifiedDate": now_iso()},
        "name": "New scenario",
        "description": "Empty scenario description",
        "startTime": int(noon.timestamp() * 1000),
    }
    if time_zone:
        scenario["timeZone"] = time_zone
    scenario.update(
        {
            "symbologyStandard": symbology_standard,
            "sides": [],
            "events": [],
            "layerStack": [{"id": new_id(), "kind": "overlay", "name": "Features", "items": []}],
            "settings": {
                "rangeRingGroups": [],
                "statuses": [],
                "map": {"baseMapId": DEFAULT_BASEMAP_ID},
                "supplyClasses": [{"name": f"Class {n}"} for n in ("I", "II", "III", "IV", "V")],
                "supplyUoMs": [
                    {"name": "Kilogram", "code": "KG", "type": "weight"},
                    {"name": "Liter", "code": "LI", "type": "volume"},
                    {"name": "Each", "code": "EA", "type": "quantity"},
                    {"name": "Meter", "code": "MR", "type": "distance"},
                    {"name": "Gallon", "code": "GL", "type": "volume"},
                ],
                "symbolFillColors": [],
            },
        }
    )
    return scenario


# ---------------------------------------------------------------------------
# Upgrading old files (upgrade.ts)
# ---------------------------------------------------------------------------

_MAP_LAYER_TYPES = ("ImageLayer", "TileJSONLayer", "XYZLayer", "KMLLayer")
_LAYER_ITEM_KINDS = ("geometry", "annotation", "tacticalGraphic", "pointSymbol", "measurement")
_GEOMETRY_TYPES = (
    "Point",
    "LineString",
    "Polygon",
    "MultiPoint",
    "MultiLineString",
    "MultiPolygon",
    "GeometryCollection",
)

#: Legacy feature properties that are style or metadata, never user data.
_RESERVED_LEGACY_PROPERTY_KEYS = frozenset(
    {
        "visibleFromT",
        "visibleUntilT",
        "type",
        "name",
        "description",
        "externalUrl",
        "locked",
        "isHidden",
        "radius",
        "_zIndex",
        "fill-opacity",
        "fill",
        "showLabel",
        "stroke-opacity",
        "stroke",
        "marker-color",
        "marker-size",
        "marker-symbol",
        "stroke-width",
        "stroke-style",
        "title",
        "text-placement",
        "text-align",
        "text-offset-x",
        "text-offset-y",
        "text-size",
        "limitVisibility",
        "minZoom",
        "maxZoom",
        "textMinZoom",
        "textMaxZoom",
        "arrow-start",
        "arrow-end",
    }
)


def _version_tuple(version: Any) -> tuple[int, ...]:
    parts = []
    for part in str(version or "0").split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        parts.append(int(digits or 0))
    return tuple(parts)


def is_newer_version(version: Any) -> bool:
    """Whether a file was written by a newer ORBAT Mapper than this port follows."""
    return _version_tuple(version) > _version_tuple(SCENARIO_FILE_VERSION)


def _normalize_geometry_state(entry: dict) -> dict:
    if entry.get("patch"):
        return entry
    rest = {k: v for k, v in entry.items() if k != "geometry"}
    rest["patch"] = {"geometry": entry["geometry"]} if "geometry" in entry else {}
    return rest


def _canonical_geometry_states(states: Any) -> list | None:
    if states is None:
        return None
    return [_normalize_geometry_state(entry) for entry in states]


def _canonical_overlay_layer(layer: dict) -> dict:
    if not isinstance(layer.get("items"), list):
        rest = {k: v for k, v in layer.items() if k != "features"}
        items = []
        for feature in layer.get("features") or []:
            item = {k: v for k, v in feature.items() if k != "state"}
            item["id"] = str(feature.get("id"))
            item["kind"] = "geometry"
            if feature.get("state") is not None:
                item["state"] = _canonical_geometry_states(feature["state"])
            items.append(item)
        return {**rest, "id": str(rest.get("id")), "kind": "overlay", "items": items}

    rest = {k: v for k, v in layer.items() if k != "items"}
    items = []
    for item in layer["items"]:
        kind = item.get("kind")
        if kind == "geometry":
            canonical = {k: v for k, v in item.items() if k not in ("kind", "state")}
            canonical["id"] = str(item.get("id"))
            canonical["kind"] = "geometry"
            if item.get("state") is not None:
                canonical["state"] = _canonical_geometry_states(item["state"])
            items.append(canonical)
        elif kind in _LAYER_ITEM_KINDS:
            items.append({**item, "id": str(item.get("id"))})
        # An item of unknown kind has no shape anything can reason about; ORBAT
        # Mapper drops it with a console warning.
    return {**rest, "id": str(rest.get("id")), "kind": "overlay", "items": items}


def _canonical_reference_layer(layer: dict) -> dict:
    reference: dict[str, Any] = {"id": str(layer.get("id")), "kind": "reference"}
    for key in (
        "name",
        "description",
        "attributions",
        "externalUrl",
        "visibleFromT",
        "visibleUntilT",
        "isHidden",
        "opacity",
    ):
        if key in layer:
            reference[key] = layer[key]
    reference["source"] = {**layer, "id": str(layer.get("id"))}
    return reference


def _canonical_layer_stack(scenario: dict) -> list:
    stack = scenario.get("layerStack")
    if isinstance(stack, list):
        canonical = []
        for layer in stack:
            kind = layer.get("kind") if isinstance(layer, dict) else None
            if kind in ("reference", "data", "rangeRings"):
                canonical.append({**layer, "id": str(layer.get("id"))})
            elif kind == "overlay":
                canonical.append(_canonical_overlay_layer(layer))
            elif isinstance(layer, dict) and layer.get("type") in _MAP_LAYER_TYPES:
                canonical.append(_canonical_reference_layer(layer))
            elif isinstance(layer, dict):
                canonical.append(_canonical_overlay_layer(layer))
        return canonical
    return [_canonical_reference_layer(layer) for layer in scenario.get("mapLayers") or []] + [
        _canonical_overlay_layer(layer) for layer in scenario.get("layers") or []
    ]


def _upgrade_legacy_feature_properties(layer_stack: list) -> None:
    """Before 0.30.0 a feature kept style and metadata in its GeoJSON properties."""
    for layer in layer_stack:
        if layer.get("kind") != "overlay":
            continue
        for item in layer["items"]:
            if item.get("kind") != "geometry":
                continue
            properties = dict(item.get("properties") or {})
            take = properties.pop
            item["meta"] = {
                "type": take("type", None),
                "visibleFromT": take("visibleFromT", None),
                "visibleUntilT": take("visibleUntilT", None),
                "name": take("name", None),
                "description": take("description", None),
                "externalUrl": take("externalUrl", None),
                "radius": take("radius", None),
                "_zIndex": take("_zIndex", None),
                "isHidden": False,
            }
            item["style"] = {
                "fill": take("fill", None),
                "fill-opacity": take("fill-opacity", None),
                "stroke-opacity": take("stroke-opacity", None),
                "stroke-style": "solid",
                "showLabel": take("showLabel", None),
                "stroke": take("stroke", None),
                "marker-color": take("marker-color", None),
                "marker-size": take("marker-size", None),
                "marker-symbol": take("marker-symbol", None),
                "stroke-width": take("stroke-width", None),
                "text-placement": take("text-placement", None),
                "text-align": take("text-align", None),
                "text-offset-x": take("text-offset-x", None),
                "text-offset-y": take("text-offset-y", None),
                "title": take("title", None),
                "limitVisibility": take("limitVisibility", None),
                "minZoom": take("minZoom", None),
                "maxZoom": take("maxZoom", None),
                "textMinZoom": take("textMinZoom", None),
                "textMaxZoom": take("textMaxZoom", None),
                "arrow-start": "none",
                "arrow-end": "none",
            }
            # JavaScript leaves the missing ones undefined, which JSON never writes.
            item["meta"] = {k: v for k, v in item["meta"].items() if v is not None}
            item["style"] = {k: v for k, v in item["style"].items() if v is not None}
            item["properties"] = properties


def _geometry_item_to_shared_base(item: dict) -> dict:
    """Since 3.2.0 every geometry item carries its metadata at the top level."""
    legacy = item.get("meta") or {}
    geometry_meta_in = item.get("geometryMeta") or {}
    legacy_kind = geometry_meta_in.get("geometryKind", legacy.get("type"))
    geometry_type = (item.get("geometry") or {}).get("type")
    if legacy_kind == "Circle":
        kind = "Circle"
    else:
        kind = geometry_type if geometry_type in _GEOMETRY_TYPES else "Point"
    geometry_meta: dict[str, Any] = {"geometryKind": kind}
    if geometry_meta_in.get("radius") is not None:
        geometry_meta["radius"] = geometry_meta_in["radius"]
    elif legacy.get("radius") is not None:
        geometry_meta["radius"] = legacy["radius"]

    user_data = {k: v for k, v in (item.get("properties") or {}).items() if k not in _RESERVED_LEGACY_PROPERTY_KEYS}
    user_data.update(item.get("userData") or {})
    user_data = {k: v for k, v in user_data.items() if k not in _RESERVED_LEGACY_PROPERTY_KEYS}

    def first(key: str) -> Any:
        return item[key] if item.get(key) is not None else legacy.get(key)

    upgraded: dict[str, Any] = {
        "id": str(item.get("id")),
        "kind": "geometry",
        "geometry": item.get("geometry"),
        "geometryMeta": geometry_meta,
        "style": item.get("style") or {},
        "state": _canonical_geometry_states(item.get("state")),
        "name": first("name"),
        "description": first("description"),
        "externalUrl": first("externalUrl"),
        "locked": first("locked"),
        "isHidden": first("isHidden"),
        "visibleFromT": first("visibleFromT"),
        "visibleUntilT": first("visibleUntilT"),
        "media": item.get("media"),
        "userData": user_data or None,
    }
    return {k: v for k, v in upgraded.items() if v is not None}


def _upgrade(scenario: dict) -> dict:
    """``upgradeScenarioIfNecessary``: canonicalize the layer stack, then the gates."""
    scenario["layerStack"] = _canonical_layer_stack(scenario)
    version = _version_tuple(scenario.get("version"))
    if version < (0, 30, 0):
        _upgrade_legacy_feature_properties(scenario["layerStack"])
    if version < (3, 2, 0):
        for layer in scenario["layerStack"]:
            if layer.get("kind") == "overlay":
                layer["items"] = [
                    _geometry_item_to_shared_base(item) if item.get("kind") == "geometry" else item
                    for item in layer["items"]
                ]
    if version < (3, 5, 0):
        for layer in scenario["layerStack"]:
            if layer.get("kind") == "overlay":
                layer["items"] = [
                    _classic_arrow_tip_first(item)
                    if item.get("kind") == "tacticalGraphic" and item.get("graphicKind") == "classic-arrow"
                    else item
                    for item in layer["items"]
                ]
    # On every load, not only old ones: a file can name a standard nothing here draws.
    # An old name becomes today's; an unknown one goes, and the default applies.
    standard = scenario.get("symbologyStandard")
    if standard is not None and standard not in SYMBOLOGY_STANDARDS:
        legacy = {"2525": "2525d", "app6": "app6d"}.get(standard) if isinstance(standard, str) else None
        if legacy:
            scenario["symbologyStandard"] = legacy
        else:
            del scenario["symbologyStandard"]
    return scenario


def _classic_arrow_tip_first(item: dict) -> dict:
    """``upgradeClassicArrow``: since 3.5.0 (control-measures 0.32) a Classic Arrow's
    control points run from its tip, in its timed states too."""
    turned = {**item, "controlPoints": list(reversed(item.get("controlPoints") or []))}
    if item.get("state"):
        turned["state"] = [
            {**entry, "patch": {**entry["patch"], "controlPoints": list(reversed(entry["patch"]["controlPoints"]))}}
            if (entry.get("patch") or {}).get("controlPoints")
            else entry
            for entry in item["state"]
        ]
    return turned


# ---------------------------------------------------------------------------
# Reading (prepareScenario)
# ---------------------------------------------------------------------------


def _without_internal(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _without_internal(v) for k, v in value.items() if k not in INTERNAL_NAMES}
    if isinstance(value, list):
        return [_without_internal(v) for v in value]
    return value


def _backfill_ids(scenario: dict) -> None:
    def units(unit_list: Any) -> None:
        for unit in unit_list or []:
            if not unit.get("id"):
                unit["id"] = new_id()
            units(unit.get("subUnits"))

    for side in scenario.get("sides") or []:
        if not side.get("id"):
            side["id"] = new_id()
        for group in side.get("groups") or []:
            if not group.get("id"):
                group["id"] = new_id()
            units(group.get("subUnits"))
        units(side.get("subUnits"))


def _map_visibility(obj: dict) -> dict:
    mapped = dict(obj)
    for key in ("visibleFromT", "visibleUntilT"):
        if obj.get(key) is not None:
            mapped[key] = parse_time(obj[key])
    return mapped


def state_from_scenario(source: dict) -> ScenarioState:
    """Normalize a parsed scenario file into the store's state (``prepareScenario``).

    Catalog ids are minted afresh on every load, as ORBAT Mapper does; files refer
    to catalog entries by name. A name a unit uses that no catalog lists becomes a
    new catalog entry.
    """
    scenario = _upgrade(_without_internal(copy.deepcopy(source)))
    _backfill_ids(scenario)
    settings = scenario.get("settings") or {}
    state = ScenarioState(
        id=scenario["id"] if scenario.get("id") is not None else new_id(),
        meta={},
        info={},
        map_settings=settings["map"] if settings.get("map") is not None else {"baseMapId": DEFAULT_BASEMAP_ID},
        bounding_box=settings.get("boundingBox"),
        range_ring_visibility=dict(settings.get("rangeRingVisibility") or {}),
    )
    equipment_ids: dict[str, str] = {}
    personnel_ids: dict[str, str] = {}
    supply_ids: dict[str, str] = {}
    ring_group_ids: dict[str, str] = {}
    status_ids: dict[str, str] = {}
    class_ids: dict[str, str] = {}
    uom_ids: dict[str, str] = {}
    known_fill_colors = {color["code"] for color in SYMBOL_FILL_COLORS}

    for event in scenario.get("events") or []:
        start = parse_time(event.get("startTime"))
        n_event = {
            **event,
            "startTime": start if start is not None else now_ms(),
            "id": event["id"] if event.get("id") is not None else new_id(),
            "_type": "scenario",
        }
        state.event_map[n_event["id"]] = n_event

    def add_entry(catalog: dict, ids_by_name: dict, entry: dict) -> str:
        entry_id = new_id()
        ids_by_name[entry["name"]] = entry_id
        catalog[entry_id] = {**entry, "id": entry_id}
        return entry_id

    for status in settings.get("statuses") or []:
        add_entry(state.unit_status_map, status_ids, status)
    for supply_class in settings.get("supplyClasses") or []:
        add_entry(state.supply_class_map, class_ids, supply_class)
    for uom in settings.get("supplyUoMs") or []:
        add_entry(state.supply_uom_map, uom_ids, uom)
    for symbol in settings.get("customSymbols") or []:
        state.custom_symbol_map[symbol["id"]] = symbol
    for color in settings.get("symbolFillColors") or []:
        color_id = new_id()
        state.symbol_fill_color_map[color_id] = {**color, "id": color_id}
        known_fill_colors.add(color.get("code"))

    if scenario.get("startTime") is not None:
        scenario["startTime"] = parse_time(scenario["startTime"])

    def add_supply_category(category: dict) -> str:
        category_id = new_id()
        normalized = {**category, "id": category_id}
        if normalized.get("supplyClass"):
            name = normalized["supplyClass"]
            normalized["supplyClass"] = class_ids.get(name) or add_entry(
                state.supply_class_map, class_ids, {"name": name}
            )
        if normalized.get("uom"):
            name = normalized["uom"]
            normalized["uom"] = uom_ids.get(name) or add_entry(state.supply_uom_map, uom_ids, {"name": name})
        supply_ids[category["name"]] = category_id
        state.supply_category_map[category_id] = {**normalized, "id": category_id}
        return category_id

    def check_fill_color(item: dict) -> None:
        fill_color = (item.get("symbolOptions") or {}).get("fillColor")
        if fill_color and fill_color not in known_fill_colors:
            color_id = new_id()
            state.symbol_fill_color_map[color_id] = {
                "id": color_id,
                "text": f"Custom color ({fill_color})",
                "code": fill_color,
            }
            known_fill_colors.add(fill_color)

    def status_id(name: str) -> str:
        return status_ids.get(name) or add_entry(state.unit_status_map, status_ids, {"name": name})

    def resources_to_internal(entries: Any, resolve) -> list:
        return [
            {"id": resolve(entry["name"]), **{k: v for k, v in entry.items() if k != "name"}} for entry in entries or []
        ]

    def toe_group_to_internal(group: dict) -> dict:
        maps = {"equipment": equipment_ids, "personnel": personnel_ids, "supplies": supply_ids}
        return {
            kind: [
                {"id": maps[kind].get(e["name"], e["name"]), **{k: v for k, v in e.items() if k != "name"}}
                for e in group[kind]
            ]
            for kind in RESOURCE_KINDS
            if group.get(kind) is not None
        }

    def prepare_unit(source_unit: dict, parent_id: str, group_id: str | None, side_id: str) -> None:
        unit = copy.deepcopy(source_unit)
        check_fill_color(unit)
        unit["_pid"] = parent_id
        unit["_gid"] = group_id
        unit["_sid"] = side_id

        supplies_in = unit.get("supplies") or []
        equipment = resources_to_internal(
            unit.get("equipment"),
            lambda name: equipment_ids.get(name) or add_entry(state.equipment_map, equipment_ids, {"name": name}),
        )
        personnel = resources_to_internal(
            unit.get("personnel"),
            lambda name: personnel_ids.get(name) or add_entry(state.personnel_map, personnel_ids, {"name": name}),
        )
        # An unknown supply name mints a category from the unit's own entry, count and
        # all, exactly as ORBAT Mapper does.
        supplies = resources_to_internal(
            supplies_in,
            lambda name: supply_ids.get(name) or add_supply_category(next(s for s in supplies_in if s["name"] == name)),
        )

        range_rings = []
        for ring in unit.get("rangeRings") or []:
            if ring.get("group"):
                # A grouped ring takes its style from the group; its own is dropped.
                rest = {k: v for k, v in ring.items() if k not in ("group", "style")}
                group_name = ring["group"]
                ring_group = ring_group_ids.get(group_name) or add_entry(
                    state.range_ring_group_map, ring_group_ids, {"name": group_name}
                )
                range_rings.append({**rest, "group": ring_group})
            else:
                range_rings.append(ring)

        if unit.get("status"):
            unit["status"] = status_id(unit["status"])

        entries = []
        for entry in unit.get("state") or []:
            t = parse_time(entry.get("t"))
            if t is None:
                continue
            converted = dict(entry)
            converted["t"] = t
            if entry.get("viaStartTime") is not None:
                converted["viaStartTime"] = parse_time(entry["viaStartTime"])
            converted["id"] = entry.get("id") or new_id()
            if converted.get("status"):
                converted["status"] = status_id(converted["status"])
            entries.append(converted)
        # A file may list states in any order; the projection reads them in time order.
        # Stable, so states at one time keep the file's order (sortStatesByTime).
        entries.sort(key=lambda converted: converted["t"])
        unit["state"] = entries
        unit["_state"] = None

        internal_entries = []
        for entry in entries:
            check_fill_color(entry)
            internal = {k: v for k, v in entry.items() if k not in ("update", "diff")}
            if entry.get("update"):
                internal["update"] = toe_group_to_internal(entry["update"])
            if entry.get("diff"):
                internal["diff"] = toe_group_to_internal(entry["diff"])
            internal_entries.append(internal)

        child_ids = [child["id"] for child in source_unit.get("subUnits") or []]
        state.unit_map[source_unit["id"]] = {
            **unit,
            "subUnits": child_ids,
            "_baseSubUnits": list(child_ids),
            "equipment": equipment,
            "personnel": personnel,
            "supplies": supplies,
            "rangeRings": range_rings,
            "state": internal_entries,
            "_basePid": parent_id,
        }
        for child in source_unit.get("subUnits") or []:
            prepare_unit(child, source_unit["id"], group_id, side_id)

    for equipment_entry in scenario.get("equipment") or []:
        add_entry(state.equipment_map, equipment_ids, equipment_entry)
    for personnel_entry in scenario.get("personnel") or []:
        add_entry(state.personnel_map, personnel_ids, personnel_entry)
    for category in scenario.get("supplyCategories") or []:
        add_supply_category(category)
    for ring_group in settings.get("rangeRingGroups") or []:
        add_entry(state.range_ring_group_map, ring_group_ids, ring_group)

    for side in scenario.get("sides") or []:
        side_unit_ids = [unit["id"] for unit in side.get("subUnits") or []]
        groups = side.get("groups") or []
        state.side_map[side["id"]] = {
            **side,
            "groups": [group["id"] for group in groups],
            "subUnits": side_unit_ids,
            "_baseSubUnits": list(side_unit_ids),
        }
        state.sides.append(side["id"])
        check_fill_color(side)
        for group in groups:
            group_unit_ids = [unit["id"] for unit in group.get("subUnits") or []]
            state.side_group_map[group["id"]] = {
                **group,
                "_pid": side["id"],
                "subUnits": group_unit_ids,
                "_baseSubUnits": list(group_unit_ids),
            }
            check_fill_color(group)
        for group in groups:
            for unit in group.get("subUnits") or []:
                prepare_unit(unit, group["id"], group["id"], side["id"])
        for unit in side.get("subUnits") or []:
            prepare_unit(unit, side["id"], None, side["id"])

    for key in ("name", "startTime", "timeZone", "description", "symbologyStandard"):
        if key in scenario:
            state.info[key] = scenario[key]

    has_range_rings_layer = False
    for layer in scenario["layerStack"]:
        kind = layer.get("kind")
        if kind == "rangeRings":
            # There is one at most; a second is dropped.
            if has_range_rings_layer:
                continue
            has_range_rings_layer = True
        state.layer_stack.append(layer["id"])
        if kind == "overlay":
            items = layer.get("items") or []
            rest = {k: v for k, v in layer.items() if k != "items"}
            state.layer_stack_map[layer["id"]] = {**_map_visibility(rest), "items": [item["id"] for item in items]}
            for item in items:
                mapped = _map_visibility(item)
                if mapped.get("state") is not None:
                    entries = []
                    for entry in mapped["state"]:
                        base = {**entry, "t": parse_time(entry.get("t")), "id": entry.get("id") or new_id()}
                        entries.append(_normalize_geometry_state(base) if mapped.get("kind") == "geometry" else base)
                    mapped["state"] = entries
                state.layer_item_map[item["id"]] = {**mapped, "_pid": layer["id"]}
        elif kind == "reference":
            source = layer.get("source") or {}
            state.layer_stack_map[layer["id"]] = {
                **_map_visibility(layer),
                "source": {**source, **_map_visibility(source)},
            }
        else:
            state.layer_stack_map[layer["id"]] = _map_visibility(layer)
    if not has_range_rings_layer:
        # The rings always have a place in the stack: at the bottom for a scenario that
        # never moved them, which is also how such a scenario is written.
        state.layer_stack.insert(0, RANGE_RINGS_LAYER_ID)
        state.layer_stack_map[RANGE_RINGS_LAYER_ID] = {
            "id": RANGE_RINGS_LAYER_ID,
            "kind": "rangeRings",
            "name": "Range rings",
        }

    state.events = sorted(state.event_map, key=lambda event_id: state.event_map[event_id]["startTime"])
    meta = scenario.get("meta") or {}
    state.meta = {
        "createdDate": meta["createdDate"] if meta.get("createdDate") is not None else now_iso(),
        "lastModifiedDate": meta["lastModifiedDate"] if meta.get("lastModifiedDate") is not None else now_iso(),
    }
    # A recipient's export shows the other side as snapshot groups read at the handoff
    # time; opening there draws the recipient's own units at the snapshots' time.
    opening_time = state.info.get("startTime") or 0
    for group in state.side_group_map.values():
        snapshot_time = parse_time(group.get("snapshotTime")) if group.get("snapshotTime") else None
        if snapshot_time is not None and snapshot_time > opening_time:
            opening_time = snapshot_time
    state.current_time = opening_time
    return state


# ---------------------------------------------------------------------------
# Writing (io.ts toObject + stringifyReplacer, scenarioCodec.ts unitToExternal)
# ---------------------------------------------------------------------------


def _entries_to_external(entries: Any, catalog: dict) -> list | None:
    if entries is None:
        return None
    return [
        {"name": catalog.get(entry["id"], {}).get("name", entry["id"]), **{k: v for k, v in entry.items() if k != "id"}}
        for entry in entries
    ]


def _toe_to_external(toe: dict, state: ScenarioState) -> dict:
    catalogs = {
        "equipment": state.equipment_map,
        "personnel": state.personnel_map,
        "supplies": state.supply_category_map,
    }
    return {
        kind: _entries_to_external(toe[kind], catalogs[kind]) for kind in RESOURCE_KINDS if toe.get(kind) is not None
    }


def _state_entry_to_external(entry: dict, state: ScenarioState) -> dict:
    # The values are the store's own, like the rest of what unit_to_external returns:
    # its callers pass the result through _finalize or without_omitted, which copy.
    external = {k: v for k, v in entry.items() if k not in ("update", "diff", "status")}
    if entry.get("diff"):
        external["diff"] = _toe_to_external(entry["diff"], state)
    if entry.get("update"):
        external["update"] = _toe_to_external(entry["update"], state)
    if entry.get("status"):
        external["status"] = state.unit_status_map.get(entry["status"], {}).get("name", _OMIT)
    elif "status" in entry and entry["status"] is None:
        external["status"] = None
    return external


def unit_to_external(state: ScenarioState, unit_id: str, include_sub_units: bool = True) -> dict:
    """One unit in file form, with its whole base subtree unless told otherwise."""
    unit = state.unit_map[unit_id]
    catalogs = {
        "equipment": state.equipment_map,
        "personnel": state.personnel_map,
        "supplies": state.supply_category_map,
    }
    resources = {kind: _entries_to_external(unit.get(kind), catalogs[kind]) or _OMIT for kind in RESOURCE_KINDS}
    range_rings = []
    for ring in unit.get("rangeRings") or []:
        rest = {k: v for k, v in ring.items() if k != "group"}
        if ring.get("group"):
            group = state.range_ring_group_map.get(ring["group"], {})
            range_rings.append({"group": group.get("name", ring["group"]), **rest})
        else:
            range_rings.append(rest)
    status = unit.get("status")
    rest = {k: v for k, v in unit.items() if k not in ("id", "state", "_basePid", "_baseSubUnits")}
    children = unit.get("_baseSubUnits", unit.get("subUnits") or [])
    return {
        "id": unit["id"],
        **rest,
        "status": state.unit_status_map.get(status, {}).get("name", _OMIT) if status else _OMIT,
        "subUnits": [unit_to_external(state, child) for child in children] if include_sub_units else [],
        **resources,
        "rangeRings": range_rings or _OMIT,
        "state": [_state_entry_to_external(entry, state) for entry in unit["state"]]
        if unit.get("state") is not None
        else _OMIT,
    }


def _side_to_external(state: ScenarioState, side_id: str) -> dict:
    side = state.side_map[side_id]
    children = side.get("_baseSubUnits", side.get("subUnits") or [])
    groups = []
    for group_id in side["groups"]:
        group = state.side_group_map[group_id]
        group_children = group.get("_baseSubUnits", group.get("subUnits") or [])
        groups.append(
            {
                **{k: v for k, v in group.items() if k != "_baseSubUnits"},
                "subUnits": [unit_to_external(state, unit_id) for unit_id in group_children],
            }
        )
    return {
        **{k: v for k, v in side.items() if k != "_baseSubUnits"},
        "groups": groups,
        "subUnits": [unit_to_external(state, unit_id) for unit_id in children] if children else _OMIT,
    }


def _layer_stack_to_external(state: ScenarioState) -> list:
    layers = []
    for layer_id in state.layer_stack:
        layer = state.layer_stack_map[layer_id]
        kind = layer.get("kind")
        if kind == "overlay":
            rest = {k: v for k, v in layer.items() if k != "items"}
            layers.append({**rest, "kind": "overlay", "items": [state.layer_item_map[i] for i in layer["items"]]})
        elif kind == "reference":
            # Layers made from a local file (a blob: URL) cannot be saved.
            if not (layer.get("source") or {}).get("_isTemporary"):
                layers.append({**layer, "source": dict(layer.get("source") or {})})
        elif kind == "data":
            layers.append(layer)
        elif kind == "rangeRings":
            # Left out at its default place, so a scenario that never moved it saves unchanged.
            if not (state.layer_stack[0] == layer_id and not layer.get("aboveControlMeasures")):
                layers.append(layer)
    return layers


def _without_id(entry: dict) -> dict:
    return {k: v for k, v in entry.items() if k != "id"}


def _range_ring_visibility(state: ScenarioState) -> Any:
    """Only the flags that are on, so a scenario that never hid its rings is unchanged."""
    flags = {key: True for key in ("hidden", "ungroupedHidden") if state.range_ring_visibility.get(key)}
    return flags or _OMIT


def scenario_from_state(state: ScenarioState) -> dict:
    """The scenario file for ``state``, ready for ``json.dumps``."""
    supply_categories = []
    for category in state.supply_category_map.values():
        entry = _without_id(category)
        supply_class, uom = category.get("supplyClass"), category.get("uom")
        entry["supplyClass"] = (
            state.supply_class_map.get(supply_class, {}).get("name", supply_class) if supply_class else _OMIT
        )
        entry["uom"] = state.supply_uom_map.get(uom, {}).get("name", uom) if uom else _OMIT
        supply_categories.append(entry)

    scenario = {
        "id": state.id,
        "type": "ORBAT-mapper",
        "version": SCENARIO_FILE_VERSION,
        "meta": {"createdDate": state.meta.get("createdDate", _OMIT), "lastModifiedDate": now_iso()},
        **state.info,
        "sides": [_side_to_external(state, side_id) for side_id in state.sides],
        "layerStack": _layer_stack_to_external(state),
        "events": [
            state.event_map[event_id]
            for event_id in state.events
            if state.event_map[event_id].get("_type") == "scenario"
        ],
        "equipment": [
            {"name": e["name"], "description": e.get("description", _OMIT), "sidc": e.get("sidc", _OMIT)}
            for e in state.equipment_map.values()
        ],
        "personnel": [
            {"name": p["name"], "description": p.get("description", _OMIT)} for p in state.personnel_map.values()
        ],
        "supplyCategories": supply_categories,
        "settings": {
            "rangeRingGroups": [_without_id(g) for g in state.range_ring_group_map.values()],
            "rangeRingVisibility": _range_ring_visibility(state),
            "statuses": [_without_id(s) for s in state.unit_status_map.values()],
            "supplyClasses": [_without_id(c) for c in state.supply_class_map.values()],
            "supplyUoMs": [_without_id(u) for u in state.supply_uom_map.values()],
            "map": state.map_settings,
            "symbolFillColors": [_without_id(c) for c in state.symbol_fill_color_map.values()],
            "customSymbols": list(state.custom_symbol_map.values()),
            "boundingBox": state.bounding_box if state.bounding_box is not None else _OMIT,
        },
    }
    return _finalize(scenario, state.info.get("timeZone") or "UTC")


def _finalize(value: Any, time_zone: str) -> Any:
    """``stringifyReplacer``: drop undefined and runtime keys, write timestamps as ISO.

    Returns fresh containers, so nothing written aliases the store's state.
    """
    # Called for containers only: a scenario of 5,000 units has two million values, and
    # a call for each number and string was most of a save.
    if isinstance(value, dict):
        finalized = {}
        for key, item in value.items():
            if item is _OMIT or key in INTERNAL_NAMES:
                continue
            if isinstance(item, (dict, list)):
                finalized[key] = _finalize(item, time_zone)
            elif key in TIMESTAMP_NAMES and isinstance(item, (int, float, str)) and not isinstance(item, bool):
                ms = parse_time(item)
                finalized[key] = format_time(ms, time_zone) if ms is not None else item
            else:
                finalized[key] = item
        return finalized
    if isinstance(value, list):
        return [_finalize(item, time_zone) if isinstance(item, (dict, list)) else item for item in value]
    return value


def without_omitted(value: Any) -> Any:
    """``value`` without the keys ``unit_to_external`` leaves out, for callers that send
    part of a scenario on their own rather than through ``scenario_from_state``."""
    if isinstance(value, dict):
        return {key: without_omitted(item) for key, item in value.items() if item is not _OMIT}
    if isinstance(value, list):
        return [without_omitted(item) for item in value]
    return value
