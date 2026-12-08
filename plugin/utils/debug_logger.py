# plugin/debug_logger.py
"""Centralized logging system for spatial-orbatter plugin with enhanced features"""

import inspect
import traceback
import uuid
import weakref
from datetime import datetime
from typing import Any, Dict, List, Optional

from qgis.core import Qgis, QgsMessageLog
from qgis.PyQt.QtCore import QObject, pyqtSignal


class LogMessage:
    """Container for a log message"""

    def __init__(self, timestamp: str, level: str, context: str, message: str, details: Dict[str, Any] = None):
        self.timestamp = timestamp
        self.level = level
        self.context = context
        self.message = message
        self.details = details or {}


class DebugLoggerSignals(QObject):
    """Signals for the debug logger"""

    messageLogged = pyqtSignal(LogMessage)


class DebugLogger:
    """Enhanced centralized logger for the spatial-orbatter plugin"""

    PLUGIN_NAME = "spatial-orbatter"
    _instance = None
    _initialized = False

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        if not DebugLogger._initialized:
            self.signals = DebugLoggerSignals()
            self.message_history: List[LogMessage] = []
            self.max_history = 1000
            self.viewers = weakref.WeakSet()
            self.session_logs: Dict[str, List[LogMessage]] = {}
            self.active_sessions: Dict[str, datetime] = {}
            DebugLogger._initialized = True

    def log(self, message: str, level: str = "INFO", category: str = None, **kwargs):
        """Central logging function with enhanced features"""
        # Get caller information
        frame = inspect.currentframe().f_back
        caller_name = frame.f_code.co_name
        filename = frame.f_code.co_filename.split("\\")[-1].split("/")[-1]
        line_no = frame.f_lineno

        # Format message with context
        timestamp = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        context = f"{filename}:{caller_name}:{line_no}"

        # Create structured message
        if kwargs:
            details_str = " | " + " | ".join(f"{k}={v}" for k, v in kwargs.items())
        else:
            details_str = ""

        formatted_message = f"[{timestamp}] [{level}] [{context}] {message}{details_str}"

        # Convert level to QGIS level
        qgis_level = getattr(Qgis, level.title(), Qgis.Info)

        # Log to QGIS
        QgsMessageLog.logMessage(formatted_message, DebugLogger.PLUGIN_NAME, qgis_level)

        # Store in history
        log_msg = LogMessage(timestamp, level, context, message, kwargs)
        self.message_history.append(log_msg)
        if len(self.message_history) > self.max_history:
            self.message_history.pop(0)

        # Emit signal for any listeners (like debug windows)
        self.signals.messageLogged.emit(log_msg)

        # Add to active sessions
        for session_id in list(self.active_sessions.keys()):
            if session_id in self.session_logs:
                self.session_logs[session_id].append(log_msg)

        # Also print to console for immediate visibility
        print(f"{DebugLogger.PLUGIN_NAME}: {formatted_message}")

    def info(self, message: str, **kwargs):
        """Log info message"""
        self.log(message, "INFO", **kwargs)

    def warning(self, message: str, **kwargs):
        """Log warning message"""
        self.log(message, "WARNING", **kwargs)

    def error(self, message: str, **kwargs):
        """Log error message with traceback"""
        # Add traceback to kwargs if exception occurred
        tb = traceback.format_exc()
        if tb and "NoneType" not in tb:
            kwargs["traceback"] = tb
        self.log(message, "CRITICAL", **kwargs)

    def debug(self, message: str, **kwargs):
        """Log debug message"""
        self.log(message, "INFO", **kwargs)

    def trace_call(self, func_name: str, **kwargs):
        """Log function entry with parameters"""
        params = ", ".join(f"{k}={v}" for k, v in kwargs.items())
        self.debug(f"→ {func_name}({params})")

    def trace_return(self, func_name: str, result=None, **kwargs):
        """Log function exit with result and additional context"""
        parts = [f"← {func_name}"]

        # Add result if provided
        if result is not None:
            parts.append(f"returned: {result}")

        # Add any additional keyword arguments
        if kwargs:
            parts.append(" | ".join(f"{k}={v}" for k, v in kwargs.items()))

        self.debug(" | ".join(parts))

    def get_history(self, level_filter: str = None, context_filter: str = None) -> List[LogMessage]:
        """Get filtered message history"""
        history = self.message_history
        if level_filter:
            history = [m for m in history if m.level == level_filter]
        if context_filter:
            history = [m for m in history if context_filter in m.context]
        return history

    def clear_history(self):
        """Clear message history"""
        self.message_history.clear()

    def format_history(self, messages: List[LogMessage] = None) -> str:
        """Format message history as text"""
        if messages is None:
            messages = self.message_history

        lines = []
        for msg in messages:
            line = f"[{msg.timestamp}] [{msg.level}] [{msg.context}] {msg.message}"
            lines.append(line)
            if msg.details:
                for key, value in msg.details.items():
                    if key == "traceback":
                        lines.append(f"  Traceback:\n{value}")
                    else:
                        lines.append(f"  {key}: {value}")
            lines.append("")
        return "\n".join(lines)

    def start_session(self, session_name: Optional[str] = None) -> str:
        """
        Start a new logging session to capture logs for a specific operation.

        Args:
            session_name: Optional name for the session

        Returns:
            Session ID that can be used to retrieve logs
        """
        session_id = session_name or str(uuid.uuid4())
        self.active_sessions[session_id] = datetime.now()
        self.session_logs[session_id] = []

        self.debug(f"Started logging session: {session_id}")
        return session_id

    def end_session(self, session_id: str) -> List[LogMessage]:
        """
        End a logging session and return captured logs.

        Args:
            session_id: ID of the session to end

        Returns:
            List of log messages captured during the session
        """
        if session_id in self.active_sessions:
            del self.active_sessions[session_id]
            self.debug(f"Ended logging session: {session_id}")

        return self.session_logs.get(session_id, [])

    def get_session_logs(self, session_id: str) -> List[LogMessage]:
        """
        Get logs for a specific session without ending it.

        Args:
            session_id: ID of the session

        Returns:
            List of log messages for the session
        """
        return self.session_logs.get(session_id, [])

    def format_session_logs(self, session_id: str) -> List[Dict[str, Any]]:
        """
        Format session logs as a list of dictionaries for reporting.

        Args:
            session_id: ID of the session

        Returns:
            List of formatted log entries
        """
        logs = self.get_session_logs(session_id)
        formatted = []

        for log in logs:
            entry = {"timestamp": log.timestamp, "level": log.level, "context": log.context, "message": log.message}
            if log.details:
                entry["details"] = log.details
            formatted.append(entry)

        return formatted

    def clear_session(self, session_id: str):
        """
        Clear logs for a specific session.

        Args:
            session_id: ID of the session to clear
        """
        if session_id in self.session_logs:
            del self.session_logs[session_id]
        if session_id in self.active_sessions:
            del self.active_sessions[session_id]


# Create singleton instance
_logger = DebugLogger()


# Convenience functions that use the singleton
def log_info(message: str, **kwargs):
    _logger.info(message, **kwargs)


def log_warning(message: str, **kwargs):
    _logger.warning(message, **kwargs)


def log_error(message: str, **kwargs):
    _logger.error(message, **kwargs)


def log_debug(message: str, **kwargs):
    _logger.debug(message, **kwargs)


def trace_call(func_name: str, **kwargs):
    _logger.trace_call(func_name, **kwargs)


def trace_return(func_name: str, result=None, **kwargs):
    _logger.trace_return(func_name, result, **kwargs)


def get_logger():
    """Get the singleton logger instance"""
    return _logger


def start_session(session_name: Optional[str] = None) -> str:
    """Start a new logging session"""
    return _logger.start_session(session_name)


def end_session(session_id: str) -> List[LogMessage]:
    """End a logging session and return captured logs"""
    return _logger.end_session(session_id)


def get_session_logs(session_id: str) -> List[LogMessage]:
    """Get logs for a specific session"""
    return _logger.get_session_logs(session_id)


def format_session_logs(session_id: str) -> List[Dict[str, Any]]:
    """Format session logs for reporting"""
    return _logger.format_session_logs(session_id)


# Optional: Debug viewer widget
import html

from qgis.PyQt.QtCore import QUrl
from qgis.PyQt.QtGui import QDesktopServices
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)


class DebugLogViewer(QWidget):
    """Widget to view debug logs in real-time, and drive the workflow recorder."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.logger = get_logger()
        # Set before setup_ui(): it ends with refresh_display(), which reads auto_scroll.
        self.auto_scroll = True
        # Imported here: activity_recorder imports this module, so a top-level import would be circular.
        from plugin.utils.activity_recorder import get_activity_recorder

        self.recorder = get_activity_recorder()
        self.setup_ui()
        self.logger.signals.messageLogged.connect(self.on_message_logged)
        self.recorder.stateChanged.connect(self._sync_recorder_ui)
        self.recorder.eventRecorded.connect(self._on_event_recorded)
        self._sync_recorder_ui(self.recorder.recording)

    def setup_ui(self):
        layout = QVBoxLayout(self)

        # Controls
        controls = QHBoxLayout()

        # Level filter
        self.level_filter = QComboBox()
        self.level_filter.addItems(["All", "INFO", "WARNING", "CRITICAL"])
        self.level_filter.currentTextChanged.connect(self.refresh_display)
        controls.addWidget(self.level_filter)

        # Auto-scroll checkbox
        self.auto_scroll_check = QCheckBox("Auto-scroll")
        self.auto_scroll_check.setChecked(True)
        self.auto_scroll_check.stateChanged.connect(self.toggle_auto_scroll)
        controls.addWidget(self.auto_scroll_check)

        # Clear button
        clear_btn = QPushButton("Clear")
        clear_btn.clicked.connect(self.clear_display)
        controls.addWidget(clear_btn)

        # Export button
        export_btn = QPushButton("Export")
        export_btn.clicked.connect(self.export_logs)
        controls.addWidget(export_btn)

        controls.addStretch()
        layout.addLayout(controls)

        # Workflow recorder controls
        rec_row = QHBoxLayout()

        self.record_btn = QPushButton()
        self.record_btn.setCheckable(True)
        self.record_btn.setToolTip(
            "Record what you do in QGIS (named widgets, actions, map clicks, form edits, dialogs)\n"
            "to a JSONL log + transcript you can hand to an assistant to automate the workflow."
        )
        self.record_btn.clicked.connect(self._toggle_recording)
        rec_row.addWidget(self.record_btn)

        self.shots_check = QCheckBox("Screenshots")
        self.shots_check.setToolTip("Save an annotated screenshot for every click and dialog")
        self.shots_check.setChecked(self.recorder.screenshots)
        self.shots_check.toggled.connect(self._set_screenshots)
        rec_row.addWidget(self.shots_check)

        self.note_btn = QPushButton("Add note…")
        self.note_btn.setToolTip(
            f"Narrate why you are doing the next steps ({self.recorder.NOTE_SHORTCUT} anywhere in QGIS)"
        )
        self.note_btn.clicked.connect(self.recorder.prompt_note)
        rec_row.addWidget(self.note_btn)

        self.open_folder_btn = QPushButton("Open folder")
        self.open_folder_btn.clicked.connect(self._open_recording_folder)
        rec_row.addWidget(self.open_folder_btn)

        self.record_status = QLabel()
        self.record_status.setStyleSheet("color: #808080")
        rec_row.addWidget(self.record_status, 1)
        layout.addLayout(rec_row)

        # Log display
        self.log_display = QTextEdit()
        self.log_display.setReadOnly(True)
        self.log_display.setStyleSheet("""
            QTextEdit {
                background-color: #1e1e1e;
                color: #d4d4d4;
                font-family: Consolas, Monaco, monospace;
                font-size: 10pt;
            }
        """)
        layout.addWidget(self.log_display)

        # Initial display
        self.refresh_display()

    def on_message_logged(self, message: LogMessage):
        """Handle new log message"""
        level_filter = self.level_filter.currentText()
        if level_filter == "All" or message.level == level_filter:
            self.append_message(message)

    def append_message(self, message: LogMessage):
        """Append a message to the display"""
        # Color coding
        colors = {"INFO": "#4ec9b0", "WARNING": "#dcdcaa", "CRITICAL": "#f44747"}
        color = colors.get(message.level, "#d4d4d4")

        # Format message
        html = f'<span style="color: #808080">[{message.timestamp}]</span> '
        html += f'<span style="color: {color}">[{message.level}]</span> '
        html += f'<span style="color: #569cd6">[{message.context}]</span> '
        html += f'<span style="color: #d4d4d4">{message.message}</span>'

        if message.details:
            for key, value in message.details.items():
                if key == "traceback":
                    html += f'<br><span style="color: #f44747; margin-left: 20px">{value}</span>'
                else:
                    html += f'<br><span style="color: #9cdcfe; margin-left: 20px">{key}: {value}</span>'

        self.log_display.append(html)

        if self.auto_scroll:
            scrollbar = self.log_display.verticalScrollBar()
            scrollbar.setValue(scrollbar.maximum())

    def refresh_display(self):
        """Refresh the entire display"""
        self.log_display.clear()
        level_filter = self.level_filter.currentText()
        messages = self.logger.get_history(level_filter=None if level_filter == "All" else level_filter)
        for message in messages:
            self.append_message(message)

    def clear_display(self):
        """Clear the display and history"""
        self.log_display.clear()
        self.logger.clear_history()

    def toggle_auto_scroll(self, state):
        """Toggle auto-scroll"""
        self.auto_scroll = state == 2  # Qt.Checked

    def export_logs(self):
        """Export logs to file"""
        from qgis.PyQt.QtWidgets import QFileDialog

        filename, _ = QFileDialog.getSaveFileName(self, "Export Logs", "", "Text Files (*.txt);;All Files (*)")
        if filename:
            with open(filename, "w", encoding="utf-8") as f:
                f.write(self.logger.format_history())

    # ---- workflow recorder ---------------------------------------------------
    def _toggle_recording(self, checked: bool):
        if checked:
            self.recorder.start(screenshots=self.shots_check.isChecked())
        else:
            self.recorder.stop()

    def _set_screenshots(self, enabled: bool):
        self.recorder.screenshots = enabled

    def _sync_recorder_ui(self, recording: bool):
        self.record_btn.blockSignals(True)
        self.record_btn.setChecked(recording)
        self.record_btn.blockSignals(False)
        self.record_btn.setText("■ Stop recording" if recording else "● Record workflow")
        self.note_btn.setEnabled(recording)
        self.open_folder_btn.setEnabled(bool(self.recorder.session_dir))
        if recording:
            self.record_status.setText(f"Recording → {self.recorder.session_dir}")
        elif self.recorder.session_dir:
            self.record_status.setText(
                f"Last recording: {self.recorder.session_dir} ({len(self.recorder.events)} events, see transcript.md)"
            )
        else:
            self.record_status.setText("Not recording")

    def _on_event_recorded(self, event: dict):
        from plugin.utils.activity_recorder import format_event

        self.record_status.setText(f"Recording ({event.get('seq', 0)} events) → {self.recorder.session_dir}")
        if event.get("event") == "plugin_log":
            return  # already shown as a normal log line
        line = format_event(event)
        if line:
            self.log_display.append(f'<span style="color: #c586c0">[rec] {html.escape(line)}</span>')
            if self.auto_scroll:
                scrollbar = self.log_display.verticalScrollBar()
                scrollbar.setValue(scrollbar.maximum())

    def _open_recording_folder(self):
        if self.recorder.session_dir:
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.recorder.session_dir))
