# Judge interface (tests/judge)

The judge suite touches the brain only through `judge_adapter.py`. This file
lists what the adapter expects. An implementer satisfies it in the brain
code; no judge test needs editing. Where the stage-1 brain lacks something,
the adapter falls back to the closest existing API so that tests fail on
behaviour (wrong or missing light commands), never on an import error. The
fallbacks taken in a run are printed at the end of the pytest output
("judge adapter fallbacks taken").

## Brain lifecycle

| Interface | Use |
|---|---|
| `dls.brain.Brain(config=HouseConfig, state_path=Path)` | first start, state file may not exist |
| `Brain.from_state_file(config, state_path, restarted_at=datetime)` | start after a restart (reads the saved state) |
| `Brain.step(now: datetime, events: list) -> list[Command]` | one step; `now` is timezone-aware, any sub-second value |
| `Brain.save()` | called by the harness just before a restart (the brain may also save on its own) |

The harness steps the brain on every whole second and at every exact moment
something happens (a scripted event, a command reaching a device, a report
arriving). Commands returned from a step are queued in the fake actuator at
that same moment; reports caused by them are fed back in the same instant.

## Commands (brain to actuator)

`Command` objects need these attributes:
`kind` (`"SET"` or `"CCT"`), `seq` (int), `light_id` (int), `value` (int:
level 0-100 or kelvin), `fade_ms` (int), `priority` (bool, the `P` lane) and
`transition` (str). `transition` is printed for diagnosis only; no check
reads it.

## Events (actuator / sources to brain)

| Class (module `dls.brain`) | Fields | Status on HEAD 08d1231 |
|---|---|---|
| `SensorEvent` | `sensor_id, occupancy, pir, track, lux` (None = not in this event) | present |
| `SensorLostEvent` | `sensor_id` - the sensor is unknown (disconnected or no value, spec 8.4) | **missing**; fallback: an all-None `SensorEvent` |
| `RangeEvent` | `light_id, min_k, max_k` - an `R` line (spec 9.1) | **missing**; fallback: R lines not delivered |
| `PhoneEvent` | `phone_id, home` | present |
| `RobotEvent` | `room_id, active` | present |
| `SceneEvent` | `room_key, scene_name` - an `S` line | present |
| `LightReportEvent` | `report: dls.state.LightReport` - an `L` line | present |
| `SnapEvent` | `reports: list[LightReport]` - a `SNAP` answer | present |

`dls.state.LightReport(light_id, level, target, kelvin, ramp_left_ms, is_lifx,
reported_at)`. `level=None` (and target/kelvin/ramp None) is the `-` of spec
9.1: an unreadable light. Lutron reports carry `target=None`.

Lux: the harness sends lux as `SensorEvent(sensor_id, lux=x)` for every
sensor named in a room's `daylight:` or `robot:` block, including a sensor
listed only there (spec 4.2). ESPHome mode sends a value only when it changes
by 0.1 or more; `periodic10` mode sends one every 10 s. The value is the
scripted ambient lux plus the lights' own light (`own_light` table at the
mean real level of the room's enabled lights; Laundry: 0 to 80 gives about
37 lux, measured 2026-12-02).

## Outputs the judge reads besides commands

| Interface | Use |
|---|---|
| alerts as strings in any of `brain.alerts`, `brain.sender.alerts`, `brain.config.alerts` | F17: an alert about a room names the room id |

## Config

- `dls.config.load_config_dict(dict) -> HouseConfig`, raising
  `dls.config.ConfigError` for a config it refuses as a whole. Spec 10: a
  faulty profile refuses only the rooms that use it (F34), so for that case
  the loader must return a config without those rooms, not raise.
- The judge loads `config/house.yaml`, sets `owner: brain` on every room and
  adds the v5 profile key `off_delay_night: 3m` to `living`. If the loader
  refuses that key the adapter drops it and notes it (tests that need it then
  fail on behaviour).
- Attributes the harness reads: `config.rooms[id]` with `profile, source,
  sensors, enabled_lights (each .id), hours, daylight (.lux_sensor,
  .own_light), robot (.lux_sensor), wake (.hold_until)`; `config.profiles[id]`
  with `curve, interp, cct, hand, off_delay, night_glide_from, hold` and
  optionally `off_delay_night`; `config.sensors[id].track`;
  `config.lights_by_id[id]` with `.enabled, .room_id`; `config.scenes[key][name]`
  with `.rooms, .levels`; `config.location, wake_workday, wake_weekend`.

## Library functions used directly

`dls.curve.evaluate_curve`, `dls.curve.resolve_time_expr`,
`dls.curve.round_half_up`, `dls.curve.HOME_TZ` (time and rounding helpers
for the judge's own expectations), `dls.state.save_state`,
`dls.state.PersistedState` (OPUS11f only). The sim's own-light lookup is the
judge's own copy (`judge_harness.own_light_lux`).

## Round 3 (spec v6, `test_judge_r3.py`)

New or newly used interfaces. Status is on HEAD 85715c4. As before, a missing
interface falls back so the test fails on behaviour, and the fallback is
printed at the end of the run.

| Interface | Use | Status on 85715c4 |
|---|---|---|
| `dls.brain.AutomationEvent(enabled: bool)` | the `A on|off` line (spec 9.1, 9.4). The harness now sends `A on` at first start and after every restart, before the `SNAP`, as the actuator does after `AUTH`. A v6 brain starts with Automation off, so every judge run needs this line | present (brain defaults to on, so the round-2 results are unchanged) |
| `brain.shadow_log` | spec v6 13 step 5: list of would-be commands, each an object or dict with `time, light_id, kind, value` and optionally `transition`. Read through `A.shadow_log(brain)` | **missing**; fallback: empty list |
| config top-level `shadow: true` | shadow mode | **refused** (`Unknown key(s) in root`); fallback: config without it |
| room key `end_fade_raise: stay | <duration>` (`assumed` rooms) | hand raise during the end fade (spec v6 6). `judge_config_v6` sets `stay` on upstairs and guest_bedroom, `1h` on downstairs_lamps | **refused** (the room is refused, then the scene that names its light fails the whole config); fallback: v5 config |
| `Brain.save()` and the state file | R3-04 counts writes of `state_path` (its mtime, polled every second); R3-01 checks the file never exists in shadow mode | present |
| `SensorEvent(occupancy=..., pir=...)` with one field at a time | R3-08 sends PIR and presence as separate events. `occupancy` is the sensor's presence input (`presence:` in the v6 config, `entity:` in v5) | present |

Harness additions (no effect on the round-2 tests):

- `Rig(..., automation=True | False | None)`: the `A` line sent after each
  `AUTH`. `True` (default) sends `A on`; `None` sends no `A` line; `False`
  sends `A off` and turns the fake actuator's own switch off.
- `Rig.set_automation(when, on)`: the switch changes; the fake actuator follows
  at once and sends `A on|off`.
- `FakeActuator.automation`: while `False` the fake actuator refuses `SET` and
  `CCT` (recorded in `refused` with result `AUTO_OFF`), as spec v6 9.4 asks of
  the real one.
- `Rig.restart(when, downtime_s, link_delay_s=0)`: with `link_delay_s` the
  brain comes back first and runs on its other sources (ESPHome at +1 s);
  commands it emits before the link is up are recorded in `rig.emitted` but
  lost; the `A` line, `SNAP` and `R` lines arrive when the link comes up.
- `Rig.hand_colour(when, light, kelvin)` / `FakeActuator.hand_kelvin(...)`: a
  colour change in the LIFX app; level and target unchanged, one report with
  the new kelvin.
- `judge_adapter.judge_config_v6(mutate=None, top=None)`: the v6 config
  (v5 keys plus `end_fade_raise`, plus top-level keys such as `shadow`). If the
  loader refuses a v6 key, or refuses a room because of one, the adapter notes
  it and loads the v5 form.

Not yet in the harness (open for a v6 brain): the config file
`config/house.yaml` is still the v5 form (two great-room EPPs, `entity:`,
`static_range_m`); the judge reads it as is. The v6 sensor keys (`presence`,
`evidence`, `on_evidence`) are not exercised: R3-08 uses the v5 key names,
which carry the same inputs.

## Round 4 (spec v7, `test_judge_r4.py`)

New interfaces. Status is on HEAD e6beb1e. As before, a missing interface
falls back so the test fails on behaviour, and the fallback is printed at the
end of the run.

| Interface | Use | Status on e6beb1e |
|---|---|---|
| `dls.brain.AckEvent(seq: int, ok: bool, reason: str \| None)` | an `OK <seq>` (`ok=True`, `reason=None`) or `ERR <seq> <reason>` line (spec v7 9.1, M5). `reason` is one of `RANGE`, `LIGHT`, `BUSY`, `REPLACED`, `OFF` | **missing**; fallback: answers not delivered |
| `dls.brain.LinkDownEvent()` | the actuator session ended (spec v7 9.1, M4) | **missing**; fallback: nothing delivered |
| `SnapEvent(reports, reconcile=False)` | a periodic SNAP (ordinary reports, 9.1). The first SNAP of each session stays `reconcile=True` (the default) | present |
| `brain.next_deadline` (a datetime or None, or a method with no arguments returning one) | the next moment the core must be stepped without a new event; at least every pending night-gate end (spec v7 8.1, 13 step 3). The harness steps the brain at that moment, as the runtime does | **missing**; fallback: 1 s tick and events only |
| `brain.writer_log` | spec v7 9.5: one entry per light report, an object or dict with `time, light_id, level, src` (`dls`, `scene`, `unknown`) and optionally `would` (the would-be level of a shadow difference) | **missing**; fallback: empty list |
| `brain.alerts` (and `brain.sender.alerts`, `brain.config.alerts`) | spec v7 13 step 3: the conditions active **now**. An alert disappears when its condition ends (`Light <id> not responding` when the light next confirms a command; the state-file alerts after a good write) | present, but alerts never clear |
| `Brain.from_state_file(...)` with a corrupt file | spec v7 5: no exception; alert naming the state file; first-start rules | raises `JSONDecodeError` |
| `Brain.step` / `Brain.save` with an unwritable state path | spec v7 5: no exception, no `sleep` in any `dls.*` module | sleeps, then raises |
| `config.alerts` for a refused scene group | spec v7 10: a scene group key with a space is refused alone, with an alert naming it | accepted |
| sensor key `entity` | spec v7 10: refused (unknown key) | accepted |
| `tools/build_c4z.py` `PACKAGE_NAMES["dls-actuator"]` | spec 11 | missing |

Harness additions (no effect on earlier tests unless noted):

- `Rig(..., acks=True)`: the fake actuator's `OK`/`ERR` answers are delivered
  as `AckEvent`s, in the same instant as the device acts (or refuses). The
  fake answers `ERR OFF` (Automation off), `ERR REPLACED` (a newer command
  replaced a queued one), `ERR LIGHT`/`ERR RANGE` (as before, now answered),
  `ERR BUSY` (`FakeActuator.busy_next(light, count)`), and `OK` (delivered, or
  lost on the way by `ignore_commands`). Default `False`: earlier tests get no
  answers, as before.
- `Rig(..., periodic_snap_s=60)`: a non-reconcile SNAP of the real light state
  every that many seconds while the link is up.
- `Rig.link_down(when)`: the session ends with the brain still running; the
  actuator drops its queues and sends nothing; the brain gets `LinkDownEvent`;
  commands it emits meanwhile are recorded in `emitted` and lost.
  `Rig.link_up(when, snap_delay_s=0.2)`: the `A` line (the actuator's own
  switch) at `when`, the reconcile SNAP and `R` lines `snap_delay_s` later.
- `Rig.actuator_switch(when, on)`: the actuator's own switch changes with no
  `A` line to the brain (lost line, or link down).
- `Rig.dls_write(when, light, level, fade_ms=2000)`: the old DLS writes a light
  (shadow mode). Not a hand, not a scene: not in `truth.hands`.
- The harness steps the brain at `next_deadline` (all tests; a brain without
  it is stepped as before).
- `judge_adapter.judge_config_house(mutate=None, top=None)`: the shipped
  `config/house.yaml` as is (great room: `bar_epp` only), every room
  `owner: brain`, no fallback.

Judge changes (affect earlier tests too, spec v7 14):

- `check_s1` enforces the night gate: inside the sensor night window a light
  delivered before the gate end is a failure, and a visit shorter than the
  gate must stay dark. The gate starts at the entry, or at the sensor re-read
  (`back + 1 s`) after a restart that covered the entry or the gate wait.
  Exception: a grace restore (the room really showed light within 180 s
  before the entry): the round-3 rule (entry or gate end) applies.
- `check_s3`: commands within 3 s of a scripted entry or of an allowed walk-in
  moment are exempt only if they are raises (`SET` above the real level).
  Hands and scenes keep the 3 s exemption for any command.
- `test_judge_r3.py` R3-01: the hand-on-478 check is removed (spec v7 9.5: a
  hand in shadow is `src=dls`). R4-14 checks the in-memory scene hold.
- `test_judge_faults.py` F19: the lux-only test sensor uses `presence:`
  instead of the refused `entity:`.
