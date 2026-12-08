"""The spreadsheet import's rules as ORBAT Mapper's ImportGenericStep applies them
(composables/import): which column holds what, guessed with fuzzysort 2.0.4; each row as a
unit with its symbol and position; the hierarchy a parent id column gives; and rows
matched to the scenario's units for an update. Pure Python.

Where the web app would throw on a number in the icon or echelon column, the number is
read as its text instead.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

from plugin.scenario import coordinates, text_to_orbat
from plugin.scenario.codec import new_id
from plugin.scenario.exports import _js_string
from plugin.scenario.imports import _new_unit, _side_identity
from plugin.scenario.sheets import js_trim
from plugin.scenario.sidc import set_sid

#: commonFields: value, label, aliases, help text.
FIELDS = (
    ("name", "Name", ("unit name", "label", "title"), "The display name for the unit (required)"),
    ("shortName", "Short name", ("abbr", "abbreviation", "short"), "Abbreviated unit name for compact displays"),
    ("icon", "Icon", ("icon", "symbol code", "function", "role", "name"), "Unit icon/function"),
    ("echelon", "Echelon", ("echelon", "level", "size", "rank", "name"), "Command level"),
    (
        "parentId",
        "Parent ID",
        ("parent", "parent unit", "superior", "reports to", "p_id"),
        "ID of the parent unit in the hierarchy",
    ),
    ("description", "Description", ("remarks", "notes", "comments"), "Additional information about the unit"),
    ("externalUrl", "External URL", ("url", "link", "external link"), "Link to external documentation or resources"),
)
ID_ALIASES = ("id", "unit id", "identifier", "uid", "entityid")
LATITUDE_ALIASES = ("latitude", "lat", "y", "northing")
LONGITUDE_ALIASES = ("longitude", "lon", "long", "lng", "x", "easting")
COMBINED_ALIASES = (
    "coordinates",
    "coordinate",
    "coords",
    "position",
    "location",
    "mgrs",
    "grid",
    "grid reference",
    "utm",
)
#: UPDATABLE_FIELDS: what an update may change.
UPDATABLE_FIELDS = ("name", "shortName", "sidc", "description", "externalUrl", "location")
#: A guess scoring at or below this is no guess.
_THRESHOLD = -1000


# -- fuzzysort 2.0.4's go() ----------------------------------------------------------------


def _utf16(text: str) -> list[int]:
    data = text.encode("utf-16-le")
    return [int.from_bytes(data[i : i + 2], "little") for i in range(0, len(data), 2)]


class _Lower:
    """prepareLowerInfo: the text in lower case as UTF-16 codes, and a bit for each kind
    of character in it."""

    def __init__(self, text: str) -> None:
        self.lower = text.lower()
        self.codes = _utf16(self.lower)
        self.bitflags = 0
        self.contains_space = False
        for code in self.codes:
            if code == 32:
                self.contains_space = True
                continue
            bit = code - 97 if 97 <= code <= 122 else 26 if 48 <= code <= 57 else 30 if code <= 127 else 31
            self.bitflags |= 1 << bit


class _Search(_Lower):
    def __init__(self, text: str) -> None:
        text = js_trim(text)
        super().__init__(text)
        self.parts = []
        if self.contains_space:
            for part in dict.fromkeys(text.split()):
                if part:
                    lowered = _Lower(part)
                    lowered.contains_space = False
                    self.parts.append(lowered)


class _Target(_Lower):
    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.target = text
        self._next: list[int] | None = None

    @property
    def next_beginnings(self) -> list[int]:
        """prepareNextBeginningIndexes: for each position, where the next word starts."""
        if self._next is None:
            codes = _utf16(self.target)
            beginnings = []
            was_upper = was_alphanumeric = False
            for index, code in enumerate(codes):
                upper = 65 <= code <= 90
                alphanumeric = upper or 97 <= code <= 122 or 48 <= code <= 57
                if (upper and not was_upper) or not was_alphanumeric or not alphanumeric:
                    beginnings.append(index)
                was_upper, was_alphanumeric = upper, alphanumeric
            result = []
            last_index = 0
            last = beginnings[0] if beginnings else None
            for index in range(len(codes)):
                if last is not None and last > index:
                    result.append(last)
                else:
                    last_index += 1
                    last = beginnings[last_index] if last_index < len(beginnings) else None
                    result.append(len(codes) if last is None else last)
            self._next = result
        return self._next


def _algorithm(search: _Lower, target: _Target, allow_spaces: bool = False) -> tuple[float, list[int]] | None:
    """algorithm: the score of the search in the target and the positions it matched."""
    if not allow_spaces and search.contains_space:
        return _algorithm_spaces(search, target)
    search_codes, target_codes = search.codes, target.codes
    search_length, target_length = len(search_codes), len(target_codes)
    simple: list[int] = []
    search_index = target_index = 0
    wanted = search_codes[0] if search_codes else None
    while True:
        if target_index < target_length and wanted == target_codes[target_index]:
            simple.append(target_index)
            search_index += 1
            if search_index == search_length:
                break
            wanted = search_codes[search_index]
        target_index += 1
        if target_index >= target_length:
            return None
    nexts = target.next_beginnings
    target_index = 0 if simple[0] == 0 else nexts[simple[0] - 1]
    search_index = 0
    strict: list[int] = []
    success = False
    backtracks = 0
    if target_index != target_length:
        while True:
            if target_index >= target_length:
                if search_index <= 0:
                    break
                backtracks += 1
                if backtracks > 200:
                    break
                search_index -= 1
                target_index = nexts[strict.pop()]
            elif search_codes[search_index] == target_codes[target_index]:
                strict.append(target_index)
                search_index += 1
                if search_index == search_length:
                    success = True
                    break
                target_index += 1
            else:
                target_index = nexts[target_index]
    substring = target.lower.find(search.lower, simple[0])
    if substring != -1 and not success:
        simple = [substring + i for i in range(len(simple))]
    substring_beginning = substring > 0 and nexts[substring - 1] == substring
    best = strict if success else simple
    score = 0.0
    groups = 0
    for i in range(1, search_length):
        if best[i] - best[i - 1] != 1:
            score -= best[i]
            groups += 1
    unmatched = best[search_length - 1] - best[0] - (search_length - 1)
    score -= (12 + unmatched) * groups
    if best[0] != 0:
        score -= best[0] * best[0] * 0.2
    if not success:
        score *= 1000
    else:
        beginnings = 1
        index = nexts[0] if nexts else target_length
        while index < target_length:
            beginnings += 1
            index = nexts[index]
        if beginnings > 24:
            score *= (beginnings - 24) * 10
    if substring != -1:
        score /= 1 + search_length * search_length
    if substring_beginning:
        score /= 1 + search_length * search_length
    score -= target_length - search_length
    return score, list(best)


def _algorithm_spaces(search: _Search, target: _Target) -> tuple[float, list[int]] | None:
    """algorithmSpaces: each word on its own, docked for coming out of order, unless the
    whole search scores better as it is."""
    seen: dict[int, None] = {}
    score = 0.0
    last_first = 0
    for part in search.parts:
        result = _algorithm(part, target)
        if result is None:
            return None
        score += result[0]
        if result[1][0] < last_first:
            score -= last_first - result[1][0]
        last_first = result[1][0]
        seen.update(dict.fromkeys(result[1]))
    whole = _algorithm(search, target, allow_spaces=True)
    if whole is not None and whole[0] > score:
        return whole
    return score, list(seen)


def fuzzy_best(search: str, targets: list[str]) -> tuple[str, float] | None:
    """fuzzysort.go(search, targets)[0]: the best-scoring target, ties broken as its
    priority queue breaks them."""
    if not search:
        return None
    prepared = _Search(search)
    heap: list[tuple[float, str]] = []

    def add(item: tuple[float, str]) -> None:
        heap.append(item)
        index = len(heap) - 1
        parent = (index - 1) >> 1
        while index > 0 and item[0] < heap[parent][0]:
            heap[index] = heap[parent]
            index = parent
            parent = (index - 1) >> 1
        heap[index] = item

    def poll() -> tuple[float, str]:
        top = heap[0]
        last = heap.pop()
        if heap:
            heap[0] = last
            size = len(heap)
            index, child = 0, 1
            moved = heap[0]
            while child < size:
                sibling = child + 1
                index = child
                if sibling < size and heap[sibling][0] < heap[child][0]:
                    index = sibling
                heap[(index - 1) >> 1] = heap[index]
                child = 1 + (index << 1)
            parent = (index - 1) >> 1
            while index > 0 and moved[0] < heap[parent][0]:
                heap[index] = heap[parent]
                index = parent
                parent = (index - 1) >> 1
            heap[index] = moved
        return top

    for text in targets:
        if not text:
            continue
        target = _Target(text)
        if prepared.bitflags & target.bitflags != prepared.bitflags:
            continue
        result = _algorithm(prepared, target)
        if result is not None:
            add((result[0], text))
    if not heap:
        return None
    best = None
    while heap:
        best = poll()
    return best[1], best[0]


def _guess(terms, headers: list[str]) -> str | None:
    best_score, best_match = -math.inf, ""
    for term in terms:
        found = fuzzy_best(term, headers)
        if found is not None and found[1] > best_score:
            best_match, best_score = found
    return best_match if best_score > _THRESHOLD else None


# -- useColumnMapping ----------------------------------------------------------------------


def coordinate_samples(rows: list[dict], column: str) -> list[str]:
    """Up to five texts from the first 20 rows, what the format is guessed from."""
    values = [row.get(column) for row in rows[:20]]
    return [value for value in values if isinstance(value, str) and js_trim(value)][:5]


def guess_mapping(headers: list[str], rows: list[dict]) -> dict:
    """useColumnMapping's guesses: a column for each field, the id column (which parents
    are matched by too), and where positions are."""
    mapping: dict[str, Any] = {"fields": {}}
    mapping["idField"] = _guess(ID_ALIASES, headers)
    mapping["parentMatchField"] = mapping["idField"]
    for value, label, aliases, _help in FIELDS:
        mapping["fields"][value] = _guess((value, label, *aliases), headers)
    latitude = _guess(LATITUDE_ALIASES, headers)
    longitude = _guess(LONGITUDE_ALIASES, headers)
    combined = _guess(COMBINED_ALIASES, headers)
    mapping.update(
        coordinateMode="none",
        combinedCoordinateFormat="LatLon",
        latitudeField=None,
        longitudeField=None,
        positionField=None,
    )
    if latitude and longitude and latitude != longitude:
        mapping.update(coordinateMode="separate", latitudeField=latitude, longitudeField=longitude)
    elif combined:
        detected = coordinates.detect_coordinate_format(coordinate_samples(rows, combined))
        if not detected:
            detected = "MGRS" if "mgrs" in combined.lower() or "grid" in combined.lower() else "LatLon"
        mapping.update(coordinateMode="combined", positionField=combined, combinedCoordinateFormat=detected)
    return mapping


# -- useMappedData -------------------------------------------------------------------------


def _truthy(value: Any) -> bool:
    if isinstance(value, float) and math.isnan(value):
        return False
    return bool(value) or (isinstance(value, (dict, list)) and value is not None)


def _set_char_at(text: str, index: int, char: str) -> str:
    return text if index > len(text) - 1 else text[:index] + char + text[index + 1 :]


def _is_sidc(text: str) -> bool:
    import re

    return bool(
        re.fullmatch(r"[0-9]{10}(?:[0-9]{5})?(?:[0-9]{5})?", text) or re.fullmatch(r"[A-Z\-]{15}(?:[0-9]{15})?", text)
    )


def parent_identity(parent_sidc: str | None, side_identity: str | None = None) -> str:
    """The standard identity new symbols take: the parent unit's, its side's for a custom
    symbol, friend without a parent."""
    if not parent_sidc:
        return "3"
    return (side_identity or "3") if parent_sidc.startswith("custom") else parent_sidc[3]


def map_rows(
    rows: list[dict],
    mapping: dict,
    id_mode: str = "autogenerate",
    identity: str = "3",
    symbol_options: dict | None = None,
    generated: dict | None = None,
    generate_id: Callable[[], str] = new_id,
) -> list[dict]:
    """useMappedData's mappedData: each row as a unit with its mapped fields as the sheet
    has them, a SIDC from the icon and echelon columns and a position. ``generated``
    keeps the ids made up for rows across calls."""
    generated = {} if generated is None else generated
    fields = mapping["fields"]
    result = []
    for index, row in enumerate(rows):
        unit: dict[str, Any] = {}
        id_field = mapping.get("idField")
        if id_mode == "mapped" and id_field and id_field in row:
            unit["id"] = row[id_field]
        elif id_mode == "autogenerate":
            if index not in generated:
                generated[index] = generate_id()
            unit["id"] = generated[index]
        for value, _label, _aliases, _help in FIELDS:
            header = fields.get(value)
            if header and header in row:
                unit[value] = row[header]
        icon_header, echelon_header = fields.get("icon"), fields.get("echelon")
        icon = row.get(icon_header) if icon_header else None
        echelon = row.get(echelon_header) if echelon_header else None
        if _truthy(icon) or _truthy(echelon):
            icon_text = _js_string(icon) if _truthy(icon) else ""
            echelon_code = text_to_orbat.echelon_code_from_name(_js_string(echelon)) if _truthy(echelon) else "00"
            if icon_text and _is_sidc(icon_text):
                if len(icon_text) >= 15:
                    unit["sidc"] = _set_char_at(icon_text, 3, identity)
                else:
                    unit["sidc"] = f"100{identity}1000{echelon_code}{icon_text}"
            else:
                icon_code = text_to_orbat.icon_code_from_name(icon_text) if icon_text else "0000000000"
                unit["sidc"] = f"100{identity}1000{echelon_code}{icon_code}"
        position = None
        mode = mapping.get("coordinateMode")
        if mode == "separate" and mapping.get("latitudeField") and mapping.get("longitudeField"):
            position = coordinates.parse_lat_lon_pair(
                row.get(mapping["latitudeField"]), row.get(mapping["longitudeField"])
            )
        elif mode == "combined" and mapping.get("positionField"):
            value = row.get(mapping["positionField"])
            if _truthy(value) and isinstance(value, str):
                position = coordinates.parse_coordinate_string(value, mapping.get("combinedCoordinateFormat"))
        if position:
            unit["_position"] = position
        if symbol_options is not None:
            unit["symbolOptions"] = symbol_options
        result.append(unit)
    return result


def _text(value: Any) -> str:
    """String(value ?? "")."""
    return "" if value is None else _js_string(value)


def hierarchy(rows: list[dict], units: list[dict], parent_header: str | None, match_header: str | None) -> list[dict]:
    """useMappedData's hierarchyData: units under the unit whose ``match_header`` value is
    their ``parent_header`` value, the rest at the top. A repeated match value makes the
    last of its rows the one found."""
    if not parent_header or not match_header or not units or not rows:
        return []
    by_value: dict[str, dict] = {}
    for index, row in enumerate(rows):
        value = _text(row.get(match_header))
        if value and index < len(units):
            by_value[value] = {**units[index], "subUnits": []}
    roots = []
    for row in rows:
        unit = by_value.get(_text(row.get(match_header)))
        if unit is None:
            continue
        parent_value = _text(row.get(parent_header))
        parent = by_value.get(parent_value) if parent_value else None
        if parent is not None and parent is not unit:
            parent["subUnits"].append(unit)
        else:
            roots.append(unit)
    return roots


# -- useUpdateMatching ---------------------------------------------------------------------


def match_updates(
    rows: list[dict],
    units: list[dict],
    match_mode: str,
    match_field: str | None,
    update_fields: list[str],
    scenario_units: list[dict],
    format_position: Callable[[Any], str],
) -> list[dict]:
    """useUpdateMatching's matchResults: each row's unit in the scenario, by id or by
    name regardless of case, and what an update would change on it."""
    if not match_field or not rows:
        return []
    by_id = {unit["id"]: unit for unit in scenario_units}
    by_name: dict[str, dict] = {}
    for unit in scenario_units:
        by_name.setdefault(js_trim(str(unit.get("name") or "").lower()), unit)
    results = []
    for index, row in enumerate(rows):
        value = js_trim(_text(row.get(match_field)))
        existing = None
        if value:
            existing = by_id.get(value) if match_mode == "id" else by_name.get(value.lower())
        mapped = units[index] if index < len(units) else {}
        changes: dict[str, dict] = {}
        if existing is not None:
            for field in update_fields:
                if field == "location":
                    new_position = mapped.get("_position")
                    old_position = (existing.get("_state") or {}).get("location")
                    if new_position and not (old_position and list(old_position[:2]) == list(new_position[:2])):
                        changes[field] = {"old": format_position(old_position), "new": format_position(new_position)}
                    continue
                new_value = mapped.get(field)
                old_sidc = existing.get("sidc")
                if field == "sidc" and isinstance(new_value, str) and len(new_value) == 20 and new_value.isascii():
                    # A new SIDC without an echelon keeps the unit's.
                    if (
                        isinstance(old_sidc, str)
                        and len(old_sidc) == 20
                        and new_value.isdigit()
                        and old_sidc.isdigit()
                        and new_value[8:10] == "00"
                        and old_sidc[8:10] != "00"
                    ):
                        new_value = new_value[:8] + old_sidc[8:10] + new_value[10:]
                if new_value is not None:
                    old_value = existing.get(field)
                    if old_value != new_value or type(old_value) is not type(new_value):
                        changes[field] = {"old": old_value, "new": new_value}
        results.append(
            {
                "rowIndex": index,
                "row": row,
                "existing": existing,
                "matchValue": value,
                "matched": existing is not None,
                "changes": changes,
                "mappedData": {
                    key: mapped[key]
                    for key in (
                        "id",
                        "name",
                        "shortName",
                        "sidc",
                        "description",
                        "externalUrl",
                        "_position",
                        "symbolOptions",
                    )
                    if key in mapped
                },
            }
        )
    return results


# -- importing -----------------------------------------------------------------------------


def import_units(store, roots: list[dict], parent_id: str, t: int | None) -> list[str]:
    """onAddImport: each root with a name and a symbol, with its subtree, under
    ``parent_id`` with new ids and the parent side's identity; a unit with a position has
    it from ``t`` on (none when ``t`` is None). The new units' ids; one undo step."""
    identity = _side_identity(store, parent_id)
    added: list[str] = []

    def add(item: dict, under: str, path: set) -> None:
        # A parent id column can loop; a unit met again on its own path is not repeated.
        if id(item) in path:
            return
        unit = _new_unit(_text(item.get("name") or ""), set_sid(_text(item.get("sidc") or ""), identity))
        for key in ("shortName", "description", "externalUrl"):
            if _truthy(item.get(key)):
                unit[key] = _js_string(item[key])
        if item.get("_position") and t is not None:
            unit["state"] = [{"id": new_id(), "t": t, "location": list(item["_position"])}]
        unit_id = store.add_unit(unit, under)
        added.append(unit_id)
        for child in item.get("subUnits") or []:
            add(child, unit_id, path | {id(item)})

    with store.transaction("Import units"):
        for root in roots:
            if _text(root.get("name") or "") and _text(root.get("sidc") or ""):
                add(root, parent_id, set())
    return added


def apply_updates(store, results: list[dict], update_fields: list[str], t: int) -> int:
    """onUpdateImport: the changes of each matched row, a mapped position added to the
    unit's history at ``t``; how many units took field changes. One undo step."""
    updated = 0
    with store.transaction("Update units"):
        for result in results:
            existing = result["existing"]
            if existing is None or not result["changes"]:
                continue
            data = {
                field: result["changes"][field]["new"]
                for field in update_fields
                if field != "location" and field in result["changes"]
            }
            position = result["mappedData"].get("_position")
            if position and "location" in update_fields:
                store.add_unit_state_entry(existing["id"], {"t": t, "location": list(position)})
            if data and store.update_unit(existing["id"], data):
                updated += 1
    return updated
