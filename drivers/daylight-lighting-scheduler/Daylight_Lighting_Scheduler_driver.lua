--[[
  Daylight Lighting Scheduler (DLS)
  DRIVER_VERSION: 1.17.15

  1.17.15 (2026-12-02): robot light handling in presence rooms.
    - Robot-originated light changes (while robot presence is active, or robot off during robotOffDelaySec) never
      create manual holds (overrideUntil, offHold, PR_HOLD) and are never logged as manual changes.
    - People presence wins: when people (esp) are active in the room, a robot level change is discarded and the
      presence level is restored. When a person joins a robot-only room, it promotes to the presence level.
    - Optional per-room presence.robotLight ({ dev, var, target, level } or true; defaults: dev/var from room.lux,
      target 18 sensor units [EP1 602/1015 ~41 real lux], level 35% bounded by max_level). When reported illuminance
      is already >= target, the room is not lit at all (and a robot turn-on is suppressed); otherwise lifted to the
      modest level bounded by max_level. Rooms without presence.robotLight behave as before.

  1.17.14 (2026-11-27): wake ramp started once per window. Lutron lights get one Fade Dimmer (the LEAP dimmer
    driver command, run by the processor) for the whole ramp; LIFX lights glide in 30 s steps. Lights may set
    "dev" (Lutron dimmer device id, default proxy id - 1).

  1.17.13 (2026-11-27): wake ramp is continuous. Each Update pass fades to the level due at the next pass over the
    whole Update interval (was: a 60 s fade to the current level, then flat until the next pass, which read as
    1-7-13-19-25 % jumps every 5 min on 2026-11-27).

  1.17.12 (2026-11-26): remote log resend loop. After the 23:33 off edge on 2026-11-26 every post reached Loki
    (Alloy answered 204) but the post callback still counted as failed, so the whole buffer was posted again
    every 15 s: Loki showed the off edge and step 1 of both fades 70+ times, which looked like the off edge
    re-firing. The lighting itself ran once and finished (one off edge, both fades stepped to the end).
    - A 2xx response code counts as delivered even when the callback's error string carries text.
    - A line is posted at most 1 + 3 times (REMOTE_LOG_RETRIES), then dropped, whatever the failure.
    - The failure reason (error string and code) is sent to the remote log once per change.

  1.17.11 (2026-11-26): audit fixes.
    - Daylight trigger follows lux ("rooms follow lux, consistency"). A room with a fresh lux sensor (a reading
      that changed within 30 min) triggers on lux only (lux.on_below, two samples, model D < 0.6). The modeled
      daylight index is a fallback only when the room has no lux sensor or its lux is stale, and then it also
      needs the sun below 10 degrees (a fully overcast winter noon gave D ~0.19 < 0.3 and fired at noon). A room
      without its own lux sensor first follows the house: it triggers once any lux-equipped on_daylight room has
      triggered today; the elevation-gated model applies only when there is no such room or all their lux is
      stale.
    - The on-window state (wasInWindow) is persisted, so a reload across the off time still sees the off edge;
      a reload deep in the off window still sends no off.
    - Away with people in a presence room (no owner phone): the daylight trigger, morning latch and the
      occupied off-edge glide still run; arrival evaluates the trigger first. The HOME edge keeps holds in
      rooms that are occupied.
    - Reload in a vacant follow room: an "until vacant" hold is cut to the room's off delay, so the lights go
      off by the normal vacancy path.
    - Keypad Off after the off edge (off fade running or off enforcement) also turns off ignore_room_off lights.
    - Plain rooms: a manual change records the level (lastLevel), so hold expiry hands back to the schedule
      and a hand-off after a hand-on is seen; a hand-on at 8% or less after the off is manual, not feedback.
    - Fixed-level rooms (presence.levels) keep the walk-in level while occupied (no re-level at a boundary);
      a levels entry of 0 means off.
    - Rooms JSON errors no longer kill a reload: the previous rooms are kept and Status says why; device ids
      may be strings; one bad room cannot stop the others in Update (logged once per room).
    - The morning window end does not clear scene or manual holds (only the evening off edge does).
    - Composer presence edits store only the edited room and key; a stored override is dropped when the
      Rooms JSON value for that key changes.
    - Re-entry during the vacancy fade restores the pre-fade levels at once.
    - Curtains: vertical-window glare (cos elevation, sun >= 3 degrees, in front of the window), hysteresis
      (release under 0.8 x threshold), persisted when the command is sent, "curtain held" logged once.
    - A walk-in outside the window evaluates the dusk trigger and morning latch at once.
    - Stale lux freezes the loop in both directions.
    - morning.presence_room naming an unknown room is warned at load and gates as vacant.
    - Nits: an off fade ending more than 1 h before the load is dropped; wake ramp honours max_level; hold
      clears also clear manualOn / Off-hold kind; Release Room Override after the off hands lit lamps back to
      enforcement; time specs are case / space tolerant and accept HHMM, bad ones are warned; PRESENCE needs
      the token; remote log drops 4xx batches and requeues a lost callback's batch; Room Occupied fires on
      every VACANT -> OCCUPIED.

  1.17.10 (2026-11-26): presence and schedule fixes; the dim-to-warn is removed.
    - Dim-to-warn removed (presence.warnLevelPct / warnSec are ignored): mmWave rooms do not false-vacate. The
      120 s grace restore (presence.graceSec) stays.
    - Grace restore: no pre-fade levels across an on-window boundary; the current target is computed instead.
    - The daily daylight-trigger reset runs before the Away / Enabled-Off returns in Update (a trigger from
      yesterday survived a night Away or disabled).
    - Lux "dark" test (daylight trigger, arrival): own threshold lux.on_below (default 2), only while modeled
      D < 0.6 (the loop target, 5 after 12:00, fired ~4 lux rooms at solar noon).
    - Arrival level: the lux loop is seeded (min(model, converged or 25)), not read unseeded (~100%).
    - Off enforcement and schedule follow mode no longer fight: follow skips a room under off enforcement.
    - A lamp turned on by hand after the scheduled off stays on until a manual off or the next on window: its
      120 min hold running out never sends it 0 (l.manualOn, persisted with the holds).
    - A reload or Rooms JSON save during an off fade resumes it (or sends the off when its end has passed);
      the off-enforcement latch is persisted too (follow drove lamps back to 20% all night).
    - prInWindow: a walk-in just after midnight in a daylight room with an off time before midnight is not
      the evening window (needs minNow >= noon-60).
    - Morning window gate: FADING / HOLD count as occupied (only VACANT closes it).
    - Curtains: the last sent target/time is persisted, so a reload does not re-command them; open_at /
      close_at decide (el <= 0 closed ~4 min before sunset, so close_at sunset+10 never applied).
    - Remote log: a failed POST requeues its batch (cap 500 lines); "dls var LIGHTS_ON <time> <room>" on a
      room's all-off -> on transition. Arrival lighting errors and gate-closed skips are logged.
    - Room occupancy wins over house AWAY in presence rooms: the AWAY edge does not fade or un-hold an occupied
      room (the robot-only AWAY filter is gone); the Away loop leaves held lights alone; a room that goes vacant
      while Away gets the normal vacancy off. Arrival has no minimum Away time.
    - A hand-off / Off HOLD in a follow presence room ends at the next on edge (dusk trigger / on time) as well
      as on vacancy.
    - Follow presence rooms: a manual or Lutron-scene level holds until the room goes vacant (not 120 min);
      at the off edge held lights join the glide down to the night level.
    - Off scene: holds until the next window start (morning window or dusk / on edge), and in a presence room
      also until it goes vacant; no longer to the next 12:00 (nextOnTime and the "offTrig" kind are gone; a
      36 h cap is only a safety net). The daylight trigger is no longer reset by Off.

  1.17.9 (2026-11-26): dim-to-warn and arrival lighting (presence rooms).
    - Dim-to-warn: when the vacancy off delay ends, lit lights dim to presence.warnLevelPct (default 50) % of their
      level for presence.warnSec (default 60) s before the off fade; occupancy in the warn restores the old levels
      at once. presence.graceSec (default 120): occupancy within it after the off restores the old levels too
      (not a fresh walk-in ramp). warnLevelPct 0 or graceSec 0 turns each off.
    - Arrival lighting: on Away -> Home when it is dark (model D under on_daylight, default 0.3, or room lux under
      target) and the room is still off, presence.arrival rooms turn on (default: follow rooms without fixed
      levels, i.e. the Living Room) and the off delay starts, so with nobody seen they warn and fade. Level:
      arrival.level (default the schedule target) from noon to arrival.lateAfter (default the room off time),
      arrival.lateLevel (default nightLevel) after it; outside the on window the level is held for the off delay.
      "arrival":false turns it off. Logged as "arrival lighting room <name> level <n>".

  1.17.8 (2026-11-26): version beacon. Remote log line "dls loaded version <v> xml v<n>" on load and
    "dls daily version ..." once per local day after 12:00 (on the existing heartbeat timer, no new timer).
    The Loki push stream now carries a "version" label, so an import is confirmed by querying Loki.
    - Every LAST_ON_EDGE / LAST_OFF_EDGE / OFF_RAMP_DONE write is also sent as "dls var <NAME> <time> <room>",
      so per-room edges survive when several rooms edge in one pass (the variable keeps only the last room).

  1.17.7 (2026-11-26): lux loop windup fix. Living Room jumped 30 -> 100 in 2 s when per-light holds expired.
    - Bumpless hand-back: hold expiry (all lights held), Away->Home / release, reload, gate reconcile and the
      morning window end restart the loop from the average lit level (per-light scale undone).
    - The loop level is persisted (PersistData.luxLevel) and restored on reload when under 6 h old.
    - Anti-windup: no integration while every light is held or an off fade runs; no push past the clamps.
    - Optional per-room lux.max caps the loop. Night saturation latch: 3 upward passes with lux rising under
      10% of target hold a sane level (converged or 25, or the level before the climb). "lux loop saturated".
    - Sensor nil keeps the loop level; a lux value unchanged for 30 min freezes the loop.
    - Follow-room schedule passes always ramp over Ramp Time (sec); fadeInSec is only for occupancy edges.

  1.17.6 (2026-11-26): remote log fix. Loki answered 400 to every post: C4:JsonEncode writes Lua arrays as
    objects ({"1":...}). The push body is now built by hand.

  1.17.5 (2026-11-26): dark afternoons turn the lights on, gently. Fixes Thanksgiving: an overcast day with
    both sensors occupied and the room reading 0.3 lux stayed dark past sunset.
    - The daylight trigger of an on_daylight room also fires when the room's lux sensor reads below the
      current lux target on two Update samples in a row (at least 60 s apart, so a passing cloud does not
      count). The old model trigger (daylight index below on_daylight) still works. The dbg line says which.
    - An Off scene pressed after noon but before that day's trigger now holds only until the trigger fires,
      then presence and the schedule take over again. An Off after the trigger still holds to the next day.
      A walk-in (vacant to occupied) in a presence follow room also ends an Off-scene hold. Other scene
      holds are unchanged.
    - When lights turn on from all-off (on window opens, or presence turns them on), the lux loop starts
      from a seed instead of the low value left over from the day, so the room no longer creeps up 2% every
      5 minutes. The seed is the lower of the model level and the last level the loop settled at in the
      evening (lux within 30% of target, saved in PersistData.luxConverged, survives reloads); 25% when there
      is no history yet. The morning window and fixed "levels" rooms are unchanged.
    - When presence turns lights on in a room that was already occupied (dusk trigger, window opening,
      hold released), they ramp over Ramp Time (sec) instead of fadeInSec. A real walk-in still uses fadeInSec.

  1.17.4 (2026-11-26): remote log. New property "Remote Log URL" (a Loki push endpoint, for example an Alloy
    loki.source.api: http://<host>:3500/loki/api/v1/push; empty by default). Every dbg line is buffered (max 500)
    and posted every 15 s with labels job=control4, driver=dls, whether Debug is On or Off. Debug still only
    controls the Composer print. Empty the property to turn the remote log off.

  1.17.3 (2026-11-26): occupied follow rooms glide at the off edge. A room that is OCCUPIED when its off time
    arrives now steps down to its presence nightLevel over off_ramp_min (the 1.16.13 stepped fade, with a floor)
    instead of dropping in 2 s; presence stays out until the glide ends. Rooms with fixed "levels" are unchanged.
    New presence option "nightAfterDark":true: outside the on window, nightLevel only while the sun is down.
    A glide does not write OFF_RAMP_DONE.

  1.17.2 (2026-11-26): presence "levels" for follow rooms: [ { "at": "06:30", "level": 80 }, { "at": "21:00", "level": 20 } ].
    The walk-in level comes straight from the entry whose time has passed (the last entry carries over past midnight),
    with no lux closed loop: it is set once on entry and held for the visit. A light's max_level still caps it.
    Rooms without "levels" are unchanged.

  1.17.1 (2026-11-26): level-only presence rooms (manualHold "level") honour a hand-off once the sensors report
    clear. Before, the room stayed OCCUPIED for the whole off delay after the sensor cleared, so a hand-off at the
    switch was turned straight back on (laundry, 2026-11-26). A hand-off with the sensor still occupied is re-driven
    as before.

  1.17.0 (2026-11-26): morning window and lux targets by time of day.
    - Rooms JSON "morning": { "start": "sunrise-30", "stop": "sunrise+150", "target": 3, "start_level": 15,
      "off_factor": 2, "presence_room": "<key>", "dev": <id>, "var": <id> } (all optional; dev/var default to the
      room's lux). Inside start..stop, when the morning lux reads below target and the gating room is OCCUPIED
      (presence_room key, else the room's own presence; no gate with Presence Lighting off), the room gets an on
      window. The lux loop starts at start_level and steers to the morning target. It ends at stop, when the
      presence_room goes vacant, or when lux reaches off_factor x target with the loop at min_level (no re-latch
      that day). The end is a normal off edge (off_ramp_min fade). Fixes: on_daylight rooms had no morning window,
      so a dark morning left every light off.
    - Rooms JSON lux.targets: [ { "at": "<time spec>", "target": <lux> }, ... ]. The latest entry at or before now
      sets the lux target; before the first entry of the day the last one carries over. lux.target is the fallback.

  1.16.24 (2026-11-25): review fixes to the 1.16.23 variables, no lighting behaviour change.
    - Edges: a per-room edgeSeen flag replaces the nil check, so a daylight room loaded after noon-60 (wasInWindow
      nil until it triggers) still reports LAST_ON_EDGE. The first pass after a load is still never an edge.
    - OFF_RAMP_DONE "<time> <room> skipped:<reason>" is written at an off edge that starts no DLS ramp:
      reason presence (follow room owned by presence), fading / hold (presence state), unscheduled or other.
      OFF_RAMP_DONE is NOT written when a running stepped fade ends early: a room hold (overrideUntil), Enabled
      Off, a wake window or a new on window cancels it with no write. A check that sees LAST_OFF_EDGE newer than
      OFF_RAMP_DONE long after the ramp time should treat it as an early-ended or missed ramp.
    - LAST_ERROR: the same message within 60 s is not rewritten (the presence tick runs at 1 Hz).
    - HEARTBEAT is not restored from PersistData; it is added as "" and written at load.
    - AddVariable runs once per load (OnDriverInit); OnDriverLateInit only re-sets the values.
    - Away: edges are not seen while the house is Away (Update returns early); a pending edge is stamped at the
      first Update pass after the house returns Home (that pass's time, not the schedule time).

  1.16.23 (2026-11-25): read-only Control4 variables for outside outcome checks (c4-bridge reads item
  variables). No lighting behaviour changes. All are STRING, read-only, added again on every driver load
  (OnDriverInit and OnDriverLateInit) with their last values restored from PersistData.
  Time format, used by every variable: local time "YYYY-MM-DDTHH:MM:SS" (os.date "%Y-%m-%dT%H:%M:%S"),
  no time zone suffix; the time is always the first 19 characters.
    LAST_ON_EDGE   "<time> <room>"  last room whose schedule went off-window -> on-window (any branch:
                                    plain, held, presence-owned). The first pass after a load is not an edge.
    LAST_OFF_EDGE  "<time> <room>"  last room whose schedule went on-window -> off-window.
    OFF_RAMP_DONE  "<time> <room>"  scheduled off finished: last step of a stepped off fade (or its final 0
                                    when presence away stops it); an off ramp of 2 min or less, or an off edge
                                    with nothing lit, is marked at the edge itself.
    PRESENCE       "HOME" or "AWAY" (house presence, same as the Presence property).
    LAST_ERROR     "<time> <message>" (max 200 chars) from Update, presence tick, off fade step or load
                   failures; "" until the first error.
    HEARTBEAT      "<time>", rewritten every 5 minutes by its own timer (and once at load).
  Edges are seen by Update, so they carry the time of the Update pass (Update Interval, default 5 min). None
  are recorded while Enabled is Off; while Away, see 1.16.24 (stamped at the first pass after Home).

  1.16.22 (2026-11-25): the scheduled off edge beats every hold set before it. On 2026-11-24 the Den Lamp (476) was held by a per-light manual hold (120 min, set about 22:00-22:05), so the 23:30 off fade skipped it and it stayed on at 100% until the hold expired and off enforcement turned it off at 00:06. At the on-window to off-window edge DLS now clears room (scene) holds and per-light holds, so the fade takes every light that is on. A hand-on AFTER the edge still holds (1.11.2/1.11.6 behaviour unchanged). New read-only property "Last Manual Change" records the light, level, DLS's last level and time of the latest change DLS treated as manual (the start of every manual hold), so the source of a hold can be seen without Lua Output. New per-light Rooms JSON flag "ignore_room_off": true keeps that light on when the room's "Off" scene runs (keypad room Off through ApplyScene); the scheduled off edge still turns it off.

  1.16.21 (2026-11-24): the per-room lux closed loop is gentle. Each update moves the level by 10 x the relative error, capped at 2 levels per update (was 30 x error, uncapped, which jumped and ramped fast). Optional per-room lux.gain and lux.step in the Rooms JSON override 10 and 2.

  1.16.20 (2026-11-23): level-only rooms (presence.manualHold level) fade a lit vacant room even when a stale manual hold exists, so a light left on by an old hold or a reload no longer stays on.

  1.16.19 (2026-11-23): Rooms JSON presence.manualHold = "level" (follow rooms only; default "all" = old behaviour). A hand on the dimmer then holds brightness only: presence owns on/off. A hand-on in a vacant room starts the off timer instead of a 120 min hold, a hand-off in an occupied room is re-driven (no HOLD), and a manual change during a fade is ignored. Meant for small rooms (Laundry).

  1.16.18 (2026-11-23): debug only, no behavior change. Adds dbg lines for the wake ramp: "wake window start" (with whether a manual hold blocks it), "wake ramp step" (level), and "wake blocked" (enabled wake skipped by days or presence), so a missed sunrise wake shows in Lua Output.

  1.16.17 (2026-11-23): stepped off-fade no longer stalls at the floor. A fade stopped by presence away now sends the final 0 to lights still above 0 and not held by hand; a scene hold still wins with no forced off. Adds dbg lines for each fade step, final 0, cancel (reason overrideUntil / presenceAway / disabled / restart / done / all / other), held light and step error.
  1.16.16 (2026-11-21): trigger Update on non-follow presence VACANT -> OCCUPIED and gate-open reconcile, cancel stepped off-fade on presence fade-out, wrap sendQ callbacks in pcall with safe timer cancel, clear sendTimer/sendQ in OnDriverDestroyed, and call safeUpdate in startVacancyTimer.
  1.16.15 (2026-11-20): fix 23:45 off-edge failures â€” compare pre-first-command feedback against initial load level instead of 0, check l.rampTo == 0 in offEnforce instead of l.lastLevel <= OWN_BAND to stop infinite re-hold loops, track wasInWindow while a scene hold is active across reload, and keep scheduled off active for vacant non-follow presence rooms.
  1.16.14 (2026-11-19): audit fixes â€” preserve pending confirmations during own ramps, include ramp and queue time in light timeout, keep vacant non-follow presence rooms dark, clear/persist presence HOLD on release, honour manual dimmer changes before first command, re-read occ sensors when Presence Lighting toggles, and guard nil Latitude/Longitude in sun helpers/LogStatus/ApplyScene.
  1.16.13: a long scheduled off really fades. One RAMP_TO_LEVEL 0 with a TIME of minutes is not honoured
  end to end: on 2026-11-18 the Den's 30-minute off (off_ramp_min 30) reached the Chair Lamp as an instant
  power-off (trace: on 20% at 23:47:15, off 20% at 23:47:30, brightness never moved). An off longer than
  two minutes is now stepped by the driver, one level closer to 0 every minute, each step sent with a 60 s
  ramp, so no light is asked to glide for more than a minute. A light that is already off is never seeded
  from its remembered last level (a hand-off leaves lastLevel set while the bulb is dark, so the old seed
  would have turned the room back on at the off edge). A hand on the dimmer or a hand-off drops that light
  out of the fade; a new on window, a wake ramp, a scene, ReleaseAll, a Rooms JSON save or a reload cancels it.
  1.16.12: a cloud reply whose cloud_cover is not a number (e.g. a string or object) no longer overwrites the
  last good cloud reading with nil; the value is ignored and the last good one kept.
  1.16.11: presence replies are wrapped in pcall (ERR INTERNAL on failure); the dead listRefused flag is gone.
  1.16.10: sun times are no longer 5 minutes late. computeSunEvents sampled the sun every 5 minutes and
  kept the first sample past the -0.833 horizon, so sunrise 07:16 was recorded as 07:20 and every
  sunrise/sunset-relative time (curtains open_at, room on/off, wake, daylight trigger) drifted up to 5 min
  late. The bracket is now bisected to the crossing (2026-11-18: curtains opened 07:35 instead of 07:31).

  1.16.9: "Presence Room" is a STRING, not a LIST. This firmware ignores C4:UpdatePropertyList in both
  documented forms (the picker showed only "-"), so the room is chosen by typing its name from the Rooms
  JSON. Matched exactly; an unknown name does nothing and says so in Presence Room State.
  1.16.8: the real load crash. C4:UpdatePropertyList raises "staValuelist should be a string" on this
  firmware when handed the documented table form, and that raise inside loadRooms killed the driver at
  load (no listener on 8730, no schedule, lights left on). Both call forms are now tried inside pcall,
  the accepted one is remembered, and if neither works the picker says so instead of dying.
  1.16.7: crash-proofing after the 2026-11-17 import left the driver loaded but not running (no
  listener on 8730, no schedule, lights on all night). Every property write now goes through a pcall,
  "Presence Off Delay (sec)" is written as a number rather than a string, and OnDriverLateInit catches a
  load failure, reports it in Status as "Load error: ..." and still starts the timers.
  1.16.6: the rest of the scoped audit. A non-follow room in HOLD is released by the switch too, remembered
  confirmations are pruned for lights that no longer exist (a recycled Composer id is not pre-trusted), and an
  invalid Rooms JSON empties the presence picker and says so instead of leaving values that silently do nothing.
  1.16.5: scoped-audit fixes. No fade can start while the switch is Off (an AWAY edge used to reach prStartFade),
  the gate timeout and the lost-feed detector keep running while Off, switching back On re-occupies from the last
  occupancy without waiting for a new sensor edge, a release no longer wipes a per-light hold one cycle later,
  a small hand-dim clears the outstanding command, and the offline note never overwrites a Disabled status.
  1.16.4: Presence Lighting Off now really hands the room back. The schedule owns every follow room while the
  switch is Off, presence issues no ramps at all, and the switch no longer reloads the rooms (which re-closed
  the 180 s gate and faded the room to black three minutes later). Only a hand-off hold survives the release.
  1.16.3: offline-alert hardening. A light that confirmed before a reload can still be flagged after it
  (the confirmation is remembered in PersistData); a repeated identical command no longer pushes the timeout
  out, so a dead light is caught at a 1-minute update interval; a hand on the dimmer clears the outstanding
  expectation instead of raising a false Light Not Responding; and the offline count is appended to every
  Status line, so the next update cannot wipe it.
  1.16.2: presence UI polish. The room picker fails closed when the selected room disappears from the Rooms
  JSON (it used to retarget edits at the first room), the list and values refresh after every reload, and the
  read-only Presence Room State follows the live state.
  1.16.0: Presence Lighting Off now releases presence-driven rooms back to the schedule (see
  docs/presence-lighting-off.md). Manual holds and per-light holds survive; a Room Vacant event fires for each
  room released, so automation sees the hand-back.
  1.15.0: vacation pattern. "Vacation Pattern" (Off/On) shifts each room's scheduled off time â€” including the
  Away off window â€” by a deterministic per-day jitter of up to "Vacation Jitter (min)", so an empty house does
  not switch off at the same minute nightly. Clamped so it never crosses noon.
  1.14.0: offline-light alert. Every level command is confirmed against the light's reported level; a light that
  does not reach it inside "Light Timeout (sec)" fires Light Not Responding once, appears in the read-only
  "Offline Lights" property and the Status line, and fires Light Responding Again when it obeys again.
  1.13.0: presence UI. Composer properties "Presence Room" (list of the configured presence rooms), "Presence
  Follow", "Presence Off Delay (sec)" and a read-only "Presence Room State" let an installer see and adjust a
  room without hand-editing the Rooms JSON. Changes persist in PersistData and override the JSON defaults.
  1.12.0: programming events. The driver now fires Room Occupied, Room Vacant, Presence Home, Presence Away
  and Lighting Held, and writes a read-only "Last Event" property ("Event: Room") because DriverWorks events
  carry no parameters. Vacancy fires on the real edges only (fade completion, nothing-on, and a reconcile that
  actually changes state), and Lighting Held fires once per gesture, including a hand-switched-off light.
  1.11.10: a room with min_level 0 can go fully off in strong daylight: the in-window and follow targets may
  reach 0 and turn the light off once (no repeated 0 every tick), and per-light presence targets use the same
  floor. Curtain automation now runs while Away too, so curtains still close at sunset and open after sunrise.
  1.11.9: audit follow-ups. The per-room lux closed loop now adjusts per-light targets too (it only moved
  the room target, which Update then discarded for every light with windows or max_level). A manual change
  outside the ramp range during any ramp is detected, including above an upward ramp (spec 7.2). Cloud cover
  older than 6 h is ignored. Sunrise/sunset return local clock minutes, so DST changeover days are not 60 min
  off. Update and the presence tick run under pcall so one Lua error no longer stops the timer silently.
  1.11.8: off enforcement runs for plain rooms even while Presence Lighting is On. The guard meant to exempt
  presence rooms accidentally exempted every room, so a dropped nightly off in a scheduled room was never
  re-sent (the Den lamp did not go off at 00:45 on 2026-11-16). Presence rooms still skip it. The settle check
  and the enforcement hold now only latch a light away from the level its off ramp started from, so a dropped
  off (stuck at the old level) is retried instead of latched forever.
  1.11.7: room-level scene/Off holds are saved in PersistData and restored after a reload (like per-light
  holds in 1.11.6). Release Room Override now clears the per-light holds it claimed to release. A plain
  property change (Debug, poll interval, port) no longer forgets every light's last level and re-ramps the
  house. Variable listeners are dropped for lights and sensors removed from Rooms JSON. Presence rooms
  with an on_daylight trigger and an after-midnight off use the daylight window correctly between noon
  and midnight. Timers and the presence server are torn down in OnDriverDestroyed.
  1.11.6: per-light manual holds are saved in PersistData, so a driver reload (Composer import, project
  refresh) no longer loses them and re-sends the scheduled off over a light the user just turned on.
  A reload inside the off window no longer sends an off by itself; only a real on-window -> off-window
  edge does. Off enforcement holds a light that is on while DLS's last command to it was off (missed
  feedback) instead of sending 0 again. The scheduled-off latch survives local midnight, so it can
  still retry until the next on edge.
  1.11.5: command descriptions show device name and parameter values in Composer programming.
  1.11.4: an on_daylight room's daylight trigger (and the date it fired) is saved in PersistData and restored after a restart or Rooms JSON save when still valid for the day cycle, so an off time after midnight is not sent early.
  1.11.3: manual off inside the on-window stays off until the next on edge (not the hold timer); a manual off at 8% or
  less sets a hold; a Rooms JSON save or restart inside the off window sends the pending off; on_daylight rooms with an
  off time after midnight run through midnight (trigger kept until that time).
  1.11.2: manual change made while a scheduled-off (or any non-presence) ramp is running is no longer swallowed as DLS's own feedback: a level moving against the ramp now sets the per-light hold, so off enforcement no longer re-sends 0 on the user.
1.11.1: Fable review fixes: manual off just after an auto-on now holds; a light turned on during/after a DLS fade is adopted instead of faded again; feed silence/unknown/stuck no longer end a manual-off hold; Enabled=Off and scene hold block presence ramps; HELLO count tolerates rooms DLS lacks; Presence Lighting/Vacancy Delay change no longer fades occupied rooms; persisted presence data type-guarded.
  1.11.0 (UNTESTED): follow-me presence. Rooms JSON "presence" object per room; OCC lines from the poller
  (Presence Port, same TCP port as PRESENCE) drive a per-room state machine VACANT / OCCUPIED / FADING / HOLD.
  Silence (Property "Occupancy Silence (sec)", default 180) = vacant. Night level per room, manual off in an
  occupied room = hold, own ramps are told apart from manual changes by level range. AWAY keeps only robot
  presence. Rooms without "presence" are unchanged. See docs/room-presence-dls-interface.md.

  1.10.1: arrival home and away release per-light manual holds (light.overrideUntil) as well as room holds.
  1.10.0 (UNTESTED): manual-change holds are now per light (light.overrideUntil) instead of per room, so a
  manual change to one light no longer delays the scheduled off of the other lights in its room. Scene /
  Off-scene holds stay room-level. Scheduled off is enforced again (re-sent at most every 5 min per light
  while the room is still off-window) for lights whose hold has expired or whose off command was dropped.

  1.9.0 (UNTESTED): optional curtain automation (Property "Curtain Automation", off by default; per-room
  "curtains" list in Rooms JSON; SwitchBot Curtain blind proxies get OPEN / CLOSE / SET_POSITION). See
  CURTAIN_NOTES.md in this folder.

  1.8.0 (UNTESTED): presence-based lighting (Properties "Presence Lighting", "Vacancy Delay (min)",
  "Vacancy Overrides Manual Hold"; per-room occ.vacancyDelaySec / occ.invert). Off by default, in which case
  behaviour matches 1.7.0. See PRESENCE_NOTES.md in this folder.

  Drives Lutron (brightness only) and LIFX (brightness + color temp) lights from
  sun position, optional cloud cover, and a time-of-day envelope. Lux / occupancy
  sensors can be added per room later without changing the architecture.

  UNVERIFIED against live hardware: the SET_COLOR_TARGET parameter names/mode,
  and override detection on ramp feedback. Turn Debug on for the first run.
]]

DRIVER_VERSION = "1.17.15"
LIGHT_LEVEL_VAR = 1001            -- light proxy LIGHT_LEVEL variable id
PR_VACANT_HOLD_SEC = 7 * 86400    -- 1.17.10: "until vacant" manual hold in follow presence rooms (vacancy clears it)
OFF_HOLD_CAP_SEC = 36 * 3600      -- 1.17.10: safety cap on an Off-scene hold (it normally ends at a window start)

local rooms = {}                  -- parsed rooms
local curtains = {}               -- parsed curtains (1.9.0), independent of rooms
local curtainState = {}           -- proxy id -> { target = last commanded %, at = os.time() } (resets on a driver reload)
local curtainDay, curtainSentToday = nil, 0
local lightIndex = {}             -- device id -> room
local cloudPct = nil              -- last cloud cover (0-100) or nil
local cloudStamp = 0
local sunEvents = { day = nil }   -- cached sunrise/sunset for local date
local mainTimer, cloudTimer
local cloudTicket

---------------------------------------------------------------------------
-- helpers
---------------------------------------------------------------------------
-- 1.17.4: remote log. Lines are buffered and posted to a Loki push endpoint (Alloy on liesa) every 15 s,
-- so the log can be read without Composer. Independent of the Debug property.
local REMOTE_LOG_MAX = 500
local remoteBuf, remoteSec, remoteSeq, remoteBusy = {}, 0, 0, false
local remoteLogTimer

local function remoteLogUrl()
  local url = Properties and Properties["Remote Log URL"] or ""
  if type(url) ~= "string" then return "" end
  return (url:gsub("^%s+", ""):gsub("%s+$", ""))
end

local function remoteLog(line)
  if remoteLogUrl() == "" then return end
  local t = os.time()
  if t == remoteSec then remoteSeq = remoteSeq + 1 else remoteSec, remoteSeq = t, 0 end
  if #remoteBuf >= REMOTE_LOG_MAX then table.remove(remoteBuf, 1) end
  remoteBuf[#remoteBuf + 1] = { string.format("%d%09d", t, remoteSeq * 1000), line }
end

-- 1.17.11: the batch of the post in flight (and its id), so a callback that never returns can be requeued
local remoteInflight, remoteInflightId, remotePostId = nil, 0, 0

-- 1.17.10: a failed post puts the batch back in front of the newer lines (oldest dropped past REMOTE_LOG_MAX)
-- 1.17.11: module level, so the busy-slot timeout can requeue a lost batch too
-- 1.17.12: a line is posted at most 1 + REMOTE_LOG_RETRIES times. On 2026-11-26 every post after 23:33 reached
-- Loki (Alloy answered 204 to each) but the callback still counted as failed, so the whole buffer was posted again
-- every 15 s and Loki showed the 23:33 off edge 70+ times (Alloy stamps receive time, so copies do not dedupe).
REMOTE_LOG_RETRIES = 3
local remoteFailWhy = nil         -- 1.17.12: last failure reason, sent once to the remote log when it changes
local function remoteRequeue(batch)
  local merged = {}
  for _, v in ipairs(batch) do
    v[3] = (v[3] or 0) + 1
    if v[3] <= REMOTE_LOG_RETRIES then merged[#merged + 1] = v end
  end
  for _, v in ipairs(remoteBuf) do merged[#merged + 1] = v end
  while #merged > REMOTE_LOG_MAX do table.remove(merged, 1) end
  remoteBuf = merged
end

local function flushRemoteLog()
  local url = remoteLogUrl()
  if url == "" then remoteBuf = {} remoteInflight = nil return end
  if remoteBusy and os.time() - remoteBusy < 60 then return end   -- a lost callback frees the slot after 60 s
  if remoteBusy and remoteInflight then                           -- 1.17.11: lost callback: its batch goes back
    remoteRequeue(remoteInflight)
    remoteInflight, remoteBusy = nil, false
    remoteInflightId = 0
  end
  if #remoteBuf == 0 then return end
  local batch = remoteBuf
  remoteBuf = {}
  -- 1.17.6: JSON built by hand. C4:JsonEncode writes Lua arrays as objects ({"1":...}), which Loki rejects with 400.
  local function jstr(s)
    s = tostring(s):gsub('[%c"\\]', function(c)
      if c == '"' then return '\\"' elseif c == "\\" then return "\\\\"
      elseif c == "\n" then return "\\n" elseif c == "\r" then return "\\r" elseif c == "\t" then return "\\t"
      else return string.format("\\u%04x", c:byte()) end
    end)
    return '"' .. s .. '"'
  end
  local vals = {}
  for i, v in ipairs(batch) do vals[i] = "[" .. jstr(v[1]) .. "," .. jstr(v[2]) .. "]" end
  local body = '{"streams":[{"stream":{"job":"control4","driver":"dls","version":' .. jstr(DRIVER_VERSION) .. '},"values":[' .. table.concat(vals, ",") .. ']}]}'
  local function requeue() remoteRequeue(batch) end
  remoteBusy = os.time()
  remotePostId = remotePostId + 1
  local myId = remotePostId
  remoteInflight, remoteInflightId = batch, myId
  local ok, perr = pcall(function()
    C4:urlPost(url, body, { ["Content-Type"] = "application/json" }, false,
      function(_, _, responseCode, _, strError)
        if remoteInflightId ~= myId then return end   -- 1.17.11: late callback of a batch already requeued
        remoteBusy, remoteInflight, remoteInflightId = false, nil, 0
        local code = tonumber(responseCode) or 0
        -- 1.17.12: a 2xx code means the batch was taken, even when strError carries text
        if code < 200 or code >= 300 then
          -- 1.17.11: requeue only on a transport error, 5xx or 429; any other 4xx is a bad batch: drop it
          if not (strError and strError ~= "") and code >= 400 and code < 500 and code ~= 429 then
            print("[DLS] remote log post rejected " .. tostring(code) .. ", " .. tostring(#batch) .. " lines dropped")
          else
            requeue()
            local why = tostring(strError) .. " " .. tostring(responseCode)
            if why ~= remoteFailWhy then                 -- 1.17.12: the reason reaches Loki once per change
              remoteFailWhy = why
              remoteLog("remote log post failed " .. why)
            end
            if Properties["Debug"] == "On" then
              print("[DLS] remote log post failed " .. why)
            end
          end
        else
          remoteFailWhy = nil
        end
      end)
  end)
  if not ok then
    remoteBusy, remoteInflight, remoteInflightId = false, nil, 0
    requeue()
    local why = "urlPost error " .. tostring(perr)
    if why ~= remoteFailWhy then remoteFailWhy = why remoteLog("remote log post failed " .. why) end   -- 1.17.12
  end
end

local function dbg(...)
  -- every argument goes through tostring: some callers pass nil or booleans, which table.concat rejects
  -- (before 1.17.4 that was hidden because the line was only built with Debug On)
  local n, parts = select("#", ...), {}
  for i = 1, n do parts[i] = tostring((select(i, ...))) end
  local line = table.concat(parts, " ")
  if Properties["Debug"] == "On" then print("[DLS] " .. line) end
  remoteLog(line)
end

local function clamp(v, lo, hi) if v < lo then return lo elseif v > hi then return hi end return v end
local function lerp(a, b, t) return a + (b - a) * t end
local function smooth(t) t = clamp(t, 0, 1) return t * t * (3 - 2 * t) end
local function rad(d) return d * math.pi / 180 end
local function deg(r) return r * 180 / math.pi end
local atan2 = math.atan2 or function(y, x) return math.atan(y, x) end

local function offlineCount()
  local n = 0
  for _, room in ipairs(rooms or {}) do
    for _, l in ipairs(room.lights or {}) do if l.offline then n = n + 1 end end
  end
  return n
end

-- 1.16.7: a property write must never be able to kill the driver. DriverWorks raises on an
-- unknown name, a wrong value type or a read-only property, and an uncaught raise inside
-- OnDriverLateInit leaves the driver loaded but not running: no timers, no listener, no schedule.
local function prop(name, value)
  local ok, err = pcall(function() C4:UpdateProperty(name, value) end)
  if not ok then dbg("property write failed", tostring(name), tostring(err)) end
  return ok
end

-- 1.16.8: this controller's binding wants a STRING ("staValuelist should be a string"), while the
-- documented form is a table. Try both, never raise, and report which one the firmware accepted once.
local listForm = nil
local function propList(name, list)
  local functions = {
    function() C4:UpdatePropertyList(name, list) end,
    function() C4:UpdatePropertyList(name, table.concat(list, ",")) end,
  }
  local order = listForm and { listForm, 3 - listForm } or { 1, 2 }
  for _, i in ipairs(order) do
    local ok, err = pcall(functions[i])
    if ok then
      if listForm ~= i then dbg("property list form", tostring(name), i == 1 and "table" or "comma string", tostring(#list)) end
      listForm = i
      return true
    end
    if not listForm then dbg("property list write failed", tostring(name), i == 1 and "table" or "comma string", tostring(err)) end
  end
  return false
end

local function setStatus(s)
  local n = offlineCount()                                    -- 1.16.3: never lose the offline note to the next writer
  s = tostring(s)
  if n > 0 and not s:find("not responding", 1, true) then
    s = s .. " | " .. n .. " light(s) not responding"
  end
  prop("Status", s)
end

-- 1.16.23: read-only Control4 variables for outcome checks (format in the header). Writes never raise.
local DLS_VARS = { "LAST_ON_EDGE", "LAST_OFF_EDGE", "OFF_RAMP_DONE", "PRESENCE", "LAST_ERROR", "HEARTBEAT" }
local HEARTBEAT_MS = 5 * 60 * 1000
local heartbeatTimer
local dlsVarsAdded = false                     -- 1.16.24: AddVariable once per load (Init), SetVariable every time
local lastErrMsg, lastErrAt = nil, 0           -- 1.16.24: same error within 60 s is not rewritten (1 Hz tick)

local function isoTime(t)
  if t then return os.date("%Y-%m-%dT%H:%M:%S", t) end
  return os.date("%Y-%m-%dT%H:%M:%S")
end

local function dlsVarStore()
  if type(PersistData) ~= "table" then return {} end
  if type(PersistData.dlsVars) ~= "table" then PersistData.dlsVars = {} end
  return PersistData.dlsVars
end

local function addDlsVars()
  local store = dlsVarStore()
  for _, name in ipairs(DLS_VARS) do
    local v = store[name]
    if type(v) ~= "string" or name == "HEARTBEAT" then v = "" end      -- 1.16.24: a heartbeat is never restored
    if not dlsVarsAdded then
      pcall(function() C4:AddVariable(name, v, "STRING", true, false) end)   -- fails harmlessly if it exists
    end
    pcall(function() C4:SetVariable(name, v) end)
  end
  dlsVarsAdded = true
end

local function setDlsVar(name, value)
  value = tostring(value or "")
  if name ~= "HEARTBEAT" then pcall(function() dlsVarStore()[name] = value end) end
  pcall(function() C4:SetVariable(name, value) end)
end

local function setDlsEvent(name, roomName, t)
  local v = isoTime(t) .. " " .. tostring(roomName or "")
  setDlsVar(name, v)
  -- 1.17.8: every edge also goes to the remote log, so per-room edges survive when several rooms edge in
  -- the same pass (the variable only keeps the last room). The outcome check reads these from Loki.
  remoteLog("dls var " .. tostring(name) .. " " .. v)
end

local function setDlsError(msg)
  msg = string.sub(tostring(msg), 1, 200)
  local now = os.time()
  if msg == lastErrMsg and now - lastErrAt < 60 then return end
  lastErrMsg, lastErrAt = msg, now
  setDlsVar("LAST_ERROR", isoTime() .. " " .. msg)
end

-- 1.17.8: version beacon. One remote-log line on load and one per local day after 12:00, so an import can be
-- confirmed from Loki ({job="control4",driver="dls",version="..."}). Rides the existing heartbeat timer.
local versionBeaconDay = nil
local function xmlVersion()
  local ok, v = pcall(function() return C4:GetDriverConfigInfo("version") end)
  if ok and v and tostring(v) ~= "" then return tostring(v) end
  return "?"
end
local function versionBeacon(kind)
  remoteLog(string.format("dls %s version %s xml v%s", kind, DRIVER_VERSION, xmlVersion()))
end

local function heartbeat()
  setDlsVar("HEARTBEAT", isoTime())
  local d = os.date("*t")
  local today = os.date("%Y-%m-%d")
  if d.hour >= 12 and versionBeaconDay ~= today then
    versionBeaconDay = today
    versionBeacon("daily")
  end
end

local function startHeartbeat()
  if heartbeatTimer then pcall(function() heartbeatTimer:Cancel() end) heartbeatTimer = nil end
  heartbeat()
  heartbeatTimer = C4:SetTimer(HEARTBEAT_MS, function() pcall(heartbeat) end, true)
end

-- Programming events (XML <events>). DriverWorks events carry no parameters, so the
-- room/detail rides on the read-only "Last Event" property.
local function fire(name, detail)
  local ok, err = pcall(function()
    prop("Last Event", detail and (name .. ": " .. tostring(detail)) or name)
    C4:FireEvent(name)
  end)
  if not ok then dbg("FireEvent failed", name, tostring(err)) end
end


local function parseHM(s)
  local h, m = tostring(s or ""):match("^(%d+):(%d+)$")
  if not h then return nil end
  return tonumber(h) * 60 + tonumber(m)
end

local DAYNAMES = { "sun", "mon", "tue", "wed", "thu", "fri", "sat" }
local function dayOk(list, now)
  if type(list) ~= "table" then return true end
  local name = DAYNAMES[os.date("*t", now).wday]   -- wday: 1 = Sunday
  for _, d in ipairs(list) do
    if tostring(d):lower():sub(1, 3) == name then return true end
  end
  return false
end

---------------------------------------------------------------------------
-- sun position (NOAA-style low-precision; good to ~0.1 deg)
---------------------------------------------------------------------------
function SunPosition(utc, lat, lon)
  local jd = utc / 86400 + 2440587.5
  local n = jd - 2451545.0
  local L = (280.460 + 0.9856474 * n) % 360
  local g = rad((357.528 + 0.9856003 * n) % 360)
  local lam = rad(L + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g))
  local eps = rad(23.439 - 0.0000004 * n)
  local dec = math.asin(math.sin(eps) * math.sin(lam))
  local ra = atan2(math.cos(eps) * math.sin(lam), math.cos(lam))
  local gmst = (18.697374558 + 24.06570982441908 * n) % 24
  local H = rad(((gmst * 15 + lon) - deg(ra)) % 360)   -- local hour angle
  local la = rad(lat)
  local sinEl = math.sin(la) * math.sin(dec) + math.cos(la) * math.cos(dec) * math.cos(H)
  local el = deg(math.asin(clamp(sinEl, -1, 1)))
  local az = (deg(atan2(math.sin(H), math.cos(H) * math.sin(la) - math.tan(dec) * math.cos(la))) + 180) % 360
  return el, az
end

local sunCache = { key = nil }
local function SunPositionCached(utc, lat, lon)
  local key = math.floor(utc / 60)
  if sunCache.key ~= key or sunCache.lat ~= lat or sunCache.lon ~= lon then
    sunCache.el, sunCache.az = SunPosition(utc, lat, lon)
    sunCache.key, sunCache.lat, sunCache.lon = key, lat, lon
  end
  return sunCache.el, sunCache.az
end

local function localMidnight(t)
  local d = os.date("*t", t)
  return os.time({ year = d.year, month = d.month, day = d.day, hour = 0, min = 0, sec = 0 })
end

local SUN_HORIZON = -0.833

-- 1.16.10: bisect a 5-minute bracket down to the crossing. The scan used to record the first sample
-- past the horizon, so every sun time was up to 5 min late (2026-11-18: sunrise 07:16 recorded as 07:20,
-- which opened the curtains at 07:35 instead of 07:31). The bisection keeps sub-second precision and
-- reports the local clock minute that contains the crossing, not the next whole minute.
local function refineSunCrossing(a, b, lat, lon, rising)
  for _ = 1, 20 do
    if b - a <= 1 then break end
    local mid = (a + b) / 2
    local above = SunPosition(mid, lat, lon) >= SUN_HORIZON
    if above == rising then b = mid else a = mid end
  end
  local tm = os.date("*t", math.floor(b))
  return tm.hour * 60 + tm.min
end

-- returns sunrise, sunset as minutes after local midnight (or nil in polar cases)
local function computeSunEvents(now, lat, lon)
  local m0 = localMidnight(now)
  local rise, set
  local prev, prevT = SunPosition(m0, lat, lon), m0
  for m = 5, 1440, 5 do
    local t = m0 + m * 60
    local el = SunPosition(t, lat, lon)
    if not rise and prev < SUN_HORIZON and el >= SUN_HORIZON then
      rise = refineSunCrossing(prevT, t, lat, lon, true)
    end
    if prev >= SUN_HORIZON and el < SUN_HORIZON then
      set = refineSunCrossing(prevT, t, lat, lon, false)
    end
    prev, prevT = el, t
  end
  return rise, set
end

local function dayEvents(now, lat, lon)
  local key = os.date("%Y-%m-%d", now)
  if sunEvents.day ~= key then
    sunEvents.rise, sunEvents.set = computeSunEvents(now, lat, lon)
    sunEvents.day = key
    dbg("sunrise/sunset minutes", tostring(sunEvents.rise), tostring(sunEvents.set))
  end
  return sunEvents.rise, sunEvents.set
end

-- "HH:MM", "sunrise+30", "sunset-45" -> minutes after local midnight
-- 1.17.11: any letter case and spaces ("Sunrise+30", "sunset - 15"), and numeric HHMM ("2330" or 2330).
local function normSpec(spec)
  local s = tostring(spec):lower():gsub("%s+", "")
  local h, m = s:match("^(%d%d?)(%d%d)$")
  if h and tonumber(h) < 24 and tonumber(m) < 60 then s = h .. ":" .. m end
  return s
end

-- 1.17.11: syntax check for the load-time warning (no lat/lon needed)
local function timeSpecValid(spec)
  if spec == nil then return true end
  local s = normSpec(spec)
  local h, m = s:match("^(%d+):(%d+)$")
  if h then return tonumber(h) < 24 and tonumber(m) < 60 end
  local what = s:match("^(sun%a+)[%+%-]?%d*$")
  return what == "sunrise" or what == "sunset"
end

local function resolveTimeSpec(spec, now, lat, lon)
  if not spec then return nil end
  spec = normSpec(spec)                          -- 1.17.11
  local hm = parseHM(spec)
  if hm then return hm end
  local what, sign, off = tostring(spec):match("^(sun%a+)([%+%-]?)(%d*)$")
  if not what or not (lat and lon) then return nil end
  local rise, set = dayEvents(now, lat, lon)
  local base = (what == "sunrise" and rise) or (what == "sunset" and set)
  if not base then return nil end
  off = tonumber(off) or 0
  if sign == "-" then off = -off end
  return base + off
end


-- 1.15.0: vacation pattern. Shifts each room's scheduled off time by a deterministic per-day amount so an
-- empty house does not turn the lights off at the same minute every night. Off by default; the shift never
-- crosses noon, so a normal evening off stays an evening off and an after-midnight off stays after midnight.
local function vacationOn() return Properties["Vacation Pattern"] == "On" end

local function vacationOffset(now)
  if not vacationOn() then return 0 end
  local jitter = tonumber(Properties["Vacation Jitter (min)"]) or 15
  if jitter <= 0 then return 0 end
  local day = math.floor(localMidnight(now) / 86400)
  local h = (day * 2654435761) % 1000003
  return h % (jitter + 1)
end

local function shiftOffMin(m, now)
  if m == nil then return nil end
  local off = vacationOffset(now)
  if off == 0 then return m end
  local n = m + off
  if m < 720 and n >= 720 then return 719 end
  if m >= 720 and n >= 1440 then return 1439 end
  return n
end

local function offMinFor(spec, now, lat, lon)
  return shiftOffMin(resolveTimeSpec(spec, now, lat, lon), now)
end

if _G.DLS_TEST_SYNC then                       -- test hook: the c4sim suite pins the jitter behaviour
  _G.DLS_vacation = { offset = vacationOffset, shift = shiftOffMin }
end

---------------------------------------------------------------------------
-- curves
---------------------------------------------------------------------------
-- brightness envelope for the time of day, 0..100
local function baseLevel(minNow)
  local wake = parseHM(Properties["Wake Time"]) or 390
  local wind = parseHM(Properties["Wind-down Start"]) or 1260
  local bed  = parseHM(Properties["Bed Time"]) or 1350
  local night = tonumber(Properties["Night Level (%)"]) or 20
  if minNow >= bed or minNow < wake then return night end
  if minNow >= wind then return lerp(100, night, (minNow - wind) / math.max(1, bed - wind)) end
  return 100
end

-- daylight index 0..1 for clear sky at this sun elevation
local function clearDaylight(el)
  if el <= -6 then return 0 end
  if el < 0 then return 0.1 * (el + 6) / 6 end
  return math.min(1, 0.1 + 0.95 * math.sqrt(math.sin(rad(el))))
end

local function cloudTransmittance(pct)
  if not pct then return 1 end
  local c = clamp(pct / 100, 0, 1)
  return 1 - 0.75 * (c ^ 3.4)
end

-- 1.11.9: a cloud reading older than 6 h is dropped; otherwise a dead Open-Meteo feeds a stale value forever.
local function cloudNow()
  if cloudPct == nil then return nil end
  if cloudStamp > 0 and os.time() - cloudStamp > 6 * 3600 then return nil end
  return cloudPct
end

-- circadian color temperature for LIFX-only rooms
local function circadianCCT(el, minNow)
  local lo = tonumber(Properties["CCT Min (K)"]) or 2200
  local hi = tonumber(Properties["CCT Max (K)"]) or 4000
  local k = lerp(lo, hi, smooth(el / 35))
  local wind = parseHM(Properties["Wind-down Start"]) or 1260
  local bed  = parseHM(Properties["Bed Time"]) or 1350
  local wake = parseHM(Properties["Wake Time"]) or 390
  if minNow >= wind or minNow < wake then
    k = lo
  end
  return k
end

-- Kim et al. Planckian locus approximation (1667K-25000K)
function CCTtoXY(T)
  T = clamp(T, 1667, 25000)
  local x
  if T <= 4000 then
    x = -0.2661239e9 / T^3 - 0.2343589e6 / T^2 + 0.8776956e3 / T + 0.179910
  else
    x = -3.0258469e9 / T^3 + 2.1070379e6 / T^2 + 0.2226347e3 / T + 0.240390
  end
  local y
  if T <= 2222 then
    y = -1.1063814 * x^3 - 1.34811020 * x^2 + 2.18555832 * x - 0.20219683
  elseif T <= 4000 then
    y = -0.9549476 * x^3 - 1.37418593 * x^2 + 2.09137015 * x - 0.16748867
  else
    y = 3.0817580 * x^3 - 5.87338670 * x^2 + 3.75112997 * x - 0.37001483
  end
  return x, y
end

---------------------------------------------------------------------------
-- target calculation for one room
---------------------------------------------------------------------------
-- windows = { {facing = <deg from north>, gain = 0..1}, ... }
-- returns fraction of the electric level still needed (1 = no daylight help)
local function windowsRemaining(windows, el, az, D)
  local rem = 1
  for _, w in ipairs(windows) do
    local orient = 1
    if w.facing and el > 0 then
      orient = 0.5 + 0.5 * math.max(0, math.cos(rad(az - w.facing)))
    end
    rem = rem * (1 - clamp(w.gain, 0, 1) * D * orient)
  end
  return rem
end

-- 1.17.0: lux target by time of day. lx.targets is a list of { at = time spec, target = lux }; the entry with the
-- latest start at or before now wins, and before the first start of the day the last entry carries over from the
-- evening before. With no list (or nothing resolvable) lx.target applies.
function luxTargetFor(lx, now, minNow, lat, lon)
  local best, bestMin, last, lastMin
  for _, t in ipairs(lx.targets or {}) do
    local m = resolveTimeSpec(t.at, now, lat, lon)
    if m then
      if m <= minNow and (bestMin == nil or m > bestMin) then best, bestMin = t, m end
      if lastMin == nil or m > lastMin then last, lastMin = t, m end
    end
  end
  local pick = best or last
  local v = pick and tonumber(pick.target) or lx.target
  -- 1.17.11: lx.allowZero (presence "levels"): an entry of 0 means off, not the fallback (nightLevel)
  if pick and lx.allowZero and v == 0 then return 0 end
  if not v or v <= 0 then v = lx.target or 1 end
  return v
end

local function parseLuxTargets(list)
  if type(list) ~= "table" then return nil end
  local out = {}
  for _, t in ipairs(list) do
    local v = type(t) == "table" and tonumber(t.target)
    if v and v > 0 and type(t.at) == "string" then out[#out + 1] = { at = t.at, target = v } end
  end
  if #out == 0 then return nil end
  return out
end

-- 1.17.0: optional morning window. Rooms JSON "morning": { start, stop, target, start_level, off_factor,
-- presence_room, dev, var, gain, step }. dev/var default to the room's lux sensor.
local function parseMorning(m, lux)
  if type(m) ~= "table" or m.enabled == false then return nil end
  local dev = tonumber(m.dev) or (type(lux) == "table" and tonumber(lux.dev)) or 0
  if dev <= 0 then return nil end
  local var = tonumber(m.var) or (type(lux) == "table" and tonumber(lux.var)) or 1000
  local target = tonumber(m.target) or 3
  if target <= 0 then target = 3 end
  return {
    start = type(m.start) == "string" and m.start or "sunrise-30",
    stop = type(m.stop) == "string" and m.stop or "sunrise+150",
    dev = dev, var = var, target = target,
    gain = tonumber(m.gain), step = tonumber(m.step),
    start_level = clamp(tonumber(m.start_level) or 15, 1, 100),
    off_factor = math.max(1, tonumber(m.off_factor) or 2),
    presence_room = type(m.presence_room) == "string" and m.presence_room or nil,
  }
end

LUX_SEED_DEFAULT = 25             -- 1.17.5: dusk seed with no converged history (%)
LUX_STALE_SEC = 1800              -- 1.17.7: a lux value unchanged this long is stale: the loop freezes
LUX_SAT_PASSES = 3                -- 1.17.7: upward passes without a lux rise before the saturation latch
LUX_RESTORE_SEC = 6 * 3600        -- 1.17.7: a persisted loop level older than this is not restored
LUX_ON_BELOW_DEFAULT = 2          -- 1.17.10: lux.on_below, the "dark" threshold for the lux trigger / arrival (lx)
LUX_DARK_MAX_D = 0.6              -- 1.17.10: the lux path only counts while modeled daylight D is under this

-- 1.17.10: room lux "dark" test for the daylight trigger and arrival lighting. Its own threshold
-- (lux.on_below, default 2), not the loop target (5 after 12:00, which fired ~4 lux rooms at solar noon), and
-- only while the modeled daylight D is under LUX_DARK_MAX_D. Returns dark, lux, threshold.
function LuxDark(room, D)
  if not (room.lux and room.lux.dev) or D >= LUX_DARK_MAX_D then return false end
  local lux = tonumber(C4:GetDeviceVariable(room.lux.dev, room.lux.var))
  local thr = room.lux.on_below or LUX_ON_BELOW_DEFAULT
  return lux ~= nil and lux < thr, lux, thr
end

function ComputeRoomTarget(room, now, lat, lon, light)
  local el, az = SunPositionCached(now, lat, lon)
  local d = os.date("*t", now)
  local minNow = d.hour * 60 + d.min
  local base = baseLevel(minNow)

  local D = clearDaylight(el) * cloudTransmittance(cloudNow())
  local windows = (light and light.windows) or room.windows
  if not windows then
    local gain = (light and light.window_gain) or room.window_gain
    local facing = (light and light.facing_deg) or room.facing_deg
    windows = { { facing = facing, gain = gain } }
  end
  local level = base * windowsRemaining(windows, el, az, D)

  -- optional closed loop when a lux sensor is bound
  -- 1.11.9: the correction is a room-level factor, so per-light targets (own windows/max_level) use it too.
  local rawLevel = level
  -- 1.17.0: while the morning window is latched, the loop uses the morning lux source and target
  local lx = room.lux
  if room.morningOn and room.morning then lx = room.morning end
  -- 1.17.5: room.luxSeed is set by a turn-on from all-off. The loop then starts from min(model level, last
  -- converged evening level or LUX_SEED_DEFAULT) instead of the value left over from the day (often the min_level
  -- floor), and corrects from there with the normal step. The morning window keeps its own start_level.
  local seed = false
  if not light then
    seed = room.luxSeed == true and lx == room.lux
    room.luxSeed = nil
  end
  if lx and not light then
    local raw = C4:GetDeviceVariable(lx.dev, lx.var)
    local lux = tonumber(raw)
    if lux then
      -- 1.17.7: no loop level yet but lights already on (night level, manual): start from the lit level
      if not room.luxLevel and not seed and LuxHandBack then LuxHandBack(room, now, "loop start") end
      local prev = room.luxLevel or level
      local tgt = luxTargetFor(lx, now, minNow, lat, lon)
      room.luxOkAt = nil
      -- 1.17.7: stale sensor: a value bit-identical for more than LUX_STALE_SEC freezes the loop
      if raw ~= room.luxRaw then room.luxRaw, room.luxRawAt = raw, now end
      local stale = room.luxRawAt ~= nil and now - room.luxRawAt > LUX_STALE_SEC
      -- 1.17.7: optional lux.max caps the loop's upper clamp (a target the lights cannot reach)
      local upper = base
      if lx.max then upper = math.max(room.min_level, math.min(upper, lx.max)) end
      local floor = room.min_level
      if room.luxLatch and (lux >= 0.9 * tgt or room.luxLatch.tgt ~= tgt) then
        dbg("lux loop unlatched", room.name, string.format("lux=%.2f target %.2f", lux, tgt))
        room.luxLatch = nil
      end
      if seed then
        -- the seed is the lower of the model level and the last converged evening level (25 with no history);
        -- the seed pass sends it as is, the loop corrects from the next pass
        local s = math.min(rawLevel, room.luxConv or LUX_SEED_DEFAULT)
        room.luxLevel = clamp(s, room.min_level, base)
        room.luxSat, room.luxLatch = nil, nil
        dbg("lux loop seeded", room.name, string.format("%.1f", room.luxLevel), string.format("model %.1f", rawLevel),
          "converged " .. tostring(room.luxConv), "was " .. tostring(prev and string.format("%.1f", prev)))
      elseif room.luxLatch then
        room.luxLevel = room.luxLatch.v                    -- 1.17.7: saturated: hold the latched level
      elseif room.luxLevel and LuxFrozen and LuxFrozen(room, now) then
        -- 1.17.7 anti-windup: every light held or an off fade running: do not integrate
        room.luxSat = nil
      elseif stale and room.luxLevel then
        room.luxSat = nil                                  -- 1.17.11: stale lux freezes the loop both ways
      else
        local err = (tgt - lux) / tgt
        local maxStep = lx.step or 2                -- 1.16.21: gentle correction, at most this many levels per update
        local move = clamp((lx.gain or 10) * err, -maxStep, maxStep)
        -- 1.17.7: conditional integration: no push past the clamps. A stale sensor blocks upward moves (the
        -- windup direction); dimming on a stale bright reading is still allowed.
        if (move > 0 and prev >= upper) or (move < 0 and prev <= floor) then move = 0 end
        if stale and move > 0 and room.luxLevel then move = 0 end   -- 1.17.11: unreachable now (branch above)
        room.luxLevel = clamp(prev + move, floor, upper)
        if lx == room.lux and math.abs(lux - tgt) <= 0.3 * tgt then room.luxOkAt = now end   -- 1.17.5: near target
        -- 1.17.7: saturation latch (night only, D <= 0): the loop drives up for LUX_SAT_PASSES passes (or sits
        -- at its upper clamp) and lux rises less than 10% of target: the lights cannot reach it. Hold a sane level.
        if lx == room.lux and err > 0 and D <= 0 then
          local s = room.luxSat
          if not s then s = { n = 0, lux = lux, lvl = prev }; room.luxSat = s end
          s.n = s.n + 1
          if s.n >= LUX_SAT_PASSES then
            if lux - s.lux < 0.1 * tgt and (room.luxLevel >= upper - 0.01 or room.luxLevel - s.lvl >= 4) then
              local v
              if s.lvl >= upper - 0.01 then v = room.luxConv or LUX_SEED_DEFAULT      -- pegged: back to a sane level
              else v = math.max(room.luxConv or LUX_SEED_DEFAULT, s.lvl) end
              v = clamp(math.min(v, upper), floor, upper)
              room.luxLatch = { v = v, tgt = tgt }
              room.luxLevel = v
              dbg("lux loop saturated", room.name, string.format("%.1f", v),
                string.format("lux %.2f -> %.2f target %.2f", s.lux, lux, tgt))
            end
            room.luxSat = nil
          end
        else
          room.luxSat = nil
        end
      end
      level = room.luxLevel
      if LuxPersist and room.luxLevel ~= prev then LuxPersist(room, now) end
    elseif room.luxLevel then
      level = room.luxLevel                          -- 1.17.7: sensor nil: keep the loop level, not the model
    end
    room.luxScale = (rawLevel > 0) and (level / rawLevel) or nil
  elseif lx and light and room.luxScale then
    level = level * room.luxScale
  elseif not lx then
    room.luxScale = nil
  end

  -- 1.11.10: optional daylight cut-off. At/above this clear-sky daylight index the room target is 0 (fully off
  -- when min_level is 0). Nil (default) keeps the old "dim to the floor" behaviour.
  if room.daylight_off and D >= room.daylight_off then level = 0 end

  -- a light's own max_level overrides the room's; otherwise the room's applies
  local maxLv = (light and light.max_level) or room.max_level
  level = clamp(level, math.min(room.min_level, maxLv), maxLv)

  local cct
  if room.type == "lifx_only" then
    cct = circadianCCT(el, minNow)
  elseif room.type == "mixed" then
    cct = tonumber(Properties["Mixed Room CCT (K)"]) or 2700
  end
  return level, cct, el, az, D
end

---------------------------------------------------------------------------
-- light commands
---------------------------------------------------------------------------
-- Presence: HOME / AWAY pushed in from outside (command or TCP line). Away suspends the schedule, turns
-- everything off and optionally runs a small "someone's home" lamp per room:  "away":{"light":480,"level":30,"off":"22:30"}
local presenceAway = false
local serverHandle = nil

local sendQ, sendTimer = {}, nil
local function enqueue(fn)
  if DLS_TEST_SYNC then fn() return end            -- test hook only
  sendQ[#sendQ + 1] = fn
  if not sendTimer then
    sendTimer = C4:SetTimer(250, function(t)        -- one device command per 250 ms
      local f = table.remove(sendQ, 1)
      if f then
        local ok, err = pcall(f)
        if not ok then print("[DLS] sendQ failed: " .. tostring(err)) end
      else
        local tm = t or sendTimer
        if tm then tm:Cancel() end
        sendTimer = nil
      end
    end, true)
  end
end

local function sendLevel(light, level, ms)
  local lvl = math.floor(level + 0.5)
  enqueue(function() C4:SendToDevice(light.id, "RAMP_TO_LEVEL", { LEVEL = lvl, TIME = ms }) end)
  light.rampFrom = tonumber(C4:GetDeviceVariable(light.id, LIGHT_LEVEL_VAR)) or 0   -- section 7 rule 1
  light.rampTo = lvl
  light.settled = nil
  light.lastLevel = level
  light.lastCmd = os.time()
  light.rampEnd = os.time() + math.ceil(ms / 1000)
  light.fbLast = light.rampFrom
  light.ignoreUntil = os.time() + math.ceil(ms / 1000) + 10
  -- 1.14.0: did the light actually take the command? Checked once a second in the presence tick.
  -- 1.16.3: re-commanding the same target keeps the original deadline, otherwise a dead light that is
  -- re-commanded every update tick would never time out.
  if not (light.pending and math.abs(light.pending.level - lvl) <= 2) then
    local timeout = tonumber(Properties["Light Timeout (sec)"]) or 90
    local rampSec = math.ceil(ms / 1000)
    local queueSec = math.ceil(#sendQ * 0.25)
    light.pending = { level = lvl, deadline = os.time() + math.max(timeout, rampSec + 10) + queueSec }
  end
  dbg("level", tostring(light.id), tostring(math.floor(level + 0.5)), "ms", tostring(ms))
end

-- 1.17.14: a long fade done by the Lutron processor itself. The Lutron LEAP dimmer driver's own "Fade Dimmer"
-- command (Intensity + Fade Hours/Minutes/Seconds) goes to the dimmer device (proxy id - 1 unless the light has
-- "dev"); Lutron runs the whole fade, like its own wake schedule did. A plain RAMP_TO_LEVEL with a TIME of
-- minutes is not trusted end to end on this project (see the off fade note). Bookkeeping matches sendLevel, so
-- a hand on the dimmer during the fade still reads as a manual change.
local function sendLutronFade(light, level, sec)
  local lvl = math.floor(level + 0.5)
  sec = math.max(1, math.floor(sec + 0.5))
  local dev = light.dev or (light.id - 1)
  local h, m, s = math.floor(sec / 3600), math.floor((sec % 3600) / 60), sec % 60
  enqueue(function()
    C4:SendToDevice(dev, "Fade Dimmer", { ["Intensity"] = lvl, ["Fade Hours"] = h, ["Fade Minutes"] = m,
      ["Fade Seconds"] = s, ["Delay Hours"] = 0, ["Delay Minutes"] = 0, ["Delay Seconds"] = 0 })
  end)
  light.rampFrom = tonumber(C4:GetDeviceVariable(light.id, LIGHT_LEVEL_VAR)) or 0
  light.rampTo = lvl
  light.settled = nil
  light.lastLevel = level
  light.lastCmd = os.time()
  light.rampEnd = os.time() + sec
  light.fbLast = light.rampFrom
  light.ignoreUntil = os.time() + sec + 10
  local timeout = tonumber(Properties["Light Timeout (sec)"]) or 90
  light.pending = { level = lvl, deadline = os.time() + math.max(timeout, sec + 10) + math.ceil(#sendQ * 0.25) }
  dbg("lutron fade", tostring(light.id), "dev " .. tostring(dev), tostring(lvl), "sec", tostring(sec))
end

local function sendCCT(light, kelvin, ms)
  local k = clamp(kelvin, light.cct_min or 1500, light.cct_max or 4000)
  local x, y = CCTtoXY(k)
  local mode = (Properties["Color Command Mode"] == "xy (mode 0)") and 0 or 1
  enqueue(function()
    C4:SendToDevice(light.id, "SET_COLOR_TARGET", {
      LIGHT_COLOR_TARGET_X = x,
      LIGHT_COLOR_TARGET_Y = y,
      LIGHT_COLOR_TARGET_MODE = mode,
      LIGHT_COLOR_TARGET_RATE = ms,
    })
  end)
  light.lastCCT = k
  light.ignoreUntil = math.max(light.ignoreUntil or 0, os.time() + math.ceil(ms / 1000) + 10)
  dbg("cct", tostring(light.id), tostring(math.floor(k)), "xy", string.format("%.4f,%.4f", x, y))
end

local function curLevel(light)
  return tonumber(C4:GetDeviceVariable(light.id, LIGHT_LEVEL_VAR)) or 0
end

-- 1.14.0: offline-light alert. A light that never confirms a level command is flagged once per outage
-- (event + "Offline Lights" property) and cleared the next time it does what it was told.
local function checkLightConfirmations(now)
  local changed = false
  for _, room in ipairs(rooms) do
    for _, light in ipairs(room.lights or {}) do
      local p = light.pending
      if p and math.abs(math.floor(curLevel(light) + 0.5) - p.level) <= 2 and not light.fbSeen then
        light.fbSeen = true                                        -- 1.16.3: persisted, so a reload keeps it
        if type(PersistData) == "table" then
          PersistData.lightSeen = type(PersistData.lightSeen) == "table" and PersistData.lightSeen or {}
          PersistData.lightSeen[tostring(light.id)] = true
        end
      end
      -- never flag a light that has never confirmed anything: that is a wiring problem, not an outage
      if p and not light.fbSeen then p = nil light.pending = nil end
      if not p and light.offline and light.rampTo
         and math.abs(math.floor(curLevel(light) + 0.5) - light.rampTo) <= 2 then
        light.offline = false                                 -- it took the last command after all
        changed = true
        fire("Light Responding Again", tostring(light.id))
      end
      if p then
        local lvl = math.floor(curLevel(light) + 0.5)
        if math.abs(lvl - p.level) <= 2 then
          light.pending = nil
          if light.offline then
            light.offline = false
            changed = true
            fire("Light Responding Again", tostring(light.id))
          end
        elseif now > p.deadline then
          light.pending = nil
          if not light.offline then
            light.offline = true
            changed = true
            fire("Light Not Responding", tostring(light.id))
          end
        end
      end
    end
  end
  if changed then
    local ids = {}
    for _, room in ipairs(rooms) do
      for _, light in ipairs(room.lights or {}) do
        if light.offline then ids[#ids + 1] = tostring(light.id) end
      end
    end
    table.sort(ids)
    prop("Offline Lights", table.concat(ids, ", "))
    if Properties["Enabled"] == "On" then                       -- 1.16.5: never overwrite Disabled/Bad lat-lon
      setStatus("Running")
    end
  end
end

---------------------------------------------------------------------------
-- follow-me presence (1.11.0, UNTESTED). Rooms JSON "presence" object; spec docs/room-presence-dls-interface.md.
-- Room states: VACANT (follow rooms drive nothing), OCCUPIED (lights on at the DLS target), FADING (off delay
-- expired, ramping to 0), HOLD (occupied and turned off by hand: stays off until vacancy or a manual on).
---------------------------------------------------------------------------
local PR_VACANT, PR_OCCUPIED, PR_FADING, PR_HOLD = "VACANT", "OCCUPIED", "FADING", "HOLD"
local cancelOffFade, safeUpdate, offFadeRunning
local evalDaylightTrigger, morningTick      -- 1.17.11: forward declarations (walk-in window evaluation, D17)

-- Presence UI (1.13.0): the Rooms JSON is the source of truth, but an installer needs to see and
-- adjust a room's presence settings in Composer. DriverWorks cannot create properties at runtime,
-- so this is a fixed set of properties pointed at one room at a time.
local function presSelectedRoom()
  local want = Properties["Presence Room"]
  for _, r in ipairs(rooms) do if r.name == want then return r end end
  return nil                                   -- 1.16.1: never silently retarget another room
end

local function syncPresenceUI()
  local room = presSelectedRoom()
  if not room or not room.pr then
    prop("Presence Room State", "-")
    return
  end
  prop("Presence Follow", room.pr.follow and "Follow" or "Off")
  prop("Presence Off Delay (sec)", math.floor(tonumber(room.pr.offDelaySec) or 180))   -- 1.16.7: number, not string
  local names = { [PR_VACANT] = "Vacant", [PR_OCCUPIED] = "Occupied", [PR_FADING] = "Fading", [PR_HOLD] = "Held" }
  prop("Presence Room State",
    (names[room.pr.state] or "?") .. (room.pr.occIn and " / occupied" or " / vacant"))
end

local function refreshPresenceRoomList()
  -- 1.16.9: dynamic LIST items are not settable on this firmware (both call forms are ignored), so
  -- "Presence Room" is a STRING the installer types. Nothing to populate; just make sure the value
  -- names a room that exists, and point it at the first room on a first run.
  local names = {}
  for _, r in ipairs(rooms) do names[#names + 1] = r.name end
  if #names == 0 then return end
  local want = Properties["Presence Room"]
  for _, n in ipairs(names) do if n == want then return end end
  if want == nil or want == "" or want == "-" then prop("Presence Room", names[1]) end
end

-- 1.17.11: store only the edited room and key, with the Rooms JSON value at the time (jsonFollow /
-- jsonOffDelaySec), so loadRooms can drop the override once the Rooms JSON value for that key changes.
-- Before, one Composer edit stored follow and offDelaySec for every presence room and later JSON edits were ignored.
local function savePresenceUI(room, key)
  if type(PersistData) ~= "table" or not (room and room.pr) then return end
  if type(PersistData.presenceUI) ~= "table" then PersistData.presenceUI = {} end
  local k = room.pr.key or room.name
  local e = type(PersistData.presenceUI[k]) == "table" and PersistData.presenceUI[k] or {}
  if key == "follow" then e.follow, e.jsonFollow = room.pr.follow, room.pr.jsonFollow
  elseif key == "offDelaySec" then e.offDelaySec, e.jsonOffDelaySec = room.pr.offDelaySec, room.pr.jsonOffDelaySec end
  PersistData.presenceUI[k] = e
end

local OWN_BAND = 8                -- section 7: own-ramp range and manual threshold, in level points
local PRES_SOURCES = { esp = true, robot = true }
ROBOT_LUX_TARGET_DEFAULT = 18     -- 1.17.15: sensor-unit target (EP1 602/1015: ~41 real lux)
ROBOT_LIGHT_LEVEL_DEFAULT = 35    -- 1.17.15: modest dimmer level (~1/3) when dark, bounded by max_level
local prRobot = {}                -- 1.17.15: robot-presence helpers (grouped to stay under Lua 5.1 local cap)
function prRobot.has(src, want)
  if type(src) ~= "string" then return false end
  for name in src:gmatch("[^,]+") do
    if name == want then return true end
  end
  return false
end
function prRobot.hasPeople(src)
  if type(src) ~= "string" then return false end
  for name in src:gmatch("[^,]+") do
    if PRES_SOURCES[name] and name ~= "robot" then return true end
  end
  return false
end
function prRobot.only(pr)
  return pr ~= nil and pr.robotActive == true and not pr.peopleActive
end
function prRobot.level(room, light, keepLit)
  local rl = room.pr and room.pr.robotLight
  if not rl then return nil end
  local lux
  if rl.dev then
    lux = tonumber(C4:GetDeviceVariable(rl.dev, rl.var))
    if not keepLit and lux ~= nil and lux >= rl.target then
      return 0, lux, rl.target
    end
  end
  local maxLv = room.max_level or 100
  if light and light.max_level then maxLv = math.min(maxLv, light.max_level) end
  return clamp(rl.level, 0, maxLv), lux, rl.target
end
function prRobot.isChange(room, v)
  local pr = room.pr
  if not pr or not pr.allow["robot"] then return false end
  if pr.robotActive then return true end
  -- Robot just left (OCC 0 dock/clear) while robotOffDelaySec is running: a robot OFF (v == 0) is not manual.
  if v == 0 and not pr.occIn and pr.lastOnSrc == "robot"
     and (pr.state == PR_OCCUPIED or pr.state == PR_FADING) then
    return true
  end
  return false
end
local presenceByKey = {}          -- lower-case roomKey -> room (rooms with a valid presence object)
local presenceWarn = ""           -- Rooms JSON warnings for presence, shown in Status
local gateOpen, gateUntil = false, 0  -- T14: no ramps until the first snapshot, or 180 s after start / Rooms JSON change
local snapshotSeen = false        -- a HELLO was accepted since DLS started (OK RESYNC until then)
local snapshot = nil              -- { left = N, seen = {} } while a HELLO batch is being read
local lastAcceptedAt = 0          -- last accepted HELLO or OCC (silence timer, section 3)
local silenceTripped = false
local presenceTimer = nil

local function latlon() return tonumber(Properties["Latitude"]), tonumber(Properties["Longitude"]) end
local function silenceSec() return tonumber(Properties["Occupancy Silence (sec)"]) or 180 end
local function minuteOf(now) local d = os.date("*t", now) return d.hour * 60 + d.min end
local function isLightOn(l) return curLevel(l) > 0 or (l.lastLevel or 0) > 0 end
local function anyOn(room)
  for _, l in ipairs(room.lights) do if isLightOn(l) then return true end end
  return false
end
local function anyHeld(room)
  for _, l in ipairs(room.lights) do if l.overrideUntil or l.offHold then return true end end
  return false
end
-- 1.17.5: remember the level the lux loop settled at (lights on, room.lux loop, measured lux within 30% of the
-- target on this pass). It caps the next dusk seed. Saved when it moves by 2 or more, or every 15 min.
local function noteLuxConverged(room, now)
  if room.luxOkAt ~= now or room.morningOn or not room.luxLevel or not anyOn(room) then return end
  local v = math.floor(room.luxLevel * 10 + 0.5) / 10
  if room.luxConv and math.abs(v - room.luxConv) < 2 and room.luxConvAt and now - room.luxConvAt < 900 then return end
  room.luxConv, room.luxConvAt = v, now
  if type(PersistData) == "table" then
    if type(PersistData.luxConverged) ~= "table" then PersistData.luxConverged = {} end
    PersistData.luxConverged[room.name] = v
  end
  dbg("lux loop converged level saved", room.name, tostring(v))
end
-- 1.17.7: the lux loop level survives a reload (PersistData.luxLevel, restored when under LUX_RESTORE_SEC old).
function LuxPersist(room, now)
  if type(PersistData) ~= "table" then return end
  if type(PersistData.luxLevel) ~= "table" then PersistData.luxLevel = {} end
  PersistData.luxLevel[room.name] = room.luxLevel
    and { v = math.floor(room.luxLevel * 10 + 0.5) / 10, t = now or os.time() } or nil
end
-- 1.17.7 anti-windup: true when no light in the room can follow the loop (room hold, every light held or
-- off-held, or an off fade running). ComputeRoomTarget does not integrate then.
function LuxFrozen(room, now)
  if offFadeRunning and offFadeRunning(room) then return true end
  if room.overrideUntil and now < room.overrideUntil then return true end
  local any = false
  for _, l in ipairs(room.lights or {}) do
    any = true
    if not ((l.overrideUntil and now < l.overrideUntil) or l.offHold) then return false end
  end
  return any
end
-- 1.17.7: bumpless hand-back. The loop restarts from what the room shows now (average level of the lit lights,
-- per-light scale undone) after a hold expiry, Away->Home / release, reload, gate reconcile or morning end, so
-- the next correction moves from there and does not jump to the open-loop model.
function LuxHandBack(room, now, why)
  if not room.lux then return end
  local sum, n = 0, 0
  for _, l in ipairs(room.lights or {}) do
    local v = curLevel(l)
    if v <= 0 then v = l.lastLevel or 0 end
    if v > 0 then
      sum = sum + v / ((l.scale and l.scale > 0) and l.scale or 1)
      n = n + 1
    end
  end
  if n == 0 then return end
  room.luxLevel = clamp(sum / n, room.min_level, 100)
  room.luxSat, room.luxLatch = nil, nil
  LuxPersist(room, now)
  dbg("lux loop hand-back", room.name, string.format("%.1f", room.luxLevel), tostring(why))
end
local function prUnconfirmed(src) return src == "unknown" or src == "stuck" end
local roomsJsonError = ""         -- 1.17.11 (B10): last failed Rooms JSON load (previous rooms kept), shown in Status
local function presenceStatusPrefix()
  local s = ""
  if roomsJsonError ~= "" then s = s .. "Rooms JSON error: " .. roomsJsonError .. " (previous rooms kept) | " end
  if silenceTripped and next(presenceByKey) then s = s .. "Presence feed lost | " end
  if presenceWarn ~= "" then s = s .. "Rooms JSON warning: " .. presenceWarn .. " | " end
  return s
end

-- 1.11.6: per-light manual holds survive a driver reload (Composer import or project refresh). Without this a
-- reload forgot the hold and the first tick inside the off window (or off enforcement) turned the light off
-- again straight after the user had turned it on by hand.
local function saveHolds()
  if not PersistData then return end
  local t = {}
  local rh_all, kinds = nil, nil
  for _, room in ipairs(rooms) do
    local rh = nil
    for _, l in ipairs(room.lights) do
      if l.overrideUntil or l.offHold or l.manualOn then
        rh = rh or {}
        rh[tostring(l.id)] = { u = l.overrideUntil or 0, o = (l.offHold == true), m = (l.manualOn == true) or nil }   -- 1.17.10: m
      end
    end
    if rh then t[room.name] = rh end
    if room.overrideUntil then                              -- 1.11.7: scene/Off holds survive a reload too
      rh_all = rh_all or {}
      rh_all[room.name] = room.overrideUntil
      if room.holdKind then                                 -- 1.17.5: Off-scene hold kind; 1.17.10: off / offOut
        kinds = kinds or {}
        kinds[room.name] = (room.holdKind == "off" and room.offHoldOut) and "offOut" or room.holdKind
      end
    end
  end
  PersistData.holds = t
  PersistData.roomHolds = rh_all
  PersistData.roomHoldKinds = kinds
end

local function prSave()
  if not PersistData then return end
  local t = {}
  for _, room in ipairs(rooms) do
    if room.pr then
      local holds = {}
      for _, l in ipairs(room.lights) do if l.offHold then holds[#holds + 1] = l.id end end
      t[room.pr.key] = { state = room.pr.state, offHold = holds }
    end
  end
  PersistData.presence = t
  saveHolds()                                  -- 1.11.6: keep per-light manual holds with it
end

-- 1.16.0: Presence Lighting Off releases presence-driven rooms back to the schedule (manual holds stay).
-- A parked room would have nothing left to turn its lights off, which is the failure this switch prevents.
local function releasePresenceRooms()
  local released = {}
  for _, room in ipairs(rooms) do
    local pr = room.pr
    if pr then
      local held = (pr.state == PR_HOLD)          -- 1.16.4: a per-light hold must not block the room release
      pr.fadeAt, pr.offAt, pr.graceUntil = nil, nil, nil   -- 1.17.9: grace too
      pr.robotLit, pr.robotOff = nil, nil                  -- 1.17.15: robot light state
      for _, l in ipairs(room.lights or {}) do l.preFade = nil; l.pending = nil end
      if not held and pr.state ~= PR_VACANT then
        pr.state, pr.occIn = PR_VACANT, false   -- rawOcc is kept: switch-On recomputes from it, no new edge needed
        pr.robotActive, pr.peopleActive, pr.activeSrc = false, false, ""
        room.released = true
        released[#released + 1] = room
      end
    end
  end
  prSave()
  for _, room in ipairs(released) do fire("Room Vacant", room.name) end
  if #released > 0 then dbg("presence off: released rooms", #released) end
end

-- T1/T2 window test: is the room inside its on window (section 6 uses the off window for night level)?
local function prInWindow(room, now, lat, lon)
  if not dayOk(room.days, now) then return false end
  if room.morningOn then return true end          -- 1.17.0: morning window
  local minNow = minuteOf(now)
  if room.on_daylight then
    local offMin = offMinFor(room.off or "23:00", now, lat, lon)
    if offMin == nil then return false end
    if offMin < 720 then                     -- 1.11.7: off after midnight: open from noon to midnight, then to off
      return room.dayTriggered == true and (minNow >= 720 or minNow < offMin)
    end
    -- 1.17.10: off before midnight: the window is from the trigger (after noon-60) to off. A walk-in just after
    -- midnight, before the daily reset, is not the evening window.
    local rise, set = dayEvents(now, lat, lon)
    local noon = (rise and set) and math.floor((rise + set) / 2) or 720
    return room.dayTriggered == true and minNow >= noon - 60 and minNow < offMin
  end
  local onMin = resolveTimeSpec(room.on, now, lat, lon)
  local offMin = offMinFor(room.off, now, lat, lon)
  if onMin == nil or offMin == nil then return true end
  if onMin <= offMin then return minNow >= onMin and minNow < offMin end
  return minNow >= onMin or minNow < offMin
end

-- OCCUPIED follow room: lights at the DLS target (in window) or nightLevel (off window). Holds are respected.
-- 1.17.5: fromSchedule = true when Update drives a room that was already OCCUPIED. A turn-on from all-off there
-- is a dusk trigger, on window opening or hold release, so it ramps over Ramp Time (sec). Walk-ins (occupancy
-- edges), the gate-open reconcile and manual-off restores keep the fast fadeInSec.
local function presenceDrive(room, now, inWindow, fromSchedule, fastFade)
  if Properties["Presence Lighting"] ~= "On" then return end   -- 1.16.4: switch Off = schedule owns the room
  local pr = room.pr
  local lat, lon = latlon()
  if not (lat and lon and gateOpen and pr.follow and pr.state == PR_OCCUPIED and Properties["Enabled"] == "On") then return end
  if room.overrideUntil and now < room.overrideUntil then return end   -- scene hold blocks presence ramps
  if offFadeRunning(room) then return end   -- 1.17.3: the off-edge glide to nightLevel owns the lights
  if prRobot.only(pr) and pr.robotLight then
    -- 1.17.15: robot-only occupancy with per-room robotLight config: skip if already bright, else modest level
    if pr.robotOff then return end
    local fadeMs = math.floor(pr.fadeInSec * 1000 + 0.5)
    local allOff = not anyOn(room)
    if (fromSchedule or not allOff) and not fastFade then
      fadeMs = (tonumber(Properties["Ramp Time (sec)"]) or 90) * 1000
    end
    local rlLv, rlux, rtgt = prRobot.level(room, nil, pr.robotLit == true)
    if rlLv <= 0 then
      if not pr.robotLit then
        dbg("robot light skipped, already bright", room.name,
          "lux " .. tostring(rlux), "target " .. tostring(rtgt))
      end
      return
    end
    pr.robotLit = true
    for _, l in ipairs(room.lights) do
      if not l.overrideUntil and not l.offHold and not (fromSchedule and isLightOn(l)) then
        local lv = prRobot.level(room, l, true)
        local maxLv = room.max_level or 100
        if l.max_level then maxLv = math.min(maxLv, l.max_level) end
        local v = math.min(clamp(lv * l.scale, 0, 100), maxLv)
        if v >= 1 then
          if l.lastLevel == nil or math.abs(v - l.lastLevel) >= 2 then sendLevel(l, v, fadeMs) end
        end
      end
    end
    return
  end
  if inWindow == nil then inWindow = prInWindow(room, now, lat, lon) end
  local lvl, cct
  local fixed = pr.levels ~= nil                                   -- 1.17.2: fixed walk-in levels, no lux loop
  local allOff = not anyOn(room)
  -- 1.17.5: turning on from all-off: start the lux loop at the open-loop model level, not the old floor value
  if allOff and inWindow and not fixed then room.luxSeed = true end
  if fixed then
    lvl = luxTargetFor({ targets = pr.levels, target = pr.nightLevel, allowZero = true }, now, minuteOf(now), lat, lon)   -- 1.17.11: 0 = off
  elseif inWindow then lvl, cct = ComputeRoomTarget(room, now, lat, lon)
  elseif pr.nightAfterDark and (SunPositionCached(now, lat, lon) or -1) > 0 then
    lvl = 0          -- 1.17.3: off window in daylight (before the evening trigger): no walk-in light
  else lvl = pr.nightLevel end
  if allOff then room.luxLatch = nil end                           -- 1.17.7: all-off ends the saturation latch
  local fadeMs = math.floor(pr.fadeInSec * 1000 + 0.5)
  if (fromSchedule or not allOff) and not fastFade then
    -- 1.17.5: dusk / window-open turn-on; 1.17.7: every schedule pass (hold expiry, lux correction) and any
    -- drive of a room whose lights are already on (e.g. Away->Home) uses Ramp Time too. fadeInSec is only for
    -- turning a dark room on at an occupancy edge (or people joining a robot-only room).
    fadeMs = (tonumber(Properties["Ramp Time (sec)"]) or 90) * 1000
  end
  for _, l in ipairs(room.lights) do
    -- 1.17.11: fixed-level rooms keep the walk-in level while occupied: a schedule pass (level boundary)
    -- does not re-level a light that is already on (owner rule: small rooms keep it until they empty)
    if not l.overrideUntil and not l.offHold and not (fixed and fromSchedule and isLightOn(l)) then
      local lv = lvl
      if fixed and l.max_level then lv = math.min(lv, l.max_level)
      elseif inWindow and not fixed and (l.windows or l.window_gain or l.facing_deg or l.max_level) then
        lv = ComputeRoomTarget(room, now, lat, lon, l)
      end
      if lv < 1 then
        if (l.lastLevel or 0) > 0 then sendLevel(l, 0, fadeMs) end
      else
        local v = clamp(lv * l.scale, 0, 100)
        if v <= 0 then
          if (l.lastLevel or 0) > 0 then sendLevel(l, 0, fadeMs) end
        else
          if l.lastLevel == nil or math.abs(v - l.lastLevel) >= 2 then sendLevel(l, v, fadeMs) end
          if l.kind == "lifx" and cct and (not l.lastCCT or math.abs(cct - l.lastCCT) >= 50) then
            sendCCT(l, cct, fadeMs)
          end
        end
      end
    end
  end
  if inWindow and not fixed then noteLuxConverged(room, now) end   -- 1.17.5
end

-- T5 / T10: clear every hold in the room and fade all lights that are on to 0 over fadeOutSec.
-- 1.17.10: the dim-to-warn is gone; l.preFade is the level before this fade (kept for the grace restore), and
-- pr.fadeWin the on-window state then (a grace restore across a window boundary computes the target instead).
local function prStartFade(room, now)
  if Properties["Presence Lighting"] ~= "On" then return end   -- 1.16.5: not even from an AWAY edge
  local pr = room.pr
  if not gateOpen then return end                    -- no ramps while the gate is closed (reconcile does it)
  cancelOffFade(room)
  room.overrideUntil = nil
  room.holdKind, room.offHoldOut = nil, nil                         -- 1.17.11: the hold kind goes with the hold
  for _, l in ipairs(room.lights) do l.overrideUntil, l.offHold, l.manualOn = nil, nil, nil end   -- 1.17.11: manualOn
  pr.offAt, pr.graceUntil = nil, nil
  pr.robotLit, pr.robotOff = nil, nil                               -- 1.17.15: reset robot light state on fade
  local lat, lon = latlon()
  pr.fadeWin = nil
  if lat and lon then pr.fadeWin = prInWindow(room, now, lat, lon) end
  local ms = math.floor(pr.fadeOutSec * 1000 + 0.5)
  local any = false
  for _, l in ipairs(room.lights) do
    if isLightOn(l) then
      any = true
      l.preFade = math.max(curLevel(l), l.lastLevel or 0)
      sendLevel(l, 0, ms)
    else
      l.preFade = nil
    end
  end
  if any then
    pr.state = PR_FADING
    pr.fadeAt = now + math.ceil(ms / 1000) + 2
  else
    if pr.state ~= PR_VACANT then fire("Room Vacant", room.name) end
    pr.state = PR_VACANT
  end
  dbg("presence fade", room.name, any and "fading" or "nothing on")
  prSave()
end

-- 1.17.9: put back the levels from before the off fade at once (occupancy in the grace after it).
-- Returns true when at least one light had a level to restore.
-- 1.17.10: not across an on-window boundary (on <-> off window since the fade): returns false, so the caller
-- computes the current target instead of the stale pre-fade level.
local function prRestore(room, now, why)
  local pr = room.pr
  local any = false
  if not gateOpen then return false end
  local lat, lon = latlon()
  if pr.fadeWin ~= nil and lat and lon and prInWindow(room, now, lat, lon) ~= pr.fadeWin then
    pr.graceUntil, pr.fadeAt = nil, nil
    dbg("presence restore skipped, window changed", room.name, why)
    return false
  end
  for _, l in ipairs(room.lights) do
    if l.preFade and l.preFade > 0 and not l.overrideUntil and not l.offHold then
      sendLevel(l, l.preFade, 500)
      any = true
    end
  end
  pr.graceUntil, pr.fadeAt = nil, nil
  if any then dbg("presence restore", room.name, why) end
  return any
end

-- 1.17.11 (D17): a VACANT -> OCCUPIED edge in a follow room outside its window evaluates the dusk trigger and the
-- morning latch at once, so presenceDrive picks the real level (it used to wait up to an Update interval).
local function prEvalWindowNow(room, now)
  local lat, lon = latlon()
  if not (lat and lon and room.pr and room.pr.follow and dayOk(room.days, now)) then return end
  if prInWindow(room, now, lat, lon) then return end
  local minNow = minuteOf(now)
  local rise, set = dayEvents(now, lat, lon)
  local noon = (rise and set) and math.floor((rise + set) / 2) or 720
  if room.on_daylight and evalDaylightTrigger then evalDaylightTrigger(room, now, minNow, noon, lat, lon) end
  if room.morning and morningTick then morningTick(room, now, minNow, lat, lon) end
end

-- Occupancy edge handling (T1-T4, T6, T13). immediate = AWAY command: rooms left empty fade at once.
local function prSetOcc(room, now, newOcc, src, immediate)
  local pr = room.pr
  local was = pr.occIn
  local wasPeople = pr.peopleActive == true
  local wasRobot = pr.robotActive == true
  local needUpdate = false
  pr.occIn = newOcc
  pr.activeSrc = newOcc and src or ""
  pr.robotActive = newOcc and prRobot.has(src, "robot") or false
  pr.peopleActive = newOcc and prRobot.hasPeople(src) or false
  if newOcc then
    pr.lastOnSrc = src
    pr.offAt = nil                                                  -- T4
    if pr.peopleActive then pr.robotOff = nil end
    if pr.robotActive and not wasRobot then pr.robotOff = nil end
    if not was then
      local inGrace = pr.state == PR_VACANT and pr.graceUntil and now < pr.graceUntil
        and Properties["Presence Lighting"] == "On" and Properties["Enabled"] == "On" and not presenceAway
      pr.graceUntil = nil
      if inGrace then
        pr.state = PR_OCCUPIED                                      -- 1.17.9: back within the grace after the off
        fire("Room Occupied", room.name)
        prEvalWindowNow(room, now)                                  -- 1.17.11: D17
        local skipRestore = prRobot.only(pr) and pr.robotLight ~= nil
        if skipRestore or not prRestore(room, now, "grace") then
          if pr.follow then presenceDrive(room, now)                -- 1.17.10: current target, not pre-fade
          elseif gateOpen then needUpdate = true end
        end
      elseif pr.state == PR_VACANT then
        pr.state = PR_OCCUPIED                                      -- T1 / T2
        fire("Room Occupied", room.name)
        -- 1.17.5: an Off-scene hold lasts until daylight or occupancy: a walk-in releases it in a follow room.
        -- Normal scene holds are kept. (Vacancy already cleared any hold via prStartFade; this covers an Off
        -- pressed while the room was already vacant.)
        if pr.follow and room.overrideUntil and room.holdKind and gateOpen
           and Properties["Presence Lighting"] == "On" then
          room.overrideUntil, room.holdKind, room.offHoldOut = nil, nil, nil   -- 1.17.11: offHoldOut too
          dbg("walk-in releases Off hold", room.name)
        end
        if pr.follow then
          prEvalWindowNow(room, now)                                -- 1.17.11: D17, before the level is picked
          presenceDrive(room, now)
        elseif gateOpen and Properties["Presence Lighting"] == "On" then
          needUpdate = true
        end
      elseif pr.state == PR_FADING then
        pr.state = PR_OCCUPIED                                      -- T6
        local skipRestore = prRobot.only(pr) and pr.robotLight ~= nil
        if not skipRestore and prRestore(room, now, "fade") then
          -- 1.17.11: re-entry during the fade-out puts the pre-fade levels back at once, like the grace
        elseif pr.follow then
          presenceDrive(room, now)
        elseif gateOpen then
          for _, l in ipairs(room.lights) do
            if l.preFade and l.preFade > 0 and not l.overrideUntil then
              sendLevel(l, l.preFade, math.floor(pr.fadeInSec * 1000 + 0.5))
            end
          end
        end
      end
    elseif pr.peopleActive and not wasPeople and pr.state == PR_OCCUPIED then
      -- 1.17.15: person joined a robot-only room: promote from robot level (or dark) to presence level
      pr.robotLit = nil
      if pr.follow then
        prEvalWindowNow(room, now)
        presenceDrive(room, now, nil, false, true)
      elseif gateOpen and Properties["Presence Lighting"] == "On" then
        needUpdate = true
      end
    end
  elseif immediate and (pr.state == PR_OCCUPIED or pr.state == PR_HOLD) then
    prStartFade(room, now)                                          -- T13
  elseif (pr.state == PR_OCCUPIED or pr.state == PR_HOLD)
     and (was or (pr.state == PR_HOLD and not pr.offAt and not prUnconfirmed(src))) then
    local delay = (pr.lastOnSrc == "robot") and pr.robotOffDelaySec or pr.offDelaySec
    pr.offAt = now + delay                                          -- T3 / T10
    pr.offConfirmed = not prUnconfirmed(src)
  end
  prSave()
  if needUpdate then safeUpdate() end
end

-- Turn the raw source (rawOcc, rawSrc) into occIn: allow-list, then the AWAY filter (section 8).
local function prRecompute(room, now, immediate)
  local pr = room.pr
  local occ, src = false, pr.rawSrc or "clear"
  if pr.rawOcc then
    local kept = {}
    for name in (pr.rawSrc or ""):gmatch("[^,]+") do
      if pr.allow[name] then kept[#kept + 1] = name end
    end
    -- 1.17.10: room occupancy wins over house AWAY (the old AWAY filter kept only "robot"); a room that goes
    -- vacant while Away gets the normal vacancy off
    if #kept > 0 then occ, src = true, table.concat(kept, ",") end
  end
  prSetOcc(room, now, occ, src, immediate)
end

-- Gate opens (snapshot or timeout): bring every room to the state its occupancy now implies.
local function prReconcile(now)
  local needUpdate = false
  for _, room in ipairs(rooms) do
    local pr = room.pr
    if pr then
      if pr.occIn then
        room.released = nil
        pr.offAt = nil
        if pr.state ~= PR_HOLD then
          local wasVacant = pr.state == PR_VACANT
          pr.state = PR_OCCUPIED
          if wasVacant then fire("Room Occupied", room.name) end         -- 1.17.11: N8, a real VACANT -> OCCUPIED
          if pr.follow then
            if anyOn(room) then LuxHandBack(room, now, "reconcile") end   -- 1.17.7
            presenceDrive(room, now)
          elseif gateOpen and Properties["Presence Lighting"] == "On" then
            needUpdate = true
          end
        end
      elseif pr.state == PR_HOLD and not anyOn(room) then
        -- restored manual-off hold (T14): only a confirmed vacancy plus the off delay ends it (T10)
        if prUnconfirmed(pr.rawSrc) then
          pr.offAt = nil
        elseif not pr.offAt then
          pr.offAt, pr.offConfirmed = now + pr.offDelaySec, true
        end
      else
        pr.offAt = nil
        if pr.state ~= PR_VACANT and anyOn(room) then
          prStartFade(room, now)
        else
          local wasVacant = (pr.state == PR_VACANT)
          pr.state = PR_VACANT
          pr.robotLit, pr.robotOff = nil, nil                       -- 1.17.15
          if not wasVacant then fire("Room Vacant", room.name) end
          -- 1.16.5: a release must not destroy a per-light hold one switch-cycle later
          if not room.released then
            for _, l in ipairs(room.lights) do l.offHold = nil end
          end
          -- 1.17.11 (B4): pr.state is not persisted, so after a reload a vacant follow room can carry a restored
          -- "until vacant" hold (PR_VACANT_HOLD_SEC) that nothing ends (presenceTick needs not anyHeld). Cut such a
          -- hold to the room's off delay: when it runs out the normal vacancy fade turns the lights off.
          if pr.follow and anyOn(room) then
            local holdSec = (tonumber(Properties["Override Hold (min)"]) or 120) * 60
            local cut = false
            for _, l in ipairs(room.lights) do
              if l.overrideUntil and l.overrideUntil > now + holdSec then
                l.overrideUntil = now + pr.offDelaySec
                cut = true
              end
            end
            if cut then dbg("reconcile: until-vacant hold cut to the off delay", room.name, tostring(pr.offDelaySec)) end
          end
        end
      end
    end
  end
  prSave()
  if needUpdate then safeUpdate() end
end

-- 1.17.15: robot-originated level change in a presence room (no hold, no manual log).
function prRobot.onChange(room, light, v, now)
  local pr = room.pr
  local fadeMs = math.floor(pr.fadeInSec * 1000 + 0.5)
  if pr.peopleActive then
    -- People presence owns the room: discard the robot's level and restore the presence level.
    local prev = light.lastLevel
    if prev == nil then prev = light.initLevel or 0 end
    if math.abs(v - prev) >= 1 then sendLevel(light, prev, fadeMs) end
    dbg("robot change discarded, people present", room.name, tostring(light.id),
      "req " .. tostring(v), "restore " .. tostring(math.floor(prev + 0.5)))
    return
  end
  if v == 0 then
    light.lastLevel = 0
    pr.robotLit = nil
    if pr.robotActive then
      pr.robotOff = true
      dbg("robot light off", room.name, tostring(light.id))
    else
      pr.robotOff = nil
      if not anyOn(room) and pr.state ~= PR_VACANT then
        pr.state, pr.offAt, pr.fadeAt = PR_VACANT, nil, nil
        fire("Room Vacant", room.name)
      end
      dbg("robot light off, room vacant", room.name, tostring(light.id))
      prSave()
    end
    return
  end
  if pr.robotLight then
    local want, rlux, rtgt = prRobot.level(room, light, pr.robotLit == true)
    if want <= 0 then
      sendLevel(light, 0, fadeMs)
      dbg("robot light suppressed, already bright", room.name, tostring(light.id),
        "req " .. tostring(v), "lux " .. tostring(rlux), "target " .. tostring(rtgt))
      return
    end
    pr.robotLit = true
    pr.robotOff = nil
    local maxLv = room.max_level or 100
    if light.max_level then maxLv = math.min(maxLv, light.max_level) end
    local targetLvl = math.min(clamp(want * light.scale, 0, 100), maxLv)
    if math.abs(v - targetLvl) >= 2 or v > maxLv then
      sendLevel(light, targetLvl, fadeMs)
    else
      light.lastLevel = v
    end
    dbg("robot light level", room.name, tostring(light.id),
      "req " .. tostring(v), "set " .. tostring(math.floor(targetLvl + 0.5)),
      "lux " .. tostring(rlux), "target " .. tostring(rtgt))
    return
  end
  light.lastLevel = v
  dbg("robot light level", room.name, tostring(light.id), tostring(v))
end

-- Manual change on a presence room (section 7 rule 4 onwards). v = new level.
local function prManual(room, light, v, now)
  if prRobot.isChange(room, v) then return prRobot.onChange(room, light, v, now) end
  local pr = room.pr
  local base = light.lastLevel or 0
  if pr.levelOnly and pr.follow then
    -- 1.16.19: on/off belongs to presence. A manual level change holds brightness only (until the room fades).
    light.lastLevel = v
    if pr.state == PR_FADING then dbg("presence manual change ignored, fading", room.name, tostring(light.id)) return end
    if v == 0 then
      light.overrideUntil, light.offHold = nil, nil
      if pr.state == PR_OCCUPIED and not pr.rawOcc then               -- 1.17.1: sensors already clear (off delay
        pr.state, pr.offAt, pr.fadeAt = PR_VACANT, nil, nil           -- running): the hand-off is the vacancy, honour it
        dbg("presence manual off while sensors clear, room vacant", room.name, tostring(light.id))
        fire("Room Vacant", room.name)
        prSave()
        return
      end
      if pr.state == PR_OCCUPIED then presenceDrive(room, now) end   -- occupied: presence turns it back on
      dbg("presence manual off, level-only room", room.name, tostring(light.id))
      prSave()
      return
    end
    light.offHold = nil
    if pr.state == PR_HOLD then pr.state = PR_OCCUPIED end
    if pr.state == PR_VACANT then                                   -- hand-on in a vacant room: off timer, not a hold
      pr.state = PR_OCCUPIED
      pr.offAt = now + pr.offDelaySec
      pr.offConfirmed = true
      fire("Room Occupied", room.name)                              -- 1.17.11: N8
    end
    -- 1.17.10: in a follow room a manual / Lutron-scene level holds until the room goes vacant (prStartFade
    -- clears it), not for Override Hold (min)
    light.overrideUntil = math.max(light.overrideUntil or 0, now + PR_VACANT_HOLD_SEC)
    dbg("presence manual level, level-only room", room.name, tostring(light.id), tostring(v), "held until vacant")
    prSave()
    return
  end
  if v == 0 and pr.state == PR_OCCUPIED and base > 0 then           -- manual off in an occupied room: T8 / T9
    local already = light.offHold
    light.offHold = true
    if not already then fire("Lighting Held", room.name) end
    light.lastLevel = 0
    local others = false
    for _, o in ipairs(room.lights) do if o ~= light and isLightOn(o) then others = true end end
    if not others then pr.state = PR_HOLD end
    dbg("presence manual off, hold", room.name, tostring(light.id))
    prSave()
    return
  end
  light.lastLevel = v
  if v > 0 and light.offHold then                                   -- T11
    light.offHold = nil
    if pr.state == PR_HOLD then pr.state = PR_OCCUPIED end
  end
  if pr.state == PR_FADING then                                     -- T12
    pr.state = PR_OCCUPIED
    pr.offAt = now + pr.offDelaySec
  end
  local holdSec = (tonumber(Properties["Override Hold (min)"]) or 120) * 60
  -- 1.17.10: follow room with someone in it: the manual / Lutron-scene level holds until the room goes vacant
  if pr.follow and pr.state ~= PR_VACANT then holdSec = PR_VACANT_HOLD_SEC end
  local wasHeld = light.overrideUntil and light.overrideUntil > now
  light.overrideUntil = math.max(light.overrideUntil or 0, now + holdSec)
  if not wasHeld then fire("Lighting Held", room.name) end
  dbg("presence manual change, light hold", room.name, tostring(light.id))
  prSave()
end

-- 1 s timer: off delays, fades, feed silence (section 3), gate timeout (T14), vacancy fade for manual-on lights.
local function presenceTick()
  local now = os.time()
  tickCount = (tickCount or 0) + 1
  if tickCount % 5 == 0 then syncPresenceUI() end   -- 1.16.1: the state property is otherwise frozen
  checkLightConfirmations(now)
  if not gateOpen and now >= gateUntil then
    gateOpen = true
    dbg("presence gate open (timeout)")
    prReconcile(now)
  end
  if now - lastAcceptedAt >= silenceSec() and not silenceTripped then
    silenceTripped = true
    dbg("presence feed lost")
    for _, room in ipairs(rooms) do
      if room.pr then
        room.pr.rawOcc, room.pr.rawSrc = false, "unknown"
        prRecompute(room, now, false)
      end
    end
    Update()   -- refresh Status now so "Presence feed lost" shows without waiting for the main timer
  end
  if Properties["Presence Lighting"] ~= "On" then return end   -- 1.16.5: the schedule owns every room while Off

  if not gateOpen then return end
  for _, room in ipairs(rooms) do
    local pr = room.pr
    if pr then
      if pr.offAt and now >= pr.offAt and (pr.state == PR_OCCUPIED or pr.state == PR_HOLD) then
        if Properties["Enabled"] ~= "On" then
          pr.offAt = pr.offAt or now        -- retried by presenceTick
        elseif pr.state == PR_HOLD and not pr.offConfirmed and not anyOn(room) then
          pr.offAt = nil          -- not a confirmed vacancy: the manual-off hold stays (lights are off)
        else
          prStartFade(room, now)                                    -- 1.17.10: no dim-to-warn any more
        end
      end
      if pr.state == PR_FADING and pr.fadeAt and now >= pr.fadeAt then
        pr.state, pr.fadeAt = PR_VACANT, nil
        -- 1.17.9: grace after the off: occupancy within graceSec restores the levels from before the fade
        if (pr.graceSec or 0) > 0 then pr.graceUntil = now + pr.graceSec end
        fire("Room Vacant", room.name)
        prSave()
      end
      if pr.graceUntil and now >= pr.graceUntil then pr.graceUntil = nil end
      -- a manual-on light in a vacant follow room fades once its hold has expired (section 5 note)
      if pr.state == PR_VACANT and pr.follow and not pr.occIn and not presenceAway
         and not room.overrideUntil and not (room.wake and room.wake.enabled)
         and anyOn(room) and (pr.levelOnly or not anyHeld(room)) and Properties["Enabled"] == "On" then   -- 1.16.20: level-only rooms ignore stale holds
        local wait, adopt = false, false
        for _, l in ipairs(room.lights) do
          local cur = curLevel(l)
          if l.lastCmd and l.lastLevel == 0 and cur > OWN_BAND then   -- DLS faded it and it is on again
            if now <= (l.ignoreUntil or 0) then wait = true            -- let late feedback arrive first
            else
              l.lastLevel = cur
              l.overrideUntil = now + (tonumber(Properties["Override Hold (min)"]) or 120) * 60
              adopt = true
            end
          end
        end
        if adopt then prSave() elseif not wait then prStartFade(room, now) end
      end
    end
  end
end

-- Rooms JSON "presence" object: validated with defaults; warnings name <room>.<key>.
local function presenceKey(r)
  if r.key ~= nil then
    local k = tostring(r.key)
    if #k >= 1 and #k <= 32 and k:match("^[%w_%-]+$") then return k end
    return nil
  end
  local k = (tostring(r.name or "")):gsub("[^%w_%-]", "")
  if #k == 0 then k = "Room" end
  return k:sub(1, 32)
end

local function parsePresence(r, room, warns)
  local p = r.presence
  local function warn(k) warns[#warns + 1] = room.name .. "." .. k end
  local function num(k, def, lo, hi, isInt)
    local raw = p[k]
    if raw == nil then return def end
    local v = tonumber(raw)
    if v == nil or v < lo or v > hi or (isInt and v ~= math.floor(v)) then warn(k) return def end
    return v
  end
  local follow = false
  if p.follow ~= nil then
    if type(p.follow) == "boolean" then follow = p.follow else warn("follow") end
  end
  -- 1.16.19: "manualHold":"level" = a hand on the dimmer holds brightness only; presence owns on/off
  local levelOnly = false
  if p.manualHold ~= nil then
    if p.manualHold == "level" then levelOnly = true elseif p.manualHold ~= "all" then warn("manualHold") end
  end
  local list = p.sources
  if list == nil then list = { "esp", "robot" } end
  local allow = {}
  if type(list) ~= "table" then
    warn("sources")
    list = { "esp", "robot" }
  end
  for _, s in ipairs(list) do
    if PRES_SOURCES[s] and not allow[s] then allow[s] = true else warn("sources") end
  end
  -- 1.17.2: "levels":[{"at":"06:30","level":80},{"at":"21:00","level":20}] = fixed walk-in levels by time of day
  -- for a follow room. No lux loop: the level is set once on entry and held for the visit.
  local levels
  if p.levels ~= nil then
    levels = {}
    if type(p.levels) == "table" then
      for _, e in ipairs(p.levels) do
        local lv = type(e) == "table" and tonumber(e.level)
        if lv and lv >= 0 and lv <= 100 and type(e.at) == "string" then
          levels[#levels + 1] = { at = e.at, target = lv }
        else warn("levels") end
      end
    else warn("levels") end
    if #levels == 0 then levels = nil end
  end
  -- 1.17.3: "nightAfterDark":true = outside the on window, nightLevel only while the sun is down (no walk-in
  -- light on a bright afternoon before the evening trigger). Default false keeps the old behaviour.
  local nightAfterDark = false
  if p.nightAfterDark ~= nil then
    if type(p.nightAfterDark) == "boolean" then nightAfterDark = p.nightAfterDark else warn("nightAfterDark") end
  end
  -- 1.17.9: arrival lighting. "arrival": true | false | {"level":30,"lateLevel":5,"lateAfter":"23:30"}.
  -- Default: on for a follow room without fixed "levels" (the Living Room today), off otherwise.
  local arrival
  local a = p.arrival
  if a == nil then a = (follow and levels == nil) end
  if a == true then a = {} end
  if type(a) == "table" then
    local function anum(k, lo, hi)
      if a[k] == nil then return nil end
      local v = tonumber(a[k])
      if v == nil or v < lo or v > hi then warn("arrival." .. k) return nil end
      return v
    end
    arrival = { level = anum("level", 1, 100), lateLevel = anum("lateLevel", 1, 100) }
    if a.lateAfter ~= nil then
      if type(a.lateAfter) == "string" and parseHM(a.lateAfter) then arrival.lateAfter = a.lateAfter
      else warn("arrival.lateAfter") end
    end
  elseif a ~= false then warn("arrival") end
  -- 1.17.15: per-room robot light config: "robotLight": true | false | {"dev":602,"var":1015,"target":18,"level":35}.
  -- Omitted / false: rooms behave exactly as before on robot occupancy.
  local robotLight
  local rl = p.robotLight
  if rl == true then rl = {} end
  if type(rl) == "table" then
    local rdev = rl.dev ~= nil and tonumber(rl.dev) or (room.lux and room.lux.dev) or nil
    if rl.dev ~= nil and (not rdev or rdev <= 0 or rdev ~= math.floor(rdev)) then
      warn("robotLight.dev")
      rdev = room.lux and room.lux.dev or nil
    end
    local inheritVar = (rl.dev == nil or (room.lux and rdev == room.lux.dev)) and (room.lux and room.lux.var) or 1000
    local rvar = rl.var ~= nil and tonumber(rl.var) or inheritVar
    if rl.var ~= nil and (not rvar or rvar <= 0 or rvar ~= math.floor(rvar)) then
      warn("robotLight.var")
      rvar = inheritVar
    end
    local rtgt = ROBOT_LUX_TARGET_DEFAULT
    if rl.target ~= nil then
      local v = tonumber(rl.target)
      if v and v > 0 then rtgt = v else warn("robotLight.target") end
    end
    local rlvl = ROBOT_LIGHT_LEVEL_DEFAULT
    if rl.level ~= nil then
      local v = tonumber(rl.level)
      if v and v >= 1 and v <= 100 then rlvl = v else warn("robotLight.level") end
    end
    robotLight = { dev = rdev, var = rvar, target = rtgt, level = rlvl }
  elseif rl ~= nil and rl ~= false then
    warn("robotLight")
  end
  local offDelay = num("offDelaySec", 180, 10, 3600, true)
  return {
    key = room.key, follow = follow, allow = allow, levelOnly = levelOnly, levels = levels,
    nightAfterDark = nightAfterDark, arrival = arrival, robotLight = robotLight,
    jsonFollow = follow, jsonOffDelaySec = offDelay,   -- 1.17.11: Rooms JSON values, for the Composer override check
    -- 1.17.9: a grace after the vacancy off fade that restores the old levels (1.17.10: dim-to-warn removed,
    -- warnLevelPct / warnSec are ignored)
    graceSec = num("graceSec", 120, 0, 900, false),
    offDelaySec = offDelay,
    robotOffDelaySec = num("robotOffDelaySec", 90, 10, 3600, true),
    fadeInSec = num("fadeInSec", 2, 0, 60, false),
    fadeOutSec = num("fadeOutSec", 30, 0, 300, false),
    nightLevel = num("nightLevel", tonumber(Properties["Night Level (%)"]) or 20, 0, 100, true),
    state = PR_VACANT, occIn = false, rawOcc = false, rawSrc = "unknown", lastOnSrc = "",
    activeSrc = "", robotActive = false, peopleActive = false,
  }
end

---------------------------------------------------------------------------
-- main update
---------------------------------------------------------------------------
-- Presence lighting (1.8.0, UNTESTED). Master property "Presence Lighting" defaults Off; while Off, occupancy
-- behaves exactly as in 1.7.0 (raw sensor value gates turn-on only, nothing is turned off).
-- While On: a room becomes VACANT only after its sensor has read empty continuously for occ.vacancyDelaySec
-- (latch, so brief sensor drop-outs do not cut the lights); it becomes occupied again immediately.
local function presenceOn() return Properties["Presence Lighting"] == "On" end

local function parseOcc(v, room)
  v = tostring(v or ""):lower()
  local on = not (v == "0" or v == "false" or v == "off" or v == "" or v == "unoccupied")
  if room and room.occ and room.occ.invert then on = not on end
  return on
end

local function occupied(room)
  if not room.occ then return true end
  if presenceOn() then return not room.latchVacant end
  return parseOcc(C4:GetDeviceVariable(room.occ.dev, room.occ.var), room)
end

local function startVacancyTimer(room)
  if room.vacancyTimer then return end
  room.vacancyTimer = C4:SetTimer(room.occ.delaySec * 1000, function()
    room.vacancyTimer = nil
    local v = C4:GetDeviceVariable(room.occ.dev, room.occ.var)
    if v ~= nil and presenceOn() and not parseOcc(v, room) then
      room.latchVacant = true
      dbg("vacancy confirmed", room.name)
      safeUpdate()
    end
  end, false)
end

local function onOccupancy(room, occNow)
  if not presenceOn() then return end
  if occNow then
    if room.vacancyTimer then room.vacancyTimer:Cancel() room.vacancyTimer = nil end
    if room.latchVacant then dbg("occupied", room.name) end
    room.latchVacant = false
    Update()
  elseif not room.latchVacant then
    startVacancyTimer(room)
  end
end

-- re-derive latch state from the sensor's current value (startup, Rooms JSON or presence settings changed)
local function resetOccupancy()
  for _, room in ipairs(rooms) do
    if room.occ then
      if room.vacancyTimer then room.vacancyTimer:Cancel() room.vacancyTimer = nil end
      room.latchVacant = false                      -- assume occupied until a vacancy is confirmed
      local v = C4:GetDeviceVariable(room.occ.dev, room.occ.var)
      if v ~= nil and presenceOn() and not parseOcc(v, room) then startVacancyTimer(room) end
    end
  end
end

---------------------------------------------------------------------------
-- curtains (1.9.0, UNTESTED). Master property "Curtain Automation" defaults Off; while Off nothing is sent.
-- Rooms JSON entry: "curtains":[{"id":<SwitchBot Curtain proxy id>,"name":"...","facing_deg":180,
--   "open_level":100,"closed_level":0,"open_at":"sunrise+15","close_at":"sunset+30",
--   "glare_threshold":0.35,"glare_position":25}]
-- Target is openness 0..100 (0 = closed, 100 = open). Openness maps to a level between closed_level and
-- open_level. Rules (evaluated each Update pass, including while Away):
--   before open_at, at/after close_at, or sun below horizon  -> closed (0)
--   direct sun on the window >= glare_threshold              -> glare_position
--   otherwise                                                -> open (100)
-- Direct-sun index = max(0, cos(sun azimuth - facing)) * sin(sun elevation) * cloud transmittance.
-- 1.17.11: vertical window: cos(elevation) instead of sin, sun >= 3 degrees and in front; hysteresis 0.8 x threshold.
-- Rate limits: a curtain is commanded only when its target moved by >= CURTAIN_MIN_CHANGE points since its
-- last command AND at least CURTAIN_MIN_GAP_SEC has passed; all curtains together get at most
-- CURTAIN_DAILY_CAP commands per local day. The cooldown and daily cap are not configurable on purpose.
---------------------------------------------------------------------------
local CURTAIN_MIN_GAP_SEC = 900
local CURTAIN_MIN_CHANGE = 10
local CURTAIN_DAILY_CAP = 200

local function curtainsOn() return Properties["Curtain Automation"] == "On" end

local function parseCurtains(list, room)
  if type(list) ~= "table" then return {} end
  local out = {}
  for _, c in ipairs(list) do
    local id = tonumber(c.id) or 0
    if id > 0 then
      out[#out + 1] = {
        id = id,
        name = c.name or room.name,
        facing = tonumber(c.facing_deg) or room.facing_deg,
        open_level = clamp(tonumber(c.open_level) or 100, 0, 100),
        closed_level = clamp(tonumber(c.closed_level) or 0, 0, 100),
        open_at = c.open_at or "sunrise+15",
        close_at = c.close_at or "sunset+30",
        glare_threshold = clamp(tonumber(c.glare_threshold) or 0.35, 0, 1),
        glare_position = clamp(tonumber(c.glare_position) or 25, 0, 100),
      }
    end
  end
  return out
end

CURTAIN_MIN_EL = 3                 -- 1.17.11: no glare from a sun lower than this (degrees)
CURTAIN_RELEASE = 0.8              -- 1.17.11: glare hysteresis: released under this x threshold

-- returns target openness (0..100) and a short reason, or nil when the sun times cannot be resolved
-- st (optional) is the curtain's curtainState entry; st.glare carries the hysteresis between passes
local function curtainTarget(c, now, lat, lon, st)
  local el, az = SunPositionCached(now, lat, lon)
  local d = os.date("*t", now)
  local minNow = d.hour * 60 + d.min
  local openMin = resolveTimeSpec(c.open_at, now, lat, lon)
  local closeMin = resolveTimeSpec(c.close_at, now, lat, lon)
  if not openMin or not closeMin then return nil, "sun times unavailable" end
  -- 1.17.10: open_at / close_at decide; the old el <= 0 test closed ~4 min before sunset, so a close_at of
  -- sunset+10 never applied. With the sun down inside the window the glare term is 0 (open).
  if minNow < openMin or minNow >= closeMin then
    if st then st.glare = nil end
    return 0, "night"
  end
  local glare = 0
  if c.facing then
    -- 1.17.11: a vertical window takes direct sun by cos(elevation), not sin (the old term was for a skylight):
    -- low sun in front of the window is the glare case. Needs the sun at least CURTAIN_MIN_EL up and in front.
    local front = math.cos(rad(az - c.facing))
    if el >= CURTAIN_MIN_EL and front > 0 then
      glare = front * math.cos(rad(el)) * cloudTransmittance(cloudNow())
    end
  end
  -- 1.17.11: hysteresis, so a cloud-poll change cannot flip the target every 15 min: trip at the threshold,
  -- release only under CURTAIN_RELEASE x threshold
  local on = glare >= c.glare_threshold
  if st and st.glare and glare >= CURTAIN_RELEASE * c.glare_threshold then on = true end
  if st then st.glare = on or nil end
  if on then
    return c.glare_position, string.format("glare %.2f", glare)
  end
  return 100, string.format("open, glare %.2f", glare)
end

local function sendCurtain(c, pct, at)
  enqueue(function()
    -- 1.17.11: persisted when the command really goes out (not when queued): a reload with it still queued
    -- must resend it. A reload after it went out does not re-command (1.17.10).
    if type(PersistData) == "table" then
      if type(PersistData.curtains) ~= "table" then PersistData.curtains = {} end
      PersistData.curtains[tostring(c.id)] = { t = pct, at = at or os.time() }
    end
    if pct >= 100 and c.open_level == 100 then
      C4:SendToDevice(c.id, "OPEN", {})
    elseif pct <= 0 and c.closed_level == 0 then
      C4:SendToDevice(c.id, "CLOSE", {})
    else
      local level = c.closed_level + (c.open_level - c.closed_level) * pct / 100
      C4:SendToDevice(c.id, "SET_POSITION", { POSITION = math.floor(level + 0.5) })
    end
  end)
  dbg("curtain command", c.name, tostring(c.id), "openness", tostring(pct))
end

local function runCurtains(now, lat, lon)
  if not curtainsOn() or #curtains == 0 then return end
  local today = os.date("%Y-%m-%d", now)
  if curtainDay ~= today then curtainDay, curtainSentToday = today, 0 end
  for _, c in ipairs(curtains) do
    local st = curtainState[c.id] or {}                -- 1.17.11: before the target (glare hysteresis lives in st)
    curtainState[c.id] = st
    local target, why = curtainTarget(c, now, lat, lon, st)
    if target == nil then
      dbg("curtain skipped", c.name, why)
    else
      target = math.floor(target + 0.5)
      if st.calc ~= target then                  -- 1.17.4: log each change of the computed target
        dbg("curtain target", c.name, tostring(target), why, "last sent", tostring(st.target),
          "at", st.at and os.date("%H:%M:%S", st.at) or "never")
        st.calc = target
      end
      local moved = (st.target == nil) or (math.abs(target - st.target) >= CURTAIN_MIN_CHANGE)
      local cooled = (st.at == nil) or (now - st.at >= CURTAIN_MIN_GAP_SEC)
      if moved and cooled and curtainSentToday < CURTAIN_DAILY_CAP then
        -- 1.17.10: a reload does not resend the same target; 1.17.11: PersistData is written by sendCurtain
        -- when the command actually goes out
        sendCurtain(c, target, now)
        st.target, st.at = target, now
        st.heldLogged = nil
        curtainSentToday = curtainSentToday + 1
      elseif moved then
        if st.heldLogged ~= target then                -- 1.17.11: once per hold, not every pass
          st.heldLogged = target
          dbg("curtain held (cooldown or cap)", c.name, tostring(target), why)
        end
      else
        st.heldLogged = nil
      end
    end
  end
end

-- ---------------------------------------------------------------------------
-- long off fades (1.16.13)
-- ---------------------------------------------------------------------------
-- One RAMP_TO_LEVEL with a TIME of minutes is not honoured end to end on this project. The Den's
-- 30-minute scheduled off (off_ramp_min 30) reached the Chair Lamp as an instant power-off: the LIFX
-- trace shows on 20% at 23:47:15 and off 20% at 23:47:30 on 2026-11-18, brightness never moved.
-- Long off fades are therefore stepped here: every OFF_FADE_STEP_MS the next level goes out with a
-- ramp time of one step, so a light only ever has to glide for 60 s.
local OFF_FADE_STEP_MS = 60000
local offFades = {}                 -- room.name -> { steps, done, from = {id -> level}, sent = {id -> level}, timer, floor }
offFadeRunning = function(room) return offFades[room.name] ~= nil end

-- 1.17.10: a running off fade ({ endAt, floor }) and the off-enforcement latch survive a reload or Rooms JSON
-- save (PersistData.offFades / PersistData.offEnforce). Before, a reload during the 23:30-00:00 fade cancelled
-- it and follow mode drove the lamps back up for the night. loadRooms resumes the fade or sends the off.
local function persistOffFade(room, f)
  if type(PersistData) ~= "table" then return end
  if type(PersistData.offFades) ~= "table" then PersistData.offFades = {} end
  PersistData.offFades[room.name] = f and { endAt = f.endAt, floor = f.floor } or nil
end
local function setOffEnforce(room, v)
  room.offEnforce = v or nil
  if type(PersistData) ~= "table" then return end
  if type(PersistData.offEnforce) ~= "table" then PersistData.offEnforce = {} end
  PersistData.offEnforce[room.name] = v and true or nil
end

cancelOffFade = function(room, reason)
  local f = offFades[room.name]
  if f then persistOffFade(room, nil) end
  if not f then return end
  dbg("off fade cancel", room.name, "reason " .. (reason or "other"), "step", tostring(f.done), "of", tostring(f.steps))
  if f.timer then pcall(function() f.timer:Cancel() end) end
  offFades[room.name] = nil
end

local function cancelAllOffFades()
  local names = {}
  for name in pairs(offFades) do names[#names + 1] = name end
  for _, name in ipairs(names) do
    local f = offFades[name]
    if f and f.timer then pcall(function() f.timer:Cancel() end) end
    if f then dbg("off fade cancel", name, "reason all") end
    offFades[name] = nil
  end
end

-- 1.16.17: a fade stopped by presence away finishes at 0. A light still above 0 and not held by hand gets the
-- final 0, so it cannot stall at the floor (Den Lamp stalled at 2% on 2026-11-22/23). A scene hold is a real
-- manual override and still ends the fade with no forced off.
local function finishFadeAtZero(room, f, reason)
  for _, l in ipairs(room.lights) do
    if f.from[l.id] and (f.sent[l.id] or 0) > 0 and not l.overrideUntil and not l.offHold then
      f.sent[l.id] = 0
      dbg("off fade final 0", room.name, tostring(l.id), "cancelled by " .. reason)
      sendLevel(l, 0, OFF_FADE_STEP_MS)
    end
  end
end

local function offFadeStep(room)
  local f = offFades[room.name]
  if not f then return end
  if Properties["Enabled"] ~= "On" then cancelOffFade(room, "disabled") return end
  -- 1.17.11: room occupancy wins over house AWAY: an occupied room's glide to its night level keeps running
  if presenceAway and not (f.floor and room.pr and room.pr.state ~= PR_VACANT) then
    finishFadeAtZero(room, f, "presenceAway")
    cancelOffFade(room, "presenceAway")
    setDlsEvent("OFF_RAMP_DONE", room.name)          -- 1.16.23
    return
  end
  if room.overrideUntil then cancelOffFade(room, "overrideUntil") return end
  f.done = f.done + 1
  local last = f.done >= f.steps
  for _, l in ipairs(room.lights) do
    local from = f.from[l.id]
    if from then
      if l.overrideUntil or l.offHold then
        f.from[l.id] = nil                    -- a hand on the dimmer, or a hand-off, takes the light out
        dbg("off fade light held, left out", room.name, tostring(l.id), "step", tostring(f.done))
      else
        local fl = f.floor or 0                 -- 1.17.3: a glide stops at its floor (nightLevel), not 0
        local lvl = fl
        if not last then lvl = math.floor(fl + (from - fl) * (1 - f.done / f.steps) + 0.5) end
        if f.sent[l.id] ~= lvl then
          f.sent[l.id] = lvl
          if last then
            dbg("off fade final", tostring(fl), room.name, tostring(l.id))
          else
            dbg("off fade step", room.name, tostring(l.id), "level", tostring(lvl), "step", tostring(f.done), "of", tostring(f.steps))
          end
          sendLevel(l, lvl, OFF_FADE_STEP_MS)
        end
      end
    end
  end
  if last then
    cancelOffFade(room, "done")
    if not f.floor then setDlsEvent("OFF_RAMP_DONE", room.name) end   -- 1.16.23; a 1.17.3 glide is not an off
  end
end

-- Returns true only when a fade is actually running. A light that is already off is never seeded from
-- lastLevel: after a hand-off, lastLevel still carries the old level while the bulb is dark, and seeding
-- from it would turn the room back on at the off edge and dim it for half an hour.
-- 1.17.3: floor (optional, > 0) makes it a glide down to that level instead of an off; lights already at or
-- under the floor are left out.
local function startOffFade(room, sec, floor)
  cancelOffFade(room, "restart")
  if floor and floor <= 0 then floor = nil end
  local f = { steps = math.max(1, math.ceil(sec / (OFF_FADE_STEP_MS / 1000))), done = 0, from = {}, sent = {}, timer = nil, floor = floor,
    endAt = os.time() + math.ceil(sec) }
  for _, l in ipairs(room.lights) do
    if not l.overrideUntil and not l.offHold then
      local lvl = curLevel(l)
      if lvl > (floor or 0) + 0.5 then f.from[l.id] = lvl end
    end
  end
  if next(f.from) == nil then persistOffFade(room, nil) return false end
  offFades[room.name] = f
  persistOffFade(room, f)                            -- 1.17.10
  f.timer = C4:SetTimer(OFF_FADE_STEP_MS, function(t)
    if offFades[room.name] ~= f then pcall(function() t:Cancel() end) return end
    local ok, err = pcall(offFadeStep, room)
    if not ok then
      dbg("off fade step error", room.name, tostring(err))
      setDlsError("off fade step " .. tostring(room.name) .. ": " .. tostring(err))   -- 1.16.23
    end
  end, true)
  offFadeStep(room)                                  -- first step now, not a minute later
  return true
end

-- 1.17.14: wake ramp. Started once per wake window (room.wakeDay). Lutron lights: one Fade Dimmer for the
-- whole ramp. LIFX lights: every WAKE_STEP_MS the level due one step ahead goes out with a fade of one step,
-- so the bulb glides continuously. A hand on a light (overrideUntil) takes it out of the ramp.
WAKE_STEP_MS = 30000
local wakeFades = {}                -- room.name -> { startAt, sec, from = {id -> level}, to = {id -> level}, timer }

function wakeLevel(l, wl)
  local v = clamp(wl * l.scale, 1, 100)
  if l.max_level then v = clamp(math.min(v, l.max_level), 1, 100) end   -- 1.17.11: N2, per-light cap
  return v
end

function wakeFadeRunning(room) return wakeFades[room.name] ~= nil end

function cancelWakeFade(room, reason)
  local f = wakeFades[room.name]
  if not f then return end
  if f.timer then pcall(function() f.timer:Cancel() end) end
  wakeFades[room.name] = nil
  dbg("wake fade cancel", room.name, "reason " .. tostring(reason))
end

local function wakeFadeStep(room)
  local f = wakeFades[room.name]
  if not f then return end
  local p = clamp((os.time() - f.startAt + WAKE_STEP_MS / 1000) / f.sec, 0, 1)
  for _, l in ipairs(room.lights) do
    local from, to = f.from[l.id], f.to[l.id]
    if from then
      if l.overrideUntil or l.offHold then
        f.from[l.id] = nil
        dbg("wake fade light held, left out", room.name, tostring(l.id))
      else
        local v = math.max(1, from + (to - from) * p)
        if not l.lastLevel or math.abs(v - l.lastLevel) >= 0.5 or p >= 1 then
          dbg("wake ramp step", room.name, tostring(l.id), "level " .. string.format("%.1f", v))
          sendLevel(l, v, WAKE_STEP_MS)
        end
      end
    end
  end
  if p >= 1 or next(f.from) == nil then cancelWakeFade(room, "done") end
end

function startWakeFade(room, wl, sec)
  cancelWakeFade(room, "restart")
  sec = math.max(60, math.floor(sec))
  local f = { startAt = os.time(), sec = sec, from = {}, to = {}, timer = nil }
  for _, l in ipairs(room.lights) do
    if not l.overrideUntil and not l.offHold then
      local to = wakeLevel(l, wl)
      if l.kind == "lutron" then
        dbg("wake fade lutron", room.name, tostring(l.id), "to " .. tostring(to), "over " .. tostring(sec) .. " s")
        sendLutronFade(l, to, sec)
      elseif curLevel(l) < to then
        f.from[l.id], f.to[l.id] = curLevel(l), to
      end
    end
  end
  dbg("wake fade start", room.name, "level " .. tostring(wl), "over " .. tostring(sec) .. " s")
  if next(f.from) == nil then return end
  wakeFades[room.name] = f
  f.timer = C4:SetTimer(WAKE_STEP_MS, function(t)
    if wakeFades[room.name] ~= f then pcall(function() t:Cancel() end) return end
    local ok, err = pcall(wakeFadeStep, room)
    if not ok then dbg("wake fade step error", room.name, tostring(err)) end
  end, true)
  wakeFadeStep(room)
end

-- 1.17.0: morning window latch. The window opens inside [start, stop) when the morning lux reads below its target
-- and the gating room (presence_room key, else the room's own presence) is OCCUPIED. It closes at stop, when the
-- presence_room goes vacant, or when the lux sits at off_factor x target with the loop already at min_level (daylight
-- has taken over; no re-latch that day). With Presence Lighting off, presence does not gate.
morningTick = function(room, now, minNow, lat, lon)   -- 1.17.11: forward-declared (prEvalWindowNow)
  local m = room.morning
  if not m then return false end
  local today = os.date("%Y%m%d", now)
  if room.morningDay ~= today then room.morningDay, room.morningDone = today, nil end
  local s = resolveTimeSpec(m.start, now, lat, lon)
  local e = resolveTimeSpec(m.stop, now, lat, lon)
  local inRange = s ~= nil and e ~= nil and minNow >= s and minNow < e
  local occOk, gated = true, false
  if presenceOn() then
    local pr = room.pr
    if m.presence_room then
      pr = nil
      for _, r2 in ipairs(rooms) do
        if r2.key and r2.key:lower() == m.presence_room:lower() then pr = r2.pr break end
      end
      gated = true                                   -- 1.17.11: an unknown presence_room gates as vacant (warned at load)
      if not pr then occOk = false end
    end
    if pr then occOk = (pr.state ~= PR_VACANT) end   -- 1.17.10: FADING / HOLD are not vacant
  end
  local lux = tonumber(C4:GetDeviceVariable(m.dev, m.var))
  if room.morningOn then
    local why
    if not inRange then why = "window end"
    elseif gated and not occOk then why = "presence room vacant"
    elseif lux and lux >= m.target * m.off_factor and (room.luxLevel or 0) <= room.min_level + 0.5 then
      why = "daylight"; room.morningDone = true
    end
    if why then
      room.morningOn, room.luxLevel = nil, nil
      LuxHandBack(room, now, "morning end")          -- 1.17.7: evening loop starts from the lit level
      dbg("morning off", room.name, why, "lux " .. tostring(lux))
    end
  elseif inRange and not room.morningDone and lux and lux < m.target and occOk then
    room.morningOn, room.luxLevel = true, m.start_level
    dbg("morning on", room.name, "lux " .. tostring(lux), "target " .. tostring(m.target))
  end
  return room.morningOn == true
end

-- 1.16.22: true once the room's scheduled off time is reached. Clock only: a daylight room's trigger flag is
-- not used, because an Off scene resets it and a scene hold stops it from updating.
local function pastOffTime(room, now, minNow, lat, lon, noon)
  if room.morningOn then return false end          -- 1.17.0: the morning window is an on window
  local spec = room.off or (room.on_daylight and "23:00") or nil
  if not spec then return false end
  local offMin = offMinFor(spec, now, lat, lon)
  if offMin == nil then return false end
  if room.on_daylight then
    if offMin < noon then return minNow >= offMin and minNow < noon end
    return minNow >= offMin or minNow < noon
  end
  local onMin = resolveTimeSpec(room.on, now, lat, lon)
  if onMin == nil then return false end
  local inW
  if onMin <= offMin then inW = (minNow >= onMin and minNow < offMin)
  else inW = (minNow >= onMin or minNow < offMin) end
  return not inW
end

-- 1.17.5: the evening daylight trigger for an on_daylight room. It fires when the modeled daylight index drops
-- below on_daylight (as before), or when the room's own lux sensor reads below the current lux target on two
-- samples in a row (a dark overcast afternoon the model does not see). Samples closer than 60 s apart (extra
-- Update calls from events) do not count as a new sample. Returns true when it fired on this call.
local LUX_TRIGGER_SAMPLES = 2
local LUX_TRIGGER_GAP_SEC = 60
MODEL_TRIGGER_MAX_EL = 10         -- 1.17.11: the modeled-daylight fallback trigger needs the sun below this (degrees)
MODEL_TRIGGER_NIGHT_EL = -6       -- 1.17.11: past civil dusk a lux room triggers even if its lux never read "dark"

-- 1.17.11 (D11): is the room's lux sensor fresh? A reading that is a number and changed within LUX_STALE_SEC.
-- Shares room.luxRaw / luxRawAt with the lux loop (ComputeRoomTarget), so both see the same staleness.
local function luxFresh(room, now)
  if not (room.lux and room.lux.dev) then return false end
  local raw = C4:GetDeviceVariable(room.lux.dev, room.lux.var)
  if tonumber(raw) == nil then return false end
  if raw ~= room.luxRaw then room.luxRaw, room.luxRawAt = raw, now end
  return not (room.luxRawAt ~= nil and now - room.luxRawAt > LUX_STALE_SEC)
end

-- 1.17.11 (D11): rooms follow lux. A room with a fresh lux sensor triggers on lux only; the modeled daylight
-- index is a fallback for a room with no lux sensor or a stale one, and then also needs the sun below
-- MODEL_TRIGGER_MAX_EL (a fully overcast winter noon has D ~0.19 < 0.3). A room with no lux sensor of its own
-- follows the house first: it triggers once any lux-equipped on_daylight room has triggered today, and uses the
-- elevation-gated model only when there is no such room or all their lux is stale. nested = called for another
-- room's follow check (no further recursion).
evalDaylightTrigger = function(room, now, minNow, noon, lat, lon, nested)   -- 1.17.11: forward-declared
  if not room.on_daylight or room.dayTriggered or minNow < noon then
    room.luxDarkCount, room.luxDarkAt = nil, nil
    return false
  end
  local el = SunPositionCached(now, lat, lon)
  local D = clearDaylight(el) * cloudTransmittance(cloudNow())
  local why
  local modelDark = D < room.on_daylight and el < MODEL_TRIGGER_MAX_EL
  local hasLux = room.lux and room.lux.dev
  if not hasLux then
    -- follow the house: any lux-equipped on_daylight room that has triggered today
    local luxRooms, freshRooms, leader = 0, 0, nil
    for _, r2 in ipairs(rooms) do
      if r2 ~= room and r2.on_daylight and r2.lux and r2.lux.dev then
        luxRooms = luxRooms + 1
        if not nested then evalDaylightTrigger(r2, now, minNow, noon, lat, lon, true) end
        if luxFresh(r2, now) then freshRooms = freshRooms + 1 end
        if r2.dayTriggered and not leader then leader = r2 end
      end
    end
    if leader then
      why = "follows lux room " .. tostring(leader.name)
    elseif (luxRooms == 0 or freshRooms == 0) and modelDark then
      why = string.format("model D=%.2f < %.2f, el %.1f (%s)", D, room.on_daylight, el,
        luxRooms == 0 and "no lux room" or "lux rooms stale")
    end
  elseif not luxFresh(room, now) then
    room.luxDarkCount, room.luxDarkAt = nil, nil
    if modelDark then why = string.format("model D=%.2f < %.2f, el %.1f (lux stale)", D, room.on_daylight, el) end
  elseif el < MODEL_TRIGGER_NIGHT_EL then
    -- safety net: a fresh sensor whose night floor sits above lux.on_below (light spill) would never trigger
    why = string.format("night safety net, el %.1f (lux fresh, never under on_below)", el)
  else
    local isDark, lux, tgt = LuxDark(room, D)                  -- 1.17.10: lux.on_below, and only while D < 0.6
    if isDark then
      if not room.luxDarkAt or now - room.luxDarkAt >= LUX_TRIGGER_GAP_SEC then
        room.luxDarkCount = (room.luxDarkCount or 0) + 1
        room.luxDarkAt = now
        dbg("daylight trigger lux sample", room.name, string.format("lux=%.2f < target %.2f", lux, tgt),
          "count " .. tostring(room.luxDarkCount), string.format("D=%.2f", D))
      end
      if room.luxDarkCount >= LUX_TRIGGER_SAMPLES then
        why = string.format("lux=%.2f < target %.2f (x%d), D=%.2f", lux, tgt, room.luxDarkCount, D)
      end
    else
      room.luxDarkCount, room.luxDarkAt = nil, nil          -- a bright sample (or no reading) resets the count
    end
  end
  if not why then return false end
  room.dayTriggered = true
  room.luxDarkCount, room.luxDarkAt = nil, nil
  if type(PersistData) == "table" then                       -- 1.11.4: the trigger survives a restart or Rooms JSON save
    if type(PersistData.daylightFired) ~= "table" then PersistData.daylightFired = {} end
    PersistData.daylightFired[room.name] = os.date("%Y%m%d", now)
  end
  dbg("daylight trigger", room.name, why)
  return true
end

-- reset each morning; 1.11.3: an on_daylight room whose off time is after midnight keeps its trigger until that time.
-- 1.17.10: runs before the Enabled-Off and Away returns in Update, so a trigger from yesterday cannot survive a
-- night Away or disabled (it used to light the room at noon the next day).
local function resetDaylightTriggers(now, minNow, noon, lat, lon)
  if minNow >= noon - 60 then return end
  for _, room in ipairs(rooms) do
    local keepWrap = false
    if room.on_daylight and room.off then
      local o = offMinFor(room.off, now, lat, lon)
      keepWrap = o ~= nil and o < noon and minNow < o
    end
    if not keepWrap then room.dayTriggered = false end
  end
end

-- Scheduled on window by the clock and the daylight trigger flag (no morning window, no days filter).
-- false for a room with no schedule.
local function schedInWindow(room, now, minNow, noon, lat, lon)
  local onMin = resolveTimeSpec(room.on, now, lat, lon)
  local offMin = offMinFor(room.off or (room.on_daylight and "23:00") or nil, now, lat, lon)
  if room.on_daylight then
    if offMin ~= nil and offMin < noon then return room.dayTriggered == true and (minNow >= noon or minNow < offMin) end
    return room.dayTriggered == true and offMin ~= nil and minNow < offMin
  elseif onMin ~= nil and offMin ~= nil then
    if onMin <= offMin then return minNow >= onMin and minNow < offMin end
    return minNow >= onMin or minNow < offMin
  end
  return false
end

-- 1.17.11 (B1): the on-window state survives a reload (PersistData.wasInWindow[room] = time of the last pass that
-- was in the window), so a reload across the off time still sees the off edge on its first pass. A reload deep in
-- the off window restores false (no off sent). An entry older than WIN_PERSIST_MAX_SEC is not restored.
WIN_PERSIST_MAX_SEC = 30 * 60     -- a reload takes seconds; an older entry means the driver was not running
local function persistWin(room, now)
  if type(PersistData) ~= "table" then return end
  if type(PersistData.wasInWindow) ~= "table" then PersistData.wasInWindow = {} end
  PersistData.wasInWindow[room.name] = (room.wasInWindow == true) and now or nil
end

function Update()
  local lat = tonumber(Properties["Latitude"])
  local lon = tonumber(Properties["Longitude"])
  local now = os.time()
  local d = os.date("*t", now)
  local minNow = d.hour * 60 + d.min
  local rise, set, noon
  if lat and lon then
    rise, set = dayEvents(now, lat, lon)
    noon = (rise and set) and math.floor((rise + set) / 2) or 720
    resetDaylightTriggers(now, minNow, noon, lat, lon)                   -- 1.17.10: before every early return
  end
  if Properties["Enabled"] ~= "On" then setStatus("Disabled") return end
  if not (lat and lon) then setStatus("Bad lat/lon") return end

  local rampMs = (tonumber(Properties["Ramp Time (sec)"]) or 90) * 1000
  local n, held = 0, 0

  if presenceAway then
    local cctAway = tonumber(Properties["Mixed Room CCT (K)"]) or 2700
    for _, room in ipairs(rooms) do
      local cfg = room.away
      local active = false
      if cfg then
        local onMin = resolveTimeSpec(room.on or "sunset-30", now, lat, lon)
        local offMin = offMinFor(cfg.off or room.off or "22:30", now, lat, lon)
        if onMin and offMin then
          if onMin <= offMin then active = (minNow >= onMin and minNow < offMin)
          else active = (minNow >= onMin or minNow < offMin) end
        end
      end
      if not (room.pr and room.pr.state ~= PR_VACANT) then       -- occupied presence rooms are driven below
      for _, l in ipairs(room.lights) do
        local target = (active and cfg and l.id == tonumber(cfg.light)) and clamp(tonumber(cfg.level) or 30, 1, 100) or 0
        if l.overrideUntil then
          -- 1.17.10: a hand / keypad change while Away is held, not undone every pass
        elseif l.lastLevel == nil or math.abs(l.lastLevel - target) >= 1 then
          sendLevel(l, target, rampMs)
          if target > 0 and l.kind == "lifx" then sendCCT(l, cctAway, rampMs) end
        end
        if target > 0 then n = n + 1 end
      end
      end
    end
    -- 1.17.11 (B2): people home without the owner's phone. A presence room that is not VACANT still gets the
    -- daylight trigger, the morning latch and the occupied off-edge glide before presenceDrive picks the level,
    -- and its window edges are tracked (wasInWindow, edge variables) as in the Home path.
    for _, room in ipairs(rooms) do
      local pr = room.pr
      if pr and pr.state ~= PR_VACANT then
        local okR, errR = pcall(function()
          local dayActive = dayOk(room.days, now)
          if dayActive and room.on_daylight then evalDaylightTrigger(room, now, minNow, noon, lat, lon) end
          if dayActive then morningTick(room, now, minNow, lat, lon) end
          local inWindow = prInWindow(room, now, lat, lon)
          local prevWin = room.wasInWindow
          if pr.follow and presenceOn() and pr.state == PR_OCCUPIED and prevWin and not inWindow
             and not pr.levels and room.off_ramp_min and not room.overrideUntil then
            for _, l in ipairs(room.lights) do
              if l.overrideUntil and not l.offHold then l.overrideUntil = nil end   -- held lights join the glide
            end
            saveHolds()
            if startOffFade(room, room.off_ramp_min * 60, pr.nightLevel) then
              dbg("presence off edge while Away, occupied: glide to night level", room.name, tostring(pr.nightLevel))
            end
          end
          room.wasInWindow = inWindow
          persistWin(room, now)                                    -- 1.17.11: B1
          if room.edgeSeen then
            if not prevWin and inWindow then setDlsEvent("LAST_ON_EDGE", room.name, now)
            elseif prevWin and not inWindow then
              setDlsEvent("LAST_OFF_EDGE", room.name, now)
              setDlsEvent("OFF_RAMP_DONE", room.name .. " skipped:presence", now)
            end
          end
          room.edgeSeen = true
          if pr.state == PR_OCCUPIED then presenceDrive(room, now, inWindow, true) end   -- robot / people in an AWAY house
        end)
        if not okR then
          dbg("Update away room failed", room.name, tostring(errR))
          setDlsError("Update " .. tostring(room.name) .. ": " .. tostring(errR))
        end
      end
    end
    runCurtains(now, lat, lon)                 -- 1.11.10: curtains still follow sunset while Away
    setStatus(presenceStatusPrefix() .. string.format("Away | someone's-home lamps: %d | %s", n, os.date("%H:%M", now)))
    return
  end

  local lightsHeld = 0
  for _, room in ipairs(rooms) do
   -- 1.17.11 (B10): one bad room cannot abort the later rooms and the curtains; its error is logged once
   local okRoom, errRoom = pcall(function()
    local prevWin = room.wasInWindow                 -- 1.16.23: edge variables, compared after the branches
    local prevMorning = room.wasMorning              -- 1.17.11 (D12): was the last pass in the morning window?
    local rampHandled, skipWhy = false, nil          -- 1.16.24: did this pass's off edge start a ramp, or why not
    local holdsChanged = false
    local wasAllHeld = room.overrideUntil ~= nil                 -- 1.17.7: loop was not driving any light
    if not wasAllHeld and #room.lights > 0 then
      wasAllHeld = true
      for _, l in ipairs(room.lights) do if not (l.overrideUntil or l.offHold) then wasAllHeld = false break end end
    end
    if room.overrideUntil and now >= room.overrideUntil then
      room.overrideUntil = nil
      holdsChanged = true
      dbg("override expired", room.name)
    end
    for _, l in ipairs(room.lights) do
      if l.overrideUntil and now >= l.overrideUntil then
        l.overrideUntil = nil
        holdsChanged = true
        dbg("light override expired", room.name, tostring(l.id), l.manualOn and "manual on kept" or "")
      end
      if l.overrideUntil then lightsHeld = lightsHeld + 1 end
    end
    if holdsChanged then
      saveHolds()
      if wasAllHeld then LuxHandBack(room, now, "hold expired") end   -- 1.17.7: bumpless hand-back
    end
    -- the daily dayTriggered reset is resetDaylightTriggers (1.17.10, top of Update).
    -- 1.11.6: the scheduled-off latch is cleared at the next on edge, not at midnight, so a light turned on again
    -- after midnight is still put back off
    local dayActive = dayOk(room.days, now)

    -- presence: lights go off once the room is confirmed vacant. A manual hold keeps them on unless
    -- "Vacancy Overrides Manual Hold" is On (scene holds are cleared the same way in that case).
    if presenceOn() and room.occ and room.latchVacant
       and (not room.overrideUntil or Properties["Vacancy Overrides Manual Hold"] == "On") then
      room.overrideUntil = nil
      for _, l in ipairs(room.lights) do
        if Properties["Vacancy Overrides Manual Hold"] == "On" then l.overrideUntil = nil end
        if not l.overrideUntil and curLevel(l) > 0 then sendLevel(l, 0, rampMs) end
      end
      saveHolds()
    end

    -- optional sunrise-based wake ramp (fixed event, off unless enabled)
    local inWake = false
    local w = room.wake
    if w and w.enabled and not (dayOk(w.days or room.days, now) and (not presenceOn() or occupied(room))) and not room.wakeBlockedLogged then room.wakeBlockedLogged = true; dbg("wake blocked", room.name, "days " .. tostring(dayOk(w.days or room.days, now)), "occupied " .. tostring(not presenceOn() or occupied(room))) end
    if w and w.enabled and dayOk(w.days or room.days, now) and (not presenceOn() or occupied(room)) then
      local ws = resolveTimeSpec(w.at, now, lat, lon)
      local we = resolveTimeSpec(w.stop, now, lat, lon)
      if ws and we then
        inWake = (minNow >= ws and minNow < we)
        if inWake and not room.wasInWake then dbg("wake window start", room.name, "hold " .. tostring(room.overrideUntil ~= nil), "ws " .. tostring(ws), "we " .. tostring(we)) end
        if inWake then cancelOffFade(room) end      -- 1.16.13: never step an off down under a wake ramp
        if inWake and not room.overrideUntil then
          -- 1.17.14: one smooth ramp per wake, started once. Lutron dimmers get one Fade Dimmer for the whole
          -- ramp (the processor runs it, like Lutron's own wake). LIFX bulbs step every WAKE_STEP_MS with a fade
          -- of one step (a long RAMP_TO_LEVEL is not honoured by LIFX here). After the ramp the level is held.
          local rampLen = math.max(1, tonumber(w.ramp_min) or 30)
          local wl = tonumber(w.level) or 40
          local endMin = ws + rampLen
          local today = os.date("%Y%m%d", now)
          if room.wakeDay ~= today and minNow < endMin then
            room.wakeDay = today
            startWakeFade(room, wl, math.max(60, (endMin - minNow) * 60))
          elseif not wakeFadeRunning(room) then
            for _, l in ipairs(room.lights) do       -- after the ramp (or a reload past it): hold the wake level
              if not l.overrideUntil then
                local v = wakeLevel(l, wl)
                if not l.lastLevel or math.abs(v - l.lastLevel) >= 1 then dbg("wake hold", room.name, l.id, "level " .. tostring(v)); sendLevel(l, v, rampMs) end
              end
            end
          end
          n = n + #room.lights
        elseif (not inWake) and room.wasInWake and not room.overrideUntil then
          cancelWakeFade(room, "window end")
          for _, l in ipairs(room.lights) do if not l.overrideUntil then sendLevel(l, 0, rampMs) end end
          dbg("wake window ended", room.name)
        end
        if inWake and room.overrideUntil then cancelWakeFade(room, "room hold") end
      end
    end
    room.wasInWake = inWake
    local inMorning = (not inWake) and dayActive and morningTick(room, now, minNow, lat, lon)   -- 1.17.0

    -- 1.16.22: the scheduled off edge beats every hold set before it. Any hold alive at the edge was set while
    -- the room was in its on window (2026-11-24: a 120 min Den Lamp hold from about 22:00 skipped the 23:30 fade),
    -- so it is cleared here and the off below fades every light that is on. A hand-on after the edge sets a new
    -- hold and is kept (wasInWindow is false by then). Presence-owned and presence FADING/HOLD rooms are left alone.
    local prSkip = room.pr and presenceOn()
      and (room.pr.follow or room.pr.state == PR_FADING or room.pr.state == PR_HOLD)
    -- 1.17.11 (D12): the morning window end is not the evening off edge: it leaves room scene holds and per-light
    -- manual holds alone (a pass whose previous pass was in the morning window and this one is not)
    local morningEnd = prevMorning and not inMorning
    -- under a room hold the hold branch below never sets wasInWindow back to false, so a scene pressed in the
    -- morning window would be cleared by the next pass: the morning end closes the window here instead
    if morningEnd and room.overrideUntil and room.wasInWindow
       and not schedInWindow(room, now, minNow, noon, lat, lon) then
      room.wasInWindow = false
    end
    if room.wasInWindow and not inWake and not prSkip and not morningEnd
       and pastOffTime(room, now, minNow, lat, lon, noon) then
      local cleared = false
      for _, l in ipairs(room.lights) do
        if l.manualOn then l.manualOn = nil cleared = true end   -- 1.17.10: yesterday's hand-on is not today's
      end
      if room.overrideUntil then      -- an Off hold too: the scheduled off then takes ignore_room_off lights
        dbg("off edge clears room hold", room.name)
        room.overrideUntil = nil
        room.holdKind, room.offHoldOut = nil, nil                -- 1.17.11: N4, the kind goes with the hold
        cleared = true
      end
      for _, l in ipairs(room.lights) do
        if l.overrideUntil then
          dbg("off edge clears light hold", room.name, tostring(l.id))
          l.overrideUntil = nil
          cleared = true
        end
      end
      if cleared then saveHolds() end
    end

    -- 1.17.10: an Off scene holds until the next window start (morning window or the dusk / on edge), and in a
    -- presence room also until the room goes vacant (prStartFade clears it). Replaces the 1.17.5 noon hold and
    -- the "offTrig" kind. The window is evaluated under the hold (the daylight trigger too); once the room has
    -- been out of its window, the next pass inside it ends the hold so the schedule / presence take over on
    -- this same pass. wasInWindow follows the window under the hold, so that pass is a real on edge.
    if room.overrideUntil and room.holdKind == "off" then
      local inW = false
      if dayActive and not inWake then
        if room.on_daylight then evalDaylightTrigger(room, now, minNow, noon, lat, lon) end
        inW = schedInWindow(room, now, minNow, noon, lat, lon) or inMorning
      end
      if not inW then
        if not room.offHoldOut then room.offHoldOut = true saveHolds() end
        room.wasInWindow = false
      elseif room.offHoldOut then
        room.overrideUntil, room.holdKind, room.offHoldOut = nil, nil, nil
        saveHolds()
        dbg("window start releases Off hold", room.name, inMorning and "morning" or "on edge")
      else
        room.wasInWindow = true
      end
    end

    if room.overrideUntil then
      held = held + 1
      if room.holdKind ~= "off" and not inWake and dayActive and not room.wasInWindow then
        -- scene hold: remember the on window opened under it, so the off edge after it still runs
        if schedInWindow(room, now, minNow, noon, lat, lon) or inMorning then room.wasInWindow = true end
      end
    elseif not inWake then
      local onMin  = resolveTimeSpec(room.on, now, lat, lon)
      local offSpec = room.off or (room.on_daylight and "23:00") or nil
      local offMin = offMinFor(offSpec, now, lat, lon)
      local scheduled = (onMin ~= nil and offMin ~= nil) or (room.on_daylight ~= nil and offMin ~= nil)
      local inWindow = true
      if room.on_daylight then
        evalDaylightTrigger(room, now, minNow, noon, lat, lon)      -- 1.17.5: model or room lux sensor
        if offMin ~= nil and offMin < noon then   -- 1.11.3: off time after midnight: open from the trigger to midnight, then to off
          inWindow = room.dayTriggered and (minNow >= noon or minNow < offMin)
        else
          inWindow = room.dayTriggered and offMin ~= nil and minNow < offMin
        end
      elseif scheduled then
        if onMin <= offMin then inWindow = (minNow >= onMin and minNow < offMin)
        else inWindow = (minNow >= onMin or minNow < offMin) end
      end
      if not dayActive then inWindow = false end
      if inMorning then inWindow, scheduled = true, true end      -- 1.17.0: morning window

      -- presence rooms (1.11.0): a follow room is driven by its presence state only; a non-follow room keeps the
      -- schedule except while VACANT, FADING or HOLD
      local prOwns = room.pr and room.pr.follow and presenceOn()
      local prBlocks = room.pr and not room.pr.follow and Properties["Presence Lighting"] == "On"
        and (room.pr.state == PR_FADING or room.pr.state == PR_HOLD)   -- 1.16.6: Off releases HOLD rooms too
      local prVacant = room.pr and not room.pr.follow and Properties["Presence Lighting"] == "On"
        and room.pr.state == PR_VACANT                                -- 1.16.15: stay dark in-window, still run scheduled off
      if prOwns then
        -- 1.17.3: occupied at the off edge: glide down to nightLevel over off_ramp_min (stepped), not a 2 s drop.
        -- Fixed-level rooms ("levels") keep their walk-in level. presenceDrive stays out while the glide runs.
        -- 1.17.10: a hand-off / Off HOLD ends at the next on edge (dusk trigger or on time) too, not only on
        -- vacancy: clear the off holds and go by occupancy (OCCUPIED lights the room below, else VACANT).
        if room.edgeSeen and scheduled and inWindow and not prevWin then
          local had = room.pr.state == PR_HOLD
          for _, l in ipairs(room.lights) do if l.offHold then l.offHold = nil had = true end end
          if had then
            if room.pr.state == PR_HOLD then
              room.pr.offAt = nil
              if room.pr.occIn then room.pr.state = PR_OCCUPIED
              else room.pr.state = PR_VACANT fire("Room Vacant", room.name) end
            end
            dbg("on edge ends hand-off hold", room.name, tostring(room.pr.state))
            prSave()
          end
        end
        if room.pr.state == PR_OCCUPIED and scheduled and room.wasInWindow and not inWindow
           and not room.pr.levels and room.off_ramp_min and not room.overrideUntil then
          -- 1.17.10: lights held by a manual / Lutron-scene level join the glide (the hold lasts until vacant)
          local freed = false
          for _, l in ipairs(room.lights) do
            if l.overrideUntil and not l.offHold then l.overrideUntil = nil freed = true end
          end
          if freed then saveHolds() dbg("off edge: held lights join the glide", room.name) end
          if startOffFade(room, room.off_ramp_min * 60, room.pr.nightLevel) then
            dbg("presence off edge, occupied: glide to night level", room.name, tostring(room.pr.nightLevel),
              "over " .. tostring(room.off_ramp_min) .. " min")
          end
        end
        if room.pr.state == PR_OCCUPIED then presenceDrive(room, now, inWindow, true) end   -- 1.17.5: schedule pass, gentle turn-on
        room.wasInWindow = inWindow
        skipWhy = "presence"                                       -- 1.16.24
      elseif prBlocks then
        room.wasInWindow = inWindow
        skipWhy = string.lower(tostring(room.pr.state))            -- 1.16.24: fading / hold
      else
      skipWhy = scheduled and "other" or "unscheduled"             -- 1.16.24
      -- 1.11.6: a reload no longer sends an immediate off. Composer imports and project refreshes restart the
      -- driver; the old first-tick rule turned the room off even when the user had just turned a light on by
      -- hand. A pending off now comes only from a real on-window -> off-window edge.
      if scheduled and not inWindow and room.wasInWindow then
        local offMs = room.off_ramp_min and (room.off_ramp_min * 60000) or rampMs
        local started
        rampHandled = true                                         -- 1.16.24
        if offMs > OFF_FADE_STEP_MS * 2 then
          started = startOffFade(room, math.ceil(offMs / 1000))    -- 1.16.13: stepped, see the block above Update()
          if not started then setDlsEvent("OFF_RAMP_DONE", room.name, now) end   -- 1.16.23: nothing lit
        else
          for _, l in ipairs(room.lights) do
            if not l.overrideUntil and not l.offHold then sendLevel(l, 0, offMs) end
          end
          started = true
          setDlsEvent("OFF_RAMP_DONE", room.name, now)               -- 1.16.23: short ramp, marked at the edge
        end
        setOffEnforce(room, true)                                  -- 1.17.10: persisted
        -- only hold off enforcement (and 'follow') back while a fade is really running
        if started then room.offFadeUntil = now + math.ceil(offMs / 1000) + 30 end
        dbg("scheduled off", room.name, "fade min", tostring(offMs / 60000))
      end
      if inWindow then cancelOffFade(room) end                   -- 1.16.13: a new on window ends any off fade
      if inWindow and not room.wasInWindow and not room.pr then      -- 1.11.3: the on edge clears manual-off holds
        for _, l in ipairs(room.lights) do l.offHold = nil end
      end
      room.wasInWindow = inWindow
      if inWindow then
        if room.offEnforce then setOffEnforce(room, nil) end
        local hadManual = false
        for _, l in ipairs(room.lights) do                       -- 1.17.10: the on window ends a hand-on after the off
          if l.manualOn then l.manualOn = nil hadManual = true end
        end
        if hadManual then saveHolds() end
      end

      -- 1.11.2 settle check: once an off ramp has finished, a light that sits well above 0 was turned on by hand
      -- (feedback during the ramp can be swallowed as our own), so hold it instead of letting enforcement undo it
      for _, l in ipairs(room.lights) do
        if l.rampTo == 0 and l.rampEnd and now > l.rampEnd + 3 and not l.settled and not l.overrideUntil then
          l.settled = true
          local cur = curLevel(l)
          -- 1.11.8: a light stuck at the level the fade started from is a dropped off, not a manual on. A level
          -- away from that start is a hand on the dimmer.
          if cur > OWN_BAND and math.abs(cur - (l.rampFrom or 0)) > OWN_BAND then
            l.overrideUntil = now + (tonumber(Properties["Override Hold (min)"]) or 120) * 60
            if room.offEnforce then l.manualOn = true end          -- 1.17.10: kept on past the hold
            saveHolds()
            dbg("light on after off ramp, holding", room.name, tostring(l.id))
          end
        end
      end

      -- off enforcement: lights whose hold expired (or whose off was dropped) are re-sent off,
      -- at most once per 5 min per light, while the room is still off-window.
      -- 1.11.6/1.11.8: hold a light that is clearly above where DLS's off ramp started (a missed manual-on
      -- event); keep retrying a light that is merely stuck at or below the old level.
      if room.offEnforce and not room.pr and not (room.offFadeUntil and now < room.offFadeUntil) then
        for _, l in ipairs(room.lights) do
          local cur = curLevel(l)
          -- 1.17.10: a lamp turned on by hand after the off (l.manualOn) stays on until someone turns it off or the
          -- next on window opens; enforcement never sends it 0 when its 120 min hold runs out
          if not l.overrideUntil and not l.manualOn and cur > 0
             and (not l.lastEnforce or now - l.lastEnforce >= 300) then
            if l.rampTo == 0 and math.abs(cur - (l.rampFrom or 0)) > OWN_BAND
               and not (l.rampEnd and now <= l.rampEnd + 60) then
              l.overrideUntil = now + (tonumber(Properties["Override Hold (min)"]) or 120) * 60
              l.manualOn = true
              saveHolds()
              dbg("light on after DLS off, holding", room.name, tostring(l.id))
            else
              l.lastEnforce = now
              sendLevel(l, 0, rampMs)
              dbg("enforce off", room.name, tostring(l.id))
            end
          end
        end
      end

      if inWindow and occupied(room) and not prVacant then
        if not prevWin and not inMorning and not anyOn(room) then room.luxSeed = true end   -- 1.17.5: on edge from all-off
        local level, cct = ComputeRoomTarget(room, now, lat, lon)
        for _, l in ipairs(room.lights) do
          local lv = level
          if l.windows or l.window_gain or l.facing_deg or l.max_level then lv = ComputeRoomTarget(room, now, lat, lon, l) end
          local v = clamp(lv * l.scale, 0, 100)
          local isOn = curLevel(l) > 0
          if (scheduled or isOn) and not l.overrideUntil and not l.offHold then       -- follow mode only touches lights that are already on
            if v > 0 then
              if not l.lastLevel or math.abs(v - l.lastLevel) >= 2 or not isOn then
                sendLevel(l, v, rampMs)
              end
              if l.kind == "lifx" and cct and (not l.lastCCT or math.abs(cct - l.lastCCT) >= 50) then
                sendCCT(l, cct, rampMs)
              end
            elseif isOn then                       -- 1.11.10: a 0 target (min_level 0) turns the light fully off, once
              sendLevel(l, 0, rampMs)
            end
            n = n + 1
          end
        end
        noteLuxConverged(room, now)                                  -- 1.17.5
      elseif room.follow and not inWindow and dayActive and not (room.offFadeUntil and now < room.offFadeUntil)
             and not room.offEnforce                                  -- 1.17.10: off enforcement owns the room
             and not prVacant and (not presenceOn() or occupied(room)) then
        -- outside the on/off schedule: only track daylight for lights that are already on
        local level, cct = ComputeRoomTarget(room, now, lat, lon)
        for _, l in ipairs(room.lights) do
          if curLevel(l) > 0 and not l.overrideUntil then
            local lv = level
            if l.windows or l.window_gain or l.facing_deg or l.max_level then lv = ComputeRoomTarget(room, now, lat, lon, l) end
            local v = clamp(lv * l.scale, 0, 100)
            if v <= 0 then
              sendLevel(l, 0, rampMs)            -- 1.11.10: min_level 0 can take it fully dark in daylight
            elseif not l.lastLevel or math.abs(v - l.lastLevel) >= 3 then
              sendLevel(l, v, rampMs)
            end
            if v > 0 and l.kind == "lifx" and cct and (not l.lastCCT or math.abs(cct - l.lastCCT) >= 50) then
              sendCCT(l, cct, rampMs)
            end
            n = n + 1
          end
        end
      end
      end
    end
    -- 1.16.23: schedule edges for the outcome-check variables. 1.16.24: the first pass after a load only sets
    -- edgeSeen, so a reload is never an edge; after that nil counts as off-window (a daylight room loaded after
    -- noon-60 keeps wasInWindow nil until it triggers). wasInWindow itself is not touched (lighting reads it).
    if room.edgeSeen then
      if not prevWin and room.wasInWindow == true then
        setDlsEvent("LAST_ON_EDGE", room.name, now)
      elseif prevWin == true and not room.wasInWindow then
        setDlsEvent("LAST_OFF_EDGE", room.name, now)
        if not rampHandled then                      -- 1.16.24: tell a skipped ramp from a missed one
          setDlsEvent("OFF_RAMP_DONE", room.name .. " skipped:" .. (skipWhy or "other"), now)
        end
      end
    end
    room.edgeSeen = true
    room.wasMorning = inMorning or nil               -- 1.17.11: D12
    persistWin(room, now)                            -- 1.17.11: B1
   end)
   if okRoom then
     room.updErr = nil
   elseif room.updErr ~= tostring(errRoom) then      -- 1.17.11: once per room and message, not every pass
     room.updErr = tostring(errRoom)
     print("[DLS] Update room " .. tostring(room.name) .. " failed: " .. room.updErr)
     dbg("Update room failed", room.name, room.updErr)
     setDlsError("Update " .. tostring(room.name) .. ": " .. room.updErr)
   end
  end
  runCurtains(now, lat, lon)
  local cp = cloudNow()
  setStatus(presenceStatusPrefix() .. string.format("OK %s | lights driven: %d | rooms held: %d | lights held: %d | cloud: %s",
    os.date("%H:%M", now), n, held, lightsHeld, cp and (math.floor(cp) .. "%") or "n/a"))
end

---------------------------------------------------------------------------
-- override detection
---------------------------------------------------------------------------
function OnWatchedVariableChanged(idDevice, idVariable, strValue)
  for _, r in ipairs(rooms) do
    if r.occ and r.occ.dev == idDevice and r.occ.var == idVariable then
      if strValue ~= nil then onOccupancy(r, parseOcc(strValue, r)) end
      return
    end
  end
  if idVariable ~= LIGHT_LEVEL_VAR then return end
  local room = lightIndex[idDevice]
  if not room then return end
  local light
  for _, l in ipairs(room.lights) do if l.id == idDevice then light = l end end
  if not light then return end
  local now = os.time()
  local v = tonumber(strValue) or 0
  -- 1.17.10: remote-log line on the room's all-off -> on transition (any source: DLS, hand, scene)
  do
    local lit = v > 0
    if not lit then
      for _, l in ipairs(room.lights) do if l ~= light and curLevel(l) > 0 then lit = true break end end
    end
    if lit and room.litNow == false then remoteLog("dls var LIGHTS_ON " .. isoTime(now) .. " " .. tostring(room.name)) end
    room.litNow = lit
  end
  -- section 7: inside the ignore window, feedback inside the range between start and target is our own ramp
  if light.ignoreUntil and now <= light.ignoreUntil then
    local from, to = light.rampFrom or 0, light.rampTo or 0
    if not room.pr then
      -- 1.11.9 (spec 7.2): own only inside the ramp range; a value outside it is a hand on the dimmer, even
      -- during the window. The old direction-only check missed a manual change above an upward ramp.
      local from, to = light.rampFrom or 0, light.rampTo or 0
      local own = v >= math.min(from, to) - OWN_BAND and v <= math.max(from, to) + OWN_BAND
      -- once the ramp is over (2 s settle) only the target level is ours
      if own and light.rampEnd and now > light.rampEnd + 2 and math.abs(v - to) > OWN_BAND then own = false end
      if own then light.fbLast = v return end
    else
      local own = v >= math.min(from, to) - OWN_BAND and v <= math.max(from, to) + OWN_BAND
      -- once the ramp is over (2 s settle) only the target level is ours
      if own and light.rampEnd and now > light.rampEnd + 2 and math.abs(v - to) > OWN_BAND then own = false end
      -- feedback moving against the ramp direction is a hand on the dimmer
      if own and light.fbLast then
        if to < from and v > light.fbLast + OWN_BAND then own = false end
        if to > from and v < light.fbLast - OWN_BAND then own = false end
      end
      if own then light.fbLast = v return end
    end
  elseif light.lastLevel then
    -- 1.17.11 (B7): DLS's last level was 0 and the ramp ended more than 60 s ago: any level above 0 is a hand-on,
    -- even one at OWN_BAND or less (a hand-on at 5% after the scheduled off was taken as feedback and enforced off)
    local lateOn = light.lastLevel == 0 and v > 0 and now > (light.rampEnd or 0) + 60
    if not lateOn and math.abs(v - light.lastLevel) <= OWN_BAND and not (v == 0 and light.lastLevel > 0) then return end   -- 1.11.3: a manual off is never DLS's own feedback
  else
    local base = light.initLevel or 0
    if math.abs(v - base) <= OWN_BAND and not (v == 0 and base > 0) then return end   -- never ramped: compare to level at load
    light.initLevel = v
  end
  light.pending = nil                              -- 1.16.3: a manual change explains the mismatch
  if room.pr and prRobot.isChange(room, v) then    -- 1.17.15: robot change is not manual (no hold, no manual log)
    return prRobot.onChange(room, light, v, now)
  end
  -- 1.16.22: leave a trace of every change taken as manual (the Den Lamp hold of 2026-11-24 had no known source)
  prop("Last Manual Change", string.format("%s %s: %d%% (DLS last %s) %s", room.name, tostring(light.id), v,
    light.lastLevel and tostring(math.floor(light.lastLevel + 0.5)) or "none", os.date("%m-%d %H:%M:%S", now)))
  dbg("manual change", room.name, tostring(light.id), "level " .. tostring(v), "last " .. tostring(light.lastLevel),
    "rampTo " .. tostring(light.rampTo), "ignoreUntil " .. tostring(light.ignoreUntil))
  if room.pr then return prManual(room, light, v, now) end
  -- 1.11.3: a manual off inside the on-window stays off until the next on edge, not just until the hold expires
  if v == 0 and room.wasInWindow then light.offHold = true
  elseif v > 0 then light.offHold = nil end
  -- 1.17.10: a hand-on after the scheduled off stays on until a manual off or the next on window
  if v == 0 then light.manualOn = nil elseif room.offEnforce then light.manualOn = true end
  -- 1.17.11 (B6): remember the hand level (prManual does the same), so hold expiry compares the schedule target
  -- with what the lamp shows, and a later hand-off is not mistaken for DLS's own feedback
  light.lastLevel = v
  local holdSec = (tonumber(Properties["Override Hold (min)"]) or 120) * 60
  light.overrideUntil = math.max(light.overrideUntil or 0, now + holdSec)   -- per light; never shorten a hold
  saveHolds()
  dbg("manual change detected, holding light", tostring(light.id), room.name, "for min", tostring(holdSec / 60))
end

---------------------------------------------------------------------------
-- cloud cover (Open-Meteo, no API key)
---------------------------------------------------------------------------
local function pollCloud()
  if Properties["Cloud Cover Source"] ~= "Open-Meteo (internet)" then cloudPct = nil return end
  local url = string.format(
    "https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s&current=cloud_cover&timezone=auto",
    Properties["Latitude"], Properties["Longitude"])
  cloudTicket = C4:urlGet(url)
end

function ReceivedAsync(ticketId, strData, responseCode, tHeaders, strError)
  if ticketId ~= cloudTicket then return end
  cloudTicket = nil
  if strError or tonumber(responseCode) ~= 200 then
    dbg("cloud fetch failed", tostring(strError), tostring(responseCode))
    return                                  -- keep last known value
  end
  local ok, data = pcall(function() return C4:JsonDecode(strData, false) end)
  if ok and type(data) == "table" and data.current and data.current.cloud_cover then
    local pct = tonumber(data.current.cloud_cover)
    if pct then
      cloudPct = pct
      cloudStamp = os.time()
      dbg("cloud cover", tostring(cloudPct))
    else
      dbg("cloud cover not numeric, keeping last value", tostring(data.current.cloud_cover))
    end
  end
end

---------------------------------------------------------------------------
-- config
---------------------------------------------------------------------------
local function parseWindows(list)
  if type(list) ~= "table" then return nil end
  local out = {}
  for _, w in ipairs(list) do
    out[#out + 1] = { facing = tonumber(w.facing), gain = clamp(tonumber(w.gain) or 0.3, 0, 1) }
  end
  if #out == 0 then return nil end
  return out
end

local function loadRooms(closeGate)
  cancelAllOffFades()                     -- 1.16.13: a step timer must not outlive the room tables it steps
  for _, r in ipairs(rooms) do
    if r.vacancyTimer then r.vacancyTimer:Cancel() r.vacancyTimer = nil end
    for _, l in ipairs(r.lights) do C4:UnregisterVariableListener(l.id, LIGHT_LEVEL_VAR) end   -- 1.11.7: drop listeners for lights/rooms removed from the JSON
    if r.occ then C4:UnregisterVariableListener(r.occ.dev, r.occ.var) end
  end
  rooms, lightIndex = {}, {}
  presenceByKey, presenceWarn = {}, ""
  local warns = {}
  if closeGate then gateOpen, gateUntil = false, os.time() + 180 end   -- T14
  local ok, data = pcall(function() return C4:JsonDecode(Properties["Rooms JSON"], false) end)
  if not ok or type(data) ~= "table" then
    setStatus("Rooms JSON invalid")                     -- 1.16.6: the presence picker must not lie either
    propList("Presence Room", {})
    prop("Presence Room", "")
    prop("Presence Room State", "Rooms JSON invalid")
    return
  end
  for _, r in ipairs(data) do
    local room = {
      name = r.name or "Room", type = r.type or "lifx_only",
      window_gain = clamp(tonumber(r.window_gain) or 0.6, 0, 1),
      facing_deg = tonumber(r.facing_deg),
      min_level = tonumber(r.min_level) or 5,
      daylight_off = (tonumber(r.daylight_off) and clamp(tonumber(r.daylight_off), 0, 1)) or nil,
      max_level = tonumber(r.max_level) or 100,
      away = r.away, on = r.on, off = r.off, off_ramp_min = tonumber(r.off_ramp_min), scenes = r.scenes, days = r.days, windows = parseWindows(r.windows), follow = (r.follow == true), on_daylight = tonumber(r.on_daylight), wake = r.wake,
      -- 1.17.11 (B10): device ids through tonumber (a string id raised "attempt to compare" and killed the load)
      lux = (type(r.lux) == "table" and (tonumber(r.lux.dev) or 0) > 0) and { dev = tonumber(r.lux.dev), var = tonumber(r.lux.var) or 1000, target = tonumber(r.lux.target) or 200, gain = tonumber(r.lux.gain), step = tonumber(r.lux.step), max = tonumber(r.lux.max), targets = parseLuxTargets(r.lux.targets), on_below = tonumber(r.lux.on_below) or LUX_ON_BELOW_DEFAULT } or nil,
      morning = parseMorning(r.morning, r.lux),
      occ = (type(r.occ) == "table" and (tonumber(r.occ.dev) or 0) > 0) and {   -- 1.17.11: tonumber
        dev = tonumber(r.occ.dev), var = tonumber(r.occ.var) or 1000,
        delaySec = math.max(10, tonumber(r.occ.vacancyDelaySec) or (tonumber(Properties["Vacancy Delay (min)"]) or 10) * 60),
        invert = (r.occ.invert == true),
      } or nil,
      lights = {},
    }
    local savedHolds = (type(PersistData) == "table" and type(PersistData.holds) == "table")
      and PersistData.holds[room.name] or nil
    local savedRoomHold = (type(PersistData) == "table" and type(PersistData.roomHolds) == "table")
      and tonumber(PersistData.roomHolds[room.name]) or nil
    if savedRoomHold and savedRoomHold > os.time() then room.overrideUntil = savedRoomHold end   -- 1.11.7: scene/Off hold
    if room.overrideUntil and type(PersistData) == "table" and type(PersistData.roomHoldKinds) == "table" then
      local k = PersistData.roomHoldKinds[room.name]          -- 1.17.5
      if k == "off" then room.holdKind = "off"
      elseif k == "offOut" or k == "offTrig" then room.holdKind, room.offHoldOut = "off", true end   -- 1.17.10
    end
    if type(PersistData) == "table" and type(PersistData.offEnforce) == "table"
       and PersistData.offEnforce[room.name] == true then
      room.offEnforce = true                                   -- 1.17.10: the off-window latch survives a reload
    end
    if type(PersistData) == "table" and type(PersistData.wasInWindow) == "table" then   -- 1.17.11: B1
      local t, nowT = tonumber(PersistData.wasInWindow[room.name]), os.time()
      room.wasInWindow = (t ~= nil and nowT >= t and nowT - t < WIN_PERSIST_MAX_SEC) or false
    end
    if type(PersistData) == "table" and type(PersistData.luxConverged) == "table" then   -- 1.17.5: dusk seed cap
      local c = tonumber(PersistData.luxConverged[room.name])
      if c and c > 0 and c <= 100 then room.luxConv = c end
    end
    for _, l in ipairs(r.lights or {}) do
      local id = tonumber(l.id) or 0
      if id > 0 then
        local light = { id = id, kind = l.kind or "lutron", scale = clamp(tonumber(l.scale) or 1, 0.05, 1), max_level = tonumber(l.max_level), window_gain = tonumber(l.window_gain), facing_deg = tonumber(l.facing_deg), windows = parseWindows(l.windows), cct_min = tonumber(l.cct_min) or 1500, cct_max = tonumber(l.cct_max) or 4000, ignore_room_off = (l.ignore_room_off == true),
      dev = tonumber(l.dev) }   -- 1.17.14: Lutron dimmer device id for Fade Dimmer (default: proxy id - 1)
        light.initLevel = curLevel(light)
        local sh = type(savedHolds) == "table" and savedHolds[tostring(id)] or nil
        if type(sh) == "table" then
          local u = tonumber(sh.u)
          if u and u > os.time() then light.overrideUntil = u end   -- 1.11.6: the hold had not expired when the driver reloaded
          if sh.o == true then light.offHold = true end
          if sh.m == true then light.manualOn = true end      -- 1.17.10: hand-on after the off survives a reload
        end
        if type(PersistData) == "table" and type(PersistData.lightSeen) == "table"
           and PersistData.lightSeen[tostring(id)] then light.fbSeen = true end
        table.insert(room.lights, light)
        lightIndex[id] = room
        C4:UnregisterVariableListener(id, LIGHT_LEVEL_VAR)
        C4:RegisterVariableListener(id, LIGHT_LEVEL_VAR)
      end
    end
    if room.lux then                                    -- 1.17.7: restore the loop level, then hand back
      local pl = type(PersistData) == "table" and type(PersistData.luxLevel) == "table"
        and PersistData.luxLevel[room.name] or nil
      local v, at = type(pl) == "table" and tonumber(pl.v), type(pl) == "table" and tonumber(pl.t)
      if v and at and v > 0 and v <= 100 and os.time() - at < LUX_RESTORE_SEC then room.luxLevel = v end
      LuxHandBack(room, os.time(), "reload")
    end
    room.litNow = false                                 -- 1.17.10: LIGHTS_ON remote-log edge
    for _, l in ipairs(room.lights) do if (l.initLevel or 0) > 0 then room.litNow = true end end
    if #room.lights > 0 then table.insert(rooms, room) end
    -- 1.11.4: restore the daylight trigger after a restart or Rooms JSON save. Valid only if it fired today, or
    -- yesterday evening for a room whose off time is after midnight and not yet reached. Bad data is ignored.
    if room.on_daylight and type(PersistData) == "table" and type(PersistData.daylightFired) == "table" then
      local fired = PersistData.daylightFired[room.name]
      if type(fired) == "string" then
        local nowT = os.time()
        local offMin = offMinFor(room.off or "23:00", nowT, latlon())
        local firedToday = fired == os.date("%Y%m%d", nowT)
        local firedYesterdayWrap = fired == os.date("%Y%m%d", nowT - 86400) and offMin ~= nil and offMin < 720
          and minuteOf(nowT) < offMin
        if firedToday or firedYesterdayWrap then room.dayTriggered = true end
      end
    end
    if type(r.presence) == "table" then
      local key = presenceKey(r)
      if #room.lights == 0 then warns[#warns + 1] = room.name .. ".presence (needs a light)"
      elseif not key then warns[#warns + 1] = room.name .. ".key"
      elseif presenceByKey[key:lower()] then warns[#warns + 1] = room.name .. ".key (duplicate)"
      else
        room.key = key
        room.pr = parsePresence(r, room, warns)
        if room.occ then warns[#warns + 1] = room.name .. ".occ (ignored, presence in use)" end
        room.occ = nil
        presenceByKey[key:lower()] = room
        local uiov = type(PersistData) == "table" and type(PersistData.presenceUI) == "table"
          and PersistData.presenceUI[key] or nil
        if type(uiov) == "table" then
          -- 1.17.11 (D14): an override is used only while the Rooms JSON value for its key is still the one recorded
          -- when it was saved; a JSON edit (or an entry from before 1.17.11, which has no recorded value) drops it
          if type(uiov.follow) == "boolean" then
            if uiov.jsonFollow == room.pr.jsonFollow then room.pr.follow = uiov.follow
            else uiov.follow, uiov.jsonFollow = nil, nil dbg("presence UI follow override dropped", room.name) end
          end
          local d = tonumber(uiov.offDelaySec)
          if d then
            if tonumber(uiov.jsonOffDelaySec) == room.pr.jsonOffDelaySec then room.pr.offDelaySec = clamp(d, 10, 3600)
            else uiov.offDelaySec, uiov.jsonOffDelaySec = nil, nil dbg("presence UI off delay override dropped", room.name) end
          end
          if next(uiov) == nil then PersistData.presenceUI[key] = nil end
        end
        local saved = PersistData and type(PersistData.presence) == "table" and PersistData.presence[key]
        if type(saved) == "table" then                       -- T14: restore HOLD and its per-light off holds
          if saved.state == PR_HOLD then room.pr.state = PR_HOLD end
          for _, id in ipairs(type(saved.offHold) == "table" and saved.offHold or {}) do
            for _, l in ipairs(room.lights) do if l.id == id then l.offHold = true end end
          end
        end
      end
    end
    if room.occ and #room.lights > 0 then
      C4:UnregisterVariableListener(room.occ.dev, room.occ.var)
      C4:RegisterVariableListener(room.occ.dev, room.occ.var)
    end
  end
  curtains = {}
  for _, r in ipairs(data) do
    for _, c in ipairs(parseCurtains(r.curtains, { name = r.name or "Room", facing_deg = tonumber(r.facing_deg) })) do
      curtains[#curtains + 1] = c
    end
  end
  -- 1.17.10: last sent curtain target / time survive a reload, so a reload does not re-command the curtains
  local pc = type(PersistData) == "table" and type(PersistData.curtains) == "table" and PersistData.curtains or nil
  if pc then
    for _, c in ipairs(curtains) do
      local s = pc[tostring(c.id)]
      if type(s) == "table" and tonumber(s.t) and tonumber(s.at) and not (curtainState[c.id] and curtainState[c.id].target) then
        curtainState[c.id] = { target = tonumber(s.t), at = tonumber(s.at) }
      end
    end
  end
  -- 1.17.11: load-time checks shown in Status (Rooms JSON warning): unparseable time specs (N5) and a
  -- morning.presence_room that names no presence room (D19, the gate then reads vacant)
  local function chkTime(where, spec)
    if spec ~= nil and not timeSpecValid(spec) then
      warns[#warns + 1] = where .. " (bad time '" .. tostring(spec) .. "')"
    end
  end
  for _, room in ipairs(rooms) do
    local n = room.name
    chkTime(n .. ".on", room.on)
    chkTime(n .. ".off", room.off)
    if type(room.wake) == "table" then chkTime(n .. ".wake.at", room.wake.at) chkTime(n .. ".wake.stop", room.wake.stop) end
    if type(room.away) == "table" then chkTime(n .. ".away.off", room.away.off) end
    if room.morning then
      chkTime(n .. ".morning.start", room.morning.start)
      chkTime(n .. ".morning.stop", room.morning.stop)
      local pk = room.morning.presence_room
      if pk and not presenceByKey[pk:lower()] then
        warns[#warns + 1] = n .. ".morning.presence_room (unknown room '" .. pk .. "', gate reads vacant)"
        dbg("morning presence_room unknown", n, pk)
      end
    end
    if room.lux then for _, t in ipairs(room.lux.targets or {}) do chkTime(n .. ".lux.targets", t.at) end end
    if room.pr then for _, t in ipairs(room.pr.levels or {}) do chkTime(n .. ".presence.levels", t.at) end end
  end
  for _, c in ipairs(curtains) do
    chkTime(tostring(c.name) .. ".curtains.open_at", c.open_at)
    chkTime(tostring(c.name) .. ".curtains.close_at", c.close_at)
  end
  -- 1.17.10: resume an off fade cut by the reload, or send the off when its end has passed
  local pf = type(PersistData) == "table" and type(PersistData.offFades) == "table" and PersistData.offFades or nil
  if pf then
    local nowT = os.time()
    local byName = {}
    for _, room in ipairs(rooms) do byName[room.name] = room end
    local names = {}
    for name in pairs(pf) do names[#names + 1] = name end
    for _, name in ipairs(names) do
      local s, room = pf[name], byName[name]
      local endAt = type(s) == "table" and tonumber(s.endAt) or nil
      if not room or not endAt or nowT - endAt > 3600 then   -- 1.17.11: N1, a fade that ended over 1 h ago is stale
        if room and endAt then dbg("off fade from before the reload ignored, ended over 1 h ago", name) end
        pf[name] = nil
      elseif Properties["Enabled"] == "On" and not presenceAway and not room.overrideUntil then
        local left = endAt - nowT
        local floor = tonumber(s.floor)
        if left > OFF_FADE_STEP_MS / 1000 then
          if startOffFade(room, left, floor) then
            room.offFadeUntil = endAt + 30
            dbg("off fade resumed after reload", room.name, tostring(left) .. " s left")
          end
        else
          pf[name] = nil
          if not floor then
            for _, l in ipairs(room.lights) do
              if not l.overrideUntil and not l.offHold and curLevel(l) > 0 then sendLevel(l, 0, OFF_FADE_STEP_MS) end
            end
            dbg("off fade ended during reload: off sent", room.name)
          end
        end
      else
        pf[name] = nil
      end
    end
  end
  resetOccupancy()
  presenceWarn = table.concat(warns, "; ")
  dbg("rooms loaded", tostring(#rooms), "curtains", tostring(#curtains))
  -- 1.16.6: forget confirmations for lights that no longer exist, so a recycled device id is not pre-trusted
  if type(PersistData) == "table" and type(PersistData.lightSeen) == "table" then
    local live = {}
    for _, room in ipairs(rooms) do for _, l in ipairs(room.lights or {}) do live[tostring(l.id)] = true end end
    for id in pairs(PersistData.lightSeen) do if not live[id] then PersistData.lightSeen[id] = nil end end
  end
  prop("Offline Lights", "")      -- 1.16.3: the list is rebuilt from the live light objects
  refreshPresenceRoomList()                    -- 1.16.1: a JSON edit can rename or delete the selected room
  syncPresenceUI()
end

-- 1.17.11 (B10): a Rooms JSON change that fails to load (a raise inside loadRooms, or JSON that does not decode
-- while rooms are loaded) keeps the previous rooms running and says why in Status, instead of leaving the driver
-- with no rooms (or half-built ones). An off fade cut by the attempt is not resumed (off enforcement still runs).
local function loadRoomsSafe(closeGate)
  if #rooms > 0 then
    local okJ, data = pcall(function() return C4:JsonDecode(Properties["Rooms JSON"], false) end)
    if not okJ or type(data) ~= "table" then
      roomsJsonError = "invalid JSON"
      setStatus(presenceStatusPrefix() .. "Rooms JSON invalid")
      dbg("Rooms JSON invalid, previous rooms kept")
      return false
    end
  end
  local keep = { rooms = rooms, lightIndex = lightIndex, presenceByKey = presenceByKey, presenceWarn = presenceWarn,
    curtains = curtains, gateOpen = gateOpen, gateUntil = gateUntil }
  local ok, err = pcall(loadRooms, closeGate)
  if ok then roomsJsonError = "" return true end
  rooms, lightIndex, presenceByKey, presenceWarn = keep.rooms, keep.lightIndex, keep.presenceByKey, keep.presenceWarn
  curtains, gateOpen, gateUntil = keep.curtains, keep.gateOpen, keep.gateUntil
  for _, r in ipairs(rooms) do
    for _, l in ipairs(r.lights) do pcall(function() C4:RegisterVariableListener(l.id, LIGHT_LEVEL_VAR) end) end
    if r.occ then pcall(function() C4:RegisterVariableListener(r.occ.dev, r.occ.var) end) end
  end
  pcall(resetOccupancy)
  roomsJsonError = string.sub(tostring(err), 1, 160)
  print("[DLS] Rooms JSON load failed, previous rooms kept: " .. tostring(err))
  dbg("Rooms JSON load failed, previous rooms kept", tostring(err))
  setDlsError("Rooms JSON: " .. tostring(err))
  setStatus(presenceStatusPrefix() .. "previous rooms running")
  return false
end

-- 1.11.9: one Lua error used to stop the repeating timer silently. Keep the timer alive and print the error.
safeUpdate = function()
  local ok, err = pcall(Update)
  if not ok then
    print("[DLS] Update failed: " .. tostring(err))
    setDlsError("Update: " .. tostring(err))                    -- 1.16.23
  end
end
local function safePresenceTick()
  local ok, err = pcall(presenceTick)
  if not ok then
    print("[DLS] presence tick failed: " .. tostring(err))
    setDlsError("presence tick: " .. tostring(err))             -- 1.16.23
  end
end

local function startTimers()
  if mainTimer then mainTimer:Cancel() end
  if cloudTimer then cloudTimer:Cancel() end
  local mins = tonumber(Properties["Update Interval (min)"]) or 5
  mainTimer = C4:SetTimer(mins * 60 * 1000, function() safeUpdate() end, true)
  local cm = tonumber(Properties["Cloud Poll Interval (min)"]) or 20
  cloudTimer = C4:SetTimer(cm * 60 * 1000, function() pollCloud() end, true)
end

---------------------------------------------------------------------------
-- driver lifecycle
---------------------------------------------------------------------------
function OnDriverInit()
  pcall(addDlsVars)                                -- 1.16.23: dynamic variables are gone after a reload
end

function OnDriverLateInit()
  -- 1.16.7: whatever happens below, end up with a Status that says so and a running schedule.
  pcall(function() C4:UpdateProperty("Driver Version", DRIVER_VERSION) end)   -- literal kept for the build check
  pcall(addDlsVars)                                -- 1.16.23: again here, in case OnDriverInit ran too early
  local ok, err = pcall(function()
    if PersistData and PersistData.presenceAway == true then presenceAway = true end
    prop("Presence", presenceAway and "Away" or "Home")
    setDlsVar("PRESENCE", presenceAway and "AWAY" or "HOME")
    lastAcceptedAt = os.time()
    loadRooms(true)
    refreshPresenceRoomList()
    syncPresenceUI()
  end)
  if not ok then
    dbg("late init failed", tostring(err))
    prop("Status", "Load error: " .. tostring(err))
    setDlsError("load: " .. tostring(err))         -- 1.16.23
  end
  pcall(startTimers)
  pcall(function()                                 -- 1.17.8: load beacon; after noon it also counts as today's daily one
    versionBeacon("loaded")
    if os.date("*t").hour >= 12 then versionBeaconDay = os.date("%Y-%m-%d") end
  end)
  pcall(startHeartbeat)                            -- 1.16.23
  if remoteLogTimer then pcall(function() remoteLogTimer:Cancel() end) end   -- 1.17.4
  pcall(function() remoteLogTimer = C4:SetTimer(15000, function() pcall(flushRemoteLog) end, true) end)
  dbg("driver start", DRIVER_VERSION)
  if presenceTimer then pcall(function() presenceTimer:Cancel() end) end
  pcall(function() presenceTimer = C4:SetTimer(1000, function() safePresenceTick() end, true) end)
  pcall(startPresenceServer)
  pcall(pollCloud)
  pcall(function() C4:SetTimer(15000, function() safeUpdate() end, false) end)   -- first pass after loads settle
end

function OnPropertyChanged(name)
  if name == "Rooms JSON" then loadRoomsSafe(true)                -- 1.17.11: B10
  elseif name == "Presence Lighting" then
    if Properties["Presence Lighting"] ~= "On" then
      releasePresenceRooms()                                                     -- 1.16.4: no reload, no gate re-close
    else
      local now2 = os.time()
      for _, room in ipairs(rooms) do                                           -- 1.16.5: hand it back to presence
        room.released = nil
        if room.pr then prRecompute(room, now2, false) end
      end
    end
    resetOccupancy()
  elseif name == "Vacancy Delay (min)" then
    loadRoomsSafe(true)                                                         -- 1.17.11: B10
  elseif name == "Latitude" or name == "Longitude" then sunEvents.day = nil pollCloud()
  elseif name == "Update Interval (min)" or name == "Cloud Poll Interval (min)" then startTimers()
  elseif name == "Cloud Cover Source" then pollCloud()
  elseif name == "Presence Port" then startPresenceServer()
  elseif name == "Presence Room" then syncPresenceUI()
  elseif name == "Presence Follow" then
    local room = presSelectedRoom()
    if room and room.pr then
      room.pr.follow = (Properties["Presence Follow"] == "Follow")
      prSave() savePresenceUI(room, "follow") syncPresenceUI()                  -- 1.17.11: D14, this room and key
    end
  elseif name == "Presence Off Delay (sec)" then
    local room = presSelectedRoom()
    local d = tonumber(Properties["Presence Off Delay (sec)"]) or 180
    if room and room.pr then
      room.pr.offDelaySec = clamp(d, 10, 3600)
      prSave() savePresenceUI(room, "offDelaySec") syncPresenceUI()             -- 1.17.11: D14, this room and key
    end
  end
  if name ~= "Status" and name ~= "Driver Version" and name ~= "Presence" then
    C4:SetTimer(2000, function() safeUpdate() end, false)
  end
end

function OnDriverDestroyed()
  if mainTimer then mainTimer:Cancel() mainTimer = nil end
  if cloudTimer then cloudTimer:Cancel() cloudTimer = nil end
  if presenceTimer then presenceTimer:Cancel() presenceTimer = nil end
  if heartbeatTimer then pcall(function() heartbeatTimer:Cancel() end) heartbeatTimer = nil end   -- 1.16.23
  if remoteLogTimer then pcall(function() remoteLogTimer:Cancel() end) remoteLogTimer = nil end   -- 1.17.4
  if sendTimer then sendTimer:Cancel() sendTimer = nil end
  sendQ = {}
  cancelAllOffFades()
  for _, r in ipairs(rooms) do
    if r.vacancyTimer then r.vacancyTimer:Cancel() r.vacancyTimer = nil end
  end
  if serverHandle then pcall(function() C4:DestroyServer() end) serverHandle = nil end
end

-- Scenes: a keypad/Control4 event calls ApplyScene (ROOM, SCENE). The scene sets the listed lights (usually
-- the LIFX lamps; Lutron zones are set by the Lutron scene itself) and holds the room off the schedule.
--   normal scene : hold for "Scene Hold (min)" (default 240), then back to automatic
--   off scene    : everything off, held until the next window start (morning window or dusk / on edge) or, in
--                  a presence room, until the room goes vacant (1.17.10; nextOnTime and its noon hold are gone)

local function applyScene(roomName, sceneName)
  local lat, lon = tonumber(Properties["Latitude"]), tonumber(Properties["Longitude"])
  local now = os.time()
  for _, room in ipairs(rooms) do
    if room.name == roomName then
      local sc = room.scenes and room.scenes[sceneName]
      if not sc then print("[DLS] unknown scene " .. tostring(sceneName) .. " in " .. roomName) return end
      local rampMs = (tonumber(Properties["Ramp Time (sec)"]) or 90) * 1000
      local sceneMs = tonumber(sc.ramp_ms) or 2000
      if sc.off then
        -- 1.17.11 (B5): past the off edge (off fade running or off enforcement latched) the room is being turned off
        -- anyway: an ignore_room_off light would be stranded lit under the Off hold, so it gets 0 too
        local pastOff = offFadeRunning(room) or room.offEnforce == true
        cancelOffFade(room)
        for _, l in ipairs(room.lights) do
          if l.ignore_room_off and not pastOff then   -- 1.16.22: this light stays on for a room Off (keypad)
            dbg("scene Off skips light", roomName, tostring(l.id), "ignore_room_off")
          else
            sendLevel(l, 0, sceneMs)
          end
        end
        -- 1.17.10: the Off hold ends at the next window start (morning window or dusk / on edge, see Update) or,
        -- in a presence room, when the room goes vacant; OFF_HOLD_CAP_SEC is only a safety cap. It no longer
        -- holds to the next 12:00, and the daylight trigger is not reset (the window state stays honest).
        room.overrideUntil = now + OFF_HOLD_CAP_SEC
        room.holdKind, room.offHoldOut = "off", nil
      else
        room.holdKind = nil
        cancelOffFade(room)
        local cct
        if lat and lon then _, cct = ComputeRoomTarget(room, now, lat, lon) end
        for _, l in ipairs(room.lights) do
          local pct = sc.levels and (sc.levels[tostring(l.id)] or sc.levels[l.id])
          if pct ~= nil then
            pct = clamp(tonumber(pct) or 0, 0, 100)
            sendLevel(l, pct, sceneMs)
            if pct > 0 and l.kind == "lifx" and cct then sendCCT(l, cct, sceneMs) end
          end
        end
        local holdMin = tonumber(sc.hold_min) or tonumber(Properties["Scene Hold (min)"]) or 240
        room.overrideUntil = now + holdMin * 60
      end
      saveHolds()
      dbg("scene", roomName, sceneName, "held until", tostring(room.overrideUntil))
      setStatus(string.format("Scene %s/%s applied %s", roomName, sceneName, os.date("%H:%M", now)))
      return
    end
  end
  print("[DLS] unknown room " .. tostring(roomName))
end

-- 1.17.11 (N4): a release after the off edge hands lit lamps back to off enforcement. Its "far from where the off
-- ramp started" test would take a lit lamp as a new hand-on and hold it again, so the old off ramp is forgotten.
local function HandBackToEnforce(r)
  for _, l in ipairs(r.lights) do l.rampTo, l.rampFrom, l.lastEnforce, l.settled = nil, nil, nil, true end
end

-- 1.17.11 (B3): keep (optional) is a predicate; rooms it returns true for are left as they are (the HOME edge
-- keeps holds and fades in rooms other people are using). N4: manualOn and the Off-hold kind go with the holds.
local function releaseAll(keep)
  local function rel(r) return not (keep and keep(r)) end
  for _, r in ipairs(rooms) do
    if rel(r) then
      cancelOffFade(r, "release")
      if type(PersistData) == "table" and type(PersistData.offFades) == "table" then PersistData.offFades[r.name] = nil end   -- 1.17.10: nothing to resume
    end
  end
  for _, r in ipairs(rooms) do if rel(r) then r.overrideUntil, r.holdKind, r.offHoldOut = nil, nil, nil end end
  for _, r in ipairs(rooms) do if rel(r) then for _, l in ipairs(r.lights) do l.overrideUntil, l.offHold, l.manualOn, l.lastLevel, l.lastCCT, l.initLevel = nil, nil, nil, nil, nil, curLevel(l) end end end
  for _, r in ipairs(rooms) do if rel(r) and r.offEnforce then HandBackToEnforce(r) end end   -- 1.17.11: N4
  for _, r in ipairs(rooms) do if rel(r) then LuxHandBack(r, os.time(), "release") end end   -- 1.17.7: bumpless hand-back
  for _, r in ipairs(rooms) do
    if rel(r) and r.pr and r.pr.state == PR_HOLD then
      r.pr.state = r.pr.occIn and PR_OCCUPIED or PR_VACANT
      r.pr.offAt = nil
    end
  end
  prSave()
end

-- 1.17.9: arrival lighting. On the AWAY -> HOME edge, when it is dark (modeled daylight under the room's
-- on_daylight, default 0.3, or the room lux sensor under its target) and the room is still all off after the
-- normal re-evaluation, turn on each arrival room (presence.arrival) and hand it to presence: the vacancy off
-- delay starts now, so with nobody seen it ends with the dim-to-warn and the off fade.
-- Level: from noon to lateAfter (default the room's off time) the evening level (arrival.level, default the
-- schedule target); from lateAfter to noon the late level (arrival.lateLevel, default presence nightLevel).
local function arrivalLevel(room, now, lat, lon)
  local pr, a = room.pr, room.pr.arrival
  local minNow = minuteOf(now)
  local lateMin = a.lateAfter and parseHM(a.lateAfter) or nil   -- parseHM returns minutes after midnight
  lateMin = lateMin or offMinFor(room.off or "23:30", now, lat, lon) or 1410
  local late
  if lateMin >= 720 then late = minNow >= lateMin or minNow < 720
  else late = minNow >= lateMin and minNow < 720 end
  if late then return a.lateLevel or pr.nightLevel, true end
  if a.level then return a.level, false end
  -- 1.17.10: a turn-on from all-off: seed the lux loop (min(model, converged or 25)) instead of reading an
  -- unseeded loop (gave ~100%). The seed pass sends the seed as is and does not integrate.
  room.luxSeed = true
  local ok, v = pcall(ComputeRoomTarget, room, now, lat, lon)
  room.luxSeed = nil
  v = ok and tonumber(v) or nil
  if not v or v < 1 then v = 30 end
  return math.max(v, pr.nightLevel or 1), false
end

local function arrivalLighting(now)
  if Properties["Presence Lighting"] ~= "On" or Properties["Enabled"] ~= "On" then return end
  if not gateOpen then                                -- 1.17.10: say why nothing lit up
    dbg("arrival lighting skipped, presence gate closed", tostring(math.max(0, (gateUntil or now) - now)) .. " s left")
    return
  end
  local lat, lon = latlon()
  if not (lat and lon) then return end
  -- 1.17.11 (B2): the daylight trigger is evaluated first, so an arrival after dusk sees the real window state
  -- (prInWindow below) instead of the one left from before the Away
  local minNow = minuteOf(now)
  local rise, set = dayEvents(now, lat, lon)
  local noon = (rise and set) and math.floor((rise + set) / 2) or 720
  for _, room in ipairs(rooms) do
    if room.on_daylight and dayOk(room.days, now) then evalDaylightTrigger(room, now, minNow, noon, lat, lon) end
  end
  for _, room in ipairs(rooms) do
    local pr = room.pr
    if pr and pr.arrival and pr.state == PR_VACANT and not anyOn(room) and not room.overrideUntil
       and dayOk(room.days, now) then
      local el = SunPositionCached(now, lat, lon) or -90
      local D = clearDaylight(el) * cloudTransmittance(cloudNow())
      local dark = D < (room.on_daylight or 0.3)
      if not dark then dark = LuxDark(room, D) end       -- 1.17.10: lux.on_below, only while D < 0.6
      if room.dayTriggered then dark = true end          -- 1.17.11: the evening trigger has fired (lux rule, D11)
      if dark then
        local lvl = arrivalLevel(room, now, lat, lon)
        local inWin = prInWindow(room, now, lat, lon)
        local ms = math.floor(pr.fadeInSec * 1000 + 0.5)
        pr.state = PR_OCCUPIED
        pr.offAt, pr.offConfirmed = now + pr.offDelaySec, true
        for _, l in ipairs(room.lights) do
          if not l.overrideUntil and not l.offHold then
            local v = clamp(lvl * l.scale, 0, 100)
            if l.max_level then v = math.min(v, l.max_level) end
            if v > 0 then sendLevel(l, v, ms) end
            -- outside the on window presenceDrive would replace the arrival level: hold it for the off delay
            if not inWin then l.overrideUntil = pr.offAt end
          end
        end
        fire("Room Occupied", room.name)
        dbg("arrival lighting room", room.name, "level", string.format("%.0f", lvl),
          string.format("D=%.2f", D))
        prSave()
      end
    end
  end
end

local function setPresence(state)
  local away = (tostring(state or ""):lower() == "away")
  if away == presenceAway then return end
  presenceAway = away
  if PersistData then PersistData.presenceAway = away end
  C4:UpdateProperty("Presence", away and "Away" or "Home")
  setDlsVar("PRESENCE", away and "AWAY" or "HOME")   -- 1.16.23
  fire(away and "Presence Away" or "Presence Home")
  local now = os.time()
  if away then
    for _, r in ipairs(rooms) do
      -- 1.17.10: room occupancy wins over house AWAY: an occupied presence room keeps its holds and its lights
      if not (r.pr and r.pr.rawOcc and r.pr.state ~= PR_VACANT) then
      r.overrideUntil, r.holdKind, r.offHoldOut = nil, nil, nil           -- 1.17.11: N4
      for _, l in ipairs(r.lights) do
        l.overrideUntil, l.offHold, l.manualOn = nil, nil, nil             -- 1.17.11: N4
        if not r.pr then l.lastLevel, l.lastCCT, l.initLevel = nil, nil, curLevel(l) end    -- presence rooms keep their ramp baseline
      end
      end
    end
  else
    -- arriving home: drop scene/Off holds, resume the schedule. 1.17.11 (B3, owner decision): keep the holds in
    -- rooms other people are using (the same test as the AWAY path above)
    releaseAll(function(r) return r.pr and r.pr.rawOcc and r.pr.state ~= PR_VACANT end)
  end
  saveHolds()
  for _, r in ipairs(rooms) do
    if r.pr then prRecompute(r, now, away) end    -- AWAY: rooms left empty fade at once; HOME: re-evaluate
  end
  if not away then                                   -- 1.17.9: dark arrival lights the arrival rooms
    local ok, err = pcall(arrivalLighting, now)
    if not ok then                                   -- 1.17.10: the error goes to the remote log
      dbg("arrival lighting error", tostring(err))
      setDlsError("arrival lighting: " .. tostring(err))
    end
  end
  Update()
end

function startPresenceServer()
  if serverHandle then pcall(function() C4:DestroyServer() end) serverHandle = nil end
  local port = tonumber(Properties["Presence Port"]) or 0
  if port > 0 and C4.CreateServer then serverHandle = C4:CreateServer(port) end
end

-- Lines (section 3): PRESENCE HOME|AWAY token | HELLO bootId count token | OCC room 1|0 src token
local serverBuf = {}              -- client handle -> text after the last newline (processed when complete)
local MAX_LINE = 120

-- A HELLO snapshot is complete when its N OCC lines have arrived: rooms not named in them are vacant.
local function finishSnapshot(now)
  local done = snapshot
  snapshot = nil
  for _, room in ipairs(rooms) do
    if room.pr and not done.seen[room.key:lower()] then
      room.pr.rawOcc, room.pr.rawSrc = false, "clear"
      prRecompute(room, now, false)
    end
  end
  if not gateOpen then
    gateOpen = true
    dbg("presence gate open (snapshot)")
    prReconcile(now)
  end
end

local function replyFor(line, now)
  local t = {}
  for w in line:gmatch("%S+") do t[#t + 1] = w end
  if #t == 0 then return nil end
  if #line > MAX_LINE then return "ERR SYNTAX" end
  local verb = t[1]:upper()
  local want = Properties["Presence Token"] or ""
  if verb ~= "OCC" and snapshot then snapshot = nil end
  if verb == "PRESENCE" then
    -- 1.17.11 (N6): a blank Presence Token rejects PRESENCE like HELLO / OCC (anyone on the LAN could set AWAY)
    if want == "" or t[#t] ~= want then
      dbg("presence line rejected (ERR AUTH)", verb, want == "" and "no Presence Token set" or "bad token")
      return "ERR AUTH"
    end
    local arg = t[2] and t[2]:upper()
    if (#t ~= 2 and #t ~= 3) or (arg ~= "HOME" and arg ~= "AWAY") then return "ERR SYNTAX" end
    setPresence(arg)
    return "OK"
  elseif verb == "HELLO" then
    if want == "" or t[#t] ~= want then return "ERR AUTH" end
    if #t ~= 4 or not t[2]:match("^%d+$") or #t[2] > 16 or not t[3]:match("^%d+$") or #t[3] > 3 then
      return "ERR SYNTAX"
    end
    snapshot = { left = tonumber(t[3]), seen = {} }
    snapshotSeen = true
    lastAcceptedAt = now
    silenceTripped = false
    if snapshot.left == 0 then finishSnapshot(now) end
    return "OK"
  elseif verb == "OCC" then
    if want == "" or t[#t] ~= want then return "ERR AUTH" end
    if #t ~= 5 or (t[3] ~= "1" and t[3] ~= "0") or not t[2]:match("^[%w_%-]+$")
       or not t[4]:match("^[%w_%-,]+$") or t[4]:find(",,", 1, true)
       or t[4]:sub(1, 1) == "," or t[4]:sub(-1) == "," then
      return "ERR SYNTAX"
    end
    local room = presenceByKey[t[2]:lower()]
    if not room then
      if snapshot and snapshot.left > 0 then
        snapshot.left = snapshot.left - 1
        if snapshot.left == 0 then finishSnapshot(now) end
      end
      return "ERR ROOM"
    end
    room.pr.rawOcc, room.pr.rawSrc = (t[3] == "1"), t[4]
    lastAcceptedAt = now
    silenceTripped = false
    prRecompute(room, now, false)
    if snapshot and snapshot.left > 0 then
      snapshot.seen[room.key:lower()] = true
      snapshot.left = snapshot.left - 1
      if snapshot.left == 0 then finishSnapshot(now) end
    end
    if not snapshotSeen then return "OK RESYNC" end
    return "OK"
  end
  return "ERR SYNTAX"
end

-- One reply per complete line, in order, sent in one write; the socket is closed once nothing is left unread.
function OnServerDataIn(nHandle, strData, strClientAddress, nClientPort)
  local buf = (serverBuf[nHandle] or "") .. tostring(strData)
  local now = os.time()
  local out, pos = {}, 1
  while true do
    local s, e = buf:find("\n", pos, true)
    if not s then break end
    local line = buf:sub(pos, s - 1):gsub("\r$", "")
    pos = e + 1
    local ok, reply = pcall(replyFor, line, now)
    if not ok then reply = "ERR INTERNAL" end
    if reply then out[#out + 1] = reply .. "\r\n" end
  end
  local rest = buf:sub(pos)
  if #rest > 2048 then rest = "" out[#out + 1] = "ERR SYNTAX\r\n" end
  serverBuf[nHandle] = (rest ~= "") and rest or nil
  if #out > 0 then pcall(function() C4:ServerSend(nHandle, table.concat(out)) end) end
  if not serverBuf[nHandle] then pcall(function() C4:ServerCloseClient(nHandle) end) end
end
function OnServerConnectionStatusChanged(nHandle, nPort, strStatus) serverBuf[nHandle] = nil end

function ExecuteCommand(strCommand, tParams)
  if strCommand == "LUA_ACTION" then
    local a = tParams and tParams.ACTION
    if a == "RecalcNow" then Update()
    elseif a == "ReleaseAll" then releaseAll() Update()
    elseif a == "LogStatus" then
      local lat, lon = tonumber(Properties["Latitude"]), tonumber(Properties["Longitude"])
      if not (lat and lon) then
        print(string.format("[DLS] sun n/a (bad lat/lon) cloud=%s", tostring(cloudPct)))
        for _, r in ipairs(rooms) do
          print(string.format("[DLS] %s (%s): target n/a held=%s", r.name, r.type, tostring(r.overrideUntil ~= nil)))
        end
      else
        local el, az = SunPosition(os.time(), lat, lon)
        print(string.format("[DLS] sun el=%.1f az=%.1f cloud=%s", el, az, tostring(cloudPct)))
        for _, r in ipairs(rooms) do
          local lv, k = ComputeRoomTarget(r, os.time(), lat, lon)
          print(string.format("[DLS] %s (%s): target %.0f%% cct=%s held=%s", r.name, r.type, lv, tostring(k and math.floor(k)), tostring(r.overrideUntil ~= nil)))
        end
      end
    end
  elseif strCommand == "SetPresence" then
    setPresence(tParams and tParams.PRESENT)
  elseif strCommand == "ApplyScene" then
    applyScene(tParams and tParams.ROOM, tParams and tParams.SCENE)
  elseif strCommand == "Release Room Override" or strCommand == "ReleaseRoomOverride" then
    for _, r in ipairs(rooms) do
      if r.name == (tParams and tParams.ROOM) then
        cancelOffFade(r)
        r.overrideUntil, r.holdKind, r.offHoldOut = nil, nil, nil   -- 1.17.11: N4
        for _, l in ipairs(r.lights) do                 -- 1.11.7: release per-light holds too, not just the scene hold
          l.overrideUntil, l.offHold, l.manualOn = nil, nil, nil   -- 1.17.11: N4, manualOn too
          l.lastLevel, l.lastCCT, l.initLevel = nil, nil, curLevel(l)
        end
        if r.offEnforce then HandBackToEnforce(r) end   -- 1.17.11: N4, a lit lamp after the off is enforced off
        if r.pr and r.pr.state == PR_HOLD then
          r.pr.state = r.pr.occIn and PR_OCCUPIED or PR_VACANT
          r.pr.offAt = nil
        end
      end
    end
    prSave()
    Update()
  end
end
