local sim = require("c4sim")
local t = require("t")
local C4 = sim.C4
local driver = "drivers/dls-actuator/driver.lua"
local fixtureToken = "fixture-token"
local auth = "AUTH " .. fixtureToken .. " 1\n"

-- c4sim records ServerSend and ServerCloseClient. Model the C4-bound server
-- methods as in dls_presence_tcp_test.lua to track the bound port as well.
function C4:CreateServer(port)
  sim.net.servers[port] = "tcp"
  return true
end

function C4:DestroyServer()
  sim.net.servers = {}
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
      s.set_var(103, 1001, "50")
    end,
  })
  t.ok(ok, tostring(sim.errors[1]))
  t.eq(#sim.sent, 0)
end

local function wire(handle)
  local lines = {}
  for _, entry in ipairs(sim.net.server_sent) do
    if entry.handle == handle then lines[#lines + 1] = entry.data end
  end
  sim.net.server_sent = {}
  return table.concat(lines)
end

local function feed(data, handle)
  handle = handle or 1
  sim.call("OnServerDataIn", handle, data, "192.0.2.1", 50000)
  return wire(handle)
end

local function connect(handle)
  local boot = sim.epoch + math.floor(sim.now_ms / 1000)
  t.eq(feed(auth, handle), string.format("OK 0.1.0 %d\n", boot))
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
  t.eq(feed(auth:sub(6) .. "PING\n", 4), "OK 0.1.0 1767225600\nPONG off\n")
  t.eq(feed("PING\n", 4), "PONG off\n")
  t.eq(#sim.sent, 0)
end)

t.test("an empty token cannot authenticate", function()
  start({ ["Brain Token"] = "" })
  t.eq(feed("AUTH  1\n"), "ERR AUTH\n")
  t.eq(feed(auth, 2), "ERR AUTH\n")
  t.eq(sim.Properties["Status"], "Disconnected | watched 0 | queued 0")
end)

t.test("the line limit applies across reads and rejects trailing bytes from that stream", function()
  local token = string.rep("x", 193) -- AUTH plus token plus version is exactly 200 bytes.
  start({ ["Brain Token"] = token })
  t.eq(feed("AUTH " .. token .. " 1\n"), "OK 0.1.0 1767225600\n")
  t.eq(feed(string.rep("X", 200)), "")
  t.eq(feed("X\nPING\n"), "ERR\n")
  t.eq(sim.net.server_closed[1].handle, 1)
  t.eq(feed(string.rep("X", 201) .. "\n", 2), "ERR AUTH\n")
  t.eq(feed("AUTH " .. token .. " 1\nPING\n", 3), "OK 0.1.0 1767225600\nPONG off\n")
end)

t.test("WATCH replaces listeners, reports both device types, and preserves report order", function()
  start()
  connect()
  t.eq(feed("WATCH 102,101,102\n"), "OK\nL 1 102 27 40 3000 750\nL 2 101 12 - - -\n")
  t.eq(listenSet(), "101:1001,102:1001,102:1110,102:1121,102:1202")
  t.eq(feed("WATCH 101,103\n"), "OK\nL 3 101 12 - - -\nL 4 103 50 - - -\n")
  t.eq(listenSet(), "101:1001,103:1001")
  t.eq(sim.Properties["Status"], "Connected | watched 2 | queued 0")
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
  t.eq(feed("WATCH\nWATCH 101,,102\nWATCH 999\n"), "ERR LIGHT\nERR LIGHT\nERR LIGHT\n")
  t.eq(listenSet(), "101:1001")
  sim.set_var(101, 1001, nil)
  t.eq(feed("SNAP\n"), "ERR LIGHT\n")
  sim.fire_var(101, 1001, "invalid")
  t.eq(wire(1), "")
  t.ok(sim.Properties["Last Error"]:find("Light feedback unavailable", 1, true))
end)

t.test("SET validates range, watched membership and syntax without sending", function()
  start()
  connect()
  feed("WATCH 101\n")
  local lines = "SET 1 101 101 0\nSET 2 101 50 60001\nSET 3 101 -1 0\n"
    .. "SET 4 102 50 100\nSET 5 101 50 0 X\nSET 6 101 1.5 0\nSET 7 101 50 -1\n"
  t.eq(feed(lines), "ERR 1 RANGE\nERR 2 RANGE\nERR 3 RANGE\nERR 4 LIGHT\nERR\nERR 6 RANGE\nERR 7 RANGE\n")
  sim.advance(1000)
  t.eq(#sim.sent, 0)
  t.eq(feed("SET 8 101 0 60000\n"), "")
  sim.advance(100)
  t.eq(wire(1), "OK 8\n")
  t.eq(sim.sent[1].params.LEVEL, 0)
  t.eq(sim.sent[1].params.TIME, 60000)
end)

t.test("the queue coalesces, honors priority and ACKs at the configured gap", function()
  start({ ["Command Gap (ms)"] = 80 })
  connect()
  feed("WATCH 101,102,103\n")
  t.eq(feed("SET 1 101 10 100\nSET 2 102 20 200\nSET 3 101 30 300\nSET 4 103 40 400 P\n"),
    "ERR 1 REPLACED\n")
  t.eq(sim.Properties["Status"], "Connected | watched 3 | queued 3")
  sim.advance(79)
  t.eq(wire(1), "")
  t.eq(#sim.sent, 0)
  sim.advance(1)
  t.eq(wire(1), "OK 4\n")
  sim.advance(79)
  t.eq(#sim.sent, 1)
  sim.advance(1)
  t.eq(wire(1), "OK 2\n")
  sim.advance(80)
  t.eq(wire(1), "OK 3\n")
  for i, id in ipairs({ 103, 102, 101 }) do
    local call = sim.sent[i]
    t.eq(call.t, i * 80)
    t.eq(call.id, id)
    t.eq(call.cmd, "RAMP_TO_LEVEL")
  end
  t.eq(sim.sent[3].params.LEVEL, 30)
  t.eq(sim.sent[3].params.TIME, 300)
  t.eq(sim.Properties["Status"], "Connected | watched 3 | queued 0")
  t.eq(feed("SET 5 101 100 0\n"), "")
  sim.advance(80)
  t.eq(sim.sent[4].t, 320)
  t.eq(wire(1), "OK 5\n")
end)

t.test("WATCH removal cancels pending commands and an increased gap delays the next send", function()
  start()
  connect()
  feed("WATCH 101,102\n")
  feed("SET 1 101 15 20\nSET 2 102 17 20\n")
  t.eq(feed("WATCH 102\n"), "OK\nL 3 102 27 40 3000 750\nERR 1 LIGHT\n")
  sim.advance(50)
  sim.Properties["Command Gap (ms)"] = 150
  sim.call("OnPropertyChanged", "Command Gap (ms)")
  sim.advance(149)
  t.eq(#sim.sent, 0)
  sim.advance(1)
  t.eq(wire(1), "OK 2\n")
  t.eq(sim.sent[1].id, 102)
  t.eq(sim.sent[1].t, 200)
end)

t.test("CCT validates inputs, coalesces only CCT and sends the established xy proxy command", function()
  start()
  connect()
  feed("WATCH 101,102\n")
  local invalid = "CCT 1 101 4000 100\nCCT 2 102 999 100\nCCT 3 102 20001 100\n"
    .. "CCT 4 102 4000 60001\nCCT 5 102 4000 100 P\n"
  t.eq(feed(invalid), "ERR 1 LIGHT\nERR 2 RANGE\nERR 3 RANGE\nERR 4 RANGE\nERR\n")
  t.eq(feed("SET 6 102 40 500\nCCT 7 102 1000 0\nCCT 8 102 3000 60000\n"), "ERR 7 REPLACED\n")
  t.eq(#sim.sent, 0)
  sim.advance(200)
  t.eq(wire(1), "OK 6\nOK 8\n")
  t.eq(sim.sent[1].cmd, "RAMP_TO_LEVEL")
  local call = sim.sent[2]
  t.eq(call.cmd, "SET_COLOR_TARGET")
  t.eq(call.id, 102)
  t.eq(call.params.LIGHT_COLOR_TARGET_MODE, 1)
  t.eq(call.params.LIGHT_COLOR_TARGET_RATE, 60000)
  t.ok(math.abs(call.params.LIGHT_COLOR_TARGET_X - 0.43658) < 0.0001)
  t.ok(math.abs(call.params.LIGHT_COLOR_TARGET_Y - 0.40417) < 0.0001)
  feed("CCT 9 102 1000 0\n")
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
  sim.exec("ApplyScene", { ROOM = "room", SCENE = "scene" })
  t.eq(wire(1), "S 2 room scene\n")
  sim.fire_var(101, 1001, "16")
  t.eq(wire(1), "L 3 101 16 - - -\n")
  sim.advance(350000)
  t.eq(#sim.sent, 0)
end)

t.test("Automation property and commands push changes without gating authenticated SETs", function()
  start({ ["Automation"] = "Off" })
  connect()
  t.eq(feed("PING\n"), "PONG off\n")
  sim.exec("Automation On")
  t.eq(sim.Properties["Automation"], "On")
  t.eq(wire(1), "A on\n")
  sim.exec("Automation Off")
  t.eq(wire(1), "A off\n")
  sim.call("OnPropertyChanged", "Automation")
  t.eq(wire(1), "")
  feed("WATCH 101\nSET 1 101 42 100\n")
  sim.advance(100)
  t.eq(wire(1), "OK 1\n")
  t.eq(#sim.sent, 1)
  sim.Properties["Automation"] = "On"
  sim.call("OnPropertyChanged", "Automation")
  t.eq(wire(1), "A on\n")
  t.eq(feed("PING\n"), "PONG on\n")
end)

t.test("authenticated takeover preserves WATCH, drops former work and a failed takeover leaves the brain", function()
  start()
  connect()
  feed("WATCH 101\nSET 1 101 25 100\n")
  t.eq(feed("AUTH wrong 1\n", 2), "ERR AUTH\n")
  t.eq(feed("PING\n", 1), "PONG off\n")
  connect(3)
  t.eq(sim.net.server_closed[2].handle, 1)
  disconnect(1)
  t.eq(feed("SNAP\n", 3), "L 2 101 12 - - -\nEND\n")
  sim.advance(100)
  t.eq(#sim.sent, 0)
  t.eq(feed("SET 2 101 26 100\n", 3), "")
  disconnect(3)
  sim.advance(600000)
  t.eq(#sim.sent, 0)
  t.eq(wire(3), "")
  t.eq(sim.Properties["Status"], "Disconnected | watched 1 | queued 0")
end)

t.test("disconnect clears a partial line and a token change drops queued authority", function()
  start()
  t.eq(feed(auth:sub(1, 5)), "")
  disconnect(1)
  connect(1)
  feed("WATCH 101\nSET 1 101 20 0\n")
  sim.Properties["Brain Token"] = "fixture-replacement"
  sim.call("OnPropertyChanged", "Brain Token")
  sim.advance(200)
  t.eq(#sim.sent, 0)
  t.eq(feed(auth), "ERR AUTH\n")
  t.eq(feed("AUTH fixture-replacement 1\n"), "OK 0.1.0 1767225600\n")
end)

t.test("a failed TCP handler and a failed device send leave the server usable", function()
  start()
  connect()
  feed("WATCH 101\n")
  fault("GetDeviceVariable", function(original, self, id, var)
    if id == 101 and var == 1001 then error("simulated variable read failure") end
    return original(self, id, var)
  end, function()
    t.eq(feed("SNAP\nPING\n"), "ERR\nPONG off\n")
    t.ok(sim.Properties["Last Error"]:find("TCP command failed", 1, true))
  end)
  fault("SendToDevice", function() error("simulated device send failure") end, function()
    feed("SET 1 101 22 100\n")
    sim.advance(100)
    t.eq(wire(1), "ERR 1 BUSY\n")
  end)
  t.eq(feed("SNAP\nSET 2 101 23 100\n"), "L 2 101 12 - - -\nEND\n")
  sim.advance(100)
  t.eq(wire(1), "OK 2\n")
  t.eq(#sim.sent, 1)
  t.eq(#sim.errors, 0)
end)

t.test("a listener failure rolls back WATCH and leaves the previous light usable", function()
  start()
  connect()
  feed("WATCH 101\n")
  fault("RegisterVariableListener", function(original, self, id, var)
    if id == 102 and var == 1202 then error("simulated listener failure") end
    return original(self, id, var)
  end, function()
    t.eq(feed("WATCH 102\n"), "ERR BUSY\n")
    t.eq(listenSet(), "101:1001")
  end)
  t.eq(feed("SNAP\n"), "L 2 101 12 - - -\nEND\n")
end)

t.test("port rebind and destroy close the server and prevent queued sends", function()
  start()
  connect()
  feed("WATCH 101\nSET 1 101 20 100\n")
  sim.Properties["Brain Port"] = 8733
  sim.call("OnPropertyChanged", "Brain Port")
  t.eq(sim.net.servers[8732], nil)
  t.eq(sim.net.servers[8733], "tcp")
  sim.advance(100)
  t.eq(#sim.sent, 0)
  connect(2)
  feed("SET 2 101 30 100\n", 2)
  sim.call("OnDriverDestroyed")
  sim.advance(600000)
  t.eq(next(sim.net.servers), nil)
  t.eq(#sim.listeners, 0)
  t.eq(#sim.timers, 0)
  t.eq(#sim.sent, 0)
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
  start(nil, 300000, persist)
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
      connect()
      t.eq(feed("PING\n"), "PONG off\n")
      sim.advance(0) -- Sweep the cancelled timers from the first load.
      t.eq(#sim.timers, 2)
      sim.advance(300000)
      t.ok(sim.dvars.HEARTBEAT ~= "")
      t.eq(#sim.errors, 0)
    end)
  end)
end)

t.test("Loki is opt-in and posts the previous driver's JSON shape and version beacon", function()
  start()
  sim.advance(15000)
  t.eq(#sim.http, 0)
  start({ ["Remote Log URL"] = "https://example.invalid/loki/api/v1/push" })
  sim.advance(15000)
  t.eq(#sim.http, 1)
  local post = sim.http[1]
  t.eq(post.method, "POST")
  t.eq(post.headers["Content-Type"], "application/json")
  t.ok(post.body:find('"stream":{"job":"control4","driver":"dls","version":"0.1.0"}', 1, true))
  t.ok(post.body:find('"values":[["1767225600000000000","dls loaded version 0.1.0 xml v', 1, true))
  t.eq(#sim.sent, 0)
end)

t.finish("dls-actuator-protocol")
