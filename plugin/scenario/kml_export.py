"""The open scenario as KML, as the web app's Export scenario dialog writes it: useKmlExport
(src/importexport/export/kmlExport.ts) builds the folders, its tokml fork (src/extlib/tokml)
writes them. Pure Python, no QGIS.

The units with a position at the chosen time become placemarks in folders (one, one per
side, or sides with their groups nested), each naming a style after its symbol:
``sidc<SIDC>-<hash of its symbol options>``, which only KMZ defines. The feature layers
follow in a "Scenario features" folder. A time mode moves the units to an event's time, or
writes a folder of them for each chosen event.
"""

from __future__ import annotations

import io
import json
import math
import re
import zipfile
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

from plugin.scenario import projection
from plugin.scenario.control_measures import geojson_properties, is_control_measure, to_control_measure
from plugin.scenario.exports import _XML_ATTRIBUTE, _XML_TEXT, _js_number, _js_string, _json, _xml, feature_properties
from plugin.scenario.sidc import CUSTOM_SYMBOL_PREFIX, base_sidc

if TYPE_CHECKING:
    from plugin.scenario.store import ScenarioStore

#: The folder settings and time modes as the web app offers them.
FOLDER_MODES = (("one", "One folder"), ("side", "One per side"), ("sideGroup", "Side and groups (nested)"))
TIME_MODES = ("current", "event", "multiple")
#: tokml's folder meta tags, in the order it writes them.
_FOLDER_META = ("address", "description", "name", "open", "visibility", "phoneNumber")
#: A property JavaScript holds as undefined, which tokml writes as an empty value.
UNDEFINED = object()


def _int32(value: int) -> int:
    value &= 0xFFFFFFFF
    return value - 2**32 if value >= 2**31 else value


def _stable_stringify(value: Any) -> str:
    """stableStringify: JSON with every object's keys sorted."""
    if value is None:
        return "null"
    if isinstance(value, list):
        return "[" + ",".join(_stable_stringify(item) for item in value) + "]"
    if isinstance(value, dict):
        keys = sorted(value, key=lambda key: str(key).encode("utf-16-be"))
        return "{" + ",".join(f"{_json(str(key))}:{_stable_stringify(value[key])}" for key in keys) + "}"
    return _json(value)


def hash_object(value: Any) -> str:
    """hashObject: djb2 over stableStringify's text as JavaScript runs it, over UTF-16 code
    units with a 32-bit shift and the sum kept whole, then unsigned in hex."""
    units = _stable_stringify(value).encode("utf-16-le")
    code = 5381
    for index in range(0, len(units), 2):
        code = _int32(_int32(code) << 5) + code + int.from_bytes(units[index : index + 2], "little")
    return format(code % 2**32, "x")


def symbol_key(store: ScenarioStore, unit: dict, render_amplifiers: bool = False) -> tuple[str, str, dict]:
    """createRenderSymbolSettings: the style key, the SIDC now and the symbol options, with
    the text amplifiers when the icons draw them."""
    sidc = store.unit_sidc(unit)
    options = store.combined_symbol_options(unit["id"])
    if render_amplifiers:
        amplifiers = dict(unit.get("textAmplifiers") or {})
        # A destructuring default: only a missing designation falls back to the names.
        if "uniqueDesignation" in amplifiers:
            designation = amplifiers.pop("uniqueDesignation")
        else:
            designation = unit.get("shortName") or unit.get("name")
        options = {**options, "uniqueDesignation": designation, **amplifiers}
    return f"{sidc}-{hash_object(options)}", sidc, options


def _units_folder(store: ScenarioStore, units: Iterable[dict], name: Any, options: dict, symbols: dict) -> dict:
    """createUnitsFolder: the units as placemarks, named as the options say."""
    placemarks = []
    for unit in units:
        key, sidc, symbol_options = symbol_key(store, unit, options["render_amplifiers"])
        symbols[key] = (sidc, symbol_options, unit)
        label = (unit.get("shortName") or unit.get("name")) if options["use_short_name"] else unit.get("name")
        placemarks.append(
            {
                "type": "Feature",
                "properties": {"name": label, "description": unit.get("description"), "styleUrl": f"#sidc{key}"},
                "geometry": {"type": "Point", "coordinates": unit["_state"]["location"]},
            }
        )
    return {"meta": {"name": name}, "children": placemarks}


def _unit_folders(store: ScenarioStore, options: dict, symbols: dict) -> list[dict]:
    """writeFolders: a folder of every unit (not narrowed to the selection, as in the web
    app), a folder per side, or a folder per side holding its groups' folders and then its
    own units; empty folders left out but the one."""
    state = store.state
    selected = options["selected_units"]

    def shown(unit: dict) -> bool:
        return bool((unit.get("_state") or {}).get("location")) and (selected is None or unit["id"] in selected)

    def walk(unit_ids: Iterable[str]) -> list[dict]:
        return [unit for top in unit_ids for unit in store.walk_sub_units(top, include_parent=True) if shown(unit)]

    if options["folder_mode"] == "side":
        folders = []
        for side_id, side in state.side_map.items():
            units = [unit for unit, *_rest in store.walk_side(side_id) if shown(unit)]
            if units:
                folders.append(_units_folder(store, units, side.get("name"), options, symbols))
        return folders
    if options["folder_mode"] == "sideGroup":
        folders = []
        for side in state.side_map.values():
            children = []
            for group_id in side["groups"]:
                group = state.side_group_map.get(group_id)
                units = walk(group["subUnits"]) if group else []
                if units:
                    children.append(_units_folder(store, units, group.get("name"), options, symbols))
            units = walk(side["subUnits"])
            if units:
                children += _units_folder(store, units, "Root units", options, symbols)["children"]
            if children:
                folders.append({"meta": {"name": side.get("name")}, "children": children})
        return folders
    return [_units_folder(store, store.visible_units(), "Units", options, symbols)]


def _at(store: ScenarioStore, timestamp: int, write: Callable[[], None]) -> None:
    """``write`` with the scenario projected at ``timestamp``, then back at the current
    time. The web app moves its clock and back; this leaves the map and panels untold."""
    now = store.state.current_time
    projection.project(store.state, timestamp)
    try:
        write()
    finally:
        projection.project(store.state, now)


def kml_tree(
    store: ScenarioStore,
    *,
    include_units: bool = True,
    include_features: bool = False,
    use_short_name: bool = True,
    folder_mode: str = "side",
    selected_units: set | None = None,
    time_mode: str = "current",
    event_id: str | None = None,
    event_ids: Iterable[str] = (),
    render_amplifiers: bool = False,
    render_control_measure: Callable[[dict], dict | None] | None = None,
    control_measure_label_mode: str = "native",
) -> tuple[list[dict], dict, dict]:
    """createKMLString: the folders and placemarks, the symbols their styles name by key,
    (SIDC, symbol options, a unit with it), and the control measures' ``styles``,
    ``label_images`` and ``warnings``. ``selected_units`` narrows the units to those ids
    (the web app's "Include selected units only"); ``render_control_measure`` draws the
    control measures a feature export takes, their labels "native" or "rendered"."""
    state = store.state
    options = {
        "use_short_name": use_short_name,
        "folder_mode": folder_mode,
        "selected_units": selected_units,
        "render_amplifiers": render_amplifiers,
    }
    children: list[dict] = []
    symbols: dict = {}

    def write_into(target: list) -> Callable[[], None]:
        return lambda: target.extend(_unit_folders(store, options, symbols) if include_units else [])

    chosen = [each for each in state.events if each in set(event_ids)]
    if time_mode == "multiple" and chosen:
        for each in chosen:
            event = state.event_map[each]
            folder = {"meta": {"name": event.get("title") or "Event"}, "children": []}
            _at(store, event["startTime"], write_into(folder["children"]))
            children.append(folder)
    elif time_mode == "event" and event_id in state.event_map:
        _at(store, state.event_map[event_id]["startTime"], write_into(children))
    else:
        write_into(children)()
    extras: dict = {"styles": [], "label_images": [], "warnings": []}
    if include_features:
        measures = [
            state.layer_item_map[item_id]
            for layer_id in state.layer_stack
            if (state.layer_stack_map.get(layer_id) or {}).get("kind") == "overlay"
            for item_id in state.layer_stack_map[layer_id].get("items") or []
            if is_control_measure(state.layer_item_map.get(item_id))
        ]
        drawn = []
        if render_control_measure is not None:
            drawn, *parts = control_measures_kml(measures, render_control_measure, control_measure_label_mode)
            extras = dict(zip(("styles", "label_images", "warnings"), parts))
        layers = []
        for layer_id in state.layer_stack:
            layer = state.layer_stack_map.get(layer_id)
            if not layer or layer.get("kind") != "overlay":
                continue
            items = [
                state.layer_item_map[item_id] for item_id in layer.get("items") or [] if item_id in state.layer_item_map
            ]
            features = [
                # convertScenarioFeaturesToGeoJson puts an id first, undefined unless asked.
                {
                    "type": "Feature",
                    "properties": {"id": UNDEFINED, **feature_properties(item)},
                    "geometry": item.get("geometry"),
                }
                for item in items
                if item.get("kind", "geometry") == "geometry"
            ]
            own = {item["id"] for item in items if is_control_measure(item)}
            features += [feature for feature in drawn if feature["properties"]["cmId"] in own]
            layers.append({"meta": {"id": layer["id"], "name": layer.get("name")}, "children": features})
        children.append({"meta": {"name": "Scenario features"}, "children": layers})
    return children, symbols, extras


# -- control measures (controlMeasureKml) ---------------------------------------------------


def _css_rgba(value: Any) -> tuple[float, float, float, float] | None:
    """parseCssColor: #rgb, #rgba, #rrggbb, #rrggbbaa or rgb()/rgba(), alpha to 255."""
    if not value:
        return None
    color = str(value).strip()
    match = re.fullmatch(r"#([\da-f]{3,8})", color, re.IGNORECASE)
    if match:
        digits = match.group(1)
        expanded = "".join(digit * 2 for digit in digits) if len(digits) in (3, 4) else digits
        if len(expanded) in (6, 8):
            channels = [int(expanded[index : index + 2], 16) for index in range(0, len(expanded), 2)]
            return (*channels[:3], channels[3] if len(channels) == 4 else 255)
    match = re.fullmatch(
        r"rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)(?:\s*,\s*([\d.]+)\s*)?\)", color, re.IGNORECASE
    )
    if not match:
        return None
    red, green, blue = (float(match.group(index)) for index in (1, 2, 3))
    return red, green, blue, 255 if match.group(4) is None else float(match.group(4)) * 255


def _byte(value: float) -> str:
    return format(math.floor(max(0.0, min(255.0, value)) + 0.5), "02x")


def css_color_to_kml(value: Any) -> str | None:
    """cssColorToKml: KML's aabbggrr for a CSS colour, None for one it cannot read."""
    color = _css_rgba(value)
    if color is None:
        return None
    red, green, blue, alpha = color
    return f"{_byte(alpha)}{_byte(blue)}{_byte(green)}{_byte(red)}"


def _without_none(style: dict) -> dict:
    return {key: value for key, value in style.items() if value is not None}


def _native_style(geometry: dict, properties: dict) -> dict:
    """nativeKmlStyleForPart: a label's colour and scale over a hidden icon, else the
    line's colour and width (2, the map's) and the fill's."""
    style = properties.get("style") or {}
    if geometry.get("type") == "Point" and isinstance(properties.get("text"), str):
        size = properties.get("textSizePixels")
        return _without_none(
            {
                "id": "",
                "labelColor": css_color_to_kml(style.get("strokeColor")),
                "labelScale": max(0.1, size / 16) if size is not None else 1,
                "hideIcon": True,
            }
        )
    return _without_none(
        {
            "id": "",
            "lineColor": css_color_to_kml(style.get("strokeColor")),
            "lineWidth": style.get("strokeWidth") if style.get("strokeWidth") is not None else 2,
            "polyColor": css_color_to_kml(style.get("fillColor")),
            "polyFill": style.get("fillColor") is not None,
            "polyOutline": style.get("strokeColor") is not None,
        }
    )


def _rendered_label_image(properties: dict) -> dict:
    """renderedLabelImage: what a rendered label's picture shows."""
    style = properties.get("style") or {}
    image = {"text": properties.get("text") or "", "fontSize": properties.get("textSizePixels") or 14}
    for key in ("textStyle", "textJustify"):
        if properties.get(key):
            image[key] = properties[key]
    image.update(
        color=style.get("strokeColor") or "#000000",
        textBackground=properties.get("textBackground") is True,
        textHalo=properties.get("textHalo") is True,
        textHaloColor=properties.get("textHaloColor") or "#ffffff",
    )
    return image


def _rendered_label_style(path: str, properties: dict) -> dict:
    """renderedLabelStyle: the picture as the icon, turned as drawn (heading
    180 - rotation), held by its anchor's side, KML's own label hidden."""
    rotation = properties.get("rotation")
    heading = 0 if rotation is None else (180 - math.degrees(rotation)) % 360
    anchor = {"start": 0, "end": 1}.get(properties.get("textAnchor"), 0.5)
    return {
        "id": "",
        "iconHref": path,
        "iconHeading": heading,
        "xOffset": anchor,
        "yOffset": 0.5,
        "xUnits": "fraction",
        "yUnits": "fraction",
        "labelScale": 0,
    }


def _key(value: dict) -> str:
    return json.dumps(value, sort_keys=True)


def control_measures_kml(items: list, render: Callable[[dict], dict | None], label_mode: str = "native") -> tuple:
    """controlMeasuresToKml: each measure's drawn parts as placemarks with its bag, a
    shared style per look, and the pictures rendered labels need (KMZ only), with the
    web app's warnings for what KML cannot keep."""
    features, styles, label_images, warnings = [], [], [], []
    style_ids: dict[str, str] = {}
    image_paths: dict[str, str] = {}
    dash = pattern = ground = False
    for item in items:
        rendered = render(to_control_measure(item))
        if rendered is None:
            continue
        bag = geojson_properties(item)
        for part in rendered["features"]:
            geometry, properties = part["geometry"], part.get("properties") or {}
            label = geometry.get("type") == "Point" and isinstance(properties.get("text"), str)
            if label and label_mode == "rendered":
                image = _rendered_label_image(properties)
                path = image_paths.get(_key(image))
                if path is None:
                    path = f"icons/control-measure-labels/label-{len(label_images)}.png"
                    image_paths[_key(image)] = path
                    label_images.append({"path": path, **image})
                candidate = _rendered_label_style(path, properties)
                ground = ground or properties.get("textSizeMeters") is not None
            else:
                candidate = _native_style(geometry, properties)
            style_id = style_ids.get(_key(candidate))
            if style_id is None:
                style_id = f"cm-{len(style_ids)}"
                style_ids[_key(candidate)] = style_id
                styles.append({**candidate, "id": style_id})
            part_style = properties.get("style") or {}
            dash = dash or bool(part_style.get("strokeDash"))
            pattern = pattern or bool(part_style.get("fillPattern") and part_style["fillPattern"] != "solid")
            exported = dict(bag)
            if label and label_mode == "rendered":
                exported.pop("name", None)
            exported.update(cmId=item["id"], part=properties.get("part"), index=properties.get("index"))
            exported["styleUrl"] = f"#{style_id}"
            if label and label_mode != "rendered":
                exported["name"] = properties["text"]
            if label and label_mode == "rendered":
                exported["labelText"] = properties["text"]
            if properties.get("rotation") is not None:
                exported["labelRotation"] = properties["rotation"]
            if properties.get("textAnchor") is not None:
                exported["labelAnchor"] = properties["textAnchor"]
            features.append({"type": "Feature", "id": part.get("id"), "geometry": geometry, "properties": exported})
    if dash or pattern:
        lost = " and ".join(name for name, on in (("dash patterns", dash), ("fill patterns", pattern)) if on)
        warnings.append(
            f"KML does not define portable {lost}; affected control-measure parts use their resolved color and "
            "width as a solid fallback."
        )
    if ground:
        warnings.append(
            "KML point icons cannot retain meter-based label sizing across zoom levels; affected rendered labels "
            "use the 14px engine fallback."
        )
    return features, styles, label_images, warnings


# -- tokml ---------------------------------------------------------------------------------


def _kml_string(value: Any) -> str:
    """tokml's toString: text as it is, numbers and booleans as JavaScript writes them,
    objects as their JSON."""
    if isinstance(value, str):
        return value
    if isinstance(value, (bool, int, float)):
        return _js_string(value)
    if value is None or isinstance(value, (dict, list)):
        return _json(value)
    return ""


def _kml_value(value: Any) -> str:
    """An ExtendedData value: text as it is, anything else as its JSON, nothing for an
    undefined one."""
    if value is UNDEFINED:
        return ""
    return value if isinstance(value, str) else _json(value)


def _kml_id(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return ""
    return f' id="{_xml(_js_string(value), _XML_ATTRIBUTE)}"'


def _kml_coordinates(positions: list) -> str:
    return "<coordinates>" + "\n".join(f"{_js_number(p[0])},{_js_number(p[1])}" for p in positions) + "</coordinates>"


def _kml_geometry(geometry: dict) -> str:
    kind, coordinates = geometry.get("type"), geometry.get("coordinates")
    if kind == "Point":
        return f"<Point>{_kml_coordinates([coordinates])}</Point>"
    if kind == "LineString":
        return f"<LineString>{_kml_coordinates(coordinates)}</LineString>"
    if kind == "Polygon":
        outer, *inner = coordinates
        rings = "".join(
            f"\n<innerBoundaryIs>\n  <LinearRing>{_kml_coordinates(ring)}</LinearRing></innerBoundaryIs>"
            for ring in inner
        )
        return f"<Polygon>\n<outerBoundaryIs>\n  <LinearRing>{_kml_coordinates(outer)}</LinearRing></outerBoundaryIs>{rings}</Polygon>"
    if kind in ("MultiPoint", "MultiLineString", "MultiPolygon"):
        parts = "".join("\n" + _kml_geometry({"type": kind[5:], "coordinates": part}) for part in coordinates)
        return f"<MultiGeometry>{parts}</MultiGeometry>"
    if kind == "GeometryCollection":
        parts = "".join("\n" + _kml_geometry(part) for part in geometry.get("geometries") or [])
        return f"<MultiGeometry>{parts}</MultiGeometry>"
    return ""


def _kml_placemark(feature: dict) -> str:
    """convertFeature and propertiesToTags: name, description, style and visibility as
    tags, every other property as ExtendedData, then the geometry."""
    properties = dict(feature.get("properties") or {})
    name, description = properties.pop("name", None), properties.pop("description", None)
    style_url, visibility = properties.pop("styleUrl", None), properties.pop("visibility", UNDEFINED)
    tags = ""
    if name:
        tags += f"<name>{_xml(_kml_string(name), _XML_TEXT)}</name>"
    if description:
        if (
            isinstance(description, dict)
            and description.get("@type") == "html"
            and isinstance(description.get("value"), str)
        ):
            tags += (
                "<description><![CDATA[" + description["value"].replace("]]>", "]]]]><![CDATA[>") + "]]></description>"
            )
        else:
            tags += f"<description>{_xml(_kml_string(description), _XML_TEXT)}</description>"
    if style_url:
        tags += f"<styleUrl>{_xml(_kml_string(style_url), _XML_TEXT)}</styleUrl>"
    if visibility is not UNDEFINED:
        tags += f"<visibility>{'1' if visibility else '0'}</visibility>"
    data = "".join(
        f'\n  <Data name="{_xml(str(key), _XML_ATTRIBUTE)}"><value>{_xml(_kml_value(value), _XML_TEXT)}</value></Data>'
        for key, value in properties.items()
    )
    geometry = feature.get("geometry")
    shape = _kml_geometry(geometry) if geometry else ""
    return (
        f"\n<Placemark{_kml_id(feature.get('id'))}>\n{tags}<ExtendedData>{data}</ExtendedData>\n  {shape}</Placemark>"
    )


def _kml_folder(folder: dict) -> str:
    meta = folder["meta"]
    tags = "".join(
        f"<{key}>{_xml(_js_string(meta[key]), _XML_TEXT)}</{key}>" for key in _FOLDER_META if meta.get(key) is not None
    )
    children = "".join(_kml_child(child) for child in folder["children"])
    return f"\n<Folder{_kml_id(meta.get('id'))}>\n{tags}\n  {children}</Folder>"


def _kml_child(child: dict) -> str:
    return _kml_folder(child) if "children" in child else _kml_placemark(child)


def _kml_style(style: dict) -> str:
    """convertStyle: a unit symbol's style, named sidc<key>, with its icon, scale and hot
    spot, or another style by its id."""
    sidc = style.get("sidc")
    href = style.get("iconHref")
    if href is None and sidc:
        href = f"icons/{sidc}.png"
    icon_scale = 1 if style.get("iconScale") is None else style["iconScale"]
    label_scale = 1 if style.get("labelScale") is None else style["labelScale"]
    hide, heading = style.get("hideIcon", False), style.get("iconHeading")
    x_offset, y_offset = style.get("xOffset"), style.get("yOffset")
    has_offset = x_offset is not None and y_offset is not None
    parts = ""
    if hide or href is not None or icon_scale != 1 or heading is not None or has_offset:
        icon = f"<Icon><href>{_xml(href, _XML_TEXT)}</href></Icon>" if href else ""
        icon += "<scale>0</scale>" if hide else ""
        icon += f"<scale>{_js_number(icon_scale)}</scale>" if icon_scale != 1 else ""
        icon += f"<heading>{_js_number(heading)}</heading>" if heading is not None else ""
        if has_offset:
            units = (style.get("xUnits") or "insetPixels", style.get("yUnits") or "insetPixels")
            icon += (
                f'<hotSpot x="{_js_string(x_offset)}" y="{_js_string(y_offset)}" '
                f'xunits="{units[0]}" yunits="{units[1]}"></hotSpot>'
            )
        parts += f"<IconStyle>{icon}</IconStyle>"
    label_color = style.get("labelColor")
    if label_color is not None or label_scale != 1:
        color = f"<color>{label_color}</color>" if label_color else ""
        parts += (
            f"<LabelStyle>{color}{f'<scale>{_js_number(label_scale)}</scale>' if label_scale != 1 else ''}</LabelStyle>"
        )
    line_color, line_width = style.get("lineColor"), style.get("lineWidth")
    if line_color is not None or line_width is not None:
        color = f"<color>{line_color}</color>" if line_color else ""
        parts += f"<LineStyle>{color}{f'<width>{_js_number(line_width)}</width>' if line_width is not None else ''}</LineStyle>"
    poly_color, fill, outline = style.get("polyColor"), style.get("polyFill"), style.get("polyOutline")
    if poly_color is not None or fill is not None or outline is not None:
        color = f"<color>{poly_color}</color>" if poly_color else ""
        fill_tag = f"<fill>{'1' if fill else '0'}</fill>" if fill is not None else ""
        outline_tag = f"<outline>{'1' if outline else '0'}</outline>" if outline is not None else ""
        parts += f"<PolyStyle>{color}{fill_tag}{outline_tag}</PolyStyle>"
    identifier = style["id"] if style.get("id") is not None else f"sidc{sidc}"
    return f'<Style id="{_xml(identifier, _XML_ATTRIBUTE)}">{parts}</Style>'


def folders_to_kml(children: list[dict], styles: Iterable[dict] = (), list_style: str | None = None) -> str:
    """foldersToKML: the styles, the list style, the folders and placemarks."""
    body = "".join("\n" + _kml_style(style) for style in styles)
    if list_style:
        body += f'\n<Style id="{list_style}"><ListStyle><listItemType>{list_style}</listItemType></ListStyle></Style>'
    body += "".join(_kml_child(child) for child in children)
    if list_style:
        body += f"<styleUrl>#{list_style}</styleUrl>"
    return f'<kml xmlns="http://www.opengis.net/kml/2.2"><Document>{body}</Document></kml>'


def kml(store: ScenarioStore, *, use_radio_folder: bool = True, **options: Any) -> str:
    """generateKml: the tree (see kml_tree for the options) with no unit styles, as plain
    KML carries no icons, in a radio folder list unless told otherwise."""
    children, _symbols, extras = kml_tree(store, **{**options, "control_measure_label_mode": "native"})
    return folders_to_kml(children, extras["styles"], "radioFolder" if use_radio_folder else None)


def _custom_anchor(anchor: Any) -> tuple[float, float]:
    """normalizeCustomAnchor: a custom symbol's anchor as fractions from its top left, each
    kept within 0 and 1, the web app's 0.5, 0.68 for a missing one."""
    if not isinstance(anchor, (list, tuple)) or len(anchor) != 2:
        return 0.5, 0.68

    def fraction(value: Any, default: float) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            return default
        return max(0.0, min(1.0, float(value)))

    return fraction(anchor[0], 0.5), fraction(anchor[1], 0.68)


def custom_label(unit: dict) -> str:
    """What a custom icon's drawn label says: the unit's designation, short name or name."""
    return (
        (unit.get("textAmplifiers") or {}).get("uniqueDesignation") or unit.get("shortName") or unit.get("name") or ""
    )


def kmz(
    store: ScenarioStore,
    icon: Callable[[str, dict], tuple[bytes, float, float] | None],
    custom_icon: Callable[[dict, str | None], tuple[bytes, int, int, int, int] | None] | None = None,
    *,
    embed_icons: bool = True,
    draw_symbol_outline: bool = True,
    label_scale: float = 1,
    icon_scale: float = 1.5,
    use_radio_folder: bool = True,
    render_custom_icon_labels: bool = False,
    label_image: Callable[[dict], bytes | None] | None = None,
    **options: Any,
) -> tuple[bytes, list[str]]:
    """downloadAsKMZ: the KML with a style per symbol (its icon, scale and hot spot) and,
    with ``embed_icons``, the icons as icons/<key>.png beside doc.kml, and the warnings.

    ``icon`` draws one as milsymbol's asCanvas does, returning the PNG and the hot spot in
    from the right and down from the top; the web app's base options (no simple status
    modifier) and its white outline come first. ``custom_icon`` draws a custom symbol's
    picture, with the unit's label under it when given, returning the PNG, the canvas's
    width and the picture's width, height and left edge on it; a custom symbol it cannot
    draw, or one the scenario lacks, falls back to the icon of the SIDC inside it. With
    ``render_custom_icon_labels`` a custom icon carries the label, so its style hides
    Google Earth's own. As in the web app a style shared by several units takes the last
    unit's label.
    """
    children, symbols, extras = kml_tree(store, **options)
    outline = {"outlineWidth": 8, "outlineColor": "rgba(255,255,255,0.8)"} if draw_symbol_outline else {}
    files: dict[str, bytes] = {}
    hotspots: dict[str, tuple[float, float]] = {}
    warnings: list[str] = list(extras["warnings"])
    # A rendered control-measure label's picture, drawn by ``label_image``.
    for image in extras["label_images"]:
        png = label_image(image) if label_image else None
        if png is None:
            warnings.append(f'Control-measure label "{image["text"]}" could not be rendered as an image.')
        else:
            files[image["path"]] = png
    custom_keys = {key for key, (sidc, _options, _unit) in symbols.items() if sidc.startswith(CUSTOM_SYMBOL_PREFIX)}
    if embed_icons:
        for key, (sidc, symbol_options, unit) in symbols.items():
            if key in custom_keys:
                symbol_id = sidc[len(CUSTOM_SYMBOL_PREFIX) + 21 :]
                symbol = store.state.custom_symbol_map.get(symbol_id)
                drawn_custom = None
                if symbol is None:
                    warnings.append(f'Custom symbol "{symbol_id or "unknown"}" is missing; used SIDC fallback.')
                else:
                    label = custom_label(unit) if render_custom_icon_labels else ""
                    drawn_custom = custom_icon(symbol, label or None) if custom_icon else None
                    if drawn_custom is None:
                        warnings.append(
                            f'Custom symbol "{symbol.get("name")}" ({symbol.get("id")}) could not be embedded; '
                            "used SIDC fallback."
                        )
                if drawn_custom is not None:
                    png, canvas_width, icon_width, icon_height, icon_x = drawn_custom
                    anchor_x, anchor_y = _custom_anchor(symbol.get("anchor"))
                    files[f"icons/{key}.png"] = png
                    # Custom anchors run from the top left; KML's inset x from the right edge.
                    hotspots[key] = (canvas_width - (icon_x + icon_width * anchor_x), icon_height * anchor_y)
                    continue
            drawn = icon(base_sidc(sidc), {"simpleStatusModifier": False, **symbol_options, **outline})
            if drawn is None:
                warnings.append(f"The symbol {sidc} could not be drawn.")
                continue
            png, x, y = drawn
            files[f"icons/{key}.png"] = png
            hotspots[key] = (x, y)
    styles = [
        {
            "sidc": key,
            "labelScale": 0 if embed_icons and render_custom_icon_labels and key in custom_keys else label_scale,
            "iconScale": icon_scale,
            "xOffset": hotspots.get(key, (None, None))[0],
            "yOffset": hotspots.get(key, (None, None))[1],
        }
        for key in symbols
    ]
    styles = [*extras["styles"], *styles]
    files["doc.kml"] = folders_to_kml(children, styles, "radioFolder" if use_radio_folder else None).encode("utf-8")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as package:
        for name, data in files.items():
            package.writestr(name, data)
    return buffer.getvalue(), warnings
