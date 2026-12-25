-- J30, presence-night-rewrite-spec 7.7 and 9.
local sim = require("c4sim")
local t = require("t")
local driver = "drivers/dls-actuator/driver.lua"
local token = "fixture-token"
local auth = "AUTH " .. token .. " 1\n"
local lightLevel, curtainLevel, fullyClosed = 1001, 1004, 1001

local function start(properties)
  properties = properties or {}
  properties["Brain Token"] = token
  properties["Command Gap (ms)"] = 100
  t.ok(sim.load_driver(driver, {
    properties = properties,
    before = function(s)
      s.set_var(101, curtainLevel, "100")
      s.set_var(102, curtainLevel, "25")
      s.set_var(101, fullyClosed, "False")
      s.set_var(102, fullyClosed, "False")
      s.set_var(103, lightLevel, "12")
    end,
  }), tostring(sim.errors[1]))
end

local function wire()
  local lines = {}
  for _, entry in ipairs(sim.net.server_sent) do
    t.eq(entry.handle, 1)
    lines[#lines + 1] = entry.data
  end
  sim.net.server_sent = {}
  return table.concat(lines)
end

local function feed(line)
  sim.call("OnServerDataIn", 1, line, "192.0.2.1", 50000)
  return wire()
end

local function watchCurtains()
  feed(auth)
  feed("CWATCH 101,102\n")
end

local function expectWire(actual, expected, message)
  t.eq((actual:gsub("\n", "\\n")), (expected:gsub("\n", "\\n")), message)
end

t.test("AUTH advertises the new instance's default Off switch", function()
  start()
  local hello = feed(auth)
  t.ok(hello:match("^OK %S+ %S+\nA off\nC off\nV off\n$") ~= nil,
    "unexpected AUTH reply: " .. hello:gsub("\n", "\\n"))
  t.eq(sim.Properties["Curtain Automation"], "Off")
  t.eq(sim.Properties["Vacation Pattern"], "Off")
end)

local function checkSwitch(property, prefix)
  start()
  feed(auth)
  local file = assert(io.open("drivers/dls-actuator/driver.xml", "r"))
  local xml = file:read("*a")
  file:close()
  for _, switch in ipairs({ "On", "Off" }) do
    local command = property .. " " .. switch
    t.ok(xml:find("<name>" .. command .. "</name>", 1, true), command .. " missing from driver.xml")
    sim.exec(command)
    t.eq(sim.Properties[property], switch)
    expectWire(wire(), prefix .. " " .. switch:lower() .. "\n", "Composer command")
  end
  for _, switch in ipairs({ "On", "Off" }) do
    sim.Properties[property] = switch
    t.ok(sim.call("OnPropertyChanged", property))
    expectWire(wire(), prefix .. " " .. switch:lower() .. "\n", "property change")
  end
  t.eq(#sim.sent, 0, "the switch moved a device")
end

t.test("Curtain Automation property and Composer commands broadcast changes", function()
  checkSwitch("Curtain Automation", "C")
end)

t.test("Vacation Pattern property and Composer commands broadcast changes", function()
  checkSwitch("Vacation Pattern", "V")
end)

t.test("CWATCH returns reports, shares the L counter, and replaces its watch set", function()
  start()
  feed(auth)
  t.eq(feed("WATCH 103\n"), "OK\nL 1 103 12 - - -\n")
  local watched = feed("CWATCH 101,102\n")
  t.ok(watched == "OK\nCL 2 101 100\nCL 3 102 25\n" or watched == "OK\nCL 2 102 25\nCL 3 101 100\n",
    "expected CWATCH OK and both level reports, got " .. watched:gsub("\n", "\\n"))
  sim.fire_var(101, curtainLevel, "62")
  t.eq(wire(), "CL 4 101 62\n")
  sim.fire_var(103, lightLevel, "15")
  t.eq(wire(), "L 5 103 15 - - -\n")

  -- SNAP may group light and curtain lines in either order. All precede END.
  local snap = feed("SNAP\n")
  local kinds, levels, number = {}, {}, 6
  for line in snap:gmatch("([^\n]+)\n") do
    kinds[#kinds + 1] = line:match("^%S+")
    if line ~= "END" then
      local n, id, level = line:match("^%S+ (%d+) (%d+) (%d+)")
      t.eq(tonumber(n), number, "SNAP used a separate report counter")
      number = number + 1
      levels[tonumber(id)] = line:match("^%S+") .. " " .. level
    end
  end
  t.eq(#kinds, 4, snap)
  t.eq(kinds[4], "END", snap)
  t.eq(levels[101], "CL 62")
  t.eq(levels[102], "CL 25")
  t.eq(levels[103], "L 15")

  t.eq(feed("CWATCH 102\n"), "OK\nCL 9 102 25\n")
  sim.fire_var(101, curtainLevel, "63")
  t.eq(wire(), "")
  sim.fire_var(102, curtainLevel, "26")
  t.eq(wire(), "CL 10 102 26\n")
end)

t.test("Fully Closed is never watched or reported as the curtain level", function()
  start()
  watchCurtains()
  sim.fire_var(101, fullyClosed, "True")
  expectWire(wire(), "", "Fully Closed change produced feedback")
  local vars = {}
  for _, listener in ipairs(sim.listeners) do vars[#vars + 1] = listener.device .. ":" .. listener.var end
  table.sort(vars)
  t.eq(table.concat(vars, ","), "101:1004,102:1004")
end)

t.test("A blind proxy level of -1 is unknown in feedback and SNAP", function()
  start()
  watchCurtains()
  sim.fire_var(101, curtainLevel, "-1")
  expectWire(wire(), "CL 3 101 -\n", "unknown level change")
  t.ok(feed("SNAP\n"):match("CL %d+ 101 %-\n"), "SNAP lost unknown level")
end)

t.test("CUR sends proxy commands and receipts at the actuator command gap", function()
  start({ Automation = "On", ["Curtain Automation"] = "On" })
  watchCurtains()
  expectWire(feed("CUR 7 101 OPEN\n"), "OK 7\n", "OPEN send receipt")
  t.eq(#sim.sent, 1)
  t.eq(sim.sent[1].id, 101)
  t.eq(sim.sent[1].cmd, "OPEN")

  t.eq(feed("CUR 8 102 CLOSE\n"), "", "receipt went out before the proxy command")
  sim.advance(99)
  t.eq(#sim.sent, 1)
  t.eq(wire(), "")
  sim.advance(1)
  t.eq(#sim.sent, 2)
  t.eq(sim.sent[2].id, 102)
  t.eq(sim.sent[2].cmd, "CLOSE")
  t.eq(wire(), "OK 8\n")

  t.eq(feed("CUR 9 101 25\n"), "")
  sim.advance(100)
  t.eq(#sim.sent, 3)
  t.eq(sim.sent[3].id, 101)
  t.eq(sim.sent[3].cmd, "SET_POSITION")
  t.eq(sim.sent[3].params.POSITION, 25)
  t.eq(wire(), "OK 9\n")
end)

t.test("CUR refuses endpoint numbers, out-of-range levels, and unwatched IDs", function()
  start({ Automation = "On", ["Curtain Automation"] = "On" })
  watchCurtains()
  expectWire(feed("CUR 1 101 0\nCUR 2 101 100\nCUR 3 101 101\nCUR 4 103 OPEN\n"),
    "ERR 1 RANGE\nERR 2 RANGE\nERR 3 RANGE\nERR 4 CURTAIN\n", "CUR validation replies")
  sim.advance(1000)
  t.eq(#sim.sent, 0)
  t.eq(wire(), "")
end)

t.test("CUR refuses while either Automation switch is Off", function()
  start({ Automation = "Off", ["Curtain Automation"] = "On" })
  watchCurtains()
  expectWire(feed("CUR 1 101 OPEN\n"), "ERR 1 OFF\n", "CUR while main Automation is Off")
  sim.exec("Automation On")
  t.eq(wire(), "A on\n")
  sim.exec("Curtain Automation Off")
  t.eq(wire(), "C off\n")
  t.eq(feed("CUR 2 101 CLOSE\n"), "ERR 2 COFF\n")
  sim.advance(1000)
  t.eq(#sim.sent, 0)
  t.eq(wire(), "")
  t.eq(feed("PING\n"), "PONG on\n")
end)

t.test("session end drops a queued CUR without a receipt", function()
  start({ Automation = "On", ["Curtain Automation"] = "On" })
  watchCurtains()
  expectWire(feed("CUR 1 101 OPEN\n"), "OK 1\n", "OPEN send receipt")
  t.eq(feed("CUR 2 102 CLOSE\n"), "")
  sim.call("OnServerConnectionStatusChanged", 1, 8732, "Disconnected")
  sim.advance(1000)
  t.eq(#sim.sent, 1, "session end left a CUR in the send queue")
  t.eq(wire(), "", "session end emitted a receipt for a dropped CUR")
end)

t.test("A new CUR replaces an older command for the same curtain before send", function()
  start({ Automation = "On", ["Curtain Automation"] = "On" })
  watchCurtains()
  expectWire(feed("CUR 1 101 OPEN\nCUR 2 102 CLOSE\nCUR 3 102 25\n"),
    "OK 1\nERR 2 REPLACED\n", "replacement receipt")
  t.eq(#sim.sent, 1, "queued command sent before the device gap")
  sim.advance(100)
  expectWire(wire(), "OK 3\n", "only the replacement should get a send receipt")
  t.eq(#sim.sent, 2)
  t.eq(sim.sent[2].id, 102)
  t.eq(sim.sent[2].cmd, "SET_POSITION")
  t.eq(sim.sent[2].params.POSITION, 25)
end)

t.test("CUR gets BUSY when the device command queue cannot arm its gap timer", function()
  start({ Automation = "On", ["Curtain Automation"] = "On" })
  watchCurtains()
  expectWire(feed("CUR 1 101 OPEN\n"), "OK 1\n", "first command is sent")
  local timer = sim.C4.SetTimer
  sim.C4.SetTimer = function(self, ms, callback, repeating)
    if ms == 100 then return nil end
    return timer(self, ms, callback, repeating)
  end
  local reply = feed("CUR 2 102 CLOSE\n")
  sim.C4.SetTimer = timer
  expectWire(reply, "ERR 2 BUSY\n", "refused CUR")
  sim.advance(100)
  expectWire(wire(), "", "refused CUR received a send receipt")
  t.eq(#sim.sent, 1, "refused CUR reached the proxy")
end)

t.test("CUR gets BUSY when delivery reports a full device queue", function()
  start({ Automation = "On", ["Curtain Automation"] = "On" })
  watchCurtains()
  local send = sim.C4.SendToDevice
  sim.C4.SendToDevice = function() return false end
  local reply = feed("CUR 1 101 OPEN\n")
  sim.C4.SendToDevice = send
  expectWire(reply, "ERR 1 BUSY\n", "full device queue")
  sim.advance(100)
  t.eq(#sim.sent, 0, "refused CUR reached the proxy")
  expectWire(wire(), "", "refused CUR received a send receipt")
  expectWire(feed("CUR 2 101 OPEN\n"), "OK 2\n", "queue accepts a later command")
  t.eq(#sim.sent, 1)
end)

t.finish("actuator_curtain_protocol")
