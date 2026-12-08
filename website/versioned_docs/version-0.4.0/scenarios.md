---
title: Scenario files, import and export
---

# Scenario files, import and export

## The scenario file

A scenario is one JSON file in ORBAT Mapper's format (version 3.7.0 at the time of
writing). The plugin reads older versions and upgrades them as the web app does, and
writes the current version, so a file saved here opens in the browser and the other way
round. The file holds the sides, groups and units with their states over time, the
events, the feature and map layers, the catalogues and the settings.

An encrypted scenario is the web app's *Download encrypted scenario*: AES-256-GCM with a
key derived from the password. **Download encrypted scenario…** on the toolbar writes
one; opening or importing one asks for the password.

## Saving and recovering

**Save scenario** writes the scenario beside its file first and then swaps the two, so
an interrupted save never leaves a half-written file. A file that is a symbolic link is
written at its target, and the file keeps its permissions. When a save fails (a full
disk, a folder that is gone) a message says why and the scenario stays unsaved.

Between saves the plugin keeps a recovery draft of the open scenario in the QGIS
profile, under `spatial_orbatter/drafts`, written a couple of seconds after your last
edit, or once playback stops. If QGIS crashes, loses power or is closed with unsaved
work, the draft is offered on the message bar the next time the editor opens ("Unsaved
work on … can be recovered", for the newest three drafts) and when you open the file it
belongs to ("A newer recovery draft … is available"; a draft older than the file is
offered when it holds other work). You can keep working before answering: the offered
draft is kept as it was, and closing the message keeps it too. **Restore draft** opens
it as an unsaved scenario over its file, asking first when the open scenario has unsaved
changes; **Discard draft** deletes it. Saving, undoing back to the saved state, or
choosing to discard your changes when opening another scenario, removes the draft. A
scenario opened from an encrypted file is never drafted, since the draft would hold it
unencrypted, and a draft left alone for a month is cleared away.

## Import

**Import data…** on the toolbar loads a file, a URL or pasted text, detects the format
as the web app does and lets you override it, then shows the steps that format needs.

| Format | What comes in |
|---|---|
| ORBAT Mapper scenario, plain or encrypted | A side or a group merged into the open scenario (update, replace or copy, units with or without their states), its layers, or its catalogues and custom symbols, with a review of the changes before they apply |
| Spatial Illusions ORBAT builder, Order of Battle Generator | Units under a root unit of your choice |
| GeoJSON, GPX | Scenario features into a layer, units with a name and symbol column, or tracks assigned to units |
| KML, KMZ | A map layer drawn in the web app's look or with the file's own styles, folders left out as you choose |
| MilX (map.army) | The point graphics as units |
| CSV, TSV, XLSX | Units added or updated from a spreadsheet, with a column mapping the dialog guesses; an ODIN DRAGON export with its equipment and personnel |
| Image | A picture placed on the map as a map layer |

<Shot src="/img/editor/import.png" alt="The Import data dialog's first step" />

## Export

**Export scenario…** writes the scenario or parts of it for other tools, with the
options the web app's export dialog has for each format.

| Format | What goes out |
|---|---|
| ORBAT Mapper | The whole scenario, optionally encrypted |
| GeoJSON | The units with a position now and the scenario's features, control measures as their drawn parts, with or without ids |
| KML, KMZ | Units and features in folders (one, per side or per side and group), at the current time, at an event's time or a folder per event; a KMZ embeds the symbols as pictures, with control-measure labels native or rendered |
| CSV, XLSX | A row per unit with the columns and the location format you choose; one sheet per side if you like |
| MilX | The units as map.army point graphics, a layer per side or one for all |
| Spatial Illusions ORBAT builder | A unit's hierarchy for the web ORBAT builder |

Snapshot groups and presets, which the web app can put into a partial export, are
neither exported nor imported.

Maps as pictures are QGIS's own job: **Project › Import/Export › Export Map to Image…**
or a print layout, which can include any other layer and a scale bar.
