# QGIS LTR on a virtual X display that a browser can watch through noVNC, for
# developing the plugin on a headless server. See README.md.
FROM qgis/qgis:ltr

# python3-pyqt5.qtquick carries PyQt5.QtQml, which the symbol engine (QJSEngine)
# needs and the base image lacks. xdotool and x11-utils are for scripted input
# and window inspection from `docker compose exec`; gdb is for backtraces of a
# QGIS that stalls (the container gets the ptrace capability in compose.yaml).
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        python3-pyqt5.qtquick \
        openbox x11vnc novnc websockify xdotool x11-utils \
        fonts-noto-core gdb \
    && rm -rf /var/lib/apt/lists/*

COPY entrypoint.sh /usr/local/bin/qgis-remote
ENTRYPOINT ["/usr/local/bin/qgis-remote"]
