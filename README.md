<p>
  <img src="plugin/resources/icons/logo.svg" alt="The plugin's icon: a friendly unit symbol with a bird" height="84">
  &nbsp;&nbsp;
  <img src="logo.png" alt="Spatial Orbatter" height="96">
</p>

[![CI](https://github.com/lniemi/spatial-orbatter/actions/workflows/ci.yml/badge.svg)](https://github.com/lniemi/spatial-orbatter/actions/workflows/ci.yml)
[![QGIS 3.40+ and 4.x](https://img.shields.io/badge/QGIS-3.40%2B%20%7C%204.x-589632)](https://qgis.org)
[![Documentation](https://img.shields.io/badge/docs-lniemi.github.io%2Fspatial--orbatter-0b7a94)](https://lniemi.github.io/spatial-orbatter/)
[![GPLv2 license](https://img.shields.io/badge/License-GPLv2-blue.svg)](LICENSE)
[![Stand With Ukraine](https://raw.githubusercontent.com/vshymanskyy/StandWithUkraine/main/badges/StandWithUkraine.svg)](https://stand-with-ukraine.pp.ua)

# Spatial Orbatter

A QGIS plugin that puts [ORBAT Mapper](https://orbat-mapper.app)'s scenario editor on a
QGIS map. Build an order of battle, place units with NATO APP-6 or MIL-STD-2525 symbols,
give them tracks and states over time, draw control measures and play the scenario back,
with every QGIS layer, projection and print layout underneath. Scenario files are ORBAT
Mapper's own, so a scenario moves between the web app and QGIS without conversion.

Spatial Orbatter is an unofficial companion to ORBAT Mapper, not affiliated with or
endorsed by its authors. It includes MIT-licensed code from ORBAT Mapper, its control
measures and symbology converter, milsymbol and milstandard-e; their notices are in
[`plugin/THIRD-PARTY-NOTICES.md`](plugin/THIRD-PARTY-NOTICES.md).

![The editor with the Northern Storm 1985 sample scenario open](website/static/img/editor/overview.png)

## Features

- **The ORBAT Mapper editor**: the ORBAT of sides, groups and units; unit details with the
  symbol picker, TO&E and supplies, range rings and speeds; events; feature layers and map
  layers; selecting units by category and a search palette.
- **Time**: a timeline, a list of the unit changes around the current time, playback with
  a speed slider, units moving along their tracks, moves and hierarchy changes recorded
  as timed states, the day/night terminator.
- **On the map**: drawing features, the 175 kinds of control measures of
  `@orbat-mapper/control-measures` with a catalogue to pick them from, point symbols,
  unit symbols sized by echelon, measurements and an MGRS reference grid.
- **Files**: ORBAT Mapper scenarios, encrypted ones included, with recovery drafts of
  unsaved work; import from Spatial Illusions, Order of Battle Generator, GeoJSON, GPX,
  KML and KMZ, MilX, CSV and XLSX and images; export to GeoJSON, KML and KMZ, CSV and
  XLSX, MilX and the Spatial Illusions builder.
- **Remote control**: a local JSON-RPC API with a change stream, through which other programs
  read and edit the open scenario.

Symbols are drawn by [milsymbol](https://github.com/spatialillusions/milsymbol), running on
Qt's JavaScript engine inside QGIS: no native dependencies, one zip for every platform.

## Install

Spatial Orbatter runs on QGIS 3 (Qt 5) and QGIS 4 (Qt 6), and has been tested on QGIS
3.40.8 (Bratislava) and newer 3.x releases and on QGIS 4.2. It is in the
[QGIS plugin repository](https://plugins.qgis.org/plugins/spatial_orbatter/): in QGIS open
**Plugins › Manage and Install Plugins…**, search for *Spatial Orbatter* and click
**Install Plugin**. The plugin manager also offers each new version as an upgrade.

For the latest state of `develop`, download `spatial-orbatter-X.Y.Z.zip` from the
*Development build*'s *Assets* on the
[Releases page](https://github.com/lniemi/spatial-orbatter/releases) and install it with
**Install from ZIP** in the same dialog. Not the *Source code* archives: they hold the
whole repository and QGIS cannot install them.

The [installation guide](https://lniemi.github.io/spatial-orbatter/installation) has the
details, and installing from a clone for development.

## Documentation

<https://lniemi.github.io/spatial-orbatter/> covers installation, the editor dock by dock,
the file formats, the remote-control API and development. Its version menu switches
between the latest release and *Next*, the documentation of `develop`.

## Development

```bash
git clone --recurse-submodules https://github.com/lniemi/spatial-orbatter.git
cd spatial-orbatter
python create_qgis_venv.py
source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
pre-commit install --install-hooks
cd plugin && python build_dev.py setup   # links the plugin into your QGIS profile
```

`dev/remote/test.sh` runs the tests as CI does, in a `qgis/qgis` container. CI tests every
pull request on the current QGIS LTR, and releases also on the latest QGIS and on Windows.
[CONTRIBUTING.md](CONTRIBUTING.md) describes branches, pull requests, CI and releases;
`dev/remote` holds a headless QGIS for developing on a server, in Docker or the machine's
own with `run-local.sh`, and `smoke.py`, an end-to-end run of the editor against it.

## About

Spatial Orbatter began as a small plugin for making NATO symbols and placing them on a
QGIS map, and grew into a port of ORBAT Mapper's scenario editor.

Bug reports and questions are welcome in the
[issues](https://github.com/lniemi/spatial-orbatter/issues).

## Related projects

- [ORBAT Mapper](https://orbat-mapper.app) ([source](https://github.com/orbat-mapper/orbat-mapper)):
  the web scenario editor this plugin follows.
- [milsymbol](https://github.com/spatialillusions/milsymbol) and the
  [Spatial Illusions unit generator](https://www.spatialillusions.com/unitgenerator/).
- [SIDC picker](https://sidc.milsymb.net/#/APP6) ([source](https://github.com/kjellmf/sidc-picker)):
  a reference for symbol codes.
- [ODIN](https://odin.syncpoint.io/en/) ([source](https://github.com/syncpoint/ODINv2)):
  open-source desktop software for military symbols and plans.
- [map.army](https://www.map.army/): a web map for military symbols.
- [Esri Military Symbology Editor](https://pro.arcgis.com/en/pro-app/latest/help/production/military-symbology-editor/military-symbology-editor-intro.htm):
  the ArcGIS Pro counterpart.
- [qgis-milstd2525-plugin](https://github.com/planetfederal/qgis-milstd2525-plugin): an
  earlier MIL-STD-2525 renderer for QGIS, no longer maintained.
- [Tactical Symbols APP6](https://plugins.qgis.org/styles/82/): a QGIS style of manoeuvre
  lines and control points.

## License

GNU General Public License, version 2. See [LICENSE](LICENSE).
