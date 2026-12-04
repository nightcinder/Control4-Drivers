# Night-Rewrite Judge Interface (`tests/judge_night`)

This file specifies the exact public API that the night-rewrite builder must provide
for the judge suite (`test_judge_night.py`, J1–J16) to drive and assert against:

1. the shared presence core (`dls.presence_core`),
2. the legacy consumer (`tools/dls-presence/dls_presence.py`), and
3. the DLS 2 consumer (`dls2rt.adapter`, `dls.config`, `dls.occupancy`, `dls.brain`, `dls.state`).

The judge suite drives only public inputs, asserts only published outputs, and never
reads private fields (spec section 9.0). Where `docs/presence-night-rewrite-spec.md` (v3)
leaves an exact signature or detail open, this document chooses the simplest contract;
the builder must follow it.

---

## 1. Shared Core: `dls.presence_core`

Module path: `tools/dls-brain/dls/presence_core.py` (importable as `dls.presence_core`).
Pure module: no I/O, no wall-clock reads, no coordinates or radar target inputs. Every
method accepts `t: float` (monotonic seconds, non-decreasing).

### 1.1 Data types

```python
@dataclass(frozen=True)
class SensorSpec:
    sensor_id: str
    sensor_class: str          # "xy" | "nopos" | "nopos-nopir"
    pir: str | None = None     # binary entity object_id for PIR (e.g. "motion")
    presence: str | None = None  # binary entity object_id for presence (e.g. "occupancy")

@dataclass(frozen=True)
class RoomSpec:
    room_id: str
    sensors: tuple[str, ...]   # sensor_ids mapped to this room

@dataclass(frozen=True)
class RoomVerdict:
    occupied: bool
    reason: str                # "pir" | "presence" | "link_down" | "unknown" | "vacant"

@dataclass(frozen=True)
class Edge:
    room: str                  # room_id
    kind: str                  # "on" | "release"
    reason: str                # verdict.reason at the edge
    t: float                   # timestamp passed to the call that emitted the edge
```

### 1.2 `PresenceCore` class

```python
class PresenceCore:
    def __init__(
        self,
        rooms: dict[str, RoomSpec] | list[RoomSpec],
        sensors: dict[str, SensorSpec] | list[SensorSpec],
        *,
        initial_lit: set[str] | dict[str, bool] | None = None,
        log: Callable[[str], None] | None = None,
    ) -> None: ...

    def on_binary(
        self,
        sensor: str,
        entity: str,
        value: bool | None,
        t: float,
    ) -> list[Edge]: ...

    def on_link(
        self,
        sensor: str,
        up: bool,
        t: float,
        *,
        entities: set[str] | frozenset[str] | None = None,
    ) -> list[Edge]: ...

    def tick(self, t: float) -> list[Edge]: ...

    def verdict(self, room: str) -> RoomVerdict: ...
    def verdicts(self) -> dict[str, RoomVerdict]: ...

    @property
    def edges(self) -> list[Edge]: ...     # edges emitted by the most recent call

    @property
    def alerts(self) -> set[str]: ...      # currently active alert strings

    def is_lit(self, room: str) -> bool: ...  # current lit-period flag (for state persistence)
```

### 1.3 Core behavioural contract

- **Input filtering**: `on_binary` ignores undeclared entities (for example `static_presence`, `tracking_presence`, `mmwave_presence` when `presence` is `"occupancy"`). It never falls back to `tracking_presence` or `mmwave_presence`.
- **Initial states & reconnects**:
  - At construction and on every `on_link(sensor, True, t, ...)`, each entity's prior state on that sensor resets to *unseen* (not `False`).
  - The first `on_binary(sensor, entity, value, t)` for an entity after startup or `on_link(..., up=True)` records the baseline state and **never** emits an `on` edge (even if `value is True`).
  - A PIR rising edge requires a known `False -> True` transition (`previous is False and value is True`).
  - For `nopos` / `nopos-nopir` presence rising edge: requires `previous is False and value is True` (from clear).
- **ON rules** (emitted inside `on_binary`, never deferred to `tick`):
  - `xy`: PIR rising edge (`False -> True`) only, at any hour. `presence` rising never emits `on`.
  - `nopos` (future non-laundry): PIR rising edge or `presence` rising edge from clear.
  - `nopos-nopir`: `presence` rising edge from clear.
- **HOLD & RELEASE**:
  - A **lit period** starts on an `on` edge (or via `initial_lit` after restart) and ends on a `release` edge.
  - Inside a lit period:
    - Any declared PIR `True` → `RoomVerdict(True, "pir")`.
    - Otherwise any declared presence `True` → `RoomVerdict(True, "presence")`.
    - Otherwise if any sensor's link is down → `RoomVerdict(True, "link_down")`.
    - Otherwise if any declared entity (that exists on the connected device) is `None` or unseen since link-up → `RoomVerdict(True, "unknown")`.
    - Otherwise (all available declared PIR and presence entities are `False`) → emit `Edge(room, "release", "vacant", t)` immediately and transition to `RoomVerdict(False, "vacant")`.
  - Outside a lit period: always `RoomVerdict(False, "vacant")` (no hold outside a lit period).
  - `tick(t)` is housekeeping only: it never emits an `on` or `release` edge (core adds no timers).
- **Missing entities & link down alerts**:
  - `on_link(sensor, False, t)`: raises alert `presence_sensor_down{sensor=<sensor_id>}` in `core.alerts` (cleared on `on_link(sensor, True, t)`).
  - `on_link(sensor, True, t, entities=...)`: when `entities` is provided, checks declared `pir` and `presence` entities against `entities` once per connect:
    - Missing declared `presence` on an `xy` sensor: runs PIR-only (on and hold) for that connection (so PIR `False` releases even though `presence` is absent), adds `presence_capability_missing{sensor=<sensor_id>}` to `core.alerts`, and logs ONE line containing `presence_capability_missing` and `<sensor_id>` via `log` (never re-logged on `verdict()`/`verdicts()`/`tick()`).
    - Missing declared `pir` on an `xy` sensor: sensor cannot turn the room on; raises the same alert and logs once per connect.
  - Reading `verdict()`, `verdicts()`, `edges`, `alerts`, or `is_lit()` is strictly read-only.

---

## 2. Legacy Consumer: `tools/dls-presence/dls_presence.py`

### 2.1 Configuration (`load_rooms` and `RoomCfg`)

- `load_rooms(path, log=print) -> dict[str, RoomCfg]`:
  - Per-sensor `esp` dict accepts: `host`, `class` (`"xy"` | `"nopos"` | `"nopos-nopir"`), `pir`, `presence` (and legacy `"entity"` for unchanged Laundry), optional `key`, `applyStatic` (bool), `numbers` (dict).
  - **Removed keys rejected (spec 3.4, J14)**: if any room or sensor entry carries `night.stuckOnMin` (or `night`), `restoreHoldSec`, or `nightPir`, `load_rooms` MUST raise `ValueError` (or a `ValueError` subclass) whose message names the rejected key and states it was removed by this rewrite.
- `RoomCfg(key, sources, stuck_min, esp, robot)` (and optional keyword compatibility for Laundry unchanged).
- **Laundry exclusion (spec 5, J13)**: room key `"Laundry"` (or `laundry_ep1` unchanged path) keeps its exact existing `legacy_ref` behaviour (hallway PIR alone with `mmwave=False` stays `0 clear`; `mmwave=True` + `pir=True` -> `1 esp`; clearing -> `0 clear`). The v3 PIR-only rule is NOT applied to Laundry.

### 2.2 Public driving hooks (`EsphomeWatcher`, `Poller`, mock `APIClient`)

- `EsphomeWatcher(room_esp, port=ESPHOME_PORT, log=print, *, clock=time.time)`:
  - Accepts an optional `clock` callable returning float seconds (default `time.time`), used for timestamps passed into `presence_core` inside callbacks.
  - Connects using `aioesphomeapi.APIClient` (mockable via `sys.modules["aioesphomeapi"]`).
  - On connect:
    - Calls `list_entities_services()` and checks declared `pir` / `presence` entities (passes entity object_ids to `presence_core.on_link(sensor, True, clock(), entities=...)`).
    - If `applyStatic` is set on the device config, presses `apply_static_range_settings` (and `apply_static_sensitivity_settings` if present) on the mock `APIClient` (`cli.button_command(key)`).
    - Subscribes via `cli.subscribe_states(cb)` and forwards declared PIR and presence binary updates (including `missing_state=True` as `None`) into `presence_core.on_binary(...)` inside `cb`.
    - Sets module-level `_wake.set()` immediately whenever `presence_core` emits an edge (`on` or `release`), so the poller wakes without waiting for the 0.5 s tick (spec 4.5).
  - On disconnect: calls `presence_core.on_link(sensor, False, clock())` and records `presence_sensor_down{sensor=...}` in `watcher.alerts`.
  - Public read-only attributes/methods:
    - `watcher.alerts -> set[str]` (active alerts including `presence_sensor_down{sensor=...}` and `presence_capability_missing{sensor=...}`).
    - `dls_presence.metrics_text(watcher) -> str` (strictly read-only; scraping 100 times never mutates state or duplicates logs/alerts).
- `Poller(rooms, *, token, transport, notify, log=print, clock=time.time, esp=None, robot=None, occ_repeat=None)`:
  - `transport(lines: list[str]) -> list[str]`: recording transport receiving `HELLO`, `PRESENCE`, and `OCC <roomKey> <1|0> <src> <token>` lines.
  - `Poller.tick(now=None)`: evaluates rooms at `now` (or `clock()`).
  - For v3 core-managed rooms (non-Laundry):
    - `OCC <roomKey> 1 <src> <token>` when occupied, where `<src>` is `RoomVerdict.reason`: `pir`, `presence`, `link_down`, or `unknown`.
    - `OCC <roomKey> 0 vacant <token>` on core `release` (DLS 1 itself owns the Lua off-delay timer; legacy `dls_presence` publishes `0 vacant` immediately on release and `1 pir` immediately if PIR rises again).
    - Link down / unknown while lit: holds `OCC <roomKey> 1 link_down` / `1 unknown` across outages ≥ 3 min (`SRC_UNKNOWN_SEC = 180` / `UNKNOWN_DEGRADED_SEC = 180`), transitioning to degraded-vacant (`0 link_down` / `0 unknown`) only after 2 h (`DEGRADED_VACANT_AFTER = 7200`, spec 4.3 & J10).
    - No night stuck timer, no daytime stuck timer on v3 rooms, no `nightPir` gate, no night static reset.

---

## 3. DLS 2 Consumer: `dls2rt.adapter`, `dls.config`, `dls.occupancy`, `dls.brain`, `dls.state`

### 3.1 Configuration (`dls.config`)

- `load_config_dict(raw: dict) -> HouseConfig` / `load_config(path: Path) -> HouseConfig`:
  - Per-sensor config supports:
    ```yaml
    sensors:
      bar_epp:
        host: <bar_epp_ip>
        class: xy          # "xy" | "nopos" | "nopos-nopir"
        pir: motion
        presence: occupancy
    ```
    (And `laundry_ep1` with `class: nopos`, `pir: pir`, `presence: mmwave`, excluded from v3 PIR-only rules per spec 5 / J13.)
  - **Removed keys rejected (spec 3.4, J14)**: `load_config_dict` MUST raise `dls.config.ConfigError` whose message names the key and states it was removed by this rewrite for EVERY key below:
    - Pre-v1: `on_evidence` (`agree_window`, `night_gate`), `sensor_night.stuck` (and `sensor_night`), per-sensor `night_pir`, `evidence`, `static_trust`.
    - v1: `entry_zones`, `day_on`, `probe`, `unconfirmed_max`, `still_max`, `mask_dwell`, `exit_grace_s`.
    - v2: top-level `presence` block and each key inside it (`night`, `frame_ms`, `jump_max_m`, `pir_pair_s`, `confirm_travel_m`, `reacq_radius_m`, `handoff_s`, `moving_min_m`, `move_window_s`, `no_evidence_grace_s`, `position_missing_s`, `long_hold_alert`); per-sensor `static` and `targets`; per-room `presence.ghost_masks`.

### 3.2 Adapter (`dls2rt.adapter.SensorAdapter`)

```python
SensorAdapter(config: HouseConfig, sensor_hosts: dict[str, dict], emit: Callable[[Any], None])
```

- Public callbacks driven by tests:
  - `on_up(host: str) -> None`: new API connection for `host`.
  - `on_entities(host: str, binary_ids: set[str], lux_ids: set[str]) -> None`: entity inventory reported on connect (used to check declared `pir` / `presence` presence and raise `presence_capability_missing{sensor=...}` once per connect).
  - `on_state(host: str, object_id: str, value: bool | float | None, unit: str | None) -> None`: forwards declared `pir` and `presence` binary values (including `None` for unknown) and `lx` lux readings via `emit(...)`. Ignores undeclared entities (`static_presence`, `tracking_presence`, `mmwave_presence`, target coordinates).
  - `on_missing(host: str, object_id: str) -> None`: reports `value=None` (unknown) for a declared binary entity (not a full link drop).
  - `on_down(host: str) -> None`: connection loss; emits link-down event once per disconnect and raises `presence_sensor_down{sensor=...}` in `adapter.alerts` (and/or `brain.alerts`).
- Public read-only attributes:
  - `adapter.alerts -> set[str] | list[str]` (active alerts including `presence_sensor_down` and `presence_capability_missing`).
  - `adapter.hosts -> dict[str, str]`.
- Note on events between `SensorAdapter` and `Brain`: the harness forwards every event passed to `emit(...)` directly into `Brain.step(now, events)` without inspecting or synthesizing private event classes.

### 3.3 Brain, `OccupancyEvent`, Persistence & Actuator (`dls.brain`, `dls.occupancy`, `dls.state`)

- Lifecycle (same as `tests/judge/INTERFACE.md`):
  - `Brain(config=HouseConfig, state_path=Path)`
  - `Brain.step(now: datetime, events: list[Any]) -> list[Command]`
  - `Brain.save()`
  - `Brain.from_state_file(config, state_path, restarted_at=datetime) -> Brain`
  - `brain.alerts` (and `brain.sender.alerts`, `brain.config.alerts`): active alert strings, including `presence_sensor_down{sensor=...}` and `presence_capability_missing{sensor=...}`.
- Published occupancy events (`dls.occupancy.OccupancyEvent`):
  ```python
  @dataclass(frozen=True)
  class OccupancyEvent:
      time: datetime
      room_id: str
      state: str          # "people" | "clearing" | "vacant" | "robot" | ...
      reason: str         # "pir" | "presence" | "link_down" | "unknown" | "vacant" | ...
      edge: str | None    # "on" | "release" | None
  ```
  - `brain.occupancy_events: list[OccupancyEvent]` — public append-only list recording every core edge (`on`, `release`), room occupancy state change (`vacant -> people`, `people -> clearing`, `clearing -> vacant`, `clearing -> people`), and hold-reason change (`pir -> presence`, `presence -> link_down`, `presence -> unknown`, etc.).
- Room mapping (spec 4.2, 4.3, 7.2):
  - Core `on` edge → `people` in the same `Brain.step` call (light `SET > 0` command emitted at once, delivered `<= event + 2.0 s` through `FakeActuator`).
  - Core `release` edge → `clearing` for the profile's `off_delay` (day) or `off_delay_night` (night), then `vacant` (lights off).
  - Core `on` edge (PIR rise) during `clearing` → immediately returns to `people` (cancels clearing, lights stay on).
  - Link down or unknown while lit → holds `people` with `reason` `"link_down"` / `"unknown"`, not released under 3 min (`UNKNOWN_DEGRADED_SEC`), degraded-vacant after 2 h (`DEGRADED_VACANT_AFTER`).
  - Restart (`Brain.save()` + `Brain.from_state_file(...)`, J16): persists each room's lit-period flag; after restart, fresh sensor states resume hold/release if lit, or stay vacant if not lit (even if `occupancy=True, pir=False`).
  - Laundry (`laundry` / `laundry_ep1`): unchanged by v3 (hallway PIR alone does not turn lights on; PIR + radar together turns lights on; both clearing turns lights off after `off_delay`).

---

## 4. Replay Fixture Schema (`fixtures/greatroom-presence-replay.csv`)

Used by J3, J5, J7, J8, J15:
- Columns: `ts,sensor,entity,value`
- Local time (`America/New_York` / house local time), change rows only, sorted by timestamp.
- Sensors: `bar` (mapped to `bar_epp` / `living_room` / `LivingRoom`), `bedroom` (mapped to `bedroom_epp` / `upstairs` / `Bedroom`).
- Entities: `motion` (PIR), `occupancy` (presence), `static_presence`, `tracking_presence`.
- Values: boolean (`True`/`False`/`1`/`0`/`on`/`off`) or empty/`None`/`unknown` for unknown.
- Each `(sensor, entity)` holds its last value until its next row.

---

## 5. Fixture Hooks Used by `tests/judge_night`

| Fixture / Helper | Purpose |
|---|---|
| `target` (parametrized `"core"`, `"legacy"`, `"dls2"`) | Runs J1–J12 against all three targets through a unified `NightHarness` facade |
| `consumer` (parametrized `"legacy"`, `"dls2"`) | Runs consumer-only tests (J13, J14) against both consumers |
| `make_rig(target, ...)` | Constructs an isolated harness with injected clock, mock `APIClient` / recording transport (legacy), or `SensorAdapter` + `Brain` + `FakeActuator` (DLS 2), or `PresenceCore` directly |
| `replay_csv_path` | Resolves `fixtures/greatroom-presence-replay.csv` (fails explicitly if missing; never uses placeholder data) |
| `j13_golden` | Loads `fixtures/j13_golden.json` produced from `legacy_ref/dls_presence_current.py` |
