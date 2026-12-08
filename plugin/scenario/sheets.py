"""Spreadsheets read the way ORBAT Mapper reads them with SheetJS 0.20.3: CSV, TSV and
XLSX workbooks as sheets of typed cells, and ``sheet_to_json``'s rows keyed by the first
row. Pure Python.

Two deliberate differences. SheetJS reads a CSV file without a byte order mark as
Latin-1, so the web app turns "Jääkäri" into "JÃ¤Ã¤kÃ¤ri"; here such bytes are UTF-8.
And SheetJS takes text such as 2/5, 3-1 or 10:00 for a date and the web app imports
its serial number; no field an import maps is a date, so such text stays text.
"""

from __future__ import annotations

import io
import math
import re
import xml.etree.ElementTree as ET  # nosec B405 - expat: no external entities, expansion capped
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

#: RBErr: the error texts a CSV cell or an XLSX error cell can hold, by code.
ERRORS = {
    "#NULL!": 0x00,
    "#DIV/0!": 0x07,
    "#VALUE!": 0x0F,
    "#REF!": 0x17,
    "#NAME?": 0x1D,
    "#NUM!": 0x24,
    "#N/A": 0x2A,
    "#GETTING_DATA": 0x2B,
    "#WTF?": 0xFF,
}
#: guess_seps, with the weights that break a tie in their count.
SEPARATORS = {",": 3, "\t": 2, ";": 1, "|": 0}
#: What JavaScript's trim() and Number() take for whitespace.
_JS_SPACE = "".join([" \t\n\v\f\r      　﻿", *map(chr, range(0x2000, 0x200B))])
_DECIMAL = re.compile(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_RADIX = re.compile(r"0([xX][0-9a-fA-F]+|[oO][0-7]+|[bB][01]+)")
_EXCEL_EPOCH = datetime(1899, 12, 30, tzinfo=timezone.utc)


@dataclass
class Cell:
    """A SheetJS cell: its type (s, n, b or e), value, and its text as the file has it."""

    t: str
    v: Any
    w: str


@dataclass
class Sheet:
    cells: dict[tuple[int, int], Cell] = field(default_factory=dict)
    #: The sheet's range, first row, first column, last row, last column; None when empty.
    ref: tuple[int, int, int, int] | None = None


@dataclass
class Workbook:
    sheet_names: list[str]
    sheets: dict[str, Sheet]


def js_trim(text: str) -> str:
    return text.strip(_JS_SPACE)


def _integral(value: float) -> float | int:
    """A JavaScript number as Python holds it: whole numbers as int, so they print as
    String(n) does."""
    if math.isfinite(value) and value.is_integer() and abs(value) < 2**53:
        return int(value)
    return value


def js_number(text: str) -> float:
    """Number(text): decimals, 0x, 0o and 0b literals and Infinity, NaN for the rest."""
    text = js_trim(text)
    if not text:
        return 0.0
    if _DECIMAL.fullmatch(text):
        return float(text)
    match = _RADIX.fullmatch(text)
    if match:
        return float(int(match.group(1)[1:], {"x": 16, "o": 8, "b": 2}[match.group(1)[0].lower()]))
    if text in ("Infinity", "+Infinity"):
        return math.inf
    if text == "-Infinity":
        return -math.inf
    return math.nan


def fuzzynum(text: str) -> float:
    """fuzzynum: a number, reading 1,234 as 1234, $5 as 5, 12% as 0.12 and (12) as -12."""
    value = js_number(text)
    if not math.isnan(value):
        return value if math.isfinite(value) else math.nan
    if not re.search(r"[0-9]", text):
        return value
    weight = 1

    def percent(_match) -> str:
        nonlocal weight
        weight *= 100
        return ""

    stripped = re.sub(r"%", percent, re.sub(r"([0-9]),([0-9])", r"\1\2", text).replace("$", ""))
    value = js_number(stripped)
    if not math.isnan(value):
        return value / weight

    def negative(match) -> str:
        nonlocal weight
        weight = -weight
        return match.group(1)

    stripped = re.sub(r"[(]([^()]*)[)]", negative, stripped, count=1)
    value = js_number(stripped)
    return value / weight if not math.isnan(value) else value


def _guess_separator(text: str) -> str:
    """guess_sep: the separator found most often outside quotes, by weight on a tie."""
    counts: dict[str, int] = {}
    quoted = False
    for char in text:
        if char == '"':
            quoted = not quoted
        elif not quoted and char in SEPARATORS:
            counts[char] = counts.get(char, 0) + 1
    if not counts:
        counts = dict(SEPARATORS)
    return max(counts, key=lambda sep: (counts[sep], SEPARATORS[sep]))


def _text_cell(text: str) -> Cell | None:
    """What dsv_to_sheet_str makes of one cell's text."""
    if text.startswith('"') and text.endswith('"'):
        text = text[1:-1].replace('""', '"')
    if not text:
        return None
    if not js_trim(text):
        return Cell("s", text, text)
    if text.startswith("="):
        if text[1:2] == '"' and text.endswith('"'):
            return Cell("s", text[2:-1].replace('""', '"'), text)
        return Cell("s", text, text)
    if text in ("TRUE", "FALSE"):
        return Cell("b", text == "TRUE", text)
    number = fuzzynum(text)
    if not math.isnan(number):
        return Cell("n", _integral(number), text)
    if text.startswith("#") and text in ERRORS:
        return Cell("e", ERRORS[text], text)
    return Cell("s", text, text)


def read_text(text: str) -> Workbook:
    """dsv_to_sheet_str: delimited text, its separator named by a sep= line or guessed,
    as the one sheet Sheet1. A quote only opens quoting at the start of a cell."""
    separator = ""
    if text[:4] == "sep=":
        if text[5:7] == "\r\n":
            separator, text = text[4], text[7:]
        elif text[5:6] in ("\r", "\n"):
            separator, text = text[4], text[6:]
    separator = separator or _guess_separator(text[:1024])
    sheet = Sheet()
    row = column = last_row = last_column = 0
    start = 0
    quoted = False
    start_char = text[:1]
    end = 0
    length = len(text)

    def finish(char: str) -> None:
        nonlocal start, start_char, row, column, last_row, last_column
        cell_text = text[start:end]
        if cell_text.endswith("\r"):
            cell_text = cell_text[:-1]
        cell = _text_cell(cell_text)
        if cell is not None:
            sheet.cells[(row, column)] = cell
        start = end + 1
        start_char = text[start : start + 1]
        last_column = max(last_column, column)
        last_row = max(last_row, row)
        if char == separator:
            column += 1
        else:
            column = 0
            row += 1

    char = ""
    while end < length:
        char = text[end]
        if char == '"':
            if start_char == '"':
                quoted = not quoted
        elif char == "\r":
            if not quoted:
                if text[end + 1 : end + 2] == "\n":
                    end += 1
                finish(char)
        elif char in (separator, "\n"):
            if not quoted:
                finish(char)
        end += 1
    if end - start > 0:
        finish(char)
    sheet.ref = (0, 0, last_row, last_column)
    return Workbook(["Sheet1"], {"Sheet1": sheet})


def decode_text(data: bytes) -> str:
    """A text file's characters: UTF-16 by its byte order mark, otherwise UTF-8 (without
    the mark), Latin-1 when the bytes are not UTF-8."""
    if data[:2] == b"\xff\xfe":
        return data[2:].decode("utf-16-le", "replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("latin-1")


# -- XLSX ----------------------------------------------------------------------------------


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _children(element, name: str) -> list:
    return [child for child in element if _local(child.tag) == name]


def _unescape(text: str) -> str:
    """unescapexml's _xHHHH_ escapes, which keep characters XML cannot hold."""
    return re.sub(r"_x([0-9A-Fa-f]{4})_", lambda match: chr(int(match.group(1), 16)), text)


def _string_item(element) -> str:
    """parse_si: a shared or inline string, its rich text runs joined, phonetic runs left out."""
    parts = []
    for child in element:
        name = _local(child.tag)
        if name == "t":
            parts.append(child.text or "")
        elif name == "r":
            parts.extend(t.text or "" for t in _children(child, "t"))
    return _unescape("".join(parts))


def _address(ref: str) -> tuple[int, int]:
    match = re.fullmatch(r"\$?([A-Za-z]+)\$?([0-9]+)", ref)
    if not match:
        raise ValueError(f"not a cell address: {ref}")
    column = 0
    for letter in match.group(1).upper():
        column = column * 26 + ord(letter) - 64
    return int(match.group(2)) - 1, column - 1


def _number_text(value: float) -> str:
    """A number cell's text in the General format, as String(n) writes common numbers."""
    if isinstance(value, int):
        return str(value)
    text = repr(value)
    return text[:-2] if text.endswith(".0") else text


def _xlsx_cell(element, shared: list[str]) -> Cell | None:
    kind = element.get("t", "n")
    value_element = next(iter(_children(element, "v")), None)
    value = value_element.text if value_element is not None else None
    if kind == "inlineStr":
        inline = next(iter(_children(element, "is")), None)
        text = _string_item(inline) if inline is not None else ""
        return Cell("s", text, text)
    if value is None:
        return Cell("s", "", "") if kind == "str" and value_element is not None else None
    if kind == "s":
        text = shared[int(value)] if value.strip().isdigit() and int(value) < len(shared) else ""
        return Cell("s", text, text)
    if kind == "str":
        text = _unescape(value)
        return Cell("s", text, text)
    if kind == "b":
        flag = value.strip() in ("1", "true", "TRUE")
        return Cell("b", flag, "TRUE" if flag else "FALSE")
    if kind == "e":
        return Cell("e", ERRORS.get(value, value), value)
    if kind == "d":
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        serial = _integral((moment - _EXCEL_EPOCH).total_seconds() / 86400)
        return Cell("n", serial, value)
    number = _integral(float(value))
    return Cell("n", number, _number_text(number))


def _xlsx_sheet(xml: bytes, shared: list[str]) -> Sheet:
    root = ET.fromstring(xml)  # nosec B314
    sheet = Sheet()
    dimension = next((e for e in root.iter() if _local(e.tag) == "dimension"), None)
    data = next((e for e in root if _local(e.tag) == "sheetData"), None)
    row_index = -1
    for row in _children(data, "row") if data is not None else []:
        row_index = int(row.get("r")) - 1 if row.get("r") else row_index + 1
        column_index = -1
        for element in _children(row, "c"):
            if element.get("r"):
                row_index, column_index = _address(element.get("r"))
            else:
                column_index += 1
            cell = _xlsx_cell(element, shared)
            if cell is not None:
                sheet.cells[(row_index, column_index)] = cell
    if dimension is not None and dimension.get("ref"):
        corners = [_address(part) for part in dimension.get("ref").split(":")]
        sheet.ref = (*corners[0], *corners[-1])
    elif sheet.cells:
        rows = [r for r, _c in sheet.cells]
        columns = [c for _r, c in sheet.cells]
        sheet.ref = (min(rows), min(columns), max(rows), max(columns))
    return sheet


def _relations(archive: zipfile.ZipFile, path: str) -> dict[str, tuple[str, str]]:
    """A part's relationships, by id: their type's last word and their target's path."""
    folder, name = path.rsplit("/", 1) if "/" in path else ("", path)
    rels_path = f"{folder}/_rels/{name}.rels" if folder else f"_rels/{name}.rels"
    if rels_path not in archive.namelist():
        return {}
    result = {}
    for rel in ET.fromstring(archive.read(rels_path)):  # nosec B314
        target = rel.get("Target", "")
        if target.startswith("/"):
            target = target[1:]
        elif folder:
            target = f"{folder}/{target}"
        parts: list[str] = []
        for part in target.split("/"):
            if part == "..":
                parts = parts[:-1]
            elif part not in ("", "."):
                parts.append(part)
        result[rel.get("Id")] = (rel.get("Type", "").rsplit("/", 1)[-1], "/".join(parts))
    return result


def read_xlsx(data: bytes) -> Workbook:
    """An XLSX workbook's sheets in their order, with the cells SheetJS reads by default:
    shared and inline strings, numbers (dates stay serial numbers), booleans and errors."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        office = next(
            (target for kind, target in _relations(archive, ".rels").values() if kind == "officeDocument"),
            "xl/workbook.xml",
        )
        relations = _relations(archive, office)
        shared: list[str] = []
        for kind, target in relations.values():
            if kind == "sharedStrings" and target in archive.namelist():
                shared = [_string_item(item) for item in ET.fromstring(archive.read(target))]  # nosec B314
        names: list[str] = []
        sheets: dict[str, Sheet] = {}
        workbook = ET.fromstring(archive.read(office))  # nosec B314
        listed = next((e for e in workbook if _local(e.tag) == "sheets"), [])
        for entry in listed:
            rel_id = next((value for key, value in entry.attrib.items() if _local(key) == "id"), None)
            target = relations.get(rel_id, ("", ""))[1]
            name = entry.get("name", "")
            names.append(name)
            sheets[name] = _xlsx_sheet(archive.read(target), shared) if target in archive.namelist() else Sheet()
    return Workbook(names, sheets)


def read_workbook(data: bytes) -> Workbook:
    """A file's workbook: XLSX by its zip signature, otherwise delimited text."""
    if data[:2] == b"PK":
        return read_xlsx(data)
    return read_text(decode_text(data))


# -- rows ----------------------------------------------------------------------------------


def sheet_to_json(sheet: Sheet) -> list[dict]:
    """sheet_to_json: a dict for each row after the first with a value, keyed by the first
    row's text: __EMPTY for a missing cell, a repeated text numbered Name_1, Name_2."""
    if sheet.ref is None:
        return []
    first_row, first_column, last_row, last_column = sheet.ref
    keys: dict[int, str] = {}
    counts: dict[str, int] = {}
    for column in range(first_column, last_column + 1):
        cell = sheet.cells.get((first_row, column))
        text = "__EMPTY" if cell is None else cell.w
        counter = counts.get(text, 0)
        key = text
        if not counter:
            counts[text] = 1
        else:
            while True:
                key = f"{text}_{counter}"
                counter += 1
                if key not in counts:
                    break
            counts[text] = counter
            counts[key] = 1
        keys[column] = key
    rows = []
    for row in range(first_row + 1, last_row + 1):
        values: dict = {}
        empty = True
        for column in range(first_column, last_column + 1):
            cell = sheet.cells.get((row, column))
            if cell is None:
                continue
            if cell.t == "e":
                # #NULL! reads as null; every other error is left out.
                if cell.v == 0:
                    values[keys[column]] = None
                continue
            values[keys[column]] = cell.v
            empty = False
        if not empty:
            rows.append(values)
    return rows


def sheet_headers(sheet: Sheet) -> list[str]:
    """useSheetData's headers: the first row's texts that are not blank, numbers left out."""
    if sheet.ref is None:
        return []
    first_row, first_column, _last_row, last_column = sheet.ref
    headers = []
    for column in range(first_column, last_column + 1):
        cell = sheet.cells.get((first_row, column))
        if cell is not None and cell.t == "s" and js_trim(cell.v):
            headers.append(cell.v)
    return headers
