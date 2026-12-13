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


if __name__ == "__main__":
    unittest.main()
