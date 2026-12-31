-- Checks the simulator's own stubs (JSON, Base64, url*, net). No driver involved.
local sim = require("c4sim")
local t = require("t")
local C4 = sim.C4

t.test("JSON round-trips nested data and escapes strings", function()
  sim.reset()
  local src = { name = 'a "q"\n', list = { 1, 2.5, true }, empty = {} }
  local text = C4:JsonEncode(src)
  t.eq(text, '{"empty":[],"list":[1,2.5,true],"name":"a \\"q\\"\\n"}', "encoded")
  local back = JsonDecode(text)
  t.eq(back.name, 'a "q"\n', "string")
  t.eq(back.list[2], 2.5, "number")
  t.eq(back.list[3], true, "bool")
end)

t.test("JSON decode of a \\u escape and bad input", function()
  sim.reset()
  t.eq(JsonDecode('"\\u0041b"'), "Ab", "unicode escape")
  local ok = pcall(JsonDecode, "{bad")
  t.ok(not ok, "bad input errors")
end)

t.test("Base64 known vectors both ways", function()
  sim.reset()
  t.eq(Base64Encode("Man"), "TWFu", "3 bytes")
  t.eq(Base64Encode("Ma"), "TWE=", "2 bytes")
  t.eq(Base64Encode("M"), "TQ==", "1 byte")
  t.eq(Base64Decode("TWE="), "Ma", "decode")
  t.eq(Base64Decode(Base64Encode("\0\255hello")), "\0\255hello", "binary round-trip")
end)

t.test("url requests are recorded and answered on advance", function()
  sim.reset()
  sim.queue_http("/state$", '{"on":true}', 200)
  local got
  C4:urlGet("http://192.0.2.5/state", {}, function(ctx, data, code, _, err)
    got = { ctx = ctx, data = data, code = code, err = err }
  end, "ctx1")
  t.eq(#sim.http, 1, "recorded")
  t.eq(sim.http[1].method, "GET", "method")
  t.ok(got == nil, "not delivered before advance")
  sim.advance(0)
  t.eq(got.ctx, "ctx1", "context")
  t.eq(got.data, '{"on":true}', "body")
  t.eq(got.code, 200, "code")
end)

t.test("unqueued url request answers with an error and warns", function()
  sim.reset()
  local code
  urlPost("http://x/y", "b", {}, function(_, _, c) code = c end, nil)
  sim.advance(0)
  t.eq(code, 0, "code 0")
  t.ok(sim.warnings[1]:find("no queued http response", 1, true) ~= nil, "warning")
end)

t.test("network sends are recorded and receive calls ReceivedFromNetwork", function()
  sim.reset()
  local got
  _G.ReceivedFromNetwork = function(b, p, d) got = { b, p, d } end
  C4:CreateNetworkConnection(7, "192.0.2.9", "TCP")
  NetConnect(7, 4000, "TCP")
  SendToNetwork(7, 4000, "hi")
  t.eq(sim.net.sent[1].data, "hi", "sent")
  sim.net_receive(7, "reply")
  t.eq(got[1], 7, "binding")
  t.eq(got[2], 4000, "port")
  t.eq(got[3], "reply", "data")
  _G.ReceivedFromNetwork = nil
end)

t.test("os.time in a driver follows the simulated clock", function()
  sim.reset()
  local lua = os.tmpname()
  local f = assert(io.open(lua, "w"))
  f:write("T0 = os.time()\nfunction OnDriverInit() end\n")
  f:close()
  sim.load_driver(lua, {})
  os.remove(lua)
  sim.advance(5000)
  t.eq(sim.env.os.time() - sim.env.T0, 5, "5 s later")
end)

t.test("pairs over Properties works under Lua 5.4", function()
  sim.reset()
  sim._store.A = "1"
  if _VERSION ~= "Lua 5.1" then
    local seen = 0
    for k in pairs(Properties) do
      if k == "A" then seen = seen + 1 end
    end
    t.eq(seen, 1, "walked")
  end
end)

t.test("GetDeviceVariables returns what set_device_vars stored", function()
  sim.reset()
  sim.set_device_vars(300, { [1] = { name = "UM_NV_SHIELD", value = "a.b" } })
  t.eq(C4:GetDeviceVariables(300)[1].value, "a.b", "stored value")
  t.eq(C4:GetDeviceVariables(301), nil, "unknown device is nil")
  sim.set_device_vars(302, "error")
  local ok = pcall(C4.GetDeviceVariables, C4, 302)
  t.eq(ok, false, "error value raises")
end)

t.test("C4:url() supports success, transfer error, and __HANG__", function()
  sim.reset()
  sim.queue_http("/ok$", '{"v":1}', 201, { ["X-Test"] = "yes" })
  local got
  C4:url():SetOptions({ timeout = 10 }):OnDone(function(tr, responses, errCode, errMsg)
    got = { tr = tr, responses = responses, errCode = errCode, errMsg = errMsg }
  end):Get("http://example.test/ok", { Accept = "application/json" })
  sim.advance(0)
  t.eq(got.errCode, 0, "errCode 0")
  t.eq(got.errMsg, nil, "no errMsg")
  t.eq(got.responses[1].code, 201, "status code")
  t.eq(got.responses[1].body, '{"v":1}', "body")
  t.eq(got.responses[1].headers["X-Test"], "yes", "headers")
  t.eq(sim.http[1].options.timeout, 10, "options recorded")

  sim.queue_http("/err$", nil, 0, nil, "Timeout", 28)
  local gotErr
  C4:url():OnDone(function(_, responses, errCode, errMsg)
    gotErr = { n = #responses, errCode = errCode, errMsg = errMsg }
  end):Post("http://example.test/err", "x=1", {})
  sim.advance(0)
  t.eq(gotErr.n, 0, "no responses on error")
  t.eq(gotErr.errCode, 28, "errCode 28")
  t.eq(gotErr.errMsg, "Timeout", "errMsg")

  sim.queue_http("/hang$", nil, 0, nil, "__HANG__")
  local hungCalled = false
  C4:url():OnDone(function() hungCalled = true end):Put("http://example.test/hang", "{}", {})
  sim.advance(1000)
  t.eq(hungCalled, false, "__HANG__ suppresses OnDone")
end)

t.test("C4:urlGet/urlPost/urlPut accept DriverWorks bNoCache signature and pass the ticket first", function()
  sim.reset()
  sim.queue_http("/p$", "ok-put", 200)
  local got
  local ticket = C4:urlPut("http://example.test/p", '{"a":1}', { ["X-A"] = "1" }, false, function(ticketId, data, code)
    got = { ticket = ticketId, data = data, code = code }
  end, { ssl_verifypeer = 0 })
  sim.advance(0)
  t.eq(ticket, 1, "urlPut returns ticket")
  t.eq(got.ticket, ticket, "callback first argument is the ticket id")
  t.eq(got.code, 200, "urlPut code")
  t.eq(got.data, "ok-put", "urlPut body")
  t.eq(sim.http[1].method, "PUT", "method PUT")
  t.eq(sim.http[1].options.ssl_verifypeer, 0, "options saved")
end)

t.test("C4:urlCancel records cancellation, removes a pending transfer, and reports whether it was active", function()
  sim.reset()
  sim.queue_http("/hang$", nil, 0, nil, "__HANG__")
  local called = false
  local ticket = C4:urlGet("http://example.test/hang", {}, false, function() called = true end)
  sim.advance(0) -- __HANG__ leaves the transfer unanswered
  t.eq(ticket, 1, "returned ticket")
  t.eq(C4:urlCancel(ticket), true, "active hung transfer cancels")
  t.eq(sim.http_cancels[1].ticket, ticket, "cancel recorded")
  t.eq(C4:urlCancel(ticket), false, "second cancel reports inactive")
  t.eq(sim.http_cancels[2].ticket, ticket, "second cancel recorded")
  sim.advance(1000)
  t.eq(called, false, "cancelled transfer received no callback")

  sim.queue_http("/done$", "ok", 200)
  local doneTicket = C4:urlGet("http://example.test/done", {}, false, function() end)
  sim.advance(0)
  t.eq(C4:urlCancel(doneTicket), false, "completed transfer is not active")
end)

t.test("driver env._G points to sandbox env, not host _G", function()
  sim.reset()
  local lua = os.tmpname()
  local f = assert(io.open(lua, "w"))
  f:write("function OnDriverInit() end\nfunction MyCb() G_HIT = true end\n")
  f:close()
  t.ok(sim.load_driver(lua, {}), "load")
  os.remove(lua)
  t.eq(sim.env._G, sim.env, "sandbox _G is sim.env")
  sim.env._G["MyCb"]()
  t.eq(sim.env.G_HIT, true, "handler looked up via _G")
  t.eq(_G.MyCb, nil, "host _G untouched")
end)

t.test("ServerSend, ServerCloseClient, DestroyServer(), GetDeviceDisplayName, and CreateTCPClient", function()
  sim.reset()
  C4:CreateServer(8765)
  t.eq(sim.net.servers[8765], "tcp", "server registered")
  C4:ServerSend(9, "HTTP/1.1 200 OK\r\n\r\n{}")
  C4:ServerCloseClient(9)
  t.eq(sim.net.server_sent[1].handle, 9, "server_sent handle")
  t.eq(sim.net.server_closed[1].handle, 9, "server_closed handle")
  C4:DestroyServer()
  t.eq(next(sim.net.servers), nil, "DestroyServer() with nil clears all")

  sim.set_display_name(55, "Living Room")
  t.eq(C4:GetDeviceDisplayName(55), "Living Room", "display name")

  local events = {}
  local cli = C4:CreateTCPClient()
  cli:OnConnect(function() events[#events + 1] = "connect" end)
    :OnRead(function(_, d) events[#events + 1] = "read:" .. d end)
    :OnDisconnect(function(_, c) events[#events + 1] = "disc:" .. c end)
    :Connect("192.0.2.5", 8765)
  cli:sim_connect()
  cli:Write('{"cmd":"get_state"}\n')
  cli:sim_read('{"event":"state"}\n')
  cli:sim_disconnect(0, "eof")
  t.eq(#sim.tcp_clients, 1, "tracked client")
  t.eq(cli.writes[1].data, '{"cmd":"get_state"}\n', "write recorded")
  t.eq(table.concat(events, "|"), "connect|read:{\"event\":\"state\"}\n|disc:0", "callbacks fired")
end)

t.finish("stubs")
