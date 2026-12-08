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


# --- MAIN LOOP ---

if __name__ == "__main__":
    print("\n=== Local Windows Voice & Text Agent Ready ===")
    print("Type a command directly, OR type 'v' + Enter to speak, OR 'q' to quit.\n")
    try:
        while True:
            cmd = input("Command (or 'v' for voice): ").strip()
            if cmd.lower() == "q":
                break
            elif cmd.lower() == "v":
                spoken_text = listen_from_mic(duration=5)
                process_instruction(spoken_text)
            else:
                process_instruction(cmd)
    finally:
        # Disconnect Playwright cleanly without closing your Edge browser
        pw.stop()