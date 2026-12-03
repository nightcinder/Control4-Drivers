# DLS 2 — rewrite specification

Status: version 5, 2026-12-02. Stage 1 was built from version 4: the brain's
decision core with a four-day simulator (commit b712431) and the actuator driver
0.1.0. Four independent reviews blocked the brain and cleared the actuator only
for a connection-only test. Most faults came from rules this document left open
or got wrong (daylight fallback flipping sample by sample, a stuck rule that
tripped on a tracked person and looped, retries and reconcile that overrode a
hand, an unordered priority lane), and the tests could not see them because they
judged the brain against its own state. Version 5 closes those rules and
rewrites section 14 so tests judge against the scenario script. Versions 1 to 4
and their three prose audits are in git history.

Markers used below:

- **CHECK n** — a fact about the hardware that must be measured (section 15).
- Owner choices are settled; they are listed in sections 16 and 17.

## 1. Goal and acceptance rules

Nobody should be able to tell the lighting system exists: never too bright,
never too dark, no visible steps, no surprises. It must work today with two
sensor rooms and grow as sensors and Lutron loads are added.

| # | Rule | Testable definition |
|---|---|---|
| S1 | Walk into a dark room and the lights rise at once | First command leaves the brain within 300 ms of the sensor event; every light in the room is commanded within 1 s. Nothing in sections 7 or 9 may delay a walk-in or a grace restore. |
| S2 | Lights never go off or drop under a person | While a room's occupancy is `people`, `clearing` or `uncertain` (section 8.1), the brain sends no level 0 and no decrease larger than one drift step, except at a human's request. Daylight may lower a light to `min_on`, never to off. |
| S3 | Automatic changes while occupied are too slow to see | No drift command changes a light by more than the larger of 1 point and 15% of its current level, and never more than 4 points, per 30 s. |
| S4 | A touch wins and stays | After a hand or scene is detected on a light, the brain sends that light nothing except the commands section 6 names (night glide, vacancy), until the override ends. No colour command either, and no retry of a command sent before the touch. |
| S5 | Same conditions, same level | `desired()` is deterministic in its listed inputs (section 4). Replaying a recorded day twice, in two separate processes, gives identical commands, priorities and fade times. |
| S6 | Restarts are invisible | A restart causes no command of its own. The commands sent after a restart are the ones that would have been sent without it, at most delayed. The one exception: fading a vacant sensor room that is found lit, and only after its sensors have been re-read (section 9.3). |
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
arrival triggers ┘         one YAML config, one state file
```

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
| Either side restarts | Reconnect, snapshot, reconcile (section 9.3). No visible change (S6). |

## 4. The target: `desired(light, now)`

Inputs, all of them: the clock, the config, the room's occupancy record, the
room's daylight factor, the state file, and for colour lamps the kelvin range
the lamp reports (section 9.1). Output: a level 0-100 (integer, rounded
half up) and, for colour lamps, a colour temperature.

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
  existing `HOME_LAT` / `HOME_LON`. The old cloud-cover lookup is dropped.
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
  dims the room.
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
  `bright: 12`, own-light table `[[0,0],[25,1.7],[50,5.1],[100,13.3]]`. These
  are placeholders: shadow mode logs the estimate for a full day and they are
  set from that. **CHECK 8**: repeat the table at night, and see how much lamp
  and TV light reach that sensor.

## 5. State: every remembered thing, in one table

Anything that changes what the lights do across a restart must be in this
table. A builder who needs to remember something else that affects behaviour
stops and asks; it is a design change.

Persisted items live in `/data/dls-state.json`, written atomically (temp file,
rename) whenever one changes. The brain drops state for any room it does not
own in the config, so a rollback needs no hand edit of this file.

| State | Purpose | Persisted | After a brain restart |
|---|---|---|---|
| Override per light: level or off, kind (hand, scene, hand-on outside hours), set time, glide baseline | S4, night glide | yes | Kept exactly as saved. Reconcile does not touch an overridden light |
| Last level command per light: start level, target, sent time, fade end, transition type | ours-or-hand, reconcile, expected level, next fade step | yes | Used by the reconcile rule (9.3) |
| Last colour command per colour lamp: kelvin, sent time | colour drift, colour confirm | yes | Kept |
| Occupancy per room: vacant / clearing / people / uncertain / robot / wake, since when, the off delay chosen on entering `clearing`, and when `people` was last true | gating, off delay, effectively Home | yes | Sensor rooms re-read their sensors within 30 s; until then no on or off is sent to that room and reconcile fades nothing there |
| Stuck timer per sensor room: time motion evidence was last fresh, and whether the stuck rule has tripped this visit | stuck rule (8.1) | yes | Kept. The timer keeps counting from the saved time |
| Vacancy snapshot per room: time, levels, overrides, curve level | grace restore | yes, 150 s life | Used if still within grace |
| Walk-in level per room (`fixed_while_occupied`) | level stays put for the visit; re-on level | yes | Kept while the visit lasts |
| Robot presence per room: in the room or not, since when | robot light | yes | Kept until the Roborock bridge is re-read at start (below) |
| Robot dark latch, and robot-gone time, per room | robot light | yes | Kept |
| Arrival end time per room | arrival lighting | yes | Honoured until it passes |
| Wake early-end per room: fade start time and level, when Away cut a wake short | 5-minute fade | yes | Fade continues from the clock |
| House Home/Away, its debounce timers, and the presence latch (8.2) with the time it was set | assumed rooms, arrival | yes | Existing rules. The latch is cleared on start if a 04:00 has passed since it was set |
| Degraded flag and start time per room | sensors lost (8.4) | yes | Kept. The 180 s countdown to degraded is not saved; it starts again at the first re-read that finds every sensor unknown |
| Lux sample buffer per room: value and time of each sample | 5-minute median | yes | Samples older than 5 minutes are dropped. Until 3 samples exist the factor may not cause a decrease (4.2) |
| Daylight on-from-off timer per room | 3-minute rule | no | Restarts from zero |
| Latest report per light: level, target, kelvin | do not send blind, expected level | no | Rebuilt by the first snapshot |
| Kelvin range per colour lamp | colour clamp | no | Rebuilt from the `R` lines after `WATCH`; no colour command until known |
| Inputs: sensor readings, phone states, robot state | everything above | no (robot presence is also saved, above) | Re-read from their sources at start: ESPHome sensors on connect, phones from UniFi and Life360, the robot from the Roborock bridge. Until a source answers, its saved state stands and its rooms get no on or off |
| Link and sender bookkeeping: boot id, event number, command sequence numbers, retry count, off-retry timer, pending colour confirm, drift tick per light, pending re-on, 5 s scene window, pending LIFX second report and its 2 s timer, Automation switch | transport | no | Reset on connect, followed by a snapshot. A pending re-on is re-derived: a `hand: level` room that is occupied with its light off gets the re-on again |
| Light not-responding flag | alerting | no | Re-detected |

Wake ramps, curve glides and stepped fades are functions of the clock: after a
restart the brain computes where the ramp should be now and continues by the
normal transition rules.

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
| `assumed` | a hand: after `hold` (default 4 h) or at the end of the room's hours, whichever is first. A scene: at the end of the room's hours | at the end of the room's hours |

- **The night window** runs from the profile's `night_glide_from` until `wake`
  the next morning (23:30 to 06:45 on a workday). It governs three things:
  the night off delay (8.1), `off_delay_held` (below) and the night glide.
  After midnight the window is the one that began the previous evening. A
  profile without `night_glide_from` has no night window.
- **A held room waits longer before it empties.** While a light in a sensor
  room is held **on** by a level override and the time is outside the night
  window, the room's off delay is `off_delay_held` (living: 60 min) instead of
  `off_delay`. Dinner scene, 25 minutes in the unsensed kitchen, back to the
  same scene. Off overrides use the normal `off_delay`, so pressing Off and
  leaving does not keep the room "held". Inside the night window every room
  uses `off_delay_night`, held or not, so a late-night scene does not burn
  after bed.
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
  keeps this kind. Changing a light that the brain had on, during the room's
  hours or its end fade, is an ordinary hand override that ends at hours end.
- When a **sensor** room with overrides becomes `vacant` its lights fade off
  like any other and the overrides are cleared.
- In an **assumed** room an override ends only by its row in the table above.
  A Home/Away edge or the end of effective Home fades the room's automatic
  lights and leaves overridden lights alone.
- House goes Away: overrides in `vacant` sensor rooms are cleared.

**Grace restore.** When a room empties the brain saves a snapshot and fades off
over 30 s. If someone is seen during that fade or within 120 s after it, the
snapshot is restored with a 1 s fade and its overrides are re-adopted. If the
curve has moved more than 10 points since the snapshot, the current target is
used instead of the saved automatic levels.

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
| grace restore | room goes vacant -> people within the grace window (section 6) | 1 s, priority lane |
| walk-in | room goes vacant or robot -> people outside the grace window, target above 0. People arriving in a robot-lit room is a walk-in to the people level even when that is lower than the robot level | `fade_in` (2 s living, 1 s utility). Sent from the sensor event, not the 1 s tick, on the priority lane. |
| re-on | `hand: level` room switched off while `people` or `uncertain` | 1 s to the room's current level (section 6), sent 2 s after the hand-off |
| scene | keypad scene | 2 s for the lights the brain moves |
| arrival | house Home edge after dark, room not already occupied | 3 s |
| robot on / off | robot arrives in a dark room / robot gone 90 s | 2 s / 30 s |
| people to robot | last person leaves, robot still in the room, off delay over | 30 s to `robot.level` |
| vacancy | room becomes `vacant` (off delay over, `uncertain_off` over, degraded timed out), and a lit vacant sensor room found at reconcile after its sensors are re-read | 30 s. Sent when a degraded room times out, although a degraded room otherwise gets no on or off (8.4) |
| wake | section 8.3 | defined there; ends early with its own 5-minute fade if the house goes Away |
| hours start | an `assumed` room's hours begin while effectively Home | `start_fade` (default 10 min), stepped |
| hours end | an `assumed` room's hours end | `end_fade` (lamps 30 min, bedroom 5 min), stepped |
| Home / Away edge | an `assumed` room gains or loses occupancy from the house state; `away_lamp` on (at sunset) and off | 3 s on, 60 s off |
| on from off | room occupied (sensor or assumed), light at 0, target above 0 (dusk). Never in a `hand: level` room while a re-on is due | one step to the light's `min_on` over 30 s, then drift |
| drift | room occupied, target moved; override hold expired; night glide of held lights; colour temperature | every 30 s one step, sent as a 30 s fade (below) |

- **Colour.** Whenever a colour lamp is turned on from 0 by any transition, its
  colour command (1 s) is sent immediately before its level command, in the
  same lane: when the level command carries `P`, the colour command carries
  `P` too, so the actuator's first-in, first-out lanes keep the order. While a
  lamp is on, colour drifts on its own 30 s tick, at most 50 K per step, with a
  50 K dead band, whether or not the level is moving. Colour commands follow
  the same confirm, do-not-send-blind and retry rules as level commands, take
  their fade from this table like every other command, and are never sent to
  a held lamp (section 6) or to a lamp whose kelvin range is unknown (4.1).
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
  grace restore, re-on, scene, arrival and vacancy never wait for this.
- **Confirm.** After a command a matching report must arrive within 5 s. If
  not, the same command is sent once more with the time remaining; a second
  miss marks the light not-responding, alerts once, and retries off commands
  every 5 minutes. Only the newest command per light is tracked.
- **Every send is checked at send time.** Every command path, including the
  confirm retry, the 5-minute off retry, reconcile and every later step of a
  stepped fade, checks the override and occupancy rules at the moment it
  sends, not when it was planned. A retry for a light that has since been
  taken by a hand or a scene is cancelled, not sent. A retry for a room whose
  occupancy no longer calls for that level is cancelled.

## 8. Occupancy

One record per room: `vacant`, `clearing`, `people`, `uncertain`, `robot` or
`wake`, plus since when. `people` outranks everything; then `clearing` and
`uncertain`, then `robot`, then `wake`.

### 8.1 Sensor rooms

The existing tracker's sensing is kept: any sensor in the room seeing presence
makes it `people`, and the great-room EPPs (`night_pir: ignore`) ignore their
PIR inside the sensor night window. The sensor night window (23:00-07:00) is a
sensor rule, separate from the lighting curves and from the night window of
section 6. mmWave occupancy, not PIR, triggers walk-in at all hours.

A room that the tracker reports clear becomes `clearing`: lights, overrides
and S2 are all unchanged, exactly as if still occupied. The off delay is
chosen when the room enters `clearing`:

- inside the profile's night window (`night_glide_from` until `wake`, section
  6): `off_delay_night` (living: 3 min). Owner rule: at night the lights go off
  a few minutes after someone leaves. A profile without `off_delay_night`
  uses `off_delay`;
- otherwise, while a light is held on by a level override: `off_delay_held`
  (living: 60 min);
- otherwise `off_delay` (20 min living, 60 s utility).

After that delay in `clearing` the room becomes `vacant` and fades off. Any
presence during `clearing` returns it to `people`. `desired()` is 0 only for
`vacant`. A restart during `clearing` resumes the same countdown from the
saved time with the saved delay. Room occupancy outranks house Away.

**Motion evidence** is level-based, not edge-based. While any motion (PIR) or
tracking input of the room's sensors is true, evidence is fresh, by day and by
night; the stuck timer does not run. It starts when the last such input goes
false. Inside the sensor night window, PIR on a sensor marked
`night_pir: ignore` is not evidence; its tracking input still is. A person who
is tracked continuously never trips the stuck rule.

**The stuck rule no longer switches lights off.** Today, a sensor that shows
presence with no motion evidence for 10 minutes at night (240 by day) is
treated as stuck and the room is marked empty. That cannot tell a latched
sensor from a person sitting still, and would fade the lights off under
someone watching TV. In DLS 2 a stuck trip makes the room `uncertain`:

- the lights keep following the curve (after 23:30 that is the slow glide to
  the night level), and S2 still applies;
- any motion evidence returns the room to `people` at once. There is no
  sustained-motion wait on the lighting side. The tracker's 60 s
  sustained-motion restore is not used for lighting decisions; the cats are
  kept out by ignoring night PIR on the great-room sensors;
- a sensor that reports clear moves the room to `clearing`, with the off
  delay chosen as above;
- after `uncertain_off` (default 60 min) in `uncertain` with no evidence, the
  room becomes `vacant` directly and fades off; no further off delay runs.
- The stuck time (`sensor_night.stuck`, 10 minutes) applies inside the sensor
  night window and 240 minutes outside it, counted from the moment evidence
  stopped being fresh.

**After `uncertain_off` the visit is over.** The room is `vacant` and the
stuck trip is cleared for that visit. The same unchanged sensor reading does
not start a new `uncertain` period and does not relight the room. A new visit
begins only when the sensor reports clear and then presence again, or on fresh
motion evidence. Until then the room stays `vacant` and dark even though the
sensor still says presence.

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

Adding a sensor later changes `source: assumed` to `source: sensor`, adds the
sensor name and removes `hours`. Nothing else.

### 8.3 Wake

A `wake:` block makes a room occupied by `wake` from `wake - ramp` to
`hold_until` on its listed days while effectively Home, regardless of the
room's hours. Level during the ramp is `level x (elapsed / ramp)`. For
Upstairs that is 15 one-point steps, one every 2 minutes, each a 60 s fade.
Each step's fade ends on its 2-minute mark, so the last one ends at 06:45 and
the light reaches 15% at the wake time, not a minute before. It is fifteen
small steps, not one continuous glide. It holds to 07:45, then fades out as
five 60 s steps of 3 points. A hand during the wake is an override until
`hold_until`. If the house goes Away and the wake ends early, an override
made during the wake still ends at `hold_until`, and the light then fades off
as a vacancy transition; the early end does not cancel that. After a restart
the brain continues from the level the clock says, by the reconcile rule.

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
  for one off delay. Real presence takes over if it appears; otherwise the
  room fades off. Away needs 5 continuous minutes of not-home, which limits
  flapping. A room where presence arrives in the same step as the Home edge
  gets a walk-in, not an arrival (section 7).
- **Robot.** When the robot enters a vacant room, darkness is judged once
  (`lux < robot.dark`) and latched for the visit: dark gets `robot.level`,
  otherwise no light. When the robot enters a room that is already occupied
  (`people`, `clearing` or `uncertain`), the dark latch is set true without a
  lux reading, because the room's own lights would spoil it. If a person
  arrives the room goes to the people level by walk-in, even when that is
  lower than `robot.level`. If the person leaves and the robot stays, the
  room goes to `robot.level` over 30 s (it was lit; staying lit for the robot
  is harmless). Robot light never creates an override. The robot may light a
  room while the house is Away.
- **Restarts.** Robot presence is saved (section 5). Robot presence, phone
  states and sensor readings are inputs: after a restart the brain re-reads
  them from their sources (the Roborock bridge, UniFi and Life360, the ESPHome
  sensors) or has them re-sent. It never assumes the robot has left because
  the brain restarted.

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
SET <seq> <id> <level> <ms> [P]    -> OK <seq> when sent to the device | ERR <seq> RANGE|LIGHT|BUSY|REPLACED
CCT <seq> <id> <kelvin> <ms> [P]   -> OK <seq> when sent to the device | ERR <seq> RANGE|LIGHT|BUSY|REPLACED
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

### 9.2 Ours or a hand

Each report is compared with the brain's **last** command to that light and
with nothing else: not older commands, not the override's held level. A hand
that lands on an earlier target, or on the same value as the light's held
level, is still a hand. It replaces the override with a new set time and a
new glide baseline (section 6).

- **Lutron** sends exactly one report per change, carrying the final level.
  A report equal to the last command's target is ours. Any other report is a
  hand, at once, on that single report. (Version 2 waited for a second report,
  which on Lutron could take up to 60 s.)
- **LIFX** reports its own target. A target equal to the last command's target
  is ours, whatever the level is doing mid-ramp. A different target is
  adopted as a hand after a second report shows the same target, or after 2 s
  with no report that contradicts it, whichever comes first. A report with a
  third value restarts the wait with that value. LIFX reports ramp progress
  every second, so this costs one or two seconds. **CHECK 3** confirms on
  hardware how a change made in the LIFX app appears.
- A report with level `-` is neither ours nor a hand (9.1).
- **Scenes and report order.** Reports for a room that arrive within 5 s
  after its `S` line belong to the scene (the Lutron keypad moves its own
  loads). Reports can also arrive before the `S` line. When the `S` line
  arrives, any hand overrides created in that room in the 5 s before it are
  re-labelled as scene overrides, with the scene's time as their set time.
- A colour command is confirmed by a report whose kelvin is within 50 K of it.

### 9.3 Reconcile after a restart or reconnect

The brain takes a `SNAP` and compares each light with its **saved last
command**, not with the target of the moment. Reconcile sends commands through
the sender like every other path, so every command it sends is checked at send
time (section 7). `robot` counts as occupied here.

| Light | Then |
|---|---|
| has a saved override | Nothing. The override stands as saved, whatever the light reports. |
| reports `-` | Nothing until a real level arrives; then this table applies. |
| no saved command for this light, in any room type | Leave it alone and create no override; until it is adopted the brain sends it nothing. The brain adopts it at the room's next vacancy (sensor room: it fades off with the room) or at the next hours end (assumed room: it fades with the hours end). |
| reports the saved last command's target (Lutron: level; LIFX: target, variable 1110) | The light is where the brain left it. Carry on: the next drift, wake or hours step moves it toward the current target by the normal rules. |
| differs, `hand: level` room that is `people` or `uncertain`, light off | Not stored as an off override. The re-on is derived and sent (section 6). |
| differs, room `people`, `clearing`, `uncertain`, `robot` or `wake` (other cases) | A hand moved it while the brain was away: new override, send nothing. |
| differs, sensor room `vacant` | Wait until the room's sensors have been re-read after the restart. If the room is still `vacant`, fade to target (normally off) as a vacancy transition. If it is occupied, the row above applies. |
| differs, `assumed` room not occupied, saved target 0, light now on, outside the room's hours | A hand turned it on outside hours: record a hand-on-outside-hours override and leave it. |
| differs, `assumed` room not occupied, any other case | An ordinary hand override that ends at the room's next hours end. |

A brain that restarts at 06:25 in the middle of the wake ramp finds light 337
at the 5 it last commanded and continues to 6, 7, 8. Version 2 compared with
the current target and would have frozen the ramp as a "hand".

### 9.4 The Automation switch

The actuator has a property and two commands, Automation On and Off, usable
from Composer programming and Navigator. Off: the brain keeps computing and
sends nothing. Each room also has `enabled:` in the config. A new actuator
instance starts with Automation Off, so nothing moves until it is switched on
on purpose. Navigator reaches the switch through Composer programming that
calls the two commands; the actuator has no Navigator tile of its own.

### 9.5 Logging: who wrote each light

For every light report the brain logs one line to Loki with the light id, the
level and the writer: `src=dls` (a report that matches the brain's last
command), `src=scene` (a report the scene rules of 9.2 assign to a scene) or
`src=unknown` (a hand, or any writer the brain cannot attribute: Composer
programming, voice, the app, another driver). An `unknown` write raises an
alert only when it lands in a `vacant` sensor room or while the house is Away;
elsewhere it is an ordinary hand and is only logged.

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
wake: { workday: "06:45", weekend: "08:00" }
home_if_occupied: [living_room]

profiles:
  living:
    hand: full
    daylight: true
    off_delay: 20m
    off_delay_held: 60m
    off_delay_night: 3m
    uncertain_off: 60m
    fade_in: 2s
    night_glide_from: "23:30"
    curve: [["00:00", 5], ["wake-30", 5], ["wake", 30], ["sunrise+120", 70],
            ["sunset", 70], ["sunset+60", 45], ["21:00", 45], ["23:30", 20]]
  utility:
    hand: level
    off_delay: 60s
    fade_in: 1s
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
    sensors: [tv_epp, bar_epp]
    daylight: { lux: bar_epp, dark: 2, bright: 12, own_light: [[0,0],[25,1.7],[50,5.1],[100,13.3]] }
    lights: [331, 333, 335]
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
    dls_key: Downstairs
  upstairs:
    profile: bedroom
    source: assumed
    hours: "sunset-60..22:30"
    lights: [{ id: 337, max: 30 }]
    wake: { days: [mon, tue, wed, thu, fri], ramp: 30m, level: 15, hold_until: "07:45" }
    dls_key: Upstairs
  guest_bedroom:
    profile: lamps
    source: assumed
    hours: "sunset-60..22:30"
    lights: [{ id: 482, max: 40 }]
    dls_key: Guest Bedroom

scenes:
  Downstairs:                            # the ROOM name the keypad programming sends
    rooms: [downstairs_lamps, living_room]
    Max:     { 480: 100, 478: 100, 476: 100 }
    Evening: { 480: 50, 478: 50, 476: 50 }
    Dinner:  { 480: 50, 478: 75, 476: 50 }
    "Off":   { 480: 0, 476: 0 }          # 478 is left as it is, as today (ignore_room_off)

sensors:
  tv_epp:      { host: <tv_epp_ip>,  entity: occupancy, pir: motion, track: tracking_presence, night_pir: ignore, static_range_m: 4.0 }
  bar_epp:     { host: <bar_epp_ip>, entity: occupancy, pir: motion, track: tracking_presence, night_pir: ignore, static_range_m: 4.0 }
  laundry_ep1: { host: <laundry_ep1_ip>, entity: mmwave, pir: pir }
sensor_night: { from: "23:00", to: "07:00", stuck: 10m }
```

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
- Optional keys not shown above: profile `hold` (default 4h), `max` and
  `off_delay_night` (default: `off_delay`); light `min_on` (default 1) and
  `max`. There is no kelvin range key: ranges come from the lamps (9.1).
- Each room has `owner: dls` or `owner: brain` (default `dls`, section 13).
  The brain sends no command of any kind, scenes included, to a light in a
  room owned by `dls`.
- A sensor listed only in a room's `daylight:` or `robot:` block is read for
  lux and never used for occupancy (4.2).
- `static_range_m` sets both the sensor's maximum and trigger range and is
  written to the sensor on connect, as today.
- Dropped from the old config on purpose: per-light window facing and gain,
  `on_daylight`, room `type`, `follow`, the morning block, lux targets by time,
  `nightAfterDark`, vacation pattern (replaced by the `away_lamp` shift), the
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

0. **Housekeeping.** Commit the live `dls_presence.py` (1,575 lines; the repo copy is 1,417 though both say 1.6.7). Pin the Python dependencies in an image instead of installing at every start.
1. Remaining checks in section 15.
2. Actuator driver with a c4sim suite for the protocol, queue and load safety. The suite runs under Lua 5.1 as well as 5.4 whenever a Lua 5.1 interpreter is available, because 5.1 is the controller's version.
3. Brain. Split the single file into: sources, occupancy (existing tracker, changed only as section 8.1 says), model (`desired`), sender (section 7), link (section 9), state, config. The YAML replaces the presence `rooms.json` at this step.
4. **The old feed stays alive.** DLS still needs occupancy and Home/Away on port 8730 for every room it owns. Each room has an owner, `dls` (the default) or `brain`; the brain sends no light command to a DLS-owned room, and keeps sending `OCC` (using `dls_key`) for DLS-owned rooms and `PRESENCE` until DLS is retired.
5. **Shadow mode**, all rooms owned by DLS. The brain connects, watches every light, computes, and sends no `SET` or `CCT`. Overrides are kept in memory only and never saved, because in shadow every DLS command looks like a hand. It logs, per decision: room, occupancy, target, actual level, the command it would have sent and its transition type. Pass criteria over at least one evening, night and morning: no would-be command breaks S2, S3 or S7; every difference from what DLS did is listed and explained; the daylight estimate is recorded for threshold setting.
6. **Cutover, one room at a time**: Laundry, Upstairs, lamps, Living Room. For each room, in this order:
   1. Room `enabled: false` in the YAML.
   2. Remove the room's lights from the DLS Rooms JSON (and its wake block for Upstairs).
   3. Read DLS Status and its Loki line to confirm the new room list loaded. DLS keeps the old rooms on a bad edit, which would leave the light in both systems.
   4. Rebind that room's keypad scene programming from DLS to the actuator (a Composer programming change; owner approves).
   5. Read every Composer program that touches the room's lights. No program other than the rebound scene calls may write a light DLS 2 owns (section 9.5); remove or move any that do (owner approves). The brain cannot check this itself.
   6. Set the room's owner to `brain` and `enabled: true`.
   7. Watch for 10 minutes, including the Loki writer log (9.5): no `src=unknown` line that nobody caused.
7. **Curtains.** Curtains 493 and 499 live inside the Downstairs room entry of the DLS Rooms JSON. When the lamps move, that entry keeps its curtains and loses its lights. **CHECK 5**: DLS accepts a room with curtains and no lights. If it does not, DLS gets a one-line 1.17.16 to allow it. Curtains become a separate small brain module after every light has moved; then DLS is retired.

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
  is above 0, a command for every enabled light of the room must reach the
  fake actuator within 1 s, the first within 300 ms. Zero commands is a
  failure, not a pass.
- **S2.** Judged against scripted presence, using the levels the lights
  actually reach (fade start, target and timing), not the sent targets. The
  allowed decrease is the drift step for the actual gap, not the 4-point cap.
- **S4.** After every scripted hand or scene, no command to that light until
  the scripted end condition, except the night glide and vacancy that section
  6 allows. A colour command or a retry counts as a command. The check covers
  overrides adopted during the step, and the night hours.
- **S5.** Two replays in two separate processes give identical commands,
  priorities and fade times.
- **S6.** Every scenario is repeated with restarts at random minutes chosen
  from a logged seed. The fake actuator's `SNAP` reports the real light
  levels, not the saved command, so every row of 9.3 runs. Robot, phone and
  sensor inputs are re-sent only as the real sources would (the Roborock
  bridge on its own schedule, phones on their next poll, ESPHome sensors on
  connect). Commands are compared with the run without restarts, in order,
  across lights, with timestamps and fade times; the only allowed differences
  are delays and the S6 exception.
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

**Still to do:**

| # | Check | Decides |
|---|---|---|
| 1 | A TCP connection to a Control4 server socket stays up for hours | one connection, or polling |
| 2 | Shortest safe gap between device commands | S1 for rooms with several lights |
| 3 | What variables 1001 and 1110 do when a LIFX lamp is changed in its own app (one report or several), and during our ramp | LIFX hand detection |
| 4 | Lowest level at which each Lutron load lights (`min_on`); the laundry lux sensor can measure 568 | wake and dusk first step |
| 5 | DLS accepts a room with curtains and no lights | lamp cutover |
| 7 | ESPHome lux units against the Control4 variable units | thresholds |
| 8 | Night own-light table for the Living Room; lamp and TV light reaching the bar EPP | daylight factor |
| 9 | Format of LIFX variable 1300 (kelvin range) on each colour lamp | the `R` line (9.1) |
| 10 | On the EA-1: the order of connection-status edges against data, whether a second client is accepted while the first is open, and what `C4:CreateServer` returns on success | session handling (9.1), server lifecycle (11) |
| 11 | The controller's Lua version is 5.1 (read `_VERSION` into the actuator's log at load) | number printing, c4sim runs |

Checks 5, 7, 9 and 11 are reads. 1 to 4 need the actuator or send commands. 10
needs the actuator loaded but sends no light command (the connection-only test).

## 16. Owner decisions (answered 2026-12-02)

1. **Weekend mornings** start at 08:00.
2. **Lights turned off by hand while you stay in the room** stay off until you leave. They do not come back at dusk.
3. **Laundry switch.** Presence owns on and off: switching the light off while standing in the room turns it back on.
4. **Lamps while Away.** Presence wins: if the phone reads Away but someone is in the Living Room, the Downstairs lamps behave as if Home.
## 17. Owner decisions already recorded, kept as rules

- Room occupancy outranks house Away. A room that empties while Away turns off normally.
- Living Room: 20-minute vacancy delay, 30 s fade, 120 s grace restore, night walk-in about 5%.
- At 23:30 an occupied room glides down; it is never switched off under someone. Downstairs is finished fading by midnight.
- Night is presence-only.
- Small rooms: off about 1 minute after vacancy; fixed walk-in level, 80% by day and 20% after 21:00; a hand changes brightness only.
- The LIFX lamps are not presence-based.
- A manual or scene level holds until the room empties. A lamp turned on by hand after the room's hours stays on until turned off by hand.
- "Off" does not hold for a long fixed time.
- The robot may light the laundry while Away; robot light is never a hand and never outranks people.
- Arrival lighting after dark, no minimum Away time.
- Dim-to-warn stays dropped.
- Cats roam the great room at night: PIR ignored at night on those sensors, 10-minute stuck rule, sustained motion to restore.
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

9. **A person still for over 70 minutes at night** with no motion evidence at all would see the lights go off (10 minutes to `uncertain`, 60 more to off). Tracked targets count as evidence, so this needs the sensor to lose the target entirely. `uncertain_off` can be raised.
10. **Three audits of the prose and four reviews of the stage-1 code each found faults.** More remain. The scenario simulations in section 14, judged against the script, exist to find them before any light is touched.
11. **Upstairs has no sensor.** Its lights end at 22:30 with the room's hours, even if someone goes up later. A hand-on after 22:30 stays on until turned off by hand (section 6). A sensor upstairs removes this.
12. **Guests after midnight get the night level** (about 5% in the Living Room) unless someone presses a scene. The scene is then held and joins the night glide from the time it was pressed.
13. **A scene-held lamp keeps its colour.** No colour command reaches a held lamp (section 6), so a lamp held from Dinner at 18:30 keeps its 18:30 colour until the room empties or the hours end.
14. **Night off delay is short.** At night the Living Room fades 3 minutes after the sensors clear. A person who steps into the unsensed kitchen at 23:45 for longer than that comes back to a dark room and a walk-in at the night level.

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
