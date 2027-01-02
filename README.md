# Control4-Drivers

[![tests and images](https://github.com/nightcinder/Control4-Drivers/actions/workflows/publish-images.yml/badge.svg?branch=main&event=push)](https://github.com/nightcinder/Control4-Drivers/actions/workflows/publish-images.yml)
[![security](https://github.com/nightcinder/Control4-Drivers/actions/workflows/security.yml/badge.svg)](https://github.com/nightcinder/Control4-Drivers/actions/workflows/security.yml)

This repository holds custom drivers for Control4. Each driver is Lua source (`.lua`) plus a Composer definition (`.xml`) in its own folder under `drivers/`. Icons, where a driver has them, are in that folder's `www/` directory. Ready-to-import `.c4z` packages are committed in `c4z/`. Rebuild them with `tools/build_c4z.py` (see [Building](#building)).

The drivers are not affiliated with Control4 or the device manufacturers. All drivers are free to use. None need a paid driver or a cloud subscription from a third party.

## Drivers

Versions are the XML `<version>` (the number Composer compares), with the Lua `DRIVER_VERSION` in parentheses when it differs. "Untested" means the file header says the driver has not run against real hardware or a real Director.

| Folder | Driver | Version | Package (`c4z/`) | Notes |
|---|---|---|---|---|
| `daylight-lighting-scheduler` | Daylight Lighting Scheduler | 88 (1.17.15) | `daylight_lighting_scheduler.c4z` | Sun-based light and curtain scheduling |
| `lifx-lan` | LIFX LAN Light | 15 (1.1.4) | `lifx_lan.c4z` | Local UDP, no cloud |
| `haiku-senseme-fan` | Haiku Fan (parent) | 407 | `Haiku_SenseME_Fan.c4z` | Fan only |
| `haiku-senseme-light` | Haiku Fan Light (child) | 407 (406) | `Haiku_SenseME_Light.c4z` | Optional, one per fan with a light kit |
| `intellifire` | IntelliFire Fireplace | 224 | `IntelliFire_driver.c4z` | Web view tile, untested items noted below |
| `moen-smart-shower` | Moen Smart Shower, standalone (cloud) | 210 | `Moen_Smart_Shower_Standalone_driver_v200.c4z` | Depends on Moen's cloud service |
| `moenshower` | Moen Smart Shower, web view (local bridge) | 317 | `moenshower.c4z` | Uses `tools/moen-bridge` over HomeKit |
| `yale-assure-lock-2` | Yale Assure Lock 2 (Wi-Fi Smart Module) | 123 | `Yale_AssureLock2.c4z` | |
| `switchbot-cloud` | SwitchBot Cloud (parent) | 10 (2.1.4) | `switchbot-cloud.c4z` | Token, API, polling, optional child auto-create |
| `switchbot-curtain` | SwitchBot Curtain (child) | 23 (2.1.8) | `switchbot-curtain.c4z` | One per window |
| `roborock` | Roborock Vacuum | 27 (0.7.5) | `roborock.c4z` | Uses `tools/roborock-bridge`, untested |
| `smarthq-bridge` | SmartHQ Hub (parent) | 20 (0.3.10) | `smarthq-bridge.c4z` | Uses `tools/smarthq-bridge`, untested |
| `smarthq-appliance` | SmartHQ Appliance (child) | 7 (0.3.5) | `smarthq-appliance.c4z` | Oven, fridge, dishwasher and more, untested |
| `smarthq-hood-light` | SmartHQ Hood Light (child) | 10 (0.3.7) | `smarthq-hood-light.c4z` | Light proxy, untested |
| `jellyfin` | Media Server Now Playing (Jellyfin and Plex) | 8 (0.3.3) | `jellyfin.c4z` | Untested, Plex backend unverified |
| `media-remote-bridge-untested` | Media Remote Bridge | 11 (0.4.4) | `MediaRemoteBridge.c4z` | For the phone and watch remote app, untested |
| `shield-tv-bridge` | NVIDIA Shield TV | 37 (1.5.9) | `shield-tv-bridge.c4z` | Keys, app slots and now playing through `tools/shield-bridge` |
| `unifi-controller` | UniFi PDU Controls (parent) | 38 (1.0.29) | `UniFi_PDU_Controls.c4z` | PDU Pro and Plug outlets, untested. Renamed from `UniFi_Controller.c4z`, so Composer treats it as a new driver: delete the old one and re-add |
| `unifi-outlet` | UniFi Outlet (child relay) | 16 (1.0.11) | `UniFi_Outlet.c4z` | One per outlet, untested |
| `room-light-helper` | Room Light Helper | 15 (1.4.1) | `room-light-helper.c4z` | One per room, lux-based light control |
| `litter-robot` | Litter-Robot 4 (LAN bridge) | 11 (1.0.8) | `litter-robot.c4z` | Cat visit counter, untested; uses `tools/litter-bridge` |
| `dls-actuator` | DLS Actuator | 8 (0.4.2) | `dls-actuator.c4z` | Actuator driver for DLS 2 (`tools/dls-brain`) |

### Daylight Lighting Scheduler

Drives Lutron lights (brightness only) and LIFX lights (brightness and color temperature) from sun position, optional cloud cover (Open-Meteo, no key) and a time-of-day curve. Each room lists its lights in the `Rooms JSON` property. The driver controls only the lights in that list.

- Per room: on and off times (clock or `sunset-15` style), daylight-triggered on, fade-off length, window facing and strength. Also keypad scenes, optional sunrise wake-up, an "away" lamp, and an optional `curtains` list
- Per light: `scale` (Lutron lights only), `max_level` (this light's own cap, which overrides the room `max_level` when set), and its own windows
- Manual changes hold per light, not per room. Changing one lamp does not delay the scheduled off of the others. Keypad scene holds stay at room level
- The frozen deployed copy of `dls-presence` pushes presence (Home or Away) over TCP. Arriving home or going away releases manual holds. The `tools/dls-presence` code in this repository serves DLS 2 only
- Optional curtain automation (property `Curtain Automation`, off by default) sends open, close and set-position to SwitchBot Curtain blind proxies
- Set `Latitude` and `Longitude` after adding the driver. They are blank by default
- Occupancy and lux fields (`occ`, `lux`) exist in the room JSON but are untested against real sensors
- Edit the Rooms JSON with `tools/rooms-json-editor`. See `drivers/daylight-lighting-scheduler/PRESENCE_NOTES.md` and `CURTAIN_NOTES.md`

### LIFX LAN Light

Local LIFX control over the LAN protocol (UDP 56700), with no cloud login. Discovery, on/off, brightness, HSV color and Kelvin color temperature go through the Light V2 proxy. The driver detects each bulb's model from the LIFX product registry. White-only bulbs (Mini Day & Dusk) hide the color tab and get the right temperature range. Near-white color targets are treated as color temperature, which stops bulbs turning pink when a scheduler sends white.

Since 1.1.3 the driver publishes bulb state as Director variables on its own item. Each variable is written only when the value changes, and only from the bulb's own replies, never from a command. The variables are `Power` (1 or 0), `Level` (0-100, 0 when off), `ColorTemp` (Kelvin), `ColorMode` (white or color) and `Online` (1, or 0 after 3 unanswered polls). Since 1.1.4 the light in Navigator shows a new level or colour when the bulb acknowledges the command, and goes offline after 3 unanswered polls. Untested on a real Director.

### Haiku Fan and Haiku Fan Light

Controls Big Ass Fans Haiku fans (firmware 3.0 and later, and i6-series fans) over the local "i6" protocol. The protocol is plain TCP to port 31415, with Protocol Buffers inside SLIP framing. It replaced the old plaintext UDP SenseME protocol, which new firmware no longer speaks.

- Haiku Fan (parent) exposes a `FAN` proxy and syncs changes made in the Big Ass Fans app
- Haiku Fan Light (child) is optional, one per fan with a light kit, and exposes a `LIGHT_V2` proxy. A driver cannot add or remove proxies at runtime, so the light is a separate driver instead of a toggle
- The old combined and no-light packages are retired

Since 406 both drivers publish state as Director variables on their own items, each written only when the value changes. Fan: `Power` (1 or 0), `FanMode` (off, on, auto), `FanSpeed` (running step 0-7, 0 when off), `Direction` (forward, reverse), `Whoosh` (1 or 0) and `Online` (TCP link to the fan, 1 or 0). Light: `LightState` (on, off), `LightLevel` (0-100, 0 when off) and `Online`. Untested on a real Director.

### IntelliFire Wi-Fi Fireplace

Controls IntelliFire Wi-Fi fireplace modules (IFT-WFM) over the local HTTP/JSON API. The driver has three states (off, pilot, flame) and variable flame height.

- The Navigator tile is a web view button. Its icon follows the flame height, pilot state or on state. It replaces the earlier thermostat and light proxy approaches
- The page shows Lighting until the fireplace confirms the flame, lets a flame level be picked before lighting, and has an off timer (30 min to 3 hr). The timer command (`time_remaining`) comes from `intellifire4py` and is untested on hardware
- Since 221 an Off that the fireplace did not take is sent again until a poll shows the fire is off, a newer power command arrives, or 3 minutes have passed. Then the driver gives up on that Off; what it shows and which event fires is described under 224. A lost On is repeated only within 10 seconds, and only when the fireplace certainly did not take it. Untested on hardware
- Since 222 a poll can no longer end an Off before it was sent, and an Off that includes the pilot counts as done only when the pilot is out too. If the pilot is still lit after 3 more tries, the driver stops and shows Pilot. Untested on hardware
- Since 224 giving up on an Off after those 3 minutes shows Off only if a poll proved the flame is out. Otherwise the page and the variables show On, also when no poll has succeeded since the driver started, and "Fireplace Turned On" fires, so it can follow a "Fireplace Turned Off" that did not work. The next good poll corrects it: if the fire is out, "Fireplace Turned Off" fires. Untested on hardware
- Requests go through `C4:url()` instead of a raw socket. The module handles only one connection and answers `/poll` slowly (about 5 s)
- Known open risk: the `/post` command-signing scheme (`SHA256(challenge + api_key + payload)`) comes from community reverse-engineering (`intellifire4py` and related integrations), not vendor documentation
- The commits for releases 205 to 211 mark their changes as untested. Later releases are not confirmed in Composer
- See `drivers/intellifire/IntelliFire_Cowork_Test_Plan.md` for the test sequence, the prerequisites (fireplace IP, API user ID and key from the IntelliFire cloud account) and what is confirmed versus assumed

### Moen Smart Shower (two drivers)

- Standalone (`moen-smart-shower`) talks to Moen's cloud service directly and needs no bridge. It can stop working when Moen's service limits are exceeded. It needs Control4's `drivers-common-public` library at build time (see below)
- Web view (`moenshower`) shows a Navigator tile with a web view page and talks to the shower locally through `tools/moen-bridge`. The bridge is a small Python service. It pairs with the shower over HomeKit (aiohomekit) and serves a TCP JSON-lines protocol (default port 8765). Presets are Hot and Comfortable. Back up the bridge HomeKit pairing file and never commit it

### Yale Assure Lock 2

Driver for the Yale Assure Lock 2 with the Wi-Fi smart module.

Since version 120 the driver publishes state as Director variables on its own item, each written only when the value changes: `LockStatus` (locked, unlocked, jammed, unknown), `DoorStatus` (open, closed, disabled, unknown), `BatteryLevel` (percent), `BatteryStatus` (normal, warning, critical), `LastActionDescription` (who or what moved the bolt, from the Yale activity feed, for example "Unlocked by keypad PIN (name)") and `Online` (1 or 0). On each real lock change the driver reads the activity feed once, with up to two retries. Untested on a real Director.

Since version 122, two failed reads of the lock in a row (HTTP 401, 403, 5xx or no answer) set `Online` to 0, and five unanswered or failed reads in a row show the lock as unknown. Since version 123, other failed lock reads (such as HTTP 404, 429 or a 2xx reply with an unreadable body) count the same way; one stray failure does not, and the battery-only read still does not count. The battery is read every 6 hours from the cloud record, without waking the lock.

### SwitchBot Cloud (parent) and SwitchBot Curtain (child)

Two drivers. SwitchBot Cloud holds the API Token and Secret. It signs and sends every request to the SwitchBot cloud API v1.1, and it polls status for all curtains. A SwitchBot Hub is required because there is no local API. One SwitchBot Curtain per window binds to the parent and exposes a `blind` proxy plus `Open`, `Close` and `Set Position` programming commands, so the lighting scheduler can drive it. Version 2.0.0 replaced the earlier standalone driver (last standalone version 1.0.11).

Setup:

- Get the token and secret in the SwitchBot app: Profile, Preferences, About, tap the app version 10 times, then Developer Options. Add one SwitchBot Cloud driver and paste them into `Token` and `Secret`. One token covers every hub and floor
- Run `Discover Devices` on the parent to list device IDs. Paired motors are tagged `master of pair` or `paired`
- Add a SwitchBot Curtain per window and bind its `SwitchBot Cloud` connection to the parent in Connections. This is a one-time manual step. `Device` is then a drop-down of the discovered curtains by name. For curtains paired in the SwitchBot app, pick the master alone. Or set `Auto Create Children` to On, or run `Create Missing Children` on the parent. That auto-creates and binds any missing curtains (`C4:AddDevice` + `C4:Bind` + `SB_CONFIGURE`). It skips paired followers and already-registered children. Untested in Composer
- `Second Device` is only for two unpaired motors on one window. Every command goes to both. Status is combined: moving if either moves, position averaged, lowest battery
- `Invert Level` (per child) defaults to off (SwitchBot position 100 means open). Set it to True if a curtain reports 0 as open. It depends on how each motor was calibrated in the SwitchBot app
- The parent polls every 300 s by default. After a command the child shows the expected level at once. It sends only the last of rapid presses (0.8 s debounce), and it asks the parent for status every few seconds until the curtain stops. It ignores SwitchBot's stale just-after-command status. A poll updates the blind proxy and logs the `STOPPED` line only when the level differs from the last one sent. The first status after load or re-register is always sent (2.1.7). The account limit is 10,000 API calls per day
- Parent and child talk with `C4:SendToDevice`. The child sends `SB_REGISTER`, `SB_COMMAND` and `SB_POLL` to the parent. The parent sends `SB_STATUS`, `SB_PARENT_STATUS`, `SB_HELLO`, `SB_DEVICES` and `SB_CONFIGURE` back. The connection class `SWITCHBOT_CLOUD` links them
- Navigator icons are original generic curtain artwork drawn by `tools/switchbot-curtain/make_icons.py` into `www/icons/`. The `controller://driver/switchbot-curtain/...` path assumes the package is named `switchbot-curtain.c4z`
- Offline signing test: `lua5.1 tools/switchbot-curtain/test_signing.lua drivers/switchbot-cloud/SwitchBot_Cloud_driver.lua` (SHA-256, HMAC-SHA256, Base64 and signature checks, no network)
- Still unknown: the proxy notification names for opening and closing motion, so Navigator jumps to the expected level on a press instead of showing movement. Token and Secret use `<type>STRING</type>` with `<password>true</password>` to mask input in Composer (untested in live Composer)

### Roborock Vacuum

Talks to the Roborock LAN HTTP bridge in `tools/roborock-bridge` (default port 8788). Start, stop, pause, dock and room clean, plus a Navigator web view with state-based tile icons. It fires Room Entered and Room Left events for the room the vacuum is in, which can drive lighting programs. Untested against a real vacuum. See `docs/roborock.md`.

### SmartHQ (GE Cafe appliances)

A parent and child set that reads GE SmartHQ appliances through the LAN HTTP bridge in `tools/smarthq-bridge` (default port 8789):

- SmartHQ Hub (parent) polls the bridge for every appliance and sends the one write the bridge supports, the vent hood light
- SmartHQ Appliance (child) shows one appliance (oven, beverage center, dishwasher, refrigerator, washer or dryer) as read-only state, variables and events
- SmartHQ Hood Light (child) is a `light_v2` proxy (off, dim, high) so the hood light can sit in a room for lighting automation

Bind each child's `SmartHQ Bridge` connection to the parent in Connections. All are untested on real Composer, and some dishwasher field names are unconfirmed. See `docs/smarthq.md`.

### Media Server Now Playing (Jellyfin and Plex)

One driver for Jellyfin or Plex, or both, each on its own poll timer. It finds the active playback session, publishes now-playing data as driver variables and events, and sends transport commands back to the server. Untested on a real Director, and the Plex side is entirely unverified. See `docs/jellyfin.md`. The package is `c4z/jellyfin.c4z`. `c4z/media_server.c4z` is the stale v5 package from the old name and is not the current build.

### Media Remote Bridge

Exposes a small HTTP/JSON API on the controller. The API sends room-level media commands to the Upstairs or Downstairs room, and it accepts now-playing reports pushed by a Shield poller. It is the Control4 end of the phone and watch remote app (separate repo, `nightcinder/c4-media-remote`). Untested. See its own README.

### Shield TV Bridge

Controls an NVIDIA Shield TV through the HTTP/JSON bridge in `tools/shield-bridge`. The driver presents three proxies:

- A `media_service` primary proxy (5001) for remote keys, power, HDMI output and a Navigator Now Playing screen
- An `avswitch` proxy (5002) with 25 mini app slots (3051-3075). The `App N Package` properties are fallbacks, used only when no mini app is bound to the slot
- A `uibutton` proxy (5003) named "Shield Remote" that opens the phone remote web page `www/remote5.html`

The bridge sends keys, sleep and wake over the Android TV Remote v2 protocol. It launches apps, reads the foreground app and reads now playing over ADB. See `tools/shield-bridge/README.md` for bridge setup and pairing.

The driver sends Bridge Token to whatever Bridge URL says. Over `http://` anyone on the path can read it. With an `https://` URL the driver checks the certificate; this needs a TLS route to the whole bridge API. After that, set Require HTTPS to On (default Off), so the token is never sent over `http://`. Untested on hardware.

### UniFi PDU Controls (parent) and UniFi Outlet (child)

Exposes UniFi power outlets (USP PDU Pro, USP Plug) to Control4 as on/off relays. Untested on hardware.

Setup: on the UniFi console, create a local admin account for Control4. A Viewer role cannot switch outlets. Add a UniFi PDU Controls driver, set Host, Username and Password, and leave Controller Type on Auto. Add one UniFi Outlet per outlet and bind its `UniFi Controller` connection to the parent. Then enter the Device ID and Outlet Index copied from the parent `Discovered Outlets` property. The web view page needs a Director reboot after a page-address change. Proxy changes need delete and re-add. The API paths and outlet fields are unverified. See `docs/unifi-outlet.md`.

Since 1.0.14 the parent publishes `Online` and one `Outlet_<mac>_<index>` variable per outlet (relay 1 or 0). The child (1.0.5) publishes `OutletState` (on, off, unknown). Each is written only when the value changes. See `docs/unifi-outlet.md`. Since 1.0.15 a failed login names the HTTP code of each attempt in Connection Status. Since 1.0.16 login keeps every cookie the console sets, not only TOKEN or unifises. It retries once through the Control4 cookie jar. It logs the header, cookie and body-key names of a 200 that yields no session (UniFi OS 6.1.7 case, cause not yet proven). Since 1.0.17 each login owns its 20 s watchdog. A finished login cancels it, so an older timer cannot fail the next login early with a false "Login timed out". Since 1.0.23 a reported `relay_state` of `false` in `outlet_table` or `outlet_overrides` no longer falls through to the next source, so an outlet reported off is shown off and an On command is written. Toggle inverts the state shown; for 60 s after the driver's own write to that outlet it inverts the setting instead, because the reported state may still lag. Since child 1.0.10 and parent 1.0.25 the outlet has a Power Cycle action owned by the parent: the child sends UO_POWER_CYCLE, the parent writes OFF then restores ON after Power Cycle Delay Seconds (default 10), retrying a failed restore or newer ON at 2, 5, 10 and 20 s (five attempts total) with progress and give-up shown in the parent Power Cycle Status property. A newer OFF (page, child OPEN, toggle OFF, unbind) cancels the cycle; a newer ON (page, child CLOSE, toggle ON, property-change restore) tries immediately and keeps retrying after transient failures. Once the OFF PUT is sent, an ambiguous result (timeout, transport error, 5xx) still runs the restore, while failures before the PUT or a definite 4xx refusal cancel. Pending cycles and Power Cycle Status are persisted with C4:PersistSetValue and resumed after a parent reload or Director restart; a recorded give-up is not reset to Idle, and child driver destroy no longer cancels a pending restore. Parent 1.0.26 cancels a pending cycle before a TOGGLE that resolves OFF sends its PUT, so a reload while that PUT is in flight does not restore the outlet ON; a reload before the toggle direction is known, or during an ON toggle, still restores ON. It also records whether the OFF was sent, so a cycle whose OFF never left the outlet is reported as not having happened instead of complete, and holds the five-attempt restore cap across reloads. Parent 1.0.27 makes a repeat Power Cycle inherit whether an earlier cycle sent OFF (or has a newer-ON retry pending), so reloading before the repeat's OFF is sent still restores ON, and an ambiguous repeat OFF still restores when the earlier cycle never sent OFF. Parent 1.0.28 starts the delay when the OFF write reports success or an ambiguous result, and keeps the five-attempt cap when a repeat fails. Power Cycle Status is shared across outlets, so a later cycle on another outlet overwrites an earlier message. Console-side changes are not detected and a console-side OFF during the delay is overridden by the restore ON. Since 1.0.29 every controller API request has its own 20 s deadline and request generation: a timed-out read or write fails or releases the write queue, and a late reply is ignored (including its session headers). A late HTTP callback or follow-up try from a timed-out, superseded or cancelled login is also ignored, and changing a login property cancels an in-flight login so the next poll logs in with the new settings. A `UO_COMMAND` with a missing, empty or unknown ACTION is logged and dropped instead of being treated as TOGGLE; only `ON`, `OFF`, `TOGGLE`, `CLOSE` and `OPEN` are accepted. Since 1.0.29 a timed-out API request also calls `C4:urlCancel(ticket)` (when the runtime provides it) before failing its callback, a connection property change cancels in-flight API requests with `settings changed` so their late replies cannot capture cookies or complete abandoned work, and it keeps login waiters for the new-settings poll to resolve; driver destroy still drops waiters. Since 1.0.29 a connection setting change bumps a settings generation before cancellation: a write or poll whose device refresh or 401/403 re-login started under the old settings fails with `settings changed` instead of sending a request built from the old data or path (and the poll does not publish `Connected` or `Online=1` from it), while a queued write that has not read devices yet may run under the new settings. The fresh login started by invalidated work is no longer cancelled immediately, and driver destroy cancels in-flight API transfers and timers and ignores late API replies. See `docs/unifi-outlet.md`.

### Room Light Helper

One instance per room. The helper turns one room light on and later off, based on requests from other drivers and programs.

- Programs call `Request On (Source)`, `Release (Source)`, `Release All` and `Set Lux (Lux)`. The helper keeps a set of active sources. The first request turns the room light on at a level chosen from lux: a darker room gets a brighter light. If the light was already on, the helper leaves it alone and never turns it off
- When the last source releases, the light goes off after `Off Delay (sec)`, but only if the helper turned it on. A new request cancels a pending off. The last source to release can use `Quick Off Delay (sec)` when its name is in `Quick-Release Sources`
- Each source auto-releases after `Source Timeout (min)`
- The room light is chosen by its device ID in the `Room Light ID` property. There is no binding. State survives a driver reload: active sources, the helper-on flag and the pending off time are saved with `PersistSetValue` and restored in `OnDriverLateInit`
- Not in v1: keypad holds, away mode and DLS integration

### Litter-Robot 4

Counts cat visits on a Whisker Litter-Robot 4. The driver polls a LAN HTTP bridge (the litter-bridge service) on port 8793. The bridge counts visits and reports status and drawer state. The bridge is in `tools/litter-bridge`.

The driver fires `Cat Visit Detected` when the visit count rises. It fires `Visit Threshold Reached` once when the count reaches `Visits Before Clean`, the box reports ready or a full drawer, and `Settle Minutes` have passed since the last visit. It then resets the count through the bridge. A failed reset is retried without firing the event again. The driver also fires `Drawer Full` and `Bridge Unreachable`. The second one also fires after 3 answers in a row in which the bridge reports a cloud failure. Untested on a real Director.

## Tools

- `tools/build_c4z.py`: packages driver folders into `.c4z` files and runs the pre-flight checks
- `tools/check_c4z.py`: pre-flight check for a driver folder. It checks Lua 5.1 syntax, sandbox APIs, handlers, command and event parameters, and that the committed `.c4z` matches the source
- `tools/check_public.py`: scans the repo for private data such as IP addresses, home paths and credential-looking strings
- `tools/c4sim/`: logic-only simulator for driver Lua. Run `smoke`, `commands`, `props` and the test suite. See `docs/c4sim.md`
- `tools/rooms-json-editor/`: plain-language editor for the scheduler Rooms JSON (single HTML file, works offline), plus `rooms.json`, the saved configuration
- `tools/dls-presence/`: the DLS 2 presence service (Python). Reads a phone's Wi-Fi presence from UniFi Poller metrics in Prometheus and, optionally, Life360, takes the `/arrival` and `/alarm` triggers and the robot input, and connects the ESPHome room sensors for DLS 2. It has no DLS 1 path; the deployed copy that feeds the DLS 1 driver is a separate, frozen instance. See the docstring at the top of `dls_presence.py` for settings
- `tools/protect-arrival/`, `tools/tailwind-arrival/`, `tools/tailwind-cloud/`: arrival triggers for `tools/dls-presence`. They read UniFi Protect and Tailwind garage doors. The cloud probe is dormant
- `tools/moen-bridge/`: HomeKit-to-TCP bridge for the web view Moen driver (Python, systemd). See its README
- `tools/c4-bridge/`: Control4 Director REST and websocket bridge over pyControl4 (read-first; writes need `C4_BRIDGE_WRITE=1`). See its docstring
- `tools/roborock-bridge/`: Docker LAN HTTP bridge around python-roborock. See its README
- `tools/smarthq-bridge/`: Docker LAN HTTP bridge around `gehomesdk`. See its README
- `tools/shield-bridge/`: Docker LAN HTTP bridge between the Shield TV Bridge driver and one or more NVIDIA Shield TVs. See its README
- `tools/litter-bridge/`: Docker LAN HTTP bridge around pylitterbot for the Litter-Robot 4 driver. See its README
- `tools/switchbot-curtain/`: icon generator and offline signing test for the SwitchBot drivers
- `tools/agy-review/`: optional advisory review of a diff before `git push`
- `tools/make_unifi_icons.py`, `tools/fireplace-poll-watch.ps1`: helper scripts for the UniFi icons and for watching the fireplace module poll timing

The bridges keep login tokens and pairing files in `data/` folders or home directories that are never committed.

## Building

```
python3 tools/build_c4z.py                       # all drivers
python3 tools/build_c4z.py lifx-lan intellifire  # some
```

Output goes to `c4z/`, which is committed so the repo always holds ready-to-import packages next to the source. Rebuild and commit the matching `.c4z` with every driver change. Import the `.c4z` in Composer Pro with Driver, Add or Update Driver.

Composer updates an installed driver in place only when the new `.c4z` has the same file name as the original install. It also needs a higher XML `<version>`. `PACKAGE_NAMES` in `tools/build_c4z.py` maps a folder to the name it was first installed under (for example `lifx-lan` builds `lifx_lan.c4z`). Folders not listed build under their own name, so add an entry before rebuilding a driver that was installed under a different name. See `docs/composer-update-notes.md` for the full list of update rules.

### Control4 helper files (Moen standalone only)

The standalone Moen driver uses Control4's open-source Lua library `drivers-common-public` (JSON, URL, timer and websocket helpers). Control4 and Snap One publish the library on GitHub (`snap-one/drivers-common-public`, see its `LICENSE.md`). Those files are Control4's code, so this repo does not carry copies of them.

To build that driver, clone the library and point the build script at it:

```
git clone https://github.com/snap-one/drivers-common-public ~/drivers-common-public
C4_COMMON_PUBLIC=~/drivers-common-public python3 tools/build_c4z.py moen-smart-shower
```

The script copies the seven files the driver needs (`global/handlers.lua`, `global/lib.lua`, `global/timer.lua`, `global/url.lua`, `module/json.lua`, `module/metrics.lua`, `module/websocket.lua`) into the package under `drivers-common-public/`. Without that variable it skips Moen and says why.

## Not included

- UniFi Protect, Google TV Notifications and other third-party drivers installed alongside these are made by other people and are not part of this repo

## Conventions

- Filenames stay stable across versions. Version numbers bump inside the XML (`<version>` and `<modified>`) and in the Lua `DRIVER_VERSION`, never by renaming
- Every driver exposes a read-only `Driver Version` property, and `driver.xml` starts directly with `<devicedata>` (no XML declaration), or Composer will not parse it
- New drivers are diffed element by element against the Haiku driver (the known-working reference) for XML structure and Lua API usage
- Code comments and test docs separate confirmed behavior from unverified assumptions. Commits say "untested" when the code is untested
- `.c4z` files are committed in `c4z/` on purpose, next to the `.xml` and `.lua` source
- Personal values (coordinates, tokens, addresses) are not committed. Drivers ship with blank defaults
- `tools/rooms-json-editor/index.html` and the Claude artifact page of the same editor are kept identical. Update `rooms.json`, run `python3 sync_rooms.py`, then `./make_artifact.sh` to produce the exact file for the artifact
