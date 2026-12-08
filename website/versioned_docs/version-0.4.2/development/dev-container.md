---
title: The development container
---

# The development container

`dev/remote` runs QGIS 3.44 in Docker on a virtual display, with the plugin loaded from
the working tree, for development on a machine without a desktop. A browser shows the
display through noVNC, and `rc.py` drives the plugin through its remote-control API.
Everything listens on `127.0.0.1` only.

## Start it

```bash
cd dev/remote
./setup.sh                                  # once: writes .env (uid, ports, API token) and home/
docker compose up -d --build                # build the image and start QGIS
python3 rc.py wait                          # until the plugin's API answers
```

The plugin folder is mounted, so after a code change `python3 rc.py reload` reloads the
plugin and `python3 rc.py restart` starts a fresh QGIS; neither needs a rebuild.

`dev/remote/test.sh` is separate from the running QGIS: it runs the test suite in a fresh
`qgis/qgis:ltr` container, the way CI does, and throws the container away afterwards.

## Watch it

Open `http://127.0.0.1:6080/vnc.html?autoconnect=1&resize=scale` on the machine. From
elsewhere, tunnel the port first:

```bash
ssh -L 6080:127.0.0.1:6080 yourserver
```

## Drive it

```bash
python3 rc.py open ~/scenarios/falkland82.json
python3 rc.py shot screen                   # a PNG of the display in shots/
python3 rc.py press --text "Events"         # click a button or tab inside Qt
python3 rc.py mouse click 600 400           # click the map at canvas pixel 600,400
python3 rc.py call time.set '{"t": "1982-05-21T06:00:00-03:00"}'
python3 rc.py call dev.messages             # the QGIS message log, where exceptions go
python3 rc.py call dev.profile '{"seconds": 10}'      # frame times: clock moves, renders, GC
python3 rc.py call dev.sample '{"seconds": 3}'        # cProfile the main thread for 3 s ...
python3 rc.py call dev.sample.report '{"limit": 30}'  # ... then what cost the most
python3 rc.py call dev.stacks '{"seconds": 10}'       # note the main thread's stack every 5 ms ...
python3 rc.py call dev.stacks.report '{"overMs": 50}' # ... then where it was in each slow frame
python3 rc.py call dev.paint                          # what one repaint of the map costs
python3 rc.py call dev.memory                         # memory in use, live objects by type
python3 rc.py call dev.map_layers                     # the map layers, to switch on and off
```

`python3 rc.py --help` lists every command; the `dev.*` methods exist wherever
`SPATIAL_ORBATTER_RC_DEV=1` is set, as it is here, and are the tools for keeping the
editor responsive. The display runs at 96 DPI so that screenshots compare pixel for
pixel with a browser at 1920×1080, which is how the editor is checked against the web
app.

## Without Docker

`run-local.sh` starts the machine's own QGIS with no window (Qt's offscreen platform) on
a throwaway profile under `dev/remote/home/`, with the plugin linked from the working
tree and the API on. It needs `setup.sh` to have written `.env`. This is how the plugin
is tested against a QGIS that has no Docker image to hand, QGIS 4 on Qt 6 for one.

```bash
cd dev/remote
./run-local.sh &                            # stop it with: pkill -x qgis.bin
python3 rc.py wait
python3 smoke.py                            # builds, exports and reopens a scenario; fails on any error
```

`rc.py` works against it as above, except `click`, `key` and `type`, which need an X
display; `press`, `mouse`, `shot` and `call` do not. Input goes through the API instead:
`dev.click` takes `index` or `at` to tell two matches apart, `dev.timeline_zoom {steps}` zooms the timeline by wheel notches, in or out.
`dev.type` types `text` and
presses `keys` in a widget, `dev.tree.drop` drops onto a tree row, and `dev.popup.close`
and `dev.dialog.close` close an open menu or modal dialog. Started as
`SPATIAL_ORBATTER_FAULT_LOG=/some/file ./run-local.sh`, QGIS writes the Python stack of
a crash and every uncaught exception to that file.

`dev/remote/README.md` has the rest: where the container's files live, what to do when
QGIS stalls, and the known problems with vector-tile basemaps.
