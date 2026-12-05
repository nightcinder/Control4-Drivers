# Presence night-path rewrite: design spec

Status: design only (no code), v4.3. Branch `night-rewrite-spec` from `dls2-core` b5deb13. Date 2026-12-05.

v4.3 adds the owner rulings of 2026-12-05 (OR16-OR18, section 0.4): restart recovery, curtains in go-live scope, and the shadow hand-hold rule. v4.2 adds the owner's two-instance cutover ruling (OA9, section 10.1). v4.1 applies the owner's answers of 2026-12-04 22:33 to the v4 open items (OA1-OA8, section 0.3).

v4 applies the owner rulings of 2026-12-04 (second set, OR1-OR15 below) and removes every sensor workaround that the DLS 2 workaround audit found still alive in the night build (Appendix C). Where v4 and v3 differ, v4 wins. Build A of the night A/B goes forward; the spec ambiguities that its blind review found are resolved in 4.3, 4.4 and 8.2.

## Changes from v3

Where an item below names DLS 1, rooms.json or "both consumers", v4.1 replaces it (see Changes in v4.1).

1. New standing rule: DLS follows the sensors. A sensor problem is fixed on the sensor, never worked around in DLS. No per-room special case in code (OR1).
2. Laundry exception removed. The old section 5 is gone. Laundry follows its sensor class like every room. EP1 problems go to the sensor fix list (OR5, Appendix B).
3. Every sensor must declare its class, in house.yaml and in rooms.json. A room or sensor without a class is refused. The legacy fallback tracker is deleted (OR6).
4. A missing declared entity no longer gives a PIR-only fallback. The sensor counts as down (3.2, 4.4).
5. Startup, restart and power recovery: no saved lit flag. DLS reads real light levels and real sensor presence (OR7, 4.3).
6. Dropped sensor: after 3 min the room runs its schedule, as a room without a sensor does. This replaces the lit holds on `link_down` / `unknown` and the 2 h degraded timeouts in both consumers (OR8, 4.4).
7. A list of what may turn a light on (OR3, 4.1).
8. A PIR return during the off delay fades the lights up gradually. No instant jump and no redundant command (OR10, 4.2).
9. The `/arrival` endpoint forces household Home for 15 min in both consumers. Arrival lighting stays (OR9, 7.3).
10. A broken or offline light is never disabled in config. It is unavailable while offline and falls back into line when it returns. The Living Room Lamp goes back under DLS 2 (OR11, 7.5).
11. dls-presence no longer replays radar numbers or presses the static Apply buttons on connect (OR12).
12. Lux comes from each room's own sensor; no lux entity in config. An Open-Meteo outdoor estimate replaces the outdoor station and the sun-angle fallback before go-live (OR13, 7.4).
13. Upstairs (master bedroom) uses the Bedroom EPP all day and all night (OR14).
14. Go-live is whole house, go or no-go (OR15, section 10).
15. The DLS 2 wake quiet-end rule (v8 8.3), which the night build dropped, is kept by the port (7.3).
16. Neon review of Build A: the BLOCKER and the two MAJOR link findings are resolved as rules (8.2).
17. J13 Laundry golden is withdrawn; the judge author replaces it with a generic `nopos` test (9).

## Changes in v4.1

1. DLS 1 is out of scope. Every requirement on the legacy OCC consumer is removed: its room rules, rooms.json classes, alerts, `0 schedule`, fault clocks and DLS 1/DLS 2 parity. dls-presence stays only where DLS 2 depends on it: household Home/Away, `/arrival` (forced Home 15 min) and the robot input (OA1, 7.1).
2. OR6 now covers house.yaml only. The rooms.json `sensors` block is dropped (OA1, OA8).
3. Fallback schedules: Laundry has none; while its sensor is down DLS 2 does nothing automatic there. Living Room falls back to its DLS 1 schedule hours, copied into house.yaml at port time. The loader no longer requires `hours` on a sensor room; a sensor room without `hours` has no fallback (OA2, 4.4, 5).
4. General rule: lights coming back for a returning person always fade gradually, with the 30 s drift fade. This covers the off-delay return and the v8 grace restore (no 1 s jump) (OA3, OA4, 4.2).
5. Daylight chain: room lux, then the Open-Meteo radiation estimate, then the sun-position curve computed locally. The "factor 1.0" proposal is withdrawn (OA5, 7.4).
6. A room's sensors are one fused source. The room goes to its schedule only when all its sensors are down (OA6, 4.4).
7. Late start inside the wake window comes up at the wake level for that moment, with no fade replay. The "skip today's wake" text is removed (OA7, 4.3).
8. Judge cases that test only the legacy consumer are withdrawn (9). The Open for owner list is empty (11.1).

## Changes in v4.2

1. Cutover runs two presence services side by side (OA9, 10.1). The deployed dls-presence is frozen and keeps feeding DLS 1 until go-live, then is retired. The DLS 2 presence service is a separate new instance with the legacy consumer deleted, not kept for compatibility.
2. Both instances connect to the same ESPHome sensors. A port task confirms each sensor accepts the second API client (10.1).
3. Household polling (UniFi, Life360) runs in both instances. `/arrival` points at the DLS 2 instance; the old instance is left as it is.
4. Text that assumed one shared dls-presence is changed: Scope, 7.1, 10.

## Changes in v4.3

1. Restart recovers the last saved state and fast-forwards to the current time, with no replay of missed commands. Real light levels and live presence still win; the saved state only supplies running timers and holds. A still-running off delay continues with its holds; one that expired while down gives a vacancy fade now. No state file: the v4.2 rule (OR16, 4.3). This amends OR7's "no saved state".
2. Shadow keeps no state file: in-memory state across brain rebuilds, a fresh start on a process restart (OR16, 4.3).
3. Shadow never records a hand hold from its own unsent commands after a Control4 reconnect (OR18, 4.3).
4. 4.3 step 5: a sensor counts as down when it has not connected by the 30 s start-up ceiling, not "from the moment of start" (REVIEW-OPUS-2 MINOR 2).
5. Curtains are in DLS 2 go-live scope and go-live retires DLS 1 completely (OR17). New section 7.6 (curtain module): DLS 1 curtain behaviour ported, glare from Open-Meteo direct radiation and sun position per window. Scope, 7.2, 10 and 10.1 adjusted. In `docs/dls2-brief.md`, cutover item 7 and CHECK 5 are withdrawn.
6. New judge targets: J21 (restart recovery), J22-J27 (curtains) (9).
7. Curtain answers (OR19, 7.6): openness is sent as the Control4 level, 1:1; a hand move is a hold until the next `open_at` / `close_at` boundary and glare does not override it; the cooldown, minimum change and daily cap are removed; nothing is sent while the Automation switch is off. J25 is now `curtain_hand_hold`. Open for owner is empty again (11.1).
8. Curtain follow-ups (OR19 items 5-7, REVIEW-OPUS-3, 7.6):
   - a hand move is an uncommanded report of exactly 0 or 100 that differs from the current target; the 5-point margin is gone and a 60 s guard after each send receipt stays;
   - a hand hold that ended while DLS 2 was down re-sends the scheduled target on restart (m2);
   - after a process start, curtains send nothing until the first Open-Meteo reading arrives; clear-sky DNI applies only to data older than 6 h (M1);
   - the last sent level is cleared when Curtain Automation turns On (m3); a command with no send receipt expires after 2 min and is cleared when Curtain Automation turns Off (m4); reported levels outside 0..100 are ignored and logged (m7);
   - Appendix B S12 (curtain calibration) is done;
   - new section 7.7: actuator protocol additions for curtains (`CWATCH`, `CUR`, `CL`, `C` lines, the Curtain Automation property); new judge and c4sim targets J28-J31 (9).

## 0. Owner rulings

### 0.1 Rulings of 2026-12-04, second set (binding)

| ID | Ruling |
|----|--------|
| OR1 | DLS follows the sensors. Sensor problems are fixed on the sensor, never worked around in DLS. No per-room special cases in code. |
| OR2 | Presence is authoritative. Presence means room sensors now, a BLE proxy later, and household Home/Away. |
| OR3 | Only these may turn a light on: presence; the robot; power recovery; schedules (wake included); Lutron dimmers and keypads (manual). Arrival lighting stays (OR9). Scenes may come later as a full hold until disabled; that is future work and is not built now. |
| OR4 | A presence-only sensor class (no PIR) may turn lights on from a presence rise. Kept generic; no such sensor is owned today. |
| OR5 | Laundry has no exception anywhere. It follows its sensor class. EP1 problems (slow, PIR sees the hallway) are sensor fixes. |
| OR6 | Every sensor declares its class. Unclassed rooms and sensors are refused in house.yaml. (The rooms.json half is dropped by OA1.) |
| OR7 | At startup, restart and power recovery there is no saved lit flag and no guessing. DLS reads the real light levels and the real sensor presence. Lights on and presence: the lit period continues. Otherwise the room is not lit and needs a normal start. After a late start, the house comes up in the state that is right for the current time. A missed wake fade is never replayed. |
| OR8 | A dropped sensor gets a 3 min grace. Then its room runs its scheduled lighting, as a room without a sensor does. When the sensor returns, the room goes straight back to sensor rules. |
| OR9 | Keep the `/arrival` endpoint (Tailwind garage close, phone shortcut). It forces household Home for 15 min. Keep arrival lighting. A phone takes minutes to join the house Wi-Fi; a BLE proxy may replace this later. |
| OR10 | A PIR return during the off delay fades the lights back up gradually to target. No instant jump. |
| OR11 | DLS never disables a light for being broken. An offline light is unavailable and falls back into line when it returns. No per-light `enabled: false` for this. |
| OR12 | The EPP radar keeps its range and sensitivity across a reboot (tested 2026-12-04). dls-presence stops the `numbers` replay and `applyStatic` on connect. |
| OR13 | Each room's lux comes from its own sensor. No lux entity is named in config. An Open-Meteo outdoor estimate is the daylight fallback. It replaces the outdoor station and the sun-angle fallback, before go-live. |
| OR14 | Upstairs (master bedroom) uses the Bedroom EPP all day and all night. |
| OR15 | DLS 2 go-live is whole house, go or no-go. Not room by room. |

### 0.2 Earlier rulings still in force

- O1: the sensor's own presence output is the authority. If the sensor no longer sees a person, the room is vacant and the lights go off after the consumer's normal off delay.
- O2: a ghost target, or a static latch that holds a room, is a sensor tuning problem (Appendix A). DLS has no ghost handling and adds no timers or caps on top of the sensor.
- O3: for `xy` rooms only a PIR rise turns lights on, day and night. Radar and static never turn a room on. No time caps. No timer drops a still person. No entry zones. No position-specific rules in DLS. (The v3 Laundry carve-out in O3 is withdrawn by OR5.)

### 0.3 Owner answers of 2026-12-04 22:33 (binding)

| ID | Answer |
|----|--------|
| OA1 | DLS 1 is out of scope entirely. No requirement on the legacy OCC consumer. Presence-service work is kept only where DLS 2 depends on it: household Home/Away, `/arrival` forced Home 15 min, and the robot input (in the new DLS 2 instance, OA9). |
| OA2 | Laundry has no fallback schedule. While its sensor is down DLS 2 does nothing automatic there: no on, lights left as they are; keypads still work. Living Room falls back to its old (DLS 1) schedule. A sensor room without `hours` simply has no fallback. |
| OA3 | Lights coming back for a returning person always fade gradually. This includes the v8 grace restore (return within 120 s of vacancy). No 1 s jump on any presence return. |
| OA4 | The return fade is the 30 s drift fade. |
| OA5 | Daylight chain: room lux, then the Open-Meteo radiation estimate, then the sun-position curve. The sun curve is a local calculation, never missing, and is not a sensor workaround. (As in DLS 1, which uses the sun curve when cloud data is missing or older than 6 h.) |
| OA6 | A room's sensors are one fused source. The room falls back to its schedule only when the fused source cannot answer (all its sensors down). While any sensor is up, the room uses the sensors that are up. |
| OA7 | Late start: come up in the state that is right for the current time. A restart inside the wake window comes up at the wake level for that moment, with no fade replay. Outside it, the normal present-time state. |
| OA8 | Kept: an unknown declared entity makes the sensor down; the Automation-on walk-in counts as a presence on. Dropped: `hours` required on every sensor room; the rooms.json `sensors` block. |
| OA9 | Cutover runs two presence services side by side. The deployed dls-presence is frozen and keeps feeding DLS 1 untouched until go-live, then is retired. The DLS 2 side is a separate new instance with no legacy or DLS 1 code path: the legacy consumer is deleted from the new code, not kept for compatibility. Both connect to the same ESPHome sensors (ESPHome allows several API clients per device). Household polling (UniFi, Life360) runs in both. `/arrival` points at the DLS 2 instance; the old one is left as it is. |

### 0.4 Rulings of 2026-12-05 (binding)

| ID | Ruling |
|----|--------|
| OR16 | Restart (amends OR7). On start DLS recovers from the last saved state and fast-forwards to the current time, skipping the commands in between. Real light levels and live sensor presence still win; the saved state only supplies running timers and holds (off delay and its start, held scene or hand, wake and fade position, fallback mode). Lights off now: not lit, whatever was saved. Presence now: lit, holds kept. Lights on, no presence, and a saved off delay still running at the current time: it continues for its remaining time, holds included. Saved off delay already expired while down: vacancy fade now, holds cleared. No or unreadable state file: the v4.2 behaviour. Wake and fades jump to their present-time position. Shadow keeps no state file. |
| OR17 | Curtains (the Den West and Lounge curtains, both in the Downstairs room today) are in DLS 2 go-live scope. Go-live retires DLS 1 completely. DLS 1 curtain behaviour is ported where the owner wants it. DLS 1's sun-time and cloud-cover glare is replaced by Open-Meteo direct radiation and the sun position per window: glare is high direct radiation with a low sun on that window. |
| OR18 | Shadow must not record hand holds from the difference between its own unsent commands and the real lights after a Control4 reconnect. |
| OR19 | Curtains (answers of 2026-12-05 09:40). (1) DLS 2 sends openness as the Control4 level, 1:1 (DLS 1 sent the Den West curtain openness 25 and it reported level 26). No `open_level` / `closed_level` keys. Wrong curtain ends are a SwitchBot calibration fix, not a DLS mapping. (2) DLS 2 reads curtain position. A position change it did not command is a hand hold that lasts until the next `open_at` or `close_at` boundary; then the schedule takes over. Glare does not override a hand hold. (The owner moves a curtain by hand, fully open or fully closed, when DLS failed to act in time.) (3) No cooldown, no minimum change, no daily cap. Only the glare trip and release hysteresis stays. (4) Nothing is sent while the main Automation switch is off. The separate Curtain Automation switch stays. (5) 12:00: a hand move only ever sends a curtain to 100 or 0; so a hand move is an uncommanded report of exactly 0 or 100 that differs from the current target, and any other report is feedback. (6) 12:00: when a hand hold ended while DLS 2 was down, the scheduled target is re-sent on restart. (7) Both curtains were recalibrated on 12-05; Control4 reports 100 at fully open. |

## Scope

The room-occupancy decision for every sensor room in DLS 2: `tools/dls-brain/dls/occupancy.py`, the shared core `tools/dls-brain/dls/presence_core.py`, the ESPHome adapter `tools/dls-brain/dls2rt/adapter.py`, and the DLS 2 parts that OR7, OR8, OR9, OR11, OR13 and OR16 touch (startup and restart, fallback, arrival, lights, daylight). Also in scope: the curtain module (OR17, 7.6), so that go-live retires DLS 1 completely.

Out of scope (OA1, OA9): DLS 1 and the deployed dls-presence that feeds it. That instance is frozen at its deployed version and is not changed by this work. DLS 1 runs until go-live and is then retired completely, curtains included (OR17). In scope instead is a new, separate DLS 2 presence service: household Home/Away, `/arrival`, and the robot input, with no legacy or DLS 1 code path (7.1, 10.1).

This is a rewrite. It replaces the night stuck rule, the night trip latch and its 60 s restore hold, the night PIR gate, the night static reset, DLS 2 `on_evidence` (`agree_window`, `night_gate`), the stuck and `uncertain` path, static trust, and the degraded holds and timeouts. The 2.0.1/2.0.2 patches (1546f7d, 5b97844) are not a base for this work. No rule here delays an on.

## 1. Requirements

| ID | Requirement (short) | Where met |
|----|---------------------|-----------|
| R1 | Lights on within about 2 s of a real person's first PIR rise, any hour. Nothing on the on-path waits. | 4.1, 4.6, J1, J2 |
| R2 | Radar ghosts must not turn an empty room on, and a ghost alone must not hold it. | On: PIR-only on (4.1), J3, J9. Hold: sensor tuning (Appendix A); the cost is stated in 6. |
| R3a | PIR turns lights on instantly, day and night. For `xy` rooms it is the only presence on path. | 4.1 |
| R3b | Radar, device static and device occupancy never turn an `xy` room on, at any hour. No entry zones. | 4.1, J3, J9 |
| R3c | No position-specific rule in DLS. | 3.1: the core takes no coordinates |
| R3d | Hold evidence counts only inside the room's current lit period. | 4.2, J3 |
| R4 | No timer drops a person sitting or lying still. | 4.2, J4, J5 |
| R5 | No per-room special case in code. Every room follows its sensor class. | 3.2, 5, J13 |
| R6 | Every 2.0.1 and 2.0.2 review finding designed out, ruled, or moot. Every surviving audit workaround removed or moved to a sensor fix. | 8, Appendix C |
| R7 | DLS 2 only (OA1); DLS 2 `night_gate 60s` replaced. | 7 |
| R8 | Works with today's sensors and grows with new ones (FP300, presence-only, BLE proxy later). | 3.2, 5 |
| R9 | Startup and power recovery read real state; saved state only supplies running timers and holds, fast-forwarded to now (OR16). | 4.3, J16, J21 |
| R10 | A dropped sensor never holds lights; when all of a room's sensors are down for 3 min, the room runs its schedule, or nothing automatic if it has none. | 4.4, J10 |
| R11 | Every v8 lighting behaviour the owner asked for is kept: wake with the 15 min quiet end, fades, schedules, hand overrides, robot rules, household Away. | 7.3 |
| R12 | Curtains run in DLS 2 from go-live, so DLS 1 retires completely. | 7.6, 7.7, J22-J31 |
| G1-G8 | Binding gap fixes from the brief check. | G1 moot (no Laundry exception), 6 (G2), 3.2 (G3, G4), G5 moot (no entry zones), 7.2 (G6), 9 (G7), RESULT.md (G8) |

## 2. Evidence used

All numbers come from data read on 2026-12-04. Nothing was written on liesa.

### 2.1 Sources

- `greatroom-capture.csv` on liesa (`automation-pollers/dls-presence-data`), 2026-12-02 20:14 to 2026-12-04 08:04, 206,009 rows. Bar EPP the whole span; Bedroom EPP from 12-02 22:38.
- Loki `{job="dls2", stream="sensor"}` (`pir`, `presence`, `ld2450_target` rows).
- Live entity lists and settings, read over the ESPHome native API (no writes).
- The 2.0.1 review, the 2.0.1 fix result and the 2.0.2 Neon review (each job's RESULT/review file).
- `greatroom-fan.csv`, beside the capture CSV, from 2026-12-04 16:14 ET (Appendix A).
- The DLS 2 workaround audit of v8 and the night build (Appendix C) and the blind review of night builds A, B and C (8.2).
- Owner reboot test of 2026-12-04: the EPP radar keeps its range and sensitivity across a reboot (OR12).

### 2.2 What each sensor has

| Sensor | Room | Device | Class | PIR entity | Presence entity | Settings today |
|--------|------|--------|-------|------------|-----------------|----------------|
| `bar_epp` (Bar EPP) | Living Room (great room) | Everything Presence Pro (LD2450 + PIR), Ethernet | `xy` | `motion` | `occupancy` | static range 8.5 m, `stuck_target_timeout` 3, `auto-clear_stuck_targets` off, exclusion zones empty |
| `bedroom_epp` (Bedroom EPP) | Upstairs (master bedroom), all day and night (OR14) | Everything Presence Pro, Wi-Fi | `xy` | `motion` | `occupancy` | static range 6.0 m, static and occupancy timeouts 300 s, sustain sensitivity 9 |
| `laundry_ep1` (Laundry EP1) | Laundry | Everything Presence One (SEN0609) | `nopos` | `pir` | `mmwave` | sensor fixes open (Appendix B) |
| Aqara FP300 (future) | n/a | PIR + 60 GHz mmWave | `nopos` | PIR | presence | n/a |

Both EPPs also expose `target_N_x/_y/_active`, `tracking_presence`, `mmwave_presence`, zone and polygon entities. The core does not use them. x/y may still be logged to Loki and metrics as tuning evidence.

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
- The 23:07:41 start had no PIR for 16 min. It cannot light the room. The 23:24 PIR rise starts a lit period, and from then on the room stays lit while the sensor says present (section 6).

### 2.5 Still people the sensor misses

| Case | Longest no-target gap | Longest `occupancy` False gap |
|------|-----------------------|-------------------------------|
| Bedroom sleeper at about 4 m, night 12-02/03 | 55 min | 39 min |
| Bedroom sleeper, night 12-03/04 (after the 300 s timeout tuning) | 44 min | 26 min |
| Great-room evening sitter, 12-03 21:50-22:30 | 175 s | 110 s |

Under O1, when `occupancy` reads False and PIR is False, the room releases. These gaps are a sensor sensitivity and aim problem for the owner to tune (Appendix A). A seated, awake person re-fires PIR every few minutes (bar PIR at 22:01, 22:03, 22:04, 22:08, 22:10, 22:17, 22:19, 22:24 in that window), and a person who wakes up trips PIR. With the Bedroom EPP now driving Upstairs (OR14), the bedroom gaps must be tuned out before go-live (Appendix B).

Bedroom far end (4.5-6 m from the shelf): from the builder plan notes the master bath and walk-in closet doors are on the south side of the master bedroom. The exact wall is unconfirmed. v4 uses no positions, so this is context only.

## 3. Architecture

### 3.1 The core

A pure module `tools/dls-brain/dls/presence_core.py`, used by DLS 2. No I/O and no wall-clock reads: every call takes `now`.

- Inputs (the only way state changes):
  - `on_binary(sensor, entity, value, t)` for the declared PIR and presence entities (value `True`, `False` or `None` for unknown);
  - `on_link(sensor, up, entities, t)` (`entities` is the set the device reported at connect; empty or `None` when down);
  - `start(rooms_lit, t)` once at startup, with the real light state per room (4.3);
  - `tick(t)` (it only ends the 3 min drop grace of 4.4; it never emits an on).
- Output per room: `RoomVerdict(mode, occupied, reason)`.
  - `mode` is `sensor` or `fallback` (4.4).
  - `reason` is one of `pir`, `presence`, `link_down`, `unknown`, `fallback`, `vacant`.
  - An `edges` list (`on`, `release`, `to_fallback`, `to_sensor`) that the caller publishes at once.
- The core fuses a room's sensors into one source (OA6): an on-edge from any up sensor counts; the room holds while any up sensor reports PIR or presence True; it releases when every up sensor reports both False.
- The core takes no coordinates and no target numbers.
- The core has one timer: the 3 min drop grace (OR8). It is a fault rule, not a stillness timer.
- DLS 2 keeps its own transport, off delay, robot, arrival, wake and Home/Away logic around the core.

### 3.2 Sensor classes (OR4, OR6, R8)

Every sensor declares its class in house.yaml. The class is never inferred. A sensor without a class, or a room that lists such a sensor, is refused at load. The loader logs and alerts the reason; the other rooms run.

| Class | Sensors | Required entities | On path | Hold entities |
|-------|---------|-------------------|---------|---------------|
| `xy` | EPP (`bar_epp`, `bedroom_epp`) | PIR + presence entity | PIR rise only | PIR, presence entity |
| `nopos` | EP1 (`laundry_ep1`), future FP300 | PIR + presence entity | PIR rise; presence rise from clear | PIR, presence entity |
| `nopos-nopir` | future presence-only sensor (OR4) | presence entity | presence rise from clear | presence entity |

- The class name `xy` is kept for continuity. It means "PIR-only on".
- The classes are generic. No room, sensor ID or device name appears in code (OR1). Laundry is a `nopos` room like any other (OR5).
- Presence entity for EPPs: `occupancy`, not `static_presence`. `occupancy` is the device's own combined room verdict with the owner-tunable occupancy timeout, and it is the entity the evidence in 2.3-2.5 was measured on. The entity is a per-sensor config value, so the owner can switch to `static_presence` without a code change.
- A future BLE proxy (OR2) joins as a new class with its own declared entity. v4 builds no hook for it.

**Missing entity (replaces the v3 PIR-only fallback).** On every connect the adapter checks the device's entity list against the declaration. If any declared entity is missing, the sensor is **down** for this connection: it gives no on and no hold, `presence_capability_missing{sensor}` is raised once per connect, and the room follows the dropped-sensor rule (4.4). The same holds when a declared entity reports unknown (OA8). The core never falls back to `tracking_presence`, `mmwave_presence` or a partial set of roles. A sensor with no usable role therefore can never release a lit room on its own (Neon BLOCKER, 8.2).

**One declaration per sensor.** A sensor is declared once, by ID, and rooms reference it by ID. The loader refuses two declarations with the same host. Alerts and logs name the sensor ID.

### 3.3 Config shape (house.yaml)

```yaml
sensors:
  bar_epp:     { host: <bar_epp_ip>,     class: xy,    pir: motion, presence: occupancy }
  bedroom_epp: { host: <bedroom_epp_ip>, class: xy,    pir: motion, presence: occupancy }
  laundry_ep1: { host: <laundry_ep1_ip>, class: nopos, pir: pir,    presence: mmwave }
rooms:
  living_room:
    source: sensor
    sensors: [bar_epp]
    hours: <DLS 1 hours>      # fallback while all sensors are down (4.4); copied at port time
    daylight: { dark: 2, bright: 12, own_light: [...] }   # lux from bar_epp; no lux key
  upstairs:
    source: sensor            # was assumed in v8 (OR14)
    sensors: [bedroom_epp]
    hours: "sunset-60..22:30" # the v8 assumed hours, now the fallback schedule
    wake: { days: [mon, tue, wed, thu, fri], ramp: 30m, level: 15, hold_until: "07:45" }
  laundry:
    source: sensor
    sensors: [laundry_ep1]    # no hours: no fallback (OA2)
    robot: { name: Laundry, dark: 18, level: 35 }          # lux from laundry_ep1; no lux key
outdoor_estimate: { dark: <lux>, bright: <lux> }           # Open-Meteo (7.4)
```

- `hours` on a `source: sensor` room is optional. With `hours`, the room runs that schedule while all its sensors are down. Without `hours`, the room has no fallback (4.4).
- **Port task:** Living Room fallback hours = its DLS 1 schedule hours, to be copied into house.yaml at port time. They were not found in the repo's DLS 1 driver or c4sim configs (only test fixtures, which are not the live Rooms JSON).
- Lights are listed as in v8, without `enabled: false` for broken lights (7.5).
- The core has no tunable values. Off delays stay in DLS 2 (profile `off_delay` / `off_delay_night` / `off_delay_held`).

### 3.4 Removed keys and mechanisms

The config loader rejects each key below with an error that names the key and says it was removed by this rewrite. It rejects a removed key wherever it appears (root, sensor, room or profile), and it raises a config error, not a crash, when `sensors` or `rooms` is not a mapping.

- house.yaml, pre-v1: `on_evidence` (`agree_window`, `night_gate`), `sensor_night` (with `stuck`), `night_pir`, `evidence`, `static_trust`, `track`.
- house.yaml, v1: `entry_zones`, `day_on`, `probe`, `unconfirmed_max`, `still_max`, `mask_dwell`, `exit_grace_s`.
- house.yaml, v2: the whole top-level `presence:` block and each of its keys (`night`, `frame_ms`, `jump_max_m`, `pir_pair_s`, `confirm_travel_m`, `reacq_radius_m`, `handoff_s`, `moving_min_m`, `move_window_s`, `no_evidence_grace_s`, `position_missing_s`, `long_hold_alert`); per-sensor `static` and `targets`; per-room `presence.ghost_masks`.
- house.yaml, v4: profile `uncertain_off`; `outdoor_lux`; `daylight.lux`; `robot.lux`; a light's `enabled` key.
- house.yaml, v4.3: a curtain's `open_level` and `closed_level` (OR19).
- Environment (DLS 2): `DLS2_TRACK_DISTANCE_M`, `DLS2_TRACK_WINDOW_S`, `UNKNOWN_DEGRADED_SEC`, `DEGRADED_VACANT_AFTER`. A set variable is logged as removed and ignored.

Removed mechanisms (listed once here): tracks, trust and birth classes, frame pairing, slot handoff, still anchors, adoption, visit confirmation, moving-exit and exit-evidence close rules, the no-evidence grace, the long-hold alert, the cross-room handoff hook (C-3), ghost masks, entry zones, position_missing handling, the fresh-static rule, the `PROBE` / `STILL` phases; and in v4: the Laundry room-ID exception and its frozen constants, the agreement window, the night gate, the stuck timers and trip, the `uncertain` state and `uncertain_off`, static trust and its radar re-stamp, the second-signal evidence list, the whole-device missing-state gate, the PIR-only capability fallback, the lit hold on link loss or unknown, the 180 s degraded step, the 2 h degraded vacancy, the persisted lit flag, the outdoor station daylight fallback, and per-light `enabled: false`. (The sun-position curve stays as the last step of the daylight chain, OA5. The legacy fallback tracker and connect-time radar replay live in the out-of-scope DLS 1 path, 7.1.)

## 4. Event rules

### 4.1 What may turn a light on (OR3, R1, R3a, R3b)

Only the sources in this table may turn a light on. Any other path that turns a light on is a defect.

| Source | What it covers (v8 transition) |
|--------|--------------------------------|
| Presence | a room sensor on-edge (ON-1, ON-2 below): walk-in, grace restore, PIR return during `clearing` (4.2), on from off while the room is occupied, and the Automation-on walk-in for a room whose lit period started from presence (v8 9.4); household Home: assumed-room Home edge and `away_lamp` (v8 8.2) |
| Arrival | the `/arrival` endpoint and the house Away to Home edge after dark (OR9, 7.3) |
| Robot | robot on in a dark room (v8 8.5) |
| Power recovery | the startup rule (4.3) and a light that returns from offline (7.5) |
| Schedules | wake (v8 8.3), hours start in an assumed room, and the fallback `hours` of a sensor room whose sensors are all down (4.4) |
| Manual | Lutron dimmers and keypads, including keypad scene calls and the `hand: level` re-on (v8 6) |
| Scenes (future) | a scene as a full hold until disabled. Not built in v4. |

Presence on-edges. An on-edge is emitted inside the input callback that caused it. Never deferred to a tick, a gate or an agreement window.

| # | Evidence | Classes | Day | Night |
|---|----------|---------|-----|-------|
| ON-1 | PIR rising edge (False to True) | `xy`, `nopos` | on | on |
| ON-2 | presence rising edge from clear (False to True) | `nopos`, `nopos-nopir` | on | on |

Never an on in an `xy` room, at any hour:

- device `occupancy`, `static_presence`, `tracking_presence` or `mmwave_presence` rising;
- any radar target.

Never an on in any class:

- a link coming up, a reconnect, a restart, or initial states (even PIR True). After each connect the first value of each entity is a baseline, never an edge (4.3);
- `None` to `True` (unknown to known);
- any input from a sensor that is down (4.4).

### 4.2 HOLD and RELEASE (R3d, R4, OR10)

A **lit period** starts at an on-edge and ends at the release edge.

| Rule | Condition | Result |
|------|-----------|--------|
| HOLD | inside a lit period, and PIR True or the presence entity True | room stays occupied; `reason` = `pir` or `presence` |
| RELEASE | inside a lit period, PIR False and the presence entity False | emit `release`; the core room is vacant |
| no hold outside | no lit period | PIR True alone does nothing until it rises; presence True does nothing until it rises from clear (`nopos`, `nopos-nopir`) or ever (`xy`) |

- After `release` DLS 2 runs its normal off delay (`clearing` with `off_delay` / `off_delay_night` / `off_delay_held`).
- **A returning person: lights always fade back gradually (OR10, OA3, OA4).** This is a general rule for every presence return: an on-edge during `clearing`, and the v8 grace restore (a person seen during the vacancy fade or within 120 s after it). The room returns to `people` at once, but no light jumps:
  - a light already at its target gets no command;
  - a light below its target rises to it by one 30 s fade (the drift fade) on the normal lane;
  - the grace restore keeps its v8 choice of level (snapshot, or the current target when the curve moved more than 10 points) and its re-adopted overrides; only its fade changes, from 1 s to 30 s;
  - a held light keeps its hold.
  This replaces Build A's re-sent `SET` of `max(target, current)` and the v8 1 s grace restore fade. A walk-in into a vacant room outside the grace window keeps its v8 `fade_in`.
- A presence re-rise with no PIR after release does not turn an `xy` room on. The sensor said vacant; O3 forbids a non-PIR on there.
- The core adds no stillness timer. The only time values are the sensor's own timeouts (PIR motion timeout, device occupancy timeout), the DLS 2 off delay, and the 3 min drop grace (4.4).
- No time-of-day edge causes an on, a hold change or a release.
- A latched sensor holds its room for as long as it reports presence. No DLS rule ends that hold. The fix is on the sensor (Appendix A, Appendix B).

### 4.3 Startup, restart, power recovery and reconnect (OR7, OR16)

**Recover and fast-forward (OR16).** On start DLS 2 recovers from the last saved state and fast-forwards to the current time. It sends none of the commands that fell due while it was down. Real light levels and live sensor presence always win. The saved state never decides on its own that a room is lit; it only supplies the running timers and holds:

- the off delay (`clearing`), its start time and its length;
- held scenes and hand overrides (v8 6), with their end rules;
- the wake session and any stepped fade, with their position;
- fallback mode (4.4) and the time it started.

At every start of DLS 2:

1. Read the real light levels from Control4 (the first `SNAP`).
2. Read each sensor's current states after it connects.
3. Read the state file. Advance every saved timer to the current time.
4. Per sensor room, once its start-up read is complete (step 6):

| Real lights now | Live presence now | Saved state | Result |
|-----------------|-------------------|-------------|--------|
| off | any | any | Not lit, whatever was saved. Saved holds for the room are cleared. It needs a normal on-edge (4.1). |
| on | presence (PIR True or the presence entity True on an up sensor) | any | Lit (`reason` `pir` or `presence`). Saved holds are kept. The v8 reconcile rules (v8 9.3) apply to each light. |
| on | no presence | an off delay that is still running at the current time | The off delay continues for its remaining time, holds included. Example: the December workday restart at 18:45 keeps the Dinner scene until its 60 min held off delay (`off_delay_held`) ends. A PIR rise in that time returns the room to `people` (4.2). |
| on | no presence | an off delay that expired while DLS 2 was down, or no off delay saved | Vacancy transition now (v8 9.3 row "differs, sensor room vacant"). Saved holds are cleared. |

5. A sensor counts as down when it has not connected by the 30 s start-up ceiling (step 6). Then `presence_sensor_down{sensor}` is raised (Neon MAJOR, 8.2). If all of a room's sensors are down at that point, the room's 3 min grace (4.4) is counted from the start. If the state file shows the room already in fallback mode, the room resumes fallback at once with no new grace.
6. Start-up read is complete for a room when every declared entity of every one of its sensors has reported a value, or the sensor is down. A PIR-only report counts (Neon MINOR, 8.2). The v8 30 s ceiling is the upper bound.

**No state file.** With no state file, or one that cannot be read, step 4 runs without saved state: lights on and presence, lit; lights on and no presence, vacancy transition; lights off, not lit (the v4.2 rule). Fallback starts with a fresh grace.

**Shadow (OR16, OR18).** Shadow keeps no state file. Its state lives in memory and survives a brain rebuild inside the same process. A process restart in shadow starts fresh, by the "No state file" rule. Shadow never records a hand hold from the difference between its own unsent commands and the real lights after a Control4 reconnect: in shadow, the reconcile after a reconnect does nothing for a light that already has a virtual last command. The first-start reconcile (a light with no last command) still runs.

**Late start (power outage, long downtime) (OR7, OA7, OR16).** The house comes up in the state that is right for the current time. A missed fade is never replayed; wake and fades jump to their present-time position:

- inside the wake window (from `wake - ramp` until the wake would end: its quiet end in a sensor room, `hold_until` in an assumed room): the room comes up at the wake level for that moment (the clock level during the ramp, the wake level after it). No fade is replayed;
- a wake session that was running before the stop (saved wake state, v8 5 and 8.3) resumes by v8 8.3 (the quiet wait resumes from its saved start);
- outside the wake window: the normal present-time state;
- an assumed room inside its hours while effectively Home: on at the current target, no `start_fade` replay.

**Reconnect.** Every connect, reconnect or `on_up` starts a fresh baseline for that sensor. The first value of each entity after the connect is a baseline, whatever order the transport delivers `on_up`, the entity list and the first states. A link-up event is published before any state of that connection on every path (adapter, runtime replay). This closes the Neon MAJOR where an `on_up` without an entity list compared an initial `True` with the old `False` (8.2).

- If the room is in a lit period and the sensor returns inside the grace, hold and release continue from the new states.
- If the room is in fallback mode, the return follows 4.4.

### 4.4 Dropped sensor (OR8, OA2, OA6)

A sensor is **down** when its link is down, when it is missing a declared entity (3.2), or when a declared entity reports unknown (`None`, `missing_state`) (OA8). `presence_sensor_down{sensor}` is raised at the drop and cleared on return.

A room's sensors are one fused source (OA6). While any of them is up, the room runs on sensor rules with the sensors that are up; a down sensor simply gives no on, no hold and no release. The rules below apply only when **all** of a room's sensors are down. (Every room has one sensor today, so in practice this is "the room's sensor is down".)

| Phase | Rule |
|-------|------|
| Grace, first 3 min | The room keeps its present state. A lit room stays lit (`reason` `link_down` or `unknown`). A dark room stays dark. Off delays already running continue. |
| After 3 min, room with `hours` | The room enters **fallback mode** (`to_fallback` edge). It runs as a room without a sensor: v8 8.2 assumed-room rules with the room's `hours`, effective Home, the `away_lamp` if any, and the assumed-room wake rule (hold to `hold_until`). The change uses the assumed-room transitions of v8 7. Today: Living Room (its DLS 1 hours, 3.3) and Upstairs. |
| After 3 min, room without `hours` | The room enters fallback mode with **nothing automatic**: no on (robot light included), no off, lights left as they are. Lutron dimmers and keypads still work. Today: Laundry (OA2). |
| Sensor returns | Straight back to sensor rules (`to_sensor` edge), using the startup rule of 4.3 for that room: lights on and presence, the lit period continues; lights on and no presence, vacancy transition; lights off, wait for an on-edge. |

- This replaces the DLS 2 lit hold on `link_down` / `unknown`, the 180 s degraded step and the 2 h degraded vacancy.
- A vacant room with a down sensor raises only `presence_sensor_down`, not a room-level "sensors unavailable" alert.

### 4.5 Future work (not built)

- An open-concept presence group could later let one room's PIR or presence inform an adjacent room's release. v4 adds no hook for it.
- Scenes as a full hold until disabled (OR3).
- A BLE proxy as a presence source (OR2, OR9).

### 4.6 Timing budget (R1)

| Step | Budget |
|------|--------|
| ESPHome push of the PIR binary (unthrottled) | about 0.1-0.3 s |
| core decision, in the callback | ≤ 0.05 s |
| publish: DLS 2 brain event | ≤ 0.5 s |
| EA-1 to Lutron command start | about 0.3-0.5 s |
| total, PIR rise to light starting to rise | **≤ 2 s** |

The living profile `fade_in` (2 s) starts at the command. A Laundry EP1 that is slower than this budget is a sensor fix (Appendix B), not a DLS rule.

## 5. Rooms (OR5, OR14)

The v3 section 5 and its Laundry exception are removed. Every room follows its sensor class. This table only lists what config gives each room; it adds no rule.

| Room | Sensor (class) | On path, day and night | Hold | Fallback while all sensors are down (4.4) |
|------|----------------|------------------------|------|-------------------------------------------|
| Living Room | `bar_epp` (xy) | PIR rise | PIR or `occupancy` | its DLS 1 schedule hours (port task, 3.3) |
| Upstairs (master bedroom) | `bedroom_epp` (xy), all day and night | PIR rise | PIR or `occupancy` | `sunset-60..22:30`, wake by the assumed rule |
| Laundry | `laundry_ep1` (nopos) | PIR rise; `mmwave` rise from clear | PIR or `mmwave` | none: nothing automatic, keypads still work (OA2) |
| future FP300 room | FP300 (nopos) | PIR rise; presence rise | PIR or presence | its `hours`, if any |
| presence-only room | `nopos-nopir` | presence rise | presence | its `hours`, if any |

Every sensor room has an instant on path. The hallway PIR view and the slow EP1 are sensor fixes (Appendix B). Until they are fixed, a hallway pass may light Laundry; that is accepted, not worked around.

## 6. Accepted behaviour and failure modes

### 6.1 Accepted behaviour (the cost of O1, O2 and OR1)

- A real PIR-started lit period followed by a ghost or a static latch keeps the room lit for as long as the sensor says present. At the old aim this was observed for up to 22.5 h (2.4).
- A cat PIR rise while the presence entity is already latched True starts a lit period that lasts while the latch lasts.
- A ghost with no PIR-started lit period cannot light an `xy` room. The 12-02 23:07:41 start had no PIR for 16 min and stays dark.
- A still person the sensor stops seeing (presence False, PIR False) is released, then dark after the off delay, until the next PIR rise.
- A Laundry hallway pass seen by the EP1 PIR lights Laundry for PIR time plus the utility off delay, until the EP1 is fixed.
- A latched sensor in Upstairs keeps the wake from going quiet, so the wake light stays on until the sensor clears (7.3).
- When all of a room's sensors are down for more than 3 min, the room runs its fallback schedule, even with a person in it. Laundry has no fallback, so its lights stay as they are until a sensor returns or someone uses a keypad.
- These costs are closed by sensor fixes, not by DLS (Appendix A, Appendix B).

### 6.2 Failure modes

| # | Failure | Behaviour | Light outcome | Test |
|---|---------|-----------|---------------|------|
| F1 | All sensors down while lit | 3 min grace (`link_down` / `unknown`), then fallback mode | stays on for 3 min, then follows the room's `hours`; with no `hours`, left as it is | J10 |
| F2 | All sensors down while vacant | no on; after 3 min, fallback mode | dark for 3 min, then the `hours`; with no `hours`, left as it is | J11 |
| F3 | Reconnect with a latched ghost, PIR False | baseline only, no edge | no on | J9 |
| F4 | Restart or power recovery | recover saved timers and holds, fast-forward; real light state and live presence win (4.3) | lights on with presence stay on, holds kept; lights on without presence finish a still-running off delay, else fade off; dark rooms stay dark | J16, J21 |
| F5 | Cat PIR, no radar, presence False | ON-1, then release when PIR and presence are False | lit for PIR time + off delay | J7 |
| F6 | Ghost or static latch, no PIR, `xy` room | never an on | none | J3 |
| F7 | Ghost or latch after a real lit period | sensor says present | lit while present (6.1) | J8 |
| F8 | Person enters an `xy` room with no PIR rise | no on from radar or presence | dark until the first PIR rise; every observed entry had PIR | J3 |
| F9 | Still person the sensor misses | release when PIR and presence are both False | dark after the off delay until the next PIR rise; tuning (2.5) | J5 |
| F10 | Robot vacuum | v8 robot rules; robot evidence never feeds the core | as v8 | existing robot tests |
| F11 | DST change, midnight wrap | no time-of-day rule; DLS 2 uses monotonic time for delays | no change | J12 |
| F12 | Device missing a declared entity | sensor down (3.2), alert once per connect | as F1 / F2 | J11 |
| F13 | Unknown / None values | sensor down | as F1 / F2 | J10 |
| F14 | Late start | present-time state; inside the wake window, the wake level for that moment; no fade replay (4.3) | as stated | J16 |
| F15 | Light offline | unavailable; no commands; no override; back in line when it returns (7.5) | as the room's target once back | J17 |
| F16 | No room lux and no Open-Meteo data | sun-position curve (7.4) | daylight factor from the sun curve | J18 |
| F17 | One of two sensors in a room down (future) | room uses the sensors that are up (4.4) | no change | J10 |

## 7. Changes

Only DLS 2 calls the core (OA1).

### 7.1 Presence services: frozen legacy instance and new DLS 2 instance (OA1, OA9)

There are two presence services during the cutover (10.1). This work changes only the new one.

**Legacy instance (frozen).** The deployed dls-presence stays at its deployed version, with its own rooms.json, and keeps feeding DLS 1 untouched until go-live. This spec sets no requirement on it: not its room rules, rooms.json, alerts, fault clocks, OCC output or parity with DLS 2. It is retired at go-live. The legacy workarounds the audit found there (Appendix C rows 22, 27, 28, 29, 30, 31, 32) never reach DLS 2 and are retired with it.

**DLS 2 instance (new).** A separate instance built from the new code. It has no legacy or DLS 1 code path:

- delete from the new code: the OCC output to DLS 1, the room tracker and its fallback tracker, rooms.json handling, the legacy ESPHome watcher with its `numbers` replay and Apply presses, and every legacy fault clock. Do not keep them for compatibility;
- keep and own: household Home/Away polling (UniFi, Life360), the `/arrival` endpoint forcing household Home for 15 min (OR9), and the robot input if DLS 2 receives it through this service at port time;
- room sensors reach DLS 2 through `dls2rt/adapter.py` (7.2), which connects to the ESPHome sensors as its own API client.

No DLS 2 rule may depend on the legacy instance.

### 7.2 DLS 2 brain (G6)

- `occupancy.py`:
  - delete the Laundry room-ID exception and every constant frozen for it; delete `_entry_ready`, `night_gate_starts`, `next_deadline` (night gate), `_refresh_static_trust`, `_default_static_deadline`, the stuck timers, `stuck_tripped`, the `uncertain` state and `uncertain_off`, the `evidence` policy, the degraded flag and 2 h timeout, and the `SensorReading.radar_at` / `pir_cleared_at` agreement bookkeeping;
  - occupancy states become `vacant`, `clearing`, `people`, `robot`, `wake`, plus the room mode `sensor` / `fallback` (4.4). Persisted old `uncertain` records load as `vacant` and the room is judged by 4.3;
  - `step_sensor_room` maps core edges: `on` → `people` on the same call; `release` → `clearing`; an on-edge during `clearing` or the grace window → `people` with the gradual return of 4.2; `to_fallback` / `to_sensor` → 4.4.
- `brain.py`: the startup re-read and reconcile follow 4.3. A vacant re-read never becomes `people` from radar or saved state. The `A on` walk-in (v8 9.4) applies only to a room in a presence lit period.
- `config.py`: add per-sensor `class`, `pir`, `presence`; allow optional `hours` on a sensor room (fallback, 4.4); reject every key in 3.4 wherever it appears; raise `ConfigError` for a non-mapping `sensors` or `rooms`.
- `dls2rt/adapter.py`: delete `RadarTarget.sample`, `radar.moving`, the motion window, `reset_motion` and the whole-device missing-state gate; forward each declared entity to the core on its own (per-field unknowns); track the link as not-yet-seen / up / down so a sensor that never connects is reported down (4.3); publish a link-up before any state of a connection (4.3). Keep the `ld2450_target` Loki line as tuning evidence only.
- `dls2rt/runtime.py`: drop `DLS2_TRACK_DISTANCE_M` / `DLS2_TRACK_WINDOW_S` parsing; on replay, a link-up is ordered before every state of that connection.
- `dls2rt/introspect.py`: log link events and per-entity unknowns to the Loki `sensor` stream.
- `state.py`: no lit flag. Keep the v8 state table (wake session and fade position, clearing countdown with its start and length, overrides and scene holds, robot, house state), plus fallback mode and its start, plus each curtain's last sent target and time and any curtain hand hold with its end boundary (7.6). Start-up uses it by 4.3 (OR16). Shadow writes no state file.

### 7.3 v8 behaviour the port keeps (R11)

The rewrite changes how a sensor room becomes and stops being occupied. It keeps every v8 lighting rule the owner asked for:

- **Wake with the quiet end (v8 8.3).** The night build dropped the v8 quiet-end rule; the port restores it. In a sensor room with a `wake:` block, the wake ends 15 min after the room goes quiet, then fades out over 5 min. Quiet means sensor occupancy `vacant` (not `people`, `clearing` or `robot`); `uncertain` no longer exists. Upstairs is now a sensor room (OR14), so this rule applies to it. In fallback mode (4.4) the room uses the assumed-room wake rule (hold to `hold_until`). Wake session state stays saved (4.3).
- **Fades and transitions (v8 7)**, with the change of 4.2: every presence return (during `clearing` or the grace restore) fades over 30 s.
- **Schedules**: curves, `hours`, `start_fade` / `end_fade`, night glide, `away_lamp`.
- **Hand overrides (v8 6)**, colour holds and the `hand: level` re-on.
- **Robot rules (v8 8.5)**, with lux from the room's own sensor (7.4).
- **Household Away and Home (v8 8.2, 8.5)**, with room occupancy outranking house Away.
- **Arrival (OR9).** `/arrival` forces household Home for 15 min in DLS 2 (not a single pulse). Away debounce does not run during those 15 min. The Away to Home edge after dark gives arrival lighting by v8 8.5.

### 7.4 Lux and daylight (OR13, OA5)

The daylight factor uses the first source in this chain that has data:

1. **Room lux** from the room's own sensor: the sensor's single entity in lx. No lux entity is named in config. A sensor with more than one lx entity is a sensor fix, not a config choice.
2. **Open-Meteo estimate.** The brain fetches `shortwave_radiation`, `direct_radiation`, `diffuse_radiation` and `direct_normal_irradiance` for the house location. Outdoor lux ≈ `shortwave_radiation` (W/m²) × 110. The other three values are logged with it so the estimate can be refined. `factor = clamp((bright - estimate) / (bright - dark), 0, 1)` with `outdoor_estimate.dark` / `bright` set from shadow-mode data. Used when the room has no lux (sensor down, startup before enough samples).
3. **Sun-position curve** (v8 4.2 sun model: factor 1.0 below 0 degrees elevation, 0 above 20 degrees). Computed locally, so it is never missing. Used when the Open-Meteo data is missing or older than 6 h (the same cut-off DLS 1 uses for its cloud data). This is a calculation, not a sensor workaround.

- Removed: the `outdoor_lux` station block. Step 2 must be built before go-live; step 3 is the existing v8 sun model, kept as the last step (OA5 supersedes the OR13 wording that it be replaced).
- The v8 daylight rules otherwise stay (window, hysteresis, own-light table, restart no-decrease warm-up). An own-light table that is needed only because the lux sensor sees the room's lamps is a sensor placement issue (Appendix B).

### 7.5 Broken and offline lights (OR11)

- DLS never disables a light for being broken. The per-light `enabled: false` key is removed (3.4). The Living Room Lamp goes back under DLS 2 in its v8 room and scenes.
- A light that reports `-` or does not answer is **unavailable**. DLS sends it nothing and creates no override for it. It stays in its room and scenes.
- When it reports a real level again it falls back into line at once: it gets the room's current target by the normal transition for that room state, and its return report is not a hand. This replaces the v8 known false positive of a LIFX bulb returning at full brightness reading as a hand.

### 7.6 Curtain module (OR17, OR19)

DLS 2 drives the Den West curtain and the Lounge curtain (SwitchBot Curtain blind proxies, both in the Downstairs room today). This replaces DLS 1's curtain automation (DLS 1 1.9.0 to 1.17.11), so go-live retires DLS 1 completely. The rules below port DLS 1's schedule, with the glare model replaced (OR17) and the owner's answers applied (OR19): no level mapping, a real hand hold, and no rate limits.

**Switches (OR19).** Nothing is sent while the main Automation switch is off (v8 9.4). The separate "Curtain Automation" switch stays, default Off; while it is Off, DLS 2 sends no curtain command either. Shadow sends nothing (would-be log only). Both switches live on the actuator (7.7).

- When Curtain Automation turns On, the module clears each curtain's last sent level, so the first tick sends the present target even if it equals the old last sent level (REVIEW-OPUS-3 m3).
- When Curtain Automation turns Off, every pending command (sent but not yet receipted) is cleared (m4).

**Config** (house.yaml, top-level `curtains:`, one entry per curtain, named by its Control4 name). Fields and DLS 1 defaults: `id` (the curtain's Control4 device id, used only on the actuator wire, 7.7), `facing_deg` (compass direction the window faces), `open_at` (`sunrise+15`), `close_at` (`sunset+30`), `glare_threshold` (0.35), `glare_position` (25). Times are `HH:MM` or `sunrise±min` / `sunset±min`, resolved to the exact crossing, not to a pass. `close_at` must be later than `open_at` on the same day; times do not wrap past midnight. Port task: copy each curtain's values from the live DLS 1 Rooms JSON.

**Target openness** (0 = closed, 100 = open), worked out on every brain tick:

1. A hand hold is active (below): no target; DLS sends nothing.
2. Before `open_at`, or at or after `close_at`: closed (0). This is the night rule. It clears the glare state.
3. Otherwise, glare tripped (below): `glare_position`.
4. Otherwise: open (100).

**Glare (OR17, replaces DLS 1's cloud-cover model).** Glare is high direct radiation with a low sun on that window:

- `front = cos(sun azimuth − facing_deg)`. Glare is 0 unless the sun is at least 3 degrees up and `front > 0` (the sun is in front of the window).
- `glare index = front × cos(sun elevation) × DNI / 1000`, where DNI is the Open-Meteo `direct_normal_irradiance` in W/m² (fetched with the daylight values of 7.4). `cos(elevation)` is the vertical-window term: a low sun in front of the window gives the most glare.
- After a process start, until the first Open-Meteo reading arrives, every curtain keeps its current state and DLS 2 sends no curtain command (REVIEW-OPUS-3 M1). A brain rebuild inside one process keeps its reading and does not wait.
- When the Open-Meteo data is older than 6 h, DNI is taken as 1000 W/m² (clear sky), as DLS 1 does with missing cloud data. "No reading yet since start" is not old data. If no reading has arrived 6 h after the process start, the start time counts as the age of the data, so the clear-sky rule applies then (my rule, so that an Open-Meteo outage at boot cannot freeze the curtains for good).
- Hysteresis: glare trips when the index reaches `glare_threshold` and releases only when it falls under 0.8 × `glare_threshold`.
- The 0.35 starting threshold carries over from DLS 1. Shadow logs the index, DNI and sun position per curtain so the threshold can be tuned.

**When a command is sent (OR19).** A curtain is commanded when its target differs from its last sent target and no command for it is pending. There is no cooldown, no minimum change and no daily cap; DLS 1's 15 min cooldown, 10-point minimum and 200 per day cap are removed. The only anti-flap rule is the glare hysteresis above.

- The last sent level is recorded at the send receipt (`OK <seq>`, 7.7), not when the command is queued.
- A command with no receipt after 2 min expires: it is cleared, its level is not recorded as sent, and the next tick may send the target again (REVIEW-OPUS-3 m4). An `ERR` answer clears it at once. Automation off, Curtain Automation off and a link drop also clear pending commands.

**Commands (OR19).** Openness is sent as the Control4 level, 1:1. (On 2026-12-05 DLS 1 sent the Den West curtain openness 25 and the curtain reported level 26.) Target 100 sends `OPEN`; target 0 sends `CLOSE`; any other target sends `SET_POSITION` with that level. There are no `open_level` / `closed_level` keys (rejected by the loader, 3.4). Both curtains were recalibrated on 12-05 and report 100 at fully open (Appendix B, S12, done). If an end drifts again, that is a SwitchBot calibration fix, not a DLS mapping. Commands go through the actuator's send queue (7.7).

**Away and night.** Curtains follow the same rules while the house is Away: they still close at `close_at` and open after `open_at`. Room occupancy and light state do not affect them.

**Hand hold (OR19).** DLS 2 reads each curtain's reported level (`CL` lines, 7.7). The owner moves a curtain by hand only to fully open or fully closed, when DLS failed to act in time. So:

- A **hand move** is a report of exactly 0 or exactly 100 that differs from the curtain's current target and arrives outside the guard window below.
- Any other report is feedback, never a hand move: any level from 1 to 99, a report equal to the current target, and any report inside the guard window. A late report is still feedback unless it is an exact 0 or 100 that differs from the target.
- **Guard window: 60 s after each send receipt.** It is kept only as a guard: inside it a 0 or 100 can be the old position echoed before the curtain starts to travel (SwitchBot reports 3-5 s late). This replaces the v4.3 30 s window and 5-point margin, so a slow full travel (REVIEW-OPUS-3 m1) cannot start a false hold.
- A reported level below 0 or above 100, or one that is not a number, is ignored and logged (REVIEW-OPUS-3 m7).
- A hand move starts a hand hold. During the hold DLS 2 sends that curtain nothing. Glare does not override it.
- The hold ends at the next `open_at` or `close_at` boundary. Then the schedule takes over again and the curtain is sent its target at once, even if that equals the last target DLS sent.
- A hand move during a hold restarts nothing; the hold still ends at that next boundary.

**Restart (OR16).** The last sent target, its time, and any hand hold with its end boundary are saved when they happen (the last command when it really goes out, not when it is queued). On start the module fast-forwards, once the first Open-Meteo reading has arrived (above):

- a hand hold whose boundary is still ahead stays; nothing is sent to that curtain;
- a hand hold whose boundary passed while DLS 2 was down has ended, and the scheduled target is re-sent at once, even if it equals the saved last command (OR19 item 6; the curtain was moved by hand, so the saved level no longer describes it; REVIEW-OPUS-3 m2);
- any other curtain gets its present target only if it differs from the saved last command. Apart from the ended-hold case, a restart never re-sends the same target.

No state file: every curtain gets its present target on the first tick after the first reading, and the reported levels are the baseline for hand detection.

**Logging.** Each change of computed target (with the reason: night, glare index, open, hand hold, waiting for weather), each command and its receipt or expiry, each detected hand move, each hold end and each ignored out-of-range report go to the Loki `curtain` stream.

### 7.7 Actuator protocol additions for curtains (OR17, OR19)

The DLS 2 actuator (`drivers/dls-actuator`) today has no curtain command, no curtain level report, no curtain receipt and no Curtain Automation switch; the brain's link drops curtain commands. These additions extend the v8 protocol (v8 9.1). Everything not named here is unchanged. Curtains are addressed by their Control4 device id on the wire, like lights; house.yaml carries that id with each curtain, and logs and docs name the curtain.

**Actuator property and commands.**

- New property "Curtain Automation" (On / Off, default Off), and commands "Curtain Automation On" and "Curtain Automation Off" usable from Composer programming and Navigator, exactly like the Automation switch (v8 9.4). A new actuator instance starts with it Off.
- Both sides block: while Automation is off, or Curtain Automation is off, the actuator refuses every `CUR` itself and sends nothing to the curtain.

**Brain to actuator (new lines):**

```
CWATCH <id,id,...>                       -> OK, then one CL line per curtain (replaces the watched curtain set) | ERR
CUR <seq> <id> OPEN|CLOSE|<level>        -> OK <seq> when sent to the device | ERR <seq> RANGE|CURTAIN|OFF|COFF
```

- `CUR ... OPEN` sends the proxy `OPEN`; `CLOSE` sends `CLOSE`; a level 1-99 sends `SET_POSITION` with `POSITION` = level (the DLS 1 commands, which work today). `RANGE`: a level outside 1-99. `CURTAIN`: the id is not a watched curtain. `OFF`: Automation is off. `COFF`: Curtain Automation is off.
- `OK <seq>` is the send receipt (7.6). The brain re-sends `CWATCH` after every `AUTH`, like `WATCH`.

**Actuator to brain (new lines, at any time):**

```
CL <n> <id> <level|->                    a watched curtain's reported level changed (- = unknown)
C <on|off>                               the Curtain Automation switch changed
```

- `CL` uses the same sequence counter `n` as `L`. The level is the curtain proxy's reported level as Control4 shows it (100 = fully open after the 12-05 recalibration). Port task: confirm which proxy variable carries it, by reading it with both curtains open and closed. The actuator passes the value on as reported; the brain range-checks it (7.6).
- Right after a successful `AUTH` the actuator sends `A <on|off>` and then `C <on|off>`. `SNAP` also returns one `CL` line per watched curtain before `END`. `PING` is unchanged.
- **Compatibility.** An actuator without these additions sends no `C` line after `AUTH`. Then the brain treats curtains as unwired: it sends no `CWATCH` or `CUR`, logs once per session that curtain commands are not sent, and the module behaves as if Curtain Automation were Off. This is the brain's behaviour today.
- Line length, framing, authentication and session rules are as in v8 9.1. Queued `CUR` commands are dropped without an answer when the session ends, as for `SET`.

## 8. Review findings (R6)

### 8.1 2.0.1 and 2.0.2 reviews

| # | Finding (source) | Disposition | Test |
|---|------------------|-------------|------|
| 1 | (0,0) / missing coordinates never set `seen`; tracking resets the night timer (2.0.1 blocker) | Moot: mechanism removed (no coordinates, no night timer). | n/a |
| 2 | Stationary target re-counts as motion at 07:00 (2.0.1 blocker) | Designed out: no time-of-day rule. | J3, J12 |
| 3 | One-tick ESP occupancy drop clears the trip (2.0.1 blocker) | Designed out: no trip latch. A False presence with PIR False releases; the device occupancy timeout is the debounce (O1). | J6 |
| 4 | Sitter marked vacant after 10 min (2.0.1 blocker) | Designed out: no stuck rule; hold while presence True. | J4 |
| 5 | Coordinate callbacks carry the other axis over (2.0.1; 2.0.2 #1) | Moot: mechanism removed. | n/a |
| 6 | Device-wide movement timer survives deactivation (2.0.1) | Moot: adapter motion window deleted. | n/a |
| 7 | No-sensor devices fall back to raw tracking (2.0.1) | Rule 3.2: declared class; a missing entity makes the sensor down; never `tracking_presence`. | J11 |
| 8 | Tests inspect private state (2.0.1; 2.0.2 #10) | Rule 9.0. | all J |
| 9 | Ghost qualifies the 500 mm median threshold (2.0.2 #2) | Moot: motion is not used. | n/a |
| 10 | Median bias; slow cadence never qualifies (2.0.2 #3) | Moot: mechanism removed. | n/a |
| 11 | `target_N_active` None ignored (2.0.2 #4) | Moot: targets are not core input. | n/a |
| 12 | `esp False` never clears the trip; daytime deadlock (2.0.2 #5) | Designed out: no trip. | J6 |
| 13 | A returning person who sits within 40 s never restores (2.0.2 #6) | Designed out: on is instant on PIR; hold on presence. | J2, J4 |
| 14 | `nightPir:false` room deadlocks in stuck (2.0.2 #7) | Designed out: PIR never ignored; `nightPir` is a rejected key. | J14 |
| 15 | `readings()` resets `missing_positions` on every scrape (2.0.2 #8) | Rule: metrics are read-only views; the capability alert logs once per connect. | J11 |
| 16 | Tests missing the ghost span, sit-down, daytime return (2.0.2 #9) | Replay and synthetic cases. | J3, J4, J5, J8 |
| 17 | Static reset test calls private methods (2.0.2 #10) | Moot: static reset and connect-time Apply presses removed (OR12). | J9 |
| 18 | 2.0.2 #11-#17: DLS 1 Lua Away/robot fade, DLS 2 writer audit | Out of scope; tracked separately. | n/a |

### 8.2 Night A/B blind review, Build A

Build A goes forward. Its findings that came from spec gaps are settled here. Pure coding bugs are listed for the fix pass only.

| Severity | Finding | v4 resolution |
|----------|---------|---------------|
| BLOCKER | A sensor with no declared entities (empty role set) makes `verdict()` release a lit room | Spec gap closed: a missing declared entity makes the sensor down (3.2). A down sensor never releases; the room follows 4.4. |
| MAJOR | `Device.down` starts True, so a sensor that never connects at startup raises no `presence_sensor_down` and reports `unknown` | Spec gap closed: a sensor not connected at startup is down from start; alert raised; grace starts at startup (4.3 step 4). |
| MAJOR | `on_up()` without `on_entities` compares an initial `True` with the old `False` and turns a vacant room on | Spec gap closed: every connect starts a fresh baseline whatever the event order; link-up is published before any state (4.3). |
| MINOR | Legacy `degraded_src` stays `link_down` after a healthy reconnect | Out of scope: legacy OCC path (OA1, 7.1). |
| MINOR | `uses_core()` uses `any()`; shared host overwrites `core_sensors[host]` | Out of scope: legacy OCC path (OA1, 7.1). In DLS 2, one declaration per sensor ID and duplicate hosts are refused (3.2). |
| MINOR | `reread_sensors` ignores PIR-only reports | Rule 4.3 step 5: any declared entity counts. |
| MINOR | `load_config_dict()` crashes on list-typed `sensors` / `rooms` | Rule 3.4: config error, not a crash. Coding fix. |
| MINOR | `BrainLog.sensor()` drops link events and per-entity unknowns | Rule 7.2 (`introspect.py`). Coding fix. |

Review "needs owner" items, now settled: pre-v3 state upgrade (moot: no lit flag, OR7); degraded clock parity (moot: DLS 2 only, one 3 min grace, OR8 and OA1); re-sent `SET` on a return during `clearing` (no jump, no redundant command, OR10 and 4.2); Laundry opt-out flag (no exception, OR5); legacy alert sensor identifier (out of scope, OA1).

## 9. Judge tests

The judge suite under `tools/dls-brain/tests/judge_night/` is updated to v4.1 by the judge author after this spec. This table is the target; rows marked v4 or v4.1 are new or changed. The legacy-consumer parametrization is dropped (OA1); every test runs against DLS 2 only. Cases that tested only the legacy consumer are withdrawn.

### 9.0 Rules for every test

- Drive only public inputs: the `presence_core` input API and DLS 2 `adapter.on_state` / link callbacks.
- Assert only published outputs: DLS 2 `OccupancyEvent`s and actuator light commands from the sim.
- Never read private fields. A hold reason is asserted through the published `reason`.
- Clocks are injected. "Within 2 s" means the first `people` / light command is ≤ event + 2.0 s, and the core edge is ≤ event + 0.5 s.
- Tests are generic per class. No test names a room as an exception.

Replay fixtures: trimmed, secret-free extracts of `greatroom-capture.csv` (12-02 20:14 to 12-04 08:04), PIR and presence entities only, under `tools/dls-brain/tests/judge_night/fixtures/`. Where finer timing matters, use Loki rows.

| # | Name | Scenario | Expected |
|---|------|----------|----------|
| J1 | `night_pir_on_2s` | 02:00, living vacant and dark, bar PIR rises | core on ≤ 0.5 s; light command ≤ 2 s (R1, G7) |
| J2 | `day_pir_on_2s` | 15:00, same, then the person sits and `occupancy` stays True | on ≤ 0.5 s; `reason` `pir`, then `presence` |
| J3 | `radar_static_never_on` | vacant `xy` room at each hour 00:00-23:00: `occupancy`, `static_presence`, `tracking_presence` rise with no PIR; replay 12-02 23:00 → 23:24 (ghost, no PIR); replay of a latched-static night with no PIR | no on at any hour; in the 23:00 replay the first on is the 23:24 PIR rise |
| J4 | `napper_presence_holds_hours` | 14:00 PIR on; person lies down; `occupancy` True for 3 h, no PIR | occupied the whole 3 h, `reason` `presence` |
| J5 | `bedroom_replay_follows_sensor` | bedroom replay 12-02 22:38 → 12-03 07:30 and 12-03 22:40 → 12-04 08:04 | occupied while PIR or `occupancy` is True; where both read False the room releases, then turns on at the next PIR rise (expected O1 result) |
| J6 (v4.1) | `release_and_gradual_return` | lit room; PIR False, then `occupancy` False; separately a one-sample `occupancy` False with PIR False; a PIR rise during the off delay; a PIR rise during the vacancy fade and one 100 s after it (grace restore) | release at the instant both are False; off delay runs; each PIR rise returns to `people`; no command to a light at target; a light below target gets one 30 s fade; no 1 s or instant jump on any return (4.2) |
| J7 | `pir_only_cat_burst` | replay 12-03 23:30 → 12-04 02:10 (PIR at 23:40, 23:43, 01:36, 02:00, 02:01, presence False) | each on ≤ 0.5 s; each releases when PIR falls, then off after the off delay |
| J8 | `ghost_after_real_period_stays_lit` | bar replay 12-02 23:00 → 12-03 21:45 | dark until the 23:24 PIR rise; then lit while PIR or `occupancy` is True (6.1) |
| J9 (v4.1) | `reconnect_latched_ghost_no_on` | vacant; reconnect delivers `occupancy` True, `static_presence` True, PIR False; also `on_up` then `motion` True with no entity list | no on in either order (the legacy `numbers` / Apply check is withdrawn, OA1) |
| J10 (v4.1) | `sensor_down_grace_then_fallback` | lit room; link drops; separately `occupancy` goes unknown; separately the link returns after 2 min and after 10 min; a room with `hours` and a room without; a two-sensor room with one sensor down | for 3 min occupied (`link_down` / `unknown`); then fallback: the `hours` schedule, or nothing automatic and lights left as they are when the room has no `hours`; on return the startup rule of 4.3 applies; no 2 h timer exists; the two-sensor room keeps sensor rules on the sensor that is up |
| J11 (v4) | `down_vacant_and_missing_entity` | link down at night, vacant; an EPP connects without `occupancy`; a `nopos-nopir` sensor connects without `presence`; scrape metrics 100 times | no on; `presence_sensor_down`; missing entity → sensor down with one `presence_capability_missing` per connect; a lit room is never released by it; `tracking_presence` never holds |
| J12 | `dst_and_midnight` | a lit room across a DST fall-back and 23:59 → 00:00; vacant room with a latched `occupancy` across 06:59 → 07:01 and 22:59 → 23:01 | no edge at any of these times |
| J13 (v4) | `nopos_generic` | replaces the withdrawn Laundry golden. A `nopos` room: PIR rise with presence False; presence rise from clear with PIR False; both clearing; presence `None` → `True` | on, on, release, no on. Written by the judge author. |
| J14 (v4.1) | `removed_and_unclassed_rejected` | a config carrying each key in 3.4, one at a time and at the wrong level; a sensor without `class`; `sensors` as a list; a sensor room without `hours` | the loader fails with an error naming the key or the missing field, no crash; the sensor room without `hours` loads (no fallback) |
| J15 | `dls1_dls2_parity` | withdrawn (OA1: legacy consumer out of scope) | n/a |
| J16 (v4.1) | `startup_reads_real_state` | DLS 2 starts with no state file (4.3): (a) lights on, `occupancy` True; (b) lights on, presence False; (c) lights off, `occupancy` True; (d) sensor never connects; (e) start at 06:30 inside the ramp; (f) start at 06:55 after a 06:45 wake, room quiet, no saved session; (g) start at 09:00 | (a) lit continues; (b) vacancy fade; (c) dark until a PIR rise; (d) down at start, fallback after 3 min; (e) the ramp's clock level, no fade replay; (f) the wake level, then the quiet end runs; (g) normal present-time state |
| J17 (v4) | `offline_light_back_in_line` | a light reports `-` during an occupied period, then returns at full | no command while unavailable; no override on return; moved to target |
| J18 (v4.1) | `daylight_chain` | room lux present; room lux missing with fresh Open-Meteo values; room lux missing and Open-Meteo missing or older than 6 h | factor from room lux; then from the estimate (× 110); then from the sun-position curve; no station path exists |
| J19 (v4) | `arrival_forces_home_15m` | `/arrival` while all phones read Away | household Home for 15 min, then the phone state; arrival lighting after dark |
| J20 (v4) | `wake_quiet_end` | Upstairs wake 06:15-06:45; room vacant at 06:45; second case PIR at 06:50 then vacant at 07:00 | fade-out starts at 07:00 / 07:15 and lasts 5 min (v8 8.3) |
| J21 (v4.3) | `restart_recover_fast_forward` | DLS 2 restarts with a state file: (a) December workday, 18:45, Living Room lights on in the Dinner scene, sensor clear, a 60 min `off_delay_held` running since 18:30; (b) the same, but the saved off delay ended while DLS 2 was down; (c) lights off now, saved state lit with a hand hold; (d) lights on, presence now, a saved hand hold; (e) saved fallback mode, sensor still down at the 30 s ceiling; (f) an unreadable state file; (g) shadow: a process restart, and separately a brain rebuild in the same process; (h) shadow: a walk-in (virtual 60, real 0), then a Control4 link drop and reconnect `SNAP` | (a) the Dinner scene holds until 19:30, then the vacancy fade, with no command before that; (b) vacancy fade at once, holds cleared; (c) not lit, hold cleared, no command; (d) lit, hold kept; (e) fallback at once, no new grace; (f) the v4.2 rules; (g) a fresh start after the process restart, in-memory state kept across the rebuild; (h) no hand hold is recorded and later shadow decisions for that room are not muted. No missed command is replayed in any case. |
| J22 (v4.3) | `curtain_schedule` | a curtain with `open_at` `sunrise+15` and `close_at` `sunset+30`; a full day, Home and Away; Curtain Automation Off, then On; Automation switch off | closed before `open_at` and from `close_at`, open between (no glare); the same while Away; nothing sent while either switch is off |
| J23 (v4.3) | `curtain_glare_dni` | west-facing curtain, afternoon: DNI 800 W/m² with a low sun in front; the same sun with DNI 100; sun behind the window; sun 2 degrees up; index between 0.8 × and 1 × threshold after a trip | `glare_position`; open; open; open; stays at `glare_position` (hysteresis), releases only under 0.8 × threshold |
| J24 (v4.3) | `curtain_dni_stale` | Open-Meteo data older than 6 h, with a low sun in front (the "no reading yet since start" case is J28) | glare index from the sun geometry with DNI 1000 (clear sky) |
| J25 (v4.3, OR19) | `curtain_hand_hold` | `rate_limits` is withdrawn (no limits, OR19). Cases: (a) DLS sends 25, the curtain reports 26 four seconds later; (b) at 14:00, target 100, the curtain reports 0 with no DLS command, then glare trips at 15:30; (c) the same hold until `close_at`; (d) a second hand move during the hold; (e) two target changes a minute apart with no hand move; (f) target 25, a report of 60 at 14:00 with no command; (g) DLS sends 25 from fully open and the old position 100 is echoed 10 s after the receipt; (h) a full travel that reports 40 s and 90 s after the receipt; (i) a report of 100 when the target is 100 | (a) feedback, no hold; (b) hand hold, nothing sent, glare ignored; (c) at `close_at` the hold ends and `CLOSE` is sent at once; (d) the hold still ends at the same boundary; (e) both commands sent, no cooldown or cap; (f) feedback, no hold (only 0 or 100 can be a hand move); (g) feedback (guard window); (h) feedback, no false hold; (i) feedback, no hold |
| J26 (v4.3) | `curtain_restart` | restart (after the first Open-Meteo reading) with a saved last command equal to the present target; with a different present target; with a saved hand hold whose boundary is still ahead; with one whose boundary passed while down and a present target equal to the saved last command; no state file; shadow | nothing sent; one command at once; still held, nothing sent; hold ended and the scheduled target re-sent at once although it equals the saved last command (OR19 item 6); present target sent on the first tick and reported levels taken as the hand baseline; shadow sends nothing and logs would-be commands |
| J27 (v4.3) | `curtain_commands` | targets 100, 0 and 25; a config with `open_level` | `OPEN`, `CLOSE`, `SET_POSITION` 25 (openness = level, 1:1); the saved last command is written when the command is sent, not when queued; the loader rejects `open_level` (3.4) |
| J28 (v4.3) | `curtain_weather_at_start` | process start at 14:00 with a low sun in front, the first Open-Meteo reading arriving 20 s later (DNI 100); a second start where no reading arrives for 6 h; a brain rebuild in the same process | nothing sent before the first reading; then the target from that reading (open), never a glare move and back; in the second start, nothing sent until 6 h after start, then the clear-sky rule; the rebuild keeps its reading and does not wait |
| J29 (v4.3) | `curtain_gate_and_receipts` | (a) Curtain Automation Off, the curtain moved meanwhile, then On with a target equal to the old last sent level; (b) a `CUR` with no receipt for 2 min; (c) a pending `CUR`, then Curtain Automation Off; (d) an `ERR <seq> COFF` answer; (e) `CL` reports of 120, -5 and `x` | (a) the present target is sent on the first tick after On; (b) the command expires, is not recorded as sent, and the target is sent again; (c) the pending command is cleared; (d) cleared at once, not recorded as sent; (e) each ignored and logged, no hand hold |
| J30 (c4sim, v4.3) | `actuator_curtain_protocol` | the actuator driver in c4sim: `AUTH` then `CWATCH` of both curtains; `CUR` OPEN, CLOSE and 25; `CUR` with level 0, 100 and 101; `CUR` to an unwatched id; `CUR` with Automation off and with Curtain Automation off; a curtain level change; `SNAP`; the "Curtain Automation On/Off" commands and property | `A` then `C` lines after `AUTH`; `OK` then one `CL` per curtain; the proxy gets `OPEN`, `CLOSE`, `SET_POSITION` with `POSITION` 25, each answered `OK <seq>` when sent; `ERR <seq> RANGE` for 0, 100 and 101 as levels; `ERR <seq> CURTAIN`; `ERR <seq> OFF` / `COFF` and nothing sent to the device; `CL <n> <id> <level>` with the shared sequence counter; `SNAP` lists `CL` lines before `END`; a `C <on|off>` line on every switch change; a new instance starts Off |
| J31 (v4.3) | `brain_curtain_link` | brain link against an actuator that sends a `C` line after `AUTH`, and against one that does not (today's actuator); a session end with `CUR` queued | with `C`: `CWATCH` sent after every `AUTH`, `CUR` lines sent, receipts and `CL` lines reach the module; without `C`: no `CWATCH` or `CUR` sent, one "curtain commands not sent" log line per session, module treated as Curtain Automation Off; on session end the queued `CUR` is dropped and cleared as pending |

## 10. Rollout (not part of the implementation task)

- Build the core and the judge tests first.
- Sensor fixes in Appendix B marked "before go-live" are done by the owner.
- Wire DLS 2 in shadow mode for at least two nights: log old and new occupancy and each hold reason to Loki; record the Open-Meteo estimate beside room lux to set `outdoor_estimate`.
- Port task: copy the Living Room's DLS 1 schedule hours into house.yaml as its fallback `hours` (3.3).
- Port task: copy each curtain's `facing_deg`, `open_at`, `close_at`, `glare_threshold` and `glare_position` from the live DLS 1 Rooms JSON into house.yaml (7.6).
- In shadow the curtain module runs too and logs would-be commands and the glare index beside DLS 1's real curtain commands.
- Build task: the actuator curtain additions of 7.7 (`CWATCH`, `CUR`, `CL`, `C`, the Curtain Automation property and commands) and the brain side of the link, before curtains can be tested live (J30, J31). Port task: confirm which curtain proxy variable carries the reported level (7.7).
- Deploy only through the Portainer stack path, after the owner says go.
- **Go-live is whole house, go or no-go (OR15, OR17).** The v8 room-by-room cutover (v8 13 step 6) is replaced: all rooms and both curtains move to DLS 2 in one change, after the shadow pass criteria hold for every room and curtain. DLS 1 is then retired completely; no DLS 1 room entry stays behind for the curtains. Rollback is also whole house.
- Upstairs is a sensor room on `bedroom_epp` from go-live (OR14).

### 10.1 Cutover: two presence services side by side (OA9)

Until go-live two presence services run at the same time. They share no code path and no config file.

| | Legacy instance | DLS 2 instance |
|---|---|---|
| Code | deployed dls-presence, frozen at its deployed version | new code, legacy consumer deleted (7.1) |
| Feeds | DLS 1 (OCC and PRESENCE lines), untouched | DLS 2 only |
| Config | its own rooms.json, unchanged | house.yaml |
| ESPHome sensors | its existing API connection | its own API connection to the same sensors (`dls2rt/adapter.py`) |
| Household polling (UniFi, Life360) | runs, unchanged | runs |
| `/arrival` | left as it is | the target for the Tailwind garage close and the phone shortcut |
| After go-live | retired | the only presence service |

Rules:

- The two instances do not talk to each other. Each polls its own inputs. Neither depends on the other being up.
- Nothing in this work changes the legacy instance: no redeploy, no config edit, no code change.
- Neither instance writes radar settings to a sensor (OR12). The DLS 2 instance only reads.
- ESPHome allows several API clients per device (owner statement). Every sensor therefore serves both instances during the cutover.

Port tasks:

1. **Second API client check.** For each sensor (Bar EPP, Bedroom EPP, Laundry EP1), connect the DLS 2 instance while the legacy instance stays connected. Confirm that both clients get state updates, that neither client is dropped, and that the PIR timing budget (4.6) still holds on both. A sensor that refuses the second client is a sensor fix (Appendix B, S11), not a DLS workaround.
2. **Repoint `/arrival`.** Point the Tailwind garage-close call and the phone shortcut at the DLS 2 instance's `/arrival`. The legacy endpoint is left as it is.
3. **Curtain switch-over.** In the go-live change, set DLS 1's Curtain Automation Off and DLS 2's Curtain Automation On, so exactly one system drives the curtains at any time.
4. **Retire at go-live.** At whole-house go-live (OR15) stop and remove the legacy instance from its Portainer stack, and retire DLS 1 completely, curtains included (OR17). Rollback before retirement is to restart DLS 1 with the frozen instance as it was, with DLS 1's Curtain Automation back On.

## 11. Owner questions

### 11.1 Open for owner

None.

### 11.2 Answered

- 2026-12-04 22:33 (OA1-OA8, section 0.3): all seven v4 open items (fallback hours, DLS 1 while a sensor is down, grace restore, return fade length, late start, no lux, multi-sensor rooms) and the four unilateral v4 decisions.
- 2026-12-04 (OA9): two presence services side by side during the cutover; the legacy one frozen, the DLS 2 one new with no legacy code path (10.1).
- 2026-12-05 (OR16-OR18, section 0.4): restart recovers saved timers and holds and fast-forwards (the December workday restart case, previously an xfail, is settled); curtains are in go-live scope; shadow records no false hand holds after a reconnect.
- 2026-12-05 09:40 (OR19, section 0.4): the two v4.3 curtain questions (open/closed levels, hand moves), plus curtain rate limits and the Automation switch.
- 2026-12-04: people enter from anywhere (no entry zones); PIR is required to turn an `xy` room on; no time caps on still people.
- 2026-12-04: M1 is next to the cat perch beside the bar (treated as cats); M2 is open floor with no seat.
- 2026-12-04: bedroom far end is the bath and closet doors south of the master (from the builder plan; wall unconfirmed; not used).
- 2026-12-04 (O1, O2): the sensor's presence output is the authority; ghosts and latches are sensor tuning. No DLS timer or cap.
- 2026-12-04 (OR1-OR15, section 0): sensor problems are fixed on the sensor; Laundry has no exception; every sensor is classed; startup reads real state; a dropped sensor falls back to the schedule after 3 min; `/arrival` forces Home for 15 min; gradual return during the off delay; no disabled lights; no connect-time radar replay; Open-Meteo daylight; Upstairs on the Bedroom EPP; whole-house go-live.
- Audit owner questions closed by these rulings: #20 (state upgrade, moot), #34 (no lux entity in config), #42 and #43 (legacy, out of scope by OA1), #47 (forced Home 15 min), #68 (no missed wake replay), #69 (no redundant `SET`), #70 (OR3 list), #71 (Upstairs on the Bedroom EPP; Living Room Lamp back under DLS 2), #74 (OR4), #16-17 and #29-30 (OR8), #21 and #28 (OR5).

## Appendix A. Sensor tuning (owner-controlled, not DLS)

These are levers, not decisions. Each needs the owner's approval. DLS follows whatever the sensor reports.

| Lever | Today | Addresses |
|-------|-------|-----------|
| `stuck_target_timeout` (Bar EPP) | 3 | stuck ghost targets |
| `auto-clear_stuck_targets` (Bar EPP) | off | stuck ghost targets |
| Firmware exclusion zones | exist, empty | fixed ghost spots (M1, M2) |
| Static range | bar 8.5 m, bedroom 6.0 m | far-range ghosts; far sleeper |
| Static / occupancy timeouts and sustain sensitivity | bedroom 300 s, sustain 9 | latch length; sleeper gaps |
| Physical aim | bar unit on a flexible cable, re-aimed 2026-12-04 16:04 ET | all bar positions (M1, M2 measured at the old aim) |
| Great Room Haiku ceiling fan | unconfirmed suspect for the 22.5 h ghost | `greatroom-fan.csv` beside the capture CSV from 2026-12-04 16:14 ET allows comparison with the next ghost |

- The thermostat blower is ruled out: it was on only 27% of the 22.5 h window, in 43 cycles.
- The bedroom sleeper was invisible to the static radar for up to 55 min no-target / 39 min `occupancy` False at about 4 m (night 12-02/03), and 44 / 26 min the next night. This is a sensitivity and aim problem. The owner will tune it; DLS follows the sensor.
- Radar settings live in ESPHome and survive a reboot (OR12). DLS never writes them.

## Appendix B. Sensor and infrastructure fix list (not DLS logic)

Each item is fixed at the source (OR1). DLS adds no rule while an item is open. Audit rows refer to Appendix C.

| # | Fix | Device or service | Audit rows | When |
|---|-----|-------------------|-----------|------|
| S1 | Re-aim, shield or replace the EP1 PIR so it sees Laundry entries from every approach and not the hallway. Check radar covers the whole room. | Laundry EP1 | 3, 21, 28 | tracked separately; the hallway cost is accepted until then (5) |
| S2 | Make the EP1 report fast enough for the 2 s budget, or replace it. | Laundry EP1 | 4 | tracked separately |
| S3 | Tune EP1 sustain, timeout, sensitivity and aim so `mmwave` clears in an empty Laundry and holds a still person; fix brief false lows. | Laundry EP1 | 6, 7, 8, 9, 10, 12, 22 | tracked separately |
| S4 | Expose stable declared PIR and presence entities and one lx entity, each with a valid start-up state after reboot and reconnect. | all ESPHome sensors | 13, 14, 15 | before go-live |
| S5 | Stable power, link quality and ESPHome availability; explicit availability on outage. | all ESPHome sensors | 16, 17, 29, 30 | ongoing; alerts from `presence_sensor_down` |
| S6 | Tune the Bedroom EPP so a sleeper at the far end stays present (2.5). | Bedroom EPP | (2.5) | before go-live (Upstairs is a sensor room) |
| S7 | Radar range and sensitivity persist in ESPHome across a reboot. | Bar EPP, Bedroom EPP | 31, 32 | done (owner test 2026-12-04) |
| S8 | Roborock bridge sends fresh room and activity states with reliable timestamps. | Roborock bridge | 33 | ongoing |
| S9 | Mount or calibrate room lux so it measures daylight, not the room's own lamps. | room sensors with lux | 36 | after go-live; the own-light table stays until then |
| S10 | Phone presence sources healthy and timely; publish availability and age. | UniFi exporter, Life360 | 37 | ongoing; `/arrival` (OR9) and a later BLE proxy cover the Wi-Fi join delay |
| S11 | Each sensor accepts a second ESPHome API client (the DLS 2 instance) beside the legacy one (10.1). | Bar EPP, Bedroom EPP, Laundry EP1 | n/a | before shadow mode |
| S12 | Calibrate each curtain on the SwitchBot so its fully open and fully closed ends match the Control4 level 1:1 (OR19). | Den West curtain, Lounge curtain | n/a | done 2026-12-05 (owner recalibrated both; Control4 reports 100/100 at fully open) |

## Appendix C. Audit rows: surviving workarounds

The DLS 2 workaround audit found 25 rows classed WORKAROUND that survive in the night build. Each is removed by a v4 rule, moved to a sensor or infrastructure fix, or (v4.1) out of scope because it lives only in the DLS 1 OCC path (OA1).

| Row | Workaround (short) | Disposition |
|-----|--------------------|-------------|
| 3 | Laundry entry needs radar and PIR within `agree_window` | Removed: 4.1, 5 (OR5); sensor fix S1 |
| 4 | Laundry 60 s night gate constants | Removed: 4.1, 3.4; sensor fix S2 |
| 6 | `evidence` list / second signal for hold | Removed: 4.2, 3.4; sensor fix S3 |
| 7 | Stuck timers 4 h / 10 min and sensor night window | Removed: 4.2, 3.4; sensor fix S3 |
| 8 | `stuck_tripped`, untrip and `uncertain` state | Removed: 4.2, 7.2 |
| 9 | `uncertain_off` 60 min forced vacancy | Removed: 3.4, 7.2 |
| 10 | Static trust deadline and radar re-stamp | Removed: 3.4, 7.2; sensor fix S3 |
| 12 | Any trusted high cancels `clearing` with no new on-edge | Removed: 4.2 (on-edge returns only) |
| 13 | Re-read accepts radar or saved visit as entry | Removed: 4.3 (OR7) |
| 14 | Whole-device missing-state gate | Removed: 7.2 (per-field), 4.4; sensor fix S4 |
| 15 | PIR-only fallback on a missing entity | Removed: 3.2 (missing entity = down), 4.4; sensor fix S4 |
| 16 | Hold last state on loss; 180 s degraded | Removed: 4.4 (OR8) |
| 17 | 2 h degraded vacancy | Removed: 4.4 (OR8) |
| 21 | Laundry room-ID exception in DLS 2 | Removed: 3.2, 5, 7.2 (OR5); sensor fix S1 |
| 22 | Legacy `stuckOnMin` on unclassed rooms | Out of scope: DLS 1 OCC path (OA1, 7.1); never reaches DLS 2; sensor fix S3 |
| 27 | Legacy cross-source untrip | Out of scope: DLS 1 OCC path (OA1, 7.1); never reaches DLS 2 |
| 28 | Legacy OR of ESP entities for unclassed rooms and Laundry | Out of scope: DLS 1 OCC path (OA1, 7.1); DLS 2 refuses unclassed sensors (3.2); sensor fix S1 |
| 29 | Legacy `SRC_UNKNOWN` 180 s hold | Out of scope: DLS 1 OCC path (OA1, 7.1); DLS 2 uses 4.4; sensor fix S5 |
| 30 | Legacy `DEGRADED_VACANT_SEC` lit hold | Out of scope: DLS 1 OCC path (OA1, 7.1); DLS 2 uses 4.4; sensor fix S5 |
| 31 | Legacy `numbers` replay on connect | Out of scope: DLS 1 OCC path (OA1, 7.1); not needed (OR12); S7 done |
| 32 | Legacy `applyStatic` presses on connect | Out of scope: DLS 1 OCC path (OA1, 7.1); not needed (OR12); S7 done |
| 33 | Robot staleness fallback (180 s, unknown at start) | Sensor fix: S8 (v8 robot rules kept, R11) |
| 35 | Outdoor station and sun-angle lux fallback | Removed: the station (7.4, OR13), replaced by the Open-Meteo estimate. The sun-position curve stays as the last step of the daylight chain; it is a calculation, not a sensor workaround (OA5) |
| 36 | Restart warm-up and own-light hold of the daylight factor | Sensor fix: S9 (the warm-up is a v8 lighting rule and stays, 7.4) |
| 37 | Phone staleness (Life360 45 min, exporter unknown) | Infrastructure fix: S10 |

Summary: 15 rows removed by v4 rules (3, 4, 6, 7, 8, 9, 10, 12, 13, 14, 15, 16, 17, 21, 35); 7 rows out of scope with the DLS 1 OCC path (22, 27, 28, 29, 30, 31, 32); 3 rows (33, 36, 37) moved to the sensor and infrastructure fix list. Rows 3, 4, 6, 7, 10, 14, 15, 21, 22, 28, 29 and 30 also have a sensor fix so the device behaves well without any workaround.
