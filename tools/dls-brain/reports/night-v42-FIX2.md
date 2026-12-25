STATUS: judge 242/242, suite 273 passed 1 failed, presence 27

Product code only: `dls/` (brain, occupancy, presence_core, feedback, daylight), `dls2rt/` (runtime, introspect, weather, adapter), `dls_presence.py`. No tests, judge, docs, packages or git writes (one transient `git stash`/`pop` to compare against HEAD; tree restored).

## 1. MAJOR 1: vacant at start clears holds
Root cause: FIX1 item 2 passed `keep_holds=lights_on` to `_settle_room`, so a room judged vacant kept its hand/scene hold, and `can_send` then refused the vacancy fade.
Fix: removed `keep_holds`. The vacant branch of `_settle_room` always clears holds (start and return from fallback). Rooms with presence keep theirs (that branch never cleared). The vacancy fade follows as before FIX1.

## 2. MAJOR 2: start-up waits for sensors
Root cause: `PresenceCore.begin()` marked every unseen sensor down on the first step, so rooms started at once.
Fix: `begin()` only records the start time. A never-connected sensor is not ready (`room_ready` false) and not "down for grace" until `STARTUP_CEILING_S` (30 s). At the ceiling it is marked down. Its 3 min grace counts from boot (existing judge `never_connected_is_down_from_startup` requires fallback ~3 min after boot and the alert at boot), so fallback lands 3 min after start, not 3:30. The `presence_sensor_down` alert still shows from boot (the runtime suppresses it in its own start-up grace). `core.tick(grace=False)` + a second tick after `_start_rooms` keep rooms starting before a grace that ran out in a long step gap. `_enter_fallback` now reconciles first, like `_step_fallback_room`.

## 3. MAJOR 3: Open-Meteo always fetched and logged
`_run_weather` now always starts. `BrainLog.sensor` writes a `daylight` line per sample with all four radiation values, `outdoor_lux` (shortwave x 110) and whether thresholds are set. `Daylight.factor` already used the estimate only when `outdoor_estimate` is set; unchanged.

## 4. MAJOR 4: shadow runs the restart path
Removed the shadow exceptions: sensor re-read set at restart, daylight restart warmup, SNAP wait in `_start_rooms`, and the early return in `reconcile_light`. Shadow now waits for the SNAP and sensors like live; only sending is suppressed (`shadow_log`). Not run in shadow: the state file (shadow never reads or saves one, so every shadow start is a fresh state; start-up comes from real light levels, so this matches 4.3).

## 5. FIX1 item 4: fallback entry uses this step's Home/Away
`_step_sensor_room` was split into `_run_room_edges`. A `to_fallback` edge (and the rest of that room's edges) is deferred and runs after `update_house_presence`, together with the stepping of fallback rooms.

## MINORs fixed
- Arrival lighting skips rooms in fallback or not yet started.
- Adapter `alerts` guarded by a lock (set/discard and the metrics read).
- `/arrival` token compared with `hmac.compare_digest`. The query-string token is still accepted: Tailwind and the phone shortcut may use it; header-only would break them. Maintainer to decide.
- Weather: `inf` radiation rejected. Daylight estimate accepts a `time` up to 15 min in the future.
- Not fixed: hand logic for `end_fade_raise`/`hand_outside_hours` in fallback (not small or safe), `unknown` hold with no grace (note only), keypad press after `-` (rare), `/status` unauthenticated.
- Living Room latch in the start-up window is gone with item 2.

## Open items
- `test_scenario_december_workday` fails (1 of 274). Restart at 18:45 is mid-clearing under the Dinner scene hold with the sensor clear. Under MAJOR 1 and spec 4.3 the room is vacant, the hold clears and the light fades off at 18:45:01, then walks in at 19:00. The test compares with an uninterrupted run (no fade). Same class as S6 seed 29: stale under v4.2, needs adjudication (I cannot edit tests). The restarts at 06:25 and 17:40 alone pass the equivalence check.
- `tools/check_public.py` reports 1 finding, in `tests/judge_night/RESULT.md:30` (a Windows home path). That is a judge file, outside my scope; none in product code.
- `tools/dls-brain/.tmp-full5/` untracked, as before; keep it out of the commit.
- Not run: GitHub Actions, hardware.
