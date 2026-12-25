# DLS 2 round 3

Implemented spec v6 in the brain and built DLS Actuator 0.3.0. The verification baseline is `51d02b5`.

| Brief item | Change |
|---|---|
| 1. Shadow mode | Watches and computes all enabled rooms regardless of owner. Records would-be commands and keeps their expected levels and manual holds in memory. It returns no lighting commands and never reads or writes the state file. |
| 2. Automation Off | The brain starts Off, clears pending confirmations on Off, and gates all lighting commands at the sender. On requests a fresh snapshot and can light an occupied, unheld room that is still dark. The actuator rejects new and queued SET/CCT with `ERR <seq> OFF`. All driver release labels are 0.3.0. |
| 3. Persistence | The brain checks for a changed snapshot at most once per minute, with an explicit shutdown save. Lux readings update memory without triggering writes. Daylight sampling runs only in the daylight window, with room and outdoor source rules. |
| 4. Restart walk-in | Two available corrected room samples use their median. Fewer than two use the outdoor or sun fallback. Restored samples expire after five minutes. The restart warm-up prevents daylight dimming while the three-sample buffer rebuilds. |
| 5. Hand during end fade | Above the fade line holds indefinitely in bedroom-type rooms, or for the configured duration before a new stepped fade in shared rooms. At or below the line continues toward the original end time. A hand-off stays off until hours start. |
| 6. Remaining v6 behavior | A hand colour change holds that lamp's colour through the next wake while level control continues. Lights-on needs agreed PIR and radar or tracked night evidence, with the night gate, static distrust and per-sensor motion evidence. First-start reconcile adopts lit occupied loads as holds, fades known vacant sensor loads, and allows a normal walk-in from off. Periodic mid-fade snapshots and LIFX feedback preserve the current command when they agree with it. |
| 7. House configuration | Installed the v6 room, sensor, end-fade and evidence settings, including `off_delay_night: 3m` and the placeholder bedroom sensor. Ownership uses the default `dls`. |
| 8. Simulator | Reports the switch state and snapshots after AUTH on initial connect and restart. A scripted re-enable supplies a fresh snapshot. |
| 9. Legacy wake test | Changed the December first wake command assertion from 06:15 to 06:16. |
| 10. Model comment | Clarified when the wake step starts relative to its first planned end mark. |

## Verification

The single full run used the brain venv and collected 134 tests. Pytest finished in **12 minutes 21.54 seconds** and the command took **12 minutes 22.20 seconds** wall time. Its exit status was 1.

| Full run | Passed | Failed |
|---|---:|---:|
| Round 3 judge | 9 | 0 |
| Earlier judge | 91 | 6 |
| Legacy | 23 | 5 |
| Total | **123** | **11** |

The full run exposed two startup regressions, `test_transition_table_rows` and `test_hand_level_laundry_re_on_and_clear_ends_visit`. The first-read protection for an already-lit room was also suppressing a valid walk-in to an all-dark room. The fix applies the takeover protection only when the first snapshot finds a light on. The targeted rerun then passed **20 of 20** in 28.12 seconds, including both regressions, all nine Round 3 tests, and the earlier first-start and re-on checks.

After the fix, the full legacy subset passed **25 of 28** in 34.48 seconds. A targeted rerun reproduced the six earlier judge failures in 36.55 seconds. The nine remaining failures are listed below.

- The nine Round 3 judge tests passed together in 38.17 seconds in the local venv. The earlier fault suite passed 50 of 50 in 4 minutes 21.07 seconds.
- The actuator protocol suite passed 42 of 42. The new Off regressions failed on 0.2.0 and passed on 0.3.0. The build completed its smoke and Composer metadata checks and passed all 480 c4sim tests. The installed XML revision is 3.
- `tools/check_c4z.py dls-actuator` passed with the existing L009 warning for `C4:GetDriverConfigInfo`. The built archive entries match the source. `tools/check_public.py` reported zero findings.
- The judge tree and protected conftest match `51d02b5`. The only legacy test diff is the approved one-line wake adjustment. Git verification used read-only commands.

## Remaining failures

| Tests | Reason |
|---|---|
| Legacy December and June scenarios | The assertions still use a 20-minute living room night vacancy delay. V6 requires three minutes, so the logged vacancies are 23:48 and 01:03. December's approved wake assertion passes at 06:16. |
| Legacy night visit scenario | The scripted tracking EPP reports `track: false` with static presence and PIR at night. Its `night_pir: ignore` policy requires tracking. The assertions expect an immediate 03:00 walk-in and the old 20-minute delay. |
| Judge S3 night visit and all four randomized evening seeds | The S3 helper exempts a walk-in within three seconds of raw entry. It applies the drift-step bound to v6 walk-ins after the 60-second gate, including the specified 5% living room and 20% laundry night targets. |
| Judge S6 night visit, seed 3 | The restart starts exactly at the 03:01 gate deadline and lasts 20 seconds. The re-read takes the v6 restart exception and lights the room at 03:01:21. The comparator allows this delay, but the separate S1 and S3 checks still use the uninterrupted entry deadlines. |

## Interpretation choices

- The actuator rejects queued work on Off, so an earlier command cannot move hardware after a quick re-enable.
- A sensor re-read can adopt an occupied room that is already lit. The takeover keeps its known-off loads dark until an actual trigger, such as vacancy followed by entry, a scene, or a daylight-driven rise from zero. An all-dark room can light at first start through ordinary on-evidence.
- Old sensor configurations may use `entity` as an alias for `presence`. This preserves existing input and the unchanged lux-only judge fixture. The shipped configuration uses `presence` throughout.
- A room can share an own-light calibration between its robot and daylight rules when both use the same sensor. An uncalibrated sensor supplies raw lux only while all enabled lights are confirmed off and idle.

## Untested

- Composer import, the Controller's Lua 5.1 runtime, physical lights and sensors, real link reconnects, and a live shadow-mode day. Verification used the Python simulator and Lua 5.4.5 c4sim.
- Shared memory synchronization was unavailable in this session.
