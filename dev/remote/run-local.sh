#!/usr/bin/env bash
# Runs the machine's own QGIS without a window (Qt's offscreen platform) on a throwaway
# profile in home/, with the plugin linked from this working tree and the remote-control
# API on, so rc.py can drive it where there is no Docker. xdotool commands (click, key,
# type) have no display to reach; press, mouse, shot and call work.
set -euo pipefail
cd "$(dirname "$0")"
set -a; . ./.env; set +a
profile=home/profiles/default
mkdir -p "$profile/python/plugins" "$profile/QGIS" shots
ln -sfn "$(cd ../../plugin && pwd)" "$profile/python/plugins/spatial-orbatter"
for ini in QGIS3.ini QGIS4.ini; do
    [ -f "$profile/QGIS/$ini" ] || cp QGIS3.ini "$profile/QGIS/$ini"
done
# A conda python earlier on PATH becomes embedded Python's home, and QGIS then finds no PyQt.
export PATH=/usr/local/bin:/usr/bin:/bin
# QGIS also runs the user's own startup.py from the data folder, whatever the profile; a
# desktop-theme script there would recolour this throwaway profile and every screenshot.
export XDG_DATA_HOME="$PWD/home/share"
# A crash inside Qt then leaves the Python stack that led to it on stderr.
export PYTHONFAULTHANDLER=1
# Without a screen description the offscreen platform gives QGIS an 800x800 display.
export QT_QPA_PLATFORM="offscreen:configfile=$PWD/offscreen-screen.json" PYTHONDONTWRITEBYTECODE=1
export SPATIAL_ORBATTER_RC_PORT="$RC_PORT" SPATIAL_ORBATTER_RC_TOKEN="$RC_TOKEN" SPATIAL_ORBATTER_RC_DEV=1
exec qgis --nologo --noversioncheck --profiles-path "$PWD/home" --code "$PWD/local_startup.py" "$@"
