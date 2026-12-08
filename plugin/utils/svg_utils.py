# plugin/utils/svg_utils.py
"""
Utility functions for SVG handling and base64 encoding.

This module provides helper functions for converting SVG content to and from
base64-encoded format for portable storage in QGIS layer attributes.
QGIS's QgsSvgCache natively supports the 'base64:' prefix format.
"""

import re
from typing import Optional, Tuple

from plugin.utils.debug_logger import log_warning

#: Root-element attribute carrying the render-size compensation factor, so the
#: value survives in the SVG cache and can be read back on a cache hit.
SIZE_SCALE_ATTR = "data-so-size-scale"

#: Version of the post-milsymbol SVG normalization performed by
#: :func:`center_on_anchor`. It is part of the symbol cache key
#: (``symbol_generator_core.generate_symbol``), so bumping it retires every
#: entry written by an older pipeline instead of serving it unchanged — a cache
#: hit returns the stored file verbatim, and nothing else in the key describes
#: how that file was post-processed.
#:
#: 1: raw milsymbol output.
#: 2: canvas centred on the frame anchor + ``data-so-size-scale`` stamp.
#: 3: ``rgba()`` paints rewritten for Qt (:func:`qt_paints`).
NORMALIZATION_VERSION = 3

_VIEWBOX_RE = re.compile(r'viewBox="\s*([-\d.eE]+)[,\s]+([-\d.eE]+)[,\s]+([-\d.eE]+)[,\s]+([-\d.eE]+)\s*"')
_WIDTH_RE = re.compile(r'(<svg\b[^>]*?)\bwidth="([-\d.eE]+)"')
_HEIGHT_RE = re.compile(r'(<svg\b[^>]*?)\bheight="([-\d.eE]+)"')
_SCALE_RE = re.compile(rf'{SIZE_SCALE_ATTR}="([-\d.eE]+)"')
_TAG_RE = re.compile(r"<[^>]+>")
_RGBA_RE = re.compile(r'\b(stroke|fill)="rgba\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*\)"')


def center_on_anchor(svg_content: str, anchor_x: float, anchor_y: float, size_scale: float = 1.0) -> str:
    """Re-frame a milsymbol SVG so its octagon anchor sits at the canvas centre.

    milsymbol grows the canvas asymmetrically around the frame to fit whatever
    amplifiers are present, and reports the frame's centre via ``getAnchor()``.
    QGIS draws a marker centred on the *canvas*, so an off-centre anchor puts
    the symbol beside its own coordinates — with a long ``uniqueDesignation``
    the frame lands ~20% of the symbol width away from the actual point.

    Padding the short side to match the long one moves the anchor to the centre
    without touching a single drawing instruction: only the root element's
    ``viewBox``/``width``/``height`` change. ``size_scale`` is stamped on the
    root so :func:`read_size_scale` can recover it from a cached SVG.
    """
    if not svg_content:
        return svg_content
    try:
        box = _VIEWBOX_RE.search(svg_content)
        width_match = _WIDTH_RE.search(svg_content)
        height_match = _HEIGHT_RE.search(svg_content)
        if not (box and width_match and height_match):
            return svg_content

        min_x, min_y, box_w, box_h = (float(box.group(i)) for i in (1, 2, 3, 4))
        width = float(width_match.group(2))
        if box_w <= 0 or box_h <= 0 or width <= 0:
            return svg_content

        # milsymbol scales the viewBox uniformly, so one factor covers both axes.
        scale = width / box_w
        anchor_vx = min_x + anchor_x / scale
        anchor_vy = min_y + anchor_y / scale
        half_w = max(anchor_vx - min_x, min_x + box_w - anchor_vx)
        half_h = max(anchor_vy - min_y, min_y + box_h - anchor_vy)
        if half_w <= 0 or half_h <= 0:
            return svg_content

        # .10g keeps the anchor exactly centred; %g's 6 significant digits
        # would round the viewBox origin off the anchor by a fraction of a unit.
        new_box = f'viewBox="{anchor_vx - half_w:.10g} {anchor_vy - half_h:.10g} {2 * half_w:.10g} {2 * half_h:.10g}"'
        out = _VIEWBOX_RE.sub(lambda _m: new_box, svg_content, count=1)
        out = _WIDTH_RE.sub(lambda m: f'{m.group(1)}width="{2 * half_w * scale:.10g}"', out, count=1)
        out = _HEIGHT_RE.sub(lambda m: f'{m.group(1)}height="{2 * half_h * scale:.10g}"', out, count=1)
        # Stamp the scale so a cache hit can recover it without re-running JS.
        out = out.replace("<svg", f'<svg {SIZE_SCALE_ATTR}="{size_scale:g}"', 1)
        return out
    except Exception as e:
        log_warning(f"Failed to centre SVG on its anchor: {e}")
        return svg_content


def qt_paints(svg_content: str) -> str:
    """``stroke``/``fill`` given as ``rgba(r,g,b,a)`` rewritten as ``rgb(r,g,b)`` with a
    ``stroke-opacity``/``fill-opacity``.

    Qt's SVG renderer reads SVG Tiny colours only and paints an ``rgba()`` it cannot
    parse black: the symbol picker's translucent white outline came out as a black one,
    which swallowed the echelon marks. An element that already carries the opacity
    attribute keeps its own.
    """
    if "rgba(" not in svg_content:
        return svg_content

    def tag(match: "re.Match[str]") -> str:
        text = match.group(0)

        def paint(found: "re.Match[str]") -> str:
            kind, red, green, blue, alpha = found.groups()
            colour = f'{kind}="rgb({red},{green},{blue})"'
            return colour if f"{kind}-opacity=" in text else f'{colour} {kind}-opacity="{alpha}"'

        return _RGBA_RE.sub(paint, text)

    return _TAG_RE.sub(tag, svg_content)


def read_size_scale(svg_content: str, default: float = 1.0) -> float:
    """Recover the render-size compensation stamped by :func:`center_on_anchor`."""
    if not svg_content:
        return default
    match = _SCALE_RE.search(svg_content)
    if not match:
        return default
    try:
        value = float(match.group(1))
        return value if value > 0 else default
    except (TypeError, ValueError):
        return default


def svg_canvas_size(svg_content: str) -> Optional[Tuple[float, float]]:
    """The SVG root's declared (width, height), or None when unreadable."""
    width_match = _WIDTH_RE.search(svg_content or "")
    height_match = _HEIGHT_RE.search(svg_content or "")
    if not (width_match and height_match):
        return None
    try:
        return (float(width_match.group(2)), float(height_match.group(2)))
    except (TypeError, ValueError):
        return None
