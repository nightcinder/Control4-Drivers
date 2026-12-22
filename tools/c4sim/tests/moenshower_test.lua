local sim = require("c4sim")
local t   = require("t")
local C4  = sim.C4

-- Permanent spy: counts every C4:SetVariable call per name; cleared per test.
local spy = { sets = {} }
local origSet = C4.SetVariable
C4.SetVariable = function(self, n, v)
  spy.sets[n] = (spy.sets[n] or 0) + 1
  return origSet(self, n, v)
end
local function clear() spy.sets = {} end
local function sets(n) return spy.sets[n] or 0 end

local MS_LUA = "drivers/moenshower/Moen_Smart_Shower_Standalone_driver.lua"
local MS_XML = "drivers/moenshower/driver.xml"

local function install_common_shims(s)
  local mods = {
    "drivers-common-public.global.handlers",
    "drivers-common-public.global.timer",
    "drivers-common-public.global.url",
    "drivers-common-public.module.websocket",
  }
  for _, m in ipairs(mods) do package.loaded[m] = nil end

  package.preload["drivers-common-public.global.handlers"] = function()
    local env = s.env
    env.EC  = env.EC or {}
    env.OPC = env.OPC or {}
    env.RFP = env.RFP or {}
    env.OBC = env.OBC or {}
    env.OCS = env.OCS or {}
    env.RFN = env.RFN or {}
    env.ExecuteCommand = function(cmd, params)
      params = params or {}
      if cmd == "LUA_ACTION" and params.ACTION then cmd = params.ACTION end
      local fn = env.EC[cmd] or env.EC[tostring(cmd):gsub(" ", "_")]
      if fn then return fn(params) end
    end
    env.OnPropertyChanged = function(prop)
      local fn = env.OPC[prop] or env.OPC[tostring(prop):gsub(" ", "_")]
      if fn then return fn(env.Properties[prop]) end
    end
    env.ReceivedFromProxy = function(idBinding, cmd, params, args)
      local fn = env.RFP[idBinding] or env.RFP[cmd]
      if fn then return fn(idBinding, cmd, params, args) end
    end
    env.OnBindingChanged = function(idBinding, class, bound)
      local fn = env.OBC[idBinding]
      if fn then return fn(idBinding, class, bound) end
    end
    return true
  end

  package.preload["drivers-common-public.global.timer"] = function()
    local env = s.env
    env.ONE_SECOND = 1000
    env.ONE_MINUTE = 60000
    env.Timer = env.Timer or {}
    env.CancelTimer = function(id)
      if id and env.Timer[id] then
        local h = env.Timer[id]
        env.Timer[id] = nil
        pcall(function() h:Cancel() end)
      end
    end
    env.SetTimer = function(id, ms, fn, repeating)
      env.CancelTimer(id)
      if ms and ms > 0 and type(fn) == "function" then
        env.Timer[id] = env.C4:SetTimer(ms, function()
          if not repeating then env.Timer[id] = nil end
          fn(id)
        end, repeating == true)
      end
      return env.Timer[id]
    end
    return true
  end

  package.preload["drivers-common-public.global.url"] = function()
    local env = s.env
    env.JSON = {
      encode = function(_, v) return env.C4:JsonEncode(v) end,
      decode = function(_, str)
        local ok, r = pcall(function() return env.C4:JsonDecode(str) end)
        return ok and r or nil
      end,
    }
    env.URLEncode = function(str)
      return tostring(str or ""):gsub("([^%w%-_%.~])", function(c)
        return string.format("%%%02X", string.byte(c))
      end)
    end
    local function wrap_cb(cb, context, url)
      return function(_, body, code, hdrs, err)
        local data = body
        if type(body) == "string" and body ~= "" then
          local ok, j = pcall(function() return env.C4:JsonDecode(body) end)
          if ok and type(j) == "table" then data = j end
        end
        if cb then cb(err, tonumber(code) or 0, hdrs or {}, data, context, url) end
      end
    end
    env.urlGet = function(url, headers, cb, context)
      return env.C4:urlGet(url, headers or {}, false, wrap_cb(cb, context, url))
    end
    env.urlPost = function(url, data, headers, cb, context)
      return env.C4:urlPost(url, data or "", headers or {}, false, wrap_cb(cb, context, url))
    end
    return true
  end

  package.preload["drivers-common-public.module.websocket"] = function()
    local ws = {}
    ws.__index = ws
    function ws:new(url) return setmetatable({ url = url, sent = {} }, ws) end
    function ws:SetEstablishedFunction(fn) self.on_est = fn; return self end
    function ws:SetProcessMessageFunction(fn) self.on_msg = fn; return self end
    function ws:SetOfflineFunction(fn) self.on_off = fn; return self end
    function ws:SetClosedByRemoteFunction(fn) self.on_closed = fn; return self end
    function ws:Start() return self end
    function ws:Send(data) self.sent[#self.sent + 1] = data; return self end
    function ws:delete() end
    return ws
  end
end

local STATE_OFF = '{"event":"state","shower_connected":true,"on":false,"current_f":70,"target_f":100,"active_preset":1,"min_f":60,"max_f":115,"outlets":[false,false],"presets":[{"n":1,"title":"His","temp_f":104,"outlets":[1]},{"n":2,"title":"Hers","temp_f":106,"outlets":[1,2]}]}\n'
local STATE_RUNNING_P1 = '{"event":"state","shower_connected":true,"on":true,"current_f":98,"target_f":104,"active_preset":1,"min_f":60,"max_f":115,"outlets":[true,false],"presets":[{"n":1,"title":"His","temp_f":104,"outlets":[1]},{"n":2,"title":"Hers","temp_f":106,"outlets":[1,2]}]}\n'

t.test("moenshower: web view gating, UI commands, keypad tap/hold/ignore-other-preset, LEDs", function()
  local ok = sim.load_driver(MS_LUA, {
    xml = MS_XML,
    deviceId = 100,
    properties = {
      Transport = "Local Bridge",
      ["Bridge Host"] = "192.0.2.71",
      ["Bridge Port"] = "8765",
      ["Key Hold Time (ms)"] = "1000",
      ["If Another Preset Is Running"] = "Ignore the key",
    },
    before = install_common_shims,
  })
  t.ok(ok, "moenshower loaded: " .. tostring(sim.errors[1]))
  t.eq(#sim.errors, 0, "no load errors")

  local client = sim.tcp_clients[#sim.tcp_clients]
  -- Before bridge connects, UI_SHOWER_ON must be refused by the v304 bridge gate.
  sim.exec("UI_SHOWER_ON", {})
  t.eq(#client.writes, 0, "UI_SHOWER_ON refused before bridge is connected")

  -- Connect bridge and deliver initial state.
  client:sim_connect()
  client:sim_read(STATE_OFF)
  t.eq(sim._store["Bridge Status"], "Connected", "Bridge Status Connected")

  -- Web view hello checks (PAGE_BUILD = "2").
  sim.exec("UI_HELLO_2", {})
  t.eq(sim._store["Web Page Status"], "Page build 2 OK", "UI_HELLO_2 OK")
  sim.exec("UI_HELLO_1", {})
  t.ok(string.find(sim._store["Web Page Status"] or "", "PAGE IS STALE", 1, true) ~= nil, "stale build flagged")

  -- Keypad Preset Key 1 (binding 901): tap (DO_PUSH + DO_CLICK) starts preset 1.
  sim.call("ReceivedFromProxy", 901, "DO_PUSH", {})
  sim.call("ReceivedFromProxy", 901, "DO_CLICK", {})
  -- A trailing DO_RELEASE from the same physical tap is ignored.
  local afterTapWrites = #client.writes
  sim.call("ReceivedFromProxy", 901, "DO_RELEASE", {})
  t.eq(#client.writes, afterTapWrites, "duplicate DO_RELEASE after DO_CLICK ignored")
  t.ok(string.find(client.writes[#client.writes].data, '"preset"', 1, true) ~= nil, "key 901 tap starts preset 1")

  -- Advance 400ms to flush paced keypad LED queue (BUTTON_COLORS + MATCH_LED_STATE).
  sim.advance(400)
  t.ok(sim.last_sent("BUTTON_COLORS") ~= nil, "BUTTON_COLORS sent to keypad")
  t.ok(sim.last_sent("MATCH_LED_STATE") ~= nil, "MATCH_LED_STATE sent to keypad")

  -- Deliver running state for preset 1; tapping Preset Key 2 (902) is ignored when "Ignore the key" is set.
  client:sim_read(STATE_RUNNING_P1)
  local beforeKey2 = #client.writes
  sim.call("ReceivedFromProxy", 902, "DO_PUSH", {})
  sim.call("ReceivedFromProxy", 902, "DO_CLICK", {})
  t.eq(#client.writes, beforeKey2, "Preset Key 2 ignored while Preset 1 is running")

  -- Holding Preset Key 2 for 1000ms stops the shower.
  sim.call("ReceivedFromProxy", 902, "DO_PUSH", {})
  sim.advance(1000)
  sim.call("ReceivedFromProxy", 902, "DO_RELEASE", {})
  t.ok(string.find(client.writes[#client.writes].data, '"off"', 1, true) ~= nil, "key hold stops shower")
end)

t.test("moenshower: identical state polls write UI_STATE once; a changed state writes again", function()
  local ok = sim.load_driver(MS_LUA, {
    xml = MS_XML,
    deviceId = 100,
    properties = {
      Transport = "Local Bridge",
      ["Bridge Host"] = "192.0.2.71",
      ["Bridge Port"] = "8765",
      ["Key Hold Time (ms)"] = "1000",
      ["If Another Preset Is Running"] = "Ignore the key",
    },
    before = install_common_shims,
  })
  t.ok(ok, "moenshower loaded: " .. tostring(sim.errors[1]))
  local client = sim.tcp_clients[#sim.tcp_clients]
  client:sim_connect()
  client:sim_read(STATE_OFF)
  local first = sim.dvars["UI_STATE"] or ""
  t.ok(string.find(first, '"seq":', 1, true) ~= nil, "baseline snapshot has seq: " .. first)

  clear()
  client:sim_read(STATE_OFF)
  t.eq(sets("UI_STATE"), 0, "identical state writes no UI_STATE")
  t.eq(sim.dvars["UI_STATE"], first, "UI_STATE text unchanged")

  client:sim_read(STATE_RUNNING_P1)
  t.eq(sets("UI_STATE"), 1, "changed state writes UI_STATE once")
  local changed = sim.dvars["UI_STATE"] or ""
  t.ok(string.find(changed, '"running":true', 1, true) ~= nil, "new content published: " .. changed)
end)

-- ---------- v315: a failed connect to the bridge is retried ----------
local REPORTS = {
  { "an error", function(c) c:sim_error(111, "Connection refused") end },
  { "a disconnect", function(c) c:sim_disconnect(111, "Connection refused") end },
  { "an error, then a disconnect", function(c) c:sim_error(111, "refused") c:sim_disconnect(111, "refused") end },
  { "a disconnect, then an error", function(c) c:sim_disconnect(111, "refused") c:sim_error(111, "refused") end },
}
local function load_bridge()
  local ok = sim.load_driver(MS_LUA, {
    xml = MS_XML,
    deviceId = 100,
    properties = { Transport = "Local Bridge", ["Bridge Host"] = "192.0.2.71", ["Bridge Port"] = "8765" },
    before = install_common_shims,
  })
  t.ok(ok, "moenshower loaded: " .. tostring(sim.errors[1]))
end
local function last() return sim.tcp_clients[#sim.tcp_clients] end

for _, r in ipairs(REPORTS) do
  t.test("moenshower: failed connect reported as " .. r[1] .. " is retried with one timer", function()
    load_bridge()
    for _, wait in ipairs({ 5, 10, 20, 40, 60, 60 }) do
      local n = #sim.tcp_clients
      r[2](last())
      t.eq(sim._store["Bridge Status"], "Disconnected; retrying in " .. wait .. "s", "status")
      sim.advance(wait * 1000 - 1)
      t.eq(#sim.tcp_clients, n, "no early or second try before " .. wait .. " s")
      sim.advance(1)
      t.eq(#sim.tcp_clients, n + 1, "one new try after " .. wait .. " s")
    end
    -- The bridge is back: connected, first wait again, and the shower state is asked for.
    local c = last()
    c:sim_connect()
    c:sim_read(STATE_OFF)
    t.eq(sim._store["Bridge Status"], "Connected", "connected")
    local n = #sim.tcp_clients
    sim.advance(600000)
    t.eq(#sim.tcp_clients, n, "no leftover retry while connected")
    for _, w in ipairs(c.writes) do
      t.ok(string.find(w.data, "get_state", 1, true) ~= nil, "a reconnect sends only get_state: " .. w.data)
    end
    -- A live link that breaks the same way is retried too.
    r[2](c)
    t.ok(string.find(sim.dvars["UI_STATE"] or "", '"online":false', 1, true) ~= nil, "page shows offline")
    sim.advance(5000)
    t.eq(#sim.tcp_clients, n + 1, "reconnects after 5 s")
    t.eq(#sim.errors, 0, "no errors: " .. tostring(sim.errors[1]))
  end)
end

t.test("moenshower: a late error from an old client does nothing; stopping the driver stops retries", function()
  load_bridge()
  local old = last()
  old:sim_error(111, "refused")
  sim.advance(5000)
  local cur = last()
  cur:sim_connect()
  local n = #sim.tcp_clients
  old:sim_error(111, "refused")
  sim.advance(60000)
  t.eq(#sim.tcp_clients, n, "the live link is left alone")
  cur:sim_error(104, "reset")
  sim.call("OnDriverDestroyed")
  sim.advance(120000)
  t.eq(#sim.tcp_clients, n, "no retry after the driver is gone")
end)

-- ---------- v316: the audit findings MOEN-2, 4, 5, 6 and 7 ----------
local PRESETS = '"presets":[{"n":1,"title":"His","temp_f":104,"outlets":[1]},{"n":2,"title":"Hers","temp_f":106,"outlets":[1,2]}]'
-- A state line as tools/moen-bridge sends it: active_preset is 0 while the water is off.
local function line(on, cur, target, active, connected)
  return string.format('{"event":"state","shower_connected":%s,"on":%s,"current_f":%d,"target_f":%d,"active_preset":%d,'
    .. '"min_f":60,"max_f":115,"outlets":[%s,false],%s}\n', tostring(connected ~= false), tostring(on), cur, target,
    active or 0, tostring(on), PRESETS)
end
local function names()
  local out = {}
  for _, e in ipairs(sim.events) do out[#out + 1] = tostring(e.id) end
  return table.concat(out, ",")
end
local function connect_with(state)
  load_bridge()
  local c = last()
  c:sim_connect()
  c:sim_read(state)
  for i = #sim.events, 1, -1 do sim.events[i] = nil end
  return c
end
local function sent(c, from, text)
  local n = 0
  for i = from + 1, #c.writes do if string.find(c.writes[i].data, text, 1, true) then n = n + 1 end end
  return n
end

t.test("moenshower MOEN-2: a refused command asks the bridge for the state and shows it", function()
  local c = connect_with(line(true, 98, 104, 1))
  c:sim_read(line(true, 98, 104, 1, false))
  local n = #c.writes
  sim.call("ExecuteCommand", "Shower Off", {})
  t.eq(sim.dvars["SHOWER_RUNNING"], "0", "guess after Off")
  c:sim_read('{"event":"error","msg":"shower not connected"}\n')
  t.eq(sent(c, n, "get_state"), 1, "one get_state after the error")
  c:sim_read(line(true, 98, 104, 1, false))
  t.eq(sim.dvars["SHOWER_RUNNING"], "1", "the water still runs")
  t.eq(sim.dvars["SHOWER_MODE"], "adjusting", "mode")
  t.eq(sim._store["Bridge Status"], "Bridge error: shower not connected", "the reason stays readable")
  c:sim_read('{"event":"error","msg":"internal error"}\n')
  t.eq(sent(c, n, "get_state"), 1, "an error with no command open is not answered, so no loop")
  t.eq(sent(c, n, '"off"'), 1, "the Off is not repeated")
end)

t.test("moenshower MOEN-2: a refused start goes back to off", function()
  local c = connect_with(line(false, 70, 100))
  sim.call("ExecuteCommand", "Shower On", {})
  t.eq(sim.dvars["SHOWER_RUNNING"], "1", "guess after On")
  c:sim_read('{"event":"error","msg":"no preset 9"}\n')
  c:sim_read(line(false, 70, 100))
  t.eq(sim.dvars["SHOWER_RUNNING"], "0", "off again")
end)

t.test("moenshower MOEN-4: Shower Key starts Preset Key 1, later the last-used preset", function()
  local c = connect_with(line(false, 70, 100))
  local function tap()
    sim.call("ReceivedFromProxy", 905, "DO_PUSH", {})
    sim.advance(100)
    sim.call("ReceivedFromProxy", 905, "DO_RELEASE", {})
  end
  local n = #c.writes
  tap()
  t.eq(sent(c, n, '"preset"'), 1, "a preset is started")
  t.ok(string.find(c.writes[#c.writes].data, '"n":1', 1, true) ~= nil, "preset 1: " .. c.writes[#c.writes].data)
  c:sim_read(line(true, 90, 106, 2))
  c:sim_read(line(false, 90, 106))
  sim.advance(20000)
  tap()
  t.ok(string.find(c.writes[#c.writes].data, '"n":2', 1, true) ~= nil, "preset 2: " .. c.writes[#c.writes].data)
end)

t.test("moenshower MOEN-5: a preset start fires Started once", function()
  local c = connect_with(line(false, 70, 100))
  sim.call("ReceivedFromProxy", 901, "DO_PUSH", {})
  sim.advance(100)
  sim.call("ReceivedFromProxy", 901, "DO_RELEASE", {})
  c:sim_read(line(false, 70, 104))
  c:sim_read(line(false, 70, 104))
  c:sim_read(line(true, 70, 104, 1))
  t.eq(names(), "Shower Started", "events")
  c:sim_read(line(false, 70, 104))
  t.eq(names(), "Shower Started,Shower Stopped", "a real stop still counts")
end)

t.test("moenshower MOEN-5: a start that never happens is corrected after the wait", function()
  local c = connect_with(line(false, 70, 100))
  sim.call("ExecuteCommand", "Shower On", {})
  c:sim_read(line(false, 70, 100))
  t.eq(sim.dvars["SHOWER_RUNNING"], "1", "held while pending")
  local n = #c.writes
  sim.advance(10000)
  t.eq(sent(c, n, "get_state"), 1, "asks for the real state")
  c:sim_read(line(false, 70, 100))
  t.eq(sim.dvars["SHOWER_RUNNING"], "0", "corrected")
end)

t.test("moenshower MOEN-5: Off during a pending start is not held", function()
  local c = connect_with(line(false, 70, 100))
  sim.call("ExecuteCommand", "Shower On", {})
  sim.call("ExecuteCommand", "Shower Off", {})
  c:sim_read(line(false, 70, 100))
  t.eq(sim.dvars["SHOWER_RUNNING"], "0", "off")
end)

t.test("moenshower MOEN-5: a bridge restart during a shower fires nothing", function()
  local c = connect_with(line(true, 90, 104, 1))
  c:sim_read(line(false, 0, 0, 0, false))
  c:sim_read(line(true, 91, 104, 1))
  t.eq(names(), "", "events")
  c:sim_read(line(false, 0, 0, 0, false))
  c:sim_read(line(false, 91, 104))
  t.eq(names(), "Shower Stopped", "a stop seen after the restart counts")
end)

t.test("moenshower MOEN-6: Shower Ready fires once per run over Local Bridge", function()
  local c = connect_with(line(false, 70, 104))
  c:sim_read(line(true, 90, 104, 1))
  t.eq(sim.dvars["SHOWER_MODE"], "adjusting", "warming")
  c:sim_read(line(true, 103, 104, 1))
  t.eq(sim.dvars["SHOWER_MODE"], "ready", "within 1 F")
  c:sim_read(line(true, 102, 104, 1))
  t.eq(sim.dvars["SHOWER_MODE"], "ready", "a small dip does not flicker")
  c:sim_read(line(true, 98, 104, 1))
  t.eq(sim.dvars["SHOWER_MODE"], "adjusting", "a large dip shows")
  c:sim_read(line(true, 104, 104, 1))
  t.eq(names(), "Shower Started,Shower Ready", "one Ready")
  c:sim_read(line(false, 104, 104))
  c:sim_read(line(true, 104, 104, 1))
  t.eq(names(), "Shower Started,Shower Ready,Shower Stopped,Shower Started,Shower Ready", "the next run fires again")
end)

t.test("moenshower MOEN-7: a failed Pusher authorisation closes the socket and tries again", function()
  local ok = sim.load_driver(MS_LUA, {
    xml = MS_XML,
    properties = { Transport = "Moen Cloud", ["Moen Account Email"] = "unit@example.test" },
    before = install_common_shims,
  })
  t.ok(ok, "loaded: " .. tostring(sim.errors[1]))
  local env = sim.env or _G
  local opened, closed, auths = 0, 0, 0
  local realNew = env.WebSocket.new
  env.WebSocket.new = function(self, url)
    opened = opened + 1
    local ws = realNew(self, url)
    ws.Close = function(w) closed = closed + 1; w.on_off(w) end
    return ws
  end
  env.urlPost = function(url) if string.find(url, "pusher-auth", 1, true) then auths = auths + 1 end end
  env.g_pusherKey, env.g_pusherCluster, env.g_channelName, env.g_token = "k", "c", "private-x", "t"
  local function established()
    env.OnWSMessage(env.g_ws, '{"event":"pusher:connection_established","data":"{\\"socket_id\\":\\"1.2\\"}"}')
  end
  env.EnsureWebSocket()
  for i, wait in ipairs({ 5, 10, 20, 40, 60, 60 }) do
    established()
    t.eq(auths, i, "authorisation asked")
    env.OnPusherAuthResponse(nil, 500, {}, "", nil, "")
    t.eq(closed, i, "socket closed")
    sim.advance(wait * 1000 - 1)
    t.eq(opened, i, "not before " .. wait .. " s")
    sim.advance(1)
    t.eq(opened, i + 1, "opened again after " .. wait .. " s")
  end
  established()
  env.OnPusherAuthResponse(nil, 200, {}, { auth = "a" }, nil, "")
  env.OnWSMessage(env.g_ws, '{"event":"pusher_internal:subscription_succeeded"}')
  env.Action_ShowerOff()
  t.ok(string.find(env.g_ws.sent[#env.g_ws.sent] or "", "shower_off", 1, true) ~= nil, "Off is sent")
  env.OnPusherAuthResponse("late", 0, {}, nil, nil, "")
  t.eq(closed, 6, "a late error does not close a subscribed socket")
  env.g_ws:Close()
  sim.advance(5000)
  t.eq(opened, 8, "first wait again after a good subscription")
end)

t.finish("moenshower")
