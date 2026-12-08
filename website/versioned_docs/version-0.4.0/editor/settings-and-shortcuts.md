---
title: Settings, search and shortcuts
---

# Settings, search and shortcuts

## Display settings

The gear at the end of the toolbar, **Map display settings**, opens the **Settings**
dialog with what the web app keeps in its *Settings* slide-over. The settings are stored
in your QGIS settings, not in the scenario.

| Tab | Settings |
|---|---|
| **Map view** | Show the pointer's location at the map's bottom left, in decimal degrees, degrees-minutes-seconds or MGRS; show the feature tooltip, and in which language (with `en` in **Feature tooltip language** it shows a feature's `name:en` tag when there is one); the day/night terminator; the map symbol size, and **Size units by echelon** with **Echelon sizes…**, which draws a brigade larger than a company (see below); unit labels below the icons, their font size, wrapping and wrap width; the measurement unit (metric, imperial, nautical) |
| **ORBAT** | The map symbol size again, the ORBAT symbol size, short names in the ORBAT, the simple status modifier |
| **Time and date** | The scenario and map [time formats](time#time-formats) |

<Shots>

<Shot narrow src="/img/editor/settings-map-view.png" alt="The Map view tab" />
<Shot narrow src="/img/editor/settings-orbat.png" alt="The ORBAT tab" />

</Shots>

**Size units by echelon**, off to begin with, draws a unit without a size of its own at
its echelon's ratio of the map symbol size. Only land units have an echelon; the rest
take the **No echelon** size. **Echelon sizes…** lists the echelons from the largest
down, **No echelon** last, each with its size in pixels and the ratio that makes. The
ratios run from 0.6 to 2, a battalion at 1, until you change them; no size goes under
12 px, and **Reset sizes** brings the ratios back.

<Shot narrow src="/img/editor/echelon-sizes.png" alt="The Echelon sizes dialog" />

The map's context menu has a **Map settings** submenu with the same switches for the
things you change most often.

## Search

`Ctrl+K` or `s` opens the search palette. Type to find units by name or short name
(with their symbol and parent), features, layers, map layers and events; `>` or `#`
lists the editor's own commands, `@` searches places through the Photon geocoder
(*Place mode* keeps it there), `?` explains. Picking a result selects it, zooms to it,
reveals it in the ORBAT, opens the right tab or runs the command.

![Searching for a place](/img/screens/search-gr.png)

## The scenario menu and the clipboard

The **Scenario** menu on the toolbar duplicates the scenario (a new unsaved copy),
reverts it to the state it was opened in or to the saved version, copies the whole
scenario to the clipboard as text and pastes one from it. `Ctrl+C` with units selected
copies them in the web app's clipboard format, so they paste into ORBAT Mapper in a
browser and back; `Ctrl+V` pastes units under the active unit, or a whole scenario,
encrypted scenario or GeoJSON when that is what the clipboard holds.

## Keyboard shortcuts

The shortcuts are the web app's, and work wherever the focus is in the editor's docks
or on the map, but not in a text field. `Delete` and `Escape` need the focus on the map.
`?` shows the list in the editor, all but `Ctrl+C`, `Ctrl+V` and `Escape`.

| Keys | Action |
|---|---|
| `?` | Show the shortcuts |
| `Ctrl+K`, `s` | Open search |
| `Ctrl+Z`, `Ctrl+Shift+Z` or `Ctrl+Y` | Undo, redo |
| `Ctrl+C`, `Ctrl+V` | Copy the selected units, paste |
| `Delete` | Delete the selected units, or clear the timed states of those that have any; delete the picked waypoint |
| `c` | Create a subordinate of the active unit |
| `e` | Edit the active unit |
| `d` | Duplicate the active unit |
| `z`, `p` | Zoom to, pan to the selected units |
| `m` | Toggle the Move tool |
| `l` | Locate the active unit in the ORBAT |
| `Ctrl`-click, `Alt`-click | Add a waypoint, delete a waypoint or via point |
| `t` | Set the scenario time |
| `Alt+P`, `k` | Play, pause |
| `>`, `<` | Speed up, slow down |
| `Escape` | Clear the selection; in the drawing, control-measure and measuring tools, leave the tool |
