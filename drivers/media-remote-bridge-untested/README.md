# Media Remote Bridge

Control4 driver (v0.4.5). It exposes a small HTTP/JSON API on the controller, over plain HTTP and over TLS, that sends room-level media commands to the Upstairs or Downstairs room, and accepts now-playing reports pushed by a Shield poller (`tools/shield_nowplaying.py`).

## Files

- `driver.xml` - driver definition, properties, actions (layout follows the Daylight Lighting Scheduler driver)
- `driver.lua` - lifecycle, listener, request routing, command stubs
- `build.sh` - packages the two files into `MediaRemoteBridge.c4z`

File names stay the same across versions. Bump `VERSION` in `driver.lua` instead of renaming files.

## Build

    ./build.sh

The build makes `MediaRemoteBridge.c4z` from `driver.xml` and `driver.lua`. `driver.xml` parses as well-formed XML. `driver.lua` passes `luac5.1 -p`.

## Setup (Composer)

1. Set `Server Port` (default 8765) and `Server Token`.
2. Set `Upstairs Device ID` and `Downstairs Device ID` to the room device IDs.
3. Set `Active Room` and `Lock Room` as needed. Use `Log Mode` to turn on logging.
4. Check `TLS Status`. Give the value of `TLS Fingerprint` to each client that uses the TLS port.

## TLS

Needs OS 3.4.1 or later. Untested on a controller: the simulator does not prove a TLS handshake.

- The driver opens a second listener on `TLS Port` (default 8767) with `C4:CreateTLSServer`. It serves the same API with the same token as `Server Port`. Port 0 switches a listener off. The two ports must differ; if they are the same, only the plain listener runs.
- On the first start the driver makes its own self-signed P-256 certificate, valid for 20 years. The certificate and its key are saved encrypted in the controller database. The key is never shown or logged.
- `TLS Fingerprint` is the SHA-256 of the certificate, as `openssl x509 -fingerprint -sha256` shows it. A client must accept exactly this certificate and must check it before it sends the token. The certificate has no known issuer or host name, so the usual checks fail.
- `New TLS Certificate` (action) replaces the certificate. Every client then refuses to connect until it has the new fingerprint.
- `TLS Status` shows the reason for a TLS failure. The plain listener keeps running. If the saved certificate cannot be read, the driver does not replace it by itself: run `New TLS Certificate`.

## API

- `GET /v1/status` - returns version, active room, lock state, now-playing
  - Always: `version`, `active_room`, `lock_room`, `now_playing`, `volume`, `muted`, `power`, `source_id`, `source` (as before).
  - When the active room has a now-playing report at most 45 seconds old, also: `np_title`, `np_artist`, `np_app` (strings), `np_playing` (boolean). `now_playing` becomes `title - artist`, or `title`, or `app`, whichever exists first; otherwise it keeps the source name.
- `POST /v1/command/<name>` with header `Authorization: Bearer <Server Token>`
  - `play`, `pause`, `toggle`, `next`, `prev`, `mute`, `unmute`, `volume_up`, `volume_down`
  - `volume_set?level=0-100`
  - `set_active_room?room=Upstairs|Downstairs` (refused when Lock Room is On)
- `POST /v1/nowplaying?room=Upstairs|Downstairs&title=..&artist=..&app=..&playing=1|0` with the same Bearer header
  - Query values are URL-decoded (`%XX` and `+` as space). Reply `{"ok":true,"command":"nowplaying"}`.
  - Stores the report per room with a timestamp. If `title`, `artist` and `app` are all empty, clears that room.
  - Room state is in memory only; it is lost on driver restart.

Unauthenticated requests get 401. An empty `Server Token` refuses every request. Wrong method gets 405, unknown route 404, bad command args 400.

## Confirmed from reference drivers

Reference files are on the user's machine under `c4ref\drivers\`.

- XML layout: `<devicedata>` with `<control>lua_gen</control>`, `<driver>DriverWorks</driver>`, `<combo>`, `<proxies />`, `<capabilities />`, and the `<config>` block holding `<script file="driver.lua" />`, `<properties>`, `<actions>`. Source: `daylight-lighting-scheduler\Daylight_Lighting_Scheduler_driver.xml`.
- Property types `STRING`, `LIST` (with `<items><item>`), `RANGED_INTEGER` (with `<minimum>`, `<maximum>`), `<readonly>`, `<default>`. Source: the same DLS XML.
- No `PASSWORD` or masked property type appears in any reference. `Server Token` is `STRING`, as DLS does for `Presence Token`. Source: `daylight-lighting-scheduler\Daylight_Lighting_Scheduler_driver.xml`, `yale-assure-lock-2\Yale_AssureLock2_driver.xml`, `intellifire\IntelliFire_driver.xml`.
- Lifecycle entry points: `OnDriverInit`, `OnDriverLateInit`, `OnDriverDestroyed`, `OnPropertyChanged(strProperty)`, `ExecuteCommand(strCommand, tParams)` with actions arriving as `LUA_ACTION` plus `tParams.ACTION`. Source: `daylight-lighting-scheduler\Daylight_Lighting_Scheduler_driver.lua`.
- Property access: `Properties["Name"]`. Property writes: `C4:UpdateProperty(name, value)`, which does not fire `OnPropertyChanged`. Source: DLS Lua; `yale-assure-lock-2\Yale_AssureLock2_driver.lua` (the comment on the auto-select `StartPolling` call).
- Logging: a `LIST` property `Log Mode` (`Off`, `Print`, `Log`, `Print and Log`) gating `print(...)` and `C4:DebugLog(...)`. Source: `yale-assure-lock-2\Yale_AssureLock2_driver.lua`, `intellifire\IntelliFire_driver.xml`.
- Server: `C4:CreateServer(port, delimiter, useUDP, identifier)` and `C4:CreateTLSServer(...)` return `true`, or `false` and an error text (published DriverWorks API docs, `33_server_sockets`). `OnServerDataIn(nHandle, strData, strClientAddress, nClientPort)` receives raw bytes. Replies use `C4:ServerSend(nHandle, data)` followed by `C4:ServerCloseClient(nHandle)`. Also `OnServerConnectionStatusChanged(nHandle, nPort, strStatus)` and `C4:DestroyServer(port)`, which closes every port when it has no argument. Source: DLS Lua and the same docs. DLS speaks a raw line protocol, not HTTP.
- Device addressing: devices are addressed by numeric ID from configuration, with `C4:SendToDevice(idDevice, idCommand, tParams)`. Source: DLS Lua. No reference enumerates devices by name.
- Device variables: `C4:GetDeviceVariable(idDevice, idVariable)`. Source: DLS Lua.
- Timers: `C4:SetTimer(ms, fn, repeating)` with `:Cancel()`. Source: `yale-assure-lock-2\Yale_AssureLock2_driver.lua`, `lifx-lan\LIFX_LAN_driver.lua`.
- Lua 5.1 compatible code. Source: comment in `lifx-lan\LIFX_LAN_driver.lua` ("no bit ops: works on Lua 5.1").

## Not from references (written for this driver)

- HTTP request parsing on top of the raw stream: request line, headers, `Content-Length` body, 16 KB buffer cap, 400/413 on bad input. DLS does not do this; the pattern is mine.
- JSON encoder (`jsonEncode`) and query parser (`parseQuery`, `urlDecode`). Pure Lua, flat objects only.

## Unverified (TODO(verify) in source)

Room-level media commands:
1. `PLAY`, `PAUSE`, `TOGGLE_PLAY`, `NEXT`, `PREVIOUS`, `MUTE_ON`, `MUTE_OFF`, `VOLUME_UP`, `VOLUME_DOWN`, `SET_VOLUME_LEVEL` and its `LEVEL` key. The references only send `RAMP_TO_LEVEL` and `SET_COLOR_TARGET` to lights.
2. Whether a room device accepts these commands directly or needs a sub-device.

Now-playing:
3. The source for now-playing. `C4:GetDeviceVariable` is confirmed, but no media-room variable ID is known. The stub returns `"unknown"`.

Server:
4. `C4:CreateTLSServer` on a real controller, and a plain and a TLS listener side by side.
5. The status string sent to `OnServerConnectionStatusChanged` on client disconnect.
6. Behavior when a client sends headers but never the body. No timeout is implemented.
7. Whether the Director delivers a full request in one `OnServerDataIn` call or several. The buffering handles both, but the split behavior is unconfirmed.

Properties and room IDs:
8. `Upstairs Device ID` and `Downstairs Device ID` use a `RANGED_INTEGER` 0-999999. That maximum is a placeholder I chose, not a confirmed limit.
9. Writing a writable `LIST` property (`Active Room`) with `C4:UpdateProperty`. No reference does this.
10. The room lookup by name no longer uses a Control4 call. Name-to-ID is a configuration step. Automatic discovery by name is not confirmed by any reference.

## Shield now-playing poller

`tools/shield_nowplaying.py` (Python 3, standard library only) reads what each Nvidia Shield is playing and pushes it to `POST /v1/nowplaying`. It runs `adb -s HOST:5555 shell dumpsys media_session`, takes the first session with `active=true`, and posts the title, artist, app and playing state for that Shield's room. It posts when the content changes and every 20 seconds as a heartbeat. adb errors are logged in one line and retried; the script does not exit on them.

Stale sessions. A TV app can stop publishing a media session while it keeps playing (Plex for Android TV 2026.24.0 does), leaving only an old paused session from another app as `active=true`. The poller reads the app in front with `dumpsys activity activities` and, when the active session belongs to a different app and is not playing, reports the app in front instead. A different app that is still playing is background audio and is kept. This is what makes Plex show up while its own session is missing: the app in front is `com.plexapp.android`, so the Plex enrichment below fills in the title.

Setup:

1. Copy `tools/shield_nowplaying.example.json` to a local `tools/shield_nowplaying.json` and set `bridge_base_url`. For TLS use `https://`, the controller address and `TLS Port`, and set `bridge_fingerprint` to the driver's `TLS Fingerprint` (colons and case do not matter). An `https` address without a fingerprint is a config error. The poller checks the certificate before it sends the request or the token, and it never falls back to `http`. For plain HTTP use `http://` and `Server Port`; the fingerprint is then not used. Set `adb` to the adb path. Replace the `REPLACE_...` host with the real IP, or delete that entry. Entries whose host starts with `REPLACE` are skipped.
2. Set the bridge token in an environment variable named by `token_env` (default `MEDIA_BRIDGE_TOKEN`), or point `token_file` at a file that holds only the token. The token is never written to the config or the log.
3. Enable ADB debugging on each Shield. Test with `--once`, which reads the device and prints the parsed state without posting.

Commands:

    python tools\shield_nowplaying.py tools\shield_nowplaying.json --once   # parse only, no POST
    python tools\shield_nowplaying.py tools\shield_nowplaying.json          # run forever
    python tools\shield_nowplaying.py --selftest                            # check the Plex/Jellyfin parsers on sample JSON

Media server enrichment (optional). Plex and Jellyfin only show the show or movie in the Shield's session as a bare title (for example `Season Seven` with the episode name as subtitle), so the poller can ask the media server what the Shield is playing and use that instead:

- `"plex": {"url": "http://192.0.2.10:32400", "token_file": "~/.config/c4-nowplaying/plex_token"}`. Used when the Shield's active session or the app in front is `com.plexapp.android`. The poller calls `GET {url}/status/sessions` and matches the player whose address is the Shield's IP (falling back to a player named SHIELD).
- `"jellyfin": {"url": "http://192.0.2.10:8096", "key_file": "~/.config/c4-nowplaying/jellyfin_key"}`. Used when the Shield's active session or the app in front is `org.jellyfin.androidtv` (or any package containing `jellyfin`). The poller calls `GET {url}/Sessions` and matches the session whose remote address is the Shield's IP (falling back to a single Android TV session).
- Both sections are optional. Leave a section out and that server is never queried. The token or key is read from the file named in the config; it is never written to the config, the log or the `--once` output.
- Episodes become title = show name, artist = `S7E3 - Episode title` (parts that are missing are left out). Movies become title = movie name, artist = year.
- Each server request has a 3 second timeout. A section that is absent, or a server that returns no matching session, falls back silently to the Shield's own title and artist. A timeout, unreadable token file or other error also falls back to the Shield's values, and each distinct error is logged as one line, repeated at most every 5 minutes. Each Shield is queried at most once every 4 seconds.
- `--once` output includes `enriched` (true or false) and `source` (`plex`, `jellyfin` or `shield`).

Run it as a scheduled task or service on a machine that can reach both the Shields and the controller. The script does not install itself as a service.

## Operational notes

- Changing `Server Port` or `TLS Port` restarts only that listener through `OnPropertyChanged`. Changing `Server Token` takes effect on the next request.
- `Log Status`, `Restart Server` (both listeners) and `New TLS Certificate` are Composer actions.
- Do not use a real token in source or in this repository. Set it in Composer.

## Driver XML notes

The following comments were removed from driver.xml (Composer reported "Unable to find/parse config data file" when the XML began with a declaration and comments). The text is kept here:

- Media Remote Bridge v0.4.2 - driver skeleton.
    Layout follows Daylight_Lighting_Scheduler_driver.xml (software-only, no proxies,
    script and properties under <config>). See README.md for what is confirmed and what is TODO(verify).
- TODO(verify): room device IDs are entered by hand, the same way DLS takes light IDs.
             Maximum 999999 is a placeholder bound, not a confirmed Control4 limit.
