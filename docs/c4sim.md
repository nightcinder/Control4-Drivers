# c4sim: Control4 driver simulator

Logic-only simulator for driver Lua. Code is in `tools/c4sim/`.

## Run

    python tools/c4sim/run.py smoke all
    python tools/c4sim/run.py smoke room-light-helper
    python tools/c4sim/run.py commands all
    python tools/c4sim/run.py props all
    python tools/c4sim/run.py test all

Output is terse: `ok <dir>`, `ERR <dir>: <first error line>`, `warn <dir>: ...`.
Exit code is non-zero on any ERR or failed test. After 10 simulated minutes, smoke calls `OnDriverDestroyed`
and advances another minute; a timer that still fires after destroy is reported as an error.

`commands` calls every `<command>` defined in driver.xml with typed dummy parameters (`"x"` for strings, `1` for
numbers, `true` for booleans) after load. This catches a handler that throws on a parameter shape the unit tests
never used. Drivers whose ExecuteCommand comes from `drivers-common-public/global/handlers.lua` print `skip`.

`props` changes every property once, first to an alternate valid value and then to an empty string (LIST items and
numeric ranges are respected), and calls `OnPropertyChanged` for each. This catches a property handler that throws
on a value the unit tests never used.

CI (`.github/workflows/ci.yml`) runs `check_c4z --all`, the checker tests, `smoke all`, `commands all`, `props all`
and `test all` on every PR and every push to `main` (called by `publish-images.yml`), then repeats `smoke all`,
`commands all`, `props all` and `test all` under `lua5.1`, the controller's runtime (`C4SIM_LUA=lua5.1`). The same
`drivers` job runs the build-hook tests. The `bridges` job runs the `dls-presence`, `roborock-bridge`,
`smarthq-bridge`, `litter-bridge` and `shield-bridge` unit tests (Pillow is installed for the icon tests), the Moen
mock-mode integration test, `shield_nowplaying.py` (`--selftest` and tests), and `pytest` on `tools/c4-bridge`. The
`dls-brain` job runs the quick DLS brain tests. The `check` job fails unless all three pass.
The suite assumes `TZ=America/New_York` (the controller's timezone): several DLS tests pin local-clock times. CI sets it.

## Build hook

`tools/build_c4z.py` runs the smoke, the command pump and the property pump for the driver, then the whole test
suite, after its pre-flight checks. The
whole suite (not only `tests/<name>_test.lua`) is used because some drivers keep their tests under a group prefix:
the DLS tests are `dls_*`, so a name-based lookup silently skipped all of them. Success prints at most four lines.
An ERR or failed test refuses the build. No `lua` means one "skipped" line and no refusal. `C4SIM_SKIP=1` bypasses it.

## Write a test

Create `tools/c4sim/tests/<name>_test.lua`:

    local sim = require("c4sim")
    local t = require("t")
    local C4 = sim.C4

    t.test("timer fires once", function()
      sim.reset(1)
      local n = 0
      C4:SetTimer(1000, function() n = n + 1 end)
      sim.advance(1000)
      t.eq(n, 1, "fired")
    end)

    t.finish("my")

Load a driver with `sim.load_driver("drivers/x/driver.lua", {xml=..., properties={...}, before=function(s) ... end})`.
`before` runs after reset and before OnDriverInit, so bind devices and set variables there (see `tests/room_light_helper_test.lua`).

## API

`sim.load_driver`, `sim.reset`, `sim.now`, `sim.advance(ms)`, `sim.exec(cmd, params)`, `sim.set_var`, `sim.fire_var`,
`sim.bind`, `sim.last_sent`, `sim.count_sent`, `sim.queue_http(pattern, body, code)`, `sim.net_receive(binding, data)`.
Logs: `sim.sent`, `sim.props`, `sim.events`, `sim.logs`, `sim.errors`, `sim.warnings`, `sim.prints`, `sim.http`, `sim.http_timeouts`, `sim.http_cancels`, `sim.net`, `sim.ui`.

## Stubbed

- Timers, UpdateProperty, SendToDevice/Proxy, FireEvent, variable listeners, GetDeviceVariable, bindings, GetTime,
  variables, Debug/ErrorLog, Persist. Print is captured. Other `C4:Name` calls return nil and warn.
- `C4:AddTimer(interval, units, repeating)` returns an id and calls `OnTimerExpired(id)`, matching DriverWorks;
  a handler named in a 4th argument is never called. `C4:KillTimer(id)` cancels it.
- `C4:UpdatePropertyList` requires a comma-separated string, as the controller does; a table raises, so an
  uncaught table-form call fails the test instead of passing silently.
- JsonEncode/JsonDecode (pure Lua; decode errors on bad input; surrogate pairs not joined).
- Base64Encode/Base64Decode.
- urlGet/urlPost/urlPut/urlDo/urlSetTimeout/urlCancel: each request goes into `sim.http` and returns its
  ticket id. Answers come from `sim.queue_http` (Lua pattern on URL) and are delivered on `advance()`.
  For the DriverWorks bNoCache signature (`urlGet(url, headers, false, callback, options)`) the callback is
  `(ticket, data, code, headers, err)`, matching DriverWorks; the legacy context form is
  `(context, data, code, headers, err)`. `C4:urlCancel(ticket)` records the cancel in `sim.http_cancels`,
  removes a pending transfer and receives no callback (returns true if the ticket was active). An unqueued
  request gets code 0 and a warning.
- CreateNetworkConnection/NetConnect/SendToNetwork/NetDisconnect/CreateServer/DestroyServer: recorded in `sim.net`.
- SendDataToUI, UpdatePropertyList (recorded), GetControllerNetworkAddress (returns `127.0.0.1`).
- Each of these works as `C4:Name(...)` and as a global.
- `os.time()` and `os.date()` in a driver follow the simulated clock (2026-01-01 UTC plus `advance` time); `os.date`
  with no argument uses the simulated time, so a test does not need its own override.
- `pairs(Properties)` works under Lua 5.4 (`__pairs`).
- `require("drivers-common-public.*")` loads a stub when no real file is on the path. Calls return nil, and smoke
  prints `warn <dir>: stubbed common-library module X`. `CancelTimer` is a no-op global because the common timer
  module installs it.

## Known limits

- Logic only: no Composer wiring, bindings, or device behaviour.
- Control4's Lua runtime is Lua 5.1. Code targets 5.1 and 5.4; locally the tests default to `lua` (often 5.4), `check_c4z.py` compiles every driver with `luac5.1` when installed, and CI runs `smoke`, `commands`, `props` and `test all` on both 5.4 and `lua5.1`.
- Url and network argument orders follow the usual DriverWorks layout. Check the SDK before relying on exact signatures.
- driver.xml is the sibling file unless `opts.xml` is given.
