-- 1.17.15: robot light handling in presence rooms.
-- Verifies:
--   1. Robot-originated changes never set manual holds (overrideUntil/offHold/PR_HOLD) or log Last Manual Change.
--   2. People presence wins: robot level/off is discarded and presence level is restored.
--   3. Per-room presence.robotLight uses sensor-unit target (default 18 for EP1 602/1015) and modest level
--      (default 35, bounded by max_level); already-bright rooms stay dark; rooms without robotLight behave as before.
--   4. Human changes with no robot active still hold and log exactly as before.
-- Run: python tools/c4sim/run.py test dls_robot_light
local sim = require("c4sim")
local t = require("t")
local C4 = sim.C4

_G.DLS_TEST_SYNC = true

local DRV = "drivers/daylight-lighting-scheduler/Daylight_Lighting_Scheduler_driver.lua"
local XML = "drivers/daylight-lighting-scheduler/Daylight_Lighting_Scheduler_driver.xml"
local LIGHT_VAR = 1001
local LUX_DEV, LUX_VAR = 602, 1015
local SEC = 1000
local EPOCH = 1767225600
local TOK = "tok"

local function local_sec(h, m, s)
  return os.time({ year = 2026, month = 1, day = 1, hour = h, min = m, sec = s or 0 }) - EPOCH
end
local realdate = os.date
os.date = function(fmt, when)
  if when == nil then when = EPOCH + math.floor(sim.now_ms / 1000) end
  return realdate(fmt, when)
end

local replies = {}
C4.ServerSend = function(_, handle, data) replies[#replies + 1] = tostring(data) end
C4.ServerCloseClient = function(_, handle) end

local function ln(...) return table.concat({ ... }, " ") .. "\r\n" end
local function send(data)
  replies = {}
  sim.call("OnServerDataIn", 1, data, "192.0.2.5", 50000)
  return table.concat(replies)
end
local function snap(room, state, src)
  return ln("PRESENCE", "HOME", TOK) .. ln("HELLO", "1", "1", TOK) .. ln("OCC", room, state, src, TOK)
end

local function ramps_for(id)
  local out = {}
  for _, s in ipairs(sim.sent) do
    if s.id == id and s.cmd == "RAMP_TO_LEVEL" then out[#out + 1] = s.params.LEVEL end
  end
  return out
end
local function last_ramp(id)
  local list = ramps_for(id)
  return list[#list]
end
local function has_hold(room, id)
  local h = sim.persist and sim.persist.holds and sim.persist.holds[room]
  local e = h and h[tostring(id)]
  return e ~= nil and ((e.u or 0) > 0 or e.o == true)
end
local function state_of(key)
  local p = sim.persist and sim.persist.presence
  return p and p[key] and p[key].state
end
local function event_count(name)
  local n = 0
  for _, ev in ipairs(sim.events or {}) do
    if ev.id == name then n = n + 1 end
  end
  return n
end

local function laundry_json(extraRoom, extraPr)
  return '[{"name":"Laundry","key":"Laundry","on":"06:30","off":"23:00"' .. (extraRoom or "") ..
    ',"lights":[{"id":568,"kind":"lutron"}],"presence":{"graceSec":0,"arrival":false,"follow":true,' ..
    '"manualHold":"level","offDelaySec":60,"robotOffDelaySec":90,"fadeInSec":1,"fadeOutSec":30,' ..
    '"nightLevel":20,"sources":["robot","esp"],"levels":[{"at":"06:30","level":80},{"at":"21:00","level":20}]' ..
    (extraPr or "") .. '}}]'
end

local function start(roomsJson, opts)
  opts = opts or {}
  local props = {
    ["Enabled"] = "On",
    ["Update Interval (min)"] = "1",
    ["Ramp Time (sec)"] = "90",
    ["Override Hold (min)"] = "120",
    ["Cloud Cover Source"] = "None (assume clear)",
    ["Latitude"] = "40.8",
    ["Longitude"] = "-81.5",
    ["Presence"] = "Home",
    ["Presence Lighting"] = "On",
    ["Presence Port"] = "8730",
    ["Presence Token"] = TOK,
    ["Rooms JSON"] = roomsJson,
  }
  local ok = sim.load_driver(DRV, {
    xml = XML,
    properties = props,
    start_ms = (opts.at or local_sec(14, 0)) * SEC,
    before = function(s)
      s.set_var(568, LIGHT_VAR, tostring(opts.light or 0))
      if opts.lux ~= nil then s.set_var(LUX_DEV, LUX_VAR, tostring(opts.lux)) end
      if opts.extra then opts.extra(s) end
    end,
  })
  t.ok(ok, "load: " .. tostring(sim.errors[1]))
  send(snap(opts.room or "Laundry", opts.occ or "0", opts.src or "clear"))
  sim.sent = {}
  sim.events = {}
  return ok
end

t.test("R1: empty dark room robot request lifts to modest default 35%, no hold or manual log, stays steady, robot off clears", function()
  local rooms = laundry_json("", ',"robotLight":{"dev":602,"var":1015}')
  start(rooms, { lux = 0.7 })

  -- Robot enters dark Laundry: lights to modest 35% (not human 80%)
  send(ln("OCC", "Laundry", "1", "robot", TOK))
  t.eq(last_ramp(568), 35, "dark room lifted to modest default 35%")
  t.ok(not has_hold("Laundry", 568), "no manual hold from robot entry")
  t.eq(sim.Properties["Last Manual Change"], "", "no Last Manual Change")

  -- Light reaches 35% and sensor climbs above 18 due to own lamp; Update must not oscillate off
  sim.advance(2 * SEC)
  sim.fire_var(568, LIGHT_VAR, "35")
  sim.set_var(LUX_DEV, LUX_VAR, "20")
  sim.sent = {}
  sim.advance(65 * SEC)
  t.eq(#ramps_for(568), 0, "no oscillation off on Update after robot lit the room")

  -- External Roborock programming sends 30 (and an out-of-band 50): no hold, no manual log, capped back to 35
  sim.fire_var(568, LIGHT_VAR, "50")
  t.eq(last_ramp(568), 35, "oversized robot request pulled back to modest level 35%")
  t.ok(not has_hold("Laundry", 568), "no manual hold after external robot level")
  t.eq(sim.Properties["Last Manual Change"], "", "robot change not logged as Last Manual Change")
  t.eq(event_count("Lighting Held"), 0, "no Lighting Held event")

  -- Robot leaves (OCC 0 dock) and Roborock programming sends OFF (0): clean vacancy, no manual log
  sim.advance(15 * SEC)
  sim.fire_var(568, LIGHT_VAR, "35")
  send(ln("OCC", "Laundry", "0", "dock", TOK))
  sim.advance(2 * SEC)
  sim.fire_var(568, LIGHT_VAR, "0")
  t.eq(state_of("Laundry"), "VACANT", "robot off after dock returns room to VACANT")
  t.ok(not has_hold("Laundry", 568), "no hold after robot off")
  t.eq(sim.Properties["Last Manual Change"], "", "robot off not logged as Last Manual Change")
end)

t.test("R2: empty dark room robot level is bounded by room max_level", function()
  local rooms = laundry_json(',"max_level":25', ',"robotLight":{"dev":602,"var":1015}')
  start(rooms, { lux = 2.0 })

  send(ln("OCC", "Laundry", "1", "robot", TOK))
  t.eq(last_ramp(568), 25, "robot level bounded by room max_level (25)")
  sim.advance(15 * SEC)
  sim.sent = {}

  -- Roborock sends 35 (> max_level 25): clamped back to 25, no hold, no manual log
  sim.fire_var(568, LIGHT_VAR, "35")
  t.eq(last_ramp(568), 25, "robot 35 clamped to room max_level 25")
  t.ok(not has_hold("Laundry", 568), "no manual hold")
  t.eq(sim.Properties["Last Manual Change"], "", "no Last Manual Change")
end)

t.test("R3: already-bright room (>= target) is not lit and robot turn-on is suppressed", function()
  local rooms = laundry_json("", ',"robotLight":{"dev":602,"var":1015}')
  -- Exact boundary: EP1 18 == default target 18
  start(rooms, { lux = 18 })

  send(ln("OCC", "Laundry", "1", "robot", TOK))
  t.eq(#ramps_for(568), 0, "no ramp at exact target boundary (18 >= 18)")

  -- External Roborock programming sends 30 while bright: turned right back off, no hold, no manual log
  sim.fire_var(568, LIGHT_VAR, "30")
  t.eq(last_ramp(568), 0, "robot turn-on 30 suppressed back to 0 when already bright")
  t.ok(not has_hold("Laundry", 568), "no manual hold when bright")
  t.eq(sim.Properties["Last Manual Change"], "", "suppressed robot turn-on not logged as manual")
  t.eq(event_count("Lighting Held"), 0, "no Lighting Held event")

  -- Also above target (26.4 = ~57 real lux)
  start(rooms, { lux = 26.4 })
  send(ln("OCC", "Laundry", "1", "robot", TOK))
  t.eq(#ramps_for(568), 0, "no ramp when lux 26.4 > 18")
  sim.fire_var(568, LIGHT_VAR, "35")
  t.eq(last_ramp(568), 0, "robot 35 suppressed to 0 when lux 26.4 > 18")
  t.eq(sim.Properties["Last Manual Change"], "", "no manual log")
end)

t.test("R4: presence-lit room (people active) discards robot 30/35/0 and restores presence level", function()
  local rooms = laundry_json("", ',"robotLight":{"dev":602,"var":1015}')
  start(rooms, { lux = 1.0 })

  -- Person enters Laundry: presence lights to 80%
  send(ln("OCC", "Laundry", "1", "esp", TOK))
  t.eq(last_ramp(568), 80, "person entry lights Laundry to 80%")
  sim.advance(15 * SEC)
  sim.fire_var(568, LIGHT_VAR, "80")
  sim.sent = {}

  -- Robot joins room and Roborock programming sends 30
  send(ln("OCC", "Laundry", "1", "robot,esp", TOK))
  t.eq(#ramps_for(568), 0, "robot joining occupied room does not dim lights")
  sim.fire_var(568, LIGHT_VAR, "30")
  t.eq(last_ramp(568), 80, "robot 30 discarded and presence 80% restored")
  t.ok(not has_hold("Laundry", 568), "no manual hold created")
  t.eq(sim.Properties["Last Manual Change"], "", "not logged as Last Manual Change")

  -- Past ignore window, Roborock sends 35 -> still restored to 80%
  sim.advance(15 * SEC)
  sim.fire_var(568, LIGHT_VAR, "80")
  sim.sent = {}
  sim.fire_var(568, LIGHT_VAR, "35")
  t.eq(last_ramp(568), 80, "robot 35 discarded and presence 80% restored")
  t.eq(sim.Properties["Last Manual Change"], "", "not logged as Last Manual Change")

  -- Robot leaves and sends OFF (0) while person is still present -> restored to 80%, no offHold/PR_HOLD
  sim.advance(15 * SEC)
  sim.fire_var(568, LIGHT_VAR, "80")
  sim.sent = {}
  sim.fire_var(568, LIGHT_VAR, "0")
  t.eq(last_ramp(568), 80, "robot OFF discarded while person present, 80% restored")
  t.eq(state_of("Laundry"), "OCCUPIED", "stays OCCUPIED (no HOLD)")
  t.ok(not has_hold("Laundry", 568), "no offHold/overrideUntil")
  t.eq(sim.Properties["Last Manual Change"], "", "robot OFF not logged as manual")
end)

t.test("R4b: non-level-only presence room with people active discards robot off without entering HOLD", function()
  local rooms = '[{"name":"Kitchen","key":"Kitchen","min_level":60,"max_level":60,' ..
    '"presence":{"graceSec":0,"arrival":false,"follow":true,"offDelaySec":180,"robotOffDelaySec":90,' ..
    '"fadeInSec":2,"fadeOutSec":30,"nightLevel":20,"sources":["esp","robot"]},' ..
    '"lights":[{"id":568,"kind":"lutron"}]}]'
  start(rooms, { room = "Kitchen" })

  send(ln("OCC", "Kitchen", "1", "esp", TOK))
  t.eq(last_ramp(568), 60, "Kitchen lit to 60%")
  sim.advance(15 * SEC)
  sim.fire_var(568, LIGHT_VAR, "60")
  sim.sent = {}

  send(ln("OCC", "Kitchen", "1", "esp,robot", TOK))
  sim.fire_var(568, LIGHT_VAR, "0")
  t.eq(last_ramp(568), 60, "robot OFF in non-level-only room restored to 60%")
  t.eq(state_of("Kitchen"), "OCCUPIED", "no HOLD state")
  t.ok(not has_hold("Kitchen", 568), "no offHold")
  t.eq(event_count("Lighting Held"), 0, "no Lighting Held event")
  t.eq(sim.Properties["Last Manual Change"], "", "no Last Manual Change")
end)

t.test("R5: person joining a robot-only room promotes from robot level (or dark) to presence level", function()
  local rooms = laundry_json("", ',"robotLight":{"dev":602,"var":1015}')
  start(rooms, { lux = 25 })

  -- Bright room: robot leaves light off
  send(ln("OCC", "Laundry", "1", "robot", TOK))
  t.eq(#ramps_for(568), 0, "bright room stays off for robot")

  -- Person walks in while robot is still there: promotes to human 80%
  send(ln("OCC", "Laundry", "1", "robot,esp", TOK))
  t.eq(last_ramp(568), 80, "person joining robot-only room lights Laundry to 80%")
end)

t.test("R6: room without robotLight config keeps existing robot occupancy level while still avoiding manual holds", function()
  local rooms = laundry_json("", "")
  start(rooms, { lux = 25 })

  -- Without robotLight, OCC 1 robot uses normal room level (80%) even when bright
  send(ln("OCC", "Laundry", "1", "robot", TOK))
  t.eq(last_ramp(568), 80, "room without robotLight behaves as before on OCC 1 robot")
  sim.advance(15 * SEC)
  sim.fire_var(568, LIGHT_VAR, "80")

  -- Robot level change still does not create a manual hold or log Last Manual Change
  sim.fire_var(568, LIGHT_VAR, "30")
  t.ok(not has_hold("Laundry", 568), "no manual hold from robot even without robotLight")
  t.eq(sim.Properties["Last Manual Change"], "", "no Last Manual Change from robot")
end)

t.test("R7: human change with no robot active still holds and logs exactly as today", function()
  -- Level-only room (Laundry with robotLight configured), person only (no robot)
  local rooms = laundry_json("", ',"robotLight":{"dev":602,"var":1015}')
  start(rooms, { lux = 1.0 })

  send(ln("OCC", "Laundry", "1", "esp", TOK))
  t.eq(last_ramp(568), 80, "person lights Laundry to 80%")
  sim.advance(15 * SEC)
  sim.fire_var(568, LIGHT_VAR, "80")
  sim.sent = {}

  -- Human dims to 45% with no robot active: MUST hold and log Last Manual Change
  sim.fire_var(568, LIGHT_VAR, "45")
  t.ok(has_hold("Laundry", 568), "human dim sets manual hold")
  t.ok(string.find(tostring(sim.Properties["Last Manual Change"]), "Laundry 568: 45%", 1, true) ~= nil,
    "human dim logged in Last Manual Change")
  sim.advance(65 * SEC)
  t.eq(#ramps_for(568), 0, "held human level is not overwritten by Update")

  -- Non-level-only room with no robot active: human dim sets hold + Lighting Held; human off enters HOLD
  local kitchen = '[{"name":"Kitchen","key":"Kitchen","min_level":60,"max_level":60,' ..
    '"presence":{"graceSec":0,"arrival":false,"follow":true,"offDelaySec":180,"robotOffDelaySec":90,' ..
    '"fadeInSec":2,"fadeOutSec":30,"nightLevel":20,"sources":["esp","robot"],"robotLight":{"dev":602,"var":1015}},' ..
    '"lights":[{"id":568,"kind":"lutron"}]}]'
  start(kitchen, { room = "Kitchen", lux = 1.0 })
  send(ln("OCC", "Kitchen", "1", "esp", TOK))
  sim.advance(15 * SEC)
  sim.fire_var(568, LIGHT_VAR, "60")
  sim.sent = {}
  sim.events = {}

  sim.fire_var(568, LIGHT_VAR, "40")
  t.ok(has_hold("Kitchen", 568), "human dim in standard room sets hold")
  t.eq(event_count("Lighting Held"), 1, "Lighting Held fired for human dim")
  t.ok(string.find(tostring(sim.Properties["Last Manual Change"]), "Kitchen 568: 40%", 1, true) ~= nil,
    "human dim logged in standard room")

  sim.fire_var(568, LIGHT_VAR, "0")
  t.eq(state_of("Kitchen"), "HOLD", "human off in standard room enters HOLD")
end)

t.test("R8: robotLight true inherits room.lux dev/var; invalid fields warn and fall back", function()
  local rooms = '[{"name":"Den","key":"Den","on":"06:30","off":"23:00","min_level":50,"max_level":50,' ..
    '"lux":{"dev":602,"var":1015,"target":10},' ..
    '"presence":{"graceSec":0,"arrival":false,"follow":true,"offDelaySec":60,"robotOffDelaySec":90,' ..
    '"fadeInSec":1,"fadeOutSec":30,"sources":["esp","robot"],"robotLight":true},' ..
    '"lights":[{"id":568,"kind":"lutron"}]}]'
  start(rooms, { room = "Den", lux = 20 })
  send(ln("OCC", "Den", "1", "robot", TOK))
  t.eq(#ramps_for(568), 0, "robotLight true inherits room.lux 602/1015 and skips when 20 >= 18")

  local bad = laundry_json("", ',"robotLight":{"dev":602,"var":1015,"target":-5,"level":200}')
  start(bad, { lux = 1.0 })
  sim.advance(16 * SEC)
  t.ok(string.find(tostring(sim.Properties["Status"]), "robotLight.target", 1, true) ~= nil, "warns on bad target")
  t.ok(string.find(tostring(sim.Properties["Status"]), "robotLight.level", 1, true) ~= nil, "warns on bad level")
  send(ln("OCC", "Laundry", "1", "robot", TOK))
  t.eq(last_ramp(568), 35, "falls back to default modest level 35")
end)

t.finish("dls-robot-light")
