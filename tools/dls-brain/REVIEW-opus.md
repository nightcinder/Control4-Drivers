# DLS 2 stage-1 core — independent review (Opus), 2026-12-02

Code read at commit b712431. All four scenarios and several reproductions were
re-run in memory. `scratch/logs/*.csv` and BUILD-REPORT.md predate the final
commit (logs 18:45, commit 19:15) and do not describe the committed code.

Verdict: **not a sound base yet.** The skeleton is reusable (state dataclasses,
single sender, curve resolver, reconcile table shape). Behaviour is not sound
and the tests cannot detect it.

## Findings

1. **BLOCKER — daylight factor flips every 10 s; lights pump for 80 minutes**
   (`daylight.py:73-89, 120-127`). `lux_unchanged_30m` is true only on the
   sample second, so the factor alternates between the sun-elevation fallback
   and the measured estimate. June, person present: 19:04-20:23 the Living Room
   goes 1, 4, 1, 9, 1, 15, 1, 29, 1 in 8-14 minute cycles. Underneath: a lux
   sensor that reports only on change gives constant lux or fewer than 3
   samples, and the fallback disagrees with the measured estimate.
2. **BLOCKER — stuck rule turns lights off under a tracked person, then loops**
   (`occupancy.py:291-301, 309-322, 391-409`). By day, evidence is refreshed
   only on a rising edge, so a person tracked continuously from 09:00 trips at
   13:00, becomes `uncertain`, and is faded to 0 at 14:00. `tripped` stays true
   after `uncertain_off`, so the room goes vacant -> uncertain, relights, and
   repeats hourly. Scenarios avoid it only because scripted breaks recreate
   edges within 4 hours.
3. **BLOCKER — confirm retry overwrites a hand** (`sender.py:340-365`).
   19:00:01 walk-in sends 45 to 331, report lost; 19:00:03 hand sets 20,
   override recorded; 19:00:06 retry sends 45. Retries never check overrides.
4. **BLOCKER — tests do not prove S1, S2, S4 or S6.**
   - S4 is asserted nowhere in `assert_spec_invariants`; the property test
     whitelists drift, home_away_edge, re_on and scene for held lights, runs
     16:00-21:00 (no night glide), and checks only lights overridden before
     and after a step.
   - S2 is judged against the brain's own occupancy, not the scripted presence.
   - S1 passes with zero commands; does not check every light within 1 s.
   - S6: fixed restart times, timing ignored, June ceilings excluded, the fake
     SNAP always equals the saved command (reconcile rows 3-5 never run),
     robot state not re-sent, "values came from the state file" checked as
     "room keys equal".
   - Sim lux omits the lights' own output although the brain subtracts it; the
     closed daylight loop is never tested.
   - `test_transition_table_rows` section 3 asserts nothing.
   - S5 is two runs in one process.
5. **MAJOR — a hand back to the held level is treated as ours; glide deadlocks**
   (`feedback.py:146-148`, `sender.py:162-176`). Held 60 at 23:00, glides to 45
   by 23:40; hand sets 60 at 23:50; ignored because it equals `ov.level`; the
   report then never matches the last command, so the light stays at 60 all
   night.
6. **MAJOR — reconcile "no saved command" creates overrides**
   (`feedback.py:250-257`): `hand_outside_hours` forever. First start at 08:00
   with lamps left at 40 by old DLS: still 40 at 23:59.
7. **MAJOR — `hand: level` re-on.** Reconcile records an off override in the
   Laundry and never re-derives the re-on (`feedback.py:262-266`). Live path:
   `on_from_off` fires before re-on (`brain.py:600-617`): level 1 over 30 s,
   then 80. Restore level hard-coded to 80 when `walk_in_level` is None
   (`feedback.py:192`).
8. **MAJOR — robot presence not persisted or re-read** (`occupancy.py:66`).
   Restart at 10:10: robot_off at 10:11:31 instead of 10:21:30.
9. **MAJOR — storm restart** (SPEC-QUESTION 6): 18 -> 16 -> 18 under a person.
10. **MAJOR — `TRANSITION_PRIORITY` (`sender.py:22`) is never used.**
11. **MINOR** — wake reaches 15 at 06:44; assumed-room light at 0 gets drift
    0 -> 1 instead of on_from_off; hand-off in `uncertain` in a `hand: level`
    room ignored; degraded room skips night glide; a bad profile rejects the
    whole config; `save_state` retries `os.replace` 20 times with no sleep.

## Hidden state (not in the spec section 5 table)

- `RoomSensorEval` (on_since, evidence, restore_since): the stuck timer. After a
  restart in `clearing` with the sensor true, the stuck rule never fires for
  that visit; a restart in `uncertain` always restores `tripped_night=True`.
- `OccupancyManager._last_clock`: the latch is never cleared if the brain is
  down at 04:00.
- `robot_in_room`; `phone_states` and `sensor_readings` rely on the sim
  re-sending them.
- `glide_baseline` is mutated inside `night_glide_target`.

## What a person would notice (committed code)

- December: 17:30 every assumed room on within 3 s; 18:30-23:30 ceilings held
  at 60 while the curve falls to 20; 22:30 Upstairs fades out and at 23:45 the
  owner goes upstairs into the dark; 23:30-00:00 lamps fade with a person in
  the Living Room.
- June: 10:03-10:17 Living Room 70 -> 1 at about 8 points a minute at the top;
  level 1 all day; storm at 15:00 still at 6 at 15:05 and 14 at 15:09, then
  overshoots to 69 at 15:22; pumping 19:04-20:23; guests at 5 from 00:00.
- Night visit: 5% for 20 minutes after a 2-minute visit.
- Parents home: 15:59-16:05 lamps ramp then are cut with parents in the house;
  22:30 Upstairs fades with parents upstairs.

## The seven spec questions

SQ1 acceptable but ties the glide window to `sensor_night.to` (invented).
SQ2 literal reading fine; scene-held lamps keep their 18:30 colour. SQ3
correct. SQ4 acceptable pending CHECK 3, but the fake always sends two reports
so no test shows the single-report case. SQ5 invented `cct_range` and assumes
2500-9000 K. SQ6 the implemented choice is not the conservative one: it dims
under a person; holding until 3 samples exist would be. SQ7 fine, but the same
latch is applied silently on two other paths.

## Silent guesses (no SPEC-QUESTION marker)

Re-on restore level 80; any hand in an assumed room outside hours becomes
hand_outside_hours (including dimming a lamp during its end fade, which then
stays on); a report matching the override level counts as ours; reconcile row 5
creates overrides and row 4 treats `robot` as vacant; an arrival trigger makes
the house Home for one tick; away-lamp `until` is shifted as well as the start;
own-light level is the room average; day stuck rule uses rising edges only;
60 s sustained-motion restore; lux "unchanged" is exact float equality;
per-room on_from_off timer; profile keys `hold`, `min_on`, `max` added; `owner`
defaults to `brain`.

## Change first

1. Occupancy stuck / uncertain logic and the latch loop.
2. Daylight sampling and fallback.
3. Confirm retry and ours-or-hand must respect overrides.
4. Reconcile row 5 and re-on re-derivation.
5. Invariant checks against scripted ground truth: S4, a real S1, S6 with
   random restarts, an imperfect actuator, robot and phone re-reads; sim lux
   including own light.
6. Regenerate logs and report from the committed code.

Not verified: Python 3.12 (only 3.15.1 installed); full suite not re-run.
