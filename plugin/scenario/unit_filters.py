"""ORBAT Mapper's Select tab behind the scenes (ScenarioFiltersTabPanel.vue): every unit
sorted into what it is at the current time (side, main icon, command level, unit status,
map visibility, standard identity, symbol status, headquarters, task force or dummy,
symbol modifiers), how many of each there are and how many of those are selected, and
the units a row adds, drops or narrows the selection to."""

from __future__ import annotations

from functools import lru_cache

from plugin.scenario import symbology
from plugin.scenario.sidc import CUSTOM_SYMBOL_PREFIX

VISIBILITY_INITIAL_LOCATION = "visibility-initial-location"
VISIBILITY_CURRENT_LOCATION = "visibility-current-location"
VISIBILITY_HAS_LOCATIONS = "visibility-has-locations"
VISIBILITY_NO_LOCATIONS = "visibility-no-locations"
VISIBILITY_VISIBLE = "visibility-visible"
VISIBILITY_HIDDEN = "visibility-hidden"
NO_UNIT_STATUS = "unit-status-none"
GENERIC_FILTER_SIDC = "10031000100000000000"
#: (key, label, the row's picture: a marker or an eye, plain or struck out).
VISIBILITY_ROWS = (
    (VISIBILITY_CURRENT_LOCATION, "Has location at current time", "marker"),
    (VISIBILITY_HAS_LOCATIONS, "Has locations", "markers"),
    (VISIBILITY_NO_LOCATIONS, "No locations at all", "marker-off"),
    (VISIBILITY_INITIAL_LOCATION, "Has initial location", "marker-star"),
    (VISIBILITY_VISIBLE, "Visible on map", "eye"),
    (VISIBILITY_HIDDEN, "Hidden on map", "eye-off"),
)
#: (tree, section label), in the web app's order.
SECTIONS = (
    ("side", "Side"),
    ("icon", "Main unit icon"),
    ("emt", "Command level"),
    ("unitStatus", "Unit status"),
    ("visibility", "Map visibility"),
    ("sid", "Standard identity"),
    ("status", "Symbol status"),
    ("hqtfd", "HQ / Task force / Dummy"),
    ("modifier", "Symbol modifiers"),
)


def full_unit_sidc(sidc: str) -> str:
    """getFullUnitSidc: the military SIDC inside a custom symbol's."""
    if sidc.startswith(CUSTOM_SYMBOL_PREFIX):
        return sidc[len(CUSTOM_SYMBOL_PREFIX) : len(CUSTOM_SYMBOL_PREFIX) + 20]
    return sidc


class Sidc:
    """The Sidc class's fields of a 20-digit code, settable and written back."""

    def __init__(self, sidc: str) -> None:
        self.code = (sidc or "").ljust(20, "0")[:20]

    def _get(self, start: int, length: int) -> str:
        return self.code[start : start + length]

    def _set(self, start: int, length: int, value: str) -> None:
        self.code = self.code[:start] + value.rjust(length, "0")[:length] + self.code[start + length :]

    standard_identity = property(lambda self: self._get(3, 1), lambda self, v: self._set(3, 1, v))
    symbol_set = property(lambda self: self._get(4, 2), lambda self, v: self._set(4, 2, v))
    status = property(lambda self: self._get(6, 1), lambda self, v: self._set(6, 1, v))
    hqtfd = property(lambda self: self._get(7, 1), lambda self, v: self._set(7, 1, v))
    emt = property(lambda self: self._get(8, 2), lambda self, v: self._set(8, 2, v))
    main_icon = property(lambda self: self._get(10, 6), lambda self, v: self._set(10, 6, v))
    entity = property(lambda self: self._get(10, 2), lambda self, v: self._set(10, 2, v))
    entity_type = property(lambda self: self._get(12, 2), lambda self, v: self._set(12, 2, v))
    entity_subtype = property(lambda self: self._get(14, 2), lambda self, v: self._set(14, 2, v))
    modifier_one = property(lambda self: self._get(16, 2), lambda self, v: self._set(16, 2, v))
    modifier_two = property(lambda self: self._get(18, 2), lambda self, v: self._set(18, 2, v))

    def __str__(self) -> str:
        return self.code


def current_sidc(unit: dict) -> str:
    """The symbol code at the current time, so a timed change (a unit damaged or
    destroyed) counts."""
    return full_unit_sidc((unit.get("_state") or {}).get("sidc") or unit.get("sidc") or "")


@lru_cache(maxsize=8192)
def _symbol_keys(code: str) -> tuple[dict[str, str | None], tuple[str, str, str, str, str, str]]:
    """What a symbol code alone decides: its keys, and for the trees the row symbols (the
    icon, the symbol set, the symbol set with the echelon) and the echelon and modifier
    codes. Remembered, since a scenario of thousands of units has a few dozen codes."""
    sidc = Sidc(code)
    has_modifier = sidc.modifier_one != "00" or sidc.modifier_two != "00"
    keys = {
        "sid": f"sid-{sidc.standard_identity}",
        "symbolSet": sidc.symbol_set,
        "entity": f"{sidc.symbol_set}-{sidc.entity}",
        "entityType": f"{sidc.symbol_set}-{sidc.entity}-{sidc.entity_type}",
        "emt": f"emt-{sidc.emt}",
        # Only a unit with a modifier belongs to its symbol set's row under the modifiers.
        "modSymbolSet": f"mod-{sidc.symbol_set}" if has_modifier else None,
        "mod1": f"mod1-{sidc.symbol_set}-{sidc.modifier_one}",
        "mod2": f"mod2-{sidc.symbol_set}-{sidc.modifier_two}",
        "status": f"status-{sidc.status}",
        "hqtfd": f"hqtfd-{sidc.hqtfd}",
    }
    original_emt, mod1, mod2 = sidc.emt, sidc.modifier_one, sidc.modifier_two
    # The parts as they are, for the trees' labels: taken apart from the keys again they
    # would break on a letter code, whose fields hold the "-" the keys are joined with.
    parts = (sidc.entity, sidc.entity_type, sidc.status, sidc.hqtfd, sidc.standard_identity)
    sidc.emt, sidc.hqtfd, sidc.standard_identity, sidc.entity_subtype = "00", "0", "3", "00"
    sidc.modifier_one = sidc.modifier_two = "00"
    icon = str(sidc)
    sidc.main_icon = "000000"
    symbol_set = str(sidc)
    sidc.emt = original_emt
    return keys, (icon, symbol_set, str(sidc), original_emt, mod1, mod2, *parts)


def unit_keys(unit: dict, state) -> dict[str, str | None]:
    """createKeys: the statistic each part of the unit's symbol, status and whereabouts
    counts towards; a key is None when the unit is not that."""
    current = unit.get("_state") or {}
    has_initial = bool(unit.get("location"))
    has_current = bool(current.get("location"))
    has_any = has_initial or any(entry.get("location") for entry in unit.get("state") or [])
    status_id = current.get("status") or unit.get("status")
    # The map draws it: placed now and not hidden by itself, its side or its group.
    shown = has_current and not (
        unit.get("isHidden")
        or (state.side_map.get(unit.get("_sid")) or {}).get("isHidden")
        or (unit.get("_gid") and (state.side_group_map.get(unit["_gid"]) or {}).get("isHidden"))
    )
    return {
        **_symbol_keys(current_sidc(unit))[0],
        "side": f"side-{unit.get('_sid')}",
        "sideGroup": f"side-{unit.get('_sid')}-{unit.get('_gid')}",
        "unitStatus": f"unit-status-{status_id}" if status_id in state.unit_status_map else NO_UNIT_STATUS,
        "initialLocation": VISIBILITY_INITIAL_LOCATION if has_initial else None,
        "currentLocation": VISIBILITY_CURRENT_LOCATION if has_current else None,
        "hasLocations": VISIBILITY_HAS_LOCATIONS if has_any else None,
        "noLocations": None if has_any else VISIBILITY_NO_LOCATIONS,
        "hidden": VISIBILITY_HIDDEN if unit.get("isHidden") else None,
        "visible": VISIBILITY_VISIBLE if shown else None,
    }


#: The keys a unit is counted under (updateUnitStats); the second lot only when set.
COUNTED = ("symbolSet", "entity", "entityType", "emt", "side", "sideGroup", "status", "unitStatus", "sid")
COUNTED_WHEN_SET = (
    "modSymbolSet",
    "initialLocation",
    "currentLocation",
    "hasLocations",
    "noLocations",
    "hidden",
    "visible",
)


def count_keys(keys: dict[str, str | None], stats: dict[str, int]) -> None:
    for name in COUNTED:
        stats[keys[name]] = stats.get(keys[name], 0) + 1
    for name in COUNTED_WHEN_SET:
        if keys[name]:
            stats[keys[name]] = stats.get(keys[name], 0) + 1
    if not keys["hqtfd"].endswith("0"):
        stats[keys["hqtfd"]] = stats.get(keys["hqtfd"], 0) + 1
    for name in ("mod1", "mod2"):
        if not keys[name].endswith("00"):
            stats[keys[name]] = stats.get(keys[name], 0) + 1


def _label(values: tuple, code: str) -> str:
    return next((text for each, text in values if each == code), code)


class Labels:
    """resolveIconLabel and resolveModifierLabel against a standard's tables."""

    def __init__(self, standard: str) -> None:
        self.sets = symbology.symbol_sets(standard if standard in symbology.STANDARDS else "2525d")

    def symbol_set(self, symbol_set: str) -> str:
        return _label(symbology.SYMBOL_SET_VALUES, symbol_set)

    def icon(self, symbol_set: str, entity: str, entity_type: str | None = None) -> str:
        icons = (self.sets.get(symbol_set) or {}).get("mainIcon") or []
        icon = next((each for each in icons if each["code"].startswith(entity + (entity_type or ""))), None)
        if icon is None:
            return entity_type or entity
        return (icon.get("entityType") if entity_type else None) or icon.get("entity") or entity

    def modifier(self, symbol_set: str, code: str, which: str) -> str:
        modifiers = (self.sets.get(symbol_set) or {}).get(which) or []
        return next((each["modifier"] for each in modifiers if each["code"] == code), code)


def _sorted(items: list[dict]) -> list[dict]:
    """sortBy(items, "label")."""
    return sorted(items, key=lambda item: item["label"])


class Categories:
    """The Select tab's view of a scenario at its current time, sorted once: every unit's
    keys, each key's count, and the trees. A tree is a list of ``{key, label, children}``
    with ``sidc`` (the shared parts of the units' symbols, as a friend), ``picture`` or
    ``color`` for what stands before the label, sorted by label except where the web app
    keeps another order."""

    def __init__(self, state, standard: str) -> None:
        self.state = state
        #: unit id -> the keys it is counted under.
        self.keys: dict[str, frozenset[str]] = {}
        self.stats: dict[str, int] = {}
        self.trees: dict[str, list[dict]] = {name: [] for name, _label_ in SECTIONS}
        labels = Labels(standard)
        stats = self.stats
        trees = self.trees
        by_key: dict[str, dict] = {}

        def add(tree: str, parent: dict | None, key: str, label: str, sidc: str) -> dict:
            item = {"key": key, "label": label, "sidc": sidc, "children": []}
            by_key[key] = item
            (parent["children"] if parent else trees[tree]).append(item)
            return item

        for unit in state.unit_map.values():
            keys = unit_keys(unit, state)
            count_keys(keys, stats)
            self.keys[unit["id"]] = frozenset(key for key in keys.values() if key)
            (
                sidc,
                sidc_symbol_set,
                sidc_emt,
                original_emt,
                mod1,
                mod2,
                entity,
                entity_type,
                status_code,
                hqtfd_code,
                sid_code,
            ) = _symbol_keys(current_sidc(unit))[1]
            symbol_set = keys["symbolSet"]
            if stats[keys["side"]] == 1:
                side = state.side_map.get(unit.get("_sid")) or {}
                add("side", None, keys["side"], side.get("name") or unit.get("_sid") or "", sidc)
            if stats[keys["sideGroup"]] == 1 and keys["side"] in by_key:
                side_item = by_key[keys["side"]]
                if unit.get("_gid"):
                    group = state.side_group_map.get(unit["_gid"]) or {}
                    add("side", side_item, keys["sideGroup"], group.get("name") or unit["_gid"], GENERIC_FILTER_SIDC)
                side_item["sidc"] = GENERIC_FILTER_SIDC
            if stats[keys["emt"]] == 1:
                add("emt", None, keys["emt"], _label(symbology.ECHELON_VALUES, original_emt), sidc_emt)
            if stats[symbol_set] == 1:
                add("icon", None, symbol_set, labels.symbol_set(symbol_set), sidc_symbol_set)
            if keys["modSymbolSet"] and stats[keys["modSymbolSet"]] == 1:
                add("modifier", None, keys["modSymbolSet"], labels.symbol_set(symbol_set), sidc_symbol_set)
            if stats[keys["entity"]] == 1 and symbol_set in by_key:
                add("icon", by_key[symbol_set], keys["entity"], labels.icon(symbol_set, entity), sidc)
                by_key[symbol_set]["children"] = _sorted(by_key[symbol_set]["children"])
            if stats[keys["entityType"]] == 1 and keys["entity"] in by_key:
                parent = by_key[keys["entity"]]
                add("icon", parent, keys["entityType"], labels.icon(symbol_set, entity, entity_type), sidc)
                parent["children"] = _sorted(parent["children"])
            for name, which, code in (("mod1", "modifierOne", mod1), ("mod2", "modifierTwo", mod2)):
                if stats.get(keys[name]) == 1 and keys["modSymbolSet"] in by_key:
                    parent = by_key[keys["modSymbolSet"]]
                    mod_sidc = Sidc(sidc_symbol_set)
                    setattr(mod_sidc, "modifier_one" if name == "mod1" else "modifier_two", code)
                    add("modifier", parent, keys[name], labels.modifier(symbol_set, code, which), str(mod_sidc))
                    parent["children"] = _sorted(parent["children"])
            if stats[keys["status"]] == 1:
                status = Sidc(GENERIC_FILTER_SIDC)
                status.status = status_code
                add("status", None, keys["status"], _label(symbology.STATUS_VALUES, status.status), str(status))
            if stats.get(keys["hqtfd"]) == 1:
                hqtfd = Sidc(GENERIC_FILTER_SIDC)
                hqtfd.hqtfd = hqtfd_code
                add("hqtfd", None, keys["hqtfd"], _label(symbology.HQTFD_VALUES, hqtfd.hqtfd), str(hqtfd))
            if stats[keys["sid"]] == 1:
                sid = Sidc("10031000000000000000")
                sid.standard_identity = sid_code
                label = _label(symbology.STANDARD_IDENTITY_VALUES, sid.standard_identity)
                add("sid", None, keys["sid"], label, str(sid))
        trees["visibility"] = [
            {"key": key, "label": label, "picture": picture, "children": []} for key, label, picture in VISIBILITY_ROWS
        ]
        for key, _label_, _picture in VISIBILITY_ROWS:
            stats.setdefault(key, 0)
        # Statuses in the settings' order, only those some unit has now.
        statuses = [
            {"key": f"unit-status-{status_id}", "label": status.get("name") or "", "color": status.get("color")}
            for status_id, status in state.unit_status_map.items()
        ]
        statuses.append({"key": NO_UNIT_STATUS, "label": "No status", "color": None})
        trees["unitStatus"] = [{**row, "children": []} for row in statuses if stats.get(row["key"])]
        for name in ("side", "emt", "icon", "status", "hqtfd", "sid"):
            trees[name] = _sorted(trees[name])
        trees["modifier"] = _sorted([item for item in trees["modifier"] if item["children"]])

    def useful(self, name: str) -> bool:
        """isUsefulSection: a click on one of its rows can pick something other than
        every unit."""
        tree = self.trees[name]
        if not any(self.stats.get(row["key"]) for row in tree):
            return False
        lone = len(tree) == 1 and not tree[0]["children"]
        return not (lone and self.stats.get(tree[0]["key"]) == len(self.keys))

    def counts(self, unit_ids) -> dict[str, int]:
        """Each key's count among ``unit_ids``: the selected units' share of a row."""
        stats: dict[str, int] = {}
        for unit_id in unit_ids:
            for key in self.keys.get(unit_id, ()):
                stats[key] = stats.get(key, 0) + 1
        return stats

    def addable(self, excluded: set[str]) -> dict[str, int]:
        """Per row, the units a click would add: those in no excluded category."""
        if not excluded:
            return self.stats
        return self.counts(unit_id for unit_id, keys in self.keys.items() if keys.isdisjoint(excluded))

    def to_add(self, key: str, excluded: set[str]) -> list[str]:
        """selectByKey: the units counted under ``key``, none of whose keys is excluded."""
        return [unit_id for unit_id, keys in self.keys.items() if key in keys and keys.isdisjoint(excluded)]

    def without(self, key: str, selected_ids: list[str]) -> list[str]:
        """clearByKey: the selection less the units counted under ``key``."""
        return [unit_id for unit_id in selected_ids if key not in self.keys.get(unit_id, ())]

    def narrowed(self, key: str, selected_ids: list[str]) -> list[str]:
        """narrowByKey: the selected units that are counted under ``key``."""
        return [unit_id for unit_id in selected_ids if key in self.keys.get(unit_id, ())]

    def inverted(self, selected_ids: list[str], excluded: set[str]) -> list[str]:
        """invertSelection: every unit not selected, less those in an excluded category."""
        picked = set(selected_ids)
        return [unit_id for unit_id, keys in self.keys.items() if unit_id not in picked and keys.isdisjoint(excluded)]
