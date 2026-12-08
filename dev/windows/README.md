# Windows test machine

A Windows 11 virtual machine for testing the plugin on Windows from a Linux machine. It
runs under KVM inside a container ([dockur/windows](https://github.com/dockur/windows)),
installs itself unattended, and ends up with an SSH server and two QGIS releases side by
side: the long-term release and the latest. The Linux counterpart is
[`dev/remote/matrix.sh`](../remote/README.md).

It needs Docker, KVM (`/dev/kvm`), about 45 GB of disk, and 8 GB of memory while it runs.

## Build it, once

```bash
cd dev/windows
./setup.sh               # an SSH key for the machine, in ssh/
docker compose up -d     # downloads Windows 11 (8 GB) and installs it: about an hour
```

Watch the installation at <http://127.0.0.1:8006>. When the Windows desktop shows, the
last step is still running: `oem/setup.ps1` turns on the SSH server and downloads and
installs QGIS (1.2 GB). It is done when this prints the QGIS folders:

```bash
./run.sh --ssh           # a PowerShell prompt in the machine
Get-ChildItem 'C:\Program Files' -Filter 'QGIS*'
Get-Content C:\OEM\setup.log -Tail 20     # what the setup did, if something is missing
```

Windows is not activated, which testing does not need. The machine is reachable from this
computer only: the desktop in a browser on port 8006, remote desktop on 3389 (user
`Docker`, password `admin`, the image's defaults), SSH on 2222 with the key in `ssh/`.

## Test on it

```bash
dev/windows/run.sh                # the tests and the smoke run on every QGIS in the machine
dev/windows/run.sh 3.44           # only the releases that start with this
STEPS=tests dev/windows/run.sh    # only one step: tests or smoke
```

`run.sh` copies the working tree (tracked files and new ones) to `C:\so\repo` and runs
`run.ps1` there: for each QGIS under `C:\Program Files`, pytest with that QGIS's Python,
then `dev/remote/smoke.py` against that QGIS started without a window on a profile of its
own. The exit status is the number of failed steps.

To look at the plugin on Windows yourself, open the desktop (port 8006 or remote desktop),
start QGIS with the profile the smoke run made, and the plugin is loaded from the copy:

```
"C:\Program Files\QGIS 4.4.0\bin\qgis.bat" --profiles-path C:\so\home-4.4.0
```

## Stop, start, remove

```bash
docker compose stop      # shuts Windows down; the disk stays in storage/
docker compose start     # boots it again, in about a minute
docker compose down && rm -rf storage    # removes the machine and its 40 GB
```

Another QGIS release: add its installer's file name (from <https://qgis.org/downloads/>)
to the list in `oem/setup.ps1` for the next build, or install it by hand in the running
machine; `run.sh` picks up every `C:\Program Files\QGIS *`.
