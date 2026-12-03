"""Harness adapter: the ONLY place the judge touches the brain's API.

Every function here documents the interface the judge expects (see
INTERFACE.md). Where the stage-1 brain lacks an interface that spec v5 needs,
the adapter falls back to the closest thing the brain already has, so that a
test fails on *behaviour* (wrong or missing light commands), never on an import
error. An implementer satisfies the interface by adding the named class or
attribute; no judge test needs editing.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import yaml

import dls.brain as brain_mod
from dls.brain import (
    Brain,
    LightReportEvent,
    PhoneEvent,
    RobotEvent,
    SceneEvent,
    SensorEvent,
    SnapEvent,
)
from dls.config import ConfigError, HouseConfig, load_config_dict

BRAIN_ROOT = Path(__file__).resolve().parents[2]
HOUSE_YAML = BRAIN_ROOT / "config" / "house.yaml"

# Notes about fallbacks actually taken in this process (printed in the report).
ADAPTER_NOTES: list[str] = []


def _note(msg: str) -> None:
    if msg not in ADAPTER_NOTES:
        ADAPTER_NOTES.append(msg)


# --------------------------------------------------------------------- config
def house_dict() -> dict[str, Any]:
    with HOUSE_YAML.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


# Spec v5 section 10 keys that a stage-1 loader may not know yet.
V5_PROFILE_KEYS = {"living": {"off_delay_night": "3m"}}


def judge_config(mutate=None, v5: bool = True) -> HouseConfig:
    """Load the house config as spec v5 section 10 writes it.

    - every room gets an explicit ``owner: brain`` (spec default is ``dls``);
    - v5 profile keys (``off_delay_night``) are added. If the loader refuses
      them, the adapter drops them and records a note: tests that depend on
      them then fail on behaviour, not on load.
    ``mutate(data)`` may edit the raw dict first.
    """
    data = house_dict()
    for room in data["rooms"].values():
        room.setdefault("owner", "brain")
    if mutate is not None:
        mutate(data)
    if v5:
        v5data = copy.deepcopy(data)
        for prof, keys in V5_PROFILE_KEYS.items():
            if prof in v5data["profiles"]:
                v5data["profiles"][prof].update(keys)
        try:
            return load_config_dict(v5data)
        except ConfigError as exc:
            _note(f"loader refused v5 profile keys ({exc}); ran without them")
    return load_config_dict(data)


# --------------------------------------------------------------------- brain
def new_brain(config: HouseConfig, state_path: Path) -> Brain:
    return Brain(config=config, state_path=state_path)


def restarted_brain(config: HouseConfig, state_path: Path, at) -> Brain:
    """INTERFACE: Brain.from_state_file(config, state_path, restarted_at=at)."""
    return Brain.from_state_file(config, state_path, restarted_at=at)


def step(brain: Brain, now, events: list[Any]) -> list[Any]:
    """INTERFACE: Brain.step(now, events) -> list[Command]."""
    return brain.step(now, events)


# --------------------------------------------------------------------- events
def sensor_event(sid: str, **vals: Any) -> Any:
    return SensorEvent(sensor_id=sid, occupancy=vals.get("occupancy"), pir=vals.get("pir"),
                       track=vals.get("track"), lux=vals.get("lux"))


def sensor_lost_event(sid: str) -> Any:
    """INTERFACE: dls.brain.SensorLostEvent(sensor_id) marks a sensor unknown
    (disconnected / no value, spec 8.4). Fallback: a SensorEvent with every
    field None, which is all the stage-1 API can express."""
    cls = getattr(brain_mod, "SensorLostEvent", None)
    if cls is not None:
        return cls(sensor_id=sid)
    _note("dls.brain.SensorLostEvent missing: sensor loss sent as an all-None SensorEvent")
    return SensorEvent(sensor_id=sid, occupancy=None, pir=None, track=None, lux=None)


def range_events(lines: list[tuple[int, int, int]]) -> list[Any]:
    """INTERFACE: dls.brain.RangeEvent(light_id, min_k, max_k) carries an `R`
    line (spec 9.1). Fallback: nothing is sent (stage 1 has no R line)."""
    cls = getattr(brain_mod, "RangeEvent", None)
    if cls is None:
        _note("dls.brain.RangeEvent missing: R lines not delivered")
        return []
    return [cls(light_id=lid, min_k=lo, max_k=hi) for lid, lo, hi in lines]


def phone_event(pid: str, home: bool) -> Any:
    return PhoneEvent(phone_id=pid, home=home)


def robot_event(room_id: str, active: bool) -> Any:
    return RobotEvent(room_id=room_id, active=active)


def scene_event(room_key: str, name: str) -> Any:
    return SceneEvent(room_key=room_key, scene_name=name)


def report_event(rep: Any) -> Any:
    return LightReportEvent(rep)


def snap_event(reports: list[Any]) -> Any:
    return SnapEvent(reports)


# --------------------------------------------------------------------- outputs
def brain_alerts(brain: Brain) -> list[str]:
    """INTERFACE: alerts raised by the brain, as strings, readable from any of
    ``brain.alerts``, ``brain.sender.alerts``, ``brain.config.alerts``.
    An alert about a room must name the room id."""
    out: list[str] = []
    for src in (getattr(brain, "alerts", None), getattr(getattr(brain, "sender", None), "alerts", None),
                getattr(getattr(brain, "config", None), "alerts", None)):
        if src:
            out.extend(str(a) for a in src)
    return out
