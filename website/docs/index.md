---
slug: /
title: Spatial Orbatter
sidebar_label: Overview
description: A QGIS plugin that puts ORBAT Mapper's scenario editor on a QGIS map, with APP-6 symbols, a timeline, control measures and the web app's own file format.
hide_title: true
hide_table_of_contents: true
displayed_sidebar: null
pagination_prev: null
---

<Hero
  title="ORBAT Mapper's scenario editor, on a QGIS map"
  actions={[
    {doc: 'installation', label: 'Install the plugin'},
    {doc: 'getting-started', label: 'Open a scenario'},
  ]}
  facts={[
    'QGIS 3.40 and newer, QGIS 4.2',
    'APP-6 and MIL-STD-2525 symbols',
    'ORBAT Mapper file format 3.7.0',
    'GNU GPL 2',
  ]}
  loop={{
    webm: '/media/northern-storm.webm',
    mp4: '/media/northern-storm.mp4',
    poster: '/media/northern-storm.jpg',
    width: 1104,
    height: 770,
    alt: 'Units and front lines moving across northern Germany as the scenario clock runs',
    caption: 'Northern Storm 1985, a fictional sample scenario from ORBAT Mapper, in the plugin’s map: 8 to 16 June in nine seconds',
    datum: 'Base map © OpenStreetMap, OpenMapTiles, OpenFreeMap',
    ticks: {
      x: [{at: 20.35, label: '8°E'}, {at: 50, label: '10°E'}, {at: 79.65, label: '12°E'}],
      y: [{at: 6.89, label: '54°N'}, {at: 40.83, label: '53°N'}, {at: 74, label: '52°N'}],
    },
  }}
>

Spatial Orbatter is a QGIS plugin. Build an order of battle, place its units with NATO
symbols, give them tracks and states over time, draw control measures and play the
scenario back, with every QGIS layer, projection and print layout underneath.

</Hero>

<Film
  id="1253605119"
  title="Narvik 1940: the battle, rebuilt in QGIS with Spatial Orbatter"
  caption="Narvik 1940: the battles of April to June 1940 built and replayed in the plugin, nine minutes"
  datum="Music by Scott Buckley, CC BY 4.0 · full credits on Vimeo"
/>

<Tour>

<TourRow
  title="Three panels around QGIS's own map"
  shots={[{src: '/img/editor/overview.png', alt: 'The editor with a division selected: its place in the ORBAT, on the map and in the details'}]}
>

The order of battle on the left, the timeline under the map, the details of whatever is
picked on the right. They are QGIS panels, so they dock, tab and float like any other.

The map between them is the QGIS canvas. Your rasters, vector layers and projections sit
under the units, and a print layout takes the scenario as it stands.

[The editor's layout](editor/layout.md)

</TourRow>

<TourRow
  title="A clock that every unit follows"
  shots={[{src: '/img/landing/clock.png', alt: 'The Unit changes list above the timeline at H-hour, 9 June 1985'}]}
>

A unit carries timed states: positions, routes with via points, changes of symbol and
status, equipment on hand. Drag the timeline or press play and the map follows.

**Unit changes** lists what happens around the current time. A click on a row goes to
its moment with the unit selected.

[Time, playback and recording](editor/time.md)

</TourRow>

<TourRow
  title="175 control measures from ORBAT Mapper's own library"
  shots={[{src: '/img/landing/measures.png', alt: 'A main attack picked on the map, with its page in the details panel'}]}
>

Phase lines, boundaries, objectives, axes of attack, fire support areas: every kind
`@orbat-mapper/control-measures` draws, placed with clicks and reshaped by its control
points. Unit symbols come from milsymbol. Both run on Qt's JavaScript engine inside QGIS,
so nothing is installed beside the plugin.

[Working on the map](editor/map.md)

</TourRow>

<TourRow
  title="Units picked by what they are"
  shots={[
    {src: '/img/editor/select-tab.png', alt: 'The Select tab with the divisions picked', narrow: true},
    {src: '/img/editor/unit-toe.png', alt: 'A division’s equipment, assigned and available', narrow: true},
  ]}
>

The **Select** tab picks units by side, icon, echelon, status or whether they are on the
map, adding categories together or narrowing them down. Zoom to the result, or hide it.

A unit's page holds its symbol, its states, its equipment, personnel and supplies, and
its range rings.

[The ORBAT panel](editor/orbat.md) · [Details](editor/details.md)

</TourRow>

</Tour>

## The same file as the web app

A scenario is saved in ORBAT Mapper's own format, so it moves between the web app and
QGIS without conversion, encrypted or plain. Unsaved work is kept as a recovery draft and
offered again after a crash.

| | Formats |
|---|---|
| Opens and saves | ORBAT Mapper scenarios |
| Imports | GeoJSON, GPX, KML and KMZ, MilX, CSV, TSV and XLSX, images, Spatial Illusions ORBAT builder, Order of Battle Generator |
| Exports | GeoJSON, KML and KMZ, CSV and XLSX, MilX, Spatial Illusions ORBAT builder |

[Scenario files, import and export](scenarios.md)

## Other programs can drive it

A local HTTP API reads and edits the open scenario, moves the clock and streams every
change. A program's edit is the same undoable step a click would be.

```json
{"jsonrpc": "2.0", "id": 1, "method": "unit.move",
 "params": {"id": "n-1bra", "location": [10.07, 52.19], "t": "1985-06-11T16:00:00+02:00"}}
```

[Remote control](remote-control.md)

## Large scenarios

The editor is built to stay usable on scenarios of thousands of units. One of 5,000 units
opens in about a second and saves in less, and playback stays smooth with 2,000 units
moving on the map.

## Where to go

| You want to | Read |
|---|---|
| Install the plugin | [Installation](installation.mdx) |
| Open a scenario and find your way around | [Getting started](getting-started.md) and [The editor](editor/layout.md) |
| Know which files it reads and writes | [Scenario files, import and export](scenarios.md) |
| Drive the editor from another program | [Remote control](remote-control.md) |
| Work on the plugin itself | [Development](development/setup.md) |

## Status

The plugin is marked experimental while the ORBAT Mapper port is completed, and it is not
in the QGIS plugin repository yet; [Installation](installation.mdx) says how to install
it from a zip. The editor follows ORBAT Mapper 1.35. The newest work on the development
branch has been run on QGIS 4.2 only.

Still missing from the web app: the H3 hex grid, the grid edit mode, the ORBAT chart, the
text-to-ORBAT view, the standalone symbol browser, route planning, the lanes view of
Unit changes and MilX tactical graphics. What the editor covers is listed feature by
feature in `plugin/editor/README.md` in the repository.

Spatial Orbatter is an unofficial companion to ORBAT Mapper, not affiliated with or
endorsed by its authors. It includes MIT-licensed code from ORBAT Mapper and from Måns
Beckman's milsymbol; the notices are in `plugin/THIRD-PARTY-NOTICES.md`.
