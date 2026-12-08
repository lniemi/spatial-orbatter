@echo off
rem Runs once, at the end of the unattended Windows installation (dockur/windows copies
rem this folder to C:\OEM). The work is in setup.ps1; its output is kept for a look later.
powershell -NoProfile -ExecutionPolicy Bypass -File C:\OEM\setup.ps1 > C:\OEM\setup.log 2>&1
