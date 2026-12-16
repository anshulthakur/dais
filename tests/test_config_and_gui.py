import importlib
import json
import logging
import os
import queue
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import dais_config
import dais_logging


def _build_pyside6_stubs() -> dict[str, types.ModuleType]:
    """Builds minimal stateful PySide6 stubs so gui.py can be unit-tested headlessly."""
    pyside = types.ModuleType("PySide6")
    qt_core = types.ModuleType("PySide6.QtCore")
    qt_gui = types.ModuleType("PySide6.QtGui")
    qt_widgets = types.ModuleType("PySide6.QtWidgets")

    class _FakeSignalInstance:
        def __init__(self) -> None:
            self._slots = []

        def connect(self, fn) -> None:
            self._slots.append(fn)

        def emit(self, *args) -> None:
            for fn in self._slots:
                fn(*args)

    class _SignalDescriptor:
        def __init__(self, *_types) -> None:
            self._attr = None

        def __set_name__(self, owner, name: str) -> None:
            self._attr = f"_sig_{name}"

        def __get__(self, obj, objtype=None):
            if obj is None:
                return self
            if not hasattr(obj, self._attr):
                setattr(obj, self._attr, _FakeSignalInstance())
            return getattr(obj, self._attr)

    class _QObject:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

    class _BaseWidget:
        def __init__(self, *_args, **_kwargs) -> None:
            self._visible = True
            self._maximized = False
            self._minimized = False
            self._text = ""
            self._checked = False
            self._enabled = True
            self._width = 460
            self._height = 240
            self._stylesheet = ""

        def setStyleSheet(self, css: str) -> None:
            self._stylesheet = css

        def styleSheet(self) -> str:
            return self._stylesheet

        def resize(self, width: int, height: int) -> None:
            self._width = width
            self._height = height

        def width(self) -> int:
            return self._width

        def height(self) -> int:
            return self._height

        def setEnabled(self, val: bool) -> None:
            self._enabled = val

        def isEnabled(self) -> bool:
            return self._enabled

        def setVisible(self, val: bool) -> None:
            self._visible = val

        def isVisible(self) -> bool:
            return self._visible

        def show(self) -> None:
            self._visible = True

        def hide(self) -> None:
            self._visible = False

        def showMaximized(self) -> None:
            self._maximized = True
            self._visible = True

        def showNormal(self) -> None:
            self._maximized = False
            self._visible = True

        def isMaximized(self) -> bool:
            return self._maximized

        def isMinimized(self) -> bool:
            return self._minimized

        def setText(self, text: str) -> None:
            self._text = text

        def text(self) -> str:
            return self._text

        def setChecked(self, val: bool) -> None:
            self._checked = val

        def isChecked(self) -> bool:
            return self._checked

        def __getattr__(self, _name: str):
            return MagicMock()

    class _QMainWindow(_BaseWidget):
        def closeEvent(self, _event) -> None:
            pass

        def changeEvent(self, _event) -> None:
            pass

        def resizeEvent(self, _event) -> None:
            pass

        def close(self) -> None:
            self._visible = False

    class _QCheckBox(_BaseWidget):
        def __init__(self, label: str = "", *_args) -> None:
            super().__init__()
            self._text = label
            self.toggled = _FakeSignalInstance()

    class _QAction(_BaseWidget):
        def __init__(self, label: str = "", *_args, **_kwargs) -> None:
            super().__init__()
            self._text = label
            self.triggered = _FakeSignalInstance()
            self.toggled = _FakeSignalInstance()

    class _QPushButton(_BaseWidget):
        def __init__(self, label: str = "", *_args) -> None:
            super().__init__()
            self._text = label
            self.clicked = _FakeSignalInstance()

    class _QLineEdit(_BaseWidget):
        def __init__(self, text: str = "", *_args) -> None:
            super().__init__()
            self._text = text
            self.returnPressed = _FakeSignalInstance()

        def clear(self) -> None:
            self._text = ""

    class _QSpinBox(_BaseWidget):
        def __init__(self, *_args) -> None:
            super().__init__()
            self._value = 0

        def setValue(self, val) -> None:
            self._value = val

        def value(self):
            return self._value

    class _QComboBox(_BaseWidget):
        def __init__(self, *_args) -> None:
            super().__init__()
            self._items: list[tuple[str, object]] = []
            self._index = 0

        def addItems(self, items: list[str]) -> None:
            for item in items:
                self._items.append((item, item))

        def addItem(self, label: str, data: object = None) -> None:
            self._items.append((label, data))

        def findData(self, data: object) -> int:
            for idx, (_, d) in enumerate(self._items):
                if d == data:
                    return idx
            return -1

        def setCurrentIndex(self, idx: int) -> None:
            self._index = idx
            if 0 <= idx < len(self._items):
                self._text = self._items[idx][0]

        def currentData(self) -> object:
            if 0 <= self._index < len(self._items):
                return self._items[self._index][1]
            return None

        def setCurrentText(self, val: str) -> None:
            self._text = val

        def currentText(self) -> str:
            return self._text

    class _QDialog(_BaseWidget):
        def __init__(self, *_args) -> None:
            super().__init__()
            self.accepted = False

        def accept(self) -> None:
            self.accepted = True

        def reject(self) -> None:
            self.accepted = False

        def exec(self) -> bool:
            return self.accepted

    class _QTextEdit(_BaseWidget):
        def __init__(self, *_args) -> None:
            super().__init__()
            self.lines: list[str] = []

        def append(self, text: str) -> None:
            self.lines.append(text)

    class _QSystemTrayIcon(_BaseWidget):
        ActivationReason = types.SimpleNamespace(Trigger=1, DoubleClick=2)
        MessageIcon = types.SimpleNamespace(Information=1)
        _tray_available = True

        def __init__(self, *_args) -> None:
            super().__init__()
            self.activated = _FakeSignalInstance()
            self.tooltip = ""
            self.messages: list[tuple] = []

        @classmethod
        def isSystemTrayAvailable(cls) -> bool:
            return cls._tray_available

        def setToolTip(self, tip: str) -> None:
            self.tooltip = tip

        def showMessage(self, *args) -> None:
            self.messages.append(args)

    qt_core.QObject = _QObject
    qt_core.Signal = _SignalDescriptor
    qt_core.QTimer = MagicMock()
    qt_core.QEvent = types.SimpleNamespace(Type=types.SimpleNamespace(WindowStateChange=105))
    qt_core.Qt = types.SimpleNamespace(
        GlobalColor=types.SimpleNamespace(transparent=0),
        PenStyle=types.SimpleNamespace(NoPen=0),
    )

    qt_gui.QAction = _QAction
    qt_gui.QCloseEvent = object
    qt_gui.QResizeEvent = object
    qt_gui.QColor = MagicMock()
    qt_gui.QIcon = MagicMock(return_value=MagicMock())
    qt_gui.QPainter = MagicMock()
    qt_gui.QPixmap = MagicMock()

    qt_widgets.QApplication = MagicMock()
    qt_widgets.QCheckBox = _QCheckBox
    qt_widgets.QComboBox = _QComboBox
    qt_widgets.QDialog = _QDialog
    qt_widgets.QDialogButtonBox = type(
        "QDialogButtonBox",
        (_BaseWidget,),
        {
            "StandardButton": types.SimpleNamespace(Save=1, Cancel=2),
            "accepted": _FakeSignalInstance(),
            "rejected": _FakeSignalInstance(),
        },
    )
    qt_widgets.QDoubleSpinBox = _QSpinBox
    qt_widgets.QFormLayout = lambda *_a: MagicMock()
    qt_widgets.QFrame = type("QFrame", (_BaseWidget,), {"Shape": types.SimpleNamespace(StyledPanel=1)})
    qt_widgets.QHBoxLayout = lambda *_a: MagicMock()
    qt_widgets.QVBoxLayout = lambda *_a: MagicMock()
    qt_widgets.QLabel = _BaseWidget
    qt_widgets.QLineEdit = _QLineEdit
    qt_widgets.QMainWindow = _QMainWindow
    qt_widgets.QMenu = lambda *_a: MagicMock()
    qt_widgets.QMessageBox = MagicMock()
    qt_widgets.QPushButton = _QPushButton
    qt_widgets.QSpinBox = _QSpinBox
    qt_widgets.QSystemTrayIcon = _QSystemTrayIcon
    qt_widgets.QTabWidget = _BaseWidget
    qt_widgets.QTextEdit = _QTextEdit
    qt_widgets.QWidget = _BaseWidget

    return {
        "PySide6": pyside,
        "PySide6.QtCore": qt_core,
        "PySide6.QtGui": qt_gui,
        "PySide6.QtWidgets": qt_widgets,
    }


def _load_gui_module():
    from tests.test_agent import _install_fake_deps  # noqa: PLC0415

    stubs = _install_fake_deps()
    stubs.update(_build_pyside6_stubs())

    sys.modules.pop("agent", None)
    sys.modules.pop("gui", None)
    with patch.dict(sys.modules, stubs), patch.object(sys, "platform", "linux"):
        import agent  # noqa: F401, PLC0415
        import gui  # noqa: PLC0415

        return importlib.reload(gui)


class TestDaisConfigAndAutostart(unittest.TestCase):
    def test_config_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": tmpdir}), patch.object(
                sys, "platform", "linux"
            ):
                cfg = dais_config.load_config()
                self.assertTrue(cfg["minimize_on_close"])
                self.assertFalse(cfg["start_on_boot"])

                cfg["minimize_on_close"] = False
                cfg["start_on_boot"] = True
                dais_config.save_config(cfg)

                reloaded = dais_config.load_config()
                self.assertFalse(reloaded["minimize_on_close"])
                self.assertTrue(reloaded["start_on_boot"])

    def test_partial_config_deep_merge_and_env_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "custom_config.json"
            cfg_path.write_text('{"llm": {"model": "llama3.2:3b"}}', encoding="utf-8")

            with patch.dict(
                os.environ,
                {
                    "DAIS_CONFIG": str(cfg_path),
                    "DAIS_LLM_BASE_URL": "http://10.0.0.5:11434/v1",
                    "DAIS_EDGE_DEBUG_PORT": "9333",
                },
            ):
                loaded = dais_config.load_config()
                self.assertEqual(loaded["llm"]["model"], "llama3.2:3b")
                self.assertEqual(loaded["llm"]["base_url"], "http://10.0.0.5:11434/v1")
                # Unspecified defaults in the same section remain intact
                self.assertEqual(loaded["llm"]["api_key"], "ollama")
                self.assertEqual(loaded["browser"]["debug_port"], 9333)

    def test_ensure_config_file_creates_when_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "dais" / "config.json"
            with patch.dict(os.environ, {"DAIS_CONFIG": str(cfg_path)}):
                created = dais_config.ensure_config_file()
                self.assertEqual(created, cfg_path)
                self.assertTrue(cfg_path.exists())
                loaded = dais_config.load_config()
                self.assertIn("llm", loaded)
                self.assertIn("whisper", loaded)
                self.assertIn("browser", loaded)
                self.assertIn("voice", loaded)

    def test_validate_config_accepts_defaults_and_rejects_bad_values(self) -> None:
        self.assertEqual(dais_config.validate_config(dais_config.DEFAULT_CONFIG), [])
        self.assertFalse(dais_config.DEFAULT_CONFIG["web"]["allow_private_networks"])
        self.assertEqual(dais_config.DEFAULT_CONFIG["web"]["max_fetch_bytes"], 5 * 1024 * 1024)
        self.assertEqual(
            dais_config.validate_config(
                {"llm": {"model": "phi4-mini"}, "voice": {"wake_pattern": "hey sack"}}
            ),
            [],
        )
        errors = dais_config.validate_config(
            {
                "llm": {"timeout": "abc"},
                "voice": {"wake_pattern": "([unclosed"},
                "web_server": {"port": 99999},
            }
        )
        self.assertEqual(len(errors), 3)
        self.assertTrue(any("llm.timeout" in e for e in errors))
        self.assertTrue(any("voice.wake_pattern" in e for e in errors))
        self.assertTrue(any("web_server.port" in e for e in errors))
        errors = dais_config.validate_config({"llm": "oops"})
        self.assertEqual(len(errors), 1)
        self.assertIn("llm", errors[0])
        errors = dais_config.validate_config({"totally_unknown_section": {"x": 1}})
        self.assertEqual(len(errors), 1)

    def test_sanitize_config_repairs_invalid_values(self) -> None:
        broken = {
            "llm": "oops",  # non-dict section falls back to defaults
            "voice": {"wake_pattern": "([unclosed", "sample_rate": "16000"},
            "web_server": {"port": 99999},
            "unknown_section": {"x": 1},
        }
        cleaned = dais_config.sanitize_config(broken)
        self.assertEqual(cleaned["llm"], dais_config.DEFAULT_CONFIG["llm"])
        self.assertEqual(cleaned["voice"]["wake_pattern"], dais_config.DEFAULT_WAKE_PATTERN)
        self.assertEqual(cleaned["voice"]["sample_rate"], 16000)
        self.assertEqual(cleaned["web_server"]["port"], 8765)
        self.assertNotIn("unknown_section", cleaned)
        self.assertEqual(dais_config.validate_config(cleaned), [])

    def test_save_config_writes_atomically_via_replace(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = Path(tmpdir) / "config.json"
            with patch.object(dais_config, "get_config_path", return_value=cfg), patch.object(
                dais_config.os, "replace", wraps=os.replace
            ) as mock_replace:
                dais_config.save_config({"llm": {"model": "atomic-test"}})
            mock_replace.assert_called_once()
            _src, dst = mock_replace.call_args[0]
            self.assertEqual(Path(dst), cfg)
            self.assertEqual(
                json.loads(cfg.read_text(encoding="utf-8"))["llm"]["model"], "atomic-test"
            )
            self.assertEqual([p.name for p in Path(tmpdir).iterdir()], ["config.json"])

    def test_load_config_warns_on_unparseable_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = Path(tmpdir) / "config.json"
            cfg.write_text("{ this is not json", encoding="utf-8")
            with patch.object(dais_config, "get_config_path", return_value=cfg):
                with self.assertLogs("dais", level="WARNING") as logs:
                    config = dais_config.load_config()
            self.assertTrue(any("config" in line.lower() for line in logs.output))
            self.assertEqual(config["llm"]["model"], dais_config.DEFAULT_CONFIG["llm"]["model"])

    def test_agent_import_falls_back_on_invalid_wake_pattern(self) -> None:
        from tests.test_agent import _load_agent_for_platform  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "config.json"
            cfg_path.write_text('{"voice": {"wake_pattern": "([unclosed"}}', encoding="utf-8")
            with patch.dict(os.environ, {"DAIS_CONFIG": str(cfg_path)}):
                agent = _load_agent_for_platform("linux")
                self.assertEqual(agent.WAKE_PATTERN.pattern, dais_config.DEFAULT_WAKE_PATTERN)
                agent.reload_config()  # a bad reload must not raise either
                self.assertEqual(agent.WAKE_PATTERN.pattern, dais_config.DEFAULT_WAKE_PATTERN)

    def test_agent_import_uses_placeholder_for_empty_api_key(self) -> None:
        from tests.test_agent import _load_agent_for_platform  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "config.json"
            cfg_path.write_text('{"llm": {"api_key": ""}}', encoding="utf-8")
            with patch.dict(os.environ, {"DAIS_CONFIG": str(cfg_path)}):
                agent = _load_agent_for_platform("linux")
                agent.OpenAI.assert_any_call(
                    base_url=dais_config.DEFAULT_CONFIG["llm"]["base_url"],
                    api_key="not-needed",
                    timeout=dais_config.DEFAULT_CONFIG["llm"]["timeout"],
                )

    def test_agent_uses_configured_llm_and_browser_settings(self) -> None:
        from tests.test_agent import _load_agent_for_platform  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "config.json"
            cfg_path.write_text(
                '{"llm": {"base_url": "http://10.1.2.3:11434/v1", "model": "qwen2.5:7b"}, '
                '"browser": {"debug_port": 9444, "profile_dir": "Work"}}',
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"DAIS_CONFIG": str(cfg_path)}):
                agent = _load_agent_for_platform("linux")
                self.assertEqual(agent.DEBUG_PORT, 9444)
                self.assertEqual(agent.CDP_URL, "http://localhost:9444")
                self.assertEqual(agent.PROFILE_DIR, "Work")
                agent.OpenAI.assert_called_with(
                    base_url="http://10.1.2.3:11434/v1",
                    api_key="ollama",
                    timeout=30.0,
                )

    def test_installer_scripts_present_and_valid(self) -> None:
        root = Path(__file__).resolve().parent.parent
        sh_path = root / "install.sh"
        ps1_path = root / "install.ps1"

        self.assertTrue(sh_path.exists())
        self.assertTrue(ps1_path.exists())

        # `bash -n` syntax check only where a POSIX shell can interpret the
        # path; Windows bash (WSL/Git Bash) mangles native backslash paths.
        if os.name == "posix":
            res = subprocess.run(["bash", "-n", str(sh_path)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, msg=res.stderr)

        ps1_text = ps1_path.read_text(encoding="utf-8")
        self.assertIn("dais_config.ensure_config_file()", ps1_text)
        self.assertIn("dais-gui", ps1_text)

        import tomllib  # noqa: PLC0415

        pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
        scripts = pyproject["project"]["scripts"]
        self.assertEqual(scripts["dais"], "agent:main")
        self.assertEqual(scripts["dais-cli"], "agent:run_cli")
        self.assertEqual(scripts["dais-gui"], "gui:main")

    def test_app_icon_assets_and_helpers(self) -> None:
        png_path = dais_config.get_icon_path(prefer_ico=False)
        ico_path = dais_config.get_icon_path(prefer_ico=True)
        self.assertIsNotNone(png_path)
        self.assertIsNotNone(ico_path)
        self.assertTrue(png_path.exists())
        self.assertTrue(ico_path.exists())

        with tempfile.TemporaryDirectory() as tmpdir, patch.dict(
            os.environ, {"XDG_CONFIG_HOME": tmpdir}
        ), patch.object(sys, "platform", "linux"):
            dais_config.set_autostart(True, command="dais-gui")
            desktop_text = dais_config.get_linux_autostart_path().read_text(encoding="utf-8")
            self.assertIn(f"Icon={png_path}", desktop_text)

        gui = _load_gui_module()
        icon = gui.get_app_icon()
        self.assertIsNotNone(icon)

    def test_get_ui_font_pt_presets(self) -> None:
        self.assertEqual(dais_config.get_ui_font_pt({"ui": {"font_size": "small"}}), 10)
        self.assertEqual(dais_config.get_ui_font_pt({"ui": {"font_size": "medium"}}), 12)
        self.assertEqual(dais_config.get_ui_font_pt({"ui": {"font_size": "large"}}), 15)
        self.assertEqual(dais_config.get_ui_font_pt({"ui": {"font_size": "extra_large"}}), 18)
        self.assertEqual(dais_config.get_ui_font_pt({"ui": {"font_size": "unknown"}}), 12)

    def test_uninstaller_scripts_present_and_valid(self) -> None:
        root = Path(__file__).resolve().parent.parent
        sh_path = root / "uninstall.sh"
        ps1_path = root / "uninstall.ps1"

        self.assertTrue(sh_path.exists())
        self.assertTrue(ps1_path.exists())

        sh_text = sh_path.read_text(encoding="utf-8")
        self.assertIn("--keep-config", sh_text)
        self.assertIn("autostart/dais.desktop", sh_text)
        self.assertIn("dais.egg-info", sh_text)

        ps1_text = ps1_path.read_text(encoding="utf-8")
        self.assertIn("-KeepConfig", ps1_text)
        self.assertIn("Software\\Microsoft\\Windows\\CurrentVersion\\Run", ps1_text)
        self.assertIn("dais.egg-info", ps1_text)

        if sys.platform == "win32":
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp_root = Path(tmpdir)
                tmp_script = tmp_root / "uninstall.ps1"
                tmp_script.write_text(ps1_text, encoding="utf-8")
                fake_venv = tmp_root / "venv"
                fake_venv.mkdir()
                (fake_venv / "marker.txt").write_text("x", encoding="utf-8")
                fake_egg = tmp_root / "dais.egg-info"
                fake_egg.mkdir()
                fake_appdata = tmp_root / "appdata"
                (fake_appdata / "dais").mkdir(parents=True)
                (fake_appdata / "dais" / "config.json").write_text("{}", encoding="utf-8")

                env = os.environ.copy()
                env["APPDATA"] = str(fake_appdata)
                env.pop("DAIS_CONFIG", None)
                res = subprocess.run(
                    [
                        "powershell",
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(tmp_script),
                        "-VenvDir",
                        str(fake_venv),
                    ],
                    capture_output=True,
                    text=True,
                    env=env,
                )
                self.assertEqual(res.returncode, 0, msg=res.stderr)
                self.assertFalse(fake_venv.exists())
                self.assertFalse(fake_egg.exists())
                self.assertFalse((fake_appdata / "dais").exists())

    def test_linux_autostart_enable_and_disable(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": tmpdir}), patch.object(
                sys, "platform", "linux"
            ):
                self.assertFalse(dais_config.is_autostart_enabled())

                dais_config.set_autostart(True, command='"/usr/bin/python3" "/app/gui.py"')
                desktop_file = Path(tmpdir) / "autostart" / "dais.desktop"
                self.assertTrue(desktop_file.exists())
                content = desktop_file.read_text(encoding="utf-8")
                self.assertIn('Exec="/usr/bin/python3" "/app/gui.py"', content)
                self.assertTrue(dais_config.is_autostart_enabled())

                dais_config.set_autostart(False)
                self.assertFalse(desktop_file.exists())
                self.assertFalse(dais_config.is_autostart_enabled())

    def test_windows_autostart_enable_and_disable(self) -> None:
        winreg_stub = types.ModuleType("winreg")
        winreg_stub.HKEY_CURRENT_USER = object()
        winreg_stub.KEY_READ = 1
        winreg_stub.REG_SZ = 1
        key_ctx = MagicMock()
        key_ctx.__enter__ = MagicMock(return_value=key_ctx)
        key_ctx.__exit__ = MagicMock(return_value=False)
        winreg_stub.CreateKey = MagicMock(return_value=key_ctx)
        winreg_stub.OpenKey = MagicMock(return_value=key_ctx)
        winreg_stub.SetValueEx = MagicMock()
        winreg_stub.DeleteValue = MagicMock()
        winreg_stub.QueryValueEx = MagicMock(return_value=('"python.exe" "gui.py"', 1))

        with patch.dict(sys.modules, {"winreg": winreg_stub}), patch.object(
            sys, "platform", "win32"
        ):
            dais_config.set_autostart(True, command='"python.exe" "gui.py"')
            winreg_stub.SetValueEx.assert_called_once_with(
                key_ctx, "DAIS", 0, winreg_stub.REG_SZ, '"python.exe" "gui.py"'
            )
            self.assertTrue(dais_config.is_autostart_enabled())

            dais_config.set_autostart(False)
            winreg_stub.DeleteValue.assert_called_once_with(key_ctx, "DAIS")


class TestDaisGui(unittest.TestCase):
    def test_chat_visible_only_when_maximized(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir, patch.dict(
            os.environ, {"XDG_CONFIG_HOME": tmpdir}
        ):
            gui = _load_gui_module()
            win = gui.DaisMainWindow(gui.AgentBridge())

            self.assertFalse(win.chat_container.isVisible())
            self.assertTrue(win.compact_hint.isVisible())

            win.showMaximized()
            win._sync_chat_visibility()
            self.assertTrue(win.chat_container.isVisible())
            self.assertFalse(win.compact_hint.isVisible())

            win.showNormal()
            win.resize(460, 240)
            win._sync_chat_visibility()
            self.assertFalse(win.chat_container.isVisible())

            win.resize(500, gui.CHAT_EXPAND_MIN_HEIGHT)
            win.resizeEvent(MagicMock())
            self.assertTrue(win.chat_container.isVisible())
            self.assertFalse(win.compact_hint.isVisible())

            win._toggle_maximize()
            self.assertLess(win.height(), gui.CHAT_EXPAND_MIN_HEIGHT)
            win._sync_chat_visibility()
            self.assertFalse(win.chat_container.isVisible())

    def test_close_event_minimizes_to_tray_when_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir, patch.dict(
            os.environ, {"XDG_CONFIG_HOME": tmpdir}
        ):
            gui = _load_gui_module()
            win = gui.DaisMainWindow(gui.AgentBridge())
            win.minimize_on_close_cb.setChecked(True)
            win.show()

            event = MagicMock()
            win.closeEvent(event)
            event.ignore.assert_called_once()
            self.assertFalse(win.isVisible())
            self.assertEqual(len(win.tray_icon.messages), 1)

    def test_close_event_quits_when_minimize_on_close_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir, patch.dict(
            os.environ, {"XDG_CONFIG_HOME": tmpdir}
        ):
            gui = _load_gui_module()
            win = gui.DaisMainWindow(gui.AgentBridge())
            win.minimize_on_close_cb.setChecked(False)
            gui.agent.stop_event.clear()
            gui.QApplication.quit.reset_mock()

            event = MagicMock()
            win.closeEvent(event)
            event.ignore.assert_not_called()
            self.assertTrue(gui.agent.stop_event.is_set())
            gui.QApplication.quit.assert_called_once()

    def test_send_chat_command_queues_and_handles_quit(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir, patch.dict(
            os.environ, {"XDG_CONFIG_HOME": tmpdir}
        ):
            gui = _load_gui_module()
            # Drain queue
            while not gui.agent.command_queue.empty():
                gui.agent.command_queue.get_nowait()

            win = gui.DaisMainWindow(gui.AgentBridge())
            win.chat_input.setText("set volume to 50")
            win._send_chat_command()
            self.assertEqual(gui.agent.command_queue.get_nowait(), "set volume to 50")
            self.assertTrue(any("set volume to 50" in line for line in win.chat_log.lines))

            with patch.object(win, "quit_application") as mock_quit:
                win.chat_input.setText("quit")
                win._send_chat_command()
                mock_quit.assert_called_once()

    def test_start_on_boot_toggle_updates_autostart_and_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir, patch.dict(
            os.environ, {"XDG_CONFIG_HOME": tmpdir}
        ):
            gui = _load_gui_module()
            win = gui.DaisMainWindow(gui.AgentBridge())
            win._on_start_on_boot_toggled(True)
            self.assertTrue(dais_config.is_autostart_enabled())
            self.assertTrue(dais_config.load_config()["start_on_boot"])

            win._on_start_on_boot_toggled(False)
            self.assertFalse(dais_config.is_autostart_enabled())
            self.assertFalse(dais_config.load_config()["start_on_boot"])

    def test_status_updates_tray_tooltip_and_label(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir, patch.dict(
            os.environ, {"XDG_CONFIG_HOME": tmpdir}
        ):
            gui = _load_gui_module()
            win = gui.DaisMainWindow(gui.AgentBridge())
            win._update_status("busy")
            self.assertIn("Executing", win.tray_icon.tooltip)
            self.assertIn("Executing", win.status_label.text())

            win._update_status("offline")
            self.assertIn("Offline", win.tray_icon.tooltip)
            self.assertIn("Offline", win.status_label.text())
            self.assertFalse(win.chat_input.isEnabled())
            self.assertFalse(win.send_btn.isEnabled())

            win._update_status("standby")
            self.assertTrue(win.chat_input.isEnabled())
            self.assertTrue(win.send_btn.isEnabled())

    def test_agent_worker_executes_queued_command_and_emits_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir, patch.dict(
            os.environ, {"XDG_CONFIG_HOME": tmpdir}
        ):
            gui = _load_gui_module()
            bridge = gui.AgentBridge()
            statuses: list[str] = []
            outputs: list[str] = []
            bridge.status_changed.connect(statuses.append)
            bridge.output_received.connect(outputs.append)

            gui.agent.stop_event.clear()
            gui.agent.command_queue = queue.Queue()
            gui.agent.command_queue.put("hello")

            def _fake_process(cmd: str, on_output=None) -> None:
                if on_output:
                    on_output(f"ran:{cmd}")
                gui.agent.stop_event.set()

            with patch.object(
                gui.agent, "check_llm_health", return_value=(True, "")
            ), patch.object(gui.agent, "process_instruction", side_effect=_fake_process):
                gui._agent_worker(bridge)

            self.assertIn("ran:hello", outputs)
            self.assertIn("busy", statuses)
            self.assertEqual(statuses[0], "standby")

    def test_agent_worker_emits_quit_requested_on_q(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir, patch.dict(
            os.environ, {"XDG_CONFIG_HOME": tmpdir}
        ):
            gui = _load_gui_module()
            bridge = gui.AgentBridge()
            quit_calls: list[bool] = []
            bridge.quit_requested.connect(lambda: quit_calls.append(True))

            gui.agent.stop_event.clear()
            gui.agent.command_queue = queue.Queue()
            gui.agent.command_queue.put("q")

            with patch.object(gui.agent, "check_llm_health", return_value=(True, "")):
                gui._agent_worker(bridge)
            self.assertEqual(quit_calls, [True])
            self.assertTrue(gui.agent.stop_event.is_set())

    def test_settings_dialog_saves_and_reloads_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "config.json"
            with patch.dict(os.environ, {"DAIS_CONFIG": str(cfg_path)}):
                gui = _load_gui_module()
                dlg = gui.SettingsDialog()
                dlg.llm_model.setText("llama3.2:3b")
                dlg.tts_enabled.setChecked(False)
                dlg.edge_port.setValue(9555)
                dlg.web_host.setText("127.0.0.1")
                dlg.log_level.setCurrentText("DEBUG")
                dlg.font_size.setCurrentIndex(3)

                with patch.object(gui.agent, "reload_config") as mock_reload:
                    dlg._save_and_accept()

                self.assertTrue(dlg.accepted)
                mock_reload.assert_called_once()
                saved = dais_config.load_config()
                self.assertEqual(saved["llm"]["model"], "llama3.2:3b")
                self.assertFalse(saved["tts"]["enabled"])
                self.assertEqual(saved["browser"]["debug_port"], 9555)
                self.assertEqual(saved["web_server"]["host"], "127.0.0.1")
                self.assertEqual(saved["logging"]["level"], "DEBUG")
                self.assertEqual(saved["ui"]["font_size"], "extra_large")

    def test_settings_dialog_rejects_invalid_wake_pattern(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "config.json"
            with patch.dict(os.environ, {"DAIS_CONFIG": str(cfg_path)}):
                gui = _load_gui_module()
                dlg = gui.SettingsDialog()
                dlg.wake_pattern.setText("([unclosed")

                with patch.object(gui.QMessageBox, "warning") as mock_warn, patch.object(
                    gui.agent, "reload_config"
                ) as mock_reload:
                    dlg._save_and_accept()

                self.assertFalse(dlg.accepted)
                mock_warn.assert_called_once()
                mock_reload.assert_not_called()
                self.assertFalse(cfg_path.exists())

    def test_font_size_applied_to_window_and_chat(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir, patch.dict(
            os.environ, {"XDG_CONFIG_HOME": tmpdir}
        ):
            gui = _load_gui_module()
            win = gui.DaisMainWindow(gui.AgentBridge())

            win._config["ui"] = {"font_size": "extra_large"}
            win._apply_font_size()
            self.assertIn("18pt", win.styleSheet())
            self.assertIn("18pt", win.chat_log.styleSheet())
            self.assertIn("18pt", win.chat_input.styleSheet())

            win._config["ui"] = {"font_size": "small"}
            win._apply_font_size()
            self.assertIn("10pt", win.styleSheet())
            self.assertIn("10pt", win.chat_log.styleSheet())

    def test_logging_setup_and_level_change(self) -> None:
        logger = logging.getLogger("dais")
        for h in list(logger.handlers):
            h.close()
        logger.handlers.clear()

        configured = dais_logging.setup_logging("WARNING")
        self.assertEqual(configured.level, logging.WARNING)
        self.assertGreaterEqual(len(configured.handlers), 1)

        dais_logging.set_log_level("DEBUG")
        self.assertEqual(configured.level, logging.DEBUG)
        for handler in configured.handlers:
            self.assertEqual(handler.level, logging.DEBUG)

    def test_lan_server_start_degrades_on_port_error(self) -> None:
        gui = _load_gui_module()
        bridge = MagicMock()
        label = MagicMock()
        with patch.object(gui.agent, "start_web_server", side_effect=OSError(98, "port in use")):
            server = gui._start_lan_server(bridge, label)
        self.assertIsNone(server)
        bridge.output_received.emit.assert_called_once()
        self.assertIn("LAN web server", bridge.output_received.emit.call_args[0][0])
        label.setText.assert_called_once()

    def test_lan_server_start_returns_server_on_success(self) -> None:
        gui = _load_gui_module()
        bridge = MagicMock()
        label = MagicMock()
        sentinel = MagicMock()
        with patch.object(gui.agent, "start_web_server", return_value=sentinel):
            server = gui._start_lan_server(bridge, label)
        self.assertIs(server, sentinel)
        bridge.output_received.emit.assert_not_called()

    def test_flush_before_exit_flushes_streams_and_handlers(self) -> None:
        gui = _load_gui_module()
        flushed: list[str] = []

        class FakeStream:
            def flush(self):
                flushed.append("stream")

        handler = MagicMock()
        old_stdout, old_stderr = sys.stdout, sys.stderr
        root = logging.getLogger()
        old_handlers = root.handlers[:]
        try:
            sys.stdout = FakeStream()  # type: ignore[assignment]
            sys.stderr = FakeStream()  # type: ignore[assignment]
            root.handlers = [handler]
            gui._flush_before_exit()
        finally:
            sys.stdout, sys.stderr = old_stdout, old_stderr
            root.handlers = old_handlers
        self.assertEqual(flushed, ["stream", "stream"])
        handler.flush.assert_called_once()

    def test_flush_before_exit_survives_closed_streams(self) -> None:
        gui = _load_gui_module()

        class BrokenStream:
            def flush(self):
                raise ValueError("I/O operation on closed file")

        old_stdout, old_stderr = sys.stdout, sys.stderr
        try:
            sys.stdout = BrokenStream()  # type: ignore[assignment]
            sys.stderr = BrokenStream()  # type: ignore[assignment]
            gui._flush_before_exit()  # must not raise
        finally:
            sys.stdout, sys.stderr = old_stdout, old_stderr


if __name__ == "__main__":
    unittest.main()
