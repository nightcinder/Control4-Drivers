"""The TLS port for `POST /alarm`, ALARM_TOKEN and ALARM_PLAIN, over real sockets with a throwaway certificate.

Each case loads a fresh copy of dls_presence with its own environment. `openssl` makes the certificates at run time.
"""

import contextlib
import http.client
import importlib.util
import io
import json
import os
import secrets
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "dls-brain"))

ARRIVAL = secrets.token_hex(16)
ALARM = secrets.token_hex(16)
SETTINGS = ("ALARM_TOKEN", "ALARM_PLAIN", "ALARM_TLS_PORT", "ALARM_TLS_CERT", "ALARM_TLS_KEY", "STATUS_REQUIRE_TOKEN")


def openssl(*args):
    return subprocess.run(["openssl", *args], check=True, capture_output=True, text=True).stdout


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def client_context():
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # the real clients pin the certificate; the fingerprint has its own case
    return ctx


def request(port, method, path, token=None, body=b"", *, tls):
    if tls:
        conn = http.client.HTTPSConnection("127.0.0.1", port, timeout=5, context=client_context())
    else:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, path, body or None, {} if token is None else {"X-Arrival-Token": token})
        reply = conn.getresponse()
        return reply.status, reply.read()
    finally:
        conn.close()


def alarm(port, token, *, tls, path="/alarm"):
    report = {"next_alarm_ms": None, "package": None, "sent_at_ms": int(time.time() * 1000)}
    return request(port, "POST", path, token, json.dumps(report).encode(), tls=tls)[0]


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.dir = Path(tmp.name)
        cls.cert, cls.key = cls.make_certificate("server")

    @classmethod
    def make_certificate(cls, name):
        cert, key = str(cls.dir / f"{name}.crt"), str(cls.dir / f"{name}.key")
        openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "2",
                "-subj", "/CN=dls-presence-test", "-keyout", key, "-out", cert)
        return cert, key

    def load(self, **env):
        """A fresh module; settings not given are unset."""
        with patch.dict(os.environ, {"EVENT_LOG": "", "ARRIVAL_TOKEN": ARRIVAL, "FRESH_BIND": "127.0.0.1"}):
            for name in SETTINGS:
                os.environ.pop(name, None)
            os.environ.update(env)
            spec = importlib.util.spec_from_file_location("dls_presence_alarm_tls", HERE / "dls_presence.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        module._dls2 = Mock(adapter=None)
        module._dls2.config.location.tz = ZoneInfo("America/New_York")
        module._dls2.wake_alarm_status.return_value = None
        module._dls2.health.return_value = {}
        patcher = patch("builtins.print")
        self.output = patcher.start()
        self.addCleanup(patcher.stop)
        return module

    def tls_env(self, **env):
        return {"ALARM_TLS_PORT": str(free_port()), "ALARM_TLS_CERT": self.cert, "ALARM_TLS_KEY": self.key, **env}

    def stop_later(self, server):
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def plain(self, module):
        server = module.ThreadingHTTPServer(("127.0.0.1", 0), module._FreshHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.stop_later(server)
        return server.server_port

    def tls(self, module):
        server = module.start_alarm_tls()
        self.assertIsNotNone(server, self.output.call_args_list)
        self.stop_later(server)
        return server.server_port

    def lines(self):
        return [" ".join(str(part) for part in call.args) for call in self.output.call_args_list]


class TlsPort(Base):
    def test_alarm_is_accepted_over_tls(self):
        module = self.load(**self.tls_env())
        port = self.tls(module)
        self.assertEqual(alarm(port, ARRIVAL, tls=True), 200)
        self.assertEqual(alarm(port, None, tls=True, path=f"/alarm?token={ARRIVAL}"), 200)
        self.assertEqual(module._dls2.submit.call_count, 2)
        for token in (None, "wrong"):
            self.assertEqual(alarm(port, token, tls=True), 403)
        self.assertEqual(module._dls2.submit.call_count, 2)

    def test_tls_1_2_is_the_floor(self):
        module = self.load(**self.tls_env())
        server = module.start_alarm_tls()
        self.stop_later(server)
        self.assertEqual(server.socket.context.minimum_version, ssl.TLSVersion.TLSv1_2)
        ctx = client_context()
        ctx.maximum_version = ssl.TLSVersion.TLSv1_2
        with socket.create_connection(server.server_address, timeout=5) as raw, ctx.wrap_socket(raw) as sock:
            self.assertEqual(sock.version(), "TLSv1.2")

    def test_every_other_path_and_method_is_404(self):
        module = self.load(**self.tls_env())
        port = self.tls(module)
        for path in ("/", "/alarm", "/health", "/freshness", "/state", "/status", "/status.json", "/metrics"):
            with self.subTest(method="GET", path=path):
                self.assertEqual(request(port, "GET", path, ARRIVAL, tls=True)[0], 404)
        for method in ("HEAD", "PUT", "DELETE", "PATCH", "OPTIONS", "BREW"):
            with self.subTest(method=method):
                self.assertEqual(request(port, method, "/alarm", ARRIVAL, tls=True)[0], 404)
        for path in ("/", "/arrival", "/alarm/", "/status"):
            with self.subTest(method="POST", path=path):
                self.assertEqual(request(port, "POST", path, ARRIVAL, tls=True)[0], 404)
        module._dls2.submit.assert_not_called()
        self.assertIsNone(module._last_arrival)

    def test_a_silent_client_does_not_block_the_next_one_and_is_dropped(self):
        module = self.load(**self.tls_env())
        port = self.tls(module)
        with patch.object(module._AlarmTlsHandler, "timeout", 1.5), \
                contextlib.redirect_stderr(io.StringIO()) as errors, \
                socket.create_connection(("127.0.0.1", port), timeout=10) as silent:
            time.sleep(0.2)  # let the server accept it first
            started = time.monotonic()
            self.assertEqual(alarm(port, ARRIVAL, tls=True), 200)
            self.assertLess(time.monotonic() - started, 1.0)
            self.assertEqual(silent.recv(1), b"")  # closed by the server, not by the 10 s client timeout
            self.assertLess(time.monotonic() - started, 6)
        self.assertEqual(errors.getvalue(), "")
        self.assertEqual(module._AlarmTlsHandler.timeout, 10)

    def test_plain_http_on_the_tls_port_reaches_no_handler(self):
        module = self.load(**self.tls_env())
        port = self.tls(module)
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            with socket.create_connection(("127.0.0.1", port), timeout=5) as client:
                client.sendall(b"POST /alarm HTTP/1.1\r\nContent-Length: 0\r\n\r\n")
                with contextlib.suppress(ConnectionError):
                    self.assertNotIn(b"HTTP/", client.recv(4096))
            self.assertEqual(alarm(port, ARRIVAL, tls=True), 200)
        self.assertEqual(errors.getvalue(), "")
        module._dls2.submit.assert_called_once()


class BadSettings(Base):
    def assert_tls_off_and_plain_works(self, env, *, step="certificate or key"):
        module = self.load(**env)
        port = self.plain(module)
        self.assertIsNone(module.start_alarm_tls())
        lines = self.lines()
        self.assertEqual(len(lines), 1, lines)
        self.assertTrue(lines[0].startswith(f"alarm TLS off: {step}: "), lines[0])
        self.assertNotIn("\n", lines[0])
        for secret_line in Path(self.key).read_text().splitlines()[1:-1]:
            self.assertNotIn(secret_line, lines[0])
        self.assertIsNone(module._status_snapshot()["alarm_tls"])
        self.assertEqual(alarm(port, ARRIVAL, tls=False), 200)

    def test_bad_certificate_or_key(self):
        _, other_key = self.make_certificate("other")
        locked = str(self.dir / "locked.key")
        openssl("pkey", "-in", self.key, "-aes256", "-passout", f"pass:{secrets.token_hex(8)}", "-out", locked)
        garbage = self.dir / "garbage.pem"
        garbage.write_bytes(b"\xff\x00 not a certificate\n")
        missing = str(self.dir / "missing.pem")
        cases = {
            "certificate unset": {"ALARM_TLS_CERT": ""},
            "key unset": {"ALARM_TLS_KEY": ""},
            "certificate missing": {"ALARM_TLS_CERT": missing},
            "key missing": {"ALARM_TLS_KEY": missing},
            "certificate is a folder (Docker makes one for a missing mount)": {"ALARM_TLS_CERT": str(self.dir)},
            "key is a folder": {"ALARM_TLS_KEY": str(self.dir)},
            "certificate is garbage": {"ALARM_TLS_CERT": str(garbage)},
            "key is garbage": {"ALARM_TLS_KEY": str(garbage)},
            "key of another certificate": {"ALARM_TLS_KEY": other_key},
            "key with a passphrase": {"ALARM_TLS_KEY": locked},
        }
        for name, change in cases.items():
            with self.subTest(name):
                self.assert_tls_off_and_plain_works(self.tls_env(**change))

    @unittest.skipIf(not hasattr(os, "geteuid") or os.geteuid() == 0, "root reads a mode 000 file")
    def test_unreadable_key(self):
        unreadable = self.dir / "unreadable.key"
        unreadable.write_bytes(Path(self.key).read_bytes())
        unreadable.chmod(0)
        self.assert_tls_off_and_plain_works(self.tls_env(ALARM_TLS_KEY=str(unreadable)))

    def test_bad_port(self):
        self.assert_tls_off_and_plain_works(self.tls_env(ALARM_TLS_PORT="87x4"), step="ALARM_TLS_PORT")
        self.assert_tls_off_and_plain_works(self.tls_env(ALARM_TLS_PORT="70000"), step="listener")

    def test_port_in_use(self):
        with socket.socket() as taken:
            taken.bind(("127.0.0.1", 0))
            taken.listen()
            self.assert_tls_off_and_plain_works(
                self.tls_env(ALARM_TLS_PORT=str(taken.getsockname()[1])), step="listener")


class Tokens(Base):
    def check(self, env, *, accepted, refused):
        module = self.load(**self.tls_env(**env))
        ports = ((self.plain(module), False), (self.tls(module), True))
        for port, tls in ports:
            with self.subTest(tls=tls):
                self.assertEqual(alarm(port, accepted, tls=tls), 200)
                for token in refused:
                    self.assertEqual(alarm(port, token, tls=tls), 403)
        return module, ports[0][0]

    def test_without_alarm_token_the_arrival_token_works(self):
        self.check({}, accepted=ARRIVAL, refused=(ALARM, "", None))

    def test_alarm_token_replaces_the_arrival_token_on_alarm_only(self):
        module, port = self.check({"ALARM_TOKEN": ALARM}, accepted=ALARM, refused=(ARRIVAL, "", None))
        self.assertEqual(request(port, "POST", "/arrival", ALARM, tls=False)[0], 403)
        self.assertEqual(request(port, "POST", f"/arrival?token={ALARM}", tls=False)[0], 403)
        self.assertIsNone(module._last_arrival)
        self.assertEqual(request(port, "GET", "/state", ALARM, tls=False)[0], 403)
        self.assertEqual(request(port, "GET", "/state", ARRIVAL, tls=False)[0], 200)
        self.assertEqual(request(port, "POST", "/arrival", ARRIVAL, tls=False)[0], 200)

    def test_alarm_token_works_without_an_arrival_token(self):
        self.check({"ALARM_TOKEN": ALARM, "ARRIVAL_TOKEN": ""}, accepted=ALARM, refused=("", None))


class PlainAlarmOff(Base):
    def test_plain_alarm_is_403_and_tls_still_works(self):
        module = self.load(**self.tls_env(ALARM_PLAIN="0"))
        plain, tls = self.plain(module), self.tls(module)
        self.assertEqual(alarm(plain, ARRIVAL, tls=False), 403)
        module._dls2.submit.assert_not_called()
        self.assertEqual(alarm(tls, ARRIVAL, tls=True), 200)
        module._dls2.submit.assert_called_once()
        self.assertEqual(request(plain, "POST", "/arrival", ARRIVAL, tls=False)[0], 200)

    def test_plain_alarm_stays_off_when_tls_fails(self):
        module = self.load(**self.tls_env(ALARM_PLAIN="0", ALARM_TLS_KEY=""))
        self.assertIsNone(module.start_alarm_tls())
        self.assertEqual(alarm(self.plain(module), ARRIVAL, tls=False), 403)


class Status(Base):
    def openssl_fingerprint(self, cert):
        return openssl("x509", "-in", cert, "-noout", "-fingerprint", "-sha256").strip().split("=", 1)[1]

    def test_status_shows_port_and_the_openssl_fingerprint(self):
        other, _ = self.make_certificate("chain")
        with_text = self.dir / "with-text.crt"  # text before the certificate and a second one after it
        with_text.write_text(openssl("x509", "-in", self.cert, "-text") + Path(other).read_text())
        for cert in (self.cert, str(with_text)):
            with self.subTest(cert=Path(cert).name):
                expected = self.openssl_fingerprint(cert)
                module = self.load(**self.tls_env(ALARM_TLS_CERT=cert))
                plain, tls = self.plain(module), self.tls(module)
                status, body = request(plain, "GET", "/status.json", tls=False)
                self.assertEqual((status, json.loads(body)["alarm_tls"]), (200, {"port": tls, "fingerprint": expected}))
                page = request(plain, "GET", "/status", tls=False)[1].decode()
                self.assertIn(f"wake light TLS: port {tls}, certificate SHA-256 <code>{expected}</code>", page)
                with client_context().wrap_socket(socket.create_connection(("127.0.0.1", tls), timeout=5)) as sock:
                    served = module.hashlib.sha256(sock.getpeercert(True)).hexdigest()
                self.assertEqual(served, expected.replace(":", "").lower())

    def test_status_keeps_its_token_rule(self):
        module = self.load(**self.tls_env(STATUS_REQUIRE_TOKEN="1", ALARM_TOKEN=ALARM))
        plain = self.plain(module)
        self.tls(module)
        for path in ("/status", "/status.json"):
            with self.subTest(path=path):
                self.assertEqual(request(plain, "GET", path, tls=False)[0], 403)
                self.assertEqual(request(plain, "GET", path, ALARM, tls=False)[0], 403)
                self.assertEqual(request(plain, "GET", path, ARRIVAL, tls=False)[0], 200)


class Defaults(Base):
    def test_no_new_settings_behaves_as_before(self):
        module = self.load()
        self.assertIsNone(module.start_alarm_tls())
        self.assertEqual(self.lines(), [])
        port = self.plain(module)
        self.assertEqual(alarm(port, ARRIVAL, tls=False), 200)
        self.assertEqual(alarm(port, ALARM, tls=False), 403)
        self.assertIsNone(module._status_snapshot()["alarm_tls"])
        self.assertIn("wake light TLS: off", request(port, "GET", "/status", tls=False)[1].decode())

    def test_port_zero_or_empty_is_off_even_with_a_certificate(self):
        for value in ("0", "", " "):
            with self.subTest(value=value):
                module = self.load(**self.tls_env(ALARM_TLS_PORT=value))
                self.assertIsNone(module.start_alarm_tls())
                self.assertEqual(self.lines(), [])


class Main(Base):
    """main() starts the plain port, then TLS, and goes on to the household loop whatever TLS does."""

    def run_main(self, env):
        plain = free_port()
        module = self.load(FRESH_PORT=str(plain), **env)
        servers = []

        class Recorded(module.ThreadingHTTPServer):
            def __init__(server, *args):
                super().__init__(*args)
                servers.append(server)

        with patch.object(module, "ThreadingHTTPServer", Recorded), patch.object(module, "start_dls2"), \
                patch.object(module, "start_sensors"), patch.object(module, "household_loop") as household, \
                patch.object(signal, "signal"), patch.object(sys, "argv", ["dls_presence.py"]):
            module.main()
        for server in servers:
            self.stop_later(server)
        household.assert_called_once_with()
        return plain, servers

    def test_main_starts_both_listeners(self):
        env = self.tls_env()
        plain, servers = self.run_main(env)
        self.assertEqual([s.server_port for s in servers], [plain, int(env["ALARM_TLS_PORT"])])
        self.assertEqual(alarm(plain, ARRIVAL, tls=False), 200)
        self.assertEqual(alarm(int(env["ALARM_TLS_PORT"]), ARRIVAL, tls=True), 200)

    def test_main_goes_on_with_a_bad_key(self):
        plain, servers = self.run_main(self.tls_env(ALARM_TLS_KEY=str(self.dir)))
        self.assertEqual([s.server_port for s in servers], [plain])
        self.assertEqual(alarm(plain, ARRIVAL, tls=False), 200)


if __name__ == "__main__":
    unittest.main()
