"""Cross-platform (Windows & Linux) system-tray and chat GUI for DAIS."""

import queue
import sys
import threading

from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtGui import QAction, QCloseEvent, QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSystemTrayIcon,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

import agent
import dais_config

STATUS_META: dict[str, tuple[str, str]] = {
    "standby": ("#2ecc71", "Standby — say 'Hey Sack'"),
    "listening": ("#3498db", "Listening for command..."),
    "busy": ("#f39c12", "Executing command..."),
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


class AgentBridge(QObject):
    """Thread-safe Qt signal bridge from background agent/voice threads to the UI."""

    output_received = Signal(str)
    status_changed = Signal(str)
    voice_command_received = Signal(str)


class DaisMainWindow(QMainWindow):
    """Main DAIS window: compact status/settings when normal, full chat when maximized."""

    def __init__(self, bridge: AgentBridge) -> None:
        super().__init__()
        self.bridge = bridge
        self._force_quit = False
        self._tray_notified = False
        dais_config.ensure_config_file()
        self._config = dais_config.load_config()

        # Sync config with actual OS autostart state if present
        self._config["start_on_boot"] = dais_config.is_autostart_enabled()

        self.setWindowTitle("DAIS — Do As I Say")
        self.setMinimumSize(420, 220)
        self.resize(460, 240)

        self._build_ui()
        self._build_tray()
        self._connect_signals()
        self._update_status("standby")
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

        self.maximize_btn = QPushButton("Open Chat (Maximize)")
        self.maximize_btn.clicked.connect(self._toggle_maximize)

        header_row.addWidget(self.status_dot)
        header_row.addWidget(self.status_label, stretch=1)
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

        # --- Compact Hint (visible when not maximized) ---
        self.compact_hint = QLabel(
            "Maximize this window to open the chat interface, or say 'Hey Sack' anytime."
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
        tray_menu.addSeparator()

        self.tray_minimize_action = QAction("Minimize to Tray on Close", self, checkable=True)
        self.tray_minimize_action.setChecked(self.minimize_on_close_cb.isChecked())
        self.tray_minimize_action.toggled.connect(self.minimize_on_close_cb.setChecked)
        tray_menu.addAction(self.tray_minimize_action)

        self.tray_boot_action = QAction("Start on System Boot", self, checkable=True)
        self.tray_boot_action.setChecked(self.start_on_boot_cb.isChecked())
        self.tray_boot_action.toggled.connect(self.start_on_boot_cb.setChecked)
        tray_menu.addAction(self.tray_boot_action)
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

    def _sync_chat_visibility(self) -> None:
        is_max = self.isMaximized()
        self.chat_container.setVisible(is_max)
        self.compact_hint.setVisible(not is_max)
        self.maximize_btn.setText("Compact View" if is_max else "Open Chat (Maximize)")

    def _toggle_maximize(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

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

    def _update_status(self, status: str) -> None:
        color_hex, text = STATUS_META.get(status, STATUS_META["stopped"])
        icon = create_status_icon(status)
        self.setWindowIcon(icon)
        self.tray_icon.setIcon(icon)
        self.tray_icon.setToolTip(f"DAIS: {text}")
        self.tray_status_action.setText(f"Status: {text}")
        self.status_dot.setStyleSheet(f"font-size: 18px; color: {color_hex};")
        self.status_label.setText(text)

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
        self.tray_icon.hide()
        super().closeEvent(event)

    def quit_application(self) -> None:
        self._force_quit = True
        agent.stop_event.set()
        self.tray_icon.hide()
        self.close()
        QApplication.quit()


def _agent_worker(bridge: AgentBridge, lan_server: object | None = None) -> None:
    """Dedicated single thread for Playwright + LLM tool execution."""
    agent._get_stt_model()
    agent._get_vad_model()
    agent._get_playwright()
    bridge.status_changed.emit("standby")

    def _emit_output(text: str) -> None:
        bridge.output_received.emit(text)
        if lan_server is not None:
            lan_server.add_event(text)  # type: ignore[attr-defined]

    try:
        while not agent.stop_event.is_set():
            try:
                cmd = agent.command_queue.get(timeout=0.2)
            except queue.Empty:
                continue

            agent.agent_busy.set()
            bridge.status_changed.emit("busy")
            try:
                agent.process_instruction(cmd, on_output=_emit_output)
            except Exception as exc:
                _emit_output(f"❌ Error: {exc}")
            finally:
                agent.agent_busy.clear()
                if not agent.stop_event.is_set():
                    bridge.status_changed.emit("standby")
    finally:
        if lan_server is not None:
            lan_server.stop()  # type: ignore[attr-defined]
        if agent._pw is not None:
            agent._pw.stop()


def main() -> None:
    app = QApplication(sys.argv)
    app.setApplicationName("DAIS")
    app.setQuitOnLastWindowClosed(False)

    bridge = AgentBridge()
    window = DaisMainWindow(bridge)
    lan_server = agent.start_web_server()
    if lan_server is not None:
        bridge.status_changed.connect(lan_server.set_status)
        bridge.voice_command_received.connect(
            lambda cmd: lan_server.add_event(f"🗣️ [Voice] {cmd}")
        )
        bridge.output_received.emit(f"🌐 LAN Web UI: {lan_server.lan_url}")
        window.compact_hint.setText(
            f"Maximize to open chat, say 'Hey Sack', or visit {lan_server.lan_url} on LAN."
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
            "on_output": lambda _msg: None,
        },
        daemon=True,
    )
    worker_thread.start()
    voice_thread.start()

    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
