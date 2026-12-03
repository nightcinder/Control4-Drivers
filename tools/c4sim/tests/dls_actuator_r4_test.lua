-- Round-4 judge tests for dls-actuator (spec v7, docs/dls2-brief.md 9.1, 11).
-- Written by the judge; the builder does not edit this file.
--   R4-A1 (M2): an `S` line is a report, not a command: ApplyScene sends it
--          while Automation is Off, and it never commands a light.
--   R4-A2 (minor): room keys are single tokens. `Guest Bedroom` is refused
--          with Last Error, nothing is sent, and the connection stays usable.
--   R4-A3 (minor): with no brain connected the scene is dropped with Last Error.
local sim = require("c4sim")
local t = require("t")
local C4 = sim.C4
local driver = "drivers/dls-actuator/driver.lua"
local fixtureToken = "fixture-token"
local auth = "AUTH " .. fixtureToken .. " 1\n"

local register = C4.RegisterVariableListener
function C4:RegisterVariableListener(id, var)
  if (id == 101 or id == 103) and var ~= 1001 then return false end
  return register(self, id, var)
end

local function start(properties)
  properties = properties or {}
  if properties["Brain Token"] == nil then properties["Brain Token"] = fixtureToken end
  local ok = sim.load_driver(driver, {
    properties = properties,
    before = function(s)
      s.set_var(101, 1001, "12")
      s.set_var(102, 1001, "27")
      s.set_var(102, 1110, "40")
      s.set_var(102, 1202, "3000")
      s.set_var(102, 1121, "750")
      s.set_var(102, 1300, "2500-9000")
      s.set_var(103, 1001, "50")
    end,
  })
  t.ok(ok, tostring(sim.errors[1]))
end

local function wire(handle)
  local lines, other = {}, {}
  for _, entry in ipairs(sim.net.server_sent) do
    if entry.handle == handle then
      lines[#lines + 1] = entry.data
    else
      other[#other + 1] = entry
    end
  end
  sim.net.server_sent = other
  return table.concat(lines)
end

local function feed(data, handle)
  handle = handle or 1
  sim.call("OnServerDataIn", handle, data, "192.0.2.1", 50000)
  return wire(handle)
end

t.test("R4-A1 ApplyScene sends the S line while Automation is Off and commands nothing", function()
  start()
  local hello = feed(auth)
  t.ok(hello:find("\nA off\n", 1, true), "fresh actuator reports Automation off, got: " .. hello)
  feed("WATCH 101,102\n")
  local sent_before = #sim.sent
  sim.exec("ApplyScene", { ROOM = "Downstairs", SCENE = "Dinner" })
  local out = wire(1)
  t.ok(out:match("^S %d+ Downstairs Dinner\n$") ~= nil, "expected one S line while Automation is Off, got: " .. out)
  t.eq(#sim.sent, sent_before)
  -- Automation still refuses commands (unchanged): the S line is not a back door.
  local reply = feed("SET 7 101 50 1000\n")
  t.ok(reply:find("ERR 7 OFF", 1, true), "SET while Off must be refused, got: " .. reply)
  t.eq(#sim.sent, sent_before)
end)

t.test("R4-A2 ApplyScene refuses a room key with a space and keeps the session", function()
  start()
  feed(auth)
  feed("WATCH 101\n")
  sim.exec("ApplyScene", { ROOM = "Guest Bedroom", SCENE = "Max" })
  t.eq(wire(1), "")
  t.ok(sim.Properties["Last Error"]:find("invalid room or scene", 1, true))
  t.eq(feed("PING\n"), "PONG off\n")
  sim.exec("ApplyScene", { ROOM = "Downstairs", SCENE = "Max" })
  t.ok(wire(1):match("^S %d+ Downstairs Max\n$") ~= nil)
end)

t.test("R4-A3 ApplyScene with no brain connected is dropped with Last Error", function()
  start()
  sim.exec("ApplyScene", { ROOM = "Downstairs", SCENE = "Off" })
  t.ok(sim.Properties["Last Error"]:find("no brain connected", 1, true))
  t.eq(#sim.sent, 0)
end)

t.finish("dls-actuator-r4")
