# DLS 2 round 4 - builder brief

Build the brain (and, where named, the actuator) to spec **version 7**
(`docs/dls2-brief.md`, "v7 changes" at the top). The fixes come from the Opus
final review of round 3 (`tools/dls-brain/FINAL-R3-REVIEW.md`). The judge has
written the spec rulings and new independent tests; you make them pass without
touching them.

- Base: the commit that contains this brief (branch `dls2-core`, after
  e6beb1e). Name it in your report.
- Judge tests: `tools/dls-brain/tests/judge/test_judge_r4.py` (map and current
  status: `tests/judge/JUDGE-R4-REPORT.md`), actuator:
  `tools/c4sim/tests/dls_actuator_r4_test.lua`. New interfaces:
  `tests/judge/INTERFACE.md`, section "Round 4".

## Rules

1. Do not edit anything under `tools/dls-brain/tests/judge/` or any file in
   `tools/c4sim/tests/` that exists now (the round-4 ones included). If a
   test looks wrong, say so in `SPEC-QUESTIONS.md` and in your report; do not
   work around it.
2. No git commits, no pushes, no branch changes. The main run commits.
3. Public repo: no LAN IPs, host names of the house network, home-directory
   paths or tokens in code, comments, logs or reports. Run
   `python tools\check_public.py` before you finish.
4. Every spec ruling is in `docs/dls2-brief.md`. If you need to remember
   something that is not in the state table (section 5), stop and ask
   (SPEC-QUESTIONS.md); that is a design change.
5. Report in `tools/dls-brain/ROUND4-REPORT.md`: the base commit, each fix
   below with the files changed and the test that proves it, and the full
   results of the commands under "Done means". State which commit the results
   describe (your uncommitted tree on that base).

## Fix list

| # | Finding | Spec v7 | What to build | Proven by |
|---|---|---|---|---|
| 1 | M1 shadow adopts DLS writes as hands (`dls/feedback.py` ~181, ~203) | 9.5, 13 step 5 | In shadow no report creates a level override or a colour hold. Add `brain.writer_log` (time, light_id, level, src, optional would): `src=dls` for every report outside a scene window in shadow, `src=scene` inside one; outside shadow `dls`/`scene`/`unknown` as 9.5 says. Scene overrides from `S` lines still kept in memory in shadow. | R4_13; R4_14 and R3-01 stay green |
| 2 | M2 shadow sees no scenes | 9.1, 11, 13 step 5 | Actuator: `ApplyScene` already sends `S` while Automation is Off; keep it. Add to the driver's documentation text (driver.xml) that ROOM/SCENE are single tokens and that a scene with no brain connected is dropped. Brain config: a scene group key or scene name with whitespace or a control character is refused alone, with an alert in `config.alerts` naming it; the rest loads. | R4-A1..A3 (c4sim, green now: keep green); R4_17b |
| 3 | M3 PIR agreement is edge-only (`dls/occupancy.py` `update_sensor`, `_entry_ready`) | 8.1 "(v7, M3)" | PIR agrees if it is true at any moment in [radar onset - agree_window, radar onset + agree_window] - including a PIR held high since before the onset. Radar stays onset-only. S1 counts from the later of the radar onset and the moment the PIR condition is met. | R4_05 (A red now; B and C must stay dark) |
| 4 | M4 no link state in the core | 9.1 "Session end", 9.4 | `dls.brain.LinkDownEvent()`: Automation effectively off at once; drop pending confirms, retries, off retries, colour confirms and any pending `A on` walk-in; next SNAP is the reconcile one. Inputs, timers and a running night gate carry on. | R4_09, R4_12 |
| 5 | M5 `OK`/`ERR` ignored | 9.1 "Command answers" | `dls.brain.AckEvent(seq, ok, reason)`. Ignore answers for a seq that is not the light's latest command. `REPLACED`: nothing. `BUSY`: one immediate retry (same lane, fade = time left, >= 1 s); a second `BUSY` = `LIGHT`. `LIGHT`/`RANGE`: last level (or colour) command := ours at the latest reported level (start = target = that level, sent now, no fade; no report: remove it), drop the pending confirm, alert `Light <id> refused <reason>` (clears on the next confirm). `OFF`: as `A off`, plus the same reset, no alert. | R4_10, R4_11 |
| 6 | M6 `A on` walk-in judged on stale reports (`dls/brain.py` ~520) | 9.4 "(v7, M6)" | Keep the pending `A on` walk-in until the reconcile SNAP of that session has been processed; judge it then, once. `A off` and `LinkDown` drop it. | R4_12 (A and B) |
| 7 | Restart during the night gate lights early | 5 (on-evidence row), 8.1 "The gate and restarts" | Inside the sensor night window a room saved `vacant` whose radar is true at the re-read does not become `people` at once; the gate starts at the re-read moment (no PIR needed) and the room becomes `people` after `night_gate` of continuous radar. Outside the night window unchanged. Rooms saved `people`/`clearing`/`uncertain` unchanged. | R4_03; `test_S6_seeded_random_restarts_are_invisible[night_visit-3]` (red now for the same reason) |
| 8 | Gate end lands between ticks | 8.1 "Gate deadline", 13 step 3 | `brain.next_deadline` (attribute or no-arg method): the earliest pending night-gate end (and any other moment the core must act without an event, if you have one). The harness steps the core then. | R4_04 |
| 9 | State save/load can crash; `sleep()` in the core (`dls/state.py` ~409-441) | 5 "When the file cannot be written or read" | Never raise from save; never sleep (remove the retry loop; retry at the next write moment). Alert `state file write failed: <reason>` until the next good write; keep the state dirty. Corrupt/unreadable file at start: alert `state file unreadable: <reason>`, rename to `dls-state.json.bad` (best effort), first-start rules for every room. | R4_15a, R4_15b |
| 10 | Alerts only grow (`dls/sender.py` ~465) | 13 step 3 | `alerts` = conditions active now. `Light <id> not responding` clears when the light next confirms a command. Same for the new alerts above. | R4_16 |
| 11 | `entity` still accepted (`dls/config.py` ~91, ~395) | 10 | Drop the alias: `entity` is an unknown key; the sensor and the rooms that use it are refused (room_errors), others run. | R4_17a |
| 12 | `PACKAGE_NAMES` lacks `dls-actuator` (`tools/build_c4z.py` ~45) | 11 | Add the entry (keep the output name the build gives today). | R4_17c |
| 13 | `restart_at` never clears (`dls/daylight.py`, `dls/brain.py` warm-up) | 4.2 "Restarts" | End the restart warm-up for a room once its buffer holds 3 samples after the restart; a later lux dropout uses the ordinary fallback rule. No judge test (the effect is under the judge's tolerance); add your own unit test in `tests/`. | your test |
| 14 | Runtime items (step-5 build list) | 13 step 3 | Not in this round's core work. If you start the runtime, it must: step on events, 1 s tick and `next_deadline`; map session end to `LinkDown` and answers to `Ack`; save on SIGTERM (not in shadow); catch a step exception, log, alert, continue. | - |

Tests that pass now and must stay green: R4_01, R4_02, R4_06, R4_07, R4_08,
R4_14, R4_18 (the scripted days on the shipped layout; see the judge report
for its status), R4_19 (judge self-test), every earlier suite under
`tools/dls-brain/tests`, and the c4sim suites `dls_actuator_protocol` and
`dls_actuator_r4`.

## Done means

From `tools/dls-brain`:

```
.venv\Scripts\python.exe -m pytest tests -q
```

all green (the full run takes about 13 minutes), with no "judge adapter
fallbacks taken" lines left for the round-4 interfaces. From the repo root:

```
python tools\c4sim\run.py test dls_actuator_protocol
python tools\c4sim\run.py test dls_actuator_r4
python tools\check_public.py
```

The actuator change in this round is documentation text only. Do not change
its version: the existing c4sim tests pin `0.3.0`. Say in the report if you
had to touch `driver.lua`.
