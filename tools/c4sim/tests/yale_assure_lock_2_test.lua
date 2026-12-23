local sim = require("c4sim")
local t   = require("t")

local YALE_LUA = "drivers/yale-assure-lock-2/Yale_AssureLock2_driver.lua"
local YALE_XML = "drivers/yale-assure-lock-2/Yale_AssureLock2_driver.xml"

t.test("yale-assure-lock-2: detail + status poll, DoorSense inversion, battery warning, remoteoperate settle ladder", function()
  local ok = sim.load_driver(YALE_LUA, {
    xml = YALE_XML,
    deviceId = 100,
    persist = {
      access_token = "yale-jwt-token",
      install_id = "11111111-2222-4333-8444-555555555555",
    },
    properties = {
      Brand = "Yale Access",
      ["Login Method"] = "Email",
      Username = "owner@example.test",
      Password = "pw",
      ["Lock ID"] = "LOCK100",
      ["Poll Interval (seconds)"] = "60",
    },
    before = function(s)
      s.queue_http("/locks/LOCK100$", '{"LockName":"Front Door","currentFirmwareVersion":"2.1.9","HouseID":"H1","battery":0.35,"LockStatus":{"status":"kAugLockState_Locked","doorState":"kAugDoorState_Closed"}}', 200)
      s.queue_http("/locks/LOCK100/status", '{"status":"kAugLockState_Locked","doorState":"kAugDoorState_Closed"}', 200)
    end,
  })
  t.ok(ok, "yale loaded: " .. tostring(sim.errors[1]))
  t.eq(#sim.errors, 0, "no init errors")

  -- Pump initial RefreshDetail and RefreshStatus requests issued during OnDriverLateInit.
  sim.advance(0)

  t.eq(sim._store["Lock Name"], "Front Door", "Lock Name updated from detail")
  t.eq(sim._store["Firmware Version"], "2.1.9", "Firmware Version updated")
  t.eq(sim._store["House ID"], "H1", "House ID updated and persisted")
  t.eq(sim._store["Battery Level"], "35%", "Battery Level 35%")

  local bat = sim.last_sent("BATTERY_STATUS_CHANGED")
  t.ok(bat ~= nil and bat.params.BATTERY_STATUS == "warning", "35% battery notifies warning")

  local ls = sim.last_sent("LOCK_STATUS_CHANGED")
  t.ok(ls ~= nil and ls.params.LOCK_STATUS == "locked", "LOCK_STATUS_CHANGED locked")

  -- DoorSense contact binding 300 has inverted polarity: closed door -> OPENED notification.
  local sawContactOpened = false
  for _, s in ipairs(sim.sent) do
    if s.id == 300 and s.cmd == "OPENED" then sawContactOpened = true end
  end
  t.ok(sawContactOpened, "closed door sends OPENED on contact binding 300")

  -- Proxy UNLOCK command sends PUT /remoteoperate/LOCK100/unlock and arms 4 settle reads.
  sim.sent = {}
  sim.http = {}
  sim.queue_http("/remoteoperate/LOCK100/unlock", '{"status":"kAugLockState_Unlocked","doorState":"kAugDoorState_Open","info":{"action":"remote_unlock"}}', 200)
  sim.call("ReceivedFromProxy", 5001, "UNLOCK", {})
  t.eq(sim.env.PendingSettleCount(), 4, "4 settle ladder timers scheduled")
  sim.advance(0)

  t.eq(sim.http[1].method, "PUT", "remoteoperate uses PUT via C4:url()")
  local ls2 = sim.last_sent("LOCK_STATUS_CHANGED")
  t.ok(ls2 ~= nil and ls2.params.LOCK_STATUS == "unlocked", "remoteoperate updates status to unlocked")

  local sawContactClosed = false
  for _, s in ipairs(sim.sent) do
    if s.id == 300 and s.cmd == "CLOSED" then sawContactClosed = true end
  end
  t.ok(sawContactClosed, "open door sends CLOSED on contact binding 300")

  -- Unreachable read holds last known state (unlocked) and requests a wakeup.
  sim.sent = {}
  sim.http = {}
  sim.queue_http("intent=wakeup", '{"status":"kAugLockState_Unlocked"}', 200)
  sim.env.ApplyStatusJson({ status = "unknown" }, nil, nil)
  t.eq(sim.env.g_lockStatus, "unlocked", "single unreachable read holds last known state")
  t.ok(#sim.http >= 1 and string.find(sim.http[1].url, "intent=wakeup", 1, true) ~= nil,
       "unreachable read triggers async wakeup PUT")

  -- JSON_NULL sentinel check.
  local obj = sim.env.JsonDecode('{"pin":null,"ok":true}')
  t.eq(obj.pin, sim.env.JSON_NULL, "JsonDecode parses null into JSON_NULL sentinel")
end)

-- ===== Director variables (contract tests) =====
local DETAIL = '{"LockName":"Front Door","HouseID":"H1","battery":0.35,"LockStatus":{"status":"kAugLockState_Locked","doorState":"kAugDoorState_Closed"}}'
local STATUS_LOCKED = '{"status":"kAugLockState_Locked","doorState":"kAugDoorState_Closed"}'
local ACT_LOCKED = '[{"action":"manual_lock","deviceID":"LOCK100","dateTime":1767225000000}]'

local function spy()
  local s = { counts = {}, writes = {}, adds = {}, origSet = C4.SetVariable, origAdd = C4.AddVariable }
  C4.SetVariable = function(self, n, v)
    s.counts[n] = (s.counts[n] or 0) + 1
    s.writes[#s.writes + 1] = { n, v }
    return s.origSet(self, n, v)
  end
  C4.AddVariable = function(self, n, v, ty, ro, hid)
    s.adds[n] = s.adds[n] or {}
    table.insert(s.adds[n], { v, ty })
    return s.origAdd(self, n, v, ty, ro, hid)
  end
  function s.restore() C4.SetVariable = s.origSet; C4.AddVariable = s.origAdd end
  function s.reset() s.counts = {}; s.writes = {} end
  function s.total() local n = 0; for _, c in pairs(s.counts) do n = n + c end; return n end
  return s
end

-- Loads the driver; activities = body of the first /activities reply (nil = none queued).
local function loadYale(activities)
  return sim.load_driver(YALE_LUA, { xml = YALE_XML, deviceId = 100,
    persist = { access_token = "yale-jwt-token", install_id = "11111111-2222-4333-8444-555555555555" },
    properties = { Brand = "Yale Access", ["Login Method"] = "Email", Username = "owner@example.test", Password = "pw",
                   ["Lock ID"] = "LOCK100", ["Poll Interval (seconds)"] = "60" },
    before = function(s)
      -- OnPropertyChanged fires per property at load, so several detail reads happen.
      for _ = 1, 6 do s.queue_http("/locks/LOCK100$", DETAIL, 200) end
      if activities then s.queue_http("/activities", activities, 200) end
    end })
end

-- Queue replies for the periodic status poll so it does not change state during a long advance.
local function holdStatus(raw)
  for _ = 1, 6 do sim.queue_http("/locks/LOCK100/status", '{"status":"' .. raw .. '"}', 200) end
end

local function noDupWrites(sp)
  local last, dup = {}, nil
  for _, w in ipairs(sp.writes) do
    if last[w[1]] == w[2] and not dup then dup = w[1] .. "=" .. tostring(w[2]) end
    last[w[1]] = w[2]
  end
  return dup
end

local function activityRequests()
  local n = 0
  for _, h in ipairs(sim.http) do if string.find(h.url, "/activities", 1, true) then n = n + 1 end end
  return n
end

local EV_ACTIVITIES = '[{"action":"pin_unlock","deviceID":"LOCK100","dateTime":1767225500000,"callingUser":{"FirstName":"Jane","LastName":"Doe"}},' ..
  '{"action":"doorclosed","deviceID":"LOCK100","dateTime":1767225600000},' ..
  '{"action":"pin_lock","deviceID":"OTHERLOCK","dateTime":1767225700000,"callingUser":{"FirstName":"Sam","LastName":"Roe"}}]'

t.test("yale vars: AddVariable once per name with right type, load writes each once", function()
  local sp = spy()
  local ok = loadYale(ACT_LOCKED)
  sim.advance(0)
  sp.restore()
  t.ok(ok, "loaded")
  local want = { LockStatus = "STRING", DoorStatus = "STRING", BatteryLevel = "NUMBER",
                 BatteryStatus = "STRING", LastActionDescription = "STRING", Online = "BOOL" }
  for n, ty in pairs(want) do
    t.eq(sp.adds[n] and #sp.adds[n], 1, n .. " added once")
    t.eq(sp.adds[n] and sp.adds[n][1][2], ty, n .. " type")
  end
  t.eq(sim.dvars.LockStatus, "locked", "LockStatus")
  t.eq(sim.dvars.DoorStatus, "closed", "DoorStatus")
  t.eq(sim.dvars.BatteryLevel, "35", "BatteryLevel")
  t.eq(sim.dvars.BatteryStatus, "warning", "BatteryStatus")
  t.eq(sim.dvars.Online, "1", "Online")
  t.eq(sim.dvars.LastActionDescription, "Locked manually", "LastActionDescription")
  t.eq(noDupWrites(sp), nil, "no variable written twice with the same value")
  for n, _ in pairs(want) do
    if n ~= "LockStatus" and n ~= "Online" then t.eq(sp.counts[n], 1, n .. " written exactly once on load") end
  end
  -- Online: default "0" from the init-time offline notify, then "1" after the first good reply.
  t.eq(sp.counts.Online, 2, "Online written 0 then 1")
  -- LockStatus: "unknown" from the Lock ID property event at load, then "locked"; never more.
  t.eq(sp.counts.LockStatus, 2, "LockStatus written unknown then locked")
end)

t.test("yale vars: repeated identical updates write nothing; a changed field writes only its variable", function()
  loadYale(ACT_LOCKED)
  sim.advance(0)
  local sp = spy()
  sim.env.ApplyStatusJson({ status = "kAugLockState_Locked", doorState = "kAugDoorState_Closed" })
  sim.env.ApplyStatusJson({ status = "kAugLockState_Locked", doorState = "kAugDoorState_Closed" })
  sim.env.ApplyBattery(0.35)
  sim.env.ApplyBattery(0.35)
  local same = sp.total()
  sp.reset()
  sim.env.ApplyStatusJson({ status = "kAugLockState_Locked", doorState = "kAugDoorState_Open" })
  local doorOnly = { total = sp.total(), door = sp.counts.DoorStatus }
  sp.reset()
  sim.env.ApplyBattery(0.12)
  local bat = { level = sp.counts.BatteryLevel, status = sp.counts.BatteryStatus, total = sp.total() }
  sp.reset()
  sim.env.ApplyBattery(0.12)
  local bat2 = sp.total()
  sp.reset()
  sim.env.ApplyBattery(0.6)
  local bat3 = sp.total()
  sp.restore()
  t.eq(same, 0, "identical status and battery updates: zero SetVariable")
  t.eq(doorOnly.total, 1, "door change writes one variable")
  t.eq(doorOnly.door, 1, "door change writes DoorStatus")
  t.eq(sim.dvars.DoorStatus, "open", "DoorStatus open")
  t.eq(bat.level, 1, "battery change writes BatteryLevel once")
  t.eq(bat.status, 1, "battery change writes BatteryStatus once")
  t.eq(bat.total, 2, "battery change writes only those two")
  t.eq(bat2, 0, "same battery again writes nothing")
  t.eq(bat3, 2, "battery 60 writes level and status")
  t.eq(sim.dvars.BatteryLevel, "60", "BatteryLevel 60")
  t.eq(sim.dvars.BatteryStatus, "normal", "BatteryStatus normal")
end)

t.test("yale vars: battery status thresholds and door disabled", function()
  loadYale(ACT_LOCKED)
  sim.advance(0)
  sim.env.ApplyBattery(0.15)
  t.eq(sim.dvars.BatteryStatus, "critical", "15% critical")
  sim.env.ApplyBattery(0.40)
  t.eq(sim.dvars.BatteryStatus, "warning", "40% warning")
  sim.env.ApplyBattery(0.41)
  t.eq(sim.dvars.BatteryStatus, "normal", "41% normal")
  sim.env.ApplyStatusJson({ status = "kAugLockState_Locked", doorState = "kAugDoorState_Init" })
  t.eq(sim.dvars.DoorStatus, "disabled", "Init door state is disabled")
  sim.env.ApplyStatusJson({ status = "kAugLockState_Locked", doorState = "" })
  t.eq(sim.dvars.DoorStatus, "disabled", "empty door state is disabled")
end)

t.test("yale vars: lock states, transitional, unknown hold, Lock ID change", function()
  loadYale(ACT_LOCKED)
  sim.advance(0)
  local sp = spy()
  sim.env.ApplyStatusJson({ status = "kAugLockState_Locking" })
  local trans = sp.counts.LockStatus
  sim.env.ApplyStatusJson({ status = "kAugLockState_UnknownStaticPosition" })
  local jam = sim.dvars.LockStatus
  sim.env.ApplyStatusJson({ status = "kAugLockState_Unlocked" })
  local unl = sim.dvars.LockStatus
  sp.reset()
  sim.env.ApplyStatusJson({ status = "unknown" })
  local held = { v = sim.dvars.LockStatus, n = sp.counts.LockStatus }
  for _ = 1, 3 do sim.env.ApplyStatusJson({ status = "unknown" }) end
  local still = sim.dvars.LockStatus
  sim.env.ApplyStatusJson({ status = "unknown" })
  local unk = sim.dvars.LockStatus
  sim.env.ApplyStatusJson({ status = "kAugLockState_Locked" })
  local back = sim.dvars.LockStatus
  sp.restore()
  t.eq(trans, nil, "transitional status writes no LockStatus")
  t.eq(jam, "jammed", "UnknownStaticPosition -> jammed")
  t.eq(unl, "unlocked", "Unlocked -> unlocked")
  t.eq(held.v, "unlocked", "single unknown read holds last value")
  t.eq(held.n, nil, "single unknown read does not write LockStatus")
  t.eq(still, "unlocked", "four unknown reads still hold")
  t.eq(unk, "unknown", "fifth unknown read publishes unknown")
  t.eq(back, "locked", "recovers to locked")

  sim.Properties["Lock ID"] = "LOCK200"
  sim.call("OnPropertyChanged", "Lock ID")
  t.eq(sim.dvars.LockStatus, "unknown", "Lock ID change sets LockStatus unknown")
end)

t.test("yale vars: Online follows transport failure and recovery", function()
  loadYale(ACT_LOCKED)
  sim.advance(0)
  t.eq(sim.dvars.Online, "1", "online after successful reply")
  sim.queue_http("/locks/LOCK100/status", nil, 0, nil, "timeout", 28)
  sim.env.RefreshStatus()
  sim.advance(0)
  t.eq(sim.dvars.Online, "1", "one transport failure changes nothing")
  sim.queue_http("/locks/LOCK100/status", nil, 0, nil, "timeout", 28)
  sim.env.RefreshStatus()
  sim.advance(0)
  t.eq(sim.dvars.Online, "0", "the second in a row sets Online 0")
  sim.queue_http("/locks/LOCK100/status", STATUS_LOCKED, 200)
  sim.env.RefreshStatus()
  sim.advance(0)
  t.eq(sim.dvars.Online, "1", "next good reply sets Online 1")
end)

t.test("yale last action: newest matching event for this lock wins, other lock and wrong action ignored", function()
  loadYale(ACT_LOCKED)
  sim.advance(0)
  t.eq(sim.dvars.LastActionDescription, "Locked manually", "initial description")
  sim.http = {}
  sim.queue_http("/activities", EV_ACTIVITIES, 200)
  sim.env.ApplyStatusJson({ status = "kAugLockState_Unlocked" })
  sim.advance(0)
  t.eq(activityRequests(), 1, "one activities request")
  t.ok(string.find(sim.http[1].url, "/houses/H1/activities?limit=10", 1, true) ~= nil, "activities URL")
  t.eq(sim.dvars.LastActionDescription, "Unlocked by keypad PIN (Jane Doe)", "matching newest event described")

  sim.queue_http("/activities", '{"events":[{"action":"pin_unlock","deviceID":"LOCK100","dateTime":1767225500000},' ..
    '{"action":"auto_lock","deviceID":"LOCK100","dateTime":1767225800000}]}', 200)
  sim.env.ApplyStatusJson({ status = "kAugLockState_Locked" })
  sim.advance(0)
  t.eq(sim.dvars.LastActionDescription, "Auto-locked", "events wrapper, auto_lock text")
end)

t.test("yale last action: retry at 10 s and 30 s, then source-unknown fallback", function()
  loadYale(ACT_LOCKED)
  sim.advance(0)
  sim.http = {}
  sim.queue_http("/activities", '[]', 200)
  sim.queue_http("/activities", '[]', 200)
  sim.queue_http("/activities", '[]', 200)
  sim.env.ApplyStatusJson({ status = "kAugLockState_Unlocked" })
  sim.advance(0)
  t.eq(activityRequests(), 1, "first fetch")
  sim.advance(9000)
  t.eq(activityRequests(), 1, "no retry before 10 s")
  sim.advance(1000)
  t.eq(activityRequests(), 2, "retry at 10 s")
  sim.advance(29000)
  t.eq(activityRequests(), 2, "no second retry before 30 s more")
  sim.advance(1000)
  t.eq(activityRequests(), 3, "retry 30 s later")
  t.eq(sim.dvars.LastActionDescription, "Unlocked (source unknown)", "fallback text")
  holdStatus("kAugLockState_Unlocked")
  sim.advance(120000)

  sim.http = {}
  sim.queue_http("/activities", '[]', 200)
  sim.queue_http("/activities", '[{"action":"remote_lock","deviceID":"LOCK100","dateTime":1767226000000}]', 200)
  sim.env.ApplyStatusJson({ status = "kAugLockState_Locked" })
  sim.advance(0)
  sim.advance(10000)
  t.eq(sim.dvars.LastActionDescription, "Locked remotely", "event found on retry")
end)

t.test("yale last action: newer change cancels older pending retry; jammed fallback", function()
  loadYale(ACT_LOCKED)
  sim.advance(0)
  sim.http = {}
  sim.queue_http("/activities", '[]', 200)
  sim.env.ApplyStatusJson({ status = "kAugLockState_Unlocked" })
  sim.advance(0)
  t.eq(activityRequests(), 1, "unlock fetch")
  sim.queue_http("/activities", '[{"action":"pin_lock","deviceID":"LOCK100","dateTime":1767226500000,"callingUser":{"FirstName":"Jane","LastName":"Doe"}}]', 200)
  sim.env.ApplyStatusJson({ status = "kAugLockState_Locked" })
  sim.advance(0)
  t.eq(sim.dvars.LastActionDescription, "Locked by keypad PIN (Jane Doe)", "relock described")
  local n = activityRequests()
  holdStatus("kAugLockState_Locked")
  sim.advance(60000)
  t.eq(activityRequests(), n, "older pending retry cancelled")

  sim.queue_http("/activities", '[]', 200)
  sim.queue_http("/activities", '[]', 200)
  sim.queue_http("/activities", '[]', 200)
  sim.env.ApplyStatusJson({ status = "kAugLockState_UnknownStaticPosition" })
  holdStatus("kAugLockState_UnknownStaticPosition")
  sim.advance(60000)
  t.eq(sim.dvars.LastActionDescription, "Jammed (source unknown)", "jammed fallback")
end)

t.test("yale last action: re-assert of same state does not fetch or write", function()
  loadYale(ACT_LOCKED)
  sim.advance(0)
  sim.http = {}
  local sp = spy()
  sim.env.g_forceReassert = true
  sim.env.ApplyStatusJson({ status = "kAugLockState_Locked", doorState = "kAugDoorState_Closed" })
  holdStatus("kAugLockState_Locked")
  sim.advance(60000)
  local total = sp.total()
  sp.restore()
  t.eq(activityRequests(), 0, "no activities request on re-assert")
  t.eq(total, 0, "re-assert writes no variable")
  t.eq(sim.dvars.LastActionDescription, "Locked manually", "description unchanged")
end)

t.test("yale last action: unknown House ID gives source-unknown text at once, no request", function()
  local ok = sim.load_driver(YALE_LUA, { xml = YALE_XML, deviceId = 100,
    persist = { access_token = "yale-jwt-token", install_id = "11111111-2222-4333-8444-555555555555" },
    properties = { Brand = "Yale Access", ["Login Method"] = "Email", Username = "owner@example.test", Password = "pw",
                   ["Lock ID"] = "LOCK100", ["Poll Interval (seconds)"] = "60" },
    before = function(s)
      s.queue_http("/locks/LOCK100$", '{"LockName":"Front Door","battery":0.9,"LockStatus":{"status":"kAugLockState_Locked","doorState":"kAugDoorState_Closed"}}', 200)
      s.queue_http("/locks/LOCK100/status", STATUS_LOCKED, 200)
    end })
  t.ok(ok, "loaded")
  sim.advance(0)
  t.eq(sim.env.g_houseId, "", "house id unknown")
  t.eq(sim.dvars.LastActionDescription, "Locked (source unknown)", "immediate fallback")
  sim.http = {}
  sim.env.ApplyStatusJson({ status = "kAugLockState_Unlocked" })
  t.eq(sim.dvars.LastActionDescription, "Unlocked (source unknown)", "immediate unlocked fallback")
  sim.advance(60000)
  t.eq(activityRequests(), 0, "no activities request")
end)

t.test("yale last action: a lagging feed is not mistaken for the new action", function()
  -- Load describes manual_lock at 1767225000000. Then the lock unlocks, but the first
  -- feed read only holds an OLDER unlock; it must be rejected and the retry used.
  loadYale(ACT_LOCKED)
  sim.advance(0)
  t.eq(sim.dvars.LastActionDescription, "Locked manually", "load description")
  sim.queue_http("/activities", '[{"action":"pin_unlock","deviceID":"LOCK100","dateTime":1767224000000}]', 200)
  sim.env.ApplyStatusJson({ status = "kAugLockState_Unlocked", doorState = "kAugDoorState_Closed" })
  sim.advance(0)
  t.eq(sim.dvars.LastActionDescription, "Locked manually", "older unlock not taken")
  holdStatus("kAugLockState_Unlocked")
  sim.queue_http("/activities", '[{"action":"manual_unlock","deviceID":"LOCK100","dateTime":1767225900000}]', 200)
  sim.advance(10000)
  t.eq(sim.dvars.LastActionDescription, "Unlocked manually", "retry takes the new unlock")
end)

-- ===== v122: cloud errors and the periodic battery read =====
local FAULTS = {
  { "401", '{"message":"jwt expired"}', 401 },
  { "403", '{"message":"Forbidden"}', 403 },
  { "500", '', 500 },
  { "503", '<html>busy</html>', 503 },
  { "no answer", nil, 0, "Timeout was reached", 28 },
  { "404", '{"message":"Not found"}', 404 },
  { "429", '{"message":"Too many requests"}', 429 },
  { "200 unreadable body", '<html>bad gateway</html>', 200 },
  { "200 empty body", '', 200 },
}
-- One status read answered with a fault, or with raw as the lock status.
local function poll_fault(f)
  sim.queue_http("/locks/LOCK100/status", f[2], f[3], nil, f[4], f[5])
  sim.env.RefreshStatus()
  sim.advance(0)
end
local function poll_ok(raw)
  sim.queue_http("/locks/LOCK100/status", '{"status":"' .. raw .. '","doorState":"kAugDoorState_Closed"}', 200)
  sim.env.RefreshStatus()
  sim.advance(0)
end
local function requests(pattern)
  local n = 0
  for _, h in ipairs(sim.http) do if string.find(h.url, pattern) then n = n + 1 end end
  return n
end

for _, f in ipairs(FAULTS) do
  t.test("yale cloud error " .. f[1] .. ": two in a row set Online 0, the fifth shows unknown, no wakeup", function()
    loadYale(ACT_LOCKED)
    sim.advance(0)
    t.eq(sim.dvars.LockStatus, "locked", "starts locked")
    sim.sent, sim.http = {}, {}
    poll_fault(f)
    t.eq(sim.dvars.Online, "1", "one failure: Online unchanged")
    t.eq(#sim.sent, 0, "one failure: nothing sent to the proxy")
    poll_fault(f)
    t.eq(sim.dvars.Online, "0", "two failures: Online 0")
    t.eq(sim.last_sent("ONLINE_CHANGED").params.STATE, "false", "proxy told offline")
    t.eq(sim.count_sent("ONLINE_CHANGED"), 1, "told once")
    poll_fault(f)
    poll_fault(f)
    t.eq(sim.dvars.LockStatus, "locked", "four failures still hold the last state")
    t.eq(sim.count_sent("LOCK_STATUS_CHANGED"), 0, "and send no lock state")
    poll_fault(f)
    t.eq(sim.dvars.LockStatus, "unknown", "five failures: unknown")
    t.eq(sim.last_sent("LOCK_STATUS_CHANGED").params.LOCK_STATUS, "unknown", "proxy told unknown")
    for _ = 1, 10 do poll_fault(f) end
    t.eq(sim.count_sent("LOCK_STATUS_CHANGED"), 1, "unknown is sent once, not on every failure")
    t.eq(requests("intent=wakeup"), 0, "no wakeup for a cloud error")
    poll_ok("kAugLockState_Unlocked")
    t.eq(sim.dvars.Online, "1", "back online on the first good read")
    t.eq(sim.dvars.LockStatus, "unlocked", "real state shown")
    poll_fault(f)
    t.eq(sim.dvars.Online, "1", "the counts start again after a good read")
  end)
end

t.test("yale cloud error: a good read between two failures keeps Online", function()
  loadYale(ACT_LOCKED)
  sim.advance(0)
  sim.sent = {}
  for _ = 1, 6 do
    poll_fault(FAULTS[4])
    poll_ok("kAugLockState_Locked")
  end
  t.eq(sim.dvars.Online, "1", "never offline")
  t.eq(sim.count_sent("ONLINE_CHANGED"), 0, "no flicker")
  t.eq(sim.dvars.LockStatus, "locked", "still locked")
end)

t.test("yale cloud error: by the poll timer, Online drops at the second failed poll", function()
  loadYale(ACT_LOCKED)
  sim.advance(0)
  for _ = 1, 5 do sim.queue_http("/locks/LOCK100/status", '', 503) end
  sim.advance(60000)
  t.eq(sim.dvars.Online, "1", "first failed poll")
  sim.advance(60000)
  t.eq(sim.dvars.Online, "0", "second failed poll")
  sim.advance(180000)
  t.eq(sim.dvars.LockStatus, "unknown", "fifth failed poll")
end)

t.test("yale cloud error: a read that is never answered counts too", function()
  loadYale(ACT_LOCKED)
  sim.advance(0)
  for _ = 1, 3 do sim.queue_http("/locks/LOCK100/status", nil, 0, nil, "__HANG__") end
  sim.advance(60000)
  sim.advance(60000)
  t.eq(sim.dvars.Online, "1", "one read known lost")
  sim.advance(60000)
  t.eq(sim.dvars.Online, "0", "two reads known lost")
end)

t.test("yale cloud error: a rejected API key tried on every known key is one failure", function()
  loadYale(ACT_LOCKED)
  sim.advance(0)
  local bad = '{"code":"Forbidden","message":"API key is not valid"}'
  sim.http = {}
  for _ = 1, 3 do sim.queue_http("/locks/LOCK100/status", bad, 403) end
  sim.env.RefreshStatus()
  sim.advance(0)
  t.eq(requests("/status"), 3, "all keys tried")
  t.eq(sim.dvars.Online, "1", "counts once")
  for _ = 1, 3 do sim.queue_http("/locks/LOCK100/status", bad, 403) end
  sim.env.RefreshStatus()
  sim.advance(0)
  t.eq(sim.dvars.Online, "0", "second failed read")
end)

t.test("yale cloud error: sign-in and account calls do not count, in either direction", function()
  loadYale(ACT_LOCKED)
  sim.advance(0)
  sim.sent = {}
  for _ = 1, 6 do
    sim.queue_http("/session", '{"message":"no"}', 401)
    sim.exec("LUA_ACTION", { ACTION = "ACTION_SIGN_IN" })
    sim.env.ActionSignIn()
    sim.queue_http("/users/houses/mine", '', 503)
    sim.env.RefreshAccessToken()
    sim.advance(0)
  end
  t.ok(requests("/session") >= 6 and requests("/users/houses/mine") >= 6, "calls were made")
  t.eq(sim.dvars.Online, "1", "still online")
  t.eq(sim.dvars.LockStatus, "locked", "still locked")
  poll_fault(FAULTS[4])
  sim.queue_http("/users/houses/mine", '[]', 200)
  sim.env.RefreshAccessToken()
  sim.advance(0)
  poll_fault(FAULTS[4])
  t.eq(sim.dvars.Online, "0", "a good account call does not hide two failed lock reads")
  sim.queue_http("/users/houses/mine", '[]', 200)
  sim.env.RefreshAccessToken()
  sim.advance(0)
  t.eq(sim.dvars.Online, "0", "and does not bring the lock online")
end)

t.test("yale: a sleeping lock radio is handled as before", function()
  loadYale(ACT_LOCKED)
  sim.advance(0)
  sim.sent, sim.http = {}, {}
  sim.queue_http("intent=wakeup", '{}', 200)
  poll_ok("unknown")
  t.eq(sim.dvars.Online, "0", "the first sleeping read reports offline")
  t.eq(sim.dvars.LockStatus, "locked", "and holds the state")
  t.eq(requests("intent=wakeup"), 1, "and asks for a wakeup")
  for _ = 1, 3 do poll_ok("unknown") end
  t.eq(sim.dvars.LockStatus, "locked", "four reads hold")
  poll_ok("unknown")
  t.eq(sim.dvars.LockStatus, "unknown", "fifth read publishes unknown")
  poll_ok("kAugLockState_Locked")
  t.eq(sim.dvars.Online, "1", "awake: online")
  t.eq(sim.dvars.LockStatus, "locked", "awake: locked")
end)

-- Runs minutes of normal polling. detail = body of the 6-hourly read.
local function run_minutes(minutes, status)
  for _ = 1, minutes do
    sim.queue_http("/locks/LOCK100/status", '{"status":"' .. status .. '"}', 200)
    sim.advance(60000)
  end
end

t.test("yale battery: read every 6 hours, warns when low, does not wake or judge the lock", function()
  loadYale(ACT_LOCKED)
  sim.advance(0)
  sim._http_queue = {}
  sim.http, sim.sent = {}, {}
  -- The detail record says the radio is asleep: that must not start a wakeup or touch the state.
  for _ = 1, 4 do
    sim.queue_http("/locks/LOCK100$", '{"battery":0.10,"LockStatus":{"status":"unknown"}}', 200)
  end
  run_minutes(359, "kAugLockState_Locked")
  t.eq(requests("/locks/LOCK100$"), 0, "not before 6 h")
  run_minutes(2, "kAugLockState_Locked")
  t.eq(requests("/locks/LOCK100$"), 1, "at 6 h")
  t.eq(sim.dvars.BatteryLevel, "10", "BatteryLevel")
  t.eq(sim.last_sent("BATTERY_STATUS_CHANGED").params.BATTERY_STATUS, "critical", "proxy warned")
  run_minutes(1080, "kAugLockState_Locked")
  t.eq(requests("/locks/LOCK100$"), 4, "and every 6 h after that")
  t.eq(requests("intent=wakeup"), 0, "no wakeup")
  t.eq(sim.count_sent("ONLINE_CHANGED"), 0, "Online untouched")
  t.eq(sim.dvars.LockStatus, "locked", "lock state untouched")
  sim.call("OnDriverDestroyed")
  local n = #sim.http
  sim.advance(7 * 3600000)
  t.eq(#sim.http, n, "stops with the driver")
end)

t.test("yale battery: a failed battery read together with one failed poll is not two failures", function()
  loadYale(ACT_LOCKED)
  sim.advance(0)
  sim._http_queue = {}
  run_minutes(359, "kAugLockState_Locked")
  sim.queue_http("/locks/LOCK100$", '', 503)
  sim.queue_http("/locks/LOCK100/status", '', 503)
  sim.advance(60000)
  t.eq(sim.dvars.Online, "1", "still online")
  t.eq(sim.dvars.BatteryLevel, "35", "last battery kept")
end)

t.test("yale battery: 404, 429 and 200 unreadable battery reads still do not count", function()
  for _, case in ipairs({
    { "404", '{"message":"Not found"}', 404 },
    { "429", '{"message":"Too many requests"}', 429 },
    { "200 unreadable body", '<html>bad gateway</html>', 200 },
  }) do
    loadYale(ACT_LOCKED)
    sim.advance(0)
    sim._http_queue = {}
    sim.http, sim.sent = {}, {}
    run_minutes(359, "kAugLockState_Locked")
    sim.queue_http("/locks/LOCK100$", case[2], case[3])
    sim.queue_http("/locks/LOCK100/status", case[2], case[3])
    sim.advance(60000)
    t.eq(sim.dvars.Online, "1", case[1] .. ": battery read + one failed poll still online")
    t.eq(sim.dvars.LockStatus, "locked", case[1] .. ": lock state kept")
    t.eq(sim.dvars.BatteryLevel, "35", case[1] .. ": last battery kept")
    t.eq(requests("intent=wakeup"), 0, case[1] .. ": no wakeup")
  end
end)

t.test("yale cloud error: one stray 404, 429 or 200 unreadable body between good reads keeps Online", function()
  loadYale(ACT_LOCKED)
  sim.advance(0)
  sim.sent = {}
  for _, f in ipairs({ FAULTS[6], FAULTS[7], FAULTS[8], FAULTS[9] }) do
    poll_fault(f)
    poll_ok("kAugLockState_Locked")
  end
  t.eq(sim.dvars.Online, "1", "never offline")
  t.eq(sim.count_sent("ONLINE_CHANGED"), 0, "no flicker")
  t.eq(sim.dvars.LockStatus, "locked", "still locked")
end)

t.finish("yale-assure-lock-2")
