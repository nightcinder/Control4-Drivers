# DLS 2 Step 5 Phase 1 builder report

Base commit `f956a69`.

## Built

- `dls2rt` runs the brain on an asyncio thread and receives ESPHome, phone, arrival and robot inputs. The ESPHome adapter shares the legacy subscriptions, resolves sensor hosts from `DLS2_SENSOR_HOSTS`, and accepts lux from a single `lx` entity. FP300 is a stub.
- The actuator link handles AUTH, WATCH, reconcile and periodic SNAP, Automation, feedback, acknowledgments, liveness and reconnects. The link blocks SET and CCT in shadow. The read-only probe watches the enabled lights in the shadow scope and redacts AUTH credentials.
- The runtime handles deadlines, restart recovery, live state saves and shutdown. It records shadow decisions and feedback, batches logs for Loki, and sends Kuma heartbeats and Mailrise messages for alert changes. `shadow/fetch.py` exports time-ordered JSONL with `ts` in Unix nanoseconds, `stream`, `labels` and `line`.
- dls-presence 2.0.0 starts DLS 2 only when `DLS2_ENABLE=1`. The legacy tracker and `rooms.json` continue to feed port 8730, including the existing static range behavior. On port 8731, the enabled runtime adds step age and link state to `/health`. Only step age contributes to staleness. The Dockerfile uses Python 3.12 slim and UID 1000 with six pinned direct dependencies.

## Verification

- Runtime builder and dls-presence suites passed 92 tests and 9 subtests on Python 3.15.1. They exercised the opt-in flag, the shared watcher and HTTP hooks, protocol framing and reconnects over loopback, the real core's shadow output, shutdown, and alert and Loki delivery with fakes.
- The 29 top-level brain tests passed. The core, actuator and house config match `f956a69`. Both judge suites were excluded from this run.
- All 16 changed or new Python files passed Python 3.12 syntax parsing. Both CLI entry points displayed help. The public-file scan found zero matches, and `git diff --check` passed.

## Before shadow deployment

- The tracked `config/house.yaml` has `shadow: false`. The mounted config must set `shadow: true` for the shadow week.
- The running ESPHome client version was unavailable in this workspace. The requirements use the published `aioesphomeapi==46.31.0` provisionally. Compare that pin with the deployed version before building the image. [PyPI release](https://pypi.org/project/aioesphomeapi/46.31.0/)
- Docker was unavailable. Image build and dependency installation, live service integrations, hardware checks and the shadow week remain unverified. The polling fallback remains conditional on CHECK 1.
- The shared memory MCP was unavailable. All changes are in the working tree.

## Round 2

Base commit `bdf1052`. The baseline was 24 runtime judge passes, 43 runtime judge failures and 17 builder test passes.

- `WATCH` and `WATCH+` now send comma-separated IDs, as required by spec §9.1 and actuator 0.3.0. The link exposes its connection state and alerts and accepts the interface's timing names.
- The runtime passes `watch_ids`, `on_event` and `shadow` to the link factory, merges link alerts, and accepts thread-safe stop requests. Submitted phone events wake the loop even when they repeat. The legacy phone poller still emits only changes. ESPHome configuration alerts come from the adapter when that source is configured.
- dls-presence exposes `dls2_submit()` and a start/stop handle. The shared watcher forwards binary and lux states, including missing states, to listeners and delivers reconnect state after `on_up`. The legacy tracker retains its own state updates.
- Kuma sends URL-encoded status and message parameters on status changes and at the configured interval. Shadow sinks accept label dictionaries, and the exporter writes the judge's ISO timestamp and `mode` fields.

No runtime judge assertion was found to contradict the spec. The legacy HTTP golden test exercises the endpoint with no running DLS 2 runtime. With a running runtime, `/health` retains the `dls2` entry required by Step 5 plan §4.

### Verification

From `tools/dls-brain`, `.venv\Scripts\python.exe -m pytest tests/judge_rt tests/rt -q -p no:cacheprovider` passed **85 tests** in 136.22 seconds. That includes all 67 runtime judge tests and 18 builder tests. `PYTEST_ADDOPTS` pointed pytest to a temporary directory under `.venv` because the default Windows temp location denied access.

The core judge suite passed 131 tests. The dls-presence suite passed 75 tests and 9 subtests. The public-file scan found zero findings. `git diff --check` and the Python 3.12 syntax check passed. Both judge suites and the DLS core match `bdf1052`. No Git writes were made. Live hardware, Docker and external service delivery remain untested. The shared memory MCP was unavailable.

## Round 3

Base commit `5186b61`.

- DLS 2 requires `shadow: true` by default and with `DLS2_SHADOW_ONLY=1`. Only `DLS2_SHADOW_ONLY=0` permits a live configuration. A rejected configuration stops DLS 2 startup before sensor attachment, brain creation or actuator connection. Legacy presence continues running.
- `/health` reports DLS 2 step age, staleness and link state under `sources.dls2`. The HTTP status follows legacy source freshness. `/arrival` imports and submits the DLS 2 event only when the runtime is present.
- Loki drops batches rejected with HTTP 4xx except 429. HTTP 429, server errors and transport failures keep batches eligible for retry. New records that arrive during a push stay buffered. Mailrise sends at most one message per alert per ten minutes, including clears. The cooldown applies only to Mailrise delivery.
- The runtime waits at least 10 ms on a past deadline when the input queue is empty. The actuator link publishes initial Automation state with the completed reconciliation snapshot and emits link-down only for sessions that reached that point.
- The shared ESPHome watcher warns when a supplied key differs from an existing key and retains the existing key. The lux threshold is 1 lx from the last emitted reading. Robot forwarding uses the existing poller wiring in `room_sources()`.
- The dependency list pins `aioesphomeapi==46.33.0`. The Dockerfile is marked unused. The live deployment runs `python:3.12-slim` as root with an `/app` bind mount and loads its environment through the host wrapper.

### Verification

- From `tools/dls-brain`, `.venv\Scripts\python.exe -m pytest tests/judge_rt tests/rt -q -p no:cacheprovider` finished with **75 passed and 18 failed** under the default guard. The same command with `DLS2_SHADOW_ONLY=0` finished with **86 passed and 7 failed**. The explicit opt-out lets eleven more judge cases exercise live startup.
- The seven judge failures with the opt-out assume the old behavior. One expects a 0.1 lx threshold, four expect `LinkDownEvent` before reconciliation, one expects a DLS 2 arrival event without a running runtime, and one expects an immediate Mailrise clear email. All **26 builder tests** passed in both runs. The dls-presence suite passed **79 tests and 9 subtests**.
- The public-file scan, Python 3.12 syntax check and `git diff --check` passed. Both judge suites and the DLS core match the base commit. No Git writes were made. Dependency installation, Docker, live hardware and external service delivery remain untested. The shared memory MCP was unavailable.

## Round 4

Base commit `1dd40c5`. This round addresses Fable review items 1, 3–7.

- `start_dls2()` catches startup exceptions, logs the error type, attempts a notification when configured, and returns `None`. If sensor attachment fails later in `room_sources()`, the legacy watcher starts with its original room configuration.
- The shared ESPHome watcher supplies LD2450 target X, Y and speed to the adapter. The adapter samples positions once per second and requires displacement within the same target slot. `DLS2_TRACK_DISTANCE_M` defaults to `0.3` meters and `DLS2_TRACK_WINDOW_S` defaults to `60` seconds. A tracking signal without qualifying movement becomes static presence, including when target coordinates are unavailable. The `sensor` stream records positions in meters and speed in the reported unit at most once per target per 10 seconds.
- After an observed actuator boot-ID change, reconciliation waits for two consecutive complete SNAPs to agree on all watched light levels. Retries are spaced one second apart. The third SNAP is used with an alert if stability has not been confirmed.
- After ten consecutive failed steps, the runtime closes the old link and waits 30 seconds before rebuilding. Shutdown can interrupt the wait. The `link` stream logs `l_lines_per_minute` every 60 seconds, including idle intervals and reports received during WATCH and SNAP.

### Verification

- The requested `tests/judge_rt tests/rt` command passed 98 tests on base HEAD. Round 4 passed 103 and failed 3. `test_rt07_mapping_one_field_per_event` and `test_rt07_watcher_hook_end_to_end` expect binary tracking alone to emit motion. `test_rt09_ten_failures_rebuild_the_brain` expects a rebuild within three seconds. The Round 4 builder tests cover the requested movement requirement and 30-second delay.
- All 34 runtime builder tests and all 85 dls-presence tests passed, including 9 dls-presence subtests. Fifteen focused regression cases failed against the base implementation and passed with Round 4. A real-core check confirmed that stationary LD2450 tracking reaches the existing stuck-static guard.
- The public-file scan, Python 3.12 syntax check and `git diff --check` passed. Both judge suites and the DLS core match base HEAD. Changes are in the working tree. The shared memory MCP was unavailable.
- Live ESPHome entity names and units, actuator reboot timing, external alert and Loki delivery, and Docker deployment remain untested.
