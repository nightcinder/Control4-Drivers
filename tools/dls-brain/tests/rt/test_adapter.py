from dataclasses import dataclass

from dls.brain import RobotEvent, SensorEvent, SensorLostEvent
from dls.config import SensorConfig
from dls2rt.adapter import FP300Source, RobotAdapter, SensorAdapter, sensor_hosts_from_env


@dataclass
class Config:
    sensors: dict
    rooms: dict


def make_adapter():
    config = Config({"radar": SensorConfig("radar", "<host>", "presence", "pir", "track")}, {})
    events, alerts = [], []
    adapter = SensorAdapter(
        config, sensor_hosts_from_env('{"radar":{"host":"sensor.example"}}'),
        events.append, alert=lambda message, active: alerts.append((message, active)),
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
        SensorEvent("radar", track=True), SensorEvent("radar", lux=20.0),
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
    assert events[-2:] == [SensorEvent("radar", track=True), SensorEvent("radar", occupancy=False)]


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
