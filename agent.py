import sys 
import os
import json
import subprocess
import time
import urllib.parse
import urllib.request
import shutil

import numpy as np
import pyautogui
import sounddevice as sd
from faster_whisper import WhisperModel
from openai import OpenAI
from openai.types.chat import ChatCompletionToolParam
from playwright.sync_api import BrowserContext, Page, sync_playwright
from pycaw.pycaw import AudioUtilities

IS_WINDOWS = sys.platform == "win32"

if IS_WINDOWS:
    from pycaw.pycaw import AudioUtilities

    EDGE_EXE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
    USER_DATA_DIR = r"C:\EdgeAgentData"
else:
    EDGE_EXE = shutil.which("microsoft-edge") or "/usr/bin/microsoft-edge"
    USER_DATA_DIR = os.path.expanduser("~/.config/microsoft-edge-agent")

# --- EDGE CONFIGURATION ---
PROFILE_DIR = "Default"
DEBUG_PORT = 9222
CDP_URL = f"http://localhost:{DEBUG_PORT}"


from collections import deque
import re
import time

import numpy as np
from silero_vad import load_silero_vad
from typing import Any
import sounddevice as sd
import torch

import queue
import threading

command_queue: queue.Queue[str] = queue.Queue()
agent_busy = threading.Event()
stop_event = threading.Event()

# Load lightweight ~2 MB ONNX Silero VAD model
# Explicit Any annotation prevents Pylance/Pyright from narrowing to SileroVADSequence
vad_model: Any = load_silero_vad(onnx=True)

# Catch "Hey Sack" and common phonetic STT variants ("hey sac", "hey zach", "hey sag")
WAKE_PATTERN = re.compile(r"^\s*(?:hey|hi|ok|okay)?\s*(?:sack|sac|zach|zack|sag|sec|seg)\b[,.\s!?]*", re.IGNORECASE)

def get_speech_prob(mono_chunk: np.ndarray, sample_rate: int = 16000) -> float:
    return float(vad_model(torch.from_numpy(mono_chunk), sample_rate).item())

def play_chime() -> None:
    """Plays a soft, non-blocking 880 Hz confirmation tone."""
    t = np.linspace(0, 0.12, int(16000 * 0.12), endpoint=False)
    tone = (0.15 * np.sin(2 * np.pi * 880 * t)).astype(np.float32)
    sd.play(tone, samplerate=16000)


def record_utterance(
    stream: sd.InputStream,
    silence_timeout: float = 1.1,
    max_seconds: float = 25.0,
    wait_for_speech_timeout: float | None = None,
) -> np.ndarray | None:
    """
    Waits for speech onset via Silero VAD, keeps a 0.5s pre-roll buffer so the first
    syllable isn't clipped, and records until silence_timeout seconds of trailing silence.
    """
    sample_rate = 16000
    chunk_size = 512  # 32 ms window required by Silero VAD at 16 kHz
    pre_roll_chunks = int(0.5 * sample_rate / chunk_size)  # ~15 chunks (0.48s)

    vad_model.reset_states()
    pre_buffer: deque[np.ndarray] = deque(maxlen=pre_roll_chunks)
    recorded: list[np.ndarray] = []

    speech_started = False
    start_time = time.monotonic()
    last_speech_time = start_time

    while True:
        audio_chunk, _ = stream.read(chunk_size)
        mono = audio_chunk.flatten()  # float32 mono array of shape (512,)
        speech_prob = get_speech_prob(mono, sample_rate)
        now = time.monotonic()

        if not speech_started:
            pre_buffer.append(mono)
            if speech_prob >= 0.5:
                speech_started = True
                last_speech_time = now
                recorded.extend(pre_buffer)
            elif wait_for_speech_timeout and (now - start_time) >= wait_for_speech_timeout:
                return None
        else:
            recorded.append(mono)
            if speech_prob >= 0.35:  # Hysteresis threshold prevents mid-word dropouts
                last_speech_time = now
            elif (now - last_speech_time) >= silence_timeout:
                break

            if (now - start_time) >= max_seconds:
                break

    return np.concatenate(recorded)


def transcribe_audio(audio: np.ndarray) -> str:
    segments, _ = stt_model.transcribe(
        audio,
        beam_size=1,
        initial_prompt="Hey Sack. Open YouTube, browser, Linkin Park, In the End, volume.",
    )
    return " ".join(seg.text for seg in segments).strip()


def listen_for_command() -> str:
    """
    Listens hands-free for 'Hey Sack'. Supports both:
      1. One-shot: 'Hey Sack, play In the End by Linkin Park'
      2. Two-step: 'Hey Sack' -> chime -> 'Play In the End by Linkin Park'
    """
    with sd.InputStream(samplerate=16000, channels=1, dtype="float32", blocksize=512) as stream:
        print("\n💤 Standby — say 'Hey Sack' + your command...")
        while True:
            utterance = record_utterance(stream, silence_timeout=1.1)
            if utterance is None or len(utterance) < 4000:  # Ignore clicks/coughs under 0.25s
                continue

            transcript = transcribe_audio(utterance)
            if not transcript:
                continue

            match = WAKE_PATTERN.match(transcript)
            if not match:
                # Room chatter without the wake word — ignore silently
                continue

            command = transcript[match.end():].strip()
            if command:
                play_chime()
                print(f"🗣️ Command: {command}")
                return command

            # User only said "Hey Sack" and paused — chime and capture the command
            play_chime()
            print("👂 Listening for your command...")
            follow_up = record_utterance(stream, silence_timeout=1.2, wait_for_speech_timeout=6.0)
            if follow_up is not None and len(follow_up) >= 4000:
                command = transcribe_audio(follow_up)
                print(f"🗣️ Command: {command}")
                return command

            print("⏳ No command heard, returning to standby.")

# 1. Initialize Local Whisper (offline from cache)
print("Loading Whisper STT model...")
# stt_model = WhisperModel(
#     "base.en",
#     device="cpu",
#     compute_type="int8",
#     local_files_only=True,
# )
stt_model = WhisperModel(
    "small.en",  # Much stronger at band/song names; runs once online to cache, then set local_files_only=True
    device="cpu",
    compute_type="int8",
)
pw = sync_playwright().start()


def is_cdp_ready(url: str = CDP_URL) -> bool:
    try:
        with urllib.request.urlopen(f"{url}/json/version", timeout=1) as resp:
            return resp.status == 200
    except Exception:
        return False


def get_edge_context() -> BrowserContext:
    """Connects to an already-running Edge instance, or launches it with our profile."""
    if not is_cdp_ready():
        print("Edge not running on debug port. Launching Edge...")
        subprocess.Popen(
            [
                EDGE_EXE,
                f"--remote-debugging-port={DEBUG_PORT}",
                f"--user-data-dir={USER_DATA_DIR}",
                f"--profile-directory={PROFILE_DIR}",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        # Poll until Edge's CDP endpoint is ready (up to 15 seconds)
        for _ in range(30):
            if is_cdp_ready():
                break
            time.sleep(0.5)
        else:
            raise RuntimeError(f"Edge failed to open debug port {DEBUG_PORT} in time.")

    browser = pw.chromium.connect_over_cdp(CDP_URL)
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
    if not url.startswith("http"):
        url = "https://" + url
    domain = urllib.parse.urlparse(url).netloc.removeprefix("www.")
    page = get_or_open_tab(domain)
    if page.url.rstrip("/") != url.rstrip("/"):
        page.goto(url)
    return f"Opened {url}."


def open_desktop_app(app_name: str) -> str:
    """Launches a local desktop application or program (never use for websites or URLs)."""
    target = app_name.strip()
    try:
        if IS_WINDOWS:
            # Keeps your exact Windows behavior: resolves App Paths & PATH without blocking
            subprocess.Popen(f'start "" "{target}"', shell=True)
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
        subprocess.run(
            ["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{clamped}%"],
            check=True,
        )
    return f"System volume set to {clamped}%."


def media_control(action: str) -> str:
    """Controls media playback: 'playpause', 'next', 'prev', or 'mute'."""
    act = action.lower()
    if IS_WINDOWS:
        import pyautogui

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
        if act == "mute":
            subprocess.run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "toggle"], check=True)
        elif act in ("playpause", "play", "pause"):
            subprocess.run(["playerctl", "play-pause"], check=True)
        elif act == "next":
            subprocess.run(["playerctl", "next"], check=True)
        elif act == "prev":
            subprocess.run(["playerctl", "previous"], check=True)
        else:
            return f"Unknown media action: {action}"
    return f"Executed media action: {action}"

AVAILABLE_TOOLS = {
    "play_youtube": play_youtube,
    "open_website": open_website,
    "open_windows_app": open_desktop_app,
    "set_system_volume": set_system_volume,
    "media_control": media_control,
}

# --- VOICE RECORDING & TRANSCRIPTION ---


def listen_from_mic(duration: int = 5, fs: int = 16000) -> str:
    print(f"🎤 Listening for {duration} seconds... Speak now!")
    recording = sd.rec(int(duration * fs), samplerate=fs, channels=1, dtype="float32")
    sd.wait()
    audio = np.squeeze(recording)
    segments, _ = stt_model.transcribe(audio, beam_size=1)
    text = " ".join(seg.text for seg in segments).strip()
    print(f"🗣️ You said: {text}")
    return text


# --- LLM PLANNER & EXECUTOR ---

SYSTEM_PROMPT = """
You are a fast, local Windows PC control assistant.
Convert the user's instruction into one or more tool calls in the exact order needed.
Only use the provided tools. Be concise.
"""

client = OpenAI(
    base_url="http://192.168.111.150:11434/v1",
    api_key="ollama",
    timeout=30.0,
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
            "name": "open_windows_app",
            "description": "Launches a local Windows desktop executable or program (e.g., notepad, calculator, spotify, vlc). Never use for websites or URLs.",
            "parameters": {
                "type": "object",
                "properties": {
                    "app_name": {
                        "type": "string",
                        "description": "Local Windows desktop application or executable name",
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
            "description": "Sets Windows master volume percentage between 0 and 100.",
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
]


def process_instruction(user_input: str) -> None:
    if not user_input:
        return

    response = client.chat.completions.create(
        model="qwen3.5:4b",
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_input},
        ],
        tools=TOOLS_SCHEMA,
        reasoning_effort="none",
    )

    msg = response.choices[0].message
    if not msg.tool_calls:
        print(f"🤖 Assistant: {msg.content}")
        return

    for idx, call in enumerate(msg.tool_calls, 1):
        if call.type != "function":
            continue
        func_name = call.function.name
        args = json.loads(call.function.arguments)
        print(f"⚙️ Step {idx}: {func_name}({args})")
        if func_name in AVAILABLE_TOOLS:
            result = AVAILABLE_TOOLS[func_name](**args)
            print(f"   ✅ {result}")


def voice_listener_worker() -> None:
    """Background daemon thread that listens for 'Hey Sack' and pushes commands to the queue."""
    with sd.InputStream(samplerate=16000, channels=1, dtype="float32", blocksize=512) as stream:
        while not stop_event.is_set():
            # Skip listening while an action is actively executing
            if agent_busy.is_set():
                time.sleep(0.1)
                continue

            utterance = record_utterance(stream, silence_timeout=1.1)
            if utterance is None or len(utterance) < 4000 or agent_busy.is_set():
                continue

            transcript = transcribe_audio(utterance)
            if not transcript:
                continue

            match = WAKE_PATTERN.match(transcript)
            if not match:
                continue

            command = transcript[match.end():].strip()
            if command:
                play_chime()
                print(f"\n🗣️ [Voice] {command}")
                command_queue.put(command)
                continue

            # Two-step: user said "Hey Sack" and paused
            play_chime()
            print("\n👂 Listening for your command...")
            follow_up = record_utterance(stream, silence_timeout=1.2, wait_for_speech_timeout=6.0)
            if follow_up is not None and len(follow_up) >= 4000:
                command = transcribe_audio(follow_up)
                if command:
                    print(f"🗣️ [Voice] {command}")
                    command_queue.put(command)


def text_input_worker() -> None:
    """Background daemon thread that reads typed terminal commands without blocking voice."""
    while not stop_event.is_set():
        try:
            typed = input().strip()
        except EOFError:
            break
        if typed:
            command_queue.put(typed)

# --- MAIN LOOP ---

if __name__ == "__main__":
    print("\n=== Dual Voice ('Hey Sack') & Text Agent Ready ===")
    print("Type any command + Enter, OR say 'Hey Sack, ...' anytime. Type 'q' to quit.\n")

    voice_thread = threading.Thread(target=voice_listener_worker, daemon=True)
    text_thread = threading.Thread(target=text_input_worker, daemon=True)
    voice_thread.start()
    text_thread.start()

    try:
        while not stop_event.is_set():
            try:
                cmd = command_queue.get(timeout=0.2)
            except queue.Empty:
                continue

            if cmd.lower() in ("q", "quit", "exit"):
                stop_event.set()
                break

            agent_busy.set()
            try:
                process_instruction(cmd)
            finally:
                agent_busy.clear()
    except KeyboardInterrupt:
        print("\nShutting down agent...")
        stop_event.set()
    finally:
        pw.stop()