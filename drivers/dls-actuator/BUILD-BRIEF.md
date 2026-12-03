# DLS Actuator driver — build brief

Build a new, small Control4 DriverWorks (Lua) driver, "DLS Actuator", version
0.1.0. It is the thin half of DLS 2. The specification is `docs/dls2-brief.md`:
read sections 3, 7 (only the parts about the queue, priority lane and 60 s
limit), 9 and 11 in full. The driver executes level and colour commands,
reports light changes and keypad scenes, and decides nothing. It holds no room
configuration.

## Hard rules

1. Write only inside `drivers/dls-actuator/` and `tools/c4sim/tests/` (new files
   named `dls_actuator_*_test.lua` only). Do not edit any existing file.
2. **Do not run any git command that writes** (no add, commit, checkout, stash,
   branch, push). Another agent is working in this same clone on other folders.
   Leave your files uncommitted.
3. No network access is needed. Do not contact any device or controller.
4. No private data: no real IP addresses, tokens, names or home paths in any
   file. Use placeholders.
5. **Do not guess.** Where the spec does not determine a behaviour, or
   contradicts itself or the existing drivers, write an entry in
   `drivers/dls-actuator/SPEC-QUESTIONS.md` (section, scenario, options) and
   implement the most conservative option (do nothing, reply ERR). Mark the
   code `-- SPEC-QUESTION n`.
6. The driver must never act on its own: with no brain connected it sends no
   command to any light.

## What to learn from the repo first

- `drivers/daylight-lighting-scheduler/` (the driver being replaced): how it
  declares properties, commands, events and the TCP server in XML and Lua; its
  load-safety pattern (`OnDriverLateInit` in `pcall`, every `C4:UpdateProperty`
  in `pcall`); `RAMP_TO_LEVEL` and `SET_COLOR_TARGET` usage; the kelvin-to-xy
  function; the send queue; `OnWatchedVariableChanged`; `OnDriverDestroyed`.
  Reuse these patterns. Do not copy its scheduling, hold or presence logic.
- `docs/composer-update-notes.md`: packaging rules (file name, version labels,
  `driver.xml` must start with `<devicedata>`, `C4:UpdateProperty`).
- `tools/check_c4z.py` and `tools/build_c4z.py`: the pre-flight checks the
  driver must pass. Command descriptions use NAME once and each PARAMn once.
- `tools/c4sim/`: the Lua simulator and how the existing `dls_*_test.lua`
  suites drive a driver. Your tests use it the same way.

## The driver

- Protocol exactly as spec section 9.1: one TCP server (property "Brain Port",
  default 8732), newline-terminated lines, max 200 characters, `AUTH` first
  (property "Brain Token"; empty token rejects everything), then `WATCH`,
  `SET`, `CCT`, `SNAP`, `PING`; pushes `L`, `S`, `A` lines to the connected
  brain. One brain connection at a time; a new authenticated connection
  replaces the old one.
- Event counter `<n>` from 1 per driver load; boot id = load time in seconds.
- `WATCH` replaces the watched set, registers variable listeners (1001 for all
  lights; also 1110, 1121, 1202 for lights that have them), unregisters the
  rest, and sends one `L` line per watched light. `L` carries level, and for
  lights with those variables target, kelvin and ramp time left, else `-`.
- `SET` and `CCT`: validate range (`level` 0-100, `ms` 0-60000, kelvin within
  1000-20000 before the lamp's own clamp) and that the light is watched; queue
  the device command; reply `OK <seq>` when it is actually sent to the device.
  A newer command of the same kind for the same light replaces a queued one,
  and the replaced one is answered `ERR <seq> REPLACED`. `P` puts a command at
  the front of the queue. Gap between device commands: property "Command Gap
  (ms)", default 100.
- Keypad scenes: a driver command `ApplyScene` with params ROOM and SCENE
  (same names as the old driver, so Composer programming can be re-pointed).
  It only pushes `S <n> <room> <scene>` to the brain. With no brain connected
  it does nothing and records that in "Last Error".
- Automation switch: property "Automation" (On/Off) plus commands "Automation
  On" and "Automation Off"; pushes `A on|off`; `PING` answers `PONG on|off`.
  The switch does not block `SET` in the driver (the brain honours it).
- Read-only properties: Driver Version, Status (connected or not, watched
  count, queue length), Last Error. Variables `HEARTBEAT` (every 5 minutes)
  and `LAST_ERROR`, same formats as the old driver.
- Optional remote log to Loki, same property and body format as the old driver
  ("Remote Log URL", empty by default), including the version beacon line.
- Load safety, timers and teardown per spec section 11.

## Tests (c4sim)

At least: auth (good, bad, empty token, command before AUTH); line too long;
WATCH replace and listener bookkeeping; SET range and unwatched errors; queue
order, gap, priority lane and REPLACED; CCT; SNAP; L push on a variable change
with the event counter; ApplyScene with and without a brain; Automation switch;
second connection replaces the first; driver reload resets the counter and
forgets WATCH; a Lua error inside a handler does not kill the server; no light
command is ever sent without a brain command.

## Deliverables (all inside the two allowed folders)

- `drivers/dls-actuator/` with the driver XML and Lua, named and structured
  like the other drivers in this repo so `tools/build_c4z.py` can package it.
- The c4sim test files.
- `drivers/dls-actuator/SPEC-QUESTIONS.md`.
- `drivers/dls-actuator/BUILD-REPORT.md`: what was built; the exact commands
  you ran for `check_c4z.py` and the c4sim tests and their real output summary;
  anything not done. Do not claim a test passes unless you ran it and saw it
  pass. If a tool could not be run in your sandbox, say so.
