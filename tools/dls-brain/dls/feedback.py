"""Ours-or-hand detection, scene windows, and reconcile after restart/reconnect (spec 9.2, 9.3)."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

from dls.config import HouseConfig, LightConfig, RoomConfig
from dls.curve import resolve_time_expr
from dls.model import away_lamp_active
from dls.override import (
    clear_room_overrides, end_fade_window, expire_assumed_overrides, is_in_hours, record_override, snapshot_valid,
)
from dls.state import (
    ColourHold,
    LastLevelCommand,
    LightReport,
    OverrideRecord,
    PersistedState,
    PendingLifxReport,
    VacancySnapshot,
    VolatileState,
)
from dls.wake import wake_runs

LUTRON_TOL = 1
LIFX_TOL = 2
SCENE_WINDOW_SEC = 5.0
# How far a lamp may run ahead of the straight line of our own fade before a hand moved it.
FADE_LEAD = timedelta(seconds=10)


def reported_target(report: LightReport) -> int | None:
    if report.level is None:
        return None
    return report.target if report.is_lifx and report.target is not None else report.level


def matches_target(report: LightReport, target: int) -> bool:
    value = reported_target(report)
    tolerance = LIFX_TOL if report.is_lifx else LUTRON_TOL
    return value is not None and abs(value - target) <= tolerance


def matches_kelvin(report: LightReport, kelvin: int) -> bool:
    return report.kelvin is not None and abs(report.kelvin - kelvin) <= 50


def command_explains(
    report: LightReport, last: LastLevelCommand, previous: LightReport | None = None, *,
    finished: bool = False, after_end: timedelta = timedelta(0),
) -> bool:
    """Whether our last level command explains this reading (spec 9.3). The one echo rule: the light is at the
    command's target, or, while the fade runs, at a level on the way that it can have reached, not back from a level
    on the way read before it (`previous` when it lies between the start level and the target, else the start level)
    and not past where the fade is `FADE_LEAD` after the read. A reading may lag the fade. `finished`: the light has
    already reported the target, so only that is left. LIFX reports its target, so no level on the way is ever a LIFX
    one."""
    if matches_target(report, last.target):
        return True
    if finished or report.is_lifx or report.level is None:
        return False
    if not last.sent_time <= report.reported_at < last.fade_end + after_end:
        return False
    behind = last.start_level
    low, high = sorted((last.start_level, last.target))
    if (
        previous is not None and previous.level is not None and previous.reported_at >= last.sent_time
        and not matches_target(previous, last.target) and low <= previous.level <= high
    ):
        behind = previous.level
    span = (last.fade_end - last.sent_time).total_seconds()
    ahead_of = (report.reported_at + FADE_LEAD - last.sent_time).total_seconds()
    frac = min(1.0, ahead_of / span) if span > 0 else 1.0
    ahead = last.start_level + frac * (last.target - last.start_level)
    # In the fade's own direction: a `previous` already past `ahead` leaves nothing between the two.
    way = 1 if last.target >= last.start_level else -1
    return (report.level - behind) * way >= -LUTRON_TOL and (report.level - ahead) * way <= LUTRON_TOL


def within_periodic_fade(report: LightReport, state: PersistedState, previous: LightReport | None = None) -> bool:
    """A reading part-way through our own fade: ours, but not yet at the target."""
    last = state.last_level_cmds.get(report.light_id)
    return (
        last is not None and not matches_target(report, last.target) and command_explains(report, last, previous)
    )


def active_scene(light: LightConfig, now: datetime, volatile: VolatileState) -> tuple[str, datetime] | None:
    scene = volatile.scene_windows.get(light.room_id)
    if scene is not None and now - scene[1] <= timedelta(seconds=SCENE_WINDOW_SEC):
        return scene
    return None


def cancel_pending(light_id: int, volatile: VolatileState) -> None:
    volatile.pending_confirms.pop(light_id, None)
    volatile.pending_colour_confirms.pop(light_id, None)
    volatile.pending_lifx_second.pop(light_id, None)
    volatile.off_retries.pop(light_id, None)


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
        if room is None or not room.enabled:
            continue
        volatile.scene_windows[rid] = (scene_name, now)
        for lt in room.lights:
            cancel_pending(lt.id, volatile)
            ov = state.overrides.get(lt.id)
            # Also the `wake_hand` a sensor room records for a switch-off during its wake.
            off_in_wake = ov is not None and ov.kind == "wake_hand" and ov.is_off and room.source == "sensor"
            if ov is not None and (ov.kind == "hand" or off_in_wake) and now - ov.set_time <= timedelta(seconds=5):
                record_override(lt, ov.level, "scene", now, config, state)

    for lid, lvl in scene.levels.items():
        lt = lights_by_id.get(lid)
        if lt is None:
            continue
        room = config.rooms.get(lt.room_id)
        if room is None or not room.enabled or lt.room_id not in scene.rooms:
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
            if room is None or not room.enabled:
                continue
            for lt in room.lights:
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


def note_light_on(
    report: LightReport, now: datetime, config: HouseConfig, state: PersistedState,
) -> None:
    """Save whether today's wake was running when DLS last heard a light on (spec 4.3).

    Only an on report (`level > 0`, or LIFX target > 0) updates the mark: an off or unreadable report leaves the
    earlier evidence so a switch-off read after a gap (also at a later periodic SNAP) is judged by it."""
    if config.shadow or report.light_id not in config.watched_light_ids:
        return
    level = reported_target(report)
    if level is None or level <= 0:
        return
    room = config.rooms[config.lights_by_id[report.light_id].room_id]
    if room.source != "sensor" or room.wake is None:
        return
    if wake_runs(room, now, config, state):
        state.last_on_wake_day[report.light_id] = now.astimezone(config.location.tz).date().isoformat()
    else:
        state.last_on_wake_day.pop(report.light_id, None)


def _last_on_in_wake(lid: int, now: datetime, config: HouseConfig, state: PersistedState) -> bool:
    return state.last_on_wake_day.get(lid) == now.astimezone(config.location.tz).date().isoformat()


def _is_repeated_off(
    room: RoomConfig,
    light_id: int,
    level: int,
    ov: OverrideRecord | None,
    pending: PendingLifxReport | None,
    config: HouseConfig,
    volatile: VolatileState,
) -> bool:
    """True when a 0 repeats a read DLS already judged off, in a `hand: full` sensor room."""
    return (
        level == 0 and ov is None and pending is None
        and room.source == "sensor" and config.profiles[room.profile].hand == "full"
        and light_id in volatile.judged_off
    )


def _note_judged_level(lid: int, level: int, volatile: VolatileState) -> None:
    if level == 0:
        volatile.judged_off.add(lid)
    else:
        volatile.judged_off.discard(lid)


def handle_light_report(
    report: LightReport,
    now: datetime,
    config: HouseConfig,
    state: PersistedState,
    volatile: VolatileState,
    *,
    periodic: bool = False,
    before_snapshot: bool = False,
) -> None:
    """Confirm our latest commands and resolve reports that may be from a hand."""
    lid = report.light_id
    light = config.lights_by_id.get(lid)
    if light is None or lid not in config.watched_light_ids:
        return
    previous = volatile.latest_reports.get(lid)
    if previous is not None and report.reported_at < previous.reported_at:
        return
    note_light_on(report, now, config, state)
    level = reported_target(report)
    if level is not None and level > 0:
        volatile.judged_off.discard(lid)
    last = state.last_level_cmds.get(lid)
    if periodic and not config.shadow and within_periodic_fade(report, state, previous):
        return
    volatile.latest_reports[lid] = report
    if level is None:
        return
    if light.room_id in volatile.rooms_awaiting_lights and lid not in volatile.lit_in_wait | volatile.dimmed_in_wait:
        # The room has not started: the reconcile judges this read once it does.
        confirm_report(report, volatile)
        volatile.pending_reconcile.add(lid)
        note_seen_off(light, report, now, config, state)
        return
    # A held light whose room has not started waits for the reconcile, as a readable first read does.
    waits = (
        lid in volatile.pending_reconcile and light.room_id in volatile.rooms_awaiting_sensor_reread
        and is_held(light, config, state)
    )
    if previous is not None and previous.level is None and not waits:
        # An offline light is back (spec 7.5): its report is not a hand. The brain puts it back in line, unless the
        # read after a gap settled its holds: then it lands as a readable first read would.
        confirm_report(report, volatile)
        cancel_pending(lid, volatile)
        if resolve_holds_after_gap(report, now, config, state, volatile):
            volatile.returned_lights.discard(lid)
        else:
            volatile.returned_lights.add(lid)
        volatile.pending_reconcile.discard(lid)
        if level == 0 and not config.shadow:
            volatile.judged_off.add(lid)
        return
    colour_pending = volatile.pending_colour_confirms.get(lid)
    confirm_report(report, volatile)
    if lid in volatile.pending_reconcile:
        note_seen_off(light, report, now, config, state)
        return
    # A report ahead of the reconcile SNAP must not change what that SNAP is judged against.
    (note_seen_off if before_snapshot else mark_left_off)(light, report, now, config, state)

    scene = active_scene(light, now, volatile)
    if scene is not None:
        # A periodic SNAP repeating the previous report is no keypad move: a lost scene command keeps its hold.
        if periodic and previous is not None and reported_target(previous) == level:
            return
        last = state.last_level_cmds.get(lid)
        if last is None or not matches_target(report, last.target):
            cancel_pending(lid, volatile)
            record_override(light, level, "scene", scene[1], config, state)
        if level == 0 and not config.shadow:
            volatile.judged_off.add(lid)
        return

    if config.shadow:
        return

    colour_changed = previous is not None and previous.kelvin != report.kelvin
    colour = state.last_colour_cmds.get(lid)
    if (
        report.is_lifx and colour is not None and report.kelvin is not None
        and colour_pending is None and (previous is None or colour_changed)
        and abs(report.kelvin - colour.kelvin) > 50
    ):
        local = now.astimezone(config.location.tz)
        next_wake = resolve_time_expr(
            "wake", local.date(), config.wake_workday, config.wake_weekend, location=config.location,
        )
        if next_wake <= now:
            next_wake = resolve_time_expr(
                "wake", local.date() + timedelta(days=1), config.wake_workday, config.wake_weekend,
                location=config.location,
            )
        state.colour_holds[lid] = ColourHold(report.kelvin, now, next_wake)

    if (
        last is not None and matches_target(report, last.target)
        and not returned_from_hold(report, previous, last, state, volatile)
    ):
        volatile.pending_lifx_second.pop(lid, None)
        if level == 0:
            volatile.judged_off.add(lid)
        return

    # A repeat of the previous report (the 60 s SNAP of a held light) is not a new hand, whatever level it shows, so
    # the hold keeps its times and kind. Without a previous report, the hold must also agree with the light
    # (on/off and level). The second report of a LIFX change repeats the first, and is a hand.
    ov = state.overrides.get(lid)
    pending = volatile.pending_lifx_second.get(lid)
    repeat = previous is not None and reported_target(previous) == level
    agrees = previous is None and ov is not None and ov.is_off == (level == 0) and matches_target(report, ov.level)
    if (
        ov is not None and (repeat or agrees)
        and (pending is None or pending.target != level)
    ):
        volatile.pending_lifx_second.pop(lid, None)
        if level == 0 and ov.is_off:
            volatile.judged_off.add(lid)
        return

    # Reports from a parked light do not turn it into a hand override. The
    # initial off snapshot of a usable light can still be followed by a hand.
    if lid in volatile.unadopted_lights:
        return
    if last is None and previous is not None and reported_target(previous) == level:
        if lid not in volatile.pending_lifx_second:
            return

    previous_level = reported_target(previous) if previous is not None else None
    if report.is_lifx and colour_changed and previous_level == level and lid not in volatile.pending_lifx_second:
        return

    # A switch-off needs a light that was on. In a `hand: full` sensor room, in any occupancy state, a 0 with no
    # hold and no LIFX change under way that repeats a read already judged 0 is no switch-off (it can be a stale
    # SNAP of a lamp our SET never reached). Outside vacant, do not cancel pending so the missed SET retry still
    # goes out. A first ever 0 is skipped only while vacant (spec 9.3).
    room = config.rooms[light.room_id]
    repeated_off = _is_repeated_off(room, lid, level, ov, pending, config, volatile)
    first_vacant_off = (
        level == 0 and ov is None and pending is None and previous is None
        and room.source == "sensor" and state.rooms[room.id].occupancy == "vacant"
    )
    if repeated_off or first_vacant_off:
        if state.rooms[room.id].occupancy == "vacant":
            cancel_pending(lid, volatile)
            volatile.pending_re_on.pop(lid, None)
        if room.source == "sensor" and config.profiles[room.profile].hand == "full":
            volatile.judged_off.add(lid)
        return

    if report.is_lifx:
        pending = volatile.pending_lifx_second.get(lid)
        prior = pending.previous_target if pending is not None else previous_level
        if pending is None or pending.target != level:
            volatile.pending_lifx_second[lid] = PendingLifxReport(level, now, prior, from_gap=before_snapshot)
            return
        previous_level = prior
        from_gap = pending.from_gap
    else:
        from_gap = before_snapshot
    apply_hand_change(light, level, now, config, state, volatile, previous_level, from_gap=from_gap)


def returned_from_hold(
    report: LightReport, previous: LightReport | None, last: LastLevelCommand,
    state: PersistedState, volatile: VolatileState,
) -> bool:
    """True when a hand moved the light back to our last target: a hold newer than that command has it
    elsewhere and it was reported elsewhere since that command, so this is not our echo, late or not
    (spec 6, 9.2). A repeated report is not a move."""
    ov = state.overrides.get(report.light_id)
    if ov is None or ov.set_time <= last.sent_time or matches_target(report, ov.level):
        return False
    level = reported_target(report)
    pending = volatile.pending_lifx_second.get(report.light_id)
    if pending is not None and pending.target == level:
        return True
    return previous is not None and previous.reported_at >= last.sent_time and not matches_target(previous, level)


def is_held(light: LightConfig, config: HouseConfig, state: PersistedState) -> bool:
    """True when any stored copy of a hold names the light."""
    rs = state.rooms[config.rooms[light.room_id].id]
    return (
        light.id in state.overrides or light.id in rs.wake_cleared_holds
        or (rs.snapshot is not None and light.id in rs.snapshot.overrides)
    )


def _snapshot_of_off_light(
    light: LightConfig, report: LightReport, now: datetime, config: HouseConfig, state: PersistedState,
) -> VacancySnapshot | None:
    """The live vacancy snapshot when this report shows its light off. A 0 with ramp time left is only the start of
    a fade."""
    if reported_target(report) != 0 or report.ramp_left_ms:
        return None
    snapshot = state.rooms[config.rooms[light.room_id].id].snapshot
    return snapshot if snapshot_valid(snapshot, now) and light.id in snapshot.levels else None


def mark_left_off(
    light: LightConfig, report: LightReport, now: datetime, config: HouseConfig, state: PersistedState,
) -> None:
    """A light seen off no longer shows the level its room was left at: a later read of that level is a hand. Only
    for a report that has been judged."""
    snapshot = _snapshot_of_off_light(light, report, now, config, state)
    if snapshot is not None:
        snapshot.levels[light.id] = 0


def note_seen_off(
    light: LightConfig, report: LightReport, now: datetime, config: HouseConfig, state: PersistedState,
) -> None:
    """A 0 read before the light could be judged. The level it was left at stays, so a 0 judged later is judged like
    the first one; a level above 0 judged later was set by hand."""
    snapshot = _snapshot_of_off_light(light, report, now, config, state)
    if snapshot is not None and light.id not in snapshot.seen_off:
        snapshot.seen_off.append(light.id)
    ov = state.overrides.get(light.id)
    if ov is not None and ov.left_at and reported_target(report) == 0 and not report.ramp_left_ms:
        ov.left_at = None  # seen off after a walk-in restored the hold: no level explains it any more


def raise_has_ended(ov: OverrideRecord | None, room: RoomConfig, now: datetime, config: HouseConfig) -> bool:
    """True for an end-fade raise whose own fade back to off is over (spec 9.3): it is no hold any more."""
    return (
        ov is not None and ov.kind == "end_fade_raise" and ov.end_time is not None
        and ov.end_time + config.profiles[room.profile].end_fade <= now
    )


def resolve_holds_after_gap(
    report: LightReport, now: datetime, config: HouseConfig, state: PersistedState, volatile: VolatileState,
) -> bool:
    """Judge the read against the saved holds (`_judge_holds_after_gap`), and only then mark a light read off."""
    settled = _judge_holds_after_gap(report, now, config, state, volatile)
    mark_left_off(config.lights_by_id[report.light_id], report, now, config, state)
    return settled


def _judge_holds_after_gap(
    report: LightReport, now: datetime, config: HouseConfig, state: PersistedState, volatile: VolatileState,
) -> bool:
    """A level read after an observation gap (restart, reconnect, offline light) against the saved holds of the
    light (spec 9.3). A level away from the hold that no newer command of ours explains was set by hand: it is applied
    as a live tap, and no stored copy of the old hold stays. Off holds are judged after every gap, on holds only on
    the first read after a restart or reconnect (`pending_reconcile`). A scene off hold and a scene hold read on
    stay (one may never have been sent); a scene on hold read 0 after a restart or reconnect is the switch-off it
    is, as in a dark room start. Shadow's commands are virtual, so it changes nothing (Decision [99]). An
    end-fade raise that ran out during the gap is dropped. After a restart or reconnect another level then lands
    as on an unheld light the fade had put out.
    Returns whether the read is settled here: a hand was applied, or a ran-out raise was dropped."""
    lid = report.light_id
    vacant_since = volatile.restart_vacant.pop(lid, None)
    level = reported_target(report)
    if config.shadow or level is None:
        return False
    light = config.lights_by_id[lid]
    room = config.rooms[light.room_id]
    rs = state.rooms[room.id]
    last = state.last_level_cmds.get(lid)
    # A fade to off that the light has already reported finished explains no level on the way.
    snap = rs.snapshot if snapshot_valid(rs.snapshot, now) else None
    seen_off = snap is not None and level > 0 and lid in snap.seen_off
    faded_off = last is not None and last.target == 0 and snap is not None and (seen_off or snap.levels.get(lid) == 0)
    ours = last is not None and command_explains(report, last, finished=faded_off)
    on_holds = lid in volatile.pending_reconcile
    raised = state.overrides.get(lid)
    if raise_has_ended(raised, room, now, config):
        del state.overrides[lid]
        if not on_holds:
            return False  # back from offline: not a hand (spec 7.5), and the brain puts the light back in line
        unchanged = level == 0 or matches_target(report, raised.level) or (ours and last.sent_time > raised.set_time)
        if unchanged:
            state.last_level_cmds.pop(lid, None)  # as when a hold expires: nothing is sent until the next hours
        else:
            apply_hand_change(light, level, now, config, state, volatile, previous_level=0, from_gap=True)
        return True
    # The stores a hold can come back from, the one in force first: a walk-in restores the vacancy snapshot inside
    # its grace, and a withdrawn wake restores the holds its ramp start set aside.
    stores = [state.overrides]
    if snapshot_valid(rs.snapshot, now):
        stores.append(rs.snapshot.overrides)
    stores.append(rs.wake_cleared_holds)
    held = [(store, store[lid]) for store in stores if lid in store]

    def contradicts(store: dict, ov) -> bool:
        # A command of the same step was sent after the hold: a wake's first step at the ramp start that set it aside.
        if ov.kind == "scene":
            # A scene hold on a light read off after a gap is the switch-off it is, as in a dark room start (9.3).
            if not on_holds or ov.is_off or level != 0:
                return False
            return not (ours and last is not None and last.sent_time > ov.set_time)
        if ours and last.sent_time >= ov.set_time:
            return False
        if ov.is_off:
            return level > 0
        if not on_holds or (level > 0 and matches_target(report, ov.level)):
            return False
        # A vacancy drops the command record, so a snapshot copy is also explained by the level the room was left at
        # (0 once the light has reported off).
        left_at = ov.left_at if store is state.overrides else None
        if snap is not None and store is snap.overrides:
            left_at = 0 if seen_off else snap.levels.get(lid)
        return left_at is None or not matches_target(report, left_at)

    contradicted = [(store, ov) for store, ov in held if contradicts(store, ov)]
    if on_holds and lid in state.overrides:
        state.overrides[lid].left_at = None  # judged: the light has been read
    if not contradicted:
        return False
    # A restart into a room judged vacant clears its holds and fades it (night spec 4.3): nothing is recorded.
    judged_vacant = rs.occupancy == "vacant" and vacant_since == (rs.since,)
    applied = contradicted[0][1] is held[0][1] and not judged_vacant
    if applied:
        # A hold that ran out while the brain was down shapes nothing: the tap lands as it would now.
        previous = 0 if contradicted[0][1].is_off else contradicted[0][1].level
        expire_assumed_overrides(replace(room, lights=(light,)), now, config, state)
        apply_hand_change(
            light, level, now, config, state, volatile, previous_level=previous, reconciled=False, from_gap=True,
        )
    for store, ov in contradicted:
        if store.get(lid) is ov:
            del store[lid]
    return applied


def confirm_report(report: LightReport, volatile: VolatileState) -> None:
    lid = report.light_id
    for is_cct, pending, matches in (
        (False, volatile.pending_confirms, matches_target),
        (True, volatile.pending_colour_confirms, matches_kelvin),
    ):
        command = volatile.latest_commands.get((lid, is_cct))
        if (
            command is not None and not command.confirmed
            and report.reported_at >= command.sent_time and matches(report, command.target)
        ):
            command.confirmed = True
            pending.pop(lid, None)
            volatile.not_responding.discard(lid)
            volatile.refused_lights.pop(lid, None)


def adopt_lifx_timeouts(
    now: datetime, config: HouseConfig, state: PersistedState, volatile: VolatileState,
) -> None:
    for lid, pending in list(volatile.pending_lifx_second.items()):
        if now - pending.first_seen >= timedelta(seconds=2):
            apply_hand_change(
                config.lights_by_id[lid], pending.target, now, config, state, volatile, pending.previous_target,
                from_gap=pending.from_gap,
            )


def _off_from_before_wake(
    light: LightConfig, room: RoomConfig, now: datetime, config: HouseConfig, state: PersistedState,
) -> bool:
    """A switch-off read after a gap that today's ramp start would have cleared, had DLS heard it in time (W1): the
    wake runs, its ramp start has run (in sensor mode or in fallback), and the light was last seen on before it."""
    rs = state.rooms[room.id]
    today = now.astimezone(config.location.tz).date().isoformat()
    return (
        (rs.wake_session_day == today or rs.occupancy == "wake")
        and wake_runs(room, now, config, state) and not _last_on_in_wake(light.id, now, config, state)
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
    from_gap: bool = False,
) -> None:
    lid = light.id
    cancel_pending(lid, volatile)
    volatile.pending_re_on.pop(lid, None)
    _note_judged_level(lid, level, volatile)
    room = config.rooms[light.room_id]
    profile = config.profiles[room.profile]
    rs = state.rooms[room.id]
    old_override = state.overrides.get(lid)
    last = state.last_level_cmds.get(lid)
    if profile.hand == "level":
        if level > 0:
            rs.walk_in_level = level
            record_override(light, level, "hand", now, config, state)
        elif rs.occupancy == "people":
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

    if room.source == "assumed" and not reconciled:
        window = end_fade_window(room, now, config, state)
        held_raise = old_override is not None and old_override.kind in ("end_fade_raise", "end_fade_off")
        if held_raise or window is not None:
            if level == 0:
                next_start = None
                if room.hours is not None:
                    local = now.astimezone(config.location.tz)
                    for day in (local.date(), local.date() + timedelta(days=1)):
                        at = resolve_time_expr(
                            room.hours[0], day, config.wake_workday, config.wake_weekend,
                            location=config.location,
                        )
                        if at > now:
                            next_start = at
                            break
                record_override(light, 0, "end_fade_off", now, config, state, end_time=next_start)
            elif held_raise:
                hold_until = now + room.end_fade_raise if room.end_fade_raise is not None else None
                record_override(light, level, "end_fade_raise", now, config, state, end_time=hold_until)
            else:
                start, end = window
                baseline = previous_level if previous_level is not None else level
                if last is not None and last.transition_type == "hours_end" and last.sent_time >= start:
                    baseline = last.fade_plan_start_level
                    if baseline is None:
                        baseline = last.start_level
                fade_line = baseline * ((end - now) / (end - start))
                if level > fade_line:
                    hold_until = now + room.end_fade_raise if room.end_fade_raise is not None else None
                    record_override(light, level, "end_fade_raise", now, config, state, end_time=hold_until)
                else:
                    state.overrides.pop(lid, None)
                    state.last_level_cmds.pop(lid, None)
            return

    if from_gap and level == 0 and room.source == "sensor" and room.wake is not None:
        # Our command from before the unheard switch-off would fail the blind check of every wake step once a ramp
        # start clears the hold, in a fixed-schedule room too.
        state.last_level_cmds.pop(lid, None)
        # W1 holds after any gap, whichever read finds the switch-off: it ends as the ramp start ends a hold. A
        # withdrawn wake gives it back.
        if _off_from_before_wake(light, room, now, config, state):
            hold = record_override(light, level, "hand", now, config, state)
            del state.overrides[lid]
            if room.wake.follow is not None:
                rs.wake_cleared_holds[lid] = hold
            return

    # A hand switch-off in a vacant sensor room is discarded only when the room can say it is empty and keeps no
    # holds (a room found empty during its wake is still kept). Otherwise keep it, and track the room in
    # `kept_holds` so that the empty room ends it cleanly.
    if room.source == "sensor" and rs.occupancy == "vacant" and level == 0:
        cannot_say_empty = (
            True if volatile.cannot_say_empty is None else volatile.cannot_say_empty(room.id)
        )
        if not cannot_say_empty and room.id not in volatile.kept_holds:
            state.overrides.pop(lid, None)
            return
        volatile.kept_holds.setdefault(room.id, None)

    kind = "hand"
    # A recorded switch-off in a sensor room (a vacant room whose off is discarded returned above) is saved as
    # `wake_hand` when live during a running wake, or after a gap only if DLS last heard the light on in today's wake.
    if room.source == "sensor" and level == 0:
        live = not from_gap and previous_level is not None and previous_level > 0
        if (rs.occupancy == "wake" or wake_runs(room, now, config, state)) if live else _last_on_in_wake(lid, now, config, state):
            kind = "wake_hand"
    elif rs.occupancy == "wake":
        kind = "wake_hand"
    elif room.source == "assumed" and not is_in_hours(room, now, config, state):
        was_off = last is None or last.target == 0
        if previous_level is not None:
            was_off = previous_level == 0
        if level > 0 and old_override is None and was_off:
            kind = "hand_outside_hours"
    record_override(light, level, kind, now, config, state)


def queue_snapshot(
    reports: list[LightReport], volatile: VolatileState, watched: set[int],
) -> None:
    """Cache the snapshot. Sensor-room decisions wait for their occupancy input."""
    for report in reports:
        lid = report.light_id
        if lid in watched:
            confirm_report(report, volatile)
            cancel_pending(lid, volatile)
            previous = volatile.latest_reports.get(lid)
            lvl = reported_target(report)
            if lvl is not None and lvl > 0 and (previous is None or report.reported_at >= previous.reported_at):
                volatile.judged_off.discard(lid)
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
    effectively_home: bool = False,
) -> bool:
    """Return whether a known, vacant sensor load needs a vacancy fade."""
    lid = light.id
    report = volatile.latest_reports[lid]
    level = reported_target(report)
    if level is None:
        return False
    if level > 0:
        volatile.judged_off.discard(lid)
    # A hand ends the reconcile of this light, also when it leaves no hold behind.
    if resolve_holds_after_gap(report, now, config, state, volatile) or lid in state.overrides:
        volatile.pending_reconcile.discard(lid)
        if level == 0 and not config.shadow:
            ov = state.overrides.get(lid)
            if ov is None or ov.is_off:
                volatile.judged_off.add(lid)
        return False
    room = config.rooms[light.room_id]
    rs = state.rooms[room.id]
    last = state.last_level_cmds.get(lid)
    if config.shadow and last is not None:
        # Shadow's last command is virtual and was never sent: after a reconnect the real level differing from it
        # is not a hand (OR18). Only the first-start reconcile (no last command) runs.
        volatile.pending_reconcile.discard(lid)
        return False
    if last is None:
        if first_start and room.source == "sensor" and not occupancy_known:
            return False
        volatile.pending_reconcile.discard(lid)
        if first_start:
            if level == 0:
                if room.source == "sensor" and rs.occupancy != "vacant" and config.profiles[room.profile].hand == "full":
                    # The startup re-read is neither a walk-in nor a dusk edge.
                    volatile.startup_off_lights.add(lid)
                if not config.shadow:
                    volatile.judged_off.add(lid)
                return False
            if (
                rs.occupancy != "vacant"
                or (room.source == "assumed" and effectively_home and is_in_hours(room, now, config, state))
            ):
                # A first snapshot describes the physical level, even while a lamp is fading.
                held_level = report.level if report.level is not None else level
                if config.profiles[room.profile].hand == "level":
                    rs.walk_in_level = held_level
                record_override(light, held_level, "hand", now, config, state)
                return False
            if room.source == "sensor" and (config.shadow or volatile.automation_enabled):
                return True
            if (
                level > 0 and room.away_lamp is not None and room.away_lamp.light_id == lid
                and away_lamp_active(room, now, config, effectively_home, state.house.vacation_pattern)
            ):
                # First start while Away with the away lamp already on: it is the brain's own lamp, so it keeps
                # its `until` (spec 7.8).
                return False
        if level > 0:
            volatile.unadopted_lights.add(lid)
        elif not config.shadow:
            volatile.judged_off.add(lid)
        return False
    grace = rs.snapshot
    if matches_target(report, last.target) or (
        level == 0 and grace is not None and snapshot_valid(grace, now)
        and last.sent_time <= grace.time
    ):
        volatile.pending_reconcile.discard(lid)
        if level == 0 and not config.shadow:
            volatile.judged_off.add(lid)
        return False
    if room.source == "sensor" and not occupancy_known and rs.occupancy == "vacant":
        return False
    volatile.pending_reconcile.discard(lid)
    if room.source == "sensor" and rs.occupancy == "vacant":
        # A 0 skipped only because the room read vacant was not judged against a non-zero last command.
        if level == 0:
            cannot_say_empty = (
                True if volatile.cannot_say_empty is None else volatile.cannot_say_empty(room.id)
            )
            if (cannot_say_empty or room.id in volatile.kept_holds) and not _is_repeated_off(
                room, lid, level, state.overrides.get(lid), volatile.pending_lifx_second.get(lid), config, volatile,
            ):
                apply_hand_change(light, level, now, config, state, volatile, reconciled=True, from_gap=True)
            if not config.shadow:
                volatile.judged_off.add(lid)
            return False
        return True
    # A level mid-way through our own running fade is not a hand, as for a periodic SNAP (spec 9.2).
    if not within_periodic_fade(report, state):
        if _is_repeated_off(
            room, lid, level, state.overrides.get(lid), volatile.pending_lifx_second.get(lid), config, volatile,
        ):
            return False
        apply_hand_change(light, level, now, config, state, volatile, reconciled=True, from_gap=True)
    return False
