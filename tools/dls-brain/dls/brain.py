"""Top-level DLS 2 decision brain: step(now, events) -> commands."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Union

from dls.config import HouseConfig, LightConfig, RoomConfig
from dls.curve import evaluate_curve, resolve_time_expr, round_half_up
from dls.daylight import DaylightTracker, clamp, own_light_lux
from dls.feedback import (
    close_expired_scene_windows,
    handle_light_report,
    handle_scene_event,
    adopt_lifx_timeouts,
    queue_snapshot,
    reconcile_light,
)
from dls.model import away_lamp_active, desired, desired_cct
from dls.occupancy import OccupancyEvent, OccupancyManager, SensorReading
from dls.override import night_glide_target, snapshot_valid
from dls.sender import (
    DRIFT_INTERVAL,
    Command,
    Sender,
    expected_level_at,
    next_drift_level,
    TRANSITION_PRIORITY,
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
class SensorLostEvent:
    sensor_id: str


@dataclass(frozen=True)
class RangeEvent:
    light_id: int
    min_k: int
    max_k: int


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
    reconcile: bool = True


BrainEvent = Union[
    SensorEvent,
    SensorLostEvent,
    RangeEvent,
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

        owned_rooms = {rid for rid, room in config.rooms.items() if room.owner == "brain" and room.enabled}
        owned_lights = set(config.watched_light_ids)
        self.watched_lights = owned_lights
        self.reread_sensors: set[str] = set()
        self.alerts: list[str] = []
        self.sensor_rooms = tuple(rid for rid, room in config.rooms.items() if rid in owned_rooms and room.source == "sensor")
        self.assumed_rooms = tuple(rid for rid, room in config.rooms.items() if rid in owned_rooms and room.source == "assumed")
        self.daylight_rooms = tuple(rid for rid in self.sensor_rooms if config.rooms[rid].daylight is not None)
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
                rid for rid in self.sensor_rooms
            }

        self.daylight = DaylightTracker(config, self.state)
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

    def _desired_colour(self, light: LightConfig, now: datetime) -> int | None:
        bounds = self.volatile.kelvin_ranges.get(light.id)
        return desired_cct(light, now, self.config, kelvin_range=bounds) if bounds is not None else None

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
        explicit_fade_ms: int | None = None,
        ignore_dead_band: bool = False,
        glide: bool = False,
    ) -> bool:
        if any(
            cmd.kind == "SET" and cmd.light_id == light.id
            and TRANSITION_PRIORITY[cmd.transition] <= TRANSITION_PRIORITY[transition]
            for cmd in out
        ):
            return False
        cmds = self.sender.send_level(
            light,
            target,
            transition,
            now,
            desired_cct_k=(
                self._desired_colour(light, now)
                if target > 0 and self.sender.current_known_level(light.id) == 0 else None
            ),
            explicit_fade_ms=explicit_fade_ms,
            ignore_dead_band=ignore_dead_band,
            glide=glide,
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
    ) -> tuple[datetime, datetime] | None:
        """Find the current end-fade window, including overnight fades."""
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
                return e_dt, w_end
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
        for ev in events:
            if isinstance(ev, AutomationEvent):
                self.volatile.automation_enabled = ev.enabled
            elif isinstance(ev, PhoneEvent):
                self.occupancy.phone_states[ev.phone_id] = ev.home
            elif isinstance(ev, ArrivalTriggerEvent):
                arrival_trigger = True
            elif isinstance(ev, RobotEvent):
                rs = self.state.rooms.get(ev.room_id)
                if rs is not None and ev.active != rs.robot_present:
                    rs.robot_present = ev.active
                    rs.robot_since = now
                    if ev.active and rs.occupancy in ("people", "clearing", "uncertain"):
                        rs.robot_dark_latch = True
            elif isinstance(ev, (SensorEvent, SensorLostEvent)):
                reading = self.occupancy.sensor_readings.get(ev.sensor_id)
                if reading is None:
                    continue
                if isinstance(ev, SensorLostEvent):
                    self.occupancy.sensor_readings[ev.sensor_id] = SensorReading()
                    self.reread_sensors.add(ev.sensor_id)
                    for rid in self.daylight_rooms:
                        if self.config.rooms[rid].daylight.lux_sensor == ev.sensor_id:
                            self.daylight.lose_sensor(rid)
                else:
                    if ev.occupancy is not None:
                        reading.occupancy = ev.occupancy
                        self.reread_sensors.add(ev.sensor_id)
                    if ev.pir is not None:
                        reading.pir = ev.pir
                    if ev.track is not None:
                        reading.track = ev.track
                    if ev.lux is not None:
                        reading.lux = ev.lux
            elif isinstance(ev, RangeEvent):
                if ev.light_id in self.watched_lights and 0 < ev.min_k <= ev.max_k:
                    self.volatile.kelvin_ranges[ev.light_id] = (ev.min_k, ev.max_k)
            elif isinstance(ev, LightReportEvent):
                handle_light_report(ev.report, now, self.config, self.state, self.volatile)
            elif isinstance(ev, SceneEvent):
                for lid, level in handle_scene_event(
                    ev.room_key, ev.scene_name, now, self.config, self.state, self.volatile,
                ):
                    self._emit(commands, self.config.lights_by_id[lid], level, "scene", now)
            elif isinstance(ev, SnapEvent):
                if ev.reconcile:
                    queue_snapshot(ev.reports, self.volatile, self.watched_lights)
                else:
                    for report in ev.reports:
                        handle_light_report(report, now, self.config, self.state, self.volatile)

        for rid in sorted(self.volatile.rooms_awaiting_sensor_reread):
            room = self.config.rooms[rid]
            if self.reread_sensors.issuperset(room.sensors) or self.occupancy.room_sensor_signals(room, now)[0] is True:
                self.volatile.rooms_awaiting_sensor_reread.discard(rid)

        adopt_lifx_timeouts(now, self.config, self.state, self.volatile)
        close_expired_scene_windows(now, self.config, self.state, self.volatile)
        self._sample_daylight(now)

        current_levels = self._current_levels()
        for rid in self.sensor_rooms:
            self._step_sensor_room(
                self.config.rooms[rid], now, current_levels, commands,
                awaiting_reread=rid in self.volatile.rooms_awaiting_sensor_reread,
            )
        self.alerts = [
            f"Room {rid} sensors unavailable" for rid in self.sensor_rooms
            if self.state.rooms[rid].degraded
        ]

        old_eff = self.occupancy.effectively_home()
        home_entered, home_exited, house_events = self.occupancy.update_house_presence(
            now, current_levels, arrival_trigger=arrival_trigger,
        )
        new_eff = self.occupancy.effectively_home()
        for aev in house_events:
            room = self.config.rooms[aev.room_id]
            fac, _, _ = self.daylight.factor(room.id, now)
            for lt in room.enabled_lights:
                tgt = desired(
                    lt, now, self.config, "people", daylight_factor=fac,
                    is_light_on=current_levels.get(lt.id, 0) > 0,
                )
                if tgt.level > 0:
                    self._emit(commands, lt, tgt.level, "arrival", now)

        for rid in self.assumed_rooms:
            room = self.config.rooms[rid]
            self._reconcile_room(room, now, commands)
            self._step_assumed_room(
                room, now, local_now, current_levels, commands,
                home_changed=home_entered or home_exited or old_eff != new_eff,
                eff_home=new_eff,
            )

        commands.extend(self.sender.process_confirm_timeouts(now))

        # Persist state if changed (save_state handles atomic write)
        if self.state_path is not None:
            self.save()

        return commands

    def _sample_daylight(self, now: datetime) -> None:
        for rid in self.daylight_rooms:
            room = self.config.rooms[rid]
            lux = self.occupancy.room_lux(room, room.daylight.lux_sensor)
            if lux is None:
                self.daylight.prune(rid, now)
                continue
            self.daylight.rooms[rid].connected = True
            if self.daylight.sample_due(rid, now):
                levels = [expected_level_at(lt.id, now, self.state, self.volatile) for lt in room.enabled_lights]
                self.daylight.record_lux(rid, now, lux, sum(levels) / len(levels) if levels else 0.0)

    def _walk_in_factor(self, room: RoomConfig, now: datetime, fallback: float) -> float:
        if room.daylight is None or not self.daylight.in_daylight_window(now):
            return fallback
        daylight = self.daylight.rooms[room.id]
        if daylight.connected and 0 < len(daylight.samples) < 3:
            _, lux, level = daylight.samples[-1]
            dl = room.daylight
            ambient = max(0.0, lux - own_light_lux(dl.own_light, level))
            return clamp((dl.bright - ambient) / (dl.bright - dl.dark), 0.0, 1.0)
        return fallback

    def _reconcile_room(
        self, room: RoomConfig, now: datetime, commands: list[Command], *, occupancy_known: bool = True,
    ) -> None:
        if not self.volatile.pending_reconcile:
            return
        for lt in room.enabled_lights:
            if lt.id in self.volatile.pending_reconcile and reconcile_light(
                lt, now, self.config, self.state, self.volatile,
                first_start=self.volatile.restart_at is None, occupancy_known=occupancy_known,
            ):
                self._emit(commands, lt, 0, "vacancy", now)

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

        if awaiting_reread:
            return

        known_occupancy = self.occupancy.room_sensor_signals(room, now)[0] is not None
        self._reconcile_room(room, now, commands, occupancy_known=known_occupancy)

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
                            else:
                                tgt_lvl = snap.levels.get(lt.id, 0)
                            if tgt_lvl > 0:
                                if self._emit(
                                    commands,
                                    lt,
                                    tgt_lvl,
                                    "grace_restore",
                                    now,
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
                            daylight_factor=self._walk_in_factor(room, now, fac),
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
                        commands, lt, tgt.level, trans, now
                    ):
                        commanded_lights.add(lt.id)

            elif oev.new_state == "vacant":
                self.daylight.reset_on_from_off(room.id)
                trans = "robot_off" if oev.old_state == "robot" else "vacancy"
                for lt in room.enabled_lights:
                    self.volatile.unadopted_lights.discard(lt.id)
                    if self.sender.current_known_level(lt.id) > 0:
                        if self._emit(commands, lt, 0, trans, now):
                            commanded_lights.add(lt.id)

        for lt in room.enabled_lights:
            due = self.volatile.pending_re_on.get(lt.id)
            if due is None or now < due:
                continue
            if rs.occupancy not in ("people", "uncertain"):
                self.volatile.pending_re_on.pop(lt.id)
                continue
            if rs.degraded:
                continue
            tgt = desired(lt, now, self.config, rs.occupancy, walk_in_level=rs.walk_in_level)
            if self._emit(commands, lt, tgt.level, "re_on", now):
                commanded_lights.add(lt.id)
                self.volatile.pending_re_on.pop(lt.id)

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
                                self._emit(commands, lt, step_lvl, "drift", now, glide=True)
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
                    if (
                        tgt.level > 0 and allow_on and not rs.degraded
                        and lt.id not in self.volatile.pending_re_on
                    ):
                        min_on = min(lt.min_on, lt.max_level, profile.max_level)
                        last_dt = self.volatile.drift_ticks.get(lt.id)
                        if last_dt is None or (now - last_dt) >= DRIFT_INTERVAL:
                            self._emit(
                                commands,
                                lt,
                                min_on,
                                "on_from_off",
                                now,
                            )
                else:
                    last_dt = self.volatile.drift_ticks.get(lt.id)
                    warming_up = (
                        self.volatile.restart_at is not None and room.daylight is not None
                        and profile.daylight and self.daylight.in_daylight_window(now)
                        and len(self.daylight.rooms[room.id].samples) < 3
                    )
                    if abs(tgt.level - curr) >= 1 and (
                        last_dt is None or (now - last_dt) >= DRIFT_INTERVAL
                    ) and (not warming_up or tgt.level > curr):
                        step_lvl = next_drift_level(curr, tgt.level)
                        if step_lvl != curr:
                            self._emit(commands, lt, step_lvl, "drift", now)
                    if (kelvin := self._desired_colour(lt, now)) is not None:
                        commands.extend(self.sender.send_colour_drift(lt, kelvin, now))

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
        wake_holds = {
            lt.id for lt in room.enabled_lights
            if lt.id in self.state.overrides and self.state.overrides[lt.id].kind == "wake_hand"
        }
        occ_events = self.occupancy.step_assumed_room(
            room, now, current_levels, home_changed=home_changed,
        )
        edge = next((ev.reason for ev in occ_events), None)
        if rs.occupancy == "wake":
            _, start, _ = self.occupancy.wake_window(room, now)
            assert start is not None and room.wake is not None
            for lt in room.enabled_lights:
                if lt.id in self.state.overrides:
                    continue
                step = self.sender.wake_target(lt, now, start, room.wake.ramp, room.wake.level)
                if step is not None:
                    level, ms = step
                    self._emit(
                        commands, lt, level, "wake", now,
                        explicit_fade_ms=ms,
                    )
            return

        wake_fade = None
        if rs.occupancy == "vacant" and room.wake is not None:
            hold = datetime.combine(
                local_now.date(), room.wake.hold_until, tzinfo=self.config.location.tz,
            )
            if rs.wake_early_end_start is not None:
                start = rs.wake_early_end_start
                if now < start + timedelta(minutes=5):
                    wake_fade = start
                if local_now >= hold:
                    rs.wake_early_end_start = None
                    rs.wake_early_end_level = None
                    for lt in room.enabled_lights:
                        if lt.id in wake_holds and lt.id not in self.state.overrides:
                            self._emit(commands, lt, 0, "vacancy", now)
            elif eff_home and local_now.weekday() in room.wake.days and hold <= local_now < hold + timedelta(minutes=5):
                wake_fade = hold
        if wake_fade is not None:
            self._send_room_fade(
                room, now, "wake", wake_fade, wake_fade + timedelta(minutes=5), commands,
            )
            return

        if rs.occupancy == "vacant":
            window = self._in_hours_end_window(room, local_now, profile.end_fade)
            if window is not None:
                for lt in room.enabled_lights:
                    self.volatile.unadopted_lights.discard(lt.id)
                self._send_room_fade(room, now, "hours_end", *window, commands)
                return
            for lt in room.enabled_lights:
                active_away_lamp = (
                    room.away_lamp is not None and room.away_lamp.light_id == lt.id
                    and away_lamp_active(room, now, self.config, eff_home)
                )
                if edge == "away_edge" or (not eff_home and room.away_lamp is not None and room.away_lamp.light_id == lt.id):
                    level = min(room.away_lamp.level, lt.max_level, profile.max_level) if active_away_lamp else 0
                    self._emit(
                        commands, lt, level, "home_away_edge", now,
                    )
            return

        bounds = self._hours_window_bounds(room, local_now)
        for lt in room.enabled_lights:
            curr = self.sender.current_known_level(lt.id)
            tgt = desired(lt, now, self.config, "people", effectively_home=True)
            if bounds is not None and bounds[0] <= local_now < bounds[0] + profile.start_fade:
                step = self.sender.stepped_target(
                    lt, tgt.level, "hours_start", now, bounds[0], bounds[0] + profile.start_fade,
                )
                if step is not None:
                    level, ms = step
                    self._emit(
                        commands, lt, level, "hours_start", now,
                        explicit_fade_ms=ms,
                    )
            elif edge == "home_edge" and tgt.level > 0:
                self._emit(commands, lt, tgt.level, "home_away_edge", now)
            else:
                last = self.volatile.drift_ticks.get(lt.id)
                if last is None or now - last >= DRIFT_INTERVAL:
                    if curr == 0 and tgt.level > 0:
                        self._emit(
                            commands, lt, min(lt.min_on, lt.max_level, profile.max_level),
                            "on_from_off", now,
                        )
                    elif curr > 0 and tgt.level > 0:
                        self._emit(commands, lt, next_drift_level(curr, tgt.level), "drift", now)
            if (kelvin := self._desired_colour(lt, now)) is not None:
                commands.extend(self.sender.send_colour_drift(lt, kelvin, now))

    def _send_room_fade(
        self, room: RoomConfig, now: datetime, transition: str,
        start: datetime, end: datetime, commands: list[Command],
    ) -> None:
        for lt in room.enabled_lights:
            if lt.id in self.state.overrides:
                continue
            step = self.sender.stepped_target(lt, 0, transition, now, start, end)
            if step is not None:
                level, ms = step
                self._emit(commands, lt, level, transition, now, explicit_fade_ms=ms)
