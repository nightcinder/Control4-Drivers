# Night rewrite judge interface

The v4.3 judge drives the pure core and the DLS 2 brain with scripted clocks, sensor inputs, phone events and simulated Control4 feedback. It checks public occupancy events, alerts, actuator commands and diagnostic logs. Scripted inputs provide the expected behavior for J21–J27. Earlier replay cases use recorded sensor changes. J15 is withdrawn.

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

- `dls.config.load_config_dict(document, location=LocationConfig(...))` loads the v4.2 house document. The judge supplies a fictional location, declared sensor classes and explicit `owner: brain`. Sensor rooms can omit `hours`.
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

The judge creates state through sensor input, scene or hand feedback, and the ordinary `Brain.save()` path. It advances the injected clock across downtime without a brain tick, then supplies a physical SNAP and the current sensor baselines. The unreadable-file case writes malformed JSON before loading. The assertions cover the original Dinner deadline, expiry while down, dark and present SNAPs with prior hand holds, and the 30 s sensor ceiling with and without saved fallback.

The shadow lifecycle case starts `Runtime.run()` with an injected clock, fake link, weather stub and `MemorySink`. A scripted link worker failure forces the real runtime to rebuild its brain. The cold boot starts the brain in a separate Python process with the same state path. The tests inspect emitted `would` commands and check that shadow creates no state file. The reconnect case sends `LinkDownEvent`, `AutomationEvent(True)` and a reconcile SNAP with physical zero after a virtual 60% walk-in. At the next curve change, the normal drift step is 62% with or without the reconnect.

### J22–J27 curtains

The spec defines curtain behavior and leaves Python event names and wire framing open. The judge uses the following proposed public adapter boundary in `test_curtains.py`. If the product chooses different names, adapt the bridge there and keep the scenarios and expected outputs.

| Boundary | Judge interface |
|---|---|
| Config | Pass the spec's top-level `curtains` mapping to `load_config_dict`. Keys name the Control4 devices. |
| Automation | Pass `AutomationEvent(enabled)` and `CurtainAutomationEvent(enabled)` to `Brain.step`. The fixture leaves Curtain Automation untouched when it checks the default. |
| Feedback | Pass `CurtainReportEvent(curtain, level)` at the step time. Startup feedback gives the reported baseline. The fixture also supplies an ordinary startup SNAP. |
| Weather and time | Pass `OutdoorEstimateEvent` with scripted DNI and sample time. Use the fixture's location and aware clock. The schedule oracle uses Astral sunrise and sunset. Glare oracles use fixed times, radiation values and expected outputs. |
| Queue | Read returned commands through `kind`, `curtain`, `seq`, and `value` for `SET_POSITION`. The fake actuator posts `CurtainSentEvent(seq)` at the actual scripted send time. J27 holds a command in the queue and restarts before and after that receipt. |
| Observability | `BrainLog.step` emits `curtain` records keyed by `curtain`. J24 reads applied `dni` and `glare_index`. J26 reads would-be command records with `would=1`, `kind` and `value`. |
| Restart | Follow `Brain.from_state_file` when the file exists. Check the resulting command or silence. The judge leaves the state file format to the product. |

The shadow cases inspect published logs and require an empty actuator queue. These cases exercise the brain-to-queue boundary with a simulated actuator. They do not exercise a curtain wire protocol or a physical device.

## Replay and baseline

`fixtures/greatroom-presence-replay.csv` records changes as `ts,sensor,entity,value`. Timestamps without an offset are local Eastern time. The harness takes carry-in values from earlier rows and holds each value until its next row. Recorded events retain their timestamps and order.

On `ce217d0`, the standalone core, public occupancy edge stream and weather event are absent. The harness uses the existing DLS 2 API as the baseline for both pytest labels, with a v8-compatible input document. The baseline rig reads published runtime decision logs and delivered commands. It supplies no synthetic core edges, reasons or weather data. On a tree with `dls.presence_core`, the `core` label runs the pure implementation and the `dls2` label uses the v4.2 inputs directly.
