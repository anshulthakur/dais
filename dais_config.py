"""Cross-platform configuration and OS startup (autostart) helpers for DAIS."""

import copy
import json
import os
import sys
from pathlib import Path
from typing import Any

APP_NAME = "DAIS"
WIN_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"

DEFAULT_SYSTEM_PROMPT = (
    "You are a fast, local PC control assistant.\n"
    "Convert the user's instruction into one or more tool calls in the exact order needed.\n"
    "Only use the provided tools. Be concise."
)

DEFAULT_WAKE_PATTERN = (
    r"^\s*(?:hey|hi|ok|okay)?\s*(?:sack|sac|zach|zack|sag|sec|seg)\b[,.\s!?]*"
)

DEFAULT_CONFIG: dict[str, Any] = {
    "minimize_on_close": True,
    "start_on_boot": False,
    "llm": {
        "base_url": "http://localhost:11434/v1",
        "api_key": "ollama",
        "model": "qwen3.5:4b",
        "timeout": 30.0,
        "health_check_timeout": 2.0,
        "reasoning_effort": "none",
        "max_tool_steps": 5,
        "system_prompt": DEFAULT_SYSTEM_PROMPT,
    },
    "tts": {
        "enabled": True,
        "engine": "auto",
        "piper_model": "",
        "rate": 175,
        "volume": 1.0,
        "voice_id": "",
    },
    "web": {
        "timeout": 10.0,
        "max_search_results": 5,
        "max_fetch_chars": 4000,
        "user_agent": "Mozilla/5.0 (compatible; DAIS/0.1)",
    },
    "web_server": {
        "enabled": True,
        "host": "0.0.0.0",
        "port": 8765,
        "auth_token": "",
    },
    "logging": {
        "level": "INFO",
    },
    "ui": {
        "font_size": "medium",
    },
    "whisper": {
        "model": "small.en",
        "device": "cpu",
        "compute_type": "int8",
        "local_files_only": False,
        "beam_size": 1,
        "initial_prompt": "Hey Sack. Open YouTube, browser, Linkin Park, In the End, volume.",
    },
    "browser": {
        "executable": "",
        "user_data_dir": "",
        "profile_dir": "Default",
        "debug_port": 9222,
    },
    "voice": {
        "wake_pattern": DEFAULT_WAKE_PATTERN,
        "sample_rate": 16000,
        "silence_timeout": 1.1,
        "follow_up_silence_timeout": 1.2,
        "follow_up_wait_timeout": 6.0,
        "max_seconds": 25.0,
        "start_threshold": 0.5,
        "continue_threshold": 0.35,
    },
}


FONT_SIZE_PT: dict[str, int] = {
    "small": 10,
    "medium": 12,
    "large": 15,
    "extra_large": 18,
}


def get_ui_font_pt(config: dict[str, Any] | None = None) -> int:
    """Returns the configured UI font size in points (small/medium/large/extra_large)."""
    cfg = config if config is not None else load_config()
    size_name = str(cfg.get("ui", {}).get("font_size", "medium")).strip().lower()
    return FONT_SIZE_PT.get(size_name, FONT_SIZE_PT["medium"])


def _deep_merge(base: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    """Recursively merges overrides into a copy of base."""
    result = copy.deepcopy(base)
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def get_config_dir() -> Path:
    """Returns the per-user configuration directory for DAIS."""
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "dais"


def get_config_path() -> Path:
    """Returns the path to DAIS's JSON config file (overridable via DAIS_CONFIG)."""
    override = os.environ.get("DAIS_CONFIG")
    if override:
        return Path(override).expanduser()
    return get_config_dir() / "config.json"


def _apply_env_overrides(config: dict[str, Any]) -> dict[str, Any]:
    """Applies optional DAIS_* environment variable overrides."""
    env_map = {
        "DAIS_LLM_BASE_URL": ("llm", "base_url", str),
        "DAIS_LLM_API_KEY": ("llm", "api_key", str),
        "DAIS_LLM_MODEL": ("llm", "model", str),
        "DAIS_WHISPER_MODEL": ("whisper", "model", str),
        "DAIS_EDGE_DEBUG_PORT": ("browser", "debug_port", int),
        "DAIS_EDGE_EXECUTABLE": ("browser", "executable", str),
        "DAIS_EDGE_USER_DATA_DIR": ("browser", "user_data_dir", str),
        "DAIS_TTS_ENABLED": ("tts", "enabled", lambda v: v.strip().lower() in ("1", "true", "yes", "on")),
        "DAIS_WEB_ENABLED": (
            "web_server",
            "enabled",
            lambda v: v.strip().lower() in ("1", "true", "yes", "on"),
        ),
        "DAIS_WEB_HOST": ("web_server", "host", str),
        "DAIS_WEB_PORT": ("web_server", "port", int),
        "DAIS_WEB_TOKEN": ("web_server", "auth_token", str),
        "DAIS_LOG_LEVEL": ("logging", "level", lambda v: v.strip().upper()),
    }
    for env_var, (section, key, caster) in env_map.items():
        val = os.environ.get(env_var)
        if val:
            try:
                config[section][key] = caster(val)
            except ValueError:
                pass
    return config


def load_config() -> dict[str, Any]:
    """Loads persisted settings deep-merged with defaults and env overrides."""
    config = copy.deepcopy(DEFAULT_CONFIG)
    path = get_config_path()
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                config = _deep_merge(config, loaded)
        except (OSError, json.JSONDecodeError):
            pass
    return _apply_env_overrides(config)


def save_config(config: dict[str, Any]) -> None:
    """Persists settings to the user's config file."""
    path = get_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, indent=2), encoding="utf-8")


def ensure_config_file() -> Path:
    """Creates the default config.json if it does not exist yet and returns its path."""
    path = get_config_path()
    if not path.exists():
        save_config(copy.deepcopy(DEFAULT_CONFIG))
    return path


def get_icon_path(prefer_ico: bool = False) -> Path | None:
    """Returns the path to the DAIS application icon if present."""
    assets_dir = Path(__file__).resolve().parent / "assets"
    candidates = ["dais.ico", "dais.png"] if prefer_ico else ["dais.png", "dais.ico"]
    for name in candidates:
        path = assets_dir / name
        if path.exists():
            return path
    return None


def get_linux_autostart_path() -> Path:
    """Returns the XDG autostart .desktop file path on Linux."""
    config_home = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(config_home) / "autostart" / "dais.desktop"


def get_autostart_command() -> str:
    """Builds the command used to launch the DAIS GUI on system boot."""
    gui_path = Path(__file__).resolve().parent / "gui.py"
    return f'"{sys.executable}" "{gui_path}"'


def is_autostart_enabled() -> bool:
    """Checks whether DAIS is currently configured to start on system boot."""
    if sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WIN_RUN_KEY, 0, winreg.KEY_READ) as key:
                winreg.QueryValueEx(key, APP_NAME)
                return True
        except FileNotFoundError:
            return False
        except OSError:
            return False
    return get_linux_autostart_path().exists()


def set_autostart(enabled: bool, command: str | None = None) -> None:
    """Enables or disables launching DAIS on system boot for the current user."""
    cmd = command or get_autostart_command()

    if sys.platform == "win32":
        import winreg

        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, WIN_RUN_KEY) as key:
            if enabled:
                winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, APP_NAME)
                except FileNotFoundError:
                    pass
        return

    desktop_path = get_linux_autostart_path()
    if enabled:
        desktop_path.parent.mkdir(parents=True, exist_ok=True)
        icon_path = get_icon_path()
        icon_line = f"Icon={icon_path}\n" if icon_path is not None else ""
        desktop_content = (
            "[Desktop Entry]\n"
            "Type=Application\n"
            f"Name={APP_NAME}\n"
            "Comment=Do As I Say - Local Voice & Text AI Assistant\n"
            f"Exec={cmd}\n"
            f"{icon_line}"
            "Terminal=false\n"
            "X-GNOME-Autostart-enabled=true\n"
        )
        desktop_path.write_text(desktop_content, encoding="utf-8")
    elif desktop_path.exists():
        desktop_path.unlink()
