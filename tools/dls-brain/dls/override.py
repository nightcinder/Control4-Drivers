"""Overrides: scope, expiration, off_delay_held, night glide, and grace snapshot (spec section 6)."""

from __future__ import annotations

from datetime import datetime, time, timedelta

from dls.config import GRACE_AFTER_FADE, VACANCY_FADE, HouseConfig, LightConfig, ProfileConfig, RoomConfig
from dls.curve import resolve_curve_anchors, evaluate_curve, resolve_time_expr, round_half_up
from dls.state import (
    OverrideRecord,
    PersistedState,
    VacancySnapshot,
)
from dls import vacation
from dls.wake import wake_hold_end, wake_runs


def hours_end(
    room: RoomConfig, day, config: HouseConfig, state: PersistedState | None, now: datetime,
) -> datetime:
    """The end of the room's `hours` window on `day`, shifted by the Vacation Pattern offset of the off time's own
    day (spec 7.8, OR26): a fade that runs past midnight keeps the offset of the day it started on."""
    assert room.hours is not None
    end = resolve_time_expr(room.hours[1], day, config.wake_workday, config.wake_weekend, location=config.location)
    enabled = state is not None and state.house.vacation_pattern
    return vacation.shift_off(end, vacation.offset_minutes(end, config, enabled), config)


def in_night_glide_window(
    now: datetime,
    night_glide_from: time,
    config: HouseConfig,
) -> bool:
    """True between the evening glide start and the current morning's wake."""
    local_now = now.astimezone(config.location.tz)
    t = local_now.time()
    night_end = config.wake_workday if local_now.weekday() < 5 else config.wake_weekend
    if night_glide_from > night_end:
        return t >= night_glide_from or t < night_end
    return night_glide_from <= t < night_end


def night_glide_baseline_time(
    set_time: datetime,
    night_glide_from: time,
    config: HouseConfig,
) -> datetime:
    """Compute b = max(night_glide_from, set_time) handling after-midnight overrides."""
    loc = config.location
    st = set_time.astimezone(loc.tz) if set_time.tzinfo else set_time.replace(tzinfo=loc.tz)
    if in_night_glide_window(st, night_glide_from, config):
        return st
    start = datetime.combine(st.date(), night_glide_from, tzinfo=loc.tz)
    return start if st <= start else start + timedelta(days=1)


def night_glide_target(
    light: LightConfig,
    ov: OverrideRecord,
    now: datetime,
    config: HouseConfig,
) -> int:
    """Compute current target level for an overridden light (spec section 6).

    Returns ov.level if night glide has not started or does not apply.
    """
    if ov.is_off or ov.level <= 0 or ov.kind == "hand_outside_hours":
        return 0 if ov.is_off else ov.level

    room = config.rooms[light.room_id]
    profile: ProfileConfig = config.profiles[room.profile]
    if profile.night_glide_from is None:
        return ov.level

    loc = config.location
    local_now = now.astimezone(loc.tz) if now.tzinfo else now.replace(tzinfo=loc.tz)
    b = night_glide_baseline_time(ov.set_time, profile.night_glide_from, config)
    if local_now < b:
        return ov.level

    cb = evaluate_curve(
        profile.curve,
        b,
        config.wake_workday,
        config.wake_weekend,
        interp=profile.interp,
        location=loc,
    )
    if cb <= 0:
        return ov.level

    def curve_at(at: datetime) -> float:
        return evaluate_curve(
            profile.curve, at, config.wake_workday, config.wake_weekend,
            interp=profile.interp, location=loc,
        )

    minimum = min(curve_at(local_now), cb)
    floor = min(level for _, level in profile.curve)
    if ov.glide_baseline > floor / cb and minimum > floor:
        day = b.date() - timedelta(days=1)
        while day <= local_now.date():
            anchors = resolve_curve_anchors(
                profile.curve, day, config.wake_workday, config.wake_weekend, location=loc,
            )
            minimum = min(minimum, *(a.value if b <= a.time <= local_now else cb for a in anchors))
            if minimum <= floor:
                break
            day += timedelta(days=1)
    ov.glide_baseline = min(ov.glide_baseline, max(0.0, minimum / cb))
    min_on = min(light.min_on, light.max_level, profile.max_level)
    glided = round_half_up(ov.level * ov.glide_baseline)
    return max(min_on, min(ov.level, glided))


def has_held_on_override(
    room: RoomConfig,
    now: datetime,
    config: HouseConfig,
    state: PersistedState,
) -> bool:
    """True if a sensor room light is held ON before night_glide_from (spec 6)."""
    if room.source != "sensor":
        return False
    profile = config.profiles[room.profile]
    if profile.night_glide_from is not None and in_night_glide_window(
        now, profile.night_glide_from, config
    ):
        return False
    for lt in room.lights:
        ov = state.overrides.get(lt.id)
        if ov is not None and not ov.is_off and ov.level > 0:
            return True
    return False


def effective_off_delay(
    room: RoomConfig,
    now: datetime,
    config: HouseConfig,
    state: PersistedState,
) -> timedelta:
    """Return off_delay_held if held on before night_glide_from, else off_delay."""
    profile = config.profiles[room.profile]
    if profile.night_glide_from is not None and in_night_glide_window(
        now, profile.night_glide_from, config
    ):
        return profile.off_delay_night or profile.off_delay
    if profile.off_delay_held is not None and has_held_on_override(
        room, now, config, state
    ):
        return profile.off_delay_held
    return profile.off_delay


def is_in_hours(room: RoomConfig, now: datetime, config: HouseConfig, state: PersistedState | None = None) -> bool:
    """Check whether local time now is inside an assumed room's hours (end shifted by the Vacation Pattern)."""
    if room.hours is None:
        return False
    loc = config.location
    local_now = now.astimezone(loc.tz) if now.tzinfo else now.replace(tzinfo=loc.tz)
    d = local_now.date()
    start_dt = resolve_time_expr(
        room.hours[0], d, config.wake_workday, config.wake_weekend, location=loc
    )
    end_dt = hours_end(room, d, config, state, now)
    if end_dt <= start_dt:
        # Handle overnight hours if configured
        return local_now >= start_dt or local_now < end_dt
    return start_dt <= local_now < end_dt


def end_fade_window(
    room: RoomConfig, now: datetime, config: HouseConfig, state: PersistedState | None = None,
) -> tuple[datetime, datetime] | None:
    if room.hours is None:
        return None
    duration = config.profiles[room.profile].end_fade
    local = now.astimezone(config.location.tz)
    for day in (local.date(), local.date() - timedelta(days=1)):
        start = hours_end(room, day, config, state, now)
        if start <= local < start + duration:
            return start, start + duration
    return None


def record_override(
    light: LightConfig,
    level: int,
    kind: str,
    now: datetime,
    config: HouseConfig,
    state: PersistedState,
    *,
    end_time: datetime | None = None,
) -> OverrideRecord:
    """Record or update an override for a light."""
    room = config.rooms[light.room_id]
    ov = OverrideRecord(
        level=level,
        is_off=(level == 0),
        kind=kind,
        set_time=now,
        glide_baseline=1.0,
        end_time=end_time,
        in_wake=level == 0 and kind == "scene" and room.source == "sensor" and wake_runs(room, now, config, state),
    )
    state.overrides[light.id] = ov
    return ov


def expire_assumed_overrides(
    room: RoomConfig,
    now: datetime,
    config: HouseConfig,
    state: PersistedState,
) -> list[int]:
    """Expire overrides in an assumed room per section 6 table. Returns cleared light IDs."""
    if room.source != "assumed":
        return []
    profile = config.profiles[room.profile]
    local_now = now.astimezone(config.location.tz)
    end = hours_end(room, local_now.date(), config, state, now) if room.hours is not None else None
    if end is not None and local_now < end:
        end = hours_end(room, local_now.date() - timedelta(days=1), config, state, now)
    start = None
    if room.hours is not None:
        start = resolve_time_expr(
            room.hours[0], local_now.date(), config.wake_workday, config.wake_weekend, location=config.location,
        )
    cleared: list[int] = []
    for lt in room.lights:
        ov = state.overrides.get(lt.id)
        if ov is None or ov.kind in ("hand_outside_hours", "end_fade_raise"):
            continue
        if ov.kind == "end_fade_off":
            expired = ov.end_time is not None and now >= ov.end_time
        elif ov.kind == "wake_hand" and room.wake is not None:
            day = ov.set_time.astimezone(config.location.tz).date()
            expired = local_now >= wake_hold_end(room, day, config, state)
        else:
            expired = (
                (end is not None and ov.set_time <= end)
                # Set outside the hours: it ends when the next hours start, not at the end of that evening.
                or (start is not None and ov.set_time < start <= local_now)
                or (ov.kind == "hand" and not ov.is_off and now - ov.set_time >= profile.hold)
            )
        if expired:
            del state.overrides[lt.id]
            state.last_level_cmds.pop(lt.id, None)
            cleared.append(lt.id)
    return cleared


def clear_room_overrides(room: RoomConfig, state: PersistedState) -> None:
    """Clear all overrides in a room (e.g. sensor room became vacant)."""
    for lt in room.lights:
        if lt.id in state.overrides:
            state.overrides.pop(lt.id, None)
            state.last_level_cmds.pop(lt.id, None)


def take_vacancy_snapshot(
    room: RoomConfig,
    now: datetime,
    current_levels: dict[int, int],
    config: HouseConfig,
    state: PersistedState,
) -> VacancySnapshot:
    """Capture snapshot on room becoming vacant (section 6, life: vacancy fade + 120 s)."""
    profile = config.profiles[room.profile]
    curve_val = round_half_up(
        evaluate_curve(
            profile.curve,
            now,
            config.wake_workday,
            config.wake_weekend,
            interp=profile.interp,
            location=config.location,
        )
    )
    ov_copy: dict[int, OverrideRecord] = {}
    levels_copy: dict[int, int] = {}
    for lt in room.lights:
        levels_copy[lt.id] = current_levels.get(lt.id, 0)
        if lt.id in state.overrides:
            ov = state.overrides[lt.id]
            if ov.left_at is not None:  # still not read since a walk-in: the level it was left at stands
                levels_copy[lt.id] = ov.left_at
            ov_copy[lt.id] = OverrideRecord(
                level=ov.level,
                is_off=ov.is_off,
                kind=ov.kind,
                set_time=ov.set_time,
                glide_baseline=ov.glide_baseline,
                in_wake=ov.in_wake,
            )
    snap = VacancySnapshot(
        time=now,
        levels=levels_copy,
        overrides=ov_copy,
        curve_level=curve_val,
    )
    state.rooms[room.id].snapshot = snap
    return snap


def snapshot_valid(
    snap: VacancySnapshot | None,
    now: datetime,
) -> bool:
    """Grace window is the vacancy fade plus 120 s after it (spec 5 & 6; 180 s since the 60 s fade, 2026-12-20)."""
    if snap is None:
        return False
    return timedelta(0) <= (now - snap.time) <= VACANCY_FADE + GRACE_AFTER_FADE
