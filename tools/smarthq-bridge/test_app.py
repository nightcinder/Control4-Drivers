"""Unit tests for smarthq-bridge (0.2.1): state transition logging and HTTP access suppression.

Run: python -m unittest discover -s smarthq-bridge -p "test_*.py"
gehomesdk and aiohttp are stubbed so tests run with stdlib only.
"""
from __future__ import annotations

import asyncio
import sys
import types
import unittest
from enum import Enum
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))


class _FakeErdCode(Enum):
    NICKNAME = "NICKNAME"
    HOOD_LIGHT_LEVEL = "HOOD_LIGHT_LEVEL"
    HOOD_FAN_SPEED = "HOOD_FAN_SPEED"
    DISHWASHER_CYCLE_STATE = "DISHWASHER_CYCLE_STATE"
    DISHWASHER_TIME_REMAINING = "DISHWASHER_TIME_REMAINING"
    DISHWASHER_DOOR_STATUS = "DISHWASHER_DOOR_STATUS"
    UPPER_OVEN_CURRENT_STATE = "UPPER_OVEN_CURRENT_STATE"
    UPPER_OVEN_DISPLAY_TEMPERATURE = "UPPER_OVEN_DISPLAY_TEMPERATURE"
    UPPER_OVEN_COOK_MODE = "UPPER_OVEN_COOK_MODE"
    UPPER_OVEN_COOK_TIME_REMAINING = "UPPER_OVEN_COOK_TIME_REMAINING"
    UPPER_OVEN_KITCHEN_TIMER = "UPPER_OVEN_KITCHEN_TIMER"
    LOWER_OVEN_CURRENT_STATE = "LOWER_OVEN_CURRENT_STATE"
    LOWER_OVEN_DISPLAY_TEMPERATURE = "LOWER_OVEN_DISPLAY_TEMPERATURE"
    LOWER_OVEN_COOK_MODE = "LOWER_OVEN_COOK_MODE"
    LOWER_OVEN_COOK_TIME_REMAINING = "LOWER_OVEN_COOK_TIME_REMAINING"
    LOWER_OVEN_KITCHEN_TIMER = "LOWER_OVEN_KITCHEN_TIMER"


class _FakeHoodLightLevel(Enum):
    OFF = 0
    DIM = 1
    HIGH = 2


_aiohttp = types.ModuleType("aiohttp")
_aiohttp.ClientSession = object

_ge = types.ModuleType("gehomesdk")
_ge.EVENT_APPLIANCE_INITIAL_UPDATE = "init"
_ge.EVENT_APPLIANCE_UPDATE_RECEIVED = "update"
_ge.EVENT_CONNECTED = "connected"
_ge.ErdCode = _FakeErdCode
_ge.GeSmartHqLogin = object
_ge.GeWebsocketClient = object

_hood_enums = types.ModuleType("gehomesdk.erd.values.hood.common_enums")
_hood_enums.ErdHoodLightLevel = _FakeHoodLightLevel

sys.modules.setdefault("aiohttp", _aiohttp)
sys.modules.setdefault("gehomesdk", _ge)
sys.modules.setdefault("gehomesdk.erd", types.ModuleType("gehomesdk.erd"))
sys.modules.setdefault("gehomesdk.erd.values", types.ModuleType("gehomesdk.erd.values"))
sys.modules.setdefault("gehomesdk.erd.values.hood", types.ModuleType("gehomesdk.erd.values.hood"))
sys.modules.setdefault("gehomesdk.erd.values.hood.common_enums", _hood_enums)

import app  # noqa: E402


class FakeAppliance:
    def __init__(self, mac, atype, erds=None, available=True, name=None):
        self.mac_addr = mac
        self.appliance_type = SimpleNamespace(name=atype)
        self.available = available
        self.name = name
        self.erds = dict(erds or {})

    @property
    def known_properties(self):
        return list(self.erds.keys())

    def get_erd_value(self, code):
        return self.erds[code]

    def get_raw_erd_value(self, code):
        return ""


class SmartHQLoggingTests(unittest.TestCase):
    def setUp(self):
        self.dw_active = set()
        self.dw_done = set()
        self.prev_states = {}
        self.client = SimpleNamespace(appliances={})
        for p in (
            patch.object(app, "DW_SEEN_ACTIVE", self.dw_active),
            patch.object(app, "DW_DONE", self.dw_done),
            patch.object(app, "PREV_STATES", self.prev_states),
            patch.dict(app.STATE, {"client": self.client, "last_success": None, "error": None, "appliances": 0}),
        ):
            p.start()
            self.addCleanup(p.stop)

    def test_hood_transition_logs_once_and_repeat_logs_nothing(self):
        hood = FakeAppliance(
            "AA:BB:CC:01",
            "HOOD",
            erds={
                _FakeErdCode.NICKNAME: "Kitchen Hood",
                _FakeErdCode.HOOD_LIGHT_LEVEL: SimpleNamespace(name="OFF") if False else _FakeHoodLightLevel.OFF,
                _FakeErdCode.HOOD_FAN_SPEED: Enum("Fan", ["OFF", "LOW"]).OFF,
            },
        )
        self.client.appliances[hood.mac_addr] = hood

        with self.assertLogs(app.log, level="INFO") as cm:
            asyncio.run(app._on_update())
        self.assertEqual(len(cm.output), 1)
        self.assertIn("state Kitchen Hood online: None -> True", cm.output[0])

        with self.assertNoLogs(app.log, level="INFO"):
            asyncio.run(app._on_update())
            asyncio.run(app._on_update())

        hood.erds[_FakeErdCode.HOOD_LIGHT_LEVEL] = _FakeHoodLightLevel.HIGH
        with self.assertLogs(app.log, level="INFO") as cm:
            asyncio.run(app._on_update())
        self.assertEqual(len(cm.output), 1)
        self.assertIn("state Kitchen Hood light_level: OFF -> HIGH", cm.output[0])

        with self.assertNoLogs(app.log, level="INFO"):
            asyncio.run(app._on_update())

    def test_oven_temp_drift_silent_and_cook_state_logs_once(self):
        cook_state_enum = Enum("OvenState", ["BAKE_PREHEAT", "BAKE"])
        cook_mode = SimpleNamespace(temperature=350, cook_mode="BAKE")
        oven = FakeAppliance(
            "AA:BB:CC:02",
            "OVEN",
            name="Range",
            erds={
                _FakeErdCode.UPPER_OVEN_CURRENT_STATE: cook_state_enum.BAKE_PREHEAT,
                _FakeErdCode.UPPER_OVEN_DISPLAY_TEMPERATURE: 348,
                _FakeErdCode.UPPER_OVEN_COOK_MODE: cook_mode,
            },
        )
        self.client.appliances[oven.mac_addr] = oven

        with self.assertLogs(app.log, level="INFO"):
            asyncio.run(app._on_update())

        oven.erds[_FakeErdCode.UPPER_OVEN_DISPLAY_TEMPERATURE] = 349
        with self.assertNoLogs(app.log, level="INFO"):
            asyncio.run(app._on_update())
        oven.erds[_FakeErdCode.UPPER_OVEN_DISPLAY_TEMPERATURE] = 350
        with self.assertNoLogs(app.log, level="INFO"):
            asyncio.run(app._on_update())

        oven.erds[_FakeErdCode.UPPER_OVEN_CURRENT_STATE] = cook_state_enum.BAKE
        with self.assertLogs(app.log, level="INFO") as cm:
            asyncio.run(app._on_update())
        self.assertEqual(len(cm.output), 1)
        self.assertIn("upper_cook_state: BAKE_PREHEAT -> BAKE", cm.output[0])
        self.assertIn("upper_preheating: True -> False", cm.output[0])

    def test_dishwasher_time_tick_silent_and_cycle_done_logs_once(self):
        cycle_enum = Enum("Cycle", ["WASH", "CYCLE_INACTIVE"])
        door_enum = Enum("Door", ["CLOSED", "OPEN"])
        dw = FakeAppliance(
            "AA:BB:CC:03",
            "DISHWASHER",
            name="Dishwasher",
            erds={
                _FakeErdCode.DISHWASHER_CYCLE_STATE: cycle_enum.WASH,
                _FakeErdCode.DISHWASHER_TIME_REMAINING: 3600,
                _FakeErdCode.DISHWASHER_DOOR_STATUS: door_enum.CLOSED,
            },
        )
        self.client.appliances[dw.mac_addr] = dw

        with self.assertLogs(app.log, level="INFO"):
            asyncio.run(app._on_update())

        dw.erds[_FakeErdCode.DISHWASHER_TIME_REMAINING] = 3540
        with self.assertNoLogs(app.log, level="INFO"):
            asyncio.run(app._on_update())

        dw.erds[_FakeErdCode.DISHWASHER_CYCLE_STATE] = cycle_enum.CYCLE_INACTIVE
        dw.erds[_FakeErdCode.DISHWASHER_TIME_REMAINING] = 0
        with self.assertLogs(app.log, level="INFO") as cm:
            asyncio.run(app._on_update())
        self.assertEqual(len(cm.output), 1)
        self.assertIn("cycle_state: WASH -> CYCLE_INACTIVE", cm.output[0])
        self.assertIn("cycle_done: False -> True", cm.output[0])

    def test_http_access_log_suppressed_without_hiding_errors(self):
        handler = app.Handler.__new__(app.Handler)
        handler.address_string = lambda: "127.0.0.1"
        handler.requestline = "GET /appliances HTTP/1.1"
        with self.assertNoLogs(app.log, level="INFO"):
            handler.log_request(200, 128)
        with self.assertLogs(app.log, level="WARNING") as cm:
            handler.log_error("code %d, message %s", 400, "Bad request")
        self.assertEqual(len(cm.output), 1)
        self.assertIn("400", cm.output[0])


class _StopLoop(BaseException):
    """Sentinel BaseException to exit _bridge_thread after N scripted iterations."""


class _FakeSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class SmartHQReconnectLoggingTests(unittest.TestCase):
    def setUp(self):
        p = patch.dict(
            app.STATE,
            {"client": None, "last_success": None, "error": None, "appliances": 0, "connected": False},
            clear=True,
        )
        p.start()
        self.addCleanup(p.stop)

    def _run_bridge_loop(self, creds_seq, outcomes):
        creds_iter = iter(creds_seq)
        outcomes_iter = iter(outcomes)
        sleeps = []
        observed_while_connected = []

        class FakeClient:
            def __init__(self, *_args, **_kwargs):
                self.handlers = {}
                self.appliances = {}

            def add_event_handler(self, event, cb):
                self.handlers.setdefault(event, []).append(cb)

            async def async_get_credentials_and_run(self, _session):
                outcome = next(outcomes_iter)
                connect_events = outcome.get("connect_events", 1 if outcome.get("connect") else 0)
                loop = asyncio.get_running_loop()
                for _ in range(connect_events):
                    for cb in self.handlers.get(app.EVENT_CONNECTED, ()):
                        loop.create_task(cb(None))
                    await asyncio.sleep(0)
                if connect_events:
                    observed_while_connected.append((app.STATE.get("connected"), app.STATE.get("error")))
                err = outcome.get("error")
                if err is not None:
                    raise err

        def fake_sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) >= len(creds_seq):
                raise _StopLoop()

        with patch.object(app, "load_creds", side_effect=lambda: next(creds_iter)), \
                patch.object(app.time, "sleep", side_effect=fake_sleep), \
                patch.object(app.aiohttp, "ClientSession", _FakeSession), \
                patch.object(app, "GeWebsocketClient", FakeClient):
            with self.assertLogs(app.log, level="INFO") as cm:
                with self.assertRaises(_StopLoop):
                    app._bridge_thread()

        return cm.output, sleeps, observed_while_connected

    def test_repeated_failures_log_once_and_connect_resets_dedup(self):
        creds = {"username": "u@example.com", "region": "US", "refresh_token": "tok"}
        outcomes = [
            {"error": ConnectionError("outage 1")},
            {"error": ConnectionError("outage 2")},
            {"error": ConnectionError("outage 3")},
            {"error": TimeoutError("timeout 1")},
            {"error": TimeoutError("timeout 2")},
            {"connect_events": 2, "error": TimeoutError("dropped after recovery")},
            {"error": TimeoutError("outage again")},
        ]
        logs, sleeps, observed = self._run_bridge_loop([creds] * len(outcomes), outcomes)

        self.assertEqual(sleeps, [app.RETRY_S] * len(outcomes))
        self.assertEqual(observed, [(True, None)])
        self.assertEqual(app.STATE["error"], "TimeoutError")
        self.assertFalse(app.STATE.get("connected", False))
        self.assertEqual(
            logs,
            [
                "WARNING:smarthq-bridge:smarthq connection ended: ConnectionError",
                "WARNING:smarthq-bridge:smarthq connection ended: TimeoutError",
                "INFO:smarthq-bridge:smarthq connected",
                "WARNING:smarthq-bridge:smarthq connection ended: TimeoutError",
            ],
        )

    def test_repeated_clean_stops_without_connect_log_once(self):
        creds = {"username": "u@example.com", "region": "US", "refresh_token": "tok"}
        outcomes = [
            {},
            {},
            {"connect": True},
            {},
        ]
        logs, sleeps, observed = self._run_bridge_loop([creds] * len(outcomes), outcomes)

        self.assertEqual(sleeps, [app.RETRY_S] * len(outcomes))
        self.assertEqual(observed, [(True, None)])
        self.assertEqual(
            logs,
            [
                "WARNING:smarthq-bridge:smarthq connection ended: client stopped",
                "INFO:smarthq-bridge:smarthq connected",
                "WARNING:smarthq-bridge:smarthq connection ended: client stopped",
            ],
        )

    def test_not_logged_in_logs_once_and_resets_after_connect(self):
        creds = {"username": "u@example.com", "region": "US", "refresh_token": "tok"}
        creds_seq = [None, None, creds, None, None]
        outcomes = [{"connect": True}]
        logs, sleeps, observed = self._run_bridge_loop(creds_seq, outcomes)

        self.assertEqual(sleeps, [app.RETRY_S] * len(creds_seq))
        self.assertEqual(observed, [(True, None)])
        self.assertEqual(app.STATE["error"], "not logged in")
        self.assertEqual(
            logs,
            [
                "WARNING:smarthq-bridge:smarthq-bridge not logged in",
                "INFO:smarthq-bridge:smarthq connected",
                "WARNING:smarthq-bridge:smarthq connection ended: client stopped",
                "WARNING:smarthq-bridge:smarthq-bridge not logged in",
            ],
        )


if __name__ == "__main__":
    unittest.main()
