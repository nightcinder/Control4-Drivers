# Night rewrite judge interface

The v4.2 judge drives the pure core and the DLS 2 brain with scripted clocks, sensor inputs, phone events and simulated Control4 feedback. It compares published verdicts, occupancy events, alerts and light commands with the scenario and the recorded sensor changes. J15 is withdrawn.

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
- `dls2rt.runtime.Runtime.from_env(notify=callback)` logs and ignores the four removed environment variables. The judge constructs the runtime without starting its threads, fetching weather or connecting to hardware.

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

## Replay and baseline

`fixtures/greatroom-presence-replay.csv` records changes as `ts,sensor,entity,value`. Timestamps without an offset are local Eastern time. The harness takes carry-in values from earlier rows and holds each value until its next row. Recorded events retain their timestamps and order.

On `ce217d0`, the standalone core, public occupancy edge stream and weather event are absent. The harness uses the existing DLS 2 API as the baseline for both pytest labels, with a v8-compatible input document. The baseline rig reads published runtime decision logs and delivered commands. It supplies no synthetic core edges, reasons or weather data. On a tree with `dls.presence_core`, the `core` label runs the pure implementation and the `dls2` label uses the v4.2 inputs directly.
