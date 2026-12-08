"""Remote-control methods for the open scenario.

Every method goes through the editor's session and store, so a program driving the
plugin edits exactly as a user in the panels would: one undoable step per call, the map
and docks updating as it happens.
"""

from __future__ import annotations

import base64
import json
import os
import zipfile
from typing import Any

from plugin.editor import basemap, control_measure_library, reference_layers, symbols
from plugin.editor.control_measure_draw import narrow_defaults, new_item, next_name
from plugin.editor.control_measure_layers import ZOOM0_METRES_PER_PIXEL, ground_metres_per_pixel, kmz_label_png
from plugin.editor.feature_transforms import TRANSFORMATIONS, submit_transform
from plugin.editor.map_layers import map_zoom
from plugin.editor.track_layers import unit_speed_mps
from plugin.interop.orbat_scenario import ScenarioError
from plugin.remote.server import RemoteControlServer, RpcError
from plugin.scenario import (
    codec,
    control_measures,
    crypto,
    exports,
    gpx,
    imports,
    kml_export,
    milx,
    odin_dragon,
    scenario_import,
    sheets,
    spreadsheet,
)
from plugin.scenario.codec import RESOURCE_KINDS, unit_to_external, without_omitted
from plugin.scenario.store import CATALOGS
from plugin.scenario.track_assignment import is_assignable_track
from plugin.timeline.projection import parse_time


def register_scenario_methods(server: RemoteControlServer, editor) -> None:
    session = editor.session

    def store():
        if session.store is None:
            raise RpcError("no scenario is open; call scenario.new or scenario.open first")
        return session.store

    def unit(params: dict) -> dict:
        unit_id = params.get("id")
        found = store().state.unit_map.get(unit_id)
        if found is None:
            raise RpcError(f"no unit with id {unit_id!r}", code=-32602)
        return found

    def info(_params: dict) -> dict:
        state = store().state
        return {
            "id": state.id,
            "name": state.info.get("name"),
            "file": session.file_path,
            "dirty": session.is_dirty,
            "time": state.current_time,
            "timeText": session.format_time(state.current_time),
            "sides": len(state.sides),
            "units": len(state.unit_map),
            "events": len(state.events),
            "canUndo": store().can_undo,
            "canRedo": store().can_redo,
        }

    def decrypted(data: Any, params: dict) -> Any:
        """An encrypted scenario's content with ``password``; anything else as it is."""
        if not crypto.is_encrypted(data):
            return data
        if not params.get("password"):
            raise RpcError("the scenario is encrypted; give its 'password'", code=-32602)
        try:
            return crypto.decrypt_scenario(data, params["password"])
        except crypto.DecryptionError as error:
            raise RpcError("Decryption failed. Invalid password or corrupted file.", code=-32602) from error

    def open_scenario(params: dict) -> dict:
        """A scenario from ``scenario`` (the file's content) or ``path``; an encrypted one
        with ``password``, which opens without a file so it is never saved over in plain."""
        try:
            if "scenario" in params:
                session.open_scenario(
                    decrypted(params["scenario"], params), confidential=crypto.is_encrypted(params["scenario"])
                )
            elif "path" in params:
                try:
                    with open(params["path"], encoding="utf-8") as handle:
                        content = json.load(handle)
                except (OSError, ValueError):
                    content = None
                if crypto.is_encrypted(content):
                    session.open_scenario(decrypted(content, params), confidential=True)
                else:
                    session.open_file(params["path"])
            else:
                raise RpcError("give 'scenario' (the file content) or 'path'", code=-32602)
        except ScenarioError as error:
            raise RpcError(str(error)) from error
        editor.show()
        return info({})

    def new_scenario(_params: dict) -> dict:
        session.new_scenario()
        editor.show()
        return info({})

    def set_time(params: dict) -> dict:
        timestamp = parse_time(params.get("t"))
        if timestamp is None:
            raise RpcError("'t' must be epoch milliseconds or an ISO 8601 time", code=-32602)
        session.set_time(timestamp)
        return {"time": store().state.current_time, "timeText": session.format_time(timestamp)}

    def unit_summary(found: dict) -> dict[str, Any]:
        current = found.get("_state") or {}
        return {
            "id": found["id"],
            "name": found.get("name"),
            "shortName": found.get("shortName"),
            "sidc": store().unit_sidc(found),
            "side": found.get("_sid"),
            "group": found.get("_gid"),
            "parent": found.get("_pid"),
            "location": current.get("location"),
            "hidden": store().is_unit_hidden(found["id"]),
        }

    def list_units(params: dict) -> list:
        units = store().state.unit_map.values()
        if params.get("side"):
            units = [u for u in units if u.get("_sid") == params["side"]]
        return [unit_summary(u) for u in units]

    def get_unit(params: dict) -> dict:
        found = unit(params)
        external = without_omitted(unit_to_external(store().state, found["id"], include_sub_units=False))
        return {**external, "current": unit_summary(found)}

    def add_unit(params: dict) -> dict:
        parent_id = params.get("parentId")
        if store().entity(parent_id) is None:
            raise RpcError(f"no unit, group or side with id {parent_id!r}", code=-32602)
        data = params.get("unit") or {}
        with store().transaction("Add unit"):
            unit_id = store().create_subordinate_unit(parent_id, {"name": data.get("name"), "sidc": data.get("sidc")})
            extra = {k: v for k, v in data.items() if k not in ("name", "sidc")}
            if extra:
                store().update_unit(unit_id, extra)
            if params.get("location"):
                store().add_unit_position(unit_id, params["location"], parse_time(params.get("t")))
        return unit_summary(store().state.unit_map[unit_id])

    def update_unit(params: dict) -> dict:
        found = unit(params)
        if not store().update_unit(found["id"], params.get("data") or {}):
            raise RpcError("the unit, its group or its side is locked")
        return unit_summary(found)

    def set_units_hidden(params: dict) -> dict:
        """Hide the units ``ids`` on the map, or show them with ``hidden`` false; with
        ``branch`` each unit's subordinates too."""
        ids = [unit({"id": unit_id})["id"] for unit_id in params.get("ids") or []]
        if params.get("branch"):
            ids = [each for unit_id in ids for each in store().branch_unit_ids(unit_id)]
        store().set_units_hidden(ids, params.get("hidden", True) is not False)
        return {"ids": ids, "hidden": params.get("hidden", True) is not False}

    def move_unit(params: dict) -> dict:
        found = unit(params)
        store().add_unit_position(found["id"], params.get("location"), parse_time(params.get("t")))
        return unit_summary(found)

    def delete_unit(params: dict) -> dict:
        store().delete_unit(unit(params)["id"])
        return {"deleted": params["id"]}

    def state_entry(found: dict, params: dict) -> int:
        entries = found.get("state") or []
        index = params.get("index")
        if not isinstance(index, int) or not 0 <= index < len(entries):
            raise RpcError(f"'index' must be 0 to {len(entries) - 1}, the unit's timed states in order", code=-32602)
        return index

    def add_state(params: dict) -> dict:
        """The Unit state tab's changes: a timed state at ``t`` (the current time unless
        given) with whatever ``entry`` sets."""
        found = unit(params)
        entry = dict(params.get("entry") or {})
        entry["t"] = parse_time(entry.get("t")) if entry.get("t") is not None else store().state.current_time
        store().add_unit_state_entry(found["id"], entry, merge=bool(params.get("merge")))
        return unit_summary(found)

    def update_state(params: dict) -> dict:
        found = unit(params)
        store().update_unit_state_entry(found["id"], state_entry(found, params), dict(params.get("data") or {}))
        return unit_summary(found)

    def delete_state(params: dict) -> dict:
        found = unit(params)
        store().delete_unit_state_entry(found["id"], state_entry(found, params))
        return unit_summary(found)

    def set_departure(params: dict) -> dict:
        """When the unit leaves for the state at ``index``: it holds where it was until
        ``t`` and still arrives on time; ``t`` null clears the hold."""
        found = unit(params)
        index = state_entry(found, params)
        if store().leg_departure_window(found["id"], index) is None:
            raise RpcError("no leg ends at that state, so there is nothing to set off for", code=-32602)
        t = parse_time(params.get("t")) if params.get("t") is not None else None
        if not store().set_leg_departure_time(found["id"], index, t):
            raise RpcError("the unit cannot leave after it arrives")
        return unit_summary(found)

    def selection(_params: dict | None = None) -> dict:
        return {
            "unitIds": session.selected_unit_ids,
            "active": session.active_unit_id,
            "featureIds": session.selected_feature_ids,
            "activeFeature": session.active_feature_id,
            "eventId": session.active_event_id,
        }

    def set_selection(params: dict) -> dict:
        """Units, features with ``featureIds``, or one scenario event with ``eventId``;
        picking one kind drops the others, as in the panels."""
        if params.get("eventId"):
            if params["eventId"] not in store().state.event_map:
                raise RpcError(f"no scenario event {params['eventId']!r}", code=-32602)
            session.select_event(params["eventId"])
        elif params.get("featureIds") is not None:
            store()
            session.select_features(list(params["featureIds"]))
        else:
            session.select_units(list(params.get("unitIds") or []))
        return selection()

    def public(item: dict, skip: tuple = ()) -> dict:
        """A side, group, event or catalogue entry without the store's derived keys."""
        return {key: value for key, value in item.items() if not key.startswith("_") and key not in skip}

    def found(table: str, params: dict, noun: str) -> dict:
        item = getattr(store().state, table).get(params.get("id"))
        if item is None:
            raise RpcError(f"no {noun} with id {params.get('id')!r}", code=-32602)
        return item

    # -- sides and groups ----------------------------------------------------------

    def group_summary(group: dict) -> dict:
        return {**public(group, ("subUnits",)), "unitIds": list(group.get("_baseSubUnits") or [])}

    def side_summary(side: dict) -> dict:
        groups = store().state.side_group_map
        return {
            **public(side, ("subUnits", "groups")),
            "groups": [group_summary(groups[group_id]) for group_id in side["groups"] if group_id in groups],
        }

    def update_side(params: dict) -> dict:
        side = found("side_map", params, "side")
        store().update_side(side["id"], params.get("data") or {})
        return side_summary(side)

    def delete_side(params: dict) -> dict:
        store().delete_side(found("side_map", params, "side")["id"])
        return {"deleted": params["id"]}

    def add_group(params: dict) -> dict:
        group_id = store().add_side_group(params.get("sideId"), params.get("data") or {})
        if group_id is None:
            raise RpcError(f"no side with id {params.get('sideId')!r}", code=-32602)
        return {"id": group_id}

    def update_group(params: dict) -> dict:
        group = found("side_group_map", params, "group")
        store().update_side_group(group["id"], params.get("data") or {})
        return group_summary(group)

    def delete_group(params: dict) -> dict:
        store().delete_side_group(found("side_group_map", params, "group")["id"])
        return {"deleted": params["id"]}

    # -- scenario events -----------------------------------------------------------

    def event_summary(event: dict) -> dict:
        return {**public(event), "timeText": session.format_time(event["startTime"])}

    def list_events(_params: dict) -> list:
        state = store().state
        events = (state.event_map[event_id] for event_id in state.events)
        return [event_summary(event) for event in events if event.get("_type") == "scenario"]

    def add_event(params: dict) -> dict:
        event = params.get("event") or {}
        if not event.get("title"):
            raise RpcError("the event needs a 'title'", code=-32602)
        return {"id": store().add_scenario_event(event)}

    def update_event(params: dict) -> dict:
        event = found("event_map", params, "event")
        store().update_scenario_event(event["id"], params.get("data") or {})
        return event_summary(event)

    def delete_event(params: dict) -> dict:
        store().delete_scenario_event(found("event_map", params, "event")["id"])
        return {"deleted": params["id"]}

    # -- catalogues ----------------------------------------------------------------

    def catalog_name(params: dict) -> str:
        name = params.get("catalog")
        if name not in CATALOGS:
            raise RpcError(f"'catalog' must be one of {', '.join(CATALOGS)}", code=-32602)
        return name

    def catalog_entries(name: str) -> dict:
        return getattr(store().state, CATALOGS[name][0])

    def catalog_entry(params: dict) -> tuple[str, dict]:
        name = catalog_name(params)
        entry = catalog_entries(name).get(params.get("id"))
        if entry is None:
            raise RpcError(f"no entry with id {params.get('id')!r} in {name}", code=-32602)
        return name, entry

    def catalog_data(name: str, params: dict, entry_id: str | None = None) -> dict:
        """The entry's fields, refused when the name is another entry's; ids are the
        store's to give."""
        data = {key: value for key, value in (params.get("data") or {}).items() if key != "id"}
        wanted = data.get("name")
        taken = any(entry.get("name") == wanted for key, entry in catalog_entries(name).items() if key != entry_id)
        if wanted is not None and taken:
            raise RpcError(f"{name} already has an entry named {wanted!r}")
        return data

    def list_catalogs(params: dict) -> dict:
        names = [catalog_name(params)] if params.get("catalog") else list(CATALOGS)
        return {name: [public(entry) for entry in catalog_entries(name).values()] for name in names}

    def add_catalog_entry(params: dict) -> dict:
        name = catalog_name(params)
        return {"id": store().add_catalog_entry(name, catalog_data(name, params))}

    def update_catalog_entry(params: dict) -> dict:
        name, entry = catalog_entry(params)
        store().update_catalog_entry(name, entry["id"], catalog_data(name, params, entry["id"]))
        return public(entry)

    def delete_catalog_entry(params: dict) -> dict:
        name, entry = catalog_entry(params)
        if not store().delete_catalog_entry(name, entry["id"]):
            raise RpcError(f"{entry.get('name')!r} in {name} is in use")
        return {"deleted": entry["id"]}

    # -- layers and features -----------------------------------------------------------

    def feature_summary(item: dict) -> dict:
        meta = item.get("geometryMeta") or {}
        return {
            "id": item["id"],
            "name": item.get("name"),
            "kind": meta.get("geometryKind") or (item.get("geometry") or {}).get("type"),
            "hidden": bool(item.get("_hidden")),
        }

    def layer_summary(layer: dict) -> dict:
        """A layer as ``layers.list`` gives it: a feature layer with its features, a map
        layer with its source."""
        summary = {**public(layer, ("items", "source")), "hidden": bool(layer.get("isHidden") or layer.get("_hidden"))}
        if layer.get("kind") == "overlay":
            items = store().state.layer_item_map
            summary["features"] = [feature_summary(items[i]) for i in layer.get("items") or [] if i in items]
        else:
            summary["source"] = public(layer.get("source") or {})
        return summary

    def feature_layer(params: dict, key: str = "id") -> dict:
        layer = store().state.layer_stack_map.get(params.get(key))
        if layer is None or layer.get("kind") != "overlay":
            raise RpcError(f"no feature layer with id {params.get(key)!r}", code=-32602)
        return layer

    def stack_layer(params: dict) -> dict:
        """A feature layer or a map layer."""
        layer = store().state.layer_stack_map.get(params.get("id"))
        if layer is None or layer.get("kind") not in ("overlay", "reference"):
            raise RpcError(f"no layer with id {params.get('id')!r}", code=-32602)
        return layer

    def add_map_layer(params: dict) -> dict:
        data = params.get("data")
        kinds = ("ImageLayer", "XYZLayer", "TileJSONLayer", "KMLLayer")
        if not isinstance(data, dict) or data.get("type") not in kinds or not isinstance(data.get("url"), str):
            raise RpcError(f"'data' needs a 'type' ({', '.join(kinds)}) and a 'url'", code=-32602)
        return {"id": store().add_map_layer({key: value for key, value in data.items() if key != "id"})}

    def export_columns(params: dict) -> list:
        """The CSV and XLSX exports' ``columns``: unit fields, all of them by default."""
        by_field = {field: (label, field) for label, field in exports.CSV_COLUMNS}
        fields = params.get("columns", list(by_field))
        if not isinstance(fields, list) or any(not isinstance(field, str) or field not in by_field for field in fields):
            raise RpcError(f"'columns' must be a list of {', '.join(by_field)}", code=-32602)
        return [by_field[field] for field in fields]

    def export_location_format(params: dict) -> str:
        location_format = params.get("locationFormat", "json")
        if location_format not in dict(exports.LOCATION_FORMATS):
            raise RpcError(f"'locationFormat' must be one of {', '.join(dict(exports.LOCATION_FORMATS))}", code=-32602)
        return location_format

    def import_data(params: dict) -> dict:
        """The web app's Import data: ``content`` (the data as text) or ``path``, its format
        guessed unless ``format`` is given, then that format's import under ``parentId``
        (the first root unit unless given), one undo step. Spatial Illusions also takes
        ``useFillColor`` and ``expandStacked``, both true unless false."""
        if isinstance(params.get("path"), str):
            try:
                with open(params["path"], "rb") as file:
                    data = file.read()
            except OSError as error:
                raise RpcError(f"could not read {params['path']}: {error.strerror}", code=-32602) from error
            name = os.path.basename(params["path"])
        elif isinstance(params.get("content"), str):
            data, name = params["content"].encode("utf-8"), str(params.get("name") or "")
        else:
            raise RpcError("give 'content' (the data as text) or 'path'", code=-32602)
        guess = imports.guess_format(name, data)
        kind = params.get("format") or guess["format"]
        kinds = (
            "unitgenerator",
            "orbatgenerator",
            "orbatmapper",
            "orbatmapper-encrypted",
            "geojson",
            "gpx",
            "kml",
            "milx",
            "image",
            "csv",
            "tsv",
            "xlsx",
        )
        if kind not in kinds:
            raise RpcError(f"importing {kind} data is not available yet", code=-32602)
        if kind in ("csv", "tsv", "xlsx"):
            return import_sheet(kind, data, not isinstance(params.get("path"), str), params)
        if kind == "image":
            url = imports.image_url(data, name)
            layer_id = imports.import_image(
                store(), url, params.get("layerName") or imports.layer_name(name), reference_layers.middle_of_map(url)
            )
            return {"format": kind, "layerId": layer_id}
        text = guess["text"] or data.decode("utf-8", "replace")
        if kind == "kml":
            try:
                document = imports.kml_document(text)
            except ValueError as error:
                raise RpcError(str(error), code=-32602) from error
            excluded = set(params.get("excludeFolders") or [])
            kept = {folder for folder, folder_name in imports.kml_folders(document) if folder_name not in excluded}
            layer_id = imports.import_kml(
                store(),
                imports.kml_layer_url(document, kept, guess["files"]),
                params.get("layerName") or imports.layer_name(name) or "KML Layer 1",
                params.get("extractStyles") is not False,
                params.get("showPointNames") is not False,
            )
            return {"format": kind, "layerId": layer_id}
        if kind == "milx":
            try:
                layers = milx.read_layers(text, symbols.number_sidc)
            except ValueError as error:
                raise RpcError(str(error), code=-32602) from error
            features = [feature for layer in layers for feature in layer["features"]]
            if params.get("select") is not None:
                features = [features[i] for i in params["select"] if isinstance(i, int) and 0 <= i < len(features)]
            roots = [unit for _name, units in exports.root_unit_groups(store()) for unit in units]
            parent_id = params.get("parentId") or (roots[0]["id"] if roots else None)
            if store().entity(parent_id) is None:
                raise RpcError(f"no unit, group or side with id {parent_id!r}", code=-32602)
            return {"format": kind, "added": imports.import_milx_units(store(), features, parent_id)}
        try:
            value = gpx.convert(text) if kind == "gpx" else json.loads(text)
        except ValueError as error:
            raise RpcError(str(error) if kind == "gpx" else f"the data is not JSON: {error}", code=-32602) from error
        if kind in ("orbatmapper", "orbatmapper-encrypted"):
            return import_scenario(decrypted(value, params), params)
        roots = [unit for _name, units in exports.root_unit_groups(store()) for unit in units]
        first_root = roots[0]["id"] if roots else None
        mode = params.get("mode", "features") if kind in ("geojson", "gpx") else "units"
        parent_id = params.get("parentId") or first_root
        if mode == "units" and store().entity(parent_id) is None:
            raise RpcError(f"no unit, group or side with id {parent_id!r}", code=-32602)
        if kind in ("geojson", "gpx"):
            return import_geojson(kind, value, mode, parent_id, first_root, params)
        if kind == "unitgenerator":
            added = imports.import_spatial_illusions(
                store(),
                value,
                parent_id,
                use_fill_color=params.get("useFillColor") is not False,
                expand_stacked=params.get("expandStacked") is not False,
            )
        else:
            added = imports.import_orbat_generator(store(), value, parent_id)
        return {"format": kind, "added": added}

    def import_scenario(value: dict, params: dict) -> dict:
        """ImportOrbatMapperStep over the API. ``importType`` side or group merges the
        file's ``scopeId`` (its first side or group unless given) as the plan for
        ``action``, ``content``, ``states``, ``selectedIds`` (every unit in the scope unless
        given) and ``targetSideId`` says, unless ``dryRun`` or the plan cannot be applied;
        layers and the catalogues are copied across, ``layerIds`` or ``names`` choosing
        (all unless given)."""
        import_type = params.get("importType", "side")
        types = ("side", "group", "equipment", "personnel", "statuses", "supplyCategories", "customSymbols", "layers")
        if import_type not in types:
            raise RpcError(f"'importType' must be one of {', '.join(types)}", code=-32602)
        imported = codec.state_from_scenario(value)
        result: dict[str, Any] = {"format": "orbatmapper", "importType": import_type}
        if import_type in ("side", "group"):
            sides = value.get("sides") or []
            scopes = (
                [side.get("id") for side in sides]
                if import_type == "side"
                else [group.get("id") for side in sides for group in side.get("groups") or []]
            )
            scope_id = params.get("scopeId") or (scopes[0] if scopes else "")
            options = {
                "scopeId": scope_id,
                "action": params.get("action", "update"),
                "content": params.get("content", "units-and-state"),
                "states": params.get("states", "replace"),
                "selectedIds": params.get("selectedIds", scenario_import.scope_unit_ids(value, scope_id)),
                "targetSideId": params.get("targetSideId") or (store().state.sides or [None])[0],
            }
            for key, allowed in (
                ("action", ("update", "replace", "copy")),
                ("content", ("units-and-state", "units-only", "state-only")),
                ("states", ("replace", "add_new")),
            ):
                if options[key] not in allowed:
                    raise RpcError(f"'{key}' must be one of {', '.join(allowed)}", code=-32602)
            plan = scenario_import.plan_scenario_import(store().to_scenario(), value, options)
            names = {change["id"]: change["name"] for change in plan["changes"]}
            summary = scenario_import.summarize_import_plan(plan["changes"], options)
            result.update(
                scopeId=scope_id,
                summary=f"{summary['action']}: {summary['sentence']}",
                changes=[
                    {
                        **{key: change[key] for key in ("id", "name", "kind", "effect")},
                        "descriptions": scenario_import.describe_import_change(
                            change, lambda i: str(names.get(i) or i)
                        ),
                    }
                    for change in plan["changes"]
                    if change["effect"] in ("added", "changed", "removed")
                ],
                errors=plan["errors"],
                ignored=plan["ignored"],
                dependencies=[{"kind": each["kind"], "name": each["name"]} for each in plan["dependencies"]],
                hasChanges=plan["hasChanges"],
                applied=False,
            )
            if not params.get("dryRun") and not plan["errors"] and plan["hasChanges"]:
                scenario_import.apply_scenario_import(store(), plan)
                result["applied"] = True
            return result
        if import_type == "layers":
            overlays = [layer.get("id") for layer in value.get("layerStack") or [] if layer.get("kind") == "overlay"]
            chosen = params.get("layerIds") or overlays
            return {
                **result,
                **scenario_import.import_overlay_layers(store(), imported, chosen, params.get("replaceLayerIds") or []),
            }
        if import_type == "supplyCategories":
            entries = list(imported.supply_category_map.values())
        elif import_type == "customSymbols":
            entries = list(imported.custom_symbol_map.values())
        elif import_type == "statuses":
            entries = (value.get("settings") or {}).get("statuses") or []
        else:
            entries = value.get(import_type) or []
        if params.get("names") is not None:
            entries = [entry for entry in entries if entry.get("name") in params["names"]]
        catalog = {
            "equipment": "equipment_map",
            "personnel": "personnel_map",
            "statuses": "unit_status_map",
            "supplyCategories": "supply_category_map",
            "customSymbols": "custom_symbol_map",
        }[import_type]
        before = set(getattr(store().state, catalog))
        if import_type == "supplyCategories":
            scenario_import.import_supply_categories(store(), imported, entries)
        else:
            scenario_import.import_catalog_entries(store(), import_type, entries)
        added = [entry for entry_id, entry in getattr(store().state, catalog).items() if entry_id not in before]
        return {**result, "added": [entry.get("name") for entry in added]}

    def import_odin(kind: str, workbook, params: dict) -> dict:
        """ImportOdinStep over the API: the export's units under ``parentId`` (the first
        root unit unless given), their templates expanded with equipment and personnel
        unless ``expandTemplates``, ``includeEquipment`` or ``includePersonnel`` is false."""
        roots = [unit for _name, units in exports.root_unit_groups(store()) for unit in units]
        parent_id = params.get("parentId") or (roots[0]["id"] if roots else None)
        if store().entity(parent_id) is None:
            raise RpcError(f"no unit, group or side with id {parent_id!r}", code=-32602)
        units = odin_dragon.parse(
            workbook,
            symbols.number_sidc,
            params.get("expandTemplates") is not False,
            params.get("includeEquipment") is not False,
            params.get("includePersonnel") is not False,
        )

        def count(items: list) -> int:
            return sum(1 + count(item.get("subUnits") or []) for item in items)

        result: dict[str, Any] = {"format": kind, "dialect": "odin-dragon", "units": count(units)}
        if not params.get("dryRun"):
            result["added"] = odin_dragon.import_units(store(), units, parent_id)
        return result

    def import_sheet(kind: str, data: bytes, pasted: bool, params: dict) -> dict:
        """ImportGenericStep over the API: the ``sheet``'s rows (the first sheet's unless
        given) as new units (``mode`` add) or as updates of the scenario's units (update),
        its columns guessed as the dialog guesses them and ``columns`` overriding them.
        ``dryRun`` reports the mapping and counts without changing anything."""
        try:
            workbook = sheets.read_text(data.decode("utf-8")) if pasted else sheets.read_workbook(data)
        except (ValueError, KeyError, zipfile.BadZipFile) as error:
            raise RpcError(f"the spreadsheet could not be read: {error}", code=-32602) from error
        if odin_dragon.is_odin_dragon(workbook):
            return import_odin(kind, workbook, params)
        sheet_name = params.get("sheet") or (workbook.sheet_names[0] if workbook.sheet_names else None)
        if sheet_name not in workbook.sheets:
            raise RpcError(f"no sheet {sheet_name!r}; the sheets are {', '.join(workbook.sheet_names)}", code=-32602)
        mode = params.get("mode", "add")
        if mode not in ("add", "update"):
            raise RpcError("'mode' must be add or update", code=-32602)
        rows = sheets.sheet_to_json(workbook.sheets[sheet_name])
        headers = sheets.sheet_headers(workbook.sheets[sheet_name])
        mapping = spreadsheet.guess_mapping(headers, rows)
        if mode == "update":
            # As in the dialog, updating starts with no column mapped and no position.
            mapping["fields"] = dict.fromkeys(mapping["fields"])
            mapping["coordinateMode"] = "none"
        columns = params.get("columns") or {}
        if not isinstance(columns, dict) or any(key not in mapping["fields"] for key in columns):
            raise RpcError(f"'columns' takes the fields {', '.join(mapping['fields'])}", code=-32602)
        mapping["fields"].update(columns)
        for key, param in (
            ("idField", "idColumn"),
            ("parentMatchField", "parentMatchColumn"),
            ("coordinateMode", "coordinateMode"),
            ("latitudeField", "latitudeColumn"),
            ("longitudeField", "longitudeColumn"),
            ("positionField", "positionColumn"),
            ("combinedCoordinateFormat", "coordinateFormat"),
        ):
            if param in params:
                mapping[key] = params[param]
        chosen = [*mapping["fields"].values(), mapping["idField"], mapping["parentMatchField"]]
        chosen += [mapping["latitudeField"], mapping["longitudeField"], mapping["positionField"]]
        if any(column is not None and column not in headers for column in chosen):
            raise RpcError(f"columns must be among the sheet's headers: {', '.join(headers)}", code=-32602)
        if mapping["coordinateMode"] not in ("none", "separate", "combined"):
            raise RpcError("'coordinateMode' must be none, separate or combined", code=-32602)
        if mapping["combinedCoordinateFormat"] not in spreadsheet.coordinates.FORMATS:
            raise RpcError(
                f"'coordinateFormat' must be one of {', '.join(spreadsheet.coordinates.FORMATS)}", code=-32602
            )
        state = store().state
        t = state.current_time
        if params.get("timeMode") == "event":
            events = [state.event_map[event_id] for event_id in state.events]
            event = state.event_map.get(params.get("eventId")) or (events[0] if events else None)
            t = event.get("startTime", state.current_time) if event else None
        roots = [unit for _name, units in exports.root_unit_groups(store()) for unit in units]
        parent_id = params.get("parentId") or (roots[0]["id"] if roots else None)
        parent = state.unit_map.get(parent_id)
        if mode == "add" and store().entity(parent_id) is None:
            raise RpcError(f"no unit, group or side with id {parent_id!r}", code=-32602)
        side, _group, _parents = store().unit_hierarchy(parent_id) if parent else (None, None, None)
        identity = spreadsheet.parent_identity(
            parent.get("sidc") if parent else None, (side or {}).get("standardIdentity")
        )
        id_mode = params.get("idMode", "autogenerate")
        if id_mode not in ("autogenerate", "mapped"):
            raise RpcError("'idMode' must be autogenerate or mapped", code=-32602)
        options = store().combined_symbol_options(parent_id) if parent else None
        units = spreadsheet.map_rows(rows, mapping, id_mode, identity, options)
        result: dict[str, Any] = {
            "format": kind,
            "mode": mode,
            "sheet": sheet_name,
            "sheets": workbook.sheet_names,
            "rows": len(rows),
            "mapping": {"columns": dict(mapping["fields"]), **{k: v for k, v in mapping.items() if k != "fields"}},
        }
        if mode == "add":
            tree = spreadsheet.hierarchy(
                rows, units, mapping["fields"].get("parentId"), mapping.get("parentMatchField")
            )
            result["valid"] = sum(1 for unit in units if unit.get("name") and unit.get("sidc"))
            if params.get("dryRun"):
                return result
            top = tree if mapping["fields"].get("parentId") and tree else units
            located = t if mapping["coordinateMode"] != "none" else None
            result["added"] = spreadsheet.import_units(store(), top, parent_id, located)
            return result
        match_by = params.get("matchBy", "id")
        if match_by not in ("id", "name"):
            raise RpcError("'matchBy' must be id or name", code=-32602)
        match_column = params.get("matchColumn") or (
            mapping["idField"] if match_by == "id" else mapping["fields"]["name"]
        )
        fields = mapping["fields"]
        update_fields = [
            key
            for key in ("name", "shortName", "sidc", "description", "externalUrl")
            if (fields.get("icon") if key == "sidc" else fields.get(key))
        ] + (["location"] if mapping["coordinateMode"] != "none" else [])
        results = spreadsheet.match_updates(
            rows,
            units,
            match_by,
            match_column,
            update_fields,
            list(state.unit_map.values()),
            lambda position: exports.format_location(position, "latlon"),
        )
        matched = [each for each in results if each["matched"]]
        changed = [each for each in matched if each["changes"]]
        result.update(
            matchColumn=match_column,
            matched=len(matched),
            changed=len(changed),
            changes=[
                {"row": each["rowIndex"], "unitId": each["existing"]["id"], **each["changes"]} for each in changed
            ],
        )
        if not params.get("dryRun"):
            result["updated"] = spreadsheet.apply_updates(
                store(), changed, update_fields, t if t is not None else state.current_time
            )
        return result

    def import_geojson(kind: str, value: Any, mode: str, parent_id: Any, first_root: Any, params: dict) -> dict:
        """ImportGeojsonStep over the API: the features at ``select`` (all unless given) as
        scenario features in ``layerId``, as units under the parent, or as tracks for
        ``trackUnits`` (one unit id per chosen track, the first root unit unless given)."""
        features = imports.geojson_features(value)
        if features is None:
            raise RpcError("the data is not GeoJSON: it has no feature or feature collection", code=-32602)
        if params.get("select") is not None:
            features = [features[i] for i in params["select"] if isinstance(i, int) and 0 <= i < len(features)]
        names = imports.property_names(value)
        name_column = params.get("nameColumn", imports.likely_name_column(names))
        if mode == "units":
            points = [feature for feature in features if (feature.get("geometry") or {}).get("type") == "Point"]
            symbol_column = params.get("symbolColumn", imports.likely_symbol_column(names))
            added = imports.import_geojson_units(store(), points, parent_id, name_column, symbol_column)
            return {"format": kind, "mode": mode, "added": added}
        if mode not in ("features", "unit-tracks"):
            raise RpcError("'mode' must be features, units or unit-tracks", code=-32602)
        state = store().state
        overlays = [lid for lid in state.layer_stack if (state.layer_stack_map.get(lid) or {}).get("kind") == "overlay"]
        layer_id = params.get("layerId") or (overlays[0] if overlays else None)
        if layer_id not in overlays:
            raise RpcError(f"no feature layer with id {layer_id!r}", code=-32602)
        if mode == "features":
            added = imports.import_geojson_features(store(), features, layer_id, name_column)
            return {"format": kind, "mode": mode, "added": added}
        lines = [feature for feature in features if is_assignable_track(feature)]
        chosen_units = params.get("trackUnits") or [first_root] * len(lines)
        positions, skipped = imports.import_geojson_tracks(
            store(), lines, layer_id, dict(enumerate(chosen_units)), name_column
        )
        return {"format": kind, "mode": mode, "positions": positions, "skipped": skipped}

    def kml_options(params: dict) -> dict:
        """The KML and KMZ exports' units, folders and time, with the web app's defaults;
        an event mode without an event takes the first by time, as its form does."""
        folder_mode, time_mode = params.get("folderMode", "side"), params.get("timeMode", "current")
        if folder_mode not in dict(kml_export.FOLDER_MODES):
            raise RpcError(f"'folderMode' must be one of {', '.join(dict(kml_export.FOLDER_MODES))}", code=-32602)
        if time_mode not in kml_export.TIME_MODES:
            raise RpcError(f"'timeMode' must be one of {', '.join(kml_export.TIME_MODES)}", code=-32602)
        state = store().state
        by_time = sorted(state.events, key=lambda each: state.event_map[each]["startTime"])
        return {
            "include_units": params.get("includeUnits") is not False,
            "include_features": bool(params.get("includeFeatures")),
            "use_short_name": params.get("useShortName") is not False,
            "folder_mode": folder_mode,
            "selected_units": set(session.selected_unit_ids) if params.get("includeSelectedUnitsOnly") else None,
            "time_mode": time_mode,
            "event_id": params.get("exportEventId", by_time[0] if by_time else None),
            "event_ids": list(params.get("exportEventIds") or []),
            "render_control_measure": control_measure_library.render_for_export,
            "control_measure_label_mode": "rendered"
            if params.get("controlMeasureLabelMode") == "rendered"
            else "native",
        }

    def export_scenario(params: dict) -> dict:
        """The web app's Export scenario data: the open scenario as ``format``, GeoJSON with
        its four options, KML with its folders and time modes, an XLSX workbook (base64) or
        CSV/TSV with their columns and
        location format, MilX layers of the units, a unit's hierarchy for the Spatial
        Illusions ORBAT builder, or ORBAT Mapper's own file."""
        kind = params.get("format")
        if kind == "geojson":
            content = exports.geojson(
                store(),
                render_control_measure=control_measure_library.render_for_export,
                include_units=params.get("includeUnits") is not False,
                include_features=bool(params.get("includeFeatures")),
                include_id=params.get("includeId") is not False,
                include_id_in_properties=bool(params.get("includeIdInProperties")),
            )
        elif kind == "kml":
            content = kml_export.kml(
                store(), use_radio_folder=params.get("useRadioFolder") is not False, **kml_options(params)
            )
        elif kind == "kmz":
            scales = {name: params.get(name, default) for name, default in (("labelScale", 1), ("iconScale", 1.5))}
            if any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in scales.values()):
                raise RpcError("'labelScale' and 'iconScale' must be numbers", code=-32602)
            package, warnings = kml_export.kmz(
                store(),
                symbols.kmz_icon,
                symbols.kmz_custom_icon,
                embed_icons=params.get("embedIcons") is not False,
                draw_symbol_outline=params.get("drawSymbolOutline") is not False,
                label_scale=scales["labelScale"],
                icon_scale=scales["iconScale"],
                use_radio_folder=params.get("useRadioFolder") is not False,
                render_amplifiers=bool(params.get("renderAmplifiers")),
                render_custom_icon_labels=bool(params.get("renderCustomIconLabels")),
                label_image=kmz_label_png,
                **kml_options(params),
            )
            content = base64.b64encode(package).decode("ascii")
            return {"format": kind, "content": content, "encoding": "base64", "warnings": warnings}
        elif kind == "xlsx":
            columns, location_format = export_columns(params), export_location_format(params)
            try:
                workbook = exports.xlsx(store(), columns, location_format, params.get("oneSheetPerSide") is not False)
            except ValueError as error:
                raise RpcError(str(error)) from error
            return {"format": kind, "content": base64.b64encode(workbook).decode("ascii"), "encoding": "base64"}
        elif kind == "csv":
            columns, location_format = export_columns(params), export_location_format(params)
            separator = params.get("separator", ",")
            if separator not in dict(exports.SEPARATORS):
                raise RpcError("'separator' must be ',', '\\t' or ';'", code=-32602)
            try:
                content = exports.csv(store(), columns, separator, location_format)
            except ValueError as error:
                raise RpcError(str(error), code=-32602) from error
        elif kind == "unitgenerator":
            levels = params.get("maxLevels", 3)
            if not isinstance(levels, int) or isinstance(levels, bool) or levels < 1:
                raise RpcError("'maxLevels' must be a whole number from 1 up", code=-32602)
            try:
                content = exports.spatial_illusions(store(), params.get("rootUnit"), levels)
            except ValueError as error:
                raise RpcError(str(error), code=-32602) from error
        elif kind == "milx":
            try:
                content = exports.milx(
                    store(),
                    symbols.letter_sidc,
                    include_units=params.get("includeUnits") is not False,
                    one_layer_per_side=params.get("oneFolderPerSide") is not False,
                )
            except ValueError as error:
                raise RpcError(str(error)) from error
        elif kind == "orbatmapper":
            content = session.to_json()
            if params.get("password"):
                # EncryptScenarioModal: the description goes in the header anyone can read.
                header = {"description": str(params.get("description") or "")}
                encrypted = crypto.encrypt_scenario(store().to_scenario(), params["password"], header)
                content = json.dumps(encrypted, indent=2, ensure_ascii=False)
        else:
            raise RpcError(
                "'format' must be geojson, kml, kmz, xlsx, csv, milx, unitgenerator or orbatmapper", code=-32602
            )
        return {"format": kind, "content": content}

    def feature(params: dict) -> dict:
        item = store().state.layer_item_map.get(params.get("id"))
        if item is None:
            raise RpcError(f"no feature with id {params.get('id')!r}", code=-32602)
        return item

    def feature_details(item: dict) -> dict:
        return {**public(item), "layerId": item.get("_pid"), "hidden": bool(item.get("_hidden"))}

    def editable(item: dict) -> dict:
        layer = store().state.layer_stack_map.get(item.get("_pid")) or {}
        if item.get("locked") or layer.get("locked"):
            raise RpcError("the feature or its layer is locked")
        return item

    # -- control measures --------------------------------------------------------------

    def resolution() -> float:
        return ZOOM0_METRES_PER_PIXEL / 2 ** map_zoom(editor.iface.mapCanvas())

    def control_measure(params: dict) -> dict:
        item = feature(params)
        if not control_measures.is_control_measure(item):
            raise RpcError(f"{params.get('id')!r} is not a control measure", code=-32602)
        return item

    def list_control_measure_kinds(_params: dict) -> list:
        return [
            {
                "id": kind,
                "name": meta.get("name"),
                "entity": meta.get("entity"),
                "type": meta.get("entityType"),
                "geometry": meta.get("geometry"),
                "minPoints": meta.get("minCoordinates"),
                "maxPoints": meta.get("maxCoordinates"),
                "textAmplifiers": [each["key"] for each in meta.get("textAmplifiers") or []],
                "options": [each["key"] for each in meta.get("params") or []],
            }
            for kind, meta in control_measure_library.catalog().items()
        ]

    def add_control_measure(params: dict) -> dict:
        """A control measure made as drawing makes one."""
        kind, points = params.get("kind"), params.get("controlPoints")
        if kind not in control_measure_library.catalog():
            raise RpcError(f"no control measure kind {kind!r}; see controlMeasures.kinds", code=-32602)
        if not isinstance(points, list) or not all(isinstance(p, list) and len(p) >= 2 for p in points):
            raise RpcError("'controlPoints' must be a list of [longitude, latitude]", code=-32602)
        tool = editor.control_measure_tool
        chosen = {
            key: params[key] for key in ("standardIdentity", "colorMode", "status") if params.get(key) is not None
        }
        born = narrow_defaults({**tool.defaults, **chosen}, kind)
        options = {
            **control_measure_library.default_options(kind),
            **(born.get("options") or {}),
            **(params.get("options") or {}),
        }
        measure = {"id": "check", "kind": kind, "controlPoints": points, "options": options, "style": {}}
        if control_measure_library.render(measure, ground_metres_per_pixel(points, resolution()), "throw") is None:
            raise RpcError(f"those points do not make a {control_measure_library.catalog()[kind]['name']}", code=-32602)
        layer_id = params.get("layerId") or tool.authoring_layer()
        layer = store().state.layer_stack_map.get(layer_id) if layer_id else None
        if layer is None or not control_measures.is_control_measure_layer(layer):
            raise RpcError("'layerId' must be a control-measure layer", code=-32602)
        snapshot = control_measure_library.commit_measure(kind, points, False, options, resolution())
        item = new_item(kind, born)
        item.update(id=codec.new_id(), controlPoints=snapshot["controlPoints"], options=snapshot["options"])
        for key in ("textAmplifiers", "style"):
            if params.get(key):
                item[key] = params[key]
        item["name"] = params.get("name") or next_name(store().state, layer_id, kind)
        added = store().add_feature(item, layer_id)
        if added is None:
            raise RpcError("the layer is locked")
        return {"id": added}

    def update_control_measure(params: dict) -> dict:
        item = editable(control_measure(params))
        store().update_control_measure(item["id"], params.get("data") or {})
        return feature_details(item)

    def render_control_measure(params: dict) -> dict:
        item = control_measure(params)
        measure = control_measures.to_control_measure(item)
        render = control_measure_library.render(
            measure, ground_metres_per_pixel(measure["controlPoints"], resolution())
        )
        if render is None:
            raise RpcError(f"this library cannot draw {item.get('graphicKind')!r}")
        return render

    def edit_control_measure(params: dict) -> dict:
        measure_id = params.get("id")
        if measure_id:
            editable(control_measure(params))
        session.edit_control_measure(measure_id or "")
        return {"editing": session.control_measure_edit_id or None}

    def list_layers(_params: dict) -> list:
        state = store().state
        return [layer_summary(state.layer_stack_map[i]) for i in state.layer_stack if i in state.layer_stack_map]

    def add_layer(params: dict) -> dict:
        return {
            "id": store().add_layer({key: value for key, value in (params.get("data") or {}).items() if key != "id"})
        }

    def update_layer(params: dict) -> dict:
        layer = stack_layer(params)
        if layer.get("kind") == "reference":
            store().update_map_layer(layer["id"], params.get("data") or {})
        else:
            store().update_layer(layer["id"], params.get("data") or {})
        return layer_summary(layer)

    def move_layer(params: dict) -> dict:
        if params.get("id") not in store().state.layer_stack:
            raise RpcError(f"no layer with id {params.get('id')!r}", code=-32602)
        store().move_layer(params["id"], int(number(params, "toIndex")))
        return {"layerIds": list(store().state.layer_stack)}

    def delete_layer(params: dict) -> dict:
        layer = stack_layer(params)
        store().delete_layer(layer["id"])
        return {"deleted": layer["id"]}

    def add_feature(params: dict) -> dict:
        """A feature as the file has it: a GeoJSON ``geometry``, and ``geometryMeta`` (by
        default the geometry's type as its kind), ``style``, ``name`` and the rest."""
        layer = feature_layer(params, "layerId")
        if layer.get("locked"):
            raise RpcError("the layer is locked")
        data = {key: value for key, value in (params.get("feature") or {}).items() if key not in ("id", "_pid")}
        geometry = data.get("geometry")
        if not isinstance(geometry, dict) or not geometry.get("type"):
            raise RpcError("the feature needs a GeoJSON 'geometry'", code=-32602)
        data.setdefault("geometryMeta", {"geometryKind": geometry["type"]})
        data.setdefault("style", {})
        return {"id": store().add_feature(data, layer["id"])}

    def update_feature(params: dict) -> dict:
        item = feature(params)
        data = params.get("data") or {}
        # A lock is the one thing a locked feature takes.
        if set(data) - {"locked"}:
            editable(item)
        store().update_feature(item["id"], data)
        return feature_details(item)

    def move_feature(params: dict) -> dict:
        item = editable(feature(params))
        store().move_feature(item["id"], int(number(params, "toIndex")))
        return {"featureIds": list(store().state.layer_stack_map[item["_pid"]]["items"])}

    def delete_feature(params: dict) -> dict:
        item = editable(feature(params))
        store().delete_feature(item["id"])
        return {"deleted": item["id"]}

    def duplicate_feature(params: dict) -> dict:
        return {"id": store().duplicate_feature(editable(feature(params))["id"])}

    def clear_feature_state(params: dict) -> dict:
        item = editable(feature(params))
        store().clear_feature_state(item["id"])
        return feature_details(item)

    def delete_feature_state(params: dict) -> dict:
        item = editable(feature(params))
        index = params.get("index")
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(item.get("state") or []):
            raise RpcError("'index' must be the index of one of the feature's state entries", code=-32602)
        store().delete_feature_state_entry(item["id"], index)
        return feature_details(item)

    def assign_track(params: dict) -> dict:
        """The line as the unit's track from the current time, as the feature's State tab
        assigns it."""
        item = feature(params)
        if not is_assignable_track(item):
            raise RpcError("only a line of two or more points can become a unit's track")
        unit_found = unit({"id": params.get("unitId")})
        added, skipped = store().assign_track(item["id"], unit_found["id"], unit_speed_mps(unit_found))
        return {"added": added, "skipped": skipped}

    def transform_features(params: dict) -> dict:
        """The Transform tab's operations on the features, the result a new feature in
        ``layerId`` or the new shape of ``featureId``."""
        ids = params.get("ids")
        if not isinstance(ids, list) or not ids:
            raise RpcError("'ids' must list the features to transform", code=-32602)
        for each in ids:
            feature({"id": each})
        operations = params.get("operations")
        kinds = [value for _text, value in TRANSFORMATIONS]
        if not isinstance(operations, list) or not operations:
            raise RpcError("'operations' must list one or more operations", code=-32602)
        if any(not isinstance(each, dict) or each.get("transform") not in kinds for each in operations):
            raise RpcError(f"each operation needs a 'transform', one of {', '.join(kinds)}", code=-32602)
        layer_id, feature_id = params.get("layerId"), params.get("featureId")
        if (layer_id is None) == (feature_id is None):
            raise RpcError("give 'layerId' for a new feature or 'featureId' for an existing one", code=-32602)
        if feature_id is not None:
            editable(feature({"id": feature_id}))
        elif feature_layer({"id": layer_id}).get("locked"):
            raise RpcError("the layer is locked")
        result = submit_transform(
            store(), ids, operations, layer_id=layer_id, feature_id=feature_id, at_time=bool(params.get("atTime"))
        )
        if result is None:
            raise RpcError("the operations left nothing to keep")
        return feature_details(feature({"id": result}))

    # -- map settings and the bounding box ----------------------------------------------

    def update_map_settings(params: dict) -> dict:
        data = params.get("data")
        if not isinstance(data, dict):
            raise RpcError("'data' must be an object of map settings", code=-32602)
        unknown = set(data) - {"baseMapId", "minZoom", "maxZoom", "maxExtent"}
        if unknown:
            raise RpcError(f"unknown map settings: {', '.join(sorted(unknown))}", code=-32602)
        store().update_map_settings(data)
        return dict(store().state.map_settings)

    def base_map(_params: dict) -> dict:
        return {
            "id": editor.map_layers.base_map_id(),
            "choices": [{"id": base_map_id, "title": title} for base_map_id, title in basemap.CHOICES],
        }

    def set_base_map(params: dict) -> dict:
        base_map_id = params.get("id")
        if base_map_id not in dict(basemap.CHOICES):
            raise RpcError(f"unknown base map: {base_map_id}", code=-32602)
        if not editor.map_layers.set_base_map(base_map_id):
            raise RpcError(f"the {base_map_id} base map could not be loaded", code=-32000)
        return base_map(params)

    def set_bounding_box(params: dict) -> dict:
        box = params.get("bbox")
        numbers = isinstance(box, list) and all(
            isinstance(value, (int, float)) and not isinstance(value, bool) for value in box
        )
        if box is not None and not (numbers and len(box) == 4):
            raise RpcError("'bbox' must be [west, south, east, north] or null", code=-32602)
        store().set_bounding_box(box)
        return {"bbox": store().state.bounding_box}

    # -- a unit's equipment, personnel and supplies ----------------------------------

    def toe_now(unit_found: dict) -> dict:
        """The unit's items at the current time, as its TO&E/S tab counts them."""
        current = unit_found.get("_state") or {}
        result = {}
        for kind in RESOURCE_KINDS:
            items = current.get(kind)
            if items is None:
                items = unit_found.get(kind) or []
            entries = catalog_entries(kind)
            result[kind] = [
                {
                    "id": item["id"],
                    "name": (entries.get(item["id"]) or {}).get("name"),
                    "count": item.get("count"),
                    "onHand": item["onHand"] if item.get("onHand") is not None else item.get("count"),
                }
                for item in items
            ]
        return result

    def toe_item(params: dict) -> tuple[dict, str, str]:
        unit_found = unit(params)
        if store().is_unit_locked(unit_found["id"]):
            raise RpcError("the unit, its group or its side is locked")
        kind = params.get("kind")
        if kind not in RESOURCE_KINDS:
            raise RpcError("'kind' must be equipment, personnel or supplies", code=-32602)
        item_id = params.get("itemId")
        if item_id not in catalog_entries(kind):
            raise RpcError(f"no {kind} entry with id {item_id!r}; see catalogs.list", code=-32602)
        return unit_found, kind, item_id

    def number(params: dict, key: str) -> float:
        value = params.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise RpcError(f"'{key}' must be a number", code=-32602)
        return value

    def set_toe(params: dict) -> dict:
        unit_found, kind, item_id = toe_item(params)
        on_hand = number(params, "onHand") if params.get("onHand") is not None else None
        store().update_unit_resource(kind, unit_found["id"], item_id, number(params, "count"), on_hand)
        return toe_now(unit_found)

    def set_on_hand(params: dict) -> dict:
        """A timed entry that sets the on-hand value, or with ``add`` adds to it."""
        unit_found, kind, item_id = toe_item(params)
        value = number(params, "onHand")
        if not any(item.get("id") == item_id for item in unit_found.get(kind) or []):
            raise RpcError(f"the unit has no {kind} entry {item_id!r}; give it one with unit.toe.set")
        timestamp = store().state.current_time if params.get("t") is None else parse_time(params["t"])
        if timestamp is None:
            raise RpcError("'t' must be epoch milliseconds or an ISO 8601 time", code=-32602)
        block = "diff" if params.get("add") else "update"
        entry = {"t": timestamp, block: {kind: [{"id": item_id, "onHand": value}]}}
        store().add_unit_state_entry(unit_found["id"], entry, merge=True)
        return toe_now(unit_found)

    server.register("editor.show", lambda _params: editor.show() or {"shown": True})

    def draft_stamp(params: dict) -> int | None:
        """``offered``, the time stamp of a set-aside draft, as the whole number it is."""
        stamp = params.get("offered")
        if stamp in (None, "", False):
            return None
        try:
            return int(stamp)
        except (TypeError, ValueError):
            raise RpcError("'offered' must be the number drafts.list gives", code=-32602) from None

    def restore_draft(params: dict) -> dict:
        if not session.restore_draft(str(params.get("scenarioId") or ""), draft_stamp(params)):
            raise RpcError(f"no recovery draft for scenario {params.get('scenarioId')!r}", code=-32602)
        editor.show()
        return info({})

    def discard_draft(params: dict) -> dict:
        session.discard_draft(str(params.get("scenarioId") or ""), draft_stamp(params))
        return {"drafts": session.drafts.drafts()}

    def flush_draft(_params: dict) -> dict:
        session.flush_draft()
        return {"drafts": session.drafts.drafts()}

    server.register("drafts.list", lambda _params: session.drafts.drafts())
    server.register("drafts.flush", flush_draft)
    server.register("drafts.restore", restore_draft)
    server.register("drafts.discard", discard_draft)
    server.register("scenario.new", new_scenario)
    server.register("scenario.open", open_scenario)
    server.register("scenario.get", lambda _params: store().to_scenario())
    server.register("scenario.save", lambda params: {"path": session.save_file(params.get("path") or "")})
    server.register("scenario.info", info)
    server.register("time.get", lambda _params: {"time": store().state.current_time})
    server.register("time.set", set_time)
    server.register("units.list", list_units)
    server.register("unit.get", get_unit)
    server.register("unit.add", add_unit)
    server.register("unit.update", update_unit)
    server.register("unit.move", move_unit)
    server.register("units.setHidden", set_units_hidden)
    server.register("unit.delete", delete_unit)

    def record_feature_shape(params: dict) -> dict:
        """The feature State tab's "Record a new shape": ``geometry`` (GeoJSON) or
        ``fromFeature`` (another feature's shape now, deleted too with ``deleteSource``)
        as the feature's shape from the current time on."""
        problem = store().record_state_geometry(
            str(params.get("id") or ""),
            params.get("geometry"),
            source_id=params.get("fromFeature"),
            delete_source=bool(params.get("deleteSource")),
        )
        if problem:
            raise RpcError(problem)
        return {"id": params.get("id"), "t": store().state.current_time}

    server.register("feature.state.setGeometry", record_feature_shape)
    server.register("unit.state.add", add_state)
    server.register("unit.state.update", update_state)
    server.register("unit.state.delete", delete_state)
    server.register("unit.state.setDeparture", set_departure)
    server.register("unit.toe.get", lambda params: toe_now(unit(params)))
    server.register("unit.toe.set", set_toe)
    server.register("unit.toe.onHand", set_on_hand)
    server.register(
        "sides.list", lambda _params: [side_summary(store().state.side_map[s]) for s in store().state.sides]
    )
    server.register("side.add", lambda params: {"id": store().add_side(params.get("data") or {})})
    server.register("side.update", update_side)
    server.register("side.delete", delete_side)
    server.register("group.add", add_group)
    server.register("group.update", update_group)
    server.register("group.delete", delete_group)
    server.register("scenarioEvents.list", list_events)
    server.register("scenarioEvent.add", add_event)
    server.register("scenarioEvent.update", update_event)
    server.register("scenarioEvent.delete", delete_event)
    server.register("catalogs.list", list_catalogs)
    server.register("catalog.add", add_catalog_entry)
    server.register("catalog.update", update_catalog_entry)
    server.register("catalog.delete", delete_catalog_entry)
    server.register("layers.list", list_layers)
    server.register("layer.add", add_layer)
    server.register("layer.update", update_layer)
    server.register("layer.move", move_layer)
    server.register("layer.delete", delete_layer)
    server.register("mapLayer.add", add_map_layer)
    server.register("scenario.export", export_scenario)
    server.register("scenario.import", import_data)
    server.register("feature.get", lambda params: feature_details(feature(params)))
    server.register("feature.add", add_feature)
    server.register("feature.update", update_feature)
    server.register("feature.move", move_feature)
    server.register("feature.delete", delete_feature)
    server.register("feature.duplicate", duplicate_feature)
    server.register("feature.state.clear", clear_feature_state)
    server.register("feature.state.delete", delete_feature_state)
    server.register("feature.assignToUnit", assign_track)
    server.register("feature.transform", transform_features)
    server.register("controlMeasures.kinds", list_control_measure_kinds)
    server.register("controlMeasure.add", add_control_measure)
    server.register("controlMeasure.update", update_control_measure)
    server.register("controlMeasure.render", render_control_measure)
    server.register("controlMeasure.edit", edit_control_measure)
    server.register("mapSettings.get", lambda _params: dict(store().state.map_settings))
    server.register("mapSettings.update", update_map_settings)
    server.register("boundingBox.get", lambda _params: {"bbox": store().state.bounding_box})
    server.register("boundingBox.set", set_bounding_box)
    server.register("baseMap.get", base_map)
    server.register("baseMap.set", set_base_map)
    server.register("selection.get", selection)
    server.register("selection.set", set_selection)
    server.register("history.undo", lambda _params: {"undone": store().undo()})
    server.register("history.redo", lambda _params: {"redone": store().redo()})
