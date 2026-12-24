"""A restart must not drop a hand-off hold while a sensor still reports presence in the dark room (spec 4.3)."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from dls.brain import (
    Brain,
    LightReportEvent,
    PhoneAlarmEvent,
    PhoneEvent,
    SensorEvent,
    SensorLostEvent,
    SnapEvent,
)
from dls.state import PersistedState
from tests.conftest import sensor_baseline, sensor_link
from tests.test_stale_holds import House, _at

BED, TV = 337, 331
EPP = "bedroom_epp"


def _off_in_bed(config, at: datetime | None = None) -> House:
    house = House(config, at or _at(2, 19))
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    house.wait(minutes=5)
    assert house.levels[BED] > 0
    house.hand(BED, 0)
    house.step(SensorEvent(EPP, pir=False))
    house.wait(minutes=2)
    assert house.brain.state.overrides[BED].is_off
    return house


def _restart(house: House, *, occupancy: bool | None = True, pir: bool = False, snap=None) -> list:
    """A new brain from the saved state. `occupancy=None`: the bedroom sensor never connects."""
    saved = PersistedState.from_dict(house.brain.state.to_dict())
    house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
    bedroom = [] if occupancy is None else [sensor_link(EPP), SensorEvent(EPP, occupancy=occupancy, pir=pir)]
    return house.step(
        PhoneEvent("p", True), *sensor_baseline("bar_epp"), *sensor_baseline("laundry_ep1"), *bedroom,
        SnapEvent(snap or house._reports()),
    )


def _bed(sets) -> list:
    return [c for c in sets if c.light_id == BED]


def _room(house: House):
    return house.brain.state.rooms["upstairs"]


def test_presence_at_restart_keeps_the_off_hold_and_sends_nothing(house_config):
    house = _off_in_bed(house_config)
    hold = house.brain.state.overrides[BED]
    assert not _bed(_restart(house))
    house.wait(minutes=30)
    assert _room(house).occupancy == "vacant" and house.levels[BED] == 0
    assert house.brain.state.overrides[BED] == hold


def test_a_second_restart_keeps_the_hold_with_its_set_time(house_config):
    house = _off_in_bed(house_config)
    hold = house.brain.state.overrides[BED]
    for _ in range(2):
        assert not _bed(_restart(house))
        house.wait(minutes=3)
    assert house.brain.state.overrides[BED] == hold


def test_presence_going_false_ends_the_hold(house_config):
    house = _off_in_bed(house_config)
    _restart(house)
    house.step(SensorEvent(EPP, occupancy=False))
    assert BED not in house.brain.state.overrides and house.levels[BED] == 0
    house.wait(minutes=10)
    house.step(SensorEvent(EPP, occupancy=True, pir=True))  # the next walk-in is a normal one
    assert house.levels[BED] > 0


def test_a_quick_return_after_presence_goes_false_finds_the_hold_again(house_config):
    house = _off_in_bed(house_config)
    _restart(house)
    house.step(SensorEvent(EPP, occupancy=False))
    house.wait(seconds=60)
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    house.wait(seconds=30)
    assert house.levels[BED] == 0 and house.brain.state.overrides[BED].is_off


def test_a_pir_rise_while_kept_leaves_the_light_off_and_the_room_releases_as_usual(house_config):
    house = _off_in_bed(house_config)
    _restart(house)
    house.step(SensorEvent(EPP, pir=True))
    house.wait(minutes=2)
    assert _room(house).occupancy == "people" and house.levels[BED] == 0
    house.step(SensorEvent(EPP, pir=False, occupancy=False))
    house.wait(seconds=30)
    assert BED not in house.brain.state.overrides


def test_no_presence_at_restart_clears_the_hold(house_config):
    house = _off_in_bed(house_config)
    _restart(house, occupancy=False)
    assert BED not in house.brain.state.overrides


def test_a_sensor_that_never_connects_keeps_no_hold(house_config):
    house = _off_in_bed(house_config)
    _restart(house, occupancy=None)
    house.wait(seconds=40)
    assert BED not in house.brain.state.overrides


def test_a_hold_above_zero_and_a_scene_hold_are_cleared_as_before(house_config):
    for change in ({"level": 20, "is_off": False}, {"kind": "scene"}):
        house = _off_in_bed(house_config)
        house.brain.state.overrides[BED] = replace(house.brain.state.overrides[BED], **change)
        _restart(house)
        assert BED not in house.brain.state.overrides, change


def test_a_sensor_drop_inside_the_grace_keeps_the_hold_until_it_reports_false(house_config):
    house = _off_in_bed(house_config)
    _restart(house)
    house.step(SensorLostEvent(EPP))
    house.wait(minutes=2)
    assert BED in house.brain.state.overrides
    house.step(sensor_link(EPP))  # connected, values not yet reported
    assert BED in house.brain.state.overrides
    house.step(SensorEvent(EPP, occupancy=False, pir=False))
    assert BED not in house.brain.state.overrides


# 19:00 is inside the room's fallback hours (sunset-60..22:30), 22:45 is outside them.
_FALLBACK_TIMES = pytest.mark.parametrize("at", [_at(2, 19), _at(2, 22, 45)], ids=["in_hours", "outside_hours"])


def _kept_in_fallback(config, at: datetime, *, phone: bool = True) -> House:
    house = _off_in_bed(config, at)
    _restart(house)
    if not phone:
        house.step(PhoneEvent("p", False))
        house.wait(minutes=10)
        assert not house.brain.state.house.home
    house.step(SensorLostEvent(EPP))
    house.wait(minutes=4)
    assert house.brain.occupancy.core.mode("upstairs") == "fallback"
    return house


@_FALLBACK_TIMES
@pytest.mark.parametrize("phone", [True, False], ids=["home", "away"])
def test_a_kept_room_entering_fallback_leaves_the_held_light_off(house_config, at, phone):
    house = _kept_in_fallback(house_config, at, phone=phone)
    house.wait(minutes=10)
    assert house.levels[BED] == 0 and house.brain.state.overrides[BED].is_off


@_FALLBACK_TIMES
def test_the_return_from_fallback_to_a_present_person_still_holds_the_light_off(house_config, at):
    house = _kept_in_fallback(house_config, at)
    house.step(sensor_link(EPP), SensorEvent(EPP, occupancy=True, pir=False))
    house.step(SensorEvent(EPP, pir=True))
    house.wait(minutes=2)
    assert house.levels[BED] == 0 and house.brain.state.overrides[BED].is_off


@_FALLBACK_TIMES
def test_the_return_from_fallback_to_an_empty_room_drops_the_kept_hold(house_config, at):
    house = _kept_in_fallback(house_config, at)
    house.step(sensor_link(EPP), SensorEvent(EPP, occupancy=False, pir=False))
    assert BED not in house.brain.state.overrides and house.levels[BED] == 0


@_FALLBACK_TIMES
def test_the_wake_in_fallback_still_clears_the_kept_hold(house_config, at):
    house = _kept_in_fallback(house_config, at)
    house.step(PhoneAlarmEvent(_at(3, 6, 45), "com.google.android.deskclock", house.now))
    house.run(_at(3, 6, 30))
    assert BED not in house.brain.state.overrides and house.levels[BED] > 0


def test_a_fallback_entered_inside_the_wake_window_clears_the_kept_hold(house_config):
    house = _off_in_bed(house_config, _at(2, 22))
    house.step(PhoneAlarmEvent(_at(3, 6, 45), "com.google.android.deskclock", house.now))
    _restart(house)
    house.now = _at(3, 6, 20)
    house.step(SensorLostEvent(EPP))
    assert BED not in house.brain.state.overrides  # the sensor-mode ramp start (W1)
    house.hand(BED, 25)
    house.hand(BED, 0)
    house.wait(minutes=4)
    assert house.brain.occupancy.core.mode("upstairs") == "fallback"
    assert house.levels[BED] == 0  # a hand during the session still wins in fallback


def _restart_with_a_late_sensor(house: House, saved: PersistedState, *, occupancy: bool = True) -> None:
    """Restart with no phone Home. The bedroom sensor connects one step after the first."""
    house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
    house.step(
        PhoneEvent("p", False), *sensor_baseline("bar_epp"), *sensor_baseline("laundry_ep1"),
        SnapEvent(house._reports()),
    )
    assert not house.brain.occupancy.effectively_home()
    house.wait(seconds=10)
    house.step(sensor_link(EPP), SensorEvent(EPP, occupancy=occupancy, pir=False))


def _still_held_after_a_pir_rise(house: House) -> None:
    house.step(SensorEvent(EPP, pir=True))
    house.wait(seconds=30)
    assert house.levels[BED] == 0 and house.brain.state.overrides[BED].is_off


def test_an_away_debounce_that_ran_out_while_down_keeps_the_hold(house_config):
    house = _off_in_bed(house_config)
    _restart(house)
    house.step(PhoneEvent("p", False))
    saved = PersistedState.from_dict(house.brain.state.to_dict())
    assert saved.house.home and saved.house.away_since is not None
    house.now += timedelta(minutes=20)
    _restart_with_a_late_sensor(house, saved)
    _still_held_after_a_pir_rise(house)


def test_an_expired_away_debounce_and_nobody_present_at_start_clears_the_hold(house_config):
    house = _off_in_bed(house_config)
    _restart(house)
    house.step(PhoneEvent("p", False))
    saved = PersistedState.from_dict(house.brain.state.to_dict())
    house.now += timedelta(minutes=20)
    _restart_with_a_late_sensor(house, saved, occupancy=False)
    assert BED not in house.brain.state.overrides


def test_a_presence_latch_that_reset_while_down_keeps_the_hold(house_config):
    house = _off_in_bed(house_config)
    _restart(house)  # the room is saved `vacant` with its hold kept
    assert _room(house).occupancy == "vacant"
    saved = PersistedState.from_dict(house.brain.state.to_dict())
    saved.house.home, saved.house.away_since = False, None
    saved.house.presence_latch, saved.house.presence_latch_at = True, house.now
    house.now = _at(3, 4, 30)
    _restart_with_a_late_sensor(house, saved)
    _still_held_after_a_pir_rise(house)


def test_the_return_from_fallback_with_presence_keeps_the_hold(house_config):
    house = _off_in_bed(house_config)
    house.step(SensorLostEvent(EPP))
    house.wait(minutes=5)
    assert _room(house).occupancy == "people" and BED in house.brain.state.overrides
    back = house.step(sensor_link(EPP), SensorEvent(EPP, occupancy=True, pir=False))
    assert not _bed(back) and _room(house).occupancy == "vacant"
    house.wait(minutes=10)
    assert house.brain.state.overrides[BED].is_off and house.levels[BED] == 0
    house.step(SensorEvent(EPP, occupancy=False))
    assert BED not in house.brain.state.overrides


def test_the_wake_ramp_start_still_clears_the_kept_hold(house_config):
    house = _off_in_bed(house_config, _at(2, 22))
    house.step(PhoneAlarmEvent(_at(3, 6, 45), "com.google.android.deskclock", house.now))
    _restart(house)
    assert BED in house.brain.state.overrides
    house.run(_at(3, 6, 30))
    assert BED not in house.brain.state.overrides and house.levels[BED] > 0
    assert BED in _room(house).wake_cleared_holds


def test_a_newer_hand_outlives_the_kept_hold(house_config):
    house = _off_in_bed(house_config)
    _restart(house)
    house.hand(BED, 25)
    house.step(SensorEvent(EPP, occupancy=False))
    house.wait(minutes=2)
    assert house.brain.state.overrides[BED].level == 25 and house.levels[BED] == 25


def test_away_does_not_end_the_hold_of_a_room_with_presence(house_config):
    house = _off_in_bed(house_config)
    _restart(house)
    house.step(PhoneEvent("p", False))
    house.wait(minutes=10)
    assert not house.brain.state.house.home and BED in house.brain.state.overrides


def test_a_home_edge_does_not_light_what_a_present_person_switched_off(house_config):
    house = House(house_config, _at(2, 19))
    house.step(SensorEvent("bar_epp", occupancy=True, pir=True))
    house.wait(minutes=5)
    house.hand(TV, 0)
    house.step(SensorEvent("bar_epp", pir=False))
    house.step(PhoneEvent("p", False))
    saved = PersistedState.from_dict(house.brain.state.to_dict())
    saved.house.home, saved.house.away_since = False, None
    saved.house.presence_latch, saved.house.presence_latch_at = False, None
    house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
    for lid in (331, 333, 335):
        house.levels[lid] = 0
    house.step(
        PhoneEvent("p", False), sensor_link("bar_epp"), SensorEvent("bar_epp", occupancy=True, pir=False),
        *sensor_baseline(EPP), *sensor_baseline("laundry_ep1"), SnapEvent(house._reports()),
    )
    assert TV in house.brain.state.overrides and not house.brain.state.house.home
    house.step(PhoneEvent("p", True))
    house.wait(seconds=30)
    assert house.brain.state.house.home and house.levels[TV] == 0


def test_an_off_delay_applies_to_the_end_of_a_kept_hold(house_config):
    room = house_config.rooms["upstairs"]
    profile = replace(house_config.profiles[room.profile], off_delay=timedelta(minutes=10))
    house = _off_in_bed(replace(house_config, profiles={**house_config.profiles, room.profile: profile}))
    _restart(house)
    house.step(SensorEvent(EPP, occupancy=False))
    house.wait(minutes=9)
    house.step(SensorEvent(EPP, occupancy=True))  # back within the delay: the wait starts over
    house.wait(minutes=2)
    house.step(SensorEvent(EPP, occupancy=False))
    house.wait(minutes=9)
    assert BED in house.brain.state.overrides
    house.wait(minutes=2)
    assert BED not in house.brain.state.overrides


def test_a_held_light_offline_at_the_restart_and_read_on_later_stays_on(house_config):
    house = _off_in_bed(house_config)
    _restart(house, snap=[replace(r, level=None) if r.light_id == BED else r for r in house._reports()])
    house.wait(seconds=30)
    house.levels[BED] = 30
    house.step(LightReportEvent(house._report(BED)))
    house.wait(minutes=2)
    hold = house.brain.state.overrides[BED]
    assert (hold.level, hold.is_off) == (30, False) and house.levels[BED] == 30


def test_shadow_invents_no_hold(house_config):
    house = House(replace(house_config, shadow=True), _at(2, 19))
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    house.wait(minutes=5)
    _restart(house)
    assert not house.brain.state.overrides


def test_a_tap_on_then_off_while_kept_still_holds_the_light_off(house_config):
    house = _off_in_bed(house_config)
    _restart(house)
    house.hand(BED, 25)
    house.wait(seconds=30)
    house.hand(BED, 0)
    house.step(SensorEvent(EPP, pir=True))
    house.wait(seconds=30)
    assert house.levels[BED] == 0 and house.brain.state.overrides[BED].is_off
    house.step(SensorEvent(EPP, pir=False, occupancy=False))
    house.wait(seconds=30)
    assert BED not in house.brain.state.overrides


def test_a_hold_made_while_kept_ends_with_the_presence(house_config):
    house = _off_in_bed(house_config)
    _restart(house)
    house.hand(BED, 25)
    house.hand(BED, 0)
    house.step(SensorEvent(EPP, occupancy=False))
    assert BED not in house.brain.state.overrides


def _set_aside(config) -> House:
    """The wake ramp set the bedtime hold aside, the alarm was removed, and the light is dark at the restart."""
    house = _off_in_bed(config, _at(2, 22))
    house.step(SensorEvent(EPP, occupancy=True, pir=False))
    house.step(PhoneAlarmEvent(_at(3, 6, 45), "com.google.android.deskclock", house.now))
    house.run(_at(3, 6, 25))
    house.step(PhoneAlarmEvent(None, None, house.now))
    assert BED in _room(house).wake_cleared_holds
    house.levels[BED] = 0
    return house


def test_a_restart_keeps_a_hold_the_wake_ramp_set_aside(house_config):
    house = _set_aside(house_config)
    _restart(house)
    house.wait(minutes=10)
    assert house.brain.state.overrides[BED].is_off and house.levels[BED] == 0


def test_a_set_aside_hold_ends_when_the_presence_goes(house_config):
    house = _set_aside(house_config)
    _restart(house)
    house.step(SensorEvent(EPP, occupancy=False))
    house.wait(minutes=10)
    assert BED not in house.brain.state.overrides and not _room(house).wake_cleared_holds
