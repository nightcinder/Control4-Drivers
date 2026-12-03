"""Ours-or-hand detection, scene windows, and reconcile after restart/reconnect (spec 9.2, 9.3)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from dls.config import HouseConfig, LightConfig, RoomConfig
from dls.override import is_in_hours, record_override
from dls.state import (
    LightReport,
    PersistedState,
    PendingLifxReport,
    VolatileState,
)

LUTRON_TOL = 1
LIFX_TOL = 2
SCENE_WINDOW_SEC = 5.0


@dataclass
class FeedbackResult:
    """Commands or state actions requested by feedback processing."""

    scene_commands: list[tuple[int, int, int, str]]  # (light_id, level, fade_ms, transition)
    reconcile_vacancy_lights: list[int]  # vacant sensor room lights found lit on reconcile


def _matches_target(report: LightReport, target: int) -> bool:
    if report.is_lifx:
        if report.target is None:
            return False
        return abs(report.target - target) <= LIFX_TOL
    return abs(report.level - target) <= LUTRON_TOL


def handle_scene_event(
    room_key: str,
    scene_name: str,
    now: datetime,
    config: HouseConfig,
    state: PersistedState,
    volatile: VolatileState,
) -> list[tuple[int, int, int, str]]:
    """Process an `S <n> <room_key> <scene_name>` event (spec 9.2 & 10)."""
    group = config.scenes.get(room_key)
    if not group or scene_name not in group:
        return []
    scene = group[scene_name]
    cmds: list[tuple[int, int, int, str]] = []
    lights_by_id = config.lights_by_id

    for rid in scene.rooms:
        room = config.rooms.get(rid)
        if room is None or not room.enabled:
            continue
        volatile.scene_windows[rid] = (scene_name, now)

    for lid, lvl in scene.levels.items():
        lt = lights_by_id.get(lid)
        if lt is None or not lt.enabled:
            continue
        room = config.rooms.get(lt.room_id)
        if room is None or not room.enabled or lt.room_id not in scene.rooms:
            continue
        volatile.pending_lifx_second.pop(lid, None)
        record_override(lt, lvl, "scene", now, config, state)
        cmds.append((lid, lvl, 2000, "scene"))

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
            if room is None or not room.enabled:
                continue
            for lt in room.enabled_lights:
                existing = state.overrides.get(lt.id)
                if existing is not None and existing.kind == "scene" and existing.set_time >= started:
                    continue
                rep = volatile.latest_reports.get(lt.id)
                lvl = (
                    rep.target if (rep and rep.is_lifx and rep.target is not None) else rep.level
                ) if rep is not None else 0
                record_override(lt, lvl, "scene", now, config, state)
    for rid in expired:
        volatile.scene_windows.pop(rid, None)


def handle_light_report(
    report: LightReport,
    now: datetime,
    config: HouseConfig,
    state: PersistedState,
    volatile: VolatileState,
) -> None:
    """Process an incoming `L` line (ours-or-hand detection, confirm, scene adoption)."""
    lid = report.light_id
    volatile.latest_reports[lid] = report
    volatile.not_responding.discard(lid)

    # Check confirm tracking (spec 7)
    pending = volatile.pending_confirms.get(lid)
    if pending is not None:
        if pending.is_cct:
            if report.kelvin is not None and abs(report.kelvin - (pending.kelvin or 0)) <= 100:
                volatile.pending_confirms.pop(lid, None)
        elif _matches_target(report, pending.target):
            volatile.pending_confirms.pop(lid, None)

    lt = config.lights_by_id.get(lid)
    if lt is None or not lt.enabled:
        return
    room = config.rooms.get(lt.room_id)
    if room is None or not room.enabled:
        return

    # Reports within 5 s of an S line for the same room belong to the scene (spec 9.2)
    sw = volatile.scene_windows.get(room.id)
    if sw is not None:
        _scene_name, started = sw
        if (now - started).total_seconds() <= SCENE_WINDOW_SEC:
            lvl = (
                report.target
                if (report.is_lifx and report.target is not None)
                else report.level
            )
            record_override(lt, lvl, "scene", now, config, state)
            volatile.pending_lifx_second.pop(lid, None)
            return

    last_cmd = state.last_level_cmds.get(lid)
    ov = state.overrides.get(lid)

    # Check if this report is ours (matches last command or active override)
    if last_cmd is not None and _matches_target(report, last_cmd.target):
        volatile.pending_lifx_second.pop(lid, None)
        return
    if ov is not None and _matches_target(report, ov.level):
        volatile.pending_lifx_second.pop(lid, None)
        return

    # LIFX requires a second report showing a differing target (spec 9.2)
    # SPEC-QUESTION 4: a static LIFX change with 1 report waits here until a 2nd report or SNAP arrives
    if report.is_lifx:
        rep_target = report.target if report.target is not None else report.level
        pend_lifx = volatile.pending_lifx_second.get(lid)
        if pend_lifx is None:
            volatile.pending_lifx_second[lid] = PendingLifxReport(
                target=rep_target, first_seen=now
            )
            return
        # Second report arrived with differing target -> confirmed hand
        volatile.pending_lifx_second.pop(lid, None)
        new_level = rep_target
    else:
        new_level = report.level

    _apply_hand_change(lt, room, new_level, now, config, state, volatile)


def _apply_hand_change(
    lt: LightConfig,
    room: RoomConfig,
    new_level: int,
    now: datetime,
    config: HouseConfig,
    state: PersistedState,
    volatile: VolatileState,
) -> None:
    profile = config.profiles[room.profile]
    rs = state.rooms[room.id]
    ov = state.overrides.get(lt.id)

    if profile.hand == "level":
        # Utility room: presence owns on and off; hand changes level for the visit (spec 6)
        if new_level > 0:
            rs.walk_in_level = new_level
            record_override(lt, new_level, "hand", now, config, state)
        else:
            # Hand switched off
            if rs.occupancy == "people":
                restore_lvl = rs.walk_in_level if rs.walk_in_level is not None else 80
                volatile.pending_re_on[room.id] = (
                    now + timedelta(seconds=2),
                    restore_lvl,
                )
            elif rs.occupancy == "clearing":
                # Hand-off once sensor is clear ends the visit at once (spec 6)
                rs.occupancy = "vacant"
                rs.since = now
                rs.walk_in_level = None
                state.overrides.pop(lt.id, None)
        return

    # hand: full
    if ov is not None and ov.kind == "hand_outside_hours" and new_level == 0:
        # Turned off by hand outside hours: override ends (spec 6)
        state.overrides.pop(lt.id, None)
        return

    # If a sensor room is vacant and report is 0, nothing to override
    if room.source == "sensor" and rs.occupancy == "vacant" and new_level == 0:
        state.overrides.pop(lt.id, None)
        return

    record_override(lt, new_level, "hand", now, config, state)


def reconcile_snapshot(
    reports: list[LightReport],
    now: datetime,
    config: HouseConfig,
    state: PersistedState,
    volatile: VolatileState,
) -> list[int]:
    """Reconcile SNAP reports against saved state (spec section 9.3).

    Returns list of light IDs in vacant sensor rooms that must be faded off as vacancy.
    """
    vacancy_lights: list[int] = []
    lights_by_id = config.lights_by_id

    for rep in reports:
        volatile.latest_reports[rep.light_id] = rep
        volatile.pending_lifx_second.pop(rep.light_id, None)
        lt = lights_by_id.get(rep.light_id)
        if lt is None or not lt.enabled:
            continue
        room = config.rooms.get(lt.room_id)
        if room is None or not room.enabled:
            continue
        rs = state.rooms[room.id]

        # Row 1: has a saved override -> nothing
        if lt.id in state.overrides:
            continue

        last_cmd = state.last_level_cmds.get(lt.id)
        reported_val = rep.target if (rep.is_lifx and rep.target is not None) else rep.level

        # Row 5: no saved command for this light -> leave alone until room empties / hours end
        if last_cmd is None:
            if reported_val > 0:
                if room.source == "assumed" and not is_in_hours(room, now, config):
                    record_override(lt, reported_val, "hand_outside_hours", now, config, state)
                else:
                    record_override(lt, reported_val, "hand", now, config, state)
            continue

        # Row 2: reports the saved last command's target -> carry on
        if _matches_target(rep, last_cmd.target):
            continue

        # Differs from saved last command:
        if rs.occupancy in ("people", "clearing", "uncertain", "wake"):
            # Row 3: hand moved it while brain was away -> new override, send nothing
            if config.profiles[room.profile].hand == "level" and reported_val > 0:
                rs.walk_in_level = reported_val
            record_override(lt, reported_val, "hand", now, config, state)
        else:
            # Row 4: room vacant (or robot)
            if room.source == "sensor":
                if reported_val > 0:
                    vacancy_lights.append(lt.id)
            else:
                # Assumed room: hand turned it on; record override and leave it
                if reported_val > 0:
                    kind = "hand" if is_in_hours(room, now, config) else "hand_outside_hours"
                    record_override(lt, reported_val, kind, now, config, state)

    volatile.reconciled = True
    return vacancy_lights
