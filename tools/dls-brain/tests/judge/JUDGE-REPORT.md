# DLS 2 round 2: independent judge report

Commit judged: `08d1231` on `dls2-core` (brain code unchanged since stage 1,
`b712431`; `08d1231` only changed the actuator). Spec: `docs/dls2-brief.md`
version 5, section 14. Run on 2026-12-02 with the brain's own venv
(`.venv\Scripts\python.exe -m pytest tests/judge`). Only files in
`tests/judge/` were written; no brain, existing test or driver file changed.

## Result on HEAD 08d1231

Final run of `pytest tests/judge` on HEAD 08d1231: **97 tests, 57 failed,
40 passed** (13 min 16 s).

| Group | Tests | Fail | Pass |
|---|---|---|---|
| Fault reproductions (`test_judge_faults.py`) | 50 | 50 | 0 |
| S1-S4, S7 on the four scripted days | 20 | 1 (`S1-june_saturday`) | 19 |
| S5, two processes | 2 | 0 | 2 |
| S6, six seeded restarts per run | 10 | 5 (December 56; June 41, 22, 63; parents 5) | 5 |
| Property tests, seeded random evenings | 4 | 0 | 4 |
| World self-tests + closed daylight loop | 11 | 1 (closed loop, brain) | 10 |

The existing brain tests (`tests/test_*.py`, 28) still pass: full
`pytest` run with the judge suite in place, 28 of 28 passed.

Every fault reproduction fails for its stated behavioural reason (a wrong,
missing or extra light command, a light left at the wrong level, or a crash
where the fault is the crash). None fails on an import error or a missing
API: where the brain lacks an interface the adapter falls back and the test
fails on behaviour (see "Adapter fallbacks").

## What is in tests/judge

| File | Content |
|---|---|
| `judge_actuator.py` | The imperfect fake actuator: two FIFO lanes (P first), 100 ms gap, SET/CCT replacement with `REPLACED`, 60 s fade ceiling, Lutron one report per change, LIFX target plus ramp reports (or one single report), drop / delay / reorder of reports, lost device commands (`ignore_commands`), `-` for an unreadable light, kelvin ranges and `R` lines, `CCT` outside range refused. `snapshot()` is SNAP of the real light levels, including hand changes made while the brain was down. |
| `judge_harness.py` | `Rig`: fake clock, scripted ground truth (`Truth`: presence intervals, hands, scenes, phones, robot, restarts), ESPHome sensors, sim lux = scripted ambient + the lights' own output (judge's own copy of the own-light lookup; Laundry from the 2026-12-02 measurement). Restarts: save, down for N s, `from_state_file`, SNAP of real levels, ESPHome re-send at +1 s, phones at the next 60 s poll, Roborock bridge at its next 300 s slot. |
| `judge_invariants.py` | S1, S2, S3, S4, S7 judged against the script and the real light levels; S6 comparison of a restart run with the run without restarts. Never reads brain state; transition labels are printed only. |
| `judge_scripts.py` | The four scripted days of spec 14 with ground truth; seeded restart picker. |
| `judge_adapter.py` | The only place the brain API is touched (see `INTERFACE.md`). |
| `test_judge_world.py` | Self-tests of the fake actuator and sim lux (they must pass), plus the closed daylight loop test (brain). |
| `test_judge_invariants.py` | S1-S4, S7 on the four days; S5 in two processes with different hash seeds; S6 with six seeded restarts per run. |
| `test_judge_properties.py` | S1-S4, S7 over four seeded random December evenings (visits, hands, scenes, late reports). |
| `test_judge_faults.py` | One reproduction per brain fault of spec 14 and per review finding. |

## Fault reproductions: map and observed failure on HEAD

Review IDs: `SOLn` is the n-th bullet of REVIEW-sol.md (letters for its
sub-cases); `OPUSn` the n-th numbered finding of REVIEW-opus.md (11a-f are
the six items of its finding 11); `OPUS_HS` its "Hidden state" section,
`OPUS_SGn` its "Silent guesses", `OPUS_SQn` its spec-question notes,
`OPUS_NV` its night-visit observation. `SQn` is SPEC-QUESTIONS.md item n.

| Spec 14 fault | Review IDs | Test | Observed failure on HEAD |
|---|---|---|---|
| 1 daylight source flips | OPUS1 | `test_F01_OPUS1_daylight_source_flips_and_lights_pump` | 331 reverses direction 5 times under steady 8 lux |
| 2 stuck rule on tracked person | OPUS2 | `test_F02_OPUS2_tracked_person_never_trips_stuck_rule` | SET 0 to 331/333/335 at 14:00 under a continuously tracked person |
| 3 relight after uncertain_off | SOL3 | `test_F03_SOL3_after_uncertain_off_the_latched_reading_never_relights` | off 00:00, on_from_off 00:00:30, off again 01:00, hourly loop |
| 4 short motion still ends dark | SOL3b | `test_F04_SOL3b_short_motion_before_uncertain_off_keeps_light` | SET 0 at 00:00 after a 20 s tracked movement at 23:59:30 |
| 5 confirm retry overwrites hand | OPUS3, SOL1 | `test_F05_OPUS3_SOL1_confirm_retry_never_overwrites_a_hand` | retry SET 331=45 at 19:00:06 after the hand set 20 at 19:00:03 |
| 6 hand back to held level | OPUS5 | `test_F06_OPUS5_hand_back_to_held_level_is_a_hand_and_glides` | 331 stays at 60 all night |
| 7 LIFX hand from two different targets | SOL6a | `test_F07_SOL6a_lifx_hand_needs_two_reports_with_the_same_target` | 478 frozen at 50 (no drift to about 40 by 22:40) |
| 8 reconcile no-command override never ends | OPUS6, SOL4d | `test_F08_OPUS6_reconcile_without_saved_command_adopts_at_hours_end` | 478 still at 40 after midnight |
| 8 (off load side) | SOL4c | `test_SOL4c_no_saved_command_light_is_not_switched_on` | walk-in SET 335=45 to a light with no saved command |
| 9 off override in `hand: level` at reconcile | SOL4b, OPUS7 | `test_F09_SOL4b_reconcile_off_in_hand_level_room_derives_re_on` | 568 left at 0 with a person in the laundry |
| 10 on-from-off before re-on | SOL5c, OPUS7 | `test_F10_SOL5c_re_on_comes_before_and_instead_of_on_from_off` | SET 568=1 (on_from_off) then 80 |
| 11 re-on fixed 80 | OPUS7c | `test_F11_OPUS7c_re_on_restores_room_level_not_fixed_80` | re-on 80 where the room level is 20 |
| 12 reconcile fades before re-read | SOL4a | `test_F12_SOL4a_reconcile_waits_for_sensor_reread_before_vacancy_fade` | SET 331=0 at 18:01:00, before the sensors were re-read (a person is there) |
| 13 restart forgets robot | OPUS8, SOL9a | `test_F13_OPUS8_SOL9a_restart_does_not_forget_the_robot` | robot_off at 10:11:31, robot still in the room |
| 14 storm restart dims | OPUS9, SQ6 | `test_F14_OPUS9_SQ6_restart_during_storm_never_dims_under_person` | 331 dimmed after the 15:10 restart |
| 15 arrival swallows walk-in | SOL5a | `test_F15_SOL5a_presence_with_home_edge_is_a_walk_in` | SET 55 at 3 s non-priority (arrival) instead of the 2 s P walk-in |
| 16 priority table unused | OPUS10, SOL5 | `test_F16_OPUS10_priority_table_grace_restore_beats_arrival` | arrival 3 s sent where the grace restore (1 s, P) must win |
| 17 sensor loss | SOL2 | `test_F17_SOL2_sensor_loss_alerts_and_2h_vacancy_fade_is_sent` | no vacancy fade 2 h after loss (the alert check comes after it) |
| 18 all lights disabled crashes | SOL10 | `test_F18_SOL10_room_with_all_lights_disabled_is_valid` | `IndexError` in walk-in |
| 19 lux-only sensor ignored | SOL7 | `test_F19_lux_sensor_not_used_for_occupancy_is_read` | no walk-in in a room that is dark by its lux sensor |
| 20 "unchanged 30 min" rule | SOL7b | `test_F20_lux_unchanged_30_minutes_flips_to_fallback` | lights decrease at 11:20 under constant dark lux |
| 20 (on-change sensor) | SOL7a | `test_SOL7a_F20_unchanged_lux_report_means_unchanged_not_missing` | no walk-in at noon in a 0.5 lux room |
| 21 stepped fade ends early | SOL7b | `test_F21a_SOL7b_stepped_end_fade_ends_on_time_not_early` | 337 at 0 at 22:34:30 (must end 22:35) |
| 21 wake 15 at 06:44 | OPUS11a | `test_F21b_wake_reaches_15_at_0645_not_0644` | 15 at 06:44:30 |
| 22 fade step from report | SOL7c | `test_F22_SOL7c_fade_steps_start_from_last_command_not_report` | 2-point steps (13 to 11) at levels below 14 |
| 23 glide misses curve minimum | SOL7d | `test_F23_SOL7d_night_glide_uses_curve_minimum_while_brain_was_down` | 331 at 73 at 07:30 (expected about 19) |
| 24 same-minute anchors | SOL7e | `test_F24_SOL7e_anchors_pushed_to_same_minute_keep_list_order` | curve 5 at 00:00 (expected the second anchor, 10) |
| 25 colour skips do-not-send-blind | SOL8a | `test_F25a_SOL8a_colour_drift_obeys_do_not_send_blind` | 94 CCT sent to a lamp that stopped reporting |
| 25 dropped CCT never retried | SOL8b | `test_F25b_SOL8b_dropped_cct_is_retried_once` | the same CCT only re-sent 30 s later by drift |
| 25 colour preface untracked | SOL8c | `test_SOL8c_lost_colour_preface_is_retried` | lost 4000 K preface never re-sent |
| 25 scene and wake choose own fade | SOL8f, OPUS11a | `test_F25c_F21b_SOL8f_wake_and_scene_fades_come_from_the_table` | all 15 wake steps end 1 min before their 2-minute mark (scene part passes, see below) |
| 26 hand outside hours loses protection | SOL6b | `test_F26_SOL6b_hand_on_outside_hours_keeps_protection_when_adjusted` | 482 adopted, drift and CCT at 21:00 |
| 27 wake hand stays lit after Away | SOL6c | `test_F27_SOL6c_hand_during_wake_fades_at_hold_until_after_away` | 337 never faded at 07:45 |
| 28 latch survives restart over 04:00 | SOL9b, OPUS_HS | `test_F28_SOL9b_presence_latch_cleared_by_restart_spanning_0400` | lamp 476 lit the next evening with nobody home |
| 29 stuck timer not saved | OPUS_HS | `test_F29a_OPUS_HS_restart_in_uncertain_does_not_change_the_outcome` | dark at 14:00 with the restart, 15:50 without |
| 29 | OPUS_HS | `test_F29b_OPUS_HS_stuck_timer_survives_restart` | dark at 00:00 without, 00:09:01 with a restart |
| 30 DLS-owned room gets scene | SOL9c | `test_F30_SOL9c_dls_owned_room_gets_no_scene_command` | CCT/SET to 478/476 at 18:30 |
| 31 assumed light at 0 gets drift | OPUS11b | `test_F31_OPUS11b_assumed_room_light_at_0_gets_on_from_off` | drift 0 to 1, not one step to min_on 5 |
| 32 hand-off in uncertain ignored | OPUS11c | `test_F32_OPUS11c_hand_off_in_uncertain_hand_level_room_is_turned_back_on` | on_from_off 1, 2, 3 instead of re-on to 20 |
| 33 degraded skips night glide | OPUS11d | `test_F33_OPUS11d_degraded_room_keeps_night_glide` | 331 at 21 at 00:15 (night 5) |
| 34 bad profile rejects all | OPUS11e | `test_F34_OPUS11e_bad_profile_refuses_only_its_rooms` | `ConfigError` for the whole config |

Review findings outside the 34:

| Review IDs | Test | Observed failure on HEAD |
|---|---|---|
| OPUS11f | `test_OPUS11f_save_state_retry_waits_between_attempts` | `save_state` gives up on a 50 ms lock |
| OPUS_SG1 | `test_OPUS_SG1_hand_during_end_fade_is_not_held_all_night` | lamp dimmed during the end fade still on at 01:00 |
| OPUS_SG2 | `test_OPUS_SG2_room_owner_defaults_to_dls` | commands to rooms with no `owner` key |
| OPUS_SG3 | `test_OPUS_SG3_reconcile_counts_robot_as_occupied` | SET 568=0 at reconcile while the robot is in the laundry |
| OPUS_NV (v5 night off delay) | `test_OPUS_NV_night_visit_lights_off_3_minutes_after_leaving` | lights on 20 min; loader refuses `off_delay_night` |
| OPUS_SQ4, SOL6d, SQ4 | `test_OPUS_SQ4_SOL6d_lifx_single_report_hand_adopted_after_2s` | single LIFX report never adopted; lamp on after hours end |
| SOL8d, SOL8e, SQ5 | `test_SOL8d_SQ5_no_colour_command_before_lamp_range_known`, `test_SOL8e_SQ5_colour_clamped_to_reported_range` | 21 CCT with no range known; 1785 CCT below the reported 2700 K |
| spec 9.1 `-` (brain side of actuator fault 2) | `test_IMP_unreadable_light_is_left_alone` | `TypeError` on a `-` level |
| OPUS1, SOL7a, SOL12 (closed loop) | `test_LUX_closed_loop_daytime_settles_at_measured_level` | Living Room never lit at noon with 6 lux ambient |
| OPUS4, SOL11 (tests prove nothing) | the whole suite; on the four days only `S1-june_saturday` fails (walk-in at 09:00 gives no command: daylight fallback) | |

## Faults and findings not reproduced, and why

- **Fault 25, scene part** (SOL8f "scene code chooses 2 s outside the
  sender"): on HEAD the scene commands are 2 s and the colour preface 1 s, as
  the table says. The fault is structural (who chooses the fade), not
  visible. The test reproduces the wake half (wake steps end a minute early).
- **SOL5b** (robot-lit laundry at 35, person walks in, 20 in 1 s): spec v5
  section 7 makes this the intended walk-in ("even when that is lower than
  the robot level"). Not a fault under v5; see ambiguity 2.
- **SOL9, state pruning includes `owner: dls` rooms**: not observable within
  one config load. The command side (no command to a DLS-owned room) is F30.
- **SOL12** minor items: sim lux without own light and the negative ambient
  at 09:35 are judge-sim issues, fixed here (sim adds own light; the closed
  loop test covers it). The dusk rise during a short `clearing` is allowed by
  v5 (S2 forbids decreases only). "Startup commands discarded before logging"
  is a harness issue: the judge logs every command from the first step.
- **SOL13** (wall clock only in logging): no lighting decision depends on it;
  the S5 two-process test passes.
- **OPUS_SQ1** (night window tied to `sensor_night.to` 07:00 instead of
  `wake`): not observable on HEAD, which has no `off_delay_night` at all and
  where a glide baseline after 06:45 gives g = 1 on a rising curve.
- **Opus "what a person would notice"** items other than the night visit:
  under v5 they are intended (Dinner hold until the room empties, Upstairs
  ending at 22:30, lamps ending 23:30-00:00, guests at the night level,
  Away edge before the parents are seen) or are covered above (June daylight:
  F01, F20, SOL7a, closed loop).
- **Opus "arrival trigger makes the house Home for one tick"** and
  **"glide_baseline mutated in night_glide_target"**: no v5 rule gives a
  visible outcome to test on its own; the glide side is exercised by F06 and
  F23.
- **Actuator faults 1-13** of spec 14: Lua driver, out of scope for this
  Python judge (the c4sim suite owns them). The brain side of actuator fault
  2 (`-` levels) is `test_IMP_...`.

### S6 seeded restarts on HEAD

| Seed | First difference | Reading |
|---|---|---|
| December 56 (restart 10:17 in the robot visit) | baseline robot_off at 10:21:30 never sent; the restart run turned 568 off early | genuine: F13 (robot forgotten) |
| June 41 (restart 19:44, dusk) | after the restart the ceilings drift 3, 4, 5 where the baseline sends 1 | genuine: lux buffer lost, daylight factor changes (F14 family) |
| June 22 (restart 20:56) | drift step at 20:56:01, 92 s before the baseline's, then a different path | genuine by the letter of S6 ("at most delayed"); see ambiguity 10 |
| June 63 (restart 22:32), parents 5 (restart 22:57) | an hours-end stepped-fade step sent 2-5 s late with a recomputed fade, same value; its end lands 2-3 s after the baseline's | probably acceptable (spec 5: ramps are functions of the clock); see ambiguity 10 |

S5 and the four property seeds pass on HEAD: four random evenings with late
reports do not hit the faults above (they need the timings the
reproductions script). They stay as guards for the fixed brain.

## Adapter fallbacks taken on HEAD

Printed at the end of every run. On HEAD:

- `dls.brain.SensorLostEvent` missing: sensor loss sent as an all-None
  `SensorEvent` (F17, F33 then fail on behaviour).
- `dls.brain.RangeEvent` missing: `R` lines not delivered (SOL8d, SOL8e).
- The loader refuses the v5 key `off_delay_night`; the judge config runs
  without it (OPUS_NV fails on behaviour).

## Spec ambiguities found while judging

1. **S2 "drift step for the actual gap".** The judge cannot know the gap
   without recomputing `desired()` (curve x daylight). It allows one drift
   step of the real level (15 %, at most 4, at least 1). That is the most a
   drift step can be, so it never blames a correct brain, but it can miss a
   too-large step when the gap is small. A v6 rule could state S2 as a bound
   on the real level only.
2. **Walk-in below the robot level (section 7) against S2.** A person
   entering a robot-lit room gets the people level at once (35 to 20 in 1 s).
   S2 forbids decreases larger than a drift step "except at a human's
   request". Is entering a request? The priority line "S4, then S2, then S1"
   suggests S2 wins. v6 should say which.
3. **Confirm retry timing and the lane.** Spec 7: "sent once more with the
   time remaining". A retried walk-in loses its `P` on HEAD; the spec does not
   say whether a retry keeps the lane. The judge does not check the lane of a
   retry.
4. **Periodic SNAP versus reconcile.** Spec 9.1 has the link send `SNAP`
   every 60 s and on a `<n>` gap; spec 9.3 reconciles "after a restart or
   reconnect". The decision core needs to know which SNAP it is given (a
   periodic SNAP must not create overrides by the reconcile table). Until
   that is defined the judge feeds `SnapEvent` only at start and restart, and
   random report drops are used only where the brain must cope on its own.
5. **Hand during the end fade** (OPUS_SG1). Spec 6 makes it an ordinary hand
   override "that ends at hours end", but the end fade starts at hours end.
   Does the override end at once (and the lamp resume the fade from the hand
   level over the rest of the end fade), or does it last until the end fade
   is over? The test only checks the lamp is off by 01:00.
6. **LIFX third value equal to the brain's target** (F07). 75, 60, then 50
   (the brain's own target) within one second: the test assumes the 50
   report is "ours" and clears the pending hand. Spec 9.2 says a third value
   restarts the wait "with that value"; it does not say that a value equal to
   the last command ends the wait as ours.
7. **Laundry own light.** Spec 4.2 has an own-light table only in the
   `daylight:` block, but the robot's dark judgement reads raw lux. The judge
   uses the 2026-12-02 measurement (0 to 80 gave 1.4 to about 38 lux). The
   robot rule judges darkness once on entry to a vacant room, so own light
   does not matter there today; it would for any lux rule in a lit room.
8. **Hold end in a held sensor room.** The judge's S4 hold end uses
   `off_delay` (or `off_delay_night`) after the room empties, not
   `off_delay_held`. That is lenient (a correct brain is never blamed); a
   brain that fades a held room after 20 instead of 60 minutes is not caught
   by S4 (S2 does not apply once the person has gone).
9. **First start with lights on and no saved command** (SOL4c). The test
   expects no command at all to such a light while the room stays occupied,
   including no walk-in. Spec 9.3 says "until it is adopted the brain sends
   it nothing", which the judge reads as overriding the walk-in at first
   start.

10. **S6 and clock-driven steps.** S6 allows only delays. Spec 5 resets the
    drift tick per light on connect (so the first drift after a restart can
    come earlier than without it), and a stepped fade "continues from the
    clock" (so a step sent late gets a shorter or recomputed fade). The judge
    matches a delayed command with the same value if its fade END is within
    2 s of the baseline's; it does not excuse an earlier drift step. v6
    should say whether an earlier first drift after a restart and a
    recomputed step are allowed, and with what tolerance.

## Input for spec v6 from the live sensor tests of 2026-12-02 (not tested here)

These were observed after v5 was written. No judge test assumes v5 got them
wrong; they are recorded for the next spec version.

- **EPP tracking does not track a cat**, still or playing. Good for v5:
  tracking as night motion evidence cannot be faked by the cats.
- **EPP PIR fires on cats and sees into neighbouring rooms** (kitchen, den).
  By day v5 counts PIR as motion evidence on every sensor, so a cat or a
  person in the kitchen keeps the Living Room's evidence fresh and the stuck
  rule may never trip by day; a PIR from the kitchen also returns an
  `uncertain` room to `people` at once (8.1 "any motion evidence"). v6 may
  want `pir: ignore` (or tracking-only evidence) by day as well on the EPPs.
- **Future sensors are mostly Aqara FP300** (PIR plus mmWave presence, no
  tracking, no zones). With `night_pir: ignore` such a room has no motion
  evidence at night at all: every visit longer than the 10-minute stuck time
  becomes `uncertain`, and a still person goes dark after 70 minutes
  (risk 9 would become the normal case). v6 needs a per-sensor evidence
  policy for sensors without tracking, and the judge's `person()` model
  needs a sensor kind without `track` (the config already allows it: the
  Laundry EP1 has none).

## How to run

```
cd tools/dls-brain
.venv\Scripts\python.exe -m pytest tests/judge -q          # judge only, about 13 minutes
.venv\Scripts\python.exe -m pytest tests/judge -k "F05"    # one fault
```

Most of the run time is the four scripted days (S5 runs two in subprocesses,
S6 reruns each day per seed); the brain writes its state file on every step.
