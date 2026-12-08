#!/usr/bin/env bash
# Starts a virtual display with a window manager, serves it over VNC and noVNC on
# 127.0.0.1 only, and keeps QGIS running on it: when QGIS exits, it starts again.
set -euo pipefail

export DISPLAY=":${DISPLAY_NUMBER:-99}"
vnc_port=${VNC_PORT:-5900}
novnc_port=${NOVNC_PORT:-6080}

# 96 DPI, so Qt does not scale the UI: at Xvfb's default of 100 it draws everything 4 %
# larger, and Qt's widget coordinates stop matching the screen's pixels.
# A restarted container keeps /tmp, and Xvfb refuses to start over the old lock.
rm -f "/tmp/.X${DISPLAY_NUMBER:-99}-lock" "/tmp/.X11-unix/X${DISPLAY_NUMBER:-99}"
Xvfb "$DISPLAY" -screen 0 "${SCREEN_SIZE:-1920x1080x24}" -dpi 96 -nolisten tcp &
until xdpyinfo >/dev/null 2>&1; do sleep 0.2; done
openbox &
x11vnc -display "$DISPLAY" -localhost -rfbport "$vnc_port" -forever -shared -nopw -quiet &
websockify --web /usr/share/novnc "127.0.0.1:$novnc_port" "127.0.0.1:$vnc_port" &

while true; do
    qgis --nologo --noversioncheck "$@" || echo "qgis exited with status $?, restarting"
    sleep 2
done
