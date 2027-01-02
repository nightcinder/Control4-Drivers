local sim = require("c4sim")
local t   = require("t")
local C4  = sim.C4

local CTRL_LUA = "drivers/unifi-controller/UniFi_Controller_driver.lua"
local CTRL_XML = "drivers/unifi-controller/UniFi_Controller_driver.xml"

local function has(s, needle)
  return type(s) == "string" and string.find(s, needle, 1, true) ~= nil
end

-- Fake UniFi console for parent power-cycle tests. PUT failures can be injected per attempt number
-- (1 = the cycle's OFF, 2 = the first restore ON, ...). fail_puts[n] can be:
--   * nil / false: success
--   * a number: that HTTP failure code, console state unchanged
--   * a table: { code = number, err = string, errCode = number, apply = boolean, delay_ms = number }
--     apply=true changes the console state even when the reply fails (a console-applied write whose
--     reply timed out or returned 5xx); delay_ms defers the reply callback (PUT still "in flight").
local function with_cycle_console(opts, fn)
  opts = opts or {}
  local start_on = opts.start_on
  if start_on == nil then start_on = true end
  local con = {
    override = start_on, relay = start_on, outlet2 = true,
    puts = 0, attempts = {}, polls = 0,
    fail_puts = opts.fail_puts or {}, lag_ms = opts.lag_ms or 0,
    login_fail = false,
  }
  local base_props = {
    Host = "198.51.100.10", Port = "443", ["Controller Type"] = "Auto",
    Username = "admin", Password = "secret", Site = "default", ["Poll Interval Seconds"] = "30",
  }
  local get, put, post = C4.urlGet, C4.urlPut, C4.urlPost
  C4.urlPost = function(self, url, ...)
    if con.login_fail then
      if string.find(url, "/api/auth/login", 1, true) then
        sim.queue_http("/api/auth/login", "", 401)
      else
        sim.queue_http("/api/login", "", 401)
      end
    else
      sim.queue_http("/api/auth/login", '{"unique_id":"u1"}', 200, { ["Set-Cookie"] = "TOKEN=tok123; Path=/" })
    end
    return post(self, url, ...)
  end
  C4.urlGet = function(self, url, ...)
    if string.find(url, "/stat/device", 1, true) then
      con.polls = con.polls + 1
      sim.queue_http("/stat/device", string.format(
        '{"data":[{"_id":"dev1","model":"USPPDUP","name":"Rack PDU",' ..
        '"outlet_table":[{"index":1,"name":"Modem","relay_state":%s},{"index":2,"name":"AP","relay_state":%s}],' ..
        '"outlet_overrides":[{"index":1,"name":"Modem","relay_state":%s},{"index":2,"name":"AP","relay_state":%s}]}]}',
        tostring(con.relay), tostring(con.outlet2), tostring(con.override), tostring(con.outlet2)), 200)
    else
      sim.queue_http("/rest/user", '{"data":[]}', 200)
    end
    return get(self, url, ...)
  end
  C4.urlPut = function(self, url, body, ...)
    local decoded = C4:JsonDecode(body)
    local states = {}
    for _, e in ipairs(decoded.outlet_overrides) do states[e.index] = e.relay_state end
    con.puts = con.puts + 1
    local idx = con.puts
    con.attempts[#con.attempts + 1] = { n = idx, states = states, t = sim.now_ms }
    local raw
    if type(con.fail_puts) == "function" then
      raw = con.fail_puts(idx, states, con)
    else
      raw = con.fail_puts[idx]
    end
    local spec
    if type(raw) == "table" then spec = raw elseif raw then spec = { code = raw } end
    local is_success = spec == nil or tonumber(spec.code) == 200
    local apply
    if spec == nil then apply = true
    elseif spec.apply ~= nil then apply = spec.apply
    else apply = is_success end
    if apply then
      con.override = states[1]
      con.outlet2 = states[2]
      if con.lag_ms > 0 then
        local relay = states[1]
        C4:SetTimer(con.lag_ms, function() con.relay = relay end)
      else
        con.relay = states[1]
      end
    end
    local respBody, respCode, respHeaders, respErr, respErrCode
    if spec == nil then
      respBody, respCode = '{"meta":{"rc":"ok"}}', 200
    elseif is_success then
      respBody, respCode = spec.body or '{"meta":{"rc":"ok"}}', tonumber(spec.code) or 200
      respHeaders, respErr, respErrCode = spec.headers, spec.err, spec.errCode
    else
      respBody = spec.body or ""
      respCode = spec.code
      if respCode == nil then respCode = spec.err and 0 or 500 end
      respHeaders, respErr, respErrCode = spec.headers, spec.err, spec.errCode
      con.last_error = spec.code or spec.err or raw
    end
    if spec and spec.delay_ms then
      local handler = select(3, ...)
      C4:SetTimer(spec.delay_ms, function()
        if type(handler) == "function" then
          handler(nil, respBody, respCode, respHeaders or {}, respErr)
        end
      end)
      return
    end
    sim.queue_http("/rest/device/dev1", respBody, respCode, respHeaders, respErr, respErrCode)
    return put(self, url, body, ...)
  end
  -- Reload the parent while preserving PersistData and the simulated clock (driver update / Director restart).
  con.reload = function()
    local persist, now = sim.persist, sim.now_ms
    local loaded = sim.load_driver(CTRL_LUA, {
      xml = CTRL_XML, deviceId = 100, persist = persist, start_ms = now, properties = base_props,
    })
    return loaded
  end
  local ok, err = pcall(function()
    local loaded = sim.load_driver(CTRL_LUA, {
      xml = CTRL_XML,
      deviceId = 100,
      properties = base_props,
    })
    t.ok(loaded, "controller loaded: " .. tostring(sim.errors[1]))
    sim.exec("UO_REGISTER", { CHILD_ID = "501", KEY = "dev1:1" })
    sim.advance(10000)   -- initial poll at 5 s; next poll at 35 s
    fn(con)
  end)
  C4.urlGet, C4.urlPut, C4.urlPost = get, put, post
  if not ok then error(err, 0) end
end

t.test("unifi controller power cycle: restore retry succeeds after a transient failure", function()
  with_cycle_console({ start_on = true, fail_puts = { [2] = 500 } }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "3" })
    sim.advance(0)
    t.eq(con.puts, 1, "OFF PUT sent")
    t.eq(con.override, false, "outlet OFF")
    t.ok(has(sim._store["Power Cycle Status"], "Power cycling dev1:1"), "status names the cycle")

    sim.advance(3000)   -- restore attempt 1 fails with HTTP 500
    t.eq(con.puts, 2, "first restore attempted")
    t.eq(con.override, false, "outlet still OFF after failed PUT")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "restore ON failed") and has(st, "retrying in 2 s") and has(st, "attempt 1 of 5"),
         "status shows retry schedule: " .. st)

    sim.advance(1999)
    t.eq(con.puts, 2, "no retry before 2 s")
    sim.advance(1)      -- retry attempt 2 succeeds
    t.eq(con.puts, 3, "retry PUT sent")
    t.eq(con.attempts[3].states[1], true, "retry writes ON")
    t.eq(con.override, true, "outlet restored ON")
    t.eq(con.relay, true, "relay reports ON")
    st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle complete") and has(st, "is ON"), "status shows success: " .. st)

    sim.advance(120000)
    t.eq(con.puts, 3, "no further retries after success")
  end)
end)

t.test("unifi controller power cycle: restore retry gives up visibly after five attempts", function()
  with_cycle_console({
    start_on = true,
    fail_puts = function(n)
      if n >= 2 then return 500 end
      return nil
    end,
  }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "3" })
    sim.advance(0)      -- OFF success, t0
    t.eq(con.puts, 1, "OFF PUT sent")
    sim.advance(3000)   -- restore 1 fails
    sim.advance(2000)   -- restore 2 fails (retry 2 s)
    sim.advance(5000)   -- restore 3 fails (retry 5 s)
    sim.advance(10000)  -- restore 4 fails (retry 10 s)
    sim.advance(20000)  -- restore 5 fails (retry 20 s) -> give up
    t.eq(con.puts, 6, "one OFF and five restore attempts")
    t.eq(con.override, false, "outlet left OFF after giving up")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle restore FAILED for dev1:1 after 5 attempts") and has(st, "PUT HTTP 500"),
         "Power Cycle Status shows give-up: " .. st)
    local cs = sim._store["Connection Status"] or ""
    t.ok(has(cs, "Power cycle restore FAILED"), "Connection Status also shows the give-up: " .. cs)

    sim.advance(120000)
    t.eq(con.puts, 6, "no retries after giving up")
    st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle restore FAILED"), "give-up keeps showing after later polls: " .. st)
    t.eq(con.override, false, "outlet stays OFF")
  end)
end)

t.test("unifi controller power cycle: page OFF during delay cancels pending restore", function()
  with_cycle_console({ start_on = true }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)
    t.eq(con.puts, 1, "cycle OFF sent")
    sim.advance(2000)

    sim.exec("UI_OUTLET_1_OFF", {})
    sim.advance(0)
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle cancelled for dev1:1") and has(st, "newer page command"),
         "page OFF cancels cycle: " .. st)
    t.eq(con.puts, 1, "page OFF already OFF sends no extra PUT")

    sim.advance(20000)
    t.eq(con.puts, 1, "pending restore did not undo page OFF")
    t.eq(con.override, false, "outlet remains OFF")
    t.eq(con.relay, false, "relay remains OFF")
  end)
end)

t.test("unifi controller power cycle: page ON during delay cancels pending restore", function()
  with_cycle_console({ start_on = true }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)
    t.eq(con.puts, 1, "cycle OFF sent")
    sim.advance(2000)

    sim.exec("UI_OUTLET_1_ON", {})
    sim.advance(0)
    t.eq(con.puts, 2, "page ON writes immediately")
    t.eq(con.attempts[2].states[1], true, "page ON writes true")
    t.eq(con.override, true, "outlet ON")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle cancelled for dev1:1"), "page ON cancels cycle: " .. st)

    sim.advance(20000)
    t.eq(con.puts, 2, "old restore timer does not write again")
    t.eq(con.override, true, "outlet stays ON")
  end)
end)

t.test("unifi controller power cycle: another write for the same key cancels; another key does not", function()
  -- Same key: a child command ON cancels the pending cycle.
  with_cycle_console({ start_on = true }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)
    sim.advance(2000)
    sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "ON" })
    sim.advance(0)
    t.eq(con.puts, 2, "child ON write sent")
    t.eq(con.override, true, "outlet ON from child command")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle cancelled for dev1:1") and has(st, "newer child command"),
         "child command cancels cycle: " .. st)
    sim.advance(20000)
    t.eq(con.puts, 2, "no restore write after child command")
    t.eq(con.override, true, "outlet stays ON")
  end)

  -- Different key: writing dev1:2 must not cancel dev1:1's pending restore.
  with_cycle_console({ start_on = true }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)
    t.eq(con.puts, 1, "cycle OFF on key 1")
    sim.advance(2000)
    sim.exec("UO_COMMAND", { KEY = "dev1:2", ACTION = "OFF" })
    sim.advance(0)
    t.eq(con.puts, 2, "write for key 2 sent")
    t.eq(con.outlet2, false, "key 2 OFF")
    t.eq(con.override, false, "key 1 still OFF")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycling dev1:1"), "key 1 cycle still pending: " .. st)
    sim.advance(7999)
    t.eq(con.puts, 2, "no restore before key 1 delay elapses")
    sim.advance(1)
    t.eq(con.puts, 3, "key 1 restore still runs")
    t.eq(con.attempts[3].states[1], true, "key 1 restored ON")
    t.eq(con.attempts[3].states[2], false, "key 2 stays OFF")
    t.eq(con.override, true, "key 1 ON")
    st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle complete: dev1:1"), "key 1 cycle completes: " .. st)
  end)
end)

t.test("unifi controller power cycle: console-side changes during the delay are overridden, not detected", function()
  -- Console-side ON followed by OFF bypasses the parent queue; restore ON still runs and overrides it.
  with_cycle_console({ start_on = true }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)
    t.eq(con.puts, 1, "cycle OFF sent")
    sim.advance(2000)
    con.override, con.relay = true, true   -- console-side ON
    sim.advance(1000)
    con.override, con.relay = false, false -- console-side OFF
    sim.advance(6999)
    t.eq(con.puts, 1, "no restore before delay")
    sim.advance(1)
    t.eq(con.puts, 2, "restore ON still sent after console-side changes")
    t.eq(con.attempts[2].states[1], true, "restore writes ON")
    t.eq(con.override, true, "console-side OFF overridden")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle complete"), "cycle completes: " .. st)
  end)

  -- Console-side ON during the delay satisfies the restore; no extra ON PUT is needed.
  with_cycle_console({ start_on = true }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)
    sim.advance(2000)
    con.override, con.relay = true, true
    sim.advance(8000)
    t.eq(con.puts, 1, "restore ON skipped as already ON")
    t.eq(con.override, true, "outlet ON")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle complete"), "cycle completes after console-side ON: " .. st)
  end)
end)

t.test("unifi controller power cycle: repeat OFF fail keeps the earlier pending cycle alive", function()
  -- lag_ms makes outlet_table still report ON just after the first OFF, so the repeat OFF sends a PUT.
  with_cycle_console({
    start_on = true, lag_ms = 60000,
    fail_puts = { [2] = 500 },
  }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)      -- t0: PUT 1 OFF succeeds
    t.eq(con.puts, 1, "first OFF PUT")
    sim.advance(2000)   -- t+2: outlet_table still lags ON, override is OFF
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)      -- repeat OFF PUT 2 fails
    t.eq(con.puts, 2, "repeat OFF attempted")
    t.eq(con.override, false, "outlet stays OFF")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "repeat OFF failed") and has(st, "earlier cycle continues"),
         "status says earlier cycle continues: " .. st)

    -- The earlier cycle's deadline was t+10, i.e. 8 s after the failed repeat at t+2.
    sim.advance(7999)
    t.eq(con.puts, 2, "no restore before the earlier deadline")
    sim.advance(1)
    t.eq(con.puts, 3, "earlier cycle restores ON at its original deadline")
    t.eq(con.attempts[3].states[1], true, "restore writes ON")
    t.eq(con.override, true, "outlet ON")
    st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle complete: dev1:1"), "earlier cycle completes: " .. st)

    sim.advance(20000)
    t.eq(con.puts, 3, "cancelled repeat timer never fires")
  end)
end)

t.test("unifi controller power cycle: reload before a repeat OFF is sent still restores ON", function()
  -- The first cycle sent OFF. The repeat replaces it, then the parent reloads before the repeat's OFF
  -- is sent. The repeat inherits offSent so the restore stays scheduled and survives reload.
  with_cycle_console({ start_on = true }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)
    t.eq(con.puts, 1, "first OFF PUT sent")
    t.eq(con.override, false, "outlet OFF")
    local first = C4:JsonDecode(sim.persist["UniFi.PowerCycle.Cycles"] or "")
    t.ok(type(first) == "table" and first.cycles and first.cycles[1] and
         first.cycles[1].offSent == true, "first cycle persisted offSent")

    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    t.eq(con.puts, 1, "repeat OFF not sent yet")
    local saved = C4:JsonDecode(sim.persist["UniFi.PowerCycle.Cycles"] or "")
    t.ok(type(saved) == "table" and saved.cycles and saved.cycles[1] and
         saved.cycles[1].offSent == true,
         "repeat cycle inherits offSent before its OFF is sent")
    sim.call("OnDriverDestroyed")
    t.ok(con.reload(), "parent reloaded before repeat OFF sent")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "resumed after reload"), "restore resumed after reload: " .. st)
    sim.advance(9999)
    t.eq(con.puts, 1, "no restore before repeat deadline")
    sim.advance(1)
    t.eq(con.puts, 2, "restore ON sent after reload")
    t.eq(con.attempts[2].states[1], true, "restore writes ON")
    t.eq(con.override, true, "outlet ON")
    st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle complete: dev1:1"), "cycle completes: " .. st)
  end)
end)

t.test("unifi controller power cycle: 4xx repeat OFF resumes an earlier cycle that sent OFF", function()
  -- First OFF reached the console, but outlet_table still lags ON. Two repeats: the middle cycle's
  -- queued OFF is dropped, the last repeat OFF gets HTTP 400. The middle cycle inherited offSent
  -- from the first, so resuming it still restores ON instead of reporting did not happen.
  with_cycle_console({
    start_on = true, lag_ms = 60000,
    fail_puts = { [2] = 400 },
  }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)
    t.eq(con.puts, 1, "first OFF PUT sent")
    t.eq(con.override, false, "outlet OFF")
    t.eq(con.relay, true, "outlet_table still lags ON")
    sim.advance(2000)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)
    t.eq(con.puts, 2, "middle cycle OFF job dropped; last repeat PUT attempted")
    t.eq(con.attempts[2].states[1], false, "last repeat PUT asks OFF")
    t.eq(con.override, false, "outlet remains OFF")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "repeat OFF failed") and has(st, "earlier cycle continues"),
         "refused repeat OFF resumes earlier cycle: " .. st)

    -- The middle cycle was created at t+2 with a 10 s delay, so restore is due at t+12 (10 s later).
    sim.advance(9999)
    t.eq(con.puts, 2, "no restore before resumed deadline")
    sim.advance(1)
    t.eq(con.puts, 3, "resumed earlier cycle restores ON")
    t.eq(con.attempts[3].states[1], true, "restore writes ON")
    t.eq(con.override, true, "outlet ON")
    st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle complete: dev1:1"), "resumed cycle completes: " .. st)
    sim.advance(60000)
    t.eq(con.puts, 3, "no later writes")
  end)
end)

t.test("unifi controller power cycle: ambiguous repeat OFF keeps its own restore across reload", function()
  -- Two presses before the first OFF is sent: the first job is dropped. The second cycle's PUT is
  -- applied by the console but replies HTTP 500. The replaced cycle never sent OFF, so the repeat
  -- itself must keep its restore (not report did not happen) and survive a parent reload.
  with_cycle_console({
    start_on = true,
    fail_puts = { [1] = { code = 500, apply = true } },
  }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)
    t.eq(con.puts, 1, "first OFF job dropped; repeat PUT sent")
    t.eq(con.override, false, "console applied repeat OFF despite HTTP 500")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "OFF result ambiguous") and has(st, "restore ON still scheduled"),
         "ambiguous repeat OFF keeps restore scheduled: " .. st)
    local saved = C4:JsonDecode(sim.persist["UniFi.PowerCycle.Cycles"] or "")
    t.ok(type(saved) == "table" and saved.cycles and saved.cycles[1] and
         saved.cycles[1].offSent == true, "repeat cycle persisted offSent")

    sim.call("OnDriverDestroyed")
    sim.advance(1000)
    t.ok(con.reload(), "parent reloaded after ambiguous repeat OFF")
    st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "resumed after reload"), "repeat restore resumed after reload: " .. st)
    sim.advance(10000)
    t.eq(con.puts, 2, "restore ON sent after reload")
    t.eq(con.attempts[2].states[1], true, "restore writes ON")
    t.eq(con.override, true, "outlet ON")
    st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle complete: dev1:1"), "repeat cycle completes: " .. st)
  end)
end)

t.test("unifi controller power cycle: repeat keeps a pending newer ON across reload", function()
  -- The outlet starts OFF. Press, child CLOSE and press again all land before any OFF is sent, so the
  -- CLOSE's ON job is dropped with the first cycle. The repeat must inherit that ON obligation.
  with_cycle_console({ start_on = false }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "ON" })
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    t.eq(con.puts, 0, "nothing sent yet")

    sim.call("OnDriverDestroyed")
    t.ok(con.reload(), "parent reloaded before repeat OFF sent")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "resumed after reload"), "restore resumed after reload: " .. st)
    sim.advance(10000)
    t.eq(con.puts, 1, "restore ON sent after reload")
    t.eq(con.override, true, "outlet ON")
  end)
end)

t.test("unifi controller power cycle: ambiguous repeat OFF resumes a pending newer ON", function()
  -- As above, but the repeat OFF is sent, applied and answered with HTTP 500. The earlier cycle's ON
  -- is still owed, so it is retried at once instead of after the repeat's delay.
  with_cycle_console({
    start_on = true,
    fail_puts = { [1] = { code = 500, apply = true } },
  }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "ON" })
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)
    t.eq(con.puts, 1, "only the repeat OFF sent")
    t.eq(con.override, false, "console applied repeat OFF despite HTTP 500")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "earlier cycle continues"), "earlier cycle resumed: " .. st)

    sim.advance(1)
    t.eq(con.puts, 2, "newer ON retried")
    t.eq(con.override, true, "outlet ON")
    st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "newer child command; outlet ON"), "newer ON completes: " .. st)
  end)
end)

t.test("unifi controller power cycle: definite 4xx OFF refusal cancels the timer", function()
  with_cycle_console({ start_on = true, fail_puts = { [1] = 400 } }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)
    t.eq(con.puts, 1, "OFF PUT attempted")
    t.eq(con.override, true, "outlet untouched (still ON)")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle failed for dev1:1") and has(st, "OFF PUT HTTP 400"), "OFF refusal shown: " .. st)
    sim.advance(20000)
    t.eq(con.puts, 1, "no restore ON after definite OFF refusal")
    t.eq(con.override, true, "outlet stays as it was")
  end)
end)

t.test("unifi controller power cycle: timer failure sends no OFF", function()
  for _, mode in ipairs({ "nil", "error" }) do
    with_cycle_console({ start_on = true }, function(con)
      local orig_timer = C4.SetTimer
      C4.SetTimer = function(self, ms, callback, repeating)
        if ms == 10000 then
          if mode == "error" then error("simulated SetTimer failure") end
          return nil
        end
        return orig_timer(self, ms, callback, repeating)
      end
      sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
      C4.SetTimer = orig_timer
      sim.advance(0)
      t.eq(con.puts, 0, mode .. ": no OFF when timer unavailable")
      local st = sim._store["Power Cycle Status"] or ""
      t.ok(has(st, "restore timer unavailable"), mode .. ": failure visible: " .. st)
      sim.advance(20000)
      t.eq(con.puts, 0, mode .. ": nothing later")
    end)
  end
end)

t.test("unifi controller power cycle: unbind, unregister and cancel leave outlet OFF", function()
  -- UO_UNREGISTER from an unbound child cancels its pending cycle without restoring ON.
  with_cycle_console({ start_on = true }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)
    sim.advance(2000)
    sim.exec("UO_UNREGISTER", { CHILD_ID = "501", KEY = "dev1:1" })
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle cancelled for dev1:1") and has(st, "child unregistered"),
         "unregister cancels: " .. st)
    sim.advance(20000)
    t.eq(con.puts, 1, "no restore after unregister")
    t.eq(con.override, false, "outlet left OFF")
  end)

  -- Parent-side OnBindingChanged unbind also cancels the child's registered key.
  with_cycle_console({ start_on = true }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)
    sim.advance(2000)
    sim.call("OnBindingChanged", 1, "UNIFI_CONTROLLER", false, 501, 1)
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle cancelled for dev1:1") and has(st, "unbound"), "unbind cancels: " .. st)
    sim.advance(20000)
    t.eq(con.puts, 1, "no restore after unbind")
    t.eq(con.override, false, "outlet left OFF")
  end)

  -- An explicit cancel without RESTORE=ON (parent-side protocol) leaves the outlet OFF.
  with_cycle_console({ start_on = true }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)
    sim.advance(2000)
    sim.exec("UO_POWER_CYCLE_CANCEL", { KEY = "dev1:1", RESTORE = "OFF" })
    sim.advance(20000)
    t.eq(con.puts, 1, "no restore after explicit cancel")
    t.eq(con.override, false, "outlet left OFF")
  end)
end)

t.test("unifi controller power cycle: property change cancel with RESTORE=ON turns old outlet ON at once", function()
  with_cycle_console({ start_on = true }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)
    sim.advance(2000)
    sim.exec("UO_POWER_CYCLE_CANCEL", { KEY = "dev1:1", RESTORE = "ON" })
    sim.advance(0)
    t.eq(con.puts, 2, "immediate ON PUT")
    t.eq(con.attempts[2].states[1], true, "writes old outlet ON")
    t.eq(con.override, true, "old outlet ON")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "restored old outlet ON"), "status shows old outlet restored: " .. st)
    sim.advance(20000)
    t.eq(con.puts, 2, "cancelled cycle timer does not fire")
  end)
end)

t.test("unifi controller power cycle: reload during delay resumes restore at the remaining deadline", function()
  with_cycle_console({ start_on = true }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "0" })  -- clamped to 1 s
    sim.advance(0)
    t.eq(con.puts, 1, "OFF PUT")
    sim.advance(999)
    t.eq(con.puts, 1, "no restore before clamped 1 s")
    sim.advance(1)
    t.eq(con.puts, 2, "restore at 1 s")
    t.eq(con.override, true, "ON")

    -- Start another cycle, destroy at t+2, reload at t+4; the persisted 10 s restore still has 6 s left.
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)
    t.eq(con.puts, 3, "second cycle OFF")
    sim.advance(2000)
    sim.call("OnDriverDestroyed")
    sim.advance(2000)
    t.eq(con.puts, 3, "destroyed parent sends nothing")
    t.eq(con.override, false, "outlet still OFF")
    t.ok(con.reload(), "parent reloaded with persisted data")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "resumed after reload"), "status shows resumed cycle: " .. st)
    sim.advance(5999)
    t.eq(con.puts, 3, "no restore before the remaining deadline")
    sim.advance(1)
    t.eq(con.puts, 4, "restore runs after reload at the original deadline")
    t.eq(con.attempts[4].states[1], true, "restore writes ON")
    t.eq(con.override, true, "outlet ON")
    st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle complete: dev1:1"), "status shows completion after reload: " .. st)

    sim.advance(20000)
    t.eq(con.puts, 4, "no duplicate restore after reload")
  end)
end)

t.test("unifi controller power cycle: ambiguous OFF (timeout or 5xx after console applied OFF) still restores ON", function()
  -- Transport timeout: the console applied OFF but the reply failed. The cycle must keep the restore.
  with_cycle_console({
    start_on = true,
    fail_puts = { [1] = { code = 0, err = "timeout", errCode = 28, apply = true } },
  }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "3" })
    sim.advance(0)
    t.eq(con.puts, 1, "OFF PUT attempted")
    t.eq(con.override, false, "console applied OFF despite the failed reply")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "OFF result ambiguous") and has(st, "restore ON still scheduled"),
         "ambiguous timeout is visible and restore stays scheduled: " .. st)
    sim.advance(2999)
    t.eq(con.puts, 1, "no restore before delay")
    sim.advance(1)
    t.eq(con.puts, 2, "restore ON runs after an ambiguous OFF")
    t.eq(con.attempts[2].states[1], true, "restore writes ON")
    t.eq(con.override, true, "outlet ON")
    st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle complete: dev1:1"), "cycle completes: " .. st)
  end)

  -- HTTP 502 after the console applied OFF is also ambiguous (not a definite 4xx refusal).
  with_cycle_console({
    start_on = true,
    fail_puts = { [1] = { code = 502, apply = true } },
  }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "2" })
    sim.advance(0)
    t.eq(con.puts, 1, "OFF PUT attempted")
    t.eq(con.override, false, "console applied OFF despite HTTP 502")
    t.ok(has(sim._store["Power Cycle Status"] or "", "OFF result ambiguous"), "502 is ambiguous")
    sim.advance(2000)
    t.eq(con.puts, 2, "restore ON runs after 502")
    t.eq(con.override, true, "outlet restored ON")
  end)
end)

t.test("unifi controller power cycle: page ON during delay retries after transient failure", function()
  with_cycle_console({ start_on = true, fail_puts = { [2] = 500 } }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)
    t.eq(con.puts, 1, "cycle OFF")
    sim.advance(2000)

    sim.exec("UI_OUTLET_1_ON", {})
    sim.advance(0)
    t.eq(con.puts, 2, "newer page ON attempted")
    t.eq(con.override, false, "outlet still OFF after failed newer ON")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "ON write for newer page command failed") and has(st, "retrying in 2 s") and
         has(st, "attempt 1 of 5"), "newer ON failure schedules a retry: " .. st)

    sim.advance(1999)
    t.eq(con.puts, 2, "no retry before 2 s")
    sim.advance(1)
    t.eq(con.puts, 3, "newer ON retry sent")
    t.eq(con.attempts[3].states[1], true, "retry writes ON")
    t.eq(con.override, true, "outlet ON")
    st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle cancelled for dev1:1") and has(st, "newer page command; outlet ON"),
         "newer ON confirms and cancels the cycle: " .. st)

    sim.advance(20000)
    t.eq(con.puts, 3, "old restore timer and retries do not fire after success")
  end)
end)

t.test("unifi controller power cycle: child CLOSE during delay retries after transient failure", function()
  with_cycle_console({ start_on = true, fail_puts = { [2] = 500 } }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)
    sim.advance(2000)
    sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "ON" })  -- what child RFP.CLOSE sends
    sim.advance(0)
    t.eq(con.puts, 2, "child CLOSE attempted")
    t.eq(con.override, false, "still OFF after failure")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "ON write for newer child command failed") and has(st, "retrying in 2 s"),
         "child ON failure schedules retry: " .. st)
    sim.advance(2000)
    t.eq(con.puts, 3, "child ON retried")
    t.eq(con.override, true, "outlet ON")
    st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "newer child command; outlet ON"), "child ON completes: " .. st)
    sim.advance(20000)
    t.eq(con.puts, 3, "no later writes")
  end)
end)

t.test("unifi controller power cycle: toggle resolving ON retries; toggle resolving OFF cancels", function()
  -- Outlet is OFF during the delay, so TOGGLE resolves to ON and keeps retrying after failure.
  with_cycle_console({ start_on = true, fail_puts = { [2] = 500 } }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)
    sim.advance(2000)
    sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "TOGGLE" })
    sim.advance(0)
    t.eq(con.puts, 2, "toggle PUT attempted")
    t.eq(con.attempts[2].states[1], true, "toggle resolved to ON")
    t.eq(con.override, false, "outlet still OFF")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "ON write for newer child command failed") and has(st, "retrying in 2 s"),
         "toggle-resolved ON retries: " .. st)
    sim.advance(1999)
    t.eq(con.puts, 2, "no retry before 2 s")
    sim.advance(1)
    t.eq(con.puts, 3, "toggle retry sent")
    t.eq(con.override, true, "outlet ON")
    st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "newer child command; outlet ON"), "toggle ON completes: " .. st)
  end)

  -- Console-side ON makes TOGGLE resolve to OFF; that newer OFF cancels the restore and leaves OFF.
  with_cycle_console({ start_on = true }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)
    sim.advance(2000)
    con.override, con.relay = true, true
    sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "TOGGLE" })
    sim.advance(0)
    t.eq(con.puts, 2, "toggle OFF PUT sent")
    t.eq(con.attempts[2].states[1], false, "toggle resolved to OFF")
    t.eq(con.override, false, "outlet OFF")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle cancelled for dev1:1") and has(st, "newer child OFF command"),
         "toggle-resolved OFF cancels: " .. st)
    sim.advance(20000)
    t.eq(con.puts, 2, "no restore after toggle OFF")
    t.eq(con.override, false, "outlet stays OFF")
  end)
end)

t.test("unifi controller power cycle: toggle resolving OFF cancels before PUT; reload during PUT does not restore ON", function()
  -- Console-side ON makes the toggle resolve to OFF. Its job cancels the cycle and persists the
  -- removal before the toggle PUT; reloading while that PUT is in flight must send no restore ON.
  with_cycle_console({
    start_on = true,
    fail_puts = { [2] = { code = 200, delay_ms = 3000 } },
  }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)
    t.eq(con.puts, 1, "cycle OFF PUT sent")
    sim.advance(2000)
    con.override, con.relay = true, true   -- console-side ON makes TOGGLE resolve OFF
    sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "TOGGLE" })
    sim.advance(0)
    t.eq(con.puts, 2, "toggle PUT sent")
    t.eq(con.attempts[2].states[1], false, "toggle resolved to OFF")
    t.eq(con.override, false, "console applied toggle OFF")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle cancelled for dev1:1") and has(st, "newer child OFF command"),
         "toggle cancels the cycle before the PUT reply: " .. st)
    t.eq(sim.persist["UniFi.PowerCycle.Cycles"], "", "cycle removed from persistence before PUT reply")

    sim.call("OnDriverDestroyed")
    sim.advance(500)                       -- reload before the delayed toggle reply
    t.ok(con.reload(), "parent reloaded while toggle PUT was in flight")
    st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle cancelled for dev1:1") and not has(st, "toggle was in progress"),
         "reload keeps the pre-PUT cancellation, not a paused cycle: " .. st)

    sim.advance(20000)                     -- past the delayed reply and the original 10 s deadline
    t.eq(con.puts, 2, "no restore ON or other PUT after reload")
    t.eq(con.override, false, "outlet remains OFF after toggle OFF")
    t.eq(con.relay, false, "relay reports OFF")
  end)
end)

t.test("unifi controller power cycle: toggle failing before direction resolves sends ON at once", function()
  with_cycle_console({ start_on = true }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)
    t.eq(con.puts, 1, "cycle OFF PUT sent")
    sim.advance(2000)
    local innerGet = C4.urlGet
    local failNext = true
    C4.urlGet = function(self, url, ...)
      if failNext and string.find(url, "/stat/device", 1, true) then
        failNext = false
        sim.queue_http("/stat/device", "", 500)
      end
      return innerGet(self, url, ...)
    end
    sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "TOGGLE" })
    sim.advance(0)
    C4.urlGet = innerGet
    t.eq(con.puts, 2, "failed-before-resolve toggle sends ON immediately, no toggle PUT")
    t.eq(con.attempts[2].states[1], true, "immediate restore writes ON")
    t.eq(con.override, true, "outlet ON")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "newer child command; outlet ON"), "failed-before-resolve toggle ends ON: " .. st)
    sim.advance(20000)
    t.eq(con.puts, 2, "no later writes")
    t.eq(con.override, true, "outlet stays ON")
  end)
end)

t.test("unifi controller power cycle: reload during newer-ON retry keeps the retry schedule", function()
  with_cycle_console({ start_on = true, fail_puts = { [2] = 500 } }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)
    t.eq(con.puts, 1, "cycle OFF PUT")
    sim.advance(2000)
    sim.exec("UI_OUTLET_1_ON", {})
    sim.advance(0)
    t.eq(con.puts, 2, "newer page ON failed")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "ON write for newer page command failed") and has(st, "retrying in 2 s"),
         "newer ON retry pending: " .. st)
    sim.advance(1000)
    sim.call("OnDriverDestroyed")
    sim.advance(0)
    t.ok(con.reload(), "parent reloaded during newer-ON retry")
    st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "newer page command; retrying ON after reload"), "resumed newer-ON retry: " .. st)
    sim.advance(999)
    t.eq(con.puts, 2, "no retry before remaining 1 s")
    sim.advance(1)
    t.eq(con.puts, 3, "newer ON retry runs after reload")
    t.eq(con.attempts[3].states[1], true, "retry writes ON")
    t.eq(con.override, true, "outlet ON")
    st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "newer page command; outlet ON"), "newer ON completes after reload: " .. st)
    sim.advance(20000)
    t.eq(con.puts, 3, "no later writes")
  end)
end)

t.test("unifi controller power cycle: double cycle failing login with no OFF PUT reports not happened", function()
  with_cycle_console({ start_on = true }, function(con)
    sim.call("OnPropertyChanged", "Host")   -- clear the cached session
    con.login_fail = true
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)
    t.eq(con.puts, 0, "no OFF PUT was sent while login failed")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle did not happen for dev1:1") and not has(st, "complete"),
         "status says the cycle did not happen: " .. st)
    t.eq(sim.persist["UniFi.PowerCycle.Cycles"], "", "no cycle persisted")

    con.login_fail = false
    sim.advance(30000)                     -- login recovers and polls resume
    t.eq(con.puts, 0, "zero PUTs after login recovers")
    t.eq(con.override, true, "outlet stays ON")
    st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle did not happen for dev1:1") and not has(st, "complete"),
         "status still says did not happen, never complete: " .. st)
  end)
end)

t.test("unifi controller power cycle: reload before OFF is sent reports not happened; reload with OFF in flight restores", function()
  -- Reload before the OFF request even leaves: the cycle must not be resumed and reported complete.
  with_cycle_console({ start_on = true }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    t.eq(con.puts, 0, "OFF request still pending before reload")
    sim.call("OnDriverDestroyed")
    t.ok(con.reload(), "parent reloaded before OFF was sent")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle did not happen for dev1:1") and not has(st, "complete"),
         "reload before OFF reports did not happen: " .. st)
    t.eq(sim.persist["UniFi.PowerCycle.Cycles"], "", "unsent cycle cleared from persistence")
    sim.advance(20000)
    t.eq(con.puts, 0, "no restore ON after reload before OFF")
    t.eq(con.override, true, "outlet stays ON")
  end)

  -- The OFF PUT is in flight (and may have reached the console) when the parent reloads: restore.
  with_cycle_console({
    start_on = true,
    fail_puts = { [1] = { code = 200, delay_ms = 3000 } },
  }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)
    t.eq(con.puts, 1, "OFF PUT sent, reply still pending")
    t.eq(con.override, false, "console applied OFF")
    local saved = C4:JsonDecode(sim.persist["UniFi.PowerCycle.Cycles"] or "")
    t.ok(type(saved) == "table" and saved.cycles and saved.cycles[1] and
         saved.cycles[1].offSent == true, "offSent persisted before the OFF PUT")
    sim.call("OnDriverDestroyed")
    sim.advance(2000)
    t.ok(con.reload(), "parent reloaded while OFF PUT was in flight")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "resumed after reload"), "cycle restored after reload: " .. st)
    sim.advance(7999)
    t.eq(con.puts, 1, "no restore before remaining deadline")
    sim.advance(1)
    t.eq(con.puts, 2, "restore ON runs after reload")
    t.eq(con.attempts[2].states[1], true, "restore writes ON")
    t.eq(con.override, true, "outlet ON")
  end)
end)

t.test("unifi controller power cycle: reload while fifth restore attempt is in flight does not send a sixth", function()
  with_cycle_console({
    start_on = true,
    fail_puts = {
      [2] = 500, [3] = 500, [4] = 500, [5] = 500,
      [6] = { code = 500, apply = false, delay_ms = 5000 },
    },
  }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "1" })
    sim.advance(0)
    t.eq(con.puts, 1, "OFF PUT")
    sim.advance(1000)   -- restore attempt 1 fails
    sim.advance(2000)   -- attempt 2 fails
    sim.advance(5000)   -- attempt 3 fails
    sim.advance(10000)  -- attempt 4 fails
    sim.advance(20000)  -- attempt 5 PUT sent, reply delayed
    t.eq(con.puts, 6, "five restore attempts sent (one OFF plus five ON)")
    t.eq(con.override, false, "outlet still OFF")
    local saved = C4:JsonDecode(sim.persist["UniFi.PowerCycle.Cycles"] or "")
    t.ok(type(saved) == "table" and saved.cycles and saved.cycles[1] and
         saved.cycles[1].phase == "restoring" and tonumber(saved.cycles[1].attempts) == 5,
         "fifth restoring attempt persisted")

    sim.call("OnDriverDestroyed")
    sim.advance(1000)
    t.ok(con.reload(), "parent reloaded during fifth restore attempt")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle restore FAILED for dev1:1 after 5 attempts") and
         has(st, "reloaded while the last attempt was in flight"),
         "reload during fifth attempt gives up instead of retrying: " .. st)
    t.eq(sim.persist["UniFi.PowerCycle.Cycles"], "", "finished cycle cleared from persistence")
    sim.advance(30000)
    t.eq(con.puts, 6, "no sixth restore PUT after reload")
    t.eq(con.override, false, "outlet remains OFF")
  end)
end)

t.test("unifi controller power cycle: property-change RESTORE=ON retries after transient failure", function()
  with_cycle_console({ start_on = true, fail_puts = { [2] = 500 } }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)
    sim.advance(2000)
    sim.exec("UO_POWER_CYCLE_CANCEL", { KEY = "dev1:1", RESTORE = "ON" })
    sim.advance(0)
    t.eq(con.puts, 2, "immediate property-change ON attempted")
    t.eq(con.override, false, "still OFF after failure")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "ON write for newer property change command failed") and has(st, "retrying in 2 s"),
         "property-change restore retries: " .. st)
    sim.advance(1999)
    t.eq(con.puts, 2, "no retry before 2 s")
    sim.advance(1)
    t.eq(con.puts, 3, "property-change restore retried")
    t.eq(con.override, true, "old outlet ON")
    st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "restored old outlet ON"), "old outlet restored: " .. st)
    sim.advance(20000)
    t.eq(con.puts, 3, "no later writes")
  end)
end)

t.test("unifi controller power cycle: newer OFF cancels a retrying ON", function()
  with_cycle_console({ start_on = true, fail_puts = { [2] = 500 } }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)
    sim.advance(2000)
    sim.exec("UI_OUTLET_1_ON", {})
    sim.advance(0)
    t.eq(con.puts, 2, "newer ON failed and is waiting to retry")
    t.eq(con.override, false, "outlet OFF")
    sim.exec("UI_OUTLET_1_OFF", {})
    sim.advance(0)
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle cancelled for dev1:1") and has(st, "newer page command"),
         "newer OFF cancels retry: " .. st)
    sim.advance(20000)
    t.eq(con.puts, 2, "cancelled retry never writes ON")
    t.eq(con.override, false, "outlet stays OFF")
  end)
end)

t.test("unifi controller power cycle: reload during restore retry keeps the retry schedule", function()
  with_cycle_console({ start_on = true, fail_puts = { [2] = 500 } }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "3" })
    sim.advance(0)
    t.eq(con.puts, 1, "OFF PUT")
    sim.advance(3000)
    t.eq(con.puts, 2, "restore attempt 1 failed")
    t.ok(has(sim._store["Power Cycle Status"] or "", "retrying in 2 s"), "retry pending")
    sim.advance(1000)
    sim.call("OnDriverDestroyed")
    sim.advance(0)
    t.ok(con.reload(), "parent reloaded during restore retry")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "resumed after reload"), "resumed status: " .. st)
    sim.advance(999)
    t.eq(con.puts, 2, "no retry before the remaining 1 s")
    sim.advance(1)
    t.eq(con.puts, 3, "retry runs after reload at the original due time")
    t.eq(con.override, true, "outlet restored ON")
    st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle complete: dev1:1"), "cycle completes after reload: " .. st)
  end)
end)

t.test("unifi controller power cycle: recorded give-up survives reload and is not replaced by Idle", function()
  with_cycle_console({
    start_on = true,
    fail_puts = function(n)
      if n >= 2 then return 500 end
      return nil
    end,
  }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "1" })
    sim.advance(0)
    sim.advance(1000)
    sim.advance(2000)
    sim.advance(5000)
    sim.advance(10000)
    sim.advance(20000)
    t.eq(con.puts, 6, "five restore attempts and give-up")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle restore FAILED for dev1:1 after 5 attempts"), "give-up shown: " .. st)

    t.ok(con.reload(), "parent reloaded after give-up")
    st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle restore FAILED for dev1:1") and not has(st, "Idle"),
         "give-up remains after reload: " .. st)
    sim.advance(30000)
    t.eq(con.puts, 6, "reload does not resurrect a finished cycle")
    t.eq(con.override, false, "outlet remains OFF")
  end)
end)

t.test("unifi controller power cycle: login failure during restore is retried", function()
  with_cycle_console({ start_on = true }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "3" })
    sim.advance(0)
    t.eq(con.puts, 1, "OFF PUT")
    sim.call("OnPropertyChanged", "Host")  -- clears the cached session
    con.login_fail = true
    sim.advance(3000)
    t.eq(con.puts, 1, "no PUT while login fails")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "restore ON failed (login failed)") and has(st, "retrying in 2 s"),
         "login failure in processWrites is retried: " .. st)
    con.login_fail = false
    sim.advance(2000)
    t.eq(con.puts, 2, "restore runs after login recovers")
    t.eq(con.override, true, "outlet ON")
    st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle complete: dev1:1"), "cycle completes: " .. st)
  end)
end)

t.test("unifi controller power cycle: delay elapsing while OFF is in flight starts again at its reply", function()
  with_cycle_console({
    start_on = true,
    fail_puts = { [1] = { code = 200, delay_ms = 5000 } },
  }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "3" })
    sim.advance(0)
    t.eq(con.puts, 1, "OFF PUT sent")
    t.eq(con.override, false, "console state applied")
    sim.advance(3000)
    t.eq(con.puts, 1, "restore waits while the OFF reply is in flight")
    sim.advance(1999)
    t.eq(con.puts, 1, "still waiting just before the OFF reply")
    sim.advance(1)
    t.eq(con.puts, 1, "no restore at the delayed OFF reply")
    sim.advance(2999)
    t.eq(con.puts, 1, "outlet stays OFF for the full delay after the reply")
    sim.advance(1)
    t.eq(con.puts, 2, "restore sent after the full delay")
    t.eq(con.attempts[2].states[1], true, "restore writes ON")
    t.eq(con.override, true, "outlet ON")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle complete: dev1:1"), "cycle completes: " .. st)
  end)
end)

t.test("unifi controller power cycle: retry timer failure gives up visibly", function()
  for _, mode in ipairs({ "nil", "error" }) do
    with_cycle_console({ start_on = true, fail_puts = { [2] = 500 } }, function(con)
      sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "3" })
      sim.advance(0)
      t.eq(con.puts, 1, "OFF PUT")
      local orig_timer = C4.SetTimer
      C4.SetTimer = function(self, ms, callback, repeating)
        if ms == 2000 then
          if mode == "error" then error("simulated retry SetTimer failure") end
          return nil
        end
        return orig_timer(self, ms, callback, repeating)
      end
      sim.advance(3000)
      C4.SetTimer = orig_timer
      t.eq(con.puts, 2, mode .. ": first restore failed; no retry timer")
      local st = sim._store["Power Cycle Status"] or ""
      t.ok(has(st, "Power cycle restore FAILED for dev1:1") and has(st, "retry timer unavailable"),
           mode .. ": give-up visible: " .. st)
      local cs = sim._store["Connection Status"] or ""
      t.ok(has(cs, "Power cycle restore FAILED"), mode .. ": Connection Status also shows give-up")
      sim.advance(20000)
      t.eq(con.puts, 2, mode .. ": nothing retried")
      t.eq(con.override, false, mode .. ": outlet stays OFF")
    end)
  end
end)

t.test("unifi controller power cycle: shared Power Cycle Status is overwritten by a later cycle on another outlet", function()
  -- Documented limitation: one shared property. A give-up on dev1:1 is replaced when dev1:2 runs later.
  with_cycle_console({
    start_on = true,
    fail_puts = function(n)
      if n >= 2 and n <= 6 then return 500 end
      return nil
    end,
  }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "1" })
    sim.advance(0)
    sim.advance(1000)
    sim.advance(2000)
    sim.advance(5000)
    sim.advance(10000)
    sim.advance(20000)
    t.eq(con.puts, 6, "dev1:1 gave up after five restore failures")
    t.eq(con.override, false, "dev1:1 left OFF")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle restore FAILED for dev1:1"), "dev1:1 give-up shown: " .. st)

    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:2", DELAY = "1" })
    sim.advance(0)
    sim.advance(1000)
    t.eq(con.outlet2, true, "dev1:2 restored ON")
    st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle complete: dev1:2") and not has(st, "FAILED"),
         "later cycle overwrote the earlier outlet's give-up message: " .. st)
    t.eq(con.override, false, "dev1:1 remains OFF")
  end)
end)

t.test("unifi controller power cycle: time queued behind another write does not shorten the off period", function()
  for _, reload in ipairs({ false, true }) do
    with_cycle_console({
      start_on = true,
      fail_puts = {
        [1] = { code = 200, delay_ms = 12000 },                     -- another outlet's slow write
        [2] = reload and { code = 200, delay_ms = 3000 } or nil,    -- the cycle's OFF
      },
    }, function(con)
      sim.exec("UO_COMMAND", { KEY = "dev1:2", ACTION = "OFF" })
      sim.advance(0)
      sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
      sim.advance(12000)
      t.eq(con.puts, 2, "cycle OFF sent after the slow write")
      t.eq(con.override, false, "outlet OFF")
      if reload then
        sim.call("OnDriverDestroyed")
        t.ok(con.reload(), "parent reloaded while the OFF PUT was in flight")
      end
      sim.advance(9999)
      t.eq(con.puts, 2, "no restore before the full delay")
      sim.advance(1)
      t.eq(con.puts, 3, "restore after the full delay")
      t.eq(con.override, true, "outlet ON")
    end)
  end
end)

t.test("unifi controller power cycle: refused repeat restarts the delay of an unreported earlier OFF", function()
  with_cycle_console({
    start_on = true, lag_ms = 60000,
    fail_puts = { [1] = { code = 200, delay_ms = 12000 }, [2] = 400 },
  }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(2000)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(10000)   -- first OFF reply, then the repeat OFF is refused
    t.eq(con.puts, 2, "repeat OFF attempted")
    sim.advance(9999)
    t.eq(con.puts, 2, "no restore before the earlier cycle's full delay")
    sim.advance(1)
    t.eq(con.puts, 3, "earlier cycle restores ON")
    t.eq(con.override, true, "outlet ON")
  end)
end)

t.test("unifi controller power cycle: refused repeat during the fifth attempt sends no sixth", function()
  with_cycle_console({
    start_on = true,
    fail_puts = {
      [2] = 500, [3] = 500, [4] = 500, [5] = 500,
      [6] = { code = 500, delay_ms = 5000 },
      [7] = 400,
    },
  }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "1" })
    sim.advance(0)
    sim.advance(1000)
    sim.advance(2000)
    sim.advance(5000)
    sim.advance(10000)
    sim.advance(20000)   -- attempt 5 PUT sent, reply delayed
    t.eq(con.puts, 6, "one OFF and five restore attempts")
    con.override, con.relay = true, true   -- so the repeat OFF sends a PUT
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "1" })
    sim.advance(5000)
    t.eq(con.puts, 7, "repeat OFF refused")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle restore FAILED") and has(st, "no restore attempts left"), "gives up: " .. st)
    sim.advance(60000)
    t.eq(con.puts, 7, "no sixth restore attempt")
  end)
end)

t.test("unifi controller power cycle: delay timer failure after OFF restores ON at once", function()
  with_cycle_console({ start_on = true }, function(con)
    local orig_timer = C4.SetTimer
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    C4.SetTimer = function(self, ms, callback, repeating)
      if ms == 10000 then return nil end
      return orig_timer(self, ms, callback, repeating)
    end
    sim.advance(0)
    C4.SetTimer = orig_timer
    t.eq(con.puts, 2, "OFF then immediate ON")
    t.eq(con.override, true, "outlet ON")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "cut short") and not has(st, "complete"), "status says cut short: " .. st)
  end)
end)

t.test("unifi controller power cycle: resume after reload without a timer gives up visibly", function()
  with_cycle_console({ start_on = true }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "10" })
    sim.advance(0)
    sim.call("OnDriverDestroyed")
    local orig_timer = C4.SetTimer
    C4.SetTimer = function(self, ms, callback, repeating)
      if ms == 10000 then return nil end
      return orig_timer(self, ms, callback, repeating)
    end
    t.ok(con.reload(), "parent reloaded")
    C4.SetTimer = orig_timer
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "Power cycle restore FAILED for dev1:1") and has(st, "could not resume after reload"),
         "give-up visible: " .. st)
    t.eq(sim.persist["UniFi.PowerCycle.Cycles"], "", "cycle cleared from persistence")
    sim.advance(20000)
    t.eq(con.puts, 1, "no restore")
  end)
end)

t.test("unifi controller: UO_COMMAND accepts OPEN and CLOSE", function()
  with_cycle_console({ start_on = true }, function(con)
    sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "OPEN" })
    sim.advance(0)
    t.eq(con.override, false, "OPEN = OFF")
    sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "CLOSE" })
    sim.advance(0)
    t.eq(con.puts, 2, "two writes")
    t.eq(con.override, true, "CLOSE = ON")
  end)
end)

t.test("unifi controller power cycle: settings change during the OFF PUT still restores ON", function()
  with_cycle_console({ start_on = true, fail_puts = { [1] = { code = 200, delay_ms = 5000, apply = true } } }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "3" })
    sim.advance(0)
    t.eq(con.puts, 1, "OFF PUT in flight")
    sim.call("OnPropertyChanged", "Site")
    local st = sim._store["Power Cycle Status"] or ""
    t.ok(has(st, "OFF result ambiguous"), "cancelled OFF is ambiguous: " .. st)
    sim.advance(3000)
    t.eq(con.puts, 2, "restore ON sent")
    t.eq(con.override, true, "outlet ON")
  end)
end)

t.test("unifi controller power cycle: settings change during a restore PUT retries it", function()
  with_cycle_console({ start_on = true, fail_puts = { [2] = { code = 200, delay_ms = 5000, apply = false } } }, function(con)
    sim.exec("UO_POWER_CYCLE", { KEY = "dev1:1", DELAY = "3" })
    sim.advance(3000)
    t.eq(con.puts, 2, "restore PUT in flight")
    sim.call("OnPropertyChanged", "Site")
    sim.advance(2000)
    t.eq(con.puts, 3, "restore retried")
    t.eq(con.override, true, "outlet ON")
  end)
end)

t.finish("unifi-cycle-parent")
