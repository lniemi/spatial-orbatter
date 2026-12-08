# ruff: noqa: INP001 -- not a module: run-local.sh hands this file to `qgis --code`.
import faulthandler
import os
import sys
import traceback

from qgis.utils import iface

# With no window manager the main window opens at whatever size the profile last saved,
# often too small for the map to have an extent.
iface.mainWindow().setGeometry(0, 0, 1920, 1080)

# QGIS's own crash handler says only which signal killed it. With this set, the Python
# stack that led into the crash is written there first, and so is every uncaught
# exception, which QGIS otherwise shows in a dialog nobody sees here.
if os.environ.get("SPATIAL_ORBATTER_FAULT_LOG"):
    _fault_log = open(os.environ["SPATIAL_ORBATTER_FAULT_LOG"], "w")
    faulthandler.enable(_fault_log)
    _shown = sys.excepthook

    def _logged(kind, value, trace):
        traceback.print_exception(kind, value, trace, file=_fault_log)
        _fault_log.flush()
        _shown(kind, value, trace)

    sys.excepthook = _logged
