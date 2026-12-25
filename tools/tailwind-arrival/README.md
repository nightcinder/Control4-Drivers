# Tailwind arrival trigger

Polls the Tailwind iQ3 garage door controller on the LAN (local API, no cloud) and calls the
dls-presence `/arrival` endpoint (`reason: "tailwind-close"` or `"tailwind-open"`) when a garage
door changes state. DLS 2 forces HOME for 15 minutes only when the debounced house state is AWAY,
which covers the phone's slow return to home Wi-Fi after Android Auto. A door open or close while
leaving (house HOME or in the 5-minute Away debounce) is ignored.

## Setup

1. Put `TAILWIND_IP=<iQ3 LAN address>` and the 6-digit Local Control Key from
   web.gotailwind.com (`TAILWIND_TOKEN=`) into the automation-pollers secrets env file
   (`secrets/tailwind.env` in the stack folder).
2. The same file needs `ARRIVAL_TOKEN` matching `dls-presence.env`.
3. The container is `tailwind-arrival` in the `automation-pollers` Portainer stack. It mounts
   this directory at `/app`, the env file at `/run/tailwind.env`, and talks to
   `http://dls2-presence:8733/arrival` on the `monitoring` network.
4. The script re-reads `TAILWIND_TOKEN` while it is empty, so adding the key does not need a
   container restart.

Test: `docker logs -f tailwind-arrival` while opening and closing the garage door. An open edge
logs `door1: close -> open` and the arrival POST result (`{"ok": true, "action": "submitted"}`).
`OPEN_TRIGGER=1` (default) fires on the open edge; set 0 to use only the close edge. A 20 s cooldown
stops the open+close pair firing twice.

dls-presence records `submitted` with a per-request id at once. A second event-log row with the same id
then gives the result:

- `forced`: DLS 2 forced HOME.
- `ignored:<why>`: the request changed nothing.
- `no_outcome`: dls-presence got no decision from DLS 2 within 60 s (sooner if 256 newer requests were
  waiting). It claims no forced HOME, and does not prove HOME was not forced.

A decision that arrives too late is still recorded as `forced` or `ignored:<why>` (source `dls2`, same
id) beside `no_outcome`, and is the one that counts. A `submitted` row with no second row has no outcome
in the event log: dls-presence stopped within those 60 s, or could not write the row (look for the id in
the service log).

The dls-presence side: `POST /arrival` with `X-Arrival-Token`; `GET /state` returns the current
household state and `last_arrival` (the last forced `/arrival`). The endpoint is on the DLS 2
instance's freshness port (`FRESH_PORT`, default 8733), token-protected.
