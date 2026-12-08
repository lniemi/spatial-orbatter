#!/usr/bin/env bash
# One-time setup for the Windows virtual machine: an SSH key of its own, which the
# installation puts into Windows so that run.sh can log in without a password.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p storage ssh
[ -f ssh/id_ed25519 ] || ssh-keygen -q -t ed25519 -N '' -C spatial-orbatter-windows -f ssh/id_ed25519
cp ssh/id_ed25519.pub oem/authorized_keys
echo "Ready. Start the installation with: docker compose up -d   (watch it at http://127.0.0.1:8006)"
