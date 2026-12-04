# Presence night-path rewrite: design spec

Status: design only (no code), v3. Branch `night-rewrite-spec` from `dls2-core` b5deb13. Date 2026-12-04.

v3 applies the owner's rulings of 2026-12-04 (O1-O3). They override v2 wherever the two conflict.

- O1: the sensor's own presence output is the authority. If the sensor no longer sees a person, the room is vacant and the lights go off after the consumer's normal off delay. DLS does not second-guess the sensor with its own position logic.
- O2: a ghost target, or a static latch that holds a room, is a sensor tuning problem (Appendix A). DLS has no ghost handling and adds no timers or caps on top of the sensor.
- O3 (earlier rulings, still in force): for `xy` rooms only a PIR rise turns lights on, day and night; radar and static never turn a room on. No time caps. No timer drops a still person. No entry zones. No position-specific rules in DLS. Laundry is out of scope and stays as today until its own rework.

Scope: the room-occupancy decision for radar/PIR sensor rooms in both consumers:

- legacy `tools/dls-presence/dls_presence.py` (feeds DLS 1 over OCC lines today), and
- DLS 2 `tools/dls-brain/dls/occupancy.py` plus the ESPHome adapter `tools/dls-brain/dls2rt/adapter.py`.

This is a rewrite. It replaces the night stuck rule, the night trip latch and its 60 s restore hold, the night PIR gate, the night static reset, and DLS 2 `on_evidence` (`agree_window`, `night_gate`). The 2.0.1/2.0.2 patches (1546f7d, 5b97844) are not a base for this work. No rule here delays an on.

## 1. Requirements

| ID | Requirement (short) | Where met |
|----|---------------------|-----------|
| R1 | Lights on within about 2 s of a real person's first PIR rise, any hour. Nothing on the on-path waits. | 4.1, 4.5, J1, J2 |
| R2 | Radar ghosts must not turn an empty room on, and a ghost alone must not hold it. | On: PIR-only on (4.1), J3, J9. Hold: sensor tuning (Appendix A); the cost is stated in 6. |
| R3a | PIR turns lights on instantly, day and night. For `xy` rooms it is the only on path. | 4.1 |
| R3b | Radar, device static and device occupancy never turn a room on, at any hour. No entry zones. | 4.1, J3, J9 |
| R3c | No position-specific rule in DLS. | 3.1: the core takes no coordinates |
| R3d | Hold evidence counts only inside the room's current lit period. | 4.2, J3 |
| R4 | No timer drops a person sitting or lying still. | 4.2: DLS follows the sensor's presence output and adds no timer. J4, J5 |
| R6 | Every 2.0.1 and 2.0.2 review finding designed out, ruled, or moot. | 8 |
| R7 | Both consumers; DLS 2 `night_gate 60s` replaced. | 7, J15 |
| R8 | Works with today's sensors and grows with new ones. | 3.2, 5 |
| G1-G8 | Binding gap fixes from the brief check. | 5 (G1), 6 (G2), 3.2 (G3, G4), G5 moot (no entry zones), 7.2 (G6), 9 (G7), RESULT.md (G8) |

## 2. Evidence used

All numbers come from data read on 2026-12-04. Nothing was written on liesa.

### 2.1 Sources

- `greatroom-capture.csv` on liesa (`automation-pollers/dls-presence-data`), 2026-12-02 20:14 to 2026-12-04 08:04, 206,009 rows. Bar EPP the whole span; Bedroom EPP from 12-02 22:38.
- Loki `{job="dls2", stream="sensor"}` (`pir`, `presence`, `ld2450_target` rows).
- Live entity lists and settings, read over the ESPHome native API (no writes).
- The 2.0.1 review, the 2.0.1 fix result and the 2.0.2 Neon review (each job's RESULT/review file).
- `greatroom-fan.csv`, beside the capture CSV, from 2026-12-04 16:14 ET (Appendix A).

### 2.2 What each sensor has

| Sensor | Room | Device | On entity | Hold entities | Settings today |
|--------|------|--------|-----------|---------------|----------------|
| `bar_epp` | Great room (living_room / LivingRoom) | Everything Presence Pro (LD2450 + PIR), Ethernet | `motion` (PIR) | `occupancy`, `static_presence` | static range 8.5 m, `stuck_target_timeout` 3, `auto-clear_stuck_targets` off, exclusion zones empty |
| `bedroom_epp` | Master bedroom corner shelf; not yet mapped (Upstairs is assumed in house.yaml) | Everything Presence Pro, Wi-Fi | `motion` (PIR) | `occupancy`, `static_presence` | static range 6.0 m, static and occupancy timeouts 300 s, sustain sensitivity 9 |
| `laundry_ep1` | Laundry | Everything Presence One (SEN0609) | `pir` | `mmwave`, `occupancy` | out of scope |
| Aqara FP300 (future) | n/a | PIR + 60 GHz mmWave | PIR | presence | n/a |

Both EPPs also expose `target_N_x/_y/_active`, `tracking_presence`, `mmwave_presence`, zone and polygon entities. v3 does not use them in the core. x/y may still be logged to Loki and metrics as tuning evidence.

The TV-wall EPP no longer exists as a great-room sensor; it is the same device as `bedroom_epp` (moved 2026-12-02).

### 2.3 PIR is a reliable on signal

- Every observed entry by a person came with a PIR rise within seconds (for example 12-02 23:24 and 12-04 00:13 at night; many on 12-03 21:26-21:45).
- Since 12-02 20:14 there were 133 device `occupancy` episodes. 26 had no PIR rise at all; the longest of those lasted 12.7 min. With PIR-only on, none of the 26 can start a lit period.
- Bar ghost spot M1 (old aim: x -1.45..-0.85 m, y 0.80..1.35 m): 19 short births with no PIR, 10 at night, each 2-38 s. It is next to the cat perch beside the bar, so these are treated as cats. At 12-04 00:17 the owner was in the bedroom when M1 fired.
- Night PIR with no radar target (cat triggers): 12-03 23:40:22, 23:43:32, 12-04 01:36:43, 02:00:58, 02:01:26.

### 2.4 The 22.5 h great-room hold

- A stuck radar target at about x 1.5 m, y 2.4 m (spot M2, old aim; open floor, no seat) kept the great room occupied from 12-02 23:07 to 12-03 21:41.
- Device `occupancy` and `static_presence` latched True for about 8.5 h of that window.
- PIR rises in the window: about 23:24, 05:42-05:45, 07:21-07:45 and 21:26-21:52, all the owner being home. Zero PIR rises between 07:45 and 21:26.
- The 23:07:41 start had no PIR for 16 min. Under v3 it cannot light the room. The 23:24 PIR rise starts a lit period, and from then on the room stays lit while the sensor says present (section 6).

### 2.5 Still people the sensor misses

| Case | Longest no-target gap | Longest `occupancy` False gap |
|------|-----------------------|-------------------------------|
| Bedroom sleeper at about 4 m, night 12-02/03 | 55 min | 39 min |
| Bedroom sleeper, night 12-03/04 (after the 300 s timeout tuning) | 44 min | 26 min |
| Great-room evening sitter, 12-03 21:50-22:30 | 175 s | 110 s |

Under O1, when `occupancy` reads False and PIR is False, the room releases. These gaps are a sensor sensitivity and aim problem for the owner to tune (Appendix A). A seated, awake person re-fires PIR every few minutes (bar PIR at 22:01, 22:03, 22:04, 22:08, 22:10, 22:17, 22:19, 22:24 in that window), and a person who wakes up trips PIR.

Bedroom far end (4.5-6 m from the shelf): from the builder plan notes the master bath and walk-in closet doors are on the south side of the master bedroom. The exact wall is unconfirmed. v3 uses no positions, so this is context only.

## 3. Architecture

### 3.1 One shared core

A pure module `tools/dls-brain/dls/presence_core.py`. No I/O and no wall-clock reads: every call takes `now`. The liesa `dls-presence` folder already carries the `dls` package, so both consumers import the same file.

- Inputs (the only way state changes):
  - `on_binary(sensor, entity, value, t)` for the declared PIR and presence entities (value `True`, `False` or `None` for unknown);
  - `on_link(sensor, up, t)`;
  - `tick(t)` (housekeeping only; it never emits an on).
- Output per room: `RoomVerdict(occupied, reason)` with `reason` in `pir`, `presence`, `link_down`, `unknown`, `vacant`, plus an `edges` list (`on`, `release`) that the caller publishes at once.
- The core takes no coordinates and no target numbers.
- Both consumers keep their own transport, off delay, robot, arrival, wake and Home/Away logic.

### 3.2 Sensor classes (G3, G4, R8)

Declared in config and checked on every connect. Never inferred.

| Class | Sensors | Required entities | On path | Hold entities |
|-------|---------|-------------------|---------|---------------|
| `xy` | EPP (`bar_epp`, `bedroom_epp`) | PIR + presence entity | PIR rise only | PIR, presence entity |
| `nopos` | EP1 (`laundry_ep1`), future FP300 | PIR + presence entity | PIR rise; presence rise from clear (laundry excluded, see section 5) | PIR, presence entity |
| `nopos-nopir` | future presence-only sensor | presence entity | presence rise from clear (G4: lights on, ghost cost accepted) | presence entity |

The class name `xy` is kept for continuity. It now means "PIR-only on".

Presence entity for EPPs: `occupancy`, not `static_presence`. Reason: `occupancy` is the device's own combined room verdict with the owner-tunable occupancy timeout, and it is the entity the evidence in 2.3-2.5 was measured on. The entity is a per-sensor config value, so the owner can switch to `static_presence` without a code change.

Missing entities: if an `xy` device connects without its declared presence entity, it runs on PIR alone (on and hold) for that connection and raises `presence_capability_missing{sensor}` once per connect. If PIR is missing, the sensor cannot turn its room on; same alert. The core never falls back to `tracking_presence` or `mmwave_presence`, and a missing entity never adds a radar on path (R6 finding 7).

### 3.3 Config shape (house.yaml; legacy reads the same block)

```yaml
sensors:
  bar_epp:
    host: <bar_epp_ip>
    class: xy
    pir: motion
    presence: occupancy
  bedroom_epp:
    host: <bedroom_epp_ip>
    class: xy
    pir: motion
    presence: occupancy
  laundry_ep1:
    host: <laundry_ep1_ip>
    class: nopos
    pir: pir
    presence: mmwave
rooms:
  living_room:
    sensors: [bar_epp]
  laundry:
    sensors: [laundry_ep1]
  # upstairs (when bedroom_epp is mapped):
  #   sensors: [bedroom_epp]
```

The core has no tunable values. Off delays stay in the consumers (DLS 2 profile `off_delay` / `off_delay_night`; DLS 1 room settings).

### 3.4 Removed keys and mechanisms

The config loader rejects each key below with an error that names the key and says it was removed by this rewrite:

- house.yaml, pre-v1: `on_evidence` (`agree_window`, `night_gate`), `sensor_night.stuck`, `night_pir`, `evidence`, `static_trust`.
- house.yaml, v1: `entry_zones`, `day_on`, `probe`, `unconfirmed_max`, `still_max`, `mask_dwell`, `exit_grace_s`.
- house.yaml, v2: the whole top-level `presence:` block and each of its keys (`night`, `frame_ms`, `jump_max_m`, `pir_pair_s`, `confirm_travel_m`, `reacq_radius_m`, `handoff_s`, `moving_min_m`, `move_window_s`, `no_evidence_grace_s`, `position_missing_s`, `long_hold_alert`); per-sensor `static` and `targets`; per-room `presence.ghost_masks`.
- rooms.json: `night.stuckOnMin`, `restoreHoldSec`, `nightPir`.

Removed mechanisms (listed once here): tracks, trust and birth classes, frame pairing, slot handoff, still anchors, adoption, visit confirmation, moving-exit and exit-evidence close rules, the no-evidence grace, the long-hold alert, the cross-room handoff hook (C-3), ghost masks, entry zones, position_missing handling, the fresh-static rule, the `PROBE` / `STILL` phases.

## 4. Event rules

### 4.1 ON (R1, R3a, R3b)

An on-edge is emitted inside the input callback that caused it. Never deferred to a tick, a gate or an agreement window.

| # | Evidence | Rooms | Day | Night |
|---|----------|-------|-----|-------|
| ON-1 | PIR rising edge (False to True) | all | on | on |
| ON-2 | presence rising edge from clear | `nopos`, `nopos-nopir` only (laundry excluded) | on | on |

Never an on in an `xy` room, at any hour:

- device `occupancy`, `static_presence`, `tracking_presence` or `mmwave_presence` rising;
- any radar target;
- a link coming up, a reconnect, a restart, or initial states (even PIR True). The next real PIR rise turns the room on.

### 4.2 HOLD and RELEASE (R3d, R4)

A **lit period** starts at an on-edge and ends at the release edge.

| Rule | Condition | Result |
|------|-----------|--------|
| HOLD | inside a lit period, and PIR True or the presence entity True | room stays occupied; `reason` = `pir` or `presence` |
| RELEASE | inside a lit period, PIR False and the presence entity False | emit `release`; the core room is vacant |
| no hold outside | no lit period | PIR True alone does nothing until it rises; presence True does nothing (`xy`) |

- After `release` the consumer runs its normal off delay (DLS 2 `clearing` with `off_delay` / `off_delay_night`; DLS 1 off handling). A PIR rise during that delay is ON-1 and returns the room to occupied.
- A presence re-rise with no PIR after release does not turn the room on. The sensor said vacant; O3 forbids a non-PIR on.
- The core adds no timer. The only time values are the sensor's own timeouts (PIR motion timeout, device occupancy timeout) and the consumer's off delay.
- No time-of-day edge causes an on, a hold change or a release.

### 4.3 Link and data faults

| Fault | Rule |
|-------|------|
| link down while lit | the room stays occupied (`reason` = `link_down`). The consumers keep their existing fault timings: not released in under 3 min (`UNKNOWN_DEGRADED_SEC`), degraded-vacant after 2 h (`DEGRADED_VACANT_AFTER`). That is a dead-sensor fault path, not a stillness timer. |
| link down while vacant | no on possible from that sensor; `presence_sensor_down{sensor}` alert |
| link up / reconnect | initial states never make an edge. If the room was lit, hold and release resume from the new states. Connect-time static apply presses still run. |
| unknown / `missing_state` / None on PIR or presence | never an on. Inside a lit period it holds as `unknown` under the same consumer fault timings as a link drop. |
| DLS 2 restart | `state.py` persists each room's lit-period flag. After a restart a lit room resumes hold and release from fresh states; a vacant room needs a PIR rise. |

### 4.4 Future work (not built)

An open-concept presence group could later let one room's PIR or presence inform an adjacent room's release; v3 adds no hook for it.

### 4.5 Timing budget (R1)

| Step | Budget |
|------|--------|
| ESPHome push of the PIR binary (unthrottled) | about 0.1-0.3 s |
| core decision, in the callback | ≤ 0.05 s |
| publish: legacy OCC line (woken on the edge) / DLS 2 brain event | ≤ 0.5 s |
| EA-1 to Lutron command start | about 0.3-0.5 s |
| total, PIR rise to light starting to rise | **≤ 2 s** |

Legacy: the Poller evaluates on the ESPHome callback (set `_wake`), not on the next 0.5 s tick. The living profile `fade_in` (2 s) starts at the command.

## 5. Per-room summary (G1, G4)

| Room | Sensor (class) | On path, day and night | Hold | Notes |
|------|----------------|------------------------|------|-------|
| living_room / LivingRoom | `bar_epp` (xy) | PIR rise | PIR or `occupancy` | ghosts and latches are tuning (Appendix A) |
| upstairs (bedroom), once mapped | `bedroom_epp` (xy) | PIR rise | PIR or `occupancy` | sleeper gaps are tuning (2.5) |
| laundry | `laundry_ep1` (nopos) | unchanged by v3: today's rules stay (radar and PIR must agree, because the EP1 PIR is barely adjustable and sees into the hallway) | unchanged | out of scope until the laundry sensor rework |
| future FP300 room | FP300 (nopos) | PIR rise; presence rise | PIR or presence | |
| presence-only room | `nopos-nopir` | presence rise | presence | G4 |

Every room has an instant on path.

## 6. Accepted behaviour and failure modes

### 6.1 Accepted behaviour (the cost of O1/O2)

- A real PIR-started lit period followed by a ghost or a static latch keeps the room lit for as long as the sensor says present. At the old aim this was observed for up to 22.5 h (2.4): PIR rose only at about 23:24, 05:42-05:45, 07:21-07:45 and 21:26-21:52, none between 07:45 and 21:26, while device `occupancy` / `static_presence` latched True.
- A cat PIR rise while the presence entity is already latched True starts a lit period that lasts while the latch lasts.
- A ghost with no PIR-started lit period cannot light the room. The 12-02 23:07:41 start had no PIR for 16 min and stays dark.
- A still person the sensor stops seeing (presence False, PIR False) is released, then dark after the consumer off delay, until the next PIR rise.
- Both classes of failure are closed by sensor tuning, not by DLS (Appendix A).

### 6.2 Failure modes

| # | Failure | Behaviour | Light outcome | Test |
|---|---------|-----------|---------------|------|
| F1 | Link down while lit | holds as `link_down` | stays on within the existing degraded timings | J10 |
| F2 | Link down while vacant | no on from that sensor | dark; alert | J11 |
| F3 | Reconnect with a latched ghost, PIR False | no edge from initial states | no on | J9 |
| F4 | DLS 2 restart | lit flag persisted | a lit room stays lit; a vacant room stays dark | J16 |
| F5 | Cat PIR, no radar, presence False | ON-1, then release when PIR and presence are False | lit for PIR time + off delay | J7 |
| F6 | Ghost or static latch, no PIR | never an on | none | J3 |
| F7 | Ghost or latch after a real lit period | sensor says present | lit while present (6.1) | J8 |
| F8 | Person enters with no PIR rise | no on from radar or presence | dark until the first PIR rise; every observed entry had PIR | J3 |
| F9 | Still person the sensor misses | release when PIR and presence are both False | dark after the off delay until the next PIR rise; tuning (2.5) | J5 |
| F10 | Robot vacuum | unchanged consumer robot rules; robot evidence never feeds the core | as today | existing robot tests |
| F11 | DST change, midnight wrap | no time-of-day rule; consumers use monotonic time for delays | no change | J12 |
| F12 | `xy` device missing its presence entity or PIR | PIR-only, or no on; alert; never raw tracking | as stated in 3.2 | J11 |
| F13 | Unknown / None values | never an on; hold as `unknown` under consumer fault timings | as F1 | J10 |

## 7. Consumer changes

Both consumers call the one shared core with PIR and presence inputs.

### 7.1 Legacy dls-presence (feeds DLS 1)

Delete:

- `RoomTracker` night stuck path (`cfg.night`, `stuckOnMin`), `tripped_night`, `restore_since`, `RESTORE_HOLD_SEC`, `restoreHoldSec`;
- the `nightPir` gate (`night_pir`, `night_keys` in `readings`);
- the night static reset (`request_static_reset`, `_take_static_reset`, `static_pending`, the `_gate_logged` notices).

Keep:

- connect-time static apply presses (owner decision 2026-12-02: ranges live in ESPHome);
- the daytime unknown and robot handling.

`EsphomeWatcher` forwards the declared PIR and presence entities to `presence_core` in its callback. `Poller` publishes OCC from `RoomVerdict.occupied` and is woken on every edge. The `src` field becomes `pir`, `presence`, `link_down`, `unknown` or `vacant`. rooms.json gains per-sensor `class`, `pir` and `presence`.

### 7.2 DLS 2 brain (G6)

- `occupancy.py`:
  - delete `_entry_ready`, `night_gate_starts`, `next_deadline` (night gate), `_refresh_static_trust`, `_default_static_deadline`, the stuck/`uncertain` path for sensor rooms, and the `SensorReading.radar_at` / `pir_cleared_at` agreement bookkeeping;
  - `step_sensor_room` maps core edges: `on` → `people` on the same call; `release` → `clearing` (profile `off_delay` / `off_delay_night`); a PIR on-edge during `clearing` → `people`;
  - `room_has_presence` (restart re-read) uses the persisted lit flag plus fresh states (4.3).
- `config.py`: drop the pre-v1 keys listed in 3.4; add per-sensor `class`, `pir`, `presence`; reject every key in 3.4.
- `dls2rt/adapter.py`: delete `RadarTarget.sample`, `radar.moving`, the 1 s motion window and `reset_motion`; forward PIR and the presence entity to the core from `on_state`. Keep the `ld2450_target` Loki line as tuning evidence only.
- `state.py`: persist each room's lit-period flag.
- Arrival, wake, robot, Home/Away latch, overrides: unchanged.

## 8. Review findings (R6)

| # | Finding (source) | Disposition | Test |
|---|------------------|-------------|------|
| 1 | (0,0) / missing coordinates never set `seen`; tracking resets the night timer (2.0.1 blocker) | Moot: mechanism removed (no coordinates, no night timer). | n/a |
| 2 | Stationary target re-counts as motion at 07:00 (2.0.1 blocker) | Designed out: no time-of-day rule. | J3, J12 |
| 3 | One-tick ESP occupancy drop clears the trip (2.0.1 blocker) | Designed out: no trip latch. Rule: a False presence with PIR False releases; the device occupancy timeout is the debounce (O1). | J6 |
| 4 | Sitter marked vacant after 10 min (2.0.1 blocker) | Designed out: no stuck rule; hold while presence True. | J4 |
| 5 | Coordinate callbacks carry the other axis over (2.0.1; 2.0.2 #1) | Moot: mechanism removed. | n/a |
| 6 | Device-wide movement timer survives deactivation (2.0.1) | Moot: mechanism removed (adapter motion window deleted). | n/a |
| 7 | No-sensor devices fall back to raw tracking (2.0.1) | Rule 3.2: declared class; never `tracking_presence`; alert. | J11 |
| 8 | Tests inspect private state (2.0.1; 2.0.2 #10) | Rule 9.0. | all J |
| 9 | Ghost qualifies the 500 mm median threshold (2.0.2 #2) | Moot: mechanism removed (motion is not used). | n/a |
| 10 | Median bias; slow cadence never qualifies (2.0.2 #3) | Moot: mechanism removed. | n/a |
| 11 | `target_N_active` None ignored (2.0.2 #4) | Moot: mechanism removed (targets are not core input). | n/a |
| 12 | `esp False` never clears the trip; daytime deadlock (2.0.2 #5) | Designed out: no trip. | J6 |
| 13 | A returning person who sits within 40 s never restores (2.0.2 #6) | Designed out: on is instant on PIR; hold on presence. | J2, J4 |
| 14 | `nightPir:false` room deadlocks in stuck (2.0.2 #7) | Designed out: PIR never ignored; `nightPir` is a rejected key. | J14 |
| 15 | `readings()` resets `missing_positions` on every scrape (2.0.2 #8) | Rule: metrics are read-only views; the capability alert logs once per transition. | J11 |
| 16 | Tests missing the ghost span, sit-down, daytime return (2.0.2 #9) | Replay and synthetic cases. | J3, J4, J5, J8 |
| 17 | Static reset test calls private methods (2.0.2 #10) | Static reset removed; the connect-time apply press is asserted on the mock client. | J9 |
| 18 | 2.0.2 #11-#17: DLS 1 Lua Away/robot fade, DLS 2 writer audit | Out of scope; tracked separately. | n/a |

## 9. Judge tests

### 9.0 Rules for every test

- Drive only public inputs: the `presence_core` input API, legacy `EsphomeWatcher` state callbacks with a mock `APIClient`, and DLS 2 `adapter.on_state`.
- Assert only published outputs: legacy OCC lines on a recording transport via `Poller.tick()`; DLS 2 `OccupancyEvent`s and actuator light commands from the sim.
- Never read private fields. A hold reason is asserted through the published `src` / `reason`.
- Clocks are injected. "Within 2 s" means the first OCC=1 / `people` / light command is ≤ event + 2.0 s, and the core edge is ≤ event + 0.5 s.
- Each test runs against both consumers through one parametrized fixture.

Replay fixtures: trimmed, secret-free extracts of `greatroom-capture.csv` (12-02 20:14 to 12-04 08:04), PIR and presence entities only. Commit them under `tools/dls-brain/tests/judge/fixtures/`. Where finer timing matters, use Loki rows.

| # | Name | Scenario | Expected |
|---|------|----------|----------|
| J1 | `night_pir_on_2s` | 02:00, living vacant and dark, bar PIR rises | core on ≤ 0.5 s; light command ≤ 2 s (R1, G7) |
| J2 | `day_pir_on_2s` | 15:00, same, then the person sits and `occupancy` stays True | on ≤ 0.5 s; `reason` `pir`, then `presence` |
| J3 | `radar_static_never_on` | vacant room at each hour 00:00-23:00: `occupancy`, `static_presence`, `tracking_presence` rise with no PIR; replay 12-02 23:00 → 23:24 (ghost, no PIR); replay of a latched-static night with no PIR | no on at any hour; in the 23:00 replay the first on is the 23:24 PIR rise |
| J4 | `napper_presence_holds_hours` | 14:00 PIR on; person lies down; `occupancy` True for 3 h, no PIR | occupied the whole 3 h, `reason` `presence` |
| J5 | `bedroom_replay_follows_sensor` | bedroom replay 12-02 22:38 → 12-03 07:30 and 12-03 22:40 → 12-04 08:04 | occupied while PIR or `occupancy` is True; at each span where both read False (gaps up to 39 min and 26 min) the room releases, then turns on at the next PIR rise. This is the expected O1 result, not a failure. |
| J6 | `release_when_both_false` | lit room; PIR False, then `occupancy` False; separately a one-sample `occupancy` False with PIR False | release at the instant both are False; consumer off delay then runs; a PIR rise in the delay returns to occupied |
| J7 | `pir_only_cat_burst` | replay 12-03 23:30 → 12-04 02:10 (PIR at 23:40, 23:43, 01:36, 02:00, 02:01, presence False) | each on ≤ 0.5 s; each releases when PIR falls, then off after the consumer off delay |
| J8 | `ghost_after_real_period_stays_lit` | bar replay 12-02 23:00 → 12-03 21:45 | dark until the 23:24 PIR rise; then lit while PIR or `occupancy` is True (documented accepted behaviour, 6.1); release only when both are False |
| J9 | `reconnect_latched_ghost_no_on` | vacant; reconnect delivers `occupancy` True, `static_presence` True, PIR False | no on; the connect-time static apply press is seen on the mock client |
| J10 | `link_drop_while_lit` | lit room; link drops for 10 min; separately `occupancy` goes unknown | stays occupied (`link_down` / `unknown`); consumer degraded timings as today; on link up, release only if both are False |
| J11 | `link_down_vacant_and_missing_entity` | link down at night, vacant; an EPP connects without `occupancy`; scrape metrics 100 times | no on; `presence_sensor_down` alert; PIR-only on and hold with one `presence_capability_missing` log line; `tracking_presence` never holds |
| J12 | `dst_and_midnight` | a lit room across a DST fall-back and 23:59 → 00:00; vacant room with a latched `occupancy` across 06:59 → 07:01 and 22:59 → 23:01 | no edge at any of these times |
| J13 | `laundry_unchanged` | laundry inputs: a hallway PIR rise with no radar; radar and PIR together; both clearing | identical outputs to the current build for the same inputs (golden comparison); the v3 PIR-only rule is not applied to laundry |
| J14 | `removed_keys_rejected` | a config carrying each key in 3.4, one at a time | the loader fails with an error naming the key |
| J15 | `dls1_dls2_parity` | the full 12-02 20:14 → 12-04 08:04 replay through both consumers | identical on/release edge sequences per room |
| J16 | `dls2_restart_keeps_lit` | DLS 2 restarts while living is lit with `occupancy` True; a second case while vacant with `occupancy` True | case 1 stays occupied; case 2 stays vacant |

## 10. Rollout (not part of the implementation task)

- Build the core and the judge tests first.
- Wire DLS 2 in shadow mode for two nights: log old and new occupancy and each hold reason to Loki.
- Then wire legacy.
- Deploy only through the Portainer stack path, after the owner says go.
- The bedroom joins as a sensor room only when the owner maps `bedroom_epp` to Upstairs. Until then J5 runs on the fixture.

## 11. Owner questions

Open: none.

Answered:

- 2026-12-04: people enter from anywhere (no entry zones); PIR is required to turn an `xy` room on; no time caps on still people.
- 2026-12-04: M1 is next to the cat perch beside the bar (treated as cats); M2 is open floor with no seat.
- 2026-12-04: bedroom far end is the bath and closet doors south of the master (from the builder plan; wall unconfirmed; not used by v3).
- 2026-12-04: laundry is out of scope until its own rework.
- 2026-12-04 (O1, O2): the three "could not close without a timer" risks from v2 (unseen exit after going still, ghost gaining standing from a real period, static latch starting during a real period). The sensor's presence output is the authority, and ghosts and latches are sensor tuning. No DLS timer or cap.

## Appendix A. Sensor tuning (owner-controlled, not DLS)

These are levers, not decisions. Each needs the owner's approval. DLS follows whatever the sensor reports.

| Lever | Today | Addresses |
|-------|-------|-----------|
| `stuck_target_timeout` (bar EPP) | 3 | stuck ghost targets |
| `auto-clear_stuck_targets` (bar EPP) | off | stuck ghost targets |
| Firmware exclusion zones | exist, empty | fixed ghost spots (M1, M2) |
| Static range | bar 8.5 m, bedroom 6.0 m | far-range ghosts; far sleeper |
| Static / occupancy timeouts and sustain sensitivity | bedroom 300 s, sustain 9 | latch length; sleeper gaps |
| Physical aim | bar unit on a flexible cable, re-aimed 2026-12-04 16:04 ET | all bar positions (M1, M2 measured at the old aim) |
| Great Room Haiku ceiling fan | unconfirmed suspect for the 22.5 h ghost | `greatroom-fan.csv` beside the capture CSV from 2026-12-04 16:14 ET allows comparison with the next ghost |

- The thermostat blower is ruled out: it was on only 27% of the 22.5 h window, in 43 cycles.
- The bedroom sleeper was invisible to the static radar for up to 55 min no-target / 39 min `occupancy` False at about 4 m (night 12-02/03), and 44 / 26 min the next night. This is a sensitivity and aim problem. The owner will tune it; DLS follows the sensor.
