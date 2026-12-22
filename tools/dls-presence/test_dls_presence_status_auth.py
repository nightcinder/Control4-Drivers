"""STATUS_REQUIRE_TOKEN=1 puts the arrival token on /status and /status.json; default off.

Each case loads a fresh copy of dls_presence with its own environment and calls the real HTTP handler.
"""

import importlib.util
import os
import secrets
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
TOKEN = secrets.token_hex(16)
PAGES = ("/status", "/status/", "/status.json")


class StatusAuth(unittest.TestCase):
    def serve(self, **env):
        with patch.dict(os.environ, {"EVENT_LOG": "", "ARRIVAL_TOKEN": TOKEN, **env}):
            if "STATUS_REQUIRE_TOKEN" not in env:
                os.environ.pop("STATUS_REQUIRE_TOKEN", None)
            spec = importlib.util.spec_from_file_location("dls_presence_status_auth", HERE / "dls_presence.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        server = ThreadingHTTPServer(("127.0.0.1", 0), module._FreshHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_port}"

    def code(self, path, header=None):
        headers = {} if header is None else {"X-Arrival-Token": header}
        try:
            with urllib.request.urlopen(urllib.request.Request(self.base + path, headers=headers), timeout=5) as r:
                return r.status
        except urllib.error.HTTPError as err:
            err.close()
            return err.code

    def assert_health_and_metrics_open(self):
        for path in ("/health", "/freshness"):
            self.assertIn(self.code(path), (200, 503), path)  # 503 = stale source, not an auth refusal
        self.assertEqual(self.code("/metrics"), 200)

    def test_default_off_serves_status_pages_without_a_token(self):
        for env in ({}, {"STATUS_REQUIRE_TOKEN": ""}, {"STATUS_REQUIRE_TOKEN": "0"}):
            self.serve(**env)
            for path in PAGES:
                with self.subTest(env=env, path=path):
                    self.assertEqual(self.code(path), 200)

    def test_on_requires_the_arrival_token_on_status_pages_only(self):
        self.serve(STATUS_REQUIRE_TOKEN="1")
        for path in PAGES:
            with self.subTest(path=path):
                self.assertEqual(self.code(path), 403)
                self.assertEqual(self.code(path, header="wrong"), 403)
                self.assertEqual(self.code(path + "?token=wrong"), 403)
                self.assertEqual(self.code(path, header=TOKEN), 200)
                self.assertEqual(self.code(f"{path}?token={TOKEN}"), 200)
        self.assert_health_and_metrics_open()

    def test_on_without_a_configured_token_refuses_status_pages(self):
        self.serve(STATUS_REQUIRE_TOKEN="1", ARRIVAL_TOKEN="")
        for path in PAGES:
            with self.subTest(path=path):
                self.assertEqual(self.code(path), 403)
        self.assert_health_and_metrics_open()


if __name__ == "__main__":
    unittest.main()
