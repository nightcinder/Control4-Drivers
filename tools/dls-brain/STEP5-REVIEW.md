# DLS 2 step 5 review (Opus, a0b30e3)

Verdict: code OK for shadow after owner OK. Deploy not ready until D1 and D2 are fixed. No code blockers.

## Safety
- DLS2_ENABLE unset: 1.6.7 behaviour unchanged except VERSION 2.0.0 and `/trigger` importing `dls.brain` on every call (dls_presence.py:569).
- Shadow: no SET/CCT/OFF path. Brain.step returns [] in shadow; ActuatorLink.send refuses on shadow. Wire: AUTH, WATCH/WATCH+, PING, SNAP only.
- No flooding: backoff 1/2/5/10/30 s, PING 10 s, Loki buffer cap 5000, Kuma at most 1/60 s plus per change.
- Protocol matches driver.lua (AUTH reply, WATCH commas, <= 40 ids and 200 bytes, WATCH+, SNAP L/R/END, snapshot_requested answered, OK/ERR -> AckEvent, PONG -> AutomationEvent, close -> LinkDownEvent).
- No judge gaming.

## Majors
- M1 runtime.py:179: shadow depends only on `shadow:` in house.yaml; tracked config has `shadow: false`. Fix: `DLS2_SHADOW_ONLY=1` guard that refuses to start unless config.shadow is true.
- M2 dls_presence.py:522, runtime.py:104: `/health` returns 503 when DLS2 is stale, paging the legacy 8731 monitor. Fix: report DLS2 staleness without counting toward `stale`.
- M3 shadowlog.py:70: permanent Loki 4xx (not 429) retries the whole buffer forever and drops new lines. Fix: drop the batch on non-429 4xx.

## Minors
- runtime.py:174: Mailrise has no cooldown. Fix: one mail per alert per 10 min.
- runtime.py:200: a past deadline spins on sleep(0). Fix: wait at least 10 ms.
- dls_presence.py:569: legacy arrival endpoint imports DLS2 code with DLS2 off. Fix: check `_dls2 is not None` first.
- dls_presence.py:1640: dead `robot.robot.room_value` branch in start_dls2. Fix: delete.
- dls_presence.py:995: add_device keeps the legacy key silently on key mismatch; a differently spelled host opens a second API connection. Fix: warn on mismatch.
- link.py:133/194: LinkDownEvent sent for a session that never came up. Harmless.
- adapter.py:141: 0.1 lx lux delta is chatty. Fix: 1 lx.

## Deploy facts
- D1: live container runs python:3.12-slim as root, bind-mounts /app, pip-installs on start, loads env through envwrap.py from a runtime env file. The repo Dockerfile CMD skips envwrap (not in repo) and switches to UID 1000. Pick one env model and match the compose.
- D2: pin aioesphomeapi==46.33.0 (live version), not 46.31.0.
- D3: as UID 1000, root-owned capture files in /data are not writable. chown first or keep capture scripts out of the app user.

## Deploy checklist
1. D1-D3 fixed.
2. Mount house.yaml with `shadow: true`; confirm `mode="shadow"` in Loki.
3. Owner OK: install actuator, Brain Token = DLS2_TOKEN, port 8732, Automation Off.
4. 1Password "Portainer": DLS2_ENABLE, DLS2_TOKEN, DLS2_SENSOR_HOSTS, DLS2_KUMA_PUSH_URL, DLS2_LOKI_URL, optional DLS2_ACTUATOR_HOST; sync-env.ps1.
5. Sensor hosts spelled exactly as in rooms.json.
6. Never run dls2rt.probe while the runtime is up (new AUTH replaces the session).
7. StackGitRedeploy only, never during a capture job. After: 8730 unchanged, /health dls2 link up, no SHADOW_COMMAND alert, SIGTERM restart under 5 s.
