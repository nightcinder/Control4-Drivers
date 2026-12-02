# DLS 2 — rewrite specification

Status: version 2, 2026-12-02. Nothing is built. Version 1 of this document was
audited by two independent reviewers (a design audit and a builder dry-run).
They found it sound in its core model and not buildable as written: about ten
pieces of hidden state, an undefined feedback path, an undefined transition
table, missing curve maths and several contradictions. This version closes
those. Version 1 is in git history (`7734a5f`).

Markers used below:

- **CHECK n** — a fact about the hardware that must be measured (section 15).
- **OWNER n** — a choice only the owner can make (section 16). Each has a default so the build is not blocked.

## 1. Goal and acceptance rules

Nobody should be able to tell the lighting system exists: never too bright,
never too dark, no visible steps, no surprises. It must work today with two
sensor rooms and grow as sensors and Lutron loads are added.

| # | Rule | Testable definition |
|---|---|---|
| S1 | Walk into a dark room and the lights rise at once | First command leaves the brain within 300 ms of the sensor event; every light in the room is commanded within 1 s. |
| S2 | Lights never go off or drop under a person | While a room's occupancy is "people", the brain sends no level 0 and no decrease larger than one drift step (section 7), except at a human's request. |
| S3 | Automatic changes while occupied are too slow to see | Every command is tagged with a transition type; drift commands obey the drift row of section 7. |
| S4 | A touch wins and stays | After a hand or scene is detected on a light, the brain sends that light nothing until the override's end condition (section 6). |
| S5 | Same conditions, same level | `desired()` is deterministic in its listed inputs (section 4). Replaying a recorded day twice gives identical commands. |
| S6 | Restarts are invisible | Restarting the brain or the driver at any point produces no command for 60 s, except fading a vacant room that is lit. |
| S7 | Never a snap | No automatic command has a fade shorter than 1000 ms. |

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

All lights of a room get the same level before their own cap. Different levels
per light exist only in scenes.

### 4.1 Curves

A profile's curve is a list of anchors `(time, level)`. Times use one grammar:
`HH:MM`, `sunrise±N`, `sunset±N` (N in minutes), `wake±N`. Each day the anchors
are resolved to clock times and sorted. Between two anchors the level is linear
in time (`interp: linear`, the default) or holds the earlier anchor's value
(`interp: step`). The last anchor wraps to the first across midnight.

- Time zone is the container's `TZ` (America/New_York). Config times are local
  clock times; daylight-saving days simply have a shorter or longer gap.
- Sun times come from the `astral` library (pinned) with the existing
  `HOME_LAT` / `HOME_LON`. The old driver's cloud-cover lookup is dropped.
- `wake` resolves to `wake.workday` on Monday to Friday and `wake.weekend`
  otherwise (**OWNER 1**).

Colour temperature has its own anchors, interpolated in mired (1e6 / kelvin),
then clamped to the range the lamp itself reports.

### 4.2 Daylight factor

Applies only to profiles with `daylight: true`, and only between `sunrise-30`
and `sunset+60`. Outside that window the factor is 1.0, so lamp or TV light at
night can never dim the room.

```
estimate = median of valid lux samples over the last 5 minutes
           - own_light(level)                      per-room table, linear between points
factor   = clamp((bright - estimate) / (bright - dark), 0, 1)
```

- A sample is valid only when no light in the room is mid-fade and 5 s have
  passed since the last fade ended (Lutron reports the target at once, so the
  level is unknown during a fade).
- With fewer than 3 valid samples, or lux unchanged for 30 minutes, fall back
  to sun elevation: factor 1.0 below 0 degrees, 0 above 20 degrees, linear between.
- **Hysteresis, so daylight cannot flick a light on and off:** a light that is
  off turns on only when the factor has been at or above 0.25 for 3 minutes; a
  light that is on turns off only when the factor has been 0 for 10 minutes.
- Lux is read from the ESPHome sensor by name (the brain already receives it),
  not from a Control4 variable. **CHECK 7**: ESPHome units equal the Control4
  variable units the old thresholds were set in.
- Starting thresholds for the Living Room (bar-cabinet EPP): `dark: 2`,
  `bright: 12`, own-light table `[[0,0],[25,1.7],[50,5.1],[100,13.3]]` from the
  2026-11-26 measurement. These are placeholders: shadow mode logs the estimate
  for a full day and they are set from that. **CHECK 8**: repeat the table at
  night, and see how much lamp and TV light reach that sensor.

A dark room at dusk with someone in it does come on from off once. That cannot
be made invisible; it is made slow and happens once (section 7, "on from off").

## 5. State: every remembered thing, in one table

Version 1 claimed the target function had no memory. That was wrong. This is
the complete list. Anything a builder wants to remember that is not in this
table is a design change and stops the build for review.

Persisted items live in one file, `/data/dls-state.json`, written atomically
(temp file, rename) whenever one changes.

| State | Purpose | Persisted | After a brain restart |
|---|---|---|---|
| Override per light: level or off, kind (hand, scene), set time, room | S4 | yes | Re-checked: dropped if its end condition was met while down |
| Occupancy per room: vacant / people / robot / wake, and since when | gating, off delay | yes | Sensor rooms re-read sensors within 30 s; until then the saved value is used and no command is sent to that room |
| Vacancy snapshot per room: levels and overrides at the moment it emptied | grace restore | yes, 150 s life | Used if still within grace |
| Walk-in level per room (profiles with `fixed_while_occupied`) | level stays put for the visit | yes | Kept while the visit lasts |
| Robot dark latch per room | robot light decided once per visit | yes | Kept while the robot stays |
| Arrival end time per room | arrival lighting | yes | Honoured until it passes |
| House Home/Away and its debounce timers | assumed rooms, arrival | yes | Existing rules (Away after 5 min not-home; forced Home 15 min on an arrival trigger) |
| Daylight on/off hysteresis flag per room | section 4.2 | yes | Kept |
| Lux sample buffer per room | 5-minute median | no | Sun-elevation fallback until 3 valid samples exist |
| Last 3 commands per light: target, sent time, fade end | telling ours from a hand | no | Rebuilt by the reconcile rule (section 9.3) |
| Sensor-unknown timer per room | section 8.4 | no | Restarts from zero |
| Light not-responding flag | alerting | no | Re-detected |

Wake ramps, curve glides and stepped fades are pure functions of the clock and
need no state: after a restart the brain computes where the ramp should be now.

## 6. Overrides

**Detection.** A light is taken over when its reported state is confirmed not
to match anything the brain commanded (section 9.2), or when a scene event
names its room. Tolerance: Lutron 1 point, LIFX 2 points.

**Scope** is a profile property, `hand:`.

- `hand: full` (living, bedroom, lamps). The touched light is frozen at the
  hand's level, including off. The brain sends it nothing. Other lights in the
  room stay automatic. A scene freezes every light the scene lists.
- `hand: level` (utility). Presence owns on and off. A hand that changes
  brightness sets the room's level for the rest of the visit. A hand-off while
  the sensor still sees someone is turned back on after 2 s; a hand-off once
  the sensor is clear ends the visit at once (**OWNER 3**).

**End conditions.**

| Room source | Level override | Off override (hand-off, Off scene) |
|---|---|---|
| `sensor` | when the room becomes vacant (after its off delay) | the same (**OWNER 2**) |
| `assumed` | after `hold` (default 4 h) or at the end of the room's hours, whichever is first | at the end of the room's hours |

- A light turned on by hand in an `assumed` room outside its hours stays on
  until turned off by hand. The brain never adopts it.
- When a room with overrides becomes vacant its lights fade off like any other
  and the overrides are cleared. This is the one case where the brain commands
  an overridden light.
- House goes Away: overrides in vacant rooms are cleared; occupied rooms keep theirs.
- There are no day-part boundaries for overrides. (Version 1 had them; they
  were a schedule edge by another name.)

**Grace restore.** When a room empties the brain saves a snapshot and fades off
over 30 s. If someone is seen during that fade or within 120 s after it, the
snapshot is restored with a 1 s fade and its overrides are re-adopted. If the
curve has moved more than 10 points since the snapshot, the current target is
used instead of the saved automatic levels.

**Known false positives**, accepted: a LIFX bulb that loses power and returns
at full brightness reads as a hand; so do voice commands and "All Lights Off".
All of them are someone or something outside asking for a change, and holding
to it until the room empties is the right response.

## 7. Transitions: one table, one sender

Every command the brain sends has exactly one transition type. The type decides
the fade. Nothing else in the code may choose a fade time.

| Transition | When | Fade |
|---|---|---|
| walk-in | room goes vacant -> people and the target is above 0 | `fade_in` (2 s living, 1 s utility). Sent from the sensor event, not the 1 s tick, on the priority lane. Colour lamps get their colour command first. |
| grace restore | section 6 | 1 s |
| vacancy | off delay has run out | 30 s |
| robot on / off | robot arrives in a dark room / robot gone 90 s | 2 s / 30 s |
| arrival | house Home edge after dark | 3 s |
| hours start | an `assumed` room's hours begin while Home | `start_fade` (default 10 min), stepped |
| hours end | an `assumed` room's hours end | `end_fade` (lamps 30 min, bedroom 5 min), stepped |
| Home / Away edge | an `assumed` room gains or loses its occupancy from the house state | 3 s on, 60 s off |
| wake | section 8.3 | stepped, defined there |
| on from off | room occupied, light at 0, target above 0 (dusk, daylight) | one step to the light's `min_on` over 30 s, then drift |
| drift | room occupied, target moved | every 30 s: step = clamp(ceil(gap / 10), 1, 4) points, sent as a 30 s fade. Colour temperature moves with it, at most 50 K per step |
| scene | keypad scene | 2 s for the lights the brain moves |

- **60 s limit.** No single command asks for a fade longer than 60 s (hard
  limit on LIFX, proven safe on Lutron). Longer fades are sent as back-to-back
  steps of at most 60 s each, sized so they join into one glide.
- **Drift rate.** A 45-point gap closes in about 11 minutes, starting at 4
  points per 30 s and slowing to 1. That is fast enough for dusk (version 1's
  flat 1 point per 30 s would have trailed the falling daylight by 25 minutes)
  and each step is a continuous 30 s glide.
- **Low end.** One point is a large change near the bottom (1% to 2% doubles
  the light). `min_on` is the lowest level at which a load actually lights.
  **CHECK 4** measures it per Lutron load; until then it is 1.
- **Dead band.** No command is sent for a gap under 1 point, or to a light
  whose last command is still fading.
- **Check before write.** Before sending to a light, the brain must hold a
  report newer than its previous command's fade end that agrees with that
  command. If it does not, it sends nothing and resolves the mismatch first
  (section 9.2). This is what stops the brain fighting a hand after a lost event.
- **Confirm.** After a command the report must match within 5 s. If not, the
  command is sent once more; a second miss marks the light not-responding,
  alerts once, and retries off commands every 5 minutes. A dropped "off" must
  never leave a lamp on all night unnoticed.

## 8. Occupancy

One record per room: `vacant`, `people`, `robot` or `wake`, plus since when.
`people` outranks `robot`; `robot` outranks `wake`.

### 8.1 Sensor rooms

The existing tracker is kept unchanged: any sensor in the room seeing presence
makes it occupied; the stuck rule (240 min by day, 10 min inside the sensor
night window 23:00-07:00), the night PIR exclusion for the great-room EPPs and
the sustained-motion restore all stay. The sensor night window is a sensor
rule and is separate from the lighting curves.

Vacant begins when the tracker reports clear. Lights fade off `off_delay`
later (20 min living, 60 s utility). Any presence before that cancels it.
Room occupancy outranks house Away.

mmWave occupancy, not PIR, triggers walk-in at all hours, so the night PIR
exclusion does not slow S1.

### 8.2 Assumed rooms (no sensor yet)

Occupied means: inside the room's `hours`, and either the house is Home or a
room named in `with:` is occupied. `with:` exists because the Downstairs lamps
share the great room: someone in the Living Room while the owner's phone is
Away keeps the lamps on (**OWNER 4**).

Adding a sensor later changes `source: assumed` to `source: sensor`, adds the
sensor name and removes `hours`. Nothing else.

When Away, an `away_lamp` holds one light at a set level until a set time,
shifted each day by a repeatable amount within 15 minutes either way so the
house does not switch off at the same minute nightly.

### 8.3 Wake

A `wake:` block makes a room occupied by `wake` from `wake - ramp` to
`hold_until` on its listed days while the house is Home, regardless of the
room's hours. Level during the ramp is `level x (elapsed / ramp)`, sent as one
step per point, evenly spaced, each a fade of up to 60 s. For Upstairs that is
15 steps 2 minutes apart, reaching 15% at 06:45. It holds to 07:45, then fades
out over 5 minutes as five 60 s steps. A hand during the wake is an override
until `hold_until`.

### 8.4 Sensors lost

If every sensor of a room is unknown for 180 s the room is **degraded**: the
brain keeps the last known occupancy, sends that room no on or off, and alerts
once. After 2 hours degraded the room is treated as vacant. When a sensor
returns, normal rules resume. At start-up a room is not commanded until its
sensors have reported or 30 s have passed.

### 8.5 Arrival and the robot

- **Arrival.** On the house Away -> Home edge with the sun below the horizon,
  rooms with `arrival: true` are marked `people` for one off delay. Real
  presence takes over if it appears; otherwise the room fades off. Away needs
  5 continuous minutes of not-home, which limits flapping.
- **Robot.** When the robot enters a vacant room, darkness is judged once
  (`lux < robot.dark`) and latched for the visit: dark gets `robot.level`,
  otherwise no light. This avoids the loop where the robot's own light makes
  the room "not dark". If a person arrives the room goes to the people level by
  walk-in. If the person leaves and the robot stays, the room drops to the
  robot level over 30 s when the sun is below 6 degrees, else off. Robot light
  never creates an override. The robot may light a room while the house is Away.

## 9. The link between brain and actuator

### 9.1 Protocol (version 1)

One TCP connection, brain is the client, actuator listens on 8732. Lines end
with `\n`, at most 200 characters. The first line must authenticate; anything
else before it closes the connection.

Brain to actuator:

```
AUTH <token> 1                     -> OK <driverVersion> <bootId>   | ERR AUTH
WATCH <id,id,...>                  -> OK, then one L line per light  (replaces the watched set)
SET <seq> <id> <level> <ms> [P]    -> OK <seq> when sent to the device | ERR <seq> RANGE|LIGHT|BUSY
CCT <seq> <id> <kelvin> <ms>       -> OK <seq>                         | ERR <seq> RANGE|LIGHT|BUSY
SNAP                               -> one L line per watched light, then END
PING                               -> PONG <on|off>                  (the Automation switch)
```

Actuator to brain, at any time:

```
L <n> <id> <level> <target|-> <kelvin|-> <rampLeftMs|->    a watched light changed
S <n> <room> <scene>                                         a keypad scene was pressed
A <on|off>                                                   the Automation switch changed
```

- `<n>` counts up from 1 for each actuator boot. A gap tells the brain it
  missed something; it sends `SNAP`.
- `level` 0-100 and `ms` 0-60000, otherwise `ERR RANGE`. A light not in the
  watched set gives `ERR LIGHT`.
- The actuator queues device commands. A newer `SET` for the same light
  replaces a queued one. `P` puts a command ahead of the queue (walk-in).
  Spacing between device commands starts at 100 ms; **CHECK 2** finds what the
  controller tolerates (the old driver used 250 ms without a recorded reason).
- For LIFX, `target`, `kelvin` and `rampLeftMs` come from proxy variables 1110,
  1202 and 1121. For Lutron they are `-`.
- Token: actuator property "Brain Token"; the brain reads `DLS2_TOKEN` from the
  1Password Environment "Portainer".
- The brain sends `PING` every 10 s and `SNAP` every 60 s. No `PONG` in 5 s
  means reconnect with backoff 1, 2, 5, 10, 30 s.

### 9.2 Ours or a hand

For each `L` line the brain looks at that light's last 3 commands.

- **Lutron** reports the target once, at once. A level equal to a recent
  command's target is ours. Anything else is a hand.
- **LIFX** reports its own target. A target equal to a recent command's target
  is ours, whatever the level is doing mid-ramp. Anything else is a hand.
  **CHECK 3** confirms what a hand in the LIFX app looks like in these variables.
- Level lines that arrive within 5 s of an `S` line for the same room belong to
  the scene (a Lutron keypad scene moves its own loads).
- A mismatch is acted on only when a second report (the next `L` or `SNAP`)
  still shows it. One stray line cannot create an override.

### 9.3 Reconcile after a restart or reconnect

The brain takes a `SNAP` and, for each light with no saved override:

| Reported level against target | Room occupied | Room vacant |
|---|---|---|
| within tolerance | adopt, send nothing | adopt, send nothing |
| differs | treat as a hand: override, send nothing | fade to target (normally off) |

A mismatch in an occupied room is never "corrected". The cost of guessing wrong
is fighting a person, so the brain leaves it alone.

### 9.4 The Automation switch

The actuator has a property and two commands, Automation On and Off, usable
from Composer programming and Navigator. Off: the brain keeps computing and
sends nothing. This replaces DLS's Enabled and Presence Lighting switches. Each
room also has `enabled:` in the config.

## 10. Config

One YAML file in git, mounted read-only into the brain, validated at load. A
room with an unknown light, sensor, profile or key is refused with the reason
logged and alerted; the other rooms run. Unknown keys are errors. Durations
are written `90s`, `20m`, `4h`. Connection settings (actuator host, port,
token, people, Life360) stay in the environment as today.

```yaml
wake: { workday: "06:45", weekend: "08:00" }          # OWNER 1

profiles:
  living:
    hand: full
    daylight: true
    off_delay: 20m
    fade_in: 2s
    curve: [["00:00", 5], ["wake-30", 5], ["wake", 30], ["sunrise+120", 70],
            ["sunset", 70], ["sunset+60", 45], ["21:00", 45], ["23:30", 20]]
  utility:
    hand: level
    off_delay: 60s
    fade_in: 1s
    fixed_while_occupied: true
    interp: step
    curve: [["06:30", 80], ["21:00", 20]]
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
    cct:   [["12:00", 4000], ["sunset", 2700], ["21:00", 2200]]

rooms:
  living_room:
    profile: living
    source: sensor
    sensors: [tv_epp, bar_epp]
    daylight: { lux: bar_epp, dark: 2, bright: 12, own_light: [[0,0],[25,1.7],[50,5.1],[100,13.3]] }
    lights: [331, 333, 335]
    arrival: true
    dls_key: LivingRoom                 # name the old driver and Composer use
    scenes:
      Max:     { 331: 100, 333: 100, 335: 100 }
      Evening: { 331: 50, 333: 50, 335: 50 }
      Dinner:  { 331: 50, 333: 75, 335: 50 }
      "Off":   { 331: 0, 333: 0, 335: 0 }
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
    with: [living_room]                 # OWNER 4
    lights: [{ id: 480, enabled: false }, 478, 476]     # 480 is the broken Living Room lamp; confirm the id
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

sensors:
  tv_epp:      { host: 172.21.1.73,  entity: occupancy, pir: motion, track: tracking_presence, night_pir: ignore, static_range_m: 4.0 }
  bar_epp:     { host: 172.21.1.119, entity: occupancy, pir: motion, track: tracking_presence, night_pir: ignore, static_range_m: 4.0 }
  laundry_ep1: { host: 172.21.1.105, entity: mmwave, pir: pir }
sensor_night: { from: "23:00", to: "07:00", stuck: 10m }
```

- Levels are percent. Values in `curve`, `daylight` and `scenes` are starting
  points to tune by eye; the Living Room evening values (45, then 20 by 23:30,
  5 by midnight) are the owner's 2026-12-02 answer.
- The Living Room scenes above are placeholders. The old config defines scenes
  only for the lamps; **CHECK 6** reads the Composer programming to see what the
  four keypad buttons actually do before scenes are written.
- `static_range_m` sets both the sensor's maximum and trigger range and is
  written to the sensor on connect, as today.
- Dropped from the old config with no replacement: per-light window facing and
  gain, `on_daylight`, room `type`, `follow`, the morning block, lux targets by
  time, `nightAfterDark`. Their jobs are done by the curve and the daylight factor.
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
- **CHECK 6** also decides whether the Room Occupied / Room Vacant / Lighting Held events are kept: only if Composer programming uses them.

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
scene programming back, and that room's entries removed from the state file.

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
- The 26 existing presence tests stay. The 41 DLS simulator suites retire with DLS; the incidents they encode were replayed through this design in the audit, and each one that could still happen has a rule here (confirm and retry, check before write, degraded sensors, robot latch, hand scope, grace across a curve change).

## 15. Hardware checks

**Done 2026-12-02** (Upstairs 337, Table Lamp 482, Laundry 568; all restored):

- Lutron reports one level event per command, carrying the target, in the same second. No intermediate values.
- A 60 s `RAMP_TO_LEVEL` glides on Lutron: Laundry 0 -> 80 over 60 s, lux rose steadily from 1.4 to about 38 with no jump. Longer single ramps are untested and not used. The wake failure of that morning used the separate LEAP `Fade Dimmer` command.
- LIFX proxies advertise a 60000 ms ceiling for brightness and colour fades. That is why a 30-minute ramp reached a bulb as an instant change on 2026-11-18.
- LIFX exposes target brightness (1110), ramp time left (1121), current and target colour temperature (1202, 1212) and its range (1300; lamp 482 is 2500-9000 K).
- `SET_COLOR_TARGET` works: lamp 482 moved from 3010 K to a reported 2710 K.

**Still to do:**

| # | Check | Decides |
|---|---|---|
| 1 | A TCP connection to a Control4 server socket stays up for hours | one connection, or polling |
| 2 | Shortest safe gap between device commands | S1 for rooms with several lights |
| 3 | What variables 1001 and 1110 do when a LIFX lamp is changed in its own app, and during our ramp | LIFX hand detection |
| 4 | Lowest level at which each Lutron load lights (`min_on`); the laundry lux sensor can measure 568 | wake and dusk first step |
| 5 | DLS accepts a room with curtains and no lights | lamp cutover |
| 6 | Read Composer programming: what the four keypad buttons run, and whether anything uses DLS events | scenes, events |
| 7 | ESPHome lux units against the Control4 variable units | thresholds |
| 8 | Night own-light table for the Living Room; lamp and TV light reaching the bar EPP | daylight factor |

Checks 5, 6 and 7 are reads. 1 to 4 need the actuator or send commands.

## 16. Owner decisions needed

Each has a default; the build proceeds on the default unless changed.

1. **Weekend mornings.** What time should the morning light start on days off? Default 08:00.
2. **Lights turned off by hand while you stay in the room.** Default: they stay off until you leave. (The old driver brought them back at dusk; the owner was unsure about that.)
3. **Laundry switch.** Today, switching the laundry light off while standing in it turns it back on, because presence owns on and off there. Default: keep.
4. **Lamps while Away.** If the phone reads Away but someone is in the Living Room, the Downstairs lamps behave as if Home. Default: yes.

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

1. **The night stuck rule is software dropping a person.** mmWave itself is unlikely to miss someone in range. The rule that treats 10 minutes without motion as a stuck target cannot tell a cat-shaped ghost from a person sitting still. More sensors help: two sensors agreeing is better evidence than a timer.
2. **Unsensed space.** The kitchen and dining area have no sensor. Twenty minutes there reads as an empty Living Room.
3. **Daylight thresholds** are placeholders until a day of shadow data exists. Wrong values give a level that is smoothly and consistently wrong.
4. **liesa is a single point.** If the brain dies with lights on, nothing turns them off until it is back.
5. **Low-end behaviour** is unmeasured (check 4).
6. **`assumed` rooms are guesses** by definition. Each sensor added removes one.
7. **Not every line of the old driver was read.** The audit replayed the changelog's incidents; a guard added for an unrecorded reason could still be lost.
8. **This document has not met hardware.** Expect a tuning week. A fix that changes a number in a profile is the design working. A fix that needs a new remembered flag is a design change: it goes into the state table first, or it does not go in.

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
