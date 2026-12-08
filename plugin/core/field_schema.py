"""Canonical field schema for military symbol layers — the single source of truth.

Every module that names a layer field imports it from here.

Naming tiers
------------
The canonical field names are chosen for interoperability with
`ORBAT Mapper <https://orbat-mapper.app>`_ and the milsymbol library:

* **ORBAT-Mapper-native** where ORBAT Mapper has the concept:
  ``sidc``, ``name``, ``shortName``, ``description``, ``externalUrl``.
* **milsymbol-native** for anything that is a milsymbol option / APP-6 text
  amplifier: ``uniqueDesignation``, ``higherFormation``, ``additionalInformation``,
  ``staffComments``, ``specialHeadquarters``, ``altitudeDepth``,
  ``combatEffectiveness``, ``direction``, ``speed``, ``platformType``, ``type``,
  ``quantity``, ``reinforcedReduced``, ``colorMode``, ``fillColor``, ``size``.
  These names round-trip verbatim through ORBAT Mapper's GeoJSON import/export
  (its ``textAmplifiers`` / ``symbolOptions`` vocabulary is milsymbol's).
* **``so_``-prefixed** for plugin-internal state that no external tool models:
  the SIDC decomposition combos (``so_symbol_set`` … ``so_status``), the cache
  pointer (``so_symbol_hash``), the embedded SVG (``so_symbol_svg``) and the
  creation stamp (``so_created_at``). The prefix guarantees the names never
  collide with ORBAT Mapper's reserved GeoJSON property keys, so they survive a
  round trip through its ``userData`` passthrough.

Legacy names
------------
Layers created by earlier plugin versions use Title Case names with spaces
("Symbol Set", "Reinforced/Reduced", "Altitude / Depth"). Every legacy name is
registered as an alias of its canonical field; :func:`canonical_key` resolves
them and :func:`get_attr` reads attribute dicts tolerantly.

This module is importable without QGIS — the QGIS-facing helpers
(:func:`build_qgs_fields`, :func:`missing_fields`, :func:`apply_field_aliases`)
import qgis lazily so the pure-mapping parts can be exercised headlessly.
"""

import contextlib
from typing import Any, Dict, Mapping, NamedTuple, Optional, Tuple

# Field type tags (kept abstract so this module imports without QGIS).
STRING = "string"
INT = "int"
DOUBLE = "double"
DATETIME = "datetime"


class FieldSpec(NamedTuple):
    """One canonical layer field."""

    name: str  # canonical on-layer field name
    ftype: str  # STRING | INT | DOUBLE
    length: int  # for STRING; -1 = unlimited, 0 = n/a
    label: str  # human-readable alias shown in attribute forms
    aliases: Tuple[str, ...] = ()  # legacy / foreign names that resolve to this field


# ---------------------------------------------------------------------------
# The canonical schema
# ---------------------------------------------------------------------------

#: Core military symbol fields, in display order. This replaces the historical
#: 30-field Title Case schema.
MILITARY_FIELDS: Tuple[FieldSpec, ...] = (
    # -- identity & wire vocabulary (ORBAT Mapper / milsymbol names) --------
    FieldSpec("sidc", STRING, 64, "SIDC", ("SIDC",)),
    FieldSpec("name", STRING, 100, "Name", ("Unit Name", "Unit_Name", "UnitName")),
    FieldSpec("shortName", STRING, 50, "Short name", ("Short Name", "short_name")),
    # description/externalUrl are free text in the wire format — ORBAT Mapper
    # writes whole paragraphs into description. A declared limit makes the
    # provider reject the entire feature ("String of length 263 exceeds maximum
    # field length (254)"), losing the unit, so both are unlimited text.
    FieldSpec("description", STRING, -1, "Description", ("Description",)),
    FieldSpec("externalUrl", STRING, -1, "External URL", ("External URL", "external_url", "url")),
    FieldSpec(
        "uniqueDesignation",
        STRING,
        100,
        "Unique designation",
        ("Unique Designation", "Unique_Designation", "UniqueDesignation"),
    ),
    FieldSpec("higherFormation", STRING, 100, "Higher formation", ("Higher Formation", "Higher_Formation")),
    FieldSpec(
        "additionalInformation",
        STRING,
        200,
        "Additional information",
        ("Additional Information", "Additional_Information"),
    ),
    FieldSpec("staffComments", STRING, 200, "Staff comments", ("Staff Comments", "Staff_Comments")),
    FieldSpec("specialHeadquarters", STRING, 100, "Special headquarters", ("Special Headquarters",)),
    FieldSpec(
        "altitudeDepth",
        STRING,
        50,
        "Altitude / depth",
        ("Altitude / Depth", "Altitude/Depth", "Altitude_Depth"),
    ),
    FieldSpec("combatEffectiveness", STRING, 50, "Combat effectiveness", ("Combat Effectiveness",)),
    FieldSpec("direction", DOUBLE, 0, "Direction", ("Direction",)),
    FieldSpec("speed", STRING, 50, "Speed", ("Speed",)),
    FieldSpec("platformType", STRING, 100, "Platform type", ("Platform Type", "Platform_Type")),
    FieldSpec("type", STRING, 100, "Type", ("Type",)),
    FieldSpec("quantity", INT, 0, "Quantity", ("Quantity",)),
    FieldSpec(
        "reinforcedReduced",
        STRING,
        20,
        "Reinforced / reduced",
        ("Reinforced/Reduced", "Reinforced_Reduced"),
    ),
    FieldSpec("colorMode", STRING, 20, "Color mode", ("Color Mode", "Color_Mode")),
    FieldSpec("fillColor", STRING, 20, "Fill color", ("Fill Color",)),
    FieldSpec("size", INT, 0, "Symbol size", ("Symbol Size", "Symbol_Size")),
    # -- plugin-internal SIDC decomposition (so_ prefix) --------------------
    FieldSpec("so_symbol_set", STRING, 50, "Symbol set", ("Symbol Set", "Symbol_Set")),
    FieldSpec("so_affiliation", STRING, 50, "Affiliation", ("Affiliation",)),
    FieldSpec("so_main_icon", STRING, 100, "Main icon", ("Main Icon", "Main_Icon")),
    FieldSpec("so_main_icon_code", STRING, 6, "Main icon code", ("Main Icon Code", "Main_Icon_Code")),
    FieldSpec("so_modifier_1", STRING, 100, "Modifier 1", ("Modifier 1", "Modifier_1")),
    FieldSpec("so_modifier_1_code", STRING, 2, "Modifier 1 code", ("Modifier 1 Code", "Modifier_1_Code")),
    FieldSpec("so_modifier_2", STRING, 100, "Modifier 2", ("Modifier 2", "Modifier_2")),
    FieldSpec("so_modifier_2_code", STRING, 2, "Modifier 2 code", ("Modifier 2 Code", "Modifier_2_Code")),
    FieldSpec("so_echelon", STRING, 50, "Echelon", ("Echelon",)),
    FieldSpec("so_hq_type", STRING, 50, "Headquarters type", ("Headquarters Type", "Headquarters_Type")),
    FieldSpec("so_status", STRING, 50, "Status", ("Status",)),
    # -- plugin-internal display / cache state ------------------------------
    # Map-marker rotation in degrees (ORBAT Mapper's State.symbolRotation);
    # bound to the renderer's angle property, stepped by timeline playback.
    FieldSpec("so_symbol_rotation", DOUBLE, 0, "Symbol rotation", ("symbolRotation",)),
    # Render-size compensation. milsymbol grows the SVG canvas to fit text
    # amplifiers while the frame keeps its natural size; QGIS scales the whole
    # SVG to the marker size, which would shrink the frame. This is
    # canvas_width / amplifier_free_canvas_width, so
    # `size * so_size_scale` renders the frame at `size` regardless of
    # amplifiers. 1.0 (or absent) means "no amplifiers, no compensation".
    FieldSpec("so_size_scale", DOUBLE, 0, "Render size scale", ()),
    FieldSpec("so_symbol_hash", STRING, 32, "Symbol hash", ("Symbol Hash", "Symbol_Hash", "symbol_hash")),
    # Misleadingly called "Symbol Path" historically: holds "base64:<b64 SVG>",
    # which QGIS's QgsSvgCache resolves natively. Unlimited length.
    FieldSpec("so_symbol_svg", STRING, -1, "Symbol SVG", ("Symbol Path", "Symbol_Path", "symbol_path")),
    FieldSpec("so_created_at", STRING, 30, "Created at", ("Timestamp",)),
)

#: ORBAT hierarchy / identity fields (added by default alongside the military
#: fields; auto-filled in "simple" ORBAT mode, edited by the tree UI in
#: "advanced" mode).
IDENTITY_FIELDS: Tuple[FieldSpec, ...] = (
    FieldSpec("unit_id", STRING, 36, "Unit ID", ("Unit ID", "unitId")),
    FieldSpec("parent_id", STRING, 36, "Parent unit ID", ("Parent ID", "parentId")),
    FieldSpec("side", STRING, 100, "Side", ("Side", "side_name", "sideName")),
    FieldSpec("side_group", STRING, 100, "Side group", ("Side Group", "sideGroup")),
    # Opaque JSON residual: every ORBAT Mapper Unit key the plugin does not
    # model (state timeline, equipment, personnel, supplies, rangeRings, media,
    # …) is preserved here so a round trip loses nothing.
    FieldSpec("so_orbat_extra", STRING, -1, "ORBAT extra (JSON)", ()),
)

#: Optional milsymbol text amplifiers / options beyond the core schema. Not
#: created by default; the importer adds them on demand when the incoming data
#: carries them, and the option builder reads them whenever present.
EXTENDED_AMPLIFIER_FIELDS: Tuple[FieldSpec, ...] = (
    FieldSpec("dtg", STRING, 50, "Date-time group (DTG)", ("DTG",)),
    FieldSpec("location", STRING, 50, "Location label", ()),
    FieldSpec("evaluationRating", STRING, 10, "Evaluation rating", ()),
    FieldSpec("signatureEquipment", STRING, 30, "Signature equipment", ()),
    FieldSpec("iffSif", STRING, 50, "IFF/SIF", ()),
    FieldSpec("country", STRING, 20, "Country", ("Country",)),
    FieldSpec("equipmentTeardownTime", STRING, 20, "Equipment teardown time", ()),
    FieldSpec("commonIdentifier", STRING, 50, "Common identifier", ()),
    FieldSpec("headquartersElement", STRING, 20, "Headquarters element", ()),
    FieldSpec("guardedUnit", STRING, 50, "Guarded unit", ()),
    FieldSpec("specialDesignator", STRING, 20, "Special designator", ()),
    FieldSpec("sigint", STRING, 20, "SIGINT", ()),
    FieldSpec("hostile", STRING, 20, "Hostile (ENY)", ()),
    FieldSpec("engagementBar", STRING, 30, "Engagement bar", ()),
    FieldSpec("outlineColor", STRING, 20, "Outline color", ("Outline Color",)),
    FieldSpec("outlineWidth", DOUBLE, 0, "Outline width", ("Outline Width",)),
    FieldSpec("infoBackground", STRING, 20, "Info background color", ("Info Background Color",)),
    FieldSpec("infoColor", STRING, 20, "Info text color", ("Info Text Color",)),
)

#: Everything, for lookup purposes.
ALL_FIELDS: Tuple[FieldSpec, ...] = MILITARY_FIELDS + IDENTITY_FIELDS + EXTENDED_AMPLIFIER_FIELDS

#: The default layer schema (what new symbol layers get).
DEFAULT_FIELDS: Tuple[FieldSpec, ...] = MILITARY_FIELDS + IDENTITY_FIELDS


#: milsymbol text-amplifier / option names that map 1:1 from a canonical field
#: of the same name into `new ms.Symbol(sidc, options)`.
MILSYMBOL_OPTION_FIELDS: Tuple[str, ...] = (
    "uniqueDesignation",
    "higherFormation",
    "additionalInformation",
    "staffComments",
    "specialHeadquarters",
    "altitudeDepth",
    "combatEffectiveness",
    "speed",
    "platformType",
    "type",
    "dtg",
    "location",
    "evaluationRating",
    "signatureEquipment",
    "iffSif",
    "country",
    "equipmentTeardownTime",
    "commonIdentifier",
    "headquartersElement",
    "guardedUnit",
    "specialDesignator",
    "sigint",
    "hostile",
    "engagementBar",
)

#: milsymbol option keys that draw *outside* the frame (text amplifiers, the
#: direction-of-movement arrow, the reinforced/reduced marker). Stripping these
#: yields the "amplifier-free" symbol whose canvas is the render-size
#: reference — see ``so_size_scale``. Options that shape the frame or icon
#: itself (size, echelon, fill, colorMode, fillColor, outline*, info*) are
#: deliberately NOT here: they must be present in the reference too.
AMPLIFIER_OPTION_KEYS: Tuple[str, ...] = MILSYMBOL_OPTION_FIELDS + (
    "direction",
    "quantity",
    "reinforcedReduced",
)


# ---------------------------------------------------------------------------
# Value maps (SIDC code tables) — moved verbatim from symbol_generator_core
# ---------------------------------------------------------------------------

#: Affiliation display value -> SIDC context+identity digits (positions 2-4).
#: The texts are character-for-character ORBAT Mapper's standardIdentityValues.
AFFILIATION_TO_CODE: Dict[str, str] = {
    "Pending": "00",
    "Unknown": "01",
    "Assumed Friend": "02",
    "Friend": "03",
    "Neutral": "04",
    "Suspect/Joker": "05",
    "Hostile/Faker": "06",
}
# ---------------------------------------------------------------------------
# Custom standard identities (ORBAT Mapper's Custom 1 / Custom 2)
# ---------------------------------------------------------------------------

#: milsymbol's own colour tables, mirrored here so a custom identity can be
#: resolved without a round trip through the JS engine. Read from the vendored
#: milsymbol 3.0.2 bundle (``ms.getColorMode("Light")`` / ``"FrameColor"``).
MILSYMBOL_LIGHT_COLORS: Dict[str, str] = {
    "Civilian": "rgb(255,161,255)",
    "Friend": "rgb(128,224,255)",
    "Hostile": "rgb(255,128,128)",
    "Neutral": "rgb(170,255,170)",
    "Unknown": "rgb(255,255,128)",
    "Suspect": "rgb(255, 229, 153)",
}
MILSYMBOL_FRAME_COLORS: Dict[str, str] = {
    "Civilian": "rgb(255,0,255)",
    "Friend": "rgb(0, 255, 255)",
    "Hostile": "rgb(255, 0, 0)",
    "Neutral": "rgb(0, 255, 0)",
    "Unknown": "rgb(255, 255, 0)",
    "Suspect": "rbg(255, 188, 1)",
}

#: ORBAT Mapper's Custom 1 palette (``milsymbwrapper.ts``). The fill is
#: ``#aab074`` — the same olive its "Olive" preset uses.
CUSTOM1_FILL_COLOR = "rgb(170, 176, 116)"
CUSTOM1_FRAME_COLOR = "rgb(65, 70, 22)"


def resolve_standard_identity(sidc: str) -> Tuple[str, Dict[str, Any]]:
    """Resolve ORBAT Mapper's custom identities into a drawable SIDC + options.

    Digits 7 and 8 are not standard identities milsymbol knows; ORBAT Mapper
    draws them as Friend (3) with a recoloured palette
    (``milsymbwrapper.ts:70-105``) — Custom 1 in its olive, Custom 2 in Friend
    shape with Hostile colours. Without this a side using them renders as
    Unknown yellow, which is the reported side-colour bug in a worse form.

    Returns ``(sidc_to_draw, options_to_inject)``; the injected options must be
    applied *under* the caller's, which is the precedence ORBAT Mapper uses.
    """
    if len(sidc) <= SID_INDEX:
        return sidc, {}
    digit = sidc[SID_INDEX]
    if digit == "7":
        color_mode = dict(MILSYMBOL_LIGHT_COLORS)
        color_mode["Friend"] = CUSTOM1_FILL_COLOR
        frame = dict(MILSYMBOL_FRAME_COLORS)
        frame["Friend"] = CUSTOM1_FRAME_COLOR
        drawn = sidc[:SID_INDEX] + "3" + sidc[SID_INDEX + 1 :]
        return drawn, {"colorMode": color_mode, "frameColor": frame, "iconColor": frame}
    if digit == "8":
        # "Friend frame, Hostile colour."
        color_mode = dict(MILSYMBOL_LIGHT_COLORS)
        color_mode["Friend"] = MILSYMBOL_LIGHT_COLORS["Hostile"]
        drawn = sidc[:SID_INDEX] + "3" + sidc[SID_INDEX + 1 :]
        return drawn, {"colorMode": color_mode}
    # Digit 9 (Custom 3) is deliberately left alone: ORBAT Mapper does not
    # rewrite it either, so neither do we.
    return sidc, {}


SYMBOL_SET_TO_CODE: Dict[str, str] = {
    "Air": "01",
    "Air Missile": "02",
    "Space": "05",
    "Space Missile": "06",
    "Land Unit": "10",
    "Land Civilian": "11",
    "Land Equipment": "15",
    "Land Installation": "20",
    "Sea Surface": "30",
    "Sea Subsurface": "35",
    "Mine Warfare": "36",
    "Activities": "40",
    "Emergency Management": "45",
}

STATUS_TO_CODE: Dict[str, str] = {
    "Present": "0",
    "Planned/Anticipated/Suspect": "1",
    "Present/Fully Capable": "2",
    "Present/Damaged": "3",
    "Present/Destroyed": "4",
    "Present/Full to Capacity": "5",
}

HQ_TO_CODE: Dict[str, str] = {
    "Not Applicable": "0",
    "Headquarters": "1",
    "Task Force HQ": "2",
    "Feint Dummy HQ": "3",
    "Feint Dummy Task Force HQ": "4",
}

ECHELON_TO_CODE: Dict[str, str] = {
    "Not Applicable": "00",
    "Team/Crew": "11",
    "Squad": "12",
    "Section": "13",
    "Platoon/Detachment": "14",
    "Company/Battery/Troop": "15",
    "Battalion/Squadron": "16",
    "Regiment/Group": "17",
    "Brigade": "18",
    "Division": "21",
    "Corps": "22",
    "Army": "23",
    "Army Group/Front": "24",
    "Region": "25",
    "Command": "26",
}

#: Reinforced/reduced display values. "(+)" / "(-)" / "(±)" match both
#: milsymbol's reinforcedReduced amplifier text and the Spatial Illusions
#: ORBAT Builder vocabulary; ORBAT Mapper's enum maps via
#: REINFORCED_TO_ORBAT_MAPPER below.
REINFORCED_VALUES: Tuple[str, ...] = ("Not Applicable", "(+)", "(-)", "(±)")
REINFORCED_TO_ORBAT_MAPPER: Dict[str, str] = {
    "(+)": "Reinforced",
    "(-)": "Reduced",
    "(±)": "ReinforcedReduced",
}


#: SIDC index of the single standard-identity digit (ORBAT Mapper's SID_INDEX).
SID_INDEX = 3

#: Default SIDC when nothing better is known (friendly land unit) — the same
#: default ORBAT Mapper uses on import.
DEFAULT_SIDC = "10031000000000000000"


# ---------------------------------------------------------------------------
# Name resolution
# ---------------------------------------------------------------------------


def _norm(name: str) -> str:
    """Normalize a field name for tolerant comparison."""
    return name.strip().lower().replace(" ", "").replace("_", "").replace("-", "").replace("/", "")


_CANONICAL_BY_NORM: Dict[str, str] = {}
for _spec in ALL_FIELDS:
    _CANONICAL_BY_NORM.setdefault(_norm(_spec.name), _spec.name)
    for _alias in _spec.aliases:
        _CANONICAL_BY_NORM.setdefault(_norm(_alias), _spec.name)

_SPEC_BY_NAME: Dict[str, FieldSpec] = {s.name: s for s in ALL_FIELDS}


def canonical_key(field_name: str) -> Optional[str]:
    """Resolve any known field name (canonical, legacy, or foreign) to its
    canonical name, or None when the name is not part of the schema."""
    if not field_name:
        return None
    return _CANONICAL_BY_NORM.get(_norm(field_name))


def get_attr(attrs: Mapping, canonical_name: str, default: Any = None) -> Any:
    """Read ``canonical_name`` from an attribute dict, tolerating legacy keys.

    Tries the canonical name first, then every registered alias. Values that
    are None or QGIS NULL-ish are treated as missing so the next alias (or the
    default) wins.
    """
    spec = _SPEC_BY_NAME.get(canonical_name)
    candidates = (canonical_name,) + (spec.aliases if spec else ())
    for key in candidates:
        if key in attrs:
            value = attrs[key]
            if value is None:
                continue
            # QGIS hands out QVariant NULLs whose str() is "NULL".
            if value.__class__.__name__ == "QVariant":
                continue
            if isinstance(value, str) and value == "NULL":
                continue
            return value
    return default


# ---------------------------------------------------------------------------
# QGIS-facing helpers (lazy qgis imports; safe to import headlessly)
# ---------------------------------------------------------------------------


def _qgs_field(spec: FieldSpec):
    from qgis.PyQt.QtCore import QVariant

    from plugin.utils.fields import make_field

    if spec.ftype == INT:
        return make_field(spec.name, QVariant.Int)
    if spec.ftype == DOUBLE:
        return make_field(spec.name, QVariant.Double)
    if spec.ftype == DATETIME:
        return make_field(spec.name, QVariant.DateTime)
    if spec.length == -1:
        # Unlimited-length text (base64 SVG, JSON residuals).
        return make_field(spec.name, QVariant.String, "text", -1)
    return make_field(spec.name, QVariant.String, "text", spec.length)


def build_qgs_fields(specs: Tuple[FieldSpec, ...] = DEFAULT_FIELDS) -> list:
    """QgsField list for ``specs`` (default: the full default layer schema)."""
    return [_qgs_field(spec) for spec in specs]


def missing_fields(layer, specs: Tuple[FieldSpec, ...] = DEFAULT_FIELDS) -> list:
    """QgsFields from ``specs`` that ``layer`` does not already carry.

    A field counts as present when the layer has it under its canonical name
    *or* under any registered legacy alias (an un-migrated legacy layer is not
    re-fielded — reads go through the alias layer instead).
    """
    present = set()
    for field in layer.fields():
        canonical = canonical_key(field.name())
        present.add(canonical or field.name())
    return [_qgs_field(spec) for spec in specs if spec.name not in present]


def apply_field_aliases(layer, specs: Tuple[FieldSpec, ...] = ALL_FIELDS) -> None:
    """Set human-readable attribute-form aliases for canonical fields."""
    # Aliases are cosmetic; never let them break layer setup.
    with contextlib.suppress(Exception):
        by_name = {s.name: s for s in specs}
        for idx, field in enumerate(layer.fields()):
            spec = by_name.get(field.name())
            if spec is not None and spec.label:
                layer.setFieldAlias(idx, spec.label)
