-- moenshower cloud transport (v309): "online" follows the unit connection state
-- the cloud reports, and a successful poll alone no longer means online.
-- The driver is called at its HTTP callback boundary: DriverWorks' url* callback
-- order (err, code, headers, data) differs from c4sim's shim, so the detail
-- response is delivered directly, which is exactly where the decision is made.
-- Run: python tools/c4sim/run.py test moen_connectivity
local sim = require("c4sim")
local t = require("t")

local LUA = "drivers/moenshower/Moen_Smart_Shower_Standalone_driver.lua"
local XML = "drivers/moenshower/driver.xml"

-- Provided by drivers-common-public at build time; the simulator has no library copy.
ONE_SECOND = 1000

function URLEncode(value)
  local out = tostring(value):gsub("[^%w%-%._~]", function(ch)
    return string.format("%%%.2X", string.byte(ch))
  end)
  return out
end

-- drivers-common-public installs the global timer and JSON helpers; the simulator only has C4:SetTimer.
Timer = {}
function SetTimer(name, delay, callback, repeating)
  Timer[name] = true
  return sim.C4:SetTimer(delay, function()
    if not repeating then Timer[name] = nil end
    callback()
  end, repeating and true or false)
end
function CancelTimer(name)
  Timer[name] = nil
  return true
end
JSON = {
  encode = function(_, value) return JsonEncode(value) end,
  decode = function(_, text) return JsonDecode(text) end,
}

local function start(log_mode)
  local ok = sim.load_driver(LUA, {
    xml = XML,
    properties = {
      ["Moen Account Email"] = "unit@example.test",
      ["Moen Account Password"] = "secret",
      ["Transport"] = "Moen Cloud",
      ["Log Mode"] = log_mode or "Off",
    },
  })
  t.ok(ok, "load: " .. tostring(sim.errors[1]))
end

local function payload(extra)
  local data = {
    serial_number = "SN1",
    mode = "off",
    current_temperature = 100,
    target_temperature = 100,
    active_preset = 0,
    outlets = {},
    presets = {},
  }
  for key, value in pairs(extra or {}) do data[key] = value end
  return data
end

-- Deliver one /v5/showers/{serial} response the way the driver sees it.
local function details(data)
  sim.call("OnDeviceDetailsResponse", nil, 200, {}, data, nil, "https://www.moen-iot.com/v5/showers/SN1")
end

local function online()
  local state = sim.dvars["UI_STATE"] or ""
  return string.find(state, '"online":true', 1, true) ~= nil
end

local function gap_logs()
  local n = 0
  for _, line in ipairs(sim.prints or {}) do
    if string.find(line, "device details carry no connection flag", 1, true) then n = n + 1 end
  end
  return n
end

local function test_connected_false_means_offline()
  start()
  details(payload({ connected = false }))
  t.eq(online(), false, "online false when the payload says connected:false")
end

local function test_connected_true_means_online()
  start()
  details(payload({ connected = true }))
  t.eq(online(), true, "online true when the payload says connected:true")
end

local function test_string_status_is_read()
  start()
  details(payload({ connection_status = "Disconnected" }))
  t.eq(online(), false, "connection_status Disconnected means offline")
  details(payload({ connection_status = "Connected" }))
  t.eq(online(), true, "connection_status Connected means online")
end

local function test_missing_flag_falls_back_once()
  start("Print")
  details(payload())
  t.eq(online(), true, "no flag keeps the authenticated-poll fallback")
  details(payload())
  t.eq(gap_logs(), 1, "the missing-flag log is written once, not every poll")
end

local function test_recovery_returns_online()
  start()
  details(payload({ connected = false }))
  t.eq(online(), false, "offline after the first poll")
  details(payload({ connected = true }))
  t.eq(online(), true, "back online after the cloud reports connected")
end

local cases = {
  test_connected_false_means_offline,
  test_connected_true_means_online,
  test_string_status_is_read,
  test_missing_flag_falls_back_once,
  test_recovery_returns_online,
}
for _, case in ipairs(cases) do case() end
