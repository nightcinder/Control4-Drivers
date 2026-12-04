# Presence night-path rewrite: design spec

Status: design only (no code). Branch `night-rewrite-spec` from `dls2-core` b5deb13. Date 2026-12-04.

Scope: the room-occupancy decision for radar/PIR sensor rooms in both consumers:

- legacy `tools/dls-presence/dls_presence.py` (feeds DLS 1 over OCC lines today), and
- DLS 2 `tools/dls-brain/dls/occupancy.py` plus the ESPHome adapter `tools/dls-brain/dls2rt/adapter.py`.

This is a rewrite. It replaces the night stuck rule, the night trip latch and its 60 s restore hold, the night PIR gate, the night static reset, and DLS 2 `on_evidence` (`agree_window`, `night_gate`). The 2.0.1/2.0.2 patches (1546f7d, 5b97844) are not a base for this work. The withdrawn restore-rule choice (60 s motion vs sustained occupancy) is not part of this design, and no rule here delays an on.

## 1. Requirements this spec must meet

| ID | Requirement (short) | Where met |
|----|---------------------|-----------|
| R1 | Lights on within about 2 s of a real person entering, any hour. Nothing on the on-path waits. | 4.1, 4.7, tests J1-J5 |
| R2 | Radar ghosts must not keep an empty room lit at night or turn it back on. | 4.2, 4.5, 6, tests J10-J16 |
| R3a | PIR turns lights on instantly (day and night). | 4.1 |
| R3b | Radar turns on only for a target first seen in an entry zone (night). | 4.1, 4.2 |
| R3c | Known ghost spots masked: no on from there at night. | 4.2, 5 |
| R3d | Other radar evidence can only hold, never turn an empty room on. | 4.3 |
| R3e | A ghost that gets through costs dim night light for a few minutes, never a person in the dark. | 4.6 |
| R4 | A person sitting still is never dropped to vacant. | 4.3, 4.4, tests J6-J9 |
| R6 | Every 2.0.1 and 2.0.2 review finding designed out or given a rule and a test. | 8 |
| R7 | Both consumers; DLS 2 `night_gate 60s` replaced. | 7 |
| R8 | Works with today's sensors and grows with new ones. | 3, 5 |
| G1-G8 | Binding gap fixes from the brief check. | 4.1 (G1), 4.6 (G2), 3.3 (G3, G4), 4.2 (G5), 7.2 (G6), 9 (G7), RESULT.md (G8) |

## 2. Evidence used

All numbers below come from data read on 2026-12-04. Nothing was written on liesa.

### 2.1 Sources

- `greatroom-capture.csv` on liesa (`automation-pollers/dls-presence-data`), 2026-12-02 20:14 to 2026-12-04 08:04, 206,009 rows. Bar EPP (`bar`) the whole span; Bedroom EPP (`bedroom`) from 12-02 22:38; the old TV-wall EPP (`tv`) only 12-02 20:14-22:24, before it moved. Numeric target values are throttled to one row per entity per second; binary entities are unthrottled.
- Loki `{job="dls2", stream="sensor"}`: about 49,000 lines per hour. It carries paired `ld2450_target` rows (`x_m`, `y_m`, `speed`) for `bar_epp` and `bedroom_epp`, plus `pir`, `track`, `presence`, `radar_without_pir`. Inactive slots log `x_m=0.0 y_m=0.0`.
- Live entity lists and current settings, read over the ESPHome native API (list and read only, no writes).
- Code at b5deb13; the 2.0.1 review (`C:\src\jobs\epp-review\RESULT.md`), the 2.0.1 fix result (`c4-wip\epp-night-leak\RESULT.md`), and the 2.0.2 Neon review (`C:\src\jobs\neon-review-1204\neon-review.txt`); shared memory notes on the bar ghost and the bedroom move.

### 2.2 What each sensor really has (live entity lists)

| Sensor | Room today | Device | Instant-on capable entities | Position data | Other |
|--------|-----------|--------|-----------------------------|---------------|-------|
| `bar_epp` | Great room (living_room / LivingRoom), aimed at the living room | Everything Presence Pro (LD2450 + PIR), Ethernet | `motion` (PIR) | `target_{1..3}_x/_y/_active/_speed/_distance/_angle/_resolution` (mm) | `occupancy`, `static_presence`, `tracking_presence`, `mmwave_presence`, `zone_{1..4}_*`, `entry_{1,2}_*`, `exclusion_zone_{1,2}_target_count`, `entry_exit_event`, `polygon_*` text entities (all polygons empty today), `stuck_target_timeout` 3, `auto-clear_stuck_targets` off, static range 8.5 m |
| `bedroom_epp` | Master bedroom corner shelf. Not mapped to a sensor room yet (Upstairs is an assumed room in house.yaml) | Everything Presence Pro, Wi-Fi | `motion` (PIR) | same as bar | static range 6.0 m, static and occupancy timeouts 300 s, sustain sensitivity 9 |
| TV-wall EPP | No longer exists as a great-room sensor. It is the same device as `bedroom_epp` (moved 2026-12-02). The great room has only `bar_epp`. | | | | |
| `laundry_ep1` | Laundry | Everything Presence One with DFRobot SEN0609 (C4001) | `pir` | none. Only `mmwave_target_count`, `mmwave_target_distance`, `mmwave_target_speed`, `mmwave_target_energy` | `mmwave`, `occupancy` |
| Aqara FP300 (future) | n/a | PIR + 60 GHz mmWave, Zigbee/Thread | PIR | none (distance bands only, no x/y zones) | presence, lux |

Firmware note: the EPP firmware has its own polygon entry and exclusion zones and an `entry_exit_event`. This design does not depend on them, because they are empty today and their timing is not documented. The service computes zones from raw `target_N_x/y` itself, so zone edges live in the repo, are versioned, and are tested. Section 10 lists the firmware zones as an optional later step.

### 2.3 Where targets first appear (12-02 to 12-04)

A "birth" is a `target_N_active` rising edge; its position is the first non-zero x/y pair within 3 s. "PIR" means a PIR rise within plus or minus 5 s. Night is 23:00-07:00. Coordinates are in metres in the sensor frame (x left/right, y out from the sensor).

**Bar EPP, 104 births.**

- PIR-confirmed births (people) cluster in two places:
  - in front of the bar: x -0.5..0.5, y 0.6..2.3. Examples: (0.51, 1.10), (0.09, 0.65), (0.14, 2.03), (-0.37, 1.71) at night 12-04 00:13, and many on 12-03 21:26-21:45;
  - the far side: y 3.6..5.9, x -2.2..-0.4. Examples: (-2.15, 4.06) at night 12-02 23:24, (-0.83, 3.73), (-0.46, 3.70), (-0.61, 3.68), (-0.76, 5.88).
- Ghost spot M1, x -1.45..-0.85, y 0.80..1.35: 19 births with no PIR, 10 of them at night (23:39, 23:47, 00:01, 00:20, 01:09, 04:10, 06:20, 06:42, 23:13, 23:18, 00:17, 00:21, 04:57, 04:59, 05:21, 06:35). Each lived 2-38 s. At 12-04 00:17 the person was in the bedroom (bedroom PIR birth at 00:17:14), so the bar birth at 00:17:05 was not that person. It could be a cat or a radar artifact. Section 11 asks the owner.
- Ghost spot M2, x 0.85..2.0, y 1.6..2.7: one target born at (1.74, 2.30) at 12-02 23:07:41 with no PIR. It stayed active for 29,964 s (8.3 h) until morning, wandered x 0.86..1.96, and made 8 single-sample jumps of 500 mm or more at night (max 774 mm in the 12-03 analysis). Another birth followed at (1.49, 2.56) at 07:28.
- Night PIR with no radar target at all: 12-03 23:40:22, 23:43:32, 12-04 01:36:43, 02:00:58, 02:01:26 (00:11:58 was followed by a real track at 00:13). This is the "PIR-only cat trigger" that made v1.6.5 ignore the EPP PIR at night.

**Bedroom EPP, 154 births.**

- PIR-confirmed births at the door side: x -2.4..-1.5, y 3.2..3.8: (-1.59, 3.50), (-2.04, 3.44), (-2.31, 3.22), (-1.96, 3.73), (-1.77, 3.46), (-1.62, 3.52).
- PIR-confirmed births at the far end: x 0.2..2.2, y 4.5..6.0 (many, 23:00-23:45 both nights). This is either a second doorway (bathroom or closet) or just the edge of radar range. Owner check, section 11.
- The bed: x 1.6..3.5, y 2.2..3.9, about 4 m from the sensor. There are 60+ births here each night with no PIR, every few minutes from about 23:50 to 07:56. This is the sleeper being re-found, not a ghost. A memory note from 12-03 says the sensor saw the sleeping owner only 21% of the night at about 4 m.
- Possible ghost near the sensor, x 0.3..2.2, y 0.3..1.4: 6 short births with no PIR (12-02 22:40-23:16, 12-03 22:54, 23:06). This is weak data and is listed as a candidate mask only.

### 2.4 How long a real still person is invisible (key for R4)

Below, "no-target gap" means no target slot was active, and "occupancy False gap" means the device `occupancy` entity read False.

| Case | Longest no-target gap | Longest `occupancy` False gap |
|------|-----------------------|-------------------------------|
| Bedroom sleeper, night 12-02/03, 00:20-07:00 | 3,293 s (55 min) | 2,358 s (39 min) |
| Bedroom sleeper, night 12-03/04 (after the 300 s timeout tuning) | 2,654 s (44 min) | 1,576 s (26 min) |
| Great-room evening sitter, 12-03 21:50-22:30 | 175 s | 110 s |

Conclusion: the mmWave misses a still person for long periods. The radar does not miss a *walking* person (every observed night entry made a birth or a PIR rise within seconds). So the design must:

- trust entries (PIR, entry-zone births) to turn on instantly, and
- hold a confirmed visit through long invisible periods on lineage and a still timer, not on the device `occupancy` entity. The device `occupancy` also reads True all night for the bar ghost.

During the evening sitter window (12-03 21:58-22:24) the bar PIR fired at 22:01, 22:03, 22:04, 22:08, 22:10, 22:17, 22:19 and 22:24. A seated, awake person still re-fires PIR every few minutes. That makes PIR a good re-arm signal.

## 3. Architecture

### 3.1 One shared core

Write the decision once, as a pure module `tools/dls-brain/dls/presence_core.py`. It has no I/O and no wall-clock reads: every call takes `now`. The liesa `dls-presence` folder already carries the `dls` package beside `dls_presence.py`, so both consumers import the same file.

- Input API (the only way state changes):
  - `on_binary(sensor, entity, value, t)` for PIR, `occupancy`, `mmwave`, and `target_N_active`;
  - `on_number(sensor, entity, value, unit, t)` for `target_N_x/y/speed` and EP1 distance;
  - `on_link(sensor, up, t)`;
  - `tick(t)`.
- Output per room: `RoomVerdict(occupied: bool, phase, reason, hold_until)` plus an `edges` list (`on`, `release`) that the caller publishes at once.
- Both consumers keep their own transport, robot, arrival, wake and Home/Away logic. Only the people-occupancy decision for sensor rooms moves into the core.

### 3.2 Room phases (core-internal)

| Phase | Meaning | Published |
|-------|---------|-----------|
| `VACANT` | no hold | legacy OCC 0; DLS 2 `vacant` (after its own clearing) |
| `PROBE` | turned on by a single unconfirmed event (PIR-only, or an unconfirmed entry birth) | OCC 1 / `people` |
| `OCCUPIED` | confirmed visit; a live trusted track or PIR is present | OCC 1 / `people` |
| `STILL` | confirmed visit; the person is not currently seen and was last seen inside the room (not in an entry zone) | OCC 1 / `people` (never `uncertain`, never dims) |

The consumer adds its own off delay after `release`: DLS 1 Lua for legacy; DLS 2 `clearing` with the profile `off_delay` / `off_delay_night` (living 3 m at night). Any on-edge during the consumer's clearing returns the room to occupied at once.

### 3.3 Sensor capability classes (G3, G4, R8)

Capability is declared in config and checked on every connect. It is never inferred from "some matching entity exists".

| Class | Sensors | Required entities | Instant-on path |
|-------|---------|-------------------|-----------------|
| `xy` | EPP (`bar_epp`, `bedroom_epp`), future EPP/LD2450 | PIR + `target_N_active` + both `target_N_x` and `target_N_y` for at least slot 1 | PIR rise; entry-zone birth (night); any non-mask birth (day) |
| `nopos` | EP1 (`laundry_ep1`), future FP300 | PIR + one presence binary (`mmwave` or presence) | PIR rise; presence rising edge from clear (day and night), as `PROBE` |
| `nopos-nopir` | any future presence-only sensor with no PIR and no x/y | presence binary | presence rising edge from clear turns on as `PROBE` (G4 safe outcome: lights on, ghost cost accepted, never dark) |

If an `xy` device connects without a complete x/y pair for any slot, it runs as `nopos` for that connection. It raises the `position_capability_missing` alert and metric and logs once per connect. It never falls back to raw `tracking_presence` as on or hold evidence (R6 finding 7).

### 3.4 Config shape (house.yaml; legacy reads the same block)

```yaml
presence:
  night: { from: "23:00", to: "07:00" }   # replaces sensor_night (stuck removed)
  frame_ms: 100            # x/y pairing window per target update frame
  jump_max_m: 1.2          # larger single-update move = track ends, new birth
  pir_pair_s: 3            # birth within +-3 s of a room PIR rise is PIR-paired
  confirm_travel_m: 1.5    # net travel from birth that confirms a visit (ghost drift <= 1.11 m)
  reacq_radius_m: 1.0      # re-find distance from a still anchor
  handoff_s: 5             # slot swap / jump: new birth inherits trust from a track that ended this recently nearby
  exit_grace_s: 10         # a track lost inside an entry zone releases after this, unless re-found
  mask_dwell: 5m           # trusted track parked in a ghost mask at night loses trust after this
  position_missing_s: 30   # tracking True but no valid pair for this long = position_missing
sensors:
  bar_epp:
    host: <bar_epp_ip>
    class: xy
    pir: motion
    presence: occupancy                 # read for metrics and nopos fallback only
    targets: { slots: 3, unit: mm }     # target_{n}_x / _y / _active
    entry_zones:                        # metres, sensor frame, polygons; OWNER CHECK
      bar_front: [[-0.6, 0.4], [0.6, 0.4], [0.6, 2.3], [-0.6, 2.3]]
      far_side:  [[-2.6, 3.4], [0.0, 3.4], [0.0, 6.0], [-2.6, 6.0]]
    ghost_masks:                        # OWNER CHECK
      m1_left_of_bar: [[-1.5, 0.75], [-0.8, 0.75], [-0.8, 1.4], [-1.5, 1.4]]
      m2_static:      [[0.8, 1.55], [2.05, 1.55], [2.05, 2.75], [0.8, 2.75]]
  bedroom_epp:
    host: <bedroom_epp_ip>
    class: xy
    pir: motion
    presence: occupancy
    targets: { slots: 3, unit: mm }
    entry_zones:
      door:     [[-2.7, 2.9], [-1.3, 2.9], [-1.3, 4.1], [-2.7, 4.1]]
      far_end:  [[-0.2, 4.5], [2.4, 4.5], [2.4, 6.2], [-0.2, 6.2]]   # bathroom/closet? OWNER CHECK
    ghost_masks: {}                     # candidate near-sensor mask (x 0.3..2.2, y 0.3..1.4) not enabled: data too thin
  laundry_ep1:
    host: <laundry_ep1_ip>
    class: nopos
    pir: pir
    presence: mmwave
rooms:
  living_room:
    sensors: [bar_epp]
    presence:
      day_on: anywhere          # anywhere | entry_only
      probe:          { day: 5m,  night: 2m }   # PIR-only / unconfirmed hold after the last event
      unconfirmed_max: { day: 10m, night: 5m }  # cap for a live but unconfirmed track
      still_max:      { day: 60m, night: 30m }  # STILL hold; also the stationary-track cap
  laundry:
    sensors: [laundry_ep1]
    presence:
      probe:          { day: 5m,  night: 2m }
      unconfirmed_max: { day: 10m, night: 5m }
      still_max:      { day: 240m, night: 30m } # nopos: cap on presence-only hold since the last PIR
  # upstairs (when bedroom_epp is mapped; today an assumed room):
  #   sensors: [bedroom_epp]
  #   presence: { day_on: anywhere, probe: {day: 5m, night: 2m}, unconfirmed_max: {day: 10m, night: 5m},
  #               still_max: {day: 90m, night: 90m} }
```

Removed keys:

- house.yaml: `on_evidence` (`agree_window`, `night_gate`), `sensor_night.stuck`, `night_pir: ignore`, `evidence: [track]`, `static_trust`.
- rooms.json: `night.stuckOnMin`, `restoreHoldSec`, `nightPir`.

The config loader rejects removed keys with a clear error, so an old config cannot silently bring back the dark-minute rule.

Value sources:

- `confirm_travel_m` 1.5 sits above the bar ghost's observed drift span of 1.11 m (x 0.86..1.96).
- `jump_max_m` 1.2 sits above the ghost's largest single jump of 0.774 m. At walking speed (about 1.4 m/s) and the EPP 0.3 s update rate, a person moves about 0.4 m per update.
- Bedroom `still_max` 90 m is about 1.6 times the longest observed sleeper gap (55 min). Living night `still_max` 30 m is about 10 times the longest evening-sitter gap (175 s). Owner question Q5.

## 4. Event rules

### 4.0 Tracks (xy sensors)

The core builds tracks from raw slot data. Everything is per track; nothing is device-wide.

1. **Frame pairing.** A sample is `(slot, x, y, t)` built from the `target_N_x` and `target_N_y` updates that arrive within `frame_ms` (100 ms) of each other.
   - If only one axis arrives in a frame, the other axis is taken from the same slot's last sample, and only if that sample belongs to the *same live track* and is not older than 1 s.
   - An axis value is never carried across a deactivation, a (0,0) or a reconnect.
   - Unpaired or stale data is dropped and counted in `presence_samples_dropped_total{reason}`.
   - A sample is formed at most `frame_ms` after its first axis arrives. That 100 ms wait is the only wait on the radar on-path.
2. **No-target sentinels.** The track ends at the time of the event when any of these happens:
   - `target_N_active` goes False;
   - `target_N_active` becomes unknown (`missing_state` / None);
   - the paired sample is (0,0);
   - either axis becomes None or NaN;
   - the device link drops.

   None of these ever creates a sample.
3. **Birth.** A valid sample on a slot with no live track starts a track. A sample more than `jump_max_m` from the previous sample of the same slot ends the old track and births a new one at the new position. Birth fields: `birth_t`, `birth_pos`, `zone_class`, `trust`, `confirmed=False`.
4. **Zone class at birth** (G5): `ENTRY` if the point is inside any entry zone of the sensor. Otherwise `MASK` if inside any ghost mask. Otherwise `INTERIOR`. **An entry zone always beats a mask.**
5. **Trust at birth.** The first rule that matches decides:
   1. *handoff*: within `reacq_radius_m` of the last position of a trusted track (same room) that ended within `handoff_s` → inherits that trust and confirmation;
   2. *still re-find*: room is `STILL`, and the birth is within `reacq_radius_m` of a still anchor, and it is not a `MASK` birth at night → trusted, confirmed, and it consumes that anchor;
   3. *PIR-paired*: a room PIR rise within `pir_pair_s` of `birth_t` (either side) → trusted;
   4. `ENTRY` → trusted;
   5. day and `day_on: anywhere` and `INTERIOR` → trusted;
   6. otherwise → untrusted. Untrusted tracks never turn a room on and never hold it.
6. **Confirmation** (visit level). A visit becomes confirmed when any of these happens:
   - a trusted track's net distance from its `birth_pos` reaches `confirm_travel_m`;
   - a second PIR rise comes at least 5 s after the first in the same visit;
   - a PIR rise lands while a trusted track is live.
7. **Revocation** of a live trusted track:
   - *mask dwell*: at night it has stayed inside a ghost mask for `mask_dwell` → it becomes untrusted, and no still anchor is created;
   - *stationary cap*: no room PIR rise for `still_max`, and the track's median absolute deviation over that window is below 0.10 m → it becomes untrusted, and no still anchor is created;
   - *unconfirmed cap*: the visit is still unconfirmed `unconfirmed_max` after the track's birth → it becomes untrusted.
8. **Loss of a trusted track** (it ends without a handoff):
   - last position in an `ENTRY` zone → *exit candidate*: no anchor, and the track's hold ends after `exit_grace_s`;
   - otherwise → a *still anchor* `{pos, t, until = t + still_max}` is added to the room.

### 4.1 ON rules (instant; R1, R3a, R3b, G1, G6)

An on-edge is emitted inside the input callback that caused it. It is never deferred to a tick, a gate or an agreement window.

| # | Evidence | Day | Night | Resulting phase |
|---|----------|-----|-------|-----------------|
| ON-1 | PIR rising edge, any room sensor | on | on | `PROBE` (or stays `OCCUPIED`/`STILL`→`OCCUPIED`) |
| ON-2 | xy birth classed `ENTRY` | on | on | `PROBE` (`OCCUPIED` if PIR-paired or handoff-confirmed) |
| ON-3 | xy birth classed `INTERIOR` | on if `day_on: anywhere` | **no on** (hold-only, 4.3) | `PROBE` |
| ON-4 | xy birth classed `MASK` | no on | no on | none |
| ON-5 | xy birth that is a handoff or still re-find of a trusted track | n/a: the room is already on | n/a | unchanged |
| ON-6 | nopos presence rising edge from clear (EP1 `mmwave`, FP300 presence) | on | on | `PROBE` |
| ON-7 | sensor link comes up already reporting PIR True or a live `ENTRY` target | on | on | `PROBE` |
| ON-8 (flag `night_walk_on`, default **off**, Q4) | an untrusted `INTERIOR` track at night reaches `confirm_travel_m` (1.5 m) net travel from its birth | n/a (ON-3 covers day) | on if the flag is set | `PROBE`, track becomes trusted |

ON-8 is a safety net for a wrong entry-zone edge (F9): a person walking from a mid-room birth crosses 1.5 m in about 1 s, and the bar ghost's whole drift span is 1.11 m. It is off by default because R3b says a mid-room birth cannot turn lights on.

Day vs night per room (G1). Every listed path is instant.

| Room | Day on paths | Night on paths | Why |
|------|-------------|----------------|-----|
| living_room (`bar_epp`) | ON-1, ON-2, ON-3 | ON-1, ON-2 | Day: 2.3 shows mid-room evening births that were plausibly people with no PIR. Masks still block ON-3 by day; they never block ON-1/ON-2. Night: all observed night entries (23:24, 00:13) came with a PIR rise. |
| upstairs / bedroom (`bedroom_epp`, once mapped) | ON-1, ON-2, ON-3 | ON-1, ON-2 | Night: every door and far-end entry had PIR. Bed births are re-finds (hold-only). |
| laundry (`laundry_ep1`) | ON-1, ON-6 | ON-1, ON-6 | No x/y, so a presence edge cannot be placed. G4 safe outcome: it turns on as a `PROBE` that releases quickly if no PIR follows. |
| future FP300 rooms | ON-1, ON-6 | ON-1, ON-6 | same as laundry |
| future presence-only sensor | ON-6 | ON-6 | G4: lights on, ghost cost accepted, never dark |

DLS 2 (G6): `_entry_ready`, `agree_window`, `night_gate`, `night_gate_starts`, `next_deadline` (night gate) and the radar/PIR agreement are deleted. `step_sensor_room` turns a core on-edge into `vacant/robot → people` on the same call. The robot and arrival rules stay as they are.

### 4.2 Ghost masks and entry zones (R3b, R3c, G5)

- Masks do only two things:
  - block ON-3 (day) and trust for `MASK` births;
  - revoke trust after `mask_dwell` at night.

  They never block a PIR on, an `ENTRY` birth, a handoff, or a re-find by day.
- A point inside both an entry zone and a mask is `ENTRY` (G5). The config validator warns when polygons overlap, so the owner sees it.
- At night, a re-find inside a mask does not count (4.0 rule 5.2), because M1 and M2 births are exactly what the ghosts do. Q2 asks whether anyone sits inside M2.

### 4.3 HOLD rules (R3d, R4)

A room stays on (`OCCUPIED`, `PROBE` or `STILL`) while **any** of these is true:

| # | Hold reason | Ends when |
|---|-------------|-----------|
| H-1 | a room PIR reads True | PIR False (EPP motion timeout 10 s) |
| H-2 | a live trusted track | track ends (4.0 rule 8) or is revoked (rule 7) |
| H-3 | a still anchor with `until > now` (confirmed visits only) | `until` passes, or a re-find consumes it. Each PIR rise in the room re-arms every anchor to `now + still_max`. |
| H-4 | `PROBE` timer: `last_on_event + probe` (unconfirmed visits) | timer passes |
| H-5 | exit candidate grace | `exit_grace_s` passes |
| H-6 | nopos: presence True **and** the visit saw a PIR rise **and** `now - last_pir < still_max` | presence False, or the cap passes |

Not hold evidence, for `xy` sensors, day or night:

- the device-wide `occupancy`, `static_presence`, `tracking_presence` and `mmwave_presence` entities;
- target speed;
- untrusted tracks.

These are logged and exported as metrics only. This removes the latched-static ghost (the bar held `occupancy` and `tracking` True from 23:07 to 07:27) as a hold path.

### 4.4 RELEASE rules

- When no hold reason is true, the room emits `release` and goes to `VACANT`. The consumer then runs its normal off delay. In DLS 2, `clearing` with `off_delay_night` 3 m for living. In legacy, DLS 1's presence off handling.
- No time-of-day edge causes a release or an on. At 07:00 and 23:00 only the classification of **new** births changes. Existing tracks keep the trust they were born with (R6 finding 2).
- There is no stuck rule, no `uncertain` state and no `static_distrusted` set for `xy` rooms. For `nopos` rooms, H-6 replaces both the night stuck rule and `DAY_STUCK`.

### 4.5 Device link and data faults

| Fault | Rule |
|-------|------|
| link down | All of that sensor's tracks end with no still anchor (no position known). If the room was on, it keeps its existing anchors and timers. If the room has no other sensor and no anchor, the room holds for `still_max` from the drop ("unknown-hold"). It is not released in under 3 min (the existing `UNKNOWN_DEGRADED_SEC`), and after 2 h it goes degraded-vacant (existing `DEGRADED_VACANT_AFTER`). |
| link up | No PIR-edge or birth is synthesized from initial states, except ON-7 (PIR True or `ENTRY` target already live), so a reconnect cannot turn on from a stale ghost. |
| `position_missing` (xy device, `tracking_presence` True, no valid pair for `position_missing_s`) | The device runs as `nopos` (PIR on; H-6 hold) until a valid pair arrives. Alert `presence_position_missing{sensor}`. |
| one axis only / (0,0) / NaN | Handled by 4.0 rules 1-2. These never create motion, a birth or a hold. |

### 4.6 Ghost-hold bound (R2, G2)

A ghost is a radar target with no person behind it.

| Path a ghost could take | Night outcome | Upper bound on lit time (before the consumer off delay) |
|-------------------------|---------------|------------------------------------|
| born `INTERIOR` or `MASK`, no PIR (every observed night ghost: M1 x16, M2 x1) | no on, no hold | **0** |
| born inside an entry zone, no PIR (not observed) | `PROBE` dim on; the unconfirmed cap revokes it | `unconfirmed_max` night = **5 min** |
| PIR-only cat trigger (5 per night observed at the bar) | `PROBE` dim on | `probe` night = **2 min after the last PIR rise** |
| ghost takes over a trusted track's slot (handoff) inside a mask | trust revoked by mask dwell | **5 min** (`mask_dwell`) |
| ghost takes over a trusted track's slot outside a mask, parked | stationary cap | `still_max` night (living **30 min**) |
| real person left unseen, leaving a still anchor | anchor expires | `still_max` night (living **30 min**, bedroom **90 min**) |

The consumer off delay is added to each (DLS 2 living night 3 m).

Both halves of G2 hold at the same time:

- A ghost alone never qualifies for trust at night, so it cannot hold. Every other path above is capped by a timer that only a PIR rise, a confirmed trusted track or a re-find can renew.
- A still sitter is never dropped. The confirmed visit leaves an anchor at the seat. The radar re-finds the seated person within the observed gaps (55 min max in the bedroom, 175 s in the living room), and each re-find renews the anchor. Each PIR rise renews all anchors. Tests J6-J9 and J10-J16 prove both with the same captured nights.

### 4.7 Timing budget (R1)

| Step | Budget |
|------|--------|
| ESPHome push (EPP update speed 0.3 s) | sensor side, about 0.3 s |
| x/y frame pairing (radar path only) | ≤ 0.1 s |
| core decision | ≤ 0.05 s, in the callback |
| publish: legacy OCC line (today on a 0.5 s tick; must wake on the edge) / DLS 2 brain event | ≤ 0.5 s |
| EA-1 to Lutron command start | about 0.3-0.5 s |
| total from the sensor event to the light starting to rise | **≤ 2 s** |

Legacy: the Poller must evaluate on the ESPHome callback (set `_wake`) instead of waiting for the next 0.5 s tick.

DLS 2: the adapter's 1 s `on_tick` motion window (`RadarTarget.sample`, `radar.moving`) is deleted. Births are detected in `on_state`.

The living profile `fade_in` (2 s) starts at the command, so the light rises visibly before 2 s.

## 5. Per-room instant-on summary (G4)

| Room | Sensor (class) | Named instant-on path | Zones and masks (sensor frame, m) | Data strength |
|------|----------------|-----------------------|-----------------------------------|---------------|
| living_room / LivingRoom | `bar_epp` (xy) | PIR rise (ON-1) day and night; entry birth (ON-2) day and night; interior birth (ON-3) day only | entry `bar_front` x -0.6..0.6 y 0.4..2.3; entry `far_side` x -2.6..0 y 3.4..6.0; mask M1 x -1.5..-0.8 y 0.75..1.4; mask M2 x 0.8..2.05 y 1.55..2.75 | M1/M2 strong (17 ghost births, one 8.3 h ghost). Entry edges are inferred from PIR births only: owner check. |
| upstairs (bedroom) once mapped | `bedroom_epp` (xy) | PIR rise; entry birth; interior birth by day | entry `door` x -2.7..-1.3 y 2.9..4.1; entry `far_end` x -0.2..2.4 y 4.5..6.2; bed area x 1.6..3.5 y 2.2..3.9 (no zone needed: re-finds) | door strong (6 PIR births); far_end owner check |
| laundry | `laundry_ep1` (nopos) | PIR rise; `mmwave` rising edge from clear | none possible (no x/y) | n/a |
| any future FP300 room | FP300 (nopos) | PIR rise; presence rising edge | none possible | n/a |
| a room with neither PIR nor x/y | presence-only | presence rising edge (`PROBE`) | none | G4: lights on, accept ghost cost |

No room is left without an instant-on path.

## 6. Failure modes

| # | Failure | Behaviour | Light outcome | Test |
|---|---------|-----------|---------------|------|
| F1 | Sensor offline (link down) while occupied | tracks end, anchors kept, unknown-hold `still_max`, degraded after 2 h | stays on; never dark on a drop | J24 |
| F2 | Sensor offline while vacant | no on possible from that sensor; other sensors still work | stays dark (no evidence); `presence_sensor_down` alert | J25 |
| F3 | ESP reboot / reconnect | initial states do not synthesize births or PIR edges (except ON-7); per-target and per-axis state is cleared | no ghost on from a reconnect | J26 |
| F4 | (0,0) parks, one axis only, NaN, `missing_state` | track ends; never a sample, birth, motion or hold | none | J17, J18, J19 |
| F5 | Target swap (slots trade people/ghosts) | handoff only within 1.0 m and 5 s; a jump over 1.2 m makes a new birth classed by position; mask dwell and stationary caps bound a ghost that takes over a trusted slot | ghost cost ≤ 5 min (mask) / ≤ still_max | J15, J16 |
| F6 | Cat walks in at night | radar birth outside an entry zone gives no on; PIR gives `PROBE` | dim on ≤ 2 min after the last PIR (R3e) | J12 |
| F7 | Cat inside an entry zone at night | `PROBE`, unconfirmed (a cat rarely travels 1.5 m net in the zone without PIR) | dim ≤ 5 min | J13 |
| F8 | Latched device static / occupancy (bar 12-02/03) | not evidence for xy sensors | none | J10 |
| F9 | Person enters without any PIR rise, born mid-room at night | no on from the birth (R3b). If the room is already on, a re-find holds it. With `night_walk_on` set, the person walking 1.5 m turns it on (ON-8). | Residual risk: every observed night entry had PIR, but if the entry zones are wrong and PIR misses, the person may be dark until their first PIR rise. Owner chooses via Q3/Q4. | J27 |
| F10 | Person enters with no PIR, stops within 1.5 m of the door, makes no PIR for 5 min | unconfirmed cap revokes the track; `release` | dims off after 5 min + off delay; the next movement turns it on instantly (ON-1). Residual risk. | J28 |
| F11 | Awake sitter continuously tracked, MAD < 0.10 m, no PIR for `still_max` (30 min living night) | stationary cap revokes | room releases. Residual risk; Q5 sets the cap. Data: an awake sitter made PIR rises every 1-7 min. | J9 |
| F12 | Person leaves without the radar seeing the exit | anchor expires after `still_max` | on up to 30 min (living) / 90 min (bedroom) in an empty room | J16 |
| F13 | Two people, one leaves | exit grace ends only the leaving track's hold; the other track or anchor holds | stays on | J8 |
| F14 | Robot vacuum (laundry, living) | unchanged robot rules in each consumer; robot evidence never feeds the core | as today | existing robot tests |
| F15 | DST change, midnight wrap | night window by local wall clock; elapsed holds by monotonic time | no change | J29 |
| F16 | xy device without position entities | runs as nopos with an alert; never raw tracking | PIR on; nopos hold | J20 |

## 7. Consumer changes

### 7.1 Legacy dls-presence (feeds DLS 1)

Delete:

- `RoomTracker` night stuck path (`cfg.night`, `stuckOnMin`), `tripped_night`, `restore_since`, `RESTORE_HOLD_SEC`, `restoreHoldSec`;
- the `nightPir` gate (`night_pir`, `night_keys` in `readings`);
- the night static reset (`request_static_reset`, `_take_static_reset`, `static_pending`, the `_gate_logged` notices).

Keep:

- connect-time static apply presses (owner decision 2026-12-02: ranges live in ESPHome);
- the daytime unknown and robot handling.

`EsphomeWatcher` forwards every raw state (binary, `target_N_*` numbers with unit) to `presence_core` in its callback. `Poller` publishes OCC from `RoomVerdict.occupied` and is woken on every on or release edge. The `src` field becomes `pir`, `entry`, `interior`, `nopos`, `still`, `probe` or `unknown`, so the DLS 1 log shows why a room is on.

rooms.json gains per-sensor `class`; zones and masks are read from the `presence:` and `sensors:` blocks of the house.yaml that already sits beside it on liesa. There is one copy of the polygons.

### 7.2 DLS 2 brain (G6)

- `occupancy.py`:
  - delete `_entry_ready`, `night_gate_starts`, `next_deadline` (night gate), `_refresh_static_trust`, `_default_static_deadline`, the stuck/`uncertain` path for sensor rooms, and `SensorReading.radar_at`/`pir_cleared_at` agreement bookkeeping;
  - `step_sensor_room` maps core verdicts:
    - on-edge → `people`, same call;
    - `release` → `clearing` (profile `off_delay`/`off_delay_night`);
    - any on-edge during `clearing` → `people`;
  - `room_has_presence` (restart re-read) asks the core: occupied if any live trusted track, PIR True, or a persisted still anchor is unexpired.
- `config.py`: drop `on_evidence`, `sensor_night.stuck`, `night_pir`, `evidence`, `static_trust`; add the `presence:` block and per-sensor `class`/`entry_zones`/`ghost_masks`; reject the removed keys.
- `dls2rt/adapter.py`: delete `RadarTarget.sample`, `radar.moving`, the 1 s motion window and the device-wide `reset_motion`; forward raw `target_N_*`, PIR and presence to the core from `on_state`. Keep the `ld2450_target` Loki log line (it is the evidence source for zone tuning).
- `state.py`: persist still anchors (`pos`, `until`) and visit confirmation per room, so a restart inside a sleeper's invisible gap does not drop the room (J23).
- Arrival, wake, robot, Home/Away latch, overrides: unchanged.

## 8. Review findings, each designed out or given a rule (R6)

| # | Finding (source) | Disposition | Test |
|---|------------------|-------------|------|
| 1 | (0,0) / missing coordinates never set `seen`; raw tracking resets the night timer (2.0.1 blocker) | Designed out: no night timer exists. (0,0)/None/NaN end the track (4.0 rule 2). `tracking_presence` is not evidence (4.3). | J17, J18 |
| 2 | Stationary target re-counts as motion at 07:00 (2.0.1 blocker) | Designed out: trust is fixed at birth; 07:00 only changes how new births are classed (4.4). | J21 |
| 3 | One-tick ESP occupancy drop clears the trip (2.0.1 blocker) | Designed out: no trip latch, and `occupancy` is not evidence for xy sensors. The night static reset is removed. | J22 |
| 4 | Sitter marked vacant after 10 min (2.0.1 blocker) | Designed out: no stuck rule; still anchors plus re-finds hold (4.3 H-3) and are proven on real sleeper gaps up to 55 min. | J6, J7 |
| 5 | Coordinate callbacks carry the other axis over (2.0.1 should-fix; 2.0.2 #1 stale pairing) | Rule 4.0.1: frame pairing within 100 ms; carry only within the same live track and ≤ 1 s; never across a deactivation, (0,0) or reconnect. | J18, J19 |
| 6 | Device-wide movement timer survives target deactivation (2.0.1 should-fix) | Designed out: all evidence is per track; deactivation ends the track at once (4.0 rule 2). | J19 |
| 7 | No-sensor devices fall back to raw tracking (2.0.1 should-fix) | Rule 3.3: declared class checked per connect; a missing pair → nopos + alert; never raw tracking. | J20 |
| 8 | Tests inspect private state (2.0.1 should-fix; 2.0.2 #10) | Rule 9.0: judge tests drive only the public input API and assert published OCC / DLS 2 occupancy events and light commands. | all J |
| 9 | Ghost qualifies the 500 mm median threshold across its 856-1964 mm drift (2.0.2 #2) | Designed out: motion thresholds do not grant trust. Trust comes from birth zone, PIR pairing or lineage. Confirmation needs 1.5 m net travel, above the 1.11 m drift. | J11 |
| 10 | Median bias; a slow cadence never qualifies (2.0.2 #3) | Designed out: no median window. Net travel is measured from paired samples, at any cadence. | J11 |
| 11 | `target_N_active` None ignored instead of retiring the target (2.0.2 #4) | Rule 4.0.2: unknown active ends the track. | J19 |
| 12 | `esp False` never clears the trip → daytime deadlock (2.0.2 #5) | Designed out: no trip. | J21 |
| 13 | A returning person who sits within 40 s never restores (2.0.2 #6) | Designed out: an on is instant on the PIR or entry birth. After that, a PIR-paired or confirmed visit holds by anchor. | J2, J7 |
| 14 | `nightPir:false` room with no position pair deadlocks in stuck (2.0.2 #7) | Designed out: PIR is never ignored; no stuck state. | J20 |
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
- Never read private fields.
- Clocks are injected. "Within 2 s" means the first OCC=1 / `people` event / light command timestamp is ≤ event + 2.0 s, and the core path is ≤ event + 0.5 s.
- Each test runs against both consumers through one parametrized fixture.

Replay fixtures: trimmed, secret-free extracts of `greatroom-capture.csv` (12-02 20:14 to 12-04 08:04). Commit them under `tools/dls-brain/tests/judge/fixtures/`. Where finer timing matters, use Loki `ld2450_target` rows.

| # | Name | Scenario | Expected |
|---|------|----------|----------|
| J1 | `night_pir_entry_lit_2s` | 02:00, living vacant and dark, bar PIR rises | OCC=1 / `people` ≤ 0.5 s core, light command ≤ 2 s (R1, G7) |
| J2 | `night_entry_zone_birth_lit_2s` | 02:00, no PIR, target born at (0.1, 1.2) in `bar_front` with x then y 40 ms apart | on ≤ 0.5 s after the y update (100 ms pairing included) |
| J3 | `day_interior_birth_lit_2s` | 15:00, target born at (-1.6, 3.0) (interior), no PIR | on ≤ 0.5 s |
| J4 | `night_pir_not_delayed_by_any_gate` | 23:30, PIR rise with no radar at all for 120 s | on at once; no 5 s agreement or 60 s gate anywhere; release only after `probe` 2 m |
| J5 | `nopos_laundry_night_on` | 03:00, laundry `mmwave` rises with no PIR; separately, a PIR rise | both on ≤ 0.5 s; the mmwave-only visit releases 2 m after (no PIR) |
| J6 | `bedroom_sleeper_replay_never_vacant` | bedroom replay 12-02 22:38 → 12-03 07:30 and 12-03 22:40 → 12-04 08:04 (person enters by the door with PIR, then bed re-finds with gaps up to 55 min) | room occupied continuously from the first entry to 07:00 both nights (R4, G7) |
| J7 | `still_sitter_30min_night` | 23:10, entry with PIR, walk 2 m, sit; track lost; re-births within 0.6 m of the seat every 3-10 min; no PIR for 35 min | never vacant over 35+ min (G7) |
| J8 | `two_people_one_leaves` | two confirmed tracks; A exits via `bar_front` and is lost; B is still, unseen, with an anchor | stays occupied; A's exit grace does not release |
| J9 | `stationary_cap_releases_parked_track` | confirmed track parked with MAD 0.03 m, no PIR, night, 30 min | released at `still_max`; a PIR at minute 29 re-arms and the room stays on |
| J10 | `bar_ghost_night_replay_no_on` | bar replay 12-02 23:00 → 12-03 07:00, room vacant at 23:00: M2 8.3 h ghost, `occupancy`/`static`/`tracking` latched True, 8 jumps up to 774 mm | never turns on; OCC stays 0 all night (R2, G7) |
| J11 | `ghost_drift_never_confirms` | synthetic ghost wandering x 0.86..1.96 with medians shifting across the span, at 0.3 s and 2.5 s cadences | never trusted, never on, never holds |
| J12 | `pir_only_cat_bursts` | bar replay 12-03 23:30 → 12-04 02:10 (PIR at 23:40, 23:43, 01:36, 02:00, 02:01, no radar) | each turns on ≤ 0.5 s; each releases ≤ 2 m after its last PIR rise; total lit ≤ 5 × (2 m + gap) |
| J13 | `ghost_born_in_entry_zone_bounded` | night, a stationary target born in `bar_front`, no PIR, lives 8 h | on, then released ≤ 5 m after birth; never re-on from the same track |
| J14 | `mask_births_never_on_or_hold` | 16 M1 births from the capture (night) and 3 by day | no on day or night; no hold |
| J15 | `handoff_onto_mask_bounded` | a confirmed person walks next to M2, the slot swaps onto a ghost inside M2 (handoff within 1 m / 5 s), the person leaves unseen | released ≤ `mask_dwell` 5 m after the swap |
| J16 | `undetected_exit_bounded` | confirmed visit, the person's track is lost mid-room, nothing more | released at `still_max` (30 m living night); ghost births at M1/M2 in that time do not re-arm |
| J17 | `zero_zero_and_one_axis` | an active slot reporting (0,0) for 10 min; one-axis updates only; x→0 arriving 2 s before y→0 | no sample, no birth, no on, no hold; `presence_samples_dropped_total` counts them |
| J18 | `stale_axis_not_paired` | x arrives, track deactivates, y arrives 3 s later on a new activation | no sample mixes the two; the new birth uses only the new frame |
| J19 | `deactivation_and_missing_active_end_track` | a trusted moving track; `target_1_active` → False, then another case with `missing_state`; another stationary slot remains | the track ends at that instant; the remaining stationary untrusted slot does not hold |
| J20 | `xy_device_without_positions_runs_nopos` | a bar connects exposing no `target_N_y`; `nightPir:false`-style config is rejected | alert raised; PIR turns on; tracking never holds; config loader rejects removed keys |
| J21 | `0700_does_not_reclassify` | an untrusted ghost alive across 06:59 → 07:01; also a vacant room with esp False for hours, then a 07:30 walk-in | the ghost stays untrusted, no on at 07:00; the 07:30 walk-in turns on ≤ 0.5 s |
| J22 | `occupancy_low_high_cycle_no_on` | vacant at night; device `occupancy` False→True→False→True with a stationary untrusted target | no on |
| J23 | `restart_inside_sleeper_gap` | DLS 2 restarts 20 min into a bedroom invisible gap | still occupied after the restart (persisted anchor) |
| J24 | `link_drop_while_occupied` | confirmed visit, the bar link drops for 10 min | stays occupied; degraded rules after 2 h as today |
| J25 | `link_down_while_vacant_alerts` | link down at night, vacant | no on; alert raised |
| J26 | `reconnect_no_synthetic_on` | reconnect delivering initial states with a ghost target live in M2 and PIR False | no on; the connect-time static apply press is seen on the mock client |
| J27 | `night_interior_walk_flag` | night, no PIR, a birth at (-1.6, 3.0) walking 2 m | flag off: no on (documented F9); flag on: on when travel reaches 1.5 m |
| J28 | `unconfirmed_entry_still_person` | night, an entry birth without PIR, stops within 1 m, no PIR for 6 min, then a PIR rise | released at 5 m (F10); the PIR rise turns on ≤ 0.5 s |
| J29 | `dst_and_midnight` | night window across a DST fall-back and the 23:59 → 00:00 wrap | timers keep their durations; classification follows local time |
| J30 | `metrics_scrape_is_read_only` | scrape `/metrics` 100 times during a `position_missing` episode | one alert log line; core state unchanged |

## 10. Rollout notes (not part of the implementation task)

- Build the core and tests first, then wire DLS 2 (shadow mode compares the old and new occupancy in Loki for two nights), then legacy.
- Deploy only through the normal Portainer stack path, after the owner says go.
- Optional later step, not relied on: copy the agreed polygons into the EPP firmware `polygon_entry_*` / `polygon_exclusion_*` and evaluate `entry_exit_event`. Also consider enabling `auto-clear_stuck_targets`. Both are ESPHome changes the owner makes.
- The bedroom joins as a sensor room only when the owner maps `bedroom_epp` to Upstairs. Until then, the bedroom config here is a template and J6/J23 run on the fixture.

## 11. Questions for the owner (data cannot settle these)

1. Bar EPP spot about 1.1 m left of and 1.1 m out from the bar cabinet (mask M1): is that a cat path or bowl, or a place people walk in from?
2. Bar EPP spot about 1.5 m right and 2.4 m out (mask M2, the 8-hour target on 12-02): is there a seat there?
3. Entry zones: do people enter the great room in front of the bar and from the far side about 3.5-6 m out, and is the bedroom's far end (5-6 m from the shelf) a bathroom or closet door?
4. ON-8: may a night target born mid-room that walks 1.5 m turn lights on (a safety net against a wrong zone edge, at the cost of a cat sometimes doing it)?
5. Is 30 min with no PIR and no movement a safe longest still-sit for the living room at night (90 min for the bedroom)?
