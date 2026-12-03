# DLS 2 round 3 - final review (87bc34f)

**Verdict: ready for step 5: yes, with conditions.** No blockers in the brain core or the actuator 0.3.0. The brain core has no link, adapter or runtime yet, so step 5 is where the remaining risk sits. Fix M1 to M3 before shadow mode starts. Fix M4 and M5 before any room is set to `owner: brain`.

The 87bc34f judge excuses are legitimate. S6 allows a walk-in delayed to the re-read after a restart (`back + 1 s`). The night-gate end is the v6 S1 clock. S2 still judges every decrease, so the S3 exemption cannot hide a drop under a person. See T1 and T2 for how they weaken coverage.

## BLOCKERS
None.

## MAJORS
- **M1 Shadow mode adopts every DLS write as a hand** (`dls/feedback.py:181,203`; spec 13 step 5 says so too). Every light becomes held at DLS's first move, or at shadow start through the first-start rule. The would-be log then goes quiet until the room is vacant, so the S2/S3/S7 pass criteria become almost vacuous. Fix (spec v7): in shadow, log reports as `src=dls` differences and do not adopt them as overrides.
- **M2 Shadow sees no scenes.** Keypad 329 calls DLS `ApplyScene`, so no `S` line reaches the actuator while DLS owns the rooms. Fix: during shadow, also call the actuator's `ApplyScene` from the same keypad events (harmless while the brain only logs), or feed scenes from DLS's Loki stream.
- **M3 PIR agreement is edge-only** (`dls/occupancy.py:120,219`). `pir_at` is set only on a rising edge. If a PIR stays high (ESPHome hold time) and the radar rises more than 5 s later, the lights never come on. Fix: a PIR agrees if it is high now or fell within `agree_window`; keep the radar edge-only (ghost guard). Check against the shadow "presence without PIR" log.
- **M4 No link-state input to the core.** Nothing turns Automation off on disconnect. If the runtime forgets this, the sender keeps recording undelivered commands in `last_level_cmds` (`dls/sender.py:370`), and reconcile later reads them as hands. Fix: add a `LinkDown` event in the brain that sets Automation off and arms the reconcile SNAP; do not leave this to the runtime.
- **M5 `OK`/`ERR <seq>` replies are ignored.** After `ERR BUSY/OFF/LIGHT/RANGE`, the last command still points at a target that never reached the light. The next periodic SNAP then reads the real level as a hand, which wrongly holds the light. Fix: add an `AckEvent(seq, ok, reason)`, roll back `last_level_cmds` on `ERR`, and treat `ERR OFF` as `A off`.
- **M6 The walk-in on `A on` is judged on reports from before the SNAP** (`dls/brain.py:520-521`). The flag is dropped before the reconcile SNAP arrives. On a reconnect where a hand changed a light during the gap, the walk-in can act on stale 0 reports. Fix: keep the flag until the reconcile SNAP of that session has been processed.

## MINORS
- `dls/state.py:409-431,437`: `save_state` raises (and `sleep()` inside the pure core), and a corrupt state file makes `load_state` raise, so the service would crash-loop. Fix: catch the error, alert, and on a load failure fall back to the first-start rules.
- `dls/sender.py:465`: `alerts` only grows. Fix: the runtime drains it, or the sender keeps a set with clear-on-respond.
- `dls/config.py:91,395`: `entity` is still accepted, against spec 10 ("unknown keys are errors"). Fix: drop the alias after the judge fixture is updated.
- `tools/build_c4z.py:45`: no `dls-actuator` entry in `PACKAGE_NAMES` (spec 11). The output name is the same either way. Fix: add the entry.
- `dls/brain.py:416`: the shutdown save is a public `save()` that nobody calls. Fix: the runtime calls it on SIGTERM (not in shadow).
- `dls/daylight.py` / `dls/brain.py` warm-up: `restart_at` never clears. A later lux-sensor dropout therefore also blocks drift-down until 3 samples exist. This is conservative; clear the flag after the first 3-sample window.
- Actuator: `ApplyScene` rejects room keys with spaces (`Guest Bedroom` dls_key) and drops scenes while no brain is connected. Document this. Lua 5.1 has not been run (c4sim used 5.4.5; CHECK 11). Code review found no 5.1 hazards.
- Gate-end timing: with a 1 s tick, the night walk-in can be up to 1 s after the gate end (S1 allows 300 ms). Fix: the runtime schedules a step at the gate deadline.

## Test gaps
- **T1** At night, `check_s1` passes if the light comes at the moment of entry, and also passes a short night pass that lights. The judge therefore never enforces owner decision 5. Only the legacy night-visit test, with fixed times, catches a brain without the gate. Fix: inside the night window, a light before `t0 + gate` (with no grace or restart) is a failure, and a pass shorter than the gate must stay dark.
- **T2** The S3 exemption at `judge_invariants.py:252` covers any command within 3 s of an anchor. Narrow it to SET raises in the room of that entry.
- **T3** No tests for: the stuck-static guard / `static_trust`; the FP300 evidence policy; `outdoor_lux`; gate restart when the radar drops; `ERR` handling; the `A on` walk-in after a reconnect; PIR held high then radar rising; save/load failure.
- **T4** The judge config still has `tv_epp` in the living room. Shipped `house.yaml` has only `bar_epp`, so the one-sensor, tracking-only night on-evidence is not judged on the real layout.
- Known item: a restart during the night gate lights the room early (spec v7). Nothing worse found.

## Spec conformance confirmed
- Automation starts Off in the brain (`VolatileState.automation_enabled=False`) and in the actuator (XML default Off, `ERR <seq> OFF`, queue rejected on Off).
- Owner default is `dls`.
- Colour hold lasts until the next wake.
- `end_fade_raise`: `stay` or `1h`.
- 60 s night gate.
- State is saved at most once a minute, never in shadow.
- Walk-in uses the median of 2 or more samples.
- Optional outdoor lux.
- Own-light tables per room.
- S2 guard in the sender.
- Sender checks Automation and owner on every path, retries included.
- Actuator input validation and framing.

## Step-5 build list
1. **Adapter** (inside `dls-presence`): ESPHome API to `SensorEvent` using the `presence`/`pir`/`track`/lux entity names. The sensor-to-room map and zones live there. `SensorLostEvent` on API disconnect. Full state re-sent on connect.
2. **Link**: TCP client with `AUTH`; `WATCH`/`WATCH+` in chunks of 40 or fewer ids; `PING` every 10 s and `PONG` timeout; `SNAP` every 60 s; backoff 1/2/5/10/30 s. Parse `L`/`R`/`S`/`A` and stamp `reported_at`. A `<n>` gap triggers `SnapEvent(reconcile=False)`. The first SNAP of each session is `reconcile=True`. Honour `brain.snapshot_requested`. Add M4 and M5.
3. **Runtime**: step on every event plus a 1 s tick and gate deadlines. Use `from_state_file(..., restarted_at)` whenever the file exists. SIGTERM save. Exception guard. Drain alerts to Uptime Kuma.
4. **Shadow logger**: would-be log with light, kind, value, fade, P, transition and time; per-decision room/occupancy/target/actual; daylight estimate; Loki writer log `src=` (9.5). Fix M1 and M2 first.
5. **Old feed**: `OCC`/`PRESENCE` to DLS on 8730; health and arrival trigger on 8731.
6. **Hardware checks before shadow**: CHECK 1, 10 and 11 with the actuator loaded and Automation Off.
