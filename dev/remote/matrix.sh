#!/usr/bin/env bash
# The plugin against several QGIS releases, each in its own qgis/qgis container: every
# module imported (import_probe.py), the pytest suite as test.sh runs it, then smoke.py against a QGIS on a virtual display with the
# editor loaded. Needs only Docker; the machine's own QGIS is not used.
#
#   dev/remote/matrix.sh                 # every supported release (3.40 and later)
#   dev/remote/matrix.sh 3.34 4.2        # only these
#   STEPS=smoke dev/remote/matrix.sh     # only the smoke run (or imports, tests)
#   RECORD=1 STEPS=smoke dev/remote/matrix.sh 3.44   # smoke run with the workflow recorder on
#
# Logs go to home/matrix/<release>-<step>.log. The exit status is the number of failed
# steps. The working tree's plugin folder is mounted read-only.
set -uo pipefail
cd "$(dirname "$0")"
here=$PWD

# Release -> image tag. The supported releases run by default; the older ones are here to
# show where the floor is and why (3.22 and 3.28 do not load the plugin or do not start,
# 3.34 lacks QGIS APIs the editor uses). 3.44 is the Ubuntu 24.04 build on purpose: its
# older Python bindings crash on things the newest build lets through.
declare -A tags=(
    [3.22]=3.22.16-focal
    [3.28]=final-3_28_15
    [3.34]=3.34.15-noble
    [3.40]=3.40.15-noble
    [3.44]=3.44.16-noble
    [4.0]=4.0.3-trixie
    [4.2]=4.2.3-trixie
    [4.4]=4.4.0-trixie
)
order=(3.40 3.44 4.0 4.2 4.4)
steps=${STEPS:-imports tests smoke}
[ $# -gt 0 ] && order=("$@")

logs=home/matrix
mkdir -p "$logs"
token=$(python3 -c 'import secrets; print(secrets.token_hex(16))')
port=8780
failed=0
declare -A outcome

# The images lack QtQml, which the symbol engine needs.
qtqml='python3 -c "import PyQt5.QtQml" 2>/dev/null || python3 -c "import PyQt6.QtQml" 2>/dev/null \
    || (apt-get update -qq && (python3 -c "import PyQt6" 2>/dev/null \
        && apt-get install -y -qq --no-install-recommends python3-pyqt6.qtqml \
        || apt-get install -y -qq --no-install-recommends python3-pyqt5.qtquick)) >/dev/null 2>&1'

imports() {
    docker run --rm -v "$here/../../plugin:/plugins/spatial_orbatter:ro" -v "$here:/remote:ro" \
        -e QT_QPA_PLATFORM=offscreen -e PYTHONDONTWRITEBYTECODE=1 "$1" \
        sh -c "$qtqml; python3 /remote/import_probe.py"
}

smoke() {
    local release=$1 image=$2 name="spatial-orbatter-matrix-$1" share
    # smoke.py saves and reopens a file: QGIS in the container must see it under the
    # same path as smoke.py on the host.
    share=$(mktemp -d)
    port=$((port + 1))
    docker rm -f "$name" >/dev/null 2>&1
    docker run -d --init --name "$name" --network host \
        -v "$here/../../plugin:/plugin:ro" -v "$here:/remote:ro" -v "$share:$share" \
        -e HOME=/tmp/home -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONFAULTHANDLER=1 \
        -e SPATIAL_ORBATTER_FAULT_LOG=/tmp/fault.log -e QTWEBENGINE_DISABLE_SANDBOX=1 \
        -e SPATIAL_ORBATTER_RC_PORT="$port" -e SPATIAL_ORBATTER_RC_TOKEN="$token" -e SPATIAL_ORBATTER_RC_DEV=1 \
        "$image" sh -c '
            profile=/tmp/home/profiles/default
            mkdir -p $profile/python/plugins $profile/QGIS
            ln -s /plugin $profile/python/plugins/spatial_orbatter
            cp /remote/QGIS3.ini $profile/QGIS/QGIS3.ini
            cp /remote/QGIS3.ini $profile/QGIS/QGIS4.ini
            '"$qtqml"'
            # A virtual display, not the offscreen Qt platform: QGIS 3.22 refuses to
            # start without DISPLAY.
            xvfb-run -s "-screen 0 1920x1080x24 -dpi 96 -nolisten tcp" \
                qgis --nologo --noversioncheck --profiles-path /tmp/home --code /remote/local_startup.py
        ' >/dev/null || return 1
    local status=0
    (
        export RC_PORT=$port RC_TOKEN=$token TMPDIR=$share
        # Until the API answers, or QGIS has gone: a crash at start ends the container.
        deadline=$((SECONDS + 180))
        until python3 rc.py wait 3 >/dev/null 2>&1; do
            [ "$(docker inspect -f '{{.State.Running}}' "$name" 2>/dev/null)" = true ] || exit 1
            [ $SECONDS -lt $deadline ] || exit 1
        done
        # RECORD=1: with the workflow recorder on, which listens to the whole application.
        if [ -n "${RECORD:-}" ]; then
            python3 rc.py call dev.action '{"text": "Record Workflow"}' >/dev/null && sleep 1
        fi
        python3 smoke.py
    ) || status=1
    docker logs "$name" 2>&1 | tail -n 200 | sed 's/^/qgis: /'
    # The Python stack of a crash and every uncaught exception (local_startup.py).
    docker cp "$name:/tmp/fault.log" - 2>/dev/null | tar -xO 2>/dev/null | sed 's/^/fault: /'
    docker rm -f "$name" >/dev/null 2>&1
    rm -rf "$share" 2>/dev/null
    return $status
}

for release in "${order[@]}"; do
    tag=${tags[$release]:-}
    if [ -z "$tag" ]; then
        echo "unknown release $release (known: ${!tags[*]})" >&2
        exit 64
    fi
    for step in $steps; do
        log="$logs/$release-$step.log"
        printf '%-5s %-6s ' "$release" "$step"
        case $step in
            imports) imports "qgis/qgis:$tag" >"$log" 2>&1 ;;
            tests) QGIS_TAG=$tag ./test.sh -q >"$log" 2>&1 ;;
            smoke) smoke "$release" "qgis/qgis:$tag" >"$log" 2>&1 ;;
            *) echo "unknown step $step" >&2; exit 64 ;;
        esac
        if [ $? -eq 0 ]; then
            outcome[$release-$step]=pass
            echo pass
        else
            outcome[$release-$step]=FAIL
            failed=$((failed + 1))
            echo "FAIL  ($here/$log)"
        fi
    done
done

echo
printf '%-8s' QGIS; for step in $steps; do printf '%-8s' "$step"; done; echo
for release in "${order[@]}"; do
    printf '%-8s' "$release"
    for step in $steps; do printf '%-8s' "${outcome[$release-$step]}"; done
    echo
done
exit "$failed"
