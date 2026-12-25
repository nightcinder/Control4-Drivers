# Judge report, round 4 (spec v7)

Base: branch `dls2-core`, HEAD e6beb1e (round-3 brain and actuator 0.3.0, plus
the Opus final review). The tests below were run against that code with the
round-4 judge files in the working tree. Spec: `docs/dls2-brief.md` version 7.

Command, from `tools/dls-brain`:

```
.venv\Scripts\python.exe -m pytest tests -q
```

Result on e6beb1e with the round-4 judge: **15 failed, 144 passed** (13 min
40 s). Before the round-4 judge changes the same tree gave 134 passed. Of the
15 failures, 14 are new R4 tests that are red for the reason given below, and
one is an earlier test that the v7 night-gate rule now catches (last section).

c4sim, from the repo root: `python tools\c4sim\run.py test dls_actuator_r4`
3 passed; `dls_actuator_protocol` 42 passed.

Adapter fallbacks taken on e6beb1e: `brain.next_deadline`,
`dls.brain.LinkDownEvent`, `dls.brain.AckEvent`, `brain.writer_log` (all
missing).

## R4 tests

| Test | Finding | Status on e6beb1e | Why |
|---|---|---|---|
| R4_01 night gate enforced, short pass dark | T1, owner decision 5 | pass | The brain gates correctly without restarts; the test makes the judge enforce it. |
| R4_02 gate restarts when radar drops | T3 (gate restart) | pass | Coverage only. |
| R4_03 restart during the gate wait | v7 8.1 "The gate and restarts" | **fail (expected)** | Restart at 03:00:30, re-read 03:00:33: the brain makes the saved-`vacant` room `people` at the re-read and lights at 03:00:33.000, 60 s before the v7 gate end (03:01:33). |
| R4_04 gate end between ticks | minor (gate deadline), v7 8.1 | **fail (expected)** | Entry 03:00:00.500, gate end 03:01:00.500: first light at 03:01:01.000 (the next 1 s tick), 500 ms late; no `next_deadline`. |
| R4_05 PIR held high, late radar | M3 | **fail (expected)** | Part A: PIR high from 20:00:00, presence at 20:00:08: no light (the brain only counts the PIR rising edge, 8 s old). Parts B and C (must stay dark) pass. |
| R4_06 stuck-static guard (`static_trust`) | T3 | pass | Coverage only. |
| R4_07 PIR evidence at night, no tracking (EP1/FP300 shape) | T3 (evidence policy) | pass | Coverage only. |
| R4_08 outdoor lux station | T3 (`outdoor_lux`) | pass | Coverage only. |
| R4_09 link down | M4 | **fail (expected)** | 12 drift commands emitted while the link was down (first 21:33:01 SET 331=39); no `LinkDownEvent`. |
| R4_10 `ERR OFF` | M5 | **fail (expected)** | The actuator refused a lamp drift at 20:00:00 with `ERR OFF`; the brain sent 12 more commands before `A on` (first 20:00:05, a retry). No `AckEvent`. |
| R4_11 refused fade not a hand | M5 | **fail (expected)** | The vacancy fade of 331 and its retry are refused `BUSY` (22:20:00, 22:20:05); the brain never fades 331 again and it is still 32 at 22:30 in the vacant room (the stale last command made the real level a hand). |
| R4_12 `A on` walk-in waits for SNAP | M6 | **fail (expected)** | Both parts: the walk-in `SET 568=80` leaves at 20:13:00.000 on the `A on` line, before the reconcile SNAP (20:13:00.500). Part A overrides the hand made during the gap; part B lights before the SNAP. |
| R4_13 shadow DLS writes are `src=dls` | M1 | **fail (expected)** | The would-be log for 331 stops after the 20:00 walk-in (the DLS write was adopted as a hand); no `brain.writer_log`. |
| R4_14 shadow scene held in memory | M2 | pass | The core already keeps scene overrides in shadow; regression guard for the M1 fix. |
| R4_15a corrupt state file | minor (state.py load) | **fail (expected)** | `Brain.from_state_file` raises `JSONDecodeError` at the restart (19:10:02). |
| R4_15b unwritable state file | minor (state.py save, sleep) | **fail (expected)** | The write at 20:05 hits `PermissionError`, the retry loop calls `sleep()` in the core (the test's guard raises). Without the guard it would raise after 20 retries. |
| R4_16 alert clears | minor (alerts drained) | **fail (expected)** | `Light 568 not responding` is still listed at 20:08 after 568 confirmed the vacancy command. |
| R4_17a `entity` refused | minor (config) | **fail (expected)** | A sensor written with `entity:` loads, and the laundry runs on it. |
| R4_17b scene key with a space | v7 10 | **fail (expected)** | Scene group `Guest Bedroom` is accepted and no alert names it. |
| R4_17c `PACKAGE_NAMES` | minor (build_c4z) | **fail (expected)** | No `dls-actuator` entry. |
| R4_18 scripted days on the shipped layout (4 cases) | T4 | pass | December workday, June Saturday, parents home and the 03:00 night visit, all on the bar EPP alone, pass S1 (v7), S2, S3 (v7), S4, S7. |
| R4_19 judge self-test | T1, T2 | pass | Shows the v7 checks catch a night light 200 ms after entry and a 45 -> 30 drop 2 s after an entry, and do not flag the walk-in raise. |
| c4sim R4-A1 `S` line while Automation Off | M2 | pass | The actuator already sends it; regression guard. |
| c4sim R4-A2 room key with a space refused | v7 9.1/11 | pass | Unchanged 0.3.0 behaviour, now the ruling. |
| c4sim R4-A3 scene with no brain dropped | v7 11 | pass | Unchanged, now documented in the spec. |

Not tested by the judge: the end of the restart warm-up of the daylight factor
(v7 4.2; its effect is a 20-30 s window, under the judge's tolerance; the
builder adds a unit test), the SIGTERM save and the runtime (step 5 work).

## Judge changes in this round

- `judge_actuator.py`: `OK`/`ERR` answers recorded for every command
  (`acks`), `busy_next()`.
- `judge_harness.py`: `Rig(acks=, periodic_snap_s=)`, `link_down`, `link_up`,
  `actuator_switch`, `dls_write`, stepping at `next_deadline`.
- `judge_adapter.py`: `judge_config_house`, `ack_event`, `link_down_event`,
  `periodic_snap_event`, `next_deadline`, `writer_log`.
- `judge_invariants.py`:
  - T1: `check_s1` enforces the night gate (light before the gate end fails; a
    pass shorter than the gate must stay dark). The gate starts at the entry,
    or at the re-read after a restart at or before the gate end. Grace
    restore (light in the room within 180 s before the entry) keeps the
    round-3 rule.
  - T2: `check_s3` exempts commands near an entry or an allowed walk-in moment
    only if they are raises; hands and scenes keep the 3 s exemption.
- `test_judge_r3.py` R3-01: hand-on-478 check removed (v7 9.5).
- `test_judge_faults.py` F19: test sensor `entity:` changed to `presence:`.

## Earlier test now red under v7

`test_judge_invariants.py::test_S6_seeded_random_restarts_are_invisible[night_visit-3]`:
seed 3 restarts the brain at 03:01:00 for 20 s, exactly when the 03:00 night
visit's gate ends. Under v6 the brain lit at the re-read (03:01:21) and the
judge accepted it. Under v7 the gate starts again at the re-read, so the
earliest light is 03:02:21; the brain's light at 03:01:21 is an S1 failure and
its 0 -> 5 walk-in (no longer near an allowed walk-in moment) shows as S3
lines. It is the same finding as R4_03 and goes green with the same fix. The
S6 comparison itself allows the 81 s delay (limit 120 s).

## Round 4 adjudication (builder commit 97ef8e3)

The builder's tree had 3 failures, 157 passes. I ruled on each failure against
spec v7. All three tests were stale, not brain faults, and I amended them,
keeping their intent:

- **OPUS11f** (`test_judge_faults.py`): stale. It asked `save_state` to retry
  a locked file for 50 ms, and v7 section 5 forbids that loop. Renamed to
  `test_OPUS11f_save_state_lock_retries_at_next_write`. It now calls
  `brain.save()` while `os.replace` is locked and checks that the core
  neither raises nor sleeps and that a state-file alert appears. It then
  frees the lock, calls `save()` again (the next write moment), and checks
  that the file is written and the alert clears.
- **S6 `night_visit-3`** (`test_judge_invariants.py`): stale. The restart at
  03:01:00 lands on the gate end. v7 section 8.1 restarts the gate at the
  re-read (03:01:21 + 60 s, after the visit ends), so the room correctly
  stays dark, which is more than a delay of the baseline. A new
  `judge_invariants.restarts_in_night_gate(rig)` finds such runs. For them
  the command-by-command S6 comparison is excused (the excuse is printed).
  S1-S4 and S7 still run on every restart run.
- **R3-02** (`test_judge_r3.py`, unchanged file): stale harness. Under v7
  section 9.4 the brain requests a SNAP after `A on`
  (`snapshot_requested`), and the walk-in waits for it (M6). The harness
  never answered that request, which the real link does (step-5 build
  list). `Rig._step` now delivers a SNAP 1 s after a request when no SNAP
  is already on its way. R4_12's link SNAP at +0.5 s comes first, so its
  timing is unchanged.

**Brain diff check** (`git diff a463517..97ef8e3 -- tools/dls-brain/dls`): I
found nothing that games the tests. The diff has no references to the
harness, pytest, test names or call stacks. The sleep was removed rather
than renamed. The judge files match the base. Two notes, neither of them a
failure:
- Sensor rooms send no steady-state commands between `A on` and its
  reconcile SNAP (`brain.py`, the `_reconcile_next_snapshot` return). This
  is correct as long as the link always answers `snapshot_requested`. The
  runtime must do so, or those rooms stay frozen.
- The read alert (`state file unreadable`) stays for the whole run, as the
  report says. Spec v7 section 5 leaves its clearing open.

**Results after the amendments.** The 3 amended tests and all of
`test_judge_r4.py` give 28 passed. All of `test_judge_r3.py` and
`test_judge_faults.py` give 59 passed, which also covers the harness SNAP
change. I have not rerun the full 13-minute suite.
