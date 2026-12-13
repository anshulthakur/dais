"""Lightweight LAN web server for remote access to DAIS from any device on the network."""

import json
import queue
import socket
import threading
import urllib.parse
from collections import deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

WEB_UI_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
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
    .dot.stopped { background: var(--muted); }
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
    <div class="status">
      <span id="dot" class="dot"></span>
      <span id="statusText">standby</span>
    </div>
  </header>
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
    const urlToken = new URLSearchParams(window.location.search).get("token") || "";
    let lastId = 0;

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
        if (!res.ok) return;
        const data = await res.json();
        statusTextEl.textContent = data.status || "standby";
        dotEl.className = "dot " + (data.status || "standby");
        for (const ev of (data.events || [])) {
          if (ev.id > lastId) {
            lastId = ev.id;
            appendMsg(ev.text);
          }
        }
      } catch (_) {}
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


class DaisWebServer:
    """Thread-safe HTTP server exposing DAIS status, chat log, and command submission on LAN."""

    def __init__(
        self,
        command_queue: queue.Queue[str],
        host: str = "0.0.0.0",
        port: int = 8765,
        auth_token: str = "",
    ) -> None:
        self.command_queue = command_queue
        self.host = host
        self.port = int(port)
        self.auth_token = auth_token.strip()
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

                if not server_ref._is_authorized(self):
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized"})
                    return

                if parsed.path == "/api/status":
                    self._send_json(
                        HTTPStatus.OK,
                        {"status": server_ref.get_status(), "lan_url": server_ref.lan_url},
                    )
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
                if parsed.path != "/api/command":
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
                    return

                if not server_ref._is_authorized(self):
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized"})
                    return

                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    raw = self.rfile.read(length).decode("utf-8")
                    data = json.loads(raw) if raw else {}
                except (ValueError, json.JSONDecodeError):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON"})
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
