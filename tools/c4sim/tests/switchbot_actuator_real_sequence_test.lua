-- J38. A c4sim Director routes commands and proxy notifications between two real drivers.
local sim = require("c4sim")
local child = assert(loadfile("tools/c4sim/c4sim.lua"))()
local t = require("t")

local actuatorLua = "drivers/dls-actuator/driver.lua"
local curtainLua = "drivers/switchbot-curtain/SwitchBot_Curtain_driver.lua"
local curtainId, pairId, cloudId, binding = 101, 102, 10, 5001
local proxyLevel, fullyClosed = 1004, 1001
local token = "fixture-token"
local fixture = "tools/dls-brain/tests/judge_night/fixtures/switchbot-actuator-trace.csv.fixture"
local rawDeviceSend = sim.C4.SendToDevice

local function receive(text)
  t.ok(sim.call("OnServerDataIn", 1, text .. "\n", "192.0.2.1", 50000))
end

local function fromFixture(scenario)
  local rows = {}
  for line in io.lines(fixture) do
    local name, stamp, level = line:match("^([^,]+),(%d+),([^,]+)$")
    if name == scenario then rows[#rows + 1] = stamp .. ":" .. level end
  end
  t.ok(#rows > 0, "missing trace for " .. scenario)
  return table.concat(rows, ",")
end

local function start(scenario, initial, opts)
  opts = opts or {}
  local window = opts.paired and pairId or curtainId
  local motors = { ["SB-TEST-M"] = {position = initial} }
  if opts.paired then motors["SB-TEST-S"] = {position = initial} end
  local raw, sends, polls = {}, {}, {}
  local started

  t.ok(sim.load_driver(actuatorLua, {
    properties = { Automation = "On", ["Curtain Automation"] = "On", ["Brain Token"] = token },
    before = function(s)
      -- The mock blind proxy exposes every slot even when the actuator does not watch it.
      for variable = 1000, 1009 do s.set_var(window, variable, "False") end
      s.set_var(window, proxyLevel, tostring(initial))
      s.set_var(window, 1005, tostring(initial))
    end,
  }), tostring(sim.errors[1]))

  local function callChild(name, ...)
    child.now_ms = sim.now_ms
    return child.call(name, ...)
  end

  local function updateLevel(level)
    raw[#raw + 1] = {time = sim.now_ms, level = level}
    sim.fire_var(window, proxyLevel, tostring(level))
  end

  local function cloudPoll(ids)
    if started then polls[#polls + 1] = sim.now_ms - started end
    sim.C4:SetTimer(2000, function()
      for id in ids:gmatch("[^,]+") do
        local m = motors[id]
        callChild("ExecuteCommand", "SB_STATUS", {
          DEVICE_ID = id, POSITION = tostring(m.position), MOVING = tostring(m.moving == true), BATTERY = "100",
        })
      end
    end)
  end

  -- Both drivers share the actuator clock and event queue. DriverWorks device delivery
  -- happens after SendToDevice returns, so the actuator can publish its OK first.
  function sim.C4:SendToDevice(id, cmd, params)
    rawDeviceSend(self, id, cmd, params)
    if id == window then
      self:SetTimer(0, function() callChild("ExecuteCommand", cmd, params) end)
    end
  end
  function child.C4:SetTimer(ms, callback, repeating)
    return sim.C4:SetTimer(ms, function()
      child.now_ms = sim.now_ms
      callback()
    end, repeating)
  end
  function child.C4:SendToProxy(id, cmd, params)
    if id == binding and cmd == "STOPPED" then updateLevel(params.LEVEL) end
  end
  function child.C4:SendToDevice(id, cmd, params)
    if id ~= cloudId then return end
    if cmd == "SB_POLL" then
      cloudPoll(params.IDS)
    elseif cmd == "SB_COMMAND" then
      sends[#sends + 1] = { time = sim.now_ms - started, command = params.COMMAND, parameter = params.PARAMETER }
      if opts.travel then
        local motor = motors["SB-TEST-M"]
        motor.moving = true
        sim.C4:SetTimer(opts.travel.ms, function()
          motor.position = opts.travel.endLevel
          motor.moving = opts.travel.stillMoving
        end)
      end
    end
  end
  t.ok(child.load_driver(curtainLua, {
    deviceId = window,
    properties = { Device = "SB-TEST-M", ["Second Device"] = opts.paired and "SB-TEST-S" or "None" },
    before = function(s) s.bind(window, 1, cloudId) end,
  }), tostring(child.errors[1]))

  sim.advance(5000) -- Drain the child's startup status and proxy setup.
  raw = {}
  receive("AUTH " .. token .. " 1")
  local base = #sim.net.server_sent
  receive("CWATCH " .. window)
  t.ok(sim.net.server_sent[base + 1].data:match("^OK\n"), "actuator refused CWATCH")
  base = #sim.net.server_sent
  -- Keep the real actuator session open through the long status chase and cloud poll.
  sim.C4:SetTimer(10000, function() receive("PING") end, true)
  started = sim.now_ms

  local function trace()
    t.eq(#sim.errors, 0, tostring(sim.errors[1]))
    t.eq(#child.errors, 0, tostring(child.errors[1]))
    local physical, wire, bits = {}, {}, {}
    for _, row in ipairs(raw) do
      local level = row.level
      -- Two known raw forms differ from the v4.4 wire representation.
      if level == 0.5 then level = 1 elseif level == -1 then level = "-" end
      physical[#physical + 1] = (row.time - started) .. ":" .. level
    end
    for i = base + 1, #sim.net.server_sent do
      local entry = sim.net.server_sent[i]
      for line in entry.data:gmatch("[^\n]+") do
        local seq, id, level = line:match("^CL (%d+) (%d+) (%S+)$")
        if seq then
          t.eq(tonumber(id), window, "CL for wrong proxy")
          wire[#wire + 1] = (entry.t - started) .. ":" .. level
        end
        if seq or line:match("^OK %d+$") then bits[#bits + 1] = line end
      end
    end
    local expected = fromFixture(scenario)
    t.eq(table.concat(physical, ","), expected, "real SwitchBot STOPPED sequence")
    if opts.command then t.eq(bits[1], "OK 7", "send receipt must precede feedback") end
    t.eq(table.concat(wire, ","), expected, "actuator CL sequence from 1004")
  end

  return {
    command = function(cmd) receive("CUR 7 " .. window .. " " .. cmd); sim.advance(0) end,
    navigator = function(cmd) callChild("ReceivedFromProxy", binding, cmd, {}) end,
    cloudPoll = cloudPoll,
    motors = motors,
    sends = sends,
    polls = polls,
    updateLevel = updateLevel,
    raw = raw,
    trace = trace,
  }
end

t.test("J38 CUR 25 reports the target now and the traveled level later", function()
  local rig = start("set_position", 100, {command = true, travel = { ms = 31000, endLevel = 26 }})
  rig.command("25")
  sim.advance(40000)
  t.eq(#rig.sends, 1)
  t.eq(rig.sends[1].time, 800, "cloud send debounce")
  t.eq(rig.sends[1].command, "setPosition")
  t.eq(rig.sends[1].parameter, "0,ff,25")
  t.eq(rig.polls[1], 6800, "first follow-up poll")
  rig.trace()
end)

for _, move in ipairs({
  { scenario = "failed_open", initial = 0, command = "OPEN" },
  { scenario = "failed_set_position", initial = 100, command = "25" },
}) do
  t.test("J38 " .. move.scenario .. " republishes the unmoved end after the hold", function()
    local rig = start(move.scenario, move.initial, {command = true})
    rig.command(move.command)
    sim.advance(40000)
    t.eq(#rig.sends, 1)
    t.eq(rig.motors["SB-TEST-M"].position, move.initial, "motor did not carry out the command")
    rig.trace()
  end)
end

t.test("J38 slow CLOSE reports its end on the last follow-up even while moving", function()
  local rig = start("slow_close", 100, {command = true, travel = { ms = 187000, endLevel = 0, stillMoving = true }})
  rig.command("CLOSE")
  sim.advance(200000)
  t.eq(#rig.sends, 1)
  t.eq(#rig.polls, 31, "one first poll and 30 subsequent polls")
  t.eq(rig.motors["SB-TEST-M"].position, 0)
  rig.trace()
end)

t.test("J38 a hand pull is reported by the next periodic cloud poll", function()
  local rig = start("hand_pull", 100)
  sim.advance(240000)
  rig.motors["SB-TEST-M"].position = 0
  sim.advance(60000)
  t.eq(#rig.raw, 0, "the unpolled hand pull must remain unknown to the proxy")
  rig.cloudPoll("SB-TEST-M")
  sim.advance(2000)
  t.eq(#rig.sends, 0, "a hand pull issued a command")
  rig.trace()
end)

for _, move in ipairs({
  { scenario = "navigator_up", initial = 0, command = "UP" },
  { scenario = "navigator_down", initial = 100, command = "DOWN" },
}) do
  t.test("J38 " .. move.scenario .. " reports before the motor can move", function()
    local rig = start(move.scenario, move.initial)
    rig.navigator(move.command)
    t.eq(rig.motors["SB-TEST-M"].position, move.initial, "motor has not moved")
    t.eq(#rig.sends, 0, "the proxy reports before the debounced cloud command")
    rig.trace()
  end)
end

t.test("J38 two motors at 0 and 1 report an average rounded half up", function()
  local rig = start("paired_rounding", 0, {paired = true})
  rig.motors["SB-TEST-S"].position = 1
  rig.cloudPoll("SB-TEST-M,SB-TEST-S")
  sim.advance(2000)
  t.eq(rig.raw[#rig.raw].level, 0.5, "the pair sends a fractional level to the proxy")
  rig.trace()
end)

t.test("J38 the Level and Fully Closed variables produce different wire behavior", function()
  local rig = start("unknown", 25)
  local before = #sim.net.server_sent
  sim.fire_var(curtainId, fullyClosed, "True")
  local afterFlag = #sim.net.server_sent
  rig.updateLevel(-1)
  rig.trace()
  t.eq(afterFlag, before, "a Fully Closed change sent a report before the proxy level changed")
end)

t.finish("switchbot_actuator_real_sequence")
