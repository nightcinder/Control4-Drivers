# Runtime judge interface (tests/judge_rt)

The runtime judge (step 5, `STEP5-PLAN.md` section 9) tests `dls2rt` and the
`dls_presence.py` 2.0.0 hooks only through the names below. The builder
implements them; no judge file needs editing. A rename needs both sides (the
owner decides). Module names match the plan.

The judge checks behaviour against scripted ground truth: what the fake
actuator server received on the wire and when, what the fake ESPHome devices
sent, what the injected HTTP and notify calls received. It never reads the
runtime's own state to decide a pass, except the published `alerts` sets.

Tests import `dls2rt` lazily, inside each test. A missing module or name fails
that test with `dls2rt.<module> is not importable` or `... has no <name>`; the
suite always collects.

Open questions settled as the builder settles them (the owner may revise):
Q1 sensor hosts come from `DLS2_SENSOR_HOSTS`; Q2 lux is the device's single
`lx` sensor entity; Q3 `rooms.json` and the old tracker keep feeding 8730
until cutover; Q5 FP300 is a stub source; Q6 Kuma push plus one Mailrise
message per alert change; Q7 the shadow logger may read core internals
(`dls2rt/introspect.py`), no core accessor this round.

## `dls2rt.link`

```python
LinkTimings(ping_s=10, pong_timeout_s=5, snap_s=60, auth_timeout_s=5,
            backoff_s=(1, 2, 5, 10, 30), backoff_reset_s=60,
            unreachable_alert_s=600)
```

A dataclass (keyword construction). `backoff_s` is used in order and its last
value repeats (1, 2, 5, 10, 30, 30, ...). `backoff_reset_s`: a session that
lasted at least this long resets the backoff to its first value.
`unreachable_alert_s`: no session for this long raises `DLS2 actuator
unreachable`. Tests scale all values down (0.05 s to 3 s).

```python
ActuatorLink(host, port, token, *, watch_ids, timings, on_event, shadow, log=None)
```

| Member | Contract |
|---|---|
| `async run()` | Runs sessions until `stop()`: connect, `AUTH <token> 1`, `WATCH`/`WATCH+` (one line at a time, each waits for its `OK`/`ERR`), reconcile `SNAP`, then `PING` every `ping_s` and periodic `SNAP` every `snap_s`. Never raises out except `CancelledError`. |
| `async stop()` | Ends the session (closes the socket) and makes `run()` return. |
| `send(commands)` | Writes each `dls.sender.Command` as `SET <seq> <id> <value> <fade_ms>` or `CCT <seq> <id> <value> <fade_ms>`, with ` P` appended when `priority`. In the order given. Dropped while no session is up. **Never writes `SET` or `CCT` when `shadow` is true.** Synchronous, callable from the loop's thread. |
| `request_snap()` | Sends `SNAP` at once unless one is in flight (then merged into it). Delivered as `SnapEvent(reports, reconcile=False)` unless it is the first SNAP of the session. |
| `alerts` | Set (or list) of strings active now: `actuator refused AUTH`, `DLS2 actuator unreachable`. |
| `connected` | `True` while a session is authenticated. |

`on_event(event)` is called synchronously from the link's loop with events
from `dls.brain`: `AutomationEvent`, `SnapEvent` (+ one `RangeEvent` per `R`
line of that SNAP), `LightReportEvent`, `RangeEvent`, `SceneEvent`,
`AckEvent`, `LinkDownEvent`. Rules the judge checks: the first SNAP of each
session has `reconcile=True`, every other `False`; `OK <seq>` gives
`AckEvent(seq, True, None)`, `ERR <seq> <reason>` gives `AckEvent(seq, False,
reason)`; the AUTH answer, WATCH answers and a bare `ERR` never give an
`AckEvent`; exactly one `LinkDownEvent` per ended session (socket close by
either side, PONG timeout, `ERR AUTH`, WATCH `ERR`, an incoming line over 200
bytes, reader exception); a `<n>` jump of more than 1 within one `bootId`
sends a `SNAP`; a new `bootId` is not a gap.

## `dls2rt.adapter`

```python
SensorAdapter(config, sensor_hosts, emit)
```

`config` is a `dls.config.HouseConfig`; `sensor_hosts` is the parsed
`DLS2_SENSOR_HOSTS` JSON (`{"bar_epp": {"host": "...", "key": ""}}`); `emit`
is called with one core event per call.

| Member | Contract |
|---|---|
| `on_state(host, object_id, value, unit)` | A state from the watcher. `value` is a bool for binary sensors, a float for sensors, `None` for unknown. For the sensor whose real host is `host`: the entity named `presence`/`pir`/`track` in the config gives `SensorEvent(sid, occupancy=v)` / `(pir=v)` / `(track=v)` with only that field set, on change. The device's single entity with `unit == "lx"` gives `SensorEvent(sid, lux=x)` when it moved 0.1 lx or more since the last sent value. Any other entity, and any host that is not a configured sensor's real host, is ignored. |
| `on_up(host)` | A new API connection. The next value of each named input (presence, PIR, track, lux) after it is emitted even if unchanged (full state on reconnect). |
| `on_down(host)` | `SensorLostEvent(sid)` once per connection loss (a second `on_down` without an `on_up` sends nothing). |
| `on_missing(host, object_id)` | A named entity reported "missing state": `SensorLostEvent(sid)` once. |
| `hosts` | `{sensor_id: real_host}` after placeholder replacement. |
| `alerts` | Set (or list) of strings: names each sensor with no host entry; names a device with more than one `lx` entity. |

## `dls2rt.runtime`

```python
Runtime(config_path, state_path, *, link_factory, sinks, clock,
        brain_factory=Brain, kuma=None, notify=None)
```

- `link_factory(*, watch_ids, on_event, shadow)` returns an object with the
  `ActuatorLink` members `run`, `stop`, `send`, `request_snap`, `alerts`,
  `connected`. The runtime passes `config.watched_light_ids`, its own event
  intake, and `config.shadow`. The runtime starts `link.run()` as a task in
  its own loop.
- `brain_factory(config, state_path=...)` (no state file) and
  `brain_factory.from_state_file(config, state_path, restarted_at=now)`
  (file exists), exactly as `dls.brain.Brain`.
- `sinks`: objects with `emit(labels: dict, time: datetime, line: str)`.
- `clock`: object with `now()` (aware datetime) and `monotonic()` (float s).
  The runtime never calls `datetime.now` or `time.monotonic` itself.
- `kuma`: a `dls2rt.alerts.KumaPush` or `None`. `notify(subject, body)`:
  callable or `None`; one call per alert that appears and one per alert that
  clears.

| Member | Contract |
|---|---|
| `async run()` | Loads the config, builds the brain, starts the link, loops until stopped. Steps the brain at every whole second, at once when an event arrives, and at `brain.next_deadline()` (within 50 ms). After each step: `link.send(commands)`; `link.request_snap()` when `brain.snapshot_requested`; drains `brain.shadow_log` and `brain.writer_log` (both left empty); updates `alerts`, `kuma.report(...)`, `notify`. An exception from `step` raises the alert `DLS2 step failed: <ExceptionType>` and the loop goes on; ten in a row rebuild the brain through `brain_factory`. |
| `async stop()` | Live (`shadow: false`): calls `brain.save()` once; shadow: never. Stops the link. `run()` returns within 5 s. |
| `request_stop()` | Thread-safe form of `stop()` (what the SIGTERM handler calls). |
| `submit(event)` | Thread-safe: queues a core event and wakes the loop. |
| `alerts` | Set (or list) of strings: the brain's alerts plus the runtime's and the link's. |

## `dls2rt.shadowlog`

`MemorySink()` with `records`: a list of dicts `{"labels": dict, "time":
datetime, "line": str}` in emit order. `LokiSink(url)` has the same `emit`.
Labels: `job="dls2"`, `mode="shadow"|"live"`, `stream` (plan section 5).
`stream="would"` lines are logfmt with at least `light=`, `kind=`, `value=`,
`fade_ms=`.

## `dls2rt.alerts`

```python
KumaPush(url, *, http, interval_s=60.0)
KumaPush.report(alerts, monotonic)
```

`http(full_url)` is called for each push; the URL carries the query
`status=up&msg=OK` or `status=down&msg=<alerts joined by "; ">` (URL-encoded).
`report` pushes `down` at once when the set turns non-empty, `up` at once when
it turns empty, and repeats the current status every `interval_s` otherwise.

## `dls_presence.py` 2.0.0

| Name | Contract |
|---|---|
| `VERSION` | `"2.0.0"` |
| `EsphomeWatcher.listeners` | A list. Each item has the four `SensorAdapter` methods; the watcher calls `on_up(host)` after `subscribe_states` is set up on a new connection, `on_state(host, object_id, value, unit)` for every binary sensor and every `lx` sensor state (`value=None` for a missing state), `on_missing(host, object_id)` for a missing state, `on_down(host)` on disconnect. An exception from a listener is caught and logged; `EsphomeWatcher.state` is updated as in 1.6.7 either way. |
| `EsphomeWatcher.add_device(host, key="")` | Adds a host that no `rooms.json` room uses (a brain-only sensor such as `bedroom_epp`): it gets an entry in `devs` like a `rooms.json` host, so `start()` (and the judge, through `_device_loop(host, devs[host])`) runs its device loop. Its states go to the listeners only. |
| `EsphomeWatcher._device_loop(host, dev)` | Unchanged 1.6.7 coroutine name and arguments; the judge runs it directly with the fake `aioesphomeapi` module. |
| `start_dls2(esp=None, robot=None)` | Reads the `DLS2_*` environment **at call time**. `DLS2_ENABLE` unset or `0`: returns `None`, opens no socket, starts no thread. `1`: starts the runtime thread and returns a handle with `runtime`, `thread` and `stop(timeout=5)`. |
| `dls2_submit(event)` | Module-level function: hands a core event to the running runtime; a no-op when none runs. `POST /arrival` calls it with `ArrivalTriggerEvent()` (looked up as a module global, so a test can replace it). |
| SIGTERM | `main()` installs a `signal.SIGTERM` handler that calls the handle's stop. |

With `DLS2_ENABLE` unset, `0` or `1`, the `Poller` (8730 lines and notify
subjects), `metrics_text()` (apart from the version label), `GET /health` and
`POST /arrival` answer as 1.6.7 does for the same inputs. The golden trace is
`golden/v167_feed.json`, recorded from the 1.6.7 code at 7acf086 by
`record_golden.py`.

## Shadow trace JSONL (`shadow/fetch.py` output, read by `shadow_judge.py`)

One JSON object per line: `{"ts": "<ISO 8601 with UTC offset>", "stream":
"<stream label>", "mode": "shadow"|"live", "line": "<logfmt line>"}`. The
judge parses `line` as logfmt (`key=value`, values without spaces, or
double-quoted).

## Adjudication 1 changes (builder round 3, 03f2568)

- `DLS2_SHADOW_ONLY` (unset or `1`): `start_dls2()` returns `None` for a config without
  `shadow: true`; `0` permits live. The judge's conftest sets `0` for every test;
  `test_rt_guard.py` checks the default.
- Lux threshold: 1 lx from the last sent value (was 0.1 lx).
- `LinkDownEvent`: exactly one per session that reached its reconcile SNAP. A session that ended
  before it may send none, provided it delivered no `AutomationEvent`, `SnapEvent` or `AckEvent`
  (the brain's Automation state must be off before every new connection).
- `dls_presence._dls2`: the running runtime or `None`; `POST /arrival` submits
  `ArrivalTriggerEvent` only while it is set.
- Mailrise: a clearing message may wait for the 10-minute per-alert cooldown; `Runtime.alerts`
  and the Kuma `up` push still change at once.

## Adjudication 2 changes (builder round 4, 217e30a)

- `SensorAdapter(config, sensor_hosts, emit, *, monotonic=..., track_distance_m=0.3,
  track_window_s=60)` and `on_tick(host)` (the watcher calls it once a second). LD2450 target
  entities are `target_<1-3>_x`, `target_<1-3>_y` (unit `mm`, `cm` or `m`) and
  `target_<1-3>_speed`. `track=True` only when one target slot moved more than
  `track_distance_m` within `track_window_s`; a still tracked target is `occupancy=True`.
- Actuator boot-id change: the reconcile `SnapEvent` is delivered only after two consecutive
  complete SNAPs agree (about 1 s apart), or after the third SNAP with an alert naming the
  unstable levels after reboot. A first start needs one SNAP.
- After ten failed steps the runtime closes the link and rebuilds after 30 s; `stop()` cuts the
  wait short.
- `start_dls2()` returns `None` on any exception during DLS 2 start.
- The runtime's own link (no `link_factory`) logs `l_lines_per_minute=<n>` on the `link` stream
  every 60 s, idle minutes included.
