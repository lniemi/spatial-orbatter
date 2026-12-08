#!/usr/bin/env bash
# One-time setup for the development QGIS: writes .env (your uid, the ports and a
# random remote-control token) and seeds the QGIS profile that compose mounts.
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -f .env ]; then
    token=$(python3 -c 'import secrets; print(secrets.token_hex(16))')
    printf 'HOST_UID=%s\nHOST_GID=%s\nRC_PORT=8765\nNOVNC_PORT=6080\nRC_TOKEN=%s\n' \
        "$(id -u)" "$(id -g)" "$token" > .env
    chmod 600 .env
fi

# Created here, as you, so Docker does not create them as root for the mounts.
profile=home/.local/share/QGIS/QGIS3/profiles/default
mkdir -p "$profile/python/plugins/spatial_orbatter" "$profile/QGIS" home/.config/openbox shots
[ -f "$profile/QGIS/QGIS3.ini" ] || cp QGIS3.ini "$profile/QGIS/QGIS3.ini"
cp openbox-rc.xml home/.config/openbox/rc.xml
