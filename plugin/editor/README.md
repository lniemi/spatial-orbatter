# The scenario editor

ORBAT Mapper's scenario editor inside QGIS. The model lives in `plugin/scenario/`
(pure Python, ported from orbat-mapper 1.4.12 and since brought part of the way to
1.35.0: see *Against ORBAT Mapper 1.35* below); this package is everything QGIS-facing
around it: the open session, the map layers, the docks and the toolbar. Developed
against the running QGIS in `dev/remote`.

The reference is orbat-mapper.app itself and its source (a clone
of github.com/orbat-mapper/orbat-mapper). When a behaviour is in doubt, read the Vue
source rather than guessing, and compare screenshots of both apps at 1920x1080
(`dev/remote/rc.py shot screen`).

## How it fits together

```mermaid
flowchart LR
  file[ORBAT Mapper JSON] <--> codec
  subgraph scenario[plugin/scenario - no QGIS]
    codec --> store
    store --> projection
  end
  store --> session[editor/session.py<br/>selection, recording, files]
  session --> layers[editor/map_layers.py<br/>memory layers]
  session --> docks[ORBAT / details / timeline docks]
  session --> toolbar[editor toolbar]
  remote[plugin/remote API] --> session
```

- The store is the source of truth. QGIS layers are views of it and are rebuilt, never edited
  in place: a unit drag on the map becomes `store.add_unit_position`, not a geometry edit.
- Every store change arrives as a `Changes` object through `session.changed`; time moves come
  through `session.timeChanged`. Panels refresh from those, nothing polls.
- The remote-control API calls the same store operations, so anything a user can do in the
  panels another program can do over `/rpc`.

## Scope

The plugin follows the web app feature for feature, except where QGIS already does the job:
plain map images (Save as image, print layouts), a basic measure tool, file handling and
recent files, custom basemaps and PMTiles (QGIS layers), and sharing online or by URL (the
web app's own service). Those stay out. A web feature that QGIS only half covers (the
measure toolbar's range circles, MGRS grids and readouts) is ported.

## Responsiveness

Analysts use this by hand, so nothing may stall QGIS. The rules, and what they cost:

- Nothing asks QGIS to render the map on every frame. A layer change restarts the whole
  canvas render, and an obstacle or labelled layer that changes makes it relabel the map
  (100 ms to 400 ms with a vector-tile basemap). While the clock moves continuously
  (playback, timeline scrubbing: `session.time_animation`) the units are drawn over the
  map as last rendered by one canvas item (`unit_sprites.UnitSpriteLayer`); the Units
  layer keeps its features where they stood, drawn invisible and unlabelled, so they go
  on keeping the base map's names away. The layer draws them again when the clock rests,
  the sprites staying until that render shows.
- The sprites are the layer's own pixels. Each unit's picture is the image QGIS's SVG
  cache holds for the layer's marker (`svgAsImage` with the marker's own parameters, a
  cache hit), put where `QgsSvgMarkerSymbolLayer.renderPoint` puts it (half its size,
  as a whole number, from the point, then the nearest pixel), and the pile is in the
  layer's order (`_unit_renderer`: further down the screen on top, as MapLibre stacks
  ORBAT Mapper's icons). After a play and a pause 115 of 900,000 pixels differ, all of
  them units that moved. Before, each symbol sat up to a pixel off and the pile
  reshuffled at every play and pause. A picture the cache does not have (a symbol the
  clock has just changed) is fetched between renders, the unit keeping its old one.
- A move of the clock costs what it changes. `projection.project` keeps an index of the
  times at which any unit's state changes: a move projects the units of the times it
  crossed, moves the units on a leg along it (`timeline.projection.Along`, the leg's
  trigonometry worked out once) and leaves the rest; `state.time_changed_units` lists
  what it changed and the map patches those sprites (`_move_units`, `shift`). Layers are
  projected only when the clock crosses one of their times (`layer_time_marks`), and
  `_on_time` leaves features and control measures alone unless `layers_projection`
  moved. Timed moves in the tree are applied on top of the tree as it stands when the
  clock goes forward. The projection gives the states the first port's gave, checked
  move by move on the sample scenarios and on one with timed hierarchy moves.
- The main thread stays off Qt's font lock while the clock moves (`font_lock.py`). Any
  text drawn or measured takes that lock, and a render thread labelling a vector-tile
  base map holds it for most of a render: playback of the Northern Storm sample stood
  still 150 to 240 ms at each of its ten redraws. So the map clock asks no font
  metrics per tick, the timeline ruler is opaque (its dock's title bar is not
  repainted with it), QGIS's render progress bar has its text off, the panels' refresh
  waits for a render in flight (`session.refresh_between_renders`), and the symbol
  cache no longer logs a line for every lookup.
- Control measures: a render's parts (geometry and attributes) are kept on the render
  (`control_measure_layers._parts`), so a change builds features without parsing every
  measure again, and every measure of the scenario is rendered ahead of the clock in
  idle slices (`_warm_control_measures`): the frame that first showed one waited 110 ms
  for the library.
- Every layer refresh on `timeChanged` is guarded by a signature and is a no-op when
  nothing it draws changed.
- Panels follow a moving clock a few times a second (`ANIMATION_REPAINT_MS`), not every
  frame, and a hidden tab waits until it shows (the Layers tab's rebuild costs a frame).
  What does repaint every frame blits pictures it drew once: the timeline ruler keeps its
  tick layout and a picture of the scale three views wide, the map clock a picture of
  each glyph's halo and face (stroking the text's outline cost 2 ms a frame).
- No QGIS settings reads per unit per frame: `symbols.display()` holds the display
  settings until `DisplaySettings.set` forgets them. A `QgsSettings` read costs 70 µs,
  and 139 units times five reads a frame was a quarter of the main thread.
- Pollers do not walk the widget tree: `findChildren` on the main window costs 40 ms.
- Overlays that follow the clock (the day/night terminator) recompute at most five times
  a second while it moves and paint from a cached picture.
- A redraw relabels the whole map in QGIS's render threads, and with a vector-tile base
  map that is where the cost is: sizing its place names loads fonts under Qt's one font
  lock, for 200 ms in a thread that has been idle, and the panels' own text layout waits
  on it. So the map redraws as rarely as it can. The selected units' yellow look is
  sprites over the layer (`selection_sprites`), as is a unit being dragged or turned:
  picking and dragging redraw nothing. A layer is written and redrawn only when what it
  holds changed (`_write`, `_units_drawn`), and a step that touched a few units patches
  just their rows (`_patch_units`). Changed layers ask for their redraw 25 ms later
  (`MAP_REDRAW_DELAY_MS`), after the panels have painted, and never interrupt a redraw in
  flight: QGIS 4.2 does not free what an abandoned redraw of a vector-tile map held (2 to
  4 MB each; a 200-round soak sat at 6.7 GB and rising before, 3.2 GB and level after).
  The canvas's preview renders of the eight neighbouring extents are off while a
  scenario is open, since every redraw restarted them.
- The store projects only what a step touched: layers for a step on layers or events,
  the changed units for a step on units' own fields (`ScenarioStore._reproject`); all of
  it for anything wider, undo and redo included.
- The Layers tab makes a feature row's eye and menu when the mouse first reaches the row;
  making them for every row was most of a rebuild.
- Measure, do not guess: `dev.profile` in the remote API reports the clock moves' cost and
  spacing (the frame rate, with the count of frames over 33, 50 and 100 ms), the map
  canvas's repaints, canvas renders (started and finished) and which layers asked for
  them, garbage-collection pauses and the terminator's costs; `dev.paint` times a
  repaint of the canvas; `dev.sample` runs cProfile over the main thread for a few
  seconds and `dev.sample.report` lists what cost the most, panels' timers included;
  `dev.stacks` notes the main thread's stack every few milliseconds and
  `dev.stacks.report` shows where it was during the slow frames, which cProfile's totals
  hide; `dev.repaints` counts each widget's repaints; `dev.memory` gives the resident
  memory, malloc's in-use megabytes (a growing process is not always a leaking one),
  the live Python objects by type and the canvas's items. A stall with no Python stack
  is inside Qt: sample the native stack (`eu-stack -p`) to see what it waits on.
- Playback as measured on QGIS 4.2 with a vector-tile base map, nine seconds from the
  scenario's start, before and after the work of 5 December 2026: Northern Storm (145
  units, ten map redraws) 53 frames a second with seven frames over 100 ms, the longest
  237 ms, now 62 with the longest 25 ms; 2,016 units 28 frames a second, now 62 with
  none over 50 ms; 5,040 units 12, now 49. A tick at 5,040 units is 11 ms of Python,
  half of them moving, and a repaint 8 ms. The scripts that measured this, and the
  move-by-move comparison of the projection with the first port's, are not in the
  repository (it has no tests of the editor); they drive `dev.profile` and compare
  screenshots taken at rest and at the slowest playback speed.
- Where it stands, measured through the API on QGIS 4.2 with a vector-tile base map
  (the call plus the time until the main thread answers again), 2,016 units and 5,040:
  open 0.5 s and 0.9 s; a unit move 30 ms and 35 ms; a rename 26 ms and 110 ms; picking a
  unit 40 ms at either size, a hundred 60 ms, all of them 160 ms and 330 ms; a time step
  of minutes 25 ms to 50 ms, a jump of days 0.15 s to 0.3 s; undo 0.1 s and 0.14 s; save
  0.11 s and 0.3 s. Picking no longer works the unit rows out again (`_on_selection`),
  and the unit page builds its Transform tab only when it is the one showing.
- QGIS 4.2's canvas records a profile of every redraw for its Debugging/Development
  panel (`Qgis.MapSettingsFlag.RecordProfile`, on by default) and does not free the one
  it replaces: 5 kB a layer a redraw, in plain QGIS with no plugin (16 plain layers:
  89 kB a redraw; a bare PyQGIS canvas, which has no such panel, none). With fifteen
  layers and a redraw per change that was the soak run's 0.74 MB a round with no
  ceiling. `_stop_render_profiling` clears the flag while a scenario is open and puts it
  back when the layers go; the panel's "rendering" rows are empty meanwhile. Measured
  after it: 0 kB a redraw with every layer drawn.
- glibc keeps freed memory in a pool per thread, and QGIS's render threads each fill
  one: a process three hours into heavy scenarios held 3.5 GB resident with 1 GB in use.
  `utils/heap.py` hands the rest back with `malloc_trim` (100 ms for 1 GB): every three
  minutes and five seconds after a scenario is replaced, each time only when nothing was
  edited, picked or moved for three seconds and nothing plays. A no-op where the C
  library is not glibc.
- Reading memory: `dev.memory` (which collects first; `trim: true` also trims and says
  what that gave back), after the process is warm (the first
  400 MB after a start are caches filling, which looks like a leak for ten minutes), and
  per redraw rather than per call. `dev.map_layers` switches layers off to find which
  one a cost belongs to.

## Saving and recovery

- `session.save_file` writes beside the file and moves the result over it
  (`<name>.saving`, then `os.replace`), so a crash or a full disk mid-save leaves the old
  file whole. It follows a link to the real file and keeps the file's permissions; a save
  that fails is said in a message box and leaves the scenario unsaved.
- Unsaved work is kept as a recovery draft (`recovery.py`, the web app's drafts): two
  seconds after the last edit the scenario is exported on the main thread and written by
  a thread to `<QGIS profile>/spatial_orbatter/drafts/<hash of the scenario id>.json`,
  with a small `.meta.json` beside it. The delay grows with the cost (100 times the last
  export, at most a minute; 0.27 s at 5,000 units, so about half a minute), and then
  waits for 1.5 s without an edit, a pick or a move of the clock; steady editing
  postpones it no more than 30 s, and it waits for playback and scrubbing to stop.
- A draft goes when the scenario is saved, when an undo takes it back to the saved state,
  and when another scenario replaces it (the editor asked "Discard?" first). It stays
  when QGIS dies or is closed with unsaved work (`aboutToQuit` flushes the pending one).
- A scenario decrypted from an encrypted file gets no draft (`session.confidential`,
  kept through Revert and Duplicate): the draft would be its content in the clear. A draft nobody took in 30 days is deleted
  when the editor starts.
- It is offered on the message bar, never in a dialog: "Unsaved work on … can be
  recovered" for the newest three when the editor first shows, and "A newer recovery
  draft … is available" when a file is opened whose draft holds other work than the file
  (one that holds the same is deleted; one older than the file is offered too, and says
  so, since a sync or a copy can touch a file nobody saved). Restore draft opens it
  unsaved over its file; Discard draft deletes it.
- A draft an earlier session left is set aside before it is offered
  (`<key>.offered-<when>.json`, the meta's `offered`): nothing but the user's answer
  removes it, and work that goes on meanwhile writes its own draft beside it. Several
  can be set aside for one scenario (crash, open, edit on without answering, crash
  again), each offered on its own; restoring one writes it as the draft of the work in
  hand and removes its set-aside copy once that is on disk.
- The export itself is what a save costs. `_finalize` recurses into containers only,
  `format_time` keeps its zone, and a state entry is not deep-copied before `_finalize`
  copies it anyway: 5,040 units save in 0.42 s, from 0.75 s, byte for byte the same file.

## Layout

| Region | ORBAT Mapper | QGIS |
|---|---|---|
| Left panel, 400 px | Tabs ORBAT, Events, Layers, Settings, Filters, Tools | Dock "ORBAT" in the left area with ORBAT, Events, Layers, Settings and Filters; Tools (map image export) is QGIS's own |
| Map | MapLibre, clock top left in 24 px bold monospace | QGIS canvas; the clock is a label child of the canvas at (44, 8) |
| Details, 400 px | Scenario info, unit, event, feature or layer details | Dock "Details" in the right area |
| Bottom | Unit breadcrumbs, then the timeline ruler | Dock "Timeline": breadcrumbs row over the ruler |
| Toolbars | Top bar and the floating map toolbar | One QGIS toolbar "ORBAT Mapper" |

## Visual values

Taken from ORBAT Mapper's Tailwind theme (spec section 9), used where QGIS has no role of its
own. Colours come from the widget palette where one fits, so dark QGIS themes keep working.

| Element | Value |
|---|---|
| Unit row | 44 px tall, 24 px indent per level, 26 px symbol box, 14 px label |
| Active unit | 2 px left bar in the text colour on the highlight colour at 10 % |
| Side header | full-width band in the palette's alternate base, 2 px borders, 14 px medium |
| Map symbols | milsymbol size 25, white outline 7; selected: yellow outline 20 |
| ORBAT icons | milsymbol size 20, outline 8, no text amplifiers |
| Clock | 24 px bold monospace, `#f3f4f6` with a black 2 px shadow |
| Timeline marker | red ▼ `#991b1b` at the centre, event dots `#ea580c` |

## Parity checklist

| Area | State |
|---|---|
| Scenario file: load, save, upgrade old versions | done (`plugin/scenario`) |
| Time projection, timed hierarchy, undo/redo | done (`plugin/scenario`) |
| Units on the map at the current time, Positron basemap, clock | done |
| ORBAT tree: sides, groups, units, icons, selection, drag and drop, menus | done |
| Details: scenario info, unit details (Details and Unit state tabs), events | done |
| Timeline ruler, breadcrumbs | done |
| Map tools: select, pan, box select, move, rotate, add unit here, keys | done |
| Playback, speed (the web app's `>` and `<` doublings, and a slider in the play menu showing the speed, which the web app shows nowhere), loop markers, Rec control; units glide as sprites at up to 60 frames a second (see Responsiveness) | done |
| Symbol picker: ORBAT Mapper's tables per standard, Select, Browse, Custom symbol and Legacy convert tabs, export, unit and timed symbol changes | done |
| Unit details: edit and image forms, Unit state "Change" row, state list | done |
| Unit details: Map symbol tab (text amplifiers, size override, rotation now) | done |
| Unit details: Map display tab (zoom limit, range rings with groups and styles) | done |
| Unit details: Properties tab (average and maximum speed) | done |
| Unit details: TO&E/S tab (sub-tabs, tables summed with subordinates, sort, add form, edit mode, delete) | done |
| Unit details: TO&E/S row editor (count, on hand at the current time, add/subtract, go to next) | done |
| Unit details: TO&E/S table menu (ToeGridTableMenu: columns, reset widths; widths dragged, visibility and sort kept per table under the web app's table store names, the Settings tab's catalogues too); several units selected: "N units selected", Clear, their symbols (50, then "+N"), the split button on all of them in one step, Details, Unit state and Properties "Multi edit mode not supported yet." | done |
| Events tab (list, add, modify time, delete) and event details with editing | done |
| Scenario features on the map: points, lines, areas, circles, labels, time bounds | done |
| Selected units' tracks: waypoints, via points, great-circle legs | done |
| Tracks: "Show unit track" and "Show timestamps" switches, waypoints numbered with map-format times | done |
| Track editing: Ctrl+click adds a waypoint timed by the unit's speed, Alt+click deletes one, a click picks, Delete | done |
| Track editing: "Edit track", dragging waypoints and via points, Alt+click removes a via point | done |
| Track editing: legs and midpoint handles that insert via points when dragged (a click inserts nothing), arcs dimmed while editing | done |
| Layers tab: layers and features in stack order, eyes, active layer, picking, menus, inline layer form; feature details page | done |
| Feature details: Style tab (visibility, symbol, stroke, arrows, fill, text, zoom ranges) | done |
| Feature details: Details tab geometry figures (turf's, same as the web app), State tab, assigning a line to a unit as its track | done |
| Feature details: Transform tab, its preview, a new or reshaped feature (turf's operations ported and checked against turf 7.4; a concave hull of more than 16 points can differ slightly) | done |
| Drawing on the map: point, line, polygon, rectangle, circle; keep tool active; into the active layer, named and styled as ORBAT Mapper does | done |
| Picking features on the map (units first, 20 px reach, unfilled areas by their outline, not in Move mode), hover hand, yellow highlight of picked features | done |
| Draw toolbar's Edit (vertex and midpoint handles, rectangle corners), Translate, Record feature geometry | done |
| Draw toolbar's snap (to drawn vertices, then edges, within 12 px; exact coordinates; for dragged edit vertices too) and freehand lines and polygons | done |
| Line-end arrows: ORBAT Mapper's eleven symbols, sized and turned as the web app's MapLibre map draws them | done |
| Map (reference) layers on the map: XYZ, TileJSON and image layers (placed by centre, scale and rotation, or by extent), under the scenario's features in stack order | done |
| KML map layers: read as the web app's togeojson reads them (kml.py), drawn in its blue look or, with "extract styles", in the file's own colours, widths and icons; point names | done |
| Adding and editing map layers in the Layers tab: the Add split button's image, XYZ and TileJSON layers, a row's eye and menu, a form with the map layer details' settings (an image given no place lies over the middle of the map) | done |
| Dragging rows in the Layers tab: a feature above or below another or into a layer, a layer or map layer in the stack, a feature layer only among feature layers | done |
| Settings tab: equipment, personnel and supply categories, supply classes, units of measure, sensor groups, unit statuses | done |
| Settings tab: map settings, bounding box, symbol fill colours, custom unit symbols | done |
| Map: the scenario's view constraints (zoom range, max extent) held as MapLibre holds them; its bounding box fitted on opening as the web app fits it | done |
| Map base layer: ORBAT Mapper's MapLibre base maps to pick from in the map's context menu, remembered per user (the web app never applies the scenario's `baseMapId`); a style's raster layers left out | done |
| Custom unit symbols: drawn on the map as MlMapLogic draws them (1.7 times the symbol size, anchor, fill colour, yellow outline when selected but no glow), in the ORBAT tree and the panels | done |
| Range rings on the map: grouped rings merged per group, ring and group styles | done |
| Zoom limits on the map: units' and features' `limitVisibility`, labels' text zoom range | done |
| TO&E, supplies: the TO&E/S tables and forms, updates and changes over time (named per kind in the unit's state list, as UnitPanelState's badges), the supply catalogues; the web app has no supply consumption, thresholds or charts | done |
| Export from the store: ORBAT Mapper's file, GeoJSON (units at the current time, scenario features, ids), KML (folders one, per side or per side and group, short names, the selection, scenario features, an event's time or a folder per event; kml_export.py, as tokml writes it), KMZ (the same with a style and a milsymbol icon per symbol; a custom symbol's icon is its picture 43 px wide, with the unit's label drawn in when asked, its SIDC's when the picture is missing), CSV/TSV (columns, separator, the six location formats, MGRS as the mgrs package writes it), XLSX (the CSV rows, a sheet per side or one, laid out as SheetJS lays them out), MilX (units as point graphics, letter SIDCs by convert-symbology) and the Spatial Illusions ORBAT builder's unit hierarchy, in the web app's Export scenario dialog with Copy; `scenario.export` for other programs | done |
| Import data dialog: the load step (file, URL or pasted text, detected as the web app detects formats, with an override), Spatial Illusions and Order of Battle Generator units under a root unit, GeoJSON and GPX (gpx.py, togeojson's reading) as scenario features, as units or as tracks given to units, KML and KMZ as a KML map layer of the chosen folders (kept inside the scenario as a data URL, a KMZ's pictures inline, where the web app's layer is gone on reload), MilX point graphics as units (milx.py, convert-symbology for the letter SIDCs), images as image map layers kept the same way, another ORBAT Mapper scenario (scenario_import.py and scenario_import_step.py: a side or group merged in as scenarioImportPlan plans it, after a preview of every change, one undo step; or its equipment, personnel, statuses, supply categories, custom symbols and overlay layers copied across), spreadsheets (sheets.py reads CSV, TSV and XLSX as SheetJS does, spreadsheet.py maps columns as ImportGenericStep does with a fuzzysort port, coordinates.py and text_to_orbat.py read positions and symbols; spreadsheet_step.py adds units under a parent or updates matched ones), ODIN DRAGON exports (odin_dragon.py and odin_step.py: the UNIT INFO hierarchy, templates expanded with equipment and personnel); `scenario.import` | done |
| Encrypted scenarios (crypto.py: AES-256-GCM and PBKDF2 as the web app's crypto.ts, AES written out since QGIS's Python has none; crypto_dialogs.py): opened and imported with their password, Download encrypted scenario; `scenario.open`, `scenario.import` and `scenario.export` take `password` | done |
| Control measures on the map: @orbat-mapper/control-measures 0.47.0 in QJSEngine (resources/js/control-measures.js; all 175 kinds render), drawn as the tactical-draw MapLibre adapter draws them (identity colours, planned dashes, fill-pattern tiles pixel for pixel and stretched with the zoom's fraction as MapLibre does, labels by anchor, rotation and halo, moved by the library's text offsets, a ground size up to 24 px that fades out under 4 px) over the plain features; control-measure layers last in the Layers tab, rows tinted, unknown kinds kept and marked; picking, the dashed highlight box, the details page's header, Details and State tabs. The web app's map leaves a mined area's outline out, which the library draws; the plugin draws it | done |
| Control measures' Style tab (identity, monochrome, status, stroke width, colour and fill for Generic Graphics, multiline label, smoothing, echelon, Reset size, size pairs with the m/px switch converting at the map's scale, appearance parameters with the advanced ones folded) and Amplifiers tab (the kind's preview with its fields' positions, doctrinal choices, a Text kind's text, each amplifier field, N as the ENY switch), from the library's metadata (resources/js/control-measures-host.js); sizes set together for several picked | done |
| Drawing control measures (control_measure_draw.py on tactical-draw's draw sessions): the toolbar's control-measure split button with its pinned kinds, the picker dialog (search, headings, previews, pins) and the defaults popover styling new or picked measures; a fixed-length kind finishing on its last click, others on their last or first point clicked again, a double or right click or Enter; the draw rule shaping the clicks, Shift squaring angles; the preview drawn as the measure will be over a dashed guide; the layer chosen or made as the web app chooses; pixel sizes baked to metres at the scale the draw ends at; named and numbered per layer | done |
| Editing a control measure's shape (control_measure_edit.py on tactical-draw's runEdit): vertex, midpoint and option handles, the transform box scaling, turning and moving it (or its options, for kinds that fold those), Shift and Alt as there, Move labels with a label's own box and grip, undo and redo inside the edit; Enter, Escape, a click away, a time change or another tool closing it with one undo step or none, into the timed state with Record feature geometry; opened from the details page, a click on the picked measure, a finished draw or the toolbar's Edit | done |
| Remote control: `controlMeasures.kinds`, `controlMeasure.add` (made as drawing makes one), `controlMeasure.update`, `controlMeasure.render` and `controlMeasure.edit` | done |
| Control measures in exports (controlMeasureKml): GeoJSON with each measure's drawn parts after the plain features, KML and KMZ with them in their layer's folder under shared `cm-` styles and the web app's warnings, KMZ labels native or rendered as pictures (kmz_label_png, as the web app's canvas draws them); Copy as GeoJSON in the Layers tab with the labels. GeoJSON, KML and both KMZs' doc.kml match the web app's byte for byte; the label pictures differ only in the system sans-serif's widths | done |
| Remote control: scenario, unit, time, selection and history methods, change events, Settings switch, guide | done |
| Remote control: methods for sides, groups, scenario events, catalogues and unit TO&E | done |
| Remote control: methods for layers and features | done |
| Search palette (search_palette.py on scenario/search.py, fuzzysort 2.0.4's scoring): Ctrl+K or `s`; units by name or short name with their symbol, parent and on-map dot, features and layers, map layers, events, the actions the plugin can do (`#` or `>` lists them; sharing and the reverts left out), places through Photon with `@` or Place mode, `?` for help; a pick selects and zooms, reveals in the ORBAT, opens the Layers or Events tab, or runs the action | done |
| Select tab, the web app's Filters tab renamed (filters_tab.py on scenario/unit_filters.py): "Select units" by command level, main icon (symbol set, entity, entity type), side and group, map visibility, standard identity, status and HQ/task force/dummy, symbol modifiers, each row with its count and the web app's mono symbol; a click selects or clears the row's units, the minus excludes them from later picks, Clear excluded and Clear selected; the ORBAT tab's per-side filter (the header's funnel): units by name (a regular expression) and, with the location switch, only those on the map now, matches opened, as filterUnits does | done; its 1.35 form is in the table below |
| Measure toolbar (measure_tool.py on scenario/measurements.py): Length and Area, snapping, segment lengths, several measurements kept, the range circle while a length is drawn, great-circle paths, Clear; totals and segments in the display settings' unit; finished measurements' vertex and midpoint handles drag as the web app's; Enter finishes, Escape leaves the tool | done |
| Settings dialog (display_settings.py, under the toolbar's gear, kept in QGIS's settings; the web app's settings slide-over): Map view tab with the pointer's location over the map's bottom left in decimal degrees, DMS or MGRS (getCoordinateFormatFunction), the feature tooltip, the map symbol size, unit labels below the icons (label size, wrapping; QGIS labels the Units layer as the web's unit layer does, Noto Sans Italic on a white halo, `getUnitLabelOffsetY` below the symbol, and a stack of co-located units keeps one label as MapLibre keeps the first placed; sprites draw their labels too), the measurement unit; ORBAT tab with the ORBAT symbol size, short names in the ORBAT and the simple status modifier; the web app's other items are QGIS's own (scale line, panels, Map layers tab, debug mode) | done |
| Day/night terminator (day_night.py on scenario/day_night.py, geo/dayNightTerminator.ts with SunCalc's sun position): the four twilight bands around the antisolar point at the scenario time, clipped to the world or closed over a pole, a canvas item above the map recomputed when the scenario minute changes (at most five times a second while the clock moves) and painted from a cached picture; toggled in the settings' Map view tab or the map's Map settings menu | done |
| Map context menu "Map settings" (map_tools.py, MaplibreContextMenu.vue): coordinate format, measurement units, pointer location, feature tooltip, day/night terminator, unit labels below icons and their wrapping; unit rotation still to do, the scale line QGIS's own | done |
| Time and date settings (time_formats.py, timeFormatStore.ts): the scenario's format and the map's (track stamps), each ISO 8601, localized (the web app's language list; US English patterns by default, Qt's date and time styles for other locales, an approximation of Intl's) or military DTG (`DDHHmm[zone letter]MMMYY`, UTC2MILITARY), previewed at the current time; every shown time follows (`session.format_time`) | done |
| Reference grid (reference_grid.py on scenario/reference_grid.py and scenario/utm.py, lib/grid's MGRS and lat/long portrayals): the toolbar's toggle draws the MGRS lattice of every zone on screen at the interval the zoom allows (100 m to 100 km, thinned tenfold as the web app thins it, overview outlines when zoomed out, the same hysteresis), digits along the bottom and left edges, 100 km square names and zone designations placed as the web app places them with its collision rule, or a latitude/longitude graticule labelled in degrees; the settings under the button's arrow (mode, finest interval, colour, opacity, line width); UPS zones are outlined but not gridded | done |
| New scenario (new_scenario_dialog.py, the web app's Create new scenario page): name, description, sides with identity and root units (main icon, echelon, preview) or none yet, start time and zone, symbology standard | done |
| Scenario menu on the toolbar: Duplicate scenario (a "(copy)", unsaved), Revert scenario to opened state and to saved version (the session keeps io.ts's two baselines), Copy scenario to clipboard, Paste from clipboard; the palette lists the reverts only when there is something to go back to | done |
| Clipboard (scenario/clipboard.py): Ctrl+C copies the selected units in file form under application/orbat with their names as text, Ctrl+V pastes units under the active unit with new ids and no timeline (OrbatPanel's copy and paste), else a scenario, an encrypted one after its password, or GeoJSON features into the active feature layer (useScenarioClipboardImport) | done |
| Map: the feature tooltip (a named feature's name under the pointer after 150 ms, switched in the display settings), the context menu's position in the chosen coordinate format, and its "Convert waypoint to via point" and "Convert via point to waypoint" on a drawn track point (scenario/track_points.py: the via point timed from the leg's pace, as unitTrackConversions does) | done |
| Keyboard shortcuts (shortcuts.py): every one of the web app's map-mode keys, working wherever the focus is in the editor's widgets or on the map but in a text field, by an application event filter that outranks QGIS's own shortcuts; the `?` dialog listing them | done |

## Against ORBAT Mapper 1.35

The checklist above is 1.4.12's. Upstream has since reached 1.35.0 (scenario file 3.7.0,
control-measures 0.47). Brought across so far, each as the web app has it:

| Area | State |
|---|---|
| Scenario file 3.7.0: read, written, the three bundled samples round-trip unchanged but for the version; Classic Arrows from files before 3.5.0 turned tip-first; unit states sorted by time; symbology standard normalised; a file with snapshot groups opens at the snapshot time | done (`scenario/codec.py`) |
| Unit movement as `computeUnitStateAt`: a leg runs between the entries that set or remove the location, so a status change mid-leg no longer restarts it; the base location starts no leg without a `viaStartTime`; a unit whose state holds over the new time is not projected again | done (`scenario/projection.py`) |
| Visibility windows inclusive from `visibleFromT` | done |
| control-measures 0.47: 29 new kinds, the label rules above | done; Flow and Split Arrow flows, width grips and the arrowhead handle are not editable here |
| Point symbols (`pointSymbol` items): drawn, listed, picked; placed from the control-measure menu's "Point symbol…"; the details page edits the name, identity, status, size (px or m, converted to look the same), rotation, the text fields of `pointTextAmplifierFields` and the description, with Zoom, Duplicate, Symbol… and Delete | dragged like a feature with Edit features or Translate features on, or moved with "Move…" and a click; no rotate or resize handles on the map (the page's fields do both), no State tab |
| Range rings: their stack layer and place in the drawing order, the Layers tab row with groups and the rings in no group, each with an eye; `rangeRingVisibility` and a group's `hidden` | groups are added, renamed and styled in the Settings tab and a unit's Map display tab, not in the row |
| Per-unit hiding (`isHidden`): honoured; Hide/Show on map and the branch variants in the ORBAT menu; "Hide subordinates below…" by level or echelon; the eye on the unit page; `units.setHidden` | done |
| Scenario events: the picture (`media[0]`) with caption and credits on the event's page, and Edit media | done |
| Scenario events: the map moves to an event's location (`where`: geometry, units or items); the event page's Location section sets it (units and items from a filtered list, the current map view, Max zoom, Show area, Clear) | changes save at once rather than with the form; `mapAnimation` is kept but not played |
| Features: label size (`text-size`), the Tags list, the tooltip language setting; the State tab's "Record a new shape" (FeatureStateGeometryForm: Paste GeoJSON geometry, Use geometry from feature, Delete source feature; `scenario/feature_state_geometry.py`, `feature.state.setGeometry`) | done |
| Layers tab: Show time-hidden items, Duplicate layer | done |
| Control measures: Reverse direction, the Text labels tab's name | done |
| Units: Pan to; Zoom to never zooms out; Remove from map drops later moves, Hide until next move keeps them; with several units selected the Unit state changes go to all of them as one undo step; "Hold here until…" and "Clear hold" on a waypoint; Fill color and "Clear custom colors" on the unit page; Properties for several units (speeds to all, "Mixed" where they differ); the unit page's Transform tab (`doUnitTransformations`: the selected units' places into a feature), which 1.4.12 had and the first port missed | the Details tab stays, with a note, where the web app drops it for several units |
| Playback speed 15 hours of scenario time a second; unit statuses' colour; "Range ring groups" in the Settings tab | done |
| Unit changes (TimelineChangesPanel's List view): the changes within a window around the clock with their kinds, details and the events among them, kind chips, Trips, Only in map view, the name filter; a click goes to the change, a double click zooms to it; the Previous and Next change jumps and the empty-window notes (TimelineChangesEnd) | done as a panel in the Timeline dock, opened from the toolbar (`scenario/timeline_changes.py`, `editor/changes_panel.py`); the window always follows the clock (no timeline bin to centre on), columns cannot be hidden, no Lanes view |
| Unit edit form: "Generate short name" with its settings (`scenario/short_names.py`, createShortUnitName checked against the TypeScript on 4,000 names), which 1.4.12 had and the first port missed; the selection strip's per-unit menu (Select only this unit, Remove from selection); Unit state menu: Duplicate, Edit title, Edit location, Edit initial position, Set and Clear departure time; `unit.state.*` over the API | done; positions are typed (latitude and longitude, MGRS or DMS), not picked on the map |
| Recovery drafts (io.ts's drafts, ScenarioDraftRecoveryModal) | done as files in the QGIS profile and a message-bar offer; see *Saving and recovery* |
| The Graphics tab (ControlMeasuresTabPanel): the catalogue in the left dock after Select, searched and filtered by Points, Lines, Areas, Tasks and Generic; a click starts drawing; the px or m size of new point symbols | done as a list with previews (`editor/graphics_tab.py`); no tile grid or cell sizes, no drag onto the map, and the set 25 point symbols come from "Point symbol…" rather than as tiles |
| Echelon sizes (echelonSize.ts, EchelonSizesDialog, the web app's Labs switch): "Size units by echelon" and "Echelon sizes…" in the display settings; a unit without a size of its own draws at its echelon's ratio of the map symbol size, the seed table unless changed | done (`symbols.default_unit_symbol_size`); sizes are typed in px only, the ratio shown beside each |
| The Select tab as 1.35 has it: "Select by category" at the current time (the symbol and status a unit has now), Add and Narrow modes, the Unit status, Symbol status and HQ / Task force / Dummy sections, Visible and Hidden on map, sections that cannot narrow anything left out, Invert, the excluded note, Show all hidden, the selection footer (Zoom to, Hide, Show) | done (`scenario/unit_filters.py`, `editor/filters_tab.py`); labels do not wrap at slashes |

Not started: the Unit changes panel's Lanes view, route planning (the track toolbar's
"Plan route", with obstacles and speed), snapshot groups and presets in partial exports
and their import, MilX tactical graphics, ORBAT chart font settings. Found by listing
every label, title and button text in upstream's `src/modules/scenarioeditor` and
`src/components` and looking for each in `plugin/`: worth repeating at the next upstream
version. The map engine's own
features (Atlas and Phosphor base maps, 3D terrain, viewshed, orbit) are MapLibre's and
have no place here.
