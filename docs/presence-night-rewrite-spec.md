# Presence night-path rewrite: design spec

Status: design only (no code), v2. Branch `night-rewrite-spec` from `dls2-core` b5deb13. Date 2026-12-04.

v2 applies the owner's rulings of 2026-12-04 (D1-D7, summarised in the list below). Where v1 text conflicted with them, it was replaced.

- D1: no timer ever drops a person who is sitting or lying still. The only timeout is a short no-evidence grace.
- D2: device `static_presence` / `occupancy` is hold evidence again, for both EPPs. Radar and static never turn lights on. For `xy` rooms, only a PIR rise turns lights on, day and night.
- D3: entry zones are deleted. People walk in from anywhere. Radar births never turn a room on.
- D4: radar and static holds belong to a visit that a PIR rise started. A visit closes on positive exit evidence, never because time passed.
- D5: position-specific masks are not core logic. Masks are optional per-room config, default empty.
- D6, D7: new evidence (section 2.5).

Scope: the room-occupancy decision for radar/PIR sensor rooms in both consumers:

- legacy `tools/dls-presence/dls_presence.py` (feeds DLS 1 over OCC lines today), and
- DLS 2 `tools/dls-brain/dls/occupancy.py` plus the ESPHome adapter `tools/dls-brain/dls2rt/adapter.py`.

This is a rewrite. It replaces the night stuck rule, the night trip latch and its 60 s restore hold, the night PIR gate, the night static reset, and DLS 2 `on_evidence` (`agree_window`, `night_gate`). The 2.0.1/2.0.2 patches (1546f7d, 5b97844) are not a base for this work. The withdrawn restore-rule choice (60 s motion vs sustained occupancy) is not part of this design, and no rule here delays an on.

## 1. Requirements this spec must meet

| ID | Requirement (short) | Where met |
|----|---------------------|-----------|
| R1 | Lights on within about 2 s of a real person's first PIR rise, any hour. Nothing on the on-path waits. | 4.1, 4.7, tests J1, J3, J4, J5 |
| R2 | Radar ghosts must not turn an empty room on, and a ghost alone must not hold it. | 4.3, 4.6, 6, tests J10-J16 |
| R3a | PIR turns lights on instantly (day and night). For `xy` rooms it is the only on path. | 4.1 |
| R3b | Radar births and device static / occupancy never turn lights on, at any hour. There are no entry zones. | 4.1, tests J2, J27 |
| R3c | Ghost masks are optional per-room config, default empty. No position-specific rule is core logic. | 4.2, 5, test J14 |
| R3d | Radar and static evidence only hold, and only inside a visit that a PIR rise started. | 4.3, tests J13, J22 |
| R3e | A ghost alone never holds. A ghost that gets through costs lit time in an empty room, never a person in the dark. Every such path has a stated bound. | 4.6 |
| R4 | No timer ever drops a person sitting or lying still. The only timeout is the no-evidence grace, which runs only when there is no evidence of any kind. | 4.3, 4.4, tests J6, J7, J28 |
| R6 | Every 2.0.1 and 2.0.2 review finding designed out or given a rule and a test. | 8 |
| R7 | Both consumers; DLS 2 `night_gate 60s` replaced. | 7 |
| R8 | Works with today's sensors and grows with new ones. | 3, 5 |
| G1-G8 | Binding gap fixes from the brief check. | 4.1 (G1), 4.6 (G2), 3.3 (G3, G4), 4.2 (G5, now moot: no entry zones), 7.2 (G6), 9 (G7), RESULT.md (G8) |

## 2. Evidence used

All numbers below come from data read on 2026-12-04. Nothing was written on liesa.

### 2.1 Sources

- `greatroom-capture.csv` on liesa (`automation-pollers/dls-presence-data`), 2026-12-02 20:14 to 2026-12-04 08:04, 206,009 rows. Bar EPP (`bar`) the whole span; Bedroom EPP (`bedroom`) from 12-02 22:38; the old TV-wall EPP (`tv`) only 12-02 20:14-22:24, before it moved. Numeric target values are throttled to one row per entity per second; binary entities are unthrottled.
- Loki `{job="dls2", stream="sensor"}`: about 49,000 lines per hour. It carries paired `ld2450_target` rows (`x_m`, `y_m`, `speed`) for `bar_epp` and `bedroom_epp`, plus `pir`, `track`, `presence`, `radar_without_pir`. Inactive slots log `x_m=0.0 y_m=0.0`.
- Live entity lists and current settings, read over the ESPHome native API (list and read only, no writes).
- Code at b5deb13; the 2.0.1 review (`C:\src\jobs\epp-review\RESULT.md`), the 2.0.1 fix result (`c4-wip\epp-night-leak\RESULT.md`), and the 2.0.2 Neon review (`C:\src\jobs\neon-review-1204\neon-review.txt`); shared memory notes on the bar ghost and the bedroom move.
- `greatroom-fan.csv`, beside the capture CSV (section 2.5). It starts 2026-12-04 16:14 ET, so it covers none of the data above.

### 2.2 What each sensor really has (live entity lists)

| Sensor | Room today | Device | Instant-on capable entities | Position data | Other |
|--------|-----------|--------|-----------------------------|---------------|-------|
| `bar_epp` | Great room (living_room / LivingRoom), aimed at the living room | Everything Presence Pro (LD2450 + PIR), Ethernet | `motion` (PIR) | `target_{1..3}_x/_y/_active/_speed/_distance/_angle/_resolution` (mm) | `occupancy`, `static_presence`, `tracking_presence`, `mmwave_presence`, `zone_{1..4}_*`, `entry_{1,2}_*`, `exclusion_zone_{1,2}_target_count`, `entry_exit_event`, `polygon_*` text entities (all polygons empty today), `stuck_target_timeout` 3, `auto-clear_stuck_targets` off, static range 8.5 m |
| `bedroom_epp` | Master bedroom corner shelf. Not mapped to a sensor room yet (Upstairs is an assumed room in house.yaml) | Everything Presence Pro, Wi-Fi | `motion` (PIR) | same as bar | static range 6.0 m, static and occupancy timeouts 300 s, sustain sensitivity 9 |
| TV-wall EPP | No longer exists as a great-room sensor. It is the same device as `bedroom_epp` (moved 2026-12-02). The great room has only `bar_epp`. | | | | |
| `laundry_ep1` | Laundry | Everything Presence One with DFRobot SEN0609 (C4001) | `pir` | none. Only `mmwave_target_count`, `mmwave_target_distance`, `mmwave_target_speed`, `mmwave_target_energy` | `mmwave`, `occupancy` |
| Aqara FP300 (future) | n/a | PIR + 60 GHz mmWave, Zigbee/Thread | PIR | none (distance bands only, no x/y zones) | presence, lux |

Firmware note: the EPP firmware has its own polygon zones and an `entry_exit_event`. This design does not depend on them, because they are empty today and their timing is not documented. The service reads raw `target_N_x/y` itself. The optional masks (4.2) live in the repo, are versioned, and are tested. Section 10 lists the firmware zones as an optional later step.

Mounting note: the bar EPP sits on a flexible cable, so its aim and tilt drift. It was re-aimed on 2026-12-04 16:04 ET. All bar coordinates in 2.3 and 2.5 were measured at the old aim.

### 2.3 Where targets first appear (12-02 to 12-04, old aim)

A "birth" is a `target_N_active` rising edge; its position is the first non-zero x/y pair within 3 s. "PIR" means a PIR rise within plus or minus 5 s. Night is 23:00-07:00. Coordinates are in metres in the sensor frame (x left/right, y out from the sensor).

**Bar EPP, 104 births.**

- PIR-confirmed births (people) cluster in two places:
  - in front of the bar: x -0.5..0.5, y 0.6..2.3. Examples: (0.51, 1.10), (0.09, 0.65), (0.14, 2.03), (-0.37, 1.71) at night 12-04 00:13, and many on 12-03 21:26-21:45;
  - the far side: y 3.6..5.9, x -2.2..-0.4. Examples: (-2.15, 4.06) at night 12-02 23:24, (-0.83, 3.73), (-0.46, 3.70), (-0.61, 3.68), (-0.76, 5.88).
- Ghost spot M1, x -1.45..-0.85, y 0.80..1.35: 19 births with no PIR, 10 of them at night (23:39, 23:47, 00:01, 00:20, 01:09, 04:10, 06:20, 06:42, 23:13, 23:18, 00:17, 00:21, 04:57, 04:59, 05:21, 06:35). Each lived 2-38 s. At 12-04 00:17 the person was in the bedroom (bedroom PIR birth at 00:17:14), so the bar birth at 00:17:05 was not that person. It could be a cat or a radar artifact. Section 11 asks the owner.
- Ghost spot M2, x 0.85..2.0, y 1.6..2.7: one target born at (1.74, 2.30) at 12-02 23:07:41 with no PIR. It stayed active for 29,964 s (8.3 h) until morning, wandered x 0.86..1.96, and made 8 single-sample jumps of 500 mm or more at night (max 774 mm in the 12-03 analysis). Another birth followed at (1.49, 2.56) at 07:28.
- Night PIR with no radar target at all: 12-03 23:40:22, 23:43:32, 12-04 01:36:43, 02:00:58, 02:01:26 (00:11:58 was followed by a real track at 00:13). This is the "PIR-only cat trigger" that made v1.6.5 ignore the EPP PIR at night.

M1 and M2 are evidence only. They were measured at the old aim and are not in the default config (4.2).

**Bedroom EPP, 154 births.**

- PIR-confirmed births at the door side: x -2.4..-1.5, y 3.2..3.8: (-1.59, 3.50), (-2.04, 3.44), (-2.31, 3.22), (-1.96, 3.73), (-1.77, 3.46), (-1.62, 3.52).
- PIR-confirmed births at the far end: x 0.2..2.2, y 4.5..6.0 (many, 23:00-23:45 both nights). This is either a second doorway (bathroom or closet) or just the edge of radar range. Owner check, section 11.
- The bed: x 1.6..3.5, y 2.2..3.9, about 4 m from the sensor. There are 60+ births here each night with no PIR, every few minutes from about 23:50 to 07:56. This is the sleeper being re-found, not a ghost. A memory note from 12-03 says the sensor saw the sleeping owner only 21% of the night at about 4 m.
- Possible ghost near the sensor, x 0.3..2.2, y 0.3..1.4: 6 short births with no PIR (12-02 22:40-23:16, 12-03 22:54, 23:06). This is weak data and is not used.

### 2.4 How long a real still person is invisible (key for R4)

Below, "no-target gap" means no target slot was active, and "occupancy False gap" means the device `occupancy` entity read False.

| Case | Longest no-target gap | Longest `occupancy` False gap |
|------|-----------------------|-------------------------------|
| Bedroom sleeper, night 12-02/03, 00:20-07:00 | 3,293 s (55 min) | 2,358 s (39 min) |
| Bedroom sleeper, night 12-03/04 (after the 300 s timeout tuning) | 2,654 s (44 min) | 1,576 s (26 min) |
| Great-room evening sitter, 12-03 21:50-22:30 | 175 s | 110 s |

Conclusion: both mmWave paths miss a still person for long periods. The radar does not miss a *walking* person, and every observed night entry made a PIR rise within seconds. So the design must:

- turn on from PIR only (D2);
- hold a confirmed visit through long invisible periods on lineage (a still anchor with no expiry), not on a timer (D1);
- use device `static_presence` / `occupancy` as extra hold evidence, but only inside a PIR-started visit, because the same entities latch True for a ghost (2.5).

During the evening sitter window (12-03 21:58-22:24) the bar PIR fired at 22:01, 22:03, 22:04, 22:08, 22:10, 22:17, 22:19 and 22:24. A seated, awake person still re-fires PIR every few minutes. A person who wakes up trips PIR (owner, D2).

### 2.5 The 22.5 h great-room hold (D6, D7)

- A stuck radar target at about x 1.5 m, y 2.4 m (the M2 area, old aim) kept the great room occupied from 12-02 23:07 to 12-03 21:41, about 22.5 h. The cause is unknown. Nothing physical is at that spot. Only cats were home for most of it.
- Device `occupancy` and `static_presence` also latched True for about 8.5 h of that window.
- PIR rises in the window: about 23:24, 05:42-05:45, 07:21-07:45 and 21:26-21:52, all the owner being home. There were zero PIR rises between 07:45 and 21:26 (13.7 h).
- Since 12-02 20:14 there were 133 device `occupancy` episodes. 26 had no PIR rise at all. The longest of those 26 lasted 12.7 min.
- Thermostat blower: on for only 27% of the window, in 43 cycles. It is not the cause.
- Ceiling fan: a hypothesis only, not confirmed. The Great Room Haiku fan sits roughly mid-room, near the target position as judged from photos. Control4 event logging does not record this fan. A standalone logger now writes `greatroom-fan.csv` beside the capture CSV (`is_on`, `speed`; a row on every change plus a 5 min heartbeat) from 2026-12-04 16:14 ET, so the next ghost can be compared with the fan.
- Possible later input: `fan_running` (not built, not required), as an optional gate for a ghost mask (4.2).

What this shows for the design:

- A ghost can live for many hours and the device static entities can latch with it. Neither may turn on or hold an empty room by itself.
- The no-PIR gap of 13.7 h is the longest observed time with no PIR in a lived-in day. It is the honest yardstick for risk (a) in 4.6.

## 3. Architecture

### 3.1 One shared core

Write the decision once, as a pure module `tools/dls-brain/dls/presence_core.py`. It has no I/O and no wall-clock reads: every call takes `now`. The liesa `dls-presence` folder already carries the `dls` package beside `dls_presence.py`, so both consumers import the same file.

- Input API (the only way state changes):
  - `on_binary(sensor, entity, value, t)` for PIR, `occupancy`, `static_presence`, `mmwave`, and `target_N_active`;
  - `on_number(sensor, entity, value, unit, t)` for `target_N_x/y/speed` and EP1 distance;
  - `on_link(sensor, up, t)`;
  - `on_handoff(room_from, room_to, t)`: reserved hook for a future presence group (4.4 C-3). Not built; calling it is a no-op until it is.
  - `tick(t)`.
- Output per room: `RoomVerdict(occupied: bool, phase, reason)` plus an `edges` list (`on`, `release`) that the caller publishes at once.
- Both consumers keep their own transport, robot, arrival, wake and Home/Away logic. Only the people-occupancy decision for sensor rooms moves into the core.

### 3.2 Room phases (core-internal)

A **visit** is the unit of occupancy. A PIR rise in a vacant room opens it (plus the nopos presence edge, 4.1 ON-2). A visit is **confirmed** once it holds a trusted track (4.0).

| Phase | Meaning | Published |
|-------|---------|-----------|
| `VACANT` | no open visit | legacy OCC 0; DLS 2 `vacant` (after its own clearing) |
| `PROBE` | open visit, not confirmed (for example PIR only, or a nopos visit) | OCC 1 / `people` |
| `OCCUPIED` | confirmed visit; a live trusted track or PIR True | OCC 1 / `people` |
| `STILL` | confirmed visit; no live trusted track; held by still anchors or fresh static | OCC 1 / `people` (never `uncertain`, never dims) |

The consumer adds its own off delay after `release`: DLS 1 Lua for legacy; DLS 2 `clearing` with the profile `off_delay` / `off_delay_night` (living 3 m at night). Any PIR rise during the consumer's clearing returns the room to occupied at once.

### 3.3 Sensor capability classes (G3, G4, R8)

Capability is declared in config and checked on every connect. It is never inferred from "some matching entity exists".

| Class | Sensors | Required entities | Instant-on path |
|-------|---------|-------------------|-----------------|
| `xy` | EPP (`bar_epp`, `bedroom_epp`), future EPP/LD2450 | PIR + `target_N_active` + both `target_N_x` and `target_N_y` for at least slot 1 | PIR rise only (day and night) |
| `nopos` | EP1 (`laundry_ep1`), future FP300 | PIR + one presence binary (`mmwave` or presence) | PIR rise; presence rising edge from clear, as `PROBE` (unchanged, pending owner Q4) |
| `nopos-nopir` | any future presence-only sensor with no PIR and no x/y | presence binary | presence rising edge from clear turns on as `PROBE` (G4 safe outcome: lights on, ghost cost accepted, never dark) |

If an `xy` device connects without a complete x/y pair for any slot, it runs as `nopos` for that connection. It raises the `position_capability_missing` alert and metric and logs once per connect. It never falls back to raw `tracking_presence` as on or hold evidence (R6 finding 7).

### 3.4 Config shape (house.yaml; legacy reads the same block)

```yaml
presence:
  night: { from: "23:00", to: "07:00" }   # consumers only (off_delay_night, dim levels); the core has no day/night rule
  frame_ms: 100              # x/y pairing window per target update frame
  jump_max_m: 1.2            # larger single-update move = track ends, new birth
  pir_pair_s: 3              # birth within +-3 s of a room PIR rise is PIR-paired (trusted)
  confirm_travel_m: 1.5      # net travel from birth that lets a PIR rise adopt an untrusted track
  reacq_radius_m: 1.0        # handoff distance; anchor adoption distance
  handoff_s: 5               # slot swap: a new birth inherits trust from a trusted track that ended this recently nearby
  moving_min_m: 0.3          # displacement over the last move_window_s that marks a track end as "moving"
  move_window_s: 1.0         # measurement window for moving_min_m (not a hold)
  no_evidence_grace_s: 120   # the only hold timeout; runs only while there is no evidence of any kind
  position_missing_s: 30     # tracking True but no valid pair for this long = position_missing
  long_hold_alert: 2h        # alert only (4.6); never changes a light
sensors:
  bar_epp:
    host: <bar_epp_ip>
    class: xy
    pir: motion
    static: [static_presence, occupancy]   # hold evidence inside a PIR-started visit only (4.3)
    targets: { slots: 3, unit: mm }        # target_{n}_x / _y / _active
  bedroom_epp:
    host: <bedroom_epp_ip>
    class: xy
    pir: motion
    static: [static_presence, occupancy]
    targets: { slots: 3, unit: mm }
  laundry_ep1:
    host: <laundry_ep1_ip>
    class: nopos
    pir: pir
    presence: mmwave
rooms:
  living_room:
    sensors: [bar_epp]
    presence:
      ghost_masks: {}        # optional, default empty: { <sensor>: { <name>: [[x, y], ...] } } (4.2)
  laundry:
    sensors: [laundry_ep1]
  # upstairs (when bedroom_epp is mapped; today an assumed room):
  #   sensors: [bedroom_epp]
```

Removed keys. The config loader rejects every key below with a clear error, so an old config cannot silently bring back a removed rule:

- house.yaml, pre-v1: `on_evidence` (`agree_window`, `night_gate`), `sensor_night.stuck`, `night_pir: ignore`, `evidence: [track]`, `static_trust`.
- house.yaml, v1 of this spec (removed by D1, D3, D5): `entry_zones`, `day_on`, `probe`, `unconfirmed_max`, `still_max`, `mask_dwell`, `exit_grace_s`.
- rooms.json: `night.stuckOnMin`, `restoreHoldSec`, `nightPir`.

Removed mechanisms (v1 rules that no longer exist, listed here once so the rest of the document does not repeat them): the `still_max` STILL hold and anchor expiry; the stationary-track cap (MAD revocation); the `unconfirmed_max` cap; the night `mask_dwell` revocation; the `probe` timers; entry zones, the `ENTRY` birth class and the entry-zone exit candidate; ON-8 (`night_walk_on`); the no-PIR still re-find.

Value sources:

- `confirm_travel_m` 1.5 sits above the bar ghost's observed drift span of 1.11 m (x 0.86..1.96). That span was measured at the old aim; drift span does not depend on aim, but the owner should re-check it after the next ghost.
- `jump_max_m` 1.2 sits above the ghost's largest single jump of 0.774 m. At walking speed (about 1.4 m/s) and the EPP 0.3 s update rate, a person moves about 0.4 m per update.
- `moving_min_m` 0.3 over 1.0 s is about a fifth of walking speed. A seated person's jitter is below 0.10 m.
- `no_evidence_grace_s` 120 equals the v1 night PIR-only hold, which the observed cat bursts (2.3) were designed against.

## 4. Event rules

### 4.0 Tracks (xy sensors)

The core builds tracks from raw slot data. Everything is per track; nothing is device-wide.

1. **Frame pairing.** A sample is `(slot, x, y, t)` built from the `target_N_x` and `target_N_y` updates that arrive within `frame_ms` (100 ms) of each other.
   - If only one axis arrives in a frame, the other axis is taken from the same slot's last sample, and only if that sample belongs to the *same live track* and is not older than 1 s.
   - An axis value is never carried across a deactivation, a (0,0) or a reconnect.
   - Unpaired or stale data is dropped and counted in `presence_samples_dropped_total{reason}`.
   - Radar is not on the on-path, so this pairing never delays a light.
2. **No-target sentinels.** The track ends at the time of the event when any of these happens:
   - `target_N_active` goes False;
   - `target_N_active` becomes unknown (`missing_state` / None);
   - the paired sample is (0,0);
   - either axis becomes None or NaN;
   - the device link drops.

   None of these ever creates a sample.
3. **Birth.** A valid sample on a slot with no live track starts a track. A sample more than `jump_max_m` from the previous sample of the same slot ends the old track and births a new one at the new position. Birth fields: `birth_t`, `birth_pos`, `in_mask`, `trust`.
4. **Mask flag at birth.** `in_mask` is True only if the room has an optional ghost mask (4.2) for this sensor and the birth point is inside it. With the default config it is always False.
5. **Trust at birth.** The first rule that matches decides. A birth with `in_mask` True is never trusted.
   1. *handoff*: within `reacq_radius_m` of the last position of a trusted track (same room) that ended within `handoff_s` → inherits that trust;
   2. *PIR-paired*: a room PIR rise within `pir_pair_s` of `birth_t` (either side) → trusted. A birth up to 3 s before the rise becomes trusted when the rise arrives. A paired birth within `reacq_radius_m` of a still anchor consumes that anchor;
   3. otherwise → untrusted. Untrusted tracks never turn a room on and never hold it. A birth near a still anchor with no PIR rise is untrusted (there is no no-PIR re-find).
6. **Adoption at a PIR rise.** On each room PIR rise, a live untrusted track (not `in_mask`) becomes trusted if either holds:
   - its net distance from `birth_pos` is at least `confirm_travel_m` (a walking person whose birth missed the pairing window); or
   - its current position is within `reacq_radius_m` of a still anchor of the open visit (a sleeper or sitter who wakes and moves). This consumes that anchor.
7. **Confirmation.** A visit is confirmed as soon as it holds a trusted track (by pairing, handoff or adoption). Confirmation is never revoked.
8. **Loss of a trusted track** (it ends without a handoff). Classify the end:
   - *moving*: displacement over the track's last `move_window_s` of samples is at least `moving_min_m` → exit evidence (4.4 C-1);
   - *still*: otherwise → a *still anchor* `{pos, t}` is added to the visit. **An anchor has no expiry.**
   - A track that ends because the link dropped is treated as *still*.

There is no revocation of a trusted track. No stationary cap, no unconfirmed cap and no mask dwell (removed, 3.4).

### 4.1 ON rules (instant; R1, R3a, R3b, G1, G6)

An on-edge is emitted inside the input callback that caused it. It is never deferred to a tick, a gate or an agreement window.

| # | Evidence | Day | Night | Resulting phase |
|---|----------|-----|-------|-----------------|
| ON-1 | PIR rising edge, any room sensor | on | on | `PROBE`; `OCCUPIED` if a birth pairs with it |
| ON-2 | nopos presence rising edge from clear (EP1 `mmwave`, FP300 presence) | on | on | `PROBE` (unchanged from v1, pending owner Q4) |
| ON-3 | sensor link comes up already reporting PIR True | on | on | `PROBE` |

Never an on, at any hour, in an `xy` room:

- any radar birth, wherever it is (D3: there are no entry zones);
- a handoff or an adoption (the room is already on, or there is no visit);
- device `static_presence`, `occupancy`, `tracking_presence` or `mmwave_presence` rising;
- a link coming up with a live target.

Why PIR only: owner ruling 2026-12-04. A person who wakes up or walks in trips PIR. Every observed night entry came with a PIR rise (12-02 23:24, 12-04 00:13). Section 6 F9 states the residual risk.

Day vs night per room (G1). Every listed path is instant.

| Room | Day on paths | Night on paths | Why |
|------|-------------|----------------|-----|
| living_room (`bar_epp`) | ON-1, ON-3 | ON-1, ON-3 | PIR only (D2). |
| upstairs / bedroom (`bedroom_epp`, once mapped) | ON-1, ON-3 | ON-1, ON-3 | PIR only (D2). Bed births are re-finds that never turn on. |
| laundry (`laundry_ep1`) | ON-1, ON-2, ON-3 | ON-1, ON-2, ON-3 | No x/y. The PIR-only rule is for `xy` rooms. The presence edge stays as an on path until the owner decides (Q4). |
| future FP300 rooms | ON-1, ON-2, ON-3 | ON-1, ON-2, ON-3 | same as laundry |
| future presence-only sensor | ON-2 | ON-2 | G4: lights on, ghost cost accepted, never dark |

DLS 2 (G6): `_entry_ready`, `agree_window`, `night_gate`, `night_gate_starts`, `next_deadline` (night gate) and the radar/PIR agreement are deleted. `step_sensor_room` turns a core on-edge into `vacant/robot → people` on the same call. The robot and arrival rules stay as they are.

### 4.2 Ghost masks: optional (R3c, G5, D5)

- Masks are optional per-room config, default empty. The core logic never depends on a position.
- Why: the bar sensor sits on a flexible cable and its aim drifts; it was re-aimed 2026-12-04 16:04 ET. A fixed polygon would silently move against the room. M1 and M2 (2.3) stay as evidence only.
- What a mask does, when configured: a birth inside it is never trusted (no pairing, no handoff, no adoption).
- What a mask never does: block a PIR on; touch a live trusted track or a still anchor. So a mask can never drop a person who is already in the visit.
- Optional later gate (not built, not required): `fan_running` from the great-room fan log (2.5). If the next ghost follows the fan, a mask could apply only while the fan runs.

### 4.3 HOLD rules (R3d, R4, D1, D2)

**Fresh static rule.** Device `static_presence` / `occupancy` (xy) or presence (nopos) counts for a visit only after it has read False at least once at or after the moment the visit opened. A latch that was already True when the visit opened is ignored until it drops once. The flag resets on reconnect. Static with no open visit is never evidence.

A room stays on while its open visit has **any** of these:

| # | Hold reason | Applies to | Ends when |
|---|-------------|-----------|-----------|
| H-1 | a room PIR reads True | any visit | PIR False (EPP motion timeout 10 s) |
| H-2 | a live trusted track | confirmed visit | the track ends (4.0 rule 8) |
| H-3 | a still anchor | confirmed visit | adoption consumes it (4.0 rule 6), or the visit closes (4.4). **Never by time.** |
| H-4 | fresh static / occupancy True (xy); fresh presence True after a PIR rise in the visit (nopos) | any visit | the entity reads False |
| H-5 | no-evidence grace | a visit with no live trusted track and no anchor | starts when H-1, H-2 and H-4 are all false; any evidence cancels it; at `no_evidence_grace_s` the visit closes |

Not hold evidence, day or night:

- untrusted tracks (every ghost that was not handed trust);
- device static / occupancy with no open visit, or latched True from before the visit opened;
- device `tracking_presence` and `mmwave_presence` (xy);
- target speed.

These are logged and exported as metrics only.

**Why the grace cannot drop a still person.** H-5 runs only in a visit with no trusted track and no anchor. A confirmed visit whose person went still has an anchor, and the grace never runs. In a `PROBE` visit the grace starts only when PIR is False and fresh static is False. A real still person normally reads static True, so the grace does not start.

Residual risk, stated plainly: the static mmWave does miss still people (2.4: `occupancy` False gaps up to 39 min in the bedroom, 110 s in the great room). If that happens in a `PROBE` visit (the person was never PIR-paired or adopted) for longer than 2 min, the visit closes. The consumer off delay then runs, and the next PIR rise re-lights at once. Confirmed visits are not exposed.

### 4.4 Close rules (D4)

A confirmed visit closes only on positive evidence, never because time passed:

| # | Close rule | Effect |
|---|-----------|--------|
| C-1 | **Exit:** the last live trusted track ends *moving* (4.0 rule 8), and at that instant PIR is False and fresh static is False | close now; all anchors of the visit are cleared |
| C-2 | **No-evidence grace:** the visit has no live trusted track and no anchor, and H-5 runs out | close |
| C-3 | **Another room (hook, not built):** a future open-concept presence group or adjacent-room handoff calls `on_handoff(room_from, room_to, t)` showing every occupant of this room is now in another room | close |

If a moving end happens while PIR or fresh static is True, it leaves no anchor, and the visit falls to C-2: it closes 2 min after PIR and fresh static are both False.

**Last seen still.** When a trusted track ends still, the visit keeps an anchor at that spot with no expiry. The room stays `STILL` (lit). The anchor goes away only when:

- a PIR-paired birth or a PIR adoption within `reacq_radius_m` of it consumes it (the person moves again), and that track later exits (C-1); or
- another trusted track of the same visit exits with PIR and fresh static False (C-1 clears all anchors); or
- C-3 fires.

After a close the room emits `release` and goes to `VACANT`. The consumer then runs its normal off delay. Any PIR rise during that delay is ON-1.

No time-of-day edge causes a release, an on or a change of trust. Trust is fixed at birth or adoption (R6 finding 2). There is no stuck rule, no `uncertain` state and no `static_distrusted` set.

nopos rooms have no positions, so C-1 cannot happen there. A nopos visit closes only by C-2 (no PIR, no fresh presence, for 2 min). This replaces both the night stuck rule and `DAY_STUCK` for nopos rooms, with no cap on a presence-held visit (D1).

### 4.5 Device link and data faults

| Fault | Rule |
|-------|------|
| link down | All of that sensor's tracks end as *still* (anchors at their last positions). If the room was on, it stays on; the core has no timer here. The consumers keep their existing fault rules unchanged: not released in under 3 min (`UNKNOWN_DEGRADED_SEC`), degraded-vacant after 2 h (`DEGRADED_VACANT_AFTER`). That 2 h rule is a dead-sensor fault path, not a stillness timer, and is outside this rewrite. |
| link up | No PIR edge or birth is synthesized from initial states, except ON-3 (PIR True). The fresh-static flag resets. A reconnect cannot turn on from a stale ghost or a latched static. |
| `position_missing` (xy device, `tracking_presence` True, no valid pair for `position_missing_s`) | The device runs as `nopos` (PIR on; H-4 with its static entities; C-2 close) until a valid pair arrives. Alert `presence_position_missing{sensor}`. |
| one axis only / (0,0) / NaN | Handled by 4.0 rules 1-2. These never create motion, a birth or a hold. |

### 4.6 Ghost-hold bound and residual risks (R2, R3e, G2)

A ghost is a radar target, or a static latch, with no person behind it. The owner prefers a lit empty room over a dark occupied room. Every bound below is honest: "no upper bound in principle" means no rule ends it without a timer.

| Path | Outcome | Lit time in an empty room (before the consumer off delay) |
|------|---------|------------------------------------------------------------|
| ghost track or static latch with no PIR-started visit (the whole 22.5 h case before 23:24; every M1 birth) | no on, no hold | **0** |
| PIR-only cat trigger (5 per night observed at the bar) | `PROBE` | **2 min after PIR falls**, longer only while fresh static is True. Observed no-PIR static episodes: 26 of 133, longest 12.7 min (2.5). |
| cat PIR while a static latch is already True | latch is not fresh; `PROBE` | **2 min after PIR falls** |
| (a) real person leaves unseen after going still (anchor left behind) | `STILL`, lit | until the next C-1 (anyone, or a cat, seen leaving with PIR and fresh static False), or C-3 once built. **No upper bound in principle.** The longest observed no-PIR gap in a lived-in day is 13.7 h (2.5), so about 14 h is a realistic worst case. |
| (b1) static latch that begins inside a real visit, then the person exits | fresh static holds (H-4), then C-2 | until the latch clears + 2 min. Observed latch: about 8.5 h. **No upper bound in principle.** |
| (b2) ghost gets trust after a real visit: handoff (slot swap within 1.0 m / 5 s), adoption next to an anchor at a PIR rise, or a ghost birth within 3 s of a PIR rise | trusted track holds (H-2); when it ends still it leaves an anchor, so (a) follows | while that ghost lives, then as (a). Observed ghost life: up to 22.5 h. **No upper bound in principle.** |

Visibility: `presence_long_hold{room}` alerts when a room has been held for `long_hold_alert` (2 h) with no PIR rise and no fresh static True, so risk (a) and (b2) are seen. The alert never changes a light.

What G2 now means:

- A ghost alone never turns on and never holds. Neither does a static latch alone.
- A still person is never dropped by a timer. A confirmed visit holds on anchors with no expiry. Tests J6, J7 and J28 prove it on the captured sleeper gaps (up to 55 min) and a 3 h synthetic napper.
- The price is risks (a) and (b): lit empty time after a real visit, bounded only by the next positive exit. Section 11 asks the owner about each item that could not be closed without a timer.

**Could not close without a timer** (owner questions Q5-Q7):

1. Risk (a): a person who leaves unseen after going still. Only an anchor expiry would bound it.
2. Risk (b2): a ghost that gains trust from a real visit. Only a cap on a stationary trusted track would bound it.
3. Risk (b1): a static latch that starts during a real visit. Only a cap on static-only holds would bound it.

### 4.7 Timing budget (R1)

| Step | Budget |
|------|--------|
| ESPHome push of the PIR binary (unthrottled) | sensor side, about 0.1-0.3 s |
| core decision | ≤ 0.05 s, in the callback |
| publish: legacy OCC line (today on a 0.5 s tick; must wake on the edge) / DLS 2 brain event | ≤ 0.5 s |
| EA-1 to Lutron command start | about 0.3-0.5 s |
| total from the PIR rise to the light starting to rise | **≤ 2 s** |

Legacy: the Poller must evaluate on the ESPHome callback (set `_wake`) instead of waiting for the next 0.5 s tick.

DLS 2: the adapter's 1 s `on_tick` motion window (`RadarTarget.sample`, `radar.moving`) is deleted. Births are detected in `on_state`.

The living profile `fade_in` (2 s) starts at the command, so the light rises visibly before 2 s.

## 5. Per-room instant-on summary (G4)

| Room | Sensor (class) | Named instant-on path | Masks (default) | Data strength |
|------|----------------|-----------------------|-----------------|---------------|
| living_room / LivingRoom | `bar_epp` (xy) | PIR rise (ON-1) day and night | none. M1/M2 are evidence at the old aim only. | PIR entries strong: every observed night entry had PIR. |
| upstairs (bedroom) once mapped | `bedroom_epp` (xy) | PIR rise (ON-1) | none | door entries strong (6 PIR births); far end owner check (Q3) |
| laundry | `laundry_ep1` (nopos) | PIR rise; `mmwave` rising edge from clear (pending Q4) | not possible (no x/y) | n/a |
| any future FP300 room | FP300 (nopos) | PIR rise; presence rising edge | not possible | n/a |
| a room with neither PIR nor x/y | presence-only | presence rising edge (`PROBE`) | none | G4: lights on, accept ghost cost |

No room is left without an instant-on path.

## 6. Failure modes

| # | Failure | Behaviour | Light outcome | Test |
|---|---------|-----------|---------------|------|
| F1 | Sensor offline (link down) while occupied | tracks end as still, anchors kept; the core holds; consumer degraded rule after 2 h as today | stays on; never dark on a drop | J24 |
| F2 | Sensor offline while vacant | no on possible from that sensor; other sensors still work | stays dark (no evidence); `presence_sensor_down` alert | J25 |
| F3 | ESP reboot / reconnect | initial states do not synthesize births or PIR edges (except ON-3); per-target, per-axis and fresh-static state is cleared | no ghost on from a reconnect | J26 |
| F4 | (0,0) parks, one axis only, NaN, `missing_state` | track ends; never a sample, birth, motion or hold | none | J17, J18, J19 |
| F5 | Target swap (slots trade people and ghosts) | handoff only within 1.0 m and 5 s; a jump over 1.2 m makes a new, untrusted birth | a ghost that takes a trusted slot holds while it lives: risk (b2), 4.6 | J15 |
| F6 | Cat walks in at night, no radar track | PIR gives `PROBE`; radar births never turn on; a latched static is not fresh | lit ≤ 2 min after the last PIR (longer only while fresh static is True) | J12 |
| F7 | Cat with a PIR-paired radar track | confirmed visit. Cat leaves moving → C-1. Cat settles still → anchor. | short, or risk (a) until the next C-1 | J16 |
| F8 | Latched device static / occupancy (bar 12-02/03) | never on; no hold without a PIR-started visit; a latch already True when a visit opens is ignored | none, unless the latch begins inside a real visit: risk (b1) | J10, J13, J22 |
| F9 | Person enters with no PIR rise | no on from radar or static, any hour (D2) | Residual: dark until the first PIR rise. Every observed entry had PIR, and moving people trip PIR within seconds. | J27 |
| F10 | Person enters with PIR, radar birth not paired and too short to adopt, sits down | `PROBE`; held by PIR, then fresh static | Residual (4.3): if static misses the still person for more than 2 min, release, then the next PIR re-lights | J28 |
| F11 | Napper or sitter with no PIR for hours, static intermittent | confirmed visit holds on its anchor with no expiry | stays lit | J6, J7 |
| F12 | Person leaves without the radar seeing a moving exit: risk (a) | anchor stays | lit until the next C-1 or C-3; `presence_long_hold` alert after 2 h | J16 |
| F13 | Two people, one leaves | A's moving end with fresh static True leaves B's anchor | stays on. Residual: if B is invisible and static reads False at that instant, C-1 clears B's anchor; B is dark until B's next PIR rise. | J8 |
| F14 | Robot vacuum (laundry, living) | unchanged robot rules in each consumer; robot evidence never feeds the core | as today | existing robot tests |
| F15 | DST change, midnight wrap | the core has no time-of-day rule; the grace uses monotonic time | no change | J29 |
| F16 | xy device without position entities | runs as nopos with an alert; never raw tracking | PIR on; nopos hold | J20 |
| F17 | Ghost after a real visit: risk (b1) static latch, (b2) ghost gains trust | as 4.6 | lit empty for the latch or ghost life; no upper bound in principle | J10, J15 |
| F18 | Person lost while moving, then sits unseen | moving end with PIR or fresh static True leaves no anchor; C-2 closes 2 min after both are False | Residual: dark until the next PIR rise if static misses the sitter | J9 |

## 7. Consumer changes

### 7.1 Legacy dls-presence (feeds DLS 1)

Delete:

- `RoomTracker` night stuck path (`cfg.night`, `stuckOnMin`), `tripped_night`, `restore_since`, `RESTORE_HOLD_SEC`, `restoreHoldSec`;
- the `nightPir` gate (`night_pir`, `night_keys` in `readings`);
- the night static reset (`request_static_reset`, `_take_static_reset`, `static_pending`, the `_gate_logged` notices).

Keep:

- connect-time static apply presses (owner decision 2026-12-02: ranges live in ESPHome);
- the daytime unknown and robot handling.

`EsphomeWatcher` forwards every raw state (binary including `static_presence` and `occupancy`, `target_N_*` numbers with unit) to `presence_core` in its callback. `Poller` publishes OCC from `RoomVerdict.occupied` and is woken on every on or release edge. The `src` field becomes `pir`, `track`, `still`, `static`, `probe`, `nopos` or `unknown`, so the DLS 1 log shows why a room is on.

rooms.json gains per-sensor `class`. Optional masks are read from the `rooms:` block of the house.yaml that already sits beside it on liesa. There is one copy of any polygon.

### 7.2 DLS 2 brain (G6)

- `occupancy.py`:
  - delete `_entry_ready`, `night_gate_starts`, `next_deadline` (night gate), `_refresh_static_trust`, `_default_static_deadline`, the stuck/`uncertain` path for sensor rooms, and `SensorReading.radar_at`/`pir_cleared_at` agreement bookkeeping;
  - `step_sensor_room` maps core verdicts:
    - on-edge → `people`, same call;
    - `release` → `clearing` (profile `off_delay`/`off_delay_night`);
    - a PIR on-edge during `clearing` → `people`;
  - `room_has_presence` (restart re-read) asks the core: occupied if a persisted visit is open.
- `config.py`: drop `on_evidence`, `sensor_night.stuck`, `night_pir`, `evidence`, `static_trust`; add the `presence:` block, per-sensor `class` and `static`, and optional per-room `ghost_masks`; reject every key in the 3.4 removed list.
- `dls2rt/adapter.py`: delete `RadarTarget.sample`, `radar.moving`, the 1 s motion window and the device-wide `reset_motion`; forward raw `target_N_*`, PIR, `static_presence`, `occupancy` and presence to the core from `on_state`. Keep the `ld2450_target` Loki log line (it is the evidence source for ghost analysis).
- `state.py`: persist per room the open visit, its confirmation, its still anchors (`pos`, `t`) and the fresh-static flags, so a restart inside a sleeper's invisible gap does not drop the room (J23).
- `fan_running`: no input is added now (4.2). The fan log is analysis data only.
- Arrival, wake, robot, Home/Away latch, overrides: unchanged.

## 8. Review findings, each designed out or given a rule (R6)

| # | Finding (source) | Disposition | Test |
|---|------------------|-------------|------|
| 1 | (0,0) / missing coordinates never set `seen`; raw tracking resets the night timer (2.0.1 blocker) | Designed out: no night timer exists. (0,0)/None/NaN end the track (4.0 rule 2). `tracking_presence` is not evidence (4.3). | J17, J18 |
| 2 | Stationary target re-counts as motion at 07:00 (2.0.1 blocker) | Designed out: the core has no time-of-day rule; trust is fixed at birth or adoption (4.4). | J21 |
| 3 | One-tick ESP occupancy drop clears the trip (2.0.1 blocker) | Designed out: no trip latch, and the night static reset is removed. A one-tick drop can only start the 2 min grace in a visit with no track and no anchor; the next True cancels it. | J22 |
| 4 | Sitter marked vacant after 10 min (2.0.1 blocker) | Designed out: no stuck rule and no stillness timer; still anchors have no expiry (4.3 H-3), proven on real sleeper gaps up to 55 min. | J6, J7 |
| 5 | Coordinate callbacks carry the other axis over (2.0.1 should-fix; 2.0.2 #1 stale pairing) | Rule 4.0.1: frame pairing within 100 ms; carry only within the same live track and ≤ 1 s; never across a deactivation, (0,0) or reconnect. | J18, J19 |
| 6 | Device-wide movement timer survives target deactivation (2.0.1 should-fix) | Designed out: all track evidence is per track; deactivation ends the track at once (4.0 rule 2). | J19 |
| 7 | No-sensor devices fall back to raw tracking (2.0.1 should-fix) | Rule 3.3: declared class checked per connect; a missing pair → nopos + alert; never raw tracking. | J20 |
| 8 | Tests inspect private state (2.0.1 should-fix; 2.0.2 #10) | Rule 9.0: judge tests drive only the public input API and assert published OCC / DLS 2 occupancy events and light commands. | all J |
| 9 | Ghost qualifies the 500 mm median threshold across its 856-1964 mm drift (2.0.2 #2) | Designed out: motion never grants an on. Trust comes only from PIR pairing, handoff, or adoption at a PIR rise (1.5 m net travel, above the 1.11 m drift, or next to an anchor). | J11 |
| 10 | Median bias; a slow cadence never qualifies (2.0.2 #3) | Designed out: no median window. Net travel is measured from paired samples, at any cadence. | J11 |
| 11 | `target_N_active` None ignored instead of retiring the target (2.0.2 #4) | Rule 4.0.2: unknown active ends the track. | J19 |
| 12 | `esp False` never clears the trip → daytime deadlock (2.0.2 #5) | Designed out: no trip. | J21 |
| 13 | A returning person who sits within 40 s never restores (2.0.2 #6) | Designed out: an on is instant on the PIR rise. A paired track then confirms the visit, and its anchor holds with no expiry. | J3, J7 |
| 14 | `nightPir:false` room with no position pair deadlocks in stuck (2.0.2 #7) | Designed out: PIR is never ignored; no stuck state; `nightPir` is a rejected key. | J20 |
| 15 | `readings()` resets `missing_positions` on every metrics scrape (2.0.2 #8) | Rule: metrics are read-only views of core state; the alert logs once per transition. | J30 |
| 16 | Tests missing the ghost span, unbalanced (0,0), sit-down, daytime return (2.0.2 #9) | Covered by replay tests on the captured nights and by synthetic cases. | J10, J11, J17, J7, J21 |
| 17 | Static reset test calls private methods (2.0.2 #10) | Static reset removed; the connect-time apply press is asserted via the mock `button_command`. | J26 |
| 18 | 2.0.2 #11-#17: DLS 1 Lua Away/robot fade and the DLS 2 writer audit | Out of scope: not presence-core. Tracked separately. | n/a |

## 9. Judge tests

### 9.0 Rules for every test

- Drive only the public inputs: `presence_core` input API, legacy `EsphomeWatcher` state callbacks with a mock `APIClient`, and DLS 2 `adapter.on_state`.
- Assert only published outputs:
  - legacy OCC lines on a recording transport via `Poller.tick()`;
  - DLS 2 `OccupancyEvent`s and actuator light commands from the sim.
- Never read private fields. A hold reason is asserted through the published `src` / `reason` field.
- Clocks are injected. "Within 2 s" means the first OCC=1 / `people` event / light command timestamp is ≤ event + 2.0 s, and the core path is ≤ event + 0.5 s.
- Each test runs against both consumers through one parametrized fixture.

Replay fixtures: trimmed, secret-free extracts of `greatroom-capture.csv` (12-02 20:14 to 12-04 08:04). Commit them under `tools/dls-brain/tests/judge/fixtures/`. Where finer timing matters, use Loki `ld2450_target` rows.

| # | Name | Scenario | Expected |
|---|------|----------|----------|
| J1 | `night_pir_entry_lit_2s` | 02:00, living vacant and dark, bar PIR rises | OCC=1 / `people` ≤ 0.5 s core, light command ≤ 2 s (R1, G7) |
| J2 | `static_rise_never_on` | vacant living room at 02:00 and at 15:00; device `static_presence` and `occupancy` rise with no PIR and stay True 1 h | never on at either hour |
| J3 | `day_pir_entry_paired_track` | 15:00, PIR rise and a birth at (-1.6, 3.0) 1 s later; the person walks 2 m and sits | on ≤ 0.5 s after the PIR rise; `src` shows `track`, then `still` after the track ends still |
| J4 | `night_pir_not_delayed_by_any_gate` | 23:30, PIR rise with no radar and no static for 120 s | on at once; no 5 s agreement or 60 s gate anywhere; release exactly `no_evidence_grace_s` after PIR falls |
| J5 | `nopos_laundry_night_on` | 03:00, laundry `mmwave` rises with no PIR and stays True; separately, a PIR rise followed by `mmwave` False→True | both on ≤ 0.5 s; the mmwave-only visit releases 2 min after the edge (presence not counted with no PIR); the PIR visit holds while fresh `mmwave` is True and releases 2 min after both are False |
| J6 | `bedroom_sleeper_replay_never_vacant` | bedroom replay 12-02 22:38 → 12-03 07:30 and 12-03 22:40 → 12-04 08:04 (door entry with PIR, then bed re-finds with gaps up to 55 min) | room occupied continuously from the first entry to the owner leaving, both nights (R4, G7) |
| J7 | `napper_static_no_pir_3h` | 14:00, PIR entry with a paired track, walk 2 m, lie down; track ends still; static True with False gaps up to 39 min; no PIR and no live track for 3 h; then a PIR rise, a birth within 0.5 m of the anchor, a walk out ending at 0.8 m/s with static False | never vacant for the 3 h; the paired birth consumes the anchor; release at the moving exit (C-1) |
| J8 | `two_people_one_leaves` | two confirmed people; B goes still (anchor); A walks out and ends moving. Case 1: fresh static True at A's end. Case 2: static False and PIR False at A's end | case 1: stays occupied; case 2: releases (documented residual, F13) |
| J9 | `person_exits_moving_releases` | confirmed visit at 23:30; the track walks away and ends at 0.8 m/s; PIR False, static False. Second case: same end, but fresh static True for 4 more min | case 1: release at the track end; case 2: release 2 min after static falls (C-2, F18) |
| J10 | `bar_ghost_22h_replay` | bar replay 12-02 23:00 → 12-03 21:45, room vacant at 23:00: the stuck target at about (1.5, 2.4), `occupancy`/`static` latched about 8.5 h, PIR only at the times in 2.5 | on only at PIR rises; the stuck target is never a hold reason unless it was adopted next to an owner anchor, which the test reports as risk (b2); any lit time between 07:45 and 21:26 is reported with its hold reason; fail if a hold reason is a stale latch or an untrusted track (R2, G7) |
| J11 | `ghost_drift_never_trusted` | synthetic ghost wandering x 0.86..1.96 with medians shifting across the span, at 0.3 s and 2.5 s cadences; PIR rises at random times while it lives, no anchor nearby | never trusted (net travel stays below 1.5 m), never on, never holds |
| J12 | `pir_only_cat_bursts` | bar replay 12-03 23:30 → 12-04 02:10 (PIR at 23:40, 23:43, 01:36, 02:00, 02:01, no radar) | each turns on ≤ 0.5 s; each releases `no_evidence_grace_s` after its PIR falls, or after fresh static falls if later |
| J13 | `ghost_without_pir_visit_never_holds` | night, vacant; a stationary target born with no PIR lives 8 h; device `static`/`occupancy` True all along. At 03:00 a cat PIR rise with no radar | no on before 03:00; the 03:00 visit ignores the stale latch and the untrusted target and releases 2 min after PIR falls |
| J14 | `mask_births_never_on_or_hold` | default config (no masks): 16 M1 births at night and 3 by day, no PIR. Second case: a mask configured over M1 and a PIR rise 1 s after an M1 birth | case 1: no on, no hold; case 2: the PIR turns on, the M1 birth is not trusted, release 2 min after PIR falls |
| J15 | `ghost_after_real_visit` | a confirmed person walks next to a ghost; the slot swaps onto the ghost within 1 m / 5 s; the person leaves unseen; the ghost lives 6 h, then ends while moving | documents risk (b2): held with `src` = `track` while the ghost lives; `presence_long_hold` alert at 2 h; release at the ghost's moving end (C-1) |
| J16 | `undetected_exit_stays_lit` | confirmed visit; the track ends still mid-room; the person leaves unseen; nothing for 10 h; then a cat PIR with a paired birth that walks out and ends moving, static False | documents risk (a): lit for the 10 h with `src` = `still`; alert at 2 h; release at the cat's moving exit |
| J17 | `zero_zero_and_one_axis` | an active slot reporting (0,0) for 10 min; one-axis updates only; x→0 arriving 2 s before y→0 | no sample, no birth, no on, no hold; `presence_samples_dropped_total` counts them |
| J18 | `stale_axis_not_paired` | x arrives, track deactivates, y arrives 3 s later on a new activation | no sample mixes the two; the new birth uses only the new frame |
| J19 | `deactivation_and_missing_active_end_track` | a trusted moving track; `target_1_active` → False, then another case with `missing_state`; another untrusted stationary slot remains | the track ends at that instant; the untrusted slot does not hold |
| J20 | `xy_device_without_positions_runs_nopos` | a bar connects exposing no `target_N_y`; a config carrying any key from the 3.4 removed list | alert raised; PIR turns on; tracking never holds; the loader rejects each removed key with a clear error |
| J21 | `time_of_day_changes_nothing` | an untrusted ghost alive across 06:59 → 07:01 and 22:59 → 23:01; also a vacant room with esp False for hours, then a 07:30 PIR walk-in | no on at either edge; the 07:30 walk-in turns on ≤ 0.5 s |
| J22 | `occupancy_low_high_cycle_no_on` | vacant at night; device `occupancy` False→True→False→True with a stationary untrusted target | no on, no hold |
| J23 | `restart_inside_sleeper_gap` | DLS 2 restarts 20 min into a bedroom invisible gap | still occupied after the restart (persisted visit and anchor) |
| J24 | `link_drop_while_occupied` | confirmed visit, the bar link drops for 10 min | stays occupied; degraded rules after 2 h as today |
| J25 | `link_down_while_vacant_alerts` | link down at night, vacant | no on; alert raised |
| J26 | `reconnect_no_synthetic_on` | reconnect delivering initial states with a ghost target live at the old M2 spot, static True and PIR False | no on; the connect-time static apply press is seen on the mock client |
| J27 | `radar_only_birth_never_on_any_hour` | vacant; at each hour 00:00-23:00 a birth with no PIR at (0.1, 1.2) and at (-1.6, 4.0) that walks 3 m; then one PIR rise while a walker is live | no on at any hour from radar; the PIR rise turns on ≤ 0.5 s and adopts the walker (travel ≥ 1.5 m) |
| J28 | `probe_still_person_held_by_static` | night, PIR entry; the radar birth came 5 s before the PIR and moved 0.8 m (not paired, not adopted); the person sits; fresh static True for 40 min, then False; then a PIR rise 10 min later | lit for the 40 min; release 2 min after static falls (documented residual, 4.3); the PIR rise turns on ≤ 0.5 s |
| J29 | `dst_and_midnight` | a `PROBE` grace across a DST fall-back and the 23:59 → 00:00 wrap | the grace keeps its 120 s duration; no edge at the wrap |
| J30 | `metrics_scrape_is_read_only` | scrape `/metrics` 100 times during a `position_missing` episode | one alert log line; core state unchanged |

## 10. Rollout notes (not part of the implementation task)

- Build the core and tests first, then wire DLS 2 (shadow mode compares the old and new occupancy in Loki for two nights), then legacy.
- In shadow mode, log every hold with its reason, and every `presence_long_hold` alert, so the owner sees how often risks (a) and (b) happen in practice.
- Compare the next ghost with `greatroom-fan.csv`. Only if the ghost follows the fan, consider an optional mask gated by `fan_running` (4.2).
- Deploy only through the normal Portainer stack path, after the owner says go.
- Optional later step, not relied on: evaluate the EPP firmware polygon zones and `entry_exit_event`. Also consider enabling `auto-clear_stuck_targets`. Both are ESPHome changes the owner makes.
- The bedroom joins as a sensor room only when the owner maps `bedroom_epp` to Upstairs. Until then, the bedroom config here is a template and J6/J23 run on the fixture.

## 11. Questions for the owner (data cannot settle these)

Answered on 2026-12-04 and removed: people enter from anywhere (no entry zones); PIR is required to turn an `xy` room on; no time caps on still people.

1. M1 (old aim: about 1.1 m left of and 1.1 m out from the bar cabinet): owner has no knowledge of it. From the room photos it is next to the cat perch beside the bar, so its short, PIR-less births are treated as cats. No mask is configured for it.
2. M2 (old aim: about 1.5 m right and 2.4 m out, the 22.5 h target spot): no seat there (open floor). A person is not expected to sit at that spot, so a stationary no-PIR target there is not a person.
3. Bedroom far end (5-6 m from the shelf): answered from the builder plan notes, not by the owner. The master bedroom is 14'-5" x 16'-5.5" (about 4.4 x 5.0 m) with the master bath and walk-in closet on its south side, so 4.5-6 m from the corner shelf is at or just past the far wall, where the bath and closet doors are. Moving track ends there are treated as real exits (C-3 handoff covers them). The second-floor plan page itself has not been read, so the exact wall is unconfirmed.
4. Laundry: out of scope for this spec. Owner: the laundry sensor is slow and inaccurate and needs its own rework, with no fix chosen yet. The `mmwave` rising edge stays as an on path, unchanged, until that rework.
5. Could not close without a timer, risk (a): a person who leaves unseen after going still keeps the room lit until the next seen exit (about 14 h worst case observed). Accept that, or allow an anchor expiry in some case (for example only when nobody is home)?
6. Could not close without a timer, risk (b2): a ghost that gains trust from a real visit holds while it lives (up to 22.5 h observed). Accept that, or allow a cap on a stationary trusted track with no PIR (which could drop a still person)?
7. Could not close without a timer, risk (b1): a static latch that starts during a real visit holds after the person leaves (about 8.5 h observed). Accept that, or allow a cap on holds that rest on static alone (no track, no anchor)?
