"""Control measures' fill-pattern tiles, as tactical-draw's makeFillPatternImage makes
them for the web app's MapLibre map: one seamless tile of a hatch or mine pattern in one
colour, rasterized pixel by pixel from the library's pattern definitions
(FILL_PATTERN_DEFINITIONS), straight RGBA with no canvas involved."""

from __future__ import annotations

import math
import re

#: A tile's edge in CSS pixels before the pixel ratio scales it.
BASE_TILE_SIZE = 32


def tile_size(pixel_ratio: float) -> int:
    """fillPatternImageDimension: a power of two, as WebGL wraps textures."""
    target = BASE_TILE_SIZE * max(1, _js_round(pixel_ratio))
    return 2 ** math.ceil(math.log2(target))


def _js_round(value: float) -> int:
    return math.floor(value + 0.5)


def _float(text: str) -> float:
    match = re.match(r"\s*[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?", text)
    return float(match.group(0)) if match else math.nan


def parse_color(color: str) -> tuple[float, float, float, float]:
    """parseColor: hex or rgb()/rgba() channels, alpha 0 to 1; opaque black otherwise."""
    text = color.strip()
    if text.startswith("#"):
        hex_digits = text[1:]
        if len(hex_digits) == 3:
            return (*(int(digit * 2, 16) for digit in hex_digits), 1.0)
        if len(hex_digits) in (6, 8):
            channels = [int(hex_digits[i : i + 2], 16) for i in range(0, len(hex_digits), 2)]
            alpha = channels[3] / 255 if len(channels) == 4 else 1.0
            return (*channels[:3], alpha)
    match = re.fullmatch(r"rgba?\(([^)]+)\)", text, re.IGNORECASE)
    if match:
        parts = [part.strip() for part in match.group(1).split(",")]
        red, green, blue = (_float(parts[i]) if i < len(parts) else 0.0 for i in range(3))
        alpha = _float(parts[3]) if len(parts) > 3 else 1.0
        return red, green, blue, alpha if math.isfinite(alpha) else 1.0
    return 0.0, 0.0, 0.0, 1.0


def _segment_coverage(x, y, ax, ay, bx, by, width) -> float:
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    t = min(1.0, max(0.0, ((x - ax) * dx + (y - ay) * dy) / length2)) if length2 > 0 else 0.0
    return min(1.0, max(0.0, width / 2 + 0.5 - math.hypot(x - (ax + t * dx), y - (ay + t * dy))))


def _cubic_point(t, p0, p1, p2, p3):
    u = 1 - t
    return (
        u * u * u * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t * t * t * p3[0],
        u * u * u * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t * t * t * p3[1],
    )


def _dash_segments(segments: list, dash: list) -> list:
    if not dash:
        return list(segments)
    result = []
    dash_index, remaining, drawing = 0, dash[0], True
    for ax, ay, bx, by in segments:
        dx, dy = bx - ax, by - ay
        length = math.hypot(dx, dy)
        walked = 0.0
        while walked < length - 1e-9:
            step = min(remaining, length - walked)
            if drawing:
                t0, t1 = walked / length, (walked + step) / length
                result.append((ax + dx * t0, ay + dy * t0, ax + dx * t1, ay + dy * t1))
            walked += step
            remaining -= step
            if remaining <= 1e-9:
                dash_index = (dash_index + 1) % len(dash)
                drawing = dash_index % 2 == 0
                remaining = dash[dash_index]
    return result


def _path_segments(command: dict, scale: float) -> list:
    segments = []
    current = start = None
    for operation in command["operations"]:
        kind = operation["type"]
        if kind == "move":
            current = start = (operation["to"][0] * scale, operation["to"][1] * scale)
        elif kind == "line" and current:
            following = (operation["to"][0] * scale, operation["to"][1] * scale)
            segments.append((*current, *following))
            current = following
        elif kind == "cubic" and current:
            control1 = (operation["control1"][0] * scale, operation["control1"][1] * scale)
            control2 = (operation["control2"][0] * scale, operation["control2"][1] * scale)
            end = (operation["to"][0] * scale, operation["to"][1] * scale)
            previous = current
            for index in range(1, 17):
                following = _cubic_point(index / 16, current, control1, control2, end)
                segments.append((*previous, *following))
                previous = following
            current = end
        elif kind == "close" and current and start:
            if current != start:
                segments.append((*current, *start))
            current = start
    dash = ((command["paint"].get("stroke") or {}).get("dash")) or None
    return _dash_segments(segments, [value * scale for value in dash]) if dash else segments


def _raster_commands(definition: dict, coordinate_scale: float, paint_scale: float) -> list:
    commands = []
    for command in definition["commands"]:
        stroke = command["paint"].get("stroke")
        if command["type"] == "circle":
            commands.append(
                {
                    "type": "circle",
                    "cx": command["center"][0] * coordinate_scale,
                    "cy": command["center"][1] * coordinate_scale,
                    "radius": command["radius"] * paint_scale,
                    "fill": command["paint"].get("fill") is not None,
                    "strokeWidth": max(1, stroke["width"] * paint_scale) if stroke else 0,
                }
            )
        elif stroke:
            commands.append(
                {
                    "type": "path",
                    "segments": _path_segments(command, coordinate_scale),
                    "strokeWidth": max(1, stroke["width"] * paint_scale),
                }
            )
    return commands


def _coverage(x: float, y: float, command: dict) -> float:
    if command["type"] == "circle":
        distance = math.hypot(x - command["cx"], y - command["cy"])
        fill = min(1.0, max(0.0, command["radius"] + 0.5 - distance)) if command["fill"] else 0.0
        width = command["strokeWidth"]
        stroke = min(1.0, max(0.0, width / 2 + 0.5 - abs(distance - command["radius"]))) if width else 0.0
        return max(fill, stroke)
    width = command["strokeWidth"]
    return max(
        (_segment_coverage(x, y, *segment, width) for segment in command["segments"]),
        default=0.0,
    )


def tile(definition: dict, color: str, pixel_ratio: float = 2) -> tuple[int, bytes]:
    """makeFillPatternImage: the tile's edge in pixels and its straight RGBA bytes. The
    web app's adapter asks for pixel ratio 2 and draws the tile at half size."""
    size = tile_size(pixel_ratio)
    coordinate_scale = size / BASE_TILE_SIZE
    mine = definition["id"].startswith("mine-")
    commands = _raster_commands(
        definition, coordinate_scale, coordinate_scale if mine else max(1, _js_round(pixel_ratio))
    )
    tile_width = definition["tile"]["width"] * coordinate_scale
    tile_height = definition["tile"]["height"] * coordinate_scale
    red, green, blue, alpha = parse_color(color)
    channels = [_clamp_byte(red), _clamp_byte(green), _clamp_byte(blue)]
    data = bytearray(size * size * 4)
    for y in range(size):
        local_y = (y + 0.5) % tile_height
        for x in range(size):
            local_x = (x + 0.5) % tile_width
            coverage = max((_coverage(local_x, local_y, command) for command in commands), default=0.0)
            index = (y * size + x) * 4
            data[index : index + 3] = bytes(channels)
            data[index + 3] = _clamp_byte(_js_round(255 * alpha * coverage))
    return size, bytes(data)


def _clamp_byte(value: float) -> int:
    """Uint8ClampedArray's store: NaN as 0, rounded half to even, within 0 to 255."""
    if not math.isfinite(value):
        return 0 if math.isnan(value) or value < 0 else 255
    return min(255, max(0, round(value)))
