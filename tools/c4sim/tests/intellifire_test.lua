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
  sim.exec("UI_HELLO_4", {})
  t.eq(sim._store["Web Page Status"], "Page build 4 OK", "build 4 OK")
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

t.finish("intellifire")
