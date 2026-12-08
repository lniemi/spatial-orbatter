"""The part of ORBAT Mapper's text-to-ORBAT parser (textToOrbat.ts) that the spreadsheet
import uses: an echelon and an icon read from a unit's name, or from a column meant for
them, by the default registry's patterns. Pure Python."""

from __future__ import annotations

import re
import unicodedata

from plugin.scenario.text_to_orbat_patterns import (
    CONCATENATED_SUFFIXES,
    ECHELON_PATTERNS,
    ECHELON_UNSPECIFIED,
    ICON_PATTERNS,
    ICON_UNSPECIFIED,
)

# JavaScript's \b and \d know ASCII only.
_FLAGS = re.IGNORECASE | re.ASCII
_ICONS = tuple((re.compile(source, _FLAGS), sidc) for source, sidc in ICON_PATTERNS)
_ECHELONS = tuple((re.compile(source, _FLAGS), code) for source, code in ECHELON_PATTERNS)
#: UNIT_DESIGNATOR_PATTERN: 3, 3rd, iii or a letter, which an echelon word may follow unspaced.
_DESIGNATOR = re.compile(r"(?:[0-9]+(?:st|nd|rd|th)?|[ivxlcdm]+|[a-z])", _FLAGS)


def normalize_input(text: str) -> str:
    """normalizeInput: accents taken off, so Jääkäri reads as Jaakari."""
    return re.sub("[̀-ͯ]", "", unicodedata.normalize("NFD", text))


def _split_designators(name: str) -> str:
    """normalizeEchelonTokenBoundaries: 3rdbde as 3rd bde, so the echelon word stands alone."""
    parts = []
    for segment in re.split(r"(\s+)", name):
        match = re.fullmatch(r"([A-Za-z0-9]+)([^A-Za-z0-9]*)", segment) if segment.strip() else None
        if match:
            core, trailing = match.groups()
            for suffix in CONCATENATED_SUFFIXES:
                prefix = core[: len(core) - len(suffix)]
                if core.lower().endswith(suffix) and len(core) > len(suffix) and _DESIGNATOR.fullmatch(prefix):
                    segment = f"{prefix} {core[len(prefix) :]}{trailing}"
                    break
        parts.append(segment)
    return "".join(parts)


def echelon_code_from_name(name: str) -> str:
    """getEchelonCodeFromName: the first echelon a pattern finds, 00 when none does."""
    text = normalize_input(_split_designators(name))
    return next((code for pattern, code in _ECHELONS if pattern.search(text)), ECHELON_UNSPECIFIED)


def icon_sidc_from_name(name: str) -> str:
    """getIconMatchFromName: the template SIDC of the first icon a pattern finds."""
    text = normalize_input(name)
    return next((sidc for pattern, sidc in _ICONS if pattern.search(text)), f"100010{'0000'}{ICON_UNSPECIFIED}")


def icon_code_from_name(name: str) -> str:
    """getIconCodeFromName: the ten-digit entity code of that icon."""
    return icon_sidc_from_name(name)[10:20]
