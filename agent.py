import ipaddress
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from collections import deque
from collections.abc import Callable
from html.parser import HTMLParser
from typing import Any

import numpy as np
import pyttsx3
import torch

try:
    import sounddevice as sd
except OSError:
    sd = None  # PortAudio system library missing; voice input disabled until installed
from faster_whisper import WhisperModel
from openai import OpenAI
from openai.types.chat import ChatCompletionToolParam
from playwright.sync_api import BrowserContext, Page, Playwright, sync_playwright
from silero_vad import load_silero_vad

import dais_config
import dais_logging
import web_server

IS_WINDOWS = sys.platform == "win32"

if IS_WINDOWS:
    import pyautogui
    from pycaw.pycaw import AudioUtilities


def _default_edge_exe() -> str:
    if IS_WINDOWS:
        return shutil.which("msedge") or next(
            (
                p
                for p in (
                    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
                )
                if os.path.exists(p)
            ),
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        )
    return (
        shutil.which("microsoft-edge")
        or shutil.which("microsoft-edge-stable")
        or "/usr/bin/microsoft-edge"
    )


def _default_user_data_dir() -> str:
    if IS_WINDOWS:
        return os.path.join(
            os.environ.get("LOCALAPPDATA", os.path.expanduser("~")),
            "Microsoft",
            "Edge",
            "User Data",
        )
    return os.path.expanduser("~/.config/microsoft-edge")


_config = dais_config.load_config()
logger = dais_logging.setup_logging(_config["logging"]["level"])

# --- EDGE CONFIGURATION ---
EDGE_EXE = _config["browser"]["executable"] or _default_edge_exe()
USER_DATA_DIR = (
    os.path.expanduser(_config["browser"]["user_data_dir"])
    if _config["browser"]["user_data_dir"]
    else _default_user_data_dir()
)
PROFILE_DIR = _config["browser"]["profile_dir"]
DEBUG_PORT = int(_config["browser"]["debug_port"])
CDP_URL = f"http://localhost:{DEBUG_PORT}"

command_queue: queue.Queue[str] = queue.Queue()
agent_busy = threading.Event()
stop_event = threading.Event()
llm_online = threading.Event()
health_check_requested = threading.Event()

# Lazy-initialized runtime singletons (loaded on demand / in main)
_vad_model: Any = None
_stt_model: WhisperModel | None = None
_pw: Playwright | None = None
_tts_engine: Any = None
_piper_voice: Any = None
_tts_lock = threading.Lock()
_tts_stop_event = threading.Event()
_tts_thread: threading.Thread | None = None
# Bumped by every stop_speaking()/speak() interrupt. Threads capture their
# generation at spawn so a stale thread aborts even when the stop event gets
# cleared by a newer speak() before the stale thread re-checks it.
_tts_generation = 0
# Serializes reload_config() so concurrent settings writers (GUI, web server)
# cannot interleave a torn config rebind.
_config_lock = threading.RLock()

# Catch "Hey Sack" and common phonetic STT variants ("hey sac", "hey zach", "hey sag")
WAKE_PATTERN = dais_config.safe_wake_pattern(_config["voice"]["wake_pattern"], logger)


def _get_vad_model() -> Any:
    global _vad_model
    if _vad_model is None:
        # Load lightweight ~2 MB ONNX Silero VAD model
        _vad_model = load_silero_vad(onnx=True)
    return _vad_model


def _get_stt_model() -> WhisperModel:
    global _stt_model
    if _stt_model is None:
        whisper_cfg = _config["whisper"]
        logger.info("Loading Whisper STT model (%s)...", whisper_cfg["model"])
        _stt_model = WhisperModel(
            whisper_cfg["model"],
            device=whisper_cfg["device"],
            compute_type=whisper_cfg["compute_type"],
            local_files_only=bool(whisper_cfg["local_files_only"]),
        )
    return _stt_model


def _get_playwright() -> Playwright:
    global _pw
    if _pw is None:
        _pw = sync_playwright().start()
    return _pw


def _get_tts_engine() -> Any:
    global _tts_engine
    if _tts_engine is None:
        tts_cfg = _config["tts"]
        engine = pyttsx3.init()
        engine.setProperty("rate", int(tts_cfg["rate"]))
        engine.setProperty("volume", float(tts_cfg["volume"]))
        if tts_cfg["voice_id"]:
            engine.setProperty("voice", tts_cfg["voice_id"])
        _tts_engine = engine
    return _tts_engine


def clean_text_for_tts(text: str) -> str:
    """Strips Markdown syntax, URLs, and extra symbols so TTS reads naturally."""
    cleaned = text.strip()
    if not cleaned:
        return ""
    # Replace markdown images/links with their readable label
    cleaned = re.sub(r"!\[([^\]]*)\]\([^)]+\)", r"\1", cleaned)
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
    # Remove fenced code block markers and inline backticks
    cleaned = re.sub(r"```[a-zA-Z0-9_-]*\n?", "", cleaned)
    cleaned = cleaned.replace("`", "")
    # Strip markdown headings, blockquotes, horizontal rules, and list bullets
    cleaned = re.sub(r"(?m)^\s{0,3}#{1,6}\s+", "", cleaned)
    cleaned = re.sub(r"(?m)^\s*>\s*", "", cleaned)
    cleaned = re.sub(r"(?m)^\s*[-*_]{3,}\s*$", "", cleaned)
    cleaned = re.sub(r"(?m)^\s*[-*+]\s+", "", cleaned)
    # Strip bold / italic / strikethrough markers
    cleaned = re.sub(r"(\*\*|__|\*|_|~~)", "", cleaned)
    # Replace bare URLs with just their domain name
    cleaned = re.sub(
        r"https?://[^\s)]+",
        lambda m: urllib.parse.urlparse(m.group(0)).netloc or "link",
        cleaned,
    )
    # Collapse excess whitespace/newlines into natural pauses
    cleaned = re.sub(r"\s*\n+\s*", ". ", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    return cleaned.strip()


def _get_piper_voice() -> Any:
    global _piper_voice
    if _piper_voice is None:
        model_path = os.path.expanduser(str(_config["tts"].get("piper_model", "")).strip())
        if not model_path or not os.path.exists(model_path):
            return None
        from piper.voice import PiperVoice  # type: ignore[import-not-found]  # noqa: PLC0415

        _piper_voice = PiperVoice.load(model_path)
    return _piper_voice


def _speak_with_piper(text: str, generation: int) -> bool:
    """Synthesizes and plays speech via Piper ONNX; returns True on success."""
    if sd is None:
        return False
    voice = _get_piper_voice()
    if voice is None:
        return False

    sample_rate = int(getattr(getattr(voice, "config", None), "sample_rate", 22050))
    volume = max(0.0, min(1.0, float(_config["tts"].get("volume", 1.0))))
    chunks: list[np.ndarray] = []

    if hasattr(voice, "synthesize_stream_raw"):
        for raw_bytes in voice.synthesize_stream_raw(text):
            if generation != _tts_generation:
                return False  # interrupted mid-synthesis
            arr = np.frombuffer(raw_bytes, dtype=np.int16).astype(np.float32) / 32768.0
            chunks.append(arr)
    else:
        for chunk in voice.synthesize(text):
            if generation != _tts_generation:
                return False  # interrupted mid-synthesis
            if hasattr(chunk, "audio_float_array"):
                chunks.append(np.asarray(chunk.audio_float_array, dtype=np.float32))
            elif hasattr(chunk, "audio_int16_array"):
                chunks.append(
                    np.asarray(chunk.audio_int16_array, dtype=np.int16).astype(np.float32) / 32768.0
                )

    if not chunks or generation != _tts_generation:
        return False
    audio = np.concatenate(chunks) * volume
    sd.play(audio, samplerate=sample_rate)
    duration = len(audio) / float(sample_rate)
    deadline = time.monotonic() + duration
    while time.monotonic() < deadline:
        if _tts_stop_event.is_set() or stop_event.is_set() or generation != _tts_generation:
            sd.stop()
            return True
        time.sleep(0.05)
    sd.wait()
    return True


def stop_speaking() -> str:
    """Immediately stops any active TTS playback (Piper or pyttsx3)."""
    global _tts_generation
    _tts_generation += 1
    _tts_stop_event.set()
    if sd is not None:
        try:
            sd.stop()
        except Exception:
            pass
    if _tts_engine is not None:
        try:
            _tts_engine.stop()
        except Exception:
            pass
    return "Stopped speaking."


def _speak_sync(cleaned: str, generation: int) -> None:
    engine_pref = str(_config["tts"].get("engine", "auto")).strip().lower()
    try:
        with _tts_lock:
            if _tts_stop_event.is_set() or stop_event.is_set() or generation != _tts_generation:
                return
            if engine_pref in ("auto", "piper"):
                try:
                    if _speak_with_piper(cleaned, generation):
                        return
                except Exception as exc:
                    logger.debug("Piper TTS unavailable (%s); falling back to pyttsx3.", exc)
                # Do not fall back to pyttsx3 when Piper was interrupted or
                # explicitly required — the stop request must win.
                if engine_pref == "piper" or generation != _tts_generation or _tts_stop_event.is_set():
                    return

            engine = _get_tts_engine()
            if _tts_stop_event.is_set() or stop_event.is_set() or generation != _tts_generation:
                return
            engine.say(cleaned)
            engine.runAndWait()
    except Exception:
        # Gracefully ignore TTS backend errors (e.g., missing espeak-ng on Linux)
        pass


def _tts_playback_active() -> bool:
    """True while an asynchronous TTS utterance is still playing."""
    thread = _tts_thread
    return thread is not None and thread.is_alive()


def speak(text: str, blocking: bool = False) -> None:
    """Speaks cleaned text aloud asynchronously (or synchronously when blocking=True)."""
    global _tts_thread, _tts_generation
    if not _config["tts"]["enabled"]:
        return
    cleaned = clean_text_for_tts(text)
    if not cleaned:
        return

    stop_speaking()
    _tts_stop_event.clear()
    generation = _tts_generation

    if blocking:
        _speak_sync(cleaned, generation)
        return

    _tts_thread = threading.Thread(target=_speak_sync, args=(cleaned, generation), daemon=True)
    _tts_thread.start()


def list_tts_voices() -> list[tuple[str, str]]:
    """Returns available (voice_id, display_name) pairs from the local TTS engine."""
    try:
        engine = pyttsx3.init()
        voices = engine.getProperty("voices") or []
        return [(str(v.id), str(getattr(v, "name", v.id))) for v in voices]
    except Exception:
        return []


def set_tts_enabled(enabled: bool) -> str:
    """Dynamically enables or disables TTS talk-back and persists the setting."""
    _config["tts"]["enabled"] = bool(enabled)
    dais_config.save_config(_config)
    state = "enabled" if _config["tts"]["enabled"] else "disabled"
    logger.info("TTS talk-back %s.", state)
    return f"TTS talk-back {state}."


def get_speech_prob(mono_chunk: np.ndarray, sample_rate: int = 16000) -> float:
    return float(_get_vad_model()(torch.from_numpy(mono_chunk), sample_rate).item())

def play_chime() -> None:
    """Plays a soft, non-blocking 880 Hz confirmation tone."""
    if sd is None:
        return
    t = np.linspace(0, 0.12, int(16000 * 0.12), endpoint=False)
    tone = (0.15 * np.sin(2 * np.pi * 880 * t)).astype(np.float32)
    sd.play(tone, samplerate=16000)


def record_utterance(
    stream: Any,
    silence_timeout: float | None = None,
    max_seconds: float | None = None,
    wait_for_speech_timeout: float | None = None,
) -> np.ndarray | None:
    """
    Waits for speech onset via Silero VAD, keeps a 0.5s pre-roll buffer so the first
    syllable isn't clipped, and records until silence_timeout seconds of trailing silence.
    """
    voice_cfg = _config["voice"]
    sample_rate = int(voice_cfg["sample_rate"])
    silence_timeout = float(
        voice_cfg["silence_timeout"] if silence_timeout is None else silence_timeout
    )
    max_seconds = float(voice_cfg["max_seconds"] if max_seconds is None else max_seconds)
    start_threshold = float(voice_cfg["start_threshold"])
    continue_threshold = float(voice_cfg["continue_threshold"])
    chunk_size = 512  # 32 ms window required by Silero VAD at 16 kHz
    pre_roll_chunks = int(0.5 * sample_rate / chunk_size)  # ~15 chunks (0.48s)

    _get_vad_model().reset_states()
    pre_buffer: deque[np.ndarray] = deque(maxlen=pre_roll_chunks)
    recorded: list[np.ndarray] = []

    speech_started = False
    start_time = time.monotonic()
    speech_start_time = start_time
    last_speech_time = start_time

    while not stop_event.is_set():
        audio_chunk, _ = stream.read(chunk_size)
        mono = audio_chunk.flatten()  # float32 mono array of shape (512,)
        speech_prob = get_speech_prob(mono, sample_rate)
        now = time.monotonic()

        if not speech_started:
            pre_buffer.append(mono)
            if speech_prob >= start_threshold:
                speech_started = True
                speech_start_time = now
                last_speech_time = now
                recorded.extend(pre_buffer)
            elif (
                wait_for_speech_timeout is not None
                and (now - start_time) >= wait_for_speech_timeout
            ):
                return None
        else:
            recorded.append(mono)
            if speech_prob >= continue_threshold:  # Hysteresis threshold prevents mid-word dropouts
                last_speech_time = now
            elif (now - last_speech_time) >= silence_timeout:
                break

            if (now - speech_start_time) >= max_seconds:
                break

    if stop_event.is_set() or not recorded:
        return None
    return np.concatenate(recorded)


def transcribe_audio(audio: np.ndarray) -> str:
    whisper_cfg = _config["whisper"]
    segments, _ = _get_stt_model().transcribe(
        audio,
        beam_size=int(whisper_cfg["beam_size"]),
        initial_prompt=whisper_cfg["initial_prompt"],
    )
    return " ".join(seg.text for seg in segments).strip()


def is_cdp_ready(url: str | None = None) -> bool:
    # Resolve CDP_URL at call time: default arguments bind at function
    # definition time, so a fixed default would keep probing the stale debug
    # port after reload_config() rebinds CDP_URL.
    try:
        with urllib.request.urlopen(f"{url or CDP_URL}/json/version", timeout=1) as resp:
            return resp.status == 200
    except Exception:
        return False


def get_edge_context() -> BrowserContext:
    """Connects to an already-running Edge instance, or launches it with our profile."""
    if not is_cdp_ready():
        if not EDGE_EXE or not os.path.exists(EDGE_EXE):
            raise RuntimeError(
                f"Microsoft Edge executable not found at '{EDGE_EXE}'. "
                "Install Microsoft Edge or ensure it is on PATH."
            )
        logger.info("Edge not running on debug port. Launching Edge...")
        proc = subprocess.Popen(
            [
                EDGE_EXE,
                f"--remote-debugging-port={DEBUG_PORT}",
                f"--user-data-dir={USER_DATA_DIR}",
                f"--profile-directory={PROFILE_DIR}",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=not IS_WINDOWS,
        )
        # Poll until Edge's CDP endpoint is ready (up to 15 seconds)
        for _ in range(30):
            if is_cdp_ready():
                break
            if proc.poll() is not None and not is_cdp_ready():
                raise RuntimeError(
                    f"Edge exited without opening debug port {DEBUG_PORT} "
                    "(an existing Edge instance may already be running without CDP)."
                )
            time.sleep(0.5)
        else:
            raise RuntimeError(f"Edge failed to open debug port {DEBUG_PORT} in time.")

    browser = _get_playwright().chromium.connect_over_cdp(CDP_URL)
    return browser.contexts[0]


def get_or_open_tab(domain_keyword: str) -> Page:
    """Finds an open tab matching domain_keyword (e.g., 'youtube.com'), or opens a new tab."""
    context = get_edge_context()
    keyword = domain_keyword.lower()

    for existing_page in context.pages:
        if keyword in existing_page.url.lower():
            existing_page.bring_to_front()
            return existing_page

    # Reuse an empty new-tab page if one is sitting idle, otherwise create a new tab
    for existing_page in context.pages:
        if existing_page.url in ("about:blank", "edge://newtab/"):
            existing_page.bring_to_front()
            return existing_page

    new_page = context.new_page()
    new_page.bring_to_front()
    return new_page


# --- DEFINE TOOLS (OS + BROWSER) ---


def play_youtube(query: str) -> str:
    """Searches YouTube for a song or video and plays the first result."""
    page = get_or_open_tab("youtube.com")
    encoded = urllib.parse.quote(query)
    page.goto(f"https://www.youtube.com/results?search_query={encoded}")
    page.wait_for_selector("ytd-video-renderer a#video-title", timeout=20000)
    page.locator("ytd-video-renderer a#video-title").first.click()
    return f"Playing '{query}' on YouTube."


def open_website(url: str) -> str:
    """Opens a specific website URL in Edge, reusing an existing matching tab if present."""
    if "://" not in url:
        url = "https://" + url
    parsed_url = urllib.parse.urlparse(url)
    if parsed_url.scheme not in ("http", "https"):
        return f"Unsupported URL scheme '{parsed_url.scheme}'. Only http and https are allowed."
    domain = parsed_url.netloc.removeprefix("www.")
    try:
        page = get_or_open_tab(domain)
        if page.url.rstrip("/") != url.rstrip("/"):
            page.goto(url)
        return f"Opened {url}."
    except RuntimeError as exc:
        logger.warning("CDP unavailable (%s); falling back to system default browser.", exc)
        webbrowser.open(url)
        return f"Opened {url} in default browser."


def open_desktop_app(app_name: str) -> str:
    """Launches a local desktop application or program (never use for websites or URLs)."""
    target = app_name.strip()
    try:
        if IS_WINDOWS:
            # Resolve via PATH first; otherwise hand the plain name to
            # ShellExecute (os.startfile), which also covers App Paths
            # registrations and file associations. Neither path involves a
            # shell, so names containing quotes or metacharacters cannot
            # break out into command injection.
            exe = shutil.which(target) or shutil.which(target.lower())
            if exe:
                subprocess.Popen([exe])
            else:
                os.startfile(target)  # type: ignore[attr-defined]
        else:
            # On Linux, pass an argument list (no shell=True) and detach the session
            exe = shutil.which(target) or shutil.which(target.lower())
            if not exe:
                return f"Could not find executable '{app_name}' in PATH."
            subprocess.Popen(
                [exe],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        return f"Launched {app_name}."
    except Exception as e:
        return f"Failed to open {app_name}: {e}"
    
def set_system_volume(level: int) -> str:
    """Sets master system volume percentage between 0 and 100."""
    clamped = max(0, min(100, int(level)))
    if IS_WINDOWS:
        device = AudioUtilities.GetSpeakers()
        if device is None:
            return "No active audio output device found."
        device.EndpointVolume.SetMasterVolumeLevelScalar(clamped / 100.0, None)  # type: ignore[union-attr]
    else:
        # Works on both PulseAudio and PipeWire (pipewire-pulse) in Ubuntu
        try:
            subprocess.run(
                ["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{clamped}%"],
                check=True,
            )
        except FileNotFoundError:
            return "Could not set volume: 'pactl' is not installed."
        except subprocess.CalledProcessError as e:
            return f"Failed to set system volume: {e}"
    return f"System volume set to {clamped}%."


def media_control(action: str) -> str:
    """Controls media playback: 'playpause', 'next', 'prev', or 'mute'."""
    act = action.lower()
    if IS_WINDOWS:
        key_map = {
            "playpause": "playpause",
            "pause": "playpause",
            "play": "playpause",
            "next": "nexttrack",
            "prev": "prevtrack",
            "mute": "volumemute",
        }
        key = key_map.get(act)
        if not key:
            return f"Unknown media action: {action}"
        pyautogui.press(key)
    else:
        cmd_map = {
            "mute": ["pactl", "set-sink-mute", "@DEFAULT_SINK@", "toggle"],
            "playpause": ["playerctl", "play-pause"],
            "play": ["playerctl", "play-pause"],
            "pause": ["playerctl", "play-pause"],
            "next": ["playerctl", "next"],
            "prev": ["playerctl", "previous"],
        }
        cmd = cmd_map.get(act)
        if not cmd:
            return f"Unknown media action: {action}"
        try:
            subprocess.run(cmd, check=True)
        except FileNotFoundError:
            return f"Could not execute media action '{action}': '{cmd[0]}' is not installed."
        except subprocess.CalledProcessError as e:
            return f"Failed to execute media action '{action}': {e}"
    return f"Executed media action: {action}"

class _HTMLTextExtractor(HTMLParser):
    """Extracts visible text from HTML while skipping script/style blocks."""

    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in ("script", "style", "noscript"):
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in ("script", "style", "noscript") and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            text = data.strip()
            if text:
                self._parts.append(text)

    def get_text(self) -> str:
        return re.sub(r"\s+", " ", " ".join(self._parts)).strip()


class _DuckDuckGoLiteParser(HTMLParser):
    """Parses result links and snippets from DuckDuckGo Lite HTML."""

    def __init__(self) -> None:
        super().__init__()
        self.results: list[tuple[str, str, str]] = []
        self._in_link = False
        self._in_snippet = False
        self._current_href = ""
        self._current_title: list[str] = []
        self._current_snippet: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        cls = attr_map.get("class") or ""
        if tag == "a" and "result-link" in cls:
            self._in_link = True
            self._current_href = attr_map.get("href") or ""
            self._current_title = []
        elif tag == "td" and "result-snippet" in cls:
            self._in_snippet = True
            self._current_snippet = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._in_link:
            self._in_link = False
            title = re.sub(r"\s+", " ", "".join(self._current_title)).strip()
            if title and self._current_href:
                self.results.append((title, self._current_href, ""))
        elif tag == "td" and self._in_snippet:
            self._in_snippet = False
            snippet = re.sub(r"\s+", " ", "".join(self._current_snippet)).strip()
            if self.results and snippet:
                title, href, _ = self.results[-1]
                self.results[-1] = (title, href, snippet)

    def handle_data(self, data: str) -> None:
        if self._in_link:
            self._current_title.append(data)
        elif self._in_snippet:
            self._current_snippet.append(data)


MAX_FETCH_CHUNK_SIZE = 64 * 1024


def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True for loopback, link-local (incl. cloud metadata), private, and other non-public addresses."""
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def _check_fetch_url_allowed(url: str) -> None:
    """Rejects URLs pointing at internal networks unless explicitly allowed in config.

    Guards against prompt-injection-driven SSRF (e.g. fetched page content
    instructing the LLM to request localhost, cloud metadata, or LAN hosts).
    """
    web_cfg = _config["web"]
    if web_cfg.get("allow_private_networks", False):
        return
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").strip("[]")
    if not host:
        raise ValueError("Blocked fetch: URL has no host.")
    if host.lower() == "localhost":
        raise ValueError(f"Blocked fetch to internal address '{host}'.")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        if _is_blocked_ip(ip):
            raise ValueError(f"Blocked fetch to internal address '{host}'.")
        return
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise ValueError(f"Cannot resolve host '{host}': {exc}") from exc
    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            continue
        if _is_blocked_ip(ip):
            raise ValueError(f"Blocked fetch to internal address '{host}' ({addr}).")


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Validates HTTP redirect targets against the SSRF guard before following."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urllib.parse.urlparse(newurl)
        if parsed.scheme not in ("http", "https"):
            raise ValueError(f"Blocked redirect to unsupported scheme '{parsed.scheme}'.")
        _check_fetch_url_allowed(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _http_get_text(url: str) -> str:
    _check_fetch_url_allowed(url)
    web_cfg = _config["web"]
    max_bytes = int(web_cfg.get("max_fetch_bytes", MAX_FETCH_CHUNK_SIZE))
    req = urllib.request.Request(
        url,
        headers={"User-Agent": web_cfg["user_agent"]},
    )
    opener = urllib.request.build_opener(_SafeRedirectHandler)
    with opener.open(req, timeout=float(web_cfg["timeout"])) as resp:
        charset = resp.headers.get_content_charset() or "utf-8"
        chunks: list[bytes] = []
        received = 0
        while True:
            chunk = resp.read(MAX_FETCH_CHUNK_SIZE)
            if not chunk:
                break
            chunks.append(chunk)
            received += len(chunk)
            if received >= max_bytes:
                break
        return b"".join(chunks)[:max_bytes].decode(charset, errors="replace")


def web_search(query: str, max_results: int | None = None) -> str:
    """Searches the web via DuckDuckGo Lite and returns top result titles, URLs, and snippets."""
    limit = int(
        _config["web"]["max_search_results"] if max_results is None else max_results
    )
    encoded = urllib.parse.quote_plus(query.strip())
    if not encoded:
        return "Search query cannot be empty."
    try:
        html_body = _http_get_text(f"https://lite.duckduckgo.com/lite/?q={encoded}")
    except Exception as exc:
        return f"Web search failed: {exc}"

    parser = _DuckDuckGoLiteParser()
    parser.feed(html_body)
    if not parser.results:
        return f"No web results found for '{query}'."

    lines: list[str] = []
    for idx, (title, href, snippet) in enumerate(parser.results[:limit], 1):
        entry = f"{idx}. {title} ({href})"
        if snippet:
            entry += f" — {snippet}"
        lines.append(entry)
    return "\n".join(lines)


def fetch_webpage(url: str, max_chars: int | None = None) -> str:
    """Fetches a webpage and returns its readable plain text."""
    target = url.strip()
    if not target:
        return "URL cannot be empty."
    parsed = urllib.parse.urlparse(target)
    if not parsed.scheme:
        target = "https://" + target
        parsed = urllib.parse.urlparse(target)
    if parsed.scheme not in ("http", "https"):
        return f"Unsupported URL scheme: {parsed.scheme}"

    limit = int(_config["web"]["max_fetch_chars"] if max_chars is None else max_chars)
    try:
        html_body = _http_get_text(target)
    except Exception as exc:
        return f"Failed to fetch '{target}': {exc}"

    extractor = _HTMLTextExtractor()
    extractor.feed(html_body)
    text = extractor.get_text()
    if not text:
        return f"No readable text found at {target}."
    if len(text) > limit:
        return text[:limit].rstrip() + "..."
    return text


AVAILABLE_TOOLS = {
    "play_youtube": play_youtube,
    "open_website": open_website,
    "open_desktop_app": open_desktop_app,
    "set_system_volume": set_system_volume,
    "media_control": media_control,
    "web_search": web_search,
    "fetch_webpage": fetch_webpage,
    "set_tts_enabled": set_tts_enabled,
    "stop_speaking": stop_speaking,
}

# --- VOICE RECORDING & TRANSCRIPTION ---



# --- LLM PLANNER & EXECUTOR ---

SYSTEM_PROMPT = _config["llm"]["system_prompt"]

client = OpenAI(
    base_url=_config["llm"]["base_url"],
    # OpenAI-compatible local servers (vLLM, llama.cpp, LM Studio) ignore the
    # key value, but the client library rejects an empty string outright.
    api_key=_config["llm"]["api_key"] or "not-needed",
    timeout=float(_config["llm"]["timeout"]),
)

TOOLS_SCHEMA: list[ChatCompletionToolParam] = [
    {
        "type": "function",
        "function": {
            "name": "play_youtube",
            "description": "Opens YouTube in the browser, searches for a song or video, and plays the first result.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Song or video search query"}
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_website",
            "description": "Opens a specific website URL in Edge.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Website URL to open"}
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_desktop_app",
            "description": "Launches a local desktop executable or program (e.g., notepad, calculator, spotify, vlc). Never use for websites or URLs.",
            "parameters": {
                "type": "object",
                "properties": {
                    "app_name": {
                        "type": "string",
                        "description": "Local desktop application or executable name",
                    }
                },
                "required": ["app_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_system_volume",
            "description": "Sets system master volume percentage between 0 and 100.",
            "parameters": {
                "type": "object",
                "properties": {
                    "level": {"type": "integer", "description": "Volume percentage (0-100)"}
                },
                "required": ["level"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "media_control",
            "description": "Controls media playback: 'playpause', 'next', 'prev', or 'mute'.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["playpause", "next", "prev", "mute"]}
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Searches the web and returns top result titles, URLs, and snippets.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Web search query"},
                    "max_results": {"type": "integer", "description": "Maximum number of results"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_webpage",
            "description": "Fetches a webpage URL and returns its readable plain text.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "HTTP or HTTPS webpage URL"},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_tts_enabled",
            "description": "Enables or disables spoken TTS talk-back responses.",
            "parameters": {
                "type": "object",
                "properties": {
                    "enabled": {"type": "boolean", "description": "True to enable TTS, False to disable"},
                },
                "required": ["enabled"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "stop_speaking",
            "description": "Immediately stops any ongoing TTS speech output.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]


def check_llm_health(timeout: float | None = None) -> tuple[bool, str]:
    """Checks whether the configured OpenAI-compatible LLM endpoint is responding."""
    llm_cfg = _config["llm"]
    base_url = str(llm_cfg["base_url"]).rstrip("/")
    check_timeout = float(
        llm_cfg.get("health_check_timeout", 2.0) if timeout is None else timeout
    )
    headers: dict[str, str] = {}
    if llm_cfg.get("api_key"):
        headers["Authorization"] = f"Bearer {llm_cfg['api_key']}"
    req = urllib.request.Request(f"{base_url}/models", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=check_timeout) as resp:
            if 200 <= resp.status < 300:
                return True, ""
            return False, f"HTTP {resp.status}"
    except Exception as exc:
        return False, str(exc)


def refresh_llm_health(
    on_status: Callable[[str], None] | None = None,
    on_output: Callable[[str], None] | None = None,
    *,
    announce: bool = True,
) -> tuple[bool, str]:
    """Checks LLM reachability, updates llm_online, and notifies status/output."""
    healthy, reason = check_llm_health()
    base_url = _config["llm"]["base_url"]
    if healthy:
        was_offline = not llm_online.is_set()
        llm_online.set()
        if on_status is not None:
            on_status("standby")
        if announce and was_offline and on_output is not None:
            on_output(f"✅ LLM server reachable ({base_url}). DAIS is ready.")
        return True, ""

    llm_online.clear()
    logger.warning("LLM server unreachable (%s): %s", base_url, reason)
    if on_status is not None:
        on_status("offline")
    if announce and on_output is not None:
        on_output(f"⚠️ LLM server is unreachable ({base_url}): {reason} — DAIS is offline.")
    return False, reason


def process_instruction(
    user_input: str,
    on_output: Callable[[str], None] | None = None,
) -> None:
    if not user_input:
        return

    emit = on_output or print
    llm_cfg = _config["llm"]

    healthy, reason = check_llm_health()
    if not healthy:
        llm_online.clear()
        logger.warning("LLM server unreachable (%s): %s", llm_cfg["base_url"], reason)
        emit(f"⚠️ LLM server is unreachable ({llm_cfg['base_url']}): {reason}")
        speak("LLM server is unreachable.")
        return
    llm_online.set()

    logger.info("Processing instruction: %s", user_input)

    max_steps = max(1, int(llm_cfg.get("max_tool_steps", 5)))
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_input},
    ]
    last_tool_result = ""

    for _ in range(max_steps):
        response = client.chat.completions.create(
            model=llm_cfg["model"],
            messages=messages,
            tools=TOOLS_SCHEMA,
            reasoning_effort=llm_cfg["reasoning_effort"],
        )

        if not response.choices:
            emit("⚠️ LLM server returned an empty response (no choices).")
            speak("The LLM server returned an empty response.")
            return

        msg = response.choices[0].message
        if not msg.tool_calls:
            reply = (msg.content or "").strip()
            emit(f"🤖 Assistant: {reply}")
            speak(reply)
            return

        messages.append(
            {
                "role": "assistant",
                "content": msg.content or "",
                "tool_calls": [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {
                            "name": call.function.name,
                            "arguments": call.function.arguments,
                        },
                    }
                    for call in msg.tool_calls
                    if call.type == "function"
                ],
            }
        )

        for idx, call in enumerate(msg.tool_calls, 1):
            if call.type != "function":
                continue
            func_name = call.function.name
            try:
                args = json.loads(call.function.arguments)
            except json.JSONDecodeError:
                emit(f"⚙️ Step {idx}: {func_name}(...)")
                result = (
                    f"Error: invalid JSON arguments for {func_name}: "
                    f"{call.function.arguments!r}"
                )
            else:
                emit(f"⚙️ Step {idx}: {func_name}({args})")
                try:
                    if func_name in AVAILABLE_TOOLS:
                        result = str(AVAILABLE_TOOLS[func_name](**args))
                    else:
                        result = f"Unknown tool: {func_name}"
                except Exception as exc:
                    logger.exception("Tool %s failed", func_name)
                    result = f"Error: {func_name} failed: {exc}"
            last_tool_result = result
            icon = "❌" if result.startswith(("Error:", "Unknown tool:")) else "✅"
            emit(f"   {icon} {result}")
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.id,
                    "content": result,
                }
            )

    if last_tool_result:
        speak(last_tool_result)


def voice_listener_worker(
    on_status: Callable[[str], None] | None = None,
    on_voice_command: Callable[[str], None] | None = None,
    on_output: Callable[[str], None] | None = None,
) -> None:
    """Background daemon thread that listens for 'Hey Sack' and pushes commands to the queue."""
    emit = on_output or print
    notify_status = on_status or (lambda _status: None)

    if sd is None:
        emit(
            "⚠️ Voice input disabled: PortAudio library not found "
            "(on Ubuntu/Debian run: sudo apt install -y libportaudio2)."
        )
        if llm_online.is_set():
            notify_status("standby")
        return

    voice_cfg = _config["voice"]
    sample_rate = int(voice_cfg["sample_rate"])
    min_utterance_samples = max(1, int(sample_rate * 0.25))
    silence_timeout = float(voice_cfg["silence_timeout"])
    follow_up_silence_timeout = float(voice_cfg["follow_up_silence_timeout"])
    follow_up_wait_timeout = float(voice_cfg["follow_up_wait_timeout"])

    if llm_online.is_set():
        notify_status("standby")
    with sd.InputStream(
        samplerate=sample_rate, channels=1, dtype="float32", blocksize=512
    ) as stream:
        while not stop_event.is_set():
            # Skip listening while an action is executing, TTS is playing, or LLM is offline
            if agent_busy.is_set() or _tts_playback_active() or not llm_online.is_set():
                time.sleep(0.1)
                continue

            utterance = record_utterance(stream, silence_timeout=silence_timeout)
            if (
                utterance is None
                or len(utterance) < min_utterance_samples
                or agent_busy.is_set()
            ):
                continue

            transcript = transcribe_audio(utterance)
            if not transcript:
                continue

            match = WAKE_PATTERN.match(transcript)
            if not match:
                continue

            command = transcript[match.end():].strip()
            if command:
                stop_speaking()
                play_chime()
                emit(f"\n🗣️ [Voice] {command}")
                if on_voice_command is not None:
                    on_voice_command(command)
                command_queue.put(command)
                continue

            # Two-step: user said "Hey Sack" and paused
            stop_speaking()
            play_chime()
            notify_status("listening")
            emit("\n👂 Listening for your command...")
            follow_up = record_utterance(
                stream,
                silence_timeout=follow_up_silence_timeout,
                wait_for_speech_timeout=follow_up_wait_timeout,
            )
            notify_status("standby")
            if follow_up is not None and len(follow_up) >= min_utterance_samples:
                command = transcribe_audio(follow_up)
                if command:
                    emit(f"🗣️ [Voice] {command}")
                    if on_voice_command is not None:
                        on_voice_command(command)
                    command_queue.put(command)


def text_input_worker() -> None:
    """Background daemon thread that reads typed terminal commands without blocking voice."""
    while not stop_event.is_set():
        try:
            typed = input().strip()
        except (EOFError, OSError):
            break
        if not typed:
            continue
        command_queue.put(typed)
        if typed.lower() in ("q", "quit", "exit"):
            stop_event.set()
            break

# --- MAIN LOOP ---

def start_web_server() -> web_server.DaisWebServer | None:
    """Starts the LAN web server if enabled in config."""
    ws_cfg = _config["web_server"]
    if not ws_cfg["enabled"]:
        return None
    server = web_server.DaisWebServer(
        command_queue=command_queue,
        host=ws_cfg["host"],
        port=int(ws_cfg["port"]),
        auth_token=ws_cfg["auth_token"],
        on_config_saved=lambda _cfg: reload_config(),
        voices_provider=list_tts_voices,
        on_stop_tts=stop_speaking,
    )
    server.start()
    logger.info("LAN web server listening at %s", server.lan_url)
    return server


def reload_config() -> dict[str, Any]:
    """Reloads config.json from disk and updates runtime globals/clients."""
    global _config, EDGE_EXE, USER_DATA_DIR, PROFILE_DIR, DEBUG_PORT, CDP_URL
    global WAKE_PATTERN, SYSTEM_PROMPT, client, _tts_engine, _piper_voice, _stt_model

    # Serialize config rebinds: GUI, web-server, and voice threads can all
    # trigger a reload, and a torn rebind leaves globals reading from two
    # different config generations.
    with _config_lock:
        old_whisper = dict(_config["whisper"])
        _config = dais_config.load_config()
        dais_logging.set_log_level(_config["logging"]["level"])
        logger.info("Configuration reloaded (log_level=%s).", _config["logging"]["level"])

        EDGE_EXE = _config["browser"]["executable"] or _default_edge_exe()
        USER_DATA_DIR = (
            os.path.expanduser(_config["browser"]["user_data_dir"])
            if _config["browser"]["user_data_dir"]
            else _default_user_data_dir()
        )
        PROFILE_DIR = _config["browser"]["profile_dir"]
        DEBUG_PORT = int(_config["browser"]["debug_port"])
        CDP_URL = f"http://localhost:{DEBUG_PORT}"
        WAKE_PATTERN = dais_config.safe_wake_pattern(_config["voice"]["wake_pattern"], logger)
        SYSTEM_PROMPT = _config["llm"]["system_prompt"]

        client = OpenAI(
            base_url=_config["llm"]["base_url"],
            api_key=_config["llm"]["api_key"] or "not-needed",
            timeout=float(_config["llm"]["timeout"]),
        )
        _tts_engine = None
        _piper_voice = None
        if (
            _config["whisper"]["model"] != old_whisper.get("model")
            or _config["whisper"]["device"] != old_whisper.get("device")
            or _config["whisper"]["compute_type"] != old_whisper.get("compute_type")
        ):
            _stt_model = None
        health_check_requested.set()
        return _config


def run_command_loop(
    on_status: Callable[[str], None] | None = None,
    on_output: Callable[[str], None] | None = None,
    on_quit: Callable[[], None] | None = None,
    retry_interval: float = 10.0,
) -> None:
    """Processes queued commands only while the LLM server is reachable."""
    emit = on_output or print
    notify_status = on_status or (lambda _status: None)

    health_check_requested.clear()
    refresh_llm_health(on_status=notify_status, on_output=emit, announce=True)
    last_check = time.monotonic()

    while not stop_event.is_set():
        now = time.monotonic()
        if health_check_requested.is_set():
            health_check_requested.clear()
            refresh_llm_health(on_status=notify_status, on_output=emit, announce=True)
            last_check = now
        elif not llm_online.is_set() and (now - last_check) >= retry_interval:
            # Re-check silently while offline; announce only if server comes back online
            healthy, _ = refresh_llm_health(
                on_status=notify_status, on_output=emit, announce=False
            )
            if healthy:
                emit(f"✅ LLM server reachable ({_config['llm']['base_url']}). DAIS is ready.")
            last_check = now

        try:
            cmd = command_queue.get(timeout=0.2)
        except queue.Empty:
            continue

        if cmd.lower() in ("q", "quit", "exit"):
            stop_event.set()
            if on_quit is not None:
                on_quit()
            break

        if not llm_online.is_set():
            healthy, _ = refresh_llm_health(
                on_status=notify_status, on_output=emit, announce=False
            )
            last_check = time.monotonic()
            if not healthy:
                emit("⚠️ DAIS is offline (LLM server unreachable). Request ignored.")
                continue
            emit(f"✅ LLM server reachable ({_config['llm']['base_url']}). DAIS is ready.")

        agent_busy.set()
        notify_status("busy")
        try:
            process_instruction(cmd, on_output=emit)
        except Exception as exc:
            emit(f"❌ Error: {exc}")
        finally:
            agent_busy.clear()
            if not stop_event.is_set():
                notify_status("standby" if llm_online.is_set() else "offline")


def run_cli() -> None:
    """Runs DAIS in headless terminal CLI + voice + LAN web mode."""
    dais_config.ensure_config_file()
    _get_stt_model()
    _get_vad_model()
    _get_playwright()
    lan_server = start_web_server()

    def _emit_both(text: str) -> None:
        print(text)
        if lan_server is not None:
            lan_server.add_event(text)

    print("\n=== Dual Voice ('Hey Sack') & Text Agent Ready ===")
    if lan_server is not None:
        print(f"🌐 LAN Web UI: {lan_server.lan_url}")
    print("Type any command + Enter, OR say 'Hey Sack, ...' anytime. Type 'q' to quit.\n")

    voice_thread = threading.Thread(
        target=voice_listener_worker,
        kwargs={
            "on_status": (lan_server.set_status if lan_server is not None else None),
            "on_output": _emit_both,
        },
        daemon=True,
    )
    text_thread = threading.Thread(target=text_input_worker, daemon=True)
    voice_thread.start()
    text_thread.start()

    try:
        run_command_loop(
            on_status=(lan_server.set_status if lan_server is not None else None),
            on_output=_emit_both,
        )
    except KeyboardInterrupt:
        print("\nShutting down agent...")
        stop_event.set()
    finally:
        print("Shutting down agent...")
        stop_speaking()
        if lan_server is not None:
            lan_server.stop()
        if _pw is not None:
            _pw.stop()


def _can_launch_gui() -> bool:
    if not IS_WINDOWS and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    try:
        import PySide6  # noqa: F401, PLC0415

        return True
    except ImportError:
        return False


def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else argv
    if "--cli" not in args and _can_launch_gui():
        import gui  # noqa: PLC0415

        gui.main()
        return
    run_cli()


if __name__ == "__main__":
    main()