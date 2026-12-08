---
title: Map
---

# The map

## Units

A unit that has a position at the current time is drawn with its milsymbol symbol, its
short name as the unique designation and the other text amplifiers set in its details.
Selected units get a yellow outline. Click a unit to select it, Shift-click to add,
`Ctrl`+drag a box for several; a plain drag pans the map. The **Move unit** tool drags a
unit to a new place, which becomes a timed position at the current time. It moves units
only while *Rec* records unit positions, as it does unless switched off; otherwise the
drag pans. **Rotate unit** turns the symbol.

Right-click the map for the context menu: the position under the pointer in the chosen
coordinate format (click to copy), **Add › Unit** here (under the active unit, group or
side, while positions are recorded), the units under the pointer, the **Map base layer**
and the **Map settings** submenu, and, on a track point, the conversions between
waypoints and via points.

<Shot src="/img/editor/labels-below.png" alt="Unit labels below the icons" />

The display settings can put the unit's name under its icon instead of beside it; a stack
of units at one place (the ships in a harbour) then carries one label, as in the web
app.

## Tracks

With **Show unit track** on, the selected units' tracks are drawn: numbered waypoints,
the via points between them and the legs, great circles as the web app draws them.
**Show timestamps** writes each waypoint's time in the map time format.

- `Ctrl`-click the map to add a waypoint for every selected unit. Its time is the unit's
  last timed position plus the travel time at the unit's average speed; a unit with no
  timed position yet gets it at the current time.
- **Edit track** shows handles: drag a waypoint or a via point, drag a leg's midpoint to
  insert a via point, `Alt`-click to remove one, `Delete` for a picked waypoint.
- Right-click a waypoint for **Hold here until…**: the unit waits there and leaves for
  the next waypoint at the time you give, instead of setting off at once. **Clear hold**
  takes the wait away.
- A drawn line can become a unit's track: pick the line, and in its **State** tab
  choose the unit under **Assign track/route to unit** and press **Assign to unit**; the
  line's own timestamps (a GPX track's, for one) time the waypoints.

<Shot src="/img/editor/track.png" alt="A selected unit's track across the South Atlantic" />

## Features

The scenario's own drawings (points, lines, polygons, rectangles, circles, labels) live
in feature layers. **Draw** makes them in the active layer, named and styled as ORBAT
Mapper names and styles them; *Snap to features* puts new vertices on nearby vertices
and edges, *Freehand* draws lines and polygons by dragging. Click a feature to pick it
(unfilled areas by their outline); its details dock has the style (visibility, symbol,
stroke, line-end arrows, fill, text and its size, zoom range), geometry figures (length,
area, centroid), the tags an imported feature came with, timed states, where a new shape
can be recorded at the current time, and the transform tab, which buffers, simplifies,
hulls, smooths or unions features into a new one or reshapes them in place.

**Edit** shows vertex and midpoint handles for a picked feature, **Translate** moves it
whole, and **Record feature geometry** makes the change a timed state.

## Control measures

The control-measure button draws the tactical graphics of
`@orbat-mapper/control-measures`: 175 kinds, from phase lines and boundaries to
axes of advance, minefields and engagement areas, drawn exactly as the web app draws
them. Pin the kinds you use to the button's menu, or open **More control measures…**
for the picker with search and previews; the [Graphics tab](orbat#graphics-tab) of the
ORBAT dock lists them all and starts a drawing with a click. The defaults popover styles
what you draw next (identity, status, monochrome, stroke).

<Shot src="/img/editor/control-measures.png" alt="Control measures around Goose Green, one selected with its page in the details dock" />

A drawn measure is a feature of a control-measure layer: pick it to edit its style,
text labels, echelon and size parameters, or **Edit shape** for its vertex, midpoint
and option handles and the transform box that scales, turns and moves it. **Reverse
direction** turns round a kind that has a direction. Labels can be dragged where you
want them. The flows of Flow and Split Arrow, the width grips and the arrowhead handle
cannot be edited.

**Point symbol…** in the same menu places one of the standard's point control measures
(checkpoints, contact points, coordination points and the like): choose it in the symbol
picker, then click the map. Its page in the details dock sets the name, identity,
status (present or planned), rotation, the text fields that symbol has room for, a
description, and its size, either in pixels, which stays the same as you zoom, or in
metres on the ground. **Symbol…** exchanges the symbol, **Move…** takes it to the next
click on the map, and with **Edit features** or **Translate features** on it drags like
any feature. A point symbol has no rotate or resize handles on the map and no timed
states: a drag is never recorded as a change over time.

## Map layers and basemaps

A scenario's map layers (XYZ and TileJSON tiles, images placed by centre, scale and
rotation or by extent, KML files with their own styles and icons) draw under the
features in the order the Layers tab shows, where the range rings have a row and a place
of their own. Under everything sits the basemap chosen in the context menu's **Map base
layer**: ORBAT Mapper's own choices (OpenFreeMap styles, OpenStreetMap, OpenTopoMap,
satellite imagery), remembered on this computer rather than in the scenario. Any other
QGIS layer can be added to the project as usual; the scenario's layers keep to their own
group in the layer tree.

## Measuring, grids and the terminator

- **Measurements** on the toolbar draws lengths and areas with segment labels, in the
  unit the display settings choose, snapping to features; several measurements stay
  until **Clear**. `Enter` finishes a measurement, `Escape` leaves the tool.
- The **reference grid** toggle lays an MGRS grid over the map at the interval the zoom
  allows, with 100 km square names and zone designations, or a latitude/longitude
  graticule; its settings are under the button's arrow.
- **Day/night terminator**, in the display settings or the context menu's Map settings,
  shades the civil, nautical and astronomical twilight and the night at the scenario
  time and follows the clock during playback.

<Shot src="/img/editor/grid.png" alt="The map with the reference grid on" />
