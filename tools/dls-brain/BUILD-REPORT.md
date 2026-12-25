# DLS 2 Decision Core — Stage 1 Build Report

## 1. What was built

Pure-Python stage-1 decision core (Python 3.12-compatible, no wall-clock calls, no sockets, no threads) and deterministic 1-second simulator inside `tools/dls-brain/`:

- **Config & validation (`dls/config.py`, `config/house.yaml`)**: Exact Section 10 house YAML loaded and validated; refuses individual invalid rooms while running remaining rooms; validates unknown keys and 21st-of-every-month workday/weekend curve slides (<= 3 hours).
- **Curves & target model (`dls/curve.py`, `dls/daylight.py`, `dls/model.py`)**: List-order monotonic anchor resolution, `HH:MM`/`sunrise±N`/`sunset±N`/`wake±N` grammar, explicit `00:00` wrap vs hold, linear/step interpolation, mired CCT interpolation and clamping, `own_light` subtraction with 5-minute median, sun-elevation fallback (`< 3` samples or 30 min unchanged), `min_on` floor, 3-minute `on_from_off` hysteresis, repeatable daily `away_lamp` shift, and half-up rounding.
- **Occupancy & overrides (`dls/occupancy.py`, `dls/override.py`)**: Sensor room tracking (`people`, `clearing`, `uncertain`, `robot`, `vacant`), night PIR exclusion (`23:00–07:00`), 10-minute night / 240-minute day stuck rule -> `uncertain` with 60 s sustained-motion restore and 60-minute `uncertain_off`, 180 s degraded / 2 h degraded timeout, assumed room `hours` + `wake` + `presence_latch`, 5-minute Away debounce, dark-after-sunset `arrival`, robot dark latch & 90 s gone delay, `hand: full` vs `hand: level` (`re-on` / clear-ends-visit), `hand_outside_hours`, `off_delay_held`, proportional night glide, and 150 s grace restore snapshot.
- **Sender, feedback & state (`dls/sender.py`, `dls/feedback.py`, `dls/state.py`, `dls/brain.py`)**: Section 7 transition priority table, drift step formula, 60 s split for stepped fades (`hours_start`, `hours_end`, `wake`), dead band, `do not send blind`, 5 s confirm/retry + `not_responding` + 5 min off-retry, colour on-from-0 + 30 s CCT drift, Lutron single-report vs LIFX 2-report hand detection, 5 s scene window, Section 9.3 reconcile, and atomic JSON persistence covering every row of Section 5.
- **Simulator & scenarios (`sim/actuator.py`, `sim/world.py`, `sim/run.py`, `scenarios/*.yaml`)**: Fake Lutron/LIFX actuator (with 60 s fade ceiling and report drop/delay), fake clock with `astral` sun times (configured site location), CSV logger, and the four scripted days.
- **Environment (`requirements.txt`, `.gitignore`, `.venv/`)**: Pinned `astral==3.2`, `pytest==9.2.0`, `PyYAML==6.0.4`, `tzdata==2026.6`.
- **Specification audit (`SPEC-QUESTIONS.md`)**: 7 specification ambiguities/contradictions documented and cross-referenced in code (`# SPEC-QUESTION 1`..`7`).

## 2. Pytest summary

Command run after final edit:

```powershell
$env:PYTHONPATH="tools/dls-brain"; tools/dls-brain/.venv/Scripts/python.exe -m pytest tools/dls-brain/tests -v -p no:cacheprovider
```

Result: **`28 passed in 215.46s (0:03:35)`** (`0` failed, `0` skipped).

Coverage breakdown:
- `tests/test_curves_and_model.py` (13 tests): config loading/refusal, 21st-of-every-month workday/weekend curve validation, June sunset/21:00 ordering, > 3 h slide rejection, `00:00` wrap vs hold, utility step interpolation, mired CCT clamping, daylight `own_light`/fallback/hysteresis, `min_on` floor, drift step 1 to 45, 60 s split.
- `tests/test_state_and_reconcile.py` (6 tests): atomic JSON save/load and unowned-room pruning, every persisted Section 5 row across restart, all Section 9.3 reconcile cells, Lutron 1-report vs LIFX 2-report hand detection, Laundry `hand: level` `re-on` and clear-ends-visit, `hand_outside_hours` persistence across `hours_start`/`hours_end`.
- `tests/test_transitions_and_properties.py` (5 tests): Section 7 transition fades (`walk_in`, `scene`, `vacancy`, `grace_restore`, `robot_on`, `people_to_robot`, `robot_off`), 5 s confirm retry + `not_responding` alert + 5 min off retry via dropped reports, degraded sensor 180 s / 2 h timeout, Automation switch silence, and 3,600-step random event property test verifying S2, S3, S4, S7.
- `tests/test_scenarios.py` (4 tests): all 4 scripted days checked for S1–S7, S5 identical replay, and S6 3-point restart equivalence (mid-ramp, mid-drift, mid-clearing) with state loaded from JSON.

## 3. Scenario notable moments

### `december_workday` (2026-12-02, 331 commands, 1501 minutes)
- **06:15–06:43**: Upstairs `337` wakes in 15 one-point 60 s steps (`1` -> `15`).
- **07:35–07:39**: Phone goes Away (5 min after 07:30 departure); `wake` cuts short with 5 one-minute steps (`12, 9, 6, 3, 0`), reaching `0` by `07:40`.
- **10:00 / 10:21:30**: Robot enters dark Laundry (`568` -> `35` in 2 s); leaves at `10:20`, fades off (`0` over 30 s) at `10:21:30`.
- **16:43:34**: `away_lamp` turns `478` on to `30` (`2745 K`).
- **17:30:00**: Owner arrives Home after sunset; `living_room` (`331, 333, 335`) rises to `57` (`arrival`, 3 s), `downstairs_lamps` (`476, 478`) to `50`, `upstairs` (`337`) to `30`, `guest_bedroom` (`482`) to `40`; `living_room` drifts down to `45` by `17:57:22`.
- **18:30:00**: Dinner scene sets `478` to `75` (2 s), leaves `476` at `50`, and adopts keypad-moved Lutron ceilings `331, 333, 335` at `60` within the 5 s scene window.
- **18:32–19:00**: Living Room sensors clear for 28 minutes (kitchen); `off_delay_held` (`60m`) keeps lights held at `60` (`478=75, 476=50`) until sensors resume at `19:00`.
- **22:50 / 23:00**: Motion stops at `22:50` with presence still True; at `23:00` (`sensor_night` starts, 10 min elapsed) Living Room enters `uncertain` with lights held on at `60`.
- **23:30–23:59**: `downstairs_lamps` hours end and fade `478` (`75->0`) and `476` (`50->0`) over 30 steps to `0` by `00:00`. Living Room enters `night_glide_from` (`23:30`) and glides `331, 333, 335` down from `60` (`50` at `23:36:20`, `37` at `23:45:01`, `15` at `23:59:40`).
- **23:45 / 00:05**: Living Room sensors clear at `23:45`; `off_delay` (`20m`, since past `23:30`) completes at `00:05:00` (`vacancy` 30 s fade to `0`).

### `june_saturday` (2026-06-20, weekend, 1058 commands, 1561 minutes)
- **09:00:00**: Living Room walk-in (`331, 333, 335` -> `56`, 2 s priority), drifting up to `70` by `09:08`.
- **10:00–14:59**: High lux (`~25`) lowers Living Room via drift down to `min_on = 1` (never `0` while occupied); `< 5 min` breaks (`12:00..12:03`, `14:00..14:04`, `17:30..17:33`, `20:30..20:34`) stay in `clearing` and never turn off.
- **15:00–15:20**: Storm drops lux to `0.5`; Living Room climbs smoothly from `1` (`6` at `15:05`, `18` at `15:10`, `50` at `15:15`, `65` at `15:20`), then drifts back down to `1` by `15:40` once bright lux returns.
- **20:00:38**: `sunset-60` starts `hours_start` 10-minute stepped ramps on `downstairs_lamps`, `upstairs`, and `guest_bedroom` (sunset is `~21:00:50` on June 20).
- **21:00–00:00**: Evening lux drop brings Living Room up to `70` by `21:00`, then down along the June-ordered curve (`45` at `22:00`, `29` at `23:00`, `5` at `00:00`).
- **01:00 / 01:20**: Living Room clears at `01:00` and fades off (`0`, 30 s) at `01:20:00`.

### `night_visit` (2026-12-03, 6 commands, 91 minutes)
- **03:00:00**: Living Room mmWave `occupancy` triggers immediate `walk_in` (`331, 333, 335` -> `5`, 2000 ms, `priority=True`) despite night PIR exclusion (`pir` ignored).
- **03:02:00 / 03:22:00**: Sensors clear at `03:02`; after `20m` `off_delay`, all three fade off (`0`, 30000 ms) at `03:22:00`.

### `parents_home` (2026-12-02, 276 commands, 571 minutes)
- **15:58:34–16:05:00**: `sunset-60` ramps `downstairs_lamps`, `upstairs`, `guest_bedroom` up; phone leaves at `16:00`, house goes Away at `16:05:00` fading them off (`60 s`).
- **16:43:34**: `away_lamp` turns `478` on to `30`.
- **17:00:00**: Living Room occupied (`331, 333, 335` -> `69`) while phone is Away -> sets `presence_latch`; `effectively_home` becomes True and brings `downstairs_lamps` (`50`), `upstairs` (`30`), and `guest_bedroom` (`40`) on in 3 s.
- **19:10:00**: Hand sets guest lamp `482` to `70`; brain adopts the hand override and holds `70` (ignoring `482`'s `max: 40` cap).
- **20:00 / 20:20**: Living Room clears and becomes `vacant` (`0`) at `20:20`, while `presence_latch` stays True.
- **22:30 / 23:30**: `upstairs` fades `10 -> 0` over 5 min (`22:30–22:35`); `guest_bedroom` (`482`) expires its override at `22:30` and fades `70 -> 0` over 30 min (`22:30–23:00`); `downstairs_lamps` fades `35 -> 0` over 30 min (`23:30–00:00`).

## 4. Not done / scope limits

- **Stage 1 simulation only**: No network I/O, ESPHome API client, Control4 TCP client/actuator driver, Prometheus/HTTP endpoints, or real hardware tests (all explicitly excluded from Stage 1 by `BUILD-BRIEF.md`).
- **Runtime version**: Tests ran on Python `3.15.1` inside `tools/dls-brain/.venv`; syntax and stdlib/dependencies are restricted to Python `3.12` compatibility, not executed inside a `3.12` container here.
- **Daylight restart edge (SPEC-QUESTION 6)**: Mid-storm restart (`15:10` in `june_saturday`) drops the unpersisted 5-minute lux buffer per Section 5 Row 13 and temporarily falls back to sun elevation (`factor = 0.0`), sending a downward drift step instead of continuing upward; S1–S4 and S7 hold, while exact S6 stream equality across daytime daylight-window restarts requires persisting lux samples or daylight factor in Section 5.
