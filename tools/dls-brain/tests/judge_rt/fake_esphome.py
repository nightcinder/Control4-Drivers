"""Injected fake `aioesphomeapi` module for the runtime judge (plan section 9).

Same pattern as the dls-presence tests: the module is placed in sys.modules
before EsphomeWatcher's device loop imports it. Devices have entities with
types and units, scripted state changes, missing states, disconnects and
reconnects. Hosts are placeholder names (`*.test`), never addresses.
"""

from __future__ import annotations

import sys
import types
from dataclasses import dataclass, field
from typing import Any, Callable


class BinarySensorInfo:
    def __init__(self, key: int, object_id: str):
        self.key, self.object_id, self.name = key, object_id, object_id


class SensorInfo:
    def __init__(self, key: int, object_id: str, unit_of_measurement: str = ""):
        self.key, self.object_id, self.name = key, object_id, object_id
        self.unit_of_measurement = unit_of_measurement


class ButtonInfo:
    def __init__(self, key: int, object_id: str):
        self.key, self.object_id = key, object_id


class NumberInfo:
    def __init__(self, key: int, object_id: str):
        self.key, self.object_id = key, object_id


class BinarySensorState:
    def __init__(self, key: int, state: Any, missing_state: bool = False):
        self.key, self.state, self.missing_state = key, state, missing_state


class SensorState:
    def __init__(self, key: int, state: Any, missing_state: bool = False):
        self.key, self.state, self.missing_state = key, state, missing_state


@dataclass
class FakeDevice:
    host: str
    entities: list[tuple[str, str, str]]  # (object_id, "binary" | "sensor" | "button" | "number", unit)
    values: dict[str, Any] = field(default_factory=dict)
    missing: set[str] = field(default_factory=set)
    refuse: bool = False
    clients: list["APIClient"] = field(default_factory=list)
    connects: int = 0
    buttons: list[int] = field(default_factory=list)
    numbers: list[tuple[int, float]] = field(default_factory=list)

    def key(self, oid: str) -> int:
        for i, (o, _k, _u) in enumerate(self.entities):
            if o == oid:
                return 1000 + i
        raise KeyError(oid)

    def infos(self) -> list[Any]:
        out = []
        for i, (oid, kind, unit) in enumerate(self.entities):
            k = 1000 + i
            if kind == "binary":
                out.append(BinarySensorInfo(k, oid))
            elif kind == "sensor":
                out.append(SensorInfo(k, oid, unit))
            elif kind == "button":
                out.append(ButtonInfo(k, oid))
            elif kind == "number":
                out.append(NumberInfo(k, oid))
        return out

    def _state_obj(self, oid: str):
        kind = next(k for o, k, _u in self.entities if o == oid)
        cls = BinarySensorState if kind == "binary" else SensorState
        if oid in self.missing or oid not in self.values:
            return cls(self.key(oid), None, True)
        return cls(self.key(oid), self.values[oid], False)

    def set(self, oid: str, value: Any) -> None:
        self.values[oid] = value
        self.missing.discard(oid)
        for cli in list(self.clients):
            cli._deliver(self._state_obj(oid))

    def set_missing(self, oid: str) -> None:
        self.missing.add(oid)
        for cli in list(self.clients):
            cli._deliver(self._state_obj(oid))

    def drop(self) -> None:
        """The device's API connection drops (Wi-Fi loss, reboot)."""
        for cli in list(self.clients):
            cli._connected = False
        self.clients.clear()


REGISTRY: dict[str, FakeDevice] = {}


class APIClient:
    def __init__(self, address: str, port: int, password: str, noise_psk: str | None = None, **_kw):
        self.address, self.port, self.noise_psk = address, port, noise_psk
        self._connected = False
        self._cb: Callable | None = None

    @property
    def is_connected(self) -> bool:
        return self._connected

    def _dev(self) -> FakeDevice:
        dev = REGISTRY.get(self.address)
        if dev is None:
            raise ConnectionRefusedError(f"no fake device {self.address}")
        return dev

    async def connect(self, login: bool = True, **_kw) -> None:
        dev = self._dev()
        if dev.refuse:
            raise ConnectionRefusedError("refused")
        self._connected = True
        dev.connects += 1
        dev.clients.append(self)

    async def list_entities_services(self):
        return self._dev().infos(), []

    def subscribe_states(self, cb: Callable) -> None:
        self._cb = cb
        dev = self._dev()
        for oid, kind, _u in dev.entities:   # ESPHome sends every state right after subscribe
            if kind in ("binary", "sensor") and (oid in dev.values or oid in dev.missing):
                cb(dev._state_obj(oid))

    def _deliver(self, st) -> None:
        if self._connected and self._cb is not None:
            self._cb(st)

    async def disconnect(self) -> None:
        self._connected = False
        dev = REGISTRY.get(self.address)
        if dev is not None and self in dev.clients:
            dev.clients.remove(self)

    def number_command(self, key: int, value: float) -> None:
        self._dev().numbers.append((key, float(value)))

    def button_command(self, key: int) -> None:
        self._dev().buttons.append(key)


def install(monkeypatch) -> types.ModuleType:
    """Put the fake module in sys.modules for the test; returns it."""
    REGISTRY.clear()
    mod = types.ModuleType("aioesphomeapi")
    for name in ("APIClient", "BinarySensorInfo", "SensorInfo", "ButtonInfo", "NumberInfo",
                 "BinarySensorState", "SensorState"):
        setattr(mod, name, globals()[name])
    monkeypatch.setitem(sys.modules, "aioesphomeapi", mod)
    return mod


def add_device(host: str, entities: list[tuple[str, str, str]], **values: Any) -> FakeDevice:
    dev = FakeDevice(host=host, entities=entities, values=dict(values))
    REGISTRY[host] = dev
    return dev


def epp(host: str) -> FakeDevice:
    """An Everything Presence Pro as the bar/bedroom EPPs expose it (one lx sensor)."""
    return add_device(host, [
        ("occupancy", "binary", ""), ("motion", "binary", ""), ("tracking_presence", "binary", ""),
        ("static_presence", "binary", ""), ("illuminance", "sensor", "lx"), ("temperature", "sensor", "C"),
        ("apply_static_range_settings", "button", ""),
    ], occupancy=False, motion=False, tracking_presence=False, static_presence=False,
        illuminance=5.0, temperature=21.0)


def ep1(host: str) -> FakeDevice:
    """An Everything Presence One as the laundry EP1 exposes it."""
    return add_device(host, [
        ("mmwave", "binary", ""), ("pir", "binary", ""), ("occupancy", "binary", ""),
        ("illuminance", "sensor", "lx"), ("humidity", "sensor", "%"),
    ], mmwave=False, pir=False, occupancy=False, illuminance=20.0, humidity=50.0)
