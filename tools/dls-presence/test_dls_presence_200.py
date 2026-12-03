import asyncio
import builtins
import io
from pathlib import Path
import signal
import sys
import types
from unittest.mock import Mock, patch

import dls_presence as dp
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dls-brain"))

from dls.brain import ArrivalTriggerEvent, SensorEvent, SensorLostEvent
from dls.config import SensorConfig
from dls2rt.adapter import SensorAdapter


def test_runtime_is_loaded_only_for_exact_opt_in(monkeypatch):
    monkeypatch.setattr(dp, "_dls2", None)
    for value in (None, "0", "true"):
        if value is None:
            monkeypatch.delenv("DLS2_ENABLE", raising=False)
        else:
            monkeypatch.setenv("DLS2_ENABLE", value)
        with patch.dict(sys.modules, {"dls2rt.runtime": None}):
            assert dp.start_dls2() is None
    monkeypatch.setenv("DLS2_ENABLE", "1")
    runtime = Mock()
    factory = Mock(return_value=runtime)
    robot = Mock()
    on_poll = robot.on_poll
    with patch("dls2rt.runtime.Runtime.from_env", factory):
        handle = dp.start_dls2(robot=robot)
        assert handle.runtime is runtime
        assert handle.thread is runtime.start_thread.return_value
        runtime.prepare.assert_called_once_with()
        runtime.start_thread.assert_called_once_with()
        assert robot.on_poll is on_poll
        assert not robot.mock_calls
    monkeypatch.setattr(dp, "TOKEN", object())
    monkeypatch.setattr(dp, "HOST", "actuator.example")
    monkeypatch.setattr(dp, "start_dls2", lambda: handle)
    monkeypatch.setattr(dp, "start_freshness", lambda: None)
    monkeypatch.setattr(dp, "load_rooms", lambda _: {"room": object()})
    monkeypatch.setattr(dp, "run_rooms", lambda _: None)
    with patch.object(sys, "argv", ["dls_presence.py"]), patch.object(signal, "signal") as sig:
        dp.main()
        signum, handler = sig.call_args.args
        assert signum == signal.SIGTERM
        try:
            handler(signum, None)
        except SystemExit as exc:
            assert exc.code == 0
        runtime.request_stop.assert_called_once_with()
        handle.thread.join.assert_called_once_with(timeout=5)
        assert dp._dls2 is None


def test_live_config_rejection_leaves_legacy_presence_running(monkeypatch, capsys):
    monkeypatch.setattr(dp, "_dls2", None)
    monkeypatch.setenv("DLS2_ENABLE", "1")
    monkeypatch.delenv("DLS2_SHADOW_ONLY", raising=False)
    house = Path(__file__).resolve().parents[1] / "dls-brain" / "config" / "house.yaml"
    monkeypatch.setenv("DLS2_CONFIG", str(house))
    with patch("dls2rt.runtime.Runtime.start_thread") as start_thread:
        assert dp.start_dls2() is None
        start_thread.assert_not_called()
    assert dp._dls2 is None
    assert "requires shadow: true" in capsys.readouterr().out


@pytest.mark.parametrize("stage", ["import", "from_env", "prepare", "start_thread", "attach_sensors"])
def test_optional_runtime_startup_failures_leave_legacy_presence_running(stage, monkeypatch, capsys):
    monkeypatch.setattr(dp, "_dls2", None)
    monkeypatch.setenv("DLS2_ENABLE", "1")
    monkeypatch.setattr(dp, "NOTIFY_TO", "alerts@example.test")
    notify = Mock(side_effect=RuntimeError("notification failed"))
    monkeypatch.setattr(dp, "notify", notify)
    runtime = Mock()
    from_env = Mock(return_value=runtime)
    if stage == "import":
        with patch.dict(sys.modules, {"dls2rt.runtime": None}):
            assert dp.start_dls2() is None
        error = "ModuleNotFoundError"
    else:
        failing = from_env if stage == "from_env" else getattr(runtime, stage)
        failing.side_effect = ValueError("sensitive configuration detail")
        with patch("dls2rt.runtime.Runtime.from_env", from_env):
            assert dp.start_dls2(esp=Mock()) is None
        error = "ValueError"
    assert dp._dls2 is None
    if stage in ("prepare", "start_thread", "attach_sensors"):
        runtime.request_stop.assert_called_once_with()
    message = f"DLS2 startup failed ({error})"
    assert capsys.readouterr().out.strip() == message
    notify.assert_called_once_with("DLS2 startup failed", message)


def test_late_runtime_attach_failure_still_starts_legacy_watcher(monkeypatch):
    runtime = Mock()
    runtime.attach_sensors.side_effect = RuntimeError
    monkeypatch.setattr(dp, "_dls2", runtime)
    monkeypatch.setattr(dp, "_esp_watcher", None)
    monkeypatch.setattr(dp, "NOTIFY_TO", "")
    room = types.SimpleNamespace(esp=[{"host": "sensor.example", "entity": "occupancy"}], sources=[])
    with patch.object(dp.EsphomeWatcher, "start") as start:
        watcher, _ = dp.room_sources({"room": room})
    start.assert_called_once_with()
    assert set(watcher.devs) == {"sensor.example"}
    runtime.request_stop.assert_called_once_with()
    assert dp._dls2 is None


def test_shared_esp_device_warns_on_key_mismatch_and_keeps_existing_key():
    logs = []
    host = "sensor.example"
    legacy_key, proposed_key = "test-existing", "test-proposed"
    watcher = dp.EsphomeWatcher({"room": [{"host": host, "entity": "old", "key": legacy_key}]}, log=logs.append)
    watcher.add_device(host, legacy_key)
    assert logs == []
    watcher.add_device(host, proposed_key)
    assert len(logs) == 1 and "key mismatch" in logs[0]
    assert legacy_key not in logs[0] and proposed_key not in logs[0]
    assert watcher.devs == {host: {"key": legacy_key, "objs": {"old"}}}


def test_existing_esp_connection_feeds_tracker_and_adapter():
    binary = types.new_class("BinarySensorInfo")
    lux = types.new_class("SensorInfo")
    objects = []
    for cls, key, oid, unit in [(binary, 1, "old", ""), (binary, 2, "new", ""), (lux, 3, "light", "lx"),
                                (binary, 4, "tracking", ""), (lux, 5, "target_1_x", "mm"),
                                (lux, 6, "target_1_y", "mm"), (lux, 7, "target_1_speed", "cm/s")]:
        entity = cls()
        entity.key, entity.object_id, entity.unit_of_measurement = key, oid, unit
        objects.append(entity)
    host = "sensor.example"
    events, reads, clients, records = [], [], [], []
    watcher = dp.EsphomeWatcher({"room": [{"host": host, "entity": "old"}]}, log=lambda msg: None)
    config = types.SimpleNamespace(sensors={
        "radar": SensorConfig("radar", "<host>", "new", track="tracking"),
        "bedroom": SensorConfig("bedroom", "<host>", "new"),
    })
    adapter = SensorAdapter(config, {"radar": {"host": host}, "bedroom": {"host": "bedroom.example"}},
                            events.append, log_target=lambda **fields: records.append(fields))
    adapter.attach(watcher)
    assert set(watcher.devs) == {host, "bedroom.example"}

    class Client:
        is_connected = False

        def __init__(self, host, port, password, noise_psk, timezone=None):
            clients.append(host)

        async def connect(self, login):
            pass

        async def list_entities_services(self):
            return objects, []

        def subscribe_states(self, callback):
            for key, value in [(1, True), (2, False), (3, 42.0), (4, True), (5, 1500), (6, 2500), (7, 0)]:
                callback(types.SimpleNamespace(key=key, state=value, missing_state=False))
            reads.append(watcher.readings())
            self.is_connected = True

        async def disconnect(self):
            pass

    async def run():
        with patch.dict(sys.modules, {"aioesphomeapi": types.SimpleNamespace(APIClient=Client)}):
            task = asyncio.create_task(watcher._device_loop(host, watcher.devs[host]))
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    with patch.object(dp, "set_health"):
        asyncio.run(run())
    assert clients == [host]
    assert reads == [{"room": (True, None)}]
    assert events == [SensorEvent("radar", occupancy=False), SensorEvent("radar", lux=42.0),
                      SensorEvent("radar", occupancy=True), SensorEvent("radar", track=False)]
    assert records == [dict(sensor="radar", input="ld2450_target", target="1",
                            x_m=1.5, y_m=2.5, speed=0, speed_unit="cm/s")]
    assert set(watcher.lux) == {(host, "light")}
    assert "bedroom.example" not in "\n".join(watcher.metrics())


def test_health_uses_step_age_and_arrival_preserves_legacy_answer(monkeypatch):
    handler = object.__new__(dp._FreshHandler)
    handler._json = Mock()
    handler.path = "/health"
    monkeypatch.setattr(dp, "freshness", lambda: {})
    monkeypatch.setattr(dp, "_dls2", None)
    handler.do_GET()
    handler._json.assert_called_with(200, {"ok": True, "sources": {}})

    runtime = Mock()
    health = {"last_step_age_s": 3, "stale": False, "link": "down"}
    runtime.health.return_value = health
    monkeypatch.setattr(dp, "_dls2", runtime)
    handler.do_GET()
    handler._json.assert_called_with(200, {"ok": True, "sources": {"dls2": health}})
    health.update(last_step_age_s=31, stale=True)
    handler.do_GET()
    handler._json.assert_called_with(200, {"ok": True, "sources": {"dls2": health}})
    monkeypatch.setattr(dp, "freshness", lambda: {"unifi": {"stale": True}})
    handler.do_GET()
    handler._json.assert_called_with(503, {"ok": False, "sources": {"unifi": {"stale": True}, "dls2": health}})
    handler.path = "/freshness"
    handler.do_GET()
    handler._json.assert_called_with(503, {"ok": False, "sources": {"unifi": {"stale": True}}})

    handler.path = "/arrival"
    handler._token_ok = lambda: False
    handler.do_POST()
    runtime.submit.assert_not_called()
    handler._json.assert_called_with(403, {"ok": False, "error": "forbidden"})
    handler._token_ok = lambda: True
    handler.headers, handler.rfile, handler.client_address = {}, io.BytesIO(), ("localhost", 0)
    monkeypatch.setattr(dp, "_last_state", "HOME")
    monkeypatch.setattr(dp, "record", lambda *args, **kwargs: None)
    handler.do_POST()
    runtime.submit.assert_called_once_with(ArrivalTriggerEvent())
    handler._json.assert_called_with(200, {"ok": True, "action": "noop", "state": "HOME"})


def test_arrival_does_not_import_dls_code_with_runtime_off(monkeypatch):
    handler = object.__new__(dp._FreshHandler)
    handler._json = Mock()
    handler.path = "/arrival"
    handler._token_ok = lambda: True
    handler.headers, handler.rfile, handler.client_address = {}, io.BytesIO(), ("localhost", 0)
    monkeypatch.setattr(dp, "_last_state", "HOME")
    monkeypatch.setattr(dp, "_dls2", None)
    monkeypatch.setattr(dp, "record", Mock())
    original_import = builtins.__import__

    def check_import(name, *args, **kwargs):
        assert name.partition(".")[0] not in {"dls", "dls2rt"}
        return original_import(name, *args, **kwargs)

    with patch.object(builtins, "__import__", check_import):
        handler.do_POST()
    handler._json.assert_called_once_with(200, {"ok": True, "action": "noop", "state": "HOME"})


def test_live_deploy_dependency_pin_and_unused_dockerfile():
    directory = Path(__file__).resolve().parent
    requirements = (directory / "requirements.txt").read_text().splitlines()
    assert [line for line in requirements if line.startswith("aioesphomeapi")] == ["aioesphomeapi==46.33.0"]
    dockerfile = (directory / "Dockerfile").read_text().splitlines()
    assert dockerfile[0].startswith("# Unused by the live deploy")
    assert "FROM python:3.12-slim" in dockerfile
