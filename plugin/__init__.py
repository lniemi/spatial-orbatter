import contextlib
import os
import sys

# Adjust sys.path before any imports
plugin_dir = os.path.dirname(__file__)
libs_dir = os.path.join(plugin_dir, "libs")

if libs_dir not in sys.path:
    sys.path.insert(0, libs_dir)

# Create 'plugin' module alias pointing to this package
# This allows internal imports like 'from plugin.core import ...' to work
# regardless of the installed folder name. QGIS loads the plugin from its install
# folder ('spatial_orbatter'), so __name__ is that folder name, not 'plugin'.
current_module_name = __name__  # 'spatial_orbatter' or 'plugin'
if current_module_name != "plugin" and "plugin" not in sys.modules:
    # Import this module as 'plugin' so internal imports work
    sys.modules["plugin"] = sys.modules[current_module_name]

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from qgis.gui import QgisInterface

# Optional remote-debugging hooks. qgis_plugin_tools is a dev-only git submodule that is
# NOT bundled in distributed zips, so import it lazily — only when a debugger is actually
# requested — and skip silently when it is absent. Importing it unconditionally made a
# normal "Install from ZIP" fail to load (ModuleNotFoundError: plugin.qgis_plugin_tools).
debugger = os.environ.get("QGIS_PLUGIN_USE_DEBUGGER", "").lower()
if debugger in {"debugpy", "ptvsd", "pydevd"}:
    with contextlib.suppress(Exception):
        from plugin.qgis_plugin_tools.infrastructure import debugging

        getattr(debugging, "setup_" + debugger)()


def classFactory(iface: "QgisInterface"):
    from plugin.plugin import Plugin

    return Plugin()
