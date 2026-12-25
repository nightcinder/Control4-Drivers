# Night judge result (v4.4)

## Round 6b (v4.4, build 5d47638)

The night judge passed all 365 existing cases. The three new J32 cases fail on the expected behavior checks. `tools/check_public.py` found zero issues.

- Path A. At 06:36, the boot `SET 0` went unconfirmed. No retry or not-responding alert followed. The simulated dimmer was at 4% when the room became vacant.
- Path B. Both attempts at the 06:34 `SET 0` went unconfirmed. No retry reached the dimmer after 06:35. The dimmer was at 1% when the room became vacant.
- Mid-fade. The 06:32 positive `SET` returned `ERR BUSY` while clearing. No retry followed, and the brain raised `TV Lights refused LIGHT`.

## Round 6 (v4.4, spec 2b83b79)

The night judge passed all 348 cases before these edits. With the round-6 tests it has **349 passed, 16 failed, 0 errors, 0 skipped**. The 16 failures came from the assertions below.

| Finding | Red cases | Observed behavior |
|---|---:|---|
| Major 1, J32 occupied wake | 2 | The initial 1% SET received BUSY or went unconfirmed. Neither got a retry. |
| Major 1, J32 vacant wake | 1 | A pending 1% SET retried at 5 s after occupancy changed to vacant. The full room replay passes because its vacancy command replaces the pending SET. The sender case scripts vacancy with that SET still pending. |
| Major 1, J32 early-end fade | 4 | The 0% step received BUSY or went unconfirmed in both `people` and `clearing`. None got a retry. |
| Major 2, J41 incomplete sensor reconnect | 3 | The sensor alert appeared at 30 s. Neither one-sensor room entered fallback at the end of the 3 min grace. The two-sensor room kept holding after the healthy peer cleared. |
| Major 3, J37 Vacation end fade | 1 | The lamp stayed at 18% after midnight on the +9 min to +0 min date pair. Its fade was due to finish at 00:09. |
| Major 4, J37 overnight away lamp | 1 | The room's end fade sent 29% at 23:30. The away lamp was due to hold 30% until 00:30. |
| Minor 1, J32 expired saved fade | 1 | Restart left the last physical level at 6%, then sent a drift to 3%. The test requires 0% at boot and checks that an occupancy-only report cannot start a new wake. |
| Minor 2, J37 reconnect without `V` | 1 | The lamp stayed at 30% after the unshifted off time on a new session that omitted `V`. |
| Minor 3, J37 cold Away start | 1 | The first snapshot, taken after Away debounce, read the lamp at 30%. It stayed there past `until`. |
| J39 Upstairs calibration | 1 | Shipped Upstairs `daylight.own_light` still has the Living Room table. The measured table is required by spec 3.3. |

All 348 pre-existing night cases still pass. The old J37 fixture let the 4 s room fade satisfy the away-lamp assertion because `hours` end and `until` shared the same time. J37 now separates those times and uses the shipped 30 min end fade. The old J39 equality assertion accepted the Upstairs copy of the Living Room calibration. The general config checks still pass, and the measured table has its own red case. The strengthened J25 glare hold, J32 presence during Away with the shipped bedroom curve, J36 required exception, and J39 live `SET` and `CUR` cases pass.

Full c4sim under `TZ=EST5EDT` passed **507 tests**, including the `DRIVER_VERSION` comparison with `driver.xml`. Presence passed **27 tests and 6 subtests**. The focused legacy brain suite passed **94 tests** across the runtime, transition, wake, fault and R4 cases. The public scan found zero issues.

## Round 5 (v4.4, spec f207417)

Tests written by Sol (judge6); counts verified by the main run on `f207417` (code still v4.3, b2c4d6e) on 2026-12-05 16:16-16:36.

| Suite | Result on the v4.3 code |
|---|---|
| `tests/judge_night` | 59 failed, 289 passed. Every failure is a new or revised v4.4 case: J25 (guard after receipt, repeated endpoint), J26 restart, J32 `wake_occupied_only`, J33 `curtain_no_weather`, J34 `curtain_no_alerts`, J35 `clearing_no_rise`, J36 `whole_house_switch`, J37 `away_lamp_and_vacation`, J39 `shipped_house_yaml`, J40 `names_in_alerts`, J41 `fallback_return_when_ready`, J42 `save_on_change`, J43 `bedroom_daylight`. No collection or import errors. |
| old brain suite (`tests`, without judge_night) | 18 failed, 257 passed. All failures are in tests moved to v4.4 expectations: `test_judge_v8_wakeoff.py` (wake only in an occupied room, OR21), `test_judge_faults.py::test_OPUS_SG2_live_room_needs_no_owner` (OR25), `test_judge_r4.py::test_R4_16_not_responding_alert_clears_when_light_responds` (names, 7.10), `rt/test_runtime.py` shadow guard and shadow drain (7.9). |
| c4sim | Failing: `actuator_curtain_protocol` (level from 1004, not 1001; -1 as `-`) and `switchbot_actuator_real_sequence` (J38, real SwitchBot driver against the actuator). Green: `dls_vacation` 5/5 (DLS 1 golden offsets), `dls_actuator_protocol` 42/42. |
| presence | 27 passed. |

`tests/legacy_room_gate.py` is a test-only bridge that lets lighting tests of unrelated rules run on the v4.3 room gate. It does nothing once `RoomConfig` has no `owner` field, so it cannot mask the v4.4 build. J36 and J39 do not use it.

Run c4sim with `TZ=EST5EDT` (Windows) or `TZ=America/New_York` (Linux) for the DLS 1 golden dates: `python tools/c4sim/run.py test switchbot_actuator_real_sequence`, `... test actuator_curtain_protocol`, `... test dls_vacation`, `... test all`.

### Round 5 test fixes on the v4.4 build

- The actuator protocol test reads `DRIVER_VERSION` from the Lua source for AUTH, Loki and the version property checks.
- J17 gives both lights names. J40 checks the SET received by the fake actuator before it drops delivery to the light.
- J32 aligns the wake and drift ticks and queues release and PIR return before their scheduled ticks. The 10% case starts dark and reaches 10% from the curve before the ramp sends steps 11 through 15.
- The legacy retry test checks the Laundry name. The shadow drain test uses local noon, outside assumed-room hours. The presence test checks the full 7.9 refusal message.

| Suite | Final count |
|---|---:|
| Night judge | 348 passed |
| c4sim with `TZ=EST5EDT` | 72 passed (42 light protocol, 13 curtain protocol, 9 real SwitchBot sequence, 3 actuator R4, 5 vacation) |
| Changed legacy brain tests | 2 passed |
| Presence | 27 passed, plus 6 subtests |

All requested tests passed. An additional full legacy brain run was stopped after the two requested cases passed in isolation.

# v4.3 night judge result (history)

## Round-4 curtain amendment

On `3458791` (the v4.3 amendment), the complete night judge ran **262 passing cases and 16 failing cases**, with zero errors and skips. All 16 new pytest cases failed on behavior assertions. The prior missing-DNI case moved from J24 to J28. J24's stale-DNI control and J25's short feedback and 10 s echo control pass.

| Target | Scripted result on `3458791` |
|---|---|
| J24 `curtain_dni_stale` | A sample aged six hours and one second gives applied DNI 1000 and the expected glare index. |
| J25 `curtain_hand_hold` (f–i) | The 10 s endpoint echo leaves the curtain free to open. Current code mistakes 60 at a target of 25, the 40 s endpoint echo, the 90 s intermediate level and a report equal to the current pending target for hand moves. The 40 s and 90 s clocks start at the delayed receipt. |
| J26 `curtain_restart` | A manual open creates a saved hold while the prior receipt still records CLOSE. Restart at 18:00 sends CLOSE before weather. The judge expects that equal target once, on the first reading. |
| J28 `curtain_weather_at_start` | The 14:00 cold start sends 25 before low DNI arrives. The outage case sends OPEN at 09:30 instead of waiting until 15:30 for the clear-sky target. The same-process rebuild uses the retained low-DNI sample and sends OPEN. |
| J29 `curtain_gate_and_receipts` | Switch-on reuses the old OPEN, a missing receipt blocks retry, and a late receipt after switch-off records the canceled target. The COFF trace stops at the missing initial `CUR`. The three malformed `CL` inputs yield no invalid-level diagnostic in the curtain stream. |
| J30 `actuator_curtain_protocol` | All seven cases fail on behavior assertions. `AUTH` ends at `A off`, the Composer command is absent, and `CWATCH` and `CUR` receive generic `ERR` replies. The downstream proxy, timing, receipt, snapshot and disconnect assertions await the protocol implementation. |
| J31 `brain_curtain_link` | A capable peer receives AUTH and SNAP without CWATCH. Legacy sessions stay silent on the curtain wire and emit no unwired diagnostic. The capable receipt, feedback and reconnect assertions depend on the missing watch setup. |

Run the Python judge from the checkout root.

```powershell
$env:PYTHONDONTWRITEBYTECODE = '1'
$judgeTemp = Join-Path $env:TEMP ('night-judge-' + [guid]::NewGuid().ToString('N'))
python -m pytest tools/dls-brain/tests/judge_night -q -p no:cacheprovider --basetemp=$judgeTemp
```

Run J30 with the c4sim runner from the checkout root.

```powershell
python tools/c4sim/run.py test actuator_curtain_protocol
```

The existing `dls_actuator_protocol` and `dls_actuator_r4` suites pass all 45 cases. `tools/check_public.py` passes for tracked files and the two added test files. The curtain runs use scripted streams or c4sim. Confirming the installed curtain level variable remains a port task.

## Earlier v4.3 judge

On `36f432e` with the judge changes, **242 cases passed and 21 new cases failed**. Pytest reported zero errors or skips. The December workday scenario also failed its new OR16 assertion after the strict xfail was removed.

| Target | Scripted coverage | Result on `36f432e` |
|---|---|---|
| J21 a–b | Dinner hold at 18:45 with a 19:30 expiry, expired delay, and a fresh visit after expiry | The expired-delay control fades at boot and clears the hold. The active delay fades at 18:45. |
| J21 c–f | Dark SNAP with a prior hand hold, live presence with a prior hold, fallback at the sensor ceiling, and unreadable state | The dark, present and unreadable-file controls pass. Saved fallback starts a new grace period. |
| J21 g | Same-process rebuild and cold boot in a separate process | The cold boot logs a vacancy fade and writes no state. The rebuild also logs a vacancy fade because it loses the held delay. |
| J21 h | Virtual 60%, physical 0%, link drop and reconnect, then a scheduled drift step | The uninterrupted control logs 62%. Reconnect suppresses that drift. |
| J22 | Sunrise and sunset crossings while Home and Away, default Curtain Automation Off, both switch gates | Two cases fail because the loader refuses `curtains`. |
| J23 | High and low DNI, sun behind the window and below 3°, glare hysteresis | The loader refuses `curtains`. |
| J24 | Missing and over-six-hour DNI, with the applied clear-sky index in shadow logs | Two cases fail because the loader refuses `curtains`. |
| J25 | 26% feedback after 25%, hand moves and hold expiry at the schedule boundary, glare suppression, 5-point changes and more than 200 sends | Four cases fail because the loader refuses `curtains`. |
| J26 | Saved equal and different targets, retained and expired holds, cold baseline, shadow logging | Six cases fail because the loader refuses `curtains`. |
| J27 | `OPEN`, `CLOSE`, `SET_POSITION` 25, persistence at send, rejection of `open_level` | The valid config and the config containing `open_level` both fail at the top-level `curtains` key. |
| December workday | Restart at 18:45, 60% on all three Dinner lights until the 19:32 deadline after the scripted 18:32 release | The room starts fading at 18:45:01, when the sensor baseline arrives. The uninterrupted no-return replay holds through 19:31 and starts all three 30 s vacancy fades at 19:32. |

The curtain assertions beyond config loading await a product implementation. The judge's assumed Python boundary is recorded in [INTERFACE.md](INTERFACE.md).

The judge and December case used the requested Python environment. The Windows verification used a unique temporary directory and inherited its access permissions because pytest's default temporary root was inaccessible. `tools/check_public.py` passed for the tracked tree and the two new test modules. `git diff --check` passed.

## v4.2 history

Baseline `ce217d0` on `night-rewrite-spec` ran **235 cases** with **216 failures and 19 passes**.
Pytest reported zero errors and skips. The native core is absent at this revision.
Both labels use the existing DLS 2 baseline when the core is absent. An absent edge, reason or alert is a missing product output.

## Post-Opus additions

On `b9e060d` with the judge changes, all **235 existing cases passed** and all **7 new variants failed** on their behavior assertions. Pytest reported zero errors and skips. The weather cases ran the shadow runtime and real brain with a fake fetch and actuator link.

| Case | Spec | Result on `b9e060d` |
|---|---|---|
| J16 `sensor_connects_after_snap[vacant]` | 4.3 | No vacancy fade follows the late clear baseline. |
| J16 `sensor_connects_after_snap[present]` | 4.3 | Startup publishes `people` before the sensor reports. The light stays on without a command. |
| J16 `restart_during_off_delay_clears_hold_on_vacancy[hand]` | 4.3, v8 vacancy | The held light receives no vacancy fade after restart. |
| J16 `restart_during_off_delay_clears_hold_on_vacancy[scene]` | 4.3, v8 vacancy | The held light receives no vacancy fade after restart. |
| J18 `shadow_fetch_logs_and_gates_estimate[uncalibrated]` | 7.4, 10 | The runtime does not fetch Open-Meteo without thresholds. |
| J18 `shadow_fetch_logs_and_gates_estimate[calibrated]` | 7.4, 10 | The brain uses the estimate for the expected 18% target. The daylight log omits the radiation sample. |
| J21 `fallback_entry_uses_same_step_away` | 4.4, v8 8.2 | At the Away edge, fallback entry sends a SET to 60% using the previous Home state. |

An injected weather sample without thresholds yielded the expected 22% solar target in a separate brain check. J16 still checks that a sensor which never connects enters fallback after 3 min.

S6 excludes `december_workday-29` because Â§4.3 clears scene holds when restart finds a vacant room. All nine remaining S6 restart cases passed.

Run the night judge from the checkout root.

```powershell
$env:PYTHONDONTWRITEBYTECODE = '1'
$judgeTemp = Join-Path $env:TEMP ('night-judge-' + [guid]::NewGuid().ToString('N'))
& '<repo>\.venv\Scripts\python.exe' -m pytest tools/dls-brain/tests/judge_night -q -p no:cacheprovider --basetemp=$judgeTemp
```

## Baseline by case

Items with both labels share the result shown below. The J14 placement matrix follows the main table.

| Case | Target | Spec | Baseline result |
|---|---|---|---|
| J1 `night_pir_on_2s` | core, dls2 | 4.1, 4.6 | Fail. PIR did not start the light within 2 s. |
| J2 `day_pir_on_2s` | core, dls2 | 4.1, 4.6 | Fail. PIR did not start the light within 2 s. |
| J3 `radar_static_never_on` | core, dls2 | 2.4, 4.1, 6.1 | Pass. Dark at each hour without a PIR rise. |
| J3 `replay_first_on_is_2324_pir` | core, dls2 | 2.4, 4.1, 6.1 | Fail. Recorded PIR did not start the light. |
| J3 `replay_latched_night_stays_dark` | core, dls2 | 2.4, 4.1, 6.1 | Pass. A dark room stays dark through the latch. |
| J4 `napper_presence_holds_hours` | core, dls2 | 4.2 | Fail. The room drops the still sitter at the 245 min checkpoint. |
| J5 `bedroom_replay_follows_sensor[2]` | core, dls2 | 4.1â€“4.2, 5 | Fail. The capture gives 38 edges. The baseline publishes none. |
| J5 `bedroom_replay_follows_sensor[3]` | core, dls2 | 4.1â€“4.2, 5 | Fail. The capture gives 11 edges. The baseline publishes none. |
| J6 `release_when_both_false[clear]` | core, dls2 | 4.2, OA3â€“OA4 | Fail. The light fades after the delay but there is no published release edge. |
| J6 `release_when_both_false[one-sample-clear]` | core, dls2 | 4.2, OA3â€“OA4 | Fail. A presence-only rise cancels vacancy after the first clear. |
| J6 `gradual_return[at-target]` | dls2 | 4.2, OA3â€“OA4 | Fail. There is no redundant SET, but no published PIR return edge. |
| J6 `gradual_return[below-target]` | dls2 | 4.2, OA3â€“OA4 | Fail. There is no 30 s SET to the below-target light. |
| J6 `gradual_return[vacancy-fade]` | dls2 | 4.2, OA3â€“OA4 | Fail. Return sends a 1 s priority SET. |
| J6 `gradual_return[100s-after-fade]` | dls2 | 4.2, OA3â€“OA4 | Fail. Return sends a 1 s priority SET. |
| J7 `pir_only_cat_burst` | core, dls2 | 4.1â€“4.2, 6.2 | Fail. The replay gives 14 on/release edges. The baseline publishes none. |
| J7 `scripted_pir_only_bursts` | core, dls2 | 4.1â€“4.2, 6.2 | Fail. PIR did not start the light within 2 s. |
| J8 `ghost_after_real_period_stays_lit` | core, dls2 | 4.2, 6.1 | Fail. A real lit period ended despite asserted presence. |
| J9 `reconnect_latched_ghost_no_on[latched-ghost]` | core, dls2 | 4.1, 4.3, 8.2 | Fail. The latch stays dark. The following real PIR rise does not light the room. |
| J9 `reconnect_latched_ghost_no_on[up-before-inventory]` | core, dls2 | 4.1, 4.3, 8.2 | Fail. First high states on the new connection light the room. |
| J10 `sensor_down_grace_then_fallback[120-link]` | core, dls2 | 3.1, 4.3â€“4.4, 5 | Fail. The light stays on, but no presence reason is published when readings return. |
| J10 `sensor_down_grace_then_fallback[120-unknown]` | core, dls2 | 3.1, 4.3â€“4.4, 5 | Fail. The light stays on, but no presence reason is published when readings return. |
| J10 `sensor_down_grace_then_fallback[600-link]` | core, dls2 | 3.1, 4.3â€“4.4, 5 | Fail. After grace the light stays on outside its fallback hours. |
| J10 `sensor_down_grace_then_fallback[600-unknown]` | core, dls2 | 3.1, 4.3â€“4.4, 5 | Fail. After grace the light stays on outside its fallback hours. |
| J10 `no_hours_leaves_light_alone[0]` | dls2 | 3.1, 4.3â€“4.4, 5 | Fail. The light stays dark and keypad control works. The 3 min fallback edge is absent. |
| J10 `no_hours_leaves_light_alone[60]` | dls2 | 3.1, 4.3â€“4.4, 5 | Fail. The baseline commands a lit room during the long outage. |
| J10 `fused_room_uses_healthy_sensor` | core, dls2 | 3.1, 4.3â€“4.4, 5 | Fail. A healthy peer holds the room, but clearing it publishes no release. |
| J11 `missing_declared_entity_is_down[vacant-xy]` | core, dls2 | 3.2, 4.4, 8.1 | Fail. Missing entity did not mark the sensor down. |
| J11 `missing_declared_entity_is_down[vacant-nopos-nopir]` | core, dls2 | 3.2, 4.4, 8.1 | Fail. Missing entity did not mark the sensor down. |
| J11 `missing_declared_entity_is_down[lit-xy]` | core, dls2 | 3.2, 4.4, 8.1 | Fail. Missing entity did not mark the sensor down. |
| J11 `missing_declared_entity_is_down[lit-nopos-nopir]` | core, dls2 | 3.2, 4.4, 8.1 | Fail. Missing entity did not mark the sensor down. |
| J11 `down_vacant_uses_hours_only_after_grace[clear-on-return]` | dls2 | 3.2, 4.4, 8.1 | Fail. Vacant dropped room did not turn on during fallback hours. |
| J11 `down_vacant_uses_hours_only_after_grace[present-on-return]` | dls2 | 3.2, 4.4, 8.1 | Fail. Vacant dropped room did not turn on during fallback hours. |
| J12 `dst_and_midnight[dst-fold]` | core, dls2 | 4.2, 6.2 | Pass. The lit room holds through the repeated hour without a time edge. |
| J12 `dst_and_midnight[midnight]` | core, dls2 | 4.2, 6.2 | Pass. The lit room holds through midnight without a time edge. |
| J12 `dst_and_midnight[07-boundary]` | core, dls2 | 4.2, 6.2 | Pass. The latent high reading stays dark across the hour boundary. |
| J12 `dst_and_midnight[23-boundary]` | core, dls2 | 4.2, 6.2 | Pass. The latent high reading stays dark across the hour boundary. |
| J13 `nopos_generic[pir]` | core, dls2 | 3.2, 4.1â€“4.2, 5 | Fail. Nopos pir input did not light a dark room on its real rise. |
| J13 `nopos_generic[presence]` | core, dls2 | 3.2, 4.1â€“4.2, 5 | Fail. Nopos presence input did not light a dark room on its real rise. |
| J13 `nopos_generic[unknown]` | core, dls2 | 3.2, 4.1â€“4.2, 5 | Fail. Nopos unknown input did not light a dark room on its real rise. |
| J13 `nopos_without_pir` | core, dls2 | 3.2, 4.1â€“4.2, 5 | Fail. The presence rise did not start the light within 2 s. |
| J14 `removed_context_keys_rejected[daylight.lux]` | dls2 | 3.2â€“3.4, 7.2, 8.2 | Fail. The loader keeps the room active with the removed key. |
| J14 `removed_context_keys_rejected[robot.lux]` | dls2 | 3.2â€“3.4, 7.2, 8.2 | Fail. The loader keeps the room active with the removed key. |
| J14 `removed_context_keys_rejected[light.enabled]` | dls2 | 3.2â€“3.4, 7.2, 8.2 | Fail. The loader keeps the room active with the removed key. |
| J14 `removed_context_keys_rejected[presence]` | dls2 | 3.2â€“3.4, 7.2, 8.2 | Fail. The loader omits the removal diagnostic. |
| J14 `removed_context_keys_rejected[room.presence]` | dls2 | 3.2â€“3.4, 7.2, 8.2 | Fail. The loader omits the removal diagnostic. |
| J14 `removed_context_keys_rejected[profile.presence]` | dls2 | 3.2â€“3.4, 7.2, 8.2 | Fail. The loader omits the removal diagnostic. |
| J14 `bad_container_reports_config_error[sensors]` | dls2 | 3.2â€“3.4, 7.2, 8.2 | Fail. Sensors list caused AttributeError instead of a configuration error. |
| J14 `bad_container_reports_config_error[rooms]` | dls2 | 3.2â€“3.4, 7.2, 8.2 | Fail. Rooms list caused AttributeError instead of a configuration error. |
| J14 `invalid_declaration_refuses_room_only[class]` | dls2 | 3.2â€“3.4, 7.2, 8.2 | Fail. The loader accepts a sensor without a class and runs its room. |
| J14 `invalid_declaration_refuses_room_only[host]` | dls2 | 3.2â€“3.4, 7.2, 8.2 | Fail. The loader accepts both conflicting declarations. |
| J14 `sensor_room_may_omit_hours` | dls2 | 3.2â€“3.4, 7.2, 8.2 | Pass. The v8 schema also permits sensor rooms without hours. |
| J14 `removed_environment_setting_is_logged_and_ignored[DLS2_TRACK_DISTANCE_M]` | dls2 | 3.2â€“3.4, 7.2, 8.2 | Fail. The runtime parses the removed value as a float. |
| J14 `removed_environment_setting_is_logged_and_ignored[DLS2_TRACK_WINDOW_S]` | dls2 | 3.2â€“3.4, 7.2, 8.2 | Fail. The runtime parses the removed value as a float. |
| J14 `removed_environment_setting_is_logged_and_ignored[UNKNOWN_DEGRADED_SEC]` | dls2 | 3.2â€“3.4, 7.2, 8.2 | Fail. Runtime did not log UNKNOWN_DEGRADED_SEC as removed. |
| J14 `removed_environment_setting_is_logged_and_ignored[DEGRADED_VACANT_AFTER]` | dls2 | 3.2â€“3.4, 7.2, 8.2 | Fail. Runtime did not log DEGRADED_VACANT_AFTER as removed. |
| J15 parity | | 9, OA1 | Withdrawn. |
| J16 `startup_reads_real_state[lit-present]` | dls2 | 4.3â€“4.4, OR7, OA7 | Fail. The light stays on, but the brain publishes no startup presence reason. |
| J16 `startup_reads_real_state[lit-vacant]` | dls2 | 4.3â€“4.4, OR7, OA7 | Pass. The baseline sends the vacancy fade. |
| J16 `startup_reads_real_state[dark-present]` | dls2 | 4.3â€“4.4, OR7, OA7 | Fail. The room stays dark at boot, then misses the normal PIR-started on. |
| J16 `restart_uses_snap_over_prior_lit_period` | dls2 | 4.3â€“4.4, OR7, OA7 | Fail. Saved visit overrode a dark physical SNAP. |
| J16 `never_connected_is_down_from_startup` | dls2 | 4.3â€“4.4, OR7, OA7 | Fail. Sensor absent at boot did not start its 3 min grace at boot. |
| J16 `late_start_wake_uses_clock_level[mid-ramp]` | dls2 | 4.3â€“4.4, OR7, OA7 | Fail. Late start at 06:30 did not come up at 8%. |
| J16 `late_start_wake_uses_clock_level[quiet-after-wake]` | dls2 | 4.3â€“4.4, OR7, OA7 | Pass. The room starts at 15% at 06:55 and ends by 07:15. |
| J16 `late_start_wake_uses_clock_level[outside-window]` | dls2 | 4.3â€“4.4, OR7, OA7 | Pass. The room stays dark at 09:00. |
| J17 `offline_light_back_in_line` | dls2 | 7.5, OR11 | Fail. The report at 100% was treated as a hand or failed to converge to the room target immediately. |
| J18 `daylight_chain[room-lux]` | dls2 | 7.4, OA5 | Pass. Room lux yields 30%. The native case also supplies conflicting weather. |
| J18 `daylight_chain[fresh-weather]` | dls2 | 7.4, OA5 | Fail. The baseline yields 22% from the solar curve. The radiation sample calls for 18%. |
| J18 `daylight_chain[missing-weather]` | dls2 | 7.4, OA5 | Pass. The existing solar curve gives the expected level. |
| J18 `daylight_chain[stale-weather]` | dls2 | 7.4, OA5 | Fail. The baseline cannot use the sample before expiry. The native case also checks the sun curve after expiry. |
| J19 `arrival_forces_home_15m` | dls2 | 4.1, 7.3, OR9 | Fail. Phone Away took over after 600s inside forced Home. |
| J20 `wake_quiet_end[quiet-at-wake]` | dls2 | 7.3 | Pass. The existing quiet-end path starts the five-minute fade at 07:00. |
| J20 `wake_quiet_end[quiet-at-07]` | dls2 | 7.3 | Fail. 5 min wake fade did not start at quiet end. |

### J14 removed keys (Â§3.4)

Each cell is one pytest item. **A** means the loader accepts the removed key. **U** means it rejects the key without identifying its removal.

| Key | Root | Sensor | Room | Profile |
|---|---|---|---|---|
| `on_evidence` | Fail A | Fail U | Fail U | Fail U |
| `agree_window` | Fail U | Fail U | Fail U | Fail U |
| `night_gate` | Fail U | Fail U | Fail U | Fail U |
| `sensor_night` | Fail A | Fail U | Fail U | Fail U |
| `stuck` | Fail U | Fail U | Fail U | Fail U |
| `night_pir` | Fail U | Fail A | Fail U | Fail U |
| `evidence` | Fail U | Fail A | Fail U | Fail U |
| `static_trust` | Fail U | Fail A | Fail U | Fail U |
| `track` | Fail U | Fail A | Fail U | Fail U |
| `entry_zones` | Fail U | Fail U | Fail U | Fail U |
| `day_on` | Fail U | Fail U | Fail U | Fail U |
| `probe` | Fail U | Fail U | Fail U | Fail U |
| `unconfirmed_max` | Fail U | Fail U | Fail U | Fail U |
| `still_max` | Fail U | Fail U | Fail U | Fail U |
| `mask_dwell` | Fail U | Fail U | Fail U | Fail U |
| `exit_grace_s` | Fail U | Fail U | Fail U | Fail U |
| `night` | Fail U | Fail U | Fail U | Fail U |
| `frame_ms` | Fail U | Fail U | Fail U | Fail U |
| `jump_max_m` | Fail U | Fail U | Fail U | Fail U |
| `pir_pair_s` | Fail U | Fail U | Fail U | Fail U |
| `confirm_travel_m` | Fail U | Fail U | Fail U | Fail U |
| `reacq_radius_m` | Fail U | Fail U | Fail U | Fail U |
| `handoff_s` | Fail U | Fail U | Fail U | Fail U |
| `moving_min_m` | Fail U | Fail U | Fail U | Fail U |
| `move_window_s` | Fail U | Fail U | Fail U | Fail U |
| `no_evidence_grace_s` | Fail U | Fail U | Fail U | Fail U |
| `position_missing_s` | Fail U | Fail U | Fail U | Fail U |
| `long_hold_alert` | Fail U | Fail U | Fail U | Fail U |
| `static` | Fail U | Fail U | Fail U | Fail U |
| `targets` | Fail U | Fail U | Fail U | Fail U |
| `ghost_masks` | Fail U | Fail U | Fail U | Fail U |
| `uncertain_off` | Fail U | Fail U | Fail U | Fail A |
| `outdoor_lux` | Fail A | Fail U | Fail U | Fail U |

## Spec conflicts and test choices

- The Â§9 introduction says DLS 2 only. The brief requires both `core` and `dls2`, and Â§9.0 names core inputs. Shared sensor cases run on both targets. Lighting, configuration and runtime cases use DLS 2.
- J7 describes the cat capture as PIR-only with presence false. The capture contains occupancy highs during the named bursts. Replay follows the recorded readings under O1 and Â§4.2. A separate script holds presence false and drives PIR at the five listed times.
- OA3 says 120 s of vacancy. Â§4.2 and the v8 transition place the 120 s window after the vacancy fade and also allow returns during the fade. J6 uses that timing.
- J11 applies the no-on rule to the sensor inputs and grace phase. Â§4.4 allows a schedule to light the room after grace and a clear sensor to release the scheduled light upon recovery.
- Â§3.2 permits scoped refusal so other rooms run. J14 checks whether a bad sensor or room is refused and the diagnostic names the cause. Contextual removed keys are checked in their old sections. Sensor-level `presence` remains a valid declared role.
- Living Room's live fallback hours are a port task in Â§3.3. The judge uses fixed hours in fixtures. The Laundry fixtures exercise the generic no-hours rule with robot and keypad inputs.
- For a quiet 06:55 start with no saved wake session, J16 checks 15% and completion by 07:15. The spec leaves unobserved quiet time before boot unspecified. J20 fixes observed vacancy times and checks both exact fade starts.
- J19 injects the public brain event emitted by `/arrival`. An immediate Away transition or normal v8 debounce after expiry satisfies the test. HTTP routing, live input providers and the second-client check belong to cutover in Â§10.1.
- J18 injects raw radiation readings at the fetch boundary. OA5 retains the solar curve as the final source. Provider requests and live measurements are outside this deterministic run.
