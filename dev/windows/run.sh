#!/usr/bin/env bash
# The plugin on Windows: copies the working tree into the Windows machine (compose.yaml)
# and runs the pytest suite and the editor's smoke run there against each installed QGIS.
#
#   dev/windows/run.sh                # every QGIS in the machine
#   dev/windows/run.sh 3.44           # only the releases that start with this
#   STEPS=tests dev/windows/run.sh    # only one step (tests or smoke)
#   dev/windows/run.sh --ssh          # a PowerShell prompt in the machine
#
# The exit status is the number of failed steps.
set -euo pipefail
cd "$(dirname "$0")"
here=$PWD
ssh=(ssh -i "$here/ssh/id_ed25519" -p 2222 -o StrictHostKeyChecking=accept-new
    -o UserKnownHostsFile="$here/ssh/known_hosts" -o LogLevel=ERROR Docker@127.0.0.1)

if [ "${1:-}" = --ssh ]; then exec "${ssh[@]}"; fi

cd "$(git rev-parse --show-toplevel)"
# Tracked files and new ones not yet added, and the submodule's files with them, as one
# archive: a tar stream piped through PowerShell never ends on the other side.
archive=$(mktemp --suffix=.tar)
trap 'rm -f "$archive"' EXIT
{
    git ls-files -z --cached --others --exclude-standard
    git submodule --quiet foreach 'git ls-files -z | sed -z "s|^|$sm_path/|"'
} | tar --no-recursion --null --ignore-failed-read -cf "$archive" --files-from=-
"${ssh[@]}" 'Get-Process tar -ErrorAction SilentlyContinue | Stop-Process -Force; Remove-Item C:\so\repo -Recurse -Force -ErrorAction SilentlyContinue; New-Item -ItemType Directory -Force C:\so\repo | Out-Null'
scp -q -i "$here/ssh/id_ed25519" -P 2222 -o UserKnownHostsFile="$here/ssh/known_hosts" -o LogLevel=ERROR \
    "$archive" Docker@127.0.0.1:C:/so/repo.tar
"${ssh[@]}" 'tar -xf C:\so\repo.tar -C C:\so\repo; Remove-Item C:\so\repo.tar'
only=${1:+ -Only $1}
"${ssh[@]}" "powershell -NoProfile -ExecutionPolicy Bypass -File C:\\so\\repo\\dev\\windows\\run.ps1 -Steps '${STEPS:-tests smoke}'$only"
