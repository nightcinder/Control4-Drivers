STATUS: judge 340/348, c4sim 51/72, suite 273 passed 2 failed, presence 26

# Night v4.2 fix round 5 (spec v4.4)

Tree: `night-rewrite-spec` at 47163c1 plus uncommitted working-tree changes (no git writes; one `git stash` / `stash pop` pair was used to compare a test against HEAD and restored at once). Python: the judge-night venv. Lua 5.4 for c4sim. Choices and open points: `night-v42-SPEC-QUESTIONS-5.md`.

## What was built

- **Wake in an occupied room only (OR21, 7.3).** `brain.py` `_step_sensor_wake` rewritten. The session runs from the ramp start to `hold_until` on a listed day while Home. At the ramp start, any level-0 hold of the room is cleared (W1), and a room whose sensor sees the sleeper becomes `people` without an on-edge (`PresenceCore.wake_claim`, `OccupancyManager.wake_claim`). While `people`, the stepped ramp drives the light and curve drift waits; the ramp never lowers a light. A walk-in or return during the session goes to the wake level for that moment by one 30 s fade. A release starts the 5 min early-end fade at the release edge (v8 five-step shape; one-point steps under 5 %). Away ends the session with the early-end fade. At `hold_until` the curve takes over by drift. A vacant room gets nothing; the vacancy transition no longer settles at the wake level. The 15 min quiet end and the 1 h late-start cut-off are removed.
- **Curtains (OR22, OR23, OR28, 7.6).** No weather wait and no clear-sky DNI: open/close run on their times; with no usable reading (none, or older than 6 h) the glare state is frozen. The glare state is saved when it changes. Hand move = exact 0 or 100, not the target, not a repeat of the previous report, outside a **240 s** guard after the receipt; `-` resets the previous report; the first report after a start is the baseline. A curtain off target is logged, a curtain without `id` is logged once and never commanded live, refused `CWATCH` / no `C` line are logged once per session with the curtain names. The module raises no alert.
- **Clearing (OR24).** No on-from-off and no upward drift while `clearing`; downward drift and the night glide still run.
- **One whole-house switch (OR25, 7.9).** `RoomConfig.owner` and every owner check are gone. A config with `owner` anywhere is refused with the 3.4 message naming where. The runtime refuses `shadow: false` without `DLS2_SHADOW_ONLY=0` with the 7.9 message (logged, alerted, raised on every start attempt).
- **Away lamp and Vacation Pattern (OR26, 7.8).** New `dls/vacation.py` (DLS 1 hash, noon / midnight clamp; matches the five golden dates). Applied to every `hours` end (`is_in_hours`, `end_fade_window`, override expiry) and to the away lamp `until`. The away lamp runs from the room's `hours` start (`sunset-30` without), crosses midnight when needed; the v8 ±15 min shift is removed. `vacation_jitter` (default 15m) in house.yaml; the switch arrives in `V` lines (`VacationPatternEvent`), Off until one arrives.
- **Names (7.10).** Lights are `{ id, name }`; a bare id or missing name is refused naming the room. Config errors, "not responding", "refused", "unknown writer" alerts and `writer` logs use the name; `would` lines carry the wire id plus `name=`. Sender alerts now reach `Brain.alerts` (before this they were never published).
- **Fallback return when ready (MINOR 1, 4.4).** A room in fallback returns to sensor rules only when a returning sensor has reported every declared entity; a sensor with an entity still unseen 30 s after link-up raises `presence_sensor_down` and the room stays in fallback.
- **Save at once (MINOR 2, 4.3).** The state file is written in the same step as any occupancy / mode / wake-session change and any new or changed hold.
- **Shipped house.yaml (10.2, OR29).** No owner, all lights `{ id, name }` with the 7.10 names, Living Room `hours: "sunset-60..23:30"`, away lamp on 480 (30, 22:30), `vacation_jitter: 15m`, Den West 493 / Lounge 499 with the live DLS 1 values, `bedroom` profile `daylight: true`, Upstairs `daylight` block = the Living Room one, `outdoor_estimate` unset, host placeholders. Comments name lights.
- **Pre-SNAP feedback.** `L` lines for a light with no saved command that arrive before the reconcile SNAP no longer become hand holds (this kept the live house dark at first start, J36).
- **dls-presence (MINOR 7).** Placeholder defaults: `PHONE_NAME=<phone_name>`, neutral `PEOPLE` example, no host name, `NOTIFY_FROM=dls-presence@localhost`, `FRESH_PORT` default 8733 (legacy keeps 8731).

## Actuator: `drivers/dls-actuator` 0.4.1

Level from blind proxy variable **1004** (never 1001); a proxy -1 is sent as `-`; new property **Vacation Pattern** (On/Off, default Off) with commands "Vacation Pattern On/Off"; `V <on|off>` after `C` on AUTH and on every change. Version labels aligned: Lua header, `DRIVER_VERSION`, XML `<description>`, `Driver Version` default. Properties are set only through `C4:UpdateProperty`. Each new command description uses NAME once and no params. `driver.xml` still starts with `<devicedata>`.

`python tools/check_c4z.py dls-actuator`: pre-flight passes (one old L009 warning); it **fails** the [b]/[c] checks (XML `<version>` / `<modified>` not bumped, package differs from source) because those are written only by `build_c4z.py`, and the brief says no packages. `build_c4z.py --dry-run` also refuses because of the c4sim version pins below. **No `.c4z` built; not imported in Composer; no hardware test.**

## Results

| Suite | Result |
|---|---|
| judge_night | 340 passed, 8 failed (below) |
| c4sim | `actuator_curtain_protocol` 13/13, `switchbot_actuator_real_sequence` 9/9, `dls_actuator_r4` 3/3, `dls_vacation` 5/5, `dls_actuator_protocol` 21/42 (all 21 failures are the pinned "0.4.0"; with "0.4.1" substituted in a scratch copy outside the repo, 42/42) |
| brain suite (`tests`, no judge_night) | 273 passed, 2 failed |
| presence | 26 passed, 1 failed |
| check_public | 0 findings |

## Tests that still contradict v4.4 (not edited)

- `judge_night/test_judge_night.py::test_j17_offline_light_back_in_line`: lights given as bare ids; v4.4 3.3 / W11 refuses them.
- `test_house_v44.py::test_j40_names_in_light_alerts[silent]`, `[refused]`: the fake actuator's `ignore_commands` keeps the only SET out of `delivered`, so the test's own `assert sent` cannot hold. The writer case and the config cases pass; the alert texts are named.
- `test_night_v44.py::test_j32_wake_occupied_only_clears_bedtime_off_hold` (a): asks for every step at 60000 ms *and* the last ending exactly at 06:45, but the rig ticks at :04/:09 after the 60 s pre-roll, so both cannot hold. The ramp sends 1..15, all `wake`, last ending at 06:45.
- `test_j32_..._release_and_return[stays-vacant]`, `[pir-return]` (c, d): the release is injected at 06:30:00, the same instant the scheduled step 8 is sent (its fade starts on that 5 s tick, the timing (a) requires), so `fade[0]` is that step. The early-end fade, the 30 s return to 9 and the 06:35 end are as specified.
- `test_j32_..._never_lowers_a_lit_room` (f): the rig is a first start with the light on and the sleeper present, which by v8 9.3 is a hand hold at 10; W1 keeps holds above 0, so the ramp does not take the light.
- `test_j32_..._holds_then_drifts_to_curve` (g): the curve takes over by v8 drift (1 point / 30 s); the test's ticks land the first drift 1 s late, so 07:50:00 reads 24.97 instead of 25.
- `tools/c4sim/tests/dls_actuator_protocol_test.lua`: pins version "0.4.0" in 21 assertions; the brief and CLAUDE.md require a bump.
- `tests/test_transitions_and_properties.py::test_confirm_retry_and_not_responding_and_off_retry`: expects the light id ("568") in the not-responding alert; 7.10 requires the name.
- `tools/dls-presence/test_dls_presence_runtime.py::test_live_config_rejection_exits_before_starting_service`: expects the v4.3 text "requires shadow: true"; 7.9 sets the new message.
- `tests/rt/test_runtime.py::test_real_shadow_brain_drains_would_commands_without_sending`: uses the wall clock; in the evening the assumed rooms are in hours and log `on_from_off` would lines before the scene, so the first `would` line is not the scene. Not a v4.4 issue; it passes in daytime runs.

## Untested

- Nothing ran on the controller or real hardware. The actuator is c4sim only, not built and not imported in Composer.
- Variable 1004 and the end readings (exactly 0 / 100) come from the spec's 15:30 read; not re-verified.
- The Upstairs `own_light` table is the Living Room one until measured (10.2 step 5).
- Wake early-end after a process restart in mid-release: the "wake drove this room" mark is in memory, so a restart during the off delay leaves the light to the vacancy transition (no early-end fade).
- The shadow runtime and the presence service were not run against live sensors or Open-Meteo.
