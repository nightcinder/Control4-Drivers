local sim = require("c4sim")
local t   = require("t")
local C4  = sim.C4

local LIFX_LUA = "drivers/lifx-lan/LIFX_LAN_driver.lua"
local LIFX_XML = "drivers/lifx-lan/LIFX_LAN_driver.xml"
local MAC = "d073d5010203"

-- Permanent spy: counts every C4:SetVariable / C4:AddVariable call per name; reset at each load.
local spy = { sets = {}, adds = {}, last = {} }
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

local function u16(v)
  v = math.floor(v) % 65536
  return string.char(v % 256, math.floor(v / 256))
end
local function u32(v)
  v = math.floor(v) % 4294967296
  return string.char(v % 256, math.floor(v / 256) % 256, math.floor(v / 65536) % 256, math.floor(v / 16777216) % 256)
end
local function hex2bin(h)
  return (h:gsub("%x%x", function(b) return string.char(tonumber(b, 16)) end))
end
local function pkt(msgType, macHex, payload)
  payload = payload or ""
  return u16(36 + #payload) .. u16(1024) .. u32(12345) .. hex2bin(macHex) .. "\0\0"
    .. "\0\0\0\0\0\0" .. string.char(0, 1) .. "\0\0\0\0\0\0\0\0" .. u16(msgType) .. "\0\0" .. payload
end
local function lightState(mac, bri, kelvin, sat, power)
  local p = u16(0) .. u16(sat) .. u16(bri) .. u16(kelvin) .. u16(0) .. u16(power)
    .. ("Lamp" .. string.rep("\0", 28)) .. string.rep("\0", 8)
  return pkt(107, mac, p)
end
local function statePower(mac, level) return pkt(118, mac, u16(level)) end
local function stateVersion(mac, pid) return pkt(33, mac, u32(1) .. u32(pid) .. u32(0)) end
local pct = function(p) return math.floor(p * 65535 / 100 + 0.5) end

local function load(props)
  clear()
  local p = { ["Bulb MAC"] = MAC, ["Bulb IP"] = "192.0.2.50", ["Broadcast Address"] = "192.0.2.255", ["Poll Seconds"] = "15" }
  for k, v in pairs(props or {}) do p[k] = v end
  local ok = sim.load_driver(LIFX_LUA, { xml = LIFX_XML, deviceId = 100, properties = p })
  t.ok(ok, "lifx loaded: " .. tostring(sim.errors[1]))
end

t.test("lifx vars: AddVariable once per name with default and type; second OnDriverInit adds nothing", function()
  load()
  local want = {
    Power = { "0", "BOOL" }, Level = { "0", "NUMBER" }, ColorTemp = { "0", "NUMBER" },
    ColorMode = { "unknown", "STRING" }, Online = { "0", "BOOL" },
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
  t.eq(sim.dvars.Power, "0", "default Power")
  t.eq(sim.dvars.ColorMode, "unknown", "default ColorMode")
end)

t.test("lifx vars: realistic LightState writes each variable once; identical state writes nothing", function()
  load()
  sim.net_receive(6002, stateVersion(MAC, 50))
  clear()
  -- Den Lamp: on, 90 %, 2750 K, white
  local ls = lightState(MAC, pct(90), 2750, 0, 65535)
  sim.net_receive(6002, ls)
  t.eq(sim.dvars.Power, "1", "Power")
  t.eq(sim.dvars.Level, "90", "Level")
  t.eq(sim.dvars.ColorTemp, "2750", "ColorTemp")
  t.eq(sim.dvars.ColorMode, "white", "ColorMode")
  t.eq(sim.dvars.Online, "1", "Online")
  for _, n in ipairs({ "Power", "Level", "ColorTemp", "ColorMode" }) do t.eq(sets(n), 1, n .. " written once") end
  clear()
  sim.net_receive(6002, ls)
  t.eq(total(), 0, "identical LightState writes nothing")
  -- single field change: brightness only
  sim.net_receive(6002, lightState(MAC, pct(40), 2750, 0, 65535))
  t.eq(total(), 1, "only one variable written")
  t.eq(sets("Level"), 1, "Level written")
  t.eq(sim.dvars.Level, "40", "Level 40")
  clear()
  -- kelvin only (Table Lamp style value)
  sim.net_receive(6002, lightState(MAC, pct(40), 3010, 0, 65535))
  t.eq(total(), 1, "kelvin change writes one")
  t.eq(sets("ColorTemp"), 1, "ColorTemp written")
  t.eq(sim.dvars.ColorTemp, "3010", "ColorTemp 3010")
end)

t.test("lifx vars: power off writes Power 0 and Level 0; colour mode by saturation and product", function()
  load()
  sim.net_receive(6002, stateVersion(MAC, 27)) -- colour-capable product
  sim.net_receive(6002, lightState(MAC, pct(40), 3010, 65535, 65535))
  t.eq(sim.dvars.ColorMode, "color", "saturated -> color")
  clear()
  sim.net_receive(6002, lightState(MAC, pct(40), 3010, 3299, 65535))
  t.eq(sim.dvars.ColorMode, "white", "saturation below 3300 -> white")
  t.eq(total(), 1, "only ColorMode written")
  sim.net_receive(6002, lightState(MAC, pct(40), 3010, 3300, 65535))
  t.eq(sim.dvars.ColorMode, "color", "saturation 3300 -> color")
  clear()
  sim.net_receive(6002, lightState(MAC, pct(40), 3010, 3300, 0))
  t.eq(sim.dvars.Power, "0", "off -> Power 0")
  t.eq(sim.dvars.Level, "0", "off -> Level 0")
  t.eq(total(), 2, "only Power and Level written")
  -- white-only product forces white even with high saturation
  load()
  sim.net_receive(6002, stateVersion(MAC, 50))
  sim.net_receive(6002, lightState(MAC, pct(90), 2750, 65535, 65535))
  t.eq(sim.dvars.ColorMode, "white", "white-only product -> white")
end)

t.test("lifx vars: StatePower updates Power and Level only after an accepted LightState", function()
  load()
  sim.net_receive(6002, stateVersion(MAC, 50))
  clear()
  sim.net_receive(6002, statePower(MAC, 65535))
  t.eq(sets("Power"), 0, "no Power write before LightState")
  t.eq(sets("Level"), 0, "no Level write before LightState")
  t.eq(sim.dvars.Online, "1", "StatePower marks Online")
  sim.net_receive(6002, lightState(MAC, pct(90), 2750, 0, 65535))
  clear()
  sim.net_receive(6002, statePower(MAC, 0))
  t.eq(sim.dvars.Power, "0", "Power 0")
  t.eq(sim.dvars.Level, "0", "Level 0")
  t.eq(total(), 2, "two writes")
  clear()
  sim.net_receive(6002, statePower(MAC, 65535))
  t.eq(sim.dvars.Power, "1", "Power 1")
  t.eq(sim.dvars.Level, "90", "Level from last known brightness")
  t.eq(total(), 2, "two writes")
  clear()
  sim.net_receive(6002, statePower(MAC, 65535))
  t.eq(total(), 0, "identical StatePower writes nothing")
end)

t.test("lifx vars: proxy commands write none of Power/Level/ColorTemp/ColorMode", function()
  load()
  sim.net_receive(6002, stateVersion(MAC, 27))
  sim.net_receive(6002, lightState(MAC, pct(40), 3010, 0, 65535))
  clear()
  sim.call("ReceivedFromProxy", 5001, "ON", {})
  sim.call("ReceivedFromProxy", 5001, "SET_LEVEL", { LEVEL = "80" })
  sim.call("ReceivedFromProxy", 5001, "SET_BRIGHTNESS_TARGET", { LIGHT_BRIGHTNESS_TARGET = "20", RATE = "250" })
  sim.call("ReceivedFromProxy", 5001, "SET_COLOR_TARGET",
    { LIGHT_COLOR_TARGET_X = "0.3", LIGHT_COLOR_TARGET_Y = "0.6", LIGHT_COLOR_TARGET_MODE = "0" })
  sim.call("ReceivedFromProxy", 5001, "OFF", {})
  for _, n in ipairs({ "Power", "Level", "ColorTemp", "ColorMode" }) do
    t.eq(sets(n), 0, n .. " not written by proxy command")
  end
  t.eq(sim.dvars.Power, "1", "Power unchanged")
  t.eq(sim.dvars.Level, "40", "Level unchanged")
end)

t.test("lifx vars: LightState within 3 s of a command is ignored until resync Get; Online still set", function()
  load()
  sim.net_receive(6002, stateVersion(MAC, 50))
  sim.net_receive(6002, lightState(MAC, pct(90), 2750, 0, 65535))
  clear()
  sim.call("ReceivedFromProxy", 5001, "SET_LEVEL", { LEVEL = "30" })
  sim.advance(1000)
  sim.net_receive(6002, lightState(MAC, pct(55), 2000, 0, 65535))
  for _, n in ipairs({ "Power", "Level", "ColorTemp", "ColorMode" }) do
    t.eq(sets(n), 0, n .. " not written by ignored reply")
  end
  t.eq(sim.dvars.Level, "90", "Level kept")
  sim.advance(2000)  -- 3 s after command, resync Get (3.5 s) not yet sent
  sim.net_receive(6002, lightState(MAC, pct(55), 2000, 0, 65535))
  t.eq(sets("Level"), 0, "still ignored until resync Get goes out")
  sim.advance(1000)  -- resync Get sent
  sim.net_receive(6002, lightState(MAC, pct(30), 2000, 0, 65535))
  t.eq(sim.dvars.Level, "30", "accepted after resync")
  t.eq(sim.dvars.ColorTemp, "2000", "ColorTemp accepted")
  t.eq(sets("Level"), 1, "Level written once")
end)

t.test("lifx vars: ignored LightState still marks Online", function()
  load()
  t.eq(sim.dvars.Online, "0", "Online default")
  sim.call("ReceivedFromProxy", 5001, "ON", {})
  clear()
  sim.net_receive(6002, lightState(MAC, pct(90), 2750, 0, 65535))
  t.eq(sim.dvars.Online, "1", "Online set by ignored reply")
  t.eq(sets("Online"), 1, "Online written once")
  t.eq(sets("Power") + sets("Level") + sets("ColorTemp") + sets("ColorMode"), 0, "no state written")
end)

t.test("lifx vars: Online goes 0 on the 4th unanswered poll, a reply resets the count", function()
  load()
  sim.net_receive(6002, lightState(MAC, pct(90), 2750, 0, 65535))
  t.eq(sim.dvars.Online, "1", "Online 1 after reply")
  clear()
  sim.advance(15000 * 3)
  t.eq(sim.dvars.Online, "1", "still online after 3 unanswered polls")
  t.eq(sets("Online"), 0, "no write yet")
  sim.advance(15000)
  t.eq(sim.dvars.Online, "0", "offline on 4th unanswered poll")
  t.eq(sets("Online"), 1, "one write")
  sim.advance(15000 * 3)
  t.eq(sets("Online"), 1, "no repeat write while offline")
  -- reply from a different MAC on the unicast binding brings it back
  sim.net_receive(6002, statePower("d073d5ffffff", 65535))
  t.eq(sim.dvars.Online, "1", "unicast-binding reply sets Online")
  -- reply resets the count
  sim.advance(15000 * 3)
  sim.net_receive(6002, stateVersion(MAC, 50))
  sim.advance(15000 * 3)
  t.eq(sim.dvars.Online, "1", "count reset by reply")
  sim.advance(15000)
  t.eq(sim.dvars.Online, "0", "offline after 4 more")
end)

t.test("lifx vars: unconfigured bulb never counts polls", function()
  load({ ["Bulb MAC"] = "", ["Bulb IP"] = "" })
  clear()
  sim.advance(15000 * 8)
  t.eq(sets("Online"), 0, "no Online write when not configured")
end)

t.finish("lifx-lan-vars")
