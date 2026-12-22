"""Tests for household polling, robot state, and the DLS 2 presence status view."""

import json
import os
import tempfile
import threading
import unittest
import urllib.request
from unittest import mock

import dls_presence as dp


class HouseholdCases(unittest.TestCase):
    def test_polling_combines_sources_and_reports_known_phones(self):
        class StopPolling(Exception):
            pass

        people = [
            {"name": "resident", "unifi": "Test Phone", "life360": "Resident"},
            {"name": "guest", "unifi": "Guest Phone"},
        ]
        unifi = mock.Mock(side_effect=[False, None, None, None, False, None])
        life360 = mock.Mock(side_effect=[True, None, False])
        sleep = mock.Mock(side_effect=[None, None, StopPolling])
        runtime = mock.Mock()
        with (
            mock.patch.object(dp, "people", return_value=people),
            mock.patch.object(dp, "unifi_present", unifi),
            mock.patch.object(dp, "life360_present", life360),
            mock.patch.object(dp, "record") as record,
            mock.patch.object(dp, "_dls2", runtime),
            mock.patch.object(dp, "_last_state", None),
            mock.patch.object(dp.time, "sleep", sleep),
            mock.patch("builtins.print"),
        ):
            with self.assertRaises(StopPolling):
                dp.household_loop()
            self.assertEqual(dp._last_state, "AWAY")

        self.assertEqual(unifi.call_args_list, [mock.call("Test Phone"), mock.call("Guest Phone")] * 3)
        self.assertEqual(life360.call_args_list, [mock.call("Resident")] * 3)
        self.assertEqual(runtime.phone.call_args_list, [mock.call("resident", True), mock.call("resident", False)])
        self.assertEqual(sleep.call_args_list, [mock.call(dp.POLL)] * 3)
        changes = [call.kwargs["value"] for call in record.call_args_list if call.args == ("state",)]
        self.assertEqual(changes, ["HOME", "AWAY"])


class RobotCases(unittest.TestCase):
    def test_robot_in_room_and_dock_timeout(self):
        r = dp.RobotSource(started=0.0)
        self.assertIsNone(r.room_value(10.0, ["Kitchen"]))  # no poll yet, within 180 s
        self.assertFalse(r.room_value(181.0, ["Kitchen"]))  # never polled for 180 s = docked
        r.observe(200.0, "cleaning", "Kitchen")
        self.assertTrue(r.room_value(201.0, ["Kitchen"]))
        self.assertFalse(r.room_value(201.0, ["Laundry"]))
        r.observe(202.0, "charging", "Kitchen")
        self.assertFalse(r.room_value(203.0, ["Kitchen"]))
        self.assertTrue(r.docked(203.0))

    def test_robot_bridge_payload(self):
        body = {"state": "segment_cleaning", "battery": 80, "error": "none", "last_error": None,
                "rooms": [{"id": 16, "name": "Living room"}], "last_success_age_s": 4.2,
                "current_room": {"id": 16, "name": "Living room"},
                "room_progress_pct": None, "run_progress_pct": None}
        self.assertEqual(dp.parse_robot_state(body), ("segment_cleaning", "Living room"))
        self.assertEqual(dp.parse_robot_state(dict(body, current_room=None))[1], None)
        for bad in (dict(body, last_success_age_s=None), dict(body, last_success_age_s=400.0), dict(body, state=None)):
            self.assertRaises(ValueError, dp.parse_robot_state, bad)
        with self.assertRaises(ValueError) as cm:
            dp.parse_robot_state(dict(body, state=None, last_success_age_s=None))
        self.assertIn("state=None last_success_age_s=None", str(cm.exception))
        with self.assertRaises(ValueError) as cm:
            dp.parse_robot_state(["x" * 500])
        self.assertLess(len(str(cm.exception)), 260)
        self.assertRaises(ValueError, dp.parse_robot_state, None)
        self.assertRaises(ValueError, dp.parse_robot_state, dict(body, last_success_age_s=True))
        for u in ("http://robot.example:8788", "http://robot.example:8788/", "http://robot.example:8788/state", "http://robot.example:8788/state/"):
            self.assertEqual(dp.robot_state_url(u), "http://robot.example:8788/state")
        r = dp.RobotSource(started=0.0)
        r.observe(10.0, "charger_disconnected", "Kitchen")
        self.assertTrue(r.docked(11.0))
        r.observe(12.0, "emptying_the_bin", "Kitchen")
        self.assertTrue(r.docked(13.0))
        r.observe(14.0, "segment_cleaning", "Kitchen")
        self.assertFalse(r.docked(15.0))
        r.observe(16.0, "paused", "Kitchen")  # deliberately not an occupant
        self.assertTrue(r.docked(17.0))

    def test_robot_watcher_startup_race_backoff_and_single_log(self):
        responses = [
            {"state": None, "last_success_age_s": None},
            {"state": None, "last_success_age_s": None},
            {"state": "charging", "last_success_age_s": 0.4, "current_room": None},
            RuntimeError("bridge down"),
        ]
        sleeps = []
        logs = []
        robot = dp.RobotSource(started=0.0)

        class _Stop(Exception):
            pass

        def fake_fetch():
            item = responses.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        def fake_sleep(sec):
            sleeps.append(sec)
            if not responses:
                raise _Stop()

        w = dp.RobotWatcher("http://example/state", 15.0, robot, log=logs.append,
                            fetch=fake_fetch, sleep=fake_sleep)
        with mock.patch.object(dp, "set_health"):
            with self.assertRaises(_Stop):
                w._loop()

        self.assertEqual(sleeps, [1.0, 2.0, 15.0, 15.0])
        self.assertEqual(len(logs), 2)
        self.assertIn("waiting for first poll: ValueError", logs[0])
        self.assertIn("state=None last_success_age_s=None", logs[0])
        self.assertNotIn("Traceback", logs[0])
        self.assertIn("RuntimeError", logs[1])
        self.assertNotIn("waiting for first poll", logs[1])
        self.assertEqual(robot.state, "charging")


class StatusViewTest(unittest.TestCase):
    """GET /status and /status.json (read-only HTML view of presence state)."""

    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, newline="")
        self.tmp.close()
        self._old_log = dp.EVENT_LOG
        self._old_state = dp._last_state
        dp.EVENT_LOG = self.tmp.name
        dp._last_state = "AWAY"
        dp.record("state", value="AWAY")
        dp.record("source", person="resident", source="unifi", value="false")
        self.srv = dp.ThreadingHTTPServer(("127.0.0.1", 0), dp._FreshHandler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        dp.EVENT_LOG = self._old_log
        dp._last_state = self._old_state
        os.unlink(self.tmp.name)

    def _get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=5) as r:
            return r.status, r.read().decode()

    def test_snapshot_carries_state_and_events(self):
        snap = dp._status_snapshot()
        self.assertEqual(snap["state"], "AWAY")
        self.assertEqual(snap["events"][0]["source"], "unifi")
        self.assertIn("sources", snap)

    def test_status_html_renders_state(self):
        code, body = self._get("/status")
        self.assertEqual(code, 200)
        self.assertIn("AWAY", body)
        self.assertIn("Recent events", body)
        self.assertIn("unifi", body)

    def test_status_json(self):
        code, body = self._get("/status.json")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["state"], "AWAY")


class RobotTokenCase(unittest.TestCase):
    """ROBOT_TOKEN goes to roborock-bridge as a Bearer token; empty sends no header."""

    def fetch_with(self, token):
        import io
        from unittest import mock
        seen = []

        def fake_urlopen(req, timeout=None):
            seen.append(req)
            return io.BytesIO(b"{}")

        with mock.patch.object(dp, "ROBOT_TOKEN", token), \
             mock.patch.object(dp.urllib.request, "urlopen", fake_urlopen):
            dp.RobotWatcher("http://example/state", 15.0, None)._default_fetch()
        return seen[0]

    def test_token_sent_only_when_set(self):
        import secrets
        value = secrets.token_hex(16)
        req = self.fetch_with(value)
        self.assertEqual(req.full_url, "http://example/state")
        self.assertEqual(req.get_header("Authorization"), "Bearer " + value)
        self.assertIsNone(self.fetch_with("").get_header("Authorization"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
