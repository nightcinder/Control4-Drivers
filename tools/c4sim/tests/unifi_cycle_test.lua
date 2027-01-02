local sim = require("c4sim")
local t   = require("t")

local OUTLET_LUA = "drivers/unifi-outlet/UniFi_Outlet_driver.lua"
local OUTLET_XML = "drivers/unifi-outlet/UniFi_Outlet_driver.xml"

local function load_outlet(props, bound)
  local p = { ["Device ID"] = "dev1", ["Outlet Index"] = "1" }
  for k, v in pairs(props or {}) do p[k] = v end
  local opts = { xml = OUTLET_XML, deviceId = 501, properties = p }
  if bound ~= false then opts.before = function(s) s.bind(501, 1, 100) end end
  local ok = sim.load_driver(OUTLET_LUA, opts)
  t.ok(ok, "outlet loaded: " .. tostring(sim.errors[1]))
  sim.advance(3000)   -- let the startup registration timer fire
  sim.sent = {}
end

local function sent_cmd(cmd)
  local out = {}
  for _, m in ipairs(sim.sent) do
    if m.cmd == cmd then out[#out + 1] = m end
  end
  return out
end

t.test("unifi outlet: Power Cycle sends UO_POWER_CYCLE with key and default 10 s; parent owns timing", function()
  load_outlet({}, true)
  sim.exec("UO_POWER_CYCLE", {})
  local c = sent_cmd("UO_POWER_CYCLE")
  t.eq(#c, 1, "one cycle request")
  t.eq(c[1].id, 100, "sent to the bound parent")
  t.eq(c[1].params.KEY, "dev1:1", "uses this outlet's key")
  t.eq(c[1].params.DELAY, 10, "default delay is 10 s")
  t.eq(#sent_cmd("UO_COMMAND"), 0, "child no longer sends OFF/ON itself")
  sim.advance(60000)
  t.eq(#sent_cmd("UO_POWER_CYCLE"), 1, "child has no timer of its own")
end)

t.test("unifi outlet: Power Cycle Delay Seconds sets DELAY; LUA_ACTION form works", function()
  load_outlet({ ["Power Cycle Delay Seconds"] = "3" }, true)
  sim.exec("LUA_ACTION", { ACTION = "UO_POWER_CYCLE" })
  local c = sent_cmd("UO_POWER_CYCLE")
  t.eq(#c, 1, "cycle request sent")
  t.eq(c[1].params.DELAY, 3, "delay property sent to parent")
  t.eq(#sent_cmd("UO_COMMAND"), 0, "no local OFF/ON")
end)

t.test("unifi outlet: missing or out-of-range delay is clamped before sending", function()
  local cases = {
    { "", 10 },
    { "0", 1 },
    { "999", 300 },
    { "42", 42 },
  }
  for _, case in ipairs(cases) do
    load_outlet({ ["Power Cycle Delay Seconds"] = case[1] }, true)
    sim.exec("UO_POWER_CYCLE", {})
    local c = sent_cmd("UO_POWER_CYCLE")
    t.eq(#c, 1, "request for delay " .. case[1])
    t.eq(c[1].params.DELAY, case[2], "delay " .. case[1] .. " sends " .. case[2])
  end
end)

t.test("unifi outlet: a repeated Power Cycle sends a new request to the parent", function()
  load_outlet({ ["Power Cycle Delay Seconds"] = "5" }, true)
  sim.exec("UO_POWER_CYCLE", {})
  sim.advance(3000)
  sim.exec("UO_POWER_CYCLE", {})
  local c = sent_cmd("UO_POWER_CYCLE")
  t.eq(#c, 2, "both requests sent; parent restarts the cycle")
  t.eq(c[1].params.DELAY, 5, "first delay")
  t.eq(c[2].params.DELAY, 5, "second delay")
  sim.advance(60000)
  t.eq(#sent_cmd("UO_POWER_CYCLE"), 2, "child sends nothing on its own later")
  t.eq(#sent_cmd("UO_COMMAND"), 0, "child sends no OFF/ON commands")
end)

t.test("unifi outlet: manual relay commands send UO_COMMAND; parent cancels the pending cycle", function()
  local cases = {
    { cmd = "OPEN", action = "OFF" },
    { cmd = "CLOSE", action = "ON" },
    { cmd = "TOGGLE", action = "TOGGLE" },
  }
  for _, case in ipairs(cases) do
    load_outlet({ ["Power Cycle Delay Seconds"] = "10" }, true)
    sim.exec("UO_POWER_CYCLE", {})
    sim.advance(2000)
    sim.sent = {}
    sim.call("ReceivedFromProxy", 5001, case.cmd, {})
    local c = sent_cmd("UO_COMMAND")
    t.eq(#c, 1, case.cmd .. ": manual command sent")
    t.eq(c[1].params.KEY, "dev1:1", case.cmd .. ": uses this outlet's key")
    t.eq(c[1].params.ACTION, case.action, case.cmd .. ": relay action")
    t.eq(#sent_cmd("UO_POWER_CYCLE_CANCEL"), 0, case.cmd .. ": parent cancels on UO_COMMAND")
    sim.sent = {}
    sim.advance(20000)
    t.eq(#sim.sent, 0, case.cmd .. ": child has no pending timer to fire")
  end
end)

t.test("unifi outlet: unbind unregisters old parent (parent cancels); rebind sends no stale ON", function()
  load_outlet({ ["Power Cycle Delay Seconds"] = "10" }, true)
  sim.exec("UO_POWER_CYCLE", {})
  sim.advance(2000)
  sim.sent = {}
  sim.bind(501, 1, nil)
  sim.call("OnBindingChanged", 1, "UNIFI_CONTROLLER", false, 100, 1)
  local u = sent_cmd("UO_UNREGISTER")
  t.eq(#u, 1, "UO_UNREGISTER sent to old parent")
  t.eq(u[1].id, 100, "old parent id")
  t.eq(u[1].params.KEY, "dev1:1", "unregister names the old outlet key")
  t.eq(#sent_cmd("UO_COMMAND"), 0, "unbind sends no ON/OFF itself")
  t.eq(sim._store["Outlet State"], "Unknown", "state cleared on unbind")

  -- Rebinding to a replacement parent registers there, but the child has no timer that restores anything.
  sim.sent = {}
  sim.bind(501, 1, 200)
  sim.call("OnBindingChanged", 1, "UNIFI_CONTROLLER", true, 200, 1)
  local reg = sent_cmd("UO_REGISTER")
  t.eq(#reg, 1, "registers with replacement parent")
  t.eq(reg[1].id, 200, "new parent id")
  sim.sent = {}
  sim.advance(20000)
  t.eq(#sim.sent, 0, "no stale ON sent to old or new parent")
end)

t.test("unifi outlet: changing Outlet Index or Device ID cancels/restores old key before registering new one", function()
  load_outlet({ ["Power Cycle Delay Seconds"] = "10" }, true)
  sim.exec("UO_POWER_CYCLE", {})
  sim.advance(1000)
  sim.sent = {}
  sim.Properties["Outlet Index"] = "2"
  sim.call("OnPropertyChanged", "Outlet Index")
  local cancel = sent_cmd("UO_POWER_CYCLE_CANCEL")
  t.eq(#cancel, 1, "cancel/restore sent immediately on Outlet Index change")
  t.eq(cancel[1].id, 100, "sent to still-bound parent")
  t.eq(cancel[1].params.KEY, "dev1:1", "targets old outlet index")
  t.eq(cancel[1].params.RESTORE, "ON", "asks parent to restore old outlet ON")
  local reg = sent_cmd("UO_REGISTER")
  t.eq(#reg, 1, "registers new outlet index")
  t.eq(reg[1].params.KEY, "dev1:2", "new key")
  local cancel_at, reg_at
  for i, m in ipairs(sim.sent) do
    if m.cmd == "UO_POWER_CYCLE_CANCEL" then cancel_at = cancel_at or i end
    if m.cmd == "UO_REGISTER" then reg_at = reg_at or i end
  end
  t.ok(cancel_at and reg_at and cancel_at < reg_at, "old outlet restore sent before new registration")
  sim.sent = {}
  sim.advance(20000)
  t.eq(#sim.sent, 0, "no stale message after property change")

  sim.exec("UO_POWER_CYCLE", {})
  t.eq(sent_cmd("UO_POWER_CYCLE")[1].params.KEY, "dev1:2", "next cycle keys on new outlet index")
  sim.advance(1000)
  sim.sent = {}
  sim.Properties["Device ID"] = "dev2"
  sim.call("OnPropertyChanged", "Device ID")
  cancel = sent_cmd("UO_POWER_CYCLE_CANCEL")
  t.eq(#cancel, 1, "cancel/restore sent immediately on Device ID change")
  t.eq(cancel[1].params.KEY, "dev1:2", "targets old device id")
  t.eq(cancel[1].params.RESTORE, "ON", "Device ID change asks for restore ON")
  reg = sent_cmd("UO_REGISTER")
  t.eq(#reg, 1, "registers new device id")
  t.eq(reg[1].params.KEY, "dev2:2", "new device key")
  cancel_at, reg_at = nil, nil
  for i, m in ipairs(sim.sent) do
    if m.cmd == "UO_POWER_CYCLE_CANCEL" then cancel_at = cancel_at or i end
    if m.cmd == "UO_REGISTER" then reg_at = reg_at or i end
  end
  t.ok(cancel_at and reg_at and cancel_at < reg_at, "Device ID restore sent before new registration")
  sim.sent = {}
  sim.advance(20000)
  t.eq(#sim.sent, 0, "no stale message after Device ID change")
end)

t.test("unifi outlet: Power Cycle while unbound sends nothing", function()
  load_outlet({}, false)
  sim.exec("UO_POWER_CYCLE", {})
  t.eq(#sent_cmd("UO_POWER_CYCLE"), 0, "no request without a bound parent")
  sim.advance(20000)
  t.eq(#sent_cmd("UO_POWER_CYCLE"), 0, "still nothing later")
end)

t.test("unifi outlet: Power Cycle without Device ID sends no request", function()
  load_outlet({ ["Device ID"] = "" }, true)
  sim.exec("UO_POWER_CYCLE", {})
  t.eq(#sent_cmd("UO_POWER_CYCLE"), 0, "blank Device ID not sent to parent")
end)

t.test("unifi outlet: driver destroy sends no cancel so the parent persisted restore survives", function()
  load_outlet({}, true)
  sim.exec("UO_POWER_CYCLE", {})
  sim.advance(5000)
  sim.sent = {}
  sim.call("OnDriverDestroyed")
  t.eq(#sent_cmd("UO_POWER_CYCLE_CANCEL"), 0, "no cancel on child destroy/update/shutdown")
  t.eq(#sim.sent, 0, "child sends nothing on destroy")
  sim.advance(20000)
  t.eq(#sent_cmd("UO_COMMAND"), 0, "no ON sent by the child after destroy")
  t.eq(#sim.sent, 0, "no delayed child message")
end)

t.finish("unifi-cycle")
