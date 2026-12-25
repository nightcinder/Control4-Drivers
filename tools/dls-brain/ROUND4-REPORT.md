# DLS 2 Round 4 build report

Spec v7 on base `a463517faf0b8f07699f0cb6293d3eb426b35ff5` (`dls2-core`). Results describe the uncommitted tree on that base.

| Brief item | Files and behavior | Verification |
| --- | --- | --- |
| 1. M1 | `brain.py`, `feedback.py`, `sender.py` log report attribution and differences from would-be levels. Shadow reports skip hand and colour-hold adoption. Scene windows and would-be command bookkeeping stay active. | R4_13, R4_14, R3-01 |
| 2. M2 | `config.py` refuses invalid scene group keys and names individually. `drivers/dls-actuator/driver.xml` documents the single-token rules for ROOM and SCENE and explains that scenes are dropped while disconnected. | R4_17b, R4-A1 through R4-A3, independent control-character check |
| 3. M3 | `occupancy.py` matches the PIR's high interval with a radar onset and starts the gate from the later evidence time. | R4_05 |
| 4. M4 | `brain.py`, `sender.py`, `state.py` handle link loss, clear outbound work and arm reconciliation of the next snapshot. Occupancy and its timers continue. | R4_09, R4_12 |
| 5. M5 | `brain.py`, `sender.py`, `state.py`, `feedback.py` track current SET and CCT sequences, retry BUSY once, roll back refused commands to reported values and handle OFF as Automation Off. A refused off command can receive the usual five-minute off retry. | R4_10, R4_11, independent CCT retry, stale sequence and RANGE checks |
| 6. M6 | `brain.py` waits for the reconcile snapshot before evaluating a switch-on walk-in. A new sensor entry still uses current on-evidence. | R4_12 A and B, R4_10 |
| 7. Restart during night gate | `occupancy.py` starts a fresh night gate at the re-read of a saved vacant room with radar present. | R4_03 passes. The S6 command comparison for `night_visit-3` conflicts with the restarted gate. |
| 8. Exact night gate deadline | `brain.py`, `occupancy.py` expose the earliest running gate deadline as `brain.next_deadline()`. | R4_04 |
| 9. State I/O failure | `brain.py`, `state.py` quarantine unreadable state when possible, start fresh, and defer write retries to the next write moment. A successful write clears its write alert. The read alert describes the startup recovery for that run. | R4_15a, R4_15b, independent wrong-type state and quarantine check |
| 10. Active sender alerts | `feedback.py`, `sender.py`, `state.py` clear not-responding and refusal alerts on a subsequent command confirmation. | R4_16 |
| 11. Legacy sensor key | `config.py` refuses `entity` and records dependent room errors while loading unrelated rooms. | R4_17a, independent dependent-room isolation check |
| 12. Package name | `tools/build_c4z.py` explicitly maps the actuator to `dls-actuator.c4z`. | R4_17c |
| 13. Daylight warm-up | `brain.py`, `daylight.py`, `state.py` end restart warm-up separately for each room at three samples. Later lux loss uses the usual fallback. | `tests/test_restart_daylight.py::test_daylight_dropout_after_restart_warmup_allows_drift_down` |
| 14. Runtime | Outside the Round 4 core scope. | Runtime, Composer import and live hardware untested |

Actuator changes are limited to XML documentation. `driver.lua` was untouched. The actuator remains at 0.3.0 and its package was not rebuilt. The optional `check_c4z.py drivers/dls-actuator` reported the expected version, modified-date and package mismatches for a documentation-only source change under the version pin.

## Judge notes

- R3-02 expects a walk-in after `A on`. Its harness omits the requested reconcile snapshot. Under v7 section 9.4 the core keeps that walk-in pending. R4_12 delivers the snapshot and exercises both the held-light and dark-room outcomes.
- OPUS11f expects the atomic write helper to retry until a transient lock ends. Under v7 section 5 the brain catches a failed write and retries at the next scheduled write. R4_15b exercises this recovery.
- In S6 `night_visit-3`, the restart moves the gate end to 03:02:21 and the person leaves at 03:02:00. Section 8.1 requires the visit to stay dark. The S6 comparison still requires all six commands from the uninterrupted run. R4_03 independently verifies a restart during the gate on a longer visit.
- R4_17a accepts a whole-config rejection. The independent config check verified that the sensor and dependent room were refused while other rooms and valid scenes loaded.

See [SPEC-QUESTIONS.md](SPEC-QUESTIONS.md) for the judge coverage details.

## Required commands

| Command | Result |
| --- | --- |
| `.venv\Scripts\python.exe -m pytest tests -q` from `tools/dls-brain` | Exit 1. `3 failed, 157 passed in 1067.22s (0:17:47)`. All R4 judge cases passed, with zero adapter fallbacks reported. |
| `python tools\c4sim\run.py test dls_actuator_protocol` | `c4sim dls-actuator-protocol: 42 passed, 0 failed` |
| `python tools\c4sim\run.py test dls_actuator_r4` | `c4sim dls-actuator-r4: 3 passed, 0 failed` |
| `python tools\check_public.py` | `0 finding(s) in 1010 file(s)` |

The public-data checker also scanned the new report and daylight test by path and returned `0 finding(s) in 2 file(s)`. The focused Python run on this tree returned `22 passed, 4 deselected in 26.48s`.

Pytest used `PYTEST_ADDOPTS='-p no:cacheprovider --basetemp=.venv/r4-final --tb=short'` because the sandbox denied access to the default pytest temp directory and cache. The three failures were:

- `tests/judge/test_judge_faults.py::test_OPUS11f_save_state_retry_waits_between_attempts`. The injected lock fails the single atomic replace.
- `tests/judge/test_judge_invariants.py::test_S6_seeded_random_restarts_are_invisible[night_visit-3]`. The replay has zero commands where the baseline has six. An independent replay also passed the judge's S1–S4 and S7 checks.
- `tests/judge/test_judge_r3.py::test_R3_02_automation_defaults_off_until_A_on`. The harness never sends the reconcile snapshot, so the occupied, dark laundry receives no switch-on walk-in.

The protected test sources match the base commit. The working tree was left uncommitted.
