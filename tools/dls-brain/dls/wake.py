"""The wake time of a room on a local day, and the phone alarm that can set it (spec 8.3).

A `wake:` block follows its fixed schedule (`days`, the house `wake` time, `hold_until`), or with
`follow: phone_alarm` the phone's next alarm; a followed room has no `days` key and its `hold_until`
is used only for days with no wake. `wake_time` is the only place that decides which. Every instant here is
UTC, so sums are right across a DST change; local time is used only to find the date and to test the alarm window.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from dls.config import HouseConfig, RoomConfig
from dls.curve import resolve_time_expr
from dls.state import HousePersistedState, OverrideRecord, PersistedState

WAKE_FADE = timedelta(minutes=5)  # the wake early-end fade and the fade-out after the hold (spec 7.3)
FIRED_LEAD = timedelta(minutes=2)  # from this long before its time an alarm counts as fired
STATUS_HORIZON = timedelta(hours=48)


@dataclass(frozen=True)
class WakeTime:
    """One wake of one room. All instants are UTC."""

    source: str  # "fired" | "alarm" | "schedule"
    ramp_start: datetime
    wake_at: datetime
    hold_end: datetime


@dataclass(frozen=True)
class RoomWakeStatus:
    room_id: str
    source: str  # "alarm" | "fired" | "none"
    wake_at: datetime | None
    ramp_start: datetime | None


@dataclass(frozen=True)
class WakeAlarmStatus:
    """What `/status.json` and `/metrics` show. Immutable: the HTTP thread reads it. Instants are house local."""

    next_alarm: datetime | None
    reported_at: datetime | None
    rooms: tuple[RoomWakeStatus, ...]


def _utc(value: datetime, config: HouseConfig) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=config.location.tz)
    return value.astimezone(UTC)


def _local_day(value: datetime, config: HouseConfig) -> date:
    return _utc(value, config).astimezone(config.location.tz).date()


def _in_window(alarm: datetime, config: HouseConfig) -> bool:
    assert config.phone_alarm is not None
    clock = _utc(alarm, config).astimezone(config.location.tz).time()
    return config.phone_alarm.window_start <= clock <= config.phone_alarm.window_end


def follows_alarm(room: RoomConfig) -> bool:
    return room.wake is not None and room.wake.follow == "phone_alarm"


def _schedule_hold_end(room: RoomConfig, day: date, config: HouseConfig) -> datetime:
    assert room.wake is not None
    return _utc(datetime.combine(day, room.wake.hold_until, tzinfo=config.location.tz), config)


def _schedule_wake(room: RoomConfig, day: date, config: HouseConfig) -> WakeTime | None:
    assert room.wake is not None
    if day.weekday() not in room.wake.days:
        return None
    at = _utc(
        resolve_time_expr("wake", day, config.wake_workday, config.wake_weekend, location=config.location), config,
    )
    return WakeTime("schedule", at - room.wake.ramp, at, _schedule_hold_end(room, day, config))


def wake_time(room: RoomConfig, day: date, config: HouseConfig, state: PersistedState) -> WakeTime | None:
    """The room's wake on the local `day` by the reports so far; None when it has none. Only a new report changes it.

    A room that follows the phone alarm takes the alarm that already fired that day, else the stored alarm if it is on
    that day and inside the window, else no wake. There is no schedule to fall back to, and a stored alarm counts
    however old its report is. A room that does not follow takes the fixed schedule.
    """
    if room.wake is None:
        return None
    if not follows_alarm(room) or config.phone_alarm is None:
        return _schedule_wake(room, day, config)
    house = state.house
    fired, stored = house.alarm_fired_at, house.alarm_at
    if fired is not None and _local_day(fired, config) == day:
        source, alarm = "fired", fired
    elif stored is not None and _local_day(stored, config) == day and _in_window(stored, config):
        source, alarm = "alarm", stored
    else:
        return None
    at = _utc(alarm, config)
    return WakeTime(source, at - room.wake.ramp, at, at + config.phone_alarm.hold)


def wake_runs(room: RoomConfig, now: datetime, config: HouseConfig, state: PersistedState) -> bool:
    """Today's wake runs at `now`: inside its window and the day not ended. Away does not matter here: the phones can be
    wrong, and a switch-off by somebody in the room then has to stay too."""
    day = _local_day(now, config)
    wake = wake_time(room, day, config, state)
    rs = state.rooms.get(room.id)
    return (
        wake is not None and wake.ramp_start <= _utc(now, config) < wake.hold_end
        and (rs is None or rs.wake_ended_day != day.isoformat())
    )


def made_in_wake(ov: OverrideRecord, day: date, config: HouseConfig) -> bool:
    """A switch-off saved as made during a wake of the local `day` (spec 4.3): kind `wake_hand` for a hand, `in_wake`
    for a keypad scene, set when it happens. It is never worked out from the ramp start, which an alarm report can set
    or move afterwards."""
    return ov.is_off and (ov.kind == "wake_hand" or ov.in_wake) and _local_day(ov.set_time, config) == day


def wake_hold_end(room: RoomConfig, day: date, config: HouseConfig, state: PersistedState) -> datetime:
    """When the wake of `day` lets go: a hand set during it ends here. A day whose alarm was withdrawn keeps the
    schedule's `hold_until`, but never ends before the early-end fade of the withdrawn wake has run."""
    assert room.wake is not None
    wake = wake_time(room, day, config, state)
    end = wake.hold_end if wake is not None else _schedule_hold_end(room, day, config)
    rs = state.rooms.get(room.id)
    if follows_alarm(room) and rs is not None and rs.wake_early_end_start is not None:
        end = max(end, _utc(rs.wake_early_end_start, config) + WAKE_FADE)
    return end


def wake_withdrawn(
    room: RoomConfig, now: datetime, config: HouseConfig, state: PersistedState,
) -> bool:
    """True when the alarm no longer calls for a wake at `now`: today's was removed, or moved so that its ramp has not
    started yet. A room on the fixed schedule is never withdrawn."""
    if not follows_alarm(room):
        return False
    wake = wake_time(room, _local_day(now, config), config, state)
    return wake is None or _utc(now, config) < wake.ramp_start


def _latch(house: HousePersistedState, now: datetime, config: HouseConfig) -> None:
    """The stored alarm has fired when it is inside the window and `now` is at most 2 minutes before it, or later.
    The first fired alarm of a day wins: a snooze or a second alarm that day changes nothing."""
    alarm = house.alarm_at
    if alarm is None or not _in_window(alarm, config):
        return
    if _utc(now, config) < _utc(alarm, config) - FIRED_LEAD:
        return
    if house.alarm_fired_at is not None and _local_day(house.alarm_fired_at, config) >= _local_day(alarm, config):
        return
    house.alarm_fired_at = alarm


def latch_fired_alarm(house: HousePersistedState, now: datetime, config: HouseConfig) -> None:
    """Keep an alarm that fired with no later report (the phone is offline), so that a later report does not move
    or end the wake during the hold."""
    if config.phone_alarm is not None:
        _latch(house, now, config)


def apply_alarm_report(
    house: HousePersistedState, alarm_at: datetime | None, package: str | None, reported_at: datetime,
    now: datetime, config: HouseConfig,
) -> None:
    """Take in one phone report. An older report than the last one is dropped."""
    if config.phone_alarm is None:
        return
    if house.alarm_reported_at is not None and _utc(reported_at, config) < _utc(house.alarm_reported_at, config):
        return
    _latch(house, now, config)  # before the stored alarm is replaced
    if alarm_at is not None and package not in config.phone_alarm.packages:
        # The phone reports its earliest alarm. Another app's alarm hides a stored one that comes after it; a stored one
        # that should come before it, or is past, is gone.
        if house.alarm_at is not None and (
            _utc(house.alarm_at, config) <= _utc(now, config) or _utc(alarm_at, config) > _utc(house.alarm_at, config)
        ):
            house.alarm_at = None
    else:
        house.alarm_at = alarm_at
    house.alarm_reported_at = reported_at
    house.alarm_ever_reported = True


def wake_alarm_status(now: datetime, config: HouseConfig, state: PersistedState) -> WakeAlarmStatus:
    """The stored report and, per room that follows the alarm, the current wake or the next one within 48 h."""
    at = _utc(now, config)
    today = _local_day(now, config)

    def local(value: datetime | None) -> datetime | None:
        return _utc(value, config).astimezone(config.location.tz) if value is not None else None

    rooms: list[RoomWakeStatus] = []
    for rid, room in config.rooms.items():
        if not room.enabled or not follows_alarm(room) or config.phone_alarm is None:
            continue
        rs = state.rooms.get(rid)
        found = None
        for offset in range(3):
            day = today + timedelta(days=offset)
            if offset == 0 and rs is not None and rs.wake_ended_day == day.isoformat():
                continue
            wake = wake_time(room, day, config, state)
            if wake is not None and wake.hold_end > at and wake.ramp_start <= at + STATUS_HORIZON:
                found = wake
                break
        if found is not None:
            rooms.append(RoomWakeStatus(rid, found.source, local(found.wake_at), local(found.ramp_start)))
        else:
            rooms.append(RoomWakeStatus(rid, "none", None, None))
    return WakeAlarmStatus(local(state.house.alarm_at), local(state.house.alarm_reported_at), tuple(rooms))
