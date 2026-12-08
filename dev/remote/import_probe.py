# ruff: noqa: INP001 -- not a module: matrix.sh runs this file inside a qgis/qgis container.
"""Imports every module of the plugin under this QGIS's Python and lists the ones that
fail, which is the quickest answer to "does the plugin load on this release at all"."""

import importlib
import pkgutil
import sys

from qgis.core import Qgis, QgsApplication

app = QgsApplication([], True)
app.initQgis()
print(f"QGIS {Qgis.QGIS_VERSION}, Python {sys.version.split()[0]}")

sys.path.insert(0, "/plugins")
failed = {}
try:
    package = importlib.import_module("spatial_orbatter")
except Exception as error:
    failed["spatial_orbatter"] = f"{type(error).__name__}: {error}"
else:
    for module in pkgutil.walk_packages(package.__path__, "spatial_orbatter."):
        # Not the plugin: its tests, the submodule, and the build scripts (which run on import).
        if any(part in module.name for part in (".tests", "qgis_plugin_tools", ".build")):
            continue
        try:
            importlib.import_module(module.name)
        except Exception as error:
            failed[module.name] = f"{type(error).__name__}: {error}"

# What stops many modules is said once, with how many it stops.
reasons = {}
for reason in failed.values():
    reasons[reason] = reasons.get(reason, 0) + 1
for reason, count in sorted(reasons.items(), key=lambda item: -item[1]):
    print(f"{count:3d} module(s): {reason[:200]}")
print(f"{len(failed)} module(s) failed to import")
sys.exit(1 if failed else 0)
