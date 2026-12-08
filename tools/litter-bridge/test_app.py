import asyncio
import os
import tempfile
import unittest
from datetime import datetime, timezone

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


if __name__ == "__main__":
    unittest.main()
