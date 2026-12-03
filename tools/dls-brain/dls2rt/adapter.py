"""Convert the shared ESPHome subscription into independent core inputs."""

from collections import defaultdict, deque
from dataclasses import dataclass, field, replace
import json
import math
import re
import time
from typing import Protocol

from dls.brain import RobotEvent, SensorEvent, SensorLostEvent

TARGET_ENTITY = re.compile(r"(?:^|_)target_?([1-3])_(x|y|speed)$")
POSITION_SCALE = {"": 0.001, "mm": 0.001, "cm": 0.01, "m": 1}
TARGET_LOG_INTERVAL_S = 10


class SensorSource(Protocol):
    def attach(self, watcher): ...


class FP300Source(SensorSource):
    def attach(self, watcher):
        """Reserved for a future Zigbee or Matter source."""


def sensor_hosts_from_env(raw):
    if not raw:
        return {}
    try:
        hosts = json.loads(raw)
    except ValueError:
        raise ValueError("DLS2_SENSOR_HOSTS must be a JSON object") from None
    if not isinstance(hosts, dict):
        raise ValueError("DLS2_SENSOR_HOSTS must be a JSON object")
    return hosts


@dataclass
class RadarTarget:
    readings: dict = field(default_factory=dict)
    positions: deque = field(default_factory=deque)
    movement_origin: float = float("-inf")
    last_log: float = float("-inf")
    speed_unit: str = ""

    def reset_motion(self):
        self.positions.clear()
        self.movement_origin = float("-inf")

    def sample(self, now, cutoff, distance):
        position = (self.readings.get("x"), self.readings.get("y"))
        if None in position or position == (0, 0):
            self.reset_motion()
            return False
        while self.positions and self.positions[0][0] < cutoff:
            self.positions.popleft()
        if self.positions and self.positions[-1][1] == position:
            self.positions[-1] = (now, position)
        else:
            for at, previous in reversed(self.positions):
                if at <= self.movement_origin:
                    break
                if round(math.dist(position, previous), 9) > distance:
                    self.movement_origin = at
                    break
            self.positions.append((now, position))
        return self.movement_origin >= cutoff


@dataclass
class Radar:
    targets: dict = field(default_factory=dict)
    occupancy: bool | None = None
    track: bool | None = None
    moving: bool = False

    def reset_motion(self):
        self.moving = False
        for target in self.targets.values():
            target.reset_motion()

    def readings(self):
        occupancy = True if self.track else self.occupancy
        if occupancy is None:
            occupancy = self.track
        return {"occupancy": occupancy, "track": self.track and self.moving}


@dataclass
class Device:
    fields: dict
    values: dict
    missing: set
    lux_entities: set
    lost: bool = False
    radar: Radar | None = None


class SensorAdapter(SensorSource):
    def __init__(self, config, sensor_hosts, emit, *, alert=lambda message, active: None,
                 log_target=lambda **fields: None, monotonic=time.monotonic,
                 track_distance_m=0.3, track_window_s=60):
        if not all(math.isfinite(value) and value > 0 for value in (track_distance_m, track_window_s)):
            raise ValueError("DLS2 tracking distance and window must be finite and positive")
        self.emit, self.alert = emit, alert
        self.log_target, self.monotonic = log_target, monotonic
        self.track_distance_m, self.track_window_s = track_distance_m, track_window_s
        self.alerts = set()
        self.hosts = {}
        self.by_host = defaultdict(dict)
        self.host_keys = {}
        for sid, sensor in config.sensors.items():
            entry = sensor_hosts.get(sid)
            host = entry.get("host") if isinstance(entry, dict) else None
            key = entry.get("key", "") if isinstance(entry, dict) else ""
            if (not isinstance(host, str) or not host or host.startswith("<")
                    or any(c.isspace() for c in host) or not isinstance(key, str)):
                self._set_alert(f"Sensor {sid} has no valid DLS2_SENSOR_HOSTS entry", True)
                continue
            if self.host_keys.setdefault(host, key) != key:
                self._set_alert(f"Sensor {sid} has a conflicting ESPHome key", True)
                continue
            self.hosts[sid] = host
            config.sensors[sid] = replace(sensor, host=host)
            fields = defaultdict(list)
            for name, oid in (("occupancy", sensor.presence), ("pir", sensor.pir), ("track", sensor.track)):
                if oid:
                    fields[oid].append(name)
            self.by_host[host][sid] = Device(fields, {}, set(), set(), radar=Radar() if sensor.track else None)

    def attach(self, watcher):
        for host, key in self.host_keys.items():
            watcher.add_device(host, key)
        watcher.listeners.append(self)

    def _set_alert(self, message, active):
        if active == (message in self.alerts):
            return
        if active:
            self.alerts.add(message)
        else:
            self.alerts.discard(message)
        self.alert(message, active)

    def on_up(self, host):
        for device in self.by_host.get(host, {}).values():
            device.values.clear()
            device.missing.clear()
            device.lux_entities.clear()
            device.lost = False
            if device.radar is not None:
                device.radar.occupancy = device.radar.track = None
                device.radar.reset_motion()
                for target in device.radar.targets.values():
                    target.readings.clear()

    def on_entities(self, host, binary_entities, lux_entities):
        for sid, device in self.by_host.get(host, {}).items():
            device.lux_entities = set(lux_entities)
            self._set_alert(f"Sensor {sid} has multiple lx entities", len(lux_entities) > 1)
            device.missing = device.fields.keys() - binary_entities
            if device.missing:
                self._lose(sid, device)

    def _lose(self, sid, device):
        if not device.lost:
            device.lost = True
            self.emit(SensorLostEvent(sid))

    def on_down(self, host):
        for sid, device in self.by_host.get(host, {}).items():
            device.values.clear()
            self._lose(sid, device)

    def on_missing(self, host, object_id):
        target_entity = TARGET_ENTITY.search(object_id)
        for sid, device in self.by_host.get(host, {}).items():
            if target_entity and device.radar is not None:
                slot, axis = target_entity.groups()
                target = device.radar.targets.get(slot)
                if target is not None:
                    target.readings.pop(axis, None)
                    if axis != "speed":
                        target.reset_motion()
                continue
            if object_id not in device.fields and device.lux_entities != {object_id}:
                continue
            device.missing.add(object_id)
            for name in device.fields.get(object_id, ("lux",)):
                device.values.pop(name, None)
                if device.radar is not None and name in ("occupancy", "track"):
                    setattr(device.radar, name, None)
                    if name == "track":
                        device.radar.reset_motion()
                        device.values.pop("occupancy", None)
            self._lose(sid, device)

    def on_state(self, host, object_id, value, unit):
        target_entity = TARGET_ENTITY.search(object_id)
        if value is None:
            if target_entity or unit in (None, "lx"):
                self.on_missing(host, object_id)
            return
        for sid, device in self.by_host.get(host, {}).items():
            if target_entity and device.radar is not None:
                if not isinstance(value, (int, float)) or not math.isfinite(value):
                    self.on_missing(host, object_id)
                    return
                slot, axis = target_entity.groups()
                if slot not in device.radar.targets:
                    device.radar.targets[slot] = RadarTarget()
                target = device.radar.targets[slot]
                if axis == "speed":
                    target.speed_unit = unit or ""
                else:
                    scale = POSITION_SCALE.get(unit or "")
                    if scale is None:
                        self.on_missing(host, object_id)
                        return
                    value_in_m = value * scale
                    target.readings[axis] = value_in_m
                    if target.readings.get("x") == target.readings.get("y") == 0:
                        target.reset_motion()
                    continue
                target.readings[axis] = value
                continue
            if unit == "lx":
                if not isinstance(value, (int, float)) or not math.isfinite(value):
                    continue
                device.lux_entities.add(object_id)
                if len(device.lux_entities) > 1:
                    self._set_alert(f"Sensor {sid} has multiple lx entities", True)
                    device.missing.difference_update(device.lux_entities - device.fields.keys())
                    if device.values.pop("lux", None) is not None:
                        self._lose(sid, device)
                    self._update(sid, device, {})
                    continue
                fields, value = ("lux",), float(value)
            else:
                if unit is not None:
                    continue
                fields = device.fields.get(object_id, ())
                if not fields:
                    continue
            device.missing.discard(object_id)
            readings = {}
            for name in fields:
                if device.radar is not None and name in ("occupancy", "track"):
                    setattr(device.radar, name, value)
                    if name == "track" and not value:
                        device.radar.reset_motion()
                    readings.update(device.radar.readings())
                else:
                    readings[name] = value
            self._update(sid, device, readings)

    def on_tick(self, host):
        now = self.monotonic()
        cutoff = now - self.track_window_s
        for sid, device in self.by_host.get(host, {}).items():
            radar = device.radar
            if radar is None:
                continue
            moving = False
            for slot, target in radar.targets.items():
                if radar.track and target.sample(now, cutoff, self.track_distance_m):
                    moving = True
                if target.readings and now - target.last_log >= TARGET_LOG_INTERVAL_S:
                    target.last_log = now
                    self.log_target(sensor=sid, input="ld2450_target", target=slot,
                                    x_m=target.readings.get("x"), y_m=target.readings.get("y"),
                                    speed=target.readings.get("speed"), speed_unit=target.speed_unit)
            if moving != radar.moving:
                radar.moving = moving
                self._update(sid, device, radar.readings())

    def _update(self, sid, device, readings):
        updated = {}
        for name, reading in readings.items():
            if reading is None:
                continue
            old = device.values.get(name)
            if old is None or (round(abs(reading - old), 9) >= 1 if name == "lux" else reading != old):
                device.values[name] = updated[name] = reading
        if device.lost:
            if device.missing:
                return
            device.lost = False
            updated = device.values
        for name, reading in updated.items():
            self.emit(SensorEvent(sid, **{name: reading}))


class RobotAdapter:
    def __init__(self, config, emit):
        self.rooms = {room.id: room.robot.name for room in config.rooms.values() if room.robot}
        self.emit = emit
        self.previous = {}

    def update(self, room_value):
        for rid, name in self.rooms.items():
            active = room_value(name)
            if active is not None and active != self.previous.get(rid):
                self.previous[rid] = active
                self.emit(RobotEvent(rid, active))
