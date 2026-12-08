---
title: Getting started
---

# Getting started

## Open the editor

**Plugins › spatial-orbatter › ORBAT Mapper Editor** opens three docks around the map:
the ORBAT on the left, the details on the right and the timeline at the bottom, and
the *ORBAT Mapper* toolbar. With no scenario open it starts an empty one. The docks are
ordinary QGIS docks: move, float or close them as you like; the editor remembers where
they were. Where QGIS's own Browser or Layers panel is on the left, the ORBAT dock joins
it as a tab.

## Open a scenario

**Open scenario…** on the toolbar (or **Plugins › spatial-orbatter › Open ORBAT Mapper
Scenario…**) reads an ORBAT Mapper scenario file. The quickest way to get one is the
web app: open a scenario at [orbat-mapper.app](https://orbat-mapper.app), choose
**File › Download scenario** in its menu, and open the downloaded JSON here.
The demo scenarios (the Falklands War of 1982, for one) work well for a first look.

An encrypted scenario asks for its password when opened.

The editor puts the QGIS project in Web Mercator (EPSG:3857) when it opens a scenario
into an empty project, because that is what the web app's map uses and vector-tile
basemaps behave badly near the poles in a geographic CRS. You can change the project
CRS afterwards; the scenario itself is always WGS 84.

## Start a scenario of your own

**New scenario** on the toolbar opens the same form as the web app's *Create new
scenario* page: a name and description, the sides with their standard identity and a
first root unit each (main icon, echelon, a preview of the symbol), the start time and
its time zone, and the symbology standard (APP-6 or MIL-STD-2525).

<Shot narrow src="/img/editor/new-scenario.png" alt="The Create new scenario dialog" />

## Save

**Save scenario** writes the scenario back to its file in ORBAT Mapper's format; **Save
scenario as…** picks a new file. **Download encrypted scenario…** saves an encrypted copy
the web app can open with the same password. Between saves, unsaved work is kept in a
recovery draft: see [Saving and recovering](scenarios#saving-and-recovering). The QGIS
project does not hold the scenario: save the scenario file, and save the project only if
you want to keep other layers or a print layout with it.

## Move around

- Click a unit on the map or in the ORBAT to select it; Shift-click adds to the
  selection. The details dock shows the selected unit.
- Drag the timeline ruler to move the clock, or press **Play**. Units with timed
  positions move along their tracks. **Unit changes** on the toolbar lists what changes
  around the current time.
- The **Select** tab of the ORBAT dock picks units by what they are: side, symbol,
  command level, status and so on.
- Press `?` for the list of keyboard shortcuts, and `Ctrl+K` for the search palette,
  which finds units, features, layers, events, places and the editor's own commands.

The rest of this guide goes through the editor dock by dock.
