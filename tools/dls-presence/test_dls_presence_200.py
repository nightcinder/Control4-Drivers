import asyncio
import io
from pathlib import Path
import signal
import sys
import types
from unittest.mock import Mock, patch

import dls_presence as dp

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
    with patch("dls2rt.runtime.Runtime.from_env", factory):
        handle = dp.start_dls2()
        assert handle.runtime is runtime
        assert handle.thread is runtime.start_thread.return_value
        runtime.prepare.assert_called_once_with()
        runtime.start_thread.assert_called_once_with()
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


def test_existing_esp_connection_feeds_tracker_and_adapter():
    binary = types.new_class("BinarySensorInfo")
    lux = types.new_class("SensorInfo")
    objects = []
    for cls, key, oid, unit in [(binary, 1, "old", ""), (binary, 2, "new", ""), (lux, 3, "light", "lx")]:
        entity = cls()
        entity.key, entity.object_id, entity.unit_of_measurement = key, oid, unit
        objects.append(entity)
    host = "sensor.example"
    events, reads, clients = [], [], []
    watcher = dp.EsphomeWatcher({"room": [{"host": host, "entity": "old"}]}, log=lambda msg: None)
    config = types.SimpleNamespace(sensors={
        "radar": SensorConfig("radar", "<host>", "new"),
        "bedroom": SensorConfig("bedroom", "<host>", "new"),
    })
    adapter = SensorAdapter(config, {"radar": {"host": host}, "bedroom": {"host": "bedroom.example"}}, events.append)
    adapter.attach(watcher)
    assert set(watcher.devs) == {host, "bedroom.example"}

    class Client:
        is_connected = False

        def __init__(self, host, port, password, noise_psk):
            clients.append(host)

        async def connect(self, login):
            pass

        async def list_entities_services(self):
            return objects, []

        def subscribe_states(self, callback):
            for key, value in [(1, True), (2, False), (3, 42.0)]:
                callback(types.SimpleNamespace(key=key, state=value, missing_state=False))
            reads.append(watcher.readings())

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
                      SensorLostEvent("radar")]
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
    handler._json.assert_called_with(503, {"ok": False, "sources": {"dls2": health}})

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
