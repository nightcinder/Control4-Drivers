"""A restart or a return from fallback must not drop a hand-off hold in a dark room before an up sensor has reported
no presence: a sensor that has not reported, is late or is down does not say the room is empty (spec 4.3)."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from dls.brain import (
    ArrivalTriggerEvent,
    AutomationEvent,
    Brain,
    LightReportEvent,
    LinkDownEvent,
    PhoneAlarmEvent,
    PhoneEvent,
    RobotEvent,
    SceneEvent,
    SensorEvent,
    SensorLinkEvent,
    SensorLostEvent,
    SensorUnknownEvent,
    SnapEvent,
)
from dls.config import SceneConfig
from dls.feedback import adopt_lifx_timeouts, command_explains, handle_light_report, queue_snapshot
from dls.state import LastLevelCommand, LightReport, OverrideRecord, PersistedState, VolatileState, load_state
from dls.wake import wake_runs
from tests.conftest import sensor_baseline, sensor_link
from tests.test_stale_holds import (
    LAUNDRY, LEFT_LAMP, LIVING, RIGHT_LAMP, SENSORS, House, _at, _hold, _living_evening, _off_copies, _read,
    _restart_with_unread, _sent, _unreadable, _waiting_living,
)
from tests.test_stale_holds import _room as _state_of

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


def _restart(house: House, *, occupancy: bool | None = True, pir: bool = False, snap=None, events=None) -> list:
    """A new brain from the saved state. `occupancy=None`: the bedroom sensor never connects. `events`: what the
    bedroom sensor sends in the first step, instead."""
    saved = PersistedState.from_dict(house.brain.state.to_dict())
    house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
    bedroom = [] if occupancy is None else [sensor_link(EPP), SensorEvent(EPP, occupancy=occupancy, pir=pir)]
    if events is not None:
        bedroom = events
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


@pytest.mark.parametrize("occupancy", [True, None], ids=["present", "no_sensor"])
def test_a_hold_above_zero_becomes_off_and_a_scene_hold_is_cleared(house_config, occupancy):
    house = _off_in_bed(house_config)
    house.brain.state.overrides[BED] = replace(house.brain.state.overrides[BED], level=20, is_off=False)
    _restart(house, occupancy=occupancy)
    house.wait(seconds=40)
    assert house.brain.state.overrides[BED].is_off

    house = _off_in_bed(house_config)
    house.brain.state.overrides[BED] = replace(house.brain.state.overrides[BED], kind="scene")
    _restart(house, occupancy=occupancy)
    house.wait(seconds=40)
    assert BED not in house.brain.state.overrides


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


# -- the sensor cannot say yet: late, failed, silent or faulty ------------------------------------------------


def _sensor_back(house: House, *, occupancy: bool = True) -> None:
    house.step(sensor_link(EPP), SensorEvent(EPP, occupancy=occupancy, pir=False))


_SILENT = {
    "never_connected": [],
    "first_connect_failed": [SensorLostEvent(EPP)],
    "connected_no_inventory": [SensorLinkEvent(EPP, True, None)],
    "connected_no_states": [sensor_link(EPP)],
    "pir_only": [sensor_link(EPP), SensorEvent(EPP, pir=False)],
    "presence_only": [sensor_link(EPP), SensorEvent(EPP, occupancy=False)],
    "pir_unknown": [sensor_link(EPP), SensorEvent(EPP, occupancy=False), SensorUnknownEvent(EPP, ("pir",))],
    "pir_entity_missing": [
        SensorLinkEvent(EPP, True, frozenset({"occupancy"})), SensorEvent(EPP, occupancy=False),
    ],
}


@pytest.mark.parametrize("events", list(_SILENT.values()), ids=list(_SILENT))
def test_a_sensor_that_cannot_say_keeps_the_hold_past_the_start_ceiling(house_config, events):
    house = _off_in_bed(house_config)
    hold = house.brain.state.overrides[BED]
    assert not _bed(_restart(house, events=events))
    house.wait(seconds=45)
    assert "upstairs" in house.brain._started_rooms
    assert house.brain.state.overrides.get(BED) == hold and house.levels[BED] == 0


@pytest.mark.parametrize("late", [45, 600], ids=["after_ceiling", "after_fallback"])
def test_a_late_sensor_with_presence_then_a_pir_rise_leaves_the_light_off(house_config, late):
    house = _off_in_bed(house_config)
    _restart(house, occupancy=None)
    house.wait(seconds=late)
    _sensor_back(house)
    _still_held_after_a_pir_rise(house)


def test_a_failed_first_connect_that_is_retried_keeps_the_hold(house_config):
    house = _off_in_bed(house_config)
    _restart(house, events=[SensorLostEvent(EPP)])
    house.wait(seconds=5)
    _sensor_back(house)
    _still_held_after_a_pir_rise(house)


def test_a_late_sensor_that_reports_one_entity_at_a_time_keeps_the_hold_until_both_say_no(house_config):
    house = _off_in_bed(house_config)
    _restart(house, occupancy=None)
    house.wait(seconds=45)
    house.step(sensor_link(EPP))
    house.step(SensorEvent(EPP, occupancy=False))
    house.wait(seconds=10)
    assert BED in house.brain.state.overrides
    house.step(SensorEvent(EPP, pir=False))
    assert BED not in house.brain.state.overrides


# -- no presence reported: the hold ends ----------------------------------------------------------------------


@pytest.mark.parametrize("after,lit", [(60, False), (240, True)], ids=["inside_grace", "after_grace"])
def test_a_late_sensor_with_nobody_ends_the_hold_and_a_quick_walk_in_finds_it_again(house_config, after, lit):
    """No off delay in the live config: the hold ends on the report, with the vacancy snapshot (180 s)."""
    house = _off_in_bed(house_config)
    _restart(house, occupancy=None)
    house.wait(seconds=45)
    _sensor_back(house, occupancy=False)
    assert BED not in house.brain.state.overrides and house.levels[BED] == 0
    house.wait(seconds=after)
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    house.wait(seconds=30)
    assert (house.levels[BED] > 0) is lit


def test_nobody_at_the_start_read_ends_the_hold_with_no_grace(house_config):
    house = _off_in_bed(house_config)
    _restart(house, occupancy=False)
    assert BED not in house.brain.state.overrides
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    house.wait(seconds=30)
    assert house.levels[BED] > 0


def test_a_late_sensor_with_nobody_waits_for_the_off_delay(house_config):
    room = house_config.rooms["upstairs"]
    profile = replace(house_config.profiles[room.profile], off_delay=timedelta(minutes=10))
    house = _off_in_bed(replace(house_config, profiles={**house_config.profiles, room.profile: profile}))
    _restart(house, occupancy=None)
    house.wait(seconds=45)
    _sensor_back(house, occupancy=False)
    house.wait(minutes=9)
    house.step(SensorEvent(EPP, pir=True))  # a walk-in inside the delay stays dark
    house.wait(seconds=30)
    assert house.levels[BED] == 0 and house.brain.state.overrides[BED].is_off


# -- the sensor never comes back ------------------------------------------------------------------------------


@pytest.mark.parametrize("at", [_at(4, 19), _at(4, 22, 45)], ids=["in_hours", "outside_hours"])
def test_a_sensor_that_never_comes_back_holds_the_light_off_until_a_hand(house_config, at):
    house = _off_in_bed(house_config, at)  # a Friday: no wake on the next morning
    _restart(house, occupancy=None)
    house.run(_at(5, 20))  # through the hours' end, the night and the next hours' start
    assert house.levels[BED] == 0 and house.brain.state.overrides[BED].is_off
    assert "presence_sensor_down{sensor=bedroom_epp}" in house.brain.occupancy.alerts
    house.hand(BED, 40)
    house.wait(minutes=10)
    assert house.levels[BED] == 40


@pytest.mark.parametrize("how", ["restart", "running"])
def test_a_wake_ends_the_hold_of_a_sensor_that_stays_down(house_config, how):
    house = _off_in_bed(house_config, _at(2, 19))  # fallback is entered inside the hours
    house.step(PhoneAlarmEvent(_at(3, 6, 45), "com.google.android.deskclock", house.now))
    if how == "restart":
        _restart(house, occupancy=None)
    else:
        house.step(SensorLostEvent(EPP))
    house.run(_at(3, 6, 30))
    assert BED not in house.brain.state.overrides and house.levels[BED] > 0


# -- fallback entry, a restart in fallback, and the return ----------------------------------------------------


@_FALLBACK_TIMES
def test_a_fallback_and_return_without_a_restart_keeps_the_hold(house_config, at):
    house = _off_in_bed(house_config, at)
    house.step(SensorLostEvent(EPP))
    house.wait(minutes=4)
    assert house.brain.occupancy.core.mode("upstairs") == "fallback"
    _sensor_back(house)
    _still_held_after_a_pir_rise(house)


@_FALLBACK_TIMES
@pytest.mark.parametrize("phone", [True, False], ids=["home", "away"])
def test_a_restart_during_fallback_keeps_the_hold_through_the_return(house_config, at, phone):
    house = _off_in_bed(house_config, at)
    house.step(SensorLostEvent(EPP))
    house.wait(minutes=4)
    if not phone:
        house.step(PhoneEvent("p", False))
        house.wait(minutes=10)
    saved = PersistedState.from_dict(house.brain.state.to_dict())
    assert saved.rooms["upstairs"].fallback_since is not None
    house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
    house.step(
        PhoneEvent("p", phone), *sensor_baseline("bar_epp"), *sensor_baseline("laundry_ep1"),
        SnapEvent(house._reports()),
    )
    house.wait(minutes=2)
    assert house.brain.occupancy.core.mode("upstairs") == "fallback"
    assert house.levels[BED] == 0 and house.brain.state.overrides[BED].is_off
    _sensor_back(house)
    _still_held_after_a_pir_rise(house)


@_FALLBACK_TIMES
def test_the_return_from_fallback_to_nobody_ends_a_hold_that_was_never_marked_at_a_start(house_config, at):
    house = _off_in_bed(house_config, at)
    house.step(SensorLostEvent(EPP))
    house.wait(minutes=4)
    _sensor_back(house, occupancy=False)
    assert BED not in house.brain.state.overrides and house.levels[BED] == 0


def test_away_after_the_hours_end_keeps_a_hand_off_made_in_fallback(house_config):
    house = House(house_config, _at(2, 19))
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    house.wait(minutes=5)
    house.step(SensorLostEvent(EPP))
    house.wait(minutes=4)
    assert house.brain.occupancy.core.mode("upstairs") == "fallback"
    house.hand(BED, 0)
    house.run(_at(2, 22, 45))
    assert _room(house).occupancy == "vacant"
    house.step(PhoneEvent("p", False))
    house.wait(minutes=10)
    assert not house.brain.state.house.home and house.brain.state.overrides[BED].is_off
    _sensor_back(house)
    _still_held_after_a_pir_rise(house)


def test_a_restart_with_a_silent_sensor_keeps_a_hold_the_wake_ramp_set_aside(house_config):
    house = _set_aside(house_config)
    _restart(house, occupancy=None)
    house.wait(seconds=45)
    _sensor_back(house)
    house.wait(minutes=10)  # the withdrawn wake's early-end fade runs out
    _still_held_after_a_pir_rise(house)


@pytest.mark.parametrize("at", [_at(2, 19), _at(2, 23, 45)], ids=["in_hours", "outside_hours"])
def test_a_fallback_still_ends_an_on_hold_when_the_house_goes_away_after_its_hours(house_config, at):
    """The Living Room has three loads: the hand-off hold on the TV stays, the hand-on hold beside it goes as before."""
    house = House(house_config, at)
    house.step(SensorEvent("bar_epp", occupancy=True, pir=True))
    house.wait(minutes=5)
    house.hand(TV, 0)
    house.hand(333, 70)
    house.step(SensorLostEvent("bar_epp"))
    house.wait(minutes=4)
    house.run(_at(2, 23, 45))  # past the Living Room's fallback hours
    house.step(PhoneEvent("p", False))
    house.wait(minutes=10)
    assert not house.brain.state.house.home
    assert house.brain.state.overrides[TV].is_off and 333 not in house.brain.state.overrides


def test_a_switch_off_during_a_wake_in_fallback_stays_through_an_away_and_back(house_config):
    """W1 clears only a hold from before the ramp start; one made during the wake is a hand and stays."""
    house = House(house_config, _at(2, 22))
    house.step(PhoneAlarmEvent(_at(3, 6, 45), "com.google.android.deskclock", house.now))
    house.step(SensorLostEvent(EPP))
    house.run(_at(3, 6, 30))
    assert house.brain.occupancy.core.mode("upstairs") == "fallback" and house.levels[BED] > 0
    house.hand(BED, 0)
    house.step(PhoneEvent("p", False))
    house.wait(minutes=6)
    assert _room(house).occupancy == "vacant"
    house.step(PhoneEvent("p", True))
    house.wait(minutes=1)
    assert _room(house).occupancy == "wake"
    assert house.levels[BED] == 0 and house.brain.state.overrides[BED].is_off


# -- a switch-off made since today's wake ramp start (06:15 for the 06:45 alarm on Thursday the 3rd) -----------------

_CLOCK = "com.google.android.deskclock"


def _wake_config(config, follow: bool):
    """`follow=False`: the same wake on the fixed schedule (06:45 on workdays)."""
    if follow:
        return config
    room = config.rooms["upstairs"]
    room = replace(room, wake=replace(room.wake, follow=None, days=frozenset(range(5))))
    return replace(config, rooms={**config.rooms, "upstairs": room})


def _hand_in_a_fallback_wake(config, level: int = 0) -> House:
    """The sensor is lost the evening before, the wake runs in fallback, and a hand moves the light at 06:30."""
    house = House(config, _at(2, 19))
    house.step(PhoneAlarmEvent(_at(3, 6, 45), _CLOCK, house.now))
    house.step(SensorLostEvent(EPP))
    house.run(_at(3, 6, 30))
    assert house.brain.occupancy.core.mode("upstairs") == "fallback" and house.levels[BED] > 0
    house.hand(BED, level)
    assert house.brain.state.overrides[BED].level == level
    return house


def _sleeper_seen(house: House) -> None:
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    house.wait(minutes=5)


def _assert_still_off(house: House, hold) -> None:
    assert house.levels[BED] == 0 and house.brain.state.overrides.get(BED) == hold
    assert BED not in _room(house).wake_cleared_holds


_FOLLOW = pytest.mark.parametrize("follow", [True, False], ids=["follow", "schedule"])
_PRESENT = pytest.mark.parametrize("present", [True, False], ids=["present", "empty"])


@_FOLLOW
@_PRESENT
def test_a_switch_off_in_a_fallback_wake_stays_through_the_return(house_config, follow, present):
    house = _hand_in_a_fallback_wake(_wake_config(house_config, follow))
    hold = house.brain.state.overrides[BED]
    _sensor_back(house, occupancy=present)
    house.wait(minutes=5)
    _assert_still_off(house, hold)
    _sleeper_seen(house)
    _assert_still_off(house, hold)


@pytest.mark.parametrize("hand_at,ramps", [(_at(3, 6, 14), True), (_at(3, 6, 15), False)], ids=["06:14", "06:15"])
def test_the_ramp_start_itself_counts_as_during_the_wake(house_config, hand_at, ramps):
    """Real hands around the 06:15 ramp start of a 06:45 alarm. At 06:15 the hand and the ramp start share a step."""
    house = House(house_config, _at(2, 22))
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    house.step(PhoneAlarmEvent(_at(3, 6, 45), _CLOCK, house.now))
    house.run(_at(3, 6, 13))
    assert house.levels[BED] > 0
    house.now = hand_at
    house.levels[BED] = 0
    house.step(LightReportEvent(house._report(BED)))
    house.wait(minutes=10)
    if ramps:
        assert house.levels[BED] > 0 and BED not in house.brain.state.overrides
    else:
        _assert_still_off(house, house.brain.state.overrides[BED])
        assert house.brain.state.overrides[BED].set_time == hand_at


@pytest.mark.parametrize(
    "at_restart,present", [(None, True), (None, False), (True, True), (False, True), (False, False)],
    ids=["silent-present", "silent-empty", "present-present", "empty-present", "empty-empty"],
)
def test_a_restart_between_the_switch_off_and_the_return_keeps_it(house_config, at_restart, present):
    house = _hand_in_a_fallback_wake(house_config)
    hold = house.brain.state.overrides[BED]
    for _ in range(2):
        _restart(house, occupancy=at_restart)
        house.wait(minutes=5)
        _assert_still_off(house, hold)
    if at_restart is None:
        _sensor_back(house, occupancy=present)
    else:
        house.step(SensorEvent(EPP, occupancy=present, pir=False))
    _sleeper_seen(house)
    _assert_still_off(house, hold)


def _off_in_a_sensor_wake(config) -> House:
    """The sensor is up: the sleeper switches the ramp off at 06:30."""
    house = House(config, _at(2, 22))
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    house.step(PhoneAlarmEvent(_at(3, 6, 45), _CLOCK, house.now))
    house.run(_at(3, 6, 30))
    assert house.levels[BED] > 0
    house.hand(BED, 0)
    return house


@pytest.mark.parametrize("first_report", [0, 60], ids=["at_start", "late"])
@_FOLLOW
def test_a_restart_that_finds_nobody_keeps_a_switch_off_made_with_the_sensor_up(house_config, follow, first_report):
    """A first reading after the start ends a kept hold on its own path, not at the start read."""
    house = _off_in_a_sensor_wake(_wake_config(house_config, follow))
    hold = house.brain.state.overrides[BED]
    if first_report:
        _restart(house, occupancy=None)
        house.wait(seconds=first_report)
        assert house.brain.occupancy.core.mode("upstairs") == "sensor"
        _sensor_back(house, occupancy=False)
    else:
        _restart(house, occupancy=False)
    house.wait(minutes=5)
    _sleeper_seen(house)
    _assert_still_off(house, hold)


def test_a_release_after_the_return_is_a_vacancy_as_before(house_config):
    """The sensor saw the sleeper and then saw them go: the hold ends, and a later walk-in gets the wake level."""
    house = _hand_in_a_fallback_wake(house_config)
    _sensor_back(house)
    house.step(SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(minutes=4)
    assert BED not in house.brain.state.overrides
    _sleeper_seen(house)
    assert house.levels[BED] > 0


@_PRESENT
def test_a_sensor_that_drops_and_returns_twice_keeps_the_switch_off(house_config, present):
    house = _hand_in_a_fallback_wake(house_config)
    hold = house.brain.state.overrides[BED]
    for _ in range(2):
        _sensor_back(house, occupancy=present)
        house.wait(minutes=2)
        house.step(SensorLostEvent(EPP))
        house.wait(minutes=4)
        assert house.brain.occupancy.core.mode("upstairs") == "fallback"
        _assert_still_off(house, hold)
    _sensor_back(house, occupancy=present)
    _sleeper_seen(house)
    _assert_still_off(house, hold)


def test_an_on_hold_made_in_a_fallback_wake_is_treated_as_before(house_config):
    house = _hand_in_a_fallback_wake(house_config, level=25)
    hold = house.brain.state.overrides[BED]
    _sensor_back(house)
    house.wait(minutes=5)
    assert house.levels[BED] == 25 and house.brain.state.overrides[BED] == hold
    house = _hand_in_a_fallback_wake(house_config, level=25)
    _sensor_back(house, occupancy=False)  # a return to nobody ends an "on" hold and fades the light
    assert BED not in house.brain.state.overrides and house.levels[BED] == 0
    _sleeper_seen(house)
    assert house.levels[BED] > 0


@pytest.mark.parametrize("at_restart", [None, True, False], ids=["silent", "present", "empty"])
def test_a_switch_off_before_the_ramp_start_still_lets_the_wake_run(house_config, at_restart):
    """A room without `follow` is not covered: a bedtime off blocks its ramp, as before (test_phone_alarm)."""
    house = _off_in_bed(house_config, _at(2, 22))
    house.step(PhoneAlarmEvent(_at(3, 6, 45), _CLOCK, house.now))
    house.now = _at(3, 6, 20)
    _restart(house, occupancy=at_restart)
    if at_restart is None:
        house.wait(minutes=5)
        _sensor_back(house)
    _sleeper_seen(house)
    assert house.levels[BED] > 0 and BED not in house.brain.state.overrides


@_PRESENT
def test_yesterdays_switch_off_does_not_stop_todays_wake(house_config, present):
    house = _hand_in_a_fallback_wake(house_config)
    house.run(_at(3, 20))
    house.step(PhoneAlarmEvent(_at(4, 6, 45), _CLOCK, house.now))
    assert house.brain.state.overrides[BED].is_off
    house.now = _at(4, 6, 30)
    _restart(house, occupancy=present)
    _sleeper_seen(house)
    assert house.levels[BED] > 0 and BED not in house.brain.state.overrides


def test_a_withdrawn_and_reissued_alarm_keeps_the_switch_off(house_config):
    """Spec 7.3: a hand during the session is not cleared again that day."""
    house = _hand_in_a_fallback_wake(house_config)
    hold = house.brain.state.overrides[BED]
    _sensor_back(house)
    house.step(PhoneAlarmEvent(None, None, house.now))
    house.wait(minutes=2)
    _assert_still_off(house, hold)
    house.step(PhoneAlarmEvent(_at(3, 6, 45), _CLOCK, house.now))
    house.wait(minutes=5)
    _assert_still_off(house, hold)


def test_an_alarm_withdrawn_from_an_empty_room_ends_the_hold(house_config):
    """With no wake left, the normal rule applies to a room that reports nobody."""
    house = _hand_in_a_fallback_wake(house_config)
    _sensor_back(house, occupancy=False)
    assert BED in house.brain.state.overrides
    house.step(PhoneAlarmEvent(None, None, house.now))
    house.wait(minutes=1)
    assert BED not in house.brain.state.overrides and not _room(house).wake_cleared_holds


def test_a_switch_off_kept_in_an_empty_room_ends_with_the_wake(house_config):
    house = _hand_in_a_fallback_wake(house_config)
    _sensor_back(house, occupancy=False)
    house.run(_at(3, 7, 44))
    assert house.brain.state.overrides[BED].is_off
    house.run(_at(3, 7, 50))  # past `hold_until` and the 180 s snapshot grace
    assert BED not in house.brain.state.overrides
    _sleeper_seen(house)
    assert house.levels[BED] > 0


def test_going_away_ends_a_switch_off_kept_in_an_empty_room(house_config):
    """Away ends the day's wake, so nothing keeps the hold of a room that reports nobody."""
    house = _hand_in_a_fallback_wake(house_config)
    _sensor_back(house, occupancy=False)
    house.step(PhoneEvent("p", False))
    house.wait(minutes=10)
    assert not house.brain.state.house.home and BED not in house.brain.state.overrides


def test_a_return_to_an_empty_house_keeps_the_switch_off_for_a_later_home(house_config):
    house = _hand_in_a_fallback_wake(house_config)
    hold = house.brain.state.overrides[BED]
    house.step(PhoneEvent("p", False))
    house.wait(minutes=6)
    _sensor_back(house, occupancy=False)
    house.wait(minutes=1)
    house.step(PhoneEvent("p", True))
    _sleeper_seen(house)
    _assert_still_off(house, hold)


def test_an_off_in_a_room_that_reports_nobody_during_the_wake_is_no_hold(house_config):
    """The sensor never failed. A room not yet seen occupied records no hold (spec 4.3), so the sleeper gets the wake
    level for that moment (W2)."""
    house = House(house_config, _at(2, 22))
    house.step(PhoneAlarmEvent(_at(3, 6, 45), _CLOCK, house.now))
    house.run(_at(3, 6, 30))
    house.hand(BED, 20)
    house.hand(BED, 0)
    assert BED not in house.brain.state.overrides
    _sleeper_seen(house)
    assert house.levels[BED] > 0


# -- arrival lighting with a silent sensor and a kept hold ------------------------------------------------------


@pytest.mark.parametrize("held", [True, False], ids=["held", "no_hold"])
def test_arrival_does_not_light_a_room_with_holds_kept_for_a_silent_sensor(house_config, held):
    """Without the check the room would turn `people`, and the arrival timeout would then delete the holds."""
    house = House(house_config, _at(2, 19))
    house.step(SensorEvent("bar_epp", occupancy=True, pir=True))
    house.wait(minutes=5)
    if held:
        for lid in LIVING:  # the keypad's room off
            house.hand(lid, 0)
    else:
        house.step(SensorEvent("bar_epp", occupancy=False, pir=False))  # the room empties, the lights fade off
        house.wait(minutes=5)
    assert not any(house.levels[lid] for lid in LIVING)
    saved = PersistedState.from_dict(house.brain.state.to_dict())
    saved.house.home, saved.house.away_since = False, None
    house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
    house.step(
        PhoneEvent("p", False), sensor_link("bar_epp"), *sensor_baseline("bedroom_epp"),
        *sensor_baseline("laundry_ep1"), SnapEvent(house._reports()),
    )
    house.wait(seconds=60)  # past the start ceiling, inside the 3 min grace: a sensor room that cannot say
    assert house.brain.occupancy.core.mode("living_room") == "sensor"
    sets = house.step(PhoneEvent("p", True))
    lit = {c.light_id for c in sets if c.light_id in LIVING and c.value > 0}
    if not held:
        assert lit == set(LIVING)  # the control: the same Home edge does light the room
        return
    assert not lit and house.brain.state.rooms["living_room"].occupancy == "vacant"
    house.wait(minutes=25)  # past the arrival hold
    assert all(house.brain.state.overrides[lid].is_off for lid in LIVING)


# -- "made during the wake" is saved when the hand acts, not derived from the ramp start --------------------------


def _off_before_any_alarm(config) -> House:
    """The phone reports no alarm overnight; the sleeper switches the light off at 06:20."""
    house = House(config, _at(2, 22))
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    house.step(PhoneAlarmEvent(None, None, house.now))
    house.run(_at(3, 6, 20))
    assert house.levels[BED] > 0
    house.hand(BED, 0)
    assert house.brain.state.overrides[BED].is_off
    return house


def _set_alarm(house: House, hour: int, minute: int) -> None:
    house.step(PhoneAlarmEvent(_at(3, hour, minute), _CLOCK, house.now))


def _assert_ramps(house: House) -> None:
    house.wait(minutes=5)
    assert house.levels[BED] > 0 and BED not in house.brain.state.overrides


def test_an_off_before_the_alarm_was_set_does_not_block_its_ramp(house_config):
    house = _off_before_any_alarm(house_config)
    _set_alarm(house, 6, 45)
    _assert_ramps(house)


@_PRESENT
def test_an_off_before_the_alarm_does_not_block_a_wake_that_begins_in_fallback(house_config, present):
    house = _off_before_any_alarm(house_config)
    house.step(SensorLostEvent(EPP))
    house.wait(minutes=4)
    assert house.brain.occupancy.core.mode("upstairs") == "fallback" and BED in house.brain.state.overrides
    _set_alarm(house, 6, 45)
    _assert_ramps(house)
    _sensor_back(house, occupancy=present)
    _sleeper_seen(house)
    assert house.levels[BED] > 0 and BED not in house.brain.state.overrides


@pytest.mark.parametrize("at_restart", [None, True, False], ids=["silent", "present", "empty"])
def test_an_off_before_the_alarm_then_a_restart_then_the_alarm_ramps(house_config, at_restart):
    house = _off_before_any_alarm(house_config)
    _restart(house, occupancy=at_restart)
    _set_alarm(house, 6, 45)
    house.wait(minutes=5)
    if at_restart is None:
        _sensor_back(house)
    _sleeper_seen(house)
    assert house.levels[BED] > 0 and BED not in house.brain.state.overrides


@_PRESENT
def test_a_switch_off_stays_when_the_alarm_moves_later_during_a_fallback_wake(house_config, present):
    house = House(house_config, _at(2, 19))
    _set_alarm(house, 6, 45)
    house.step(SensorLostEvent(EPP))
    house.run(_at(3, 6, 19))
    assert house.levels[BED] > 0
    house.hand(BED, 0)
    hold = house.brain.state.overrides[BED]
    house.run(_at(3, 6, 22))
    _set_alarm(house, 6, 50)
    house.run(_at(3, 6, 30))
    _sensor_back(house, occupancy=present)
    house.wait(minutes=5)
    _assert_still_off(house, hold)
    _sleeper_seen(house)
    _assert_still_off(house, hold)


@pytest.mark.parametrize("back", [_at(3, 6, 40), _at(3, 7, 10)], ids=["before_new_ramp", "after_new_ramp"])
@_PRESENT
def test_a_switch_off_stays_when_the_new_ramp_starts_after_it(house_config, present, back):
    """The alarm moves to 07:30, so the fallback wake is withdrawn; its ramp now starts at 07:00."""
    house = _hand_in_a_fallback_wake(house_config)
    hold = house.brain.state.overrides[BED]
    _set_alarm(house, 7, 30)
    house.run(back)
    _sensor_back(house, occupancy=present)
    house.wait(minutes=5)
    _assert_still_off(house, hold)
    house.run(_at(3, 7, 20))
    _sleeper_seen(house)
    _assert_still_off(house, hold)


@_PRESENT
def test_a_moved_ramp_in_fallback_keeps_the_switch_off(house_config, present):
    """The sensor is still down when the new ramp starts in fallback."""
    house = _hand_in_a_fallback_wake(house_config)
    hold = house.brain.state.overrides[BED]
    _set_alarm(house, 7, 30)
    house.run(_at(3, 7, 20))
    _assert_still_off(house, hold)
    _restart(house, occupancy=None)
    house.wait(minutes=5)
    _sensor_back(house, occupancy=present)
    _sleeper_seen(house)
    _assert_still_off(house, hold)


def test_a_switch_off_stays_when_the_alarm_moves_with_the_sensor_never_lost(house_config):
    house = _off_in_a_sensor_wake(house_config)
    hold = house.brain.state.overrides[BED]
    _set_alarm(house, 7, 30)
    house.run(_at(3, 7, 20))
    _assert_still_off(house, hold)


def test_a_moved_ramp_ends_the_hold_of_an_empty_room_when_the_house_goes_away(house_config):
    house = _hand_in_a_fallback_wake(house_config)
    _set_alarm(house, 7, 30)
    _sensor_back(house, occupancy=False)
    assert BED in house.brain.state.overrides
    house.step(PhoneEvent("p", False))
    house.wait(minutes=10)
    assert not house.brain.state.house.home and BED not in house.brain.state.overrides


def test_the_vacancy_snapshot_gives_back_a_switch_off_made_during_the_wake(house_config):
    house = _off_in_a_sensor_wake(house_config)
    hold = house.brain.state.overrides[BED]
    _set_alarm(house, 7, 30)
    house.step(SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(minutes=1)
    assert BED not in house.brain.state.overrides
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    assert house.brain.state.overrides[BED] == hold
    house.run(_at(3, 7, 20))
    _assert_still_off(house, hold)


def test_a_scene_right_after_a_switch_off_in_the_wake_makes_it_a_scene_hold(house_config):
    """A keypad scene moves its loads, then sends its S line: the off within 5 s before it is the scene's, not a
    hand's, also when it was saved as made during the wake. The scene here names no level for the light."""
    group = house_config.scenes["Downstairs"]
    off = replace(group["Off"], rooms=("upstairs",), levels={})
    config = replace(house_config, scenes={**house_config.scenes, "Upstairs": {"Off": off}})
    house = _off_in_a_sensor_wake(config)
    assert house.brain.state.overrides[BED].kind == "wake_hand"
    house.step(SceneEvent("Upstairs", "Off"))
    assert house.brain.state.overrides[BED].kind == "scene" and house.brain.state.overrides[BED].is_off
    _sleeper_seen(house)
    assert house.levels[BED] == 0


@pytest.mark.parametrize(
    "now,change,runs",
    [
        (_at(3, 6, 14), {}, False), (_at(3, 6, 15), {}, True), (_at(3, 7, 44), {}, True), (_at(3, 7, 45), {}, False),
        (_at(3, 6, 30), {"home": False}, True), (_at(3, 6, 30), {"home": False, "presence_latch": True}, True),
        (_at(3, 6, 30), {"ended": "2026-12-03"}, False), (_at(3, 6, 30), {"ended": "2026-12-02"}, True),
        (_at(3, 6, 30), {"alarm_at": None}, False),
    ],
    ids=["before_ramp", "ramp_start", "last_minute", "hold_end", "away", "latched", "ended", "ended_yesterday",
         "alarm_removed"],
)
def test_when_a_switch_off_is_saved_as_made_during_the_wake(house_config, now, change, runs):
    house = House(house_config, _at(2, 22))
    _set_alarm(house, 6, 45)
    state = PersistedState.from_dict(house.brain.state.to_dict())
    state.house.alarm_reported_at = _at(3, 6)
    for name, value in change.items():
        if name == "ended":
            state.rooms["upstairs"].wake_ended_day = value
        else:
            setattr(state.house, name, value)
    assert wake_runs(house_config.rooms["upstairs"], now, house_config, state) is runs


def test_a_switch_off_after_away_ended_the_days_wake_is_not_marked(house_config):
    house = House(house_config, _at(2, 22))
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    _set_alarm(house, 6, 45)
    house.run(_at(3, 6, 20))
    house.step(PhoneEvent("p", False))
    house.wait(minutes=6)
    house.step(PhoneEvent("p", True))
    house.wait(minutes=1)
    assert _room(house).wake_ended_day == "2026-12-03" and house.levels[BED] > 0
    house.hand(BED, 0)
    assert house.brain.state.overrides[BED].kind == "hand"


@pytest.mark.parametrize("restart_at", [_at(3, 5), _at(3, 6, 20)], ids=["before_ramp", "during_wake"])
def test_an_empty_room_drops_a_switch_off_made_before_the_wake(house_config, restart_at):
    """Only a switch-off saved as made during the wake outlives a read of nobody."""
    house = _off_in_bed(house_config, _at(2, 22))
    _set_alarm(house, 6, 45)
    house.now = restart_at
    _restart(house, occupancy=False)
    assert BED not in house.brain.state.overrides


def test_a_switch_off_made_during_the_wake_is_on_disk_at_once(house_config, tmp_path):
    """A brain killed right after the hand finds the mark in the state file."""
    path = tmp_path / "state.json"
    house = House(house_config, _at(2, 22))
    house.brain.state_path = path
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    house.step(PhoneAlarmEvent(_at(3, 6, 45), _CLOCK, house.now))
    house.run(_at(3, 6, 30))
    house.hand(BED, 0)
    saved = load_state(path).overrides[BED]
    assert saved.kind == "wake_hand" and saved == house.brain.state.overrides[BED]


# -- a keypad scene "off" made during the wake is a hand there too ----------------------------------------------------

def _with_bedroom_scene(config):
    off = replace(config.scenes["Downstairs"]["Off"], rooms=("upstairs",), levels={BED: 0})
    return replace(config, scenes={**config.scenes, "Upstairs": {"Off": off}})


def _scene_off(house: House) -> None:
    """The keypad moves its load, then sends its S line."""
    house.levels[BED] = 0
    house.step(LightReportEvent(house._report(BED)), SceneEvent("Upstairs", "Off"))


def _scene_off_in_a_sensor_wake(config) -> House:
    house = House(_with_bedroom_scene(config), _at(2, 22))
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    house.step(PhoneAlarmEvent(_at(3, 6, 45), _CLOCK, house.now))
    house.run(_at(3, 6, 30))
    assert house.levels[BED] > 0
    _scene_off(house)
    house.wait(minutes=1)
    assert house.brain.state.overrides[BED].kind == "scene"
    return house


@pytest.mark.parametrize("hand_first", [False, True], ids=["scene_only", "hand_then_scene"])
def test_a_scene_off_in_the_wake_stays_when_the_alarm_moves_later(house_config, hand_first):
    if hand_first:
        config = _with_bedroom_scene(house_config)
        unnamed = replace(config.scenes["Upstairs"]["Off"], levels={})
        house = _off_in_a_sensor_wake(replace(config, scenes={**config.scenes, "Upstairs": {"Off": unnamed}}))
        house.step(SceneEvent("Upstairs", "Off"))
    else:
        house = _scene_off_in_a_sensor_wake(house_config)
    house.wait(minutes=1)
    hold = house.brain.state.overrides[BED]
    assert hold.kind == "scene" and hold.in_wake
    assert PersistedState.from_dict(house.brain.state.to_dict()).overrides[BED] == hold
    _set_alarm(house, 7, 30)
    house.run(_at(3, 7, 20))
    _assert_still_off(house, hold)


def test_the_vacancy_snapshot_gives_back_a_scene_off_made_during_the_wake(house_config):
    house = _scene_off_in_a_sensor_wake(house_config)
    hold = house.brain.state.overrides[BED]
    _set_alarm(house, 7, 30)
    house.step(SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(minutes=1)
    assert BED not in house.brain.state.overrides
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    assert house.brain.state.overrides[BED] == hold
    house.run(_at(3, 7, 20))
    _assert_still_off(house, hold)


def test_a_scene_off_at_the_ramp_start_stays_off(house_config):
    """The S line and the ramp start share a step: the scene window records the hold again."""
    house = House(_with_bedroom_scene(house_config), _at(2, 22))
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    house.step(PhoneAlarmEvent(_at(3, 6, 45), _CLOCK, house.now))
    house.run(_at(3, 6, 14))
    house.now = _at(3, 6, 15)
    _scene_off(house)
    house.wait(minutes=10)
    _assert_still_off(house, house.brain.state.overrides[BED])


def test_a_scene_off_before_the_alarm_was_set_does_not_block_its_ramp(house_config):
    house = House(_with_bedroom_scene(house_config), _at(2, 22))
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    house.step(PhoneAlarmEvent(None, None, house.now))
    house.run(_at(3, 6, 20))
    house.levels[BED] = 20
    house.step(LightReportEvent(house._report(BED)))
    _scene_off(house)
    house.wait(minutes=1)
    _set_alarm(house, 6, 45)
    _assert_ramps(house)


@pytest.mark.parametrize("by", ["hand", "scene"])
def test_a_switch_off_in_the_wake_window_while_away_stays_when_the_phone_returns(house_config, by):
    """The house reads Away (a dead or dropped phone), but somebody in the bedroom switches the light off."""
    house = House(_with_bedroom_scene(house_config), _at(2, 22))
    house.step(PhoneAlarmEvent(_at(3, 6, 45), _CLOCK, house.now))
    house.step(PhoneEvent("p", False))
    house.run(_at(3, 6, 0))
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    house.run(_at(3, 6, 20))
    assert not house.brain.occupancy.effectively_home()
    house.levels[BED] = 20
    house.step(LightReportEvent(house._report(BED)))
    house.wait(minutes=1)
    if by == "hand":
        house.levels[BED] = 0
        house.step(LightReportEvent(house._report(BED)))
    else:
        _scene_off(house)
    house.wait(minutes=4)
    hold = house.brain.state.overrides[BED]
    house.step(PhoneEvent("p", True))
    house.wait(minutes=5)
    _assert_still_off(house, hold)


# -- the wake mark where it meets the rules for the first read after a gap (9.3) -------------------------------------


@pytest.mark.parametrize(
    "new", [{}, {"left_at": 40}, {"in_wake": True}, {"left_at": 40, "in_wake": True}],
    ids=["neither", "left_at", "in_wake", "both"],
)
def test_a_saved_hold_loads_with_or_without_the_new_fields(new):
    saved = {"level": 0, "is_off": True, "kind": "scene", "set_time": _at(3, 6, 30).isoformat(), **new}
    hold = OverrideRecord.from_dict(saved)
    assert (hold.left_at, hold.in_wake) == (new.get("left_at"), new.get("in_wake", False))
    assert OverrideRecord.from_dict(hold.to_dict()) == hold


def _wake_gap(house: House, how: str, level: int | None = None, *, unreadable: bool = False) -> None:
    """A brain restart or a link drop with the sleeper in the room, then the reconcile SNAP. `level`: what a hand
    turns the light to while DLS cannot hear it. `unreadable`: the SNAP cannot read the light; its level follows."""
    house.wait(seconds=10)
    if how == "link_drop":
        house.step(LinkDownEvent())
    if level is not None:
        house.levels[BED] = level
    reports = house._reports()
    if unreadable:
        reports = [replace(r, level=None) if r.light_id == BED else r for r in reports]
    if how == "restart":
        _restart(house, snap=reports)
    else:
        house.step(AutomationEvent(True), SnapEvent(reports))
    if unreadable:
        house.wait(seconds=10)
        house.step(LightReportEvent(house._report(BED)))
    house.wait(seconds=40)


_HOW = pytest.mark.parametrize("how", ["restart", "link_drop"])


def _alarm_moves_and_it_stays_off(house: House, hold) -> None:
    _set_alarm(house, 7, 30)
    house.run(_at(3, 7, 20))
    _assert_still_off(house, hold)


@pytest.mark.parametrize("unreadable", [False, True], ids=["read", "unreadable_then_read"])
@_HOW
def test_a_wake_switch_off_read_off_after_a_gap_stays_through_a_moved_alarm(house_config, how, unreadable):
    house = _off_in_a_sensor_wake(house_config)
    hold = house.brain.state.overrides[BED]
    for _ in range(2):
        _wake_gap(house, how, unreadable=unreadable)
        _assert_still_off(house, hold)
    _alarm_moves_and_it_stays_off(house, hold)


@pytest.mark.parametrize("unreadable", [False, True], ids=["read", "unreadable_then_read"])
@_HOW
def test_a_wake_switch_off_read_on_after_a_gap_is_a_hand_with_no_off_copy_left(house_config, how, unreadable):
    house = _off_in_a_sensor_wake(house_config)
    _wake_gap(house, how, 30, unreadable=unreadable)
    hold = house.brain.state.overrides[BED]
    assert not hold.is_off and hold.level == 30 and not _off_copies(house, BED)
    _set_alarm(house, 7, 30)
    house.run(_at(3, 7, 20))
    assert house.levels[BED] == 30 and not _off_copies(house, BED)


@_HOW
def test_a_wake_switch_off_in_the_vacancy_snapshot_does_not_survive_a_light_read_on(house_config, how):
    house = _off_in_a_sensor_wake(house_config)
    house.step(SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(seconds=30)
    assert _off_copies(house, BED) == ["snapshot"]
    _wake_gap(house, how, 30)
    assert not _off_copies(house, BED)


@pytest.mark.parametrize("read", [None, 30], ids=["read_off", "read_on"])
def test_a_wake_scene_off_stays_held_through_a_link_drop(house_config, read):
    """A scene hold may never have been sent, so a light read on does not end it."""
    house = _scene_off_in_a_sensor_wake(house_config)
    hold = house.brain.state.overrides[BED]
    _wake_gap(house, "link_drop", read)
    assert house.brain.state.overrides[BED] == hold and hold.in_wake
    if read is None:
        _alarm_moves_and_it_stays_off(house, hold)


@pytest.mark.parametrize("dimmed", [10, 100], ids=["below_ramp", "above_ramp"])
def test_a_light_switched_off_in_a_link_drop_over_an_on_hold_is_a_switch_off_of_the_wake(house_config, dimmed):
    """The gap rule applies it as a live hand (9.3), and a live switch-off during the wake is saved as such (4.3)."""
    house = _off_in_a_sensor_wake(house_config)
    house.hand(BED, dimmed)
    assert not house.brain.state.overrides[BED].is_off
    _wake_gap(house, "link_drop", 0)
    hold = house.brain.state.overrides[BED]
    assert hold.is_off and hold.kind == "wake_hand"
    _alarm_moves_and_it_stays_off(house, hold)


def _in_a_sensor_wake(config, at: datetime, *, bedtime_off: bool = False) -> House:
    """The sleeper is in bed for a 06:45 alarm (ramp from 06:15)."""
    house = House(config, _at(2, 22))
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    house.wait(minutes=5)
    if bedtime_off:
        house.hand(BED, 0)
    house.step(PhoneAlarmEvent(_at(3, 6, 45), _CLOCK, house.now))
    house.run(at)
    return house


@_HOW
def test_a_ramp_switched_off_unheard_in_a_gap_stays_off(house_config, how):
    """No hold exists yet: the first read after the gap is the switch-off. A link drop records the hold at that read,
    a restart at a later periodic read; the ramp lights nothing in between."""
    house = _in_a_sensor_wake(house_config, _at(3, 6, 25))
    assert house.levels[BED] > 0 and BED not in house.brain.state.overrides
    _wake_gap(house, how, 0)
    assert house.levels[BED] == 0
    house.wait(minutes=2)
    assert house.levels[BED] == 0
    hold = house.brain.state.overrides[BED]
    assert hold.is_off and hold.kind == "wake_hand"
    _alarm_moves_and_it_stays_off(house, hold)


@pytest.mark.parametrize(
    "at,bedtime_off", [(_at(3, 6, 25), False), (_at(3, 6, 25), True), (_at(3, 6, 10), True)],
    ids=["mid_ramp", "mid_ramp_after_a_bedtime_off", "before_the_ramp_after_a_bedtime_off"],
)
@_HOW
def test_a_gap_with_nobody_touching_the_light_leaves_the_wake_running(house_config, how, at, bedtime_off):
    house = _in_a_sensor_wake(house_config, at, bedtime_off=bedtime_off)
    _wake_gap(house, how)
    house.run(_at(3, 6, 45))
    assert house.levels[BED] > 0 and BED not in house.brain.state.overrides


@pytest.mark.parametrize("by", ["hand", "scene"])
def test_a_walk_in_before_the_light_is_read_gives_back_the_wake_switch_off_and_its_mark(house_config, by):
    make = _off_in_a_sensor_wake if by == "hand" else _scene_off_in_a_sensor_wake
    house = make(house_config)
    hold = house.brain.state.overrides[BED]
    _set_alarm(house, 7, 30)  # no wake session is open now, so the walk-in restores (in one, it gets the wake level)
    house.step(SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(minutes=1)
    assert BED not in house.brain.state.overrides
    house.step(LinkDownEvent())
    house.step(SensorEvent(EPP, occupancy=True, pir=True))  # nothing is read yet
    assert house.brain.state.overrides[BED] == replace(hold, left_at=0)
    saved = PersistedState.from_dict(house.brain.state.to_dict()).overrides[BED]
    assert saved == replace(hold, left_at=0)
    house.step(SensorEvent(EPP, occupancy=False, pir=False))  # gone again, still unread: the copy keeps both
    house.wait(minutes=1)
    snapshot = _room(house).snapshot
    assert snapshot.overrides[BED] == hold and snapshot.levels[BED] == 0
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    house.step(AutomationEvent(True), SnapEvent(house._reports()))
    house.wait(seconds=40)
    assert house.brain.state.overrides[BED] == hold  # read now, so no left-at level stays on it
    house.run(_at(3, 7, 20))
    _assert_still_off(house, hold)


# -- wake mark for a switch-off read after a gap uses the last heard-on evidence (spec 4.3) --------------------------


def _start_gap(house: House, how: str) -> None:
    if how == "link_drop":
        house.step(LinkDownEvent())
    elif how == "automation_off_on":
        house.step(AutomationEvent(False))


def _end_gap(house: House, how: str, *, extra_events=(), snap=None) -> None:
    reports = snap if snap is not None else house._reports()
    if how == "restart":
        saved = PersistedState.from_dict(house.brain.state.to_dict())
        house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
        house.step(
            PhoneEvent("p", True), *sensor_baseline("bar_epp"), *sensor_baseline("laundry_ep1"),
            sensor_link(EPP), SensorEvent(EPP, occupancy=True, pir=False), *extra_events, SnapEvent(reports),
        )
    else:
        house.step(*extra_events, AutomationEvent(True), SnapEvent(reports))


def _gap_with_off(house: House, how: str, *, read_at: datetime | None = None, extra_events=()) -> None:
    _start_gap(house, how)
    house.levels[BED] = 0
    if read_at is not None:
        house.now = read_at
    _end_gap(house, how, extra_events=extra_events)
    house.wait(minutes=2)


def _assert_not_wake_hand(house: House, how: str) -> None:
    """Assert the gap-read switch-off was saved as plain `hand` (either still held, or already cleared by the wake)."""
    ov = house.brain.state.overrides.get(BED)
    if ov is not None:
        assert ov.is_off and ov.kind == "hand"
    else:
        cleared = _room(house).wake_cleared_holds.get(BED)
        assert cleared is not None and cleared.is_off and cleared.kind == "hand"


@_HOW
def test_a_bedtime_switch_off_read_during_the_wake_ramps_after_a_moved_alarm(house_config, how):
    house = House(house_config, _at(2, 22))
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    _set_alarm(house, 6, 45)
    house.wait(minutes=5)
    assert house.levels[BED] > 0 and BED not in house.brain.state.last_on_wake_day
    _gap_with_off(house, how, read_at=_at(3, 6, 20))
    _assert_not_wake_hand(house, how)
    _set_alarm(house, 8, 0)
    house.run(_at(3, 7, 55))
    assert house.levels[BED] >= 13 and BED not in house.brain.state.overrides


@_HOW
def test_an_off_after_being_heard_on_before_the_ramp_ramps_after_a_moved_alarm(house_config, how):
    house = House(house_config, _at(2, 22))
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    _set_alarm(house, 6, 45)
    house.run(_at(3, 6, 10))
    assert house.levels[BED] > 0 and BED not in house.brain.state.last_on_wake_day
    _gap_with_off(house, how, read_at=_at(3, 6, 20))
    _assert_not_wake_hand(house, how)
    _set_alarm(house, 8, 0)
    house.run(_at(3, 7, 55))
    assert house.levels[BED] >= 13 and BED not in house.brain.state.overrides


@pytest.mark.parametrize("how", ["restart", "link_drop", "automation_off_on"])
def test_heard_on_in_wake_then_off_in_gap_stays_off_after_alarm_moves(house_config, how):
    house = _in_a_sensor_wake(house_config, _at(3, 6, 25))
    assert house.levels[BED] > 0 and house.brain.state.last_on_wake_day[BED] == "2026-12-03"
    house.wait(seconds=10)
    _gap_with_off(house, how)
    hold = house.brain.state.overrides[BED]
    assert hold.is_off and hold.kind == "wake_hand"
    _alarm_moves_and_it_stays_off(house, hold)


@_HOW
def test_light_above_ramp_heard_on_in_wake_stays_off_after_gap_and_moved_alarm(house_config, how):
    house = House(house_config, _at(2, 22))
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    _set_alarm(house, 6, 45)
    house.run(_at(3, 6, 25))
    # The bedroom curve (10) is already above the ramp level at 06:25 (5): no hand hold and no wake command sent.
    assert house.levels[BED] == 10 and BED not in house.brain.state.overrides
    assert house.brain.state.last_level_cmds[BED].transition_type != "wake"
    assert house.brain.state.last_on_wake_day[BED] == "2026-12-03"
    house.wait(seconds=10)
    _gap_with_off(house, how)
    hold = house.brain.state.overrides[BED]
    assert hold.is_off and hold.kind == "wake_hand"
    _alarm_moves_and_it_stays_off(house, hold)


def test_a_periodic_read_mid_fade_saves_the_wake_on_evidence(house_config):
    house = House(house_config, _at(2, 22))
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    _set_alarm(house, 6, 45)
    house.run(_at(3, 6, 15))
    # Clear any earlier mark so only the mid-fade periodic SNAP (early return path) can save it.
    house.brain.state.last_on_wake_day.pop(BED, None)
    assert BED not in house.brain.state.last_on_wake_day
    last = house.brain.state.last_level_cmds[BED]
    house.brain.state.last_level_cmds[BED] = replace(
        last, start_level=0.0, target=15, sent_time=house.now, fade_end=house.now + timedelta(seconds=60),
    )
    house.now += timedelta(seconds=10)
    house.levels[BED] = 5
    house.step(SnapEvent(house._reports(), reconcile=False))
    assert house.brain.state.last_on_wake_day[BED] == "2026-12-03"


def test_a_reconcile_snap_on_during_wake_saves_the_wake_on_evidence(house_config):
    house = House(house_config, _at(2, 22))
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    _set_alarm(house, 6, 45)
    house.run(_at(3, 6, 10))
    assert BED not in house.brain.state.last_on_wake_day
    _start_gap(house, "link_drop")
    house.now = _at(3, 6, 20)
    _end_gap(house, "link_drop")  # still on at 06:20 during the wake
    assert house.brain.state.last_on_wake_day[BED] == "2026-12-03"
    _gap_with_off(house, "link_drop", read_at=_at(3, 6, 25))
    hold = house.brain.state.overrides[BED]
    assert hold.is_off and hold.kind == "wake_hand"
    _alarm_moves_and_it_stays_off(house, hold)


def test_an_on_hold_from_before_the_wake_switched_off_in_a_link_drop_ramps(house_config):
    house = House(house_config, _at(2, 22))
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    _set_alarm(house, 6, 45)
    house.run(_at(3, 6, 10))
    house.hand(BED, 20)
    assert not house.brain.state.overrides[BED].is_off and BED not in house.brain.state.last_on_wake_day
    _gap_with_off(house, "link_drop", read_at=_at(3, 6, 20))
    _assert_not_wake_hand(house, "link_drop")
    _set_alarm(house, 8, 0)
    house.run(_at(3, 7, 55))
    assert house.levels[BED] >= 13 and BED not in house.brain.state.overrides


@_HOW
def test_heard_on_with_no_alarm_then_alarm_set_before_gap_read_is_plain_hand(house_config, how):
    house = House(house_config, _at(2, 22))
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    house.step(PhoneAlarmEvent(None, None, house.now))
    house.run(_at(3, 6, 16))
    assert house.levels[BED] > 0 and BED not in house.brain.state.last_on_wake_day
    _gap_with_off(
        house, how, read_at=_at(3, 6, 20),
        extra_events=(PhoneAlarmEvent(_at(3, 6, 45), _CLOCK, _at(3, 6, 20)),),
    )
    _assert_not_wake_hand(house, how)
    _set_alarm(house, 8, 0)
    house.run(_at(3, 7, 55))
    assert house.levels[BED] >= 13 and BED not in house.brain.state.overrides


def test_a_pre_snapshot_off_report_uses_last_on_evidence(house_config):
    house = House(house_config, _at(2, 22))
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    _set_alarm(house, 6, 45)
    house.run(_at(3, 6, 10))
    assert house.levels[BED] > 0 and BED not in house.brain.state.last_on_wake_day
    house.step(LinkDownEvent())
    house.now = _at(3, 6, 20)
    house.levels[BED] = 0
    # Light report arrives after LinkDownEvent and before the reconcile SNAP.
    house.step(LightReportEvent(house._report(BED)))
    _assert_not_wake_hand(house, "link_drop")
    # Same path with a LIFX light heard on before the wake (uses PendingLifxReport.from_gap via adopt_lifx_timeouts).
    house = House(house_config, _at(2, 22))
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    _set_alarm(house, 6, 45)
    house.run(_at(3, 6, 10))
    assert house.levels[BED] > 0 and BED not in house.brain.state.last_on_wake_day
    house.step(LinkDownEvent())
    house.now = _at(3, 6, 20)
    house.levels[BED] = 0
    house.step(LightReportEvent(house._report(BED, lifx=True)))
    house.now += timedelta(seconds=3)
    house.step()
    _assert_not_wake_hand(house, "link_drop")
    # Pre-snapshot on report with no last_level_cmds still saves wake-on evidence.
    house = House(house_config, _at(2, 22))
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    _set_alarm(house, 6, 45)
    house.run(_at(3, 6, 20))
    house.brain.state.last_level_cmds.pop(BED, None)
    house.brain.state.last_on_wake_day.pop(BED, None)
    house.step(LinkDownEvent())
    house.now += timedelta(seconds=5)
    house.levels[BED] = 10
    house.step(LightReportEvent(house._report(BED)))
    assert house.brain.state.last_on_wake_day[BED] == "2026-12-03"


def test_a_bedtime_off_read_during_fallback_wake_is_plain_hand_and_lets_it_ramp(house_config):
    house = House(house_config, _at(2, 19))
    _set_alarm(house, 6, 45)
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    house.wait(minutes=5)
    assert house.levels[BED] > 0 and BED not in house.brain.state.last_on_wake_day
    house.step(SensorLostEvent(EPP))
    house.step(LinkDownEvent())
    house.levels[BED] = 0
    house.now = _at(3, 6, 20)
    house.step(AutomationEvent(True))
    house.wait(minutes=1)
    assert _room(house).occupancy == "wake"
    house.step(SnapEvent(house._reports()))
    house.wait(minutes=1)
    # Made before the wake, however late it is read (W1): set aside as at the ramp start, and the ramp goes on.
    assert BED not in house.brain.state.overrides and house.levels[BED] > 0
    assert _room(house).wake_cleared_holds[BED].kind == "hand"
    _set_alarm(house, 8, 0)
    house.run(_at(3, 7, 55))
    assert house.levels[BED] >= 13 and BED not in house.brain.state.overrides


def test_an_on_report_outside_wake_clears_earlier_wake_evidence(house_config):
    house = _in_a_sensor_wake(house_config, _at(3, 6, 25))
    assert house.brain.state.last_on_wake_day[BED] == "2026-12-03"
    _set_alarm(house, 8, 0)
    house.wait(seconds=10)
    house.levels[BED] = 20
    house.step(LightReportEvent(house._report(BED)))
    assert BED not in house.brain.state.last_on_wake_day
    _gap_with_off(house, "link_drop", read_at=_at(3, 7, 35))
    _assert_not_wake_hand(house, "link_drop")
    _set_alarm(house, 8, 5)
    house.run(_at(3, 8, 0))
    assert house.levels[BED] >= 13 and BED not in house.brain.state.overrides


@_HOW
def test_a_second_gap_follows_the_last_on_evidence(house_config, how):
    # Heard on in wake, still on after gap 1, off in gap 2 -> wake_hand.
    house = _in_a_sensor_wake(house_config, _at(3, 6, 25))
    _start_gap(house, how)
    house.wait(seconds=10)
    _end_gap(house, how)
    assert house.brain.state.last_on_wake_day[BED] == "2026-12-03"
    house.wait(seconds=10)
    _gap_with_off(house, how)
    hold = house.brain.state.overrides[BED]
    assert hold.is_off and hold.kind == "wake_hand"
    _alarm_moves_and_it_stays_off(house, hold)

    # Heard on before wake, off in gap 1 -> hand, still not wake_hand after gap 2.
    house = House(house_config, _at(2, 22))
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    _set_alarm(house, 6, 45)
    house.run(_at(3, 6, 10))
    _gap_with_off(house, how, read_at=_at(3, 6, 20))
    _assert_not_wake_hand(house, how)
    _start_gap(house, how)
    house.wait(seconds=10)
    _end_gap(house, how)
    house.wait(minutes=2)
    _assert_not_wake_hand(house, how)
    _set_alarm(house, 8, 0)
    house.run(_at(3, 7, 55))
    assert house.levels[BED] >= 13 and BED not in house.brain.state.overrides


def test_yesterdays_last_on_wake_day_does_not_mark_todays_off(house_config):
    house = House(house_config, _at(2, 22))
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    _set_alarm(house, 6, 45)
    house.run(_at(3, 6, 10))
    house.brain.state.last_on_wake_day[BED] = "2026-12-02"
    _gap_with_off(house, "restart", read_at=_at(3, 6, 20))
    _assert_not_wake_hand(house, "restart")


@_HOW
def test_an_old_state_file_without_last_on_wake_day_loads_as_plain_hand(house_config, how):
    house = _in_a_sensor_wake(house_config, _at(3, 6, 25))
    raw = house.brain.state.to_dict()
    raw.pop("last_on_wake_day", None)
    loaded = PersistedState.from_dict(raw)
    assert loaded.last_on_wake_day == {}
    house.brain.state.last_on_wake_day.clear()
    _gap_with_off(house, how)
    _assert_not_wake_hand(house, how)
    _set_alarm(house, 8, 0)
    house.run(_at(3, 7, 55))
    assert house.levels[BED] >= 13 and BED not in house.brain.state.overrides


def test_last_on_wake_day_is_saved_at_once_and_lost_write_reads_as_hand(house_config, tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    house = House(house_config, _at(2, 22))
    house.brain.state_path = path
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    _set_alarm(house, 6, 45)
    house.run(_at(3, 6, 16))
    house.brain.state.last_on_wake_day.pop(BED, None)
    house.brain.save()
    house.brain._last_save_marks = house.brain._save_marks()
    assert BED not in load_state(path).last_on_wake_day
    # Force an immediate save baseline right before the wake-on report so only _save_marks can flush within 5 s.
    house.brain._last_save_check = house.now
    house.now += timedelta(seconds=5)
    house.step(LightReportEvent(house._report(BED)))
    assert load_state(path).last_on_wake_day[BED] == "2026-12-03"

    # Simulate a failed state write before restart: disk lacks the new evidence, alert fires, gap off is plain `hand`.
    path2 = tmp_path / "state2.json"
    house2 = House(house_config, _at(2, 22))
    house2.brain.state_path = path2
    house2.step(SensorEvent(EPP, occupancy=True, pir=True))
    _set_alarm(house2, 6, 45)
    house2.run(_at(3, 6, 14))
    old_disk = PersistedState.from_dict(load_state(path2).to_dict())

    def boom(_path, _state):
        raise OSError("disk full")

    monkeypatch.setattr("dls.brain.save_state", boom)
    house2.run(_at(3, 6, 16))
    assert any("state file write failed" in a for a in house2.brain.alerts)
    assert BED not in old_disk.last_on_wake_day
    house2.brain = Brain(house2.brain.config, state=old_disk, restarted_at=house2.now)
    house2.levels[BED] = 0
    house2.step(
        PhoneEvent("p", True), *sensor_baseline("bar_epp"), *sensor_baseline("laundry_ep1"),
        sensor_link(EPP), SensorEvent(EPP, occupancy=True, pir=False), SnapEvent(house2._reports()),
    )
    house2.wait(minutes=2)
    _assert_not_wake_hand(house2, "restart")


def test_stale_on_report_does_not_overwrite_wake_evidence(house_config):
    house = _in_a_sensor_wake(house_config, _at(3, 6, 25))
    assert house.brain.state.last_on_wake_day[BED] == "2026-12-03"
    stale = replace(house._report(BED), level=20, reported_at=_at(3, 6, 10))
    _start_gap(house, "link_drop")
    house.now = _at(3, 6, 26)
    house.step(AutomationEvent(True), SnapEvent([stale]))
    assert house.brain.state.last_on_wake_day[BED] == "2026-12-03"
    stale_after = replace(house._report(BED), level=20, reported_at=_at(3, 6, 10))
    house.step(LightReportEvent(stale_after))
    assert house.brain.state.last_on_wake_day[BED] == "2026-12-03"


def test_last_on_wake_day_prunes_unowned_lights():
    state = PersistedState(last_on_wake_day={337: "2026-12-03", 999: "2026-12-03"})
    state.prune_unowned({"upstairs"}, {337})
    assert state.last_on_wake_day == {337: "2026-12-03"}


# -- Row B guard (spec 4.3): normal release after occupancy clears wake_hand -----------------------------------------


def test_wake_hand_off_cleared_by_normal_release_relights_on_walk_in(house_config):
    """Guard for spec 4.3: a release after the room was occupied is a normal vacancy and clears wake_hand."""
    house = House(house_config, _at(3, 6, 10))
    house.step(AutomationEvent(True))
    _set_alarm(house, 6, 45)
    house.run(_at(3, 6, 14))
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    house.run(_at(3, 6, 30))
    assert house.levels[BED] == 10
    house.hand(BED, 0)
    assert house.brain.state.overrides[BED].kind == "wake_hand"
    house.step(SensorEvent(EPP, occupancy=False, pir=False))
    house.run(_at(3, 6, 38))
    assert _room(house).occupancy == "vacant" and BED not in house.brain.state.overrides
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    house.run(_at(3, 6, 40))
    assert house.levels[BED] == 13 and BED not in house.brain.state.overrides


# -- Row A: switch-off during fallback outside hours, and arrival timeout while the sensor is down -------------------


@pytest.mark.parametrize("restart", [False, True], ids=["no_restart", "restart"])
def test_a_switch_off_in_fallback_outside_hours_with_no_earlier_hold_stays_off(house_config, restart):
    house = House(house_config, _at(2, 23, 0))  # upstairs hours end at 22:30
    house.step(AutomationEvent(True), SensorLostEvent(EPP))
    house.wait(minutes=4)
    assert house.brain.occupancy.core.mode("upstairs") == "fallback"
    assert _room(house).occupancy == "vacant" and BED not in house.brain.state.overrides
    house.hand(BED, 50)
    house.hand(BED, 0)
    assert house.brain.state.overrides[BED].is_off
    if restart:
        _restart(house, occupancy=None)
        house.wait(minutes=4)
        assert house.brain.occupancy.core.mode("upstairs") == "fallback"
    _sensor_back(house, occupancy=True)
    _still_held_after_a_pir_rise(house)


def test_a_switch_off_in_fallback_outside_hours_clears_when_sensor_returns_empty(house_config):
    house = House(house_config, _at(2, 23, 0))
    house.step(AutomationEvent(True), SensorLostEvent(EPP))
    house.wait(minutes=4)
    house.hand(BED, 50)
    house.hand(BED, 0)
    assert house.brain.state.overrides[BED].is_off
    _sensor_back(house, occupancy=False)
    assert BED not in house.brain.state.overrides
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    house.wait(minutes=1)
    assert house.levels[BED] > 0


def test_a_hand_on_after_a_switch_off_in_fallback_outside_hours_wins(house_config):
    house = House(house_config, _at(2, 23, 0))
    house.step(AutomationEvent(True), SensorLostEvent(EPP))
    house.wait(minutes=4)
    house.hand(BED, 50)
    house.hand(BED, 0)
    assert house.brain.state.overrides[BED].is_off
    house.hand(BED, 40)
    ov = house.brain.state.overrides[BED]
    assert not ov.is_off and ov.level == 40 and house.levels[BED] == 40


def test_a_switch_off_in_fallback_during_wake_while_away_is_wake_hand(house_config):
    house = House(house_config, _at(2, 22))
    _set_alarm(house, 6, 45)
    house.step(SensorLostEvent(EPP), PhoneEvent("p", False))
    house.run(_at(3, 6, 30))
    assert house.brain.occupancy.core.mode("upstairs") == "fallback"
    assert _room(house).occupancy == "vacant"
    house.hand(BED, 50)
    house.hand(BED, 0)
    ov = house.brain.state.overrides[BED]
    assert ov.is_off and ov.kind == "wake_hand"
    _sensor_back(house, occupancy=False)
    house.wait(minutes=2)
    house.step(PhoneEvent("p", True))
    house.wait(minutes=2)
    _sleeper_seen(house)
    _assert_still_off(house, ov)


def test_a_switch_off_in_fallback_outside_hours_via_gap_is_recorded(house_config):
    house = House(house_config, _at(2, 23, 0))
    house.step(AutomationEvent(True), SensorLostEvent(EPP))
    house.wait(minutes=4)
    house.hand(BED, 50)
    _start_gap(house, "link_drop")
    house.wait(seconds=30)
    house.levels[BED] = 0
    house.step(AutomationEvent(True), SnapEvent(house._reports()))
    assert house.brain.state.overrides[BED].is_off
    _sensor_back(house, occupancy=True)
    _still_held_after_a_pir_rise(house)


def test_a_switch_off_in_fallback_outside_hours_survives_away(house_config):
    house = House(house_config, _at(2, 23, 0))
    house.step(AutomationEvent(True), SensorLostEvent(EPP))
    house.wait(minutes=4)
    house.hand(BED, 50)
    house.hand(BED, 0)
    house.step(PhoneEvent("p", False))
    house.wait(minutes=10)
    assert not house.brain.state.house.home
    assert house.brain.state.overrides[BED].is_off
    _sensor_back(house, occupancy=True)
    _still_held_after_a_pir_rise(house)


def test_a_switch_off_in_a_normal_vacant_sensor_room_is_still_not_recorded(house_config):
    house = House(house_config, _at(2, 23, 0))
    house.step(AutomationEvent(True), SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(minutes=1)
    house.hand(BED, 50)
    house.hand(BED, 0)
    assert BED not in house.brain.state.overrides


def _living_arrival_hand_off(config, *, robot: bool = False) -> House:
    if robot:
        living = replace(config.rooms["living_room"], robot=config.rooms["laundry"].robot)
        config = replace(config, rooms={**config.rooms, "living_room": living})
    house = House(config, _at(2, 19, 0))
    house.step(AutomationEvent(True), PhoneEvent("p", False))
    house.wait(minutes=10)
    assert not house.brain.state.house.home
    house.step(PhoneEvent("p", True))
    house.wait(seconds=10)
    assert house.brain.state.rooms["living_room"].occupancy == "people"
    assert house.brain.state.rooms["living_room"].arrival_end_time is not None
    assert house.levels[TV] > 0
    house.hand(TV, 0)
    house.hand(333, 70)  # hand-on beside hand-off
    assert house.brain.state.overrides[TV].is_off
    house.wait(minutes=18)
    if robot:
        house.brain.state.rooms["living_room"].robot_present = True
    house.step(SensorLostEvent("bar_epp"))
    house.wait(minutes=2, seconds=30)  # arrival_timeout fires while sensor down < 3 min
    return house


@pytest.mark.parametrize("restart", [False, True], ids=["no_restart", "restart"])
@pytest.mark.parametrize("after_return_wait", [20, 200], ids=["in_grace", "past_grace"])
def test_arrival_timeout_while_sensor_down_keeps_hand_off_hold(house_config, restart, after_return_wait):
    house = _living_arrival_hand_off(house_config)
    assert house.brain.state.rooms["living_room"].occupancy == "vacant"
    assert house.brain.state.overrides[TV].is_off
    assert 333 not in house.brain.state.overrides
    if restart:
        saved = PersistedState.from_dict(house.brain.state.to_dict())
        house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
        house.step(
            PhoneEvent("p", True), *sensor_baseline(EPP), *sensor_baseline("laundry_ep1"),
            SnapEvent(house._reports()),
        )
    house.wait(seconds=after_return_wait)
    house.step(sensor_link("bar_epp"), SensorEvent("bar_epp", occupancy=True, pir=False))
    house.wait(seconds=10)
    house.step(SensorEvent("bar_epp", pir=True))
    house.wait(minutes=1)
    assert house.levels[TV] == 0 and house.brain.state.overrides[TV].is_off


def test_arrival_timeout_while_sensor_down_with_robot_keeps_hand_off_hold(house_config):
    house = _living_arrival_hand_off(house_config, robot=True)
    assert house.brain.state.rooms["living_room"].occupancy == "robot"
    assert house.brain.state.overrides[TV].is_off
    assert 333 not in house.brain.state.overrides
    house.wait(seconds=200)
    house.step(sensor_link("bar_epp"), SensorEvent("bar_epp", occupancy=True, pir=False))
    house.wait(seconds=10)
    house.step(SensorEvent("bar_epp", pir=True))
    house.wait(minutes=1)
    assert house.levels[TV] == 0 and house.brain.state.overrides[TV].is_off


def test_arrival_timeout_while_sensor_down_ends_hold_when_sensor_returns_empty(house_config):
    house = _living_arrival_hand_off(house_config)
    assert house.brain.state.overrides[TV].is_off
    house.wait(seconds=20)
    house.step(sensor_link("bar_epp"), SensorEvent("bar_epp", occupancy=False, pir=False))
    assert TV not in house.brain.state.overrides
    house.wait(minutes=4)  # past snapshot grace
    house.step(SensorEvent("bar_epp", occupancy=True, pir=True))
    house.wait(minutes=1)
    assert house.levels[TV] > 0


def test_arrival_timeout_with_sensor_up_and_empty_still_clears_hand_off_hold(house_config):
    house = House(house_config, _at(2, 19, 0))
    house.step(AutomationEvent(True), PhoneEvent("p", False))
    house.wait(minutes=10)
    house.step(PhoneEvent("p", True))
    house.wait(seconds=10)
    house.hand(TV, 0)
    house.step(SensorEvent("bar_epp", occupancy=False, pir=False))
    house.wait(minutes=21)
    assert house.brain.state.rooms["living_room"].occupancy == "vacant"
    assert TV not in house.brain.state.overrides


def test_hand_on_after_arrival_timeout_while_sensor_down_wins(house_config):
    house = _living_arrival_hand_off(house_config)
    assert house.brain.state.overrides[TV].is_off
    house.hand(TV, 45)
    ov = house.brain.state.overrides[TV]
    assert not ov.is_off and ov.level == 45 and house.levels[TV] == 45


# -- Hand switch-off while a room cannot say it is empty (grace, pre-report, unread-light wait) ---------------------


def test_switch_off_in_sensor_drop_grace_stays_off_through_fallback(house_config):
    house = House(house_config, _at(2, 20, 0))
    house.step(AutomationEvent(True), SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(seconds=10)
    assert _room(house).occupancy == "vacant" and BED not in house.brain.state.overrides
    house.step(SensorLostEvent(EPP))
    house.wait(seconds=30)
    house.hand(BED, 50)
    house.hand(BED, 0)
    assert house.brain.state.overrides[BED].is_off
    house.wait(minutes=4)  # past 3 min drop grace into fallback inside hours
    assert house.brain.occupancy.core.mode("upstairs") == "fallback"
    assert house.levels[BED] == 0 and house.brain.state.overrides[BED].is_off
    _sensor_back(house, occupancy=True)
    _still_held_after_a_pir_rise(house)


def test_switch_off_in_sensor_drop_grace_survives_restart(house_config):
    house = House(house_config, _at(2, 20, 0))
    house.step(AutomationEvent(True), SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(seconds=10)
    house.step(SensorLostEvent(EPP))
    house.wait(seconds=30)
    house.hand(BED, 50)
    house.hand(BED, 0)
    assert house.brain.state.overrides[BED].is_off
    _restart(house, occupancy=None)
    house.wait(minutes=4)
    assert house.brain.occupancy.core.mode("upstairs") == "fallback"
    assert house.levels[BED] == 0 and house.brain.state.overrides[BED].is_off
    _sensor_back(house, occupancy=True)
    _still_held_after_a_pir_rise(house)


def test_switch_off_in_sensor_drop_grace_ends_when_sensor_returns_empty(house_config):
    house = House(house_config, _at(2, 20, 0))
    house.step(AutomationEvent(True), SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(seconds=10)
    house.step(SensorLostEvent(EPP))
    house.wait(seconds=30)
    house.hand(BED, 50)
    house.hand(BED, 0)
    assert house.brain.state.overrides[BED].is_off
    house.wait(seconds=30)  # still under 3 min grace
    _sensor_back(house, occupancy=False)
    assert BED not in house.brain.state.overrides
    assert "upstairs" not in house.brain.volatile.kept_holds
    house.wait(minutes=4)  # past snapshot grace
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    house.wait(minutes=1)
    assert house.levels[BED] > 0


def test_hand_on_after_switch_off_in_sensor_drop_grace_wins(house_config):
    house = House(house_config, _at(2, 20, 0))
    house.step(AutomationEvent(True), SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(seconds=10)
    house.step(SensorLostEvent(EPP))
    house.wait(seconds=30)
    house.hand(BED, 50)
    house.hand(BED, 0)
    assert house.brain.state.overrides[BED].is_off
    house.hand(BED, 40)
    ov = house.brain.state.overrides[BED]
    assert not ov.is_off and ov.level == 40 and house.levels[BED] == 40


def test_switch_off_in_sensor_drop_grace_via_link_drop_stays_off(house_config):
    house = House(house_config, _at(2, 20, 0))
    house.step(AutomationEvent(True), SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(seconds=10)
    house.step(SensorLostEvent(EPP))
    house.wait(seconds=30)
    house.hand(BED, 50)
    _start_gap(house, "link_drop")
    house.wait(seconds=20)
    house.levels[BED] = 0
    house.step(AutomationEvent(True), SnapEvent(house._reports()))
    assert house.brain.state.overrides[BED].is_off
    house.wait(minutes=4)
    assert house.levels[BED] == 0 and house.brain.state.overrides[BED].is_off
    _sensor_back(house, occupancy=False)
    assert BED not in house.brain.state.overrides
    assert "upstairs" not in house.brain.volatile.kept_holds


def test_switch_off_in_sensor_drop_grace_lifx_stays_off_and_clears_when_empty(house_config):
    house = House(house_config, _at(2, 20, 0))
    house.step(AutomationEvent(True), SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(seconds=10)
    house.step(SensorLostEvent(EPP))
    house.wait(seconds=30)
    house.hand(BED, 50, lifx=True)
    house.wait(seconds=3)
    house.hand(BED, 0, lifx=True)
    house.wait(seconds=3)
    assert house.brain.state.overrides[BED].is_off
    _sensor_back(house, occupancy=False)
    assert BED not in house.brain.state.overrides
    assert "upstairs" not in house.brain.volatile.kept_holds


@pytest.mark.parametrize("sensor_then", ["present", "empty"])
def test_switch_off_before_sensor_first_report_stays_off_until_empty(house_config, sensor_then):
    """Restart while the bedroom sensor has not reported its baseline yet: a hand off after a hand on stays off
    until an up sensor reports nobody."""
    house = House(house_config, _at(2, 20, 0))
    house.step(AutomationEvent(True), SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(seconds=10)
    saved = PersistedState.from_dict(house.brain.state.to_dict())
    house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
    # Sensor link is up, occupancy/pir have NOT reported yet; SNAP arrives with BED=0.
    house.step(
        AutomationEvent(True), PhoneEvent("p", True),
        *sensor_baseline("bar_epp"), *sensor_baseline("laundry_ep1"),
        sensor_link(EPP),
        SnapEvent(house._reports()),
    )
    house.wait(seconds=35)  # past 30 s sensor reread window; room starts with sensor still UNSEEN (holding=True)
    assert house.brain.occupancy.core.holding("upstairs")
    assert house.brain.occupancy.core.sensor_down(EPP)
    house.hand(BED, 50)
    house.hand(BED, 0)
    assert house.brain.state.overrides[BED].is_off
    if sensor_then == "present":
        house.step(SensorEvent(EPP, occupancy=True, pir=False))
        house.wait(minutes=1)
        _still_held_after_a_pir_rise(house)
    else:
        house.step(SensorEvent(EPP, occupancy=False, pir=False))
        assert BED not in house.brain.state.overrides
        assert "upstairs" not in house.brain.volatile.kept_holds
        house.wait(minutes=4)
        house.step(SensorEvent(EPP, occupancy=True, pir=True))
        house.wait(minutes=1)
        assert house.levels[BED] > 0


@pytest.mark.parametrize("sensor_then", ["present", "empty"])
def test_switch_off_from_saved_off_hold_during_reread_window(house_config, sensor_then):
    """During the 30 s sensor reread window, before the room starts or its sensor reports, a saved hand-off hold
    remains held across an on-then-off report until a sensor says nobody."""
    house = _off_in_bed(house_config, _at(2, 20, 0))
    saved = PersistedState.from_dict(house.brain.state.to_dict())
    house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
    house.step(
        AutomationEvent(True), PhoneEvent("p", True),
        *sensor_baseline("bar_epp"), *sensor_baseline("laundry_ep1"),
        sensor_link(EPP),
        SnapEvent(house._reports()),
    )
    assert "upstairs" in house.brain.volatile.rooms_awaiting_sensor_reread
    assert house.brain.occupancy.cannot_say_empty("upstairs")
    house.hand(BED, 50)
    house.hand(BED, 0)
    if sensor_then == "present":
        house.step(SensorEvent(EPP, occupancy=True, pir=False))
        house.wait(seconds=10)
        assert house.brain.state.overrides[BED].is_off
        _still_held_after_a_pir_rise(house)
    else:
        house.step(SensorEvent(EPP, occupancy=False, pir=False))
        assert BED not in house.brain.state.overrides
        assert "upstairs" not in house.brain.volatile.kept_holds


def test_switch_off_in_sensor_drop_grace_in_room_without_hours(house_config):
    """A hand: full sensor room with no fallback hours keeps a hand-off made during drop grace until empty."""
    room = house_config.rooms["upstairs"]
    cfg = replace(house_config, rooms={**house_config.rooms, "upstairs": replace(room, hours=None)})
    house = House(cfg, _at(2, 20, 0))
    house.step(AutomationEvent(True), SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(seconds=10)
    house.step(SensorLostEvent(EPP))
    house.wait(seconds=30)
    house.hand(BED, 50)
    house.hand(BED, 0)
    assert house.brain.state.overrides[BED].is_off
    house.wait(minutes=4)
    assert house.brain.occupancy.core.mode("upstairs") == "fallback"
    assert house.levels[BED] == 0 and house.brain.state.overrides[BED].is_off
    _sensor_back(house, occupancy=False)
    assert BED not in house.brain.state.overrides
    assert "upstairs" not in house.brain.volatile.kept_holds


def test_apply_hand_change_without_predicate_fails_safe(house_config):
    """If VolatileState.cannot_say_empty is unset, a vacant sensor-room off is kept rather than silently dropped."""
    from dls.feedback import apply_hand_change
    from dls.state import VolatileState

    state = PersistedState()
    state.rooms["upstairs"] = Brain(house_config).state.rooms["upstairs"]
    volatile = VolatileState()
    now = _at(2, 20, 0)
    apply_hand_change(house_config.lights_by_id[BED], 0, now, house_config, state, volatile)
    assert state.overrides[BED].is_off
    assert "upstairs" in volatile.kept_holds


def test_switch_off_with_sensor_unknown_stays_off_and_clears_when_empty(house_config):
    """A sensor whose declared entities read unknown (before fallback) cannot say the room is empty."""
    house = House(house_config, _at(2, 20, 0))
    house.step(AutomationEvent(True), SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(seconds=10)
    house.step(SensorUnknownEvent(EPP, ("occupancy", "pir")))
    house.wait(seconds=30)
    house.hand(BED, 50)
    house.hand(BED, 0)
    assert house.brain.state.overrides[BED].is_off
    house.step(SensorEvent(EPP, occupancy=False, pir=False))
    assert BED not in house.brain.state.overrides
    assert "upstairs" not in house.brain.volatile.kept_holds


def test_switch_off_in_sensor_drop_grace_with_same_step_empty_is_discarded(house_config):
    """If the sensor reports empty before the off in the same step, the room can say it is empty and discards it."""
    house = House(house_config, _at(2, 20, 0))
    house.step(AutomationEvent(True), SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(seconds=10)
    house.step(SensorLostEvent(EPP))
    house.wait(seconds=30)
    house.hand(BED, 50)
    house.levels[BED] = 0
    house.step(
        sensor_link(EPP), SensorEvent(EPP, occupancy=False, pir=False),
        LightReportEvent(house._report(BED)),
    )
    assert BED not in house.brain.state.overrides
    assert "upstairs" not in house.brain.volatile.kept_holds


def test_cannot_say_empty_true_for_two_sensor_room_waiting_on_second_sensor(house_config):
    """Even when one sensor already reports empty, an unstarted two-sensor room cannot say it is empty until its
    other sensor reports or the start-up ceiling marks it down."""
    room = house_config.rooms["upstairs"]
    two_sensor_cfg = replace(
        house_config,
        rooms={**house_config.rooms, "upstairs": replace(room, sensors=(EPP, "laundry_ep1"))},
    )
    house = House(two_sensor_cfg, _at(2, 20, 0))
    saved = PersistedState.from_dict(house.brain.state.to_dict())
    house.brain = Brain(two_sensor_cfg, state=saved, restarted_at=house.now)
    house.step(
        AutomationEvent(True), PhoneEvent("p", True),
        *sensor_baseline("bar_epp"), *sensor_baseline(EPP, occupied=False),
        SnapEvent(house._reports()),
    )
    assert "upstairs" in house.brain.volatile.rooms_awaiting_sensor_reread
    assert house.brain.occupancy.cannot_say_empty("upstairs")
    # Also check an assumed room is never treated as a sensor room that cannot say empty.
    assert not house.brain.occupancy.cannot_say_empty("foyer")


def _living_waiting_with_saved_off(config) -> House:
    """PR 159 repro setup: restart with saved hand off on TV (331), 335 unread, 331 & 333 at 0, bar_epp occupied
    with pir False, past the 30 s sensor reread window so living_room is in rooms_awaiting_lights."""
    house = House(config, _at(2, 18, 0))
    house.step(AutomationEvent(True), SensorEvent("bar_epp", occupancy=False, pir=False))
    house.wait(seconds=10)
    saved = PersistedState.from_dict(house.brain.state.to_dict())
    saved.rooms["living_room"].occupancy = "vacant"
    saved.overrides[TV] = OverrideRecord(level=0, is_off=True, kind="hand", set_time=house.now)
    house.levels[TV] = 0
    house.levels[333] = 0
    house.levels[335] = 0
    house.unread = {335}
    house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
    house.step(
        AutomationEvent(True), PhoneEvent("p", True),
        *sensor_baseline(EPP), *sensor_baseline("laundry_ep1"),
        sensor_link("bar_epp"), SensorEvent("bar_epp", occupancy=True, pir=False),
        SnapEvent(house._reports()),
    )
    house.wait(seconds=35)
    assert "living_room" in house.brain.volatile.rooms_awaiting_lights
    return house


@pytest.mark.parametrize("finish", ["pir_rise", "unread_reads_0", "sensor_empty"])
def test_switch_off_in_unread_light_wait_stays_off(house_config, finish):
    house = _living_waiting_with_saved_off(house_config)
    house.hand(TV, 60)
    house.hand(TV, 0)
    assert house.brain.state.overrides[TV].is_off
    if finish == "pir_rise":
        house.step(SensorEvent("bar_epp", pir=True))
        house.wait(minutes=1)
        assert house.levels[TV] == 0 and house.brain.state.overrides[TV].is_off
    elif finish == "unread_reads_0":
        house.unread.discard(335)
        house.step(LightReportEvent(house._report(335)))
        house.wait(seconds=10)
        assert house.brain.state.overrides[TV].is_off
        house.step(SensorEvent("bar_epp", pir=True))
        house.wait(minutes=1)
        assert house.levels[TV] == 0 and house.brain.state.overrides[TV].is_off
    else:
        house.step(SensorEvent("bar_epp", occupancy=False, pir=False))
        assert TV not in house.brain.state.overrides
        assert "living_room" not in house.brain.volatile.kept_holds


@pytest.mark.parametrize("finish", ["pir_rise", "unread_reads_0"])
def test_switch_off_in_unread_light_wait_survives_second_restart(house_config, finish):
    house = _living_waiting_with_saved_off(house_config)
    house.hand(TV, 60)
    house.hand(TV, 0)
    assert house.brain.state.rooms["living_room"].occupancy == "vacant"
    assert house.brain.state.overrides[TV].is_off
    # Restart again while still waiting for 335, with saved state vacant and the new hand-off hold saved.
    saved = PersistedState.from_dict(house.brain.state.to_dict())
    house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
    house.step(
        AutomationEvent(True), PhoneEvent("p", True),
        *sensor_baseline(EPP), *sensor_baseline("laundry_ep1"),
        sensor_link("bar_epp"), SensorEvent("bar_epp", occupancy=True, pir=False),
        SnapEvent(house._reports()),
    )
    house.wait(seconds=35)
    assert "living_room" in house.brain.volatile.rooms_awaiting_lights
    assert house.brain.state.overrides[TV].is_off
    if finish == "pir_rise":
        house.step(SensorEvent("bar_epp", pir=True))
        house.wait(minutes=1)
        assert house.levels[TV] == 0 and house.brain.state.overrides[TV].is_off
    else:
        house.unread.discard(335)
        house.step(LightReportEvent(house._report(335)))
        house.wait(seconds=10)
        assert house.brain.state.overrides[TV].is_off
        house.step(SensorEvent("bar_epp", pir=True))
        house.wait(minutes=1)
        assert house.levels[TV] == 0 and house.brain.state.overrides[TV].is_off


def test_switch_off_in_unread_light_wait_without_prior_override_stays_off(house_config):
    house = House(house_config, _at(2, 18, 0))
    house.step(AutomationEvent(True), SensorEvent("bar_epp", occupancy=False, pir=False))
    house.wait(seconds=10)
    saved = PersistedState.from_dict(house.brain.state.to_dict())
    saved.rooms["living_room"].occupancy = "vacant"
    house.levels[TV] = 0
    house.levels[333] = 0
    house.levels[335] = 0
    house.unread = {335}
    house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
    house.step(
        AutomationEvent(True), PhoneEvent("p", True),
        *sensor_baseline(EPP), *sensor_baseline("laundry_ep1"),
        sensor_link("bar_epp"), SensorEvent("bar_epp", occupancy=True, pir=False),
        SnapEvent(house._reports()),
    )
    house.wait(seconds=35)
    assert "living_room" in house.brain.volatile.rooms_awaiting_lights
    house.hand(TV, 60)
    house.hand(TV, 0)
    assert house.brain.state.overrides[TV].is_off
    house.step(SensorEvent("bar_epp", pir=True))
    house.wait(minutes=1)
    assert house.levels[TV] == 0 and house.brain.state.overrides[TV].is_off


def test_hand_on_after_switch_off_in_unread_light_wait_wins(house_config):
    house = _living_waiting_with_saved_off(house_config)
    house.hand(TV, 60)
    house.hand(TV, 0)
    assert house.brain.state.overrides[TV].is_off
    house.hand(TV, 35)
    ov = house.brain.state.overrides[TV]
    assert not ov.is_off and ov.level == 35 and house.levels[TV] == 35


def test_saved_state_loads_without_error_with_grace_off_hold(house_config):
    house = House(house_config, _at(2, 20, 0))
    house.step(AutomationEvent(True), SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(seconds=10)
    house.step(SensorLostEvent(EPP))
    house.wait(seconds=30)
    house.hand(BED, 50)
    house.hand(BED, 0)
    saved = PersistedState.from_dict(house.brain.state.to_dict())
    assert saved.overrides[BED].is_off


# -- a hand move before the room has started (30 s sensor reread wait) ------------------------------------------------


def _restart_waiting_for_sensor(house: House, *, sensor: str = EPP) -> None:
    """Restart with `sensor` connected but silent: its rooms have not started."""
    saved = PersistedState.from_dict(house.brain.state.to_dict())
    house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
    others = [s for s in ("bar_epp", "bedroom_epp", "laundry_ep1") if s != sensor]
    house.step(
        AutomationEvent(True), PhoneEvent("p", True), *[e for s in others for e in sensor_baseline(s)],
        sensor_link(sensor), SnapEvent(house._reports()),
    )


def _evening_in_bed(config) -> House:
    house = House(config, _at(2, 20, 0))
    house.step(AutomationEvent(True), SensorEvent(EPP, occupancy=True, pir=True))
    house.wait(seconds=90)
    assert house.levels[BED] > 0
    return house


def _empty_bedroom_evening(config) -> House:
    house = House(config, _at(2, 20, 0))
    house.step(AutomationEvent(True), SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(minutes=5)
    assert house.levels[BED] == 0
    return house


def _pir_rise(house: House) -> None:
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    house.wait(seconds=40)


@pytest.mark.parametrize("again", [False, True], ids=["one_restart", "second_restart"])
@pytest.mark.parametrize("lifx", [False, True], ids=["lutron", "lifx"])
@pytest.mark.parametrize("before", ["hand_on_hold", "off_then_on"])
def test_switch_off_before_the_room_starts_stays_off(house_config, before, lifx, again):
    if before == "hand_on_hold":
        house = _evening_in_bed(house_config)
        house.hand(BED, 50)
        _restart_waiting_for_sensor(house)
    else:
        house = _empty_bedroom_evening(house_config)
        _restart_waiting_for_sensor(house)
        house.hand(BED, 50, lifx=lifx)
    assert "upstairs" not in house.brain._started_rooms
    house.hand(BED, 0, lifx=lifx)
    house.wait(seconds=3)
    if again:
        _restart_waiting_for_sensor(house)
    house.step(SensorEvent(EPP, occupancy=True, pir=False))
    house.wait(seconds=40)
    _pir_rise(house)
    assert house.levels[BED] == 0 and house.brain.state.overrides[BED].is_off


@pytest.mark.parametrize("before", ["hand_on_hold", "off_then_on"])
def test_switch_off_before_the_room_starts_ends_when_the_sensor_reports_empty(house_config, before):
    if before == "hand_on_hold":
        house = _evening_in_bed(house_config)
        house.hand(BED, 50)
        _restart_waiting_for_sensor(house)
    else:
        house = _empty_bedroom_evening(house_config)
        _restart_waiting_for_sensor(house)
        house.hand(BED, 50)
    house.hand(BED, 0)
    house.step(SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(minutes=4)
    assert BED not in house.brain.state.overrides and "upstairs" not in house.brain.volatile.kept_holds
    _pir_rise(house)
    assert house.levels[BED] > 0


def test_switch_off_in_the_step_where_the_sensor_wait_runs_out_stays_off(house_config):
    house = _evening_in_bed(house_config)
    house.hand(BED, 50)
    _restart_waiting_for_sensor(house)
    house.wait(seconds=29)
    house.now += timedelta(seconds=1)
    house.levels[BED] = 0
    house.step(LightReportEvent(house._report(BED)))
    house.step(SensorEvent(EPP, occupancy=True, pir=False))
    house.wait(seconds=40)
    _pir_rise(house)
    assert house.levels[BED] == 0 and house.brain.state.overrides[BED].is_off


def test_hand_on_before_the_room_starts_keeps_its_level_until_the_room_empties(house_config):
    house = _empty_bedroom_evening(house_config)
    _restart_waiting_for_sensor(house)
    house.hand(BED, 60)
    house.step(SensorEvent(EPP, occupancy=True, pir=False))
    house.wait(seconds=40)
    ov = house.brain.state.overrides[BED]
    assert house.levels[BED] == 60 and (ov.kind, ov.level) == ("hand", 60)
    house.step(SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(minutes=3)
    assert house.levels[BED] == 0 and BED not in house.brain.state.overrides


def test_hand_on_before_the_room_starts_in_an_empty_room_fades_off(house_config):
    """The start-up rule: a room that starts empty fades what is lit."""
    house = _empty_bedroom_evening(house_config)
    _restart_waiting_for_sensor(house)
    house.hand(BED, 60)
    house.step(SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(minutes=3)
    assert house.levels[BED] == 0 and BED not in house.brain.state.overrides


def test_off_and_on_again_before_the_room_starts_does_not_leave_the_light_on(house_config):
    house = _evening_in_bed(house_config)
    _restart_waiting_for_sensor(house)
    house.hand(BED, 0)
    house.hand(BED, 40)
    house.step(SensorEvent(EPP, occupancy=True, pir=False))
    house.wait(seconds=40)
    assert house.levels[BED] == 40 and house.brain.state.overrides[BED].level == 40
    house.step(SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(minutes=3)
    assert house.levels[BED] == 0 and BED not in house.brain.state.overrides


def test_the_end_of_our_own_fade_before_the_room_starts_is_no_hand(house_config):
    house = _evening_in_bed(house_config)
    house.step(SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(seconds=30)
    cmd = house.brain.state.last_level_cmds[BED]
    assert cmd.target == 0 and house.now < cmd.fade_end
    house.levels[BED] = 10  # the restart reads the fade to off part-way
    _restart_waiting_for_sensor(house)
    house.wait(seconds=5)
    house.levels[BED] = 0
    house.step(LightReportEvent(house._report(BED)))
    house.step(SensorEvent(EPP, occupancy=True, pir=False))
    house.wait(seconds=40)
    assert BED not in house.brain.state.overrides
    _pir_rise(house)
    assert house.levels[BED] > 0


def test_switch_off_before_the_room_starts_in_a_level_room_holds_nothing(house_config):
    """`hand: level`: no off hold. A room that starts dark is lit by its next walk-in (the start-up rule)."""
    light, sensor = 568, "laundry_ep1"
    house = House(house_config, _at(2, 20, 0))
    house.step(AutomationEvent(True), SensorEvent(sensor, occupancy=True, pir=True))
    house.wait(seconds=90)
    assert house.levels[light] > 0
    _restart_waiting_for_sensor(house, sensor=sensor)
    house.hand(light, 0)
    house.wait(seconds=5)
    house.step(SensorEvent(sensor, occupancy=True, pir=False))
    house.wait(seconds=10)
    assert house.levels[light] == 0 and light not in house.brain.state.overrides
    house.step(SensorEvent(sensor, occupancy=True, pir=True))
    house.wait(seconds=40)
    assert house.levels[light] > 0 and light not in house.brain.state.overrides


def test_shadow_keeps_a_move_in_the_start_reading_before_the_room_starts(house_config):
    cfg = replace(house_config, shadow=True)
    house = House(cfg, _at(2, 20, 0))
    house.step(AutomationEvent(True), SensorEvent(EPP, occupancy=True, pir=True))
    house.levels[BED] = 40
    _restart_waiting_for_sensor(house)
    house.hand(BED, 0)
    assert BED in house.brain.volatile.pending_reconcile and BED not in house.brain.state.overrides


def test_lifx_switch_off_just_before_the_room_starts_stays_off(house_config):
    """The second LIFX report never comes: the change is adopted after 2 s, when the room has already started."""
    house = _evening_in_bed(house_config)
    house.hand(BED, 50)
    _restart_waiting_for_sensor(house)
    house.wait(seconds=10)
    house.levels[BED] = 0
    house.step(LightReportEvent(house._report(BED, True)))
    house.now += timedelta(milliseconds=200)
    house.step(SensorEvent(EPP, occupancy=True, pir=False))
    assert "upstairs" in house.brain._started_rooms and BED in house.brain.volatile.pending_lifx_second
    house.wait(seconds=40)
    _pir_rise(house)
    assert house.levels[BED] == 0 and house.brain.state.overrides[BED].is_off


def test_switch_off_in_the_sensor_wait_survives_a_following_unread_light_wait(house_config):
    lit, unread = 331, 335
    house = House(house_config, _at(2, 20, 0))
    house.step(AutomationEvent(True), SensorEvent("bar_epp", occupancy=True, pir=True))
    house.wait(seconds=90)
    house.hand(lit, 40)
    house.unread.add(unread)
    _restart_waiting_for_sensor(house, sensor="bar_epp")
    for lid in (331, 333):
        house.hand(lid, 0)
    house.step(SensorEvent("bar_epp", occupancy=True, pir=False))
    house.wait(seconds=40)
    assert "living_room" in house.brain.volatile.rooms_awaiting_lights
    house.unread.clear()
    house.levels[unread] = 0
    house.step(LightReportEvent(house._report(unread)))
    house.wait(minutes=2)
    house.step(SensorEvent("bar_epp", occupancy=True, pir=True))
    house.wait(seconds=40)
    assert house.levels[lit] == 0 and house.brain.state.overrides[lit].is_off


@pytest.mark.parametrize("sensor_then", [True, False], ids=["present", "empty"])
def test_a_move_before_the_room_starts_replaces_every_stored_copy_of_the_old_hold(house_config, sensor_then):
    house = _evening_in_bed(house_config)
    house.hand(BED, 50)
    house.step(SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(seconds=30)
    rs = _room(house)
    assert rs.snapshot.overrides[BED].level == 50
    rs.wake_cleared_holds = {BED: rs.snapshot.overrides[BED]}
    _restart_waiting_for_sensor(house)
    house.hand(BED, 40)
    house.hand(BED, 0)
    assert BED not in _room(house).snapshot.overrides and BED not in _room(house).wake_cleared_holds
    house.step(SensorEvent(EPP, occupancy=sensor_then, pir=False))
    house.wait(seconds=10)
    _pir_rise(house)
    assert house.levels[BED] != 50
    assert (house.levels[BED] == 0) is sensor_then


def test_a_periodic_snap_of_our_own_fade_before_the_room_starts_is_no_hand(house_config):
    house = _evening_in_bed(house_config)
    house.step(SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(seconds=30)
    assert house.brain.state.last_level_cmds[BED].target == 0
    _restart_waiting_for_sensor(house)  # the fade to off is still running: the SNAP read 0
    house.wait(seconds=5)
    house.levels[BED] = 10
    house.step(SnapEvent(house._reports(), reconcile=False))
    assert BED in house.brain.volatile.pending_reconcile and BED not in house.brain.state.overrides


@pytest.mark.parametrize("lifx", [False, True], ids=["lutron", "lifx"])
def test_a_switch_off_before_the_room_starts_after_an_old_off_command_stays_off(house_config, lifx):
    """A command that was over before the last read cannot be what turned the light off."""
    house = _evening_in_bed(house_config)
    house.step(SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(minutes=5)
    assert house.brain.state.last_level_cmds[BED].target == 0
    house.levels[BED] = 50  # turned on while the brain was down
    _restart_waiting_for_sensor(house)
    house.wait(seconds=5)
    house.hand(BED, 0, lifx=lifx)
    house.step(SensorEvent(EPP, occupancy=True, pir=False))
    house.wait(seconds=40)
    _pir_rise(house)
    assert house.levels[BED] == 0 and house.brain.state.overrides[BED].is_off


def test_a_switch_on_to_an_old_command_level_before_the_room_starts_is_a_hand(house_config):
    house = _evening_in_bed(house_config)
    level = house.brain.state.last_level_cmds[BED].target
    house.levels[BED] = 0  # switched off while the brain was down
    _restart_waiting_for_sensor(house)
    house.wait(seconds=5)
    house.hand(BED, level)
    assert house.brain.state.overrides[BED].level == level and BED not in house.brain.volatile.pending_reconcile


def test_the_end_of_our_fade_read_late_before_the_room_starts_is_no_hand(house_config):
    """The last read was mid-fade, so the 0 that follows is our command, however late it is read."""
    house = _evening_in_bed(house_config)
    house.step(SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(seconds=50)
    cmd = house.brain.state.last_level_cmds[BED]
    assert cmd.target == 0 and house.now < cmd.fade_end
    house.levels[BED] = 10
    _restart_waiting_for_sensor(house)
    house.now = cmd.fade_end + timedelta(seconds=10)
    house.levels[BED] = 0
    house.step(SnapEvent(house._reports(), reconcile=False))
    assert BED in house.brain.volatile.pending_reconcile and BED not in house.brain.state.overrides


def test_a_dim_and_switch_off_during_our_own_fade_before_the_room_starts_stays_off(house_config):
    """The last read is off the fade's way, so the 0 that follows is not the fade landing."""
    house = _evening_in_bed(house_config)
    house.step(SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(seconds=30)
    cmd = house.brain.state.last_level_cmds[BED]
    house.levels[BED] = 10
    _restart_waiting_for_sensor(house)
    house.hand(BED, 80)
    house.hand(BED, 0)
    assert house.now < cmd.fade_end
    house.step(SensorEvent(EPP, occupancy=True, pir=False))
    house.wait(seconds=40)
    _pir_rise(house)
    assert house.levels[BED] == 0 and house.brain.state.overrides[BED].is_off


# -- a 0 that repeats a 0 is no switch-off; a kept room keeps every switch-off --------------------------------

BAR, FIRE = "bar_epp", 333


class _LifxHouse(House):
    """Every lamp reports as LIFX."""

    def _report(self, lid: int, lifx: bool = False) -> LightReport:
        return super()._report(lid, True)


def _unreached_walk_in(config, *, lifx: bool = False) -> House:
    """A walk-in SET never reaches the living room lamps, then its sensor is lost: vacant, in fallback."""
    house = (_LifxHouse if lifx else House)(config, _at(2, 23, 40))
    house.deaf = set(LIVING)
    house.step(SensorEvent(BAR, occupancy=True, pir=True))
    house.wait(seconds=10)
    house.step(SensorEvent(BAR, occupancy=False, pir=False))
    house.wait(seconds=20)
    house.step(SensorLostEvent(BAR))
    house.wait(minutes=5)
    assert house.brain.state.rooms["living_room"].occupancy == "vacant"
    assert house.brain.occupancy.core.mode("living_room") == "fallback"
    assert all(house.brain.state.last_level_cmds[lid].target > 0 for lid in LIVING)
    return house


def _no_living_hold(house: House) -> None:
    assert not set(LIVING) & house.brain.state.overrides.keys()
    assert "living_room" not in house.brain.volatile.kept_holds


@pytest.mark.parametrize("lifx", [False, True], ids=["lutron", "lifx"])
def test_a_repeated_zero_of_a_lamp_the_walk_in_never_reached_is_no_switch_off(house_config, lifx):
    house = _unreached_walk_in(house_config, lifx=lifx)
    _no_living_hold(house)  # the 60 s SNAPs
    house.step(*[LightReportEvent(house._report(lid)) for lid in LIVING])  # the same repeat as a live report
    house.wait(seconds=3)
    _no_living_hold(house)
    house.deaf = set()
    house.step(sensor_link(BAR), SensorEvent(BAR, occupancy=True, pir=False))
    house.step(SensorEvent(BAR, pir=True))
    house.wait(minutes=2)
    assert all(house.levels[lid] > 0 for lid in LIVING)
    _no_living_hold(house)


def test_a_repeated_zero_in_a_kept_room_is_no_switch_off(house_config):
    house = _unreached_walk_in(house_config)
    house.hand(FIRE, 50)
    house.hand(FIRE, 0)
    assert "living_room" in house.brain.volatile.kept_holds
    house.wait(minutes=3)
    assert set(LIVING) & house.brain.state.overrides.keys() == {FIRE}
    assert house.brain.state.overrides[FIRE].is_off


@pytest.mark.parametrize("sent", [False, True], ids=["no_command", "sent_on"])
@pytest.mark.parametrize("lifx", [False, True], ids=["lutron", "lifx"])
def test_a_first_report_of_zero_is_no_switch_off(house_config, lifx, sent):
    state = PersistedState()
    state.rooms["upstairs"] = Brain(house_config).state.rooms["upstairs"]
    now = _at(2, 23, 40)
    if sent:
        state.last_level_cmds[BED] = LastLevelCommand(0, 30, now - timedelta(minutes=1), now, "walk_in")
    volatile = VolatileState()
    report = LightReport(BED, 0, 0 if lifx else None, None, None, lifx, now)
    handle_light_report(report, now, house_config, state, volatile)
    adopt_lifx_timeouts(now + timedelta(seconds=3), house_config, state, volatile)
    assert BED not in state.overrides and "upstairs" not in volatile.kept_holds


@pytest.mark.parametrize("on_before", [False, True], ids=["zero_before", "on_before"])
def test_a_zero_after_a_link_gap_is_a_switch_off_only_if_the_light_was_on(house_config, on_before):
    house = House(house_config, _at(2, 23, 40))
    house.deaf = {BED}
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    house.wait(seconds=10)
    house.step(SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(seconds=20)
    house.step(SensorLostEvent(EPP))
    house.wait(minutes=5)
    assert _room(house).occupancy == "vacant" and BED not in house.brain.state.overrides
    if on_before:
        house.hand(BED, 20)
    house.step(LinkDownEvent())
    house.now += timedelta(seconds=20)
    house.levels[BED] = 0
    house.step(LightReportEvent(house._report(BED)))  # ahead of the SNAP that follows a reconnect
    house.step(AutomationEvent(True), SnapEvent(house._reports()))
    house.wait(minutes=2)
    if on_before:
        assert house.brain.state.overrides[BED].is_off
    else:
        assert BED not in house.brain.state.overrides and "upstairs" not in house.brain.volatile.kept_holds


def _sensor_dropped(config) -> House:
    house = House(config, _at(2, 20, 0))
    house.step(AutomationEvent(True), SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(seconds=10)
    house.step(SensorLostEvent(EPP))
    house.wait(seconds=30)
    return house


def test_a_lifx_on_and_off_inside_the_confirm_time_is_a_switch_off(house_config):
    house = _sensor_dropped(house_config)
    for level in (50, 0):
        house.now += timedelta(milliseconds=500)
        house.levels[BED] = level
        house.step(LightReportEvent(house._report(BED, True)))
    house.wait(seconds=5)
    assert house.brain.state.overrides[BED].is_off


def test_a_switch_off_seen_only_by_a_periodic_read_is_held(house_config):
    house = _sensor_dropped(house_config)
    house.hand(BED, 50)
    house.levels[BED] = 0
    house.wait(seconds=70)
    assert house.brain.state.overrides[BED].is_off


def test_a_switch_off_in_a_room_that_says_empty_is_discarded(house_config):
    house = _empty_bedroom_evening(house_config)
    house.hand(BED, 50)
    house.hand(BED, 0)
    assert BED not in house.brain.state.overrides and "upstairs" not in house.brain.volatile.kept_holds


def test_a_kept_room_keeps_a_switch_off_inside_its_off_delay(house_config):
    profile = replace(house_config.profiles["bedroom"], off_delay=timedelta(minutes=5))
    house = House(replace(house_config, profiles={**house_config.profiles, "bedroom": profile}), _at(2, 20, 0))
    house.step(AutomationEvent(True), SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(seconds=10)
    house.step(SensorUnknownEvent(EPP, ("occupancy", "pir")))
    house.wait(seconds=30)
    house.hand(BED, 50)
    house.hand(BED, 0)
    house.step(SensorEvent(EPP, occupancy=False, pir=False))
    assert not house.brain.occupancy.cannot_say_empty("upstairs")
    assert "upstairs" in house.brain.volatile.kept_holds
    house.hand(BED, 50)
    house.hand(BED, 0)
    assert house.brain.state.overrides[BED].is_off
    house.wait(minutes=6)
    assert BED not in house.brain.state.overrides and "upstairs" not in house.brain.volatile.kept_holds


def _two_lamp_bedroom(config):
    """The Fireplace lamp moved into the bedroom."""
    living, bedroom = config.rooms["living_room"], config.rooms["upstairs"]
    fire = replace(config.lights_by_id[FIRE], room_id="upstairs")
    return replace(config, rooms={
        **config.rooms,
        "living_room": replace(living, lights=tuple(lt for lt in living.lights if lt.id != FIRE)),
        "upstairs": replace(bedroom, lights=(*bedroom.lights, fire)),
    })


@pytest.mark.parametrize("lifx", [False, True], ids=["lutron", "lifx"])
def test_a_second_lamp_switched_off_in_an_empty_room_kept_for_the_wake_stays_off(house_config, lifx):
    house = _off_in_a_sensor_wake(_two_lamp_bedroom(house_config))
    _restart(house, occupancy=False)
    house.wait(minutes=1)
    assert "upstairs" in house.brain.volatile.kept_holds
    assert not house.brain.occupancy.cannot_say_empty("upstairs")
    house.hand(FIRE, 20, lifx=lifx)
    house.wait(seconds=3)
    house.hand(FIRE, 0, lifx=lifx)
    house.wait(seconds=3)
    assert house.brain.state.overrides[FIRE].is_off
    _sleeper_seen(house)
    house.run(_at(3, 7, 0))
    assert house.levels[FIRE] == 0 and house.levels[BED] == 0


# -- repeated 0 never holds in any occupancy state of a hand: full sensor room --------------------------------


@pytest.mark.parametrize("sensor_lost", [False, True], ids=["no_pir", "sensor_lost"])
def test_arrival_timeout_after_missed_set_and_repeated_zero_lights_lamps(house_config, sensor_lost):
    """Brief repro: missed arrival SET, repeated 0 SNAP, arrival timeout -> no hold, lamps light at PIR."""
    house = House(house_config, _at(2, 17, 0))
    house.step(AutomationEvent(True), PhoneEvent("p", False))
    house.wait(minutes=10)
    house.deaf = set(LIVING)
    house.step(PhoneEvent("p", True))
    house.wait(minutes=2)
    assert not set(LIVING) & house.brain.state.overrides.keys()
    house.deaf = set()
    if sensor_lost:
        house.step(SensorLostEvent(BAR))
        house.wait(minutes=25)
        house.step(sensor_link(BAR), SensorEvent(BAR, occupancy=True, pir=False))
    else:
        house.step(SensorEvent(BAR, occupancy=True, pir=False))
        house.wait(minutes=25)
    house.step(SensorEvent(BAR, pir=True))
    house.wait(minutes=1)
    assert not set(LIVING) & house.brain.state.overrides.keys()
    assert all(house.levels[lid] > 0 for lid in LIVING), {lid: house.levels[lid] for lid in LIVING}
    if not sensor_lost:
        assert {house.levels[lid] for lid in LIVING} == {58}


@pytest.mark.parametrize("lifx", [False, True], ids=["lutron", "lifx"])
def test_occupied_bedroom_repeated_zero_of_unreached_lamp_creates_no_hold(house_config, lifx):
    """Probe from claim 1890: sleeper present, walk-in SET missed, sensor drops -> no hold, relights."""
    house = (_LifxHouse if lifx else House)(house_config, _at(2, 23, 40))
    house.deaf = {BED}
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    house.wait(minutes=2)
    assert _room(house).occupancy == "people" and BED not in house.brain.state.overrides
    house.step(SensorLostEvent(EPP))
    house.wait(minutes=5)
    assert BED not in house.brain.state.overrides
    house.deaf = set()
    house.step(sensor_link(EPP), SensorEvent(EPP, occupancy=True, pir=False))
    house.step(SensorEvent(EPP, pir=True))
    house.wait(minutes=2)
    assert house.levels[BED] > 0 and BED not in house.brain.state.overrides


def test_repeated_zero_creates_no_hold_in_fallback_people(house_config):
    house = House(house_config, _at(2, 23, 40))
    house.deaf = {BED}
    house.step(SensorLostEvent(EPP))
    house.wait(minutes=5)
    assert house.brain.occupancy.core.mode("upstairs") == "fallback"
    _room(house).occupancy = "people"
    house.brain.state.last_level_cmds[BED] = LastLevelCommand(0, 30, house.now - timedelta(seconds=30), house.now, "walk_in")
    house.step(LightReportEvent(house._report(BED)))
    house.wait(minutes=2)
    assert BED not in house.brain.state.overrides


def test_repeated_zero_creates_no_hold_in_fallback_wake(house_config):
    house = House(house_config, _at(2, 19, 0))
    house.deaf = {BED}
    house.step(PhoneAlarmEvent(_at(3, 6, 45), _CLOCK, house.now))
    house.step(SensorLostEvent(EPP))
    house.run(_at(3, 6, 30))
    assert house.brain.occupancy.core.mode("upstairs") == "fallback"
    assert _room(house).occupancy == "wake"
    assert BED not in house.brain.state.overrides


def test_repeated_zero_creates_no_hold_in_clearing(house_config):
    living_prof = replace(house_config.profiles["living"], off_delay=timedelta(minutes=5))
    config = replace(house_config, profiles={**house_config.profiles, "living": living_prof})
    house = House(config, _at(2, 18, 0))
    house.deaf = {TV}
    house.step(SensorEvent(BAR, occupancy=True, pir=True))
    house.wait(seconds=10)
    house.step(SensorEvent(BAR, occupancy=False, pir=False))
    house.wait(minutes=2)
    assert house.brain.state.rooms["living_room"].occupancy == "clearing"
    assert TV not in house.brain.state.overrides


@pytest.mark.parametrize("lifx", [False, True], ids=["lutron", "lifx"])
def test_repeated_zero_after_missed_set_and_reconnect_creates_no_hold(house_config, lifx):
    """SET lost as link drops; queue_snapshot overwrites latest_reports; reconcile_light skips the repeated 0."""
    # Start after sunset+60 (18:08:54 at TEST_LOCATION) so on_from_off is outside the daylight window.
    house = (_LifxHouse if lifx else House)(house_config, _at(2, 18, 10))
    house.deaf = {TV}
    house.step(SensorEvent(BAR, occupancy=True, pir=True))
    house.wait(seconds=2)
    house.step(LinkDownEvent())
    house.wait(seconds=2)
    house.step(AutomationEvent(True), SnapEvent(house._reports()))
    assert house.brain.state.rooms["living_room"].occupancy == "people"
    assert TV not in house.brain.state.overrides
    house.deaf = set()
    house.wait(minutes=2)
    assert house.levels[TV] > 0 and TV not in house.brain.state.overrides


def test_repeated_zero_before_snapshot_in_people_creates_no_hold(house_config):
    house = House(house_config, _at(2, 18, 0))
    house.deaf = {TV}
    house.step(SensorEvent(BAR, occupancy=True, pir=True))
    house.wait(seconds=2)
    house.step(LinkDownEvent())
    house.wait(seconds=2)
    house.step(LightReportEvent(house._report(TV)))
    house.step(AutomationEvent(True), SnapEvent(house._reports()))
    assert TV not in house.brain.state.overrides


def test_missed_set_and_snap_zero_outside_vacant_keeps_pending_and_retries(house_config):
    """Outside vacant, a repeated 0 does not cancel_pending, so the retry of the missed SET still goes out."""
    house = House(house_config, _at(2, 18, 0))
    house.deaf = {TV}
    sets = house.step(SensorEvent(BAR, occupancy=True, pir=True))
    assert any(c.light_id == TV and c.value > 0 for c in sets)
    assert TV in house.brain.volatile.pending_confirms
    # Past fade_end (3 s) so within_periodic_fade does not hide the 0 report.
    house.now += timedelta(seconds=4)
    house.step(SnapEvent(house._reports(), reconcile=False))
    assert TV in house.brain.volatile.pending_confirms
    assert TV not in house.brain.state.overrides
    house.deaf = set()
    house.now += timedelta(seconds=2)
    retries = house.step()
    assert any(c.light_id == TV and c.value > 0 for c in retries)
    assert house.levels[TV] > 0 and TV not in house.brain.state.overrides


def test_first_zero_in_vacant_still_cancels_pending(house_config):
    state = PersistedState()
    state.rooms["upstairs"] = Brain(house_config).state.rooms["upstairs"]
    now = _at(2, 23, 40)
    state.last_level_cmds[BED] = LastLevelCommand(0, 30, now - timedelta(minutes=1), now, "walk_in")
    volatile = VolatileState()
    volatile.pending_re_on[BED] = now + timedelta(seconds=2)
    from dls.state import PendingConfirm
    volatile.pending_confirms[BED] = PendingConfirm(1, 30, False, None, now, 3000, "walk_in")
    handle_light_report(LightReport(BED, 0, None, None, None, False, now), now, house_config, state, volatile)
    assert BED not in volatile.pending_confirms and BED not in volatile.pending_re_on
    assert BED not in state.overrides and BED in volatile.judged_off


@pytest.mark.parametrize("lifx", [False, True], ids=["lutron", "lifx"])
def test_first_ever_zero_outside_vacant_is_held(house_config, lifx):
    state = PersistedState()
    rs = Brain(house_config).state.rooms["upstairs"]
    rs.occupancy = "people"
    state.rooms["upstairs"] = rs
    now = _at(2, 23, 40)
    state.last_level_cmds[BED] = LastLevelCommand(0, 30, now - timedelta(minutes=1), now, "walk_in")
    volatile = VolatileState()
    report = LightReport(BED, 0, 0 if lifx else None, None, None, lifx, now)
    handle_light_report(report, now, house_config, state, volatile)
    adopt_lifx_timeouts(now + timedelta(seconds=3), house_config, state, volatile)
    assert state.overrides[BED].is_off


def test_on_then_off_in_people_is_held(house_config):
    house = House(house_config, _at(2, 18, 0))
    house.step(SensorEvent(BAR, occupancy=True, pir=True))
    house.wait(seconds=10)
    assert house.levels[TV] > 0
    house.hand(TV, 0)
    assert house.brain.state.overrides[TV].is_off


@pytest.mark.parametrize("reconnect", [False, True], ids=["live", "reconnect"])
def test_mid_fade_snap_above_zero_clears_judged_off_so_following_zero_is_held(house_config, reconnect):
    house = House(house_config, _at(2, 18, 0))
    house.deaf = {TV}
    house.step(SensorEvent(BAR, occupancy=True, pir=True))
    assert TV in house.brain.volatile.judged_off
    t_now = house.now
    house.brain.state.last_level_cmds[TV] = LastLevelCommand(0.0, 50, t_now, t_now + timedelta(seconds=60), "walk_in")
    house.now = t_now + timedelta(seconds=20)
    house.levels[TV] = 20
    house.step(SnapEvent(house._reports(), reconcile=False))
    assert TV not in house.brain.volatile.judged_off
    house.now = t_now + timedelta(seconds=65 if reconnect else 25)
    house.levels[TV] = 0
    if reconnect:
        house.step(LinkDownEvent())
        house.step(AutomationEvent(True), SnapEvent(house._reports()))
    else:
        house.step(LightReportEvent(house._report(TV)))
    assert house.brain.state.overrides[TV].is_off


@pytest.mark.parametrize("reconnect", [False, True], ids=["live", "reconnect"])
def test_quick_lifx_on_then_off_in_people_is_held(house_config, reconnect):
    house = House(house_config, _at(2, 18, 0))
    house.deaf = {TV}
    house.step(SensorEvent(BAR, occupancy=True, pir=True))
    assert TV in house.brain.volatile.judged_off
    house.now += timedelta(milliseconds=500)
    house.levels[TV] = 50
    house.step(LightReportEvent(house._report(TV, True)))
    assert TV not in house.brain.volatile.judged_off
    house.now += timedelta(milliseconds=500)
    house.levels[TV] = 0
    if reconnect:
        # Past the 3 s walk-in fade_end so within_periodic_fade does not mask the 0 report.
        house.now += timedelta(seconds=3)
        house.step(LinkDownEvent())
        house.step(AutomationEvent(True), SnapEvent(house._reports()))
    else:
        house.step(LightReportEvent(house._report(TV, True)))
        house.wait(seconds=5)
    assert house.brain.state.overrides[TV].is_off


def test_on_then_link_gap_then_zero_in_people_is_held(house_config):
    house = House(house_config, _at(2, 18, 0))
    house.step(SensorEvent(BAR, occupancy=True, pir=True))
    house.wait(seconds=10)
    assert house.levels[TV] > 0
    house.step(LinkDownEvent())
    house.levels[TV] = 0
    house.step(AutomationEvent(True), SnapEvent(house._reports()))
    assert house.brain.state.overrides[TV].is_off


def test_restart_unjudged_zero_then_second_link_drop_zero_is_held(house_config):
    """After a restart, a queued/unjudged 0 never sets judged_off, so a second drop + 0 still holds."""
    house = House(house_config, _at(2, 18, 0))
    house.step(SensorEvent(BAR, occupancy=True, pir=True))
    house.wait(minutes=2)
    house.levels[TV] = 0
    saved = PersistedState.from_dict(house.brain.state.to_dict())
    b = Brain(house.brain.config, state=saved, restarted_at=house.now)
    b.step(house.now, [PhoneEvent("p", True), SnapEvent(house._reports())])
    assert TV in b.volatile.pending_reconcile and TV not in b.volatile.judged_off
    b.step(house.now + timedelta(seconds=5), [LinkDownEvent()])
    b.step(
        house.now + timedelta(seconds=10),
        [AutomationEvent(True), SnapEvent(house._reports()), *sensor_baseline(BAR, occupied=True)],
    )
    assert b.state.rooms["living_room"].occupancy == "people"
    assert b.state.overrides[TV].is_off


def test_reconnect_queue_snapshot_above_zero_clears_judged_off_before_second_drop(house_config):
    house = House(house_config, _at(2, 18, 0))
    house.deaf = {TV}
    house.step(SensorEvent(BAR, occupancy=True, pir=True))
    assert TV in house.brain.volatile.judged_off
    house.levels[TV] = 40
    queue_snapshot(house._reports(), house.brain.volatile, house.brain.watched_lights)
    assert TV not in house.brain.volatile.judged_off
    house.levels[TV] = 0
    house.now += timedelta(seconds=5)
    house.step(LinkDownEvent())
    house.step(AutomationEvent(True), SnapEvent(house._reports()))
    assert house.brain.state.overrides[TV].is_off


def test_set_zero_landed_then_missed_walk_in_snap_zero_creates_no_hold(house_config):
    house = House(house_config, _at(2, 18, 0))
    house.step(SensorEvent(BAR, occupancy=True, pir=True))
    house.wait(seconds=10)
    assert house.levels[TV] > 0
    house.step(SensorEvent(BAR, occupancy=False, pir=False))
    house.wait(minutes=2)
    assert house.levels[TV] == 0 and TV in house.brain.volatile.judged_off
    house.deaf = {TV}
    house.step(SensorEvent(BAR, occupancy=True, pir=True))
    house.wait(minutes=2)
    assert TV not in house.brain.state.overrides
    house.deaf = set()
    house.wait(minutes=2)
    assert house.levels[TV] > 0


def test_hand_level_laundry_re_on_unchanged(house_config):
    house = House(house_config, _at(2, 18, 0))
    house.step(SensorEvent("laundry_ep1", occupancy=True, pir=True))
    house.wait(seconds=10)
    assert house.levels[568] > 0
    house.levels[568] = 0
    house.step(LightReportEvent(house._report(568)))
    assert 568 in house.brain.volatile.pending_re_on
    assert 568 not in house.brain.state.overrides
    house.wait(seconds=10)
    assert house.levels[568] > 0


def test_repeated_zero_keeps_existing_off_hold_and_pending_lifx_change(house_config):
    house = House(house_config, _at(2, 18, 0))
    house.step(SensorEvent(BAR, occupancy=True, pir=True))
    house.wait(seconds=10)
    house.hand(TV, 0)
    hold = house.brain.state.overrides[TV]
    house.wait(minutes=2)
    assert house.brain.state.overrides[TV] == hold
    # Pending LIFX change to 0 completes cleanly even if judged_off were stale.
    house.brain.volatile.judged_off.add(TV)
    house.brain.state.overrides.pop(TV, None)
    house.levels[TV] = 50
    house.step(LightReportEvent(house._report(TV, True)))
    house.levels[TV] = 0
    house.now += timedelta(milliseconds=500)
    house.step(LightReportEvent(house._report(TV, True)))
    house.now += timedelta(milliseconds=500)
    house.step(LightReportEvent(house._report(TV, True)))
    assert house.brain.state.overrides[TV].is_off


def test_old_state_file_without_new_field_loads_cleanly(house_config):
    raw = PersistedState().to_dict()
    assert "judged_off" not in raw
    loaded = PersistedState.from_dict(raw)
    b = Brain(house_config, state=loaded)
    assert b.volatile.judged_off == set()


def test_zero_offline_then_back_zero_returns_without_hold(house_config):
    house = House(house_config, _at(2, 18, 0))
    house.deaf = {TV}
    house.step(SensorEvent(BAR, occupancy=True, pir=True))
    assert TV in house.brain.volatile.judged_off
    house.step(LightReportEvent(replace(house._report(TV), level=None)))
    house.wait(seconds=10)
    house.deaf = set()
    house.step(LightReportEvent(house._report(TV)))
    house.wait(seconds=10)
    assert TV not in house.brain.state.overrides and house.levels[TV] > 0


# -- row A: switch-offs made while the brain is down ---------------------------------------------------------


@pytest.mark.parametrize(
    "sensor_timing", ["immediate", "1s", "29s", "40s", "never"],
)
def test_on_hold_switched_off_while_down_stays_off_at_restart(house_config, sensor_timing):
    house = _evening_in_bed(house_config)
    house.hand(BED, 50)
    house.levels[BED] = 0
    if sensor_timing == "immediate":
        _restart(house, occupancy=True)
    else:
        _restart_waiting_for_sensor(house)
        if sensor_timing != "never":
            house.wait(seconds=int(sensor_timing[:-1]))
            house.step(SensorEvent(EPP, occupancy=True, pir=False))
    ov = house.brain.state.overrides.get(BED)
    if sensor_timing in ("immediate", "1s", "29s"):
        assert ov is not None and ov.is_off
    else:
        house.wait(seconds=40)
        ov = house.brain.state.overrides.get(BED)
        assert ov is not None and ov.is_off
    house.wait(seconds=40)
    if sensor_timing != "never":
        _pir_rise(house)
    assert house.levels[BED] == 0 and house.brain.state.overrides[BED].is_off


@pytest.mark.parametrize("held", ["hand_on", "unheld"])
def test_switch_off_in_link_drop_inside_30s_wait_stays_off(house_config, held):
    house = _evening_in_bed(house_config)
    if held == "hand_on":
        house.hand(BED, 50)
    _restart_waiting_for_sensor(house)
    house.wait(seconds=5)
    house.step(LinkDownEvent())
    house.levels[BED] = 0
    house.wait(seconds=2)
    house.step(AutomationEvent(True), SnapEvent(house._reports()))
    house.step(SensorEvent(EPP, occupancy=True, pir=False))
    assert house.brain.state.overrides[BED].is_off
    house.wait(seconds=40)
    _pir_rise(house)
    assert house.levels[BED] == 0 and house.brain.state.overrides[BED].is_off


@pytest.mark.parametrize("held", ["hand_on", "unheld"])
def test_switch_off_in_link_drop_outlasting_30s_wait_stays_off(house_config, held):
    house = _evening_in_bed(house_config)
    if held == "hand_on":
        house.hand(BED, 50)
    house.levels[BED] = 0
    _restart_waiting_for_sensor(house)
    house.wait(seconds=5)
    house.step(LinkDownEvent())
    until = house.now + timedelta(seconds=40)
    while house.now < until:
        house.now = min(until, house.now + timedelta(seconds=10))
        house.brain.step(house.now, [])
    assert "upstairs" not in house.brain._started_rooms
    if held == "hand_on":
        assert house.brain.state.overrides[BED].level == 50
    else:
        assert BED in house.brain.state.last_level_cmds
    house.step(AutomationEvent(True), SnapEvent(house._reports()))
    house.snapped = house.now
    assert "upstairs" in house.brain._started_rooms
    assert house.brain.state.overrides[BED].is_off
    house.step(SensorEvent(EPP, occupancy=True, pir=False))
    _pir_rise(house)
    assert house.levels[BED] == 0 and house.brain.state.overrides[BED].is_off


@pytest.mark.parametrize("occupancy", [True, None], ids=["present", "no_sensor"])
def test_wake_dim_then_off_while_down_stays_off(house_config, occupancy):
    house = House(house_config, _at(2, 22))
    house.step(AutomationEvent(True), SensorEvent(EPP, occupancy=True, pir=True))
    house.wait(minutes=5)
    _set_alarm(house, 6, 45)
    house.run(_at(3, 6, 30))
    assert house.levels[BED] > 0
    house.hand(BED, 20)
    house.levels[BED] = 0
    _restart(house, occupancy=occupancy)
    if occupancy is None:
        house.wait(seconds=40)
    ov = house.brain.state.overrides.get(BED)
    assert ov is not None and ov.is_off and ov.kind == "wake_hand"
    _set_alarm(house, 7, 30)
    house.run(_at(3, 7, 20))
    assert house.levels[BED] == 0 and house.brain.state.overrides[BED].is_off


def test_wake_ramp_switched_off_unheard_gets_hold_at_first_read_and_alarm_move(house_config):
    house = House(house_config, _at(2, 22))
    house.step(AutomationEvent(True), SensorEvent(EPP, occupancy=True, pir=True))
    house.wait(minutes=5)
    _set_alarm(house, 6, 45)
    house.run(_at(3, 6, 25))
    assert house.levels[BED] > 0
    house.levels[BED] = 0
    _restart(house, occupancy=True)
    ov = house.brain.state.overrides.get(BED)
    assert ov is not None and ov.is_off and ov.kind == "wake_hand"
    assert ov.set_time == house.now
    # Move alarm in the very next call (same timestamp) to a ramp already started.
    house.step(PhoneAlarmEvent(_at(3, 6, 50), _CLOCK, house.now))
    house.run(_at(3, 6, 45))
    assert house.levels[BED] == 0 and house.brain.state.overrides[BED].kind == "wake_hand"


@pytest.mark.parametrize("restart_at", [_at(3, 6, 12), _at(3, 6, 20)], ids=["before_ramp", "mid_wake"])
def test_on_at_bedtime_off_while_down_lets_wake_run(house_config, restart_at):
    house = House(house_config, _at(2, 22))
    house.step(AutomationEvent(True), SensorEvent(EPP, occupancy=True, pir=True))
    house.wait(minutes=5)
    _set_alarm(house, 6, 45)
    house.run(_at(3, 6, 10))
    assert house.levels[BED] > 0 and BED not in house.brain.state.last_on_wake_day
    house.levels[BED] = 0
    house.now = restart_at
    _restart(house, occupancy=True)
    house.run(_at(3, 6, 40))
    assert house.levels[BED] > 0 and BED not in house.brain.state.overrides


@pytest.mark.parametrize("held", ["hand_on", "unheld"])
def test_off_while_down_in_empty_room_records_no_hold_and_marks_judged_off(house_config, held):
    house = _evening_in_bed(house_config)
    if held == "hand_on":
        house.hand(BED, 50)
    house.levels[BED] = 0
    _restart(house, occupancy=False)
    assert BED not in house.brain.state.overrides
    assert BED in house.brain.volatile.judged_off
    house.wait(minutes=2)
    house.step(SnapEvent(house._reports(), reconcile=False))
    assert BED not in house.brain.state.overrides
    _pir_rise(house)
    assert house.levels[BED] > 0


def test_off_while_down_with_another_light_on_stays_off(house_config):
    house = House(house_config, _at(2, 20, 0))
    house.step(AutomationEvent(True), SensorEvent(BAR, occupancy=True, pir=True))
    house.wait(seconds=90)
    other = next(lt.id for lt in house_config.rooms["living_room"].lights if lt.id != TV)
    assert house.levels[TV] > 0 and house.levels[other] > 0
    house.hand(TV, 50)
    house.levels[TV] = 0
    _restart(house, occupancy=True, events=[sensor_link(BAR), SensorEvent(BAR, occupancy=True, pir=False)])
    assert house.brain.state.overrides[TV].is_off
    house.step(SensorEvent(BAR, occupancy=True, pir=True))
    house.wait(seconds=40)
    assert house.levels[TV] == 0 and house.brain.state.overrides[TV].is_off


def test_on_hold_switched_off_while_down_survives_second_restart(house_config):
    house = _evening_in_bed(house_config)
    house.hand(BED, 50)
    house.levels[BED] = 0
    _restart(house, occupancy=True)
    first = house.brain.state.overrides[BED]
    assert first.is_off
    house.wait(minutes=2)
    _restart(house, occupancy=True)
    assert house.brain.state.overrides[BED] == first


def test_off_while_down_in_shadow_records_no_hold(house_config):
    shadow_cfg = replace(house_config, shadow=True)
    house = House(shadow_cfg, _at(2, 20, 0))
    house.step(AutomationEvent(True), SensorEvent(EPP, occupancy=True, pir=True))
    house.wait(seconds=90)
    house.brain.state.last_level_cmds[BED] = LastLevelCommand(
        28, 28, house.now, house.now, "walk_in",
    )
    house.levels[BED] = 0
    _restart(house, occupancy=True)
    assert BED not in house.brain.state.overrides


def test_ramp_started_before_crash_without_on_report_lets_wake_run(house_config):
    house = House(house_config, _at(2, 22))
    house.step(AutomationEvent(True), SensorEvent(EPP, occupancy=True, pir=True))
    house.wait(minutes=5)
    _set_alarm(house, 6, 45)
    house.run(_at(3, 6, 15))
    # Simulate the brain restarting after W1 set wake_session_day but before any on report set last_on_wake_day.
    house.brain.state.last_on_wake_day.pop(BED, None)
    assert _room(house).wake_session_day == "2026-12-03"
    house.levels[BED] = 0
    house.now = _at(3, 6, 20)
    _restart(house, occupancy=True)
    house.run(_at(3, 6, 40))
    assert house.levels[BED] > 0 and BED not in house.brain.state.overrides


@pytest.mark.parametrize("commanded", [True, False], ids=["after_a_command", "keypad_only"])
def test_a_scene_lit_light_switched_off_while_down_stays_off(house_config, commanded):
    house = _evening_in_bed(house_config)
    house.hand(BED, 50)
    house.brain.state.overrides[BED] = replace(house.brain.state.overrides[BED], kind="scene")
    if not commanded:
        del house.brain.state.last_level_cmds[BED]
    house.levels[BED] = 0
    _restart(house, occupancy=True)
    assert house.brain.state.overrides[BED].kind == "hand" and house.brain.state.overrides[BED].is_off
    house.wait(seconds=40)
    _pir_rise(house)
    assert house.levels[BED] == 0


@pytest.mark.parametrize("again", [False, True], ids=["one_restart", "second_restart"])
def test_a_restart_that_finds_the_hand_level_light_off_sends_the_re_on(house_config, again):
    """`hand: level` with somebody present: the restart keeps the visit and reconcile derives the re-on (9.3, 5)."""
    house = House(house_config, _at(2, 18))
    house.step(SensorEvent("laundry_ep1", occupancy=True, pir=True))
    house.wait(minutes=10)
    house.hand(LAUNDRY, 55)
    house.wait(minutes=2)
    house.levels[LAUNDRY] = 0
    _restart_with_unread(house, (), present="laundry_ep1")
    if again:
        house.wait(seconds=1)  # the second restart comes before the re-on is due
        _restart_with_unread(house, (), present="laundry_ep1")
    house.wait(minutes=2)
    assert house.levels[LAUNDRY] == 55 and house.brain.state.rooms["laundry"].occupancy == "people"
    assert LAUNDRY not in house.brain.state.overrides


def test_a_restart_finds_the_hand_level_light_off_in_shadow_and_sends_nothing(house_config):
    house = House(replace(house_config, shadow=True), _at(2, 18))
    house.step(SensorEvent("laundry_ep1", occupancy=True, pir=True))
    house.wait(minutes=10)
    house.hand(LAUNDRY, 55)
    house.wait(minutes=2)
    house.levels[LAUNDRY] = 0
    _restart_with_unread(house, (), present="laundry_ep1")
    house.wait(minutes=2)
    assert not house.sent


@pytest.mark.parametrize("commanded", [True, False], ids=["after_a_command", "keypad_only"])
def test_a_scene_hold_switched_off_in_a_room_started_lit_is_a_hand_off(house_config, commanded):
    """A room another light starts as lit: a scene hold read off after a gap is the switch-off it is."""
    scene = SceneConfig("Living", "Movie", ["living_room"], {TV: 30})
    config = replace(house_config, scenes={**house_config.scenes, "Living": {"Movie": scene}})
    seen = []
    for how in ("restart", "link_drop"):
        house = _living_evening(config)
        house.step(SceneEvent("Living", "Movie"))
        house.levels[TV] = 30
        house.wait(seconds=10)
        hold = house.brain.state.overrides[TV]
        assert (hold.kind, hold.level) == ("scene", 30) and house.levels[LEFT_LAMP] > 0
        if not commanded:
            del house.brain.state.last_level_cmds[TV]
        if how == "restart":
            house.levels[TV] = 0
            saved = PersistedState.from_dict(house.brain.state.to_dict())
            house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
            house.step(
                PhoneEvent("p", True), *sensor_baseline("bar_epp", occupied=True),
                *sensor_baseline("bedroom_epp"), *sensor_baseline("laundry_ep1"), SnapEvent(house._reports()),
            )
        else:
            house.step(LinkDownEvent())
            house.levels[TV] = 0
            house.step(AutomationEvent(True), SnapEvent(house._reports()))
        house.wait(seconds=10)
        ov = house.brain.state.overrides[TV]
        seen.append((ov.kind, ov.level, ov.is_off, house.levels[TV], house.brain.state.rooms["living_room"].occupancy))
        house.wait(minutes=5)
        assert house.levels[TV] == 0
    assert seen == [("hand", 0, True, 0, "people")] * 2, seen


def test_a_link_drop_right_after_the_restart_keeps_the_same_hold(house_config):
    house = _evening_in_bed(house_config)
    house.levels[BED] = 0
    _restart(house, occupancy=True)
    first = house.brain.state.overrides[BED]
    house.step(LinkDownEvent())
    house.wait(seconds=5)
    house.step(AutomationEvent(True), SnapEvent(house._reports()))
    house.wait(seconds=40)
    assert house.brain.state.overrides[BED] == first and house.levels[BED] == 0


# -- row B: a hand during our own fade to off ------------------------------------------------------------------


def _fading_off(config) -> tuple[House, LastLevelCommand]:
    """The bedroom light has just been sent its 60 s vacancy fade."""
    house = _evening_in_bed(config)
    house.step(SensorEvent(EPP, occupancy=False, pir=False))
    for _ in range(600):
        last = house.brain.state.last_level_cmds[BED]
        if last.target == 0:
            break
        house.wait(seconds=1)
    assert last.target == 0 and last.fade_end - last.sent_time == timedelta(seconds=60)
    return house, last


def _on_the_way(last: LastLevelCommand, at: datetime) -> int:
    frac = min(1.0, max(0.0, (at - last.sent_time) / (last.fade_end - last.sent_time)))
    return round(last.start_level * (1 - frac))


def _then_held_off(house: House) -> None:
    ov = house.brain.state.overrides[BED]
    assert ov.is_off and house.levels[BED] == 0
    house.wait(seconds=40)
    _pir_rise(house)
    assert house.levels[BED] == 0 and house.brain.state.overrides[BED].is_off


@pytest.mark.parametrize(
    ("restart_after", "dims"), [(2, (10,)), (2, (10, 20)), (20, (24,))], ids=["low", "low_then_up", "up"],
)
def test_a_dim_then_off_during_our_fade_after_a_restart_stays_off(house_config, restart_after, dims):
    house, last = _fading_off(house_config)
    house.wait(seconds=restart_after)
    house.levels[BED] = _on_the_way(last, house.now)
    _restart_waiting_for_sensor(house)
    for level in (*dims, 0):
        house.hand(BED, level)  # 10 s apart, all before the fade ends and the sensor answers
    assert house.now < last.fade_end
    house.step(SensorEvent(EPP, occupancy=True, pir=False))
    _then_held_off(house)


@pytest.mark.parametrize("read", ["live", "periodic"])
def test_a_dim_then_off_during_our_fade_with_the_brain_up_stays_off(house_config, read):
    house, _ = _fading_off(house_config)
    house.step(SensorEvent(EPP, occupancy=True, pir=False))  # someone is there again: the room cannot be empty
    house.wait(seconds=10)
    house.levels[BED] = 10
    if read == "live":
        house.step(LightReportEvent(house._report(BED)))
    else:
        house.step(SnapEvent(house._reports(), reconcile=False))
    house.hand(BED, 0)
    _then_held_off(house)


@pytest.mark.parametrize("first", ["on_the_way", "stale", "at_target"])
@pytest.mark.parametrize("after", [5, 30, 59])
def test_an_untouched_fade_is_no_hand_after_a_restart(house_config, after, first):
    house, last = _fading_off(house_config)
    house.run(last.sent_time + timedelta(seconds=after))
    seen = {"on_the_way": house.now, "stale": house.now - timedelta(seconds=4), "at_target": last.fade_end}[first]
    house.levels[BED] = _on_the_way(last, seen)
    _restart_waiting_for_sensor(house)
    house.wait(seconds=1)
    house.step(SensorEvent(EPP, occupancy=False, pir=False))
    house.run(last.fade_end)
    house.levels[BED] = 0
    house.wait(minutes=2)
    assert BED not in house.brain.state.overrides
    _pir_rise(house)
    assert house.levels[BED] > 0


@pytest.mark.parametrize("how", ["link_drop", "periodic"])
@pytest.mark.parametrize("after", [5, 30, 55])
def test_an_untouched_fade_read_a_few_seconds_old_is_no_hand(house_config, how, after):
    house, last = _fading_off(house_config)
    if how == "link_drop":
        house.step(LinkDownEvent())
    house.run(last.sent_time + timedelta(seconds=after))
    house.levels[BED] = _on_the_way(last, house.now - timedelta(seconds=4))
    if how == "link_drop":
        house.step(AutomationEvent(True), SnapEvent(house._reports()))
    else:
        house.step(SnapEvent(house._reports(), reconcile=False))
    house.levels[BED] = 0
    house.wait(minutes=2)
    assert BED not in house.brain.state.overrides
    _pir_rise(house)
    assert house.levels[BED] > 0


def test_one_stray_lifx_reading_during_our_fade_is_no_hand(house_config):
    house = House(house_config, _at(2, 18, 0))
    house.step(SensorEvent("bar_epp", occupancy=True, pir=True))
    house.wait(seconds=10)
    house.brain.state.last_level_cmds[TV] = LastLevelCommand(
        50, 0, house.now, house.now + timedelta(seconds=60), "vacancy",
    )
    house.levels[TV] = 20
    house.step(LightReportEvent(house._report(TV, True)))
    assert TV not in house.brain.state.overrides


def _fading_in_the_unread_wait(config) -> tuple[House, LastLevelCommand]:
    """A restart during our fade to off of the TV, which cannot be read yet, so living_room waits for it."""
    house = House(config, _at(2, 18, 0))
    house.step(AutomationEvent(True), SensorEvent("bar_epp", occupancy=False, pir=False))
    house.wait(seconds=10)
    last = LastLevelCommand(40, 0, house.now, house.now + timedelta(seconds=60), "vacancy")
    house.brain.state.last_level_cmds[TV] = last
    house.unread = {TV}
    _restart_waiting_for_sensor(house, sensor="bar_epp")
    house.step(SensorEvent("bar_epp", occupancy=True, pir=False))
    assert "living_room" in house.brain.volatile.rooms_awaiting_lights
    house.wait(seconds=10)
    house.unread.clear()
    return house, last


def _reads(house: House, *levels: int) -> None:
    """Reports of the TV that the runtime drains from its queue into one step."""
    events = []
    for level in levels:
        house.levels[TV] = level
        events.append(LightReportEvent(house._report(TV)))
    house.step(*events)


@pytest.mark.parametrize("restart_again", [False, True], ids=["one_restart", "second_restart"])
def test_a_dim_then_off_during_our_fade_in_the_unread_wait_stays_off(house_config, restart_again):
    house, last = _fading_in_the_unread_wait(house_config)
    _reads(house, _on_the_way(last, house.now), 10, 0)
    assert house.now < last.fade_end
    assert house.brain.state.overrides[TV].is_off
    if restart_again:
        _restart_waiting_for_sensor(house, sensor="bar_epp")
        house.step(SensorEvent("bar_epp", occupancy=True, pir=False))
    house.wait(seconds=40)
    house.step(SensorEvent("bar_epp", occupancy=True, pir=True))
    house.wait(seconds=40)
    assert house.levels[TV] == 0 and house.brain.state.overrides[TV].is_off


def test_an_untouched_fade_read_in_one_step_in_the_unread_wait_is_no_hand(house_config):
    house, last = _fading_in_the_unread_wait(house_config)
    first = _on_the_way(last, house.now)
    _reads(house, first, first - 3, 0)
    assert TV not in house.brain.state.overrides
    house.wait(seconds=40)
    house.step(SensorEvent("bar_epp", occupancy=True, pir=True))
    house.wait(seconds=40)
    assert house.levels[TV] > 0


def test_shadow_records_no_hand_for_a_dim_then_off_in_the_unread_wait(house_config):
    house, last = _fading_in_the_unread_wait(replace(house_config, shadow=True))
    _reads(house, _on_the_way(last, house.now), 10, 0)
    assert TV not in house.brain.state.overrides


def test_a_dim_alone_in_the_unread_wait_is_held_and_the_room_starts(house_config):
    house, last = _fading_in_the_unread_wait(house_config)
    _reads(house, _on_the_way(last, house.now), 10)
    assert "living_room" not in house.brain.volatile.rooms_awaiting_lights
    assert not house.brain.volatile.dimmed_in_wait
    hold = house.brain.state.overrides[TV]
    assert (hold.level, hold.is_off) == (10, False) and house.levels[TV] == 10


# -- W1 after any gap: one rule for a switch-off DLS did not hear (spec 4.3) -------------------------------------
# The wake is 06:45, by the phone alarm or the fixed schedule, so its ramp starts at 06:15.


def _asleep_lamp_on(config, follow: bool) -> House:
    house = House(_wake_config(config, follow), _at(2, 22))
    house.step(AutomationEvent(True), SensorEvent(EPP, occupancy=True, pir=True))
    house.wait(minutes=5)
    if follow:
        _set_alarm(house, 6, 45)
    assert house.levels[BED] > 0
    return house


def _link_stays_down(house: House, until: datetime) -> None:
    while house.now < until:
        house.now = min(until, house.now + timedelta(seconds=10))
        house.brain.step(house.now, [])


def _reconnect(house: House) -> None:
    house.step(AutomationEvent(True), SnapEvent(house._reports()))
    house.snapped = house.now


def _switched_off_unheard(house: House, how: str, off_at: datetime, read_at: datetime) -> None:
    """The lamp goes off at `off_at` while the brain cannot hear it, and is first read at `read_at`."""
    house.run(off_at)
    if how == "restart":
        house.levels[BED] = 0
        house.now = house.snapped = read_at
        _restart(house)
        return
    house.step(LinkDownEvent())
    house.levels[BED] = 0
    if how == "restart_in_link_drop":
        saved = PersistedState.from_dict(house.brain.state.to_dict())
        house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
        house.step(
            PhoneEvent("p", True), *sensor_baseline("bar_epp"), *sensor_baseline("laundry_ep1"), sensor_link(EPP),
            SensorEvent(EPP, occupancy=True, pir=False),
        )
    _link_stays_down(house, read_at)
    _reconnect(house)


GAPS = ["link_drop", "restart", "restart_in_link_drop"]
FOLLOW = [pytest.param(True, id="phone_alarm"), pytest.param(False, id="fixed_schedule")]


@pytest.mark.parametrize("off_at, read_at", [
    pytest.param(_at(3, 6, 10), _at(3, 6, 20), id="across_the_ramp_start"),
    pytest.param(_at(3, 5, 0), _at(3, 5, 10), id="before_the_ramp_start"),
])
@pytest.mark.parametrize("how", GAPS)
@pytest.mark.parametrize("follow", FOLLOW)
def test_an_unheard_switch_off_from_before_the_wake_does_not_block_its_ramp(
    house_config, follow, how, off_at, read_at,
):
    house = _asleep_lamp_on(house_config, follow)
    _switched_off_unheard(house, how, off_at, read_at)
    house.run(_at(3, 6, 40))
    assert house.levels[BED] > 0 and BED not in house.brain.state.overrides


@pytest.mark.parametrize("how, first_read", [
    pytest.param("link_drop", _at(3, 6, 12), id="first_read_before_the_ramp_start"),
    pytest.param("link_drop", _at(3, 6, 18), id="first_read_after_it"),
    pytest.param("restart_in_link_drop", _at(3, 6, 18), id="first_read_in_the_ramp_start_step"),
    pytest.param("link_drop", _at(3, 7, 0), id="first_read_after_the_ramp"),
])
@pytest.mark.parametrize("follow", FOLLOW)
def test_a_second_link_drop_does_not_read_the_wake_as_a_hand(house_config, follow, how, first_read):
    house = _asleep_lamp_on(house_config, follow)
    _switched_off_unheard(house, how, _at(3, 6, 10), first_read)
    house.step(LinkDownEvent())
    _link_stays_down(house, first_read + timedelta(minutes=4))
    _reconnect(house)
    house.run(_at(3, 7, 20))
    assert house.levels[BED] > 0 and BED not in house.brain.state.overrides


@pytest.mark.parametrize("follow", FOLLOW)
def test_an_unheard_switch_off_from_before_a_fallback_wake_does_not_block_its_ramp(house_config, follow):
    house = _asleep_lamp_on(house_config, follow)
    house.step(SensorLostEvent(EPP))
    house.run(_at(3, 6, 0))
    house.hand(BED, 20)
    _switched_off_unheard(house, "link_drop", _at(3, 6, 10), _at(3, 6, 20))
    assert _room(house).occupancy == "wake" and _room(house).wake_session_day is None
    house.run(_at(3, 6, 40))
    assert house.levels[BED] > 0 and BED not in house.brain.state.overrides


@pytest.mark.parametrize("how", GAPS)
@pytest.mark.parametrize("follow", FOLLOW)
def test_a_wake_lit_lamp_switched_off_unheard_stays_off(house_config, follow, how):
    house = _asleep_lamp_on(house_config, follow)
    house.run(_at(3, 6, 25))
    _switched_off_unheard(house, how, house.now, _at(3, 6, 30))
    house.run(_at(3, 6, 45))
    ov = house.brain.state.overrides[BED]
    assert house.levels[BED] == 0 and (ov.kind, ov.is_off) == ("wake_hand", True)


@pytest.mark.parametrize("how", GAPS)
def test_an_unheard_switch_off_read_after_the_wake_is_still_a_hand_off(house_config, how):
    house = _asleep_lamp_on(house_config, True)
    _switched_off_unheard(house, how, _at(3, 6, 10), _at(3, 7, 50))
    house.run(_at(3, 8, 0))
    ov = house.brain.state.overrides[BED]
    assert house.levels[BED] == 0 and (ov.kind, ov.is_off) == ("hand", True)


@pytest.mark.parametrize("how", GAPS)
def test_a_withdrawn_wake_gives_back_the_switch_off_read_after_a_gap(house_config, how):
    house = _asleep_lamp_on(house_config, True)
    _switched_off_unheard(house, how, _at(3, 6, 10), _at(3, 6, 20))
    house.run(_at(3, 6, 30))
    assert house.levels[BED] > 0
    house.step(PhoneAlarmEvent(None, None, house.now))
    house.run(_at(3, 6, 40))
    assert house.levels[BED] == 0 and house.brain.state.overrides[BED].is_off


# -- the echo rule: an earlier reading counts only if it was on our fade's way ----------------------------------


def _explains(start: int, target: int, *reads: tuple[int, int]) -> bool:
    """Our 60 s fade from `start` to `target`: whether the last (second, level) read is ours, given the one before."""
    t0 = _at(2, 20)
    last = LastLevelCommand(start, target, t0, t0 + timedelta(seconds=60), "vacancy")
    *previous, report = [
        LightReport(TV, level, None, None, None, False, t0 + timedelta(seconds=sec)) for sec, level in reads
    ]
    return command_explains(report, last, *previous)


@pytest.mark.parametrize("start, target, reads", [
    pytest.param(40, 0, [(10, 80), (20, 60)], id="down_after_a_read_above_the_start"),
    pytest.param(40, 0, [(10, 10), (12, 20)], id="down_after_a_read_past_the_line"),
    pytest.param(20, 60, [(10, 10), (20, 15)], id="up_after_a_read_below_the_start"),
    pytest.param(20, 60, [(5, 55), (6, 40)], id="up_after_a_read_past_the_line"),
    pytest.param(40, 20, [(30, 10), (31, 25)], id="down_after_a_read_past_the_target"),
    pytest.param(40, 0, [(2, 41), (3, 42)], id="down_after_a_read_one_above_the_start"),
    pytest.param(20, 60, [(2, 19), (3, 18)], id="up_after_a_read_one_below_the_start"),
])
def test_a_read_that_was_not_on_the_way_explains_no_later_one(start, target, reads):
    assert not _explains(start, target, *reads)


@pytest.mark.parametrize("start, target, previous, back, onward", [
    pytest.param(40, 0, (20, 26), (25, 32), (25, 22), id="down"),
    pytest.param(20, 60, (20, 34), (25, 28), (25, 38), id="up"),
])
def test_a_read_on_the_way_is_what_a_later_one_must_not_turn_back_from(start, target, previous, back, onward):
    assert not _explains(start, target, previous, back)
    assert _explains(start, target, previous, onward)
    assert _explains(start, target, back)  # without the earlier read it is on the way


# -- the unread limit (2 min) and a held room: a lamp read lit is not faded off under a person (brief 442145) --------

UPSTAIRS = "upstairs"


def _walked_in_upstairs(config) -> House:
    """A walk-in into the bedroom: 337 is lit by the walk-in and the room is held by presence."""
    house = House(config, _at(2, 19))
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    house.wait(minutes=5)
    assert house.levels[BED] > 0 and _state_of(house, UPSTAIRS) == "people"
    return house


@pytest.mark.parametrize("how", ["report", "periodic_snap"])
def test_unread_limit_held_room_lit_read_keeps_light(house_config, how):
    """The reproduction from the review: restart with 337 unread, presence held, PIR false; 180 s later 337 reads at
    its lit level (by a level report, or by the 60 s SNAP). No command, the light stays on and the room is people."""
    house = _walked_in_upstairs(house_config)
    lit = house.levels[BED]
    _restart_with_unread(house, (BED,), present=EPP)
    house.wait(seconds=180)  # past the limit: the room has started, the light is still unread
    assert not house.brain.volatile.rooms_awaiting_lights
    house.sent.clear()
    if how == "report":
        _read(house, BED)
    else:
        house.unread.discard(BED)  # the next periodic SNAP carries the level
    house.wait(minutes=2)
    assert not _sent(house, BED), _sent(house, BED)
    assert house.levels[BED] == lit
    assert _state_of(house, UPSTAIRS) == "people"


@pytest.mark.parametrize("wait_s, hold", [(60, ("hand", 0)), (180, None)], ids=["within_limit", "after_limit"])
def test_unread_limit_held_room_read_off_is_as_on_main(house_config, wait_s, hold):
    """A lamp read off (0) in a held room: only lit reads are in scope of the fix (brief 442145), so a 0 read keeps
    a9a132a's result. Inside the limit it is a hand (judged by the reconcile); after the limit it is back from
    offline (spec 7.5): no hold, and nothing is sent."""
    house = _walked_in_upstairs(house_config)
    _restart_with_unread(house, (BED,), present=EPP)
    house.wait(seconds=wait_s)
    house.levels[BED] = 0
    house.sent.clear()
    _read(house, BED)
    house.wait(minutes=2)
    assert (house.levels[BED], _state_of(house, UPSTAIRS), _hold(house, BED), _sent(house, BED)) == (
        0, "vacant", hold, [],
    )


def test_unread_limit_held_room_never_read_walk_in_and_hand_still_work(house_config):
    """Living room: 331 never reads, its room is held. After the limit the other lamps still take a hand, and a walk-in
    after an empty spell still sends them their level. The unread lamp is listed `not readable`."""
    house = _waiting_living(house_config)
    house.wait(seconds=150)
    name = house_config.light_name(TV)
    assert _unreadable(house) == [f"{name} not readable"]
    house.hand(LEFT_LAMP, 40)
    assert _hold(house, LEFT_LAMP) == ("hand", 40)
    house.step(SensorEvent("bar_epp", occupancy=False, pir=False))
    house.wait(minutes=10)
    house.sent.clear()
    house.step(SensorEvent("bar_epp", occupancy=True, pir=True))
    house.wait(seconds=40)
    assert _sent(house, RIGHT_LAMP) and _sent(house, RIGHT_LAMP)[-1].value > 0, _sent(house, RIGHT_LAMP)
    assert _unreadable(house) == [f"{name} not readable"]


def test_unread_limit_held_room_empties_after_a_late_read_fades_the_lamp_as_usual(house_config):
    house = _walked_in_upstairs(house_config)
    _restart_with_unread(house, (BED,), present=EPP)
    house.wait(seconds=180)
    _read(house, BED)
    house.wait(minutes=2)
    assert _state_of(house, UPSTAIRS) == "people" and house.levels[BED] > 0
    house.sent.clear()
    house.step(SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(minutes=30)
    assert _state_of(house, UPSTAIRS) == "vacant"
    assert house.levels[BED] == 0 and _sent(house, BED)[-1].transition == "vacancy", _sent(house, BED)


def test_unread_limit_room_empties_before_the_late_read_fades_the_lamp_as_usual(house_config):
    house = _walked_in_upstairs(house_config)
    _restart_with_unread(house, (BED,), present=EPP)
    house.wait(seconds=60)
    house.step(SensorEvent(EPP, occupancy=False, pir=False))  # the sensors release the room inside the limit
    house.wait(minutes=3)
    assert _state_of(house, UPSTAIRS) == "vacant"
    house.sent.clear()
    _read(house, BED)
    house.wait(seconds=40)
    assert [c.transition for c in _sent(house, BED)] == ["vacancy"] and house.levels[BED] == 0


def test_unread_limit_room_empties_after_the_limit_before_the_read_fades_the_lamp(house_config):
    house = _walked_in_upstairs(house_config)
    _restart_with_unread(house, (BED,), present=EPP)
    house.wait(seconds=180)  # the room has started held, the light is still unread
    house.step(SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(minutes=30)
    house.sent.clear()
    _read(house, BED)
    house.wait(seconds=40)
    assert [c.transition for c in _sent(house, BED)] == ["vacancy"] and house.levels[BED] == 0


@pytest.mark.parametrize("how", ["vacancy_and_walk_in", "rise_while_held", "fallback"])
def test_unread_limit_off_read_after_a_later_lit_period_is_no_hand(house_config, how):
    """The lamp stays unread into a later lit period, which sends it nothing. Read off then, it is back from offline
    (spec 7.5): no hold, and it gets the room's level."""
    house = _walked_in_upstairs(house_config)
    _restart_with_unread(house, (BED,), present=EPP)
    house.wait(seconds=180)
    house.levels[BED] = 0
    if how == "vacancy_and_walk_in":
        house.step(SensorEvent(EPP, occupancy=False, pir=False))
        house.wait(minutes=60)
        house.step(SensorEvent(EPP, occupancy=True, pir=True))
    elif how == "rise_while_held":
        house.step(SensorEvent(EPP, pir=False))
        house.step(SensorEvent(EPP, pir=True))
    else:
        house.step(SensorLostEvent(EPP))
    house.wait(minutes=5)
    assert _state_of(house, UPSTAIRS) == "people"
    house.sent.clear()
    _read(house, BED)
    house.wait(minutes=2)
    assert _hold(house, BED) is None and house.levels[BED] > 0
    assert [c.transition for c in _sent(house, BED)] == ["return"], _sent(house, BED)


@pytest.mark.parametrize("gap", ["link_drop", "automation_off"])
def test_unread_limit_hand_during_the_wait_survives_a_gap(house_config, gap):
    """A gap starts the 2 minutes again, but a hand set earlier in the wait is still one set during it."""
    house = _waiting_living(house_config)
    house.wait(seconds=30)
    house.hand(LEFT_LAMP, 40)
    if gap == "link_drop":
        house.step(LinkDownEvent())
        house.now += timedelta(minutes=3)
    else:
        house.step(AutomationEvent(False))
        house.wait(seconds=30)
    house.snapped = house.now
    house.step(AutomationEvent(True), SnapEvent(house._reports()))
    house.wait(minutes=4)
    assert "living_room" not in house.brain.volatile.rooms_awaiting_lights
    assert _hold(house, LEFT_LAMP) == ("hand", 40)


def test_unread_limit_empty_room_fades_a_lit_late_read_as_before(house_config):
    house = _walked_in_upstairs(house_config)
    house.step(SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(minutes=30)  # the walk-in lamp goes off, the room is vacant and empty
    assert house.levels[BED] == 0 and _state_of(house, UPSTAIRS) == "vacant"
    house.levels[BED] = 30  # lit by a hand the brain never heard, while it was down
    _restart_with_unread(house, (BED,), present=None)
    house.wait(seconds=180)
    assert _unreadable(house) == [f"{house_config.light_name(BED)} not readable"]
    house.sent.clear()
    _read(house, BED)
    house.wait(seconds=40)
    assert [c.transition for c in _sent(house, BED)] == ["vacancy"] and house.levels[BED] == 0


def test_unread_limit_link_drop_restarts_the_clock_after_the_reconcile_snapshot(house_config):
    """The wait counts only link-up time with a snapshot. A drop during the wait restarts it at the reconcile snapshot;
    a light already listed `not readable` stays listed."""
    house = _waiting_living(house_config)
    house.wait(seconds=90)  # inside the limit
    house.step(LinkDownEvent())
    house.now += timedelta(minutes=4)  # the link is down: no events, no snapshot
    house.snapped = house.now
    house.step(AutomationEvent(True), SnapEvent(house._reports()))  # the reconcile snapshot after reconnect
    house.wait(seconds=90)
    assert "living_room" in house.brain.volatile.rooms_awaiting_lights
    house.wait(seconds=40)
    assert "living_room" not in house.brain.volatile.rooms_awaiting_lights
    assert _unreadable(house) == [f"{house_config.light_name(TV)} not readable"]


def test_unread_limit_held_room_read_lit_after_a_link_drop_keeps_light(house_config):
    """The link drops after the limit with the light still unread. The reconcile SNAP reads it lit: no command, and the
    room is people (the room hold that the drop did not release)."""
    house = _walked_in_upstairs(house_config)
    _restart_with_unread(house, (BED,), present=EPP)
    house.wait(seconds=180)
    house.step(LinkDownEvent())
    house.now += timedelta(minutes=3)
    house.snapped = house.now
    house.sent.clear()
    house.unread.discard(BED)
    house.step(AutomationEvent(True), SnapEvent(house._reports()))  # the reconcile snapshot reads 337 lit
    house.wait(minutes=2)
    assert not _sent(house, BED), _sent(house, BED)
    assert _state_of(house, UPSTAIRS) == "people" and house.levels[BED] > 0


def test_unread_limit_unread_again_after_a_late_read_is_listed_and_not_judged_twice(house_config):
    """A late lit read is judged once (the mark goes at that read). Unread again later, the light is listed
    `not readable` after the limit, and nothing is sent: the room stays people and the lamp stays lit."""
    house = _walked_in_upstairs(house_config)
    lit = house.levels[BED]
    _restart_with_unread(house, (BED,), present=EPP)
    house.wait(seconds=180)
    _read(house, BED)
    house.wait(minutes=2)
    assert _state_of(house, UPSTAIRS) == "people" and house.levels[BED] == lit
    house.sent.clear()
    house.unread.add(BED)
    house.wait(minutes=3)
    assert not _sent(house, BED), _sent(house, BED)
    assert _state_of(house, UPSTAIRS) == "people" and house.levels[BED] == lit
    assert _unreadable(house) == [f"{house_config.light_name(BED)} not readable"]


def test_unread_limit_second_lit_read_and_a_restart_after_it_change_nothing(house_config):
    """Once a late lit read has resumed the held room, a second identical lit read, and then a restart with the light
    readable and presence still there, send no command: the room stays people and the lamp stays lit."""
    house = _walked_in_upstairs(house_config)
    lit = house.levels[BED]
    _restart_with_unread(house, (BED,), present=EPP)
    house.wait(seconds=180)
    _read(house, BED)
    house.wait(minutes=2)
    _read(house, BED)  # the same lit level again
    house.wait(minutes=1)
    assert not _sent(house, BED) and _state_of(house, UPSTAIRS) == "people" and house.levels[BED] == lit
    house.sent.clear()
    _restart_with_unread(house, (), present=EPP)
    house.wait(minutes=3)
    assert not _sent(house, BED), _sent(house, BED)
    assert _state_of(house, UPSTAIRS) == "people" and house.levels[BED] == lit


def test_unread_limit_held_room_lit_report_ahead_of_the_reconcile_snapshot_waits_for_it(house_config):
    """A lit report that arrives after the reconnect but before the reconcile snapshot does not resume the room: the
    snapshot is judged against the room as it was (spec 9.3). The snapshot then finds the lamp lit: no command."""
    house = _walked_in_upstairs(house_config)
    _restart_with_unread(house, (BED,), present=EPP)
    house.wait(seconds=180)
    house.step(LinkDownEvent())
    house.now += timedelta(minutes=3)
    house.snapped = house.now
    house.sent.clear()
    house.unread.discard(BED)
    house.step(AutomationEvent(True), LightReportEvent(house._report(BED)))  # ahead of the snapshot
    assert _state_of(house, UPSTAIRS) == "vacant" and not _sent(house, BED)
    house.step(SnapEvent(house._reports()))
    house.wait(minutes=2)
    assert not _sent(house, BED), _sent(house, BED)
    assert _state_of(house, UPSTAIRS) == "people" and house.levels[BED] > 0


def test_unread_limit_restart_before_the_reconcile_snapshot_changes_nothing(house_config):
    """A lit read ahead of the reconcile snapshot, then a restart before that snapshot: the marks are volatile, so the new
    brain starts the room from the snapshot and the lamp reads lit there. No command; the room stays people."""
    house = _walked_in_upstairs(house_config)
    _restart_with_unread(house, (BED,), present=EPP)
    house.wait(seconds=180)
    house.step(LinkDownEvent())
    house.now += timedelta(minutes=3)
    house.snapped = house.now
    house.sent.clear()
    house.unread.discard(BED)
    house.step(AutomationEvent(True), LightReportEvent(house._report(BED)))  # lit, ahead of the snapshot
    saved = PersistedState.from_dict(house.brain.state.to_dict())
    house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
    baselines = [e for sid in SENSORS for e in sensor_baseline(sid, occupied=sid == EPP)]
    house.step(PhoneEvent("p", True), *baselines)
    house.step(SnapEvent(house._reports()))
    house.wait(minutes=2)
    assert not _sent(house, BED), _sent(house, BED)
    assert _state_of(house, UPSTAIRS) == "people" and house.levels[BED] > 0


def _late_read_by(house, how: str, value: str) -> None:
    """The unread lamp (337) is read after the limit by `how`: a level report, the periodic snapshot, the reconcile
    snapshot after a link drop, or a report that arrives ahead of that reconcile snapshot. `value` is `lit` or `off`."""
    if value == "off":
        house.levels[BED] = 0
    if how == "report":
        _read(house, BED)
    elif how == "periodic_snap":
        house.unread.discard(BED)  # the next periodic snapshot carries the level
    else:
        house.step(LinkDownEvent())
        house.now += timedelta(minutes=3)
        house.snapped = house.now
        house.unread.discard(BED)
        if how == "reconcile_snap":
            house.step(AutomationEvent(True), SnapEvent(house._reports()))
        else:  # report_ahead_of_snap
            house.step(AutomationEvent(True), LightReportEvent(house._report(BED)))
            house.step(SnapEvent(house._reports()))


@pytest.mark.parametrize("value, how", [
    ("lit", "report"), ("lit", "periodic_snap"), ("lit", "reconcile_snap"), ("lit", "report_ahead_of_snap"),
    ("off", "report"), ("off", "periodic_snap"), ("off", "reconcile_snap"), ("off", "report_ahead_of_snap"),
])
def test_unread_limit_held_room_late_read_by_each_source_keeps_the_brief_result(house_config, value, how):
    """Read after the limit in a held room, by each source. A lit read keeps the lamp on with no command (the fix). A 0
    read keeps a9a132a's result: back from offline (7.5), no hold, nothing sent."""
    house = _walked_in_upstairs(house_config)
    lit = house.levels[BED]
    _restart_with_unread(house, (BED,), present=EPP)
    house.wait(seconds=180)
    house.sent.clear()
    _late_read_by(house, how, value)
    house.wait(minutes=2)
    assert BED not in house.brain.volatile.pending_reconcile and BED not in house.brain._unlit_at_start
    if value == "lit":
        assert not _sent(house, BED), _sent(house, BED)
        assert house.levels[BED] == lit and _state_of(house, UPSTAIRS) == "people"
    else:
        # a9a132a's result by source: a 0 from the reconcile snapshot after a link drop is a hand (as on main), any
        # other 0 read after the limit is back from offline (no hold)
        hold = ("hand", 0) if how == "reconcile_snap" else None
        assert (house.levels[BED], _state_of(house, UPSTAIRS), _hold(house, BED), _sent(house, BED)) == (
            0, "vacant", hold, [],
        )


@pytest.mark.parametrize("wait_s", [60, 180], ids=["inside_the_limit", "after_the_limit"])
def test_unread_limit_held_room_lit_report_keeps_the_lamp_inside_and_after_the_limit(house_config, wait_s):
    """The same lit read, inside the 2 minute limit (60 s) and after it (180 s): no command, room people."""
    house = _walked_in_upstairs(house_config)
    lit = house.levels[BED]
    _restart_with_unread(house, (BED,), present=EPP)
    house.wait(seconds=wait_s)
    house.sent.clear()
    _read(house, BED)
    house.wait(minutes=2)
    assert not _sent(house, BED), _sent(house, BED)
    assert house.levels[BED] == lit and _state_of(house, UPSTAIRS) == "people"


def test_unread_limit_empty_at_start_and_held_at_the_read_keeps_a_lit_lamp(house_config):
    """The room starts empty (no presence) with the lamp unread. Presence comes back (a walk-in) before the limit ends,
    and the lamp is read lit after it: the lamp is not switched off."""
    house = _walked_in_upstairs(house_config)
    _restart_with_unread(house, (BED,), present=None)
    house.wait(seconds=60)
    house.step(SensorEvent(EPP, occupancy=True, pir=True))  # held at the read, empty at the start
    house.wait(seconds=150)
    house.sent.clear()
    house.levels[BED] = house.levels[BED] or 30
    _read(house, BED)
    house.wait(minutes=2)
    _no_switch_off(house, BED)
    assert house.levels[BED] > 0 and _state_of(house, UPSTAIRS) == "people"


def test_unread_limit_level_12_lit_read_keeps_light(house_config):
    """The brief's reproduction at its own level: the walk-in lamp is at 12. Read lit after the limit: no command,
    the lamp stays at 12 and the room is people (not vacant)."""
    house = _walked_in_upstairs(house_config)
    house.levels[BED] = 12
    _restart_with_unread(house, (BED,), present=EPP)
    house.wait(seconds=180)
    house.sent.clear()
    _read(house, BED)
    house.wait(minutes=2)
    assert not _sent(house, BED), _sent(house, BED)
    assert house.levels[BED] == 12 and _state_of(house, UPSTAIRS) == "people"


def test_unread_limit_listed_light_stays_listed_through_a_link_drop(house_config):
    """A light already listed `not readable` stays listed through a link drop and the reconcile snapshot, until it reads."""
    house = _waiting_living(house_config)
    name = house_config.light_name(TV)
    house.wait(seconds=180)
    assert _unreadable(house) == [f"{name} not readable"]
    house.step(LinkDownEvent())
    assert _unreadable(house) == [f"{name} not readable"]
    house.now += timedelta(minutes=4)
    house.snapped = house.now
    house.step(AutomationEvent(True), SnapEvent(house._reports()))
    house.wait(seconds=60)
    assert _unreadable(house) == [f"{name} not readable"]
    _read(house, TV)
    house.wait(seconds=10)
    assert _unreadable(house) == []


def test_unread_limit_fallback_after_the_limit_keeps_a_late_lit_lamp(house_config):
    """The held room goes to fallback after the limit (sensor down): a late lit read leaves the lamp as it is, with no
    command (spec 4.4: a room in fallback keeps its lights as they are)."""
    house = _walked_in_upstairs(house_config)
    _restart_with_unread(house, (BED,), present=EPP)
    house.wait(seconds=180)
    house.step(SensorLostEvent(EPP))
    house.wait(minutes=4)
    house.sent.clear()
    _read(house, BED)
    house.wait(minutes=2)
    assert not _sent(house, BED), _sent(house, BED)
    assert house.levels[BED] > 0


def test_unread_limit_walk_in_ends_the_wait_and_a_late_lit_read_is_not_faded(house_config):
    """A walk-in ends the wait at once (a sensor rise, limit 1). The room is people; the unread lamp's later lit read
    is never sent a switch-off."""
    house = _waiting_living(house_config)
    house.wait(seconds=30)
    house.step(SensorEvent("bar_epp", occupancy=True, pir=True))
    house.wait(seconds=40)
    assert _state_of(house, "living_room") == "people" and not house.brain.volatile.rooms_awaiting_lights
    house.sent.clear()
    house.levels[TV] = 30
    _read(house, TV)
    house.wait(seconds=40)
    assert not [c for c in _sent(house, TV) if c.value == 0], _sent(house, TV)
    assert _state_of(house, "living_room") == "people"


def test_unread_limit_wake_open_at_restart_gives_no_wait_and_a_late_lit_read_keeps_light(house_config):
    """A wake session is open at the restart with the lamp unread: the room does not wait, starts with the lamp counted
    as not lit, and a later lit read sends nothing."""
    house = _asleep_lamp_on(house_config, True)
    house.run(_at(3, 6, 30))
    _restart_with_unread(house, (BED,), present=EPP)
    assert "upstairs" not in house.brain.volatile.rooms_awaiting_lights
    house.wait(seconds=30)
    lvl = house.levels[BED]
    house.sent.clear()
    _read(house, BED)
    house.wait(minutes=3)
    assert not _sent(house, BED), _sent(house, BED)
    assert house.levels[BED] == lvl and _state_of(house, UPSTAIRS) == "people"


def test_unread_limit_automation_off_and_on_restarts_the_clock(house_config):
    """Automation off (under the limit) and back on is a reconcile snapshot: the 2 minutes of the room wait run again
    from it, so the wait is not over 60 s after Automation comes back on."""
    house = _waiting_living(house_config)
    house.wait(seconds=60)
    house.step(AutomationEvent(False))
    house.wait(seconds=30)
    house.step(AutomationEvent(True), SnapEvent(house._reports()))
    house.snapped = house.now
    house.wait(seconds=119)
    assert "living_room" in house.brain.volatile.rooms_awaiting_lights
    house.wait(seconds=1)
    assert "living_room" not in house.brain.volatile.rooms_awaiting_lights


def test_unread_limit_empty_room_fades_its_other_lights_and_the_unread_one_on_its_read(house_config):
    """Empty living room, lamps on, the TV unread at the restart: after the limit the room starts vacant and the readable
    lamps fade as before. The TV stays listed `not readable` and is faded when it is read lit (spec 9.3)."""
    house = _living_evening(house_config)
    house.step(SensorEvent("bar_epp", occupancy=False, pir=False))
    house.wait(minutes=3)
    house.levels.update({lid: 30 for lid in LIVING})  # on, lit while the brain was down; the room is empty
    saved_levels = {lid: house.levels[lid] for lid in LIVING}
    _restart_with_unread(house, (TV,), present=None)
    house.wait(minutes=3)
    assert _unreadable(house) == [f"{house_config.light_name(TV)} not readable"]
    assert house.brain.state.rooms["living_room"].occupancy == "vacant"
    assert house.levels[LEFT_LAMP] == 0 and house.levels[RIGHT_LAMP] == 0, house.levels
    house.sent.clear()
    _read(house, TV)
    house.wait(seconds=40)
    assert _sent(house, TV) and _sent(house, TV)[-1].value == 0, _sent(house, TV)
    assert not _unreadable(house) and saved_levels[TV] > 0


# -- claim 2062: the late read of a held room's lamp is judged by the state at the read (brief 442145, fix round) ----

def _walked_in_living(config, at: datetime) -> House:
    """The living room lit by a walk-in at `at` (Bar EPP sees someone)."""
    house = House(config, at)
    house.step(SensorEvent("bar_epp", occupancy=True, pir=True))
    house.wait(minutes=10)
    assert all(house.levels[lid] > 0 for lid in LIVING)
    return house


def _tv_lit_late_read(house: House) -> None:
    """The TV lamp (unread at the restart) is read at the level it has (lit)."""
    house.levels[TV] = house.levels[TV] or 30
    house.sent.clear()
    _read(house, TV)
    house.wait(minutes=2)


def _no_switch_off(house: House, lid: int) -> None:
    assert not [c for c in _sent(house, lid) if c.value == 0], _sent(house, lid)


@pytest.mark.parametrize("at", [_at(2, 19), _at(2, 23, 40)], ids=["in_hours", "outside_hours"])
def test_unread_limit_fallback_late_read_keeps_a_hand_on_another_lamp(house_config, at):
    """Review 2 (fallback), the repro: walk in, release, set all three lamps to 0, restart with the TV unread and
    presence held, lose the sensor (fallback), hand LEFT to 70, then the TV reads lit. The hand stays."""
    house = _walked_in_living(house_config, at)
    house.step(SensorEvent("bar_epp", occupancy=False, pir=False))
    house.wait(minutes=3)
    for lid in LIVING:
        house.hand(lid, 0)
    _restart_with_unread(house, (TV,), present="bar_epp")
    house.wait(minutes=3)
    house.step(SensorLostEvent("bar_epp"))
    house.wait(minutes=5)
    assert house.brain.occupancy.room_mode(house_config.rooms["living_room"]) == "fallback"
    house.hand(LEFT_LAMP, 70)
    assert _hold(house, LEFT_LAMP) == ("hand", 70)
    house.sent.clear()
    _tv_lit_late_read(house)
    assert _hold(house, LEFT_LAMP) == ("hand", 70) and house.levels[LEFT_LAMP] == 70
    assert not _sent(house, LEFT_LAMP), _sent(house, LEFT_LAMP)


def test_unread_limit_fallback_late_read_without_hours_is_as_on_main(house_config):
    """Fallback result as on main (brief 442145: fallback keeps a9a132a's result). A held room without `hours` that the
    sensors lose is vacant in fallback; a late lit read of its unread lamp then takes the vacant path (faded at the
    read). The hand on another lamp is kept."""
    living = replace(house_config.rooms["living_room"], hours=None)
    config = replace(house_config, rooms={**house_config.rooms, "living_room": living})
    house = _walked_in_living(config, _at(2, 19))
    house.step(SensorEvent("bar_epp", occupancy=True, pir=False))
    _restart_with_unread(house, (TV,), present="bar_epp")
    house.wait(minutes=3)
    house.step(SensorLostEvent("bar_epp"))
    house.wait(minutes=5)
    house.hand(LEFT_LAMP, 70)
    house.sent.clear()
    _read(house, TV)
    house.wait(minutes=2)
    assert _hold(house, LEFT_LAMP) == ("hand", 70) and house.levels[LEFT_LAMP] == 70
    assert [(c.value, c.transition) for c in _sent(house, TV)] == [(0, "vacancy")], _sent(house, TV)
    assert _state_of(house, "living_room") == "vacant"


def test_unread_limit_fallback_starting_in_the_step_the_wait_ends_keeps_a_hand(house_config):
    """The sensor is lost in the wait: its 3 min grace ends the wait and starts fallback in the same step. A hand on
    another lamp then a late lit read: the hand stays and the lamp is not switched off."""
    house = _walked_in_living(house_config, _at(2, 19))
    house.step(SensorEvent("bar_epp", occupancy=True, pir=False))
    house.wait(minutes=1)
    _restart_with_unread(house, (TV,), present="bar_epp")
    house.wait(seconds=30)
    house.step(SensorLostEvent("bar_epp"))
    house.wait(minutes=3, seconds=30)
    assert house.brain.occupancy.room_mode(house_config.rooms["living_room"]) == "fallback"
    house.hand(LEFT_LAMP, 70)
    _tv_lit_late_read(house)
    assert _hold(house, LEFT_LAMP) == ("hand", 70) and house.levels[LEFT_LAMP] == 70
    _no_switch_off(house, TV)


@pytest.mark.parametrize("how", ["lit", "dark_held", "empty"])
def test_unread_limit_sensor_return_late_read_is_judged_by_the_room_at_the_read(house_config, how):
    """Review 2 (sensor return): the TV is unread through a sensor drop, and the sensor returns. A lit read after the
    return keeps the lamp (the room is held: with a lit lamp at the return, or with none) and the room is `people`.
    Empty: no presence at the return, so the lit read fades the lamp as usual."""
    house = _walked_in_living(house_config, _at(2, 23, 40))
    house.hand(LEFT_LAMP, 0)
    house.hand(RIGHT_LAMP, 0)
    house.step(SensorEvent("bar_epp", occupancy=True, pir=False))
    _restart_with_unread(house, (TV,), present="bar_epp")
    house.wait(minutes=3)
    house.step(SensorLostEvent("bar_epp"))
    house.wait(minutes=5)
    if how == "lit":
        house.hand(LEFT_LAMP, 40)  # a readable lamp on at the return: the room returns lit
    house.sent.clear()
    house.step(sensor_link("bar_epp"), SensorEvent("bar_epp", occupancy=how != "empty", pir=False))
    house.wait(minutes=2 if how != "empty" else 40)  # an empty room is vacant only after its off delay
    if how != "empty":
        assert not [c for c in _sent(house, TV) if c.value == 0], _sent(house, TV)
        _tv_lit_late_read(house)
        _no_switch_off(house, TV)
        assert house.levels[TV] > 0 and _state_of(house, "living_room") == "people"
    else:
        _tv_lit_late_read(house)
        assert [c.transition for c in _sent(house, TV)] == ["vacancy"] and house.levels[TV] == 0, _sent(house, TV)
        assert _state_of(house, "living_room") == "vacant"


def test_unread_limit_sensor_return_late_zero_is_back_from_offline(house_config):
    """Review 2 (sensor return, walk-in): the sensor comes back with a walk-in. The TV, unread through the drop, is read
    at 0: it is back from offline (spec 7.5), not a hand, so no hand hold is recorded (as on main)."""
    house = _walked_in_living(house_config, _at(2, 23, 40))
    house.hand(LEFT_LAMP, 0)
    house.hand(RIGHT_LAMP, 0)
    house.step(SensorEvent("bar_epp", occupancy=True, pir=False))
    _restart_with_unread(house, (TV,), present="bar_epp")
    house.wait(minutes=3)
    house.step(SensorLostEvent("bar_epp"))
    house.wait(minutes=5)
    house.hand(LEFT_LAMP, 40)
    house.step(sensor_link("bar_epp"), SensorEvent("bar_epp", occupancy=True, pir=True))
    house.wait(minutes=2)
    house.levels[TV] = 0
    house.sent.clear()
    _read(house, TV)
    house.wait(minutes=2)
    assert _hold(house, TV) is None, _hold(house, TV)
    assert [c.transition for c in _sent(house, TV)] == ["return"] and house.levels[TV] > 0, _sent(house, TV)


def test_unread_limit_wake_claim_late_zero_is_back_from_offline(house_config):
    """Review 2 (wake): a wake claim makes the room `people` with no transition. The upstairs TV-equivalent lamp (337)
    is unread through the night; its read at 0 after the ramp is back from offline: no hand hold, nothing in
    `wake_cleared_holds` (as on main)."""
    house = _asleep_lamp_on(house_config, True)
    house.run(_at(3, 6, 20))
    house.unread.add(BED)
    house.step(SensorEvent(EPP, occupancy=True, pir=False))
    _restart_with_unread(house, (BED,), present=EPP)
    house.wait(seconds=150)
    house.deaf.add(BED)  # the SETs of the ramp are lost
    house.run(_at(3, 6, 35))
    house.levels[BED] = 0
    house.deaf.discard(BED)
    house.sent.clear()
    _read(house, BED)
    house.wait(minutes=2)
    assert _hold(house, BED) is None, _hold(house, BED)
    assert BED not in _room(house).wake_cleared_holds, _room(house).wake_cleared_holds


def test_unread_limit_released_then_presence_again_keeps_a_late_lit_lamp(house_config):
    """Released after the limit, then presence again with no walk-in edge (no PIR): the late lit read keeps the lamp."""
    house = _walked_in_upstairs(house_config)
    _restart_with_unread(house, (BED,), present=EPP)
    house.wait(seconds=180)
    house.step(SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(minutes=3)
    house.step(SensorEvent(EPP, occupancy=True, pir=False))
    house.wait(minutes=2)
    house.levels[BED] = house.levels[BED] or 30
    house.sent.clear()
    _read(house, BED)
    house.wait(minutes=2)
    _no_switch_off(house, BED)
    assert house.levels[BED] > 0 and _state_of(house, UPSTAIRS) == "people"


@pytest.mark.parametrize("how", ["released", "empty_at_start"])
def test_unread_limit_empty_then_sensor_lost_fades_a_late_lit_lamp(house_config, how):
    """The sensor reports the room empty, then drops: it cannot say, but has reported nobody since. The late lit read
    keeps the vacancy path, with no hold (50 is not the walk-in's level)."""
    house = _walked_in_upstairs(house_config)
    _restart_with_unread(house, (BED,), present=EPP if how == "released" else None)
    house.wait(seconds=180)
    if how == "released":
        house.step(SensorEvent(EPP, occupancy=False, pir=False))
        house.wait(minutes=30)
    house.step(SensorLostEvent(EPP))
    house.wait(seconds=30)
    house.levels[BED] = 50
    house.sent.clear()
    _read(house, BED)
    house.wait(seconds=60)
    assert (house.levels[BED], _state_of(house, UPSTAIRS), _hold(house, BED)) == (0, "vacant", None)
    assert [c.transition for c in _sent(house, BED)] == ["vacancy"], _sent(house, BED)


def test_unread_limit_presence_after_empty_then_sensor_lost_keeps_a_late_lit_lamp(house_config):
    """Presence reported again after the empty report, then the sensor drops: the room is held as before the drop."""
    house = _walked_in_upstairs(house_config)
    _restart_with_unread(house, (BED,), present=EPP)
    house.wait(seconds=180)
    house.step(SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(minutes=3)
    house.step(SensorEvent(EPP, occupancy=True, pir=False))
    house.step(SensorLostEvent(EPP))
    house.wait(seconds=30)
    house.levels[BED] = 50
    house.sent.clear()
    _read(house, BED)
    house.wait(seconds=60)
    _no_switch_off(house, BED)
    assert house.levels[BED] == 50 and _state_of(house, UPSTAIRS) == "people"


def test_unread_limit_walk_in_before_the_read_keeps_a_late_lit_lamp(house_config):
    """Released after the limit, then a walk-in (a PIR rise) before the lit read: the room is people and the lamp is not
    switched off, with no hold left from the wait."""
    house = _walked_in_upstairs(house_config)
    _restart_with_unread(house, (BED,), present=EPP)
    house.wait(seconds=180)
    house.step(SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(minutes=3)
    house.step(SensorEvent(EPP, occupancy=True, pir=True))
    house.wait(minutes=2)
    assert _state_of(house, UPSTAIRS) == "people"
    house.levels[BED] = house.levels[BED] or 30
    house.sent.clear()
    _read(house, BED)
    house.wait(minutes=2)
    _no_switch_off(house, BED)
    assert _state_of(house, UPSTAIRS) == "people"


def test_unread_limit_walk_in_in_the_read_step_keeps_a_late_lit_lamp(house_config):
    """Released after the limit, then the walk-in and the lit read come in the same step: the lamp is not switched off."""
    house = _walked_in_upstairs(house_config)
    _restart_with_unread(house, (BED,), present=EPP)
    house.wait(seconds=180)
    house.step(SensorEvent(EPP, occupancy=False, pir=False))
    house.wait(minutes=3)
    house.levels[BED] = 30
    house.unread.discard(BED)
    house.sent.clear()
    house.step(SensorEvent(EPP, occupancy=True, pir=True), LightReportEvent(house._report(BED)))
    house.wait(minutes=2)
    _no_switch_off(house, BED)
    assert _state_of(house, UPSTAIRS) == "people" and house.levels[BED] > 0


def test_unread_limit_arrival_keeps_a_late_lit_lamp(house_config):
    """Held living room, the lamp unread past the limit; an arrival (Home forced for 15 min) and then the lit read: the
    lamp is not switched off."""
    house = _walked_in_living(house_config, _at(2, 19))
    house.step(SensorEvent("bar_epp", occupancy=True, pir=False))
    _restart_with_unread(house, (TV,), present="bar_epp")
    house.wait(seconds=180)
    house.step(ArrivalTriggerEvent(reason="test"))
    house.wait(minutes=1)
    _tv_lit_late_read(house)
    _no_switch_off(house, TV)
    assert house.levels[TV] > 0 and _state_of(house, "living_room") == "people"


def test_unread_limit_robot_room_late_read_is_main_path(house_config):
    """The laundry room with its robot in it and nobody sensed: the unread lamp's late lit read does not switch the lamp
    off while the robot is there (as on main)."""
    house = House(house_config, _at(2, 18))
    house.step(RobotEvent("laundry", True))
    house.levels[LAUNDRY] = 35
    house.wait(minutes=2)
    assert _state_of(house, "laundry") in ("robot", "vacant")
    _restart_with_unread(house, (LAUNDRY,), present=None)
    house.wait(seconds=180)
    house.sent.clear()
    _read(house, LAUNDRY)
    house.wait(minutes=2)
    _no_switch_off(house, LAUNDRY)
    assert house.levels[LAUNDRY] == 35


def test_unread_limit_two_unread_lamps_are_judged_on_their_own_reads(house_config):
    """Two lamps unread at the start of a held living room. One reads lit after the limit; the other reads a minute
    later. Each is kept on its own read, and neither is switched off."""
    house = _walked_in_living(house_config, _at(2, 19))
    house.step(SensorEvent("bar_epp", occupancy=True, pir=False))
    _restart_with_unread(house, (TV, LEFT_LAMP), present="bar_epp")
    house.wait(seconds=180)
    house.sent.clear()
    _tv_lit_late_read(house)
    assert _state_of(house, "living_room") == "people"
    house.wait(minutes=1)
    house.levels[LEFT_LAMP] = house.levels[LEFT_LAMP] or 30
    house.sent.clear()
    _read(house, LEFT_LAMP)
    house.wait(minutes=2)
    _no_switch_off(house, TV)
    _no_switch_off(house, LEFT_LAMP)
    assert house.levels[TV] > 0 and house.levels[LEFT_LAMP] > 0


def test_unread_limit_light_missing_from_the_snapshot_is_judged_when_read(house_config):
    """A periodic SNAP that leaves the TV out keeps it unread. Read lit later, it is kept as the read after the limit
    (no switch-off); the snapshot's omission does not decide anything."""
    house = _walked_in_living(house_config, _at(2, 19))
    house.step(SensorEvent("bar_epp", occupancy=True, pir=False))
    _restart_with_unread(house, (TV,), present="bar_epp")
    house.wait(seconds=180)
    house.step(SnapEvent([r for r in house._reports() if r.light_id != TV], reconcile=False))
    house.wait(minutes=1)
    house.sent.clear()
    _tv_lit_late_read(house)
    _no_switch_off(house, TV)
    assert house.levels[TV] > 0 and _state_of(house, "living_room") == "people"


def test_unread_limit_held_room_unread_lamp_left_out_of_the_snapshot_gets_no_fade_before_it_reads(house_config):
    """A held room's lamp, last known on and left out of the restart's snapshot (so it is not queued for the reconcile):
    its vacancy fade is not sent under presence. Nothing is sent to it until it reads; read lit, the room keeps it."""
    house = _walked_in_upstairs(house_config)
    assert house.brain.state.last_level_cmds[BED].target > 0
    saved = PersistedState.from_dict(house.brain.state.to_dict())
    house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
    house.unread = {BED}
    house.sent.clear()
    baselines = [e for sid in ("bar_epp", EPP, "laundry_ep1") for e in sensor_baseline(sid, occupied=sid == EPP)]
    house.step(PhoneEvent("p", True), *baselines, SnapEvent([r for r in house._reports() if r.light_id != BED]))
    house.wait(minutes=3)
    assert not _sent(house, BED), _sent(house, BED)
    _read(house, BED)
    house.wait(minutes=2)
    _no_switch_off(house, BED)
    assert _state_of(house, UPSTAIRS) == "people" and house.levels[BED] > 0


def test_unread_limit_held_room_lit_read_at_another_level_keeps_that_level(house_config):
    """The lamp reads lit at a level other than the room's own target: the late read keeps the level it reads, with no
    command (the read is judged against the lit room, not sent back to the target)."""
    house = _walked_in_upstairs(house_config)
    house.levels[BED] = 20
    _restart_with_unread(house, (BED,), present=EPP)
    house.wait(seconds=180)
    house.sent.clear()
    _read(house, BED)
    house.wait(minutes=2)
    assert not _sent(house, BED), _sent(house, BED)
    assert house.levels[BED] == 20 and _state_of(house, UPSTAIRS) == "people"
