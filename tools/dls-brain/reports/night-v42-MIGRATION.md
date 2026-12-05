SUITE: 295 passed, 7 xfail, 0 failed

The first line totals the migrated brain and presence suites. It counts each case once.

| Verification | Passed | Strict xfails | Failed |
| --- | ---: | ---: | ---: |
| DLS brain legacy suite | 268 | 7 | 0 |
| DLS presence suite | 27 | 0 | 0 |
| Protected v4.2 night judge | 235 | 0 | 0 |

The first full brain run passed 268 cases with six xfails. Its remaining failure reproduced the Dinner scene regression. The focused rerun confirmed the new strict xfail. The full confirmation run is in progress.

The presence CI command passed locally. CI discovers `test_dls_presence*.py` with `unittest` and uses the service's existing Astral and PyYAML pins for real config and event imports. GitHub Actions remains untested.

The public-content scan passed. The diff contains test files, the presence CI steps, and this report.

## Deleted tests and assertions

| Test or assertion (relative to `tools/`) | Spec | Reason |
| --- | --- | --- |
| `dls-brain/tests/conftest.py::assert_spec_invariants (uncertain S2 branch)` | §3.4 | The occupancy state was retired. |
| `dls-brain/tests/conftest.py::assert_spec_invariants (grace restore priority-lane check)` | §3.4 | Presence returns now take a 30 s normal-lane fade (§4.2). |
| `dls-brain/tests/test_curves_and_model.py::test_house_config_loads_cleanly (Living Room Lamp excluded)` | §3.4, §7.5 | The per-light enabled key was removed. The watched-light set now includes the lamp. |
| `dls-brain/tests/test_scenarios.py::test_scenario_december_workday (23:00 uncertain transition)` | §3.4 | The stuck timer and uncertain state were removed. |
| `dls-brain/tests/test_scenarios.py::test_scenario_night_visit (03:01 delayed start)` | §3.4 | The night gate was removed. The check now requires a PIR-triggered start at 03:00 (§4.1). |
| `dls-brain/tests/test_scenarios.py::test_scenario_night_visit (mid-gate restart setup)` | §3.4 | The same restart now occurs during the lit period (§4.1). |
| `dls-brain/tests/test_scenarios.py::test_scenario_december_workday (Upstairs exact command sequence during wake recovery)` | §3.4 | The restart uses the clock level without replaying the wake ramp (§4.3). |
| `dls-brain/tests/test_scenarios.py::test_scenario_june_saturday (Upstairs exact command sequence during hours recovery)` | §3.4 | The restart uses the present scheduled state without replaying the beginning of the fade (§4.3). |
| `dls-brain/tests/test_scenarios.py::test_scenario_parents_home (Upstairs exact command sequence during hours recovery)` | §3.4 | The restart uses the present scheduled state without replaying the beginning of the fade (§4.3). |
| `dls-brain/tests/test_state_and_reconcile.py::test_state_rows_across_restart (saved degraded state)` | §3.4, §7.2 | The degraded state and timers were removed. |
| `dls-brain/tests/test_state_and_reconcile.py::test_state_rows_across_restart (1 s priority grace restore)` | §3.4, §7.2 | The saved snapshot still restores using the 30 s normal lane (§4.2). |
| `dls-brain/tests/test_transitions_and_properties.py::test_degraded_sensors_no_commands_and_2h_timeout` | §3.4 | The two-hour degraded timeout was removed. The protected night judge covers the three-minute fallback rules (§4.4). |
| `dls-brain/tests/test_transitions_and_properties.py::test_property_random_event_traces_obey_s2_s3_s4_s7 (uncertain S2 branch)` | §3.4 | The occupancy state was removed. |
| `dls-brain/tests/test_transitions_and_properties.py::test_transition_table_rows (1 s priority grace restore)` | §3.4 | The 30 s normal-lane return fade replaces the old transition (§4.2). |
| `dls-brain/tests/judge/judge_invariants.py::check_s1 (gate timing and short-visit exemption)` | §4.1, §4.3 | On-edge timing is immediate for all valid visits. |
| `dls-brain/tests/judge/judge_invariants.py::check_s1 (restart during gate or late restart on)` | §4.1, §4.3 | There is no gate to restart. A reconnect baseline cannot start a visit. |
| `dls-brain/tests/judge/judge_invariants.py::check_s3 (night gate anchors)` | §4.1, §4.3 | Night gate no longer participates in transition checks. |
| `dls-brain/tests/judge/test_judge_invariants.py::test_S6_seeded_random_restarts_are_invisible (night gate exemption)` | §4.1, §4.3 | Night gate no longer excuses a restart comparison. |
| `dls-brain/tests/judge/test_judge_invariants.py::test_S6_seeded_random_restarts_are_invisible (normal off-delay timestamp during startup vacancy reconcile)` | §4.1, §4.3 | A startup vacancy can advance the same fade when a lit room re-reads clear. Match the level, fade, and priority within startup criteria (§4.3). |
| `dls-brain/tests/judge/test_judge_faults.py::test_F19_lux_sensor_not_used_for_occupancy_is_read` | §3.4 | The separately declared daylight.lux sensor was removed (§7.4). |
| `dls-brain/tests/judge/test_judge_faults.py::test_F02_OPUS2_tracked_person_never_trips_stuck_rule (tracking and stuck rule)` | §3.4 | Tracking and the stuck rule were removed. Continuous presence coverage stays (§4.2). |
| `dls-brain/tests/judge/test_judge_faults.py::test_F03_SOL3_after_uncertain_off_the_latched_reading_never_relights` | §3.4 | The uncertain_off ghost timeout was removed (§4.2). |
| `dls-brain/tests/judge/test_judge_faults.py::test_F04_SOL3b_short_motion_before_uncertain_off_keeps_light (uncertain_off and motion reset)` | §3.4 | The uncertain state and timeout were removed. Midnight hold coverage stays (§4.2). |
| `dls-brain/tests/judge/test_judge_faults.py::test_F29a_OPUS_HS_restart_in_uncertain_does_not_change_the_outcome` | §3.4 | The uncertain state was removed from operation and persistence (§7.2). |
| `dls-brain/tests/judge/test_judge_faults.py::test_F29b_OPUS_HS_stuck_timer_survives_restart` | §3.4 | The persisted stuck timer was removed (§7.2). |
| `dls-brain/tests/judge/test_judge_faults.py::test_F09_SOL4b_reconcile_off_in_hand_level_room_derives_re_on` | §3.4 | Startup with all lights off cannot infer a lit period or initiate a re-on (§4.3). |
| `dls-brain/tests/judge/test_judge_faults.py::test_F17_SOL2_sensor_loss_alerts_and_2h_vacancy_fade_is_sent (2 h forced vacancy)` | §3.4 | Three-minute fallback replaced degraded vacancy (§4.4). Sensor-loss alert stays. |
| `dls-brain/tests/judge/test_judge_faults.py::test_F33_OPUS11d_degraded_room_keeps_night_glide` | §3.4 | The old degraded glide on loss was removed (§4.4). |
| `dls-brain/tests/judge/test_judge_faults.py::test_F16_OPUS10_priority_table_grace_restore_beats_arrival (1 s priority restore)` | §3.4 | Presence returns use the 30 s normal lane (§4.2). |
| `dls-brain/tests/judge/test_judge_faults.py::test_F18_SOL10_room_with_all_lights_disabled_is_valid (per-light enabled)` | §3.4 | The enabled key was removed. Offline lights can be unavailable (§7.5). |
| `dls-brain/tests/judge/test_judge_faults.py::test_F32_OPUS11c_hand_off_in_uncertain_hand_level_room_is_turned_back_on (uncertain setup)` | §3.4 | The uncertain state was removed. The hand re-on assertion uses a live presence hold (§4.2). |
| `dls-brain/tests/judge/test_judge_r3.py::test_R3_08_lights_on_needs_pir_and_presence_to_agree` | §3.4, §4.1 | The agreement window was removed. |
| `dls-brain/tests/judge/test_judge_r4.py::test_R4_01_night_gate_enforced_and_short_pass_stays_dark (gate and short-pass darkness)` | §3.4 | A PIR rise starts the light immediately (§4.1). |
| `dls-brain/tests/judge/test_judge_r4.py::test_R4_02_night_gate_restarts_when_radar_drops` | §3.4 | Radar drops cannot reset a removed night gate (§4.1). |
| `dls-brain/tests/judge/test_judge_r4.py::test_R4_03_restart_during_night_gate_does_not_light_early (restart gate timing)` | §3.4 | The restart now checks continuation of the lit visit (§4.1, §4.3). |
| `dls-brain/tests/judge/test_judge_r4.py::test_R4_04_night_walk_in_meets_300ms_from_gate_end_between_ticks (gate deadline)` | §3.4 | Timing begins at the PIR edge (§4.1, §7.2). |
| `dls-brain/tests/judge/test_judge_r4.py::test_R4_05_pir_held_high_agrees_with_late_radar_onset` | §3.4 | Held-PIR agreement and ghost guard were removed (§4.1). |
| `dls-brain/tests/judge/test_judge_r4.py::test_R4_06_stuck_static_guard_static_trust (static trust expiry and darkness at 14:52)` | §3.4 | Static trust was removed. Current presence holds the light after a real entry (§4.2, §7.2). |
| `dls-brain/tests/judge/test_judge_r4.py::test_R4_07_pir_is_motion_evidence_at_night_on_a_sensor_without_tracking (gate and stuck rule)` | §3.4 | Immediate on and presence hold replace these rules (§4.1, §4.2). |
| `dls-brain/tests/judge/test_judge_r4.py::test_R4_08_outdoor_lux_station_used_when_room_lux_is_missing (outdoor station)` | §3.4 | Open-Meteo replaces the station. The fallback brightness assertion stays (§7.4). |
| `dls-brain/tests/judge/test_judge_r4.py::test_R4_19_judge_self_test_night_gate_and_s3_exemption (60 s gate expectation)` | §3.4 | The latency anchor is the actual on-edge (§4.1). |
| `dls-brain/tests/judge/test_judge_v8_wakeoff.py::test_V8_05_uncertain_is_not_quiet_waits_until_uncertain_off_ends` | §3.4, §7.3 | The uncertain state and its timeout were removed. |
| `dls-brain/tests/rt/test_adapter.py::test_target_motion_expires_into_static_presence_without_new_readings` | §3.4, §7.2 | Target-derived motion window. |
| `dls-brain/tests/rt/test_adapter.py::test_target_slots_are_independent_and_reset_on_missing_coordinates` | §3.4, §7.2 | Target-slot tracking for occupancy. |
| `dls-brain/tests/rt/test_adapter.py::test_independent_readings_lux_threshold_and_reconnect (initial and reconnect track fields)` | §3.4, §7.2 | Track field. |
| `dls-brain/tests/rt/test_adapter.py::test_missing_input_replays_other_inputs_when_it_recovers (whole-device loss)` | §3.4, §7.2 | Whole-device missing-state gate (§4.4). |
| `dls-brain/tests/rt/test_adapter.py::test_missing_input_replays_other_inputs_when_it_recovers (recovery replay)` | §3.4, §7.2 | Whole-device replay on one field's recovery (§4.4). |
| `dls-brain/tests/rt/test_runtime.py::test_pending_input_and_subsecond_deadline (subsecond timer)` | §7.2 | Night-gate next_deadline hook. |
| `dls-brain/tests/judge_rt/test_rt_adapter.py::test_rt07_mapping_one_field_per_event (derived track assertion)` | §7.2 | Track field. |
| `dls-brain/tests/judge_rt/test_rt_adapter.py::test_rt07_missing_state_gives_one_lost (single lost event on repeated unknown)` | §7.2 | Whole-device missing-state gate (§4.4). |
| `dls-brain/tests/judge_rt/test_rt_adapter.py::test_rt07_watcher_hook_end_to_end (legacy tracker true assertion)` | §7.2 | DLS 1 tracker (§7.1). |
| `dls-brain/tests/judge_rt/test_rt_adapter.py::test_rt07_watcher_hook_end_to_end (legacy tracker None after drop)` | §7.2 | DLS 1 tracker (§7.1). |
| `dls-brain/tests/judge_rt/test_rt_adapter.py::test_rt07_watcher_hook_end_to_end (track never motion assertion)` | §7.2 | Track field. |
| `dls-brain/tests/judge_rt/test_rt_adapter.py::test_rt07_watcher_hook_end_to_end (per-field unknown as whole-device loss)` | §7.2 | Whole-device missing-state gate (§4.4). |
| `dls-brain/tests/judge_rt/test_rt_guard.py::test_guard_refuses_live_config_and_legacy_feed_runs[None] (legacy feed parity)` | §7.1 | DLS 1 feed. |
| `dls-brain/tests/judge_rt/test_rt_guard.py::test_guard_refuses_live_config_and_legacy_feed_runs[1] (legacy feed parity)` | §7.1 | DLS 1 feed. |
| `dls-brain/tests/judge_rt/test_rt_presence.py::test_rt12_version_is_2_0_0` | §7.1 | Old DLS 1 and DLS 2 shared service version. |
| `dls-brain/tests/judge_rt/test_rt_presence.py::test_rt12_8730_lines_identical_to_v167[None]` | §7.1 | DLS 1 OCC feed. |
| `dls-brain/tests/judge_rt/test_rt_presence.py::test_rt12_8730_lines_identical_to_v167[0]` | §7.1 | DLS 1 OCC feed. |
| `dls-brain/tests/judge_rt/test_rt_presence.py::test_rt12_8730_lines_identical_to_v167[1]` | §7.1 | DLS 1 OCC feed. |
| `dls-brain/tests/judge_rt/test_rt_presence.py::test_rt12_health_metrics_arrival_identical_to_v167[None] (parity)` | §7.1 | Legacy health/metrics payload and room gauges. Household metrics and health cases stay. |
| `dls-brain/tests/judge_rt/test_rt_presence.py::test_rt12_health_metrics_arrival_identical_to_v167[0] (parity)` | §7.1 | Legacy health/metrics payload and room gauges. Household metrics and health cases stay. |
| `dls-brain/tests/judge_rt/test_rt_presence.py::test_rt12_health_metrics_arrival_identical_to_v167[1] (parity)` | §7.1 | Legacy health/metrics payload and room gauges. Household metrics and health cases stay. |
| `dls-brain/tests/judge_rt/test_rt_presence.py::test_rt12_health_metrics_arrival_identical_to_v167 (legacy HOME no-op)` | §7.1 | Legacy arrival no-op. The current service always submits the trigger (OR9, OA9, §7.3). |
| `dls-brain/tests/judge_rt/test_rt_presence.py::test_rt12_dls2_disabled_nothing_connects[None]` | §7.1 | DLS2_ENABLE compatibility switch. |
| `dls-brain/tests/judge_rt/test_rt_presence.py::test_rt12_dls2_disabled_nothing_connects[0]` | §7.1 | DLS2_ENABLE compatibility switch. |
| `dls-brain/tests/judge_rt/test_rt_presence.py::test_rt12_runtime_failure_does_not_stop_the_feed` | §7.1 | DLS 1 OCC feed. |
| `dls-brain/tests/judge_rt/test_rt_round4.py::test_r4_moving_target_is_motion_then_lapses` | §3.4, §7.2 | Target motion window. |
| `dls-brain/tests/judge_rt/test_rt_round4.py::test_r4_jump_between_slots_is_not_motion` | §3.4, §7.2 | Position tracking and slot handoff. |
| `dls-brain/tests/judge_rt/test_rt_round4.py::test_r4_still_target_reaches_the_stuck_static_guard` | §3.4, §7.2 | Stuck-static guard (§4.2). |
| `dls-brain/tests/judge_rt/test_rt_round4.py::test_r4_still_target_is_never_motion (track-specific assertion)` | §3.4, §7.2 | Track field. |
| `dls-brain/tests/judge_rt/test_rt_round4.py::test_r4_any_start_exception_keeps_the_legacy_feed[exc0] (feed parity)` | §3.4, §7.2 | DLS 1 feed (§7.1). |
| `dls-brain/tests/judge_rt/test_rt_round4.py::test_r4_any_start_exception_keeps_the_legacy_feed[exc1] (feed parity)` | §3.4, §7.2 | DLS 1 feed (§7.1). |
| `dls-brain/tests/judge_rt/test_rt_round4.py::test_r4_any_start_exception_keeps_the_legacy_feed[exc2] (feed parity)` | §3.4, §7.2 | DLS 1 feed (§7.1). |
| `dls-brain/tests/judge_rt/test_rt_round4.py::test_r4_any_start_exception_keeps_the_legacy_feed[exc3] (feed parity)` | §3.4, §7.2 | DLS 1 feed (§7.1). |
| `dls-brain/tests/judge_rt/test_rt_round4.py::test_r4_any_start_exception_keeps_the_legacy_feed[exc4] (feed parity)` | §3.4, §7.2 | DLS 1 feed (§7.1). |
| `dls-brain/tests/judge_rt/test_rt_runtime.py::test_rt08_next_deadline_stepped_within_50ms` | §7.2 | Night-gate deadline hook. |
| `dls-brain/tests/judge_rt/test_rt_runtime.py::test_rt08_past_deadline_steps_at_once` | §7.2 | Night-gate deadline hook. |
| `dls-presence/test_dls_presence.py::test_25_esp_only_line` | §7.1 | DLS 1 OCC output. |
| `dls-presence/test_dls_presence.py::test_26_src_names_in_priority_order` | §7.1 | DLS 1 OCC source ordering. |
| `dls-presence/test_dls_presence.py::test_27_robot_docked_forces_vacant_dock` | §7.1 | DLS 1 robot-to-OCC output. Robot docking coverage stays. |
| `dls-presence/test_dls_presence.py::test_28_unknown_after_180s_and_held_before` | §7.1 | Legacy unknown hold (Appendix C row 29). |
| `dls-presence/test_dls_presence.py::test_29_stuck_timeout_and_pir_evidence` | §7.1 | Legacy stuck clock (Appendix C row 22). |
| `dls-presence/test_dls_presence.py::test_29b_pir_edge_resets_stuck_timer` | §7.1 | Legacy stuck reset (Appendix C rows 22 and 27). |
| `dls-presence/test_dls_presence.py::test_29c_stuck_disabled_with_zero` | §7.1 | Legacy stuck configuration (Appendix C row 22). |
| `dls-presence/test_dls_presence.py::test_30_heartbeat_snapshot_every_60s` | §7.1 | DLS 1 heartbeat snapshots. |
| `dls-presence/test_dls_presence.py::test_31_short_reply_forces_snapshot_after_5s` | §7.1 | DLS 1 short-reply retry. |
| `dls-presence/test_dls_presence.py::test_32_resync_sends_snapshot_at_once` | §7.1 | DLS 1 OCC resync. |
| `dls-presence/test_dls_presence.py::test_33_plain_err_to_occ_logged_once_presence_still_sent` | §7.1 | DLS 1 OCC and PRESENCE messages. |
| `dls-presence/test_dls_presence.py::test_34_no_rooms_sends_presence_only` | §7.1 | DLS 1 PRESENCE delivery. Household polling covers DLS 2 phone events. |
| `dls-presence/test_dls_presence.py::test_35_single_change_sent_at_once` | §7.1 | DLS 1 OCC change transmission. |
| `dls-presence/test_dls_presence.py::test_link_down_alerts_once_then_recovers` | §7.1 | DLS 1 link fault clock. |
| `dls-presence/test_dls_presence.py::test_link_down_repeats_after_six_hours` | §7.1 | DLS 1 repeat-alert clock. |
| `dls-presence/test_dls_presence.py::test_auth_error_retries_every_60s_and_alerts_after_30min` | §7.1 | DLS 1 authentication fault clock. |
| `dls-presence/test_dls_presence.py::test_load_rooms_validation` | §7.1 | Legacy rooms.json. |
| `dls-presence/test_dls_presence.py::test_pir_gated_only_at_night` | §7.1 | Legacy night PIR gate (§3.4). |
| `dls-presence/test_dls_presence.py::test_tracking_still_counts_at_night` | §7.1 | Legacy tracking-based entry (§4.1). |
| `dls-presence/test_dls_presence.py::test_device_loop_with_real_api_shape (legacy readings projection)` | §7.1 | Legacy watcher output. Typed DLS 2 field delivery stays. |
| `dls-presence/test_dls_presence_1.py::test_p1_esp_none_robot_false_holds_then_unknown` | §7.1 | DLS 1 hold and unknown OCC (Appendix C row 29). |
| `dls-presence/test_dls_presence_1.py::test_p1_default_sources_without_esp_device_not_held` | §7.1 | DLS 1 fallback tracker and default OCC sources. |
| `dls-presence/test_dls_presence_1.py::test_p1_esp_none_robot_true_occupied_by_robot` | §7.1 | DLS 1 robot OCC projection. |
| `dls-presence/test_dls_presence_1.py::test_p1_esp_false_robot_false_unchanged` | §7.1 | DLS 1 source fusion and OCC projection. |
| `dls-presence/test_dls_presence_1.py::test_p1_robot_only_room_unchanged` | §7.1 | DLS 1 robot-only room output. |
| `dls-presence/test_dls_presence_1.py::test_p1_tripped_stuck_with_robot_false_unchanged` | §7.1 | DLS 1 stuck rule (Appendix C row 22). |
| `dls-presence/test_dls_presence_1.py::test_p2_set_presence_during_inflight_send_not_lost` | §7.1 | Combined DLS 1 batch and pending PRESENCE slot. |
| `dls-presence/test_dls_presence_1.py::test_p2_set_presence_during_inflight_no_rooms_not_lost` | §7.1 | Standalone DLS 1 PRESENCE sender. |
| `dls-presence/test_dls_presence_1.py::test_s1_complete_reply_returns_lines` | §7.1 | DLS 1 batch reply parsing. |
| `dls-presence/test_dls_presence_1.py::test_s1_truncated_and_short_reply_raises_oserror` | §7.1 | DLS 1 batch reply parsing. |
| `dls-presence/test_dls_presence_1.py::test_s1_complete_reply_then_timeout_is_accepted` | §7.1 | DLS 1 batch reply parsing. |
| `dls-presence/test_dls_presence_1.py::test_s1_timeout_raises_oserror` | §7.1 | DLS 1 batch reply parsing. |
| `dls-presence/test_dls_presence_1.py::test_s3_bare_string_robot_rejected_not_split` | §7.1 | Legacy rooms.json robot validation. |
| `dls-presence/test_dls_presence_1.py::test_s3_bad_robot_non_list_and_non_string_items` | §7.1 | Legacy rooms.json robot validation. |
| `dls-presence/test_dls_presence_1.py::test_s3_bad_esp_types_rejected` | §7.1 | Legacy rooms.json ESPHome validation. |
| `dls-presence/test_dls_presence_1.py::test_s3_bad_sources_unhashable_and_empty` | §7.1 | Legacy rooms.json source validation. |
| `dls-presence/test_dls_presence_1.py::test_s3_non_dict_doc_rooms_and_entries` | §7.1 | Legacy rooms.json shape validation. |
| `dls-presence/test_dls_presence_1.py::test_s3_example_file_loads_identically` | §7.1 | Legacy rooms.json loader. |
| `dls-presence/test_dls_presence_1.py::test_p3_missing_entity_marks_health_unhealthy_with_reason (legacy health reason)` | §7.1 | Legacy transport-level reason. The adapter now reports missing capability and down alerts (§3.2). |
| `dls-presence/test_dls_presence_1.py::test_s2_disconnect_runs_before_backoff_sleep (legacy readings at retry)` | §7.1 | Legacy watcher output. Link-loss assertion stays. |
| `dls-presence/test_dls_presence_1.py::test_s4_apiclient_init_error_caught_and_retried (legacy readings after retry)` | §7.1 | Legacy watcher output. Link and baseline assertions stay. |
| `dls-presence/test_dls_presence_162.py::test_static_only_at_night_goes_vacant_after_10_min` | §7.1 | Legacy stuck clock (Appendix C row 22). |
| `dls-presence/test_dls_presence_162.py::test_motion_restores_then_trips_again` | §7.1 | Legacy trip and restore (Appendix C rows 22 and 27). |
| `dls-presence/test_dls_presence_162.py::test_continuous_tracking_keeps_room_occupied` | §7.1 | Legacy ESP entity fusion (Appendix C row 28). |
| `dls-presence/test_dls_presence_162.py::test_daytime_uses_long_limit` | §7.1 | Legacy daytime stuck cap (Appendix C row 22). |
| `dls-presence/test_dls_presence_162.py::test_load_rooms_night_and_track` | §7.1 | Legacy rooms.json night and track settings. |
| `dls-presence/test_dls_presence_162.py::test_sustained_evidence_restores_after_night_trip` | §7.1 | Legacy restore hold (Appendix C row 27). |
| `dls-presence/test_dls_presence_162.py::test_lone_transient_edge_does_not_restore` | §7.1 | Legacy restore hold (Appendix C row 27). |
| `dls-presence/test_dls_presence_162.py::test_restore_hold_zero_restores_instantly` | §7.1 | Legacy restore hold (Appendix C row 27). |
| `dls-presence/test_dls_presence_162.py::test_daytime_trip_still_restores_on_one_edge` | §7.1 | Legacy untrip (Appendix C row 27). |
| `dls-presence/test_dls_presence_162.py::test_load_rooms_restore_hold_and_fallback` | §7.1 | Legacy rooms.json and fallback tracker. |
| `dls-presence/test_dls_presence_162.py::test_load_rooms_night_trip_needs_hold` | §7.1 | Legacy night-trip configuration. |
| `dls-presence/test_dls_presence_162.py::test_night_trip_requests_static_reset` | §7.1 | Legacy static reset (OR12). |
| `dls-presence/test_dls_presence_162.py::test_daytime_trip_does_not_request_static_reset` | §7.1 | Legacy static reset (OR12). |
| `dls-presence/test_dls_presence_162.py::test_static_device_is_registered_for_reset` | §7.1 | Legacy static-reset registration (OR12). |
| `dls-presence/test_dls_presence_162.py::test_write_numbers_sets_every_range` | §7.1 | Radar number replay (Appendix C row 31). |
| `dls-presence/test_dls_presence_162.py::test_write_numbers_skips_a_bad_value` | §7.1 | Radar number replay (Appendix C row 31). |
| `dls-presence/test_dls_presence_162.py::test_press_static_presses_both_apply_buttons` | §7.1 | Apply presses (Appendix C row 32). |
| `dls-presence/test_dls_presence_162.py::test_press_static_reports_the_reason` | §7.1 | Apply presses (Appendix C row 32). |
| `dls-presence/test_dls_presence_200.py::test_late_runtime_attach_failure_still_starts_legacy_watcher` | §7.1 | Legacy ESPHome watcher fallback. |
| `dls-presence/test_dls_presence_200.py::test_runtime_is_loaded_only_for_exact_opt_in (opt-in guards)` | §7.1 | DLS2_ENABLE gating. |
| `dls-presence/test_dls_presence_200.py::test_runtime_is_loaded_only_for_exact_opt_in (optional robot argument)` | §7.1 | Old no-op wiring check. Configured robot polling is covered. |
| `dls-presence/test_dls_presence_200.py::test_optional_runtime_startup_failures_leave_legacy_presence_running[attach_sensors]` | §7.1 | Legacy watcher fallback on attach failure. |
| `dls-presence/test_dls_presence_200.py::test_shared_esp_device_warns_on_key_mismatch_and_keeps_existing_key (objs assertion)` | §7.1 | Legacy room/entity mapping. |
| `dls-presence/test_dls_presence_200.py::test_existing_esp_connection_feeds_tracker_and_adapter (tracker readings)` | §7.1 | Legacy tracker projection. |
| `dls-presence/test_dls_presence_200.py::test_existing_esp_connection_feeds_tracker_and_adapter (tracking motion events)` | §7.1 | Track and window inputs (§3.4, §7.2). Tuning logs stay. |
| `dls-presence/test_dls_presence_200.py::test_existing_esp_connection_feeds_tracker_and_adapter (local lux map)` | §7.1 | Old watcher map. Lux event assertion stays (§7.2). |
| `dls-presence/test_dls_presence_200.py::test_existing_esp_connection_feeds_tracker_and_adapter (legacy watcher metrics)` | §7.1 | Old watcher metrics. The DLS 2 adapter owns metrics. |
| `dls-presence/test_dls_presence_200.py::test_health_uses_step_age_and_arrival_preserves_legacy_answer (noop response)` | §7.1 | Legacy HOME noop. Authorized requests submit ArrivalTriggerEvent (OR9). |
| `dls-presence/test_dls_presence_200.py::test_arrival_does_not_import_dls_code_with_runtime_off (200 response)` | §7.1 | Legacy success without runtime. The DLS 2 service returns 503. |

## Rewritten and added tests

| Test or assertion (relative to `tools/`) | Spec | Reason |
| --- | --- | --- |
| `dls-brain/tests/conftest.py::house_config and sensor fixtures` | §3.2, §4.3 | Use classed house sensors and explicit link-first baselines. Remove the synthetic TV EPP from the shared fixture. |
| `dls-brain/tests/conftest.py::assert_spec_invariants` | §3.2, §4.3 | Keep walk-in priority and require 30 s normal-lane grace restores (§4.2). |
| `dls-brain/tests/test_curves_and_model.py::test_house_config_loads_cleanly` | §3.2, §7.5 | Keep the full room and watched-light membership checks with the Living Room Lamp restored. |
| `dls-brain/tests/test_curves_and_model.py::test_invalid_room_refused_others_run` | §3.2, §7.5 | Reference a declared sensor so the test still exercises refusal of an invalid room. |
| `dls-brain/tests/test_restart_daylight.py::test_daylight_dropout_after_restart_warmup_allows_drift_down` | §4.3, §4.4, §7.4 | Use the room sensor for lux and keep an independent up sensor for presence after lux dropout. Keep the restart and drift assertions. |
| `dls-brain/tests/test_scenarios.py::test_scenario_december_workday` | §4.1–§4.4 | Use the Bar EPP in the replay. Keep wake levels, robot, scene, night vacancy, fades, and restart checks. Isolate the exact Away timestamp. Check the same Upstairs target when the three-minute fallback boundary changes the transition label. |
| `dls-brain/tests/test_scenarios.py::test_scenario_june_saturday` | §4.1–§4.4 | Merge duplicate EPP readings. Keep daylight, vacancy, deterministic replay, storm and restart checks. |
| `dls-brain/tests/test_scenarios.py::test_scenario_night_visit` | §4.1–§4.4 | Switch the visit to the Bar EPP. Check the immediate PIR walk-in, same night level and vacancy, and the same restart instants. |
| `dls-brain/tests/test_scenarios.py::test_scenario_parents_home` | §4.1–§4.4 | Merge duplicate EPP readings and retain the household latch, hand override, schedules, and restart check. |
| `dls-brain/tests/test_scenarios.py::test_upstairs_restart_holds_until_fallback` | §4.1–§4.4 | Isolate the three restart checkpoints that expose command changes during sensor drop grace (§4.4). |
| `dls-brain/tests/test_state_and_reconcile.py::test_state_rows_across_restart` | §4.2, §4.3 | Provide actual levels and presence for the saved Laundry visit. Preserve the state checks and validate saved-snapshot restore from a fresh PIR edge. |
| `dls-brain/tests/test_state_and_reconcile.py::test_reconcile_9_3_all_cells` | §4.2, §4.3 | Send links before snapshot, then sensor baselines. Provide all relevant lamp reports and preserve the reconciliation outcomes. |
| `dls-brain/tests/test_state_and_reconcile.py::test_hand_level_laundry_re_on_and_clear_ends_visit` | §4.2, §4.3 | Use a clear baseline and then a new PIR edge. Keep the hand-level, re-on, and vacancy assertions. |
| `dls-brain/tests/test_transitions_and_properties.py::test_transition_table_rows` | §4.1–§4.3, §7.3 | Use Bar and Laundry baselines. Keep walk-in, scene, vacancy, and robot fades and require the current grace restore fade. |
| `dls-brain/tests/test_transitions_and_properties.py::test_confirm_retry_and_not_responding_and_off_retry` | §4.1–§4.3, §7.3 | Use a clear Laundry baseline before testing retry, alert and off retry. |
| `dls-brain/tests/test_transitions_and_properties.py::test_automation_switch_silences_commands` | §4.1–§4.3, §7.3 | Use a Laundry baseline before testing occupancy with Automation disabled. |
| `dls-brain/tests/test_transitions_and_properties.py::test_property_random_event_traces_obey_s2_s3_s4_s7` | §4.1–§4.3, §7.3 | Use classed Bar and Laundry events and baseline both rooms. Keep the occupied-light, drift, override, and fade invariants. |
| `dls-brain/tests/judge/judge_harness.py::Shared Rig setup` | §3.2, §4.3, §7.4 | Every Rig case uses link-first baselines for classed sensors, simultaneous startup inventory, and room sensor lux. |
| `dls-brain/tests/judge/judge_adapter.py::Shared event and config helpers` | §3.2, §4.3 | All judge cases use classed configs and the current sensor events. |
| `dls-brain/tests/judge/judge_actuator.py::Shared FakeActuator setup` | §7.5 | Judge and runtime cases watch all configured lights, including the Living Room Lamp. |
| `dls-brain/tests/judge/test_judge_invariants.py::test_invariant_on_scripted_day[S1/S3]` | §4.1, §4.3 | Check immediate on-edge latency and retain the transition guardrails. |
| `dls-brain/tests/judge/test_judge_invariants.py::test_S6_seeded_random_restarts_are_invisible` | §4.1, §4.3 | Keep the startup and restart checks on the same seeded traces. Pair a valid early startup vacancy with the matching normal vacancy fade. |
| `dls-brain/tests/judge/test_judge_faults.py::test_F02_OPUS2_continuous_presence_keeps_light_all_day` | §4.1–§4.4, §7.3, §7.5 | Hold from sensor presence throughout the day. |
| `dls-brain/tests/judge/test_judge_faults.py::test_F04_SOL3b_continuous_presence_keeps_light_through_midnight` | §4.1–§4.4, §7.3, §7.5 | Hold from sensor presence across midnight. |
| `dls-brain/tests/judge/test_judge_faults.py::test_SOL4c_no_saved_command_light_is_not_switched_on` | §4.1–§4.4, §7.3, §7.5 | Uses actual levels and a sensor baseline on restart. Keeps the no-spurious-on assertion. |
| `dls-brain/tests/judge/test_judge_faults.py::test_F16_OPUS10_priority_table_grace_restore_beats_arrival` | §4.1–§4.4, §7.3, §7.5 | The return still wins over arrival and now uses one 30 s normal-lane fade. |
| `dls-brain/tests/judge/test_judge_faults.py::test_F17_SOL2_sensor_loss_alerts` | §4.1–§4.4, §7.3, §7.5 | Checks the retained alert with a v4.2 link loss. |
| `dls-brain/tests/judge/test_judge_faults.py::test_F18_SOL10_room_with_all_lights_unavailable_is_valid` | §4.1–§4.4, §7.3, §7.5 | Makes the configured lights unavailable via SNAP and keeps S1 for the other room. |
| `dls-brain/tests/judge/test_judge_faults.py::test_F21a_SOL7b_stepped_end_fade_ends_on_time_not_early` | §4.1–§4.4, §7.3, §7.5 | Uses an explicitly assumed room to keep the scheduled end-fade assertion. |
| `dls-brain/tests/judge/test_judge_faults.py::test_F27_SOL6c_hand_during_wake_fades_at_hold_until_after_away` | §4.1–§4.4, §7.3, §7.5 | Uses an explicitly assumed room to keep the hand and hold_until assertions. |
| `dls-brain/tests/judge/test_judge_faults.py::test_F31_OPUS11b_assumed_room_light_at_0_gets_on_from_off` | §4.1–§4.4, §7.3, §7.5 | Uses every configured light. |
| `dls-brain/tests/judge/test_judge_faults.py::test_F32_OPUS11c_hand_off_in_occupied_hand_level_room_is_turned_back_on` | §4.1–§4.4, §7.3, §7.5 | Uses a real presence hold and keeps the hand re-on check. |
| `dls-brain/tests/judge/test_judge_r3.py::test_R3_05_hand_during_end_fade_per_room_option` | §4.1, §4.3, §7.3 | Uses an assumed room for the retained per-room schedule option. |
| `dls-brain/tests/judge/test_judge_r3.py::test_R3_09_first_start_rulings` | §4.1, §4.3, §7.3 | Updates motion and presence baselines. |
| `dls-brain/tests/judge/test_judge_r4.py::test_R4_01_short_and_long_night_walk_ins_meet_s1` | §4.1–§4.4, §7.4 | Checks immediate night on for both visit lengths. |
| `dls-brain/tests/judge/test_judge_r4.py::test_R4_03_restart_continues_lit_night_visit` | §4.1–§4.4, §7.4 | Checks continuation at sane brightness through restart. |
| `dls-brain/tests/judge/test_judge_r4.py::test_R4_04_night_walk_in_meets_300ms_between_ticks` | §4.1–§4.4, §7.4 | Keeps the response deadline with a PIR edge as the anchor. |
| `dls-brain/tests/judge/test_judge_r4.py::test_R4_06_xy_presence_alone_does_not_light` | §4.1–§4.4, §7.4 | Keeps the no-false-on protection and confirms a PIR edge can start the light. |
| `dls-brain/tests/judge/test_judge_r4.py::test_R4_07_nopos_person_keeps_light_at_night` | §4.1–§4.4, §7.4 | Exercises nopos presence hold without the old workaround. |
| `dls-brain/tests/judge/test_judge_r4.py::test_R4_08_outdoor_estimate_used_when_room_lux_is_missing` | §4.1–§4.4, §7.4 | Uses Open-Meteo with the retained brightness bound. |
| `dls-brain/tests/judge/test_judge_r4.py::test_R4_18_scripted_days_on_shipped_layout` | §4.1–§4.4, §7.4 | Uses the shipped classed layout. |
| `dls-brain/tests/judge/test_judge_r4.py::test_R4_19_judge_self_test_night_entry_and_s3_exemption` | §4.1–§4.4, §7.4 | Checks immediate and delayed on-edges against S1 and preserves the S3 assertion. |
| `dls-brain/tests/judge/test_judge_v8_wakeoff.py::Remaining wakeoff cases` | §4.3, §7.3 | Use the v4.2 bedroom fixture and retain wake, clearing, restart, Away, and hand assertions. |
| `dls-brain/tests/rt/test_adapter.py::test_independent_readings_lux_threshold_and_reconnect` | §3.2, §4.3 | Declares a class and checks link-first baselines, independent fields and lux threshold. |
| `dls-brain/tests/rt/test_adapter.py::test_missing_input_leaves_other_inputs_independent` | §3.2, §4.3 | Checks the affected field and alert, preserves other inputs (§4.4, §7.2). |
| `dls-brain/tests/rt/test_adapter.py::test_multiple_lux_entities_are_ignored_before_initial_values` | §3.2, §4.3 | Retains lux discovery checks with declared sensor fields (§7.4). |
| `dls-brain/tests/rt/test_adapter.py::test_target_coordinates_and_speed_are_logged_at_most_once_per_slot_per_ten_seconds` | §3.2, §4.3 | Retains throttled tuning log checks with no track input (§7.2). |
| `dls-brain/tests/rt/test_adapter.py::test_missing_host_and_fp300_do_not_add_devices` | §3.2, §4.3 | Migrates sensor definitions and keeps device filtering checks. |
| `dls-brain/tests/rt/test_runtime.py::test_pending_input_replays_link_before_sensor_state` | §4.3, §7.2 | Checks link-first replay with the real adapter event format. |
| `dls-brain/tests/rt/test_runtime.py::test_tick_waits_at_least_ten_milliseconds` | §4.3, §7.2 | Keeps the 10 ms floor on a normal tick after deadline removal. |
| `dls-brain/tests/judge_rt/test_rt_adapter.py::test_rt07_mapping_one_field_per_event` | §3.2, §4.3 | Checks each declared input separately. |
| `dls-brain/tests/judge_rt/test_rt_adapter.py::test_rt07_unknown_entities_and_hosts_ignored` | §3.2, §4.3 | Keeps declared-role and host filtering. |
| `dls-brain/tests/judge_rt/test_rt_adapter.py::test_rt07_disconnect_one_lost_then_full_state_on_reconnect` | §3.2, §4.3 | Keeps loss and reconnection checks with a fresh baseline. |
| `dls-brain/tests/judge_rt/test_rt_adapter.py::test_rt07_missing_state_is_a_per_entity_unknown` | §3.2, §4.3 | Checks field-specific unknown delivery (§4.4). |
| `dls-brain/tests/judge_rt/test_rt_adapter.py::test_rt07_watcher_hook_end_to_end` | §3.2, §4.3 | Tests the surviving DLS 2 watcher events (§7.1). |
| `dls-brain/tests/judge_rt/test_rt_guard.py::test_guard_refuses_live_config[None,1]` | §7.1 | Direct DLS 2 startup still refuses live config. |
| `dls-brain/tests/judge_rt/test_rt_guard.py::test_guard_default_accepts_shadow_config` | §7.1 | Direct DLS 2 startup still accepts shadow config. |
| `dls-brain/tests/judge_rt/test_rt_presence.py::test_rt12_dls2_connects_and_stops` | §7.1, §7.3 | Exercises standalone runtime connection and shutdown. |
| `dls-brain/tests/judge_rt/test_rt_presence.py::test_rt12_arrival_also_sends_arrival_trigger[True,False]` | §7.1, §7.3 | Preserves authorization checks and verifies delivery. |
| `dls-brain/tests/judge_rt/test_rt_presence.py::test_rt12_household_metrics_and_source_health[AWAY-0, HOME-1]` | §7.1, §7.3 | Keeps household state, freshness and metrics checks. |
| `dls-brain/tests/judge_rt/test_rt_round4.py::test_r4_still_target_emits_no_occupancy_input` | §7.1, §7.2 | Verifies no occupancy input from the tuning-only target stream. |
| `dls-brain/tests/judge_rt/test_rt_round4.py::test_r4_any_start_exception_leaves_actuator_disconnected[exc0–exc4]` | §7.1, §7.2 | Keeps disconnection checks for every startup failure. |
| `dls-brain/tests/judge_rt/test_rt_runtime.py::test_rt05_a_on_mid_session_is_answered_by_snap_then_walk_in` | §4.1, §4.3 | Uses a classed sensor and clear baseline before testing Automation and walk-in. |
| `dls-brain/tests/judge_rt/test_rt_runtime.py::test_rt05_walk_in_after_first_session_a_on` | §4.1, §4.3 | Retains the first authenticated Automation walk-in. |
| `dls-brain/tests/judge_rt/test_rt_runtime.py::test_rt06_shadow_runtime_sends_nothing_and_logs_would` | §4.1, §4.3 | Checks shadow output for a real presence edge. |
| `dls-brain/tests/judge_rt/test_rt_soak.py::test_rt13_chaos_soak[False,True]` | §3.4, §4.3 | Uses PIR/presence baselines with the same soak assertions. |
| `dls-presence/test_dls_presence.py::test_polling_combines_sources_and_reports_known_phones` | §7.1 | Added fake UniFi and Life360 coverage for HOME, unknown, AWAY, DLS 2 phone events, and poll cadence. |
| `dls-presence/test_dls_presence.py::test_robot_in_room_and_dock_timeout` | §7.1 | Moved the existing room and dock timeout assertions. |
| `dls-presence/test_dls_presence.py::test_robot_bridge_payload` | §7.1 | Kept robot bridge payload checks with a fictitious address. |
| `dls-presence/test_dls_presence.py::test_snapshot_carries_state_and_events` | §7.1 | Removed the legacy force-home fixture. Kept the state, source, and event assertions. |
| `dls-presence/test_dls_presence.py::test_status_html_renders_state` | §7.1 | Moved the status fixture to DLS 2. Kept the HTML assertions. |
| `dls-presence/test_dls_presence.py::test_status_json` | §7.1 | Moved the status fixture to DLS 2. Kept the JSON assertion. |
| `dls-presence/test_dls_presence_esphome.py::test_key_mismatch_warns_and_keeps_existing_key` | §7.2 | DLS 2 device registration preserves the original key, warning, and redaction checks. |
| `dls-presence/test_dls_presence_esphome.py::test_device_loop_sends_inventory_before_baseline_and_forwards_live_updates` | §7.2 | Retains transport checks with inventory before baseline, typed PIR/presence/lux/unknown fields, tuning logs, and live updates (§4.3). |
| `dls-presence/test_dls_presence_esphome.py::test_missing_declared_entity_marks_sensor_down` | §7.2 | Checks the inventory and adapter alerts for both missing roles (§3.2). |
| `dls-presence/test_dls_presence_esphome.py::test_all_declared_entities_leave_transport_fresh_and_sensor_up` | §7.2 | Keeps freshness and verifies no sensor alerts (§3.2). |
| `dls-presence/test_dls_presence_esphome.py::test_disconnected_before_retry_after_subscribe_error` | §7.2 | Keeps disconnect ordering and checks the link-down event (§4.4). |
| `dls-presence/test_dls_presence_esphome.py::test_client_init_error_is_caught_and_retried` | §7.2 | Keeps retry, error, and health checks with a fresh baseline (§4.3). |
| `dls-presence/test_dls_presence_runtime.py::test_runtime_starts_and_stops_on_sigterm` | §7.1 | Required runtime startup keeps the prepare, thread, and shutdown checks. |
| `dls-presence/test_dls_presence_runtime.py::test_live_config_rejection_exits_before_starting_service` | §7.1 | Keeps the shadow-only validation and checks exit. |
| `dls-presence/test_dls_presence_runtime.py::test_runtime_startup_failure_reports_type_and_stops_partial_runtime` | §7.1 | Keeps startup notification, redaction, and cleanup for import, factory, prepare, and thread failures. |
| `dls-presence/test_dls_presence_runtime.py::test_robot_poll_delivers_room_changes_to_runtime` | §7.1 | Added fake bridge polling through RobotAdapter and checks entry and exit events. |
| `dls-presence/test_dls_presence_runtime.py::test_health_uses_runtime_step_age_and_source_freshness` | §7.1 | Keeps the former combined case's health and freshness checks. |
| `dls-presence/test_dls_presence_runtime.py::test_arrival_submits_trigger_for_authorized_request` | §7.1 | Keeps authorization and checks delivery of the real ArrivalTriggerEvent (OR9). |
| `dls-presence/test_dls_presence_runtime.py::test_arrival_returns_unavailable_without_importing_runtime` | §7.1 | Keeps the no-import guard and checks HTTP 503. |
| `dls-presence/test_dls_presence_runtime.py::test_live_deploy_dependency_pin_and_unused_dockerfile` | §7.1 | Moves the existing assertions to unittest discovery. |

## Strict xfails

| Test or assertion (relative to `tools/`) | Spec | Reason |
| --- | --- | --- |
| `dls-brain/tests/test_scenarios.py::test_december_wake_fade_starts_on_away_edge` | §4.4, §7.3 | The first fallback wake fade step arrives at 07:35:01, one second after the expected Away edge. |
| `dls-brain/tests/test_scenarios.py::test_upstairs_restart_holds_until_fallback[wake-ramp]` | §4.4, §7.3 | An already-lit Upstairs sends drift during the three-minute startup grace when restarted during the wake ramp. |
| `dls-brain/tests/test_scenarios.py::test_upstairs_restart_holds_until_fallback[june-hours-ramp]` | §4.4, §7.3 | An already-lit Upstairs sends drift during the three-minute startup grace when restarted during the June hours ramp. |
| `dls-brain/tests/test_scenarios.py::test_upstairs_restart_holds_until_fallback[december-hours-ramp]` | §4.4, §7.3 | An already-lit Upstairs sends drift during the three-minute startup grace when restarted during the December hours ramp. |
| `dls-brain/tests/judge/test_judge_faults.py::test_F13_OPUS8_SOL9a_restart_does_not_forget_the_robot` | §7.2, §7.3 | Startup reconcile sends a vacancy SET 0 at 10:10:01 to Laundry even though its robot is still active. |
| `dls-brain/tests/judge/test_judge_invariants.py::test_S6_seeded_random_restarts_are_invisible[december_workday-56]` | §7.2, §7.3 | The same restart kills the active robot light, so the expected robot vacancy command at 10:21:30 is missing. |
| `dls-brain/tests/judge/test_judge_invariants.py::test_S6_seeded_random_restarts_are_invisible[december_workday-29]` | §7.2, §7.3 | Startup clears the saved Dinner scene while the Living Room is still in its held off delay. The next PIR edge sends a regular walk-in and later drift over the scene (§4.3, §7.2, §7.3 and v8 §9.3). |
