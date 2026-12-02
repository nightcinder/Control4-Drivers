# DLS 2 decision core — build brief (stage 1: simulation only)

You are building the first stage of DLS 2. The full specification is
`docs/dls2-brief.md` (version 4). Read all of it before writing anything.

## What this stage is

The **decision core** of the brain (spec sections 4 to 8, plus the "ours or a
hand" and reconcile rules of 9.2 and 9.3) as a pure Python package, and a
**simulator** that runs it against a fake clock, fake sensors and a fake
actuator. No network, no ESPHome, no Control4, no sockets, no threads. Nothing
in this stage can touch a real light.

The purpose is to find faults in the specification by running it. Three prose
audits each found faults; the scenario runs are how the rest are found.

## Hard rules

1. Work only inside `tools/dls-brain/`. Do not edit any other file in the repo,
   including the spec.
2. Branch `dls2-core` is already checked out. Commit there. Never push, never
   switch branch, never create worktrees.
3. The code must run on Python 3.12 (the production container). This machine
   has Python 3.15.1, so use nothing newer than 3.12. Standard library plus
   `pyyaml`, `astral` and `pytest` only. Pin exact versions in
   `requirements.txt`. Use a virtualenv at `tools/dls-brain/.venv` and add it
   to a `.gitignore` in this folder.
4. **Do not guess.** Wherever the spec does not determine a behaviour, or two
   parts of it disagree, do NOT invent a rule silently. Add an entry to
   `SPEC-QUESTIONS.md` (section number, the scenario with times and levels,
   the options) and implement the most conservative option: the one that sends
   the fewest commands and never turns a light off or down under a person.
   Mark that code with a comment `# SPEC-QUESTION n`.
5. All remembered state must be one of the rows in spec section 5. If you find
   you need state that is not in that table, that is a spec question (rule 4),
   not an implementation detail.
6. Every command the core emits carries exactly one transition type from the
   table in spec section 7. The sender is the only code that chooses fade
   times.
7. No wall-clock calls (`time.time`, `datetime.now`) anywhere in the core. Time
   is always passed in.

## Layout

```
tools/dls-brain/
  dls/config.py       load and validate the YAML of spec section 10 (include that YAML as config/house.yaml)
  dls/curve.py        anchors, time grammar, list-order resolution, interp, wrap rule (4.1)
  dls/daylight.py     estimate, factor, fallback, on-from-off timer, min_on floor (4.2)
  dls/occupancy.py    room record and its states incl. clearing and uncertain; assumed rooms; presence latch; wake; arrival; robot (8)
  dls/override.py     scope, end conditions, held off delay, night glide, grace snapshot (6)
  dls/model.py        desired(light, now)
  dls/sender.py       transition table, drift step, 60 s split, dead band, do-not-send-blind, confirm, colour (7)
  dls/feedback.py     ours-or-hand for Lutron and LIFX, scene window, reconcile (9.2, 9.3)
  dls/state.py        the section 5 table; save and load as JSON (atomic write)
  dls/brain.py        ties the above together: step(now, events) -> commands
  sim/actuator.py     fake actuator: Lutron lights report the target once at command time; LIFX lights report target and ramp progress each second; 60 s fade ceiling; can drop or delay a report on request
  sim/world.py        fake clock, sun times from astral for latitude 40.80, longitude -81.52, scripted sensor and house events
  sim/run.py          runs a scenario file, writes a CSV log of every command and every light level per minute
  scenarios/*.yaml    the scripted days below
  tests/              pytest
```

## Scenarios (spec section 14) — each must run and be checked

1. `december_workday`: 2026-12-02. Wake ramp upstairs from 06:15. Owner leaves
   07:30 (house Away after the debounce). Robot cleans the laundry at 10:00 for
   20 minutes. Owner arrives 17:30. Living Room occupied from 17:31. Dinner
   scene at 18:30 (lamps per config; Lutron ceilings move themselves to 60 as
   the keypad's own action). Living Room sensors clear 18:32 to 19:00 (kitchen).
   Back at 19:00. From 22:50 to 23:45 presence with no motion evidence. 23:45
   Living Room clears, owner upstairs.
2. `june_saturday`: 2026-06-20, weekend. Owner home all day, Living Room
   occupied 09:00 to 01:00 with breaks under 5 minutes. Lux high from 10:00;
   drops to dark values 15:00 to 15:20 (storm); returns; falls at dusk. Sunset
   is after 21:00.
3. `night_visit`: 2026-12-03 03:00. Living Room occupied 2 minutes, then clear.
4. `parents_home`: 2026-12-02 evening. Owner's phone Away from 16:00 to 23:59.
   Living Room occupied 17:00 to 20:00, then clear (they go upstairs, no
   sensor). A hand turns the guest lamp 482 to 70 at 19:10.

Each scenario is also run with a **brain restart** injected at three fixed
minutes chosen to land mid-ramp, mid-drift and mid-clearing: save state, throw
the brain object away, build a new one from the state file, reconcile against
the fake actuator, continue.

## Checks (as pytest assertions over the logs)

Spec section 1, rules S1 to S7, exactly as defined there. In addition:

- no command is ever sent to an overridden light except the ones section 6 allows;
- a restart changes the command stream by at most delay (S6);
- every remembered value used after a restart came from the state file;
- unit tests for curve resolution on the 21st of every month, workday and
  weekend, including the June order case, and for the drift step from 1 to 45.

## Deliverables

- The package, scenarios and tests, committed on `dls2-core`.
- `SPEC-QUESTIONS.md`: every ambiguity or contradiction found. This is the most
  valuable output. An empty file would be surprising.
- `BUILD-REPORT.md`: what was built, `pytest` output summary (counts, failures
  quoted), each scenario's notable moments (times and levels where something a
  person might notice happens), and anything not done.

Do not claim a test passes unless you ran it and it passed. If something does
not work, say so in the report.
