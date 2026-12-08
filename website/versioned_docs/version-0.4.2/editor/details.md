---
title: Details
---

# The details dock

The details dock shows what is selected. With nothing selected it shows the scenario:
its name, description, start time, time zone, symbology standard and the number of
units, with **Edit** for the first five.

## A unit

A unit's page has its symbol and name, a toolbar and tabs. The toolbar holds **Zoom**
(its arrow has **Pan to**), an eye that hides the unit on the map, **Edit**,
**Duplicate**, whose arrow has the copies with state and with the hierarchy, the moves
up and down, **Create subordinate**, **Delete** and **Clear state**, and a `⋮` menu
with **Change symbol**, the unit's picture, **Lock unit** and **Clear custom colors**.

With several units selected the page shows how many they are and their symbols, the
first 50 until you ask for the rest (click one to select only that unit or to take it
out of the selection), and every tab but **Details** works on all of them at once, each
change one undo step: the **Unit state** tab sets a status, changes the symbol or takes
the units off the map, **Properties** sets their speeds (showing *Mixed* where they
differ), **Transform** makes one shape from all their positions.

| Tab | What it holds |
|---|---|
| **Details** | Name, short name, description, external link, the symbol (click it for the symbol picker) and a picture; the reinforced or reduced mark, the status and the location. In the edit form **Generate** abbreviates the name into a short name ("3rd Battalion, The Parachute Regiment" gives "3 BN P RGT"); the menu beside it sets the length and whether it is upper case, spaced and filled to length |
| **Map symbol** | The text amplifiers written around the symbol, a size override for this unit, the symbol's rotation now and its **Fill color**: **Default**, which is the side's or group's, or one of the standard's and the scenario's own colours |
| **Unit state** | The unit's timed states in order: positions, symbol changes, statuses, TO&E changes; add a change at the current time (**Set status**, or **Change symbol**, whose arrow has **Remove from map** and **Hide until next move**), double-click a state to go to its time, and right-click it to delete or duplicate it, change its time, title or location, hide the unit until its next move, make it the initial position, or set and clear when the unit leaves for that position. Locations are typed, as latitude and longitude, MGRS or DMS, not picked on the map |
| **TO&E/S** | Equipment, personnel and supplies: the unit's own and the totals with its subunits, sorted, with an add form and an edit mode; a row's *on hand* count changes over time |
| **Map display** | A zoom range outside which the unit is hidden, and range rings with their groups and styles |
| **Properties** | Average and maximum speed, used to time waypoints added to its track |
| **Transform** | The selected units' positions turned into a feature: buffered, a bounding box, a convex or concave hull, a centre and so on, previewed on the map, then created in a layer or written into an existing feature |

<Shots>

<Shot narrow src="/img/editor/unit-state.png" alt="A unit's Unit state tab" />
<Shot narrow src="/img/editor/unit-toe.png" alt="A unit's TO&E/S tab" />

</Shots>

The symbol picker offers the symbol tables of the chosen standard: select a symbol set,
main icon and modifiers, browse the whole set, use a custom picture as the symbol, or
convert a legacy code. The chosen symbol applies now or as a timed change.

## An event

An event's page shows its picture with its caption and credits, its time, title,
subtitle and description, with **Edit**, **Edit media** for the picture's address,
caption and credits, **Modify time** and **Delete**.

Its **Location** is where the map moves when the event is reached: units and features
or control measures, framed where they are at that time, or a fixed map area.
**Add unit…** and **Add feature…** pick from a list with a filter (with a map area set
they replace it), the `×` beside a name removes it, **Use current map view** stores what
the map shows, **Max zoom** keeps the map from closing in further than that level
(**Auto** sets no limit for an area and level 15 for units and features), **Show area**
moves the map there now and **Clear** removes the location. Each change is saved at once
as its own undo step. An event without a location leaves the map where it is. A map
animation the web app stored with an event stays in the file but is not played.

<Shot narrow src="/img/editor/event-page.png" alt="An event's page with its picture, text and Location" />

## A feature or a control measure

A feature's page has **Zoom**, **Duplicate**, **Edit** and **Delete** and the **Style**,
**Details**, **State** and **Transform** tabs described under [the map](map).
**Details** holds the geometry figures, the description, an external link, the times the
feature is visible from and until and the **Tags** an imported feature came with. The
**State** tab lists the feature's timed changes and can record a new shape at the
current time: **Paste GeoJSON geometry** takes one from the clipboard, and **Use
geometry** borrows another feature's shape (deleting that feature too, if you tick the
box), as long as it is the same kind of shape. Circles and rectangles cannot take one.
For a line the same tab has **Assign track/route to unit**, which makes it a unit's
track. With several features selected the page has **Zoom**, **Delete** and the
**Transform** tab only.

<Shot narrow src="/img/editor/feature-style.png" alt="A circle's Style tab" />

A control measure's page has the tabs **Style** (identity, status, echelon and the size
parameters of its kind), **Text labels** (its text amplifiers), **Details** and
**State**, and above them **Edit shape** and, for a kind that has a direction, **Reverse
direction**. It has no **Transform** tab and takes no recorded shape. A point symbol's
page is described under [the map](map#control-measures).

Layers have no page in this dock: a layer is edited in the
[Layers tab](orbat#layers-tab).
