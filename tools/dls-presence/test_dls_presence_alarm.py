"""`POST /alarm` and the wake alarm in `/status.json` and `/metrics`, with fake inputs."""

import io
import json
import socket
import sys
import threading
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import dls_presence as dp

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dls-brain"))

from dls.brain import PhoneAlarmEvent
from dls.wake import RoomWakeStatus, WakeAlarmStatus
from dls2rt.runtime import Runtime

NOW = datetime(2026, 12, 21, 3, 0, tzinfo=UTC)
NOW_MS = int(NOW.timestamp() * 1000)
YEAR_MS = 365 * 24 * 3600 * 1000
CLOCK = "com.google.android.deskclock"
TOKEN = "test-alarm-token"


def body(**changes):
    report = {"next_alarm_ms": NOW_MS + 8 * 3600 * 1000, "package": CLOCK, "sent_at_ms": NOW_MS}
    report.update(changes)
    return json.dumps({key: value for key, value in report.items() if value != "-"}).encode()


class AlarmCases(unittest.TestCase):
    def setUp(self):
        self.runtime, self.record, self.output = Mock(), Mock(), Mock()
        self.runtime.config.location.tz = ZoneInfo("America/New_York")
        for patcher in (
            patch.object(dp, "_dls2", self.runtime),
            patch.object(dp, "ARRIVAL_TOKEN", TOKEN),
            patch.object(dp, "_last_alarm", None),
            patch.object(dp, "_last_alarm_sent", None),
            patch.object(dp, "record", self.record),
            patch.object(dp.time, "time", return_value=NOW.timestamp()),
            patch("builtins.print", self.output),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def post(self, raw, *, token=TOKEN, length="auto", path="/alarm"):
        handler = object.__new__(dp._FreshHandler)
        handler._json = Mock()
        handler.path = path
        handler.headers = {} if token is None else {"X-Arrival-Token": token}
        if length == "auto":
            length = str(len(raw))
        if length is not None:
            handler.headers["Content-Length"] = length
        handler.rfile = io.BytesIO(raw)
        handler.client_address = ("localhost", 0)
        handler.do_POST()
        handler._json.assert_called_once()
        return handler._json.call_args.args

    def refused(self, code, raw, **kwargs):
        got, reply = self.post(raw, **kwargs)
        self.assertEqual((got, reply["ok"]), (code, False), reply)
        self.assertTrue(reply["error"])
        self.runtime.submit.assert_not_called()
        self.record.assert_not_called()

    def test_accepted_report_reaches_dls2_and_echoes_local_time(self):
        code, reply = self.post(body())
        self.assertEqual((code, reply), (200, {"ok": True, "next_alarm": "2026-12-21T06:00:00-05:00"}))
        self.runtime.submit.assert_called_once_with(
            PhoneAlarmEvent(NOW + timedelta(hours=8), CLOCK, NOW))
        code, reply = self.post(body(next_alarm_ms=None, package=None), token=None, path=f"/alarm?token={TOKEN}")
        self.assertEqual((code, reply), (200, {"ok": True, "next_alarm": None}))
        self.assertEqual(self.runtime.submit.call_args.args[0], PhoneAlarmEvent(None, None, NOW))

    def test_auth(self):
        for token in (None, "wrong"):
            self.refused(403, body(), token=token)
        with patch.object(dp, "ARRIVAL_TOKEN", ""):
            self.refused(403, body(), token="")

    def test_size(self):
        self.refused(413, b" " * 4097)
        for length in (None, "-1", "x"):
            self.refused(400, body(), length=length)
        code, _ = self.post(body() + b" " * (4096 - len(body())))
        self.assertEqual(code, 200)

    def test_bad_bodies(self):
        cases = [
            b"", b"{", b"\xff\xfe\x00", b"[1]", b"null", b"[" * 4000,
            *(body(**{key: "-"}) for key in ("next_alarm_ms", "package", "sent_at_ms")),
            body(next_alarm_ms="1"), body(next_alarm_ms=1.5), body(next_alarm_ms=True), body(package=1),
            body(package=[CLOCK]), body(sent_at_ms=None), body(sent_at_ms=False), body(sent_at_ms="now"),
            body(next_alarm_ms=NOW_MS + YEAR_MS + 1), body(next_alarm_ms=NOW_MS - YEAR_MS - 1),
            body(next_alarm_ms=10 ** 30), body(sent_at_ms=-10 ** 30),
            body(sent_at_ms=NOW_MS + 5 * 60 * 1000 + 1),
        ]
        for raw in cases:
            with self.subTest(raw=raw[:80]):
                self.refused(400, raw)

    def test_limits_are_inclusive(self):
        for changes in ({"sent_at_ms": NOW_MS + 5 * 60 * 1000}, {"next_alarm_ms": NOW_MS - YEAR_MS},
                        {"next_alarm_ms": NOW_MS + YEAR_MS}):
            self.assertEqual(self.post(body(**changes))[0], 200, changes)

    def test_checks_run_in_order(self):
        with patch.object(dp, "_dls2", None):
            self.refused(403, b"{", token="wrong", length="5000")
            self.refused(413, b"{", length="5000")
            self.refused(503, b"{")
            self.refused(503, body())
        with patch.object(self.runtime, "config", None):
            self.refused(503, body())

    def test_one_event_per_change_not_per_heartbeat(self):
        self.post(body())
        self.post(body(sent_at_ms=NOW_MS + 1000))
        self.post(body(next_alarm_ms=None, package=None, sent_at_ms=NOW_MS + 2000))
        self.post(body(next_alarm_ms=None, package=None, sent_at_ms=NOW_MS + 2000))
        self.post(body(package="com.example.\nnap", sent_at_ms=NOW_MS + 3000))
        self.assertEqual(self.runtime.submit.call_count, 5)
        self.assertEqual(
            [call.kwargs["value"] for call in self.record.call_args_list],
            ["2026-12-21T06:00:00-05:00", "none", "2026-12-21T06:00:00-05:00"])
        self.assertEqual({call.args for call in self.record.call_args_list}, {("alarm",)})
        lines = [" ".join(str(part) for part in call.args) for call in self.output.call_args_list]
        self.assertEqual(len(lines), 3)
        self.assertFalse([line for line in lines if "\n" in line or TOKEN in line])
        self.assertNotIn(TOKEN, str(self.record.call_args_list))

    def test_an_older_report_is_not_logged_as_the_next_alarm(self):
        self.post(body(next_alarm_ms=None, package=None))
        self.post(body(sent_at_ms=NOW_MS - 1000))
        self.assertEqual([call.kwargs["value"] for call in self.record.call_args_list], ["none"])
        self.post(body(next_alarm_ms=None, package=None, sent_at_ms=NOW_MS + 1000))
        self.assertEqual(self.record.call_count, 1)

    def test_a_body_that_never_arrives_does_not_hold_the_thread(self):
        server = dp.ThreadingHTTPServer(("127.0.0.1", 0), dp._FreshHandler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        request = f"POST /alarm HTTP/1.1\r\nX-Arrival-Token: {TOKEN}\r\nContent-Length: 50\r\n\r\n{{".encode()
        with (
            patch.object(dp._FreshHandler, "timeout", 0.2),
            socket.create_connection(server.server_address, timeout=5) as client,
        ):
            client.sendall(request)
            answer = b""
            while chunk := client.recv(4096):  # ends when the server closes the connection
                answer += chunk
        self.assertIn(b" 408 ", answer.splitlines()[0])
        self.runtime.submit.assert_not_called()
        self.assertGreater(dp._FreshHandler.timeout, 0)


class VisibilityCases(unittest.TestCase):
    STATUS = WakeAlarmStatus(
        NOW + timedelta(hours=8), NOW,
        (RoomWakeStatus("upstairs", "alarm", NOW + timedelta(hours=8), NOW + timedelta(hours=7, minutes=30)),
         RoomWakeStatus("other", "none", None, None)),
    )

    def runtime(self, status):
        runtime = Mock(adapter=None)
        runtime.wake_alarm_status.return_value = status
        return patch.object(dp, "_dls2", runtime)

    def test_status_json(self):
        with self.runtime(self.STATUS):
            shown = json.loads(json.dumps(dp._status_snapshot()))["wake_alarm"]
        self.assertEqual(shown, {
            "next_alarm": "2026-12-21T11:00:00+00:00",
            "reported_at": "2026-12-21T03:00:00+00:00",
            "rooms": {
                "upstairs": {"source": "alarm", "wake_at": "2026-12-21T11:00:00+00:00",
                             "ramp_start": "2026-12-21T10:30:00+00:00"},
                "other": {"source": "none", "wake_at": None, "ramp_start": None},
            },
        })
        with self.runtime(None):
            self.assertIsNone(dp._status_snapshot()["wake_alarm"])
        with patch.object(dp, "_dls2", None):
            self.assertIsNone(dp._status_snapshot()["wake_alarm"])

    def test_report_age_metric(self):
        name = "dls_wake_alarm_report_age_seconds"
        with self.runtime(self.STATUS), patch.object(dp.time, "time", return_value=NOW.timestamp() + 90):
            self.assertIn(f"\n{name} 90\n", dp.metrics_text())
        never = WakeAlarmStatus(None, None, ())
        for status in (never, None):
            with self.runtime(status):
                self.assertNotIn(name, dp.metrics_text())


class RuntimeAlarmCases(unittest.TestCase):
    def test_status_is_none_before_a_step_and_the_last_report_is_replayed(self):
        runtime = Runtime("unused.yaml", "unused.json")
        self.assertIsNone(runtime.wake_alarm_status())
        newer = PhoneAlarmEvent(None, None, NOW)
        runtime.submit(newer)
        runtime.submit(PhoneAlarmEvent(NOW + timedelta(hours=1), CLOCK, NOW - timedelta(seconds=1)))
        self.assertEqual([event for event, _ in runtime._replay()], [newer])

    def test_a_failing_status_view_does_not_stop_the_brain(self):
        runtime = Runtime("unused.yaml", "unused.json")
        brain = Mock()
        brain.wake_alarm_status.side_effect = ValueError("boom")
        with patch("logging.Logger.exception") as logged:
            runtime._publish_wake_alarm(brain, NOW)
        logged.assert_called_once()
        brain.wake_alarm_status = Mock(return_value=VisibilityCases.STATUS)
        runtime._publish_wake_alarm(brain, NOW)
        self.assertIs(runtime.wake_alarm_status(), VisibilityCases.STATUS)


if __name__ == "__main__":
    unittest.main()
