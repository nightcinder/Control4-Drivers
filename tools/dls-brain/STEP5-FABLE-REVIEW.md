# DLS 2 step 5 Fable review (03f2568)

Verdict: actuator install with Automation Off: GO. Shadow deploy: GO after fixes 1 and 2. Fix 3 before the shadow week.

Shadow safety: no path to a light, scene or old-DLS variable. SET/CCT blocked in brain core, link.py:348 and actuator driver.lua:464. AUTH/WATCH/SNAP only read variables and register listeners. ApplyScene only writes an S line. SNAP is about 200 variable reads per 60 s.

## Findings (ranked)
1. Blocker: dls_presence.py:1626-1633 catches only ShadowRequiredError. A missing yaml/astral or missing dls/dls2rt in the /app mount crashes main(), so old DLS loses OCC. Fix: wrap start_dls2 in except Exception, log, return None.
2. Deploy 2.0.0 with DLS2_ENABLE unset first (it edits the legacy watcher hot path, dls_presence.py:1117-1166), compare OCC lines, then enable. Diff live /app/dls_presence.py against the repo; confirm the compose pip step installs PyYAML and astral.
3. Ghost tracking target defeats spec v7: bar_epp uses evidence [track] and night_pir ignore; tracking alone is night on-evidence and keeps evidence fresh; the stuck-static guard covers presence without tracking only. Fix: adapter passes target x/y/speed; tracking counts only when the target moved; a static track is treated like presence.
4. Shadow week cannot study 3: adapter forwards only binaries and lux (dls_presence.py:1114). Fix: log target x/y/speed to the shadow stream.
5. EA-1 reboot or driver reload: first SNAP may read stale or 0 levels before Lutron/LIFX sync, making false hands or "ours at 0". Fix: on boot-id change, delay reconcile until two SNAPs agree. Add a reboot test to the shadow week.
6. Restart storm: after 10 failed steps runtime.py:250 returns and :297 rebuilds at once (fresh AUTH/WATCH/SNAP every ~10 s forever). Fix: sleep 30 s before rebuild.
7. Feedback rate unmeasured: each variable change costs 4 reads plus a send (driver.lua:274, :698); LIFX reports every second mid-ramp. Fix: CHECK 1 records L lines per minute and EA-1 load; coalesce per light if high.
8. Scene calls in partial handover: keep both ApplyScene calls until the last Downstairs light leaves DLS.
9. Bedroom radar loses the sleeper: bedroom EPP never gives night walk-in; keep-on and logging only.
10. Cats by day: cat PIR plus a ghost onset within 5 s lights the room. Fix: item 3; consider tracking-only keep-on for EPPs.
11. DST: add judge tests across 2027-03-14 and 2027-11-07.
12. Minor: actuator logs use job="control4" (driver.lua:82); check DLS alerts filter by driver. Legacy static-apply at night perturbs ghost data.

## First contact order
1. Import the driver with Brain Token empty and Automation Off (every AUTH refused, no listeners). CHECK 11 only. Undo: delete the driver.
2. Set the token; probe with a one-room config, CHECK 10, then full WATCH and CHECK 1 overnight with item 7.
3. Stop the probe. Deploy 2.0.0 with DLS2 off, then on with shadow: true.
4. Keypad calls only once the brain is connected, after the DLS call.
