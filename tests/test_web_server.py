import json
import queue
import unittest
import urllib.error
import urllib.request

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


if __name__ == "__main__":
    unittest.main()
