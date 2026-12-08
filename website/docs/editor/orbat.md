---
title: ORBAT
---

# The ORBAT dock

## ORBAT tab

The order of battle as a tree: sides at the top, their groups under them, units and
subunits below. Each side header has a chevron to fold it, an eye to hide its units on
the map, a filter to search within it and a menu: **Add** (a side, a group or a root
unit), **Edit**, move up or down, duplicate with or without state, lock, hide, expand or
collapse its units, **Delete side**, and **Initially closed**, which keeps the side
folded when the scenario opens. Groups and units have menus of their own with the same
actions the web app offers: add a subordinate, duplicate (alone or with the hierarchy,
with or without state), move up or down, lock, delete, clear state, zoom to, pan to, and
so on. While the scenario has fewer than two sides, **Add side** sits under the tree.

- A unit shows its symbol as it looks now, its name (or short name, if the display
  settings say so), a small `°` when it has a position on the map, `+`, `-` or `±` for
  reinforced or reduced, and a padlock when locked.
- Drag a unit onto another to make it a subunit, or between two to reorder; drag across
  sides to change the side, and its symbol's identity follows.
- The **Filter** field at the top of a side matches names as a regular expression; the
  location toggle beside it keeps only units that are on the map right now.
- **Hierarchy** and **Position** at the bottom choose what a timed change records
  (see the *Rec* control): with *Hierarchy* on, moving a unit in the tree becomes a
  change at the current time rather than a change for all time.

A unit's menu also hides it on the map without touching the rest (**Hide on map**,
**Hide branch on map** and their *Show* counterparts), and **Hide subordinates below…**
hides everything under it deeper than a level you choose, or smaller than an echelon.
Hidden units stay in the tree, greyed.

Right-click a unit for its menu; double-click folds or unfolds it. **Edit** in the menu,
or `e`, opens its details for editing. `l` locates the active unit in the tree, `c`
creates a subordinate, `d` duplicates, `z` zooms to it and `p` pans to it.

## Events tab

The scenario's events in time order, each with its date, title and subtitle. Click one
to move the clock to it; the details dock shows its description and lets you edit it,
change its time or delete it. **Add scenario event** creates one at the current time.

<Shot narrow src="/img/editor/events-tab.png" alt="The Events tab" />

## Layers tab

The scenario's feature layers and map layers in stack order, the first drawn lowest:
feature layers with their features, map layers (XYZ tiles, TileJSON, images placed on
the map, KML files) with their source. Control-measure layers come last, their rows
tinted, with the point symbols among their rows. Eyes hide layers and features, the
active layer (the star on its row, or a double-click) receives what you draw, and rows
drag to reorder or to move a feature into another layer. A double-click on a feature
zooms to it. Features the clock hides are left out of the list unless **Show
time-hidden items** is ticked.

The **Range rings** row, closed at first, has an eye for all the rings and under it a
row for each range ring group and one for the rings in no group, each with an eye of
its own. The groups themselves are made and styled in the Settings tab and in a unit's
**Map display** tab.

**Add feature layer** adds one, and its arrow adds a control-measure layer, an image
layer, an XYZ tile layer or a TileJSON layer; KML layers come in through **Import
data…**. A layer's menu has **Zoom to**, **Set as active**, **Edit**, **Duplicate**,
**Move up** and **Move down**, **Copy as GeoJSON** and **Delete**. **Edit** opens a form
in the list itself: a feature layer's name and the times it is visible from and until,
a map layer's name, source, opacity, attribution and placement. The details dock shows the
picked feature. See [the map](map) for what the layers draw.

<Shot narrow src="/img/editor/layers-tab.png" alt="The Layers tab" />

## Select tab

*Select by category* picks units by what they are at the current scenario time: side and
group, main icon (symbol set, entity, entity type), command level, unit status, map
visibility (placed now, placed at some time, never placed, placed at the start, shown or
hidden on the map), standard identity, symbol status, the HQ, task force and dummy
flags, and symbol modifiers. A section that could only pick every unit is left out. Each
row shows how many units it holds and, once some are selected, how many of those.

- In **Add** mode a click on a row adds its units to the selection, or takes them out
  when some are already in it. In **Narrow** mode a click keeps only the selected units
  that belong to the row, so two clicks give "the Blue side's armour".
- The minus on a row excludes its units from every later click; the note above the list
  says how many categories are excluded and clears them.
- **Invert** selects everything that is not selected, **Clear** empties the selection,
  and **Show all hidden** brings back every unit hidden on the map.
- While units are selected the bar at the bottom zooms the map to them and hides or
  shows them on the map.

The selection is the map's and the ORBAT's selection too.

## Graphics tab

The control-measure catalogue: every kind under its group with a preview. Type to
search, or narrow the list to points, lines, areas, the mission tasks or the generic
graphics, then click a kind to start drawing it on the map. **Point symbol…** places one
of the standard's point symbols, sized on screen (**px**) or on the ground (**m**) as
the two buttons beside it say. The kinds are a list, not the web app's tiles, and are
not dragged onto the map. See [the map](map#control-measures).

<Shots>

<Shot narrow src="/img/editor/select-tab.png" alt="The Select tab" />
<Shot narrow src="/img/editor/graphics-tab.png" alt="The Graphics tab" />

</Shots>

## Settings tab

The scenario's own settings, as the web app's *Settings* tab has them: the catalogues
(equipment, personnel, supply categories with their classes and units of measure, range
ring groups, unit statuses with their colours), the map settings (zoom range, maximum
extent), the bounding box the scenario opens on, the symbol fill colours per identity
and the custom unit symbols. Rows edit inline; a catalogue entry in use cannot be
deleted.
