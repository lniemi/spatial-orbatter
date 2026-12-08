#!/usr/bin/env python3
"""End-to-end smoke run against a development QGIS (compose or run-local.sh).

Builds a small scenario through the remote-control API the way a user would in the
editor, moves time, exports every format, reopens the saved file, clicks through the
editor's tabs, and fails on any API error or any warning in the QGIS message log.

    smoke.py            # exit status 0 when everything held
"""

import json
import sys
import tempfile
from pathlib import Path

import rc

FAILURES: list[str] = []
T0 = "2026-01-10T06:00:00Z"
T1 = "2026-01-10T12:00:00Z"


def step(name: str, method: str, params: dict | None = None):
    try:
        result = rc.call(method, params or {})
    except SystemExit as error:  # rc.call exits on a JSON-RPC error
        FAILURES.append(f"{name}: {method} -> {error}")
        print(f"FAIL {name}: {error}")
        return None
    except Exception as error:
        FAILURES.append(f"{name}: {method} -> {error!r}")
        print(f"FAIL {name}: {error!r}")
        return None
    print(f"ok   {name}")
    return result


def check(name: str, condition: bool, detail: str = "") -> None:
    if condition:
        print(f"ok   {name}")
    else:
        FAILURES.append(f"{name} {detail}")
        print(f"FAIL {name} {detail}")


def log_problems(label: str) -> None:
    messages = rc.call("dev.messages") or []
    bad = [m for m in messages if str(m.get("level", "")).lower() not in ("info", "success", "0", "3")]
    # Python warnings from QGIS's own code (deprecations in its bundled plugins) are not ours.
    bad = [m for m in bad if m.get("tag") != "Python warning" or "spatial-orbatter" in str(m.get("message"))]
    # QGIS 4.4 says at every start that DB Manager is no longer bundled.
    bad = [m for m in bad if not str(m.get("message")).startswith("DB Manager")]
    for message in bad:
        FAILURES.append(f"message log after {label}: {json.dumps(message)[:600]}")
        print(f"FAIL log after {label}: {json.dumps(message)[:1500]}")


def main() -> int:
    step("new scenario", "scenario.new")
    sides = step("sides", "sides.list") or []
    if not sides:
        side = step("add side", "side.add", {"data": {"name": "Blue", "standardIdentity": "3"}})
        sides = step("sides again", "sides.list") or []
    check("has a side", bool(sides))
    if not sides:
        return 1
    side_id = sides[0]["id"]
    step("time", "time.set", {"t": T0})

    brigade = step(
        "add brigade",
        "unit.add",
        {
            "parentId": side_id,
            "unit": {"name": "1st Brigade", "sidc": "10031000181211000000"},
            "location": [24.94, 60.17],
            "t": T0,
        },
    )
    battalion = None
    if brigade:
        battalion = step(
            "add battalion",
            "unit.add",
            {
                "parentId": brigade["id"],
                "unit": {"name": "1st Battalion", "sidc": "10031000161211000000", "shortName": "1 Bn"},
                "location": [25.1, 60.3],
                "t": T0,
            },
        )
    if battalion:
        step("move battalion", "unit.move", {"id": battalion["id"], "location": [25.6, 60.5], "t": T1})
        step("rename battalion", "unit.update", {"id": battalion["id"], "data": {"name": "1st Jaeger Battalion"}})
        step("unit details", "unit.get", {"id": battalion["id"]})
    step("event", "scenarioEvent.add", {"event": {"title": "H-hour", "startTime": T1}})
    step("events", "scenarioEvents.list")

    layer = step("feature layer", "layer.add", {"data": {"name": "Graphics"}})
    feature_id = None
    if layer:
        made = step(
            "polygon feature",
            "feature.add",
            {
                "layerId": layer["id"],
                "feature": {
                    "name": "AO North",
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [[[24.8, 60.1], [25.4, 60.1], [25.4, 60.4], [24.8, 60.4], [24.8, 60.1]]],
                    },
                },
            },
        )
        feature_id = made and made["id"]
        step(
            "line feature",
            "feature.add",
            {
                "layerId": layer["id"],
                "feature": {
                    "name": "Route",
                    "geometry": {"type": "LineString", "coordinates": [[24.9, 60.2], [25.6, 60.5]]},
                },
            },
        )
        if feature_id:
            step(
                "buffer transform",
                "feature.transform",
                {"ids": [feature_id], "layerId": layer["id"], "operations": [{"transform": "buffer"}]},
            )
    kinds = step("control measure kinds", "controlMeasures.kinds")
    step("layers", "layers.list")
    step("map settings", "mapSettings.get")
    step("base map", "baseMap.get")

    for moment in (T0, "2026-01-10T09:00:00Z", T1):
        step(f"time {moment}", "time.set", {"t": moment})
    units = step("units", "units.list") or []
    check("two units", len(units) == 2, f"got {len(units)}")
    if battalion:
        moved = next((u for u in units if u["id"] == battalion["id"]), {})
        check("battalion is at its second position", moved.get("location") == [25.6, 60.5], str(moved.get("location")))

    step("undo", "history.undo")
    step("redo", "history.redo")
    log_problems("building")

    for kind in ("orbatmapper", "geojson", "kml", "kmz", "xlsx", "csv", "milx"):
        params = {"format": kind}
        if kind == "geojson":
            params["includeFeatures"] = True
        step(f"export {kind}", "scenario.export", params)
    log_problems("exports")

    with tempfile.TemporaryDirectory() as folder:
        path = str(Path(folder) / "smoke.json")
        step("save", "scenario.save", {"path": path})
        saved = Path(path)
        check("saved file exists", saved.exists())
        step("new scenario before reopen", "scenario.new")
        reopened = step("reopen", "scenario.open", {"path": path})
        if reopened:
            check("reopened with two units", reopened.get("units") == 2, str(reopened))
            check("reopened with the event", reopened.get("events") == 1, str(reopened))
    log_problems("save and reopen")

    for target in ("screen", "main", "map"):
        try:
            png = rc.fetch(f"/screenshot?target={target}")
            check(f"screenshot {target}", png[:4] == b"\x89PNG" and len(png) > 2000, f"{len(png)} bytes")
        except Exception as error:
            check(f"screenshot {target}", False, repr(error))
    step("widgets", "dev.widgets", {"depth": 3})
    log_problems("screenshots")

    print()
    if FAILURES:
        print(f"{len(FAILURES)} failed:")
        for failure in FAILURES:
            print(" -", failure)
        return 1
    print(f"all held (control measure kinds: {len(kinds or [])})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
