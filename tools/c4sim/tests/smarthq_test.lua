local sim = require("c4sim")
local t   = require("t")

local BRIDGE_LUA = "drivers/smarthq-bridge/driver.lua"
local BRIDGE_XML = "drivers/smarthq-bridge/driver.xml"
local APP_LUA    = "drivers/smarthq-appliance/driver.lua"
local APP_XML    = "drivers/smarthq-appliance/driver.xml"
local HOOD_LUA   = "drivers/smarthq-hood-light/driver.lua"
local HOOD_XML   = "drivers/smarthq-hood-light/driver.xml"

local SAMPLE_INVENTORY = '[' ..
  '{"id":"app-oven","type":"oven","nickname":"Wall Oven","online":true,"erds":{' ..
    '"UPPER_OVEN_CURRENT_STATE":"Preheat",' ..
    '"UPPER_OVEN_DISPLAY_TEMPERATURE":"350",' ..
    '"UPPER_OVEN_COOK_TIME_REMAINING":600,' ..
    '"UPPER_OVEN_COOK_MODE":"Bake"' ..
  '}},' ..
  '{"id":"app-hood","type":"hood","nickname":"Range Hood","online":true,"erds":{' ..
    '"HOOD_LIGHT_LEVEL":"DIM",' ..
    '"HOOD_FAN_SPEED":"LOW"' ..
  '}}' ..
']'

t.test("smarthq bridge: poll inventory, register children, hood cmd, unreachable event", function()
  local ok = sim.load_driver(BRIDGE_LUA, {
    xml = BRIDGE_XML,
    deviceId = 100,
    properties = {
      Host = "192.0.2.20",
      Port = "8789",
      ["Poll Interval"] = "60",
      ["Auto Create Children"] = "Off",
    },
  })
  t.ok(ok, "bridge loaded: " .. tostring(sim.errors[1]))
  t.eq(sim._store["Driver Version"], "0.3.10", "bridge version 0.3.10")

  -- Register one appliance child and one hood light child.
  sim.exec("SH_REGISTER", { CHILD_ID = "201", APPLIANCE_ID = "app-oven", KIND = "oven" })
  sim.exec("SH_REGISTER", { CHILD_ID = "202", APPLIANCE_ID = "app-hood", KIND = "hood" })

  sim.queue_http("/inventory", SAMPLE_INVENTORY, 200)
  sim.sent = {}
  sim.exec("LUA_ACTION", { ACTION = "REFRESH_NOW" })
  sim.advance(0)
  t.ok(string.find(sim._store["Status"] or "", "Connected, polled", 1, true) ~= nil, "bridge status Connected")

  -- Check SH_STATUS pushed to oven and hood children.
  local sawOven, sawHood = false, false
  for _, s in ipairs(sim.sent) do
    if s.cmd == "SH_STATUS" and s.id == 201 and s.params.STATE == "Preheat" then sawOven = true end
    if s.cmd == "SH_STATUS" and s.id == 202 and s.params.STATE == "DIM" then sawHood = true end
  end
  t.ok(sawOven, "SH_STATUS pushed to oven child")
  t.ok(sawHood, "SH_STATUS pushed to hood child")

  -- List Appliances action populates property.
  sim.queue_http("/inventory", SAMPLE_INVENTORY, 200)
  sim.exec("LUA_ACTION", { ACTION = "LIST_APPLIANCES" })
  sim.advance(0)
  t.ok(string.find(sim._store["Appliance List"] or "", "app-oven | oven | Wall Oven", 1, true) ~= nil,
       "Appliance List contains oven")

  -- Hood command forwards POST /appliances/app-hood/command and pushes updated state.
  sim.queue_http("/command", '{"online":true,"light_level":"HIGH","fan_speed":"MED"}', 200)
  sim.sent = {}
  sim.exec("SH_HOOD_CMD", { CHILD_ID = "202", APPLIANCE_ID = "app-hood", LEVEL = "on" })
  sim.advance(0)
  local post = sim.http[#sim.http]
  t.eq(post.method, "POST", "hood command sent POST")
  t.ok(string.find(post.body or "", '"level":"on"', 1, true) ~= nil, "POST body sets level on")
  local hoodUp = sim.last_sent("SH_STATUS")
  t.ok(hoodUp ~= nil and hoodUp.id == 202 and hoodUp.params.STATE == "HIGH", "updated hood status pushed")

  -- Bridge unreachable (HTTP 503) fires event 1 via FireEventByID and pushes REACHABLE=false.
  sim.events = {}
  sim.sent = {}
  sim.queue_http("/inventory", '{"last_error":"session expired"}', 503)
  sim.exec("REFRESH_NOW", {})
  sim.advance(0)
  t.eq(#sim.events, 1, "Bridge Unreachable event fired")
  t.eq(sim.events[1].id, 1, "Bridge Unreachable uses numeric event ID 1")
  local reach = sim.last_sent("SH_PARENT")
  t.ok(reach ~= nil and reach.params.REACHABLE == "false", "children notified bridge unreachable")
end)

-- ---------- ROBO-HQ-LR-1: a child bound after loading registers ----------
local function count(cmd, id)
  local n = 0
  for _, s in ipairs(sim.sent) do if s.cmd == cmd and (id == nil or s.id == id) then n = n + 1 end end
  return n
end

t.test("smarthq hub: greets a child on bind, drops it on unbind", function()
  sim.load_driver(BRIDGE_LUA, { xml = BRIDGE_XML, deviceId = 100, properties = { Host = "192.0.2.20", Port = "8789", ["Auto Create Children"] = "Off" } })
  sim.sent = {}
  sim.call("OnBindingChanged", 9, "OTHER", true, 201, 1)
  t.eq(count("SH_HELLO"), 0, "another connection is ignored")
  sim.call("OnBindingChanged", 1, "SMARTHQ_BRIDGE", true, 201, 1)
  t.eq(count("SH_HELLO", 201), 1, "greeted on bind")
  sim.exec("SH_REGISTER", { CHILD_ID = "201", APPLIANCE_ID = "app-oven", KIND = "oven" })
  sim.call("OnBindingChanged", 1, "SMARTHQ_BRIDGE", false, 201, 1)
  sim.sent = {}
  sim.queue_http("/inventory", SAMPLE_INVENTORY, 200)
  sim.exec("REFRESH_NOW", {})
  sim.advance(0)
  t.eq(count("SH_STATUS", 201), 0, "no status after unbind")
  t.eq(#sim.errors, 0, "no Lua errors: " .. tostring(sim.errors[1]))
end)

t.test("smarthq hub: a good poll greets a bound child that never registered", function()
  local real = sim.C4.GetBoundConsumerDevices
  sim.C4.GetBoundConsumerDevices = function() return { [201] = "Oven", [202] = "Hood" } end
  sim.load_driver(BRIDGE_LUA, { xml = BRIDGE_XML, deviceId = 100, properties = { Host = "192.0.2.20", Port = "8789", ["Auto Create Children"] = "Off" } })
  sim.exec("SH_REGISTER", { CHILD_ID = "202", APPLIANCE_ID = "app-hood", KIND = "hood" })
  sim.sent = {}
  sim.queue_http("/inventory", SAMPLE_INVENTORY, 200)
  sim.exec("REFRESH_NOW", {})
  sim.advance(0)
  sim.C4.GetBoundConsumerDevices = real
  t.eq(count("SH_HELLO", 201), 1, "asked to register")
  t.eq(count("SH_HELLO", 202), 0, "a registered child is not asked")
end)

for _, c in ipairs({
  { "appliance", APP_LUA, APP_XML, { ["Appliance Type"] = "Oven", ["Appliance ID"] = "app-oven" } },
  { "hood light", HOOD_LUA, HOOD_XML, { ["Appliance ID"] = "app-hood" } },
}) do
  t.test("smarthq " .. c[1] .. ": registers when it is bound after loading", function()
    sim.load_driver(c[2], { xml = c[3], deviceId = 201, properties = c[4] })
    sim.advance(1000)
    t.eq(count("SH_REGISTER"), 0, "not bound yet")
    sim.bind(201, 1, 100)
    sim.call("OnBindingChanged", 5001, "LIGHT_V2", true, 14, 1)
    t.eq(count("SH_REGISTER"), 0, "another connection is ignored")
    sim.call("OnBindingChanged", 1, "SMARTHQ_BRIDGE", true, 100, 1)
    t.eq(count("SH_REGISTER", 100), 1, "registered with the hub")
    t.eq(sim._store["Status"], "Waiting for SmartHQ Bridge", "Status")
    sim.call("OnBindingChanged", 1, "SMARTHQ_BRIDGE", false, 100, 1)
    t.eq(sim._store["Status"], "Not connected: bind SmartHQ Bridge in Connections", "Status after unbind")
    t.eq(#sim.errors, 0, "no Lua errors: " .. tostring(sim.errors[1]))
  end)
end

t.test("smarthq appliance: oven events, door-left-open, and dryer cycle done", function()
  local ok = sim.load_driver(APP_LUA, {
    xml = APP_XML,
    deviceId = 201,
    properties = {
      ["Appliance Type"] = "Oven",
      ["Appliance ID"] = "app-oven",
      ["Door Open Alert Minutes"] = "2",
    },
    before = function(s) s.bind(201, 1, 100) end,
  })
  t.ok(ok, "appliance loaded: " .. tostring(sim.errors[1]))
  t.eq(sim._store["Driver Version"], "0.3.5", "appliance version 0.3.5")

  sim.exec("SH_HELLO", {})
  local reg = sim.last_sent("SH_REGISTER")
  t.ok(reg ~= nil and reg.id == 100 and reg.params.APPLIANCE_ID == "app-oven", "child registers on SH_HELLO")

  -- First update records baseline without firing events.
  sim.exec("SH_STATUS", {
    ONLINE = "true", ACTIVE = "true", STATE = "Preheating", DOOR = "Open",
    TEMP = "325", TIME = "180", CYCLE = "Bake",
  })
  t.eq(#sim.events, 0, "baseline SH_STATUS fires no events")
  t.eq(sim._store["Temperature"], "325 F", "Temperature formatted with F")

  -- Advance 130s (> 2 min), transition out of Preheat with TIME=0 and door still open.
  sim.advance(130000)
  sim.exec("SH_STATUS", {
    ONLINE = "true", ACTIVE = "true", STATE = "Baking", DOOR = "Open",
    TEMP = "350", TIME = "0", CYCLE = "Bake",
  })
  local evts = {}
  for _, e in ipairs(sim.events) do
    evts[e.id] = true
  end
  t.ok(evts[1], "Oven Preheated event (1) fired")
  t.ok(evts[2], "Oven Timer Done event (2) fired")
  t.ok(evts[6], "Door Left Open event (6) fired")

  -- Verify SH_CONFIGURE on a dryer also works and fires Dryer Done (5).
  sim.events = {}
  ok = sim.load_driver(APP_LUA, {
    xml = APP_XML,
    deviceId = 203,
    before = function(s) s.bind(203, 1, 100) end,
  })
  t.ok(ok, "dryer loaded")
  sim.exec("SH_CONFIGURE", { APPLIANCE_ID = "app-dryer", APPLIANCE_TYPE = "Dryer" })
  t.eq(sim._store["Appliance Type"], "Dryer", "SH_CONFIGURE updated Appliance Type")
  sim.exec("SH_STATUS", { ONLINE = "true", ACTIVE = "true", STATE = "Running", TIME = "120" })
  sim.exec("SH_STATUS", { ONLINE = "true", ACTIVE = "false", STATE = "Idle", TIME = "0" })
  t.eq(#sim.events, 1, "Dryer Done fired")
  t.eq(sim.events[1].id, 5, "Dryer Done event ID is 5")
end)

t.test("smarthq hood light: proxy level mapping and status sync", function()
  local ok = sim.load_driver(HOOD_LUA, {
    xml = HOOD_XML,
    deviceId = 202,
    properties = { ["Appliance ID"] = "app-hood" },
    before = function(s) s.bind(202, 1, 100) end,
  })
  t.ok(ok, "hood light loaded: " .. tostring(sim.errors[1]))

  sim.sent = {}
  sim.exec("SH_STATUS", { STATE = "DIM", FAN = "LOW" })
  t.eq(sim._store["Status"], "Hood light dim, fan LOW", "Status reflects dim")
  local bc = sim.last_sent("LIGHT_BRIGHTNESS_CHANGED")
  t.ok(bc ~= nil and tonumber(bc.params.LIGHT_BRIGHTNESS_CURRENT) == 33, "DIM notifies LIGHT_BRIGHTNESS_CHANGED 33")
  t.ok(sim.last_sent("LIGHT_LEVEL") ~= nil, "DIM notifies LIGHT_LEVEL")
  t.ok(sim.last_sent("LIGHT_CHANGED") == nil, "no legacy LIGHT_CHANGED")

  sim.sent = {}
  sim.exec("SH_STATUS", { STATE = "HIGH", FAN = "OFF", ONLINE = "true" })
  t.eq(tonumber(sim.last_sent("LIGHT_BRIGHTNESS_CHANGED").params.LIGHT_BRIGHTNESS_CURRENT), 100, "HIGH notifies 100")
  t.eq(sim.last_sent("ONLINE_CHANGED").params.STATE, "true", "ONLINE true notifies ONLINE_CHANGED")

  sim.sent = {}
  sim.exec("SH_STATUS", { STATE = "HIGH", FAN = "OFF" })
  t.ok(sim.last_sent("LIGHT_BRIGHTNESS_CHANGED") == nil, "same level is not re-notified")

  sim.sent = {}
  sim.exec("SH_STATUS", { STATE = "OFF", FAN = "OFF" })
  t.eq(tonumber(sim.last_sent("LIGHT_BRIGHTNESS_CHANGED").params.LIGHT_BRIGHTNESS_CURRENT), 0, "OFF notifies 0")

  sim.sent = {}
  sim.call("ReceivedFromProxy", 5001, "SET_BRIGHTNESS_TARGET", { LIGHT_BRIGHTNESS_TARGET = "20" })
  t.eq(sim.last_sent("SH_HOOD_CMD").params.LEVEL, "dim", "slider 20 sends dim")
  sim.call("ReceivedFromProxy", 5001, "TOGGLE", {})
  t.eq(sim.last_sent("SH_HOOD_CMD").params.LEVEL, "on", "TOGGLE while off sends on")

  sim.sent = {}
  sim.call("ReceivedFromProxy", 5001, "SET_LEVEL", { LEVEL = "50" })
  t.eq(sim.last_sent("SH_HOOD_CMD").params.LEVEL, "dim", "level 50 sends dim")
  sim.call("ReceivedFromProxy", 5001, "SET_LEVEL", { LEVEL = "90" })
  t.eq(sim.last_sent("SH_HOOD_CMD").params.LEVEL, "on", "level 90 sends on")
  sim.call("ReceivedFromProxy", 5001, "OFF", {})
  t.eq(sim.last_sent("SH_HOOD_CMD").params.LEVEL, "off", "OFF sends off")
end)

-- ===== Hood light Director variables (contract tests) =====
local function hoodSpy()
  local s = { counts = {}, adds = {}, origSet = C4.SetVariable, origAdd = C4.AddVariable }
  C4.SetVariable = function(self, n, v)
    s.counts[n] = (s.counts[n] or 0) + 1
    return s.origSet(self, n, v)
  end
  C4.AddVariable = function(self, n, v, ty, ro, hid)
    s.adds[n] = s.adds[n] or {}
    table.insert(s.adds[n], { v, ty })
    return s.origAdd(self, n, v, ty, ro, hid)
  end
  function s.restore() C4.SetVariable = s.origSet; C4.AddVariable = s.origAdd end
  function s.reset() s.counts = {} end
  function s.total() local n = 0; for _, c in pairs(s.counts) do n = n + c end; return n end
  return s
end

local function loadHood()
  return sim.load_driver(HOOD_LUA, {
    xml = HOOD_XML, deviceId = 202,
    properties = { ["Appliance ID"] = "app-hood" },
    before = function(s) s.bind(202, 1, 100) end,
  })
end

t.test("smarthq hood light: blank default Appliance ID asks for one and does not register", function()
  local ok = sim.load_driver(HOOD_LUA, {
    xml = HOOD_XML, deviceId = 202,
    before = function(s) s.bind(202, 1, 100) end,
  })
  t.ok(ok, "loaded: " .. tostring(sim.errors[1]))
  t.eq(sim.Properties["Appliance ID"] or "", "", "Appliance ID default is blank")
  t.eq(sim._store["Status"], "Set the Appliance ID", "Status asks for the ID")
  t.ok(sim.last_sent("SH_REGISTER") == nil, "no SH_REGISTER without an ID")
end)

t.test("hood vars: AddVariable once per name with right type and default", function()
  local sp = hoodSpy()
  local ok = loadHood()
  sp.restore()
  t.ok(ok, "loaded: " .. tostring(sim.errors[1]))
  t.eq(sim._store["Driver Version"], "0.3.7", "hood version 0.3.7")
  local want = { LightState = { "unknown", "STRING" }, LightLevel = { "0", "NUMBER" }, FanSpeed = { "unknown", "STRING" },
                 Online = { "0", "BOOL" }, BridgeReachable = { "0", "BOOL" } }
  for n, w in pairs(want) do
    t.eq(sp.adds[n] and #sp.adds[n], 1, n .. " added once")
    t.eq(sp.adds[n] and sp.adds[n][1][1], w[1], n .. " default")
    t.eq(sp.adds[n] and sp.adds[n][1][2], w[2], n .. " type")
    t.eq(sim.dvars[n], w[1], n .. " holds default after load")
  end
end)

t.test("hood vars: realistic status sets each variable once, repeat writes nothing", function()
  loadHood()
  local sp = hoodSpy()
  -- Real bridge payload today: light OFF, fan OFF, online.
  sim.exec("SH_STATUS", { STATE = "OFF", FAN = "OFF", ONLINE = "true" })
  local first = { state = sim.dvars.LightState, level = sim.dvars.LightLevel, fan = sim.dvars.FanSpeed, online = sim.dvars.Online,
                  counts = { LightState = sp.counts.LightState, LightLevel = sp.counts.LightLevel,
                             FanSpeed = sp.counts.FanSpeed, Online = sp.counts.Online }, total = sp.total() }
  sp.reset()
  sim.exec("SH_STATUS", { STATE = "OFF", FAN = "OFF", ONLINE = "true" })
  local repeated = sp.total()
  sp.reset()
  sim.exec("SH_STATUS", { STATE = "DIM", FAN = "OFF", ONLINE = "true" })
  local dim = { state = sim.dvars.LightState, level = sim.dvars.LightLevel, total = sp.total(),
                s = sp.counts.LightState, l = sp.counts.LightLevel }
  sp.reset()
  sim.exec("SH_STATUS", { STATE = "DIM", FAN = "LOW", ONLINE = "true" })
  local fan = { v = sim.dvars.FanSpeed, total = sp.total(), n = sp.counts.FanSpeed }
  sp.reset()
  sim.exec("SH_STATUS", { STATE = "HIGH", FAN = "LOW", ONLINE = "true" })
  local high = { state = sim.dvars.LightState, level = sim.dvars.LightLevel, total = sp.total() }
  sp.reset()
  sim.exec("SH_STATUS", { STATE = "ON", FAN = "LOW", ONLINE = "true" })
  local on = sp.total()
  sp.reset()
  sim.exec("SH_STATUS", { STATE = "HIGH", FAN = "LOW", ONLINE = "false" })
  local off = { v = sim.dvars.Online, total = sp.total() }
  sp.restore()

  t.eq(first.state, "off", "OFF -> LightState off")
  t.eq(first.level, "0", "OFF -> LightLevel 0")
  t.eq(first.fan, "off", "FAN OFF -> FanSpeed off")
  t.eq(first.online, "1", "ONLINE true -> Online 1")
  t.eq(first.counts.LightState, 1, "LightState written once")
  t.eq(first.counts.LightLevel, 1, "LightLevel written once")
  t.eq(first.counts.FanSpeed, 1, "FanSpeed written once")
  t.eq(first.counts.Online, 1, "Online written once")
  t.eq(repeated, 0, "identical repeat: zero SetVariable")
  t.eq(dim.state, "dim", "DIM -> dim")
  t.eq(dim.level, "33", "DIM -> 33")
  t.eq(dim.total, 2, "light change writes only LightState and LightLevel")
  t.eq(fan.v, "low", "LOW -> low")
  t.eq(fan.total, 1, "fan change writes only FanSpeed")
  t.eq(fan.n, 1, "FanSpeed written once")
  t.eq(high.state, "high", "HIGH -> high")
  t.eq(high.level, "100", "HIGH -> 100")
  t.eq(high.total, 2, "HIGH writes two variables")
  t.eq(on, 0, "ON after HIGH is the same state: zero writes")
  t.eq(off.v, "0", "ONLINE false -> Online 0")
  t.eq(off.total, 1, "online change writes only Online")
end)

t.test("hood vars: empty or unknown fields leave variables untouched; MED/BOOST lower-cased", function()
  loadHood()
  sim.exec("SH_STATUS", { STATE = "HIGH", FAN = "MED", ONLINE = "true" })
  local sp = hoodSpy()
  sim.exec("SH_STATUS", { STATE = "", FAN = "", ONLINE = "" })
  sim.exec("SH_STATUS", { STATE = "WEIRD" })
  sim.exec("SH_STATUS", {})
  local total = sp.total()
  sp.restore()
  t.eq(total, 0, "empty/unknown fields write nothing")
  t.eq(sim.dvars.LightState, "high", "LightState kept")
  t.eq(sim.dvars.LightLevel, "100", "LightLevel kept")
  t.eq(sim.dvars.FanSpeed, "med", "FanSpeed kept (med)")
  t.eq(sim.dvars.Online, "1", "Online kept")
  sim.exec("SH_STATUS", { STATE = "HIGH", FAN = "BOOST" })
  t.eq(sim.dvars.FanSpeed, "boost", "BOOST -> boost")
end)

t.test("hood vars: SH_PARENT sets BridgeReachable once per change", function()
  loadHood()
  local sp = hoodSpy()
  sim.exec("SH_PARENT", { REACHABLE = "true" })
  local a = { v = sim.dvars.BridgeReachable, n = sp.counts.BridgeReachable }
  sim.exec("SH_PARENT", { REACHABLE = "true" })
  local rep = sp.counts.BridgeReachable
  sim.exec("SH_PARENT", {})
  local absent = sp.counts.BridgeReachable
  sim.exec("SH_PARENT", { REACHABLE = "false" })
  local b = { v = sim.dvars.BridgeReachable, n = sp.counts.BridgeReachable }
  sp.restore()
  t.eq(a.v, "1", "REACHABLE true -> 1")
  t.eq(a.n, 1, "one write")
  t.eq(rep, 1, "repeat writes nothing")
  t.eq(absent, 1, "absent REACHABLE leaves it")
  t.eq(b.v, "0", "REACHABLE false -> 0")
  t.eq(b.n, 2, "false writes once more")
end)

t.test("hood vars: Appliance ID change sets LightState and FanSpeed unknown", function()
  loadHood()
  sim.exec("SH_STATUS", { STATE = "HIGH", FAN = "LOW", ONLINE = "true" })
  local sp = hoodSpy()
  sim.Properties["Appliance ID"] = "app-hood-2"
  sim.call("OnPropertyChanged", "Appliance ID")
  local total = sp.total()
  sp.restore()
  t.eq(sim.dvars.LightState, "unknown", "LightState unknown")
  t.eq(sim.dvars.FanSpeed, "unknown", "FanSpeed unknown")
  t.eq(total, 2, "only those two written")
  -- Same state arriving again is written again, since the variable changed in between.
  sim.exec("SH_STATUS", { STATE = "HIGH", FAN = "LOW" })
  t.eq(sim.dvars.LightState, "high", "LightState restored from next status")
  t.eq(sim.dvars.FanSpeed, "low", "FanSpeed restored from next status")
end)

t.finish("smarthq")
