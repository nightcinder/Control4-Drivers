"""Target model: desired(light, now) (spec section 4)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib

from dls.config import HouseConfig, LightConfig, ProfileConfig, RoomConfig
from dls.curve import (
    evaluate_curve,
    resolve_time_expr,
    round_half_up,
)


@dataclass(frozen=True)
class DesiredTarget:
    level: int
    cct: int | None = None


def away_lamp_shift_minutes(room_id: str, d_iso: str) -> int:
    """Repeatable daily shift in [-15, +15] minutes (spec 8.2)."""
    digest = hashlib.sha256(f"{d_iso}:{room_id}".encode("utf-8")).digest()
    val = int.from_bytes(digest[:2], "big") % 31
    return val - 15


def away_lamp_active(
    room: RoomConfig,
    now: datetime,
    config: HouseConfig,
    effectively_home: bool,
) -> bool:
    """True when away_lamp applies for this room at now (spec 8.2)."""
    if effectively_home or room.away_lamp is None:
        return False
    loc = config.location
    local_now = now.astimezone(loc.tz) if now.tzinfo else now.replace(tzinfo=loc.tz)
    d = local_now.date()
    shift = timedelta(minutes=away_lamp_shift_minutes(room.id, d.isoformat()))
    start = resolve_time_expr(
        "sunset", d, config.wake_workday, config.wake_weekend, location=loc
    ) + shift
    end = resolve_time_expr(
        room.away_lamp.until, d, config.wake_workday, config.wake_weekend, location=loc
    ) + shift
    return start <= local_now < end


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
) -> DesiredTarget:
    """Compute deterministic desired(light, now) target (spec section 4)."""
    room = config.rooms[light.room_id]
    profile = config.profiles[room.profile]
    cct = desired_cct(light, now, config)

    if not room.enabled or not light.enabled:
        return DesiredTarget(level=0, cct=cct)

    if occupancy_state == "vacant":
        if (
            room.away_lamp is not None
            and room.away_lamp.light_id == light.id
            and away_lamp_active(room, now, config, effectively_home)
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

    # Occupancy is people, clearing, or uncertain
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
