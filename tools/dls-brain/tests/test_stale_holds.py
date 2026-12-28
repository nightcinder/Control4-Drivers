"""A stale hand hold must not keep a light off: an Off pressed outside an assumed room's hours, and a tap off then
tap on back to the level DLS last sent."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from dls.brain import (
    AutomationEvent, Brain, LightReportEvent, LinkDownEvent, PhoneAlarmEvent, PhoneEvent, SceneEvent, SensorEvent,
    SensorLinkEvent, SensorLostEvent,
    SnapEvent,
)
from dls.config import SceneConfig
from dls.curve import HOME_TZ, resolve_time_expr
from dls.feedback import handle_light_report, queue_snapshot, reconcile_light
from dls.override import snapshot_valid
from dls.state import (
    LastLevelCommand, LightReport, OverrideRecord, PersistedState, VacancySnapshot, VolatileState, load_state,
)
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
        self.deaf: set[int] = set()  # a SET never reaches these lamps
        self.deaf_to_off: set[int] = set()  # only a SET to 0 never reaches these
        self.sent: list = []
        self.unread: set[int] = set()  # these read `-` in every report
        self.levels = {lid: 0 for lid in config.watched_light_ids}
        self.step(
            SnapEvent(self._reports()), PhoneEvent("p", True),
            *sensor_baseline("bar_epp"), *sensor_baseline("bedroom_epp"), *sensor_baseline("laundry_ep1"),
        )

    def _report(self, lid: int, lifx: bool = False) -> LightReport:
        level = None if lid in self.unread else self.levels[lid]
        return LightReport(lid, level, level if lifx else None, None, None, lifx, self.now)

    def _reports(self) -> list[LightReport]:
        return [self._report(lid) for lid in self.levels]

    def step(self, *events):
        sets = [c for c in self.brain.step(self.now, list(events)) if c.kind == "SET"]
        self.sent += sets
        heard = [c for c in sets if c.light_id not in self.deaf and (c.value or c.light_id not in self.deaf_to_off)]
        for c in heard:
            self.levels[c.light_id] = c.value
        if heard:
            self.brain.step(self.now, [LightReportEvent(self._report(c.light_id)) for c in heard])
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


@pytest.mark.parametrize("press", [_at(2, 16, 10), _at(2, 22)], ids=["16:10", "22:00"])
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
    assert _hold(house, TV) == ("hand", level)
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
    assert _hold(house, TV) == ("hand", level)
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


# -- after a gap, a light read on ends like a live tap --------------------------------------------------------

LAMP = 480
BED = 337
MINUTE = timedelta(minutes=1)
GAPS = ("link_drop", "restart", "automation")
READS = ("read", "unreadable_then_read")


def _hold(house: House, lid: int) -> tuple[str, int] | None:
    ov = house.brain.state.overrides.get(lid)
    return None if ov is None else (ov.kind, ov.level)


def _off_copies(house: House, lid: int) -> list[str]:
    """Every stored copy of an off hold that could come back."""
    rs = house.brain.state.rooms[house.brain.config.lights_by_id[lid].room_id]
    stores = {
        "overrides": house.brain.state.overrides, "wake_cleared": rs.wake_cleared_holds,
        "snapshot": rs.snapshot.overrides if snapshot_valid(rs.snapshot, house.now) else {},
    }
    return [name for name, store in stores.items() if lid in store and store[lid].is_off]


class Case:
    """A house, the light under test, its room sensor and whether someone is in front of it."""

    def __init__(self, house: House, lid: int, sensor: str | None, *, present: bool) -> None:
        self.house, self.lid, self.sensor, self.present = house, lid, sensor, present
        last = house.brain.state.last_level_cmds.get(lid)
        self.level = last.target if last is not None else house.levels[lid]

    def presence(self, present: bool) -> SensorEvent:
        self.present = present
        return SensorEvent(self.sensor, occupancy=present, pir=present)

    def baselines(self) -> list:
        return [
            event for sid in ("bar_epp", "bedroom_epp", "laundry_ep1")
            for event in sensor_baseline(sid, occupied=sid == self.sensor and self.present)
        ]


def _occupied(config, *, off_delay: timedelta = timedelta(0)) -> Case:
    if off_delay:
        living = replace(config.profiles["living"], off_delay=off_delay)
        config = replace(config, profiles={**config.profiles, "living": living})
    house = House(config, _at(2, 18))
    house.step(SensorEvent("bar_epp", occupancy=True, pir=True))
    house.wait(minutes=10)
    case = Case(house, TV, "bar_epp", present=True)
    house.hand(TV, 0)
    house.wait(minutes=2)
    return case


def _clearing(config) -> Case:
    case = _occupied(config, off_delay=timedelta(minutes=30))
    case.house.step(case.presence(False))
    case.house.wait(seconds=30)
    assert case.house.brain.state.rooms["living_room"].occupancy == "clearing"
    return case


def _vacant(config) -> Case:
    case = _occupied(config)
    case.house.step(case.presence(False))
    case.house.wait(seconds=10)
    assert case.house.brain.state.rooms["living_room"].occupancy == "vacant"
    assert TV not in case.house.brain.state.overrides
    return case


def _lamp_off_in_end_fade(config) -> Case:
    house = House(config, _at(2, 22))
    house.run(_at(2, 23, 40))
    case = Case(house, LAMP, None, present=False)
    house.hand(LAMP, 0)
    assert _hold(house, LAMP) == ("end_fade_off", 0)
    house.wait(minutes=2)
    return case


def _after_end_fade(config) -> Case:
    case = _lamp_off_in_end_fade(config)
    case.house.run(_at(3, 0, 30))
    assert _hold(case.house, LAMP) == ("end_fade_off", 0)
    return case


def _wake_ramp(config) -> Case:
    """Bedtime off, then ten minutes into the next morning's ramp: the off hold is set aside."""
    house = House(config, _at(2, 22))
    house.step(SensorEvent("bedroom_epp", occupancy=True, pir=True))
    house.wait(minutes=5)
    assert house.levels[BED] > 0
    house.hand(BED, 0)
    house.step(PhoneAlarmEvent(_at(3, 6, 45), "com.google.android.deskclock", house.now))
    house.run(_at(3, 6, 25))
    rs = house.brain.state.rooms["upstairs"]
    assert house.levels[BED] > 0 and BED in rs.wake_cleared_holds and BED not in house.brain.state.overrides
    return Case(house, BED, "bedroom_epp", present=True)


def _wake_fading(config) -> Case:
    """The alarm is removed: the wake light is on its way out and the off hold is still set aside."""
    case = _wake_ramp(config)
    case.house.step(PhoneAlarmEvent(None, None, case.house.now))
    case.house.wait(seconds=30)
    assert BED in case.house.brain.state.rooms["upstairs"].wake_cleared_holds and case.house.levels[BED] > 0
    case.level = case.house.brain.state.last_level_cmds[BED].target
    return case


def _wake_withdrawn(config) -> Case:
    case = _wake_fading(config)
    case.house.wait(minutes=6)
    assert _hold(case.house, BED) == ("hand", 0) and case.house.levels[BED] == 0
    return case


SETUPS = {
    "occupied": _occupied, "clearing": _clearing, "vacant": _vacant, "end_fade": _lamp_off_in_end_fade,
    "after_end_fade": _after_end_fade, "wake_ramp": _wake_ramp, "wake_fading": _wake_fading,
    "wake_withdrawn": _wake_withdrawn,
}


@pytest.fixture(scope="module")
def setups(house_config):
    built: dict[str, Case] = {}

    def make(name: str) -> Case:
        if name not in built:
            # The fixture outlives the per-test monkeypatches, so build as a test would.
            built[name] = SETUPS[name](house_config)
        return deepcopy(built[name])

    return make


def _gap(
    case: Case, how: str, read: str, level: int | None, *, live: bool = False, walk_in: str | None = None,
) -> None:
    """Turn the light to `level` around a gap. `live` is the twin: the same gap, then the brain hears the tap at the
    moment the other run first reads the light. `walk_in` is `before`, `with` or `after` that moment."""
    house, lid = case.house, case.lid
    house.wait(seconds=10)
    if how == "restart":
        saved = PersistedState.from_dict(house.brain.state.to_dict())
        house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
    else:
        house.step(LinkDownEvent() if how == "link_drop" else AutomationEvent(False))
    if level is not None and not live:
        house.levels[lid] = level  # nobody hears it
    arrive = [case.presence(True)] if walk_in == "before" and read == "read" else []
    if arrive and how != "restart":
        house.step(*arrive)  # someone walks in while the gap is open
        arrive = []
    first = arrive + ([PhoneEvent("p", True), *case.baselines()] if how == "restart" else [AutomationEvent(True)])
    reports = house._reports()
    if read == "unreadable_then_read":
        reports = [replace(r, level=None) if r.light_id == lid else r for r in reports]
    with_read = [case.presence(True)] if walk_in == "with" else []
    house.step(*first, SnapEvent(reports), *(with_read if read == "read" and not live else []))
    if read == "unreadable_then_read":
        if walk_in == "before":
            house.wait(seconds=5)
            house.step(case.presence(True))
        house.wait(seconds=10)
    if live and level is not None:
        house.levels[lid] = level
    heard = read == "unreadable_then_read" or (live and level is not None)
    tail = with_read if read == "unreadable_then_read" or live else []
    if heard or tail:
        house.step(*([LightReportEvent(house._report(lid))] if heard else []), *tail)
    if walk_in == "after":
        house.wait(seconds=20)
        house.step(case.presence(True))


def _later(case: Case) -> list:
    """The hold and the light now, after 15 minutes, and (sensor rooms) after leave and return."""
    house, lid = case.house, case.lid
    seen = [(_hold(house, lid), house.levels[lid])]
    house.wait(minutes=15)
    seen.append((_hold(house, lid), house.levels[lid]))
    if case.sensor is None:
        return seen
    if case.present:
        house.step(case.presence(False))
        house.wait(seconds=100)
    house.step(case.presence(True))
    house.wait(seconds=30)
    seen.append((_hold(house, lid), house.levels[lid]))
    house.step(case.presence(False))
    house.wait(seconds=100)
    house.step(case.presence(True))
    seen.append((_hold(house, lid), house.levels[lid]))
    return seen


STATES = [(name, None) for name in SETUPS] + [("vacant", walk) for walk in ("before", "with", "after")]


@pytest.mark.parametrize("other", [False, True], ids=["last_target", "other_level"])
@pytest.mark.parametrize("read", READS)
@pytest.mark.parametrize("how", GAPS)
@pytest.mark.parametrize("state, walk_in", STATES, ids=[f"{n}-walk_in_{w}" if w else n for n, w in STATES])
def test_a_light_read_on_after_a_gap_ends_like_a_live_tap(setups, state, walk_in, how, read, other):
    gap, twin = setups(state), setups(state)
    level = gap.level + (10 if other else 0)
    assert level > 0
    _gap(gap, how, read, level, walk_in=walk_in)
    # Night spec 4.3 wins after a restart into a room judged vacant: the holds are cleared and the lights fade.
    # The bedroom has one light: unreadable at the restart, the room counts as dark and so is judged vacant.
    # A dark room with presence (`wake_withdrawn`) is not judged so: its hand-off hold is kept, and 9.3 applies.
    judged_vacant = how == "restart" and state == "vacant" and (
        walk_in in (None, "after") or (walk_in == "with" and read == "unreadable_then_read")
    )
    # During our own wake steps a read of the step's level is ours: the set-aside off hold stays for a withdrawn wake.
    our_step = state in ("wake_ramp", "wake_fading") and not other
    lid = gap.lid
    assert _off_copies(gap.house, lid) == (["wake_cleared"] if our_step else [])
    if judged_vacant:
        assert _hold(gap.house, lid) is None
        if walk_in is None:
            gap.house.wait(seconds=70)
            assert gap.house.levels[lid] == 0
        # A normal room again: it empties, and the next walk-in lights it.
        gap.house.step(gap.presence(False))
        gap.house.wait(minutes=5)
        gap.house.step(gap.presence(True))
        gap.house.wait(seconds=30)
        assert _hold(gap.house, lid) is None and gap.house.levels[lid] > 0
        return
    _gap(twin, how, read, level, live=True, walk_in=walk_in)
    seen = _later(gap)
    assert seen == _later(twin)
    if not our_step:
        assert seen[0] == seen[1] and seen[0][0][1] == level == seen[0][1], seen
        # Inside an open wake session a return comes up at the wake level, not from the snapshot (spec 7.3).
        assert all(on == level for _, on in (seen[:2] if state == "wake_ramp" else seen)), seen


@pytest.mark.parametrize("read", READS)
@pytest.mark.parametrize("how", GAPS)
@pytest.mark.parametrize("state", list(SETUPS))
def test_a_light_still_off_after_a_gap_keeps_its_off_hold(setups, state, how, read):
    gap = setups(state)
    if state.startswith("wake_") and state != "wake_withdrawn":
        pytest.skip("the wake light is on")
    before = _off_copies(gap.house, gap.lid)
    assert before
    _gap(gap, how, read, None)
    if how == "restart" and state == "vacant":
        assert _off_copies(gap.house, gap.lid) == ["snapshot"]
    else:
        assert _off_copies(gap.house, gap.lid) == before
    assert gap.house.levels[gap.lid] == 0


@pytest.mark.parametrize("how", GAPS)
def test_a_tap_after_the_grace_brings_nothing_back(setups, how):
    """The snapshot has expired: it is no hold, so there is nothing to contradict and nothing to record."""
    case = setups("vacant")
    case.house.wait(minutes=4)
    _gap(case, how, "read", case.level)
    assert _hold(case.house, TV) is None and not _off_copies(case.house, TV)


def test_a_held_off_light_that_comes_back_on_from_offline_stays_on(setups):
    """Power regained looks like a tap. No link drop, no restart."""
    case = setups("vacant")
    case.house.step(LightReportEvent(replace(case.house._report(TV), level=None)))
    case.house.wait(seconds=20)
    case.house.levels[TV] = 100
    case.house.step(LightReportEvent(case.house._report(TV)))
    case.house.wait(minutes=15)
    assert _hold(case.house, TV) == ("hand", 100) and case.house.levels[TV] == 100


@pytest.mark.parametrize("read", READS)
@pytest.mark.parametrize("how", GAPS)
def test_off_scene_then_a_tap_on_during_a_gap_keeps_the_scene_hold(house_config, how, read):
    house = House(house_config, _at(2, 15))
    house.run(_at(2, 18))
    case = Case(house, LAMP, None, present=False)
    house.levels.update({480: 0, 476: 0})  # the keypad moves its own loads
    house.step(*[LightReportEvent(house._report(lid)) for lid in (480, 476)])
    house.scene("Off")
    hold = house.brain.state.overrides[LAMP]
    assert (hold.kind, hold.level) == ("scene", 0)
    _gap(case, how, read, case.level or 40)
    assert house.brain.state.overrides[LAMP] == hold


@pytest.mark.parametrize("store", ["snapshot", "wake_cleared"])
def test_shadow_leaves_every_stored_off_hold(house_config, store):
    """Decision [99]."""
    house = House(replace(house_config, shadow=True), _at(2, 18))
    house.step(SensorEvent("bar_epp", occupancy=True, pir=True))
    house.wait(minutes=10)
    house.step(SensorEvent("bar_epp", occupancy=False, pir=False))
    house.wait(seconds=10)
    rs = house.brain.state.rooms["living_room"]
    copies = rs.snapshot.overrides if store == "snapshot" else rs.wake_cleared_holds
    copies[TV] = hold = OverrideRecord(level=0, is_off=True, kind="hand", set_time=house.now)
    house.levels[TV] = 60
    house.step(LinkDownEvent())
    house.step(SnapEvent(house._reports()))
    house.wait(seconds=40)
    assert copies[TV] == hold and TV not in house.brain.state.overrides


def test_an_off_hold_that_ran_out_during_a_gap_is_not_turned_into_a_raise(setups):
    """The link is down from the end fade until the next evening's hours: the end-fade off has run out."""
    case = setups("end_fade")
    house = case.house
    house.step(LinkDownEvent())
    house.run(_at(3, 18))
    house.levels[LAMP] = 80
    house.step(AutomationEvent(True), SnapEvent(house._reports()))
    house.wait(minutes=1)
    assert _hold(house, LAMP) is None


@pytest.mark.parametrize("how", ["link_drop", "automation"])
def test_a_tap_behind_a_gap_that_outlasts_a_withdrawn_wake_is_a_hand(setups, how):
    """The set-aside off hold comes back while the brain cannot act. Our last wake step is newer than it, but the
    light is not where that step put it, so the step does not explain the light."""
    case = setups("wake_fading")
    house = case.house
    house.step(LinkDownEvent() if how == "link_drop" else AutomationEvent(False))
    house.wait(minutes=6)
    assert _hold(house, BED) == ("hand", 0)
    house.levels[BED] = level = case.level + 10
    house.step(AutomationEvent(True), SnapEvent(house._reports()))
    house.wait(seconds=40)
    assert _hold(house, BED) == ("hand", level) and house.levels[BED] == level and not _off_copies(house, BED)


@pytest.mark.parametrize("off_at, back, want", [
    (_at(2, 22), _at(2, 23, 35), "end_fade_raise"), (_at(2, 23, 40), _at(3, 18), "hand"),
], ids=["ran_out_before_the_end_fade", "ran_out_the_next_evening"])
def test_a_tap_after_a_hold_ran_out_while_the_brain_was_down_lands_as_it_would_now(
    house_config, off_at, back, want,
):
    """No step ran, so the run-out off hold is still saved at the first read."""
    house = House(house_config, _at(2, 21))
    house.run(off_at)
    house.hand(LAMP, 0)
    house.now = back
    saved = PersistedState.from_dict(house.brain.state.to_dict())
    house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
    house.levels[LAMP] = 80
    house.step(
        PhoneEvent("p", True), *sensor_baseline("bar_epp"), *sensor_baseline("bedroom_epp"),
        *sensor_baseline("laundry_ep1"), SnapEvent(house._reports()),
    )
    assert _hold(house, LAMP) == (want, 80)


@pytest.mark.parametrize("read", ["link_drop", "automation", "unreadable"])
@pytest.mark.parametrize("withdrawn_at", [(6, 25), (6, 40)], ids=["within_tolerance", "mid_fade"])
def test_our_own_fade_to_off_read_after_a_gap_is_not_a_hand(setups, withdrawn_at, read):
    """The last step of the wake's early-end fade is in flight: the light still reads lit, and that is our command,
    so the off hold set aside at the ramp start comes back."""
    case = setups("wake_ramp")
    house = case.house
    house.run(_at(3, *withdrawn_at))
    house.step(PhoneAlarmEvent(None, None, house.now))
    while house.brain.state.last_level_cmds[BED].target != 0:
        house.wait(seconds=5)
    last = house.brain.state.last_level_cmds[BED]
    assert last.start_level > 0 and last.fade_end > house.now + timedelta(seconds=10)
    house.now += timedelta(seconds=10)
    house.levels[BED] = int(last.start_level)  # still on its way down
    if read == "unreadable":
        house.step(LightReportEvent(replace(house._report(BED), level=None)))
        house.now += timedelta(seconds=2)
        house.step(LightReportEvent(house._report(BED)))
    else:
        house.step(LinkDownEvent() if read == "link_drop" else AutomationEvent(False))
        house.step(AutomationEvent(True), SnapEvent(house._reports()))
    assert _hold(house, BED) is None
    assert _off_copies(house, BED) == ["wake_cleared"]
    house.levels[BED] = 0
    house.step(LightReportEvent(house._report(BED)))
    house.wait(minutes=6)
    assert _hold(house, BED) == ("hand", 0) and house.levels[BED] == 0


# -- a repeated report does not renew a hold -----------------------------------------------------------------


def _with_short_hold(config):
    lamps = replace(config.profiles["lamps"], hold=timedelta(minutes=5))
    return replace(config, profiles={**config.profiles, "lamps": lamps})


def test_snaps_past_the_hold_time_let_a_hand_on_hold_expire(house_config):
    house = House(_with_short_hold(house_config), _at(2, 15))
    house.run(_at(2, 18))
    normal = house.levels[LAMP]
    house.hand(LAMP, 80)
    set_time = house.brain.state.overrides[LAMP].set_time
    house.wait(minutes=4)
    assert house.brain.state.overrides[LAMP].set_time == set_time
    house.wait(minutes=3)
    assert LAMP not in house.brain.state.overrides
    house.wait(minutes=15)
    assert house.levels[LAMP] == normal


def test_snaps_do_not_renew_a_hand_hold_in_a_sensor_room(house_config):
    house, level = _living(house_config)
    house.hand(TV, level + 20)
    hold = house.brain.state.overrides[TV]
    house.wait(minutes=10)
    assert house.brain.state.overrides[TV] is hold


def test_snaps_do_not_turn_a_scene_hold_on_an_uncommanded_light_into_a_hand_hold(house_config):
    """The Off scene leaves the Lounge Lamp as it is and holds it there, which is not what DLS last sent it."""
    house = House(house_config, _at(2, 15))
    house.run(_at(2, 18))
    house.hand(LOUNGE, 80)
    house.wait(seconds=10)
    house.scene("Off")
    hold = house.brain.state.overrides[LOUNGE]
    assert (hold.kind, hold.level) == ("scene", 80)
    house.wait(minutes=10)
    assert house.brain.state.overrides[LOUNGE] is hold


def _held(config, kind: str, level: int, *, shown: int, lifx: bool, target: int = 50):
    """A hold at `level` on a lamp whose last report showed `shown`, with a different level last sent by DLS."""
    set_time = _at(2, 18)
    state = PersistedState.from_dict(Brain(config).state.to_dict())
    hold = OverrideRecord(
        level=level, is_off=level == 0, kind=kind, set_time=set_time, glide_baseline=0.5,
        end_time=set_time + timedelta(hours=1),
    )
    state.overrides[LAMP] = hold
    state.last_level_cmds[LAMP] = LastLevelCommand(
        target=target, sent_time=set_time - TICK, fade_end=set_time - TICK, start_level=0, transition_type="walk_in",
    )
    volatile = VolatileState()

    def report(value: int, seconds: int) -> None:
        now = set_time + timedelta(seconds=seconds)
        rep = LightReport(LAMP, value, value if lifx else None, None, None, lifx, now)
        handle_light_report(rep, now, config, state, volatile)

    if shown is not None:
        volatile.latest_reports[LAMP] = LightReport(LAMP, shown, shown if lifx else None, None, None, lifx, set_time)
    return state, volatile, hold, report


LIFX = pytest.mark.parametrize("lifx", [False, True], ids=["lutron", "lifx"])


@LIFX
@pytest.mark.parametrize("shown", [80, None], ids=["repeat", "first_report"])
@pytest.mark.parametrize("kind", ["hand", "scene", "wake_hand", "hand_outside_hours", "end_fade_raise"])
def test_repeated_reports_keep_an_on_hold_of_any_kind(house_config, kind, shown, lifx):
    state, volatile, hold, report = _held(house_config, kind, 80, shown=shown, lifx=lifx)
    before = deepcopy(hold)
    for minute in range(1, 6):
        report(80, 60 * minute)
    assert state.overrides[LAMP] is hold and hold == before
    assert LAMP not in volatile.pending_lifx_second


@pytest.mark.parametrize("level", [80, 0], ids=["on", "off"])
def test_a_lifx_change_to_the_level_of_the_hold_still_records_on_its_second_report(house_config, level):
    """The light showed something else than its hold: moving it there is a hand, not a repeat."""
    state, _, hold, report = _held(house_config, "scene", level, shown=30, lifx=True)
    report(level, 60)
    assert state.overrides[LAMP] is hold
    report(level, 61)
    ov = state.overrides[LAMP]
    assert ov is not hold and (ov.level, ov.is_off) == (level, level == 0)


@LIFX
def test_a_new_level_over_an_on_hold_still_records(house_config, lifx):
    state, _, hold, report = _held(house_config, "hand", 80, shown=80, lifx=lifx)
    report(60, 60)
    report(60, 61)
    ov = state.overrides[LAMP]
    assert ov is not hold and (ov.level, ov.set_time > hold.set_time) == (60, True)


def test_a_report_of_1_does_not_count_as_repeating_an_off_hold(house_config):
    state, _, hold, report = _held(house_config, "hand", 0, shown=0, lifx=False)
    report(1, 60)
    assert state.overrides[LAMP] is not hold and state.overrides[LAMP].level == 1


@LIFX
@pytest.mark.parametrize("held, lost", [(0, 50), (100, 0)], ids=["lost_off", "lost_max"])
def test_periodic_repeats_after_a_lost_command_keep_the_hold(house_config, held, lost, lifx):
    """A scene Off (or Max from off) was never sent, so the lamp keeps reporting its old level. The repeats are
    not hands: the hold keeps its set_time and kind, and no hand override replaces it."""
    state, volatile, hold, report = _held(house_config, "scene", held, shown=lost, lifx=lifx, target=80)
    before = deepcopy(hold)
    for minute in range(1, 11):
        report(lost, 60 * minute)
    assert state.overrides[LAMP] is hold and hold == before
    assert LAMP not in volatile.pending_lifx_second


@LIFX
def test_a_restart_report_of_0_on_an_off_hold_is_skipped(house_config, lifx):
    state, _, hold, report = _held(house_config, "hand", 0, shown=None, lifx=lifx)
    report(0, 60)
    assert state.overrides[LAMP] is hold


def test_a_restart_report_of_a_lit_lamp_under_an_off_hold_still_records(house_config):
    state, _, hold, report = _held(house_config, "hand", 0, shown=None, lifx=False, target=80)
    report(50, 60)
    assert state.overrides[LAMP] is not hold and state.overrides[LAMP].level == 50


def test_a_lutron_move_back_to_the_level_of_the_hold_still_records(house_config):
    """A held lamp glided to 30 and pushed back up by hand: a new level, although it is the hold's own."""
    state, _, hold, report = _held(house_config, "hand", 80, shown=30, lifx=False)
    report(80, 60)
    assert state.overrides[LAMP] is not hold and state.overrides[LAMP].level == 80


@LIFX
def test_a_repeat_at_a_glided_level_does_not_renew_or_re_kind_a_scene_hold(house_config, lifx):
    """A scene hold at 90 glided to 86 while DLS last sent 80 and the lamp ignores it (80 is out of a LIFX tolerance
    of 86): the 60 s repeats at 86 are no hand, so the hold keeps its set_time and kind."""
    state, volatile, hold, report = _held(house_config, "scene", 90, shown=86, lifx=lifx, target=80)
    before = deepcopy(hold)
    for minute in range(1, 11):
        report(86, 60 * minute)
    assert state.overrides[LAMP] is hold and hold == before
    assert LAMP not in volatile.pending_lifx_second


def _lose_downstairs_off(house: House) -> None:
    """The Off scene is held, but none of its SETs reaches a lamp."""
    house.brain.step(house.now, [SceneEvent("Downstairs", "Off")])


def test_a_snap_inside_the_scene_window_keeps_a_lost_scene_off(house_config):
    house = House(house_config, _at(2, 15))
    house.run(_at(2, 18))
    _lose_downstairs_off(house)
    for second in range(1, 61):  # past the fade and inside the window at 3 s; the retries are lost as well
        house.now += timedelta(seconds=1)
        house.brain.step(house.now, [SnapEvent(house._reports(), reconcile=False)] if second == 3 else [])
    for lid in (480, 476):
        assert _hold(house, lid) == ("scene", 0)
        assert lid in house.brain.volatile.not_responding


@pytest.mark.parametrize("periodic", [False, True], ids=["live", "snap"])
def test_a_load_moved_inside_the_scene_window_is_still_recorded(house_config, periodic):
    house = House(house_config, _at(2, 15))
    house.run(_at(2, 18))
    _lose_downstairs_off(house)
    house.now += timedelta(seconds=3)
    house.levels[480] = 40
    report = house._report(480)
    house.brain.step(house.now, [SnapEvent([report], reconcile=False) if periodic else LightReportEvent(report)])
    assert _hold(house, 480) == ("scene", 40)


# -- an on hold read after a restart or reconnect -------------------------------------------------------------


@LIFX
@pytest.mark.parametrize("level", [30, 0], ids=["dimmed", "off"])
def test_a_reconcile_read_that_leaves_an_on_hold_is_a_hand(house_config, level, lifx):
    """Hand hold 80, last command 50 (older than the hold), and the light reads something else after a gap."""
    state, volatile, hold, report = _held(house_config, "hand", 80, shown=80, lifx=lifx)
    now = hold.set_time + timedelta(minutes=10)
    queue_snapshot([LightReport(LAMP, level, level if lifx else None, None, None, lifx, now)], volatile, {LAMP})
    reconcile_light(
        house_config.lights_by_id[LAMP], now, house_config, state, volatile, first_start=False, occupancy_known=True,
    )
    report(level, 660)
    ov = state.overrides[LAMP]
    assert (ov.level, ov.is_off, ov.set_time) == (level, level == 0, now)
    assert ov.kind == "hand"
    assert not volatile.pending_reconcile


def _on_hold(config, place: str) -> Case:
    """A hand hold above the DLS level: on a light of a sensor room, or of an assumed room inside its hours."""
    if place == "sensor":
        house, _ = _living(config)
        case = Case(house, TV, "bar_epp", present=True)
    else:
        house = House(config, _at(2, 15))
        house.run(_at(2, 18))
        case = Case(house, LAMP, None, present=False)
    house.hand(case.lid, case.level + 20)
    house.wait(minutes=2)
    assert _hold(house, case.lid) == ("hand", case.level + 20)
    return case


PLACES = ("sensor", "assumed")


@pytest.mark.parametrize("change", ["dimmed", "back_to_dls_level", "off"])
@pytest.mark.parametrize("read", READS)
@pytest.mark.parametrize("how", GAPS)
@pytest.mark.parametrize("place", PLACES)
def test_an_on_hold_changed_during_a_gap_takes_the_new_level(house_config, place, how, read, change):
    case = _on_hold(house_config, place)
    house, lid = case.house, case.lid
    old = house.brain.state.overrides[lid]
    level = {"dimmed": case.level - 10, "back_to_dls_level": case.level, "off": 0}[change]
    assert level >= 0 and level != old.level
    _gap(case, how, read, level)
    house.wait(minutes=3)  # the 60 s SNAPs repeat the new level
    ov = house.brain.state.overrides[lid]
    assert (ov.level, ov.is_off) == (level, level == 0) and ov.set_time > old.set_time
    assert ov.kind in ("hand", "end_fade_off") and house.levels[lid] == level
    _gap(case, how, read, None)  # a second gap with no change keeps the new hold and its time
    assert house.brain.state.overrides[lid].set_time == ov.set_time


@pytest.mark.parametrize("read", READS)
@pytest.mark.parametrize("how", GAPS)
@pytest.mark.parametrize("place", PLACES)
def test_an_unchanged_on_hold_survives_a_gap_with_its_time(house_config, place, how, read):
    case = _on_hold(house_config, place)
    old = case.house.brain.state.overrides[case.lid]
    _gap(case, how, read, None)
    assert case.house.brain.state.overrides[case.lid] == old


@pytest.mark.parametrize("state_of_fade", ["arrived", "mid_fade"])
@pytest.mark.parametrize("how", GAPS)
def test_a_level_our_newer_command_explains_keeps_the_on_hold(house_config, how, state_of_fade):
    case = _on_hold(house_config, "assumed")
    house = case.house
    old = house.brain.state.overrides[LAMP]
    fade = timedelta(minutes=2)
    sent = house.now - timedelta(minutes=1)  # the read comes about half-way: a level the lamp can show by then
    house.brain.state.last_level_cmds[LAMP] = LastLevelCommand(
        start_level=old.level, target=old.level - 30, sent_time=sent,
        fade_end=sent + (fade if state_of_fade == "mid_fade" else timedelta(0)), transition_type="drift",
    )
    _gap(case, how, "read", old.level - (15 if state_of_fade == "mid_fade" else 30))
    assert house.brain.state.overrides[LAMP] == old


@pytest.mark.parametrize("how", GAPS)
def test_a_hold_in_shadow_is_not_touched_by_a_gap(house_config, how):
    case = _on_hold(house_config, "assumed")
    house = case.house
    house.brain.config = replace(house.brain.config, shadow=True)
    if how != "restart":
        house.brain = Brain(house.brain.config, state=PersistedState.from_dict(house.brain.state.to_dict()))
        house.step(SnapEvent(house._reports()))
    old = house.brain.state.overrides[LAMP]
    _gap(case, how, "read", 30)
    assert house.brain.state.overrides.get(LAMP) == old


def test_a_light_back_from_offline_with_no_gap_keeps_its_on_hold(house_config):
    """Spec 7.5: the return report is not a hand."""
    case = _on_hold(house_config, "assumed")
    house = case.house
    old = house.brain.state.overrides[LAMP]
    house.step(LightReportEvent(replace(house._report(LAMP), level=None)))
    house.wait(seconds=20)
    house.levels[LAMP] = 100
    house.step(LightReportEvent(house._report(LAMP)))
    assert house.brain.state.overrides[LAMP] == old


@pytest.mark.parametrize("level", [1, 0], ids=["below_the_line", "off"])
def test_an_on_hold_that_ran_out_while_the_brain_was_down_lands_as_a_tap_now(house_config, level):
    """Down from before hours end to inside the end fade: a dim below the fade line rejoins the fade and leaves no
    hold (the reconcile must not then park the light); an off holds it off to the next hours."""
    house = House(house_config, _at(2, 21))
    house.run(_at(2, 23, 20))
    house.hand(LAMP, 90)
    house.now = _at(2, 23, 40)
    saved = PersistedState.from_dict(house.brain.state.to_dict())
    house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
    house.levels[LAMP] = level
    house.step(
        PhoneEvent("p", True), *sensor_baseline("bar_epp"), *sensor_baseline("bedroom_epp"),
        *sensor_baseline("laundry_ep1"), SnapEvent(house._reports()),
    )
    assert _hold(house, LAMP) == (None if level else ("end_fade_off", 0))
    assert LAMP not in house.brain.volatile.unadopted_lights and not house.brain.volatile.pending_reconcile


@pytest.mark.parametrize("lost", [False, True], ids=["arrived", "last_step_lost"])
@pytest.mark.parametrize("how", GAPS)
def test_a_night_glided_on_hold_survives_a_gap(house_config, how, lost):
    """The light reads far below the hold because our own glide took it there."""
    house = House(house_config, _at(2, 18))
    house.step(AutomationEvent(True), SensorEvent("bar_epp", occupancy=True, pir=True))
    house.run(_at(2, 23, 20))
    house.hand(TV, 90)
    house.run(_at(2, 23, 50))
    old = house.brain.state.overrides[TV]
    assert house.levels[TV] < 60
    if lost:
        house.levels[TV] = int(house.brain.state.last_level_cmds[TV].start_level)
    _gap(Case(house, TV, "bar_epp", present=True), how, "read", None)
    ov = house.brain.state.overrides[TV]
    assert (ov.level, ov.set_time) == (90, old.set_time)


@pytest.mark.parametrize("kind", ["hand", "wake_hand", "hand_outside_hours", "end_fade_raise", "scene"])
def test_every_on_hold_kind_but_a_scene_is_replaced_by_a_changed_level(house_config, kind):
    state, volatile, hold, _ = _held(house_config, kind, 80, shown=80, lifx=False)
    now = hold.set_time + timedelta(minutes=10)
    queue_snapshot([LightReport(LAMP, 30, None, None, None, False, now)], volatile, {LAMP})
    reconcile_light(
        house_config.lights_by_id[LAMP], now, house_config, state, volatile, first_start=False, occupancy_known=True,
    )
    ov = state.overrides[LAMP]
    assert ov is hold if kind == "scene" else (ov.level, ov.set_time) == (30, now)


def _left_on_hold(config) -> Case:
    """A hand hold on the TV light; the room then empties and the vacancy fade ends, so only the snapshot holds it."""
    case = _on_hold(config, "sensor")
    case.house.step(case.presence(False))
    case.house.wait(seconds=90)
    assert case.house.levels[TV] == 0 and TV not in case.house.brain.state.overrides
    return case


@pytest.mark.parametrize("walk_in", [None, "before", "with", "after"])
@pytest.mark.parametrize("read", READS)
@pytest.mark.parametrize("how", GAPS)
def test_a_dim_during_a_gap_replaces_the_on_hold_kept_for_a_return(house_config, how, read, walk_in):
    case = _left_on_hold(house_config)
    house = case.house
    old = house.brain.state.rooms["living_room"].snapshot.overrides[TV].level
    _gap(case, how, read, 30, walk_in=walk_in)
    house.wait(minutes=1)
    if walk_in is None:
        house.step(case.presence(True))
        house.wait(seconds=30)
    # A restart into a room judged vacant records nothing (night spec 4.3); either way the old level is gone.
    ov = house.brain.state.overrides.get(TV)
    assert ov is None or ov.level == 30, (old, ov)
    assert house.levels[TV] != old and house.levels[TV] > 0
    if how != "restart":
        assert (ov.level, house.levels[TV]) == (30, 30)


@pytest.mark.parametrize(
    "how, walk_in",
    # No `before` for a restart: someone present as the brain starts is no walk-in.
    [(how, "after") for how in GAPS] + [("link_drop", "before"), ("automation", "before")],
)
def test_an_untouched_light_keeps_the_on_hold_kept_for_a_return(house_config, how, walk_in):
    case = _left_on_hold(house_config)
    house = case.house
    old = deepcopy(house.brain.state.rooms["living_room"].snapshot.overrides[TV])
    _gap(case, how, "read", None, walk_in=walk_in)
    assert _hold(house, TV) == ("hand", old.level)
    # A walk-in while the link or Automation is off cannot command the light, and is not replayed.
    assert house.levels[TV] == (0 if walk_in == "before" else old.level)


def test_a_light_still_where_the_room_left_it_is_not_a_hand(house_config):
    """The room empties while the link is down, so no fade is sent and no command is on record. The light shows the
    level it was left at, not the hold's own (a glided hold)."""
    state, volatile, hold, _ = _held(house_config, "hand", 80, shown=60, lifx=False)
    now = hold.set_time + timedelta(minutes=10)
    room_id = house_config.lights_by_id[LAMP].room_id
    del state.overrides[LAMP]
    state.last_level_cmds.clear()
    state.rooms[room_id].snapshot = VacancySnapshot(
        time=now - timedelta(seconds=30), levels={LAMP: 60}, overrides={LAMP: hold}, curve_level=50,
    )
    queue_snapshot([LightReport(LAMP, 60, None, None, None, False, now)], volatile, {LAMP})
    reconcile_light(
        house_config.lights_by_id[LAMP], now, house_config, state, volatile, first_start=False, occupancy_known=True,
    )
    assert LAMP not in state.overrides and state.rooms[room_id].snapshot.overrides[LAMP] is hold


# -- a lapsed raise, and a faded-off light set back, read after a gap -----------------------------------------


def _raised(config) -> tuple[House, datetime]:
    """A lamp raised by hand in the end fade; also returns when its raise fade ends."""
    house = House(config, _at(2, 21))
    house.run(_at(2, 23, 35))
    house.hand(LAMP, 90)
    ov = house.brain.state.overrides[LAMP]
    assert ov.kind == "end_fade_raise"
    profile = config.profiles[config.rooms[config.lights_by_id[LAMP].room_id].profile]
    return house, ov.end_time + profile.end_fade


def _away_until(house: House, how: str, until: datetime, level: int, read: str = "read") -> None:
    """The brain hears nothing until `until`; the lamp reads `level` then. `unreadable_then_read`: the SNAP cannot
    read it, and its level follows 10 s later."""
    if how == "restart":
        saved = PersistedState.from_dict(house.brain.state.to_dict())
        house.now = house.snapped = until
        house.brain = Brain(house.brain.config, state=saved, restarted_at=until)
        first = [PhoneEvent("p", True), *sensor_baseline("bar_epp"), *sensor_baseline("bedroom_epp"),
                 *sensor_baseline("laundry_ep1")]
    else:
        house.step(LinkDownEvent() if how == "link_drop" else AutomationEvent(False))
        house.now = house.snapped = until
        first = [AutomationEvent(True)]
    house.levels[LAMP] = level
    reports = house._reports()
    if read == "unreadable_then_read":
        reports = [replace(r, level=None) if r.light_id == LAMP else r for r in reports]
    house.step(*first, SnapEvent(reports))
    if read == "unreadable_then_read":
        house.wait(seconds=10)
        house.step(LightReportEvent(house._report(LAMP)))


@pytest.mark.parametrize("read", READS)
@pytest.mark.parametrize("when", [_at(3, 1, 40), _at(3, 10), _at(3, 18)], ids=["at_night", "morning", "in_hours"])
@pytest.mark.parametrize("how", GAPS)
def test_a_tap_behind_a_gap_after_a_raise_ran_out_lands_on_an_unheld_light(house_config, how, when, read):
    house, ended = _raised(house_config)
    assert ended <= when
    _away_until(house, how, when, 40, read)
    if read == "unreadable_then_read":
        # Unread past the raise's limit: the raise is given up and the light is back from offline, no tap (OR11).
        assert _hold(house, LAMP) is None and not house.brain.state.lapsed_raises
        return
    kind = "hand" if when == _at(3, 18) else "hand_outside_hours"
    assert _hold(house, LAMP) == (kind, 40)
    house.wait(minutes=90)
    assert _hold(house, LAMP) == (kind, 40) and house.levels[LAMP] == 40


@pytest.mark.parametrize("how", GAPS)
def test_a_tap_while_the_raise_fade_still_runs_keeps_the_raise(house_config, how):
    house, ended = _raised(house_config)
    _away_until(house, how, ended - timedelta(seconds=1), 40)
    assert _hold(house, LAMP) == ("end_fade_raise", 40)


@pytest.mark.parametrize("read", READS)
@pytest.mark.parametrize("level", [90, 0], ids=["untouched", "off"])
@pytest.mark.parametrize("how", GAPS)
def test_a_raise_that_ran_out_is_no_hold_and_no_hand(house_config, how, level, read):
    normal = _normal_evening(house_config)
    house, _ = _raised(house_config)
    _away_until(house, how, _at(3, 10), level, read)
    # Unread past the raise's limit, the light falls back into line when read: off outside its hours (OR11).
    shown = 0 if read == "unreadable_then_read" else level
    assert _hold(house, LAMP) is None and house.levels[LAMP] == shown
    house.wait(minutes=2)  # nothing else that fell due while down is sent
    assert _hold(house, LAMP) is None and house.levels[LAMP] == shown
    assert not house.brain.volatile.pending_reconcile
    house.run(_at(3, 18))
    assert house.levels[LAMP] == normal[LAMP]


@pytest.mark.parametrize("mid_fade", [False, True], ids=["raised_level", "fade_back_step"])
def test_ran_out_raise_after_link_drop_sends_nothing_until_next_hours(house_config, mid_fade):
    """Guard for spec 9.3 / OR16: a reconnect after a ran-out end-fade raise sends nothing that fell due in the gap."""
    house = House(house_config, _at(2, 21))
    house.step(AutomationEvent(True))
    house.run(_at(2, 23, 40))
    house.hand(LAMP, 80)
    if mid_fade:
        house.run(_at(3, 0, 55))
        shown = house.brain.state.last_level_cmds[LAMP].target
        assert 0 < shown < 80
    else:
        shown = 80
    house.step(LinkDownEvent())
    house.now = house.snapped = _at(3, 1, 20)
    house.levels[LAMP] = shown
    house.step(AutomationEvent(True), SnapEvent(house._reports()))
    assert _hold(house, LAMP) is None and house.levels[LAMP] == shown
    house.run(_at(3, 12))
    assert _hold(house, LAMP) is None and house.levels[LAMP] == shown


def _faded_off_glided(config) -> tuple[Case, int, int]:
    """A night-glided hand hold; the room empties and the vacancy fade reaches 0. Returns the hold's level and the
    level the light was left at."""
    house = House(config, _at(2, 18))
    house.step(AutomationEvent(True), SensorEvent("bar_epp", occupancy=True, pir=True))
    house.run(_at(2, 23, 20))
    house.hand(TV, 90)
    house.run(_at(2, 23, 55))
    case = Case(house, TV, "bar_epp", present=True)
    left = house.levels[TV]
    house.step(case.presence(False))
    for _ in range(3600):
        if house.levels[TV] == 0:
            break
        left = house.levels[TV]
        house.wait(seconds=1)
    house.wait(seconds=1)
    held = house.brain.state.rooms["living_room"].snapshot.overrides[TV].level
    assert house.levels[TV] == 0 and 0 < left < held == 90
    return case, held, left


@pytest.mark.parametrize("read", READS)
@pytest.mark.parametrize("how", GAPS)
def test_a_faded_off_light_set_back_to_the_left_level_is_a_hand(house_config, how, read):
    case, held, left = _faded_off_glided(house_config)
    house = case.house
    _gap(case, how, read, left)
    house.wait(seconds=5)
    house.step(case.presence(True))
    house.wait(seconds=30)
    ov = house.brain.state.overrides.get(TV)
    assert ov is None or ov.level == left, ov
    assert house.levels[TV] != held and house.levels[TV] > 0
    if how != "restart":
        assert ov.level == left and left - 2 <= house.levels[TV] <= left  # the night glide goes on from the hand


@pytest.mark.parametrize("how", GAPS)
def test_a_fade_off_lost_in_the_drop_keeps_the_on_hold_kept_for_a_return(house_config, how):
    """The vacancy SETs never reach the light: it still shows the level it was left at and never reported 0."""
    case = _on_hold(house_config, "sensor")
    house = case.house
    shown = house.levels[TV]
    house.brain.step(house.now, [case.presence(False)])
    for _ in range(3600):
        house.now += timedelta(seconds=1)
        sent = house.brain.step(house.now, [])
        if any(c.kind == "SET" and c.light_id == TV and c.value == 0 for c in sent):
            break
    else:
        pytest.fail("no vacancy fade")
    _gap(case, how, "read", None, walk_in="after")
    assert _hold(house, TV) == ("hand", shown) and house.levels[TV] == shown


def test_a_light_first_read_off_after_a_gap_and_set_back_behind_the_next_is_a_hand(house_config):
    """The fade ran but its 0 was never reported: the first gap read shows the light faded off and keeps the hold.
    The mark is part of what is saved at once."""
    state, volatile, hold, _ = _held(house_config, "hand", 80, shown=60, lifx=False)
    now = hold.set_time + timedelta(minutes=10)
    room_id = house_config.lights_by_id[LAMP].room_id
    del state.overrides[LAMP]
    state.last_level_cmds.clear()
    state.rooms[room_id].snapshot = VacancySnapshot(
        time=now - timedelta(seconds=30), levels={LAMP: 60}, overrides={LAMP: hold}, curve_level=50,
    )
    state.last_level_cmds[LAMP] = LastLevelCommand(
        start_level=60, target=0, sent_time=now - timedelta(seconds=30), fade_end=now, transition_type="vacancy",
    )
    brain = Brain(house_config, state=state)
    marks = brain._save_marks()

    def read(level: int) -> None:
        queue_snapshot([LightReport(LAMP, level, None, None, None, False, now)], volatile, {LAMP})
        reconcile_light(
            house_config.lights_by_id[LAMP], now, house_config, state, volatile,
            first_start=False, occupancy_known=True,
        )

    read(0)
    assert state.rooms[room_id].snapshot.overrides[LAMP] is hold and brain._save_marks() != marks
    read(60)
    assert state.rooms[room_id].snapshot.overrides.get(LAMP) is not hold


def test_a_raise_that_ran_out_while_its_light_was_offline_is_no_hold(house_config):
    """Spec 7.5: the return is not a hand, and the light falls back into line."""
    house, _ = _raised(house_config)
    real = house._report
    house._report = lambda lid, lifx=False: replace(real(lid), level=None) if lid == LAMP else real(lid, lifx)
    house.step(LightReportEvent(house._report(LAMP)))
    house.run(_at(3, 10))
    house._report = real
    house.step(LightReportEvent(house._report(LAMP)))
    house.wait(minutes=2)
    assert _hold(house, LAMP) is None and house.levels[LAMP] == 0
    house.run(_at(3, 18))
    assert _hold(house, LAMP) is None and house.levels[LAMP] > 0


def test_a_step_of_our_raise_fade_read_after_it_ran_out_is_not_a_hand(house_config):
    """The brain went down during the raise fade: the lamp shows the last step it was sent."""
    house, ended = _raised(house_config)
    house.run(ended - timedelta(minutes=2))
    step = house.brain.state.last_level_cmds[LAMP]
    assert step.sent_time > house.brain.state.overrides[LAMP].set_time and 0 < house.levels[LAMP] < 89
    _away_until(house, "restart", _at(3, 10), house.levels[LAMP])
    assert _hold(house, LAMP) is None


@pytest.mark.parametrize("ramping", [False, True], ids=["finished", "still_ramping"])
def test_only_a_finished_fade_marks_a_light_as_left_off(house_config, ramping):
    """A 0 that comes with ramp time left is the start of the fade, not the light off."""
    case = _on_hold(house_config, "sensor")
    house = case.house
    shown = house.levels[TV]
    house.brain.step(house.now, [case.presence(False)])
    for _ in range(3600):
        house.now += timedelta(seconds=1)
        house.brain.step(house.now, [])
        snapshot = house.brain.state.rooms["living_room"].snapshot
        if snapshot is not None:
            break
    zero = LightReport(TV, 0, None, None, 40000 if ramping else 0, False, house.now)
    house.brain.step(house.now, [LightReportEvent(zero)])
    assert snapshot.levels[TV] == (shown if ramping else 0)


# -- what a gap read is judged against ------------------------------------------------------------------------


def _left_unfaded(config, how: str) -> tuple[Case, int, int]:
    """A hand hold on the TV light; the room empties while the brain cannot send, so no fade goes out and only the
    snapshot holds it. Returns the hold's level (also the level the light was left at)."""
    case = _on_hold(config, "sensor")
    house = case.house
    shown = house.levels[TV]
    house.step(AutomationEvent(False) if how == "automation" else LinkDownEvent())
    house.step(case.presence(False))
    house.wait(seconds=10)
    assert house.brain.state.rooms["living_room"].snapshot.overrides[TV].level == shown
    return case, shown


def _come_back(case: Case, how: str, reads: list) -> None:
    """The gap ends. `reads` are what the TV light reads, in order, before it can be judged: an int is a report,
    `("snap", level)` the reconcile SNAP (level None: unreadable). After a restart the room has not started yet."""
    house = case.house
    if how == "restart":
        saved = PersistedState.from_dict(house.brain.state.to_dict())
        house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
        pre = [PhoneEvent("p", True)]
    else:
        pre = [AutomationEvent(True)]
    snapped = False
    for read in reads:
        house.now += timedelta(seconds=1)
        snap = isinstance(read, tuple)
        level = read[1] if snap else read
        if level is not None:
            house.levels[TV] = level
        if snap:
            snapped = True
            event = SnapEvent([replace(r, level=level) if r.light_id == TV else r for r in house._reports()])
        else:
            event = LightReportEvent(house._report(TV))
        if how != "restart" and not snapped:  # a WATCH report ahead of the reconcile SNAP
            house.brain.step(house.now, [*pre, event])
        else:
            house.step(*pre, event)
        pre = []
    if how == "restart":
        house.step(*case.baselines())
    house.wait(seconds=10)


def _walk_in(case: Case) -> None:
    case.house.step(case.presence(True))
    case.house.wait(seconds=30)


@pytest.mark.parametrize("reads", [
    [("snap", 0)], [("snap", None), 0], [("snap", 0), ("snap", 0)], [0, ("snap", 0)],
], ids=["read", "unreadable_then_read", "snap_twice", "report_then_snap"])
@pytest.mark.parametrize("how", GAPS)
def test_a_light_switched_off_in_a_gap_with_no_fade_sent_loses_the_old_hold(house_config, how, reads):
    case, held = _left_unfaded(house_config, how)
    house = case.house
    _come_back(case, how, reads)
    _walk_in(case)
    ov = house.brain.state.overrides.get(TV)
    assert ov is None or ov.level != held, ov
    assert house.levels[TV] != held


@pytest.mark.parametrize("reads", [
    [0, ("snap", None)], [("snap", 0), None], [0, None, ("snap", None)], [("snap", None), 0, None],
], ids=["report_then_snap", "snap_then_report", "two_reports_then_snap", "unreadable_zero_then"])
@pytest.mark.parametrize("how", GAPS)
def test_a_0_then_the_left_level_before_judgement_is_a_hand(house_config, how, reads):
    """None stands for the left-at level."""
    case, left = _left_unfaded(house_config, how)
    house = case.house
    # A night-glided hold: the light is left below the hold's own level.
    house.brain.state.rooms["living_room"].snapshot.overrides[TV].level = held = left + 20
    fixed = []
    for i, read in enumerate(reads):
        if read == ("snap", None) and i:  # the SNAP that shows the light back at the left-at level
            read = ("snap", left)
        elif read is None:
            read = left
        fixed.append(read)
    _come_back(case, how, fixed)
    _walk_in(case)
    ov = house.brain.state.overrides.get(TV)
    assert ov is None or ov.level == left, ov
    assert house.levels[TV] != held


@pytest.mark.parametrize("second", [0, None], ids=["still_off", "set_back"])
def test_a_second_gap_before_judgement_is_judged_like_one_read(house_config, second):
    case, left = _left_unfaded(house_config, "restart")
    house = case.house
    house.brain.state.rooms["living_room"].snapshot.overrides[TV].level = held = left + 20
    saved = PersistedState.from_dict(house.brain.state.to_dict())
    house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
    house.levels[TV] = 0
    house.step(PhoneEvent("p", True), SnapEvent(house._reports()))  # the room has not started: nothing is judged
    _come_back(case, "restart", [("snap", left if second is None else second)])
    _walk_in(case)
    ov = house.brain.state.overrides.get(TV)
    assert ov is None or ov.level == left, ov
    assert house.levels[TV] != held


@pytest.mark.parametrize("level", [30, 0], ids=["dimmed", "off"])
def test_a_level_read_before_the_room_has_started_lands_the_same_after_an_unreadable_read(house_config, level):
    seen = []
    for reads in ([("snap", level)], [("snap", None), level]):
        case, _ = _left_unfaded(house_config, "restart")
        _come_back(case, "restart", reads)
        house = case.house
        first = (_hold(house, TV), house.levels[TV])
        _walk_in(case)
        seen.append((first, _hold(house, TV), house.levels[TV]))
    assert seen[0] == seen[1]


@pytest.mark.parametrize("how", GAPS)
def test_a_walk_in_before_an_unreadable_light_is_read_keeps_the_hold(house_config, how):
    """The light was left below its hold (a night glide) and nobody touched it."""
    case, left = _left_unfaded(house_config, how)
    house = case.house
    house.brain.state.rooms["living_room"].snapshot.overrides[TV].level = left + 20
    if how == "restart":
        saved = PersistedState.from_dict(house.brain.state.to_dict())
        house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
        first = [PhoneEvent("p", True), *case.baselines()]
    else:
        first = [AutomationEvent(True)]
    house.step(*first, SnapEvent([replace(r, level=None) if r.light_id == TV else r for r in house._reports()]))
    _walk_in(case)
    house.step(LightReportEvent(house._report(TV)))
    house.wait(minutes=3)
    assert _hold(house, TV) == ("hand", left + 20)


@pytest.mark.parametrize("read", READS)
@pytest.mark.parametrize("how", ["link_drop", "automation", "on_again_before_the_snap"])
def test_a_walk_in_before_the_reconcile_snap_keeps_the_hold(house_config, how, read):
    """The light was left below its hold (a night glide) and nobody touched it."""
    case, left = _left_unfaded(house_config, "link_drop" if how == "link_drop" else "automation")
    house = case.house
    house.brain.state.rooms["living_room"].snapshot.overrides[TV].level = left + 20
    if how == "on_again_before_the_snap":
        house.brain.step(house.now, [AutomationEvent(True)])
    house.brain.step(house.now, [case.presence(True)])  # any walk-in SET is lost
    house.now += timedelta(seconds=30)  # and its fade is over, so it explains no level
    reports = house._reports()
    if read == "unreadable_then_read":
        reports = [replace(r, level=None) if r.light_id == TV else r for r in reports]
    house.step(AutomationEvent(True), SnapEvent(reports))
    house.step(LightReportEvent(house._report(TV)))
    house.wait(minutes=3)
    assert _hold(house, TV) == ("hand", left + 20)


def test_a_snapshot_saved_without_seen_off_still_loads(house_config):
    case, _ = _left_unfaded(house_config, "link_drop")
    raw = case.house.brain.state.to_dict()
    del raw["rooms"]["living_room"]["snapshot"]["seen_off"]
    assert PersistedState.from_dict(raw).rooms["living_room"].snapshot.seen_off == []


# -- the left-at level of a hold a walk-in restored for a light not read yet -----------------------------------


def _walked_in_unread(config, how: str) -> tuple[Case, int]:
    """A glided hold; the gap read is `-` and someone walks in. Returns the level the light was left at."""
    case, left = _left_unfaded(config, how)
    house = case.house
    house.brain.state.rooms["living_room"].snapshot.overrides[TV].level = left + 20
    if how == "restart":
        saved = PersistedState.from_dict(house.brain.state.to_dict())
        house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
        first = [PhoneEvent("p", True), *case.baselines()]
    else:
        first = [AutomationEvent(True)]
    house.step(*first, SnapEvent([replace(r, level=None) if r.light_id == TV else r for r in house._reports()]))
    _walk_in(case)
    return case, left


def _restart_unread(case: Case, reads: list[int]) -> None:
    """A restart; the SNAP cannot read the TV light, then `reads` arrive before its room has started."""
    house = case.house
    saved = PersistedState.from_dict(house.brain.state.to_dict())
    house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
    house.step(PhoneEvent("p", True), SnapEvent(
        [replace(r, level=None) if r.light_id == TV else r for r in house._reports()]))
    for level in reads:
        house.wait(seconds=1)
        house.levels[TV] = level
        house.step(LightReportEvent(house._report(TV)))
    house.step(*case.baselines())
    house.wait(minutes=1)


@pytest.mark.parametrize("how", GAPS)
def test_a_restart_between_a_walk_in_and_the_first_read_keeps_the_left_level(house_config, how):
    case, left = _walked_in_unread(house_config, how)
    _restart_unread(case, [left])
    assert _hold(case.house, TV) == ("hand", left + 20)


@pytest.mark.parametrize("how", GAPS)
def test_a_0_after_that_walk_in_and_restart_still_makes_the_left_level_a_hand(house_config, how):
    case, left = _walked_in_unread(house_config, how)
    _restart_unread(case, [0, left])
    assert _hold(case.house, TV) == ("hand", left)


@pytest.mark.parametrize("how", GAPS)
def test_a_second_vacancy_while_unread_keeps_the_left_level(house_config, how):
    case, left = _walked_in_unread(house_config, how)
    house = case.house
    house.step(case.presence(False))
    house.wait(seconds=30)
    assert TV not in house.brain.state.overrides
    _walk_in(case)
    house.step(LightReportEvent(house._report(TV)))
    house.wait(minutes=1)
    assert _hold(house, TV) == ("hand", left + 20)


@pytest.mark.parametrize("how", GAPS)
def test_a_light_that_never_becomes_readable_keeps_its_hold_and_gets_nothing(house_config, how):
    case, left = _walked_in_unread(house_config, how)
    house = case.house
    house.wait(minutes=20)
    assert _hold(house, TV) == ("hand", left + 20) and house.levels[TV] == left


@pytest.mark.parametrize("how", GAPS)
def test_the_left_level_is_forgotten_once_the_light_is_read(house_config, how):
    """It reads the hold's level. Set back to the left-at level behind a second gap, that is a hand."""
    case, left = _walked_in_unread(house_config, how)
    house = case.house
    house.levels[TV] = left + 20
    house.step(LightReportEvent(house._report(TV)))
    _gap(case, how, "read", left)
    assert _hold(house, TV) == ("hand", left)


@pytest.mark.parametrize("level", [30, 0], ids=["dimmed", "off"])
@pytest.mark.parametrize("how", GAPS)
def test_a_hand_level_room_judges_both_read_types_alike(house_config, how, level):
    lid = house_config.rooms["laundry"].lights[0].id
    seen = []
    for read in READS:
        house = House(house_config, _at(2, 18))
        house.step(SensorEvent("laundry_ep1", occupancy=True, pir=True))
        house.wait(minutes=10)
        house.hand(lid, 55)
        house.wait(minutes=2)
        assert _hold(house, lid) == ("hand", 55)
        case = Case(house, lid, "laundry_ep1", present=True)
        _gap(case, how, read, level)
        house.wait(minutes=2)
        seen.append((_hold(house, lid), house.levels[lid]))
    # A restart behind a live link, and a restart with presence, both send the re-on when the light is off.
    assert seen[0] == seen[1] and seen[0][0] != ("hand", 55) and seen[0][1] > 0, seen


# -- the marks a later read is judged against are on disk at once ----------------------------------------------


def _restart_saving(case: Case, path) -> None:
    """A restart with a state file; one step, so only a changed mark can write it again within the next minute."""
    house = case.house
    saved = PersistedState.from_dict(house.brain.state.to_dict())
    house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now, state_path=path)
    house.step(PhoneEvent("p", True))


def test_a_0_read_before_judgement_is_saved_at_once(house_config, tmp_path):
    case, _ = _left_unfaded(house_config, "restart")
    path = tmp_path / "state.json"
    _restart_saving(case, path)
    house = case.house
    assert load_state(path).rooms["living_room"].snapshot.seen_off == []
    house.wait(seconds=1)
    house.levels[TV] = 0
    house.step(SnapEvent(house._reports()))
    assert load_state(path).rooms["living_room"].snapshot.seen_off == [TV]


def test_a_0_that_ends_the_left_level_is_saved_at_once(house_config, tmp_path):
    case, left = _walked_in_unread(house_config, "restart")
    path = tmp_path / "state.json"
    _restart_saving(case, path)
    house = case.house
    house.step(SnapEvent([replace(r, level=None) if r.light_id == TV else r for r in house._reports()]))
    assert load_state(path).overrides[TV].left_at == left
    house.wait(seconds=1)
    house.levels[TV] = 0
    house.step(LightReportEvent(house._report(TV)))
    assert load_state(path).overrides[TV].left_at is None


# -- a room start waits for an unread light whose level decides it ----------------------------------------------

LAUNDRY = 568
LEFT_LAMP, RIGHT_LAMP = 333, 335
SENSORS = ("bar_epp", "bedroom_epp", "laundry_ep1")


def _restart_with_unread(house: House, unread: tuple[int, ...], *, present: str | None, sensors=SENSORS) -> None:
    saved = PersistedState.from_dict(house.brain.state.to_dict())
    house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
    baselines = [e for sid in sensors for e in sensor_baseline(sid, occupied=sid == present)]
    house.unread = set(unread)
    house.sent.clear()
    house.step(PhoneEvent("p", True), *baselines, SnapEvent(house._reports()))


def _read(house: House, lid: int) -> None:
    house.unread.discard(lid)
    house.step(LightReportEvent(house._report(lid)))


def _laundry(config, *, hand: int | None = 55) -> House:
    house = House(config, _at(2, 18))
    house.step(SensorEvent("laundry_ep1", occupancy=True, pir=True))
    house.wait(minutes=10)
    if hand is not None:
        house.hand(LAUNDRY, hand)
    house.wait(minutes=2)
    return house


def _living_evening(config, *, off_delay: timedelta = timedelta(0)) -> House:
    if off_delay:
        living = replace(config.profiles["living"], off_delay=off_delay)
        config = replace(config, profiles={**config.profiles, "living": living})
    house = House(config, _at(2, 18))
    house.step(SensorEvent("bar_epp", occupancy=True, pir=True))
    house.wait(minutes=10)
    assert all(house.levels[lid] > 0 for lid in LIVING)
    return house


def _sent(house: House, *lids: int) -> list:
    return [c for c in house.sent if c.light_id in lids]


def _room(house: House, room: str) -> str:
    return house.brain.state.rooms[room].occupancy


@pytest.mark.parametrize("again", [False, True], ids=["one_restart", "second_restart"])
@pytest.mark.parametrize("level", [0, 30, 55], ids=["off", "dimmed", "unchanged"])
def test_an_unread_light_is_judged_like_a_readable_one_at_room_start(house_config, level, again):
    """A restart, someone present. `-` first, then the level: the same result as reading the level at once."""
    seen = []
    for unread in ((), (LAUNDRY,)):
        house = _laundry(house_config)
        house.levels[LAUNDRY] = level
        _restart_with_unread(house, unread, present="laundry_ep1")
        if unread:
            house.wait(seconds=90)  # inside the limit
            if again:
                _restart_with_unread(house, unread, present="laundry_ep1")
                house.wait(seconds=90)  # a second restart starts a new wait
            assert not _sent(house, LAUNDRY)
            _read(house, LAUNDRY)
        house.wait(minutes=2)
        seen.append((_hold(house, LAUNDRY), house.levels[LAUNDRY], _room(house, "laundry")))
    # Off with somebody present gets the re-on to the room's saved level (55); a dim/unchanged keeps that level.
    assert seen[0] == seen[1] and seen[0][1] == (55 if level == 0 else level), seen


def test_a_light_switched_on_in_a_gap_and_read_late_is_not_faded_off(house_config):
    """Its last command was 0. Counted from that, the room starts vacant and the late read is faded away."""
    house = House(house_config, _at(2, 18))
    house.step(SensorEvent("laundry_ep1", occupancy=True, pir=True))
    house.wait(minutes=5)
    house.step(SensorEvent("laundry_ep1", occupancy=False, pir=False))
    house.wait(minutes=30)
    assert house.levels[LAUNDRY] == 0 and house.brain.state.last_level_cmds[LAUNDRY].target == 0
    house.levels[LAUNDRY] = 40
    _restart_with_unread(house, (LAUNDRY,), present="laundry_ep1")
    house.wait(seconds=10)
    _read(house, LAUNDRY)
    house.wait(minutes=2)
    assert house.levels[LAUNDRY] == 40 and _hold(house, LAUNDRY) == ("hand", 40)
    assert _room(house, "laundry") == "people"


def test_an_unread_light_beside_lights_switched_off_stays_on_when_read(house_config):
    """The only lit light is unread: the room waits, so its late read is not faded away as in a vacant room."""
    house = _living_evening(house_config)
    house.hand(LEFT_LAMP, 0)
    house.hand(RIGHT_LAMP, 0)
    left = house.levels[TV]
    _restart_with_unread(house, (TV,), present="bar_epp")
    house.wait(seconds=90)  # inside the limit
    _read(house, TV)
    house.wait(minutes=2)
    assert house.levels[TV] >= left and _room(house, "living_room") == "people"
    assert house.levels[LEFT_LAMP] == house.levels[RIGHT_LAMP] == 0
    assert _hold(house, LEFT_LAMP) == _hold(house, RIGHT_LAMP) == ("hand", 0)


def test_a_read_light_that_is_on_starts_the_room_without_waiting(house_config):
    house = _living_evening(house_config)
    house.hand(LEFT_LAMP, 0)
    house.levels[TV] = 20
    _restart_with_unread(house, (RIGHT_LAMP,), present="bar_epp")
    assert _hold(house, TV) == ("hand", 20)


def test_a_light_that_never_becomes_readable_is_sent_nothing_and_a_hand_still_works(house_config):
    house = _laundry(house_config)
    house.levels[LAUNDRY] = 0
    _restart_with_unread(house, (LAUNDRY,), present="laundry_ep1")
    house.wait(minutes=30)
    assert not _sent(house, LAUNDRY) and house.levels[LAUNDRY] == 0
    house.unread.clear()  # a keypad moves it, so it reports
    house.hand(LAUNDRY, 40)
    house.wait(minutes=2)
    assert house.levels[LAUNDRY] == 40 and _hold(house, LAUNDRY) == ("hand", 40)


def test_a_walk_in_lights_a_waiting_room_as_it_lights_a_dark_one(house_config):
    """Two lamps switched off in the gap with presence held, the third unread: both become hand-off holds once
    the room starts, so a sensor rise leaves them off."""
    seen = []
    for unread in ((), (TV,)):
        house = _living_evening(house_config)
        for lid in LIVING:
            house.levels[lid] = 0
        _restart_with_unread(house, unread, present="bar_epp")
        house.wait(seconds=30)
        assert not _sent(house, *LIVING)
        house.step(SensorEvent("bar_epp", pir=True))
        seen.append({lid: _hold(house, lid) for lid in (LEFT_LAMP, RIGHT_LAMP)})
    assert seen[0] == seen[1] == {LEFT_LAMP: ("hand", 0), RIGHT_LAMP: ("hand", 0)}, seen


@pytest.mark.parametrize("unread", [(), (LEFT_LAMP, RIGHT_LAMP)], ids=["read", "unread"])
def test_a_hand_off_outlasts_a_short_absence_from_a_waiting_room(house_config, unread):
    house = _living_evening(house_config)
    house.hand(TV, 0)
    for lid in (LEFT_LAMP, RIGHT_LAMP):
        house.levels[lid] = 0
    _restart_with_unread(house, unread, present="bar_epp")
    house.wait(seconds=30)
    house.step(SensorEvent("bar_epp", occupancy=False, pir=False))
    house.wait(minutes=1)
    house.step(SensorEvent("bar_epp", occupancy=True, pir=True))
    house.wait(minutes=1)
    assert _hold(house, TV) == ("hand", 0) and house.levels[TV] == 0


def test_a_light_read_on_after_presence_left_a_waiting_room_is_faded_off(house_config):
    house = _laundry(house_config)
    _restart_with_unread(house, (LAUNDRY,), present="laundry_ep1")
    house.wait(seconds=30)
    house.step(SensorEvent("laundry_ep1", occupancy=False, pir=False))
    house.wait(minutes=2)
    _read(house, LAUNDRY)
    house.wait(minutes=2)
    assert house.levels[LAUNDRY] == 0 and _hold(house, LAUNDRY) is None


def test_a_scene_pressed_while_a_room_waits_stays_held(house_config):
    house = _living_evening(house_config)
    for lid in LIVING:
        house.levels[lid] = 0
    _restart_with_unread(house, (TV,), present="bar_epp")
    house.scene("Off")
    held = {lid: _hold(house, lid) for lid in (LEFT_LAMP, RIGHT_LAMP)}
    assert all(held.values()), held
    house.wait(seconds=30)
    _read(house, TV)
    house.wait(minutes=2)
    assert {lid: _hold(house, lid) for lid in held} == held


def test_a_wake_session_starts_a_waiting_room(house_config):
    house = House(house_config, _at(3, 5))
    _restart_with_unread(house, (BED,), present="bedroom_epp")
    house.step(PhoneAlarmEvent(_at(3, 6, 45), "com.google.android.deskclock", house.now))
    house.run(_at(3, 6, 10))
    assert _room(house, "upstairs") == "vacant"
    house.run(_at(3, 6, 20))
    assert _room(house, "upstairs") == "people"


def test_a_restart_in_a_wake_session_keeps_the_hand_hold_of_an_unread_light(house_config):
    """The session does not wait for the light; its hold is still judged when the light is read."""
    seen = []
    for unread in ((), (BED,)):
        house = House(house_config, _at(3, 5))
        house.step(SensorEvent("bedroom_epp", occupancy=True, pir=True))
        house.run(_at(3, 6, 25))
        house.hand(BED, 28)
        held = _hold(house, BED)
        assert held is not None and held[1] == 28
        _restart_with_unread(house, unread, present="bedroom_epp")
        house.wait(seconds=30)
        if unread:
            _read(house, BED)
        house.wait(minutes=2)
        seen.append((_hold(house, BED), house.levels[BED]))
    assert seen[0] == seen[1] == (held, 28), seen


def test_a_walk_in_during_the_wait_keeps_the_hold_of_the_unread_light(house_config):
    house = _laundry(house_config)
    _restart_with_unread(house, (LAUNDRY,), present="laundry_ep1")
    house.wait(seconds=30)
    house.step(SensorEvent("laundry_ep1", pir=True))
    assert _room(house, "laundry") == "people"
    house.wait(seconds=30)
    _read(house, LAUNDRY)
    house.wait(minutes=2)
    assert _hold(house, LAUNDRY) == ("hand", 55) and house.levels[LAUNDRY] == 55


@pytest.mark.parametrize("unread", [(), (LAUNDRY,)], ids=["read", "unread"])
def test_a_report_ahead_of_the_snap_leaves_a_waiting_room_to_the_reconcile(house_config, unread):
    """The link drops while the room waits. The level comes back before the `SNAP` does."""
    house = _laundry(house_config)
    house.levels[LAUNDRY] = 0
    _restart_with_unread(house, unread, present="laundry_ep1")
    house.wait(seconds=30)
    house.step(LinkDownEvent())
    _read(house, LAUNDRY)
    house.step(SnapEvent(house._reports()))
    house.wait(minutes=2)
    # A readable off at the restart now gets the re-on (55) with presence; the unread one still reconciles off.
    want = 0 if unread else 55
    assert _hold(house, LAUNDRY) is None and house.levels[LAUNDRY] == want


def test_a_waiting_room_whose_sensors_stay_down_still_falls_back(house_config):
    house = _living_evening(house_config)
    for lid in LIVING:
        house.levels[lid] = 0
    _restart_with_unread(house, (TV,), present=None, sensors=("bedroom_epp", "laundry_ep1"))
    house.wait(minutes=2)
    assert house.brain.state.rooms["living_room"].fallback_since is None
    house.wait(minutes=3)
    assert house.brain.state.rooms["living_room"].fallback_since is not None


@pytest.mark.parametrize("how", ["report", "snap"])
def test_a_hand_in_a_waiting_room_turns_on_no_other_light(house_config, how):
    """A room DLS had dark, a still person, a restart. A tap on one lamp is the same with the third lamp unread."""
    seen = []
    for unread in ((), (TV,)):
        house = _living_evening(house_config)
        house.step(SensorEvent("bar_epp", occupancy=False, pir=False))
        house.wait(minutes=60)
        assert not any(house.levels[lid] for lid in LIVING)
        _restart_with_unread(house, unread, present="bar_epp")
        house.wait(seconds=30)
        if how == "report":
            house.hand(LEFT_LAMP, 40)
        else:
            house.levels[LEFT_LAMP] = 40  # the report was lost: the next periodic SNAP shows it
        house.wait(minutes=3)
        seen.append(({lid: house.levels[lid] for lid in LIVING}, _hold(house, LEFT_LAMP), _room(house, "living_room")))
    assert seen[0] == seen[1] and seen[0][0] == {TV: 0, LEFT_LAMP: 40, RIGHT_LAMP: 0}, seen


def test_a_first_read_and_a_tap_in_one_step_keep_the_first_read_light_on(house_config):
    """The tap ends the wait, but the lamp read just before it was on: the room starts lit."""
    house = _living_evening(house_config)
    house.hand(LEFT_LAMP, 0)
    house.hand(RIGHT_LAMP, 0)
    left = house.levels[TV]
    _restart_with_unread(house, (TV,), present="bar_epp")
    house.wait(seconds=30)
    house.unread.clear()
    house.levels[LEFT_LAMP] = 40
    house.step(LightReportEvent(house._report(TV)), LightReportEvent(house._report(LEFT_LAMP)))
    house.wait(minutes=2)
    assert house.levels[TV] >= left and house.levels[LEFT_LAMP] == 40 and house.levels[RIGHT_LAMP] == 0
    assert _room(house, "living_room") == "people" and _hold(house, LEFT_LAMP) == ("hand", 40)


def test_a_waiting_room_does_not_set_the_home_latch(house_config):
    """The saved record still says `people`. With no phone home that must not count as someone there."""
    seen = []
    for unread in ((), (TV,)):
        house = _living_evening(house_config)
        for lid in LIVING:
            house.levels[lid] = 0
        house.step(PhoneEvent("p", False))
        _restart_with_unread(house, unread, present="bar_epp")
        house.step(PhoneEvent("p", False))
        house.wait(minutes=20)
        seen.append((house.brain.state.house.home, house.brain.state.house.presence_latch))
    assert seen[0] == seen[1] == (False, False), seen


def test_a_scene_pressed_in_a_waiting_room_is_sent(house_config):
    scene = SceneConfig("Living", "Movie", ["living_room"], {LEFT_LAMP: 20, RIGHT_LAMP: 20})
    config = replace(house_config, scenes={**house_config.scenes, "Living": {"Movie": scene}})
    house = _living_evening(config)
    for lid in LIVING:
        house.levels[lid] = 0
    _restart_with_unread(house, (TV,), present="bar_epp")
    house.wait(seconds=30)
    house.step(SceneEvent("Living", "Movie"))
    house.wait(minutes=2)
    assert house.levels[LEFT_LAMP] == house.levels[RIGHT_LAMP] == 20 and not _sent(house, TV)
    assert _hold(house, LEFT_LAMP) == _hold(house, RIGHT_LAMP) == ("scene", 20)


# -- a room that waits is judged like a readable one, whatever happens before the read ---------------------------


def _movie(config):
    scene = SceneConfig("Living", "Movie", ["living_room"], {LEFT_LAMP: 20, RIGHT_LAMP: 20})
    return replace(config, scenes={**config.scenes, "Living": {"Movie": scene}})


def _living_result(house: House) -> tuple:
    return (
        {lid: house.levels[lid] for lid in LIVING}, {lid: _hold(house, lid) for lid in LIVING},
        _room(house, "living_room"),
    )


@pytest.mark.parametrize("again", [False, True], ids=["one_restart", "second_restart"])
@pytest.mark.parametrize("what", ["tap", "scene", "tap_then_read", "read_then_tap"])
def test_a_hand_or_scene_before_the_read_is_judged_like_a_readable_read(house_config, what, again):
    """Only the TV light is on. After a restart a tap or a scene lands before its first read, or in the same step."""
    seen = []
    for unread in ((), (TV,)):
        house = _living_evening(_movie(house_config))
        house.hand(LEFT_LAMP, 0)
        house.hand(RIGHT_LAMP, 0)
        _restart_with_unread(house, unread, present="bar_epp")
        house.wait(seconds=30)
        if what == "scene":
            house.levels[LEFT_LAMP] = house.levels[RIGHT_LAMP] = 20
            house.step(SceneEvent("Living", "Movie"))
        elif what == "tap":
            house.hand(LEFT_LAMP, 40)
        else:
            house.unread.clear()
            house.levels[LEFT_LAMP] = 40
            order = (LEFT_LAMP, TV) if what == "tap_then_read" else (TV, LEFT_LAMP)
            house.step(*(LightReportEvent(house._report(lid)) for lid in order))
        if again:
            _restart_with_unread(house, tuple(house.unread), present="bar_epp")
        house.wait(seconds=30)
        if house.unread:
            _read(house, TV)
        house.wait(minutes=3)
        seen.append(_living_result(house))
    assert seen[0] == seen[1] and seen[0][0][TV] > 0, seen


@pytest.mark.parametrize("what", ["tap", "scene"])
def test_a_hand_before_an_unread_light_reads_off_turns_nothing_on(house_config, what):
    house = _living_evening(_movie(house_config))
    for lid in LIVING:
        house.levels[lid] = 0
    _restart_with_unread(house, (TV,), present="bar_epp")
    house.wait(seconds=30)
    if what == "tap":
        house.hand(LEFT_LAMP, 40)
    else:
        house.step(SceneEvent("Living", "Movie"))
    house.wait(seconds=30)
    _read(house, TV)
    house.wait(minutes=3)
    assert house.levels[TV] == 0 and not [c for c in _sent(house, TV) if c.value]


@pytest.mark.parametrize("again", [False, True], ids=["one_restart", "second_restart"])
@pytest.mark.parametrize("blips", [1, 2])
def test_a_dropout_during_the_wait_keeps_the_hold_of_the_unread_light(house_config, blips, again):
    seen = []
    for unread in ((), (LAUNDRY,)):
        house = _laundry(house_config)
        _restart_with_unread(house, unread, present="laundry_ep1")
        house.wait(seconds=30)
        for _ in range(blips):
            house.step(SensorEvent("laundry_ep1", occupancy=False, pir=False))
            house.wait(seconds=20)
            house.step(SensorEvent("laundry_ep1", occupancy=True, pir=True))
            house.wait(seconds=30)
            if again:
                _restart_with_unread(house, unread, present="laundry_ep1")
                house.wait(seconds=30)
        if unread:
            _read(house, LAUNDRY)
        house.wait(minutes=2)
        seen.append((_hold(house, LAUNDRY), house.levels[LAUNDRY], _room(house, "laundry")))
    assert seen[0] == seen[1] == (("hand", 55), 55, "people"), seen


def test_an_unread_light_read_after_a_dropout_is_judged_like_a_readable_one(house_config):
    seen = []
    for unread in ((), (LAUNDRY,)):
        house = _laundry(house_config)
        _restart_with_unread(house, unread, present="laundry_ep1")
        house.wait(seconds=30)
        house.step(SensorEvent("laundry_ep1", occupancy=False, pir=False))
        house.wait(minutes=2)
        if unread:
            _read(house, LAUNDRY)
        house.wait(minutes=2)
        seen.append((_hold(house, LAUNDRY), house.levels[LAUNDRY], _room(house, "laundry")))
    assert seen[0] == seen[1] == (None, 0, "vacant"), seen


def _blip(house: House, sensor: str, seconds: int) -> None:
    house.step(SensorEvent(sensor, occupancy=False, pir=False))
    house.wait(seconds=seconds)
    house.step(SensorEvent(sensor, occupancy=True, pir=True))
    house.wait(seconds=30)


def test_a_return_to_a_waiting_room_that_reads_dark_is_a_walk_in(house_config):
    """Everything off with presence held: when all lights are read at restart they become hand-off holds that a
    short blip restores; while a light is unread, losing presence ends the wait empty so the return lights them."""
    seen = []
    for unread in ((), (TV,)):
        house = _living_evening(house_config)
        for lid in LIVING:
            house.levels[lid] = 0
        _restart_with_unread(house, unread, present="bar_epp")
        house.wait(seconds=30)
        _blip(house, "bar_epp", 30)
        if unread:
            _read(house, TV)
        house.wait(minutes=2)
        seen.append(_living_result(house))
    assert all(v == 0 for v in seen[0][0].values()) and seen[0][1][LEFT_LAMP] == ("hand", 0), seen
    assert all(v > 0 for v in seen[1][0].values()) and seen[1][1][LEFT_LAMP] is None, seen


def test_a_lamp_lit_by_hand_in_a_waiting_room_fades_off_when_presence_leaves(house_config):
    house = _living_evening(house_config)
    for lid in LIVING:
        house.levels[lid] = 0
    _restart_with_unread(house, (TV,), present="bar_epp")
    house.wait(seconds=30)
    house.hand(LEFT_LAMP, 40)
    house.step(SensorEvent("bar_epp", occupancy=False, pir=False))
    house.wait(minutes=2)
    assert house.levels[LEFT_LAMP] == 0 and _hold(house, LEFT_LAMP) is None
    assert not _sent(house, TV) and _room(house, "living_room") == "vacant"


def test_a_read_inside_the_scene_window_is_held_like_a_readable_one(house_config):
    seen = []
    for unread in ((), (TV,)):
        house = _living_evening(_movie(house_config))
        house.hand(LEFT_LAMP, 0)
        house.hand(RIGHT_LAMP, 0)
        _restart_with_unread(house, unread, present="bar_epp")
        house.wait(seconds=30)
        house.levels[LEFT_LAMP] = house.levels[RIGHT_LAMP] = 20
        house.step(SceneEvent("Living", "Movie"))
        if unread:
            _read(house, TV)
        house.wait(minutes=3)
        seen.append(_living_result(house))
    assert seen[0] == seen[1], seen


def test_presence_leaving_a_waiting_room_with_automation_off_sends_nothing(house_config):
    house = _living_evening(house_config)
    for lid in LIVING:
        house.levels[lid] = 0
    _restart_with_unread(house, (TV,), present="bar_epp")
    house.step(AutomationEvent(False))
    house.wait(seconds=30)
    house.hand(LEFT_LAMP, 40)
    house.sent.clear()
    house.step(SensorEvent("bar_epp", occupancy=False, pir=False))
    house.wait(minutes=2)
    assert not _sent(house, *LIVING) and house.levels[LEFT_LAMP] == 40


def test_a_scene_that_names_the_unread_light_leaves_no_lamp_on_in_an_empty_room(house_config):
    scene = SceneConfig("Living", "Movie", ["living_room"], {lid: 20 for lid in LIVING})
    config = replace(house_config, scenes={**house_config.scenes, "Living": {"Movie": scene}})
    seen = []
    for unread in ((), (TV,)):
        house = _living_evening(config)
        house.hand(LEFT_LAMP, 0)
        house.hand(RIGHT_LAMP, 0)
        _restart_with_unread(house, unread, present="bar_epp")
        house.wait(seconds=30)
        house.levels.update({lid: 20 for lid in LIVING})
        house.step(SceneEvent("Living", "Movie"))
        house.wait(seconds=30)
        if unread:
            _read(house, TV)
        house.wait(minutes=2)
        there = _living_result(house)
        house.step(SensorEvent("bar_epp", occupancy=False, pir=False))
        house.wait(minutes=5)
        seen.append((there, _living_result(house)))
    assert seen[0] == seen[1] and not any(seen[0][1][0].values()), seen


# -- an end-fade raise whose fade never reaches the lamp --------------------------------------------------------


def _raised_in_end_fade(config) -> tuple[House, datetime]:
    """A lamp raised during the end fade, and the time its own fade back to off is over."""
    house = House(config, _at(2, 22))
    house.run(_at(2, 23, 40))
    house.hand(LAMP, 90)
    hold = house.brain.state.overrides[LAMP]
    assert hold.kind == "end_fade_raise"
    return house, hold.end_time + config.profiles["lamps"].end_fade


@pytest.mark.parametrize("lost", ["deaf", "offline"])
def test_a_raise_whose_fade_never_reaches_the_lamp_ends_with_the_fade(house_config, lost):
    house, over = _raised_in_end_fade(house_config)
    if lost == "deaf":
        house.deaf.add(LAMP)
    else:
        house.step(LightReportEvent(replace(house._report(LAMP), level=None)))
        house.snapped = _at(9, 0)  # no SNAP reads it back
    house.run(over - timedelta(minutes=1))
    assert _hold(house, LAMP) == ("end_fade_raise", 90)
    house.run(over + timedelta(seconds=30))
    assert _hold(house, LAMP) is None
    house.sent.clear()
    house.run(over + timedelta(minutes=30))
    assert not [c for c in house.sent if c.light_id == LAMP] and house.levels[LAMP] == 90
    assert _hold(house, LAMP) is None


def test_a_lamp_that_hears_again_is_driven_at_the_next_hours_start(house_config):
    normal = _normal_evening(house_config)
    house, over = _raised_in_end_fade(house_config)
    house.deaf.add(LAMP)
    house.run(over + timedelta(minutes=5))
    house.deaf.clear()
    house.run(_at(3, 18))
    assert _lamps(house) == normal and _hold(house, LAMP) is None


def test_a_lost_last_off_of_a_raise_fade_ends_the_hold_and_makes_no_new_one(house_config):
    """The next SNAPs show the lamp still on: read against the kept off command, that would be a new hand hold."""
    normal = _normal_evening(house_config)
    house, over = _raised_in_end_fade(house_config)
    house.deaf_to_off.add(LAMP)
    house.run(over + timedelta(minutes=1))
    assert _hold(house, LAMP) is None and 2 < house.levels[LAMP] < 90
    house.sent.clear()
    house.run(over + timedelta(minutes=30))
    assert _hold(house, LAMP) is None and not _sent(house, LAMP)
    house.deaf_to_off.clear()
    house.run(_at(3, 18))
    assert _lamps(house) == normal


def test_a_raise_that_ends_while_the_link_is_down_is_judged_at_the_reconnect(house_config):
    house, over = _raised_in_end_fade(house_config)
    house.step(LinkDownEvent())
    house.snapped = _at(9, 0)
    house.run(over + timedelta(minutes=5))
    assert _hold(house, LAMP) == ("end_fade_raise", 90)
    house.levels[LAMP] = 60
    house.step(SnapEvent(house._reports()))
    assert _hold(house, LAMP) == ("hand_outside_hours", 60)


def test_a_lifx_hand_being_confirmed_as_a_raise_ends_is_not_dropped(house_config):
    house, over = _raised_in_end_fade(house_config)
    house.deaf.add(LAMP)
    house.run(over - timedelta(seconds=10))
    house.now, house.levels[LAMP] = over, 50
    house.step(LightReportEvent(house._report(LAMP, lifx=True)))  # the first report, in the step where the raise ends
    house.wait(seconds=30)
    assert _hold(house, LAMP) == ("end_fade_raise", 50)


def test_a_raise_that_stays_has_no_end(house_config):
    room = replace(house_config.rooms["downstairs_lamps"], end_fade_raise=None)
    config = replace(house_config, rooms={**house_config.rooms, "downstairs_lamps": room})
    house = House(config, _at(2, 22))
    house.run(_at(2, 23, 40))
    house.hand(LAMP, 90)
    house.run(_at(3, 3))
    assert _hold(house, LAMP) == ("end_fade_raise", 90)


# -- pending sensor rise dropped on presence loss / sensor down; no waiting-room off delay ----------------------


def _sensed_gone(house: House, seconds: int = 30) -> None:
    house.step(SensorEvent("bar_epp", occupancy=False, pir=False))
    house.wait(seconds=seconds)


def _sensed_again(house: House) -> None:
    house.step(SensorEvent("bar_epp", occupancy=True, pir=True))


def _restart_before_snap(house: House, unread: tuple[int, ...]) -> None:
    """Restart with sensors baselined clear, before the first snapshot arrives (room not started yet)."""
    saved = PersistedState.from_dict(house.brain.state.to_dict())
    house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
    house.unread = set(unread)
    house.sent.clear()
    house.step(PhoneEvent("p", True), *(e for sid in SENSORS for e in sensor_baseline(sid)))


def test_a_dropped_rise_does_not_walk_in_on_presence_only(house_config):
    """Review reproduction: a pending rise is dropped when presence is lost, so a later presence-only reading on
    an xy sensor with TV unread does not turn switched-off lamps back on."""
    house = _living_evening(house_config)
    house.hand(LEFT_LAMP, 0)
    house.hand(RIGHT_LAMP, 0)
    _restart_before_snap(house, (TV,))
    _sensed_again(house)
    assert house.brain.occupancy.core.rise_pending("living_room")
    house.now += timedelta(seconds=30)
    house.step(SensorEvent("bar_epp", occupancy=False, pir=False))
    house.now += timedelta(seconds=300)
    house.step()
    assert not house.brain.occupancy.core.rise_pending("living_room")
    house.step(SensorEvent("bar_epp", occupancy=True, pir=False))
    house.step(SnapEvent(house._reports()))
    house.wait(seconds=30)
    assert house.levels[LEFT_LAMP] == house.levels[RIGHT_LAMP] == 0
    assert _hold(house, LEFT_LAMP) == _hold(house, RIGHT_LAMP) == ("hand", 0)
    assert not _sent(house, LEFT_LAMP, RIGHT_LAMP)


def test_a_dropped_rise_does_not_walk_in_on_reconnect_baseline(house_config):
    """Same as above, with a sensor link drop and an occupied reconnect baseline instead of a presence-only reading."""
    house = _living_evening(house_config)
    house.hand(LEFT_LAMP, 0)
    house.hand(RIGHT_LAMP, 0)
    _restart_before_snap(house, (TV,))
    _sensed_again(house)
    house.now += timedelta(seconds=30)
    house.step(SensorEvent("bar_epp", occupancy=False, pir=False))
    house.now += timedelta(seconds=300)
    house.step(SensorLinkEvent("bar_epp", False))
    house.now += timedelta(seconds=10)
    house.step(*sensor_baseline("bar_epp", occupied=True))
    house.step(SnapEvent(house._reports()))
    house.wait(seconds=30)
    assert not house.brain.occupancy.core.rise_pending("living_room")
    assert house.levels[LEFT_LAMP] == house.levels[RIGHT_LAMP] == 0
    assert _hold(house, LEFT_LAMP) == _hold(house, RIGHT_LAMP) == ("hand", 0)
    assert not _sent(house, LEFT_LAMP, RIGHT_LAMP)


def test_a_sensor_down_drops_a_pending_rise(house_config):
    """A sensor going down (no information) with no other up sensor reporting presence counts as presence lost for a
    pending rise: a later occupied reconnect baseline does not turn switched-off lamps on."""
    house = _living_evening(house_config)
    house.hand(LEFT_LAMP, 0)
    house.hand(RIGHT_LAMP, 0)
    _restart_before_snap(house, (TV,))
    _sensed_again(house)
    assert house.brain.occupancy.core.rise_pending("living_room")
    house.step(SensorLinkEvent("bar_epp", False))
    assert not house.brain.occupancy.core.rise_pending("living_room")
    house.wait(seconds=10)
    house.step(*sensor_baseline("bar_epp", occupied=True))
    assert not house.brain.occupancy.core.rise_pending("living_room")
    house.step(SnapEvent(house._reports()))
    house.wait(seconds=30)
    assert house.levels[LEFT_LAMP] == house.levels[RIGHT_LAMP] == 0
    assert _hold(house, LEFT_LAMP) == _hold(house, RIGHT_LAMP) == ("hand", 0)
    assert not _sent(house, LEFT_LAMP, RIGHT_LAMP)


def test_a_rise_with_unread_light_starts_readable_lights(house_config):
    """Rise, presence stays, unread light never read: rise_pending starts the room immediately as a walk-in;
    readable lights turn on and the unread light gets no command."""
    house = _living_evening(house_config)
    for lid in LIVING:
        house.levels[lid] = 0
    _restart_with_unread(house, (TV,), present="bar_epp")
    house.wait(seconds=30)
    _sensed_gone(house, 30)
    _sensed_again(house)
    house.wait(seconds=5)
    assert all(house.levels[lid] == 45 for lid in (LEFT_LAMP, RIGHT_LAMP)), house.levels
    assert not _sent(house, TV)


def test_a_lamp_that_reads_on_after_an_unread_walk_in_is_never_switched_off(house_config):
    house = _living_evening(house_config)
    house.levels[LEFT_LAMP] = house.levels[RIGHT_LAMP] = 0
    _restart_with_unread(house, (TV,), present="bar_epp")
    house.wait(seconds=30)
    house.step(SensorEvent("bar_epp", pir=True))
    house.wait(seconds=10)
    _read(house, TV)
    house.wait(minutes=5)
    assert house.levels[TV] > 0 and not [c for c in _sent(house, TV) if not c.value]


def test_saved_hand_off_holds_outlast_an_unread_walk_in(house_config):
    house = _living_evening(house_config)
    house.hand(LEFT_LAMP, 0)
    house.levels[RIGHT_LAMP] = 0
    _restart_with_unread(house, (TV,), present="bar_epp")
    house.wait(seconds=30)
    house.step(SensorEvent("bar_epp", pir=True))
    house.wait(seconds=10)
    assert _hold(house, LEFT_LAMP) == ("hand", 0) and house.levels[LEFT_LAMP] == 0
    assert _hold(house, RIGHT_LAMP) == ("hand", 0) and house.levels[RIGHT_LAMP] == 0
    assert _room(house, "living_room") == "people"


def test_leaving_a_waiting_room_ends_the_wait_as_vacant(house_config):
    house = _living_evening(house_config)
    house.levels[LEFT_LAMP] = house.levels[RIGHT_LAMP] = 0
    _restart_with_unread(house, (TV,), present="bar_epp")
    house.wait(seconds=30)
    _sensed_gone(house, 30)
    assert _room(house, "living_room") == "vacant" and not _sent(house, LEFT_LAMP, RIGHT_LAMP, TV)


@pytest.mark.parametrize("unread", [(), (TV,)], ids=["read", "unread"])
def test_saved_nonzero_off_delay_loads_and_keeps_hand_off_lamps_off(house_config, unread):
    """Saved state written with a nonzero off delay by older code loads cleanly and does not turn hand-off lamps on."""
    house = _living_evening(house_config)
    house.hand(LEFT_LAMP, 0)
    house.hand(RIGHT_LAMP, 0)
    saved_dict = house.brain.state.to_dict()
    saved_dict["rooms"]["living_room"]["occupancy"] = "clearing"
    saved_dict["rooms"]["living_room"]["since"] = house.now.isoformat()
    saved_dict["rooms"]["living_room"]["clearing_delay"] = 1800.0
    saved = PersistedState.from_dict(saved_dict)
    house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
    house.unread = set(unread)
    house.sent.clear()
    house.step(
        PhoneEvent("p", True),
        *(e for sid in SENSORS for e in sensor_baseline(sid, occupied=False)),
        SnapEvent(house._reports()),
    )
    house.wait(seconds=30)
    house.step(SensorEvent("bar_epp", occupancy=True, pir=False))
    house.wait(seconds=30)
    assert house.levels[LEFT_LAMP] == house.levels[RIGHT_LAMP] == 0
    assert not _sent(house, LEFT_LAMP, RIGHT_LAMP)


@pytest.mark.parametrize("key", ["off_delay", "off_delay_held", "off_delay_night"])
def test_config_refuses_nonzero_off_delay(key):
    from pathlib import Path

    import yaml

    from dls.config import ConfigError, load_config_dict
    from tests.conftest import TEST_LOCATION

    house_yaml = (Path(__file__).resolve().parents[1] / "config" / "house.yaml").read_text(encoding="utf-8")
    raw = yaml.safe_load(house_yaml)
    # Absent keys and 0s load cleanly.
    load_config_dict(raw, location=TEST_LOCATION)
    raw["profiles"]["living"][key] = "0s"
    load_config_dict(raw, location=TEST_LOCATION)
    # Any value above 0 on a profile is refused with an error naming the profile and key.
    raw["profiles"]["living"][key] = "1s"
    with pytest.raises(ConfigError) as exc_info:
        load_config_dict(raw, location=TEST_LOCATION)
    msg = str(exc_info.value)
    assert "living" in msg and key in msg, msg
    # Any value above 0 on a room is refused with an error naming the room and key.
    raw_room = yaml.safe_load(house_yaml)
    raw_room["rooms"]["living_room"][key] = "5m"
    with pytest.raises(ConfigError) as exc_info:
        load_config_dict(raw_room, location=TEST_LOCATION)
    msg = str(exc_info.value)
    assert "living_room" in msg and key in msg, msg


@pytest.mark.parametrize("key", ["off_delay", "off_delay_held", "off_delay_night"])
@pytest.mark.parametrize("where", ["profile", "room"])
def test_unreadable_off_delay_refuses_only_its_item(key, where):
    """An off delay parse_duration cannot read refuses only the profile or room that uses it; the house still loads."""
    from pathlib import Path

    import yaml
    from dls.config import load_config_dict
    from tests.conftest import TEST_LOCATION

    house_yaml = (Path(__file__).resolve().parents[1] / "config" / "house.yaml").read_text(encoding="utf-8")
    raw = yaml.safe_load(house_yaml)
    if where == "profile":
        raw["profiles"]["living"][key] = "20min"
        refused = {"living_room"}
    else:
        raw["rooms"]["laundry"][key] = "20min"
        refused = {"laundry"}
    config = load_config_dict(raw, location=TEST_LOCATION)
    assert refused.isdisjoint(config.rooms), sorted(config.rooms)
    assert refused <= set(config.room_errors), sorted(config.room_errors)
    assert set(config.rooms) >= {"downstairs_lamps", "guest_bedroom", "upstairs"} - refused
    if where == "profile":
        assert "living" not in config.profiles
    else:
        assert "laundry" in config.room_errors


def test_readable_nonzero_off_delay_still_refused_next_to_unreadable():
    from pathlib import Path

    import yaml
    from dls.config import ConfigError, load_config_dict
    from tests.conftest import TEST_LOCATION

    house_yaml = (Path(__file__).resolve().parents[1] / "config" / "house.yaml").read_text(encoding="utf-8")
    raw = yaml.safe_load(house_yaml)
    raw["profiles"]["living"]["off_delay"] = "20min"
    raw["rooms"]["laundry"]["off_delay_held"] = "5m"
    with pytest.raises(ConfigError) as exc_info:
        load_config_dict(raw, location=TEST_LOCATION)
    msg = str(exc_info.value)
    assert "laundry" in msg and "off_delay_held" in msg, msg


# -- a light that stays unreadable (row C) ----------------------------------------------------------------------


def _unreadable(house: House) -> list[str]:
    return [alert for alert in house.brain.alerts if alert.endswith("not readable")]


def _waiting_living(config, *, shadow: bool = False) -> House:
    """An emptied living room, then a restart with someone there and the TV light unread: the room waits."""
    house = _living_evening(config)
    house.step(SensorEvent("bar_epp", occupancy=False, pir=False))
    house.wait(minutes=3)
    house.levels.update(dict.fromkeys(LIVING, 0))
    house.brain.config = replace(config, shadow=shadow)
    _restart_with_unread(house, (TV,), present="bar_epp")
    assert "living_room" in house.brain.volatile.rooms_awaiting_lights
    return house


def test_a_light_unread_for_less_than_the_limit_is_judged_as_today(house_config):
    house = _waiting_living(house_config)
    house.wait(seconds=119)
    assert "living_room" in house.brain.volatile.rooms_awaiting_lights and not _unreadable(house)
    _read(house, TV)
    assert not house.brain.volatile.rooms_awaiting_lights and not _unreadable(house)


def test_a_room_waits_two_minutes_for_an_unread_light_then_starts_and_names_it(house_config):
    house = _waiting_living(house_config)
    house.wait(seconds=120)
    assert not house.brain.volatile.rooms_awaiting_lights
    name = house_config.light_name(TV)
    assert _unreadable(house) == [f"{name} not readable"]
    house.step(SensorEvent("bar_epp", pir=True))
    assert house.levels[LEFT_LAMP] > 0 and house.levels[RIGHT_LAMP] > 0
    house.wait(minutes=8)
    _read(house, TV)
    house.wait(seconds=40)
    assert not _unreadable(house) and house.levels[TV] > 0


def test_a_not_readable_light_stays_named_across_a_link_drop(house_config):
    house = _waiting_living(house_config)
    house.wait(seconds=150)  # past the 2 min limit
    name = house_config.light_name(TV)
    assert _unreadable(house) == [f"{name} not readable"]
    house.step(LinkDownEvent())
    assert _unreadable(house) == [f"{name} not readable"]


def test_a_tap_in_the_wait_keeps_its_hold_past_the_limit(house_config):
    house = _waiting_living(house_config)
    house.hand(LEFT_LAMP, 60)
    house.wait(minutes=2)
    assert not house.brain.volatile.rooms_awaiting_lights and _unreadable(house)
    assert _hold(house, LEFT_LAMP) == ("hand", 60) and house.levels[LEFT_LAMP] == 60


def test_a_scene_in_the_wait_keeps_its_hold_past_the_limit(house_config):
    house = _waiting_living(house_config)
    house.levels[LEFT_LAMP] = 60
    house.step(LightReportEvent(house._report(LEFT_LAMP)))
    house.scene("Movie")
    before = _hold(house, LEFT_LAMP)
    house.wait(minutes=2)
    assert not house.brain.volatile.rooms_awaiting_lights and _unreadable(house)
    assert before is not None and _hold(house, LEFT_LAMP) == before


def test_a_second_restart_starts_a_new_wait(house_config):
    house = _waiting_living(house_config)
    house.wait(seconds=90)
    _restart_with_unread(house, (TV,), present="bar_epp")
    house.wait(seconds=90)
    assert "living_room" in house.brain.volatile.rooms_awaiting_lights and not _unreadable(house)
    house.wait(seconds=30)
    assert not house.brain.volatile.rooms_awaiting_lights and _unreadable(house)


def test_shadow_ends_the_wait_with_no_hand_and_no_command(house_config):
    house = _waiting_living(house_config, shadow=True)
    holds = dict(house.brain.state.overrides)
    house.sent.clear()
    house.wait(minutes=3)
    assert not house.brain.volatile.rooms_awaiting_lights and not house.sent
    assert house.brain.state.overrides == holds


def test_no_unreadable_alert_while_the_link_is_down_or_before_a_snapshot(house_config):
    house = _living_evening(house_config)
    house.unread = {TV}
    house.step(LightReportEvent(house._report(TV)))
    house.wait(seconds=90)
    house.step(LinkDownEvent())
    for minute in range(1, 6):
        house.brain.step(house.now + timedelta(minutes=minute), [])  # no snapshot: the link stays down
    assert not _unreadable(house)

    brain = Brain(house_config)
    for minute in range(5):
        brain.step(_at(2, 18, minute), [])
    assert not [alert for alert in brain.alerts if "not readable" in alert]


def test_not_readable_replaces_not_responding_until_the_light_reports(house_config):
    house = _living_evening(house_config)
    name = house_config.light_name(TV)
    house.unread = {TV}
    house.step(LightReportEvent(house._report(TV)))
    house.brain.volatile.not_responding.add(TV)
    house.wait(seconds=119)
    assert f"{name} not responding" in house.brain.alerts and not _unreadable(house)
    house.wait(seconds=1)
    assert [a for a in house.brain.alerts if a.startswith(name)] == [f"{name} not readable"]
    _read(house, TV)
    assert not _unreadable(house)


def test_not_readable_replaces_refused_while_the_light_is_unread(house_config):
    house = _living_evening(house_config)
    name = house_config.light_name(TV)
    house.unread = {TV}
    house.step(LightReportEvent(house._report(TV)))
    house.brain.volatile.refused_lights[TV] = "LIGHT"
    house.wait(seconds=119)
    assert f"{name} refused LIGHT" in house.brain.alerts and not _unreadable(house)
    house.wait(seconds=1)
    assert [a for a in house.brain.alerts if a.startswith(name)] == [f"{name} not readable"]


# -- an empty room found lit at restart, with one light unreadable ----------------------------------------------


def _empty_lit_restart_with_tv_unread(config) -> House:
    house = _living_evening(config)
    _restart_with_unread(house, (TV,), present=None)
    house.wait(seconds=40)
    return house


def test_an_unreadable_light_does_not_keep_an_empty_rooms_other_lights_on(house_config):
    house = _empty_lit_restart_with_tv_unread(house_config)
    assert house.levels[LEFT_LAMP] == 0 and house.levels[RIGHT_LAMP] == 0
    house.wait(minutes=30)
    assert _room(house, "living_room") == "vacant" and not _sent(house, TV)
    assert _unreadable(house) == [f"{house_config.light_name(TV)} not readable"]


@pytest.mark.parametrize("read_by", ["report", "periodic", "reconnect"])
def test_an_unreadable_light_read_later_in_an_empty_room_fades_off(house_config, read_by):
    house = _empty_lit_restart_with_tv_unread(house_config)
    house.wait(minutes=5)
    assert house.levels[TV] > 0
    if read_by == "report":
        _read(house, TV)
    else:
        house.unread.clear()
        if read_by == "periodic":
            house.step(SnapEvent(house._reports(), reconcile=False))
        else:
            house.step(LinkDownEvent())
            house.step(AutomationEvent(True), SnapEvent(house._reports()))
            house.snapped = house.now
    house.wait(minutes=1)
    assert all(house.levels[lid] == 0 for lid in LIVING) and TV not in house.brain.state.overrides


def test_a_second_restart_still_owes_the_unread_light_its_fade(house_config):
    house = _empty_lit_restart_with_tv_unread(house_config)  # the other lights are off by now
    _restart_with_unread(house, (TV,), present=None)
    house.wait(seconds=40)
    house.unread.clear()
    house.step(LinkDownEvent())
    house.step(AutomationEvent(True), SnapEvent(house._reports()))  # its first read is a reconcile one
    house.snapped = house.now
    house.wait(minutes=1)
    assert house.levels[TV] == 0 and TV not in house.brain.state.overrides


def test_an_unreadable_light_read_after_a_walk_in_is_not_faded_off(house_config):
    house = _empty_lit_restart_with_tv_unread(house_config)
    house.step(SensorEvent("bar_epp", occupancy=True, pir=True))
    house.wait(seconds=40)
    _read(house, TV)
    house.wait(minutes=2)
    assert _room(house, "living_room") == "people" and all(house.levels[lid] > 0 for lid in LIVING)


def test_the_owed_fade_leaves_alone_a_light_switched_on_after_it(house_config):
    house = _empty_lit_restart_with_tv_unread(house_config)
    house.hand(LEFT_LAMP, 60)
    _read(house, TV)
    house.wait(minutes=2)
    assert house.levels[LEFT_LAMP] == 60 and house.levels[TV] == 0


def test_the_owed_fade_leaves_alone_an_unread_light_a_scene_has_set(house_config):
    scene = SceneConfig("Living", "Movie", ["living_room"], {TV: 30})
    config = replace(house_config, scenes={**house_config.scenes, "Living": {"Movie": scene}})
    house = _empty_lit_restart_with_tv_unread(config)
    house.step(SceneEvent("Living", "Movie"))
    house.levels[TV] = 30
    house.wait(seconds=10)
    _read(house, TV)
    house.wait(minutes=2)
    assert house.levels[TV] == 30 and house.brain.state.overrides[TV].kind == "scene"


def test_the_owed_fade_still_takes_a_light_with_a_scene_hold_from_before_the_restart(house_config):
    scene = SceneConfig("Living", "Movie", ["living_room"], {TV: 30})
    config = replace(house_config, scenes={**house_config.scenes, "Living": {"Movie": scene}})
    house = _living_evening(config)
    house.step(SceneEvent("Living", "Movie"))
    house.levels[TV] = 30
    house.wait(seconds=10)
    assert house.brain.state.overrides[TV].kind == "scene"
    _restart_with_unread(house, (TV,), present=None)
    house.wait(seconds=40)
    _read(house, TV)
    house.wait(minutes=2)
    assert house.levels[TV] == 0


def _wait_link_down(house: House, *, seconds: int) -> None:
    """Advance the clock with the link down and no snapshots."""
    until = house.now + timedelta(seconds=seconds)
    while house.now < until:
        house.now = min(until, house.now + TICK)
        house.brain.step(house.now, [])


@pytest.mark.parametrize("held", ["hand_on", "unheld"])
def test_link_drop_outlasting_the_unread_wait_keeps_the_restart_switch_off(house_config, held):
    house = _living_evening(house_config)
    if held == "hand_on":
        house.hand(LEFT_LAMP, 50)
    house.levels.update(dict.fromkeys(LIVING, 0))
    _restart_with_unread(house, (TV,), present="bar_epp")
    assert "living_room" in house.brain.volatile.rooms_awaiting_lights
    house.wait(seconds=30)
    house.step(LinkDownEvent())
    _wait_link_down(house, seconds=120)
    assert "living_room" not in house.brain._started_rooms
    assert "living_room" in house.brain.volatile.rooms_awaiting_lights
    assert not _unreadable(house)
    if held == "hand_on":
        assert _hold(house, LEFT_LAMP) == ("hand", 50)
    else:
        assert LEFT_LAMP in house.brain.state.last_level_cmds
    house.step(AutomationEvent(True), SnapEvent(house._reports()))
    house.snapped = house.now
    # The unread limit counts only from the reconcile snapshot (spec 9.3): the wait runs its 2 minutes again.
    assert "living_room" not in house.brain._started_rooms
    assert "living_room" in house.brain.volatile.rooms_awaiting_lights
    house.wait(seconds=119)
    assert "living_room" not in house.brain._started_rooms
    house.wait(seconds=1)
    assert "living_room" in house.brain._started_rooms
    assert not house.brain.volatile.rooms_awaiting_lights
    assert house.brain.state.overrides[LEFT_LAMP].is_off
    house.step(SensorEvent("bar_epp", pir=True))
    house.wait(seconds=40)
    assert house.levels[LEFT_LAMP] == 0 and house.brain.state.overrides[LEFT_LAMP].is_off


def test_link_drop_ending_before_room_start_still_expires_unread_limit_and_names_light(house_config):
    house = _living_evening(house_config)
    house.hand(LEFT_LAMP, 50)
    house.levels.update(dict.fromkeys(LIVING, 0))
    _restart_with_unread(house, (TV,), present="bar_epp")
    assert "living_room" in house.brain.volatile.rooms_awaiting_lights
    house.wait(seconds=30)
    house.step(LinkDownEvent())
    _wait_link_down(house, seconds=30)
    assert "living_room" in house.brain.volatile.rooms_awaiting_lights and not _unreadable(house)
    house.step(AutomationEvent(True), SnapEvent(house._reports()))
    house.snapped = house.now
    assert "living_room" in house.brain.volatile.rooms_awaiting_lights and not _unreadable(house)
    house.wait(seconds=119)  # the 2 minutes run again from the reconcile snapshot (spec 9.3)
    assert "living_room" in house.brain.volatile.rooms_awaiting_lights and not _unreadable(house)
    house.wait(seconds=1)
    assert not house.brain.volatile.rooms_awaiting_lights
    assert house.brain.state.overrides[LEFT_LAMP].is_off
    assert _unreadable(house) == [f"{house_config.light_name(TV)} not readable"]  # the same 2 minutes, from the SNAP
    house.step(SensorEvent("bar_epp", pir=True))
    house.wait(seconds=40)
    assert house.levels[LEFT_LAMP] == 0 and house.brain.state.overrides[LEFT_LAMP].is_off


@pytest.mark.parametrize("drop", [False, True], ids=["link_up", "link_drop"])
def test_link_drop_keeps_the_fade_owed_to_an_empty_room_found_lit_at_restart(house_config, drop):
    house = _living_evening(house_config)
    _restart_with_unread(house, (TV,), present=None)
    house.wait(seconds=40)
    assert "living_room" in house.brain._started_rooms and house.levels[TV] > 0  # the unread light's fade is owed
    if drop:
        house.step(LinkDownEvent())
        _wait_link_down(house, seconds=60)
        house.step(AutomationEvent(True), SnapEvent(house._reports()))
        house.snapped = house.now
    _read(house, TV)
    house.wait(minutes=1)
    assert all(house.levels[lid] == 0 for lid in LIVING)


def _emptied_link_down(config) -> House:
    """The living room empties while the actuator link is down; its lamps are still on."""
    house = _living_evening(config)
    house.step(LinkDownEvent())
    house.step(SensorEvent("bar_epp", occupancy=False, pir=False))
    _wait_link_down(house, seconds=600)
    assert _room(house, "living_room") == "vacant" and all(house.levels[lid] > 0 for lid in LIVING)
    return house


def _link_back(house: House) -> None:
    house.sent.clear()
    house.step(AutomationEvent(True), SnapEvent(house._reports()))
    house.snapped = house.now


def test_a_room_that_empties_while_the_link_is_down_fades_at_the_reconnect(house_config):
    house = _emptied_link_down(house_config)
    _link_back(house)
    house.wait(seconds=1)
    assert all(house.levels[lid] == 0 for lid in LIVING)
    connected = list(_sent(house, *LIVING))
    assert len([c for c in connected if c.value == 0 and c.transition == "vacancy"]) == len(LIVING)
    house.wait(minutes=5)
    assert _sent(house, *LIVING) == connected


@pytest.mark.parametrize("back_minutes", [10, 40], ids=["before_the_delay_ends", "after_the_delay_ends"])
def test_the_off_delay_while_the_link_is_down_counts_from_the_empty_moment(house_config, back_minutes):
    house = _living_evening(house_config, off_delay=timedelta(minutes=30))
    house.step(LinkDownEvent())
    house.step(SensorEvent("bar_epp", occupancy=False, pir=False))
    empty_at = house.now
    _wait_link_down(house, seconds=back_minutes * 60)
    assert (_room(house, "living_room") == "vacant") == (back_minutes > 30)
    house.step(AutomationEvent(True), SnapEvent(house._reports()))
    house.snapped = house.now
    house.run(empty_at + timedelta(minutes=20))
    if back_minutes < 30:
        assert all(house.levels[lid] > 0 for lid in LIVING)  # still clearing: no fade while the delay runs
        house.run(empty_at + timedelta(minutes=29))
        assert all(house.levels[lid] > 0 for lid in LIVING)
    house.run(empty_at + timedelta(minutes=31))
    assert all(house.levels[lid] == 0 for lid in LIVING)


def test_a_second_link_drop_during_the_owed_fade_finishes_it_at_the_next_reconnect(house_config):
    house = _emptied_link_down(house_config)
    house.deaf_to_off.update(LIVING)  # the fade starts but the lamps have not finished when the link drops again
    _link_back(house)
    assert len([c for c in _sent(house, *LIVING) if c.value == 0 and c.transition == "vacancy"]) == len(LIVING)
    house.step(LinkDownEvent())
    house.deaf_to_off.clear()
    for lid in LIVING:
        house.levels[lid] = 25
    _wait_link_down(house, seconds=30)
    _link_back(house)
    house.wait(seconds=1)
    assert all(house.levels[lid] == 0 for lid in LIVING)
    assert len([c for c in _sent(house, *LIVING) if c.value == 0 and c.transition == "vacancy"]) == len(LIVING)


def test_the_owed_fade_waits_for_the_snapshot_after_the_link_returns(house_config):
    house = _emptied_link_down(house_config)
    house.sent.clear()
    house.step(AutomationEvent(True))
    for _ in range(5):
        house.now += TICK
        house.brain.step(house.now, [])
    assert not _sent(house, *LIVING) and all(house.levels[lid] > 0 for lid in LIVING)
    house.step(SnapEvent(house._reports()))
    house.snapped = house.now
    house.wait(seconds=1)
    assert all(house.levels[lid] == 0 for lid in LIVING)


def test_an_unreadable_light_in_the_reconnect_snapshot_fades_when_it_is_read(house_config):
    house = _emptied_link_down(house_config)
    house.unread = {TV}
    _link_back(house)
    house.wait(seconds=1)
    assert house.levels[LEFT_LAMP] == house.levels[RIGHT_LAMP] == 0 and house.levels[TV] > 0
    assert not _sent(house, TV)
    house.wait(seconds=120)
    assert _unreadable(house) == [f"{house_config.light_name(TV)} not readable"]
    house.unread.clear()
    _read(house, TV)
    house.wait(seconds=1)
    assert house.levels[TV] == 0


@pytest.mark.parametrize("when", ["before", "with"], ids=["before_reconnect", "at_reconnect"])
def test_a_return_before_or_at_the_reconnect_keeps_the_room_lit(house_config, when):
    house = _emptied_link_down(house_config)
    if when == "before":
        house.step(SensorEvent("bar_epp", occupancy=True, pir=True))
        _link_back(house)
    else:
        house.step(
            AutomationEvent(True), SnapEvent(house._reports()), SensorEvent("bar_epp", occupancy=True, pir=True),
        )
    house.wait(seconds=5)
    assert _room(house, "living_room") == "people"
    assert all(house.levels[lid] > 0 for lid in LIVING)


@pytest.mark.parametrize("how", ["off", "on"])
def test_a_hand_switch_while_the_link_is_down_is_judged_by_the_present_rules(house_config, how):
    house = _emptied_link_down(house_config)
    house.levels[TV] = 0 if how == "off" else 60
    _link_back(house)
    house.wait(seconds=1)
    if how == "off":
        assert house.levels[TV] == 0 and house.levels[LEFT_LAMP] == 0 and house.levels[RIGHT_LAMP] == 0
        assert TV not in house.brain.state.overrides
    else:
        assert house.levels[TV] == 0 and house.levels[LEFT_LAMP] == 0 and house.levels[RIGHT_LAMP] == 0
        assert TV not in house.brain.state.overrides


@pytest.mark.parametrize("level", [60, 0], ids=["on", "off"])
def test_a_hand_switch_while_the_link_is_down_in_an_occupied_room_is_kept(house_config, level):
    house = _living_evening(house_config)
    house.step(LinkDownEvent())
    house.levels[TV] = level
    _link_back(house)
    house.wait(seconds=5)
    ov = house.brain.state.overrides[TV]
    assert (ov.kind, ov.level, ov.is_off) == ("hand", level, level == 0)
    assert house.levels[TV] == level


def test_a_restart_while_the_link_is_down_and_the_room_is_empty_fades_at_the_reconnect(house_config):
    house = _emptied_link_down(house_config)
    saved = PersistedState.from_dict(house.brain.state.to_dict())
    house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
    house.sent.clear()
    house.step(
        AutomationEvent(True), PhoneEvent("p", True),
        *(e for sid in SENSORS for e in sensor_baseline(sid, occupied=False)), SnapEvent(house._reports()),
    )
    house.snapped = house.now
    house.wait(seconds=1)
    assert all(house.levels[lid] == 0 for lid in LIVING)


def test_presence_unknown_at_the_reconnect_fades_nothing_and_raises_the_sensor_alert(house_config):
    house = _living_evening(house_config)
    house.step(LinkDownEvent())
    house.step(SensorLostEvent("bar_epp"))
    house.sent.clear()
    house.step(AutomationEvent(True), SnapEvent(house._reports()))
    house.snapped = house.now
    house.wait(seconds=30)
    assert "presence_sensor_down{sensor=bar_epp}" in house.brain.occupancy.alerts
    assert all(house.levels[lid] > 0 for lid in LIVING)
    assert not _sent(house, *LIVING)


def test_the_owed_fade_in_shadow_sends_nothing(house_config):
    house = _living_evening(house_config)
    house.brain.config = replace(house_config, shadow=True)
    house.step(LinkDownEvent())
    house.step(SensorEvent("bar_epp", occupancy=False, pir=False))
    _wait_link_down(house, seconds=600)
    _link_back(house)
    house.wait(seconds=5)
    assert not house.sent
    assert all(house.levels[lid] > 0 for lid in LIVING)


def _unread_raise(config, how: str) -> tuple[House, datetime]:
    """A raised lamp that reads `-` after a gap; also returns when its raise is given up."""
    house, ended = _raised(config)
    if how == "restart":
        saved = PersistedState.from_dict(house.brain.state.to_dict())
        house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
        first = [PhoneEvent("p", True)]
    else:
        house.step(LinkDownEvent())
        first = [AutomationEvent(True)]
    house.unread = {LAMP}
    house.step(*first, SnapEvent(house._reports()))
    return house, ended + timedelta(minutes=2)


@pytest.mark.parametrize("how", ["restart", "link_drop"])
def test_a_raise_on_an_unread_light_read_before_its_limit_is_judged_as_today(house_config, how):
    house, limit = _unread_raise(house_config, how)
    house.run(limit - timedelta(seconds=1))
    assert _hold(house, LAMP) == ("end_fade_raise", 90)
    house.sent.clear()
    _read(house, LAMP)
    house.wait(seconds=40)
    assert _hold(house, LAMP) is None and house.levels[LAMP] == 90 and not _sent(house, LAMP)


@pytest.mark.parametrize("again", [False, True], ids=["same_brain", "restarted_again"])
@pytest.mark.parametrize("how", ["restart", "link_drop"])
def test_a_raise_on_an_unread_light_ends_at_its_limit_and_the_light_returns(house_config, how, again):
    house, limit = _unread_raise(house_config, how)
    house.run(limit + timedelta(seconds=1))
    assert _hold(house, LAMP) is None
    if again:
        saved = PersistedState.from_dict(house.brain.state.to_dict())
        assert saved.lapsed_raises == {LAMP}
        house.brain = Brain(house.brain.config, state=saved, restarted_at=house.now)
        house.step(PhoneEvent("p", True), SnapEvent(house._reports()))
    house.sent.clear()
    _read(house, LAMP)
    house.wait(seconds=40)
    assert house.levels[LAMP] == 0 and _hold(house, LAMP) is None and _sent(house, LAMP)
    assert not house.brain.state.lapsed_raises


def test_a_state_file_without_lapsed_raises_keeps_its_holds(house_config):
    house, _ = _raised(house_config)
    raw = house.brain.state.to_dict()
    del raw["lapsed_raises"]
    loaded = PersistedState.from_dict(raw)
    assert loaded.lapsed_raises == set() and loaded.overrides == house.brain.state.overrides


def test_a_state_file_from_before_the_link_down_fix_keeps_its_holds_and_timers(house_config):
    """The fix adds no persisted field: an old state file keeps its holds and a saved clearing timer."""
    house = _living_evening(house_config)
    house.hand(LEFT_LAMP, 0)
    hold = house.brain.state.overrides[LEFT_LAMP]
    raw = house.brain.state.to_dict()
    raw["rooms"]["living_room"]["occupancy"] = "clearing"
    raw["rooms"]["living_room"]["since"] = house.now.isoformat()
    raw["rooms"]["living_room"]["clearing_delay"] = 1800.0
    loaded = PersistedState.from_dict(raw)
    assert loaded.overrides[LEFT_LAMP] == hold
    assert loaded.rooms["living_room"].occupancy == "clearing"
    assert loaded.rooms["living_room"].clearing_delay == timedelta(seconds=1800)
