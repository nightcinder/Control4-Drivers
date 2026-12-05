"""Convert the shared ESPHome subscription into independent core inputs."""

from collections import defaultdict
from dataclasses import dataclass, field, replace
import json
import math
import re
import threading
import time
from typing import Protocol

from dls.brain import RobotEvent, SensorEvent, SensorLinkEvent, SensorLostEvent, SensorUnknownEvent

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
    """LD2450 target readings, kept only for the `ld2450_target` Loki line (tuning evidence, spec 7.2).
    Targets are never an occupancy input."""

    readings: dict = field(default_factory=dict)
    last_log: float = float("-inf")
    speed_unit: str = ""


@dataclass
class Device:
    fields: dict            # object_id -> [field names] ("occupancy", "pir")
    values: dict            # field -> last forwarded value (a lux value for "lux")
    missing: set            # declared object ids the device lacks on this connection
    lux_entities: set
    link: str = "unseen"    # unseen | down | up (a connection is up from on_up)
    unknown: set = field(default_factory=set)   # declared object ids that read unknown
    targets: dict = field(default_factory=dict)


class SensorAdapter(SensorSource):
    """ESPHome states -> brain sensor events (spec 4.3, 4.4, 7.2).

    Every connect is announced with a SensorLinkEvent before any state of that connection, whatever order the
    transport delivers `on_up`, the entity list and the first states. Each declared entity is forwarded on its own:
    a value as SensorEvent, `missing_state` as SensorUnknownEvent. A disconnect is a SensorLostEvent, sent once.
    The presence core decides what they mean; this module holds no occupancy rule."""

    def __init__(self, config, sensor_hosts, emit, *, alert=lambda message, active: None,
                 log_target=lambda **fields: None, monotonic=time.monotonic):
        self.emit, self.alert = emit, alert
        self.log_target, self.monotonic = log_target, monotonic
        self.alerts = set()
        self._alerts_lock = threading.Lock()  # one thread per device, plus the metrics scrape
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
            for name, oid in (("occupancy", sensor.presence), ("pir", sensor.pir)):
                if oid:
                    fields[oid].append(name)
            self.by_host[host][sid] = Device(fields, {}, set(), set())

    def attach(self, watcher):
        for host, key in self.host_keys.items():
            watcher.add_device(host, key)
        watcher.listeners.append(self)

    def _set_alert(self, message, active):
        with self._alerts_lock:
            if active == (message in self.alerts):
                return
            if active:
                self.alerts.add(message)
            else:
                self.alerts.discard(message)
        self.alert(message, active)

    @staticmethod
    def _down_alert(sid):
        return f"presence_sensor_down{{sensor={sid}}}"

    @staticmethod
    def _missing_alert(sid):
        return f"presence_capability_missing{{sensor={sid}}}"

    def _refresh_down_alert(self, sid, device):
        self._set_alert(self._down_alert(sid), device.link != "up" or bool(device.missing) or bool(device.unknown))

    def metrics_text(self):
        """Read-only view for the sensor metrics scrape. It changes no state."""
        lines = []
        for host in sorted(self.by_host):
            for sid in sorted(self.by_host[host]):
                device = self.by_host[host][sid]
                down = device.link != "up" or bool(device.missing) or bool(device.unknown)
                lines.append(f'dls2_sensor_down{{sensor="{sid}"}} {int(down)}')
        with self._alerts_lock:
            current = sorted(self.alerts)
        lines.extend(
            f'dls2_sensor_alert{{name="{message}"}} 1' for message in current
            if message.startswith("presence_capability_missing")
        )
        return "\n".join(lines) + "\n"

    def on_up(self, host):
        for sid, device in self.by_host.get(host, {}).items():
            self._begin_connect(sid, device)

    def _begin_connect(self, sid, device):
        device.values.clear()
        device.missing.clear()
        device.unknown.clear()
        device.lux_entities.clear()
        device.targets.clear()
        device.link = "up"
        self.emit(SensorLinkEvent(sid, True, None))
        # a connect with no inventory yet is not proven good: the down alert stays until the inventory or a
        # first state arrives

    def on_entities(self, host, binary_entities, lux_entities):
        for sid, device in self.by_host.get(host, {}).items():
            if device.link != "up":
                self._begin_connect(sid, device)
            device.lux_entities = set(lux_entities)
            self._set_alert(f"Sensor {sid} has multiple lx entities", len(lux_entities) > 1)
            device.missing = set(device.fields.keys() - set(binary_entities))
            present = frozenset(
                name for oid, names in device.fields.items() if oid in binary_entities for name in names
            )
            self._set_alert(self._missing_alert(sid), bool(device.missing))
            self.emit(SensorLinkEvent(sid, True, present))
            self._refresh_down_alert(sid, device)

    def on_down(self, host):
        for sid, device in self.by_host.get(host, {}).items():
            device.values.clear()
            device.unknown.clear()
            device.missing.clear()
            was = device.link
            device.link = "down"
            self._set_alert(self._missing_alert(sid), False)
            self._set_alert(self._down_alert(sid), True)
            if was != "down":
                self.emit(SensorLostEvent(sid))

    def on_missing(self, host, object_id):
        target_entity = TARGET_ENTITY.search(object_id)
        for sid, device in self.by_host.get(host, {}).items():
            if target_entity:
                slot, axis = target_entity.groups()
                target = device.targets.get(slot)
                if target is not None:
                    target.readings.pop(axis, None)
                continue
            if object_id not in device.fields and device.lux_entities != {object_id}:
                continue
            if device.link == "down":
                continue   # a stray update after a disconnect gives nothing (spec 4.4)
            if device.link == "unseen":
                self._begin_connect(sid, device)
            names = tuple(device.fields.get(object_id, ("lux",)))
            for name in names:
                device.values.pop(name, None)
            if object_id in device.fields:
                device.unknown.add(object_id)
                self._refresh_down_alert(sid, device)
            self.emit(SensorUnknownEvent(sid, names))

    def on_state(self, host, object_id, value, unit):
        target_entity = TARGET_ENTITY.search(object_id)
        if value is None:
            if target_entity or unit in (None, "lx"):
                self.on_missing(host, object_id)
            return
        for sid, device in self.by_host.get(host, {}).items():
            if target_entity:
                # tuning evidence only (Loki ld2450_target), never an occupancy input
                if not isinstance(value, (int, float)) or not math.isfinite(value):
                    continue
                slot, axis = target_entity.groups()
                target = device.targets.setdefault(slot, RadarTarget())
                if axis == "speed":
                    target.speed_unit = unit or ""
                    target.readings[axis] = value
                else:
                    scale = POSITION_SCALE.get(unit or "")
                    if scale is not None:
                        target.readings[axis] = value * scale
                continue
            if unit == "lx":
                if not isinstance(value, (int, float)) or not math.isfinite(value):
                    continue
                if device.link == "down":
                    continue
                if device.link == "unseen":
                    self._begin_connect(sid, device)
                device.lux_entities.add(object_id)
                if len(device.lux_entities) > 1:
                    self._set_alert(f"Sensor {sid} has multiple lx entities", True)
                    if device.values.pop("lux", None) is not None:
                        self.emit(SensorUnknownEvent(sid, ("lux",)))
                    continue
                self._update(sid, device, {"lux": float(value)})
                continue
            if unit is not None:
                continue
            fields = device.fields.get(object_id, ())
            if not fields:
                continue   # undeclared entity (static_presence, tracking_presence, ...): ignored
            if device.link == "down":
                continue
            if device.link == "unseen":
                self._begin_connect(sid, device)
            device.unknown.discard(object_id)
            self._update(sid, device, {name: bool(value) for name in fields})
            self._refresh_down_alert(sid, device)

    def on_tick(self, host):
        now = self.monotonic()
        for sid, device in self.by_host.get(host, {}).items():
            for slot, target in device.targets.items():
                if target.readings and now - target.last_log >= TARGET_LOG_INTERVAL_S:
                    target.last_log = now
                    self.log_target(sensor=sid, input="ld2450_target", target=slot,
                                    x_m=target.readings.get("x"), y_m=target.readings.get("y"),
                                    speed=target.readings.get("speed"), speed_unit=target.speed_unit)

    def _update(self, sid, device, readings):
        for name, reading in readings.items():
            old = device.values.get(name)
            if old is None or (round(abs(reading - old), 9) >= 1 if name == "lux" else reading != old):
                device.values[name] = reading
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
