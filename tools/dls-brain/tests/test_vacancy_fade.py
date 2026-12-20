"""2026-12-20 owner decision: no off delay. When a sensor room goes vacant its lights start a 60 s fade off at once,
in every room (standard room logic, no per-room delay). Arrival lighting keeps its own 20 min hold."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from dls.brain import Brain, LightReportEvent, PhoneEvent, SceneEvent, SensorEvent, SnapEvent
from dls.curve import HOME_TZ
from dls.state import LightReport
from tests.conftest import sensor_baseline

ROOMS = [
    # room, sensor, light ids, a local time when the room lights on walk-in
    ("living_room", "bar_epp", (331, 333, 335), datetime(2026, 12, 2, 18, 0, tzinfo=HOME_TZ)),
    ("living_room", "bar_epp", (331, 333, 335), datetime(2026, 12, 2, 23, 50, tzinfo=HOME_TZ)),
    ("laundry", "laundry_ep1", (568,), datetime(2026, 12, 2, 14, 0, tzinfo=HOME_TZ)),
    ("upstairs", "bedroom_epp", (337,), datetime(2026, 12, 2, 21, 0, tzinfo=HOME_TZ)),
]


def _rep(lid: int, lvl: int, now: datetime) -> LightReport:
    return LightReport(lid, lvl, None, None, None, False, now)


def _walk_in(house_config, room: str, sensor: str, lights: tuple[int, ...], t0: datetime) -> Brain:
    b = Brain(house_config)
    b.step(t0, [
        SnapEvent([_rep(lid, 0, t0) for lid in house_config.watched_light_ids]),
        PhoneEvent("p", True),
        *sensor_baseline(sensor),
        SensorEvent(sensor, lux=0.5),
    ])
    t1 = t0 + timedelta(seconds=1)
    cmds = [c for c in b.step(t1, [SensorEvent(sensor, occupancy=True, pir=True)]) if c.light_id in lights]
    assert {c.light_id for c in cmds} == set(lights), cmds
    assert all(c.value > 0 for c in cmds)
    b.step(t1, [LightReportEvent(_rep(c.light_id, c.value, t1)) for c in cmds])
    assert b.state.rooms[room].occupancy == "people"
    return b


@pytest.mark.parametrize("room,sensor,lights,t0", ROOMS, ids=["living_day", "living_night", "laundry", "bedroom"])
def test_vacancy_starts_a_60s_fade_the_moment_the_room_clears(house_config, room, sensor, lights, t0) -> None:
    b = _walk_in(house_config, room, sensor, lights, t0)
    t_clr = t0 + timedelta(minutes=5)
    cmds = [c for c in b.step(t_clr, [SensorEvent(sensor, occupancy=False, pir=False)]) if c.light_id in lights]
    assert b.state.rooms[room].occupancy == "vacant"
    assert {c.light_id for c in cmds} == set(lights), cmds
    assert all(c.transition == "vacancy" and c.value == 0 and c.fade_ms == 60000 for c in cmds), cmds


def test_no_profile_sets_an_off_delay(house_config) -> None:
    for name, profile in house_config.profiles.items():
        assert profile.off_delay == timedelta(0), name
        assert profile.off_delay_held is None, name
        assert profile.off_delay_night is None, name


def test_scene_held_room_still_fades_at_once(house_config) -> None:
    """A Downstairs scene used to stretch the living-room delay to 60 min; now it does not."""
    t0 = datetime(2026, 12, 2, 18, 0, tzinfo=HOME_TZ)
    b = _walk_in(house_config, "living_room", "bar_epp", (331, 333, 335), t0)
    b.step(t0 + timedelta(seconds=5), [SceneEvent("Downstairs", "Dinner")])
    t_clr = t0 + timedelta(minutes=2)
    cmds = [c for c in b.step(t_clr, [SensorEvent("bar_epp", occupancy=False, pir=False)]) if c.light_id in (331, 333, 335)]
    assert b.state.rooms["living_room"].occupancy == "vacant"
    assert cmds and all(c.transition == "vacancy" and c.value == 0 and c.fade_ms == 60000 for c in cmds), cmds


def test_return_during_the_fade_brings_the_lights_back(house_config) -> None:
    t0 = datetime(2026, 12, 2, 18, 0, tzinfo=HOME_TZ)
    lights = (331, 333, 335)
    b = _walk_in(house_config, "living_room", "bar_epp", lights, t0)
    t_clr = t0 + timedelta(minutes=5)
    off = [c for c in b.step(t_clr, [SensorEvent("bar_epp", occupancy=False, pir=False)]) if c.light_id in lights]
    # the dimmers confirm the fade's target (0) when the 60 s ramp starts, as Lutron does
    b.step(t_clr, [LightReportEvent(_rep(c.light_id, 0, t_clr)) for c in off])
    t_back = t_clr + timedelta(seconds=20)  # back in while the lights are still fading
    cmds = [c for c in b.step(t_back, [SensorEvent("bar_epp", occupancy=True, pir=True)]) if c.light_id in lights]
    assert b.state.rooms["living_room"].occupancy == "people"
    assert {c.light_id for c in cmds} == set(lights), cmds
    assert all(c.value == 45 and c.transition in ("grace_restore", "return", "walk_in") for c in cmds), cmds


def test_arrival_lighting_keeps_its_20_min_hold(house_config) -> None:
    t0 = datetime(2026, 12, 2, 19, 0, tzinfo=HOME_TZ)
    lights = (331, 333, 335)
    b = Brain(house_config)
    b.state.house.home = False
    b.step(t0, [
        SnapEvent([_rep(lid, 0, t0) for lid in house_config.watched_light_ids]),
        PhoneEvent("p", False),
        *sensor_baseline("bar_epp"),
    ])
    t_home = t0 + timedelta(minutes=30)
    cmds = [c for c in b.step(t_home, [PhoneEvent("p", True)]) if c.light_id in lights]
    assert cmds and all(c.transition == "arrival" and c.value > 0 for c in cmds), cmds
    b.step(t_home, [LightReportEvent(_rep(c.light_id, c.value, t_home)) for c in cmds])
    off = [c for c in b.step(t_home + timedelta(minutes=19)) if c.light_id in lights and c.value == 0]
    assert off == [] and b.state.rooms["living_room"].occupancy == "people"
    off = [c for c in b.step(t_home + timedelta(minutes=20)) if c.light_id in lights]
    assert off and all(c.value == 0 and c.transition == "vacancy" for c in off), off
