"""ORBAT Mapper's symbol tables: symbol sets, main icons and modifiers per standard.

``resources/symbology`` holds ORBAT Mapper 1.4.12's ``src/symbology/standards`` as JSON,
exported by ``dev/symbology/export_orbat_mapper_tables.mjs``: 2525D and APP-6D from
spatialillusions, 2525E from the milstandard-e package with the common modifiers (codes
100 and up) appended to every symbol set, as ORBAT Mapper's loader does. MIT licensed;
the licence is next to the data.
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

TABLES_DIR = Path(__file__).resolve().parent.parent / "resources" / "symbology"
#: The standards with a table, as scenario files name them.
STANDARDS = ("2525d", "2525e", "app6d")
#: Control measures: the picker offers only their point symbols.
CONTROL_MEASURE_SET = "25"

# -- symbology/values.ts ------------------------------------------------------------------

SYMBOL_SET_VALUES = (
    ("10", "Land unit"),
    ("11", "Land civilian unit/Organization"),
    ("15", "Land equipment"),
    ("20", "Land installations"),
    ("25", "Control measure"),
    ("27", "Dismounted individual"),
    ("30", "Sea surface"),
    ("35", "Sea subsurface"),
    ("36", "Mine warfare"),
    ("40", "Activity/Event"),
    ("01", "Air"),
    ("02", "Air missile"),
    ("05", "Space"),
)
STANDARD_IDENTITY_VALUES = (
    ("0", "Pending"),
    ("1", "Unknown"),
    ("2", "Assumed Friend"),
    ("3", "Friend"),
    ("4", "Neutral"),
    ("5", "Suspect/Joker"),
    ("6", "Hostile/Faker"),
    ("7", "Custom 1"),
    ("8", "Custom 2"),
)
STATUS_VALUES = (
    ("0", "Present"),
    ("1", "Planned/Anticipated/Suspect"),
    ("2", "Present/Fully capable"),
    ("3", "Present/Damaged"),
    ("4", "Present/Destroyed"),
    ("5", "Present/Full to capacity"),
)
HQTFD_VALUES = (
    ("0", "Not Applicable"),
    ("1", "Feint/Dummy"),
    ("2", "Headquarters"),
    ("3", "Feint/Dummy Headquarters"),
    ("4", "Task Force"),
    ("5", "Feint/Dummy Task Force"),
    ("6", "Task Force Headquarters"),
    ("7", "Feint/Dummy Task Force Headquarters"),
)
ECHELON_VALUES = (
    ("00", "Unspecified"),
    ("11", "Team/Crew"),
    ("12", "Squad"),
    ("13", "Section"),
    ("14", "Platoon/Detachment"),
    ("15", "Company/Battery/Troop"),
    ("16", "Battalion/Squadron"),
    ("17", "Regiment/Group"),
    ("18", "Brigade"),
    ("21", "Division"),
    ("22", "Corps/MEF"),
    ("23", "Army"),
    ("24", "Army Group/Front"),
    ("25", "Region/Theater"),
    ("26", "Command"),
)


@cache
def symbol_sets(standard: str) -> dict:
    """``{code: {symbolSet, name, mainIcon, modifierOne, modifierTwo}}`` in code order.

    Main icons are ``{entity, entityType?, entitySubtype?, code, geometry?}`` and
    modifiers ``{modifier, category?, code}``.
    """
    data = json.loads((TABLES_DIR / f"{standard}.json").read_text(encoding="utf-8"))
    return dict(sorted(data.items(), key=lambda item: int(item[0])))
