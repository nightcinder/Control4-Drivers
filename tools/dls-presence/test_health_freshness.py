"""Regression: a connected ESPHome source must stay fresh past 3 x poll_s.

The DLS 2 presence rewrite stamped `esp:<host>` health only once, right after subscribe. freshness() calls a
source stale after 3 x its poll interval, so every healthy push connection turned /health into a 503 about
180 s after it connected, and Uptime Kuma #116 stayed red. The fix stamps health inside the connected loop;
this test runs the real _device_loop against a fake client and a fake clock and reads the real freshness().
"""

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dls_presence as dp

HOST = "sensor.example"
START = 1_000_000.0
SAMPLES = (60, 120, 179, 181, 240, 300)  # both sides of the 3 x 60 s stale threshold and well past it


class BinarySensorInfo:
    def __init__(self, key, object_id):
        self.key = key
        self.object_id = object_id


def connected_client(entities):
    return Mock(
        connect=AsyncMock(),
        list_entities_services=AsyncMock(return_value=(entities, [])),
        subscribe_states=Mock(return_value=None),
        disconnect=AsyncMock(),
        is_connected=True,
    )


class ConnectedSourceFreshness(unittest.TestCase):
    def setUp(self):
        health = patch.object(dp, "_extra_health", {})
        health.start()
        self.addCleanup(health.stop)
        self.watcher = dp.EsphomeWatcher(log=lambda *_: None)
        self.watcher.add_device(HOST)

    def test_connected_source_stays_fresh_past_three_poll_intervals(self):
        clock = [START]
        samples = {}

        async def sleep(seconds):
            self.assertEqual(seconds, 1)
            clock[0] += seconds
            age = int(clock[0] - START)
            if age in SAMPLES:
                samples[age] = dp.freshness()[f"esp:{HOST}"]
            if age >= max(SAMPLES):
                raise asyncio.CancelledError()

        async def run():
            with self.assertRaises(asyncio.CancelledError):
                await self.watcher._device_loop(HOST, self.watcher.devs[HOST])

        client = connected_client([BinarySensorInfo(1, "occupancy"), BinarySensorInfo(2, "pir")])
        with (
            patch.dict(sys.modules, {"aioesphomeapi": SimpleNamespace(APIClient=Mock(return_value=client))}),
            patch.object(asyncio, "sleep", sleep),
            patch.object(dp.time, "time", lambda: clock[0]),
        ):
            asyncio.run(run())

        self.assertEqual(sorted(samples), list(SAMPLES))
        for age, fresh in sorted(samples.items()):
            with self.subTest(seconds_connected=age):
                self.assertTrue(fresh["ever_ok"], fresh)
                self.assertFalse(fresh["stale"], fresh)
                # A stamp every tick keeps the age at one tick, never at 3 x poll_s or more.
                self.assertLessEqual(fresh["last_ok_age_s"], 1, fresh)


if __name__ == "__main__":
    unittest.main()
