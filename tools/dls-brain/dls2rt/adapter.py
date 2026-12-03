"""Convert the shared ESPHome subscription into independent core inputs."""

from collections import defaultdict
from dataclasses import dataclass, replace
import json
import math
from typing import Protocol

from dls.brain import RobotEvent, SensorEvent, SensorLostEvent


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
class Device:
    fields: dict
    values: dict
    missing: set
    lux_entities: set
    lost: bool = False


class SensorAdapter(SensorSource):
    def __init__(self, config, sensor_hosts, emit, *, alert=lambda message, active: None):
        self.emit, self.alert = emit, alert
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
            self.by_host[host][sid] = Device(fields, {}, set(), set())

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
        for sid, device in self.by_host.get(host, {}).items():
            if object_id not in device.fields and device.lux_entities != {object_id}:
                continue
            device.missing.add(object_id)
            for name in device.fields.get(object_id, ("lux",)):
                device.values.pop(name, None)
            self._lose(sid, device)

    def on_state(self, host, object_id, value, unit):
        if value is None:
            self.on_missing(host, object_id)
            return
        for sid, device in self.by_host.get(host, {}).items():
            if unit == "lx":
                if not isinstance(value, (int, float)) or not math.isfinite(value):
                    continue
                device.lux_entities.add(object_id)
                if len(device.lux_entities) > 1:
                    self._set_alert(f"Sensor {sid} has multiple lx entities", True)
                    device.missing.difference_update(device.lux_entities - device.fields.keys())
                    if device.values.pop("lux", None) is not None:
                        self._lose(sid, device)
                    self._recover(sid, device)
                    continue
                fields, value = ("lux",), float(value)
            else:
                fields = device.fields.get(object_id, ())
                if not fields:
                    continue
            device.missing.discard(object_id)
            updated = {}
            for name in fields:
                old = device.values.get(name)
                if old is None or (name == "lux" and round(abs(value - old), 9) >= 0.1) or (
                    name != "lux" and value != old
                ):
                    device.values[name] = updated[name] = value
            if device.lost:
                self._recover(sid, device)
            else:
                for name, reading in updated.items():
                    self.emit(SensorEvent(sid, **{name: reading}))

    def _recover(self, sid, device):
        if device.lost and not device.missing:
            device.lost = False
            for name, reading in device.values.items():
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
