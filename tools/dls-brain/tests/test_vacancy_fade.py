"""2026-12-20 owner decision: no off delay. When a sensor room goes vacant its lights start a 60 s fade off at once,
in every room (standard room logic, no per-room delay). Arrival lighting keeps its own 20 min hold."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from dls.brain import (
    AutomationEvent,
    Brain,
    LightReportEvent,
    LinkDownEvent,
    PhoneEvent,
    SceneEvent,
    SensorEvent,
    SensorLinkEvent,
    SensorLostEvent,
    SnapEvent,
)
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
    assert all(c.value == 46 and c.transition == "walk_in" and c.fade_ms == 3000 for c in cmds), cmds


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


def test_room_returning_from_fallback_while_link_down_fades_once_at_reconnect(house_config) -> None:
    """When a room returns from sensor fallback while the link is down, its owed vacancy fade runs once."""
    living = (331, 333, 335)
    t0 = datetime(2026, 12, 2, 23, 45, tzinfo=HOME_TZ)
    b = _walk_in(house_config, "living_room", "bar_epp", living, t0)
    levels = {lid: b.state.last_level_cmds[lid].target for lid in living}
    assert all(levels[lid] > 0 for lid in living), levels

    t1 = t0 + timedelta(minutes=1)
    b.step(t1, [LinkDownEvent(), SensorLostEvent("bar_epp")])
    t2 = t1 + timedelta(minutes=4)
    b.step(t2, [])
    assert b.occupancy.room_mode(house_config.rooms["living_room"]) == "fallback"

    t3 = t2 + timedelta(seconds=1)
    b.step(t3, [
        SensorLinkEvent("bar_epp", True, frozenset({"pir", "occupancy"})),
        SensorEvent("bar_epp", occupancy=False, pir=False),
    ])
    assert b.state.rooms["living_room"].occupancy == "vacant"
    assert set(living).issubset(b._unlit_at_start)

    t4 = t3 + timedelta(seconds=1)
    cmds = [c for c in b.step(t4, [
        AutomationEvent(True),
        SnapEvent([_rep(lid, levels.get(lid, 0), t4) for lid in house_config.watched_light_ids]),
    ]) if c.light_id in living]
    assert sorted(c.light_id for c in cmds) == sorted(living), cmds
    assert all(c.value == 0 and c.transition == "vacancy" for c in cmds), cmds

    b.step(t4, [LightReportEvent(_rep(lid, 0, t4)) for lid in living])
    later = [c for c in b.step(t4 + timedelta(minutes=5)) if c.light_id in living]
    assert later == [], later


def _vacant_with_offline_tv(house_config):
    tv = 331
    living = (331, 333, 335)
    t0 = datetime(2026, 12, 2, 18, 0, tzinfo=HOME_TZ)
    b = _walk_in(house_config, "living_room", "bar_epp", living, t0)
    tv_level = b.state.last_level_cmds[tv].target
    assert tv_level > 0
    t1 = t0 + timedelta(seconds=5)
    b.step(t1, [LightReportEvent(LightReport(tv, None, None, None, None, False, t1))])
    t2 = t1 + timedelta(seconds=1)
    off = [c for c in b.step(t2, [SensorEvent("bar_epp", occupancy=False, pir=False)]) if c.light_id in living]
    b.step(t2, [LightReportEvent(_rep(c.light_id, 0, t2)) for c in off if c.light_id != tv])
    t3 = t2 + timedelta(minutes=10)
    b.step(t3, [])
    assert b.state.rooms["living_room"].occupancy == "vacant"
    return b, tv, tv_level, t3


def test_offline_tv_returning_while_automation_off_fades_once_after_reconnect(house_config) -> None:
    b, tv, tv_level, t0 = _vacant_with_offline_tv(house_config)
    t1 = t0 + timedelta(seconds=1)
    b.step(t1, [AutomationEvent(False)])
    t2 = t1 + timedelta(seconds=1)
    b.step(t2, [LightReportEvent(_rep(tv, tv_level, t2))])
    assert tv in b._unlit_at_start

    t3 = t2 + timedelta(seconds=1)
    cmds = [c for c in b.step(t3, [
        AutomationEvent(True),
        SnapEvent([_rep(lid, tv_level if lid == tv else 0, t3) for lid in house_config.watched_light_ids]),
    ]) if c.light_id == tv]
    assert [(c.value, c.transition) for c in cmds] == [(0, "vacancy")], cmds

    b.step(t3, [LightReportEvent(_rep(tv, 0, t3))])
    later = [c for c in b.step(t3 + timedelta(minutes=5)) if c.light_id == tv]
    assert later == [], later


def test_offline_tv_returning_while_automation_on_fades_once(house_config) -> None:
    b, tv, tv_level, t0 = _vacant_with_offline_tv(house_config)
    t1 = t0 + timedelta(seconds=1)
    cmds = [c for c in b.step(t1, [LightReportEvent(_rep(tv, tv_level, t1))]) if c.light_id == tv]
    assert [(c.value, c.transition) for c in cmds] == [(0, "vacancy")], cmds

    b.step(t1, [LightReportEvent(_rep(tv, 0, t1))])
    later = [c for c in b.step(t1 + timedelta(minutes=5)) if c.light_id == tv]
    assert later == [], later


def test_assumed_room_returning_light_while_automation_off_keeps_holds(house_config) -> None:
    """Assumed-room lights must never enter `_unlit_at_start`, which would wipe holds via `resume_room`."""
    lounge_lamp, lr_lamp = 478, 480
    t0 = datetime(2026, 12, 2, 12, 0, tzinfo=HOME_TZ)
    b = Brain(house_config)
    b.step(t0, [
        SnapEvent([_rep(lid, 0, t0) for lid in house_config.watched_light_ids]),
        PhoneEvent("p", True),
    ])
    t1 = t0 + timedelta(seconds=1)
    b.step(t1, [LightReportEvent(_rep(lounge_lamp, 60, t1))])
    assert lounge_lamp in b.state.overrides

    t2 = t1 + timedelta(seconds=1)
    b.step(t2, [LightReportEvent(LightReport(lr_lamp, None, None, None, None, False, t2))])
    t3 = t2 + timedelta(seconds=1)
    b.step(t3, [AutomationEvent(False)])
    t4 = t3 + timedelta(seconds=1)
    b.step(t4, [LightReportEvent(_rep(lr_lamp, 40, t4))])
    b.step(t4 + timedelta(seconds=1), [])

    assert lounge_lamp in b.state.overrides
    assert lr_lamp not in b._unlit_at_start
    assert lr_lamp not in b._owed_vacancy_fades


def test_fallback_room_owed_vacancy_fade_runs_once_at_reconnect(house_config) -> None:
    """A vacancy fade dropped when entering fallback with the link down runs once after reconnect."""
    living = (331, 333, 335)
    t0 = datetime(2026, 12, 2, 23, 45, tzinfo=HOME_TZ)
    b = _walk_in(house_config, "living_room", "bar_epp", living, t0)
    levels = {lid: b.state.last_level_cmds[lid].target for lid in living}
    assert all(levels[lid] > 0 for lid in living), levels

    t1 = t0 + timedelta(minutes=1)
    b.step(t1, [LinkDownEvent(), SensorLostEvent("bar_epp")])
    t2 = t1 + timedelta(minutes=4)
    b.step(t2, [])
    assert b.occupancy.room_mode(house_config.rooms["living_room"]) == "fallback"
    assert b.state.rooms["living_room"].occupancy == "vacant"
    assert set(living).issubset(b._owed_vacancy_fades)
    assert not (set(living) & b._unlit_at_start)

    t3 = t2 + timedelta(seconds=1)
    cmds = [c for c in b.step(t3, [
        AutomationEvent(True),
        SnapEvent([_rep(lid, levels.get(lid, 0), t3) for lid in house_config.watched_light_ids]),
    ]) if c.light_id in living]
    assert sorted(c.light_id for c in cmds) == sorted(living), cmds
    assert all(c.value == 0 and c.transition == "vacancy" for c in cmds), cmds
    assert not (set(living) & b._owed_vacancy_fades)

    b.step(t3, [LightReportEvent(_rep(lid, 0, t3)) for lid in living])
    later = [c for c in b.step(t3 + timedelta(minutes=20)) if c.light_id in living]
    assert later == [], later


def _fallback_with_owed_fade(house_config):
    """Put living_room into fallback while the link is down so its vacancy fade is owed."""
    living = (331, 333, 335)
    t0 = datetime(2026, 12, 2, 23, 45, tzinfo=HOME_TZ)
    b = _walk_in(house_config, "living_room", "bar_epp", living, t0)
    levels = {lid: b.state.last_level_cmds[lid].target for lid in living}
    t1 = t0 + timedelta(minutes=1)
    b.step(t1, [LinkDownEvent(), SensorLostEvent("bar_epp")])
    t2 = t1 + timedelta(minutes=4)
    b.step(t2, [])
    assert b.occupancy.room_mode(house_config.rooms["living_room"]) == "fallback"
    assert b.state.rooms["living_room"].occupancy == "vacant"
    assert set(living).issubset(b._owed_vacancy_fades)
    return b, living, levels, t2


def test_owed_fallback_fade_survives_sensor_return_with_reconnect_snapshot(house_config) -> None:
    """If a sensor returns in the same step as the reconnect snapshot, the owed fallback fade still runs once."""
    b, living, levels, t2 = _fallback_with_owed_fade(house_config)
    t3 = t2 + timedelta(seconds=1)
    cmds = [c for c in b.step(t3, [
        AutomationEvent(True),
        SnapEvent([_rep(lid, levels.get(lid, 0), t3) for lid in house_config.watched_light_ids]),
        SensorLinkEvent("bar_epp", True, frozenset({"pir", "occupancy"})),
        SensorEvent("bar_epp", occupancy=False, pir=False),
    ]) if c.light_id in living]
    assert sorted(c.light_id for c in cmds) == sorted(living), cmds
    assert all(c.value == 0 and c.transition == "vacancy" for c in cmds), cmds
    assert not (set(living) & b._owed_vacancy_fades)
    assert not (set(living) & b._unlit_at_start)

    b.step(t3, [LightReportEvent(_rep(lid, 0, t3)) for lid in living])
    later = [c for c in b.step(t3 + timedelta(minutes=20)) if c.light_id in living]
    assert later == [], later


def test_owed_fallback_fade_discarded_when_sensor_returns_occupied(house_config) -> None:
    """If the sensor returns with someone present, the owed fallback fade is discarded without turning lights off."""
    b, living, levels, t2 = _fallback_with_owed_fade(house_config)
    t3 = t2 + timedelta(seconds=1)
    cmds = [c for c in b.step(t3, [
        SensorLinkEvent("bar_epp", True, frozenset({"pir", "occupancy"})),
        SensorEvent("bar_epp", occupancy=True, pir=True),
        AutomationEvent(True),
        SnapEvent([_rep(lid, levels.get(lid, 0), t3) for lid in house_config.watched_light_ids]),
    ]) if c.light_id in living and c.value == 0]
    assert cmds == [], cmds
    assert b.state.rooms["living_room"].occupancy == "people"
    assert not (set(living) & b._owed_vacancy_fades)
    assert not (set(living) & b._unlit_at_start)


def test_owed_fallback_fade_skipped_when_room_no_longer_vacant_at_reconnect(house_config) -> None:
    """If a fallback room becomes occupied before reconnect, the owed fade is cleared and never sent."""
    b, living, levels, t2 = _fallback_with_owed_fade(house_config)
    b.state.rooms["living_room"].occupancy = "people"
    t3 = t2 + timedelta(seconds=1)
    cmds = [c for c in b.step(t3, [
        AutomationEvent(True),
        SnapEvent([_rep(lid, levels.get(lid, 0), t3) for lid in house_config.watched_light_ids]),
    ]) if c.light_id in living and c.value == 0]
    assert cmds == [], cmds
    assert not (set(living) & b._owed_vacancy_fades)
