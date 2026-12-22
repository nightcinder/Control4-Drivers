"""HTTP access checks for smarthq-bridge: shared token and JSON Content-Type.

Run: python -m unittest discover -s tools/smarthq-bridge -p "test_*.py"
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

import test_app  # noqa: F401  (installs the aiohttp and gehomesdk stand-ins)
import app

LIGHT = b'{"action":"light","level":"off"}'
JSON = {"Content-Type": "application/json"}
WRITE = "/appliances/x/command"


class HttpAuthTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        # Not connected: an accepted request ends in 503, so nothing is ever sent.
        client = patch.object(app, "_client", lambda: None)
        client.start()
        self.addCleanup(client.stop)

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
        self.assertEqual(self.request("GET", "/inventory"), 503)
        self.assertEqual(self.request("POST", WRITE, JSON, LIGHT), 503)

    def test_token_required_on_every_route_but_health(self):
        value = secrets.token_hex(16)
        self.token(value)
        reads = ("/inventory", "/appliances", "/appliances/x/state")
        bad = [{}, {"Authorization": "Bearer " + secrets.token_hex(16)}, {"Authorization": value},
               {"Authorization": "Bearer \xe9"}]
        for auth in bad:
            for path in reads:
                self.assertEqual(self.request("GET", path, auth), 401, path)
            self.assertEqual(self.request("POST", WRITE, {**JSON, **auth}, LIGHT), 401)
        good = {"Authorization": "Bearer " + value}
        for path in reads:
            self.assertEqual(self.request("GET", path, good), 503, path)
        self.assertEqual(self.request("POST", WRITE, {**JSON, **good}, LIGHT), 503)
        with patch.object(app, "load_creds", lambda: None):
            self.assertEqual(self.request("GET", "/health"), 503)

    def test_command_needs_a_json_content_type(self):
        self.token("")
        for kind in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data; boundary=x", None):
            headers = {"Content-Type": kind} if kind else {}
            self.assertEqual(self.request("POST", WRITE, headers, LIGHT), 415, kind)
        self.assertEqual(self.request("POST", WRITE, {"Content-Type": "application/json; charset=utf-8"},
                                      LIGHT), 503)


class DeployFileTests(unittest.TestCase):
    def test_deploy_files_name_the_version_that_checks_the_token(self):
        # An older image ignores the token, so a configured token would only look like protection.
        here = Path(__file__).parent
        for file, pattern in (("compose.smarthq.yml", r"image: smarthq-bridge:(\S+)"),
                              ("README.md", r"docker (?:build|run)[^\n`]*?smarthq-bridge:([0-9.]+)")):
            tags = re.findall(pattern, (here / file).read_text(encoding="utf-8"))
            self.assertEqual(set(tags), {app.VERSION}, file)


if __name__ == "__main__":
    unittest.main()
