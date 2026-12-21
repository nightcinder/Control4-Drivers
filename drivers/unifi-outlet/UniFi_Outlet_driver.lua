-- UniFi Outlet (child) driver for Control4 OS 3.4.x. Version 1.0.7 (UNTESTED on hardware).
-- One instance per outlet. Bound to the UniFi Controller parent over connection 1. The relay proxy (5001)
-- sends CLOSE (= outlet ON), OPEN (= outlet OFF) and TOGGLE to the parent; the parent polls state and pushes
-- it back as UO_STATUS. Relay notifications: CLOSED = ON, OPENED = OFF.
-- Proxy choice: "relay" (class RELAY), the same native on/off proxy family the repo uses for relay-style devices.
-- Director variable (1.0.5) on this driver's own item, written only when it changes, when UO_STATUS arrives:
--   OutletState  STRING  on | off | unknown (unknown = the parent does not see this outlet)
-- 1.0.6: handle OnBindingChanged on connection 1 so late binds and rebinds re-register with the parent,
-- and unbinds clear state and publish Unknown / OutletState=unknown.
-- 1.0.7: on unbind (or a rebind straight to another controller) send UO_UNREGISTER to the old parent so it
-- stops sending UO_STATUS. UO_STATUS is ignored while unbound, and when it names a PARENT_ID that is not the
-- bound parent (a stale parent still polling), so an old controller cannot overwrite state.

local DRIVER_VERSION = "1.0.7"
local CONTROLLER_BINDING = 1
local PROXY_BINDING = 5001

local g_state = nil  -- true = ON, false = OFF, nil = unknown
local g_startTimer = nil
local g_varAdded = false
local g_varValue = nil  -- last OutletState written (dedup)
local g_boundParent = nil  -- parent device id seen on the last bind event

local function prop(name) return (Properties and Properties[name]) or "" end

local function logv(msg)
  print("[UniFi Outlet] " .. tostring(msg))
end

local function myKey()
  local idx = tonumber(prop("Outlet Index")) or 1
  return prop("Device ID") .. ":" .. idx
end

local function parentId()
  local ok, id = pcall(function() return C4:GetBoundProviderDevice(C4:GetDeviceID(), CONTROLLER_BINDING) end)
  if ok and id and tonumber(id) and tonumber(id) > 0 then return tonumber(id) end
  return nil
end

local function sendToParent(cmd, params)
  local pid = parentId()
  if not pid then
    logv("Parent UniFi Controller is not bound to connection 1")
    return false
  end
  local ok = pcall(function() C4:SendToDevice(pid, cmd, params or {}) end)
  return ok
end

-- Once per driver load. AddVariable on an existing name (driver update) fails harmlessly and keeps the value.
local function ensureVariable()
  if g_varAdded then return end
  pcall(function() C4:AddVariable("OutletState", "unknown", "STRING", true, false) end)
  g_varAdded = true
end

local function setStateVar()
  local v = g_state == nil and "unknown" or (g_state and "on" or "off")
  if v == g_varValue then return end
  local ok = pcall(function() C4:SetVariable("OutletState", v) end)
  if ok then g_varValue = v end
end

local function publish()
  local text = g_state == nil and "Unknown" or (g_state and "On" or "Off")
  pcall(function() C4:UpdateProperty("Outlet State", text) end)
  if g_state == nil then return end
  pcall(function() C4:SendToProxy(PROXY_BINDING, g_state and "CLOSED" or "OPENED", {}, "NOTIFY") end)
end

local function register()
  if prop("Device ID") == "" then
    logv("Set Device ID and Outlet Index (copy them from the UniFi Controller 'Discovered Outlets' property)")
    return
  end
  local cid = C4:GetDeviceID()
  if sendToParent("UO_REGISTER", { CHILD_ID = tostring(cid), KEY = myKey() }) then
    logv("Registered " .. myKey() .. " with UniFi Controller")
  end
end

-- Tell an old parent to drop this child so its polls stop reaching us.
local function unregisterFrom(oldParentId)
  if not oldParentId or oldParentId <= 0 then return end
  local ok = pcall(function()
    C4:SendToDevice(oldParentId, "UO_UNREGISTER", { CHILD_ID = tostring(C4:GetDeviceID()), KEY = myKey() })
  end)
  if ok then logv("Unregistered " .. myKey() .. " from old UniFi Controller") end
end

-- Page-free relay commands from Navigator / Composer / programming
local RFP = {}
RFP.CLOSE = function() sendToParent("UO_COMMAND", { KEY = myKey(), ACTION = "ON" }) end
RFP.OPEN = function() sendToParent("UO_COMMAND", { KEY = myKey(), ACTION = "OFF" }) end
RFP.TOGGLE = function() sendToParent("UO_COMMAND", { KEY = myKey(), ACTION = "TOGGLE" }) end
RFP.SYNCHRONIZE = function() publish() end

function ReceivedFromProxy(idBinding, strCommand, tParams)
  if idBinding == PROXY_BINDING and RFP[strCommand] then RFP[strCommand](tParams) end
end

function OnDriverInit()
  pcall(function() C4:UpdateProperty("Driver Version", DRIVER_VERSION) end)
  ensureVariable()
end

function OnDriverLateInit()
  pcall(function() C4:UpdateProperty("Driver Version", DRIVER_VERSION) end)
  local ok, timer = pcall(function()
    return C4:SetTimer(3000, function() g_startTimer = nil; register() end)
  end)
  if ok then g_startTimer = timer end
end

function OnDriverDestroyed()
  if g_startTimer then pcall(function() g_startTimer:Cancel() end); g_startTimer = nil end
end

function OnBindingChanged(idBinding, strClass, bIsBound, otherDeviceId, otherBindingId)
  if idBinding ~= CONTROLLER_BINDING then return end
  if bIsBound then
    local newId = tonumber(otherDeviceId)
    if g_boundParent and newId and g_boundParent ~= newId then unregisterFrom(g_boundParent) end
    g_boundParent = newId
    logv("Bound to UniFi Controller; registering")
    register()
  else
    logv("Unbound from UniFi Controller; state set to Unknown")
    unregisterFrom(tonumber(otherDeviceId) or g_boundParent)
    g_boundParent = nil
    g_state = nil
    publish()
    setStateVar()
  end
end

function OnPropertyChanged(strProperty)
  if strProperty == "Device ID" or strProperty == "Outlet Index" then register() end
end

function ExecuteCommand(strCommand, tParams)
  tParams = tParams or {}
  if strCommand == "LUA_ACTION" and tParams.ACTION then
    strCommand = tostring(tParams.ACTION)
  end
  if strCommand == "UO_STATUS" then
    if tostring(tParams.KEY or "") ~= myKey() then return end
    local pid = parentId()
    if not pid then return end  -- unbound: a stale parent must not republish state
    if tParams.PARENT_ID and tonumber(tParams.PARENT_ID) ~= pid then return end  -- not the bound parent
    if tParams.STATE == "ON" then g_state = true
    elseif tParams.STATE == "OFF" then g_state = false
    else g_state = nil end
    publish()
    setStateVar()
    return
  end
  if strCommand == "UO_REFRESH" then register(); return end
  logv("Unhandled ExecuteCommand: " .. tostring(strCommand))
end
