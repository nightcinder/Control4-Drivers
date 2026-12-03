# DLS Actuator 0.1.0 — independent review (Opus), 2026-12-02

Ran `dls_actuator_protocol` (19 passed) and `check_c4z.py` (ok, one L009
warning). c4sim runs under Lua 5.4.5 only; no Lua 5.1 on PATH.

No path moves a light without a brain command. No Lua 5.2+ syntax. Verdict:
**safe to import for a connection-only test** (Remote Log URL empty, token set,
no WATCH sent). Fix findings 1-5 before any light is watched, 6 before cutover.

## Findings

1. **MAJOR (blocker before cutover) — the server can stay down after load with
   nothing retrying it.** `driver.lua:446` treats a nil return from
   `C4:CreateServer` as success. If CreateServer raises (port still held during
   a Composer reload), `guard` (L503) records the failure and nothing retries
   until Brain Port is edited. Heartbeat keeps ticking; Status (L95-97) shows
   only Connected/Disconnected. Fix: retry on a timer; show server state.
2. **MAJOR — one unreadable light breaks SNAP and WATCH.** `snapshot()` L253
   returns `ERR LIGHT` and no `END`; `watch()` L225 rejects the whole list. One
   offline lamp blocks reconcile for the house. Not in the 9.1 grammar.
3. **MAJOR — any connection-status edge drops the brain.** L531-533 call
   `forgetClient` on every edge and ignore the state. If Director sends ONLINE
   after the first data, AUTH is wiped and the brain loops. Verify on the EA-1.
4. **MAJOR — priority lane is LIFO, and CCT cannot use it.** L370 inserts at
   index 1, so a burst for 331, 333, 335 is sent 335, 333, 331. The spec wants
   CCT immediately before the level for a lamp turned on from 0, but 9.1 allows
   no `P` on CCT, so `SET ... P` overtakes the queued CCT. Spec contradiction.
5. **MAJOR — lamp type fixed by a variable read at WATCH time.** L221: if 1110,
   1121 or 1202 is blank at WATCH, the listener is never registered, reports
   are `-` and CCT gets `ERR LIGHT` until the next WATCH. Unverified reverse
   case: whether Lutron light_v2 proxies expose a non-empty 1110 or 1202.
6. **MAJOR — Loki stream collides with the old DLS driver.** L58 label
   `driver="dls"`; beacon text `dls loaded version ...` (L67) is the old
   driver's. Both run side by side during cutover.
7. **MAJOR — no liveness check.** A half-open brain stays connected forever;
   unauthenticated silent sockets are never closed and uncounted. Add an idle
   timeout (about 30 s without a line) and a pre-auth deadline.
8. **MINOR — framing.** No `\r` stripping (L421); an empty line or a second
   AUTH gets a bare `ERR`.
9. **MINOR — the first command waits one full gap** when the queue is idle
   (L375, armDispatch).
10. **MINOR — error path.** `recordError` (L70) has no 60 s dedupe; `guard`
    (L78-80) discards the error text; `status()` writes a property on every
    queue change.
11. **MINOR — init and remote log weaker than the old driver.**
    `OnDriverLateInit` does not re-add variables; `flushRemoteLog` (L60) never
    checks the HTTP code or retries; AUTH, takeover and disconnect unlogged.
12. **MINOR — packaging.** No `PACKAGE_NAMES` entry; Brain Token is a plain
    STRING (others use `<password>true</password>`).
13. **MINOR — security.** Token compare not constant-time; no rate limit on
    guesses. Good: an unauthenticated peer cannot displace the brain; queue
    bounded to 2 x watched lights.

## Lua 5.1 behaviour differences

L150 `tostring(n)`: "40.0" on 5.4, "40" on 5.1; non-integers pass through
unrounded. L40 `%d` of `os.time()`.

## Device commands

Match the spec and the old driver (`RAMP_TO_LEVEL{LEVEL,TIME}`;
`SET_COLOR_TARGET` X, Y, MODE=1, RATE). `cctToXY` equals the old `CCTtoXY`. The
per-light kelvin clamp is gone: 1000 K is accepted, converted as 1667 K, acked.

## Tests

Priority test uses one P command; late-init test never makes CreateServer fail
or return nil; the test stubs `C4:CreateServer` itself; `wire()` clears every
handle's output. Missing: ONLINE edge after AUTH, `\r\n` input, blank LIFX
variable at WATCH, a non-P command replacing a P command, a Lutron light given
CCT, error dedupe, Lua 5.1.

## Undeclared decisions

Socket closed after `ERR AUTH`; second AUTH gets bare `ERR`; P is LIFO and a
non-P replacement loses priority; first command waits one gap and there is a
cooldown after the last; SNAP and WATCH `L` lines consume event numbers; the
counter continues across brain sessions; lamp type inferred at WATCH; feedback
values unrounded; WATCH limited by the 200-character line to about 40-50 ids;
`A` not sent at AUTH; Command Gap minimum 1 ms; Status written on every queue
change.

## Use the connection-only test to answer

1. Order of ONLINE edges against data.
2. Whether a second client is accepted while the first is open.
3. What `CreateServer` returns, and whether `C4:DestroyServer()` with no port
   is right.

Not verified: Lua 5.1 compile and run; Director socket semantics; whether
Lutron proxies expose 1110 or 1202.
