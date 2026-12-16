"""Lightweight LAN web server for remote access to DAIS from any device on the network."""

import copy
import json
import queue
import socket
import threading
import urllib.parse
from collections import deque
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import dais_config

WEB_UI_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <link rel="icon" type="image/png" href="/favicon.ico" />
  <title>DAIS — LAN Remote</title>
  <style>
    :root {
      --bg: #11161d;
      --panel: #1a222d;
      --border: #2a3441;
      --text: #e6edf3;
      --muted: #8b949e;
      --accent: #3498db;
      --ok: #2ecc71;
      --busy: #f39c12;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      display: flex;
      flex-direction: column;
      height: 100dvh;
    }
    header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 12px 16px;
      background: var(--panel);
      border-bottom: 1px solid var(--border);
    }
    .brand { font-weight: 700; font-size: 16px; }
    .status {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      font-size: 13px;
      color: var(--muted);
    }
    .dot {
      width: 10px;
      height: 10px;
      border-radius: 50%;
      background: var(--ok);
    }
    .dot.listening { background: var(--accent); }
    .dot.busy { background: var(--busy); }
    .dot.offline { background: #e74c3c; }
    .dot.stopped { background: var(--muted); }
    .header-actions { display: flex; align-items: center; gap: 12px; }
    .btn-secondary {
      background: transparent;
      border: 1px solid var(--border);
      color: var(--text);
      padding: 6px 10px;
      font-size: 13px;
    }
    #settingsPanel {
      display: none;
      background: var(--panel);
      border-bottom: 1px solid var(--border);
      padding: 14px 16px;
      max-height: 60dvh;
      overflow-y: auto;
    }
    #settingsPanel.open { display: block; }
    .settings-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
      gap: 10px 14px;
    }
    .field { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--muted); }
    .field input[type="text"], .field input[type="number"], .field input[type="password"], .field select {
      padding: 7px 9px;
      border-radius: 6px;
      border: 1px solid var(--border);
      background: var(--bg);
      color: var(--text);
      font-size: 13px;
    }
    .field-check {
      display: flex;
      align-items: center;
      gap: 8px;
      font-size: 13px;
      color: var(--text);
      padding-top: 16px;
    }
    .settings-footer {
      margin-top: 12px;
      display: flex;
      align-items: center;
      gap: 12px;
    }
    #settingsMsg { font-size: 13px; color: var(--ok); }
    #log {
      flex: 1;
      overflow-y: auto;
      padding: 14px 16px;
      display: flex;
      flex-direction: column;
      gap: 8px;
      font-size: 14px;
      line-height: 1.45;
    }
    .msg {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 8px 12px;
      white-space: pre-wrap;
      word-break: break-word;
    }
    form {
      display: flex;
      gap: 8px;
      padding: 12px 16px;
      background: var(--panel);
      border-top: 1px solid var(--border);
    }
    input[type="text"] {
      flex: 1;
      padding: 10px 12px;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: var(--bg);
      color: var(--text);
      font-size: 15px;
    }
    button {
      padding: 10px 16px;
      border-radius: 8px;
      border: none;
      background: var(--accent);
      color: #fff;
      font-weight: 600;
      font-size: 15px;
      cursor: pointer;
    }
  </style>
</head>
<body>
  <header>
    <div class="brand">DAIS — LAN Control</div>
    <div class="header-actions">
      <div class="status">
        <span id="dot" class="dot"></span>
        <span id="statusText">standby</span>
      </div>
      <button id="stopTtsBtn" class="btn-secondary" type="button">Stop Speaking</button>
      <button id="settingsBtn" class="btn-secondary" type="button">Settings</button>
    </div>
  </header>
  <section id="settingsPanel">
    <div class="settings-grid">
      <label class="field">LLM Base URL<input id="cfg_llm_base_url" type="text" /></label>
      <label class="field">LLM Model<input id="cfg_llm_model" type="text" /></label>
      <label class="field">LLM API Key<input id="cfg_llm_api_key" type="text" /></label>
      <label class="field">LLM Timeout (s)<input id="cfg_llm_timeout" type="number" step="0.5" /></label>
      <label class="field">Whisper Model<input id="cfg_whisper_model" type="text" /></label>
      <label class="field">Edge Debug Port<input id="cfg_browser_debug_port" type="number" /></label>
      <label class="field">TTS Engine
        <select id="cfg_tts_engine">
          <option value="auto">auto</option>
          <option value="piper">piper</option>
          <option value="pyttsx3">pyttsx3</option>
        </select>
      </label>
      <label class="field">Piper Model (.onnx)<input id="cfg_piper_model" type="text" placeholder="/path/to/en_IN.onnx" /></label>
      <label class="field">TTS Rate<input id="cfg_tts_rate" type="number" /></label>
      <label class="field">TTS Volume (0.0–1.0)<input id="cfg_tts_volume" type="number" min="0" max="1" step="0.1" /></label>
      <label class="field">TTS Voice
        <select id="cfg_tts_voice">
          <option value="">System Default</option>
        </select>
      </label>
      <label class="field">Web Listen IP (restart)<input id="cfg_web_host" type="text" placeholder="0.0.0.0" /></label>
      <label class="field">Web Port (restart)<input id="cfg_web_port" type="number" /></label>
      <label class="field">Web Auth Token<input id="cfg_web_token" type="password" placeholder="optional" /></label>
      <label class="field">Log Level
        <select id="cfg_log_level">
          <option value="DEBUG">DEBUG</option>
          <option value="INFO">INFO</option>
          <option value="WARNING">WARNING</option>
          <option value="ERROR">ERROR</option>
          <option value="CRITICAL">CRITICAL</option>
        </select>
      </label>
      <label class="field-check"><input id="cfg_tts_enabled" type="checkbox" />TTS Talk-Back Enabled</label>
      <label class="field-check"><input id="cfg_whisper_local" type="checkbox" />Whisper Local Files Only</label>
    </div>
    <div class="settings-footer">
      <button id="saveSettingsBtn" type="button">Save Settings</button>
      <span id="settingsMsg"></span>
    </div>
  </section>
  <main id="log"></main>
  <form id="cmdForm">
    <input id="cmdInput" type="text" placeholder="Type a command for DAIS..." autocomplete="off" />
    <button type="submit">Send</button>
  </form>
  <script>
    const logEl = document.getElementById("log");
    const dotEl = document.getElementById("dot");
    const statusTextEl = document.getElementById("statusText");
    const formEl = document.getElementById("cmdForm");
    const inputEl = document.getElementById("cmdInput");
    const stopTtsBtn = document.getElementById("stopTtsBtn");
    const settingsBtn = document.getElementById("settingsBtn");
    const settingsPanel = document.getElementById("settingsPanel");
    const saveSettingsBtn = document.getElementById("saveSettingsBtn");
    const settingsMsg = document.getElementById("settingsMsg");
    const urlToken = new URLSearchParams(window.location.search).get("token") || "";
    let lastId = 0;

    async function loadSettings() {
      const [cfgRes, voicesRes] = await Promise.all([
        fetch("/api/config", { headers: authHeaders() }),
        fetch("/api/voices", { headers: authHeaders() })
      ]);
      if (voicesRes.ok) {
        const vData = await voicesRes.json();
        const sel = document.getElementById("cfg_tts_voice");
        sel.innerHTML = '<option value="">System Default</option>';
        for (const v of (vData.voices || [])) {
          const opt = document.createElement("option");
          opt.value = v.id;
          opt.textContent = v.name;
          sel.appendChild(opt);
        }
      }
      if (!cfgRes.ok) return;
      const cfg = await cfgRes.json();
      document.getElementById("cfg_llm_base_url").value = cfg.llm?.base_url || "";
      document.getElementById("cfg_llm_model").value = cfg.llm?.model || "";
      document.getElementById("cfg_llm_api_key").value = cfg.llm?.api_key || "";
      document.getElementById("cfg_llm_timeout").value = cfg.llm?.timeout ?? 30;
      document.getElementById("cfg_whisper_model").value = cfg.whisper?.model || "";
      document.getElementById("cfg_whisper_local").checked = Boolean(cfg.whisper?.local_files_only);
      document.getElementById("cfg_browser_debug_port").value = cfg.browser?.debug_port ?? 9222;
      document.getElementById("cfg_tts_enabled").checked = Boolean(cfg.tts?.enabled);
      document.getElementById("cfg_tts_engine").value = (cfg.tts?.engine || "auto").toLowerCase();
      document.getElementById("cfg_piper_model").value = cfg.tts?.piper_model || "";
      document.getElementById("cfg_tts_rate").value = cfg.tts?.rate ?? 175;
      document.getElementById("cfg_tts_volume").value = cfg.tts?.volume ?? 1.0;
      document.getElementById("cfg_tts_voice").value = cfg.tts?.voice_id || "";
      document.getElementById("cfg_web_host").value = cfg.web_server?.host || "0.0.0.0";
      document.getElementById("cfg_web_port").value = cfg.web_server?.port ?? 8765;
      document.getElementById("cfg_web_token").value = cfg.web_server?.auth_token || "";
      document.getElementById("cfg_log_level").value = (cfg.logging?.level || "INFO").toUpperCase();
    }

    stopTtsBtn.addEventListener("click", async () => {
      await fetch("/api/stop_tts", { method: "POST", headers: authHeaders() });
      poll();
    });

    settingsBtn.addEventListener("click", () => {
      const opening = !settingsPanel.classList.contains("open");
      settingsPanel.classList.toggle("open", opening);
      settingsMsg.textContent = "";
      if (opening) loadSettings();
    });

    saveSettingsBtn.addEventListener("click", async () => {
      const payload = {
        llm: {
          base_url: document.getElementById("cfg_llm_base_url").value.trim(),
          model: document.getElementById("cfg_llm_model").value.trim(),
          api_key: document.getElementById("cfg_llm_api_key").value.trim(),
          timeout: Number(document.getElementById("cfg_llm_timeout").value) || 30.0
        },
        whisper: {
          model: document.getElementById("cfg_whisper_model").value.trim(),
          local_files_only: document.getElementById("cfg_whisper_local").checked
        },
        browser: {
          debug_port: Number(document.getElementById("cfg_browser_debug_port").value) || 9222
        },
        tts: {
          enabled: document.getElementById("cfg_tts_enabled").checked,
          engine: document.getElementById("cfg_tts_engine").value,
          piper_model: document.getElementById("cfg_piper_model").value.trim(),
          rate: Number(document.getElementById("cfg_tts_rate").value) || 175,
          volume: Math.min(1, Math.max(0, Number(document.getElementById("cfg_tts_volume").value ?? 1.0))),
          voice_id: document.getElementById("cfg_tts_voice").value
        },
        web_server: {
          host: document.getElementById("cfg_web_host").value.trim() || "0.0.0.0",
          port: Number(document.getElementById("cfg_web_port").value) || 8765,
          auth_token: document.getElementById("cfg_web_token").value.trim()
        },
        logging: {
          level: document.getElementById("cfg_log_level").value
        }
      };
      const res = await fetch("/api/config", {
        method: "POST",
        headers: { "Content-Type": "application/json", ...authHeaders() },
        body: JSON.stringify(payload)
      });
      settingsMsg.textContent = res.ok ? "Settings saved & applied." : "Failed to save settings.";
    });

    function authHeaders() {
      return urlToken ? { "Authorization": "Bearer " + urlToken } : {};
    }

    function appendMsg(text) {
      const div = document.createElement("div");
      div.className = "msg";
      div.textContent = text;
      logEl.appendChild(div);
      logEl.scrollTop = logEl.scrollHeight;
    }

    async function poll() {
      try {
        const res = await fetch("/api/events?since=" + lastId, { headers: authHeaders() });
        if (!res.ok) {
          statusTextEl.textContent = res.status === 401 ? "unauthorized" : "error (" + res.status + ")";
          dotEl.className = "dot offline";
          return;
        }
        const data = await res.json();
        statusTextEl.textContent = data.status || "standby";
        dotEl.className = "dot " + (data.status || "standby");
        for (const ev of (data.events || [])) {
          if (ev.id > lastId) {
            lastId = ev.id;
            appendMsg(ev.text);
          }
        }
      } catch (_) {
        statusTextEl.textContent = "disconnected";
        dotEl.className = "dot offline";
      }
    }

    formEl.addEventListener("submit", async (e) => {
      e.preventDefault();
      const cmd = inputEl.value.trim();
      if (!cmd) return;
      inputEl.value = "";
      await fetch("/api/command", {
        method: "POST",
        headers: { "Content-Type": "application/json", ...authHeaders() },
        body: JSON.stringify({ command: cmd })
      });
      poll();
    });

    poll();
    setInterval(poll, 1000);
  </script>
</body>
</html>
"""


def get_lan_ip() -> str:
    """Best-effort detection of the host's primary LAN IPv4 address."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            return str(sock.getsockname()[0])
    except OSError:
        return "127.0.0.1"


MASKED_SECRET = "****"
MAX_REQUEST_BODY_BYTES = 1024 * 1024  # 1 MiB cap on POST request bodies

# Config fields treated as secrets: never sent in plaintext over HTTP.
_SECRET_FIELDS = (("llm", "api_key"), ("web_server", "auth_token"))


def _mask_secrets(config: dict[str, Any]) -> dict[str, Any]:
    """Returns a copy of the config with secret fields replaced by a mask sentinel."""
    masked = copy.deepcopy(config)
    for section, key in _SECRET_FIELDS:
        section_cfg = masked.get(section)
        if isinstance(section_cfg, dict) and section_cfg.get(key):
            section_cfg[key] = MASKED_SECRET
    return masked


def _restore_masked_secrets(updated: dict[str, Any], current: dict[str, Any]) -> None:
    """Keeps stored secrets when a client submits the mask sentinel (unchanged field)."""
    for section, key in _SECRET_FIELDS:
        section_updated = updated.get(section)
        if isinstance(section_updated, dict) and section_updated.get(key) == MASKED_SECRET:
            section_current = current.get(section)
            stored = section_current.get(key, "") if isinstance(section_current, dict) else ""
            section_updated[key] = stored


class DaisWebServer:
    """Thread-safe HTTP server exposing DAIS status, chat log, and command submission on LAN."""

    def __init__(
        self,
        command_queue: queue.Queue[str],
        host: str = "0.0.0.0",
        port: int = 8765,
        auth_token: str = "",
        on_config_saved: Callable[[dict[str, Any]], None] | None = None,
        voices_provider: Callable[[], list[tuple[str, str]]] | None = None,
        on_stop_tts: Callable[[], str] | None = None,
    ) -> None:
        self.command_queue = command_queue
        self.host = host
        self.port = int(port)
        self.auth_token = auth_token.strip()
        self.on_config_saved = on_config_saved
        self.voices_provider = voices_provider
        self.on_stop_tts = on_stop_tts
        self._lock = threading.Lock()
        self._status = "standby"
        self._next_id = 1
        self._events: deque[dict[str, Any]] = deque(maxlen=200)
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def set_status(self, status: str) -> None:
        with self._lock:
            self._status = status

    def get_status(self) -> str:
        with self._lock:
            return self._status

    def add_event(self, text: str) -> None:
        cleaned = text.strip()
        if not cleaned:
            return
        with self._lock:
            self._events.append({"id": self._next_id, "text": cleaned})
            self._next_id += 1

    def get_events(self, since_id: int = 0) -> list[dict[str, Any]]:
        with self._lock:
            return [ev for ev in self._events if ev["id"] > since_id]

    @property
    def lan_url(self) -> str:
        display_host = get_lan_ip() if self.host in ("0.0.0.0", "") else self.host
        actual_port = self._httpd.server_address[1] if self._httpd else self.port
        return f"http://{display_host}:{actual_port}"

    def _is_authorized(self, handler: BaseHTTPRequestHandler) -> bool:
        if not self.auth_token:
            return True
        auth_header = handler.headers.get("Authorization", "")
        if auth_header == f"Bearer {self.auth_token}":
            return True
        parsed = urllib.parse.urlparse(handler.path)
        query_tokens = urllib.parse.parse_qs(parsed.query).get("token", [])
        return self.auth_token in query_tokens

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        server_ref = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                # Silence default stderr HTTP access logs
                return

            def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status_code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path == "/":
                    html_bytes = WEB_UI_HTML.encode("utf-8")
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(html_bytes)))
                    self.end_headers()
                    self.wfile.write(html_bytes)
                    return

                if parsed.path == "/favicon.ico":
                    icon_path = dais_config.get_icon_path()
                    if icon_path is None:
                        self.send_error(HTTPStatus.NOT_FOUND)
                        return
                    icon_bytes = icon_path.read_bytes()
                    content_type = (
                        "image/x-icon" if icon_path.suffix == ".ico" else "image/png"
                    )
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(icon_bytes)))
                    self.end_headers()
                    self.wfile.write(icon_bytes)
                    return

                if not server_ref._is_authorized(self):
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized"})
                    return

                if parsed.path == "/api/status":
                    self._send_json(
                        HTTPStatus.OK,
                        {"status": server_ref.get_status(), "lan_url": server_ref.lan_url},
                    )
                elif parsed.path == "/api/config":
                    self._send_json(HTTPStatus.OK, _mask_secrets(dais_config.load_config()))
                elif parsed.path == "/api/voices":
                    voices = (
                        [{"id": vid, "name": vname} for vid, vname in server_ref.voices_provider()]
                        if server_ref.voices_provider is not None
                        else []
                    )
                    self._send_json(HTTPStatus.OK, {"voices": voices})
                elif parsed.path == "/api/events":
                    qs = urllib.parse.parse_qs(parsed.query)
                    try:
                        since = int(qs.get("since", ["0"])[0])
                    except ValueError:
                        since = 0
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "status": server_ref.get_status(),
                            "events": server_ref.get_events(since),
                        },
                    )
                else:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

            def do_POST(self) -> None:  # noqa: N802
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path not in ("/api/command", "/api/config", "/api/stop_tts"):
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
                    return

                if not server_ref._is_authorized(self):
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized"})
                    return

                if parsed.path == "/api/stop_tts":
                    msg = (
                        server_ref.on_stop_tts()
                        if server_ref.on_stop_tts is not None
                        else "Stopped speaking."
                    )
                    server_ref.add_event(f"🔇 [Web] {msg}")
                    self._send_json(HTTPStatus.OK, {"ok": True, "message": msg})
                    return

                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid Content-Length"})
                    return
                if length < 0:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid Content-Length"})
                    return
                if length > MAX_REQUEST_BODY_BYTES:
                    # Refuse to buffer an oversized body; closing the
                    # connection prevents the unread bytes from
                    # desynchronizing a reused keep-alive socket.
                    self.close_connection = True
                    self.send_response(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
                    self.send_header("Connection", "close")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                try:
                    raw = self.rfile.read(length).decode("utf-8")
                    data = json.loads(raw) if raw else {}
                except (ValueError, json.JSONDecodeError):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON"})
                    return

                if parsed.path == "/api/config":
                    if not isinstance(data, dict):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Config must be an object"})
                        return
                    errors = dais_config.validate_config(data)
                    if errors:
                        self._send_json(
                            HTTPStatus.BAD_REQUEST,
                            {"error": "Invalid config payload", "errors": errors},
                        )
                        return
                    current = dais_config.load_config()
                    updated = dais_config.merge_config(current, data)
                    _restore_masked_secrets(updated, current)
                    dais_config.save_config(updated)
                    server_ref.auth_token = str(
                        updated.get("web_server", {}).get("auth_token", "")
                    ).strip()
                    if server_ref.on_config_saved is not None:
                        try:
                            server_ref.on_config_saved(updated)
                        except Exception as exc:  # noqa: BLE001
                            # Config is already saved; a failed reload callback
                            # must not kill the HTTP response mid-flight.
                            server_ref.add_event(f"⚠️ [Web] Settings saved, but reload failed: {exc}")
                    server_ref.add_event("⚙️ [Web] Settings saved & applied.")
                    self._send_json(HTTPStatus.OK, {"ok": True, "config": _mask_secrets(updated)})
                    return

                if server_ref.get_status() == "offline":
                    self._send_json(
                        HTTPStatus.SERVICE_UNAVAILABLE,
                        {"ok": False, "error": "DAIS is offline (LLM server unreachable)"},
                    )
                    return

                cmd = str(data.get("command", "")).strip()
                if not cmd:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Command cannot be empty"})
                    return

                server_ref.add_event(f"🌐 [Web] {cmd}")
                server_ref.command_queue.put(cmd)
                self._send_json(HTTPStatus.OK, {"ok": True, "command": cmd})

        return _Handler

    def start(self) -> str:
        """Starts the LAN HTTP server in a background daemon thread and returns its URL."""
        if self._httpd is not None:
            return self.lan_url
        self._httpd = ThreadingHTTPServer((self.host, self.port), self._make_handler())
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self.lan_url

    def stop(self) -> None:
        """Stops the LAN HTTP server cleanly."""
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
