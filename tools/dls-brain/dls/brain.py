"""Top-level DLS 2 decision brain: step(now, events) -> commands."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Union

from dls.config import HouseConfig, LightConfig, RoomConfig
from dls.curve import evaluate_curve, resolve_time_expr, round_half_up
from dls.daylight import DaylightTracker
from dls.feedback import (
    close_expired_scene_windows,
    handle_light_report,
    handle_scene_event,
    reconcile_snapshot,
)
from dls.model import away_lamp_active, desired, desired_cct
from dls.occupancy import OccupancyEvent, OccupancyManager
from dls.override import night_glide_target, snapshot_valid
from dls.sender import (
    DRIFT_INTERVAL,
    Command,
    Sender,
    expected_level_at,
    next_drift_level,
    stepped_fade_next_target,
)
from dls.state import (
    LightReport,
    PersistedState,
    RoomPersistedState,
    VolatileState,
    load_state,
    save_state,
)


@dataclass(frozen=True)
class SensorEvent:
    sensor_id: str
    occupancy: bool | None = None
    pir: bool | None = None
    track: bool | None = None
    lux: float | None = None


@dataclass(frozen=True)
class PhoneEvent:
    phone_id: str
    home: bool


@dataclass(frozen=True)
class ArrivalTriggerEvent:
    pass


@dataclass(frozen=True)
class RobotEvent:
    room_id: str
    active: bool


@dataclass(frozen=True)
class LightReportEvent:
    report: LightReport


@dataclass(frozen=True)
class SceneEvent:
    room_key: str
    scene_name: str


@dataclass(frozen=True)
class AutomationEvent:
    enabled: bool


@dataclass(frozen=True)
class SnapEvent:
    reports: list[LightReport]


BrainEvent = Union[
    SensorEvent,
    PhoneEvent,
    ArrivalTriggerEvent,
    RobotEvent,
    LightReportEvent,
    SceneEvent,
    AutomationEvent,
    SnapEvent,
]


class Brain:
    """Pure decision core. No wall-clock calls, no sockets, no threads."""

    def __init__(
        self,
        config: HouseConfig,
        state: PersistedState | None = None,
        state_path: str | Path | None = None,
        restarted_at: datetime | None = None,
    ) -> None:
        self.config = config
        self.state_path = Path(state_path) if state_path is not None else None
        if state is not None:
            self.state = state
        elif self.state_path is not None:
            self.state = load_state(self.state_path)
        else:
            self.state = PersistedState()

        owned_rooms = set(config.rooms.keys())
        owned_lights = set(config.lights_by_id.keys())
        self.state.prune_unowned(owned_rooms, owned_lights)
        for rid in owned_rooms:
            self.state.rooms.setdefault(rid, RoomPersistedState())

        self.volatile = VolatileState()
        for lid, cmd in self.state.last_level_cmds.items():
            self.volatile.drift_ticks[lid] = cmd.sent_time
        for lid, ccmd in self.state.last_colour_cmds.items():
            self.volatile.colour_drift_ticks[lid] = ccmd.sent_time
        if restarted_at is not None:
            self.volatile.restart_at = restarted_at
            self.volatile.rooms_awaiting_sensor_reread = {
                rid for rid, r in config.rooms.items() if r.source == "sensor" and r.enabled
            }

        self.daylight = DaylightTracker(config)
        self.occupancy = OccupancyManager(config, self.state)
        self.sender = Sender(config, self.state, self.volatile)
        self._last_saved_snapshot: str | None = None

    @classmethod
    def from_state_file(
        cls,
        config: HouseConfig,
        state_path: str | Path,
        restarted_at: datetime,
    ) -> Brain:
        """Rebuild a brain instance from saved state after a restart."""
        return cls(
            config=config,
            state=load_state(state_path),
            state_path=state_path,
            restarted_at=restarted_at,
        )

    def save(self) -> None:
        if self.state_path is not None:
            import json
            snap = json.dumps(self.state.to_dict(), sort_keys=True)
            if snap != self._last_saved_snapshot:
                save_state(self.state_path, self.state)
                self._last_saved_snapshot = snap

    def _local_now(self, now: datetime) -> datetime:
        tz = self.config.location.tz
        return now.astimezone(tz) if now.tzinfo else now.replace(tzinfo=tz)

    def _current_levels(self) -> dict[int, int]:
        return {
            lid: self.sender.current_known_level(lid)
            for lid in self.config.watched_light_ids
        }

    def _emit(
        self,
        out: list[Command],
        light: LightConfig,
        target: int,
        transition: str,
        now: datetime,
        desired_cct_k: int | None = None,
        explicit_fade_ms: int | None = None,
        ignore_dead_band: bool = False,
    ) -> bool:
        cmds = self.sender.send_level(
            light,
            target,
            transition,
            now,
            desired_cct_k=desired_cct_k,
            explicit_fade_ms=explicit_fade_ms,
            ignore_dead_band=ignore_dead_band,
        )
        out.extend(cmds)
        return len(cmds) > 0

    def _hours_window_bounds(
        self, room: RoomConfig, local_now: datetime
    ) -> tuple[datetime, datetime] | None:
        if room.hours is None:
            return None
        loc = self.config.location
        d = local_now.date()
        s_dt = resolve_time_expr(
            room.hours[0], d, self.config.wake_workday, self.config.wake_weekend, location=loc
        )
        e_dt = resolve_time_expr(
            room.hours[1], d, self.config.wake_workday, self.config.wake_weekend, location=loc
        )
        return (s_dt, e_dt)

    def _in_hours_end_window(
        self, room: RoomConfig, local_now: datetime, end_fade: timedelta
    ) -> datetime | None:
        """If local_now is inside [hours_end, hours_end + end_fade), return window_end."""
        if room.hours is None:
            return None
        loc = self.config.location
        for day_offset in (0, -1):
            d = local_now.date() + timedelta(days=day_offset)
            e_dt = resolve_time_expr(
                room.hours[1],
                d,
                self.config.wake_workday,
                self.config.wake_weekend,
                location=loc,
            )
            w_end = e_dt + end_fade
            if e_dt <= local_now < w_end:
                return w_end
        return None

    def step(
        self, now: datetime, events: list[BrainEvent] | None = None
    ) -> list[Command]:
        """Advance the brain to `now`, process `events`, and return commands."""
        events = events or []
        commands: list[Command] = []
        local_now = self._local_now(now)

        # Restart sensor reread timeout (30 s, spec section 5)
        if (
            self.volatile.restart_at is not None
            and (now - self.volatile.restart_at) >= timedelta(seconds=30)
        ):
            self.volatile.rooms_awaiting_sensor_reread.clear()

        arrival_trigger = False
        reconciled_this_step = False
        rooms_sensor_updated: set[str] = set()

        for ev in events:
            if isinstance(ev, AutomationEvent):
                self.volatile.automation_enabled = ev.enabled
            elif isinstance(ev, PhoneEvent):
                self.occupancy.phone_states[ev.phone_id] = ev.home
            elif isinstance(ev, ArrivalTriggerEvent):
                arrival_trigger = True
            elif isinstance(ev, RobotEvent):
                self.occupancy.robot_in_room[ev.room_id] = ev.active
            elif isinstance(ev, SensorEvent):
                srd = self.occupancy.sensor_readings[ev.sensor_id]
                if ev.occupancy is not None:
                    srd.occupancy = ev.occupancy
                if ev.pir is not None:
                    srd.pir = ev.pir
                if ev.track is not None:
                    srd.track = ev.track
                if ev.lux is not None:
                    srd.lux = ev.lux
                for rid, room in self.config.rooms.items():
                    if ev.sensor_id in room.sensors:
                        self.volatile.rooms_awaiting_sensor_reread.discard(rid)
                        rooms_sensor_updated.add(rid)
                        if (
                            ev.lux is not None
                            and room.daylight is not None
                            and room.daylight.lux_sensor == ev.sensor_id
                        ):
                            exp_lvls = [
                                expected_level_at(lt.id, now, self.state, self.volatile)
                                for lt in room.enabled_lights
                            ]
                            avg_exp = sum(exp_lvls) / len(exp_lvls) if exp_lvls else 0.0
                            self.daylight.record_lux(rid, now, ev.lux, avg_exp)
            elif isinstance(ev, LightReportEvent):
                handle_light_report(
                    ev.report, now, self.config, self.state, self.volatile
                )
            elif isinstance(ev, SceneEvent):
                sc_cmds = handle_scene_event(
                    ev.room_key,
                    ev.scene_name,
                    now,
                    self.config,
                    self.state,
                    self.volatile,
                )
                lights_by_id = self.config.lights_by_id
                for lid, lvl, ms, trans in sc_cmds:
                    lt = lights_by_id[lid]
                    cct_k = desired_cct(lt, now, self.config)
                    self._emit(
                        commands,
                        lt,
                        lvl,
                        trans,
                        now,
                        desired_cct_k=cct_k,
                        explicit_fade_ms=ms,
                        ignore_dead_band=False,
                    )
            elif isinstance(ev, SnapEvent):
                vac_lights = reconcile_snapshot(
                    ev.reports, now, self.config, self.state, self.volatile
                )
                reconciled_this_step = True
                lights_by_id = self.config.lights_by_id
                for lid in vac_lights:
                    lt = lights_by_id[lid]
                    self._emit(commands, lt, 0, "vacancy", now)

        # Close expired 5 s scene windows
        close_expired_scene_windows(now, self.config, self.state, self.volatile)

        # Pending re-on (hand: level switched off while occupied -> 1 s after 2 s)
        for rid in list(self.volatile.pending_re_on.keys()):
            due_at, restore_lvl = self.volatile.pending_re_on[rid]
            if now >= due_at:
                self.volatile.pending_re_on.pop(rid)
                room = self.config.rooms[rid]
                rs = self.state.rooms[rid]
                if rs.occupancy == "people":
                    for lt in room.enabled_lights:
                        self._emit(commands, lt, restore_lvl, "re_on", now)

        # Confirm timeouts & retries (do not retry on the exact SnapEvent reconcile step)
        if not reconciled_this_step:
            commands.extend(self.sender.process_confirm_timeouts(now))

        # Update house Home/Away, debounce, presence latch, arrival
        old_eff = self.occupancy.effectively_home()
        current_levels = self._current_levels()
        home_entered, home_exited, house_events = self.occupancy.update_house_presence(
            now, current_levels, arrival_trigger=arrival_trigger
        )
        new_eff = self.occupancy.effectively_home()

        # Emit arrival commands (3 s) for rooms marked people by arrival
        for aev in house_events:
            if aev.reason == "arrival":
                room = self.config.rooms[aev.room_id]
                fac, _, _ = self.daylight.factor(room.id, now)
                for lt in room.enabled_lights:
                    if lt.id in self.state.overrides:
                        continue
                    tgt = desired(
                        lt,
                        now,
                        self.config,
                        "people",
                        daylight_factor=fac,
                        is_light_on=(current_levels.get(lt.id, 0) > 0),
                    )
                    if tgt.level > 0:
                        self._emit(
                            commands, lt, tgt.level, "arrival", now, desired_cct_k=tgt.cct
                        )

        # Process each enabled brain-owned room
        for rid, room in self.config.rooms.items():
            if not room.enabled or room.owner != "brain":
                continue
            if room.source == "sensor":
                self._step_sensor_room(
                    room,
                    now,
                    current_levels,
                    commands,
                    awaiting_reread=(rid in self.volatile.rooms_awaiting_sensor_reread),
                )
            else:
                home_changed = home_entered or home_exited or (old_eff != new_eff)
                self._step_assumed_room(
                    room,
                    now,
                    local_now,
                    current_levels,
                    commands,
                    home_changed=home_changed,
                    eff_home=new_eff,
                )

        # Persist state if changed (save_state handles atomic write)
        if self.state_path is not None:
            self.save()

        return commands

    def _step_sensor_room(
        self,
        room: RoomConfig,
        now: datetime,
        current_levels: dict[int, int],
        commands: list[Command],
        awaiting_reread: bool,
    ) -> None:
        rs = self.state.rooms[room.id]
        profile = self.config.profiles[room.profile]
        occ_events: list[OccupancyEvent] = self.occupancy.step_sensor_room(
            room, now, current_levels, awaiting_reread=awaiting_reread
        )

        # No on/off sent while awaiting sensor re-read or while degraded (spec 5 & 8.4)
        if awaiting_reread or rs.degraded:
            return

        fac, _, _ = self.daylight.factor(room.id, now)
        commanded_lights: set[int] = set()

        for oev in occ_events:
            if oev.new_state == "people" and oev.old_state in ("vacant", "robot"):
                # Check grace restore first (spec 6)
                if oev.old_state == "vacant" and snapshot_valid(rs.snapshot, now):
                    snap = rs.snapshot
                    rs.snapshot = None
                    assert snap is not None
                    # Re-adopt overrides
                    for lid, ov in snap.overrides.items():
                        self.state.overrides[lid] = ov
                    curr_curve = round_half_up(
                        evaluate_curve(
                            profile.curve,
                            now,
                            self.config.wake_workday,
                            self.config.wake_weekend,
                            interp=profile.interp,
                            location=self.config.location,
                        )
                    )
                    curve_moved = abs(curr_curve - snap.curve_level) > 10
                    for lt in room.enabled_lights:
                        if lt.id in self.state.overrides:
                            ov = self.state.overrides[lt.id]
                            if not ov.is_off and ov.level > 0:
                                tgt_lvl = (
                                    night_glide_target(lt, ov, now, self.config)
                                    if profile.night_glide_from is not None
                                    else ov.level
                                )
                                if self._emit(
                                    commands,
                                    lt,
                                    tgt_lvl,
                                    "grace_restore",
                                    now,
                                    desired_cct_k=desired_cct(lt, now, self.config),
                                ):
                                    commanded_lights.add(lt.id)
                        else:
                            if curve_moved:
                                tgt = desired(
                                    lt,
                                    now,
                                    self.config,
                                    "people",
                                    daylight_factor=fac,
                                    is_light_on=(snap.levels.get(lt.id, 0) > 0),
                                    walk_in_level=rs.walk_in_level,
                                )
                                tgt_lvl = tgt.level
                                cct_k = tgt.cct
                            else:
                                tgt_lvl = snap.levels.get(lt.id, 0)
                                cct_k = desired_cct(lt, now, self.config)
                            if tgt_lvl > 0:
                                if self._emit(
                                    commands,
                                    lt,
                                    tgt_lvl,
                                    "grace_restore",
                                    now,
                                    desired_cct_k=cct_k,
                                ):
                                    commanded_lights.add(lt.id)
                else:
                    # Walk-in (priority lane, immediate)
                    rs.snapshot = None
                    for lt in room.enabled_lights:
                        if lt.id in self.state.overrides:
                            continue
                        tgt = desired(
                            lt,
                            now,
                            self.config,
                            "people",
                            daylight_factor=fac,
                            is_light_on=(current_levels.get(lt.id, 0) > 0),
                            walk_in_level=rs.walk_in_level,
                        )
                        if tgt.level > 0:
                            if self._emit(
                                commands,
                                lt,
                                tgt.level,
                                "walk_in",
                                now,
                                desired_cct_k=tgt.cct,
                            ):
                                commanded_lights.add(lt.id)

            elif oev.new_state == "robot":
                trans = "robot_on" if oev.old_state == "vacant" else "people_to_robot"
                for lt in room.enabled_lights:
                    if lt.id in self.state.overrides:
                        continue
                    tgt = desired(
                        lt,
                        now,
                        self.config,
                        "robot",
                        robot_dark_latch=rs.robot_dark_latch,
                    )
                    if trans == "robot_on" and tgt.level == 0:
                        continue
                    if self._emit(
                        commands, lt, tgt.level, trans, now, desired_cct_k=tgt.cct
                    ):
                        commanded_lights.add(lt.id)

            elif oev.new_state == "vacant":
                self.daylight.reset_on_from_off(room.id)
                trans = "robot_off" if oev.old_state == "robot" else "vacancy"
                for lt in room.enabled_lights:
                    if lt.id in self.state.overrides:
                        continue
                    if self.sender.current_known_level(lt.id) > 0:
                        if self._emit(commands, lt, 0, trans, now):
                            commanded_lights.add(lt.id)

        # Steady-state drift / on-from-off / night-glide while occupied
        if rs.occupancy in ("people", "clearing", "uncertain"):
            any_zero = any(
                self.sender.current_known_level(lt.id) == 0
                and lt.id not in self.state.overrides
                for lt in room.enabled_lights
            )
            on_from_off_ready = self.daylight.update_on_from_off_timer(
                room.id, now, True, any_zero, fac
            )
            for lt in room.enabled_lights:
                if lt.id in commanded_lights:
                    continue
                if lt.id in self.state.overrides:
                    ov = self.state.overrides[lt.id]
                    if not ov.is_off and ov.level > 0 and profile.night_glide_from is not None:
                        glided = night_glide_target(lt, ov, now, self.config)
                        curr = self.sender.current_known_level(lt.id)
                        last_dt = self.volatile.drift_ticks.get(lt.id)
                        if (
                            curr > 0
                            and glided < curr
                            and (last_dt is None or (now - last_dt) >= DRIFT_INTERVAL)
                        ):
                            step_lvl = next_drift_level(curr, glided)
                            if step_lvl != curr:
                                self._emit(commands, lt, step_lvl, "drift", now)
                    # SPEC-QUESTION 2: S4 forbids sending CCT to overridden lights
                    continue

                curr = self.sender.current_known_level(lt.id)
                tgt = desired(
                    lt,
                    now,
                    self.config,
                    rs.occupancy,
                    daylight_factor=fac,
                    is_light_on=(curr > 0),
                    walk_in_level=rs.walk_in_level,
                )
                if curr == 0:
                    allow_on = (
                        not profile.daylight
                        or not self.daylight.in_daylight_window(now)
                        or on_from_off_ready
                    )
                    if tgt.level > 0 and allow_on:
                        min_on = min(lt.min_on, lt.max_level, profile.max_level)
                        last_dt = self.volatile.drift_ticks.get(lt.id)
                        if last_dt is None or (now - last_dt) >= DRIFT_INTERVAL:
                            self._emit(
                                commands,
                                lt,
                                min_on,
                                "on_from_off",
                                now,
                                desired_cct_k=tgt.cct,
                            )
                else:
                    last_dt = self.volatile.drift_ticks.get(lt.id)
                    if abs(tgt.level - curr) >= 1 and (
                        last_dt is None or (now - last_dt) >= DRIFT_INTERVAL
                    ):
                        step_lvl = next_drift_level(curr, tgt.level)
                        if step_lvl != curr:
                            self._emit(commands, lt, step_lvl, "drift", now)
                    if tgt.cct is not None:
                        commands.extend(self.sender.send_colour_drift(lt, tgt.cct, now))

    def _step_assumed_room(
        self,
        room: RoomConfig,
        now: datetime,
        local_now: datetime,
        current_levels: dict[int, int],
        commands: list[Command],
        home_changed: bool,
        eff_home: bool,
    ) -> None:
        rs = self.state.rooms[room.id]
        profile = self.config.profiles[room.profile]
        occ_events = self.occupancy.step_assumed_room(
            room, now, current_levels, home_changed=home_changed
        )
        commanded_lights: set[int] = set()

        for oev in occ_events:
            if oev.reason == "home_edge":
                for lt in room.enabled_lights:
                    if lt.id in self.state.overrides:
                        continue
                    tgt = desired(lt, now, self.config, "people", effectively_home=True)
                    if tgt.level > 0:
                        if self._emit(
                            commands,
                            lt,
                            tgt.level,
                            "home_away_edge",
                            now,
                            desired_cct_k=tgt.cct,
                        ):
                            commanded_lights.add(lt.id)
            elif oev.reason == "away_edge":
                for lt in room.enabled_lights:
                    if lt.id in self.state.overrides:
                        continue
                    tgt = desired(lt, now, self.config, "vacant", effectively_home=False)
                    if self._emit(
                        commands,
                        lt,
                        tgt.level,
                        "home_away_edge",
                        now,
                        desired_cct_k=tgt.cct,
                    ):
                        commanded_lights.add(lt.id)

        # Wake ramp (section 8.3)
        if rs.occupancy == "wake":
            _, wake_start, _ = self.occupancy.wake_window(room, now)
            for lt in room.enabled_lights:
                if lt.id in commanded_lights or lt.id in self.state.overrides:
                    continue
                curr = self.sender.current_known_level(lt.id)
                tgt = desired(
                    lt,
                    now,
                    self.config,
                    "wake",
                    wake_start=wake_start,
                    effectively_home=eff_home,
                )
                if abs(tgt.level - curr) >= 1:
                    step_tgt = curr + (1 if tgt.level > curr else -1)
                    if self._emit(
                        commands,
                        lt,
                        step_tgt,
                        "wake",
                        now,
                        desired_cct_k=tgt.cct,
                        explicit_fade_ms=60000,
                    ):
                        commanded_lights.add(lt.id)
            return

        # Wake early-end (5-minute fade when Away cut wake short)
        if rs.occupancy == "vacant" and rs.wake_early_end_start is not None:
            fade_end_dt = rs.wake_early_end_start + timedelta(minutes=5)
            any_on = False
            for lt in room.enabled_lights:
                if lt.id in self.state.overrides:
                    continue
                curr = self.sender.current_known_level(lt.id)
                if curr > 0:
                    any_on = True
                    last_cmd = self.state.last_level_cmds.get(lt.id)
                    if last_cmd is None or now >= last_cmd.fade_end:
                        nxt, ms = stepped_fade_next_target(curr, 0, now, fade_end_dt)
                        if self._emit(
                            commands, lt, nxt, "wake", now, explicit_fade_ms=ms
                        ):
                            commanded_lights.add(lt.id)
            if not any_on:
                rs.wake_early_end_start = None
                rs.wake_early_end_level = None
            return

        # Normal wake fade-out after hold_until (5 minutes)
        if rs.occupancy == "vacant" and room.wake is not None and eff_home:
            if local_now.weekday() in room.wake.days:
                hold_dt = datetime.combine(
                    local_now.date(), room.wake.hold_until, tzinfo=self.config.location.tz
                )
                if hold_dt <= local_now < hold_dt + timedelta(minutes=5):
                    for lt in room.enabled_lights:
                        if lt.id in self.state.overrides:
                            continue
                        curr = self.sender.current_known_level(lt.id)
                        if curr > 0:
                            last_cmd = self.state.last_level_cmds.get(lt.id)
                            if last_cmd is None or now >= last_cmd.fade_end:
                                nxt, ms = stepped_fade_next_target(
                                    curr, 0, local_now, hold_dt + timedelta(minutes=5)
                                )
                                if self._emit(
                                    commands, lt, nxt, "wake", now, explicit_fade_ms=ms
                                ):
                                    commanded_lights.add(lt.id)
                    return

        bounds = self._hours_window_bounds(room, local_now)
        in_hours_start = False
        if rs.occupancy == "people" and bounds is not None:
            s_dt, _ = bounds
            start_end = s_dt + profile.start_fade
            if s_dt <= local_now < start_end:
                in_hours_start = True
                for lt in room.enabled_lights:
                    if lt.id in commanded_lights or lt.id in self.state.overrides:
                        continue
                    curr = self.sender.current_known_level(lt.id)
                    tgt = desired(lt, now, self.config, "people", effectively_home=True)
                    if abs(tgt.level - curr) >= 1:
                        last_cmd = self.state.last_level_cmds.get(lt.id)
                        if last_cmd is None or now >= last_cmd.fade_end or curr == 0:
                            nxt, ms = stepped_fade_next_target(
                                curr, tgt.level, local_now, start_end
                            )
                            if self._emit(
                                commands,
                                lt,
                                nxt,
                                "hours_start",
                                now,
                                desired_cct_k=tgt.cct,
                                explicit_fade_ms=ms,
                            ):
                                commanded_lights.add(lt.id)

        # Hours end stepped fade
        if rs.occupancy == "vacant":
            end_w_end = self._in_hours_end_window(room, local_now, profile.end_fade)
            if end_w_end is not None:
                for lt in room.enabled_lights:
                    if lt.id in commanded_lights or lt.id in self.state.overrides:
                        continue
                    curr = self.sender.current_known_level(lt.id)
                    if curr > 0:
                        last_cmd = self.state.last_level_cmds.get(lt.id)
                        if last_cmd is None or now >= last_cmd.fade_end:
                            nxt, ms = stepped_fade_next_target(
                                curr, 0, local_now, end_w_end
                            )
                            if self._emit(
                                commands,
                                lt,
                                nxt,
                                "hours_end",
                                now,
                                explicit_fade_ms=ms,
                            ):
                                commanded_lights.add(lt.id)
                return

        # Away lamp while vacant & not effectively Home (spec 8.2)
        if rs.occupancy == "vacant" and not eff_home and room.away_lamp is not None:
            for lt in room.enabled_lights:
                if (
                    lt.id != room.away_lamp.light_id
                    or lt.id in commanded_lights
                    or lt.id in self.state.overrides
                ):
                    continue
                curr = self.sender.current_known_level(lt.id)
                active = away_lamp_active(room, now, self.config, eff_home)
                tgt_lvl = (
                    min(room.away_lamp.level, lt.max_level, profile.max_level)
                    if active
                    else 0
                )
                if curr != tgt_lvl:
                    self._emit(
                        commands,
                        lt,
                        tgt_lvl,
                        "home_away_edge",
                        now,
                        desired_cct_k=desired_cct(lt, now, self.config),
                    )
            return

        # Occupied steady-state drift and colour drift in assumed room
        if rs.occupancy == "people":
            for lt in room.enabled_lights:
                if lt.id in commanded_lights or lt.id in self.state.overrides:
                    continue
                curr = self.sender.current_known_level(lt.id)
                tgt = desired(lt, now, self.config, "people", effectively_home=True)
                if not in_hours_start:
                    last_dt = self.volatile.drift_ticks.get(lt.id)
                    if abs(tgt.level - curr) >= 1 and (
                        last_dt is None or (now - last_dt) >= DRIFT_INTERVAL
                    ):
                        step_lvl = next_drift_level(curr, tgt.level)
                        if step_lvl != curr:
                            self._emit(
                                commands,
                                lt,
                                step_lvl,
                                "drift",
                                now,
                                desired_cct_k=tgt.cct,
                            )
                if tgt.cct is not None and curr > 0:
                    commands.extend(self.sender.send_colour_drift(lt, tgt.cct, now))
