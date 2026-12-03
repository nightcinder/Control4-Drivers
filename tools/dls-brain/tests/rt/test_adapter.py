from dataclasses import dataclass

from dls.brain import RobotEvent, SensorEvent, SensorLostEvent
from dls.config import SensorConfig
from dls2rt.adapter import FP300Source, RobotAdapter, SensorAdapter, sensor_hosts_from_env


@dataclass
class Config:
    sensors: dict
    rooms: dict


def make_adapter(**options):
    config = Config({"radar": SensorConfig("radar", "<host>", "presence", "pir", "track")}, {})
    events, alerts = [], []
    adapter = SensorAdapter(
        config, sensor_hosts_from_env('{"radar":{"host":"sensor.example"}}'),
        events.append, alert=lambda message, active: alerts.append((message, active)), **options,
    )
    assert config.sensors["radar"].host == "sensor.example"
    adapter.on_up("sensor.example")
    return adapter, events, alerts


def test_independent_readings_lux_threshold_and_reconnect():
    adapter, events, _ = make_adapter()
    for oid, value, unit in [
        ("presence", True, None), ("pir", False, None), ("track", True, None),
        ("ignored", True, None), ("light", 20.0, "lx"), ("light", 20.1, "lx"),
        ("light", 20.99, "lx"), ("light", 21.0, "lx"), ("light", 20.0, "lx"),
    ]:
        adapter.on_state("sensor.example", oid, value, unit)
    assert events == [
        SensorEvent("radar", occupancy=True), SensorEvent("radar", pir=False),
        SensorEvent("radar", track=False), SensorEvent("radar", lux=20.0),
        SensorEvent("radar", lux=21.0), SensorEvent("radar", lux=20.0),
    ]
    adapter.on_down("sensor.example")
    adapter.on_down("sensor.example")
    adapter.on_up("sensor.example")
    for oid, value, unit in [
        ("presence", True, None), ("pir", False, None), ("track", True, None), ("light", 20.0, "lx"),
    ]:
        adapter.on_state("sensor.example", oid, value, unit)
    assert events[-5:] == [SensorLostEvent("radar"), *events[:3], SensorEvent("radar", lux=20.0)]


def test_missing_input_replays_other_inputs_when_it_recovers():
    adapter, events, _ = make_adapter()
    adapter.on_state("sensor.example", "presence", True, None)
    adapter.on_missing("sensor.example", "presence")
    adapter.on_missing("sensor.example", "presence")
    adapter.on_state("sensor.example", "track", True, None)
    assert events == [SensorEvent("radar", occupancy=True), SensorLostEvent("radar")]
    adapter.on_state("sensor.example", "presence", False, None)
    assert events[-2:] == [SensorEvent("radar", occupancy=True), SensorEvent("radar", track=False)]


def test_target_motion_expires_into_static_presence_without_new_readings():
    now = 0
    adapter, events, _ = make_adapter(monotonic=lambda: now)
    host = "sensor.example"
    adapter.on_state(host, "presence", False, None)
    adapter.on_state(host, "track", True, None)
    adapter.on_state(host, "target_1_x", 1000, "mm")
    adapter.on_state(host, "target_1_y", 1000, "mm")
    adapter.on_state(host, "target_1_speed", 100, "cm/s")
    adapter.on_tick(host)
    assert events[-2:] == [SensorEvent("radar", occupancy=True), SensorEvent("radar", track=False)]

    now = 1
    adapter.on_state(host, "target_1_x", 1300, "mm")
    adapter.on_tick(host)
    assert events[-1] == SensorEvent("radar", track=False)
    now = 2
    adapter.on_state(host, "target_1_y", 1050, "mm")
    adapter.on_tick(host)
    assert events[-1] == SensorEvent("radar", track=True)

    now = 60
    adapter.on_tick(host)
    assert events[-1] == SensorEvent("radar", track=True)
    now = 61
    adapter.on_tick(host)
    assert events[-1] == SensorEvent("radar", track=False)
    assert events[-2] == SensorEvent("radar", track=True)
    adapter.on_state(host, "track", False, None)
    assert events[-1] == SensorEvent("radar", occupancy=False)


def test_target_slots_are_independent_and_reset_on_missing_coordinates():
    now = 0
    adapter, events, _ = make_adapter(monotonic=lambda: now, track_distance_m=0.5, track_window_s=4)
    host = "sensor.example"
    adapter.on_state(host, "track", True, None)
    for slot, x in ((1, 1), (2, 5)):
        adapter.on_state(host, f"ld2450_target_{slot}_x", x, "m")
        adapter.on_state(host, f"ld2450_target_{slot}_y", 1, "m")
    adapter.on_tick(host)
    now = 1
    adapter.on_state(host, "ld2450_target_1_x", 140, "cm")
    adapter.on_tick(host)
    assert events[-1] == SensorEvent("radar", track=False)
    now = 2
    adapter.on_state(host, "ld2450_target_2_x", 5.6, "m")
    adapter.on_tick(host)
    assert events[-1] == SensorEvent("radar", track=True)
    now = 6
    adapter.on_tick(host)
    assert events[-1] == SensorEvent("radar", track=False)

    now = 7
    adapter.on_state(host, "ld2450_target_2_x", None, "m")
    adapter.on_state(host, "ld2450_target_2_x", 8, "m")
    adapter.on_tick(host)
    assert events[-1] == SensorEvent("radar", track=False)


def test_target_coordinates_and_speed_are_logged_at_most_once_per_slot_per_ten_seconds():
    now = 0
    logs = []
    adapter, _, _ = make_adapter(monotonic=lambda: now, log_target=lambda **fields: logs.append(fields))
    host = "sensor.example"
    for oid, value, unit in [("target_1_x", 1250, "mm"), ("target_1_y", 225, "cm"),
                             ("target_1_speed", -12, "cm/s")]:
        adapter.on_state(host, oid, value, unit)
    adapter.on_tick(host)
    assert logs == [dict(sensor="radar", input="ld2450_target", target="1",
                         x_m=1.25, y_m=2.25, speed=-12, speed_unit="cm/s")]
    for now in range(1, 10):
        adapter.on_state(host, "target_1_speed", now, "cm/s")
        adapter.on_tick(host)
    assert len(logs) == 1
    now = 10
    adapter.on_tick(host)
    assert len(logs) == 2
    assert logs[-1]["speed"] == 9


def test_multiple_lux_entities_are_ignored_before_initial_values():
    adapter, events, alerts = make_adapter()
    adapter.on_entities("sensor.example", {"presence", "pir", "track"}, {"lux", "other_lux"})
    adapter.on_state("sensor.example", "lux", 20, "lx")
    adapter.on_state("sensor.example", "other_lux", 50, "lx")
    assert events == []
    assert ("Sensor radar has multiple lx entities", True) in alerts
    adapter.on_up("sensor.example")
    adapter.on_entities("sensor.example", {"presence", "pir", "track"}, {"lux"})
    assert alerts[-1] == ("Sensor radar has multiple lx entities", False)


def test_missing_host_and_fp300_do_not_add_devices():
    config = Config({"radar": SensorConfig("radar", "<host>", "presence")}, {})
    alerts = []
    adapter = SensorAdapter(config, {}, lambda event: None, alert=lambda message, active: alerts.append(message))
    assert not adapter.by_host
    assert "radar" in alerts[0]
    assert FP300Source().attach(None) is None


def test_robot_mapping_only_emits_changes_for_configured_room():
    from types import SimpleNamespace

    room = SimpleNamespace(id="hall", robot=SimpleNamespace(name="Hallway"))
    events = []
    robot = RobotAdapter(Config({}, {"hall": room}), events.append)
    for name in ("Unknown", "Hallway", "Hallway", None):
        robot.update(lambda configured: name == configured)
    assert events == [RobotEvent("hall", False), RobotEvent("hall", True), RobotEvent("hall", False)]
