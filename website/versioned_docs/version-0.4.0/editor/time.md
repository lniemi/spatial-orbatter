---
title: Time and playback
---

# Time and playback

Everything in a scenario can change over time: a unit's position, symbol, status,
hierarchy and equipment, a feature's geometry and style, a layer's visibility. The
clock at the top left of the map shows the scenario time, and the whole editor follows
it.

## The timeline

The ruler at the bottom shows the days (or months, zoomed out) around the current time,
the scenario's events as dots and, above them, a histogram of when things change. Drag
the ruler to move the clock, scroll to zoom it, click an event to jump to it, or click
anywhere else to go to the nearest quarter hour. A right-click zooms, adds an event at
that time or hides the timeline. The breadcrumbs above the ruler show the active unit's
place in the hierarchy at that time.

The time controls on the toolbar step to the previous and the next event and a day back
or forward, and **Set scenario time…** opens a dialog with a date and time in the
scenario's zone.

## Unit changes

**Unit changes** on the toolbar opens a list above the timeline of everything that
changes around the current time: each timed state of a unit or map item within the
chosen window (an hour to a week either side), with its time, unit, side and what it
changes, and the scenario's events among them. A red line marks the present and what is
still to come is muted.

- The chips above the list count each kind of change (location, symbol, status,
  hierarchy, resources and so on); click one to hide that kind.
- **Trips** adds the units that are under way: those already travelling when the window
  starts, and the legs that set off inside it.
- **Only in map view** keeps the changes that happen in view, or whose unit is in view
  now, and the filter field matches names.
- Click a row to go to its time with its unit selected; double-click to zoom to it too.
- Under the list, **Previous change** and **Next change** jump to the nearest change
  outside the window, and say so when the filters are what empties it.

<Shot src="/img/editor/unit-changes.png" alt="The Unit changes list above the timeline" />

The web app's second view of the same changes, lanes with bars that can be dragged in
time, is not in the plugin, and the list's columns cannot be hidden.

## Playback

**Play** moves the clock forward continuously, at 15 hours of scenario time a second to
begin with. Its menu holds **Speed up** (`>`) and **Slow down** (`<`), which double and
halve the speed, a slider that shows the speed in scenario time per second, from about
13 seconds to 160 days, **Loop playback** between two markers, **Add marker**, which
sets one at the current time, and **Clear markers**. The markers are not drawn on the
ruler. `Alt+P` or `k` plays and pauses.

During playback the units glide along their tracks at up to 60 frames a second and
the panels follow the clock a few times a second. The units are drawn over the map as
QGIS last rendered it, pixel for pixel as the map draws them at rest, so a heavy basemap
does not slow them down. When a feature or a control measure appears, changes or goes,
QGIS redraws the map in the background and the units keep moving meanwhile. Range
rings that are shown follow a moving unit at the rate QGIS redraws their layer, about
20 times a second.

## Recording changes

**Rec** turns recording on and off. Its menu chooses what to record, **Unit hierarchy**
and **Unit position**, the same choice as the *Hierarchy* and *Position* switches at the
foot of the ORBAT tab; to begin with, positions are recorded and the hierarchy is not.
With **Unit hierarchy** on, moving a unit in the tree adds a timed state at the current
time instead of changing the unit for all time. A move on the map is always a timed
position at the current time, and the **Move unit** tool moves units only while **Unit
position** is on.

## Time formats

The **Time and date** tab of the display settings chooses how times are written:
ISO 8601, localized in a language of your choice with a date and a time style, or a
military date-time group (`111000QMAR82`). The scenario format is used in the panels
and the clock, the map format for track timestamps.

<Shot narrow src="/img/editor/settings-time.png" alt="The Time and date tab with the military date-time group chosen for the map" />
