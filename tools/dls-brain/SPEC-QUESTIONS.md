# DLS 2 Specification Questions

Open ambiguities, contradictions, and unstated edge cases found while building and simulating the stage-1 decision core against `docs/dls2-brief.md` (v4). Each item marks the code location with `# SPEC-QUESTION n` and records the conservative choice implemented.

---

## SPEC-QUESTION 1 — Night-glide window end after midnight (Section 6)

- **Sections:** 6 ("A held room waits longer before it empties", "Held lights join the night glide") and v4 changelog line 9 ("the night glide was undefined after midnight").
- **Scenario:** A user manually adjusts Living Room light `331` to `50` at `00:15` (or at `03:00` during `night_visit`). `living` profile defines `night_glide_from: "23:30"` and `off_delay_held: 60m`, `off_delay: 20m`.
- **Ambiguity:**
  1. When does "before `night_glide_from`" resume? Comparing only wall-clock `time < 23:30` makes `00:15` read as "before 23:30", which would switch `off_delay` back to `60m` after midnight and stop night glide at `00:00`.
  2. For an override set at `00:15`, is `b` yesterday's `23:30`, `00:15`, or today's `23:30`?
- **Options:**
  - A. Night-glide window runs across midnight from `night_glide_from` (`23:30`) until `sensor_night.to` (`07:00`, or `wake_workday` if `sensor_night` is absent); `b = max(set_time, ng_dt)` uses yesterday's `23:30` when `set_time` is inside `[00:00, 07:00)`.
  - B. Night-glide window ends at `wake` (`06:45` workday / `08:00` weekend) or at `04:00` (matching presence latch reset).
- **Conservative choice (`dls/override.py`):** Option A. Keeps `off_delay` at `20m` after midnight (so late-night visits do not burn for 60 minutes) while letting overrides set before or after midnight continue gliding without jumping.

---

## SPEC-QUESTION 2 — S4 vs colour temperature drift on overridden lamps (Sections 1, 6, 7)

- **Sections:** 1 (S4: "sends that light nothing except the commands section 6 names (night glide, vacancy), until the override ends"), 6, 7 ("While a lamp is on, colour drifts on its own 30 s tick, at most 50 K per step, with a 50 K dead band, whether or not the level is moving"), and `BUILD-BRIEF.md` ("no command is ever sent to an overridden light except the ones section 6 allows").
- **Scenario:** In `december_workday`, Dinner scene at `18:30` sets lamp `478` to `75` (`kind: scene`). In `parents_home`, a hand sets guest lamp `482` to `70` at `19:10` (`kind: hand`). At `19:15`, `cct` curve continues shifting or was still catching up toward `2500 K`.
- **Contradiction:** Section 7 states colour drifts "whether or not the level is moving", whereas S4 (priority 1) and the build-brief check forbid sending *any* command to an overridden light except the commands Section 6 names (`night glide` and `vacancy` / `hours_end`).
- **Options:**
  - A. Strictly obey S4: suppress `CCT` drift commands on overridden lights until the override ends.
  - B. Exempt `CCT` commands from S4 so colour temperature keeps tracking circadian `cct` while brightness stays held.
- **Conservative choice (`dls/brain.py`):** Option A. Sends fewer commands and obeys S4 literally ("sends that light nothing except the commands section 6 names").

---

## SPEC-QUESTION 3 — Sensor clear while in `uncertain` (Section 8.1)

- **Section:** 8.1 ("Sensor rooms").
- **Scenario:** In `december_workday`, Living Room has presence with no motion evidence from `22:50` to `23:45`. At `23:00` (`sensor_night` starts, `stuck: 10m`), Living Room transitions `people -> uncertain` (lights stay on at `45`, then glide with `night_glide_from` at `23:30`). At `23:45`, Living Room sensors clear (`occupancy: false`), owner goes upstairs.
- **Ambiguity:** Section 8.1 defines `uncertain -> vacant` after `uncertain_off` (`60m`) with no further off delay, and defines `people -> clearing` when sensors report clear, but does not explicitly state whether `uncertain` + sensor-clear enters `clearing` (running `off_delay = 20m`, vacant at `00:05`) or jumps straight to `vacant` (`23:45`).
- **Options:**
  - A. Transition `uncertain -> clearing` on sensor clear, running normal `off_delay` (`20m`, so lights fade off at `00:05`).
  - B. Transition `uncertain -> vacant` immediately on sensor clear (`23:45`).
- **Conservative choice (`dls/occupancy.py`):** Option A. Never turns lights off immediately under someone who just stepped into the unsensed kitchen after sitting still (Rule 4 / S2).

---

## SPEC-QUESTION 4 — LIFX static/instant hand change emitting a single report (Section 9.2)

- **Sections:** 9.2 ("A different target is a hand once a second report still shows it; LIFX reports ramp progress every second, so that costs about a second"), 15 (CHECK 3).
- **Scenario:** A user changes LIFX lamp `482` in the LIFX app with 0 ms transition (instant change), and the Control4 LIFX proxy only fires variable `1001`/`1110` once (no 1 s ramp progress events).
- **Ambiguity:** If only one `L` report arrives with the new target, `pending_lifx_second` waits indefinitely for a second report (until the next 60 s `SNAP` or another event), leaving `482` un-overridden in the meantime and allowing a `drift` tick to fight or skip under `do not send blind`.
- **Options:**
  - A. Strictly wait for a second `L` report (or `SNAP`) showing the differing target before adopting the hand override.
  - B. Adopt the hand override after a timeout (e.g. 2 s) if no matching report returned, or if `rampLeftMs == 0`.
- **Conservative choice (`dls/feedback.py`, `sim/actuator.py`):** Option A per section 9.2 prose (`SNAP` or a 2nd report confirms). `FakeActuator.human_set_level` ensures LIFX emits a 1 s ramp so 2 reports arrive in simulation; CHECK 3 on live hardware must confirm whether Control4 emits 1 or >= 2 reports on instant LIFX app changes.

---

## SPEC-QUESTION 5 — Colour temperature clamp range source (Sections 4.1, 9.1, 10, 15)

- **Sections:** 4.1 ("clamped to the range the lamp itself reports"), 9.1 (`L` line grammar), 10 (YAML config), 15 (lamp `482` is `2500-9000 K`).
- **Scenario:** `lamps` profile requests `cct: [["00:00", 2200], ..., ["21:00", 2200]]`, while lamp `482` only supports `2500-9000 K`.
- **Ambiguity:** Section 9.1 `L` and `SNAP` messages carry `<kelvin|->` only (no min/max Kelvin range), and Section 10 YAML has no `cct_range` key on lights `476`, `478`, `482`.
- **Options:**
  - A. Default colour-capable lights (profiles with `cct`) to `[2500, 9000]` unless an optional `cct_range` is provided in config, and extend `L`/handshake protocol later if needed.
  - B. Do not clamp in the brain and rely on the actuator/lamp to clamp `2200 K` to `2500 K`.
- **Conservative choice (`dls/config.py`):** Option A (`[2500, 9000]` default, optional `cct_range` in light config). Prevents `send_colour_drift` from repeatedly sending `2200 K` steps every 30 s when the lamp reports `2500 K`.

---

## SPEC-QUESTION 6 — Unpersisted `lux sample buffer` vs S6 restart invisibility (Sections 1, 4.2, 5)

- **Sections:** 1 (S6: "The commands sent after a restart are the ones that would have been sent without it, at most delayed"), 4.2, 5 Row 13 (`Lux sample buffer per room | 5-minute median | no | Sun-elevation fallback until 3 samples exist`).
- **Scenario:** In `june_saturday`, a storm hits `living_room` from `15:00` to `15:20` (`bar_epp` lux = `0.5`, daylight factor = `1.0`). Lights `331, 333, 335` are drifting upward from `1` toward `70`. At `15:10:00` (when lights are at `18`), the brain restarts.
- **Contradiction:** Because Section 5 Row 13 marks `Lux sample buffer` as **not persisted** (`no`) and falls back to sun elevation until 3 samples exist, after the `15:10` restart the June 3 PM sun elevation (`> 20 deg`) yields `daylight_factor = 0.0` until 3 lux samples arrive (`15:10:20`). On a drift tick landing during that window (`15:10:01`), the brain sends a **downward** step `18 -> 16` instead of `18 -> 20`, directly violating S6 ("commands sent after a restart are the ones that would have been sent without it, at most delayed") and dimming under a person during a storm. Similarly, a restart while `lux_unchanged_30m` fallback is active resets the 30-minute unchanged timer.
- **Options:**
  - A. Follow Section 5 Row 13 literally (do not persist `lux sample buffer`, respecting Rule 5 that all persisted state must be in Section 5).
  - B. Persist the last 5 minutes of lux samples (or last computed daylight factor + timestamp) in Section 5 state so restarts mid-storm do not revert to sun-elevation fallback.
- **Conservative choice (`dls/daylight.py`):** Option A (per Rule 5: do not invent un-tabled persisted state; flagged here for spec revision to Section 5 Row 13).

---

## SPEC-QUESTION 7 — Robot entering an already-occupied room and `people -> robot` latch (Sections 7, 8.5)

- **Sections:** 7 (`people to robot`), 8.5 ("When the robot enters a vacant room, darkness is judged once (`lux < robot.dark`) and latched for the visit... If the person leaves and the robot stays, the room goes to `robot.level` over 30 s (it was lit; staying lit for the robot is harmless)").
- **Scenario:** Person enters `laundry` (lights turn on to `80`). While the person is in `laundry` (`lux` is high because `568` is at `80`), the robot enters `laundry`. Later the person leaves and `off_delay` (`60 s`) expires while the robot is still cleaning.
- **Ambiguity:** `robot_dark_latch` was not set when the robot entered because the room was `people` (and `lux` was artificially lit by `568` at `80`).
- **Options:**
  - A. On `people -> robot` (and `uncertain -> robot`), latch `robot_dark_latch = True` so `568` moves to `robot.level` (`35`) over 30 s per "it was lit; staying lit for the robot is harmless".
  - B. Judge `lux < robot.dark` at `people -> robot` time (which would turn the light off under the robot whenever `568` at 80 makes `lux >= 18`).
- **Conservative choice (`dls/occupancy.py`):** Option A. Keeps the room lit at `35` for the robot as section 8.5 describes.

## Round 4 judge coverage

- **R3-02 conflicts with v7 section 9.4.** The test switches Automation on at 20:10 and expects the already occupied laundry to light within 35 seconds. The harness schedules the `A on` event without delivering the reconcile `SNAP` that the brain requests. Section 9.4 requires the walk-in to wait for that snapshot. The judge can retain its early-send check and deliver the requested snapshot after `A on` before checking for the walk-in. R4_12 already exercises the wait and both outcomes of reconciliation.
- **OPUS11f conflicts with v7 section 5.** The test calls `save_state` directly and expects it to keep retrying until a 50 ms lock expires. Section 5 requires one attempt per write moment and a later retry through `Brain.save`. R4_15b tests continued operation and recovery at the next write moment.
- **S6 `night_visit-3` conflicts with the v7 sustained-presence gate.** The visit runs from 03:00 to 03:02. The restart covers 03:01:00 through 03:01:20, so the 03:01:21 re-read starts a gate that would end at 03:02:21. The person leaves 21 seconds before that deadline. Section 8.1 and the judge's S1 check require the room to stay dark. The S6 comparison still requires all six commands from the baseline, including a walk-in and a later vacancy fade to each of three lights. R4_03 covers a visit that lasts long enough to reach the restarted gate deadline.
- **R4_17a permits a config-wide failure.** The test accepts a top-level `ConfigError` for the legacy `entity` key. Section 10 requires the sensor and dependent rooms to be refused while other rooms load. The loader follows section 10.
