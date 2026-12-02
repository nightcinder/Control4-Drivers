"""v1.6.2 tests: tracking counts as motion evidence; night stuck rule; no alert for a night trip.

v1.6.7 adds: a night trip re-writes the EPP static ranges and presses the static apply buttons, and a night trip
is only restored by rooms.json "restoreHoldSec" seconds of continuous motion (default 60, 0 = old instant rule).
"""
import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dls_presence as dp
import test_dls_presence as base


def local_ts(h, m):
    lt = time.localtime()
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, h, m, 0, 0, 0, -1))


def cfg(night=(23 * 60, 7 * 60, 10), restore_hold=dp.RESTORE_HOLD_SEC):
    return dp.RoomCfg("LivingRoom", ["esp"], 240, [{"host": "h", "entity": "occupancy"}], [], night,
                      restore_hold)


class T(unittest.TestCase):
    def test_static_only_at_night_goes_vacant_after_10_min(self):
        tr = dp.RoomTracker(cfg())
        t0 = local_ts(23, 30)
        self.assertEqual(tr.evaluate(t0, True, True, None, False)["state"], 1)
        r = tr.evaluate(t0 + 9 * 60, True, False, None, False)
        self.assertEqual(r["state"], 1)
        r = tr.evaluate(t0 + 11 * 60, True, False, None, False)
        self.assertEqual((r["state"], r["src"], r["stuck"], r["night"]), (0, "stuck", True, True))

    def test_motion_restores_then_trips_again(self):
        tr = dp.RoomTracker(cfg())
        t0 = local_ts(0, 30)
        tr.evaluate(t0, True, False, None, False)
        self.assertEqual(tr.evaluate(t0 + 11 * 60, True, False, None, False)["state"], 0)
        # v1.6.7: one transient edge no longer restores a night trip ...
        self.assertEqual(tr.evaluate(t0 + 60 * 60, True, True, None, False)["state"], 0)
        # ... 60 s of continuous evidence does
        self.assertEqual(tr.evaluate(t0 + 61 * 60, True, True, None, False)["state"], 1)
        self.assertEqual(tr.evaluate(t0 + 71 * 60, True, False, None, False)["state"], 0)

    def test_continuous_tracking_keeps_room_occupied(self):
        tr = dp.RoomTracker(cfg())
        t0 = local_ts(23, 10)
        for i in range(0, 40 * 60, 60):
            r = tr.evaluate(t0 + i, True, True, None, False)
        self.assertEqual(r["state"], 1)

    def test_daytime_uses_long_limit(self):
        tr = dp.RoomTracker(cfg())
        t0 = local_ts(12, 0)
        tr.evaluate(t0, True, False, None, False)
        self.assertEqual(tr.evaluate(t0 + 60 * 60, True, False, None, False)["state"], 1)

    def test_load_rooms_night_and_track(self):
        doc = {"rooms": {"LivingRoom": {"sources": ["esp"], "night": {"from": "23:00", "to": "07:00", "stuckOnMin": 10},
                                        "esp": [{"host": "h", "entity": "occupancy", "pir": "motion", "track": "tracking_presence"}]}}}
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(doc, f)
        rooms = dp.load_rooms(f.name, log=lambda *_: None)
        os.unlink(f.name)
        self.assertEqual(rooms["LivingRoom"].night, (1380, 420, 10.0))
        w = dp.EsphomeWatcher({"LivingRoom": rooms["LivingRoom"].esp}, log=lambda *_: None)
        w.state[("h", "occupancy")] = True
        w.state[("h", "motion")] = False
        w.state[("h", "tracking_presence")] = True
        self.assertEqual(w.readings()["LivingRoom"], (True, True))


class V167RestoreHold(unittest.TestCase):
    """v1.6.7: after a night trip only sustained motion restores the room."""

    def _tripped(self, restore_hold=dp.RESTORE_HOLD_SEC, night=(23 * 60, 7 * 60, 10)):
        tr = dp.RoomTracker(cfg(night=night, restore_hold=restore_hold))
        t0 = local_ts(0, 30)
        tr.evaluate(t0, True, False, None, False)
        self.assertEqual(tr.evaluate(t0 + 11 * 60, True, False, None, False)["state"], 0)
        self.assertTrue(tr.tripped_night)
        return tr, t0

    def test_sustained_evidence_restores_after_night_trip(self):
        tr, t0 = self._tripped()
        restores = [tr.evaluate(t0 + 60 * 60 + s, True, True, None, False)["state"] for s in (0, 30, 59)]
        self.assertEqual(restores, [0, 0, 0], "under the hold the room stays vacant")
        self.assertEqual(tr.evaluate(t0 + 61 * 60, True, True, None, False)["state"], 1)
        self.assertFalse(tr.tripped)
        self.assertIsNone(tr.restore_since)

    def test_lone_transient_edge_does_not_restore(self):
        tr, t0 = self._tripped()
        tr.evaluate(t0 + 60 * 60, True, True, None, False)       # one tracking/PIR edge in an empty room
        self.assertEqual(tr.evaluate(t0 + 60 * 60 + 30, True, False, None, False)["state"], 0)
        self.assertIsNone(tr.restore_since, "a gap resets the hold")
        tr.evaluate(t0 + 61 * 60, True, True, None, False)       # next edge starts the hold again
        self.assertEqual(tr.evaluate(t0 + 61 * 60 + 30, True, True, None, False)["state"], 0)
        self.assertEqual(tr.evaluate(t0 + 62 * 60, True, True, None, False)["state"], 1)

    def test_restore_hold_zero_restores_instantly(self):
        tr, t0 = self._tripped(restore_hold=0)
        self.assertEqual(tr.evaluate(t0 + 60 * 60, True, True, None, False)["state"], 1)

    def test_daytime_trip_still_restores_on_one_edge(self):
        # the hold applies only to the night rule; a daytime stuck trip keeps the instant restore
        tr = dp.RoomTracker(cfg(night=None))
        t0 = local_ts(12, 0)
        tr.evaluate(t0, True, False, None, False)
        self.assertEqual(tr.evaluate(t0 + 241 * 60, True, False, None, False)["state"], 0)
        self.assertFalse(tr.tripped_night)
        self.assertEqual(tr.evaluate(t0 + 250 * 60, True, True, None, False)["state"], 1)

    def test_load_rooms_restore_hold_and_fallback(self):
        rooms_doc = {
            "LivingRoom": {"sources": ["esp"], "esp": [{"host": "h", "entity": "occupancy"}]},
            "Bedroom": {"sources": ["esp"], "esp": [{"host": "b", "entity": "occupancy"}], "restoreHoldSec": 0},
            "Hall": {"sources": ["esp"], "esp": [{"host": "c", "entity": "occupancy"}], "restoreHoldSec": "garbage"},
            "Study": {"sources": ["esp"], "esp": [{"host": "d", "entity": "occupancy"}], "restoreHoldSec": -5},
            "Attic": {"sources": ["esp"], "esp": [{"host": "e", "entity": "occupancy"}], "restoreHoldSec": True},
        }
        logs = []
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write(json.dumps({"rooms": rooms_doc}))
        rooms = dp.load_rooms(f.name, log=logs.append)
        os.unlink(f.name)
        self.assertEqual(rooms["LivingRoom"].restore_hold, dp.RESTORE_HOLD_SEC)
        self.assertEqual(rooms["Bedroom"].restore_hold, 0.0)
        for bad in ("Hall", "Study", "Attic"):
            self.assertEqual(rooms[bad].restore_hold, dp.RESTORE_HOLD_SEC, bad)
            self.assertTrue(any(f"{bad}.restoreHoldSec invalid" in m for m in logs), bad)

    def test_load_rooms_night_trip_needs_hold(self):
        # end to end through load_rooms: the parsed hold is what RoomTracker enforces
        doc = {"rooms": {"LivingRoom": {"sources": ["esp"], "restoreHoldSec": 30,
                                        "night": {"from": "23:00", "to": "07:00", "stuckOnMin": 10},
                                        "esp": [{"host": "h", "entity": "occupancy"}]}}}
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write(json.dumps(doc))
        rooms = dp.load_rooms(f.name, log=lambda *_: None)
        os.unlink(f.name)
        tr = dp.RoomTracker(rooms["LivingRoom"])
        t0 = local_ts(23, 30)
        tr.evaluate(t0, True, False, None, False)
        self.assertEqual(tr.evaluate(t0 + 11 * 60, True, False, None, False)["state"], 0)
        self.assertEqual(tr.evaluate(t0 + 12 * 60, True, True, None, False)["state"], 0)
        self.assertEqual(tr.evaluate(t0 + 12 * 60 + 30, True, True, None, False)["state"], 1)


class NightStaticResetPoller(unittest.TestCase):
    """v1.6.7: Poller asks EsphomeWatcher to re-write static ranges when the night rule trips."""

    def harness(self, hh=23, mm=30):
        h = base.Harness({"LivingRoom": cfg()})
        h.clock.t = local_ts(hh, mm)
        return h

    def test_night_trip_requests_static_reset(self):
        h = self.harness()
        h.esp.set("LivingRoom", True, False)
        h.tick()
        self.assertEqual(h.srv.occ()[-1], f"OCC LivingRoom 1 esp {base.TOK}")
        h.advance(11 * 60)
        h.tick()
        self.assertEqual(h.esp.resets, ["LivingRoom"])
        self.assertEqual(h.srv.occ()[-1], f"OCC LivingRoom 0 stuck {base.TOK}")
        self.assertEqual(h.notes, [], "a night trip is expected, no alert")
        self.assertTrue(any("pressing static apply on esp-LivingRoom" in m for m in h.logs), h.logs)

    def test_daytime_trip_does_not_request_static_reset(self):
        h = self.harness(12, 0)   # same room, outside the night window: 240 min stuckOnMin
        h.esp.set("LivingRoom", True, False)
        h.tick()
        h.advance(241 * 60)
        h.tick()
        self.assertEqual(h.esp.resets, [], "the static reset is a night-only repair")
        self.assertEqual(h.srv.occ()[-1], f"OCC LivingRoom 0 stuck {base.TOK}")
        self.assertEqual(h.notes, ["DLS presence: sensor stuck on"], "a daytime trip still alerts")


class FakeCli:
    """The two aioesphomeapi calls the static push makes."""

    def __init__(self):
        self.numbers, self.buttons = [], []

    def number_command(self, key, value):
        if key == 999:
            raise RuntimeError("number entity refused")
        self.numbers.append((key, float(value)))

    def button_command(self, key):
        self.buttons.append(key)


class V167StaticPush(unittest.TestCase):
    """Array shape: a device with applyStatic is in room_static; numbers map writes EPP ranges."""

    def watcher(self):
        self.logs = []
        return dp.EsphomeWatcher({"LivingRoom": [
            {"host": "h", "entity": "occupancy", "applyStatic": True,
             "numbers": {"static_max_distance": 4.0, "static_trigger_distance": 4.0}}]},
            log=self.logs.append)

    def test_static_device_is_registered_for_reset(self):
        w = self.watcher()
        self.assertEqual(w.room_static, {"LivingRoom": ["h"]})
        self.assertEqual(w.request_static_reset("LivingRoom"), ["h"])
        self.assertTrue(w._take_static_reset("h"), "the queued reset is handed out once")
        self.assertFalse(w._take_static_reset("h"))
        self.assertEqual(w.request_static_reset("Kitchen"), [], "no applyStatic device, nothing to press")

    def test_write_numbers_sets_every_range(self):
        w = self.watcher()
        cli = FakeCli()
        written = w._write_numbers("h", cli, {"static_max_distance": (11, 4.0),
                                              "static_trigger_distance": (12, "4.0")})
        self.assertEqual(written, ["static_max_distance=4.0", "static_trigger_distance=4.0"])
        self.assertEqual(cli.numbers, [(11, 4.0), (12, 4.0)])
        self.assertTrue(any("numbers applied" in m for m in self.logs), self.logs)

    def test_write_numbers_skips_a_bad_value(self):
        w = self.watcher()
        cli = FakeCli()
        written = w._write_numbers("h", cli, {"static_max_distance": (11, 4.0), "broken": (999, 1.0)})
        self.assertEqual(written, ["static_max_distance=4.0"])
        self.assertEqual(cli.numbers, [(11, 4.0)])
        self.assertTrue(any("number broken=1.0 failed: RuntimeError" in m for m in self.logs), self.logs)

    def test_press_static_presses_both_apply_buttons(self):
        w = self.watcher()
        cli = FakeCli()
        btns = {"apply_static_range_settings": 1, "apply_static_sensitivity_settings": 2, "restart": 3}

        async def no_sleep(*a, **k):
            return None

        with mock.patch("asyncio.sleep", no_sleep):
            pressed = asyncio.run(w._press_static("h", cli, btns))
        self.assertEqual(pressed, ["apply_static_range_settings", "apply_static_sensitivity_settings"])
        self.assertEqual(cli.buttons, [1, 2], "only the static apply buttons, not restart")
        self.assertTrue(any("pressed static apply buttons after connect" in m for m in self.logs), self.logs)

    def test_press_static_reports_the_reason(self):
        w = self.watcher()
        cli = FakeCli()

        async def no_sleep(*a, **k):
            return None

        with mock.patch("asyncio.sleep", no_sleep):
            asyncio.run(w._press_static("h", cli, {"apply_static_range_settings": 1}, 0,
                                        "to clear a latched static target"))
        self.assertTrue(any("to clear a latched static target" in m for m in self.logs), self.logs)


if __name__ == "__main__":
    unittest.main()
