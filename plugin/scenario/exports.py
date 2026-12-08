"""The open scenario in the web app's export formats (src/importexport/export), read from
the store. Pure Python, no QGIS.

GeoJSON (useScenarioExport's generateGeoJSON): the units with a position at the current
time as points, then the feature layers' geometry features, each with the properties the
web app gives it. CSV/TSV (generateCsv): every unit as a row of the chosen columns, its
location in one of six formats, MGRS as the mgrs package writes it. XLSX (downloadAsXlsx):
the same rows as a workbook, a sheet per side or one for all. MilX (generateMilx):
the units as point graphics in MilX layers. Spatial Illusions (generateSpatialIllusions):
a unit's hierarchy as the ORBAT builder at spatialillusions.com/unitgenerator reads it.
"""

from __future__ import annotations

import io
import json
import math
import re
import zipfile
from collections.abc import Callable, Iterator
from decimal import ROUND_HALF_UP, Decimal
from itertools import count
from typing import TYPE_CHECKING, Any

from plugin.scenario import control_measures

if TYPE_CHECKING:
    from plugin.scenario.store import ScenarioStore

#: INTERNAL_NAMES: what stringifyReplacer leaves out of an export, at any depth.
INTERNAL_NAMES = frozenset(
    {
        "_state",
        "_pid",
        "_isOpen",
        "_isNew",
        "_zIndex",
        "_hidden",
        "_gid",
        "_sid",
        "_type",
        "_status",
        "_isTemporary",
        "_counter",
        "_ikey",
        "_lkey",
        "_basePid",
        "_baseSubUnits",
    }
)
#: RESERVED_GEOMETRY_ITEM_USERDATA_KEYS: user data that never reaches a feature's
#: properties, as the feature itself or its style already says it.
RESERVED_USER_DATA = frozenset(
    {
        "type",
        "radius",
        "shape",
        "name",
        "description",
        "externalUrl",
        "locked",
        "isHidden",
        "visibleFromT",
        "visibleUntilT",
        "_zIndex",
        "fill",
        "fill-opacity",
        "stroke",
        "stroke-opacity",
        "stroke-width",
        "stroke-style",
        "marker-color",
        "marker-size",
        "marker-symbol",
        "showLabel",
        "title",
        "text-placement",
        "text-align",
        "text-offset-x",
        "text-offset-y",
        "limitVisibility",
        "minZoom",
        "maxZoom",
        "textMinZoom",
        "textMaxZoom",
        "arrow-start",
        "arrow-end",
    }
)


def _clean(value: Any) -> Any:
    """stringifyReplacer: no internal names, at any depth. A null the scenario holds, such
    as an area's "fill": null, stays."""
    if isinstance(value, dict):
        return {key: _clean(item) for key, item in value.items() if key not in INTERNAL_NAMES}
    if isinstance(value, list):
        return [_clean(item) for item in value]
    return value


def unit_features(
    store: ScenarioStore, include_id: bool = False, include_id_in_properties: bool = False, units: list | None = None
) -> list:
    """convertUnitsToGeoJson: every unit with a position now (or ``units``, which must
    have one), as a point with its name, short name, current SIDC, description, text
    amplifiers and combined symbol options."""
    features = []
    for unit in store.visible_units() if units is None else units:
        properties = {"id": unit["id"]} if include_id_in_properties else {}
        properties.update({key: unit[key] for key in ("name", "shortName") if key in unit})
        properties["sidc"] = store.unit_sidc(unit)
        if "description" in unit:
            properties["description"] = unit["description"]
        properties.update(unit.get("textAmplifiers") or {})
        properties.update(store.combined_symbol_options(unit["id"]))
        feature: dict = {"type": "Feature"}
        if include_id:
            feature["id"] = unit["id"]
        feature["properties"] = properties
        feature["geometry"] = {"type": "Point", "coordinates": unit["_state"]["location"]}
        features.append(feature)
    return features


def feature_properties(item: dict) -> dict:
    """toGeometryLayerItemGeoJsonProperties: kind, radius and shape, the feature's own
    fields, its style, then its user data but for the keys the rest already says."""
    meta = item.get("geometryMeta") or {}
    properties = {"type": meta["geometryKind"]} if meta.get("geometryKind") else {}
    properties.update({key: meta[key] for key in ("radius", "shape") if key in meta})
    for key in ("name", "description", "externalUrl", "locked", "isHidden", "visibleFromT", "visibleUntilT", "_zIndex"):
        if key in item:
            properties[key] = item[key]
    properties.update(item.get("style") or {})
    for key, value in (item.get("userData") or {}).items():
        if key not in RESERVED_USER_DATA:
            properties[key] = value
    return properties


def scenario_features(
    store: ScenarioStore,
    include_id: bool = False,
    include_id_in_properties: bool = False,
    render_control_measure: Callable[[dict], dict | None] | None = None,
) -> list:
    """convertScenarioFeaturesToGeoJson: the feature layers' geometry features in stack
    order, with their stored geometry; then, drawn by ``render_control_measure``, each
    control measure's parts, as the map draws them above the plain features."""
    state = store.state
    features = []
    measures = []
    for layer_id in state.layer_stack:
        layer = state.layer_stack_map.get(layer_id) or {}
        if layer.get("kind") != "overlay":
            continue
        for item_id in layer.get("items") or []:
            item = state.layer_item_map.get(item_id)
            if control_measures.is_control_measure(item):
                measures.append(item)
            if item is None or item.get("kind", "geometry") != "geometry":
                continue
            properties = {"id": item_id} if include_id_in_properties else {}
            properties.update(feature_properties(item))
            feature: dict = {"type": "Feature"}
            if include_id:
                feature["id"] = item_id
            feature["properties"] = properties
            feature["geometry"] = item.get("geometry")
            features.append(feature)
    for item in measures if render_control_measure else ():
        features += control_measures.geojson_features(
            item, render_control_measure, include_id, include_id_in_properties
        )
    return features


def geojson(
    store: ScenarioStore,
    include_units: bool = True,
    include_features: bool = False,
    include_id: bool = False,
    include_id_in_properties: bool = False,
    render_control_measure: Callable[[dict], dict | None] | None = None,
) -> str:
    """generateGeoJSON: the units, then the features, as one FeatureCollection."""
    features = []
    if include_units:
        features += unit_features(store, include_id, include_id_in_properties)
    if include_features:
        features += scenario_features(store, include_id, include_id_in_properties, render_control_measure)
    return json.dumps(_clean({"type": "FeatureCollection", "features": features}), indent=2, ensure_ascii=False)


#: ExportSettingsCsv's unit attributes: the column's label and the unit field it holds.
CSV_COLUMNS = (
    ("id", "id"),
    ("name", "name"),
    ("sidc", "sidc"),
    ("shortName", "shortName"),
    ("description", "description"),
    ("url", "url"),
    ("location", "location"),
    ("parent ID", "_pid"),
    ("side ID", "sideId"),
    ("side name", "sideName"),
)
#: separatorOptions: the separator and its label.
SEPARATORS = ((",", "Comma (,)"), ("\t", "Tab (TSV)"), (";", "Semicolon (;)"))
#: locationFormatOptions: the format and its label.
LOCATION_FORMATS = (
    ("json", "JSON array [lon, lat]"),
    ("latlon", "Lat, Lon"),
    ("lonlat", "Lon, Lat"),
    ("mgrs", "MGRS"),
    ("dms", "Degrees Minutes Seconds"),
    ("dd", "Decimal Degrees"),
)
#: reinforcedStatus2SpatialIllusions; "None" and anything else leave the mark out.
REINFORCED_MARKS = {"Reinforced": "(+)", "Reduced": "(-)", "ReinforcedReduced": "(±)"}

# The mgrs package's (2.2.0) WGS84 figures and 100 km square lettering.
_ECC_SQUARED = 0.00669438
_SCALE_FACTOR = 0.9996
_SEMI_MAJOR_AXIS = 6378137
_COLUMN_ORIGINS = "AJSAJS"
_ROW_ORIGINS = "AFAFAF"
_BANDS = "CDEFGHJKLMNPQRSTUVWX"
_A, _I, _O, _V, _Z = (ord(letter) for letter in "AIOVZ")


def _js_number(value: float) -> str:
    """Number.prototype.toString: the shortest digits that read back as the same number,
    written out in full from 1e-7 up to 1e21 and with an exponent beyond."""
    if value == 0:
        return "0"
    _sign, digits, exponent = Decimal(repr(abs(float(value)))).normalize().as_tuple()
    text = "".join(map(str, digits))
    size = len(text)
    point = exponent + size
    if size <= point <= 21:
        body = text + "0" * (point - size)
    elif 0 < point <= 21:
        body = f"{text[:point]}.{text[point:]}"
    elif -6 < point <= 0:
        body = "0." + "0" * -point + text
    else:
        power = point - 1
        body = f"{text[0]}{'.' + text[1:] if size > 1 else ''}e{'+' if power > 0 else '-'}{abs(power)}"
    return ("-" if value < 0 else "") + body


def _json(value: Any) -> str:
    """JSON.stringify with no spacing, its numbers as JavaScript writes them."""
    if isinstance(value, list):
        return "[" + ",".join(_json(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ",".join(f"{_json(str(key))}:{_json(item)}" for key, item in value.items()) + "}"
    if isinstance(value, float) or (isinstance(value, int) and not isinstance(value, bool)):
        return _js_number(value)
    return json.dumps(value, ensure_ascii=False)


def _js_string(value: Any) -> str:
    """String(): a number as JavaScript writes it, true and false in lower case."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return _js_number(value)
    return str(value)


def _to_fixed(value: float, digits: int) -> str:
    """Number.prototype.toFixed: the exact value rounded, a half away from zero."""
    return str(Decimal(value).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP))


def _js_round(value: float) -> int:
    """Math.round: to the nearest whole number, a half up."""
    whole = math.floor(value)
    return whole + 1 if value - whole >= 0.5 else whole


def _hdms(hemispheres: str, degrees: float) -> str:
    """degreesToStringHDMS with whole seconds: degrees, then minutes and seconds unless
    they are nought, then the hemisphere unless on the equator or meridian."""
    remainder = math.fmod(degrees + 180, 360)
    normalized = (remainder + 360 if remainder * 360 < 0 else remainder) - 180
    total = abs(3600 * normalized)
    whole = math.floor(total / 3600)
    minutes = math.floor((total - whole * 3600) / 60)
    seconds = _js_round(total - whole * 3600 - minutes * 60)
    if seconds >= 60:
        seconds = 0
        minutes += 1
    if minutes >= 60:
        minutes = 0
        whole += 1
    text = f"{whole}°"
    if minutes != 0 or seconds != 0:
        text += f" {minutes:02d}′"
    if seconds != 0:
        text += f" {seconds:02d}″"
    if normalized != 0:
        text += " " + hemispheres[1 if normalized < 0 else 0]
    return text


def _utm(lon: float, lat: float) -> tuple[int, int, int]:
    """LLtoUTM: easting, northing and zone in whole metres, with Norway's and Svalbard's
    zones. The expressions keep the package's order so the doubles come out the same."""
    a = _SEMI_MAJOR_AXIS
    e2 = _ECC_SQUARED
    lat_rad = lat * (math.pi / 180)
    lon_rad = lon * (math.pi / 180)
    zone = math.floor((lon + 180) / 6) + 1
    if lon == 180:
        zone = 60
    if 56 <= lat < 64 and 3 <= lon < 12:
        zone = 32
    if 72 <= lat < 84:
        if 0 <= lon < 9:
            zone = 31
        elif 9 <= lon < 21:
            zone = 33
        elif 21 <= lon < 33:
            zone = 35
        elif 33 <= lon < 42:
            zone = 37
    origin_rad = ((zone - 1) * 6 - 180 + 3) * (math.pi / 180)
    ep2 = e2 / (1 - e2)
    n = a / math.sqrt(1 - e2 * math.sin(lat_rad) * math.sin(lat_rad))
    t = math.tan(lat_rad) * math.tan(lat_rad)
    c = ep2 * math.cos(lat_rad) * math.cos(lat_rad)
    x = math.cos(lat_rad) * (lon_rad - origin_rad)
    m = a * (
        (1 - e2 / 4 - 3 * e2 * e2 / 64 - 5 * e2 * e2 * e2 / 256) * lat_rad
        - (3 * e2 / 8 + 3 * e2 * e2 / 32 + 45 * e2 * e2 * e2 / 1024) * math.sin(2 * lat_rad)
        + (15 * e2 * e2 / 256 + 45 * e2 * e2 * e2 / 1024) * math.sin(4 * lat_rad)
        - (35 * e2 * e2 * e2 / 3072) * math.sin(6 * lat_rad)
    )
    easting = (
        _SCALE_FACTOR
        * n
        * (x + (1 - t + c) * x * x * x / 6 + (5 - 18 * t + t * t + 72 * c - 58 * ep2) * x * x * x * x * x / 120)
        + 500000
    )
    northing = _SCALE_FACTOR * (
        m
        + n
        * math.tan(lat_rad)
        * (
            x * x / 2
            + (5 - t + 9 * c + 4 * c * c) * x * x * x * x / 24
            + (61 - 58 * t + t * t + 600 * c - 330 * ep2) * x * x * x * x * x * x / 720
        )
    )
    if lat < 0:
        northing += 10000000
    return math.trunc(easting), math.trunc(northing), zone


def _band(lat: float) -> str:
    """getLetterDesignator: the latitude band, X twelve degrees high."""
    if 72 <= lat <= 84:
        return "X"
    if -80 <= lat < 72:
        return _BANDS[math.floor((lat - -80) / 8)]
    return "Z"


def _square(easting: int, northing: int, zone: int) -> str:
    """get100kID: the 100 km square's column and row letters, which skip I and O."""
    index = (zone % 6 or 6) - 1
    column_origin, row_origin = ord(_COLUMN_ORIGINS[index]), ord(_ROW_ORIGINS[index])
    column = column_origin + math.floor(easting / 100000) - 1
    row = row_origin + math.floor(northing / 100000) % 20
    rollover = False
    if column > _Z:
        column = column - _Z + _A - 1
        rollover = True
    if column == _I or (column_origin < _I and column > _I) or ((column > _I or column_origin < _I) and rollover):
        column += 1
    if column == _O or (column_origin < _O and column > _O) or ((column > _O or column_origin < _O) and rollover):
        column += 1
        if column == _I:
            column += 1
    if column > _Z:
        column = column - _Z + _A - 1
    rollover = row > _V
    if rollover:
        row = row - _V + _A - 1
    if row == _I or (row_origin < _I and row > _I) or ((row > _I or row_origin < _I) and rollover):
        row += 1
    if row == _O or (row_origin < _O and row > _O) or ((row > _O or row_origin < _O) and rollover):
        row += 1
        if row == _I:
            row += 1
    if row > _V:
        row = row - _V + _A - 1
    return chr(column) + chr(row)


def _mgrs(location: list, accuracy: int = 5) -> str:
    """The mgrs package's forward: zone, band, 100 km square, then ``accuracy`` digits each
    of easting and northing (5 for a metre). It has no polar regions."""
    lon, lat = location[0], location[1]
    if lon < -180 or lon > 180:
        raise ValueError(f"forward received an invalid longitude of {_js_number(lon)}")
    if lat < -90 or lat > 90:
        raise ValueError(f"forward received an invalid latitude of {_js_number(lat)}")
    if lat < -80 or lat > 84:
        raise ValueError(
            f"forward received a latitude of {_js_number(lat)}, but this library does not support "
            "conversions of points in polar regions below 80°S and above 84°N"
        )
    easting, northing, zone = _utm(lon, lat)
    eastings, northings = f"00000{easting}", f"00000{northing}"
    east_at, north_at = len(eastings) - 5, len(northings) - 5
    return (
        f"{zone}{_band(lat)}{_square(easting, northing, zone)}"
        f"{eastings[east_at : east_at + accuracy]}{northings[north_at : north_at + accuracy]}"
    )


def format_location(location: list | None, kind: str = "json") -> str:
    """formatLocation: a [lon, lat] as the CSV export writes it, empty for none."""
    if not location:
        return ""
    lon, lat = location[0], location[1]
    if kind == "latlon":
        return f"{_js_number(lat)}, {_js_number(lon)}"
    if kind == "lonlat":
        return f"{_js_number(lon)}, {_js_number(lat)}"
    if kind == "mgrs":
        # formatMGRS: zone and band, square, easting and northing apart.
        code = _mgrs(location)
        east_at = len(code) - 10
        return f"{code[: east_at - 2]} {code[east_at - 2 : east_at]} {code[east_at:-5]} {code[-5:]}"
    if kind == "dms":
        return f"{_hdms('NS', lat)} {_hdms('EW', lon)}"
    if kind == "dd":
        return (
            f"{_to_fixed(abs(lat), 6)}° {'N' if lat >= 0 else 'S'} {_to_fixed(abs(lon), 6)}° {'E' if lon >= 0 else 'W'}"
        )
    return _json(location)


def _cell(value: Any, separator: str) -> str:
    """mapField and escapeCsvField: an array as its JSON, quoted when the text holds the
    separator, a quote or a line break."""
    if value is None:
        return ""
    text = _json(value) if isinstance(value, list) else _js_string(value)
    if separator in text or '"' in text or "\n" in text:
        return '"' + text.replace('"', '""') + '"'
    return text


def _unit_rows(store: ScenarioStore, side_id: str, location_format: str) -> Iterator[dict]:
    """generateCsv's items: a side's units, depth first, each with its location now in
    ``location_format`` and its side's id and name."""
    for unit, _level, _parent, _group, side in store.walk_side(side_id):
        location = (unit.get("_state") or {}).get("location") or unit.get("location")
        yield {
            **unit,
            "location": format_location(location, location_format),
            "sideId": side["id"],
            "sideName": side.get("name"),
        }


def csv(store: ScenarioStore, columns: Any = CSV_COLUMNS, separator: str = ",", location_format: str = "json") -> str:
    """generateCsv: every unit of every side, depth first, one row of the ``columns``
    (label, field) each, the location now in ``location_format``."""
    lines = [
        separator.join(_cell(row.get(field), separator) for _label, field in columns)
        for side_id in store.state.side_map
        for row in _unit_rows(store, side_id, location_format)
    ]
    if not lines:
        return ""
    return "\n".join([separator.join(_cell(label, separator) for label, _field in columns), *lines])


# The parts of an XLSX package and the namespaces they are written in.
_SPREADSHEET = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_RELATIONSHIPS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE_RELATIONSHIPS = "http://schemas.openxmlformats.org/package/2006/relationships"
_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml"
_XML_HEADER = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
#: SheetJS's escapexml: these as entities, control characters as _xhhhh_.
_XLSX_ESCAPES = {'"': "&quot;", "'": "&apos;", ">": "&gt;", "<": "&lt;", "&": "&amp;"}
_XLSX_CONTROLS = re.compile("[\x00-\x08\x0b-\x1f￾￿]")
#: check_ws_name: what a sheet name cannot hold.
_SHEET_NAME_CHARACTERS = frozenset(":\\/?*[]")


def _xlsx_text(value: str) -> str:
    escaped = "".join(_XLSX_ESCAPES.get(char, char) for char in value)
    return _XLSX_CONTROLS.sub(lambda match: f"_x{ord(match.group()):04x}_", escaped)


def _xlsx_column(index: int) -> str:
    """encode_col: 0 is A, 26 is AA."""
    letters = ""
    index += 1
    while index:
        index, remainder = divmod(index - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters


def _sheet_name(name: Any, taken: list[str]) -> str:
    """book_append_sheet: a blank name becomes the first free SheetN, and a name Excel
    refuses stops the export with SheetJS's message."""
    if not name:
        return next(f"Sheet{index}" for index in count(1) if f"Sheet{index}" not in taken)
    name = _js_string(name)
    if len(name.encode("utf-16-le")) // 2 > 31:
        raise ValueError("Sheet name cannot exceed 31 chars")
    if name[0] == "'" or name[-1] == "'":
        raise ValueError("Sheet name cannot start or end with apostrophe (')")
    if name.lower() == "history":
        raise ValueError("Sheet name cannot be 'History'")
    if _SHEET_NAME_CHARACTERS & set(name):
        raise ValueError("Sheet name cannot contain : \\ / ? * [ ]")
    if name in taken:
        raise ValueError(f"Worksheet with name |{name}| already exists!")
    return name


def _xlsx_cell(ref: str, value: Any) -> str:
    """write_ws_xml_cell for json_to_sheet's cells: text as a formula string (t="str"), as
    SheetJS writes it without a shared string table; nothing for a missing value."""
    if value is None:
        return ""
    if isinstance(value, list):
        value = _json(value)
    if isinstance(value, bool):
        return f'<c r="{ref}" t="b"><v>{int(value)}</v></c>'
    if isinstance(value, (int, float)):
        return f'<c r="{ref}"><v>{_js_number(value)}</v></c>'
    text = _js_string(value)
    if len(text) > 32767:
        raise ValueError("Text length must not exceed 32767 characters")
    return f'<c r="{ref}" t="str"><v>{_xlsx_text(text)}</v></c>'


def _worksheet(rows: list[dict], columns: Any) -> str:
    """json_to_sheet over columnMapper's items: the labels on the first row (none without
    items, whose keys they are), then a row per item."""
    table = [[label for label, _field in columns]] if rows else []
    table += [[row.get(field) for _label, field in columns] for row in rows]
    last = f"{_xlsx_column(max(len(table[0]) if table else 0, 1) - 1)}{len(rows) + 1}"
    extent = "A1" if last == "A1" else f"A1:{last}"
    data = "".join(
        f'<row r="{number}">'
        + "".join(_xlsx_cell(f"{_xlsx_column(index)}{number}", value) for index, value in enumerate(values))
        + "</row>"
        for number, values in enumerate(table, start=1)
    )
    return (
        f'{_XML_HEADER}<worksheet xmlns="{_SPREADSHEET}" xmlns:r="{_RELATIONSHIPS}"><dimension ref="{extent}"/>'
        f'<sheetViews><sheetView workbookViewId="0"/></sheetViews><sheetData>{data}</sheetData>'
        f'<ignoredErrors><ignoredError numberStoredAsText="1" sqref="{extent}"/></ignoredErrors></worksheet>'
    )


def xlsx(
    store: ScenarioStore, columns: Any = CSV_COLUMNS, location_format: str = "json", one_sheet_per_side: bool = True
) -> bytes:
    """downloadAsXlsx: generateCsv's rows as a workbook, a sheet per side named after it or
    all in one "Units" sheet, laid out as SheetJS's json_to_sheet lays them out."""
    sides = store.state.side_map
    if one_sheet_per_side:
        sheets = [
            (side.get("name"), list(_unit_rows(store, side_id, location_format))) for side_id, side in sides.items()
        ]
    else:
        sheets = [("Units", [row for side_id in sides for row in _unit_rows(store, side_id, location_format)])]
    if not sheets:
        raise ValueError("Workbook is empty")
    names: list[str] = []
    for name, _rows in sheets:
        names.append(_sheet_name(name, names))
    numbers = range(1, len(sheets) + 1)
    parts = {
        "[Content_Types].xml": (
            f'{_XML_HEADER}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            f'<Override PartName="/xl/workbook.xml" ContentType="{_CONTENT_TYPE}.sheet.main+xml"/>'
            + "".join(
                f'<Override PartName="/xl/worksheets/sheet{number}.xml" ContentType="{_CONTENT_TYPE}.worksheet+xml"/>'
                for number in numbers
            )
            + f'<Override PartName="/xl/styles.xml" ContentType="{_CONTENT_TYPE}.styles+xml"/></Types>'
        ),
        "_rels/.rels": (
            f'{_XML_HEADER}<Relationships xmlns="{_PACKAGE_RELATIONSHIPS}"><Relationship Id="rId1" '
            f'Type="{_RELATIONSHIPS}/officeDocument" Target="xl/workbook.xml"/></Relationships>'
        ),
        "xl/workbook.xml": (
            f'{_XML_HEADER}<workbook xmlns="{_SPREADSHEET}" xmlns:r="{_RELATIONSHIPS}"><workbookPr/><sheets>'
            + "".join(
                f'<sheet name="{_xlsx_text(name)}" sheetId="{number}" r:id="rId{number}"/>'
                for number, name in zip(numbers, names)
            )
            + "</sheets></workbook>"
        ),
        "xl/_rels/workbook.xml.rels": (
            f'{_XML_HEADER}<Relationships xmlns="{_PACKAGE_RELATIONSHIPS}">'
            + "".join(
                f'<Relationship Id="rId{number}" Type="{_RELATIONSHIPS}/worksheet" Target="worksheets/sheet{number}.xml"/>'
                for number in numbers
            )
            + f'<Relationship Id="rId{len(sheets) + 1}" Type="{_RELATIONSHIPS}/styles" Target="styles.xml"/>'
            "</Relationships>"
        ),
        "xl/styles.xml": (
            f'{_XML_HEADER}<styleSheet xmlns="{_SPREADSHEET}"><fonts count="1"><font><sz val="12"/>'
            '<name val="Calibri"/></font></fonts><fills count="2"><fill><patternFill patternType="none"/></fill>'
            '<fill><patternFill patternType="gray125"/></fill></fills><borders count="1"><border><left/><right/>'
            '<top/><bottom/><diagonal/></border></borders><cellStyleXfs count="1"><xf numFmtId="0" fontId="0" '
            'fillId="0" borderId="0"/></cellStyleXfs><cellXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" '
            'borderId="0" xfId="0"/></cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" '
            'builtinId="0"/></cellStyles></styleSheet>'
        ),
        **{
            f"xl/worksheets/sheet{number}.xml": _worksheet(rows, columns)
            for number, (_name, rows) in zip(numbers, sheets)
        },
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as package:
        for part, text in parts.items():
            package.writestr(part, text)
    return buffer.getvalue()


def root_unit_groups(store: ScenarioStore) -> list[tuple[str, list[dict]]]:
    """useRootUnits' groupedRootUnitItems: each side's own units under its name, then each
    side group's under "Side > Group". Their units in this order are rootUnitItems."""
    state = store.state
    groups = [(side.get("name", ""), side["subUnits"]) for side in state.side_map.values() if side.get("subUnits")]
    for group in state.side_group_map.values():
        if group.get("subUnits"):
            side = state.side_map.get(group.get("_pid"))
            groups.append(
                (f"{side.get('name')} > {group.get('name')}" if side else group.get("name", ""), group["subUnits"])
            )
    return [(name, [state.unit_map[unit_id] for unit_id in ids if unit_id in state.unit_map]) for name, ids in groups]


def spatial_illusions(store: ScenarioStore, root_unit: str | None = None, max_levels: int = 3) -> str:
    """generateSpatialIllusions: a unit and its subordinates ``max_levels`` deep, each with
    its name, base SIDC, fill colour, reinforced mark and additional information. The
    first root unit when none is given."""
    state = store.state
    if root_unit is None:
        root_unit = next((units[0]["id"] for _name, units in root_unit_groups(store) if units), None)
    if root_unit not in state.unit_map:
        raise ValueError(f"no unit with id {root_unit!r}" if root_unit else "the scenario has no units")

    def convert(unit: dict, level: int) -> dict:
        options = {"uniqueDesignation": unit.get("name"), "sidc": unit.get("sidc")}
        symbol_options = store.combined_symbol_options(unit["id"])
        if "fillColor" in symbol_options:
            options["fillColor"] = symbol_options["fillColor"]
        reinforced = REINFORCED_MARKS.get(unit.get("reinforcedStatus") or "None")
        if reinforced:
            options["reinforced"] = reinforced
        amplifiers = unit.get("textAmplifiers") or {}
        if "additionalInformation" in amplifiers:
            options["additionalInformation"] = amplifiers["additionalInformation"]
        below = [convert(state.unit_map[child], level + 1) for child in unit["subUnits"]] if level < max_levels else []
        return {"options": options, "subOrganizations": below}

    return json.dumps(convert(state.unit_map[root_unit], 0), indent=2, ensure_ascii=False)


#: textAmpMapInv for the text amplifiers the MilX export writes, in the order it writes them.
MILX_AMPLIFIERS = (
    ("higherFormation", "M"),
    ("staffComments", "G"),
    ("additionalInformation", "H"),
    ("uniqueDesignation", "T"),
)
# xast-util-to-xml's escapes: text escapes these, an attribute's value these.
_XML_TEXT = "&<"
_XML_ATTRIBUTE = '<&"'
_XML_NONCHARACTERS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _xml(value: str, subset: str) -> str:
    """xast-util-to-xml's escape: control characters but tab and line breaks dropped, and
    the characters in ``subset`` as upper-case hexadecimal references, &#x3C; for <."""
    return "".join(f"&#x{ord(char):X};" if char in subset else char for char in _XML_NONCHARACTERS.sub("", value))


def _milx_symbol(properties: dict, letter_sidc: Callable[[str], str]) -> str:
    """convertSymbol: the unit's letter SIDC with its fill colour, label and text
    amplifiers as MilX attributes, written as XML into MssStringXML's text."""
    attributes = {}
    fill = properties.get("fillColor")
    if fill:
        # convertColor: #rrggbb as $00bbggrr.
        attributes["XO"] = f"$00{fill[5:7]}{fill[3:5]}{fill[1:3]}"
    label = properties.get("shortName") or properties.get("name")
    if label:
        attributes["T"] = label
    for key, letter in MILX_AMPLIFIERS:
        if properties.get(key):
            attributes[letter] = properties[key]
    inner = "".join(
        f'<Attribute ID="{_xml(key, _XML_ATTRIBUTE)}">{_xml(_js_string(value), _XML_TEXT)}</Attribute>'
        for key, value in attributes.items()
    )
    symbol = f'<Symbol ID="{_xml(letter_sidc(properties["sidc"]), _XML_ATTRIBUTE)}">{inner}</Symbol>'
    return f"<MssStringXML>{_xml(symbol, _XML_TEXT)}</MssStringXML>"


def milx(
    store: ScenarioStore,
    letter_sidc: Callable[[str], str],
    include_units: bool = True,
    one_layer_per_side: bool = True,
) -> str:
    """generateMilx and toMilx: the units with a position now as MilX point graphics, in a
    layer per side or in one "Units" layer of the visible ones. ``letter_sidc`` turns a
    number SIDC into the letter code MilX reads (convert-symbology's
    convertNumberSidc2LetterSidc, which runs in the plugin's JavaScript engine)."""
    layers = []
    if include_units and one_layer_per_side:
        for side_id, side in store.state.side_map.items():
            units = [unit for unit, *_rest in store.walk_side(side_id) if (unit.get("_state") or {}).get("location")]
            layers.append((side.get("name", "Layer"), unit_features(store, units=units)))
    elif include_units:
        layers.append(("Units", unit_features(store)))
    written = []
    for name, features in layers:
        graphics = "".join(
            f"<MilXGraphic>\n{_milx_symbol(feature['properties'], letter_sidc)}\n"
            "<PointList>\n<Point>\n"
            f"<X>{_js_number(feature['geometry']['coordinates'][0])}</X>\n"
            f"<Y>{_js_number(feature['geometry']['coordinates'][1])}</Y>\n"
            "</Point>\n</PointList>\n</MilXGraphic>"
            for feature in features
        )
        written.append(
            f"<MilXLayer>\n  <Name>{_xml(_js_string(name), _XML_TEXT)}</Name>\n  <LayerType>Normal</LayerType>\n"
            f"<GraphicList>{graphics}</GraphicList>\n<CoordSystemType>WGS84</CoordSystemType>\n</MilXLayer>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n'
        '<MilXDocument_Layer xmlns="http://gs-soft.com/MilX/V3.1" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        "\n  <MssLibraryVersionTag>2022.04.12</MssLibraryVersionTag>\n  \n  "
        + "".join(written)
        + "\n</MilXDocument_Layer>"
    )
