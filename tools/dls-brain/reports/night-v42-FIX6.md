STATUS: judge 365/365, suite 275 passed 0 failed, presence 27 (+6 subtests)

# Fix round 6 (Neon review of round 5)

Base: `f06afed` (night-rewrite-spec). Product code only: `dls/sender.py`, `dls/presence_core.py`, `dls/override.py`, `dls/model.py`, `dls/brain.py`, `dls/feedback.py`. No tests, judge, docs, config or drivers touched. No git writes. `tools/check_public.py`: 0 findings.

Judge before: 350 passed, 15 failed. The J39 Upstairs calibration case was already green on `f06afed` (config commit).

## Findings and fixes

- **MAJOR 1 (OR21), `sender._retry_allowed`.** In a sensor room a `wake` step with target > 0 is retried only while the room is `people`, never in `vacant`. A `wake` step to 0 is retried while the room is `vacant`, or while an early-end fade is running and the room is `people` or `clearing`. Because BUSY is now retried in these cases, there is no false "refused" alert. J32 occupied retry, vacant no-retry and early-end retry are green.
- **MAJOR 2 (OR8, 4.4), `presence_core`.** A connected sensor that still has a declared entity unseen `READY_CEILING_S` (30 s) after link-up is now marked `stale`. A stale sensor counts as **down** until that entity reports or the link changes. The new `_expire_not_ready` (run from `tick`) starts the room's grace at `up_at + 30 s`, so fallback follows 3 min later. It also re-checks release, so a healthy peer can release the room. A room already in fallback stays there until the sensor is ready. This removes the behaviour from SPEC-QUESTIONS-5 item 9 (no grace for an incomplete reconnect). J41 incomplete-reconnect (hours/no-hours) and healthy-peer cases are green.
- **MAJOR 3 (OR26, 7.8), `override.hours_end`.** The Vacation offset now comes from the off time's own day (`offset_minutes(end, ...)`), not from `now`. A fade that runs past midnight keeps the offset of the day it started on. For the same reason, `model.away_lamp_active` takes the offset from the date of its `until` off time. Item 12 stays off (offsets go by the off time's day).
- **MAJOR 4 (7.8), `brain._step_assumed_room`.** While the away lamp is active, the `hours` end fade runs for the room's other lights only. The away lamp keeps its away-lamp level and goes off at `until`.
- **MINOR 1 (4.3, 7.3), `brain._step_sensor_wake`.** If a saved early-end fade has already expired and the sleeper has not returned, the brain sends 0 at once (`wake`, 1 s) to every room light that is still on. It drops the room from `_wake_check_rooms` and `_wake_people`, so an occupancy-only report cannot re-claim the session.
- **MINOR 2 (7.7, 7.8), `brain` on `LinkDownEvent`.** `vacation_pattern` is reset to Off when the link drops. The next session's `V` line sets it again, and a session with no `V` line leaves it Off. The state is not saved, so a fresh process already starts Off. My first attempt put the fix in `dls2rt/link.py`, as an Off event on every session start. That changed the event sequences that `tests/rt/test_link.py` pins, so I reverted it.
- **MINOR 3 (7.8), `feedback.reconcile_light`.** On a first start while Away, an away lamp that is already on during its active window is adopted rather than added to `unadopted_lights`, so it goes off at its `until`.

## Tests that still contradict the spec or a ruling

None found. Every judge, brain-suite and presence test passes.

## Untested

- Simulator and pytest only. No live controller, actuator or sensor contact, and no Composer import. No driver or `.c4z` change was needed.
- c4sim was not rerun: no Lua or driver code changed.
- The legacy brain suite used 21 min for 275 tests. Its first run had 6 `rt/test_link.py` failures, all from the reverted `link.py` change. The rerun after the revert was clean.
