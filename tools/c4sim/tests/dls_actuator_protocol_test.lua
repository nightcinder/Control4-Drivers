local sim = require("c4sim")
local t = require("t")
local C4 = sim.C4
local driver = "drivers/dls-actuator/driver.lua"
local source = assert(io.open(driver, "r"))
local driverVersion = assert(source:read("*a"):match('local DRIVER_VERSION = "([^"]+)"'))
source:close()
local xml = assert(io.open("drivers/dls-actuator/driver.xml", "r"))
local driverXml = xml:read("*a")
xml:close()
local fixtureToken = "fixture-token"
local auth = "AUTH " .. fixtureToken .. " 1\n"

t.test("DRIVER_VERSION matches the Driver Version default in driver.xml", function()
  local property = driverXml:match("<name>Driver Version</name>(.-)</property>")
  t.ok(property, "driver.xml is missing the Driver Version property")
  t.eq(driverVersion, property:match("<default>%s*(.-)%s*</default>"))
end)

-- Model proxies that refuse subscriptions to unsupported optional variables.
local register = C4.RegisterVariableListener
function C4:RegisterVariableListener(id, var)
  if (id == 101 or id == 103) and var ~= 1001 then return false end
  return register(self, id, var)
end

local function start(properties, clock, persist)
  properties = properties or {}
  if properties["Brain Token"] == nil then properties["Brain Token"] = fixtureToken end
  local ok = sim.load_driver(driver, {
    properties = properties,
    start_ms = clock,
    persist = persist,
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
  t.eq(#sim.sent, 0)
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
  -- J30 checks the curtain and vacation announcements. These cases check the light protocol.
  local reply = wire(handle)
  reply = reply:gsub("^(OK [^\n]+\nA [^\n]+\n)C [^\n]+\nV [^\n]+\n", "%1", 1)
  return (reply:gsub("^(OK [^\n]+\nA [^\n]+\n)C [^\n]+\n", "%1", 1))
end

local function connect(handle)
  local boot = sim.epoch + math.floor(sim.now_ms / 1000)
  t.eq(feed(auth, handle), string.format("OK %s %.0f\nA %s\n", driverVersion, boot, sim.Properties.Automation:lower()))
end

local function disconnect(handle)
  sim.call("OnServerConnectionStatusChanged", handle, 8732, "Disconnected")
end

local function listenSet()
  local keys = {}
  for _, listener in ipairs(sim.listeners) do
    keys[#keys + 1] = listener.device .. ":" .. listener.var
  end
  table.sort(keys)
  return table.concat(keys, ",")
end

local function fault(method, replacement, fn)
  local original = C4[method]
  C4[method] = function(self, ...)
    return replacement(original, self, ...)
  end
  local ok, err = pcall(fn)
  C4[method] = original
  if not ok then error(err, 0) end
end

t.test("AUTH is first, checks token and version, and keeps the stream open", function()
  start()
  t.eq(sim.net.servers[8732], "tcp")
  t.eq(feed("PING\n", 1), "ERR AUTH\n")
  t.eq(feed("AUTH wrong 1\nSET 1 101 20 10\n", 2), "ERR AUTH\n")
  t.eq(feed("AUTH " .. fixtureToken .. " 2\n", 3), "ERR AUTH\n")
  t.eq(#sim.net.server_closed, 3)
  t.eq(feed(auth:sub(1, 5), 4), "")
  t.eq(feed(auth:sub(6) .. "PING\n", 4), ("OK %s 1767225600\nA off\nPONG off\n"):format(driverVersion))
  t.eq(feed("PING\n", 4), "PONG off\n")
  t.eq(#sim.sent, 0)
end)

t.test("an empty token cannot authenticate", function()
  start({ ["Brain Token"] = "" })
  t.eq(feed("AUTH  1\n"), "ERR AUTH\n")
  t.eq(feed(auth, 2), "ERR AUTH\n")
  t.eq(sim.Properties["Status"], "listening | Disconnected | watched 0 | queued 0")
end)

t.test("the line limit applies across reads and rejects trailing bytes from that stream", function()
  local token = string.rep("x", 193) -- AUTH plus token plus version is exactly 200 bytes.
  start({ ["Brain Token"] = token })
  t.eq(feed("AUTH " .. token .. " 1\n"), ("OK %s 1767225600\nA off\n"):format(driverVersion))
  t.eq(feed(string.rep("X", 200)), "")
  t.eq(feed("X\nPING\n"), "")
  t.eq(sim.net.server_closed[1].handle, 1)
  t.eq(feed(string.rep("X", 201) .. "\n", 2), "")
  t.eq(sim.net.server_closed[2].handle, 2)
  t.eq(feed("AUTH " .. token .. " 1\nPING\n", 3), ("OK %s 1767225600\nA off\nPONG off\n"):format(driverVersion))
end)

t.test("WATCH replaces listeners, reports both device types, and preserves report order", function()
  start()
  connect()
  t.eq(feed("WATCH 102,101,102\n"), "OK\nL 1 102 27 40 3000 750\nL 2 101 12 - - -\nR 102 2500 9000\n")
  t.eq(listenSet(), "101:1001,102:1001,102:1110,102:1121,102:1202,102:1300")
  t.eq(feed("WATCH 101,103\n"), "OK\nL 3 101 12 - - -\nL 4 103 50 - - -\n")
  t.eq(listenSet(), "101:1001,103:1001")
  t.eq(sim.Properties["Status"], "listening | Connected | watched 2 | queued 0")
  sim.fire_var(102, 1110, "35")
  t.eq(wire(1), "")
  sim.fire_var(103, 1001, "55")
  t.eq(wire(1), "L 5 103 55 - - -\n")
  t.eq(feed("SNAP\n"), "L 6 101 12 - - -\nL 7 103 55 - - -\nEND\n")
end)

t.test("invalid WATCH leaves the prior set and does not invent a level", function()
  start()
  connect()
  t.eq(feed("SNAP\n"), "END\n")
  t.eq(feed("WATCH 101\n"), "OK\nL 1 101 12 - - -\n")
  t.eq(feed("WATCH\nWATCH 101,,102\nWATCH 0\n"), "ERR\nERR\nERR\n")
  t.eq(listenSet(), "101:1001")
  sim.set_var(101, 1001, nil)
  t.eq(feed("SNAP\n"), "L 2 101 - - - -\nEND\n")
  sim.fire_var(101, 1001, "invalid")
  t.eq(wire(1), "L 3 101 - - - -\n")
  t.eq(#sim.sent, 0)
end)

t.test("SET validates range, watched membership and syntax without sending", function()
  start({ ["Automation"] = "On" })
  connect()
  feed("WATCH 101\n")
  local lines = "SET 1 101 101 0\nSET 2 101 50 60001\nSET 3 101 -1 0\n"
    .. "SET 4 102 50 100\nSET 5 101 50 0 X\nSET 6 101 1.5 0\nSET 7 101 50 -1\n"
  t.eq(feed(lines), "ERR 1 RANGE\nERR 2 RANGE\nERR 3 RANGE\nERR 4 LIGHT\nERR\nERR 6 RANGE\nERR 7 RANGE\n")
  sim.advance(1000)
  t.eq(#sim.sent, 0)
  t.eq(feed("SET 8 101 0 60000\n"), "OK 8\n")
  t.eq(sim.sent[1].params.LEVEL, 0)
  t.eq(sim.sent[1].params.TIME, 60000)
end)

t.test("the queue coalesces, honors priority and ACKs at the configured gap", function()
  start({ ["Automation"] = "On", ["Command Gap (ms)"] = 80 })
  connect()
  feed("WATCH 101,102,103\n")
  t.eq(feed("SET 90 101 12 0\n"), "OK 90\n")
  t.eq(feed("SET 1 101 10 100\nSET 2 102 20 200\nSET 3 101 30 300\nSET 4 103 40 400 P\n"),
    "ERR 1 REPLACED\n")
  t.eq(sim.Properties["Status"], "listening | Connected | watched 3 | queued 3")
  sim.advance(79)
  t.eq(wire(1), "")
  t.eq(#sim.sent, 1)
  sim.advance(1)
  t.eq(wire(1), "OK 4\n")
  sim.advance(79)
  t.eq(#sim.sent, 2)
  sim.advance(1)
  t.eq(wire(1), "OK 2\n")
  sim.advance(80)
  t.eq(wire(1), "OK 3\n")
  for i, id in ipairs({ 103, 102, 101 }) do
    local call = sim.sent[i + 1]
    t.eq(call.t, i * 80)
    t.eq(call.id, id)
    t.eq(call.cmd, "RAMP_TO_LEVEL")
  end
  t.eq(sim.sent[4].params.LEVEL, 30)
  t.eq(sim.sent[4].params.TIME, 300)
  t.eq(sim.Properties["Status"], "listening | Connected | watched 3 | queued 0")
  t.eq(feed("SET 5 101 100 0\n"), "")
  sim.advance(80)
  t.eq(sim.sent[5].t, 320)
  t.eq(wire(1), "OK 5\n")
end)

t.test("WATCH removal cancels pending commands and an increased gap delays the next send", function()
  start({ ["Automation"] = "On" })
  connect()
  feed("WATCH 101,102\nSET 90 102 27 0\n")
  feed("SET 1 101 15 20\nSET 2 102 17 20\n")
  t.eq(feed("WATCH 102\n"), "OK\nL 3 102 27 40 3000 750\nR 102 2500 9000\nERR 1 LIGHT\n")
  sim.advance(50)
  sim.Properties["Command Gap (ms)"] = 150
  sim.call("OnPropertyChanged", "Command Gap (ms)")
  sim.advance(149)
  t.eq(#sim.sent, 1)
  sim.advance(1)
  t.eq(wire(1), "OK 2\n")
  t.eq(sim.sent[2].id, 102)
  t.eq(sim.sent[2].t, 200)
end)

t.test("CCT validates inputs, coalesces only CCT and sends the established xy proxy command", function()
  start({ ["Automation"] = "On" })
  connect()
  feed("WATCH 101,102\n")
  local invalid = "CCT 1 101 4000 100\nCCT 2 102 2499 100\nCCT 3 102 9001 100\n"
    .. "CCT 4 102 4000 60001\nCCT 5 102 4000 100 PP\n"
  t.eq(feed(invalid), "ERR 1 LIGHT\nERR 2 RANGE\nERR 3 RANGE\nERR 4 RANGE\nERR\n")
  t.eq(feed("SET 6 102 40 500\nCCT 7 102 2600 0\nCCT 8 102 3000 60000\n"), "OK 6\nERR 7 REPLACED\n")
  t.eq(#sim.sent, 1)
  sim.advance(100)
  t.eq(wire(1), "OK 8\n")
  t.eq(sim.sent[1].cmd, "RAMP_TO_LEVEL")
  local call = sim.sent[2]
  t.eq(call.cmd, "SET_COLOR_TARGET")
  t.eq(call.id, 102)
  t.eq(call.params.LIGHT_COLOR_TARGET_MODE, 1)
  t.eq(call.params.LIGHT_COLOR_TARGET_RATE, 60000)
  t.ok(math.abs(call.params.LIGHT_COLOR_TARGET_X - 0.43658) < 0.0001)
  t.ok(math.abs(call.params.LIGHT_COLOR_TARGET_Y - 0.40417) < 0.0001)
  feed("CCT 9 102 2500 0\n")
  sim.advance(100)
  t.eq(wire(1), "OK 9\n")
  sim.fire_var(102, 1202, "3100")
  t.eq(wire(1), "L 3 102 27 40 3100 750\n")
  sim.fire_var(102, 1121, "250")
  t.eq(wire(1), "L 4 102 27 40 3100 250\n")
end)

t.test("ApplyScene pushes a numbered event, rejects ambiguous tokens and never commands lights", function()
  start()
  sim.exec("ApplyScene", { ROOM = "room", SCENE = "scene" })
  t.ok(sim.Properties["Last Error"]:find("no brain connected", 1, true))
  t.eq(sim.dvars.LAST_ERROR, sim.Properties["Last Error"])
  connect()
  feed("WATCH 101\n")
  sim.exec("ApplyScene", { ROOM = "two words", SCENE = "scene" })
  t.eq(wire(1), "")
  t.ok(sim.Properties["Last Error"]:find("invalid room or scene", 1, true))
  sim.exec("ApplyScene", { ROOM = "room", SCENE = "scene\tname" })
  t.eq(wire(1), "")
  sim.exec("ApplyScene", { ROOM = "room", SCENE = string.rep("s", 200) })
  t.eq(wire(1), "")
  t.ok(sim.Properties["Last Error"]:find("line too long", 1, true))
  sim.exec("ApplyScene", { ROOM = "room", SCENE = "scene" })
  t.eq(wire(1), "S 2 room scene\n")
  sim.fire_var(101, 1001, "16")
  t.eq(wire(1), "L 3 101 16 - - -\n")
  fault("ServerSend", function() error("fixture connection went away") end, function()
    sim.exec("ApplyScene", { ROOM = "room", SCENE = "scene" })
    t.eq(sim.net.server_closed[1].handle, 1)
    t.ok(sim.Properties["Last Error"]:find("fixture connection went away", 1, true))
  end)
  connect(2)
  t.eq(feed("SNAP\n", 2), "L 4 101 16 - - -\nEND\n")
  sim.advance(350000)
  t.eq(#sim.sent, 0)
end)

t.test("R3-OFF rejects authenticated SET and CCT by default and after Automation Off", function()
  start()
  connect()
  t.eq(feed("PING\n"), "PONG off\n")
  feed("WATCH 101,102\n")
  t.eq(feed("SET 1 101 42 100\nCCT 2 102 3100 100 P\n"), "ERR 1 OFF\nERR 2 OFF\n")
  t.eq(#sim.sent, 0)
  sim.exec("Automation On")
  t.eq(sim.Properties["Automation"], "On")
  t.eq(wire(1), "A on\n")
  sim.exec("Automation Off")
  t.eq(wire(1), "A off\n")
  sim.call("OnPropertyChanged", "Automation")
  t.eq(wire(1), "")
  t.eq(feed("SET 3 101 42 100 P\nCCT 4 102 3100 100\n"), "ERR 3 OFF\nERR 4 OFF\n")
  t.eq(#sim.sent, 0)
  sim.Properties["Automation"] = "On"
  sim.call("OnPropertyChanged", "Automation")
  t.eq(wire(1), "A on\n")
  t.eq(feed("PING\n"), "PONG on\n")
  t.eq(feed("SET 5 101 42 100\n"), "OK 5\n")
  t.eq(#sim.sent, 1)
end)

t.test("R3-OFF drops queued SET and CCT when switched off before dispatch", function()
  start({ ["Automation"] = "On" })
  connect()
  feed("WATCH 101,102\n")
  t.eq(feed("SET 1 101 30 100\n"), "OK 1\n")
  t.eq(feed("SET 2 101 42 100\nCCT 3 102 3100 100 P\n"), "")
  sim.Properties["Automation"] = "Off"
  sim.call("OnPropertyChanged", "Automation")
  t.eq(wire(1), "A off\nERR 3 OFF\nERR 2 OFF\n")
  sim.exec("Automation On")
  t.eq(wire(1), "A on\n")
  sim.advance(100)
  t.eq(wire(1), "")
  t.eq(#sim.sent, 1)
  t.eq(feed("CCT 4 102 3100 100\n"), "OK 4\n")
  t.eq(sim.sent[2].cmd, "SET_COLOR_TARGET")
end)

t.test("authenticated takeover preserves WATCH, drops former work and a failed takeover leaves the brain", function()
  start({ ["Automation"] = "On" })
  connect()
  feed("WATCH 101\nSET 90 101 12 0\nSET 1 101 25 100\n")
  t.eq(feed("AUTH wrong 1\n", 2), "ERR AUTH\n")
  t.eq(feed("PING\n", 1), "PONG on\n")
  connect(3)
  t.eq(sim.net.server_closed[2].handle, 1)
  t.eq(wire(1), "")
  disconnect(1)
  t.eq(feed("SNAP\n", 3), "L 2 101 12 - - -\nEND\n")
  t.eq(feed("SET 2 101 26 100\n", 3), "")
  disconnect(3)
  sim.advance(600000)
  t.eq(#sim.sent, 1)
  t.eq(wire(3), "")
  t.eq(sim.Properties["Status"], "listening | Disconnected | watched 1 | queued 0")
end)

t.test("disconnect clears a partial line and a token change drops queued authority", function()
  start({ ["Automation"] = "On" })
  t.eq(feed(auth:sub(1, 5)), "")
  disconnect(1)
  connect(1)
  feed("WATCH 101\nSET 90 101 12 0\nSET 1 101 20 0\n")
  sim.Properties["Brain Token"] = "fixture-replacement"
  sim.call("OnPropertyChanged", "Brain Token")
  sim.advance(200)
  t.eq(#sim.sent, 1)
  t.eq(feed(auth), "ERR AUTH\n")
  t.eq(feed("AUTH fixture-replacement 1\n"), ("OK %s 1767225600\nA on\n"):format(driverVersion))
end)

t.test("failed optional reads and failed device sends leave the server usable", function()
  start({ ["Automation"] = "On" })
  connect()
  feed("WATCH 102\n")
  fault("GetDeviceVariable", function(original, self, id, var)
    if id == 102 and var == 1202 then error("simulated variable read failure") end
    return original(self, id, var)
  end, function()
    t.eq(feed("SNAP\nPING\n"), "L 2 102 27 40 - 750\nR 102 2500 9000\nEND\nPONG on\n")
    t.eq(feed("CCT 1 102 3000 100\n"), "ERR 1 LIGHT\n")
    sim.fire_var(102, 1110, "31")
    t.eq(wire(1), "L 3 102 27 31 - 750\n")
  end)
  fault("SendToDevice", function() error("simulated device send failure") end, function()
    t.eq(feed("SET 2 102 22 100\n"), "ERR 2 BUSY\n")
  end)
  t.eq(feed("SNAP\nSET 3 102 23 100\n"), "L 4 102 27 31 3000 750\nR 102 2500 9000\nEND\n")
  sim.advance(100)
  t.eq(wire(1), "OK 3\n")
  t.eq(#sim.sent, 1)
  t.eq(#sim.errors, 0)
end)

t.test("a listener failure rolls back WATCH and leaves the previous light usable", function()
  start()
  connect()
  feed("WATCH 101\n")
  fault("RegisterVariableListener", function(original, self, id, var)
    if id == 102 and var == 1001 then error("simulated listener failure") end
    return original(self, id, var)
  end, function()
    t.eq(feed("WATCH 102\n"), "ERR\n")
    t.eq(listenSet(), "101:1001")
  end)
  t.eq(feed("SNAP\n"), "L 2 101 12 - - -\nEND\n")
end)

t.test("port rebind and destroy close the server and prevent queued sends", function()
  start({ ["Automation"] = "On" })
  connect()
  feed("WATCH 101\nSET 90 101 12 0\nSET 1 101 20 100\n")
  sim.Properties["Brain Port"] = 8733
  sim.call("OnPropertyChanged", "Brain Port")
  t.eq(sim.net.servers[8732], nil)
  t.eq(sim.net.servers[8733], "tcp")
  t.eq(#sim.sent, 1)
  connect(2)
  feed("SET 2 101 30 100\n", 2)
  sim.call("OnDriverDestroyed")
  sim.advance(600000)
  t.eq(next(sim.net.servers), nil)
  t.eq(#sim.listeners, 0)
  t.eq(#sim.timers, 0)
  t.eq(#sim.sent, 1)
end)

t.test("reload resets watches and numbered reports while heartbeat uses load time", function()
  start()
  connect()
  t.eq(feed("WATCH 101\n"), "OK\nL 1 101 12 - - -\n")
  sim.exec("ApplyScene", { ROOM = "room", SCENE = "scene" })
  t.eq(wire(1), "S 2 room scene\n")
  local heartbeat = sim.dvars.HEARTBEAT
  t.ok(heartbeat:match("^%d%d%d%d%-%d%d%-%d%dT%d%d:%d%d:%d%d$"))
  sim.advance(299999)
  t.eq(sim.dvars.HEARTBEAT, heartbeat)
  sim.advance(1)
  t.ok(sim.dvars.HEARTBEAT ~= heartbeat)
  local persist = sim.persist
  sim.call("OnDriverDestroyed")
  start({ ["Automation"] = "On" }, 300000, persist)
  connect()
  t.eq(feed("SNAP\nSET 1 101 20 100\n"), "END\nERR 1 LIGHT\n")
  t.eq(#sim.listeners, 0)
  t.eq(feed("WATCH 101\n"), "OK\nL 1 101 12 - - -\n")
end)

t.test("a late-init failure does not stop the server or housekeeping timers", function()
  fault("GetDriverConfigInfo", function() error("simulated XML version read failure") end, function()
    fault("UpdateProperty", function(original, self, name, value)
      if name == "Driver Version" or name == "Status" then error("simulated property failure") end
      return original(self, name, value)
    end, function()
      start({ ["Remote Log URL"] = "https://example.invalid/loki/api/v1/push" })
      local realDate = sim.env.os.date
      sim.env.os.date = function() error("simulated clock failure") end
      -- Destroy and re-enter late init so the guarded startup itself sees the fault.
      sim.call("OnDriverDestroyed")
      sim.Properties["Remote Log URL"] = "https://example.invalid/loki/alternate"
      sim.call("OnDriverLateInit")
      sim.env.os.date = realDate
      sim.advance(0) -- Sweep the cancelled timers from the first load.
      t.eq(#sim.timers, 2)
      t.ok(sim.Properties["Last Error"]:find("simulated clock failure", 1, true))
      t.eq(sim.dvars.LAST_ERROR, sim.Properties["Last Error"])
      connect()
      t.eq(feed("PING\n"), "PONG off\n")
      sim.queue_http("alternate", "", 204)
      sim.advance(15000)
      t.eq(#sim.http, 1)
      sim.advance(285000)
      t.ok(sim.dvars.HEARTBEAT ~= "")
      t.eq(#sim.errors, 0)
    end)
  end)
end)

t.test("Loki stays disabled until configured", function()
  start()
  sim.advance(15000)
  t.eq(#sim.http, 0)
  t.eq(#sim.sent, 0)
end)

-- Keep this helper independent of the version and new AUTH response so each
-- regression can reach its own assertion on the 0.1.0 driver.
local function authenticate(handle)
  t.ok(feed(auth, handle):match("^OK %S+ %d+\n"))
end

local function occupyGap()
  feed("SET 90 101 12 0\n")
  if #sim.sent == 0 then
    sim.advance(100)
    wire(1)
  end
  t.eq(#sim.sent, 1)
end

t.test("R2-01 listener retries a nil and then throwing CreateServer", function()
  local attempts = 0
  fault("CreateServer", function(original, self, port)
    attempts = attempts + 1
    if attempts == 1 then return nil end
    if attempts == 2 then error("fixture port held") end
    return original(self, port)
  end, function()
    start()
    t.eq(sim.Properties.Status, "not listening | Disconnected | watched 0 | queued 0")
    sim.advance(29999)
    t.eq(attempts, 1)
    sim.advance(1)
    t.eq(attempts, 2)
    sim.advance(30000)
    t.eq(attempts, 3)
    t.eq(sim.net.servers[8732], "tcp")
    t.ok(sim.Properties.Status:find("listening", 1, true))
    authenticate()
  end)
end)

t.test("R2-02 WATCH and SNAP complete when a required level read fails", function()
  start()
  authenticate()
  fault("GetDeviceVariable", function(original, self, id, var)
    if id == 102 and var == 1001 then error("fixture light unavailable") end
    return original(self, id, var)
  end, function()
    t.eq(feed("WATCH 101,102,103\n"),
      "OK\nL 1 101 12 - - -\nL 2 102 - 40 3000 750\nL 3 103 50 - - -\nR 102 2500 9000\n")
    t.eq(feed("SNAP\n"),
      "L 4 101 12 - - -\nL 5 102 - 40 3000 750\nL 6 103 50 - - -\nR 102 2500 9000\nEND\n")
  end)
  sim.fire_var(102, 1001, "27")
  t.eq(wire(1), "L 7 102 27 40 3000 750\n")
  t.eq(#sim.sent, 0)
end)

t.test("R2-03 ONLINE and unrelated disconnects preserve queued authority", function()
  start({ ["Automation"] = "On" })
  authenticate()
  feed("WATCH 101,103\n")
  occupyGap()
  feed("SET 1 103 32 20\n")
  sim.call("OnServerConnectionStatusChanged", 1, 8732, "ONLINE")
  disconnect(2)
  t.eq(feed("PING\n"), "PONG on\n")
  sim.advance(100)
  t.eq(wire(1), "OK 1\n")
  t.eq(sim.sent[2].id, 103)
  feed("SET 2 103 42 20\n")
  sim.call("OnServerConnectionStatusChanged", 1, 8732, "OFFLINE")
  sim.advance(100)
  t.eq(#sim.sent, 2)
end)

t.test("R2-04 priority is FIFO and priority CCT precedes its SET", function()
  start({ ["Automation"] = "On" })
  authenticate()
  feed("WATCH 101,102,103\n")
  occupyGap()
  t.eq(feed("SET 1 101 21 0\nCCT 2 102 3100 1000 P\nSET 3 102 37 30 P\nSET 4 103 54 20 P\n"), "")
  sim.advance(400)
  t.eq(wire(1), "OK 2\nOK 3\nOK 4\nOK 1\n")
  t.eq(sim.sent[2].cmd, "SET_COLOR_TARGET")
  t.eq(sim.sent[3].id, 102)
  t.eq(sim.sent[4].id, 103)
  t.eq(sim.sent[5].id, 101)
end)

t.test("R2-FIFO priority SETs preserve arrival order independently of CCT", function()
  start({ ["Automation"] = "On" })
  authenticate()
  feed("WATCH 101,102,103\n")
  occupyGap()
  t.eq(feed("SET 1 101 21 0 P\nSET 2 102 37 30 P\nSET 3 103 54 20 P\n"), "")
  sim.advance(300)
  t.eq(wire(1), "OK 1\nOK 2\nOK 3\n")
  for index, id in ipairs({ 101, 102, 103 }) do t.eq(sim.sent[index + 1].id, id) end
end)

t.test("R2-05 blank LIFX values and newly available range are re-probed", function()
  start({ ["Automation"] = "On" })
  authenticate()
  sim.set_var(102, 1110, "")
  sim.set_var(102, 1121, nil)
  sim.set_var(102, 1202, "")
  sim.set_var(102, 1300, nil)
  t.eq(feed("WATCH 102\n"), "OK\nL 1 102 27 - - -\n")
  sim.set_var(102, 1110, "40")
  sim.set_var(102, 1202, "3000")
  sim.fire_var(102, 1121, "750")
  t.eq(wire(1), "L 2 102 27 40 3000 750\n")
  sim.fire_var(102, 1300, "2500-9000")
  t.eq(wire(1), "R 102 2500 9000\n")
  t.eq(feed("SNAP\n"), "L 3 102 27 40 3000 750\nR 102 2500 9000\nEND\n")
  t.eq(feed("CCT 1 102 3100 1000\n"), "OK 1\n")
  t.eq(sim.sent[1].cmd, "SET_COLOR_TARGET")
end)

t.test("R2-OPTIONAL a later SNAP re-probes and subscribes after initial refusal", function()
  start()
  authenticate()
  sim.set_var(102, 1202, nil)
  sim.set_var(102, 1300, nil)
  fault("RegisterVariableListener", function(original, self, id, var)
    if id == 102 and (var == 1202 or var == 1300) and C4:GetDeviceVariable(id, var) == nil then
      return false
    end
    return original(self, id, var)
  end, function()
    t.eq(feed("WATCH 102\n"), "OK\nL 1 102 27 40 - 750\n")
    sim.set_var(102, 1202, "3000")
    sim.set_var(102, 1300, "2500-9000")
    t.eq(feed("SNAP\n"), "L 2 102 27 40 3000 750\nR 102 2500 9000\nEND\n")
    sim.fire_var(102, 1202, "3050")
    t.eq(wire(1), "L 3 102 27 40 3050 750\n")
  end)
end)

t.test("R2-06 Loki has its own stream and decoded beacon", function()
  start({ ["Remote Log URL"] = "https://example.invalid/loki" })
  sim.queue_http("loki", "", 204)
  sim.advance(15000)
  local post = sim.http[1]
  t.eq(post.method, "POST")
  t.eq(post.headers["Content-Type"], "application/json")
  local stream = C4:JsonDecode(post.body).streams[1]
  t.eq(stream.stream.driver, "dls-actuator")
  t.eq(stream.stream.job, "control4")
  t.eq(stream.stream.version, driverVersion)
  t.eq(stream.values[1][1], "1767225600000000000")
  t.eq(stream.values[1][2]:match("^dls%-actuator loaded version (%S+) xml v"), driverVersion)
end)

t.test("R2-07a four silent pre-auth sockets expire at five seconds", function()
  start()
  authenticate(1)
  for handle = 2, 6 do
    sim.call("OnServerConnectionStatusChanged", handle, 8732, "ONLINE")
  end
  t.eq(#sim.net.server_closed, 1)
  t.eq(sim.net.server_closed[1].handle, 6)
  sim.advance(4999)
  t.eq(#sim.net.server_closed, 1)
  t.eq(feed("AU", 2), "")
  sim.advance(1)
  t.eq(#sim.net.server_closed, 5)
  t.eq(feed("PING\n"), "PONG off\n")
end)

t.test("R2-07b brain liveness extends on PING but not on partial data", function()
  start()
  authenticate()
  feed("WATCH 101\n")
  sim.advance(29999)
  t.eq(feed("PING\n"), "PONG off\n")
  sim.advance(29999)
  t.eq(feed("SE"), "")
  t.eq(#sim.net.server_closed, 0)
  sim.advance(1)
  t.eq(#sim.net.server_closed, 1)
  t.eq(sim.net.server_closed[1].handle, 1)
  authenticate(2)
  t.eq(feed("SNAP\n", 2), "L 2 101 12 - - -\nEND\n")
  t.eq(#sim.sent, 0)
end)

t.test("R2-08 CRLF and empty lines preserve AUTH and only repeated AUTH gets ERR", function()
  start()
  t.eq(feed("\r\n\n"), "")
  local answer = feed(auth:gsub("\n", "\r\n") .. "\r\n" .. auth .. "PING\r\n")
  t.ok(answer:match("^OK %S+ %d+\nA off\nERR\nPONG off\n$"))
  t.eq(#sim.net.server_closed, 0)
end)

t.test("R2-09a idle command is sent at its arrival time", function()
  start({ ["Automation"] = "On" })
  authenticate()
  feed("WATCH 101\n")
  sim.advance(321)
  t.eq(feed("SET 1 101 20 10 P\n"), "OK 1\n")
  t.eq(sim.sent[1].t, 321)
end)

t.test("R2-09b timer failure keeps the current send and replies in dispatch order", function()
  start({ ["Automation"] = "On" })
  authenticate()
  feed("WATCH 101,102,103\n")
  occupyGap()
  t.eq(feed("SET 1 101 21 0\nSET 2 102 31 0\nSET 3 103 41 0\n"), "")
  fault("SetTimer", function(original, self, delay, callback, repeating)
    if delay == 100 then error("fixture timer exhausted") end
    return original(self, delay, callback, repeating)
  end, function()
    sim.advance(100)
    t.eq(wire(1), "OK 1\nERR 2 BUSY\nERR 3 BUSY\n")
    t.eq(#sim.sent, 2)
    t.eq(feed("SET 4 103 42 0\n"), "ERR 4 BUSY\n")
    t.eq(#sim.sent, 2)
  end)
  sim.advance(100)
  t.eq(feed("SET 5 103 43 0\n"), "OK 5\n")
  t.eq(#sim.sent, 3)
end)

t.test("R2-10 guarded errors keep their cause and deduplicate property, variable and Loki writes", function()
  start({ ["Automation"] = "On", ["Remote Log URL"] = "https://example.invalid/loki" })
  authenticate()
  feed("WATCH 101\n")
  local writes = 0
  fault("SetVariable", function(original, self, name, value)
    if name == "LAST_ERROR" then writes = writes + 1 end
    return original(self, name, value)
  end, function()
    fault("SendToDevice", function() error('fixture "send"\\failure') end, function()
      local function fail(seq)
        feed("SET " .. seq .. " 101 20 0\n")
        sim.advance(100)
        wire(1)
      end
      fail(1)
      t.ok(sim.Properties["Last Error"]:find('fixture "send"\\failure', 1, true))
      local first = sim.Properties["Last Error"]
      sim.advance(1000)
      fail(2)
      t.eq(sim.Properties["Last Error"], first)
      t.eq(sim.dvars.LAST_ERROR, first)
      t.eq(writes, 1)
      sim.queue_http("loki", "", 204)
      sim.advance(14800)
      local count = 0
      for _, entry in ipairs(C4:JsonDecode(sim.http[1].body).streams[1].values) do
        if entry[2]:find('fixture "send"\\failure', 1, true) then count = count + 1 end
      end
      t.eq(count, 1)
      for _ = 1, 3 do
        sim.advance(15000)
        feed("PING\n")
      end
      fail(3)
      t.eq(writes, 2)
    end)
  end)
end)

t.test("R2-11 feedback rounds half up with integer text and accepts string callback IDs", function()
  start()
  authenticate()
  sim.set_var(102, 1001, "40.0")
  sim.set_var(102, 1110, "40.5")
  sim.set_var(102, 1202, "3000.5")
  sim.set_var(102, 1121, "750.5")
  t.eq(feed("WATCH 102\n"), "OK\nL 1 102 40 41 3001 751\nR 102 2500 9000\n")
  sim.call("OnWatchedVariableChanged", "102", "1001", "101")
  t.eq(wire(1), "L 2 102 - 41 3001 751\n")
  disconnect(1)
  sim.call("OnWatchedVariableChanged", "102", "1001", "10")
  t.eq(wire(1), "")
end)

t.test("R2-12 AUTH announces current Automation before accepting later commands", function()
  start({ ["Automation"] = "On" })
  t.ok(feed(auth .. "PING\n"):match("^OK %S+ %d+\nA on\nPONG on\n$"))
end)

t.test("R2-13 Brain Token is a DriverWorks password property", function()
  local xml = assert(io.open("drivers/dls-actuator/driver.xml", "rb"))
  local source = xml:read("*a")
  xml:close()
  local tokenProperty = source:match("<name>Brain Token</name>(.-)</property>")
  t.ok(tokenProperty and tokenProperty:match("<password>true</password>"))
end)

t.test("R2-WATCH-PLUS appends unique IDs, reports only the batch and rolls back bad input", function()
  start()
  authenticate()
  t.eq(feed("WATCH 101\n"), "OK\nL 1 101 12 - - -\n")
  t.eq(feed("WATCH+ 102,103,102,101\n"),
    "OK\nL 2 102 27 40 3000 750\nL 3 103 50 - - -\nL 4 101 12 - - -\nR 102 2500 9000\n")
  t.eq(feed("WATCH+ 103,0\nWATCH+\n"), "ERR\nERR\n")
  t.eq(feed("SNAP\n"),
    "L 5 101 12 - - -\nL 6 102 27 40 3000 750\nL 7 103 50 - - -\nR 102 2500 9000\nEND\n")
end)

t.test("R2-RANGE rejects unknown colour and revalidates a queued CCT after a range change", function()
  start({ ["Automation"] = "On" })
  authenticate()
  sim.set_var(102, 1300, "unknown format")
  feed("WATCH 101,102\n")
  t.eq(feed("CCT 1 102 3000 10\n"), "ERR 1 LIGHT\n")
  sim.fire_var(102, 1300, "2500-9000")
  t.eq(wire(1), "R 102 2500 9000\n")
  t.eq(feed("CCT 2 102 2499 0\n"), "ERR 2 RANGE\n")
  occupyGap()
  t.eq(feed("CCT 3 102 3000 0\n"), "")
  sim.fire_var(102, 1300, "3100-9000")
  t.eq(wire(1), "R 102 3100 9000\n")
  sim.advance(100)
  t.eq(wire(1), "ERR 3 RANGE\n")
  t.eq(#sim.sent, 1)
end)

t.test("R2-REVIEW5 failed WATCH removal reports the real error and rolls back listeners", function()
  start()
  authenticate()
  feed("WATCH 101,103\n")
  local originalListeners = listenSet()
  fault("UnregisterVariableListener", function(original, self, id, var)
    if id == 101 and var == 1001 then error("fixture unregister failed") end
    return original(self, id, var)
  end, function()
    t.eq(feed("WATCH 102\n"), "ERR\n")
    t.eq(listenSet(), originalListeners)
    t.ok(sim.Properties["Last Error"]:find("fixture unregister failed", 1, true))
    t.eq(feed("SNAP\n"), "L 3 101 12 - - -\nL 4 103 50 - - -\nEND\n")
  end)
end)

t.test("R2-INIT late init retries early registration and restores persisted error", function()
  local failed = {}
  fault("AddVariable", function(original, self, name, ...)
    if not failed[name] then
      failed[name] = true
      error("fixture variable service still starting")
    end
    return original(self, name, ...)
  end, function()
    fault("UpdateProperty", function(original, self, name, value)
      if name == "Driver Version" and not failed[name] then
        failed[name] = true
        error("fixture property service still starting")
      end
      return original(self, name, value)
    end, function()
      start({ ["Driver Version"] = "fixture old version" }, nil,
        { actuatorLastError = "fixture saved error" })
      t.ok(failed.HEARTBEAT and failed.LAST_ERROR and failed["Driver Version"])
      t.eq(sim.Properties["Driver Version"], driverVersion)
      t.eq(sim.Properties["Last Error"], "fixture saved error")
      t.eq(sim.dvars.LAST_ERROR, "fixture saved error")
      t.ok(sim.dvars.HEARTBEAT ~= nil and sim.dvars.HEARTBEAT ~= "")
    end)
  end)
end)

t.test("R2-LOKI rejected POST is retried and a daily beacon is emitted the next day", function()
  start({ ["Remote Log URL"] = "https://example.invalid/loki" })
  sim.queue_http("loki", "", 503)
  sim.queue_http("loki", "", 204)
  sim.advance(30000)
  t.eq(#sim.http, 2)
  t.eq(sim.http[1].body, sim.http[2].body)
  sim.queue_http("loki", "", 204)
  sim.queue_http("loki", "", 204)
  sim.advance(2 * 86400000)
  t.eq(#sim.http, 4)
  local stream = C4:JsonDecode(sim.http[4].body).streams[1]
  t.eq(stream.values[1][2]:match("^dls%-actuator daily version (%S+) xml v"), driverVersion)
end)

local function sentLights(first)
  local calls = {}
  for i = first or 1, #sim.sent do
    local call = sim.sent[i]
    calls[#calls + 1] = string.format("%s %s %s %s t%d", call.id, call.cmd, tostring(call.params.LEVEL),
      tostring(call.params.TIME), call.t)
  end
  return table.concat(calls, ", ")
end

local function setGap(value)
  sim.Properties["Command Gap (ms)"] = value
  sim.call("OnPropertyChanged", "Command Gap (ms)")
end

t.test("GAP0 sends every light in the same callback, in arrival order, without a gap timer", function()
  start({ ["Automation"] = "On", ["Command Gap (ms)"] = 0 })
  connect()
  feed("WATCH 101,102,103\n")
  local delays = {}
  fault("SetTimer", function(original, self, delay, callback, repeating)
    delays[#delays + 1] = delay
    return original(self, delay, callback, repeating)
  end, function()
    t.eq(feed("SET 1 103 10 3000 P\nSET 2 101 20 3100 P\nSET 3 102 30 3200 P\n"), "OK 1\nOK 2\nOK 3\n")
  end)
  t.eq(sentLights(), "103 RAMP_TO_LEVEL 10 3000 t0, 101 RAMP_TO_LEVEL 20 3100 t0, 102 RAMP_TO_LEVEL 30 3200 t0")
  t.eq(table.concat(delays, ","), "30000") -- only the brain liveness timeout
  t.eq(sim.Properties["Status"], "listening | Connected | watched 3 | queued 0")
end)

t.test("GAP0 is the XML minimum and the default stays 100", function()
  local property = driverXml:match("<name>Command Gap %(ms%)</name>(.-)</property>")
  t.eq(property:match("<minimum>%s*(.-)%s*</minimum>"), "0")
  t.eq(property:match("<default>%s*(.-)%s*</default>"), "100")
end)

t.test("GAP0 boundary: a gap of 1 or 80 still holds the second light", function()
  for _, gap in ipairs({ 1, 80 }) do
    start({ ["Automation"] = "On", ["Command Gap (ms)"] = gap })
    connect()
    feed("WATCH 101,102\n")
    t.eq(feed("SET 1 101 20 3000\nSET 2 102 30 3000\n"), "OK 1\n")
    t.eq(#sim.sent, 1)
    sim.advance(gap - 1)
    t.eq(#sim.sent, 1)
    sim.advance(1)
    t.eq(wire(1), "OK 2\n")
    t.eq(sim.sent[2].t, gap)
  end
end)

t.test("GAP0 set while commands wait drains the queue once, even after a very long old gap", function()
  start({ ["Automation"] = "On", ["Command Gap (ms)"] = 2147483647 })
  connect()
  feed("WATCH 101,102,103\n")
  t.eq(feed("SET 1 101 10 3000\nSET 2 102 20 3100\nSET 3 103 30 3200\n"), "OK 1\n")
  sim.advance(20)
  setGap(0)
  t.eq(wire(1), "OK 2\nOK 3\n")
  t.eq(sentLights(2), "102 RAMP_TO_LEVEL 20 3100 t20, 103 RAMP_TO_LEVEL 30 3200 t20")
  t.eq(sim.Properties["Status"], "listening | Connected | watched 3 | queued 0")
  setGap(0)
  sim.advance(20000)
  t.eq(wire(1), "")
  t.eq(#sim.sent, 3)
  -- Going back to a positive gap does not bring the old deadline back.
  setGap(100)
  t.eq(feed("SET 4 101 40 3000\nSET 5 102 50 3000\n"), "OK 4\n")
  sim.advance(100)
  t.eq(wire(1), "OK 5\n")
end)

t.test("GAP0 ignores the cooldown left by an earlier session and gap", function()
  start({ ["Automation"] = "On", ["Command Gap (ms)"] = 80 })
  connect()
  feed("WATCH 101,102\n")
  t.eq(feed("SET 1 101 10 3000\nSET 2 102 20 3000\n"), "OK 1\n")
  disconnect(1)
  setGap(0)
  connect(2)
  t.eq(feed("SET 3 102 30 3000\n", 2), "OK 3\n")
  t.eq(sentLights(2), "102 RAMP_TO_LEVEL 30 3000 t0")
  sim.advance(1000)
  t.eq(#sim.sent, 2)
end)

t.test("GAP0 one failing device send gets BUSY and the rest of the batch still goes out", function()
  start({ ["Automation"] = "On", ["Command Gap (ms)"] = 0 })
  connect()
  feed("WATCH 101,102,103\n")
  fault("SendToDevice", function(original, self, id, command, params)
    if id == 102 then error("fixture device send failure") end
    return original(self, id, command, params)
  end, function()
    t.eq(feed("SET 1 101 10 3000\nSET 2 102 20 3000\nSET 3 103 30 3000\n"), "OK 1\nERR 2 BUSY\nOK 3\n")
  end)
  t.eq(sentLights(), "101 RAMP_TO_LEVEL 10 3000 t0, 103 RAMP_TO_LEVEL 30 3000 t0")
  t.ok(sim.Properties["Last Error"]:find("fixture device send failure", 1, true))
end)

t.test("GAP0 Automation Off during a batch refuses the rest of it", function()
  start({ ["Automation"] = "On", ["Command Gap (ms)"] = 0 })
  connect()
  feed("WATCH 101,102,103\n")
  fault("SendToDevice", function(original, self, id, command, params)
    original(self, id, command, params)
    sim.exec("Automation Off")
  end, function()
    t.eq(feed("SET 1 101 10 3000\nSET 2 102 20 3000\nSET 3 103 30 3000 P\n"),
      "A off\nOK 1\nERR 2 OFF\nERR 3 OFF\n")
  end)
  t.eq(feed("CCT 4 102 3000 0\n"), "ERR 4 OFF\n")
  t.eq(#sim.sent, 1)
end)

t.test("GAP0 Automation Off while the old queue drains refuses what has not been sent", function()
  start({ ["Automation"] = "On", ["Command Gap (ms)"] = 80 })
  connect()
  feed("WATCH 101,102,103\n")
  t.eq(feed("SET 1 101 10 3000\nSET 2 102 20 3000\nSET 3 103 30 3000\n"), "OK 1\n")
  fault("SendToDevice", function(original, self, id, command, params)
    original(self, id, command, params)
    sim.exec("Automation Off")
  end, function() setGap(0) end)
  t.eq(wire(1), "A off\nERR 3 OFF\nOK 2\n")
  sim.advance(1000)
  t.eq(#sim.sent, 2)
end)

local function logLines()
  sim.queue_http("loki", "", 204)
  sim.advance(15000)
  local lines = {}
  for _, post in ipairs(sim.http) do
    for _, entry in ipairs(C4:JsonDecode(post.body).streams[1].values) do
      if entry[2]:find("dls-actuator send ", 1, true) then lines[#lines + 1] = entry[2] end
    end
  end
  return table.concat(lines, "; ")
end

t.test("TIMING logs id, kind, start and duration for each light send, failed ones too", function()
  start({ ["Automation"] = "On", ["Command Gap (ms)"] = 0, ["Curtain Automation"] = "On",
    ["Remote Log URL"] = "https://example.invalid/loki" })
  connect()
  feed("WATCH 101,102\nCWATCH 104\n")
  sim.advance(500)
  fault("SendToDevice", function(original, self, id, command, params)
    sim.now_ms = sim.now_ms + 7 -- a send that blocks for 7 ms
    if id == 101 then error("fixture device send failure") end
    return original(self, id, command, params)
  end, function()
    t.eq(feed("SET 1 102 20 3000\nCCT 2 102 3000 0\nSET 3 101 30 3000\nCUR 4 104 OPEN\n"),
      "OK 1\nOK 2\nERR 3 BUSY\nOK 4\n")
  end)
  t.eq(sim.sent[#sim.sent].cmd, "OPEN") -- the curtain went out, without a timing line
  t.eq(logLines(), "dls-actuator send id=102 kind=SET start_ms=500 duration_ms=7; "
    .. "dls-actuator send id=102 kind=CCT start_ms=507 duration_ms=7; "
    .. "dls-actuator send id=101 kind=SET start_ms=514 duration_ms=7")
end)

t.test("TIMING a clock or log failure never fails a send or stops the queue", function()
  local url = "https://example.invalid/loki"
  local faults = {
    -- Gap 0 needs no clock at all, so a dead clock only loses the timing line.
    { gap = 0, break_it = function() C4.GetTime = function() error("fixture clock failure") end end },
    { gap = 0, break_it = function() C4.GetTime = function() return "not a clock" end end },
    -- The log itself fails (remoteLog stamps each line with os.time).
    { gap = 0, break_it = function() sim.env.os.time = function() error("fixture log failure") end end },
  }
  for _, case in ipairs(faults) do
    start({ ["Automation"] = "On", ["Command Gap (ms)"] = case.gap, ["Remote Log URL"] = url })
    connect()
    feed("WATCH 101,102\n")
    local getTime = C4.GetTime
    case.break_it()
    local ok, reply = pcall(feed, "SET 1 101 20 3000\nSET 2 102 30 3000\n")
    C4.GetTime = getTime
    t.ok(ok, tostring(reply))
    t.eq(reply, "OK 1\nOK 2\n")
    t.eq(#sim.sent, 2)
  end

  -- A positive gap still needs the clock for the gap. Break only the read that follows the send.
  start({ ["Automation"] = "On", ["Command Gap (ms)"] = 80, ["Remote Log URL"] = url })
  connect()
  feed("WATCH 101,102\n")
  local getTime = C4.GetTime
  fault("SendToDevice", function(original, self, id, command, params)
    original(self, id, command, params)
    C4.GetTime = function()
      C4.GetTime = getTime
      error("fixture clock failure")
    end
  end, function()
    t.eq(feed("SET 1 101 20 3000\nSET 2 102 30 3000\n"), "OK 1\n")
    sim.advance(80)
    t.eq(wire(1), "OK 2\n")
  end)
  t.eq(#sim.sent, 2)
end)

t.finish("dls-actuator-protocol")
