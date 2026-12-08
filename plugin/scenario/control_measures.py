"""Control measures (tactical graphics) as ORBAT Mapper keeps them.

A control measure is a ``tacticalGraphic`` layer item: a kind from
@orbat-mapper/control-measures, its control points, options, text amplifiers and style,
kept in an overlay layer marked ``specialization: "controlMeasure"``. The library draws
it (plugin/resources/js/control-measures.js); this module is the web app's seam to it,
geo/controlMeasures.ts, scenariostore/tacticalGraphics.ts and
tacticalGraphicRenderPlan.ts. The identity colour and the planned dash are resolved when
a measure is drawn and never stored.
"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING, Callable, Iterable

if TYPE_CHECKING:
    from plugin.scenario.codec import ScenarioState

LAYER_SPECIALIZATION = "controlMeasure"
#: The layer a first control measure creates, and the one the Layers tab's button adds.
LAYER_NAME = "Control measures"
NEW_LAYER_NAME = "New control-measure layer"
MONOCHROME_COLOR = "#000000"
#: The dash a planned control measure gets when it has no dash of its own.
PLANNED_STROKE_DASH = [8, 6]
#: milsymbol's saturated ("Medium") affiliation colours, which identityColor reads for
#: strokes; the pastel Light ones are for symbol fills.
SATURATED_COLORS = {
    "Civilian": "rgb(128,0,128)",
    "Friend": "rgb(0,168,220)",
    "Hostile": "rgb(255,48,49)",
    "Neutral": "rgb(0,226,110)",
    "Unknown": "rgb(255,255,0)",
    "Suspect": "rgb(255, 217, 107)",
}
#: milsymbol's standard identity digits, 5 in the Suspect colour as 2525E has it.
AFFILIATION_BY_SID = {
    "0": "Unknown",
    "1": "Unknown",
    "2": "Friend",
    "3": "Friend",
    "4": "Neutral",
    "5": "Suspect",
    "6": "Hostile",
}
#: This project's Custom 1 identity; Custom 2 reads the Hostile colour.
CUSTOM1_COLOR = "rgb(170, 176, 116)"
#: The item fields the library sees, each of which a timed state entry may patch.
PROJECTION_FIELDS = (
    "graphicKind",
    "controlPoints",
    "options",
    "textAmplifiers",
    "amplifierPlacements",
    "style",
    "standardIdentity",
    "colorMode",
    "status",
)


#: Keys a control measure's exported bag keeps for itself, which its user data cannot
#: shadow (RESERVED_TACTICAL_GRAPHIC_USERDATA_KEYS).
RESERVED_GEOJSON_KEYS = frozenset(
    {
        *PROJECTION_FIELDS,
        "name",
        "description",
        "externalUrl",
        "locked",
        "isHidden",
        "visibleFromT",
        "visibleUntilT",
        "id",
        "cmId",
        "part",
        "index",
    }
)


def identity_color(sid: str | None) -> str:
    """identityColor: the saturated colour of a standard identity, Unknown's for anything
    unrecognised."""
    if sid == "7":
        return CUSTOM1_COLOR
    if sid == "8":
        return SATURATED_COLORS["Hostile"]
    return SATURATED_COLORS[AFFILIATION_BY_SID.get(sid or "0", "Unknown")]


def is_control_measure(item: dict | None) -> bool:
    return (item or {}).get("kind") == "tacticalGraphic"


def is_point_symbol(item: dict | None) -> bool:
    """A ``pointSymbol`` layer item: a single-point military symbol drawn by milsymbol,
    one of the symbol set 25 control measures the library does not generate."""
    return (item or {}).get("kind") == "pointSymbol"


def belongs_in_control_measure_layer(item: dict | None) -> bool:
    """isControlMeasureLayerItemKind: such an item goes only into a control-measure
    layer, and a control-measure layer takes nothing else."""
    return is_control_measure(item) or is_point_symbol(item)


def is_control_measure_layer(layer: dict | None) -> bool:
    return (layer or {}).get("specialization") == LAYER_SPECIALIZATION


#: What a point symbol is drawn with when it sets no size: on screen, like a unit's.
DEFAULT_POINT_SYMBOL_SIZE = {"value": 30, "unit": "pixels"}
_POINT_SYMBOL_FIELDS = ("sidc", "position", "rotation", "size", "textAmplifiers")


def point_symbols(state: ScenarioState) -> list[dict]:
    """The point symbols to draw, the lowest first, as toPointSymbol hands them to the
    renderer: each field from the timed state when it carries it, else the item's own.
    Hidden layers and items are left out, and those outside their time window."""
    shown = []
    for layer_id in reversed(state.layer_stack):
        layer = state.layer_stack_map.get(layer_id) or {}
        if layer.get("kind") != "overlay" or layer.get("isHidden") or layer.get("_hidden"):
            continue
        for item_id in layer.get("items") or []:
            item = state.layer_item_map.get(item_id)
            if not is_point_symbol(item) or item.get("isHidden") or item.get("_hidden"):
                continue
            current = item.get("_state") or {}
            symbol = {
                field: current[field] if current.get(field) is not None else item.get(field)
                for field in _POINT_SYMBOL_FIELDS
            }
            if not symbol.get("sidc") or not symbol.get("position"):
                continue
            shown.append(
                {
                    **symbol,
                    "id": item["id"],
                    "rotation": symbol.get("rotation") or 0,
                    "size": symbol.get("size") or DEFAULT_POINT_SYMBOL_SIZE,
                }
            )
    return shown


def point_symbol_pixels(size: dict, resolution: float) -> float:
    """effectivePointSymbolPixelSize: a screen size as it is; a ground size at
    ``resolution`` metres per pixel, held between its own pixel bounds."""
    value = float(size.get("value") or DEFAULT_POINT_SYMBOL_SIZE["value"])
    if size.get("unit") != "meters" or resolution <= 0:
        return value
    low, high = size.get("minPixels"), size.get("maxPixels")
    pixels = value / resolution
    if isinstance(high, (int, float)) and high > 0:
        pixels = min(high, pixels)
    if isinstance(low, (int, float)) and low > 0:
        pixels = max(low, pixels)
    return pixels


#: The floor on screen for a ground-sized symbol, so it stays legible zoomed far out.
MIN_GROUND_SIZE_PX = 12


def resized_point_symbol(size: dict, value: float) -> dict:
    """resizePointSymbolSize: ``size`` with a new value in its own unit. A ground size's
    pixel bounds scale with it, so they go on limiting zooming rather than the resize."""
    if size.get("unit") != "meters":
        return {"value": value, "unit": "pixels"}
    resized = {**size, "value": value}
    scale = value / size["value"] if size.get("value") else 0
    if scale > 0:
        for bound in ("minPixels", "maxPixels"):
            if bound in size:
                resized[bound] = size[bound] * scale
    return resized


def converted_point_symbol(size: dict, unit: str, resolution: float) -> dict:
    """convertPointSymbolSize: ``size`` in the other unit, looking the same at
    ``resolution`` metres per pixel as it does now. A ground size reads at most that
    many pixels and at least the floor."""
    if (size.get("unit") or "pixels") == unit:
        return size

    def rounded(value: float) -> float:
        return round(value) if value >= 10 else round(value * 10) / 10

    pixels = rounded(point_symbol_pixels(size, resolution))
    if unit == "pixels":
        return {"value": pixels, "unit": "pixels"}
    return {
        "value": rounded(pixels * resolution),
        "unit": "meters",
        "minPixels": min(MIN_GROUND_SIZE_PX, pixels),
        "maxPixels": pixels,
    }


def projection_inputs(item: dict) -> dict:
    """resolveProjectionInputs: the item's fields with its projected timed state on top."""
    current = item.get("_state") or {}
    return {field: current[field] if field in current else item.get(field) for field in PROJECTION_FIELDS}


def resolved_color(inputs: dict) -> str:
    """An authored colour wins; otherwise black when monochrome, else the identity's."""
    style = inputs.get("style") or {}
    if style.get("color") is not None:
        return style["color"]
    if inputs.get("colorMode") == "monochrome":
        return MONOCHROME_COLOR
    return identity_color(inputs.get("standardIdentity"))


def resolved_stroke_dash(inputs: dict) -> list:
    style = inputs.get("style") or {}
    if style.get("strokeDash") is not None:
        return list(style["strokeDash"])
    return list(PLANNED_STROKE_DASH) if inputs.get("status") == "planned" else []


def resolved_style(inputs: dict) -> dict:
    return {**(inputs.get("style") or {}), "color": resolved_color(inputs), "strokeDash": resolved_stroke_dash(inputs)}


def to_control_measure(item: dict) -> dict:
    """toControlMeasure: what the library renders, detached from the store."""
    inputs = projection_inputs(item)
    measure = {
        "id": item["id"],
        "kind": inputs["graphicKind"],
        "controlPoints": inputs.get("controlPoints") or [],
        "style": resolved_style(inputs),
    }
    for field in ("options", "textAmplifiers", "amplifierPlacements"):
        if inputs.get(field) is not None:
            measure[field] = inputs[field]
    return copy.deepcopy(measure)


def drawn_signature(item: dict) -> list:
    """What to_control_measure would hand the library, for comparing with last time: the
    same values, not copied."""
    inputs = projection_inputs(item)
    return [
        item["id"],
        inputs["graphicKind"],
        inputs.get("controlPoints"),
        resolved_style(inputs),
        inputs.get("options"),
        inputs.get("textAmplifiers"),
        inputs.get("amplifierPlacements"),
    ]


def control_points(item: dict) -> list:
    return projection_inputs(item).get("controlPoints") or []


def label(item: dict, catalog: dict) -> str:
    """getControlMeasureLabel: its name, else its kind's name, else the raw kind."""
    if item.get("name"):
        return item["name"]
    kind = item.get("graphicKind")
    return (catalog.get(kind) or {}).get("name") or str(kind or "")


def render_plan(state: ScenarioState, supported: Iterable[str]) -> tuple[list[dict], list[str]]:
    """buildTacticalGraphicRenderPlan: the control measures to draw, the lowest first,
    and the ids of those whose kind this library does not know. Hidden layers and items
    are left out, and those outside their time window. The web app counts the stack's
    first layer as the topmost for control measures, so the stack is walked from its
    end; a layer's items keep their order."""
    supported = set(supported)
    graphics, unsupported, seen = [], [], set()
    for layer_id in reversed(state.layer_stack):
        layer = state.layer_stack_map.get(layer_id) or {}
        if layer.get("kind") != "overlay" or layer.get("isHidden") or layer.get("_hidden"):
            continue
        for item_id in layer.get("items") or []:
            item = state.layer_item_map.get(item_id)
            if not is_control_measure(item) or item.get("isHidden") or item.get("_hidden"):
                continue
            if item.get("graphicKind") not in supported:
                unsupported.append(item_id)
            elif item_id not in seen:
                seen.add(item_id)
                graphics.append(item)
    return graphics, unsupported


def every_form(state: ScenarioState, supported: Iterable[str]) -> Iterable[dict]:
    """Each control measure as the library is handed it at any time of the scenario
    (to_control_measure): as authored and, for one with timed changes, as each change
    leaves it. For rendering them ahead of the clock."""
    from plugin.scenario.projection import _project_item_state

    supported = set(supported)
    for item in list(state.layer_item_map.values()):
        if not is_control_measure(item) or item.get("graphicKind") not in supported:
            continue
        times = [None, *(entry["t"] for entry in item.get("state") or [])]
        for moment in times:
            projected = {} if moment is None else _project_item_state(item, moment)
            yield to_control_measure({**item, "_state": projected})


def load_warnings(state: ScenarioState, supported: Iterable[str]) -> list[str]:
    """What the web app warns about on its console when a scenario loads: control
    measures of kinds this library does not know, in one message for the whole scenario,
    and each layer holding items of the wrong sort for it."""
    supported = set(supported)
    warnings, counts = [], {}
    for layer_id in state.layer_stack:
        layer = state.layer_stack_map.get(layer_id) or {}
        if layer.get("kind") != "overlay":
            continue
        items = [state.layer_item_map.get(item_id) or {} for item_id in layer.get("items") or []]
        for item in items:
            if is_control_measure(item) and item.get("graphicKind") not in supported:
                kind = str(item.get("graphicKind") or "unknown")
                counts[kind] = counts.get(kind, 0) + 1
        mismatched = sum(
            1 for item in items if belongs_in_control_measure_layer(item) != is_control_measure_layer(layer)
        )
        if mismatched:
            warnings.append(
                f'Layer "{layer.get("name")}" ({layer_id}) contains {mismatched} mismatched items for its '
                "specialization. They were preserved but the editor will not author more mixed content."
            )
    if counts:
        summary = ", ".join(f"{kind}={count}" for kind, count in counts.items())
        warnings.insert(
            0,
            f'Unsupported control measure kinds in scenario "{state.id}": {summary}. '
            "They are kept in the scenario but will not be drawn.",
        )
    return warnings


def geojson_properties(item: dict) -> dict:
    """toTacticalGraphicGeoJsonProperties: what makes an exported measure rebuildable, its
    authoring fields as they are at the current time, not the style they resolve to."""
    inputs = projection_inputs(item)
    properties = {
        "graphicKind": inputs["graphicKind"],
        "controlPoints": [list(point) for point in inputs.get("controlPoints") or []],
    }
    for key in ("options", "textAmplifiers", "amplifierPlacements", "style", "standardIdentity", "colorMode", "status"):
        if inputs.get(key) is not None:
            properties[key] = inputs[key]
    for key in ("name", "description", "externalUrl", "locked", "isHidden", "visibleFromT", "visibleUntilT"):
        if item.get(key) is not None:
            properties[key] = item[key]
    for key, value in (item.get("userData") or {}).items():
        if key not in RESERVED_GEOJSON_KEYS and value is not None:
            properties[key] = value
    return properties


def geojson_features(
    item: dict,
    render: Callable[[dict], dict | None],
    include_id: bool = False,
    include_id_in_properties: bool = False,
    include_labels: bool = False,
) -> list:
    """controlMeasureToGeoJsonFeatures: the measure's drawn parts, each with its bag and
    ``cmId``, ``part`` and ``index``; the generated labels only when asked. ``render``
    draws a measure, or gives None for a kind the library does not know."""
    rendered = render(to_control_measure(item)) if is_control_measure(item) else None
    if rendered is None:
        return []
    bag = geojson_properties(item)
    features = []
    for part in rendered["features"]:
        properties = part.get("properties") or {}
        if not include_labels and "labelPlacementKey" in properties:
            continue
        feature: dict = {"type": "Feature"}
        if include_id:
            feature["id"] = part.get("id")
        feature["properties"] = {
            **({"id": part.get("id")} if include_id_in_properties else {}),
            **bag,
            "cmId": item["id"],
            "part": properties.get("part"),
            "index": properties.get("index"),
        }
        feature["geometry"] = part["geometry"]
        features.append(feature)
    return features
