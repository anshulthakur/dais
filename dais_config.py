"""Cross-platform configuration and OS startup (autostart) helpers for DAIS."""

import copy
import json
import logging
import os
import re
import sys
import threading
from pathlib import Path
from typing import Any

# Logs through the app's shared 'dais' logger (configured by dais_logging) so
# config warnings reach the console, system log, and log file like everything
# else; before setup_logging() runs they fall back to stderr via lastResort.
logger = logging.getLogger("dais")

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
        "max_fetch_bytes": 5 * 1024 * 1024,
        "allow_private_networks": False,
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


_NUMBER = (int, float)

# Declarative validation schema for user-supplied config updates (web
# POST /api/config, GUI settings dialog): section -> key -> constraints.
# "type" accepts a single type or a tuple; constraints: min/max (inclusive),
# enum (allowed values), port (1-65535), regex (must compile).
CONFIG_SCHEMA: dict[str, dict[str, dict[str, Any]]] = {
    "llm": {
        "base_url": {"type": str},
        "api_key": {"type": str},
        "model": {"type": str},
        "timeout": {"type": _NUMBER, "min": 0.1},
        "health_check_timeout": {"type": _NUMBER, "min": 0.1},
        "reasoning_effort": {"type": str},
        "max_tool_steps": {"type": int, "min": 1},
        "system_prompt": {"type": str},
    },
    "tts": {
        "enabled": {"type": bool},
        "engine": {"type": str},
        "piper_model": {"type": str},
        "rate": {"type": int, "min": 50, "max": 500},
        "volume": {"type": _NUMBER, "min": 0.0, "max": 1.0},
        "voice_id": {"type": str},
    },
    "web": {
        "timeout": {"type": _NUMBER, "min": 0.1},
        "max_search_results": {"type": int, "min": 1},
        "max_fetch_chars": {"type": int, "min": 1},
        "max_fetch_bytes": {"type": int, "min": 1024},
        "allow_private_networks": {"type": bool},
        "user_agent": {"type": str},
    },
    "web_server": {
        "enabled": {"type": bool},
        "host": {"type": str},
        "port": {"type": int, "port": True},
        "auth_token": {"type": str},
    },
    "logging": {
        "level": {"type": str, "enum": ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")},
    },
    "ui": {
        "font_size": {"type": str, "enum": tuple(FONT_SIZE_PT)},
    },
    "whisper": {
        "model": {"type": str},
        "device": {"type": str},
        "compute_type": {"type": str},
        "local_files_only": {"type": bool},
        "beam_size": {"type": int, "min": 1},
        "initial_prompt": {"type": str},
    },
    "browser": {
        "executable": {"type": str},
        "user_data_dir": {"type": str},
        "profile_dir": {"type": str},
        "debug_port": {"type": int, "port": True},
    },
    "voice": {
        "wake_pattern": {"type": str, "regex": True},
        "sample_rate": {"type": int, "min": 8000, "max": 96000},
        "silence_timeout": {"type": _NUMBER, "min": 0.1},
        "follow_up_silence_timeout": {"type": _NUMBER, "min": 0.1},
        "follow_up_wait_timeout": {"type": _NUMBER, "min": 0.0},
        "max_seconds": {"type": _NUMBER, "min": 1.0},
        "start_threshold": {"type": _NUMBER, "min": 0.0, "max": 1.0},
        "continue_threshold": {"type": _NUMBER, "min": 0.0, "max": 1.0},
    },
}

_TOP_LEVEL_KEYS: dict[str, type] = {"minimize_on_close": bool, "start_on_boot": bool}


def validate_config(config: dict[str, Any]) -> list[str]:
    """Returns human-readable errors for schema violations (empty list = valid).

    Only checks keys that are present; missing keys fall back to defaults via
    the deep merge. Unknown sections/keys are rejected so typos can't silently
    accumulate in the persisted config.
    """
    errors: list[str] = []
    for key, expected in _TOP_LEVEL_KEYS.items():
        if key in config and not isinstance(config[key], expected):
            errors.append(f"{key}: must be a boolean")
    for extra in sorted(set(config) - set(_TOP_LEVEL_KEYS) - set(CONFIG_SCHEMA)):
        errors.append(f"unknown config key '{extra}'")
    for section, keys in CONFIG_SCHEMA.items():
        section_value = config.get(section)
        if section_value is None:
            continue
        if not isinstance(section_value, dict):
            errors.append(f"{section}: must be an object")
            continue
        for extra in sorted(set(section_value) - set(keys)):
            errors.append(f"unknown config key '{section}.{extra}'")
        for key, rules in keys.items():
            if key not in section_value:
                continue
            value = section_value[key]
            path = f"{section}.{key}"
            expected_type = rules["type"]
            if expected_type is bool:
                type_ok = isinstance(value, bool)
            else:
                types_ = expected_type if isinstance(expected_type, tuple) else (expected_type,)
                # bool is a subclass of int; never accept it for numeric fields
                type_ok = isinstance(value, types_) and not isinstance(value, bool)
            if not type_ok:
                errors.append(f"{path}: invalid type (got {type(value).__name__})")
                continue
            if "min" in rules and value < rules["min"]:
                errors.append(f"{path}: must be >= {rules['min']}")
            if "max" in rules and value > rules["max"]:
                errors.append(f"{path}: must be <= {rules['max']}")
            if rules.get("port") and not 1 <= value <= 65535:
                errors.append(f"{path}: must be a port number (1-65535)")
            if "enum" in rules and value not in rules["enum"]:
                errors.append(f"{path}: must be one of {', '.join(map(str, rules['enum']))}")
            if rules.get("regex"):
                try:
                    re.compile(value)
                except re.error as exc:
                    errors.append(f"{path}: invalid regular expression ({exc})")
    return errors


def merge_config(base: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    """Public deep-merge helper: returns base with overrides applied recursively."""
    return _deep_merge(base, overrides)


def sanitize_config(config: dict[str, Any]) -> dict[str, Any]:
    """Returns a complete config where every schema key holds a valid value.

    Starts from the defaults and copies over only schema-valid entries, so a
    hand-edited or previously corrupted config file degrades gracefully
    instead of bricking the app at import time.
    """
    cleaned = copy.deepcopy(DEFAULT_CONFIG)
    for key, expected in _TOP_LEVEL_KEYS.items():
        if isinstance(config.get(key), expected):
            cleaned[key] = config[key]
    for section, keys in CONFIG_SCHEMA.items():
        section_value = config.get(section)
        if not isinstance(section_value, dict):
            continue  # keep the whole default section
        for key, value in section_value.items():
            if key in keys and not validate_config({section: {key: value}}):
                cleaned[section][key] = value
    return cleaned


def safe_wake_pattern(pattern: Any, logger: Any = None) -> re.Pattern[str]:
    """Compiles a wake pattern, falling back to the default on invalid input."""
    try:
        return re.compile(pattern, re.IGNORECASE)
    except (re.error, TypeError) as exc:
        if logger is not None:
            logger.warning("Invalid voice.wake_pattern %r (%s); using default.", pattern, exc)
        return re.compile(DEFAULT_WAKE_PATTERN, re.IGNORECASE)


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
                # Repair invalid/unknown file entries against the defaults so a
                # hand-edited or corrupted config degrades gracefully instead of
                # bricking import.
                config = sanitize_config(loaded)
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Config file %s is unreadable (%s); using defaults.", path, exc)
    return _apply_env_overrides(config)


# Serializes in-process config writers (GUI, agent, and web-server threads);
# os.replace makes the write atomic so readers never observe a torn file.
_CONFIG_LOCK = threading.Lock()


def save_config(config: dict[str, Any]) -> None:
    """Persists settings to the user's config file (atomic write under a lock)."""
    path = get_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(config, indent=2)
    with _CONFIG_LOCK:
        tmp_path = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, path)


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
