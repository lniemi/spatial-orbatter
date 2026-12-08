---
title: Remote control
---

# Remote control

Spatial Orbatter can let other programs on the same computer work with the scenario open
in its ORBAT Mapper editor: read it, edit it, move the clock, and follow every change as it
happens. A program's edit is the same undoable step a user's click would be, and the map and
panels update as it lands.

The API is local HTTP on `127.0.0.1`. It speaks JSON-RPC 2.0 for calls and Server-Sent
Events for changes, so any language with an HTTP client can use it.

## Switching it on

In QGIS, open **Plugins › spatial-orbatter › Plugin Settings…** and find **Remote control**:

1. Tick **Let other programs control Spatial Orbatter**. The line below says
   `Listening on 127.0.0.1:8765.` once it runs.
2. Change **Port** if 8765 is taken; the API restarts on the new one.
3. **Copy** the token and give it to the program. **New token** replaces it, and programs
   holding the old one lose access.

For automated setups, the environment can start it instead: `SPATIAL_ORBATTER_RC_TOKEN` sets
the token (and switches the API on), `SPATIAL_ORBATTER_RC_PORT` the port. The Settings tab
then shows the environment in charge and changes nothing.

## Security

- It listens on `127.0.0.1` only, never on the network.
- Every request carries the token, as `Authorization: Bearer <token>`, or as
  `?access_token=<token>` for clients that cannot set headers. Anyone with the token can
  edit the scenario, so keep it like a password.
- Requests whose `Host` header is not `127.0.0.1`, `localhost` or `::1` are refused, so a web
  page cannot reach the API by pointing a domain name at the local address.
- No method runs code that a caller sends.
- The API sends no CORS headers: it is meant for programs, not for pages in a browser.

## Endpoints

| Request | What it does |
|---|---|
| `POST /rpc` | A JSON-RPC 2.0 request, or a batch (a JSON array of them) |
| `GET /status` | Plugin and QGIS versions, the project's and the map's CRS, scale, whether the map is drawing, the layers, and every method name |
| `GET /screenshot?target=main&width=1200` | A PNG of `main` (the QGIS window), `map`, `screen`, `active` (the dialog in front) or `widget:<objectName>` (one widget) |
| `GET /events` | The change stream, as Server-Sent Events (below) |

## Methods

Call them through `POST /rpc`:

```json
{"jsonrpc": "2.0", "id": 1, "method": "unit.move", "params": {"id": "Ev1wliqyqA", "location": [-57.8, -51.7]}}
```

Times are epoch milliseconds or ISO 8601 strings; `t` defaults to the scenario's current time.
Locations are `[longitude, latitude]` in WGS 84.

| Method | Params | Result |
|---|---|---|
| `status` | | As `GET /status` |
| `screenshot` | `target`, `width` | `{width, height, png_base64}` |
| `editor.show` | | Opens the editor's panels; returns `{shown: true}` |
| `scenario.new` | | An empty scenario; returns `scenario.info` |
| `scenario.open` | `scenario` (the file's JSON) or `path` (a file on this computer); `password` for an encrypted scenario, which opens without a file so Save asks where to write it, and gets no recovery draft | Returns `scenario.info` |
| `scenario.get` | | The whole scenario in ORBAT Mapper's file format (version 3.7.0) |
| `scenario.save` | `path` (optional after the first save) | `{path}` |
| `drafts.list` | | The recovery drafts of unsaved work, newest first: `{scenarioId, name, filePath, savedAt}` each, with `offered` (a time stamp) on one set aside for an offer |
| `drafts.flush` | | Writes the open scenario's pending draft now; returns `{drafts}` |
| `drafts.restore` | `scenarioId`, `offered` (which set-aside draft; the scenario's newest unless given) | Opens that draft as the scenario, unsaved; returns `scenario.info` |
| `drafts.discard` | `scenarioId`, `offered` (the newest set-aside one, else the open scenario's own, unless given) | Deletes that draft; returns `{drafts}` |
| `scenario.export` | `format`: `geojson`, with `includeUnits` and `includeId` (both true unless false), `includeFeatures` and `includeIdInProperties`; `kml`, with `includeUnits`, `useShortName` and `useRadioFolder` (true unless false), `includeFeatures`, `includeSelectedUnitsOnly` (the current selection), `folderMode` (`one`, `side` or `sideGroup`) and `timeMode` (`current`, `event` with `exportEventId`, the first event unless given, or `multiple` with `exportEventIds`); `kmz`, as `kml` plus `controlMeasureLabelMode` (`native`, the default, or `rendered`, each label an embedded picture turned as drawn), `embedIcons` and `drawSymbolOutline` (true unless false), `renderAmplifiers`, `renderCustomIconLabels` (the unit's label drawn into a custom symbol's picture), `labelScale` (1) and `iconScale` (1.5); `csv`, with `columns` (a list out of `id`, `name`, `sidc`, `shortName`, `description`, `url`, `location`, `_pid`, `sideId`, `sideName`, all by default), `separator` (`,`, `\t` or `;`) and `locationFormat` (`json`, `latlon`, `lonlat`, `mgrs`, `dms` or `dd`); `xlsx`, with `columns` and `locationFormat` as for `csv` and `oneSheetPerSide` (true unless false); `milx`, with `includeUnits` and `oneFolderPerSide` (both true unless false); `unitgenerator`, with `rootUnit` (the first root unit unless given) and `maxLevels` (3); or `orbatmapper`, encrypted as the web app's Download encrypted scenario encrypts it when `password` is given, with `description` in its readable header | `{format, content}`: the file's text as the web app's Export scenario data writes it (an XLSX workbook or a KMZ base64-encoded, with `encoding: "base64"`; a KMZ also lists `warnings`); GeoJSON has the units with a position now, then the features, then each control measure's drawn parts; KML and KMZ put a control measure's parts in its layer's folder, styled as the web app styles them; CSV a row for every unit of every side, depth first; MilX the units with a position now as point graphics, a layer per side or one for all; `unitgenerator` the unit's hierarchy for the Spatial Illusions ORBAT builder |
| `scenario.import` | `content` (the data as text, with `name`, a file name that helps the guess) or `path`, `format` (guessed as the web app guesses unless given), `parentId` (the first root unit unless given); for `unitgenerator` also `useFillColor` and `expandStacked` (true unless false); for `geojson` and `gpx` also `mode` (`features`, the default, `units` or `unit-tracks`), `select` (feature indices, all unless given), `nameColumn` and `symbolColumn` (guessed as the web app guesses), `layerId` (the first feature layer unless given) and `trackUnits` (a unit id per track, the first root unit unless given); for `kml` (a KML, or a KMZ by `path`) also `layerName` (the file's name unless given), `excludeFolders` (folder names as the dialog lists them, "Area / Sector") and `extractStyles` and `showPointNames` (true unless false); for `milx` also `select` (point graphics by index across the layers, all unless given); for `image` (by `path`) also `layerName`; for `orbatmapper` (another scenario, or `orbatmapper-encrypted` with its `password`) `importType`: `side` (the default) or `group`, merged in as the web app plans it, with `scopeId` (the file's first side or group unless given), `action` (`update`, `replace` or `copy`), `content` (`units-and-state`, `units-only` or `state-only`), `states` (`replace` or `add_new`), `selectedIds` (every unit in the scope unless given), `targetSideId` (a copied or new group's side, the first side unless given) and `dryRun`; `layers`, with `layerIds` (all overlay layers unless given) and `replaceLayerIds`; or `equipment`, `personnel`, `statuses`, `supplyCategories` or `customSymbols`, with `names` (all unless given); for `csv`, `tsv` and `xlsx` (spreadsheets, read as the web app's SheetJS reads them) `sheet` (the first unless given), `mode` (`add`, the default, or `update`), `columns` (a header or null for any of `name`, `shortName`, `icon`, `echelon`, `parentId`, `description`, `externalUrl`, guessed as the dialog guesses them when adding, none when updating), `idMode` (`autogenerate` or `mapped`), `idColumn`, `parentMatchColumn`, `coordinateMode` (`none`, `separate` or `combined`), `latitudeColumn`, `longitudeColumn`, `positionColumn`, `coordinateFormat` (`LatLon`, `LonLat`, `MGRS`, `DMS` or `JSON`), `timeMode` (`current` or `event` with `eventId`), for updating `matchBy` (`id` or `name`) and `matchColumn`, and `dryRun`; an ODIN DRAGON export (an XLSX whose first sheet is UNIT INFO) takes `parentId`, `expandTemplates`, `includeEquipment` and `includePersonnel` (true unless false) and `dryRun` | `{format, added}`, the new units' or features' ids, for tracks `{format, mode, positions, skipped}`, for KML and images `{format, layerId}`, the new map layer, which keeps the KML (with a KMZ's pictures) or the picture inside it; for a merged side or group `{format, importType, scopeId, summary, changes, errors, ignored, dependencies, hasChanges, applied}`, each change with the web app's `descriptions`, applied only when the plan has changes and no errors; for layers `{importedLayerIds, importedItemIds}`; for catalogues `added`, the names new to the scenario; for spreadsheets `{format, mode, sheet, sheets, rows, mapping}` with `valid` and `added` when adding, `matchColumn`, `matched`, `changed`, `changes` and `updated` when updating, for ODIN `{format, dialect, units, added}`; one undo step. So far `unitgenerator` (Spatial Illusions ORBAT builder), `orbatgenerator` (Order of Battle Generator), `orbatmapper`, `geojson`, `gpx`, `kml`, `milx`, `image`, `csv`, `tsv` and `xlsx` |
| `scenario.info` | | `{id, name, file, dirty, time, timeText, sides, units, events, canUndo, canRedo}` |
| `time.get` | | `{time}` |
| `time.set` | `t` | `{time, timeText}` |
| `units.list` | `side` (optional) | `[{id, name, shortName, sidc, side, group, parent, location, hidden}]`, as now |
| `unit.get` | `id` | The unit as in the file, plus `current` (as in `units.list`) |
| `unit.add` | `parentId` (a unit, group or side), `unit` (`name`, `sidc` and any other unit fields), `location`, `t` | The new unit, as in `units.list` |
| `unit.update` | `id`, `data` (fields to set; `null` removes one) | The unit; an error if it, its group or its side is locked |
| `unit.move` | `id`, `location` (`null` takes it off the map), `t` | The unit |
| `feature.state.setGeometry` | `id`, and `geometry` (GeoJSON: a geometry, a feature or a collection of one, of the feature's kind of shape) or `fromFeature` (another feature's shape now; `deleteSource` removes it in the same step) | `{id, t}`: the feature takes that shape from the current time on |
| `unit.state.add` | `id`, `entry` (what the timed state sets: `location`, `sidc`, `status`, `title` and so on, with `t`, the current time unless given), `merge` (into a state already at that time) | The unit |
| `unit.state.update` | `id`, `index` (the state in time order), `data` (fields to set; `null` removes one, except `location` and `status`, which it sets to none) | The unit |
| `unit.state.delete` | `id`, `index` | The unit |
| `unit.state.setDeparture` | `id`, `index` (a state that ends a leg), `t` (`null` clears it) | The unit; it holds at the leg's start until `t` and still arrives on time |
| `units.setHidden` | `ids`, `hidden` (true unless given), `branch` (their subordinates too) | `{ids, hidden}`: the units hidden on the map, or shown again |
| `unit.delete` | `id` | `{deleted}` |
| `unit.toe.get` | `id` | The unit's items now: `{equipment, personnel, supplies}`, each `[{id, name, count, onHand}]` |
| `unit.toe.set` | `id`, `kind` (`equipment`, `personnel` or `supplies`), `itemId` (from `catalogs.list`), `count` (`-1` removes the item), `onHand` | As `unit.toe.get` |
| `unit.toe.onHand` | `id`, `kind`, `itemId`, `onHand`, `add` (`true` adds `onHand` to the value), `t` | A timed change of what is on hand; as `unit.toe.get` |
| `sides.list` | | `[{id, name, standardIdentity, …, groups: [{id, name, …, unitIds}]}]`; `unitIds` are a group's top-level units |
| `side.add` | `data` (`name`, `standardIdentity` and other side fields) | `{id}`; the side gets a group called Units |
| `group.add` | `sideId`, `data` | `{id}` |
| `side.update`, `group.update` | `id`, `data` (`null` removes a field) | The side or group, as in `sides.list`; a side's `standardIdentity` goes into its units' SIDCs |
| `side.delete`, `group.delete` | `id` | `{deleted}`; the units in it go too |
| `scenarioEvents.list` | | The scenario's events in time order: `[{id, title, startTime, timeText, …}]` |
| `scenarioEvent.add` | `event` (`title`, `startTime`, `subTitle`, `description`, …) | `{id}` |
| `scenarioEvent.update` | `id`, `data` | The event |
| `scenarioEvent.delete` | `id` | `{deleted}` |
| `catalogs.list` | `catalog` (optional) | `{equipment, personnel, supplies, supplyClasses, supplyUoMs, statuses, rangeRingGroups, symbolFillColors, customSymbols}`, each `[{id, name, …}]`; a supply category names its class and unit of measure by id |
| `catalog.add` | `catalog`, `data` | `{id}`; an error if the name is taken |
| `catalog.update` | `catalog`, `id`, `data` | The entry |
| `catalog.delete` | `catalog`, `id` | `{deleted}`; an error while a unit, ring or supply category uses it |
| `layers.list` | | The layers in stack order, the first drawn lowest: `[{id, kind, name, hidden, …}]`; feature layers (`kind` `overlay`) with `features: [{id, name, kind, hidden}]`, map layers with their `source` |
| `layer.add` | `data` (`name`, `visibleFromT`, `visibleUntilT`, …) | `{id}`; the new feature layer goes on top |
| `mapLayer.add` | `data`: `type` (`ImageLayer`, `XYZLayer`, `TileJSONLayer` or `KMLLayer`) and `url` (for KML, the address or the KML itself), with `name`, `opacity`, `attributions`, an image's `imageCenter`, `imageScale` and `imageRotate` or its `extent`, a KML layer's `extractStyles` and `showPointNames` | `{id}`; the map layer goes on top, at opacity 0.7 unless set |
| `layer.update` | `id`, `data` (`null` removes a field) | The layer, as in `layers.list`; a map layer's fields go to its `source` |
| `layer.move` | `id`, `toIndex` (0 draws lowest) | `{layerIds}` in their new order |
| `layer.delete` | `id` | `{deleted}`; a feature layer's features go too |
| `feature.get` | `id` | The feature as the file has it (`geometry` in GeoJSON, `geometryMeta`, `style`, `name`, …), with `layerId` and `hidden` now |
| `feature.add` | `layerId`, `feature` (`geometry`, and `name`, `style`, `geometryMeta` and the rest as in the file) | `{id}` |
| `feature.update` | `id`, `data` (`style` and `geometry` merge; `null` removes a field) | The feature; an error if it or its layer is locked, unless `data` only unlocks it |
| `feature.move` | `id`, `toIndex` (0 draws lowest in its layer) | `{featureIds}` of its layer in their new order |
| `feature.delete`, `feature.duplicate` | `id` | `{deleted}`, or the copy's `{id}` |
| `feature.state.clear` | `id` | The feature without its timed `state` entries |
| `feature.state.delete` | `id`, `index` | The feature without that `state` entry |
| `feature.assignToUnit` | `id` (a line), `unitId` | `{added, skipped}`: the line as the unit's track from the current time, timed by the route's `coordinateProperties.times` or else by the unit's average speed |
| `controlMeasures.kinds` | | The kinds the plugin's @orbat-mapper/control-measures draws: `[{id, name, entity, type, geometry, minPoints, maxPoints, textAmplifiers, options}]` |
| `controlMeasure.add` | `kind`, `controlPoints` ([longitude, latitude] each, as the file keeps them), `layerId` (a control-measure layer; the one drawing would choose unless given, made when there is none), `options`, `textAmplifiers` (`{T: "BLUE"}`), `style`, `standardIdentity`, `colorMode`, `status`, `name` | `{id}`; made as drawing makes one: the kind's default options under yours and pixel sizes turned into metres at the map's scale, named "Phase line 1" and so on unless `name` is given; an error when the points do not make the kind |
| `controlMeasure.update` | `id`, `data` (`controlPoints`, `options`, `textAmplifiers`, `amplifierPlacements`, `style`, `standardIdentity`, `colorMode`, `status`, each replaced whole; `null` removes one) | As `feature.get`. `feature.get`, `feature.delete` and `feature.duplicate` take control measures too |
| `controlMeasure.render` | `id` | The measure as drawn now, a GeoJSON FeatureCollection of its parts with their style (`renderControlMeasure`) |
| `controlMeasure.edit` | `id` (`null` closes the open edit, keeping its work) | `{editing}`: the shape edit's measure, as the details panel's Edit shape opens it |
| `mapSettings.get`, `mapSettings.update` | `data` for update: `baseMapId`, `minZoom`, `maxZoom`, `maxExtent` as [west, south, east, north]; `null` removes one | The map settings |
| `boundingBox.get`, `boundingBox.set` | `bbox` for set: [west, south, east, north], or `null` | `{bbox}`, the box the scenario opens on |
| `baseMap.get`, `baseMap.set` | `id` for set, one of the `choices` | `{id, choices: [{id, title}]}`: the base map under the scenario, as the map's **Map base layer** menu picks it. It is this computer's choice, kept for the next scenario, not part of the scenario |
| `feature.transform` | `ids`, `operations` (each `{transform, options, disabled}` as the Transform tab has them; `transform` is `buffer` with `radius`, `units`, `steps`, `simplify` with `tolerance`, or `boundingBox`, `convexHull`, `concaveHull`, `center`, `centerOfMass`, `centroid`, `explode`, `smooth`, `union`), and `layerId` for a new feature or `featureId` (with `atTime`) to reshape one | The new or reshaped feature |
| `selection.get` | | `{unitIds, active, featureIds, activeFeature, eventId}` |
| `selection.set` | `unitIds`, `featureIds` (scenario features), or `eventId` (one scenario event); picking one kind drops the others | As `selection.get` |
| `history.undo`, `history.redo` | | `{undone}` or `{redone}` |
| `events.poll` | `since` (an event id) | `{events, last, missed}`, below |

No method creates a point symbol: `feature.add` needs a `geometry` and
`controlMeasure.add` takes the library's kinds. `feature.get`, `feature.update` (with
`position`, `sidc`, `size` and `rotation`), `feature.delete` and `feature.duplicate` work
on one that exists.

With `SPATIAL_ORBATTER_RC_DEV=1` in the environment the API also has the `dev.*` methods
for working on the plugin itself, described under
[the development container](development/dev-container).

Errors follow JSON-RPC: `-32601` an unknown method, `-32602` missing or wrong parameters,
`-32000` the method failed (the message says why), `-32700` a body that is not JSON,
`-32600` a request that is not an object with a string `method`.

## Events

`GET /events` keeps the connection open and sends each change as it happens:

```text
id: 3
event: changed
data: {"label": "Update unit", "units": ["Ev1wliqyqA"], "structure": false, "events": false, "layers": false, "catalogs": false, "info": false, "everything": false, "revision": 1}
```

| Event | Data | When |
|---|---|---|
| `scenario` | `{id, name, time, units}` | Another scenario was opened or created |
| `changed` | `{label, units, structure, events, layers, catalogs, info, everything, revision}` | An edit, undo or redo. `units` lists the units whose own data changed; `structure` means sides, groups or the unit tree; `everything` (undo, redo) means read what you need again |
| `selection` | `{unitIds, active, event}` | The selected units or the active event changed |
| `dirty` | `{dirty}` | The scenario gained or lost unsaved changes |
| `time` | `{t, timeText}` | The scenario clock moved; during playback at most four a second, with the latest time |

Every event has an id that only grows. A client that reconnects with `Last-Event-ID` (as
browsers' `EventSource` does) or `?since=<id>` first gets what it missed from the last 1000
events. If older ones have already dropped out it gets a `missed` event, with
`{since, oldest}` as its data, and should read the scenario again. A comment line arrives every 15 seconds on a quiet stream.

A program that cannot hold a stream open can poll: `events.poll` without `since` returns
`{"events": [], "last": 42}`; later calls with `since: 42` return the events after it, and
`missed: true` when some were dropped.

## Examples

With `TOKEN` holding the token:

```bash
curl -s -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8765/status
curl -s -H "Authorization: Bearer $TOKEN" -d '{"jsonrpc": "2.0", "id": 1, "method": "scenario.info"}' http://127.0.0.1:8765/rpc
curl -N -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8765/events
```

In Python, with nothing but the standard library:

```python
import json
import urllib.request

API = "http://127.0.0.1:8765"
TOKEN = "paste the token here"


def call(method, **params):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    request = urllib.request.Request(f"{API}/rpc", data=body, headers={"Authorization": f"Bearer {TOKEN}"})
    with urllib.request.urlopen(request) as response:
        reply = json.load(response)
    if "error" in reply:
        raise RuntimeError(reply["error"]["message"])
    return reply["result"]


unit = next(u for u in call("units.list") if u["name"] == "HMS Endurance")
call("unit.move", id=unit["id"], location=[-57.85, -51.69], t="1982-04-02T12:00:00-03:00")

# Follow what happens next, in the editor or from other programs.
request = urllib.request.Request(f"{API}/events", headers={"Authorization": f"Bearer {TOKEN}"})
with urllib.request.urlopen(request) as stream:
    for line in stream:
        if line.startswith(b"data:"):
            print(json.loads(line[5:]))
```
