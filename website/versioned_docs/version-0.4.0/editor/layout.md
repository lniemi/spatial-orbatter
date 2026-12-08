---
title: Layout
---

# The editor

The editor mirrors ORBAT Mapper's map mode. Where the web app has a left panel with
tabs, a map with a floating toolbar, a details panel and a timeline, the plugin has the
same as QGIS docks and one toolbar.

| Region | What it holds |
|---|---|
| **ORBAT** dock (left) | Tabs *ORBAT*, *Events*, *Layers*, *Select*, *Graphics* and *Settings*; the web app's *Tools* tab (map image export) is QGIS's own **Project › Import/Export** |
| Map | The QGIS canvas with the units, their tracks, the scenario's features and control measures, its map layers and the basemap, the scenario clock at the top left |
| **Details** dock (right) | Whatever is selected: the scenario itself, a unit, an event, a feature, a control measure, a point symbol |
| **Timeline** dock (bottom) | The **Unit changes** list while it is switched on, the unit breadcrumbs and the timeline ruler |
| *ORBAT Mapper* toolbar | File and clipboard commands, undo and redo, the map tools, drawing, control measures, editing, tracks, measurements, the reference grid, the time controls, playback and recording, the display settings |

## The toolbar

From left to right:

- **New scenario**, **Open scenario…**, **Save scenario**, **Save scenario as…**,
  **Export scenario…**, **Download encrypted scenario…**, **Import data…**, and the
  **Scenario** menu (duplicate, revert to the opened or the saved state, copy the whole
  scenario to the clipboard, paste one from it).
- **Undo** and **Redo**. Every edit, from any panel or from a program on the
  [remote-control API](../remote-control), is one undoable step.
- The map tools: **Select unit** (click, Shift-click, `Ctrl`+drag a box; a plain drag
  pans the map), **Move unit**, which drags units while *Rec* records positions, and
  **Rotate unit**, which turns a unit's symbol.
- **Draw** (point, line, polygon, rectangle, circle, with *Keep tool active*, *Snap to
  features* and *Freehand* in its menu), the **control measure** button with its pinned
  kinds, the picker and **Point symbol…**, the button beside it that styles what is
  drawn next or the selected control measures, **Edit features** (vertices, translate,
  record geometry over time) and **Show unit track** (show the selected units' tracks,
  edit them, show timestamps).
- **Measurements** and the **reference grid**.
- The time controls: **Previous event**, **Previous day**, **Set scenario time…**,
  **Next day**, **Next event**; **Unit changes**, which lists what changes around the
  current time above the timeline (see [Time and playback](time)); **Play** with its
  menu (speed up, slow down, the speed slider, loop, markers); and **Rec**, which
  chooses whether unit positions and hierarchy changes are recorded at the current time.
- The gear, **Map display settings**.

## Themes and sizes

Colours come from the QGIS widget palette wherever QGIS has a role for them, so the
editor follows a dark QGIS theme. Symbol sizes on the map and in the ORBAT, and the
row heights that depend on them, are set in the [display settings](settings-and-shortcuts).
