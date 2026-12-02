# DLS 2 — rewrite brief

Status: brief for sign-off, 2026-12-02. Nothing here is built. Replaces
`docs/dls-rearchitecture-review.md` as the plan; that document's diagnosis (its
section 4) is accurate and still worth reading, but its cure keeps the old design.

Basis for this brief: the 1.17.15 driver and its changelog, the live
`dls_presence.py` 1.6.7 and `rooms.json` on liesa, the owner's recorded decisions,
the 2026-11-26 presence lighting research, and a fresh pass over published
lighting research (section 14). Items marked **UNVERIFIED** have not been tested
on the hardware.

## 1. Goal

Nobody should be able to tell the lighting system exists. Not too bright, not
too dark, no visible steps, no surprises. It has to work today with two sensor
rooms and a handful of Lutron loads, and get simpler, not harder, as sensors and
switches are added.

What "seamless" means, as things a person can observe:

| # | Rule | Target |
|---|---|---|
| S1 | Walk into a dark room | lights begin to rise within 1 s of the sensor seeing you |
| S2 | While someone is present | lights never turn off and never drop sharply |
| S3 | Automatic changes while occupied | too slow to see (section 6) |
| S4 | A touch (dimmer, keypad, app) | wins at once and stays until the room empties |
| S5 | Same room, same conditions | same level, every day |
| S6 | Restart of any component | no visible change |
| S7 | Any automatic on or off | a fade, never a snap |

These seven rules are the acceptance test. The old 41 simulator suites are not.

## 2. Decisions already made by the owner

- The brain runs in Python on liesa. The EA-1 is not powerful and Composer
  imports restart the driver mid-fade.
- It must be functional now with few sensors and few Lutron loads, and grow.
- Circadian lighting as far as the hardware allows: the Lutron ceiling loads are
  fixed 4000 K; only the LIFX lamps can change colour temperature.
- Smooth lighting. The Upstairs wake, which reaches its level in about 2 s, is
  the example of what is wrong today.
- The Rooms JSON is too painful to edit. Config has to be small.
- Earlier decisions that still stand are listed in section 10.

## 3. Why the current design cannot converge

DLS is a scheduler with presence added later. It acts on **edges**: the on
window opens, 23:30 arrives, a hold expires, enforcement re-sends an off. Every
edge needs a latch (`wasInWindow`, `offEnforce`, `manualOn`, `offHold`,
`overrideUntil` ...), every latch has to survive a reload, and every latch
competes with a hand on the switch. 56 releases in two weeks mostly added or
repaired latches.

DLS 2 has **no edges**. It keeps asking one question: given who is in the room,
the time, and the daylight, what should this room look like right now? Then it
moves the lights gently toward that answer.

## 4. Architecture

```
ESPHome sensors ─┐
Roborock bridge ─┤
UniFi / Life360 ─┼─>  dls-brain (Python, liesa)  ──TCP lines──>  dls-actuator (Lua, EA-1) ──> Lutron / LIFX
arrival triggers ┘         ^   one config file                         │
                           └──────── HTTP: level changes, scenes ──────┘
```

**dls-brain** — the existing `dls-presence` service, grown. It already owns the
sensors, house Home/Away, the night and cat rules, health and metrics. It gains
the lighting decisions. One process, one config file, one log.

**dls-actuator** — a new, small Control4 driver (target: a few hundred lines).
It does three things and decides nothing:

1. Executes "set light N to level L over T ms" and "set light N to K kelvin".
2. Reports every light level change and every keypad scene press to the brain.
3. Reports its own health.

**Why a driver at all, not pyControl4 from Python:** as far as I know pyControl4
gets its Director token through the Control4 cloud account, which adds a cloud
dependency to every restart. **UNVERIFIED**; check before ruling it out for good.

**Failure behaviour**

| Failure | Result |
|---|---|
| liesa or the brain is down | Automation pauses. Lights stay as they are. Dimmers, keypads and the app work normally. The actuator does nothing on its own. |
| EA-1 or actuator is down | Brain keeps deciding, sends fail, alerts after 10 min (existing behaviour). |
| A sensor drops | That room's occupancy goes unknown, holds its last state for 180 s, then falls back to the room's `assumed` rule (section 5.2) instead of going dark. |
| Brain restarts | It reads current light levels from the actuator, reloads overrides from disk, recomputes. No commands unless something is actually wrong (rule S6). |

## 5. The core model

### 5.1 One loop, one pure function

Per room the brain holds three facts:

- **occupancy**: who is there (nobody, people, robot) and since when;
- **override**: lights a human has taken over (empty most of the time);
- **last command** per light: what the brain last asked for and when the fade ends.

Once a second it computes `desired(room, now)` for every light:

```
desired = profile curve (time of day)          how bright this kind of room should be now
          x daylight factor                    less electric light when daylight is doing the job
          x source mix                         ceilings by day, lamps in the evening
          gated by occupancy                   nobody there -> off (after the room's delay)
```

`desired` has no memory. Same inputs, same answer. That is what makes rule S5
(consistency) and S6 (restart-proof) hold by construction. "23:30" is no longer
an event; it is just a point where the curve keeps going down.

Then for each light: if a human owns it, leave it. Otherwise move it toward
`desired` under the smoothness rules (section 6).

### 5.2 Occupancy sources — how it works today and grows

Each room names where its occupancy comes from. All three run the same code.

| `source` | Meaning | Rooms today |
|---|---|---|
| `sensor` | A presence sensor says so. | Living Room, Laundry |
| `assumed` | No sensor yet: treated as occupied while the house is Home and inside the room's hours. | Upstairs, Guest Bedroom, the LIFX lamps |
| `manual` | The brain never turns it on. Once a person turns it on, the brain only shapes the level. | future bedrooms, if wanted |

Adding an FP300 to a room changes `assumed` to `sensor` and lists the device.
Nothing else changes. A room with no Lutron loads lists only its lamps. This is
how more sensors make the system simpler: each one deletes a guess.

Occupants are typed. **People** get the profile's levels. The **robot** gets
light only if the room is dark, at a modest level, never creates an override,
and loses to people. Room occupancy outranks house Away (parents can be home
while the phone is away). **Arrival** (house Home edge after dark) marks the
arrival rooms occupied for one off-delay, so they light and then fade if nobody
is seen.

### 5.3 One override, not eleven

Any light change the brain did not ask for is a human. That light is theirs:

- in a `sensor` room, until the room has been empty for its off delay;
- in an `assumed` room, until the next day-part boundary (morning, day, evening,
  night), or until turned off by hand if it was turned on outside the room's hours.

A keypad scene is the same thing applied to the whole room. "Off" is a scene:
the room stays off until it empties and someone comes back, or until the next
day-part. No 120-minute timers, no "until noon", no enforcement re-sends.

When a held room empties, its lights fade off like any other and the override
is cleared. Overrides are the only lighting state written to disk.

### 5.4 Telling a hand from our own fade

The brain knows every command it sent: target, start level, fade end. Feedback
inside that envelope is ours. Anything else is a human. Because the brain only
moves a light a point at a time while a room is occupied (section 6), the
envelope is narrow and a hand on the dimmer stands out. This replaces the
8-point band heuristics spread through the old driver with one function that
can be tested against recorded feedback.

**UNVERIFIED and must be measured first (section 12):** how Lutron reports level
during a fade (target at once, or intermediate values). The old spec's V1 test
was never recorded.

## 6. Smoothness rules

Enforced in one place, the function that sends commands. Nothing bypasses it.

| Situation | Rule | Why |
|---|---|---|
| Any automatic change | always a fade | S7 |
| Walk-in | 1-2 s fade to the current target | Lutron's own dimmer fade-on options are 0.75-15 s |
| Vacancy | fade out over 30 s; re-entry during the fade or within 120 s after restores the previous levels at once | Lutron delayed fade-to-off default is 30 s; grace restore already decided |
| Drift while occupied (daylight, curve) | at most 1 level point per 30 s, each as a 30 s fade | old loop jumped 30 -> 100 in 2 s; studies of slow dimming found most people do not notice until the cut reaches roughly 30% |
| Any fade longer than 60 s | the brain steps it: one small step, a fade of at most 60 s, repeat | a single long `RAMP_TO_LEVEL` reached a LIFX bulb as an instant off (2026-11-18); see wake below |
| End of a window (wake, assumed hours) | fade out over minutes, never a drop | today the wake window ends with a 0 |
| Dark room at night | walk-in level is the night level (5%), not the day level | owner decision |

Dimmers are not linear to the eye: Lutron's own note puts 10% measured light at
about 32% perceived, and 1% at about 10%. So steps matter most at the bottom.
Low-level fades use one-point steps.

**Wake ramp (the Upstairs problem).** On 2026-12-02 at 06:15:57 DLS 1.17.14 sent
light 337 one Lutron `Fade Dimmer`: 15% over 1800 s. The owner saw it at
brightness in about 2 s. The log cannot confirm the level reached, but the
single long fade is not trusted any more. DLS 2 ramps 0 -> 15% as fifteen
one-point steps, one every 2 minutes, each a 60 s fade, ending at the wake time
(06:45), then holds, then fades out over 5 minutes when the room's hours end or
the house goes Away. Published dawn-simulation studies used 30-minute linear
ramps, which matches the owner's preferred Lutron-style 30-minute fade.

## 7. Circadian lighting with fixed 4000 K ceilings

The published consensus (Brown et al. 2022) is: at least 250 melanopic lux at
the eye by day, at most 10 from three hours before bed, at most 1 during sleep.
The EPP cannot measure that (it reads lamp light about 8x low), so these are
used as **ratios and direction**, not targets: bright days, a long glide down
through the evening, near-dark nights.

Two levers, and only two, with this hardware:

1. **Brightness curve.** Each profile has a level per day-part (day, evening,
   wind-down, night) and the brain glides between them; there are no steps at
   the boundaries. Wind-down runs 21:00 -> 23:30, matching a 3-hour pre-bed
   window for a 06:45 wake.
2. **Source mix.** Ceilings (4000 K) carry the day. Through the evening their
   level glides down while the LIFX lamps come up warm; by wind-down the lamps
   carry the room and the ceilings sit at or near their night level. The lamps
   run 4000 K at midday, 2700 K by sunset, 2200 K through wind-down (each lamp
   clamped to its own range).

Dimming matters more than colour here. Published comparisons show colour
temperature is a weak predictor of melanopic content between LED products, and
the 2700 K and 4000 K ranges overlap. A 4000 K ceiling at 10% is a better
evening light than a 2700 K lamp at 80%.

Starting profile levels are in section 9. They are starting points to tune by
eye over the first week, not researched constants.

## 8. Daylight: follow lux without chasing it

The owner's rule stands: rooms follow lux, not a modelled guess. What changes is
how. The old driver ran a closed loop on a sensor that sees its own lamps, reads
them about 8x low and reports in 0.5 lx steps. It needed a seed, a step cap, a
saturation latch, a staleness freeze and a windup guard, and still hunted.

DLS 2 estimates **daylight** and looks the level up:

```
daylight_estimate = sensor_lux - what our own lights add at their current level
daylight_factor   = 1 when daylight_estimate is low, 0 when it is high, linear between
```

- "What our own lights add" is a per-room table measured once at night. One
  already exists for the Living Room (bar-cabinet EPP, device 603, 2026-11-26):
  lights at 0 / 25 / 50 / 100% read 1.8 / 3.5 / 6.9 / 15.1 with 1.8 of daylight,
  so the lights add about 0 / 1.7 / 5.1 / 13.3 sensor units.
- The estimate is a 5-minute median, with a dead band, feeding the 1-point-per-
  30-s drift rule. A cloud passing does nothing visible.
- Use the bar-cabinet EPP for the great room. On 2026-12-02 the TV EPP read 2.26
  where the bar EPP read 20.1 in the same room.
- If lux is stale or missing, fall back to sun elevation and cloud cover (the
  existing model, ported to Python).
- Small rooms (`utility` profile) do not adjust while occupied: fixed walk-in
  level, lux only decides whether the robot needs light. Owner decision.

**UNVERIFIED:** the low/high thresholds need one calibration day, and the table
needs repeating at night with no daylight. This is the largest tuning risk in
the design.

## 9. Config: one small file

One YAML file in git, read by the brain, validated at load (unknown light id,
unknown sensor, unknown profile -> that room is refused and the reason logged;
the others still run). The actuator has no room config at all. This replaces
both the Rooms JSON and `rooms.json`, and removes the hand-sync between them.

Tuning lives in **profiles**; rooms are a few lines each.

```yaml
day_parts: { morning: "wake", day: "sunrise+150", evening: "sunset-60", winddown: "21:00", night: "23:30" }
wake: "06:45"            # workdays

profiles:
  living:  { levels: {morning: 30, day: 70, evening: 45, winddown: 20, night: 5}, daylight: true,  off_delay: 20m, fade_in: 2s }
  utility: { levels: {morning: 80, day: 80, evening: 80, winddown: 20, night: 20}, daylight: false, off_delay: 60s, fade_in: 1s, fixed_while_occupied: true }
  bedroom: { levels: {morning: 15, day: 40, evening: 30, winddown: 15, night: 0}, daylight: true,  max: 40 }
  lamps:   { levels: {morning: 0,  day: 0,  evening: 50, winddown: 35, night: 0}, cct: {day: 4000, evening: 2700, winddown: 2200} }

rooms:
  living_room:
    profile: living
    source: sensor
    sensors: [tv_epp, bar_epp]
    lux: bar_epp
    lights: [331, 333, 335]
    arrival: true
  laundry:
    profile: utility
    source: sensor
    sensors: [laundry_ep1]
    robot: Laundry
    lights: [568]
  downstairs_lamps:
    profile: lamps
    source: assumed                # owner decision: lamps are not presence-based
    lights: [480, 478, 476]
    away_lamp: { light: 480, level: 30, until: "22:30" }
  upstairs:
    profile: bedroom
    source: assumed
    hours: "sunset-60..22:30"
    lights: [{ id: 337, max: 30 }]
    wake: { days: [mon, tue, wed, thu, fri], ramp: 30m, level: 15, hold_until: "07:45" }
  guest_bedroom:
    profile: bedroom
    source: assumed                # open question 3: should this be manual?
    hours: "sunset-60..22:30"
    lights: [482]

sensors:
  tv_epp:      { host: 172.21.1.73,  night_pir: false, static_range_m: 4.0 }
  bar_epp:     { host: 172.21.1.119, night_pir: false, static_range_m: 4.0, lux_device: 603 }
  laundry_ep1: { host: 172.21.1.105, entity: mmwave, pir: pir }
```

That is the whole house today: 5 rooms, about 45 lines, against 55 possible keys
per room now. The existing editor page can be cut down to match, but the file is
meant to be readable without it. Levels above are starting points.

## 10. Owner decisions carried over

Each is already recorded; DLS 2 keeps them as rules, not as code paths.

- Room occupancy outranks house Away. A room that empties while Away turns off normally.
- Living Room: 20-minute vacancy delay; 30 s fade out; 120 s grace restore; night walk-in about 5%.
- At 23:30 an occupied room glides down slowly; it is never switched off under someone.
- Night is presence-only: off a short time after the room empties.
- Small rooms: off about 1 minute after vacancy; fixed walk-in level (about 80% day, 20% evening); a hand changes brightness only, presence owns on/off.
- The LIFX lamps are not presence-based.
- A manual or scene level holds until the room empties. A lamp turned on by hand after the room's hours stays on until turned off by hand.
- "Off" must not hold for a long fixed time; it ends on occupancy and time.
- The robot may light the laundry while Away; robot light never counts as a hand and never outranks people.
- Arrival lighting on the Home edge after dark, no minimum Away time, level by time of day.
- Dim-to-warn is dropped (mmWave does not false-vacate).
- Cats roam the great room at night: PIR is ignored at night on the great-room EPPs, a 10-minute stuck rule applies, and only sustained motion restores.
- Wake: gentle 30-minute fade, 15% end level. Upstairs capped at 40% (light 337 at 30%).
- Downstairs finished fading by midnight (23:30 start of night).
- Mornings: low light on a dark morning when someone is present.
- Keypad scenes Max / Dinner / Evening / Off (buttons 1007 / 999 / 1003 / 995) keep working.
- Local control preferred; no Home Assistant; no paid drivers.

Keypad scenes get a small `scenes:` block per room (levels per light), omitted
above for length. Composer programming keeps calling one driver command
(`ApplyScene ROOM SCENE`); the actuator forwards it and the brain applies it as
a whole-room override.

## 11. The actuator driver

New driver, new port (8732), so DLS 1.17.15 keeps running on 8730 for rooms not
yet moved. It holds no room config; the brain tells it which lights to watch.

**Brain -> actuator** (TCP lines, token last, one reply per line; the same
mechanism as today's 8730 feed):

```
WATCH <id,id,...> <token>            lights to report on            -> OK
LEVEL <lightId> <0-100> <ms> <token> fade to level                  -> OK | ERR ...
CCT   <lightId> <kelvin> <ms> <token> colour temperature (LIFX)     -> OK | ERR ...
GET   <lightId> <token>              current level                  -> OK <level>
PING  <token>                        health                         -> OK <driverVersion>
```

**Actuator -> brain** (HTTP POST to the brain's existing port 8731, the same
`C4:urlPost` path the Loki log already uses):

```
{"t":"level","id":331,"v":40}
{"t":"scene","room":"living_room","scene":"Evening"}
```

**UNVERIFIED:** the delay of `urlPost` for level events. If it is slow, switch to
one long-lived TCP connection with the actuator pushing lines.

**Platform facts the actuator must keep** (each cost a night to learn; line
numbers are in `Daylight_Lighting_Scheduler_driver.lua` 1.17.15, 4,084 lines):

- Level: `C4:SendToDevice(id, "RAMP_TO_LEVEL", { LEVEL = n, TIME = ms })` for both Lutron and LIFX proxies (L1101). Integer level, milliseconds.
- Colour: `C4:SendToDevice(id, "SET_COLOR_TARGET", { LIGHT_COLOR_TARGET_X, LIGHT_COLOR_TARGET_Y, LIGHT_COLOR_TARGET_MODE, LIGHT_COLOR_TARGET_RATE })` (L1150). The driver's own header calls these parameter names unverified against hardware. Kelvin to xy conversion is at L842.
- Feedback: light level is variable 1001 on the proxy; `C4:RegisterVariableListener(id, 1001)`, `OnWatchedVariableChanged(idDevice, idVariable, strValue)` (L216, L3216). Unregister listeners for lights no longer watched.
- Send queue: one device command per 250 ms (L1085).
- A fade of minutes in one command is not honoured; keep each fade at 60 s or less.
- Every `C4:UpdateProperty` in `pcall`. `C4:UpdatePropertyList` raises on this firmware; do not use dynamic lists.
- `OnDriverLateInit` must catch a load failure and still start the listener and timers (the 2026-11-17 import left the driver loaded but dead, lights on all night).
- `C4:JsonEncode` writes Lua arrays as objects; build JSON by hand.
- A 2xx from `urlPost` is success even when the error string has text.
- `OnDriverInit` adds variables once per load; `OnDriverDestroyed` cancels timers and destroys the server.
- Timers: `C4:SetTimer(ms, fn, repeating)`, callbacks in `pcall`.
- Composer rules in `docs/composer-update-notes.md` (file name, version bump, no XML declaration) and the repo pre-flight (`tools/check_c4z.py`, `build_c4z.py`) apply.
- Keep the outside-check surface the watch list relies on: `HEARTBEAT`, `LAST_ERROR`, the Loki version beacon. `LAST_ON_EDGE`, `LAST_OFF_EDGE` and `OFF_RAMP_DONE` describe edges that no longer exist; the checks that read them move to the brain's log.

## 12. Measure before building

Four short hardware checks. Their answers change the design, so they come first.

1. **Lutron feedback shape.** Send a 30 s fade to light 331 and log every 1001 value with timestamps. Decides the "ours or a hand" envelope (5.4).
2. **Lutron long fade.** Does a 60 s `RAMP_TO_LEVEL` glide on a LEAP dimmer? Does a 120 s one? Decides the step length (section 6).
3. **Colour command.** Confirm `SET_COLOR_TARGET` moves a LIFX lamp to a requested kelvin, since the old header flags it as unverified.
4. **Event delay.** Time from a hand on a dimmer to the brain receiving the event (section 11).

Plus one evening task: repeat the lamp-contribution table at night for the
Living Room (section 8).

## 13. Build order and cutover

0. **Housekeeping.** The live `dls_presence.py` (1,575 lines) is ahead of the repo copy (1,417 lines) though both say 1.6.7. Commit the live file first. Pin the Python dependencies; the container installs unpinned packages at every start.
1. The four checks in section 12.
2. Actuator driver, with a small c4sim suite for its protocol and load safety.
3. Brain: split the single file into sources, occupancy (kept as is, it works), model (`desired`, pure), sender (smoothness rules), Control4 link, config. Port sun and cloud.
4. **Shadow mode.** The brain computes and logs decisions for every room while DLS still drives the lights. Compare for at least one evening and night.
5. Move rooms one at a time, removing each from the DLS Rooms JSON in the same step: Laundry first (simplest), then Upstairs (wake), the lamps, the Living Room last.
6. Curtains stay in DLS 1.17.15 until every light has moved. They share only the sun model, so they become a separate small module later. Then DLS is retired.

Rollback is per room: set `enabled: false` on the room in the YAML and put it
back in the Rooms JSON.

The code can be written in a day. Whether it meets rules S1-S7 can only be seen
over real evenings and nights, which is what the shadow step and the room-by-
room order are for.

**Tests.** Table-driven tests on `desired()`: one per rule S1-S7 and one per
line of section 10. A replay harness feeds recorded sensor events
(`/data/presence-events.csv`) and light feedback from Loki through the model.
The 26 existing presence tests stay. The 41 DLS simulator suites are retired
with DLS, not ported: they test latches that no longer exist.

## 14. Research used

- Brown et al. 2022, PLoS Biology, daytime / evening / night light recommendations: https://pmc.ncbi.nlm.nih.gov/articles/PMC8929548
- Colour temperature as a weak predictor of melanopic content: https://pmc.ncbi.nlm.nih.gov/articles/PMC9684473
- US DOE, blue-light characteristics by LED colour temperature: https://www.energy.gov/eere/ssl/articles/selected-blue-light-characteristics-various-outdoor-lighting-sources-equivalent
- Lutron measured vs perceived light (secondary copy): https://manuals.plus/m/e3c584d72401948f27d455e9e75ddb46feb491caaa88e9305c3e0c12ec369e28
- Lutron dimmer fade options: https://assets.lutron.com/a/documents/048847_eng.pdf
- Slow dimming going unnoticed to about 30% (secondary summary of Newsham's work): https://www.facilitiesnet.com/facilitiesmanagement/article/Research-Finds-Occupants-Dont-Perceive-Changes-in-Lighting-Quality-as-Lights-Dim--3399
- Dawn simulation, 30-minute ramps: https://pubmed.ncbi.nlm.nih.gov/23841684/
- Open- vs closed-loop daylight sensing: https://www.lrc.rpi.edu/programs/nlpip/tutorials/photosensors/feed.asp
- Everything Smart mmWave off-delay guidance: https://docs.everythingsmart.io/s/products/doc/110421f8-4b5f-4f2a-ae08-652003eb1597
- Presence lighting research 2026-11-26 (Notion, 24 sources) and the lux diagnosis of 2026-12-02 (shared memory).

Several of these were read as summaries, not full papers. The numbers set
defaults; none of them is load-bearing for correctness.

## 15. Owner answers (2026-12-02)

1. **Evening ceilings.** Dimming through the evening is expected. The Living Room
   lamp is broken and is the only lamp in that room, so the lamps cannot carry it:
   the Living Room ceilings stay the main evening light and glide down on their
   own curve (start: 45% at evening, 20% by the end of wind-down, 5% night). Tune
   by eye in the first week. The broken lamp is listed as `enabled: false` so it
   is never commanded or reported offline.
2. **Wake.** 15% reached by the alarm (06:45). Off around 07:30 to 08:00: hold
   to 07:45, then a 5-minute fade out. This replaces the 07:15 figure in section 6.
3. **Guest bedroom lamp.** Stays `assumed` (on in the evening) for now; it adds a
   lived-in look.

No further research is needed before building. What remains unknown is hardware
behaviour, which the four checks in section 12 answer.

## 16. Hardware check results (2026-12-02, Upstairs 337 and Table Lamp 482)

Run through openComposer; levels and colour were put back and the DLS hold on
Upstairs was released afterwards.

1. **Lutron feedback shape: answered.** A `RAMP_TO_LEVEL` to 337 (30 -> 10 over
   30 s, then 10 -> 30 over 60 s) produced exactly one level event each, carrying
   the **target** value, in the same second the command was sent (DLS remote log:
   "manual change Upstairs 337 level 10 last 30" at the send time). There are no
   intermediate values. Consequence for 5.4: on Lutron, "ours or a hand" is a
   simple compare of the reported value with the last commanded target; no
   envelope or band is needed.
2. **Lutron 60 s fade: confirmed, it glides.** Laundry 568 was sent
   `RAMP_TO_LEVEL` 0 -> 80 over 60 s at 17:48:51 and the laundry EP1 lux was
   sampled every 2 s. Lux rose steadily: 1.4 at 17:49:00, 4.8 at :08, 9.2 at
   :20, peaking near 38 at 17:49:54, one minute after the command. No jump at
   the start. (Readings wobble between about 17 and 38 in the upper half; the
   EP1's calibration curve is known to be non-monotonic there.) DLS then faded
   the vacant room off as designed. So a 60 s `RAMP_TO_LEVEL` is safe on Lutron.
   Longer single ramps are untested; the wake failure of 2026-12-02 used the
   separate LEAP `Fade Dimmer` command, which stays untrusted.
3. **LIFX limits: found.** The LIFX proxy advertises `brightness_rate_max` 60000
   ms and `color_rate_max` 60000 ms. That is the reason a 30-minute ramp reached
   a bulb as an instant change (2026-11-18): 60 s is the driver's ceiling, so the
   60 s step rule is a hard limit for LIFX, not a guess.
4. **LIFX target variables: found.** LIFX lights expose target brightness
   (variable 1110) and remaining ramp time (1121, updated each second). The
   actuator can report these, so a hand is told from a fade directly.
5. **Colour command: confirmed.** `SET_COLOR_TARGET` with x 0.4599, y 0.4106,
   mode 1, rate 5000 moved lamp 482 from 3010 K to a reported 2710 K. Current
   CCT is variable 1202, target 1212. Lamp 482 advertises 2500-9000 K, so the
   2200 K wind-down value in section 7 clamps to 2500 K on this lamp; read each
   lamp's range from variable 1300 instead of configuring it.
6. **Event delay: partly answered.** The level event reached a driver on the
   EA-1 within the same second as the command. The driver-to-brain hop is still
   to be timed once the actuator exists.

## 17. Known risks and edge cases in this design

The design removes one class of bug (latches, schedule edges, reload state, two
configs). It does not remove these. Each needs a decision or a test, and some
will only show up by living with it.

1. **Sensors decide rule S2, not the architecture.** A still person can be
   dropped; a cat or a stuck static target can hold a room. The 10-minute night
   stuck rule can switch lights off on a person sitting still at night.
2. **Unsensed space.** The great-room sensors do not cover the kitchen or
   dining area. Someone there for more than 20 minutes reads as an empty
   Living Room, and its lights fade off.
3. **"Not ours, so a human" has false positives.** A LIFX bulb that loses power
   and returns at full brightness, a Lutron timeclock or scene, Composer
   programming, "All Lights Off", a voice command, and DLS itself during the
   migration all look like a hand and create an override.
4. **Rooms without a sensor still need a time rule.** In `assumed` rooms an
   override ends at the next day-part boundary. A level set at 20:55 can be
   taken back at 21:00. This is the old kind of edge and stays until the room
   gets a sensor; a minimum hold time softens it.
5. **A scene is lost when the room empties.** Set Dinner, leave for 25 minutes,
   come back to the automatic level. May or may not be wanted.
6. **Daylight estimate is the weakest part.** The sensor is coarse and the EP1
   curve wobbled during the 2026-12-02 test. Wrong thresholds give a level that
   is smoothly, consistently wrong. Lights coming on from fully off at dusk in
   an occupied room are visible however slow the fade.
7. **liesa is a single point.** If the brain dies while lights are on, nothing
   turns them off. A dead-man rule in the actuator would fix that and add an
   edge of its own. The container also installs packages at start, so a restart
   with no network does not come back.
8. **Low-end levels are untested.** A 5% night level or a 1% wake step may be
   below a Lutron load's low-end trim (no light, or flicker).
9. **House Home/Away errors** (phone on Android Auto, Life360 stale) switch
   `assumed` rooms on or off wrongly.
10. **Wake, arrival and the robot are still special inputs.** Fewer than the
    eleven owners today, but each is a place for a bug.
11. **Not everything in the old driver was read.** The extraction covered the
    platform facts and the changelog. A guard that exists for a reason nobody
    wrote down could be lost.

Expect a tuning week. The test of the design is what kind of fix each problem
needs: changing a number in a profile is the design working; adding a new flag
that has to survive a restart is the old problem coming back.