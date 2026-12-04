"""Top-level DLS 2 decision brain: step(now, events) -> commands."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
from pathlib import Path
from typing import Union

from dls.config import HouseConfig, LightConfig, RoomConfig
from dls.curve import evaluate_curve, resolve_time_expr, round_half_up
from dls.daylight import DaylightTracker, own_light_lux
from dls.feedback import (
    active_scene,
    close_expired_scene_windows,
    handle_light_report,
    handle_scene_event,
    adopt_lifx_timeouts,
    matches_kelvin,
    matches_target,
    queue_snapshot,
    reconcile_light,
    reported_target,
    within_periodic_fade,
)
from dls.model import away_lamp_active, desired, desired_cct, wake_desired_level
from dls.occupancy import OccupancyEvent, OccupancyManager
from dls.override import clear_room_overrides, end_fade_window, night_glide_target, snapshot_valid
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

LOGGER = logging.getLogger(__name__)
SAVE_INTERVAL = timedelta(minutes=1)
WAKE_QUIET = timedelta(minutes=15)
WAKE_FADE = timedelta(minutes=5)
WAKE_LATE_START = timedelta(hours=1)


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
class LinkDownEvent:
    pass


@dataclass(frozen=True)
class AckEvent:
    seq: int
    ok: bool
    reason: str | None = None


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
    LinkDownEvent,
    AckEvent,
    SnapEvent,
]


@dataclass(frozen=True)
class WriterEntry:
    time: datetime
    light_id: int
    level: int | None
    src: str
    would: int | None = None


def _state_error_reason(exc: Exception) -> str:
    # OSError's full string contains local state and temporary file paths.
    if isinstance(exc, OSError):
        return exc.strerror or type(exc).__name__
    return str(exc) or type(exc).__name__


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
        self.state_path = Path(state_path) if state_path is not None and not config.shadow else None
        self._state_read_alert: str | None = None
        self._state_write_alert: str | None = None
        if config.shadow:
            self.state = PersistedState()
        elif state is not None:
            self.state = state
        elif self.state_path is not None:
            try:
                self.state = load_state(self.state_path)
            except Exception as exc:
                self._state_read_alert = f"state file unreadable: {_state_error_reason(exc)}"
                try:
                    if not self.state_path.is_dir():
                        self.state_path.replace(self.state_path.with_suffix(self.state_path.suffix + ".bad"))
                except OSError:
                    pass
                self.state = PersistedState()
        else:
            self.state = PersistedState()

        owned_rooms = {rid for rid, room in config.rooms.items() if room.enabled and (config.shadow or room.owner == "brain")}
        owned_lights = set(config.watched_light_ids)
        self.watched_lights = owned_lights
        self._watched_ids = tuple(sorted(owned_lights))
        self._first_start_rooms = owned_rooms - self.state.rooms.keys()
        if restarted_at is not None and state_path is None and state is None:
            # A caller supplying a restart without a file can restore the in-memory rooms in place.
            self._first_start_rooms.clear()
        self._first_start_lights = {
            lid for lid, light in config.lights_by_id.items() if light.room_id in self._first_start_rooms
        }
        self.shadow_log: list[Command] = []
        self.writer_log: list[WriterEntry] = []
        self._unknown_writes: set[int] = set()
        self.snapshot_requested = False
        self._automation_walk_in: set[str] = set()
        self._has_snapshot = False
        self._reconcile_next_snapshot = False
        self._started_at: datetime | None = restarted_at
        self.reread_sensors: set[str] = set()
        self.sensor_rooms = tuple(rid for rid, room in config.rooms.items() if rid in owned_rooms and room.source == "sensor")
        self.assumed_rooms = tuple(rid for rid, room in config.rooms.items() if rid in owned_rooms and room.source == "assumed")
        self.daylight_rooms = tuple(
            rid for rid in config.rooms if rid in owned_rooms and config.rooms[rid].daylight is not None
            and config.profiles[config.rooms[rid].profile].daylight
        )
        self.state.prune_unowned(owned_rooms, owned_lights)
        for rid in owned_rooms:
            self.state.rooms.setdefault(rid, RoomPersistedState())

        self.volatile = VolatileState()
        for lid, cmd in self.state.last_level_cmds.items():
            self.volatile.drift_ticks[lid] = cmd.sent_time
        for lid, ccmd in self.state.last_colour_cmds.items():
            self.volatile.colour_drift_ticks[lid] = ccmd.sent_time
        if restarted_at is not None and not config.shadow:
            self.volatile.rooms_awaiting_sensor_reread = {
                rid for rid in self.sensor_rooms
            }

        self.daylight = DaylightTracker(config, self.state)
        if restarted_at is not None:
            for rid in self.daylight_rooms:
                self.daylight.prune(rid, restarted_at)
                room_daylight = self.daylight.rooms[rid]
                room_daylight.restart_warmup = not config.shadow and len(room_daylight.samples) < 3
        self.occupancy = OccupancyManager(config, self.state)
        self.sender = Sender(config, self.state, self.volatile)
        self._last_saved_snapshot: dict | None = None
        self._last_save_check: datetime | None = None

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
            state_path=state_path,
            restarted_at=restarted_at,
        )

    def save(self) -> None:
        if self.state_path is not None:
            try:
                snap = self.state.to_dict()
                if self._state_write_alert is not None or snap != self._last_saved_snapshot:
                    save_state(self.state_path, self.state)
                    self._last_saved_snapshot = snap
                    self._state_write_alert = None
            except Exception as exc:
                self._state_write_alert = f"state file write failed: {_state_error_reason(exc)}"

    @property
    def alerts(self) -> list[str]:
        alerts = [
            f"Room {rid} sensors unavailable" for rid in self.sensor_rooms if self.state.rooms[rid].degraded
        ]
        alerts.extend(alert for alert in (self._state_read_alert, self._state_write_alert) if alert is not None)
        away = not self.occupancy.effectively_home()
        for lid in sorted(self._unknown_writes):
            room = self.config.rooms[self.config.lights_by_id[lid].room_id]
            if away or (room.source == "sensor" and self.state.rooms[room.id].occupancy == "vacant"):
                alerts.append(f"Light {lid} unknown writer")
        return alerts

    def next_deadline(self) -> datetime | None:
        return self.occupancy.next_deadline()

    def _automation_off(self) -> None:
        self.sender.stop()
        self.snapshot_requested = False
        self._automation_walk_in.clear()

    def _log_writer(self, report: LightReport, now: datetime, *, periodic: bool = False) -> None:
        lid = report.light_id
        if lid not in self.watched_lights:
            return
        light = self.config.lights_by_id[lid]
        last = self.state.last_level_cmds.get(lid)
        colour = self.state.last_colour_cmds.get(lid)
        level = reported_target(report)
        previous = self.volatile.latest_reports.get(lid)
        previous_level = reported_target(previous) if previous is not None else None
        colour_ours = colour is not None and matches_kelvin(report, colour.kelvin)
        colour_differs = colour is not None and report.kelvin is not None and not colour_ours
        level_ours = last is not None and matches_target(report, last.target)
        would = None
        scene = active_scene(light, now, self.volatile)
        if scene is not None:
            src = "scene"
        elif self.config.shadow:
            src = "dls"
        elif (
            (level_ours and not colour_differs)
            or (last is None and colour_ours and level is not None and level == previous_level)
            or (periodic and within_periodic_fade(report, self.state))
        ):
            src = "dls"
        else:
            src = "unknown"
        if self.config.shadow and last is not None and level is not None and level != last.target:
            would = last.target
        self.writer_log.append(WriterEntry(now, lid, report.level, src, would))
        if level is None or (previous is not None and report.reported_at < previous.reported_at):
            return
        if src != "unknown":
            self._unknown_writes.discard(lid)
        elif colour_differs or (previous is None and level != 0) or (
            previous is not None and level != previous_level
        ):
            room = self.config.rooms[light.room_id]
            vacant = room.source == "sensor" and self.state.rooms[room.id].occupancy == "vacant"
            if vacant or not self.occupancy.effectively_home():
                self._unknown_writes.add(lid)
            else:
                self._unknown_writes.discard(lid)

    def _local_now(self, now: datetime) -> datetime:
        tz = self.config.location.tz
        return now.astimezone(tz) if now.tzinfo else now.replace(tzinfo=tz)

    def _desired_colour(self, light: LightConfig, now: datetime) -> int | None:
        bounds = self.volatile.kelvin_ranges.get(light.id)
        return desired_cct(light, now, self.config, kelvin_range=bounds) if bounds is not None else None

    def _current_levels(self) -> dict[int, int]:
        return {
            lid: self.sender.current_known_level(lid)
            for lid in self._watched_ids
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
        fade_plan_start_level: float | None = None,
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
            fade_plan_start_level=fade_plan_start_level,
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

    def step(
        self, now: datetime, events: list[BrainEvent] | None = None
    ) -> list[Command]:
        """Advance the brain to `now`, process `events`, and return commands."""
        events = events or []
        commands: list[Command] = []
        local_now = self._local_now(now)
        if self._started_at is None:
            self._started_at = now

        # Restart sensor reread timeout (30 s, spec section 5)
        if now - self._started_at >= timedelta(seconds=30):
            self.volatile.rooms_awaiting_sensor_reread.clear()

        arrival_trigger = False
        scene_commands: list[tuple[int, int]] = []
        for ev in events:
            if isinstance(ev, AutomationEvent):
                if ev.enabled and not self.volatile.automation_enabled:
                    self.snapshot_requested = True
                    self._reconcile_next_snapshot = True
                    self._automation_walk_in.update(self.sensor_rooms)
                elif not ev.enabled:
                    self._automation_off()
                    commands.clear()
                    scene_commands.clear()
                self.volatile.automation_enabled = ev.enabled
            elif isinstance(ev, LinkDownEvent):
                self._automation_off()
                self.volatile.latest_commands.clear()
                self.volatile.pending_reconcile.clear()
                self._reconcile_next_snapshot = True
                commands.clear()
                scene_commands.clear()
            elif isinstance(ev, AckEvent):
                if not ev.ok and ev.reason is not None:
                    was_enabled = self.volatile.automation_enabled
                    retry = self.sender.refuse(ev.seq, ev.reason, now)
                    if retry is not None:
                        commands.append(retry)
                    if was_enabled and not self.volatile.automation_enabled:
                        self._automation_off()
                        commands.clear()
                        scene_commands.clear()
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
                if isinstance(ev, SensorLostEvent):
                    self.daylight.lose_outdoor_sensor(ev.sensor_id)
                elif ev.lux is not None:
                    self.daylight.update_outdoor_sensor(ev.sensor_id, now, ev.lux)
                if ev.sensor_id not in self.occupancy.sensor_readings:
                    continue
                if isinstance(ev, SensorLostEvent):
                    self.occupancy.lose_sensor(ev.sensor_id)
                    self.reread_sensors.add(ev.sensor_id)
                    for rid in self.daylight_rooms:
                        if self.config.rooms[rid].daylight.lux_sensor == ev.sensor_id:
                            self.daylight.lose_sensor(rid)
                else:
                    if ev.occupancy is not None or ev.track is not None:
                        self.reread_sensors.add(ev.sensor_id)
                    self.occupancy.update_sensor(
                        ev.sensor_id, now, occupancy=ev.occupancy, pir=ev.pir, track=ev.track, lux=ev.lux,
                    )
            elif isinstance(ev, RangeEvent):
                if ev.light_id in self.watched_lights and 0 < ev.min_k <= ev.max_k:
                    self.volatile.kelvin_ranges[ev.light_id] = (ev.min_k, ev.max_k)
            elif isinstance(ev, LightReportEvent):
                self._log_writer(ev.report, now)
                handle_light_report(ev.report, now, self.config, self.state, self.volatile)
            elif isinstance(ev, SceneEvent):
                levels = handle_scene_event(
                    ev.room_key, ev.scene_name, now, self.config, self.state, self.volatile,
                )
                if self.volatile.automation_enabled or self.config.shadow:
                    scene_commands.extend(levels)
            elif isinstance(ev, SnapEvent):
                if ev.reconcile or self._reconcile_next_snapshot:
                    self.snapshot_requested = False
                    self._has_snapshot = True
                    self._reconcile_next_snapshot = False
                    reported_ids = {report.light_id for report in ev.reports}
                    for rid in tuple(self._automation_walk_in):
                        if any(lt.id not in reported_ids for lt in self.config.rooms[rid].enabled_lights):
                            self._automation_walk_in.discard(rid)
                    for report in ev.reports:
                        self._log_writer(report, now)
                    queue_snapshot(ev.reports, self.volatile, self.watched_lights)
                    if now - self._started_at < timedelta(seconds=30):
                        self.volatile.rooms_awaiting_sensor_reread.update(
                            rid for rid in self.sensor_rooms if rid in self._first_start_rooms
                        )
                else:
                    for report in ev.reports:
                        self._log_writer(report, now, periodic=True)
                        handle_light_report(report, now, self.config, self.state, self.volatile, periodic=True)

        reread_rooms = set()
        for rid in sorted(self.volatile.rooms_awaiting_sensor_reread):
            room = self.config.rooms[rid]
            if self.reread_sensors.issuperset(room.sensors) or self.occupancy.room_has_presence(room):
                self.volatile.rooms_awaiting_sensor_reread.discard(rid)
                reread_rooms.add(rid)

        for lid, level in scene_commands:
            self._emit(commands, self.config.lights_by_id[lid], level, "scene", now)

        adopt_lifx_timeouts(now, self.config, self.state, self.volatile)
        close_expired_scene_windows(now, self.config, self.state, self.volatile)
        for lid, hold in list(self.state.colour_holds.items()):
            if now >= hold.end_time:
                del self.state.colour_holds[lid]
        self._sample_daylight(now)

        current_levels = self._current_levels()
        for rid in self.sensor_rooms:
            self._step_sensor_room(
                self.config.rooms[rid], now, current_levels, commands,
                awaiting_reread=rid in self.volatile.rooms_awaiting_sensor_reread,
                reread=rid in reread_rooms and not snapshot_valid(self.state.rooms[rid].snapshot, now),
            )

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

        for rid in self.sensor_rooms:
            room = self.config.rooms[rid]
            if room.wake is not None and rid not in self.volatile.rooms_awaiting_sensor_reread:
                self._step_sensor_wake(room, now, local_now, commands, new_eff)

        for rid in self.assumed_rooms:
            room = self.config.rooms[rid]
            self._reconcile_room(room, now, commands, effectively_home=new_eff)
            self._step_assumed_room(
                room, now, local_now, current_levels, commands,
                home_changed=home_entered or home_exited or old_eff != new_eff,
                eff_home=new_eff,
            )

        commands.extend(self.sender.process_confirm_timeouts(now))

        if self.state_path is not None and (
            self._last_save_check is None or now - self._last_save_check >= SAVE_INTERVAL
        ):
            self.save()
            self._last_save_check = now

        if self.config.shadow:
            self.shadow_log.extend(commands)
            if LOGGER.isEnabledFor(logging.DEBUG):
                for command in commands:
                    room_id = self.config.lights_by_id[command.light_id].room_id
                    report = self.volatile.latest_reports.get(command.light_id)
                    LOGGER.debug("Shadow %s %s actual=%s command=%s", room_id,
                                 self.state.rooms[room_id].occupancy, report.level if report else None, command)
            return []
        return commands

    def _sample_daylight(self, now: datetime) -> None:
        if not self.daylight_rooms or not self.daylight.in_daylight_window(now):
            return
        if self.config.outdoor_lux is not None:
            self.daylight.sample_outdoor(now)
        for rid in self.daylight_rooms:
            room = self.config.rooms[rid]
            dl = room.daylight
            assert dl is not None
            mean = self._lux_level(room, now, bool(dl.own_light))
            self.daylight.set_obscured(rid, now, mean is None)
            lux = self.occupancy.room_lux(room, dl.lux_sensor)
            if mean is not None and lux is not None and self.daylight.sample_due(rid, now):
                self.daylight.record_lux(rid, now, lux, mean)
                if self.config.shadow and LOGGER.isEnabledFor(logging.DEBUG):
                    LOGGER.debug("Shadow %s daylight=%s", rid, self.daylight.factor(rid, now))

    def _lux_level(self, room: RoomConfig, now: datetime, has_table: bool) -> float | None:
        levels = []
        for light in room.enabled_lights:
            level = expected_level_at(light.id, now, self.state, self.volatile, shadow=self.config.shadow)
            last = self.state.last_level_cmds.get(light.id)
            report = self.volatile.latest_reports.get(light.id)
            if not has_table and (
                level > 0 or (last is not None and last.fade_end > now)
                or report is None or report.level is None or report.ramp_left_ms
                or report.target not in (None, 0)
            ):
                return None
            levels.append(level)
        return sum(levels) / len(levels) if levels else 0.0

    def _reconcile_room(
        self, room: RoomConfig, now: datetime, commands: list[Command], *,
        occupancy_known: bool = True, effectively_home: bool = False,
    ) -> None:
        if not self.volatile.pending_reconcile:
            return
        for lt in room.enabled_lights:
            if lt.id not in self.volatile.pending_reconcile:
                continue
            if reconcile_light(
                lt, now, self.config, self.state, self.volatile,
                first_start=lt.id in self._first_start_lights, occupancy_known=occupancy_known,
                effectively_home=effectively_home,
            ):
                self._emit(commands, lt, 0, "vacancy", now)
            if lt.id not in self.volatile.pending_reconcile:
                self._first_start_lights.discard(lt.id)
        if all(lt.id not in self._first_start_lights for lt in room.enabled_lights):
            self._first_start_rooms.discard(room.id)

    def _step_sensor_room(
        self,
        room: RoomConfig,
        now: datetime,
        current_levels: dict[int, int],
        commands: list[Command],
        awaiting_reread: bool,
        reread: bool,
    ) -> None:
        rs = self.state.rooms[room.id]
        profile = self.config.profiles[room.profile]
        first_room = room.id in self._first_start_rooms
        lit_at_takeover = reread and first_room and any(
            current_levels[light.id] > 0 for light in room.enabled_lights
        )
        robot_lux = None
        if room.robot is not None and rs.occupancy == "vacant" and rs.robot_present:
            table = room.robot.own_light
            lux = self.occupancy.room_lux(room, room.robot.lux_sensor)
            mean = self._lux_level(room, now, bool(table)) if lux is not None else None
            if mean is not None:
                robot_lux = max(0.0, lux - own_light_lux(table, mean))
        occ_events: list[OccupancyEvent] = self.occupancy.step_sensor_room(
            room, now, current_levels, awaiting_reread=awaiting_reread,
            reread=reread and (not first_room or lit_at_takeover), robot_lux=robot_lux,
        )

        if awaiting_reread:
            return

        signal, _ = self.occupancy.room_sensor_signals(room, now)
        known_occupancy = signal is False or (signal is True and rs.occupancy != "vacant")
        self._reconcile_room(room, now, commands, occupancy_known=known_occupancy)

        fac, _, _ = self.daylight.factor(room.id, now)
        commanded_lights: set[int] = set()
        if (
            room.id in self._automation_walk_in and not self._reconcile_next_snapshot
            and all(lt.id not in self.volatile.pending_reconcile for lt in room.enabled_lights)
        ):
            self._automation_walk_in.discard(room.id)
            if rs.occupancy == "people" and all(
                current_levels[lt.id] == 0 and lt.id not in self.state.overrides
                and lt.id in self.volatile.latest_reports and self.volatile.latest_reports[lt.id].level == 0
                for lt in room.enabled_lights
            ):
                occ_events.append(OccupancyEvent(room.id, "vacant", "people", "automation_on"))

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
                                if tgt_lvl >= current_levels.get(lt.id, 0) and self._emit(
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
                            if tgt_lvl > current_levels.get(lt.id, 0):
                                if self._emit(
                                    commands,
                                    lt,
                                    tgt_lvl,
                                    "grace_restore",
                                    now,
                                ):
                                    commanded_lights.add(lt.id)
                elif not lit_at_takeover or oev.reason == "automation_on":
                    # Walk-in (priority lane, immediate)
                    rs.snapshot = None
                    walk_in_factor, _, _ = self.daylight.factor(room.id, now, walk_in=True)
                    for lt in room.enabled_lights:
                        if lt.id in self.state.overrides:
                            continue
                        tgt = desired(
                            lt,
                            now,
                            self.config,
                            "people",
                            daylight_factor=walk_in_factor,
                            is_light_on=(current_levels.get(lt.id, 0) > 0),
                            walk_in_level=rs.walk_in_level,
                        )
                        if tgt.level > current_levels.get(lt.id, 0):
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
                session = self._sensor_wake_session(
                    room, now, now.astimezone(self.config.location.tz),
                    self.occupancy.effectively_home(),
                )
                for lt in room.enabled_lights:
                    self.volatile.unadopted_lights.discard(lt.id)
                    self.volatile.startup_off_lights.discard(lt.id)
                    curr = self.sender.current_known_level(lt.id)
                    if session is not None:
                        # Wake session open: vacancy settles at the wake level, not off.
                        tgt = min(
                            wake_desired_level(room, now, session[0], self.config),
                            lt.max_level, profile.max_level,
                        )
                        if curr > tgt and self._emit(commands, lt, tgt, trans, now):
                            commanded_lights.add(lt.id)
                    elif curr > 0:
                        if self._emit(commands, lt, 0, trans, now):
                            commanded_lights.add(lt.id)

        # A new sensor entry is current evidence. Steady-state commands wait
        # while the switch-on check still needs to reconcile earlier reports.
        if room.id in self._automation_walk_in and self._reconcile_next_snapshot and self._has_snapshot:
            return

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
                    if tgt.level == 0:
                        self.volatile.startup_off_lights.discard(lt.id)
                    allow_on = (
                        not profile.daylight
                        or not self.daylight.in_daylight_window(now)
                        or on_from_off_ready
                    )
                    if (
                        tgt.level > 0 and allow_on and not rs.degraded
                        and lt.id not in self.volatile.pending_re_on
                        and lt.id not in self.volatile.startup_off_lights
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
                        self.daylight.rooms[room.id].restart_warmup and self.daylight.in_daylight_window(now)
                    )
                    if abs(tgt.level - curr) >= 1 and (
                        last_dt is None or (now - last_dt) >= DRIFT_INTERVAL
                    ) and (not warming_up or tgt.level > curr):
                        step_lvl = next_drift_level(curr, tgt.level)
                        if step_lvl != curr:
                            self._emit(commands, lt, step_lvl, "drift", now)
                    if (kelvin := self._desired_colour(lt, now)) is not None:
                        commands.extend(self.sender.send_colour_drift(lt, kelvin, now))

    def _sensor_wake_session(
        self, room: RoomConfig, now: datetime, local_now: datetime, eff_home: bool,
    ) -> tuple[datetime, datetime] | None:
        """(ramp start, wake time) while a sensor-room wake session is open (spec 8.3 v8)."""
        if room.wake is None or room.source != "sensor" or not eff_home:
            return None
        _, start, _ = self.occupancy.wake_window(room, now)
        if start is None:
            return None
        rs = self.state.rooms[room.id]
        today = local_now.date().isoformat()
        wake_dt = start + room.wake.ramp
        if rs.wake_ended_day == today or now < start:
            return None
        if rs.wake_session_day != today:
            if now >= wake_dt + WAKE_LATE_START:
                return None
            rs.wake_session_day = today
        return start, wake_dt

    def _step_sensor_wake(
        self, room: RoomConfig, now: datetime, local_now: datetime,
        commands: list[Command], eff_home: bool,
    ) -> None:
        assert room.wake is not None
        rs = self.state.rooms[room.id]
        today = local_now.date().isoformat()
        vacant = rs.occupancy == "vacant"

        if rs.wake_early_end_start is not None:
            fade_start = rs.wake_early_end_start
            if not vacant or now >= fade_start + WAKE_FADE:
                rs.wake_early_end_start = None
                rs.wake_early_end_level = None
            else:
                self._send_room_fade(room, now, "wake", fade_start, fade_start + WAKE_FADE, commands)
            return

        session = self._sensor_wake_session(room, now, local_now, eff_home)
        if session is None:
            rs.wake_quiet_since = None
            if not eff_home and rs.wake_session_day == today and rs.wake_ended_day != today:
                # Away ends the session (spec 8.3): early-end fade if the room is quiet and lit.
                self._end_sensor_wake(room, now, now, today, commands)
            return

        start, wake_dt = session
        if now >= wake_dt and vacant:
            if rs.wake_quiet_since is None:
                rs.wake_quiet_since = max(wake_dt, rs.since) if rs.since is not None else wake_dt
            expiry = rs.wake_quiet_since + WAKE_QUIET
            if now >= expiry:
                clear_room_overrides(room, self.state)
                self._end_sensor_wake(room, now, expiry, today, commands)
                return
        else:
            rs.wake_quiet_since = None

        if vacant:
            for lt in room.enabled_lights:
                if lt.id in self.state.overrides:
                    continue
                step = self.sender.wake_target(lt, now, start, room.wake.ramp, room.wake.level)
                if step is not None:
                    level, ms = step
                    self._emit(commands, lt, level, "wake", now, explicit_fade_ms=ms)

    def _end_sensor_wake(
        self, room: RoomConfig, now: datetime, fade_start: datetime, today: str,
        commands: list[Command],
    ) -> None:
        rs = self.state.rooms[room.id]
        rs.wake_ended_day = today
        rs.wake_quiet_since = None
        if rs.occupancy != "vacant":
            return
        curr = max((self.sender.current_known_level(lt.id) for lt in room.enabled_lights), default=0)
        if curr > 0:
            rs.wake_early_end_start = fade_start
            rs.wake_early_end_level = curr
            self._send_room_fade(room, now, "wake", fade_start, fade_start + WAKE_FADE, commands)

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
            for lt in room.enabled_lights:
                ov = self.state.overrides.get(lt.id)
                if ov is None or ov.kind != "end_fade_raise" or ov.end_time is None or now < ov.end_time:
                    continue
                last = self.state.last_level_cmds.get(lt.id)
                if last is not None and last.sent_time >= ov.end_time and last.target == 0 and now >= last.fade_end:
                    report = self.volatile.latest_reports.get(lt.id)
                    if report is not None and report.level == 0:
                        del self.state.overrides[lt.id]
                    continue
                end = ov.end_time + profile.end_fade
                if now < end:
                    self._send_light_fade(lt, now, "hours_end", ov.end_time, end, commands)

            window = end_fade_window(room, now, self.config)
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
            self._send_light_fade(lt, now, transition, start, end, commands)

    def _send_light_fade(
        self, light: LightConfig, now: datetime, transition: str,
        start: datetime, end: datetime, commands: list[Command],
    ) -> None:
        step = self.sender.stepped_target(light, 0, transition, now, start, end)
        if step is None:
            return
        level, ms = step
        last = self.state.last_level_cmds.get(light.id)
        baseline = None
        if transition == "hours_end":
            if last is not None and last.transition_type == transition and last.sent_time >= start:
                baseline = last.fade_plan_start_level
            if baseline is None:
                baseline = expected_level_at(light.id, now, self.state, self.volatile, shadow=self.config.shadow)
        self._emit(commands, light, level, transition, now, explicit_fade_ms=ms, fade_plan_start_level=baseline)
