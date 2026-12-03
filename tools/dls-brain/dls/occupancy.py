"""Occupancy state machine for sensor rooms, assumed rooms, wake, arrival, robot, and house Home/Away (spec section 8)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from dls.config import HouseConfig, RoomConfig
from dls.curve import resolve_time_expr, round_half_up, sun_elevation
from dls.model import desired
from dls.override import (
    clear_room_overrides,
    effective_off_delay,
    expire_assumed_overrides,
    is_in_hours,
    take_vacancy_snapshot,
)
from dls.state import PersistedState, RoomPersistedState

AWAY_DEBOUNCE = timedelta(minutes=5)
DAY_STUCK_MIN = 240.0
RESTORE_HOLD_SEC = 60.0
UNKNOWN_DEGRADED_SEC = 180.0
DEGRADED_VACANT_AFTER = timedelta(hours=2)
ROBOT_GONE_DELAY = timedelta(seconds=90)


@dataclass
class SensorReading:
    occupancy: bool | None = None
    pir: bool | None = None
    track: bool | None = None
    lux: float | None = None


@dataclass
class RoomSensorEval:
    """In-memory edge-tracking for one sensor room (reconstructible from state/sensors)."""

    on_since: datetime | None = None
    evidence: datetime | None = None
    tripped: bool = False
    tripped_night: bool = False
    restore_since: datetime | None = None
    last_esp: bool | None = None
    last_motion: bool | None = None
    unknown_since: datetime | None = None
    last_robot: bool = False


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
        self.robot_in_room: dict[str, bool] = {rid: False for rid in config.rooms}
        self.evals: dict[str, RoomSensorEval] = {}
        self._last_clock: datetime | None = None
        for rid, room in config.rooms.items():
            rs = self.state.rooms.setdefault(rid, RoomPersistedState())
            ev = RoomSensorEval()
            if rs.occupancy == "uncertain":
                ev.tripped = True
                ev.tripped_night = True
            elif rs.occupancy == "people":
                ev.on_since = rs.since
                ev.evidence = rs.last_people_time or rs.since
            self.evals[rid] = ev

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

    def room_sensor_signals(
        self, room: RoomConfig, now: datetime
    ) -> tuple[bool | None, bool | None]:
        """Return (esp_occ, motion_evidence) obeying night_pir exclusion (spec 8.1)."""
        night = self.in_sensor_night(now)
        esp_vals: list[bool | None] = []
        mot_vals: list[bool | None] = []
        for sid in room.sensors:
            scfg = self.config.sensors[sid]
            srd = self.sensor_readings.get(sid)
            if srd is None:
                esp_vals.append(None)
                mot_vals.append(None)
                continue
            esp_vals.append(srd.occupancy)
            if scfg.pir is not None and not (night and scfg.night_pir_ignore):
                mot_vals.append(srd.pir)
            if scfg.track is not None:
                mot_vals.append(srd.track)
        return self._combine(esp_vals), self._combine(mot_vals)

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

        # 04:00 resets presence latch (spec 8.2)
        if self._last_clock is not None:
            prev_local = (
                self._last_clock.astimezone(loc.tz)
                if self._last_clock.tzinfo
                else self._last_clock.replace(tzinfo=loc.tz)
            )
            reset_today = datetime.combine(
                local_now.date(), datetime.min.time().replace(hour=4), tzinfo=loc.tz
            )
            if prev_local < reset_today <= local_now:
                house.presence_latch = False
                house.phone_came_home_while_latched = False
        self._last_clock = now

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
                        house.phone_came_home_while_latched = False

        # Presence latch: set if any home_if_occupied room is people while no phone Home
        if not self.any_phone_home():
            for rid in self.config.home_if_occupied:
                rs = self.state.rooms.get(rid)
                if rs is not None and rs.occupancy == "people":
                    house.presence_latch = True
                    house.phone_came_home_while_latched = False
                    break

        home_entered = (not old_home) and house.home
        home_exited = old_home and (not house.home)

        # House goes Away: clear overrides in vacant sensor rooms (spec 6)
        if home_exited or (old_eff and not self.effectively_home()):
            for rid, room in self.config.rooms.items():
                rs = self.state.rooms[rid]
                if room.source == "sensor" and rs.occupancy == "vacant":
                    clear_room_overrides(room, self.state)

        # Arrival lighting (spec 8.5): Home edge after dark, arrival: true, not occupied
        if home_entered and sun_elevation(local_now, location=loc) < 0.0:
            for rid, room in self.config.rooms.items():
                if not room.enabled or not room.arrival or room.source != "sensor":
                    continue
                rs = self.state.rooms[rid]
                if rs.occupancy == "vacant":
                    profile = self.config.profiles[room.profile]
                    rs.occupancy = "people"
                    rs.since = now
                    rs.last_people_time = now
                    rs.arrival_end_time = now + profile.off_delay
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
    ) -> list[OccupancyEvent]:
        """Evaluate sensor room occupancy for one tick/event."""
        rs = self.state.rooms[room.id]
        ev = self.evals[room.id]
        profile = self.config.profiles[room.profile]
        esp, motion = self.room_sensor_signals(room, now)
        night = self.in_sensor_night(now)
        events: list[OccupancyEvent] = []

        # Degraded handling (spec 8.4)
        if esp is None:
            if ev.unknown_since is None:
                ev.unknown_since = now
            if not rs.degraded and (now - ev.unknown_since).total_seconds() >= UNKNOWN_DEGRADED_SEC:
                rs.degraded = True
                rs.degraded_since = now
            if rs.degraded and rs.degraded_since is not None:
                if (now - rs.degraded_since) >= DEGRADED_VACANT_AFTER and rs.occupancy != "vacant":
                    old = rs.occupancy
                    take_vacancy_snapshot(room, now, current_levels, self.config, self.state)
                    clear_room_overrides(room, self.state)
                    rs.occupancy = "vacant"
                    rs.since = now
                    rs.walk_in_level = None
                    events.append(
                        OccupancyEvent(room.id, old, "vacant", "degraded_timeout")
                    )
            return events
        else:
            ev.unknown_since = None
            if rs.degraded:
                rs.degraded = False
                rs.degraded_since = None

        if awaiting_reread:
            # Wait for sensors to re-read within 30 s after restart (spec 5)
            ev.last_esp = esp
            ev.last_motion = motion
            return events

        # Track on_since and motion evidence
        if esp is True and ev.last_esp is not True:
            ev.on_since = now
        if esp is not True:
            ev.on_since = None
        if esp is False:
            ev.tripped = False
            ev.tripped_night = False
            ev.restore_since = None

        untrip = False
        if ev.tripped and ev.tripped_night:
            if motion is True:
                if ev.restore_since is None:
                    ev.restore_since = now
                if (now - ev.restore_since).total_seconds() >= RESTORE_HOLD_SEC:
                    ev.tripped = False
                    ev.tripped_night = False
                    ev.restore_since = None
                    ev.evidence = now
                    untrip = True
            else:
                ev.restore_since = None
        elif motion is True and ev.last_motion is not True:
            ev.evidence = now
            if ev.tripped:
                ev.tripped = False
                untrip = True
        elif motion is True and night:
            ev.evidence = now

        ev.last_esp = esp
        if motion is not None:
            ev.last_motion = motion

        # Stuck check -> uncertain (spec 8.1)
        limit_min = (
            self.config.sensor_night.stuck.total_seconds() / 60.0
            if (night and self.config.sensor_night is not None)
            else DAY_STUCK_MIN
        )
        if limit_min > 0 and esp is True and not ev.tripped and ev.on_since is not None:
            base = ev.on_since
            if ev.evidence is not None and ev.evidence > base:
                base = ev.evidence
            if (now - base).total_seconds() >= limit_min * 60.0:
                ev.tripped = True
                ev.tripped_night = night
                ev.restore_since = None

        robot_present = bool(room.robot is not None and self.robot_in_room.get(room.id, False))
        old_occ = rs.occupancy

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
        if esp is True and not ev.tripped:
            # Active presence
            rs.arrival_end_time = None
            rs.robot_gone_time = None
            if old_occ != "people":
                rs.occupancy = "people"
                rs.since = now
                rs.last_people_time = now
                if old_occ in ("vacant", "robot") and profile.fixed_while_occupied:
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

        if esp is True and ev.tripped:
            # Stuck -> uncertain (spec 8.1)
            if old_occ != "uncertain":
                rs.occupancy = "uncertain"
                rs.since = now
                events.append(OccupancyEvent(room.id, old_occ, "uncertain", "stuck"))
            else:
                if rs.since is not None and (now - rs.since) >= profile.uncertain_off:
                    if robot_present:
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

        # esp is False (sensor clear)
        # Keep arrival hold if arrival_end_time is still active
        if rs.arrival_end_time is not None and now < rs.arrival_end_time:
            return events

        if old_occ in ("people", "uncertain"):
            # SPEC-QUESTION 3: sensor clear from uncertain goes to clearing (runs off_delay)
            if old_occ == "people":
                rs.last_people_time = now
            rs.occupancy = "clearing"
            rs.since = now
            events.append(OccupancyEvent(room.id, old_occ, "clearing", "sensors_clear"))
            return events

        if old_occ == "clearing":
            delay = effective_off_delay(room, now, self.config, self.state)
            if rs.since is not None and (now - rs.since) >= delay:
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
                    lux = self.room_lux(room, room.robot.lux_sensor)
                    rs.robot_dark_latch = bool(lux is not None and lux < room.robot.dark)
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
                first_lt = room.enabled_lights[0]
                curr = current_levels.get(first_lt.id, 0)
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
