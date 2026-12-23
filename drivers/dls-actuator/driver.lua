-- DLS Actuator. Version: 0.4.2
local DRIVER_VERSION = "0.4.2"
local BOOT_ID = os.time()
local MAX_LINE, MAX_PENDING, MAX_INTEGER = 200, 4, 9007199254740991
local AUTH_TIMEOUT, BRAIN_TIMEOUT, SERVER_RETRY = 5000, 30000, 30000
local LEVEL, TARGET, KELVIN, RAMP_LEFT, KELVIN_RANGE = 1001, 1110, 1202, 1121, 1300
local OPTIONAL_FEEDBACK = { TARGET, KELVIN, RAMP_LEFT, KELVIN_RANGE }
local MIN_K, MAX_K = 1667, 25000
-- Spec 7.7 (v4.4): the blind proxy's Level variable (0-100, 100 = fully open). 1001 is the Fully Closed yes/no flag
-- and is never watched. The proxy's "unknown" level is -1 (LEVEL_UNKNOWN), sent as "-".
local CURTAIN_LEVEL = 1004
local CURTAIN_LEVEL_UNKNOWN = -1

local clients, brain, serverPort, serverTarget = {}, nil, nil, nil
local watched, watchOrder, registered = {}, {}, {}
local curtains, curtainOrder = {}, {}
local queue, sendTimer, nextSendAt, cooldownGap = {}, nil, nil, nil
local heartbeatTimer, logTimer, serverRetryTimer
local eventNumber = 0
local automation = "off"
local curtainAutomation = "off"
local vacationPattern = "off"
local addedVariables, running = {}, false
local lastError, recentErrors = "", {}
local logEntries, logPost, logSecond, logSequence = {}, nil, nil, 0
local beaconDay, configuredLogURL, configuredToken, displayedStatus

local function property(name, value)
  return pcall(function() return C4:UpdateProperty(name, value) end)
end

local function isoTime()
  return os.date("%Y-%m-%dT%H:%M:%S")
end

local function cancel(timer)
  if timer then pcall(function() timer:Cancel() end) end
end

local function logURL()
  return ((Properties["Remote Log URL"] or ""):match("^%s*(.-)%s*$"))
end

local function remoteLog(message)
  if logURL() == "" then return end
  local now = os.time()
  if now == logSecond then
    logSequence = logSequence + 1
  else
    logSecond, logSequence = now, 0
  end
  if #logEntries == 500 then table.remove(logEntries, 1) end
  logEntries[#logEntries + 1] = { string.format("%.0f%09d", now, logSequence * 1000), message }
end

local function jsonString(s)
  return '"' .. s:gsub('[%c"\\]', function(c)
    if c == '"' or c == "\\" then return "\\" .. c end
    return string.format("\\u%04x", c:byte())
  end) .. '"'
end

local function finishLogPost(post, retry)
  if logPost ~= post then return end
  logPost = nil
  if not retry then return end
  local pending = {}
  for _, entry in ipairs(post.entries) do
    entry[3] = (entry[3] or 0) + 1
    if entry[3] <= 3 then pending[#pending + 1] = entry end
  end
  for _, entry in ipairs(logEntries) do pending[#pending + 1] = entry end
  while #pending > 500 do table.remove(pending, 1) end
  logEntries = pending
end

local function flushRemoteLog()
  if configuredLogURL == "" or not configuredLogURL then return end
  local now = os.time()
  if logPost then
    if now - logPost.started < 60 then return end
    finishLogPost(logPost, true)
  end
  if #logEntries == 0 then return end
  local lines = {}
  for i, entry in ipairs(logEntries) do
    lines[i] = "[" .. jsonString(entry[1]) .. "," .. jsonString(entry[2]) .. "]"
  end
  local body = '{"streams":[{"stream":{"job":"control4","driver":"dls-actuator","version":'
    .. jsonString(DRIVER_VERSION) .. '},"values":[' .. table.concat(lines, ",") .. ']}]}'
  local post = { entries = logEntries, started = now }
  logEntries, logPost = {}, post
  local ok, result = pcall(function()
    return C4:urlPost(configuredLogURL, body, { ["Content-Type"] = "application/json" }, false,
      function(_, _, statusCode)
        local code = tonumber(statusCode) or 0
        finishLogPost(post, code < 200 or code == 429 or code >= 500)
      end)
  end)
  if not ok or not result then finishLogPost(post, true) end
end

local function beacon(kind)
  local ok, version = pcall(function() return C4:GetDriverConfigInfo("version") end)
  local xmlVersion = ok and version and tostring(version) or "?"
  remoteLog(string.format("dls-actuator %s version %s xml v%s (%s)", kind, DRIVER_VERSION, xmlVersion, _VERSION))
end

local function recordError(message)
  local now = os.time()
  for previous, at in pairs(recentErrors) do
    if now < at or now - at >= 60 then recentErrors[previous] = nil end
  end
  if recentErrors[message] then return end
  recentErrors[message] = now
  local ok, timestamp = pcall(isoTime)
  lastError = ((ok and timestamp .. " " or "") .. message):sub(1, 200)
  property("Last Error", lastError)
  pcall(function() C4:SetVariable("LAST_ERROR", lastError) end)
  if type(PersistData) == "table" then PersistData.actuatorLastError = lastError end
  pcall(remoteLog, message)
end

local function guard(label, fn, ...)
  local ok, err = pcall(fn, ...)
  if not ok then pcall(recordError, label .. " failed: " .. tostring(err)) end
  return ok
end

local function heartbeat()
  local stamp = isoTime()
  pcall(function() C4:SetVariable("HEARTBEAT", stamp) end)
  if os.date("*t").hour >= 12 then
    local today = os.date("%Y-%m-%d")
    if today ~= beaconDay and logURL() ~= "" then
      beacon("daily")
      beaconDay = today
    end
  end
end

local function status()
  local value = string.format("%s | %s | watched %d | queued %d",
    serverPort and "listening" or "not listening",
    brain and "Connected" or "Disconnected", #watchOrder, #queue)
  if value ~= displayedStatus then
    local ok, result = property("Status", value)
    if ok and result ~= false then displayedStatus = value end
  end
end

local function forgetClient(handle)
  local client = clients[handle]
  if not client then return end
  clients[handle] = nil
  cancel(client.timer)
  if brain == handle then
    -- SPEC-QUESTION 1: a dead or superseded session cannot authorize a later send.
    brain, queue = nil, {}
    cancel(sendTimer)
    sendTimer = nil
    status()
  end
end

local function closeClient(handle)
  forgetClient(handle)
  pcall(function() C4:ServerCloseClient(handle) end)
end

local function armClientTimeout(handle, client, delay)
  cancel(client.timer)
  local ok = guard("TCP client timer", function()
    local timer
    timer = C4:SetTimer(delay, function()
      guard("TCP client timeout", function()
        if clients[handle] == client and client.timer == timer then closeClient(handle) end
      end)
    end, false)
    if not timer then error("SetTimer returned no client timer") end
    client.timer = timer
  end)
  if not ok then closeClient(handle) end
  return ok
end

local function admitClient(handle)
  local count = 0
  for peer in pairs(clients) do
    if peer ~= brain then count = count + 1 end
  end
  if count >= MAX_PENDING then
    closeClient(handle)
    return nil
  end
  local client = { tail = "" }
  clients[handle] = client
  if armClientTimeout(handle, client, AUTH_TIMEOUT) then return client end
end

local function sendWire(handle, data)
  if not clients[handle] then return false end
  local ok, result = pcall(function() return C4:ServerSend(handle, data) end)
  if not ok or result == false then
    closeClient(handle)
    recordError(ok and "TCP send failed" or "TCP send failed: " .. tostring(result))
    return false
  end
  return true
end

local function reply(handle, line)
  return sendWire(handle, line .. "\n")
end

local function integer(value, low, high)
  if type(value) ~= "number" and (type(value) ~= "string" or not value:match("^%d+$")) then return nil end
  local n = tonumber(value)
  if n and n >= low and n <= high and n == math.floor(n) then return n end
end

local function deviceID(value)
  return integer(value, 1, MAX_INTEGER)
end

local function unsignedText(n)
  return string.format("%.0f", n)
end

local function getVariable(id, var)
  local ok, value = pcall(function() return C4:GetDeviceVariable(id, var) end)
  if ok then return value end
end

local function feedbackNumber(raw, low, high)
  local n = tonumber(raw)
  if n and n >= low and n <= high then
    local whole = math.floor(n)
    return n - whole >= 0.5 and whole + 1 or whole
  end
end

local function kelvinRange(raw)
  -- SPEC-QUESTION 4: accept only an unambiguous range within the xy conversion domain.
  if type(raw) ~= "string" then return end
  local minText, maxText = raw:match("^%s*(%d+)%s*%-%s*(%d+)%s*$")
  local minK, maxK = integer(minText, MIN_K, MAX_K), integer(maxText, MIN_K, MAX_K)
  if minK and maxK and minK <= maxK then return minK, maxK end
end

local function registerListener(id, var)
  local vars = registered[id]
  if vars[var] then return end
  local result = C4:RegisterVariableListener(id, var)
  if result == false then error("RegisterVariableListener failed for " .. unsignedText(id) .. ":" .. var) end
  vars[var] = true
end

local function syncListeners(lights, watchedCurtains)
  watchedCurtains = watchedCurtains or curtains
  for id, vars in pairs(registered) do
    if not lights[id] and not watchedCurtains[id] then
      for var in pairs(vars) do
        local result = C4:UnregisterVariableListener(id, var)
        if result == false then error("UnregisterVariableListener failed for " .. unsignedText(id) .. ":" .. var) end
        vars[var] = nil
      end
      registered[id] = nil
    end
  end
  for id in pairs(lights) do
    if not registered[id] then registered[id] = {} end
    registerListener(id, LEVEL)
    -- Some proxies don't expose these variables. Their absence cannot block WATCH.
    for _, var in ipairs(OPTIONAL_FEEDBACK) do pcall(registerListener, id, var) end
  end
  for id in pairs(watchedCurtains) do
    if not registered[id] then registered[id] = {} end
    registerListener(id, CURTAIN_LEVEL)
  end
end

local function lightReport(light, changedVar, changedValue)
  local function read(var)
    local raw
    if var == changedVar then raw = changedValue else raw = getVariable(light.id, var) end
    if var ~= LEVEL and raw ~= nil and raw ~= "" then pcall(registerListener, light.id, var) end
    return raw
  end
  local function value(var, low, high)
    local n = feedbackNumber(read(var), low, high)
    return n and unsignedText(n) or "-"
  end
  local id = unsignedText(light.id)
  local minK, maxK = kelvinRange(read(KELVIN_RANGE))
  local range = minK and string.format("R %s %d %d", id, minK, maxK) or nil
  if changedVar == KELVIN_RANGE then return nil, range end
  return table.concat({ id, value(LEVEL, 0, 100), value(TARGET, 0, 100),
    value(KELVIN, 1, MAX_INTEGER), value(RAMP_LEFT, 0, MAX_INTEGER) }, " "), range
end

local function sendReports(handle, reports, ranges, first, last)
  local lines = {}
  if first then lines[#lines + 1] = first .. "\n" end
  for i, report in ipairs(reports) do
    lines[#lines + 1] = "L " .. unsignedText(eventNumber + i) .. " " .. report .. "\n"
  end
  for _, range in ipairs(ranges) do lines[#lines + 1] = range .. "\n" end
  if last then lines[#lines + 1] = last .. "\n" end
  if #lines > 0 and sendWire(handle, table.concat(lines)) then
    eventNumber = eventNumber + #reports
  end
end

local function curtainLevel(raw)
  -- Spec 7.7: passed on as reported (the brain range-checks it); "-" when the proxy has no number.
  local n = tonumber(raw)
  if not n or n ~= n or n == math.huge or n == -math.huge or n == CURTAIN_LEVEL_UNKNOWN then return "-" end
  local whole = math.floor(n)
  return string.format("%.0f", n - whole >= 0.5 and whole + 1 or whole)
end

local function curtainReport(id, changedValue)
  local raw = changedValue
  if raw == nil then raw = getVariable(id, CURTAIN_LEVEL) end
  return unsignedText(id) .. " " .. curtainLevel(raw)
end

local function sendCurtainReports(handle, ids, first, last)
  local lines = {}
  if first then lines[#lines + 1] = first .. "\n" end
  for i, id in ipairs(ids) do
    lines[#lines + 1] = "CL " .. unsignedText(eventNumber + i) .. " " .. curtainReport(id) .. "\n"
  end
  if last then lines[#lines + 1] = last .. "\n" end
  if #lines > 0 and sendWire(handle, table.concat(lines)) then
    eventNumber = eventNumber + #ids
  end
end

local function snapshot(handle)
  -- Spec 7.7: SNAP lists the watched lights, then one CL line per watched curtain, all before END.
  local lines, ranges, count = {}, {}, 0
  for _, id in ipairs(watchOrder) do
    local light = watched[id]
    local report, range = lightReport(light)
    light.range = range
    count = count + 1
    lines[#lines + 1] = "L " .. unsignedText(eventNumber + count) .. " " .. report .. "\n"
    if range then ranges[#ranges + 1] = range .. "\n" end
  end
  for _, id in ipairs(curtainOrder) do
    count = count + 1
    lines[#lines + 1] = "CL " .. unsignedText(eventNumber + count) .. " " .. curtainReport(id) .. "\n"
  end
  for _, range in ipairs(ranges) do lines[#lines + 1] = range end
  lines[#lines + 1] = "END\n"
  if sendWire(handle, table.concat(lines)) then eventNumber = eventNumber + count end
end

local function reportBatch(handle, ids, first, last)
  local reports, ranges = {}, {}
  for _, id in ipairs(ids) do
    local light = watched[id]
    local report, range = lightReport(light)
    light.range = range
    reports[#reports + 1] = report
    if range then ranges[#ranges + 1] = range end
  end
  sendReports(handle, reports, ranges, first, last)
end

local function watch(handle, list, append)
  -- SPEC-QUESTION 3: reject empty lists and malformed IDs without changing WATCH.
  if not list or not list:match("^%d[%d,]*$") or list:match(",$") or list:find(",,", 1, true) then
    return reply(handle, "ERR")
  end
  local lights, order, batch, seen = {}, {}, {}, {}
  if append then
    for _, id in ipairs(watchOrder) do
      lights[id] = watched[id]
      order[#order + 1] = id
    end
  end
  for text in list:gmatch("%d+") do
    local id = deviceID(text)
    if not id then return reply(handle, "ERR") end
    if not seen[id] then
      seen[id] = true
      batch[#batch + 1] = id
    end
    if not lights[id] then
      lights[id] = watched[id] or { id = id }
      order[#order + 1] = id
    end
  end
  if not guard("WATCH listeners", syncListeners, lights) then
    guard("WATCH listener rollback", syncListeners, watched)
    return reply(handle, "ERR")
  end
  watched, watchOrder = lights, order

  -- SPEC-QUESTION 1: WATCH removal revokes queued commands for the removed light.
  local kept, dropped = {}, {}
  for _, command in ipairs(queue) do
    local lane = (command.kind == "CUR" or lights[command.id]) and kept or dropped
    lane[#lane + 1] = command
  end
  queue = kept
  status()
  reportBatch(handle, batch, "OK")
  for _, command in ipairs(dropped) do reply(handle, "ERR " .. command.seq .. " LIGHT") end
end

local function watchCurtains(handle, list)
  -- Spec 7.7: CWATCH replaces the watched curtain set. Same list rules as WATCH.
  if not list or not list:match("^%d[%d,]*$") or list:match(",$") or list:find(",,", 1, true) then
    return reply(handle, "ERR")
  end
  local set, order = {}, {}
  for text in list:gmatch("%d+") do
    local id = deviceID(text)
    if not id then return reply(handle, "ERR") end
    if not set[id] then
      set[id] = true
      order[#order + 1] = id
    end
  end
  if not guard("CWATCH listeners", syncListeners, watched, set) then
    guard("CWATCH listener rollback", syncListeners, watched, curtains)
    return reply(handle, "ERR")
  end
  curtains, curtainOrder = set, order
  local kept, dropped = {}, {}
  for _, command in ipairs(queue) do
    local lane = (command.kind ~= "CUR" or set[command.id]) and kept or dropped
    lane[#lane + 1] = command
  end
  queue = kept
  status()
  sendCurtainReports(handle, order, "OK")
  for _, command in ipairs(dropped) do reply(handle, "ERR " .. command.seq .. " CURTAIN") end
end

-- Kim et al. Planckian locus approximation, as used by the previous driver.
local function cctToXY(k)
  local x, y
  if k <= 4000 then
    x = -0.2661239e9 / k^3 - 0.2343589e6 / k^2 + 0.8776956e3 / k + 0.179910
  else
    x = -3.0258469e9 / k^3 + 2.1070379e6 / k^2 + 0.2226347e3 / k + 0.240390
  end
  if k <= 2222 then
    y = -1.1063814 * x^3 - 1.34811020 * x^2 + 2.18555832 * x - 0.20219683
  elseif k <= 4000 then
    y = -0.9549476 * x^3 - 1.37418593 * x^2 + 2.09137015 * x - 0.16748867
  else
    y = 3.0817580 * x^3 - 5.87338670 * x^2 + 3.75112997 * x - 0.37001483
  end
  return x, y
end

local function sendDevice(command)
  if command.kind == "CUR" then
    -- Spec 7.7: the DLS 1 curtain proxy commands.
    if command.value == "OPEN" or command.value == "CLOSE" then
      return C4:SendToDevice(command.id, command.value, {})
    end
    return C4:SendToDevice(command.id, "SET_POSITION", { POSITION = command.value })
  end
  if command.kind == "SET" then
    return C4:SendToDevice(command.id, "RAMP_TO_LEVEL", { LEVEL = command.value, TIME = command.ms })
  end
  local x, y = cctToXY(command.value)
  return C4:SendToDevice(command.id, "SET_COLOR_TARGET", {
    LIGHT_COLOR_TARGET_X = x,
    LIGHT_COLOR_TARGET_Y = y,
    LIGHT_COLOR_TARGET_MODE = 1,
    LIGHT_COLOR_TARGET_RATE = command.ms,
  })
end

local function commandGap()
  return integer(Properties["Command Gap (ms)"], 0, 2147483647) or 100
end

local function clockMs()
  local now = C4:GetTime()
  if type(now) ~= "number" or now ~= now or now < 0 or now == math.huge then
    error("GetTime returned no millisecond clock")
  end
  return now
end

local function commandRejection(id, kind, value)
  if kind == "CUR" then
    if not curtains[id] then return "CURTAIN" end
    if curtainAutomation == "off" then return "COFF" end
    return
  end
  if not watched[id] then return "LIGHT" end
  if kind == "CCT" then
    local minK, maxK = kelvinRange(getVariable(id, KELVIN_RANGE))
    local current = feedbackNumber(getVariable(id, KELVIN), 1, MAX_INTEGER)
    if not current or not minK then return "LIGHT" end
    if value < minK or value > maxK then return "RANGE" end
  end
end

local function rejectQueue(reason)
  local pending, handle = queue, brain
  queue = {}
  cancel(sendTimer)
  sendTimer = nil
  status()
  for _, command in ipairs(pending) do reply(handle, "ERR " .. command.seq .. " " .. reason) end
end

local function rejectCurtains(reason)
  local kept, dropped = {}, {}
  for _, command in ipairs(queue) do
    local lane = command.kind == "CUR" and dropped or kept
    lane[#lane + 1] = command
  end
  queue = kept
  status()
  for _, command in ipairs(dropped) do reply(brain, "ERR " .. command.seq .. " " .. reason) end
end

-- The timing line must never affect a send, so both its clock reads and the log itself are guarded.
local function readClock()
  local ok, now = pcall(clockMs)
  if ok then return now end
end

local function logSendTime(command, started)
  pcall(function()
    remoteLog(string.format("dls-actuator send id=%s kind=%s start_ms=%.0f duration_ms=%.0f",
      unsignedText(command.id), command.kind, started, clockMs() - started))
  end)
end

local pumpQueue
local function dispatch()
  while brain and #queue > 0 and not sendTimer do
    -- A gap of 0 sends the whole queue in this callback: no wait, no timer, no clock.
    local gap = commandGap()
    local now = gap > 0 and clockMs()
    if now and nextSendAt and now < nextSendAt then
      local timer
      timer = C4:SetTimer(math.ceil(nextSendAt - now), function()
        if sendTimer ~= timer or not running then return end
        sendTimer = nil
        pumpQueue()
      end, false)
      if not timer then error("SetTimer returned no command gap timer") end
      sendTimer = timer
      return
    end

    local command = queue[1]
    local handle = brain
    local reason = commandRejection(command.id, command.kind, command.value)
    if not reason and gap > 0 then
      -- Preserve the gap across session changes and failed timer creation.
      nextSendAt, cooldownGap = clockMs() + gap, gap
    end
    table.remove(queue, 1)
    if reason then
      reply(handle, "ERR " .. command.seq .. " " .. reason)
    else
      local started = command.kind ~= "CUR" and readClock()
      local ok, result = pcall(sendDevice, command)
      if started then logSendTime(command, started) end
      if ok and result ~= false then
        reply(handle, "OK " .. command.seq)
      else
        recordError(ok and "Device send failed" or "Device send failed: " .. tostring(result))
        reply(handle, "ERR " .. command.seq .. " BUSY")
      end
    end
  end
end

pumpQueue = function()
  if not guard("Device command queue", dispatch) then rejectQueue("BUSY") end
  status()
end

local function enqueue(handle, kind, seq, idText, valueText, msText, priority)
  if automation == "off" then return reply(handle, "ERR " .. seq .. " OFF") end
  local id = deviceID(idText)
  local value = integer(valueText, kind == "SET" and 0 or 1, kind == "SET" and 100 or MAX_INTEGER)
  local ms = integer(msText, 0, 60000)
  if not value or not ms then return reply(handle, "ERR " .. seq .. " RANGE") end
  local reason = commandRejection(id, kind, value)
  if reason then return reply(handle, "ERR " .. seq .. " " .. reason) end
  for i, command in ipairs(queue) do
    if command.kind == kind and command.id == id then
      table.remove(queue, i)
      if not reply(handle, "ERR " .. command.seq .. " REPLACED") then return end
      break
    end
  end
  local position = #queue + 1
  if priority then
    for i, pending in ipairs(queue) do
      if not pending.priority then
        position = i
        break
      end
    end
  end
  table.insert(queue, position, { kind = kind, seq = seq, id = id, value = value, ms = ms, priority = priority })
  pumpQueue()
end

local function enqueueCurtain(handle, seq, idText, valueText)
  -- Spec 7.7: CUR <seq> <id> OPEN|CLOSE|<level 1-99>. Both switches must be On.
  if automation == "off" then return reply(handle, "ERR " .. seq .. " OFF") end
  if curtainAutomation == "off" then return reply(handle, "ERR " .. seq .. " COFF") end
  local id = deviceID(idText)
  local value = valueText
  if value ~= "OPEN" and value ~= "CLOSE" then
    value = integer(valueText, 1, 99)
    if not value then return reply(handle, "ERR " .. seq .. " RANGE") end
  end
  if not id or not curtains[id] then return reply(handle, "ERR " .. seq .. " CURTAIN") end
  for i, command in ipairs(queue) do
    if command.kind == "CUR" and command.id == id then
      table.remove(queue, i)
      if not reply(handle, "ERR " .. command.seq .. " REPLACED") then return end
      break
    end
  end
  queue[#queue + 1] = { kind = "CUR", seq = seq, id = id, value = value, ms = 0 }
  pumpQueue()
end

local function processLine(handle, line)
  if handle ~= brain then
    local token = line:match("^AUTH ([^%s%c]+) 1$")
    local configured = Properties["Brain Token"]
    if not token or configured == "" or token ~= configured then
      if reply(handle, "ERR AUTH") then closeClient(handle) end
      return
    end
    if not armClientTimeout(handle, clients[handle], BRAIN_TIMEOUT) then return end
    if brain then closeClient(brain) end
    brain = handle
    status()
    sendWire(handle, "OK " .. DRIVER_VERSION .. " " .. unsignedText(BOOT_ID) .. "\nA " .. automation
      .. "\nC " .. curtainAutomation .. "\nV " .. vacationPattern .. "\n")
    return
  end

  if line == "SNAP" then return snapshot(handle) end
  if line == "CWATCH" or line:sub(1, 7) == "CWATCH " then return watchCurtains(handle, line:sub(8)) end
  local curSeq, curID, curValue = line:match("^CUR (%d+) ([^%s%c]+) ([^%s%c]+)$")
  if curSeq then return enqueueCurtain(handle, curSeq, curID, curValue) end
  if line == "PING" then return reply(handle, "PONG " .. automation) end
  if line == "WATCH" or line:sub(1, 6) == "WATCH " then return watch(handle, line:sub(7)) end
  if line == "WATCH+" or line:sub(1, 7) == "WATCH+ " then return watch(handle, line:sub(8), true) end

  local kind, seq, id, value, ms, suffix = line:match(
    "^(%u+) (%d+) ([^%s%c]+) ([^%s%c]+) ([^%s%c]+)(.*)$")
  if (kind == "SET" or kind == "CCT") and (suffix == "" or suffix == " P") then
    return enqueue(handle, kind, seq, id, value, ms, suffix == " P")
  end
  reply(handle, "ERR")
end

local function receive(handle, data)
  if not running or not serverPort then return end
  local client = clients[handle] or admitClient(handle)
  if not client then return end
  local pos = 1
  local refreshed = false
  while pos <= #data and clients[handle] == client do
    local newline = data:find("\n", pos, true)
    local stop = newline or (#data + 1)
    if #client.tail + stop - pos > MAX_LINE then
      closeClient(handle)
      return
    end
    local line = client.tail .. data:sub(pos, stop - 1)
    if not newline then
      client.tail = line
      return
    end
    client.tail = ""
    line = line:gsub("\r$", "")
    if line ~= "" then
      if handle == brain and not refreshed then
        if not armClientTimeout(handle, client, BRAIN_TIMEOUT) then return end
        refreshed = true
      end
      if not guard("TCP command", processLine, handle, line) then
        if handle == brain then
          reply(handle, "ERR")
        elseif reply(handle, "ERR AUTH") then
          closeClient(handle)
        end
      end
    end
    pos = newline + 1
  end
end

local function stopServer()
  local oldPort = serverPort
  serverPort = nil
  for handle in pairs(clients) do closeClient(handle) end
  if oldPort then guard("TCP server teardown", function() C4:DestroyServer() end) end
  status()
end

local function brainPort()
  return integer(Properties["Brain Port"], 1, 65535) or 8732
end

local function startServer()
  local port = brainPort()
  serverTarget = port
  if port == serverPort then return end
  if serverPort then stopServer() end
  if guard("TCP server start", function()
    if not C4:CreateServer(port) then error("CreateServer returned no listener") end
  end) then
    serverPort = port
    cancel(serverRetryTimer)
    serverRetryTimer = nil
  elseif not serverRetryTimer then
    guard("TCP server retry timer", function()
      local timer
      timer = C4:SetTimer(SERVER_RETRY, function()
        if running and serverRetryTimer == timer then guard("TCP server retry", startServer) end
      end, true)
      if not timer then error("SetTimer returned no server retry timer") end
      serverRetryTimer = timer
    end)
  end
  status()
end

local function updateAutomation()
  local value = Properties["Automation"]
  if value ~= "On" and value ~= "Off" then return end
  value = value:lower()
  if value ~= automation then
    automation = value
    if brain then reply(brain, "A " .. value) end
    if value == "off" then rejectQueue("OFF") end
  end
end

local function updateCurtainAutomation()
  local value = Properties["Curtain Automation"]
  if value ~= "On" and value ~= "Off" then return end
  value = value:lower()
  if value ~= curtainAutomation then
    curtainAutomation = value
    if brain then reply(brain, "C " .. value) end
    if value == "off" and brain then rejectCurtains("COFF") end
  end
end

local function updateVacationPattern()
  -- Spec 7.8: the switch gates nothing here; the brain shifts its off times while it is On.
  local value = Properties["Vacation Pattern"]
  if value ~= "On" and value ~= "Off" then return end
  value = value:lower()
  if value ~= vacationPattern then
    vacationPattern = value
    if brain then reply(brain, "V " .. value) end
  end
end

local function updateLogURL()
  local url = logURL()
  if configuredLogURL == url then return end
  configuredLogURL, logEntries, logPost = url, {}, nil
  if url ~= "" then
    beacon("loaded")
    if os.date("*t").hour >= 12 then beaconDay = os.date("%Y-%m-%d") end
  end
end

function OnDriverInit()
  pcall(function() C4:UpdateProperty("Driver Version", DRIVER_VERSION) end)
  if lastError == "" and type(PersistData) == "table" and type(PersistData.actuatorLastError) == "string" then
    lastError = PersistData.actuatorLastError
  end
  for name, value in pairs({ HEARTBEAT = "", LAST_ERROR = lastError }) do
    if not addedVariables[name] then
      local ok, result = pcall(function() return C4:AddVariable(name, value, "STRING", true, false) end)
      if ok and result ~= false then addedVariables[name] = true end
    end
  end
  pcall(function() C4:SetVariable("LAST_ERROR", lastError) end)
  property("Last Error", lastError)
end

function OnDriverLateInit()
  if running then return end
  running = true
  guard("Driver variables", OnDriverInit)
  guard("Late init", function()
    configuredToken = Properties["Brain Token"]
    updateAutomation()
    updateCurtainAutomation()
    updateVacationPattern()
    status()
    updateLogURL()
  end)
  guard("Heartbeat", heartbeat)
  guard("Heartbeat timer", function()
    heartbeatTimer = C4:SetTimer(300000, function()
      if running then guard("Heartbeat", heartbeat) end
    end, true)
    if not heartbeatTimer then error("SetTimer returned no heartbeat timer") end
  end)
  guard("Remote log timer", function()
    logTimer = C4:SetTimer(15000, function()
      if running then guard("Remote log", flushRemoteLog) end
    end, true)
    if not logTimer then error("SetTimer returned no remote log timer") end
  end)
  guard("TCP server start", startServer)
end

function OnPropertyChanged(name)
  if not running then return end
  guard("Property change", function()
    if name == "Brain Port" then
      if brainPort() ~= serverTarget then startServer() end
    elseif name == "Brain Token" and Properties["Brain Token"] ~= configuredToken then
      configuredToken = Properties["Brain Token"]
      for handle in pairs(clients) do closeClient(handle) end
    elseif name == "Command Gap (ms)" and nextSendAt then
      -- SPEC-QUESTION 9: take a longer gap from this point, retaining any old cooldown on decreases.
      -- A change to 0 ends the current wait, drops its deadline and sends the queue now.
      local gap = commandGap()
      if gap == 0 then
        nextSendAt, cooldownGap = nil, nil
      else
        local now = clockMs()
        if now >= nextSendAt or gap <= cooldownGap then return end
        nextSendAt, cooldownGap = now + gap, gap
      end
      cancel(sendTimer)
      sendTimer = nil
      pumpQueue()
    elseif name == "Automation" then
      updateAutomation()
    elseif name == "Curtain Automation" then
      updateCurtainAutomation()
    elseif name == "Vacation Pattern" then
      updateVacationPattern()
    elseif name == "Remote Log URL" then
      updateLogURL()
    end
  end)
end

function OnServerDataIn(handle, data)
  guard("TCP input", receive, handle, data)
end

function OnServerConnectionStatusChanged(handle, _, state)
  if not running or not serverPort then return end
  guard("TCP status", function()
    -- SPEC-QUESTION 6: CHECK 10 will confirm Director's status names.
    local edge = tostring(state):lower()
    if edge == "offline" or edge == "closed" or edge == "disconnected" then
      forgetClient(handle)
    elseif (edge == "online" or edge == "connected") and not clients[handle] then
      admitClient(handle)
    end
  end)
end

function OnWatchedVariableChanged(device, var, value)
  guard("Light feedback", function()
    if not brain then return end
    local id = tonumber(device)
    var = tonumber(var)
    if id and curtains[id] and var == CURTAIN_LEVEL and registered[id] and registered[id][var] then
      local n = eventNumber + 1
      if reply(brain, "CL " .. unsignedText(n) .. " " .. curtainReport(id, value)) then eventNumber = n end
      if not watched[id] then return end
    end
    local light = watched[id]
    if not light or not registered[light.id][var] then return end
    local report, range = lightReport(light, var, value)
    local changed = range ~= light.range
    light.range = range
    sendReports(brain, { report }, { changed and range or nil })
  end)
end

function ExecuteCommand(command, params)
  guard("Driver command", function()
    if command == "Automation On" or command == "Automation Off" then
      -- SPEC-QUESTION 7: use the same commands for Composer programming.
      local value = command == "Automation On" and "On" or "Off"
      local ok, result = property("Automation", value)
      if ok and result ~= false then updateAutomation() else recordError("Automation update failed") end
    elseif command == "Curtain Automation On" or command == "Curtain Automation Off" then
      -- Spec 7.7: the same switch for Composer programming and Navigator.
      local value = command == "Curtain Automation On" and "On" or "Off"
      local ok, result = property("Curtain Automation", value)
      if ok and result ~= false then updateCurtainAutomation() else recordError("Curtain Automation update failed") end
    elseif command == "Vacation Pattern On" or command == "Vacation Pattern Off" then
      -- Spec 7.7, 7.8: like the switches above, from Composer programming and Navigator.
      local value = command == "Vacation Pattern On" and "On" or "Off"
      local ok, result = property("Vacation Pattern", value)
      if ok and result ~= false then updateVacationPattern() else recordError("Vacation Pattern update failed") end
    elseif command == "ApplyScene" then
      if not brain then return recordError("ApplyScene: no brain connected") end
      params = params or {}
      local room, scene = params.ROOM, params.SCENE
      -- SPEC-QUESTION 8: v1 has no escaping for room and scene tokens.
      if type(room) ~= "string" or type(scene) ~= "string"
          or not room:match("^[^%s%c]+$") or not scene:match("^[^%s%c]+$") then
        return recordError("ApplyScene: invalid room or scene")
      end
      local n = eventNumber + 1
      local line = "S " .. unsignedText(n) .. " " .. room .. " " .. scene
      if #line > MAX_LINE then return recordError("ApplyScene: line too long") end
      if reply(brain, line) then eventNumber = n end
    end
  end)
end

function OnDriverDestroyed()
  running = false
  stopServer()
  cancel(sendTimer)
  cancel(heartbeatTimer)
  cancel(logTimer)
  cancel(serverRetryTimer)
  sendTimer, nextSendAt, cooldownGap, serverRetryTimer = nil, nil, nil, nil
  heartbeatTimer, logTimer = nil, nil
  queue, watched, watchOrder, logEntries, logPost = {}, {}, {}, {}, nil
  curtains, curtainOrder = {}, {}
  configuredLogURL = nil
  for id, vars in pairs(registered) do
    for var in pairs(vars) do
      pcall(function() C4:UnregisterVariableListener(id, var) end)
    end
  end
  registered = {}
  status()
end
