"""One 3 s walk-in fade for the whole house (owner decision 2026-12-21)."""

from datetime import datetime, timedelta

import pytest

from dls.brain import Brain, LightReportEvent, PhoneEvent, SensorEvent, SnapEvent
from dls.config import WALK_IN_FADE, load_config_dict
from dls.curve import HOME_TZ
from dls.state import LightReport, OverrideRecord
from tests.conftest import TEST_LOCATION, sensor_baseline

LIVING = (331, 333, 335)
T0 = datetime(2026, 12, 2, 18, 0, tzinfo=HOME_TZ)


def _rep(lid, level, now):
    return LightReport(lid, level, None, None, None, False, now)


def _brain(cfg, sensor, now=T0):
    b = Brain(cfg)
    b.step(now, [SnapEvent([_rep(lid, 0, now) for lid in cfg.watched_light_ids]), PhoneEvent("p", True),
                 *sensor_baseline(sensor)])
    return b


def _enter(b, sensor, lights, now):
    cmds = [c for c in b.step(now, [SensorEvent(sensor, occupancy=True, pir=True)]) if c.light_id in lights and c.kind == "SET"]
    b.step(now, [LightReportEvent(_rep(c.light_id, c.value, now)) for c in cmds])
    return cmds


def _leave(b, sensor, lights, now):
    cmds = [c for c in b.step(now, [SensorEvent(sensor, occupancy=False, pir=False)]) if c.light_id in lights]
    b.step(now, [LightReportEvent(_rep(c.light_id, c.value, now)) for c in cmds])


@pytest.mark.parametrize("sensor, lights", [("bar_epp", LIVING), ("laundry_ep1", (568,)), ("bedroom_epp", (337,))])
def test_every_room_enters_and_returns_with_the_same_fade(house_config, sensor, lights):
    assert WALK_IN_FADE == timedelta(seconds=3)
    b = _brain(house_config, sensor)
    first = _enter(b, sensor, lights, T0 + timedelta(seconds=1))
    _leave(b, sensor, lights, T0 + timedelta(minutes=1))
    back = _enter(b, sensor, lights, T0 + timedelta(minutes=2))
    for cmds in (first, back):
        assert {c.light_id for c in cmds} == set(lights)
        assert all(c.transition == "walk_in" and c.fade_ms == 3000 and c.priority for c in cmds), cmds


def test_return_goes_to_the_current_target_not_the_old_level(house_config):
    """2026-12-21 16:25: the room came back at the dim level it had when it emptied."""
    b = _brain(house_config, "bar_epp")
    first = _enter(b, "bar_epp", LIVING, T0 + timedelta(seconds=1))
    t = T0 + timedelta(seconds=30)
    for lid in LIVING:  # the lights had drifted down before the room emptied
        last = b.state.last_level_cmds[lid]
        last.target = 20
        last.fade_end = t
    b.step(t, [LightReportEvent(_rep(lid, 20, t)) for lid in LIVING])
    b.state.overrides.clear()
    _leave(b, "bar_epp", LIVING, T0 + timedelta(minutes=1))
    back = _enter(b, "bar_epp", LIVING, T0 + timedelta(minutes=2))
    assert len(back) == 3 and all(abs(c.value - first[0].value) <= 2 for c in back), back


def test_a_hand_level_comes_back_with_the_same_fade(house_config):
    b = _brain(house_config, "bar_epp")
    _enter(b, "bar_epp", LIVING, T0 + timedelta(seconds=1))
    t = T0 + timedelta(seconds=30)
    b.step(t, [LightReportEvent(_rep(331, 80, t))])
    assert isinstance(b.state.overrides.get(331), OverrideRecord)
    _leave(b, "bar_epp", LIVING, T0 + timedelta(minutes=1))
    back = {c.light_id: c for c in _enter(b, "bar_epp", LIVING, T0 + timedelta(minutes=2))}
    assert back[331].value == 80 and back[331].fade_ms == 3000


def test_return_mid_fade_below_the_physical_level_still_stops_the_fade(house_config):
    """The lights were at 80 by hand long ago; the target is lower than where the off fade is now."""
    b = _brain(house_config, "bar_epp")
    _enter(b, "bar_epp", LIVING, T0 + timedelta(seconds=1))
    t = T0 + timedelta(seconds=30)
    b.step(t, [LightReportEvent(_rep(lid, 95, t)) for lid in LIVING])
    _leave(b, "bar_epp", LIVING, T0 + timedelta(minutes=1))
    b.state.rooms["living_room"].snapshot = None
    back = _enter(b, "bar_epp", LIVING, T0 + timedelta(minutes=1, seconds=5))
    assert len(back) == 3 and all(0 < c.value < 80 for c in back), back


def test_a_resent_walk_in_keeps_the_whole_fade(house_config):
    """No light report after the command: the brain sends it again, and it must not become a 1 s jump."""
    b = _brain(house_config, "bar_epp")
    b.step(T0 + timedelta(seconds=1), [SensorEvent("bar_epp", occupancy=True, pir=True)])
    resent = []
    for i in range(2, 20):
        resent += [c for c in b.step(T0 + timedelta(seconds=i), []) if c.kind == "SET" and c.light_id in LIVING]
    resent = [c for c in resent if c.transition == "walk_in"]
    assert resent and all(c.fade_ms == 3000 for c in resent), resent


def test_per_room_fade_is_refused():
    cfg = load_config_dict(
        {
            "wake": {"workday": "06:45", "weekend": "08:00"},
            "profiles": {"x": {"hand": "full", "curve": [["00:00", 5]], "fade_in": "1s"}},
            "rooms": {
                "r": {
                    "profile": "x",
                    "source": "assumed",
                    "hours": "00:00..23:59",
                    "lights": [{"id": 1, "name": "L"}],
                }
            },
        },
        location=TEST_LOCATION,
    )
    assert "x" not in cfg.profiles
    assert "r" not in cfg.rooms
    assert "fade_in" in cfg.room_errors["r"]


def test_living_room_walk_in_sends_tv_dining_then_fireplace(house_config):
    """Shipped house.yaml orders living_room so TV and Dining leave first, Fireplace last."""
    assert [lt.id for lt in house_config.rooms["living_room"].lights] == [331, 335, 333]
    b = _brain(house_config, "bar_epp")
    first = _enter(b, "bar_epp", (331, 335, 333), T0 + timedelta(seconds=1))
    assert [c.light_id for c in first] == [331, 335, 333]
    assert all(c.transition == "walk_in" and c.fade_ms == 3000 and c.priority for c in first)
    _leave(b, "bar_epp", (331, 335, 333), T0 + timedelta(minutes=1))
    back = _enter(b, "bar_epp", (331, 335, 333), T0 + timedelta(minutes=2))
    assert [c.light_id for c in back] == [331, 335, 333]
    assert all(c.transition == "walk_in" and c.fade_ms == 3000 and c.priority for c in back)
