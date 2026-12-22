"""The bedroom wake ramp follows the phone's next alarm (spec 8.3, `follow: phone_alarm`)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, time, timedelta

import pytest
import yaml
from dls.brain import (
    Brain,
    LightReportEvent,
    PhoneAlarmEvent,
    PhoneEvent,
    SensorEvent,
    SnapEvent,
)
from dls.config import load_config_dict
from dls.curve import HOME_TZ
from dls.state import LightReport, PersistedState
from dls.wake import apply_alarm_report, latch_fired_alarm, wake_time
from tests.conftest import CONFIG_PATH, sensor_baseline

BED = "upstairs"
LIGHT = 337
SENSOR = "bedroom_epp"
CLOCK = "com.google.android.deskclock"
OTHER = "com.example.nap"
SATURDAY = date(2026, 12, 19)
MONDAY = date(2026, 12, 21)
SPRING_FORWARD = date(2027, 3, 14)  # Sunday, 02:00 -> 03:00
FALL_BACK = date(2026, 11, 1)  # Sunday, 02:00 -> 01:00


def at(day: date, hour: int, minute: int = 0, second: int = 0) -> datetime:
    """A house wall-clock time as a UTC instant, so arithmetic in a test is elapsed time."""
    return datetime.combine(day, time(hour, minute, second), tzinfo=HOME_TZ).astimezone(UTC)


def raw_house() -> dict:
    return yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))


def assumed_house():
    """The bedroom without its sensor: the wake fills the room by the assumed-room rule."""
    raw = raw_house()
    room = raw["rooms"][BED]
    room["source"] = "assumed"
    del room["sensors"], room["daylight"]
    return load_config_dict(raw)


class Rig:
    """The real brain over lights that report each command back on the next step."""

    def __init__(self, config, start, *, state_path=None, restarted=False, levels=None, before_first_step=None):
        self.config, self.t, self.state_path = config, start, state_path
        if restarted:
            self.brain = Brain.from_state_file(config, state_path, restarted_at=start)
        else:
            self.brain = Brain(config, state_path=state_path)
        if before_first_step is not None:
            before_first_step(self.brain)
        self.levels = {lid: 0 for lid in config.watched_light_ids} | (levels or {})
        self.pending, self.sent = [], []
        sensors = [event for sid in config.sensors for event in sensor_baseline(sid, occupied=sid == SENSOR)]
        self.step(PhoneEvent("p", True), SnapEvent([self.report(lid) for lid in self.levels]), *sensors)

    def report(self, lid):
        return LightReport(lid, self.levels[lid], None, None, None, False, self.t)

    def step(self, *events):
        inputs, self.pending = [*self.pending, *events], []
        for command in self.brain.step(self.t, inputs):
            if command.kind != "SET":
                continue
            self.levels[command.light_id] = command.value
            self.pending.append(LightReportEvent(self.report(command.light_id)))
            if command.light_id == LIGHT:
                self.sent.append((self.t, command))

    def run(self, until, step=30):
        assert until >= self.t
        while self.t < until:
            self.t = min(self.t + timedelta(seconds=step), until)
            self.step()

    def alarm(self, alarm_at, package=CLOCK):
        self.step(PhoneAlarmEvent(alarm_at, package if alarm_at is not None else None, self.t))

    def walk_in(self):
        self.step(SensorEvent(SENSOR, occupancy=True, pir=True))
        self.step(SensorEvent(SENSOR, pir=False))

    def leave(self):
        self.step(SensorEvent(SENSOR, occupancy=False, pir=False))

    def hand(self, level):
        self.levels[LIGHT] = level
        self.step(LightReportEvent(self.report(LIGHT)))

    def bedtime(self):
        """In bed, light switched off at the keypad: a hand-off hold while the room stays occupied."""
        self.walk_in()
        self.run(self.t + timedelta(minutes=2))
        assert self.levels[LIGHT] > 0
        self.hand(0)
        assert self.brain.state.overrides[LIGHT].is_off

    @property
    def level(self):
        return self.levels[LIGHT]

    def commands(self, since, transition=None):
        return [(t, c) for t, c in self.sent if t >= since and (transition is None or c.transition == transition)]


def asleep(config, day, **kwargs) -> Rig:
    """Occupied bedroom at 22:00 the evening before `day`, light off by hand."""
    rig = Rig(config, at(day - timedelta(days=1), 22), **kwargs)
    rig.bedtime()
    return rig


def assert_full_ramp(rig, alarm_at, since):
    ramp = rig.commands(since, "wake")[:15]
    assert [c.value for _, c in ramp] == list(range(1, 16))
    last_at, last = ramp[-1]
    assert last_at + timedelta(milliseconds=last.fade_ms) == alarm_at
    assert alarm_at - timedelta(minutes=30) <= ramp[0][0] <= alarm_at - timedelta(minutes=28)


# ------------------------------------------------------------------ config

def test_shipped_config_follows_the_alarm_only_upstairs(house_config):
    alarm = house_config.phone_alarm
    assert (alarm.window_start, alarm.window_end) == (time(3), time(12))
    assert (alarm.hold, alarm.max_age, alarm.packages) == (timedelta(hours=1), timedelta(hours=36), {CLOCK})
    assert [rid for rid, room in house_config.rooms.items() if room.wake and room.wake.follow] == [BED]
    assert (house_config.wake_workday, house_config.wake_weekend) == (time(6, 45), time(8))


@pytest.mark.parametrize("change", [
    {"window": None}, {"hold": None}, {"max_age": None}, {"packages": None},  # None: the key is left out
    {"extra": 1}, {"window": ["12:00", "03:00"]}, {"window": ["03:00", "03:00"]}, {"window": ["03:00"]},
    {"hold": "0s"}, {"max_age": "0s"}, {"hold": -60}, {"packages": []}, {"packages": CLOCK}, {"packages": [""]},
])
def test_a_bad_phone_alarm_block_is_refused(change):
    raw = raw_house()
    for key, value in change.items():
        if value is None:
            del raw["phone_alarm"][key]
        else:
            raw["phone_alarm"][key] = value
    with pytest.raises(ValueError):
        load_config_dict(raw)


@pytest.mark.parametrize("mutate", [
    lambda raw: raw["rooms"][BED]["wake"].update(follow="calendar"),
    lambda raw: raw["rooms"][BED]["wake"].update(follow=None),
    lambda raw: raw.pop("phone_alarm"),
    lambda raw: raw["rooms"][BED]["wake"].pop("days"),
    lambda raw: raw["rooms"][BED]["wake"].pop("hold_until"),
])
def test_a_bad_follow_refuses_the_room(mutate):
    raw = raw_house()
    mutate(raw)
    config = load_config_dict(raw)
    assert BED not in config.rooms and BED in config.room_errors


# ------------------------------------------------------------------ state

def test_alarm_state_round_trips_and_old_files_load():
    state = PersistedState()
    house = state.house
    house.alarm_at, house.alarm_reported_at = at(MONDAY, 6), at(MONDAY, 1)
    house.alarm_ever_reported, house.alarm_fired_at = True, at(SATURDAY, 7)
    loaded = PersistedState.from_dict(json.loads(json.dumps(state.to_dict()))).house
    assert loaded == house
    assert all(value.tzinfo for value in (loaded.alarm_at, loaded.alarm_reported_at, loaded.alarm_fired_at))
    old = state.to_dict()
    for key in ("alarm_at", "alarm_reported_at", "alarm_ever_reported", "alarm_fired_at"):
        del old["house"][key]
    empty = PersistedState.from_dict(old).house
    assert (empty.alarm_at, empty.alarm_reported_at, empty.alarm_ever_reported, empty.alarm_fired_at) == (
        None, None, False, None)


# ------------------------------------------------------------------ the one wake-time rule

def _wake(config, state, day):
    return wake_time(config.rooms[BED], day, config, state)


def _reported(config, alarm_at, now, package=CLOCK, state=None):
    state = state or PersistedState()
    apply_alarm_report(state.house, alarm_at, package, now, now, config)
    return state


def test_never_reported_uses_the_schedule(house_config):
    wake = _wake(house_config, PersistedState(), MONDAY)
    assert (wake.source, wake.ramp_start, wake.wake_at, wake.hold_end) == (
        "schedule", at(MONDAY, 6, 15), at(MONDAY, 6, 45), at(MONDAY, 7, 45))
    assert _wake(house_config, PersistedState(), SATURDAY) is None


def test_a_fresh_alarm_sets_the_day_and_the_hold_moves_with_it(house_config):
    state = _reported(house_config, at(SATURDAY, 5, 10), at(SATURDAY, 0))
    wake = _wake(house_config, state, SATURDAY)
    assert (wake.source, wake.ramp_start, wake.wake_at, wake.hold_end) == (
        "alarm", at(SATURDAY, 4, 40), at(SATURDAY, 5, 10), at(SATURDAY, 6, 10))
    state = _reported(house_config, at(MONDAY + timedelta(days=1), 6), at(MONDAY, 0))
    assert _wake(house_config, state, MONDAY) is None  # the alarm is on another day: no wake, not the schedule


@pytest.mark.parametrize("hour, minute, wakes", [(2, 59, False), (3, 0, True), (12, 0, True), (12, 1, False)])
def test_the_window_ends_are_inclusive(house_config, hour, minute, wakes):
    state = _reported(house_config, at(MONDAY, hour, minute), at(MONDAY, 0))
    assert (_wake(house_config, state, MONDAY) is not None) is wakes


def test_no_alarm_set_means_no_wake(house_config):
    state = _reported(house_config, None, at(MONDAY, 0))
    assert _wake(house_config, state, MONDAY) is None


def test_no_alarm_is_judged_at_the_schedules_ramp_start(house_config):
    oldest = at(MONDAY, 6, 15) - timedelta(hours=36)
    assert _wake(house_config, _reported(house_config, None, oldest), MONDAY) is None
    assert _wake(house_config, _reported(house_config, None, oldest - timedelta(seconds=1)), MONDAY).source == "schedule"


@pytest.mark.parametrize("hour", [5, 10])
def test_an_alarm_is_judged_at_its_own_ramp_start(house_config, hour):
    alarm = at(MONDAY, hour)
    oldest = alarm - timedelta(hours=36, minutes=30)
    assert _wake(house_config, _reported(house_config, alarm, oldest), MONDAY).wake_at == alarm
    assert _wake(
        house_config, _reported(house_config, alarm, oldest - timedelta(seconds=1)), MONDAY).source == "schedule"


def test_a_room_without_follow_ignores_the_alarm():
    raw = raw_house()
    del raw["rooms"][BED]["wake"]["follow"]
    config = load_config_dict(raw)
    state = _reported(config, at(MONDAY, 5), at(MONDAY, 0))
    assert _wake(config, state, MONDAY).source == "schedule"


# ------------------------------------------------------------------ report rules

@pytest.mark.parametrize("stale_alarm_hour", [4, 6], ids=["hold over", "hold open"])
def test_a_late_report_does_not_replace_the_schedule_with_a_stale_alarm(house_config, stale_alarm_hour):
    """Phone silent since Saturday 01:00: Monday runs the schedule. The phone comes back in mid-ramp with the real
    06:45 alarm: the ramp goes on, and the old alarm is not taken for one that fired."""
    rig = asleep(house_config, MONDAY)
    since = rig.t
    rig.step(PhoneAlarmEvent(at(MONDAY, stale_alarm_hour), CLOCK, at(SATURDAY, 1)))
    rig.run(at(MONDAY, 6, 16))
    rig.alarm(at(MONDAY, 6, 45))
    assert rig.brain.state.house.alarm_fired_at is None
    rig.run(at(MONDAY, 6, 45))
    assert_full_ramp(rig, at(MONDAY, 6, 45), since)


def test_an_older_report_is_dropped(house_config):
    state = _reported(house_config, at(MONDAY, 6), at(MONDAY, 1))
    apply_alarm_report(state.house, None, None, at(MONDAY, 0, 59), at(MONDAY, 1, 1), house_config)
    assert state.house.alarm_at == at(MONDAY, 6) and state.house.alarm_reported_at == at(MONDAY, 1)


@pytest.mark.parametrize("package", [OTHER, None])
def test_another_apps_alarm_keeps_a_stored_future_alarm_but_is_a_report(house_config, package):
    state = _reported(house_config, at(MONDAY, 6), at(MONDAY, 0))
    apply_alarm_report(state.house, at(MONDAY, 4), package, at(MONDAY, 1), at(MONDAY, 1), house_config)
    assert state.house.alarm_at == at(MONDAY, 6) and state.house.alarm_reported_at == at(MONDAY, 1)


@pytest.mark.parametrize("package", [OTHER, None])
def test_another_apps_later_alarm_means_the_stored_one_is_gone(house_config, package):
    """The phone reports its earliest alarm: with 09:00 first in line, the 06:00 one no longer exists."""
    rig = asleep(house_config, MONDAY)
    rig.alarm(at(MONDAY, 6))
    rig.run(at(MONDAY, 4))
    rig.alarm(at(MONDAY, 9), package)
    since = rig.t
    rig.run(at(MONDAY, 8))
    assert rig.level == 0 and not rig.commands(since, "wake")


def test_another_apps_alarm_after_the_stored_one_passed_means_no_alarm(house_config):
    state = _reported(house_config, at(MONDAY, 6), at(MONDAY, 0))
    apply_alarm_report(state.house, at(MONDAY, 9), OTHER, at(MONDAY, 6, 30), at(MONDAY, 6, 30), house_config)
    assert state.house.alarm_at is None and state.house.alarm_fired_at == at(MONDAY, 6)
    fresh = PersistedState()
    apply_alarm_report(fresh.house, at(MONDAY, 9), OTHER, at(MONDAY, 0), at(MONDAY, 0), house_config)
    assert fresh.house.alarm_at is None and fresh.house.alarm_ever_reported


@pytest.mark.parametrize("before, fired", [(timedelta(minutes=2, seconds=1), False), (timedelta(minutes=2), True)])
def test_an_alarm_has_fired_from_two_minutes_before_it(house_config, before, fired):
    state = _reported(house_config, at(MONDAY, 6), at(MONDAY, 0))
    now = at(MONDAY, 6) - before
    apply_alarm_report(state.house, None, None, now, now, house_config)  # cancel or dismiss
    wake = _wake(house_config, state, MONDAY)
    assert (wake is not None and wake.source == "fired") is fired


@pytest.mark.parametrize("next_alarm", [at(MONDAY, 6, 10), at(MONDAY, 9), at(MONDAY + timedelta(days=1), 6), None])
def test_the_first_fired_alarm_of_a_day_stays(house_config, next_alarm):
    """A snooze, a second alarm, tomorrow's alarm and no alarm at all change nothing for this morning."""
    state = _reported(house_config, at(MONDAY, 6), at(MONDAY, 0))
    for minute, alarm in ((0, next_alarm), (20, next_alarm), (40, None)):
        now = at(MONDAY, 6, minute, 30)
        apply_alarm_report(state.house, alarm, CLOCK if alarm else None, now, now, house_config)
        wake = _wake(house_config, state, MONDAY)
        assert (wake.source, wake.wake_at, wake.hold_end) == ("fired", at(MONDAY, 6), at(MONDAY, 7))


def test_a_fired_alarm_outlasts_its_report(house_config):
    """The phone stays offline: the report goes stale during the hold and the wake does not move to the schedule."""
    state = _reported(house_config, at(MONDAY, 6), at(SATURDAY + timedelta(days=1), 18, 15))  # 35h45 before
    latch_fired_alarm(state.house, at(MONDAY, 5, 58), house_config)
    wake = _wake(house_config, state, MONDAY)
    assert (wake.source, wake.wake_at) == ("fired", at(MONDAY, 6))


@pytest.mark.parametrize("expires_in_ramp", [timedelta(0), timedelta(minutes=10), timedelta(minutes=29)])
@pytest.mark.parametrize("day", [SATURDAY, MONDAY])
def test_a_report_that_ages_out_mid_ramp_does_not_end_the_wake(house_config, day, expires_in_ramp):
    rig = asleep(house_config, day)
    since = rig.t
    made = at(day, 5, 30) + expires_in_ramp - timedelta(hours=36)
    rig.step(PhoneAlarmEvent(at(day, 6), CLOCK, made))
    rig.run(at(day, 6))
    assert_full_ramp(rig, at(day, 6), since)
    rig.alarm(None)  # the phone comes back after the alarm rang
    rig.run(at(day, 6, 59))
    assert rig.level == 15 and rig.brain.state.house.alarm_fired_at == at(day, 6)


@pytest.mark.parametrize("alarm, made", [
    (at(MONDAY, 10), at(SATURDAY, 20)),  # still in date at 06:15, too old at the alarm's own ramp start
    (None, at(SATURDAY, 18)),  # too old at 06:15
])
def test_the_schedule_runs_whole_when_the_report_is_too_old(house_config, alarm, made):
    rig = asleep(house_config, MONDAY)
    since = rig.t
    rig.step(PhoneAlarmEvent(alarm, CLOCK if alarm else None, made))
    rig.run(at(MONDAY, 6, 45))
    assert_full_ramp(rig, at(MONDAY, 6, 45), since)
    rig.run(at(MONDAY, 7, 44))
    assert rig.level == 15
    done = rig.t
    rig.run(at(MONDAY, 10, 30))
    assert not rig.commands(done, "wake")


def test_a_no_alarm_report_that_ages_out_in_the_morning_starts_nothing(house_config):
    rig = asleep(house_config, MONDAY)
    rig.step(PhoneAlarmEvent(None, None, at(SATURDAY, 19)))  # 36 h old at 07:00
    since = rig.t
    rig.run(at(MONDAY, 8, 30))
    assert rig.level == 0 and not rig.commands(since)


def test_a_report_stale_at_the_ramp_start_leaves_the_schedule(house_config):
    rig = asleep(house_config, MONDAY)
    since = rig.t
    rig.step(PhoneAlarmEvent(at(MONDAY, 6), CLOCK, at(MONDAY, 5, 29) - timedelta(hours=36)))
    rig.run(at(MONDAY, 6, 45))
    assert_full_ramp(rig, at(MONDAY, 6, 45), since)


def test_an_alarm_already_stale_when_it_fired_counts_for_nothing(house_config):
    state = _reported(house_config, at(MONDAY, 6), at(SATURDAY, 1))
    latch_fired_alarm(state.house, at(MONDAY, 6), house_config)
    assert state.house.alarm_fired_at is None
    assert _wake(house_config, state, MONDAY).source == "schedule"


# ------------------------------------------------------------------ DST

@pytest.mark.parametrize("day", [SPRING_FORWARD, FALL_BACK])
@pytest.mark.parametrize("hour", [3, 6])
def test_ramp_and_hold_are_elapsed_time_across_a_dst_change(house_config, day, hour):
    state = _reported(house_config, at(day, hour), at(day - timedelta(days=1), 22))
    wake = _wake(house_config, state, day)
    assert wake.wake_at - wake.ramp_start == timedelta(minutes=30)
    assert wake.hold_end - wake.wake_at == timedelta(hours=1)
    assert wake.ramp_start.astimezone(HOME_TZ).date() == day


@pytest.mark.parametrize("day", [SPRING_FORWARD, FALL_BACK])
def test_max_age_is_elapsed_time_across_a_dst_change(house_config, day):
    monday = day + timedelta(days=1)
    oldest = at(monday, 6, 15) - timedelta(hours=36)
    assert _wake(house_config, _reported(house_config, None, oldest), monday) is None
    assert _wake(house_config, _reported(house_config, None, oldest - timedelta(seconds=1)), monday).source == "schedule"


@pytest.mark.parametrize("day", [SPRING_FORWARD, FALL_BACK])
def test_the_ramp_on_a_dst_day(house_config, day):
    rig = asleep(house_config, day)
    rig.alarm(at(day, 3))
    since = rig.t
    rig.run(at(day, 3))
    assert_full_ramp(rig, at(day, 3), since)


# ------------------------------------------------------------------ the brain, sensor room

def test_the_ramp_follows_a_saturday_alarm(house_config):
    rig = asleep(house_config, SATURDAY)
    rig.alarm(at(SATURDAY, 5, 10))
    since = rig.t
    rig.run(at(SATURDAY, 4, 39))
    assert rig.level == 0 and not rig.commands(since, "wake")
    rig.run(at(SATURDAY, 5, 10))
    assert_full_ramp(rig, at(SATURDAY, 5, 10), since)
    rig.run(at(SATURDAY, 6, 9))
    assert rig.level == 15  # holds for `hold` after the alarm
    rig.run(at(SATURDAY, 6, 20))
    assert rig.level != 15  # then the curve takes over by drift
    assert rig.brain.state.rooms[BED].wake_ended_day == SATURDAY.isoformat()


@pytest.mark.parametrize("alarm", [None, at(MONDAY, 13), at(MONDAY + timedelta(days=1), 6)])
def test_no_alarm_that_morning_means_no_ramp(house_config, alarm):
    rig = asleep(house_config, MONDAY)
    rig.alarm(alarm)
    since = rig.t
    rig.run(at(MONDAY, 8, 30))
    assert rig.level == 0 and not rig.commands(since)


@pytest.mark.parametrize("stale", [False, True])
def test_an_unknown_alarm_keeps_the_schedule(house_config, stale):
    rig = asleep(house_config, MONDAY)
    if stale:
        made = at(SATURDAY, 1)
        rig.step(PhoneAlarmEvent(None, None, made))
    since = rig.t
    rig.run(at(MONDAY, 6, 45))
    assert_full_ramp(rig, at(MONDAY, 6, 45), since)
    rig.run(at(MONDAY, 7, 44))
    assert rig.level == 15


@pytest.mark.parametrize("away", [True, False])
def test_the_ramp_needs_home_and_an_occupied_room(house_config, away):
    rig = asleep(house_config, MONDAY)
    rig.alarm(at(MONDAY, 6))
    if away:
        rig.step(PhoneEvent("p", False))
    else:
        rig.leave()
    rig.run(rig.t + timedelta(minutes=30))
    since = rig.t
    rig.run(at(MONDAY, 7))
    assert not rig.commands(since, "wake")


def assert_withdrawn_fade(rig, since, started_from):
    fade = rig.commands(since)
    assert fade and all(c.transition == "wake" for _, c in fade), fade
    values = [c.value for _, c in fade]
    assert values == sorted(values, reverse=True) and values[0] <= started_from and values[-1] == 0
    assert fade[-1][0] + timedelta(milliseconds=fade[-1][1].fade_ms) <= since + timedelta(minutes=5)


@pytest.mark.parametrize("new_alarm", [None, at(MONDAY + timedelta(days=1), 6), at(MONDAY, 8)])
def test_a_cancel_or_move_mid_ramp_fades_out_and_stays_dark(house_config, new_alarm):
    rig = asleep(house_config, MONDAY)
    rig.alarm(at(MONDAY, 6))
    rig.run(at(MONDAY, 5, 45))
    before = rig.level
    assert 7 <= before <= 9
    cancelled = rig.t
    rig.alarm(new_alarm)
    rig.run(at(MONDAY, 5, 55))
    assert rig.level == 0
    assert_withdrawn_fade(rig, cancelled, before)
    assert rig.brain.state.rooms[BED].wake_ended_day != MONDAY.isoformat()
    assert rig.brain.state.overrides[LIGHT].is_off  # the bedtime hand-off is back
    after = rig.t
    rig.run(at(MONDAY, 7, 25))
    assert not rig.commands(after)


def test_the_new_ramp_still_runs_after_a_move(house_config):
    rig = asleep(house_config, MONDAY)
    rig.alarm(at(MONDAY, 6))
    rig.run(at(MONDAY, 5, 45))
    rig.alarm(at(MONDAY, 8))
    rig.run(at(MONDAY, 7, 29))
    since = rig.t
    assert rig.level == 0
    rig.run(at(MONDAY, 8))
    assert_full_ramp(rig, at(MONDAY, 8), since)


def test_a_cancel_during_the_first_minute_leaves_the_room_dark(house_config):
    rig = asleep(house_config, MONDAY)
    rig.alarm(at(MONDAY, 6))
    rig.run(at(MONDAY, 5, 30), step=1)
    rig.alarm(None)
    cancelled = rig.t
    rig.run(at(MONDAY, 6, 30))
    assert rig.level == 0 and all(c.transition == "wake" for _, c in rig.commands(cancelled))


def test_a_move_that_keeps_the_session_open_never_steps_down(house_config):
    rig = asleep(house_config, MONDAY)
    rig.alarm(at(MONDAY, 6))
    rig.run(at(MONDAY, 5, 50))
    moved, level = rig.t, rig.level
    rig.alarm(at(MONDAY, 6, 15))  # ramp from 05:45: already started
    rig.run(at(MONDAY, 6, 15))
    values = [level] + [c.value for _, c in rig.commands(moved)]
    assert values == sorted(values) and rig.level == 15
    rig.run(at(MONDAY, 7, 14))
    assert rig.level == 15


def test_an_alarm_set_inside_its_ramp_joins_at_the_level_for_now(house_config):
    rig = asleep(house_config, MONDAY)
    rig.alarm(None)
    rig.run(at(MONDAY, 5, 50))
    rig.alarm(at(MONDAY, 6, 5))  # ramp from 05:35, half way
    first = rig.commands(rig.t, "wake")[0][1]
    assert (first.value, first.fade_ms) == (8, 1000)
    rig.run(at(MONDAY, 6, 5))
    assert rig.level == 15


@pytest.mark.parametrize("report", [None, at(MONDAY, 9), at(MONDAY, 6, 9)])
def test_from_two_minutes_before_the_alarm_nothing_changes_it(house_config, report):
    rig = asleep(house_config, MONDAY)
    rig.alarm(at(MONDAY, 6))
    rig.run(at(MONDAY, 5, 58, 30))
    rig.alarm(report)
    rig.run(at(MONDAY, 6))
    assert rig.level == 15
    rig.alarm(at(MONDAY, 6, 9))  # snooze
    rig.run(at(MONDAY, 6, 59))
    assert rig.level == 15
    rig.alarm(at(MONDAY, 10))  # a second alarm the same day
    rig.run(at(MONDAY, 7, 10))
    since = rig.t
    rig.run(at(MONDAY, 10))
    assert not rig.commands(since, "wake")


def test_another_apps_alarm_does_not_move_the_ramp(house_config):
    rig = asleep(house_config, MONDAY)
    rig.alarm(at(MONDAY, 6))
    rig.run(at(MONDAY, 4))
    rig.alarm(at(MONDAY, 4, 30), OTHER)
    since = rig.t
    rig.run(at(MONDAY, 5, 29))
    assert not rig.commands(since, "wake")
    rig.run(at(MONDAY, 6))
    assert_full_ramp(rig, at(MONDAY, 6), since)


def test_away_mid_ramp_still_ends_the_day(house_config):
    rig = asleep(house_config, MONDAY)
    rig.alarm(at(MONDAY, 6))
    rig.run(at(MONDAY, 5, 40))
    rig.step(PhoneEvent("p", False))
    rig.run(at(MONDAY, 5, 55))
    assert rig.brain.state.rooms[BED].wake_ended_day == MONDAY.isoformat()


@pytest.mark.parametrize("then", ["continue", "cancel"])
def test_a_restart_in_mid_ramp(house_config, tmp_path, then):
    path = tmp_path / "state.json"
    rig = asleep(house_config, MONDAY, state_path=path)
    rig.alarm(at(MONDAY, 6))
    rig.run(at(MONDAY, 5, 45))
    level = rig.level
    again = Rig(house_config, at(MONDAY, 5, 46), state_path=path, restarted=True, levels=rig.levels)
    assert again.brain.state.house.alarm_at == at(MONDAY, 6)
    if then == "continue":
        again.run(at(MONDAY, 6))
        values = [level] + [c.value for _, c in again.commands(at(MONDAY, 5, 46))]
        assert values == sorted(values) and again.level == 15
    else:
        cancelled = again.t
        again.alarm(None)
        again.run(at(MONDAY, 6, 30))
        assert again.level == 0 and again.brain.state.overrides[LIGHT].is_off
        assert all(c.transition == "wake" for _, c in again.commands(cancelled))


def test_a_cancel_as_the_first_thing_after_a_restart_still_ends_the_light(house_config, tmp_path):
    path = tmp_path / "state.json"
    rig = asleep(house_config, MONDAY, state_path=path)
    rig.alarm(at(MONDAY, 6))
    rig.run(at(MONDAY, 5, 45))

    def cancelled_before_the_first_step(brain):
        brain.state.house.alarm_at, brain.state.house.alarm_reported_at = None, at(MONDAY, 5, 46)

    again = Rig(house_config, at(MONDAY, 5, 46), state_path=path, restarted=True, levels=rig.levels,
                before_first_step=cancelled_before_the_first_step)
    again.run(at(MONDAY, 6))
    assert again.level == 0 and again.brain.state.overrides[LIGHT].is_off


def test_an_alarm_that_fired_while_the_brain_was_down(house_config, tmp_path):
    path = tmp_path / "state.json"
    rig = asleep(house_config, MONDAY, state_path=path)
    rig.alarm(at(MONDAY, 6))
    rig.run(at(MONDAY, 5, 20))
    again = Rig(house_config, at(MONDAY, 6, 20), state_path=path, restarted=True, levels=rig.levels)
    again.run(at(MONDAY, 6, 25))
    assert again.level == 15 and again.brain.state.house.alarm_fired_at == at(MONDAY, 6)


def test_a_hold_cleared_at_the_ramp_start_dies_with_the_visit(house_config):
    """The room empties, so the bedtime hold dies with the visit and is not brought back by a later cancel."""
    rig = asleep(house_config, MONDAY)
    rig.alarm(at(MONDAY, 6))
    rig.run(at(MONDAY, 5, 40))
    rig.leave()
    rig.run(at(MONDAY, 5, 50))
    rig.walk_in()
    rig.run(at(MONDAY, 5, 52))
    assert rig.level > 0
    rig.alarm(None)
    rig.run(at(MONDAY, 6, 5))
    assert LIGHT not in rig.brain.state.overrides


# ------------------------------------------------------------------ assumed room (and fallback) rule

def test_assumed_room_ramps_to_the_alarm_and_fades_after_the_hold():
    rig = Rig(assumed_house(), at(SATURDAY, 1))
    rig.alarm(at(SATURDAY, 6))
    rig.run(at(SATURDAY, 6))
    assert rig.level == 15
    rig.run(at(SATURDAY, 6, 59))
    assert rig.level == 15
    rig.run(at(SATURDAY, 7, 6))
    assert rig.level == 0


@pytest.mark.parametrize("new_alarm", [None, at(SATURDAY, 9)])
def test_assumed_room_withdrawn_wake_fades_and_a_later_ramp_runs(new_alarm):
    rig = Rig(assumed_house(), at(SATURDAY, 1))
    rig.alarm(at(SATURDAY, 6))
    rig.run(at(SATURDAY, 5, 45))
    cancelled, before = rig.t, rig.level
    rig.alarm(new_alarm)
    rig.run(at(SATURDAY, 5, 55))
    assert rig.level == 0
    assert_withdrawn_fade(rig, cancelled, before)
    rig.run(at(SATURDAY, 9))
    assert rig.level == (15 if new_alarm else 0)


@pytest.mark.parametrize("alarm_hour, cancel", [(6, False), (6, True), (11, True)])
def test_assumed_room_hand_during_the_wake_ends_with_the_wake(alarm_hour, cancel):
    """The last case cancels after the schedule's `hold_until`: the held light must still go out, not stay on."""
    rig = Rig(assumed_house(), at(SATURDAY, 1))
    rig.alarm(at(SATURDAY, alarm_hour))
    rig.run(at(SATURDAY, alarm_hour - 1, 45))
    rig.hand(30)
    assert rig.brain.state.overrides[LIGHT].kind == "wake_hand"
    if cancel:
        rig.alarm(None)
        rig.run(at(SATURDAY, alarm_hour, 0))
        end = at(SATURDAY, 7, 45) if alarm_hour == 6 else rig.t
    else:
        end = at(SATURDAY, 7)  # alarm + hold, not the schedule's 07:45
    if rig.t < end - timedelta(minutes=1):
        rig.run(end - timedelta(minutes=1))
        assert rig.level == 30
    rig.run(end + timedelta(minutes=6))
    assert rig.level == 0 and LIGHT not in rig.brain.state.overrides


# ------------------------------------------------------------------ status

def test_status_shows_the_current_or_next_wake(house_config):
    def room(rig):
        status = rig.brain.wake_alarm_status(rig.t)
        assert [r.room_id for r in status.rooms] == [BED]
        return status, status.rooms[0]

    friday = SATURDAY - timedelta(days=1)
    rig = Rig(house_config, at(friday, 12))
    status, bed = room(rig)
    assert (status.next_alarm, status.reported_at) == (None, None)
    assert (bed.source, bed.wake_at) == ("schedule", None)  # Monday's ramp is more than 48 h away
    rig.run(at(friday, 12, 1))
    rig.alarm(at(SATURDAY, 7))
    status, bed = room(rig)
    assert (bed.source, bed.wake_at, bed.ramp_start) == ("alarm", at(SATURDAY, 7), at(SATURDAY, 6, 30))
    assert status.next_alarm == at(SATURDAY, 7) and status.reported_at == rig.t
    assert status.next_alarm.utcoffset() == timedelta(hours=-5)
    rig.alarm(None)
    assert (room(rig)[1].source, room(rig)[1].wake_at) == ("none", None)
    rig.run(at(SATURDAY, 12))
    rig.step(PhoneAlarmEvent(None, None, at(friday, 0, 0)))  # older: dropped
    later = rig.brain.wake_alarm_status(at(SATURDAY + timedelta(days=1), 12)).rooms[0]  # report now stale
    assert (later.source, later.wake_at, later.ramp_start) == ("schedule", at(MONDAY, 6, 45), at(MONDAY, 6, 15))


def test_a_fired_alarm_shows_as_fired(house_config):
    rig = Rig(house_config, at(MONDAY, 1))
    rig.alarm(at(MONDAY, 6))
    rig.run(at(MONDAY, 6, 1))
    bed = rig.brain.wake_alarm_status(rig.t).rooms[0]
    assert (bed.source, bed.wake_at, bed.ramp_start) == ("fired", at(MONDAY, 6), at(MONDAY, 5, 30))


@pytest.mark.parametrize("follow", [True, False])
def test_a_keypad_off_at_bedtime_does_not_block_the_ramp(follow):
    """The cleared hand-off hold left a command the lamp no longer matched, so every wake step was refused. Fixed for
    rooms that follow the alarm, on the fallback schedule too; a room without `follow` is as before."""
    raw = raw_house()
    if not follow:
        del raw["rooms"][BED]["wake"]["follow"]
    rig = asleep(load_config_dict(raw), MONDAY)
    since = rig.t
    rig.run(at(MONDAY, 6, 45))
    assert bool(rig.commands(since, "wake")) is follow and rig.level == (15 if follow else 0)
