local sim = require("c4sim")
local t   = require("t")

local MRB_LUA = "drivers/media-remote-bridge-untested/driver.lua"
local MRB_XML = "drivers/media-remote-bridge-untested/driver.xml"

local AUTH_HDR = "Authorization: Bearer tok-mrb-123\r\n"

local function load_mrb(extraProps, before)
  local p = {
    ["Server Port"] = "8765",
    ["TLS Port"] = "8767",
    ["Server Token"] = "tok-mrb-123",
    ["Active Room"] = "Upstairs",
    ["Lock Room"] = "Off",
    ["Upstairs Device ID"] = "401",
    ["Downstairs Device ID"] = "402",
    ["Log Mode"] = "Off",
  }
  if extraProps then for k, v in pairs(extraProps) do p[k] = v end end
  local ok = sim.load_driver(MRB_LUA, {
    xml = MRB_XML,
    deviceId = 100,
    properties = p,
    before = function(s)
      s.set_device_vars(401, {
        ["1"] = { name = "CURRENT_VOLUME", value = "35" },
        ["2"] = { name = "IS_MUTED", value = "0" },
        ["3"] = { name = "POWER_STATE", value = "1" },
      })
      s.set_device_vars(402, {
        ["1"] = { name = "CURRENT_VOLUME", value = "20" },
        ["2"] = { name = "IS_MUTED", value = "1" },
        ["3"] = { name = "POWER_STATE", value = "0" },
      })
      if before then before(s) end
    end,
  })
  t.ok(ok, "mrb loaded: " .. tostring(sim.errors[1]))
  t.eq(#sim.errors, 0, "mrb init had no errors")
end

local nextHandle = 10
local function send_http(rawReq, chunked)
  nextHandle = nextHandle + 1
  local h = nextHandle
  if chunked then
    local mid = math.floor(#rawReq / 2)
    sim.call("OnServerDataIn", h, rawReq:sub(1, mid), "192.0.2.80", 50000)
    sim.call("OnServerDataIn", h, rawReq:sub(mid + 1), "192.0.2.80", 50000)
  else
    sim.call("OnServerDataIn", h, rawReq, "192.0.2.80", 50000)
  end
  local reply = sim.net.server_sent[#sim.net.server_sent]
  return reply and reply.data or "", h
end

t.test("media-remote-bridge: auth, chunked status, nowplaying TTL, toggle, volume, room switch", function()
  load_mrb()
  t.eq(sim.net.servers[8765], "tcp", "TCP server created on port 8765")

  -- Unauthorized request -> 401 and client closed.
  local r401, h1 = send_http("GET /v1/status HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
  t.ok(string.find(r401, "401 Unauthorized", 1, true) ~= nil, "missing token returns 401")
  t.eq(sim.net.server_closed[#sim.net.server_closed].handle, h1, "client connection closed after reply")

  -- Chunked authorized GET /v1/status returns Upstairs status and variables.
  local r200 = send_http("GET /v1/status HTTP/1.1\r\n" .. AUTH_HDR .. "\r\n", true)
  t.ok(string.find(r200, "200 OK", 1, true) ~= nil, "chunked status returns 200 OK")
  t.ok(string.find(r200, '"active_room":"Upstairs"', 1, true) ~= nil, "active_room Upstairs")
  t.ok(string.find(r200, '"volume":35', 1, true) ~= nil, "Upstairs volume 35")

  -- POST /v1/nowplaying sets fresh playing=true; toggle pauses and updates guess to false.
  local rNp = send_http("POST /v1/nowplaying?room=Upstairs&title=Track%201&artist=Band&app=Plex&playing=1 HTTP/1.1\r\n" .. AUTH_HDR .. "\r\n")
  t.ok(string.find(rNp, "200 OK", 1, true) ~= nil, "nowplaying accepted")

  sim.sent = {}
  send_http("POST /v1/command/toggle HTTP/1.1\r\n" .. AUTH_HDR .. "\r\n")
  local pauseCmd = sim.last_sent("PAUSE")
  t.ok(pauseCmd ~= nil and pauseCmd.id == 401, "toggle with playing=1 sends PAUSE to Upstairs (401)")

  -- Advance past NOWPLAYING_MAX_AGE (45s) so nowplaying expires and toggle uses playGuess (false -> PLAY).
  sim.advance(46000)
  sim.sent = {}
  send_http("POST /v1/command/toggle HTTP/1.1\r\n" .. AUTH_HDR .. "\r\n")
  local playCmd = sim.last_sent("PLAY")
  t.ok(playCmd ~= nil and playCmd.id == 401, "toggle after TTL expiry uses tracked guess -> PLAY")

  -- Volume set valid (60) vs out of range (150).
  sim.sent = {}
  send_http("POST /v1/command/volume_set?level=60 HTTP/1.1\r\n" .. AUTH_HDR .. "\r\n")
  local volCmd = sim.last_sent("SET_VOLUME_LEVEL")
  t.ok(volCmd ~= nil and volCmd.id == 401 and volCmd.params.LEVEL == 60, "volume_set 60 sent to 401")

  local rBadVol = send_http("POST /v1/command/volume_set?level=150 HTTP/1.1\r\n" .. AUTH_HDR .. "\r\n")
  t.ok(string.find(rBadVol, "400 Bad Request", 1, true) ~= nil, "volume_set 150 returns 400")

  -- Switch active room to Downstairs and send next -> SKIP_FWD to 402.
  send_http("POST /v1/command/set_active_room?room=Downstairs HTTP/1.1\r\n" .. AUTH_HDR .. "\r\n")
  t.eq(sim._store["Active Room"], "Downstairs", "Active Room switched to Downstairs")
  sim.sent = {}
  send_http("POST /v1/command/next HTTP/1.1\r\n" .. AUTH_HDR .. "\r\n")
  local nextCmd = sim.last_sent("SKIP_FWD")
  t.ok(nextCmd ~= nil and nextCmd.id == 402, "next sends SKIP_FWD to Downstairs (402)")

  -- Oversized payload (> 16384 bytes) returns 413.
  local r413 = send_http("GET /v1/status HTTP/1.1\r\nX-Pad: " .. string.rep("A", 16500) .. "\r\n\r\n")
  t.ok(string.find(r413, "413 Payload Too Large", 1, true) ~= nil, "oversized request returns 413")
end)

t.test("media-remote-bridge: Lock Room prevents room switching", function()
  load_mrb({ ["Lock Room"] = "On" })
  local rLock = send_http("POST /v1/command/set_active_room?room=Downstairs HTTP/1.1\r\n" .. AUTH_HDR .. "\r\n")
  t.ok(string.find(rLock, "400 Bad Request", 1, true) ~= nil, "locked room rejects set_active_room")
  t.eq(sim._store["Active Room"], "Upstairs", "Active Room remains Upstairs")
end)

-- ---- TLS listener. The simulator records CreateTLSServer; it does not prove a real handshake. ----

local STATUS_REQ = "GET /v1/status HTTP/1.1\r\n" .. AUTH_HDR .. "\r\n"
local NO_TOKEN_REQ = "GET /v1/status HTTP/1.1\r\n\r\n"
local FINGERPRINT = "^" .. string.rep("%x%x:", 31) .. "%x%x$"

local function prop(name) return tostring(sim._store[name]) end
local function has(text, part) return string.find(text, part, 1, true) ~= nil end

-- Sends one request as the Director does for a server with this identifier.
local function send_to(identifier, rawReq)
  nextHandle = nextHandle + 1
  local before = #sim.net.server_sent
  sim.call("OnServerDataIn", nextHandle, rawReq, "192.0.2.80", 50000, identifier)
  t.eq(#sim.net.server_sent, before + 1, "one reply on " .. identifier)
  t.eq(sim.net.server_closed[#sim.net.server_closed].handle, nextHandle, "connection closed on " .. identifier)
  return sim.net.server_sent[#sim.net.server_sent].data
end

local function set_prop(name, value)
  sim._store[name] = value
  sim.call("OnPropertyChanged", name)
end

local function action(name) sim.call("ExecuteCommand", "LUA_ACTION", { ACTION = name }) end

-- Replaces C4 functions while fn runs.
local function with_c4(overrides, fn)
  local saved = {}
  for k, v in pairs(overrides) do saved[k] = rawget(C4, k); rawset(C4, k, v) end
  local ok, err = pcall(fn)
  for k in pairs(overrides) do rawset(C4, k, saved[k]) end
  if not ok then error(err, 0) end
end

-- Runs fn with every server call recorded as "create 8765", "create-tls 8767", "destroy 8767", "destroy all".
local function server_calls(fn)
  local calls = {}
  local create, createTls, destroy = C4.CreateServer, C4.CreateTLSServer, C4.DestroyServer
  with_c4({
    CreateServer = function(self, port, ...) calls[#calls + 1] = "create " .. port return create(self, port, ...) end,
    CreateTLSServer = function(self, port, ...)
      calls[#calls + 1] = "create-tls " .. port
      return createTls(self, port, ...)
    end,
    DestroyServer = function(self, port) calls[#calls + 1] = "destroy " .. (port or "all") return destroy(self, port) end,
  }, fn)
  return table.concat(calls, ", ")
end

local function plain_still_answers(what)
  t.eq(sim.net.servers[8765], "tcp", what .. ": plain listener is up")
  t.eq(prop("Status"), "Listening on port 8765", what .. ": Status")
  t.ok(has(send_to("plain", STATUS_REQ), "200 OK"), what .. ": plain answers")
end

local function no_key_shown(what)
  for _, list in ipairs({ sim.prints, sim.logs }) do
    for _, line in ipairs(list) do
      t.ok(not has(tostring(line), "sim-key") and not has(tostring(line), "PRIVATE KEY"), what .. ": key not logged")
    end
  end
  for name, value in pairs(sim._store) do
    t.ok(not has(tostring(value), "sim-key") and not has(tostring(value), "PRIVATE KEY"),
      what .. ": key not in property " .. name)
  end
end

t.test("media-remote-bridge TLS: both listeners start with the documented arguments", function()
  load_mrb({ ["Log Mode"] = "Print and Log" })
  t.eq(sim.net.servers[8765], "tcp", "plain listener")
  t.eq(sim.net.servers[8767], "tls", "TLS listener")
  local plain, tls = sim.net.server_args[8765], sim.net.server_args[8767]
  t.eq(plain.delimiter, "", "plain: no delimiter")
  t.eq(plain.useUDP, false, "plain: TCP")
  t.eq(plain.identifier, "plain", "plain: identifier")
  t.eq(tls.delimiter, "", "TLS: no delimiter")
  t.eq(tls.options, 0, "TLS: default options")
  t.eq(tls.verifyMode, 1, "TLS: no client certificate")
  t.eq(tls.cipherList, "", "TLS: default ciphers")
  t.ok(has(tls.certificate, "BEGIN CERTIFICATE") and not has(tls.certificate, "PRIVATE"), "TLS: certificate")
  t.ok(has(tls.privateKey, "PRIVATE KEY") and not has(tls.privateKey, "CERTIFICATE"), "TLS: private key")
  t.eq(tls.password, "", "TLS: no password")
  t.eq(tls.chain, "", "TLS: no chain")
  t.eq(tls.identifier, "tls", "TLS: identifier")
  t.eq(prop("Status"), "Listening on port 8765", "Status")
  t.eq(prop("TLS Status"), "Listening on port 8767", "TLS Status")
  t.ok(prop("TLS Fingerprint"):match(FINGERPRINT) and not prop("TLS Fingerprint"):match("%l"),
    "fingerprint in the openssl format: " .. prop("TLS Fingerprint"))
  action("LogStatus")
  no_key_shown("normal start")
end)

t.test("media-remote-bridge TLS: same replies and token check on both listeners", function()
  load_mrb()
  t.eq(send_to("tls", STATUS_REQ), send_to("plain", STATUS_REQ), "status reply")
  local refused = send_to("tls", NO_TOKEN_REQ)
  t.ok(has(refused, "401 Unauthorized"), "TLS request without a token is refused")
  t.ok(not has(refused, "active_room"), "the refusal shows no state")
  t.eq(refused, send_to("plain", NO_TOKEN_REQ), "401 reply")
  t.ok(has(send_to("tls", "GET /v1/status HTTP/1.1\r\nAuthorization: Bearer wrong\r\n\r\n"), "401"), "wrong token")
  sim.sent = {}
  send_to("tls", "POST /v1/command/next HTTP/1.1\r\n\r\n")
  t.eq(#sim.sent, 0, "a command without a token does nothing")
  send_to("tls", "POST /v1/command/next HTTP/1.1\r\n" .. AUTH_HDR .. "\r\n")
  t.eq(sim.last_sent("SKIP_FWD").id, 401, "a command over TLS works")
end)

t.test("media-remote-bridge TLS: the certificate is saved encrypted and reused", function()
  load_mrb()
  local fingerprint, args = prop("TLS Fingerprint"), sim.net.server_args[8767]
  local saved = sim.persist
  local found = 0
  for name, value in pairs(saved) do
    if has(tostring(value), "PRIVATE KEY") then
      found = found + 1
      t.eq(sim.persist_encrypted[name], true, "the key is saved encrypted")
    end
  end
  t.eq(found, 1, "the key is saved once")

  local encrypted = sim.persist_encrypted
  load_mrb(nil, function(s) s.persist, s.persist_encrypted = saved, encrypted end)
  t.eq(prop("TLS Fingerprint"), fingerprint, "same fingerprint after a reload")
  t.eq(sim.net.server_args[8767].certificate, args.certificate, "same certificate after a reload")
  t.eq(sim.net.server_args[8767].privateKey, args.privateKey, "same key after a reload")
  action("RestartServer")
  t.eq(prop("TLS Fingerprint"), fingerprint, "same fingerprint after Restart Server")
end)

t.test("media-remote-bridge TLS: a damaged saved certificate is never replaced silently", function()
  load_mrb(nil, function(s) s.persist["TLS Identity"] = "damaged" end)
  t.eq(sim.persist["TLS Identity"], "damaged", "not overwritten")
  t.eq(sim.net.servers[8767], nil, "TLS is off")
  t.ok(has(prop("TLS Status"), "run New TLS Certificate"), prop("TLS Status"))
  plain_still_answers("damaged certificate")
  action("NewTLSCertificate")
  t.eq(prop("TLS Status"), "Listening on port 8767", "the action repairs it")
end)

t.test("media-remote-bridge TLS: New TLS Certificate replaces it and leaves plain alone", function()
  load_mrb()
  local old = prop("TLS Fingerprint")
  t.eq(server_calls(function() action("NewTLSCertificate") end), "destroy 8767, create-tls 8767", "only TLS restarts")
  t.ok(prop("TLS Fingerprint") ~= old and prop("TLS Fingerprint"):match(FINGERPRINT), "new fingerprint")
  t.eq(prop("TLS Status"), "Listening on port 8767", "TLS Status")
  local new, saved, encrypted = prop("TLS Fingerprint"), sim.persist, sim.persist_encrypted
  no_key_shown("new certificate")

  package.loaded["openssl"], sim.no_openssl = nil, true
  t.eq(server_calls(function() action("NewTLSCertificate") end), "", "a failed renewal restarts nothing")
  t.eq(prop("TLS Fingerprint"), new, "a failed renewal keeps the certificate")
  t.ok(has(prop("TLS Status"), "New certificate failed"), prop("TLS Status"))
  t.eq(sim.net.servers[8767], "tls", "TLS is still up")

  load_mrb(nil, function(s) s.persist, s.persist_encrypted = saved, encrypted end)
  t.eq(prop("TLS Fingerprint"), new, "the new one is reused after a reload")
end)

t.test("media-remote-bridge TLS: every TLS failure leaves plain answering", function()
  local key_in_error = "bad key -----BEGIN " .. "PRIVATE KEY----- sim-key-0"
  local cases = {
    { "openssl missing", {}, "openssl", function(s) s.no_openssl = true end },
    { "certificate creation returns nil", {}, "no entropy", function()
      package.loaded["openssl"] = { pkey = { new = function() return nil, "no entropy" end } }
    end },
    { "certificate creation raises", {}, "boom", function()
      package.loaded["openssl"] = { pkey = { new = function() error("boom") end } }
    end },
    { "saving raises", { PersistSetValue = function() error("db is locked") end }, "db is locked" },
    { "CreateTLSServer missing", { CreateTLSServer = false }, "CreateTLSServer" },
    { "CreateTLSServer returns false", { CreateTLSServer = function() return false, "port in use" end }, "port in use" },
    { "CreateTLSServer raises", { CreateTLSServer = function() error("tls broke") end }, "tls broke" },
    { "error text with a key", { CreateTLSServer = function() return false, key_in_error end }, "bad key (PEM removed)" },
  }
  for _, c in ipairs(cases) do
    with_c4(c[2], function()
      load_mrb({ ["Log Mode"] = "Print and Log" }, c[4])
      t.eq(sim.net.servers[8767], nil, c[1] .. ": no TLS listener")
      t.ok(prop("TLS Status"):find("^Failed") and has(prop("TLS Status"), c[3]), c[1] .. ": " .. prop("TLS Status"))
      plain_still_answers(c[1])
      no_key_shown(c[1])
    end)
  end
end)

t.test("media-remote-bridge TLS: a plain failure is reported and TLS still starts", function()
  for _, c in ipairs({
    { "returns false", function() return false, "port in use" end },
    { "raises", function() error("port in use") end },
  }) do
    with_c4({ CreateServer = c[2] }, function()
      load_mrb()
      t.ok(has(prop("Status"), "Server failed on port 8765") and has(prop("Status"), "port in use"),
        "CreateServer " .. c[1] .. ": " .. prop("Status"))
      t.eq(prop("TLS Status"), "Listening on port 8767", "TLS Status")
      t.ok(has(send_to("tls", STATUS_REQ), "200 OK"), "TLS answers")
    end)
  end
end)

t.test("media-remote-bridge TLS: a port change or port 0 touches only that listener", function()
  load_mrb()
  t.eq(server_calls(function() set_prop("TLS Port", "9443") end), "destroy 8767, create-tls 9443", "TLS port changed")
  t.eq(server_calls(function() set_prop("Server Port", "9080") end), "destroy 8765, create 9080", "plain port changed")
  t.eq(server_calls(function() set_prop("Server Port", "0") end), "destroy 9080", "plain port 0")
  t.eq(prop("Status"), "Server disabled (port 0)", "Status")
  t.eq(sim.net.servers[9443], "tls", "TLS stays up without plain")
  t.eq(server_calls(function() set_prop("Server Port", "8765") end), "create 8765", "plain back on")
  t.eq(server_calls(function() set_prop("TLS Port", "0") end), "destroy 9443", "TLS port 0")
  t.eq(prop("TLS Status"), "Off (port 0)", "TLS Status")
  plain_still_answers("TLS port 0")

  load_mrb({ ["TLS Port"] = "0" })
  t.eq(next(sim.persist), nil, "no certificate is made while TLS is off")
  load_mrb({ ["Server Port"] = "0" })
  t.eq(sim.net.servers[8765], nil, "plain off from the start")
  t.eq(sim.net.servers[8767], "tls", "TLS on from the start")
end)

t.test("media-remote-bridge TLS: one port for both keeps plain and says so", function()
  load_mrb()
  set_prop("TLS Port", "8765")
  t.eq(prop("TLS Status"), "Off: TLS Port is the same as Server Port", "TLS Status")
  plain_still_answers("TLS moved to the plain port")
  set_prop("TLS Port", "8767")
  set_prop("Server Port", "8767")
  t.eq(sim.net.servers[8767], "tcp", "plain takes the port")
  t.eq(prop("TLS Status"), "Off: TLS Port is the same as Server Port", "TLS Status")
  set_prop("Server Port", "8765")
  t.eq(prop("TLS Status"), "Listening on port 8767", "TLS comes back when the ports differ again")
  plain_still_answers("ports differ again")
end)

t.finish("media-remote-bridge")
