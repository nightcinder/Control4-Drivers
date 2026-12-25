"""RT-12: DLS 2 presence service startup, health, metrics and arrival."""

from __future__ import annotations

from contextlib import contextmanager
from http.server import ThreadingHTTPServer
import json
import socket
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from dls.brain import ArrivalTriggerEvent
from rt_support import PRESENCE_DIR, TOKEN, load_presence, need, write_config


def presence(monkeypatch):
    return load_presence({
        "PEOPLE": '[{"name":"judge","unifi":"test-phone"}]',
        "LIFE360_TOKEN": None,
        "EVENT_LOG": None,
        "ROBOT_URL": None,
        "ARRIVAL_TOKEN": "test-arrival",
        "POLL_SEC": "30",
    }, monkeypatch)


class Listener:
    """A loopback TCP listener that counts accepted connections without answering."""

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.sock.settimeout(0.1)
        self.port = self.sock.getsockname()[1]
        self.accepted: list[socket.socket] = []
        self.stop = False
        self.th = threading.Thread(target=self._loop, daemon=True)
        self.th.start()

    def _loop(self):
        while not self.stop:
            try:
                c, _ = self.sock.accept()
                self.accepted.append(c)
            except OSError:
                continue

    def close(self):
        self.stop = True
        self.th.join(1)
        for c in self.accepted:
            c.close()
        self.sock.close()


def dls2_env(monkeypatch, tmp_path, port, *, shadow=True):
    monkeypatch.setenv("DLS2_ACTUATOR_HOST", "127.0.0.1")
    monkeypatch.setenv("DLS2_ACTUATOR_PORT", str(port))
    monkeypatch.setenv("DLS2_TOKEN", TOKEN)
    monkeypatch.setenv("DLS2_CONFIG", str(write_config(tmp_path, shadow=shadow)))
    monkeypatch.setenv("DLS2_STATE_FILE", str(tmp_path / "dls2-state.json"))
    monkeypatch.setenv("DLS2_SENSOR_HOSTS", "{}")
    for k in ("DLS2_LOKI_URL", "DLS2_KUMA_PUSH_URL"):
        monkeypatch.delenv(k, raising=False)


@contextmanager
def service_http(dp):
    with ThreadingHTTPServer(("127.0.0.1", 0), dp._FreshHandler) as server:
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            worker.join(1)


def request(base, path, *, method="GET", token="", body=None):
    headers = {"X-Arrival-Token": token}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
        headers["Content-Length"] = str(len(data))
    req = Request(base + path, data=data, method=method, headers=headers)
    try:
        response = urlopen(req, timeout=2)
    except HTTPError as exc:
        response = exc
    with response:
        data = response.read().decode("utf-8")
        if response.headers.get_content_type() == "application/json":
            data = json.loads(data)
        return response.code, data


@pytest.mark.parametrize(("house_state", "home"), [("AWAY", 0), ("HOME", 1)])
def test_rt12_household_metrics_and_source_health(monkeypatch, house_state, home):
    dp = presence(monkeypatch)
    dp._last_state = house_state
    dp.set_health("esp:bar-epp.test", True, 60)
    dp.set_health("esp:laundry-ep1.test", False, 60, "judge: missing binary_sensor")
    with service_http(dp) as base:
        status, metrics = request(base, "/metrics")
        assert status == 200
        assert f'dls_presence_up{{version="{dp.VERSION}"}} 1' in metrics.splitlines()
        assert f"dls_presence_home {home}" in metrics.splitlines()

        status, health = request(base, "/health")
        assert status == 503
        assert health["ok"] is False
        expected = {
            "unifi": {"poll_s": 30.0, "ever_ok": False, "stale": False},
            "esp:bar-epp.test": {"poll_s": 60, "ever_ok": True, "stale": False},
            "esp:laundry-ep1.test": {
                "poll_s": 60, "ever_ok": False, "stale": True, "reason": "judge: missing binary_sensor",
            },
        }
        assert {source: {k: v for k, v in values.items() if k != "last_ok_age_s"}
                for source, values in health["sources"].items()} == expected


def test_rt12_dls2_connects_and_stops(monkeypatch, tmp_path):
    lst = Listener()
    try:
        dls2_env(monkeypatch, tmp_path, lst.port)
        dp = presence(monkeypatch)
        handle = need(dp, "start_dls2", "dls_presence")()
        assert handle is not None
        try:
            end = time.monotonic() + 5
            while time.monotonic() < end and not lst.accepted:
                time.sleep(0.05)
            assert lst.accepted, "runtime did not connect to the actuator"
        finally:
            t0 = time.monotonic()
            handle.stop(5)
            th = need(handle, "thread", "start_dls2 handle")
            th.join(1)
            assert not th.is_alive() and time.monotonic() - t0 <= 6, "runtime thread did not stop within 5 s"
    finally:
        lst.close()


@pytest.mark.parametrize("running", [True, False])
def test_rt12_arrival_also_sends_arrival_trigger(monkeypatch, running):
    dp = presence(monkeypatch)
    got = []

    class RunningStub:
        def submit(self, event):
            got.append(event)

    monkeypatch.setattr(dp, "_dls2", RunningStub() if running else None)
    with service_http(dp) as base:
        assert request(base, "/arrival", method="POST") == (403, {"ok": False, "error": "forbidden"})
        assert not got
        response = request(base, "/arrival", method="POST", token="test-arrival")
        if running:
            assert response == (200, {"ok": True, "action": "submitted"})
            assert len(got) == 1
            assert isinstance(got[0], ArrivalTriggerEvent)
            assert got[0].only_when_away is False and got[0].reason == ""
            assert got[0].request_id
            garage = request(
                base, "/arrival", method="POST", token="test-arrival",
                body={"reason": "protect-garage", "camera": "Garage"},
            )
            assert garage == (200, {"ok": True, "action": "submitted"})
            assert len(got) == 2
            assert got[1].only_when_away is True and got[1].reason == "protect-garage"
            assert got[1].request_id and got[1].request_id != got[0].request_id
        else:
            assert response == (503, {"ok": False, "error": "DLS 2 is not running"})
            assert not got


def test_rt12_sigterm_handler_is_installed():
    text = (PRESENCE_DIR / "dls_presence.py").read_text(encoding="utf-8")
    assert "signal.SIGTERM" in text, "dls_presence.py must install a SIGTERM handler (plan section 4)"
