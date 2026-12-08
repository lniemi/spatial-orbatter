"""ODIN's DRAGON export (https://odin.tradoc.army.mil/DATEWORLD, Excel, DRAGON format) read as
ORBAT Mapper's odinDragon.ts reads it: the UNIT INFO sheet's units in their hierarchy, and a
leaf unit's template sheet, when asked, as its subunits with their equipment and personnel
counted. Units come out as scenario file units (``subUnits`` nested); the letter SIDCs of
the export are converted by the function given, since that needs convert-symbology."""

from __future__ import annotations

from collections.abc import Callable

from plugin.scenario import sheets
from plugin.scenario.exports import _js_string
from plugin.scenario.imports import _new_unit, _side_identity
from plugin.scenario.sidc import set_sid
from plugin.scenario.store import CATALOGS

UNIT_INFO = "UNIT INFO"


def _name(row: dict) -> str:
    """`${row.NAME}` || "No name": a missing name reads as "undefined", as in the web app."""
    return (
        _js_string(row["NAME"])
        if "NAME" in row and row["NAME"] is not None
        else ("null" if "NAME" in row else "undefined")
    )


def _unit(row: dict, number_sidc: Callable[[str], str], unit_id) -> dict:
    return {"id": unit_id, "name": _name(row) or "No name", "sidc": number_sidc(_js_string(row.get("2525C") or ""))}


def is_odin_dragon(workbook: sheets.Workbook) -> bool:
    """detectSpreadsheetDialect: an export whose first sheet is UNIT INFO."""
    return workbook.sheet_names[:1] == [UNIT_INFO]


def unit_rows(workbook: sheets.Workbook) -> list[dict]:
    return sheets.sheet_to_json(workbook.sheets[UNIT_INFO])


def _counts(rows: list[dict]) -> list[dict]:
    counts: dict[str, int] = {}
    for row in rows:
        name = _js_string(row.get("NAME"))
        counts[name] = counts.get(name, 0) + 1
    return [{"name": name, "count": count} for name, count in counts.items()]


def _template_unit(row: dict, rows: list[dict], number_sidc, equipment: bool, personnel: bool) -> dict:
    """convertUnitTemplateRowToUnit: a template's unit with the equipment below it (and the
    equipment towed by that) and the crews and passengers of both, counted by name."""
    unit = _unit(row, number_sidc, row.get("UID"))
    parents: set = set()
    if equipment or personnel:
        direct = [r for r in rows if r.get("TYPE GROUP") == "EQUIPMENT" and r.get("PARENT UID") == row.get("UID")]
        parents = {r.get("UID") for r in direct} | {row.get("UID")}
        carried = [r for r in rows if r.get("TYPE GROUP") == "EQUIPMENT" and r.get("PARENT UID") in parents]
        parents = {r.get("UID") for r in carried} | {row.get("UID")}
        if equipment:
            unit["equipment"] = _counts(carried)
    if personnel:
        unit["personnel"] = _counts(
            [r for r in rows if r.get("TYPE GROUP") == "PERSONNEL" and r.get("PARENT UID") in parents]
        )
    return unit


def parse_template(
    workbook: sheets.Workbook, name: str, number_sidc, equipment: bool = True, personnel: bool = True
) -> dict | None:
    """parseOdinDragonTemplate: the template sheet's top unit with its subunits."""
    sheet = workbook.sheets.get(name)
    if sheet is None:
        return None
    rows = sheets.sheet_to_json(sheet)
    uids = {row.get("UID") for row in rows}
    tops = [row for row in rows if row.get("TYPE") == "U" and row.get("PARENT UID") not in uids]
    if not tops:
        return None
    top = _template_unit(tops[0], rows, number_sidc, equipment, personnel)
    by_uid = {row.get("UID"): row for row in rows}

    def nest(unit: dict, path: set) -> None:
        children = [row for row in rows if row.get("TYPE") == "U" and row.get("PARENT UID") == unit["id"]]
        unit["subUnits"] = [
            _template_unit(by_uid[row.get("UID")], rows, number_sidc, equipment, personnel) for row in children
        ]
        for child in unit["subUnits"]:
            if child["id"] not in path:
                nest(child, path | {child["id"]})

    nest(top, {top["id"]})
    return top


def parse(
    workbook: sheets.Workbook,
    number_sidc: Callable[[str], str],
    expand_templates: bool = True,
    equipment: bool = True,
    personnel: bool = True,
) -> list[dict]:
    """parseOdinDragon: the UNIT INFO units whose parent is not in the sheet, each with
    the units under it; a unit with none takes its template's subunits when expanded."""
    if not is_odin_dragon(workbook):
        raise ValueError("Invalid spreadsheet format")
    rows = unit_rows(workbook)
    by_uid = {row.get("UID"): row for row in rows}
    templates: dict[str, dict] = {}

    def unit_for(row: dict) -> dict:
        return _unit(row, number_sidc, _js_string(row.get("UID")))

    def nest(units: list[dict], path: frozenset) -> None:
        for unit in units:
            uid = next((row.get("UID") for row in rows if _js_string(row.get("UID")) == unit["id"]), None)
            unit["subUnits"] = [
                unit_for(by_uid[row.get("UID")])
                for row in rows
                if row.get("PARENT UID") == uid and row.get("UID") not in path
            ]
            if unit["subUnits"]:
                nest(unit["subUnits"], path | {uid})
                continue
            row = by_uid.get(uid)
            template_name = (
                _js_string(row.get("TEMPLATE NAME")) if row and row.get("TEMPLATE NAME") is not None else None
            )
            if expand_templates and template_name in workbook.sheets:
                template = templates.get(template_name) or parse_template(
                    workbook, template_name, number_sidc, equipment, personnel
                )
                if template:
                    templates[template_name] = template
                    unit["subUnits"] = template["subUnits"]

    tops = [unit_for(row) for row in rows if row.get("PARENT UID") not in by_uid]
    nest(tops, frozenset())
    return tops


def import_units(store, roots: list[dict], parent_id: str) -> list[str]:
    """ImportOdinStep's onLoad: each root with its subunits under ``parent_id`` with new ids
    and the parent side's identity, equipment and personnel found in the scenario's
    catalogues by name or added to them. The new units' ids; one undo step."""
    identity = _side_identity(store, parent_id)
    state = store.state
    added: list[str] = []

    def catalog_id(catalog: str, name: str) -> str:
        entries = getattr(state, CATALOGS[catalog][0])
        found = next((entry_id for entry_id, entry in entries.items() if entry.get("name") == name), None)
        return found or store.add_catalog_entry(catalog, {"name": name})

    def add(unit: dict, under: str, path: set) -> None:
        if id(unit) in path:
            return
        fields = {
            kind: [{"id": catalog_id(kind, entry["name"]), "count": entry["count"]} for entry in unit[kind]]
            for kind in ("equipment", "personnel")
            if unit.get(kind)
        }
        new = _new_unit(unit["name"], set_sid(unit["sidc"], identity), **fields)
        unit_id = store.add_unit(new, under)
        added.append(unit_id)
        for child in unit.get("subUnits") or []:
            add(child, unit_id, path | {id(unit)})

    with store.transaction("Import units"):
        for root in roots:
            add(root, parent_id, set())
    return added


def template_names(workbook: sheets.Workbook) -> dict[str, str]:
    """Each UNIT INFO unit's template name, by the unit's id as parse writes it."""
    return {_js_string(row.get("UID")): _js_string(row.get("TEMPLATE NAME") or "") for row in unit_rows(workbook)}
