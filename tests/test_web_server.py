import json
import os
import queue
import socket
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest.mock import patch

import dais_config
from web_server import DaisWebServer


class TestDaisWebServer(unittest.TestCase):
    def test_web_ui_status_events_and_command_submission(self) -> None:
        q: queue.Queue[str] = queue.Queue()
        server = DaisWebServer(command_queue=q, host="127.0.0.1", port=0)
        base_url = server.start()
        try:
            # 1. Root HTML UI
            with urllib.request.urlopen(f"{base_url}/", timeout=2) as resp:
                self.assertEqual(resp.status, 200)
                html = resp.read().decode("utf-8")
            self.assertIn("DAIS", html)

            # 2. Status endpoint
            server.set_status("busy")
            with urllib.request.urlopen(f"{base_url}/api/status", timeout=2) as resp:
                status_data = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(status_data["status"], "busy")

            # 3. Command submission
            req = urllib.request.Request(
                f"{base_url}/api/command",
                data=json.dumps({"command": "set volume to 30"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=2) as resp:
                post_data = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(post_data["ok"])
            self.assertEqual(q.get_nowait(), "set volume to 30")

            # 4. Events polling with since filter
            server.add_event("🤖 Assistant: Volume set.")
            with urllib.request.urlopen(f"{base_url}/api/events?since=0", timeout=2) as resp:
                ev_data = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(len(ev_data["events"]), 2)
            self.assertIn("set volume to 30", ev_data["events"][0]["text"])

            first_id = ev_data["events"][0]["id"]
            with urllib.request.urlopen(
                f"{base_url}/api/events?since={first_id}", timeout=2
            ) as resp:
                ev_delta = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(len(ev_delta["events"]), 1)
            self.assertIn("Volume set.", ev_delta["events"][0]["text"])
        finally:
            server.stop()

    def test_auth_token_enforced_when_configured(self) -> None:
        q: queue.Queue[str] = queue.Queue()
        server = DaisWebServer(
            command_queue=q,
            host="127.0.0.1",
            port=0,
            auth_token="secret-123",
        )
        base_url = server.start()
        try:
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(f"{base_url}/api/status", timeout=2)
            self.assertEqual(ctx.exception.code, 401)

            req = urllib.request.Request(
                f"{base_url}/api/status",
                headers={"Authorization": "Bearer secret-123"},
            )
            with urllib.request.urlopen(req, timeout=2) as resp:
                self.assertEqual(resp.status, 200)

            with urllib.request.urlopen(
                f"{base_url}/api/status?token=secret-123", timeout=2
            ) as resp:
                self.assertEqual(resp.status, 200)
        finally:
            server.stop()

    def test_get_and_post_config_updates_file_and_callback(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "config.json"
            saved_callbacks: list[dict] = []
            q: queue.Queue[str] = queue.Queue()
            server = DaisWebServer(
                command_queue=q,
                host="127.0.0.1",
                port=0,
                on_config_saved=saved_callbacks.append,
            )
            with patch.dict(os.environ, {"DAIS_CONFIG": str(cfg_path)}):
                base_url = server.start()
                try:
                    with urllib.request.urlopen(f"{base_url}/api/config", timeout=2) as resp:
                        cfg = json.loads(resp.read().decode("utf-8"))
                    self.assertIn("llm", cfg)

                    req = urllib.request.Request(
                        f"{base_url}/api/config",
                        data=json.dumps({"llm": {"model": "phi4-mini"}}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=2) as resp:
                        res_data = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(res_data["ok"])
                    self.assertEqual(res_data["config"]["llm"]["model"], "phi4-mini")
                    self.assertEqual(len(saved_callbacks), 1)
                    self.assertTrue(cfg_path.exists())
                finally:
                    server.stop()

    def test_get_config_masks_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "config.json"
            q: queue.Queue[str] = queue.Queue()
            server = DaisWebServer(command_queue=q, host="127.0.0.1", port=0)
            seeded = dais_config.load_config()
            seeded["llm"]["api_key"] = "sk-super-secret"
            seeded["web_server"]["auth_token"] = "tok-super-secret"
            with patch.dict(os.environ, {"DAIS_CONFIG": str(cfg_path)}):
                dais_config.save_config(seeded)
                base_url = server.start()
                try:
                    with urllib.request.urlopen(f"{base_url}/api/config", timeout=2) as resp:
                        body = resp.read().decode("utf-8")
                finally:
                    server.stop()
            self.assertNotIn("sk-super-secret", body)
            self.assertNotIn("tok-super-secret", body)
            cfg = json.loads(body)
            self.assertEqual(cfg["llm"]["api_key"], "****")
            self.assertEqual(cfg["web_server"]["auth_token"], "****")
            self.assertEqual(cfg["llm"]["model"], dais_config.DEFAULT_CONFIG["llm"]["model"])

    def test_post_config_preserves_masked_secrets_and_masks_response(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "config.json"
            q: queue.Queue[str] = queue.Queue()
            server = DaisWebServer(command_queue=q, host="127.0.0.1", port=0)
            seeded = dais_config.load_config()
            seeded["llm"]["api_key"] = "sk-stored-key"
            seeded["web_server"]["auth_token"] = "tok-stored-token"
            with patch.dict(os.environ, {"DAIS_CONFIG": str(cfg_path)}):
                dais_config.save_config(seeded)
                base_url = server.start()
                try:
                    payload = {
                        "llm": {"api_key": "****", "model": "phi4-mini"},
                        "web_server": {"auth_token": "****"},
                    }
                    req = urllib.request.Request(
                        f"{base_url}/api/config",
                        data=json.dumps(payload).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=2) as resp:
                        res_body = resp.read().decode("utf-8")
                finally:
                    server.stop()
                saved = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["llm"]["api_key"], "sk-stored-key")
            self.assertEqual(saved["web_server"]["auth_token"], "tok-stored-token")
            self.assertEqual(saved["llm"]["model"], "phi4-mini")
            self.assertNotIn("sk-stored-key", res_body)
            self.assertNotIn("tok-stored-token", res_body)
            self.assertEqual(json.loads(res_body)["config"]["llm"]["api_key"], "****")

    def test_post_config_rejects_oversized_body(self) -> None:
        q: queue.Queue[str] = queue.Queue()
        server = DaisWebServer(command_queue=q, host="127.0.0.1", port=0)
        base_url = server.start()
        try:
            actual_port = int(urllib.parse.urlparse(base_url).port)
            # Declare an oversized body but never send it: the server must
            # reject based on the Content-Length header alone, without
            # buffering anything.
            sock = socket.create_connection(("127.0.0.1", actual_port), timeout=5)
            try:
                sock.sendall(
                    b"POST /api/command HTTP/1.1\r\n"
                    b"Host: 127.0.0.1\r\n"
                    b"Content-Type: application/json\r\n"
                    b"Content-Length: 2000000\r\n"
                    b"\r\n"
                )
                response = b""
                while b"\r\n\r\n" not in response:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    response += chunk
            finally:
                sock.close()
            status_line = response.split(b"\r\n", 1)[0]
            self.assertIn(b" 413 ", status_line, msg=response[:80])
            self.assertTrue(q.empty())
        finally:
            server.stop()

    def test_post_config_rejects_invalid_payloads(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "config.json"
            q: queue.Queue[str] = queue.Queue()
            server = DaisWebServer(command_queue=q, host="127.0.0.1", port=0)
            with patch.dict(os.environ, {"DAIS_CONFIG": str(cfg_path)}):
                base_url = server.start()
                try:
                    bad_payloads = [
                        {"llm": {"timeout": "abc"}},
                        {"voice": {"wake_pattern": "([unclosed"}},
                        {"llm": "oops"},
                        {"web_server": {"port": 99999}},
                        {"voice": {"sample_rate": True}},
                        {"totally_unknown_section": {"x": 1}},
                    ]
                    for payload in bad_payloads:
                        req = urllib.request.Request(
                            f"{base_url}/api/config",
                            data=json.dumps(payload).encode("utf-8"),
                            headers={"Content-Type": "application/json"},
                            method="POST",
                        )
                        with self.assertRaises(urllib.error.HTTPError) as ctx:
                            urllib.request.urlopen(req, timeout=2)
                        self.assertEqual(ctx.exception.code, 400, msg=payload)
                        body = json.loads(ctx.exception.read().decode("utf-8"))
                        self.assertIn("errors", body)
                        self.assertTrue(len(body["errors"]) >= 1)
                finally:
                    server.stop()
            self.assertFalse(cfg_path.exists())

    def test_post_config_accepts_valid_partial_update(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "config.json"
            q: queue.Queue[str] = queue.Queue()
            server = DaisWebServer(command_queue=q, host="127.0.0.1", port=0)
            with patch.dict(os.environ, {"DAIS_CONFIG": str(cfg_path)}):
                base_url = server.start()
                try:
                    payload = {"llm": {"model": "phi4-mini"}, "voice": {"wake_pattern": "hey sack"}}
                    req = urllib.request.Request(
                        f"{base_url}/api/config",
                        data=json.dumps(payload).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=2) as resp:
                        self.assertEqual(resp.status, 200)
                finally:
                    server.stop()
                saved = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["llm"]["model"], "phi4-mini")
            self.assertEqual(saved["voice"]["wake_pattern"], "hey sack")

    def test_get_voices_endpoint(self) -> None:
        q: queue.Queue[str] = queue.Queue()
        server = DaisWebServer(
            command_queue=q,
            host="127.0.0.1",
            port=0,
            voices_provider=lambda: [("v1", "Voice One")],
        )
        base_url = server.start()
        try:
            with urllib.request.urlopen(f"{base_url}/api/voices", timeout=2) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(data["voices"], [{"id": "v1", "name": "Voice One"}])
        finally:
            server.stop()

    def test_post_stop_tts_endpoint(self) -> None:
        q: queue.Queue[str] = queue.Queue()
        called: list[bool] = []

        def _stop() -> str:
            called.append(True)
            return "Stopped speaking."

        server = DaisWebServer(
            command_queue=q,
            host="127.0.0.1",
            port=0,
            on_stop_tts=_stop,
        )
        base_url = server.start()
        try:
            req = urllib.request.Request(f"{base_url}/api/stop_tts", data=b"", method="POST")
            with urllib.request.urlopen(req, timeout=2) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(data["ok"])
            self.assertEqual(called, [True])
        finally:
            server.stop()

    def test_post_command_rejected_when_offline(self) -> None:
        q: queue.Queue[str] = queue.Queue()
        server = DaisWebServer(command_queue=q, host="127.0.0.1", port=0)
        server.set_status("offline")
        base_url = server.start()
        try:
            req = urllib.request.Request(
                f"{base_url}/api/command",
                data=json.dumps({"command": "open youtube"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=2)
            self.assertEqual(ctx.exception.code, 503)
            self.assertTrue(q.empty())
        finally:
            server.stop()

    def test_favicon_served_when_icon_exists(self) -> None:
        q: queue.Queue[str] = queue.Queue()
        server = DaisWebServer(command_queue=q, host="127.0.0.1", port=0)
        base_url = server.start()
        try:
            with urllib.request.urlopen(f"{base_url}/favicon.ico", timeout=2) as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn("image/", resp.headers.get("Content-Type", ""))
                self.assertGreater(len(resp.read()), 0)
        finally:
            server.stop()


if __name__ == "__main__":
    unittest.main()
