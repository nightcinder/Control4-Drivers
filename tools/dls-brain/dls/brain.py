"""Top-level DLS 2 decision brain: step(now, events) -> commands."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
import logging
from pathlib import Path
from typing import Union

from dls.config import HouseConfig, LightConfig, RoomConfig, SceneConfig
from dls.curtains import (
    CurtainAutomationEvent,
    CurtainCommand,
    CurtainModule,
    CurtainRefusedEvent,
    CurtainReportEvent,
    CurtainSentEvent,
)
from dls.curve import resolve_time_expr, round_half_up
from dls.daylight import DaylightTracker, own_light_lux
from dls.feedback import (
    LUTRON_TOL,
    active_scene,
    apply_hand_change,
    command_explains,
    close_expired_scene_windows,
    handle_light_report,
    handle_scene_event,
    adopt_lifx_timeouts,
    cancel_pending,
    matches_kelvin,
    matches_target,
    note_light_on,
    note_seen_off,
    queue_snapshot,
    raise_has_ended,
    reconcile_light,
    reported_target,
    resolve_holds_after_gap,
    returned_from_hold,
    within_periodic_fade,
)
from dls.model import away_lamp_active, desired, desired_cct
from dls.occupancy import OccupancyEvent, OccupancyManager, OccupancyTransition, _is_hand_off
from dls.override import (
    end_fade_window,
    night_glide_target,
    record_override,
    snapshot_valid,
    take_vacancy_snapshot,
)
from dls.presence_core import GRACE_S
from dls.sender import (
    CONFIRM_TIMEOUT,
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
from dls.wake import (
    WAKE_FADE,
    WakeAlarmStatus,
    apply_alarm_report,
    latch_fired_alarm,
    made_in_wake,
    wake_alarm_status,
    wake_hold_end,
    wake_time,
    wake_withdrawn,
)

LOGGER = logging.getLogger(__name__)
SAVE_INTERVAL = timedelta(minutes=1)
# How long a light may stay unread before DLS stops waiting for it and says so (spec 9.3).
UNREAD_LIMIT = timedelta(minutes=2)
RADIATION_TO_LUX = 110.0  # outdoor lux per W/m2 of shortwave radiation (spec 7.4)


@dataclass(frozen=True)
class SensorEvent:
    """New values from a sensor. A None field carries no news (unknown values use SensorUnknownEvent)."""

    sensor_id: str
    occupancy: bool | None = None
    pir: bool | None = None
    lux: float | None = None


@dataclass(frozen=True)
class SensorLostEvent:
    """The sensor's link is down (presence core: link_down)."""

    sensor_id: str


@dataclass(frozen=True)
class SensorLinkEvent:
    """The sensor's link came up. `entities` are the declared fields ("pir", "occupancy") the device has,
    None while the inventory is still to come. Every connect starts a fresh baseline: the first value of each
    entity after it is never an on-edge (spec 4.1, 4.3)."""

    sensor_id: str
    up: bool = True
    entities: frozenset[str] | None = None


@dataclass(frozen=True)
class SensorUnknownEvent:
    """Declared fields ("pir", "occupancy", "lux") read unknown (`missing_state`)."""

    sensor_id: str
    fields: tuple[str, ...] = ()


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
    """The `/arrival` endpoint: forces household Home for 15 min (OR9, amended 2026-12-25).

    When `only_when_away` is True (garage signals), it forces Home only when the
    debounced house state (`house.home`) is False just before this step.
    """

    only_when_away: bool = False
    reason: str = ""
    request_id: str = ""


@dataclass(frozen=True)
class ArrivalOutcome:
    """Result of one `ArrivalTriggerEvent` evaluated by the brain."""

    time: datetime
    forced: bool
    only_when_away: bool
    reason: str
    outcome: str
    why: str
    request_id: str = ""


@dataclass(frozen=True)
class PhoneAlarmEvent:
    """The `/alarm` endpoint: the phone's next alarm (None: none set), the app that owns it, and when the phone made
    the report. Instants are aware."""

    alarm_at: datetime | None
    package: str | None
    reported_at: datetime


@dataclass(frozen=True)
class OutdoorEstimateEvent:
    """An Open-Meteo reading (spec 7.4). Radiation values are W/m2; `measured_at` is aware."""

    measured_at: datetime
    shortwave_radiation: float
    direct_radiation: float = 0.0
    diffuse_radiation: float = 0.0
    direct_normal_irradiance: float = 0.0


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
class VacationPatternEvent:
    """The actuator's Vacation Pattern switch (`V <on|off>`, spec 7.7, 7.8). Absent: Off."""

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
    SensorLinkEvent,
    SensorUnknownEvent,
    RangeEvent,
    PhoneEvent,
    ArrivalTriggerEvent,
    PhoneAlarmEvent,
    OutdoorEstimateEvent,
    RobotEvent,
    LightReportEvent,
    SceneEvent,
    AutomationEvent,
    VacationPatternEvent,
    LinkDownEvent,
    AckEvent,
    SnapEvent,
    CurtainAutomationEvent,
    CurtainRefusedEvent,
    CurtainReportEvent,
    CurtainSentEvent,
]


@dataclass(frozen=True)
class WriterEntry:
    time: datetime
    light_id: int
    level: int | None
    src: str
    would: int | None = None
    level_change: tuple[int, int] | None = None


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
            # Shadow keeps no state file; the runtime hands its in-memory state to a rebuilt brain (OR16).
            self.state = state if state is not None else PersistedState()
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

        owned_rooms = {rid for rid, room in config.rooms.items() if room.enabled}  # one whole-house switch (7.9)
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
        self.arrival_outcomes: list[ArrivalOutcome] = []
        self._unknown_writes: set[int] = set()
        self.snapshot_requested = False
        self._automation_walk_in: set[str] = set()
        self._has_snapshot = False
        self._reconcile_next_snapshot = False
        self._started_at: datetime | None = restarted_at
        self._started_rooms: set[str] = set()
        # Lights still owed the vacancy fade of a room that started unlit, or emptied while the link/Automation was off.
        self._unlit_at_start: set[int] = set()
        # Vacancy fades dropped while a sensor room was in fallback (kept separate from `_unlit_at_start` so
        # `_judge_late_reads` still drops start-up marks for fallback rooms).
        self._owed_vacancy_fades: set[int] = set()
        # Sensor-room wake (spec 7.3, OR21): rooms the wake drove while `people` this session, and rooms that just
        # started (or returned from fallback) whose live presence is checked once against an open session.
        self._wake_people: set[str] = set()
        self._wake_check_rooms: set[str] = set()
        self.sensor_rooms = tuple(rid for rid, room in config.rooms.items() if rid in owned_rooms and room.source == "sensor")
        self.assumed_rooms = tuple(rid for rid, room in config.rooms.items() if rid in owned_rooms and room.source == "assumed")
        self.daylight_rooms = tuple(
            rid for rid in config.rooms if rid in owned_rooms and config.rooms[rid].daylight is not None
            and config.profiles[config.rooms[rid].profile].daylight
        )
        self.state.prune_unowned(owned_rooms, owned_lights)
        # Saved timers a restart carries on (OR16, spec 4.3): the running off delay and the fallback mode of each
        # sensor room. None when there is no restart or the state could not be read (the v4.2 start).
        self._saved_clearing: dict[str, tuple[datetime, timedelta]] = {}
        self._saved_fallback: set[str] = set()
        if restarted_at is not None and self._state_read_alert is None:
            for rid in owned_rooms:
                rs = self.state.rooms.get(rid)
                if rs is None or config.rooms[rid].source != "sensor":
                    continue
                if rs.occupancy == "clearing" and rs.since is not None and rs.clearing_delay is not None:
                    self._saved_clearing[rid] = (rs.since, rs.clearing_delay)
                if rs.fallback_since is not None:
                    self._saved_fallback.add(rid)
        for rid in owned_rooms:
            self.state.rooms.setdefault(rid, RoomPersistedState())

        self.volatile = VolatileState()
        self._restarted = restarted_at is not None
        for lid, cmd in self.state.last_level_cmds.items():
            self.volatile.drift_ticks[lid] = cmd.sent_time
        for lid, ccmd in self.state.last_colour_cmds.items():
            self.volatile.colour_drift_ticks[lid] = ccmd.sent_time
        if restarted_at is not None:
            self.volatile.rooms_awaiting_sensor_reread = {
                rid for rid in self.sensor_rooms
            }

        self.curtains = CurtainModule(config, self.state, next_seq=self._next_curtain_seq)
        self.daylight = DaylightTracker(config, self.state)
        if restarted_at is not None:
            for rid in self.daylight_rooms:
                self.daylight.prune(rid, restarted_at)
                room_daylight = self.daylight.rooms[rid]
                room_daylight.restart_warmup = len(room_daylight.samples) < 3
        self.occupancy = OccupancyManager(config, self.state)
        self.occupancy.kept_holds = self.volatile.kept_holds
        self.volatile.cannot_say_empty = self.occupancy.cannot_say_empty
        self.occupancy.core.expect_fallback(self._saved_fallback)
        self.sender = Sender(config, self.state, self.volatile)
        self._last_saved_snapshot: dict | None = None
        self._last_save_check: datetime | None = None
        self._last_save_marks: tuple | None = None

    def _save_marks(self) -> tuple:
        """What forces an immediate save (spec 4.3 v4.4): each room's occupancy, its start and fallback mode, and
        every hold. A change of any of them is written at once, not at the next once-a-minute save."""
        rooms = tuple(
            (rid, rs.occupancy, rs.since, rs.clearing_delay, rs.fallback_since, rs.wake_session_day,
             rs.wake_ended_day, rs.wake_early_end_start, rs.wake_drove, tuple(rs.wake_cleared_holds),
             tuple(rs.snapshot.overrides) if rs.snapshot is not None else (),
             tuple(rs.snapshot.levels.items()) if rs.snapshot is not None else (),
             tuple(rs.snapshot.seen_off) if rs.snapshot is not None else ())
            for rid, rs in sorted(self.state.rooms.items())
        )
        holds = tuple(sorted(
            (lid, ov.kind, ov.set_time, ov.level, str(ov.left_at)) for lid, ov in self.state.overrides.items()
        ))
        house = self.state.house
        alarm = (house.alarm_at, house.alarm_reported_at, house.alarm_ever_reported, house.alarm_fired_at)
        last_on_wake = tuple(sorted(self.state.last_on_wake_day.items()))
        return rooms, holds, alarm, last_on_wake

    def _note_seen_off(self, report: LightReport, now: datetime) -> None:
        if report.light_id in self.watched_lights:
            note_seen_off(self.config.lights_by_id[report.light_id], report, now, self.config, self.state)

    def wake_alarm_status(self, now: datetime) -> WakeAlarmStatus:
        return wake_alarm_status(now, self.config, self.state)

    def _next_curtain_seq(self) -> int:
        self.volatile.cmd_seq += 1
        return self.volatile.cmd_seq

    def _curtain_gate(self) -> bool:
        """Curtains are commanded only while the main Automation switch and Curtain Automation are both On. Shadow
        runs the module regardless: it sends nothing and only logs the would-be commands (OR19)."""
        return self.config.shadow or (self.volatile.automation_enabled and self.curtains.switch)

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
        alerts = [alert for alert in (self._state_read_alert, self._state_write_alert) if alert is not None]
        alerts.extend(sorted(self.occupancy.alerts))
        alerts.extend(self.sender.alerts)  # "<light name> not readable" / "not responding" / "refused" (spec 7.10)
        away = not self.occupancy.effectively_home()
        for lid in sorted(self._unknown_writes - self.volatile.not_readable):
            room = self.config.rooms[self.config.lights_by_id[lid].room_id]
            if away or (room.source == "sensor" and self.state.rooms[room.id].occupancy == "vacant"):
                alerts.append(f"{self.config.light_name(lid)} unknown writer")
        return alerts

    @property
    def occupancy_events(self) -> list[OccupancyEvent]:
        """Published occupancy records: core edges, state changes and hold-reason changes (append-only;
        the runtime drains it after logging)."""
        return self.occupancy.occupancy_events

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
        level_change = None
        if (
            src == "unknown"
            and not level_ours
            and previous is not None
            and report.reported_at >= previous.reported_at
            and previous_level is not None
            and level is not None
            and level != previous_level
        ):
            level_change = (previous_level, level)
        self.writer_log.append(WriterEntry(now, lid, report.level, src, would, level_change))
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

        arrival_events: list[ArrivalTriggerEvent] = []
        scene_commands: list[tuple[int, int]] = []
        for ev in events:
            if isinstance(ev, AutomationEvent):
                if ev.enabled and not self.volatile.automation_enabled:
                    self.snapshot_requested = True
                    self._reconcile_next_snapshot = True
                    self._automation_walk_in.update(self.sensor_rooms)
                elif not ev.enabled:
                    self._automation_off()
                    self.curtains.drop_queue(now, reason="automation_off")
                    commands.clear()
                    scene_commands.clear()
                self.volatile.automation_enabled = ev.enabled
            elif isinstance(ev, LinkDownEvent):
                # Vacation Pattern belongs to one actuator session (spec 7.8): the next session's `V` line sets it
                # again, and a session with none leaves it Off.
                self.state.house.vacation_pattern = False
                self._automation_off()
                self.curtains.link_down(now)
                self.volatile.latest_commands.clear()
                self.volatile.pending_reconcile.clear()
                self.volatile.unread_since.clear()
                self._reconcile_next_snapshot = True
                commands.clear()
                scene_commands.clear()
            elif isinstance(ev, AckEvent):
                if self.curtains.owns(ev.seq):
                    # Curtain commands share the light sequence counter (spec 7.7).
                    if ev.ok:
                        self.curtains.sent(ev.seq, now)
                    else:
                        self.curtains.refused(ev.seq, ev.reason, now)
                elif not ev.ok and ev.reason is not None:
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
                arrival_events.append(ev)
            elif isinstance(ev, PhoneAlarmEvent):
                apply_alarm_report(
                    self.state.house, ev.alarm_at, ev.package, ev.reported_at, now, self.config,
                )
            elif isinstance(ev, RobotEvent):
                rs = self.state.rooms.get(ev.room_id)
                if rs is not None and ev.active != rs.robot_present:
                    rs.robot_present = ev.active
                    rs.robot_since = now
                    if ev.active and rs.occupancy in ("people", "clearing"):
                        rs.robot_dark_latch = True
            elif isinstance(ev, OutdoorEstimateEvent):
                self.daylight.update_estimate(ev.measured_at, ev.shortwave_radiation * RADIATION_TO_LUX)
                self.curtains.update_weather(ev.measured_at, ev.direct_normal_irradiance)
            elif isinstance(ev, VacationPatternEvent):
                self.state.house.vacation_pattern = bool(ev.enabled)
            elif isinstance(ev, CurtainAutomationEvent):
                self.curtains.set_switch(ev.enabled, now)
            elif isinstance(ev, CurtainReportEvent):
                self.curtains.report(ev.curtain, ev.level, now, gate_open=self._curtain_gate())
            elif isinstance(ev, CurtainSentEvent):
                self.curtains.sent(ev.seq, now)
            elif isinstance(ev, CurtainRefusedEvent):
                self.curtains.refused(ev.seq, ev.reason, now)
            elif isinstance(ev, (SensorEvent, SensorLostEvent, SensorLinkEvent, SensorUnknownEvent)):
                if ev.sensor_id not in self.occupancy.sensor_readings:
                    continue
                lux_lost = isinstance(ev, SensorLostEvent) or (
                    isinstance(ev, SensorUnknownEvent) and "lux" in ev.fields
                )
                if lux_lost:
                    for rid in self.daylight_rooms:
                        if ev.sensor_id in self.config.rooms[rid].sensors:
                            self.daylight.lose_sensor(rid)
                if isinstance(ev, SensorLostEvent):
                    self.occupancy.link(ev.sensor_id, False, now)
                elif isinstance(ev, SensorLinkEvent):
                    self.occupancy.link(ev.sensor_id, ev.up, now, ev.entities)
                elif isinstance(ev, SensorUnknownEvent):
                    self.occupancy.sensor_unknown(ev.sensor_id, now, tuple(ev.fields))
                else:
                    self.occupancy.update_sensor(
                        ev.sensor_id, now, occupancy=ev.occupancy, pir=ev.pir, lux=ev.lux,
                    )
            elif isinstance(ev, RangeEvent):
                if ev.light_id in self.watched_lights and 0 < ev.min_k <= ev.max_k:
                    self.volatile.kelvin_ranges[ev.light_id] = (ev.min_k, ev.max_k)
            elif isinstance(ev, LightReportEvent):
                self._log_writer(ev.report, now)
                self._note_hand_in_wait(ev.report)
                if (not self._has_snapshot or self._reconcile_next_snapshot) and (
                    ev.report.light_id not in self.state.last_level_cmds
                ):
                    # WATCH feedback before the reconcile SNAP, for a light with no saved command, is not a hand:
                    # the SNAP that follows carries its level and the reconcile decides on it (spec 4.3).
                    previous = self.volatile.latest_reports.get(ev.report.light_id)
                    if ev.report.light_id in self.watched_lights and (
                        previous is None or ev.report.reported_at >= previous.reported_at
                    ):
                        self.volatile.latest_reports[ev.report.light_id] = ev.report
                        note_light_on(ev.report, now, self.config, self.state)
                        self._note_seen_off(ev.report, now)
                        lvl = reported_target(ev.report)
                        if lvl is not None and lvl > 0:
                            self.volatile.judged_off.discard(ev.report.light_id)
                else:
                    handle_light_report(
                        ev.report, now, self.config, self.state, self.volatile,
                        before_snapshot=not self._has_snapshot or self._reconcile_next_snapshot,
                    )
            elif isinstance(ev, SceneEvent):
                scene = self.config.scenes.get(ev.room_key, {}).get(ev.scene_name)
                if scene:
                    self._note_scene_in_wait(scene, now)
                levels = handle_scene_event(
                    ev.room_key, ev.scene_name, now, self.config, self.state, self.volatile,
                )
                if self.volatile.automation_enabled or self.config.shadow:
                    scene_commands.extend(levels)
            elif isinstance(ev, SnapEvent):
                if ev.reconcile or self._reconcile_next_snapshot:
                    self.curtains.link_up()
                    self.snapshot_requested = False
                    self._has_snapshot = True
                    self._reconcile_next_snapshot = False
                    for rid in self.volatile.rooms_awaiting_lights:
                        # The unread-light limit counts link-up time with a snapshot (spec 9.3): a wait that was
                        # open through a link drop or an Automation off starts again here.
                        self.volatile.unread_limit_from[rid] = now
                    reported_ids = {report.light_id for report in ev.reports}
                    for rid in tuple(self._automation_walk_in):
                        if any(lt.id not in reported_ids for lt in self.config.rooms[rid].lights):
                            self._automation_walk_in.discard(rid)
                    for report in ev.reports:
                        self._log_writer(report, now)
                        previous = self.volatile.latest_reports.get(report.light_id)
                        if previous is None or report.reported_at >= previous.reported_at:
                            note_light_on(report, now, self.config, self.state)
                    queue_snapshot(ev.reports, self.volatile, self.watched_lights)
                    for report in ev.reports:
                        self._note_seen_off(report, now)  # a later read can replace this one before it is judged
                    if now - self._started_at < timedelta(seconds=30):
                        self.volatile.rooms_awaiting_sensor_reread.update(
                            rid for rid in self.sensor_rooms if rid in self._first_start_rooms
                        )
                else:
                    for report in ev.reports:
                        self._log_writer(report, now, periodic=True)
                        self._note_hand_in_wait(report, periodic=True)
                        handle_light_report(report, now, self.config, self.state, self.volatile, periodic=True)

        latch_fired_alarm(self.state.house, now, self.config)
        self.occupancy.tick(now, grace=False)  # rooms start before a grace that ran out in a long gap
        for rid in sorted(self.volatile.rooms_awaiting_sensor_reread):
            if self.occupancy.core.room_ready(rid):
                self.volatile.rooms_awaiting_sensor_reread.discard(rid)
        self._start_rooms(now, commands)
        self.occupancy.tick(now)

        for lid, level in scene_commands:
            self._emit(commands, self.config.lights_by_id[lid], level, "scene", now)

        adopt_lifx_timeouts(now, self.config, self.state, self.volatile)
        close_expired_scene_windows(now, self.config, self.state, self.volatile)
        for lid, hold in list(self.state.colour_holds.items()):
            if now >= hold.end_time:
                del self.state.colour_holds[lid]
        self._sample_daylight(now)

        self._track_unread(now)
        current_levels = self._current_levels()
        self._return_lapsed_raises()
        self._judge_late_reads(now)
        self._return_lights(now, commands)
        fallback_rooms: list = []
        for rid in self.sensor_rooms:
            self._step_sensor_room(
                self.config.rooms[rid], now, current_levels, commands, deferred_fallback=fallback_rooms,
            )

        old_eff = self.occupancy.effectively_home()
        house_was_home = self.state.house.home
        was_debouncing = self.state.house.away_since is not None
        was_forced = (
            self.state.house.forced_home_until is not None
            and now < self.state.house.forced_home_until
        )
        any_unconditional = any(not ev.only_when_away for ev in arrival_events)
        any_garage = any(ev.only_when_away for ev in arrival_events)
        arrival_trigger = any_unconditional or (any_garage and not house_was_home)
        home_entered, home_exited, house_events = self.occupancy.update_house_presence(
            now, current_levels, arrival_trigger=arrival_trigger,
        )
        # Append outcomes only after update_house_presence succeeds so a raising step never claims a forced Home.
        for ev in arrival_events:
            if not ev.only_when_away:
                self.arrival_outcomes.append(
                    ArrivalOutcome(now, True, False, ev.reason, "forced", "always", ev.request_id)
                )
            elif not house_was_home:
                self.arrival_outcomes.append(
                    ArrivalOutcome(now, True, True, ev.reason, "forced", "house_away", ev.request_id)
                )
            else:
                why = (
                    "away_debounce"
                    if was_debouncing
                    else ("already_forced_home" if was_forced else "house_home")
                )
                self.arrival_outcomes.append(
                    ArrivalOutcome(now, False, True, ev.reason, "ignored", why, ev.request_id)
                )
        new_eff = self.occupancy.effectively_home()
        # A room in fallback runs the assumed-room rules, so it sees this tick's Home/Away edge (spec 4.4).
        for step_deferred in fallback_rooms:
            step_deferred()
        for aev in house_events:
            room = self.config.rooms[aev.room_id]
            fac, _, _ = self.daylight.factor(room.id, now)
            for lt in room.lights:
                tgt = desired(
                    lt, now, self.config, "people", daylight_factor=fac,
                    is_light_on=current_levels.get(lt.id, 0) > 0,
                )
                if tgt.level > 0:
                    self._emit(commands, lt, tgt.level, "arrival", now)

        for rid in self.sensor_rooms:
            room = self.config.rooms[rid]
            if (
                room.wake is not None and rid in self._started_rooms
                and self.occupancy.room_mode(room) == "sensor"
            ):
                self._step_sensor_wake(room, now, local_now, commands, new_eff)

        for rid in self.assumed_rooms:
            room = self.config.rooms[rid]
            self._reconcile_room(room, now, commands, effectively_home=new_eff)
            self._end_run_out_raises(room, now)
            self._step_assumed_room(
                room, now, local_now, current_levels, commands,
                home_changed=home_entered or home_exited or old_eff != new_eff,
                eff_home=new_eff,
            )

        commands.extend(self.sender.process_confirm_timeouts(now))

        curtain_commands = self.curtains.step(now, gate_open=self._curtain_gate())
        marks = self._save_marks()
        changed, self._last_save_marks = marks != self._last_save_marks, marks
        if self.state_path is not None and (
            self._last_save_check is None or now - self._last_save_check >= SAVE_INTERVAL
            or self.curtains.dirty or changed
        ):
            self.save()
            self._last_save_check = now
        self.curtains.dirty = False

        if self.config.shadow:
            self.shadow_log.extend(commands)
            if LOGGER.isEnabledFor(logging.DEBUG):
                for command in commands:
                    room_id = self.config.lights_by_id[command.light_id].room_id
                    report = self.volatile.latest_reports.get(command.light_id)
                    LOGGER.debug("Shadow %s %s actual=%s command=%s", room_id,
                                 self.state.rooms[room_id].occupancy, report.level if report else None, command)
            return []
        return [*commands, *curtain_commands]

    def _sample_daylight(self, now: datetime) -> None:
        if not self.daylight_rooms or not self.daylight.in_daylight_window(now):
            return
        for rid in self.daylight_rooms:
            room = self.config.rooms[rid]
            dl = room.daylight
            assert dl is not None
            mean = self._lux_level(room, now, bool(dl.own_light))
            self.daylight.set_obscured(rid, now, mean is None)
            lux = self.occupancy.room_lux(room)
            if mean is not None and lux is not None and self.daylight.sample_due(rid, now):
                self.daylight.record_lux(rid, now, lux, mean)
                if self.config.shadow and LOGGER.isEnabledFor(logging.DEBUG):
                    LOGGER.debug("Shadow %s daylight=%s", rid, self.daylight.factor(rid, now))

    def _lux_level(self, room: RoomConfig, now: datetime, has_table: bool) -> float | None:
        levels = []
        for light in room.lights:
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
        for lt in room.lights:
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
        if all(lt.id not in self._first_start_lights for lt in room.lights):
            self._first_start_rooms.discard(room.id)

    def _unread(self, light_id: int) -> bool:
        report = self.volatile.latest_reports.get(light_id)
        return report is None or report.level is None

    def _has_unread(self, room: RoomConfig) -> bool:
        return any(self._unread(lt.id) for lt in room.lights)

    def _track_unread(self, now: datetime) -> None:
        """Name a light that stays unread while the link is up and a snapshot has arrived (spec 9.3)."""
        if not self._has_snapshot or self._reconcile_next_snapshot:
            return
        for room in self.config.rooms.values():
            if not room.enabled:
                continue
            for lt in room.lights:
                if not self._unread(lt.id):
                    self.volatile.unread_since.pop(lt.id, None)
                    self.volatile.not_readable.discard(lt.id)
                elif now - self.volatile.unread_since.setdefault(lt.id, now) >= UNREAD_LIMIT:
                    self.volatile.not_readable.add(lt.id)

    def _return_lapsed_raises(self) -> None:
        """A light read after its raise ended unread falls back into line as one back from offline (OR11)."""
        for lid in sorted(self.state.lapsed_raises):
            if not self._unread(lid):
                self.state.lapsed_raises.discard(lid)
                self.volatile.pending_reconcile.discard(lid)
                self.volatile.returned_lights.add(lid)

    def _read_on(self, room: RoomConfig, levels: dict[int, int]) -> bool:
        """Some light of the room has been read and is on. An unread light never counts, nor does one that a hand or a
        scene lit while the room waited (9.3)."""
        return any(
            levels.get(lt.id, 0) > 0 and not self._unread(lt.id) and lt.id not in self.volatile.lit_in_wait
            for lt in room.lights
        )

    def _start_depends_on_unread(self, room: RoomConfig, now: datetime) -> bool:
        """For a room with no read light on: whether it is lit and keeps its holds depends on a light not read yet.
        It waits while the sensors hold it. A wake session does not wait, nor does a walk-in (a sensor rise)."""
        if not self._has_unread(room):
            return False
        waited = self.volatile.rooms_awaiting_lights.get(room.id)
        if waited is not None and now - self.volatile.unread_limit_from.get(room.id, waited) >= UNREAD_LIMIT:
            return False  # as when the sensor grace ends the wait: the unread light counts as not lit
        core = self.occupancy.core
        down = core.room_down_since(room.id)
        if down is not None and now.timestamp() - down >= GRACE_S:
            return False  # start first: the fallback follows in this step
        if core.rise_pending(room.id) or self._wake_session(room, now, self.occupancy.effectively_home()):
            return False
        return core.holding(room.id)

    def _start_dark_with_unread(
        self, room: RoomConfig, now: datetime, waited: datetime | None,
        commands: list[Command],
    ) -> None:
        """Start a room with no read light on that waited for a light, or still has one unread."""
        holding = self.occupancy.core.holding(room.id)
        since = waited if waited is not None else now
        vacated = waited is not None and not holding
        if vacated:
            take_vacancy_snapshot(room, now, self._current_levels(), self.config, self.state)
        keep = {}
        for lt in room.lights:
            ov = self.state.overrides.get(lt.id)
            if ov is not None and not vacated and (
                ov.set_time >= since  # a hand or a scene during the wait
                or (holding and self._unread(lt.id))  # someone may be there: judged when the light is read
            ):
                keep[lt.id] = (ov, self.state.last_level_cmds.get(lt.id))
        self.occupancy.start_room(room, False, now)
        walked_in = self.occupancy.core.is_lit(room.id)
        if walked_in:
            # Settle the dark room first, so that the sensor rise is a walk-in into it: only hand-off holds stay.
            for lt in room.lights:
                ov = self.state.overrides.get(lt.id)
                if ov is not None and not _is_hand_off(ov):
                    del self.state.overrides[lt.id]
                    self.state.last_level_cmds.pop(lt.id, None)
        for lid, (ov, last) in keep.items():
            self.state.overrides[lid] = ov
            if last is not None:
                self.state.last_level_cmds[lid] = last
        if vacated:
            lights = [lt for lt in room.lights
                      if not self._unread(lt.id) and self.sender.current_known_level(lt.id) > 0]
            self._vacancy_fade(lights, now, commands)  # lit by a hand in the wait
        if walked_in:
            rs = self.state.rooms[room.id]
            rs.occupancy, rs.since, rs.walk_in_level = "vacant", now, None
            self._reconcile_room(room, now, commands)  # its lights are read as off, not switched off under a person

    def _start_rooms(self, now: datetime, commands: list[Command]) -> None:
        """Start each sensor room from the real light levels and sensor presence once its snapshot and sensors
        have reported (spec 4.3). Nothing saved says a room is lit: an unread light is not lit, and a room whose
        start depends on one waits (9.3)."""
        if not self._has_snapshot or self._reconcile_next_snapshot:
            return
        levels = self._current_levels()
        for rid in self.sensor_rooms:
            if rid in self._started_rooms or rid in self.volatile.rooms_awaiting_sensor_reread:
                continue
            room = self.config.rooms[rid]
            lights_on = self._read_on(room, levels)
            if not lights_on and self._start_depends_on_unread(room, now):
                if rid not in self.volatile.rooms_awaiting_lights:
                    LOGGER.info("%s start waits for an unread light", rid)
                    self.volatile.rooms_awaiting_lights[rid] = now
                continue
            self._start_room(room, lights_on, now, commands)

    def _judge_restart_offs(self, room: RoomConfig, now: datetime) -> None:
        """Judge readable 0 reports against saved on holds and last commands before a dark room start clears
        them (spec 9.3). A room with presence, or whose sensors cannot say, records a hand-off hold; an empty
        room records nothing and marks the light judged off."""
        if self.config.shadow or not self.volatile.pending_reconcile:
            return
        if not self.occupancy.core.holding(room.id) or self.config.profiles[room.profile].hand != "full":
            return  # an empty room, or a `hand: level` one: the reconcile judges the read after the start
        for lt in room.lights:
            lid = lt.id
            if lid not in self.volatile.pending_reconcile or lid in self._first_start_lights:
                continue
            report = self.volatile.latest_reports.get(lid)
            if report is None or reported_target(report) != 0:
                continue
            if not resolve_holds_after_gap(report, now, self.config, self.state, self.volatile):
                # Still to judge: a light with no hold, or with a scene hold above 0 (the room start would drop
                # it). A command newer than the hold that explains the 0 means no hand.
                ov = self.state.overrides.get(lid)
                last = self.state.last_level_cmds.get(lid)
                explained = last is not None and command_explains(report, last)
                if ov is None:
                    if last is None or explained:
                        continue
                elif ov.kind != "scene" or ov.is_off or (explained and last.sent_time > ov.set_time):
                    continue
                if ov is not None or not (
                    lid in self.volatile.judged_off and self.volatile.pending_lifx_second.get(lid) is None
                ):
                    apply_hand_change(
                        lt, 0, now, self.config, self.state, self.volatile, reconciled=True, from_gap=True,
                    )
            self.volatile.pending_reconcile.discard(lid)
            self.volatile.judged_off.add(lid)

    def _start_room(self, room: RoomConfig, lights_on: bool, now: datetime, commands: list[Command]) -> None:
        rid = room.id
        waited = self.volatile.rooms_awaiting_lights.get(rid)
        self._started_rooms.add(rid)
        self._wake_check_rooms.add(rid)
        self.state.rooms[rid].fallback_since = None  # a room starts in sensor mode; the core re-enters fallback
        self._hold_for_scene_in_wait(room, now)
        level_room_off = (
            not lights_on
            and self.config.profiles[room.profile].hand == "level"
            and self.state.rooms[rid].occupancy == "people"
            and self.occupancy.core.present(rid)
            and any(
                lt.id in self.volatile.pending_reconcile
                and (rep := self.volatile.latest_reports.get(lt.id)) is not None
                and reported_target(rep) == 0
                for lt in room.lights
            )
        )
        if level_room_off:
            # `hand: level` with somebody present: a restart that finds the light off keeps the visit; reconcile
            # derives the re-on (spec 9.3, 5).
            lights_on = True
        if not lights_on:
            self._judge_restart_offs(room, now)
        if not lights_on and (waited or self._has_unread(room)):
            self._start_dark_with_unread(room, now, waited, commands)
        else:
            self.occupancy.start_room(room, lights_on, now, self._saved_clearing.get(rid))
        self.volatile.rooms_awaiting_lights.pop(rid, None)
        self.volatile.unread_limit_from.pop(rid, None)
        self.volatile.lit_in_wait.difference_update(lt.id for lt in room.lights)
        self.volatile.dimmed_in_wait.difference_update(lt.id for lt in room.lights)
        if not self.occupancy.core.is_lit(rid) and self.state.rooms[rid].occupancy != "clearing":
            # The lights that are on get the vacancy fade (4.3), and so does one not read yet, once it is read lit
            # with the room not held (see `_judge_late_reads` for a held room).
            self._unlit_at_start.update(lt.id for lt in room.lights if lights_on or self._unread(lt.id))
        rs = self.state.rooms[rid]
        if (
            self._restarted and rs.occupancy == "vacant"
            and not self.occupancy.holds_kept(rid) and not self.occupancy.core.holding(rid)
        ):
            for lt in room.lights:
                report = self.volatile.latest_reports.get(lt.id)
                if lt.id in self.volatile.pending_reconcile or report is None or report.level is None:
                    self.volatile.restart_vacant[lt.id] = (rs.since,)

    def _judge_late_reads(self, now: datetime) -> None:
        """A light marked at its room's start (`_unlit_at_start`) that reads lit after the wait ran out (spec 9.3). A
        read ahead of the reconcile SNAP changes nothing until that SNAP is judged. Then, per room: a room in fallback
        keeps its lights (its marks go); a vacant room the sensors hold, and have not reported empty with nobody since,
        is lit again, so the reconcile judges the read against a lit room and nothing is faded off; any other room takes
        the usual path, where a vacant room fades the lamp and an occupied one keeps it. The state is read at the read,
        so a release, a walk-in, a wake or a sensor return before the read is decided by the room as it is then."""
        if not self._has_snapshot or self._reconcile_next_snapshot:
            return
        core = self.occupancy.core
        lit_by_room: dict[str, list[int]] = {}
        for lid in sorted(self._unlit_at_start):
            report = self.volatile.latest_reports.get(lid)
            if report is None or report.level is None or (reported_target(report) or 0) <= 0:
                continue
            lit_by_room.setdefault(self.config.lights_by_id[lid].room_id, []).append(lid)
        for rid, lids in lit_by_room.items():
            room = self.config.rooms[rid]
            if self.occupancy.room_mode(room) == "fallback":
                self._unlit_at_start.difference_update(lids)
                continue
            if core.reported_empty(rid) or self.state.rooms[rid].occupancy != "vacant":  # not reported empty: held
                continue  # the usual path: `_return_lights` and `_step_sensor_room_edges`
            self._unlit_at_start.difference_update(lt.id for lt in room.lights)
            self.volatile.returned_lights.difference_update(lids)
            self.volatile.pending_reconcile.update(lids)
            if not core.is_lit(rid):
                self.occupancy.resume_room(room, True, now)
                LOGGER.info("%s: light(s) %s read lit after the limit while held: room lit again", rid, lids)

    def _note_hand_in_wait(self, report: LightReport, *, periodic: bool = False) -> None:
        """A light goes on or off while its room has not started: a hand, not the start reading, so it lands as a live
        one. In the unread-light wait a light switched on does not make the room lit, a light dimmed off our fade's way
        is judged live from then on, and a switch-off with no such move before it is left to the start reading. In the
        sensor wait it counts like any other light, so a room with presence goes on with its lit period."""
        light = self.config.lights_by_id.get(report.light_id)
        if (
            light is None or light.room_id not in self.sensor_rooms or light.room_id in self._started_rooms
            or not self._has_snapshot or self._reconcile_next_snapshot
        ):
            return
        previous = self.volatile.latest_reports.get(light.id)
        if previous is None or report.reported_at < previous.reported_at:
            return
        before, after = reported_target(previous), reported_target(report)
        if before is None or after is None:
            return
        last = self.state.last_level_cmds.get(light.id)
        switched = (before > 0) != (after > 0)
        # A dim that our running fade does not explain is a hand too: the switch-off that may follow is judged by it.
        dimmed = (
            not switched and not report.is_lifx and abs(after - before) > LUTRON_TOL and last is not None
            and report.reported_at < last.fade_end and not command_explains(report, last, previous)
        )
        if not switched and not dimmed:
            return
        if light.room_id in self.volatile.rooms_awaiting_lights:
            if switched:
                if after > 0:
                    self._lit_in_wait(light.id)
                return
            if not self.config.shadow:
                self.volatile.dimmed_in_wait.add(light.id)  # or the 0 that may follow reads as the end of our fade
        if self.config.shadow:
            return  # shadow judges no hand, so its start reading must keep the light
        if periodic and within_periodic_fade(report, self.state, previous):
            return  # a periodic SNAP part-way through our own fade, as `handle_light_report` ignores it
        if (
            last is not None and matches_target(report, last.target)
            and not returned_from_hold(report, previous, last, self.state, self.volatile)
        ):
            if command_explains(previous, last, after_end=CONFIRM_TIMEOUT):
                return  # our own command landing, such as the end of a fade to off: it stays in the start reading
            del self.state.last_level_cmds[light.id]  # over, or the light was off its way: it did not move the light
        self.volatile.pending_reconcile.discard(light.id)
        self._first_start_lights.discard(light.id)
        # The start reading would have dropped the old holds this move replaces. An empty room drops the new hold at
        # its start, so no stored copy may stay for a walk-in or a withdrawn wake to give back.
        rs = self.state.rooms[light.room_id]
        rs.wake_cleared_holds.pop(light.id, None)
        if rs.snapshot is not None:
            rs.snapshot.overrides.pop(light.id, None)

    def _note_scene_in_wait(self, scene: SceneConfig, now: datetime) -> None:
        """A scene pressed while a room waits: what it sets says nothing about how the room was before."""
        for room_id in scene.rooms:
            if room_id in self.volatile.rooms_awaiting_lights:
                self.volatile.scenes_in_wait[room_id] = now
        for light_id in scene.levels:
            light = self.config.lights_by_id.get(light_id)
            if light is None or light.room_id not in self.volatile.rooms_awaiting_lights:
                continue
            report = self.volatile.latest_reports.get(light_id)
            if report is not None and reported_target(report) == 0:
                self._lit_in_wait(light_id)  # an unread one counts when read: the scene holds the room's lights

    def _lit_in_wait(self, light_id: int) -> None:
        self.volatile.lit_in_wait.add(light_id)
        self.volatile.pending_reconcile.discard(light_id)  # the change is not judged as one made during the gap

    def _return_lights(self, now: datetime, commands: list[Command]) -> None:
        """A light that was offline reports a level again: it falls back into line at once (spec 7.5). It gets the
        room's current target by the transition normal for the room state; its report was not a hand."""
        for lid in sorted(self.volatile.returned_lights):
            light = self.config.lights_by_id[lid]
            room = self.config.rooms[light.room_id]
            rs = self.state.rooms.get(room.id)
            if rs is None or (room.source == "sensor" and room.id not in self._started_rooms):
                continue  # wait until the room has started
            if lid in self._unlit_at_start and (not self._has_snapshot or self._reconcile_next_snapshot):
                continue  # a marked light read before the reconcile SNAP: `_judge_late_reads` decides after it
            self.volatile.returned_lights.discard(lid)
            if lid in self.state.overrides:
                continue
            report = self.volatile.latest_reports.get(lid)
            level = report.level if report is not None else None
            if level is None:
                continue
            fac, _, _ = self.daylight.factor(room.id, now)
            wake_start = self.occupancy.wake_window(room, now)[1] if rs.occupancy == "wake" else None
            tgt = desired(
                light, now, self.config, rs.occupancy, daylight_factor=fac, is_light_on=level > 0,
                walk_in_level=rs.walk_in_level, robot_dark_latch=rs.robot_dark_latch,
                effectively_home=self.occupancy.effectively_home(), wake_start=wake_start,
                vacation_pattern=self.state.house.vacation_pattern,
            )
            if tgt.level != level:
                if tgt.level > 0:
                    self._emit(commands, light, tgt.level, "return", now, ignore_dead_band=True)
                else:
                    self._vacancy_fade([light], now, commands, "vacancy", ignore_dead_band=True)

    def _hold_for_scene_in_wait(self, room: RoomConfig, now: datetime) -> None:
        """A scene holds every light of its room (spec 10). One unread when its window closed gets that hold now."""
        pressed = self.volatile.scenes_in_wait.pop(room.id, None)
        if pressed is None or active_scene(room.lights[0], now, self.volatile):
            return  # a window still open holds the lights itself, at what they then show
        for lt in room.lights:
            report = self.volatile.latest_reports.get(lt.id)
            level = reported_target(report) if report is not None else None
            if level is not None and lt.id not in self.state.overrides:
                record_override(lt, level, "scene", pressed, self.config, self.state)

    def _end_run_out_raises(self, room: RoomConfig, now: datetime) -> None:
        """An end-fade raise ends when its own fade back to off is over (spec 9.3), also when that fade never reached
        the lamp: no hold, no hand, and nothing more is sent. Not while a gap is open. A light unread since one
        keeps it, for that read to judge, for `UNREAD_LIMIT` past that time; read later it is back from offline."""
        if not self._has_snapshot or self._reconcile_next_snapshot:
            return
        for lt in room.lights:
            ov = self.state.overrides.get(lt.id)
            if not raise_has_ended(ov, room, now, self.config):
                continue
            if lt.id in self.volatile.pending_reconcile:
                if self._unread(lt.id) and raise_has_ended(ov, room, now - UNREAD_LIMIT, self.config):
                    del self.state.overrides[lt.id]
                    self.state.last_level_cmds.pop(lt.id, None)
                    cancel_pending(lt.id, self.volatile)
                    self.volatile.pending_reconcile.discard(lt.id)
                    self.state.lapsed_raises.add(lt.id)
                continue
            if lt.id in self.volatile.pending_lifx_second:  # a hand being confirmed: it lands first
                continue
            last = self.state.last_level_cmds.get(lt.id)
            report = self.volatile.latest_reports.get(lt.id)
            shown = last is None or (report is not None and matches_target(report, last.target))
            if not shown and now < last.fade_end + CONFIRM_TIMEOUT:
                continue  # our last step may still be reported
            del self.state.overrides[lt.id]
            if not shown:
                # As when a hold expires: the reading is not judged against a command the lamp never followed.
                cancel_pending(lt.id, self.volatile)
                del self.state.last_level_cmds[lt.id]

    def _lights_on(self, room: RoomConfig) -> bool:
        return any(self.sender.current_known_level(lt.id) > 0 for lt in room.lights)

    def _vacancy_fade(
        self, lights: list[LightConfig], now: datetime, commands: list[Command],
        trans: str = "vacancy", ignore_dead_band: bool = False,
    ) -> set[int]:
        """Fade these lights to 0 for a vacancy. When Automation is off or the link is down the fade cannot be
        sent: sensor rooms owe each light in `_unlit_at_start`, fallback rooms owe it in `_owed_vacancy_fades`,
        and assumed rooms are skipped (spec 9.3)."""
        if not self.config.shadow and (
            not self.volatile.automation_enabled or self._reconcile_next_snapshot
        ):
            for lt in lights:
                room = self.config.rooms[lt.room_id]
                if room.source != "sensor":
                    continue
                if self.occupancy.room_mode(room) == "fallback":
                    self._owed_vacancy_fades.add(lt.id)
                else:
                    self._unlit_at_start.add(lt.id)
        commanded: set[int] = set()
        for lt in lights:
            if self._emit(commands, lt, 0, trans, now, ignore_dead_band=ignore_dead_band):
                commanded.add(lt.id)
        return commanded

    def _settle_vacant(self, room: RoomConfig, now: datetime, commands: list[Command], trans: str) -> set[int]:
        """The vacancy transition: lights fade off. No wake light is ever kept in a vacant room (OR21)."""
        for lt in room.lights:
            self.volatile.unadopted_lights.discard(lt.id)
            self.volatile.startup_off_lights.discard(lt.id)
        return self._vacancy_fade(room.lights, now, commands, trans)

    def _fade_off_unlit(self, room: RoomConfig, now: datetime, commands: list[Command]) -> None:
        """Lights are on but nothing holds the room: the vacancy transition (spec 4.3, 4.4)."""
        rs = self.state.rooms[room.id]
        if rs.occupancy == "robot" and room.robot is not None and rs.robot_present:
            return  # the robot is still in the room: its light stays on
        if rs.occupancy in ("vacant", "robot"):
            self._settle_vacant(room, now, commands, "vacancy")

    def _enter_fallback(
        self, room: RoomConfig, now: datetime, current_levels: dict[int, int], commands: list[Command],
    ) -> None:
        """All sensors down for 3 min: the room runs as an assumed room with its `hours` (spec 4.4)."""
        rs = self.state.rooms[room.id]
        rs.fallback_since = now  # saved, so a restart resumes fallback at once (OR16)
        if room.hours is not None:
            # The assumed rules reconcile first (as `_step_fallback_room` does): a room started in this very step
            # (a long gap since the start-up ceiling) must settle its pending reads before it is sent anything.
            self._reconcile_room(room, now, commands, effectively_home=self.occupancy.effectively_home())
        for oev in self.occupancy.enter_fallback(room, now, current_levels):
            if oev.new_state == "people" and oev.old_state != "people":
                # A room that was already lit keeps its lights; the assumed-room drift carries on from them.
                for lt in room.lights:
                    if lt.id in self.state.overrides:
                        continue
                    tgt = desired(lt, now, self.config, "people", effectively_home=True)
                    if tgt.level > current_levels.get(lt.id, 0):
                        self._emit(commands, lt, tgt.level, "home_away_edge", now)
            elif oev.new_state == "vacant":
                self._settle_vacant(room, now, commands, "vacancy")
            rs.wake_quiet_since = None

    def _return_to_sensor(self, room: RoomConfig, now: datetime, commands: list[Command]) -> None:
        """A sensor is back: straight to sensor rules by the start-up rule of 4.3."""
        self.state.rooms[room.id].fallback_since = None
        owed = {lt.id for lt in room.lights} & self._owed_vacancy_fades
        self._owed_vacancy_fades.difference_update(owed)
        self.occupancy.resume_room(room, self._lights_on(room), now)
        self._wake_check_rooms.add(room.id)
        if owed and self.state.rooms[room.id].occupancy == "vacant":
            self._unlit_at_start.update(lid for lid in owed if lid in self.volatile.pending_reconcile)
        self._fade_off_unlit(room, now, commands)

    def _step_sensor_room(
        self,
        room: RoomConfig,
        now: datetime,
        current_levels: dict[int, int],
        commands: list[Command],
        deferred_fallback: list | None = None,
    ) -> None:
        if room.id not in self._started_rooms:
            return
        self._run_room_edges(room, now, current_levels, commands, self.occupancy.take_edges(room.id), deferred_fallback)

    def _run_room_edges(
        self, room: RoomConfig, now: datetime, current_levels: dict[int, int], commands: list[Command],
        edges: list, deferred_fallback: list | None,
    ) -> None:
        """`deferred_fallback` collects work that must see this step's Home/Away state: entering fallback and
        stepping a room in fallback both run after the house update (spec 4.4)."""
        rs = self.state.rooms[room.id]
        batch = []
        for i, edge in enumerate(edges):
            if edge.kind not in ("to_fallback", "to_sensor"):
                batch.append(edge)
                continue
            if batch:
                self._step_sensor_room_edges(room, now, current_levels, commands, batch)
                batch = []
            if edge.kind == "to_fallback" and deferred_fallback is not None:
                rest = edges[i:]
                deferred_fallback.append(
                    lambda rest=rest: self._run_room_edges(room, now, current_levels, commands, rest, None)
                )
                return
            if edge.kind == "to_fallback":
                self._enter_fallback(room, now, current_levels, commands)
            else:
                self._return_to_sensor(room, now, commands)
            self.occupancy.publish_mode_edge(room.id, rs.occupancy, edge)
        if self.occupancy.room_mode(room) == "fallback":
            if deferred_fallback is not None:
                deferred_fallback.append(lambda: self._step_fallback_room(room, now, current_levels, commands))
            else:
                self._step_fallback_room(room, now, current_levels, commands)
        else:
            self._step_sensor_room_edges(room, now, current_levels, commands, batch)

    def _step_fallback_room(
        self, room: RoomConfig, now: datetime, current_levels: dict[int, int], commands: list[Command],
    ) -> None:
        """Fallback mode (spec 4.4): a room with `hours` runs the assumed-room rules, a room without them does
        nothing automatic. Lutron dimmers and keypads still work."""
        eff_home = self.occupancy.effectively_home()
        if room.hours is not None:
            self._reconcile_room(room, now, commands, effectively_home=eff_home)
        owed = [
            lt for lt in room.lights
            if lt.id in self._owed_vacancy_fades and lt.id not in self.volatile.pending_reconcile
        ]
        if owed and not self._reconcile_next_snapshot and (self.config.shadow or self.volatile.automation_enabled):
            self._owed_vacancy_fades.difference_update(lt.id for lt in owed)
            if self.state.rooms[room.id].occupancy == "vacant":
                self._vacancy_fade(owed, now, commands, "vacancy")
        if room.hours is None:
            return
        self._step_assumed_room(
            room, now, self._local_now(now), current_levels, commands, home_changed=False, eff_home=eff_home,
        )

    def _step_sensor_room_edges(
        self,
        room: RoomConfig,
        now: datetime,
        current_levels: dict[int, int],
        commands: list[Command],
        edges: list,
    ) -> None:
        rs = self.state.rooms[room.id]
        profile = self.config.profiles[room.profile]
        robot_lux = None
        if room.robot is not None and rs.occupancy == "vacant" and rs.robot_present:
            table = room.robot.own_light
            lux = self.occupancy.room_lux(room)
            mean = self._lux_level(room, now, bool(table)) if lux is not None else None
            if mean is not None:
                robot_lux = max(0.0, lux - own_light_lux(table, mean))
        occ_events: list[OccupancyTransition] = self.occupancy.step_sensor_room(
            room, now, current_levels, edges, robot_lux=robot_lux,
        )
        self._reconcile_room(room, now, commands)
        if (
            room.id not in self.volatile.rooms_awaiting_sensor_reread
            and not self._reconcile_next_snapshot  # a link drop empties the reconcile, and nothing can be sent
            and (self.config.shadow or self.volatile.automation_enabled)  # no owed fade while Automation is off
            and self.occupancy.core.room_down_since(room.id) is None  # no fade on a guess while the sensors are down
        ):
            # Light by light: one that stays unread does not keep the others on (spec 9.3). In a room the sensors hold, an
            # unread light keeps its mark until it reads (`_judge_late_reads`), so its fade is not sent under presence.
            held = self.occupancy.core.holding(room.id)
            judged = tuple(
                lt for lt in room.lights
                if lt.id in self._unlit_at_start and lt.id not in self.volatile.pending_reconcile
                and not (held and self._unread(lt.id))
            )
            if judged:
                self._unlit_at_start.difference_update(lt.id for lt in judged)
                self._fade_off_unlit(replace(room, lights=judged), now, commands)

        fac, _, _ = self.daylight.factor(room.id, now)
        commanded_lights: set[int] = set()
        if (
            room.id in self._automation_walk_in and not self._reconcile_next_snapshot
            and all(lt.id not in self.volatile.pending_reconcile for lt in room.lights)
        ):
            self._automation_walk_in.discard(room.id)
            if rs.occupancy == "people" and self.occupancy.core.is_lit(room.id) and all(
                current_levels[lt.id] == 0 and lt.id not in self.state.overrides
                and lt.id in self.volatile.latest_reports and self.volatile.latest_reports[lt.id].level == 0
                for lt in room.lights
            ):
                occ_events.append(OccupancyTransition(room.id, "vacant", "people", "automation_on"))

        wake_session = (
            self._wake_session(room, now, self.occupancy.effectively_home())
            if self.occupancy.room_mode(room) == "sensor" else None
        )
        for oev in occ_events:
            if oev.new_state == "people" and wake_session is not None and oev.old_state in ("vacant", "robot", "clearing"):
                # A walk-in or return inside an open wake session (spec 7.3, W2): the lights go to the wake level for
                # this moment by the walk-in fade, with no replay of missed steps; the ramp then goes on on the clock.
                rs.snapshot = None
                for lt in room.lights:
                    if lt.id in self.state.overrides:
                        continue
                    tgt_lvl = self._wake_moment_level(room, lt, now, wake_session)
                    present = expected_level_at(lt.id, now, self.state, self.volatile, shadow=self.config.shadow)
                    if tgt_lvl - present >= 1 and self._emit(
                        commands, lt, tgt_lvl, "walk_in", now, ignore_dead_band=True,
                    ):
                        commanded_lights.add(lt.id)
                        rs.wake_drove = True
            elif oev.new_state == "people" and oev.old_state in ("vacant", "robot"):
                # Every entry is a walk-in: priority lane, the current target, one fade (owner, 2026-12-21). Only a
                # level set by hand shortly before the room emptied comes back as it was.
                if oev.old_state == "vacant" and snapshot_valid(rs.snapshot, now):
                    assert rs.snapshot is not None
                    for lid, saved in rs.snapshot.overrides.items():
                        held = self.state.overrides.setdefault(lid, saved)  # a hand since the room emptied is newer
                        # Not read yet: its SNAP waits to be judged, or a link drop or Automation off is still open.
                        if held is saved and (
                            lid in self.volatile.pending_reconcile or self._reconcile_next_snapshot
                            or not (self.config.shadow or self.volatile.automation_enabled)
                        ):
                            saved.left_at = 0 if lid in rs.snapshot.seen_off else rs.snapshot.levels.get(lid)
                rs.snapshot = None
                walk_in_factor, _, _ = self.daylight.factor(room.id, now, walk_in=True)
                for lt in room.lights:
                    ov = self.state.overrides.get(lt.id)
                    if ov is not None:
                        if ov.is_off or ov.level <= 0:
                            continue
                        tgt_lvl = (
                            night_glide_target(lt, ov, now, self.config)
                            if profile.night_glide_from is not None else ov.level
                        )
                    else:
                        tgt_lvl = desired(
                            lt, now, self.config, "people", daylight_factor=walk_in_factor,
                            is_light_on=current_levels.get(lt.id, 0) > 0, walk_in_level=rs.walk_in_level,
                        ).level
                    if tgt_lvl > current_levels.get(lt.id, 0) and self._emit(
                        commands, lt, tgt_lvl, "walk_in", now,
                    ):
                        commanded_lights.add(lt.id)

            elif oev.new_state == "people" and oev.old_state == "clearing":
                # A returning person is a walk-in: a light already at its target gets no command, a light
                # below it rises by the walk-in fade.
                for lt in room.lights:
                    if lt.id in self.state.overrides:
                        continue
                    tgt = desired(
                        lt, now, self.config, "people", daylight_factor=fac,
                        is_light_on=current_levels.get(lt.id, 0) > 0, walk_in_level=rs.walk_in_level,
                    )
                    present = expected_level_at(
                        lt.id, now, self.state, self.volatile, shadow=self.config.shadow,
                    )
                    if tgt.level - present >= 1 and self._emit(
                        commands, lt, tgt.level, "walk_in", now, ignore_dead_band=True,
                    ):
                        commanded_lights.add(lt.id)

            elif oev.new_state == "robot":
                trans = "robot_on" if oev.old_state == "vacant" else "people_to_robot"
                for lt in room.lights:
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
                commanded_lights |= self._settle_vacant(room, now, commands, trans)

        # A new sensor entry is current evidence. Steady-state commands wait
        # while the switch-on check still needs to reconcile earlier reports.
        if room.id in self._automation_walk_in and self._reconcile_next_snapshot and self._has_snapshot:
            return

        for lt in room.lights:
            due = self.volatile.pending_re_on.get(lt.id)
            if due is None or now < due:
                continue
            if rs.occupancy != "people":
                self.volatile.pending_re_on.pop(lt.id)
                continue
            tgt = desired(lt, now, self.config, rs.occupancy, walk_in_level=rs.walk_in_level)
            if self._emit(commands, lt, tgt.level, "re_on", now):
                commanded_lights.add(lt.id)
                self.volatile.pending_re_on.pop(lt.id)

        # Drop grace (spec 4.4): while every sensor of the room is down, the room keeps its present state and
        # nothing changes a lit room's lights.
        if self.occupancy.core.room_down_since(room.id) is not None:
            return

        # Steady-state drift / on-from-off / night-glide while occupied. During the off delay (`clearing`) nothing
        # rises: no on-from-off and no upward drift; downward drift and the night glide still run (OR24, spec 4.2).
        clearing = rs.occupancy == "clearing"
        # While the wake drives an occupied room it takes over from the curve: no curve drift or on-from-off (7.3).
        # A release mid-session hands the light to the early-end fade later in this step, not to curve drift.
        wake_driving = (
            (wake_session is not None and (rs.occupancy == "people" or room.id in self._wake_people))
            or rs.wake_early_end_start is not None
            or (room.wake is not None and self._wake_to_withdraw(room, now, self.occupancy.effectively_home()))
        )
        if rs.occupancy in ("people", "clearing"):
            any_zero = any(
                self.sender.current_known_level(lt.id) == 0
                and lt.id not in self.state.overrides
                for lt in room.lights
            )
            on_from_off_ready = self.daylight.update_on_from_off_timer(
                room.id, now, True, any_zero, fac
            )
            for lt in room.lights:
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
                if wake_driving:
                    if (kelvin := self._desired_colour(lt, now)) is not None and curr > 0:
                        commands.extend(self.sender.send_colour_drift(lt, kelvin, now))
                    continue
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
                        tgt.level > 0 and allow_on and not clearing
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
                    ) and (not warming_up or tgt.level > curr) and not (clearing and tgt.level > curr):
                        step_lvl = next_drift_level(curr, tgt.level)
                        if step_lvl != curr:
                            self._emit(commands, lt, step_lvl, "drift", now)
                    if (kelvin := self._desired_colour(lt, now)) is not None:
                        commands.extend(self.sender.send_colour_drift(lt, kelvin, now))

    def _wake_session(
        self, room: RoomConfig, now: datetime, eff_home: bool,
    ) -> tuple[datetime, datetime, datetime] | None:
        """(ramp start, wake time, hold_until) while a sensor-room wake session is open (spec 7.3, OR21): a listed
        day, effectively Home, from the ramp start to `hold_until`, and not ended today. No side effects."""
        if room.wake is None or room.source != "sensor" or not eff_home:
            return None
        _, start, hold = self.occupancy.wake_window(room, now)
        if start is None or hold is None or not start <= now < hold:
            return None
        if self.state.rooms[room.id].wake_ended_day == self._local_now(now).date().isoformat():
            return None
        return start, start + room.wake.ramp, hold

    def _wake_moment_level(
        self, room: RoomConfig, light: LightConfig, now: datetime, session: tuple[datetime, datetime, datetime],
    ) -> int:
        """The wake level for this moment: the clock level during the ramp, the wake level after it (spec 4.3)."""
        assert room.wake is not None
        profile = self.config.profiles[room.profile]
        level = min(room.wake.level, light.max_level, profile.max_level)
        elapsed = now - session[0]
        if elapsed >= room.wake.ramp or room.wake.ramp <= timedelta(0):
            return level
        return round_half_up(level * (elapsed / room.wake.ramp))

    def _wake_to_withdraw(self, room: RoomConfig, now: datetime, eff_home: bool) -> bool:
        """Today's session is open and the phone alarm no longer calls for it. Away is not this: it ends the day."""
        rs = self.state.rooms[room.id]
        today = self._local_now(now).date().isoformat()
        return (
            eff_home and rs.wake_session_day == today and rs.wake_ended_day != today
            and wake_withdrawn(room, now, self.config, self.state)
        )

    def _release_withdrawn_wake(self, room: RoomConfig) -> None:
        """Once a withdrawn wake's light is out, the hand-off holds its ramp start cleared come back (a light switched
        off at bedtime stays off). A session that ended normally has dropped them."""
        rs = self.state.rooms[room.id]
        if rs.wake_session_day is not None or rs.wake_early_end_start is not None:
            return
        for lt in room.lights:
            hold = rs.wake_cleared_holds.get(lt.id)
            if hold is not None:
                self.state.overrides.setdefault(lt.id, hold)
        rs.wake_cleared_holds = {}
        rs.wake_drove = False

    def _step_sensor_wake(
        self, room: RoomConfig, now: datetime, local_now: datetime,
        commands: list[Command], eff_home: bool,
    ) -> None:
        """Wake in an occupied room only (spec 7.3, OR21). The ramp runs while the room is `people`; a release that
        leaves the room vacant ends the wake light with the normal 60 s vacancy fade, and a vacant room gets nothing.
        The 5 min early-end fade is for house Away, a removed or moved alarm and a release into an off delay."""
        assert room.wake is not None
        rs = self.state.rooms[room.id]
        today = local_now.date().isoformat()
        rs.wake_quiet_since = None  # the v8 quiet end is removed (v4.4)
        people = rs.occupancy == "people"
        if rs.occupancy in ("vacant", "robot") and not self.occupancy.holds_kept(room.id):
            rs.wake_cleared_holds = {}  # holds do not outlive the visit

        if self._wake_to_withdraw(room, now, eff_home):
            # Alarm removed or moved (spec 8.3): the wake light ends, the day does not, a later ramp still runs.
            rs.wake_session_day = None
            self._wake_people.discard(room.id)
            if rs.wake_drove and rs.wake_early_end_start is None:
                self._start_wake_early_end(room, now, commands)
                if rs.wake_early_end_start is not None:
                    return
            self._release_withdrawn_wake(room)

        if rs.wake_early_end_start is not None:
            fade_start = rs.wake_early_end_start
            returned = people and self._wake_session(room, now, eff_home) is not None
            if returned or now >= fade_start + WAKE_FADE:
                rs.wake_early_end_start = None
                rs.wake_early_end_level = None
                if not returned:
                    # The fade is over (e.g. it ran out while the brain was down): its present-time position is 0
                    # (spec 4.3, 7.3), and the session it ended is not claimed again.
                    self._wake_check_rooms.discard(room.id)
                    self._wake_people.discard(room.id)
                    for lt in room.lights:
                        if lt.id not in self.state.overrides and self.sender.current_known_level(lt.id) > 0:
                            self._emit(commands, lt, 0, "wake", now, explicit_fade_ms=1000)
                    self._release_withdrawn_wake(room)
                    return
            else:
                self._send_wake_early_end(room, now, commands)
                return

        session = self._wake_session(room, now, eff_home)
        if session is None:
            if rs.wake_session_day == today and rs.wake_ended_day != today:
                # Away (after its debounce) ends the session with the early-end fade if the wake light is on. At
                # `hold_until` the curve takes over by drift, with no fade-out.
                rs.wake_ended_day = today
                rs.wake_cleared_holds = {}
                rs.wake_drove = False
                if not eff_home and room.id in self._wake_people:
                    self._start_wake_early_end(room, now, commands)
            self._wake_people.discard(room.id)
            return

        claim = room.id in self._wake_check_rooms
        self._wake_check_rooms.discard(room.id)
        if rs.wake_session_day != today:
            if rs.wake_session_day is not None:  # an earlier day's leftovers, not a withdrawn wake of today
                rs.wake_cleared_holds = {}
                rs.wake_drove = False
            # The ramp start: a hand-off hold (light switched off at bedtime) is cleared so the ramp can run. A hold
            # above 0 is kept (W1). The sleeper seen now makes the room occupied (OR20). A switch-off saved as made
            # during today's wake stays: also in fallback before this step, or before the alarm moved the ramp.
            rs.wake_session_day = today
            for lt in room.lights:
                ov = self.state.overrides.get(lt.id)
                if (
                    ov is not None and (ov.is_off or ov.level <= 0)
                    and not made_in_wake(ov, local_now.date(), self.config)
                ):
                    if room.wake.follow is not None:
                        rs.wake_cleared_holds[lt.id] = ov
                        # As `clear_room_overrides` does: a command older than the hand would fail the blind check of
                        # every wake step (a keypad off at bedtime leaves one). Rooms without `follow` are unchanged.
                        self.state.last_level_cmds.pop(lt.id, None)
                    del self.state.overrides[lt.id]
            claim = True
        if claim and not people:
            people = self.occupancy.wake_claim(room, now)

        if not people:
            if room.id in self._wake_people:
                # Released mid-session (W3): the wake light is not held through the off delay.
                self._wake_people.discard(room.id)
                self._start_wake_early_end(room, now, commands)
            return

        self._wake_people.add(room.id)
        start = session[0]
        for lt in room.lights:
            if lt.id in self.state.overrides:
                continue
            step = self.sender.wake_target(lt, now, start, room.wake.ramp, room.wake.level)
            if step is not None:
                level, ms = step
                if self._emit(commands, lt, level, "wake", now, explicit_fade_ms=ms):
                    rs.wake_drove = True

    def _start_wake_early_end(self, room: RoomConfig, now: datetime, commands: list[Command]) -> None:
        """The 5 min stepped early-end fade from the current level to 0 (spec 7.3)."""
        rs = self.state.rooms[room.id]
        curr = max(
            (self.sender.current_known_level(lt.id) for lt in room.lights if lt.id not in self.state.overrides),
            default=0,
        )
        if curr > 0:
            rs.wake_early_end_start = now
            rs.wake_early_end_level = curr
            self._send_wake_early_end(room, now, commands)

    def _send_wake_early_end(self, room: RoomConfig, now: datetime, commands: list[Command]) -> None:
        """The 5 min early-end fade from the level at the fade start down to 0, the first step at the release edge.
        Below 5 points it is one-point steps; step k is sent as its slot opens and ends on its mark, at most 60 s.
        A light already at or under a step is not raised."""
        rs = self.state.rooms[room.id]
        start, top = rs.wake_early_end_start, rs.wake_early_end_level
        if start is None or not top:
            return
        if top >= 5:
            # Five one-minute steps, the first at the release edge: the v8 stepped fade.
            self._send_room_fade(room, now, "wake", start, start + WAKE_FADE, commands)
            return
        # Under 5 points the v8 fade would wait past the release for its first step; one-point steps start at once.
        interval = WAKE_FADE / top
        k = min(top, int((now - start) // interval) + 1)
        target = top - k
        mark = start + interval * k
        fade_ms = round_half_up(max(1.0, min(60.0, (mark - now).total_seconds())) * 1000)
        for lt in room.lights:
            if lt.id in self.state.overrides or self.sender.current_known_level(lt.id) <= target:
                continue
            self._emit(commands, lt, target, "wake", now, explicit_fade_ms=fade_ms)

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
            lt.id for lt in room.lights
            if lt.id in self.state.overrides and self.state.overrides[lt.id].kind == "wake_hand"
        }
        occ_events = self.occupancy.step_assumed_room(
            room, now, current_levels, home_changed=home_changed,
        )
        edge = next((ev.reason for ev in occ_events), None)
        if rs.occupancy == "wake":
            _, start, _ = self.occupancy.wake_window(room, now)
            assert start is not None and room.wake is not None
            for lt in room.lights:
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
            wake = wake_time(room, local_now.date(), self.config, self.state)
            hold = wake_hold_end(room, local_now.date(), self.config, self.state)
            if rs.wake_early_end_start is not None:
                start = rs.wake_early_end_start
                if now < start + WAKE_FADE:
                    wake_fade = start
                if local_now >= hold:
                    rs.wake_early_end_start = None
                    rs.wake_early_end_level = None
                    lights = [lt for lt in room.lights
                              if lt.id in wake_holds and lt.id not in self.state.overrides]
                    self._vacancy_fade(lights, now, commands)
            elif eff_home and wake is not None and wake.hold_end <= local_now < wake.hold_end + WAKE_FADE:
                wake_fade = wake.hold_end
        if wake_fade is not None:
            self._send_room_fade(
                room, now, "wake", wake_fade, wake_fade + WAKE_FADE, commands,
            )
            return

        if rs.occupancy == "vacant":
            for lt in room.lights:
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

            window = end_fade_window(room, now, self.config, self.state)
            away_lamp_on = away_lamp_active(room, now, self.config, eff_home, self.state.house.vacation_pattern)
            # While Away the away lamp is never part of the room's end fade: it holds `level` until `until`, then
            # goes off with the 60 s home_away_edge, also when `until` falls inside the end fade (7.8).
            away_lamp_id = room.away_lamp.light_id if room.away_lamp is not None and not eff_home else None
            if window is not None:
                for lt in room.lights:
                    if lt.id == away_lamp_id:
                        continue
                    self.volatile.unadopted_lights.discard(lt.id)
                    if lt.id not in self.state.overrides:
                        self._send_light_fade(lt, now, "hours_end", *window, commands)
                if away_lamp_id is None:
                    return
            for lt in room.lights:
                if window is not None and lt.id != away_lamp_id:
                    continue
                active_away_lamp = away_lamp_on and away_lamp_id == lt.id
                if edge == "away_edge" or lt.id == away_lamp_id:
                    level = min(room.away_lamp.level, lt.max_level, profile.max_level) if active_away_lamp else 0
                    self._emit(
                        commands, lt, level, "home_away_edge", now,
                    )
            return

        bounds = self._hours_window_bounds(room, local_now)
        for lt in room.lights:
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
        for lt in room.lights:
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
