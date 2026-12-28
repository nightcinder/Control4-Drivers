# Presence night-path rewrite: design spec

Status: design spec v4.4. Branch `night-rewrite-spec` from `dls2-core` b5deb13. Date 2026-12-05. The code on this branch is built to v4.3 (HEAD b2c4d6e); the v4.4 changes below are not built yet.

v4.4 adds the owner rulings of 2026-12-05 on the Fable go/no-go review (OR20-OR27, section 0.5) and settles the review's majors and small minors (`REVIEW-FABLE.md`): wake only in an occupied room, curtains open and close on time without weather, no curtain alerts, no on during the off delay, one whole-house live switch instead of per-room `owner`, the DLS 1 away lamp and Vacation Pattern ported, curtain feedback from the real SwitchBot driver sequence, a go-live config checklist, and Control4 names in alerts. v4.3 adds the owner rulings of 2026-12-05 (OR16-OR18, section 0.4): restart recovery, curtains in go-live scope, and the shadow hand-hold rule. v4.2 adds the owner's two-instance cutover ruling (OA9, section 10.1). v4.1 applies the owner's answers of 2026-12-04 22:33 to the v4 open items (OA1-OA8, section 0.3).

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
9. The `/arrival` endpoint forces household Home for 15 min in both consumers (amended 2026-12-25: garage signals `protect-garage`, `tailwind-close` and `tailwind-open` force Home only when the debounced house state is Away; other `/arrival` calls still force Home in every state). Arrival lighting stays (OR9, 7.3).
10. A broken or offline light is never disabled in config. It is unavailable while offline and falls back into line when it returns. The Living Room Lamp goes back under DLS 2 (OR11, 7.5).
11. dls-presence no longer replays radar numbers or presses the static Apply buttons on connect (OR12).
12. Lux comes from each room's own sensor; no lux entity in config. An Open-Meteo outdoor estimate replaces the outdoor station and the sun-angle fallback before go-live (OR13, 7.4).
13. Upstairs (master bedroom) uses the Bedroom EPP all day and all night (OR14).
14. Go-live is whole house, go or no-go (OR15, section 10).
15. The DLS 2 wake quiet-end rule (v8 8.3), which the night build dropped, is kept by the port (7.3).
16. Neon review of Build A: the BLOCKER and the two MAJOR link findings are resolved as rules (8.2).
17. J13 Laundry golden is withdrawn; the judge author replaces it with a generic `nopos` test (9).

## Changes in v4.1

1. DLS 1 is out of scope. Every requirement on the legacy OCC consumer is removed: its room rules, rooms.json classes, alerts, `0 schedule`, fault clocks and DLS 1/DLS 2 parity. dls-presence stays only where DLS 2 depends on it: household Home/Away, `/arrival` (forced Home 15 min; amended 2026-12-25: garage signals only when Away) and the robot input (OA1, 7.1).
2. OR6 now covers house.yaml only. The rooms.json `sensors` block is dropped (OA1, OA8).
3. Fallback schedules: Laundry has none; while its sensor is down DLS 2 does nothing automatic there. Living Room falls back to its DLS 1 schedule hours, copied into house.yaml at port time. The loader no longer requires `hours` on a sensor room; a sensor room without `hours` has no fallback (OA2, 4.4, 5).
4. (Superseded 2026-12-21, see 0.2a.) General rule: lights coming back for a returning person always fade gradually, with the 30 s drift fade. This covers the off-delay return and the v8 grace restore (no 1 s jump) (OA3, OA4, 4.2).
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

## Changes in v4.4

Where v4.4 and an earlier version differ, v4.4 wins. Source: the owner rulings of 2026-12-05 on `REVIEW-FABLE.md` (section 0.5).

1. Static presence is room occupied. A PIR hit in an occupied room changes nothing. A light turned on at night because the radar dropped a sleeper is a sensor problem; Bedroom EPP sleeper tuning (Appendix B S6) is a go-live gate. The `bedroom` profile is not changed for it (OR20, Fable MAJOR 1 and Q1).
2. Wake runs only in an occupied room, never in a vacant one. This inverts v8 8.3 ("wake only fills a vacant room") and removes the 15 min quiet end. New 7.3 wake rules: ramp and hold to `hold_until` while occupied; a release during the session ends the wake light with the normal 60 s vacancy fade (amended 2026-12-25; the 5 min early-end fade remains for house Away and a removed or moved alarm); an occupied room inside the session comes up at the wake level for that moment (OR21, Fable Q2; 4.1, 4.3, 6.1, 7.3).
3. Curtains open and close on their times without a weather reading. Only glare waits for a reading. The v4.3 "nothing before the first weather reading" rule and the 6 h clear-sky exception are deleted. A reading older than 6 h counts as no reading (OR22, Fable MAJOR 5 and Q3; 7.6).
4. No curtain alerts. The curtain module logs; it raises nothing (OR23, Fable MAJOR 4 and Q4; 7.6).
5. During the off delay (`clearing`) neither on-from-off nor upward drift runs. Only the sources of 4.1 start a light (OR24, Fable MINOR 6 and Q5; 4.1, 4.2).
6. Per-room `owner` is removed. One whole-house live switch: `shadow: false` in house.yaml together with `DLS2_SHADOW_ONLY=0` in the runtime environment. A config with `owner` is refused (OR25, Fable MAJOR 3 and Q6; 3.3, 3.4, new 7.9).
7. DLS 1 "look lived-in" lighting is ported: the per-room away lamp and the Vacation Pattern with the DLS 1 per-day jitter. The v8 ±15 min away-lamp shift is removed. The shipped away lamp moves to light 480 (OR26; new 7.8).
8. A "home but vacant" downstairs level is undecided and not built (OR27; 4.5).
9. Curtain feedback (Fable MAJOR 2): the actuator watches blind proxy variable 1004 (Level), not 1001 (Fully Closed). Hand-move detection is re-specified against what the SwitchBot driver really publishes; the guard window becomes 240 s, sized from the driver's follow-up chase; a repeated report is never a hand move; a proxy level of -1 is unknown. New c4sim target runs the real `switchbot-curtain` driver against the actuator (7.6, 7.7, J38). J25's invented "echo of the pre-command level" is replaced.
10. Shipped house.yaml (Fable MAJOR 3): go-live config checklist and shipped-file requirements with the live DLS 1 curtain, away-lamp and Living Room values (10.2). A judge test loads the shipped file itself (J39).
11. Names (Fable MAJOR 6): alerts, logs and comments name lights and curtains by their Control4 name; the id stays on the wire. Lights in house.yaml become `{ id, name }` (3.3, new 7.10).
12. Fable minors taken in: a sensor returns from fallback only once every declared entity has reported (MINOR 1, 4.4); state is saved at once on an occupancy change and on a new hold (MINOR 2, 4.3); text fixes (MINOR 5: header, guard text, `BUSY` / `REPLACED`, proxy -1, `docs/dls2-brief.md` section 13); presence-service defaults are placeholders (MINOR 7, 7.1). MINOR 3 and 4 are accepted behaviour (6.1).
13. Rollback is a checklist (10.3). Judge targets J32-J42 are added; J16 (e)/(f), J20, J24, J28 and J25 (g)/(h) are replaced (9).
15. OR28: hand-closed curtains read exactly 0 or 100; anything else is calibration (S12), no near-end rule. OR29: Upstairs is daylight-driven from the Bedroom EPP lux (7.4), not a static %. Judge target J43. (Owner answers 15:39 to the two v4.4 11.1 questions.)
14. `docs/dls2-brief.md`: owner, quiet-end wake, away-lamp shift, vacation and the room-by-room cutover are marked superseded by this spec.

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
| OR9 | Keep the `/arrival` endpoint (Tailwind garage close, Protect garage camera, phone shortcut). Amended 2026-12-25: garage signals (`protect-garage`, `tailwind-close`, `tailwind-open`) force household Home for 15 min only when the debounced house state (`house.home`) is Away; while Home or during the 5 min Away debounce they are ignored without changing `forced_home_until` or `away_since`. Any other `/arrival` call (phone shortcut, missing or unknown `reason`) forces household Home for 15 min in every state. Keep arrival lighting. A phone takes minutes to join the house Wi-Fi; a BLE proxy may replace this later. |
| OR10 | (Superseded 2026-12-21, see 0.2a.) A PIR return during the off delay fades the lights back up gradually to target. No instant jump. |
| OR11 | DLS never disables a light for being broken. An offline light is unavailable and falls back into line when it returns. No per-light `enabled: false` for this. |
| OR12 | The EPP radar keeps its range and sensitivity across a reboot (tested 2026-12-04). dls-presence stops the `numbers` replay and `applyStatic` on connect. |
| OR13 | Each room's lux comes from its own sensor. No lux entity is named in config. An Open-Meteo outdoor estimate is the daylight fallback. It replaces the outdoor station and the sun-angle fallback, before go-live. |
| OR14 | Upstairs (master bedroom) uses the Bedroom EPP all day and all night. |
| OR15 | DLS 2 go-live is whole house, go or no-go. Not room by room. |

### 0.2 Earlier rulings still in force

- O1: the sensor's own presence output is the authority. If the sensor no longer sees a person, the room is vacant and the lights go off after the consumer's normal off delay.
- O2: a ghost target, or a static latch that holds a room, is a sensor tuning problem (Appendix A). DLS has no ghost handling and adds no timers or caps on top of the sensor.
- O3: for `xy` rooms only a PIR rise turns lights on, day and night. Radar and static never turn a room on. No time caps. No timer drops a still person. No entry zones. No position-specific rules in DLS. (The v3 Laundry carve-out in O3 is withdrawn by OR5.)

### 0.2a Walk-in fade, owner decision 2026-12-21 (binding, supersedes OR10, OA3, OA4 and every 30 s return fade below)

One walk-in fade for the whole house: 3 s, on the priority lane, straight to the current target. It is not a profile or room setting (`fade_in` is refused in house.yaml). A person who comes back soon after a room empties is a walk-in like any other: no slower return fade and no remembered automatic level. Only a level set by hand within the last 180 s of the room emptying comes back as it was, with the same 3 s fade. The bedroom wake ramp and the 60 s vacancy fade are unchanged. The earlier values (30 s, 3.5 s, 2 s, 1 s) were agent choices, not owner decisions.

### 0.3 Owner answers of 2026-12-04 22:33 (binding)

| ID | Answer |
|----|--------|
| OA1 | DLS 1 is out of scope entirely. No requirement on the legacy OCC consumer. Presence-service work is kept only where DLS 2 depends on it: household Home/Away, `/arrival` (forced Home 15 min; amended 2026-12-25: garage signals only when Away), and the robot input (in the new DLS 2 instance, OA9). |
| OA2 | Laundry has no fallback schedule. While its sensor is down DLS 2 does nothing automatic there: no on, lights left as they are; keypads still work. Living Room falls back to its old (DLS 1) schedule. A sensor room without `hours` simply has no fallback. |
| OA3 | (Superseded 2026-12-21, see 0.2a.) Lights coming back for a returning person always fade gradually. This includes the v8 grace restore (return within 120 s of vacancy). No 1 s jump on any presence return. |
| OA4 | (Superseded 2026-12-21, see 0.2a.) The return fade is the 30 s drift fade. |
| OA5 | Daylight chain: room lux, then the Open-Meteo radiation estimate, then the sun-position curve. The sun curve is a local calculation, never missing, and is not a sensor workaround. (As in DLS 1, which uses the sun curve when cloud data is missing or older than 6 h.) |
| OA6 | A room's sensors are one fused source. The room falls back to its schedule only when the fused source cannot answer (all its sensors down). While any sensor is up, the room uses the sensors that are up. |
| OA7 | Late start: come up in the state that is right for the current time. A restart inside the wake window comes up at the wake level for that moment, with no fade replay. Outside it, the normal present-time state. |
| OA8 | Kept: an unknown declared entity makes the sensor down; the Automation-on walk-in counts as a presence on. Dropped: `hours` required on every sensor room; the rooms.json `sensors` block. |
| OA9 | Cutover runs two presence services side by side. The deployed dls-presence is frozen and keeps feeding DLS 1 untouched until go-live, then is retired. The DLS 2 side is a separate new instance with no legacy or DLS 1 code path: the legacy consumer is deleted from the new code, not kept for compatibility. Both connect to the same ESPHome sensors (ESPHome allows several API clients per device). Household polling (UniFi, Life360) runs in both. `/arrival` points at the DLS 2 instance; the old one is left as it is. |

### 0.4 Rulings of 2026-12-05 (binding)

| ID | Ruling |
|----|--------|
| OR16 | Restart (amends OR7). On start DLS recovers from the last saved state and fast-forwards to the current time, skipping the commands in between. Real light levels and live sensor presence still win; the saved state only supplies running timers and holds (off delay and its start, held scene or hand, wake and fade position, fallback mode). Lights off now: not lit, whatever was saved; saved holds are cleared, except hand-off holds, which stay until an up sensor has reported no presence, and a hand switch-off made during a running wake, which is saved as such and stays until the wake ends, also when the phone alarm then moves (4.3). Presence now: lit, holds kept. Lights on, no presence, and a saved off delay still running at the current time: it continues for its remaining time, holds included. Saved off delay already expired while down: vacancy fade now, holds cleared. No or unreadable state file: the v4.2 behaviour. Wake and fades jump to their present-time position. Shadow keeps no state file. |
| OR17 | Curtains (the Den West and Lounge curtains, both in the Downstairs room today) are in DLS 2 go-live scope. Go-live retires DLS 1 completely. DLS 1 curtain behaviour is ported where the owner wants it. DLS 1's sun-time and cloud-cover glare is replaced by Open-Meteo direct radiation and the sun position per window: glare is high direct radiation with a low sun on that window. |
| OR18 | Shadow must not record hand holds from the difference between its own unsent commands and the real lights after a Control4 reconnect. |
| OR19 | Curtains (answers of 2026-12-05 09:40). (1) DLS 2 sends openness as the Control4 level, 1:1 (DLS 1 sent the Den West curtain openness 25 and it reported level 26). No `open_level` / `closed_level` keys. Wrong curtain ends are a SwitchBot calibration fix, not a DLS mapping. (2) DLS 2 reads curtain position. A position change it did not command is a hand hold that lasts until the next `open_at` or `close_at` boundary; then the schedule takes over. Glare does not override a hand hold. (The owner moves a curtain by hand, fully open or fully closed, when DLS failed to act in time.) (3) No cooldown, no minimum change, no daily cap. Only the glare trip and release hysteresis stays. (4) Nothing is sent while the main Automation switch is off. The separate Curtain Automation switch stays. (5) 12:00: a hand move only ever sends a curtain to 100 or 0; so a hand move is an uncommanded report of exactly 0 or 100 that differs from the current target, and any other report is feedback. (6) 12:00: when a hand hold ended while DLS 2 was down, the scheduled target is re-sent on restart. (7) Both curtains were recalibrated on 12-05; Control4 reports 100 at fully open. |

### 0.5 Rulings of 2026-12-05, Fable set (binding)

Owner rulings on the Fable go/no-go review (`REVIEW-FABLE.md`, majors 1-6, Q1-Q6). Where an earlier ruling or v8 rule says otherwise, these win.

| ID | Ruling |
|----|--------|
| OR20 | Static presence means the room is occupied. A PIR hit in an occupied room changes nothing. A light turned on at night because the radar dropped a sleeper is a sensor problem, not a DLS rule: Bedroom EPP sleeper tuning (Appendix B S6) is a go-live gate. The `bedroom` profile is not changed for it. |
| OR21 | The wake ramp runs only in an occupied room and never in a vacant room. This inverts v8 8.3 ("wake only fills a vacant room"). Days, ramp, level, `hold_until`, the early-end fade (amended 2026-12-25: a room that goes vacant uses the normal 60 s vacancy fade; house Away and a removed or moved alarm keep the 5 min early-end fade), Away ending the session, no replay of a missed wake after a restart and the OR16 fast-forward stay. No wake light is ever on in a vacant room. |
| OR22 | Curtains with no weather reading open and close on their `open_at` / `close_at` times, with no waiting. Only glare moves wait until a weather reading exists. The v4.3 "nothing before the first weather reading" rule and its 6 h clear-sky exception are deleted. |
| OR23 | No alert when a curtain is not at the last sent level. The curtain module raises no alert at all; its logging stays. |
| OR24 | Dusk does not turn lights on during an off delay. On-from-off and upward drift do not run while a room is `clearing`. Only the sources of 4.1 (rule 3, OR3) start a light. |
| OR25 | The per-room `owner` key is removed. There is one whole-house switch (7.9). A config that contains `owner` is refused with a clear error. |
| OR26 | Port the DLS 1 "look lived-in" lighting: the per-room away lamp (one lamp at a level until an off time while the house is Away) and the Vacation Pattern (a deterministic per-day jitter of each room's scheduled off times, away-lamp off time included, up to Vacation Jitter minutes, never crossing noon, with the DLS 1 hash so the same day gives the same shift) (7.8). |
| OR27 | Undecided, not built: a "home but vacant" downstairs level that presence wakes to full lighting (4.5). |
| OR28 | (2026-12-05 15:39, answers 11.1 Q1) A curtain moved by hand reads exactly 0 or 100. If it reads anything else (for example 1 or 99 on the two-motor Lounge), that is a SwitchBot calibration fault to fix (Appendix B S12), not a DLS rule. No near-end hand rule: OR19 item 5 stands as written. |
| OR29 | (2026-12-05 15:39, answers 11.1 Q2) Upstairs (master bedroom) lights to the right level for a bedroom from the Bedroom EPP's own lux, by the daylight rules of 7.4, not a static % from the curve. The `bedroom` profile gets `daylight: true` and the `upstairs` room a `daylight` block like the Living Room; the curve is the ceiling, the room lux sets the level under it. A walk-in by day in a bright bedroom gives 0 or a low level, not a fixed 10 %. |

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
| R11 | Every v8 lighting behaviour the owner asked for is kept, as amended: wake in an occupied room only (OR21), fades, schedules, hand overrides, robot rules, household Away. | 7.3, J32 |
| R12 | Curtains run in DLS 2 from go-live, so DLS 1 retires completely. | 7.6, 7.7, J22-J31, J33, J34, J38 |
| R13 | The house looks lived-in while Away: the DLS 1 away lamp and Vacation Pattern (OR26). | 7.8, J37 |
| R14 | One whole-house live switch; no per-room owner (OR25). The shipped house.yaml runs the house as committed. | 7.9, 10.2, J36, J39 |
| R15 | Alerts and logs name lights and curtains, never only an id. | 7.10, J40 |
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
shadow: false                 # the whole-house switch, with DLS2_SHADOW_ONLY=0 (7.9); no per-room owner
vacation_jitter: 15m          # Vacation Pattern jitter (7.8); the On/Off switch is on the actuator
sensors:
  bar_epp:     { host: <bar_epp_ip>,     class: xy,    pir: motion, presence: occupancy }
  bedroom_epp: { host: <bedroom_epp_ip>, class: xy,    pir: motion, presence: occupancy }
  laundry_ep1: { host: <laundry_ep1_ip>, class: nopos, pir: pir,    presence: mmwave }
rooms:
  living_room:
    source: sensor
    sensors: [bar_epp]
    hours: "sunset-60..23:30" # fallback while all sensors are down (4.4), from DLS 1 (10.2)
    daylight: { dark: 2, bright: 12, own_light: [...] }   # lux from bar_epp; no lux key
    lights: [{ id: 331, name: TV Lights }, { id: 335, name: Dining Lights }, { id: 333, name: Fireplace Lights }]
  downstairs_lamps:
    source: assumed
    hours: "sunset-60..23:30"
    lights: [{ id: 480, name: Living Room Lamp }, { id: 478, name: Lounge Lamp }, { id: 476, name: Den Lamp }]
    away_lamp: { light: 480, level: 30, until: "22:30" }  # DLS 1 live value (7.8)
  upstairs:
    source: sensor            # was assumed in v8 (OR14)
    sensors: [bedroom_epp]
    hours: "sunset-60..22:30" # the v8 assumed hours, now the fallback schedule
    daylight: { dark: 2, bright: 12, own_light: [[0,0],[25,3.2],[50,12.6],[75,24.8],[100,31.3]] }   # OR29: lux from bedroom_epp; own_light measured 2026-12-02
    lights: [{ id: 337, name: Ceiling Lights, max: 30 }]
    wake: { days: [mon, tue, wed, thu, fri], ramp: 30m, level: 15, hold_until: "07:45" }   # occupied only (OR21)
  laundry:
    source: sensor
    sensors: [laundry_ep1]    # no hours: no fallback (OA2)
    robot: { name: Laundry, dark: 18, level: 35 }          # lux from laundry_ep1; no lux key
    lights: [{ id: 568, name: Laundry }]
curtains:
  Den West: { id: 493, facing_deg: 90,  open_at: "sunrise+5", close_at: "sunset+10", glare_threshold: 0.35, glare_position: 25 }
  Lounge:   { id: 499, facing_deg: 270, open_at: "sunrise+5", close_at: "sunset+10", glare_threshold: 0.35, glare_position: 25 }
# outdoor_estimate: { dark: <lux>, bright: <lux> }        # Open-Meteo (7.4); unset until shadow data
```

- `hours` on a `source: sensor` room is optional. With `hours`, the room runs that schedule while all its sensors are down. Without `hours`, the room has no fallback (4.4).
- Living Room fallback `hours` are derived from DLS 1 (10.2): DLS 1 turns the Living Room on by daylight (below `on_daylight` 0.3), off at 23:30 with a 30 min off ramp. DLS 2 `hours` has no daylight trigger; the closest is `sunset-60..23:30` (11.1).
- **Lights are `{ id, name }` (v4.4, 7.10).** `name` is the light's Control4 name and is required; a bare number or a light without `name` is refused with an error naming the room. `max` and `min_on` stay optional. No `enabled: false` for broken lights (7.5). Scenes keep light ids (they are wire values).
- **No `owner` key (OR25).** A room with `owner` is refused (3.4); the whole house is live or shadow by one switch (7.9).
- Curtain `id` is the Control4 proxy id (wire only, 7.7); the key is the curtain's Control4 name.
- **Upstairs daylight (OR29).** The `bedroom` profile has `daylight: true`. The `upstairs` `daylight` block starts at the Living Room values (`dark: 2`, `bright: 12`; both rooms use EPP lux, which reads low until the EPP gain fix) and is tuned from shadow data. Its `own_light` table is the 2026-12-02 22:45 measurement of the Ceiling Lights on the Bedroom EPP (raw lux minus the 1.9 lx baseline: 25 % 3.2, 50 % 12.6, 75 % 24.8, 100 % 31.3).
- The core has no tunable values. `off_delay`, `off_delay_held` and `off_delay_night` above `0s` are refused at config load; a room reported clear becomes `vacant` and fades off at once.

### 3.4 Removed keys and mechanisms

The config loader rejects each key below with an error that names the key and says it was removed by this rewrite. It rejects a removed key wherever it appears (root, sensor, room or profile), and it raises a config error, not a crash, when `sensors` or `rooms` is not a mapping.

- house.yaml, pre-v1: `on_evidence` (`agree_window`, `night_gate`), `sensor_night` (with `stuck`), `night_pir`, `evidence`, `static_trust`, `track`.
- house.yaml, v1: `entry_zones`, `day_on`, `probe`, `unconfirmed_max`, `still_max`, `mask_dwell`, `exit_grace_s`.
- house.yaml, v2: the whole top-level `presence:` block and each of its keys (`night`, `frame_ms`, `jump_max_m`, `pir_pair_s`, `confirm_travel_m`, `reacq_radius_m`, `handoff_s`, `moving_min_m`, `move_window_s`, `no_evidence_grace_s`, `position_missing_s`, `long_hold_alert`); per-sensor `static` and `targets`; per-room `presence.ghost_masks`.
- house.yaml, v4: profile `uncertain_off`; `outdoor_lux`; `daylight.lux`; `robot.lux`; a light's `enabled` key.
- house.yaml, v4.3: a curtain's `open_level` and `closed_level` (OR19).
- house.yaml, v4.4: a room's `owner` (OR25). The error names the room and says: "`owner` was removed (v4.4, OR25): go-live is whole house; set `shadow: false` and `DLS2_SHADOW_ONLY=0` instead". The whole config is refused, as for every key in this list.
- Environment (DLS 2): `DLS2_TRACK_DISTANCE_M`, `DLS2_TRACK_WINDOW_S`, `UNKNOWN_DEGRADED_SEC`, `DEGRADED_VACANT_AFTER`. A set variable is logged as removed and ignored.

Removed mechanisms (listed once here): tracks, trust and birth classes, frame pairing, slot handoff, still anchors, adoption, visit confirmation, moving-exit and exit-evidence close rules, the no-evidence grace, the long-hold alert, the cross-room handoff hook (C-3), ghost masks, entry zones, position_missing handling, the fresh-static rule, the `PROBE` / `STILL` phases; and in v4: the Laundry room-ID exception and its frozen constants, the agreement window, the night gate, the stuck timers and trip, the `uncertain` state and `uncertain_off`, static trust and its radar re-stamp, the second-signal evidence list, the whole-device missing-state gate, the PIR-only capability fallback, the lit hold on link loss or unknown, the 180 s degraded step, the 2 h degraded vacancy, the persisted lit flag, the outdoor station daylight fallback, and per-light `enabled: false`; in v4.4: the per-room owner, the sensor-room wake quiet end, the v8 ±15 min away-lamp shift, the curtain weather wait and the curtain clear-sky DNI. (The sun-position curve stays as the last step of the daylight chain, OA5. The legacy fallback tracker and connect-time radar replay live in the out-of-scope DLS 1 path, 7.1.)

## 4. Event rules

### 4.1 What may turn a light on (OR3, R1, R3a, R3b)

Only the sources in this table may turn a light on. Any other path that turns a light on is a defect.

| Source | What it covers (v8 transition) |
|--------|--------------------------------|
| Presence | a room sensor on-edge (ON-1, ON-2 below): walk-in, grace restore, PIR return during `clearing` (4.2), on from off while the room is `people` (never `clearing`, OR24), and the Automation-on walk-in for a room whose lit period started from presence (v8 9.4); household: assumed-room Home edge, and the away lamp while Away (7.8) |
| Arrival | the `/arrival` endpoint and the house Away to Home edge after dark (OR9, 7.3) |
| Robot | robot on in a dark room (v8 8.5) |
| Power recovery | the startup rule (4.3) and a light that returns from offline (7.5) |
| Schedules | wake in an occupied room (7.3, OR21), hours start in an assumed room, and the fallback `hours` of a sensor room whose sensors are all down (4.4) |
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

- After `release` the room becomes `vacant` and fades off at once.
- **(Superseded 2026-12-21, see 0.2a.) A returning person: lights always fade back gradually (OR10, OA3, OA4).** This is a general rule for every presence return: an on-edge during `clearing`, and the v8 grace restore (a person seen during the vacancy fade or within 120 s after it). The room returns to `people` at once, but no light jumps:
  - a light already at its target gets no command;
  - a light below its target rises to it by one 30 s fade (the drift fade) on the normal lane;
  - the grace restore keeps its v8 choice of level (snapshot, or the current target when the curve moved more than 10 points) and its re-adopted overrides; only its fade changes, from 1 s to 30 s;
  - a held light keeps its hold.
  This replaces Build A's re-sent `SET` of `max(target, current)` and the v8 1 s grace restore fade. Since 2026-12-21 every walk-in uses the 3 s house fade (0.2a).
- A presence re-rise with no PIR after release does not turn an `xy` room on. The sensor said vacant; O3 forbids a non-PIR on there.
- The core adds no stillness timer. The only time values are the sensor's own timeouts (PIR motion timeout, device occupancy timeout) and the 3 min drop grace (4.4).
- No time-of-day edge causes an on, a hold change or a release.
- A latched sensor holds its room for as long as it reports presence. No DLS rule ends that hold. The fix is on the sensor (Appendix A, Appendix B).

### 4.3 Startup, restart, power recovery and reconnect (OR7, OR16)

**Recover and fast-forward (OR16).** On start DLS 2 recovers from the last saved state and fast-forwards to the current time. It sends none of the commands that fell due while it was down. Real light levels and live sensor presence always win. The saved state never decides on its own that a room is lit; it only supplies the running timers and holds:

- the off delay (`clearing`), its start time and its length;
- held scenes and hand overrides (v8 6), with their end rules;
- the wake session and any stepped fade, with their position;
- fallback mode (4.4) and the time it started.

**When state is saved (v4.4, Fable MINOR 2).** The state file is written at once on every room occupancy change (an edge into or out of `people`, `clearing`, `vacant`, `robot`, `wake`, `sensor` / `fallback` mode), on every new hold (hand override, scene hold, wake hand hold, curtain hand hold), and whenever a light's saved wake-on evidence changes, as well as on a curtain command receipt (7.6), on the existing once-a-minute save and on a clean stop. So a hold, wake-on evidence or off delay that began seconds before a crash or power cut survives it. Shadow writes no state file.

At every start of DLS 2:

1. Read the real light levels from Control4 (the first `SNAP`).
2. Read each sensor's current states after it connects.
3. Read the state file. Advance every saved timer to the current time.
4. Per sensor room, once its start-up read is complete (step 6):

| Real lights now | Live presence now | Saved state | Result |
|-----------------|-------------------|-------------|--------|
| off | presence (PIR True or the presence entity True on an up sensor), or the sensors cannot say: not reported yet, down, or an entity unknown | a hand-off hold (a light switched off by hand, not by a scene) | Not lit, no command. The hand-off holds are **kept**; other saved holds for the room are cleared (see below). It needs a normal on-edge (4.1). |
| off | any other case | any | Not lit, whatever was saved. Saved holds for the room are cleared, except a switch-off made during the running wake (see below). It needs a normal on-edge (4.1). In a `hand: level` room with live presence, a restart that reads the light off keeps the visit and derives the re-on (v8 9.3). |
| on | presence (PIR True or the presence entity True on an up sensor) | any | Lit (`reason` `pir` or `presence`). Saved holds are kept. The v8 reconcile rules (v8 9.3) apply to each light. |
| on | no presence | an off delay that is still running at the current time | The off delay continues for its remaining time, holds included. A PIR rise in that time returns the room to `people` (4.2). |
| on | no presence | an off delay that expired while DLS 2 was down, or no off delay saved | Vacancy transition now (v8 9.3 row "differs, sensor room vacant"). Saved holds are cleared. |

At a restart, when no light of a `hand: full` room is read on and its sensors report presence or cannot say, a light read `0` against a saved on or scene hold, or against a last command above `0` that no newer command explains, first gets a hand-off hold (v8 9.3). The table then counts it as one. The W1 exception applies here too: while today's wake runs (see "A switch-off during the wake" below), a light that was not last heard on during that wake gets no hand-off hold; its switch-off is cleared, as at the ramp start.

**Kept hand-off holds (dark room, presence or no answer).** A hand-off hold is deleted for an empty room only once an up sensor has positively reported no presence: every declared entity known and False, and no up sensor True. A sensor that has not reported yet, is late or is down does not make the room empty. The room is not lit, so no release edge can come. A hand-off hold the wake ramp had set aside (7.3) is kept too, and a hand that switches a light off in this state records a hand-off hold, as in a `people` room. The room's hand-off holds end when:

- an up sensor reports no presence:
  - at the start-up read or the return from fallback: at once, with no vacancy snapshot, so the next walk-in lights as usual;
  - later (a sensor that connects or reports after the room started): at once, as at a normal vacancy, with the vacancy snapshot, so a quick return finds them again. A walk-in inside the snapshot grace after it (vacancy fade + 120 s) gets the hold back. A walk-in after that lights as usual;
- the wake ramp starts (7.3, W1), as for any hand-off hold, except a switch-off saved as made during that day's wake (below). This also applies to a wake in fallback mode (4.4), unless the sensor-room rule had already run that day's ramp start.

**A switch-off during the wake.** Whether a switch-off was made during the wake is saved when the hand acts, as the hold's kind (`wake_hand`): today's wake is running (from its ramp start to `hold_until`, the day not ended). Away does not matter for this: the phones can be wrong, and a switch-off by somebody in the room has to stay. It is never worked out later from the ramp start, which an alarm report can set or move after the hand acted. So a switch-off made before the day's wake existed (no alarm yet) does not block its ramp: the ramp start clears it. For a switch-off first read after an observation gap (a brain restart, a link drop or Automation off/on, including at a later periodic `SNAP`), the read time never decides it: it is marked `wake_hand` only if today's wake was running, as known then, when DLS last heard the light on. Each readable on report in a sensor room with a wake saves that wake's local day per light (or clears it when no wake is running), including a mid-fade periodic `SNAP` and a reconcile `SNAP`; off and unreadable reports leave it unchanged. With no saved evidence, or a state file from before this field existed, a switch-off read after a gap is a plain `hand` off. A restart judges by the evidence on disk. If a write fails (which raises the state-write alert) or the brain stops before it (which raises none), a lost new mark reads as a plain `hand` off, and a lost clear leaves today's mark, so the switch-off reads as `wake_hand`. A saved one is not cleared again that day (7.3): no ramp start clears it, also after the alarm moved. It stays through a restart, fallback and the sensor's return, whether the sensor then reports presence or nobody, so the sleeper who is seen later in the wake stays dark. In an empty room it stays while today still has a wake, up to its `hold_until`, also when the ramp has moved later; it ends with the alarm removed, when Away ends the day, or when the house is Away while no wake is running. When the wake ends, a hold kept for an empty room ends at once when an up sensor reports no presence, as above, with the vacancy snapshot. A release by the sensor after it saw the room occupied is a normal vacancy and clears the hold, as at any other time. A keypad scene that switches a light off while the wake runs is saved the same way (on the scene hold, also when it follows a hand within 5 s), so the ramp start does not clear it, also after the alarm moved. It is still not a hand-off hold: a room judged not lit at a start or a return clears it (OR16), as it clears any scene hold. A hand-off hold of an earlier day is cleared as usual. A switch-off judged a hand after a gap, on a light not last heard on during that wake (no saved evidence included), depends on when it is read (W1). While the wake runs (from the ramp start to `hold_until`, the day not ended), it counts as made before the wake: it is cleared, also when the read comes after the ramp start, and no hold is kept for it. In a room with a phone alarm, a withdrawn wake gives it back (7.3). Before today's ramp start, or once the wake is over, it is an ordinary `hand` hold (a hand-off hold, 7.3). The ramp start clears a hold read before it, as for any hand-off hold.

Entering fallback (4.4) does not end any hand-off hold, in or outside the room's `hours`, at home or Away, and neither does a house-Away edge while the room is in fallback: a down sensor cannot say that the person has gone. The return from fallback applies the table again, which clears them if nobody is present. If a sensor never comes back, the hold stays until the wake ramp or a newer hand change: the light stays off, a hand can switch it on, and `presence_sensor_down{sensor}` is raised (8.2).

An on-edge makes the room lit and the normal rules take over (the held light stays off). Until the holds end the room counts as occupied for the house-Away hold clearing (v8 6) and for arrival lighting (v8 8.5): neither touches it. A room that has not started is left alone by the house-Away clearing too: the table settles its holds when it starts. A later restart applies the table again. The same table applies on the return from fallback (4.4).

5. A sensor counts as down when it has not connected by the 30 s start-up ceiling (step 6). Then `presence_sensor_down{sensor}` is raised (Neon MAJOR, 8.2). If all of a room's sensors are down at that point, the room's 3 min grace (4.4) is counted from the start. If the state file shows the room already in fallback mode, the room resumes fallback at once with no new grace.
6. Start-up read is complete for a room when every declared entity of every one of its sensors has reported a value, or the sensor is down. A PIR-only report counts (Neon MINOR, 8.2). The v8 30 s ceiling is the upper bound. A light that reads `-` is not lit; a room whose row in step 4 depends on such a light is not started until it is read, or one of the events in v8 9.3 ("A room start and a light that reads `-`") ends the wait. The 2 minute limit of v8 9.3 does not count time down: a link drop, or Automation on, starts the room wait again at the next reconcile snapshot. A room the sensors still hold, started with a light unread, judges that light's first read after the limit as dls2-brief 9.3 says: a lit read in a room still held and vacant lights the room again, and nothing is faded off; a room released before that read, or reported empty, with nobody reported since, fades the lamp as usual, also when its sensors can no longer say.

**No state file.** With no state file, or one that cannot be read, step 4 runs without saved state: lights on and presence, lit; lights on and no presence, vacancy transition; lights off, not lit (the v4.2 rule). Fallback starts with a fresh grace.

**Shadow (OR16, OR18).** Shadow keeps no state file. Its state lives in memory and survives a brain rebuild inside the same process. A process restart in shadow starts fresh, by the "No state file" rule. Shadow never records a hand hold from the difference between its own unsent commands and the real lights after a Control4 reconnect: in shadow, the reconcile after a reconnect does nothing for a light that already has a virtual last command. The first-start reconcile (a light with no last command) still runs.

**Late start (power outage, long downtime) (OR7, OA7, OR16).** The house comes up in the state that is right for the current time. A missed fade is never replayed; wake and fades jump to their present-time position:

- inside the wake session (from `wake - ramp` until `hold_until`, on a wake day, effectively Home; 7.3): a sensor room that is occupied once its start-up read is complete (step 6) comes up at the wake level for that moment (the clock level during the ramp, the wake level after it), with no fade replay. A sensor room that is vacant gets no wake light (OR21); if its lights are on it follows the table in step 4. A room in fallback mode, and an assumed room, use the assumed-room wake rule at the level for that moment;
- a wake session that was running before the stop (saved wake state) continues by 7.3 at its present-time position; a saved early-end fade jumps to its present-time position;
- outside the wake session: the normal present-time state;
- an assumed room inside its hours while effectively Home: on at the current target, no `start_fade` replay.

**Reconnect.** Every connect, reconnect or `on_up` starts a fresh baseline for that sensor. The first value of each entity after the connect is a baseline, whatever order the transport delivers `on_up`, the entity list and the first states. A link-up event is published before any state of that connection on every path (adapter, runtime replay). This closes the Neon MAJOR where an `on_up` without an entity list compared an initial `True` with the old `False` (8.2).

**On holds after a gap.** After a restart, a reconnect or Automation off and on, a saved non-scene on hold that the light no longer shows, and no command of ours explains, is replaced as by a hand (v8 9.3). A scene on hold read off on the first read after a restart, a reconnect or Automation off and on is also replaced as a hand switch-off, unless a newer command of ours explains the 0; a scene off hold, a scene on hold read on and shadow stay unchanged.

**An end-fade raise with the brain up.** It ends when its fade back to off is over (`end_time` + `end_fade`), also when that fade never reached the lamp: no hold is left and nothing more is sent (v8 9.3).

- If the room is in a lit period and the sensor returns inside the grace, hold and release continue from the new states.
- If the room is in fallback mode, the return follows 4.4.

### 4.4 Dropped sensor (OR8, OA2, OA6)

A sensor is **down** when its link is down, when it is missing a declared entity (3.2), or when a declared entity reports unknown (`None`, `missing_state`) (OA8). `presence_sensor_down{sensor}` is raised at the drop and cleared on return.

A room's sensors are one fused source (OA6). While any of them is up, the room runs on sensor rules with the sensors that are up; a down sensor simply gives no on, no hold and no release. The rules below apply only when **all** of a room's sensors are down. (Every room has one sensor today, so in practice this is "the room's sensor is down".)

| Phase | Rule |
|-------|------|
| Grace, first 3 min | The room keeps its present state. A lit room stays lit (`reason` `link_down` or `unknown`). A dark room stays dark. Off delays already running continue. |
| After 3 min, room with `hours` | The room enters **fallback mode** (`to_fallback` edge). It runs as a room without a sensor: v8 8.2 assumed-room rules with the room's `hours`, effective Home, the away lamp if any (7.8), Vacation-shifted off times (7.8), and the assumed-room wake rule (hold to `hold_until`). The change uses the assumed-room transitions of v8 7. Today: Living Room (its DLS 1 hours, 3.3) and Upstairs. |
| After 3 min, room without `hours` | The room enters fallback mode with **nothing automatic**: no on (robot light included), no off, lights left as they are. Lutron dimmers and keypads still work. Today: Laundry (OA2). |
| Sensor returns | Back to sensor rules (`to_sensor` edge) once the returning sensor is **ready**: every declared entity has reported a known value on the new connection (4.3 step 6; Fable MINOR 1). Until then the room stays in fallback mode and no value of the new connection counts as a hold. If a declared entity has not reported 30 s after the link-up, or reports unknown, the sensor is still down (3.2) and the room stays in fallback. At `to_sensor` the startup rule of 4.3 applies to the room: lights on and presence, the lit period continues; lights on and no presence, vacancy transition at once (no off delay); lights off, wait for an on-edge. |

- This replaces the DLS 2 lit hold on `link_down` / `unknown`, the 180 s degraded step and the 2 h degraded vacancy.
- A vacant room with a down sensor raises only `presence_sensor_down`, not a room-level "sensors unavailable" alert.

### 4.5 Future work (not built)

- An open-concept presence group could later let one room's PIR or presence inform an adjacent room's release. v4 adds no hook for it.
- Scenes as a full hold until disabled (OR3).
- A BLE proxy as a presence source (OR2, OR9).
- A "home but vacant" downstairs level that presence wakes to full lighting (OR27). Undecided by the owner; not specified and not built.

### 4.6 Timing budget (R1)

| Step | Budget |
|------|--------|
| ESPHome push of the PIR binary (unthrottled) | about 0.1-0.3 s |
| core decision, in the callback | ≤ 0.05 s |
| publish: DLS 2 brain event | ≤ 0.5 s |
| EA-1 to Lutron command start | about 0.3-0.5 s |
| total, PIR rise to light starting to rise | **≤ 2 s** |

The walk-in fade (3 s, 0.2a) starts at the command. A Laundry EP1 that is slower than this budget is a sensor fix (Appendix B), not a DLS rule.

## 5. Rooms (OR5, OR14)

The v3 section 5 and its Laundry exception are removed. Every room follows its sensor class. This table only lists what config gives each room; it adds no rule.

| Room | Sensor (class) | On path, day and night | Hold | Fallback while all sensors are down (4.4) |
|------|----------------|------------------------|------|-------------------------------------------|
| Living Room | `bar_epp` (xy) | PIR rise | PIR or `occupancy` | `sunset-60..23:30`, from DLS 1 (3.3, 10.2) |
| Upstairs (master bedroom) | `bedroom_epp` (xy), all day and night | PIR rise | PIR or `occupancy` | `sunset-60..22:30`, wake by the assumed rule. With the sensor up, wake runs only while occupied (7.3, OR21). Level from the room's own lux under the curve (7.4, OR29) |
| Laundry | `laundry_ep1` (nopos) | PIR rise; `mmwave` rise from clear | PIR or `mmwave` | none: nothing automatic, keypads still work (OA2) |
| future FP300 room | FP300 (nopos) | PIR rise; presence rise | PIR or presence | its `hours`, if any |
| presence-only room | `nopos-nopir` | presence rise | presence | its `hours`, if any |

Every sensor room has an instant on path. The hallway PIR view and the slow EP1 are sensor fixes (Appendix B). Until they are fixed, a hallway pass may light Laundry; that is accepted, not worked around.

## 6. Accepted behaviour and failure modes

### 6.1 Accepted behaviour (the cost of O1, O2 and OR1)

- A real PIR-started lit period followed by a ghost or a static latch keeps the room lit for as long as the sensor says present. At the old aim this was observed for up to 22.5 h (2.4).
- A cat PIR rise while the presence entity is already latched True starts a lit period that lasts while the latch lasts.
- A ghost with no PIR-started lit period cannot light an `xy` room. The 12-02 23:07:41 start had no PIR for 16 min and stays dark.
- A still person the sensor stops seeing (presence False, PIR False) is released, then dark at once, until the next PIR rise.
- A Laundry hallway pass seen by the EP1 PIR lights Laundry for the PIR time, until the EP1 is fixed.
- Static presence is occupancy (OR20). A PIR rise in an occupied room changes nothing. If the Bedroom EPP drops a sleeper, the room releases and goes dark at once; the sleeper's next PIR rise (turning over, a cat) is a walk-in and lights the room at the `bedroom` curve level. That is a sensor problem closed by S6, a go-live gate, not a DLS rule.
- Wake needs an occupied room (OR21). A sleeper the sensor does not see gets no wake ramp; a released room ends the day's wake light.
- A latched sensor in Upstairs keeps the room occupied, so the wake runs to `hold_until` and then the room follows its curve while the latch lasts (7.3).
- When all of a room's sensors are down for more than 3 min, the room runs its fallback schedule, even with a person in it. Laundry has no fallback, so its lights stay as they are until a sensor returns or someone uses a keypad.
- Curtains (Fable MINOR 3, kept as written by the owner's hand rule): one stray report of exactly 0 or 100 that differs from the target, outside the guard window, starts a hand hold until the next boundary. Whether the proxy ever sends a stray end is unverified (10.2).
- Curtains (Fable MINOR 4, kept): a hand move is not detected while a command is pending, while either switch is off, or inside the 240 s guard window after a send receipt (7.6). Main Automation Off-to-On does not clear the last sent level (only Curtain Automation On does), so a curtain moved while Automation was off is corrected only at its next target change.
- Curtains: a hand pull on the curtain itself is seen only at the SwitchBot cloud poll (default every 300 s, 7.6). A command that the curtain does not carry out is not retried and raises no alert (OR23); the next target change commands it again.
- These costs are closed by sensor fixes, not by DLS (Appendix A, Appendix B).

### 6.2 Failure modes

| # | Failure | Behaviour | Light outcome | Test |
|---|---------|-----------|---------------|------|
| F1 | All sensors down while lit | 3 min grace (`link_down` / `unknown`), then fallback mode | stays on for 3 min, then follows the room's `hours`; with no `hours`, left as it is | J10 |
| F2 | All sensors down while vacant | no on; after 3 min, fallback mode | dark for 3 min, then the `hours`; with no `hours`, left as it is | J11 |
| F3 | Reconnect with a latched ghost, PIR False | baseline only, no edge | no on | J9 |
| F4 | Restart or power recovery | recover saved timers and holds, fast-forward; real light state and live presence win (4.3) | lights on with presence stay on, holds kept; lights on without presence finish a still-running off delay, else fade off; dark rooms stay dark | J16, J21 |
| F5 | Cat PIR, no radar, presence False | ON-1, then release when PIR and presence are False | lit for PIR time | J7 |
| F6 | Ghost or static latch, no PIR, `xy` room | never an on | none | J3 |
| F7 | Ghost or latch after a real lit period | sensor says present | lit while present (6.1) | J8 |
| F8 | Person enters an `xy` room with no PIR rise | no on from radar or presence | dark until the first PIR rise; every observed entry had PIR | J3 |
| F9 | Still person the sensor misses | release when PIR and presence are both False | dark at once until the next PIR rise; tuning (2.5) | J5 |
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
- keep and own: household Home/Away polling (UniFi, Life360), the `/arrival` endpoint forcing household Home for 15 min (OR9, amended 2026-12-25: garage signals `protect-garage`, `tailwind-close` and `tailwind-open` force Home only when the debounced house state is Away; HTTP replies `submitted`, the service records a `submitted` trace with a per-request id at once, and the brain supplies the matching `forced` or `ignored` outcome, or after 60 s without one the service records `no_outcome`), and the robot input if DLS 2 receives it through this service at port time;
- defaults in the committed source are placeholders (Fable MINOR 7; the repo is public): no phone model as the default phone name, no first names in the people example, no host name. Real values come from the environment or the stack config. The new instance listens on its own port, not the legacy instance's default;
- room sensors reach DLS 2 through `dls2rt/adapter.py` (7.2), which connects to the ESPHome sensors as its own API client.

No DLS 2 rule may depend on the legacy instance.

### 7.2 DLS 2 brain (G6)

- `occupancy.py`:
  - delete the Laundry room-ID exception and every constant frozen for it; delete `_entry_ready`, `night_gate_starts`, `next_deadline` (night gate), `_refresh_static_trust`, `_default_static_deadline`, the stuck timers, `stuck_tripped`, the `uncertain` state and `uncertain_off`, the `evidence` policy, the degraded flag and 2 h timeout, and the `SensorReading.radar_at` / `pir_cleared_at` agreement bookkeeping;
  - occupancy states become `vacant`, `clearing`, `people`, `robot`, `wake`, plus the room mode `sensor` / `fallback` (4.4). Persisted old `uncertain` records load as `vacant` and the room is judged by 4.3;
  - `step_sensor_room` maps core edges: `on` → `people` on the same call; `release` → `clearing`; an on-edge during `clearing` or the grace window → `people` with the gradual return of 4.2; `to_fallback` / `to_sensor` → 4.4.
- `brain.py`: the startup re-read and reconcile follow 4.3. A vacant re-read never becomes `people` from radar or saved state. The `A on` walk-in (v8 9.4) applies only to a room in a presence lit period.
- `config.py`: add per-sensor `class`, `pir`, `presence`; allow optional `hours` on a sensor room (fallback, 4.4); reject every key in 3.4 wherever it appears (v4.4: `owner`); raise `ConfigError` for a non-mapping `sensors` or `rooms`; lights are `{ id, name }` (7.10); top-level `vacation_jitter` (7.8).
- `dls2rt/adapter.py`: delete `RadarTarget.sample`, `radar.moving`, the motion window, `reset_motion` and the whole-device missing-state gate; forward each declared entity to the core on its own (per-field unknowns); track the link as not-yet-seen / up / down so a sensor that never connects is reported down (4.3); publish a link-up before any state of a connection (4.3). Keep the `ld2450_target` Loki line as tuning evidence only.
- `dls2rt/runtime.py`: drop `DLS2_TRACK_DISTANCE_M` / `DLS2_TRACK_WINDOW_S` parsing; on replay, a link-up is ordered before every state of that connection.
- `dls2rt/introspect.py`: log link events and per-entity unknowns to the Loki `sensor` stream.
- `state.py`: no lit flag. Keep the v8 state table (wake session and fade position, clearing countdown with its start and length, overrides and scene holds, robot, house state), plus fallback mode and its start, plus each curtain's last sent target and time, its glare state and any curtain hand hold with its end boundary (7.6). Saved at once on an occupancy change and on a new hold (4.3). Start-up uses it by 4.3 (OR16). Shadow writes no state file.

### 7.3 v8 behaviour the port keeps (R11)

The rewrite changes how a sensor room becomes and stops being occupied. It keeps every v8 lighting rule the owner asked for:

- **Wake in an occupied room only (OR21; replaces v8 8.3 for sensor rooms and the v4 quiet-end rule).** v8 8.3 filled a vacant room and ended 15 min after the room went quiet. Both are gone. In a sensor room with a `wake:` block:
  - **Session.** On a listed day while effectively Home, the session runs from the ramp start (`wake - ramp`) to `hold_until`. Away (after its debounce) ends the session for the day. The days, `ramp`, `level` and the v8 stepped ramp (1-point steps, each a 60 s fade, the last ending at `wake`) are unchanged.
  - **Occupied** means room occupancy `people`. `clearing`, `vacant` and `robot` are not occupied for wake. No wake light is ever started or raised in a room that is not `people`.
  - **Occupied at the ramp start** (the sleeper is seen): the wake takes over from the curve. Each light follows the ramp's clock level, then the wake level from `wake` until `hold_until`. The wake never lowers a light: a light already above the clock level stays until the ramp passes it.
  - **Off hold at the ramp start.** A hand-off hold on a light of the room (the light switched off by keypad at bedtime) is cleared at the ramp start, so the ramp can run. A hold at a level above 0 is kept. A hand change during the session is a hold as usual (v8 6) and is not cleared again that day (11.1, writer choice); a switch-off is saved as made during the wake (4.3), so a later ramp of the same day does not clear it.
  - **Becomes occupied after the ramp start and before `hold_until`** (walk-in or return): the lights go to the wake level for that moment (the clock level during the ramp, the wake level after it) by one 30 s fade (the return fade of 4.2), with no replay of missed steps; the ramp then continues on the clock. This is the late-start rule of 4.3 applied to a walk-in (11.1, writer choice).
  - **Goes vacant mid-session** (core `release`): the room becomes `vacant` at once and gets the normal 60 s vacancy fade (amended 2026-12-25; the 5 min early-end fade stays for house Away and a removed or moved alarm). The session stays open: a PIR return before `hold_until` brings the room back to `people` and the lights back to the wake level for that moment by the 30 s return fade (11.1, writer choice).
  - **Vacant for the whole session:** nothing is sent. No wake light, no quiet wait.
  - **At `hold_until` while occupied:** the session ends and the room's normal `people` target (the profile curve) takes over by drift, with no fade-out.
  - **Fallback mode (4.4):** the sensor cannot say vacant, so the room uses the assumed-room wake rule (hold to `hold_until`), as every fallback schedule does. Assumed rooms are unchanged.
  - **Restart (OR16):** no missed wake is replayed; the session and any early-end fade jump to their present-time position (4.3). Saved: session day, ended flag, early-end fade start and level.
- **Fades and transitions (v8 7)**, with the change of 4.2: every walk-in, returns included, fades over 3 s (0.2a).
- **Schedules**: curves, `hours`, `start_fade` / `end_fade`, night glide. The away lamp and the Vacation Pattern follow DLS 1 (7.8), not v8 8.2.
- **Hand overrides (v8 6)**, colour holds and the `hand: level` re-on.
- **Robot rules (v8 8.5)**, with lux from the room's own sensor (7.4).
- **Household Away and Home (v8 8.2, 8.5)**, with room occupancy outranking house Away.
- **Arrival (OR9, amended 2026-12-25).** `/arrival` forces household Home for 15 min in DLS 2 (not a single pulse). Away debounce does not run during those 15 min. Garage signals (`protect-garage`, `tailwind-close`, `tailwind-open`) force Home only when the debounced house state (`house.home`) is Away just before the step; while Home or during the 5 min Away debounce they change nothing (they do not start, extend or clear `forced_home_until` and do not reset `away_since`). Any other `/arrival` call (phone shortcut, missing or unknown `reason`) forces Home for 15 min in every state. The Away to Home edge after dark gives arrival lighting by v8 8.5.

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
- One exception, a light held off: after an observation gap (this return, a restart, a reconnect, Automation off and on), a light that reads on against a non-scene off hold ends in the same hold state as a live hand at that level, and no stored copy of the off hold is left (v8 9.3 gives the detail). A bulb that is held off and comes back on with its power therefore stays on. A sensor room that a restart judges vacant and whose holds are not kept follows 4.3 instead: holds cleared, light faded, nothing recorded. A scene off hold, a scene on hold read on and shadow are unchanged; a scene on hold read off after a restart, a reconnect or Automation off and on, with no newer command of ours explaining the 0, is a hand switch-off.

### 7.6 Curtain module (OR17, OR19)

DLS 2 drives the Den West curtain and the Lounge curtain (SwitchBot Curtain blind proxies, both in the Downstairs room today). This replaces DLS 1's curtain automation (DLS 1 1.9.0 to 1.17.11), so go-live retires DLS 1 completely. The rules below port DLS 1's schedule, with the glare model replaced (OR17) and the owner's answers applied (OR19): no level mapping, a real hand hold, and no rate limits.

**Switches (OR19).** Nothing is sent while the main Automation switch is off (v8 9.4). The separate "Curtain Automation" switch stays, default Off; while it is Off, DLS 2 sends no curtain command either. Shadow sends nothing (would-be log only). Both switches live on the actuator (7.7).

- When Curtain Automation turns On, the module clears each curtain's last sent level, so the first tick sends the present target even if it equals the old last sent level (REVIEW-OPUS-3 m3).
- When Curtain Automation turns Off, every pending command (sent but not yet receipted) is cleared (m4).

**Config** (house.yaml, top-level `curtains:`, one entry per curtain, named by its Control4 name). Fields and DLS 1 defaults: `id` (the curtain's Control4 device id, used only on the actuator wire, 7.7), `facing_deg` (compass direction the window faces), `open_at` (`sunrise+15`), `close_at` (`sunset+30`), `glare_threshold` (0.35), `glare_position` (25). Times are `HH:MM` or `sunrise±min` / `sunset±min`, resolved to the exact crossing, not to a pass. `close_at` must be later than `open_at` on the same day; times do not wrap past midnight. The live DLS 1 values (read 2026-12-05) are in 10.2. A curtain without `id` is not wired; that is logged, not alerted (OR23).

**Target openness** (0 = closed, 100 = open), worked out on every brain tick:

1. A hand hold is active (below): no target; DLS sends nothing.
2. Before `open_at`, or at or after `close_at`: closed (0). This is the night rule. It clears the glare state.
3. Otherwise, glare tripped (below): `glare_position`.
4. Otherwise: open (100).

**Glare (OR17, replaces DLS 1's cloud-cover model).** Glare is high direct radiation with a low sun on that window:

- `front = cos(sun azimuth − facing_deg)`. Glare is 0 unless the sun is at least 3 degrees up and `front > 0` (the sun is in front of the window).
- `glare index = front × cos(sun elevation) × DNI / 1000`, where DNI is the Open-Meteo `direct_normal_irradiance` in W/m² (fetched with the daylight values of 7.4). `cos(elevation)` is the vertical-window term: a low sun in front of the window gives the most glare.
- **No weather reading (OR22).** A usable reading is an Open-Meteo reading not older than 6 h. With no usable reading (none yet since the process start, or the newest older than 6 h), the open and close schedule runs on its times with no waiting: rule 2 above sends `CLOSE` at `close_at` and rule 4 sends `OPEN` at `open_at`. Only glare waits: the glare state is frozen as it is (it neither trips nor releases) until a usable reading arrives. After a process start the glare state is the saved one (state file, 7.2); with no state file, and in shadow after a process restart, it starts released. A brain rebuild inside one process keeps its reading and its glare state. The v4.3 "nothing before the first reading" rule and the clear-sky DNI of 1000 W/m² are deleted (11.1, writer choice for the frozen glare state).
- Hysteresis: glare trips when the index reaches `glare_threshold` and releases only when it falls under 0.8 × `glare_threshold`.
- The 0.35 starting threshold carries over from DLS 1. Shadow logs the index, DNI and sun position per curtain so the threshold can be tuned.

**When a command is sent (OR19).** A curtain is commanded when its target differs from its last sent target and no command for it is pending. There is no cooldown, no minimum change and no daily cap; DLS 1's 15 min cooldown, 10-point minimum and 200 per day cap are removed. The only anti-flap rule is the glare hysteresis above.

- The last sent level is recorded at the send receipt (`OK <seq>`, 7.7), not when the command is queued.
- A command with no receipt after 2 min expires: it is cleared, its level is not recorded as sent, and the next tick may send the target again (REVIEW-OPUS-3 m4). An `ERR` answer clears it at once. Automation off, Curtain Automation off and a link drop also clear pending commands.

**Commands (OR19).** Openness is sent as the Control4 level, 1:1. (On 2026-12-05 DLS 1 sent the Den West curtain openness 25 and the curtain reported level 26.) Target 100 sends `OPEN`; target 0 sends `CLOSE`; any other target sends `SET_POSITION` with that level. There are no `open_level` / `closed_level` keys (rejected by the loader, 3.4). Both curtains were recalibrated on 12-05 and report 100 at fully open (Appendix B, S12, done). If an end drifts again, that is a SwitchBot calibration fix, not a DLS mapping. Commands go through the actuator's send queue (7.7).

**Away and night.** Curtains follow the same rules while the house is Away: they still close at `close_at` and open after `open_at`. Room occupancy and light state do not affect them.

**What the curtain reports (v4.4, from `drivers/switchbot-curtain/SwitchBot_Curtain_driver.lua` 2.1.6 and `drivers/switchbot-cloud` 2.1.4).** The level DLS 2 reads is blind proxy variable 1004 (Level, 7.7). The SwitchBot driver sets it only through a `STOPPED` notify with `LEVEL`, in two ways:

1. **At once on every command** (DLS `CUR`, Navigator, keypad, programming): the driver publishes the command's **target** level before the curtain moves (`queueCommand`), then sends the command to the cloud parent after an 800 ms debounce.
2. **The real position, later.** A follow-up status poll runs 6 s after the send, then every 4 s after each answer while the curtain is moving, or while the reported level is more than 5 from the target during the first 30 s after the command (`HOLD_SECONDS`). The driver publishes the real position at the first answer that is idle and within 5 of the target, or idle after those 30 s, or after 30 follow-ups (`MAX_FOLLOWUPS`) whatever it reads. So: a normal move reports the target at once and then the real end (25 sent, 26 reported); a curtain that did not move reports its old end about 34 s after the command; the last real report comes at most about 0.8 + 6 + 30 × (4 + r) s after the send, where r is one cloud round trip (about 127 s plus 31 round trips, so about 190 s with r = 2 s).
3. **A hand pull on the curtain itself** is published only at the parent's periodic cloud poll (Poll Interval Seconds, default 300 s, minimum 60 s), with no target in force, so at once on that poll.

The two-motor Lounge window reports the average of both motors; the actuator rounds it half up (7.7). The proxy's "unknown" level is -1 (`LEVEL_UNKNOWN`).

**Hand hold (OR19).** DLS 2 reads each curtain's reported level (`CL` lines, 7.7). The owner moves a curtain by hand only to fully open or fully closed, when DLS failed to act in time. So:

- A **hand move** is a report of exactly 0 or exactly 100 that differs from the curtain's current target, differs from that curtain's previous report, and arrives outside the guard window below. A Navigator or keypad open or close is a hand move too (the driver publishes its target at once).
- Any other report is feedback, never a hand move: any level from 1 to 99, a report equal to the current target, a report equal to the previous report (a repeat), and any report inside the guard window.
- **Guard window: 240 s after each send receipt.** It covers the driver's whole follow-up chase (point 2 above, about 190 s) with margin, so the old end reported by a curtain that did not move, and the late real end of a slow full travel (REVIEW-OPUS-3 m1), are feedback by design, not by luck. This replaces the v4.3 60 s window. The cost: a hand move inside the window is not seen (6.1).
- `CL <n> <id> -` (unknown, including the proxy's -1, 7.7) resets the previous report for that curtain; it is never a hand move. A reported level below 0 or above 100, or one that is not a number, is ignored and logged (REVIEW-OPUS-3 m7).
- No alert is raised for a curtain that is not at the last sent level, for a curtain that is not wired, for a refused `CWATCH` or for an old actuator (OR23). Each is logged.
- A hand move starts a hand hold. During the hold DLS 2 sends that curtain nothing. Glare does not override it.
- The hold ends at the next `open_at` or `close_at` boundary. Then the schedule takes over again and the curtain is sent its target at once, even if that equals the last target DLS sent.
- A hand move during a hold restarts nothing; the hold still ends at that next boundary.

**Restart (OR16).** The last sent target, its time, the glare state, and any hand hold with its end boundary are saved when they happen (the last command when it really goes out, not when it is queued). On start the module fast-forwards on its first tick, with or without a weather reading (OR22; glare as above):

- a hand hold whose boundary is still ahead stays; nothing is sent to that curtain;
- a hand hold whose boundary passed while DLS 2 was down has ended, and the scheduled target is re-sent at once, even if it equals the saved last command (OR19 item 6; the curtain was moved by hand, so the saved level no longer describes it; REVIEW-OPUS-3 m2);
- any other curtain gets its present target only if it differs from the saved last command. Apart from the ended-hold case, a restart never re-sends the same target.

No state file: every curtain gets its present target on the first tick (glare released until a usable reading), and the reported levels are the baseline for hand detection.

**Logging.** Each change of computed target (with the reason: night, glare index, open, hand hold, glare frozen for no reading), each command and its receipt or expiry, each detected hand move, each hold end, each ignored out-of-range report and each unwired curtain go to the Loki `curtain` stream, naming the curtain (7.10). Logs only; no alert (OR23).

### 7.7 Actuator protocol additions for curtains (OR17, OR19)

The DLS 2 actuator (`drivers/dls-actuator`) today has no curtain command, no curtain level report, no curtain receipt and no Curtain Automation switch; the brain's link drops curtain commands. These additions extend the v8 protocol (v8 9.1). Everything not named here is unchanged. Curtains are addressed by their Control4 device id on the wire, like lights; house.yaml carries that id with each curtain, and logs and docs name the curtain.

**Actuator property and commands.**

- New property "Curtain Automation" (On / Off, default Off), and commands "Curtain Automation On" and "Curtain Automation Off" usable from Composer programming and Navigator, exactly like the Automation switch (v8 9.4). A new actuator instance starts with it Off.
- Both sides block: while Automation is off, or Curtain Automation is off, the actuator refuses every `CUR` itself and sends nothing to the curtain.
- New property "Vacation Pattern" (On / Off, default Off) with commands "Vacation Pattern On" and "Vacation Pattern Off", like the switches above (v4.4, 7.8). It gates nothing on the actuator; it is reported to the brain in `V` lines.

**Brain to actuator (new lines):**

```
CWATCH <id,id,...>                       -> OK, then one CL line per curtain (replaces the watched curtain set) | ERR
CUR <seq> <id> OPEN|CLOSE|<level>        -> OK <seq> when sent to the device | ERR <seq> RANGE|CURTAIN|OFF|COFF|BUSY|REPLACED
```

- `CUR ... OPEN` sends the proxy `OPEN`; `CLOSE` sends `CLOSE`; a level 1-99 sends `SET_POSITION` with `POSITION` = level (the DLS 1 commands, which work today). `RANGE`: a level outside 1-99. `CURTAIN`: the id is not a watched curtain. `OFF`: Automation is off. `COFF`: Curtain Automation is off. `BUSY`: the actuator's device command queue failed or is full. `REPLACED`: a newer `CUR` for the same curtain replaced this one before it was sent. The brain treats every `ERR` as a refusal: the pending command is cleared at once and not recorded as sent (7.6).
- `OK <seq>` is the send receipt (7.6). The brain re-sends `CWATCH` after every `AUTH`, like `WATCH`.

**Actuator to brain (new lines, at any time):**

```
CL <n> <id> <level|->                    a watched curtain's reported level changed (- = unknown)
C <on|off>                               the Curtain Automation switch changed
V <on|off>                               the Vacation Pattern switch changed (v4.4, 7.8)
```

- `CL` uses the same sequence counter `n` as `L`. The level is the blind proxy's **variable 1004 (Level, 0-100)**, the level Control4 shows (100 = fully open after the 12-05 recalibration). The actuator registers a listener on 1004 only (v4.4; actuator 0.4.0 watches 1001, which is the Fully Closed yes/no flag: a defect). The live blind proxy variables (both curtains, read 2026-12-05 15:30):

  | Variable | Name | Use |
  |----------|------|-----|
  | 1000 | Open (bool) | not used |
  | 1001 | Fully Closed (bool) | not used (never the level) |
  | 1002 | Stopped | not used |
  | 1003 | Fully Open | not used |
  | **1004** | **Level (0-100)** | **the reported level, `CL`** |
  | 1005 | Target Level (0-100) | not used |
  | 1008 | Opening | not used |
  | 1009 | Closing | not used |

- The actuator rounds the value half up to a whole number (the two-motor average can be fractional). It sends `-` for the proxy's -1 (`LEVEL_UNKNOWN`) and for a value that cannot be read. Any other value is passed on; the brain range-checks it (7.6).
- The brain re-sends nothing and alerts nothing on a refused `CWATCH`, a curtain with no `id`, or an actuator without curtain support; it logs each once per session (OR23).
- Right after a successful `AUTH` the actuator sends `A <on|off>`, then `C <on|off>`, then `V <on|off>` (Vacation Pattern, 7.8). `SNAP` also returns one `CL` line per watched curtain before `END`. `PING` is unchanged.
- **Compatibility.** An actuator without these additions sends no `C` line after `AUTH`. Then the brain treats curtains as unwired: it sends no `CWATCH` or `CUR`, logs once per session that curtain commands are not sent, and the module behaves as if Curtain Automation were Off. This is the brain's behaviour today. An actuator that sends no `V` line leaves Vacation Pattern Off.
- Line length, framing, authentication and session rules are as in v8 9.1. Queued `CUR` commands are dropped without an answer when the session ends, as for `SET`.

### 7.8 Away lamp and Vacation Pattern (OR26)

Ported from DLS 1 (1.15.0 vacation pattern; the Away pass in `Update`, `Daylight_Lighting_Scheduler_driver.lua` about 761-790 and 2763-2788). This replaces the v8 8.2 away lamp and its ±15 min SHA-256 shift.

**Away lamp.** Config per room: `away_lamp: { light, level, until }` (`light` is a light id of that room; `level` 1-100, capped by the light's and the profile's `max`; `until` a time spec).

- Active while the house is not effectively Home, from the room's `hours` start (DLS 1 used the room's own on time; a room without `hours` starts at `sunset-30`, the DLS 1 default) until `until`, shifted by the Vacation offset below. Only the off time is shifted. A window whose off time is earlier than its start runs across midnight, as in DLS 1.
- While active the lamp is at `level` and the room's other lights are at 0. Outside the window, while Away, every light of the room is at 0. A hand change while Away is held by the v8 hand rules (DLS 1 1.17.10 did the same).
- Room occupancy outranks house Away, as before: an occupied room is driven by its occupancy, not by the away lamp.
- Live value (DLS 1, read 2026-12-05 15:30): one away lamp, Downstairs room, light 480 (Living Room Lamp), level 30, off 22:30. In DLS 2 it sits on `downstairs_lamps`. The shipped house.yaml has it on 478 (Lounge Lamp): wrong, it must be 480 (10.2).

**Vacation Pattern.** A per-day shift of every room's scheduled off time, so an empty house does not switch off at the same minute each night.

- **Switch:** the actuator property "Vacation Pattern" (On / Off, default Off; 7.7), reported to the brain in `V` lines. The owner flips it from Composer, Navigator or programming, as with DLS 1's property. Live value: Off.
- **Jitter:** house.yaml top-level `vacation_jitter` (duration, default `15m`; `0m` disables the shift). Live value: 15 min (11.1, writer choice).
- **Offset (the DLS 1 hash, bit for bit).** For the moment `now` being evaluated: `midnight` = the Unix time of 00:00 local time on the local date of `now`; `day = floor(midnight / 86400)`; `h = (day × 2654435761) mod 1000003`; `offset = h mod (J + 1)` minutes, where `J` is the jitter in whole minutes. The offset is 0..J and always later, never earlier. It does not depend on the room: every room shifts by the same amount that day. Integer arithmetic; the product stays below 2^53, so Lua 5.1 doubles and Python integers agree.
- **Applied to** each scheduled off time: the end of every `hours` window (assumed rooms, and the fallback `hours` of a sensor room in fallback mode) and every away lamp `until`. Not to: `hours` starts, curves, wake, off delays, curtains.
- **Never crosses noon** (DLS 1 `shiftOffMin`): with `m` the unshifted off time in minutes after local midnight and `n = m + offset`, if `m < 720` and `n ≥ 720` the off time is 11:59; if `m ≥ 720` and `n ≥ 1440` it is 23:59; otherwise `n`.
- It applies whenever the switch is On, Home or Away, as in DLS 1. With the switch Off or `J` = 0 the offset is 0.
- Judge golden values come from the DLS 1 c4sim hook (`_G.DLS_vacation`, `DLS_TEST_SYNC`) so both implementations give the same minute on the same date (J37).

### 7.9 One whole-house switch (OR25)

The per-room `owner` key and every per-room ownership check (brain, sender, feedback) are removed. DLS 2 is live or shadow for the whole house, decided by two values that must agree:

| house.yaml `shadow` | environment `DLS2_SHADOW_ONLY` | Result |
|---------------------|--------------------------------|--------|
| `true` | any | **Shadow.** Every enabled room and every curtain is computed; nothing is sent; would-be log only (v8 13 step 5, OR16, OR18). |
| `false` | `0` | **Live.** Every enabled room and every curtain with an `id` belongs to DLS 2. |
| `false` | unset or any other value | **Refused at start.** The runtime does not start and logs and alerts: "live mode (`shadow: false`) needs `DLS2_SHADOW_ONLY=0`; set it, or set `shadow: true`". |

- The runtime guard is the environment check in the third row. It keeps a committed `shadow: false` from going live on a machine that was not set up for it.
- The actuator's Automation switch (v8 9.4) and Curtain Automation switch (7.6) still gate every send. They are run-time on/off switches, not ownership.
- Room `enabled: false` keeps its v8 meaning (a room taken out of service). It is not an owner.
- A config with `owner` anywhere is refused (3.4).

### 7.10 Names in alerts and logs (Fable MAJOR 6)

Alerts (mail, Uptime Kuma), logs and comments name a light by its house.yaml `name` and a curtain by its house.yaml key, which are the Control4 names. The numeric id stays on the wire only (`WATCH`, `SET`, `CCT`, `L`, `CWATCH`, `CUR`, `CL`) and in scene definitions, which are wire values. Example: "TV Lights not responding", not "Light 331 not responding". This covers the v8 texts in `brain.py` (unknown writer), `sender.py` (not responding, refused) and `config.py` (config errors), and house.yaml comments.

| Id | Control4 name | Room |
|----|---------------|------|
| 331 | TV Lights | living_room |
| 333 | Fireplace Lights | living_room |
| 335 | Dining Lights | living_room |
| 337 | Ceiling Lights | upstairs |
| 476 | Den Lamp | downstairs_lamps |
| 478 | Lounge Lamp | downstairs_lamps |
| 480 | Living Room Lamp | downstairs_lamps |
| 482 | Table Lamp | guest_bedroom |
| 568 | Laundry | laundry |
| 493 | Den West (curtain) | curtains |
| 499 | Lounge (curtain) | curtains |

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

The judge suite under `tools/dls-brain/tests/judge_night/` is updated to v4.1 by the judge author after this spec. This table is the target; rows marked v4, v4.1, v4.3 or v4.4 are new or changed. v4.4 replaces J16 (e)/(f) and J20 (vacant-room wake) with J32, J24 and J28 (weather wait, clear sky) with J33, and the invented J25 (g)/(h) echo sequences with the real J38 sequence. The legacy-consumer parametrization is dropped (OA1); every test runs against DLS 2 only. Cases that tested only the legacy consumer are withdrawn.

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
| J6 (v4.1) | `release_and_gradual_return` | lit room; PIR False, then `occupancy` False; separately a one-sample `occupancy` False with PIR False; a PIR rise during the vacancy fade and one 100 s after it (grace restore) | release at the instant both are False; the vacancy fade starts at once; each PIR rise returns to `people`; no command to a light at target; a light below target gets one 30 s fade; no 1 s or instant jump on any return (4.2) |
| J7 | `pir_only_cat_burst` | replay 12-03 23:30 → 12-04 02:10 (PIR at 23:40, 23:43, 01:36, 02:00, 02:01, presence False) | each on ≤ 0.5 s; each releases when PIR falls, then fades off at once |
| J8 | `ghost_after_real_period_stays_lit` | bar replay 12-02 23:00 → 12-03 21:45 | dark until the 23:24 PIR rise; then lit while PIR or `occupancy` is True (6.1) |
| J9 (v4.1) | `reconnect_latched_ghost_no_on` | vacant; reconnect delivers `occupancy` True, `static_presence` True, PIR False; also `on_up` then `motion` True with no entity list | no on in either order (the legacy `numbers` / Apply check is withdrawn, OA1) |
| J10 (v4.1) | `sensor_down_grace_then_fallback` | lit room; link drops; separately `occupancy` goes unknown; separately the link returns after 2 min and after 10 min; a room with `hours` and a room without; a two-sensor room with one sensor down | for 3 min occupied (`link_down` / `unknown`); then fallback: the `hours` schedule, or nothing automatic and lights left as they are when the room has no `hours`; on return the startup rule of 4.3 applies; no 2 h timer exists; the two-sensor room keeps sensor rules on the sensor that is up |
| J11 (v4) | `down_vacant_and_missing_entity` | link down at night, vacant; an EPP connects without `occupancy`; a `nopos-nopir` sensor connects without `presence`; scrape metrics 100 times | no on; `presence_sensor_down`; missing entity → sensor down with one `presence_capability_missing` per connect; a lit room is never released by it; `tracking_presence` never holds |
| J12 | `dst_and_midnight` | a lit room across a DST fall-back and 23:59 → 00:00; vacant room with a latched `occupancy` across 06:59 → 07:01 and 22:59 → 23:01 | no edge at any of these times |
| J13 (v4) | `nopos_generic` | replaces the withdrawn Laundry golden. A `nopos` room: PIR rise with presence False; presence rise from clear with PIR False; both clearing; presence `None` → `True` | on, on, release, no on. Written by the judge author. |
| J14 (v4.1) | `removed_and_unclassed_rejected` | a config carrying each key in 3.4, one at a time and at the wrong level; a sensor without `class`; `sensors` as a list; a sensor room without `hours` | the loader fails with an error naming the key or the missing field, no crash; the sensor room without `hours` loads (no fallback) |
| J15 | `dls1_dls2_parity` | withdrawn (OA1: legacy consumer out of scope) | n/a |
| J16 (v4.1) | `startup_reads_real_state` | DLS 2 starts with no state file (4.3): (a) lights on, `occupancy` True; (b) lights on, presence False; (c) lights off, `occupancy` True; (d) sensor never connects; (e), (f) replaced in v4.4 by J32 (h)-(i); (g) start at 09:00 | (a) lit continues; (b) vacancy fade; (c) dark until a PIR rise; (d) down at start, fallback after 3 min; (g) normal present-time state |
| J17 (v4) | `offline_light_back_in_line` | a light reports `-` during an occupied period, then returns at full | no command while unavailable; no override on return; moved to target |
| J18 (v4.1) | `daylight_chain` | room lux present; room lux missing with fresh Open-Meteo values; room lux missing and Open-Meteo missing or older than 6 h | factor from room lux; then from the estimate (× 110); then from the sun-position curve; no station path exists |
| J19 (v4, amended 2026-12-25) | `arrival_forces_home_15m` | `/arrival` while all phones read Away; garage signal while Home or during the 5 min Away debounce, then while Away | household Home for 15 min, then the phone state; arrival lighting after dark; garage signal ignored while Home or during the 5 min Away debounce, and forces Home when Away |
| J20 | `wake_quiet_end` | withdrawn in v4.4 (OR21: no quiet end, no wake in a vacant room); replaced by J32 | n/a |
| J21 (v4.3) | `restart_recover_fast_forward` | DLS 2 restarts with a state file: (a) December workday, 18:45, Living Room lights on in the Dinner scene, sensor clear, a 60 min `off_delay_held` running since 18:30; (b) the same, but the saved off delay ended while DLS 2 was down; (c) lights off now, no presence, saved state lit with a hand hold; (d) lights on, presence now, a saved hand hold; (e) saved fallback mode, sensor still down at the 30 s ceiling; (f) an unreadable state file; (g) shadow: a process restart, and separately a brain rebuild in the same process; (h) shadow: a walk-in (virtual 60, real 0), then a Control4 link drop and reconnect `SNAP` | (a) the Dinner scene holds until 19:30, then the vacancy fade, with no command before that; (b) vacancy fade at once, holds cleared; (c) not lit, hold cleared, no command (with presence a hand-off hold is kept instead, 4.3); (d) lit, hold kept; (e) fallback at once, no new grace; (f) the v4.2 rules; (g) a fresh start after the process restart, in-memory state kept across the rebuild; (h) no hand hold is recorded and later shadow decisions for that room are not muted. No missed command is replayed in any case. |
| J22 (v4.3) | `curtain_schedule` | a curtain with `open_at` `sunrise+15` and `close_at` `sunset+30`; a full day, Home and Away; Curtain Automation Off, then On; Automation switch off | closed before `open_at` and from `close_at`, open between (no glare); the same while Away; nothing sent while either switch is off |
| J23 (v4.3) | `curtain_glare_dni` | west-facing curtain, afternoon: DNI 800 W/m² with a low sun in front; the same sun with DNI 100; sun behind the window; sun 2 degrees up; index between 0.8 × and 1 × threshold after a trip | `glare_position`; open; open; open; stays at `glare_position` (hysteresis), releases only under 0.8 × threshold |
| J24 | `curtain_dni_stale` | withdrawn in v4.4 (OR22: no clear-sky DNI); replaced by J33 | n/a |
| J25 (v4.4, OR19) | `curtain_hand_hold` | Every report sequence after a DLS command is the real SwitchBot sequence (7.6), taken from the J38 c4sim trace, not invented. The v4.3 case (g) "old position echoed 10 s after the receipt" is withdrawn: the real driver never does that. Cases: (a) DLS sends 25: report 25 at the receipt, then 26 about 34 s later; (b) at 14:00, target 100, the curtain reports 0 with no DLS command (a cloud poll), then glare trips at 15:30; (c) the same hold until `close_at`; (d) a second hand move during the hold; (e) two target changes a minute apart with no hand move; (f) target 25, a report of 60 at 14:00 with no command; (g) DLS sends 25 from fully open and the curtain does not move: report 25 at the receipt, then 100 about 34 s later; (h) a slow full `CLOSE`: report 0 at the receipt, then 0 again at the end of the chase about 190 s after it, and separately, in two runs with target 0 and a previous report of 0, a single report of 100 at 239 s after the receipt and one at 241 s; (i) a report of 100 when the target is 100; (j) the same 0 reported twice outside the guard window while the target is 100, the first one inside it; (k) a report of `-` (proxy -1) between 100 and 0; (l) a Navigator close (report 0 at once, no DLS command) while the target is 100 | (a) feedback, no hold; (b) hand hold, nothing sent, glare ignored; (c) at `close_at` the hold ends and `CLOSE` is sent at once; (d) the hold still ends at the same boundary; (e) both commands sent, no cooldown or cap; (f) feedback, no hold (only 0 or 100 can be a hand move); (g) feedback (guard window), no hold, no retry, no alert; (h) feedback, no false hold; the 239 s report is feedback, the 241 s one is a hand move; (i) feedback, no hold; (j) no hold (the second is a repeat); (k) no hold from the `-`; the later 0 is a hand move (the previous report was reset); (l) hand hold |
| J26 (v4.4) | `curtain_restart` | restart (with or without a weather reading, OR22) with a saved last command equal to the present target; with a different present target; with a saved hand hold whose boundary is still ahead; with one whose boundary passed while down and a present target equal to the saved last command; no state file; shadow | nothing sent; one command at once; still held, nothing sent; hold ended and the scheduled target re-sent at once although it equals the saved last command (OR19 item 6); present target sent on the first tick and reported levels taken as the hand baseline; shadow sends nothing and logs would-be commands |
| J27 (v4.3) | `curtain_commands` | targets 100, 0 and 25; a config with `open_level` | `OPEN`, `CLOSE`, `SET_POSITION` 25 (openness = level, 1:1); the saved last command is written when the command is sent, not when queued; the loader rejects `open_level` (3.4) |
| J28 | `curtain_weather_at_start` | withdrawn in v4.4 (OR22: no wait for the first reading); replaced by J33 | n/a |
| J29 (v4.3) | `curtain_gate_and_receipts` | (a) Curtain Automation Off, the curtain moved meanwhile, then On with a target equal to the old last sent level; (b) a `CUR` with no receipt for 2 min; (c) a pending `CUR`, then Curtain Automation Off; (d) an `ERR <seq> COFF` answer; (e) `CL` reports of 120, -5 and `x` | (a) the present target is sent on the first tick after On; (b) the command expires, is not recorded as sent, and the target is sent again; (c) the pending command is cleared; (d) cleared at once, not recorded as sent; (e) each ignored and logged, no hand hold |
| J30 (c4sim, v4.4) | `actuator_curtain_protocol` | v4.4: the curtain fixture reports on variable 1004 and also carries 1001 (Fully Closed) as a yes/no that must never produce a `CL`; a 1004 value of -1 gives `CL <n> <id> -`; a full queue gives `ERR <seq> BUSY` and a replaced `CUR` gives `ERR <seq> REPLACED`; a `V` line after `C`. The rest as v4.3: the actuator driver in c4sim: `AUTH` then `CWATCH` of both curtains; `CUR` OPEN, CLOSE and 25; `CUR` with level 0, 100 and 101; `CUR` to an unwatched id; `CUR` with Automation off and with Curtain Automation off; a curtain level change; `SNAP`; the "Curtain Automation On/Off" commands and property | `A` then `C` lines after `AUTH`; `OK` then one `CL` per curtain; the proxy gets `OPEN`, `CLOSE`, `SET_POSITION` with `POSITION` 25, each answered `OK <seq>` when sent; `ERR <seq> RANGE` for 0, 100 and 101 as levels; `ERR <seq> CURTAIN`; `ERR <seq> OFF` / `COFF` and nothing sent to the device; `CL <n> <id> <level>` with the shared sequence counter; `SNAP` lists `CL` lines before `END`; a `C <on|off>` line on every switch change; a new instance starts Off |
| J31 (v4.3) | `brain_curtain_link` | brain link against an actuator that sends a `C` line after `AUTH`, and against one that does not (today's actuator); a session end with `CUR` queued | with `C`: `CWATCH` sent after every `AUTH`, `CUR` lines sent, receipts and `CL` lines reach the module; without `C`: no `CWATCH` or `CUR` sent, one "curtain commands not sent" log line per session and no alert (OR23), module treated as Curtain Automation Off; on session end the queued `CUR` is dropped and cleared as pending |
| J32 (v4.4, OR21) | `wake_occupied_only` | Upstairs, a workday, wake 06:45, ramp 30 min, level 15, `hold_until` 07:45: (a) `occupancy` True all night, light off by keypad at 23:00 (hand-off hold); (b) room vacant 06:00-08:00; (c) occupied from 06:00, release at 06:30; (d) as (c) with a PIR return at 06:33; (e) vacant until a PIR rise at 06:50; (f) occupied with the light at 10 % (curve) at 06:15; (g) occupied through 07:45; (h) restart at 06:30, occupied at the start-up read, no state file; (i) restart at 06:55, room vacant; (j) house Away at 06:20; (k) sensor down, room in fallback mode; (l) a weekend day | (a) hand-off hold cleared at 06:15, then the stepped ramp, 15 % at 06:45; (b) no wake command at all; (c) ramp to the 06:30 clock level, then the normal 60 s vacancy fade from 06:30, no off-delay hold of the light (amended 2026-12-25); (d) back to the clock level by one 30 s fade, ramp continues; (e) dark until 06:50, then one 30 s fade to 15 %, no step replay; (f) stays at 10 % until the ramp passes it, never lowered; (g) at 07:45 the session ends and the curve target follows by drift; (h) the 06:30 clock level, no fade replay; (i) no wake light; (j) the session ends, early-end fade if lit; (k) the assumed-room rule, hold to 07:45; (l) nothing. J20 and J16 (e)/(f) are withdrawn for this case. |
| J33 (v4.4, OR22) | `curtain_no_weather` | (a) process start at 05:00, no reading ever, `open_at` sunrise+5, `close_at` sunset+10; (b) process start at 14:00 with a low sun in front of an east or west window, no reading, then a reading 20 min later with high DNI; (c) a tripped glare state, then the reading goes older than 6 h, then `close_at`; (d) a restart at 14:00 with a saved tripped glare state and no reading; (e) a brain rebuild inside one process | (a) `OPEN` at sunrise+5 and `CLOSE` at sunset+10 on time with no reading; (b) the open target is kept with no glare move until the reading, then the glare trip to `glare_position`; (c) the glare state stays as it is while the data is stale, the curtain closes at `close_at` on time; (d) stays at `glare_position`, no move; (e) the reading and glare state are kept. J24 and J28 are withdrawn for this case. |
| J34 (v4.4, OR23) | `curtain_no_alerts` | a curtain that stays at its old end after a receipted command; a curtain without `id`; `CWATCH` answered `ERR`; an actuator with no `C` line; an expired `CUR` | no alert is raised in any case (the link's alert set is unchanged); each case writes its log line, naming the curtain |
| J35 (v4.4, OR24) | `clearing_no_rise` | a lit sensor room released at 16:40 in December (dusk at 16:50), with one light off by hand and one lit light whose curve target rises; a PIR return at 16:55; separately, a falling target during `clearing` | during `clearing`: no `on_from_off`, no upward drift, the hand-off light stays off; after the PIR return on-from-off and drift run as usual; the falling target still drifts down during `clearing` |
| J36 (v4.4, OR25) | `whole_house_switch` | a config with `owner: brain` on one room, and at the wrong level; `shadow: false` without `DLS2_SHADOW_ONLY`; `shadow: false` with `DLS2_SHADOW_ONLY=0`; `shadow: true` with `DLS2_SHADOW_ONLY=0` | the loader refuses `owner` with the 3.4 message naming the room; the runtime refuses to start with the 7.9 message; live: every enabled room and curtain with an id is commanded, no room is skipped; shadow: nothing sent |
| J37 (v4.4, OR26) | `away_lamp_and_vacation` | `downstairs_lamps` with `away_lamp { light: 480, level: 30, until: "22:30" }`: Away from 15:00 to 23:30 on five dates; Vacation Pattern Off, then On with `vacation_jitter` 15m and 0m; an off time of 11:55 and one of 23:50 with an offset of 15; the same date evaluated twice; Home during the window; an actuator with no `V` line | Away: 480 at 30 from the `hours` start to 22:30, the other lamps at 0; Vacation On: the off time is 22:30 + offset where offset equals the DLS 1 `DLS_vacation.offset` golden value for that date (computed from the DLS 1 driver in c4sim), same room-independent shift for the `hours` end; 11:55 stays at 11:59, 23:50 at 23:59; same date, same shift; jitter 0 or switch Off: no shift; Home: no away lamp; no `V` line: Off; the v8 ±15 min shift no longer exists |
| J38 (c4sim, v4.4) | `switchbot_actuator_real_sequence` | the real `drivers/switchbot-curtain` driver (2.1.6) and the real `dls-actuator` in one c4sim run, with a blind proxy carrying variables 1000-1009 and a scripted SwitchBot cloud parent (`SB_STATUS` answers with a 2 s round trip): `CUR` 25 that the curtain carries out; `CUR` OPEN that the curtain does not carry out; a slow full `CLOSE` that keeps reporting `moving`; a hand pull reported by the next periodic poll; a Navigator `UP`; the Lounge pair with two motors at 0 and 1; a proxy level of -1 | the `CL` trace with timestamps: the target at once after `OK`, then the real level (26 about 34 s later; the old end about 34 s later for the failed `OPEN`; the slow close's last report no later than about 190 s, 0.8 + 6 + 30 × (4 + 2) s plus one round trip); the hand pull at the poll; the Navigator target at once; the pair rounded half up; `-` for -1; no `CL` from 1001. The trace is saved as a fixture and J25 takes its sequences from it. |
| J39 (v4.4) | `shipped_house_yaml` | load `tools/dls-brain/config/house.yaml` with the private `location` values (`lat`, `lon`, `tz`) filled in; loading the committed placeholder file directly must raise `ConfigError`, and the runtime raises an alert and stays idle; build the brain from the private copy and run one live step (`shadow: false`, `DLS2_SHADOW_ONLY=0`, a fake actuator) | direct load of placeholders fails; the private copy parses; no `owner` key anywhere; every light has `id` and `name`; every curtain has an `id` (Den West 493, Lounge 499); the away lamp is on 480; Living Room has `hours`; the step runs without refusing and without a config alert |
| J40 (v4.4) | `names_in_alerts` | a light that does not answer; a refused `SET`; an unknown writer report; a config error on a light; a curtain log line | every alert and log text names the light or curtain ("TV Lights", "Den West"); no alert text contains the numeric id; the wire lines still carry the id |
| J41 (v4.4, MINOR 1) | `fallback_return_when_ready` | a room in fallback mode, lights on, nobody in it; the sensor returns with its link-up, then its states one step later (PIR False, presence False); separately, one declared entity never reports after the link-up | no `to_sensor` before every declared entity has reported; then the vacancy transition at once (no off delay); in the second case the room stays in fallback and the sensor stays down after 30 s |
| J43 (v4.4, OR29) | `bedroom_daylight` | Upstairs with the `bedroom` profile and a `daylight` block, sensor up: (a) a PIR walk-in at 13:00 with room lux 40 (bright); (b) the same at 13:00 with room lux 1 (dark, curtains drawn); (c) a walk-in at 21:30 with room lux 0; (d) occupied at 16:00 while the room lux falls from 20 to 1 over an hour; (e) room lux missing (sensor lux entity unavailable) at 13:00 | (a) no light or a level well under the curve, never the static 10 %; (b) the curve level (factor 1); (c) the 21:30 curve level; (d) the level rises by drift as the lux falls, never above the curve; (e) the 7.4 chain: Open-Meteo, then the sun curve |
| J42 (v4.4, MINOR 2) | `save_on_change` | a scene hold at 18:30:10 and a release at 18:30:20, then a crash (no clean stop) at 18:30:30 and a restart at 18:31 | the state file written at 18:30:10 and 18:30:20 holds the hold and the off delay; the restart keeps the scene hold and the running off delay by 4.3; shadow writes no file |

## 10. Rollout (not part of the implementation task)

- Build the core and the judge tests first.
- Sensor fixes in Appendix B marked "before go-live" are done by the owner.
- Wire DLS 2 in shadow mode for at least two nights: log old and new occupancy and each hold reason to Loki; record the Open-Meteo estimate beside room lux to set `outdoor_estimate`.
- The Living Room fallback `hours` and the curtain values were read from live DLS 1 on 2026-12-05 and are written into the shipped house.yaml by 10.2 before the shadow week, so the shadow glare data is taken with the real facings.
- In shadow the curtain module runs too and logs would-be commands and the glare index beside DLS 1's real curtain commands.
- Build task: the actuator curtain additions of 7.7 (`CWATCH`, `CUR`, `CL` on variable 1004, `C`, `V`, the Curtain Automation and Vacation Pattern properties and commands) and the brain side of the link, before curtains can be tested live (J30, J31, J38).
- Deploy only through the Portainer stack path, after the owner says go.
- **Go-live is whole house, go or no-go (OR15, OR17).** The v8 room-by-room cutover (v8 13 step 6) is replaced: all rooms and both curtains move to DLS 2 in one change, after the shadow pass criteria hold for every room and curtain. DLS 1 is then retired completely; no DLS 1 room entry stays behind for the curtains. Rollback is also whole house (10.3). The go-live config checklist is 10.2.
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
| `/arrival` | left as it is | the target for the Tailwind garage close, the phone shortcut and `tools/protect-arrival` (port 8731 until cutover) |
| After go-live | retired | the only presence service |

Rules:

- The two instances do not talk to each other. Each polls its own inputs. Neither depends on the other being up.
- Nothing in this work changes the legacy instance: no redeploy, no config edit, no code change.
- Neither instance writes radar settings to a sensor (OR12). The DLS 2 instance only reads.
- ESPHome allows several API clients per device (owner statement). Every sensor therefore serves both instances during the cutover.

Port tasks:

1. **Second API client check.** For each sensor (Bar EPP, Bedroom EPP, Laundry EP1), connect the DLS 2 instance while the legacy instance stays connected. Confirm that both clients get state updates, that neither client is dropped, and that the PIR timing budget (4.6) still holds on both. A sensor that refuses the second client is a sensor fix (Appendix B, S11), not a DLS workaround.
2. **Repoint `/arrival`.** Point the Tailwind garage-close call, the phone shortcut and `tools/protect-arrival` (its `ARRIVAL_URL`, on port 8731 until cutover) at the DLS 2 instance's `/arrival`. The legacy endpoint is left as it is.
3. **Curtain switch-over.** In the go-live change, set DLS 1's Curtain Automation Off and DLS 2's Curtain Automation On, so exactly one system drives the curtains at any time.
4. **Retire at go-live.** At whole-house go-live (OR15) stop the legacy instance and retire DLS 1 completely, curtains included (OR17): neither runs any more. Both stay installed but stopped (the frozen instance's stack stopped, not deleted; DLS 1 Enabled Off with its Rooms JSON kept) until the owner closes the rollback window, so 10.3 can run. Removal follows then (11.1, writer choice).

### 10.2 Go-live config checklist and the shipped house.yaml (Fable MAJOR 3)

**The shipped file.** The committed `tools/dls-brain/config/house.yaml` must run the house once the private `location` values (`lat`, `lon`, `tz`) are filled in (J39). Loading the committed placeholder file directly fails with `ConfigError`, so the runtime raises an alert and stays idle. It must:

- have `shadow: false` and no `owner` key anywhere (7.9, 3.4). The shipped file is the go-live file. The shadow-week deployment differs from it in `shadow: true` and the private `location` (plus real sensor hosts). Without `DLS2_SHADOW_ONLY=0` the runtime refuses live mode anyway, so it cannot go live by accident (11.1);
- list every light as `{ id, name }` with the names of 7.10;
- give `living_room` the fallback `hours: "sunset-60..23:30"`. Derived from DLS 1's Living Room (on by daylight below `on_daylight` 0.3, off 23:30, off ramp 30 min): DLS 2 `hours` has no daylight trigger, so the start is the closest fixed time, and the 30 min off ramp is not carried (11.1);
- put the away lamp on light **480** (Living Room Lamp), level 30, `until: "22:30"`, on `downstairs_lamps`. The file shipped at b2c4d6e has it on 478: wrong;
- carry `vacation_jitter: 15m` (live DLS 1 Vacation Jitter); the actuator's Vacation Pattern stays Off (live value);
- carry both curtains with their live DLS 1 values:

  | Curtain | `id` (Control4 proxy) | `facing_deg` | `open_at` | `close_at` | `glare_threshold` | `glare_position` |
  |---------|-----------------------|--------------|-----------|------------|-------------------|------------------|
  | Den West | 493 | 90 | `sunrise+5` | `sunset+10` | 0.35 | 25 |
  | Lounge | 499 | 270 | `sunrise+5` | `sunset+10` | 0.35 | 25 |

- leave `outdoor_estimate` unset. It is set only from shadow-week data (Open-Meteo estimate beside room lux, 7.4). Until then the daylight chain is room lux, then the sun curve;
- keep sensor hosts as placeholders (`<bar_epp_ip>` and so on); real hosts come from the stack environment. No IP, hostname or coordinate is committed.

**Go-live checklist** (in this order; each line checked and noted in the go-live log):

1. Shadow week passed for every room and both curtains (10, OR15). `outdoor_estimate` set from its data, or left unset by decision.
2. Sensor gates done: S4, S6 (Bedroom EPP sleeper tuning, OR20), S11. The new presence instance listens on its own port, not the legacy default.
3. The shipped house.yaml as above; J39 passes on it.
4. Actuator with variable 1004, `V` and `C` lines installed on the controller before the brain that expects them (J30, J38 pass). After `AUTH`: `A`, `C`, `V` lines; `CWATCH 493,499` answered `OK` with one `CL` per curtain, each a level 0-100.
5. Curtain end check (read only, before Curtain Automation On): with each curtain closed and then opened by hand, variable 1004 reads exactly 0 and exactly 100 (Lounge: both motors). If not, it is a SwitchBot calibration fix (S12) before go-live; a hand-closed curtain that cannot read exactly 0 or 100 is a calibration fault (OR28).
6. DLS 2 stack environment: `DLS2_SHADOW_ONLY=0`. The old state file from any earlier build is moved away, so DLS 2 starts with no state file.
7. In one change: DLS 1 Enabled Off and DLS 1 Curtain Automation Off; keypad 329 events 201-204 call only the actuator's `ApplyScene` (the DLS call removed, v8 13 step 6.4); `/arrival` (Tailwind garage close, phone shortcut and `tools/protect-arrival`, leaving port 8731) points at the DLS 2 instance; the legacy presence instance stopped (10.1 item 4); actuator Automation On, then Curtain Automation On.
8. Watch for 10 minutes: Loki writer log with no `src=unknown` line nobody caused; one `CUR` per curtain on its next target change, with its `CL` lines.

### 10.3 Rollback checklist

Whole house, the reverse of 10.2 step 7. Try it once before go-live.

1. Actuator: Curtain Automation Off, then Automation Off. DLS 2 now sends nothing.
2. DLS 2: set `shadow: true` (or stop the stack). With `shadow: true` it may keep running as a logger.
3. Start the frozen legacy presence instance from its stopped stack, unchanged (10.1). Point `/arrival` (Tailwind garage close, phone shortcut and `tools/protect-arrival`, back to port 8731) back at it.
4. DLS 1: Enabled On with its kept Rooms JSON; DLS 1 Curtain Automation On. Check its Status and Loki line show the rooms loaded.
5. Keypad scene programming: keypad 329 events 201-204 call DLS 1's `ApplyScene` again (the actuator call may stay; it does nothing while Automation is off).
6. Check: one light per room and one curtain follow DLS 1 on its next schedule step; no DLS 2 `SET` or `CUR` in the actuator log.

## 11. Owner questions

### 11.1 Open for owner

**Questions:** none open. Q1 and Q2 of v4.4 were answered 2026-12-05 15:39 (OR28, OR29; 11.2).

**Writer choices** (made by the spec writer within the rulings; the owner may overrule any):

- **W1 (OR21).** A hand-off hold in the wake room is cleared at the ramp start; otherwise a keypad off at bedtime, held while the room stays occupied, would stop every wake. A hold above 0 is kept.
- **W2 (OR21).** A room that becomes occupied after the ramp start and before `hold_until` gets the wake level for that moment by one 30 s fade, with no step replay (the 4.3 late-start rule applied to a walk-in).
- **W3 (OR21, amended 2026-12-25).** A release mid-session ends the wake light at once with the normal 60 s vacancy fade from the release edge (the 5 min early-end fade stays for house Away and a removed or moved alarm, see 7.3). The session stays open until `hold_until`, so a return brings the wake level back. The alternative (hold the light after the release) would keep a light on in a vacant room and was rejected.
- **W4 (OR21).** The ramp never lowers a light that is already above its clock level. In fallback mode the room keeps the assumed-room wake rule (the sensor cannot say vacant).
- **W5 (OR22).** A reading older than 6 h counts as no reading. With no usable reading the glare state is frozen as it is (and saved in the state file), not computed from a clear sky. DLS 1's clear-sky substitute is dropped.
- **W6 (Fable MAJOR 2).** Curtain guard window 240 s, from the SwitchBot driver's follow-up chase (about 190 s at a 2 s cloud round trip). A repeated report is never a hand move; `-` resets the previous report.
- **W7 (OR26).** The Vacation Pattern switch is an actuator property ("Vacation Pattern", `V` line), as in DLS 1. The jitter is a house.yaml key (`vacation_jitter: 15m`), because it is set once and a Composer property for it would need one more protocol line.
- **W8 (OR26).** The away lamp starts at the room's `hours` start (DLS 1 used the room's own on time; `sunset-30` without `hours`); only its off time is shifted. The v8 ±15 min shift of both ends is removed.
- **W9 (Fable MAJOR 3).** Living Room fallback `hours: "sunset-60..23:30"` is the closest fixed equivalent of DLS 1's daylight trigger (`on_daylight` 0.3) with off 23:30. DLS 1's 30 min off ramp is not carried: the `living` profile's `end_fade` also sets the hand-override end fade in the sensor room, so changing it would change sensor-room behaviour.
- **W10 (OR25).** The shipped house.yaml is the go-live file (`shadow: false`). The shadow-week deployment differs in `shadow: true` and the private `location` (plus real sensor hosts). Without real `location` values, the runtime raises an alert and stays idle. The runtime guard refuses live mode without `DLS2_SHADOW_ONLY=0`.
- **W11 (7.10).** A light without `name` is refused at load, not defaulted to its id.
- **W12 (OR17, 10.1, 10.3).** "Retired" means stopped. DLS 1 and the frozen presence instance stay installed but stopped until the owner closes the rollback window; removal follows then.

### 11.2 Answered

- 2026-12-04 22:33 (OA1-OA8, section 0.3): all seven v4 open items (fallback hours, DLS 1 while a sensor is down, grace restore, return fade length, late start, no lux, multi-sensor rooms) and the four unilateral v4 decisions.
- 2026-12-04 (OA9): two presence services side by side during the cutover; the legacy one frozen, the DLS 2 one new with no legacy code path (10.1).
- 2026-12-05 (OR16-OR18, section 0.4): restart recovers saved timers and holds and fast-forwards (the December workday restart case, previously an xfail, is settled); curtains are in go-live scope; shadow records no false hand holds after a reconnect.
- 2026-12-05 09:40 (OR19, section 0.4): the two v4.3 curtain questions (open/closed levels, hand moves), plus curtain rate limits and the Automation switch.
- 2026-12-05, Fable set (OR20-OR27, section 0.5): Fable Q1 (bedroom light at night: sensor problem, OR20), Q2 (wake only in an occupied room, OR21), Q3 (curtains open and close without weather, OR22), Q4 (no curtain alerts, OR23), Q5 (no on during the off delay, OR24), Q6 (`owner` removed, OR25); look-lived-in lighting ported (OR26); "home but vacant" level undecided (OR27).
- 2026-12-05 15:39 (OR28, OR29): v4.4 Q1 (hand-closed curtain reading 1 or 99: calibration, no near-end rule) and Q2 (Upstairs by day: level from the room lux, not a static %).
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
| S6 | Tune the Bedroom EPP so a sleeper at the far end stays present (2.5). | Bedroom EPP | (2.5) | go-live gate (OR20; Upstairs is a sensor room and wake needs the sleeper seen, OR21) |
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
