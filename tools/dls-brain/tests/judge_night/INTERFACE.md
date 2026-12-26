# Night rewrite judge interface

The v4.4 judge drives the pure core and the DLS 2 brain with scripted clocks, sensor inputs, phone events and simulated Control4 feedback. It checks public occupancy events, alerts, actuator commands and diagnostic logs. Scripted inputs provide the expected behavior for J21–J31. Earlier replay cases use recorded sensor changes. J15 is withdrawn.

## Pure core

Import these names from `dls.presence_core`:

| Name | Interface used by the judge |
|---|---|
| `SensorSpec` | `SensorSpec(sensor_id, sensor_class, pir, presence)`. Entity names are object IDs. PIR is `None` for `nopos-nopir`. |
| `RoomSpec` | `RoomSpec(room_id, sensors)`. Sensors are a tuple of declared IDs. |
| `PresenceCore` | `PresenceCore(rooms, sensors)`, with lists of the specs above. |
| `RoomVerdict` | `core.verdict(room_id)` exposes `mode` (`sensor` or `fallback`), `occupied` and `reason`. |
| `Edge` | An emitted edge exposes `room`, `kind` (`on`, `release`, `to_fallback`, `to_sensor`), `reason` and `t`. |
| Alerts | `core.alerts` is the current collection of active alert strings. |

Input calls return the edges emitted by that call. The clock is nondecreasing elapsed seconds (represented by epoch seconds in the fixtures).

- `on_link(sensor, up, entities, t)`. A known inventory is a set of binary object IDs. `None` represents a down link or an inventory that has yet to arrive.
- `on_binary(sensor, entity, value, t)`. Values are `True`, `False` and `None`. The first value for each declared entity starts its baseline after every connect. A declared entity that goes unknown makes that sensor down.
- `start(rooms_lit, t)`. Call once after collecting the startup snapshot and available sensor baselines. The mapping holds real light-on flags. An unconnected sensor starts its grace here.
- `tick(t)`. Advance the three-minute sensor fault grace.

Core tests cover effects observable at this boundary. The DLS 2 cases check what reconnect and fallback do to actual levels and schedules.

## DLS 2

### Configuration and runtime

- `dls.config.load_config_dict(document, location=LocationConfig(...))` loads the fixture house document. Fixtures supply a fictional location, declared sensor classes and named lights. J36 exercises the actual whole-house live guard and rejects the removed per-room key. J39 loads the shipped house.yaml directly and runs it through the actual runtime loader with a fake actuator. Sensor rooms can omit `hours`.
- `dls.config.ConfigError` reports malformed top-level mappings. A refused sensor or room can use the existing scoped refusal path through `HouseConfig.alerts`. Removed keys have a diagnostic naming the key and its removal. A valid room without `hours` loads with `RoomConfig.hours is None`.
- `dls2rt.runtime.Runtime.from_env(notify=callback)` logs and ignores the four removed environment variables. J14 constructs the runtime without starting its threads or connecting to hardware.
- The J18 shadow case runs `Runtime.run()` with an injected clock, fake actuator link and in-memory log sink. It replaces `dls2rt.weather.fetch(location)` with a fixture that returns one scripted `OutdoorEstimateEvent`. The real runtime must fetch that sample and deliver it to the real brain with or without `outdoor_estimate` thresholds. The shadow `daylight` stream must include the four named radiation values and their derived outdoor lux together. The shadow `would` stream must show the solar walk-in level without thresholds and the estimate-based level with thresholds. The fixture supplies no room lux and makes no network requests.

### ESPHome adapter

Use `dls2rt.adapter.SensorAdapter(config, sensor_hosts, emit, alert=callback, monotonic=clock)`. The host mapping uses `{sensor_id: {"host": host}}`. The harness forwards every object passed to `emit(event)` directly to `Brain.step`.

- `on_up(host)` starts a connection.
- `on_entities(host, binary_ids, lux_ids)` reports the inventory. A test can deliver the first state before this call.
- `on_state(host, object_id, value, unit)` sends a binary state with `unit=None` or a room lux measurement with `unit="lx"`. A declared binary value of `None` represents ESPHome unknown.
- `on_down(host)` drops the connection.
- `adapter.alerts` exposes active alerts. The `alert(message, active)` callback publishes changes. The two tested alerts are `presence_sensor_down{sensor=<id>}` and `presence_capability_missing{sensor=<id>}`.
- `adapter.metrics_text()` provides the DLS 2 read-only sensor metrics view. J11 scrapes it 100 times and checks stable output, a single capability alert, and an unchanged fallback deadline.

### Brain, Control4 feedback and weather

- Create `dls.brain.Brain(config=config, state_path=path_or_none)`. Drive it with `step(now, events)`, using aware UTC datetimes. It returns actuator commands. The harness reads `brain.alerts` and the public append-only `brain.occupancy_events`. An event has `time`, `room_id`, `state`, `reason` and `edge` (a core edge kind or `None`). Publish changes in reason as well as changes in state.
- Use existing `AutomationEvent(enabled)`, `RangeEvent(light_id, min_k, max_k)`, `SnapEvent(reports)`, `LightReportEvent(report)`, `AckEvent(seq, ok, reason)`, `PhoneEvent(phone_id, home)`, `RobotEvent(room_id, active)` and `SceneEvent(room_key, scene_name)` inputs. The first SNAP contains the physical sim readings. A light's `level=None` is the protocol's unavailable report. For restart, use `brain.save()`, then `Brain.from_state_file(config, path, restarted_at=now)` and a new boot SNAP and sensor baselines.
- `dls.brain.ArrivalTriggerEvent()` is the public brain input emitted by the DLS 2 `/arrival` route. J19 injects that input and uses an assumed room's light to observe effective Home. It also checks the separate after-dark arrival light. HTTP transport, shortcut routing and two-client cutover are port checks in §10.1.
- `dls.brain.OutdoorEstimateEvent(measured_at, shortwave_radiation, direct_radiation, diffuse_radiation, direct_normal_irradiance)` is the input at the Open-Meteo fetch boundary. Radiation values are W/m² and the sample time is aware. The judge supplies raw readings and judges the resulting delivered level. The implementation chooses the fetch transport and cadence.
- The existing `tests/judge/judge_actuator.py` mock receives returned commands and feeds reports and ACKs back. Tests use command time, light ID, level, fade duration, priority and the simulated physical level. J1, J2 and J7 check the published edge within 0.5 s and the first delivered light command within 2 s when the light needs to rise.
- J16 delivers the boot SNAP with a lit room and no sensor data. The first baseline arrives 3 s later. A clear baseline starts the 30 s vacancy fade without waiting for the 20 min off delay. A present baseline continues the lit period with no new edge or command and no prior `people` verdict. The existing never-connected case still checks fallback at 3 min.
- J16 creates a hold through a physical dimmer report or `SceneEvent` before the room clears. The off delay expires while the brain is down. The first tick after restart starts the 30 s vacancy fade. After the restore window, a fresh PIR rise reaches the normal target.
- The same-step Away regression aligns the 3 min sensor grace with the 5 min Away debounce. The assumed room's off command confirms the Away edge. The sensor room enters fallback on the same tick and stays dark.

### J21 restart recovery

The judge creates state through sensor input, scene or hand feedback, and the ordinary `Brain.save()` path. It advances the injected clock across downtime without a brain tick, then supplies a physical SNAP and the current sensor baselines. The unreadable-file case writes malformed JSON before loading. The assertions cover the original Dinner deadline, expiry while down, dark SNAPs with and without presence and a lit SNAP with presence, each with a prior hand hold, and the 30 s sensor ceiling with and without saved fallback.

The shadow lifecycle case starts `Runtime.run()` with an injected clock, fake link, weather stub and `MemorySink`. A scripted link worker failure forces the real runtime to rebuild its brain. The cold boot starts the brain in a separate Python process with the same state path. The tests inspect emitted `would` commands and check that shadow creates no state file. The reconnect case sends `LinkDownEvent`, `AutomationEvent(True)` and a reconcile SNAP with physical zero after a virtual 60% walk-in. At the next curve change, the normal drift step is 62% with or without the reconnect.

### J22–J29 curtain decisions

`test_curtains.py` uses the established Python events below. Section 7.7 defines the wire framing. `test_curtain_link.py` checks that framing through the production runtime and link.

| Boundary | Judge interface |
|---|---|
| Config | Pass the spec's top-level `curtains` mapping to `load_config_dict`. Keys name the Control4 devices. The fixture assigns placeholder `id` 101. For the round-3 loader, the fixture retries without `id` only on the specific unknown-key diagnostic. J31 still requires `CWATCH 101` and `CUR` addressed to 101 on the wire. |
| Automation | Pass `AutomationEvent(enabled)` and `CurtainAutomationEvent(enabled)` to `Brain.step`. The fixture leaves Curtain Automation untouched when it checks the default. |
| Feedback | Pass `CurtainReportEvent(curtain, level)` at the step time. Startup feedback gives the reported baseline. The fixture also supplies an ordinary startup SNAP. |
| Weather and time | Pass `OutdoorEstimateEvent` with scripted DNI and sample time. Use the fixture's location and aware clock. The schedule oracle uses Astral sunrise and sunset. Glare oracles use fixed times, radiation values and expected outputs. J33 covers missing and stale data. The schedule runs while weather is absent and a stale reading freezes glare. |
| Queue and receipts | Read returned commands through `kind`, `curtain`, `seq`, and `value` for `SET_POSITION`. The fake actuator posts `CurtainSentEvent(seq)` at the scripted send time. J27 restarts before and after that receipt. J29 withholds receipts, turns the switch Off with a command pending and sends a late receipt for the canceled sequence. |
| Observability | `BrainLog.step` emits `curtain` records keyed by `curtain`. J23 reads applied `dni` and `glare_index`. J25 checks `hand_move`. J26 reads would-be command records with `would=1`, `kind` and `value`. J29 checks the rejected `CL` diagnostics and the surviving baseline in the periodic `reading` record. |
| Restart | Load through `Brain.from_state_file` when the file exists. Check silence or the resulting command, including an equal saved target after an expired hold. J33 runs `Runtime.run()` and forces a link worker failure to rebuild the brain in the same process. The rebuilt brain uses the last reading and its prior glare state. |

The shadow cases inspect published logs and require an empty actuator queue.

### J29, J30 and J31 curtain wire protocol

- For J29(d–e) and J31, a scripted peer replaces the stream transport used by `Runtime.run()`. The production link owns framing, authentication, watch setup, receipt handling and reconnect. The peer supplies distinct `CWATCH` and `SNAP` levels so the judge can verify the SNAP baseline. Scene markers synchronize preceding wire input with a brain step.
- J29 sends `ERR <seq> COFF` with a command outstanding. It checks for a fresh sequence before the two-minute expiry. The peer sends `CL` levels `120`, `-5` and `x` in independent sessions and the judge checks diagnostics, the physical baseline and the next glare command.
- J31 exercises `C on` and `C off`, `CWATCH`, `CUR`, `OK`, unsolicited `CL` and `CL` in `SNAP`. The capable peer disconnects with an unreceipted `CUR`. Its replacement must receive a new watch request and a newly issued command. The legacy peer omits `C` across two authenticated sessions. The judge checks wire silence for curtains, the brain's command output and one diagnostic per session.
- J30 loads `drivers/dls-actuator` in c4sim. The simulator supplies two curtain proxy levels, one light and placeholder IDs 101–103. Blind proxy variable 1004 is Level and 1001 is Fully Closed. The test expects `CL` only for Level, with `-` for level -1. The light still uses 1001 for its own level. The judge inspects property changes, proxy sends, command timing and the actuator's wire output.

### J32?J43 scenarios

- J32 scripts static presence, an off hold, vacancy, PIR return, Away, a cold start, fallback and a weekend. It checks the wake clock, physical brightness, fade duration and the transition back to the normal curve.
- J33 drives the schedule through dawn and dusk with no weather. It supplies late, stale and fresh samples, preserves saved glare across a cold restart and checks both the sample and glare through a runtime rebuild.
- J34 injects a stalled curtain, an expired command, a missing proxy ID, a refused watch and an old peer. The observations are the public alerts, named diagnostic output and wire commands.
- J35 scripts fall and rise in the curve after leaving a room. The fake light's history checks that dusk cannot switch on a dark light or raise a lit light during the off delay, and that a falling target still drifts down.
- J36 uses the real config loader, runtime guard and link. J39 also checks the exact committed configuration, including both curtain schedules, named lights, the Living Room fallback hours and the away lamp.
- J37 feeds `V on`, `V off` or no `V` through the production link. The fake wire observes `SET` levels at the hours start, the usual off time and the offset off time. Both the assumed room and sensor fallback use the same day offset. The Lua DLS 1 test hook verifies the five checked-in golden dates.
- J38 loads the real SwitchBot curtain driver alongside the real actuator. A scripted cloud supplies position and moving status. The test checks timestamped proxy notifications and the corresponding actuator wire messages. J25 uses that fixture for actual SwitchBot feedback.
- J40 exercises light timeouts, refused commands, a physical write, malformed config and a curtain receipt. It checks names in alerts and logs and keeps the IDs in the protocol.
- J41 streams link-up and each declared sensor reading in separate steps. It checks the exact return edge and physical vacancy fade, and the sensor stays down if a declared reading never arrives.
- J42 inspects the state file at the scene hold and departure edges. It simulates a crash without calling `save()` and checks the physical light after restart through the original expiry. Shadow never writes the file.
- J43 uses the shipped bedroom profile and daylight block with scripted Bedroom EPP readings and a fictional light. It checks bright and dark walk-ins, nighttime, upward drift as lux falls and both missing-lux fallbacks.

The fixture `switchbot-actuator-trace.csv.fixture` stores `scenario,elapsed_ms,level`. The elapsed time is relative to the driver command or scripted input. A level of `-` means unknown. The fixture `dls1-vacation-offsets.csv.fixture` stores `date,offset_minutes`, where the date is local to the house.

## Replay and baseline

`fixtures/synthetic-presence-replay.csv.fixture` holds invented synthetic state changes as `ts,sensor,entity,value` (replacing the removed home recording). Timestamps without an offset are local Eastern time. The harness takes carry-in values from earlier rows and holds each value until its next row. Events retain their timestamps and order.

On `ce217d0`, the standalone core, public occupancy edge stream and weather event are absent. The harness uses the existing DLS 2 API as the baseline for both pytest labels, with a v8-compatible input document. The baseline rig reads published runtime decision logs and delivered commands. It supplies no synthetic core edges, reasons or weather data. On a tree with `dls.presence_core`, the `core` label runs the pure implementation and the `dls2` label uses the v4.2 inputs directly.

Behavior fixtures use the current spec shape. A v4.3-only test bridge bypasses the legacy room gate and translates the fixture light syntax so earlier behavior can run on the baseline. J36 and J39 bypass the room bridge. J39 and the J40 loader cases use the actual config shape without translation.

## Run from the repository root

```powershell
$env:PYTHONDONTWRITEBYTECODE = '1'
$judgeTemp = Join-Path $env:TEMP ('night-judge-' + [guid]::NewGuid().ToString('N'))
python -m pytest tools/dls-brain/tests/judge_night -q -p no:cacheprovider --basetemp=$judgeTemp
```

Run the old brain suite from `tools/dls-brain`.

```powershell
python -m pytest tests --ignore=tests/judge_night -q -p no:cacheprovider
```

Run c4sim from the repository root. Use `TZ=EST5EDT` on Windows and `TZ=America/New_York` on Linux for the DLS 1 golden dates.

```powershell
$env:TZ = 'EST5EDT'
python tools/c4sim/run.py test actuator_curtain_protocol
python tools/c4sim/run.py test switchbot_actuator_real_sequence
python tools/c4sim/run.py test dls_vacation
python tools/c4sim/run.py test all
python tools/check_public.py
```
