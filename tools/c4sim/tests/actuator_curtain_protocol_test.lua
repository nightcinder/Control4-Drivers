-- J30, presence-night-rewrite-spec 7.7 and 9.
local sim = require("c4sim")
local t = require("t")
local driver = "drivers/dls-actuator/driver.lua"
local token = "fixture-token"
local auth = "AUTH " .. token .. " 1\n"
local levelVar = 1001 -- c4sim proxy fixture. The installed blind variable is a port task.

local function start(properties)
  properties = properties or {}
  properties["Brain Token"] = token
  properties["Command Gap (ms)"] = 100
  t.ok(sim.load_driver(driver, {
    properties = properties,
    before = function(s)
      s.set_var(101, levelVar, "100")
      s.set_var(102, levelVar, "25")
      s.set_var(103, levelVar, "12")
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
  t.ok(hello:match("^OK %S+ %S+\nA off\nC off\n$") ~= nil,
    "unexpected AUTH reply: " .. hello:gsub("\n", "\\n"))
  t.eq(sim.Properties["Curtain Automation"], "Off")
end)

t.test("Curtain Automation property and Composer commands broadcast changes", function()
  start()
  feed(auth)
  local file = assert(io.open("drivers/dls-actuator/driver.xml", "r"))
  local xml = file:read("*a")
  file:close()
  for _, switch in ipairs({ "On", "Off" }) do
    local command = "Curtain Automation " .. switch
    t.ok(xml:find("<name>" .. command .. "</name>", 1, true), command .. " missing from driver.xml")
    sim.exec(command)
    t.eq(sim.Properties["Curtain Automation"], switch)
    t.eq(wire(), "C " .. switch:lower() .. "\n")
  end
  for _, switch in ipairs({ "On", "Off" }) do
    sim.Properties["Curtain Automation"] = switch
    t.ok(sim.call("OnPropertyChanged", "Curtain Automation"))
    t.eq(wire(), "C " .. switch:lower() .. "\n")
  end
  t.eq(#sim.sent, 0, "the switch moved a device")
end)

t.test("CWATCH returns reports, shares the L counter, and replaces its watch set", function()
  start()
  feed(auth)
  t.eq(feed("WATCH 103\n"), "OK\nL 1 103 12 - - -\n")
  local watched = feed("CWATCH 101,102\n")
  t.ok(watched == "OK\nCL 2 101 100\nCL 3 102 25\n" or watched == "OK\nCL 2 102 25\nCL 3 101 100\n",
    "expected CWATCH OK and both level reports, got " .. watched:gsub("\n", "\\n"))
  sim.fire_var(101, levelVar, "62")
  t.eq(wire(), "CL 4 101 62\n")
  sim.fire_var(103, levelVar, "15")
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
  sim.fire_var(101, levelVar, "63")
  t.eq(wire(), "")
  sim.fire_var(102, levelVar, "26")
  t.eq(wire(), "CL 10 102 26\n")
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

t.finish("actuator_curtain_protocol")
