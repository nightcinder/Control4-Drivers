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
  t.eq(sim._store["Driver Version"], "217", "version bumped to 217")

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
  sim.exec("UI_HELLO_3", {})
  t.eq(sim._store["Web Page Status"], "Page build 3 OK", "build 3 OK")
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

t.test("intellifire: one missed poll does not flip online; five consecutive do", function()
  load_if()
  sim.advance(0)                      -- first successful poll sets online true
  local first = sim.dvars["UI_STATE"] or ""
  t.ok(string.find(first, '"online":true', 1, true) ~= nil, "online true after first poll: " .. first)
  clear()

  -- One dropped answer (empty reply, the shape curl 52 sees from this module) must not publish.
  sim.queue_http("/poll", nil, 0, nil, "empty reply", 52)
  sim.advance(20000)
  t.eq(sets("UI_STATE"), 0, "one missed poll writes no UI_STATE")
  t.ok(string.find(sim.dvars["UI_STATE"] or "", '"online":true', 1, true) ~= nil,
       "online stays true after one miss")

  -- Four more misses: offline is published on the fifth consecutive failure, once.
  for i = 2, 5 do
    sim.queue_http("/poll", nil, 0, nil, "empty reply", 52)
    sim.advance(20000)
  end
  t.eq(sets("UI_STATE"), 1, "fifth consecutive miss writes UI_STATE once")
  local off = sim.dvars["UI_STATE"] or ""
  t.ok(string.find(off, '"online":false', 1, true) ~= nil, "online false on fifth miss: " .. off)

  -- The first successful poll after the run publishes online true again, once.
  clear()
  sim.queue_http("/poll", '{"power":0,"pilot":1,"height":2}', 200)
  sim.advance(20000)
  t.eq(sets("UI_STATE"), 1, "success after misses writes UI_STATE once")
  local back = sim.dvars["UI_STATE"] or ""
  t.ok(string.find(back, '"online":true', 1, true) ~= nil, "online true after recovery: " .. back)
end)

t.test("intellifire: a poller that produces no results still reports offline", function()
  load_if()
  sim.advance(0)                      -- first poll succeeds, online true
  clear()
  -- Call the tick handler with no advance in between: the first tick consumes the result
  -- from the initial poll, the next five intervals produce no /poll result at all and must
  -- count as misses, so a stuck poller still reports offline.
  for i = 1, 6 do sim.env.OnPollTimer(nil) end
  t.eq(sets("UI_STATE"), 1, "stuck poller writes UI_STATE once after 5 result-less ticks")
  t.ok(string.find(sim.dvars["UI_STATE"] or "", '"online":false', 1, true) ~= nil,
       "online false when the poller is stuck")
end)

t.finish("intellifire")
