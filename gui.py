"""Cross-platform (Windows & Linux) system-tray and chat GUI for DAIS."""

import ctypes
import logging
import os
import queue
import signal
import sys
import threading

from PySide6.QtCore import QEvent, QObject, QTimer, Qt, Signal
from PySide6.QtGui import QAction, QCloseEvent, QColor, QIcon, QPainter, QPixmap, QResizeEvent
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QSystemTrayIcon,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

import agent
import dais_config
import dais_logging

CHAT_EXPAND_MIN_HEIGHT = 320

FONT_SIZE_OPTIONS: list[tuple[str, str]] = [
    ("Small", "small"),
    ("Medium", "medium"),
    ("Large", "large"),
    ("Extra Large", "extra_large"),
]

STATUS_META: dict[str, tuple[str, str]] = {
    "standby": ("#2ecc71", "Standby — say 'Hey Sack'"),
    "listening": ("#3498db", "Listening for command..."),
    "busy": ("#f39c12", "Executing command..."),
    "offline": ("#e74c3c", "Offline — LLM server unreachable"),
    "stopped": ("#95a5a6", "Stopped"),
}


def create_status_icon(status: str) -> QIcon:
    """Generates a circular tray/window status icon for the given agent state."""
    color_hex, _ = STATUS_META.get(status, STATUS_META["stopped"])
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor("#1e272e"))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawEllipse(4, 4, 56, 56)

    painter.setBrush(QColor(color_hex))
    painter.drawEllipse(12, 12, 40, 40)
    painter.end()
    return QIcon(pixmap)


def get_app_icon() -> QIcon:
    """Loads the DAIS application icon from assets, falling back to the standby icon."""
    icon_path = dais_config.get_icon_path(prefer_ico=(sys.platform == "win32"))
    if icon_path is not None:
        return QIcon(str(icon_path))
    return create_status_icon("standby")


class AgentBridge(QObject):
    """Thread-safe Qt signal bridge from background agent/voice threads to the UI."""

    output_received = Signal(str)
    status_changed = Signal(str)
    voice_command_received = Signal(str)
    quit_requested = Signal()


class SettingsDialog(QDialog):
    """Tabbed settings dialog for configuring DAIS from the desktop GUI."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("DAIS Settings")
        self.resize(480, 420)
        self._config = dais_config.load_config()

        layout = QVBoxLayout(self)
        tabs = QTabWidget(self)
        layout.addWidget(tabs)

        # --- LLM Tab ---
        llm_tab = QWidget()
        llm_form = QFormLayout(llm_tab)
        llm_cfg = self._config["llm"]
        self.llm_base_url = QLineEdit(str(llm_cfg["base_url"]))
        self.llm_model = QLineEdit(str(llm_cfg["model"]))
        self.llm_api_key = QLineEdit(str(llm_cfg["api_key"]))
        self.llm_timeout = QDoubleSpinBox()
        self.llm_timeout.setRange(1.0, 300.0)
        self.llm_timeout.setValue(float(llm_cfg["timeout"]))
        self.llm_health_timeout = QDoubleSpinBox()
        self.llm_health_timeout.setRange(0.5, 30.0)
        self.llm_health_timeout.setValue(float(llm_cfg.get("health_check_timeout", 2.0)))
        self.llm_max_steps = QSpinBox()
        self.llm_max_steps.setRange(1, 20)
        self.llm_max_steps.setValue(int(llm_cfg.get("max_tool_steps", 5)))
        llm_form.addRow("Base URL:", self.llm_base_url)
        llm_form.addRow("Model:", self.llm_model)
        llm_form.addRow("API Key:", self.llm_api_key)
        llm_form.addRow("Timeout (s):", self.llm_timeout)
        llm_form.addRow("Health Check Timeout (s):", self.llm_health_timeout)
        llm_form.addRow("Max Tool Steps:", self.llm_max_steps)
        tabs.addTab(llm_tab, "LLM")

        # --- Voice & TTS Tab ---
        voice_tab = QWidget()
        voice_form = QFormLayout(voice_tab)
        tts_cfg = self._config["tts"]
        whisper_cfg = self._config["whisper"]
        voice_cfg = self._config["voice"]
        self.tts_enabled = QCheckBox("Enable TTS talk-back")
        self.tts_enabled.setChecked(bool(tts_cfg["enabled"]))
        self.tts_engine = QComboBox()
        self.tts_engine.addItems(["auto", "piper", "pyttsx3"])
        self.tts_engine.setCurrentText(str(tts_cfg.get("engine", "auto")).lower())
        self.piper_model = QLineEdit(str(tts_cfg.get("piper_model", "")))
        self.piper_model.setPlaceholderText("Path to Piper .onnx voice model")
        self.tts_rate = QSpinBox()
        self.tts_rate.setRange(80, 400)
        self.tts_rate.setValue(int(tts_cfg["rate"]))
        self.tts_volume = QDoubleSpinBox()
        self.tts_volume.setRange(0.0, 1.0)
        self.tts_volume.setSingleStep(0.1)
        self.tts_volume.setValue(float(tts_cfg.get("volume", 1.0)))
        self.tts_voice = QComboBox()
        self.tts_voice.addItem("System Default", "")
        for voice_id, voice_name in agent.list_tts_voices():
            self.tts_voice.addItem(voice_name, voice_id)
        current_voice = str(tts_cfg.get("voice_id", ""))
        if current_voice:
            idx = self.tts_voice.findData(current_voice)
            if idx >= 0:
                self.tts_voice.setCurrentIndex(idx)
        self.whisper_model = QLineEdit(str(whisper_cfg["model"]))
        self.whisper_local = QCheckBox("Use cached Whisper model offline")
        self.whisper_local.setChecked(bool(whisper_cfg["local_files_only"]))
        self.wake_pattern = QLineEdit(str(voice_cfg["wake_pattern"]))
        voice_form.addRow(self.tts_enabled)
        voice_form.addRow("TTS Engine:", self.tts_engine)
        voice_form.addRow("Piper Model (.onnx):", self.piper_model)
        voice_form.addRow("TTS Rate:", self.tts_rate)
        voice_form.addRow("TTS Volume:", self.tts_volume)
        voice_form.addRow("TTS Voice:", self.tts_voice)
        voice_form.addRow("Whisper Model:", self.whisper_model)
        voice_form.addRow(self.whisper_local)
        voice_form.addRow("Wake Regex:", self.wake_pattern)
        tabs.addTab(voice_tab, "Voice & TTS")

        # --- Browser & Web Tab ---
        net_tab = QWidget()
        net_form = QFormLayout(net_tab)
        browser_cfg = self._config["browser"]
        ws_cfg = self._config["web_server"]
        self.edge_exe = QLineEdit(str(browser_cfg["executable"]))
        self.edge_exe.setPlaceholderText("Auto-detect")
        self.edge_user_data = QLineEdit(str(browser_cfg["user_data_dir"]))
        self.edge_user_data.setPlaceholderText("OS default")
        self.edge_port = QSpinBox()
        self.edge_port.setRange(1024, 65535)
        self.edge_port.setValue(int(browser_cfg["debug_port"]))
        self.web_enabled = QCheckBox("Enable LAN Web Server (restart)")
        self.web_enabled.setChecked(bool(ws_cfg["enabled"]))
        self.web_host = QLineEdit(str(ws_cfg.get("host", "0.0.0.0")))
        self.web_host.setPlaceholderText("0.0.0.0")
        self.web_port = QSpinBox()
        self.web_port.setRange(1024, 65535)
        self.web_port.setValue(int(ws_cfg["port"]))
        self.web_token = QLineEdit(str(ws_cfg["auth_token"]))
        self.web_token.setPlaceholderText("Optional auth token")
        self.log_level = QComboBox()
        self.log_level.addItems(list(dais_logging.VALID_LOG_LEVELS))
        self.log_level.setCurrentText(str(self._config["logging"]["level"]).upper())
        self.font_size = QComboBox()
        for label, key in FONT_SIZE_OPTIONS:
            self.font_size.addItem(label, key)
        current_font_size = str(self._config.get("ui", {}).get("font_size", "medium")).lower()
        font_idx = self.font_size.findData(current_font_size)
        if font_idx >= 0:
            self.font_size.setCurrentIndex(font_idx)
        net_form.addRow("Edge Executable:", self.edge_exe)
        net_form.addRow("Edge User Data Dir:", self.edge_user_data)
        net_form.addRow("Edge CDP Port:", self.edge_port)
        net_form.addRow(self.web_enabled)
        net_form.addRow("Web Listen IP (restart):", self.web_host)
        net_form.addRow("Web Server Port (restart):", self.web_port)
        net_form.addRow("Web Auth Token:", self.web_token)
        net_form.addRow("Log Level:", self.log_level)
        net_form.addRow("Font Size:", self.font_size)
        tabs.addTab(net_tab, "Browser & LAN")

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._save_and_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def build_updated_config(self) -> dict:
        """Collects form values merged onto the current config."""
        updates = {
            "llm": {
                "base_url": self.llm_base_url.text().strip(),
                "model": self.llm_model.text().strip(),
                "api_key": self.llm_api_key.text().strip(),
                "timeout": float(self.llm_timeout.value()),
                "health_check_timeout": float(self.llm_health_timeout.value()),
                "max_tool_steps": int(self.llm_max_steps.value()),
            },
            "tts": {
                "enabled": self.tts_enabled.isChecked(),
                "engine": self.tts_engine.currentText(),
                "piper_model": self.piper_model.text().strip(),
                "rate": int(self.tts_rate.value()),
                "volume": float(self.tts_volume.value()),
                "voice_id": str(self.tts_voice.currentData() or ""),
            },
            "whisper": {
                "model": self.whisper_model.text().strip(),
                "local_files_only": self.whisper_local.isChecked(),
            },
            "voice": {
                "wake_pattern": self.wake_pattern.text().strip(),
            },
            "browser": {
                "executable": self.edge_exe.text().strip(),
                "user_data_dir": self.edge_user_data.text().strip(),
                "debug_port": int(self.edge_port.value()),
            },
            "web_server": {
                "enabled": self.web_enabled.isChecked(),
                "host": self.web_host.text().strip() or "0.0.0.0",
                "port": int(self.web_port.value()),
                "auth_token": self.web_token.text().strip(),
            },
            "logging": {
                "level": self.log_level.currentText(),
            },
            "ui": {
                "font_size": str(self.font_size.currentData() or "medium"),
            },
        }
        return dais_config.merge_config(dais_config.load_config(), updates)

    def _save_and_accept(self) -> None:
        updated = self.build_updated_config()
        errors = dais_config.validate_config(updated)
        if errors:
            QMessageBox.warning(
                self,
                "Invalid Settings",
                "Please fix the following settings:\n" + "\n".join(errors),
            )
            return
        dais_config.save_config(updated)
        agent.reload_config()
        self.accept()


class DaisMainWindow(QMainWindow):
    """Main DAIS window: compact status/settings when normal, full chat when maximized."""

    def __init__(self, bridge: AgentBridge) -> None:
        super().__init__()
        self.bridge = bridge
        self._force_quit = False
        self._tray_notified = False
        self._app_icon = get_app_icon()
        dais_config.ensure_config_file()
        self._config = dais_config.load_config()

        # Sync config with actual OS autostart state if present
        self._config["start_on_boot"] = dais_config.is_autostart_enabled()

        self.setWindowTitle("DAIS — Do As I Say")
        self.setWindowIcon(self._app_icon)
        self.setMinimumSize(420, 220)
        self.resize(460, 240)

        self._build_ui()
        self._build_tray()
        self._connect_signals()
        self._current_status = "standby"
        self._update_status("standby")
        self._apply_font_size()
        self._sync_chat_visibility()

    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(16, 16, 16, 16)
        root_layout.setSpacing(12)

        # --- Compact Status Header ---
        header_row = QHBoxLayout()
        self.status_dot = QLabel("●")
        self.status_dot.setStyleSheet("font-size: 18px; color: #2ecc71;")
        self.status_label = QLabel("Standby — say 'Hey Sack'")
        self.status_label.setStyleSheet("font-size: 14px; font-weight: 600;")

        self.stop_tts_btn = QPushButton("Stop Speaking")
        self.stop_tts_btn.clicked.connect(self._stop_speaking)

        self.settings_btn = QPushButton("Settings")
        self.settings_btn.clicked.connect(self._open_settings)

        self.maximize_btn = QPushButton("Open Chat (Maximize)")
        self.maximize_btn.clicked.connect(self._toggle_maximize)

        header_row.addWidget(self.status_dot)
        header_row.addWidget(self.status_label, stretch=1)
        header_row.addWidget(self.stop_tts_btn)
        header_row.addWidget(self.settings_btn)
        header_row.addWidget(self.maximize_btn)
        root_layout.addLayout(header_row)

        # --- Settings Bar ---
        settings_frame = QFrame()
        settings_frame.setFrameShape(QFrame.Shape.StyledPanel)
        settings_layout = QHBoxLayout(settings_frame)
        settings_layout.setContentsMargins(10, 8, 10, 8)

        self.minimize_on_close_cb = QCheckBox("Minimize to tray on close")
        self.minimize_on_close_cb.setChecked(bool(self._config.get("minimize_on_close", True)))
        self.minimize_on_close_cb.toggled.connect(self._on_minimize_on_close_toggled)

        self.start_on_boot_cb = QCheckBox("Start on system boot")
        self.start_on_boot_cb.setChecked(bool(self._config.get("start_on_boot", False)))
        self.start_on_boot_cb.toggled.connect(self._on_start_on_boot_toggled)

        settings_layout.addWidget(self.minimize_on_close_cb)
        settings_layout.addStretch()
        settings_layout.addWidget(self.start_on_boot_cb)
        root_layout.addWidget(settings_frame)

        # --- Compact Hint (visible when compact) ---
        self.compact_hint = QLabel(
            "Resize this window taller or maximize to open chat, or say 'Hey Sack' anytime."
        )
        self.compact_hint.setWordWrap(True)
        self.compact_hint.setStyleSheet("color: #7f8c8d; font-size: 12px;")
        root_layout.addWidget(self.compact_hint)

        # --- Chat Interface (visible when maximized) ---
        self.chat_container = QWidget()
        chat_layout = QVBoxLayout(self.chat_container)
        chat_layout.setContentsMargins(0, 0, 0, 0)
        chat_layout.setSpacing(8)

        self.chat_log = QTextEdit()
        self.chat_log.setReadOnly(True)
        self.chat_log.setPlaceholderText("Voice and text commands will appear here...")

        input_row = QHBoxLayout()
        self.chat_input = QLineEdit()
        self.chat_input.setPlaceholderText("Type a command and press Enter...")
        self.chat_input.returnPressed.connect(self._send_chat_command)

        self.send_btn = QPushButton("Send")
        self.send_btn.clicked.connect(self._send_chat_command)

        input_row.addWidget(self.chat_input, stretch=1)
        input_row.addWidget(self.send_btn)

        chat_layout.addWidget(self.chat_log, stretch=1)
        chat_layout.addLayout(input_row)
        root_layout.addWidget(self.chat_container, stretch=1)

    def _build_tray(self) -> None:
        self.tray_icon = QSystemTrayIcon(create_status_icon("standby"), self)
        self.tray_icon.setToolTip("DAIS: Standby")

        tray_menu = QMenu(self)
        self.tray_status_action = QAction("Status: Standby", self)
        self.tray_status_action.setEnabled(False)
        tray_menu.addAction(self.tray_status_action)
        tray_menu.addSeparator()

        show_action = QAction("Show / Restore", self)
        show_action.triggered.connect(self._restore_window)
        tray_menu.addAction(show_action)

        maximize_action = QAction("Open Chat (Maximize)", self)
        maximize_action.triggered.connect(self._show_maximized)
        tray_menu.addAction(maximize_action)

        settings_action = QAction("Settings...", self)
        settings_action.triggered.connect(self._open_settings)
        tray_menu.addAction(settings_action)
        tray_menu.addSeparator()

        self.tray_minimize_action = QAction("Minimize to Tray on Close", self, checkable=True)
        self.tray_minimize_action.setChecked(self.minimize_on_close_cb.isChecked())
        self.tray_minimize_action.toggled.connect(self.minimize_on_close_cb.setChecked)
        tray_menu.addAction(self.tray_minimize_action)

        self.tray_boot_action = QAction("Start on System Boot", self, checkable=True)
        self.tray_boot_action.setChecked(self.start_on_boot_cb.isChecked())
        self.tray_boot_action.toggled.connect(self.start_on_boot_cb.setChecked)
        tray_menu.addAction(self.tray_boot_action)

        self.tray_tts_action = QAction("TTS Talk-Back", self, checkable=True)
        self.tray_tts_action.setChecked(bool(self._config.get("tts", {}).get("enabled", True)))
        self.tray_tts_action.toggled.connect(self._on_tts_toggled)
        tray_menu.addAction(self.tray_tts_action)

        stop_tts_action = QAction("Stop Speaking", self)
        stop_tts_action.triggered.connect(self._stop_speaking)
        tray_menu.addAction(stop_tts_action)
        tray_menu.addSeparator()

        quit_action = QAction("Quit DAIS", self)
        quit_action.triggered.connect(self.quit_application)
        tray_menu.addAction(quit_action)

        self.tray_icon.setContextMenu(tray_menu)
        self.tray_icon.activated.connect(self._on_tray_activated)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray_icon.show()

    def _connect_signals(self) -> None:
        self.bridge.output_received.connect(self._append_chat_line)
        self.bridge.status_changed.connect(self._update_status)
        self.bridge.voice_command_received.connect(
            lambda cmd: self._append_chat_line(f"🗣️ [Voice] {cmd}")
        )
        self.bridge.quit_requested.connect(self.quit_application)

    def _sync_chat_visibility(self) -> None:
        show_chat = self.isMaximized() or self.height() >= CHAT_EXPAND_MIN_HEIGHT
        self.chat_container.setVisible(show_chat)
        self.compact_hint.setVisible(not show_chat)
        self.maximize_btn.setText("Compact View" if show_chat else "Open Chat (Maximize)")

    def _toggle_maximize(self) -> None:
        if self.isMaximized():
            self.showNormal()
            if self.height() >= CHAT_EXPAND_MIN_HEIGHT:
                self.resize(460, 240)
        elif self.height() >= CHAT_EXPAND_MIN_HEIGHT:
            self.resize(460, 240)
        else:
            self.showMaximized()

    def _open_settings(self) -> None:
        dialog = SettingsDialog(self)
        if dialog.exec():
            self._config = dais_config.load_config()
            self.tray_tts_action.blockSignals(True)
            self.tray_tts_action.setChecked(bool(self._config.get("tts", {}).get("enabled", True)))
            self.tray_tts_action.blockSignals(False)
            self._apply_font_size()
            self._append_chat_line("⚙️ Settings saved & applied.")

    def _restore_window(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _show_maximized(self) -> None:
        self.showMaximized()
        self.raise_()
        self.activateWindow()

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            if self.isVisible() and not self.isMinimized():
                self.hide()
            else:
                self._restore_window()

    def _on_minimize_on_close_toggled(self, checked: bool) -> None:
        if self.tray_minimize_action.isChecked() != checked:
            self.tray_minimize_action.setChecked(checked)
        self._config["minimize_on_close"] = checked
        dais_config.save_config(self._config)

    def _stop_speaking(self) -> None:
        agent.stop_speaking()
        self._append_chat_line("🔇 Stopped speaking.")

    def _on_tts_toggled(self, checked: bool) -> None:
        agent.set_tts_enabled(checked)
        self._config = dais_config.load_config()
        self._append_chat_line(f"🔊 TTS talk-back {'enabled' if checked else 'disabled'}.")

    def _on_start_on_boot_toggled(self, checked: bool) -> None:
        try:
            dais_config.set_autostart(checked)
            self._config["start_on_boot"] = checked
            dais_config.save_config(self._config)
            if self.tray_boot_action.isChecked() != checked:
                self.tray_boot_action.setChecked(checked)
        except OSError as exc:
            QMessageBox.warning(
                self,
                "Autostart Error",
                f"Could not update system startup setting:\n{exc}",
            )
            self.start_on_boot_cb.blockSignals(True)
            self.start_on_boot_cb.setChecked(not checked)
            self.start_on_boot_cb.blockSignals(False)

    def _apply_font_size(self) -> None:
        base_pt = dais_config.get_ui_font_pt(self._config)
        color_hex, _ = STATUS_META.get(getattr(self, "_current_status", "standby"), STATUS_META["stopped"])
        self.setStyleSheet(f"QWidget {{ font-size: {base_pt}pt; }}")
        self.status_dot.setStyleSheet(f"font-size: {base_pt + 6}pt; color: {color_hex};")
        self.status_label.setStyleSheet(f"font-size: {base_pt + 2}pt; font-weight: 600;")
        self.compact_hint.setStyleSheet(f"color: #7f8c8d; font-size: {max(8, base_pt - 1)}pt;")
        self.chat_log.setStyleSheet(f"font-size: {base_pt}pt;")
        self.chat_input.setStyleSheet(f"font-size: {base_pt}pt;")

    def _update_status(self, status: str) -> None:
        self._current_status = status
        color_hex, text = STATUS_META.get(status, STATUS_META["stopped"])
        icon = create_status_icon(status)
        self.setWindowIcon(self._app_icon)
        self.tray_icon.setIcon(icon)
        self.tray_icon.setToolTip(f"DAIS: {text}")
        self.tray_status_action.setText(f"Status: {text}")
        base_pt = dais_config.get_ui_font_pt(self._config)
        self.status_dot.setStyleSheet(f"font-size: {base_pt + 6}pt; color: {color_hex};")
        self.status_label.setText(text)
        is_offline = status == "offline"
        self.chat_input.setEnabled(not is_offline)
        self.send_btn.setEnabled(not is_offline)
        self.chat_input.setPlaceholderText(
            "DAIS is offline — configure or start LLM server..."
            if is_offline
            else "Type a command and press Enter..."
        )

    def _append_chat_line(self, line: str) -> None:
        cleaned = line.strip()
        if cleaned:
            self.chat_log.append(cleaned)

    def _send_chat_command(self) -> None:
        cmd = self.chat_input.text().strip()
        if not cmd:
            return
        self.chat_input.clear()
        if cmd.lower() in ("q", "quit", "exit"):
            self.quit_application()
            return
        self._append_chat_line(f"🧑 [You] {cmd}")
        agent.command_queue.put(cmd)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._sync_chat_visibility()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            self._sync_chat_visibility()

    def closeEvent(self, event: QCloseEvent) -> None:
        if (
            not self._force_quit
            and self.minimize_on_close_cb.isChecked()
            and QSystemTrayIcon.isSystemTrayAvailable()
        ):
            event.ignore()
            self.hide()
            if not self._tray_notified:
                self.tray_icon.showMessage(
                    "DAIS",
                    "DAIS is still running in the system tray.",
                    QSystemTrayIcon.MessageIcon.Information,
                    2000,
                )
                self._tray_notified = True
            return

        agent.stop_event.set()
        agent.stop_speaking()
        self.tray_icon.hide()
        super().closeEvent(event)
        QApplication.quit()

    def quit_application(self) -> None:
        self._force_quit = True
        agent.stop_event.set()
        agent.stop_speaking()
        agent.logger.info("Shutting down DAIS GUI.")
        self.tray_icon.hide()
        self.close()
        QApplication.quit()


def _start_lan_server(bridge: AgentBridge, hint_label: QLabel) -> object | None:
    """Starts the LAN web server, degrading gracefully when the port is unavailable."""
    try:
        return agent.start_web_server()
    except OSError as exc:
        message = f"⚠️ LAN web server disabled (could not bind: {exc})."
        bridge.output_received.emit(message)
        hint_label.setText(message)
        return None


def _flush_before_exit() -> None:
    """Flushes stdio and logging handlers; os._exit() skips interpreter cleanup."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except (ValueError, OSError):
            pass  # stream already closed
    for handler in logging.getLogger().handlers:
        try:
            handler.flush()
        except (ValueError, OSError):
            pass


def _agent_worker(bridge: AgentBridge, lan_server: object | None = None) -> None:
    """Dedicated single thread for Playwright + LLM tool execution."""
    agent._get_stt_model()
    agent._get_vad_model()
    agent._get_playwright()

    def _emit_output(text: str) -> None:
        bridge.output_received.emit(text)
        if lan_server is not None:
            lan_server.add_event(text)  # type: ignore[attr-defined]

    try:
        agent.run_command_loop(
            on_status=bridge.status_changed.emit,
            on_output=_emit_output,
            on_quit=bridge.quit_requested.emit,
        )
    finally:
        if lan_server is not None:
            lan_server.stop()  # type: ignore[attr-defined]
        if agent._pw is not None:
            agent._pw.stop()


def main() -> None:
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("dais.assistant")
        except (AttributeError, OSError):
            pass

    app = QApplication(sys.argv)
    app.setApplicationName("DAIS")
    app.setWindowIcon(get_app_icon())
    app.setQuitOnLastWindowClosed(False)

    bridge = AgentBridge()
    window = DaisMainWindow(bridge)
    lan_server = _start_lan_server(bridge, window.compact_hint)
    if lan_server is not None:
        bridge.status_changed.connect(lan_server.set_status)
        bridge.voice_command_received.connect(
            lambda cmd: lan_server.add_event(f"🗣️ [Voice] {cmd}")
        )
        bridge.output_received.emit(f"🌐 LAN Web UI: {lan_server.lan_url}")
        window.compact_hint.setText(
            f"Resize taller or maximize to open chat, say 'Hey Sack', or visit {lan_server.lan_url} on LAN."
        )

    worker_thread = threading.Thread(
        target=_agent_worker,
        args=(bridge, lan_server),
        daemon=True,
    )
    voice_thread = threading.Thread(
        target=agent.voice_listener_worker,
        kwargs={
            "on_status": bridge.status_changed.emit,
            "on_voice_command": bridge.voice_command_received.emit,
            "on_output": bridge.output_received.emit,
        },
        daemon=True,
    )
    worker_thread.start()
    voice_thread.start()
    if sys.stdin is not None and sys.stdin.isatty():
        text_thread = threading.Thread(target=agent.text_input_worker, daemon=True)
        text_thread.start()

    window.show()

    # Keep Python responsive to SIGINT (Ctrl+C) while Qt's C++ event loop runs
    signal.signal(signal.SIGINT, lambda *_args: window.quit_application())
    sigint_timer = QTimer()
    sigint_timer.timeout.connect(lambda: None)
    sigint_timer.start(250)

    exit_code = app.exec()
    agent.stop_event.set()
    if lan_server is not None:
        lan_server.stop()
    _flush_before_exit()
    os._exit(exit_code)


if __name__ == "__main__":
    main()
