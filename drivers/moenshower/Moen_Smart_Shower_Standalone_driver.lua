--[[==============================================================================
	Moen Smart Shower / U by Moen Digital Shower Valve - Control4 Driver
	STANDALONE VERSION - no external Python bridge required.
	v317: Local Bridge: a refused command is followed by a state read; the Shower Key works from off;
	      a start no longer fires Started, Stopped, Started; "Shower Ready" fires. Moen Cloud: a failed
	      Pusher authorisation is tried again.
	v315: a failed connect to the bridge is retried also when the controller reports it as an error.
	v311: Cloud Status is derived from the real auth state; auth retries back off (15 s doubling, cap 15 min, 30 min after a rejected login); first failure of a streak is always logged.
	v308: UI_STATE is written only when its content changes (seq no longer makes every poll a new event).
	v307: descriptions show device name and parameter values in Composer programming.
	Unofficial / community driver. Not affiliated with or supported by
	Moen, Fortune Brands, or Control4.

	Same project/author as Moen_Smart_Shower_driver.lua (the bridge-based
	version), Haiku_SenseME_driver.lua, and IntelliFire_driver.lua.

	================================================================================
	v300: UI BUTTON + WEB VIEW (replaces Thermostat + Extras)
	================================================================================
	The thermostatV2 proxy made the shower read as a second thermostat in the
	room. v300 swaps it for a uibutton proxy whose Navigator tile opens a
	bundled page (www/shower<N>.html). The page and driver talk like this:
	  driver -> page: ONE variable, UI_STATE, holding a JSON snapshot of the
	                  whole shower (also sent with C4:SendDataToUI). seq is
	                  bumped only when the snapshot content changes, so the
	                  page can drop Navigator's duplicate deliveries without a
	                  new variable event on every poll (v308).
	  page -> driver: PARAMETER-FREE commands (UI_SHOWER_ON, UI_PRESET_2,
	                  UI_TEMP_SET_104, UI_OUTLET_1_ON, ...) so nothing is lost
	                  in Navigator's param translation. The value lives in the
	                  command name; EC entries are registered in loops below.
	  page build:     the page sends UI_HELLO_<build> on open; a mismatch with
	                  PAGE_BUILD logs "PAGE IS STALE" (Navigator caches pages,
	                  so the page FILE is renamed every page release).
	Also new: SHOWER_RUNNING / SHOWER_MODE / CURRENT_TEMP / TARGET_TEMP /
	ACTIVE_PRESET variables, Shower Started / Ready / Stopped events, a
	Running icon state, and a faster poll only while the water is on
	("Running Poll Interval"). The protocol layer and every Action_*
	function are unchanged. Safety rule unchanged: nothing the page does on
	open, refresh or reconnect can turn water on - only an explicit Start,
	preset tap or outlet-on tap.

	================================================================================
	v200 CHANGE FROM v102 - PROXY/UI LAYER ONLY, PROTOCOL LAYER UNTOUCHED
	================================================================================
	v201: fixes a bug found on the FIRST live test against the real device -
	Extras tab rendered but was empty because SyncExtras sent the XML under
	the wrong SendToProxy parameter key (extras_setup/extras_state instead of
	the real wire key, "XML" - see the note at SyncExtras below and the .xml
	header for the full explanation). Also replaced the shower icon with a
	clearer rain-showerhead design.

	v202: (1) repackaged under the ORIGINAL file name - v200/v201 were
	packaged with version suffixes on the outer .c4z, which broke Composer's
	"update the existing bound device" matching and is why the icon change
	in v201 never actually reached the real device. (2) added hvac_modes
	capability (see .xml) so the native thermostat card gets an Off/Heat
	toggle, not just the Extras switch. (3) fixed the inbound RFP command
	names - SET_MODE_HVAC / SET_SETPOINT_HEAT, not SET_HVAC_MODE /
	SET_HEAT_SETPOINT - found via the DriverWorks "Thermostat Unhandled
	Commands" reference page. (4) Extras preset buttons now show "Preset N"
	as the row label and the live Moen preset title as the button text,
	instead of the live title in both places.
	================================================================================
	v102 modeled the shower as a Pool/Spa proxy: on/off was a pool "heat mode"
	and presets only existed as Composer actions, invisible in Navigator - the
	one thing the user actually interacts with wasn't in the UI at all. v200
	moves to a Thermostat proxy with the Extras framework (has_extras,
	EXTRAS_SETUP_CHANGED/EXTRAS_STATE_CHANGED), which gives Navigator a native
	on/off switch plus one button per real preset (pulled live from the Moen
	API, never hardcoded) - see the .xml header's decision record for the full
	writeup of why, including the live-tested capabilities-block-placement fix
	that made Composer accept a thermostatV2 proxy in the first place.

	NONE of the REST auth/polling chain or the Pusher WebSocket control path
	changed in this version - that logic is proven (see
	Moen_Smart_Shower_Test_Plan_RECONSTRUCTED.md) and out of scope per this
	project's rules. Only SyncProxiesFromState (now split into thermostat
	notifications + SyncExtras) and the RFP/EC command surface changed.
	Action_ShowerOn/Action_ShowerOff/Action_Resume/Action_SetTemperature/
	Action_SetOutlet/Action_ActivatePreset are REUSED UNCHANGED from v102 -
	they contain the proven Moen payload construction and were deliberately
	not touched.

	INBOUND THERMOSTAT COMMAND NAMES (SET_HVAC_MODE, SET_HEAT_SETPOINT) ARE
	AN INFERENCE, not confirmed from the DriverWorks docs (which document the
	outbound _CHANGED notifications in full but not the inbound SET_ commands
	for this specific proxy). Inferred by analogy with every other proxy
	already proven in this project (SET_LEVEL/light_v2, SET_POOL_HEATMODE
	SET_POOL_SETPOINT/SET_AUX_MODE/pool - all follow "SET_" + the matching
	_CHANGED notification's base name). If wrong, RFP's else-branch logs the
	real strCommand instead of silently failing - check the log during the
	Phase 1 acceptance test and fix in one pass if needed. Extras command
	names (below) are NOT a guess - they're strings this driver defines
	itself in the extras_setup XML it sends, so whatever we put in the
	"command" attribute is exactly what comes back through RFP.

	================================================================================
	WHY THIS VERSION EXISTS / HOW IT DIFFERS FROM THE BRIDGE VERSION (v100/v102 history)
	================================================================================
	The original Moen_Smart_Shower_driver.lua offloaded all cloud/HTTPS/Pusher-
	WebSocket work to a separate always-on Python process ("the bridge") because,
	at the time it was written, this project had only confirmed raw TCP/UDP as
	available DriverWorks network primitives - TLS and WebSocket framing were
	unconfirmed.

	That bridge was built, deployed, and live-tested end to end against a real
	account and a real shower (see Moen_Smart_Shower_Test_Plan.md) - it works.
	This standalone version exists because it turns out Control4 DOES ship an
	official, supported client-side WebSocket module as part of the public
	"drivers-common-public" library (github.com/control4/drivers-common-public,
	module/websocket.lua), alongside the documented C4:urlGet/C4:urlPost HTTPS
	functions. That removes the reason for the external bridge: this driver now
	does the Moen REST auth/polling AND the Pusher WebSocket control directly,
	running entirely on the Control4 controller. No separate machine needed.

	CONFIRMED LIVE (v102, re-confirmed unchanged in v200): this standalone
	transport genuinely works against a real Director - Cloud Status:
	Authenticated, Pusher Status: Connected/subscribed, observed live in
	Composer Pro against the real EA-1. The bridge version's Moen protocol
	logic (endpoints, field names, control payloads, and critically the "must
	wait for pusher_internal:subscription_succeeded before sending a client-
	event, or Pusher silently drops it" fix) is carried over exactly.

	================================================================================
	REQUIRED PROJECT FILES (see this driver's setup notes)
	================================================================================
	This driver requires the following files from control4/drivers-common-public
	(MIT-style public library, intended for exactly this kind of reuse) to be
	present in the SAME DriverEditor project, at these exact relative paths,
	so that Lua's require('drivers-common-public.global.url') etc. resolve:
	  drivers-common-public/global/handlers.lua
	  drivers-common-public/global/lib.lua
	  drivers-common-public/global/timer.lua
	  drivers-common-public/global/url.lua
	  drivers-common-public/module/json.lua
	  drivers-common-public/module/metrics.lua
	  drivers-common-public/module/websocket.lua
	These were fetched verbatim from that public repo and are NOT modified.

	NOTE ON DISPATCH STYLE: drivers-common-public/global/handlers.lua defines
	the actual Control4 entry-point functions (ExecuteCommand, OnPropertyChanged,
	ReceivedFromProxy, OnConnectionStatusChanged, ReceivedFromNetwork) itself,
	dispatching by table lookup (EC[cmd], OPC[prop], RFP[binding], etc.) rather
	than a single if/elseif chain. This driver follows that convention - it does
	NOT redefine those 5 functions directly, it populates the dispatch tables.
	This is required because module/websocket.lua's dynamic network binding
	relies on OCS[]/RFN[] already being wired up by handlers.lua. UNCHANGED
	from v102 - Extras taps arrive as strCommand values into the SAME
	RFP[MASTER_BINDING] function pool commands used to use, not a separate
	PRX_CMD table (that convention was only used by the Phase 0 throwaway
	driver, which didn't use handlers.lua at all).

	================================================================================
	MOEN CLOUD API - unchanged from v102/bridge version, ported 1:1
	================================================================================
	  GET  https://www.moen-iot.com/v2/authenticate?email=..&password=..  -> {token}
	  GET  https://www.moen-iot.com/v3/credentials      (header User-Token) -> {app_key, cluster}
	  GET  https://www.moen-iot.com/v2/showers          (header User-Token) -> [devices]
	  GET  https://www.moen-iot.com/v5/showers/{serial} (header User-Token) -> device detail incl. "channel"
	  POST https://www.moen-iot.com/v3/pusher-auth      (header User-Token, body socket_id=&channel_name=) -> {auth}
	  WSS  wss://ws-<cluster>.pusher.com/app/<app_key>?protocol=7&client=c4lua&version=1.0
	    -> control frames: {"event":"client-state-desired","channel":"private-<channel>",
	                         "data":{"type":"control","data":{"action":"<action>","params":{...}}}}
	Actions: shower_on {preset}, shower_off {}, shower_set {..full preset payload..}
	(activates a preset AND turns shower on), temperature_set {target_temperature},
	outlets_set {outlets:[{position,active},...]}.
	Modes seen live: off, adjusting, ready. (pause / paused-by-preset not yet
	exercised live - see Test Plan.)

	Unlike the bridge, this driver holds ONE persistent Pusher WebSocket
	connection open for the life of the driver (reconnecting with a short
	delay if it drops) instead of opening a fresh one per command - this
	should make control noticeably snappier than the bridge's ~1-4s-per-command
	reconnect pattern, while keeping the same "never send a client- event
	before subscription_succeeded" safety rule that fixed the bridge's
	multi-outlet preset bug.

	================================================================================
	SAFETY RULE (unchanged, still the most important comment in this file):
	nothing in this driver may send shower_on as a side effect of driver load,
	reconnect, property change, or state resync. OnDriverLateInit only ever
	calls StartAuthFlow/NotifyOnline(false) - never Action_ShowerOn. Every
	Action_ShowerOn call site below is reachable only from an explicit,
	user-initiated command (RFP proxy command or EC Composer command).
================================================================================]]

require ('drivers-common-public.global.handlers')
require ('drivers-common-public.global.timer')
require ('drivers-common-public.global.url')
WebSocket = require ('drivers-common-public.module.websocket')
-- JSON is already made global by global/url.lua (via global/lib.lua)

-- ===================== Constants ============================
-- Keep in sync with <version> in driver.xml; shown in the read-only "Driver Version" property
DRIVER_VERSION = "317"
API_BASE_URL       = 'https://www.moen-iot.com'
API_AUTHENTICATE   = '/v2/authenticate'
API_CREDENTIALS    = '/v3/credentials'
API_SHOWERS        = '/v2/showers'
API_SHOWER_DETAIL  = '/v5/showers/%s'
API_PUSHER_AUTH    = '/v3/pusher-auth'
PUSHER_CHANNEL_PREFIX = 'private-'

-- v200: single Thermostat+Extras proxy instead of Pool. See the decision
-- record in Moen_Smart_Shower_Standalone_driver.xml for why. Outlets are no
-- longer pushed to the UI at all (SyncExtras below only publishes the on/off
-- switch and preset buttons); Action_SetOutlet is retained and reachable via
-- the "Set Outlet" Composer command for programming use.
MASTER_BINDING  = 5001     -- v300: uibutton proxy (was thermostatV2)

-- Web view page. RENAME THE FILE AND BUMP BOTH VALUES ON EVERY PAGE CHANGE
-- (Navigator caches controller:// pages; a query string does not bust it).
-- driver.xml's web_view_url must point at the same file.
PAGE_FILE  = 'shower2.html'
PAGE_BUILD = '2'

AUTH_RETRY_SECONDS = 15          -- first retry delay; doubles on each failure in a streak
AUTH_RETRY_MAX_SECONDS = 900     -- cap for transient failures (15 min)
AUTH_REJECTED_MAX_SECONDS = 1800 -- cap after Moen rejected the login (401/403/404, 30 min)
WS_RECONNECT_SECONDS = 5
WS_RECONNECT_MAX_SECONDS = 60    -- cap while Pusher authorisation keeps failing
PENDING_SEND_TIMEOUT_SECONDS = 10
BRIDGE_START_SECONDS = 10        -- how long a start may take before "off" from the bridge is believed
BRIDGE_READY_F = 1               -- Local Bridge: "ready" starts this close to the target
BRIDGE_READY_HOLD_F = 2          -- and ends when the water is further away than this

-- ===================== Globals / Config ============================
g_email          = ''
g_password       = ''
g_configuredSerial = ''
g_pollInterval   = 20
g_runningPollInterval = 4  -- used only while the water is on
g_activePollInterval  = nil -- interval the repeating poll timer is running at
g_logMode        = 'Off'
g_tempMin        = 60
g_tempMax        = 115
-- Outlet slot->position properties, kept for "Set Outlet" and to interpret
-- the API - unchanged from v102, just no longer feed a UI aux list.
g_outletPos      = { 1, 2, 3, 4 }

g_token          = nil
g_pusherKey      = nil
g_pusherCluster  = nil
g_serial         = nil
g_device         = {}      -- last decoded /v5/showers/{serial} response
g_cloudAuthenticated = false
g_lastError      = ''
g_cloudMsg       = ''      -- what Cloud Status says while not authenticated (see CloudStatusText)
g_authFailCount  = 0       -- consecutive failed auth attempts; 0 = no failure streak
g_authRejected   = false   -- the streak includes a 401/403/404 on /v2/authenticate

g_ws             = nil
g_wsSubscribed   = false
g_socketId       = nil
g_channelName    = nil
g_pendingSends   = {}
g_pusherAuthFails = 0      -- failed Pusher authorisations since the last subscription

g_bridgeMode     = nil     -- mode from the last bridge state line (never a guess)
g_bridgeStarting = false   -- a start was sent and the bridge has not reported water on yet
g_bridgeCmdOpen  = false   -- a command (not get_state) was sent since the last error reply; state lines do not clear it
g_bridgeKeepError = false  -- keep the error text through the state line that follows it
g_bridgeLastPreset = nil   -- last preset the bridge reported as active
g_readyFired     = false   -- Local Bridge: "Shower Ready" is done for this run

g_online        = false
g_unitConnected = nil      -- cloud-reported unit connectivity; nil when the payload has no flag
g_loggedConnectivityGap = false
g_uiSeq         = 0        -- bumped when the UI_STATE content changes (page dedupes on it)
g_uiSig         = nil      -- UI_STATE content without seq, as last written
g_lastMode      = nil      -- previous mode, for Started/Ready/Stopped events
g_lastIcon      = nil

-- ===================== Logging helper ============================
function LOG(msg)
	if (g_logMode == 'Print' or g_logMode == 'Print and Log') then
		print ('[MoenShowerSA] ' .. tostring (msg))
	end
	if (g_logMode == 'Log' or g_logMode == 'Print and Log') then
		C4:DebugLog ('[MoenShowerSA] ' .. tostring (msg))
	end
end

-- ===================== Driver lifecycle ============================
function OnDriverInit ()
	LoadProperties ()
	C4:UpdateProperty("Driver Version", DRIVER_VERSION)
	-- UI_STATE must be visible (hidden=false) or the page cannot subscribe.
	C4:AddVariable ('UI_STATE', '', 'STRING', true, false)
	C4:AddVariable ('SHOWER_RUNNING', '0', 'BOOL', true, false)
	C4:AddVariable ('SHOWER_MODE', 'unknown', 'STRING', true, false)
	C4:AddVariable ('CURRENT_TEMP', '0', 'NUMBER', true, false)
	C4:AddVariable ('TARGET_TEMP', '0', 'NUMBER', true, false)
	C4:AddVariable ('ACTIVE_PRESET', '0', 'NUMBER', true, false)
	LOG ('OnDriverInit')
end

-- SAFETY: this function (and everything it calls) must never call
-- Action_ShowerOn. It only authenticates and starts polling/subscribing -
-- see the safety rule in the file header.
function OnDriverLateInit ()
	LoadProperties ()
	C4:UpdateProperty("Driver Version", DRIVER_VERSION)
	NotifyOnline (false)
	StartAuthFlow ()
end

function OnDriverDestroyed ()
	Bridge_Stop ()
	CancelTimer ('MoenPollTimer')
	CancelTimer ('MoenAuthRetryTimer')
	CancelTimer ('MoenWSReconnectTimer')
	CancelTimer ('MoenSendTimeoutCheck')
	if (g_ws) then
		g_ws:delete ()
		g_ws = nil
	end
end

function LoadProperties ()
	g_email            = Properties ['Moen Account Email'] or g_email
	g_password         = Properties ['Moen Account Password'] or g_password
	g_configuredSerial = Properties ['Device Serial Number Override'] or g_configuredSerial
	g_pollInterval     = tonumber (Properties ['Poll Interval (seconds)']) or g_pollInterval
	g_runningPollInterval = tonumber (Properties ['Running Poll Interval (seconds)']) or g_runningPollInterval
	g_logMode          = Properties ['Log Mode'] or g_logMode
	g_tempMin          = tonumber (Properties ['Target Temp Min (F)']) or g_tempMin
	g_tempMax          = tonumber (Properties ['Target Temp Max (F)']) or g_tempMax

	g_outletPos [1] = tonumber (Properties ['Outlet 1 Position']) or g_outletPos [1]
	g_outletPos [2] = tonumber (Properties ['Outlet 2 Position']) or g_outletPos [2]
	g_outletPos [3] = tonumber (Properties ['Outlet 3 Position']) or g_outletPos [3]
	g_outletPos [4] = tonumber (Properties ['Outlet 4 Position']) or g_outletPos [4]
	g_transport        = Properties ['Transport'] or g_transport
	g_bridgeHost       = Properties ['Bridge Host'] or g_bridgeHost
	g_bridgePort       = tonumber (Properties ['Bridge Port']) or g_bridgePort
end

-- ===================== Property change dispatch (handlers.lua convention) ==========
OPC = OPC or {}

OPC ['Moen_Account_Email'] = function (value)
	g_email = value
	LOG ('Email changed - restarting auth')
	RestartEverything ()
end

OPC ['Moen_Account_Password'] = function (value)
	g_password = value
	LOG ('Password changed - restarting auth')
	RestartEverything ()
end

OPC ['Device_Serial_Number_Override'] = function (value)
	g_configuredSerial = value
	RestartEverything ()
end

OPC ['Poll_Interval_(seconds)'] = function (value)
	g_pollInterval = tonumber (value) or g_pollInterval
	g_activePollInterval = nil
	if (g_cloudAuthenticated) then UpdatePollRate () end
end

OPC ['Running_Poll_Interval_(seconds)'] = function (value)
	g_runningPollInterval = tonumber (value) or g_runningPollInterval
	g_activePollInterval = nil
	if (g_cloudAuthenticated) then UpdatePollRate () end
end

OPC ['Log_Mode'] = function (value)
	g_logMode = value
end

OPC ['Target_Temp_Min_(F)'] = function (value)
	g_tempMin = tonumber (value) or g_tempMin
	SyncProxiesFromState ()
end

OPC ['Target_Temp_Max_(F)'] = function (value)
	g_tempMax = tonumber (value) or g_tempMax
	SyncProxiesFromState ()
end

OPC ['Outlet_1_Position'] = function (value) g_outletPos [1] = tonumber (value) or g_outletPos [1] end
OPC ['Outlet_2_Position'] = function (value) g_outletPos [2] = tonumber (value) or g_outletPos [2] end
OPC ['Outlet_3_Position'] = function (value) g_outletPos [3] = tonumber (value) or g_outletPos [3] end
OPC ['Outlet_4_Position'] = function (value) g_outletPos [4] = tonumber (value) or g_outletPos [4] end

function RestartEverything ()
	Bridge_Stop ()
	CancelTimer ('MoenPollTimer')
	CancelTimer ('MoenAuthRetryTimer')
	CancelTimer ('MoenWSReconnectTimer')
	CancelTimer ('MoenSendTimeoutCheck')
	g_pendingSends = {}
	g_wsSubscribed = false
	g_socketId = nil
	g_channelName = nil
	g_token = nil
	g_cloudAuthenticated = false
	ResetAuthFailures ()
	g_unitConnected = nil
	g_activePollInterval = nil
	if (g_ws) then
		g_ws:delete ()
		g_ws = nil
	end
	NotifyOnline (false)
	StartAuthFlow ()
end

-- v300: the uibutton proxy has no online notification; online state now
-- rides in UI_STATE so the page can show "Offline" instead of stale data.
function NotifyOnline (bOnline)
	local changed = (g_online ~= bOnline)
	g_online = bOnline
	if (changed) then PublishUI () end
	UpdateTileIcon ()
end

-- Repeating poll at the idle rate, or the faster running rate while the
-- water is on. Only restarts the timer when the wanted rate changes.
function UpdatePollRate ()
	local want = IsRunning () and g_runningPollInterval or g_pollInterval
	if (want == nil or want < 2) then want = 2 end
	if (want == g_activePollInterval) then return end
	g_activePollInterval = want
	CancelTimer ('MoenPollTimer')
	SetTimer ('MoenPollTimer', want * ONE_SECOND, PollDeviceDetails, true)
	LOG ('Poll interval now ' .. tostring (want) .. 's')
end

function IsRunning ()
	local mode = g_device.mode or 'unknown'
	return (mode ~= 'off' and mode ~= 'paused-by-preset' and mode ~= 'unknown')
end

-- ===================== REST auth / polling chain ============================
-- UNCHANGED FROM v102 - protocol layer is out of scope for this version.
function AuthHeaders ()
	return { ['User-Token'] = g_token }
end

-- Remove the account email and password (raw and URL-encoded) from text before
-- it reaches a log or a property, in case a transport error echoes the URL.
function Redact (text)
	text = tostring (text)
	for _, secret in ipairs ({ g_password, g_email, URLEncode (g_password or ''), URLEncode (g_email or '') }) do
		if (secret ~= nil and secret ~= '') then
			local from, to = string.find (text, secret, 1, true)
			while (from) do
				text = string.sub (text, 1, from - 1) .. '***' .. string.sub (text, to + 1)
				from, to = string.find (text, secret, from + 3, true)
			end
		end
	end
	return text
end

-- The one place the Cloud Status string is built, from the real auth state.
-- While g_cloudAuthenticated is false it can only show g_cloudMsg (the auth
-- failure or progress message), never an "Authenticated..." variant.
function CloudStatusText ()
	if (IsBridge ()) then return 'Not used (Local Bridge)' end
	if (not g_cloudAuthenticated) then
		if (g_cloudMsg ~= nil and g_cloudMsg ~= '') then return g_cloudMsg end
		return 'Not authenticated with Moen'
	end
	local cloudStr
	if (g_unitConnected == false) then
		cloudStr = 'Authenticated (unit offline)'
	elseif (g_unitConnected == nil) then
		cloudStr = 'Authenticated (unit state not reported)'
	else
		cloudStr = 'Authenticated'
	end
	if (g_lastError ~= nil and g_lastError ~= '') then
		cloudStr = cloudStr .. ' (last error: ' .. g_lastError .. ')'
	end
	return cloudStr
end

function SetCloudMsg (msg)
	g_cloudMsg = msg or ''
	C4:UpdateProperty ('Cloud Status', CloudStatusText ())
end

-- A good poll: the auth chain is complete, so the failure streak is over.
function ResetAuthFailures ()
	-- A retry armed by an earlier failure is stale once a poll succeeds.
	CancelTimer ('MoenAuthRetryTimer')
	g_authFailCount = 0
	g_authRejected = false
	g_cloudMsg = ''
end

-- Next retry delay: AUTH_RETRY_SECONDS * 2^(failures-1), capped.
function AuthRetryDelay ()
	local cap = g_authRejected and AUTH_REJECTED_MAX_SECONDS or AUTH_RETRY_MAX_SECONDS
	local delay = AUTH_RETRY_SECONDS
	for _ = 2, g_authFailCount do
		delay = delay * 2
		if (delay >= cap) then break end
	end
	if (delay > cap) then delay = cap end
	return delay
end

function StartAuthFlow ()
	-- v302: Local Bridge transport replaces the cloud start-up path.
	if (IsBridge ()) then
		Bridge_Start ()
		return
	end
	-- This flow replaces any pending retry; a second timer would restart it later.
	CancelTimer ('MoenAuthRetryTimer')
	g_cloudAuthenticated = false
	-- The repeating poll cannot work without a token, and its 401 would start a
	-- second auth flow beside this one. UpdatePollRate restarts it on success.
	CancelTimer ('MoenPollTimer')
	g_activePollInterval = nil
	if (g_email == '' or g_password == '') then
		g_lastError = 'Moen Account Email/Password not configured'
		LOG (g_lastError)
		SetCloudMsg ('Not configured (missing email/password)')
		return
	end
	-- Keep a failure message on screen during a retry; show progress only on a first attempt.
	if (g_authFailCount == 0) then SetCloudMsg ('Authenticating...') end
	local url = API_BASE_URL .. API_AUTHENTICATE
		.. '?email=' .. URLEncode (g_email) .. '&password=' .. URLEncode (g_password)
	urlGet (url, {}, OnAuthenticateResponse)
end

-- Record one failed auth attempt and schedule the next, with backoff.
-- reason: short text, no secrets. rejected: the HTTP code (string) when Moen
-- answered 401/403/404 to the login, else nil.
-- The first failure of a streak is logged even with Log Mode Off; later ones only follow Log Mode.
function AuthFailed (reason, rejected)
	g_cloudAuthenticated = false
	reason = Redact (reason)
	g_lastError = reason
	g_authFailCount = g_authFailCount + 1
	if (rejected) then g_authRejected = true end
	if (rejected) then
		g_cloudMsg = 'Moen rejected the login (' .. rejected .. '): check email/password'
	else
		g_cloudMsg = 'Error: ' .. reason
	end
	if (g_authFailCount == 1) then
		print ('[MoenShowerSA] ' .. g_cloudMsg)
		C4:ErrorLog ('[MoenShowerSA] ' .. g_cloudMsg)
	end
	LOG (reason .. ' (failure ' .. g_authFailCount .. ')')
	ScheduleAuthRetry ()
end

function ScheduleAuthRetry ()
	g_cloudAuthenticated = false
	CancelTimer ('MoenPollTimer')
	g_activePollInterval = nil
	local delay = AuthRetryDelay ()
	C4:UpdateProperty ('Cloud Status', CloudStatusText ())
	LOG ('Auth retry in ' .. delay .. 's')
	CancelTimer ('MoenAuthRetryTimer')
	SetTimer ('MoenAuthRetryTimer', delay * ONE_SECOND, StartAuthFlow)
end

function OnAuthenticateResponse (strError, code, headers, data, context, url)
	if (strError or code ~= 200 or type (data) ~= 'table' or not data.token) then
		local rejected = (not strError and (code == 401 or code == 403 or code == 404)) and tostring (code) or nil
		AuthFailed ('authenticate failed: ' .. tostring (strError or code), rejected)
		return
	end
	g_token = data.token
	LOG ('Authenticated with Moen cloud')
	urlGet (API_BASE_URL .. API_CREDENTIALS, AuthHeaders (), OnCredentialsResponse)
end

function OnCredentialsResponse (strError, code, headers, data, context, url)
	if (code == 401) then
		g_token = nil
		StartAuthFlow ()
		return
	end
	if (strError or code ~= 200 or type (data) ~= 'table') then
		AuthFailed ('credentials failed: ' .. tostring (strError or code))
		return
	end
	g_pusherKey = data.app_key
	g_pusherCluster = data.cluster
	ResolveSerial ()
end

function ResolveSerial ()
	if (g_configuredSerial ~= nil and g_configuredSerial ~= '') then
		g_serial = g_configuredSerial
		PollDeviceDetails ()
	else
		urlGet (API_BASE_URL .. API_SHOWERS, AuthHeaders (), OnShowersResponse)
	end
end

function OnShowersResponse (strError, code, headers, data, context, url)
	if (code == 401) then
		g_token = nil
		StartAuthFlow ()
		return
	end
	if (strError or code ~= 200 or type (data) ~= 'table' or data [1] == nil) then
		AuthFailed ('no showers found on account')
		return
	end
	g_serial = data [1].serial_number
	LOG ('Auto-selected shower serial ' .. tostring (g_serial))
	PollDeviceDetails ()
end

-- The /v5/showers/{serial} payload sometimes carries the controller's own
-- connection state. When it does, it wins over a successful poll: the cloud
-- keeps answering with the last known state for a unit that is offline, so
-- authentication success alone must not raise "online" (v309).
CONNECTIVITY_KEYS = { 'connected', 'is_connected', 'connection_status', 'unit_connected', 'online' }
CONNECTED_STRINGS = { connected = true, online = true, ['true'] = true }
DISCONNECTED_STRINGS = {
	disconnected = true, offline = true, ['false'] = true,
	['not_connected'] = true, ['not connected'] = true,
}

function DeviceConnectivity (data)
	if (type (data) ~= 'table') then return nil end
	for _, key in ipairs (CONNECTIVITY_KEYS) do
		local value = data [key]
		if (type (value) == 'boolean') then
			return value
		elseif (type (value) == 'string') then
			local lower = string.lower (value)
			if (CONNECTED_STRINGS [lower]) then return true end
			if (DISCONNECTED_STRINGS [lower]) then return false end
		end
	end
	return nil
end

function PollDeviceDetails ()
	if (IsBridge ()) then
		Bridge_Send ({ cmd = 'get_state' })
		return
	end
	local path = string.format (API_SHOWER_DETAIL, g_serial)
	urlGet (API_BASE_URL .. path, AuthHeaders (), OnDeviceDetailsResponse)
end

function OnDeviceDetailsResponse (strError, code, headers, data, context, url)
	if (code == 401) then
		g_token = nil
		StartAuthFlow ()
		return
	end
	if (strError or code ~= 200 or type (data) ~= 'table') then
		AuthFailed ('device details failed: ' .. tostring (strError or code))
		return
	end

	g_device = data
	g_cloudAuthenticated = true
	g_lastError = ''
	ResetAuthFailures ()
	g_unitConnected = DeviceConnectivity (data)
	if (g_unitConnected == nil and not g_loggedConnectivityGap) then
		local keys = {}
		for key in pairs (data) do table.insert (keys, tostring (key)) end
		table.sort (keys)
		LOG ('device details carry no connection flag; keys: ' .. table.concat (keys, ','))
		g_loggedConnectivityGap = true
	end

	UpdatePollRate ()

	if (g_channelName == nil and data.channel) then
		g_channelName = PUSHER_CHANNEL_PREFIX .. data.channel
		EnsureWebSocket ()
	end

	SyncProxiesFromState ()
	-- false only when the cloud explicitly reports the unit disconnected.
	NotifyOnline (g_unitConnected ~= false)
end

-- ===================== Pusher WebSocket (persistent connection) ============================
-- UNCHANGED FROM v102.
function EnsureWebSocket ()
	if (g_ws ~= nil) then return end
	if (g_pusherKey == nil or g_pusherCluster == nil) then return end

	local url = string.format ('wss://ws-%s.pusher.com/app/%s?protocol=7&client=c4lua&version=1.0',
		g_pusherCluster, g_pusherKey)

	LOG ('Opening Pusher WebSocket: ' .. url)
	g_ws = WebSocket:new (url)
	g_ws:SetEstablishedFunction (OnWSEstablished)
	g_ws:SetProcessMessageFunction (OnWSMessage)
	g_ws:SetOfflineFunction (OnWSOffline)
	g_ws:SetClosedByRemoteFunction (OnWSOffline)
	g_ws:Start ()
end

function OnWSEstablished (ws)
	LOG ('Pusher WebSocket handshake established, waiting for connection_established event')
end

function OnWSOffline (ws)
	LOG ('Pusher WebSocket offline/closed')
	g_wsSubscribed = false
	g_socketId = nil
	g_ws = nil
	C4:UpdateProperty ('Pusher Status', 'Disconnected')
	local delay = math.min (WS_RECONNECT_SECONDS * 2 ^ math.max (g_pusherAuthFails - 1, 0), WS_RECONNECT_MAX_SECONDS)
	SetTimer ('MoenWSReconnectTimer', delay * ONE_SECOND, EnsureWebSocket)
end

function OnWSMessage (ws, data)
	local ok, msg = pcall (function () return JSON:decode (data) end)
	if (not ok or type (msg) ~= 'table') then
		LOG ('Failed to decode Pusher message: ' .. tostring (data))
		return
	end

	local event = msg.event

	if (event == 'pusher:connection_established') then
		local ok2, inner = pcall (function () return JSON:decode (msg.data or '{}') end)
		if (ok2 and type (inner) == 'table' and inner.socket_id) then
			g_socketId = inner.socket_id
			LOG ('Pusher connection established, socket_id=' .. tostring (g_socketId))
			GetPusherAuthAndSubscribe ()
		end

	elseif (event == 'pusher_internal:subscription_succeeded') then
		g_wsSubscribed = true
		g_pusherAuthFails = 0
		LOG ('Pusher channel subscribed: ' .. tostring (g_channelName))
		C4:UpdateProperty ('Pusher Status', 'Connected / subscribed')
		FlushPendingSends ()

	elseif (event == 'pusher:error') then
		LOG ('Pusher error: ' .. tostring (msg.data))

	elseif (event == 'pusher:ping') then
		if (g_ws) then
			g_ws:Send (JSON:encode ({ event = 'pusher:pong', data = {} }))
		end
	end
	-- Server-pushed device state events (if any) are intentionally ignored here -
	-- this driver relies on REST polling (PollDeviceDetails) for state, same as
	-- the bridge version. Could be added later to reduce state latency further.
end

function GetPusherAuthAndSubscribe ()
	local url = API_BASE_URL .. API_PUSHER_AUTH
	local hdrs = AuthHeaders ()
	hdrs ['Content-Type'] = 'application/x-www-form-urlencoded'
	local body = 'socket_id=' .. URLEncode (g_socketId) .. '&channel_name=' .. URLEncode (g_channelName)
	urlPost (url, body, hdrs, OnPusherAuthResponse)
end

function OnPusherAuthResponse (strError, code, headers, data, context, url)
	if (strError or code ~= 200 or type (data) ~= 'table' or not data.auth) then
		LOG ('pusher-auth failed: ' .. tostring (strError or code))
		-- v317: nothing asks again while the socket stays up, so close it. OnWSOffline
		-- opens a new one, which authorises again.
		if (g_ws ~= nil and not g_wsSubscribed) then
			g_pusherAuthFails = g_pusherAuthFails + 1
			g_ws:Close ()
		end
		return
	end
	if (g_ws == nil) then return end
	local sub = { event = 'pusher:subscribe', data = { channel = g_channelName, auth = data.auth } }
	g_ws:Send (JSON:encode (sub))
end

-- ===================== Control event sending (with subscription-wait fix) ==========
-- UNCHANGED FROM v102. This is the direct Lua port of the fix proven in
-- moen_shower_bridge.py's send_control_event(): NEVER send a "client-"
-- prefixed event until Pusher has confirmed pusher_internal:subscription_succeeded,
-- or Pusher can silently drop it (this was the root cause of a real bug: a
-- multi-outlet preset only turning on one of two outlets).
function SendControlEvent (action, params)
	if (g_ws ~= nil and g_wsSubscribed) then
		DoSendControlEvent (action, params)
		return
	end

	table.insert (g_pendingSends, { action = action, params = params })
	LOG ('Queued control event (waiting on subscription): ' .. action)

	if (g_ws == nil) then
		EnsureWebSocket ()
	end

	SetTimer ('MoenSendTimeoutCheck', PENDING_SEND_TIMEOUT_SECONDS * ONE_SECOND, CheckPendingSendTimeout)
end

function DoSendControlEvent (action, params)
	local frame = {
		event = 'client-state-desired',
		channel = g_channelName,
		data = { type = 'control', data = { action = action, params = params } },
	}
	g_ws:Send (JSON:encode (frame))
	LOG ('Sent control event: ' .. action)
	SetTimer ('MoenPostCommandRefresh', 1500, PollDeviceDetails)
end

function FlushPendingSends ()
	local queued = g_pendingSends
	g_pendingSends = {}
	CancelTimer ('MoenSendTimeoutCheck')
	for _, item in ipairs (queued) do
		DoSendControlEvent (item.action, item.params)
	end
end

function CheckPendingSendTimeout ()
	if (#g_pendingSends == 0) then return end
	if (g_wsSubscribed) then
		FlushPendingSends ()
		return
	end
	LOG ('WARNING: dropping ' .. #g_pendingSends .. ' queued command(s) - Pusher subscription never confirmed in time')
	g_pendingSends = {}
end

-- ===================== High-level Moen actions ============================
-- UNCHANGED FROM v102 - reused as-is per the plan ("reuse those functions
-- unchanged - they contain the proven payload construction"). Every one of
-- these is reachable only from an explicit RFP proxy command or EC Composer
-- command below - never from driver load/reconnect/property-change/resync.
function Action_ShowerOn ()
	if (IsBridge ()) then Bridge_Power (true) return end
	if (g_device.mode == 'paused-by-preset' and g_device.active_preset) then
		SendControlEvent ('shower_on', { preset = tostring (g_device.active_preset) })
	else
		SendControlEvent ('shower_on', { preset = '0' })
	end
end

function Action_ShowerOff ()
	if (IsBridge ()) then Bridge_Power (false) return end
	SendControlEvent ('shower_off', {})
end

function Action_Resume ()
	if (IsBridge ()) then Bridge_Power (true) return end
	local activePreset = g_device.active_preset
	if (activePreset == nil) then
		LOG ('Cannot resume: no active_preset known')
		return
	end
	SendControlEvent ('shower_on', { preset = tostring (activePreset) })
end

function Action_SetTemperature (tempF)
	if (IsBridge ()) then Bridge_SetTemperature (tempF) return end
	SendControlEvent ('temperature_set', { target_temperature = math.floor (tempF + 0.5) })
end

function Action_SetOutlet (position, active)
	if (IsBridge ()) then Bridge_Outlet (position, active) return end
	local outlets = g_device.outlets or {}
	local outletStates = {}
	for _, o in ipairs (outlets) do
		local isActive = o.active or false
		if (o.position == position) then isActive = active end
		table.insert (outletStates, { position = o.position, active = isActive })
	end
	SendControlEvent ('outlets_set', { outlets = outletStates })
end

-- v301: forcePause (keypad starts only) sends ready_pauses_water = true so
-- the water stops at temperature instead of running until someone arrives.
function Action_ActivatePreset (position, forcePause)
	if (IsBridge ()) then
		if (forcePause == true) then
			LOG ('Keypad pause-when-ready is not supported by the Local Bridge; preset runs normally')
		end
		Bridge_Preset (position)
		return
	end
	local presets = g_device.presets or {}
	local preset
	for _, p in ipairs (presets) do
		if (p.position == position) then preset = p end
	end
	if (preset == nil) then
		LOG ('Preset ' .. tostring (position) .. ' not found on device')
		return
	end
	local params = {
		active_preset = position,
		title = preset.title or '',
		greeting = preset.greeting or '',
		target_temperature = preset.target_temperature or 100,
		outlets = preset.outlets or {},
		timer_enabled = preset.timer_enabled or false,
		timer_length = preset.timer_length or 600,
		timer_ends_shower = preset.timer_ends_shower or false,
		timer_sounds_alert = (preset.timer_sounds_alert ~= false),
		ready_pauses_water = (forcePause == true) or preset.ready_pauses_water or false,
		ready_pushes_notification = preset.ready_pushes_notification or false,
		ready_sounds_alert = (preset.ready_sounds_alert ~= false),
	}
	-- Sending shower_set alone activates the preset AND turns the shower on -
	-- do not also send shower_on (matches api.py's activate_preset() note).
	SendControlEvent ('shower_set', params)
end

-- ===================== Temperature bounds helper ============================
-- UNCHANGED FROM v102.
function ClampTemp (t)
	t = tonumber (t)
	if (t == nil) then return g_tempMin end
	if (t < g_tempMin) then return g_tempMin end
	if (t > g_tempMax) then return g_tempMax end
	return t
end

-- ===================== Preset display helper ============================
-- Extras buttons must show the live preset title, never a hardcoded name -
-- presets are per-account and user-editable in the Moen app (this account
-- currently has 2, not 4 - do not assume a fixed count either).
function PresetDisplayName (p)
	if (p.title ~= nil and p.title ~= '') then return p.title end
	return 'Preset ' .. tostring (p.position)
end

-- ===================== Outlet display names ============================
-- No longer used by the UI (outlets aren't in Navigator in v200), kept for
-- ACTION_PRINT_DEBUG and possible future Composer-programming use.
OUTLET_ICON_NAMES = {
	[0] = 'Shower Head', [1] = 'Rain Shower', [2] = 'Hand Shower',
	[3] = 'Body Spray', [4] = 'Valve', [5] = 'Water Feature', [6] = 'Tub Spout',
}

function OutletDisplayName (o)
	if (o.name ~= nil and o.name ~= '') then return o.name end
	if (o.icon_index ~= nil and OUTLET_ICON_NAMES [o.icon_index] ~= nil) then
		return OUTLET_ICON_NAMES [o.icon_index]
	end
	return 'Outlet ' .. tostring (o.position)
end

-- ===================== Simple XML text-escaping helper ============================
-- XMLEncode was previously provided transitively via drivers-common-public;
-- kept explicit here so Extras label/text building never depends on preset
-- titles happening to be XML-safe (they're free-text in the Moen app).
function ExtrasXMLEncode (s)
	s = tostring (s or '')
	s = s:gsub ('&', '&amp;')
	s = s:gsub ('<', '&lt;')
	s = s:gsub ('>', '&gt;')
	s = s:gsub ('"', '&quot;')
	return s
end

-- ===================== Navigator tile icon (v306) ============================
-- The tile shows the water temperature by switching between icon states
-- that have the number drawn in: W<temp> (amber, warming) and R<temp> (green,
-- at temperature). States exist for 40-125 F (www/icons/device/temp); outside
-- that the number is clamped. Off, unknown, or no controllable link (bridge
-- down or shower not connected) shows the plain shower icon (Default).
-- Running with no temperature reported shows the Running icon.
-- icon_description is what List Navigator shows instead of the picture.
-- Local Bridge reports no 'ready' mode; BridgeRunMode works it out from the
-- current and target temperature.
-- Temperatures are Fahrenheit throughout (bridge current_f / target_f).
TILE_TEMP_MIN, TILE_TEMP_MAX = 40, 125
function TileIcon (mode)
	local running = (mode ~= 'off' and mode ~= 'unknown')
	if (not running or not ControlsAvailable ()) then
		return 'Default', 'Shower off'
	end
	local t = tonumber (g_device.current_temperature)
	if (t == nil) then
		return 'Running', 'Shower running'
	end
	t = math.floor (t + 0.5)
	local shown = math.max (TILE_TEMP_MIN, math.min (TILE_TEMP_MAX, t))
	if (mode == 'ready' or mode == 'paused-by-preset') then
		return 'R' .. shown, 'Ready ' .. t .. ' F'
	end
	return 'W' .. shown, 'Warming ' .. t .. ' F'
end

-- Sends ICON_CHANGED only when the icon name changes. Called from
-- SyncProxiesFromState and from NotifyOnline, so a dropped bridge also
-- puts the default icon back on the tile.
function UpdateTileIcon ()
	local mode = g_device.mode or 'unknown'
	local icon, iconText = TileIcon (mode)
	if (icon ~= g_lastIcon) then
		C4:SendToProxy (MASTER_BINDING, 'ICON_CHANGED', { icon = icon, icon_description = iconText }, 'NOTIFY')
		g_lastIcon = icon
	end
end

-- ===================== State sync (Moen state -> page, variables, events) ====
function SyncProxiesFromState ()
	local mode = g_device.mode or 'unknown'
	local isRunning = IsRunning ()

	-- Events fire on transitions only, never on the first state after load.
	if (g_lastMode ~= nil and g_lastMode ~= mode) then
		local wasRunning = (g_lastMode ~= 'off' and g_lastMode ~= 'paused-by-preset' and g_lastMode ~= 'unknown')
		if (isRunning and not wasRunning) then C4:FireEvent ('Shower Started') end
		if (mode == 'ready' and not (IsBridge () and g_readyFired)) then C4:FireEvent ('Shower Ready') end
		if (mode == 'off' and g_lastMode ~= 'unknown') then C4:FireEvent ('Shower Stopped') end
	end
	g_lastMode = mode
	if (mode == 'ready') then g_readyFired = true elseif (mode == 'off') then g_readyFired = false end

	C4:SetVariable ('SHOWER_RUNNING', isRunning and '1' or '0')
	C4:SetVariable ('SHOWER_MODE', mode)
	C4:SetVariable ('CURRENT_TEMP', tostring (math.floor ((tonumber (g_device.current_temperature) or 0) + 0.5)))
	C4:SetVariable ('TARGET_TEMP', tostring (math.floor ((tonumber (g_device.target_temperature) or 0) + 0.5)))
	C4:SetVariable ('ACTIVE_PRESET', tostring (tonumber (g_device.active_preset) or 0))

	UpdateTileIcon ()

	PublishUI ()
	UpdateKeyLeds ()

	C4:UpdateProperty ('Shower Mode', mode)
	C4:UpdateProperty ('Device Serial Number', g_serial or '')
	C4:UpdateProperty ('Device Name', g_device.name or '')

	C4:UpdateProperty ('Cloud Status', CloudStatusText ())

	C4:UpdateProperty ('Pusher Status', IsBridge () and 'Not used (Local Bridge)' or (g_wsSubscribed and 'Connected / subscribed' or 'Connecting...'))
end

-- ===================== Web view state ============================
-- One JSON snapshot of everything the page draws. Arrays are always real
-- Lua arrays (possibly empty); the page accepts {} or [] for an empty list.
function BuildUIState ()
	local presets = {}
	for _, p in ipairs (g_device.presets or {}) do
		local outs = {}
		for _, o in ipairs (p.outlets or {}) do
			if (type (o) == 'table' and o.active ~= false and o.position ~= nil) then
				table.insert (outs, tonumber (o.position) or o.position)
			end
		end
		table.insert (presets, {
			pos = tonumber (p.position) or p.position,
			title = PresetDisplayName (p),
			temp = tonumber (p.target_temperature),
			outlets = outs,
			timer = (p.timer_enabled and tonumber (p.timer_length)) or nil,
		})
	end
	local outlets = {}
	for _, o in ipairs (g_device.outlets or {}) do
		table.insert (outlets, {
			pos = tonumber (o.position) or o.position,
			name = OutletDisplayName (o),
			icon = tonumber (o.icon_index),
			on = (o.active == true),
		})
	end
	-- The snapshot without seq: PublishUI compares this to the last content it wrote and
	-- adds seq only when the content changes (v308, same as unifi-controller 1.0.14).
	return {
		t = 'moen',
		build = PAGE_BUILD,
		online = (IsBridge () and OnlineNow ()) or (not IsBridge () and g_online and g_cloudAuthenticated) or false,
		configured = (IsBridge () and g_bridgeHost ~= '') or (g_email ~= '' and g_password ~= ''),
		linked = ((IsBridge () and g_bridgeLinked) or (not IsBridge () and g_wsSubscribed)) and true or false,
		err = g_lastError or '',
		name = g_device.name or '',
		mode = g_device.mode or 'unknown',
		running = IsRunning (),
		cur = tonumber (g_device.current_temperature),
		tgt = tonumber (g_device.target_temperature),
		min = g_tempMin,
		max = g_tempMax,
		active = tonumber (g_device.active_preset),
		presets = presets,
		outlets = outlets,
	}
end

function PublishUI (bForce)
	local ok, snap = pcall (BuildUIState)
	if (not ok) then
		LOG ('PublishUI build failed: ' .. tostring (snap))
		return
	end
	local sok, sig = pcall (function () return JSON:encode (snap) end)
	if (not sok) then
		LOG ('PublishUI encode failed: ' .. tostring (sig))
		return
	end
	-- UI_STATE changes only with its content. seq alone changing on every poll made it a
	-- new event every poll for variable readers; the page still gets every change.
	if (not bForce and sig == g_uiSig) then return end
	g_uiSig = sig
	g_uiSeq = g_uiSeq + 1
	snap.seq = g_uiSeq
	local eok, json = pcall (function () return JSON:encode (snap) end)
	if (not eok) then
		LOG ('PublishUI encode failed: ' .. tostring (json))
		return
	end
	C4:SetVariable ('UI_STATE', json)
	pcall (C4.SendDataToUI, C4, json)
end

-- ===================== Proxy commands (Navigator -> this driver) ============================
RFP = RFP or {}

RFP [MASTER_BINDING] = function (idBinding, strCommand, tParams, args)
	-- v300: the uibutton proxy may send SELECT when the tile is tapped. It is
	-- deliberately NOT a toggle - opening the page must never start water.
	if (strCommand == 'SELECT') then
		PublishUI ()
		return
	end
	LOG ('Unhandled uibutton proxy command: ' .. tostring (strCommand))
	if (tParams) then
		for k, v in pairs (tParams) do
			LOG ('  param ' .. tostring (k) .. ' = ' .. tostring (v))
		end
	end
end

g_deferredTemp = nil
function OnDeferredSetTemp ()
	if (g_deferredTemp ~= nil) then
		Action_SetTemperature (g_deferredTemp)
		g_deferredTemp = nil
	end
end

g_pendingOutletPos = nil
g_pendingOutletState = nil

function OnDeferredSetOutlet ()
	if (g_pendingOutletPos ~= nil) then
		Action_SetOutlet (g_pendingOutletPos, g_pendingOutletState)
		g_pendingOutletPos = nil
		g_pendingOutletState = nil
	end
end

-- ===================== Local Bridge transport (v302) ============================
-- Talks to a small TCP bridge on the LAN (JSON lines, default port 8765)
-- instead of Moen's cloud. Selected by the "Transport" property. The cloud
-- code above is unchanged and remains selectable as "Moen Cloud".
-- SAFETY: connecting, reconnecting, the state line the bridge sends on
-- connect, page open, UI_REFRESH and the tile tap never start water. Only an
-- explicit Action_* call (shower on, resume, preset, outlet on) sends on/preset.
-- Setpoint changes are ignored while the shower is not running.
-- The bridge has no "pause when ready" flag, so the keypad force-pause option
-- is ignored on this transport (logged).
OCS = OCS or {}   -- handlers.lua dispatch tables; the bridge uses binding 7001
RFN = RFN or {}
BRIDGE_BINDING         = 7001   -- dynamic network binding, outside the websocket module's scan range
BRIDGE_RECONNECT_FIRST = 5
BRIDGE_RECONNECT_MAX   = 60
g_transport     = 'Local Bridge'
g_bridgeHost    = ''
g_bridgePort    = 8765
g_bridgeStatus  = 'Unknown'
g_bridgeWanted  = false
g_bridgeLinked  = false
g_bridgeBuffer  = ''
g_bridgeBackoff = BRIDGE_RECONNECT_FIRST
g_bridgeOpen    = false    -- v305: a TCPClient is open (connecting or connected)
g_bridgeConnHost = ''      -- v304: host/port the open socket was made with (not the current props)
g_bridgeConnPort = nil

function IsBridge ()
	return (g_transport == 'Local Bridge')
end

function Bridge_SetStatus (s)
	g_bridgeStatus = s
	C4:UpdateProperty ('Bridge Status', s)
	LOG ('Bridge: ' .. s)
end

function OnlineNow ()
	if (IsBridge ()) then
		return (g_bridgeLinked and g_device.shower_connected == true) and true or false
	end
	return g_cloudAuthenticated
end

-- v304: Local Bridge needs only the TCP link to the bridge; Moen cloud auth,
-- email/password and the websocket are never consulted in that mode.
function ControlsAvailable ()
	if (IsBridge ()) then return OnlineNow () end
	return g_cloudAuthenticated
end

function Bridge_Start ()
	g_bridgeWanted = true
	if (g_bridgeHost == nil or g_bridgeHost == '') then
		Bridge_SetStatus ('Set Bridge Host to the IP of the bridge machine')
		return
	end
	Bridge_Connect ()
end

-- v305: the bridge link is a Control4 TCPClient. Earlier versions used
-- C4:CreateNetworkConnection / NetConnect / SendToNetwork on dynamic binding
-- 7001: the socket came up and state lines arrived, but nothing the driver
-- sent reached the bridge. BRIDGE_BINDING stays in driver.xml (removing it
-- forces a project rework) but this driver no longer uses it for the bridge.
g_bridgeClient = nil       -- the one TCPClient whose callbacks are acted on

-- Closes the current client, if any. Its callbacks are ignored from here on,
-- so the disconnect that Close() causes cannot schedule a second reconnect.
function Bridge_CloseSocket ()
	local c = g_bridgeClient
	g_bridgeClient = nil
	if (c ~= nil) then
		LOG ('Bridge: closing socket to ' .. tostring (g_bridgeConnHost) .. ':' .. tostring (g_bridgeConnPort))
		pcall (function () c:Close () end)
	end
	g_bridgeOpen = false
	g_bridgeConnPort = nil
	g_bridgeLinked = false
	g_bridgeBuffer = ''
end

function Bridge_Connect ()
	if (not g_bridgeWanted or g_bridgeHost == '') then return end
	CancelTimer ('MoenBridgeReconnect')
	-- never leave a second client open next to the new one
	Bridge_CloseSocket ()
	g_bridgeBuffer = ''
	g_bridgeConnHost = g_bridgeHost
	g_bridgeConnPort = g_bridgePort
	g_bridgeOpen = true

	local client = C4:CreateTCPClient ()
	g_bridgeClient = client
	client
		:OnResolve (function (c)
			if (c ~= g_bridgeClient) then return end
			LOG ('Bridge: resolved ' .. tostring (g_bridgeConnHost))
		end)
		:OnConnect (function (c)
			if (c ~= g_bridgeClient) then
				LOG ('Bridge: ignored connect from a stale client')
				return
			end
			g_bridgeLinked = true
			g_bridgeBackoff = BRIDGE_RECONNECT_FIRST
			g_bridgeBuffer = ''
			Bridge_SetStatus ('Connected; waiting for state')
			c:ReadUpTo (4096)
			Bridge_Send ({ cmd = 'get_state' })
		end)
		:OnRead (function (c, data)
			if (c ~= g_bridgeClient) then return end
			Bridge_OnData (data)
			c:ReadUpTo (4096)
		end)
		:OnWrite (function (c)
			-- nothing to do: Bridge_Send logs each write's result itself
		end)
		:OnDisconnect (function (c, errCode, errMsg)
			if (c ~= g_bridgeClient) then
				LOG ('Bridge: ignored disconnect from a stale client')
				return
			end
			LOG ('Bridge: disconnected (' .. tostring (errCode) .. ') ' .. tostring (errMsg))
			g_bridgeClient = nil
			g_bridgeOpen = false
			g_bridgeLinked = false
			g_bridgeBuffer = ''
			NotifyOnline (false)
			if (g_bridgeWanted) then Bridge_ScheduleReconnect () end
		end)
		-- v315: a failed connect may be reported here instead of, or as well as, in
		-- OnDisconnect. Whichever comes first clears g_bridgeClient, so the other is ignored
		-- as stale and only one retry is scheduled.
		:OnError (function (c, errCode, errMsg)
			if (c ~= g_bridgeClient) then
				LOG ('Bridge: ignored error from a stale client')
				return
			end
			LOG ('Bridge: connection error (' .. tostring (errCode) .. ') ' .. tostring (errMsg))
			Bridge_CloseSocket ()
			NotifyOnline (false)
			if (g_bridgeWanted) then Bridge_ScheduleReconnect () end
		end)

	Bridge_SetStatus ('Connecting to ' .. g_bridgeHost .. ':' .. tostring (g_bridgePort))
	local ok, err = pcall (function () client:Connect (g_bridgeHost, g_bridgePort) end)
	if (not ok and client == g_bridgeClient) then
		LOG ('Bridge: Connect call failed: ' .. tostring (err))
		g_bridgeClient = nil
		g_bridgeOpen = false
		if (g_bridgeWanted) then Bridge_ScheduleReconnect () end
	end
end

function Bridge_Stop ()
	g_bridgeWanted = false
	CancelTimer ('MoenBridgeReconnect')
	Bridge_StartDone ()
	g_bridgeMode = nil
	g_bridgeCmdOpen = false
	g_bridgeKeepError = false
	Bridge_CloseSocket ()
	g_bridgeBackoff = BRIDGE_RECONNECT_FIRST
end

function Bridge_ScheduleReconnect ()
	local delay = g_bridgeBackoff
	g_bridgeBackoff = math.min (g_bridgeBackoff * 2, BRIDGE_RECONNECT_MAX)
	Bridge_SetStatus ('Disconnected; retrying in ' .. delay .. 's')
	SetTimer ('MoenBridgeReconnect', delay * ONE_SECOND, Bridge_Connect)
end

-- Line buffering: TCP delivers arbitrary chunks; split on \n only.
function Bridge_OnData (strData)
	g_bridgeBuffer = g_bridgeBuffer .. (strData or '')
	if (#g_bridgeBuffer > 65536) then g_bridgeBuffer = '' end
	while (true) do
		local nl = string.find (g_bridgeBuffer, '\n', 1, true)
		if (nl == nil) then break end
		local line = string.sub (g_bridgeBuffer, 1, nl - 1)
		g_bridgeBuffer = string.sub (g_bridgeBuffer, nl + 1)
		line = string.gsub (line, '\r$', '')
		if (line ~= '') then Bridge_OnLine (line) end
	end
end

function Bridge_OnLine (line)
	local ok, msg = pcall (function () return C4:JsonDecode (line) end)
	if (not ok or type (msg) ~= 'table') then
		LOG ('Bridge: could not decode line')
		return
	end
	if (msg.event == 'state') then
		Bridge_OnState (msg)
	elseif (msg.event == 'error') then
		LOG ('Bridge error: ' .. tostring (msg.msg))
		Bridge_SetStatus ('Bridge error: ' .. tostring (msg.msg))
		-- v317: the command was refused, so the optimistic state is wrong. Ask for the real
		-- one, once per command. The command itself is not repeated.
		if (g_bridgeCmdOpen) then
			g_bridgeCmdOpen = false
			g_bridgeKeepError = true
			g_keyOptimistic = nil
			Bridge_StartDone ()
			Bridge_Send ({ cmd = 'get_state' })
		end
	end
end

-- 'ready' while the water is at the target, else 'adjusting'. Once ready, a small dip
-- does not switch back.
function BridgeRunMode (current, target)
	current, target = tonumber (current), tonumber (target)
	if (current == nil or target == nil) then return 'adjusting' end
	local band = (g_bridgeMode == 'ready') and BRIDGE_READY_HOLD_F or BRIDGE_READY_F
	return (math.abs (current - target) <= band) and 'ready' or 'adjusting'
end

-- The bridge writes temperature and outlets before the water, and sends a state line with
-- on = false for each. Until water on, an error or the timeout, those lines are not a stop.
function Bridge_StartPending ()
	if (IsRunning ()) then return end
	g_bridgeStarting = true
	SetTimer ('MoenBridgeStart', BRIDGE_START_SECONDS * ONE_SECOND, function ()
		g_bridgeStarting = false
		Bridge_Send ({ cmd = 'get_state' })
	end)
end

function Bridge_StartDone ()
	g_bridgeStarting = false
	CancelTimer ('MoenBridgeStart')
end

-- Maps the bridge state line onto g_device, so SyncProxiesFromState, the
-- web view snapshot (BuildUIState) and the keypad logic work unchanged.
function Bridge_OnState (msg)
	g_device = g_device or {}
	g_device.shower_connected = (msg.shower_connected == true)
	if (msg.on == true) then
		Bridge_StartDone ()
		g_bridgeMode = BridgeRunMode (msg.current_f, msg.target_f)
		g_device.mode = g_bridgeMode
	elseif (not g_bridgeStarting) then
		-- Without its link to the shower the bridge does not know that the water is off
		-- (after a bridge restart it says off), so the last reported mode stays.
		if (g_device.shower_connected or g_bridgeMode == nil) then g_bridgeMode = 'off' end
		g_device.mode = g_bridgeMode
	end
	g_device.current_temperature = msg.current_f
	g_device.target_temperature = msg.target_f
	g_device.active_preset = msg.active_preset
	if ((tonumber (msg.active_preset) or 0) > 0) then g_bridgeLastPreset = tonumber (msg.active_preset) end
	g_tempMin = tonumber (msg.min_f) or g_tempMin
	g_tempMax = tonumber (msg.max_f) or g_tempMax

	g_device.outlets = {}
	for i, v in ipairs (msg.outlets or {}) do
		table.insert (g_device.outlets, { position = i, active = (v == true) })
	end

	g_device.presets = {}
	for _, p in ipairs (msg.presets or {}) do
		local outl = {}
		for _, n in ipairs (p.outlets or {}) do
			table.insert (outl, { position = tonumber (n), active = true })
		end
		table.insert (g_device.presets, {
			position = tonumber (p.n),
			title = p.title or '',
			target_temperature = p.temp_f,
			outlets = outl,
		})
	end

	if (g_bridgeStatus ~= 'Connected' and not g_bridgeKeepError) then Bridge_SetStatus ('Connected') end
	g_bridgeKeepError = false
	NotifyOnline (OnlineNow ())
	SyncProxiesFromState ()
end

function Bridge_Send (tCmd)
	local client = g_bridgeClient
	if (not g_bridgeLinked or client == nil) then
		LOG ('Bridge not connected; command dropped: ' .. tostring (tCmd.cmd))
		return false
	end
	local okJ, s = pcall (function () return C4:JsonEncode (tCmd) end)
	if (not okJ or s == nil) then
		LOG ('Bridge: could not encode command ' .. tostring (tCmd.cmd) .. ': ' .. tostring (s))
		return false
	end
	LOG ('Bridge cmd sent: ' .. tostring (tCmd.cmd) .. ' ' .. s)
	local okW, res, werr = pcall (function ()
		local r, e = client:Write (s .. '\n')
		return r, e
	end)
	if (not okW) then
		LOG ('Bridge write FAILED for ' .. tostring (tCmd.cmd) .. ': ' .. tostring (res))
		return false
	end
	if (res == false) then
		LOG ('Bridge write FAILED for ' .. tostring (tCmd.cmd) .. ': ' .. tostring (werr or 'TCP client refused the data'))
		return false
	end
	LOG ('Bridge write OK for ' .. tostring (tCmd.cmd) .. ' (' .. tostring (#s + 1) .. ' bytes)')
	if (tCmd.cmd ~= 'get_state') then g_bridgeCmdOpen = true end
	return true
end

-- Explicit user actions only. The optimistic mode is corrected by the next
-- state line from the bridge.
function Bridge_Power (wantOn)
	if (Bridge_Send ({ cmd = (wantOn and 'on' or 'off') })) then
		if (wantOn) then Bridge_StartPending () else Bridge_StartDone () end
		g_device = g_device or {}
		g_device.mode = wantOn and 'adjusting' or 'off'
		SyncProxiesFromState ()
	end
end

function Bridge_SetTemperature (tempF)
	if (not IsRunning ()) then
		LOG ('Setpoint change ignored: shower is not running')
		return
	end
	Bridge_Send ({ cmd = 'set_temp', f = math.floor (ClampTemp (tempF) + 0.5) })
end

function Bridge_Outlet (position, active)
	Bridge_Send ({ cmd = 'outlet', n = position, on = (active == true) })
end

function Bridge_Preset (position)
	if (Bridge_Send ({ cmd = 'preset', n = position })) then
		Bridge_StartPending ()
		g_device = g_device or {}
		g_device.mode = 'adjusting'
		SyncProxiesFromState ()
	end
end

OPC = OPC or {}
OPC ['Transport'] = function (value)
	g_transport = value or g_transport
	RestartEverything ()
end
OPC ['Bridge_Host'] = function (value)
	g_bridgeHost = value or ''
	RestartEverything ()
end
OPC ['Bridge_Port'] = function (value)
	g_bridgePort = tonumber (value) or g_bridgePort
	RestartEverything ()
end

-- ===================== Driver commands / Composer actions ============================
EC = EC or {}

EC ['Shower_On'] = function () Action_ShowerOn () end
EC ['ACTION_SHOWER_ON'] = function () Action_ShowerOn () end

EC ['Shower_Off'] = function () Action_ShowerOff () end
EC ['ACTION_SHOWER_OFF'] = function () Action_ShowerOff () end

EC ['Set_Temperature'] = function (tParams)
	local temp = ClampTemp (tParams ['Temperature'])
	local mode = g_device.mode or 'off'
	if (mode == 'off') then
		Action_ShowerOn ()
		g_deferredTemp = temp
		SetTimer ('MoenDeferredSetTemp', 800, OnDeferredSetTemp)
	elseif (mode == 'paused-by-preset') then
		Action_Resume ()
		g_deferredTemp = temp
		SetTimer ('MoenDeferredSetTemp', 800, OnDeferredSetTemp)
	else
		Action_SetTemperature (temp)
	end
end

EC ['Set_Outlet'] = function (tParams)
	local position = tonumber (tParams ['Outlet'])
	local wantOn = (tostring (tParams ['State']) == 'ON')
	if (position == nil) then
		LOG ('Set Outlet command received with no/invalid Outlet param')
		return
	end
	local mode = g_device.mode or 'off'
	if (wantOn and (mode == 'off' or mode == 'paused-by-preset')) then
		Action_ShowerOn ()
		g_pendingOutletPos = position
		g_pendingOutletState = wantOn
		SetTimer ('MoenDeferredSetOutlet', 800, OnDeferredSetOutlet)
	else
		Action_SetOutlet (position, wantOn)
	end
end

EC ['Activate_Preset'] = function (tParams)
	local posStr = tParams ['Position'] or '1'
	Action_ActivatePreset (tonumber (posStr) or 1)
end

EC ['ACTION_PRESET_1'] = function () Action_ActivatePreset (1) end
EC ['ACTION_PRESET_2'] = function () Action_ActivatePreset (2) end
EC ['ACTION_PRESET_3'] = function () Action_ActivatePreset (3) end
EC ['ACTION_PRESET_4'] = function () Action_ActivatePreset (4) end

EC ['Resume_Paused_Shower'] = function () Action_Resume () end
EC ['ACTION_RESUME'] = function () Action_Resume () end

EC ['Refresh_Status'] = function () PollDeviceDetails () end
EC ['ACTION_REFRESH_STATUS'] = function () PollDeviceDetails () end


-- ===================== Keypad keys (v301) ============================
-- Keypad buttons bind straight to these connections in Composer (no
-- programming). Same proven pattern as the AnacommSystems fanspeed and
-- keypadsecurity drivers:
--   tap  = DO_PUSH then DO_CLICK (some keypads also send DO_RELEASE - one
--          physical press must count once)
--   hold = DO_PUSH, hold timer fires while the key is still down, then
--          DO_RELEASE (ignored)
--   LED  = BUTTON_COLORS {ON_COLOR, OFF_COLOR} (NOTIFY) + MATCH_LED_STATE
--          with STATE "True"/"False" as WORDS ("1"/"0" is silently ignored).
--          Updates are paced 75 ms apart and only sent when they change.
-- Bindings 901-904 = Preset Key 1-4, 905 = Shower Key.
--
-- SAFETY (keypads are usually outside the shower):
--   * a key only ever starts water from an explicit tap
--   * "Keypad Pause When Ready" sends the preset with ready_pauses_water,
--     so remote starts stop at temperature and wait
--   * a preset key does nothing while a DIFFERENT preset is running unless
--     "If Another Preset Is Running" says otherwise - nobody standing in the
--     shower gets their temperature changed by a stray tap elsewhere
--   * hold on any key always stops the shower
PRESET_KEY_FIRST = 901
PRESET_KEY_LAST  = 904
SHOWER_KEY       = 905
OPTIMISTIC_SECONDS = 15

g_key = { held = {}, armed = {}, lastLed = {} }
g_keyOptimistic = nil   -- { preset = n|nil, running = bool, at = os.time() }
g_ledQueue = {}

local function propYes (name, default)
	local v = Properties [name]
	if (v == nil or v == '') then return default end
	return (v == 'Yes')
end

local function holdMs ()
	local ms = tonumber (Properties ['Key Hold Time (ms)']) or 1000
	if (ms < 300) then ms = 300 end
	return ms
end

local function colorHex (name, fallback)
	local r, g, b = tostring (Properties [name] or fallback):match ('(%d+)%s*,%s*(%d+)%s*,%s*(%d+)')
	if (r == nil) then r, g, b = fallback:match ('(%d+),(%d+),(%d+)') end
	local function c (x) x = math.max (0, math.min (255, tonumber (x) or 0)); return string.format ('%02x', x) end
	return c (r) .. c (g) .. c (b)
end

function KeyPresetPosition (binding)
	local n = binding - PRESET_KEY_FIRST + 1
	return tonumber (Properties ['Preset Key ' .. n .. ' Preset']) or n
end

-- Live state, overlaid for a few seconds by what a key just asked for, so
-- the LED answers the press immediately instead of after the next poll.
function KeyViewState ()
	local mode = g_device.mode or 'unknown'
	local running = IsRunning ()
	local paused = (mode == 'paused-by-preset')
	local active = tonumber (g_device.active_preset)
	local o = g_keyOptimistic
	if (o ~= nil) then
		local agrees = (o.running and (running or paused) and (o.preset == nil or o.preset == active))
			or ((not o.running) and mode == 'off')
		if (agrees or os.time () - o.at > OPTIMISTIC_SECONDS) then
			g_keyOptimistic = nil
		else
			return { mode = o.running and 'adjusting' or 'off', on = o.running, preset = o.preset or active }
		end
	end
	return { mode = mode, on = (running or paused), preset = active }
end

local function stageColor (view)
	if (view.mode == 'ready' or view.mode == 'paused-by-preset') then
		return colorHex ('Ready Color', '0,255,0')
	end
	return colorHex ('Warming Color', '255,140,0')
end

function KeyLedFor (binding, view)
	local lit = false
	if (binding == SHOWER_KEY) then
		lit = view.on
	else
		lit = view.on and view.preset == KeyPresetPosition (binding)
	end
	return {
		on = lit and stageColor (view) or colorHex ('Ready Color', '0,255,0'),
		off = colorHex ('Idle Color', '0,0,0'),
		state = lit and 'True' or 'False',
	}
end

local function flushLedQueue ()
	local item = table.remove (g_ledQueue, 1)
	if (item == nil) then return end
	C4:SendToProxy (item.binding, 'BUTTON_COLORS',
		{ ON_COLOR = { COLOR_STR = item.led.on }, OFF_COLOR = { COLOR_STR = item.led.off } }, 'NOTIFY')
	C4:SendToProxy (item.binding, 'MATCH_LED_STATE', { STATE = item.led.state })
	if (#g_ledQueue > 0) then
		SetTimer ('MoenKeyLedPace', 75, flushLedQueue)
	end
end

function UpdateKeyLeds (force, onlyBinding)
	local view = KeyViewState ()
	for b = PRESET_KEY_FIRST, SHOWER_KEY do
		if (onlyBinding == nil or onlyBinding == b) then
			local led = KeyLedFor (b, view)
			local sig = led.on .. '/' .. led.off .. '/' .. led.state
			if (force or g_key.lastLed [b] ~= sig) then
				g_key.lastLed [b] = sig
				for i = #g_ledQueue, 1, -1 do
					if (g_ledQueue [i].binding == b) then table.remove (g_ledQueue, i) end
				end
				table.insert (g_ledQueue, { binding = b, led = led })
			end
		end
	end
	if (#g_ledQueue > 0 and Timer ['MoenKeyLedPace'] == nil) then
		flushLedQueue ()
	end
end

-- ---- what a tap / hold does ----
function KeyStop (why)
	LOG ('Key: stop shower (' .. why .. ')')
	g_keyOptimistic = { running = false, at = os.time () }
	Action_ShowerOff ()
end

function KeyStartPreset (position)
	if (not ControlsAvailable ()) then
		LOG ('Key ignored: ' .. (IsBridge () and 'bridge not connected or shower not reachable' or 'not connected to Moen'))
		return
	end
	local found = false
	for _, p in ipairs (g_device.presets or {}) do
		if (tonumber (p.position) == position) then found = true end
	end
	if (not found) then
		LOG ('Key ignored: Moen has no preset in position ' .. tostring (position))
		return
	end
	LOG ('Key: start preset ' .. position)
	g_keyOptimistic = { running = true, preset = position, at = os.time () }
	Action_ActivatePreset (position, propYes ('Keypad Pause When Ready', true))
end

function KeyTap (binding)
	local view = KeyViewState ()
	local mode = g_device.mode or 'unknown'

	if (binding == SHOWER_KEY) then
		if (mode == 'paused-by-preset') then
			LOG ('Shower key: resume')
			g_keyOptimistic = { running = true, preset = view.preset, at = os.time () }
			Action_Resume ()
		elseif (view.on) then
			KeyStop ('Shower key tap while running')
		else
			-- The bridge reports preset 0 while the water is off.
			local last = tonumber (g_device.active_preset) or 0
			if (last == 0) then last = (IsBridge () and g_bridgeLastPreset) or tonumber (Properties ['Preset Key 1 Preset']) or 1 end
			KeyStartPreset (last)
		end
	else
		local mine = KeyPresetPosition (binding)
		if (not view.on) then
			KeyStartPreset (mine)
		elseif (view.preset == mine) then
			if (mode == 'paused-by-preset') then
				LOG ('Preset key: resume preset ' .. mine)
				g_keyOptimistic = { running = true, preset = mine, at = os.time () }
				Action_Resume ()
			else
				KeyStop ('tap on the running preset')
			end
		elseif (Properties ['If Another Preset Is Running'] == 'Switch to this preset') then
			KeyStartPreset (mine)
		else
			LOG ('Preset key ' .. mine .. ' ignored: preset ' .. tostring (view.preset) .. ' is running')
			UpdateKeyLeds (true, binding)
		end
	end
	PublishUI ()
	UpdateKeyLeds ()
end

function KeyHold (binding)
	local view = KeyViewState ()
	if (view.on or (g_device.mode or 'off') ~= 'off') then
		KeyStop ('hold')
	else
		LOG ('Key hold ignored: shower already off')
	end
	PublishUI ()
	UpdateKeyLeds ()
end

-- ---- raw keypad traffic ----
local function onPush (b)
	g_key.held [b] = false
	g_key.armed [b] = true
	SetTimer ('MoenKeyHold' .. b, holdMs (), function ()
		if (g_key.armed [b]) then
			g_key.held [b] = true
			KeyHold (b)
		end
	end)
end

local function onUp (b, cmd)
	CancelTimer ('MoenKeyHold' .. b)
	local wasArmed, wasHeld = g_key.armed [b], g_key.held [b]
	g_key.armed [b] = nil
	g_key.held [b] = nil
	if (not wasArmed) then return end   -- second up-message of one press, or stray release
	if (wasHeld) then return end        -- hold already handled while the key was down
	KeyTap (b)
end

for b = PRESET_KEY_FIRST, SHOWER_KEY do
	RFP [b] = function (idBinding, strCommand, tParams)
		local cmd = string.upper (tostring (strCommand or ''))
		if (cmd == 'DO_PUSH') then onPush (idBinding)
		elseif (cmd == 'DO_CLICK' or cmd == 'DO_RELEASE') then onUp (idBinding, cmd)
		elseif (cmd == 'REQUEST_BUTTON_COLORS') then UpdateKeyLeds (true, idBinding)
		else LOG ('Key ' .. idBinding .. ' unhandled: ' .. cmd) end
	end
	OBC = OBC or {}
	OBC [b] = function (idBinding, strClass, bIsBound)
		g_key.lastLed [idBinding] = nil
		if (bIsBound) then UpdateKeyLeds (true, idBinding) end
	end
end

OPC ['Idle_Color']    = function () UpdateKeyLeds (true) end
OPC ['Warming_Color'] = function () UpdateKeyLeds (true) end
OPC ['Ready_Color']   = function () UpdateKeyLeds (true) end
for n = 1, 4 do
	OPC ['Preset_Key_' .. n .. '_Preset'] = function () UpdateKeyLeds (true) end
end

EC ['ACTION_REPAINT_KEYS'] = function () UpdateKeyLeds (true) end

-- ===================== Web view commands (page -> driver) ============================
-- All parameter-free; any value is carried in the command name. Each one
-- republishes UI_STATE straight away so the page's "Sending..." clears even
-- if Moen's state hasn't changed yet; the post-command poll follows.
EC ['UI_REFRESH'] = function ()
	PublishUI (true)
	if (IsBridge () or g_cloudAuthenticated) then PollDeviceDetails () end
end
EC ['UI_SHOWER_ON']  = function () Action_ShowerOn ();  PublishUI () end
EC ['UI_SHOWER_OFF'] = function () Action_ShowerOff (); PublishUI () end
EC ['UI_RESUME']     = function () Action_Resume ();    PublishUI () end

for i = 0, 16 do
	EC ['UI_PRESET_' .. i] = function () Action_ActivatePreset (i); PublishUI () end
	EC ['UI_OUTLET_' .. i .. '_ON']  = function () EC ['Set_Outlet'] ({ Outlet = tostring (i), State = 'ON' });  PublishUI () end
	EC ['UI_OUTLET_' .. i .. '_OFF'] = function () EC ['Set_Outlet'] ({ Outlet = tostring (i), State = 'OFF' }); PublishUI () end
end

-- Temperature from the page only applies while the water is running; the
-- page also greys the stepper out when it isn't. It never starts water.
for t = 40, 130 do
	EC ['UI_TEMP_SET_' .. t] = function ()
		if (IsRunning ()) then
			Action_SetTemperature (ClampTemp (t))
		else
			LOG ('Ignored page temperature ' .. t .. ' - shower not running')
		end
		PublishUI ()
	end
end

-- The page announces its build when it opens. Navigator caches pages, so a
-- mismatch means the tablet is showing an old page.
for b = 1, 99 do
	EC ['UI_HELLO_' .. b] = function ()
		if (tostring (b) == PAGE_BUILD) then
			C4:UpdateProperty ('Web Page Status', 'Page build ' .. b .. ' OK')
			LOG ('Web page opened, build ' .. b)
		else
			C4:UpdateProperty ('Web Page Status', 'PAGE IS STALE: page ' .. b .. ', driver expects ' .. PAGE_BUILD)
			print ('[MoenShowerSA] PAGE IS STALE: page build ' .. b .. ', driver expects ' .. PAGE_BUILD)
		end
		PublishUI (true)
	end
end

-- v304: every UI_* command is logged on arrival. In Local Bridge mode a
-- command is refused (and logged with the reason) while the bridge link or
-- the shower is not up, instead of being dropped silently. UI_HELLO,
-- UI_REFRESH and the state publish are never gated.
for name, fn in pairs (EC) do
	if (string.sub (name, 1, 3) == 'UI_' and type (fn) == 'function'
		and name ~= 'UI_REFRESH' and string.sub (name, 1, 8) ~= 'UI_HELLO') then
		EC [name] = function (tParams)
			LOG ('UI cmd ' .. name)
			if (IsBridge () and not ControlsAvailable ()) then
				LOG ('UI cmd ' .. name .. ' ignored: bridge linked=' .. tostring (g_bridgeLinked) ..
					' shower_connected=' .. tostring (g_device.shower_connected))
				PublishUI ()
				return
			end
			return fn (tParams)
		end
	elseif (string.sub (name, 1, 3) == 'UI_' and type (fn) == 'function') then
		EC [name] = function (tParams)
			LOG ('UI cmd ' .. name)
			return fn (tParams)
		end
	end
end

EC ['ACTION_PRINT_DEBUG'] = function ()
	print ('=== Moen Smart Shower Standalone Driver Debug (v' .. DRIVER_VERSION .. ') ===')
	print ('cloud_authenticated=' .. tostring (g_cloudAuthenticated) ..
		' ws_subscribed=' .. tostring (g_wsSubscribed) ..
		' last_error=' .. tostring (g_lastError))
	print ('serial=' .. tostring (g_serial) .. ' channel=' .. tostring (g_channelName))
	print ('mode=' .. tostring (g_device.mode) ..
		' current_temp=' .. tostring (g_device.current_temperature) ..
		' target_temp=' .. tostring (g_device.target_temperature) ..
		' active_preset=' .. tostring (g_device.active_preset))
	local outlets = g_device.outlets or {}
	for _, o in ipairs (outlets) do
		print ('outlet position=' .. tostring (o.position) .. ' active=' .. tostring (o.active) ..
			' name=' .. tostring (OutletDisplayName (o)))
	end
	local presets = g_device.presets or {}
	for _, p in ipairs (presets) do
		print ('preset position=' .. tostring (p.position) .. ' title=' .. tostring (p.title))
	end
	print ('pending sends queued=' .. tostring (#g_pendingSends))
	print ('page=' .. PAGE_FILE .. ' build=' .. PAGE_BUILD .. ' ui_seq=' .. tostring (g_uiSeq) ..
		' poll=' .. tostring (g_activePollInterval) .. 's')
end
