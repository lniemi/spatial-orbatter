# plugin/plugin.py
import contextlib
from typing import Callable

from qgis.core import Qgis
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction, QWidget
from qgis.utils import iface

from plugin.extensions import registry as extensions
from plugin.utils.activity_recorder import get_activity_recorder
from plugin.utils.debug_logger import (
    DebugLogViewer,
    log_info,
    trace_call,
    trace_return,
)


class Plugin:
    """The plugin as QGIS loads it: the menu, the toolbar icon and the scenario editor."""

    def __init__(self) -> None:
        trace_call("Plugin.__init__")
        log_info("=== Plugin initialized ===")
        self.actions: list[QAction] = []
        self._extension_actions: list[QAction] = []
        self.menu = "spatial-orbatter"
        self.toolbar = None
        self.debug_viewer = None
        self.record_action = None
        self.remote_control = None
        self.scenario_editor = None
        trace_return("Plugin.__init__")

    def add_action(
        self,
        icon_path: str,
        text: str,
        callback: Callable,
        *,
        enabled_flag: bool = True,
        add_to_menu: bool = True,
        add_to_toolbar: bool = True,
        status_tip: str | None = None,
        whats_this: str | None = None,
        parent: QWidget | None = None,
    ) -> QAction:
        trace_call("add_action", text=text)

        icon = QIcon(icon_path)
        action = QAction(icon, text, parent)
        action.triggered.connect(callback)
        action.setEnabled(enabled_flag)

        if status_tip is not None:
            action.setStatusTip(status_tip)

        if whats_this is not None:
            action.setWhatsThis(whats_this)

        if add_to_toolbar:
            # Create toolbar if it doesn't exist
            if self.toolbar is None:
                self.toolbar = iface.addToolBar("spatial-orbatter")
            self.toolbar.addAction(action)

        if add_to_menu:
            iface.addPluginToMenu(self.menu, action)

        self.actions.append(action)

        log_info(f"Added action: {text}")
        trace_return("add_action", action)
        return action

    def initGui(self) -> None:
        trace_call("initGui")
        log_info("Initializing GUI")

        # Main action
        import os

        plugin_dir = os.path.dirname(__file__)
        logo_path = os.path.join(plugin_dir, "resources", "icons", "logo.svg")
        self.add_action(
            "",
            text="Plugin Settings…",
            callback=self.show_settings,
            parent=iface.mainWindow(),
            status_tip="Remote control and the symbol cache",
            add_to_toolbar=False,
        )
        # Add menu separator before the diagnostics entry
        separator_action = QAction(iface.mainWindow())
        separator_action.setSeparator(True)
        iface.addPluginToMenu(self.menu, separator_action)

        # Debug log viewer (filterable log window, better isolation than the QGIS log panel)
        self.add_action(
            "",
            text="Debug Log Viewer",
            callback=self._show_debug_viewer,
            parent=iface.mainWindow(),
            status_tip="Open the spatial-orbatter debug log viewer",
            add_to_toolbar=False,
        )

        # Workflow recorder toggle (same recorder the viewer drives)
        recorder = get_activity_recorder()
        self.record_action = self.add_action(
            "",
            text="Record Workflow",
            callback=self._toggle_workflow_recording,
            parent=iface.mainWindow(),
            status_tip=(
                "Record what you do in QGIS to a workflow log for automation "
                f"({recorder.NOTE_SHORTCUT} adds a note while recording)"
            ),
            add_to_toolbar=False,
        )
        self.record_action.setCheckable(True)
        recorder.stateChanged.connect(self._sync_record_action)

        from plugin.editor.editor import ScenarioEditor

        self.scenario_editor = ScenarioEditor(iface)
        self.add_action(
            logo_path,
            text="ORBAT Mapper Editor",
            callback=self.scenario_editor.show,
            parent=iface.mainWindow(),
            status_tip="Open the ORBAT, details and timeline panels for editing an ORBAT Mapper scenario",
        )
        self.add_action(
            "",
            text="Open ORBAT Mapper Scenario…",
            callback=self.scenario_editor.open_file_dialog,
            parent=iface.mainWindow(),
            add_to_toolbar=False,
        )

        from plugin.remote.api import start_remote_control

        self.remote_control = start_remote_control(self.scenario_editor)

        extensions.menuChanged.connect(self._show_extension_entries)
        self._show_extension_entries()
        self._warn_of_older_copy()

        trace_return("initGui")

    def show_settings(self) -> None:
        from plugin.ui.plugin_settings import PluginSettingsDialog

        PluginSettingsDialog(iface.mainWindow()).exec()

    def _show_debug_viewer(self):
        """Show debug log viewer"""
        if self.debug_viewer is None:
            self.debug_viewer = DebugLogViewer(iface.mainWindow())
            self.debug_viewer.setWindowTitle("Spatial-Orbatter Debug Logs")
            self.debug_viewer.setWindowFlags(Qt.WindowType.Window)
            self.debug_viewer.resize(900, 600)
        self.debug_viewer.show()
        self.debug_viewer.raise_()

    def _toggle_workflow_recording(self, checked: bool):
        """Start/stop the workflow recorder from the plugin menu"""
        recorder = get_activity_recorder()
        if checked and not recorder.recording:
            recorder.start()
        elif not checked and recorder.recording:
            folder = recorder.stop()
            iface.messageBar().pushMessage(
                "spatial-orbatter", f"Workflow recording saved to {folder}", level=Qgis.Info, duration=8
            )

    def _sync_record_action(self, recording: bool):
        """Keep the menu checkbox in step with the recorder (it can also be driven from the viewer)"""
        if self.record_action is not None:
            self.record_action.blockSignals(True)
            self.record_action.setChecked(recording)
            self.record_action.blockSignals(False)

    def _warn_of_older_copy(self) -> None:
        """Up to 0.4.1 the plugin's folder was "spatial-orbatter"; QGIS takes the renamed
        one for another plugin and would run both, each with its own editor."""
        import qgis.utils

        if "spatial-orbatter" in qgis.utils.available_plugins:
            iface.messageBar().pushMessage(
                "spatial-orbatter",
                "An older copy of Spatial Orbatter is installed beside this one. Uninstall the one "
                "numbered 0.4.1 or lower in Plugins › Manage and Install Plugins, then restart QGIS.",
                level=Qgis.Warning,
                duration=0,
            )

    @property
    def extensions(self):
        """What an add-on plugin registers on (plugin/extensions.py)."""
        return extensions

    def _show_extension_entries(self) -> None:
        """The add-ons' menu entries in the plugin's menu, below its own."""
        for action in self._extension_actions:
            iface.removePluginMenu(self.menu, action)
            action.deleteLater()
        self._extension_actions = []
        for entry in extensions.menu_entries():
            action = QAction(entry.text, iface.mainWindow())
            action.setObjectName(entry.object_name)
            action.setStatusTip(entry.status_tip)
            action.triggered.connect(lambda _checked=False, run=entry.callback: run())
            iface.addPluginToMenu(self.menu, action)
            self._extension_actions.append(action)

    def unload(self) -> None:
        trace_call("unload")
        with contextlib.suppress(TypeError, RuntimeError):
            extensions.menuChanged.disconnect(self._show_extension_entries)
        for action in self._extension_actions:
            iface.removePluginMenu(self.menu, action)
        self._extension_actions = []
        log_info("Plugin unload called")

        from plugin.remote.api import stop_remote_control

        # The Settings tab may have restarted the server since initGui, so stop the
        # current one rather than the one started then.
        stop_remote_control()
        self.remote_control = None
        if self.scenario_editor is not None:
            self.scenario_editor.unload()
            self.scenario_editor = None
        # Remove actions
        for action in self.actions:
            iface.removePluginMenu(self.menu, action)
            iface.removeToolBarIcon(action)
            # They are children of the main window, which outlives the plugin: left
            # alive, each reload adds another set still wired to the unloaded instance.
            action.deleteLater()
        self.actions = []

        # Remove toolbar
        if self.toolbar:
            self.toolbar.deleteLater()
            self.toolbar = None

        # Stop any workflow recording so the session folder gets its transcript
        try:
            recorder = get_activity_recorder()
            recorder.stateChanged.disconnect(self._sync_record_action)
            if recorder.recording:
                recorder.stop()
        except Exception:
            pass

        # Close debug viewer if open
        if self.debug_viewer:
            self.debug_viewer.close()
            self.debug_viewer = None

        trace_return("unload")
