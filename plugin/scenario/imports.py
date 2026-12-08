"""Data brought into the open scenario, as the web app's Import data dialog brings it
(src/components/Import*.vue, src/importexport). Pure Python, no QGIS.

guess_format reads a file or pasted text as guessImportFormat does: a zip holding MilX or
KML, an image, a workbook, then the text as KML, GPX, one of the JSON formats (ORBAT
Mapper, encrypted ORBAT Mapper, GeoJSON, Spatial Illusions, Order of Battle Generator) or
delimited text. Each format's import then adds to the store in one undo step.
"""

from __future__ import annotations

import base64
import io
import json
import math
import mimetypes
import re
import zipfile
from typing import TYPE_CHECKING, Any
from xml.dom import minidom  # nosec B408 - expat: no external entities, expansion capped
from xml.parsers.expat import ExpatError

from plugin.scenario.exports import _js_string
from plugin.scenario.sidc import set_sid
from plugin.scenario.track_assignment import is_assignable_track, track_states

if TYPE_CHECKING:
    from plugin.scenario.store import ScenarioStore

#: formatItems of the load step: what the format can be set to, and its label.
FORMAT_CHOICES = (
    ("milx", "MilX"),
    ("geojson", "GeoJSON"),
    ("gpx", "GPX"),
    ("unitgenerator", "Spatial Illusions ORBAT builder"),
    ("orbatgenerator", "Order of Battle Generator"),
    ("kml", "KML/KMZ"),
    ("xlsx", "XLSX"),
)
#: mapSpatialIllusionsReinforced.
REINFORCED_STATUSES = {"(+)": "Reinforced", "(-)": "Reduced", "(±)": "ReinforcedReduced"}
#: The text amplifiers a MilX import keeps.
MILX_AMPLIFIERS = ("higherFormation", "staffComments", "additionalInformation")
_ZIPPED_TYPES = ("application/vnd.google-earth.kmz", "application/zip")
_SPREADSHEET_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _js_truthy(value: Any) -> bool:
    """JavaScript's truth: an empty array or object is true, 0 and "" are not."""
    return value is not None and value is not False and value != 0 and value != ""


def _stack_count(stack: Any) -> int:
    """How often a stacked unit repeats: the web app loops while i < (stack || 1), so "2"
    counts as two and a stack that is no number as none."""
    if not _js_truthy(stack):
        return 1
    try:
        return max(math.ceil(float(stack)), 0)
    except (TypeError, ValueError):
        return 0


def _detect_delimiter(text: str) -> str | None:
    """detectDelimiter: comma or tab, whichever outnumbers the other on more of the first
    ten lines that are not blank."""
    lines = [line for line in re.split(r"\r?\n", text) if line.strip() != ""]
    commas = tabs = 0
    for line in lines[:10]:
        comma, tab = line.count(","), line.count("\t")
        commas += comma > tab and comma > 0
        tabs += tab > comma and tab > 0
    if tabs > commas:
        return "\t"
    if commas > tabs:
        return ","
    return None


def guess_format(name: str, data: bytes, content_type: str | None = None) -> dict:
    """guessImportFormat: ``{format, dialect, text, isZipped, isJson, errors, files}``,
    ``files`` being a KMZ's other entries by name. The content type is the one a browser
    would give the file, found from its name unless given."""
    kind = content_type if content_type is not None else (mimetypes.guess_type(name)[0] or "")
    guess = {
        "format": "unknown",
        "dialect": "unknown",
        "text": "",
        "isZipped": False,
        "isJson": False,
        "errors": [],
        "files": {},
        "fileName": name,
    }
    if kind in _ZIPPED_TYPES or name.endswith((".kmz", ".odin", ".milxlyz")):
        guess["isZipped"] = True
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as package:
                entries = {entry: package.read(entry) for entry in package.namelist()}
        except (zipfile.BadZipFile, OSError) as error:
            guess["errors"].append(f"Failed to unzip file: {error}")
            return guess
        milx = next((entry for entry in entries if entry.endswith(".milxly")), None)
        if milx:
            guess.update(format="milx", text=entries[milx].decode("utf-8", "replace"))
            return guess
        kml = next((entry for entry in entries if entry.endswith(".kml")), None)
        if kml:
            others = {entry: content for entry, content in entries.items() if not entry.endswith(".kml")}
            guess.update(format="kml", text=entries[kml].decode("utf-8", "replace"), files=others)
            return guess
    elif kind.startswith("image/"):
        guess.update(format="image", text=name)
        return guess
    elif kind == _SPREADSHEET_TYPE or name.endswith(".xlsx"):
        guess["format"] = "xlsx"
        return guess

    text = data.decode("utf-8", "replace")
    if kind == "application/vnd.google-earth.kml+xml" or name.endswith(".kml"):
        guess.update(format="kml", text=text)
        return guess
    if kind in ("application/gpx+xml", "application/gpx") or name.lower().endswith(".gpx"):
        guess.update(format="gpx", text=text)
        return guess
    if name.endswith(".milxly"):
        # A plain MilX file, such as the export writes; the web app leaves it to the override.
        guess.update(format="milx", text=text)
        return guess
    try:
        value = json.loads(text)
    except ValueError:
        value = None
    else:
        guess.update(isJson=True, text=text)
        if isinstance(value, dict) and value.get("type") == "ORBAT-mapper" and isinstance(value.get("sides"), list):
            guess["format"] = "orbatmapper"
        elif isinstance(value, dict) and value.get("type") == "ORBAT-mapper-encrypted":
            guess["format"] = "orbatmapper-encrypted"
        elif isinstance(value, dict) and value.get("type") == "FeatureCollection":
            guess["format"] = "geojson"
            features = value.get("features") or []
            first = (features[0].get("properties") if features and isinstance(features[0], dict) else None) or {}
            if {"uniqueDesignation", "datetime", "drawable"} & set(first):
                guess["dialect"] = "geojson-unitgenerator"
        elif isinstance(value, dict) and value.get("type") == "Feature":
            guess["format"] = "geojson"
        elif isinstance(value, dict) and _js_truthy(value.get("options")) and _js_truthy(value.get("subOrganizations")):
            guess["format"] = "unitgenerator"
        elif isinstance(value, list) and value and isinstance(value[0], list) and len(value[0]) >= 6:
            guess["format"] = "orbatgenerator"
        return guess
    delimiter = _detect_delimiter(text)
    if delimiter:
        guess.update(format="tsv" if delimiter == "\t" else "csv", text=text)
    elif kind == "text/csv" or name.endswith(".csv"):
        guess.update(format="csv", text=text)
    elif kind == "text/tab-separated-values" or name.endswith(".tsv"):
        guess.update(format="tsv", text=text)
    return guess


def _new_unit(name: str, sidc: str, **fields: Any) -> dict:
    """A unit as addUnit takes it, with no timeline yet."""
    return {
        "name": name,
        "sidc": sidc,
        "subUnits": [],
        "equipment": [],
        "personnel": [],
        "state": [],
        "_state": None,
        **fields,
    }


def _side_identity(store: ScenarioStore, parent_id: str) -> str:
    side, _group, _parents = store.unit_hierarchy(parent_id)
    return (side or {}).get("standardIdentity") or "3"


def import_spatial_illusions(
    store: ScenarioStore, orbat: dict, parent_id: str, use_fill_color: bool = True, expand_stacked: bool = True
) -> list[str]:
    """ImportSpatialIllusionsStep's onLoad: the hierarchy under ``parent_id`` with the
    parent side's identity, a stacked unit repeated ``stack`` times when expanded; the new
    units' ids, top ones first."""
    identity = _side_identity(store, parent_id)
    added: list[str] = []

    def add(node: dict, under: str) -> None:
        options = node.get("options") or {}
        fill = options.get("fillColor") if use_fill_color else None
        unit = _new_unit(
            options.get("uniqueDesignation", ""),
            set_sid(options.get("sidc") or "", identity),
            symbolOptions={} if fill is None else {"fillColor": fill},
            textAmplifiers={},
        )
        if options.get("reinforced"):
            unit["reinforcedStatus"] = REINFORCED_STATUSES.get(options["reinforced"], "None")
        if options.get("additionalInformation"):
            unit["textAmplifiers"]["additionalInformation"] = options["additionalInformation"]
        for _copy in range(_stack_count(options.get("stack")) if expand_stacked else 1):
            unit_id = store.add_unit(dict(unit, textAmplifiers=dict(unit["textAmplifiers"])), under)
            added.append(unit_id)
            for child in node.get("subOrganizations") or []:
                add(child, unit_id)

    with store.transaction("Import units"):
        add(orbat, parent_id)
    return added


def import_orbat_generator(store: ScenarioStore, rows: list, parent_id: str) -> list[str]:
    """ImportOrbatGeneratorStep's onLoad: rows of (SIDC, level, position, name, subtitle,
    colour) sorted by level and position as text, each under the unit whose key is "1"
    and its position, else the first one ("00"), else ``parent_id``."""
    identity = _side_identity(store, parent_id)
    items = sorted(
        ({"row": row, "key": f"{row[1]}{row[2]}"} for row in rows),
        key=lambda item: item["key"],
    )
    parents: dict[str, str] = {}
    added: list[str] = []
    with store.transaction("Import units"):
        for item in items:
            sidc, _level, position, name, subtitle, color = item["row"][:6]
            unit = _new_unit(name, set_sid(sidc, identity), description=subtitle, symbolOptions={"fillColor": color})
            under = parents.get(f"1{position}") or parents.get("00") or parent_id
            parents[item["key"]] = unit_id = store.add_unit(unit, under)
            added.append(unit_id)
    return added


# -- GeoJSON (ImportGeojsonStep, geojsonScenarioFeatures.ts) --------------------------------


def geojson_features(data: Any) -> list[dict] | None:
    """getGeoJSONFeatures: a collection's features, a lone feature, or None."""
    if isinstance(data, dict) and data.get("type") == "FeatureCollection" and isinstance(data.get("features"), list):
        return data["features"]
    if isinstance(data, dict) and data.get("type") == "Feature" and "geometry" in data:
        return [data]
    return None


def property_names(data: Any) -> list[str]:
    """getGeoJSONPropertyNames: every property name, in the order first met."""
    names: dict[str, None] = {}
    for feature in geojson_features(data) or []:
        if isinstance(feature.get("properties"), dict):
            names.update(dict.fromkeys(feature["properties"]))
    return list(names)


def likely_name_column(names: list[str]) -> str | None:
    """findLikelyNameColumn: "name" or "title", else one with "name" in it, else the first."""
    for name in names:
        if name.strip().lower() in ("name", "title"):
            return name
    return next((name for name in names if "name" in name.lower()), names[0] if names else None)


def likely_symbol_column(names: list[str]) -> str | None:
    """findLikelySymbolColumn: "symbol" or "sidc", else one with "symbol" in it, else the
    first."""
    for name in names:
        if name.strip().lower() in ("symbol", "sidc"):
            return name
    return next((name for name in names if "symbol" in name.lower()), names[0] if names else None)


def imported_name(raw: Any, fallback: str) -> str:
    """normalizeImportedName: text trimmed, anything else as JavaScript writes it."""
    if isinstance(raw, str):
        return raw.strip() or fallback
    return fallback if raw is None else _js_string(raw)


def feature_symbol(feature: dict, symbol_column: str | None) -> str:
    """The SIDC a point becomes a unit with: its symbol column's text, or a friendly
    unknown unit."""
    raw = (feature.get("properties") or {}).get(symbol_column) if symbol_column else None
    return (raw.strip() if isinstance(raw, str) else "") or "10031000000000000000"


def scenario_feature(
    feature: dict, layer_id: str, name_column: str | None = None, fallback: str = "New feature"
) -> dict | None:
    """convertGeoJSONFeatureToScenarioFeature: the feature's geometry, named from its
    name column, which leaves its properties; the rest become its user data."""
    geometry = feature.get("geometry")
    if not geometry:
        return None
    properties = dict(feature["properties"]) if isinstance(feature.get("properties"), dict) else {}
    column = name_column if name_column is not None else likely_name_column(list(properties))
    name = imported_name(properties.get(column) if column else None, fallback)
    if column:
        properties.pop(column, None)
    item = {
        "kind": "geometry",
        "_pid": layer_id,
        "name": name,
        "geometryMeta": {"geometryKind": geometry.get("type")},
        "geometry": geometry,
        "style": {},
    }
    if properties:
        item["userData"] = properties
    return item


def import_geojson_features(
    store: ScenarioStore, features: list[dict], layer_id: str, name_column: str | None
) -> list[str]:
    """loadAsFeatures: the chosen features on top of the layer."""
    items = [item for item in (scenario_feature(feature, layer_id, name_column) for feature in features) if item]
    with store.transaction("Import features"):
        added = [store.add_feature(item, layer_id) for item in items]
    return [feature_id for feature_id in added if feature_id]


def import_geojson_units(
    store: ScenarioStore, features: list[dict], parent_id: str, name_column: str | None, symbol_column: str | None
) -> list[str]:
    """loadAsUnits: the chosen points as units under ``parent_id`` where they stand, their
    symbols with the parent side's identity."""
    identity = _side_identity(store, parent_id)
    added = []
    with store.transaction("Import units"):
        for feature in features:
            properties = feature.get("properties") or {}
            unit = _new_unit(
                imported_name(properties.get(name_column) if name_column else None, "New unit"),
                set_sid(feature_symbol(feature, symbol_column), identity),
                location=(feature.get("geometry") or {}).get("coordinates"),
            )
            added.append(store.add_unit(unit, parent_id))
    return added


def import_geojson_tracks(
    store: ScenarioStore, features: list[dict], layer_id: str, units: dict[int, str], name_column: str | None
) -> tuple[int, int]:
    """loadAsUnitTracks: the chosen tracks and routes on top of the layer, and each one
    given to its unit (``units`` by the feature's index) as positions, from the current
    time or at the times its points carry; how many positions were added and how many
    route points skipped."""
    positions = skipped = 0
    now = store.state.current_time
    with store.transaction("Assign tracks"):
        for feature in features:
            item = scenario_feature(feature, layer_id, name_column)
            if item:
                store.add_feature(item, layer_id)
        for index, feature in enumerate(features):
            unit = store.state.unit_map.get(units.get(index))
            if unit is None or not is_assignable_track(feature):
                continue
            track = {"geometry": feature.get("geometry"), "userData": feature.get("properties") or {}}
            located = unit.get("location") or (unit.get("_state") or {}).get("location")
            states, missed = track_states(track, now, add_start_position=not located)
            skipped += missed
            for state in states:
                store.add_unit_state_entry(unit["id"], state, merge=True)
                positions += 1
    return positions, skipped


# -- KML (ImportKMLStep, src/importexport/kml) ----------------------------------------------


def kml_document(text: str) -> Any:
    """getKmlAsDom: the KML as a DOM, its elements named as written, as in a browser."""
    try:
        # Expat fetches no external entities and caps expansion, as for the other readers.
        return minidom.parseString(text.encode("utf-8"))  # noqa: S318  # nosec B318
    except ExpatError as error:
        raise ValueError(f"Could not parse KML: {error}") from error


def _folder_name(folder: Any) -> str:
    """getFolderName: the folder's name, or "Unnamed Folder", after its parent folders'."""
    names = folder.getElementsByTagName("name")
    current = (_dom_text(names[0]) if names else "") or "Unnamed Folder"
    parent = folder.parentNode
    if parent is not None and getattr(parent, "tagName", None) == "Folder":
        return f"{_folder_name(parent)} / {current}"
    return current


def _dom_text(node: Any) -> str:
    if node.nodeType in (node.TEXT_NODE, node.CDATA_SECTION_NODE):
        return node.data
    return "".join(_dom_text(child) for child in node.childNodes if child.nodeType != child.COMMENT_NODE)


def kml_folders(document: Any) -> list[tuple[Any, str]]:
    """getKmlFolders: every folder in the Document, in order, with its name."""
    documents = document.getElementsByTagName("Document")
    if not documents:
        return []
    return [(folder, _folder_name(folder)) for folder in documents[0].getElementsByTagName("Folder")]


def child_folders(folder: Any) -> list:
    """getAllChildFoldersFromElement: the folders inside a folder, at any depth."""
    return list(folder.getElementsByTagName("Folder"))


def kml_layer_url(document: Any, kept: set, pictures: dict[str, bytes]) -> str:
    """ImportKMLStep's onLoad: the KML without the folders not ``kept``, as a data URL the
    map layer reads. The web app points at a blob URL the browser forgets on reload, and
    finds a KMZ's pictures in a cache; here the pictures go inline so the layer keeps."""
    for folder, _name in kml_folders(document):
        if folder not in kept and folder.parentNode is not None:
            folder.parentNode.removeChild(folder)
    for href in document.getElementsByTagName("href"):
        target = _dom_text(href).strip()
        picture = pictures.get(target) or pictures.get(target.removeprefix("./"))
        if picture is not None:
            kind = mimetypes.guess_type(target)[0] or "image/png"
            for child in list(href.childNodes):
                href.removeChild(child)
            href.appendChild(document.createTextNode(f"data:{kind};base64,{base64.b64encode(picture).decode('ascii')}"))
    encoded = base64.b64encode(document.toxml(encoding="utf-8")).decode("ascii")
    return f"data:application/vnd.google-earth.kml+xml;base64,{encoded}"


def layer_name(file_name: str) -> str:
    """stripFileExtension."""
    stem, dot, _extension = file_name.rpartition(".")
    return stem if dot else file_name


def import_kml(store: ScenarioStore, url: str, name: str, extract_styles: bool, show_point_names: bool) -> str:
    """The KML map layer the import adds, on top of the stack."""
    return store.add_map_layer(
        {
            "type": "KMLLayer",
            "name": name,
            "url": url,
            "extractStyles": extract_styles,
            "showPointNames": show_point_names,
        }
    )


# -- Images and MilX (ImportImageStep, ImportMilxStep) ----------------------------------------


def image_url(data: bytes, file_name: str) -> str:
    """The picture as a data URL, which the image map layer reads and the scenario keeps."""
    kind = mimetypes.guess_type(file_name)[0] or "image/png"
    return f"data:{kind};base64,{base64.b64encode(data).decode('ascii')}"


def import_image(store: ScenarioStore, url: str, name: str, placement: dict | None = None) -> str:
    """ImportImageStep's onLoad: the image as a map layer on top of the stack, where
    ``placement`` (imageCenter, imageScale, imageRotate) puts it."""
    return store.add_map_layer({"type": "ImageLayer", "name": name, "url": url, **(placement or {})})


def import_milx_units(store: ScenarioStore, features: list[dict], parent_id: str) -> list[str]:
    """ImportMilxStep's onLoad: the chosen point graphics as units under ``parent_id``
    where they stand, their converted symbols with the parent side's identity."""
    identity = _side_identity(store, parent_id)
    added = []
    with store.transaction("Import units"):
        for feature in features:
            converted = feature["properties"]["convertedProperties"]
            unit = _new_unit(
                converted.get("name") or "",
                set_sid(converted.get("sidc") or "", identity),
                location=feature["geometry"]["coordinates"],
                symbolOptions={"fillColor": converted["fillColor"]} if converted.get("fillColor") else {},
                textAmplifiers={key: converted[key] for key in MILX_AMPLIFIERS if key in converted},
            )
            if converted.get("reinforcedStatus"):
                unit["reinforcedStatus"] = converted["reinforcedStatus"]
            added.append(store.add_unit(unit, parent_id))
    return added
