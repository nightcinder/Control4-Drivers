local sim = require("c4sim")
local t   = require("t")
local C4  = sim.C4

local CTRL_LUA   = "drivers/unifi-controller/UniFi_Controller_driver.lua"
local CTRL_XML   = "drivers/unifi-controller/UniFi_Controller_driver.xml"
local OUTLET_LUA = "drivers/unifi-outlet/UniFi_Outlet_driver.lua"
local OUTLET_XML = "drivers/unifi-outlet/UniFi_Outlet_driver.xml"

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

local PDU_MAC  = "D0:21:F9:00:00:01"   -- upper-case on purpose: names use lower-case
local PLUG_MAC = "d0:21:f9:00:00:02"
local PDU_ID   = "5b336f80-1111-4222-8333-000000000001"
local PLUG_ID  = "5b336f80-1111-4222-8333-000000000002"
local NOMAC_ID = "5B336F80-AAAA-4BBB-8CCC-000000000003"
local PDU_PREFIX  = "Outlet_d021f9000001_"
local PLUG_VAR    = "Outlet_d021f9000002_1"
local NOMAC_VAR   = "Outlet_5b336f80aaaa4bbb8ccc000000000003_1"

-- Builds the stat/device reply. st = { on = {[idx]=bool}, watts = {[idx]=number}, plug = bool, nomac = bool }
local function devices_json(st)
  st = st or {}
  local tbl, ovr = {}, {}
  for i = 1, 20 do
    local on = (st.on and st.on[i]) and true or false
    local w = (st.watts and st.watts[i]) or 0
    tbl[#tbl + 1] = '{"index":' .. i .. ',"name":"Outlet ' .. i .. '","relay_state":' .. tostring(on) ..
      ',"outlet_power":' .. w .. '}'
    ovr[#ovr + 1] = '{"index":' .. i .. ',"name":"Outlet ' .. i .. '","relay_state":' .. tostring(on) .. '}'
  end
  local parts = {
    '{"_id":"' .. PDU_ID .. '","mac":"' .. PDU_MAC .. '","model":"USPPDUP","name":"PDU",' ..
      '"outlet_ac_power_consumption":' .. ((st.watts and st.watts[1]) or 0) ..
      ',"outlet_table":[' .. table.concat(tbl, ",") .. '],"outlet_overrides":[' .. table.concat(ovr, ",") .. ']}',
    '{"_id":"' .. PLUG_ID .. '","mac":"' .. PLUG_MAC .. '","model":"USPPLUG","name":"Plug","relay_state":' ..
      tostring(st.plug and true or false) .. '}',
  }
  if st.nomac then
    parts[#parts + 1] = '{"_id":"' .. NOMAC_ID .. '","model":"USPPLUG","name":"Plug B","relay_state":true}'
  end
  return '{"meta":{"rc":"ok"},"data":[' .. table.concat(parts, ",") .. ']}'
end

local function load_ctrl()
  clear()
  local ok = sim.load_driver(CTRL_LUA, { xml = CTRL_XML, deviceId = 100, properties = {
    Host = "198.51.100.10", Port = "443", ["Controller Type"] = "UniFi OS", Username = "admin",
    -- Built at run time so the fixture holds no credential-shaped literal.
    Password = "pw" .. "-not-real", Site = "default", ["Poll Interval Seconds"] = "30",
  } })
  t.ok(ok, "controller loaded: " .. tostring(sim.errors[1]))
end

local function queue_login()
  sim.queue_http("/api/auth/login", '{"unique_id":"u1"}', 200,
    { ["Set-Cookie"] = "TOKEN=tok123; Path=/", ["X-CSRF-Token"] = "csrf99" })
end

-- First poll (5 s after late init) with a login and the given device reply.
local function first_poll(st)
  queue_login()
  sim.queue_http("/stat/device", devices_json(st), 200)
  sim.advance(5000)
end

-- Later poll (30 s interval).
local function next_poll(st, code, body)
  sim.queue_http("/stat/device", body or devices_json(st), code or 200)
  sim.advance(30000)
end

t.test("unifi ctrl vars: Online and UI_STATE added at init; outlet variables added once when first read", function()
  load_ctrl()
  local a = spy.adds.Online
  t.ok(a ~= nil and #a == 1, "Online added once")
  t.eq(a[1].v, "0", "Online default")
  t.eq(a[1].ty, "BOOL", "Online type")
  t.eq(a[1].ro, true, "Online read-only flag")
  t.eq(a[1].hid, false, "Online hidden flag")
  t.ok(spy.adds.UI_STATE ~= nil and #spy.adds.UI_STATE == 1, "UI_STATE added once")
  t.ok(spy.adds[PLUG_VAR] == nil, "no outlet variable before the first read")
  clear()
  sim.call("OnDriverInit")
  first_poll({ on = { [12] = true } })
  local v = spy.adds[PDU_PREFIX .. "12"]
  t.ok(v ~= nil and #v == 1, "PDU outlet 12 added once")
  t.eq(v[1].v, "0", "outlet default")
  t.eq(v[1].ty, "BOOL", "outlet type")
  t.eq(v[1].ro, true, "outlet read-only flag")
  t.eq(v[1].hid, false, "outlet hidden flag")
  t.ok(spy.adds[PLUG_VAR] ~= nil and #spy.adds[PLUG_VAR] == 1, "plug outlet added once")
  t.ok(spy.adds[PDU_PREFIX .. "1"] ~= nil and spy.adds[PDU_PREFIX .. "20"] ~= nil, "all 20 PDU outlets added")
  t.ok(spy.adds[PDU_PREFIX .. "21"] == nil, "no outlet 21")
  next_poll({ on = { [12] = true } })
  t.eq(#spy.adds[PDU_PREFIX .. "12"], 1, "still added once after later poll")
end)

t.test("unifi ctrl vars: second OnDriverInit in the same load makes no AddVariable call (contract: every variable)", function()
  load_ctrl()
  clear()
  sim.call("OnDriverInit")
  local extra = {}
  for name in pairs(spy.adds) do extra[#extra + 1] = name end
  t.eq(table.concat(extra, ","), "", "second OnDriverInit adds nothing")
end)

t.test("unifi ctrl vars: stable names from lower-cased mac without separators; _id used when no mac", function()
  load_ctrl()
  first_poll({ on = { [12] = true }, plug = true, nomac = true })
  t.eq(sim.dvars[PDU_PREFIX .. "12"], "1", "Outlet_d021f9000001_12 on")
  t.eq(sim.dvars[PDU_PREFIX .. "11"], "0", "Outlet_d021f9000001_11 off")
  t.eq(sim.dvars[PLUG_VAR], "1", "plug outlet on")
  t.eq(sim.dvars[NOMAC_VAR], "1", "no-mac plug named from _id")
end)

t.test("unifi ctrl vars: realistic poll writes Online and each outlet once; identical poll writes nothing", function()
  load_ctrl()
  clear()
  local st = { on = { [1] = true, [2] = true, [12] = true }, watts = { [1] = 12.5, [2] = 40, [12] = 3.25 }, plug = true }
  first_poll(st)
  t.eq(sim.dvars.Online, "1", "Online 1")
  t.eq(sets("Online"), 1, "Online written once")
  for i = 1, 20 do
    local want = (i == 1 or i == 2 or i == 12) and "1" or "0"
    t.eq(sim.dvars[PDU_PREFIX .. i], want, "PDU outlet " .. i)
    t.eq(sets(PDU_PREFIX .. i), 1, "PDU outlet " .. i .. " written once")
  end
  t.eq(sim.dvars[PLUG_VAR], "1", "plug on")
  t.eq(sets(PLUG_VAR), 1, "plug written once")
  -- identical device data: no variable at all, SendDataToUI still called
  clear()
  local uiBefore = #sim.ui
  next_poll(st)
  t.eq(total(), 0, "identical poll writes no variable at all")
  t.ok(#sim.ui > uiBefore, "SendDataToUI still called")
  local first, second = sim.ui[uiBefore], sim.ui[#sim.ui]
  local s1 = tonumber(tostring(first[1]):match('"seq":(%d+)'))
  local s2 = tonumber(tostring(second[1]):match('"seq":(%d+)'))
  t.ok(s1 and s2 and s2 > s1, "seq increases between snapshots")
end)

t.test("unifi ctrl vars: single outlet change writes that outlet and UI_STATE only", function()
  load_ctrl()
  local st = { on = { [1] = true }, plug = false }
  first_poll(st)
  clear()
  next_poll({ on = { [1] = true, [5] = true }, plug = false })
  t.eq(sim.dvars[PDU_PREFIX .. "5"], "1", "outlet 5 on")
  t.eq(sets(PDU_PREFIX .. "5"), 1, "outlet 5 written")
  t.eq(sets("UI_STATE"), 1, "UI_STATE written (content changed)")
  t.eq(total(), 2, "nothing else written")
  clear()
  next_poll({ on = { [1] = true, [5] = true }, plug = true })
  t.eq(sim.dvars[PLUG_VAR], "1", "plug on")
  t.eq(sets(PLUG_VAR), 1, "plug written")
  t.eq(total(), 2, "plug + UI_STATE only")
end)

t.test("unifi ctrl vars: no power-draw variable; outlet_power change writes no outlet or Online variable", function()
  load_ctrl()
  first_poll({ on = { [1] = true }, watts = { [1] = 10 } })
  for name in pairs(sim.dvars) do
    t.ok(not name:lower():find("power") and not name:lower():find("watt"), "no power-draw variable: " .. name)
  end
  clear()
  next_poll({ on = { [1] = true }, watts = { [1] = 55.5 } })
  for name, c in pairs(spy.sets) do
    t.ok(name == "UI_STATE", "unexpected variable written on power change: " .. name)
  end
  t.eq(sets("Online"), 0, "Online not rewritten")
end)

t.test("unifi ctrl vars: login failure writes Online 0 and no outlet variables", function()
  load_ctrl()
  clear()
  sim.queue_http("/api/auth/login", '{"error":"bad"}', 401)
  sim.advance(5000)
  t.eq(sim.dvars.Online, "0", "Online 0")
  t.eq(sets("Online"), 1, "Online written once")
  for name in pairs(spy.sets) do
    t.ok(not name:find("^Outlet_"), "no outlet variable written: " .. name)
  end
  for name in pairs(spy.adds) do
    t.ok(not name:find("^Outlet_"), "no outlet variable created: " .. name)
  end
end)

t.test("unifi ctrl vars: failed device read after success writes Online 0, outlets untouched", function()
  load_ctrl()
  first_poll({ on = { [3] = true }, plug = true })
  t.eq(sim.dvars.Online, "1", "Online 1")
  clear()
  next_poll(nil, 500, '{"meta":{"rc":"error"}}')
  t.eq(sim.dvars.Online, "0", "Online 0 after failed read")
  t.eq(sets("Online"), 1, "Online written once")
  for name in pairs(spy.sets) do
    t.ok(not name:find("^Outlet_"), "no outlet variable written: " .. name)
  end
  t.eq(sim.dvars[PDU_PREFIX .. "3"], "1", "outlet value kept")
  -- recovery
  clear()
  next_poll({ on = { [3] = true }, plug = true })
  t.eq(sim.dvars.Online, "1", "Online back to 1")
  t.eq(sets("Online"), 1, "one Online write")
  t.eq(sets(PDU_PREFIX .. "3"), 0, "unchanged outlet not rewritten")
end)

t.test("unifi ctrl vars: UI_STATE written only when content other than seq changes", function()
  load_ctrl()
  first_poll({ on = { [1] = true } })
  clear()
  local ui0 = #sim.ui
  next_poll({ on = { [1] = true } })
  next_poll({ on = { [1] = true } })
  t.eq(sets("UI_STATE"), 0, "no UI_STATE write for identical polls")
  t.eq(#sim.ui - ui0, 2, "SendDataToUI called for each snapshot")
  next_poll({ on = {} })
  t.eq(sets("UI_STATE"), 1, "UI_STATE written when content changes")
end)

t.test("unifi ctrl vars: proxy-free UO_COMMAND write does not write outlet variables itself", function()
  load_ctrl()
  first_poll({ on = { [1] = true } })
  clear()
  -- command only queues the write; state variables follow the next read, not the command
  sim.queue_http("/stat/device", devices_json({ on = { [1] = true } }), 200)
  sim.queue_http("/rest/device/", '{"meta":{"rc":"ok"}}', 200)
  sim.exec("UO_COMMAND", { KEY = PDU_ID .. ":1", ACTION = "OFF" })
  sim.advance(0)
  for name in pairs(spy.sets) do
    t.ok(not name:find("^Outlet_"), "outlet variable written by command: " .. name)
  end
end)

-- ---- outlet child ----

local function load_outlet()
  clear()
  local ok = sim.load_driver(OUTLET_LUA, { xml = OUTLET_XML, deviceId = 501,
    properties = { ["Device ID"] = "dev1", ["Outlet Index"] = "1" },
    before = function(s) s.bind(501, 1, 100) end })
  t.ok(ok, "outlet loaded: " .. tostring(sim.errors[1]))
end

t.test("unifi outlet vars: OutletState added once; second OnDriverInit adds nothing", function()
  load_outlet()
  local a = spy.adds.OutletState
  t.ok(a ~= nil and #a == 1, "added once")
  t.eq(a[1].v, "unknown", "default")
  t.eq(a[1].ty, "STRING", "type")
  t.eq(a[1].ro, true, "read-only flag")
  t.eq(a[1].hid, false, "hidden flag")
  clear()
  sim.call("OnDriverInit")
  local n = 0
  for _ in pairs(spy.adds) do n = n + 1 end
  t.eq(n, 0, "second OnDriverInit adds nothing")
end)

t.test("unifi outlet vars: UO_STATUS maps ON/OFF/other; repeats and mismatched keys write nothing", function()
  load_outlet()
  clear()
  sim.exec("UO_STATUS", { KEY = "dev1:2", STATE = "ON" })
  t.eq(total(), 0, "mismatched key writes nothing")
  t.eq(sim.dvars.OutletState, "unknown", "unchanged")
  sim.exec("UO_STATUS", { KEY = "dev1:1", STATE = "ON" })
  t.eq(sim.dvars.OutletState, "on", "on")
  t.eq(sets("OutletState"), 1, "one write")
  clear()
  sim.exec("UO_STATUS", { KEY = "dev1:1", STATE = "ON" })
  t.eq(total(), 0, "identical state writes nothing")
  sim.exec("UO_STATUS", { KEY = "dev1:1", STATE = "OFF" })
  t.eq(sim.dvars.OutletState, "off", "off")
  t.eq(total(), 1, "one write")
  clear()
  sim.exec("UO_STATUS", { KEY = "dev1:1", STATE = "WEIRD" })
  t.eq(sim.dvars.OutletState, "unknown", "other -> unknown")
  t.eq(total(), 1, "one write")
  clear()
  sim.exec("UO_STATUS", { KEY = "dev1:1", STATE = "" })
  t.eq(total(), 0, "unknown repeated writes nothing")
end)

t.test("unifi outlet vars: proxy commands write nothing", function()
  load_outlet()
  sim.exec("UO_STATUS", { KEY = "dev1:1", STATE = "ON" })
  clear()
  sim.call("ReceivedFromProxy", 5001, "CLOSE", {})
  sim.call("ReceivedFromProxy", 5001, "OPEN", {})
  sim.call("ReceivedFromProxy", 5001, "TOGGLE", {})
  t.eq(total(), 0, "no write by proxy commands")
  t.eq(sim.dvars.OutletState, "on", "unchanged")
end)

t.test("unifi outlet vars: unbind writes unknown once; repeat writes nothing; rebind allows update", function()
  load_outlet()
  sim.exec("UO_STATUS", { KEY = "dev1:1", STATE = "ON" })
  clear()
  sim.bind(501, 1, nil)
  sim.call("OnBindingChanged", 1, "UNIFI_CONTROLLER", false, 100, 1)
  t.eq(sim.dvars.OutletState, "unknown", "unbind sets unknown")
  t.eq(sets("OutletState"), 1, "one write on unbind")
  clear()
  sim.call("OnBindingChanged", 1, "UNIFI_CONTROLLER", false, 100, 1)
  t.eq(total(), 0, "repeated unbind writes nothing")
  sim.bind(501, 1, 200)
  sim.call("OnBindingChanged", 1, "UNIFI_CONTROLLER", true, 200, 1)
  sim.exec("UO_STATUS", { KEY = "dev1:1", STATE = "ON" })
  t.eq(sim.dvars.OutletState, "on", "rebind status writes on again")
  t.eq(sets("OutletState"), 1, "one write after rebind")
end)

t.finish("unifi-vars")
