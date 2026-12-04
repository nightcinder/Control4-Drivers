"""Harness for the night-rewrite judge suite (J1-J16, spec v3 section 9).

Drives only public inputs and asserts only published outputs across three targets:
  - "core":   dls.presence_core.PresenceCore (on_binary, on_link, tick, verdicts, edges)
  - "legacy": tools/dls-presence/dls_presence.py (EsphomeWatcher with mock APIClient,
              Poller.tick(), recording transport for OCC lines, metrics_text)
  - "dls2":   dls2rt.adapter.SensorAdapter + dls.brain.Brain + FakeActuator
              (adapter.on_state/on_up/on_entities/on_down/on_missing, OccupancyEvent,
              delivered light commands)

All imports of dls.presence_core, dls.brain, dls.config, and dls2rt.adapter are lazy
so pytest collection always succeeds on the pre-rewrite tree.
"""

from __future__ import annotations

import asyncio
import copy
import csv
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import importlib
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import types
from typing import Any, Callable

import pytest
import yaml

HERE = Path(__file__).resolve().parent
TESTS_DIR = HERE.parent
BRAIN_ROOT = TESTS_DIR.parent
TOOLS_DIR = BRAIN_ROOT.parent
PRESENCE_PATH = TOOLS_DIR / "dls-presence" / "dls_presence.py"
HOUSE_YAML = BRAIN_ROOT / "config" / "house.yaml"
REPLAY_CSV = HERE / "fixtures" / "greatroom-presence-replay.csv"
J13_GOLDEN = HERE / "fixtures" / "j13_golden.json"

for _p in (str(BRAIN_ROOT), str(TESTS_DIR / "judge"), str(HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# Standard EST (-05:00) and EDT (-04:00) offsets for America/New_York;
# ZoneInfo("America/New_York") is used whenever tzdata is available.
EST = timezone(timedelta(hours=-5))
EDT = timezone(timedelta(hours=-4))

SENSOR_HOSTS: dict[str, str] = {
    "bar_epp": "bar-epp.test",
    "bedroom_epp": "bedroom-epp.test",
    "laundry_ep1": "laundry-ep1.test",
}

CSV_SENSOR_MAP: dict[str, str] = {
    "bar": "bar_epp",
    "bar_epp": "bar_epp",
    "bedroom": "bedroom_epp",
    "bedroom_epp": "bedroom_epp",
}

ROOM_KEYS: dict[str, dict[str, str]] = {
    "living_room": {"core": "living_room", "legacy": "LivingRoom", "dls2": "living_room"},
    "bedroom": {"core": "bedroom", "legacy": "Bedroom", "dls2": "upstairs"},
    "laundry": {"core": "laundry", "legacy": "Laundry", "dls2": "laundry"},
}

TOKEN = "judge-night-token"
ADAPTER_NOTES: list[str] = []


def _note(msg: str) -> None:
    if msg not in ADAPTER_NOTES:
        ADAPTER_NOTES.append(msg)


def home_tz():
    """Return ZoneInfo('America/New_York') when tzdata is installed, else EST."""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo("America/New_York")
    except Exception:
        return EST


def local_dt(
    year: int,
    month: int,
    day: int,
    hour: int = 0,
    minute: int = 0,
    second: int = 0,
    microsecond: int = 0,
    *,
    fold: int = 0,
    tz: Any = None,
) -> datetime:
    """Construct a timezone-aware house-local datetime (DST-safe when tzdata is present)."""
    z = tz if tz is not None else home_tz()
    return datetime(year, month, day, hour, minute, second, microsecond, tzinfo=z, fold=fold)


def parse_local_ts(raw: str) -> datetime:
    """Parse a local-time CSV timestamp string into an aware datetime."""
    s = raw.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s.replace(" ", "T"))
    if dt.tzinfo is None:
        return dt.replace(tzinfo=home_tz())
    return dt


def parse_csv_bool(raw: str) -> bool | None:
    s = raw.strip().lower()
    if s in ("true", "1", "on", "yes"):
        return True
    if s in ("false", "0", "off", "no"):
        return False
    if s in ("", "none", "null", "unknown", "unavailable", "nan"):
        return None
    raise ValueError(f"Unexpected CSV boolean value: {raw!r}")


# --------------------------------------------------------------------------- CSV replay
@dataclass(frozen=True)
class ReplayRow:
    ts: datetime
    epoch: float
    sensor: str     # normalized sensor_id ("bar_epp" or "bedroom_epp")
    entity: str     # "motion" | "occupancy" | "static_presence" | "tracking_presence"
    value: bool | None


def load_replay_csv(path: Path = REPLAY_CSV) -> list[ReplayRow]:
    """Load fixtures/greatroom-presence-replay.csv. Never fabricates placeholder data."""
    if not path.is_file():
        pytest.fail(
            f"Missing required replay fixture: {path} "
            "(see NEON-BRIEF.md item 3; no placeholder data allowed)",
            pytrace=False,
        )
    rows: list[ReplayRow] = []
    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        expected_cols = {"ts", "sensor", "entity", "value"}
        if not reader.fieldnames or not expected_cols.issubset(set(reader.fieldnames)):
            raise ValueError(f"Replay CSV missing required columns {expected_cols}: got {reader.fieldnames}")
        for raw in reader:
            dt = parse_local_ts(raw["ts"])
            sensor_raw = raw["sensor"].strip()
            sensor = CSV_SENSOR_MAP.get(sensor_raw, sensor_raw)
            entity = raw["entity"].strip()
            val = parse_csv_bool(raw["value"])
            rows.append(ReplayRow(ts=dt, epoch=dt.timestamp(), sensor=sensor, entity=entity, value=val))
    rows.sort(key=lambda r: r.epoch)
    return rows


def slice_replay(
    rows: list[ReplayRow],
    *,
    start: datetime,
    end: datetime,
    sensors: set[str] | None = None,
) -> tuple[dict[str, dict[str, bool | None]], list[ReplayRow]]:
    """Return (carried_state_at_start, rows_in_span) for [start, end].

    Because the CSV records changes only, each (sensor, entity) keeps its last
    value from rows strictly before `start`.
    """
    start_ep = start.timestamp()
    end_ep = end.timestamp()
    carried: dict[str, dict[str, bool | None]] = {}
    span: list[ReplayRow] = []
    for r in rows:
        if sensors is not None and r.sensor not in sensors:
            continue
        if r.epoch < start_ep:
            carried.setdefault(r.sensor, {})[r.entity] = r.value
        elif r.epoch <= end_ep:
            span.append(r)
    return carried, span


@dataclass(frozen=True)
class PublishedEdge:
    t: float
    room: str
    kind: str       # "on" | "release"
    reason: str     # "pir" | "presence" | "vacant" | ...


def expected_xy_edges_from_csv(
    initial: dict[str, bool | None],
    span: list[ReplayRow],
    *,
    sensor: str,
    pir_entity: str = "motion",
    presence_entity: str = "occupancy",
    initially_lit: bool = False,
) -> list[tuple[float, str]]:
    """Derive scripted ground-truth (epoch, 'on'|'release') edges directly from CSV rows.

    Follows spec O1/O3:
      - Only a PIR False->True transition starts a lit period.
      - Initial state at connect/start never emits an 'on' edge.
      - Release occurs at the instant both PIR and presence are False inside a lit period.
    """
    cur_pir = initial.get(pir_entity)
    cur_pres = initial.get(presence_entity)
    lit = initially_lit
    out: list[tuple[float, str]] = []
    for r in span:
        if r.sensor != sensor:
            continue
        if r.entity == pir_entity:
            prev = cur_pir
            cur_pir = r.value
            if not lit and prev is False and cur_pir is True:
                lit = True
                out.append((r.epoch, "on"))
            elif lit and cur_pir is False and cur_pres is False:
                lit = False
                out.append((r.epoch, "release"))
        elif r.entity == presence_entity:
            cur_pres = r.value
            if lit and cur_pir is False and cur_pres is False:
                lit = False
                out.append((r.epoch, "release"))
    return out


# --------------------------------------------------------------------------- Fake aioesphomeapi
class BinarySensorInfo:
    def __init__(self, key: int, object_id: str) -> None:
        self.key = key
        self.object_id = object_id
        self.name = object_id


class SensorInfo:
    def __init__(self, key: int, object_id: str, unit_of_measurement: str = "") -> None:
        self.key = key
        self.object_id = object_id
        self.name = object_id
        self.unit_of_measurement = unit_of_measurement


class ButtonInfo:
    def __init__(self, key: int, object_id: str) -> None:
        self.key = key
        self.object_id = object_id
        self.name = object_id


class NumberInfo:
    def __init__(self, key: int, object_id: str) -> None:
        self.key = key
        self.object_id = object_id
        self.name = object_id


class BinarySensorState:
    def __init__(self, key: int, state: Any, missing_state: bool = False) -> None:
        self.key = key
        self.state = state
        self.missing_state = missing_state


class SensorState:
    def __init__(self, key: int, state: Any, missing_state: bool = False) -> None:
        self.key = key
        self.state = state
        self.missing_state = missing_state


@dataclass
class FakeEspDevice:
    host: str
    entities: list[tuple[str, str, str]]  # (object_id, kind, unit)
    values: dict[str, Any] = field(default_factory=dict)
    missing: set[str] = field(default_factory=set)
    refuse: bool = False
    connects: int = 0
    buttons_pressed: list[str] = field(default_factory=list)
    numbers_written: list[tuple[str, float]] = field(default_factory=list)
    clients: list[Any] = field(default_factory=list)

    def key_for(self, oid: str) -> int:
        for i, (o, _k, _u) in enumerate(self.entities):
            if o == oid:
                return 1000 + i
        raise KeyError(f"{self.host}: unknown entity {oid!r}")

    def oid_for(self, key: int) -> str:
        idx = key - 1000
        if 0 <= idx < len(self.entities):
            return self.entities[idx][0]
        return f"key_{key}"

    def infos(self) -> list[Any]:
        out: list[Any] = []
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

    def state_obj(self, oid: str) -> Any:
        kind = next(k for o, k, _u in self.entities if o == oid)
        cls = BinarySensorState if kind == "binary" else SensorState
        if oid in self.missing or oid not in self.values or self.values[oid] is None:
            return cls(self.key_for(oid), None, True)
        return cls(self.key_for(oid), self.values[oid], False)

    def deliver(self, oid: str, value: Any) -> None:
        if not any(o == oid for o, _k, _u in self.entities):
            return
        if value is None:
            self.missing.add(oid)
            self.values[oid] = None
        else:
            self.missing.discard(oid)
            self.values[oid] = value
        obj = self.state_obj(oid)
        for cli in list(self.clients):
            cli._deliver(obj)

    def drop(self) -> None:
        self.refuse = True
        for cli in list(self.clients):
            cli._connected = False
        self.clients.clear()


def default_epp_entities(include_occupancy: bool = True, include_buttons: bool = True) -> list[tuple[str, str, str]]:
    ents: list[tuple[str, str, str]] = [
        ("motion", "binary", ""),
        ("static_presence", "binary", ""),
        ("tracking_presence", "binary", ""),
        ("illuminance", "sensor", "lx"),
    ]
    if include_occupancy:
        ents.insert(0, ("occupancy", "binary", ""))
    if include_buttons:
        ents.append(("apply_static_range_settings", "button", ""))
        ents.append(("apply_static_sensitivity_settings", "button", ""))
    return ents


def default_ep1_entities() -> list[tuple[str, str, str]]:
    return [
        ("mmwave", "binary", ""),
        ("pir", "binary", ""),
        ("occupancy", "binary", ""),
        ("illuminance", "sensor", "lx"),
    ]


# --------------------------------------------------------------------------- Core Rig
class CoreRig:
    """Drives dls.presence_core.PresenceCore directly with an injected clock."""

    target = "core"

    def __init__(
        self,
        start: datetime,
        *,
        include_bedroom: bool = False,
        initial_entities: dict[str, set[str]] | None = None,
        initial_states: dict[str, dict[str, bool | None]] | None = None,
        initial_lit: set[str] | None = None,
    ) -> None:
        try:
            pc = importlib.import_module("dls.presence_core")
        except Exception as exc:
            pytest.fail(
                f"dls.presence_core is not importable ({type(exc).__name__}: {exc}); "
                "see tests/judge_night/INTERFACE.md",
                pytrace=False,
            )
        for name in ("PresenceCore", "RoomSpec", "SensorSpec", "RoomVerdict", "Edge"):
            if not hasattr(pc, name):
                pytest.fail(f"dls.presence_core missing {name} (see INTERFACE.md)", pytrace=False)
        self._pc = pc
        self._now = start
        self._logs: list[str] = []
        sensors = [
            pc.SensorSpec(sensor_id="bar_epp", sensor_class="xy", pir="motion", presence="occupancy"),
        ]
        rooms = [
            pc.RoomSpec(room_id="living_room", sensors=("bar_epp",)),
        ]
        if include_bedroom:
            sensors.append(
                pc.SensorSpec(sensor_id="bedroom_epp", sensor_class="xy", pir="motion", presence="occupancy")
            )
            rooms.append(pc.RoomSpec(room_id="bedroom", sensors=("bedroom_epp",)))
        self.core = pc.PresenceCore(
            rooms=rooms,
            sensors=sensors,
            initial_lit=set(initial_lit or ()),
            log=self._logs.append,
        )
        self._edges: list[PublishedEdge] = []
        self._sensor_ids = [s.sensor_id for s in sensors]

        # Connect devices and deliver initial states at start
        for sid in self._sensor_ids:
            ents = (initial_entities or {}).get(
                sid, {"motion", "occupancy", "static_presence", "tracking_presence"}
            )
            self._record(self.core.on_link(sid, True, self.now_epoch, entities=set(ents)))
            init = (initial_states or {}).get(sid, {"motion": False, "occupancy": False})
            for ent, val in init.items():
                if ent in ents:
                    self._record(self.core.on_binary(sid, ent, val, self.now_epoch))

    @property
    def now_epoch(self) -> float:
        return self._now.timestamp()

    @property
    def now_dt(self) -> datetime:
        return self._now

    def room_id(self, canonical: str) -> str:
        return ROOM_KEYS[canonical]["core"]

    def _record(self, edges: list[Any] | None) -> None:
        got = list(edges) if edges is not None else []
        prop_edges = list(getattr(self.core, "edges", ()))
        if got != prop_edges:
            pytest.fail(
                f"PresenceCore.edges ({prop_edges}) did not match returned edges ({got})",
                pytrace=False,
            )
        for e in got:
            self._edges.append(PublishedEdge(t=float(e.t), room=str(e.room), kind=str(e.kind), reason=str(e.reason)))

    def advance_to(self, when: datetime | float, *, step_s: float | None = None) -> None:
        target_ep = when.timestamp() if isinstance(when, datetime) else float(when)
        if step_s is not None and step_s > 0:
            cur = self.now_epoch
            while cur + step_s < target_ep:
                cur += step_s
                self._now = datetime.fromtimestamp(cur, tz=self._now.tzinfo)
                self._record(self.core.tick(cur))
        self._now = when if isinstance(when, datetime) else datetime.fromtimestamp(target_ep, tz=self._now.tzinfo)
        self._record(self.core.tick(self.now_epoch))

    def advance_by(self, seconds: float, *, step_s: float | None = None) -> None:
        self.advance_to(self.now_epoch + seconds, step_s=step_s)

    def set_binary(self, sensor: str, entity: str, value: bool | None, at: datetime | float | None = None) -> None:
        if at is not None:
            self._now = at if isinstance(at, datetime) else datetime.fromtimestamp(float(at), tz=self._now.tzinfo)
        self._record(self.core.on_binary(sensor, entity, value, self.now_epoch))

    def set_missing(self, sensor: str, entity: str, at: datetime | float | None = None) -> None:
        self.set_binary(sensor, entity, None, at=at)

    def link_down(self, sensor: str, at: datetime | float | None = None) -> None:
        if at is not None:
            self._now = at if isinstance(at, datetime) else datetime.fromtimestamp(float(at), tz=self._now.tzinfo)
        self._record(self.core.on_link(sensor, False, self.now_epoch))

    def link_up(
        self,
        sensor: str,
        initial: dict[str, bool | None],
        *,
        entities: set[str] | None = None,
        at: datetime | float | None = None,
    ) -> None:
        if at is not None:
            self._now = at if isinstance(at, datetime) else datetime.fromtimestamp(float(at), tz=self._now.tzinfo)
        ents = set(entities) if entities is not None else {"motion", "occupancy", "static_presence", "tracking_presence"}
        self._record(self.core.on_link(sensor, True, self.now_epoch, entities=ents))
        for ent, val in initial.items():
            if ent in ents:
                self._record(self.core.on_binary(sensor, ent, val, self.now_epoch))

    def is_occupied(self, canonical_room: str) -> bool:
        return bool(self.core.verdict(self.room_id(canonical_room)).occupied)

    def current_reason(self, canonical_room: str) -> str:
        return str(self.core.verdict(self.room_id(canonical_room)).reason)

    def edges_for(self, canonical_room: str, since: float | None = None) -> list[PublishedEdge]:
        rid = self.room_id(canonical_room)
        return [e for e in self._edges if e.room == rid and (since is None or e.t >= since)]

    def first_on_output_time(self, canonical_room: str, since: float) -> float | None:
        ons = [e.t for e in self.edges_for(canonical_room, since=since) if e.kind == "on"]
        return ons[0] if ons else None

    def alerts(self) -> set[str]:
        return set(self.core.alerts)

    def logs(self) -> list[str]:
        return list(self._logs)

    def scrape_metrics(self, count: int = 1) -> list[str]:
        out: list[str] = []
        for _ in range(count):
            v = self.core.verdicts()
            out.append(str({k: (rv.occupied, rv.reason) for k, rv in v.items()}))
        return out

    def button_presses(self, sensor: str) -> list[str]:
        return []

    def close(self) -> None:
        pass


# --------------------------------------------------------------------------- Legacy Rig
_legacy_mod_seq = 0


def load_legacy_module() -> Any:
    global _legacy_mod_seq
    _legacy_mod_seq += 1
    spec = importlib.util.spec_from_file_location(f"dls_presence_night_{_legacy_mod_seq}", PRESENCE_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class LegacyRig:
    """Drives tools/dls-presence/dls_presence.py via mock APIClient, EsphomeWatcher, Poller.tick()."""

    target = "legacy"

    def __init__(
        self,
        start: datetime,
        *,
        include_bedroom: bool = False,
        apply_static: bool = False,
        initial_entities: dict[str, set[str]] | None = None,
        initial_states: dict[str, dict[str, bool | None]] | None = None,
    ) -> None:
        self._now = start
        self._now_ep = start.timestamp()
        self._logs: list[str] = []
        self._notes: list[tuple[float, str, str]] = []
        self._occ_lines: list[tuple[float, str, int, str]] = []
        self._all_lines: list[tuple[float, str]] = []
        self._edges: list[PublishedEdge] = []
        self._last_occ: dict[str, int] = {}
        self._woke_on_last_binary: bool = False

        self.dp = load_legacy_module()
        self._devices: dict[str, FakeEspDevice] = {}

        sensor_specs = [("bar_epp", "LivingRoom")]
        if include_bedroom:
            sensor_specs.append(("bedroom_epp", "Bedroom"))
        self._sensor_specs = sensor_specs

        # Build rooms.json in v3 format first; fall back to legacy RoomCfg if old load_rooms skips it
        rooms_doc: dict[str, Any] = {"rooms": {}}
        for sid, rkey in sensor_specs:
            host = SENSOR_HOSTS[sid]
            entry: dict[str, Any] = {
                "host": host,
                "class": "xy",
                "pir": "motion",
                "presence": "occupancy",
            }
            if apply_static:
                entry["applyStatic"] = True
            rooms_doc["rooms"][rkey] = {"sources": ["esp"], "esp": [entry]}

            ents_set = (initial_entities or {}).get(sid)
            if ents_set is None:
                ent_list = default_epp_entities(include_occupancy=True, include_buttons=True)
            else:
                ent_list = [(oid, "binary", "") for oid in sorted(ents_set)]
                ent_list.append(("illuminance", "sensor", "lx"))
                ent_list.append(("apply_static_range_settings", "button", ""))
                ent_list.append(("apply_static_sensitivity_settings", "button", ""))
            init_vals = dict((initial_states or {}).get(sid, {"motion": False, "occupancy": False}))
            init_vals.setdefault("illuminance", 5.0)
            self._devices[host] = FakeEspDevice(host=host, entities=ent_list, values=init_vals)

        with tempfile.TemporaryDirectory() as td:
            rpath = Path(td) / "rooms.json"
            rpath.write_text(json.dumps(rooms_doc), encoding="utf-8")
            rooms = self.dp.load_rooms(str(rpath), log=self._logs.append)

        if len(rooms) != len(sensor_specs):
            _note("legacy load_rooms did not accept v3 class/presence schema; fell back to legacy RoomCfg")
            rooms = {}
            for sid, rkey in sensor_specs:
                host = SENSOR_HOSTS[sid]
                esp_entry: dict[str, Any] = {
                    "host": host,
                    "entity": "occupancy",
                    "pir": "motion",
                    "track": "tracking_presence",
                    "nightPir": False,
                }
                if apply_static:
                    esp_entry["applyStatic"] = True
                rooms[rkey] = self.dp.RoomCfg(
                    rkey,
                    ["esp"],
                    240,
                    [esp_entry],
                    [],
                    (23 * 60, 7 * 60, 10),
                    60.0,
                )

        self._rooms = rooms
        room_esp = {k: c.esp for k, c in rooms.items()}
        try:
            self.watcher = self.dp.EsphomeWatcher(room_esp, log=self._logs.append, clock=self._clock)
        except TypeError:
            _note("legacy EsphomeWatcher has no clock= kwarg; constructed without clock")
            self.watcher = self.dp.EsphomeWatcher(room_esp, log=self._logs.append)

        self.poller = self.dp.Poller(
            rooms,
            token=TOKEN,
            transport=self._transport,
            notify=self._notify,
            log=self._logs.append,
            clock=self._clock,
            esp=self.watcher,
            occ_repeat=60.0,
        )
        self.poller.set_presence("HOME")

        self._loop = asyncio.new_event_loop()
        self._orig_sleep = asyncio.sleep
        self._orig_aio = sys.modules.get("aioesphomeapi")
        self._install_fake_aio()

        async def fast_sleep(delay: float, *a: Any, **kw: Any):
            return await self._orig_sleep(0.002 if delay >= 0.05 else delay, *a, **kw)

        asyncio.sleep = fast_sleep  # type: ignore[assignment]
        self._tasks: list[asyncio.Task] = []
        self._loop.run_until_complete(self._start_loops())
        self.poller.tick(self._now_ep)

    def _install_fake_aio(self) -> None:
        devices = self._devices

        class APIClient:
            def __init__(self, address: str, port: int, password: str, noise_psk: str | None = None, **_kw: Any) -> None:
                self.address = address
                self.port = port
                self.noise_psk = noise_psk
                self._connected = False
                self._cb: Callable | None = None

            @property
            def is_connected(self) -> bool:
                return self._connected

            def _dev(self) -> FakeEspDevice:
                dev = devices.get(self.address)
                if dev is None:
                    raise ConnectionRefusedError(f"no device {self.address}")
                return dev

            async def connect(self, login: bool = True, **_kw: Any) -> None:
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
                for oid, kind, _u in dev.entities:
                    if kind in ("binary", "sensor") and (oid in dev.values or oid in dev.missing):
                        cb(dev.state_obj(oid))

            def _deliver(self, st: Any) -> None:
                if self._connected and self._cb is not None:
                    self._cb(st)

            async def disconnect(self) -> None:
                self._connected = False
                dev = devices.get(self.address)
                if dev is not None and self in dev.clients:
                    dev.clients.remove(self)

            def button_command(self, key: int) -> None:
                dev = self._dev()
                dev.buttons_pressed.append(dev.oid_for(key))

            def number_command(self, key: int, value: float) -> None:
                dev = self._dev()
                dev.numbers_written.append((dev.oid_for(key), float(value)))

        mod = types.ModuleType("aioesphomeapi")
        mod.APIClient = APIClient
        mod.BinarySensorInfo = BinarySensorInfo
        mod.SensorInfo = SensorInfo
        mod.ButtonInfo = ButtonInfo
        mod.NumberInfo = NumberInfo
        mod.BinarySensorState = BinarySensorState
        mod.SensorState = SensorState
        sys.modules["aioesphomeapi"] = mod

    async def _start_loops(self) -> None:
        for host, dev_cfg in self.watcher.devs.items():
            self._tasks.append(self._loop.create_task(self.watcher._device_loop(host, dev_cfg)))
        for _ in range(200):
            if all(d.connects >= 1 and d.clients for d in self._devices.values()):
                break
            await self._orig_sleep(0.005)
        await self._orig_sleep(0.02)

    def _clock(self) -> float:
        return self._now_ep

    def _notify(self, subject: str, body: str) -> bool:
        self._notes.append((self._now_ep, subject, body))
        return True

    def _transport(self, lines: list[str]) -> list[str]:
        for ln in lines:
            self._all_lines.append((self._now_ep, ln))
            if ln.startswith("OCC "):
                parts = ln.split()
                if len(parts) >= 4:
                    rkey, val_s, src = parts[1], parts[2], parts[3]
                    val = int(val_s)
                    self._occ_lines.append((self._now_ep, rkey, val, src))
                    prev = self._last_occ.get(rkey, 0)
                    if prev == 0 and val == 1:
                        self._edges.append(PublishedEdge(t=self._now_ep, room=rkey, kind="on", reason=src))
                    elif prev == 1 and val == 0:
                        self._edges.append(PublishedEdge(t=self._now_ep, room=rkey, kind="release", reason=src))
                    self._last_occ[rkey] = val
        return ["OK"] * len(lines)

    @property
    def now_epoch(self) -> float:
        return self._now_ep

    @property
    def now_dt(self) -> datetime:
        return self._now

    def room_id(self, canonical: str) -> str:
        return ROOM_KEYS[canonical]["legacy"]

    def advance_to(self, when: datetime | float, *, step_s: float | None = None) -> None:
        target_ep = when.timestamp() if isinstance(when, datetime) else float(when)
        if step_s is not None and step_s > 0:
            cur = self._now_ep
            while cur + step_s < target_ep:
                cur += step_s
                self._now_ep = cur
                self._now = datetime.fromtimestamp(cur, tz=self._now.tzinfo)
                self.poller.tick(cur)
        self._now_ep = target_ep
        self._now = when if isinstance(when, datetime) else datetime.fromtimestamp(target_ep, tz=self._now.tzinfo)
        self.poller.tick(self._now_ep)

    def advance_by(self, seconds: float, *, step_s: float | None = None) -> None:
        self.advance_to(self._now_ep + seconds, step_s=step_s)

    def set_binary(self, sensor: str, entity: str, value: bool | None, at: datetime | float | None = None) -> None:
        if at is not None:
            self._now_ep = at.timestamp() if isinstance(at, datetime) else float(at)
            self._now = at if isinstance(at, datetime) else datetime.fromtimestamp(self._now_ep, tz=self._now.tzinfo)
        host = SENSOR_HOSTS[sensor]
        self.dp._wake.clear()
        self._devices[host].deliver(entity, value)
        self._woke_on_last_binary = self.dp._wake.is_set()
        self.poller.tick(self._now_ep)

    def set_missing(self, sensor: str, entity: str, at: datetime | float | None = None) -> None:
        self.set_binary(sensor, entity, None, at=at)

    def link_down(self, sensor: str, at: datetime | float | None = None) -> None:
        if at is not None:
            self._now_ep = at.timestamp() if isinstance(at, datetime) else float(at)
            self._now = at if isinstance(at, datetime) else datetime.fromtimestamp(self._now_ep, tz=self._now.tzinfo)
        host = SENSOR_HOSTS[sensor]
        self._devices[host].drop()
        self._loop.run_until_complete(self._orig_sleep(0.03))
        self.poller.tick(self._now_ep)

    def link_up(
        self,
        sensor: str,
        initial: dict[str, bool | None],
        *,
        entities: set[str] | None = None,
        at: datetime | float | None = None,
    ) -> None:
        if at is not None:
            self._now_ep = at.timestamp() if isinstance(at, datetime) else float(at)
            self._now = at if isinstance(at, datetime) else datetime.fromtimestamp(self._now_ep, tz=self._now.tzinfo)
        host = SENSOR_HOSTS[sensor]
        dev = self._devices[host]
        prev_connects = dev.connects
        if entities is not None:
            ent_list = [(oid, "binary", "") for oid in sorted(entities)]
            ent_list.append(("illuminance", "sensor", "lx"))
            ent_list.append(("apply_static_range_settings", "button", ""))
            ent_list.append(("apply_static_sensitivity_settings", "button", ""))
            dev.entities = ent_list
        dev.values = dict(initial)
        dev.values.setdefault("illuminance", 5.0)
        dev.missing = {k for k, v in initial.items() if v is None}
        dev.refuse = False

        async def _wait_reconnect():
            for _ in range(300):
                if dev.connects > prev_connects and dev.clients:
                    break
                await self._orig_sleep(0.005)
            # Allow connect-time static apply button task (15s scaled to 2ms) to run
            await self._orig_sleep(0.03)

        self._loop.run_until_complete(_wait_reconnect())
        self.poller.tick(self._now_ep)

    def is_occupied(self, canonical_room: str) -> bool:
        rkey = self.room_id(canonical_room)
        return self._last_occ.get(rkey, 0) == 1

    def current_reason(self, canonical_room: str) -> str:
        rkey = self.room_id(canonical_room)
        for _t, k, _v, src in reversed(self._occ_lines):
            if k == rkey:
                return src
        return ""

    def edges_for(self, canonical_room: str, since: float | None = None) -> list[PublishedEdge]:
        rkey = self.room_id(canonical_room)
        return [e for e in self._edges if e.room == rkey and (since is None or e.t >= since)]

    def first_on_output_time(self, canonical_room: str, since: float) -> float | None:
        ons = [e.t for e in self.edges_for(canonical_room, since=since) if e.kind == "on"]
        return ons[0] if ons else None

    def woke_on_last_binary(self) -> bool:
        return self._woke_on_last_binary

    def alerts(self) -> set[str]:
        out: set[str] = set()
        for src in (getattr(self.watcher, "alerts", None), getattr(self.poller, "alerts", None)):
            if src:
                out.update(str(x) for x in src)
        for _t, subj, body in self._notes:
            out.add(f"{subj}: {body}")
        return out

    def logs(self) -> list[str]:
        return list(self._logs)

    def scrape_metrics(self, count: int = 1) -> list[str]:
        return [self.dp.metrics_text(self.watcher) for _ in range(count)]

    def button_presses(self, sensor: str) -> list[str]:
        return list(self._devices[SENSOR_HOSTS[sensor]].buttons_pressed)

    def close(self) -> None:
        async def _cancel():
            for t in self._tasks:
                t.cancel()
            await asyncio.gather(*self._tasks, return_exceptions=True)

        try:
            self._loop.run_until_complete(_cancel())
        finally:
            asyncio.sleep = self._orig_sleep  # type: ignore[assignment]
            if self._orig_aio is None:
                sys.modules.pop("aioesphomeapi", None)
            else:
                sys.modules["aioesphomeapi"] = self._orig_aio
            self._loop.close()


# --------------------------------------------------------------------------- DLS 2 Rig
def build_v3_house_dict(*, include_bedroom: bool = False) -> dict[str, Any]:
    """Build a clean v3 house.yaml dict (removed keys stripped, sensor classes declared)."""
    raw = yaml.safe_load(HOUSE_YAML.read_text(encoding="utf-8"))
    raw["shadow"] = False
    for k in ("sensor_night", "on_evidence", "presence"):
        raw.pop(k, None)
    for room in raw["rooms"].values():
        room["owner"] = "brain"
    raw["sensors"] = {
        "bar_epp": {"host": "<bar_epp_ip>", "class": "xy", "pir": "motion", "presence": "occupancy"},
        "bedroom_epp": {"host": "<bedroom_epp_ip>", "class": "xy", "pir": "motion", "presence": "occupancy"},
        "laundry_ep1": {"host": "<laundry_ep1_ip>", "class": "nopos", "pir": "pir", "presence": "mmwave"},
    }
    if include_bedroom:
        raw["rooms"]["upstairs"]["source"] = "sensor"
        raw["rooms"]["upstairs"]["sensors"] = ["bedroom_epp"]
        raw["rooms"]["upstairs"].pop("hours", None)
        raw["rooms"]["upstairs"].pop("wake", None)
        raw["rooms"]["upstairs"].pop("end_fade_raise", None)
        raw["profiles"]["bedroom"].setdefault("off_delay", "10m")
        raw["profiles"]["bedroom"].setdefault("off_delay_night", "3m")
        raw["profiles"]["bedroom"].setdefault("fade_in", "2s")
    return raw


def load_dls2_config(*, include_bedroom: bool = False):
    """Load v3 house config via dls.config.load_config_dict, falling back to legacy house.yaml if needed."""
    try:
        from dls.config import ConfigError, load_config_dict
    except Exception as exc:
        pytest.fail(
            f"dls.config is not importable ({type(exc).__name__}: {exc}); "
            "ensure tools/dls-brain/requirements.txt (astral, tzdata, PyYAML) is installed",
            pytrace=False,
        )
    v3_dict = build_v3_house_dict(include_bedroom=include_bedroom)
    try:
        return load_config_dict(v3_dict)
    except ConfigError as exc:
        _note(f"dls.config refused v3 house dict ({exc}); fell back to legacy house.yaml")
        raw = yaml.safe_load(HOUSE_YAML.read_text(encoding="utf-8"))
        raw["shadow"] = False
        for room in raw["rooms"].values():
            room["owner"] = "brain"
        if include_bedroom:
            raw["rooms"]["upstairs"]["source"] = "sensor"
            raw["rooms"]["upstairs"]["sensors"] = ["bedroom_epp"]
            raw["rooms"]["upstairs"].pop("hours", None)
            raw["rooms"]["upstairs"].pop("wake", None)
            raw["rooms"]["upstairs"].pop("end_fade_raise", None)
            raw["profiles"]["bedroom"].setdefault("off_delay", "10m")
            raw["profiles"]["bedroom"].setdefault("fade_in", "2s")
        return load_config_dict(raw)


class Dls2Rig:
    """Drives DLS 2 consumer via SensorAdapter -> Brain.step -> FakeActuator with injected clock."""

    target = "dls2"

    def __init__(
        self,
        start: datetime,
        tmp_path: Path,
        *,
        include_bedroom: bool = False,
        initial_entities: dict[str, set[str]] | None = None,
        initial_states: dict[str, dict[str, bool | None]] | None = None,
        ambient_lux: dict[str, float] | None = None,
    ) -> None:
        try:
            from dls.brain import AutomationEvent, Brain, LightReportEvent, PhoneEvent, RangeEvent, SnapEvent
            from dls2rt.adapter import SensorAdapter
            from judge_actuator import FakeActuator
        except Exception as exc:
            pytest.fail(
                f"DLS 2 consumer imports failed ({type(exc).__name__}: {exc}); "
                "ensure tools/dls-brain/requirements.txt (astral, tzdata) is installed",
                pytrace=False,
            )

        self._Brain = Brain
        self._AutomationEvent = AutomationEvent
        self._LightReportEvent = LightReportEvent
        self._PhoneEvent = PhoneEvent
        self._RangeEvent = RangeEvent
        self._SnapEvent = SnapEvent
        self._SensorAdapter = SensorAdapter

        self.cfg = load_dls2_config(include_bedroom=include_bedroom)
        self.state_path = tmp_path / "dls2-night-state.json"
        if self.state_path.exists():
            self.state_path.unlink()
        self.act = FakeActuator(self.cfg, gap_s=0.1, seed=0)
        self._now = start
        self._queue: list[Any] = []
        self._sensor_hosts_map = {
            sid: {"host": host, "key": ""} for sid, host in SENSOR_HOSTS.items()
        }
        self._adapter = SensorAdapter(self.cfg, self._sensor_hosts_map, self._queue.append)
        self.brain = Brain(config=self.cfg, state_path=self.state_path)
        self._occ_seen = 0
        self._edges: list[PublishedEdge] = []
        self._last_state: dict[str, str] = {}
        self._last_reason: dict[str, str] = {}
        self._ambient = {"bar_epp": 0.5, "bedroom_epp": 0.5, "laundry_ep1": 0.5}
        if ambient_lux:
            self._ambient.update(ambient_lux)

        # Initial handshake: Automation ON, SNAP, ranges, owner HOME
        init_evs: list[Any] = [
            AutomationEvent(enabled=True),
            SnapEvent(self.act.snapshot(self._now)),
            *[RangeEvent(light_id=lid, min_k=lo, max_k=hi) for lid, lo, hi in self.act.range_lines()],
            PhoneEvent(phone_id="owner", home=True),
        ]
        self._step_now(init_evs)

        # Connect sensors and deliver initial states
        sids = ["bar_epp", "laundry_ep1"] + (["bedroom_epp"] if include_bedroom else [])
        for sid in sids:
            ents = (initial_entities or {}).get(
                sid,
                {"motion", "occupancy", "static_presence", "tracking_presence"}
                if sid != "laundry_ep1"
                else {"mmwave", "pir", "occupancy"},
            )
            init = (initial_states or {}).get(
                sid,
                {"motion": False, "occupancy": False} if sid != "laundry_ep1" else {"mmwave": False, "pir": False},
            )
            self.link_up(sid, init, entities=ents)

    @property
    def now_epoch(self) -> float:
        return self._now.timestamp()

    @property
    def now_dt(self) -> datetime:
        return self._now

    def room_id(self, canonical: str) -> str:
        return ROOM_KEYS[canonical]["dls2"]

    def _drain_occupancy_events(self) -> None:
        evs = getattr(self.brain, "occupancy_events", None)
        if evs is None:
            return
        for ev in evs[self._occ_seen:]:
            rid = str(ev.room_id)
            st = str(ev.state)
            reason = str(getattr(ev, "reason", ""))
            edge = getattr(ev, "edge", None)
            t = ev.time.timestamp() if isinstance(ev.time, datetime) else float(ev.time)
            self._last_state[rid] = st
            self._last_reason[rid] = reason
            if edge in ("on", "release"):
                self._edges.append(PublishedEdge(t=t, room=rid, kind=edge, reason=reason))
        self._occ_seen = len(evs)

    def _step_now(self, extra_events: list[Any] | None = None) -> None:
        evs = list(extra_events or [])
        if self._queue:
            evs.extend(self._queue)
            self._queue.clear()
        cmds = self.brain.step(self._now, evs)
        self._drain_occupancy_events()
        for _ in range(20):
            for c in cmds:
                self.act.submit(c, self._now)
            self.act.run_until(self._now)
            reps = self.act.pop_reports(self._now)
            if not reps:
                break
            cmds = self.brain.step(self._now, [self._LightReportEvent(r) for r in reps])
            self._drain_occupancy_events()

    def advance_to(self, when: datetime | float, *, step_s: float | None = 1.0) -> None:
        target_dt = when if isinstance(when, datetime) else datetime.fromtimestamp(float(when), tz=self._now.tzinfo)
        if target_dt < self._now:
            return
        step = float(step_s) if step_s is not None else 1.0
        while self._now < target_dt:
            cands = [target_dt, self._now + timedelta(seconds=step)]
            ex = self.act.next_exec_time()
            if ex is not None and ex > self._now:
                cands.append(ex)
            rp = self.act.next_report_time()
            if rp is not None and rp > self._now:
                cands.append(rp)
            nd_attr = getattr(self.brain, "next_deadline", None)
            nd = nd_attr() if callable(nd_attr) else nd_attr
            if isinstance(nd, datetime) and nd > self._now:
                cands.append(nd)
            nxt = min(cands)
            self._now = nxt
            self.act.run_until(self._now)
            self.act.tick(self._now)
            reps = self.act.pop_reports(self._now)
            self._step_now([self._LightReportEvent(r) for r in reps])

    def advance_by(self, seconds: float, *, step_s: float | None = 1.0) -> None:
        self.advance_to(self._now + timedelta(seconds=seconds), step_s=step_s)

    def set_binary(self, sensor: str, entity: str, value: bool | None, at: datetime | float | None = None) -> None:
        if at is not None:
            self.advance_to(at, step_s=1.0)
        host = SENSOR_HOSTS[sensor]
        self._adapter.on_state(host, entity, value, None)
        self._step_now()
        # Flush immediate actuator command execution at +0.15s if queued
        ex = self.act.next_exec_time()
        if ex is not None and ex <= self._now + timedelta(seconds=0.5):
            self.advance_to(ex, step_s=0.1)

    def set_missing(self, sensor: str, entity: str, at: datetime | float | None = None) -> None:
        if at is not None:
            self.advance_to(at, step_s=1.0)
        host = SENSOR_HOSTS[sensor]
        self._adapter.on_state(host, entity, None, None)
        if hasattr(self._adapter, "on_missing"):
            self._adapter.on_missing(host, entity)
        self._step_now()

    def link_down(self, sensor: str, at: datetime | float | None = None) -> None:
        if at is not None:
            self.advance_to(at, step_s=1.0)
        host = SENSOR_HOSTS[sensor]
        self._adapter.on_down(host)
        self._step_now()

    def link_up(
        self,
        sensor: str,
        initial: dict[str, bool | None],
        *,
        entities: set[str] | None = None,
        at: datetime | float | None = None,
    ) -> None:
        if at is not None:
            self.advance_to(at, step_s=1.0)
        host = SENSOR_HOSTS[sensor]
        self._adapter.on_up(host)
        ents = set(entities) if entities is not None else {"motion", "occupancy", "static_presence", "tracking_presence"}
        if hasattr(self._adapter, "on_entities"):
            self._adapter.on_entities(host, ents, {"illuminance"})
        self._adapter.on_state(host, "illuminance", self._ambient.get(sensor, 0.5), "lx")
        for ent, val in initial.items():
            if ent in ents:
                self._adapter.on_state(host, ent, val, None)
        self._step_now()

    def restart(
        self,
        *,
        downtime_s: float = 5.0,
        reconnect_states: dict[str, dict[str, bool | None]] | None = None,
    ) -> None:
        """Persist state, recreate Brain.from_state_file, deliver SNAP + reconnect sensor states."""
        self.brain.save()
        self._now = self._now + timedelta(seconds=downtime_s)
        self.act.run_until(self._now)
        self._queue.clear()
        self._adapter = self._SensorAdapter(self.cfg, self._sensor_hosts_map, self._queue.append)
        self.brain = self._Brain.from_state_file(self.cfg, self.state_path, restarted_at=self._now)
        self._occ_seen = 0
        evs = [
            self._AutomationEvent(enabled=True),
            self._SnapEvent(self.act.snapshot(self._now)),
            *[self._RangeEvent(light_id=lid, min_k=lo, max_k=hi) for lid, lo, hi in self.act.range_lines()],
            self._PhoneEvent(phone_id="owner", home=True),
        ]
        self._step_now(evs)
        self._now = self._now + timedelta(seconds=1.0)
        for sid, init in (reconnect_states or {}).items():
            self.link_up(sid, init)

    def light_ids(self, canonical_room: str) -> list[int]:
        rid = self.room_id(canonical_room)
        return [lt.id for lt in self.cfg.rooms[rid].enabled_lights]

    def light_on_commands(self, canonical_room: str, since: float | None = None) -> list[Any]:
        lids = set(self.light_ids(canonical_room))
        return [
            d for d in self.act.delivered
            if d.kind == "SET" and d.value > 0 and d.light_id in lids
            and (since is None or d.time.timestamp() >= since)
        ]

    def light_level(self, canonical_room: str) -> float:
        return self.act.mean_level(self.light_ids(canonical_room), self._now)

    def is_occupied(self, canonical_room: str) -> bool:
        rid = self.room_id(canonical_room)
        return self._last_state.get(rid) == "people"

    def current_state(self, canonical_room: str) -> str:
        rid = self.room_id(canonical_room)
        return self._last_state.get(rid, "")

    def current_reason(self, canonical_room: str) -> str:
        rid = self.room_id(canonical_room)
        return self._last_reason.get(rid, "")

    def edges_for(self, canonical_room: str, since: float | None = None) -> list[PublishedEdge]:
        rid = self.room_id(canonical_room)
        return [e for e in self._edges if e.room == rid and (since is None or e.t >= since)]

    def first_on_output_time(self, canonical_room: str, since: float) -> float | None:
        cmds = self.light_on_commands(canonical_room, since=since)
        if cmds:
            return cmds[0].time.timestamp()
        return None

    def alerts(self) -> set[str]:
        out: set[str] = set()
        for src in (
            getattr(self._adapter, "alerts", None),
            getattr(self.brain, "alerts", None),
            getattr(getattr(self.brain, "sender", None), "alerts", None),
            getattr(getattr(self.brain, "config", None), "alerts", None),
        ):
            if src:
                out.update(str(a) for a in src)
        return out

    def logs(self) -> list[str]:
        return []

    def scrape_metrics(self, count: int = 1) -> list[str]:
        return [str(sorted(self.alerts())) for _ in range(count)]

    def button_presses(self, sensor: str) -> list[str]:
        return []

    def close(self) -> None:
        pass


def make_rig(
    target: str,
    start: datetime,
    tmp_path: Path,
    *,
    include_bedroom: bool = False,
    apply_static: bool = False,
    initial_entities: dict[str, set[str]] | None = None,
    initial_states: dict[str, dict[str, bool | None]] | None = None,
    initial_lit: set[str] | None = None,
):
    if target == "core":
        return CoreRig(
            start,
            include_bedroom=include_bedroom,
            initial_entities=initial_entities,
            initial_states=initial_states,
            initial_lit=initial_lit,
        )
    if target == "legacy":
        return LegacyRig(
            start,
            include_bedroom=include_bedroom,
            apply_static=apply_static,
            initial_entities=initial_entities,
            initial_states=initial_states,
        )
    if target == "dls2":
        return Dls2Rig(
            start,
            tmp_path,
            include_bedroom=include_bedroom,
            initial_entities=initial_entities,
            initial_states=initial_states,
        )
    raise ValueError(f"Unknown target: {target!r}")
