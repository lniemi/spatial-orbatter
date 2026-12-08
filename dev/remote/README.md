# Development QGIS on a headless machine

QGIS 3.44 LTR in Docker on a virtual display, with the plugin loaded from this working
tree. A browser shows the display through noVNC, and `rc.py` drives the plugin through
its remote-control API: screenshots, widget lookup, clicks, and the scenario methods.
Everything listens on 127.0.0.1 only.

## Start it

```bash
./setup.sh                                  # once: writes .env (uid, ports, API token) and home/
sg docker -c 'docker compose up -d --build' # build the image and start QGIS
python3 rc.py wait                          # until the plugin's API answers
```

`sg docker` is only needed in a shell that started before your user joined the docker
group. The plugin folder is mounted, so code changes need `python3 rc.py reload` (or
`restart` for a fresh QGIS), not a rebuild.

## Watch it

Open `http://127.0.0.1:6080/vnc.html?autoconnect=1&resize=scale` on the server. From
another machine, tunnel the port first:

```bash
ssh -L 6080:127.0.0.1:6080 server           # then open the same address locally
```

## Drive it

```bash
python3 rc.py open ~/code/orbat-mapper/public/scenarios/falkland82.json
python3 rc.py shot screen                   # PNG in shots/
python3 rc.py press --text "Events"         # click a button or tab inside Qt
python3 rc.py mouse click 600 400           # click the map at canvas pixel 600,400
python3 rc.py call time.set '{"t": "1982-05-21T06:00:00-03:00"}'
python3 rc.py call dev.messages             # QGIS message log, where plugin exceptions go
python3 rc.py call dev.profile '{"seconds": 10}'  # frame times of the last 10 s: clock moves, renders, GC
python3 rc.py call dev.sample '{"seconds": 3}'    # cProfile the main thread for 3 s ...
python3 rc.py call dev.sample.report '{"limit": 30}'  # ... then what cost the most (sort: cumulative|tottime)
python3 rc.py call dev.stacks '{"seconds": 10}'   # note the main thread's stack every 5 ms ...
python3 rc.py call dev.stacks.report '{"overMs": 50}'  # ... then where it was during each slow playback frame
python3 rc.py call dev.paint                      # what one repaint of the map canvas costs
python3 rc.py call dev.repaints '{"seconds": 5}'  # count every widget's repaints ...
python3 rc.py call dev.repaints.report            # ... then which repainted most
python3 rc.py call dev.theme_icons '{"text": "play"}'  # QGIS theme icon names for getThemeIcon
```

`python3 rc.py --help` lists every command. The API methods are in
`plugin/remote/api.py` and `plugin/remote/scenario_methods.py`.

The display runs at 96 DPI, so Qt draws one to one: `locate` rectangles and `click X Y`
are screen pixels, and screenshots compare pixel for pixel with a browser at 1920x1080.
`click --name` sends xdotool to the widget's centre, which misses a check box or radio
button whose text ends before it; `press --name` clicks inside Qt and always hits.
At Xvfb's default of 100 DPI Qt scales everything by 1.04 and clicks land beside their
targets.

## Without Docker

`run-local.sh` starts the machine's own QGIS with no window (Qt's offscreen platform) on
a throwaway profile under `home/`, the plugin linked from this working tree and the API
on. It needs `setup.sh` to have written `.env`. `rc.py` works against it as above, except
`click`, `key` and `type`, which need an X display; `press`, `mouse`, `shot` and `call` do
not. This is how the plugin is tested against a QGIS that has no Docker image to hand,
QGIS 4 on Qt 6 for one.

```bash
./run-local.sh &                            # stop it with: pkill -x qgis.bin
python3 rc.py wait
python3 smoke.py                            # builds, exports and reopens a scenario; fails on any error
```

`smoke.py` runs against the container too. A context menu holds the `mouse` call that
opened it until it closes: `rc.py call dev.popup.close` from a second shell lists its
entries and closes it, and `dev.dialog.close` does the same for a modal dialog.

With no X display, input goes through the API: `dev.click` also takes `index` (which
match, where a text is on screen twice) or `at` (a screen point from `dev.widgets`),
`dev.timeline_zoom {steps}` zooms the timeline by wheel notches, in or out.
`dev.type` types `text` and presses `keys` in a widget, and `dev.tree.drop` delivers a
drag and drop onto a tree row. `dev.mouse` with `target` `widget:<a tree or list>` goes
to its viewport, so hovering a row works.

For a suspected leak, `rc.py call dev.memory` reports the resident memory, malloc's held
and in-use megabytes, the live Python objects by type and the canvas's items (Python's
collector runs first; `{"trim": true}` also hands unused heap back to the system and
reports what that freed). `dev.map_layers` lists the map
layers and, with `visible` and `names`, switches them on or off, to find the layer a
cost on every redraw belongs to. Compare
the in-use figure after the map has been still for a minute: resident memory also
counts what malloc keeps for reuse and what idle render threads still cache.

QGIS hides what killed it and shows uncaught exceptions in a dialog nobody sees here.
Start with `SPATIAL_ORBATTER_FAULT_LOG=/some/file ./run-local.sh` and both are written
there: the Python stack of a crash, and every uncaught exception.

## Every supported QGIS

`./matrix.sh` runs the plugin against QGIS 3.40, 3.44, 4.0, 4.2 and 4.4, each in its own
`qgis/qgis` container: every module imported (`import_probe.py`), the pytest suite, and
`smoke.py` against a QGIS on a virtual display. It needs only Docker. `./matrix.sh 4.2`
runs one release, `STEPS=smoke ./matrix.sh` one step; logs go to `home/matrix/`.

## Where things live

| Path | What |
|---|---|
| `home/` | The container user's home: QGIS profile, settings, symbol cache. Not in git |
| `shots/` | Screenshots from `rc.py shot`. Not in git |
| `.env` | Ports and the API token. Not in git |
| `QGIS3.ini`, `openbox-rc.xml` | Seeds `setup.sh` copies into `home/` |

## When QGIS stalls

A container restart (`docker compose restart qgis`) works once the image is rebuilt with the
current entrypoint, which clears the old X lock; before that, remove `/tmp/.X99-lock` in the
container first. `pgrep -f qgis.bin` finds the process (`ps -C qgis` does not).

`python3 rc.py call status` answers without waiting for a render and reports the map's CRS,
scale and whether it is drawing; a screenshot waits for the render to finish. For
backtraces of every QGIS thread (the container may ptrace, as root inside it):

```bash
sg docker -c 'docker compose exec -u 0 qgis sh -c "gdb -p \$(pgrep -x qgis.bin) -batch -ex \"thread apply all bt 25\""'
```

## Known problems

Closing QGIS normally (Ctrl+Q) with the OpenFreeMap basemap on the map can stall for
minutes: QGIS waits for queued vector-tile downloads, and each download first merges the
system certificate list. `rc.py restart` exits hard and avoids it; if QGIS does hang,
`sg docker -c 'docker compose exec qgis pkill -9 -x qgis.bin'` and the container starts
a fresh one.

With the map in a geographic CRS (EPSG:4326) and Antarctica near the view, the vector-tile
basemap can pin a CPU for minutes: QGIS's background renders of the neighbouring areas
reach past the pole, where the Web Mercator tile range has no end, and the tile loader
queues requests without stopping. The editor puts a new scenario's project in EPSG:3857,
as ORBAT Mapper's map is, which avoids it, and switches those background renders off
while a scenario is open.
