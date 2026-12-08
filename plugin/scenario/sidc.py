"""SIDC helpers the scenario store needs, ported from ORBAT Mapper 1.4.12
(src/symbology/helpers.ts, sidc.ts and src/config/colors.ts)."""

from __future__ import annotations

from plugin.core.field_schema import DEFAULT_SIDC, ECHELON_TO_CODE, SID_INDEX

#: A unit drawn with a custom symbol has the SIDC ``custom1:<20-digit SIDC>:<symbol id>``.
CUSTOM_SYMBOL_PREFIX = "custom1:"
CUSTOM_SYMBOL_SID_INDEX = len(CUSTOM_SYMBOL_PREFIX) + SID_INDEX

#: The fill colours every scenario offers; a scenario's own colours come after them.
SYMBOL_FILL_COLORS = (
    {"code": "#80e0ff", "text": "Blue (standard)"},
    {"code": "#ff8080", "text": "Red (standard)"},
    {"code": "#aaffaa", "text": "Green (standard)"},
    {"code": "#ffff80", "text": "Yellow (standard)"},
    {"code": "#ffa1ff", "text": "Pink (civilian)"},
    {"code": "#aab074", "text": "Olive"},
    {"code": "#5baa5b", "text": "Infantry (Battle Order)"},
    {"code": "#ffd00b", "text": "Armor (Battle Order)"},
    {"code": "#ff3333", "text": "Artillery (Battle Order)"},
    {"code": "#f7f7f7", "text": "Combat Support (Battle Order)"},
    {"code": "#d87600", "text": "Service Support (Battle Order)"},
    {"code": "#a2e3e8", "text": "Aviation (Battle Order)"},
)

_ECHELON_CODES = tuple(ECHELON_TO_CODE.values())


def set_sid(sidc: str, sid: str) -> str:
    """``sidc`` with its standard identity digit set to ``sid``."""
    index = CUSTOM_SYMBOL_SID_INDEX if sidc.startswith(CUSTOM_SYMBOL_PREFIX) else SID_INDEX
    if len(sidc) <= index or sidc[index] == sid:
        return sidc
    return sidc[:index] + sid + sidc[index + 1 :]


def base_sidc(sidc: str) -> str:
    """The numeric SIDC of a custom-symbol unit, or ``sidc`` itself."""
    if sidc.startswith(CUSTOM_SYMBOL_PREFIX):
        return sidc[len(CUSTOM_SYMBOL_PREFIX) : len(CUSTOM_SYMBOL_PREFIX) + 20]
    return sidc


def next_echelon_below(echelon: str) -> str:
    # Brigade goes to battalion: ORBAT Mapper skips regiment.
    if echelon == "18":
        return "16"
    if echelon in _ECHELON_CODES:
        index = _ECHELON_CODES.index(echelon)
        if index > 0:
            return _ECHELON_CODES[index - 1]
    return echelon


def with_echelon(sidc: str, echelon: str) -> str:
    return sidc[:8] + echelon + sidc[10:]


def subordinate_sidc(parent_sidc: str | None, side_identity: str | None) -> str:
    """The SIDC ``createSubordinateUnit`` gives a new child: the parent unit's SIDC one
    echelon lower, or a friendly land unit with the side's identity under a side or group."""
    if parent_sidc:
        numeric = base_sidc(parent_sidc)
        return with_echelon(numeric, next_echelon_below(numeric[8:10]))
    return set_sid(DEFAULT_SIDC, side_identity or "0")
