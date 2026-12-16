-- moenshower v311: auth failure shows in Cloud Status, retries back off, first failure of a
-- streak is logged even with Log Mode Off, and no secret reaches a log or property.
-- Run: python tools/c4sim/run.py test moen_auth_backoff
local sim = require("c4sim")
local t = require("t")

local LUA = "drivers/moenshower/Moen_Smart_Shower_Standalone_driver.lua"
local XML = "drivers/moenshower/driver.xml"
-- Built at runtime from parts. "&", "+" and "/" change under URLEncode, so the encoded form differs from the raw one.
local TEST_SECRET = "hunter2" .. "&p+w" .. "/" .. "x9"
local EMAIL = "unit@example.test"

ONE_SECOND = 1000
function URLEncode(value)
  return (tostring(value):gsub("[^%w%-%._~]", function(ch)
    return string.format("%%%.2X", string.byte(ch))
  end))
end

-- Record the delay of each named timer instead of running it.
Delays = {}
Active = {}
Callbacks = {}
Timer = {} -- the driver reads Timer[...] for the key LED pacer
function SetTimer(name, delay, fn)
  Delays[#Delays + 1] = { name = name, seconds = delay / 1000 }
  Active[name] = true
  Callbacks[name] = fn
end
function CancelTimer(name) Active[name] = nil end

-- Advance time past a timer: run its callback only if it is still armed.
local function fire_timer(name)
  if not Active[name] then return false end
  Active[name] = nil
  Callbacks[name]()
  return true
end
JSON = {
  encode = function(_, value) return JsonEncode(value) end,
  decode = function(_, text) return JsonDecode(text) end,
}

local function start()
  Delays, Active, Callbacks = {}, {}, {}
  local ok = sim.load_driver(LUA, {
    xml = XML,
    properties = {
      ["Moen Account Email"] = EMAIL,
      ["Moen Account Password"] = TEST_SECRET,
      ["Transport"] = "Moen Cloud",
      ["Log Mode"] = "Off",
    },
  })
  t.ok(ok, "load: " .. tostring(sim.errors[1]))
end

local function retry_delays()
  local out = {}
  for _, d in ipairs(Delays) do
    if d.name == "MoenAuthRetryTimer" then out[#out + 1] = d.seconds end
  end
  return out
end

local function fail_auth(code, err)
  sim.call("OnAuthenticateResponse", err, code, {}, nil, nil, "https://www.moen-iot.com/v2/authenticate")
end

local function cloud_status() return sim._store["Cloud Status"] end

local function error_logs()
  local n = 0
  for _, line in ipairs(sim.logs) do
    if string.find(line, "error:", 1, true) then n = n + 1 end
  end
  return n
end

local function test_rejected_login_message()
  start()
  fail_auth(404)
  t.eq(cloud_status(), "Moen rejected the login (404): check email/password", "404 message")
  fail_auth(401)
  t.eq(cloud_status(), "Moen rejected the login (401): check email/password", "401 message")
end

local function test_other_failure_message()
  start()
  fail_auth(nil, "timeout")
  t.eq(cloud_status(), "Error: authenticate failed: timeout", "transport error message")
  start()
  fail_auth(500)
  t.eq(cloud_status(), "Error: authenticate failed: 500", "500 is not a rejected login")
end

local function test_poll_cannot_overwrite_failure()
  start()
  fail_auth(404)
  -- A stale poll-driven state sync must not turn the status into "Authenticated...".
  sim.call("SyncProxiesFromState")
  t.eq(cloud_status(), "Moen rejected the login (404): check email/password", "status survives a sync")
end

local function test_backoff_schedule()
  start()
  for _ = 1, 8 do fail_auth(500) end
  local got = retry_delays()
  local want = { 15, 30, 60, 120, 240, 480, 900, 900 }
  for i, v in ipairs(want) do t.eq(got[i], v, "transient delay " .. i) end
  start()
  for _ = 1, 9 do fail_auth(404) end
  got = retry_delays()
  want = { 15, 30, 60, 120, 240, 480, 960, 1800, 1800 }
  for i, v in ipairs(want) do t.eq(got[i], v, "rejected delay " .. i) end
end

local function test_reset_on_property_change_and_success()
  start()
  for _ = 1, 4 do fail_auth(404) end
  -- The password handler (OPC) ends in RestartEverything; the simulator has no OPC dispatcher.
  sim.call("RestartEverything")
  Delays = {}
  fail_auth(404)
  t.eq(retry_delays()[1], 15, "backoff restarts after a password change")
  for _ = 1, 3 do fail_auth(404) end
  sim.call("OnDeviceDetailsResponse", nil, 200, {}, { serial_number = "S", mode = "off", presets = {}, outlets = {} })
  Delays = {}
  fail_auth(404)
  t.eq(retry_delays()[1], 15, "backoff restarts after a good poll")
end

local function test_first_failure_logged_once()
  start()
  for _ = 1, 5 do fail_auth(404) end
  t.eq(error_logs(), 1, "one ErrorLog for the whole streak with Log Mode Off")
  local printed = 0
  for _, line in ipairs(sim.prints or {}) do
    if string.find(line, "Moen rejected the login", 1, true) then printed = printed + 1 end
  end
  t.eq(printed, 1, "one print for the whole streak")
  sim.call("OnDeviceDetailsResponse", nil, 200, {}, { serial_number = "S", mode = "off", presets = {}, outlets = {} })
  fail_auth(404)
  t.eq(error_logs(), 2, "a new streak logs its first failure again")
end

-- A good poll can finish while a retry timer is armed (overlapping polls, or Refresh
-- during backoff). The stale timer must not later restart the auth flow.
local function test_good_poll_cancels_pending_retry()
  start()
  fail_auth(500)
  t.ok(Active["MoenAuthRetryTimer"], "retry armed after a failure")
  sim.call("OnDeviceDetailsResponse", nil, 200, {}, { serial_number = "S", mode = "off", presets = {}, outlets = {} })
  t.ok(not Active["MoenAuthRetryTimer"], "good poll cancels the pending retry")
  fire_timer("MoenAuthRetryTimer")
  t.ok(cloud_status() ~= "Authenticating...", "status not Authenticating after recovery")
  t.ok(string.find(tostring(cloud_status()), "Authenticated", 1, true), "still authenticated: " .. tostring(cloud_status()))
end

local function test_no_secrets_in_output()
  start()
  fail_auth(nil, "bad url ?email=" .. URLEncode(EMAIL) .. "&password=" .. URLEncode(TEST_SECRET) .. " " .. TEST_SECRET)
  local blob = tostring(cloud_status()) .. table.concat(sim.logs, "\n") .. table.concat(sim.prints or {}, "\n")
  t.ok(URLEncode(TEST_SECRET) ~= TEST_SECRET, "fixture changes under URL-encoding")
  t.ok(not string.find(blob, TEST_SECRET, 1, true), "password not in output")
  t.ok(not string.find(blob, URLEncode(TEST_SECRET), 1, true), "encoded password not in output")
  t.ok(not string.find(blob, EMAIL, 1, true), "email not in output")
end

local cases = {
  test_rejected_login_message,
  test_other_failure_message,
  test_poll_cannot_overwrite_failure,
  test_backoff_schedule,
  test_reset_on_property_change_and_success,
  test_first_failure_logged_once,
  test_good_poll_cancels_pending_retry,
  test_no_secrets_in_output,
}
for _, case in ipairs(cases) do case() end
