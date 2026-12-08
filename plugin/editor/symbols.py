"""Military symbols for the editor: SVG files for the map, pixmaps for the panels.

milsymbol runs in the plugin's shared SymbolGeneratorCore (Qt's QJSEngine), which also
caches every SVG on disk. This module chooses the options ORBAT Mapper uses in each place
and turns SVGs into pixmaps.

A unit can instead carry one of the scenario's custom symbols, a picture named by a
``custom1:<SIDC>:<id>`` SIDC. The map draws it as MlMapLogic's drawCustomSymbolCanvas
does: stretched to a square 1.7 times the symbol size with its anchor on the unit, painted
over in the unit's fill colour when it has one, and outlined in yellow (without the glow)
when selected. The panels show the picture 1.2 icon sizes wide, as the ORBAT tree does. A
unit whose picture cannot be read is drawn with the SIDC inside its custom one.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import os
from functools import lru_cache
from typing import TYPE_CHECKING, NamedTuple
from urllib.parse import unquote_to_bytes

from qgis.core import QgsBlockingNetworkRequest
from qgis.PyQt.QtCore import QBuffer, QByteArray, QIODevice, QRectF, Qt, QUrl
from qgis.PyQt.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter, QPainterPath, QPen, QPixmap
from qgis.PyQt.QtNetwork import QNetworkRequest
from qgis.PyQt.QtSvg import QSvgRenderer

from plugin.core.settings import SpatialOrbatterSettings as Settings
from plugin.core.symbol_generator_core import get_symbol_generator_core
from plugin.scenario.sidc import CUSTOM_SYMBOL_PREFIX, base_sidc
from plugin.utils import svg_utils

if TYPE_CHECKING:
    from plugin.scenario.store import ScenarioStore

#: ORBAT Mapper's default symbol sizes: on the map (``mapIconSize``, px) and in the
#: ORBAT tree (``orbatIconSize``).
MAP_SYMBOL_SIZE = 25
ORBAT_ICON_SIZE = 20
#: milsymbol's staff is 100 long by default, as long as the frame is wide.
TREE_HQ_STAFF_LENGTH = 25
#: ``mapCustomIconScale``, how much larger than a military symbol the map draws a custom
#: one, and the ORBAT tree's width for one, in icon sizes.
CUSTOM_MAP_SCALE = 1.7
CUSTOM_ICON_SCALE = 1.2
#: Where a custom symbol's id starts in its SIDC: after "custom1:", 20 digits and a colon.
CUSTOM_SYMBOL_SLICE = len(CUSTOM_SYMBOL_PREFIX) + 21
#: Custom symbols as drawn on the map, beside milsymbol's cache.
CUSTOM_SVG_DIR = os.path.join(os.path.expanduser("~"), ".qgis_symbols", "custom")
#: Pixels per point of a custom symbol's picture on the map, for sharp edges.
CUSTOM_PIXEL_RATIO = 2

_svg_cache: dict[str, tuple[str, float, float]] = {}
#: The open scenario's custom symbols by id (use_custom_symbols).
_custom_symbols: dict[str, dict] = {}


#: MIL-STD-2525E Table VI's text amplifier fields that point symbols can show
#: (pointTextAmplifiers.ts): code -> (label, milsymbol's option, the symbol sets that take
#: it, None for all of them). V's cell in the table is blank, so it shows nowhere.
POINT_AMPLIFIER_FIELDS: dict[str, tuple[str, str, tuple[str, ...] | None]] = {
    "C": ("Quantity", "quantity", ("10", "11", "15", "25", "27", "60")),
    "F": ("Reinforced or Reduced", "reinforcedReduced", ("10",)),
    "G": ("Staff Comments", "staffComments", ("01", "05", "10", "15", "20", "27", "30", "35", "40")),
    "H": ("Additional Information", "additionalInformation", None),
    "J": ("Evaluation Rating", "evaluationRating", ("10", "15", "20", "27", "40")),
    "K": ("Combat Effectiveness", "combatEffectiveness", ("10", "15", "27")),
    "L": ("Signature Equipment", "signatureEquipment", ("15",)),
    "M": ("Higher Formation", "higherFormation", ("10",)),
    "N": ("Hostile (Enemy)", "hostile", ("15", "25")),
    "P": ("IFF/SIF/AIS", "iffSif", ("01", "10", "15", "27", "30", "35")),
    "T": ("Unique Designation", "uniqueDesignation", None),
    "V": ("Type", "type", ()),
    "W": ("Date/Time Group", "dtg", ("10", "15", "20", "25", "27", "40", "45")),
    "X": ("Altitude/Depth", "altitudeDepth", ("14",)),
    "Y": ("Location", "location", ("10", "15", "20", "25", "27", "30", "40")),
    "Z": ("Speed", "speed", ("8",)),
    "AA": ("Special C2 Headquarters", "specialHeadquarters", ("10",)),
    "AD": ("Platform Type", "platformType", ("10", "15")),
    "AE": ("Equipment Teardown Time", "equipmentTeardownTime", ("15", "52")),
    "AF": ("Common Identifier", "commonIdentifier", ("10", "15", "27")),
    "AM": ("Distance", "distance", ("25",)),
    "AN": ("Azimuth", "azimuth", ("25",)),
    "AP": ("Target Number", "targetNumber", ("25",)),
    "AQ": ("Guarded Unit", "guardedUnit", ("30",)),
    "AR": ("Special Designator", "specialDesignator", ("10", "30", "35")),
    "AS": ("Country", "country", None),
    "AW": ("Headquarters Element", "headquartersElement", ("10",)),
    "AX": ("Installation Composition", "installationComposition", ("20",)),
}
#: The command and control points whose labels milsymbol places like an action point's.
_ACTION_POINT_ENTITIES = frozenset(
    "130100 130200 130300 130800 130900 131001 131002 131003 131100 131200 131400 131500 131600 132200".split()
)
#: The other command and control points: the fields each one has room for.
_OTHER_C2_FIELDS: dict[str, tuple[str, ...]] = {
    "130400": (),
    "130500": ("T",),
    "130600": (),
    "130700": ("T",),
    "131300": ("T",),
    "131301": (),
    "131700": (),
    "131800": ("T",),
    "131900": ("T",),
    "132000": ("T",),
    "132100": ("T",),
    "132300": ("H",),
}


def point_amplifier_fields(sidc: str) -> list[tuple[str, str, str]]:
    """pointTextAmplifierFields: the text fields a point symbol's layout has room for, as
    (code, label, milsymbol option). A control measure point (symbol set 25) goes by its
    entity where milsymbol knows one; a numbered code (``T1``) is its base field under
    the numbered option. Mine warfare (36) has no point layout."""
    symbol_set = sidc[4:6] or "10"
    codes: tuple[str, ...] | None = None
    if symbol_set == "25":
        entity = sidc[10:16]
        if entity in _ACTION_POINT_ENTITIES:
            codes = ("H", "W", "W1", "T", "N")
            codes += ("H1",) if entity == "130100" else ()
            codes += () if entity.startswith("1310") else ("T1",)
        else:
            codes = _OTHER_C2_FIELDS.get(entity)
    if codes is None:
        if symbol_set == "36":
            return []
        codes = tuple(
            code
            for code, (_label, _option, sets) in POINT_AMPLIFIER_FIELDS.items()
            if sets is None or symbol_set in sets
        )
    fields = []
    for code in codes:
        suffix = code[-1] if code[-1] in "12" else ""
        label, option, _sets = POINT_AMPLIFIER_FIELDS[code[: len(code) - len(suffix)]]
        fields.append((code, label, option + suffix))
    return fields


def point_symbol_svg(sidc: str, size: float, text_amplifiers: dict | None = None) -> tuple[str, float, float] | None:
    """(SVG path, width, height) of a point symbol (a ``pointSymbol`` layer item): plain
    milsymbol at ``size`` pixels, with the text amplifiers it sets and has room for."""
    options = {"size": round(size, 1)}
    if text_amplifiers:
        for code, _label, option in point_amplifier_fields(sidc):
            value = text_amplifiers.get(code)
            if value not in (None, ""):
                options[option] = value
    return symbol_svg(sidc, options)


def letter_sidc(sidc: str) -> str:
    """The letter code (2525C, APP-6C) MilX reads for a number SIDC, by ORBAT Mapper's
    convert-symbology in the shared JavaScript engine, however well it matched."""
    converted = get_symbol_generator_core().convert_number_sidc(sidc)
    if converted is None:
        raise ValueError("the SIDC converter (convert-symbology) is not loaded")
    return converted["sidc"]


def number_sidc(sidc: str) -> str:
    """The number SIDC for a letter code (2525C, APP-6C), as the web app's MilX import
    turns them with convert-symbology, however well it matched."""
    converted = get_symbol_generator_core().convert_letter_sidc(sidc)
    if converted is None:
        raise ValueError("the SIDC converter (convert-symbology) is not loaded")
    return converted["sidc"]


def kmz_icon(sidc: str, options: dict) -> tuple[bytes, float, float] | None:
    """A unit's KMZ icon as the web app draws it with milsymbol's asCanvas: the PNG of the
    symbol's own canvas, cut to whole pixels as a canvas cuts its size, and the hot spot on
    the octagon, measured in from the right edge and down from the top."""
    icon = get_symbol_generator_core().symbol_icon(base_sidc(sidc), options)
    if not icon or not icon.get("svg"):
        return None
    width, height = float(icon["width"]), float(icon["height"])
    image = QImage(max(int(width), 1), max(int(height), 1), QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    QSvgRenderer(QByteArray(icon["svg"].encode("utf-8"))).render(painter, QRectF(0, 0, width, height))
    painter.end()
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(data), width - float(icon["octagonX"]), float(icon["octagonY"])


def _js_round(value: float) -> int:
    """Math.round: halves go up."""
    return math.floor(value + 0.5)


def kmz_custom_icon(
    symbol: dict,
    label: str | None,
    font_size: int | None = None,
    wrap: bool | None = None,
    wrap_width: int | None = None,
) -> tuple[bytes, int, int, int, int] | None:
    """renderCustomSymbolBlob: a custom symbol's picture ``mapIconSize`` times
    ``mapCustomIconScale`` wide, as the map draws it, with ``label`` under it in bold white
    outlined in black when given, in the display settings' label size and wrapping unless
    told otherwise; the PNG, the canvas's width and the picture's width, height and left
    edge on it. None when the picture cannot be read."""
    picture = _picture(symbol.get("src") or "")
    if picture is None or picture.isNull():
        return None
    if font_size is None:
        font_size = map_label_size()
    if wrap is None:
        wrap = display().wrap_labels
    if wrap_width is None:
        wrap_width = map_wrap_width()
    source_width, source_height = max(1, picture.width()), max(1, picture.height())
    icon_width = max(1, _js_round(map_icon_size() * custom_map_scale()))
    icon_height = max(1, _js_round(source_height / source_width * icon_width))
    canvas_width, canvas_height, icon_x = icon_width, icon_height, 0
    lines: list[str] = []
    text = (label or "").strip()
    typeface = QFont("sans-serif")
    typeface.setStyleHint(QFont.StyleHint.SansSerif)
    typeface.setBold(True)
    line_height = padding = size = 0
    if text:
        if wrap and wrap_width > 0:
            text = _word_wrap(text, wrap_width)
        lines = [line.strip() for line in text.split("\n") if line.strip()] or [text]
        size = max(8, _js_round(font_size))
        typeface.setPixelSize(size)
        padding = max(4, _js_round(size * 0.35))
        metrics = QFontMetrics(typeface)
        widest = max(math.ceil(metrics.horizontalAdvance(line)) for line in lines)
        canvas_width = max(icon_width, widest + padding * 2)
        icon_x = (canvas_width - icon_width) // 2
        line_height = math.ceil(size * 1.2)
        canvas_height = icon_height + padding + line_height * len(lines)
    image = QImage(canvas_width, canvas_height, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
    painter.drawImage(QRectF(icon_x, 0, icon_width, icon_height), picture)
    if lines:
        metrics = QFontMetrics(typeface)
        pen = QPen(QColor(0, 0, 0, 204), max(2, _js_round(size * 0.2)))
        pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
        for index, line in enumerate(lines):
            # textBaseline "top", centred: the line's box starts at y.
            top = icon_height + padding / 2 + index * line_height
            path = QPainterPath()
            path.addText(canvas_width / 2 - metrics.horizontalAdvance(line) / 2, top + metrics.ascent(), typeface, line)
            painter.strokePath(path, pen)
            painter.fillPath(path, QColor("#ffffff"))
    painter.end()
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(data), canvas_width, icon_width, icon_height, icon_x


def _word_wrap(text: str, width: int) -> str:
    """wordWrap: words onto lines of at most ``width`` characters where they fit."""
    line = result = ""
    for word in text.split(" "):
        if len(line + word) > width:
            if result:
                result += "\n"
            result += line.strip()
            line = ""
        line += word + " "
    if line.strip():
        if result:
            result += "\n"
        result += line.strip()
    return result


def symbol_svg(sidc: str, options: dict) -> tuple[str, float, float] | None:
    """(SVG path, width, height) of a symbol, or None when milsymbol is unavailable."""
    sidc = base_sidc(sidc)
    key = sidc + json.dumps(options, sort_keys=True)
    hit = _svg_cache.get(key)
    if hit is None:
        path, svg = get_symbol_generator_core().generate_symbol(sidc, options)
        if not path:
            return None
        width, height = svg_utils.svg_canvas_size(svg) or (options.get("size", MAP_SYMBOL_SIZE),) * 2
        hit = _svg_cache[key] = (path, width, height)
    return hit


class Display(NamedTuple):
    """The display settings the symbols draw with (the web app's mapSettingsStore and
    settingsStore), read from QGIS's settings once: every unit on every playback frame
    asks for them, and a settings read costs as much as drawing the unit."""

    icon_size: int
    custom_scale: float
    labels_below: bool
    label_size: int
    wrap_labels: bool
    wrap_width: int
    orbat_icon_size: int
    orbat_short_name: bool
    simple_status: bool
    size_by_echelon: bool = False
    #: The echelon ratios a user changed, as sorted (code, ratio) pairs.
    echelon_ratios: tuple = ()


_display: Display | None = None

#: echelonSize.ts: the map symbol size counts as a battalion's and every echelon takes
#: its ratio of it. The seed table gives a company 0.87 of it and a
#: division 1.47; "00" is the row of symbols without an echelon.
NO_ECHELON = "00"
SEED_ECHELON_RATIOS = {
    "00": 1,
    "11": 0.6,
    "12": 0.67,
    "13": 0.73,
    "14": 0.8,
    "15": 0.87,
    "16": 1,
    "17": 1.13,
    "18": 1.27,
    "21": 1.47,
    "22": 1.67,
    "23": 1.8,
    "24": 1.87,
    "25": 1.93,
    "26": 2,
}
#: Below a platoon the echelon mark is hard to read: no echelon size goes under this.
MIN_ECHELON_SIZE_PX = 12
#: Bounds for a map symbol size a user types.
MIN_MAP_SYMBOL_SIZE, MAX_MAP_SYMBOL_SIZE = 8, 120


def echelon_ratios_setting() -> dict[str, float]:
    """The ratios a user changed (mapEchelonSizeRatios), as stored: bad entries dropped."""
    try:
        stored = json.loads(Settings.get_setting(Settings.MAP_ECHELON_SIZE_RATIOS) or "{}")
    except ValueError:
        return {}
    if not isinstance(stored, dict):
        return {}
    # Finite and within reason: a stored infinity would stop every unit of that echelon
    # from drawing, and the dialog that could reset it from opening.
    return {
        str(code): float(ratio)
        for code, ratio in stored.items()
        if isinstance(ratio, (int, float)) and not isinstance(ratio, bool) and 0.1 <= ratio <= 10
    }


def echelon_size_key(sidc: str) -> str:
    """echelonSizeKey: the table row a unit sizes from. Land units and land civilian units
    carry an echelon in positions 9 and 10; other symbol sets use them for something
    else and size as "no echelon"."""
    code = base_sidc(sidc)
    return code[8:10] if code[4:6] in ("10", "11") and len(code) >= 10 else NO_ECHELON


def echelon_ratio(ratios: dict, key: str) -> float:
    """A row's ratio; a table missing the row takes the seed's, not 1."""
    ratio = ratios.get(key)
    return ratio if isinstance(ratio, (int, float)) and ratio > 0 else SEED_ECHELON_RATIOS.get(key, 1)


def size_for_ratio(ratio: float, base_px: float) -> int:
    """sizeForRatio: what a ratio of the map symbol size draws at, held at the minimum."""
    return max(MIN_ECHELON_SIZE_PX, _js_round(base_px * ratio))


def default_unit_symbol_size(sidc: str) -> int:
    """defaultUnitSymbolSize: the size a unit without a size of its own draws at on the
    map, its echelon's when the display settings size units by echelon."""
    choices = display()
    if not choices.size_by_echelon:
        return choices.icon_size
    return size_for_ratio(echelon_ratio(dict(choices.echelon_ratios), echelon_size_key(sidc)), choices.icon_size)


def display() -> Display:
    global _display
    if _display is None:
        get = Settings.get_setting
        _display = Display(
            icon_size=int(get(Settings.MAP_ICON_SIZE) or MAP_SYMBOL_SIZE),
            custom_scale=float(get(Settings.MAP_CUSTOM_ICON_SCALE) or CUSTOM_MAP_SCALE),
            labels_below=bool(get(Settings.MAP_UNIT_LABEL_BELOW)),
            label_size=int(get(Settings.MAP_LABEL_SIZE) or 12),
            wrap_labels=bool(get(Settings.MAP_WRAP_UNIT_LABELS)),
            wrap_width=int(get(Settings.MAP_WRAP_LABEL_WIDTH) or 15),
            orbat_icon_size=int(get(Settings.ORBAT_ICON_SIZE) or ORBAT_ICON_SIZE),
            orbat_short_name=bool(get(Settings.ORBAT_SHORT_NAME)),
            simple_status=bool(get(Settings.SIMPLE_STATUS_MODIFIER)),
            size_by_echelon=bool(get(Settings.MAP_SIZE_UNITS_BY_ECHELON)),
            echelon_ratios=tuple(sorted(echelon_ratios_setting().items())),
        )
    return _display


def forget_display() -> None:
    """The settings changed: read them again."""
    global _display
    _display = None


def map_icon_size() -> int:
    """mapIconSize: the display settings' symbol size on the map."""
    return display().icon_size


def custom_map_scale() -> float:
    return display().custom_scale


def map_label_size() -> int:
    """mapLabelSize: the unit labels' text size on the map, in pixels."""
    return display().label_size


def map_wrap_width() -> int:
    return display().wrap_width


def label_font() -> QFont:
    """The web map's unit label face: Noto Sans Italic, or what the system has for it."""
    typeface = QFont("Noto Sans")
    typeface.setStyleHint(QFont.StyleHint.SansSerif)
    typeface.setItalic(True)
    typeface.setPixelSize(map_label_size())
    return typeface


def _status_modifier(options: dict) -> dict:
    """simpleStatusModifier, when the display settings ask for it."""
    return {**options, "simpleStatusModifier": True} if display().simple_status else options


def map_symbol_options(store: ScenarioStore, unit: dict, selected: bool = False) -> dict:
    """The options ORBAT Mapper's map draws a unit with (MlMapLogic.vue, ``addUnits``):
    the short name as unique designation (left off the symbol when the display settings
    put labels below the icons and the unit sets no designation of its own), a white
    outline or a yellow one when selected, the unit's text amplifiers, then the side,
    group and unit symbol options."""
    amplifiers = dict(unit.get("textAmplifiers") or {})
    overridden = "uniqueDesignation" in amplifiers
    designation = amplifiers.pop("uniqueDesignation", None)
    if designation is None:
        designation = unit.get("shortName") if unit.get("shortName") is not None else unit.get("name") or ""
    if display().labels_below and not overridden:
        designation = ""
    outline = (
        {"outlineWidth": 20, "outlineColor": "yellow"} if selected else {"outlineWidth": 7, "outlineColor": "white"}
    )
    combined = store.combined_symbol_options(unit["id"])
    combined.pop("size", None)
    # unitSymbolSize: the unit's own size, else the default for its symbol now.
    size = (unit.get("style") or {}).get("mapSymbolSize") or default_unit_symbol_size(store.unit_sidc(unit))
    return _status_modifier({"uniqueDesignation": designation, **outline, **amplifiers, "size": size, **combined})


def map_label(unit: dict) -> str:
    """The label under a unit's icon when the display settings put one there: the short
    name or name, wrapped to the settings' width when asked."""
    choices = display()
    if not choices.labels_below:
        return ""
    text = unit.get("shortName") or unit.get("name") or "Unnamed Unit"
    # MapLibre wraps at 10 ems, about 20 characters, unless the settings say where.
    return _word_wrap(text, choices.wrap_width if choices.wrap_labels else 20)


def map_label_offset(size: float, sidc: str) -> float:
    """getUnitLabelOffsetY, in ems of the label's text: the label clears the symbol's
    frame, a hostile one's wider."""
    frame = 1.25 if len(sidc) > 3 and sidc[3] == "6" else 1
    return max(1.5, size / 20 * frame)


def orbat_icon_size() -> int:
    return display().orbat_icon_size


def tree_symbol_options(store: ScenarioStore, unit: dict) -> dict:
    """ORBAT tree icons: side and group options under the unit's own, outline 8, no
    reinforced/reduced mark (the tree draws that as a badge), and a headquarters' staff
    cut short: at its full length the symbol is twice a row's height and its frame lands
    on the row above."""
    inherited = store.combined_symbol_options(unit["id"], ignore_unit=True)
    return _status_modifier(
        {
            **inherited,
            **(unit.get("symbolOptions") or {}),
            "outlineWidth": 8,
            "size": orbat_icon_size(),
            "hqStaffLength": TREE_HQ_STAFF_LENGTH,
        }
    )


# -- custom symbols ------------------------------------------------------------------------


def use_custom_symbols(custom_symbols: dict[str, dict]) -> None:
    """Draw ``custom1:`` SIDCs with these custom symbols, the open scenario's."""
    _custom_symbols.clear()
    _custom_symbols.update(custom_symbols)


def data_uri_bytes(src: str) -> bytes | None:
    """The bytes of a data: URI, base64 or not; None for any other address."""
    if not src.startswith("data:") or "," not in src:
        return None
    header, payload = src.split(",", 1)
    try:
        return base64.b64decode(payload) if header.endswith(";base64") else unquote_to_bytes(payload)
    except (ValueError, binascii.Error):
        return None


@lru_cache(maxsize=64)
def _picture(src: str) -> QImage | None:
    """A custom symbol's picture: a data URI's, or downloaded once from its address. SVG
    is drawn at 256 px on its longer side, other formats as Qt reads them."""
    data = data_uri_bytes(src)
    if data is None and src.startswith(("http://", "https://")):
        request = QgsBlockingNetworkRequest()
        if request.get(QNetworkRequest(QUrl(src))) == QgsBlockingNetworkRequest.NoError:
            data = bytes(request.reply().content())
    if not data:
        return None
    if b"<svg" in data[:1024]:
        renderer = QSvgRenderer(QByteArray(data))
        if not renderer.isValid():
            return None
        size = renderer.defaultSize()
        scale = 256 / max(size.width(), size.height(), 1)
        image = QImage(
            max(round(size.width() * scale), 1),
            max(round(size.height() * scale), 1),
            QImage.Format.Format_ARGB32_Premultiplied,
        )
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        renderer.render(painter)
        painter.end()
        return image
    image = QImage()
    return image if image.loadFromData(data) else None


def custom_symbol(sidc: str) -> dict | None:
    """The custom symbol a ``custom1:`` SIDC names, if the scenario has it and its picture
    can be read."""
    if not sidc.startswith(CUSTOM_SYMBOL_PREFIX):
        return None
    symbol = _custom_symbols.get(sidc[CUSTOM_SYMBOL_SLICE:])
    return symbol if symbol is not None and _picture(symbol.get("src") or "") is not None else None


def _custom_canvas(picture: QImage, size: float, anchor, selected: bool, color: str | None) -> QImage:
    """drawCustomSymbolCanvas: the picture stretched to ``size`` square, the canvas padded
    so the anchor sits in its middle, the yellow outline of a selected unit around it."""
    ratio = CUSTOM_PIXEL_RATIO
    padding = max(8, math.ceil(size * 0.3)) if selected else 0
    anchor_x, anchor_y = anchor[0] * size, anchor[1] * size
    half_width, half_height = max(anchor_x, size - anchor_x), max(anchor_y, size - anchor_y)
    canvas = QImage(
        math.ceil((2 * half_width + 2 * padding) * ratio),
        math.ceil((2 * half_height + 2 * padding) * ratio),
        QImage.Format.Format_ARGB32_Premultiplied,
    )
    canvas.fill(Qt.GlobalColor.transparent)
    x, y = round((half_width - anchor_x + padding) * ratio), round((half_height - anchor_y + padding) * ratio)
    side = round(size * ratio)
    scaled = picture.scaled(
        side, side, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation
    ).convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    painter = QPainter(canvas)
    if selected:
        outline = QImage(scaled)
        tint = QPainter(outline)
        tint.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        tint.fillRect(outline.rect(), QColor("yellow"))
        tint.end()
        width = max(4, round(size * 0.12 * ratio))
        for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, -1), (-1, 1), (1, 1)):
            painter.drawImage(x + dx * width, y + dy * width, outline)
    painter.drawImage(x, y, scaled)
    if color and QColor(color).isValid():
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
        painter.fillRect(x, y, side, side, QColor(color))
    painter.end()
    return canvas


def map_symbol_svg(sidc: str, options: dict, selected: bool) -> tuple[str, float, float] | None:
    """(SVG path, width, height) of a unit on the map: its custom symbol when it has one,
    else its military symbol."""
    symbol = custom_symbol(sidc)
    if symbol is None:
        return symbol_svg(sidc, options)
    size = options.get("size", MAP_SYMBOL_SIZE) * custom_map_scale()
    anchor = symbol.get("anchor") or [0.5, 0.5]
    color = options.get("fillColor")
    key = hashlib.sha1(
        json.dumps([symbol["src"], size, anchor, selected, color]).encode(), usedforsecurity=False
    ).hexdigest()
    hit = _svg_cache.get(key)
    if hit is None:
        canvas = _custom_canvas(_picture(symbol["src"]), size, anchor, selected, color)
        png = QByteArray()
        buffer = QBuffer(png)
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        canvas.save(buffer, "PNG")
        width, height = canvas.width() / CUSTOM_PIXEL_RATIO, canvas.height() / CUSTOM_PIXEL_RATIO
        path = os.path.join(CUSTOM_SVG_DIR, f"{key}.svg")
        if not os.path.exists(path):
            os.makedirs(CUSTOM_SVG_DIR, exist_ok=True)
            with open(path, "w", encoding="utf-8") as file:
                file.write(
                    '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"'
                    f' width="{width}" height="{height}" viewBox="0 0 {width} {height}">'
                    f'<image width="{width}" height="{height}"'
                    f' xlink:href="data:image/png;base64,{base64.b64encode(bytes(png)).decode()}"/></svg>'
                )
        hit = _svg_cache[key] = (path, width, height)
    return hit


@lru_cache(maxsize=512)
def _picture_pixmap(src: str, width: float, ratio: float) -> QPixmap:
    picture = _picture(src)
    height = width * picture.height() / max(picture.width(), 1)
    pixmap = QPixmap.fromImage(
        picture.scaled(
            max(round(width * ratio), 1),
            max(round(height * ratio), 1),
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    )
    pixmap.setDevicePixelRatio(ratio)
    return pixmap


# -- pixmaps -------------------------------------------------------------------------------


@lru_cache(maxsize=8192)
def svg_pixmap(path: str, width: float, height: float, ratio: float) -> QPixmap:
    """An SVG drawn ``width`` by ``height`` device-independent pixels."""
    pixmap = QPixmap(max(1, round(width * ratio)), max(1, round(height * ratio)))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    QSvgRenderer(path).render(painter, QRectF(0, 0, width, height))
    painter.end()
    return pixmap


def symbol_pixmap(sidc: str, options: dict, ratio: float = 1.0, scale: float = 1.0) -> QPixmap | None:
    """The symbol at its natural milsymbol size (times ``scale``), for widgets; a custom
    symbol's picture 1.2 icon sizes wide."""
    symbol = custom_symbol(sidc)
    if symbol is not None:
        return _picture_pixmap(symbol["src"], options.get("size", ORBAT_ICON_SIZE) * CUSTOM_ICON_SCALE * scale, ratio)
    svg = symbol_svg(sidc, options)
    if svg is None:
        return None
    path, width, height = svg
    return svg_pixmap(path, width * scale, height * scale, ratio)
