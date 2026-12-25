STATUS: 235/235 judge

Build of `docs/presence-night-rewrite-spec.md` v4.2 on `night-rewrite-spec` (5c2f4fb). Judge: `tools/dls-brain/tests/judge_night`, 235 passed, 0 failed (baseline was 19 of 235). `tools/check_public.py`: 0 findings. Nothing was committed or staged.

## Ported from A.diff

`git apply --reject` of A.diff (without its `dls_presence.py` part) applied cleanly except one import hunk in `brain.py`, which I did by hand. v8 code in `brain.py` (the wake quiet end, `_step_sensor_wake`) was left as it was, so J20 holds. What came across, and what became of it:

- `presence_core.py`: kept the shape (specs, edges, reasons, read-only verdicts, alerts, "first value is a baseline"). The v3 API did not fit the v4.2 judge, so the module is rewritten: `on_link(sensor, up, entities, t)`, `start(rooms_lit, t)`, `tick(t)`, `RoomVerdict.mode`, `to_fallback` / `to_sensor` edges, one 3 min grace timer, fused rooms, unknown entity = down. The `expire()` call and the 2 h degraded path are gone.
- `occupancy.py`: kept the core-edge to `people` / `clearing` / `vacant` mapping, the published `OccupancyEvent` records and house presence. Deleted: the whole Laundry path (`LEGACY_RULE_ROOMS` and its frozen constants, `_entry_ready`, night gate, `_refresh_static_trust`, stuck timers, `uncertain`, `uncertain_off`, `degraded`, `radar_at` / `pir_cleared_at`), `next_deadline`.
- `config.py`: kept per-sensor `class` / `pir` / `presence`, required class, and the `_reject_removed` helper; reworked into the v4.2 removed-key rules (see below).
- `adapter.py`: rewritten around a tri-state link (unseen, down, up). `introspect.py`, `runtime.py`, `sim/world.py`, `state.py`, `house.yaml`: A's changes kept where they still fit, then adjusted.
- Not ported: the Laundry exception, all of A's `dls_presence.py` work (legacy tracker, `CoreRoomTracker`, OCC output). The legacy consumer is deleted instead.

## REVIEW.md findings for build A

| Finding | Fix |
|---|---|
| BLOCKER: a sensor with no declared entities releases a lit room (`active_roles()` empty) | There is no role fallback any more. A missing declared entity makes the sensor down (`presence_capability_missing` once per connect, plus `presence_sensor_down`). A down sensor never releases; the room follows the 3 min grace. Tested by J11 (xy and nopos-nopir, lit and vacant). |
| MAJOR: `Device.down` starts True, so a never-connected sensor raises nothing | The adapter tracks unseen / down / up and always emits `SensorLostEvent` on the first `on_down`. The core's `begin()` marks never-seen sensors down at the first step, raises the alert and starts the grace there. J16 `never_connected`. |
| MAJOR: `on_up` without an entity list compares a first `True` with the old `False` | Every connect emits `SensorLinkEvent(up, None)` before any state, whatever the transport order; the core resets baselines on it. Runtime replay orders link events before states. J9 `up-before-inventory`. |
| MINOR (legacy): `degraded_src`, `uses_core()` / `core_sensors[host]` | Moot: the legacy consumer is deleted. |
| MINOR: `reread_sensors` ignores a PIR-only report | `reread_sensors` is gone. A room starts when no sensor of it is pending (`room_ready`): a sensor is done when all its declared entities reported or it is down. |
| MINOR: list-typed `sensors` / `rooms` crash | `ConfigError` for `sensors`, `rooms`, `profiles` and `scenes` that are not mappings. J14. |
| MINOR: `BrainLog.sensor()` drops link and unknown events | `introspect.py` logs `link` and `missing_state` to the Loki `sensor` stream. |

## What v4.2 adds, and where

- Start rules (4.1): PIR rise for `xy`; PIR or presence rise for `nopos`; presence rise for `nopos-nopir`; no radar-only on.
- Start-up from real state (4.3): no saved lit flag. A room starts from the SNAP light levels and the sensors' real presence (`Brain._start_rooms`, `OccupancyManager.start_room`). Saved room state is overwritten by it. Lights on and no presence get the vacancy fade, also after a restart with a state file.
- Late start (OA7): wake catch-up at the clock level with a 1 s fade (`Sender.wake_target`).
- Dropped sensor (4.4): 3 min grace, then fallback mode (assumed-room rules with `hours`; Laundry, with no `hours`, does nothing automatic); on return the 4.3 rule runs again.
- Gradual returns (4.2): new `return` transition (30 s, normal lane); the grace restore changed from 1 s priority to the same 30 s fade; a light at target gets no command.
- Offline lights rejoin (7.5): an unavailable light is sent nothing, its first level report is not a hand, it is put back in line at once. `enabled` removed from lights; `enabled_lights` became `lights`; Living Room Lamp 480 is back in `house.yaml`.
- Daylight (7.4): room lux, then the Open-Meteo estimate (`OutdoorEstimateEvent`, shortwave x 110, 6 h limit, `outdoor_estimate` thresholds), then the sun curve. The outdoor station is gone. `dls2rt/weather.py` fetches every 10 min.
- Fused rooms, unknown entity = sensor down, `/arrival` = forced Home 15 min in the brain (`forced_home_until`, no Away debounce meanwhile).
- Config: every key of 3.4 is rejected at root, sensor, room, profile, `daylight`, `robot` and light level, with a message that names the key and says "removed". Containers must be mappings. Duplicate sensor hosts and sensors with no class are refused with an alert. `outdoor_lux`, `lux`, light `enabled`, `uncertain_off` are gone from the schema.
- Environment: `DLS2_TRACK_DISTANCE_M`, `DLS2_TRACK_WINDOW_S`, `UNKNOWN_DEGRADED_SEC`, `DEGRADED_VACANT_AFTER` are logged as removed and ignored.
- Upstairs is a sensor room on `bedroom_epp` in `house.yaml` (OR14).
- `dls_presence.py` (now 3.0.0) is the DLS 2 instance (7.1): deleted the EA-1 `send` / `ea1_batch`, `RoomCfg`, `load_rooms`, `RoomTracker`, `Poller`, the OCC and PRESENCE output, rooms.json handling (and `rooms.example.json`), the legacy ESPHome watcher with its `numbers` replay and Apply presses, and every legacy fault clock. Kept: household polling (UniFi, Life360), `/arrival` (now submits `ArrivalTriggerEvent`), the robot input, the status pages, and a read-only ESPHome client for the adapter.
- Appendix C rows removed from code: 3, 4, 6, 7, 8, 9, 10, 12, 13, 14, 15, 16, 17, 21, 35. A grep of `dls/`, `dls2rt/`, `sim/` and `dls_presence.py` finds no stuck, agree window, night gate, trust, uncertain, degraded, `lux_sensor` or `outdoor_lux` code. The names appear only in the removed-key list and the one old-state loader (`uncertain` saved as `vacant`).

## Judge cases still failing

None.

## Untested or only lightly tested

- `tools/dls-presence/dls_presence.py` has no test. Its old tests cover the deleted consumer. I only imported it, called `metrics_text()` and the status page, and built the runtime and `attach_sensors` against `house.yaml`.
- Not run against hardware, the real ESPHome API, Control4, Open-Meteo, Prometheus, UniFi or Life360. The second API client check (10.1) and `/arrival` repointing are port tasks.
- The Open-Meteo request and parse are unit tested with fakes (`tests/rt/test_weather.py`, 5 cases); the 10 min runtime task is not exercised.
- The startup alert hold (30 s) in `Runtime._publish` has no test.
- Old suites were not migrated and many fail by design (list in `SPEC-QUESTIONS.md`, item 19). I ran single files for hints only. `test_scenarios.py` runs, but its expectations are the old rules. The CI step that runs `tools/dls-presence/test_dls_presence.py` will fail until those are migrated. `docs/` and `judge_night/` are untouched.
- `house.yaml` has no Living Room fallback `hours` and no `outdoor_estimate` thresholds (port tasks).
- Spec choices I took are listed in `SPEC-QUESTIONS.md` (19 items).
