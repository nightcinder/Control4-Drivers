STATUS: judge 278/278, c4sim 31/52, suite 275 passed 0 failed, presence 27

# Fix round 4: curtain amendment and actuator curtain wiring

Product code and the actuator driver only. No tests, judge, c4sim tests or docs edited. No packages, no git writes, no controller contact. `check_public.py`: 0 findings.

Counts:
- Judge (judge venv): 278/278, up from 262/278.
- c4sim: J30 `actuator_curtain_protocol` 7/7, `dls_actuator_r4` 3/3, `dls_actuator_protocol` 21/42. The 21 failures are only the version string; see below.
- Suite: the full run gave 274 passed and 1 failed. `tests/rt/test_runtime.py::test_wire_feedback_rate_logs_every_minute_and_resets` uses a config stub with no `curtain_ids`. I fixed the runtime to tolerate that (`getattr`). Then `tests/rt` and `tests/judge_rt` were re-run (109/109) and the judge was re-run. The full 19 min suite was not run again after that one-line fix.
- Presence: 27 passed.

## Built
- **Curtain module** (`dls/curtains.py`, spec 7.6):
  - Hand move: a report of exactly 0 or 100 that differs from the current target and comes outside the 60 s guard after a send receipt. Everything else is feedback: levels 1-99, a report equal to the target, a report inside the guard, an unchanged report, the first report (baseline), and any report while no target exists yet. The 30 s window and the 5-point margin are gone.
  - Weather wait: after a process start (the module's first step), nothing is sent until the first Open-Meteo reading. The reason logged is `weather_wait`. If no reading arrives within 6 h of the start, clear-sky DNI applies. Clear-sky still applies to data older than 6 h. A same-process rebuild gets the retained sample through the runtime replay, so it does not wait.
  - Restart: a hold that ended while down clears the saved last-sent level, so the target is re-sent once weather arrives, even if it is equal.
  - Curtain Automation: an Off-to-On edge clears each last-sent level. The first switch report after a start is not an edge. Off clears pending commands.
  - Pending command: one per curtain. It is recorded as sent at the receipt and expires after more than 2 min. It is cleared on ERR (`CurtainRefusedEvent`), on a link drop, on Automation off and on Curtain Automation off. A late receipt for a cleared command is ignored.
  - The gate also stays closed from a link drop until the next reconcile SNAP, so nothing is queued into a dead link.
  - Invalid reports are logged as `report_ignored reason=invalid_level`: non-numeric, outside 0..100, or bool. `-` (unknown) resets the baseline.
- **Brain**: routes `CurtainRefusedEvent`, and `AckEvent`s for curtain seqs, to the module. `link_down` and `link_up` are wired. The loader accepts the curtain `id` (a positive int). `HouseConfig.curtain_ids` maps id to name.
- **Link** (`dls2rt/link.py`, 7.7). With curtains configured, the link sends one `PING` after `A` and reads up to the `PONG`. A `C on|off` line in that window marks the actuator curtain-capable, without a timer.
  - Capable actuator: the link sends `CWATCH <ids>` after the WATCH lines on every AUTH. It sends `CUR <seq> <id> OPEN|CLOSE|<level>`. `OK` for a curtain seq becomes `CurtainSentEvent`, and `ERR` becomes `CurtainRefusedEvent`. `CL` lines become `CurtainReportEvent` and count in the shared sequence. `C` lines become `CurtainAutomationEvent`, and the session's value is sent at the reconcile END.
  - No `C` line, or `CWATCH` refused: no `CWATCH` and no `CUR` are sent. The link logs "curtain commands not sent" once per session and sends `CurtainAutomationEvent(False)`.
  - Session end: the link's curtain seqs are forgotten, and the brain's `LinkDownEvent` clears the module's pending command.
  - Without curtains configured, the wire is exactly as before, so the old link tests pass unchanged.
- **Actuator** `drivers/dls-actuator` **0.3.1** (the Lua header, `DRIVER_VERSION`, the XML description and the `Driver Version` default all agree):
  - Property: "Curtain Automation" (LIST Off/On, default Off).
  - Commands: "Curtain Automation On" and "Curtain Automation Off". Each changes the property through `C4:UpdateProperty`. Both descriptions use NAME once and have no params.
  - AUTH replies `OK`, then `A`, then `C`. A `C <on|off>` line is sent on every switch change.
  - `CWATCH` replaces the curtain set and its listeners, and replies `OK` plus one `CL` per curtain.
  - `CUR` checks in this order: `OFF`, `COFF`, `RANGE` (a level outside 1-99), `CURTAIN`. It goes through the existing send queue and command gap. The proxy gets `OPEN`, `CLOSE` or `SET_POSITION {POSITION}`, and `OK <seq>` goes out when it is sent.
  - Switching Curtain Automation off rejects queued CURs with `COFF`. Automation off rejects them with `OFF`. Session end drops them silently.
  - `CL n id level` uses the shared counter. The level is passed through rounded, or `-` if it is not a number. `SNAP` lists the L lines, then the CL lines, then END.
  - The level variable is `CURTAIN_LEVEL = 1001` (the c4sim fixture). Which variable it really is remains the port task.
- `house.yaml`: a comment that each curtain needs its Control4 `id` (port task). No ids were added, so live curtains stay unwired until then.

## Choices
- A report that arrives while a command is pending (sent but no receipt yet) is feedback. A real hand move in that short window is missed, rather than risk a false hold.
- Pending expiry is strictly more than 2 min, because the J29 invalid-CL case receipts a command at exactly +2 min. A command is retried on the next tick after that.
- The version is 0.3.1 (a patch bump, per CLAUDE.md). The minor was not raised because no one asked for that.

## Stale tests / conflicts (owner ruling needed)
- `tools/c4sim/tests/dls_actuator_protocol_test.lua` hardcodes `"0.3.0"` in 21 asserts: the AUTH reply, the Loki stream version and the Driver Version property. With `DRIVER_VERSION` temporarily set back to 0.3.0, the suite passes 42/42, including the new `C` line. So the only conflict is between the required version bump and those literals, and the test needs updating.
- `check_c4z.py dls-actuator`: Lua syntax, sandbox APIs and the command and param checks pass. Two checks fail: the XML `<version>` and `<modified>` were not bumped, and the source no longer matches `c4z/dls-actuator.c4z`. `build_c4z.py` sets those fields, and this round did not allow building a package. The L009 warning (`GetDriverConfigInfo`) was already there before this round.

## Untested
- The actuator ran only in c4sim. It has not been imported into Composer and has not been tested on hardware. The curtain proxy level variable and the `OPEN`/`CLOSE`/`SET_POSITION` behaviour on the real SwitchBot proxies are unconfirmed.
- The live link has only been run against scripted peers. house.yaml has no curtain ids, so nothing on the wire changes until the port task adds them.
- `sim/world.py` still does not model curtains.
- A curtain `id` that collides with a light id is not rejected by the loader.
