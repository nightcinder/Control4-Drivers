# Runtime judge report (step 5, phase 1)

Base: branch `dls2-core` at f956a69. Written from `STEP5-PLAN.md`, spec v7
(`docs/dls2-brief.md` 3, 8.1, 9.1-9.5, 13) and `INTERFACE-RT.md`, never from
the builder's code. Run from `tools/dls-brain`:

```
.venv\Scripts\python.exe -m pytest tests/judge_rt
```

The suite always collects (67 tests). Tests import `dls2rt` lazily and fail
with `dls2rt.<module> is not importable` or `... has no <name>` while the
builder's code is missing or differs from `INTERFACE-RT.md`.

## Settled open questions (as the builder settles them; owner may revise)

Q1 hosts from `DLS2_SENSOR_HOSTS`; Q2 lux = the device's single `lx` entity;
Q3 `rooms.json` and the old tracker keep feeding 8730 until cutover; Q5 FP300
is a stub source; Q6 Kuma push plus one Mailrise message per alert change; Q7
the shadow logger may read core internals.

## Files

| File | What |
|---|---|
| `INTERFACE-RT.md` | names and contracts the judge tests against |
| `conftest.py` | paths; overrides `tests/conftest.py`'s autouse "A on after AUTH" fixture so the brain sees only what the wire carries |
| `rt_support.py` | lazy imports, `OffsetClock`, config writer (house.yaml + `owner: brain` or `shadow: true`), `FakeLink`, `script_brain_class` (real `Brain` subclass adding injected faults and call records) |
| `fake_actuator_tcp.py` | asyncio TCP server speaking protocol 1 as 0.3.0 does; lights from `tests/judge/judge_actuator.FakeActuator` (imported read-only); wire log with times; `wire_violations()` |
| `chaos.py` | fault knobs: drop/dup/reorder/delay L, split writes, close mid-SNAP, SNAP delay, no PONG, refuse AUTH, silent, close after N s, WATCH ERR, `<n>` jump, new bootId, ERR BUSY/OFF/LIGHT |
| `fake_esphome.py` | injected `aioesphomeapi`: devices, entities with units, state pushes, missing states, drops, reconnects |
| `runtime_rig.py` | starts a `Runtime` against the fake server (real `ActuatorLink`) or a `FakeLink` |
| `old_feed_script.py`, `record_golden.py`, `golden/v167_feed.json` | RT-12 scripted 24 h sensor day and HTTP probes; golden recorded from 1.6.7 at 7acf086 (5761 lines, 1 notify) |
| `shadow_judge.py` | shadow-week JSONL judge (S7, S3, S2 from raw sensors, writer differences, per-period report) |

## Tests

| Test | Covers |
|---|---|
| RT-01 `test_rt01_auth_a_line_and_watch_chunks_one_at_a_time` | `AUTH <token> 1` first; `A on` delivered; 108 ids split into `WATCH` + `WATCH+` lines of <= 40 ids and <= 200 bytes, comma lists covering exactly the set; each line waits for its answer; SNAP after the last answer |
| RT-01 `test_rt01_small_watch_set_is_one_line` | house set fits one `WATCH` |
| RT-02 `test_rt02_first_snap_of_each_session_is_reconcile` | reconcile=True only for the first SNAP per session; periodic every `snap_s`; R lines as `RangeEvent`; LinkDown before the next session's SNAP |
| RT-02 `test_rt02_n_gap_sends_snap_not_reconcile` | no SNAP without a gap; `<n>` jump sends SNAP at once, delivered reconcile=False |
| RT-02 `test_rt02_new_boot_id_is_not_a_gap` | actuator reboot (new bootId, n restarts) sends no gap SNAP |
| RT-02 `test_rt02_spontaneous_lines_become_events` | `L` (Lutron `-` fields, LIFX target, aware `reported_at`), `S`, `A off`; a lost `A` line caught by `PONG on` |
| RT-02 `test_rt02_one_snap_in_flight` | repeated `request_snap()` never overlaps SNAPs |
| RT-03 `test_rt03_backoff_sequence_and_refused_auth` | backoff 1, 2, 5, 10, 30, 30 (x0.1); one LinkDown per session; alert `actuator refused AUTH` |
| RT-03 `test_rt03_backoff_resets_after_long_session` / `..._grows_after_short_sessions` | reset after `backoff_reset_s`, growth otherwise |
| RT-03 `test_rt03_session_end_gives_one_link_down[*]` | PONG timeout, line over 200 bytes, server close, WATCH ERR, silent server (AUTH timeout), close mid-SNAP (no partial SnapEvent): exactly one LinkDown, then reconnect |
| RT-03 `test_rt03_unreachable_alert_raised_and_cleared` | `DLS2 actuator unreachable` after `unreachable_alert_s`, cleared on the next session |
| RT-04 `test_rt04_answers_become_ack_events` | `OK`/`ERR <seq> BUSY`/`ERR <seq> LIGHT` to `AckEvent`; AUTH/WATCH answers and a bare `ERR` never; wire format `SET 7 568 50 1000`, ` P`, `CCT` |
| RT-04 `test_rt04_commands_dropped_while_link_down_not_queued` | no queue across sessions |
| RT-05 `test_rt05_a_on_mid_session_is_answered_by_snap_then_walk_in` | R4 adjudication end to end: `A on` answered by SNAP within 1 s; Laundry walk-in only after that SNAP's END; nothing sent while off |
| RT-05 `test_rt05_walk_in_after_first_session_a_on` | first-session walk-in after the reconcile SNAP |
| RT-06 `test_rt06_shadow_link_never_writes_set_or_cct` | link refuses SET/CCT in shadow (second safety) |
| RT-06 `test_rt06_shadow_runtime_sends_nothing_and_logs_would` | shadow runtime: zero SET/CCT with Automation on; `would` lines (`job=dls2 mode=shadow`, logfmt keys) and `writer` lines in the sink; logs drained after every step; no save, no state file |
| wiring `test_rt_wiring_ack_and_link_down_reach_the_brain` | brain command reaches the wire; `OK` reaches the brain as AckEvent; one LinkDownEvent per drop; reconcile SNAP after reconnect |
| RT-08 `test_rt08_next_deadline_stepped_within_50ms` | a deadline between ticks stepped <= 50 ms late |
| RT-08 `test_rt08_past_deadline_steps_at_once`, `..._event_wakes_the_loop_at_once`, `..._whole_second_ticks` | past deadline, event wake <= 100 ms, whole-second ticks with aware `now` |
| RT-09 `test_rt09_step_exception_alerts_and_loop_runs_on` | alert `DLS2 step failed: RuntimeError`; later commands sent; no rebuild after 3 |
| RT-09 `test_rt09_ten_failures_rebuild_the_brain` | ten in a row rebuild through `brain_factory` |
| RT-10 `test_rt10_stop_from_another_thread_saves_once_and_exits[live/shadow]` | `request_stop()` from another thread (SIGTERM path): exit <= 5 s, `save()` once live, never in shadow, link stopped |
| RT-11 `test_rt11_kuma_push_unit` | down at once, up at once, repeats every `interval_s`, msg joined by `; ` |
| RT-11 `test_rt11_alert_edges_reach_kuma_and_notify_once` | runtime pushes edges; one notify per appearance and per clearing |
| RT-07 adapter (7 unit tests) | one field per SensorEvent; unknown entities/hosts/placeholders ignored; lux from `lx` with 0.1 threshold; two `lx` entities give none and an alert; missing host alert; one SensorLost per disconnect/missing; full state after reconnect |
| RT-07 `test_rt07_watcher_hook_end_to_end` | `EsphomeWatcher.listeners` + `add_device` with fake aioesphomeapi: old state still updated, raising listener harmless, brain-only sensor reaches the adapter, lost/reconnect, no button or number writes |
| RT-12 `test_rt12_version_is_2_0_0` | VERSION |
| RT-12 `test_rt12_8730_lines_identical_to_v167[unset/0/1]` | 8730 lines and notify subjects identical to the 1.6.7 golden |
| RT-12 `test_rt12_health_metrics_arrival_identical_to_v167[*]` | `/metrics` (version label aside), `/health`, `/arrival` answers identical |
| RT-12 `test_rt12_dls2_disabled_nothing_connects[unset/0]` | `start_dls2()` returns None, no connection, no thread |
| RT-12 `test_rt12_dls2_enabled_connects_and_stops` | positive control; handle stops within 5 s |
| RT-12 `test_rt12_arrival_also_sends_arrival_trigger` | `POST /arrival` submits `ArrivalTriggerEvent` |
| RT-12 `test_rt12_runtime_failure_does_not_stop_the_feed` | brain raising in the runtime thread; 8730 trace unchanged |
| RT-12 `test_rt12_sigterm_handler_is_installed` | `signal.SIGTERM` in dls_presence.py |
| RT-13 `test_rt13_chaos_soak[live/shadow]` | 30 s of scaled (x1/60) chaos: no SET/CCT before a session's reconcile SNAP or while A/PONG said off (150 ms in-flight grace); no step-failed alert or task death; logs drained; shadow: zero SET/CCT |
| RT-14 `shadow_judge` (8 tests) | clean trace passes and lists the writer difference; planted S7, S3, S2 (level 0 and fast drop) caught; S2 from raw sensors, not brain occupancy; CLI writes the report |
| RT-P `test_rt_public_*` | check_public rules over all step-5 files (tracked or not); no non-loopback IPv4 in runtime code; house.yaml hosts are placeholders |

## Self-check of the judge

The fakes and tests were run against a throwaway reference link and runtime
(written in a temp folder, not committed, deleted): link 19/20 and runtime
14/14 passed, soak 2/2; the one link miss was a bug in the reference
(alert cleared at session end instead of start), not in the test.

## Status on the builder's work in progress (not a commit; f956a69 plus untracked `dls2rt/`)

24 pass (RT-14, RT-P, RT-12 trace/HTTP/disabled), 43 red. Causes seen, for
phase-2 adjudication, not judged yet:

- Interface names differ from `INTERFACE-RT.md`: `LinkTimings` uses
  `stable_s`/`unreachable_s` (judge: `backoff_reset_s`/`unreachable_alert_s`);
  `ActuatorLink` takes `watched_light_ids` and `on_alert` (judge: `watch_ids`,
  `alerts`); `Runtime` calls `link_factory(config, submit)` (judge: keywords
  `watch_ids, on_event, shadow`) and has no `request_stop`; `KumaPush` has no
  `interval_s`; `SensorAdapter` has `alert`, no `alerts`/`hosts`;
  `EsphomeWatcher.add_device` needs `key, objects`; no `dls2_submit`.
- Defect: the builder's `watch_lines` joins ids with spaces; spec 9.1 writes
  `WATCH <id,id,...>` (commas), and actuator 0.3.0 (`driver.lua` `watch()`,
  pattern `^%d[%d,]*$`) answers a space list with `ERR`, so every session
  would end at WATCH. The fake answers the same way.

## Adjudication 1 (builder round 3, 03f2568)

Inputs: `STEP5-REVIEW.md`, `STEP5-REPORT.md` "Round 3", the main run's
rulings. Before: 75 passed / 18 failed under the default guard, 86 / 7 with
`DLS2_SHADOW_ONLY=0`.

| Item | Ruling | Judge change |
|---|---|---|
| `DLS2_SHADOW_ONLY` guard (review M1) | Intended (main run). | `conftest.py` sets `DLS2_SHADOW_ONLY=0` for every test. New `test_rt_guard.py`: default and `1` refuse a live config (no handle, no actuator connection, no thread, no state file) while the legacy 8730 trace stays identical to 1.6.7; the default accepts `shadow: true`. |
| Lux threshold 1 lx | Accepted (review minor). | RT-07 test now checks 1 lx. |
| `LinkDownEvent` only for sessions that reached reconcile (4 tests) | **Builder conforms.** M4 exists so that after a session ends the brain treats Automation as off, holds no pending confirms or walk-in, and reconciles the next SNAP. A session that dies before its reconcile SNAP has, in this build, delivered nothing that changes those: the `A` line is published only with the completed reconcile SNAP, and no command can be sent before it (Automation off), so no confirm or Ack can exist. The previous session's LinkDown (or the brain start) already put the brain in the M4 state. Spec 9.1's literal list ("on a refused AUTH") is wider than needed; the owner may reword M4 as "every session that delivered events". | RT-03 backoff and the three pre-reconcile faults (WATCH ERR, silent, close mid-SNAP) now accept zero or one LinkDown but require that such a session delivered no `AutomationEvent`, `SnapEvent` or `AckEvent`. New `test_rt03_brain_never_left_on_across_a_session_end`: replaying the delivered events, the brain's Automation state is off at the moment every new connection opens, across sessions killed mid-SNAP, at WATCH and at AUTH. Sessions that reconciled still need exactly one LinkDown. |
| `ArrivalTriggerEvent` only with a runtime | Accepted. | RT-12 test parametrised: submitted with `_dls2` set (stub with `health()`), not without; the HTTP answer stays 1.6.7's. |
| Mailrise clear subject to the 10-minute cooldown | Accepted. | RT-11 allows 0 or 1 clearing notify, but still requires `Runtime.alerts` to drop the alert at once and Kuma `up` at once. |

No builder bug kept red. `INTERFACE-RT.md` has an "Adjudication 1 changes"
section.

Result after adjudication, from `tools/dls-brain`,
`.venv\Scripts\python.exe -m pytest tests/judge_rt tests/rt -q -p no:cacheprovider`
with no environment set: **98 passed, 0 failed** (72 judge_rt tests plus the new
guard, arrival and session-end tests, and 26 builder tests). `check_public.py`
over `tests/judge_rt`: 0 findings.

## Adjudication 2 (builder round 4, 217e30a)

Inputs: `STEP5-FABLE-REVIEW.md`, `STEP5-REPORT.md` "Round 4", the main run's
rulings (all three behaviour changes intended). Before: 103 passed, 3 failed.

| Item | Ruling | Judge change |
|---|---|---|
| Binary tracking alone is no longer motion (Fable 3) | Intended. | `test_rt07_mapping_one_field_per_event` and `test_rt07_watcher_hook_end_to_end` now require no `track=True` from tracking alone; a still tracked target must give `occupancy=True`. |
| Rebuild after ten failures waits 30 s (Fable 6) | Intended. | `test_rt09_ten_failures_rebuild_the_brain` became `..._after_30s` (no rebuild in the first 3 s, old link closed, rebuild at 28-33 s, real time) plus `test_rt09_stop_interrupts_the_rebuild_wait` (stop returns within 5 s, no rebuild). |

New judge tests (`test_rt_round4.py`, scripted ground truth):

| Test | Covers |
|---|---|
| `test_r4_still_target_is_never_motion` | 3 min of LD2450 positions jittering +-20 mm: never `track=True`; presence still reported |
| `test_r4_moving_target_is_motion_then_lapses` | a 0.4 m move gives motion within 2 s of the move; motion lapses after the window |
| `test_r4_jump_between_slots_is_not_motion` | two still targets in different slots are not displacement |
| `test_r4_still_target_reaches_the_stuck_static_guard` | adapter -> real `Brain` -> judge `FakeActuator`, 22:50 for 3 h: walk-in lights 331; a still target lets the stuck-static guard darken the room; a target moving 0.4 m every 30 s keeps it lit throughout (outcome read from the light model, not brain state) |
| `test_r4_boot_change_waits_for_two_agreeing_snaps` | first start: one SNAP; after a new bootId with stable levels: two SNAPs about 1 s apart, then one reconcile SnapEvent, no alert |
| `test_r4_boot_change_unstable_levels_cap_at_three_with_alert` | levels changed before every SNAP: three SNAPs, exactly one reconcile SnapEvent (the third), alert raised |
| `test_r4_any_start_exception_keeps_the_legacy_feed[*]` | ImportError, missing `dls2rt.runtime`, ValueError, RuntimeError, OSError at DLS 2 start: `start_dls2()` returns None, no actuator connection, 8730 trace identical to 1.6.7 |
| `test_r4_l_lines_per_minute_logged_each_minute` | runtime's own link against the fake actuator (60 s period scaled to 0.5 s by wrapping `asyncio.sleep` for that constant): a record every period, idle periods log 0, the counts sum to the L lines the actuator sent |

Note for the owner: the still-target rule plus `evidence: [track]` means a
night walk-in on the bar EPP now needs a target that moves 0.3 m within 60 s
(in the judge's scenario the walk-in target moves 0.4 m every 10 s). That
matches Fable 3's intent; the shadow week's `ld2450_target` lines should
confirm a real walk-in meets it.

`l_lines_per_minute` is counted only by the runtime's own link; a
`link_factory` injected by tests gets no counter. Not a defect in production.

No builder bug kept red. Result, from `tools/dls-brain`,
`.venv\Scripts\python.exe -m pytest tests/judge_rt tests/rt -q -p no:cacheprovider`:
**119 passed, 0 failed** (3 min 13 s).
