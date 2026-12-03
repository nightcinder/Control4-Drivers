# DLS 2 round 3: judge tests for spec v6

Commit judged: `85715c4` on `dls2-core` (the round-2 brain). Spec:
`docs/dls2-brief.md` version 6. Written and run on 2026-12-03 with the brain's
own venv. Only the spec, files under `tests/judge/`, and the legacy fixture and
reconcile test named below were changed; no brain (`dls/`) or driver file.

## Result on 85715c4

`pytest tests/judge/test_judge_r3.py`: **9 tests, 9 failed** (5 min 53 s;
R3-07 alone is 4 min 39 s because it runs 24 hours). Every failure is a
behavioural one: a wrong, missing or extra command, a light at the wrong
level, or a state-file write. None fails on an import error.

| Item | Test | Spec v6 | Observed failure on 85715c4 |
|---|---|---|---|
| 1 Shadow mode | `test_R3_01_shadow_mode_computes_dls_rooms_sends_nothing_saves_nothing` | 13 step 5, 5, 10 | no would-be walk-in for 331/333/335 at 19:00 (shadow log: 0 entries; `shadow` key refused); state file written before any restart and present after the restart |
| 2 Automation default off | `test_R3_02_automation_defaults_off_until_A_on` | 9.4, 5 | 84 commands before any `A on` line, first 20:00:00 `CCT 478=2500 on_from_off` |
| 3 No SET/CCT while off | `test_R3_03_no_set_or_cct_while_automation_off` | 9.4, 7 | 2 commands while Automation was off: 19:30:05 `SET 568=80 walk_in` and its retry at 19:30:10, from a brain restarted while the switch was off (link back 20 s after the brain). Before the restart the round-2 brain is silent, as required |
| 4 Save rate | `test_R3_04_state_saved_at_most_once_a_minute_with_lux_sampling` | 5 | 720 state-file writes in one hour, 719 gaps under a minute (every lux event and every sample writes) |
| 5 Hand during end fade | `test_R3_05_hand_during_end_fade_per_room_option` | 6, 10 | 337 (bedroom, `stay`) raised to 25 at 22:32: 4 more commands, off by 01:20 (must stay at 25 with no command). 476 (shared, `1h`) raised to 60 at 23:40: 21 commands during the hour, first 23:40:01 `SET 476=58 hours_end`. The below-the-line case (482 lowered to 5) passes |
| 6 Walk-in median after restart | `test_R3_06_walk_in_after_restart_uses_median_lux_not_one_sample` | 4.2 | walk-in `SET 331=70` at 12:05:42 in a 20 lux room, from the single 0.5 lux sample after the restart |
| 7 Colour hold | `test_R3_07_hand_colour_change_holds_colour_until_next_morning` | 6, 9.2, 7 | 30 `CCT` to 478 during the hold, first 18:00:00 `CCT 478=3950 drift` (drifting the hand's 4000 K away). The level part and the next-evening release pass |
| 8 PIR + presence | `test_R3_08_lights_on_needs_pir_and_presence_to_agree` | 8.1, S1 | laundry lit on presence alone: 20:03:00 `SET 568=80 walk_in`. The EPP PIR-alone case and the both-signals timing pass |
| 9 First start | `test_R3_09_first_start_rulings` | 9.3 | A: 331/333/335 stay at 40 to 00:35 (no night glide: lights left unadopted instead of held). B: laundry 568 still at 50 at 23:41:30 in a vacant, re-read room (never faded). C (walk-in after "ours at 0") passes |

Adapter fallbacks printed on 85715c4: `shadow` refused at the root;
`brain.shadow_log` missing; the v6 room key `end_fade_raise` refused (the
room is refused, then scene `Downstairs` names its light 480 and the whole
config fails), so the v5 config ran.

### What each test scripts

- **R3-01**: every room DLS-owned (no `owner` key), `shadow: true`. Person in the living room 19:00-21:40; hand on lamp 478 at 19:10. Checks: nothing emitted; would-be walk-in for all three ceilings within 1 s; no would-be command to 478 after the hand (to 21:30); no state file, also after a restart at 21:31.
- **R3-02**: no `A` line at start (`automation=None`). Person in the laundry from 20:05; `A on` at 20:10. Checks: nothing before 20:10; light within 35 s after it.
- **R3-03**: `A off` at 19:05; walk-in, Dinner scene, hand while off; brain restart at 19:30 with the actuator link back at 19:30:20 (still off); laundry walk-in at 19:30:05. Checks: no command emitted 19:05-19:45.
- **R3-04**: June noon, person present, lux sampled every 10 s and stepping 6/10 lux every 7 minutes. The state file's mtime is polled every second from 12:05 to 13:05. Checks: at most 61 writes, no two under 59 s apart (1 s polling resolution).
- **R3-05**: one evening from 21:40. Hands: 337 to 25 at 22:32 (above the line), 482 to 5 at 22:45 (below the line), 476 to 60 at 23:40 (above the line). Checks: 337 no command and 25 at 01:20; 482 never raised, on at 22:58:30, off at 23:00:01; 476 no command 23:40-00:39:59, a fade step 00:40-00:41:30, off by 01:12.
- **R3-06**: June, 20 lux; restart 12:00 down 330 s (all saved samples expire); 0.5 lux 12:05:35-12:05:50; walk-in 12:05:42. Check: no walk-in above 35 (curve 70).
- **R3-07**: lamp 478 colour set to 4000 K in its app at 18:00. Checks: no `CCT` to 478 until Thursday 06:44; level commands after 21:00; a `CCT` at the next evening's light-up.
- **R3-08**: bar EPP PIR alone 3 s at 19:59; laundry PIR alone 2 s at 20:00; laundry presence alone 20:03-20:05; laundry PIR 20:08:00 then presence 20:08:02. Checks: no light for the single signals; first command between 20:08:02 and 20:08:02.3.
- **R3-09**: first start at 23:40 with 331/333/335 at 40 and the living room occupied (tracked) until 00:40, 568 at 50 in a vacant laundry. Checks: no raise; each ceiling at most 20 by 00:35 (glide from 40 at curve 15 to 5: about 13); off by 00:50; 568 off by 23:41:30. Second rig at 19:00: laundry off, walk-in at 19:05 passes S1.

## Harness additions

See INTERFACE.md, "Round 3". In short: the harness now sends `A on` after
every `AUTH` (first start and restart), which a v6 brain needs and which the
round-2 brain already defaults to; `automation=None/False`, `set_automation`,
an Automation switch on the fake actuator, `restart(link_delay_s=...)`,
`hand_colour`, `judge_config_v6`, `shadow_log`. Round-2 tests re-run after
the change (F12, F13, F14, F28, F29a/b, OPUS_SG1, the world self-tests) give
the same result as before; see "Verification".

## Legacy tests: what changed

1. `tests/conftest.py`, fixture `house_config`: loads `config/house.yaml`
   through `load_config_dict` after `room.setdefault("owner", "brain")` for
   every room (was `load_config(CONFIG_PATH)`, which left every room
   DLS-owned under the v5 default). `house.yaml` itself is unchanged.
2. `tests/test_state_and_reconcile.py::test_reconcile_9_3_all_cells`:
   - sends `AutomationEvent(True)` with the `SNAP` (spec v6 9.4: the brain
     starts off); the import list gains `AutomationEvent`;
   - expectation 1 (cell 4a): was "only 568 gets a vacancy fade at the SNAP".
     Now: nothing at the SNAP; after the laundry sensor is re-read (and the
     living-room sensors, still occupied) at t+1 s, only 568 gets the vacancy
     fade (spec 5, 9.3: no fade before the re-read);
   - expectation 2 (cell 5): was `overrides[337].level == 25`. Now: no
     override for 337 and no command to it (spec 9.3, "no saved command":
     leave it alone, create no override);
   - the 335 override (cell 3) is created at the re-read, not at the SNAP, on
     85715c4; the assertion is unchanged, it now runs after the re-read step.

With the fixture change, `tests/test_state_and_reconcile.py` and
`tests/test_curves_and_model.py` pass on 85715c4 (19 of 19; before: 7 of the
15 legacy failures were in these two files). The `A on` fixture and the
other follow-up items are in the next section; results under "Verification".

## Judge-side items closed before the builder starts (follow-up, same day)

1. **S1 night gate.** `judge_invariants.check_s1`: inside the sensor night
   window (`sensor_night`, 23:00-07:00) an entry passes if the lights come
   either within 300 ms / 1 s of the entry (round-2 timing) or within 300 ms /
   1 s of the end of the gate (`on_evidence.night_gate` if the config has it,
   else 60 s). A night visit that ends before the gate is over needs no light
   (a light at entry must still be complete and on time). Outside the night
   window the check is unchanged. The 03:00 two-minute night visit is longer
   than the gate, so it still needs light (at entry or at 03:01).
2. **`A on` after AUTH for the legacy tests.** `tests/conftest.py` has an
   autouse fixture (`_link_sends_a_on_after_auth`) that puts
   `AutomationEvent(True)` in front of the events of the first `step` of every
   `Brain` instance, as the real link does after AUTH. It covers the tests
   that build `Brain` directly and the simulator runs (`sim/world.py`) they
   drive, first start and restart alike. The judge suite is excluded (its Rig
   sends its own `A` lines). `sim/world.py` itself was **not** edited (it is
   outside `tests/`; an edit there was refused); for a v6 brain it should send
   `AutomationEvent(enabled=<switch state>)` before the `SnapEvent` at start
   (line ~134) and after each restart (line ~159), keeping the switch state
   from scripted `automation` events (line ~215). Until then the fixture's
   limitation: a scenario that scripts `automation: off` and then a restart
   would get `A on` at the restart (no current scenario does).
3. **`tv_epp` in the tests.** Spec v6 removes the TV EPP, but the round-2
   judge scripts, the legacy tests and all four `scenarios/*.yaml` drive the
   living room through `tv_epp`. When `house.yaml` no longer has `tv_epp`,
   both the judge adapter (`ensure_test_sensors`) and the legacy fixture add a
   test copy of `bar_epp` under that name to the living room. With the
   present (v5) `house.yaml` this does nothing.

### What `config/house.yaml` needs for v6 (for the builder)

Together with the loader (`dls/config.py` key sets: root, room, sensor,
robot) accepting the new keys and refusing the removed ones:

- root: `shadow: false` (optional, default false); `on_evidence: { agree_window: 5s, night_gate: 60s }`; optional, commented: `outdoor_lux: { sensor: <station>, dark: <lux>, bright: <lux> }`.
- `profiles.living`: add `off_delay_night: 3m` (the judge adds it today).
- `rooms.living_room.sensors`: `[bar_epp]` (drop `tv_epp`).
- `rooms.downstairs_lamps`: `end_fade_raise: 1h`; `rooms.upstairs` and `rooms.guest_bedroom`: `end_fade_raise: stay`.
- No `owner:` keys (default `dls`; cutover sets `owner: brain` per room).
- `sensors`: remove `tv_epp`; on every sensor rename `entity:` to `presence:` and remove `static_range_m`; on `bar_epp` add `evidence: [track]`; add `bedroom_epp: { host: <bedroom_epp_ip>, presence: occupancy, pir: motion, track: tracking_presence, night_pir: ignore, evidence: [track] }` (placeholder host, no LAN IPs; not used by a room yet); `laundry_ep1: { host: <laundry_ep1_ip>, presence: mmwave, pir: pir }`.
- Keep `sensor_night: { from: "23:00", to: "07:00", stuck: 10m }`.
- Knock-on in tests once `tv_epp` is gone: covered by item 3 above. One more
  edit for the builder: `test_F19` in `test_judge_faults.py` adds a
  `lux_only` sensor with `entity:`; it needs `presence:` once the loader drops
  `entity` (a test-file edit, allowed in the brain round only if the
  coordinator says so).

## Open items for the brain round

- **Not tested here** (spec v6, no round-3 item): stuck-static guard, evidence
  policy per sensor, night gate itself, outdoor lux, own-light per room for
  rooms without a table, periodic SNAP mid-fade, LIFX third value equal to our
  target, retry lane, recomputed steps (partly covered by round 2), walk-in
  below the robot level (no command, drift down).

## Verification

- `pytest tests/judge/test_judge_r3.py` on 85715c4: 9 failed, reasons above.
- Round-2 subset with the new harness (F12, F13, F14, F28, F29a/b, OPUS_SG1
  and the 11 world self-tests): 18 passed on 85715c4, as before the change
  (run together with R3-01, 02, 05, 09, which failed as above; 12 min 23 s
  while the full verification ran in parallel).
- `pytest tests/test_state_and_reconcile.py tests/test_curves_and_model.py`:
  19 passed.
- After the follow-up (night-gate S1, `A on` fixture, `tv_epp` test copy):
  - judge, `-k "R3_ or F12 or F13 or F14 or F28 or F29 or OPUS_SG1 or OPUS_NV
    or F19 or SOL7a or test_judge_world or S1-night_visit or
    S1-december_workday"`: 23 passed (all round-2 tests in the set, including
    S1 on the night visit and the December day with the new `check_s1`), 9
    failed (the nine R3 tests, same reasons as above); 26 min 32 s under load.
  - legacy `test_state_and_reconcile.py`, `test_curves_and_model.py`,
    `test_transitions_and_properties.py`: 24 passed (the four transitions
    failures of round 2 are gone).
  - legacy `test_scenarios.py`: 3 of 4 pass. `test_scenario_december_workday`
    still fails on its own stale expectation: it wants the first wake command
    at 06:15, spec v5/v6 puts the first 60 s step at 06:16 (ending on the
    06:17 mark). That is a test fix for whoever owns the legacy suite (not one
    of the two expectations this round was asked to change).
- `python tools/check_public.py`: 0 findings.

## Verdict on the round-3 brain (d9feecd)

Full suite on `d9feecd` (judge tree and tests as of `51d02b5`), run once from
the main clone: **134 tests, 125 passed, 9 failed** (10 min 30 s). All nine
R3 tests pass. Every failure was adjudicated; none is a brain bug.

| Failing test | Observed on d9feecd | Verdict | Change |
|---|---|---|---|
| judge `test_invariant_on_scripted_day[S3-night_visit]` | walk-in `SET 331/333/335=5` at 03:01:00, 60 s after the 03:00 entry, flagged as an S3 step 0 to 5 | (a) test outdated: v6 8.1 night gate; S3's walk-in exemption only looked 3 s after the raw entry | `check_s3` also exempts commands within 3 s of the v6 walk-in moments (night-gate end; re-read after a restart that covered the entry or the gate end), via new `_entry_anchors` |
| judge `test_S6_seeded_random_restarts_are_invisible[night_visit-3]` | restart 03:01:00 for 20 s, exactly at the gate end; walk-in at 03:01:21 after the re-read; S1 (no light at 03:00 or 03:01) and S3 flagged it | (a) test outdated: S6 allows a delay, and the S1/S3 checks did not shift the walk-in moment past a restart | `check_s1` and `check_s3` add the re-read after a covering restart (`back + 1 s`) as an allowed walk-in moment |
| judge `test_PROP_random_evening_S1_S2_S3_S4_S7[101, 202, 303, 404]` | the only violations are S3 steps on walk-ins after 23:00 (laundry 0 to 20, living 0 to 5), each 60 s after a scripted entry | (a) test outdated: v6 night gate, same S3 fix | none beyond `check_s3` |
| legacy `test_scenario_december_workday` | living room vacant at 23:48, test expected 00:05 | (a) outdated: the sensor clears at 23:45 inside the night window, `off_delay_night` 3 min (v5/v6 section 8.1) | expectation 23:48 |
| legacy `test_scenario_june_saturday` | vacant at 01:03, expected 01:20 | (a) outdated: same night delay | expectation 01:03; the "mid-clearing" restart moved from 01:10 (now after vacancy) to 01:01 |
| legacy `test_scenario_night_visit` | no command at all (expected 6) | (a) outdated: the scenario scripts the visitor on `tv_epp` with `track: false`; at night a `night_pir: ignore` EPP lights only on tracking (v6 8.1), and EPP tracking does see a walking person | the test marks the visitor's `tv_epp` events `track: true` in memory (scenario file unchanged), expects the walk-in at 03:01 (gate) at level 5 and vacancy at 03:05 (night delay); restarts at 03:00:30 (mid-gate), 03:03 (mid-clearing), 03:10 |

Re-run of the nine after the changes (`tests/test_scenarios.py`, the four
property seeds, S1/S3 night visit, S6 night_visit-3): **11 passed, 0 failed**.
The changes only add allowed walk-in moments to S1/S3, so no other judge test
can newly fail.

**No brain bugs found.** Checked: each failing case is the v6 rule working
(night gate 60 s, night off delay 3 min, tracking-only night on-evidence), at
exactly the spec times.

**Test-shaped code check** (`git diff 51d02b5..d9feecd -- tools/dls-brain/dls`,
brief): no light ids, room or sensor names, scenario times, dates, seeds, or
references to tests, judge, harness or pytest in the added brain code.
`sim/world.py` was changed by the builder (sends `A` and a snapshot after AUTH
and restart), as listed for it in this report.

**Spec observation (not a brain bug):** a restart in the middle of the night
gate (by the spec, the re-read after the 03:00:30 restart in the legacy night
visit is not gated) may light the room before the gate ends, earlier than the run without a restart.
Spec 8.1 says the re-read after a restart is not gated, while S6 allows only
delays. The legacy restart check compares command order and values only, so it
passes; the judge S6 seeds do not put a restart inside a gate. Spec v7 should
pick one: keep the gate's start time across a restart (volatile today, section
5), or name this as a second S6 exception.

## How to run

```
cd tools/dls-brain
.venv\Scripts\python.exe -m pytest tests/judge/test_judge_r3.py -q     # about 6 minutes
.venv\Scripts\python.exe -m pytest tests/judge -k R3_05                 # one item
```
