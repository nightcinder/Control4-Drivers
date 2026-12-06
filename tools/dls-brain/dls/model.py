"""Target model: desired(light, now) (spec section 4)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from dls.config import HouseConfig, LightConfig, ProfileConfig, RoomConfig
from dls.curve import (
    evaluate_curve,
    resolve_time_expr,
    round_half_up,
)
from dls import vacation

AWAY_LAMP_DEFAULT_START = "sunset-30"  # DLS 1's default on time for a room without its own (spec 7.8)


@dataclass(frozen=True)
class DesiredTarget:
    level: int
    cct: int | None = None


def away_lamp_active(
    room: RoomConfig,
    now: datetime,
    config: HouseConfig,
    effectively_home: bool,
    vacation_pattern: bool = False,
) -> bool:
    """True while the room's away lamp is on (spec 7.8, DLS 1 port): the house is not effectively Home, from the
    room's `hours` start (`sunset-30` without hours) until `until`. Only the off time takes the Vacation Pattern
    offset. A window whose off time is earlier than its start runs across midnight."""
    if effectively_home or room.away_lamp is None:
        return False
    loc = config.location
    local_now = now.astimezone(loc.tz) if now.tzinfo else now.replace(tzinfo=loc.tz)
    start_expr = room.hours[0] if room.hours is not None else AWAY_LAMP_DEFAULT_START
    args = (config.wake_workday, config.wake_weekend)
    for day in (local_now.date(), local_now.date() - timedelta(days=1)):
        start = resolve_time_expr(start_expr, day, *args, location=loc)
        end = resolve_time_expr(room.away_lamp.until, day, *args, location=loc)
        if end <= start:
            end = resolve_time_expr(room.away_lamp.until, day + timedelta(days=1), *args, location=loc)
        # The offset belongs to the off time's day (OR26), not to the day of `now`.
        end = vacation.shift_off(end, vacation.offset_minutes(end, config, vacation_pattern), config)
        if start <= local_now < end:
            return True
    return False


def wake_desired_level(
    room: RoomConfig,
    now: datetime,
    wake_start: datetime,
    config: HouseConfig,
) -> int:
    """Compute stepped wake ramp level (1-point steps for Upstairs, spec 8.3)."""
    assert room.wake is not None
    loc = config.location
    local_now = now.astimezone(loc.tz) if now.tzinfo else now.replace(tzinfo=loc.tz)
    wake_dt = resolve_time_expr(
        "wake",
        wake_start.astimezone(loc.tz).date(),
        config.wake_workday,
        config.wake_weekend,
        location=loc,
    )
    if local_now >= wake_dt:
        return room.wake.level
    ramp_sec = room.wake.ramp.total_seconds()
    elapsed = max(0.0, (local_now - wake_start).total_seconds())
    steps = room.wake.level
    if ramp_sec <= 0 or steps <= 0:
        return room.wake.level
    step_interval = ramp_sec / steps
    # Step 1 ends one interval after wake_start. The sender starts its fade up to 60 s before that mark.
    step_idx = min(steps, int(elapsed // step_interval) + 1)
    return step_idx


def desired_cct(
    light: LightConfig,
    now: datetime,
    config: HouseConfig,
    *,
    kelvin_range: tuple[int, int] | None = None,
) -> int | None:
    """Compute desired colour temperature in kelvin for colour lamps (spec 4.1)."""
    room = config.rooms[light.room_id]
    profile: ProfileConfig = config.profiles[room.profile]
    if profile.cct is None:
        return None
    raw_k = evaluate_curve(
        profile.cct,
        now,
        config.wake_workday,
        config.wake_weekend,
        interp=profile.interp,
        is_cct=True,
        location=config.location,
    )
    k = round_half_up(raw_k)
    bounds = kelvin_range if kelvin_range is not None else light.cct_range
    if bounds is not None:
        lo, hi = bounds
        k = max(lo, min(hi, k))
    return k


def desired(
    light: LightConfig,
    now: datetime,
    config: HouseConfig,
    occupancy_state: str,
    daylight_factor: float = 1.0,
    is_light_on: bool = False,
    walk_in_level: int | None = None,
    robot_dark_latch: bool = False,
    wake_start: datetime | None = None,
    effectively_home: bool = True,
    vacation_pattern: bool = False,
) -> DesiredTarget:
    """Compute deterministic desired(light, now) target (spec section 4)."""
    room = config.rooms[light.room_id]
    profile = config.profiles[room.profile]
    cct = desired_cct(light, now, config)

    if not room.enabled:
        return DesiredTarget(level=0, cct=cct)

    if occupancy_state == "vacant":
        if (
            room.away_lamp is not None
            and room.away_lamp.light_id == light.id
            and away_lamp_active(room, now, config, effectively_home, vacation_pattern)
        ):
            lvl = min(room.away_lamp.level, light.max_level, profile.max_level)
            return DesiredTarget(level=lvl, cct=cct)
        return DesiredTarget(level=0, cct=cct)

    if occupancy_state == "wake":
        if room.wake is None or wake_start is None:
            return DesiredTarget(level=0, cct=cct)
        lvl = wake_desired_level(room, now, wake_start, config)
        lvl = min(lvl, light.max_level, profile.max_level)
        return DesiredTarget(level=lvl, cct=cct)

    if occupancy_state == "robot":
        if room.robot is None or not robot_dark_latch:
            return DesiredTarget(level=0, cct=cct)
        lvl = min(room.robot.level, light.max_level, profile.max_level)
        return DesiredTarget(level=lvl, cct=cct)

    # Occupancy is people or clearing
    if profile.fixed_while_occupied and walk_in_level is not None:
        raw_curve = float(walk_in_level)
    else:
        raw_curve = evaluate_curve(
            profile.curve,
            now,
            config.wake_workday,
            config.wake_weekend,
            interp=profile.interp,
            is_cct=False,
            location=config.location,
        )

    factor = daylight_factor if profile.daylight else 1.0
    lvl = round_half_up(raw_curve * factor)
    lvl = min(lvl, light.max_level, profile.max_level)

    # Daylight never switches an already-on light off under a person (spec 4.2 / S2)
    if is_light_on and raw_curve > 0:
        min_on = min(light.min_on, light.max_level, profile.max_level)
        lvl = max(min_on, lvl)

    lvl = max(0, min(100, lvl))
    return DesiredTarget(level=lvl, cct=cct)
