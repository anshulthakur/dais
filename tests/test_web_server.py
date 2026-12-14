import json
import os
import queue
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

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
