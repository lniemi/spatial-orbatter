# spatial-orbatter

A QGIS plugin that puts ORBAT Mapper's scenario editor on a QGIS map: an order of battle,
units with NATO APP-6 or MIL-STD-2525 symbols, tracks and states over time, control
measures and playback, saved in ORBAT Mapper's own file format.

## Tech Stack

- **Core:** QGIS 3.40 or newer and QGIS 4 (Qt 5 and Qt 6 through `qgis.PyQt`), Python 3.10+
- **Symbols and control measures:** milsymbol and `@orbat-mapper/control-measures`, running
  on Qt's QJSEngine (JS bundles committed under `plugin/resources/js`; no native dependencies)
- **Development:** pytest, ruff, pre-commit; a headless QGIS with a remote-control API in `dev/remote`

## Quick Start

```bash
# Clone with submodules
git clone --recurse-submodules https://github.com/lniemi/spatial-orbatter.git
cd spatial-orbatter

# Setup development environment
python create_qgis_venv.py
.venv\Scripts\activate  # Linux/macOS: source .venv/bin/activate
pip install -r requirements-dev.txt

# Build and setup (recommended)
cd plugin
python build_dev.py setup
```

### build_dev.py Commands

| Command | Description |
|---------|-------------|
| `setup` | First-time setup: compile resources (if any) + create symlink to QGIS |
| `status` | Show current setup status |
| `link` | Just create/update symlink |

```bash
python build_dev.py setup    # First-time setup
python build_dev.py status   # Check current status
```

There is no library build step: the symbol engine is QGIS's own QJSEngine and the milsymbol JS bundles are committed.

## Where things are

| Folder | What |
|---|---|
| `plugin/scenario` | The ORBAT Mapper scenario model, pure Python |
| `plugin/editor` | The scenario editor in QGIS: session, map layers, docks, toolbar. Its [README](plugin/editor/README.md) has the design, the responsiveness rules and the feature-by-feature comparison with the web app |
| `plugin/remote` | The remote-control API |
| `plugin/core` | The symbol engine on Qt's JavaScript engine, its cache, the field names and the settings |
| `plugin/interop`, `plugin/timeline`, `plugin/ui` | Reading a scenario file, time projection, the plugin settings dialog and a wrapping layout |
| `plugin/utils`, `plugin/resources`, `plugin/tests` | Logging and helpers, UI files and icons, the pytest suite |
| `dev/remote`, `dev/windows` | A headless QGIS to develop against, the QGIS version matrix, the Windows test machine |
| `website` | The documentation site |

## Development Guidelines

**IMPORTANT:** Do NOT write tests unless explicitly requested. Focus on implementation code only.

## Git and pull requests

The flow is in [CONTRIBUTING.md](CONTRIBUTING.md). For a Claude session:

- Work on a `feature/<slug>` branch from `origin/develop`. Never push to `develop` or
  `master`: both are protected and take pull requests only.
- Before a pull request is marked ready, run `pre-commit run --all-files` and
  `dev/remote/test.sh`. Open the pull request
  as a draft until then: a ready pull request runs CI.
- Titles in Conventional Commits form; they become the changelog. Merge with a merge commit.
- Releases only when asked: `python scripts/prepare_release.py [--major]`, then the pull
  request `develop` → `master`.

## Development Commands

```bash
dev/remote/test.sh             # the pytest suite in a qgis/qgis container, as CI runs it
dev/remote/run-local.sh &      # this machine's QGIS without a window, the plugin loaded
dev/remote/smoke.py            # the editor end to end against that QGIS
dev/remote/matrix.sh           # tests and smoke run on every supported QGIS release
ruff check && ruff format      # lint and format
```

The editor's design is documented in [plugin/editor/README.md](plugin/editor/README.md).
