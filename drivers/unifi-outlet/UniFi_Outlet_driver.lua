-- UniFi Outlet (child) driver for Control4 OS 3.4.x. Version 1.0.11 (UNTESTED on hardware).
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
-- 1.0.8: add the "Power Cycle" action (UO_POWER_CYCLE). 1.0.9 moves cycle timing, restore retries and
-- cancellation into the parent controller (1.0.24), where every write is visible. The child sends
-- UO_POWER_CYCLE {KEY, DELAY} using Power Cycle Delay Seconds (default 10, range 1..300). A repeat sends a
-- new request; if the repeat's OFF write fails, the parent resumes an earlier cycle that may have turned
-- the outlet OFF or still owes a newer ON, while that cycle has restore attempts left. Manual
-- relay commands still send UO_COMMAND and the parent cancels any pending restore. Unbind sends
-- UO_UNREGISTER and leaves the outlet OFF. 1.0.10: OnDriverDestroyed no longer sends a cancel, because
-- Director may call it on a child driver update or shutdown while the parent's persisted restore should
-- keep running; only an explicit unbind or Device ID/Outlet Index change cancels. A Device ID or Outlet
-- Index change sends UO_POWER_CYCLE_CANCEL with RESTORE=ON to restore the old outlet at once when the
-- parent is still bound (the parent retries that ON), then registers the new outlet.

local DRIVER_VERSION = "1.0.11"
local CONTROLLER_BINDING = 1
local PROXY_BINDING = 5001
local DEFAULT_CYCLE_DELAY = 10
local MIN_CYCLE_DELAY = 1
local MAX_CYCLE_DELAY = 300

local g_state = nil  -- true = ON, false = OFF, nil = unknown
local g_startTimer = nil
local g_varAdded = false
local g_varValue = nil  -- last OutletState written (dedup)
local g_boundParent = nil  -- parent device id seen on the last bind event
local g_key = nil          -- outlet key last registered or used to start a cycle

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
  local ok, sent = pcall(function() return C4:SendToDevice(pid, cmd, params or {}) end)
  return ok and sent ~= false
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
  local key = myKey()
  if sendToParent("UO_REGISTER", { CHILD_ID = tostring(cid), KEY = key }) then
    g_key = key
    logv("Registered " .. key .. " with UniFi Controller")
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

-- Ask the parent to cancel a pending cycle for key. restore=true also writes ON to the old key right away
-- with retries (property change); restore=false leaves it OFF (unbind). Best effort: no parent is a no-op.
local function cancelParentPowerCycle(key, restore)
  if not key or key == "" then return false end
  if not parentId() then return false end
  local params = { KEY = key, RESTORE = restore and "ON" or "OFF" }
  if sendToParent("UO_POWER_CYCLE_CANCEL", params) then
    logv("Power cycle cancel sent for " .. key .. (restore and " (restore ON)" or ""))
    return true
  end
  logv("Power cycle cancel send failed for " .. key)
  return false
end

local function cycleDelaySeconds()
  local n = tonumber(prop("Power Cycle Delay Seconds"))
  if not n or n ~= n then n = DEFAULT_CYCLE_DELAY end
  n = math.floor(n)
  if n < MIN_CYCLE_DELAY then n = MIN_CYCLE_DELAY end
  if n > MAX_CYCLE_DELAY then n = MAX_CYCLE_DELAY end
  return n
end

-- Ask the parent (1.0.25+) to own the complete cycle: OFF, wait, restore ON with retries. The parent sees
-- every write for this key, so page commands, manual relay commands and repeat cycles can cancel it, and
-- unbind/property changes arrive as explicit cancellations. A child driver destroy is not a cancellation:
-- the parent persists a pending restore across reloads/restarts.
local function powerCycle()
  if prop("Device ID") == "" then
    logv("Set Device ID and Outlet Index (copy them from the UniFi Controller 'Discovered Outlets' property)")
    return false
  end
  local key = myKey()
  local pid = parentId()
  if not pid then
    logv("Parent UniFi Controller is not bound to connection 1; power cycle not started")
    return false
  end
  local seconds = cycleDelaySeconds()
  if not sendToParent("UO_POWER_CYCLE", { KEY = key, DELAY = seconds }) then
    logv("Power cycle request failed for " .. key)
    return false
  end
  g_key = key
  logv("Power cycle requested for " .. key .. ": OFF, then ON after " .. seconds .. " s")
  return true
end

-- Page-free relay commands from Navigator / Composer / programming. The parent cancels any pending power
-- cycle for the key when it receives UO_COMMAND (and any page command does the same inside the parent).
local function manualRelay(action)
  sendToParent("UO_COMMAND", { KEY = myKey(), ACTION = action })
end

local RFP = {}
RFP.CLOSE = function() manualRelay("ON") end
RFP.OPEN = function() manualRelay("OFF") end
RFP.TOGGLE = function() manualRelay("TOGGLE") end
RFP.SYNCHRONIZE = function() publish() end

function ReceivedFromProxy(idBinding, strCommand, tParams)
  if idBinding == PROXY_BINDING and RFP[strCommand] then RFP[strCommand](tParams) end
end

function OnDriverInit()
  pcall(function() C4:UpdateProperty("Driver Version", DRIVER_VERSION) end)
  g_key = myKey()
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
  -- Do not send UO_POWER_CYCLE_CANCEL: Director may destroy the child on a driver update or shutdown.
  -- The parent persists and resumes any pending restore; unbind and key changes still cancel explicitly.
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
  if strProperty == "Device ID" or strProperty == "Outlet Index" then
    local newKey = myKey()
    if g_key and g_key ~= newKey then
      cancelParentPowerCycle(g_key, true)
    end
    g_key = newKey
    register()
  end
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
  if strCommand == "UO_POWER_CYCLE" then powerCycle(); return end
  logv("Unhandled ExecuteCommand: " .. tostring(strCommand))
end
