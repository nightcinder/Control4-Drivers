"""Shared presence core for the night-path rewrite (docs/presence-night-rewrite-spec.md v4.2, sections 3 and 4).

Pure module: no I/O, no wall-clock reads, no coordinates or radar targets. DLS 2 (`dls.occupancy` through
`dls2rt.adapter`) feeds it the declared PIR and presence binaries of each sensor, the link state of each sensor and
the real light state at start-up, and publishes the edges it returns.

Rules:
- ON-1: a PIR rise (a known False followed by True) turns a room on, any hour (`xy`, `nopos`).
- ON-2: a presence rise (known False to True) turns a `nopos` / `nopos-nopir` room on. Never an `xy` room.
- The first value of each declared entity after a connect (or after an unknown) is a baseline, never an edge.
- Inside a lit period the room holds while any up sensor reports PIR or presence True and releases at the
  instant every up sensor reports every declared entity False.
- A sensor is down when its link is down (or never came up), when a declared entity is missing from its device, or
  when a declared entity reads unknown. A down sensor gives no on, no hold and no release. A room whose sensors
  are all down keeps its present state for GRACE_S (reason `link_down` / `unknown`), then enters fallback mode
  (`to_fallback`). When a sensor returns and is ready (every declared entity has reported a known value on the new
  connection) the room goes back to sensor rules (`to_sensor`). A declared entity that has not reported
  READY_CEILING_S after the link-up makes the sensor down from that moment (OR8, spec 4.4): it gives no hold, its
  room's grace starts then (fallback after it), a healthy peer can release the room, and a room in fallback stays
  there until the sensor is ready.
- The only timer is that drop grace. `tick()` never emits an on.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

SENSOR_CLASSES = ("xy", "nopos", "nopos-nopir")
GRACE_S = 180.0
STARTUP_CEILING_S = 30.0  # a sensor not connected by then is down (v8 start-up wait)
READY_CEILING_S = 30.0  # a connected sensor whose declared entity has not reported by then is still down (4.4)


class _Unseen:
    """Marker for an entity with no value since the connect (or since it last read unknown)."""

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "UNSEEN"


UNSEEN = _Unseen()


@dataclass(frozen=True)
class SensorSpec:
    sensor_id: str
    sensor_class: str  # "xy" | "nopos" | "nopos-nopir"
    pir: str | None = None
    presence: str | None = None


@dataclass(frozen=True)
class RoomSpec:
    room_id: str
    sensors: tuple[str, ...]


@dataclass(frozen=True)
class RoomVerdict:
    mode: str  # "sensor" | "fallback"
    occupied: bool
    reason: str  # "pir" | "presence" | "link_down" | "unknown" | "fallback" | "vacant"


@dataclass(frozen=True)
class Edge:
    room: str
    kind: str  # "on" | "release" | "to_fallback" | "to_sensor"
    reason: str
    t: float


class _Sensor:
    def __init__(self, spec: SensorSpec) -> None:
        if spec.sensor_class not in SENSOR_CLASSES:
            raise ValueError(f"sensor {spec.sensor_id}: unknown class {spec.sensor_class!r}")
        self.spec = spec
        # link: "unseen" (never connected), "down", "connecting" (link up, inventory not yet known), "up"
        self.link = "unseen"
        self.missing: set[str] = set()
        self.values: dict[str, object] = {}
        self.up_at: float | None = None  # when this connection came up
        self.stale = False  # READY_CEILING_S passed on this connection with a declared entity still unseen
        self.reset()

    def roles(self) -> list[str]:
        out = []
        if self.spec.pir and self.spec.sensor_class != "nopos-nopir":
            out.append("pir")
        if self.spec.presence:
            out.append("presence")
        return out

    def entity(self, role: str) -> str | None:
        return self.spec.pir if role == "pir" else self.spec.presence

    def reset(self) -> None:
        self.values = {role: UNSEEN for role in self.roles()}
        self.stale = False

    @property
    def unseen(self) -> bool:
        return any(v is UNSEEN for v in self.values.values())

    def role_of(self, entity: str) -> str | None:
        for role in self.roles():
            if self.entity(role) == entity:
                return role
        return None

    @property
    def unknown(self) -> bool:
        return any(v is None for v in self.values.values())

    @property
    def down(self) -> bool:
        return self.link != "up" or bool(self.missing) or self.unknown or (self.stale and self.unseen)

    @property
    def ready(self) -> bool:
        """Up, and every declared entity has reported a known value on this connection."""
        return not self.down and not any(v is UNSEEN for v in self.values.values())

    def not_ready_since(self, t: float) -> bool:
        """Connected, but a declared entity has not reported READY_CEILING_S after the link-up."""
        return (
            self.link in ("up", "connecting") and self.up_at is not None and t - self.up_at >= READY_CEILING_S
            and any(v is UNSEEN for v in self.values.values())
        )

    def can_turn_on(self, role: str) -> bool:
        # PIR rises always; a presence rise only for classes with a presence on path (never `xy`).
        return role == "pir" or self.spec.sensor_class in ("nopos", "nopos-nopir")


class _Room:
    def __init__(self, spec: RoomSpec) -> None:
        self.spec = spec
        self.lit = False
        self.mode = "sensor"
        self.started = False
        self.down_since: float | None = None
        self.pending_on: str | None = None  # an on-edge seen before the room's start-up completed
        self.saved_fallback = False  # the saved state had the room in fallback: no new grace at the ceiling
        self.emptied = False  # the sensors reported it empty, and none has reported anyone since


class PresenceCore:
    """Room occupancy from declared PIR and presence entities. Every input takes `t` (seconds, nondecreasing)."""

    def __init__(
        self,
        rooms: dict[str, RoomSpec] | list[RoomSpec],
        sensors: dict[str, SensorSpec] | list[SensorSpec],
        *,
        log: Callable[[str], None] | None = None,
    ) -> None:
        room_list = list(rooms.values()) if isinstance(rooms, dict) else list(rooms)
        sensor_list = list(sensors.values()) if isinstance(sensors, dict) else list(sensors)
        self._log = log or (lambda _msg: None)
        self._sensors: dict[str, _Sensor] = {spec.sensor_id: _Sensor(spec) for spec in sensor_list}
        self._rooms: dict[str, _Room] = {}
        self._sensor_rooms: dict[str, list[str]] = {sid: [] for sid in self._sensors}
        for room in room_list:
            for sid in room.sensors:
                if sid not in self._sensors:
                    raise ValueError(f"room {room.room_id}: unknown sensor {sid!r}")
                self._sensor_rooms[sid].append(room.room_id)
            self._rooms[room.room_id] = _Room(RoomSpec(room.room_id, tuple(room.sensors)))
        self._began = False
        self._began_at: float | None = None
        self._capability: set[str] = set()
        self._now: float | None = None

    # ------------------------------------------------------------------ inputs
    def begin(self, t: float) -> None:
        """First call at start-up. A sensor that has not connected yet gets STARTUP_CEILING_S to do so; it is not
        down, and its room is not ready, until then (spec 4.3 step 4, v8 30 s ceiling)."""
        if self._began:
            return
        self._began = True
        self._began_at = t
        self._refresh_down_since(t)

    def expect_fallback(self, room_ids) -> None:
        """The saved state had these rooms in fallback mode (OR16, spec 4.3 step 5). While none of a room's sensors
        has connected, its 3 min grace counts as already served, so the room resumes fallback when its sensors are
        found down at the start-up ceiling."""
        for rid in room_ids:
            room = self._rooms.get(rid)
            if room is not None:
                room.saved_fallback = True

    def _expire_unseen(self, t: float) -> None:
        """At the ceiling a sensor that never connected is down. Its 3 min grace counts from boot (J16: a sensor
        absent at boot starts its grace at boot), so the room falls back 3 min after start."""
        if self._began_at is None or t - self._began_at < STARTUP_CEILING_S:
            return
        at = self._began_at
        changed = False
        for sensor in self._sensors.values():
            if sensor.link == "unseen":
                sensor.link = "down"
                changed = True
        if changed:
            self._refresh_down_since(at)

    def _expire_not_ready(self, t: float) -> list[Edge]:
        """A connected sensor whose declared entity has not reported READY_CEILING_S after the link-up is down from
        that moment (OR8, spec 4.4): the room's grace counts from then, and a lit room the sensor alone was holding
        (as `unknown`) is released by its up peers."""
        edges: list[Edge] = []
        # In ceiling order: the room's grace starts at its last sensor's ceiling whatever the dict order (spec 4.4).
        due = [(sid, st) for sid, st in self._sensors.items() if not st.stale and st.not_ready_since(t)]
        for sid, st in sorted(due, key=lambda item: item[1].up_at):
            assert st.up_at is not None
            at = st.up_at + READY_CEILING_S
            st.stale = True
            self._refresh_down_since(at)
            for rid in self._sensor_rooms[sid]:
                room = self._rooms[rid]
                if room.mode == "sensor":
                    if room.started:
                        edges.extend(self._maybe_release(room, t))
                    elif room.pending_on is not None and self._present(room) is None:
                        room.pending_on = None
        return edges

    def start(self, rooms_lit: dict[str, bool], t: float) -> list[Edge]:
        """Start-up from real state (spec 4.3, OR7). `rooms_lit` maps a room to "some light is on".

        May be called again for rooms not yet started (the brain starts a room when its snapshot and sensors
        have reported). A room that is already started is left alone."""
        self.begin(t)
        edges: list[Edge] = []
        for rid, flag in rooms_lit.items():
            room = self._rooms.get(rid)
            if room is None or room.started:
                continue
            room.started = True
            edges.extend(self._resume(room, bool(flag), t))
            room.pending_on = None
        return edges

    def resume(self, room_id: str, lights_on: bool, t: float) -> list[Edge]:
        """Apply the start-up rule again for one room (after a return from fallback)."""
        room = self._rooms.get(room_id)
        return self._resume(room, lights_on, t) if room is not None else []

    def wake_claim(self, room_id: str, t: float) -> bool:
        """A wake session opens (spec 7.3, OR20, OR21): a started room in sensor mode whose up sensors report presence
        now is occupied, so its lit period starts without an edge. Returns whether the room is now lit."""
        room = self._rooms.get(room_id)
        if room is None or not room.started or room.mode != "sensor":
            return False
        if not room.lit and self._present(room) is not None:
            room.lit = True
        return room.lit

    def on_binary(self, sensor: str, entity: str, value: bool | None, t: float) -> list[Edge]:
        edges: list[Edge] = []
        st = self._sensors.get(sensor)
        role = st.role_of(entity) if st is not None else None
        if st is None or role is None:
            return edges
        if st.link == "down" or st.link == "unseen" or st.missing:
            return edges
        self._now = t
        if st.link == "connecting":
            st.link = "up"  # a state before the inventory: the connect is usable
        value = None if value is None else bool(value)
        previous = st.values.get(role, UNSEEN)
        st.values[role] = value
        # None -> known and UNSEEN -> known are baselines: only a known False -> True is a rise.
        rising = previous is False and value is True
        self._refresh_down_since(t)
        for rid in self._sensor_rooms[sensor]:
            room = self._rooms[rid]
            if room.mode == "fallback":
                edges.extend(self._maybe_return(room, t))
                continue
            if rising and not st.down and st.can_turn_on(role) and not room.lit:
                if room.started:
                    room.lit = True
                    edges.append(Edge(rid, "on", self._hold_reason(room) or ("pir" if role == "pir" else "presence"), t))
                else:
                    room.pending_on = role
            if room.started:
                edges.extend(self._maybe_release(room, t))
            elif room.pending_on is not None and self._present(room) is None:
                room.pending_on = None
        return edges

    def on_link(self, sensor: str, up: bool, entities: set[str] | frozenset[str] | None, t: float) -> list[Edge]:
        edges: list[Edge] = []
        st = self._sensors.get(sensor)
        if st is None:
            return edges
        cap = f"presence_capability_missing{{sensor={sensor}}}"
        self._now = t
        if up and (entities is None or st.link != "connecting"):
            st.up_at = t
        if not up:
            st.up_at = None
            st.link = "down"
            st.missing = set()
            st.reset()
            self._capability.discard(cap)
        elif entities is None:
            # a new connection whose inventory has not arrived yet
            st.link = "connecting"
            st.missing = set()
            st.reset()
            self._capability.discard(cap)
        else:
            if st.link != "connecting":
                st.reset()  # an inventory with no preceding connect call is a fresh connection
            have = set(entities)
            st.missing = {role for role in st.roles() if st.entity(role) not in have}
            st.link = "up"
            if st.missing:
                if cap not in self._capability:
                    self._capability.add(cap)
                    names = ",".join(sorted(st.entity(role) or role for role in st.missing))
                    self._log(
                        f"presence_capability_missing sensor={sensor} missing={names}: "
                        f"the sensor is down for this connection"
                    )
            else:
                self._capability.discard(cap)
        self._refresh_down_since(t)
        for rid in self._sensor_rooms[sensor]:
            room = self._rooms[rid]
            if room.mode == "fallback":
                edges.extend(self._maybe_return(room, t))
            elif room.started:
                edges.extend(self._maybe_release(room, t))
            elif room.pending_on is not None and self._present(room) is None:
                room.pending_on = None
        return edges

    def tick(self, t: float, *, grace: bool = True) -> list[Edge]:
        """Expire the start-up ceiling, then advance the drop grace (`grace=False` skips it, so the caller can
        start rooms before a grace that ran out during a long gap between steps). Never emits an on."""
        edges: list[Edge] = []
        self._now = t
        self._expire_unseen(t)
        edges.extend(self._expire_not_ready(t))
        if not grace:
            return edges
        for room in self._rooms.values():
            if room.mode != "sensor" or room.down_since is None:
                continue
            if t - room.down_since >= GRACE_S:
                at = room.down_since + GRACE_S
                room.mode = "fallback"
                room.lit = False
                room.pending_on = None
                edges.append(Edge(room.spec.room_id, "to_fallback", "fallback", at))
        return edges

    # ------------------------------------------------------------------ outputs (read-only)
    def verdict(self, room_id: str) -> RoomVerdict:
        room = self._rooms.get(room_id)
        if room is None:
            return RoomVerdict("sensor", False, "vacant")
        if room.mode == "fallback":
            return RoomVerdict("fallback", False, "fallback")
        if not room.lit:
            return RoomVerdict("sensor", False, "vacant")
        reason = self._hold_reason(room)
        return RoomVerdict("sensor", True, reason or "vacant")

    def verdicts(self) -> dict[str, RoomVerdict]:
        return {rid: self.verdict(rid) for rid in self._rooms}

    @property
    def alerts(self) -> set[str]:
        out = set(self._capability)
        out.update(f"presence_sensor_down{{sensor={sid}}}" for sid, st in self._sensors.items() if self._alert_down(st))
        return out

    def is_lit(self, room: str) -> bool:
        r = self._rooms.get(room)
        return bool(r and r.lit)

    def holding(self, room: str) -> bool:
        """A lit room would stay lit now: presence, or sensors down or not yet reported (no release)."""
        r = self._rooms.get(room)
        return bool(r and self._hold_reason(r) is not None)

    def present(self, room: str) -> bool:
        """The sensors report presence now (PIR or presence True on an up sensor), not merely silence."""
        r = self._rooms.get(room)
        return bool(r and self._present(r) is not None)

    def reported_empty(self, room: str) -> bool:
        """The sensors have said the room is empty and none has reported anyone since. A later dropout, which makes
        `holding` true again, takes nothing back."""
        r = self._rooms.get(room)
        return bool(r and r.emptied)

    def mode(self, room: str) -> str:
        return self._rooms[room].mode

    def started(self, room: str) -> bool:
        return self._rooms[room].started

    def room_ready(self, room_id: str) -> bool:
        """Start-up is complete for a room when every declared entity of every sensor has reported a value, or the
        sensor is down (spec 4.3 step 5)."""
        room = self._rooms.get(room_id)
        if room is None:
            return True
        for sid in room.spec.sensors:
            st = self._sensors[sid]
            if st.link in ("connecting", "unseen") or (not st.down and any(v is UNSEEN for v in st.values.values())):
                return False
        return True

    def rise_pending(self, room_id: str) -> bool:
        """A sensor rose before the room started and still reports presence: the start turns it into an on-edge."""
        room = self._rooms.get(room_id)
        return bool(room and not room.started and room.pending_on is not None and self._present(room) is not None)

    def sensor_down(self, sensor: str) -> bool:
        return self._sensors[sensor].down

    def room_down_since(self, room: str) -> float | None:
        return self._rooms[room].down_since

    def sensor_values(self, sensor: str) -> dict[str, bool | None]:
        """Known declared values (`None` when unseen or unknown)."""
        st = self._sensors[sensor]
        return {role: (v if isinstance(v, bool) else None) for role, v in st.values.items()}

    # ------------------------------------------------------------------ internals
    def _alert_down(self, st: _Sensor) -> bool:
        # A sensor not connected by the start-up ceiling is down for the room logic, but it is reported from boot
        # (the runtime holds the alert back during its own start-up grace).
        if self._now is not None and st.not_ready_since(self._now):
            return True  # a declared entity never reported on this connection: still down (spec 4.4)
        return st.down and (st.link != "unseen" or self._began)

    def _up_sensors(self, room: _Room) -> list[_Sensor]:
        return [self._sensors[sid] for sid in room.spec.sensors if not self._sensors[sid].down]

    def _all_down(self, room: _Room) -> bool:
        """Every sensor is down. One that has not connected yet is not down before the start-up ceiling."""
        return all(self._sensors[sid].down and self._sensors[sid].link != "unseen" for sid in room.spec.sensors)

    def _refresh_down_since(self, t: float) -> None:
        for room in self._rooms.values():
            if self._hold_reason(room) is None:  # every sensor change passes here
                room.emptied = True
            elif self._present(room) is not None:
                room.emptied = False
            if not self._began:
                room.down_since = None
                continue
            if self._all_down(room):
                if room.down_since is None:
                    room.down_since = t - GRACE_S if room.saved_fallback else t
            else:
                room.down_since = None
                if any(self._sensors[sid].link == "up" for sid in room.spec.sensors):
                    room.saved_fallback = False

    def _present(self, room: _Room) -> str | None:
        """`pir` / `presence` while any up sensor reports it True."""
        up = self._up_sensors(room)
        if any(st.values.get("pir") is True for st in up):
            return "pir"
        if any(st.values.get("presence") is True for st in up):
            return "presence"
        return None

    def _pending(self, room: _Room) -> bool:
        """An up sensor has a declared entity that has not reported yet."""
        return any(v is UNSEEN for st in self._up_sensors(room) for v in st.values.values())

    def _fault_reason(self, room: _Room) -> str:
        sensors = [self._sensors[sid] for sid in room.spec.sensors]
        if any(st.link != "up" or st.missing for st in sensors):
            return "link_down"
        return "unknown"

    def _hold_reason(self, room: _Room) -> str | None:
        """Reason a lit room is held, or None when nothing holds it."""
        present = self._present(room)
        if present is not None:
            return present
        if not self._up_sensors(room):
            return self._fault_reason(room)
        if self._pending(room):
            return "unknown"
        return None

    def _maybe_release(self, room: _Room, t: float) -> list[Edge]:
        if room.mode != "sensor" or not room.lit:
            return []
        if self._hold_reason(room) is None:
            room.lit = False
            return [Edge(room.spec.room_id, "release", "vacant", t)]
        return []

    def _maybe_return(self, room: _Room, t: float) -> list[Edge]:
        """In fallback mode: a sensor of the room back up and ready returns it to sensor rules (spec 4.4, Fable
        MINOR 1). Until then no value of the new connection counts and the room stays in fallback."""
        if room.mode == "fallback" and any(st.ready for st in self._up_sensors(room)):
            room.mode = "sensor"
            room.lit = False
            room.down_since = None
            return [Edge(room.spec.room_id, "to_sensor", "sensor", t)]
        return []

    def _resume(self, room: _Room, lights_on: bool, t: float) -> list[Edge]:
        """The start-up rule (4.3): lights on and presence continue the lit period without an edge."""
        edges: list[Edge] = []
        room.lit = False
        if room.mode != "sensor":
            return edges
        present = self._present(room)
        if lights_on and self._hold_reason(room) is not None:
            room.lit = True
        elif not lights_on and room.pending_on is not None and present is not None:
            room.lit = True
            edges.append(Edge(room.spec.room_id, "on", present, t))
        return edges
