--[[
  SwitchBot Curtain (child) driver for Control4 (OS 3.4.x)
  Version: 2.1.8
  Changelog 2.1.8: Low Battery fires once when the battery falls below the threshold, not on every status.
    It can fire again after the battery has been at or above the threshold.
  Changelog 2.1.7: a poll sends STOPPED (and logs it) only when the level differs from the last one sent.
    Audit 2026-12-06: 502 of 521 remote log lines a day were STOPPED re-sending the same LEVEL on every
    status poll (twice per poll for a motor pair). The first status after load, a re-register (parent
    restart or rebind, device change) or an Invert Level change is always sent; a command still sends its
    target level at once, as before.
  Changelog 2.1.6: open and close go through setPosition (the SwitchBot command the Control4 blind proxy itself
    uses), not turnOn/turnOff. Evidence 2026-12-01 22:44: a single UP to the Lounge proxy sent setPosition
    0,ff,0 and the curtain moved 90 -> 0, and DOWN sent setPosition and moved it back, while the DLS OPEN at
    07:36 (turnOn) and CLOSE at 17:09 (turnOff) were accepted by the cloud with statusCode 100 and moved
    nothing. turnOn/turnOff stay unused except pause; setLevel also applies Invert Level.
  Changelog 2.1.5: accept SET_POSITION with POSITION (the DLS curtain automation sends {POSITION=n}), not
    only LEVEL, so the schedule can drive the curtain; remote log to a Loki push URL like the DLS driver;
    "Last Command Result" property shows whether the parent took the last command, so a silent cloud
    failure is visible in Composer. Found 2026-12-01: DLS sent SET_POSITION and the level read nil -> 0,
    while the Director log (the only trace) is not forwarded anywhere.
  Changelog 2.1.4: accept SB_CONFIGURE from parent for auto-created child drivers
  Changelog 2.1.2: descriptions show device name and parameter values in Composer programming
  One instance = one window: a SwitchBot Curtain/Blind (Device), optionally a second unpaired motor
  (Second Device ID). It has no Token or Secret: bind its SwitchBot connection to a "SwitchBot Cloud"
  (parent) driver, which talks to the SwitchBot cloud API and polls status for every child.

  Messages (C4:SendToDevice, arrive in ExecuteCommand):
    to parent:   SB_REGISTER {CHILD_ID, IDS}, SB_COMMAND {IDS, COMMAND, PARAMETER}, SB_POLL {IDS}
    from parent: SB_STATUS {DEVICE_ID, POSITION, MOVING, BATTERY}, SB_PARENT_STATUS {TEXT}, SB_HELLO,
                 SB_DEVICES {LIST}, SB_CONFIGURE {DEVICE, LIST}
]]

local DRIVER_VERSION = "2.1.8"
local PROXY_BINDING = 5001
local CLOUD_BINDING = 1
local COMMAND_DEBOUNCE_MS = 800   -- rapid button presses collapse into the last one
local FOLLOWUP_FIRST_MS = 6000    -- first status check after a command
local FOLLOWUP_MS = 4000          -- later checks while the curtain is moving
local HOLD_SECONDS = 30           -- cloud status is stale this long after a command
local MAX_FOLLOWUPS = 30          -- stop chasing after about two minutes
local LEVEL_TOLERANCE = 5         -- close enough to the target level

local state = {
  lastLevel = nil,
  cmdTimer = nil,      -- debounce timer for the pending command
  pending = nil,       -- {command, parameter} waiting to be sent
  followTimer = nil,   -- single follow-up status poll
  followCount = 0,
  targetLevel = nil,   -- level the last command is heading to
  proxySetup = false,  -- SET_CAN_STOP / SET_HAS_LEVEL sent to the proxy
  lowBattery = false,  -- Low Battery has fired; cleared at or above the threshold (2.1.8)
  sentLevel = nil,     -- LEVEL of the last STOPPED sent to the proxy; nil = send the next one (2.1.7)
  holdUntil = 0,       -- os.time() until which a non-matching idle status is treated as stale
  remoteTimer = nil,   -- self-rearming flush of the remote log (2.1.5)
  dev = {},            -- latest status per device ID
}
local startTimers = {}

local function prop(name)
  local ok, v = pcall(function() return Properties[name] end)
  if ok then return v end
  return nil
end

local function setProp(name, value)
  local v = (type(value) == "number") and value or tostring(value)
  pcall(function() C4:UpdateProperty(name, v) end)
end

-- ============================================================================
-- Remote log (2.1.5)
-- ============================================================================
-- Same scheme as the DLS driver: lines are buffered and posted to a Loki push endpoint (an Alloy
-- loki.source.api receiver) every 15 s, so the Director log can be read over the network. The SwitchBot
-- driver used to log only to the Director, so a command that failed silently left no trace anywhere.
local REMOTE_LOG_MAX = 500
local REMOTE_LOG_RETRIES = 3
local remoteBuf, remoteSec, remoteSeq = {}, 0, 0
local remoteBusy, remoteInflight, remoteInflightId, remotePostId = false, nil, 0, 0
local remoteFailWhy = nil

local function remoteLogUrl()
  local ok, url = pcall(function() return Properties["Remote Log URL"] end)
  if not ok or type(url) ~= "string" then return "" end
  return (url:gsub("^%s+", ""):gsub("%s+$", ""))
end

local function remoteLog(line)
  if remoteLogUrl() == "" then return end
  local t = os.time()
  if t == remoteSec then remoteSeq = remoteSeq + 1 else remoteSec, remoteSeq = t, 0 end
  if #remoteBuf >= REMOTE_LOG_MAX then table.remove(remoteBuf, 1) end
  remoteBuf[#remoteBuf + 1] = { string.format("%d%09d", t, remoteSeq * 1000), line }
end

local function remoteRequeue(batch)
  local merged = {}
  for _, v in ipairs(batch) do
    v[3] = (v[3] or 0) + 1
    if v[3] <= REMOTE_LOG_RETRIES then merged[#merged + 1] = v end
  end
  for _, v in ipairs(remoteBuf) do merged[#merged + 1] = v end
  while #merged > REMOTE_LOG_MAX do table.remove(merged, 1) end
  remoteBuf = merged
end

local function flushRemoteLog()
  local url = remoteLogUrl()
  if url == "" then remoteBuf = {} remoteInflight = nil return end
  if remoteBusy and os.time() - remoteBusy < 60 then return end    -- a lost callback frees the slot after 60 s
  if remoteBusy and remoteInflight then
    remoteRequeue(remoteInflight)
    remoteInflight, remoteBusy, remoteInflightId = nil, false, 0
  end
  if #remoteBuf == 0 then return end
  local batch = remoteBuf
  remoteBuf = {}
  -- JSON built by hand: C4:JsonEncode writes Lua arrays as objects, which Loki rejects with 400.
  local function jstr(s)
    s = tostring(s):gsub('[%c"\\]', function(c)
      if c == '"' then return '\\"' elseif c == "\\" then return "\\\\"
      elseif c == "\n" then return "\\n" elseif c == "\r" then return "\\r" elseif c == "\t" then return "\\t"
      else return string.format("\\u%04x", c:byte()) end
    end)
    return '"' .. s .. '"'
  end
  local vals = {}
  for i, v in ipairs(batch) do vals[i] = "[" .. jstr(v[1]) .. "," .. jstr(v[2]) .. "]" end
  local body = '{"streams":[{"stream":{"job":"control4","driver":"switchbot","version":' .. jstr(DRIVER_VERSION)
    .. '},"values":[' .. table.concat(vals, ",") .. ']}]}'
  remoteBusy = os.time()
  remotePostId = remotePostId + 1
  local myId = remotePostId
  remoteInflight, remoteInflightId = batch, myId
  local ok, perr = pcall(function()
    C4:urlPost(url, body, { ["Content-Type"] = "application/json" }, false,
      function(_, _, responseCode, _, strError)
        if remoteInflightId ~= myId then return end
        remoteBusy, remoteInflight, remoteInflightId = false, nil, 0
        local code = tonumber(responseCode) or 0
        if code < 200 or code >= 300 then
          if not (strError and strError ~= "") and code >= 400 and code < 500 and code ~= 429 then
            print("[SwitchBot Curtain] remote log post rejected " .. tostring(code))
          else
            remoteRequeue(batch)
            local why = tostring(strError) .. " " .. tostring(responseCode)
            if why ~= remoteFailWhy then
              remoteFailWhy = why
              remoteLog("remote log post failed " .. why)
            end
          end
        else
          remoteFailWhy = nil
        end
      end)
  end)
  if not ok then
    remoteBusy, remoteInflight, remoteInflightId = false, nil, 0
    remoteRequeue(batch)
    local why = "urlPost error " .. tostring(perr)
    if why ~= remoteFailWhy then remoteFailWhy = why remoteLog("remote log post failed " .. why) end
  end
end

local function dbg(...)
  local n, parts = select("#", ...), {}
  for i = 1, n do parts[i] = tostring((select(i, ...))) end
  local line = table.concat(parts, " ")
  pcall(function() print("[SwitchBot Curtain] " .. line) end)
  remoteLog(line)
end

local function setStatus(text)
  setProp("Status", text)
  dbg(text)
end

local function stamp()
  local ok, v = pcall(os.date, "%H:%M:%S")
  return ok and v or "--:--:--"
end

local function paramsText(t)
  if type(t) ~= "table" then return tostring(t) end
  local parts = {}
  for k, v in pairs(t) do parts[#parts + 1] = tostring(k) .. "=" .. tostring(v) end
  table.sort(parts)
  return "{" .. table.concat(parts, ", ") .. "}"
end

local function clamp(n, lo, hi)
  if n < lo then return lo elseif n > hi then return hi end
  return n
end

-- Invert Level depends on how each motor was calibrated in the SwitchBot app. With False the level is the
-- SwitchBot slidePosition (100 = open on Den West); with True it is 100 - position (the Lounge pair).
local function invertLevel()
  return (prop("Invert Level") or "False") == "True"
end

local function levelToPosition(level)
  if invertLevel() then return 100 - level end
  return level
end

local function positionToLevel(pos)
  if invertLevel() then return 100 - pos end
  return pos
end

-- ============================================================================
-- Link to the parent
-- ============================================================================
-- Device and Second Device are drop-downs the parent fills from Discover ("Name [ID]"); a bare ID also works.
local function extractId(v)
  v = tostring(v or "")
  local id = v:match("%[([%w_%-]+)%]") or v:gsub("%s+", "")
  if id == "None" then return "" end
  return id
end

local function deviceIds()
  local ids = {}
  for _, name in ipairs({ "Device", "Second Device" }) do
    local v = extractId(prop(name))
    if v ~= "" and v ~= ids[1] then ids[#ids + 1] = v end
  end
  return ids
end

local function parentId()
  local ok, id = pcall(function() return C4:GetBoundProviderDevice(C4:GetDeviceID(), CLOUD_BINDING) end)
  id = ok and tonumber(id) or nil
  if id and id > 0 then return id end
  return nil
end

local function sendToParent(cmd, params)
  local pid = parentId()
  if not pid then
    setStatus("Not connected: bind SwitchBot Cloud in Connections")
    return false
  end
  pcall(function() C4:SendToDevice(pid, cmd, params or {}) end)
  return true
end

local function register()
  local ids = deviceIds()
  local cid = 0
  pcall(function() cid = C4:GetDeviceID() end)
  -- 2.1.7: a (re)register starts a new status stream, so its first status is sent to the proxy.
  state.sentLevel = nil
  if sendToParent("SB_REGISTER", { CHILD_ID = tostring(cid), IDS = table.concat(ids, ",") }) then
    setStatus(#ids == 0 and "Choose a Device" or "Waiting for SwitchBot Cloud")
  end
end

local function requestPoll()
  local ids = deviceIds()
  if #ids > 0 then sendToParent("SB_POLL", { IDS = table.concat(ids, ",") }) end
end

-- ============================================================================
-- Blind proxy notifications
-- ============================================================================
-- Names and argument shapes (SET_CAN_STOP, SET_HAS_LEVEL, STOPPED with LEVEL, sent with "NOTIFY", true) come
-- from the open-source Control4-HA-Blinds driver, which works with this proxy.
local function sendNotify(name, params)
  dbg("SendToProxy " .. name .. " " .. paramsText(params))
  pcall(function() C4:SendToProxy(PROXY_BINDING, name, params, "NOTIFY", true) end)
end

local function sendProxySetup()
  sendNotify("SET_CAN_STOP", { CAN_STOP = true })
  sendNotify("SET_HAS_LEVEL", {
    HAS_LEVEL = true,
    LEVEL_OPEN = 100,
    LEVEL_CLOSED = 0,
    LEVEL_SECONDARY_CLOSED = "",
    LEVEL_UNKNOWN = -1,
    LEVEL_DISCRETE_CONTROL = true,
    HAS_LEVEL_SECONDARY_CLOSED = false,
  })
end

-- 2.1.7: a status poll calls this with force = nil and is dropped when the level equals the last one sent,
-- since the proxy already shows it. A command passes force = true so its target always reaches the proxy.
local function sendLevelToProxy(level, force)
  if not state.proxySetup then
    state.proxySetup = true
    sendProxySetup()
  end
  if not force and state.sentLevel == level then return end
  state.sentLevel = level
  sendNotify("STOPPED", { LEVEL = level })
end

local function scheduleFollowUp(ms)
  if state.followTimer then pcall(function() state.followTimer:Cancel() end) end
  local ok, timer = pcall(function()
    return C4:SetTimer(ms, function()
      state.followTimer = nil
      requestPoll()
    end)
  end)
  if ok then state.followTimer = timer end
end

-- ============================================================================
-- Status from the parent
-- ============================================================================
local function handleStatus(body)
  if type(body.slidePosition) == "number" then
    local level = clamp(positionToLevel(body.slidePosition), 0, 100)
    local moving = body.moving == true
    local target = state.targetLevel
    local holding = target ~= nil and os.time() < state.holdUntil
    local waiting = moving or (holding and math.abs(level - target) > LEVEL_TOLERANCE)
    if waiting and state.followCount < MAX_FOLLOWUPS then
      -- Mid-move or stale cloud status: do not overwrite the expected level; check again soon.
      state.followCount = state.followCount + 1
      dbg("status level=" .. tostring(level) .. " moving="
        .. tostring(moving) .. " target=" .. tostring(target) .. ", checking again")
      scheduleFollowUp(FOLLOWUP_MS)
    else
      state.targetLevel = nil
      state.followCount = 0
      state.lastLevel = level
      sendLevelToProxy(level)
    end
  end
  if type(body.battery) == "number" then
    local bat = clamp(math.floor(body.battery + 0.5), 0, 100)
    setProp("Battery", bat)
    local threshold = tonumber(prop("Low Battery Threshold")) or 20
    if bat >= threshold then
      state.lowBattery = false
    elseif not state.lowBattery then
      state.lowBattery = true
      pcall(function() C4:FireEventByID(1) end)
    end
  end
end

-- Combine the status of one or two motors into one window: moving if either moves,
-- position is the average, battery is the lowest.
local function combineStatus(list)
  local out, posSum, posN = {}, 0, 0
  for _, b in ipairs(list) do
    if type(b.slidePosition) == "number" then posSum = posSum + b.slidePosition; posN = posN + 1 end
    if b.moving == true then out.moving = true end
    if type(b.battery) == "number" and (out.battery == nil or b.battery < out.battery) then
      out.battery = b.battery
    end
  end
  if posN > 0 then out.slidePosition = posSum / posN end
  return out
end


local function onStatus(p)
  if (prop("Status") or ""):sub(1, 7) == "Waiting" then setStatus("Online") end
  local id = tostring(p.DEVICE_ID or "")
  state.dev[id] = {
    slidePosition = tonumber(p.POSITION),
    moving = p.MOVING == "true",
    battery = tonumber(p.BATTERY),
  }
  local list = {}
  for _, did in ipairs(deviceIds()) do
    if state.dev[did] then list[#list + 1] = state.dev[did] end
  end
  if #list == 0 then return end
  handleStatus(#list == 1 and list[1] or combineStatus(list))
end

local function sendCommand(command, parameter)
  local ids = deviceIds()
  if #ids == 0 then
    setStatus("Choose a Device")
    return
  end
  if sendToParent("SB_COMMAND", { IDS = table.concat(ids, ","), COMMAND = command, PARAMETER = parameter or "default" }) then
    -- 2.1.5: the parent sends SB_PARENT_STATUS only when its text changes, so a success on a healthy
    -- system is silent. Keep the send in a property, and let the reply overwrite it when one arrives.
    setProp("Last Command Result", string.format("%s %s sent at %s", tostring(command),
      tostring(parameter or "default"), stamp()))
    dbg("command", tostring(command), tostring(parameter or "default"), "ids=" .. table.concat(ids, ","))
    scheduleFollowUp(FOLLOWUP_FIRST_MS)
  else
    setProp("Last Command Result", "not sent at " .. stamp() .. ": no parent (bind SwitchBot Cloud)")
    dbg("command not sent: no parent binding")
  end
end

local function modeParam()
  local m = prop("Mode") or "ff"
  if m ~= "ff" and m ~= "0" and m ~= "1" then m = "ff" end
  return m
end

-- Debounced command: shows the expected level at once, then sends only the latest press.
local function queueCommand(command, parameter, targetLevel)
  if state.cmdTimer then pcall(function() state.cmdTimer:Cancel() end) end
  state.pending = { command = command, parameter = parameter }
  state.followCount = 0
  if targetLevel ~= nil then
    state.targetLevel = targetLevel
    state.holdUntil = os.time() + HOLD_SECONDS
    state.lastLevel = targetLevel
    -- Shows the expected level in Navigator at once (stand-in until the moving notifications are known).
    sendLevelToProxy(targetLevel, true)
  else
    state.targetLevel = nil
  end
  local ok, timer = pcall(function()
    return C4:SetTimer(COMMAND_DEBOUNCE_MS, function()
      state.cmdTimer = nil
      local p = state.pending
      state.pending = nil
      if p then sendCommand(p.command, p.parameter) end
    end)
  end)
  if ok then
    state.cmdTimer = timer
  else
    local p = state.pending
    state.pending = nil
    sendCommand(p.command, p.parameter)
  end
end

local function levelParam(t)
  -- 2.1.5: the DLS curtain automation sends SET_POSITION with {POSITION=n}. Before this the driver read
  -- LEVEL only, so the value was nil, setLevel turned nil into 0, and every scheduled move became a close
  -- (or, when the command never reached the handler, nothing at all).
  return t.POSITION or t.Position or t.position or t.LEVEL or t.Level or t.level
end

local function setLevel(level)
  level = clamp(math.floor(tonumber(level) or 0), 0, 100)
  local pos = levelToPosition(level)
  queueCommand("setPosition", "0," .. modeParam() .. "," .. tostring(pos), level)
end


-- ============================================================================
-- Control4 entry points
-- ============================================================================
function OnDriverInit()
  -- Keep the saved selection valid in the drop-downs until the parent sends the full device list.
  for _, name in ipairs({ "Device", "Second Device" }) do
    local v = prop(name)
    if v and v ~= "" and v ~= "None" then
      pcall(function() C4:UpdatePropertyList(name, "None," .. v, v) end)
    end
  end
  setProp("Driver Version", DRIVER_VERSION)
  setStatus("Starting")
end

local function startTimer(ms, fn)
  local ok, timer = pcall(function() return C4:SetTimer(ms, fn) end)
  if ok then startTimers[#startTimers + 1] = timer end
end

-- 2.1.5: one self-rearming timer for the remote log, kept out of startTimers so the list cannot grow.
local scheduleRemoteFlush
scheduleRemoteFlush = function()
  local ok, timer = pcall(function()
    return C4:SetTimer(15000, function()
      state.remoteTimer = nil
      flushRemoteLog()
      scheduleRemoteFlush()
    end)
  end)
  if ok then state.remoteTimer = timer end
end

function OnDriverLateInit()
  state.proxySetup = false
  state.sentLevel = nil
  sendProxySetup()
  startTimer(5000, function() sendProxySetup() end)
  -- Give the parent a moment to start, then tell it which devices to poll.
  startTimer(3000, function() register() end)
  scheduleRemoteFlush()
  dbg("driver " .. DRIVER_VERSION .. " loaded, remote log " .. (remoteLogUrl() ~= "" and "on" or "off"))
end

function OnDriverDestroyed()
  if state.remoteTimer then pcall(function() state.remoteTimer:Cancel() end); state.remoteTimer = nil end
  if state.followTimer then pcall(function() state.followTimer:Cancel() end); state.followTimer = nil end
  if state.cmdTimer then pcall(function() state.cmdTimer:Cancel() end); state.cmdTimer = nil end
  for _, timer in ipairs(startTimers) do pcall(function() timer:Cancel() end) end
  startTimers = {}
end

function OnBindingChanged(idBinding, strClass, bIsBound, otherDeviceId, otherBindingId)
  if idBinding == CLOUD_BINDING and bIsBound then register() end
end

function OnPropertyChanged(strProperty)
  if strProperty == "Device" or strProperty == "Second Device" then
    state.dev = {}
    register()
  elseif strProperty == "Invert Level" then
    -- Re-read the status so Navigator shows the level under the new mapping at once.
    state.targetLevel = nil
    state.followCount = 0
    state.sentLevel = nil
    requestPoll()
  end
end

function ExecuteCommand(strCommand, tParams)
  tParams = tParams or {}
  -- Composer dispatches <actions> as ExecuteCommand("LUA_ACTION", {ACTION = <command>}).
  if strCommand == "LUA_ACTION" then
    strCommand = tParams.ACTION
    if strCommand == nil then
      dbg("LUA_ACTION with no ACTION parameter, ignoring")
      return
    end
  end
  if strCommand == "SB_STATUS" then
    onStatus(tParams)
    return
  elseif strCommand == "SB_PARENT_STATUS" then
    local text = tostring(tParams.TEXT or "")
    setStatus(text)
    setProp("Last Command Result", "cloud: " .. text .. " at " .. stamp())
    return
  elseif strCommand == "SB_DEVICES" then
    local list = tostring(tParams.LIST or "None")
    for _, name in ipairs({ "Device", "Second Device" }) do
      pcall(function() C4:UpdatePropertyList(name, list, prop(name) or "None") end)
    end
    return
  elseif strCommand == "SB_CONFIGURE" then
    -- Sent once by a parent that created this child. Leave existing manual picks untouched.
    local dev = tostring(tParams.DEVICE or "")
    if dev ~= "" and dev ~= "None" and extractId(prop("Device")) == "" then
      local list = tostring(tParams.LIST or ("None," .. dev))
      pcall(function() C4:UpdatePropertyList("Device", list, dev) end)
      pcall(function() C4:UpdatePropertyList("Second Device", list, prop("Second Device") or "None") end)
      setProp("Device", dev)
      state.dev = {}
      register()
    end
    return
  elseif strCommand == "SB_HELLO" then
    register()
    return
  end
  dbg("ExecuteCommand " .. tostring(strCommand) .. " " .. paramsText(tParams))
  if strCommand == "ACTION_OPEN" then strCommand = "Open"
  elseif strCommand == "ACTION_CLOSE" then strCommand = "Close"
  elseif strCommand == "ACTION_REFRESH" then
    requestPoll()
    return
  end
  if strCommand == "Open" or strCommand == "OPEN" then
    setLevel(100)
  elseif strCommand == "Close" or strCommand == "CLOSE" then
    setLevel(0)
  elseif strCommand == "Stop" or strCommand == "STOP" then
    queueCommand("pause", "default", nil)
  elseif strCommand == "Set Position" or strCommand == "SET_POSITION" then
    setLevel(levelParam(tParams))
  end
end

-- Proxy (shade) commands from Composer, UI and programming.
function ReceivedFromProxy(idBinding, strCommand, tParams)
  tParams = tParams or {}
  dbg("ReceivedFromProxy binding=" .. tostring(idBinding) .. " command=" .. tostring(strCommand)
    .. " params=" .. paramsText(tParams))
  -- Confirmed from a live log (2026-11-04): the Navigator open/close buttons send UP and DOWN.
  -- UP = open and DOWN = close is the assumed mapping (confirm by watching the curtain).
  if strCommand == "OPEN" or strCommand == "UP" then
    setLevel(100)
  elseif strCommand == "CLOSE" or strCommand == "DOWN" then
    setLevel(0)
  elseif strCommand == "STOP" then
    queueCommand("pause", "default", nil)
  elseif strCommand == "SET_LEVEL_TARGET" then
    -- Blind proxy: LEVEL_TARGET carries 0-100, or an open/closed marker (unverified names).
    local t = tParams.LEVEL_TARGET
    if t == "LEVEL_TARGET_OPEN" then
      setLevel(100)
    elseif t == "LEVEL_TARGET_CLOSED" then
      setLevel(0)
    else
      setLevel(t)
    end
  elseif strCommand == "TOGGLE" then
    if (state.lastLevel or 0) > 0 then
      setLevel(0)
    else
      setLevel(100)
    end
  elseif strCommand == "SET_LEVEL" then
    setLevel(tParams.LEVEL)
  elseif strCommand == "SET_POSITION" or strCommand == "Set Position" then
    -- 2.1.5: a driver (DLS) or programming can send the position by device id; accept it here too, so the
    -- command works whichever handler the Director picks.
    setLevel(levelParam(tParams))
    setProp("Last Command Result", string.format("SET_POSITION %s received at %s",
      tostring(levelParam(tParams)), stamp()))
  end
end
