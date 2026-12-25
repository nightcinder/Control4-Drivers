"""Exercise the presence service's DLS 2 boundary with fake inputs."""

import builtins
import io
import json
import os
from pathlib import Path
import signal
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

import dls_presence as dp

BRAIN_DIR = Path(__file__).resolve().parents[1] / "dls-brain"
sys.path.insert(0, str(BRAIN_DIR))

from dls.brain import ArrivalTriggerEvent, RobotEvent
from dls2rt.adapter import RobotAdapter
from dls2rt.runtime import Runtime

REAL_RECORD = dp.record


def cancel_arrival_timers(pending):
    """Stop the timers a test left pending, so none of them records into a later test."""
    for entry in list(pending.values()):
        timer = entry[-1]
        if isinstance(timer, threading.Timer):
            timer.cancel()
            timer.join(timeout=2)


class RuntimeCases(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(dp, "_dls2", None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_runtime_starts_and_stops_on_sigterm(self):
        runtime = Mock()
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(Runtime, "from_env", return_value=runtime),
        ):
            handle = dp.start_dls2()
        self.assertIs(handle.runtime, runtime)
        self.assertIs(handle.thread, runtime.start_thread.return_value)
        runtime.prepare.assert_called_once_with()
        runtime.start_thread.assert_called_once_with()

        with (
            patch.object(sys, "argv", ["dls_presence.py"]),
            patch.object(dp, "start_dls2", return_value=handle),
            patch.object(dp, "start_freshness") as freshness,
            patch.object(dp, "start_sensors") as sensors,
            patch.object(dp, "household_loop") as household,
            patch.object(signal, "signal") as install_signal,
            patch("builtins.print"),
        ):
            dp.main()
        freshness.assert_called_once_with()
        sensors.assert_called_once_with()
        household.assert_called_once_with()
        signum, terminate = install_signal.call_args.args
        self.assertEqual(signum, signal.SIGTERM)
        with self.assertRaises(SystemExit) as exited:
            terminate(signum, None)
        self.assertEqual(exited.exception.code, 0)
        runtime.request_stop.assert_called_once_with()
        handle.thread.join.assert_called_once_with(timeout=5)
        self.assertIsNone(dp._dls2)

    def test_live_config_rejection_exits_before_starting_service(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "house.yaml"
            cfg.write_text(
                (BRAIN_DIR / "config" / "house.yaml")
                .read_text(encoding="utf-8")
                .replace("lat: <home_lat>, lon: <home_lon>, tz: <home_tz>",
                         "lat: 42.0, lon: -85.0, tz: America/New_York"),
                encoding="utf-8",
            )
            with (
                patch.dict(os.environ, {"DLS2_CONFIG": str(cfg)}, clear=True),
                patch.object(dp, "NOTIFY_TO", ""),
                patch.object(Runtime, "start_thread") as start_thread,
                patch.object(dp, "start_freshness") as freshness,
                patch.object(dp, "start_sensors") as sensors,
                patch.object(dp, "household_loop") as household,
                patch.object(sys, "argv", ["dls_presence.py"]),
                patch("builtins.print") as output,
            ):
                with self.assertRaisesRegex(SystemExit, "DLS 2 did not start"):
                    dp.main()
        start_thread.assert_not_called()
        freshness.assert_not_called()
        sensors.assert_not_called()
        household.assert_not_called()
        self.assertIsNone(dp._dls2)
        self.assertIn(
            "live mode (`shadow: false`) needs `DLS2_SHADOW_ONLY=0`; set it, or set `shadow: true`",
            output.call_args.args[0],
        )

    def test_runtime_startup_failure_reports_type_and_stops_partial_runtime(self):
        for stage in ("import", "from_env", "prepare", "start_thread"):
            with self.subTest(stage=stage):
                runtime = Mock()
                factory = Mock(return_value=runtime)
                if stage == "import":
                    setup = patch.dict(sys.modules, {"dls2rt.runtime": None})
                    error_type = "ModuleNotFoundError"
                else:
                    failing = factory if stage == "from_env" else getattr(runtime, stage)
                    failing.side_effect = ValueError("sensitive configuration detail")
                    setup = patch.object(Runtime, "from_env", factory)
                    error_type = "ValueError"
                with (
                    setup,
                    patch.object(dp, "NOTIFY_TO", "alerts@example.test"),
                    patch.object(dp, "notify", side_effect=RuntimeError("notification failed")) as notify,
                    patch("builtins.print") as output,
                ):
                    self.assertIsNone(dp.start_dls2())
                self.assertIsNone(dp._dls2)
                if stage in ("prepare", "start_thread"):
                    runtime.request_stop.assert_called_once_with()
                message = f"DLS2 startup failed ({error_type})"
                output.assert_called_once_with(message, flush=True)
                notify.assert_called_once_with("DLS2 startup failed", message)

    def test_robot_poll_delivers_room_changes_to_runtime(self):
        room = SimpleNamespace(id="laundry", robot=SimpleNamespace(name="Laundry"))
        events = []
        runtime = Mock()
        runtime.robot = RobotAdapter(SimpleNamespace(rooms={"laundry": room}), events.append)

        class StopPolling(Exception):
            pass

        payloads = [
            {"state": "segment_cleaning", "last_success_age_s": 0, "current_room": {"name": "Laundry"}},
            {"state": "charging", "last_success_age_s": 0, "current_room": None},
        ]

        def poll_without_thread(watcher):
            watcher.fetch = Mock(side_effect=payloads)
            watcher.sleep = Mock(side_effect=[None, StopPolling])
            with self.assertRaises(StopPolling):
                watcher._loop()

        with (
            patch.object(dp, "_dls2", runtime),
            patch.object(dp, "ROBOT_URL", "http://robot.example"),
            patch.object(dp, "set_health"),
            patch.object(dp.RobotWatcher, "start", poll_without_thread),
        ):
            watcher, robot = dp.start_sensors()
        runtime.attach_sensors.assert_called_once_with(watcher)
        self.assertEqual(robot.state, "charging")
        self.assertEqual(events, [RobotEvent("laundry", True), RobotEvent("laundry", False)])


class EndpointCases(unittest.TestCase):
    def setUp(self):
        self.pending = {}
        patcher = patch.object(dp, "_pending_arrivals", self.pending)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(cancel_arrival_timers, self.pending)  # runs before the patch is undone
        self.handler = object.__new__(dp._FreshHandler)
        self.handler._json = Mock()
        self.handler.path = "/arrival"
        self.handler.headers = {}
        self.handler.rfile = io.BytesIO()
        self.handler.client_address = ("localhost", 0)

    def test_health_uses_runtime_step_age_and_source_freshness(self):
        runtime = Mock()
        fresh_runtime = {"last_step_age_s": 3, "stale": False, "link": "down"}
        stale_runtime = {"last_step_age_s": 31, "stale": True, "link": "down"}
        runtime.health.side_effect = [fresh_runtime, stale_runtime, stale_runtime]
        stale_unifi = {"unifi": {"stale": True}}
        self.handler.path = "/health"
        with patch.object(dp, "freshness", side_effect=[{}, {}, {}, stale_unifi, stale_unifi]):
            with patch.object(dp, "_dls2", None):
                self.handler.do_GET()
            with patch.object(dp, "_dls2", runtime):
                self.handler.do_GET()
                self.handler.do_GET()
                self.handler.do_GET()
                self.handler.path = "/freshness"
                self.handler.do_GET()
        self.assertEqual(self.handler._json.call_args_list, [
            call(200, {"ok": True, "sources": {}}),
            call(200, {"ok": True, "sources": {"dls2": fresh_runtime}}),
            call(200, {"ok": True, "sources": {"dls2": stale_runtime}}),
            call(503, {"ok": False, "sources": {**stale_unifi, "dls2": stale_runtime}}),
            call(503, {"ok": False, "sources": stale_unifi}),
        ])

    def test_start_dls2_wires_on_arrival_callback(self):
        runtime = Mock()
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(Runtime, "from_env", return_value=runtime) as from_env,
        ):
            dp.start_dls2()
        from_env.assert_called_once()
        self.assertIs(from_env.call_args.kwargs.get("on_arrival"), dp._handle_arrival_outcome)

    def test_arrival_submits_trigger_for_authorized_request(self):
        runtime = Mock()
        with (
            patch.object(dp, "_dls2", runtime),
            patch.object(dp, "_last_state", "HOME"),
            patch.object(dp, "_last_arrival", None),
            patch.object(dp, "ARRIVAL_TOKEN", "test-arrival"),
            patch.object(dp, "record") as record,
            patch("builtins.print") as printed,
        ):
            self.handler.do_POST()
            runtime.submit.assert_not_called()
            self.handler._json.assert_called_once_with(403, {"ok": False, "error": "forbidden"})
            self.handler.headers["X-Arrival-Token"] = "test-arrival"
            self.handler.do_POST()
            # Service does not claim forced before the brain decides.
            self.assertIsNone(dp._last_arrival)

        runtime.submit.assert_called_once()
        event = runtime.submit.call_args.args[0]
        self.assertIsInstance(event, ArrivalTriggerEvent)
        self.assertFalse(event.only_when_away)
        self.assertEqual(event.reason, "")
        self.assertTrue(event.request_id)
        self.handler._json.assert_called_with(200, {"ok": True, "action": "submitted"})
        record.assert_called_once_with(
            "trigger",
            source="localhost",
            value="submitted",
            detail=json.dumps({"request_id": event.request_id}),
        )
        self.assertTrue(any("submitted" in str(c) and event.request_id in str(c) for c in printed.call_args_list))

    def test_arrival_classifies_garage_and_malformed_bodies(self):
        cases = [
            (b'{"reason": "protect-garage", "camera": "Garage", "score": 94}', True, "protect-garage"),
            (b'{"reason": "tailwind-close", "door": "door1"}', True, "tailwind-close"),
            (b'{"reason": "tailwind-open", "door": "door1"}', True, "tailwind-open"),
            (b'{"reason": "phone-shortcut"}', False, "phone-shortcut"),
            (b'{"reason": 123}', False, ""),
            (b'{"reason": ["protect-garage"]}', False, ""),
            (b'{"reason": null}', False, ""),
            (b"[]", False, ""),
            (b'"x"', False, ""),
            (b"null", False, ""),
            (b"{not-json", False, ""),
            (b"", False, ""),
        ]
        for raw, exp_only_when_away, exp_reason in cases:
            with self.subTest(raw=raw):
                runtime = Mock()
                self.handler._json.reset_mock()
                self.handler.headers = {"X-Arrival-Token": "test-arrival", "Content-Length": str(len(raw))}
                self.handler.rfile = io.BytesIO(raw)
                with (
                    patch.object(dp, "_dls2", runtime),
                    patch.object(dp, "_last_arrival", None),
                    patch.object(dp, "ARRIVAL_TOKEN", "test-arrival"),
                    patch.object(dp, "record") as record,
                    patch("builtins.print"),
                ):
                    self.handler.do_POST()
                    self.assertIsNone(dp._last_arrival)
                event = runtime.submit.call_args.args[0]
                self.assertEqual(event.only_when_away, exp_only_when_away)
                self.assertEqual(event.reason, exp_reason)
                self.assertTrue(event.request_id)
                self.handler._json.assert_called_once_with(200, {"ok": True, "action": "submitted"})
                record.assert_called_once()
                self.assertEqual(record.call_args.args, ("trigger",))
                self.assertEqual(record.call_args.kwargs["value"], "submitted")
                detail = json.loads(record.call_args.kwargs["detail"])
                self.assertEqual(detail["request_id"], event.request_id)

    def test_arrival_records_submitted_immediately_with_request_id(self):
        runtime = Mock()
        raw = b'{"reason": "protect-garage", "camera": "Garage", "door": "door1", "score": 91}'
        self.handler.headers = {"X-Arrival-Token": "test-arrival", "Content-Length": str(len(raw))}
        self.handler.rfile = io.BytesIO(raw)
        self.handler.client_address = ("client-a", 12345)
        with (
            patch.object(dp, "_dls2", runtime),
            patch.object(dp, "_last_arrival", None),
            patch.object(dp, "ARRIVAL_TOKEN", "test-arrival"),
            patch.object(dp, "record") as record,
            patch("builtins.print") as printed,
        ):
            self.handler.do_POST()
            self.assertIsNone(dp._last_arrival)
        event = runtime.submit.call_args.args[0]
        self.assertTrue(event.request_id)
        record.assert_called_once()
        self.assertEqual(record.call_args.kwargs["source"], "client-a")
        self.assertEqual(record.call_args.kwargs["value"], "submitted")
        detail = json.loads(record.call_args.kwargs["detail"])
        self.assertEqual(detail["camera"], "Garage")
        self.assertEqual(detail["door"], "door1")
        self.assertEqual(detail["score"], 91)
        self.assertEqual(detail["request_id"], event.request_id)
        out = " ".join(str(c) for c in printed.call_args_list)
        for token in ("submitted", "camera=Garage", "door=door1", "score=91", event.request_id):
            self.assertIn(token, out)

    def test_arrival_dropped_first_request_does_not_corrupt_second_outcome(self):
        from datetime import UTC, datetime

        from dls.brain import ArrivalOutcome

        now = datetime(2026, 12, 2, 19, 0, tzinfo=UTC)
        runtime = Mock()
        pending = self.pending
        raw1 = b'{"reason": "protect-garage", "camera": "CamOld", "score": 40}'
        raw2 = b'{"reason": "protect-garage", "camera": "CamNew", "score": 95}'
        with (
            patch.object(dp, "_dls2", runtime),
            patch.object(dp, "_last_arrival", None),
            patch.object(dp, "ARRIVAL_TOKEN", "test-arrival"),
            patch.object(dp, "record") as record,
            patch("builtins.print"),
        ):
            self.handler.client_address = ("first-ip", 1)
            self.handler.headers = {"X-Arrival-Token": "test-arrival", "Content-Length": str(len(raw1))}
            self.handler.rfile = io.BytesIO(raw1)
            self.handler.do_POST()
            ev1 = runtime.submit.call_args_list[0].args[0]

            self.handler.client_address = ("second-ip", 2)
            self.handler.headers = {"X-Arrival-Token": "test-arrival", "Content-Length": str(len(raw2))}
            self.handler.rfile = io.BytesIO(raw2)
            self.handler.do_POST()
            ev2 = runtime.submit.call_args_list[1].args[0]
            self.assertNotEqual(ev1.request_id, ev2.request_id)

            # First request is dropped; only the second outcome arrives.
            dp._handle_arrival_outcome(ArrivalOutcome(
                time=now, forced=True, only_when_away=True, reason="protect-garage",
                outcome="forced", why="house_away", request_id=ev2.request_id,
            ))
            last_call = record.call_args_list[-1]
            self.assertEqual(last_call.kwargs["source"], "second-ip")
            self.assertEqual(last_call.kwargs["value"], "forced")
            detail = json.loads(last_call.kwargs["detail"])
            self.assertEqual(detail["camera"], "CamNew")
            self.assertEqual(detail["score"], 95)
            self.assertEqual(detail["request_id"], ev2.request_id)
            self.assertIn(ev1.request_id, pending)
            self.assertNotIn(ev2.request_id, pending)

    def test_arrival_submit_failure_cleans_up_and_reports_503(self):
        runtime = Mock()
        runtime.submit.side_effect = RuntimeError("queue closed")
        pending = self.pending
        raw = b'{"reason": "protect-garage", "camera": "Garage"}'
        self.handler.headers = {"X-Arrival-Token": "test-arrival", "Content-Length": str(len(raw))}
        self.handler.rfile = io.BytesIO(raw)
        with (
            patch.object(dp, "_dls2", runtime),
            patch.object(dp, "_last_arrival", None),
            patch.object(dp, "ARRIVAL_TOKEN", "test-arrival"),
            patch.object(dp, "record") as record,
            patch("builtins.print") as printed,
        ):
            self.handler.do_POST()
            self.assertIsNone(dp._last_arrival)
        self.assertEqual(pending, {})
        self.handler._json.assert_called_once_with(503, {"ok": False, "error": "DLS 2 submit failed"})
        self.assertEqual([c.kwargs["value"] for c in record.call_args_list], ["submitted", "ignored:submit_failed"])
        self.assertTrue(any("submit_failed" in str(c) for c in printed.call_args_list))

    def test_arrival_outcome_updates_state_log_and_handles_event_log_failure(self):
        from datetime import UTC, datetime

        from dls.brain import ArrivalOutcome

        now = datetime(2026, 12, 2, 19, 0, tzinfo=UTC)
        runtime = Mock()
        raw_garage = b'{"reason": "protect-garage"}'
        self.handler.headers = {"X-Arrival-Token": "test-arrival", "Content-Length": str(len(raw_garage))}
        self.handler.rfile = io.BytesIO(raw_garage)
        with (
            patch.object(dp, "_dls2", runtime),
            patch.object(dp, "_last_arrival", None),
            patch.object(dp, "ARRIVAL_TOKEN", "test-arrival"),
            patch.object(dp, "record") as record,
            patch("builtins.print") as printed,
        ):
            self.handler.do_POST()
            ev1 = runtime.submit.call_args_list[0].args[0]
            # Ignored garage signal leaves _last_arrival untouched and records ignored + why
            dp._handle_arrival_outcome(ArrivalOutcome(
                time=now, forced=False, only_when_away=True, reason="protect-garage",
                outcome="ignored", why="house_home", request_id=ev1.request_id,
            ))
            self.assertIsNone(dp._last_arrival)
            self.assertEqual(record.call_args_list[0].kwargs["value"], "submitted")
            self.assertEqual(record.call_args_list[1].kwargs["value"], "ignored:house_home")
            self.assertEqual(record.call_args_list[1].kwargs["source"], "localhost")
            self.assertEqual(
                json.loads(record.call_args_list[1].kwargs["detail"]),
                {"reason": "protect-garage", "request_id": ev1.request_id},
            )
            self.assertTrue(any("ignored" in str(c) and "house_home" in str(c) for c in printed.call_args_list))

            # Forced signal sets _last_arrival and records forced
            self.handler.rfile = io.BytesIO(raw_garage)
            self.handler.do_POST()
            ev2 = runtime.submit.call_args_list[1].args[0]
            dp._handle_arrival_outcome(ArrivalOutcome(
                time=now, forced=True, only_when_away=True, reason="protect-garage",
                outcome="forced", why="house_away", request_id=ev2.request_id,
            ))
            self.assertIsNotNone(dp._last_arrival)
            self.assertEqual(record.call_args_list[-1].kwargs["value"], "forced")
            self.assertEqual(record.call_args_list[-1].kwargs["source"], "localhost")
            self.assertEqual(
                json.loads(record.call_args_list[-1].kwargs["detail"]),
                {"reason": "protect-garage", "request_id": ev2.request_id},
            )

        # Event-log write failure warns once and never raises
        self.handler.rfile = io.BytesIO(raw_garage)
        with (
            patch.object(dp, "_dls2", runtime),
            patch.object(dp, "ARRIVAL_TOKEN", "test-arrival"),
            patch.object(dp, "EVENT_LOG", "/nonexistent-dir-dls-test/events.csv"),
            patch.object(dp, "_warned", set()),
            patch("builtins.print") as printed,
        ):
            self.handler.do_POST()
            dp._handle_arrival_outcome(ArrivalOutcome(
                time=now, forced=False, only_when_away=True, reason="tailwind-close",
                outcome="ignored", why="away_debounce", request_id="ev-log-fail",
            ))
            self.assertEqual(sum("event log write failed" in str(c) for c in printed.call_args_list), 1)

        # Runtime._drain_arrivals isolates callback exceptions and still clears outcomes
        outcome = ArrivalOutcome(
            time=now, forced=False, only_when_away=True, reason="protect-garage",
            outcome="ignored", why="house_home", request_id="drain-1",
        )
        fake_brain = SimpleNamespace(arrival_outcomes=[outcome])
        rt = Runtime("unused.yaml", "unused.json", on_arrival=Mock(side_effect=RuntimeError("boom")))
        rt._drain_arrivals(fake_brain)
        self.assertEqual(fake_brain.arrival_outcomes, [])

    def test_arrival_returns_unavailable_without_importing_runtime(self):
        self.handler.headers["X-Arrival-Token"] = "test-arrival"
        original_import = builtins.__import__

        def check_import(name, *args, **kwargs):
            self.assertNotIn(name.partition(".")[0], {"dls", "dls2rt"})
            return original_import(name, *args, **kwargs)

        with (
            patch.object(dp, "ARRIVAL_TOKEN", "test-arrival"),
            patch.object(dp, "_dls2", None),
            patch.object(dp, "record") as record,
            patch.object(builtins, "__import__", check_import),
        ):
            self.handler.do_POST()
        self.handler._json.assert_called_once_with(503, {"ok": False, "error": "DLS 2 is not running"})
        record.assert_not_called()


class ArrivalCloseCases(unittest.TestCase):
    """Every accepted /arrival is closed by one of forced, ignored:<why> or no_outcome."""

    def setUp(self):
        self.pending = {}
        self.rows = []  # (value, source, detail)
        self.lines = []
        self.expired = threading.Event()

        def printed(*args, **_kwargs):
            line = " ".join(str(a) for a in args)
            self.lines.append(line)
            if "no outcome received" in line:
                self.expired.set()

        # A real runtime with no brain loop: the accepted event goes nowhere, as with a lost queue.
        self.runtime = Runtime("unused.yaml", "unused.json", on_arrival=dp._handle_arrival_outcome)
        for patcher in (
            patch.object(dp, "_dls2", self.runtime),
            patch.object(dp, "_pending_arrivals", self.pending),
            patch.object(dp, "_last_arrival", None),
            patch.object(dp, "ARRIVAL_TOKEN", "test-arrival"),
            patch.object(dp, "record", self._record),
            patch("builtins.print", printed),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.ttl(30)
        self.addCleanup(cancel_arrival_timers, self.pending)

    def ttl(self, seconds):
        patcher = patch.object(dp, "PENDING_ARRIVAL_TTL_S", seconds)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _record(self, _kind, person="", source="", value="", detail=""):
        self.rows.append((value, source, json.loads(detail)))

    def post(self, source="client-a", **body):
        handler = object.__new__(dp._FreshHandler)
        handler._json = Mock()
        handler.path = "/arrival"
        raw = json.dumps({"reason": "protect-garage", **body}).encode()
        handler.headers = {"X-Arrival-Token": "test-arrival", "Content-Length": str(len(raw))}
        handler.rfile = io.BytesIO(raw)
        handler.client_address = (source, 1)
        handler.do_POST()
        return handler

    def outcome(self, request_id, forced):
        from datetime import UTC, datetime

        from dls.brain import ArrivalOutcome

        dp._handle_arrival_outcome(ArrivalOutcome(
            time=datetime(2026, 12, 2, 19, 0, tzinfo=UTC), forced=forced, only_when_away=True,
            reason="protect-garage", outcome="forced" if forced else "ignored",
            why="house_away" if forced else "house_home", request_id=request_id,
        ))

    def values(self):
        return [value for value, _, _ in self.rows]

    def test_lost_request_is_closed_on_time_without_further_traffic(self):
        self.ttl(0.05)
        self.post(camera="Garage", score=94)
        self.assertTrue(self.expired.wait(5), f"never closed: {self.values()}")
        self.assertEqual(self.values(), ["submitted", "no_outcome"])
        _, source, detail = self.rows[-1]
        self.assertEqual(source, "client-a")
        self.assertEqual(detail, self.rows[0][2])
        self.assertEqual((detail["camera"], detail["score"]), ("Garage", 94))
        self.assertIn(f"id={detail['request_id']}, source=client-a", self.lines[-1])
        self.assertEqual(self.pending, {})
        self.assertIsNone(dp._last_arrival)

    def test_outcome_before_ttl_stops_the_timer(self):
        for forced, value in ((True, "forced"), (False, "ignored:house_home")):
            with self.subTest(value=value):
                self.rows.clear()
                self.post()
                (entry,) = self.pending.values()
                timer = entry[-1]
                self.assertIsInstance(timer, threading.Timer)
                self.assertTrue(timer.daemon)
                self.outcome(self.rows[0][2]["request_id"], forced)
                timer.join(timeout=2)  # cancelled, so it ends long before its 30 s
                self.assertFalse(timer.is_alive())
                self.assertEqual(self.values(), ["submitted", value])
                self.assertEqual(self.rows[-1][1], "client-a")
                self.assertEqual(self.pending, {})
                dp._expire_arrival(self.rows[0][2]["request_id"])  # a timer that lost the race adds nothing
                self.assertEqual(self.values(), ["submitted", value])

    def test_broken_service_log_costs_no_arrival_and_no_row(self):
        with (
            patch("builtins.print", side_effect=OSError("stdout is gone")),
            patch.object(self.runtime, "submit") as submit,
        ):
            self.post()
            self.outcome(self.rows[-1][2]["request_id"], True)
            self.post()
            dp._expire_arrival(self.rows[-1][2]["request_id"])
            submit.side_effect = RuntimeError("loop closed")
            handler = self.post()
        self.assertEqual(submit.call_count, 3)
        self.assertEqual(self.values(), [
            "submitted", "forced", "submitted", "no_outcome", "submitted", "ignored:submit_failed",
        ])
        handler._json.assert_called_once_with(503, {"ok": False, "error": "DLS 2 submit failed"})

    def test_event_log_and_service_log_both_broken_still_submit(self):
        with (
            patch.object(dp, "record", REAL_RECORD),
            patch.object(dp, "EVENT_LOG", "/nonexistent-dir-dls-test/events.csv"),
            patch.object(dp, "_warned", set()),
            patch("builtins.print", side_effect=OSError("stdout is gone")),
            patch.object(self.runtime, "submit") as submit,
        ):
            handler = self.post()
        submit.assert_called_once()
        handler._json.assert_called_once_with(200, {"ok": True, "action": "submitted"})

    def test_request_text_cannot_add_or_break_service_log_lines(self):
        self.post(reason="x\narrival trigger: forged", camera="a\r\nb\ud800")
        self.outcome(self.rows[0][2]["request_id"], False)
        self.assertEqual(len(self.lines), 2)
        for line in self.lines:
            self.assertTrue(line.isprintable(), repr(line))

    def test_full_list_closes_the_oldest_with_a_row(self):
        with patch.object(dp, "PENDING_ARRIVAL_MAX", 3):
            for n in range(5):
                self.post(n=n)
        closed = [(value, detail["n"]) for value, _, detail in self.rows if value != "submitted"]
        self.assertEqual(closed, [("no_outcome", 0), ("no_outcome", 1)])
        self.assertEqual(len(self.pending), 3)
        self.assertEqual(sum("no outcome received" in line for line in self.lines), 2)

    def test_outcome_and_expiry_together_claim_the_request_once(self):
        patcher = patch.object(threading, "excepthook")
        crashed = patcher.start()
        self.addCleanup(patcher.stop)
        for _ in range(200):
            self.rows.clear()
            self.post()
            request_id = self.rows[0][2]["request_id"]
            barrier = threading.Barrier(2)

            def race(action, barrier=barrier):
                barrier.wait()
                action()

            threads = [
                threading.Thread(target=race, args=(lambda rid=request_id: dp._expire_arrival(rid),)),
                threading.Thread(target=race, args=(lambda rid=request_id: self.outcome(rid, True),)),
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=5)
            claimed = [value for value, source, _ in self.rows[1:] if source == "client-a"]
            self.assertIn(claimed, (["forced"], ["no_outcome"]))
            # The loser of the race takes nothing: an outcome that lost is still recorded, as an unknown one.
            late = [value for value, source, _ in self.rows[1:] if source == "dls2"]
            self.assertEqual(late, ["forced"] if claimed == ["no_outcome"] else [])
            crashed.assert_not_called()

    def test_late_outcome_is_recorded_and_takes_no_other_request_detail(self):
        self.ttl(0.05)
        self.post(camera="Lost")
        self.assertTrue(self.expired.wait(5), f"never closed: {self.values()}")
        first_id = self.rows[0][2]["request_id"]
        self.ttl(30)
        self.post(source="client-b", camera="Waiting")
        second_id = self.rows[-1][2]["request_id"]

        self.outcome(first_id, False)
        self.assertEqual(self.rows[-1], (
            "ignored:house_home", "dls2", {"reason": "protect-garage", "request_id": first_id},
        ))
        self.assertIsNone(dp._last_arrival)
        self.outcome(first_id, True)
        self.assertEqual(self.rows[-1][:2], ("forced", "dls2"))
        self.assertIsNotNone(dp._last_arrival)
        self.assertEqual(list(self.pending), [second_id])

    def test_submit_failure_leaves_no_later_terminal_row(self):
        self.ttl(0.05)
        with patch.object(self.runtime, "submit", side_effect=RuntimeError("loop closed")):
            handler = self.post()
        time.sleep(0.2)
        self.assertEqual(self.values(), ["submitted", "ignored:submit_failed"])
        self.assertEqual(self.pending, {})
        handler._json.assert_called_once_with(503, {"ok": False, "error": "DLS 2 submit failed"})

    def test_timer_that_cannot_start_is_a_failed_submit(self):
        with (
            patch.object(threading.Timer, "start", side_effect=RuntimeError("can't start new thread")),
            patch.object(self.runtime, "submit") as submit,
        ):
            handler = self.post()
        submit.assert_not_called()
        self.assertEqual(self.values(), ["submitted", "ignored:submit_failed"])
        self.assertEqual(self.pending, {})
        handler._json.assert_called_once_with(503, {"ok": False, "error": "DLS 2 submit failed"})

    def test_event_log_failure_in_the_timer_warns_and_carries_on(self):
        self.ttl(0.05)
        with (
            patch.object(dp, "record", REAL_RECORD),
            patch.object(dp, "EVENT_LOG", "/nonexistent-dir-dls-test/events.csv"),
            patch.object(dp, "_warned", set()),
            patch.object(threading, "excepthook") as crashed,
        ):
            for _ in range(2):
                self.expired.clear()
                self.post()
                self.assertTrue(self.expired.wait(5))
        crashed.assert_not_called()
        self.assertEqual(sum("event log write failed" in line for line in self.lines), 1)
        self.assertEqual(sum("no outcome received" in line for line in self.lines), 2)

    def test_many_requests_at_once_are_each_closed_once(self):
        self.ttl(2)
        posters = [threading.Thread(target=self.post, kwargs={"n": n}) for n in range(40)]
        for thread in posters:
            thread.start()
        for thread in posters:
            thread.join(timeout=5)
        ids = {detail["n"]: detail["request_id"] for value, _, detail in self.rows if value == "submitted"}
        for n in range(0, 40, 2):
            self.outcome(ids[n], False)
        deadline = time.monotonic() + 10
        while self.values().count("no_outcome") < 20 and time.monotonic() < deadline:
            time.sleep(0.02)
        closed = {}
        for value, _, detail in self.rows:
            if value != "submitted":
                closed.setdefault(detail["n"], []).append(value)
        self.assertEqual(closed, {n: ["no_outcome" if n % 2 else "ignored:house_home"] for n in range(40)})
        self.assertEqual(self.pending, {})


class PackagingCases(unittest.TestCase):
    def test_live_deploy_dependency_pin_and_unused_dockerfile(self):
        directory = Path(__file__).resolve().parent
        requirements = (directory / "requirements.txt").read_text().splitlines()
        self.assertEqual([line for line in requirements if line.startswith("aioesphomeapi")], ["aioesphomeapi==46.33.0"])
        dockerfile = (directory / "Dockerfile").read_text().splitlines()
        self.assertTrue(dockerfile[0].startswith("# Unused by the live deploy"))
        self.assertIn("FROM python:3.12-slim", dockerfile)

    def test_wrapper_finds_brain_packages_from_install_layout(self):
        presence_dir = Path(__file__).resolve().parent
        wrapper = presence_dir / "dls-presence-run"
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp) / "app"
            app_dir.mkdir()
            shutil.copy2(presence_dir / "dls_presence.py", app_dir / "dls_presence.py")
            brain_copy = app_dir / "dls-brain"
            brain_copy.mkdir()
            shutil.copytree(BRAIN_DIR / "dls", brain_copy / "dls")
            shutil.copytree(BRAIN_DIR / "dls2rt", brain_copy / "dls2rt")
            cfg = Path(tmp) / "house.yaml"
            cfg.write_text(
                (BRAIN_DIR / "config" / "house.yaml")
                .read_text(encoding="utf-8")
                .replace("lat: <home_lat>, lon: <home_lon>, tz: <home_tz>",
                         "lat: 42.0, lon: -85.0, tz: America/New_York"),
                encoding="utf-8",
            )
            env = {
                "PATH": os.environ.get("PATH", ""),
                "DLS_PRESENCE_DIR": str(app_dir),
                "DLS_BRAIN_DIR": str(brain_copy),
                "DLS_PRESENCE_PYTHON": sys.executable,
                "PROM_URL": "http://127.0.0.1:9090",
                "DLS2_CONFIG": str(cfg),
            }
            # Expect the live-mode guard failure (past import + config load), never ModuleNotFoundError.
            res = subprocess.run([str(wrapper)], env=env, capture_output=True, text=True, timeout=15)
            self.assertNotIn("ModuleNotFoundError", res.stdout + res.stderr)
            self.assertIn("DLS2_SHADOW_ONLY=0", res.stdout + res.stderr)

            # Missing brain directory fails loudly with an actionable error.
            bad_env = dict(env, DLS_BRAIN_DIR=str(Path(tmp) / "missing"))
            bad = subprocess.run([str(wrapper)], env=bad_env, capture_output=True, text=True, timeout=15)
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn("missing dls/dls2rt packages", bad.stderr)
