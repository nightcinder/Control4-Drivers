from dataclasses import dataclass

from dls.brain import RobotEvent, SensorEvent, SensorLinkEvent, SensorLostEvent, SensorUnknownEvent
from dls.config import SensorConfig
from dls2rt.adapter import FP300Source, RobotAdapter, SensorAdapter, sensor_hosts_from_env


@dataclass
class Config:
    sensors: dict
    rooms: dict


def make_adapter(**options):
    config = Config({"radar": SensorConfig("radar", "<host>", "presence", "pir", "xy")}, {})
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
        ("presence", True, None), ("pir", False, None),
        ("ignored", True, None), ("light", 20.0, "lx"), ("light", 20.1, "lx"),
        ("light", 20.99, "lx"), ("light", 21.0, "lx"), ("light", 20.0, "lx"),
    ]:
        adapter.on_state("sensor.example", oid, value, unit)
    assert events == [
        SensorLinkEvent("radar", True, None),
        SensorEvent("radar", occupancy=True), SensorEvent("radar", pir=False), SensorEvent("radar", lux=20.0),
        SensorEvent("radar", lux=21.0), SensorEvent("radar", lux=20.0),
    ]
    adapter.on_down("sensor.example")
    adapter.on_down("sensor.example")
    adapter.on_up("sensor.example")
    for oid, value, unit in [
        ("presence", True, None), ("pir", False, None), ("light", 20.0, "lx"),
    ]:
        adapter.on_state("sensor.example", oid, value, unit)
    assert events[-5:] == [SensorLostEvent("radar"), *events[:4]]


def test_missing_input_leaves_other_inputs_independent():
    adapter, events, alerts = make_adapter()
    adapter.on_state("sensor.example", "presence", True, None)
    adapter.on_missing("sensor.example", "presence")
    adapter.on_state("sensor.example", "pir", True, None)
    assert alerts == [("presence_sensor_down{sensor=radar}", True)]
    adapter.on_state("sensor.example", "presence", False, None)
    assert alerts[-1] == ("presence_sensor_down{sensor=radar}", False)
    assert events == [
        SensorLinkEvent("radar", True, None),
        SensorEvent("radar", occupancy=True),
        SensorUnknownEvent("radar", ("occupancy",)),
        SensorEvent("radar", pir=True),
        SensorEvent("radar", occupancy=False),
    ]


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
    adapter.on_entities("sensor.example", {"presence", "pir"}, {"lux", "other_lux"})
    adapter.on_state("sensor.example", "lux", 20, "lx")
    adapter.on_state("sensor.example", "other_lux", 50, "lx")
    assert not [event for event in events if isinstance(event, SensorEvent)]
    assert ("Sensor radar has multiple lx entities", True) in alerts
    adapter.on_up("sensor.example")
    adapter.on_entities("sensor.example", {"presence", "pir"}, {"lux"})
    assert alerts[-1] == ("Sensor radar has multiple lx entities", False)


def test_missing_host_and_fp300_do_not_add_devices():
    config = Config({"radar": SensorConfig("radar", "<host>", "presence", sensor_class="nopos-nopir")}, {})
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
