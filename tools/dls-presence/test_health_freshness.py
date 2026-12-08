"""Regression: a connected ESPHome source must stay fresh past 3 x its poll interval.

freshness() calls a source stale after 3 x its poll interval. The ESPHome device loop used to
stamp `esp:<host>` health only once, right after subscribe, so every healthy push connection
turned /health into a 503 about 180 s after it connected. The fix stamps health inside the
connected loop; this test runs the real _device_loop against a fake client and a fake clock and
reads the real freshness().

It also holds set_health() and freshness() against a concurrent writer: the ESPHome threads add
health entries while the HTTP thread walks the table, so the walk must not see a dict that is
growing under it ("dictionary changed size during iteration").

Run:  python test_health_freshness.py   (or: python -m unittest -v test_health_freshness)
"""

import asyncio
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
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
        # The repo watcher is room-keyed: one room holding the one device under test.
        self.watcher = dp.EsphomeWatcher(
            {"den": [{"host": HOST, "entity": "occupancy", "pir": "pir"}]},
            log=lambda *_: None,
        )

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

        entities = [BinarySensorInfo(1, "occupancy"), BinarySensorInfo(2, "pir")]
        client = connected_client(entities)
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

    def test_freshness_survives_health_written_from_other_threads(self):
        start = threading.Barrier(2)
        errors = []

        def writer():
            start.wait()
            try:
                for i in range(2000):
                    dp.set_health(f"esp:writer-{i}", True, 60)
            except Exception as e:          # pragma: no cover - only on the unlocked code
                errors.append(e)

        thread = threading.Thread(target=writer)
        thread.start()
        start.wait()
        try:
            for _ in range(2000):
                dp.freshness()              # must not raise "dictionary changed size"
        finally:
            thread.join()
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
