-- UniFi PDU Controls (parent) driver for Control4 OS 3.4.x. Version 1.0.29 (UNTESTED on hardware).
-- Logs in to a UniFi controller, polls power outlets (USP PDU Pro, USP Plug), serves UniFi Outlet child
-- drivers over a connection, and shows a uibutton web view page listing every outlet with tap-to-toggle.
-- UNVERIFIED: API paths, outlet JSON fields, PUT body, cookie/CSRF handling, self-signed certificate
-- handling (TLS_OPTIONS key names). Raw responses are logged at Debug level (secrets masked).
--
-- Director variables (1.0.14) on this driver's own item, so readers that poll driver items
-- (c4-bridge -> Loki) see outlet changes. Each is written only when its value changes, after a
-- successful device read (or a failed one, for Online). Never reset on init.
--   Online                   BOOL  1 = last login and device read succeeded, 0 = they failed
--   Outlet_<mac>_<index>     BOOL  1 = relay on, 0 = off. <mac> is the PDU or plug MAC in lower-case hex
--                                  without colons (the device id when the controller sends no MAC),
--                                  <index> the outlet index, so the name stays the same when outlets are
--                                  renamed, reordered or added. Created when the outlet is first read.
--   UI_STATE                 STRING the web page snapshot (since 1.0.14 rewritten only when its content
--                                  changes, not on every poll; the page still gets every poll by SendDataToUI)
-- Power draw is not published: it changes on every poll. UniFi Poller already records it.
--
-- 1.0.15: a failed login now says why in Connection Status, one entry per attempt (HTTP code, transport
-- error, or HTTP 200 without a session cookie), instead of only the generic "check host, admin account" text.
--
-- 1.0.16: UniFi OS 6.1.7 answers the login with HTTP 200 but the driver found no TOKEN / unifises /
-- csrf_token cookie. Session capture no longer whitelists three cookie names: every cookie in the
-- Set-Cookie header (one string, a table, or several folded into one string) is kept and sent back, the
-- way a browser does. A 200 that still yields no session is retried once with Control4's cookie jar
-- (cookies_enable) and then logged once, with values masked: header names, cookie names, body keys.
--
-- 1.0.17: each login owns its 20 s watchdog. finishLogin cancels it, and login cancels an older one
-- before it sets a new one. Before this, a successful login left its watchdog armed; the next login
-- (session expired, or a 401 re-login) could be failed after a few seconds by that older timer with a
-- false "Login timed out" message.
--
-- 1.0.18: new UO_UNREGISTER from a child (sent when it is unbound or rebound) deletes it from g_children,
-- so notifyChildren stops sending it UO_STATUS. UO_STATUS now carries PARENT_ID (this driver's device id)
-- so a child can ignore a stale parent after a rebind.
--
-- 1.0.19: handle OnBindingChanged on connection 1 (ask newly bound children to register via UO_REFRESH,
-- drop unbound children from g_children) and reconcile C4:GetBoundConsumerDevices on each successful poll
-- so a parent reload or dropped UO_REGISTER recovers automatically.
--
-- 1.0.20: an On sent soon after an Off is no longer skipped as "already ON" while the PDU still reports its
-- old relay state. A command is skipped only when the console's setting (outlet_overrides) agrees too.

--
-- 1.0.21: property "Verify Certificate" (default Off, same options as before). On checks the console's
-- certificate and host name; it needs a certificate the controller trusts on the console.
--
-- 1.0.23 (1.0.22 was withdrawn before release): a reported relay_state of false in outlet_table or
-- outlet_overrides no longer falls through to the next source. Before this, false in outlet_table fell
-- through to a true override setting, so the outlet showed ON and an On command was skipped as "already ON".
-- TOGGLE now inverts the state shown. It inverts the setting (outlet_overrides) instead only within 60 s of
-- this driver's own successful write to that outlet, while outlet_table may still be lagging.
--
-- 1.0.24: power cycles are owned by the parent, where every queued write is visible. UO_POWER_CYCLE from a
-- child starts a cycle: OFF, then restore ON after Power Cycle Delay Seconds. A failed restore ON is retried
-- (2, 5, 10, 20 s; five attempts total) and a give-up is kept in the read-only Power Cycle Status property.
-- Any newer write for the same outlet key (page command, child command, another cycle) cancels the pending
-- cycle so its restore cannot undo the newer command. UO_POWER_CYCLE_CANCEL with RESTORE=ON cancels and
-- writes ON to the old key (child property change); without ON it cancels and leaves the outlet OFF
-- (unbind, child unregister). Console-side changes during the delay are not detected; the restore ON may
-- override a console-side OFF.
--
-- 1.0.25: an OFF write whose PUT result is ambiguous (transport error, timeout, 5xx) still runs the
-- restore ON phase because the console may have applied it; only failures before the PUT or a definite
-- 4xx refusal cancel. A newer ON write (page, child CLOSE, toggle resolving ON, property-change restore)
-- during a cycle keeps retrying ON after a transient failure until it succeeds or five attempts fail;
-- a newer OFF still cancels. Pending cycles and Power Cycle Status are saved with PersistSetValue and
-- resumed in OnDriverLateInit after a parent driver reload/restart, and a recorded give-up survives the
-- reload (Power Cycle Status is restored there, not reset to Idle). Child OnDriverDestroyed no longer cancels a pending restore, so a child update/shutdown cannot
-- drop it.
--
-- 1.0.26: a TOGGLE that resolves to OFF cancels a pending cycle before its PUT is sent, so a reload
-- while that PUT is in flight cannot restore the outlet ON. A reload before the toggle's direction is
-- known, or during an ON toggle, still restores ON (safer than leaving the outlet OFF); the
-- non-idempotent toggle is not replayed. Cycles persist an offSent flag, set just before the OFF PUT
-- (or when OFF is skipped as already OFF), so a cycle whose OFF was never sent is reported as not
-- having happened instead of being restored and reported complete. A reload while a restore attempt
-- is in flight keeps that attempt counted, so the five-attempt cap holds across reloads.
--
-- 1.0.27: a repeat Power Cycle inherits offSent/newer from the cycle it replaces, so a reload before
-- the repeat's OFF is sent still restores ON when an earlier cycle may have turned the outlet OFF.
-- An ambiguous repeat OFF keeps the new cycle and its restore when the replaced cycle never sent its
-- OFF (so there is no earlier cycle restore to resume).
--
-- 1.0.28: the delay restarts when the OFF write reports success or an ambiguous result, so time spent
-- queued or in flight no longer shortens the off period. A repeat cycle that fails no longer resumes an
-- earlier cycle past the five-attempt cap.
--
-- 1.0.29: API and login hardening, merged with the power-cycle work above.
-- Every controller API request owns a 20 s deadline and a request generation. On timeout the transfer is
-- cancelled with C4:urlCancel(ticket) (guarded for a runtime without it), the blocked operation fails or
-- advances, and a late reply is ignored, including its cookies. A login's HTTP callback and try-chain
-- continuations belong to the login sequence that started them. A connection setting change bumps a
-- settings generation, cancels the in-flight login (waiters kept for the fresh login) and every API
-- request ("settings changed"), and keeps the 60 s TOGGLE write history. Reads and 401/403 re-login
-- waiters from older settings fail instead of writing from old data. Driver destroy drops everything.
-- UO_COMMAND accepts only ON, OFF, TOGGLE, CLOSE and OPEN; anything else is logged and dropped.

local DRIVER_VERSION = "1.0.29"
-- The UniFi console ships with a self-signed certificate that Control4 cannot verify, so certificate
-- checks are off for this controller unless "Verify Certificate" is On (see tlsOptions). The options go
-- last in C4:urlGet / urlPost / urlPut (signature confirmed from the Snap One drivers-common-public
-- url.lua). The key names are UNVERIFIED on OS 3.4; if calls fail on a certificate, check them first.
local PAGE_FILE = "outlets4.html"   -- renamed every page release (Navigator caches controller:// pages)
local PAGE_BUILD = "4"              -- must match the page's PAGE_BUILD and web_view_url in driver.xml
local UI_BINDING = 5001
local CONTROLLER_BINDING = 1        -- child-facing connection on this driver
local MAX_UI_OUTLETS = 32
local WRITE_LAG_SECONDS = 60        -- how long outlet_table may lag a write (assumed, not measured)
local API_TIMEOUT_SECONDS = 20      -- every API request has its own deadline (same as the login watchdog)
local API_TIMEOUT_MS = API_TIMEOUT_SECONDS * 1000
local API_TIMEOUT_ERR = "request timed out after " .. API_TIMEOUT_SECONDS .. " s"
local API_TIMER_ERR = "request timer unavailable"
local API_SETTINGS_ERR = "settings changed"
local CYCLE_DEFAULT_DELAY = 10      -- Power Cycle Delay Seconds default when a child sends none
local CYCLE_MIN_DELAY = 1
local CYCLE_MAX_DELAY = 300
local CYCLE_MAX_ATTEMPTS = 5        -- restore ON attempts before giving up visibly
local CYCLE_RETRY_SECONDS = { 2, 5, 10, 20 }  -- wait before restore attempt 2..5
local PERSIST_CYCLES = "UniFi.PowerCycle.Cycles"
local PERSIST_STATUS = "UniFi.PowerCycle.Status"

local g_mode = nil          -- "unifi_os" or "legacy" after a good login
local g_prefix = ""         -- "/proxy/network" on UniFi OS, "" on legacy
local g_cookies = {}        -- name -> value, every cookie the console set at login (TOKEN, unifises, ...)
local g_csrf = nil
local g_loggedIn = false
local g_loginInFlight = false
local g_loginWaiters = {}
local g_outlets = {}        -- ordered list of outlet records
local g_outletByKey = {}; local g_devWatts = {}
local g_raw = {}            -- devId -> { id, name, overrides = array used as the PUT base, source }
local g_children = {}       -- child device id -> outlet key
local g_writeQueue = {}
local g_writeBusy = false
local g_writtenAt = {}      -- outlet key -> os.time() of this driver's last successful write to it
local g_cycles = {}         -- outlet key -> active power-cycle record owned by this driver
local g_restored = false    -- false until OnDriverLateInit has read persisted cycles/status
local g_loginWatch = nil
local g_loginSeq = 0        -- login generation: its watchdog, HTTP callbacks and try chain only act for it
local g_apiSeq = 0          -- request generation; a callback only settles its own live request
local g_apiLive = {}        -- generation -> live request { timer, ticket, done, ... } for in-flight API calls
local g_settingsGen = 0     -- connection settings generation; stale API retries and refreshes fail
local g_timer = nil          -- keeps a reference so Lua does not garbage-collect the timer
local g_gen = 0             -- poll timer generation
local g_uiSeq = 0
local g_status = "Not configured"
local g_clientNames = {}    -- lowercase MAC -> alias or hostname, from rest/user
local g_clientsAt = nil     -- os.time() of the last client fetch (throttle: 10 minutes)
local g_varsAdded = {}      -- variable name -> true once AddVariable ran in this load
local g_varValues = {}      -- variable name -> last value written (dedup)
local g_uiSig = nil         -- UI_STATE content without seq, as last written

local function prop(name) return (Properties and Properties[name]) or "" end

-- A new table each time: the cookie jar try adds its own key. On sends both spellings, because which
-- one OS 3.4 reads is not verified (ssl_verify_* is from Snap One's generic_http sample driver).
local function tlsOptions()
  if prop("Verify Certificate") == "On" then
    return { ssl_verify_peer = true, ssl_verify_host = true, ssl_verifypeer = 1, ssl_verifyhost = 2 }
  end
  return { ssl_verifypeer = 0, ssl_verifyhost = 0 }
end

local function logv(msg, debugOnly)
  local mode = prop("Log Mode")
  if mode == "Off" or mode == "" then return end
  if debugOnly and mode ~= "Debug" then return end
  local s = "[UniFi] " .. tostring(msg)
  print(s)
  pcall(function() C4:DebugLog(s) end)
end

-- Removes the password and session values from any text before it is logged.
local function plainReplace(s, needle, rep)
  if needle == nil or needle == "" then return s end
  local out, i = "", 1
  while true do
    local a, b = string.find(s, needle, i, true)
    if not a then return out .. string.sub(s, i) end
    out = out .. string.sub(s, i, a - 1) .. rep
    i = b + 1
  end
end

local function mask(text)
  text = tostring(text or "")
  text = plainReplace(text, prop("Password"), "***")
  for _, v in pairs(g_cookies) do text = plainReplace(text, v, "***") end
  if g_csrf then text = plainReplace(text, g_csrf, "***") end
  return text
end

local function setStatus(text)
  g_status = text
  pcall(function() C4:UpdateProperty("Connection Status", text) end)
end

-- Once per name per driver load. AddVariable on an existing name (driver update) fails harmlessly
-- and keeps the stored value.
local function ensureVar(name, default, vtype)
  if g_varsAdded[name] then return end
  pcall(function() C4:AddVariable(name, default, vtype, true, false) end)
  g_varsAdded[name] = true
end

-- Writes only when the value differs from the last write. Returns true when it wrote.
local function setVar(name, value)
  local v = tostring(value == nil and "" or value)
  if g_varValues[name] == v then return false end
  local ok = pcall(function() C4:SetVariable(name, v) end)
  if ok then g_varValues[name] = v end
  return ok
end

-- ============================================================================
-- Minimal JSON (self-contained so the package has no external library)
-- ============================================================================
local function jsonDecode(s)
  local pos = 1
  local parseValue
  local function ws() pos = string.find(s, "[^ \t\r\n]", pos) or (#s + 1) end
  local function parseString()
    pos = pos + 1
    local out = {}
    while true do
      local e = string.find(s, '["\\]', pos)
      if not e then error("unterminated string") end
      out[#out + 1] = string.sub(s, pos, e - 1)
      if string.sub(s, e, e) == '"' then pos = e + 1; break end
      local n = string.sub(s, e + 1, e + 1)
      if n == "u" then
        local code = tonumber(string.sub(s, e + 2, e + 5), 16) or 63
        out[#out + 1] = code < 128 and string.char(code) or "?"
        pos = e + 6
      else
        local map = { n = "\n", t = "\t", r = "\r", b = "\b", f = "\f" }
        out[#out + 1] = map[n] or n
        pos = e + 2
      end
    end
    return table.concat(out)
  end
  parseValue = function()
    ws()
    local c = string.sub(s, pos, pos)
    if c == "{" then
      pos = pos + 1
      local obj = {}
      ws()
      if string.sub(s, pos, pos) == "}" then pos = pos + 1; return obj end
      while true do
        ws()
        local k = parseString()
        ws(); pos = pos + 1          -- skip ':'
        obj[k] = parseValue()
        ws()
        local d = string.sub(s, pos, pos); pos = pos + 1
        if d == "}" then break end
      end
      return obj
    elseif c == "[" then
      pos = pos + 1
      local arr, n = {}, 0
      ws()
      if string.sub(s, pos, pos) == "]" then pos = pos + 1; return arr end
      while true do
        n = n + 1
        arr[n] = parseValue()
        ws()
        local d = string.sub(s, pos, pos); pos = pos + 1
        if d == "]" then break end
      end
      return arr
    elseif c == '"' then
      return parseString()
    elseif string.sub(s, pos, pos + 3) == "true" then pos = pos + 4; return true
    elseif string.sub(s, pos, pos + 4) == "false" then pos = pos + 5; return false
    elseif string.sub(s, pos, pos + 3) == "null" then pos = pos + 4; return nil
    end
    local num = string.match(s, "^-?%d+%.?%d*[eE][-+]?%d+", pos) or string.match(s, "^-?%d+%.?%d*", pos)
    if not num then error("bad JSON at " .. pos) end
    pos = pos + #num
    return tonumber(num)
  end
  local ok, result = pcall(parseValue)
  if ok then return result end
  return nil
end

local function jsonEncode(v)
  local t = type(v)
  if t == "nil" then return "null" end
  if t == "boolean" then return v and "true" or "false" end
  if t == "number" then return string.format("%.14g", v) end
  if t == "string" then
    return '"' .. string.gsub(v, '[%c"\\]', function(c)
      if c == '"' then return '\\"' end
      if c == "\\" then return "\\\\" end
      if c == "\n" then return "\\n" end
      return string.format("\\u%04x", string.byte(c))
    end) .. '"'
  end
  if t == "table" then
    local n = 0
    for _ in pairs(v) do n = n + 1 end
    if n == #v then
      local parts = {}
      for i = 1, #v do parts[i] = jsonEncode(v[i]) end
      return "[" .. table.concat(parts, ",") .. "]"
    end
    local keys = {}
    for k in pairs(v) do keys[#keys + 1] = tostring(k) end
    table.sort(keys)
    local parts = {}
    for _, k in ipairs(keys) do parts[#parts + 1] = jsonEncode(k) .. ":" .. jsonEncode(v[k]) end
    return "{" .. table.concat(parts, ",") .. "}"
  end
  return "null"
end

local function copyTable(t)
  if type(t) ~= "table" then return t end
  local out = {}
  for k, v in pairs(t) do out[k] = copyTable(v) end
  return out
end

-- ============================================================================
-- Session: login, cookies, CSRF
-- ============================================================================
local function getHeader(hdrs, name)
  if type(hdrs) ~= "table" then return nil end
  for k, v in pairs(hdrs) do
    if string.lower(tostring(k)) == name then return v end
  end
  return nil
end

-- Set-Cookie attribute names. These are never cookie names.
local COOKIE_ATTRS = {
  path = true, domain = true, expires = true, ["max-age"] = true, samesite = true, secure = true,
  httponly = true, priority = true, partitioned = true, version = true, comment = true,
}
local MAX_COOKIES = 16

-- Every Set-Cookie value in a header table: the key is matched ignoring case, the value may be one
-- string (possibly several cookies folded together) or a table of strings.
local function setCookieTexts(hdrs)
  local texts = {}
  if type(hdrs) ~= "table" then return texts end
  for k, v in pairs(hdrs) do
    if string.lower(tostring(k)) == "set-cookie" then
      if type(v) == "table" then
        for _, item in pairs(v) do texts[#texts + 1] = tostring(item) end
      elseif v ~= nil then
        texts[#texts + 1] = tostring(v)
      end
    end
  end
  return texts
end

-- name -> value for every non-empty cookie in the Set-Cookie text (attributes skipped).
local function parseCookies(texts)
  local found, order = {}, {}
  for _, text in ipairs(texts) do
    for name, value in string.gmatch(text, "([%w_%-%.]+)=([^;,%s]*)") do
      if not COOKIE_ATTRS[string.lower(name)] and value ~= "" then
        if found[name] == nil then order[#order + 1] = name end
        found[name] = value
      end
    end
  end
  return found, order
end

-- Keeps the session cookies and the CSRF token from a response. Returns how many cookies it holds.
local function captureSession(hdrs)
  local found, order = parseCookies(setCookieTexts(hdrs))
  local n = 0
  for _ in pairs(g_cookies) do n = n + 1 end
  for _, name in ipairs(order) do
    if g_cookies[name] ~= nil or n < MAX_COOKIES then
      if g_cookies[name] == nil then n = n + 1 end
      g_cookies[name] = found[name]
    end
  end
  local csrf = getHeader(hdrs, "x-updated-csrf-token") or getHeader(hdrs, "x-csrf-token")
  if csrf and csrf ~= "" then g_csrf = tostring(csrf) end
  return n
end

-- Reads the session from Control4's cookie jar (needs cookies_enable on the request). The jar is
-- C4:urlGetCookies(): url -> cookie name -> { value = ... } (shape from drivers-common-public url.lua).
local function captureFromJar()
  local ok, jar = pcall(function() return C4:urlGetCookies() end)
  if not ok or type(jar) ~= "table" then return 0 end
  local host = string.lower(prop("Host"))
  local n = 0
  for url, cookies in pairs(jar) do
    if type(cookies) == "table" and (host == "" or string.find(string.lower(tostring(url)), host, 1, true)) then
      for name, data in pairs(cookies) do
        local value = type(data) == "table" and data.value or nil
        if type(name) == "string" and value ~= nil and tostring(value) ~= "" and n < MAX_COOKIES then
          g_cookies[name] = tostring(value); n = n + 1
        end
      end
    end
  end
  return n
end

local function sortedKeys(t)
  local keys = {}
  if type(t) == "table" then
    for k in pairs(t) do keys[#keys + 1] = tostring(k) end
  end
  table.sort(keys)
  return keys
end

-- One line for the log when a login answers 200 but no session came out of it. Names only, never values.
local function describeResponse(data, hdrs)
  local hnames = {}
  if type(hdrs) == "table" then
    for _, k in ipairs(sortedKeys(hdrs)) do
      local v = hdrs[k]
      hnames[#hnames + 1] = string.lower(k) .. (type(v) == "table" and ("[" .. #v .. "]") or "")
    end
  end
  local _, cnames = parseCookies(setCookieTexts(hdrs))
  local bodyKeys = {}
  local decoded = jsonDecode(tostring(data or ""))
  if type(decoded) == "table" then bodyKeys = sortedKeys(decoded) end
  return "headers=[" .. table.concat(hnames, ",") .. "] cookies=[" .. table.concat(cnames, ",") ..
         "] body=" .. #tostring(data or "") .. " bytes keys=[" .. table.concat(bodyKeys, ",") .. "]"
end

local function cookieHeader()
  local parts = {}
  for name, value in pairs(g_cookies) do parts[#parts + 1] = name .. "=" .. value end
  return table.concat(parts, "; ")
end

local function baseUrl()
  local port = prop("Port")
  if port == "" then port = "443" end
  return "https://" .. prop("Host") .. ":" .. port
end

local function clearLoginWatch()
  if g_loginWatch then pcall(function() g_loginWatch:Cancel() end); g_loginWatch = nil end
end

local function finishLogin(ok, msg)
  g_loginInFlight = false
  clearLoginWatch()   -- a finished login never leaves its watchdog behind for the next one
  local waiters = g_loginWaiters
  g_loginWaiters = {}
  if not ok then setStatus(msg or "Login failed") end
  for _, cb in ipairs(waiters) do pcall(cb, ok) end
end

-- True only while the login that captured seq still owns the login state.
local function currentLogin(seq)
  return g_loginInFlight and seq == g_loginSeq
end

-- Cancels an in-flight login for something that changes its target (settings, driver destroy):
-- advancing the sequence invalidates its HTTP callbacks and try-chain continuations. keepWaiters
-- leaves g_loginWaiters in place so the next login (the scheduled poll after a settings change)
-- resolves them; otherwise notify runs them as failed, or they are dropped silently (destroy).
local function cancelLogin(msg, notify, keepWaiters)
  local hadLogin = g_loginInFlight
  if hadLogin then
    g_loginSeq = g_loginSeq + 1
    g_loginInFlight = false
    clearLoginWatch()
  end
  if keepWaiters then
    if hadLogin and msg then setStatus(msg) end
    return
  end
  if notify then
    finishLogin(false, msg)
  else
    g_loginWaiters = {}
  end
end

local function login(cb)
  if g_loggedIn then cb(true); return end
  table.insert(g_loginWaiters, cb)
  if g_loginInFlight then return end
  clearLoginWatch()   -- cancel an older watchdog before this login sets its own
  g_loginInFlight = true
  g_loginSeq = g_loginSeq + 1
  local mySeq = g_loginSeq
  pcall(function()
    g_loginWatch = C4:SetTimer(20000, function()
      if currentLogin(mySeq) then
        logv("login watchdog fired: no response in 20 s from " .. baseUrl(), false)
        finishLogin(false, "Login timed out: no response from " .. baseUrl())
      end
    end)
  end)
  if prop("Host") == "" or prop("Username") == "" or prop("Password") == "" then
    finishLogin(false, "Set Host, Username and Password")
    return
  end
  local choice = prop("Controller Type")
  local candidates = {
    { mode = "unifi_os", login = "/api/auth/login", prefix = "/proxy/network" },
    { mode = "legacy", login = "/api/login", prefix = "" },
  }
  if choice == "UniFi OS" then candidates = { candidates[1] } elseif choice == "Legacy" then candidates = { candidates[2] } end

  -- One short reason per attempt, shown in Connection Status so a failed login says why (HTTP code,
  -- transport error, or a 200 without a session cookie) instead of only "check host, admin account...".
  local reasons = {}
  local function label(c) return c.mode == "unifi_os" and "UniFi OS" or "Legacy" end
  local function failMsg()
    return "Login failed: " .. table.concat(reasons, "; ") .. " (check host, admin account, Controller Type)"
  end

  -- useJar: second try of the same candidate with Control4's cookie jar, after a 200 gave no session
  -- cookie in the response headers. Not used on the first try, because the jar would send an old
  -- TOKEN with the login and some consoles answer that with 403.
  local function try(i, useJar)
    -- A continuation of a timed-out, superseded or cancelled login must not touch the current one.
    if not currentLogin(mySeq) then return end
    if i > #candidates then finishLogin(false, failMsg()); return end
    local c = candidates[i]
    g_cookies, g_csrf = {}, nil
    local body = jsonEncode({ username = prop("Username"), password = prop("Password"), remember = false })
    local headers = { Accept = "application/json", ["Content-Type"] = "application/json" }
    local options = tlsOptions()
    if useJar then options.cookies_enable = true end
    setStatus("Logging in (" .. c.mode .. ")...")
    logv("login attempt " .. c.mode .. (useJar and " (cookie jar)" or "") .. " " .. baseUrl() .. c.login, false)
    local ok, err = pcall(function()
      C4:urlPost(baseUrl() .. c.login, body, headers, false, function(_, data, code, hdrs, e)
        if not currentLogin(mySeq) then return end
        logv("login " .. c.mode .. " HTTP " .. tostring(code) .. " " .. mask(e or ""), false)
        if tonumber(code) == 200 then
          captureSession(hdrs)
          local fromJar = 0
          if useJar and next(g_cookies) == nil then fromJar = captureFromJar() end
          if next(g_cookies) ~= nil then
            g_mode, g_prefix, g_loggedIn = c.mode, c.prefix, true
            finishLogin(true)
            return
          end
          -- Once per login: what the console sent, names only. The jar try only adds its own count.
          if useJar then
            logv("login " .. c.mode .. " cookie jar try: " .. fromJar .. " cookie(s), still no session", false)
          else
            logv("login " .. c.mode .. " HTTP 200 but no session: " .. mask(describeResponse(data, hdrs)), false)
            try(i, true)
            return
          end
          reasons[#reasons + 1] = label(c) .. " HTTP 200 but no session cookie"
        else
          local why = label(c) .. " HTTP " .. tostring(code)
          local detail = string.sub(mask(e or ""), 1, 60)
          if detail ~= "" then why = why .. " " .. detail end
          reasons[#reasons + 1] = why
        end
        try(i + 1)
      end, options)
    end)
    if not ok then
      if not currentLogin(mySeq) then return end
      logv("login call error: " .. mask(err), false)
      reasons[#reasons + 1] = label(c) .. " request error " .. string.sub(mask(err), 1, 60)
      try(i + 1)
    end
  end
  try(1)
end

-- Sends one API request. path is relative to the base path, for example "/api/s/default/stat/device".
-- Each call has a generation, a per-request done flag, its own watchdog, and the DriverWorks ticket id
-- returned by C4:urlGet/urlPost/urlPut (also passed as the callback's first argument). Concurrent
-- requests (poll, write refresh, client names) cannot cancel each other. Only the live request may
-- settle; timeout and settings-change cancellation call C4:urlCancel(ticket) when the runtime provides it
-- (DriverWorks 2.7+, guarded for older/missing stubs), and a late reply after timeout, settings change
-- or destroy is ignored, including its session headers.

-- Cancels an in-flight url* transfer when the runtime exposes C4:urlCancel. A cancelled transfer gets
-- no callback in DriverWorks, so the caller still settles the request itself. Returns true only when the
-- runtime reported a successful cancel; never raises.
local function cancelTransfer(ticket)
  if ticket == nil or ticket == 0 then return false end
  local ok, res = pcall(function()
    if type(C4.urlCancel) == "function" then return C4:urlCancel(ticket) end
    return false
  end)
  if not ok then
    logv("urlCancel(" .. tostring(ticket) .. ") failed: " .. mask(tostring(res)), true)
    return false
  end
  return res == true
end

local function apiCall(method, path, body, cb, isRetry, expectedGen)
  local settingsGen = expectedGen or g_settingsGen
  if settingsGen ~= g_settingsGen then
    logv(method .. " " .. path .. " ignored request from older settings", true)
    cb(0, nil, API_SETTINGS_ERR)
    return
  end
  local url = baseUrl() .. g_prefix .. path
  local headers = { Accept = "application/json", ["Content-Type"] = "application/json" }
  if next(g_cookies) ~= nil then headers.Cookie = cookieHeader() end
  if g_csrf then headers["X-CSRF-Token"] = g_csrf end

  g_apiSeq = g_apiSeq + 1
  local mySeq = g_apiSeq
  -- Per-request state. done is this request's own flag; g_apiLive keeps timers and tickets referenced
  -- until it settles. In real DriverWorks the transfer ticket comes from the url* return value; the
  -- callback's first argument is the same ticket id, so handler ignores it.
  local live = { timer = nil, ticket = nil, done = false }
  g_apiLive[mySeq] = live

  local function cancelTimer()
    if live.timer then
      local timer = live.timer
      live.timer = nil
      pcall(function() timer:Cancel() end)
    end
  end

  local function release()
    if live.done then return false end
    live.done = true
    if g_apiLive[mySeq] == live then g_apiLive[mySeq] = nil end
    cancelTimer()
    return true
  end

  -- synthetic=true means the caller already logged or cancelled the request (timeout, timer failure,
  -- settings change), so finish skips captureSession and the normal HTTP log line.
  local function finish(code, data, hdrs, err, synthetic)
    if not release() then return end
    if not synthetic then
      captureSession(hdrs)
      logv(method .. " " .. path .. " -> HTTP " .. tostring(code), false)
      logv("raw: " .. mask(string.sub(tostring(data or ""), 1, 2000)), true)
    end
    local c = tonumber(code) or 0
    if (c == 401 or c == 403) and not isRetry then
      g_loggedIn = false
      login(function(ok)
        if settingsGen ~= g_settingsGen then
          cb(0, nil, API_SETTINGS_ERR)
        elseif not ok then
          cb(c, data, err)
        else
          apiCall(method, path, body, cb, true, settingsGen)
        end
      end)
      return
    end
    cb(c, data, err)
  end

  local function abandon(err)
    if live.done then return end
    local ticket = live.ticket
    live.ticket = nil
    cancelTransfer(ticket)
    finish(0, nil, nil, err, true)
  end

  live.abandon = abandon

  local function handler(_, data, code, hdrs, err)
    if live.done then
      logv(method .. " " .. path .. " ignored late response after timeout or settings change", true)
      return
    end
    finish(code, data, hdrs, err, false)
  end

  -- Arm the deadline before starting the network operation.
  local okTimer, timerOrErr = pcall(function()
    return C4:SetTimer(API_TIMEOUT_MS, function()
      if live.done then return end
      logv(method .. " " .. path .. " " .. API_TIMEOUT_ERR, false)
      abandon(API_TIMEOUT_ERR)
    end)
  end)
  if not okTimer or not timerOrErr then
    logv(method .. " " .. path .. " " .. API_TIMER_ERR .. ": " .. mask(tostring(timerOrErr)), false)
    finish(0, nil, nil, API_TIMER_ERR, true)
    return
  end
  if not live.done then
    live.timer = timerOrErr
  else
    pcall(function() timerOrErr:Cancel() end)
    return
  end

  local ok, ticketOrErr = pcall(function()
    if method == "GET" then
      return C4:urlGet(url, headers, false, handler, tlsOptions())
    elseif method == "POST" then
      return C4:urlPost(url, body or "", headers, false, handler, tlsOptions())
    else
      -- PUT. C4:urlPut exists with the same signature as urlPost (confirmed from drivers-common-public url.lua).
      return C4:urlPut(url, body or "", headers, false, handler, tlsOptions())
    end
  end)
  if not ok then
    finish(0, nil, nil, mask(tostring(ticketOrErr)), false)
    return
  end
  if live.done then return end   -- synchronous callback already settled the request
  if ticketOrErr ~= nil and ticketOrErr ~= 0 then live.ticket = ticketOrErr end
end

-- Abandons every in-flight API request (a connection setting changed): cancels each transfer and timer,
-- and settles its callback with err so polls and the serialized write queue do not stay busy. A snapshot
-- is used so fresh work started by those callbacks (for example the next queued write's login) belongs
-- to the new settings and is left alone; work that already read old data checks g_settingsGen and fails.
local function invalidateApi(err)
  local entries = {}
  for _, entry in pairs(g_apiLive) do entries[#entries + 1] = entry end
  for _, entry in ipairs(entries) do
    if not entry.done and entry.abandon then entry.abandon(err) end
  end
end

-- Driver destroy drops in-flight API requests without running their callbacks, cancelling timers and
-- transfers and marking each done so a late reply cannot touch the destroyed driver.
local function destroyApi()
  local entries = {}
  for _, entry in pairs(g_apiLive) do entries[#entries + 1] = entry end
  g_apiLive = {}
  for _, entry in ipairs(entries) do
    entry.done = true
    if entry.timer then
      local timer = entry.timer
      entry.timer = nil
      pcall(function() timer:Cancel() end)
    end
    local ticket = entry.ticket
    entry.ticket = nil
    cancelTransfer(ticket)
  end
end

-- ============================================================================
-- Discovery and state
-- ============================================================================
local function isPowerDevice(d)
  if type(d) ~= "table" then return false end
  if type(d.outlet_table) == "table" and #d.outlet_table > 0 then return true end
  if type(d.outlet_overrides) == "table" and #d.outlet_overrides > 0 then return true end
  return d.model == "USPPDUP" or d.model == "USPPLUG"
end

local function findEntry(list, index)
  if type(list) ~= "table" then return nil end
  for _, e in ipairs(list) do
    if tonumber(e.index) == index then return e end
  end
  return nil
end

-- True when a name is a bare MAC address, which the controller sends when a device is tied to an outlet.
local function isMacName(s)
  return type(s) == "string" and string.match(s, "^%x%x:%x%x:%x%x:%x%x:%x%x:%x%x$") ~= nil
end

local function buildFromDevices(devices)
  g_outlets, g_outletByKey, g_raw = {}, {}, {}; g_devWatts = {}
  for _, d in ipairs(devices) do
    if isPowerDevice(d) then
      local devId = tostring(d._id or d.mac or d.name or "unknown")
      -- Stable part of the outlet variable names: the hardware MAC, else the device id.
      local varId = string.lower(string.gsub(tostring(d.mac or devId), "[^%w]", ""))
      local devName = tostring(d.name or d.model or devId); if d.outlet_ac_power_consumption ~= nil then g_devWatts[devId] = tonumber(d.outlet_ac_power_consumption) end
      local tbl = type(d.outlet_table) == "table" and d.outlet_table or {}
      local ovr = type(d.outlet_overrides) == "table" and d.outlet_overrides or nil
      local base = ovr or tbl
      g_raw[devId] = { id = devId, name = devName, overrides = copyTable(base), source = ovr and "outlet_overrides" or "outlet_table" }
      local indices = {}
      for _, e in ipairs(tbl) do indices[#indices + 1] = tonumber(e.index) end
      if ovr then for _, e in ipairs(ovr) do indices[#indices + 1] = tonumber(e.index) end end
      if #indices == 0 and type(d.relay_state) == "boolean" then indices[1] = 1 end
      -- A device with one outlet (USP Plug) uses the device name, since the plug's outlet cannot be renamed in UniFi.
      local uniq, nOutlets = {}, 0
      for _, i in ipairs(indices) do
        if i and not uniq[i] then uniq[i] = true; nOutlets = nOutlets + 1 end
      end
      local seen = {}
      for _, idx in ipairs(indices) do
        if idx and not seen[idx] then
          seen[idx] = true
          local t = findEntry(tbl, idx)
          local o = findEntry(ovr, idx)
          local state
          if t and type(t.relay_state) == "boolean" then
            state = t.relay_state
          elseif o and type(o.relay_state) == "boolean" then
            state = o.relay_state
          else
            state = d.relay_state
          end
          local name = (o and o.name) or (t and t.name) or ("Outlet " .. idx)
          if nOutlets == 1 then name = devName end
          local watts = nil; if t and t.outlet_power ~= nil then watts = tonumber(t.outlet_power) end; local rec = { key = devId .. ":" .. idx, devId = devId, devName = devName, index = idx,
                        name = tostring(name), on = state == true, watts = watts,
                        varName = "Outlet_" .. varId .. "_" .. idx }
          -- Keep the controller's MAC name so the display name can be resolved from client names later.
          if isMacName(rec.name) then rec.mac = rec.name end
          table.insert(g_outlets, rec)
          g_outletByKey[rec.key] = rec
        end
      end
    end
  end
end

-- True when at least one outlet is named only by a MAC address.
local function anyMacOutlet()
  for _, o in ipairs(g_outlets) do
    if o.mac then return true end
  end
  return false
end

-- Client names are refetched at most every 10 minutes.
local function clientsStale()
  return g_clientsAt == nil or (os.time() - g_clientsAt) >= 600
end

-- Loads GET rest/user into g_clientNames (lowercase MAC -> name, else hostname). Calls done() exactly once,
-- even on failure, so outlet refresh never depends on it. A failed or empty response keeps the previous names.
local function fetchClients(done, settingsGen)
  local gen = settingsGen or g_settingsGen
  if gen ~= g_settingsGen then done(); return end
  g_clientsAt = os.time()
  local finished = false
  local function finish()
    if not finished then
      finished = true
      done()
    end
  end
  local ok, e = pcall(function()
    apiCall("GET", "/api/s/" .. prop("Site") .. "/rest/user", nil, function(code, data, err)
      if code ~= 200 then
        local detail = (err ~= nil and err ~= "") and err or ("HTTP " .. tostring(code))
        logv("client names: " .. detail .. ", keeping previous names", false)
      end
      pcall(function()
        local obj = (code == 200) and jsonDecode(data or "") or nil
        if type(obj) ~= "table" or type(obj.data) ~= "table" then return end
        local names, count = {}, 0
        for _, c in ipairs(obj.data) do
          if type(c) == "table" and type(c.mac) == "string" then
            local label = nil
            if type(c.name) == "string" and c.name ~= "" then
              label = c.name
            elseif type(c.hostname) == "string" and c.hostname ~= "" then
              label = c.hostname
            end
            if label then
              names[string.lower(c.mac)] = label
              count = count + 1
            end
          end
        end
        g_clientNames = names
        logv("client names: " .. count .. " loaded", false)
      end)
      finish()
    end, false, gen)
  end)
  if not ok then
    logv("client names: request error " .. mask(tostring(e)), false)
    finish()
  end
end

-- Sets each MAC-named outlet's display name to its client name, or leaves the MAC when none is known.
-- Runs on every device refresh, so it always uses the newest loaded names.
local function applyClientNames()
  for _, o in ipairs(g_outlets) do
    if o.mac then o.name = g_clientNames[string.lower(o.mac)] or o.mac end
  end
end

local function refreshDevices(cb)
  local settingsGen = g_settingsGen
  local function finishClientStep()
    if settingsGen ~= g_settingsGen then
      cb(false, "device read failed (" .. API_SETTINGS_ERR .. ")")
      return
    end
    applyClientNames()
    cb(true)
  end
  apiCall("GET", "/api/s/" .. prop("Site") .. "/stat/device", nil, function(code, data, err)
    if settingsGen ~= g_settingsGen then
      cb(false, "device read failed (" .. API_SETTINGS_ERR .. ")")
      return
    end
    local obj = (code == 200) and jsonDecode(data or "") or nil
    if type(obj) ~= "table" or type(obj.data) ~= "table" then
      local detail = (err ~= nil and err ~= "") and err or ("HTTP " .. tostring(code))
      cb(false, "device read failed (" .. detail .. ")")
      return
    end
    buildFromDevices(obj.data)
    -- Client names are loaded before this poll's names are applied when a fetch is due, so the first poll
    -- already shows them. The fetch is skipped unless an outlet is MAC-named and the list is stale.
    if anyMacOutlet() and clientsStale() then
      fetchClients(finishClientStep, settingsGen)
    else
      finishClientStep()
    end
  end, false, settingsGen)
end

local function discoveredText()
  local lines = {}
  for _, o in ipairs(g_outlets) do
    lines[#lines + 1] = o.key .. "  " .. o.devName .. " / " .. o.name .. " (" .. (o.on and "ON" or "OFF") .. ")"
  end
  return table.concat(lines, "\n")
end

local function publishUi()
  g_uiSeq = g_uiSeq + 1
  local list = {}
  for i, o in ipairs(g_outlets) do
    if i <= MAX_UI_OUTLETS then
      list[#list + 1] = { n = i, key = o.key, device = o.devName, name = o.name, on = o.on, watts = o.watts, total_watts = g_devWatts[o.devId] }
    end
  end
  local snap = { t = "unifi", build = PAGE_BUILD, version = DRIVER_VERSION,
                 online = g_loggedIn, status = g_status, outlets = list }
  local sig = jsonEncode(snap)
  snap.seq = g_uiSeq
  local json = jsonEncode(snap)
  -- The variable changes only with its content; seq alone changing on every poll made it a new
  -- event every 30 s for variable readers. The page gets every snapshot through SendDataToUI.
  if sig ~= g_uiSig then
    local ok = pcall(function() C4:SetVariable("UI_STATE", json) end)
    if ok then g_uiSig = sig end
  end
  pcall(function() C4:SendDataToUI(json) end)
end

-- Outlet relay state as Director variables, after a successful device read.
local function publishOutletVars()
  for _, o in ipairs(g_outlets) do
    ensureVar(o.varName, "0", "BOOL")
    setVar(o.varName, o.on and "1" or "0")
  end
end

local function helloChild(childId)
  local cid = tonumber(childId)
  if not cid or cid <= 0 then return end
  pcall(function() C4:SendToDevice(cid, "UO_REFRESH", {}) end)
end

local function notifyChildren()
  for childId, key in pairs(g_children) do
    local o = g_outletByKey[key]
    local state = o and (o.on and "ON" or "OFF") or "UNKNOWN"
    pcall(function() C4:SendToDevice(tonumber(childId), "UO_STATUS", { KEY = key, STATE = state, PARENT_ID = tostring(C4:GetDeviceID()) }) end)
  end
end

-- Ask any bound child that is missing from g_children (for example after a parent reload
-- or a dropped UO_REGISTER) to re-register so it receives UO_STATUS again.
local function reconcileChildren()
  local ok, bound = pcall(function() return C4:GetBoundConsumerDevices(C4:GetDeviceID(), CONTROLLER_BINDING) end)
  if not ok or type(bound) ~= "table" then return end
  for rawId in pairs(bound) do
    local cid = tonumber(rawId)
    if cid and cid > 0 and g_children[tostring(cid)] == nil then
      logv("Requesting registration from bound child " .. cid, false)
      helloChild(cid)
    end
  end
end

-- ============================================================================
-- Writes (serialized), power cycles and polling
-- ============================================================================
local processWrites
local schedulePoll
local enqueueWrite
local beginRestoreAttempt
local armCycleTimer

local function nowMs()
  local ok, t = pcall(function() return C4:GetTime() end)
  if ok and type(t) == "number" then return t end
  return os.time() * 1000
end

local function persistGet(key)
  local ok, value = pcall(function() return C4:PersistGetValue(key) end)
  if ok then return value end
  return nil
end

local function persistSet(key, value)
  if not g_restored then return end
  pcall(function() C4:PersistSetValue(key, value) end)
end

local function cycleDeadline(c, now)
  if c.phase == "waiting" or c.phase == "off" then
    return (c.nextAt or c.restoreAt or now) - now
  end
  return 0
end

local function persistCycles()
  if not g_restored then return end
  local list = {}
  local now = nowMs()
  for _, c in pairs(g_cycles) do
    if c.active then
      local remaining = cycleDeadline(c, now)
      if c.phase == "restoring" or c.phase == "paused" then remaining = 0 end
      if remaining < 0 then remaining = 0 end
      list[#list + 1] = {
        key = tostring(c.key), phase = tostring(c.phase or "waiting"),
        offSent = c.offSent == true,
        attempts = tonumber(c.attempts) or 0, delayMs = tonumber(c.delayMs) or 0,
        remainingMs = remaining, src = tostring(c.src or ""),
        newer = c.newer == true, successText = tostring(c.successText or ""),
        cancelReason = tostring(c.cancelReason or ""),
      }
    end
  end
  table.sort(list, function(a, b) return a.key < b.key end)
  local payload = ""
  if #list > 0 then
    local ok, enc = pcall(jsonEncode, { savedAt = os.time(), cycles = list })
    if ok and type(enc) == "string" then payload = enc end
  end
  persistSet(PERSIST_CYCLES, payload)
end

local function setCycleStatus(text)
  pcall(function() C4:UpdateProperty("Power Cycle Status", text) end)
  persistSet(PERSIST_STATUS, tostring(text or ""))
end

local function cycleCurrent(c)
  return c ~= nil and c.active and g_cycles[c.key] == c
end

-- The OFF write is about to be sent, or was skipped because the console already reports OFF. Record
-- that the cycle's OFF may have taken effect so a reload or a repeat cycle's failure still restores ON.
-- The saved delay counts from here, so a reload before the reply does not restore ON early.
local function markOffSent(c)
  if not c then return end
  c.offSent = true
  c.restoreAt = nowMs() + c.delayMs
  c.nextAt = c.restoreAt
  persistCycles()
end

-- A normal job is always live. A cycle job is live only while it still belongs to the current cycle and
-- its phase/attempt. A cancelled or replaced cycle's queued or in-flight job is dropped without a reply.
local function cycleJobLive(job)
  local c = job.cycle
  if not c then return true end
  if not cycleCurrent(c) then return false end
  if job.kind == "off" then return c.phase == "off" end
  if job.kind == "restore" then return c.phase == "restoring" and c.attemptId == job.attemptId end
  return false
end

local function cancelCycleTimer(c)
  if c and c.timer then
    pcall(function() c.timer:Cancel() end)
    c.timer = nil
  end
end

local function clearCycle(c)
  if not c then return end
  cancelCycleTimer(c)
  c.active = false
  c.timer = nil
  if g_cycles[c.key] == c then g_cycles[c.key] = nil end
  persistCycles()
end

enqueueWrite = function(key, on, src, cycle, kind, attemptId, done, resolved)
  g_writeQueue[#g_writeQueue + 1] = {
    key = key, on = on, src = src, cycle = cycle, kind = kind, attemptId = attemptId, done = done,
    resolved = resolved,
  }
  processWrites()
end

-- Arm the next restore action. Called before OFF is sent and before every retry; false means no timer.
armCycleTimer = function(c, delayMs)
  delayMs = tonumber(delayMs) or 0
  if delayMs < 1 then delayMs = 1 end
  cancelCycleTimer(c)
  local timer
  local ok, created = pcall(function()
    return C4:SetTimer(delayMs, function()
      if not cycleCurrent(c) or c.timer ~= timer then return end
      c.timer = nil
      -- The OFF write is still queued/in flight: the delay starts again when it reports.
      if c.phase == "off" then return end
      beginRestoreAttempt(c)
    end)
  end)
  if not ok or not created then return false, created end
  timer = created
  c.timer = timer
  return true
end

-- Resume any cycle or newer-ON retry saved before a parent driver reload or Director restart.
local function restorePersistedCycles(raw)
  if type(raw) ~= "string" or raw == "" then return end
  local ok, obj = pcall(jsonDecode, raw)
  if not ok or type(obj) ~= "table" or type(obj.cycles) ~= "table" then
    persistSet(PERSIST_CYCLES, "")
    return
  end
  local savedAt = tonumber(obj.savedAt) or os.time()
  local elapsed = os.time() - savedAt
  if elapsed < 0 then elapsed = 0 end
  local elapsedMs = elapsed * 1000
  for _, e in ipairs(obj.cycles) do
    if type(e) == "table" then
      local key = tostring(e.key or "")
      if key ~= "" and not g_cycles[key] then
        local savedPhase = tostring(e.phase or "waiting")
        local attempts = tonumber(e.attempts) or 0
        local remaining = tonumber(e.remainingMs) or 0
        if savedPhase == "restoring" or savedPhase == "paused" then remaining = 0 end
        -- A cycle saved in phase "off" without offSent never had its OFF PUT reach the console. Records
        -- from older drivers (no offSent field) keep the old conservative behavior outside phase "off".
        -- A newer ON retry (newer = true) is always kept, since the user asked for ON.
        local offMayHaveReached = e.offSent == true or e.newer == true or
          (e.offSent == nil and savedPhase ~= "off")
        if not offMayHaveReached then
          local text = "Power cycle did not happen for " .. key ..
            ": parent reloaded before the OFF was sent"
          setCycleStatus(text)
          logv(text, false)
        elseif savedPhase == "restoring" and attempts >= CYCLE_MAX_ATTEMPTS then
          -- The last attempt was in flight when the parent stopped; it still counts toward the cap.
          local text = "Power cycle restore FAILED for " .. key .. " after " .. attempts ..
            " attempts: parent reloaded while the last attempt was in flight"
          setCycleStatus(text)
          setStatus(text)
          logv(text, false)
        else
          remaining = remaining - elapsedMs
          if remaining < 1 then remaining = 1 end
          local now = nowMs()
          local src = tostring(e.src or "")
          if src == "" then src = "cycle-restore" end
          local c = {
            key = key, active = true, phase = "waiting", attempts = attempts, attemptId = 0,
            offSent = e.offSent == true,
            delayMs = tonumber(e.delayMs) or (CYCLE_DEFAULT_DELAY * 1000),
            restoreAt = now + remaining, nextAt = now + remaining, startedAt = now,
            src = src, newer = e.newer == true,
            successText = (type(e.successText) == "string" and e.successText ~= "") and e.successText or nil,
            cancelReason = (type(e.cancelReason) == "string" and e.cancelReason ~= "") and e.cancelReason or nil,
          }
          g_cycles[key] = c
          local armed, err = armCycleTimer(c, remaining)
          if not armed then
            clearCycle(c)
            local text = "Power cycle restore FAILED for " .. key .. ": could not resume after reload (" .. tostring(err) .. ")"
            setCycleStatus(text)
            setStatus(text)
            logv(text, false)
          else
            local resumeText
            if c.newer then
              resumeText = "Power cycle cancelled for " .. key .. ": newer " .. tostring(c.src) ..
                " command; retrying ON after reload"
            else
              resumeText = "Power cycling " .. key .. ": restore ON resumed after reload in " ..
                math.floor(remaining / 1000) .. " s"
            end
            setCycleStatus(resumeText)
            logv(resumeText, false)
          end
        end
      end
    end
  end
  persistCycles()
end

local function cycleAttemptLabel(c)
  if c.newer then return "ON write for newer " .. tostring(c.src or "command") .. " command" end
  return "restore ON"
end

beginRestoreAttempt = function(c)
  if not cycleCurrent(c) then return end
  c.phase = "restoring"
  c.attempts = c.attempts + 1
  c.attemptId = (c.attemptId or 0) + 1
  if not c.src or c.src == "" then c.src = "cycle-restore" end
  if c.newer == nil then c.newer = false end
  local n, attemptId = c.attempts, c.attemptId
  persistCycles()
  if n > 1 then
    setCycleStatus("Power cycling " .. c.key .. ": " .. cycleAttemptLabel(c) ..
      " (attempt " .. n .. " of " .. CYCLE_MAX_ATTEMPTS .. ")")
  end
  logv("power cycle " .. c.key .. ": " .. cycleAttemptLabel(c) .. " attempt " .. n .. " of " .. CYCLE_MAX_ATTEMPTS, false)
  enqueueWrite(c.key, true, c.src, c, "restore", attemptId, function(success, msg, info)
    if not cycleCurrent(c) or c.phase ~= "restoring" or c.attemptId ~= attemptId then return end
    if success then
      clearCycle(c)
      local text
      if c.successText and c.successText ~= "" then
        text = c.successText
      elseif c.newer then
        text = "Power cycle cancelled for " .. c.key .. ": newer " .. tostring(c.src) .. " command; outlet ON"
      else
        text = "Power cycle complete: " .. c.key .. " is ON"
      end
      setCycleStatus(text)
      logv(text, false)
      return
    end
    if n >= CYCLE_MAX_ATTEMPTS then
      clearCycle(c)
      local text = "Power cycle restore FAILED for " .. c.key .. " after " .. n .. " attempts: " .. tostring(msg)
      setCycleStatus(text)
      setStatus(text)
      logv(text, false)
      return
    end
    local wait = CYCLE_RETRY_SECONDS[n] or CYCLE_RETRY_SECONDS[#CYCLE_RETRY_SECONDS]
    c.phase = "waiting"
    c.nextAt = nowMs() + wait * 1000
    persistCycles()
    local ok, err = armCycleTimer(c, wait * 1000)
    if not ok then
      clearCycle(c)
      local text = "Power cycle restore FAILED for " .. c.key .. " after attempt " .. n .. ": " ..
        tostring(msg) .. " (retry timer unavailable)"
      setCycleStatus(text)
      setStatus(text)
      logv(text, false)
      return
    end
    local text = "Power cycling " .. c.key .. ": " .. cycleAttemptLabel(c) .. " failed (" .. tostring(msg) ..
      "); retrying in " .. wait .. " s (attempt " .. n .. " of " .. CYCLE_MAX_ATTEMPTS .. ")"
    setCycleStatus(text)
    logv(text, false)
  end)
end

-- Cancel a key's pending cycle. A newer OFF command or unbind calls this, leaving the outlet OFF.
local function cancelPowerCycle(key, reason)
  local c = g_cycles[key]
  if not c then return false end
  clearCycle(c)
  local text = "Power cycle cancelled for " .. tostring(key) .. ": " .. tostring(reason)
  setCycleStatus(text)
  logv(text, false)
  return true
end

-- The OFF write reported success or an ambiguous result: keep the outlet OFF for the full delay from now.
-- Without a timer, restore ON at once rather than leave the outlet OFF.
local function startOffDelay(c)
  c.phase = "waiting"
  c.restoreAt = nowMs() + c.delayMs
  c.nextAt = c.restoreAt
  persistCycles()
  local ok, err = armCycleTimer(c, c.delayMs)
  if ok then return end
  logv("power cycle " .. c.key .. ": delay timer unavailable (" .. tostring(err) .. "); restoring ON now", false)
  c.successText = "Power cycle cut short for " .. c.key .. ": delay timer unavailable; outlet ON"
  beginRestoreAttempt(c)
end

-- Resume the cycle that was pending before a repeat cycle, when the repeat's OFF write fails.
local function resumeCycle(old)
  if not old or not old.key then return false, "no earlier cycle" end
  if old.offSent ~= true and old.newer ~= true then
    old.active = false
    return false, "OFF was never sent"
  end
  if old.attempts >= CYCLE_MAX_ATTEMPTS then return false, "no restore attempts left" end
  old.active = true
  old.attemptId = (old.attemptId or 0) + 1
  g_cycles[old.key] = old
  local now = nowMs()
  local waitMs
  if old.phase == "restoring" or old.phase == "paused" then
    waitMs = 1
  elseif old.phase == "off" then
    -- Its own OFF reply was dropped when it was replaced, so its full delay starts again here.
    waitMs = old.delayMs
    old.restoreAt = now + waitMs
    old.nextAt = old.restoreAt
  else
    waitMs = (old.nextAt or old.restoreAt or now) - now
    if waitMs < 1 then waitMs = 1 end
  end
  old.phase = "waiting"
  local ok, err = armCycleTimer(old, waitMs)
  if not ok then
    clearCycle(old)
    return false, err
  end
  persistCycles()
  return true
end

local function startPowerCycle(key, delaySec, src)
  key = tostring(key or "")
  if key == "" then
    local text = "Power cycle failed: missing outlet key"
    setCycleStatus(text)
    logv(text, false)
    return false
  end
  local delay = tonumber(delaySec)
  if not delay or delay ~= delay then delay = CYCLE_DEFAULT_DELAY end
  delay = math.floor(delay)
  if delay < CYCLE_MIN_DELAY then delay = CYCLE_MIN_DELAY end
  if delay > CYCLE_MAX_DELAY then delay = CYCLE_MAX_DELAY end
  local delayMs = delay * 1000
  local now = nowMs()
  local c = {
    key = key, active = true, phase = "off", offSent = false,
    attempts = 0, attemptId = 0,
    delayMs = delayMs, restoreAt = now + delayMs, nextAt = now + delayMs, startedAt = now,
    src = "cycle-restore", newer = false,
  }
  -- Arm the initial restore timer before touching an earlier cycle or sending OFF, so timer failure is
  -- visible and sends nothing.
  local ok, err = armCycleTimer(c, delayMs)
  if not ok then
    local text = "Power cycle failed for " .. key .. ": restore timer unavailable"
    setCycleStatus(text)
    logv(text .. " (" .. tostring(err) .. ")", false)
    return false
  end
  local old = g_cycles[key]
  if old then
    cancelCycleTimer(old)
    old.active = false
    c.previous = old
    -- Keep any obligation from the replaced cycle: its OFF may have reached the console, or a
    -- newer-ON retry may still be pending. Inheriting offSent also lets resumeCycle resume it.
    c.offSent = old.offSent == true or old.newer == true
  end
  g_cycles[key] = c
  local text = "Power cycling " .. key .. ": OFF, then ON after " .. delay .. " s"
  setCycleStatus(text)
  persistCycles()
  logv(text .. " (from " .. tostring(src) .. ")", false)
  enqueueWrite(key, false, "cycle-off", c, "off", nil, function(success, msg, info)
    if not cycleCurrent(c) or c.phase ~= "off" then return end
    if not success then
      local ambiguous = info and info.kind == "ambiguous"
      local prev = c.previous
      local resumable = prev and (prev.offSent or prev.newer) and prev.attempts < CYCLE_MAX_ATTEMPTS
      if ambiguous and not resumable then
        -- The console may have applied OFF even though the reply failed. Keep the cycle and restore ON,
        -- unless an earlier cycle that may have turned the outlet OFF can be resumed instead.
        c.previous = nil
        local atext = "Power cycling " .. key .. ": OFF result ambiguous (" .. tostring(msg) .. "); restore ON still scheduled"
        setCycleStatus(atext)
        logv(atext, false)
        startOffDelay(c)
        return
      end
      cancelCycleTimer(c)
      c.previous = nil
      clearCycle(c)
      if prev then
        local resumed, rerr = resumeCycle(prev)
        if resumed then
          local rtext = "Power cycling " .. key .. ": repeat OFF failed (" .. tostring(msg) ..
            "); earlier cycle continues"
          setCycleStatus(rtext)
          logv(rtext, false)
        elseif prev.offSent ~= true and prev.newer ~= true then
          local ntext = "Power cycle did not happen for " .. key .. ": repeat OFF failed (" ..
            tostring(msg) .. "); earlier cycle's OFF was never sent"
          setCycleStatus(ntext)
          logv(ntext, false)
        else
          local ftext = "Power cycle restore FAILED for " .. key .. ": repeat OFF failed (" .. tostring(msg) ..
            "); earlier cycle could not resume (" .. tostring(rerr) .. ")"
          setCycleStatus(ftext)
          setStatus(ftext)
          logv(ftext, false)
        end
      else
        local ftext = "Power cycle failed for " .. key .. ": OFF " .. tostring(msg)
        setCycleStatus(ftext)
        logv(ftext, false)
      end
      return
    end
    c.previous = nil
    logv("power cycle " .. key .. ": OFF set; restore ON in " .. delay .. " s", false)
    startOffDelay(c)
  end)
  return true
end

-- A newer ON command after a cycle started replaces the pending restore attempt and keeps retrying ON
-- on failure, because the cycle may already have turned the outlet OFF. Only a newer OFF cancels it.
local function supersedeCycleWithOn(c, src, successText, cancelReason)
  if not cycleCurrent(c) then return false end
  cancelCycleTimer(c)
  c.previous = nil
  c.phase = "paused"
  c.attemptId = (c.attemptId or 0) + 1
  c.attempts = 0
  c.src = src
  c.newer = true
  c.successText = successText or ("Power cycle cancelled for " .. c.key .. ": newer " .. tostring(src) .. " command; outlet ON")
  c.cancelReason = cancelReason or ("newer " .. tostring(src) .. " command")
  setCycleStatus("Power cycle cancelled for " .. c.key .. ": " .. c.cancelReason)
  logv("power cycle " .. c.key .. ": superseded by newer " .. tostring(src) .. " ON write", false)
  persistCycles()
  beginRestoreAttempt(c)
  return true
end

-- Writes one outlet. Re-reads the device first, then sends the FULL outlet array with only the target changed.
-- The completion info.kind separates failures before the PUT ("before_put"), definite HTTP rejections
-- ("refused": 4xx), and transport/timeout/5xx failures where the console may have applied the write
-- ("ambiguous"). info.want is the resolved relay state when known.
local function doWrite(job, cb)
  local settingsGen = g_settingsGen
  if job.cycle and not cycleJobLive(job) then cb(false, "cancelled", { kind = "before_put" }); return end
  refreshDevices(function(ok, msg)
    if settingsGen ~= g_settingsGen then
      cb(false, "device read failed (" .. API_SETTINGS_ERR .. ")", { kind = "before_put", want = job.on })
      return
    end
    if not ok then cb(false, msg, { kind = "before_put", want = job.on }); return end
    if job.cycle and not cycleJobLive(job) then cb(false, "cancelled", { kind = "before_put" }); return end
    local o = g_outletByKey[job.key]
    if not o then cb(false, "outlet not found: " .. tostring(job.key), { kind = "before_put", want = job.on }); return end
    local want = job.on
    local raw = g_raw[o.devId]
    if not raw then cb(false, "device missing", { kind = "before_put", want = job.on }); return end
    -- outlet_table (o.on) can lag a change by seconds; the setting holds the last command. Skip a write
    -- only when both agree.
    local cur = findEntry(raw.overrides, o.index)
    local setting = cur and cur.relay_state
    if type(setting) ~= "boolean" then setting = o.on end
    -- TOGGLE inverts what the tile shows. Just after our own write the shown state may be the old one, so
    -- invert the setting then.
    if want == nil then
      local at = g_writtenAt[o.key]
      if at and os.time() - at <= WRITE_LAG_SECONDS then want = not setting else want = not o.on end
    end
    local info = { want = want }
    -- A TOGGLE job can react to the direction before any PUT. The toggle cancels a paused power
    -- cycle here when it resolves OFF, persisting the removal before its PUT is sent.
    if job.resolved then pcall(job.resolved, want) end
    if want == o.on and want == setting then
      if job.cycle and job.kind == "off" then markOffSent(job.cycle) end
      info.kind = "ok"
      cb(true, "already " .. (o.on and "ON" or "OFF"), info)
      return
    end
    local arr = copyTable(raw.overrides)
    local e = findEntry(arr, o.index)
    if not e then
      if raw.source == "outlet_overrides" then
        info.kind = "before_put"
        cb(false, "outlet index not in outlet_overrides; refusing partial update", info)
        return
      end
      e = { index = o.index, name = o.mac or o.name }
      table.insert(arr, e)
    end
    e.relay_state = want
    if job.cycle and job.kind == "off" then markOffSent(job.cycle) end
    local body = jsonEncode({ outlet_overrides = arr })
    apiCall("PUT", "/api/s/" .. prop("Site") .. "/rest/device/" .. raw.id, body, function(code, data, err)
      local n = tonumber(code)
      if n == 200 then
        g_writtenAt[o.key] = os.time()
        info.kind = "ok"
        cb(true, "set " .. (want and "ON" or "OFF"), info)
      else
        if n and n >= 400 and n < 500 then
          info.kind = "refused"
        else
          info.kind = "ambiguous"
        end
        local detail = (err ~= nil and err ~= "") and err or ("HTTP " .. tostring(code))
        cb(false, "PUT " .. detail, info)
      end
    end, false, settingsGen)
  end)
end

processWrites = function()
  if g_writeBusy or #g_writeQueue == 0 then return end
  local job = table.remove(g_writeQueue, 1)
  if job.cycle and not cycleJobLive(job) then
    logv("write " .. tostring(job.key) .. " from " .. tostring(job.src) .. ": cancelled before send", false)
    processWrites()
    return
  end
  g_writeBusy = true
  login(function(ok)
    if not ok then
      g_writeBusy = false
      logv("write " .. tostring(job.key) .. " from " .. tostring(job.src) .. ": login failed", false)
      if job.done and cycleJobLive(job) then
        pcall(job.done, false, "login failed", { kind = "before_put", want = job.on })
      end
      processWrites()
      return
    end
    if job.cycle and not cycleJobLive(job) then
      g_writeBusy = false
      logv("write " .. tostring(job.key) .. " from " .. tostring(job.src) .. ": cancelled before send", false)
      processWrites()
      return
    end
    doWrite(job, function(success, msg, info)
      local live = cycleJobLive(job)
      logv("write " .. tostring(job.key) .. " from " .. tostring(job.src) .. ": " .. tostring(msg), false)
      if live and not success then setStatus("Command failed: " .. tostring(msg)) end
      g_writeBusy = false
      if live and job.done then pcall(job.done, success, msg, info) end
      schedulePoll(2)            -- re-poll shortly so the tile shows the real state
      processWrites()
    end)
  end)
end

local function queueWrite(key, on, src)
  key = tostring(key or "")
  local c = g_cycles[key]
  if c then
    if on == true then
      supersedeCycleWithOn(c, src)
      return
    end
    if on == false then
      cancelPowerCycle(key, "newer " .. tostring(src) .. " command")
      enqueueWrite(key, false, src)
      return
    end
    -- TOGGLE: pause the restore until the toggle resolves, then cancel it for OFF or keep retrying ON.
    -- The write job's resolved hook cancels the cycle as soon as the device refresh proves the toggle
    -- resolves OFF, before its PUT is sent, so a reload while that PUT is in flight cannot restore ON.
    cancelCycleTimer(c)
    c.phase = "paused"
    c.attemptId = (c.attemptId or 0) + 1
    local guard = c.attemptId
    local function onResolved(want)
      if want == false and cycleCurrent(c) and c.phase == "paused" and c.attemptId == guard then
        cancelPowerCycle(key, "newer " .. tostring(src) .. " OFF command")
      end
    end
    enqueueWrite(key, nil, src, nil, nil, nil, function(success, msg, info)
      if not cycleCurrent(c) or c.phase ~= "paused" or c.attemptId ~= guard then return end
      local want = info and info.want
      if success then
        if want == false then
          cancelPowerCycle(key, "newer " .. tostring(src) .. " OFF command")
        else
          clearCycle(c)
          local text = "Power cycle cancelled for " .. key .. ": newer " .. tostring(src) .. " command; outlet ON"
          setCycleStatus(text)
          logv(text, false)
        end
        return
      end
      if want == false then
        cancelPowerCycle(key, "newer " .. tostring(src) .. " OFF command")
        return
      end
      -- The newer command did not resolve to OFF (resolved ON, or failed before a definite result).
      -- Keep a retryable ON obligation because the cycle may already have turned the outlet OFF.
      cancelCycleTimer(c)
      c.previous = nil
      c.src = src
      c.newer = true
      c.successText = "Power cycle cancelled for " .. key .. ": newer " .. tostring(src) .. " command; outlet ON"
      c.cancelReason = "newer " .. tostring(src) .. " command"
      if want == true then
        -- The failed toggle already tried ON once; schedule the first retry delay.
        c.phase = "waiting"
        c.attempts = 1
        local wait = CYCLE_RETRY_SECONDS[1]
        c.nextAt = nowMs() + wait * 1000
        persistCycles()
        local ok, err = armCycleTimer(c, wait * 1000)
        if not ok then
          clearCycle(c)
          local text = "Power cycle restore FAILED for " .. key .. " after attempt 1: " ..
            tostring(msg) .. " (retry timer unavailable)"
          setCycleStatus(text)
          setStatus(text)
          logv(text, false)
          return
        end
        local text = "Power cycling " .. key .. ": " .. cycleAttemptLabel(c) .. " failed (" .. tostring(msg) ..
          "); retrying in " .. wait .. " s (attempt 1 of " .. CYCLE_MAX_ATTEMPTS .. ")"
        setCycleStatus(text)
        logv(text, false)
      else
        c.phase = "paused"
        c.attempts = 0
        setCycleStatus("Power cycle cancelled for " .. key .. ": " .. c.cancelReason)
        persistCycles()
        beginRestoreAttempt(c)
      end
    end, onResolved)
    return
  end
  enqueueWrite(key, on, src)
end

local function pollOnce()
  login(function(ok)
    if not ok then setVar("Online", "0"); publishUi(); return end
    refreshDevices(function(success, msg)
      if success then
        setStatus("Connected: " .. #g_outlets .. " outlet(s)")
        pcall(function() C4:UpdateProperty("Discovered Outlets", discoveredText()) end)
        notifyChildren()
        reconcileChildren()
        setVar("Online", "1")
        publishOutletVars()
      else
        setStatus(msg)
        setVar("Online", "0")
      end
      publishUi()
    end)
  end)
end

schedulePoll = function(delay)
  g_gen = g_gen + 1
  local my = g_gen
  local seconds = delay or tonumber(prop("Poll Interval Seconds")) or 30
  pcall(function()
    g_timer = C4:SetTimer(seconds * 1000, function()
      if my ~= g_gen then return end
      pollOnce()
      schedulePoll(tonumber(prop("Poll Interval Seconds")) or 30)
    end)
  end)
end

-- ============================================================================
-- Page commands (parameter-free, from the web view) and proxy events
-- ============================================================================
local EC = {}
local RFP = {}

-- UI_OUTLET_<n>_ON / _OFF, where n is the position in the snapshot. Page confirms OFF before sending.
for n = 1, MAX_UI_OUTLETS do
  EC["UI_OUTLET_" .. n .. "_ON"] = function()
    local o = g_outlets[n]
    if not o then logv("UI outlet " .. n .. " no longer exists; refresh the page", false); return end
    queueWrite(o.key, true, "page")
  end
  EC["UI_OUTLET_" .. n .. "_OFF"] = function()
    local o = g_outlets[n]
    if not o then logv("UI outlet " .. n .. " no longer exists; refresh the page", false); return end
    queueWrite(o.key, false, "page")
  end
end

EC["UI_REFRESH"] = function() schedulePoll(1) end

-- Tile tap (SELECT) and Composer sync only republish state. They never switch anything.
RFP.SELECT = function() publishUi() end
RFP.SYNCHRONIZE = function() publishUi() end

-- Page build check: the page sends UI_HELLO_<build> on load.
local function helloCheck(build)
  if tostring(build) == PAGE_BUILD then
    pcall(function() C4:UpdateProperty("Web Page Status", "Page build " .. build .. " OK") end)
  else
    pcall(function() C4:UpdateProperty("Web Page Status", "PAGE IS STALE: page " .. tostring(build) .. ", driver expects " .. PAGE_BUILD) end)
  end
  publishUi()
end

function OnDriverDestroyed()
  cancelLogin(nil, false, false)   -- drop waiters and reject a late HTTP callback after destroy
  if g_loginWatch then pcall(function() g_loginWatch:Cancel() end); g_loginWatch = nil end
  if g_timer then pcall(function() g_timer:Cancel() end); g_timer = nil end
  -- Keep persisted cycles/status so a driver reload or Director restart resumes the restore. Do not call
  -- clearCycle/cancelPowerCycle here.
  for _, c in pairs(g_cycles) do
    cancelCycleTimer(c)
    c.active = false
  end
  g_cycles = {}
  g_writeQueue = {}
  g_writeBusy = false
  destroyApi()
end

function OnDriverInit()
  pcall(function() C4:UpdateProperty("Driver Version", DRIVER_VERSION) end)
  ensureVar("UI_STATE", "", "STRING")
  ensureVar("Online", "0", "BOOL")
end

local function restorePersistedState()
  -- Read before enabling persistence writes, so a reload never overwrites saved state with defaults.
  local savedStatus = persistGet(PERSIST_STATUS)
  local rawCycles = persistGet(PERSIST_CYCLES)
  g_restored = true
  if type(savedStatus) == "string" and savedStatus ~= "" then
    -- A recorded give-up or last cycle result survives reload instead of reverting to Idle.
    pcall(function() C4:UpdateProperty("Power Cycle Status", savedStatus) end)
  else
    setCycleStatus("Idle")
  end
  restorePersistedCycles(rawCycles)
end

function OnDriverLateInit()
  pcall(function() C4:UpdateProperty("Driver Version", DRIVER_VERSION) end)
  pcall(function() C4:UpdateProperty("Web Page Status", "Page build " .. PAGE_BUILD .. " (not yet loaded)") end)
  setStatus("Starting")
  pcall(restorePersistedState)
  publishUi()
  schedulePoll(5)
end

function OnPropertyChanged(strProperty)
  if strProperty == "Host" or strProperty == "Port" or strProperty == "Username" or
     strProperty == "Password" or strProperty == "Site" or strProperty == "Controller Type" or
     strProperty == "Verify Certificate" then
    g_settingsGen = g_settingsGen + 1
    g_loggedIn = false
    g_cookies, g_csrf = {}, nil
    g_clientNames, g_clientsAt = {}, nil
    cancelLogin("Login cancelled: settings changed", false, true)
    invalidateApi(API_SETTINGS_ERR)
    schedulePoll(2)
  end
end

function OnBindingChanged(idBinding, strClass, bIsBound, otherDeviceId, otherBindingId)
  if idBinding ~= CONTROLLER_BINDING then return end
  local cid = tonumber(otherDeviceId)
  if not cid or cid <= 0 then return end
  if bIsBound then
    logv("Bound child " .. cid .. "; requesting registration", false)
    helloChild(cid)
  elseif g_children[tostring(cid)] ~= nil then
    local key = g_children[tostring(cid)]
    g_children[tostring(cid)] = nil
    cancelPowerCycle(key, "child " .. cid .. " unbound")
    logv("Child " .. cid .. " unbound", false)
  end
end

function ReceivedFromProxy(idBinding, strCommand, tParams)
  if idBinding == UI_BINDING and RFP[strCommand] then RFP[strCommand](idBinding, strCommand, tParams) end
end

function ExecuteCommand(strCommand, tParams)
  tParams = tParams or {}
  logv("ExecuteCommand: " .. tostring(strCommand), true)
  if strCommand == "LUA_ACTION" then
    local a = tostring(tParams.ACTION or "")
    logv("LUA_ACTION " .. a, false)
    if EC[a] then return EC[a](tParams) end
    return
  end
  if EC[strCommand] then return EC[strCommand](tParams) end
  local hello = string.match(strCommand, "^UI_HELLO_(.+)$")
  if hello then return helloCheck(hello) end

  -- From the child drivers
  if strCommand == "UO_REGISTER" then
    local childId = tostring(tParams.CHILD_ID or "")
    if childId ~= "" and tParams.KEY then
      g_children[childId] = tostring(tParams.KEY)
      local o = g_outletByKey[tParams.KEY]
      pcall(function()
        C4:SendToDevice(tonumber(childId), "UO_STATUS", { KEY = tParams.KEY, STATE = o and (o.on and "ON" or "OFF") or "UNKNOWN", PARENT_ID = tostring(C4:GetDeviceID()) })
      end)
    end
    return
  end
  if strCommand == "UO_UNREGISTER" then
    local childId = tostring(tParams.CHILD_ID or "")
    local key = tParams.KEY and tostring(tParams.KEY) or ""
    if key == "" and childId ~= "" then key = g_children[childId] or "" end
    if key ~= "" then cancelPowerCycle(key, "child unregistered") end
    if childId ~= "" and g_children[childId] ~= nil then
      g_children[childId] = nil
      logv("Child " .. childId .. " unregistered", false)
    end
    return
  end
  if strCommand == "UO_COMMAND" then
    local action = tostring(tParams.ACTION or "")
    local on = nil
    if action == "ON" or action == "CLOSE" then
      on = true
    elseif action == "OFF" or action == "OPEN" then
      on = false
    elseif action ~= "TOGGLE" then
      logv("UO_COMMAND ignored invalid ACTION: " .. string.format("%q", action), false)
      return
    end
    queueWrite(tostring(tParams.KEY or ""), on, "child")
    return
  end
  if strCommand == "UO_POWER_CYCLE" then
    startPowerCycle(tostring(tParams.KEY or ""), tParams.DELAY, "child")
    return
  end
  if strCommand == "UO_POWER_CYCLE_CANCEL" then
    local key = tostring(tParams.KEY or "")
    if key ~= "" then
      if tostring(tParams.RESTORE or "") == "ON" then
        local c = g_cycles[key]
        if c then
          supersedeCycleWithOn(c, "property change",
            "Power cycle cancelled for " .. key .. ": restored old outlet ON", "child property changed")
        end
      else
        cancelPowerCycle(key, "child cancelled")
      end
    end
    return
  end
  logv("Unhandled ExecuteCommand: " .. tostring(strCommand), false)
end
