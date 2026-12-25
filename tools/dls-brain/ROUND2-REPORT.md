# DLS brain round 2

## Faults

| ID | Change |
|---|---|
| F01 / OPUS1 | Sample connected lux on a ten-second clock, subtract each sample's expected own light, and use the median once three samples are available. |
| F02 / OPUS2 | Continuous motion or tracking suspends the stuck timer. |
| F03 / SOL3 | The stuck latch keeps the same presence reading from starting a second visit after the uncertain timeout. Clear or fresh motion releases it. |
| F04 / SOL3b | Any permitted motion releases the stuck latch immediately and starts a fresh countdown once motion ends. |
| F05 / OPUS3 / SOL1 | A confirmed hand clears both pending commands. Suspected LIFX hand changes suspend sends while they are resolved. Retry eligibility is checked after inputs and occupancy. |
| OPUS4 / SOL11 | The independent suite checks commands against the scripted world. Its existing assertions provide the acceptance checks for this round. |
| F06 / OPUS5 | Compare the report with the most recent automatic target. A hand back to the earlier held level starts a new glide. |
| F07 / SOL6a | Confirm the same LIFX target twice, or accept it after two seconds without contradiction. A new differing value restarts the timer. |
| F08 / OPUS6 / SOL4d | A lit load with no saved command stays unadopted until its room's vacancy or hours end. Reconcile creates no override for it. |
| SOL4c | Protect off loads in a full-hand sensor room already occupied when the brain takes over. |
| F09 / SOL4b / OPUS7 | An off mismatch in an occupied level-only room schedules the normal re-on. |
| F10 / SOL5c | A pending re-on owns the next light-up and blocks the dusk transition. |
| F11 / OPUS7c | Resolve re-on from the room's saved walk-in level or current curve at send time. |
| F12 / SOL4a | Reconcile sensor loads after occupancy has been re-read. Vacancy fades wait for the result. |
| F13 / OPUS8 / SOL9a | Save robot presence and continue using it until the bridge reports back. |
| F14 / OPUS9 / SQ6 | Persist and expire the five-minute lux history. On restart, suppress daylight-driven decreases while the history is warming up. |
| F15 / SOL5a | Resolve real sensor presence before applying a Home arrival. |
| F16 / OPUS10 | Resolve and send grace restore before arrival and prevent a lower-priority SET from replacing it in the same step. |
| SOL5b | Sections 7 and 8.5 explicitly allow walk-in to a level below the robot's level. The walk-in rule follows that reading. |
| F17 / SOL2 | Handle explicit sensor loss, expose the degraded room alert, and allow the two-hour vacancy fade through the sender. |
| F18 / SOL10 | An empty enabled-load list no longer prevents occupancy or wake evaluation. |
| F19 | Sample lux from the configured lux sensor independently of the occupancy inputs. |
| F20 / SOL7a / SOL7b | Reuse the latest connected sensor value on each sample. A steady value does not expire. |
| F21a / SOL7b | Space sparse fade steps over the available time, with the last step ending at the original deadline. |
| F21b / F25c / SOL8f / OPUS11a | Compute wake fade deadlines from the ramp's clock marks. Scene fades come from the sender table. |
| F22 / SOL7c | Use the prior command target when a report agrees within tolerance. Use the predicted physical level to start a new fade. |
| F23 / SOL7d | Evaluate the held-light curve minimum over the full glide interval, including during downtime. |
| F24 / SOL7e | Evaluate the preceding day's pushed anchors when they extend past midnight. |
| F25a / SOL8a | Check level agreement and pending confirmations before colour drift. |
| F25b / SOL8b / SOL8c | Track colour confirmations independently of SET, including colour prefaces. Retry once with the remaining fade time when still permitted. |
| F26 / SOL6b | Preserve an outside-hours hand-on across later brightness changes. |
| F27 / SOL6c | Use the wake hold deadline even if Away cuts the automatic wake short. Fade the released hand light at that deadline. |
| F28 / SOL9b | Save the presence latch's set time and compare it with the most recent 04:00 after a restart. |
| F29a–b / OPUS_HS | Persist the stuck latch and evidence clock. Restore the in-progress timeout from the saved occupancy. |
| F30 / SOL9c | Apply room ownership to watch, state, feedback, scenes, arrivals and all sends. |
| F31 / OPUS11b | Start an off assumed load at its minimum-on level using the 30-second transition. |
| F32 / OPUS11c | Re-on also applies while occupancy is uncertain. |
| F33 / OPUS11d | Degraded rooms can still drift or glide loads that are on. |
| F34 / OPUS11e | Refuse rooms whose profile fails to load and continue loading the other rooms. |
| OPUS11f | Wait between atomic replacement retries when the file is locked. |
| OPUS_SG1 | A change to an automatic load during its hours-end fade resumes that fade from the hand level. |
| OPUS_SG2 | Default omitted ownership to DLS. |
| OPUS_SG3 | Reconcile treats robot occupancy as occupied. |
| OPUS_NV / SQ1 | Read `off_delay_night`. Use the profile's glide-to-wake window and save the selected delay when clearing begins. |
| OPUS_SQ4 / SOL6d / SQ4 | Adopt an uncontradicted single LIFX target after two seconds. |
| SOL8d–e / SQ5 | Accept lamp range events. Require a reported range before sending any colour command and clamp to that range. |
| IMP | Cache unreadable reports as unknown and defer reconcile until a real level arrives. Other loads proceed. |
| LUX | Use the expected fade position for own-light subtraction, and sample even when no new lux report arrives. |
| SOL12 / SOL13 | The judge already supplies own light and captures startup commands. Lighting decisions continue to use the supplied clock. |

## Judge ambiguities

1. Use the actual target gap and previous target for drift calculations. The judge's maximum-step check is a ceiling on the stricter sender rule.
2. Follow sections 7 and 8.5 for a person entering a robot-lit room. Use the people level even if it is lower than the robot level.
3. A confirm retry keeps the command's lane and the remaining fade, subject to the one-second minimum.
4. `SnapEvent` defaults to reconnect reconcile. The event also accepts `reconcile=False` for routine feedback, such as periodic polling.
5. A hand on an automatic load during hours end resumes the fade immediately from the reported level and keeps the original end deadline.
6. A third report agreeing with our latest target is ours and clears the pending LIFX hand. A third differing target starts its own wait.
7. Judge robot darkness from raw lux at entry to a vacant room. A robot entering an occupied room gets the dark latch without a lux check.
8. Select the held delay when the room enters clearing. Use the configured night delay in the night window, independent of the hold.
9. An occupied full-hand sensor room at first takeover may contain intentionally off lights. Protect those as well as lit loads without a saved command. An off load found in a vacant room is already at its adoption boundary. A known-off assumed load can enter its next automatic window.
10. Recover drift cadence from saved command times. Clock-driven steps shorten their fades when sent late so the end stays on its scheduled mark.

A walk-in can use a current corrected lux sample while the median warms up. This gives S1 immediate light in a measured dark room. Routine daylight uses the normal fallback until the third sample.

## Verification

The full pytest run collected 125 tests and finished in 1 hour, 51 minutes, 50 seconds.

| Suite | Passed | Failed |
|---|---:|---:|
| Judge fault reproductions | 50 | 0 |
| Judge scripted-day invariants | 20 | 0 |
| Judge two-process determinism | 2 | 0 |
| Judge seeded restarts | 10 | 0 |
| Judge randomized event properties | 4 | 0 |
| Judge simulated-world and closed-loop daylight tests | 11 | 0 |
| Original brain suite | 13 | 15 |
| **Total** | **110** | **15** |

The venv ran the complete suite from `tools/dls-brain` with `python.exe -m pytest -q --tb=short -p no:cacheprovider --basetemp <unique writable temp directory>`. Pytest exited with status 1. The judge tree matched `939f2bb`, and the original tests and drivers had no diff.

The focused v5 replay passed the June seeds 41, 22, and 63 and the parents seed 5. The focused retry and transition run passed 11 tests, the colour and wake run passed 12, and the degraded-room and overnight glide run passed three.

The separate run of the 28 original tests had 13 passes and 15 failures. The original fixture loads `config/house.yaml` without opting rooms in to brain ownership. It relies on the old implicit owner. The v5 default is DLS, so the brain watches and commands none of those rooms and prunes their saved state. The unchanged judge opts in where it needs an active brain and tests the default separately.

| Legacy test file | Failing tests | Reason |
|---|---|---|
| `test_curves_and_model.py` | `test_house_config_loads_cleanly` | The fixture expects the brain to watch every enabled load without opt-in. |
| `test_scenarios.py` | `test_scenario_december_workday`, `test_scenario_june_saturday`, `test_scenario_night_visit`, `test_scenario_parents_home` | The fixture starts with no brain-owned rooms. The tests expect automatic commands or a presence latch from those rooms. The December test also expects the first wake command at 06:15. V5 places its 60-second fade from 06:16 to 06:17. |
| `test_state_and_reconcile.py` | `test_atomic_state_save_load_and_prune`, `test_state_rows_across_restart`, `test_reconcile_9_3_all_cells`, `test_lifx_two_report_hand_and_lutron_single_report`, `test_hand_level_laundry_re_on_and_clear_ends_visit`, `test_hand_outside_hours_persists_through_hours_start_and_end` | The tests expect room state and overrides for loads outside brain ownership. The reconcile table also expects a fade before the sensor re-read and a synthetic override for a load without a saved command. |
| `test_transitions_and_properties.py` | `test_transition_table_rows`, `test_confirm_retry_and_not_responding_and_off_retry`, `test_degraded_sensors_no_commands_and_2h_timeout`, `test_automation_switch_silences_commands` | The tests expect transition commands or occupancy state for rooms that default to DLS ownership. |

All four scenarios also ran through the original simulator with brain ownership explicitly set in memory. Each emitted commands and all fades were at least one second.

The Lua actuator, Composer import, and physical sensor and light behavior are outside this Python run.
