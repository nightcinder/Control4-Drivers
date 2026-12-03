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
