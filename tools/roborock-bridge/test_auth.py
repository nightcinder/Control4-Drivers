"""HTTP access checks for roborock-bridge: shared token and JSON Content-Type.

Run: python -m unittest discover -s tools/roborock-bridge -p "test_*.py"
"""
from __future__ import annotations

import http.client
import re
import secrets
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import test_app  # noqa: F401  (installs the python-roborock stand-in)
import app

COMMAND = b'{"action":"start"}'
JSON = {"Content-Type": "application/json"}


class HttpAuthTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        # No device: an accepted command ends in 409, so nothing is ever sent.
        runtime = patch.dict(app.RUNTIME, {"loop": None, "props": None})
        runtime.start()
        self.addCleanup(runtime.stop)
        state = patch.object(app, "state_payload", lambda: (200, {}))
        state.start()
        self.addCleanup(state.stop)

    def request(self, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            return conn.getresponse().status
        finally:
            conn.close()

    def token(self, value):
        patcher = patch.object(app, "TOKEN", value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_no_token_configured_keeps_the_api_open(self):
        self.token("")
        self.assertEqual(self.request("GET", "/state"), 200)
        self.assertEqual(self.request("POST", "/command", JSON, COMMAND), 409)

    def test_token_required_on_state_and_command(self):
        value = secrets.token_hex(16)
        self.token(value)
        bad = [{}, {"Authorization": "Bearer " + secrets.token_hex(16)}, {"Authorization": value},
               {"Authorization": "Bearer " + value + "x"}, {"Authorization": "Bearer \xe9"}]
        for auth in bad:
            self.assertEqual(self.request("GET", "/state", auth), 401)
            self.assertEqual(self.request("POST", "/command", {**JSON, **auth}, COMMAND), 401)
        good = {"Authorization": "Bearer " + value}
        self.assertEqual(self.request("GET", "/state", good), 200)
        self.assertEqual(self.request("POST", "/command", {**JSON, **good}, COMMAND), 409)

    def test_health_stays_open_for_the_healthcheck(self):
        self.token(secrets.token_hex(16))
        self.assertIn(self.request("GET", "/health"), (200, 503))

    def test_command_needs_a_json_content_type(self):
        # A web page can send these three without a CORS preflight.
        self.token("")
        for kind in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data; boundary=x",
                     "text/plain; application/json", None):
            headers = {"Content-Type": kind} if kind else {}
            self.assertEqual(self.request("POST", "/command", headers, COMMAND), 415, kind)
        for kind in ("application/json; charset=utf-8", "Application/JSON"):
            self.assertEqual(self.request("POST", "/command", {"Content-Type": kind}, COMMAND), 409, kind)


class DeployFileTests(unittest.TestCase):
    def test_deploy_files_name_the_version_that_checks_the_token(self):
        # An older image ignores the token, so a configured token would only look like protection.
        here = Path(__file__).parent
        for file, pattern in (("compose.roborock.yml", r"image: roborock-bridge:(\S+)"),
                              ("README.md", r"docker (?:build|run)[^\n`]*?roborock-bridge:([0-9.]+)")):
            tags = re.findall(pattern, (here / file).read_text(encoding="utf-8"))
            self.assertEqual(set(tags), {app.VERSION}, file)


if __name__ == "__main__":
    unittest.main()
