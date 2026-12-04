"""v2.0.1 tests: at night a stationary tracked target (radar ghost) is not motion evidence.

Night 2026-12-02/03: the Bar EPP tracked one target at x~1.5 m, y~2.4 m from 23:07:41 to 07:27:21
with |speed| <= 0.2 and +-0.1 m jitter. tracking_presence stayed True, the night rule kept resetting its stuck
timer, and the Living Room never tripped. These tests replay that pattern.
"""
import os
import random
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dls_presence as dp  # noqa: E402


def local_ts(h, m):
    lt = time.localtime()
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, h, m, 0, 0, 0, -1))


BAR = {"host": "bar", "entity": "occupancy", "pir": "motion", "track": "tracking_presence", "nightPir": False}
NIGHT = (23 * 60, 7 * 60, 10)


def watcher(**extra):
    d = dict(BAR, **extra)
    w = dp.EsphomeWatcher({"LivingRoom": [d]}, log=lambda *_: None)
    w.state[("bar", "occupancy")] = True
    w.state[("bar", "motion")] = False
    w.state[("bar", "tracking_presence")] = True
    return w


def ghost(w, t, rng, x=1500, y=2400, n=1):
    """One ~1 Hz ghost sample: +-100 mm jitter, an occasional 600 mm single-sample jump."""
    jx, jy = rng.uniform(-100, 100), rng.uniform(-100, 100)
    if rng.random() < 0.02:
        jx, jy = 330, -500
    w.feed_target("bar", f"target_{n}_x", x + jx, t)
    w.feed_target("bar", f"target_{n}_y", y + jy, t)


class TargetMotionT(unittest.TestCase):
    def test_jitter_in_place_never_moves(self):
        tm, rng = dp.TargetMotion(), random.Random(1)
        for i in range(3600):
            jx, jy = rng.uniform(-100, 100), rng.uniform(-100, 100)
            if i % 50 == 0:
                jx, jy = 330, -500
            tm.feed("target_1_x", 1500 + jx, i)
            tm.feed("target_1_y", 2400 + jy, i)
        self.assertIsNone(tm.moved_at)
        self.assertFalse(tm.moving(3600))

    def test_walking_target_moves(self):
        tm = dp.TargetMotion()
        for i in range(20):                       # walk 2 m along x at 0.25 m/s
            tm.feed("target_1_x", 500 + i * 250, i * 0.5 + 100)
            tm.feed("target_1_y", 2000, i * 0.5 + 100)
        self.assertTrue(tm.moving(110))
        self.assertFalse(tm.moving(110 + dp.TRACK_MOVE_SEC + 1))

    def test_inactive_target_and_zero_position_end_the_target(self):
        tm = dp.TargetMotion()
        tm.feed("target_2_x", 1000, 0)
        tm.feed("target_2_y", 1000, 0)
        tm.feed("target_2_active", False, 1)
        self.assertNotIn("2", tm.targets)
        tm.feed("target_2_x", 3000, 2)
        tm.feed("target_2_y", 3000, 2)          # new target: a fresh anchor, not a 2.8 m "move"
        self.assertIsNone(tm.moved_at)
        tm.feed("target_2_x", 0, 3)
        tm.feed("target_2_y", 0, 3)
        self.assertNotIn("2", tm.targets)


class NightGate(unittest.TestCase):
    def test_stationary_target_is_not_motion_at_night(self):
        w, rng = watcher(), random.Random(2)
        t0 = local_ts(23, 30)
        for i in range(60):
            ghost(w, t0 + i, rng)
        self.assertEqual(w.readings({"LivingRoom"}, t0 + 60)["LivingRoom"], (True, False))

    def test_daytime_keeps_raw_tracking(self):
        w, rng = watcher(), random.Random(3)
        t0 = local_ts(14, 0)
        for i in range(60):
            ghost(w, t0 + i, rng)
        self.assertEqual(w.readings(set(), t0 + 60)["LivingRoom"], (True, True))

    def test_moving_target_counts_at_night(self):
        w = watcher()
        t0 = local_ts(23, 30)
        for i in range(20):
            w.feed_target("bar", "target_1_x", 500 + i * 250, t0 + i * 0.5)
            w.feed_target("bar", "target_1_y", 2000, t0 + i * 0.5)
        self.assertEqual(w.readings({"LivingRoom"}, t0 + 10)["LivingRoom"], (True, True))
        self.assertEqual(w.readings({"LivingRoom"}, t0 + 10 + dp.TRACK_MOVE_SEC + 1)["LivingRoom"], (True, False))

    def test_track_move_mm_zero_keeps_old_rule(self):
        w = watcher(trackMoveMm=0)
        self.assertNotIn("bar", w.motion)
        self.assertEqual(w.readings({"LivingRoom"}, local_ts(23, 30))["LivingRoom"], (True, True))

    def test_device_without_target_sensors_falls_back_to_raw(self):
        w = watcher()
        w.motion["bar"].capable = False
        self.assertEqual(w.readings({"LivingRoom"}, local_ts(23, 30))["LivingRoom"], (True, True))

    def test_disconnect_resets_movement(self):
        w = watcher()
        t0 = local_ts(23, 30)
        for i in range(20):
            w.feed_target("bar", "target_1_x", 500 + i * 250, t0 + i * 0.5)
            w.feed_target("bar", "target_1_y", 2000, t0 + i * 0.5)
        w._set_all("bar", None)
        self.assertIsNone(w.motion["bar"].moved_at)


class GhostNightReplay(unittest.TestCase):
    """End to end through RoomTracker: the 12-02/03 ghost must trip the night rule and stay tripped."""

    def run_night(self, minutes, mover=None):
        cfg = dp.RoomCfg("LivingRoom", ["esp"], 240, [BAR], [], NIGHT, dp.RESTORE_HOLD_SEC)
        tr, w, rng = dp.RoomTracker(cfg), watcher(), random.Random(4)
        t0 = local_ts(23, 7)
        states = []
        for s in range(minutes * 60):
            now = t0 + s
            if mover and mover[0] <= s < mover[1]:
                w.feed_target("bar", "target_2_x", 500 + (s - mover[0]) % 8 * 400, now)   # pacing back and forth
                w.feed_target("bar", "target_2_y", 1500, now)
            ghost(w, now, rng)
            esp, pir = w.readings({"LivingRoom"} if dp.in_night(cfg, now) else set(), now)["LivingRoom"]
            states.append(tr.evaluate(now, esp, pir, None, False)["state"])
        return states

    def test_ghost_trips_by_23_18_and_stays_vacant(self):
        st = self.run_night(60)
        first0 = st.index(0)
        self.assertLessEqual(first0, 11 * 60, "night rule must trip about 10 min after the ghost appears")
        self.assertNotIn(1, st[first0:], "a stationary ghost must never restore the room")

    def test_real_movement_still_restores_after_hold(self):
        st = self.run_night(40, mover=(25 * 60, 27 * 60))
        self.assertEqual(st[24 * 60], 0)
        self.assertEqual(st[25 * 60 + 30], 0, "under restoreHoldSec the room stays vacant")
        self.assertEqual(st[26 * 60 + 30], 1, "about 60 s of real movement restores it")


if __name__ == "__main__":
    unittest.main()
