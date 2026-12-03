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
        data = yaml.safe_load(fh)
    ensure_test_sensors(data)
    return data


def ensure_test_sensors(data: dict[str, Any]) -> None:
    """Spec v6 removes the TV EPP from the great room (house.yaml keeps only
    bar_epp). The round-2 scripts drive the living room through `tv_epp` and
    `bar_epp`, so when house.yaml no longer has `tv_epp` the judge adds a test
    copy of the bar EPP under that name (same keys, placeholder host) and lists
    it in the living room. With the v5 house.yaml this does nothing."""
    sensors = data.get("sensors") or {}
    if "tv_epp" in sensors or "bar_epp" not in sensors:
        return
    tv = copy.deepcopy(sensors["bar_epp"])
    tv["host"] = "<tv_epp_ip>"
    sensors["tv_epp"] = tv
    living = data.get("rooms", {}).get("living_room")
    if living is not None and "tv_epp" not in living.get("sensors", []):
        living["sensors"] = ["tv_epp"] + list(living.get("sensors", []))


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


# Spec v6 section 10 keys (round 3). Added only by judge_config_v6, so the
# round-2 tests keep their exact v5 config.
V6_ROOM_KEYS = {
    "upstairs": {"end_fade_raise": "stay"},
    "guest_bedroom": {"end_fade_raise": "stay"},
    "downstairs_lamps": {"end_fade_raise": "1h"},
}


def judge_config_v6(mutate=None, top: dict[str, Any] | None = None) -> HouseConfig:
    """Load the house config as spec v6 section 10 writes it (round 3 tests).

    Same as ``judge_config`` (``owner: brain`` set by default, v5 profile keys),
    plus the v6 room key ``end_fade_raise`` and any v6 top-level keys in
    ``top`` (for example ``{"shadow": True}``). ``mutate(data)`` runs after the
    owner default, so it may remove an ``owner`` key again. If the loader
    refuses the v6 keys, the adapter drops them, records a note and loads the
    v5 form: tests that need them then fail on behaviour, not on load.
    """
    data = house_dict()
    for room in data["rooms"].values():
        room.setdefault("owner", "brain")
    if mutate is not None:
        mutate(data)
    for prof, keys in V5_PROFILE_KEYS.items():
        if prof in data["profiles"]:
            data["profiles"][prof].update(keys)
    v6data = copy.deepcopy(data)
    for rid, keys in V6_ROOM_KEYS.items():
        if rid in v6data["rooms"]:
            for k, v in keys.items():
                v6data["rooms"][rid].setdefault(k, v)
    v6data.update(top or {})
    try:
        cfg = load_config_dict(v6data)
        errs = getattr(cfg, "room_errors", None)
        if not errs:
            return cfg
        # spec 10: a room with an unknown key is refused on its own; the judge
        # wants every room, so it runs the v5 form instead
        _note(f"loader refused rooms with v6 keys ({sorted(errs)}); ran without them")
    except ConfigError as exc:
        _note(f"loader refused v6 keys ({exc}); ran without them")
    try:
        return load_config_dict(data)
    except ConfigError as exc:
        _note(f"loader refused v5 profile keys ({exc}); ran without them")
        for prof, keys in V5_PROFILE_KEYS.items():
            for k in keys:
                data["profiles"].get(prof, {}).pop(k, None)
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


def automation_event(on: bool) -> Any:
    """INTERFACE: dls.brain.AutomationEvent(enabled) carries an `A on|off`
    line (spec 9.1, 9.4). Returns None (nothing delivered) if missing."""
    cls = getattr(brain_mod, "AutomationEvent", None)
    if cls is None:
        _note("dls.brain.AutomationEvent missing: A lines not delivered")
        return None
    return cls(enabled=on)


def shadow_log(brain: Brain) -> list[tuple[Any, int, str, int, str]]:
    """INTERFACE (spec v6 13 step 5): in shadow mode the brain records every
    command it would have sent in ``brain.shadow_log``: a list of objects (or
    dicts) with ``time, light_id, kind, value`` and optionally ``transition``.
    Returned as (time, light_id, kind, value, transition) tuples. Missing
    attribute: empty list and a note (shadow tests then fail on behaviour)."""
    log = getattr(brain, "shadow_log", None)
    if log is None:
        _note("brain.shadow_log missing: no would-be commands visible")
        return []
    out = []
    for e in log:
        g = (lambda k, d=None: e.get(k, d)) if isinstance(e, dict) else (lambda k, d=None: getattr(e, k, d))
        out.append((g("time"), int(g("light_id")), str(g("kind", "SET")), int(g("value")), str(g("transition", ""))))
    return out


# --------------------------------------------------------------------- round 4
def judge_config_house(mutate=None, top: dict[str, Any] | None = None) -> HouseConfig:
    """Round 4 (T4): the shipped `config/house.yaml` as it is - the great room has
    only `bar_epp` (no test copy `tv_epp`) - with `owner: brain` on every room.
    ``mutate(data)`` may edit the raw dict first; ``top`` adds top-level keys.
    The v6 room keys are already in house.yaml. No fallback: a loader that
    refuses the shipped file fails the test."""
    with HOUSE_YAML.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    for room in data["rooms"].values():
        room.setdefault("owner", "brain")
    if mutate is not None:
        mutate(data)
    data.update(top or {})
    return load_config_dict(data)


def periodic_snap_event(reports: list[Any]) -> Any:
    """INTERFACE (spec 9.1): a SNAP that is not the first of its session is a set
    of ordinary reports: SnapEvent(reports, reconcile=False)."""
    try:
        return SnapEvent(reports, reconcile=False)
    except TypeError:
        _note("SnapEvent has no `reconcile` field: periodic SNAP sent as reconcile")
        return SnapEvent(reports)


def ack_event(seq: int, ok: bool, reason: str | None) -> Any:
    """INTERFACE (spec v7 9.1, M5): dls.brain.AckEvent(seq, ok, reason) carries an
    `OK <seq>` (ok=True, reason=None) or `ERR <seq> <reason>` line. Missing:
    None (the answer is not delivered) and a note."""
    cls = getattr(brain_mod, "AckEvent", None)
    if cls is None:
        _note("dls.brain.AckEvent missing: OK/ERR answers not delivered")
        return None
    return cls(seq=seq, ok=ok, reason=reason)


def link_down_event() -> Any:
    """INTERFACE (spec v7 9.1, M4): dls.brain.LinkDownEvent() - the actuator
    session has ended. Missing: None (nothing delivered) and a note."""
    cls = getattr(brain_mod, "LinkDownEvent", None)
    if cls is None:
        _note("dls.brain.LinkDownEvent missing: session end not delivered")
        return None
    return cls()


def next_deadline(brain: Brain) -> Any:
    """INTERFACE (spec v7 8.1, 13 step 3): ``brain.next_deadline`` - a datetime
    (or None), or a method returning one - the next moment the core must be
    stepped without a new event (at least every pending night-gate end). The
    harness steps the brain then, as the runtime does. Missing: None."""
    nd = getattr(brain, "next_deadline", None)
    if nd is None:
        _note("brain.next_deadline missing: brain stepped on the 1 s tick and events only")
        return None
    if callable(nd):
        try:
            return nd()
        except TypeError:
            return None
    return nd


def writer_log(brain: Brain) -> list[tuple[Any, int, Any, str]]:
    """INTERFACE (spec v7 9.5): ``brain.writer_log`` - one entry per light report:
    an object or dict with ``time, light_id, level, src`` (`dls`, `scene` or
    `unknown`), optionally ``would``. Returned as (time, light_id, level, src).
    Missing: empty list and a note."""
    log = getattr(brain, "writer_log", None)
    if log is None:
        _note("brain.writer_log missing: no writer lines visible")
        return []
    out = []
    for e in log:
        g = (lambda k, d=None: e.get(k, d)) if isinstance(e, dict) else (lambda k, d=None: getattr(e, k, d))
        out.append((g("time"), int(g("light_id")), g("level"), str(g("src", ""))))
    return out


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
