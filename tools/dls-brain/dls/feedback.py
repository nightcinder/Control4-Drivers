"""Ours-or-hand detection, scene windows, and reconcile after restart/reconnect (spec 9.2, 9.3)."""

from __future__ import annotations

from datetime import datetime, timedelta

from dls.config import HouseConfig, LightConfig, RoomConfig
from dls.curve import resolve_time_expr
from dls.override import clear_room_overrides, is_in_hours, record_override, snapshot_valid
from dls.state import (
    LightReport,
    PersistedState,
    PendingLifxReport,
    VolatileState,
)

LUTRON_TOL = 1
LIFX_TOL = 2
SCENE_WINDOW_SEC = 5.0


def reported_target(report: LightReport) -> int | None:
    if report.level is None:
        return None
    return report.target if report.is_lifx and report.target is not None else report.level


def matches_target(report: LightReport, target: int) -> bool:
    value = reported_target(report)
    tolerance = LIFX_TOL if report.is_lifx else LUTRON_TOL
    return value is not None and abs(value - target) <= tolerance


def cancel_pending(light_id: int, volatile: VolatileState) -> None:
    volatile.pending_confirms.pop(light_id, None)
    volatile.pending_colour_confirms.pop(light_id, None)
    volatile.pending_lifx_second.pop(light_id, None)


def handle_scene_event(
    room_key: str,
    scene_name: str,
    now: datetime,
    config: HouseConfig,
    state: PersistedState,
    volatile: VolatileState,
) -> list[tuple[int, int]]:
    """Process an `S <n> <room_key> <scene_name>` event (spec 9.2 & 10)."""
    group = config.scenes.get(room_key)
    if not group or scene_name not in group:
        return []
    scene = group[scene_name]
    cmds: list[tuple[int, int]] = []
    lights_by_id = config.lights_by_id

    for rid in scene.rooms:
        room = config.rooms.get(rid)
        if room is None or not room.enabled or room.owner != "brain":
            continue
        volatile.scene_windows[rid] = (scene_name, now)
        for lt in room.enabled_lights:
            cancel_pending(lt.id, volatile)
            ov = state.overrides.get(lt.id)
            if ov is not None and ov.kind == "hand" and now - ov.set_time <= timedelta(seconds=5):
                record_override(lt, ov.level, "scene", now, config, state)

    for lid, lvl in scene.levels.items():
        lt = lights_by_id.get(lid)
        if lt is None or not lt.enabled:
            continue
        room = config.rooms.get(lt.room_id)
        if room is None or not room.enabled or room.owner != "brain" or lt.room_id not in scene.rooms:
            continue
        record_override(lt, lvl, "scene", now, config, state)
        cmds.append((lid, lvl))

    return cmds


def close_expired_scene_windows(
    now: datetime,
    config: HouseConfig,
    state: PersistedState,
    volatile: VolatileState,
) -> None:
    """Hold every enabled light in scene rooms at its level 5 s after scene (spec 10)."""
    expired: list[str] = []
    for rid, (scene_name, started) in volatile.scene_windows.items():
        if (now - started).total_seconds() >= SCENE_WINDOW_SEC:
            expired.append(rid)
            room = config.rooms.get(rid)
            if room is None or not room.enabled or room.owner != "brain":
                continue
            for lt in room.enabled_lights:
                existing = state.overrides.get(lt.id)
                if existing is not None and existing.kind == "scene" and existing.set_time >= started:
                    continue
                rep = volatile.latest_reports.get(lt.id)
                lvl = reported_target(rep) if rep is not None else None
                if lvl is not None:
                    cancel_pending(lt.id, volatile)
                    record_override(lt, lvl, "scene", started, config, state)
    for rid in expired:
        volatile.scene_windows.pop(rid, None)


def handle_light_report(
    report: LightReport,
    now: datetime,
    config: HouseConfig,
    state: PersistedState,
    volatile: VolatileState,
) -> None:
    """Confirm our latest commands and resolve reports that may be from a hand."""
    lid = report.light_id
    light = config.lights_by_id.get(lid)
    if light is None or lid not in config.watched_light_ids:
        return
    previous = volatile.latest_reports.get(lid)
    if previous is not None and report.reported_at < previous.reported_at:
        return
    volatile.latest_reports[lid] = report
    level = reported_target(report)
    if level is None or lid in volatile.pending_reconcile:
        return

    level_pending = volatile.pending_confirms.get(lid)
    colour_pending = volatile.pending_colour_confirms.get(lid)
    if level_pending is not None and matches_target(report, level_pending.target):
        volatile.pending_confirms.pop(lid, None)
        volatile.not_responding.discard(lid)
    if (
        colour_pending is not None and report.kelvin is not None
        and abs(report.kelvin - colour_pending.target) <= 50
    ):
        volatile.pending_colour_confirms.pop(lid, None)
        volatile.not_responding.discard(lid)

    room = config.rooms[light.room_id]
    scene = volatile.scene_windows.get(room.id)
    if scene is not None and now - scene[1] <= timedelta(seconds=5):
        last = state.last_level_cmds.get(lid)
        if last is None or not matches_target(report, last.target):
            cancel_pending(lid, volatile)
            record_override(light, level, "scene", scene[1], config, state)
        return

    last = state.last_level_cmds.get(lid)
    if last is not None and matches_target(report, last.target):
        volatile.pending_lifx_second.pop(lid, None)
        return

    # Reports from a parked light do not turn it into a hand override. The
    # initial off snapshot of a usable light can still be followed by a hand.
    if lid in volatile.unadopted_lights:
        return
    if last is None and previous is not None and reported_target(previous) == level:
        if lid not in volatile.pending_lifx_second:
            return

    previous_level = reported_target(previous) if previous is not None else None
    if report.is_lifx:
        pending = volatile.pending_lifx_second.get(lid)
        prior = pending.previous_target if pending is not None else previous_level
        if pending is None or pending.target != level:
            volatile.pending_lifx_second[lid] = PendingLifxReport(level, now, prior)
            return
        previous_level = prior
    apply_hand_change(light, level, now, config, state, volatile, previous_level)


def adopt_lifx_timeouts(
    now: datetime, config: HouseConfig, state: PersistedState, volatile: VolatileState,
) -> None:
    for lid, pending in list(volatile.pending_lifx_second.items()):
        if now - pending.first_seen >= timedelta(seconds=2):
            apply_hand_change(
                config.lights_by_id[lid], pending.target, now, config, state, volatile, pending.previous_target,
            )


def apply_hand_change(
    light: LightConfig,
    level: int,
    now: datetime,
    config: HouseConfig,
    state: PersistedState,
    volatile: VolatileState,
    previous_level: int | None = None,
    *,
    reconciled: bool = False,
) -> None:
    lid = light.id
    cancel_pending(lid, volatile)
    volatile.pending_re_on.pop(lid, None)
    room = config.rooms[light.room_id]
    profile = config.profiles[room.profile]
    rs = state.rooms[room.id]
    old_override = state.overrides.get(lid)
    last = state.last_level_cmds.get(lid)
    if profile.hand == "level":
        if level > 0:
            rs.walk_in_level = level
            record_override(light, level, "hand", now, config, state)
        elif rs.occupancy in ("people", "uncertain"):
            state.overrides.pop(lid, None)
            volatile.pending_re_on[lid] = now + timedelta(seconds=2)
        elif rs.occupancy == "clearing":
            clear_room_overrides(room, state)
            rs.clearing_delay = timedelta(0)
        return

    if old_override is not None and old_override.kind == "hand_outside_hours":
        if level == 0:
            state.overrides.pop(lid, None)
        else:
            record_override(light, level, "hand_outside_hours", now, config, state)
        return

    if room.source == "sensor" and rs.occupancy == "vacant" and level == 0:
        state.overrides.pop(lid, None)
        return

    kind = "hand"
    if rs.occupancy == "wake":
        kind = "wake_hand"
    elif room.source == "assumed" and not is_in_hours(room, now, config):
        was_off = last is None or last.target == 0
        if previous_level is not None:
            was_off = previous_level == 0
        if level > 0 and old_override is None and was_off:
            kind = "hand_outside_hours"
        elif not reconciled and room.hours is not None:
            local = now.astimezone(config.location.tz)
            for day in (local.date(), local.date() - timedelta(days=1)):
                end = resolve_time_expr(
                    room.hours[1], day, config.wake_workday, config.wake_weekend,
                    location=config.location,
                )
                if end <= local < end + profile.end_fade:
                    # An ordinary hand ends at hours end, which has already
                    # arrived. Continue the plan from the reported level.
                    state.overrides.pop(lid, None)
                    state.last_level_cmds.pop(lid, None)
                    return
    record_override(light, level, kind, now, config, state)


def queue_snapshot(
    reports: list[LightReport], volatile: VolatileState, watched: set[int],
) -> None:
    """Cache the snapshot. Sensor-room decisions wait for their occupancy input."""
    for report in reports:
        lid = report.light_id
        if lid in watched:
            cancel_pending(lid, volatile)
            volatile.latest_reports[lid] = report
            volatile.pending_reconcile.add(lid)


def reconcile_light(
    light: LightConfig,
    now: datetime,
    config: HouseConfig,
    state: PersistedState,
    volatile: VolatileState,
    *,
    first_start: bool,
    occupancy_known: bool,
) -> bool:
    """Return whether a known, vacant sensor load needs a vacancy fade."""
    lid = light.id
    report = volatile.latest_reports[lid]
    level = reported_target(report)
    if level is None:
        return False
    if lid in state.overrides:
        volatile.pending_reconcile.discard(lid)
        return False
    room = config.rooms[light.room_id]
    rs = state.rooms[room.id]
    last = state.last_level_cmds.get(lid)
    if last is None:
        volatile.pending_reconcile.discard(lid)
        # Presence owns on/off in a level-only room. A vacant room with an
        # off load is already at its adoption boundary.
        if level > 0 or (
            first_start and room.source == "sensor" and rs.occupancy != "vacant"
            and config.profiles[room.profile].hand == "full"
        ):
            volatile.unadopted_lights.add(lid)
        return False
    grace = rs.snapshot
    if matches_target(report, last.target) or (
        level == 0 and grace is not None and snapshot_valid(grace, now)
        and last.sent_time <= grace.time
    ):
        volatile.pending_reconcile.discard(lid)
        return False
    if room.source == "sensor" and not occupancy_known and rs.occupancy == "vacant":
        return False
    volatile.pending_reconcile.discard(lid)
    if room.source == "sensor" and rs.occupancy == "vacant":
        return level > 0
    apply_hand_change(light, level, now, config, state, volatile, reconciled=True)
    return False
