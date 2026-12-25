# DLS 2 step 5 plan: adapter, link, runtime, shadow

Base: branch `dls2-core`, commit 7acf086 (brain round 4 at 97ef8e3, judge
adjudication at 313402c, actuator 0.3.0 build 4). Spec: `docs/dls2-brief.md`
version 7. This file is the builder brief for Sol (codex) and the test plan
for the judge. It changes no code.

Step 5 wraps the pure core (`dls/`) in a service that runs inside
`dls-presence`: an adapter that turns ESPHome readings into core events, a TCP
link to the actuator, a runtime loop, and a shadow logger. The old DLS feed
keeps working, unchanged. The phase ends with one shadow week.

Placeholders used below: `<stack-dir>` is the automation-pollers folder on
`<host>`, `<ea1>` is the controller address, `<alloy>` is the Alloy push
endpoint, `<kuma-push-url>` is the Uptime Kuma push URL. Real values never go
in this repo.

## 0. Rules for this phase

- **Core is frozen.** Nobody edits `tools/dls-brain/dls/**` in step 5. If the
  runtime needs a core change, the builder writes it up in its report as a
  question; a separate core round makes it.
- **The judge suite is frozen.** `tests/judge/**` is read-only for both. The
  new runtime judge lives in `tests/judge_rt/`.
- **The actuator is frozen** at 0.3.0 (`drivers/dls-actuator/**`).
- **Old behaviour is the default.** With `DLS2_ENABLE` unset or `0`,
  `dls_presence.py` behaves exactly as v1.6.7 (same lines on 8730, same
  `/health`, `/metrics`, `/arrival`).
- **Shadow is wire-safe twice.** In shadow the core returns no commands. The
  link also refuses to write any `SET` or `CCT` line while the loaded config
  has `shadow: true` (it logs and alerts instead). The actuator stays at
  Automation Off for the whole shadow week, so it would answer `ERR OFF`
  anyway.
- **Deployment is not the builder's job.** No container, Portainer or
  controller action by the builder or the judge. The main run deploys only by
  Portainer StackGitRedeploy (section 6).
- **Public repo.** No LAN addresses, home paths, tokens or real hostnames in
  code, tests or docs. Run `python tools\check_public.py` before every commit.

## 1. Process model

`dls_presence.py` stays the entry point. It keeps its threads: the Poller
tick loop (8730 feed), `presence_loop` (household), the freshness HTTP server
(8731), one asyncio thread per ESPHome device, and the robot watcher.

With `DLS2_ENABLE=1` it starts one more thread, **the runtime thread**, with
its own asyncio loop. That loop owns the `Brain` object; nothing else touches
it. Other threads hand inputs to it only through
`loop.call_soon_threadsafe(queue.put_nowait, event)`.

A crash of the runtime thread must never stop the old feed. The thread
catches everything, alerts, waits 30 s and starts again (new `Brain` from the
state file, exactly like a process restart; in shadow a fresh brain).

## 2. Adapter (ESPHome to core events)

New module `dls2rt/adapter.py`. It is the only place that knows which sensor
is which (spec 3, 8.1 "Mapping").

- **One connection per device.** ESPHome devices allow few API clients. The
  adapter does not open its own connections. `EsphomeWatcher` gets a listener
  hook (a list of callbacks) and calls it from its existing state callback
  with `(host, object_id, value, unit)`, on connect (`up`) and on disconnect
  (`down`). The old tracker keeps reading `EsphomeWatcher.state` as before.
- **Devices to watch.** The watcher's device list becomes the union of
  `rooms.json` (old feed) and the `sensors:` block of the brain config. The
  bedroom EPP is in the brain config only; it is read and logged, no room
  uses it yet (spec 10).
- **Hosts.** `house.yaml` in git holds placeholders (`<bar_epp_ip>`). The real
  host and optional API encryption key per sensor id come from
  `DLS2_SENSOR_HOSTS` (JSON: `{"bar_epp": {"host": "...", "key": ""}}`). The
  adapter replaces the placeholder at load. A sensor with no host entry is
  never connected: its rooms run degraded (spec 8.4) and an alert names it.
  See open question Q1.
- **Mapping.** For each sensor id, the config names the ESPHome object ids:
  `presence`, `pir`, `track`. A state change of one of those entities becomes
  one `SensorEvent(sensor_id, occupancy=... | pir=... | track=...)` with only
  that field set. Inputs are never merged or derived: presence, PIR and
  tracking stay separate, because the core's stuck-static guard
  (`static_trust`) and the M3 PIR rule need each one on its own. Entities not
  named in the config are ignored.
- **Lux.** The sensor's lux comes from its sensor entity with unit `lx` (the
  rule v1.6.0 already uses for `/metrics`). It is sent as
  `SensorEvent(sensor_id, lux=x)` on every change of 0.1 lx or more. A device
  with more than one `lx` entity: the adapter uses none and alerts (Q2).
- **Lost.** On API disconnect, or when a named entity reports "missing
  state", the adapter sends `SensorLostEvent(sensor_id)` once.
- **Full state on reconnect.** After the device's `subscribe_states` delivers
  its first values on a new connection, the adapter sends one `SensorEvent`
  per named input with its current value (presence, PIR, track, lux), even if
  unchanged. The core needs this for the re-read after a restart (spec 9.3).
- **Static ranges.** The adapter never writes ESPHome numbers or presses
  buttons (spec 3). The old feed's `applyStatic`/`numbers` behaviour is
  unchanged and owned by the old code; see Q4.
- **Phones.** `presence_loop` already computes each person's state. For each
  person it sends `PhoneEvent(phone_id=<person name>, home=True|False)` on
  change and once at runtime start. `None` (no source reachable) sends
  nothing. The core does the 5-minute Away debounce; the adapter does not.
- **Arrival.** `POST /arrival` on 8731 keeps its old effect and also sends
  `ArrivalTriggerEvent()`.
- **Robot.** `RobotSource` room changes become `RobotEvent(room_id, active)`,
  where `room_id` is the config room whose `robot.name` matches the Roborock
  room name. Unknown names are ignored. On runtime start the current robot
  state is sent once.
- **Aqara FP300.** dls-presence has no Zigbee or Matter path today, and the
  owner has no Zigbee coordinator (plan: an Aqara hub). Step 5 adds a
  `SensorSource` interface with the ESPHome implementation and a stub that
  produces nothing. The v7 sensor schema has no key for a non-ESPHome sensor
  (`host` is required), so a real FP300 path is a spec v8 item (Q5).

## 3. Link (TCP client to the actuator)

New module `dls2rt/link.py`, asyncio. Protocol: spec 9.1, actuator 0.3.0.

- **Session start.** Connect to `DLS2_ACTUATOR_HOST:DLS2_ACTUATOR_PORT`
  (default 8732). Send `AUTH <token> 1`. Expect `OK <driverVersion> <bootId>`,
  then `A on|off`. `ERR AUTH`, a closed socket or no answer in 5 s ends the
  session (alert "actuator refused AUTH" for `ERR AUTH`).
- **WATCH.** Ids: `config.watched_light_ids`. Send one `WATCH` and then
  `WATCH+` lines, each with at most 40 ids and at most 200 bytes. Send one
  line, wait for its `OK` or bare `ERR`, then the next. `ERR` on WATCH: alert,
  end the session, back off.
- **Reconcile SNAP.** After the last WATCH answer, send `SNAP`. Collect its
  `L` and `R` lines until `END`. Deliver `SnapEvent(reports, reconcile=True)`
  plus one `RangeEvent` per `R` line. This is the first SNAP of every session.
- **Liveness.** `PING` every 10 s. No `PONG` in 5 s: end the session. `PONG
  on|off` is also an Automation reading: if it differs from the last `A`
  value, deliver `AutomationEvent` (a lost `A` line is caught here).
- **Periodic SNAP.** Every 60 s, and once after a gap in `<n>`. Delivered as
  `SnapEvent(reports, reconcile=False)`. Only one SNAP is in flight at a time;
  a request while one is in flight is merged into it.
- **`snapshot_requested`.** After every step the runtime reads
  `brain.snapshot_requested`. If true and no SNAP is in flight, the link sends
  `SNAP` at once. Its kind is `reconcile=False`; the core reconciles it
  because it set `_reconcile_next_snapshot` itself. This must always be
  answered (JUDGE-R4 adjudication): without it, sensor rooms send nothing
  between `A on` and the next periodic SNAP.
- **Spontaneous lines.** `L <n> <id> <level> <target> <kelvin> <ramp>`
  becomes `LightReportEvent(LightReport(..., reported_at=<receive time>))`,
  `-` maps to `None`. `R` becomes `RangeEvent`. `S <n> <room> <scene>`
  becomes `SceneEvent(room, scene)`. `A on|off` becomes `AutomationEvent`.
- **`<n>` tracking.** Remember the last `n` per `bootId`. A jump of more than
  1 triggers a periodic SNAP. A new `bootId` (actuator reboot) resets it.
  Numbers inside a SNAP answer count too.
- **Answers.** `OK <seq>` becomes `AckEvent(seq, True, None)`. `ERR <seq>
  <reason>` becomes `AckEvent(seq, False, reason)`. The link knows which line
  is waiting for which answer: the `AUTH` answer has two tokens, WATCH answers
  are a bare `OK`/`ERR`, command answers carry a seq. A bare `ERR` while no
  WATCH is waiting is logged, not delivered.
- **Commands.** The runtime passes `Command` objects; the link writes
  `SET <seq> <id> <level> <ms>[ P]` or `CCT ...` in the order given. While
  the link is down, commands are dropped (the core has already been told by
  `LinkDownEvent`; nothing is queued for later). In shadow, no `SET`/`CCT` is
  ever written (section 0).
- **Session end.** Socket close, PONG timeout, `ERR AUTH`, WATCH failure, a
  line over 200 bytes, or any exception in the reader: deliver
  `LinkDownEvent()` exactly once per session, then reconnect after the backoff
  1, 2, 5, 10, 30, 30, ... s. The backoff resets after a session that lasted
  60 s or more.
- **Framing.** Strip a trailing `\r`, ignore empty lines, accept lines split
  across TCP reads.
- **Alerts from the link** (runtime-owned, added to the core's set): `DLS2
  actuator unreachable` after 10 min without a session (spec 3 failure
  table), cleared on the next session; `actuator refused AUTH`.
- **Fallback.** If CHECK 1 fails (the connection does not stay up for hours),
  spec 9.1 falls back to `SNAP` polling every 2 s over short connections.
  Build it only if CHECK 1 fails; the link keeps a `mode` setting so it can be
  added without touching the runtime.
- **Probe.** `python -m dls2rt.probe --hours N` (token from `DLS2_TOKEN`):
  AUTH, WATCH, PING, periodic SNAP, logs every line with a timestamp and every
  session end with its cause. It never sends `SET` or `CCT` (no code path for
  them). Used for CHECK 1 and CHECK 10 (section 7).

## 4. Runtime

New module `dls2rt/runtime.py`.

- **Start.** Load the config with `dls.config.load_config(DLS2_CONFIG)`; log
  and alert `config.alerts` and `room_errors`. If the config does not load at
  all, alert and stay idle (the old feed runs on). Brain:
  `Brain.from_state_file(config, DLS2_STATE_FILE, restarted_at=now)` when the
  file exists, else `Brain(config, state_path=DLS2_STATE_FILE)`. In shadow the
  core ignores the path; pass it anyway.
- **Loop.** One asyncio task. It waits on the input queue with a timeout equal
  to the earlier of the next whole second and `brain.next_deadline()`. On
  wake it drains every queued event and calls `brain.step(now, events)` once,
  with `now = datetime.now(tz)` (timezone-aware). An event wakes the loop at
  once (S1: 300 ms). A deadline in the past steps at once.
- **After each step.** Send the returned commands through the link; answer
  `snapshot_requested`; drain `brain.shadow_log` and `brain.writer_log` into
  the shadow logger and clear both lists (bounded memory); compare
  `brain.alerts` plus the runtime's own alerts with the previous set.
- **Exception guard.** An exception from one `step` is logged with its
  traceback to stdout and Loki, raises the alert `DLS2 step failed:
  <ExceptionType>` and the loop carries on with the next step. The alert
  clears after 10 minutes without a failure. Ten failures in a row: rebuild
  the brain as after a restart.
- **State file.** The core saves at most once a minute inside `step`. On
  SIGTERM the runtime calls `brain.save()` (not in shadow), closes the link,
  and exits within 5 s. SIGTERM is caught in the main thread of
  `dls_presence.py` and forwarded to the runtime loop. Docker's stop timeout
  (10 s) is enough.
- **Alerts out.** Two channels:
  - **Uptime Kuma push monitor** (`DLS2_KUMA_PUSH_URL`): `status=up&msg=OK`
    every 60 s while the set is empty; `status=down&msg=<alerts joined by
    "; ">` at once when the set becomes non-empty and every 60 s while it
    stays so; `up` at once when it empties. Kuma alerts on the down and up
    edges.
  - **Per-change message** through the existing `notify()` (Mailrise), one
    short plain-language line per alert that appears or clears ("Laundry
    sensor lost", "Laundry sensor back"). This covers spec 13 step 3 "each
    appearance and each clearing", which a push monitor alone cannot (Q6).
- **Health.** `/health` on 8731 gains a `dls2` entry: seconds since the last
  step (stale after 30 s) and the link state. Only the step age counts toward
  the 503 that autoheal acts on; a link that is down never makes autoheal
  restart the container.
- **Logging.** Runtime and link events (session start and end with cause,
  backoff, config alerts, exceptions) go to stdout (container log, reaches
  Loki through Alloy with `container="<stack>-dls-presence-1"`,
  `compose_service="dls-presence"`) and to the Loki push sink below with
  `stream="runtime"` or `stream="link"`.

## 5. Shadow logger and how to read it

New module `dls2rt/shadowlog.py`. It pushes to Alloy's Loki push endpoint
(`DLS2_LOKI_URL`, the same `loki.source.api` the Control4 drivers use, which
keeps incoming timestamps). Each line carries its event time. On a push
failure lines are kept in a ring buffer of 5,000 lines and re-sent; lines
older than the buffer are dropped with a counter.

Labels (low cardinality; light ids and rooms go in the line, never in a
label): `job="dls2"`, `mode="shadow"|"live"`, and `stream`:

| `stream` | One line per | Line (logfmt) |
|---|---|---|
| `would` | would-be command (`shadow_log`) | `light= kind=SET\|CCT value= fade_ms= p=0\|1 transition= room= occupancy= actual=` |
| `writer` | light report (`writer_log`) | `light= level= src=dls\|scene\|unknown would=` (`would` only on a difference) |
| `decision` | room occupancy change, and once a minute per room | `room= occupancy= since= target= actual=<mean real level>` |
| `daylight` | daylight sample, once a minute per daylight room | `room= factor= lux= own_light= estimate=` |
| `sensor` | each adapter event, plus `radar_without_pir` when a radar onset finds no agreeing PIR (spec risk 16) | `sensor= input= value=` |
| `alert` | alert appears or clears | `alert= state=on\|off` |
| `runtime`, `link` | see section 4 | free text |

`room`, `occupancy`, `actual` and `target` come from the brain's state
(`brain.state.rooms[rid].occupancy`, `brain.volatile.latest_reports`,
`brain.daylight.factor`). These are read-only reads of core internals; keep
them in one module (`dls2rt/introspect.py`) so a later core accessor can
replace it (Q7).

**Reading it in Grafana (Loki):**

```
{job="dls2", stream="would"} | logfmt | room="living_room"
{job="dls2", stream="writer"} | logfmt | would != ""          # every difference from DLS
{job="dls2", stream="alert"}
{job="dls2", stream="sensor"} |= "radar_without_pir"
{job="dls2", stream=~"runtime|link"}
{job="control4-events"}                                       # c4-bridge: independent light history
{driver="dls-actuator"}                                       # actuator stream; must show no device commands
```

**Review tool.** `tools/dls-brain/shadow/fetch.py` (builder) pulls a time
range from the Loki query API into JSONL. `tests/judge_rt/shadow_judge.py`
(judge) judges that JSONL and writes a markdown report per evening, night and
morning. The would-be real level of each light is rebuilt from the `writer`
reports (start level) and the `would` commands (target, fade), the same way
the judge's S2 check does. Occupancy truth for S2 is the raw `sensor` stream
(PIR, presence, tracking), not the brain's own occupancy.

**Pass criteria for the shadow week** (spec 13 step 5, at least seven
evenings, nights and mornings, including one workday wake and one weekend):

1. No would-be command breaks S7 (automatic fade under 1000 ms).
2. No would-be command breaks S3 (drift step over max(1, 15%) or over 4
   points per 30 s).
3. No would-be drop breaks S2 while the raw sensors show a person.
4. Every `writer` difference is listed and explained: DLS curve differs by
   design, a real hand (spec risk 20), a scene, a sensor disagreement, or a
   brain fault. A brain fault is a fail until fixed and re-shadowed.
5. Every would-be walk-in leaves within 300 ms of its on-evidence (sensor
   stream time), and inside 23:00-07:00 not before the 60 s gate end.
6. No `SET` or `CCT` on the wire: the actuator stream shows no device command
   and c4-bridge shows no light change that DLS did not cause.
7. No state file written (shadow), no unhandled exception left open, no crash
   loop, at most 3 link sessions per day outside planned restarts (CHECK 1).
8. The old feed is unchanged: DLS's Loki stream shows the same OCC and
   PRESENCE cadence and no new errors.
9. Recorded, not judged: the daylight estimate per day (for thresholds,
   spec risk 3) and the `radar_without_pir` count (spec risk 16).

## 6. Old DLS feed and deployment

**Old feed.** Port 8730 (`OCC <roomKey>` and `PRESENCE`, HELLO snapshots,
resync) and port 8731 (`/health`, `/metrics`, `POST /arrival`) keep v1.6.7
behaviour. During step 5 the OCC lines still come from the old `RoomTracker`
and `rooms.json`, not from the brain: every room is owned by DLS in shadow,
and the old tracker is what DLS has been tuned against. The brain's
occupancy is logged only. (Spec 13 step 3 says the YAML replaces `rooms.json`
"at this step"; that is deferred to cutover, Q3.)

**Files to add or change** (builder):

| Path | What |
|---|---|
| `tools/dls-brain/dls2rt/__init__.py` | package |
| `tools/dls-brain/dls2rt/adapter.py` | section 2 |
| `tools/dls-brain/dls2rt/link.py` | section 3 |
| `tools/dls-brain/dls2rt/runtime.py` | section 4 |
| `tools/dls-brain/dls2rt/shadowlog.py`, `introspect.py` | section 5 |
| `tools/dls-brain/dls2rt/alerts.py` | Kuma push, per-change notify |
| `tools/dls-brain/dls2rt/probe.py` | section 3, probe |
| `tools/dls-brain/shadow/fetch.py` | Loki to JSONL |
| `tools/dls-brain/tests/rt/` | builder's own unit tests |
| `tools/dls-presence/dls_presence.py` | 2.0.0: watcher listener hook, `DLS2_ENABLE`, runtime thread, SIGTERM, `/health` entry; nothing else changes |
| `tools/dls-presence/test_dls_presence_200.py` | builder tests for the hook and the flag |
| `tools/dls-presence/Dockerfile` | `python:3.12-slim`, pinned `requirements.txt`, copies `dls-presence/*.py`, `dls-brain/dls/`, `dls-brain/dls2rt/`; build context `tools/`; runs as uid 1000 |
| `tools/dls-presence/requirements.txt` | exact pins: `aioesphomeapi` (the version running now), `life360`, `aiohttp`, `astral==3.2`, `PyYAML==6.0.4`, `tzdata` |
| `tools/dls-brain/STEP5-REPORT.md` | builder report, names the commit |

**Stack change** (main run, in the portainer-stacks clone, then
StackGitRedeploy of `automation-pollers`; never `docker compose` or a
recreate outside the stack; hold it if another worker is mid-job on a
service of that stack):

- `dls-presence` image: `python:3.12-slim` plus a `pip install` at every
  start becomes the local build `dls-presence:2.0.0`, built on `<host>` from a
  checkout of this repo at the step-5 commit (`docker build -f
  dls-presence/Dockerfile -t dls-presence:2.0.0 tools`). Keep the
  `diun.enable` label; pin the tag. The code bind mount of `<stack-dir>/
  dls-presence` to `/app` goes away; `rooms.json` and the brain config are
  mounted as files: `<stack-dir>/dls-presence/rooms.json` to
  `/config/rooms.json:ro` (`ROOMS_FILE`), `<stack-dir>/dls-presence/
  house.yaml` to `/config/house.yaml:ro`. The deployed `house.yaml` is the
  git file with `shadow: true`.
- `mem_limit` 192m to 256m (brain, astral, a second asyncio loop).
- The secrets env file and `envwrap.py` stay for the old variables.

**Environment variables** (names only; values in the 1Password Environment
"Portainer", pushed with `tools\sync-env.ps1 -Stack automation-pollers`, and
referenced in the compose as `${NAME:-}`):

| Name | Secret | Default | Use |
|---|---|---|---|
| `DLS2_ENABLE` | no | `0` | start the runtime thread |
| `DLS2_CONFIG` | no | `/config/house.yaml` | brain config |
| `DLS2_STATE_FILE` | no | `/data/dls2-state.json` | state file (not used in shadow) |
| `DLS2_SENSOR_HOSTS` | yes | none | JSON sensor id to host and API key |
| `DLS2_ACTUATOR_HOST` | yes | `EA1_HOST` | controller address |
| `DLS2_ACTUATOR_PORT` | no | `8732` | actuator port |
| `DLS2_TOKEN` | yes | none | actuator "Brain Token" (spec 9.1) |
| `DLS2_LOKI_URL` | no | none (stdout only) | Alloy Loki push endpoint |
| `DLS2_KUMA_PUSH_URL` | yes | none | Uptime Kuma push monitor |
| `DLS2_LOG_LEVEL` | no | `INFO` | runtime log level |

The Kuma push monitor is created once in Uptime Kuma (or by an AutoKuma
label if it supports push monitors; check before relying on it).

## 7. Hardware checks before shadow (owner OK needed)

All with the actuator installed and **Automation Off**. No light command is
sent in any of them.

0. **Install** (owner): import `dls-actuator` 0.3.0 build 4 into Composer;
   set "Brain Token" (same value as `DLS2_TOKEN`), "Brain Port" 8732, the
   Remote Log URL to the Alloy endpoint; leave Automation Off.
1. **CHECK 11**, read only: the load beacon in Loki
   (`{driver="dls-actuator"} |= "loaded version"`) shows `Lua 5.1`.
2. **CHECK 10**, connection only, run from ixhel with the probe: (a) the
   `CreateServer` result and "listening" status in the actuator log; (b) a
   second client that authenticates takes over and the first is closed; (c)
   an unauthenticated client is closed after 5 s; (d) the order of status
   edges against data, read from the actuator log during connect,
   disconnect and takeover.
3. **CHECK 1**: the probe holds one session at least 8 hours (overnight),
   PING 10 s and SNAP 60 s. Pass: no session end that the probe did not
   cause. Fail: build the polling fallback (section 3) before shadow.
4. Read along (free, from the probe log): the `R` lines give **CHECK 9**
   (format of variable 1300) for each colour lamp.

## 8. Composer change (owner OK needed)

Spec 13 step 5 (M2). On the Main Switch keypad (device 329), events 201-204
each already call DLS `ApplyScene` with ROOM `Downstairs` and SCENE Max,
Dinner, Evening or Off. Add to each event a second call: dls-actuator
`ApplyScene` with the same ROOM and SCENE. Leave the DLS call and the rest of
the event as they are. Before the change, read the four events with
openComposer and record which event carries which scene; after it, read them
again and press each button once while the brain is connected: one `S` line
per press in `{job="dls2", stream="link"}` (the link logs every `S` line), and DLS behaves as
before. This is a controller write; the main run asks the owner first.
Rollback: delete the four added calls.

## 9. Test plan: judge and builder

**Folders.** Neither side edits the other's folder.

| Owner | Folders and files |
|---|---|
| Judge | `tools/dls-brain/tests/judge_rt/**` (fakes, chaos, tests, `INTERFACE-RT.md`, `JUDGE-RT-REPORT.md`, `shadow_judge.py`, golden traces) |
| Builder | `tools/dls-brain/dls2rt/**`, `tools/dls-brain/tests/rt/**`, `tools/dls-brain/shadow/**`, `tools/dls-presence/**` (code, Dockerfile, requirements, `test_dls_presence_200.py`), `tools/dls-brain/STEP5-REPORT.md` |
| Nobody | `tools/dls-brain/dls/**`, `tools/dls-brain/tests/judge/**`, `drivers/dls-actuator/**`, `docs/dls2-brief.md` |

**Interface the judge tests against** (the judge writes it into
`INTERFACE-RT.md` first; a rename needs both sides):

- `dls2rt.link.ActuatorLink(host, port, token, *, timings, on_event, shadow)`
  with `async run()`, `async stop()`, `send(commands)`, `request_snap()`.
  `on_event` receives core event objects from `dls.brain`.
- `dls2rt.link.LinkTimings(ping_s=10, pong_timeout_s=5, snap_s=60,
  auth_timeout_s=5, backoff_s=(1, 2, 5, 10, 30))`, so tests can scale time.
- `dls2rt.adapter.SensorAdapter(config, sensor_hosts, emit)` with
  `on_state(host, object_id, value, unit)`, `on_up(host)`, `on_down(host)`,
  `on_missing(host, object_id)`.
- `dls2rt.runtime.Runtime(config_path, state_path, *, link_factory,
  sinks, clock, brain_factory=Brain)` with `async run()`, `async stop()`,
  `submit(event)` (thread-safe), `alerts` (current set).
- `dls2rt.shadowlog.MemorySink` (tests) and `LokiSink(url)`;
  `dls2rt.alerts.KumaPush(url, http=...)` with an injectable HTTP call.
- `clock` gives `now()` (aware datetime) and `monotonic()`; the runtime
  never calls `datetime.now` directly.

**The judge writes** (from the spec, not from the builder's code):

- `fake_esphome.py`: an injected `aioesphomeapi` module (the same pattern as
  the existing dls-presence tests): devices with entities and units, scripted
  state changes, missing states, disconnects and reconnects.
- `fake_actuator_tcp.py`: an asyncio TCP server on 127.0.0.1 that speaks
  protocol 1 as 0.3.0 does (AUTH, WATCH/WATCH+, SET/CCT with OK/ERR, SNAP,
  PING/PONG, `L`/`R`/`S`/`A` lines, `<n>` counter, bootId, 200-byte limit,
  Automation switch), reusing the light model of `tests/judge/
  judge_actuator.py` by import (read only).
- `chaos.py` knobs on that server: drop, delay, duplicate and reorder `L`
  lines; split lines across TCP writes; close the socket mid-SNAP; stop
  answering PING; change bootId; jump `<n>`; answer `ERR BUSY`, `ERR OFF`,
  `ERR LIGHT`; refuse AUTH; accept and never answer.
- Tests (names indicative):
  - RT-01 AUTH, `A` line, WATCH split into lines of 40 ids or fewer and 200
    bytes or fewer, one line at a time.
  - RT-02 first SNAP of each session is `reconcile=True`; periodic and gap
    SNAPs are `False`; a bootId change is not a gap.
  - RT-03 PONG timeout, close, refused AUTH, oversize line: one
    `LinkDownEvent` per session; backoff 1, 2, 5, 10, 30, 30 s; reset after a
    long session.
  - RT-04 `OK <seq>`/`ERR <seq> <reason>` become `AckEvent`s; WATCH and AUTH
    answers never do; a bare `ERR` outside WATCH is not delivered.
  - RT-05 `snapshot_requested` after `A on` is answered by a SNAP within 1 s,
    and the `A on` walk-in follows it (the R4 adjudication rule end to end).
  - RT-06 shadow: no `SET` or `CCT` byte reaches the server in any run,
    chaos included; would-be lines reach the sink.
  - RT-07 sensor disconnect: one `SensorLostEvent`; reconnect: a full
    `SensorEvent` set before the next tick; unknown entities ignored; lux
    from the `lx` entity, changes under 0.1 lx not sent.
  - RT-08 `next_deadline`: a night gate end between ticks is stepped within
    50 ms of the deadline (wall clock, scaled timings).
  - RT-09 a brain that raises inside `step` (injected): alert, loop runs on,
    commands of later steps still sent.
  - RT-10 SIGTERM: `save()` called once (live), never in shadow; exit within
    5 s.
  - RT-11 alerts: Kuma `down` on the first alert, `up` when the set empties;
    one notify per appearance and per clearing.
  - RT-12 old feed: with `DLS2_ENABLE=0` and `=1`, the 8730 lines for a
    scripted sensor day are identical to v1.6.7's (golden trace recorded from
    the 1.6.7 code at 7acf086); `/health`, `/metrics` and `/arrival` keep
    their answers; a runtime crash does not stop OCC lines.
  - RT-13 chaos soak: 30 scaled minutes of random faults; invariants: no
    `SET`/`CCT` while Automation is off or between a `LinkDownEvent` and the
    next reconcile SNAP; no unhandled exception; `shadow_log` and
    `writer_log` stay drained.
  - RT-14 `shadow_judge.py` self-test: it catches an S7 fade, an S3 jump and
    an S2 drop planted in a JSONL trace, and passes a clean one.
- The judge reports which tests are red on the builder's first commit and
  why, then adjudicates failures against the spec (as in rounds 3 and 4).

**The builder writes** unit tests for its own parsing and state machines
(line parser, `<n>` tracking, backoff, WATCH chunking, adapter mapping, Loki
batching, Kuma push), runs `tests/judge`, `tests/judge_rt`, `tests/rt` and
the dls-presence tests, and records the commit and results in
`STEP5-REPORT.md`. The full `tests/judge` suite must stay green.

## 10. Build phases

1. **Judge first, builder in parallel.** Judge writes `INTERFACE-RT.md`,
   fakes and RT tests (red). Builder writes `dls2rt`, the dls-presence hook,
   Dockerfile and pins.
2. **Adjudication and review.** Judge runs everything on the builder's
   commit; an Opus review of the diff; fixes; check_public; push.
3. **Hardware checks** (section 7) after the owner's OK: install, CHECK 11,
   10, 1 (overnight). Polling fallback only if CHECK 1 fails.
4. **Deploy shadow** (main run): image build, stack change, 1Password
   variables, StackGitRedeploy, `shadow: true`. Composer keypad change
   (section 8) after the owner's OK.
5. **Shadow week**, then the shadow review against section 5. Pass leads to
   step 6 (cutover, Laundry first).

## 11. Open questions for the owner or the spec

- **Q1** Sensor hosts: `DLS2_SENSOR_HOSTS` in 1Password (proposed), or a
  private copy of `house.yaml` on `<host>` with real hosts?
- **Q2** Lux entity: spec 10 has no `lux:` sensor key. Proposed rule: the one
  `lx` sensor entity of the device. Write it into the spec.
- **Q3** Spec 13 step 3 says the YAML replaces `rooms.json` "at this step";
  this plan keeps `rooms.json` and the old tracker for the 8730 feed until
  cutover. Confirm.
- **Q4** The live `rooms.json` still has `applyStatic: true` on the living
  room (the old night rule presses the EPP static apply buttons). The owner
  said on 2026-12-02 that dls-presence should not set radar ranges. Keep it
  for the old feed during shadow, or drop it now?
- **Q5** FP300: no Zigbee or Matter source exists yet and the v7 sensor
  schema assumes an ESPHome host. Stub in step 5; a source key in spec v8?
- **Q6** Alerts: Kuma push for up/down plus a Mailrise message per change
  (proposed), or Kuma only?
- **Q7** Per-decision shadow data (occupancy, target, actual) is read from
  core internals. Accept, or add a small read-only core accessor in a core
  round before the shadow week?
