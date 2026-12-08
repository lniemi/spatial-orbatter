---
title: Working on the plugin
---

# Working on the plugin

## Setup

Follow [Installation from the repository](../installation#from-the-repository): a
virtual environment made by `create_qgis_venv.py` (it finds your QGIS's Python so the
`qgis` module imports), the development requirements, and `build_dev.py setup` to link
the plugin into your QGIS profile. Reload it with Plugin Reloader after each change.

## Layout of the repository

| Path | What |
|---|---|
| `plugin/scenario` | The scenario model: the file format and its upgrades, the store with undo, time projection, import and export codecs, geometry |
| `plugin/editor` | The ORBAT Mapper editor: docks, map layers and tools, playback, the settings dialog |
| `plugin/remote` | The [remote-control API](../remote-control) and the development methods behind it |
| `plugin/core`, `plugin/ui` | The symbol generator on Qt's JavaScript engine, its cache, the plugin settings |
| `plugin/resources/js` | milsymbol and `@orbat-mapper/control-measures`, as built by upstream |
| `plugin/tests` | pytest tests, run with `pytest plugin/tests` in the environment above |
| `dev/remote` | A headless QGIS for development on a server, in Docker or the machine's own, see [the development container](dev-container) |
| `website` | This documentation, a Docusaurus site |

`plugin/editor/README.md` describes the editor's design and keeps the feature-by-feature
comparison with the web app and the responsiveness rules.

## Branches, pull requests and code style

Work happens on short `feature/<slug>` branches merged into `develop` through pull
requests; `master` only takes releases. Ruff formats and lints the code (`ruff format`,
`ruff check`), with the settings in `pyproject.toml`, and pre-commit runs it with a few
file checks. Commits and pull request titles follow Conventional Commits.
[`CONTRIBUTING.md`](https://github.com/lniemi/spatial-orbatter/blob/develop/CONTRIBUTING.md)
has the whole flow, what CI runs when, and why it is sparing with Actions minutes.

## Tests

```bash
dev/remote/test.sh                 # pytest in a fresh qgis/qgis:ltr container, as CI runs it
QGIS_TAG=latest dev/remote/test.sh # against the latest QGIS
dev/remote/test.sh -k cache        # arguments go to pytest
pytest                             # in the environment above: quicker, less faithful
```

Run `test.sh` before marking a pull request ready: it is the same suite CI's quick tier
runs, and on your machine it costs nothing.

### Every supported QGIS at once

```bash
dev/remote/matrix.sh               # QGIS 3.40, 3.44, 4.0, 4.2 and 4.4
dev/remote/matrix.sh 4.2           # only this release
STEPS=smoke dev/remote/matrix.sh   # only one step: imports, tests or smoke
```

`matrix.sh` needs only Docker, not a QGIS of your own. For each release it starts the
official `qgis/qgis` image and runs three steps: every module of the plugin imported, the
pytest suite, and the editor's smoke run against a QGIS on a virtual display. The first
run downloads about 4 GB per release; Docker keeps the images, so later runs take about a
minute per release. Logs are in `dev/remote/home/matrix/`.

Run it when a change touches a QGIS or Qt API. It is how the supported range was
established: QGIS 3.40 is the oldest release the editor's smoke run passes on. Older
releases can be named (`dev/remote/matrix.sh 3.34`) to see what they lack. The 3.44 image
is the Ubuntu 24.04 build, whose older Python bindings crash where the newest build does
not, so a pass there means more than a pass on the newest image.

### On Windows

```bash
dev/windows/run.sh                 # the tests and the smoke run on Windows 11
```

`dev/windows` builds a Windows 11 virtual machine in a container on a Linux machine with
KVM, with the long-term and the latest QGIS installed side by side, and `run.sh` copies
the working tree into it and runs the tests and the smoke run against each. Building the
machine is a one-time, hour-long, unattended step; its
[README](https://github.com/lniemi/spatial-orbatter/blob/develop/dev/windows/README.md)
has the commands.

The suite covers the symbol engine and its cache, not the editor. The editor's check is
`dev/remote/smoke.py`, run against a development QGIS, in
[the container or without Docker](dev-container): it builds a scenario over the
remote-control API, moves time, exports every format, saves and reopens the file, and
fails on any API error or any warning in the QGIS message log.

```bash
cd dev/remote
python3 rc.py wait                 # until the plugin's API answers
python3 smoke.py                   # exit status 0 when everything held
```

## Releases

A release is two pull requests. `python scripts/prepare_release.py` (with `--major` for a
big release) writes the next version and a changelog entry into `plugin/metadata.txt`,
freezes these docs under that version and opens its pull request into `develop`. Once it
is merged, the pull request from `develop` into `master` runs the full tests, and its
merge tags the release and publishes the plugin zip. Between releases, every merge into
`develop` publishes a `dev` build for testers.

## Building the documentation

```bash
cd website
npm ci
npm start          # a live preview of the Next docs at http://localhost:3000/spatial-orbatter/
npm run build      # the whole site, both versions, in website/build
```

Merges into `develop` that touch `website/` publish the site to GitHub Pages through the
`docs.yml` workflow. It shows the latest release's docs by default and these, the ones on
`develop`, as *Next* in the version menu. Change the docs in the same pull request as the
code they describe.

## Recording a workflow

The plugin can record what you do in QGIS as named events rather than mouse positions:
the button, menu item, tab or map coordinate clicked, the QGIS action that fired, the
values typed into fields, the dialogs and forms opened, and changes to layers, selections
and edits. That log is what someone, or an assistant, needs to reproduce or automate a
workflow.

1. Tick **Plugins › spatial-orbatter › Record Workflow**.
2. Do the workflow. Press **Ctrl+Alt+N** to add a note on *why* you do something, the part
   no recorder can capture.
3. Untick it. The message bar names the session folder,
   `~/.qgis_symbols/workflow_recordings/<timestamp>/`, with `events.jsonl`, annotated
   screenshots in `shots/`, `session.json` and a readable `transcript.md`.

Password fields are redacted and plain typing is not logged key by key, but the log holds
window titles, file paths and layer names: read it before sharing.
