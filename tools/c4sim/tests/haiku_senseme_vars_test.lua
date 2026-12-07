local sim = require("c4sim")
local t   = require("t")
local C4  = sim.C4

local FAN_LUA  = "drivers/haiku-senseme-fan/Haiku_SenseME_Fan_driver.lua"
local FAN_XML  = "drivers/haiku-senseme-fan/Haiku_SenseME_Fan_driver.xml"
local LGT_LUA  = "drivers/haiku-senseme-light/Haiku_SenseME_Light_driver.lua"
local LGT_XML  = "drivers/haiku-senseme-light/Haiku_SenseME_Light_driver.xml"

-- Permanent spy: counts every C4:SetVariable / C4:AddVariable call per name; cleared at each load.
local spy = { sets = {}, adds = {} }
local origSet, origAdd = C4.SetVariable, C4.AddVariable
C4.SetVariable = function(self, n, v)
  spy.sets[n] = (spy.sets[n] or 0) + 1
  return origSet(self, n, v)
end
C4.AddVariable = function(self, n, v, ty, ro, hid)
  spy.adds[n] = spy.adds[n] or {}
  table.insert(spy.adds[n], { v = v, ty = ty, ro = ro, hid = hid })
  return origAdd(self, n, v, ty, ro, hid)
end
local function clear() spy.sets = {}; spy.adds = {} end
local function total() local n = 0; for _, c in pairs(spy.sets) do n = n + c end; return n end
local function sets(n) return spy.sets[n] or 0 end

local function load_fan()
  clear()
  local ok = sim.load_driver(FAN_LUA, { xml = FAN_XML, deviceId = 100, properties = {
    ["Fan IP Address"] = "192.0.2.10", ["Max Fan Speed (0-7)"] = "7",
    ["Poll Interval (seconds)"] = "60", ["Log Mode"] = "Off",
  } })
  t.ok(ok, "fan loaded: " .. tostring(sim.errors[1]))
end

-- Sends a QueryResult frame carrying the given fields (only the non-nil ones).
-- f = { mode=, speed=, reverse=, whoosh=, lmode=, lbright= }
local function send_state(f, asCommit)
  local env = sim.env
  local parts = {}
  if f.mode ~= nil then parts[#parts + 1] = env.PBVarintField(env.PF_FAN_MODE, f.mode) end
  if f.reverse ~= nil then parts[#parts + 1] = env.PBVarintField(env.PF_REVERSE_ENABLE, f.reverse and 1 or 0) end
  if f.speed ~= nil then parts[#parts + 1] = env.PBVarintField(env.PF_SPEED, f.speed) end
  if f.whoosh ~= nil then parts[#parts + 1] = env.PBVarintField(env.PF_WHOOSH_ENABLE, f.whoosh and 1 or 0) end
  if f.lmode ~= nil then parts[#parts + 1] = env.PBVarintField(env.PF_LIGHT_MODE, f.lmode) end
  if f.lbright ~= nil then parts[#parts + 1] = env.PBVarintField(env.PF_LIGHT_BRIGHTNESS_PERCENT, f.lbright) end
  local props = table.concat(parts)
  local inner
  if asCommit then
    inner = env.PBBytesField(env.R2F_COMMIT, env.PBBytesField(env.CF_PROPERTIES, props))
  else
    inner = env.PBBytesField(env.R2F_QUERY_RESULT, env.PBBytesField(env.QRF_PROPERTIES, props))
  end
  local frame = env.SlipEncode(env.PBBytesField(env.RF_ROOT2, inner))
  sim.call("ReceivedFromNetwork", 6001, 31415, frame)
end

t.test("fan vars: AddVariable once per name with default and type; second OnDriverInit adds nothing", function()
  load_fan()
  local want = {
    Power = { "0", "BOOL" }, FanMode = { "unknown", "STRING" }, FanSpeed = { "0", "NUMBER" },
    Direction = { "unknown", "STRING" }, Whoosh = { "0", "BOOL" }, Online = { "0", "BOOL" },
  }
  for name, w in pairs(want) do
    local a = spy.adds[name]
    t.ok(a ~= nil, name .. " added")
    t.eq(#a, 1, name .. " added once")
    t.eq(a[1].v, w[1], name .. " default")
    t.eq(a[1].ty, w[2], name .. " type")
    t.eq(a[1].ro, true, name .. " read-only flag")
    t.eq(a[1].hid, false, name .. " hidden flag")
  end
  clear()
  sim.call("OnDriverInit")
  local n = 0
  for _ in pairs(spy.adds) do n = n + 1 end
  t.eq(n, 0, "second OnDriverInit adds nothing")
end)

t.test("fan vars: OnDriverLateInit writes Online 0; connection status maps to Online", function()
  load_fan()
  t.eq(sim.dvars.Online, "0", "Online 0 after late init")
  t.eq(sets("Online"), 1, "late init wrote Online once")
  clear()
  sim.call("OnConnectionStatusChanged", 6001, 31415, "ONLINE")
  t.eq(sim.dvars.Online, "1", "ONLINE -> 1")
  t.eq(sets("Online"), 1, "one write")
  clear()
  sim.call("OnConnectionStatusChanged", 6001, 31415, "ONLINE")
  t.eq(total(), 0, "repeat ONLINE writes nothing")
  sim.call("OnConnectionStatusChanged", 6001, 31415, "OFFLINE")
  t.eq(sim.dvars.Online, "0", "OFFLINE -> 0")
  t.eq(total(), 1, "one write")
end)

t.test("fan vars: realistic state writes each variable once; identical state writes nothing", function()
  load_fan()
  clear()
  -- mode 1, speed 3, forward, whoosh off
  send_state({ mode = 1, speed = 3, reverse = false, whoosh = false })
  t.eq(sim.dvars.FanMode, "on", "FanMode on")
  t.eq(sim.dvars.Power, "1", "Power 1")
  t.eq(sim.dvars.FanSpeed, "3", "FanSpeed 3")
  t.eq(sim.dvars.Direction, "forward", "Direction forward")
  t.eq(sim.dvars.Whoosh, "0", "Whoosh 0")
  for _, n in ipairs({ "FanMode", "Power", "FanSpeed", "Direction" }) do t.eq(sets(n), 1, n .. " written once") end
  clear()
  send_state({ mode = 1, speed = 3, reverse = false, whoosh = false })
  t.eq(total(), 0, "identical state writes nothing")
  -- single-field change: speed only
  send_state({ mode = 1, speed = 4, reverse = false, whoosh = false })
  t.eq(total(), 1, "one write")
  t.eq(sets("FanSpeed"), 1, "FanSpeed written")
  t.eq(sim.dvars.FanSpeed, "4", "FanSpeed 4")
  clear()
  -- single-field change: direction only
  send_state({ mode = 1, speed = 4, reverse = true, whoosh = false })
  t.eq(total(), 1, "one write")
  t.eq(sim.dvars.Direction, "reverse", "Direction reverse")
  clear()
  send_state({ mode = 1, speed = 4, reverse = true, whoosh = true })
  t.eq(total(), 1, "one write")
  t.eq(sim.dvars.Whoosh, "1", "Whoosh 1")
end)

t.test("fan vars: mode mapping off/on/auto/other and speed rules", function()
  load_fan()
  send_state({ mode = 0, speed = 0, reverse = false, whoosh = false })
  t.eq(sim.dvars.FanMode, "off", "mode 0 -> off")
  t.eq(sim.dvars.Power, "0", "off -> Power 0")
  t.eq(sim.dvars.FanSpeed, "0", "off -> speed 0")
  send_state({ mode = 2, speed = 5, reverse = true })
  t.eq(sim.dvars.FanMode, "auto", "mode 2 -> auto")
  t.eq(sim.dvars.Power, "1", "auto -> Power 1")
  t.eq(sim.dvars.FanSpeed, "5", "auto -> speed 5")
  t.eq(sim.dvars.Direction, "reverse", "reverse")
  send_state({ mode = 0, speed = 5 })
  t.eq(sim.dvars.FanMode, "off", "off again")
  t.eq(sim.dvars.FanSpeed, "0", "speed 0 while off even when speed reported 5")
  send_state({ mode = 7, speed = 2 })
  t.eq(sim.dvars.FanMode, "unknown", "other mode -> unknown")
  t.eq(sim.dvars.Power, "0", "other mode -> Power 0")
  send_state({ mode = 1, speed = 6 })
  t.eq(sim.dvars.FanMode, "on", "on")
  t.eq(sim.dvars.FanSpeed, "6", "speed 6")
end)

t.test("fan vars: speed-only message uses last known mode; mode-only uses last speed", function()
  load_fan()
  send_state({ mode = 1, speed = 2 })
  clear()
  send_state({ speed = 6 })
  t.eq(sim.dvars.FanSpeed, "6", "speed-only message while running")
  t.eq(total(), 1, "only FanSpeed written")
  clear()
  send_state({ mode = 0 })
  t.eq(sim.dvars.FanMode, "off", "mode-only off")
  t.eq(sim.dvars.FanSpeed, "0", "speed 0 while off")
  t.eq(sim.dvars.Power, "0", "Power 0")
  clear()
  send_state({ speed = 4 })
  t.eq(sim.dvars.FanSpeed, "0", "speed-only while off stays 0")
  t.eq(total(), 0, "no write")
  send_state({ mode = 1 })
  t.eq(sim.dvars.FanSpeed, "4", "mode-only on uses latest speed")
  t.eq(sim.dvars.FanMode, "on", "mode on")
end)

t.test("fan vars: missing fields leave variables unwritten; light fields write no fan variable; commit frame works", function()
  load_fan()
  send_state({ mode = 1, speed = 3, reverse = true, whoosh = true })
  clear()
  send_state({ whoosh = false })
  t.eq(total(), 1, "only Whoosh written")
  t.eq(sim.dvars.Whoosh, "0", "Whoosh 0")
  t.eq(sim.dvars.Direction, "reverse", "Direction kept")
  t.eq(sim.dvars.FanMode, "on", "FanMode kept")
  clear()
  send_state({ lmode = 1, lbright = 70 })
  t.eq(total(), 0, "light fields write no fan variable")
  send_state({ reverse = false }, true)
  t.eq(sim.dvars.Direction, "forward", "Commit frame updates Direction")
  t.eq(total(), 1, "one write")
end)

t.test("fan vars: proxy commands write no variable", function()
  load_fan()
  sim.call("OnConnectionStatusChanged", 6001, 31415, "ONLINE")
  send_state({ mode = 1, speed = 3, reverse = false, whoosh = false })
  clear()
  sim.call("ReceivedFromProxy", 5001, "SET_SPEED", { SPEED = "5" })
  sim.call("ReceivedFromProxy", 5001, "SET_DIRECTION", { DIRECTION = "REVERSE" })
  sim.call("ReceivedFromProxy", 5001, "OFF", {})
  sim.call("ReceivedFromProxy", 5001, "ON", {})
  t.eq(total(), 0, "no variable written by proxy commands")
  t.eq(sim.dvars.FanSpeed, "3", "FanSpeed unchanged")
  t.eq(sim.dvars.Direction, "forward", "Direction unchanged")
end)

-- ---- light child ----

local function load_light()
  clear()
  local ok = sim.load_driver(LGT_LUA, { xml = LGT_XML, deviceId = 300,
    before = function(s) s.bind(300, 1, 100) end })
  t.ok(ok, "light loaded: " .. tostring(sim.errors[1]))
end
local function hk(power, level, online)
  sim.exec("HK_LIGHT", { POWER = power, LEVEL = level, HASLIGHT = "1", ONLINE = online, FANNAME = "Fan A" })
end

t.test("light vars: AddVariable once per name; second OnDriverInit adds nothing", function()
  load_light()
  local want = { LightState = { "unknown", "STRING" }, LightLevel = { "0", "NUMBER" }, Online = { "0", "BOOL" } }
  for name, w in pairs(want) do
    local a = spy.adds[name]
    t.ok(a ~= nil, name .. " added")
    t.eq(#a, 1, name .. " added once")
    t.eq(a[1].v, w[1], name .. " default")
    t.eq(a[1].ty, w[2], name .. " type")
    t.eq(a[1].ro, true, name .. " read-only flag")
    t.eq(a[1].hid, false, name .. " hidden flag")
  end
  clear()
  sim.call("OnDriverInit")
  local n = 0
  for _ in pairs(spy.adds) do n = n + 1 end
  t.eq(n, 0, "second OnDriverInit adds nothing")
end)

t.test("light vars: HK_LIGHT writes once, identical writes nothing, single change writes one", function()
  load_light()
  clear()
  hk("ON", "60", "1")
  t.eq(sim.dvars.LightState, "on", "LightState on")
  t.eq(sim.dvars.LightLevel, "60", "LightLevel 60")
  t.eq(sim.dvars.Online, "1", "Online 1")
  for _, n in ipairs({ "LightState", "LightLevel", "Online" }) do t.eq(sets(n), 1, n .. " written once") end
  clear()
  hk("ON", "60", "1")
  t.eq(total(), 0, "identical update writes nothing")
  hk("ON", "35", "1")
  t.eq(total(), 1, "one write")
  t.eq(sim.dvars.LightLevel, "35", "LightLevel 35")
  clear()
  hk("OFF", "35", "1")
  t.eq(sim.dvars.LightState, "off", "LightState off")
  t.eq(sim.dvars.LightLevel, "0", "LightLevel 0 when off")
  t.eq(total(), 2, "two writes")
  clear()
  hk("OFF", "80", "1")
  t.eq(total(), 0, "level change while off writes nothing")
  hk("OFF", "80", "0")
  t.eq(sim.dvars.Online, "0", "Online 0")
  t.eq(total(), 1, "one write")
end)

t.test("light vars: proxy commands write nothing", function()
  load_light()
  hk("ON", "60", "1")
  clear()
  sim.call("ReceivedFromProxy", 5001, "ON", {})
  sim.call("ReceivedFromProxy", 5001, "SET_LEVEL", { LEVEL = "35" })
  sim.call("ReceivedFromProxy", 5001, "OFF", {})
  t.eq(total(), 0, "no write by proxy commands")
  t.eq(sim.dvars.LightLevel, "60", "LightLevel unchanged")
  t.eq(sim.dvars.LightState, "on", "LightState unchanged")
end)

t.finish("haiku-senseme-vars")
