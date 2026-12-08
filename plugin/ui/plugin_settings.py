"""Plugin Settings: the remote-control API and where the drawn symbols are kept."""

from qgis.PyQt.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from plugin.core.settings import SpatialOrbatterSettings
from plugin.core.symbol_generator_core import get_symbol_generator_core
from plugin.remote import api as remote_api

#: The integration guide: endpoints, methods, events and examples.
_REMOTE_CONTROL_GUIDE = "https://lniemi.github.io/spatial-orbatter/remote-control/"


class PluginSettingsDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("SpatialOrbatterPluginSettings")
        self.setWindowTitle("Spatial Orbatter settings")
        self._loading = True
        layout = QVBoxLayout(self)
        layout.addWidget(self._remote_group())
        layout.addWidget(self._cache_group())
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        settings = SpatialOrbatterSettings
        self.remote_check.setChecked(bool(settings.get_setting(settings.REMOTE_CONTROL_ENABLED)))
        self.remote_port_spin.setValue(int(settings.get_setting(settings.REMOTE_CONTROL_PORT)))
        self._loading = False
        self._update_remote_state()

    def _remote_group(self) -> QGroupBox:
        group = QGroupBox("Remote control")
        grid = QGridLayout(group)
        self.remote_check = QCheckBox("Let other programs control Spatial Orbatter")
        self.remote_check.setToolTip(
            "Starts a local API on this computer (127.0.0.1 only). Programs that know the "
            "token can read and edit the open scenario and follow its changes."
        )
        self.remote_check.toggled.connect(self._on_remote_toggled)
        grid.addWidget(self.remote_check, 0, 0, 1, 3)

        grid.addWidget(QLabel("Port"), 1, 0)
        self.remote_port_spin = QSpinBox()
        self.remote_port_spin.setRange(1024, 65535)
        self.remote_port_spin.setKeyboardTracking(False)
        self.remote_port_spin.valueChanged.connect(self._on_remote_port_changed)
        grid.addWidget(self.remote_port_spin, 1, 1)

        grid.addWidget(QLabel("Token"), 2, 0)
        self.remote_token_edit = QLineEdit()
        self.remote_token_edit.setReadOnly(True)
        self.remote_token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        grid.addWidget(self.remote_token_edit, 2, 1)
        buttons = QHBoxLayout()
        self.remote_copy_button = QPushButton("Copy")
        self.remote_copy_button.clicked.connect(self._on_copy_token)
        self.remote_new_button = QPushButton("New token")
        self.remote_new_button.setToolTip("Programs that use the old token lose access.")
        self.remote_new_button.clicked.connect(self._on_new_token)
        buttons.addWidget(self.remote_copy_button)
        buttons.addWidget(self.remote_new_button)
        grid.addLayout(buttons, 2, 2)

        self.remote_status_label = QLabel("")
        self.remote_status_label.setWordWrap(True)
        grid.addWidget(self.remote_status_label, 3, 0, 1, 3)
        guide = QLabel(f'<a href="{_REMOTE_CONTROL_GUIDE}">How programs connect</a>')
        guide.setOpenExternalLinks(True)
        grid.addWidget(guide, 4, 0, 1, 3)
        return group

    def _cache_group(self) -> QGroupBox:
        """Drawn symbols are kept as SVG files so each is drawn once; this says where."""
        group = QGroupBox("Symbol cache")
        box = QVBoxLayout(group)
        label = QLabel("")
        label.setWordWrap(True)
        manager = get_symbol_generator_core().cache_manager
        stats = manager.get_statistics()
        label.setText(
            f"{stats.get('file_count', 0)} symbols, {stats.get('total_size_mb', 0):.1f} MB\n{manager.cache_dir}"
        )
        box.addWidget(label)
        return group

    def _update_remote_state(self) -> None:
        """Show whether the API runs. When the environment starts it (the development
        container does), the settings here do not apply, so they are read-only."""
        state = remote_api.remote_control_state()
        environment = state["environment"]
        for widget in (self.remote_check, self.remote_port_spin):
            widget.setEnabled(not environment)
        enabled = self.remote_check.isChecked() and not environment
        self.remote_token_edit.setText(remote_api.remote_control_token() if enabled else "")
        self.remote_copy_button.setEnabled(enabled)
        self.remote_new_button.setEnabled(enabled)
        if environment:
            text = "Set by the environment (SPATIAL_ORBATTER_RC_TOKEN), which also holds the token. " + (
                f"Listening on 127.0.0.1:{state['port']}." if state["running"] else f"Not listening: {state['error']}"
            )
        elif state["running"]:
            text = f"Listening on 127.0.0.1:{state['port']}."
        elif state["error"]:
            text = f"Could not start: {state['error']}"
        else:
            text = "Off."
        self.remote_status_label.setText(text)

    def _on_remote_toggled(self, checked: bool = False) -> None:
        if self._loading:
            return
        SpatialOrbatterSettings.set_setting(SpatialOrbatterSettings.REMOTE_CONTROL_ENABLED, bool(checked))
        remote_api.restart_remote_control()
        self._update_remote_state()

    def _on_remote_port_changed(self, value: int = 0) -> None:
        if self._loading:
            return
        SpatialOrbatterSettings.set_setting(SpatialOrbatterSettings.REMOTE_CONTROL_PORT, int(value))
        if self.remote_check.isChecked():
            remote_api.restart_remote_control()
        self._update_remote_state()

    def _on_copy_token(self, checked: bool = False) -> None:
        QApplication.clipboard().setText(remote_api.remote_control_token())

    def _on_new_token(self, checked: bool = False) -> None:
        remote_api.new_remote_control_token()
        remote_api.restart_remote_control()
        self._update_remote_state()
