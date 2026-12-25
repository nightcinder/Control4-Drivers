--[[
  SmartHQ Hood Light (child) for Control4 DriverWorks, OS 3.4.x
  Version: 0.3.7  (0.3.7: Appliance ID is blank by default; 0.3.6: registers when it is bound to the parent after loading; variables and 0.3.4 feedback fix UNTESTED in Composer/Director; see docs/smarthq.md)

  The hood light as a light_v2 proxy (binding 5001), so it can sit in a room for lighting automation.
  Levels: off=0, dim=33, high=100. A Control4 ON sends high. SET_LEVEL and RAMP_TO_LEVEL: 0 sends off,
  1-66 sends dim, 67-100 sends high.
  Bind its "SmartHQ Bridge" connection to the SmartHQ Bridge (parent) driver. The parent does the
  actual write (POST /appliances/{hood}/command on the liesa bridge) and sends the new state back.

  Messages (C4:SendToDevice):
    to parent:   SH_REGISTER {CHILD_ID, APPLIANCE_ID, KIND = "hood"}
                 SH_HOOD_CMD {CHILD_ID, APPLIANCE_ID, LEVEL = off|dim|on}
    from parent: SH_STATUS {STATE = OFF|DIM|HIGH, FAN, ONLINE}, SH_PARENT {REACHABLE}, SH_HELLO {}

  Feedback to Control4 (0.3.4): LIGHT_LEVEL and LIGHT_BRIGHTNESS_CHANGED {LIGHT_BRIGHTNESS_CURRENT}
  with 0, 33 or 100, the same light_v2 notifies the working LIFX LAN driver sends. 0.3.3 and earlier
  sent ON / OFF / LIGHT_CHANGED, which light_v2 ignores, so Navigator never showed the hood state
  (seen live 2026-11-26: hood HIGH, item 547 LIGHT_STATE 0).

  Director variables (0.3.5) on this driver's own item, so readers that poll driver items
  (c4-bridge -> Loki) see hood changes; the light proxy item is not polled. Each is written only
  when its value changes, where SH_STATUS / SH_PARENT arrive. Never reset on init.
    LightState       STRING  off | dim | high | unknown
    LightLevel       NUMBER  0 | 33 | 100 (same as the proxy feedback)
    FanSpeed         STRING  hood fan ERD lower-cased: off | low | med | high | boost | unknown
    Online           BOOL    1 = SmartHQ reports the hood online, 0 = offline
    BridgeReachable  BOOL    1 = the SmartHQ Bridge parent reaches the liesa bridge, 0 = not
]]

local DRIVER_VERSION = "0.3.7"
local BRIDGE_BINDING = 1
local PROXY_BINDING = 5001
local APPLIANCE_KIND = "hood"

local lastLevel = nil   -- "off", "dim" or "on" as last reported to Control4

local HOOD_VARS = {
  { "LightState",      "unknown", "STRING" },
  { "LightLevel",      "0",       "NUMBER" },
  { "FanSpeed",        "unknown", "STRING" },
  { "Online",          "0",       "BOOL" },
  { "BridgeReachable", "0",       "BOOL" },
}
local varsAdded = false
local varValues = {}    -- last value written per variable (dedup)

-- ============================================================================
-- Helpers
-- ============================================================================
local function trim(s)
  if s == nil then return "" end
  return (tostring(s):gsub("^%s+", ""):gsub("%s+$", ""))
end

local function prop(name)
  local v = nil
  pcall(function() v = Properties[name] end)
  return trim(v)
end

local function setProp(name, value)
  pcall(function() C4:UpdateProperty(name, tostring(value or "")) end)
end

local function setStatus(text)
  setProp("Status", text)
  print("SmartHQ hood: " .. tostring(text))
end

-- Once per driver load. AddVariable on an existing name (driver update) fails harmlessly
-- and keeps the stored value.
local function ensureVariables()
  if varsAdded then return end
  for _, d in ipairs(HOOD_VARS) do
    pcall(function() C4:AddVariable(d[1], d[2], d[3], true, false) end)
  end
  varsAdded = true
end

-- Writes only when the value differs from the last write. Returns true when it wrote.
local function setVar(name, value)
  local v = tostring(value == nil and "" or value)
  if varValues[name] == v then return false end
  local ok = pcall(function() C4:SetVariable(name, v) end)
  if ok then varValues[name] = v end
  return ok
end

local function sendToParent(cmd, params)
  local ok, pid = pcall(function() return C4:GetBoundProviderDevice(C4:GetDeviceID(), BRIDGE_BINDING) end)
  pid = ok and tonumber(pid) or nil
  if not pid or pid <= 0 then
    setStatus("Not connected: bind SmartHQ Bridge in Connections")
    return false
  end
  pcall(function() C4:SendToDevice(pid, cmd, params or {}) end)
  return true
end

local function register()
  local appId = prop("Appliance ID")
  if appId == "" then setStatus("Set the Appliance ID"); return end
  local cid = 0
  pcall(function() cid = C4:GetDeviceID() end)
  if sendToParent("SH_REGISTER", { CHILD_ID = tostring(cid), APPLIANCE_ID = appId, KIND = APPLIANCE_KIND }) then
    setStatus("Waiting for SmartHQ Bridge")
  end
end

-- ============================================================================
-- Light feedback to Control4
-- ============================================================================
local function levelPct(level)
  return (level == "dim") and 33 or (level == "on" and 100 or 0)
end

local function notifyLevel(level)
  if level == lastLevel then return end
  lastLevel = level
  local pct = levelPct(level)
  pcall(function()
    C4:SendToProxy(PROXY_BINDING, "LIGHT_LEVEL", tostring(pct))
    C4:SendToProxy(PROXY_BINDING, "LIGHT_BRIGHTNESS_CHANGED", { LIGHT_BRIGHTNESS_CURRENT = pct })
  end)
end

local function notifyOnline(online)
  pcall(function()
    C4:SendToProxy(PROXY_BINDING, "ONLINE_CHANGED", { STATE = online and "true" or "false" })
  end)
end

-- Parent sends STATE as OFF, DIM or HIGH (ERD HOOD_LIGHT_LEVEL names).
local function applyStatus(s)
  if s.ONLINE ~= nil and tostring(s.ONLINE) ~= "" then
    local online = tostring(s.ONLINE) ~= "false"
    notifyOnline(online)
    setVar("Online", online and "1" or "0")
  end
  local fan = trim(s.FAN)
  if fan ~= "" then setVar("FanSpeed", string.lower(fan)) end
  local st = string.upper(s.STATE or "")
  local level
  if st == "HIGH" or st == "ON" then level = "on"
  elseif st == "DIM" then level = "dim"
  elseif st == "OFF" then level = "off"
  else return end   -- unknown or empty: keep the last level
  setStatus("Hood light " .. st:lower() .. ", fan " .. (s.FAN or "?"))
  notifyLevel(level)
  setVar("LightState", (level == "on") and "high" or level)
  setVar("LightLevel", levelPct(level))
end

-- ============================================================================
-- Commands from Navigator / programming
-- ============================================================================
local function sendLevel(level)
  local cid = 0
  pcall(function() cid = C4:GetDeviceID() end)
  sendToParent("SH_HOOD_CMD", { CHILD_ID = tostring(cid), APPLIANCE_ID = prop("Appliance ID"), LEVEL = level })
end

function ReceivedFromProxy(idBinding, strCommand, tParams)
  if idBinding ~= PROXY_BINDING then return end
  tParams = tParams or {}
  if strCommand == "ON" then
    sendLevel("on")
  elseif strCommand == "OFF" then
    sendLevel("off")
  elseif strCommand == "TOGGLE" then
    if lastLevel ~= nil and lastLevel ~= "off" then sendLevel("off") else sendLevel("on") end
  elseif strCommand == "SET_LEVEL" or strCommand == "RAMP_TO_LEVEL" or strCommand == "SET_BRIGHTNESS_TARGET" then
    -- light_v2 (Navigator slider) sends LIGHT_BRIGHTNESS_TARGET; older callers send LEVEL.
    local lvl = tonumber(tParams.LIGHT_BRIGHTNESS_TARGET) or tonumber(tParams.LEVEL) or tonumber(tParams.BRIGHTNESS) or 0
    if lvl <= 0 then sendLevel("off")
    elseif lvl <= 66 then sendLevel("dim")
    else sendLevel("on")
    end
  elseif strCommand == "GET_CONNECTED_STATE" then
    notifyOnline(true)
  end
end

-- ============================================================================
-- Driver callbacks
-- ============================================================================
function ExecuteCommand(strCommand, tParams)
  tParams = tParams or {}
  if strCommand == "SH_STATUS" then
    applyStatus(tParams)
  elseif strCommand == "SH_PARENT" then
    local reach = tostring(tParams.REACHABLE or "")
    if reach == "false" then setStatus("SmartHQ Bridge unreachable") end
    if reach ~= "" then setVar("BridgeReachable", (reach == "false") and "0" or "1") end
  elseif strCommand == "SH_HELLO" then
    register()
  elseif strCommand == "SH_CONFIGURE" then
    -- Sent once by a parent that created this child (0.3.3). Hood has no Appliance Type.
    local appId = trim(tParams.APPLIANCE_ID or "")
    if appId ~= "" then
      setProp("Appliance ID", appId)
      register()
    end
  end
end

function OnBindingChanged(idBinding, strClass, bIsBound, otherDeviceId, otherBindingId)
  if idBinding ~= BRIDGE_BINDING then return end
  if bIsBound then
    register()
  else
    setStatus("Not connected: bind SmartHQ Bridge in Connections")
  end
end

function OnDriverInit()
  setProp("Driver Version", DRIVER_VERSION)
  ensureVariables()
  setStatus("Starting")
end

function OnDriverLateInit()
  register()
end

function OnPropertyChanged(name)
  if name == "Appliance ID" then
    lastLevel = nil
    -- A different appliance: the old values no longer describe it.
    setVar("LightState", "unknown")
    setVar("FanSpeed", "unknown")
    register()
  end
end
