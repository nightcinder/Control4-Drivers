local DRIVER_VERSION = "0.1.0"
local BOOT_ID = os.time()
local MAX_LINE = 200
local LEVEL, TARGET, KELVIN, RAMP_LEFT = 1001, 1110, 1202, 1121
local FEEDBACK = { LEVEL, TARGET, KELVIN, RAMP_LEFT }

local clients, brain, serverPort = {}, nil, nil
local watched, watchOrder, registered = {}, {}, {}
local queue, sendTimer, timerGap = {}, nil, nil
local heartbeatTimer, logTimer
local eventNumber = 0
-- SPEC-QUESTION 10: require an explicit Automation On setting for the brain.
local automation = "off"
local addedVariables, running = false, false
local lastError = ""
local logEntries, logSecond, logSequence = {}, nil, 0
local beaconDay, configuredLogURL, configuredToken

local function property(name, value)
  return pcall(function() return C4:UpdateProperty(name, value) end)
end

local function isoTime()
  return os.date("%Y-%m-%dT%H:%M:%S")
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
  logEntries[#logEntries + 1] = { string.format("%d%09d", now, logSequence * 1000), message }
end

local function jsonString(s)
  return '"' .. s:gsub('[%c"\\]', function(c)
    if c == '"' or c == "\\" then return "\\" .. c end
    return string.format("\\u%04x", c:byte())
  end) .. '"'
end

local function flushRemoteLog()
  local url = logURL()
  if url == "" then logEntries = {} end
  if #logEntries == 0 then return end
  local lines = {}
  for i, entry in ipairs(logEntries) do
    lines[i] = "[" .. jsonString(entry[1]) .. "," .. jsonString(entry[2]) .. "]"
  end
  local body = '{"streams":[{"stream":{"job":"control4","driver":"dls","version":'
    .. jsonString(DRIVER_VERSION) .. '},"values":[' .. table.concat(lines, ",") .. ']}]}'
  local result = C4:urlPost(url, body, { ["Content-Type"] = "application/json" }, false, function() end)
  if result ~= false then logEntries = {} end
end

local function beacon(kind)
  local ok, version = pcall(function() return C4:GetDriverConfigInfo("version") end)
  local xmlVersion = ok and version and tostring(version) or "?"
  remoteLog(string.format("dls %s version %s xml v%s", kind, DRIVER_VERSION, xmlVersion))
end

local function recordError(message)
  lastError = (isoTime() .. " " .. message):sub(1, 200)
  property("Last Error", lastError)
  pcall(function() C4:SetVariable("LAST_ERROR", lastError) end)
  if type(PersistData) == "table" then PersistData.actuatorLastError = lastError end
  pcall(remoteLog, message)
end

local function guard(label, fn, ...)
  local ok = pcall(fn, ...)
  if not ok then pcall(recordError, label .. " failed") end
  return ok
end

local function heartbeat()
  pcall(function() C4:SetVariable("HEARTBEAT", isoTime()) end)
  if os.date("*t").hour >= 12 then
    local today = os.date("%Y-%m-%d")
    if today ~= beaconDay and logURL() ~= "" then
      beacon("daily")
      beaconDay = today
    end
  end
end

local function status()
  property("Status", string.format("%s | watched %d | queued %d",
    brain and "Connected" or "Disconnected", #watchOrder, #queue))
end

local function forgetClient(handle)
  clients[handle] = nil
  if brain == handle then
    -- SPEC-QUESTION 1: a dead or superseded session cannot authorize a later send.
    brain, queue = nil, {}
    status()
  end
end

local function closeClient(handle)
  forgetClient(handle)
  pcall(function() C4:ServerCloseClient(handle) end)
end

local function sendWire(handle, data)
  if not clients[handle] then return false end
  local ok, result = pcall(function() return C4:ServerSend(handle, data) end)
  if not ok or result == false then
    closeClient(handle)
    recordError("TCP send failed")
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
  return integer(value, 1, 9007199254740991)
end

local function eligible(light, kind)
  -- SPEC-QUESTION 4: require evidence that the watched proxy exposes colour feedback.
  return light and (kind == "SET" or light.vars[KELVIN])
end

local function unsignedText(n)
  return string.format("%.0f", n)
end

local function feedbackNumber(raw, low, high)
  local n = tonumber(raw)
  if n and n >= low and n <= high and n < math.huge then return tostring(n) end
end

local function lightReport(light, changedVar, changedValue)
  local function value(var, low, high)
    if not light.vars[var] then return "-" end
    local raw
    if var == changedVar then
      raw = changedValue
    else
      raw = C4:GetDeviceVariable(light.id, var)
    end
    return feedbackNumber(raw, low, high) or "-"
  end
  local level = value(LEVEL, 0, 100)
  -- SPEC-QUESTION 2: do not turn missing feedback into a false level of zero.
  if level == "-" then return nil end
  return table.concat({ unsignedText(light.id), level, value(TARGET, 0, 100),
    value(KELVIN, 1, math.huge), value(RAMP_LEFT, 0, math.huge) }, " ")
end

local function sendReports(handle, reports, first, last)
  local lines = {}
  if first then lines[#lines + 1] = first .. "\n" end
  for i, report in ipairs(reports) do
    lines[#lines + 1] = "L " .. unsignedText(eventNumber + i) .. " " .. report .. "\n"
  end
  if last then lines[#lines + 1] = last .. "\n" end
  if #lines > 0 and sendWire(handle, table.concat(lines)) then
    eventNumber = eventNumber + #reports
  end
end

local function syncListeners(lights)
  for id, vars in pairs(registered) do
    for var in pairs(vars) do
      if not lights[id] or not lights[id].vars[var] then
        local result = C4:UnregisterVariableListener(id, var)
        if result == false then error("UnregisterVariableListener") end
        vars[var] = nil
      end
    end
    if next(vars) == nil then registered[id] = nil end
  end
  for id, light in pairs(lights) do
    local vars = registered[id] or {}
    registered[id] = vars
    for _, var in ipairs(FEEDBACK) do
      if light.vars[var] and not vars[var] then
        local result = C4:RegisterVariableListener(id, var)
        if result == false then error("RegisterVariableListener") end
        vars[var] = true
      end
    end
  end
end

local function watch(handle, list)
  -- SPEC-QUESTION 3: reject empty lists and malformed IDs without changing WATCH.
  if not list or not list:match("^%d[%d,]*$") or list:match(",$") or list:find(",,", 1, true) then
    return reply(handle, "ERR LIGHT")
  end
  local lights, order, reports = {}, {}, {}
  for text in list:gmatch("%d+") do
    local id = deviceID(text)
    if not id then return reply(handle, "ERR LIGHT") end
    if not lights[id] then
      local light = { id = id, vars = { [LEVEL] = true } }
      for _, var in ipairs(FEEDBACK) do
        if var ~= LEVEL then
          local ok, raw = pcall(function() return C4:GetDeviceVariable(id, var) end)
          light.vars[var] = ok and raw ~= nil and raw ~= ""
        end
      end
      local report = lightReport(light)
      if not report then return reply(handle, "ERR LIGHT") end
      lights[id] = light
      order[#order + 1] = id
      reports[#reports + 1] = report
    end
  end
  if not guard("WATCH listeners", syncListeners, lights) then
    guard("WATCH listener rollback", syncListeners, watched)
    return reply(handle, "ERR BUSY")
  end
  watched, watchOrder = lights, order

  -- SPEC-QUESTION 1: WATCH removal revokes queued commands for the removed light.
  local kept, dropped = {}, {}
  for _, command in ipairs(queue) do
    local lane = eligible(watched[command.id], command.kind) and kept or dropped
    lane[#lane + 1] = command
  end
  queue = kept
  status()
  sendReports(handle, reports, "OK")
  for _, command in ipairs(dropped) do reply(handle, "ERR " .. command.seq .. " LIGHT") end
end

local function snapshot(handle)
  local reports = {}
  for _, id in ipairs(watchOrder) do
    local report = lightReport(watched[id])
    if not report then return reply(handle, "ERR LIGHT") end -- SPEC-QUESTION 2
    reports[#reports + 1] = report
  end
  sendReports(handle, reports, nil, "END")
end

-- Kim et al. Planckian locus approximation, as used by the previous driver.
local function cctToXY(k)
  k = math.max(1667, math.min(25000, k))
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
  return integer(Properties["Command Gap (ms)"], 1, 2147483647) or 100
end

local function cancel(timer)
  if timer then pcall(function() timer:Cancel() end) end
end

local dispatch
local function armDispatch()
  if sendTimer then return end
  local gap = commandGap()
  local timer
  local ok = guard("Command gap timer", function()
    timer = C4:SetTimer(gap, function()
      if sendTimer ~= timer or not running then return end
      sendTimer, timerGap = nil, nil
      guard("Device command queue", dispatch)
    end, false)
    if not timer then error("SetTimer") end
  end)
  if ok then
    sendTimer, timerGap = timer, gap
  else
    local pending, handle = queue, brain
    queue = {}
    status()
    if handle then
      for _, command in ipairs(pending) do reply(handle, "ERR " .. command.seq .. " BUSY") end
    end
  end
end

dispatch = function()
  if not brain or #queue == 0 then return end
  local command = table.remove(queue, 1)
  local handle = brain
  status()
  if not eligible(watched[command.id], command.kind) then
    reply(handle, "ERR " .. command.seq .. " LIGHT")
  else
    -- Arm the cooldown even when this was the last command so a reconnect or
    -- a new command cannot bypass the gap.
    armDispatch()
    if not sendTimer then
      reply(handle, "ERR " .. command.seq .. " BUSY")
      return
    end
    local ok, result = pcall(sendDevice, command)
    if ok and result ~= false then
      reply(handle, "OK " .. command.seq)
    else
      recordError("Device send failed")
      reply(handle, "ERR " .. command.seq .. " BUSY") -- SPEC-QUESTION 5
    end
  end
  if #queue > 0 then armDispatch() end
end

local function enqueue(handle, kind, seq, idText, valueText, msText, priority)
  local id = deviceID(idText)
  local value
  if kind == "SET" then
    value = integer(valueText, 0, 100)
  else
    value = integer(valueText, 1000, 20000)
  end
  local ms = integer(msText, 0, 60000)
  if not value or not ms then return reply(handle, "ERR " .. seq .. " RANGE") end
  if not eligible(watched[id], kind) then return reply(handle, "ERR " .. seq .. " LIGHT") end
  for i, command in ipairs(queue) do
    if command.kind == kind and command.id == id then
      table.remove(queue, i)
      if not reply(handle, "ERR " .. command.seq .. " REPLACED") then return end
      break
    end
  end
  local command = { kind = kind, seq = seq, id = id, value = value, ms = ms }
  if priority then
    table.insert(queue, 1, command)
  else
    queue[#queue + 1] = command
  end
  status()
  armDispatch()
end

local function processLine(handle, line)
  if handle ~= brain then
    local token = line:match("^AUTH ([^%s%c]+) 1$")
    local configured = Properties["Brain Token"]
    if not token or configured == "" or token ~= configured then
      reply(handle, "ERR AUTH")
      closeClient(handle)
      return
    end
    if brain then closeClient(brain) end
    brain = handle
    status()
    reply(handle, "OK " .. DRIVER_VERSION .. " " .. unsignedText(BOOT_ID))
    return
  end

  if line == "SNAP" then return snapshot(handle) end
  if line == "PING" then return reply(handle, "PONG " .. automation) end
  if line == "WATCH" or line:sub(1, 6) == "WATCH " then return watch(handle, line:sub(7)) end

  local kind, seq, id, value, ms, suffix = line:match(
    "^(%u+) (%d+) ([^%s%c]+) ([^%s%c]+) ([^%s%c]+)(.*)$")
  if (kind == "SET" and (suffix == "" or suffix == " P")) or (kind == "CCT" and suffix == "") then
    return enqueue(handle, kind, seq, id, value, ms, suffix == " P")
  end
  -- SPEC-QUESTION 5: v1 supplies no generic syntax error code.
  reply(handle, "ERR")
end

local function receive(handle, data)
  if not running or not serverPort then return end
  local client = clients[handle] or { tail = "" }
  clients[handle] = client
  local pos = 1
  while pos <= #data and clients[handle] == client do
    local newline = data:find("\n", pos, true)
    local stop = newline or (#data + 1)
    if #client.tail + stop - pos > MAX_LINE then
      -- SPEC-QUESTION 5: reject an oversized line and close this stream.
      reply(handle, handle == brain and "ERR" or "ERR AUTH")
      closeClient(handle)
      return
    end
    local line = client.tail .. data:sub(pos, stop - 1)
    if not newline then
      client.tail = line
      return
    end
    client.tail = ""
    if not guard("TCP command", processLine, handle, line) then
      reply(handle, handle == brain and "ERR" or "ERR AUTH") -- SPEC-QUESTION 5
      if handle ~= brain then closeClient(handle) end
    end
    pos = newline + 1
  end
end

local function stopServer()
  local oldPort = serverPort
  serverPort = nil
  for handle in pairs(clients) do closeClient(handle) end
  if oldPort then guard("TCP server teardown", function() C4:DestroyServer() end) end
end

local function startServer()
  local port = integer(Properties["Brain Port"], 1, 65535) or 8732
  if port == serverPort then return end
  stopServer()
  if C4:CreateServer(port) == false then error("CreateServer") end
  serverPort = port
end

local function updateAutomation()
  local value = Properties["Automation"]
  if value ~= "On" and value ~= "Off" then return end
  value = value:lower()
  if value ~= automation then
    automation = value
    if brain then reply(brain, "A " .. value) end
  end
end

local function updateLogURL()
  local url = logURL()
  if configuredLogURL == url then return end
  configuredLogURL, logEntries = url, {}
  if url ~= "" then
    beacon("loaded")
    if os.date("*t").hour >= 12 then beaconDay = os.date("%Y-%m-%d") end
  end
end

function OnDriverInit()
  pcall(function() C4:UpdateProperty("Driver Version", DRIVER_VERSION) end)
  if addedVariables then return end
  addedVariables = true
  if type(PersistData) == "table" and type(PersistData.actuatorLastError) == "string" then
    lastError = PersistData.actuatorLastError
  end
  pcall(function() C4:AddVariable("HEARTBEAT", "", "STRING", true, false) end)
  pcall(function() C4:AddVariable("LAST_ERROR", lastError, "STRING", true, false) end)
  pcall(function() C4:SetVariable("LAST_ERROR", lastError) end)
  property("Last Error", lastError)
end

function OnDriverLateInit()
  if running then return end
  running = true
  guard("Late init", function()
    configuredToken = Properties["Brain Token"]
    updateAutomation()
    status()
    updateLogURL()
  end)
  guard("Heartbeat", heartbeat)
  guard("Heartbeat timer", function()
    heartbeatTimer = C4:SetTimer(300000, function()
      if running then guard("Heartbeat", heartbeat) end
    end, true)
  end)
  guard("Remote log timer", function()
    logTimer = C4:SetTimer(15000, function()
      if running then guard("Remote log", flushRemoteLog) end
    end, true)
  end)
  guard("TCP server start", startServer)
end

function OnPropertyChanged(name)
  if not running then return end
  guard("Property change", function()
    if name == "Brain Port" then
      startServer()
    elseif name == "Brain Token" and Properties["Brain Token"] ~= configuredToken then
      configuredToken = Properties["Brain Token"]
      for handle in pairs(clients) do closeClient(handle) end
    elseif name == "Command Gap (ms)" and sendTimer and commandGap() > timerGap then
      -- SPEC-QUESTION 9: take a longer gap from this point, retaining any old cooldown on decreases.
      cancel(sendTimer)
      sendTimer, timerGap = nil, nil
      armDispatch()
    elseif name == "Automation" then
      updateAutomation()
    elseif name == "Remote Log URL" then
      updateLogURL()
    end
  end)
end

function OnServerDataIn(handle, data)
  guard("TCP input", receive, handle, data)
end

function OnServerConnectionStatusChanged(handle, _, _state)
  -- SPEC-QUESTION 6: any connection status edge invalidates old data for this handle.
  guard("TCP status", forgetClient, handle)
end

function OnWatchedVariableChanged(device, var, value)
  guard("Light feedback", function()
    if not brain then return end
    local light = watched[tonumber(device)]
    var = tonumber(var)
    if not light or not light.vars[var] then return end
    local report = lightReport(light, var, value)
    if report then
      sendReports(brain, { report })
    else
      recordError("Light feedback unavailable") -- SPEC-QUESTION 2
    end
  end)
end

function ExecuteCommand(command, params)
  guard("Driver command", function()
    if command == "Automation On" or command == "Automation Off" then
      -- SPEC-QUESTION 7: use the same commands for Composer programming.
      local value = command == "Automation On" and "On" or "Off"
      local ok, result = property("Automation", value)
      if ok and result ~= false then updateAutomation() else recordError("Automation update failed") end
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
  sendTimer, timerGap, heartbeatTimer, logTimer = nil, nil, nil, nil
  queue, watched, watchOrder, logEntries = {}, {}, {}, {}
  for id, vars in pairs(registered) do
    for var in pairs(vars) do
      pcall(function() C4:UnregisterVariableListener(id, var) end)
    end
  end
  registered = {}
  status()
end
