local sim = require("c4sim")
local t   = require("t")

local MOEN_LUA = "drivers/moen-smart-shower/Moen_Smart_Shower_Standalone_driver.lua"
local MOEN_XML = "drivers/moen-smart-shower/Moen_Smart_Shower_Standalone_driver.xml"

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
    function ws:new(url)
      local inst = setmetatable({ url = url, sent = {}, started = false, deleted = false }, ws)
      s._last_ws = inst
      return inst
    end
    function ws:SetEstablishedFunction(fn) self.on_est = fn; return self end
    function ws:SetProcessMessageFunction(fn) self.on_msg = fn; return self end
    function ws:SetOfflineFunction(fn) self.on_off = fn; return self end
    function ws:SetClosedByRemoteFunction(fn) self.on_closed = fn; return self end
    function ws:Start() self.started = true; return self end
    function ws:Send(data) self.sent[#self.sent + 1] = data; return self end
    function ws:delete() self.deleted = true end
    return ws
  end
end

local BRIDGE_STATE_OFF = '{"event":"state","shower_connected":true,"on":false,"current_f":72,"target_f":102,"active_preset":1,"min_f":60,"max_f":115,"outlets":[false,false],"presets":[{"n":1,"title":"Morning","temp_f":104,"outlets":[1]}]}\n'

t.test("moen-smart-shower: Local Bridge TCPClient state sync, extras XML, setpoint safety, commands", function()
  local ok = sim.load_driver(MOEN_LUA, {
    xml = MOEN_XML,
    deviceId = 100,
    properties = {
      Transport = "Local Bridge",
      ["Bridge Host"] = "192.0.2.70",
      ["Bridge Port"] = "8765",
    },
    before = install_common_shims,
  })
  t.ok(ok, "moen-smart-shower loaded: " .. tostring(sim.errors[1]))
  t.eq(#sim.errors, 0, "no load errors")
  t.ok(#sim.tcp_clients >= 1, "TCPClient created for Local Bridge")

  local client = sim.tcp_clients[#sim.tcp_clients]
  client:sim_connect()
  t.eq(#client.writes, 1, "OnConnect sends get_state")
  t.ok(string.find(client.writes[1].data, '"get_state"', 1, true) ~= nil, "get_state JSON line")

  -- Deliver bridge state in two TCP chunks.
  sim.sent = {}
  client:sim_read(BRIDGE_STATE_OFF:sub(1, 40))
  client:sim_read(BRIDGE_STATE_OFF:sub(41))

  t.eq(sim._store["Bridge Status"], "Connected", "Bridge Status Connected")
  local setup = sim.last_sent("EXTRAS_SETUP_CHANGED")
  t.ok(setup ~= nil and string.find(setup.params.XML or "", "Morning", 1, true) ~= nil,
       "EXTRAS_SETUP_CHANGED contains Morning preset")
  local mode = sim.last_sent("HVAC_MODE_CHANGED")
  t.ok(mode ~= nil and mode.params.MODE == "Off", "HVAC_MODE_CHANGED Off")

  -- In Local Bridge mode, SET_SETPOINT_HEAT while shower is off must NOT start water.
  local beforeWrites = #client.writes
  sim.call("ReceivedFromProxy", 5001, "SET_SETPOINT_HEAT", { SETPOINT = 105 })
  t.eq(#client.writes, beforeWrites, "setpoint ignored while shower is off in Local Bridge mode")

  -- Turn shower on via thermostat proxy SET_MODE_HVAC Heat, then adjust setpoint.
  sim.call("ReceivedFromProxy", 5001, "SET_MODE_HVAC", { MODE = "Heat" })
  t.ok(string.find(client.writes[#client.writes].data, '"on"', 1, true) ~= nil, "SET_MODE_HVAC Heat sends cmd=on")

  sim.call("ReceivedFromProxy", 5001, "SET_SETPOINT_HEAT", { SETPOINT = 106 })
  t.ok(string.find(client.writes[#client.writes].data, '"set_temp"', 1, true) ~= nil, "SET_SETPOINT_HEAT while running sends set_temp")

  -- Activate preset 1 via ExtrasPreset_1 and turn off via LUA_ACTION.
  sim.call("ReceivedFromProxy", 5001, "ExtrasPreset_1", {})
  t.ok(string.find(client.writes[#client.writes].data, '"preset"', 1, true) ~= nil, "ExtrasPreset_1 sends cmd=preset")

  sim.exec("LUA_ACTION", { ACTION = "ACTION_SHOWER_OFF" })
  t.ok(string.find(client.writes[#client.writes].data, '"off"', 1, true) ~= nil, "ACTION_SHOWER_OFF sends cmd=off")
end)

-- Auth retry backoff, credential redaction, timer cleanup and Cloud Status (matches moenshower v314 / commit 47fbb1b).
-- Built at runtime from parts; "&", "+" and "/" change under URLEncode.
local TEST_SECRET = "hunter2" .. "&p+w" .. "/" .. "x9"
local TEST_EMAIL = "unit@example.test"

local function url_encode(value)
  return (tostring(value):gsub("([^%w%-_%.~])", function(c)
    return string.format("%%%02X", string.byte(c))
  end))
end

local function load_cloud_with_timers(delays, active, callbacks)
  local ok = sim.load_driver(MOEN_LUA, {
    xml = MOEN_XML,
    deviceId = 101,
    properties = {
      ["Moen Account Email"] = TEST_EMAIL,
      ["Moen Account Password"] = TEST_SECRET,
      ["Transport"] = "Moen Cloud",
      ["Log Mode"] = "Off",
      ["Poll Interval (seconds)"] = "20",
    },
    before = function(s)
      install_common_shims(s)
      package.preload["drivers-common-public.global.timer"] = function()
        local env = s.env
        env.ONE_SECOND = 1000
        env.ONE_MINUTE = 60000
        env.Timer = env.Timer or {}
        env.SetTimer = function(name, ms, fn, repeating)
          delays[#delays + 1] = { name = name, seconds = ms / 1000, repeating = repeating == true }
          active[name] = true
          callbacks[name] = fn
          return { Cancel = function() active[name] = nil end }
        end
        env.CancelTimer = function(name)
          active[name] = nil
        end
        return true
      end
    end,
  })
  t.ok(ok, "moen-smart-shower cloud loaded: " .. tostring(sim.errors[1]))
  t.eq(#sim.errors, 0, "no load errors")
end

local function retry_delays(delays)
  local out = {}
  for _, d in ipairs(delays) do
    if d.name == "MoenAuthRetryTimer" then out[#out + 1] = d.seconds end
  end
  return out
end

local function fail_auth(code, err)
  sim.call("OnAuthenticateResponse", err, code, {}, nil, nil, "https://www.moen-iot.com/v2/authenticate")
end

local function error_logs()
  local n = 0
  for _, line in ipairs(sim.logs) do
    if string.find(line, "error:", 1, true) then n = n + 1 end
  end
  return n
end

local function fire_timer(active, callbacks, name)
  if not active[name] then return false end
  active[name] = nil
  callbacks[name]()
  return true
end

t.test("moen-smart-shower: rejected login status and non-rejected errors", function()
  local delays, active, callbacks = {}, {}, {}
  load_cloud_with_timers(delays, active, callbacks)
  fail_auth(404)
  t.eq(sim._store["Cloud Status"], "Moen rejected the login (404): check email/password", "404 message")
  fail_auth(403)
  t.eq(sim._store["Cloud Status"], "Moen rejected the login (403): check email/password", "403 message")
  fail_auth(401)
  t.eq(sim._store["Cloud Status"], "Moen rejected the login (401): check email/password", "401 message")

  -- SyncProxiesFromState must not overwrite failure message with "Authenticated".
  sim.call("SyncProxiesFromState")
  t.eq(sim._store["Cloud Status"], "Moen rejected the login (401): check email/password", "status survives SyncProxiesFromState")

  -- Retrying keeps the failure message instead of flashing "Authenticating...".
  sim.call("StartAuthFlow")
  t.eq(sim._store["Cloud Status"], "Moen rejected the login (401): check email/password", "failure message kept on retry")

  delays, active, callbacks = {}, {}, {}
  load_cloud_with_timers(delays, active, callbacks)
  fail_auth(nil, "timeout")
  t.eq(sim._store["Cloud Status"], "Error: authenticate failed: timeout", "transport error message")

  delays, active, callbacks = {}, {}, {}
  load_cloud_with_timers(delays, active, callbacks)
  fail_auth(500)
  t.eq(sim._store["Cloud Status"], "Error: authenticate failed: 500", "500 is not a rejected login")
end)

t.test("moen-smart-shower: auth retry exponential backoff schedule", function()
  local delays, active, callbacks = {}, {}, {}
  load_cloud_with_timers(delays, active, callbacks)
  for _ = 1, 8 do fail_auth(500) end
  local got = retry_delays(delays)
  local want = { 15, 30, 60, 120, 240, 480, 900, 900 }
  for i, v in ipairs(want) do t.eq(got[i], v, "transient delay " .. i) end

  delays, active, callbacks = {}, {}, {}
  load_cloud_with_timers(delays, active, callbacks)
  for _ = 1, 9 do fail_auth(404) end
  got = retry_delays(delays)
  want = { 15, 30, 60, 120, 240, 480, 960, 1800, 1800 }
  for i, v in ipairs(want) do t.eq(got[i], v, "rejected delay " .. i) end
end)

t.test("moen-smart-shower: backoff resets on RestartEverything and good poll; timers cleaned up", function()
  local delays, active, callbacks = {}, {}, {}
  load_cloud_with_timers(delays, active, callbacks)
  for _ = 1, 4 do fail_auth(404) end
  sim.call("RestartEverything")
  for i = #delays, 1, -1 do delays[i] = nil end
  fail_auth(404)
  t.eq(retry_delays(delays)[1], 15, "backoff restarts after RestartEverything")

  -- Good poll arms repeating MoenPollTimer and cancels pending MoenAuthRetryTimer.
  for _ = 1, 3 do fail_auth(404) end
  t.ok(active["MoenAuthRetryTimer"], "retry armed after failures")
  sim.call("OnDeviceDetailsResponse", nil, 200, {}, { serial_number = "S", mode = "off", presets = {}, outlets = {} })
  t.ok(not active["MoenAuthRetryTimer"], "good poll cancels pending retry")
  t.ok(active["MoenPollTimer"], "good poll arms MoenPollTimer")
  fire_timer(active, callbacks, "MoenAuthRetryTimer")
  t.eq(sim._store["Cloud Status"], "Authenticated", "stale retry does not overwrite Authenticated")

  -- StartAuthFlow cancels repeating poll timer and stale retry timer.
  fail_auth(500)
  t.ok(not active["MoenPollTimer"], "failure cancels MoenPollTimer")
  sim.call("StartAuthFlow")
  t.ok(not active["MoenPollTimer"], "StartAuthFlow cancels MoenPollTimer")
  t.ok(not active["MoenAuthRetryTimer"], "StartAuthFlow cancels stale MoenAuthRetryTimer")

  -- Recovery after g_device is already populated must restart MoenPollTimer.
  sim.call("OnDeviceDetailsResponse", nil, 200, {}, { serial_number = "S", mode = "off", presets = {}, outlets = {} })
  t.ok(active["MoenPollTimer"], "MoenPollTimer restarted on recovery even with existing g_device")
  for i = #delays, 1, -1 do delays[i] = nil end
  fail_auth(404)
  t.eq(retry_delays(delays)[1], 15, "backoff restarts after good poll")
end)

t.test("moen-smart-shower: first failure logged once per streak even with Log Mode Off", function()
  local delays, active, callbacks = {}, {}, {}
  load_cloud_with_timers(delays, active, callbacks)
  for _ = 1, 5 do fail_auth(404) end
  t.eq(error_logs(), 1, "one ErrorLog for the whole streak with Log Mode Off")
  local printed = 0
  for _, line in ipairs(sim.prints or {}) do
    if string.find(line, "Moen rejected the login", 1, true) then printed = printed + 1 end
  end
  t.eq(printed, 1, "one print for the whole streak")

  sim.call("OnDeviceDetailsResponse", nil, 200, {}, { serial_number = "S", mode = "off", presets = {}, outlets = {} })
  fail_auth(404)
  t.eq(error_logs(), 2, "a new streak logs its first failure again")
end)

t.test("moen-smart-shower: transport error URLs redact email and password", function()
  local delays, active, callbacks = {}, {}, {}
  load_cloud_with_timers(delays, active, callbacks)
  local encodedSecret = url_encode(TEST_SECRET)
  local encodedEmail = url_encode(TEST_EMAIL)
  t.ok(encodedSecret ~= TEST_SECRET, "fixture changes under URL-encoding")
  fail_auth(nil, "bad url ?email=" .. encodedEmail .. "&password=" .. encodedSecret .. " " .. TEST_SECRET .. " " .. TEST_EMAIL)

  local blob = tostring(sim._store["Cloud Status"]) .. "\n" .. table.concat(sim.logs, "\n") .. "\n" .. table.concat(sim.prints or {}, "\n")
  t.ok(string.find(tostring(sim._store["Cloud Status"]), "***", 1, true) ~= nil, "redacted marker present in Cloud Status")
  t.ok(not string.find(blob, TEST_SECRET, 1, true), "raw password not in output")
  t.ok(not string.find(blob, encodedSecret, 1, true), "encoded password not in output")
  t.ok(not string.find(blob, TEST_EMAIL, 1, true), "raw email not in output")
  t.ok(not string.find(blob, encodedEmail, 1, true), "encoded email not in output")
end)

t.finish("moen-smart-shower")
