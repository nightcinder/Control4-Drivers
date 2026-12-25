STATUS: judge 263/263, suite 271 passed 3 failed, presence 27

# Fix round 3: spec v4.3 (OR16, OR18, curtains)

Product code only. No tests, judge or docs edited; no git writes. `check_public.py`: 0 findings.

## Built
- **OR16 restart.** Saved state supplies only running timers and holds. Real light levels and live sensor presence still decide lit or not.
  - Lights on, no presence, saved off delay (`clearing`, its start and length) still running: the room stays `clearing` with holds kept. A PIR rise returns it to `people`. The vacancy fade follows at the original deadline. (`Brain._saved_clearing`, `OccupancyManager.start_room/_settle_room`.)
  - Expired while down, no off delay saved, lights off, or unreadable file: the v4.2 result.
  - Fallback mode and its start are saved (`RoomPersistedState.fallback_since`). At the 30 s start-up ceiling a room saved in fallback resumes fallback at once, with no new grace (`PresenceCore.expect_fallback`).
  - Shadow keeps no file. The runtime hands its in-memory `PersistedState` to a rebuilt brain (`Runtime._make_brain`); a new process starts fresh.
- **OR18.** In shadow, `reconcile_light` does nothing for a light that already has a virtual last command, so a reconnect SNAP never makes a hand hold. The first-start reconcile still runs.
- **Curtain module** (`dls/curtains.py`, spec 7.6, OR17, OR19).
  - Config: top-level `curtains:` (`facing_deg`, `open_at`, `close_at`, `glare_threshold`, `glare_position`, DLS 1 defaults). `open_level` / `closed_level` are rejected with `RemovedKeyError`. A bad curtain is refused into `config.alerts`. `close_at` must be later than `open_at` all year.
  - Target: hand hold, then night closed, then glare, then open. Glare is `cos(az - facing) * cos(el) * DNI / 1000`, sun at least 3 degrees up and in front. It trips at the threshold and releases under 0.8x. DNI is 1000 when Open-Meteo data is missing or older than 6 h.
  - Sent only when the target differs from the last sent. No cooldown, minimum change or cap.
  - Level is sent 1:1 (`OPEN` 100, `CLOSE` 0, else `SET_POSITION`).
  - Hand move: a report that changed, arrived more than 30 s after the last send, and is more than 5 points from the last level sent. It holds to the next `open_at` / `close_at`. At the boundary the target is sent at once, even if equal.
  - Gate: main Automation and Curtain Automation (default Off, `CurtainAutomationEvent`). A queued command is dropped when Automation turns off or the link drops.
  - Persistence: last sent target and time, hold end, glare state (`PersistedState.curtains`). Written on the send receipt (`CurtainSentEvent`) and on hold start or end, not when queued.
  - Shadow: the module runs ignoring the switches, queues nothing, logs `would=1` commands. No state file.
  - Loki `curtain` stream (`BrainLog`): target changes with reason, commands, hand moves, hold ends, and a per-minute reading with glare index, DNI and sun position. Curtains are named, never numbered.
  - `house.yaml`: Den West and Lounge as placeholders (270 degrees, DLS 1 defaults). The port task replaces them.

## Choices
- Curtain command and event names follow the judge's proposed boundary (`CurtainReportEvent`, `CurtainSentEvent`, `CurtainAutomationEvent`, `CurtainCommand` with `kind`, `curtain`, `seq`, `value`). Curtain `seq` shares the light counter.
- In shadow a curtain move is logged (`hand_move held=0`), never held: nothing is sent and DLS 1 may be driving it (OR18 spirit).
- The first report after a start is the baseline; a hand move while DLS was down is not detected, only a later change.
- Hand moves are detected only while the gate is open. A move while Curtain Automation is Off starts no hold.

## Suite: 3 failures, stale under OR16
`tests/test_scenarios.py::test_upstairs_restart_holds_until_fallback[wake-ramp|june-hours-ramp|december-hours-ramp]` passed on the prior tree. They restart a room that was already in fallback and expect a new 3 min grace (no SET until restart + 3 min). The room now resumes fallback at the 30 s ceiling and sends its assumed-room SET at restart + 30 s. That is spec 4.3 step 5 and judge J21 c-f ("saved fallback started a new grace period" is the red case). Both cannot hold; the tests need the owner's ruling, not a code change. All other 271 brain tests pass, including `test_scenario_december_workday`.

## Untested or not built
- **No curtain wire protocol.** Protocol 1 has no curtain line, so `ActuatorLink.send` drops curtain commands with one log line, sends no receipt, and the actuator sends no curtain reports. Live curtains cannot move yet. Needs the actuator-side line and a `CurtainReportEvent` parser. Shadow is unaffected.
- Nothing wires the Curtain Automation switch to the brain at runtime, so it stays Off.
- The sim (`sim/world.py`) does not model curtains; it would choke on a curtain command only if Curtain Automation were on.
- Curtain behaviour is judged by simulated clock and queue only. No hardware, no Control4, no SwitchBot.
- Judge ran in the judge venv at 263/263. Presence tests (27) pass. `.tmp-full5/` is still untracked and left alone.
