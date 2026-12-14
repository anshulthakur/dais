import importlib
import subprocess
import sys
import types
import unittest
from unittest.mock import MagicMock, patch


def _install_fake_deps() -> dict[str, types.ModuleType]:
    """Provides lightweight stub modules for heavy runtime dependencies in unit tests."""
    stubs: dict[str, types.ModuleType] = {}

    for name in ("numpy", "sounddevice", "torch", "silero_vad", "faster_whisper", "pyttsx3"):
        mod = types.ModuleType(name)
        stubs[name] = mod

    stubs["numpy"].ndarray = object
    stubs["sounddevice"].InputStream = object
    stubs["pyttsx3"].init = MagicMock(return_value=MagicMock())
    stubs["silero_vad"].load_silero_vad = MagicMock(return_value=MagicMock())
    stubs["faster_whisper"].WhisperModel = MagicMock()

    openai_mod = types.ModuleType("openai")
    openai_mod.OpenAI = MagicMock()
    openai_types = types.ModuleType("openai.types")
    openai_chat = types.ModuleType("openai.types.chat")
    openai_chat.ChatCompletionToolParam = dict
    stubs["openai"] = openai_mod
    stubs["openai.types"] = openai_types
    stubs["openai.types.chat"] = openai_chat

    pw_mod = types.ModuleType("playwright")
    pw_sync = types.ModuleType("playwright.sync_api")
    pw_sync.BrowserContext = object
    pw_sync.Page = object
    pw_sync.Playwright = object
    pw_sync.sync_playwright = MagicMock()
    stubs["playwright"] = pw_mod
    stubs["playwright.sync_api"] = pw_sync

    return stubs


def _load_agent_for_platform(platform: str, extra_stubs: dict[str, types.ModuleType] | None = None):
    stubs = _install_fake_deps()
    if extra_stubs:
        stubs.update(extra_stubs)

    sys.modules.pop("agent", None)
    with patch.dict(sys.modules, stubs), patch.object(sys, "platform", platform), patch(
        "shutil.which", return_value=None
    ):
        import agent  # noqa: PLC0415

        return importlib.reload(agent)


class TestCrossPlatformAgent(unittest.TestCase):
    def test_linux_import_does_not_require_windows_packages_or_start_runtime(self) -> None:
        agent = _load_agent_for_platform("linux")
        self.assertFalse(agent.IS_WINDOWS)
        self.assertTrue(callable(getattr(agent, "main", None)))
        # Importing agent should not eagerly load Whisper or start Playwright
        agent.WhisperModel.assert_not_called()
        agent.sync_playwright.assert_not_called()

    def test_set_system_volume_linux_handles_missing_pactl(self) -> None:
        agent = _load_agent_for_platform("linux")
        with patch("subprocess.run", side_effect=FileNotFoundError("pactl not found")):
            result = agent.set_system_volume(150)
        self.assertIn("pactl", result.lower())

    def test_set_system_volume_linux_clamps_and_calls_pactl(self) -> None:
        agent = _load_agent_for_platform("linux")
        with patch("subprocess.run") as mock_run:
            result = agent.set_system_volume(120)
        mock_run.assert_called_once_with(
            ["pactl", "set-sink-volume", "@DEFAULT_SINK@", "100%"],
            check=True,
        )
        self.assertEqual(result, "System volume set to 100%.")

    def test_media_control_linux_handles_missing_playerctl(self) -> None:
        agent = _load_agent_for_platform("linux")
        with patch("subprocess.run", side_effect=FileNotFoundError("playerctl not found")):
            result = agent.media_control("playpause")
        self.assertIn("playerctl", result.lower())

    def test_media_control_linux_handles_called_process_error(self) -> None:
        agent = _load_agent_for_platform("linux")
        err = subprocess.CalledProcessError(1, ["playerctl", "next"])
        with patch("subprocess.run", side_effect=err):
            result = agent.media_control("next")
        self.assertIn("failed", result.lower())

    def test_media_control_windows_uses_pyautogui(self) -> None:
        pyautogui_stub = types.ModuleType("pyautogui")
        pyautogui_stub.press = MagicMock()
        pycaw_pkg = types.ModuleType("pycaw")
        pycaw_mod = types.ModuleType("pycaw.pycaw")
        pycaw_mod.AudioUtilities = MagicMock()

        agent = _load_agent_for_platform(
            "win32",
            extra_stubs={
                "pyautogui": pyautogui_stub,
                "pycaw": pycaw_pkg,
                "pycaw.pycaw": pycaw_mod,
            },
        )
        result = agent.media_control("playpause")
        pyautogui_stub.press.assert_called_once_with("playpause")
        self.assertEqual(result, "Executed media action: playpause")

    def test_open_desktop_app_linux_detaches_process(self) -> None:
        agent = _load_agent_for_platform("linux")
        with patch("shutil.which", return_value="/usr/bin/vlc"), patch("subprocess.Popen") as mock_popen:
            result = agent.open_desktop_app("vlc")
        mock_popen.assert_called_once_with(
            ["/usr/bin/vlc"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.assertEqual(result, "Launched vlc.")

    def test_get_edge_context_raises_clear_error_when_browser_missing(self) -> None:
        agent = _load_agent_for_platform("linux")
        with patch.object(agent, "is_cdp_ready", return_value=False), patch.object(
            agent, "EDGE_EXE", "/nonexistent/microsoft-edge"
        ):
            with self.assertRaises(RuntimeError):
                agent.get_edge_context()

    def test_process_instruction_emits_to_callback(self) -> None:
        agent = _load_agent_for_platform("linux")
        tool_call = MagicMock()
        tool_call.id = "call_1"
        tool_call.type = "function"
        tool_call.function.name = "set_system_volume"
        tool_call.function.arguments = '{"level": 40}'

        first_msg = MagicMock()
        first_msg.content = ""
        first_msg.tool_calls = [tool_call]
        first_resp = MagicMock(choices=[MagicMock(message=first_msg)])

        final_msg = MagicMock()
        final_msg.content = "Done, volume is at 40%."
        final_msg.tool_calls = []
        final_resp = MagicMock(choices=[MagicMock(message=final_msg)])

        outputs: list[str] = []
        with patch.object(agent, "check_llm_health", return_value=(True, "")), patch.object(
            agent.client.chat.completions,
            "create",
            side_effect=[first_resp, final_resp],
        ) as mock_create, patch.dict(
            agent.AVAILABLE_TOOLS, {"set_system_volume": MagicMock(return_value="Volume set to 40%")}
        ), patch.object(agent, "speak") as mock_speak:
            agent.process_instruction("set volume to 40", on_output=outputs.append)

        self.assertEqual(mock_create.call_count, 2)
        self.assertEqual(len(outputs), 3)
        self.assertIn("set_system_volume", outputs[0])
        self.assertIn("Volume set to 40%", outputs[1])
        self.assertIn("Done, volume is at 40%.", outputs[2])
        mock_speak.assert_called_once_with("Done, volume is at 40%.")

    def test_check_llm_health_success_and_failure(self) -> None:
        agent = _load_agent_for_platform("linux")
        ok_resp = MagicMock()
        ok_resp.status = 200
        ok_resp.__enter__ = MagicMock(return_value=ok_resp)
        ok_resp.__exit__ = MagicMock(return_value=False)

        with patch("urllib.request.urlopen", return_value=ok_resp):
            healthy, reason = agent.check_llm_health()
        self.assertTrue(healthy)
        self.assertEqual(reason, "")

        with patch("urllib.request.urlopen", side_effect=OSError("connection refused")):
            healthy, reason = agent.check_llm_health()
        self.assertFalse(healthy)
        self.assertIn("connection refused", reason)

    def test_process_instruction_skips_llm_when_unhealthy(self) -> None:
        agent = _load_agent_for_platform("linux")
        outputs: list[str] = []
        with patch.object(
            agent, "check_llm_health", return_value=(False, "connection refused")
        ), patch.object(agent.client.chat.completions, "create") as mock_create, patch.object(
            agent, "speak"
        ) as mock_speak:
            agent.process_instruction("open youtube", on_output=outputs.append)

        mock_create.assert_not_called()
        self.assertEqual(len(outputs), 1)
        self.assertIn("unreachable", outputs[0].lower())
        mock_speak.assert_called_once()

    def test_missing_portaudio_degrades_gracefully(self) -> None:
        from unittest.mock import patch as _patch  # noqa: PLC0415

        stubs = _install_fake_deps()
        stubs.pop("sounddevice", None)

        real_import = __import__

        def _fake_import(name, globals=None, locals=None, fromlist=(), level=0):
            if name == "sounddevice":
                raise OSError("PortAudio library not found")
            return real_import(name, globals, locals, fromlist, level)

        sys.modules.pop("agent", None)
        with _patch.dict(sys.modules, stubs), _patch.object(sys, "platform", "linux"), _patch(
            "builtins.__import__", side_effect=_fake_import
        ):
            import agent  # noqa: PLC0415

        self.assertIsNone(agent.sd)
        outputs: list[str] = []
        agent.voice_listener_worker(on_output=outputs.append)
        self.assertTrue(any("portaudio" in msg.lower() for msg in outputs))

    def test_text_input_worker_quits_on_q(self) -> None:
        agent = _load_agent_for_platform("linux")
        agent.stop_event.clear()
        while not agent.command_queue.empty():
            agent.command_queue.get_nowait()

        with patch("builtins.input", return_value="q"):
            agent.text_input_worker()

        self.assertTrue(agent.stop_event.is_set())
        self.assertEqual(agent.command_queue.get_nowait(), "q")

    def test_main_launches_gui_by_default_and_cli_with_flag(self) -> None:
        agent = _load_agent_for_platform("linux")
        fake_gui = types.ModuleType("gui")
        fake_gui.main = MagicMock()

        with patch.dict(sys.modules, {"gui": fake_gui}), patch.object(
            agent, "_can_launch_gui", return_value=True
        ), patch.object(agent, "run_cli") as mock_cli:
            agent.main([])
            fake_gui.main.assert_called_once()
            mock_cli.assert_not_called()

            agent.main(["--cli"])
            mock_cli.assert_called_once()

    def test_reload_config_updates_runtime_settings(self) -> None:
        import os  # noqa: PLC0415
        import tempfile  # noqa: PLC0415
        from pathlib import Path  # noqa: PLC0415

        agent = _load_agent_for_platform("linux")
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "config.json"
            cfg_path.write_text(
                '{"llm": {"model": "mistral:7b"}, "browser": {"debug_port": 9666}}',
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"DAIS_CONFIG": str(cfg_path)}):
                updated = agent.reload_config()
        self.assertEqual(updated["llm"]["model"], "mistral:7b")
        self.assertEqual(agent.DEBUG_PORT, 9666)
        self.assertEqual(agent.CDP_URL, "http://localhost:9666")

    def test_get_edge_context_fails_fast_when_edge_exits_without_cdp(self) -> None:
        agent = _load_agent_for_platform("linux")
        fake_proc = MagicMock()
        fake_proc.poll.return_value = 0

        with patch.object(agent, "is_cdp_ready", return_value=False), patch.object(
            agent, "EDGE_EXE", "/usr/bin/microsoft-edge"
        ), patch("os.path.exists", return_value=True), patch(
            "subprocess.Popen", return_value=fake_proc
        ), patch("time.sleep") as mock_sleep:
            with self.assertRaises(RuntimeError):
                agent.get_edge_context()
        # Should fail immediately on process exit instead of polling 30 times
        self.assertLessEqual(mock_sleep.call_count, 1)

    def test_open_website_falls_back_to_default_browser_when_cdp_unavailable(self) -> None:
        agent = _load_agent_for_platform("linux")
        with patch.object(
            agent, "get_or_open_tab", side_effect=RuntimeError("no cdp")
        ), patch.object(agent.webbrowser, "open", return_value=True) as mock_open:
            res = agent.open_website("example.com")
        mock_open.assert_called_once_with("https://example.com")
        self.assertIn("default browser", res.lower())

    def test_set_tts_enabled_and_list_voices(self) -> None:
        import os  # noqa: PLC0415
        import tempfile  # noqa: PLC0415
        from pathlib import Path  # noqa: PLC0415

        agent = _load_agent_for_platform("linux")
        voice = MagicMock()
        voice.id = "en-us"
        voice.name = "English (US)"
        agent.pyttsx3.init.return_value.getProperty.return_value = [voice]

        self.assertEqual(agent.list_tts_voices(), [("en-us", "English (US)")])

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "config.json"
            with patch.dict(os.environ, {"DAIS_CONFIG": str(cfg_path)}):
                res_off = agent.set_tts_enabled(False)
                self.assertIn("disabled", res_off)
                self.assertFalse(agent._config["tts"]["enabled"])

                res_on = agent.set_tts_enabled(True)
                self.assertIn("enabled", res_on)
                self.assertTrue(agent._config["tts"]["enabled"])

    def test_clean_text_for_tts_strips_markdown_and_urls(self) -> None:
        agent = _load_agent_for_platform("linux")
        raw = (
            "## **Top Results**\n"
            "- **Python**: See [docs](https://docs.python.org/3/) and `print('hi')`\n"
            "* *Note*: Visit https://example.com/path"
        )
        cleaned = agent.clean_text_for_tts(raw)
        self.assertNotIn("*", cleaned)
        self.assertNotIn("#", cleaned)
        self.assertNotIn("`", cleaned)
        self.assertNotIn("https://", cleaned)
        self.assertIn("Top Results", cleaned)
        self.assertIn("Python: See docs", cleaned)
        self.assertIn("example.com", cleaned)

    def test_speak_prefers_piper_and_falls_back_to_pyttsx3(self) -> None:
        agent = _load_agent_for_platform("linux")
        engine = MagicMock()
        agent.pyttsx3.init.return_value = engine
        agent._config["tts"]["enabled"] = True
        agent._config["tts"]["engine"] = "auto"

        with patch.object(agent, "_speak_with_piper", return_value=True) as mock_piper:
            agent.speak("**Hello** world", blocking=True)
            mock_piper.assert_called_once_with("Hello world")
            engine.say.assert_not_called()

        with patch.object(agent, "_speak_with_piper", return_value=False):
            agent.speak("**Fallback** text", blocking=True)
            engine.say.assert_called_once_with("Fallback text")

    def test_stop_speaking_stops_audio_and_pyttsx3(self) -> None:
        agent = _load_agent_for_platform("linux")
        engine = MagicMock()
        agent._tts_engine = engine
        agent.sd.stop = MagicMock()

        res = agent.stop_speaking()
        self.assertEqual(res, "Stopped speaking.")
        self.assertTrue(agent._tts_stop_event.is_set())
        agent.sd.stop.assert_called_once()
        engine.stop.assert_called_once()

    def test_speak_non_blocking_returns_immediately_for_voice_listener(self) -> None:
        agent = _load_agent_for_platform("linux")
        agent._config["tts"]["enabled"] = True
        with patch.object(agent, "_speak_sync") as mock_sync:
            agent.speak("Long response text")
            if agent._tts_thread is not None:
                agent._tts_thread.join(timeout=1.0)
        mock_sync.assert_called_once_with("Long response text")

    def test_speak_respects_enabled_flag_and_handles_errors(self) -> None:
        agent = _load_agent_for_platform("linux")
        engine = MagicMock()
        agent.pyttsx3.init.return_value = engine

        agent._config["tts"]["enabled"] = False
        agent.speak("Hello")
        engine.say.assert_not_called()

        agent._config["tts"]["enabled"] = True
        agent.speak("Hello there")
        engine.say.assert_called_once_with("Hello there")
        engine.runAndWait.assert_called_once()

        # Runtime TTS failure should not raise
        engine.runAndWait.side_effect = RuntimeError("espeak missing")
        agent.speak("Still safe")

    def test_web_search_parses_results_and_handles_error(self) -> None:
        agent = _load_agent_for_platform("linux")
        sample_html = (
            '<html><body><table>'
            '<tr><td><a class="result-link" href="https://python.org">Python.org</a></td></tr>'
            '<tr><td class="result-snippet">Welcome to Python</td></tr>'
            '</table></body></html>'
        )
        with patch.object(agent, "_http_get_text", return_value=sample_html):
            res = agent.web_search("python")
        self.assertIn("1. Python.org (https://python.org)", res)
        self.assertIn("Welcome to Python", res)

        with patch.object(agent, "_http_get_text", side_effect=OSError("network down")):
            err = agent.web_search("python")
        self.assertIn("Web search failed", err)

    def test_fetch_webpage_extracts_text_and_validates_scheme(self) -> None:
        agent = _load_agent_for_platform("linux")
        sample_html = (
            "<html><head><script>var x=1;</script><style>body{}</style></head>"
            "<body><h1>Hello</h1><p>World   text</p></body></html>"
        )
        with patch.object(agent, "_http_get_text", return_value=sample_html):
            text = agent.fetch_webpage("example.com")
        self.assertEqual(text, "Hello World text")

        bad = agent.fetch_webpage("file:///etc/passwd")
        self.assertIn("Unsupported URL scheme", bad)

    def test_run_command_loop_stays_offline_when_unreachable(self) -> None:
        agent = _load_agent_for_platform("linux")
        agent.stop_event.clear()
        agent.llm_online.clear()
        while not agent.command_queue.empty():
            agent.command_queue.get_nowait()

        statuses: list[str] = []
        outputs: list[str] = []
        agent.command_queue.put("open youtube")
        agent.command_queue.put("q")

        with patch.object(
            agent, "check_llm_health", return_value=(False, "connection refused")
        ), patch.object(agent, "process_instruction") as mock_process:
            agent.run_command_loop(on_status=statuses.append, on_output=outputs.append)

        mock_process.assert_not_called()
        self.assertFalse(agent.llm_online.is_set())
        self.assertEqual(set(statuses), {"offline"})
        self.assertTrue(any("offline" in msg.lower() for msg in outputs))

    def test_run_command_loop_recovers_on_health_check_request(self) -> None:
        agent = _load_agent_for_platform("linux")
        agent.stop_event.clear()
        agent.llm_online.clear()
        while not agent.command_queue.empty():
            agent.command_queue.get_nowait()

        statuses: list[str] = []
        outputs: list[str] = []
        health_results = iter([(False, "down"), (True, "")])

        def _fake_health() -> tuple[bool, str]:
            try:
                return next(health_results)
            except StopIteration:
                return True, ""

        def _fake_process(cmd: str, on_output=None) -> None:
            if on_output:
                on_output(f"ran:{cmd}")
            agent.stop_event.set()

        agent.command_queue.put("hello")
        with patch.object(
            agent, "check_llm_health", side_effect=_fake_health
        ), patch.object(agent, "process_instruction", side_effect=_fake_process):
            agent.run_command_loop(on_status=statuses.append, on_output=outputs.append)

        self.assertTrue(agent.llm_online.is_set())
        self.assertEqual(statuses[0], "offline")
        self.assertIn("busy", statuses)
        self.assertIn("ran:hello", outputs)


if __name__ == "__main__":
    unittest.main()
