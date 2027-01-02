# Protect arrival trigger

UniFi Protect garage-camera vehicle detection -> dls-presence `/arrival` (`reason: "protect-garage"`).
This is the local equivalent of Tailwind's auto-open: the car actually entered the garage, so a manual
door open with no car does not force HOME. It fired at 17:34:00 on 2026-11-17 (person+vehicle, score 94),
84 seconds before Life360 reported HOME. DLS 2 forces HOME for 15 minutes only when the debounced
house state is AWAY, so a car leaving while HOME (or during the 5-minute Away debounce) is ignored.

`/arrival` replies `{"ok": true, "action": "submitted"}` and at once logs and records `submitted` with a
per-request id. A second event-log row with the same id then gives the result:

- `forced`: DLS 2 forced HOME.
- `ignored:<why>`: the request changed nothing.
- `no_outcome`: dls-presence got no decision from DLS 2 within 60 s (sooner if 256 newer requests were
  waiting). It claims no forced HOME, and does not prove HOME was not forced.

A decision that arrives too late is still recorded as `forced` or `ignored:<why>` (source `dls2`, same
id) beside `no_outcome`, and is the one that counts. A `submitted` row with no second row has no outcome
in the event log: dls-presence stopped within those 60 s, or could not write the row (look for the id in
the service log).

## Setup

- `secrets/protect.env` (mode 0600) on the Docker host: `PROTECT_URL`, `PROTECT_USER`, `PROTECT_PASS`
  (a UniFi OS user with Protect access; the unpoller user works), `PROTECT_CAMERAS=Garage`,
  `ARRIVAL_URL=http://dls2-presence:8733/arrival`, `ARRIVAL_TOKEN` (same as dls-presence.env).
- Container `protect-arrival` in the `automation-pollers` Portainer stack; it polls the Protect
  events API every 3 s and posts once per vehicle event (60 s cooldown).
- Test without firing: `python3 protect_arrival.py --test --minutes 60` (prints matching events).
- The Garage camera (G5 Bullet) sees a car inside; the Driveway camera (G4 Pro) sees any car on
  the drive. Neither model does license-plate recognition, so this identifies a vehicle, not a plate.
- The Tailwind watcher is now a close-edge fallback only (`OPEN_TRIGGER=0`); the Protect event is
  the primary arrival signal.
