# DLS 2 — rewrite specification

Status: version 4, 2026-12-02. Nothing is built. This document has been through
three independent audits; each found real faults and each is fixed here. Version
1: sound core, not buildable. Version 2: Lutron feedback rules stalled walk-in,
summer curves scrambled, a restart froze the wake ramp, the night stuck rule
switched lights off under a still person. Version 3 (checked by Gemini Neon):
grace restore was shadowed by walk-in, reconcile ignored saved overrides, the
night glide was undefined after midnight, the state table was incomplete, and
`vacant` was used for two different things. Prose review has reached its
limit: the remaining faults are of a kind that running the rules finds faster
than reading them. Section 14 therefore makes four simulated days the first
thing built. Earlier versions are in git history.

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
| S2 | Lights never go off or drop under a person | While a room's occupancy is `people` or `uncertain` (section 8.1), the brain sends no level 0 and no decrease larger than one drift step, except at a human's request. Daylight may lower a light to `min_on`, never to off. |
| S3 | Automatic changes while occupied are too slow to see | No drift command changes a light by more than the larger of 1 point and 15% of its current level, and never more than 4 points, per 30 s. |
| S4 | A touch wins and stays | After a hand or scene is detected on a light, the brain sends that light nothing except the commands section 6 names (night glide, vacancy), until the override ends. |
| S5 | Same conditions, same level | `desired()` is deterministic in its listed inputs (section 4). Replaying a recorded day twice gives identical commands. |
| S6 | Restarts are invisible | A restart causes no command of its own. The commands sent after a restart are the ones that would have been sent without it, at most delayed. The one exception: fading a vacant room that is found lit. |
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
room's daylight factor, the state file. Output: a level 0-100 (integer, rounded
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

Colour temperature has its own anchors, interpolated in mired (1e6 / kelvin),
then clamped to the range the lamp itself reports.

### 4.2 Daylight factor

Applies only to profiles with `daylight: true`, and only between `sunrise-30`
and `sunset+60`. Outside that window the factor is 1.0, so lamp or TV light at
night can never dim the room.

```
estimate = median over the last 5 minutes of (lux sample - own_light(expected level at that moment))
factor   = clamp((bright - estimate) / (bright - dark), 0, 1)
```

- **Expected level.** The brain knows each fade it commanded: start level,
  target and timing. The expected level mid-fade is the straight line between
  them. Every sample is used. Version 2 discarded samples taken during fades,
  which starved the estimate whenever the room was drifting and made it flip
  to the fallback and back.
- With fewer than 3 samples, or lux unchanged for 30 minutes, fall back to sun
  elevation: factor 1.0 below 0 degrees, 0 above 20 degrees, linear between.
- **Daylight never switches a light off under a person.** In a room occupied
  by `people`, a factor of 0 lowers lights that are on to `min_on` and holds
  them there. They go off when the room empties. At a few percent in full
  daylight they are not visible.
- **On from off needs 3 minutes.** A light that is off in an occupied room
  turns on only after the factor has stayed at or above 0.25 for 3 minutes.
  A passing cloud does nothing.
- Lux is read from the ESPHome sensor by name, not from a Control4 variable.
  **CHECK 7**: ESPHome units equal the Control4 variable units the old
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
| Last level command per light: start level, target, sent time, fade end, transition type | ours-or-hand, reconcile, expected level | yes | Used by the reconcile rule (9.3) |
| Last colour command per colour lamp: kelvin, sent time | colour drift | yes | Kept |
| Occupancy per room: vacant / clearing / people / uncertain / robot / wake, since when, and when `people` was last true | gating, off delay, effectively Home | yes | Sensor rooms re-read their sensors within 30 s; until then no on or off is sent to that room |
| Vacancy snapshot per room: time, levels, overrides, curve level | grace restore | yes, 150 s life | Used if still within grace |
| Walk-in level per room (`fixed_while_occupied`) | level stays put for the visit | yes | Kept while the visit lasts |
| Robot dark latch, and robot-gone time, per room | robot light | yes | Kept |
| Arrival end time per room | arrival lighting | yes | Honoured until it passes |
| Wake early-end per room: fade start time and level, when Away cut a wake short | 5-minute fade | yes | Fade continues from the clock |
| House Home/Away, its debounce timers, and the presence latch (8.2) | assumed rooms, arrival | yes | Existing rules |
| Degraded flag and start time per room | sensors lost (8.4) | yes | Kept |
| Daylight on-from-off timer per room | 3-minute rule | no | Restarts from zero |
| Lux sample buffer per room | 5-minute median | no | Sun-elevation fallback until 3 samples exist |
| Latest report per light: level, target, kelvin | do not send blind, expected level | no | Rebuilt by the first snapshot |
| Link and sender bookkeeping: boot id, event number, command sequence numbers, retry count, off-retry timer, drift tick per light, pending re-on, 5 s scene window, pending LIFX second report, Automation switch | transport | no | Reset on connect, followed by a snapshot. A pending re-on is re-derived: a `hand: level` room that is occupied with its light off gets the re-on again |
| Light not-responding flag | alerting | no | Re-detected |

Wake ramps, curve glides and stepped fades are functions of the clock: after a
restart the brain computes where the ramp should be now and continues by the
normal transition rules.

## 6. Overrides

**Detection.** A light is taken over when a report shows it somewhere the
brain did not send it (section 9.2), or when a scene event names its room.
Tolerance: Lutron 1 point, LIFX 2 points.

**Scope** is a profile property, `hand:`.

- `hand: full` (living, bedroom, lamps). The touched light is held at the
  hand's level, including off. Other lights in the room stay automatic. A
  scene holds every light the scene moved.
- `hand: level` (utility). Presence owns on and off. A hand that changes
  brightness sets the room's level for the rest of the visit. A hand-off while
  the sensor still sees someone is turned back on (transition "re-on"); a
  hand-off once the sensor is clear ends the visit at once. Owner decision 3.

**End conditions.**

| Room source | Level override | Off override (hand-off, Off scene) |
|---|---|---|
| `sensor` | when the room becomes `vacant` | when the room becomes `vacant` (owner decision 2: no return at dusk) |
| `assumed` | a hand: after `hold` (default 4 h) or at the end of the room's hours, whichever is first. A scene: at the end of the room's hours | at the end of the room's hours |

- **A held room waits longer before it empties.** While a light in a sensor
  room is held **on** by a level override and the time is before the profile's
  `night_glide_from`, the room's off delay is `off_delay_held` (living: 60 min)
  instead of `off_delay`. Dinner scene, 25 minutes in the unsensed kitchen,
  back to the same scene. Off overrides and anything after `night_glide_from`
  use the normal `off_delay`, so pressing Off and leaving does not keep the room
  "held", and a late-night scene does not burn for an hour after bed.
- **Held lights join the night glide.** Owner decision of 2026-11-26. Each
  override has a baseline time `b` = the later of `night_glide_from` and the
  time the override was set. From `b` until the override ends:
  `g = the lowest value of curve(t) / curve(b) for t between b and now`, and
  `level = max(min_on, round(held level x g))`, moved by drift. `g` only ever
  falls; it never rises again in the morning, and a held light is never glided
  to off. A held 75 at 23:30 is about 19 by midnight (curve 20 to 5) and stays
  there. A hand that sets 50 at 23:45 starts from 50 and follows the remaining
  fall, it does not drop at once.
- A light turned on by hand in an `assumed` room outside its hours stays on
  until turned off by hand. The brain never adopts it, including when the
  room's hours next begin, and reconcile never fades it.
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
the fade. Nothing else in the code may choose a fade time. When two rows could
apply, the one higher in the table wins.

| Transition | When | Fade |
|---|---|---|
| grace restore | room goes vacant -> people within the grace window (section 6) | 1 s, priority lane |
| walk-in | room goes vacant or robot -> people outside the grace window, target above 0 | `fade_in` (2 s living, 1 s utility). Sent from the sensor event, not the 1 s tick, on the priority lane. |
| re-on | `hand: level` room switched off while still occupied | 1 s, sent 2 s after the hand-off |
| scene | keypad scene | 2 s for the lights the brain moves |
| arrival | house Home edge after dark, room not already occupied | 3 s |
| robot on / off | robot arrives in a dark room / robot gone 90 s | 2 s / 30 s |
| people to robot | last person leaves, robot still in the room, off delay over | 30 s to `robot.level` |
| vacancy | room becomes `vacant` (off delay over, `uncertain_off` over, degraded timed out), and a lit vacant room found at reconcile | 30 s |
| wake | section 8.3 | defined there; ends early with its own 5-minute fade if the house goes Away |
| hours start | an `assumed` room's hours begin while effectively Home | `start_fade` (default 10 min), stepped |
| hours end | an `assumed` room's hours end | `end_fade` (lamps 30 min, bedroom 5 min), stepped |
| Home / Away edge | an `assumed` room gains or loses occupancy from the house state; `away_lamp` on (at sunset) and off | 3 s on, 60 s off |
| on from off | room occupied, light at 0, target above 0 (dusk) | one step to the light's `min_on` over 30 s, then drift |
| drift | room occupied, target moved; override hold expired; night glide of held lights; colour temperature | every 30 s one step, sent as a 30 s fade (below) |

- **Colour.** Whenever a colour lamp is turned on from 0 by any transition, its
  colour command (1 s) is sent immediately before its level command. While a
  lamp is on, colour drifts on its own 30 s tick, at most 50 K per step, with a
  50 K dead band, whether or not the level is moving.
- **Drift step.** `step = min(ceil(gap / 10), 4, max(1, floor(level x 0.15)))`
  points. Below level 14 that is 1 point per 30 s; it reaches 4 points only from level 27
  with a gap over 30. Low levels move slowly because one point
  there is a large share of the light. A rise from 1 to 45 takes about 16
  minutes. Colour temperature moves with it, at most 50 K per step.
- **60 s limit.** No single command asks for a fade longer than 60 s (hard
  limit on LIFX, proven on Lutron). Longer fades are sent as consecutive steps
  of at most 60 s each, spread evenly over the whole time, in whole points
  (steps may differ by one point).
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

## 8. Occupancy

One record per room: `vacant`, `people`, `uncertain`, `robot` or `wake`, plus
since when. `people` outranks everything; then `uncertain`, `robot`, `wake`.

### 8.1 Sensor rooms

The existing tracker's sensing is kept: any sensor in the room seeing presence
makes it `people`; the night PIR exclusion for the great-room EPPs and the
sustained-motion restore stay. The sensor night window (23:00-07:00) is a
sensor rule, separate from the lighting curves. mmWave occupancy, not PIR,
triggers walk-in at all hours.

A room that the tracker reports clear becomes `clearing`: lights, overrides
and S2 are all unchanged, exactly as if still occupied. After `off_delay` in
`clearing` (20 min living, 60 s utility; `off_delay_held` in the case section 6
names) the room becomes `vacant` and fades off. Any presence during `clearing`
returns it to `people`. `desired()` is 0 only for `vacant`. A restart during
`clearing` resumes the same countdown from the saved time. Room occupancy
outranks house Away.

**The stuck rule no longer switches lights off.** Today, a sensor that shows
presence with no motion evidence for 10 minutes at night (240 by day) is
treated as stuck and the room is marked empty. That cannot tell a latched
sensor from a person sitting still, and would fade the lights off under
someone watching TV. In DLS 2 a stuck trip makes the room `uncertain`:

- the lights keep following the curve (after 23:30 that is the slow glide to
  the night level), and S2 still applies;
- any motion evidence returns the room to `people`;
- after `uncertain_off` (default 60 min) in `uncertain` with no evidence, the
  room becomes `vacant` directly and fades off; no further off delay runs.
- The 10 minutes are counted as the tracker counts them today: from the last
  motion evidence, inside the sensor night window.

A latched sensor costs an hour of dim light. A still person keeps their light.

### 8.2 Assumed rooms (no sensor yet)

Occupied means: inside the room's `hours`, and the house is **effectively
Home**. Effectively Home is: a tracked phone is Home, or the **presence
latch** is set. The latch is set when any room listed in `home_if_occupied`
is `people` while no phone is Home, and it stays set until 04:00 or until a
phone next leaves after having come Home. It does not expire after a few
minutes, because people move to rooms with no sensor: parents who leave the
Living Room at 20:00 and go upstairs keep the upstairs lights. Owner decision
4: presence wins over the phone.

Known limit: the sensors may see the cats, which would make an empty house
look lived-in for the evening. That is harmless for security and is tuned at
the sensors (range, zones), not here.

When not effectively Home, an `away_lamp` holds one light at a set level from
sunset until a set time, shifted each day by a repeatable amount within 15
minutes either way. `away_lamp` applies only then; it never competes with
normal occupancy.

Adding a sensor later changes `source: assumed` to `source: sensor`, adds the
sensor name and removes `hours`. Nothing else.

### 8.3 Wake

A `wake:` block makes a room occupied by `wake` from `wake - ramp` to
`hold_until` on its listed days while effectively Home, regardless of the
room's hours. Level during the ramp is `level x (elapsed / ramp)`. For
Upstairs that is 15 one-point steps, one every 2 minutes, each a 60 s fade,
reaching 15% at 06:45. It is fifteen small steps, not one continuous glide;
each is a 60 s fade of one point. It holds to 07:45, then fades out as five
60 s steps of 3 points. A hand during the wake is an override until
`hold_until`. After a restart the brain continues from the level the clock
says, by the reconcile rule.

### 8.4 Sensors lost

If every sensor of a room is unknown for 180 s the room is **degraded**: the
brain keeps the last known occupancy, sends that room no on or off, and alerts
once. After 2 hours degraded the room is treated as vacant. When a sensor
returns, normal rules resume.

### 8.5 Arrival and the robot

- **Arrival.** On the house Away -> Home edge with the sun below the horizon,
  rooms with `arrival: true` that are not already occupied are marked `people`
  for one off delay. Real presence takes over if it appears; otherwise the
  room fades off. Away needs 5 continuous minutes of not-home, which limits
  flapping.
- **Robot.** When the robot enters a vacant room, darkness is judged once
  (`lux < robot.dark`) and latched for the visit: dark gets `robot.level`,
  otherwise no light. If a person arrives the room goes to the people level by
  walk-in. If the person leaves and the robot stays, the room goes to
  `robot.level` over 30 s (it was lit; staying lit for the robot is harmless).
  Robot light never creates an override. The robot may light a room while the
  house is Away.

## 9. The link between brain and actuator

### 9.1 Protocol (version 1)

One TCP connection, brain is the client, actuator listens on 8732. Lines end
with `\n`, at most 200 characters. The first line must authenticate.

Brain to actuator:

```
AUTH <token> 1                     -> OK <driverVersion> <bootId>   | ERR AUTH
WATCH <id,id,...>                  -> OK, then one L line per light  (replaces the watched set)
SET <seq> <id> <level> <ms> [P]    -> OK <seq> when sent to the device | ERR <seq> RANGE|LIGHT|BUSY|REPLACED
CCT <seq> <id> <kelvin> <ms>       -> OK <seq>                         | ERR <seq> RANGE|LIGHT|BUSY|REPLACED
SNAP                               -> one L line per watched light, then END
PING                               -> PONG <on|off>                  (the Automation switch)
```

Actuator to brain, at any time:

```
L <n> <id> <level> <target|-> <kelvin|-> <rampLeftMs|->    a watched light changed
S <n> <room> <scene>                                         a keypad scene was pressed
A <on|off>                                                   the Automation switch changed
```

- `<n>` counts up from 1 for each actuator boot. A gap makes the brain send `SNAP`.
- `level` 0-100 and `ms` 0-60000, otherwise `ERR RANGE`. A light not in the
  watched set gives `ERR LIGHT`.
- A newer `SET` for the same light replaces a queued one, and the replaced one
  is answered `ERR <seq> REPLACED` so the brain stops waiting for it. `P` puts
  a command ahead of the queue. Spacing between device commands starts at
  100 ms; **CHECK 2** finds what the controller tolerates.
- For LIFX, `target`, `kelvin` and `rampLeftMs` come from proxy variables 1110,
  1202 and 1121. For Lutron they are `-`.
- Token: actuator property "Brain Token"; the brain reads `DLS2_TOKEN` from the
  1Password Environment "Portainer".
- The brain sends `PING` every 10 s and `SNAP` every 60 s. No `PONG` in 5 s
  means reconnect with backoff 1, 2, 5, 10, 30 s. **CHECK 1**: the connection
  stays up for hours; if not, the brain polls `SNAP` every 2 s over short
  connections.

### 9.2 Ours or a hand

Each report is compared with the brain's **last** command to that light (not
older ones: a hand that lands on an earlier target must still count as a hand).

- **Lutron** sends exactly one report per change, carrying the final level.
  A report equal to the last command's target is ours. Any other report is a
  hand, at once, on that single report. (Version 2 waited for a second report,
  which on Lutron could take up to 60 s.)
- **LIFX** reports its own target. A target equal to the last command's target
  is ours, whatever the level is doing mid-ramp. A different target is a hand
  once a second report still shows it; LIFX reports ramp progress every second,
  so that costs about a second. **CHECK 3** confirms how a change made in the
  LIFX app appears.
- Reports that arrive within 5 s of an `S` line for the same room belong to
  the scene (the Lutron keypad moves its own loads).

### 9.3 Reconcile after a restart or reconnect

The brain takes a `SNAP` and compares each light with its **saved last
command**, not with the target of the moment.

| Light | Then |
|---|---|
| has a saved override | Nothing. The override stands as saved, whatever the light reports. |
| reports the saved last command's target (Lutron: level; LIFX: target, variable 1110) | The light is where the brain left it. Carry on: the next drift, wake or hours step moves it toward the current target by the normal rules. |
| differs, room `people`, `clearing`, `uncertain` or `wake` | A hand moved it while the brain was away: new override, send nothing. |
| differs, room `vacant`, inside or outside hours of an `assumed` room | In a sensor room: fade to target (normally off) as a vacancy transition. In an assumed room: a hand turned it on; record it as a hand-on override and leave it. |
| no saved command for this light | Leave it alone until the room next empties (sensor) or the hours next end (assumed). |

A brain that restarts at 06:25 in the middle of the wake ramp finds light 337
at the 5 it last commanded and continues to 6, 7, 8. Version 2 compared with
the current target and would have frozen the ramp as a "hand".

### 9.4 The Automation switch

The actuator has a property and two commands, Automation On and Off, usable
from Composer programming and Navigator. Off: the brain keeps computing and
sends nothing. Each room also has `enabled:` in the config.

## 10. Config

One YAML file in git, mounted read-only into the brain, validated at load. A
room with an unknown light, sensor, profile or key is refused with the reason
logged and alerted; the other rooms run. Unknown keys are errors. Durations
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
- A light with `enabled: false` is never watched or commanded and is skipped in scenes.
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
- Feedback: variable 1001 on the proxy via `C4:RegisterVariableListener`; `OnWatchedVariableChanged(idDevice, idVariable, strValue)` (L216, L3216). For LIFX also 1110, 1121, 1202. Unregister listeners for lights dropped from `WATCH`.
- Every `C4:UpdateProperty` in `pcall`. Do not use `C4:UpdatePropertyList`; it raises on this firmware.
- `OnDriverLateInit` must catch a load failure and still start the server and timers.
- `C4:JsonEncode` writes Lua arrays as objects; the protocol is plain text for that reason.
- `OnDriverInit` adds variables once per load; `OnDriverDestroyed` cancels timers and destroys the server.
- Timers: `C4:SetTimer(ms, fn, repeating)`, callbacks in `pcall`.
- Packaging: `docs/composer-update-notes.md`, `tools/check_c4z.py`, `tools/build_c4z.py`. Command descriptions use NAME and PARAMn once each.
- Keep `HEARTBEAT`, `LAST_ERROR` and the Loki version beacon. `LAST_ON_EDGE`, `LAST_OFF_EDGE` and `OFF_RAMP_DONE` describe edges that no longer exist; the watch-list checks that read them move to the brain's log.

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
2. Actuator driver with a c4sim suite for the protocol, queue and load safety.
3. Brain. Split the single file into: sources, occupancy (existing tracker, unchanged logic), model (`desired`), sender (section 7), link (section 9), state, config. The YAML replaces the presence `rooms.json` at this step.
4. **The old feed stays alive.** DLS still needs occupancy and Home/Away on port 8730 for every room it owns. Each room has an owner, `dls` or `brain`; the brain keeps sending `OCC` (using `dls_key`) for DLS-owned rooms and `PRESENCE` until DLS is retired.
5. **Shadow mode**, all rooms owned by DLS. The brain connects, watches every light, computes, and sends no `SET`. Overrides are kept in memory only and never saved, because in shadow every DLS command looks like a hand. It logs, per decision: room, occupancy, target, actual level, the command it would have sent and its transition type. Pass criteria over at least one evening, night and morning: no would-be command breaks S2, S3 or S7; every difference from what DLS did is listed and explained; the daylight estimate is recorded for threshold setting.
6. **Cutover, one room at a time**: Laundry, Upstairs, lamps, Living Room. For each room, in this order:
   1. Room `enabled: false` in the YAML.
   2. Remove the room's lights from the DLS Rooms JSON (and its wake block for Upstairs).
   3. Read DLS Status and its Loki line to confirm the new room list loaded. DLS keeps the old rooms on a bad edit, which would leave the light in both systems.
   4. Rebind that room's keypad scene programming from DLS to the actuator (a Composer programming change; owner approves).
   5. Set the room's owner to `brain` and `enabled: true`.
   6. Watch for 10 minutes.
7. **Curtains.** Curtains 493 and 499 live inside the Downstairs room entry of the DLS Rooms JSON. When the lamps move, that entry keeps its curtains and loses its lights. **CHECK 5**: DLS accepts a room with curtains and no lights. If it does not, DLS gets a one-line 1.17.16 to allow it. Curtains become a separate small brain module after every light has moved; then DLS is retired.

Rollback is per room: owner back to `dls`, lights back in the Rooms JSON,
and scene programming back. The brain drops that room's saved state by itself.

The code can be written in a day. Whether it meets S1-S7 shows only over real
evenings, nights and mornings.

## 14. Tests

- Table-driven tests on `desired()`: curves at anchors and between, weekend and workday, midsummer when sunset passes 21:00, daylight factor and both hysteresis rules.
- One test per row of the state table (section 5): set it, restart, check the stated behaviour.
- One test per row of the transition table (section 7), including the 60 s split and command replacement.
- Property tests over random event traces for S2, S3, S4 and S7 as defined in section 1.
- Restart test for S6: kill the brain at random points in a trace.
- Reconcile tests for every cell of 9.3 and for lost, duplicated and reordered `L` lines.
- A replay harness: recorded sensor events (`/data/presence-events.csv`) plus light feedback from Loki, run twice for S5.
- **Scenario simulations, built first, before any hardware code.** The decision core (sections 4 to 8) runs against a fake clock, fake sensors and a fake actuator. Four scripted days must pass with every command logged and checked against S1-S7: a December workday (wake ramp, Away, robot at 10:00, arrival 17:30, Dinner at 18:30, 25 minutes in the kitchen, still in front of the TV 22:50 to 23:45, upstairs); a June Saturday (bright afternoon, a 20-minute storm at 15:00, dusk after 21:00, guests until 01:00); a 03:00 two-minute visit to the Living Room; parents home all evening with the owner's phone Away. Each run is repeated with a brain restart injected at a random minute. Reviewers attack these runs, not the prose.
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
| 3 | What variables 1001 and 1110 do when a LIFX lamp is changed in its own app, and during our ramp | LIFX hand detection |
| 4 | Lowest level at which each Lutron load lights (`min_on`); the laundry lux sensor can measure 568 | wake and dusk first step |
| 5 | DLS accepts a room with curtains and no lights | lamp cutover |
| 7 | ESPHome lux units against the Control4 variable units | thresholds |
| 8 | Night own-light table for the Living Room; lamp and TV light reaching the bar EPP | daylight factor |

Checks 5 and 7 are reads. 1 to 4 need the actuator or send commands.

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

## 18. Risks that remain

1. **A latched sensor now costs an hour of dim light** instead of risking lights off under a person (section 8.1). If ghost targets turn out to be frequent, that hour shows up as lights left on low; the fix is at the sensor (zones, range) or a second sensor.
2. **Unsensed space.** The kitchen and dining area have no sensor. Twenty minutes there reads as an empty Living Room.
3. **Daylight thresholds** are placeholders until a day of shadow data exists. Wrong values give a level that is smoothly and consistently wrong.
4. **liesa is a single point.** If the brain dies with lights on, nothing turns them off until it is back.
5. **Low-end behaviour** is unmeasured (check 4).
6. **`assumed` rooms are guesses** by definition. Each sensor added removes one.
7. **Not every line of the old driver was read.** The audit replayed the changelog's incidents; a guard added for an unrecorded reason could still be lost.
8. **This document has not met hardware.** Expect a tuning week. A fix that changes a number in a profile is the design working. A fix that needs a new remembered flag is a design change: it goes into the state table first, or it does not go in.

9. **A person still for over 70 minutes at night** with no motion evidence at all would see the lights go off (10 minutes to `uncertain`, 60 more to off). Tracked targets count as evidence, so this needs the sensor to lose the target entirely. `uncertain_off` can be raised.
10. **Three audits each found faults in the prose.** More remain. The scenario simulations in section 14 exist to find them before any light is touched.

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
