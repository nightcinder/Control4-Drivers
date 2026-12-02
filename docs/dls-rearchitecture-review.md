# DLS re-architecture review — brief for Fable

Status: review brief, 2026-12-02. Subject: `drivers/daylight-lighting-scheduler` at
`DRIVER_VERSION 1.17.15` (commit e694c5d). Not a design document; it is the fact
base and the argument for a rewrite, so the review does not start from vibes.

## 1. The goal, in the owner's words

> "it's big and monolithic and it's shitty at the one thing i wanted, feeling
> cohesive, effortless, and forgetting it was there."

That is the acceptance test for any architecture: **nobody should ever be able to
tell the lighting system exists.** Success is not "the lux loop holds 10 lux" or
"the off edge fires at 23:30". Success is that over a fortnight the owner never
thinks about a light, and no guest can find a behaviour that feels wrong.

Everything below should be judged against that, not against feature parity.

## 2. Current state, measured

| | |
|---|---|
| Driver code | 4,084 lines of Lua, 340 lines of XML, one file each |
| Properties | 40 in the XML, plus ~tens of Rooms JSON keys |
| Per-room keys | 55 distinct (`room.*` fields) |
| Releases | 56 changelog entries, 1.10.0 → 1.17.15 (2026-11-16 → 2026-12-02) |
| Changelog | 107 lines at the top of the driver, each line an incident |
| Test suites | 41 Lua simulation suites in `tools/c4sim/tests/` |
| Config stores | **two** — the driver's Rooms JSON (lighting) and `automation-pollers/dls-presence/rooms.json` (sensors/ranges/night rules). Same room names, no shared schema, no validation across the pair |
| Presence transports | **two** — a Control4 variable per room (`occ {dev,var}`) read directly, and OCC/PRESENCE lines POSTed to the driver's TCP listener on 8730 by the Python poller |
| Runtimes | **two** — Lua inside the Control4 controller, Python in a container on liesa |
| External inputs | ESPHome occupancy/motion/tracking/lux, PIR, Roborock room state, Life360, UniFi client presence, cloud cover, sun position, C4 keypad scenes, Composer presets, raw project device ids |

Two weeks produced 56 releases. That ratio is the finding: the system is being
discovered, not built.

## 3. What the one driver actually does

Six jobs with different clocks, coupled through shared mutable room tables:

1. **Presence/occupancy** — a per-room state machine `VACANT / OCCUPIED / FADING /
   HOLD`, fed by two transports, with silence timeouts, grace windows, latch and
   per-room night rules.
2. **Daylight model** — sun elevation, sunrise/sunset bisection, cloud cover,
   a modelled daylight index `D`, and a per-room `on_daylight` trigger.
3. **Lux closed loop** — target by time of day, gain, step cap, seed, hand-back,
   saturation latch, staleness freeze.
4. **Light command arbiter** — decides who wins between schedule, presence,
   morning window, wake ramp, robot, scene, per-light manual hold, room hold,
   off enforcement, vacation jitter.
5. **Config plane** — Rooms JSON parsing/validation, Composer property UI,
   per-room override merge, persisted state (`PersistData`).
6. **Reporting** — `LAST_ON_EDGE`, `LAST_OFF_EDGE`, `OFF_RAMP_DONE`,
   `LAST_ERROR`, `HEARTBEAT`, remote log to Loki, DriverWorks events.

Jobs 1–4 all write into the same `room` table and all read it back on the next
pass. There is no boundary between "who is here", "how bright should it be" and
"what should the light do now", so every new rule can perturb every other rule —
which is exactly what the changelog shows.

## 4. Root causes of the complexity, ranked

### 4.1 Control4 never says who changed a light
The driver sees a level change and has to decide: was that me, a person at the
switch, a Composer scene, the robot, or feedback from my own ramp? Almost every
hold/feedback guard exists to answer that question, and they are all heuristics
on level deltas and timing:

- 1.11.2 — a level moving *against* a ramp is manual, not our own feedback.
- 1.16.3 — a hand on the dimmer clears the outstanding command expectation.
- 1.16.15 — compare pre-first-command feedback against the initial load level,
  not 0 (the 23:45 off-edge failures).
- 1.16.22 — the scheduled off edge must beat every hold set before it (Den lamp
  476 stayed at 100% until 00:06 behind a 120 min per-light hold).
- 1.17.10 — follow rooms: a manual or Lutron-scene level holds until vacant.
- 1.17.15 — robot changes must never create a manual hold, and people presence
  must win.

Each is individually correct and collectively unmaintainable, because the
underlying information does not exist.

### 4.2 A closed loop on a sensor that lies
The Pro's lux is a relative index 4–8x below real lux with ~0.5 lx quantisation
(see the 2026-12-02 lux diagnosis). So the loop needs a seed, a hand-back, a
step cap, a saturation latch, a staleness freeze and a windup guard — 1.16.21,
1.17.5, 1.17.7 all exist because the measurement is coarse at exactly the levels
the evening target sits at.

### 4.3 Holds are an implicit precedence system
There are at least eleven things that can own a light: schedule, on-window,
presence occupancy, presence night level, per-light manual hold, room scene hold,
off-scene hold, off-enforcement latch, wake window, morning latch, robot light.
Precedence is not written down anywhere; it is emergent, and it is re-derived
per release (1.11.x, 1.16.19–1.16.22, 1.17.3, 1.17.10, 1.17.15). A guest cannot
see it, and neither can a reviewer.

### 4.4 Everything must survive a reload at 23:45
A Composer import restarts the driver mid-fade. So `PersistData` now carries half
the state machine: per-light holds (1.11.6), room holds (1.11.7), the daylight
trigger and its date (1.11.4), the off-enforcement latch, the in-window flag
(1.17.11), the lux loop level and converged level, curtain targets, robot
windows. Reload behaviour is a first-class feature with no explicit model.

### 4.5 Two config stores and two presence transports
Presence ranges (`applyStatic`, `static_presence_max_range`), `nightPir`,
`restoreHoldSec` live in the poller's `rooms.json`; lighting, lux targets,
morning windows, curtain geometry and presence levels live in the driver's
Rooms JSON. They are hand-synced. Nothing catches a room that exists in one and
not the other, and the two occupancy transports can disagree about the same
room.

## 5. Invariants the rewrite must preserve

Each line is behaviour learned from a real night. Losing any of them re-opens a
bug that took a night to find.

**Load safety (do not regress, ever)**
- Every property write in `pcall`; `OnDriverLateInit` catches a load failure and
  still starts timers and the listener (1.16.7 — the 2026-11-17 import left the
  driver loaded but not running, lights on all night).
- `C4:UpdatePropertyList` raises on this firmware; both call forms tried, the
  accepted one remembered, failure reported instead of dying (1.16.8).
- Invalid Rooms JSON keeps the previous rooms and says why (1.17.11).

**Attribution**
- No hold may be created by DLS's own ramp feedback (1.11.2, 1.16.3, 1.16.15).
- A hand-on after the scheduled off holds until a manual off or the next on
  window (1.17.10) and its hold expiry must never send 0.
- Robot changes never create holds and never outrank people (1.17.15).

**Off edge**
- The scheduled off beats every earlier hold (1.16.22).
- An off longer than 2 minutes is stepped by the driver, one level per minute
  (1.16.13 — a single 30 min RAMP_TO_LEVEL reached the bulb as an instant off).
- A fade stopped by presence away sends the final 0 to lights still above 0
  (1.16.17); a scene hold still wins.
- Occupied follow rooms glide to night level over `off_ramp_min` (1.17.3).

**Presence**
- Silence = vacant; own ramps are told apart from manual changes by level range
  (1.11.0).
- Level-only rooms: a hand holds brightness only, presence owns on/off; hand-off
  with sensors clear releases immediately (1.16.19, 1.17.1).
- Grace restore within `graceSec` restores pre-vacancy levels (1.17.9/1.17.10).
- Room occupancy outranks house AWAY; a room that goes vacant while away gets
  the normal vacancy off (1.17.10).
- Re-entry during a vacancy fade restores pre-fade levels at once (1.17.11).

**Lux / daylight**
- Stale lux freezes the loop in both directions (1.17.7, 1.17.11).
- No integration while all lights are held or an off fade runs; never push past
  clamps (1.17.7).
- A dark afternoon fires the daylight trigger on two consecutive low samples at
  least 60 s apart, and the modelled index is only a fallback (1.17.5, 1.17.11).
- The trigger resets before the Away/enabled-off early returns (1.17.10).

**Persistence**
- A reload mid-off-fade resumes or completes it; a reload inside the off window
  does not send an off (1.11.6, 1.17.10).
- A reload in a vacant follow room cuts an "until vacant" hold to the off delay
  (1.17.11).

**Observability**
- Per-room edges are written as variables as well as the "last room" variable
  (1.17.8), because `LAST_ON_EDGE` alone loses rooms when several edge in a pass.
- Remote log: 2xx counts as delivered even with an error string; each line at
  most 1 + 3 posts (1.17.12).

## 6. Proposed decomposition

Four pieces, each with one clock and one owner of truth.

1. **Presence engine** (Python — extend `dls-presence`, it already polls the
   sensors). Owns occupancy only: one room state, one timestamp, one reason.
   Publishes a single, versioned event. Also owns the sensor-side knobs, because
   it is the only thing that talks to the sensors.
2. **Daylight model** (pure function). Inputs: time, latitude, sun, cloud, room
   lux. Output: `daylightIndex`, `targetLux`, `isDark`. No side effects, no
   persistence, trivially testable at any date.
3. **Light arbiter** (Lua, the only thing that commands lights). Owns an explicit
   precedence table, written down before any code:

   | rank | claim | set by | clears on |
   |---|---|---|---|
   | 1 | manual on/off | a real hand gesture | manual off, next on edge |
   | 2 | scene / Off scene | keypad scene | window start, vacancy, off edge |
   | 3 | wake ramp | schedule | window end, hold |
   | 4 | presence (occupancy, levels, grace) | presence engine | vacancy + off delay |
   | 5 | morning window | model | stop, vacancy, target reached |
   | 6 | robot | robot presence | robot leaves + delay |
   | 7 | schedule / off edge | schedule | next on edge |
   | 8 | off enforcement | arbiter | light obeys, next on edge |

   The arbiter answers exactly one question per light per pass: *who currently
   owns you, and what level does that owner ask for?* Attribution stays a
   heuristic, but it becomes one testable function rather than a property of
   every branch.
4. **Config** (one schema, one store, validated once at load). Rooms, lights,
   sensors and policies in one file that both runtimes read; refuse to load a
   room that names a device that does not exist, or a sensor that exists in only
   one of the two stores.

Keep the current event/variable surface (`Room Occupied`, `LAST_ERROR`,
`OFF_RAMP_DONE`, pressure on the To-Do checks) so the outside checks and
`dls_presence` health reporting keep working through the migration.

## 7. Migration, and how not to lose two weeks of nights

1. **Freeze the contract first.** The 41 c4sim suites are the specification. Any
   behaviour they assert is non-negotiable; anything they do not assert is a gap
   to close before touching structure. Section 8 indexes them.
2. **Strangle, do not rewrite.** Extract one concern at a time behind the same
   driver interface, with the arbiter's decisions compared pass-by-pass against
   1.17.15 in the simulator before and after.
3. **Never change behaviour and structure in the same commit.** A refactor that
   also "fixes" something makes the regression impossible to bisect.
4. **Nightly canary.** Run the new path in shadow mode (compute, log, do not
   command) for a week against the live rooms and diff the two decisions per
   light per pass. Adopt when the only diffs are intended.
5. **Kill the duplicate config in the same release as the presence engine move**,
   not later, or the two-store drift continues underneath the rewrite.

## 8. Test contract

41 suites, about 840 assertions. Nothing may be deleted until its assertions exist
somewhere else; a suite that is superseded is merged, not dropped.

| Suite | n | Locks down |
|---|---|---|
| `dls_presence_test` | 95 | Core presence protocol c1–c24: OCC edges, off delays, token, away, holds, targets |
| `dls_1_17_11_test` | 71 | Audit B1–B10 / D11–D19 / N1–N8: reload edges, away, lux, curtains, log |
| `dls_robot_light_test` | 58 | Robot changes never hold; people presence wins; robotLight target and level |
| `dls_variables_test` | 57 | LAST_ON/OFF_EDGE, OFF_RAMP_DONE, PRESENCE, LAST_ERROR, HEARTBEAT persist and restore |
| `dls_1_17_10_test` | 51 | Away trigger reset, lux dark gate, arrival seed, off enforcement |
| `dls_features_test` | 34 | Wake ramp, away lamps, LUA actions, curtain glare, destroy cleanup, DST, cloud staleness |
| `dls_presence_tcp_test` | 28 | Port 8730: mid-line drop, reconnect, per-client buffer, single bind |
| `dls_dusk_lux_test` | 28 | Dusk lux trigger, Off scene ending at the trigger, loop seed, occupied ramp |
| `dls_warn_arrival_test` | 25 | Grace restore, arrival levels, dim-to-warn removed |
| `dls_presence_extra_test` | 22 | HOLD across reload, vacancy delay change, enabled-off sweep, missed-feedback adoption |
| `dls_off_fade_test` | 22 | Long off stepped 60 s at a time, never an instant power-off |
| `dls_agy_findings_test` | 21 | 1.16.13 audit findings 1–7 (ramp feedback, vacant dark) |
| `dls_audit_regressions_test` | 21 | Release override, scene hold reload, no re-ramp, daylight window |
| `dls_edge_cases_test` | 20 | Manual off in window, 8% hold, restart inside off window, after-midnight off |
| `dls_off_edge_hold_test` | 20 | Off edge clears prior room and per-light holds; ignore_room_off |
| `dls_off_edge_test` | 19 | The 23:45 edge: pre-command feedback, offEnforce re-hold loop |
| `dls_status_test` | 18 | Status strings: load ok, load error, presence, offline, held rooms and lights |
| `dls_1_16_15_test` | 17 | Non-follow immediate lighting, fade cancel, pcall send queue, destroy cleanup |
| `dls_curtain_limits_test` | 16 | Per-curtain 15 min cooldown, 200 commands/day, midnight reset |
| `dls_lux_windup_test` | 16 | Bumpless hand-back, anti-windup, persisted loop level, saturation latch |
| `dls_morning_test` | 15 | Morning window gate, start/stop, off_factor, lux targets by time |
| `dls_wake_multiroom_test` | 15 | Wake across rooms; broken spec and held room skipped without blocking |
| `dls_1_17_12_test` | 14 | Remote log: 2xx counts delivered, retry cap, batch requeue |
| `dls_events_test` | 13 | Room Occupied/Vacant, Presence Home/Away, Lighting Held, Last Event |
| `dls_presence_ui_test` | 13 | Composer presence properties and Presence Room State |
| `dls_level_only_hold_test` | 12 | manualHold "level": brightness held, presence owns on/off |
| `dls_vacant_lights_on_probe_test` | 10 | Probe: vacant room light on by hand, switch, reload |
| `dls_presence_glide_test` | 10 | Occupied follow room glides to nightLevel; nightAfterDark |
| `dls_cloud_json_test` | 9 | Malformed Open-Meteo replies keep last good cloud cover |
| `dls_vacation_test` | 9 | Deterministic per-day off jitter, never crosses noon |
| `dls_hold_persist_test` | 7 | Per-light hold survives reload; enforcement never sends 0 over a hand-on |
| `dls_sun_times_test` | 7 | Bisected sun crossing, not the 5-minute late sample |
| `dls_offline_test` | 6 | Unconfirmed light flagged once, Offline Lights, cleared when obeying |
| `dls_presence_off_release_test` | 6 | Switch Off truly hands back: no presence ramp, schedule off runs |
| `dls_presence_off_test` | 6 | Presence Off release, Room Vacant fired, manual hold survives |
| `dls_queue_test` | 6 | Real 250 ms send queue without the sync test hook |
| `dls_presence_levels_test` | 5 | Fixed walk-in levels by time of day, no lux loop |
| `dls_presence_ui_invalid_test` | 5 | Invalid Rooms JSON fails picker closed; stale confirmations pruned |
| `dls_offline_reload_test` | 5 | Offline flag survives reload; a hand on the dimmer is not an outage |
| `dls_manual_on_after_off_test` | 4 | Hand-on after scheduled off holds; enforcement must not send 0 |
| `dls_manual_override_test` | 3 | Manual change during an off ramp sets a hold |

**Gaps — behaviour with no dedicated suite** (write these before restructuring):
version beacon 1.17.8 (`dls daily version`); hand-built Loki body 1.17.6
(array-vs-object); remote log on/off, 15 s cadence and 500-line buffer 1.17.4;
"Last Manual Change" positive case 1.16.22; Presence Room as a STRING and the
`UpdatePropertyList` pcall fallback 1.16.8/1.16.9; wake debug lines 1.16.18;
command descriptions 1.11.5; presence reply pcall 1.16.11.

**Superseded, merge before deleting**: `dls_agy_findings_test` (all seven now
pass, covered by later suites), `dls_presence_off_test` (weaker than
`dls_presence_off_release_test`), `dls_1_16_15_test` vs `dls_off_edge_test`
(same 23:45 edge twice), `dls_hold_persist_test` and
`dls_manual_on_after_off_test` (re-asserted in 1.17.10/1.17.11),
`dls_edge_cases_test` cases 1–2, `dls_vacant_lights_on_probe_test` (a probe,
not a guard).

**Most expensive to recreate**: `dls_presence_test` (the whole state machine plus
wire protocol), `dls_1_17_11_test` (one assertion per live audit finding, with
the dates and lux readings), `dls_1_17_10_test` (incident replays with host-local
solar timings), `dls_robot_light_test` (sensor-unit calibration and
people-beat-robot), `dls_off_fade_test` (the 2026-11-18 Den trace and the stepped
fade rules a naive rewrite gets wrong).

## 9. Acceptance criteria for "effortless"

Measurable, over 14 consecutive days after cutover:

- zero manual holds created without a real gesture in the logs;
- zero missed scheduled off edges, zero lights left on after an off edge;
- zero unexplained level changes (every level change attributable to a named
  claim in the precedence table);
- zero reload-dependent behaviour: a driver restart at any minute produces no
  visible change;
- ≤ 3 config knobs per room (today: 55 possible);
- adding a room is one config block, no Composer work, no hand-sync;
- the driver is ≤ 1,500 lines of Lua, or split into modules with no room table
  shared by more than one concern.

## 10. Questions the review has to answer

1. Can Control4 attribute a level change to the writer at all — driver command
   callbacks, a per-light "last command" timestamp, Lutron LEAP feedback? If a
   reliable attribution signal exists, §4.1 shrinks dramatically and the whole
   hold model can be simplified.
2. Should the presence engine send *claims* (occupancy plus a requested level)
   instead of occupancy alone, so the Lua side stops recomputing presence policy?
3. Is the lux loop worth keeping as a loop, or should it be a lookup from
   daylight index to level with the sensor only as a correction? (The sensor's
   absolute accuracy is the reason the loop needs guards.)
4. Do curtains belong in this driver at all? They share the sun model and
   nothing else.
5. Which behaviour in the changelog is dead weight now — features added for a
   layout that no longer exists (warnLevel, `nextOnTime`, `offTrig`, dim-to-warn)
   and can be deleted rather than migrated?

## 11. Pointers

- Driver: `drivers/daylight-lighting-scheduler/Daylight_Lighting_Scheduler_driver.lua`,
  `.xml`; changelog is lines 1–330.
- Simulator and suites: `tools/c4sim/`, `tools/c4sim/tests/`.
- Presence poller: `<pollers-dir>/automation-pollers/dls-presence/dls_presence.py`,
  `rooms.json`; interface doc `docs/room-presence-dls-interface.md`.
- Presence-off hand-back: `docs/presence-lighting-off.md`.
- Lux diagnosis behind §4.2: memory entry "Everything Presence lux, diagnosed
  2026-12-02".
