"""Occupancy state machine for sensor rooms, assumed rooms, wake, arrival, robot, and house Home/Away.

Presence night-path rewrite v4.2 (docs/presence-night-rewrite-spec.md, section 7.2): sensor rooms follow the shared
presence core (`dls.presence_core`). A core `on` edge makes the room `people` in the same step, a `release` edge
starts `clearing` for the profile off delay, and an on-edge during `clearing` returns it to `people`. When all of
a room's sensors have been down for 3 min the core reports `to_fallback`: the room then runs as an assumed room
with its optional `hours` (nothing automatic without them) until `to_sensor`. The core owns the only timer (that
3 min drop grace); this module adds none for sensors.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging

from dls.config import HouseConfig, RoomConfig
from dls.curve import sun_elevation
from dls.model import desired
from dls.override import (
    clear_room_overrides,
    effective_off_delay,
    expire_assumed_overrides,
    is_in_hours,
    take_vacancy_snapshot,
)
from dls.presence_core import Edge, PresenceCore, RoomSpec, SensorSpec
from dls.state import OverrideRecord, PersistedState
from dls.wake import made_in_wake, wake_time, wake_withdrawn

LOGGER = logging.getLogger("dls.presence")

AWAY_DEBOUNCE = timedelta(minutes=5)
ARRIVAL_FORCED_HOME = timedelta(minutes=15)
ROBOT_GONE_DELAY = timedelta(seconds=90)
# Arrival lighting (spec 8.5) keeps the lights up this long for someone who has not been seen yet. It used to borrow
# the room's off delay (20 min in the living room); with no off delay (2026-12-20) it has its own value.
ARRIVAL_HOLD = timedelta(minutes=20)

# Entity names used inside the core (the adapter maps the ESPHome object ids onto these fields).
CORE_PIR = "pir"
CORE_PRESENCE = "occupancy"


def _is_hand_off(ov: OverrideRecord) -> bool:
    """A light switched off by hand, not by a scene."""
    return ov.is_off and ov.kind != "scene"


@dataclass
class SensorReading:
    occupancy: bool | None = None
    pir: bool | None = None
    lux: float | None = None


@dataclass
class OccupancyTransition:
    """An internal room state change the brain acts on (walk-in, vacancy, robot...)."""

    room_id: str
    old_state: str
    new_state: str
    reason: str
    snapshot_levels: dict[int, int] | None = None


@dataclass(frozen=True)
class OccupancyEvent:
    """Published occupancy record (judge_night INTERFACE): every core edge, state change and hold-reason
    change. `edge` is the core edge kind (`on`, `release`, `to_fallback`, `to_sensor`) or None."""

    time: datetime
    room_id: str
    state: str
    reason: str
    edge: str | None = None


def _utc(t: float) -> datetime:
    return datetime.fromtimestamp(t, tz=timezone.utc)


class OccupancyManager:
    """Drives occupancy transitions for all rooms and house Home/Away."""

    def __init__(self, config: HouseConfig, state: PersistedState) -> None:
        self.config = config
        self.state = state
        self.sensor_readings: dict[str, SensorReading] = {
            sid: SensorReading() for sid in config.sensors
        }
        self.phone_states: dict[str, bool] = {}
        sensor_rooms = [room for room in config.rooms.values() if room.source == "sensor"]
        self.core_sensors = {sid for room in sensor_rooms for sid in room.sensors}
        specs = []
        for sid in sorted(self.core_sensors):
            scfg = config.sensors[sid]
            specs.append(SensorSpec(
                sensor_id=sid,
                sensor_class=scfg.sensor_class,
                pir=CORE_PIR if scfg.pir and scfg.sensor_class != "nopos-nopir" else None,
                presence=CORE_PRESENCE,
            ))
        self.core_room_ids = {room.id for room in sensor_rooms}
        self.core = PresenceCore(
            [RoomSpec(room.id, tuple(room.sensors)) for room in sensor_rooms],
            specs,
            log=LOGGER.warning,
        )
        self.pending_edges: dict[str, list[Edge]] = {}
        self.kept_holds: dict[str, datetime | None] = {}  # the brain shares `VolatileState.kept_holds`
        self.occupancy_events: list[OccupancyEvent] = []
        self._published: dict[str, tuple[str, str]] = {}

    # ------------------------------------------------------------------ published events
    def _publish(
        self, room_id: str, now: datetime, state: str, reason: str, edge: str | None = None,
    ) -> None:
        key = (state, reason)
        if edge is None and self._published.get(room_id) == key:
            return
        self._published[room_id] = key
        self.occupancy_events.append(OccupancyEvent(now, room_id, state, reason, edge))

    def _collect(self, edges: list[Edge]) -> None:
        for edge in edges:
            self.pending_edges.setdefault(edge.room, []).append(edge)

    def take_edges(self, room_id: str) -> list[Edge]:
        return self.pending_edges.pop(room_id, [])

    @property
    def alerts(self) -> set[str]:
        return self.core.alerts

    # ------------------------------------------------------------------ sensor inputs
    def update_sensor(
        self, sid: str, now: datetime, *, occupancy: bool | None = None,
        pir: bool | None = None, lux: float | None = None,
    ) -> None:
        reading = self.sensor_readings[sid]
        cfg = self.config.sensors[sid]
        if occupancy is not None:
            reading.occupancy = occupancy
        if pir is not None:
            reading.pir = pir
        if lux is not None:
            reading.lux = lux
        if sid in self.core_sensors:
            t = now.timestamp()
            if pir is not None and cfg.pir:
                self._collect(self.core.on_binary(sid, CORE_PIR, pir, t))
            if occupancy is not None:
                self._collect(self.core.on_binary(sid, CORE_PRESENCE, occupancy, t))

    def sensor_unknown(self, sid: str, now: datetime, fields: tuple[str, ...]) -> None:
        """A declared entity reads unknown (`missing_state`): the sensor is down (spec 4.4)."""
        reading = self.sensor_readings[sid]
        t = now.timestamp()
        for name in fields:
            if name == "lux":
                reading.lux = None
            elif name == "pir":
                reading.pir = None
                if sid in self.core_sensors and self.config.sensors[sid].pir:
                    self._collect(self.core.on_binary(sid, CORE_PIR, None, t))
            elif name == "occupancy":
                reading.occupancy = None
                if sid in self.core_sensors:
                    self._collect(self.core.on_binary(sid, CORE_PRESENCE, None, t))

    def link(self, sid: str, up: bool, now: datetime, entities: set[str] | frozenset[str] | None = None) -> None:
        """Sensor link up / down. `entities` lists the declared fields ("pir", "occupancy") the device has."""
        if not up:
            self.sensor_readings[sid] = SensorReading()
        if sid in self.core_sensors:
            self._collect(self.core.on_link(sid, up, set(entities) if entities is not None else None, now.timestamp()))

    def tick(self, now: datetime, *, grace: bool = True) -> None:
        """Begin the start-up wait once, expire its ceiling and advance the 3 min drop grace."""
        t = now.timestamp()
        self.core.begin(t)
        self._collect(self.core.tick(t, grace=grace))

    # ------------------------------------------------------------------ room queries
    def room_mode(self, room: RoomConfig) -> str:
        return self.core.verdict(room.id).mode if room.id in self.core_room_ids else "sensor"

    def room_lux(self, room: RoomConfig) -> float | None:
        """The room's own sensor lux (spec 7.4): the first of its sensors that has a reading."""
        for sid in room.sensors:
            srd = self.sensor_readings.get(sid)
            if srd is not None and srd.lux is not None:
                return srd.lux
        return None

    def effectively_home(self) -> bool:
        return self.state.house.home or self.state.house.presence_latch

    def any_phone_home(self) -> bool:
        if not self.phone_states:
            return self.state.house.home and self.state.house.away_since is None
        return any(self.phone_states.values())

    def wake_window(
        self, room: RoomConfig, now: datetime
    ) -> tuple[bool, datetime | None, datetime | None]:
        """Return (active, ramp start, hold end) of today's wake, all None without one (`dls.wake.wake_time`)."""
        loc = self.config.location
        local_now = now.astimezone(loc.tz) if now.tzinfo else now.replace(tzinfo=loc.tz)
        wake = wake_time(room, local_now.date(), self.config, self.state)
        if wake is None:
            return (False, None, None)
        return (wake.ramp_start <= local_now < wake.hold_end, wake.ramp_start, wake.hold_end)

    def update_house_presence(
        self,
        now: datetime,
        current_levels: dict[int, int],
        arrival_trigger: bool = False,
    ) -> tuple[bool, bool, list[OccupancyTransition]]:
        """Update house Home/Away, debounce, arrival, and presence latch.

        Returns (home_entered_edge, home_exited_edge, room_events).
        """
        loc = self.config.location
        local_now = now.astimezone(loc.tz) if now.tzinfo else now.replace(tzinfo=loc.tz)
        house = self.state.house
        old_home = house.home
        old_eff = self.effectively_home()
        events: list[OccupancyTransition] = []

        reset = local_now.replace(hour=4, minute=0, second=0, microsecond=0)
        if local_now < reset:
            reset -= timedelta(days=1)
        if house.presence_latch_at is not None and house.presence_latch_at < reset:
            house.presence_latch = False
            house.presence_latch_at = None
            house.phone_came_home_while_latched = False

        # /arrival forces household Home for 15 min (OR9): the phones and the Away debounce are not consulted.
        if arrival_trigger:
            house.forced_home_until = now + ARRIVAL_FORCED_HOME
        forced = house.forced_home_until is not None and now < house.forced_home_until
        if not forced:
            house.forced_home_until = None
        any_home = self.any_phone_home() or forced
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
                if rid in self.core_room_ids and not self.core.started(rid):
                    continue  # not started: the saved `people` does not say anyone is there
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
                if (
                    rs is not None and room.source == "sensor" and rs.occupancy == "vacant"
                    and not self.holds_kept(rid)  # someone is still there, as in a `people` room
                    # Not started: nobody has been read yet. The start-up rule settles its holds (4.3).
                    and not (rid in self.core_room_ids and not self.core.started(rid))
                ):
                    self._settle_holds(room, now)

        # Arrival lighting (spec 8.5): Home edge after dark, arrival: true, not occupied
        if home_entered and sun_elevation(local_now, location=loc) < 0.0:
            for rid, room in self.config.rooms.items():
                if rid not in self.state.rooms or not room.arrival or room.source != "sensor":
                    continue
                rs = self.state.rooms[rid]
                if rid in self.core_room_ids and (
                    self.core.mode(rid) == "fallback" or not self.core.started(rid)
                ):
                    continue  # a room in fallback runs the assumed rules; one not started has no state yet
                if self.holds_kept(rid):
                    continue  # occupied: arrival must not light what a person there switched off
                if rs.occupancy == "vacant":
                    rs.occupancy = "people"
                    rs.since = now
                    rs.last_people_time = now
                    rs.arrival_end_time = now + ARRIVAL_HOLD
                    events.append(
                        OccupancyTransition(
                            room_id=rid,
                            old_state="vacant",
                            new_state="people",
                            reason="arrival",
                        )
                    )
                    self._publish(rid, now, "people", "arrival")

        return (home_entered, home_exited, events)

    # ------------------------------------------------------------------ sensor rooms
    def _to_vacant(
        self, room: RoomConfig, now: datetime, current_levels: dict[int, int], robot_present: bool,
        reason: str, robot_reason: str, *, since: datetime | None = None,
    ) -> OccupancyTransition:
        """`since` is the instant the room became vacant when the step ran later than that (the off delay's end)."""
        rs = self.state.rooms[room.id]
        old = rs.occupancy
        rs.clearing_delay = None
        rs.arrival_end_time = None
        if robot_present:
            # An arrival timeout never saw the room occupied: keep hand-off holds while the sensor cannot say empty.
            if reason == "arrival_timeout":
                self._settle_holds(room, now)
            else:
                clear_room_overrides(room, self.state)
            rs.occupancy = "robot"
            rs.since = now
            rs.walk_in_level = None
            # SPEC-QUESTION 7: robot entered while room was already occupied, so latch dark=True
            rs.robot_dark_latch = True
            rs.robot_gone_time = None
            return OccupancyTransition(room.id, old, "robot", robot_reason)
        take_vacancy_snapshot(room, now, current_levels, self.config, self.state)
        if reason == "arrival_timeout":
            self._settle_holds(room, now)
        else:
            clear_room_overrides(room, self.state)
        rs.occupancy = "vacant"
        rs.since = since or now
        rs.walk_in_level = None
        return OccupancyTransition(room.id, old, "vacant", reason)

    def start_room(
        self, room: RoomConfig, lights_on: bool, now: datetime,
        saved_clearing: tuple[datetime, timedelta] | None = None,
    ) -> list[Edge]:
        """Start-up from the real light level and the real sensor presence (spec 4.3, OR16). The saved state never
        says a room is lit: lights on with presence continue the lit period (no edge); anything else is not lit.
        `saved_clearing` (start, length) is the off delay the saved state had running: with lights on and no
        presence it continues for its remaining time, holds included."""
        edges = self.core.start({room.id: lights_on}, now.timestamp())
        self._collect(edges)
        self._settle_room(room, now, saved_clearing if lights_on else None)
        return edges

    def resume_room(self, room: RoomConfig, lights_on: bool, now: datetime) -> list[Edge]:
        """Apply the start-up rule again after a sensor returns from fallback (spec 4.4)."""
        edges = self.core.resume(room.id, lights_on, now.timestamp())
        self._collect(edges)
        self._settle_room(room, now)
        return edges

    def _settle_room(
        self, room: RoomConfig, now: datetime, saved_clearing: tuple[datetime, timedelta] | None = None,
    ) -> None:
        """Set the saved room state from the core's verdict after a start or a return (no edge, no transition)."""
        rs = self.state.rooms[room.id]
        rs.clearing_delay = None
        rs.arrival_end_time = None
        self.kept_holds.pop(room.id, None)
        verdict = self.core.verdict(room.id)
        if verdict.occupied:
            if rs.occupancy != "people":
                rs.occupancy = "people"
                rs.since = now
                rs.last_people_time = now
            self._publish(room.id, now, "people", verdict.reason)
        elif rs.occupancy == "robot" and room.robot is not None and rs.robot_present:
            # The robot is still in the room (saved robot state, spec 4.3 OR7): its light stays on.
            self._publish(room.id, now, "robot", "robot")
        elif saved_clearing is not None and now < saved_clearing[0] + saved_clearing[1]:
            # The saved off delay is still running at the current time (OR16): it goes on for its remaining time
            # with its holds. A presence rise in that time returns the room to `people` (4.2).
            rs.occupancy = "clearing"
            rs.since, rs.clearing_delay = saved_clearing
            self._publish(room.id, now, "clearing", "vacant")
        else:
            if rs.occupancy in ("people", "clearing", "robot", "wake"):
                rs.occupancy = "vacant"
                rs.since = now
                rs.walk_in_level = None
            # A room judged vacant clears its holds; the vacancy fade then follows (spec 4.3). Hand-off holds stay
            # until a sensor has reported no presence: the lights are off then, and no release edge will come.
            self._settle_holds(room, now)
            self._publish(room.id, now, rs.occupancy, "vacant")

    def holds_kept(self, room_id: str) -> bool:
        return room_id in self.kept_holds

    def cannot_say_empty(self, room_id: str) -> bool:
        """True when a sensor room cannot say it is empty: presence, sensors down/unseen/unknown, or not started."""
        return room_id in self.core_room_ids and (
            self.core.holding(room_id) or not self.core.started(room_id)
        )

    def _offs_during_wake(self, room: RoomConfig, now: datetime) -> set[int]:
        """The lights switched off by hand during today's wake, while today still has a wake that could light them:
        also one whose ramp has since moved later. In a dark room (start, return from fallback, or kept holds), a
        sensor reporting nobody does not end these holds; a normal release after the room was occupied still clears
        them (spec 4.3). They end with `hold_until`, with the alarm removed, and by Away: an ended day, or Away
        while no wake runs."""
        active, _, hold_end = self.wake_window(room, now)
        day = now.astimezone(self.config.location.tz).date()
        if (
            hold_end is None or now >= hold_end or not (active or self.effectively_home())
            or self.state.rooms[room.id].wake_ended_day == day.isoformat()
        ):
            return set()
        return {
            lt.id for lt in room.lights
            if (ov := self.state.overrides.get(lt.id)) is not None and _is_hand_off(ov)
            and made_in_wake(ov, day, self.config)
        }

    def _settle_holds(self, room: RoomConfig, now: datetime) -> None:
        """Clear the holds of a room that is not lit. Hand-off holds stay while the sensors report presence or cannot
        say (not reported yet, down or unknown): neither is an empty room. A switch-off made during the running wake
        stays also in an empty room."""
        holding = self.core.holding(room.id)
        during_wake = self._offs_during_wake(room, now)
        # A hold the wake ramp set aside is a saved hand-off hold too: a withdrawn wake gives it back.
        keep = holding and bool(self.state.rooms[room.id].wake_cleared_holds)
        for lt in room.lights:
            ov = self.state.overrides.get(lt.id)
            if ov is None:
                continue
            if (holding and _is_hand_off(ov)) or lt.id in during_wake:
                keep = True
            else:
                del self.state.overrides[lt.id]
                self.state.last_level_cmds.pop(lt.id, None)
        if keep:
            self.kept_holds[room.id] = None

    def _end_kept_holds(self, room: RoomConfig) -> None:
        """Delete the room's hand-off holds, also one made or given back since the start. Other holds stay."""
        if room.id not in self.kept_holds:
            return
        del self.kept_holds[room.id]
        self.state.rooms[room.id].wake_cleared_holds = {}
        for lt in room.lights:
            ov = self.state.overrides.get(lt.id)
            if ov is not None and _is_hand_off(ov):
                del self.state.overrides[lt.id]
                self.state.last_level_cmds.pop(lt.id, None)

    def _end_kept_holds_for_wake(self, room: RoomConfig, now: datetime) -> None:
        """A wake in fallback ends a sensor room's hand-off holds as the sensor-room ramp start does (W1), also one
        that no start or return marked as kept. A switch-off saved as made during today's wake stays."""
        rs = self.state.rooms[room.id]
        day = now.astimezone(self.config.location.tz).date()
        if room.source != "sensor" or rs.wake_session_day == day.isoformat():
            return
        if self.kept_holds.pop(room.id, False) is not False:
            rs.wake_cleared_holds = {}
        for lt in room.lights:
            ov = self.state.overrides.get(lt.id)
            if ov is not None and _is_hand_off(ov) and not made_in_wake(ov, day, self.config):
                del self.state.overrides[lt.id]
                self.state.last_level_cmds.pop(lt.id, None)

    def _step_kept_holds(self, room: RoomConfig, now: datetime, current_levels: dict[int, int]) -> None:
        """The vacancy of a room that has no lit period to release: presence gone for the off delay ends the
        hand-off holds, with the usual snapshot so that a quick return finds them again. A switch-off made during the
        running wake holds that back until the wake ends."""
        if room.id not in self.kept_holds:
            return
        if self.core.is_lit(room.id) or self.state.rooms[room.id].occupancy not in ("vacant", "robot"):
            del self.kept_holds[room.id]  # the room is lit again: the normal rules take over
            return
        if self.core.holding(room.id) or self._offs_during_wake(room, now):
            self.kept_holds[room.id] = None
            return
        gone = self.kept_holds[room.id] or now
        self.kept_holds[room.id] = gone
        if now - gone >= effective_off_delay(room, now, self.config, self.state):
            take_vacancy_snapshot(room, now, current_levels, self.config, self.state)
            self._end_kept_holds(room)

    def wake_claim(self, room: RoomConfig, now: datetime) -> bool:
        """A wake session opens with the sleeper seen (spec 7.3, OR21): the room becomes `people` with no on-edge
        and no light command of its own (the wake sends the light). Returns whether the room is `people`."""
        rs = self.state.rooms[room.id]
        if room.id not in self.core_room_ids or not self.core.wake_claim(room.id, now.timestamp()):
            return rs.occupancy == "people"
        if rs.occupancy != "people":
            rs.occupancy = "people"
            rs.since = now
            rs.last_people_time = now
            rs.clearing_delay = None
            rs.arrival_end_time = None
            self._publish(room.id, now, "people", self.core.verdict(room.id).reason)
        return True

    def enter_fallback(
        self, room: RoomConfig, now: datetime, current_levels: dict[int, int],
    ) -> list[OccupancyTransition]:
        """All sensors have been down for 3 min: run the room as an assumed room (spec 4.4).

        Returns the transitions the brain turns into light commands. A room without `hours` does nothing
        automatic: no transition, lights left as they are."""
        rs = self.state.rooms[room.id]
        rs.clearing_delay = None
        rs.arrival_end_time = None
        # Hand-off holds stay through fallback: a down sensor cannot say that the person has gone. The return
        # applies the start-up rule again, which drops them if nobody is present.
        if room.hours is None:
            rs.occupancy = "vacant"
            rs.since = now
            rs.robot_gone_time = None
            return []
        eff_home = self.effectively_home()
        in_hrs = is_in_hours(room, now, self.config, self.state)
        wake_active, _, _ = self.wake_window(room, now)
        old = rs.occupancy
        if in_hrs and eff_home:
            target = "people"
        elif wake_active and eff_home:
            target = "wake"
        else:
            target = "vacant"
        rs.occupancy = target
        rs.since = now
        rs.walk_in_level = None
        if target == "people":
            rs.last_people_time = now
        elif target == "wake":
            self._end_kept_holds_for_wake(room, now)
        else:
            self._settle_holds(room, now)
        return [OccupancyTransition(room.id, old, target, "fallback")]

    def publish_mode_edge(self, room_id: str, state: str, edge: Edge) -> None:
        """Publish a `to_fallback` / `to_sensor` edge at the time the core gave it."""
        reason = "fallback" if edge.kind == "to_fallback" else self.core.verdict(room_id).reason
        self._published[room_id] = (state, reason)
        self.occupancy_events.append(OccupancyEvent(_utc(edge.t), room_id, state, reason, edge.kind))

    def step_sensor_room(
        self,
        room: RoomConfig,
        now: datetime,
        current_levels: dict[int, int],
        edges: list[Edge],
        *,
        robot_lux: float | None = None,
    ) -> list[OccupancyTransition]:
        """v4.2 sensor room (spec 4.2, 7.2): map presence-core edges onto people / clearing / vacant."""
        rs = self.state.rooms[room.id]
        profile = self.config.profiles[room.profile]
        events: list[OccupancyTransition] = []
        robot_present = room.robot is not None and rs.robot_present

        for edge in edges:
            if edge.kind == "on":
                rs.arrival_end_time = None
                rs.robot_gone_time = None
                if rs.occupancy != "people":
                    old = rs.occupancy
                    rs.occupancy = "people"
                    rs.since = now
                    rs.clearing_delay = None
                    rs.last_people_time = now
                    if old in ("vacant", "robot") and profile.fixed_while_occupied and room.lights:
                        rs.walk_in_level = desired(room.lights[0], now, self.config, "people").level
                    reason = "return" if old == "clearing" else "walk_in"
                    events.append(OccupancyTransition(room.id, old, "people", reason))
                self._publish(room.id, now, "people", edge.reason, "on")
            elif edge.kind == "release":
                if rs.occupancy == "people":
                    rs.last_people_time = now
                    rs.occupancy = "clearing"
                    rs.since = now
                    rs.clearing_delay = effective_off_delay(room, now, self.config, self.state)
                    events.append(OccupancyTransition(room.id, "people", "clearing", "sensors_clear"))
                self._publish(room.id, now, rs.occupancy, edge.reason, "release")

        self._step_kept_holds(room, now, current_levels)
        verdict = self.core.verdict(room.id)
        lit = verdict.occupied

        # Arrival hold (spec 8.5): lights on at a Home edge after dark, kept until the hold ends.
        if rs.arrival_end_time is not None:
            if lit:
                rs.arrival_end_time = None
            elif now >= rs.arrival_end_time:
                rs.arrival_end_time = None
                if rs.occupancy == "people":
                    events.append(self._to_vacant(
                        room, now, current_levels, robot_present, "arrival_timeout", "people_to_robot",
                    ))

        if rs.occupancy == "people" and lit:
            if rs.last_people_time is None or (now - rs.last_people_time) >= timedelta(seconds=60):
                rs.last_people_time = now
        elif rs.occupancy == "clearing":
            delay = rs.clearing_delay
            if delay is None:
                delay = effective_off_delay(room, now, self.config, self.state)
            if rs.since is not None and (now - rs.since) >= delay:
                events.append(self._to_vacant(
                    room, now, current_levels, robot_present, "vacancy", "people_to_robot",
                    since=rs.since + delay,
                ))
        elif room.robot is not None and rs.occupancy in ("vacant", "robot"):
            # Robot handling when vacant or robot (spec 8.5), unchanged
            if robot_present:
                rs.robot_gone_time = None
                if rs.occupancy == "vacant":
                    rs.robot_dark_latch = robot_lux is not None and robot_lux < room.robot.dark
                    rs.occupancy = "robot"
                    rs.since = now
                    events.append(OccupancyTransition(room.id, "vacant", "robot", "robot_enter"))
            elif rs.occupancy == "robot":
                if rs.robot_gone_time is None:
                    rs.robot_gone_time = now
                elif (now - rs.robot_gone_time) >= ROBOT_GONE_DELAY:
                    rs.occupancy = "vacant"
                    rs.since = now
                    rs.robot_dark_latch = False
                    rs.robot_gone_time = None
                    events.append(OccupancyTransition(room.id, "robot", "vacant", "robot_off"))

        if rs.occupancy == "people":
            reason = verdict.reason if lit else "arrival"
        elif rs.occupancy == "robot":
            reason = "robot"
        else:
            reason = "vacant"
        self._publish(room.id, now, rs.occupancy, reason)
        return events

    def step_assumed_room(
        self,
        room: RoomConfig,
        now: datetime,
        current_levels: dict[int, int],
        home_changed: bool = False,
    ) -> list[OccupancyTransition]:
        """Evaluate assumed room occupancy (hours, wake, effectively Home)."""
        rs = self.state.rooms[room.id]
        eff_home = self.effectively_home()
        in_hrs = is_in_hours(room, now, self.config, self.state)
        wake_active, wake_start, _ = self.wake_window(room, now)
        old_occ = rs.occupancy
        events: list[OccupancyTransition] = []

        if in_hrs and eff_home:
            target_occ = "people"
        elif wake_active and eff_home:
            target_occ = "wake"
        else:
            target_occ = "vacant"

        # Detect wake cut short by Away (spec 5 & 7 & 8.3)
        if old_occ == "wake" and target_occ == "vacant":
            if (wake_active and not eff_home) or (eff_home and wake_withdrawn(room, now, self.config, self.state)):
                # Away cut wake short, or the phone alarm was removed or moved: start 5-minute wake early-end fade
                curr = max((current_levels.get(lt.id, 0) for lt in room.lights), default=0)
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

        # Expire overrides when hours end or hold expires (after an early end is recorded: a withdrawn wake's hand
        # hold lasts at least as long as its fade)
        expire_assumed_overrides(room, now, self.config, self.state)

        if target_occ != old_occ:
            if target_occ == "wake":
                self._end_kept_holds_for_wake(room, now)  # acts only on a sensor room, which is in fallback here
            rs.occupancy = target_occ
            rs.since = now
            if target_occ == "people":
                rs.last_people_time = now
            events.append(OccupancyTransition(room.id, old_occ, target_occ, reason))
            self._publish(room.id, now, target_occ, reason)

        return events
