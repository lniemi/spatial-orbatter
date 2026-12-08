"""The web app's password dialogs for encrypted scenario files: DecryptScenarioModal, asked
when an encrypted file is opened or imported, and EncryptScenarioModal behind "Download
encrypted scenario...". The work is plugin.scenario.crypto's."""

from __future__ import annotations

import json
import os
import re

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QFont
from qgis.PyQt.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from plugin.editor.style import PanelColors, font
from plugin.editor.symbol_picker import primary_button_style
from plugin.scenario import crypto


class _PasswordDialog(QDialog):
    """The shared layout: a title, a note, a password field with Show password, and
    Cancel beside the action button, which needs a password."""

    def __init__(self, title: str, note: str, action: str, parent: QWidget | None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.colors = PanelColors(self.palette())
        self.setMinimumWidth(440)
        self.layout_ = QVBoxLayout(self)
        self.layout_.setContentsMargins(24, 20, 24, 16)
        self.layout_.setSpacing(12)
        heading = QLabel(title)
        heading.setFont(font(self.font(), 18, QFont.Weight.DemiBold))
        self.layout_.addWidget(heading)
        self.note = QLabel(note)
        self.note.setWordWrap(True)
        self.note.setStyleSheet(f"color: {self.colors.muted_text.name()};")
        self.layout_.addWidget(self.note)
        self.extra = QVBoxLayout()
        self.layout_.addLayout(self.extra)
        label = QLabel("Password")
        label.setFont(font(self.font(), 13, QFont.Weight.Medium))
        self.layout_.addWidget(label)
        self.password = QLineEdit()
        self.password.setObjectName("CryptoPassword")
        self.password.setPlaceholderText("Enter password")
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.layout_.addWidget(self.password)
        show = QCheckBox("Show password")
        show.setObjectName("CryptoShowPassword")
        show.toggled.connect(
            lambda on: self.password.setEchoMode(QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password)
        )
        self.layout_.addWidget(show)
        self.after = QVBoxLayout()
        self.layout_.addLayout(self.after)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.setFlat(True)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        self.action = QPushButton(action)
        self.action.setObjectName("CryptoAction")
        self.action.setStyleSheet(primary_button_style(self.palette()))
        self.action.setDefault(True)
        self.action.setEnabled(False)
        self.action.clicked.connect(self._act)
        buttons.addWidget(self.action)
        self.layout_.addLayout(buttons)
        self.action_text = action
        self.password.textChanged.connect(lambda text: self.action.setEnabled(bool(text)))
        self.password.setFocus()

    def _busy(self, text: str) -> None:
        """The web app's "Decrypting..." while the key is derived, which takes a moment."""
        self.action.setText(text)
        self.action.setEnabled(False)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        QApplication.processEvents()

    def _done(self) -> None:
        QApplication.restoreOverrideCursor()
        self.action.setText(self.action_text)
        self.action.setEnabled(bool(self.password.text()))

    def _act(self) -> None:
        raise NotImplementedError


class DecryptDialog(_PasswordDialog):
    """DecryptScenarioModal: the password for an encrypted file; ``scenario`` holds what it
    opened."""

    def __init__(self, encrypted: dict, parent: QWidget | None = None) -> None:
        super().__init__(
            "Decrypt Scenario", "This scenario is encrypted. Please enter the password to open it.", "Open", parent
        )
        self.setObjectName("SpatialOrbatterDecryptDialog")
        self.encrypted = encrypted
        self.scenario: dict | None = None
        description = (encrypted.get("header") or {}).get("description")
        if description:
            box = QLabel(f"<b>Description:</b> {description}")
            box.setWordWrap(True)
            box.setTextFormat(Qt.TextFormat.RichText)
            box.setStyleSheet(f"background: {self.colors.band.name()}; border-radius: 6px; padding: 10px;")
            self.extra.addWidget(box)
        self.error = QFrame()
        self.error.setObjectName("CryptoError")
        red = self.colors.recording.name()
        self.error.setStyleSheet(
            f"#CryptoError {{ border: 1px solid {red}; border-radius: 6px; }} #CryptoError QLabel {{ color: {red}; }}"
        )
        error_layout = QVBoxLayout(self.error)
        title = QLabel("Error")
        title.setFont(font(self.font(), 13, QFont.Weight.Medium))
        error_layout.addWidget(title)
        error_layout.addWidget(QLabel("Decryption failed. Invalid password or corrupted file."))
        self.error.hide()
        self.after.addWidget(self.error)

    def _act(self) -> None:
        if not self.password.text():
            return
        self.error.hide()
        self._busy("Decrypting...")
        try:
            self.scenario = crypto.decrypt_scenario(self.encrypted, self.password.text())
        except crypto.DecryptionError:
            self.error.show()
            return
        finally:
            self._done()
        self.accept()


class EncryptDialog(_PasswordDialog):
    """EncryptScenarioModal: a password and a description anyone can read, then the
    encrypted file saved where the user says."""

    def __init__(self, scenario: dict, parent: QWidget | None = None) -> None:
        super().__init__(
            "Download encrypted scenario",
            "Enter a password to encrypt the scenario. You will need this password to open the scenario later.",
            "Download Encrypted",
            parent,
        )
        self.setObjectName("SpatialOrbatterEncryptDialog")
        self.scenario = scenario
        self.path = ""
        label = QLabel("Description (optional)")
        label.setFont(font(self.font(), 13, QFont.Weight.Medium))
        self.after.addWidget(label)
        self.description = QLineEdit()
        self.description.setObjectName("CryptoDescription")
        self.description.setPlaceholderText("Description")
        self.after.addWidget(self.description)
        warning = QLabel("Warning: This description is visible without the password.")
        warning.setStyleSheet("color: #ca8a04;")
        self.after.addWidget(warning)

    def _act(self) -> None:
        if not self.password.text():
            return
        # filenamify: the scenario's name made safe for a file name.
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "!", self.scenario.get("name") or "scenario").strip() or "scenario"
        path, _filter = QFileDialog.getSaveFileName(
            self, "Download encrypted scenario", os.path.join(os.path.expanduser("~"), f"{name}.json"), "JSON (*.json)"
        )
        if not path:
            return
        self._busy("Encrypting...")
        try:
            encrypted = crypto.encrypt_scenario(
                self.scenario, self.password.text(), {"description": self.description.text()}
            )
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(encrypted, handle, indent=2, ensure_ascii=False)
        finally:
            self._done()
        self.path = path
        self.accept()


def decrypt_interactively(encrypted: dict, parent: QWidget | None) -> dict | None:
    """The scenario in an encrypted file once its password is given, None if cancelled."""
    dialog = DecryptDialog(encrypted, parent)
    return dialog.scenario if dialog.exec() == QDialog.DialogCode.Accepted else None
