-- LAN security settings: bridge tokens (Roborock, SmartHQ), HTTPS rules (Shield) and certificate
-- checks (UniFi). Every setting is off or blank by default, so an updated driver behaves as before
-- until it is configured. Run: python tools/c4sim/run.py test lan_auth
local sim = require("c4sim")
local t = require("t")

local ROBOROCK = "drivers/roborock/driver"
local SMARTHQ = "drivers/smarthq-bridge/driver"
local SHIELD = "drivers/shield-tv-bridge/driver"
local UNIFI = "drivers/unifi-controller/UniFi_Controller_driver"

local function load(base, props)
  local ok = sim.load_driver(base .. ".lua", { xml = base .. ".xml", deviceId = 100, properties = props })
  t.ok(ok, "load: " .. tostring(sim.errors[1]))
end

local function set(name, value)
  sim.env.Properties[name] = value
  sim.call("OnPropertyChanged", name)
end

-- Requests (from index `from`) whose URL contains `part`.
local function requests(part, from)
  local out = {}
  for i = from or 1, #sim.http do
    if sim.http[i].url:find(part, 1, true) then out[#out + 1] = sim.http[i] end
  end
  return out
end

local function last(part)
  local list = requests(part)
  t.ok(#list > 0, "no request for " .. part)
  return list[#list]
end

local function auth(req) return (req.headers or {})["Authorization"] end

local function xml_property(base, name)
  local f = assert(io.open(base .. ".xml", "rb"))
  local xml = f:read("*a")
  f:close()
  for block in xml:gmatch("<property>(.-)</property>") do
    if block:match("<name>%s*(.-)%s*</name>") == name then return block end
  end
  return nil
end

t.test("token and TLS properties: masked tokens, blank or Off by default", function()
  for _, base in ipairs({ ROBOROCK, SMARTHQ }) do
    local block = xml_property(base, "Bridge Token")
    t.ok(block ~= nil, base .. " has Bridge Token")
    t.ok(block:find("<type>STRING</type>", 1, true), "STRING, never PASSWORD")
    t.ok(block:find("<password>true</password>", 1, true), "masked")
    t.ok(block:match("<default>%s*</default>") or block:find("<default/>", 1, true), "blank default")
  end
  for base, name in pairs({ [SHIELD] = "Require HTTPS", [UNIFI] = "Verify Certificate" }) do
    local block = xml_property(base, name)
    t.ok(block ~= nil, base .. " has " .. name)
    t.eq(block:match("<default>%s*(.-)%s*</default>"), "Off", name .. " default")
  end
end)

t.test("roborock: no token sends no Authorization header; a token goes on poll and command", function()
  load(ROBOROCK, { ["Bridge Host"] = "bridge.test" })
  sim.queue_http("/state", '{"state":"charging","battery":100,"error":"none","rooms":[]}', 200)
  sim.advance(2000)
  t.eq(auth(last("/state")), nil, "no header without a token")

  local token = "tok" .. tostring(os.time())
  local n = #sim.http
  sim.queue_http("/state", '{"state":"charging","battery":100,"error":"none","rooms":[]}', 200)
  set("Bridge Token", "  " .. token .. " ")
  sim.advance(2000)
  t.ok(#requests("/state", n + 1) > 0, "a token change polls again")
  t.eq(auth(last("/state")), "Bearer " .. token, "poll header")

  sim.queue_http("/command", '{"ok":true}', 202)
  sim.exec("UI_START", {})
  sim.advance(0)
  local post = last("/command")
  t.eq(auth(post), "Bearer " .. token, "command header")
  t.eq(post.headers["Content-Type"], "application/json", "command content type")
end)

t.test("roborock: a 401 names the token, not an unreachable bridge", function()
  load(ROBOROCK, { ["Bridge Host"] = "bridge.test" })
  sim.queue_http("/state", '{"error":"unauthorized"}', 401)
  sim.advance(2000)
  t.eq(sim._store["Status"], "Bridge refused the token (check Bridge Token)")
end)

t.test("smarthq: token on inventory and hood write, none when blank, 401 is named", function()
  load(SMARTHQ, { Host = "bridge.test", ["Auto Create Children"] = "Off" })
  sim.queue_http("/inventory", "[]", 200)
  sim.exec("REFRESH_NOW", {})
  sim.advance(0)
  t.eq(auth(last("/inventory")), nil, "no header without a token")

  local token = "tok" .. tostring(os.time())
  sim.queue_http("/inventory", '{"error":"unauthorized"}', 401)
  set("Bridge Token", token)
  sim.advance(2000)
  t.eq(auth(last("/inventory")), "Bearer " .. token, "poll header")
  t.ok(tostring(sim._store["Status"]):find("Bridge refused the token", 1, true), sim._store["Status"])

  sim.exec("SH_REGISTER", { CHILD_ID = "202", APPLIANCE_ID = "app-hood", KIND = "hood" })
  sim.queue_http("/command", '{"online":true,"light_level":"HIGH"}', 200)
  sim.exec("SH_HOOD_CMD", { CHILD_ID = "202", LEVEL = "on" })
  sim.advance(0)
  local post = last("/command")
  t.eq(auth(post), "Bearer " .. token, "write header")
  t.eq(post.headers["Content-Type"], "application/json", "write content type")
end)

local function shield(url, extra)
  local props = { ["Bridge URL"] = url, ["Bridge Token"] = "shield-test" }
  for k, v in pairs(extra or {}) do props[k] = v end
  load(SHIELD, props)
  sim.advance(4000)
  sim.call("ReceivedFromProxy", 5001, "HOME", {})
  sim.advance(1000)
end

local function verified(req)
  local o = req.options
  return type(o) == "table" and o.ssl_verify_peer == true and o.ssl_verify_host == true
end

t.test("shield: an https Bridge URL turns certificate checks on for every call with the token", function()
  shield("https://bridge.test")
  for _, part in ipairs({ "/v1/status", "/v1/shields", "/v1/key" }) do
    local req = last(part)
    t.ok(verified(req), part .. " verifies the certificate")
    t.eq(auth(req), "Bearer shield-test", part)
  end
end)

t.test("shield: an http Bridge URL works as before while Require HTTPS is Off", function()
  shield("http://bridge.test:8790")
  for _, part in ipairs({ "/v1/status", "/v1/shields", "/v1/key" }) do
    local req = last(part)
    t.eq(auth(req), "Bearer shield-test", part)
    t.eq(next(req.options or {}), nil, part .. " no TLS options")
  end
end)

t.test("shield: Require HTTPS never sends the token to an http URL", function()
  shield("http://bridge.test:8790", { ["Require HTTPS"] = "On" })
  for _, req in ipairs(sim.http) do
    t.eq(auth(req), nil, "token sent to " .. req.url)
  end
  t.eq(#requests("/v1/"), 0, "no bridge call at all")

  set("Bridge URL", "HTTPS://bridge.test")
  sim.advance(4000)
  t.eq(auth(last("/v1/status")), "Bearer shield-test", "https is sent")
end)

-- The cover-art thumbnail is fetched without the token, from a path the status reply names.
local function shield_art(url)
  load(SHIELD, { ["Bridge URL"] = url, ["Bridge Token"] = "shield-test" })
  sim.queue_http("/v1/status", '{"awake":true,"app":"com.plexapp.android","art":"/art/abc"}', 200)
  sim.advance(4000)
  return last("/art/abc?w=")
end

t.test("shield: the cover-art request gets the same certificate checks on an https Bridge URL", function()
  local req = shield_art("https://bridge.test")
  t.ok(verified(req), "/art/ verifies the certificate")
  t.eq(auth(req), nil, "no token on /art/")
end)

t.test("shield: the cover-art request to an http Bridge URL has no TLS options", function()
  t.eq(next(shield_art("http://bridge.test:8790").options or {}), nil, "no TLS options")
end)

local function unifi(extra)
  local props = { Host = "unifi.test", Username = "u", Password = "p" }
  for k, v in pairs(extra or {}) do props[k] = v end
  load(UNIFI, props)
  sim.queue_http("/api/auth/login", "{}", 200, { ["Set-Cookie"] = "TOKEN=abc; Path=/" })
  sim.queue_http("/stat/device", '{"meta":{"rc":"ok"},"data":[]}', 200)
  sim.advance(5000)
end

t.test("unifi: Verify Certificate Off keeps the options the live driver uses", function()
  unifi()
  for _, part in ipairs({ "/api/auth/login", "/stat/device" }) do
    local o = last(part).options
    t.eq(o.ssl_verifypeer, 0, part)
    t.eq(o.ssl_verifyhost, 0, part)
    t.eq(o.ssl_verify_peer, nil, part)
  end
end)

t.test("unifi: Verify Certificate On checks the certificate on login and API calls", function()
  unifi({ ["Verify Certificate"] = "On" })
  for _, part in ipairs({ "/api/auth/login", "/stat/device" }) do
    local req = last(part)
    t.ok(verified(req), part .. " verifies")
    t.ok(req.options.ssl_verifypeer ~= 0 and req.options.ssl_verifyhost ~= 0, part .. " no 0 left")
  end
end)

t.test("unifi: the cookie-jar login retry keeps the chosen certificate setting", function()
  load(UNIFI, { Host = "unifi.test", Username = "u", Password = "p", ["Verify Certificate"] = "On",
    ["Controller Type"] = "UniFi OS" })
  sim.queue_http("/api/auth/login", "{}", 200)
  sim.queue_http("/api/auth/login", "{}", 200)
  sim.advance(5000)
  local logins = requests("/api/auth/login")
  t.eq(#logins, 2, "two login tries")
  t.ok(verified(logins[2]) and logins[2].options.cookies_enable == true, "jar try verifies")
end)

t.test("unifi: changing Verify Certificate logs in again with the new setting", function()
  unifi()
  local n = #sim.http
  sim.queue_http("/api/auth/login", "{}", 200, { ["Set-Cookie"] = "TOKEN=abc; Path=/" })
  set("Verify Certificate", "On")
  sim.advance(3000)
  local again = requests("/api/auth/login", n + 1)
  t.ok(#again > 0, "logs in again")
  t.ok(verified(again[1]), "with verification")
end)

t.finish("lan_auth")
