"""A stale hand hold must not keep a light off: an Off pressed outside an assumed room's hours, and a tap off then
tap on back to the level DLS last sent."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from dls.brain import (
    AutomationEvent, Brain, LightReportEvent, LinkDownEvent, PhoneEvent, SceneEvent, SensorEvent, SnapEvent,
)
from dls.curve import HOME_TZ, resolve_time_expr
from dls.state import LightReport, OverrideRecord, PersistedState
from tests.conftest import sensor_baseline

LAMPS = (480, 478, 476)
LIVING = (331, 333, 335)
TV = 331
TICK = timedelta(seconds=30)


class House:
    """The real brain and an actuator that applies every SET at once and sends a SNAP every 60 s."""

    def __init__(self, config, t0: datetime) -> None:
        self.brain = Brain(config)
        self.now = self.snapped = t0
        self.levels = {lid: 0 for lid in config.watched_light_ids}
        self.step(
            SnapEvent(self._reports()), PhoneEvent("p", True),
            *sensor_baseline("bar_epp"), *sensor_baseline("bedroom_epp"), *sensor_baseline("laundry_ep1"),
        )

    def _report(self, lid: int, lifx: bool = False) -> LightReport:
        level = self.levels[lid]
        return LightReport(lid, level, level if lifx else None, None, None, lifx, self.now)

    def _reports(self) -> list[LightReport]:
        return [self._report(lid) for lid in self.levels]

    def step(self, *events):
        sets = [c for c in self.brain.step(self.now, list(events)) if c.kind == "SET"]
        for c in sets:
            self.levels[c.light_id] = c.value
        if sets:
            self.brain.step(self.now, [LightReportEvent(self._report(c.light_id)) for c in sets])
        return sets

    def run(self, until: datetime) -> None:
        while self.now < until:
            self.now = min(until, self.now + TICK)
            snap = self.now - self.snapped >= timedelta(seconds=60)
            if snap:
                self.snapped = self.now
            self.step(*([SnapEvent(self._reports(), reconcile=False)] if snap else []))

    def wait(self, **kwargs) -> None:
        self.run(self.now + timedelta(**kwargs))

    def hand(self, lid: int, level: int, *, lifx: bool = False) -> None:
        """A keypad or dimmer moves one load."""
        self.wait(seconds=10)
        self.levels[lid] = level
        self.step(LightReportEvent(self._report(lid, lifx)))

    def scene(self, name: str) -> None:
        """The keypad moves its own loads, then the S line arrives."""
        self.step(SceneEvent("Downstairs", name))
        self.wait(seconds=10)


def _at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=HOME_TZ)


def _lamps(house: House) -> dict[int, int]:
    return {lid: house.levels[lid] for lid in LAMPS}


def _normal_evening(config) -> dict[int, int]:
    house = House(config, _at(2, 15))
    house.run(_at(3, 18))
    levels = _lamps(house)
    assert all(levels.values()), levels
    return levels


# -- an Off pressed outside the hours ------------------------------------------------------------------------


@pytest.mark.parametrize("press", [_at(2, 23, 45), _at(3, 0, 30), _at(3, 8)], ids=["23:45", "00:30", "08:00"])
def test_off_pressed_outside_hours_does_not_keep_the_lamps_off_the_next_evening(house_config, press):
    normal = _normal_evening(house_config)
    house = House(house_config, _at(2, 15))
    house.run(press)
    house.scene("Off")
    house.run(_at(3, 15))  # still before the next hours start (sunset-60): the press holds, nothing comes on
    assert house.levels[480] == house.levels[476] == 0, _lamps(house)
    house.run(_at(3, 18))
    assert _lamps(house) == normal
    assert not set(LAMPS) & house.brain.state.overrides.keys()


@pytest.mark.parametrize("press", [_at(2, 16), _at(2, 22)], ids=["16:00", "22:00"])
def test_off_pressed_inside_hours_holds_to_hours_end_as_before(house_config, press):
    normal = _normal_evening(house_config)
    house = House(house_config, _at(2, 15))
    house.run(press)
    house.scene("Off")
    house.run(_at(2, 23, 29))
    assert house.levels[480] == house.levels[476] == 0, _lamps(house)
    assert house.brain.state.overrides[480].kind == "scene"
    house.run(_at(2, 23, 31))
    assert not set(LAMPS) & house.brain.state.overrides.keys()
    house.run(_at(3, 18))
    assert _lamps(house) == normal


def test_a_scene_level_set_outside_hours_stays_until_the_next_hours_start(house_config):
    normal = _normal_evening(house_config)
    house = House(house_config, _at(2, 15))
    house.run(_at(3, 0, 30))
    house.scene("Max")
    house.run(_at(3, 15))
    assert _lamps(house) == {lid: 100 for lid in LAMPS}
    house.run(_at(3, 18))
    assert _lamps(house) == normal


def test_a_hand_on_outside_hours_still_lasts(house_config):
    house = House(house_config, _at(2, 15))
    house.run(_at(3, 8))
    house.hand(480, 70)
    house.run(_at(3, 18))
    assert house.levels[480] == 70
    assert house.brain.state.overrides[480].kind == "hand_outside_hours"


def test_a_hand_on_then_off_outside_hours_leaves_no_hold(house_config):
    """The off returns to the 0 DLS last sent at hours end: it must still end the hand-on hold."""
    normal = _normal_evening(house_config)
    house = House(house_config, _at(2, 15))
    house.run(_at(3, 8))
    house.hand(480, 70)
    house.wait(minutes=2)
    house.hand(480, 0)
    assert 480 not in house.brain.state.overrides
    house.run(_at(3, 18))
    assert _lamps(house) == normal


@pytest.mark.parametrize("off_at", [_at(2, 23, 40), _at(3, 0, 30)], ids=["in_end_fade", "after_max"])
def test_a_snap_at_hours_start_does_not_renew_an_off_hold(house_config, off_at):
    """The 60 s SNAP repeats the off level. It is not a new hand, also when it is the first step of the hours."""
    normal = _normal_evening(house_config)
    house = House(house_config, _at(2, 15))
    house.run(off_at)
    if off_at.date() != _at(2, 15).date():
        house.scene("Max")
    house.hand(480, 0)
    start = resolve_time_expr(
        house_config.rooms["downstairs_lamps"].hours[0], _at(3, 15).date(),
        house_config.wake_workday, house_config.wake_weekend, location=house_config.location,
    )
    house.run(start - timedelta(seconds=1))
    assert house.brain.state.overrides[480].is_off
    house.now = start
    house.step(SnapEvent(house._reports(), reconcile=False))
    house.run(_at(3, 18))
    assert _lamps(house) == normal


# -- tap off, then tap on ------------------------------------------------------------------------------------


def _living(config) -> tuple[House, int]:
    house = House(config, _at(2, 18))
    house.step(SensorEvent("bar_epp", occupancy=True, pir=True))
    house.wait(minutes=10)
    level = house.levels[TV]
    assert level > 0 and house.brain.state.last_level_cmds[TV].target == level
    return house, level


def _leave_and_return(house: House, seconds: int) -> dict[int, int]:
    house.wait(seconds=10)
    house.step(SensorEvent("bar_epp", occupancy=False, pir=False))
    house.wait(seconds=seconds)
    house.step(SensorEvent("bar_epp", occupancy=True, pir=True))
    return {lid: house.levels[lid] for lid in LIVING}


@pytest.mark.parametrize("delta", [0, 1, 10], ids=["same", "within_1", "brighter"])
def test_tap_off_then_on_replaces_the_off_hold(house_config, delta):
    house, level = _living(house_config)
    house.hand(TV, 0)
    assert house.brain.state.overrides[TV].is_off
    house.wait(minutes=2)
    house.hand(TV, level + delta)
    ov = house.brain.state.overrides[TV]
    assert (ov.level, ov.is_off) == (level + delta, False)
    back = _leave_and_return(house, 100)
    assert back[TV] == level + delta and all(back.values()), back


def test_tap_off_then_on_then_return_after_the_grace_is_normal(house_config):
    house, level = _living(house_config)
    house.hand(TV, 0)
    house.hand(TV, level)
    back = _leave_and_return(house, 240)
    assert all(back.values()), back
    assert TV not in house.brain.state.overrides


def test_a_dimmed_light_set_back_to_the_dls_level_takes_that_level(house_config):
    house, level = _living(house_config)
    house.hand(TV, level + 20)
    house.hand(TV, level)
    assert house.brain.state.overrides[TV].level == level


def test_lifx_tap_on_at_the_dls_level_replaces_the_off_hold(house_config):
    house, level = _living(house_config)
    house.hand(TV, 0, lifx=True)
    house.wait(seconds=3)
    assert house.brain.state.overrides[TV].is_off
    house.hand(TV, level, lifx=True)
    house.wait(seconds=3)
    assert house.brain.state.overrides[TV].level == level


def test_a_repeated_report_does_not_turn_a_scene_hold_into_a_hand_hold(house_config):
    """Automation Off: the Off scene is held but not sent, so the lamp still shows DLS's last level."""
    house = House(house_config, _at(2, 15))
    house.run(_at(2, 18))
    before = _lamps(house)
    house.step(AutomationEvent(False))
    house.scene("Off")
    house.wait(minutes=3)
    assert _lamps(house) == before
    assert {lid: house.brain.state.overrides[lid].kind for lid in (480, 476)} == {480: "scene", 476: "scene"}
    assert house.brain.state.overrides[480].is_off


# -- our own late report is not a hand -----------------------------------------------------------------------

LOUNGE = 478


@pytest.mark.parametrize("lifx", [False, True], ids=["lutron", "lifx"])
def test_our_late_report_after_a_scene_window_does_not_become_a_hand(house_config, lifx):
    """S Off lands after a command to the Lounge Lamp but before its report: the window holds the lamp at its old
    level, then our own report arrives late."""
    house = House(house_config, _at(2, 15))
    while True:
        house.now += timedelta(seconds=1)
        sets = [c for c in house.brain.step(house.now, []) if c.kind == "SET" and c.light_id == LOUNGE]
        if sets:
            break
        assert house.now < _at(2, 17)
    target = sets[0].value
    assert target != house.levels[LOUNGE]
    house.now += timedelta(seconds=1)
    house.brain.step(house.now, [SceneEvent("Downstairs", "Off")])
    house.now += timedelta(seconds=6)
    house.brain.step(house.now, [])
    hold = house.brain.state.overrides[LOUNGE]
    assert (hold.kind, hold.level) == ("scene", house.levels[LOUNGE])

    house.levels[LOUNGE] = target
    for _ in range(2):  # the report, and for LIFX its second report
        house.now += timedelta(seconds=3)
        house.brain.step(house.now, [LightReportEvent(house._report(LOUNGE, lifx))])
    assert house.brain.state.overrides[LOUNGE] == hold


# -- tap off, then tap on while DLS cannot see it ------------------------------------------------------------


def _reconnect(house: House, how: str, *, unreadable: bool = False) -> None:
    """A link drop or a brain restart, then the reconcile SNAP. `unreadable`: the SNAP cannot read the TV light,
    and its level follows 10 s later."""
    house.wait(seconds=10)
    if how == "restart":
        saved = PersistedState.from_dict(house.brain.state.to_dict())
        house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
        first = [PhoneEvent("p", True), *sensor_baseline("bar_epp", occupied=True),
                 *sensor_baseline("bedroom_epp"), *sensor_baseline("laundry_ep1")]
    else:
        house.step(LinkDownEvent())
        first = [AutomationEvent(True)]
    reports = house._reports()
    if unreadable:
        reports = [replace(r, level=None) if r.light_id == TV else r for r in reports]
    house.step(*first, SnapEvent(reports))
    if unreadable:
        house.wait(seconds=10)
        house.step(LightReportEvent(house._report(TV)))
    house.wait(seconds=40)


@pytest.mark.parametrize("unreadable", [False, True], ids=["read", "unreadable_then_read"])
@pytest.mark.parametrize("how", ["link_drop", "restart"])
def test_tap_on_during_a_gap_ends_the_off_hold(house_config, how, unreadable):
    house, level = _living(house_config)
    house.hand(TV, 0)
    house.wait(minutes=2)
    house.levels[TV] = level  # the tap on: nobody hears the report
    _reconnect(house, how, unreadable=unreadable)
    assert TV not in house.brain.state.overrides
    back = _leave_and_return(house, 100)
    assert all(back.values()), back


def test_tap_on_during_a_gap_ends_an_off_hold_restored_without_a_command(house_config):
    """An off hold that came back with a return inside the grace has no saved command next to it."""
    house, level = _living(house_config)
    house.hand(TV, 0)
    _leave_and_return(house, 100)
    assert house.brain.state.overrides[TV].is_off and TV not in house.brain.state.last_level_cmds
    house.levels[TV] = level
    _reconnect(house, "link_drop")
    assert TV not in house.brain.state.overrides
    back = _leave_and_return(house, 100)
    assert all(back.values()), back


@pytest.mark.parametrize("how", ["link_drop", "restart"])
def test_an_off_hold_survives_a_gap_while_the_light_stays_off(house_config, how):
    house, _ = _living(house_config)
    house.hand(TV, 0)
    hold = house.brain.state.overrides[TV]
    house.wait(minutes=2)
    _reconnect(house, how)
    assert house.brain.state.overrides[TV] == hold and house.levels[TV] == 0


@pytest.mark.parametrize("how", ["link_drop", "restart"])
def test_an_unsent_scene_hold_survives_a_gap(house_config, how):
    """Automation Off: the Off scene is held but not sent, so the lamps still show DLS's last level."""
    house = House(house_config, _at(2, 15))
    house.run(_at(2, 18))
    before = _lamps(house)
    house.step(AutomationEvent(False))
    house.scene("Off")
    house.wait(minutes=1)
    holds = {lid: house.brain.state.overrides[lid] for lid in (480, 476)}
    _reconnect(house, how)
    assert {lid: house.brain.state.overrides[lid] for lid in (480, 476)} == holds
    assert _lamps(house) == before


def test_shadow_does_not_read_its_unsent_command_as_a_hand(house_config):
    """Decision [99]: shadow's last command is virtual, so a lit light says nothing about a hold."""
    house = House(replace(house_config, shadow=True), _at(2, 18))
    house.step(SensorEvent("bar_epp", occupancy=True, pir=True))
    house.wait(minutes=10)
    target = house.brain.state.last_level_cmds[TV].target
    assert target > 0
    hold = OverrideRecord(level=0, is_off=True, kind="hand", set_time=house.now)
    house.brain.state.overrides[TV] = hold
    house.levels[TV] = target
    house.step(LinkDownEvent())
    house.step(SnapEvent(house._reports()))
    house.wait(seconds=40)
    assert not house.brain.volatile.pending_reconcile
    assert house.brain.state.overrides[TV] == hold


def test_tap_on_while_the_room_reads_vacant_is_not_overwritten_by_the_saved_off_hold(house_config):
    """The walk-in inside the grace brings the saved hand levels back, but not over a newer hand."""
    house, level = _living(house_config)
    house.hand(TV, 0)
    house.wait(seconds=10)
    house.step(SensorEvent("bar_epp", occupancy=False, pir=False))
    house.wait(seconds=60)
    house.hand(TV, level)
    house.step(SensorEvent("bar_epp", occupancy=True, pir=True))
    ov = house.brain.state.overrides[TV]
    assert (ov.level, ov.is_off) == (level, False)
    house.wait(minutes=2)
    back = _leave_and_return(house, 100)
    assert all(back.values()), back
