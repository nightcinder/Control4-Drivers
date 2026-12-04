"""v2.0.1 tests: at night a stationary tracked target (radar ghost) is not motion evidence.

Night 2026-12-02/03: the Bar EPP tracked one target at x~1.5 m, y~2.4 m from 23:07:41 to 07:27:21
with |speed| <= 0.2 and +-0.1 m jitter. tracking_presence stayed True, the night rule kept resetting its stuck
timer, and the Living Room never tripped. These tests replay that pattern.
"""
import asyncio
import os
import random
import sys
import time
import types
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dls_presence as dp  # noqa: E402


def local_ts(h, m):
    lt = time.localtime()
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, h, m, 0, 0, 0, -1))


BAR = {"host": "bar", "entity": "occupancy", "pir": "motion", "track": "tracking_presence", "nightPir": False}
NIGHT = (23 * 60, 7 * 60, 10)
POSITIONS = ("target_1_x", "target_1_y")


class BarReplay:
    """Replay ESPHome discovery and state updates without a device or controller."""

    def __init__(self, rooms=None):
        self.logs = []
        self.watcher = dp.EsphomeWatcher(rooms or {"LivingRoom": [BAR]}, log=self.logs.append)
        cfg = dp.RoomCfg("LivingRoom", ["esp"], 240, [BAR], [], NIGHT)
        self.poller = dp.Poller({"LivingRoom": cfg}, token="", transport=None, notify=None,
                                esp=self.watcher, log=self.logs.append)
        self.now = local_ts(23, 30)
        self.night = {"LivingRoom"}

    def session(self, positions, script, after_disconnect=None):
        errors = []
        binary = types.new_class("BinarySensorInfo")
        numeric = types.new_class("SensorInfo")
        entities = [binary() for _ in range(4)] + [numeric() for _ in positions]
        names = ("occupancy", "motion", "tracking_presence", "target_1_active", *positions)
        keys = dict(zip(names, range(1, len(names) + 1)))
        for entity, oid in zip(entities, names):
            entity.key, entity.object_id = keys[oid], oid
            entity.unit_of_measurement = "mm" if oid in positions else ""
        class Client:
            is_connected = False

            def __init__(self, *args, **kwargs):
                pass

            async def connect(self, login):
                pass

            async def list_entities_services(self):
                return entities, []

            def subscribe_states(self, callback):
                def emit(**values):
                    for oid, value in values.items():
                        callback(types.SimpleNamespace(key=keys[oid], state=value, missing_state=value is None))

                try:
                    script(emit)
                except (Exception, pytest.fail.Exception) as exc:
                    errors.append(exc)

            async def disconnect(self):
                if after_disconnect is not None:
                    try:
                        after_disconnect()
                    except Exception as exc:
                        errors.append(exc)

        async def run():
            task = asyncio.create_task(self.watcher._device_loop("bar", self.watcher.devs["bar"]))
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            # The client loop retries after any caught exception, including an assertion
            # in the replay. Return the script's exception to pytest instead.
            if errors:
                raise errors[0]

        with patch.dict(sys.modules, {"aioesphomeapi": types.SimpleNamespace(APIClient=Client)}), \
             patch.object(dp, "set_health"), patch.object(dp.time, "time", lambda: self.now):
            asyncio.run(run())

    def read(self):
        return self.watcher.readings(self.night, self.now)["LivingRoom"]

    def evaluate(self):
        return self.poller._evaluate(self.now)["LivingRoom"]


@pytest.mark.parametrize("sample", [
    {"target_1_x": 0, "target_1_y": 0},
    {"target_1_x": 1500},
    {"target_1_x": 1500, "target_1_y": None},
    {},
], ids=["parked", "one-axis-update", "missing-state", "no-updates"])
def test_missing_position_does_not_keep_night_room_occupied(sample):
    bar = BarReplay()

    def script(emit):
        emit(occupancy=True, tracking_presence=True, motion=False, **sample)
        assert bar.evaluate() == (1, "esp")
        for _ in range(10):
            bar.now += 60
            emit(**sample)
            result = bar.evaluate()
        assert result == (0, "stuck")
        assert bar.read() == (True, False)
        assert sum("no usable target position" in log for log in bar.logs) == 1

    bar.session(POSITIONS, script)


def test_stationary_target_stays_tripped_at_0701():
    bar = BarReplay()
    bar.now = local_ts(6, 45)

    def script(emit):
        emit(occupancy=True, motion=True, tracking_presence=True)
        for elapsed in range(16 * 60 + 1):
            emit(target_1_x=1500, target_1_y=2400)
            result = bar.evaluate()
            if elapsed == 10 * 60:
                assert result == (0, "stuck")
            bar.now += 1
        assert bar.watcher.readings(now=bar.now)["LivingRoom"] == (True, True)
        assert result == (0, "stuck")
        assert_restored_by_movement(bar, emit)

    bar.session(POSITIONS, script)


def test_static_reset_clear_then_high_still_requires_movement_hold():
    bar = BarReplay({"LivingRoom": [dict(BAR, applyStatic=True)]})

    def script(emit):
        emit(occupancy=True, tracking_presence=True, target_1_x=1500, target_1_y=2400)
        assert bar.evaluate() == (1, "esp")
        bar.now += 600
        emit(target_1_x=1500, target_1_y=2400)
        assert bar.evaluate() == (0, "stuck")
        assert bar.watcher._take_static_reset("bar")
        bar.now += 1
        emit(occupancy=False, tracking_presence=False, target_1_active=False, target_1_x=0, target_1_y=0)
        assert bar.evaluate()[0] == 0
        bar.now += 1
        emit(occupancy=True, tracking_presence=True, target_1_active=True, target_1_x=1500, target_1_y=2400)
        assert bar.evaluate()[0] == 0

        assert_restored_by_movement(bar, emit)

    bar.session(POSITIONS, script)


def assert_restored_by_movement(bar, emit):
    # A real target paces. Start the 60 s hold at the first qualified sample.
    first_motion = None
    for i in range(90):
        bar.now += 1
        emit(target_1_x=500 + i % 8 * 650, target_1_y=1500)
        if bar.read()[1] and first_motion is None:
            first_motion = bar.now
        result = bar.evaluate()
        if first_motion is not None and bar.now - first_motion == 60:
            assert result == (1, "esp")
            return
        assert result == (0, "stuck")
    pytest.fail("qualified movement did not restore occupancy")


def emit_ghost(emit, rng):
    jx, jy = rng.uniform(-100, 100), rng.uniform(-100, 100)
    if rng.random() < 0.02:
        jx, jy = 330, -500
    emit(target_1_x=1500 + jx, target_1_y=2400 + jy)


def emit_walking(bar, emit, slot=1):
    for i in range(12):
        bar.now += 1
        emit(**{f"target_{slot}_x": 500 + i * 250, f"target_{slot}_y": 2000})


def test_jittery_bar_ghost_trips_and_stays_vacant():
    bar, rng = BarReplay(), random.Random(4)

    def script(emit):
        emit(occupancy=True, motion=True, tracking_presence=True)
        for elapsed in range(3600):
            emit_ghost(emit, rng)
            assert bar.read() == (True, False)
            assert bar.evaluate() == ((1, "esp") if elapsed < 600 else (0, "stuck"))
            bar.now += 1
        assert bar.watcher.readings(now=bar.now)["LivingRoom"] == (True, True)

    bar.session(POSITIONS, script)


@pytest.mark.parametrize("positions", [
    (),
    ("target_1_x",),
    ("target_1_x", "target_2_y"),
])
def test_discovery_requires_both_axes_for_the_same_target(positions):
    bar = BarReplay()

    def script(emit):
        emit(occupancy=True, tracking_presence=True, **dict.fromkeys(positions, 1000))
        assert bar.read() == (True, False)
        assert bar.evaluate() == (1, "esp")
        bar.now += 600
        assert bar.evaluate() == (0, "stuck")
        assert any("no matching target_N_x/y sensor pair" in log for log in bar.logs)

    bar.session(positions, script)


def test_axis_updates_cannot_reuse_the_last_other_axis():
    bar = BarReplay()

    def script(emit):
        emit(occupancy=True, tracking_presence=True)
        for _ in range(5):
            bar.now += 1
            emit(target_1_x=500, target_1_y=2000)
        for i in range(8):
            bar.now += 1
            emit(target_1_x=1000 + i * 500)
            assert bar.read() == (True, False)
        emit_walking(bar, emit)
        assert bar.read() == (True, True)
        bar.now += dp.TRACK_MOVE_SEC + 1
        assert bar.read() == (True, False)

    bar.session(POSITIONS, script)


@pytest.mark.parametrize("deactivate", [
    {"target_1_active": False},
    {"target_1_x": 0, "target_1_y": 0},
    {"target_1_x": None},
])
def test_losing_one_target_retires_its_motion_while_another_remains(deactivate):
    bar = BarReplay()

    def script(emit):
        emit(occupancy=True, tracking_presence=True, target_1_active=True)
        emit_walking(bar, emit)
        emit(target_2_x=2000, target_2_y=2000)
        assert bar.read() == (True, True)
        emit(**deactivate)
        assert bar.read() == (True, False)
        emit(target_1_active=True, target_1_x=4000, target_1_y=4000)
        assert bar.read() == (True, False)

    bar.session((*POSITIONS, "target_2_x", "target_2_y"), script)


def test_reconnect_needs_fresh_movement():
    bar = BarReplay()

    def first_connection(emit):
        emit(occupancy=True, tracking_presence=True)
        emit_walking(bar, emit)
        assert bar.read() == (True, True)

    def disconnected():
        assert bar.read() == (None, None)

    def second_connection(emit):
        emit(occupancy=True, tracking_presence=True)
        assert bar.read() == (True, False)
        emit(target_1_x=4500, target_1_y=3200)
        assert bar.read() == (True, False)
        emit_walking(bar, emit)
        assert bar.read() == (True, True)

    bar.session(POSITIONS, first_connection, disconnected)
    bar.session(POSITIONS, second_connection)


@pytest.mark.parametrize("reverse", [False, True])
def test_rooms_sharing_a_host_keep_independent_movement_thresholds(reverse):
    rooms = [("LivingRoom", [BAR]), ("OptOut", [dict(BAR, trackMoveMm=0)]),
             ("HighThreshold", [dict(BAR, trackMoveMm=10000)])]
    bar = BarReplay(dict(reversed(rooms) if reverse else rooms))

    def script(emit):
        emit(occupancy=True, tracking_presence=True)
        night = set(dict(rooms))
        assert bar.watcher.readings(night, bar.now) == {
            "LivingRoom": (True, False), "OptOut": (True, True), "HighThreshold": (True, False),
        }
        emit_walking(bar, emit)
        assert bar.watcher.readings(night, bar.now) == {
            "LivingRoom": (True, True), "OptOut": (True, True), "HighThreshold": (True, False),
        }

    bar.session(POSITIONS, script)
