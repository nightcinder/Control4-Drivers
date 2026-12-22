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

t.finish("moenshower")
