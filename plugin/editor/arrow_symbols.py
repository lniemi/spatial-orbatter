"""Line-end arrows: ORBAT Mapper's arrow symbols (geo/arrowSymbols.ts) as SVG files for
QGIS markers, and the size the web app's MapLibre map draws them at.

Each symbol's SVG is re-framed round its tip, the point that lands on the line's end, so
a QGIS marker, which centres its SVG on the point, puts the tip where the web app puts
it. The colour comes from the marker (param(fill), param(outline)), so one file per shape
serves every line.
"""

from __future__ import annotations

import math
from pathlib import Path

#: ARROW_SYMBOL_DEFINITIONS: the viewBox, the tip, and the paths as
#: (d, filled, stroked, stroke width, line cap, line join).
ARROWS = {
    "arrow": {
        "size": (24, 24),
        "tip": (20, 12),
        "paths": [("M2.84 4.32 L23 12 L2.84 19.68 Z", True, True, 2, None, "round")],
    },
    "arrow-open": {
        "size": (24, 24),
        "tip": (20, 12),
        "paths": [("M4.28 4.32 L23 12 L4.28 19.68", False, True, 2, "round", "round")],
    },
    "arrow-curved": {
        "size": (24, 24),
        "tip": (21, 12),
        "paths": [("M2,12 Q6,12 10,4 L24,12 L10,20 Q6,12 2,12 Z", True, False, None, None, None)],
    },
    "arrow-stealth": {
        "size": (24, 24),
        "tip": (21, 12),
        "paths": [("M2,2 L24,12 L2,22 L6,12 Z", True, False, None, None, None)],
    },
    "arrow-double": {
        "size": (24, 24),
        "tip": (21, 12),
        "paths": [("M2,2 L12,12 L2,22 Z M10,2 L24,12 L10,22 Z", True, False, None, None, None)],
    },
    "arrow-hand-drawn": {
        "size": (48, 48),
        "tip": (42, 24),
        "paths": [
            ("M12 10 C18 16 34 22 47 24 C34 26 18 32 12 38", False, True, 2.5, "round", "round"),
            ("M14 14 C20 18 30 22 43 24 C30 26 20 30 14 34", False, True, 2, "round", "round"),
        ],
    },
    "arrow-double-hand-drawn": {
        "size": (48, 48),
        "tip": (42, 24),
        "paths": [
            ("M4 10 C10 16 26 22 36 24 C26 26 10 32 4 38", False, True, 2.5, "round", "round"),
            ("M6 14 C12 18 22 22 32 24 C22 26 12 30 6 34", False, True, 2, "round", "round"),
            ("M12 10 C18 16 34 22 47 24 C34 26 18 32 12 38", False, True, 2.5, "round", "round"),
            ("M14 14 C20 18 30 22 43 24 C30 26 20 30 14 34", False, True, 2, "round", "round"),
        ],
    },
    "dot": {
        "size": (24, 24),
        "tip": (12, 12),
        "paths": [("M7.68 12 A4.32 4.32 0 1 0 16.32 12 A4.32 4.32 0 1 0 7.68 12 Z", True, False, None, None, None)],
    },
    "square": {
        "size": (24, 24),
        "tip": (12, 12),
        "paths": [("M8.16 8.16 H15.84 V15.84 H8.16 Z", True, False, None, None, None)],
    },
    "diamond": {
        "size": (24, 24),
        "tip": (12, 12),
        "paths": [("M12 7.2 L16.8 12 L12 16.8 L7.2 12 Z", True, False, None, None, None)],
    },
    "bar": {
        "size": (24, 24),
        "tip": (12, 12),
        "paths": [("M12 4.32 L12 19.68", False, True, 2.5, "round", None)],
    },
}
#: GLOBE_SPRITE_BASE_SIZE: the pixels a symbol's box takes at scale 1.
SPRITE_BASE_PX = 28
#: Where the SVG files go, beside the plugin's other generated symbols.
FOLDER = Path.home() / ".qgis_symbols" / "arrows"

_written: dict[str, str] = {}


def _reach(arrow_type: str) -> float:
    """Half the side of the square round the tip that holds the whole symbol box."""
    (width, height), (tip_x, tip_y) = ARROWS[arrow_type]["size"], ARROWS[arrow_type]["tip"]
    return max(tip_x, width - tip_x, tip_y, height - tip_y)


def svg_markup(arrow_type: str) -> str:
    """getArrowSvgMarkup's SVG with the colours left to the marker and the tip at the
    centre."""
    tip_x, tip_y = ARROWS[arrow_type]["tip"]
    reach = _reach(arrow_type)
    paths = []
    for d, filled, stroked, width, cap, join in ARROWS[arrow_type]["paths"]:
        attributes = [f'd="{d}"']
        attributes.append('fill="param(fill) #000" fill-opacity="param(fill-opacity) 1"' if filled else 'fill="none"')
        if stroked:
            attributes.append('stroke="param(outline) #000" stroke-opacity="param(outline-opacity) 1"')
        else:
            attributes.append('stroke="none"')
        if width is not None:
            attributes.append(f'stroke-width="{width}"')
        if cap:
            attributes.append(f'stroke-linecap="{cap}"')
        if join:
            attributes.append(f'stroke-linejoin="{join}"')
        paths.append(f"<path {' '.join(attributes)}/>")
    side = 2 * reach
    view = f"{tip_x - reach} {tip_y - reach} {side} {side}"
    return f'<svg xmlns="http://www.w3.org/2000/svg" width="{side}" height="{side}" viewBox="{view}">{"".join(paths)}</svg>'


def svg_path(arrow_type: str) -> str:
    """The symbol's SVG file, written once a session."""
    if arrow_type not in _written:
        path = FOLDER / f"{arrow_type}.svg"
        markup = svg_markup(arrow_type)
        if not path.exists() or path.read_text(encoding="utf-8") != markup:
            FOLDER.mkdir(parents=True, exist_ok=True)
            path.write_text(markup, encoding="utf-8")
        _written[arrow_type] = str(path)
    return _written[arrow_type]


def marker_size_px(arrow_type: str, stroke_width: float) -> float:
    """How wide the marker draws the re-framed SVG: the web app draws the symbol's box at
    28 px times getArrowRenderScale, in sprites quantised to half steps from 1 up."""
    scale = max(0.4, stroke_width / 2.5)
    sprite = max(1.0, math.ceil(scale * 2) / 2)
    canvas = max(SPRITE_BASE_PX, round(SPRITE_BASE_PX * sprite))
    per_unit = canvas * (scale / sprite) / ARROWS[arrow_type]["size"][0]
    return 2 * _reach(arrow_type) * per_unit
