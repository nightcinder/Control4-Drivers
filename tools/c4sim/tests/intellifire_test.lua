local sim = require("c4sim")
local t   = require("t")
local C4  = sim.C4

-- Permanent spy: counts every C4:SetVariable call per name; cleared per test.
local spy = { sets = {} }
local origSet = C4.SetVariable
C4.SetVariable = function(self, n, v)
  spy.sets[n] = (spy.sets[n] or 0) + 1
  return origSet(self, n, v)
end
local function clear() spy.sets = {} end
local function sets(n) return spy.sets[n] or 0 end

local IF_LUA = "drivers/intellifire/IntelliFire_driver.lua"
local IF_XML = "drivers/intellifire/IntelliFire_driver.xml"

local API_KEY = "0123456789abcdef0123456789abcdef"
local CHALLENGE = "aabbccddeeff00112233445566778899"

local function load_if()
  local ok = sim.load_driver(IF_LUA, {
    xml = IF_XML,
    deviceId = 100,
    properties = {
      ["Driver Version"] = "",
      ["Fireplace IP Address"] = "192.0.2.30",
      ["API User ID"] = "user1",
      ["API Key"] = API_KEY,
      ["Poll Interval (seconds)"] = "20",
      ["Log Mode"] = "Off",
    },
    before = function(s)
      s.queue_http("/poll", '{"power":0,"pilot":1,"height":2}', 200)
    end,
  })
  t.ok(ok, "intellifire loaded: " .. tostring(sim.errors[1]))
  t.eq(#sim.errors, 0, "intellifire init had no errors")
end

t.test("intellifire: poll state, FireEventByID transitions, and page hello", function()
  load_if()
  t.eq(sim._store["Driver Version"], sim.prop_types["Driver Version"].default, "Driver Version matches XML")

  -- Pump initial poll queued during OnDriverLateInit.
  sim.advance(0)
  t.eq(#sim.events, 0, "initial poll does not fire power events")

  -- Advance past 10s poll cooldown, then poll with power=1, height=3 (Flame4).
  sim.advance(10000)
  sim.queue_http("/poll", '{"power":1,"pilot":1,"height":3}', 200)
  sim.exec("UI_REFRESH", {})
  sim.advance(0)

  t.eq(#sim.events, 1, "power 0->1 fires EVT_FIRE_ON (1)")
  t.eq(sim.events[1].id, 1, "event id is 1")
  local ic = sim.last_sent("ICON_CHANGED")
  t.ok(ic ~= nil and ic.params.icon == "Flame4", "tile icon updated to Flame4")

  -- Page build checks.
  sim.exec("UI_HELLO_5", {})
  t.eq(sim._store["Web Page Status"], "Page build 5 OK", "build 5 OK")
  sim.exec("UI_HELLO_1", {})
  t.ok(string.find(sim._store["Web Page Status"] or "", "PAGE IS STALE", 1, true) ~= nil, "stale page flagged")

  -- Next poll transitions power 1->0 and fires EVT_FIRE_OFF (2).
  sim.events = {}
  sim.advance(10000)
  sim.queue_http("/poll", '{"power":0,"pilot":0,"height":0}', 200)
  sim.exec("UI_REFRESH", {})
  sim.advance(0)
  t.eq(#sim.events, 1, "power 1->0 fires EVT_FIRE_OFF (2)")
  t.eq(sim.events[1].id, 2, "event id is 2")
end)

t.test("intellifire: double-SHA256 challenge signing and debounced flame height", function()
  load_if()
  sim.advance(0)
  sim.advance(10000)
  sim.queue_http("/poll", '{"power":1,"pilot":1,"height":1}', 200)
  sim.exec("UI_REFRESH", {})
  sim.advance(0)

  -- Rapid taps on UI_FLAME_2 then UI_FLAME_5 collapse into one flame_height=4 after 700ms.
  sim.http = {}
  sim.queue_http("/get_challenge", CHALLENGE, 200)
  sim.queue_http("/post", "OK", 200)
  sim.exec("UI_FLAME_2", {})
  sim.exec("UI_FLAME_5", {})
  t.eq(#sim.http, 0, "debounced flame command not sent before 700ms")

  -- Advance 700ms so OnFlameDebounceTimer fires via _G[handlerName], then pump /get_challenge and /post.
  sim.advance(700)
  sim.advance(0)

  t.eq(#sim.http, 2, "challenge GET followed by signed POST")
  t.eq(sim.http[1].method, "GET", "step 1 is GET /get_challenge")
  t.eq(sim.http[2].method, "POST", "step 2 is POST /post")

  local expectedSig = sim.env.ComputeCommandSigning(CHALLENGE, API_KEY, "flame_height", 4)
  local expectedBody = "command=flame_height&value=4&user=user1&response=" .. expectedSig
  t.eq(sim.http[2].body, expectedBody, "POST body matches nested SHA-256 signature")
end)

t.test("intellifire: identical polls write UI_STATE once; a changed poll writes again", function()
  load_if()
  sim.advance(0)                      -- first poll sets the baseline
  local first = sim.dvars["UI_STATE"] or ""
  t.ok(string.find(first, '"seq":', 1, true) ~= nil, "baseline snapshot has seq: " .. first)
  clear()

  sim.queue_http("/poll", '{"power":0,"pilot":1,"height":2}', 200)
  sim.advance(20000)                  -- next regular poll, same content
  t.eq(sets("UI_STATE"), 0, "identical poll writes no UI_STATE")
  t.eq(sim.dvars["UI_STATE"], first, "UI_STATE text unchanged")

  sim.queue_http("/poll", '{"power":1,"pilot":1,"height":3}', 200)
  sim.advance(20000)                  -- changed content
  t.eq(sets("UI_STATE"), 1, "changed poll writes UI_STATE once")
  local changed = sim.dvars["UI_STATE"] or ""
  t.ok(string.find(changed, '"power":1', 1, true) ~= nil, "new content published: " .. changed)
end)

t.test("intellifire: 8 misses at 10 s spacing stay online; 200 s without success goes offline", function()
  load_if()
  sim.advance(0)                      -- first successful poll sets online true
  local first = sim.dvars["UI_STATE"] or ""
  t.ok(string.find(first, '"online":true', 1, true) ~= nil, "online true after first poll: " .. first)
  clear()

  -- Supply plenty of dropped answers (empty reply, the shape curl 52 sees from this module)
  -- and drive a poll-timer tick every 10 s - twice the real 20 s cadence. The rule is elapsed
  -- time, so the faster spacing must not shorten the window.
  for i = 1, 80 do sim.queue_http("/poll", nil, 0, nil, "empty reply", 52) end
  for i = 1, 8 do
    sim.env.OnPollTimer(nil)
    sim.advance(10000)
  end
  t.eq(sets("UI_STATE"), 0, "8 misses over 80 s write no UI_STATE")
  t.ok(string.find(sim.dvars["UI_STATE"] or "", '"online":true', 1, true) ~= nil,
       "online stays true after 8 misses at 10 s spacing")

  -- Keep failing until 200 s have passed since the last success: offline at the 180 s mark, once.
  for i = 1, 12 do
    sim.env.OnPollTimer(nil)
    sim.advance(10000)
  end
  t.eq(sets("UI_STATE"), 1, "200 s without success writes UI_STATE once")
  local off = sim.dvars["UI_STATE"] or ""
  t.ok(string.find(off, '"online":false', 1, true) ~= nil, "online false after 200 s: " .. off)

  -- The first successful poll after the run publishes online true again, once. Drop any
  -- failures still queued: each queued reply is keyed only by URL, so a leftover failure
  -- would answer the recovery poll.
  clear()
  sim._http_queue = {}
  sim.queue_http("/poll", '{"power":0,"pilot":1,"height":2}', 200)
  sim.advance(20000)
  t.eq(sets("UI_STATE"), 1, "success after offline writes UI_STATE once")
  local back = sim.dvars["UI_STATE"] or ""
  t.ok(string.find(back, '"online":true', 1, true) ~= nil, "online true after recovery: " .. back)
end)

t.test("intellifire: misses count does not decide online; elapsed time does", function()
  load_if()
  sim.advance(0)                      -- first poll succeeds, online true
  clear()
  -- More than the old five-miss count arrives by 160 s at the real 20 s cadence, but the
  -- 180 s window has not run out yet: online must still be true (217 went offline at 100 s).
  for i = 1, 80 do sim.queue_http("/poll", nil, 0, nil, "empty reply", 52) end
  sim.advance(60000)                  -- t=60
  sim.advance(60000)                  -- t=120
  sim.advance(40000)                  -- t=160
  t.eq(sets("UI_STATE"), 0, "160 s of misses write no UI_STATE")
  t.ok(string.find(sim.dvars["UI_STATE"] or "", '"online":true', 1, true) ~= nil,
       "online true at 160 s despite more than five misses")

  sim.advance(40000)                  -- t=200, past the 180 s window
  t.eq(sets("UI_STATE"), 1, "offline written once past the window")
  t.ok(string.find(sim.dvars["UI_STATE"] or "", '"online":false', 1, true) ~= nil,
       "online false past the window")
end)

t.test("intellifire: a poller that produces no results still reports offline", function()
  load_if()
  sim.advance(0)                      -- first poll succeeds, online true
  clear()
  -- A poll request that never answers: no success and no failure result. The timer tick must
  -- still compare the clock, so the tile goes offline on elapsed time alone.
  sim.queue_http("/poll", nil, 0, nil, "__HANG__")
  sim.advance(200000)
  t.eq(sets("UI_STATE"), 1, "stuck poller writes UI_STATE once")
  t.ok(string.find(sim.dvars["UI_STATE"] or "", '"online":false', 1, true) ~= nil,
       "online false when the poller is stuck")
end)

-- ---------- v220: lighting state, level while off, off timer ----------
local function ui() return sim.dvars["UI_STATE"] or "" end
local function has(s) return string.find(ui(), s, 1, true) ~= nil end
local function posts()
  local out = {}
  for _, h in ipairs(sim.http) do
    if h.method == "POST" then out[#out + 1] = string.match(h.body or "", "^(command=[%w_]+&value=%-?%d+)") end
  end
  return out
end
local function answer_commands(n)
  for i = 1, n do
    sim.queue_http("/get_challenge", CHALLENGE, 200)
    sim.queue_http("/post", "OK", 200)
  end
end
-- Load, settle the first poll, then take one ON poll.
local function load_on(body)
  load_if()
  sim.advance(0)
  sim.queue_http("/poll", body or '{"power":1,"pilot":1,"height":2,"timer":0,"timeremaining":0}', 200)
  sim.advance(20000)
  sim.http = {}
end

t.test("intellifire: page shows igniting until a poll confirms power on", function()
  load_if()
  sim.advance(0)
  t.ok(has('"igniting":0'), "not igniting at rest: " .. ui())
  answer_commands(1)
  sim.queue_http("/poll", '{"power":0,"pilot":1,"height":2}', 200)   -- hardware still lighting
  sim.exec("UI_POWER_ON", {})
  t.ok(has('"power":1') and has('"igniting":1'), "igniting as soon as On is tapped: " .. ui())
  sim.advance(15000)
  t.ok(has('"igniting":1'), "a poll that still reads power 0 keeps igniting: " .. ui())
  sim.queue_http("/poll", '{"power":1,"pilot":1,"height":2}', 200)
  sim.advance(20000)
  t.ok(has('"power":1') and has('"igniting":0'), "confirmed poll clears igniting: " .. ui())
end)

t.test("intellifire: igniting clears on Off, on Pilot, and when ignition never confirms", function()
  for _, cmd in ipairs({ "UI_POWER_OFF", "UI_SET_PILOT" }) do
    load_if()
    sim.advance(0)
    sim.exec("UI_POWER_ON", {})
    sim.exec(cmd, {})
    t.ok(has('"power":0') and has('"igniting":0'), cmd .. " clears igniting: " .. ui())
  end
  load_if()
  sim.advance(0)
  answer_commands(1)
  for i = 1, 60 do sim.queue_http("/poll", '{"power":0,"pilot":1,"height":2}', 200) end
  sim.exec("UI_POWER_ON", {})
  sim.advance(300000)
  t.ok(has('"power":0') and has('"igniting":0'), "gives up and shows the real state: " .. ui())
end)

t.test("intellifire: On sent while already lit does not show igniting", function()
  load_on()
  sim.exec("Fireplace On", {})
  t.ok(has('"power":1') and has('"igniting":0'), "stays On: " .. ui())
end)

t.test("intellifire: a level picked while off sends nothing and is used by the next On", function()
  load_if()
  sim.advance(0)
  sim.advance(20000)
  sim.http = {}
  sim.exec("UI_FLAME_5", {})
  t.ok(has('"power":0') and has('"level":5'), "level 5 shown while off: " .. ui())
  sim.advance(2000)
  t.eq(#posts(), 0, "no command goes to the fireplace")

  sim.queue_http("/poll", '{"power":0,"pilot":1,"height":2}', 200)
  sim.advance(20000)
  t.ok(has('"level":5'), "an off poll does not overwrite the picked level: " .. ui())

  sim.http = {}
  answer_commands(2)
  sim.queue_http("/poll", '{"power":1,"pilot":1,"height":2}', 200)
  sim.exec("UI_POWER_ON", {})
  sim.advance(30000)
  local p = posts()
  t.eq(p[1], "command=power&value=1", "power goes first")
  t.eq(p[2], "command=flame_height&value=4", "then the picked level")
end)

t.test("intellifire: a level picked on pilot sends nothing", function()
  load_if()
  sim.advance(0)
  sim.http = {}
  t.ok(has('"pilot":1'), "pilot lit")
  sim.exec("UI_FLAME_4", {})
  sim.advance(2000)
  t.eq(#posts(), 0, "no command")
  t.ok(has('"power":0') and has('"level":4'), "level kept for the next On: " .. ui())
end)

t.test("intellifire: remembered level shows while off after a driver restart", function()
  load_if()
  sim.env.SetLastHeight(3)
  sim.env.PublishUI(false)
  sim.advance(0)
  t.ok(has('"power":0') and has('"level":4'), "level 4, not 1: " .. ui())
end)

t.test("intellifire: off timer is sent in seconds, pending until the fireplace reports it", function()
  load_on()
  t.ok(has('"timer":0') and has('"timerPending":0'), "no timer: " .. ui())
  answer_commands(1)
  sim.queue_http("/poll", '{"power":1,"pilot":1,"height":2,"timer":0,"timeremaining":0}', 200)  -- not applied yet
  sim.exec("UI_TIMER_60", {})
  t.ok(has('"timer":60') and has('"timerSet":60') and has('"timerPending":1'), "pending at once: " .. ui())
  sim.advance(15000)
  t.eq(posts()[1], "command=time_remaining&value=3600", "3600 seconds")
  t.ok(has('"timerPending":1'), "a stale poll does not clear it: " .. ui())
  sim.queue_http("/poll", '{"power":1,"pilot":1,"height":2,"timer":1,"timeremaining":3570}', 200)
  sim.advance(30000)
  t.ok(has('"timer":60') and has('"timerPending":0'), "confirmed: " .. ui())
  sim.queue_http("/poll", '{"power":1,"pilot":1,"height":2,"timer":1,"timeremaining":2400}', 200)
  sim.advance(20000)
  t.ok(has('"timer":40') and has('"timerSet":60'), "counts down from the poll: " .. ui())
end)

t.test("intellifire: a longer timer is not confirmed by the old shorter one", function()
  load_on('{"power":1,"pilot":1,"height":2,"timer":1,"timeremaining":1740}')
  t.ok(has('"timer":29') and has('"timerSet":0'), "timer set elsewhere shows its time only: " .. ui())
  answer_commands(1)
  sim.queue_http("/poll", '{"power":1,"pilot":1,"height":2,"timer":1,"timeremaining":1730}', 200)
  sim.exec("UI_TIMER_120", {})
  sim.advance(15000)
  t.ok(has('"timer":120') and has('"timerPending":1'), "still pending: " .. ui())
end)

t.test("intellifire: a timer the fireplace never takes disappears", function()
  load_on()
  answer_commands(1)
  for i = 1, 20 do sim.queue_http("/poll", '{"power":1,"pilot":1,"height":2,"timer":0,"timeremaining":0}', 200) end
  sim.exec("UI_TIMER_30", {})
  sim.advance(60000)
  t.ok(has('"timerPending":1'), "still pending at 60 s: " .. ui())
  sim.advance(100000)
  t.ok(has('"timer":0') and has('"timerSet":0') and has('"timerPending":0'), "real state shown: " .. ui())
end)

t.test("intellifire: timer cancel sends 0; Off drops the timer", function()
  load_on('{"power":1,"pilot":1,"height":2,"timer":1,"timeremaining":1800}')
  answer_commands(1)
  sim.exec("UI_TIMER_0", {})
  t.ok(has('"timer":0'), "cleared at once: " .. ui())
  sim.advance(2000)
  t.eq(posts()[1], "command=time_remaining&value=0", "cancel is value 0")

  load_on('{"power":1,"pilot":1,"height":2,"timer":1,"timeremaining":1800}')
  sim.exec("UI_POWER_OFF", {})
  t.ok(has('"power":0') and has('"timer":0') and has('"timerPending":0'), "no timer when off: " .. ui())
end)

t.test("intellifire: timer commands do nothing while off or lighting", function()
  load_if()
  sim.advance(0)
  sim.http = {}
  sim.exec("UI_TIMER_30", {})
  sim.advance(2000)
  t.eq(#posts(), 0, "off: nothing sent")
  t.ok(has('"timer":0'), "off: no timer")
  sim.exec("UI_POWER_ON", {})
  sim.exec("UI_TIMER_30", {})
  t.ok(has('"timer":0'), "lighting: no timer: " .. ui())
end)

t.test("intellifire: a level picked after ignition times out replaces the one waiting to be restored", function()
  load_if()
  sim.env.SetLastHeight(1)
  sim.advance(0)
  answer_commands(1)
  for i = 1, 60 do sim.queue_http("/poll", '{"power":0,"pilot":1,"height":2}', 200) end
  sim.exec("UI_POWER_ON", {})
  sim.advance(300000)
  t.ok(has('"power":0') and has('"level":2'), "gave up, level 2 remembered: " .. ui())
  sim.exec("UI_FLAME_5", {})
  sim._http_queue = {}
  sim.http = {}
  answer_commands(1)
  for i = 1, 5 do sim.queue_http("/poll", '{"power":1,"pilot":1,"height":2}', 200) end
  sim.advance(40000)                  -- it lights late, or from the wall switch
  t.eq(posts()[1], "command=flame_height&value=4", "the new pick is applied, not the old level")
end)

t.test("intellifire: timer works right after On is sent to a lit fireplace", function()
  load_on()
  sim.exec("Fireplace On", {})
  sim.exec("UI_TIMER_30", {})
  t.ok(has('"timer":30') and has('"timerPending":1'), "tap is taken: " .. ui())
end)

t.test("intellifire: no level is claimed before one is known", function()
  load_if()
  sim.advance(0)
  t.ok(has('"power":0') and has('"level":0'), "off, nothing remembered: " .. ui())
  sim.exec("UI_POWER_ON", {})
  t.ok(has('"igniting":1') and has('"level":0'), "lighting, nothing remembered: " .. ui())
  sim.exec("UI_FLAME_3", {})
  t.ok(has('"level":3'), "a tap while lighting sets it: " .. ui())
end)

-- ---------- v221: a lost Off is sent again; a lost On only within 10 s ----------
-- Stateful fake module behind C4:url(). Each request is answered 50 ms later.
-- fake.lose(path, cmd, val): "lost" = empty reply, nothing done; "mute" = done, but empty reply;
-- a number = that HTTP status, nothing done.
-- fake.light_ms: time from an accepted On until /poll reads power 1.
local fake
local function fake_url()
  local t = {}
  local function run(method, url, body)
    local path = string.match(url, "(/[%w_]+)$")
    local cmd, val = string.match(body or "", "command=([%w_]+)&value=(%-?%d+)")
    fake.log[#fake.log + 1] = { t = sim.now(), path = path, cmd = cmd, val = tonumber(val) }
    C4:SetTimer(fake.delay or 50, function()
      local how = fake.lose and fake.lose(path, cmd, tonumber(val)) or nil
      if cmd ~= nil and (how == nil or how == "mute") then
        if cmd == "power" and val == "1" then
          fake.lights_at = sim.now() + (fake.light_ms or 0)
        elseif cmd == "power" then
          fake.power, fake.lights_at = 0, nil
        elseif cmd == "pilot" then
          fake.pilot = tonumber(val)
        elseif cmd == "flame_height" then
          fake.height = tonumber(val)
        end
      end
      if fake.lights_at and sim.now() >= fake.lights_at then fake.power, fake.pilot, fake.lights_at = 1, 1, nil end
      if how == "lost" or how == "mute" then t.done(t, {}, 52, "empty reply") return end
      if type(how) == "number" then t.done(t, { { code = how, headers = {}, body = "" } }, 0, nil) return end
      local out = path == "/get_challenge" and CHALLENGE or path == "/post" and "OK" or
        string.format('{"power":%d,"pilot":%d,"height":%d,"timer":0,"timeremaining":0}', fake.power, fake.pilot, fake.height)
      t.done(t, { { code = 200, headers = {}, body = out } }, 0, nil)
    end)
  end
  function t:SetOptions() return self end
  function t:OnDone(fn) self.done = fn return self end
  function t:Get(url) run("GET", url) return self end
  function t:Post(url, body) run("POST", url, body) return self end
  return t
end
local realUrl = C4.url
local function with_fake(power, fn)
  return function()
    fake = { power = power, pilot = power, height = 2, log = {} }
    C4.url = fake_url
    local ok, err = pcall(function()
      load_if()
      sim.advance(1000)
      fake.log = {}
      sim.events = {}
      fn()
      t.eq(#sim.errors, 0, "no driver errors: " .. tostring(sim.errors[1]))
    end)
    C4.url = realUrl
    if not ok then error(err, 0) end
  end
end
-- POSTs of cmd=val, as a list of send times.
local function sent(cmd, val)
  local out = {}
  for _, r in ipairs(fake.log) do
    if r.cmd == cmd and r.val == val then out[#out + 1] = r.t end
  end
  return out
end
local function count(path)
  local n = 0
  for _, r in ipairs(fake.log) do if r.path == path then n = n + 1 end end
  return n
end
local function lose_until(ms, path)
  local stop = sim.now() + ms
  fake.lose = function(p) if p == path and sim.now() < stop then return "lost" end end
end

local OFF_WAYS = {
  { "page Off",          function() sim.exec("UI_POWER_OFF", {}) end },
  { "Fireplace Off",     function() sim.exec("Fireplace Off", {}) end },
  { "Off action",        function() sim.exec("LUA_ACTION", { ACTION = "ACTION_FIREPLACE_OFF" }) end },
  { "Set Pilot Off",     function() sim.exec("Set Pilot", { State = "OFF" }) end },
  { "Pilot Off action",  function() sim.exec("LUA_ACTION", { ACTION = "ACTION_PILOT_OFF" }) end },
  { "UI_PILOT_OFF",      function() sim.exec("UI_PILOT_OFF", {}) end },
  { "page Pilot",        function() sim.exec("UI_SET_PILOT", {}) end },
  { "thermostat Off",    function() sim.call("ReceivedFromProxy", 5001, "SET_MODE_HVAC", { MODE = "Off" }) end },
}
local ON_WAYS = {
  { "page On",           function() sim.exec("UI_POWER_ON", {}) end },
  { "Fireplace On",      function() sim.exec("Fireplace On", {}) end },
  { "thermostat Heat",   function() sim.call("ReceivedFromProxy", 5001, "SET_MODE_HVAC", { MODE = "Heat" }) end },
  { "thermostat dial",   function() sim.call("ReceivedFromProxy", 5001, "SET_SETPOINT_HEAT", { FAHRENHEIT = 3 }) end },
}

for _, way in ipairs(OFF_WAYS) do
  for _, path in ipairs({ "/get_challenge", "/post" }) do
    t.test("intellifire: " .. way[1] .. " lost at " .. path .. " is sent again until the fire is off", with_fake(1, function()
      lose_until(20000, path)
      way[2]()
      sim.advance(60000)
      t.eq(fake.power, 0, "the real fire is off")
      t.ok(has('"power":0'), "page says Off: " .. ui())
      t.eq(#sent("power", 1), 0, "nothing lit it")
      local n = count("/get_challenge")
      sim.advance(200000)
      t.eq(count("/get_challenge"), n, "no more commands once a poll showed it off")
      t.eq(sim.dvars["FIREPLACE_ON"], "0", "still off after the 3 minutes")
    end))
  end
end

t.test("intellifire: an Off that is taken is sent once", with_fake(1, function()
  sim.exec("UI_POWER_OFF", {})
  sim.advance(240000)
  t.eq(#sent("power", 0), 1, "power=0 once")
  t.eq(#sent("pilot", 0), 1, "pilot=0 once")
  t.eq(#sim.events, 1, "one Turned Off event")
end))

t.test("intellifire: an empty /post reply for an Off that worked is settled by the poll", with_fake(1, function()
  fake.lose = function(p) if p == "/post" then return "mute" end end
  sim.exec("UI_POWER_OFF", {})
  sim.advance(240000)
  t.eq(#sent("power", 0), 1, "not sent again: the poll shows it off")
  t.eq(sim.dvars["FIREPLACE_ON"], "0", "off")
end))

t.test("intellifire: Off tries pause, stop at 3 minutes, and the page then tells the truth at once", with_fake(1, function()
  fake.lose = function(p) if p == "/post" then return "lost" end end
  sim.exec("UI_POWER_OFF", {})
  t.ok(has('"power":0'), "Off shows at once")
  sim.advance(179000)
  local offs = sent("power", 0)
  t.ok(#offs >= 5, "sent again and again: " .. #offs)
  for i = 2, #offs do t.ok(offs[i] - offs[i - 1] >= 2000, "a pause between tries: " .. (offs[i] - offs[i - 1])) end
  sim.advance(2000)
  t.ok(has('"power":1'), "corrected as soon as the driver gives up: " .. ui())
  t.eq(sim.dvars["FIREPLACE_ON"], "1", "variable corrected")
  t.eq(sim.events[#sim.events].id, 1, "event Fireplace Turned On")
  local n = #sent("power", 0)
  sim.advance(120000)
  t.eq(#sent("power", 0), n, "no more tries after giving up")
  t.ok(has('"power":1'), "stays honest")
  t.eq(#sent("power", 1), 0, "nothing lit it")
end))

t.test("intellifire: Off given up with every poll failing shows the last state a poll reported", with_fake(1, function()
  fake.lose = function() return "lost" end
  sim.exec("UI_POWER_OFF", {})
  sim.advance(181000)
  t.eq(sim.dvars["FIREPLACE_ON"], "1", "not shown as Off on a guess")
end))

t.test("intellifire: a second Off is sent at once and restarts the 3 minutes", with_fake(1, function()
  fake.lose = function(p) if p == "/post" then return "lost" end end
  sim.exec("UI_POWER_OFF", {})
  sim.advance(100000)
  local n = #sent("power", 0)
  sim.exec("UI_POWER_OFF", {})
  sim.advance(1000)
  t.ok(#sent("power", 0) > n, "sent at once")
  sim.advance(150000)
  t.ok(has('"power":0'), "still trying 151 s after the second tap")
  fake.lose = nil
  sim.advance(20000)
  t.eq(fake.power, 0, "taken in the end")
end))

t.test("intellifire: page file, page build and web_view_url agree; Off is sent even when Off is shown", function()
  load_if()
  local f = io.open("drivers/intellifire/www/" .. sim.env.PAGE_FILE, "rb")
  t.ok(f ~= nil, "page file exists: " .. sim.env.PAGE_FILE)
  local page = f:read("*a")
  f:close()
  t.eq(string.match(page, 'var PAGE_BUILD = "(%d+)"'), sim.env.PAGE_BUILD, "page build")
  local x = io.open(IF_XML, "rb")
  local xml = x:read("*a")
  x:close()
  t.eq(string.match(xml, "<web_view_url[^>]*>[^<]*/([%w]+%.html)<"), sim.env.PAGE_FILE, "web_view_url")
  t.eq(string.match(page, 'version: "(%d+)"'), sim.env.DRIVER_VERSION, "preview version label")
  local offAt = string.find(page, 'if (target === "off") { send("UI_POWER_OFF"); return; }', 1, true)
  local guardAt = string.find(page, "target === currentMode()", 1, true)
  t.ok(offAt ~= nil and guardAt ~= nil and offAt < guardAt, "Off is sent before the active-segment check")
end)

for _, on in ipairs(ON_WAYS) do
  t.test("intellifire: " .. on[1] .. " cancels a pending Off retry", with_fake(1, function()
    fake.lose = function(p) if p == "/post" then return "lost" end end
    sim.exec("UI_POWER_OFF", {})
    sim.advance(5000)
    fake.lose = nil
    local n = #sent("power", 0)
    on[2]()
    sim.advance(200000)
    t.eq(#sent("power", 0), n, "no Off after the On")
    t.eq(#sent("pilot", 0), n, "no pilot off after the On")
    t.eq(fake.power, 1, "burning")
    t.eq(sim.dvars["FIREPLACE_ON"], "1", "shown On")
  end))

  t.test("intellifire: " .. on[1] .. " lost at the challenge is sent again, only within 10 s", with_fake(0, function()
    lose_until(3000, "/get_challenge")
    local t0 = sim.now()
    on[2]()
    sim.advance(120000)
    t.eq(fake.power, 1, "lit after a retry")
    t.eq(#sent("power", 1), 1, "one On reached it")
    t.ok(sent("power", 1)[1] - t0 < 10000, "within 10 s")

    fake.power, fake.pilot, fake.log = 0, 0, {}
    sim.advance(60000)
    lose_until(10000, "/get_challenge")
    on[2]()
    sim.advance(400000)
    t.eq(#sent("power", 1), 0, "never sent after 10 s")
    t.eq(fake.power, 0, "stays off")
    t.eq(sim.dvars["FIREPLACE_ON"], "0", "shown off in the end")
  end))

  for _, off in ipairs(OFF_WAYS) do
    t.test("intellifire: " .. off[1] .. " during an On retry (" .. on[1] .. ") stops it for good", with_fake(0, function()
      lose_until(2500, "/get_challenge")
      on[2]()
      sim.advance(1000)
      off[2]()
      sim.advance(400000)
      t.eq(#sent("power", 1), 0, "no On after the Off")
      t.eq(fake.power, 0, "stays off")
      t.eq(sim.dvars["FIREPLACE_ON"], "0", "shown off")
    end))
  end
end

t.test("intellifire: an On whose repeat is held up in the queue past 10 s is dropped", with_fake(0, function()
  -- First challenge lost; the repeat's own challenge is answered only after the 10 s are over.
  local n = 0
  fake.lose = function(p)
    if p == "/get_challenge" then
      n = n + 1
      if n == 1 then fake.delay = 9000 return "lost" end
      fake.delay = 50
    end
  end
  sim.exec("UI_POWER_ON", {})
  sim.advance(300000)
  t.ok(n >= 2, "the repeat was started: " .. n)
  t.eq(#sent("power", 1), 0, "but no late On went out")
end))

t.test("intellifire: a queued On is dropped when an Off comes before it is sent", with_fake(0, function()
  fake.delay = 4000
  sim.exec("UI_POWER_ON", {})
  sim.advance(1000)
  sim.exec("UI_POWER_OFF", {})
  sim.advance(200000)
  t.eq(#sent("power", 1), 0, "the On never leaves")
  t.eq(fake.power, 0, "off")
end))

t.test("intellifire: an On with an empty /post reply is not repeated", with_fake(0, function()
  fake.light_ms = 40000
  fake.lose = function(p) if p == "/post" then return "mute" end end
  sim.exec("UI_POWER_ON", {})
  sim.advance(120000)
  t.eq(#sent("power", 1), 1, "sent once: it may have been taken")
  t.eq(sim.dvars["FIREPLACE_ON"], "1", "lit")
end))

t.test("intellifire: a fire that is slow to light keeps Lighting and gets one On", with_fake(0, function()
  fake.light_ms = 60000
  sim.exec("UI_POWER_ON", {})
  sim.advance(50000)
  t.ok(has('"power":1') and has('"igniting":1'), "still Lighting at 50 s: " .. ui())
  sim.advance(30000)
  t.ok(has('"power":1') and has('"igniting":0'), "lit: " .. ui())
  t.eq(#sent("power", 1), 1, "one On")
  t.eq(#sent("power", 0), 0, "no Off")
end))

t.test("intellifire: an Off lost while the fire is still lighting is not settled by an off poll", with_fake(0, function()
  -- /poll reads power 0 until the flame is proven, so that alone does not show the Off was taken.
  fake.light_ms = 60000
  sim.exec("UI_POWER_ON", {})
  sim.advance(5000)
  lose_until(30000, "/post")
  sim.exec("UI_POWER_OFF", {})
  sim.advance(120000)
  t.eq(fake.power, 0, "the fire did not come on after the Off")
  t.eq(sim.dvars["FIREPLACE_ON"], "0", "shown off")
end))

t.test("intellifire: Pilot after a lost Off still puts the main flame out and keeps the pilot", with_fake(1, function()
  for _, cmd in ipairs({ { "UI_SET_PILOT", {} }, { "UI_PILOT_ON", {} }, { "Set Pilot", { State = "ON" } } }) do
    fake.power, fake.pilot = 1, 1
    sim.advance(30000)
    lose_until(15000, "/post")
    sim.exec("UI_POWER_OFF", {})
    sim.advance(16000)
    fake.lose = function(p, c) if c == "power" then return "lost" end end
    sim.exec(cmd[1], cmd[2])
    sim.advance(3000)
    fake.lose = nil
    sim.advance(60000)
    t.eq(fake.power, 0, cmd[1] .. ": main flame out")
    t.eq(fake.pilot, 1, cmd[1] .. ": pilot lit")
    t.ok(has('"power":0') and has('"pilot":1'), cmd[1] .. ": page says Pilot: " .. ui())
  end
end))

t.test("intellifire: a dropped connection does not make an old On go out again", with_fake(0, function()
  -- OnConnectionStatusChanged puts an interrupted request back in the queue. For an On that is a repeat.
  fake.delay = 7000
  sim.exec("UI_POWER_ON", {})
  sim.advance(11000)                  -- challenge answered at 7 s, the On itself is in flight
  t.eq(#sent("power", 1), 1, "On in flight")
  sim.call("OnConnectionStatusChanged", 6001, 80, "OFFLINE")
  sim.advance(60000)
  t.eq(#sent("power", 1), 1, "not sent again after 10 s")
end))

t.finish("intellifire")
