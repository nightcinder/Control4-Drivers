local sim = require("c4sim")
local t   = require("t")

local CTRL_LUA   = "drivers/unifi-controller/UniFi_Controller_driver.lua"
local CTRL_XML   = "drivers/unifi-controller/UniFi_Controller_driver.xml"
local OUTLET_LUA = "drivers/unifi-outlet/UniFi_Outlet_driver.lua"
local OUTLET_XML = "drivers/unifi-outlet/UniFi_Outlet_driver.xml"

local DEVICES_JSON = '{"meta":{"rc":"ok"},"data":[{' ..
  '"_id":"dev1","model":"USPPDUP","name":"Rack PDU","outlet_ac_power_consumption":42.5,' ..
  '"outlet_table":[' ..
    '{"index":1,"name":"aa:bb:cc:dd:ee:01","relay_state":false,"outlet_power":0},' ..
    '{"index":2,"name":"Modem","relay_state":true,"outlet_power":18.2}' ..
  '],' ..
  '"outlet_overrides":[' ..
    '{"index":1,"name":"aa:bb:cc:dd:ee:01","relay_state":false},' ..
    '{"index":2,"name":"Modem","relay_state":true}' ..
  ']' ..
'}]}'

local USERS_JSON = '{"meta":{"rc":"ok"},"data":[{"mac":"aa:bb:cc:dd:ee:01","name":"NAS"}]}'

t.test("unifi controller: login, discovery, client names, child sync, full-array PUT", function()
  local ok = sim.load_driver(CTRL_LUA, {
    xml = CTRL_XML,
    deviceId = 100,
    properties = {
      Host = "198.51.100.10",
      Port = "443",
      ["Controller Type"] = "Auto",
      Username = "admin",
      Password = "secret",
      Site = "default",
      ["Poll Interval Seconds"] = "30",
    },
  })
  t.ok(ok, "controller loaded: " .. tostring(sim.errors[1]))

  -- Register child outlet before initial 5s poll finishes.
  sim.exec("UO_REGISTER", { CHILD_ID = "501", KEY = "dev1:1" })

  sim.queue_http("/api/auth/login", '{"unique_id":"u1"}', 200, {
    ["Set-Cookie"] = "TOKEN=tok123; Path=/",
    ["X-CSRF-Token"] = "csrf99",
  })
  sim.queue_http("/stat/device", DEVICES_JSON, 200)
  sim.queue_http("/rest/user", USERS_JSON, 200)

  sim.sent = {}
  sim.advance(5000)

  t.eq(sim._store["Connection Status"], "Connected: 2 outlet(s)", "discovered 2 outlets")
  t.ok(string.find(sim._store["Discovered Outlets"] or "", "dev1:1  Rack PDU / NAS (OFF)", 1, true) ~= nil,
       "MAC-named outlet resolved via /rest/user client list")
  local st = sim.last_sent("UO_STATUS")
  t.ok(st ~= nil and st.id == 501 and st.params.STATE == "OFF", "child 501 notified OFF")
  local uiJson = sim.ui[#sim.ui] and sim.ui[#sim.ui][1]
  t.ok(uiJson ~= nil and string.find(uiJson, '"NAS"', 1, true) ~= nil,
       "UI_STATE contains resolved outlet name")

  -- Web view hello checks.
  sim.exec("UI_HELLO_4", {})
  t.eq(sim._store["Web Page Status"], "Page build 4 OK", "hello build 4 OK")
  sim.exec("UI_HELLO_2", {})
  t.ok(string.find(sim._store["Web Page Status"] or "", "PAGE IS STALE", 1, true) ~= nil, "stale build detected")

  -- Toggle dev1:1 via child command -> re-reads device then PUTs FULL outlet_overrides array.
  sim.queue_http("/stat/device", DEVICES_JSON, 200)
  sim.queue_http("/rest/device/dev1", '{"meta":{"rc":"ok"}}', 200)
  sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "TOGGLE" })
  sim.advance(0)

  local put = sim.http[#sim.http]
  t.eq(put.method, "PUT", "outlet write uses C4:urlPut")
  t.ok(string.find(put.url, "/proxy/network/api/s/default/rest/device/dev1", 1, true) ~= nil,
       "PUT uses UniFi OS prefix and device id")
  t.ok(string.find(put.body or "", "Modem", 1, true) ~= nil, "PUT preserves outlet 2 in outlet_overrides")
  t.ok(string.find(put.body or "", '"relay_state":true', 1, true) ~= nil, "PUT flips target outlet on")
end)

t.test("unifi controller: failed login names the HTTP code per attempt, never the password", function()
  local ok = sim.load_driver(CTRL_LUA, {
    xml = CTRL_XML,
    deviceId = 100,
    properties = {
      Host = "198.51.100.10",
      Port = "443",
      ["Controller Type"] = "Auto",
      Username = "admin",
      Password = "s3cretpw",
      Site = "default",
      ["Poll Interval Seconds"] = "30",
    },
  })
  t.ok(ok, "controller loaded: " .. tostring(sim.errors[1]))
  sim.queue_http("/api/auth/login", '{"code":"AUTHENTICATION_FAILED_INVALID_CREDENTIALS"}', 401)
  sim.queue_http("/api/login", "", 404)
  sim.advance(5000)
  local st = sim._store["Connection Status"] or ""
  t.ok(string.find(st, "Login failed", 1, true) ~= nil, "status still says Login failed: " .. st)
  t.ok(string.find(st, "UniFi OS HTTP 401", 1, true) ~= nil, "status names the UniFi OS attempt and HTTP 401: " .. st)
  t.ok(string.find(st, "Legacy HTTP 404", 1, true) ~= nil, "status names the legacy attempt and HTTP 404: " .. st)
  t.ok(string.find(st, "s3cretpw", 1, true) == nil, "status never holds the password")
end)

-- Login response shapes. None of these is a capture from a real console: the failing UniFi OS 6.1.7 reply
-- has not been seen yet (see the driver's 1.0.16 log line). They cover the ways a 200 can carry a session
-- that the old three-name whitelist missed.
local function loadForLogin()
  local ok = sim.load_driver(CTRL_LUA, {
    xml = CTRL_XML,
    deviceId = 100,
    properties = {
      Host = "unifi.example.test",
      Port = "443",
      ["Controller Type"] = "Auto",
      Username = "admin",
      Password = "s3cretpw",
      Site = "default",
      ["Log Mode"] = "On",
      ["Poll Interval Seconds"] = "30",
    },
  })
  t.ok(ok, "controller loaded: " .. tostring(sim.errors[1]))
end

local function pollAfterLogin()
  sim.queue_http("/stat/device", DEVICES_JSON, 200)
  sim.queue_http("/rest/user", USERS_JSON, 200)
  sim.advance(5000)
end

local function lastRequest(pattern)
  for i = #sim.http, 1, -1 do
    if string.find(sim.http[i].url, pattern, 1, true) then return sim.http[i] end
  end
end

t.test("unifi login: renamed session cookie in a Set-Cookie table is captured and sent back", function()
  loadForLogin()
  sim.queue_http("/api/auth/login", '{"unique_id":"u1"}', 200, {
    ["set-cookie"] = {
      "UOS_SESSION=sess-abc.def_1; Path=/; Secure; HttpOnly; SameSite=None",
      "csrf_marker=zz9; Path=/; Max-Age=3600",
    },
  })
  pollAfterLogin()
  t.eq(sim._store["Connection Status"], "Connected: 2 outlet(s)", "logged in with a renamed cookie")
  local dev = lastRequest("/stat/device")
  t.ok(dev ~= nil, "device request sent")
  local c = dev and dev.headers and dev.headers.Cookie or ""
  t.ok(string.find(c, "UOS_SESSION=sess-abc.def_1", 1, true) ~= nil, "session cookie sent back: " .. c)
  t.ok(string.find(c, "csrf_marker=zz9", 1, true) ~= nil, "second cookie sent back: " .. c)
  t.ok(string.find(c, "Path", 1, true) == nil and string.find(c, "Secure", 1, true) == nil,
       "cookie attributes are not sent as cookies: " .. c)
end)

t.test("unifi login: several cookies folded into one Set-Cookie string, Expires date kept out", function()
  loadForLogin()
  sim.queue_http("/api/auth/login", "{}", 200, {
    ["Set-Cookie"] = "TOKEN=jwt.part.sig; path=/; expires=Mon, 07 Dec 2026 10:00:00 GMT; secure, " ..
                     "other_cookie=v2; path=/; httponly",
  })
  pollAfterLogin()
  t.eq(sim._store["Connection Status"], "Connected: 2 outlet(s)", "logged in")
  local c = lastRequest("/stat/device").headers.Cookie or ""
  t.ok(string.find(c, "TOKEN=jwt.part.sig", 1, true) ~= nil, "TOKEN kept: " .. c)
  t.ok(string.find(c, "other_cookie=v2", 1, true) ~= nil, "folded second cookie kept: " .. c)
  t.ok(string.find(c, "expires", 1, true) == nil and string.find(c, "GMT", 1, true) == nil,
       "expires attribute not treated as a cookie: " .. c)
end)

t.test("unifi login: 200 without Set-Cookie in the headers falls back to the cookie jar", function()
  loadForLogin()
  sim.cookie_jar = { ["https://unifi.example.test"] = { TOKEN = { value = "jar-token-1" } } }
  sim.queue_http("/api/auth/login", "{}", 200, { ["Content-Type"] = "application/json" })  -- no cookie, plain try
  sim.queue_http("/api/auth/login", "{}", 200, { ["Content-Type"] = "application/json" })  -- cookie jar try
  pollAfterLogin()
  t.eq(sim._store["Connection Status"], "Connected: 2 outlet(s)", "logged in from the jar")
  local logins = {}
  for _, r in ipairs(sim.http) do
    if string.find(r.url, "/api/auth/login", 1, true) then logins[#logins + 1] = r end
  end
  t.eq(#logins, 2, "second login try made")
  t.ok(not (logins[1].options and logins[1].options.cookies_enable), "first try does not use the jar")
  t.ok(logins[2].options and logins[2].options.cookies_enable == true, "second try turns the jar on")
  t.eq(lastRequest("/stat/device").headers.Cookie, "TOKEN=jar-token-1", "jar cookie sent on later requests")
end)

t.test("unifi login: 200 with no session logs header, cookie and body key names, never values", function()
  loadForLogin()
  sim.queue_http("/api/auth/login", '{"unique_id":"u-secret-1","token":"body-tok-9"}', 200, {
    ["Content-Type"] = "application/json",
    ["X-Something"] = "hdr-value-77",
    ["Set-Cookie"] = "Path=/; Secure",
  })
  sim.queue_http("/api/auth/login", "{}", 200, { ["Content-Type"] = "application/json" })
  sim.queue_http("/api/login", "", 401)
  sim.advance(5000)
  local st = sim._store["Connection Status"] or ""
  t.ok(string.find(st, "UniFi OS HTTP 200 but no session cookie", 1, true) ~= nil, "status: " .. st)
  t.ok(string.find(st, "Legacy HTTP 401", 1, true) ~= nil, "legacy still tried: " .. st)
  local line
  for _, p in ipairs(sim.prints) do
    if string.find(p, "HTTP 200 but no session:", 1, true) then line = p end
  end
  t.ok(line ~= nil, "diagnostic line logged")
  line = line or ""
  t.ok(string.find(line, "content-type", 1, true) ~= nil and string.find(line, "x-something", 1, true) ~= nil,
       "header names logged: " .. line)
  t.ok(string.find(line, "keys=[token,unique_id]", 1, true) ~= nil, "body key names logged: " .. line)
  t.ok(string.find(line, "hdr-value-77", 1, true) == nil and string.find(line, "body-tok-9", 1, true) == nil
       and string.find(line, "u-secret-1", 1, true) == nil and string.find(line, "s3cretpw", 1, true) == nil,
       "no values logged: " .. line)
  local n = 0
  for _, p in ipairs(sim.prints) do
    if string.find(p, "HTTP 200 but no session:", 1, true) then n = n + 1 end
  end
  t.eq(n, 1, "diagnostic line logged once per login")
end)

t.test("unifi login: a finished login's watchdog cannot fail the next login", function()
  loadForLogin()
  -- Login A answers at t=2 s. Its 20 s watchdog would be due at t=22 s.
  sim.queue_http("/api/auth/login", '{"unique_id":"u1"}', 200, { ["Set-Cookie"] = "TOKEN=tokA; Path=/" })
  sim.queue_http("/stat/device", DEVICES_JSON, 200)
  sim.queue_http("/rest/user", USERS_JSON, 200)
  sim.advance(2000)
  t.eq(sim._store["Connection Status"], "Connected: 2 outlet(s)", "login A succeeded")

  -- A session that expired: the next poll logs in again, this time at t=17 s, and gets no response.
  sim.advance(13000)
  sim.call("OnPropertyChanged", "Host")
  sim.queue_http("/api/auth/login", "", 200, nil, "__HANG__")
  sim.advance(2000)

  -- t=23 s: A's timer has fired (due 22 s) while login B is in flight. B is only 6 s old.
  sim.advance(6000)
  local st = sim._store["Connection Status"] or ""
  t.ok(string.find(st, "Login timed out", 1, true) == nil,
       "A's stale watchdog did not fail login B: " .. st)
  t.ok(string.find(st, "Logging in", 1, true) ~= nil, "login B is still waiting: " .. st)

  -- t=37 s: B's own watchdog, 20 s after B started, fails it.
  sim.advance(14000)
  st = sim._store["Connection Status"] or ""
  t.ok(string.find(st, "Login timed out: no response from", 1, true) ~= nil,
       "login B times out on its own 20 s watchdog: " .. st)
end)

t.test("unifi login: a login with no response times out at 20 s, not before", function()
  loadForLogin()
  sim.queue_http("/api/auth/login", "", 200, nil, "__HANG__")
  sim.advance(2000)
  t.ok(string.find(sim._store["Connection Status"] or "", "Login timed out", 1, true) == nil,
       "login starts")
  sim.advance(19000)   -- t=21 s: 19 s into the login
  t.ok(string.find(sim._store["Connection Status"] or "", "Login timed out", 1, true) == nil,
       "no timeout before 20 s")
  sim.advance(1000)    -- t=22 s
  t.ok(string.find(sim._store["Connection Status"] or "", "Login timed out: no response from", 1, true) ~= nil,
       "timed out at 20 s")
end)

-- ---------- 1.0.29: late responses from a cancelled or superseded login cannot touch state ----------
-- Holds login POST callbacks so a test can deliver a response after its login timed out or was
-- superseded. The simulator answers requests on advance(), so it cannot deliver to a request that
-- already timed out; this calls the same callback the driver registered, at the later time.
local function withLoginPostControl(fn)
  local C4 = sim.C4
  local held, gets = {}, {}
  local origPost, origGet = C4.urlPost, C4.urlGet
  C4.urlPost = function(self, url, body, headers, a, callback, options)
    if string.find(url, "/api/auth/login", 1, true) or string.find(url, "/api/login", 1, true) then
      held[#held + 1] = { url = url, body = body, headers = headers, callback = callback, options = options }
      return 0
    end
    return origPost(self, url, body, headers, a, callback, options)
  end
  C4.urlGet = function(self, url, headers, a, callback, options)
    gets[#gets + 1] = { url = url, headers = headers }
    return origGet(self, url, headers, a, callback, options)
  end
  local ok, err = pcall(fn, held, gets)
  C4.urlPost, C4.urlGet = origPost, origGet
  if not ok then error(err, 0) end
end

local function deliverLogin(reply, data, code, headers)
  local ok, err = pcall(reply.callback, 0, data, code, headers or {}, nil)
  t.ok(ok, "late login callback returned without error: " .. tostring(err))
end

local STALE_LOGIN_REPLIES = {
  { "HTTP 401", '{"code":"AUTHENTICATION_FAILED"}', 401, {} },
  { "HTTP 200 with no session", "{}", 200, { ["Content-Type"] = "application/json" } },
  { "HTTP 200 with session cookie", '{"unique_id":"u1"}', 200,
    { ["Set-Cookie"] = "TOKEN=stale-login-a; Path=/", ["X-CSRF-Token"] = "stale-csrf-a" } },
}

for _, reply in ipairs(STALE_LOGIN_REPLIES) do
  t.test("unifi login: delayed " .. reply[1] .. " from a timed-out login cannot affect the next login", function()
    loadForLogin()
    withLoginPostControl(function(held, gets)
      sim.advance(2000)   -- initial poll starts login A
      t.eq(#held, 1, "login A request sent")
      t.ok(string.find(held[1].url, "/api/auth/login", 1, true) ~= nil, "login A targets /api/auth/login")
      sim.advance(20000)  -- t=22 s: A's 20 s watchdog times out A
      t.ok(string.find(sim._store["Connection Status"] or "", "Login timed out", 1, true) ~= nil,
           "login A timed out")
      sim.advance(10000)  -- t=32 s: the next poll starts login B
      t.eq(#held, 2, "login B request sent after A timed out")
      local st = sim._store["Connection Status"] or ""
      t.ok(string.find(st, "Logging in (unifi_os)", 1, true) ~= nil, "login B in flight: " .. st)

      deliverLogin(held[1], reply[2], reply[3], reply[4])

      st = sim._store["Connection Status"] or ""
      t.ok(string.find(st, "Logging in (unifi_os)", 1, true) ~= nil,
           "stale " .. reply[1] .. " left login B in flight: " .. st)
      t.eq(#held, 2, "stale " .. reply[1] .. " sent no follow-up login request")
      t.eq(#gets, 0, "stale " .. reply[1] .. " resolved no waiter and sent no device read")
      sim.advance(19999)  -- t=51.999 s: 19.999 s after B started
      st = sim._store["Connection Status"] or ""
      t.ok(string.find(st, "Login timed out", 1, true) == nil, "B's watchdog did not fire early: " .. st)
      sim.advance(1)      -- t=52 s: B's own watchdog
      st = sim._store["Connection Status"] or ""
      t.ok(string.find(st, "Login timed out: no response from https://unifi.example.test:443", 1, true) ~= nil,
           "B timed out on its own watchdog: " .. st)
      t.eq(#held, 2, "no login request caused by the stale response")
    end)
  end)
end

t.test("unifi login: delayed 200+cookie after timeout is ignored before the next login starts", function()
  loadForLogin()
  withLoginPostControl(function(held, gets)
    sim.advance(2000)
    t.eq(#held, 1, "login A request sent")
    sim.advance(20000)  -- t=22 s: A timed out
    t.ok(string.find(sim._store["Connection Status"] or "", "Login timed out", 1, true) ~= nil,
         "login A timed out")

    deliverLogin(held[1], '{"unique_id":"u1"}', 200,
      { ["Set-Cookie"] = "TOKEN=stale-login-a; Path=/", ["X-CSRF-Token"] = "stale-csrf-a" })

    t.eq(#gets, 0, "late success did not resolve the timed-out waiter or read devices")
    t.ok(string.find(sim._store["Connection Status"] or "", "Login timed out", 1, true) ~= nil,
         "late success left the timeout status in place")
    sim.advance(10000)  -- t=32 s: next poll must start a fresh login, not reuse stale logged-in state
    t.eq(#held, 2, "next poll started fresh login B instead of using a stale session")
    t.ok(string.find(held[2].url, "https://unifi.example.test:443/api/auth/login", 1, true) ~= nil,
         "login B targets the configured host")

    sim.queue_http("/stat/device", DEVICES_JSON, 200)
    sim.queue_http("/rest/user", USERS_JSON, 200)
    deliverLogin(held[2], '{"unique_id":"u2"}', 200, { ["Set-Cookie"] = "TOKEN=fresh-b; Path=/" })
    t.ok(#gets >= 1, "fresh login sent the device read")
    for i, g in ipairs(gets) do
      local c = g.headers and g.headers.Cookie or ""
      t.eq(c, "TOKEN=fresh-b", "request " .. i .. " uses only the fresh login's cookie")
      t.ok(string.find(c, "stale-login-a", 1, true) == nil, "stale cookie not sent on request " .. i)
    end
    sim.advance(0)
    t.eq(sim._store["Connection Status"], "Connected: 2 outlet(s)", "fresh login completed the poll")
  end)
end)

t.test("unifi login: changing Host cancels an in-flight login and ignores its late reply", function()
  loadForLogin()
  withLoginPostControl(function(held, gets)
    sim.advance(2000)
    t.eq(#held, 1, "login A request sent")
    sim.Properties.Host = "unifi-new.example.test"
    sim.call("OnPropertyChanged", "Host")
    t.ok(string.find(sim._store["Connection Status"] or "", "Login cancelled: settings changed", 1, true) ~= nil,
         "in-flight login cancelled by the Host change: " .. tostring(sim._store["Connection Status"]))
    sim.advance(2000)   -- t=4 s: the 2 s poll starts login B for the new host
    t.eq(#held, 2, "login B started for the new host without waiting for A's watchdog")
    t.ok(string.find(held[2].url, "https://unifi-new.example.test:443/api/auth/login", 1, true) ~= nil,
         "login B targets the new host: " .. held[2].url)
    t.ok(string.find(sim._store["Connection Status"] or "", "Logging in (unifi_os)", 1, true) ~= nil,
         "login B in flight")

    deliverLogin(held[1], '{"unique_id":"u1"}', 200,
      { ["Set-Cookie"] = "TOKEN=stale-login-a; Path=/", ["X-CSRF-Token"] = "stale-csrf-a" })

    t.ok(string.find(sim._store["Connection Status"] or "", "Logging in (unifi_os)", 1, true) ~= nil,
         "late reply from A left B in flight: " .. tostring(sim._store["Connection Status"]))
    t.eq(#held, 2, "late reply from A sent no follow-up login request")
    t.eq(#gets, 0, "late reply from A resolved no waiter and read no devices")
    sim.advance(19999)  -- t=23.999 s: B started at t=4 s
    t.ok(string.find(sim._store["Connection Status"] or "", "Login timed out", 1, true) == nil,
         "B's watchdog did not fire early")
    sim.advance(1)      -- t=24 s: B's own watchdog
    t.ok(string.find(sim._store["Connection Status"] or "",
           "Login timed out: no response from https://unifi-new.example.test:443", 1, true) ~= nil,
         "B timed out on its own watchdog: " .. tostring(sim._store["Connection Status"]))
  end)
end)

t.test("unifi login: changing Host keeps pending waiters for the fresh login to resolve", function()
  loadForLogin()
  withLoginPostControl(function(held, gets)
    sim.advance(2000)
    t.eq(#held, 1, "login A request sent")
    sim.Properties.Host = "unifi-new.example.test"
    sim.call("OnPropertyChanged", "Host")
    sim.advance(2000)   -- t=4 s: the 2 s poll starts login B for the new host
    t.eq(#held, 2, "fresh login B started for the new host")
    t.eq(#gets, 0, "no device read before the fresh login succeeds")
    sim.queue_http("/stat/device", DEVICES_JSON, 200)
    sim.queue_http("/stat/device", DEVICES_JSON, 200)
    sim.queue_http("/rest/user", USERS_JSON, 200)
    deliverLogin(held[2], '{"unique_id":"u2"}', 200, { ["Set-Cookie"] = "TOKEN=fresh-b; Path=/" })
    t.eq(#gets, 2, "the kept old poll waiter and the new poll waiter both read devices")
    for i, g in ipairs(gets) do
      t.ok(string.find(g.url, "https://unifi-new.example.test:443/", 1, true) == 1,
           "request " .. i .. " targets the new host: " .. g.url)
      t.eq(g.headers and g.headers.Cookie, "TOKEN=fresh-b", "request " .. i .. " uses only the fresh cookie")
    end
    sim.advance(0)
    t.eq(sim._store["Connection Status"], "Connected: 2 outlet(s)", "kept waiters resolved by the fresh login")
  end)
end)

t.test("unifi login: driver destroy drops waiters and rejects a late login reply", function()
  loadForLogin()
  withLoginPostControl(function(held, gets)
    sim.advance(2000)
    t.eq(#held, 1, "login A request sent")
    local before = sim._store["Connection Status"]
    sim.call("OnDriverDestroyed")
    deliverLogin(held[1], '{"unique_id":"u1"}', 200,
      { ["Set-Cookie"] = "TOKEN=stale-login-a; Path=/", ["X-CSRF-Token"] = "stale-csrf-a" })
    t.eq(sim._store["Connection Status"], before, "late reply after destroy did not change status")
    t.eq(#gets, 0, "late reply after destroy resolved no waiter and read no devices")
    sim.advance(60000)
    t.eq(#held, 1, "no login request after destroy")
    t.eq(#gets, 0, "no device read after destroy")
  end)
end)

t.test("unifi outlet child: status, proxy commands, and LUA_ACTION UO_REFRESH", function()
  local ok = sim.load_driver(OUTLET_LUA, {
    xml = OUTLET_XML,
    deviceId = 501,
    properties = {
      ["Device ID"] = "dev1",
      ["Outlet Index"] = "1",
    },
    before = function(s) s.bind(501, 1, 100) end,
  })
  t.ok(ok, "outlet loaded: " .. tostring(sim.errors[1]))
  t.eq(sim._store["Driver Version"], "1.0.11", "outlet version 1.0.11")

  sim.advance(3000)
  local reg = sim.last_sent("UO_REGISTER")
  t.ok(reg ~= nil and reg.id == 100 and reg.params.KEY == "dev1:1", "registers on startup")

  -- Mismatched key is ignored.
  sim.sent = {}
  sim.exec("UO_STATUS", { KEY = "dev1:2", STATE = "ON" })
  t.eq(#sim.sent, 0, "mismatched key ignored")
  t.eq(sim._store["Outlet State"], "Unknown", "state unchanged")

  sim.exec("UO_STATUS", { KEY = "dev1:1", STATE = "ON" })
  t.eq(sim._store["Outlet State"], "On", "Outlet State On")
  t.ok(sim.last_sent("CLOSED") ~= nil, "proxy notified CLOSED")

  sim.exec("UO_STATUS", { KEY = "dev1:1", STATE = "OFF" })
  t.eq(sim._store["Outlet State"], "Off", "Outlet State Off")
  t.ok(sim.last_sent("OPENED") ~= nil, "proxy notified OPENED")

  sim.sent = {}
  sim.call("ReceivedFromProxy", 5001, "CLOSE", {})
  t.eq(sim.last_sent("UO_COMMAND").params.ACTION, "ON", "CLOSE sends ON")
  sim.call("ReceivedFromProxy", 5001, "TOGGLE", {})
  t.eq(sim.last_sent("UO_COMMAND").params.ACTION, "TOGGLE", "TOGGLE sends TOGGLE")

  -- Regression check for LUA_ACTION unwrapping in UniFi_Outlet_driver.lua.
  sim.sent = {}
  sim.exec("LUA_ACTION", { ACTION = "UO_REFRESH" })
  t.ok(sim.last_sent("UO_REGISTER") ~= nil, "LUA_ACTION UO_REFRESH triggers UO_REGISTER")
end)

t.test("unifi outlet child: late bind, unbind cleanup, and rebind to replacement parent", function()
  local ok = sim.load_driver(OUTLET_LUA, {
    xml = OUTLET_XML,
    deviceId = 501,
    properties = {
      ["Device ID"] = "dev1",
      ["Outlet Index"] = "1",
    },
  })
  t.ok(ok, "outlet loaded unbound: " .. tostring(sim.errors[1]))
  t.eq(sim._store["Outlet State"], "Unknown", "initial Outlet State Unknown")
  t.eq(sim.dvars.OutletState, "unknown", "initial OutletState unknown")

  -- Startup timer fires while unbound: no UO_REGISTER can be sent.
  sim.sent = {}
  sim.advance(3000)
  t.eq(sim.last_sent("UO_REGISTER"), nil, "no registration while unbound")

  -- Late bind after OnDriverLateInit triggers UO_REGISTER to parent 100.
  sim.sent = {}
  sim.bind(501, 1, 100)
  sim.call("OnBindingChanged", 1, "UNIFI_CONTROLLER", true, 100, 1)
  local reg1 = sim.last_sent("UO_REGISTER")
  t.ok(reg1 ~= nil and reg1.id == 100 and reg1.params.CHILD_ID == "501" and reg1.params.KEY == "dev1:1",
       "late bind registers with parent 100")

  -- Parent 100 replies with ON status.
  sim.sent = {}
  sim.exec("UO_STATUS", { KEY = "dev1:1", STATE = "ON" })
  t.eq(sim._store["Outlet State"], "On", "Outlet State On after late bind")
  t.eq(sim.dvars.OutletState, "on", "OutletState on after late bind")
  t.ok(sim.last_sent("CLOSED") ~= nil, "proxy notified CLOSED")

  -- Binding change on an unrelated binding ID is ignored.
  sim.call("OnBindingChanged", 5001, "RELAY", false, 999, 1)
  t.eq(sim._store["Outlet State"], "On", "unrelated unbind leaves Outlet State On")
  t.eq(sim.dvars.OutletState, "on", "unrelated unbind leaves OutletState on")

  -- Unbind from parent 100 clears state and publishes Unknown / unknown.
  sim.sent = {}
  sim.bind(501, 1, nil)
  sim.call("OnBindingChanged", 1, "UNIFI_CONTROLLER", false, 100, 1)
  t.eq(sim._store["Outlet State"], "Unknown", "unbind sets Outlet State Unknown")
  t.eq(sim.dvars.OutletState, "unknown", "unbind sets OutletState unknown")

  -- Rebind to replacement controller (200) registers with 200 and applies its status.
  sim.sent = {}
  sim.bind(501, 1, 200)
  sim.call("OnBindingChanged", 1, "UNIFI_CONTROLLER", true, 200, 1)
  local reg2 = sim.last_sent("UO_REGISTER")
  t.ok(reg2 ~= nil and reg2.id == 200 and reg2.params.CHILD_ID == "501" and reg2.params.KEY == "dev1:1",
       "rebind registers with replacement parent 200")
  sim.sent = {}
  sim.exec("UO_STATUS", { KEY = "dev1:1", STATE = "OFF" })
  t.eq(sim._store["Outlet State"], "Off", "Outlet State Off from replacement parent")
  t.eq(sim.dvars.OutletState, "off", "OutletState off from replacement parent")
  t.ok(sim.last_sent("OPENED") ~= nil, "proxy notified OPENED from replacement parent")
end)

t.test("unifi outlet child: stale parent UO_STATUS is ignored after unbind and after rebind", function()
  local ok = sim.load_driver(OUTLET_LUA, {
    xml = OUTLET_XML,
    deviceId = 501,
    properties = { ["Device ID"] = "dev1", ["Outlet Index"] = "1" },
  })
  t.ok(ok, "outlet loaded: " .. tostring(sim.errors[1]))
  sim.bind(501, 1, 100)
  sim.call("OnBindingChanged", 1, "UNIFI_CONTROLLER", true, 100, 1)
  sim.exec("UO_STATUS", { KEY = "dev1:1", STATE = "ON", PARENT_ID = "100" })
  t.eq(sim.dvars.OutletState, "on", "bound parent status applied")

  -- Unbind: outlet sends UO_UNREGISTER to the old parent with its KEY, then clears state.
  sim.sent = {}
  sim.bind(501, 1, nil)
  sim.call("OnBindingChanged", 1, "UNIFI_CONTROLLER", false, 100, 1)
  local un = sim.last_sent("UO_UNREGISTER")
  t.ok(un ~= nil and un.id == 100 and un.params.KEY == "dev1:1" and un.params.CHILD_ID == "501",
       "unbind sends UO_UNREGISTER to old parent 100 with KEY")
  t.eq(sim._store["Outlet State"], "Unknown", "unbind clears Outlet State")

  -- Stale parent polls anyway: both with and without PARENT_ID are ignored while unbound.
  sim.exec("UO_STATUS", { KEY = "dev1:1", STATE = "ON", PARENT_ID = "100" })
  sim.exec("UO_STATUS", { KEY = "dev1:1", STATE = "ON" })
  t.eq(sim._store["Outlet State"], "Unknown", "stale UO_STATUS ignored while unbound (Outlet State)")
  t.eq(sim.dvars.OutletState, "unknown", "stale UO_STATUS ignored while unbound (OutletState)")

  -- Rebind to 200: old parent 100 status must not flap state; 200 status applies.
  sim.bind(501, 1, 200)
  sim.call("OnBindingChanged", 1, "UNIFI_CONTROLLER", true, 200, 1)
  sim.exec("UO_STATUS", { KEY = "dev1:1", STATE = "OFF", PARENT_ID = "200" })
  t.eq(sim.dvars.OutletState, "off", "new parent status applied")
  sim.exec("UO_STATUS", { KEY = "dev1:1", STATE = "ON", PARENT_ID = "100" })
  t.eq(sim._store["Outlet State"], "Off", "stale old-parent UO_STATUS does not flap Outlet State")
  t.eq(sim.dvars.OutletState, "off", "stale old-parent UO_STATUS does not flap OutletState")

  -- Direct rebind 200 -> 300 with no unbind event: old parent 200 is unregistered.
  sim.sent = {}
  sim.bind(501, 1, 300)
  sim.call("OnBindingChanged", 1, "UNIFI_CONTROLLER", true, 300, 1)
  local un2 = sim.last_sent("UO_UNREGISTER")
  t.ok(un2 ~= nil and un2.id == 200, "direct rebind unregisters from previous parent 200")
end)

t.test("unifi controller: UO_UNREGISTER stops UO_STATUS notifications to that child", function()
  local ok = sim.load_driver(CTRL_LUA, {
    xml = CTRL_XML,
    deviceId = 100,
    properties = {
      Host = "198.51.100.10", Port = "443", ["Controller Type"] = "Auto",
      Username = "admin", Password = "secret", Site = "default", ["Poll Interval Seconds"] = "30",
    },
  })
  t.ok(ok, "controller loaded: " .. tostring(sim.errors[1]))
  sim.exec("UO_REGISTER", { CHILD_ID = "501", KEY = "dev1:1" })
  sim.exec("UO_REGISTER", { CHILD_ID = "502", KEY = "dev1:2" })
  sim.queue_http("/api/auth/login", '{"unique_id":"u1"}', 200, {
    ["Set-Cookie"] = "TOKEN=tok123; Path=/", ["X-CSRF-Token"] = "csrf99",
  })
  sim.queue_http("/stat/device", DEVICES_JSON, 200)
  sim.queue_http("/rest/user", USERS_JSON, 200)
  sim.sent = {}
  sim.advance(5000)
  local to501, to502 = 0, 0
  for _, m in ipairs(sim.sent) do
    if m.cmd == "UO_STATUS" and m.id == 501 then
      to501 = to501 + 1
      t.eq(m.params.PARENT_ID, "100", "UO_STATUS carries PARENT_ID")
    end
    if m.cmd == "UO_STATUS" and m.id == 502 then to502 = to502 + 1 end
  end
  t.ok(to501 > 0 and to502 > 0, "both children notified before unregister")

  sim.exec("UO_UNREGISTER", { CHILD_ID = "501", KEY = "dev1:1" })
  sim.queue_http("/stat/device", DEVICES_JSON, 200)
  sim.queue_http("/rest/user", USERS_JSON, 200)
  sim.sent = {}
  sim.advance(30000)
  to501, to502 = 0, 0
  for _, m in ipairs(sim.sent) do
    if m.cmd == "UO_STATUS" and m.id == 501 then to501 = to501 + 1 end
    if m.cmd == "UO_STATUS" and m.id == 502 then to502 = to502 + 1 end
  end
  t.eq(to501, 0, "unregistered child 501 gets no UO_STATUS on next poll")
  t.ok(to502 > 0, "other child 502 still notified on next poll")
end)

t.test("unifi controller: OnBindingChanged sends UO_REFRESH on bind and drops child on unbind", function()
  local ok = sim.load_driver(CTRL_LUA, {
    xml = CTRL_XML,
    deviceId = 100,
    properties = {
      Host = "198.51.100.10", Port = "443", ["Controller Type"] = "Auto",
      Username = "admin", Password = "secret", Site = "default", ["Poll Interval Seconds"] = "30",
    },
  })
  t.ok(ok, "controller loaded: " .. tostring(sim.errors[1]))
  t.eq(sim._store["Driver Version"], "1.0.29", "controller version 1.0.29")

  -- Unrelated binding change is ignored.
  sim.sent = {}
  sim.call("OnBindingChanged", 5001, "UIBUTTON", true, 501, 1)
  t.eq(sim.last_sent("UO_REFRESH"), nil, "unrelated binding ignored")

  -- Bind on connection 1 sends UO_REFRESH to the child so it registers.
  sim.sent = {}
  sim.call("OnBindingChanged", 1, "UNIFI_CONTROLLER", true, 501, 1)
  local hello = sim.last_sent("UO_REFRESH")
  t.ok(hello ~= nil and hello.id == 501, "bind sends UO_REFRESH to child 501")

  -- Register child 501 and verify poll delivers UO_STATUS.
  sim.exec("UO_REGISTER", { CHILD_ID = "501", KEY = "dev1:1" })
  sim.queue_http("/api/auth/login", '{"unique_id":"u1"}', 200, {
    ["Set-Cookie"] = "TOKEN=tok123; Path=/", ["X-CSRF-Token"] = "csrf99",
  })
  sim.queue_http("/stat/device", DEVICES_JSON, 200)
  sim.queue_http("/rest/user", USERS_JSON, 200)
  sim.sent = {}
  sim.advance(5000)
  local st = sim.last_sent("UO_STATUS")
  t.ok(st ~= nil and st.id == 501 and st.params.STATE == "OFF", "child 501 notified before unbind")

  -- Parent-side unbind clears g_children even without UO_UNREGISTER.
  sim.call("OnBindingChanged", 1, "UNIFI_CONTROLLER", false, 501, 1)
  sim.queue_http("/stat/device", DEVICES_JSON, 200)
  sim.queue_http("/rest/user", USERS_JSON, 200)
  sim.sent = {}
  sim.advance(30000)
  t.eq(sim.last_sent("UO_STATUS"), nil, "unbound child 501 gets no UO_STATUS on next poll")
end)

t.test("unifi controller: poll reconciles GetBoundConsumerDevices after parent reload / dropped UO_REGISTER", function()
  local C4 = sim.C4
  local origBound = C4.GetBoundConsumerDevices
  C4.GetBoundConsumerDevices = function()
    return { [501] = "Outlet 1", ["502"] = "Outlet 2" }
  end
  local okLoad, err = pcall(function()
    local ok = sim.load_driver(CTRL_LUA, {
      xml = CTRL_XML,
      deviceId = 100,
      properties = {
        Host = "198.51.100.10", Port = "443", ["Controller Type"] = "Auto",
        Username = "admin", Password = "secret", Site = "default", ["Poll Interval Seconds"] = "30",
      },
    })
    t.ok(ok, "controller loaded: " .. tostring(sim.errors[1]))

    -- Simulate parent reload or dropped UO_REGISTER: g_children is empty, 501 and 502 are bound.
    sim.queue_http("/api/auth/login", '{"unique_id":"u1"}', 200, {
      ["Set-Cookie"] = "TOKEN=tok123; Path=/", ["X-CSRF-Token"] = "csrf99",
    })
    sim.queue_http("/stat/device", DEVICES_JSON, 200)
    sim.queue_http("/rest/user", USERS_JSON, 200)
    sim.sent = {}
    sim.advance(5000)

    local got501, got502 = false, false
    for _, m in ipairs(sim.sent) do
      if m.cmd == "UO_REFRESH" and m.id == 501 then got501 = true end
      if m.cmd == "UO_REFRESH" and m.id == 502 then got502 = true end
    end
    t.ok(got501 and got502, "poll asks both unregistered bound children to re-register")

    -- Child 501 responds with UO_REGISTER and immediately gets fresh OFF state (not UNKNOWN).
    sim.sent = {}
    sim.exec("UO_REGISTER", { CHILD_ID = "501", KEY = "dev1:1" })
    local st = sim.last_sent("UO_STATUS")
    t.ok(st ~= nil and st.id == 501 and st.params.STATE == "OFF" and st.params.PARENT_ID == "100",
         "child 501 receives immediate OFF status with PARENT_ID after re-registering")

    -- Next poll sends UO_STATUS directly to 501 without repeating UO_REFRESH,
    -- while still asking unregistered 502 to register.
    sim.queue_http("/stat/device", DEVICES_JSON, 200)
    sim.queue_http("/rest/user", USERS_JSON, 200)
    sim.sent = {}
    sim.advance(30000)
    local refresh501, refresh502, status501 = 0, 0, 0
    for _, m in ipairs(sim.sent) do
      if m.cmd == "UO_REFRESH" and m.id == 501 then refresh501 = refresh501 + 1 end
      if m.cmd == "UO_REFRESH" and m.id == 502 then refresh502 = refresh502 + 1 end
      if m.cmd == "UO_STATUS" and m.id == 501 then status501 = status501 + 1 end
    end
    t.eq(refresh501, 0, "registered child 501 is not sent UO_REFRESH again")
    t.eq(status501, 1, "registered child 501 gets UO_STATUS on next poll")
    t.eq(refresh502, 1, "still-unregistered child 502 is asked to register again")
  end)
  C4.GetBoundConsumerDevices = origBound
  t.ok(okLoad, tostring(err))
end)

-- ---------- 1.0.20: quick changes while the PDU still reports its old relay state ----------
-- Fake console: a PUT changes outlet_overrides at once; outlet_table follows lag_ms later.
local function with_console(start_on, lag_ms, fn)
  local con = { override = start_on, relay = start_on, puts = 0 }
  local get, put, post = C4.urlGet, C4.urlPut, C4.urlPost
  C4.urlPost = function(self, url, ...)
    sim.queue_http("/api/auth/login", '{"unique_id":"u1"}', 200, { ["Set-Cookie"] = "TOKEN=tok123; Path=/" })
    return post(self, url, ...)
  end
  C4.urlGet = function(self, url, ...)
    if string.find(url, "/stat/device", 1, true) then
      sim.queue_http("/stat/device", string.format('{"data":[{"_id":"dev1","model":"USPPDUP","name":"Rack PDU",' ..
        '"outlet_table":[{"index":1,"name":"Modem","relay_state":%s},{"index":2,"name":"AP","relay_state":true}],' ..
        '"outlet_overrides":[{"index":1,"name":"Modem","relay_state":%s},{"index":2,"name":"AP","relay_state":true}]}]}',
        tostring(con.relay), tostring(con.override)), 200)
    else
      sim.queue_http("/rest/user", '{"data":[]}', 200)
    end
    return get(self, url, ...)
  end
  C4.urlPut = function(self, url, body, ...)
    local want = nil
    for _, e in ipairs(sim.C4:JsonDecode(body).outlet_overrides) do
      if e.index == 1 then want = e.relay_state else t.eq(e.relay_state, true, "outlet 2 untouched") end
    end
    con.puts = con.puts + 1
    con.override = want
    C4:SetTimer(lag_ms, function() con.relay = want end)
    sim.queue_http("/rest/device/dev1", '{"meta":{"rc":"ok"}}', 200)
    return put(self, url, body, ...)
  end
  local ok, err = pcall(function()
    t.ok(sim.load_driver(CTRL_LUA, { xml = CTRL_XML, deviceId = 100, properties = {
      Host = "198.51.100.10", Port = "443", ["Controller Type"] = "Auto", Username = "admin",
      Password = "secret", Site = "default", ["Poll Interval Seconds"] = "30" } }), "loaded")
    sim.exec("UO_REGISTER", { CHILD_ID = "501", KEY = "dev1:1" })
    sim.advance(10000)
    fn(con)
  end)
  C4.urlGet, C4.urlPut, C4.urlPost = get, put, post
  if not ok then error(err, 0) end
end

local QUICK = {
  { "Off, On",              true,  { "OFF", "ON" },              true },
  { "On, Off",              false, { "ON", "OFF" },              false },
  { "Off, On, Off",         true,  { "OFF", "ON", "OFF" },       false },
  { "On, Off, On",          false, { "ON", "OFF", "ON" },        true },
  { "Toggle, Toggle (on)",  true,  { "TOGGLE", "TOGGLE" },       true },
  { "Toggle, Toggle (off)", false, { "TOGGLE", "TOGGLE" },       false },
}
for _, q in ipairs(QUICK) do
  t.test("unifi controller: quick " .. q[1] .. " ends as asked at every reporting delay", function()
    for _, lag in ipairs({ 0, 1000, 5000, 10000, 30000 }) do
      for _, gap in ipairs({ 0, 1000, 3000, 10000 }) do
        with_console(q[2], lag, function(con)
          for _, a in ipairs(q[3]) do
            sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = a })
            sim.advance(gap)
          end
          sim.advance(120000)
          local where = " (delay " .. lag .. " ms, gap " .. gap .. " ms)"
          t.eq(con.relay, q[4], "outlet" .. where)
          t.eq(sim.last_sent("UO_STATUS").params.STATE, q[4] and "ON" or "OFF", "child" .. where)
        end)
      end
    end
  end)
end

t.test("unifi controller: a command for the state the outlet already has still sends nothing", function()
  for _, on in ipairs({ true, false }) do
    with_console(on, 0, function(con)
      sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = on and "ON" or "OFF" })
      sim.advance(5000)
      t.eq(con.puts, 0, "no PUT")
    end)
  end
end)

t.test("unifi controller: UO_COMMAND rejects missing, empty and unknown ACTION without a write", function()
  local bad = {
    { "missing", nil },
    { "empty", "" },
    { "unknown", "PULSE" },
    { "trailing space", "ON " },
    { "leading space", " ON" },
    { "padded both sides", " OFF " },
    { "tab padded", "\tTOGGLE\t" },
    { "lowercase", "on" },
    { "mixed case", "On" },
    { "whitespace", " " },
  }
  for _, on in ipairs({ true, false }) do
    with_console(on, 0, function(con)
      for _, b in ipairs(bad) do
        local params = { KEY = "dev1:1" }
        if b[2] ~= nil then params.ACTION = b[2] end
        sim.exec("UO_COMMAND", params)
        sim.advance(5000)
        local where = " (" .. b[1] .. ", outlet " .. (on and "ON" or "OFF") .. ")"
        t.eq(con.puts, 0, "no PUT" .. where)
        t.eq(con.relay, on, "relay unchanged" .. where)
        t.eq(con.override, on, "setting unchanged" .. where)
        t.eq(sim.last_sent("UO_STATUS").params.STATE, on and "ON" or "OFF", "child state unchanged" .. where)
      end
      -- An explicit valid command after rejected ones still reaches the write path.
      sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = on and "OFF" or "ON" })
      sim.advance(1000)
      t.eq(con.puts, 1, "valid command after rejects sends one PUT")
      t.eq(con.override, not on, "valid command sets the opposite state")
    end)
  end
end)

-- ---------- 1.0.23: reported false relay_state must not fall through ----------
local function loadWithDevices(devicesJson)
  local ok = sim.load_driver(CTRL_LUA, {
    xml = CTRL_XML,
    deviceId = 100,
    properties = {
      Host = "198.51.100.10", Port = "443", ["Controller Type"] = "Auto",
      Username = "admin", Password = "secret", Site = "default", ["Poll Interval Seconds"] = "30",
    },
  })
  t.ok(ok, "controller loaded: " .. tostring(sim.errors[1]))
  sim.exec("UO_REGISTER", { CHILD_ID = "501", KEY = "dev1:1" })
  sim.queue_http("/api/auth/login", '{"unique_id":"u1"}', 200, { ["Set-Cookie"] = "TOKEN=tok123; Path=/" })
  sim.queue_http("/stat/device", devicesJson, 200)
  sim.sent = {}
  sim.advance(5000)
end

t.test("unifi controller: reported false in outlet_table wins over true override and On writes", function()
  local json = '{"meta":{"rc":"ok"},"data":[{' ..
    '"_id":"dev1","model":"USPPDUP","name":"Rack PDU","relay_state":true,' ..
    '"outlet_table":[{"index":1,"name":"NAS","relay_state":false},{"index":2,"name":"Modem","relay_state":true}],' ..
    '"outlet_overrides":[{"index":1,"name":"NAS","relay_state":true},{"index":2,"name":"Modem","relay_state":true}]' ..
  '}]}'
  loadWithDevices(json)
  t.ok(string.find(sim._store["Discovered Outlets"] or "", "dev1:1  Rack PDU / NAS (OFF)", 1, true) ~= nil,
       "reported false wins over true override in Discovered Outlets")
  local st = sim.last_sent("UO_STATUS")
  t.ok(st ~= nil and st.id == 501 and st.params.STATE == "OFF", "child 501 notified OFF")
  t.eq(sim.dvars["Outlet_dev1_1"], "0", "Outlet variable is 0")

  sim.http = {}
  sim.queue_http("/stat/device", json, 200)
  sim.queue_http("/rest/device/dev1", '{"meta":{"rc":"ok"}}', 200)
  sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "ON" })
  sim.advance(0)
  local put = nil
  for _, req in ipairs(sim.http) do
    if req.method == "PUT" then put = req end
  end
  t.ok(put ~= nil, "ON sends PUT instead of skipping as already ON")
  if put then
    local decoded = sim.C4:JsonDecode(put.body)
    local got = {}
    for _, e in ipairs(decoded.outlet_overrides) do got[e.index] = e.relay_state end
    t.eq(got[1], true, "PUT sets outlet 1 ON")
    t.eq(got[2], true, "PUT preserves outlet 2")
  end
end)

t.test("unifi controller: override setting is used only when outlet_table reports no state, and false override wins over device relay_state", function()
  local jsonTrue = '{"meta":{"rc":"ok"},"data":[{' ..
    '"_id":"dev1","model":"USPPDUP","name":"Rack PDU","relay_state":false,' ..
    '"outlet_table":[{"index":1,"name":"NAS"},{"index":2,"name":"Modem","relay_state":true}],' ..
    '"outlet_overrides":[{"index":1,"name":"NAS","relay_state":true},{"index":2,"name":"Modem","relay_state":true}]' ..
  '}]}'
  loadWithDevices(jsonTrue)
  t.ok(string.find(sim._store["Discovered Outlets"] or "", "dev1:1  Rack PDU / NAS (ON)", 1, true) ~= nil,
       "true override used when outlet_table omits relay_state")
  sim.http = {}
  sim.queue_http("/stat/device", jsonTrue, 200)
  sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "ON" })
  sim.advance(0)
  local puts = 0
  for _, req in ipairs(sim.http) do if req.method == "PUT" then puts = puts + 1 end end
  t.eq(puts, 0, "ON is skipped when no outlet_table state and override is already true")

  local jsonFalse = '{"meta":{"rc":"ok"},"data":[{' ..
    '"_id":"dev1","model":"USPPDUP","name":"Rack PDU","relay_state":true,' ..
    '"outlet_table":[{"index":1,"name":"NAS"},{"index":2,"name":"Modem","relay_state":true}],' ..
    '"outlet_overrides":[{"index":1,"name":"NAS","relay_state":false},{"index":2,"name":"Modem","relay_state":true}]' ..
  '}]}'
  loadWithDevices(jsonFalse)
  t.ok(string.find(sim._store["Discovered Outlets"] or "", "dev1:1  Rack PDU / NAS (OFF)", 1, true) ~= nil,
       "false override wins over device-level true relay_state")
  sim.http = {}
  sim.queue_http("/stat/device", jsonFalse, 200)
  sim.queue_http("/rest/device/dev1", '{"meta":{"rc":"ok"}}', 200)
  sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "ON" })
  sim.advance(0)
  puts = 0
  for _, req in ipairs(sim.http) do if req.method == "PUT" then puts = puts + 1 end end
  t.eq(puts, 1, "ON sends PUT when false override wins over true device relay_state")

  local jsonDevOnly = '{"meta":{"rc":"ok"},"data":[{' ..
    '"_id":"dev1","model":"USPPDUP","name":"Rack PDU","relay_state":true,' ..
    '"outlet_table":[{"index":1,"name":"NAS"},{"index":2,"name":"Modem","relay_state":true}]' ..
  '}]}'
  loadWithDevices(jsonDevOnly)
  t.ok(string.find(sim._store["Discovered Outlets"] or "", "dev1:1  Rack PDU / NAS (ON)", 1, true) ~= nil,
       "device-level relay_state used when neither outlet_table nor outlet_overrides reports it")
end)

-- ---------- TOGGLE inverts the shown state; the setting only within 60 s of our own write ----------
t.test("unifi controller: TOGGLE with table false, override true and no earlier write sends index 1 true", function()
  local json = '{"meta":{"rc":"ok"},"data":[{' ..
    '"_id":"dev1","model":"USPPDUP","name":"Rack PDU",' ..
    '"outlet_table":[{"index":1,"name":"NAS","relay_state":false},{"index":2,"name":"Modem","relay_state":true}],' ..
    '"outlet_overrides":[{"index":1,"name":"NAS","relay_state":true},{"index":2,"name":"Modem","relay_state":true}]' ..
  '}]}'
  loadWithDevices(json)
  sim.http = {}
  sim.queue_http("/stat/device", json, 200)
  sim.queue_http("/rest/device/dev1", '{"meta":{"rc":"ok"}}', 200)
  sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "TOGGLE" })
  sim.advance(0)
  local bodies = {}
  for _, req in ipairs(sim.http) do
    if req.method == "PUT" then bodies[#bodies + 1] = sim.C4:JsonDecode(req.body) end
  end
  t.eq(#bodies, 1, "exactly one PUT")
  if #bodies == 1 then
    local got = {}
    for _, e in ipairs(bodies[1].outlet_overrides) do got[e.index] = e.relay_state end
    t.eq(got[1], true, "PUT sets outlet 1 to true (inverts shown OFF)")
    t.eq(got[2], true, "PUT keeps outlet 2 true")
  end
end)

t.test("unifi controller: TOGGLE with table true, override false and no earlier write sends index 1 false", function()
  local json = '{"meta":{"rc":"ok"},"data":[{' ..
    '"_id":"dev1","model":"USPPDUP","name":"Rack PDU",' ..
    '"outlet_table":[{"index":1,"name":"NAS","relay_state":true},{"index":2,"name":"Modem","relay_state":true}],' ..
    '"outlet_overrides":[{"index":1,"name":"NAS","relay_state":false},{"index":2,"name":"Modem","relay_state":true}]' ..
  '}]}'
  loadWithDevices(json)
  sim.http = {}
  sim.queue_http("/stat/device", json, 200)
  sim.queue_http("/rest/device/dev1", '{"meta":{"rc":"ok"}}', 200)
  sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "TOGGLE" })
  sim.advance(0)
  local bodies = {}
  for _, req in ipairs(sim.http) do
    if req.method == "PUT" then bodies[#bodies + 1] = sim.C4:JsonDecode(req.body) end
  end
  t.eq(#bodies, 1, "exactly one PUT")
  if #bodies == 1 then
    local got = {}
    for _, e in ipairs(bodies[1].outlet_overrides) do got[e.index] = e.relay_state end
    t.eq(got[1], false, "PUT sets outlet 1 to false (inverts shown ON)")
  end
end)

t.test("unifi controller: TOGGLE 45 s after our own write inverts the setting, not the lagging table", function()
  with_console(false, 600000, function(con)
    sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "TOGGLE" })
    sim.advance(1000)
    t.eq(con.puts, 1, "first TOGGLE writes")
    t.eq(con.override, true, "first TOGGLE sets override true")
    sim.advance(45000)
    sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "TOGGLE" })
    sim.advance(1000)
    t.eq(con.puts, 2, "second TOGGLE writes")
    t.eq(con.override, false, "second TOGGLE inverts the setting to false")
  end)
end)

t.test("unifi controller: TOGGLE 90 s after our own write uses the shown state again and writes true", function()
  with_console(false, 600000, function(con)
    sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "ON" })
    sim.advance(1000)
    t.eq(con.puts, 1, "ON writes")
    t.eq(con.override, true, "ON sets override true")
    sim.advance(90000)
    sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "TOGGLE" })
    sim.advance(1000)
    t.eq(con.puts, 2, "TOGGLE writes")
    t.eq(con.override, true, "TOGGLE sends true again (shown OFF, write outside 60 s window)")
  end)
end)

t.test("unifi controller: a write to outlet 1 does not make TOGGLE on outlet 2 invert its setting", function()
  local json = '{"meta":{"rc":"ok"},"data":[{' ..
    '"_id":"dev1","model":"USPPDUP","name":"Rack PDU",' ..
    '"outlet_table":[{"index":1,"name":"NAS","relay_state":false},{"index":2,"name":"Modem","relay_state":false}],' ..
    '"outlet_overrides":[{"index":1,"name":"NAS","relay_state":false},{"index":2,"name":"Modem","relay_state":true}]' ..
  '}]}'
  loadWithDevices(json)
  sim.http = {}
  sim.queue_http("/stat/device", json, 200)
  sim.queue_http("/rest/device/dev1", '{"meta":{"rc":"ok"}}', 200)
  sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "ON" })
  sim.advance(0)
  sim.queue_http("/stat/device", json, 200)
  sim.queue_http("/rest/device/dev1", '{"meta":{"rc":"ok"}}', 200)
  sim.exec("UO_COMMAND", { KEY = "dev1:2", ACTION = "TOGGLE" })
  sim.advance(0)
  local bodies = {}
  for _, req in ipairs(sim.http) do
    if req.method == "PUT" then bodies[#bodies + 1] = sim.C4:JsonDecode(req.body) end
  end
  t.eq(#bodies, 2, "ON then TOGGLE each send one PUT")
  if #bodies == 2 then
    local got = {}
    for _, e in ipairs(bodies[2].outlet_overrides) do got[e.index] = e.relay_state end
    t.eq(got[2], true, "TOGGLE on outlet 2 sends index 2 true (shown OFF; outlet 1 write does not count)")
  end
end)

t.test("unifi controller: a failed PUT (HTTP 500) does not count as a write for TOGGLE", function()
  local json = '{"meta":{"rc":"ok"},"data":[{' ..
    '"_id":"dev1","model":"USPPDUP","name":"Rack PDU",' ..
    '"outlet_table":[{"index":1,"name":"NAS","relay_state":false},{"index":2,"name":"Modem","relay_state":true}],' ..
    '"outlet_overrides":[{"index":1,"name":"NAS","relay_state":true},{"index":2,"name":"Modem","relay_state":true}]' ..
  '}]}'
  loadWithDevices(json)
  sim.http = {}
  sim.queue_http("/stat/device", json, 200)
  sim.queue_http("/rest/device/dev1", '{"meta":{"rc":"error"}}', 500)
  sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "TOGGLE" })
  sim.advance(0)
  sim.queue_http("/stat/device", json, 200)
  sim.queue_http("/rest/device/dev1", '{"meta":{"rc":"ok"}}', 200)
  sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "TOGGLE" })
  sim.advance(0)
  local bodies = {}
  for _, req in ipairs(sim.http) do
    if req.method == "PUT" then bodies[#bodies + 1] = sim.C4:JsonDecode(req.body) end
  end
  t.eq(#bodies, 2, "two PUTs: the 500 one and the retry")
  if #bodies == 2 then
    local got = {}
    for _, e in ipairs(bodies[2].outlet_overrides) do got[e.index] = e.relay_state end
    t.eq(got[1], true, "second TOGGLE still sends index 1 true (shown OFF; failed PUT was not a write)")
  end
end)


-- ---------- 1.0.29: every API request has a 20 s deadline and a request generation ----------
local function loadControllerForApi()
  local ok = sim.load_driver(CTRL_LUA, {
    xml = CTRL_XML,
    deviceId = 100,
    properties = {
      Host = "198.51.100.10", Port = "443", ["Controller Type"] = "Auto",
      Username = "admin", Password = "secret", Site = "default", ["Poll Interval Seconds"] = "30",
    },
  })
  t.ok(ok, "controller loaded: " .. tostring(sim.errors[1]))
  sim.queue_http("/api/auth/login", '{"unique_id":"u1"}', 200, {
    ["Set-Cookie"] = "TOKEN=tok123; Path=/", ["X-CSRF-Token"] = "csrf99",
  })
  sim.queue_http("/stat/device", DEVICES_JSON, 200)
  sim.queue_http("/rest/user", USERS_JSON, 200)
  sim.advance(5000)
  t.eq(sim._store["Connection Status"], "Connected: 2 outlet(s)", "initial poll succeeded")
  sim.http = {}
  sim.http_cancels = {}
end

local function countRequests(method, pattern)
  local n = 0
  for _, req in ipairs(sim.http) do
    if req.method == method and string.find(req.url, pattern, 1, true) then n = n + 1 end
  end
  return n
end

t.test("unifi API deadline: timed-out refresh GET fails the write, advances the queue, and ignores its late reply", function()
  local C4 = sim.C4
  loadControllerForApi()
  local origGet = C4.urlGet
  local lateHandler, ticket
  C4.urlGet = function(self, url, headers, a, cb, opts)
    if not lateHandler and string.find(url, "/stat/device", 1, true) then
      lateHandler = cb
      local returned = origGet(self, url, headers, a, function() end, opts)
      ticket = returned
      return returned
    end
    return origGet(self, url, headers, a, cb, opts)
  end
  local ok, err = pcall(function()
    sim.queue_http("/stat/device", "", 200, nil, "__HANG__")
    sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "ON" })
    sim.advance(0)
    t.ok(lateHandler ~= nil, "refresh GET handler captured")
    t.eq(countRequests("PUT", "/rest/device/"), 0, "no PUT before the refresh GET deadline")

    -- Queue a second command and its replies while the first refresh GET is still hung.
    sim.queue_http("/stat/device", DEVICES_JSON, 200)
    sim.queue_http("/rest/device/dev1", '{"meta":{"rc":"ok"}}', 200)
    sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "ON" })
    sim.advance(19999)
    t.eq(sim._store["Connection Status"], "Connected: 2 outlet(s)", "still waiting before 20 s")
    t.eq(countRequests("PUT", "/rest/device/"), 0, "queued write waits behind the hung refresh GET")
    t.eq(#sim.http_cancels, 0, "no transfer cancelled before the deadline")
    sim.advance(1)
    t.eq(sim._store["Connection Status"], "Command failed: device read failed (request timed out after 20 s)",
         "refresh GET timeout fails the command with a visible reason")
    t.eq(#sim.http_cancels, 1, "timed-out refresh GET cancelled its in-flight transfer")
    t.eq(sim.http_cancels[1].ticket, ticket, "cancelled the ticket returned by urlGet")
    t.eq(countRequests("PUT", "/rest/device/"), 1, "queued write proceeds after the refresh GET deadline")
    t.eq(countRequests("GET", "/stat/device"), 2, "queued write issued its own refresh GET")

    -- A late reply with a new session cookie must not resume the abandoned write or change the session.
    lateHandler(nil, DEVICES_JSON, 200, { ["Set-Cookie"] = "TOKEN=late; Path=/" }, nil)
    t.eq(countRequests("PUT", "/rest/device/"), 1, "late refresh GET did not send the abandoned PUT")
    t.eq(sim._store["Connection Status"], "Command failed: device read failed (request timed out after 20 s)",
         "late refresh GET did not change status")

    sim.queue_http("/stat/device", DEVICES_JSON, 200)
    sim.queue_http("/rest/device/dev1", '{"meta":{"rc":"ok"}}', 200)
    sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "ON" })
    sim.advance(0)
    t.eq(countRequests("PUT", "/rest/device/"), 2, "next command proceeds after the timed-out GET")
    local dev = lastRequest("/stat/device")
    local cookie = (dev and dev.headers and dev.headers.Cookie) or ""
    t.ok(string.find(cookie, "TOKEN=tok123", 1, true) ~= nil and
         string.find(cookie, "TOKEN=late", 1, true) == nil,
         "late Set-Cookie was ignored: " .. cookie)
  end)
  C4.urlGet = origGet
  if not ok then error(err, 0) end
end)

t.test("unifi API deadline: timed-out PUT releases the queue and ignores its late reply", function()
  local C4 = sim.C4
  loadControllerForApi()
  local origPut = C4.urlPut
  local origCancel = C4.urlCancel
  local latePut, ticket, cancelSawStatus
  C4.urlPut = function(self, url, body, headers, a, cb, opts)
    if not latePut and string.find(url, "/rest/device/", 1, true) then
      latePut = cb
      local returned = origPut(self, url, body, headers, a, function() end, opts)
      ticket = returned
      return returned
    end
    return origPut(self, url, body, headers, a, cb, opts)
  end
  C4.urlCancel = function(self, t)
    cancelSawStatus = sim._store["Connection Status"]
    return origCancel(self, t)
  end
  local ok, err = pcall(function()
    sim.queue_http("/stat/device", DEVICES_JSON, 200)
    sim.queue_http("/rest/device/dev1", "", 200, nil, "__HANG__")
    sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "ON" })
    sim.advance(0)
    t.ok(latePut ~= nil, "PUT handler captured")

    -- Second command queues behind the busy first write.
    sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "ON" })
    sim.queue_http("/stat/device", DEVICES_JSON, 200)
    sim.queue_http("/rest/device/dev1", '{"meta":{"rc":"ok"}}', 200)
    sim.advance(19999)
    t.eq(countRequests("PUT", "/rest/device/"), 1, "queued write waits while the first PUT is in flight")
    t.eq(#sim.http_cancels, 0, "no transfer cancelled before the PUT deadline")
    sim.advance(1)
    t.eq(sim._store["Connection Status"], "Command failed: PUT request timed out after 20 s",
         "PUT timeout fails the command with a visible reason")
    t.eq(#sim.http_cancels, 1, "timed-out PUT cancelled its in-flight transfer")
    t.eq(sim.http_cancels[1].ticket, ticket, "cancelled the ticket returned by urlPut")
    t.eq(cancelSawStatus, "Connected: 2 outlet(s)", "urlCancel ran before the timeout failure callback")
    t.eq(countRequests("PUT", "/rest/device/"), 2, "queued write proceeds after the PUT deadline")

    -- A late PUT reply must not run the abandoned write's completion again.
    local timersBefore = #sim.timers
    latePut(nil, '{"meta":{"rc":"ok"}}', 200, { ["Set-Cookie"] = "TOKEN=late; Path=/" }, nil)
    t.eq(#sim.timers, timersBefore, "late PUT reply scheduled no extra work")
    t.eq(countRequests("PUT", "/rest/device/"), 2, "late PUT reply sent no extra write")

    sim.queue_http("/stat/device", DEVICES_JSON, 200)
    sim.queue_http("/rest/device/dev1", '{"meta":{"rc":"ok"}}', 200)
    sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "ON" })
    sim.advance(0)
    t.eq(countRequests("PUT", "/rest/device/"), 3, "next write after the late reply works")
    local dev = lastRequest("/stat/device")
    local cookie = (dev and dev.headers and dev.headers.Cookie) or ""
    t.ok(string.find(cookie, "TOKEN=tok123", 1, true) ~= nil and
         string.find(cookie, "TOKEN=late", 1, true) == nil,
         "late PUT Set-Cookie was ignored: " .. cookie)
  end)
  C4.urlPut = origPut
  C4.urlCancel = origCancel
  if not ok then error(err, 0) end
end)

t.test("unifi API deadline: timeout still settles when C4:urlCancel is unavailable", function()
  local C4 = sim.C4
  loadControllerForApi()
  local origCancel = C4.urlCancel
  C4.urlCancel = nil
  local ok, err = pcall(function()
    sim.queue_http("/stat/device", DEVICES_JSON, 200)
    sim.queue_http("/rest/device/dev1", "", 200, nil, "__HANG__")
    sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "ON" })
    sim.advance(0)
    sim.advance(20000)
    t.eq(sim._store["Connection Status"], "Command failed: PUT request timed out after 20 s",
         "PUT timeout still fails the command without urlCancel")
    t.eq(#sim.http_cancels, 0, "nothing recorded without urlCancel")
    sim.queue_http("/stat/device", DEVICES_JSON, 200)
    sim.queue_http("/rest/device/dev1", '{"meta":{"rc":"ok"}}', 200)
    sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "ON" })
    sim.advance(0)
    t.eq(countRequests("PUT", "/rest/device/"), 2, "write queue was released without urlCancel")
  end)
  C4.urlCancel = origCancel
  if not ok then error(err, 0) end
end)

t.test("unifi API settings change: in-flight request is cancelled and its late reply is ignored", function()
  local C4 = sim.C4
  loadControllerForApi()
  local origGet = C4.urlGet
  local lateHandler, ticket
  C4.urlGet = function(self, url, headers, a, cb, opts)
    if not lateHandler and string.find(url, "/stat/device", 1, true) then
      lateHandler = cb
      local returned = origGet(self, url, headers, a, function() end, opts)
      ticket = returned
      return returned
    end
    return origGet(self, url, headers, a, cb, opts)
  end
  local ok, err = pcall(function()
    sim.queue_http("/stat/device", "", 200, nil, "__HANG__")
    sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "ON" })
    sim.advance(0)
    t.ok(lateHandler ~= nil and ticket ~= nil, "in-flight API GET handler and ticket captured")
    sim.Properties.Host = "198.51.100.11"
    sim.call("OnPropertyChanged", "Host")
    t.eq(#sim.http_cancels, 1, "settings change cancelled the in-flight API GET")
    t.eq(sim.http_cancels[1].ticket, ticket, "cancelled the ticket returned by urlGet")
    t.eq(sim._store["Connection Status"], "Command failed: device read failed (settings changed)",
         "invalidated command settled and released the write queue")
    t.eq(countRequests("PUT", "/rest/device/"), 0, "cancelled command sent no PUT")

    lateHandler(nil, DEVICES_JSON, 200,
      { ["Set-Cookie"] = "TOKEN=late; Path=/", ["X-CSRF-Token"] = "late-csrf" }, nil)
    t.eq(sim._store["Connection Status"], "Command failed: device read failed (settings changed)",
         "late pre-change reply did not change status")
    t.eq(countRequests("PUT", "/rest/device/"), 0, "late pre-change reply resumed no write")

    sim.queue_http("/api/auth/login", '{"unique_id":"u2"}', 200,
      { ["Set-Cookie"] = "TOKEN=fresh-new; Path=/" })
    sim.queue_http("/stat/device", DEVICES_JSON, 200)
    sim.queue_http("/rest/user", USERS_JSON, 200)
    sim.advance(2000)
    t.eq(sim._store["Connection Status"], "Connected: 2 outlet(s)", "fresh settings poll succeeded")
    local dev = lastRequest("/stat/device")
    local cookie = (dev and dev.headers and dev.headers.Cookie) or ""
    t.ok(string.find(cookie, "TOKEN=fresh-new", 1, true) ~= nil and
         string.find(cookie, "TOKEN=late", 1, true) == nil,
         "late Set-Cookie was ignored: " .. cookie)
  end)
  C4.urlGet = origGet
  if not ok then error(err, 0) end
end)

t.test("unifi API deadline: a hung optional /rest/user GET times out without blocking the poll or writes", function()
  local ok = sim.load_driver(CTRL_LUA, {
    xml = CTRL_XML,
    deviceId = 100,
    properties = {
      Host = "198.51.100.10", Port = "443", ["Controller Type"] = "Auto",
      Username = "admin", Password = "secret", Site = "default", ["Poll Interval Seconds"] = "30",
    },
  })
  t.ok(ok, "controller loaded: " .. tostring(sim.errors[1]))
  sim.queue_http("/api/auth/login", '{"unique_id":"u1"}', 200, {
    ["Set-Cookie"] = "TOKEN=tok123; Path=/", ["X-CSRF-Token"] = "csrf99",
  })
  sim.queue_http("/stat/device", DEVICES_JSON, 200)
  sim.queue_http("/rest/user", "", 200, nil, "__HANG__")
  sim.advance(2000)
  t.ok(string.find(sim._store["Connection Status"] or "", "Connected", 1, true) == nil,
       "poll waits for the optional client list")
  sim.advance(19999)
  t.ok(string.find(sim._store["Connection Status"] or "", "Connected", 1, true) == nil,
       "not timed out before 20 s")
  sim.advance(1)
  t.eq(sim._store["Connection Status"], "Connected: 2 outlet(s)", "poll completes after /rest/user timeout")
  t.eq(sim.dvars.Online, "1", "Online set after /rest/user timeout")
  t.ok(string.find(sim._store["Discovered Outlets"] or "", "dev1:1  Rack PDU / aa:bb:cc:dd:ee:01 (OFF)", 1, true) ~= nil,
       "MAC display name kept when the client list times out")
  sim.http = {}
  sim.queue_http("/stat/device", DEVICES_JSON, 200)
  sim.queue_http("/rest/device/dev1", '{"meta":{"rc":"ok"}}', 200)
  sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "ON" })
  sim.advance(0)
  t.eq(countRequests("PUT", "/rest/device/"), 1, "write proceeds after the optional GET timeout")
end)


-- ---------- 1.0.29: stale data/path from before a settings change is never sent ----------
local function makeClientsStale()
  sim.C4:KillAllTimers()
  sim.now_ms = sim.now_ms + 600000
end

t.test("unifi API settings change: cancelling /rest/user during a write fails it without a stale PUT", function()
  loadControllerForApi()
  makeClientsStale()
  local ok, err = pcall(function()
    sim.queue_http("/stat/device", DEVICES_JSON, 200)
    sim.queue_http("/rest/user", "", 200, nil, "__HANG__")
    sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "ON" })
    sim.advance(0)
    t.eq(countRequests("GET", "/rest/user"), 1, "write refresh started /rest/user")
    t.eq(countRequests("PUT", "/rest/device/"), 0, "PUT waits for /rest/user")

    local restReq, restTicket
    for i, req in ipairs(sim.http) do
      if req.method == "GET" and string.find(req.url, "/rest/user", 1, true) then
        restReq, restTicket = req, i
      end
    end
    t.ok(restReq ~= nil and not restReq.completed, "old-site /rest/user is in flight")
    t.ok(restReq ~= nil and string.find(restReq.url, "/api/s/default/rest/user", 1, true) ~= nil,
         "request targets the old site")

    sim.Properties.Site = "lab"
    sim.call("OnPropertyChanged", "Site")
    t.eq(#sim.http_cancels, 1, "settings change cancelled the pending /rest/user")
    t.eq(sim.http_cancels[1].ticket, restTicket, "cancelled the ticket returned for /rest/user")
    t.eq(sim._store["Connection Status"], "Command failed: device read failed (settings changed)",
         "cancelled client fetch fails the write visibly")
    t.eq(countRequests("PUT", "/rest/device/"), 0, "no PUT built from the old device read")
    t.eq(countRequests("POST", "/api/auth/login"), 0, "no login starts before the next poll")

    sim.queue_http("/api/auth/login", '{"unique_id":"u2"}', 200,
      { ["Set-Cookie"] = "TOKEN=fresh-site; Path=/" })
    sim.queue_http("/stat/device", DEVICES_JSON, 200)
    sim.queue_http("/rest/user", USERS_JSON, 200)
    sim.advance(2000)
    t.eq(sim._store["Connection Status"], "Connected: 2 outlet(s)", "fresh settings poll succeeded")
    local dev = lastRequest("/stat/device")
    t.ok(dev ~= nil and string.find(dev.url,
           "https://198.51.100.10:443/proxy/network/api/s/lab/stat/device", 1, true) == 1,
         "fresh poll uses the new Site: " .. tostring(dev and dev.url))
    t.eq(countRequests("PUT", "/rest/device/"), 0, "no stale write is sent after the new poll")
  end)
  if not ok then error(err, 0) end
end)

t.test("unifi API settings change: cancelling /rest/user during a poll does not publish Connected from old data", function()
  loadControllerForApi()
  makeClientsStale()
  t.eq(sim.dvars.Online, "1", "initial Online is 1")
  local ok, err = pcall(function()
    sim.queue_http("/stat/device", DEVICES_JSON, 200)
    sim.queue_http("/rest/user", "", 200, nil, "__HANG__")
    sim.exec("UI_REFRESH")
    sim.advance(1000)
    t.eq(countRequests("GET", "/rest/user"), 1, "poll refresh started /rest/user")
    t.eq(#sim.http_cancels, 0, "old /rest/user still pending before the settings change")

    sim.Properties.Site = "lab"
    sim.call("OnPropertyChanged", "Site")
    t.eq(#sim.http_cancels, 1, "settings change cancelled the pending /rest/user")
    t.eq(sim._store["Connection Status"], "device read failed (settings changed)",
         "cancelled poll fails with settings changed, not Connected")
    t.eq(sim.dvars.Online, "0", "stopped poll sets Online to 0")
    local ui = sim.ui[#sim.ui] and sim.ui[#sim.ui][1] or ""
    t.ok(string.find(ui, '"online":false', 1, true) ~= nil,
         "last UI snapshot is offline: " .. ui)
    t.ok(string.find(ui, '"status":"Connected', 1, true) == nil,
         "last UI snapshot does not claim Connected: " .. ui)
  end)
  if not ok then error(err, 0) end
end)

local REAUTH_SETTINGS_CHANGES = {
  { name = "Site", prop = "Site", value = "lab",
    target = "https://198.51.100.10:443/proxy/network/api/s/lab/" },
  { name = "Host", prop = "Host", value = "198.51.100.11",
    target = "https://198.51.100.11:443/proxy/network/api/s/default/" },
}
for _, change in ipairs(REAUTH_SETTINGS_CHANGES) do
  t.test("unifi API settings change: changing " .. change.name .. " during 401 re-login does not retry the old PUT", function()
    loadControllerForApi()
    withLoginPostControl(function(held, gets)
      sim.queue_http("/stat/device", DEVICES_JSON, 200)
      sim.queue_http("/rest/device/dev1", '{"meta":{"rc":"error"}}', 401)
      sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "ON" })
      sim.advance(0)
      t.eq(countRequests("PUT", "/rest/device/"), 1, "initial PUT was attempted")
      t.eq(#held, 1, "HTTP 401 started a re-login")
      local priorGets = #gets
      t.ok(priorGets == 1 and string.find(gets[1].url, "/api/s/default/stat/device", 1, true) ~= nil,
           "initial refresh used the old settings: " .. tostring(gets[1] and gets[1].url))

      -- A second command waits behind the busy first write; it has not read anything at the change.
      sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "ON" })
      sim.Properties[change.prop] = change.value
      sim.call("OnPropertyChanged", change.prop)
      t.ok(string.find(sim._store["Connection Status"] or "", "Login cancelled: settings changed", 1, true) ~= nil,
           "in-flight re-login was cancelled: " .. tostring(sim._store["Connection Status"]))
      t.eq(#held, 1, "no login request until the fresh poll")
      t.eq(countRequests("PUT", "/rest/device/"), 1, "old PUT was not retried after the settings change")

      sim.advance(2000)
      t.eq(#held, 2, "fresh poll started the new-settings login")
      local wantHost = change.prop == "Host" and "198.51.100.11" or "198.51.100.10"
      t.ok(string.find(held[2].url, "https://" .. wantHost .. ":443/api/auth/login", 1, true) == 1,
           "fresh login targets the new settings: " .. held[2].url)

      deliverLogin(held[2], '{"unique_id":"u2"}', 200,
        { ["Set-Cookie"] = "TOKEN=fresh-reauth; Path=/" })
      t.eq(sim._store["Connection Status"], "Command failed: PUT settings changed",
           "stale 401 waiter fails the affected write visibly")
      t.eq(countRequests("PUT", "/rest/device/"), 1, "no request built from the old PUT path/body was sent")
      t.eq(#gets, priorGets + 2, "queued write and fresh poll both read devices under the new settings")
      for i = priorGets + 1, #gets do
        t.ok(string.find(gets[i].url, change.target, 1, true) == 1,
             "device read " .. i .. " targets the new settings: " .. gets[i].url)
        t.eq(gets[i].headers and gets[i].headers.Cookie, "TOKEN=fresh-reauth",
             "device read " .. i .. " uses only the fresh session")
      end
    end)
  end)
end

t.test("unifi API settings change: invalidating a pending write leaves the next queued write's fresh login running", function()
  loadControllerForApi()
  withLoginPostControl(function(held, gets)
    sim.queue_http("/stat/device", "", 200, nil, "__HANG__")
    sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "ON" })
    sim.advance(0)
    t.eq(#gets, 1, "first write has a refresh GET in flight")
    sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "ON" })
    t.eq(#gets, 1, "second write waits in the queue")

    sim.Properties.Host = "198.51.100.11"
    sim.call("OnPropertyChanged", "Host")
    t.eq(#sim.http_cancels, 1, "settings change cancelled only the old GET")
    t.eq(#held, 1, "queued write started one login under the new settings")
    t.ok(string.find(held[1].url, "https://198.51.100.11:443/api/auth/login", 1, true) == 1,
         "new login targets the new Host: " .. held[1].url)
    t.ok(string.find(sim._store["Connection Status"] or "", "Logging in (unifi_os)", 1, true) ~= nil,
         "new login stays in flight instead of being cancelled: " .. tostring(sim._store["Connection Status"]))
    t.ok(string.find(sim._store["Connection Status"] or "", "Login cancelled: settings changed", 1, true) == nil,
         "new login was not immediately cancelled")

    sim.queue_http("/stat/device", DEVICES_JSON, 200)
    sim.queue_http("/rest/user", USERS_JSON, 200)
    sim.queue_http("/rest/device/dev1", '{"meta":{"rc":"ok"}}', 200)
    deliverLogin(held[1], '{"unique_id":"u2"}', 200,
      { ["Set-Cookie"] = "TOKEN=fresh-order; Path=/" })
    t.eq(#held, 1, "no second login was needed for the queued write")
    t.eq(#gets, 2, "queued write issued its refresh after the fresh login")
    local g = gets[2]
    t.ok(string.find(g.url,
           "https://198.51.100.11:443/proxy/network/api/s/default/stat/device", 1, true) == 1,
         "queued write read targets the new Host: " .. g.url)
    t.eq(g.headers and g.headers.Cookie, "TOKEN=fresh-order", "queued write uses the fresh session")

    sim.advance(0)
    t.eq(countRequests("PUT", "/rest/device/"), 1, "queued write ran under the new settings")
    local put = lastRequest("/rest/device/")
    t.ok(put ~= nil and string.find(put.url,
           "https://198.51.100.11:443/proxy/network/api/s/default/rest/device/dev1", 1, true) == 1,
         "queued PUT targets the new Host: " .. tostring(put and put.url))
    t.eq(put and put.headers and put.headers.Cookie, "TOKEN=fresh-order", "queued PUT uses the fresh session")
  end)
end)

t.test("unifi API settings change: a failed new login still fails the old 401 waiter with settings changed", function()
  loadControllerForApi()
  withLoginPostControl(function(held)
    sim.queue_http("/stat/device", DEVICES_JSON, 200)
    sim.queue_http("/rest/device/dev1", '{"meta":{"rc":"error"}}', 401)
    sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "ON" })
    sim.advance(0)
    sim.Properties.Host = "198.51.100.11"
    sim.call("OnPropertyChanged", "Host")
    sim.advance(2000)
    t.eq(#held, 2, "fresh poll started the new-settings login")
    deliverLogin(held[2], "", 401)
    deliverLogin(held[3], "", 404)
    t.eq(sim._store["Connection Status"], "Command failed: PUT settings changed",
         "stale waiter reports the settings change, not the old 401")
  end)
end)

t.test("unifi API settings change: TOGGLE still inverts the setting after our own recent write", function()
  with_console(false, 600000, function(con)
    sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "TOGGLE" })
    sim.advance(1000)
    t.eq(con.override, true, "first TOGGLE sets override true")
    sim.Properties.Password = "s3cretpw"
    sim.call("OnPropertyChanged", "Password")
    sim.advance(3000)
    sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "TOGGLE" })
    sim.advance(1000)
    t.eq(con.puts, 2, "second TOGGLE writes")
    t.eq(con.override, false, "second TOGGLE inverts the setting while the table still lags")
  end)
end)

t.test("unifi API settings change: client names are dropped and fetched again", function()
  loadControllerForApi()
  sim.Properties.Site = "lab"
  sim.call("OnPropertyChanged", "Site")
  sim.queue_http("/api/auth/login", '{"unique_id":"u2"}', 200, { ["Set-Cookie"] = "TOKEN=fresh-site; Path=/" })
  sim.queue_http("/stat/device", DEVICES_JSON, 200)
  sim.queue_http("/rest/user", "", 500)
  sim.advance(2000)
  t.eq(countRequests("GET", "/api/s/lab/rest/user"), 1, "client list refetched within 10 minutes of the last one")
  t.ok(string.find(sim._store["Discovered Outlets"] or "", "dev1:1  Rack PDU / aa:bb:cc:dd:ee:01 (OFF)", 1, true) ~= nil,
       "old site's client name is not kept: " .. tostring(sim._store["Discovered Outlets"]))
end)

t.test("unifi driver destroy: cancels in-flight API transfer and timers and ignores a late API reply", function()
  local C4 = sim.C4
  loadControllerForApi()
  local origGet = C4.urlGet
  local lateHandler, ticket
  C4.urlGet = function(self, url, headers, a, cb, opts)
    if not lateHandler and string.find(url, "/stat/device", 1, true) then
      lateHandler = cb
      local returned = origGet(self, url, headers, a, function() end, opts)
      ticket = returned
      return returned
    end
    return origGet(self, url, headers, a, cb, opts)
  end
  local ok, err = pcall(function()
    sim.queue_http("/stat/device", "", 200, nil, "__HANG__")
    sim.exec("UO_COMMAND", { KEY = "dev1:1", ACTION = "ON" })
    sim.advance(0)
    t.ok(lateHandler ~= nil and ticket ~= nil, "in-flight API GET handler and ticket captured")
    local beforeStatus = sim._store["Connection Status"]
    local beforeHttp = #sim.http
    local activeTimers = 0
    for _, tm in ipairs(sim.timers) do
      if not tm.cancelled then activeTimers = activeTimers + 1 end
    end
    t.ok(activeTimers >= 2, "API deadline and poll timers are active before destroy: " .. activeTimers)

    sim.call("OnDriverDestroyed")
    t.eq(#sim.http_cancels, 1, "destroy cancelled the in-flight API transfer")
    t.eq(sim.http_cancels[1].ticket, ticket, "cancelled the ticket returned by urlGet")
    t.eq(sim.http[ticket].cancelled, true, "in-flight request is marked cancelled")
    for i, tm in ipairs(sim.timers) do
      t.ok(tm.cancelled == true, "no uncancelled timer remains after destroy (index " .. i .. ")")
    end

    lateHandler(nil, DEVICES_JSON, 200,
      { ["Set-Cookie"] = "TOKEN=late-destroy; Path=/", ["X-CSRF-Token"] = "late-csrf" }, nil)
    t.eq(sim._store["Connection Status"], beforeStatus, "late API reply after destroy did not change status")
    t.eq(#sim.http, beforeHttp, "late API reply after destroy sent no request")

    sim.advance(60000)
    t.eq(#sim.http, beforeHttp, "no request or timer work after destroy")
    t.eq(sim._store["Connection Status"], beforeStatus, "status unchanged after destroy")
    t.eq(countRequests("PUT", "/rest/device/"), 0, "the in-flight write never sent a PUT")
  end)
  C4.urlGet = origGet
  if not ok then error(err, 0) end
end)

t.finish("unifi")
