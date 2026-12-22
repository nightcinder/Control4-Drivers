#!/usr/bin/env python3
"""Regression tests for shield_nowplaying.py.

Plex for Android TV 2026.24.0 plays through AudioTrack but registers no MediaSession.
The only active session on the Shield is then an old paused Spotify session, so the
poller reported Spotify while the Plex app was in front and playing. These tests pin
the fix: a session from an app that is not in front and is not playing is stale; the
app in front decides, and the media server fills in its title.

BridgeTls checks the pinned https connection to the bridge against a real TLS server on loopback.
It makes a throwaway key and certificate with the openssl command.
"""

import hashlib
import http.server
import json
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shield_nowplaying as poller  # noqa: E402

SHIELD = {"room": "Downstairs", "host": "192.0.2.20"}
PLEX_CFG = {"plex": {"url": "http://plex.invalid:32400"}}

# One active session from another app. state=2 is paused, 3 is playing.
DUMPSYS = """MEDIA SESSION SERVICE (dumpsys media_session)

8 sessions listeners.
Global priority session is null
User Records:
Record for full_user=0
  Volume key long-press listener: null
  Media key listener: null
  Sessions Stack - have 1 sessions:
    androidx.media3.session.id. com.example.music/androidx.media3.session.id. (userId=0)
      ownerPid=7245, ownerUid=10092, userId=0
      package=com.example.music
      active=true
      flags=3
      state=PlaybackState {state=%d, position=5572, buffered position=0, speed=0.0, updated=481299461, actions=3125244, custom actions=[], active item id=0, error=null}
      metadata: size=24, description=Example Song, Example Artist, null
"""

PAUSED = DUMPSYS % 2
PLAYING = DUMPSYS % 3


class FakePlex:
    """Stands in for fetch_plex. Records calls and returns one fixed session."""

    def __init__(self, session):
        self.session = session
        self.calls = []

    def __call__(self, sec, shield_ip):
        self.calls.append(shield_ip)
        return self.session


class ForegroundWins(unittest.TestCase):
    def setUp(self):
        self._orig_fetch_plex = poller.fetch_plex

    def tearDown(self):
        poller.fetch_plex = self._orig_fetch_plex

    def info(self, text, foreground, plex_session=None):
        fake = FakePlex(plex_session)
        poller.fetch_plex = fake
        return poller.room_info(PLEX_CFG, SHIELD, text, foreground, {}, quiet=True)

    def test_plex_in_front_without_session_uses_plex_title(self):
        info = self.info(PAUSED, "com.plexapp.android",
                         {"title": "Example Show", "artist": "S3E6 - Denials", "playing": True})
        self.assertEqual(info["title"], "Example Show")
        self.assertEqual(info["artist"], "S3E6 - Denials")
        self.assertEqual(info["app"], "Plex")
        self.assertTrue(info["playing"])
        self.assertTrue(info["enriched"])
        self.assertEqual(info["source"], "plex")

    def test_plex_in_front_without_server_session_drops_stale_title(self):
        info = self.info(PAUSED, "com.plexapp.android", None)
        self.assertEqual(info["title"], "")
        self.assertEqual(info["app"], "Plex")
        self.assertFalse(info["playing"])

    def test_playing_other_app_session_is_not_stale(self):
        info = self.info(PLAYING, "com.plexapp.android")
        self.assertEqual(info["package"], "com.example.music")
        self.assertEqual(info["title"], "Example Song")
        self.assertTrue(info["playing"])

    def test_same_app_session_is_kept(self):
        info = self.info(PAUSED, "com.example.music")
        self.assertEqual(info["title"], "Example Song")
        self.assertFalse(info["playing"])

    def test_unknown_foreground_keeps_session(self):
        info = self.info(PAUSED, None)
        self.assertEqual(info["title"], "Example Song")

    def test_home_screen_drops_paused_session(self):
        info = self.info(PAUSED, "com.google.android.tvlauncher", None)
        self.assertEqual(info["title"], "")
        self.assertEqual(info["app"], "")

    def test_home_screen_keeps_playing_music(self):
        info = self.info(PLAYING, "com.google.android.tvlauncher")
        self.assertEqual(info["title"], "Example Song")
        self.assertTrue(info["playing"])

    def test_youtube_in_front_drops_stale_spotify(self):
        info = self.info(PAUSED, "com.google.android.youtube.tv", None)
        self.assertEqual(info["title"], "")
        self.assertEqual(info["app"], "YouTube")


INFO = {"title": "Example Song", "artist": "Example Artist", "app": "Spotify", "playing": True}


class RecordingServer(http.server.ThreadingHTTPServer):
    """A bridge stand-in. Records requests, and every byte that arrives after the TLS handshake."""

    def __init__(self, context=None):
        self.context = context
        self.requests = []
        self.received = b""
        self.done = threading.Event()   # one connection has ended
        super().__init__(("127.0.0.1", 0), BridgeHandler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def base_url(self):
        scheme = "https" if self.context else "http"
        return f"{scheme}://127.0.0.1:{self.server_address[1]}"

    def handle_error(self, request, client_address):
        pass

    def stop(self):
        self.shutdown()
        self.server_close()


class RecordingReader:
    """Wraps the request stream, so that a partial request is recorded too."""

    def __init__(self, server, raw):
        self.server, self.raw = server, raw

    def readline(self, limit=-1):
        data = self.raw.readline(limit)
        self.server.received += data
        return data

    def __getattr__(self, name):
        return getattr(self.raw, name)


class BridgeHandler(http.server.BaseHTTPRequestHandler):
    def setup(self):
        if self.server.context:
            self.request = self.server.context.wrap_socket(self.request, server_side=True)
        super().setup()
        self.rfile = RecordingReader(self.server, self.rfile)

    def finish(self):
        super().finish()
        self.request.close()
        self.server.done.set()

    def reply(self):
        self.server.requests.append((self.command, self.path, self.headers.get("Authorization")))
        body = json.dumps({"ok": True, "active_room": "Upstairs"}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = reply

    def log_message(self, *args):
        pass


class BridgeTls(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            cert, key = os.path.join(tmp, "cert.pem"), os.path.join(tmp, "key.pem")
            subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                            "-nodes", "-days", "7300", "-subj", "/CN=test", "-keyout", key, "-out", cert],
                           check=True, capture_output=True)
            shown = subprocess.run(["openssl", "x509", "-in", cert, "-noout", "-fingerprint", "-sha256"],
                                   check=True, capture_output=True, text=True).stdout
            cls.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            cls.context.load_cert_chain(cert, key)
        cls.pin = shown.strip().split("=", 1)[1]   # as openssl shows it: AA:BB:...
        cls.wrong_pin = hashlib.sha256(b"another certificate").hexdigest()

    def server(self, context=None):
        srv = RecordingServer(context)
        self.addCleanup(srv.stop)
        return srv

    def cfg(self, srv, pin=None):
        cfg = {"bridge_base_url": srv.base_url()}
        if pin is not None:
            cfg["bridge_fingerprint"] = pin
        return cfg

    def quiet_post(self, cfg):
        """post_state with its log line returned instead of printed."""
        lines, orig = [], poller.log
        poller.log = lines.append
        try:
            return poller.post_state(cfg, "test-token", "Upstairs", INFO), lines
        finally:
            poller.log = orig

    def test_right_pin_works_for_both_calls(self):
        srv = self.server(self.context)
        self.assertEqual(self.quiet_post(self.cfg(srv, self.pin)), (True, []))
        status = poller.bridge_call(self.cfg(srv, self.pin), "test-token", "GET", "/v1/status")
        self.assertEqual(status["active_room"], "Upstairs")
        poller.bridge_call(self.cfg(srv, self.pin), "test-token", "POST", "/v1/command/set_active_room",
                           {"room": "Upstairs"})
        self.assertEqual([r[0] for r in srv.requests], ["POST", "GET", "POST"])
        self.assertTrue(srv.requests[0][1].startswith("/v1/nowplaying?room=Upstairs&title=Example+Song"))
        self.assertEqual(srv.requests[1][1], "/v1/status")
        self.assertEqual(srv.requests[2][1], "/v1/command/set_active_room?room=Upstairs")
        self.assertEqual({r[2] for r in srv.requests}, {"Bearer test-token"})

    def test_pin_without_colons_and_in_any_case_works(self):
        srv = self.server(self.context)
        for pin in (self.pin.lower(), self.pin.replace(":", ""), self.pin.replace(":", "").lower()):
            self.assertTrue(self.quiet_post(self.cfg(srv, pin))[0], pin)

    def test_wrong_pin_sends_no_request_bytes(self):
        srv = self.server(self.context)
        ok, lines = self.quiet_post(self.cfg(srv, self.wrong_pin))
        self.assertFalse(ok)
        self.assertIn("certificate changed", lines[0])
        self.assertTrue(srv.done.wait(5), "the server saw the connection end")
        srv.done.clear()
        with self.assertRaises(OSError):
            poller.bridge_call(self.cfg(srv, self.wrong_pin), "test-token", "GET", "/v1/status")
        self.assertTrue(srv.done.wait(5), "the server saw the connection end")
        self.assertEqual(srv.received, b"")
        self.assertEqual(srv.requests, [])

    def test_https_without_a_pin_connects_to_nothing(self):
        with socket.create_server(("127.0.0.1", 0)) as listener:
            listener.settimeout(0.3)
            cfg = {"bridge_base_url": f"https://127.0.0.1:{listener.getsockname()[1]}"}
            with self.assertRaises(ValueError):
                poller.bridge_call(cfg, "test-token", "GET", "/v1/status")
            with self.assertRaises(TimeoutError):
                listener.accept()

    def test_http_works_without_a_pin(self):
        srv = self.server()
        self.assertEqual(self.quiet_post(self.cfg(srv)), (True, []))
        self.assertEqual(poller.bridge_call(self.cfg(srv), "test-token", "GET", "/v1/status")["ok"], True)
        self.assertEqual({r[2] for r in srv.requests}, {"Bearer test-token"})


class BridgeConfig(unittest.TestCase):
    def load(self, **extra):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(dict({"adb": "adb", "shields": []}, **extra), f)
            return poller.load_config(path)

    def test_https_needs_a_valid_fingerprint(self):
        for url in ("https://bridge.invalid:8767", "HTTPS://bridge.invalid:8767"):
            for pin in (None, "", "TLS_FINGERPRINT_PROPERTY_OF_THE_DRIVER", "ab" * 31, "ab" * 33):
                with self.assertRaisesRegex(ValueError, "bridge_fingerprint"):
                    self.load(bridge_base_url=url, bridge_fingerprint=pin)
        self.load(bridge_base_url="https://bridge.invalid:8767", bridge_fingerprint="AB:" * 31 + "AB")

    def test_http_needs_no_fingerprint(self):
        self.load(bridge_base_url="http://bridge.invalid:8765")


if __name__ == "__main__":
    unittest.main()
