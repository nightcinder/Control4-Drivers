"""Occupancy state machine for sensor rooms, assumed rooms, wake, arrival, robot, and house Home/Away (spec section 8)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from dls.config import HouseConfig, RoomConfig
from dls.curve import resolve_time_expr, sun_elevation
from dls.model import desired
from dls.override import (
    clear_room_overrides,
    effective_off_delay,
    expire_assumed_overrides,
    is_in_hours,
    snapshot_valid,
    take_vacancy_snapshot,
)
from dls.state import PersistedState

AWAY_DEBOUNCE = timedelta(minutes=5)
DAY_STUCK = timedelta(minutes=240)
UNKNOWN_DEGRADED_SEC = 180.0
DEGRADED_VACANT_AFTER = timedelta(hours=2)
ROBOT_GONE_DELAY = timedelta(seconds=90)


@dataclass
class SensorReading:
    occupancy: bool | None = None
    pir: bool | None = None
    track: bool | None = None
    lux: float | None = None
    pir_at: datetime | None = None
    pir_cleared_at: datetime | None = None
    radar_at: datetime | None = None


@dataclass
class RoomSensorEval:
    """Sensor evidence that is re-read after a restart."""

    unknown_since: datetime | None = None
    night_gate_starts: dict[str, datetime] = field(default_factory=dict)


@dataclass
class OccupancyEvent:
    room_id: str
    old_state: str
    new_state: str
    reason: str
    snapshot_levels: dict[int, int] | None = None


class OccupancyManager:
    """Drives occupancy transitions for all rooms and house Home/Away."""

    def __init__(self, config: HouseConfig, state: PersistedState) -> None:
        self.config = config
        self.state = state
        self.sensor_readings: dict[str, SensorReading] = {
            sid: SensorReading() for sid in config.sensors
        }
        self.phone_states: dict[str, bool] = {}
        self.evals = {rid: RoomSensorEval() for rid in state.rooms}

    def in_sensor_night(self, now: datetime) -> bool:
        sn = self.config.sensor_night
        if sn is None:
            return False
        loc = self.config.location
        local_now = now.astimezone(loc.tz) if now.tzinfo else now.replace(tzinfo=loc.tz)
        t = local_now.time()
        if sn.from_time > sn.to_time:
            return t >= sn.from_time or t < sn.to_time
        return sn.from_time <= t < sn.to_time

    def effectively_home(self) -> bool:
        return self.state.house.home or self.state.house.presence_latch

    def any_phone_home(self) -> bool:
        if not self.phone_states:
            return self.state.house.home and self.state.house.away_since is None
        return any(self.phone_states.values())

    def wake_window(
        self, room: RoomConfig, now: datetime
    ) -> tuple[bool, datetime | None, datetime | None]:
        """Return (active, wake_start, hold_until_dt) for room if it has a wake block."""
        if room.wake is None:
            return (False, None, None)
        loc = self.config.location
        local_now = now.astimezone(loc.tz) if now.tzinfo else now.replace(tzinfo=loc.tz)
        d = local_now.date()
        if local_now.weekday() not in room.wake.days:
            return (False, None, None)
        wake_dt = resolve_time_expr(
            "wake", d, self.config.wake_workday, self.config.wake_weekend, location=loc
        )
        wake_start = wake_dt - room.wake.ramp
        hold_until = datetime.combine(d, room.wake.hold_until, tzinfo=loc.tz)
        active = wake_start <= local_now < hold_until
        return (active, wake_start, hold_until)

    def _combine(self, vals: list[bool | None]) -> bool | None:
        if any(v is True for v in vals):
            return True
        if all(v is None for v in vals):
            return None
        return False

    def update_sensor(
        self, sid: str, now: datetime, *, occupancy: bool | None = None,
        pir: bool | None = None, track: bool | None = None, lux: float | None = None,
    ) -> None:
        reading = self.sensor_readings[sid]
        cfg = self.config.sensors[sid]
        radar, previous_radar = (track, reading.track) if cfg.track else (occupancy, reading.occupancy)
        if cfg.pir:
            if pir is True and reading.pir is not True:
                reading.pir_at = now
            elif pir is False and reading.pir is True:
                reading.pir_cleared_at = now
        if radar is True and previous_radar is not True:
            reading.radar_at = now
        if occupancy is not None:
            reading.occupancy = occupancy
        if pir is not None:
            reading.pir = pir
        if track is not None:
            reading.track = track
        if lux is not None:
            reading.lux = lux

    def lose_sensor(self, sid: str) -> None:
        self.sensor_readings[sid] = SensorReading()

    def room_has_presence(self, room: RoomConfig) -> bool:
        """Positive presence for a re-read, independent of PIR-only motion."""
        distrusted = self.state.rooms[room.id].static_distrusted
        return any(
            (self.config.sensors[sid].track and self.sensor_readings[sid].track is True)
            or (self.sensor_readings[sid].occupancy is True and sid not in distrusted)
            for sid in room.sensors
        )

    def room_sensor_signals(
        self, room: RoomConfig, now: datetime
    ) -> tuple[bool | None, bool | None]:
        """Return keep-on and stuck-rule motion evidence for the room."""
        return self._room_sensor_signals(room, self.in_sensor_night(now))

    def _room_sensor_signals(self, room: RoomConfig, night: bool) -> tuple[bool | None, bool | None]:
        distrusted = self.state.rooms[room.id].static_distrusted
        esp_vals: list[bool | None] = []
        mot_vals: list[bool | None] = []
        for sid in room.sensors:
            scfg = self.config.sensors[sid]
            srd = self.sensor_readings[sid]
            pir = srd.pir if scfg.pir and not (night and scfg.night_pir_ignore) else None
            track = srd.track if scfg.track else None
            presence = False if srd.occupancy is True and sid in distrusted else srd.occupancy
            esp_vals.extend((presence, pir, track))
            if "pir" in scfg.evidence:
                mot_vals.append(pir)
            if "track" in scfg.evidence:
                mot_vals.append(track)
        return self._combine(esp_vals), self._combine(mot_vals)

    def _default_static_deadline(self, since: datetime, uncertain_off: timedelta) -> datetime:
        """Use the first clock time the static reading could trip the stuck rule."""
        night = self.config.sensor_night
        day_at = since + DAY_STUCK
        if night is None or night.from_time == night.to_time:
            return day_at + uncertain_off

        tz = self.config.location.tz
        night_at = (since + night.stuck).astimezone(tz)
        if not self.in_sensor_night(night_at):
            opening = datetime.combine(night_at.date(), night.from_time, tz)
            night_at = opening if opening >= night_at else opening + timedelta(days=1)
        if self.in_sensor_night(day_at):
            day_at = day_at.astimezone(tz)
            closing = datetime.combine(day_at.date(), night.to_time, tz)
            day_at = closing if closing >= day_at else closing + timedelta(days=1)
        return min(day_at, night_at) + uncertain_off

    def _refresh_static_trust(self, room: RoomConfig, now: datetime) -> None:
        rs = self.state.rooms[room.id]
        uncertain_off = self.config.profiles[room.profile].uncertain_off
        for sid in room.sensors:
            cfg = self.config.sensors[sid]
            reading = self.sensor_readings[sid]
            motion = (cfg.pir and reading.pir is True) or (cfg.track and reading.track is True)
            if motion or reading.occupancy is False:
                # Fresh PIR validates the still-active presence input again.
                if sid in rs.static_distrusted and not cfg.track and reading.occupancy is True:
                    reading.radar_at = now
                rs.static_since.pop(sid, None)
                rs.static_distrusted.discard(sid)
            elif reading.occupancy is True and sid not in rs.static_distrusted:
                since = rs.static_since.setdefault(sid, now)
                if cfg.static_trust is not None:
                    deadline = since + cfg.static_trust
                else:
                    # Every default deadline includes the full uncertain hold.
                    if now - since < uncertain_off:
                        continue
                    deadline = self._default_static_deadline(since, uncertain_off)
                if now >= deadline:
                    rs.static_distrusted.add(sid)

    def next_deadline(self) -> datetime | None:
        gate = self.config.on_evidence.night_gate
        return min(
            (start + gate for ev in self.evals.values() for start in ev.night_gate_starts.values()),
            default=None,
        )

    def _entry_ready(
        self, room: RoomConfig, now: datetime, night: bool, *,
        wait_for_night: bool, reread: bool,
    ) -> bool:
        rs = self.state.rooms[room.id]
        gate_starts = self.evals[room.id].night_gate_starts
        policy = self.config.on_evidence
        pirs = [
            self.sensor_readings[sid] for sid in room.sensors
            if self.config.sensors[sid].pir and not (night and self.config.sensors[sid].night_pir_ignore)
        ]
        ready = False
        for sid in room.sensors:
            cfg = self.config.sensors[sid]
            reading = self.sensor_readings[sid]
            radar = reading.track if cfg.track else reading.occupancy
            if radar is not True or (not cfg.track and sid in rs.static_distrusted):
                gate_starts.pop(sid, None)
                continue
            radar_at = reading.radar_at
            agreement_at = None
            if reread or (night and cfg.night_pir_ignore and cfg.track is not None):
                agreement_at = now
            elif radar_at is not None and now - radar_at <= policy.agree_window:
                agreement_at = min(
                    (max(radar_at, pir.pir_at) for pir in pirs
                     if pir.pir_at is not None and (
                         pir.pir is True or (
                             pir.pir_cleared_at is not None
                             and pir.pir_cleared_at >= radar_at - policy.agree_window
                         )
                     )),
                    default=None,
                )
            if not wait_for_night:
                gate_starts.pop(sid, None)
                ready |= agreement_at is not None
            else:
                since = gate_starts.get(sid)
                if reread or (since is not None and radar_at is not None and radar_at > since):
                    gate_starts.pop(sid, None)
                if agreement_at is not None:
                    gate_starts.setdefault(sid, agreement_at)
                since = gate_starts.get(sid)
                ready |= since is not None and now - since >= policy.night_gate
        return ready

    def room_lux(self, room: RoomConfig, sensor_id: str | None) -> float | None:
        if sensor_id is None:
            return None
        srd = self.sensor_readings.get(sensor_id)
        return srd.lux if srd is not None else None

    def update_house_presence(
        self,
        now: datetime,
        current_levels: dict[int, int],
        arrival_trigger: bool = False,
    ) -> tuple[bool, bool, list[OccupancyEvent]]:
        """Update house Home/Away, debounce, arrival, and presence latch.

        Returns (home_entered_edge, home_exited_edge, room_events).
        """
        loc = self.config.location
        local_now = now.astimezone(loc.tz) if now.tzinfo else now.replace(tzinfo=loc.tz)
        house = self.state.house
        old_home = house.home
        old_eff = self.effectively_home()
        events: list[OccupancyEvent] = []

        reset = local_now.replace(hour=4, minute=0, second=0, microsecond=0)
        if local_now < reset:
            reset -= timedelta(days=1)
        if house.presence_latch_at is not None and house.presence_latch_at < reset:
            house.presence_latch = False
            house.presence_latch_at = None
            house.phone_came_home_while_latched = False

        any_home = self.any_phone_home() or arrival_trigger
        if any_home:
            house.home = True
            house.away_since = None
            if house.presence_latch and self.any_phone_home():
                house.phone_came_home_while_latched = True
        else:
            if house.home:
                if house.away_since is None:
                    house.away_since = now
                elif (now - house.away_since) >= AWAY_DEBOUNCE:
                    house.home = False
                    house.away_since = None
                    if house.presence_latch and house.phone_came_home_while_latched:
                        house.presence_latch = False
                        house.presence_latch_at = None
                        house.phone_came_home_while_latched = False

        # Presence latch: set if any home_if_occupied room is people while no phone Home
        if not house.presence_latch and not self.any_phone_home():
            for rid in self.config.home_if_occupied:
                rs = self.state.rooms.get(rid)
                if rs is not None and rs.occupancy == "people" and rs.arrival_end_time is None:
                    house.presence_latch = True
                    house.presence_latch_at = now
                    house.phone_came_home_while_latched = False
                    break

        home_entered = (not old_home) and house.home
        home_exited = old_home and (not house.home)

        # House goes Away: clear overrides in vacant sensor rooms (spec 6)
        if home_exited or (old_eff and not self.effectively_home()):
            for rid, room in self.config.rooms.items():
                rs = self.state.rooms.get(rid)
                if rs is not None and room.source == "sensor" and rs.occupancy == "vacant":
                    clear_room_overrides(room, self.state)

        # Arrival lighting (spec 8.5): Home edge after dark, arrival: true, not occupied
        if home_entered and sun_elevation(local_now, location=loc) < 0.0:
            for rid, room in self.config.rooms.items():
                if rid not in self.state.rooms or not room.arrival or room.source != "sensor":
                    continue
                rs = self.state.rooms[rid]
                if rs.occupancy == "vacant" and not rs.degraded:
                    rs.occupancy = "people"
                    rs.since = now
                    rs.last_people_time = now
                    rs.arrival_end_time = now + effective_off_delay(room, now, self.config, self.state)
                    events.append(
                        OccupancyEvent(
                            room_id=rid,
                            old_state="vacant",
                            new_state="people",
                            reason="arrival",
                        )
                    )

        return (home_entered, home_exited, events)

    def step_sensor_room(
        self,
        room: RoomConfig,
        now: datetime,
        current_levels: dict[int, int],
        awaiting_reread: bool = False,
        *,
        reread: bool = False,
        robot_lux: float | None = None,
    ) -> list[OccupancyEvent]:
        """Evaluate sensor room occupancy for one tick/event."""
        rs = self.state.rooms[room.id]
        ev = self.evals[room.id]
        profile = self.config.profiles[room.profile]
        events: list[OccupancyEvent] = []
        if awaiting_reread:
            return events

        night_cfg = self.config.sensor_night
        night = self.in_sensor_night(now)
        stuck = night_cfg.stuck if night_cfg is not None and night else DAY_STUCK
        self._refresh_static_trust(room, now)
        esp, motion = self._room_sensor_signals(room, night)

        # Degraded handling (spec 8.4)
        if esp is None:
            ev.night_gate_starts.clear()
            if ev.unknown_since is None:
                ev.unknown_since = now
            if not rs.degraded and (now - ev.unknown_since).total_seconds() >= UNKNOWN_DEGRADED_SEC:
                rs.degraded = True
                rs.degraded_since = now
            if rs.degraded and rs.degraded_since is not None:
                if (now - rs.degraded_since) >= DEGRADED_VACANT_AFTER and (
                    rs.occupancy != "vacant" or rs.since is None or rs.since < rs.degraded_since
                ):
                    old = rs.occupancy
                    take_vacancy_snapshot(room, now, current_levels, self.config, self.state)
                    clear_room_overrides(room, self.state)
                    rs.occupancy = "vacant"
                    rs.since = now
                    rs.walk_in_level = None
                    rs.arrival_end_time = None
                    events.append(
                        OccupancyEvent(room.id, old, "vacant", "degraded_timeout")
                    )
            return events
        else:
            ev.unknown_since = None
            if rs.degraded:
                rs.degraded = False
                rs.degraded_since = None

        # A live motion signal suspends the timer. With no running timer
        # saved, a clear motion input on reconnect starts a fresh countdown.
        old_occ = rs.occupancy
        # Automatic static expiry does not count as a sensor reporting clear
        # midway through an already-running uncertain hold.
        static_timeout = esp is False and old_occ == "uncertain" and any(
            sid in rs.static_distrusted and self.sensor_readings[sid].occupancy is True
            and self.config.sensors[sid].static_trust is None for sid in room.sensors
        )
        untrip = motion is True and rs.stuck_tripped
        if (esp is False and not static_timeout) or motion is True:
            rs.stuck_tripped = False
            rs.motion_evidence_at = None
        elif rs.motion_evidence_at is None:
            rs.motion_evidence_at = now

        # Stuck check -> uncertain (spec 8.1)
        within_visit = old_occ in ("people", "clearing", "uncertain")
        if (
            within_visit and motion is not True and not rs.stuck_tripped
            and rs.motion_evidence_at is not None and stuck > timedelta(0)
            and now - rs.motion_evidence_at >= stuck and self.room_has_presence(room)
        ):
            rs.stuck_tripped = True

        robot_present = room.robot is not None and rs.robot_present
        entering = old_occ in ("vacant", "robot")
        entry_ready = False
        if entering and esp is True:
            restore = old_occ == "vacant" and snapshot_valid(rs.snapshot, now)
            robot_lit = old_occ == "robot" and any(current_levels.get(lt.id, 0) > 0 for lt in room.enabled_lights)
            entry_ready = self._entry_ready(
                room, now, night, wait_for_night=night and not (restore or robot_lit),
                reread=reread and old_occ == "vacant",
            )
        else:
            ev.night_gate_starts.clear()
        if reread and self.room_has_presence(room):
            if not night and old_occ == "vacant" and not rs.stuck_tripped:
                entry_ready = True
            elif within_visit:
                return events  # Reconcile against the saved occupancy.

        # Arrival hold expiration
        if rs.arrival_end_time is not None and now >= rs.arrival_end_time:
            rs.arrival_end_time = None
            if rs.occupancy == "people" and esp is not True:
                if robot_present:
                    rs.occupancy = "robot"
                    rs.since = now
                    rs.robot_dark_latch = True
                    events.append(OccupancyEvent(room.id, old_occ, "robot", "people_to_robot"))
                else:
                    take_vacancy_snapshot(room, now, current_levels, self.config, self.state)
                    clear_room_overrides(room, self.state)
                    rs.occupancy = "vacant"
                    rs.since = now
                    rs.walk_in_level = None
                    events.append(OccupancyEvent(room.id, old_occ, "vacant", "arrival_timeout"))
                return events

        # State transitions
        if esp is True and not rs.stuck_tripped and (not entering or entry_ready):
            # Active presence
            rs.arrival_end_time = None
            rs.robot_gone_time = None
            if old_occ != "people":
                rs.occupancy = "people"
                rs.since = now
                rs.clearing_delay = None
                rs.last_people_time = now
                ev.night_gate_starts.clear()
                if old_occ in ("vacant", "robot") and profile.fixed_while_occupied and room.enabled_lights:
                    raw = desired(
                        room.enabled_lights[0],
                        now,
                        self.config,
                        "people",
                    ).level
                    rs.walk_in_level = raw
                reason = "untrip" if untrip else "walk_in"
                events.append(OccupancyEvent(room.id, old_occ, "people", reason))
            else:
                if rs.last_people_time is None or (now - rs.last_people_time) >= timedelta(seconds=60):
                    rs.last_people_time = now
            return events

        if (esp is True or static_timeout) and rs.stuck_tripped and within_visit:
            # Stuck -> uncertain (spec 8.1)
            if old_occ in ("people", "clearing"):
                rs.occupancy = "uncertain"
                rs.since = now
                events.append(OccupancyEvent(room.id, old_occ, "uncertain", "stuck"))
            elif old_occ == "uncertain":
                if rs.since is not None and (now - rs.since) >= profile.uncertain_off:
                    rs.motion_evidence_at = None
                    rs.stuck_tripped = False
                    if robot_present:
                        clear_room_overrides(room, self.state)
                        rs.occupancy = "robot"
                        rs.since = now
                        rs.robot_dark_latch = True
                        events.append(OccupancyEvent(room.id, old_occ, "robot", "uncertain_to_robot"))
                    else:
                        take_vacancy_snapshot(room, now, current_levels, self.config, self.state)
                        clear_room_overrides(room, self.state)
                        rs.occupancy = "vacant"
                        rs.since = now
                        rs.walk_in_level = None
                        events.append(OccupancyEvent(room.id, old_occ, "vacant", "uncertain_off"))
            return events

        # No trusted keep-on signal, or a vacant room without on-evidence.
        # Keep arrival hold if arrival_end_time is still active
        if rs.arrival_end_time is not None and now < rs.arrival_end_time:
            return events

        if old_occ in ("people", "uncertain"):
            # SPEC-QUESTION 3: sensor clear from uncertain goes to clearing (runs off_delay)
            if old_occ == "people":
                rs.last_people_time = now
            rs.occupancy = "clearing"
            rs.since = now
            rs.clearing_delay = effective_off_delay(room, now, self.config, self.state)
            events.append(OccupancyEvent(room.id, old_occ, "clearing", "sensors_clear"))
            return events

        if old_occ == "clearing":
            delay = rs.clearing_delay
            if delay is None:
                delay = effective_off_delay(room, now, self.config, self.state)
            if rs.since is not None and (now - rs.since) >= delay:
                rs.clearing_delay = None
                if robot_present:
                    clear_room_overrides(room, self.state)
                    rs.occupancy = "robot"
                    rs.since = now
                    rs.walk_in_level = None
                    # SPEC-QUESTION 7: robot entered while room was already occupied, so latch dark=True ("staying lit for robot is harmless")
                    rs.robot_dark_latch = True
                    rs.robot_gone_time = None
                    events.append(OccupancyEvent(room.id, "clearing", "robot", "people_to_robot"))
                else:
                    take_vacancy_snapshot(room, now, current_levels, self.config, self.state)
                    clear_room_overrides(room, self.state)
                    rs.occupancy = "vacant"
                    rs.since = now
                    rs.walk_in_level = None
                    events.append(OccupancyEvent(room.id, "clearing", "vacant", "vacancy"))
            return events

        # Robot handling when vacant or robot (spec 8.5)
        if room.robot is not None:
            if robot_present:
                rs.robot_gone_time = None
                if old_occ == "vacant":
                    rs.robot_dark_latch = robot_lux is not None and robot_lux < room.robot.dark
                    rs.occupancy = "robot"
                    rs.since = now
                    events.append(OccupancyEvent(room.id, "vacant", "robot", "robot_enter"))
            elif old_occ == "robot":
                if rs.robot_gone_time is None:
                    rs.robot_gone_time = now
                elif (now - rs.robot_gone_time) >= ROBOT_GONE_DELAY:
                    rs.occupancy = "vacant"
                    rs.since = now
                    rs.robot_dark_latch = False
                    rs.robot_gone_time = None
                    events.append(OccupancyEvent(room.id, "robot", "vacant", "robot_off"))

        return events

    def step_assumed_room(
        self,
        room: RoomConfig,
        now: datetime,
        current_levels: dict[int, int],
        home_changed: bool = False,
    ) -> list[OccupancyEvent]:
        """Evaluate assumed room occupancy (hours, wake, effectively Home)."""
        rs = self.state.rooms[room.id]
        eff_home = self.effectively_home()
        in_hrs = is_in_hours(room, now, self.config)
        wake_active, wake_start, _ = self.wake_window(room, now)
        old_occ = rs.occupancy
        events: list[OccupancyEvent] = []

        # Expire overrides when hours end or hold expires
        expire_assumed_overrides(room, now, self.config, self.state)

        if in_hrs and eff_home:
            target_occ = "people"
        elif wake_active and eff_home:
            target_occ = "wake"
        else:
            target_occ = "vacant"

        # Detect wake cut short by Away (spec 5 & 7 & 8.3)
        if old_occ == "wake" and target_occ == "vacant":
            if wake_active and not eff_home:
                # Away cut wake short: start 5-minute wake early-end fade
                curr = max((current_levels.get(lt.id, 0) for lt in room.enabled_lights), default=0)
                if curr > 0:
                    rs.wake_early_end_start = now
                    rs.wake_early_end_level = curr
                reason = "wake_early_end"
            else:
                reason = "wake_end"
        elif old_occ == "vacant" and target_occ == "people":
            reason = "home_edge" if home_changed else "hours_start"
        elif old_occ == "people" and target_occ == "vacant":
            reason = "away_edge" if not eff_home else "hours_end"
        elif target_occ == "wake" and old_occ != "wake":
            rs.wake_early_end_start = None
            rs.wake_early_end_level = None
            reason = "wake_start"
        else:
            reason = "state_change"

        if target_occ != old_occ:
            rs.occupancy = target_occ
            rs.since = now
            if target_occ == "people":
                rs.last_people_time = now
            events.append(OccupancyEvent(room.id, old_occ, target_occ, reason))

        return events
