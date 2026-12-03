# DLS Actuator 0.2.0 Round 2

The working-tree release is based on commit `13c0047`. The package is `c4z/dls-actuator.c4z` and its XML update version is 2. The Lua header and constant, XML description, and Composer Driver Version property all show 0.2.0. The build's version planner advanced the integer version using a temporary archive of the 0.1.0 source.

The actuator now implements the v5 framing, authentication deadlines and idle timeout, WATCH+, partial feedback and colour-range reports. It retries a failed server bind every 30 seconds and exposes the listener state in Status. Device commands use FIFO priority and normal lanes with immediate idle dispatch, gap enforcement across reconnects, and cancellation when the session or watched membership ends. The actuator sends a light command only on an authenticated SET or CCT. It rechecks colour feedback and range before dispatch.

Late init retries early variable and version-property setup. The actuator has its own Loki stream and version beacons, retains failure text and suppresses duplicate error writes for 60 seconds. The existing review's absolute file links now use relative paths.

## Actuator faults from spec §14

| # | Fault | c4sim regression |
|---|---|---|
| 1 | A nil or failed bind leaves the server down | `R2-01` checks the unbound Status and exact 30-second retries after nil and throw. |
| 2 | An unreadable light aborts WATCH or SNAP | `R2-02` checks the full mixed batch, `END` and feedback recovery. |
| 3 | An ONLINE edge drops the brain | `R2-03` checks that ONLINE and another handle's disconnect preserve queued work, and the brain's OFFLINE drops it. |
| 4 | Priority reverses arrivals and excludes CCT | `R2-FIFO` checks a SET-only burst. `R2-04` checks priority CCT before its SET, then another priority SET and a normal SET. |
| 5 | A blank optional read at WATCH permanently disables it | `R2-05` checks later LIFX feedback and first range push. `R2-OPTIONAL` checks SNAP re-probing and listener recovery after an initial refusal. |
| 6 | The Loki stream and beacon collide with the old driver | `R2-06` decodes the POST and checks the label, timestamp and beacon. |
| 7 | Silent clients remain connected | `R2-07a` checks the four pre-auth slots and 5-second deadline. `R2-07b` checks the 30-second brain timeout, PING refresh and continued WATCH state after reconnect. |
| 8 | CRLF and empty lines break framing | `R2-08` checks CRLF, ignored empty lines and bare `ERR` on repeated AUTH. The existing line-limit test checks the 200-byte boundary and stream closure. |
| 9 | Idle dispatch waits and timer failure misorders replies | `R2-09a` checks the send timestamp. `R2-09b` checks the sent command's ACK, queued `BUSY` replies and retained gap after a failed timer. |
| 10 | Errors lose their text and repeat | `R2-10` checks preserved text and JSON escaping, deduplicated Composer and Loki writes, and a fresh write after 60 seconds. |
| 11 | Feedback prints decimals across Lua runtimes | `R2-11` checks integer output, half-up rounding, invalid feedback and string callback IDs. |
| 12 | AUTH omits Automation | `R2-12` checks `A on` between the AUTH reply and the next PING reply. |
| 13 | Token is visible and the package name lacks a map entry | `R2-13` checks the password property. The archive check verifies the actual `dls-actuator.c4z` filename and both bundled files. |

Opus majors 1–7 map to spec faults 1–7. Hydrogen majors are covered as follows.

| # | Finding | c4sim regression |
|---|---|---|
| 1 | Priority order | `R2-FIFO` and `R2-04`. |
| 2 | Idle delay and timer failure ordering | `R2-09a` and `R2-09b`. |
| 3 | Missing LIFX subscriptions | `R2-05` and `R2-OPTIONAL`. |
| 4 | Protocol responses and colour ordering | `R2-02`, `R2-04`, `R2-08`, `R2-WATCH-PLUS` and `R2-RANGE`. |
| 5 | Weak or missing coverage | `R2-REVIEW5` checks listener rollback on a failed removal. `R2-INIT` checks startup retry and persisted Last Error. `R2-LOKI` checks HTTP failure retry and daily beacons. The takeover test checks the previous handle's output separately. Expanded tests cover optional read throws and scene length, control characters and TCP send failure. |

## Verification

- All **22 new cases** were checked against the 0.1.0 Lua and XML read from HEAD into a temporary directory. All 22 failed there. The initial 20-case run before driver edits also passed all 19 original cases.
- `python -B tools/c4sim/run.py test dls_actuator_protocol` passed **41 of 41** on Lua 5.4.5.
- `python -B tools/build_c4z.py dls-actuator` passed smoke, property, and command checks and **479 repository c4sim tests**. The archive contains Lua and XML byte-for-byte identical to the working source.
- `python -B tools/check_c4z.py drivers/dls-actuator` passed with the existing L009 warning for `C4:GetDriverConfigInfo`.
- `python -B tools/check_public.py` and the scan of all actuator files and the test suite passed with zero findings.

## Remaining verification

- Composer import, Director and physical light tests are untested. Lua 5.1 was unavailable here. CHECK 9 still needs the actual encoding of variable 1300. CHECK 10 needs the Director status vocabulary and timing, silent-socket admission, and the server API return values. CHECK 11 needs the controller's Lua version. See [SPEC-QUESTIONS.md](SPEC-QUESTIONS.md).
- The brief's edit scope excludes the shared `PACKAGE_NAMES` table. The builder's existing default already produces the specified `dls-actuator.c4z` filename.
- Git operations were read-only.

EXIT 0
