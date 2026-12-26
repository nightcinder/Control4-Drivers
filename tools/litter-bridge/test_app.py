import asyncio
import os
import socket
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from unittest import mock

from pylitterbot.enums import LitterBoxStatus

import app


class FakeAct:
    def __init__(self, ts_iso, action):
        self.timestamp = datetime.fromisoformat(ts_iso).replace(tzinfo=timezone.utc)
        self.action = action


class FakeRobot:
    def __init__(self, activities):
        self._activities = activities

    async def get_activity_history(self, limit=100, start=None):
        return self._activities


class ScanActivityTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_state_file = app.STATE_FILE
        app.STATE_FILE = os.path.join(self._tmp.name, "state.json")
        with app.lock:
            app.STATE.update(
                visits_since_reset=0,
                last_visit_ts=None,
                last_cycle_end_ts=None,
                activity_hw=datetime(2026, 11, 16, 1, 0, 0, tzinfo=timezone.utc).timestamp(),
                visit_open=False,
            )

    def tearDown(self):
        app.STATE_FILE = self._orig_state_file
        self._tmp.cleanup()

    def test_cd_plus_late_weight_counts_once_and_weight_only_counts_second(self):
        # Replays the real 2026-11-16 01:57..04:36 UTC events:
        # Visit 1: CD at 01:57:04, weight 167s later at 01:59:51, clean cycle at 02:02:52..02:06:24.
        # Visit 2: no CD, weight only at 04:27:10, clean cycle at 04:32:22..04:36:11.
        acts = [
            FakeAct("2026-11-16T04:36:11", LitterBoxStatus.CLEAN_CYCLE_COMPLETE),
            FakeAct("2026-11-16T04:35:07", LitterBoxStatus.CAT_SENSOR_INTERRUPTED),
            FakeAct("2026-11-16T04:32:22", LitterBoxStatus.CLEAN_CYCLE),
            FakeAct("2026-11-16T04:27:10", "Pet Weight Recorded: 11.65 lbs"),
            FakeAct("2026-11-16T02:06:24", LitterBoxStatus.CLEAN_CYCLE_COMPLETE),
            FakeAct("2026-11-16T02:02:52", LitterBoxStatus.CLEAN_CYCLE),
            FakeAct("2026-11-16T01:59:51", "Pet Weight Recorded: 16.42 lbs"),
            FakeAct("2026-11-16T01:58:04", "Pet Weight Recorded: 16.39 lbs"),
            FakeAct("2026-11-16T01:57:04", LitterBoxStatus.CAT_DETECTED),
        ]
        asyncio.run(app.scan_activity(FakeRobot(acts)))
        self.assertEqual(app.STATE["visits_since_reset"], 2)
        self.assertEqual(
            app.STATE["last_visit_ts"],
            datetime(2026, 11, 16, 4, 27, 10, tzinfo=timezone.utc).timestamp(),
        )
        self.assertFalse(app.STATE["visit_open"])

    def test_empty_clean_cycle_not_counted(self):
        acts = [
            FakeAct("2026-11-16T02:07:00", LitterBoxStatus.CLEAN_CYCLE_COMPLETE),
            FakeAct("2026-11-16T02:02:30", LitterBoxStatus.CLEAN_CYCLE),
        ]
        asyncio.run(app.scan_activity(FakeRobot(acts)))
        self.assertEqual(app.STATE["visits_since_reset"], 0)

    def test_back_to_back_visits_separated_by_cycle_within_visit_gap(self):
        acts = [
            FakeAct("2026-11-16T02:00:00", LitterBoxStatus.CAT_DETECTED),
            FakeAct("2026-11-16T02:03:30", "Pet Weight Recorded: 16.45 lbs"),
            FakeAct("2026-11-16T02:06:30", LitterBoxStatus.CLEAN_CYCLE),
            FakeAct("2026-11-16T02:09:30", LitterBoxStatus.CLEAN_CYCLE_COMPLETE),
            # Second visit 400s (< VISIT_GAP 600s) after previous weight, after cycle completed
            FakeAct("2026-11-16T02:10:10", "Pet Weight Recorded: 11.65 lbs"),
        ]
        asyncio.run(app.scan_activity(FakeRobot(acts)))
        self.assertEqual(app.STATE["visits_since_reset"], 2)

    def test_repeated_weights_without_cycle_within_gap_count_once(self):
        acts = [
            FakeAct("2026-11-16T02:00:00", "Pet Weight Recorded: 16.41 lbs"),
            FakeAct("2026-11-16T02:01:04", "Pet Weight Recorded: 16.17 lbs"),
            FakeAct("2026-11-16T02:06:33", "Pet Weight Recorded: 16.17 lbs"),
            FakeAct("2026-11-16T02:08:11", "Pet Weight Recorded: 16.34 lbs"),
        ]
        asyncio.run(app.scan_activity(FakeRobot(acts)))
        self.assertEqual(app.STATE["visits_since_reset"], 1)

    def test_reset_visits_clears_counter_and_visit_open(self):
        with app.lock:
            app.STATE["visits_since_reset"] = 2
            app.STATE["visit_open"] = True
        code, body = app.reset_visits()
        self.assertEqual(code, 200)
        self.assertEqual(body["visits_since_reset"], 0)
        self.assertEqual(app.STATE["visits_since_reset"], 0)
        self.assertFalse(app.STATE["visit_open"])


class HttpRequestTests(unittest.TestCase):
    """Raw-socket tests against a local server on an ephemeral port (no live service)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_state_file = app.STATE_FILE
        app.STATE_FILE = os.path.join(self._tmp.name, "state.json")
        with app.lock:
            app.STATE.update(visits_since_reset=3, visit_open=True)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        app.STATE_FILE = self._orig_state_file
        self._tmp.cleanup()

    def _send_and_read(self, payload, wait=3.0):
        """Send payload, read until the server closes ("closed") or `wait` passes ("timeout")."""
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=wait)
        try:
            if payload:
                sock.sendall(payload)
            chunks = []
            try:
                while True:
                    data = sock.recv(4096)
                    if not data:
                        return b"".join(chunks), "closed"
                    chunks.append(data)
            except TimeoutError:
                return b"".join(chunks), "timeout"
        finally:
            sock.close()

    def test_negative_content_length_refused_without_reading(self):
        # Before the fix the handler called rfile.read(-1), which waits for the client to close.
        data, how = self._send_and_read(
            b"POST /reset-visits HTTP/1.0\r\nContent-Length: -1\r\n\r\n")
        self.assertEqual(how, "closed")
        self.assertTrue(data.startswith(b"HTTP/1.0 400"), data[:40])
        self.assertEqual(app.STATE["visits_since_reset"], 3)

    def test_non_plain_content_length_refused(self):
        for value in ("-99999", "+5", "1_0", "0x10", "abc", "1.5"):
            with self.subTest(value=value):
                data, how = self._send_and_read(
                    f"POST /reset-visits HTTP/1.0\r\nContent-Length: {value}\r\n\r\n".encode())
                self.assertEqual(how, "closed")
                self.assertTrue(data.startswith(b"HTTP/1.0 400"), data[:40])
        self.assertEqual(app.STATE["visits_since_reset"], 3)

    def test_oversized_content_length_still_413(self):
        for value in ("1025", "99999999999", "9" * 40):
            with self.subTest(value=value):
                data, how = self._send_and_read(
                    f"POST /reset-visits HTTP/1.0\r\nContent-Length: {value}\r\n\r\n".encode())
                self.assertEqual(how, "closed")
                self.assertTrue(data.startswith(b"HTTP/1.0 413"), data[:40])
        self.assertEqual(app.STATE["visits_since_reset"], 3)

    def test_zero_length_reset_still_works(self):
        data, how = self._send_and_read(
            b"POST /reset-visits HTTP/1.0\r\nContent-Length: 0\r\n\r\n")
        self.assertEqual(how, "closed")
        self.assertTrue(data.startswith(b"HTTP/1.0 200"), data[:40])
        self.assertEqual(app.STATE["visits_since_reset"], 0)

    def _trickle(self, sock, data, interval):
        """Send one byte every `interval` s until the server drops the connection."""
        for i in range(len(data)):
            try:
                sock.sendall(data[i:i + 1])
            except OSError:
                return
            time.sleep(interval)

    def _recv_close(self, sock):
        try:
            return sock.recv(64)
        except ConnectionResetError:
            return b""

    def test_trickling_headers_cut_off_by_request_deadline(self):
        # A client that never goes quiet for 10 s still gets cut off at the request deadline.
        with mock.patch.object(app, "REQUEST_TIMEOUT", 1):
            sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
            self.addCleanup(sock.close)
            start = time.monotonic()
            self._trickle(sock, b"GET /health HTTP/1.0\r\nX-Pad: " + b"a" * 200, 0.1)
            self.assertLess(time.monotonic() - start, 5)
            self.assertEqual(self._recv_close(sock), b"")

    def test_trickling_body_cut_off_and_reset_not_applied(self):
        with mock.patch.object(app, "REQUEST_TIMEOUT", 1):
            sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
            self.addCleanup(sock.close)
            sock.sendall(b"POST /reset-visits HTTP/1.0\r\nContent-Length: 1000\r\n\r\n")
            start = time.monotonic()
            self._trickle(sock, b"x" * 1000, 0.1)
            self.assertLess(time.monotonic() - start, 5)
            self.assertEqual(self._recv_close(sock), b"")
        self.assertEqual(app.STATE["visits_since_reset"], 3)

    def test_truncated_body_does_not_reset(self):
        # Client promises 10 body bytes, sends 3, then closes: the reset must not run.
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        self.addCleanup(sock.close)
        sock.sendall(b"POST /reset-visits HTTP/1.0\r\nContent-Length: 10\r\n\r\nabc")
        sock.shutdown(socket.SHUT_WR)
        self.assertEqual(self._recv_close(sock), b"")
        self.assertEqual(app.STATE["visits_since_reset"], 3)

    def test_repeated_content_length_refused(self):
        data, how = self._send_and_read(
            b"POST /reset-visits HTTP/1.0\r\nContent-Length: 0\r\nContent-Length: -1\r\n\r\n")
        self.assertEqual(how, "closed")
        self.assertTrue(data.startswith(b"HTTP/1.0 400"), data[:40])
        self.assertEqual(app.STATE["visits_since_reset"], 3)

    def test_handler_has_request_timeout(self):
        self.assertIsInstance(app.REQUEST_TIMEOUT, (int, float))
        self.assertGreater(app.REQUEST_TIMEOUT, 0)
        self.assertEqual(app.Handler.timeout, app.REQUEST_TIMEOUT)

    # The shipped handler is used as is: the server closes a stalled client after
    # app.Handler.timeout (10 s), so these clients wait up to 20 s for the close.
    STALL_WAIT = 20.0

    def test_silent_client_cut_off_and_others_served(self):
        stalled = socket.create_connection(("127.0.0.1", self.port), timeout=self.STALL_WAIT)
        self.addCleanup(stalled.close)
        stalled.sendall(b"POST /reset-visits HTTP/1.0\r\nContent-Length: 5\r\n")  # headers never end
        with self.assertLogs("litter-bridge", level="WARNING") as logs:
            # Another client is still served while the stalled one is open.
            other = socket.create_connection(("127.0.0.1", self.port), timeout=3.0)
            other.sendall(b"GET /health HTTP/1.0\r\n\r\n")
            self.assertTrue(other.recv(64).startswith(b"HTTP/1.0 "))
            other.close()
            # The stalled connection is closed by the server after the timeout.
            self.assertEqual(stalled.recv(64), b"")
        self.assertTrue(any("timed out" in line for line in logs.output), logs.output)

    def test_stalled_body_cut_off_and_reset_not_applied(self):
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=self.STALL_WAIT)
        self.addCleanup(sock.close)
        sock.sendall(b"POST /reset-visits HTTP/1.0\r\nContent-Length: 5\r\n\r\n")  # body never comes
        self.assertEqual(sock.recv(64), b"")
        self.assertEqual(app.STATE["visits_since_reset"], 3)

    # --- Header block cut off, or malformed: refused, never served, never a reset. ---

    def _cut_off(self, payload, *, half_close):
        """Send a request that never finishes its header block; return the reply, or None if closed unanswered."""
        with mock.patch.object(app, "REQUEST_TIMEOUT", 1):  # the deadline cuts the silent ones
            sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
            try:
                sock.sendall(payload)
                if half_close:
                    sock.shutdown(socket.SHUT_WR)
                chunks = []
                while True:
                    data = sock.recv(4096)
                    if not data:
                        return b"".join(chunks)
                    chunks.append(data)
            finally:
                sock.close()

    def test_stall_or_close_before_content_length_no_reset(self):
        # The four payloads from the review: a silent client or a half-close ends the request early.
        payloads = [
            b"POST /reset-visits HTTP/1.0\r\n",
            b"POST /reset-visits HTTP/1.0\r\nContent-Len",
            b"POST /reset-visits HTTP/1.0",
            b"POST /reset-visits HTTP/1.0\r\nContent-Length: 5\r\n",
        ]
        for payload in payloads:
            for half_close in (False, True):
                with self.subTest(payload=payload, half_close=half_close):
                    reply = self._cut_off(payload, half_close=half_close)
                    self.assertEqual(reply, b"")
                    self.assertEqual(app.STATE["visits_since_reset"], 3)

    def test_trickled_headers_at_deadline_no_reset(self):
        # Headers that never end: the deadline shuts the socket, which must not end the headers.
        with mock.patch.object(app, "REQUEST_TIMEOUT", 1):
            sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
            self.addCleanup(sock.close)
            sock.sendall(b"POST /reset-visits HTTP/1.0\r\n")
            self._trickle(sock, b"X-Pad: " + b"a" * 60, 0.1)
            self.assertEqual(self._recv_close(sock), b"")
        self.assertEqual(app.STATE["visits_since_reset"], 3)

    def test_space_before_colon_refused(self):
        # "Content-Length : -1" is malformed; the stdlib drops it and would reset with 200.
        data, how = self._send_and_read(
            b"POST /reset-visits HTTP/1.0\r\nContent-Length : -1\r\n\r\n")
        self.assertEqual(how, "closed")
        self.assertTrue(data.startswith(b"HTTP/1.0 400"), data[:40])
        self.assertEqual(app.STATE["visits_since_reset"], 3)

    def test_junk_line_before_content_length_refused(self):
        data, how = self._send_and_read(
            b"POST /reset-visits HTTP/1.0\r\njunk\r\nContent-Length: -1\r\n\r\n")
        self.assertEqual(how, "closed")
        self.assertTrue(data.startswith(b"HTTP/1.0 400"), data[:40])
        self.assertEqual(app.STATE["visits_since_reset"], 3)

    def test_no_content_length_reset_still_works(self):
        data, how = self._send_and_read(b"POST /reset-visits HTTP/1.0\r\n\r\n")
        self.assertEqual(how, "closed")
        self.assertTrue(data.startswith(b"HTTP/1.0 200"), data[:40])
        self.assertEqual(app.STATE["visits_since_reset"], 0)

    def test_padded_content_length_reset_still_works(self):
        # Trailing whitespace after the digits is optional whitespace: the start SHA accepted it.
        data, how = self._send_and_read(b"POST /reset-visits HTTP/1.0\r\nContent-Length: 0 \r\n\r\n")
        self.assertEqual(how, "closed")
        self.assertTrue(data.startswith(b"HTTP/1.0 200"), data[:40])
        self.assertEqual(app.STATE["visits_since_reset"], 0)

    def test_bare_lf_reset_still_works(self):
        data, how = self._send_and_read(b"POST /reset-visits HTTP/1.0\nContent-Length: 0\n\n")
        self.assertEqual(how, "closed")
        self.assertTrue(data.startswith(b"HTTP/1.0 200"), data[:40])
        self.assertEqual(app.STATE["visits_since_reset"], 0)

    def test_get_with_cut_headers_refused(self):
        self.assertEqual(
            self._cut_off(b"GET /health HTTP/1.0\r\nX-Pad: a", half_close=True), b"")

    def test_get_with_defect_refused(self):
        data, how = self._send_and_read(b"GET /health HTTP/1.0\r\njunk\r\n\r\n")
        self.assertEqual(how, "closed")
        self.assertTrue(data.startswith(b"HTTP/1.0 400"), data[:40])

    def test_http09_get_still_served(self):
        # HTTP/0.9 request line (no version): reply depends on the Python version (see below).
        # Python 3.14 serves it. Python 3.12 (the image) reads a header block first, so the
        # deadline closes it unanswered; the start SHA does the same on 3.12. Either way: no crash, no reset.
        with mock.patch.object(app, "REQUEST_TIMEOUT", 1):
            data, how = self._send_and_read(b"GET /health\r\n", wait=5.0)
        self.assertEqual(how, "closed")
        self.assertTrue(data == b"" or data.startswith(b'{"status": '), data[:40])

    def test_continuation_line_hiding_content_length_refused(self):
        # obs-fold: the "Content-Length" line is read as part of X, so no header is left to reset with.
        for payload in (
            b"POST /reset-visits HTTP/1.0\r\nX: y\r\n Content-Length: -1\r\n\r\n",
            b"POST /reset-visits HTTP/1.0\r\nContent-Length: 0\r\n -1\r\n\r\n",
        ):
            with self.subTest(payload=payload):
                data, how = self._send_and_read(payload)
                self.assertEqual(how, "closed")
                self.assertTrue(data.startswith(b"HTTP/1.0 400"), data[:40])
                self.assertEqual(app.STATE["visits_since_reset"], 3)

    def test_non_token_header_name_refused(self):
        # Not a defect for the stdlib, and it would leave the reset running with no Content-Length.
        for line in (b"Content-Length(x): -1", b'"Content-Length": -1', b"Content-Length@: -1"):
            with self.subTest(line=line):
                data, how = self._send_and_read(
                    b"POST /reset-visits HTTP/1.0\r\n" + line + b"\r\n\r\n")
                self.assertEqual(how, "closed")
                self.assertTrue(data.startswith(b"HTTP/1.0 400"), data[:40])
                self.assertEqual(app.STATE["visits_since_reset"], 3)

    def test_ordinary_headers_reset_still_works(self):
        data, how = self._send_and_read(
            b"POST /reset-visits HTTP/1.0\r\nHost: 127.0.0.1\r\nUser-Agent: test/1.0\r\n"
            b"Accept: */*\r\nX-Empty:\r\nContent-Length: 0\r\n\r\n")
        self.assertEqual(how, "closed")
        self.assertTrue(data.startswith(b"HTTP/1.0 200"), data[:40])
        self.assertEqual(app.STATE["visits_since_reset"], 0)

    def test_too_many_headers_431_no_reset(self):
        headers = b"".join(b"X-%d: y\r\n" % i for i in range(101))
        data, how = self._send_and_read(
            b"POST /reset-visits HTTP/1.0\r\n" + headers + b"\r\n")
        self.assertEqual(how, "closed")
        self.assertTrue(data.startswith(b"HTTP/1.0 431"), data[:40])
        self.assertEqual(app.STATE["visits_since_reset"], 3)

    def test_overlong_header_line_431_no_reset(self):
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        try:
            try:
                sock.sendall(b"POST /reset-visits HTTP/1.0\r\nX-Pad: " + b"a" * 70000 + b"\r\n\r\n")
            except OSError:  # the server may close while the rest is still being sent
                pass
            data = b""
            try:
                while chunk := sock.recv(4096):
                    data += chunk
            except ConnectionResetError:
                pass
        finally:
            sock.close()
        self.assertTrue(data.startswith(b"HTTP/1.0 431"), data[:40])
        self.assertEqual(app.STATE["visits_since_reset"], 3)


if __name__ == "__main__":
    unittest.main()
