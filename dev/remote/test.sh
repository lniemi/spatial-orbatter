#!/usr/bin/env bash
# The plugin's test suite as CI's quick tier runs it: pytest in a fresh qgis/qgis:ltr
# container on a virtual display. Run it before opening a pull request; it costs no
# Actions minutes. QGIS_TAG=latest tests against the latest QGIS instead.
#
#   dev/remote/test.sh                      # the whole suite
#   dev/remote/test.sh -k symbol_cache      # arguments go to pytest
#
# The repository's files (tracked, and new ones not yet added) are copied into the
# container rather than mounted, so the caches and bytecode the tests write, as root,
# never land in the working tree. A Python too old for the pinned requirements (QGIS 3.22's
# 3.8) gets whatever pytest, pytest-qt and pytest-qgis it can install. Downloaded packages stay in a Docker volume between runs.
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"
image="qgis/qgis:${QGIS_TAG:-ltr}"

git ls-files -z --cached --others --exclude-standard \
    | tar --null --files-from=- --ignore-failed-read -cf - \
    | docker run --rm -i \
        -e QGIS_PLUGIN_IN_CI=1 \
        -v spatial-orbatter-pip-cache:/root/.cache/pip \
        "$image" sh -c '
            mkdir /app && cd /app && tar -xf - \
            && (pip3 install --break-system-packages --ignore-installed -qr requirements-dev.txt \
                || pip3 install -qr requirements-dev.txt \
                || pip3 install -qU pytest pytest-qt pytest-qgis) \
            && xvfb-run -s "+extension GLX -screen 0 1024x768x24" python3 -m pytest -v "$@"
        ' sh "$@"
