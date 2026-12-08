"""Read and write native ORBAT Mapper scenario files (``.json``).

This is the high-fidelity interop path: sides, side groups, the recursive unit
tree, symbol options and text amplifiers all round-trip. Everything the plugin
does not model (state timelines, equipment, personnel, supplies, range rings,
media, events, the layer stack, settings, …) is preserved verbatim through two
residual stores:

* per-unit: the ``so_orbat_extra`` attribute (JSON of unmodelled Unit keys);
* per-scenario: an opaque blob the caller keeps (QgsProject custom property).

Format facts this module encodes (verified against orbat-mapper `main`,
scenario version 3.4.0):

* detection: ``type == "ORBAT-mapper"`` and ``sides`` is a list; the encrypted
  variant is ``type == "ORBAT-mapper-encrypted"`` (rejected with a clear
  message — decryption is out of scope);
* timestamps (``t``, ``startTime``, ``visibleFromT``, ``visibleUntilT``) are
  ISO-8601 strings **on disk** though typed as epoch-ms numbers in memory —
  both are accepted on read and residuals keep whatever the file had;
* keys with a ``_`` prefix are runtime-only and never serialized;
* ``layerStack`` is the current layer shape; legacy ``layers`` + ``mapLayers``
  still occur in the wild and are read too;
* a ``Circle`` feature is a Point geometry plus a radius in metres.

This module is pure Python (no QGIS imports) so it can be exercised headlessly.
"""

import json
from typing import Any, Dict, Optional


class ScenarioError(Exception):
    """A scenario file could not be read."""


# ---------------------------------------------------------------------------
# Detection / loading
# ---------------------------------------------------------------------------


def detect_format(data: Any) -> Optional[str]:
    """Classify parsed JSON: "orbatmapper" | "orbatmapper-encrypted" |
    "geojson" | "spatial-illusions" | "orbat-generator" | None."""
    if not isinstance(data, (dict, list)):
        return None
    if isinstance(data, list):
        # Order of Battle Generator: array of [sidc, level, position, name, subtitle, color]
        if data and isinstance(data[0], list) and len(data[0]) >= 4:
            return "orbat-generator"
        return None
    if data.get("type") == "ORBAT-mapper" and isinstance(data.get("sides"), list):
        return "orbatmapper"
    if data.get("type") == "ORBAT-mapper-encrypted":
        return "orbatmapper-encrypted"
    if data.get("type") in ("FeatureCollection", "Feature"):
        return "geojson"
    if "options" in data and isinstance(data.get("options"), dict) and "sidc" in data["options"]:
        return "spatial-illusions"
    return None


def load_scenario(source: Any) -> Dict[str, Any]:
    """Parse and validate a scenario from a path, JSON string, or dict.

    Raises :class:`ScenarioError` with a user-facing message on anything that
    is not a plain ORBAT Mapper scenario.
    """
    if isinstance(source, dict):
        data = source
    else:
        try:
            if isinstance(source, str) and source.lstrip().startswith("{"):
                data = json.loads(source)
            else:
                with open(source, encoding="utf-8") as fh:
                    data = json.load(fh)
        except (OSError, ValueError) as exc:
            raise ScenarioError(f"Could not read scenario file: {exc}") from exc

    kind = detect_format(data)
    if kind == "orbatmapper-encrypted":
        raise ScenarioError("This scenario is encrypted (ORBAT-mapper-encrypted); open it with its password.")
    if kind != "orbatmapper":
        raise ScenarioError("Not an ORBAT Mapper scenario (expected type 'ORBAT-mapper' with a 'sides' list).")
    return data


# ---------------------------------------------------------------------------
# Import: scenario -> flat unit rows + feature rows + residual
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Export: flat unit rows -> scenario
# ---------------------------------------------------------------------------
