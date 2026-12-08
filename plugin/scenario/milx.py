"""MilX layers read as the web app reads them to import: readMilX.ts and importMilxString
(src/importexport/milx, src/composables/scenarioImport.ts). Each MilXLayer's point
graphics come with the attributes of their symbol, and the letter SIDC is turned into a
number one by ``number_sidc``, convert-symbology in the plugin's JavaScript engine. Pure
Python, no QGIS; minidom reads the XML as a browser's DOM would.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from xml.dom import Node, minidom  # nosec B408 - expat: no external entities, expansion capped
from xml.parsers.expat import ExpatError

#: textAmpMap for the attributes the import keeps, in its order.
TEXT_AMPLIFIERS = {"M": "higherFormation", "G": "staffComments", "H": "additionalInformation"}
REINFORCED = {"RD": "ReinforcedReduced", "R": "Reinforced", "D": "Reduced"}


def _parse(text: str) -> Any:
    # Expat fetches no external entities and caps expansion, as for the other readers.
    return minidom.parseString(text.encode("utf-8"))  # noqa: S318  # nosec B318


def _text(node: Any) -> str:
    """nodeValue: the text in the node and all it holds, "" for none."""
    if node is None:
        return ""
    if node.nodeType in (Node.TEXT_NODE, Node.CDATA_SECTION_NODE):
        return node.data
    return "".join(_text(child) for child in node.childNodes if child.nodeType != Node.COMMENT_NODE)


def _first(node: Any, name: str) -> Any:
    found = node.getElementsByTagName(name)
    return found[0] if found else None


def _number(text: str) -> float:
    """JavaScript's unary plus: "" is 0, anything but a number NaN."""
    if not text.strip():
        return 0.0
    try:
        return float(text)
    except ValueError:
        return float("nan")


def _symbol(graphic: Any) -> dict:
    """getSymbol: the Symbol's ID and attributes, from the XML inside MssStringXML. XML
    that cannot be read gives an empty ID, where the web app stops with an error."""
    try:
        inner = _parse(_text(_first(graphic, "MssStringXML")))
    except ExpatError:
        return {"ID": ""}
    symbol = _first(inner, "Symbol")
    if symbol is None:
        return {"ID": ""}
    attributes = {element.getAttribute("ID"): _text(element) for element in symbol.getElementsByTagName("Attribute")}
    return {"ID": symbol.getAttribute("ID") or "", **attributes}


def _graphic(node: Any) -> dict:
    """getGraphic: a point for one Point, a line for more."""
    points = [
        [_number(_text(_first(point, "X"))), _number(_text(_first(point, "Y")))]
        for point in node.getElementsByTagName("Point")
    ]
    geometry = (
        {"type": "Point", "coordinates": points[0]}
        if len(points) == 1
        else {"type": "LineString", "coordinates": points}
    )
    return {"type": "Feature", "geometry": geometry, "properties": _symbol(node)}


def _color(value: str) -> str:
    """convertColor: MilX's $aabbggrr as #rrggbb."""
    return f"#{value[7:9]}{value[5:7]}{value[3:5]}"


def _converted(properties: dict, number_sidc: Callable[[str], str]) -> dict:
    """convertProperties: what the web app makes a unit of, beside the original attributes."""
    converted = {"sidc": number_sidc(properties.get("ID") or ""), "name": ""}
    if properties.get("T"):
        converted["name"] = properties["T"]
    if properties.get("M"):
        converted["higherFormation"] = properties["M"]
    if properties.get("XO"):
        converted["fillColor"] = _color(properties["XO"])
    if properties.get("F") in REINFORCED:
        converted["reinforcedStatus"] = REINFORCED[properties["F"]]
    for key, name in TEXT_AMPLIFIERS.items():
        if key in properties:
            converted[name] = properties[key]
    return {"convertedProperties": converted, "originalProperties": properties}


def read_layers(text: str, number_sidc: Callable[[str], str]) -> list[dict]:
    """importMilxString: the layers with point graphics, each ``{name, features}``, a layer
    without a name called "no name"."""
    try:
        document = _parse(text)
    except ExpatError as error:
        raise ValueError(f"Could not parse MilX: {error}") from error
    layers = []
    for layer in document.getElementsByTagName("MilXLayer"):
        graphics = [_graphic(graphic) for graphic in layer.getElementsByTagName("MilXGraphic")]
        features = [
            {**graphic, "properties": _converted(graphic["properties"], number_sidc)}
            for graphic in graphics
            if graphic["geometry"]["type"] == "Point"
        ]
        if features:
            layers.append({"name": _text(_first(layer, "Name")) or "no name", "features": features})
    return layers
