# DLS 2 — rewrite specification

Status: version 7, 2026-12-03. Round 3 (commit 87bc34f) built the brain core
and the actuator 0.3.0 to version 6. The final review of round 3
(`tools/dls-brain/FINAL-R3-REVIEW.md`, commit e6beb1e) found six majors and a
set of minors, mostly at the edges of the core: shadow mode, the link, and
restarts. Version 7 settles them as engineering rulings. No owner decision
changes. Version 6 is in git history.

**Superseded in part (2026-12-05).** `docs/presence-night-rewrite-spec.md` v4.4
wins where the two differ. In particular: the per-room `owner` key is removed
(one whole-house switch, spec 7.9); the sensor-room wake runs only in an
occupied room and has no quiet end (spec 7.3, OR21); the away lamp and the
Vacation Pattern follow DLS 1 (spec 7.8, OR26); cutover and rollback are whole
house (spec 10, 10.2, 10.3, OR15); there is no `OCC` feed to DLS 1 (spec 7.1).
Each affected passage below carries a short note.

Earlier: round 2 (commit 85715c4) fixed the brain against an independent judge
suite written from version 5. That judge found ten places where version 5 was
ambiguous, the live sensor tests of 2026-12-02 changed what the sensors can be
trusted for, and the owner settled four more questions. Version 6 folded all
of that in.

Stage 1 was built from version 4: the brain's decision core with a four-day
simulator (commit b712431) and the actuator driver 0.1.0. Four independent
reviews blocked the brain and cleared the actuator only for a connection-only
test. Version 5 closed the rules behind those faults and rewrote section 14 so
tests judge against the scenario script. Versions 1 to 4 and their three prose
audits are in git history.

### v7 changes

Engineering rulings on the round-3 final review. The owner decisions of
section 16 stay exactly as they are: Automation starts Off; a room's owner
defaults to `dls`; a colour changed by hand is held to the next morning; a hand
raise during an end fade stays in a bedroom and holds 1 h then fades in a
shared room; night lights-on waits for 60 s of sustained presence.

- **M1, shadow and DLS's own writes** (9.5, 13 step 5). In shadow mode no
  light report creates a level override or a colour hold. Every report is
  written to the writer log as `src=dls` (or `src=scene` inside a scene
  window), and a report that differs from the would-be state is also logged
  as a difference. Scene overrides from `S` lines are still kept in memory.
- **M2, scenes in shadow** (9.1, 11, 13 step 5). The actuator's `ApplyScene`
  is called from the same keypad events as DLS's (one added call per keypad
  event, set up before shadow starts). The actuator sends `S` lines whenever a
  brain is connected, whatever the Automation switch says. The Loki stream of
  the old driver is not used as a scene feed.
- **M3, PIR agreement** (8.1). A PIR agrees with a radar onset if the PIR is
  true at any moment within `agree_window` of that onset, including a PIR that
  was already high before it. A PIR that fell more than `agree_window` before
  the onset does not agree. The radar side stays onset-only (ghost guard).
- **M4, link down** (9.1, 9.4). A new core event `LinkDown` makes Automation
  effectively off at once, drops pending confirms and retries, and makes the
  next `SNAP` a reconcile snapshot. The runtime sends it on every session end.
- **M5, `OK` and `ERR` replies** (9.1). A new core event `Ack(seq, ok,
  reason)`. `ERR BUSY` is retried once at once; `ERR LIGHT`, `ERR RANGE` and a
  second `BUSY` reset the light's last command to "ours at the latest reported
  level" and alert; `ERR REPLACED` changes nothing; `ERR OFF` is handled as
  `A off`.
- **M6, walk-in on `A on`** (9.4). The walk-in for an occupied dark room is
  judged only after the reconcile `SNAP` of that session has been processed.
- **Restart during the night gate** (5, 8.1). The gate is not saved. Inside
  the sensor night window, the re-read after a restart never lights a dark
  room at once: a radar signal at the re-read starts the gate fresh at that
  moment.
- **Gate deadline** (8.1, 13 step 3). The core reports its next deadline
  (`next_deadline`); the runtime steps the core at that moment as well as on
  its 1 s tick, so the night walk-in meets S1's 300 ms from the gate end.
- **State file faults** (5). A failed write never raises out of the core and
  never sleeps: alert, keep the state dirty, try again at the next write. An
  unreadable or corrupt state file at start: alert, move it aside, and use
  the first-start rules for every room.
- **Alerts** (13 step 3). `alerts` is the set of conditions active now; an
  alert clears when its condition ends (a light that confirms a command again
  is no longer "not responding"). The runtime notifies on each appearance and
  each clearing.
- **Minors.** The sensor key `entity` is refused (10). `PACKAGE_NAMES` in
  `tools/build_c4z.py` has a `dls-actuator` entry (11). The restart warm-up
  of the daylight factor ends once the room has 3 samples (4.2). Scene group
  keys and scene names are single tokens (10); the actuator keeps refusing
  tokens with spaces and documents that a scene pressed while no brain is
  connected is dropped (11).
- **Tests**: section 14 lists the round-4 judge items (`test_judge_r4.py`).

### v6 changes

- **Owner decisions** (section 16, items 5 to 8): night lights-on waits for 60 s
  of sustained presence; Automation starts Off in the brain as well as the
  actuator; a room's owner defaults to `dls`; a colour changed by hand is kept
  on that lamp until the next morning while DLS keeps the level.
- **Sensors** (8.1): lights-on needs PIR and presence to agree; either one keeps
  the lights on; a stuck-static guard; a per-sensor evidence policy for sensors
  without tracking (Aqara FP300); the adapter owns the sensor-to-room mapping and
  zones; static ranges are set in ESPHome only. The great room now has only the
  bar EPP; the master bedroom has its own EPP.
- **Judge rulings** 1 to 10 of round 2 are written in: S2 on the real level
  (section 1), entering is not a request (7, 8.5), retry keeps its lane (7),
  periodic SNAP is an ordinary report (9.1, 9.2), hand during the end fade (6),
  LIFX value equal to our command (9.2), own-light per room (4.2), S4 uses
  `off_delay_held` (6, 14), first start (9.3), recomputed steps after a restart
  (7, S6).
- **Re-review findings**: shadow mode is specified (13, step 5); Automation Off
  blocks `SET`/`CCT` in both the actuator and the brain (9.4); lux samples do
  not trigger a save and the state file is written at most once a minute (5);
  a walk-in after a restart uses a median, never one lux sample (4.2).
- **Daylight**: optional measured outdoor lux (an Ecowitt station); own-light
  tables per room; the master-bedroom night calibration (4.2).
- **Tests**: section 14 lists the round-3 judge items.

Markers used below:

- **CHECK n** — a fact about the hardware that must be measured (section 15).
- Owner choices are settled; they are listed in sections 16 and 17.

## 1. Goal and acceptance rules

Nobody should be able to tell the lighting system exists: never too bright,
never too dark, no visible steps, no surprises. It must work today with two
sensor rooms and grow as sensors and Lutron loads are added.

| # | Rule | Testable definition |
|---|---|---|
| S1 | Walk into a dark room and the lights rise at once | First command leaves the brain within 300 ms of the sensor event that completes the room's on-evidence (section 8.1: the second of the two agreeing signals); every light in the room is commanded within 1 s. Inside the sensor night window the clock starts at the end of the 60 s sustained-presence gate instead (owner decision 5). Nothing in sections 7 or 9 may delay a walk-in or a grace restore beyond that. |
| S2 | Lights never go off or drop under a person | While a room's occupancy is `people`, `clearing` or `uncertain` (section 8.1), the brain sends no level 0, and no automatic change lowers a light's **real** level (the level the light actually shows, from fade start, target and timing) by more than `min(4, max(1, floor(level x 0.15)))` points in any 30 s, where `level` is the real level at the start of that 30 s. Only a human's request is exempt: a hand, a scene, a re-on. Entering a room is not a request (section 7, walk-in). Daylight may lower a light to `min_on`, never to off. |
| S3 | Automatic changes while occupied are too slow to see | No drift command changes a light by more than the larger of 1 point and 15% of its current level, and never more than 4 points, per 30 s. |
| S4 | A touch wins and stays | After a hand or scene is detected on a light, the brain sends that light nothing except the commands section 6 names (night glide, vacancy), until the override ends. No colour command either, and no retry of a command sent before the touch. A colour changed by hand is a colour hold, not an override: it blocks colour commands to that lamp only, until the next morning (section 6). |
| S5 | Same conditions, same level | `desired()` is deterministic in its listed inputs (section 4). Replaying a recorded day twice, in two separate processes, gives identical commands, priorities and fade times. |
| S6 | Restarts are invisible | A restart causes no command of its own. The commands sent after a restart are the ones that would have been sent without it, at most delayed. Two allowances: a step of a stepped fade or wake ramp sent late is recomputed to end on the planned mark of the run without a restart (its fade shortened, never below 1 s); and after a restart each light's real level stays within one drift step of where it would have been without the restart. The one exception: fading a vacant sensor room that is found lit, and only after its sensors have been re-read (section 9.3). |
| S7 | Never a snap | No automatic command has a fade shorter than 1000 ms. |

Priority when rules meet: S4 (a human's choice) first, then S2, then S1, then
the rest.

## 2. Why the old design cannot converge

DLS acts on edges (window opens, 23:30 arrives, a hold expires, enforcement
re-sends an off). Each edge needs a latch, each latch must survive a reload and
competes with a hand on the switch. 56 releases in two weeks mostly added or
repaired latches. DLS 2 computes a target from the present situation and moves
toward it. It still has state; the difference is that every piece of state is
named in one table (section 5) with a defined restart behaviour.

## 3. Architecture

```
ESPHome sensors ─┐
Roborock bridge ─┤
UniFi / Life360 ─┼─>  dls-brain (Python, liesa)  <══ one TCP connection ══>  dls-actuator (Lua, EA-1) ──> Lutron / LIFX
arrival triggers ┤         one YAML config, one state file
outdoor lux      ┘  (optional, planned Ecowitt weather station, section 4.2)
```

- **Adapter and decision core.** Inside the brain, the source adapter (the
  existing `dls-presence` code) owns everything about sensors: the sensor list,
  which sensor belongs to which room, zones, and the ESPHome settings. It hands
  the decision core one event per sensor reading. The decision core never holds
  a sensor-to-room table of its own or a zone; it reads the mapping the adapter
  publishes from the config. EPP static ranges are set in ESPHome only; neither
  the adapter nor the brain writes them (version 5's `static_range_m` is gone).

- **dls-brain**: the existing `dls-presence` service, grown. It keeps sensors,
  house Home/Away, night and cat rules, health and metrics, and gains the
  lighting decisions.
- **dls-actuator**: a new small Control4 driver. It executes level and colour
  commands, reports light changes and keypad scenes, and decides nothing. It
  holds no room config.
- **One connection.** The brain opens one long-lived TCP connection to the
  actuator (port 8732) and both sides send lines on it. Version 1 used a second
  HTTP path back to the brain; that is dropped (the brain's port 8731 only
  serves health and the arrival trigger). **CHECK 1**: a Control4 server socket
  stays up for hours. Fallback if not: the brain polls `SNAP` every 2 s over
  short connections, the mechanism the 8730 feed already uses.

| Failure | Result |
|---|---|
| liesa or the brain is down | Automation pauses. Lights stay as they are; dimmers, keypads and the app work. The actuator does nothing on its own. Uptime Kuma and autoheal alert and restart as today. |
| EA-1 or actuator is down | The brain keeps computing, cannot send, alerts after 10 min. |
| A room's sensors all drop | Section 8.4. |
| The outdoor lux station is absent or silent | The brain uses the modelled daylight (4.2). It never needs the station. |
| Either side restarts | Reconnect, snapshot, reconcile (section 9.3). No visible change (S6). |

## 4. The target: `desired(light, now)`

Inputs, all of them: the clock, the config, the room's occupancy record, the
room's daylight factor (which may use the measured outdoor lux, 4.2), the
state file, and for colour lamps the kelvin range the lamp reports (section
9.1) and the lamp's colour hold (section 6). Output: a level 0-100 (integer,
rounded half up) and, for colour lamps, a colour temperature, or none while
the lamp has a colour hold.

```
level = curve(profile, now)            section 4.1
      x daylight_factor(room, now)     section 4.2, 1.0 if the profile has no daylight
      capped by light.max, then profile.max
      0 if the room is vacant
```

A light that is on in a room that is `people`, `clearing` or `uncertain` is never taken below its `min_on` by the daylight factor, however small the factor. All lights of a room get the same level before their own cap. Different levels
per light exist only in scenes.

### 4.1 Curves

A profile's curve is a list of anchors `(time, level)` in the order written.
Times use one grammar: `HH:MM`, `sunrise±N`, `sunset±N` (N in minutes),
`wake±N`.

- **Order is fixed by the list, not by the clock.** Each day the times are
  resolved in list order and each is pushed to at least one minute after the
  one before it. In June, when sunset (21:02) falls after a later `21:00`
  anchor, the `21:00` anchor simply slides to follow it. Version 2 sorted by
  time, which scrambled the summer curve. The validator resolves every curve
  for the 21st of each month, workday and weekend, at load and refuses a profile in which any anchor
  slides more than 3 hours.
- Between two anchors the level is linear in time (`interp: linear`, default)
  or holds the earlier value (`interp: step`).
- From the last anchor to the first one next day the curve holds the last
  value unless the list starts with a `00:00` anchor, which makes the wrap
  explicit. Version 2 interpolated across the wrap, which cooled the lamps
  after 21:00 every night.
- A jump in the target (for example 30 to 70 within a minute on a June
  weekend morning) is harmless: the sender's drift rule sets how fast a light
  actually moves.
- Time zone is the container's `TZ` (America/New_York). Config times are local
  clock times. Sun times come from the `astral` library (pinned) with the
  `location` (`lat`, `lon`, `tz`) in the private house configuration. The old
  cloud-cover lookup is dropped.
- `wake` resolves to `wake.workday` on Monday to Friday and `wake.weekend`
  otherwise.

Anchors that resolve to the same minute are pushed apart in list order before
the curve is evaluated, and the curve is evaluated on the pushed times. Three
anchors written at `23:59` become 23:59, 00:00 and 00:01, and at 00:00 the
level is the second anchor's.

Colour temperature has its own anchors, interpolated in mired (1e6 / kelvin),
then clamped to the range the lamp itself reports in its `R` line (section
9.1). Until a lamp's range is known the brain sends that lamp no colour command.
The config holds no kelvin ranges.

### 4.2 Daylight factor

Applies only to profiles with `daylight: true`, and only between `sunrise-30`
and `sunset+60`. Outside that window the factor is 1.0, so lamp or TV light at
night can never dim the room.

```
estimate = max(0, median over the last 5 minutes of (lux sample - own_light(expected level at that moment)))
factor   = clamp((bright - estimate) / (bright - dark), 0, 1)
```

- **Samples.** ESPHome lux sensors report only when the value changes. No new
  report means "unchanged", not "stale". Every 10 s, while the sensor is
  connected, the brain takes the sensor's latest value as one sample, whether
  or not it changed. A steady 10 lux all afternoon is 30 samples of 10 every
  5 minutes, and the estimate holds for as long as the sensor stays connected.
- **Expected level.** The brain knows each fade it commanded: start level,
  target and timing. The expected level mid-fade is the straight line between
  them. Every sample is used. Version 2 discarded samples taken during fades,
  which starved the estimate whenever the room was drifting and made it flip
  to the fallback and back.
- **Own light.** The `own_light` table gives the lux the room's automatic
  lights add at the sensor when all of them are at one common level, linear
  between points. The brain looks it up at the mean of the expected levels of
  the room's enabled lights (each light counts equally, as the table assumes),
  overridden lights included. The estimate is floored at 0.
- **Own-light tables are per room.** Every room that reads lux for any rule
  (daylight, robot darkness, anything later) may have its own `own_light`
  table, in its `daylight:` or `robot:` block. A room without one uses its raw
  lux only while all its lights are off (real level 0 and no fade running);
  while any of its lights is on, that room has no lux reading for any rule:
  the daylight factor holds its last value and the 3-minute on-from-off timer
  pauses. Today the robot's darkness test needs no table: it is judged once,
  on entry to a vacant room, with the lights off (8.5).
- **Measured outdoor lux (optional).** An outdoor lux source (the planned
  Ecowitt weather station) may be named in the config (`outdoor_lux:`,
  section 10). When it is connected and has given a value in the last 5
  minutes, the brain uses it instead of the sun-elevation model wherever this
  section uses the fallback: `factor = clamp((outdoor_bright - median outdoor
  lux over 5 min) / (outdoor_bright - outdoor_dark), 0, 1)`, sampled every 10 s
  like the room sensor. The source switches only on the edges named under
  "Fallback" (station lost or stale, third sample reached). The room's own
  lux sensor, when it has 3 samples, still wins over both. The brain runs
  without the station.
- **Walk-in with a short buffer.** A walk-in never takes its level from one
  lux sample. While the room's buffer holds fewer than 3 samples (after a
  restart, or a sensor that just came back), a walk-in uses the median of the
  samples it does hold, each corrected for own light, when there are at least
  2; with fewer than 2 it uses the fallback (measured outdoor lux, else the
  sun model). The rule "may raise, never decrease" below still applies to the
  drift that follows.
- **Fallback.** Sun elevation gives the factor: 1.0 below 0 degrees, 0 above
  20 degrees, linear between. The brain uses it only while the room's lux
  sensor is disconnected or unknown, or while the buffer holds fewer than 3
  samples. The source switches only on those edges (sensor lost, third
  sample reached), never from one sample to the next. The old rule "lux
  unchanged for 30 minutes means stale" is removed.
- **Restarts.** The sample buffer is saved (section 5); on start, samples
  older than 5 minutes are dropped. After a restart, until the buffer again
  holds 3 samples, the daylight factor may raise a light but may not cause
  any decrease, whatever its source. A restart during a storm therefore never
  dims the room. (v7) This restart warm-up ends for a room the first time its
  buffer holds 3 samples after the restart. A later dropout of the lux sensor
  is not a restart: it follows the fallback rule above, and the no-decrease
  rule does not apply to it.
- **Daylight never switches a light off under a person.** In a room that is
  `people`, `clearing` or `uncertain`, a factor of 0 lowers lights that are on to `min_on` and holds
  them there. They go off when the room empties. At a few percent in full
  daylight they are not visible.
- **On from off needs 3 minutes.** A light that is off in an occupied room
  turns on only after the factor has stayed at or above 0.25 for 3 minutes.
  A passing cloud does nothing.
- Lux is read from the ESPHome sensor by name, not from a Control4 variable.
  The sensor named in a room's `daylight:` block need not be one of the
  room's occupancy sensors; a sensor listed only there is read for lux and
  never used for occupancy. **CHECK 7**: ESPHome units equal the Control4 variable units the old
  thresholds were set in.
- Starting thresholds for the Living Room (bar-cabinet EPP): `dark: 2`,
  `bright: 12`, own-light table `[[0,0],[25,1.7],[50,5.1],[100,13.3]]`
  (bar cabinet, 2026-11-26). The sensor moved to the TV spot on 2026-12-12, so
  since 2026-12-21 the table is the 2026-12-13 sweep there:
  `[[0,0],[25,3.7],[50,11.0],[75,20.5],[100,28.8]]`. These
  are placeholders: shadow mode logs the estimate for a full day and they are
  set from that. **CHECK 8**: repeat the table at night, and see how much lamp
  and TV light reach that sensor.
- **Master bedroom calibration (measured 2026-12-02, at night).** The bedroom
  EPP's raw lux against the Upstairs Lutron load (337) at fixed levels:

  | 337 level | 0% | 25% | 50% | 75% | 100% |
  |---|---|---|---|---|---|
  | EPP lux (raw) | 1.9 | 5.1 | 14.5 | 26.7 | 33.2 |

  The 1.9 at 0% is not light from 337 (the sensor's floor or other light in
  the room), so the own-light table is the reading minus it:
  `[[0,0],[25,3.2],[50,12.6],[75,24.8],[100,31.3]]`. The response is far from
  linear below 50%, so the table needs all five points. 337 is capped at 30,
  so only the first two segments matter today. Upstairs stays `source:
  assumed` in this version; the table is ready for the day the bedroom EPP
  becomes its occupancy sensor (an owner decision, not made here).

## 5. State: every remembered thing, in one table

Anything that changes what the lights do across a restart must be in this
table. A builder who needs to remember something else that affects behaviour
stops and asks; it is a design change.

Persisted items live in `/data/dls-state.json`, written atomically (temp file,
rename). The brain drops state for any room it does not own in the config, so
a rollback needs no hand edit of this file.

**When the file is written.** At most once a minute: a change marks the state
dirty, and the next write happens when 60 s have passed since the last one.
The brain also writes once on an orderly shutdown. A lux sample is not a
change on its own: the sample buffer is written with whatever change comes
next, or at the latest once a minute while samples arrive, never per sample.
(Version 5 wrote on every change; with a lux sample every 10 s that was six
writes a minute, all day.) A crash can therefore lose up to 60 s of state;
every row below is safe to lose for that long, because a restart reconciles
against the real lights (9.3). In shadow mode the file is never written or
read (section 13, step 5).

**When the file cannot be written or read** (v7). Neither fault may stop the
brain.

- A failed write (disk full, permission, a directory in the way, any
  exception) is caught inside the brain. The brain raises one alert
  (`state file write failed: <reason>`), keeps the state marked dirty and
  tries again at the next write moment (60 s later). The alert clears on the
  next good write. The decision core never sleeps or waits on the file; a
  write that needs a retry is retried at the next write moment, not in a loop.
- A state file that exists but cannot be read or parsed (bad JSON, a value of
  the wrong type, a missing required key) at start: the brain raises an alert
  (`state file unreadable: <reason>`), renames the file aside to
  `dls-state.json.bad` (replacing an older `.bad`; if the rename fails it is
  left in place), and starts as a **first start** for every room (9.3). It
  never crash-loops on a bad file.

| State | Purpose | Persisted | After a brain restart |
|---|---|---|---|
| Override per light: level or off, kind (hand, scene, hand-on outside hours, end-fade raise), set time, glide baseline, and for an end-fade raise its end time (none for `stay`) | S4, night glide, end-fade raise (6) | yes | Kept as saved, except for the after-a-gap hand rules of 9.3. Reconcile does not otherwise touch an overridden light |
| Colour hold per colour lamp: the hand's kelvin, set time, end time (the next `wake`) | colour hold (6) | yes | Kept until its end time |
| Last level command per light: start level, target, sent time, fade end, transition type | ours-or-hand, reconcile, expected level, next fade step | yes | Used by the reconcile rule (9.3) |
| Last colour command per colour lamp: kelvin, sent time | colour drift, colour confirm | yes | Kept |
| Occupancy per room: vacant / clearing / people / uncertain / robot / wake, since when, the off delay chosen on entering `clearing`, and when `people` was last true | gating, off delay, effectively Home | yes | Sensor rooms re-read their sensors within 30 s; until then no on or off is sent to that room and reconcile fades nothing there |
| Stuck timer per sensor room: time motion evidence was last fresh, and whether the stuck rule has tripped this visit | stuck rule (8.1) | yes | Kept. The timer keeps counting from the saved time |
| Static-only timer per sensor: since when presence has been held with no PIR or tracking from that sensor, and whether it is distrusted | stuck-static guard (8.1) | yes | Kept. Counts on from the saved time |
| On-evidence per sensor room: time of the last PIR and of the last presence signal (for the agreement window), and the start of the night sustained-presence gate | lights-on rule (8.1) | no | Restarts from zero. The re-read after a restart is not an entry: a room whose sensors show presence at the re-read keeps its saved occupancy (8.1). (v7) Exception inside the sensor night window: a room saved `vacant` does not become `people` at the re-read; a radar signal at the re-read starts the night gate fresh at that moment (8.1) |
| Vacancy snapshot per room: time, levels, overrides, curve level | hand levels only (since 2026-12-21) | yes, 180 s life | Overrides are re-adopted if still within 180 s; the other levels are not used |
| Walk-in level per room (`fixed_while_occupied`) | level stays put for the visit; re-on level | yes | Kept while the visit lasts |
| Robot presence per room: in the room or not, since when | robot light | yes | Kept until the Roborock bridge is re-read at start (below) |
| Robot dark latch, and robot-gone time, per room | robot light | yes | Kept |
| Arrival end time per room | arrival lighting | yes | Honoured until it passes |
| Wake early-end per room: fade start time and level, when Away or a withdrawn alarm cut a wake short | 5-minute fade | yes | Fade continues from the clock |
| Phone alarm (house): last accepted alarm time or none, when that report was made, whether any report ever came, and the alarm that already fired | wake time (8.3) | yes | Kept, so the phone may be offline all night |
| Per room with `follow`: whether this wake drove the light, and the hand-off holds its ramp start cleared | withdrawn wake (8.3) | yes | Kept, so a cancel after a restart still ends the light |
| House Home/Away, its debounce timers, and the presence latch (8.2) with the time it was set | assumed rooms, arrival | yes | Existing rules. The latch is cleared on start if a 04:00 has passed since it was set |
| Degraded flag and start time per room | sensors lost (8.4) | yes | Kept. The 180 s countdown to degraded is not saved; it starts again at the first re-read that finds every sensor unknown |
| Lux sample buffer per room: value and time of each sample | 5-minute median | yes | Samples older than 5 minutes are dropped. Until 3 samples exist the factor may not cause a decrease (4.2) |
| Daylight on-from-off timer per room | 3-minute rule | no | Restarts from zero |
| Latest report per light: level, target, kelvin | do not send blind, expected level | no | Rebuilt by the first snapshot |
| Kelvin range per colour lamp | colour clamp | no | Rebuilt from the `R` lines after `WATCH`; no colour command until known |
| Inputs: sensor readings, phone states, robot state | everything above | no (robot presence is also saved, above) | Re-read from their sources at start: ESPHome sensors on connect, phones from UniFi and Life360, the robot from the Roborock bridge. Until a source answers, its saved state stands and its rooms get no on or off |
| Link and sender bookkeeping: boot id, event number, command sequence numbers, retry count, off-retry timer, pending colour confirm, drift tick per light (re-derived from the saved last command's sent time), pending re-on, 5 s scene window, pending LIFX second report and its 2 s timer | transport | no | Reset on connect, followed by a snapshot. A pending re-on is re-derived: a `hand: level` room that is occupied with its light off gets the re-on again |
| Automation switch as last reported by `A` | 9.4 | no | Off at every start, until the first `A on` arrives. (v7) Also off from every `LinkDown` and every `ERR <seq> OFF` until the next `A on` |
| Pending `A on` walk-in per sensor room | 9.4 | no | Set by `A on`; kept until the reconcile `SNAP` of the same session has been processed, then judged once (v7, M6). Dropped by `A off` and `LinkDown` |
| Light not-responding flag | alerting | no | Re-detected |

Wake ramps, curve glides and stepped fades are functions of the clock: after a
restart the brain computes where the ramp should be now and continues by the
normal transition rules. A step of a stepped fade or wake ramp that is sent
late ends on the same planned mark as without the restart: its fade is the
time left to that mark, at least 1 s (S6). The drift cadence is taken from the
saved last command's sent time, so the first drift after a restart comes no
earlier than 30 s after the last one before it, and every light's real level
stays within one drift step of where it would have been without the restart.

## 6. Overrides

**Detection.** A light is taken over when a report shows it somewhere the
brain did not send it (section 9.2), or when a scene event names its room.
Tolerance: Lutron 1 point, LIFX 2 points. A new hand on a light that is
already held replaces the override: new level, new set time, new glide
baseline. That holds even when the hand sets the same value as the held level
or an earlier target (9.2).

**Scope** is a profile property, `hand:`.

- `hand: full` (living, bedroom, lamps). The touched light is held at the
  hand's level, including off. Other lights in the room stay automatic. A
  scene holds every light the scene moved.
- `hand: level` (utility). Presence owns on and off. A hand that changes
  brightness sets the room's level for the rest of the visit (it replaces the
  walk-in level). A hand-off while the room is `people` or `uncertain` is not
  stored as an off override: it is turned back on (transition "re-on") to the
  room's current level, which is the walk-in level, or the curve if there is
  none; never a fixed number. `on from off` never runs before a re-on or in
  its place. A hand-off once the room is `clearing` ends the visit at once.
  Owner decision 3.
- **No colour to a held lamp.** The brain sends no colour command to a lamp
  with an override, whatever its kind. The visible effect: a lamp held by a
  scene keeps the colour it had when the scene was pressed (for example the
  18:30 colour after Dinner) until the override ends.

**End conditions.**

| Room source | Level override | Off override (hand-off, Off scene) |
|---|---|---|
| `sensor` | when the room becomes `vacant` | when the room becomes `vacant` (owner decision 2: no return at dusk) |
| `assumed` | a hand: after `hold` (default 4 h) or at the end of the room's hours, whichever is first. A scene: at the end of the room's hours. A raise during the end fade: by the room's `end_fade_raise` (below) | at the end of the room's hours |

- **Set outside the hours** (`assumed` rooms). A scene or hand override set
  after one day's hours end, or before the next hours start, ends when the next
  hours start. A `hand` override that holds a light on still ends after `hold`,
  if that comes first. An Off pressed after bed time therefore does not keep
  the lamps off the next evening. Hand-on-outside-hours overrides and end-fade
  raises keep their own rules below.

- **The night window** runs from the profile's `night_glide_from` until `wake`
  the next morning (23:30 to 06:45 on a workday). It governs the night glide.
  After midnight the window is the one that began the previous evening. A
  profile without `night_glide_from` has no night window.
- **No off delay.** `off_delay`, `off_delay_held` and `off_delay_night` above `0s` are refused at config load; a room reported clear becomes `vacant` and fades off at once.
  A held light does not delay this, so an override in a sensor room ends
  when the room becomes `vacant`, and S4 is judged to that moment (section 14).
- **Held lights join the night glide.** Owner decision of 2026-11-26. Each
  override has a baseline time `b`: the time it was set if that is inside a
  night window, otherwise the start of the next night window. An override set
  at 00:15 has `b` = 00:15 (the window began at 23:30 the evening before); one
  set at 19:00 has `b` = 23:30. From `b` until the override ends:
  `g = the lowest value of curve(t) / curve(b) for t between b and now`, and
  `level = max(min_on, round(held level x g))`, moved by drift. `g` is taken
  from the curve itself over that whole span, not from the moments the brain
  happened to run, so a brain that was down at the curve's lowest point still
  uses it. `g` only ever falls; it never rises again in the morning, and a
  held light is never glided to off. An off override is not glided: it stays
  off. A held 75 at 23:30 is about 19 by midnight (curve 20 to 5) and stays
  there. A hand that sets 50 at 23:45 starts from 50 and follows the remaining
  fall, it does not drop at once.
- **Hand-on outside hours** (`assumed` rooms). A light that was off and is
  turned on by hand outside the room's hours stays on until turned off by
  hand. The brain never adopts it, including when the room's hours next
  begin, and reconcile never fades it. A later change to that light by hand
  keeps this kind. Changing a light that the brain had on during the room's
  hours is an ordinary hand override that ends at hours end. A change during
  the end fade follows the next bullet.
- **Hand during the end fade** (`assumed` rooms only; ruling of 2026-12-03).
  The fade line is the level the end fade would give the light at that moment
  (the straight line from the fade's start level to 0 over `end_fade`).
  - A hand **at or below** the fade line (dimming, but not off): no override.
    The end fade continues from the hand's level and still ends at the planned
    end time, by the stepped-fade rules of section 7.
  - A hand **above** the fade line (a raise) is an end-fade raise override.
    What happens next is the room's `end_fade_raise` option (section 10):
    `stay` (bedroom-type rooms without a sensor: Upstairs, Guest Bedroom)
    never ends it automatically; the light stays at the hand's level until it
    is turned off by hand. A duration such as `1h` (shared rooms without a
    sensor: today the Downstairs den and lounge lamps; the default) holds the
    light that long from the hand, then fades it off over `end_fade` as
    stepped steps, as an hours-end transition. A later hand on the held light
    restarts the hold from the new hand.
  - A hand **off** during the end fade stays off: the brain sends that light
    nothing more until the room's next hours start.
  - **Sensor rooms** have no end fade: their lights end with vacancy, and a
    hand there is an ordinary override that ends when the room becomes
    `vacant`.
- **Colour hold** (owner decision 8). A colour lamp whose colour is changed by
  hand (9.2) gets a colour hold: the brain sends it no colour command until the
  next `wake` time (06:45 on a workday, 08:00 at the weekend; resolved for the
  day after the hand if the hand came after that day's wake). The brain still
  controls the lamp's level, on and off and fades by every normal rule; a
  colour hold is not an override, and S4 does not apply to the level. A colour
  preface (section 7) is not sent while the hold lasts. A level override and a
  colour hold can exist on the same lamp at once; each ends by its own rule.
- When a **sensor** room with overrides becomes `vacant` its lights fade off
  like any other and the overrides are cleared.
- In an **assumed** room an override ends only by its row in the table above.
  A Home/Away edge or the end of effective Home fades the room's automatic
  lights and leaves overridden lights alone.
- House goes Away: overrides in `vacant` sensor rooms are cleared.

**Coming back (2026-12-21, replaces the grace restore).** When a room empties
the brain saves its hand levels and fades off over 60 s. Someone seen during
that fade or within 120 s after it is an ordinary walk-in: 3 s to the current
target. Only the saved hand levels come back as they were, with the same fade.
A hand on a light after the room emptied is newer than its saved level and
stays.

**Known false positives**, accepted: a LIFX bulb that loses power and returns
at full brightness reads as a hand; so do voice commands and "All Lights Off".

## 7. Transitions: one table, one sender

Every command the brain sends has exactly one transition type. The type decides
the fade. Nothing else in the code may choose a fade time: not scene code, not
wake code, not colour code, not the 60 s splitter.

**Priority is normative.** When two rows apply to a light in the same step,
the row higher in the table wins and only one command is sent to that light.
When presence and the house Home edge arrive in the same step, the room is a
walk-in, not an arrival.

| Transition | When | Fade |
|---|---|---|
| grace restore | removed 2026-12-21: coming back is a walk-in | see walk-in |
| walk-in | room goes vacant or robot -> people (after the on-evidence of 8.1), target above 0. Entering is not a human request: a walk-in only ever raises a light. A light already at or above the people level (a robot-lit room) gets no walk-in command; it drifts down to the people level by the drift rule, which S2 allows | 3 s, the same in every room (owner, 2026-12-21). Sent from the sensor event, not the 1 s tick, on the priority lane. |
| re-on | `hand: level` room switched off while `people` or `uncertain` | 1 s to the room's current level (section 6), sent 2 s after the hand-off |
| scene | keypad scene | 2 s for the lights the brain moves |
| arrival | house Home edge after dark, room not already occupied | 3 s |
| robot on / off | robot arrives in a dark room / robot gone 90 s | 2 s / 30 s |
| people to robot | last person leaves, robot still in the room | 30 s to `robot.level` |
| vacancy | room becomes `vacant` (sensors clear, `uncertain_off` over, degraded timed out), and a lit vacant sensor room found at reconcile after its sensors are re-read | 30 s. Sent when a degraded room times out, although a degraded room otherwise gets no on or off (8.4) |
| wake | section 8.3 | defined there; ends early with its own 5-minute fade if the house goes Away |
| hours start | an `assumed` room's hours begin while effectively Home | `start_fade` (default 10 min), stepped |
| hours end | an `assumed` room's hours end | `end_fade` (lamps 30 min, bedroom 5 min), stepped |
| Home / Away edge | an `assumed` room gains or loses occupancy from the house state; `away_lamp` on and off (times: spec v4.4 7.8) | 3 s on, 60 s off |
| on from off | room occupied (sensor or assumed), light at 0, target above 0 (dusk). Never in a `hand: level` room while a re-on is due. Never while a sensor room is `clearing` (spec v4.4 OR24) | one step to the light's `min_on` over 30 s, then drift |
| drift | room occupied, target moved; override hold expired; night glide of held lights; colour temperature. No upward drift while a sensor room is `clearing` (spec v4.4 OR24) | every 30 s one step, sent as a 30 s fade (below) |

- **Colour.** Whenever a colour lamp is turned on from 0 by any transition, its
  colour command (1 s) is sent immediately before its level command, in the
  same lane: when the level command carries `P`, the colour command carries
  `P` too, so the actuator's first-in, first-out lanes keep the order. While a
  lamp is on, colour drifts on its own 30 s tick, at most 50 K per step, with a
  50 K dead band, whether or not the level is moving. Colour commands follow
  the same confirm, do-not-send-blind and retry rules as level commands, take
  their fade from this table like every other command, and are never sent to
  a held lamp (section 6), to a lamp with a colour hold (section 6) or to a
  lamp whose kelvin range is unknown (4.1).
- **Drift step.** `step = min(ceil(gap / 10), 4, max(1, floor(level x 0.15)))`
  points. Below level 14 that is 1 point per 30 s; it reaches 4 points only from level 27
  with a gap over 30. Low levels move slowly because one point
  there is a large share of the light. A rise from 1 to 45 takes about 16
  minutes. Colour temperature moves with it, at most 50 K per step.
- **60 s limit.** No single command asks for a fade longer than 60 s (hard
  limit on LIFX, proven on Lutron). Longer fades are sent as consecutive steps
  of at most 60 s each, spread evenly over the whole time, in whole points
  (steps may differ by one point). Each step starts from the target of the
  brain's previous command to that light, not from a report (a Lutron report
  carries the target while the load is still ramping). The steps end exactly
  at the planned end time and never finish early: a light at 3 fading out over
  5 minutes from 22:30 reaches 0 at 22:35, not 22:33. When there are fewer
  points than 60 s slots, the steps are spaced out so the last one still ends
  at the end time.
- **`min_on`** is the lowest level at which a load actually lights. **CHECK 4**
  measures it per Lutron load; until then it is 1.
- **Dead band.** No command for a gap under 1 point.
- **Do not send blind.** A drift, hours or wake command is sent to a light only
  if that light's latest report agrees with the brain's last command to it.
  On Lutron the report arrives in the same second as the command, so this
  costs nothing. If the report disagrees, section 9.2 decides (a hand). Walk-in,
  re-on, scene, arrival and vacancy never wait for this.
- **Confirm.** After a command a matching report must arrive within 5 s. If
  not, the same command is sent once more, in the same lane as the original
  (a walk-in retry keeps `P`), with a fade of `max(1 s, time remaining of the
  original fade)`. A resent walk-in `SET` keeps the full 3 s walk-in fade
  (2026-12-21). A second miss marks the light not-responding, alerts once,
  and retries off commands every 5 minutes. Only the newest command per light
  is tracked. A colour preface and its retry share the lane of their `SET`.
- **Recomputed steps.** A step of a stepped fade, wake ramp or hours fade that
  is sent late (after a restart, a reconnect, or a blind-check that waited)
  ends on the planned mark it would have ended on: fade = time left to the
  mark, at least 1 s. Its value is the planned value for that mark.
- **Every send is checked at send time.** Every command path, including the
  confirm retry, the 5-minute off retry, reconcile and every later step of a
  stepped fade, checks the override and occupancy rules at the moment it
  sends, not when it was planned. A retry for a light that has since been
  taken by a hand or a scene is cancelled, not sent. A retry for a room whose
  occupancy no longer calls for that level is cancelled. Nothing is sent
  while Automation is off (9.4) or in shadow mode (section 13, step 5); the
  check is in the sender, so it covers every path.

## 8. Occupancy

One record per room: `vacant`, `clearing`, `people`, `uncertain`, `robot` or
`wake`, plus since when. `people` outranks everything; then `clearing` and
`uncertain`, then `robot`, then `wake`.

### 8.1 Sensor rooms

**What the sensors can be trusted for** (live tests of 2026-12-02):

| Sensor | Inputs | Trust |
|---|---|---|
| Everything Presence Pro (EPP): great room (bar, the only one left there), master bedroom | PIR, mmWave presence (static), mmWave tracking | Tracking does not track the cats, still or moving. PIR fires on the cats and sees into neighbouring rooms (kitchen, den). Static presence can latch on a ghost |
| Everything Presence One (EP1): laundry | PIR, mmWave presence | No tracking |
| Aqara FP300 (most future sensors) | PIR, one 60 GHz mmWave presence | No tracking and no zones |

Each sensor's inputs are named in the config (section 10): `pir`, `presence`
and, where the sensor has it, `track`. The sensor night window (23:00-07:00)
is a sensor rule, separate from the lighting curves and from the night window
of section 6.

**Lights on: two signals must agree.** A vacant room becomes `people` (and a
walk-in follows) only on **on-evidence**: a PIR signal and a radar signal from
the same room within `agree_window` (default 5 s) of each other, in either
order. The radar signal is tracking on a sensor that has it, otherwise
presence. Each alone does nothing: a PIR without radar is a cat or a person
seen through a doorway; presence without PIR is a ghost or a static echo. S1's
300 ms counts from the second of the two signals. On a sensor with `night_pir:
ignore`, inside the sensor night window, tracking alone is the on-evidence
(tracking does not see the cats).

(v7, M3) "Within `agree_window`" is judged on the PIR's level, and on the
radar's onset:

- The **radar** side is its onset (false to true). A radar signal that has
  been true for longer than `agree_window` when the PIR fires never agrees
  (ghost guard, unchanged).
- The **PIR** side counts if the PIR is true at any moment in the window
  around the radar onset `r`: true at `r`, or true at any moment from
  `r - agree_window` on (it fell no more than `agree_window` before `r`), or
  rising no later than `r + agree_window`. A PIR that is held high by its
  ESPHome hold time when the radar rises therefore agrees at the radar onset.
  A PIR that fell more than `agree_window` before the onset does not agree.
- The on-evidence moment, from which S1 counts, is the later of the radar
  onset and the moment the PIR condition is first met.

**Night lights-on waits 60 s** (owner decision 5). Inside the sensor night
window, the on-evidence must also last: the radar signal must stay true for
`night_gate` (default 60 s) before the room becomes `people`. Until then the
room stays `vacant` and dark; if the radar signal drops, the gate starts
again. The gate does not apply to a grace restore (the person was there a
moment ago). Outside the sensor night window, the re-read after a restart is
not gated either: a room whose sensors show presence at that re-read keeps its
saved occupancy, and one saved `vacant` becomes `people` at once (someone came
in while the brain was away; the walk-in follows by section 9.3).

(v7) **The gate and restarts.** The gate is not saved (section 5); a restart
starts it fresh. Inside the sensor night window, a room saved `vacant` whose
radar signal is true at the re-read does not become `people` at once: the gate
starts at the re-read moment, needing no PIR (the person may have come in
while the brain was away), and the room becomes `people` once the radar signal
has stayed true for `night_gate` from there. A restart during a gate wait
therefore delays the light by up to the time already waited; it never lights
the room early. A room saved `people`, `clearing` or `uncertain` keeps its
occupancy at the re-read as before (it is lit; the gate is only for a dark
room). A link drop without a brain restart (`LinkDown`, 9.1) does not touch a
running gate.

(v7) **Gate deadline.** The gate ends at an exact moment (`night_gate` after
its start), not on a tick. The core reports the earliest pending gate end as
`next_deadline` (section 13, step 3), and the runtime steps the core at that
moment, so the walk-in leaves within S1's 300 ms of the gate end.

**Keeping the lights on: either signal.** Once a room is `people`, any PIR
that counts (not a `night_pir: ignore` PIR at night) or any trusted presence
or tracking from its sensors keeps it `people`. The room becomes `vacant`
at once when every sensor of the room reports neither.

**Stuck-static guard.** A sensor whose presence input has stayed true with no
PIR and no tracking from that same sensor for `static_trust` (default: the
stuck time plus `uncertain_off`, so 70 minutes at night and 300 by day) is
distrusted: its presence no longer counts for keeping the room on or for
on-evidence, until it reports clear, or PIR or tracking. In a one-sensor room
this is the same moment `uncertain_off` ends the visit (below); in a room with
two sensors it stops one latched sensor from holding the room lit while the
other sees nobody.

**Evidence policy per sensor.** Motion evidence for the stuck rule below is
named per sensor with `evidence:` (section 10). The default is tracking where
the sensor has it, otherwise PIR. EPPs use tracking only, by day and by night,
because their PIR sees the cats and the next room. A sensor without tracking
(EP1, FP300) uses PIR; with `night_pir: ignore` it has no motion evidence at
night at all, so a still person there reaches `uncertain` after the 10-minute
stuck time and goes dark 60 minutes later (risk 9). FP300 rooms therefore keep
their PIR at night unless a cat test shows they must not.

**Mapping.** Which sensor belongs to which room, and any zones, live in the
adapter (section 3), never in the decision core.

No off delay: `off_delay`, `off_delay_held` and `off_delay_night` above `0s` are refused at config load; a room reported clear becomes `vacant` and fades off at once.
`desired()` is 0 only for `vacant`. Room occupancy outranks house Away.

**Motion evidence** is level-based, not edge-based. While any input that the
sensor's evidence policy counts (above: tracking on an EPP, PIR on a sensor
without tracking) is true, evidence is fresh; the stuck timer does not run. It
starts when the last such input goes false. Inside the sensor night window,
PIR on a sensor marked `night_pir: ignore` is never evidence. A person who is
tracked continuously never trips the stuck rule.

**The stuck rule no longer switches lights off.** Today, a sensor that shows
presence with no motion evidence for 10 minutes at night (240 by day) is
treated as stuck and the room is marked empty. That cannot tell a latched
sensor from a person sitting still, and would fade the lights off under
someone watching TV. In DLS 2 a stuck trip makes the room `uncertain`:

- the lights keep following the curve (after 23:30 that is the slow glide to
  the night level), and S2 still applies;
- any motion evidence returns the room to `people` at once; the room is
  already lit, so the night gate (60 s) does not apply here. The gate is only
  for a dark room becoming lit (`vacant` to `people`). The cats are kept out
  by the evidence policy (EPP tracking does not see them) and by ignoring
  night PIR where a sensor is marked so;
- a sensor that reports clear makes the room `vacant` at once;
- after `uncertain_off` (default 60 min) in `uncertain` with no evidence, the
  room becomes `vacant` directly and fades off.
- The stuck time (`sensor_night.stuck`, 10 minutes) applies inside the sensor
  night window and 240 minutes outside it, counted from the moment evidence
  stopped being fresh.

**After `uncertain_off` the visit is over.** The room is `vacant` and the
stuck trip is cleared for that visit. The same unchanged sensor reading does
not start a new `uncertain` period and does not relight the room. A new visit
begins only on new on-evidence (PIR and radar agreeing, and at night the 60 s
gate), which needs the latched sensor either to report clear and then presence
again, or to show fresh PIR or tracking (the stuck-static guard above). Until
then the room stays `vacant` and dark even though the sensor still says
presence.

A latched sensor costs an hour of dim light, once. A still person keeps their
light.

### 8.2 Assumed rooms (no sensor yet)

Occupied means: inside the room's `hours`, and the house is **effectively
Home**. Effectively Home is: a tracked phone is Home, or the **presence
latch** is set. The latch is set when any room listed in `home_if_occupied`
is `people` while no phone is Home, and it stays set until 04:00 or until a
phone next leaves after having come Home. It does not expire after a few
minutes, because people move to rooms with no sensor: parents who leave the
Living Room at 20:00 and go upstairs keep the upstairs lights. Owner decision
4: presence wins over the phone. The 04:00 clear does not depend on the brain
running at 04:00: the latch is saved with the time it was set, and on start
the brain clears it if a 04:00 has passed since then.

Known limit: the sensors may see the cats, which would make an empty house
look lived-in for the evening. That is harmless for security and is tuned at
the sensors (range, zones), not here.

When not effectively Home, an `away_lamp` holds one light at a set level from
sunset until a set time (`until`). Each day both the start and the end are
shifted by the same repeatable amount, within 15 minutes either way, so the
lamp runs the same length of time but not at the same clock times. `away_lamp`
applies only then; it never competes with normal occupancy.
**Superseded (spec v4.4, 7.8):** the ±15 minute shift is removed. The away lamp
runs from the room's `hours` start to `until`, and only the off time moves, by
the DLS 1 Vacation Pattern offset when that switch is On.

Adding a sensor later changes `source: assumed` to `source: sensor`, adds the
sensor name and removes `hours`. Nothing else.

### 8.3 Wake

A `wake:` block starts a wake session at `wake - ramp` on its listed days while
effectively Home, regardless of the room's hours, making the room occupied by
`wake` whenever no higher-ranking occupancy state (`people`, `clearing`,
`uncertain`, `robot`; section 8) is active. Level during the ramp is
`level x (elapsed / ramp)`. For Upstairs that is 15 one-point steps, one every
2 minutes, each a 60 s fade. Each step's fade ends on its 2-minute mark, so the
last one ends at 06:45 and the light reaches 15% at the wake time, not a minute
before. It is fifteen small steps, not one continuous glide. From `wake` onward,
while the room's occupancy is `wake`, `desired()` is `wake.level` (15%).

**Superseded for sensor rooms (spec v4.4, 7.3, OR21; amended 2026-12-25).**
The wake ramp runs only while the room is occupied (`people`) and never in a
vacant room; it holds to `hold_until`; a release fades the light off at once
with the normal 60 s vacancy fade (the 5 min early-end fade stays for house
Away and a removed or moved alarm, night spec 7.3).
The quiet-end rule below and "occupied by `wake`" for a sensor room no longer
apply. The assumed-room rule at the end of this section is unchanged.

**(v8) Quiet-end rule (sensor rooms).** In a `source: sensor` room with a
`wake:` block, the wake light no longer turns off at a fixed `hold_until` time
(`hold_until` is ignored for ending the wake). Instead, the wake ends 15 minutes
after the room goes **quiet**:

- **Definition of quiet.** Using the existing occupancy states of section 8 (no
  new sensors), the room is **quiet** when its sensor occupancy is `vacant` —
  that is, none of `people`, `clearing`, `uncertain` (or `robot`) is active, so
  the room's occupancy state is `wake` alone. `uncertain` (during
  `uncertain_off`) is not quiet; S2 continues to protect that state.
- **When the 15-minute wait runs.** The 15-minute quiet countdown runs only from
  `wake` (the end of the ramp, e.g. 06:45) onward, never during the ramp. If the
  room is already quiet at `wake`, the 15-minute wait starts at `wake`. If the
  room is occupied (`people`, `clearing`, `uncertain`) at `wake`, the wait
  starts when the room first becomes quiet.
- **Quiet, then `people` again before 15 minutes.** Any return to `people`
  (or `clearing`/`uncertain`) before the 15 minutes elapse cancels the
  countdown. When the room later becomes quiet again, a fresh 15-minute
  countdown starts from zero.
- **Room never becoming quiet.** There is no fixed clock ceiling. If the room
  never becomes quiet (someone stays in the room continuously), the wake does
  not force the light off; the room stays occupied under S2, and if a sensor
  latches with no motion, section 8.1's `stuck` and `uncertain_off` rules
  eventually return sensor occupancy to `vacant` (quiet), which then starts the
  15-minute wait. A wake session still active when the next listed wake day's
  `wake - ramp` begins is replaced by the new session.
- **How the off is faded.** When 15 continuous minutes of quiet elapse, the wake
  session ends for the day and the light fades out using the existing 5-minute
  stepped wake fade-out (from its current level to 0 over 5 minutes by section
  7's 60 s stepped-fade rule; from 15%, five 60 s steps of 3 points, ending
  exactly 5 minutes after the quiet wait expires). Once the fade-out begins, the
  day's wake session is over and will not start again that day: a person
  entering during the fade-out cancels the remaining steps (section 7) and
  starts ordinary `people` occupancy, not a new wake wait.
- **Away during the wait.** If the house goes Away (after the 5-minute Away
  debounce, 8.5) while the room is in `wake` — during the ramp or during the
  15-minute quiet wait — the wake ends early with the existing 5-minute stepped
  early-end fade (section 7), ending the day's wake session. Room occupancy
  (`people`, `clearing`, `uncertain`) still outranks house Away (8.1): if the
  house goes Away while someone is in the room, the light stays on while they
  are there, and because the house is no longer effectively Home, no 15-minute
  wake wait runs once they leave.
- **Hand override during wake (sensor room).** Follows section 6's sensor-room
  rule: a hand override holds (S4) until the room becomes `vacant` (when the
  15-minute quiet wait expires or Away ends `wake`), at which point the override
  clears and the light fades off.
- **Restarts during the 15-minute wait (S6).** The wake session's state —
  whether today's wake is active/ended, the quiet-wait start time (if running),
  and the quiet-end fade start time and level (if fading) — is persisted in the
  state file alongside wake early-end (section 5). After a restart, the brain
  waits for the sensor re-read (9.3), reconciles without sending a command of
  its own (S6), and resumes the 15-minute wait from the saved quiet start time
  (never restarting it from zero). If the brain was down across the end of the
  15-minute wait and the re-read confirms the room is still quiet, the 5-minute
  fade-out runs on its planned schedule with recomputed step fades (section 7,
  S6).

**Assumed rooms (no sensor).** In a `source: assumed` room (which has no
occupancy sensor), the previous fixed-end rule still applies: the wake holds to
`hold_until` (07:45), then fades out as five 60 s steps of 3 points; a hand
during the wake is an override until `hold_until`, and if Away ends the wake
early, that override still ends at `hold_until` and fades off as a vacancy
transition. After a restart the brain continues from the level the clock says,
by the reconcile rule.

#### Wake that follows the phone alarm

A `wake:` block with `follow: phone_alarm` takes its wake time from the phone's
next alarm. The ramp starts one `ramp` before it, on any day of the week. The
house `wake` times do not change: curves, curtains and night logic keep them.

**Which time applies on a day**, first match (one function, `dls/wake.py`):

1. an alarm already fired that day: its time;
2. a stored alarm on that day and inside `window` (both ends included): that
   alarm, however old its report is;
3. otherwise **no wake**, also when the phone never reported. A room that
   follows the alarm has no fixed schedule (owner, 2026-12-25).

For an alarm (1 and 2) the light holds until the alarm plus `hold`. Sums are done in UTC,
so they are right on DST days. The ramp and hold are expected to fall on the
alarm's own date (keep the window later than `ramp`).

**Reports** arrive at `POST /alarm` (8.6). A report older than the last one is
dropped. The phone reports only its earliest alarm. So an alarm from an app not
in `packages` leaves a later stored alarm in place, and means that a stored
alarm due before it is gone (removed or past). Either way the report is recorded as the last one.

**Fired.** From 2 minutes before a stored in-window alarm it has fired: a
cancel or a move changes nothing. The first fired alarm of a day wins, so a
snooze or a second alarm does nothing. An alarm with no later report (phone
offline)  is kept as fired too.

**A change during a wake:**

- Alarm removed, or moved so that the new ramp has not started: the wake light
  ends with the 5 minute early-end fade. The day is not ended; a later ramp
  still runs. A bedtime hand-off hold that the ramp start cleared comes back
  after the fade, so the curve does not light the room again.
- Moved, with the new ramp already started: the wake goes on. The level never
  steps down because of the move.
- Set so late that the ramp should have started: the light comes up at the
  level for this moment.

The other rules above hold as before: effectively Home, an occupied room, and
Away ends the day.

A ramp start that clears a hand-off hold also drops the light's last command,
so a keypad off at bedtime does not block the ramp. This is done only for rooms
with `follow`; without it that command still blocks every wake step. A
switch-off first read after a gap (9.3) drops the command in every wake room.

### 8.4 Sensors lost

A sensor is unknown when it is disconnected or reports no value. If every
sensor of a room is unknown for 180 s the room is **degraded**: the brain
keeps the last known occupancy, sends that room no on or off, raises an alert,
and keeps drift and the night glide running for lights that are on. After 2
hours degraded the room becomes `vacant` and its lights fade off by the
vacancy transition; that fade is actually sent (section 7). When a sensor
returns, normal rules resume and the alert clears.

A room whose lights are all `enabled: false` is valid. It keeps its occupancy
record, feeds `home_if_occupied`, and is never commanded.

### 8.5 Arrival and the robot

- **Arrival.** On the house Away -> Home edge with the sun below the horizon,
  rooms with `arrival: true` that are not already occupied are marked `people`
  for 20 minutes. Real presence takes over if it appears; otherwise the
  room fades off. Away needs 5 continuous minutes of not-home, which limits
  flapping. A room where presence arrives in the same step as the Home edge
  gets a walk-in, not an arrival (section 7).
- **Robot.** When the robot enters a vacant room, darkness is judged once
  (`lux < robot.dark`) and latched for the visit: dark gets `robot.level`,
  otherwise no light. When the robot enters a room that is already occupied
  (`people`, `clearing` or `uncertain`), the dark latch is set true without a
  lux reading, because the room's own lights would spoil it. If a person
  arrives and the people level is above the robot light, the walk-in raises
  it. If the people level is lower (the laundry at 20 after 21:00, the robot
  at 35), entering is not a request (S2, section 7): no walk-in command is
  sent, and the light drifts down to the people level by the drift rule. In a
  `fixed_while_occupied` room the level saved for the visit (the walk-in
  level, section 5) is the people level at the moment of entry, never the
  robot level, so a re-on or a return goes to 20, not 35. If the person leaves and the robot stays, the
  room goes to `robot.level` over 30 s (it was lit; staying lit for the robot
  is harmless). Robot light never creates an override. The robot may light a
  room while the house is Away.
- **Restarts.** Robot presence is saved (section 5). Robot presence, phone
  states and sensor readings are inputs: after a restart the brain re-reads
  them from their sources (the Roborock bridge, UniFi and Life360, the ESPHome
  sensors) or has them re-sent. It never assumes the robot has left because
  the brain restarted.

### 8.6 The phone alarm report

`POST /alarm` on the presence service, with the same token as `/arrival`:

```json
{"next_alarm_ms": 1797850800000, "package": "com.google.android.deskclock", "sent_at_ms": 1797822000000}
```

`next_alarm_ms` and `package` may be `null` (no alarm set). Checked in this
order: token (403); size, at most 4096 bytes with a valid `Content-Length`
(413, 400); DLS 2 running (503); a body that stops for 10 s (408); the JSON (400: a missing key, a wrong type, a
time more than 1 year away, `sent_at_ms` more than 5 minutes ahead). Success is
`{"ok": true, "next_alarm": <house local time or null>}`, echoing the report.
One event and log line per change, not per heartbeat or for an older report.

`/status.json` shows `wake_alarm: {next_alarm, reported_at, rooms}`; each room
with `follow` has `source` (`alarm`, `fired`, `none`) and the
`wake_at` and `ramp_start` of the current wake or the next within 48 hours.
`/metrics` has `dls_wake_alarm_report_age_seconds` once a report has come.

## 9. The link between brain and actuator

### 9.1 Protocol (version 1)

One TCP connection, brain is the client, actuator listens on 8732. Lines end
with `\n`, at most 200 bytes not counting the `\n`. The first line must
authenticate.

Brain to actuator:

```
AUTH <token> 1                     -> OK <driverVersion> <bootId>, then A <on|off> | ERR AUTH (and the socket is closed)
WATCH <id,id,...>                  -> OK, then one L line per light, then one R line per lamp with a known range (replaces the watched set) | ERR
WATCH+ <id,id,...>                 -> the same for the listed lights (adds them to the watched set) | ERR
SET <seq> <id> <level> <ms> [P]    -> OK <seq> when sent to the device | ERR <seq> RANGE|LIGHT|BUSY|REPLACED|OFF
CCT <seq> <id> <kelvin> <ms> [P]   -> OK <seq> when sent to the device | ERR <seq> RANGE|LIGHT|BUSY|REPLACED|OFF
SNAP                               -> one L line per watched light, then one R line per lamp with a known range, then END
PING                               -> PONG <on|off>                  (the Automation switch)
```

Actuator to brain, at any time:

```
L <n> <id> <level|-> <target|-> <kelvin|-> <rampLeftMs|->    a watched light changed
R <id> <minK> <maxK>                                          a colour lamp's kelvin range
S <n> <room> <scene>                                           a keypad scene was pressed
A <on|off>                                                     the Automation switch changed
```

- **Framing.** A trailing `\r` is stripped. An empty line is ignored. A line
  longer than 200 bytes closes the connection. A bare `ERR` answers a
  malformed line, an unknown command, or a second `AUTH` on a connection that
  is already authenticated; the connection stays open.
- **Authentication and liveness.** Before `AUTH`, any other line gets
  `ERR AUTH` and the socket is closed. A socket that has not authenticated
  within 5 s is closed. At most 4 unauthenticated sockets are open at once;
  a fifth is closed at once. An unauthenticated socket can never displace the
  brain. A new successful `AUTH` takes over and closes the previous brain
  connection. The actuator drops a brain that sends nothing for 30 s (the
  brain pings every 10 s). Right after a successful `AUTH` the actuator sends
  `A <on|off>`.
- **Sessions.** Only an offline or closed status edge for the brain's own
  connection handle ends the session; other status edges are ignored
  (**CHECK 10**). When the session ends, or another brain takes over, queued
  commands are dropped without an answer. The watched set is kept across
  sessions.
- `<n>` counts up from 1 for each actuator boot, across brain sessions. `L`
  lines sent in answer to `WATCH`, `WATCH+` or `SNAP` carry numbers too. A gap
  makes the brain send `SNAP`.
- **Values are integers.** Levels are rounded half up before they are
  printed; kelvin and milliseconds are whole numbers. Lua 5.1 and 5.4 then
  print the same text (`40`, never `40.0`).
- **Unreadable lights.** `SNAP`, `WATCH` and `WATCH+` never fail as a whole
  because one light cannot be read. That light is reported with level `-`
  and the rest proceed. A `-` level means "unknown": the brain treats it as
  neither ours nor a hand, sends that light no drift, hours, wake or colour
  command, and leaves it out of reconcile until a real level arrives.
- **WATCH.** An empty or malformed list is answered `ERR` and the previous set
  is kept. A repeated id counts once. One line holds only about 40 ids, so a
  larger set is sent as one `WATCH` followed by `WATCH+` lines. A `WATCH`
  that removes a light with a queued command answers that command
  `ERR <seq> LIGHT`.
- `level` 0-100 and `ms` 0-60000, otherwise `ERR RANGE`. A `CCT` outside the
  lamp's reported range is `ERR RANGE`; the brain clamps first, so this is a
  fault. A light not in the watched set, or a `CCT` to a light with no
  readable colour, gives `ERR LIGHT`.
- **Queue.** Two lanes, priority (`P`) and normal, each first in, first out.
  The priority lane is always sent first. `SET` and `CCT` both take `P`. A
  newer `SET` for the same light replaces a queued `SET` (and a newer `CCT` a
  queued `CCT`); the replaced one is answered `ERR <seq> REPLACED` so the
  brain stops waiting for it, and the newer command goes in its own lane. A
  command that arrives at an idle queue is sent at once; the gap applies only
  between consecutive device commands. The gap starts at 100 ms; **CHECK 2**
  finds what the controller tolerates. A device command is never retried by
  the actuator.
- For LIFX, `target`, `kelvin` and `rampLeftMs` come from proxy variables 1110,
  1202 and 1121. For Lutron they are `-`. These optional variables are
  re-probed: one that is blank at `WATCH` is tried again on later reports of
  that light and at each `SNAP`. A lamp's type is not fixed at `WATCH` time.
- **Kelvin range.** The actuator reads each colour lamp's range from variable
  1300 and sends an `R` line after `WATCH`, `WATCH+` and `SNAP`, and as soon as
  the range first becomes readable. **CHECK 9** fixes the format of 1300. The
  brain clamps every colour to that range and sends no colour to a lamp
  without one.
- Token: actuator property "Brain Token", a password property; the brain
  reads `DLS2_TOKEN` from the 1Password Environment "Portainer".
- The brain sends `PING` every 10 s and `SNAP` every 60 s. No `PONG` in 5 s
  means reconnect with backoff 1, 2, 5, 10, 30 s. **CHECK 1**: the connection
  stays up for hours; if not, the brain polls `SNAP` every 2 s over short
  connections.
- **Two kinds of SNAP.** Only the first `SNAP` of a session (after a brain
  start or a reconnect) is a reconcile snapshot and goes through section 9.3.
  Every other `SNAP` (the 60 s one, and one sent after a `<n>` gap) is a set
  of ordinary reports: each `L` line in it is handled by section 9.2 exactly
  like a spontaneous `L` line, and never by the reconcile table. The brain
  knows which kind it sent; the decision core receives the kind with the
  snapshot.
- **`S` lines and the Automation switch** (v7). An `S` line is a report, not a
  command: the actuator sends it whenever a brain is connected, whether
  Automation is on or off. A scene pressed while no brain is connected is
  dropped (Last Error says so); the reports of the lights it moved reach the
  brain through the reconcile `SNAP` of the next session (9.3). `<room>` and
  `<scene>` are single tokens: no spaces or control characters. The actuator
  refuses other values (unchanged); the config refuses scene group keys and
  scene names that are not single tokens (section 10).

**Session end: `LinkDown`** (v7, M4). The link tells the decision core that a
session has ended with a `LinkDown` event: on socket close, on a `PONG`
timeout, on a refused `AUTH`, and on any other reason the link stops
talking to the actuator. The core does not rely on the runtime to do more.
On `LinkDown` the core:

- treats Automation as off at once (as `A off`): the sender sends nothing, on
  every path, until the next `A on` (9.4);
- drops every pending confirm, retry, off retry and colour confirm (the
  actuator has dropped its queue without an answer, 9.1 "Sessions"), and
  records no new last command, because none is sent;
- drops any pending `A on` walk-in (9.4);
- marks the next `SNAP` as the reconcile snapshot of the new session (9.3).

Inputs (sensors, phones, the robot) and timers, the night gate included, run
on unchanged while the link is down. The next session begins as every session
does: `AUTH`, the actuator's `A` line, `WATCH`, then the reconcile `SNAP`.
`L` lines read before that `SNAP` is sent (`WATCH` feedback ahead of a
`WATCH+` or `CWATCH` answer) are not passed to the core: the `SNAP` repeats
every light. Their numbers still count for the gap rule.

**Command answers: `Ack`** (v7, M5). The link passes every `OK <seq>` and
`ERR <seq> <reason>` to the core as `Ack(seq, ok, reason)`. An answer for a
seq the core no longer tracks (an older command to that light, or one sent in
an earlier session) is ignored. For the light's latest command:

| Answer | Then |
|---|---|
| `OK <seq>` | Nothing more. `OK` means "sent to the device"; the confirm still comes from the report (7). |
| `ERR <seq> REPLACED` | Nothing. A newer command to that light is queued and is now the last command. |
| `ERR <seq> BUSY` | Retried once at once, as a confirm retry (7): same lane, fade = the time left of the original fade, at least 1 s; a walk-in `SET` keeps the full 3 s fade. A second `BUSY` for the retry is handled as `LIGHT` below. |
| `ERR <seq> LIGHT` or `RANGE` | The command never reached the light. Its last level command (or last colour command, for a `CCT`) becomes **ours at the latest reported level**: start and target = the latest reported level (LIFX: its reported target), sent now, no fade. With no report yet, the last command is removed. The pending confirm is dropped. Alert `Light <id> refused <reason>`, cleared when the light next confirms a command. |
| `ERR <seq> OFF` | Handled exactly as `A off` (9.4), and the refused command is reset as in the row above (no alert). Automation stays off until the next `A on`. |

The reset in the `LIGHT`/`RANGE`/`OFF` rows is what keeps a refused command
from becoming a hand: the next report (a periodic `SNAP` included) is compared
with the level the light really has, so it is ours, not a hand (9.2).

### 9.2 Ours or a hand

Each report is compared with the brain's **last** command to that light and
with nothing else: not older commands, not the override's held level. A hand
that lands on an earlier target, or on the same value as the light's held
level, is still a hand. It replaces the override with a new set time and a
new glide baseline (section 6).

- **Lutron** sends exactly one report per change, carrying the final level.
  A report equal to the last command's target is ours, unless a hand override
  newer than that command has the light elsewhere, the light was reported
  elsewhere since that command, and the report shows it moving back (tap off,
  then tap on at the same level): that is a hand. A late report of our own
  command is therefore still ours.
  A repeat of the light's previous report while it is held (the periodic `SNAP`)
  is not a new hand, whatever level it shows: it does not renew or re-kind the
  hold, so a lost Off or Max command keeps its hold, pending confirm and alert.
  In a `hand: full` sensor room (any occupancy state, fallback included), a `0`
  report with no hold and no LIFX change under way that repeats a read already
  judged `0` is no switch-off (live, periodic, or first read after a reconnect):
  it creates no hold. Outside `vacant`, a live or periodic repeated `0` does not
  cancel the pending command, so a missed SET retry still goes out; a reconnect
  `SNAP` cancels it. Any read above `0` clears that fact
  (including a mid-fade `SNAP` ignored by the fade check); an unjudged `0`
  (queued before reconcile or room start) never sets it. `hand: level` rooms
  keep their existing rules.
  After a restart or reconnect 9.3 decides. A first report outside it (of a
  light with no report yet) is skipped only when it agrees with the hold's
  on/off and level. Any other report is a
  hand, at once, on that single report. (Version 2 waited for a second report,
  which on Lutron could take up to 60 s.) **A periodic `SNAP` during our own
  fade** reads the load's present level mid-ramp, which is neither the old
  nor the new target. A periodic-SNAP value that the echo rule of 9.3 explains
  is ours and is ignored; it is never a hand. A value that rule does not
  explain is a hand, as above. The reconcile SNAP of 9.3 reads the same way.
- **LIFX** reports its own target. A target equal to the last command's target
  is ours, whatever the level is doing mid-ramp, except for the move back from
  a newer hand override described for Lutron above. That move, like a different
  target, is adopted as a hand after a second report shows the same target, or
  after 2 s with no report that contradicts it, whichever comes first. A report
  with a third value restarts the wait with that value, except that a report
  whose target equals the brain's last command's target (and is not that move
  back) ends the wait: the light is ours and no hand is adopted. LIFX reports
  ramp progress every second, so this costs one or two seconds. **CHECK 3**
  confirms on hardware how a change made in the LIFX app appears.
- A report with level `-` is neither ours nor a hand (9.1).
- **Scenes and report order.** Reports for a room that arrive within 5 s
  after its `S` line belong to the scene (the Lutron keypad moves its own
  loads). A periodic `SNAP` that repeats the light's previous report is not
  one of them. Reports can also arrive before the `S` line. When the `S` line
  arrives, any hand overrides created in that room in the 5 s before it are
  re-labelled as scene overrides, with the scene's time as their set time.
- A colour command is confirmed by a report whose kelvin is within 50 K of it.
- **Colour by hand.** A colour lamp report whose kelvin differs by more than
  50 K from the brain's last colour command, while no colour command to that
  lamp is waiting for its confirm and outside a scene's 5 s window, is a
  colour change by hand: the lamp gets a colour hold (section 6). Its level
  is judged separately by the rules above; a report that changes only the
  kelvin is not a level hand. A lamp the brain has never sent a colour to has
  no colour to compare against and gets no hold from its reports.

### 9.3 Reconcile after a restart or reconnect

The brain takes a `SNAP` and compares each light with its **saved last
command**, not with the target of the moment. Reconcile sends commands through
the sender like every other path, so every command it sends is checked at send
time (section 7). `robot` counts as occupied here. Only the first `SNAP` of a
session is reconciled (9.1).

**First start** (no state file, or a room the state file does not hold, such
as a room just handed over from DLS). No light has a saved command, so the
restart table further below is replaced, for that room, by these rules
(ruling of 2026-12-03), applied once the room's occupancy is known (sensor
rooms: after the re-read). In a `hand: level` room the "hand override" of the
first row is what a hand means there: the shown level becomes the room's level
for the visit (section 6).

| Light at first start | Then |
|---|---|
| on, room occupied (`people`, `clearing`, `uncertain`, `robot`, `wake`, or an `assumed` room inside its hours while effectively Home) | A hand override at the level it shows, with the set time of the start. It ends by its normal row of section 6 and joins the night glide like any other (baseline = the start time if that is inside a night window). |
| on, sensor room `vacant` after the re-read | Vacancy fade (30 s). |
| on, `assumed` room not occupied | Left alone, no override; adopted at the room's next hours end (the "no saved command" row below). |
| off (level 0) | Ours at 0, as if the brain had sent 0: every rule applies from there, so a walk-in lights it. |
| reports `-` | Nothing until a real level arrives; then this table applies. |

**A hand while a sensor room waits for its re-read.** A light that goes on or
off before the room has started is a hand, not the start reading: it lands as a
live one (in a `hand: full` room a switch-off is held while the room cannot say
it is empty). The end of our own command is not a hand. A command counts as still landing only if the last read was taken before it was
5 s over and the echo rule below explains that read. A dim during our running
fade that the echo rule does not explain is a hand, as a switch-on or -off is. A room that then starts
empty follows the rules below.

**A switch-off in a sensor room.** A switch-off needs a light that was on. In
a `hand: full` sensor room, in any occupancy state (fallback included), a `0`
with no hold and no LIFX change under way that repeats a read already judged
`0` holds nothing (the `SNAP` of a lamp a command never reached, including the
first read after a reconnect). Outside `vacant`, a live or periodic repeated `0`
does not cancel the pending command, so a missed SET retry still goes out; a
reconnect `SNAP` cancels it. In `vacant`, the pending command is cancelled. Any
read above `0` clears the judged-off
state (including a mid-fade `SNAP` ignored by the fade check), and a queued,
unjudged `0` never sets it. A first ever `0` holds nothing only in a `vacant`
room; elsewhere it still holds. A switch-off in a `vacant` room is held when
the room cannot say it is empty, or still keeps hand-off holds. A real
switch-off is lost only when DLS never read the light on, which looks identical
to a missed SET. The judged-off state is not saved, so after a restart an
unjudged `0` does not suppress a later `0`.

**After a restart, a reconnect or Automation off and on** (the room has saved state):

| Light | Then |
|---|---|
| has a saved off override (not a scene override) and the light reads on | The off-override rule below applies. |
| has a saved on override (not a scene override) and the light reads another level or off | The on-override rule below applies. |
| has any other saved override (a scene override) | Nothing, except a scene on hold read off on the first read after the restart, the reconnect or Automation off and on, with no newer command of ours explaining the 0: that is a hand switch-off (the hand rules follow). A scene off hold stands whatever the light reports, and a scene on hold read on stays as saved. |
| reports `-` | Nothing until a real level arrives; then this table applies. A light whose holds that read settles (a hand, or a raise that ran out) is not also put back in line. |
| no saved command for this light, in any room type (after a restart; for a first start see above) | Leave it alone and create no override; until it is adopted the brain sends it nothing. The brain adopts it at the room's next vacancy (sensor room: it fades off with the room) or at the next hours end (assumed room: it fades with the hours end). |
| reports the saved last command's target (Lutron: level; LIFX: target, variable 1110) | The light is where the brain left it. Carry on: the next drift, wake or hours step moves it toward the current target by the normal rules. |
| differs, `hand: level` room that is `people` or `uncertain`, light off | Not stored as an off override. The re-on is derived and sent (section 6). |
| differs, room `people`, `clearing`, `uncertain`, `robot` or `wake` (other cases) | A hand moved it while the brain was away: new override, send nothing. |
| differs, sensor room `vacant` | Wait until the room's sensors have been re-read after the restart. If the room is still `vacant`, fade to target (normally off) as a vacancy transition. If it is occupied, the row above applies. |
| differs, `assumed` room not occupied, saved target 0, light now on, outside the room's hours | A hand turned it on outside hours: record a hand-on-outside-hours override and leave it. |
| differs, `assumed` room not occupied, any other case | An ordinary hand override that ends at the room's next hours end. |

**An off override and a light read on.** After an observation gap (restart,
reconnect, Automation off and on, or a light that was unreadable or offline), a
light that reads on against a non-scene off override ends in the same override
state as a live hand at that level. So a held-off light that comes back on when
its power returns stays on.

- The rule covers every stored copy of the off override: the override itself,
  the vacancy snapshot inside its grace, and the holds a wake ramp set aside.
  No copy is left that can bring the off override back.
- The one exception to "on means a hand": a command of ours that is newer than
  the override explains where the light reads (the echo rule below, a fade to off included).
  Then the override stays.
- A hold that ran out while the brain was down is no hold at that moment.
- A scene override stays when the light reads on, also the Off scene followed
  by a tap on during the gap: the scene may never have been sent (Automation Off).
- A sensor room that a restart judges `vacant` follows the night spec 4.3
  instead: the holds are cleared, the light fades off, nothing is recorded.
  Not so when the room is dark and a sensor reports presence: its hand-off
  holds are kept (night spec 4.3), and the rule above applies to them.
- Shadow mode changes nothing this way: its commands are never sent.

**An on override and a light read elsewhere.** After a restart, a reconnect or
Automation off and on, the first level read from a light with a non-scene on
override is a hand when it differs from the override (another level, or off)
and no command of ours explains it. It is applied as a live hand, so the room's
rules of section 6 decide what stays: normally a new hand override at that
level or off.

- A command of ours explains the level only when it is newer than the override
  and the echo rule below explains the reading. Night-glide and fade steps are
  such commands.
- The override stays, with its set time, when the light reads the override's
  level or the level is explained. Shadow is unchanged. A scene override
  follows the table above: a scene off hold stands whatever the light reports,
  a scene on hold read on stays as saved, and a scene on hold read off on the
  first read after a restart, a reconnect or Automation off and on is a hand
  switch-off unless a newer command of ours explains the 0.
- A hold that ran out while the brain was down is no hold at that moment.
- The rule also covers the copy in the vacancy snapshot inside its grace, so a
  return does not bring the old level back. That copy also stays when the light
  still shows the level the room was left at and has not reported off since.
- A read never changes what it is judged against: the light counts as left off
  only after that read is judged. A 0 read before the light can be judged (its
  room has not started, or the report comes ahead of the reconcile `SNAP`) is
  remembered and saved, so a level above 0 judged after it is a hand, also the
  level the room was left at.
- A walk-in while the light still reads `-` restores the hold but cannot
  command the light. When the level arrives, the level the room left the light
  at is still no hand. The walk-in is not replayed.
- **The echo rule** (the one test of "our command explains this level"): the
  light reads the command's target, or, while its fade runs, a level on the way
  that has not turned back from an earlier reading on the way (else the start
  level) and is at most 10 s ahead of the fade's straight line; a reading may
  lag. On the read after a gap, once the light has reported a fade to off finished,
  only the target is explained. For LIFX, which reports its target, only the
  target is ever explained. Accepted limit: a dim that lands
  less than 10 s ahead of the straight line reads as our fade, also when a
  switch-off follows it.
- An end-fade raise whose fade back to off is over (`end_time` + `end_fade`) has
  run out. Another level lands as a tap on an unheld light the fade had put out.
  The raise's own level, off, or a level our newer command explains leaves no
  hold and no hand, and nothing is sent: also when the first read was `-` and
  the level came later. A gap (restart, reconnect, or Automation off and on)
  sends none of what fell due while down (OR16), so a lamp may stay at the
  raised level (or a part-way step of its fade back) until the next hours
  start.
  A light that only returns from offline loses such a raise too: it is not a
  hand, and the light falls back into line (night spec 7.5).
- With the brain up and no gap open, a raise ends at that same time (`end_time`
  + `end_fade`) even if its fade never reached the lamp: no hold, no hand, and
  nothing more is sent, unconfirmed off retries included. A LIFX change still
  being confirmed lands first. A lamp that does not show the last command loses
  that command too, so the next hours drive it from what it reads. A light unread
  since a gap keeps the raise for the rule above until 2 minutes after that time
  (`end_time` + `end_fade` + 2 minutes). Then the raise ends, also if the gap
  itself was longer, and when the light is read it falls back into line as one
  back from offline does (night spec 7.5). This is saved, so it holds across
  another restart or reconnect.
- A sensor room that a restart judges `vacant` records nothing when the
  sensors report the room empty (marking a read `0` judged off so a later
  periodic `SNAP` does not invent a switch-off), except a saved switch-off made
  during the running wake. When no light of the room is read on and the sensors
  report presence or cannot say (not answered yet, down or unknown), a readable
  `0` against a saved on override (a scene override included) or a last command
  above `0` (not explained by a newer command of ours) is judged before the room
  start settles its holds: in a `hand: full` room it becomes a hand-off hold at
  that first read, kept until an up
  sensor reports empty. A switch-off read after a gap during a wake blocks the
  wake ramp only if the light was last seen on during that same wake; if it was
  last seen on before the ramp start, the switch-off counts as made before it
  and is cleared as at ramp start (W1). That holds after every gap, whichever
  read finds the switch-off (restart or reconnect, in a dark or a lit room),
  also in a fallback wake and in a fixed-schedule wake room. In a wake room a
  switch-off read after a gap also drops the light's last command (8.3), so
  that command cannot block a later ramp. Once the wake is
  over, or before today's ramp start, it is a hand-off hold as usual.
- A light that only returns from offline, with no restart or reconnect, keeps
  its on override (night spec 7.5).

**No room start while the link is down.** After a link drop, or `A on`, a sensor
room is not started until the reconcile `SNAP` has been read, so its saved holds
and commands stay for that read to judge. The sensor wait runs on, and one
that ran out in the gap ends at that `SNAP`. The unread wait does not count the
gap: it starts again at that `SNAP` (see the 2 minute limit below). The vacancy
fade of a room found lit and empty at its start waits for the same `SNAP`.
A room that becomes vacant while the link or Automation is off also owes its
vacancy fade: the off delay still counts from when the room became empty, and
after the reconcile `SNAP` the readable lights fade at once (an unreadable one
when it is read), unless somebody is back or a hold keeps the light. No fade
is sent while the sensors are down or in shadow, and a hand made in the gap is
judged by the rules above.

**A light that stays unreadable.** A light of an enabled room that has been
unread for 2 minutes in a row, with the link up and a snapshot received, is
named in the sender's alerts as `<light name> not readable`. It replaces that
light's other alert lines and goes away when the light reports a level. After a
restart the 2 minutes count from the first snapshot after the restart. A link
drop starts the count again at the first snapshot after the link is back, so
the time down does not count. A name already listed stays listed until the
light reads. One 2 minute constant (`UNREAD_LIMIT`) serves this, the room wait
and the raise above.

**A room start and a light that reads `-`.** An unread light is never counted
as lit from its last command. A sensor room with no light read on, and with a
light unread, is not started while the result depends on that light: its
sensors hold it (presence, or they cannot say). It waits at most 2 minutes from
when its wait began. A link drop, or Automation on, starts that count again at
the reconcile snapshot after it, so time before that snapshot does not count;
then it starts with that light counted as not lit, as when the sensor grace
ends the wait. Automation off does not start that count again: a wait that runs
out while Automation is off starts its room then, with nothing sent. The count
is link-up time with a snapshot, so time with Automation off counts until then.
A second restart starts a new 2 minutes. While it waits, no light is judged by the room and DLS sends its lights nothing of its own. Hands and
scenes record their holds, as below. A
waiting room does not set the house Home latch. Off delays above `0s`
(`off_delay`, `off_delay_held`, `off_delay_night`) are refused at config load,
and the waiting room has no off-delay or return handling.

- When the level arrives while the room waits, it is judged by the tables above,
  as a readable first read is.
- The wait also ends, with the unread light counted as not lit, when a sensor
  rises (a walk-in at once; limit 1 below), a wake session is open, nobody
  holds the room, or the 3 min sensor grace is over. While the room is still
  held, the holds of an unread light are kept and judged when it is read. A
  pending sensor rise is dropped when the room loses presence (including when
  its sensors go down with no up sensor reporting presence), so a later
  presence-only reading or reconnect baseline does not start a walk-in.
- A hand or a scene does not end the wait. It lands as a live one: the hand is
  recorded, a pressed scene is sent. A lamp it lit does not make the room lit,
  so DLS turns on no other light. An unread light that a scene names counts as
  it then reads. A lamp first read after the scene's window,
  and by the time the room starts, gets the scene hold at the level it then
  shows.
- A dim during our running fade that the echo rule does not explain is a hand
  here too: it and what follows it on that light are judged live, so a
  switch-off after it is held. A switch-off with no such move before it is
  judged with the first read. A first report from an unread light cannot be told
  from a tap.
- When presence is lost while the room waits, the room is vacant at once: the
  vacancy snapshot keeps its holds for a quick return, lamps read as on fade
  off, and an unread light is sent nothing.
- A held room that started with a light still unread (the 2 minute limit, the
  sensor grace or a wake session ended the wait) is not faded while the
  sensors hold it. Its light's first read is decided by the room as it is at
  that read, not by how the wait ended:
  - a lit read in a room that is vacant, that the sensors hold and have not
    reported empty with nobody since, lights the room again, as a readable
    first read would, with no command; the lamp stays on;
  - a lit read in a room that is occupied (a walk-in, a wake, an arrival, a
    robot) keeps the lamp as the room's own rules say;
  - a lit read in a room released before the read, or reported empty at its
    start, with nobody reported since, keeps the vacancy path: the lamp is faded
    off as before, also when the sensors have dropped since and can no longer
    say;
  - a lit read in a room in fallback keeps the lamp; no hold of another lamp
    changes;
  - a read inside the 2 minutes is judged as a read in the wait is (a switch-off
    read is a hand-off hold, as above); a read after the 2 minutes is judged as
    a light back from offline (7.5), as on main, so a switch-off read records no
    hand hold. The exception, also as on main, is one in the reconcile snapshot
    after a link drop or Automation on: in a room the sensors hold it is a
    hand-off hold.

  While the sensors hold the room, its unread lamp is sent nothing, not even a
  fade. A lamp still unread when the room is released gets no fade either (as on
  main); its later lit read fades it unless presence was reported again first,
  and a 0 read is judged as above. A read
  that comes after a link drop, before the reconcile snapshot, waits for that
  snapshot and is judged there.
- A light that never becomes readable gets nothing while its room waits, and
  does not keep the other lights from a walk-in or a vacancy. In a room found
  empty at its start, each light that is on gets the vacancy fade once it has
  been read; an unread one gets it when it is read, if the room is still empty and
  the light is not held. A hand can still switch it. After 2 minutes unread the
  alerts name it as
  `<light name> not readable` (above).

**Accepted limit of a `-` first read (decided; row
440145eff9f581748353ec4a3478dd7c).** In this case a `-` first read does not
give the same result as a readable one. It is not a defect to fix under the
rules above.

1. A walk-in while the light still reads `-`. The hold is restored, the light
   cannot be commanded, and the walk-in is not replayed. Lamps switched off in
   the gap and not yet recorded as hand off come on.
   - Untouched light, after a restart: the lamp stays at the level the room
     left it at, where a readable first read brings it to the held level.
   - Light switched off in the gap: it is read in an occupied room, so it is
     recorded as a hand off. A readable first read clears the hold before the
     walk-in, which then lights it.
   - Light dimmed in the gap, after a restart: it is recorded as a hand at that
     level. A readable first read in a room judged `vacant` records nothing.

**Two other cases still differ (open, not decided).**

- A room that another, read light starts as lit does not wait. A light read
  after that is put back in line (night spec 7.5), so one switched off in the
  gap comes on again, where a readable first read records a hand off.
- At the return from fallback, a light still unread counts from its last
  command.

A brain that restarts at 06:25 in the middle of the wake ramp finds light 337
at the 5 it last commanded and continues to 6, 7, 8. Version 2 compared with
the current target and would have frozen the ramp as a "hand".

### 9.4 The Automation switch

The actuator has a property and two commands, Automation On and Off, usable
from Composer programming and Navigator. Off: the brain keeps computing and
sends nothing. Each room also has `enabled:` in the config. A new actuator
instance starts with Automation Off, so nothing moves until it is switched on
on purpose.

- **Both sides block** (owner decision 6). While Automation is off the
  actuator refuses every `SET` and `CCT` itself (answer `ERR <seq> OFF`, the
  device is not touched), and the brain sends none. Neither side relies on
  the other: a brain bug cannot move a light while the switch is off, and an
  actuator that has not yet told the brain still refuses.
- **The brain starts Off.** At every start and after every reconnect the
  brain treats Automation as off until it receives `A on` (sent by the
  actuator right after `AUTH`, and on every change). While off it still
  takes every input, keeps occupancy, overrides and timers, and computes
  targets; its sender sends nothing, on every path: walk-in, scene, drift,
  colour, reconcile, confirm retry, off retry.
- **Switching on.** When `A on` arrives the brain does not replay what it
  would have sent. It treats the moment like a reconnect: it reconciles the
  first `SNAP` after the change by 9.3, and from then on every rule applies
  to the present situation. An occupied sensor room whose lights are all off
  and not held gets a walk-in (a person sitting in the dark is lit the way a
  person entering is). The brain sends a `SNAP` when `A on` arrives.
- **(v7, M6) The `A on` walk-in waits for the reconcile `SNAP`.** "Lights all
  off and not held" is judged on the reports of the reconcile `SNAP` of the
  same session, after that `SNAP` has gone through 9.3, never on reports from
  before it. Until then the room's walk-in stays pending; it is judged once.
  On a reconnect where a hand turned a light on during the gap, the `SNAP`
  shows it, 9.3 makes it a hand override, and no walk-in is sent. `A off` and
  `LinkDown` drop a pending `A on` walk-in.
- **(v7) Other ways Automation goes off.** `LinkDown` (9.1) and `ERR <seq>
  OFF` (9.1) put the brain in the same state as `A off`: nothing is sent
  until the next `A on`, which is handled as above.

Navigator reaches the switch through Composer programming that calls the two
commands; the actuator has no Navigator tile of its own.

### 9.5 Logging: who wrote each light

For every light report the brain logs one line to Loki with the light id, the
level and the writer: `src=dls` (a report that matches the brain's last
command), `src=scene` (a report the scene rules of 9.2 assign to a scene) or
`src=unknown` (a hand, or any writer the brain cannot attribute: Composer
programming, voice, the app, another driver). An `unknown` write raises an
alert only when it lands in a `vacant` sensor room or while the house is Away;
elsewhere it is an ordinary hand and is only logged.

(v7) The decision core writes these lines to `writer_log` (time, light id,
level, `src`, optional `from=`/`to=` reported-target levels on a non-stale
`src=unknown` level change that is not ours, and for a difference the
would-be level); the runtime ships them
to Loki. **In shadow mode** (13, step 5) DLS is the writer of every light, so:

- every report outside a scene window is `src=dls`, never `src=unknown`, and
  raises no alert;
- no report creates a level override or a colour hold (a DLS write is not a
  hand). A report that differs from the brain's would-be state for that light
  is also logged as a difference (`would=<level>`), for the shadow review;
- a report inside a scene window is `src=scene`, and the scene override is
  kept in memory as usual, so the would-be log respects scene holds;
- a real hand in shadow is logged as `src=dls` too: in shadow the brain cannot
  tell a hand from DLS. The shadow review explains such differences; nothing
  depends on telling them apart before cutover.

Rule: no Composer program may write a light that DLS 2 owns. The brain cannot
see Composer programming, so its load check cannot enforce this; it is a
cutover checklist item (section 13, step 6). The log above is how a missed
program shows up afterwards.

## 10. Config

One YAML file in git, mounted read-only into the brain, validated at load. A
room with an unknown light, sensor, profile or key is refused with the reason
logged and alerted; the other rooms run. A faulty profile refuses only the
rooms that use it. Unknown keys are errors. Durations
are written `90s`, `20m`, `4h`. Connection settings (actuator host, port,
token, people, Life360) stay in the environment as today.

```yaml
shadow: false                    # true: watch and compute every room, send nothing (section 13, step 5)
wake: { workday: "06:45", weekend: "08:00" }
home_if_occupied: [living_room]
phone_alarm: { window: ["03:00", "12:00"], hold: 1h, packages: [com.google.android.deskclock] }
# outdoor_lux: { sensor: <station>, dark: <lux>, bright: <lux> }   # optional, Ecowitt (4.2)

profiles:
  living:
    hand: full
    daylight: true
    uncertain_off: 60m
    night_glide_from: "23:30"
    curve: [["00:00", 5], ["wake-30", 5], ["wake", 30], ["sunrise+120", 70],
            ["sunset", 70], ["sunset+60", 45], ["21:00", 45], ["23:30", 20]]
  utility:
    hand: level
    fixed_while_occupied: true
    interp: step
    curve: [["00:00", 20], ["06:30", 80], ["21:00", 20]]
  bedroom:
    hand: full
    start_fade: 10m
    end_fade: 5m
    curve: [["sunset-60", 40], ["21:00", 25], ["22:30", 10]]
  lamps:
    hand: full
    start_fade: 10m
    end_fade: 30m
    curve: [["sunset-60", 50], ["21:00", 50], ["23:30", 35]]
    cct:   [["00:00", 2200], ["12:00", 4000], ["sunset", 2700], ["21:00", 2200]]

rooms:
  living_room:
    profile: living
    source: sensor
    sensors: [bar_epp]                 # the great room's only EPP since 2026-12-02
    daylight: { lux: bar_epp, dark: 2, bright: 12, own_light: [[0,0],[25,3.7],[50,11.0],[75,20.5],[100,28.8]] }
    lights: [331, 335, 333]
    arrival: true
    dls_key: LivingRoom
  laundry:
    profile: utility
    source: sensor
    sensors: [laundry_ep1]
    robot: { name: Laundry, lux: laundry_ep1, dark: 18, level: 35 }
    lights: [568]
    dls_key: Laundry
  downstairs_lamps:
    profile: lamps
    source: assumed
    hours: "sunset-60..23:30"
    lights: [{ id: 480, enabled: false }, 478, 476]     # 480 assumed to be the broken Living Room lamp: confirm
    away_lamp: { light: 478, level: 30, until: "22:30" }
    end_fade_raise: 1h                 # shared room (den and lounge lamps): hold 1 h, then fade
    dls_key: Downstairs
  upstairs:
    profile: bedroom
    source: assumed
    hours: "sunset-60..22:30"
    lights: [{ id: 337, max: 30 }]
    wake: { ramp: 30m, level: 15, hold_until: "07:45", follow: phone_alarm }
    end_fade_raise: stay               # bedroom: a raise stays until turned off by hand
    dls_key: Upstairs
  guest_bedroom:
    profile: lamps
    source: assumed
    hours: "sunset-60..22:30"
    lights: [{ id: 482, max: 40 }]
    end_fade_raise: stay
    dls_key: Guest Bedroom

scenes:
  Downstairs:                            # the ROOM name the keypad programming sends
    rooms: [downstairs_lamps, living_room]
    Max:     { 480: 100, 478: 100, 476: 100 }
    Evening: { 480: 50, 478: 50, 476: 50 }
    Dinner:  { 480: 50, 478: 75, 476: 50 }
    "Off":   { 480: 0, 476: 0 }          # 478 is left as it is, as today (ignore_room_off)

sensors:                                 # read by the adapter (section 3); hosts are placeholders
  bar_epp:     { host: <bar_epp_ip>, presence: occupancy, pir: motion, track: tracking_presence, night_pir: ignore, evidence: [track] }
  bedroom_epp: { host: <bedroom_epp_ip>, presence: occupancy, pir: motion, track: tracking_presence, night_pir: ignore, evidence: [track] }
  laundry_ep1: { host: <laundry_ep1_ip>, presence: mmwave, pir: pir }
sensor_night: { from: "23:00", to: "07:00", stuck: 10m }
on_evidence: { agree_window: 5s, night_gate: 60s }
```

- `phone_alarm` (optional, house level): all three keys are required and others
  are refused; the window start must be before its end, `hold`
  above 0, `packages` not empty. A room's `wake` may say `follow: phone_alarm`
  (8.3); `hold_until` is required for every wake, also ending the wake holds
  of a `follow` room on a day with no alarm. A followed room has no `days`
  key: `days` applies only to a room without `follow`, and `days` with
  `follow` refuses the room instead of being ignored. Any
  other `follow` value, or `follow` without the house block, refuses the room.
- Levels are percent. Values in `curve` and `daylight` are starting points to
  tune by eye. The Living Room evening values (45, then 20 by 23:30, 5 by
  midnight) are the owner's answer of 2026-12-02.
- **Scenes** are copied from the live config. Read from Composer on 2026-12-02
  (check 6): the Main Switch keypad (device 329), events 201-204, each call the
  DLS command `ApplyScene` with ROOM `Downstairs` and SCENE Max / Dinner /
  Evening / Off, then select the Shield or turn the room off. The Lutron
  ceilings are moved by the keypad's own Lutron programming, not by DLS. So a
  scene lists only the lamps; the brain sets those, and the ceiling reports that
  follow within 5 s are adopted as part of the scene. Every enabled light in the listed rooms is held at the level it shows 5 s after the scene, whether or not it moved.
- A light with `enabled: false` is never watched or commanded and is skipped in scenes. A room whose lights are all disabled is valid (8.4).
- Optional keys not shown above: profile `hold` (default 4h) and `max`; light `min_on` (default 1) and
  `max`. There is no kelvin range key: ranges come from the lamps (9.1).
- Each room has `owner: dls` or `owner: brain` (default `dls`, section 13).
  The brain sends no command of any kind, scenes included, to a light in a
  room owned by `dls`. **Superseded (spec v4.4, 7.9, OR25):** `owner` is
  removed and a config containing it is refused. Live or shadow is one
  whole-house switch: `shadow` with `DLS2_SHADOW_ONLY`.
- A sensor listed only in a room's `daylight:` or `robot:` block is read for
  lux and never used for occupancy (4.2).
- **Sensor keys** (version 6). `presence` (was `entity`), `pir` and `track`
  name the ESPHome entities. `evidence` lists the inputs that count as motion
  evidence for the stuck rule (default `[track]` where `track` exists, else
  `[pir]`; 8.1). `night_pir: ignore` drops the PIR at night for evidence,
  keep-on and on-evidence. `static_trust` (default: stuck time plus
  `uncertain_off`) sets the stuck-static guard. `static_range_m` is removed:
  static ranges are set in ESPHome only, never by the brain.
- (v7) The version 5 key `entity` is no longer accepted: it is an unknown key
  like any other. A sensor that uses it is refused, and so are the rooms that
  list that sensor (for occupancy, `daylight:` or `robot:`); the other rooms
  run.
- (v7) **Scene keys are single tokens.** A scene group key (the ROOM the
  keypad programming sends) and a scene name may not contain spaces or
  control characters, because they travel as single tokens in the `S` line
  (9.1). A scene group that breaks this is refused with an alert naming it;
  the rest of the config runs. `dls_key` may contain spaces (`Guest Bedroom`):
  it is used only on the 8730 feed to DLS, never in an `S` line.
- `on_evidence`: `agree_window` (default 5 s) and `night_gate` (default 60 s),
  section 8.1.
- `bedroom_epp` is read by the adapter and logged; no room uses it yet
  (Upstairs stays `assumed`, 4.2).
- Room `end_fade_raise` (`assumed` rooms only): `stay`, or a duration
  (default `1h`). Section 6.
- Room `own_light` may also sit in a `robot:` block (4.2).
- `outdoor_lux` (optional): `sensor`, `dark`, `bright` for the measured
  outdoor lux (4.2). Absent: the sun model.
- `shadow` (default `false`): section 13, step 5. It is the only switch for
  shadow mode. (Spec v4.4, 7.9: with `shadow: false` the runtime also needs
  `DLS2_SHADOW_ONLY=0`, and there are no room owners.)
- Dropped from the old config on purpose: per-light window facing and gain,
  `on_daylight`, room `type`, `follow`, the morning block, lux targets by time,
  `nightAfterDark`, vacation pattern (replaced by the `away_lamp` shift;
  superseded: spec v4.4 7.8 ports the DLS 1 Vacation Pattern back), the
  programming events Room Occupied / Room Vacant / Lighting Held (no Composer
  programming uses them; checked 2026-12-02).
- Not built in this version: `source: manual`. No room uses it.

## 11. The actuator driver: platform facts to keep

Each cost a night to learn. Line numbers are in
`Daylight_Lighting_Scheduler_driver.lua` 1.17.15 (4,084 lines).

- Level: `C4:SendToDevice(id, "RAMP_TO_LEVEL", { LEVEL = n, TIME = ms })` for Lutron and LIFX proxies (L1101). Off is level 0.
- Colour: `C4:SendToDevice(id, "SET_COLOR_TARGET", { LIGHT_COLOR_TARGET_X, LIGHT_COLOR_TARGET_Y, LIGHT_COLOR_TARGET_MODE = 1, LIGHT_COLOR_TARGET_RATE = ms })`; kelvin to xy at L842. Confirmed on lamp 482 (section 15).
- Feedback: variable 1001 on the proxy via `C4:RegisterVariableListener`; `OnWatchedVariableChanged(idDevice, idVariable, strValue)` (L216, L3216). For LIFX also 1110, 1121, 1202. Unregister listeners for lights dropped from `WATCH`. Every `C4:GetDeviceVariable` call is in `pcall`; a failure gives `-` for that value, never a lost report.
- Every `C4:UpdateProperty` in `pcall`. Do not use `C4:UpdatePropertyList`; it raises on this firmware.
- `OnDriverLateInit` must catch a load failure and still start the server and timers. It re-adds variables and the Driver Version property if `OnDriverInit` ran too early, as the old driver does.
- **Server lifecycle.** A nil return from `C4:CreateServer` is not success, and neither is an error. If the listener cannot be created (for example the port is still held during a Composer reload), the driver retries every 30 s. Status shows "listening" or "not listening" as well as whether a brain is connected.
- **Lua 5.1.** The controller runs Lua 5.1 (**CHECK 11**). Numbers are printed as integers (`string.format("%d", ...)` after rounding, or `%.0f` for `os.time()`), so 5.1 and 5.4 give the same text (9.1).
- `C4:JsonEncode` writes Lua arrays as objects; the protocol is plain text for that reason.
- `OnDriverInit` adds variables once per load; `OnDriverDestroyed` cancels timers and destroys the server.
- Timers: `C4:SetTimer(ms, fn, repeating)`, callbacks in `pcall`.
- Packaging: `docs/composer-update-notes.md`, `tools/check_c4z.py`, `tools/build_c4z.py`. Command descriptions use NAME and PARAMn once each. Add `dls-actuator` to the package-name list (`PACKAGE_NAMES`) in `tools/build_c4z.py`. "Brain Token" is a password property (`<password>true</password>`).
- **`ApplyScene`** (v7). Sends `S <n> <room> <scene>` whenever a brain is
  connected, whatever the Automation switch says (an `S` line is a report,
  9.1). Room and scene must be single tokens; a value with a space or a
  control character is refused with Last Error (`invalid room or scene`), as
  0.3.0 does. With no brain connected the scene is dropped with Last Error
  (`no brain connected`). Both are documented in the driver's documentation
  text. During shadow mode the keypad events call the actuator's `ApplyScene`
  as well as DLS's (13, step 5).
- Keep `HEARTBEAT`, `LAST_ERROR` and the Loki version beacon. `LAST_ON_EDGE`, `LAST_OFF_EDGE` and `OFF_RAMP_DONE` describe edges that no longer exist; the watch-list checks that read them move to the brain's log.
- **Loki.** The actuator's stream uses its own label, `driver="dls-actuator"`, and its own beacon text (`dls-actuator loaded version ...`), so it never mixes with the old DLS stream while both run. Error writes (Last Error, `LAST_ERROR`, Loki) are deduplicated for 60 s, as in the old driver, and keep the error text.

## 12. Circadian lighting with fixed 4000 K ceilings

The published consensus (Brown et al. 2022): at least 250 melanopic lux at the
eye by day, at most 10 from three hours before bed, at most 1 in sleep. The
sensors cannot measure that, so these set direction, not targets: bright days,
a long glide down through the evening, near-dark nights.

- **Brightness** does most of the work. Published comparisons show colour
  temperature is a weak predictor of melanopic content between LED products. A
  4000 K ceiling at 10% is a better evening light than a 2700 K lamp at 80%.
- **Lamps** shift 4000 K at midday to 2700 K by sunset to the warmest each
  lamp allows by 21:00 (lamp 482 stops at 2500 K).
- **The Living Room** has no working lamp, so its ceilings stay the evening
  light and dim on their curve. When a lamp is added there the ceiling curve
  can drop faster.

## 13. Build order and cutover

**Superseded in part (spec v4.4, 10, 10.1-10.3).** Steps 4 and 6 and the
per-room rollback below no longer apply. There is no `OCC` / `PRESENCE` feed
from the brain to DLS 1 (the frozen legacy presence instance feeds DLS 1 until
go-live, spec 7.1 and 10.1) and no room owner (spec 7.9). Shadow (step 5) covers
every room and both curtains. Cutover is whole house in one change (spec 10.2
go-live checklist, OR15); the keypad scene rebind of step 6.4 and the program
check of step 6.5 are done in that one change. Rollback is whole house (spec
10.3 checklist).

0. **Housekeeping.** Commit the live `dls_presence.py` (1,575 lines; the repo copy is 1,417 though both say 1.6.7). Pin the Python dependencies in an image instead of installing at every start.
1. Remaining checks in section 15.
2. Actuator driver with a c4sim suite for the protocol, queue and load safety. The suite runs under Lua 5.1 as well as 5.4 whenever a Lua 5.1 interpreter is available, because 5.1 is the controller's version.
3. Brain. Split the single file into: sources, occupancy (existing tracker, changed only as section 8.1 says), model (`desired`), sender (section 7), link (section 9), state, config. The YAML replaces the presence `rooms.json` at this step.
   (v7) The **runtime** around the pure core: it steps the core on every event, on a 1 s tick, and at the core's `next_deadline` (the earliest moment the core must act without a new event; at least every pending night-gate end, 8.1); it turns every session end into `LinkDown` and every `OK`/`ERR` into `Ack` (9.1); it calls `save()` on SIGTERM (never in shadow); it catches any exception from one step, logs it, alerts and carries on with the next step; and it notifies Uptime Kuma when an entry appears in or leaves the core's `alerts` (the set of conditions active now, 5 and 9.1). The core itself never sleeps, never blocks on a file and never raises on a state-file fault (5).
4. **The old feed stays alive.** DLS still needs occupancy and Home/Away on port 8730 for every room it owns. Each room has an owner, `dls` (the default) or `brain`; the brain sends no light command to a DLS-owned room, and keeps sending `OCC` (using `dls_key`) for DLS-owned rooms and `PRESENCE` until DLS is retired.
5. **Shadow mode** (`shadow: true`), all rooms owned by DLS. The brain connects, watches every light of every room, **including rooms owned by `dls`**, and computes every room as if it owned it, but its sender sends no `SET` or `CCT` on any path. Each command it would have sent goes to a would-be log instead (light, kind, value, fade, priority, transition, time) and is treated as sent for its own bookkeeping (last command, expected level), so the next decision follows on from it. (v7, M1) No light report creates a level override or a colour hold in shadow: DLS writes the lights, and a DLS write is not a hand. Every report is logged as `src=dls` (or `src=scene` inside a scene window), with the would-be level where they differ (9.5). Scene overrides, from `S` lines, are kept in memory only. (v7, M2) The scenes reach the brain because, before shadow starts, each keypad event that calls DLS's `ApplyScene` (keypad 329, events 201-204) also calls the actuator's `ApplyScene` with the same ROOM and SCENE; the actuator sends the `S` line whatever its Automation switch says (9.1). This is an added call, owner-approved like every programming change; it does nothing while the brain only logs, and at cutover (step 6.4) the DLS call is removed and the actuator call stays. The state file is never read or written in shadow mode: no save on a change, none on shutdown, none at a restart, and a restart starts from nothing. It logs, per decision: room, occupancy, target, actual level, the command it would have sent and its transition type. Pass criteria over at least one evening, night and morning: no would-be command breaks S2, S3 or S7; every difference from what DLS did is listed and explained; the daylight estimate is recorded for threshold setting. `OCC` and `PRESENCE` to DLS on port 8730 continue as in step 4.
6. **Cutover, one room at a time**: Laundry, Upstairs, lamps, Living Room. For each room, in this order:
   1. Room `enabled: false` in the YAML.
   2. Remove the room's lights from the DLS Rooms JSON (and its wake block for Upstairs).
   3. Read DLS Status and its Loki line to confirm the new room list loaded. DLS keeps the old rooms on a bad edit, which would leave the light in both systems.
   4. Rebind that room's keypad scene programming from DLS to the actuator (a Composer programming change; owner approves).
   5. Read every Composer program that touches the room's lights. No program other than the rebound scene calls may write a light DLS 2 owns (section 9.5); remove or move any that do (owner approves). The brain cannot check this itself.
   6. Set the room's owner to `brain` and `enabled: true`.
   7. Watch for 10 minutes, including the Loki writer log (9.5): no `src=unknown` line that nobody caused.
7. **Curtains. Withdrawn (owner ruling 2026-12-05, OR17 in `docs/presence-night-rewrite-spec.md`).** The curtains (Den West and Lounge) do not stay on DLS. They are in DLS 2 go-live scope as the curtain module (night-rewrite spec 7.6), and go-live retires DLS completely. CHECK 5 is withdrawn with this item.

Rollback is per room: owner back to `dls`, lights back in the Rooms JSON,
and scene programming back. The brain drops that room's saved state by itself.

The code can be written in a day. Whether it meets S1-S7 shows only over real
evenings, nights and mornings.

## 14. Tests

Stage 1 showed that green tests can hide broken behaviour when they check the
brain against its own state. These rules apply to every test below.

- **Independent judge.** The invariant checks (S1-S7) are written by a
  different author from the one who writes the brain. They judge every
  command that reaches the fake actuator against the scenario's **scripted
  ground truth**: the script's own presence, hands, scenes, phones and robot.
  They never read the brain's occupancy, overrides or other state.
- **S1.** At every scripted vacant -> present moment where the room's target
  is above 0 and the lights are below it, a command for every enabled light
  of the room must reach the fake actuator within 1 s, the first within
  300 ms. Zero commands is a failure, not a pass. The moment is the second of
  the two agreeing signals (8.1); inside the sensor night window it is the end
  of the 60 s gate. A scripted person sets PIR and radar together, so outside
  the night window the two moments coincide.
  (v7) Inside the night window the gate is enforced, not only allowed: a
  light in that room before the end of the gate is a failure, and a visit
  shorter than the gate must stay dark. The exceptions are a grace restore
  (the room was lit within the grace time before the entry) and a restart:
  a restart that covers the entry or the gate wait moves the gate to start at
  the sensor re-read after the restart (8.1).
- **S3 exemption** (v7). Commands within 3 s of a scripted entry, or of a
  walk-in moment the spec allows (gate end, re-read after a restart), are
  exempt from S3 only when they are raises (`SET` above the real level) in the
  room of that entry. Hands and scenes keep their 3 s exemption.
- **S2.** Judged against scripted presence, using the levels the lights
  actually reach (fade start, target and timing), not the sent targets. In
  any 30 s the real level may fall by at most `min(4, max(1, floor(level x
  0.15)))` points of the real level at the start of that 30 s (section 1). A
  walk-in is not exempt.
- **S4.** After every scripted hand or scene, no command to that light until
  the scripted end condition, except the night glide and vacancy that section
  6 allows. A colour command or a retry counts as a command. The check covers
  overrides adopted during the step, and the night hours. In a sensor room the
  scripted end is the room becoming `vacant`, as soon as it is reported
  clear.
- **S5.** Two replays in two separate processes give identical commands,
  priorities and fade times.
- **S6.** Every scenario is repeated with restarts at random minutes chosen
  from a logged seed. The fake actuator's `SNAP` reports the real light
  levels, not the saved command, so every row of 9.3 runs. Robot, phone and
  sensor inputs are re-sent only as the real sources would (the Roborock
  bridge on its own schedule, phones on their next poll, ESPHome sensors on
  connect). Commands are compared with the run without restarts, in order,
  across lights, with timestamps and fade times; the only allowed differences
  are delays, the two allowances of S6 (a late step recomputed to end on its
  planned mark; a real level within one drift step of the run without a
  restart) and the S6 exception.
- **The fake actuator sends `A on`** after every `AUTH` (first start and each
  restart), as the real one does, because the brain starts with Automation
  off (9.4). Tests of the switch script `A off`, or no `A` line at all.
- **An imperfect fake actuator.** It must be able to drop, delay and reorder
  reports; send a single LIFX report instead of a ramp; report `-` for a
  light; and queue commands with the gap and the two lanes of 9.1. Tests use
  each of these.
- **Lux in the simulator.** Scripted lux is ambient (daylight only). The fake
  adds the lights' own output, from the `own_light` table, before the brain
  reads it, so the daylight loop is closed in every daytime test.
- Table-driven tests on `desired()`: curves at anchors and between, weekend and workday, midsummer when sunset passes 21:00, anchors pushed to the same minute, daylight factor, both hysteresis rules, and the no-decrease rule after a restart.
- One test per row of the state table (section 5): set it, restart, check the stated behaviour. Each test checks the restored values, not only that the keys exist.
- One test per row of the transition table (section 7), including priority between rows, the 60 s split at low levels (it must end at the planned time, not before), command replacement, and colour commands. Every test asserts something.
- Property tests over random event traces for S2, S3, S4 and S7 as defined in section 1, judged as above.
- Reconcile tests for every cell of 9.3 and for lost, duplicated and reordered `L` lines; each checks when any new override ends, not only that it exists.
- Feedback tests for 9.2: a hand to the held level, a hand to an earlier target, a single LIFX report (adopted after 2 s), and a scene whose Lutron reports arrive up to 5 s **before** its `S` line: those hand overrides must be re-labelled as scene overrides when the line arrives.
- A replay harness: recorded sensor events (`/data/presence-events.csv`) plus light feedback from Loki, run twice for S5.
- **Scenario simulations, built first, before any hardware code.** The decision core (sections 4 to 8) runs against a fake clock, fake sensors and the fake actuator above. Four scripted days must pass with every command logged and checked against S1-S7: a December workday (wake ramp, Away, robot at 10:00, arrival 17:30, Dinner at 18:30, 25 minutes in the kitchen, still in front of the TV 22:50 to 23:45, upstairs); a June Saturday (bright afternoon, a 20-minute storm at 15:00, dusk after 21:00, guests until 01:00); a 03:00 two-minute visit to the Living Room; parents home all evening with the owner's phone Away. Reviewers attack these runs, not the prose.
- **Reproduction tests for the stage-1 faults.** Each fault found by the four stage-1 reviews gets its own test. Each must fail on the stage-1 code (brain at commit b712431, actuator 0.1.0) and pass after the fix. Brain:
  1. Daylight factor alternates between fallback and measurement sample by sample; lights pump.
  2. Stuck rule trips on a continuously tracked person (edge-based evidence).
  3. After `uncertain_off`, the unchanged reading starts a new `uncertain` period and relights the room.
  4. Short motion before the timeout still ends in darkness (60 s restore).
  5. Confirm retry overwrites a hand.
  6. A hand back to the held level is taken as ours; the night glide deadlocks.
  7. LIFX hand adopted from two reports with different targets.
  8. Reconcile with no saved command creates an override that never ends.
  9. Reconcile stores an off override in a `hand: level` room; no re-on follows.
  10. `on from off` runs before the re-on (level 1, then 80).
  11. Re-on restores a fixed 80 instead of the room's level.
  12. Reconcile fades a vacant room before its sensors are re-read.
  13. Restart forgets the robot; the robot light goes off early.
  14. Restart during the storm dims under a person (lux buffer not saved).
  15. Arrival swallows a walk-in that comes in the same step.
  16. Transition priority table not used.
  17. Sensor loss cannot be reported, raises no alert, and the 2-hour vacancy fade is never sent.
  18. A room whose lights are all disabled crashes the brain.
  19. A lux sensor that is not an occupancy sensor is ignored.
  20. The lux "unchanged for 30 minutes" rule flips at the 30-minute mark.
  21. A stepped fade ends early (3% at 22:30 reaches 0 at 22:33); wake reaches 15 at 06:44.
  22. Fade steps start from a Lutron target report instead of the last command.
  23. Night glide misses the curve minimum when the brain did not run then.
  24. Anchors pushed to the same minute are evaluated out of order.
  25. Colour drift skips do-not-send-blind; a dropped `CCT` is never retried; scene and wake code choose their own fade.
  26. A hand on a lamp outside its hours, adjusted later, loses its outside-hours protection.
  27. A hand during the wake stays lit after Away ends the wake early.
  28. The presence latch survives a restart that spans 04:00.
  29. The stuck timer is not saved: a restart in `clearing` or `uncertain` changes the outcome.
  30. A DLS-owned room receives a scene command.
  31. An assumed-room light at 0 gets drift instead of `on from off`.
  32. A hand-off in `uncertain` in a `hand: level` room is ignored.
  33. A degraded room skips the night glide.
  34. One bad profile rejects the whole config.

  Actuator:
  1. A nil return from `CreateServer` counts as success; a failed listener is never retried.
  2. One unreadable light fails the whole `SNAP` or `WATCH`.
  3. Any connection-status edge drops the brain.
  4. The priority lane sends in reverse order; `CCT` cannot take `P`, so a `SET P` overtakes its `CCT`.
  5. A LIFX variable blank at `WATCH` is never re-probed.
  6. The Loki stream and beacon collide with the old DLS driver.
  7. A silent brain or an unauthenticated socket is never dropped.
  8. `\r\n` lines fail; an empty line or a second `AUTH` gets the wrong answer.
  9. The first command at an idle queue waits one gap; a timer failure answers out of order.
  10. Error writes are not deduplicated and lose their text.
  11. Feedback prints `40.0` on Lua 5.4 and unrounded values.
  12. `A` is not sent after `AUTH`.
  13. No `PACKAGE_NAMES` entry; Brain Token is not a password property.
- **Round-3 judge items** (version 6; `tests/judge/test_judge_r3.py`, mapped in
  `tests/judge/JUDGE-R3-REPORT.md`). Each must fail on the round-2 brain
  (85715c4) and pass after the fix:
  1. Shadow mode computes `dls`-owned rooms, sends nothing, keeps overrides in memory and never writes the state file.
  2. Automation is off until the first `A on`.
  3. No `SET` or `CCT` while Automation is off, on any path, including a brain restarted while it is off.
  4. The state file is written at most once a minute over an hour of lux sampling.
  5. A hand during the end fade follows the room's `end_fade_raise` (bedroom stays; shared room holds 1 h then fades; below the line the fade continues).
  6. A walk-in after a restart uses a median, never a single lux sample.
  7. A colour change by hand holds that lamp's colour until the next morning while its level stays automatic.
  8. Lights-on needs PIR and presence to agree: PIR alone does not light, presence alone does not light, both within the window do (S1 from the second).
  9. First start: light on in an occupied room is a hand override (night glide applies); light on in a vacant re-read sensor room fades; light off is ours at 0, so a walk-in works.
  The night 60 s gate (owner decision 5) changes S1 at night for the round-2
  judge (its night visits expect a light within 1 s): the judge's S1 check
  now accepts, inside the sensor night window, a light within 300 ms / 1 s of
  either the entry or the end of the gate, and needs none for a visit shorter
  than the gate (JUDGE-R3-REPORT.md).
- **Actuator, version 6:** `SET`/`CCT` while Automation is off answer `ERR <seq> OFF` and never reach a device (c4sim suite).
- **Round-4 judge items** (version 7; `tests/judge/test_judge_r4.py`, mapped
  in `tests/judge/JUDGE-R4-REPORT.md`; actuator items in
  `tools/c4sim/tests/dls_actuator_r4_test.lua`). The harness gains: `OK`/`ERR`
  answers from the fake actuator (`Rig(acks=True)`), a periodic non-reconcile
  `SNAP` (`Rig(periodic_snap_s=60)`), a link drop and reconnect without a
  brain restart (`Rig.link_down`, `Rig.link_up`), writes by the old DLS that
  are not hands (`Rig.dls_write`), stepping at the core's `next_deadline`, and
  the shipped great-room layout (bar EPP only) as a judge config.
  1. Night gate enforced: no light before the gate end; a pass shorter than the gate stays dark (T1).
  2. Night gate restarts when the radar drops.
  3. A restart during the night gate wait does not light the room early.
  4. The night walk-in leaves within 300 ms of a gate end that falls between ticks.
  5. PIR held high, radar rising more than `agree_window` later, lights the room (M3); a PIR that fell earlier does not; a radar onset long before the PIR does not.
  6. Stuck-static guard: a latched presence on one of two sensors does not hold the room lit (`static_trust`).
  7. Evidence policy for a sensor without tracking: its PIR keeps a still person lit at night.
  8. Optional outdoor lux: a walk-in without room lux uses the station, not the sun.
  9. `LinkDown`: nothing is sent while the link is down, and nothing the brain computed during the gap is read as a hand after the reconnect (M4).
  10. `ERR OFF` is handled as `A off` (M5).
  11. `ERR BUSY` twice: the refused command is not read as a hand by the next periodic `SNAP` (M5).
  12. `A on` walk-in after a reconnect waits for the reconcile `SNAP`: a hand made during the gap is kept; a dark room is still lit (M6).
  13. Shadow: DLS's own writes are `src=dls` and are not overrides; the would-be log keeps following the curve (M1).
  14. Shadow: a scene creates scene overrides in memory; the would-be log respects them (M2).
  15. A state file that cannot be written or read does not crash the brain; a bad file gives an alert and first-start rules.
  16. A "not responding" alert clears when the light responds again.
  17. Config: `entity` refused; scene keys with spaces refused; `PACKAGE_NAMES` has `dls-actuator`.
  18. The four scripted days pass S1-S4 and S7 on the shipped great-room layout (T4).
  19. S3 exemption narrowed to raises in the room of the entry (T2, judge self-test).

  R3-01 is amended for v7: its check that a hand on 478 stops the would-be
  commands is removed (a hand in shadow is `src=dls`, 9.5); item 14 checks the
  in-memory scene hold instead.
- **Logs and reports come from the committed code.** Scenario logs and build reports are regenerated from the commit under review, and every report states the commit it describes. A log older than the commit is not evidence.
- The 26 existing presence tests stay. The 41 DLS simulator suites retire with DLS; the incidents they encode were replayed through this design in the audit, and each one that could still happen has a rule here (confirm and retry, check before write, degraded sensors, robot latch, hand scope, grace across a curve change).

## 15. Hardware checks

**Done 2026-12-02** (Upstairs 337, Table Lamp 482, Laundry 568; all restored):

- Lutron reports one level event per command, carrying the target, in the same second. No intermediate values.
- A 60 s `RAMP_TO_LEVEL` glides on Lutron: Laundry 0 -> 80 over 60 s, lux rose steadily from 1.4 to about 38 with no jump. Longer single ramps are untested and not used. The wake failure of that morning used the separate LEAP `Fade Dimmer` command.
- LIFX proxies advertise a 60000 ms ceiling for brightness and colour fades. That is why a 30-minute ramp reached a bulb as an instant change on 2026-11-18.
- LIFX exposes target brightness (1110), ramp time left (1121), current and target colour temperature (1202, 1212) and its range (1300; lamp 482 is 2500-9000 K).
- `SET_COLOR_TARGET` works: lamp 482 moved from 3010 K to a reported 2710 K.

- Composer programming read (check 6): keypad 329 events 201-204 call DLS `ApplyScene` with ROOM `Downstairs`; no programming uses DLS events.
- Live sensor tests (sensors, not loads): EPP tracking does not track the cats, still or moving; EPP PIR fires on the cats and sees into the kitchen and den. The great room keeps only the bar EPP; the master bedroom has its own EPP; the laundry has the EP1 (section 8.1).
- Master bedroom night calibration, bedroom EPP against 337 (section 4.2).

**Still to do:**

| # | Check | Decides |
|---|---|---|
| 1 | A TCP connection to a Control4 server socket stays up for hours | one connection, or polling |
| 2 | Shortest safe gap between device commands | S1 for rooms with several lights |
| 3 | What variables 1001 and 1110 do when a LIFX lamp is changed in its own app (one report or several), and during our ramp | LIFX hand detection |
| 4 | Lowest level at which each Lutron load lights (`min_on`); the laundry lux sensor can measure 568 | wake and dusk first step |
| 5 | Withdrawn 2026-12-05 (curtains move to DLS 2, step 13.7) | n/a |
| 7 | ESPHome lux units against the Control4 variable units | thresholds |
| 8 | Night own-light table for the Living Room; lamp and TV light reaching the bar EPP | daylight factor |
| 9 | Format of LIFX variable 1300 (kelvin range) on each colour lamp | the `R` line (9.1) |
| 10 | On the EA-1: the order of connection-status edges against data, whether a second client is accepted while the first is open, and what `C4:CreateServer` returns on success | session handling (9.1), server lifecycle (11) |
| 11 | The controller's Lua version is 5.1 (read `_VERSION` into the actuator's log at load) | number printing, c4sim runs |

Checks 7, 9 and 11 are reads (5 is withdrawn). 1 to 4 need the actuator or send commands. 10
needs the actuator loaded but sends no light command (the connection-only test).

## 16. Owner decisions

Answered 2026-12-02:

1. **Weekend mornings** start at 08:00.
2. **Lights turned off by hand while you stay in the room** stay off until you leave. They do not come back at dusk.
3. **Laundry switch.** Presence owns on and off: switching the light off while standing in the room turns it back on.
4. **Lamps while Away.** Presence wins: if the phone reads Away but someone is in the Living Room, the Downstairs lamps behave as if Home.

Answered 2026-12-03:

5. **Night lights-on waits for sustained presence.** Inside the sensor night window a dark room lights only after 60 s of presence (8.1). A short pass at night stays dark.
6. **Automation starts Off**, in the brain as well as the actuator, and both refuse to move a light while it is off (9.4).
7. **A room's owner defaults to `dls`** (section 10): a room is the brain's only when its config says `owner: brain`. *Superseded 2026-12-05 (spec v4.4 OR25): `owner` is removed; one whole-house switch.*
8. **A colour changed by hand stays** on that lamp until the next morning; DLS keeps the brightness, on and off and fades (section 6).

Rulings on the round-2 judge's ten questions (2026-12-03) are written into the sections they concern: S2 on the real level (1), entering is not a request (7, 8.5), retry lane and fade (7), periodic SNAP (9.1, 9.2), hand during the end fade (6), LIFX value equal to our command (9.2), own light per room (4.2), `off_delay_held` in S4 (6, 14), first start (9.3), recomputed steps (5, 7, S6).

## 17. Owner decisions already recorded, kept as rules

- Room occupancy outranks house Away. A room that empties while Away turns off normally.
- Living Room: no vacancy delay, 60 s fade off, 3 s walk-in fade, night walk-in about 5%.
- At 23:30 an occupied room glides down; it is never switched off under someone. Downstairs is finished fading by midnight.
- Night is presence-only.
- Small rooms: off about 1 minute after vacancy; fixed walk-in level, 80% by day and 20% after 21:00; a hand changes brightness only.
- The LIFX lamps are not presence-based.
- A manual or scene level holds until the room empties. A lamp turned on by hand after the room's hours stays on until turned off by hand.
- "Off" does not hold for a long fixed time.
- The robot may light the laundry while Away; robot light is never a hand and never outranks people.
- Arrival lighting after dark, no minimum Away time.
- Dim-to-warn stays dropped.
- Cats roam the great room at night: PIR ignored at night on those sensors, 10-minute stuck rule, and (version 6) 60 s of sustained presence before a dark room lights at night.
- Wake: 15% by the 06:45 alarm, gentle 30-minute rise, off about 07:45. Upstairs capped at 40% (light 337 at 30%).
- Guest bedroom lamp on in the evening.
- Keypad scenes Max / Dinner / Evening / Off (buttons 1007 / 999 / 1003 / 995) keep working.
- Local control preferred; no Home Assistant; no paid drivers.
- At night (from `night_glide_from` until `wake`) the lights go off a few minutes after someone leaves: Living Room 3 minutes. The 20-minute Living Room delay above is the daytime one. (Given with the version 5 rulings, 2026-12-02.)

## 18. Risks that remain

1. **A latched sensor now costs an hour of dim light** instead of risking lights off under a person (section 8.1). If ghost targets turn out to be frequent, that hour shows up as lights left on low; the fix is at the sensor (zones, range) or a second sensor. A ghost target that the sensor keeps *tracking* counts as motion evidence, so it holds the room lit until the sensor drops it; the same sensor fix applies.
2. **Unsensed space.** The kitchen and dining area have no sensor. Twenty minutes there reads as an empty Living Room.
3. **Daylight thresholds** are placeholders until a day of shadow data exists. Wrong values give a level that is smoothly and consistently wrong.
4. **liesa is a single point.** If the brain dies with lights on, nothing turns them off until it is back.
5. **Low-end behaviour** is unmeasured (check 4).
6. **`assumed` rooms are guesses** by definition. Each sensor added removes one.
7. **Not every line of the old driver was read.** The audit replayed the changelog's incidents; a guard added for an unrecorded reason could still be lost.
8. **This document has not met hardware.** Expect a tuning week. A fix that changes a number in a profile is the design working. A fix that needs a new remembered flag is a design change: it goes into the state table first, or it does not go in.

9. **A person still for over 70 minutes at night** with no motion evidence at all would see the lights go off (10 minutes to `uncertain`, 60 more to off). Tracked targets count as evidence on an EPP, so this needs the sensor to lose the target entirely. `uncertain_off` can be raised. On a sensor without tracking (FP300) it depends on the PIR (risk 17).
10. **Three audits of the prose and four reviews of the stage-1 code each found faults.** More remain. The scenario simulations in section 14, judged against the script, exist to find them before any light is touched.
11. **Upstairs has no sensor.** Its lights end at 22:30 with the room's hours, even if someone goes up later. A hand-on after 22:30 stays on until turned off by hand (section 6). A sensor upstairs removes this.
12. **Guests after midnight get the night level** (about 5% in the Living Room) unless someone presses a scene. The scene is then held and joins the night glide from the time it was pressed.
13. **A scene-held lamp keeps its colour.** No colour command reaches a held lamp (section 6), so a lamp held from Dinner at 18:30 keeps its 18:30 colour until the room empties or the hours end.
14. **No off delay.** The Living Room fades off as soon as the sensors clear, so a person who steps into the unsensed kitchen comes back to a dark room. At 23:45 that means a walk-in at the night level, which at night comes after the 60 s gate.
15. **A minute of darkness at night** (owner decision 5). Walking into a dark room inside the sensor night window, the light comes after 60 s of presence. That is the price of keeping the cats out; a grace restore is not gated.
16. **Two signals to light a room.** A person who enters so slowly that the PIR does not fire, or stands outside the PIR's view, gets no walk-in until the PIR sees them. How often that happens is not measured; shadow mode logs every presence that came without a PIR.
17. **FP300 rooms have only PIR as motion evidence.** With `night_pir: ignore` they would have none at night and a still person would go dark after 70 minutes (risk 9). The default is to keep their PIR at night; the cats can then hold such a room lit, and could light it too if the FP300's presence sees them (no tracking to tell them apart). A cat test on the first FP300 decides.
18. **Up to 60 s of state can be lost in a crash** (section 5). Reconcile against the real lights covers it; the cost is at most a hand from the last minute being re-detected as a hand at reconcile.
19. **A colour set by hand stays all evening** (owner decision 8), even if the lamp is later turned off and on again; it clears at the next wake time.
20. **Shadow mode cannot see hands** (v7). In shadow every report is `src=dls`, so after a real hand the would-be log keeps following the curve where the brain, in charge, would have held the light. Each such difference shows in the shadow review as a would-be command after a report nobody explained by DLS; the review explains it from the owner's memory of the evening. Scenes are seen (M2), hands are not.
21. **A restart during the night gate costs up to one more gate** (v7). The gate starts again at the re-read, so a person who came in 50 s before a restart waits up to 110 s for the light. Restarts at night are rare; lighting early would break owner decision 5.

## 19. Research used

- Brown et al. 2022, PLoS Biology: https://pmc.ncbi.nlm.nih.gov/articles/PMC8929548
- Colour temperature as a weak predictor of melanopic content: https://pmc.ncbi.nlm.nih.gov/articles/PMC9684473
- US DOE, blue-light characteristics by LED colour temperature: https://www.energy.gov/eere/ssl/articles/selected-blue-light-characteristics-various-outdoor-lighting-sources-equivalent
- Lutron measured vs perceived light (secondary copy): https://manuals.plus/m/e3c584d72401948f27d455e9e75ddb46feb491caaa88e9305c3e0c12ec369e28
- Lutron dimmer fade options: https://assets.lutron.com/a/documents/048847_eng.pdf
- Slow dimming going unnoticed to about 30% (secondary summary; it concerns dimming, not raising): https://www.facilitiesnet.com/facilitiesmanagement/article/Research-Finds-Occupants-Dont-Perceive-Changes-in-Lighting-Quality-as-Lights-Dim--3399
- Dawn simulation, 30-minute ramps: https://pubmed.ncbi.nlm.nih.gov/23841684/
- Open- and closed-loop daylight sensing: https://www.lrc.rpi.edu/programs/nlpip/tutorials/photosensors/feed.asp
- Presence lighting research 2026-11-26 (Notion) and the lux diagnosis of 2026-12-02 (shared memory).

Several were read as summaries. They set defaults; none is load-bearing.
