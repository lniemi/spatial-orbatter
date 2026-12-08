"""@orbat-mapper/control-measures for the editor: its catalogue of kinds, its renders and
its fill-pattern tiles, through the plugin's QJSEngine (plugin/core/qjs_engine.py)."""

from __future__ import annotations

import base64
from functools import lru_cache

from qgis.PyQt.QtCore import QBuffer, QByteArray, QIODevice
from qgis.PyQt.QtGui import QImage

from plugin.core.symbol_generator_core import get_symbol_generator_core
from plugin.scenario import fill_patterns

#: TacticalDraw's own graphics style, under every measure's.
GRAPHICS_STYLE = {"strokeWidth": 2}
#: DEFAULT_LABEL_SIZE_PIXELS: the label size a kind that captures one is drawn at until
#: the measure has a size of its own.
DEFAULT_LABEL_SIZE_PIXELS = 14
#: The web app's adapter rasterizes pattern tiles at pixel ratio 2 and draws them at half size.
PATTERN_PIXEL_RATIO = 2


def _engine():
    return get_symbol_generator_core().js_engine()


@lru_cache(maxsize=1)
def catalog() -> dict[str, dict]:
    """Every kind's metadata by id, in the library's order."""
    engine = _engine()
    return {meta["id"]: meta for meta in (engine.control_measure_catalog() if engine else [])}


def render(measure: dict, ground_metres_per_pixel: float | None = None, validation: str = "silent") -> dict | None:
    """renderMeasureForAdapter: the measure's parts as a FeatureCollection, pixel sizes
    taken at ``ground_metres_per_pixel``; None when the library cannot draw it, or with
    ``validation`` "throw" when the points do not make one yet."""
    engine = _engine()
    if engine is None:
        return None
    options = measure.get("options") or {}
    if (catalog().get(measure["kind"]) or {}).get("capturesLabelSize") and not any(
        isinstance(options.get(key), (int, float)) for key in ("labelSizePixels", "labelSize")
    ):
        measure = {**measure, "options": {**options, "labelSizePixels": DEFAULT_LABEL_SIZE_PIXELS}}
    render_options: dict = {"graphicsStyle": GRAPHICS_STYLE, "validationMode": validation}
    if ground_metres_per_pixel:
        render_options["context"] = {"groundMetersPerCssPixel": ground_metres_per_pixel}
    return engine.render_control_measure(measure, render_options)


def render_for_export(measure: dict) -> dict | None:
    """renderControlMeasure as the web app's exports call it: no map scale, no defaults
    of the map's own."""
    engine = _engine()
    return engine.render_control_measure(measure, {"validationMode": "silent"}) if engine else None


def default_options(kind: str) -> dict:
    """getDefaultOptions: what the kind's generator runs with when nothing is authored."""
    engine = _engine()
    return (engine.control_measure_defaults(kind) if engine else None) or {}


def _host(function: str, *args):
    engine = _engine()
    return engine.control_measure_host(function, *args) if engine else None


def panel(kind: str, options: dict | None) -> dict:
    """The options in force for ``kind``, its parameters (each with ``role``, ``tier``,
    ``visible`` and ``transformBox``) and its size pairs resolved."""
    return _host("panel", kind, options) or {"effective": {}, "params": [], "sizes": []}


def switch_size(kind: str, dimension: str, options: dict | None, unit: str, metres_per_pixel: float | None) -> dict:
    """switchSizePairUnit's result: ``status`` "converted" with the new ``options``."""
    return _host("switchSize", kind, dimension, options, unit, metres_per_pixel) or {"status": "failed"}


def preview(
    kind: str,
    dimensions: dict,
    text_amplifiers: dict | None = None,
    options: dict | None = None,
    fallback_font_size: float = 14,
    max_font_size: float | None = None,
) -> dict:
    """A kind's representative sample as preview shapes fitted into ``dimensions``."""
    model = _host("preview", kind, dimensions, text_amplifiers, options, fallback_font_size, max_font_size)
    return model or {"ok": False, "shapes": [], "viewBox": f"0 0 {dimensions['width']} {dimensions['height']}"}


@lru_cache(maxsize=1)
def preview_patterns() -> dict:
    return _host("previewPatterns") or {"patterns": [], "tile": 8, "dot": 1}


@lru_cache(maxsize=256)
def draw_rule(kind: str) -> dict:
    """What drawing ``kind`` takes: fixed or variable, its point counts, its draw rule's
    flags (control-measures-host.js drawRule)."""
    return _host("drawRule", kind) or {}


def derive(kind: str, points: list) -> list:
    """The draw rule's shaping of the points clicked so far."""
    derived = _host("derive", kind, points)
    return derived if isinstance(derived, list) else points


def guide_points(kind: str, points: list) -> list:
    guide = _host("guidePoints", kind, points)
    return guide if isinstance(guide, list) else points


def constrain(kind: str, points: list, index: int) -> list:
    """The draw rule's angles squared, as Shift asks."""
    constrained = _host("constrain", kind, points, index)
    return constrained if isinstance(constrained, list) else points


def round_points(points: list) -> list:
    rounded = _host("roundPoints", points)
    return rounded if isinstance(rounded, list) else points


def commit_measure(kind: str, points: list, derive_first: bool, options: dict, metres_per_pixel: float) -> dict | None:
    """The finished measure's control points and options, its pixel sizes baked to
    metres at ``metres_per_pixel`` (tactical-draw's buildSnapshot)."""
    return _host("commitMeasure", kind, points, derive_first, options, metres_per_pixel)


def bake_to_ground(kind: str, options: dict, metres_per_pixel: float) -> dict:
    """bakePixelSizeToGround: the options with every pixel size in metres at this scale."""
    baked = _host("bakeToGround", kind, options, metres_per_pixel)
    return baked if isinstance(baked, dict) else options


def size_anchor(kind: str, options: dict | None) -> str:
    """getSizeAnchor: "screen" when the measure's sizes are in pixels, else "ground"."""
    return _host("sizeAnchor", kind, options) or "ground"


@lru_cache(maxsize=256)
def edit_rule(kind: str) -> dict:
    """What editing ``kind`` takes: midpoint handles, hidden points, its ring and trailing
    points, whether the transform box turns and scales its options instead of its points."""
    return _host("editRule", kind) or {}


def option_handles(kind: str, points: list, options: dict) -> list:
    """getControlMeasureOptionHandles: the kind's option handles, each an ``id`` and a
    ``position``."""
    return _host("optionHandles", kind, points, options) or []


def drag_option_handle(kind: str, points: list, options: dict, handle_id: str, position: list) -> dict | None:
    """dragControlMeasureOptionHandle: the options a handle dragged to ``position`` sets."""
    return _host("dragOptionHandle", kind, points, options, handle_id, position)


def transform_points(kind: str, previous: list, points: list, index: int) -> list:
    """The draw rule's transform of a drag: ``points`` kept to the kind's shape."""
    transformed = _host("transformPoints", kind, previous, points, index)
    return transformed if isinstance(transformed, list) else points


def freeze_orientation(kind: str, points: list, options: dict) -> dict | None:
    """freezeOrientationOptions: the options that pin the kind's orientation before a turn."""
    return _host("freezeOrientation", kind, points, options)


def box_transform_options(kind: str, options: dict, scale: float, rotation: float) -> dict | None:
    """applyBoxTransformOptions: the options a box scale or turn sets on a kind that folds it."""
    return _host("boxTransformOptions", kind, options, scale, rotation)


def can_reverse(kind: str) -> bool:
    """canReverseControlMeasure: whether the kind has a direction to run the other way."""
    return bool(_host("canReverse", kind))


def reverse(kind: str, points: list, options: dict | None) -> dict | None:
    """reverseControlMeasure: the control points, and options when they change too, of
    the measure run the other way; None when the kind has no direction."""
    return _host("reverse", kind, points, options or {})


@lru_cache(maxsize=1)
def _pattern_definitions() -> dict:
    engine = _engine()
    return engine.control_measure_fill_patterns() if engine else {}


@lru_cache(maxsize=256)
def pattern_image(color: str, pattern: str) -> str:
    """A pattern's tile in ``color`` as QGIS takes an embedded image, a base64 PNG, or ""
    for a pattern the library does not have."""
    definition = _pattern_definitions().get(pattern)
    if definition is None:
        return ""
    size, data = fill_patterns.tile(definition, color, PATTERN_PIXEL_RATIO)
    image = QImage(data, size, size, QImage.Format.Format_RGBA8888)
    png = QByteArray()
    buffer = QBuffer(png)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    return "base64:" + base64.b64encode(bytes(png)).decode("ascii")
