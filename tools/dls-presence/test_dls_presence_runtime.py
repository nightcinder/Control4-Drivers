"""Exercise the presence service's DLS 2 boundary with fake inputs."""

import builtins
import io
import os
from pathlib import Path
import signal
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

import dls_presence as dp

BRAIN_DIR = Path(__file__).resolve().parents[1] / "dls-brain"
sys.path.insert(0, str(BRAIN_DIR))

from dls.brain import ArrivalTriggerEvent, RobotEvent
from dls2rt.adapter import RobotAdapter
from dls2rt.runtime import Runtime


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
        dp._pending_arrivals.clear()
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

    def test_arrival_submits_trigger_for_authorized_request(self):
        runtime = Mock()
        with (
            patch.object(dp, "_dls2", runtime),
            patch.object(dp, "_last_state", "HOME"),
            patch.object(dp, "_last_arrival", None),
            patch.object(dp, "ARRIVAL_TOKEN", "test-arrival"),
            patch.object(dp, "record") as record,
            patch("builtins.print"),
        ):
            self.handler.do_POST()
            runtime.submit.assert_not_called()
            self.handler._json.assert_called_once_with(403, {"ok": False, "error": "forbidden"})
            self.handler.headers["X-Arrival-Token"] = "test-arrival"
            self.handler.do_POST()
            # Service does not claim forced before the brain decides.
            self.assertIsNone(dp._last_arrival)

        runtime.submit.assert_called_once_with(ArrivalTriggerEvent())
        self.handler._json.assert_called_with(200, {"ok": True, "action": "submitted"})
        record.assert_not_called()

    def test_arrival_classifies_garage_and_malformed_bodies(self):
        cases = [
            (b'{"reason": "protect-garage", "camera": "Garage"}', ArrivalTriggerEvent(only_when_away=True, reason="protect-garage")),
            (b'{"reason": "tailwind-close", "door": "door1"}', ArrivalTriggerEvent(only_when_away=True, reason="tailwind-close")),
            (b'{"reason": "tailwind-open", "door": "door1"}', ArrivalTriggerEvent(only_when_away=True, reason="tailwind-open")),
            (b'{"reason": "phone-shortcut"}', ArrivalTriggerEvent(only_when_away=False, reason="phone-shortcut")),
            (b'{"reason": 123}', ArrivalTriggerEvent(only_when_away=False, reason="")),
            (b'{"reason": ["protect-garage"]}', ArrivalTriggerEvent(only_when_away=False, reason="")),
            (b'{"reason": null}', ArrivalTriggerEvent(only_when_away=False, reason="")),
            (b"[]", ArrivalTriggerEvent(only_when_away=False, reason="")),
            (b'"x"', ArrivalTriggerEvent(only_when_away=False, reason="")),
            (b"null", ArrivalTriggerEvent(only_when_away=False, reason="")),
            (b"{not-json", ArrivalTriggerEvent(only_when_away=False, reason="")),
            (b"", ArrivalTriggerEvent(only_when_away=False, reason="")),
        ]
        for raw, expected in cases:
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
                runtime.submit.assert_called_once_with(expected)
                self.handler._json.assert_called_once_with(200, {"ok": True, "action": "submitted"})
                record.assert_not_called()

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
            # Ignored garage signal leaves _last_arrival untouched and records ignored + why
            dp._handle_arrival_outcome(ArrivalOutcome(
                time=now, forced=False, only_when_away=True, reason="protect-garage",
                outcome="ignored", why="house_home",
            ))
            self.assertIsNone(dp._last_arrival)
            record.assert_called_once_with(
                "trigger", source="localhost", value="ignored:house_home", detail='{"reason": "protect-garage"}',
            )
            self.assertTrue(any("ignored" in str(c) and "house_home" in str(c) for c in printed.call_args_list))

            # Forced signal sets _last_arrival and records forced
            self.handler.rfile = io.BytesIO(raw_garage)
            self.handler.do_POST()
            dp._handle_arrival_outcome(ArrivalOutcome(
                time=now, forced=True, only_when_away=True, reason="protect-garage",
                outcome="forced", why="house_away",
            ))
            self.assertIsNotNone(dp._last_arrival)
            self.assertEqual(
                record.call_args_list[-1],
                call("trigger", source="localhost", value="forced", detail='{"reason": "protect-garage"}'),
            )

        # Event-log write failure warns once and never raises
        with (
            patch.object(dp, "EVENT_LOG", "/nonexistent-dir-dls-test/events.csv"),
            patch.object(dp, "_warned", set()),
            patch("builtins.print") as printed,
        ):
            dp._handle_arrival_outcome(ArrivalOutcome(
                time=now, forced=False, only_when_away=True, reason="tailwind-close",
                outcome="ignored", why="away_debounce",
            ))
            self.assertTrue(any("event log write failed" in str(c) for c in printed.call_args_list))

        # Runtime._drain_arrivals isolates callback exceptions and still clears outcomes
        outcome = ArrivalOutcome(
            time=now, forced=False, only_when_away=True, reason="protect-garage",
            outcome="ignored", why="house_home",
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
