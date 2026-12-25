"""Exercise native API transport into the DLS 2 adapter without hardware."""

import asyncio
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, call, patch

import dls_presence as dp

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dls-brain"))

from dls.brain import SensorEvent, SensorLinkEvent, SensorLostEvent, SensorUnknownEvent
from dls.config import SensorConfig
from dls2rt.adapter import SensorAdapter


class BinarySensorInfo:
    def __init__(self, key, object_id):
        self.key = key
        self.object_id = object_id


class SensorInfo(BinarySensorInfo):
    def __init__(self, key, object_id, unit):
        super().__init__(key, object_id)
        self.unit_of_measurement = unit


def client_for(entities, initial_states=()):
    def subscribe(callback):
        for key, state, missing in initial_states:
            callback(SimpleNamespace(key=key, state=state, missing_state=missing))

    return Mock(
        connect=AsyncMock(),
        list_entities_services=AsyncMock(return_value=(entities, [])),
        subscribe_states=Mock(side_effect=subscribe),
        disconnect=AsyncMock(),
        is_connected=True,
    )


class EsphomeCases(unittest.TestCase):
    host = "sensor.example"

    def setUp(self):
        health = patch.object(dp, "_extra_health", {})
        health.start()
        self.addCleanup(health.stop)
        self.logs = []
        self.events = []
        self.targets = Mock()
        self.watcher = dp.EsphomeWatcher(log=self.logs.append)
        sensor = SensorConfig("room_sensor", "<host>", "occupancy", "pir", sensor_class="xy")
        bedroom = SensorConfig("bedroom", "<host>", "occupancy", "pir", sensor_class="xy")
        config = SimpleNamespace(sensors={sensor.id: sensor, bedroom.id: bedroom})
        self.adapter = SensorAdapter(
            config, {sensor.id: {"host": self.host}, bedroom.id: {"host": "bedroom.example"}},
            self.events.append, log_target=self.targets,
        )
        self.adapter.attach(self.watcher)

    def run_device(self, factory, sleep):
        async def run():
            with self.assertRaises(asyncio.CancelledError):
                await self.watcher._device_loop(self.host, self.watcher.devs[self.host])

        with (
            patch.dict(sys.modules, {"aioesphomeapi": SimpleNamespace(APIClient=factory)}),
            patch.object(asyncio, "sleep", sleep),
        ):
            asyncio.run(run())

    def test_key_mismatch_warns_and_keeps_existing_key(self):
        watcher = dp.EsphomeWatcher(log=self.logs.append)
        watcher.add_device(self.host, "test-existing")
        watcher.add_device(self.host, "test-existing")
        self.assertEqual(self.logs, [])
        watcher.add_device(self.host, "test-proposed")
        self.assertEqual(len(self.logs), 1)
        self.assertIn("key mismatch", self.logs[0])
        self.assertNotIn("test-existing", self.logs[0])
        self.assertNotIn("test-proposed", self.logs[0])
        self.assertEqual(watcher.devs, {self.host: {"key": "test-existing"}})

    def test_device_loop_sends_inventory_before_baseline_and_forwards_live_updates(self):
        self.assertEqual(set(self.watcher.devs), {self.host, "bedroom.example"})
        entities = [
            BinarySensorInfo(1, "occupancy"),
            BinarySensorInfo(2, "pir"),
            SensorInfo(3, "light", "lx"),
            BinarySensorInfo(4, "tracking"),
            SensorInfo(5, "target_1_x", "mm"),
            SensorInfo(6, "target_1_y", "mm"),
            SensorInfo(7, "target_1_speed", "cm/s"),
        ]
        client = client_for(entities, [
            (1, True, False), (2, False, True), (3, 42.0, False), (4, True, False),
            (5, 1500, False), (6, 2500, False), (7, 0, False),
        ])
        factory = Mock(return_value=client)

        async def live_update_then_stop(delay):
            self.assertEqual(delay, 1)
            callback = client.subscribe_states.call_args.args[0]
            callback(SimpleNamespace(key=2, state=False, missing_state=False))
            raise asyncio.CancelledError()

        self.run_device(factory, live_update_then_stop)
        factory.assert_called_once_with(
            self.host, dp.ESPHOME_PORT, "", noise_psk=None, timezone=os.environ.get("TZ") or None,
        )
        client.connect.assert_awaited_once_with(login=True)
        self.assertEqual(self.events, [
            SensorLinkEvent("room_sensor"),
            SensorLinkEvent("room_sensor", entities=frozenset({"occupancy", "pir"})),
            SensorEvent("room_sensor", occupancy=True),
            SensorUnknownEvent("room_sensor", ("pir",)),
            SensorEvent("room_sensor", lux=42.0),
            SensorEvent("room_sensor", pir=False),
        ])
        self.targets.assert_called_once_with(sensor="room_sensor", input="ld2450_target", target="1",
                                            x_m=1.5, y_m=2.5, speed=0, speed_unit="cm/s")
        client.disconnect.assert_awaited_once_with()
        self.assertEqual(self.logs, [])

    def test_missing_declared_entity_marks_sensor_down(self):
        for present, missing in (("occupancy", "pir"), ("pir", "occupancy")):
            with self.subTest(missing=missing):
                client = client_for([BinarySensorInfo(1, present)])
                self.run_device(Mock(return_value=client), AsyncMock(side_effect=asyncio.CancelledError))
                self.assertIn("presence_capability_missing{sensor=room_sensor}", self.adapter.alerts)
                self.assertIn("presence_sensor_down{sensor=room_sensor}", self.adapter.alerts)
                self.assertEqual(self.events[-1], SensorLinkEvent("room_sensor", entities=frozenset({present})))

    def test_all_declared_entities_leave_transport_fresh_and_sensor_up(self):
        client = client_for([BinarySensorInfo(1, "occupancy"), BinarySensorInfo(2, "pir")])
        self.run_device(Mock(return_value=client), AsyncMock(side_effect=asyncio.CancelledError))
        self.assertTrue(dp._extra_health[f"esp:{self.host}"]["ok"])
        fresh = dp.freshness()[f"esp:{self.host}"]
        self.assertFalse(fresh["stale"])
        self.assertNotIn("reason", fresh)
        self.assertEqual(self.adapter.alerts, set())
        self.assertEqual(self.logs, [])

    def test_disconnected_before_retry_after_subscribe_error(self):
        client = client_for([BinarySensorInfo(1, "occupancy")])

        def broken_subscribe(callback):
            callback(SimpleNamespace(key=1, state=True))
            raise RuntimeError("subscription failed")

        async def disconnect():
            client.is_connected = False

        client.subscribe_states.side_effect = broken_subscribe
        client.disconnect.side_effect = disconnect

        async def check_before_retry(delay):
            self.assertEqual(delay, 5)
            client.disconnect.assert_awaited_once_with()
            self.assertFalse(client.is_connected)
            self.assertEqual(self.events, [SensorLostEvent("room_sensor")])
            raise asyncio.CancelledError()

        self.run_device(Mock(return_value=client), check_before_retry)

    def test_client_init_error_is_caught_and_retried(self):
        client = client_for([BinarySensorInfo(1, "occupancy"), BinarySensorInfo(2, "pir")], [(1, True, False)])
        factory = Mock(side_effect=[ValueError("bad key"), client])
        sleep = AsyncMock(side_effect=[None, asyncio.CancelledError])
        self.run_device(factory, sleep)
        self.assertEqual(factory.call_count, 2)
        self.assertEqual(sleep.await_args_list, [call(5), call(1)])
        self.assertTrue(any("ValueError" in message for message in self.logs))
        self.assertEqual(self.events, [
            SensorLostEvent("room_sensor"),
            SensorLinkEvent("room_sensor"),
            SensorLinkEvent("room_sensor", entities=frozenset({"occupancy", "pir"})),
            SensorEvent("room_sensor", occupancy=True),
        ])
        self.assertTrue(dp._extra_health[f"esp:{self.host}"]["ok"])
