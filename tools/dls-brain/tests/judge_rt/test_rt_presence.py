"""RT-12: the old DLS feed is unchanged, and DLS2_ENABLE unset means nothing connects to the actuator.

The golden trace golden/v167_feed.json was recorded by record_golden.py from
dls_presence 1.6.7 at 7acf086. Each variant loads the working-tree
dls_presence.py as a fresh module with the DLS2 environment under test.
"""

from __future__ import annotations

import json
import socket
import threading
import time

import pytest

import dls.brain
import old_feed_script as S
from dls.brain import ArrivalTriggerEvent
from rt_support import HERE, PRESENCE_DIR, TOKEN, load_presence, need, write_config

GOLDEN = json.loads((HERE / "golden" / "v167_feed.json").read_text(encoding="utf-8"))
CLEAR = ("PEOPLE", "LIFE360_TOKEN", "EVENT_LOG", "ROBOT_URL", "ARRIVAL_TOKEN")
VARIANTS = [None, "0", "1"]


def presence(monkeypatch, enable):
    env = {k: None for k in CLEAR}
    env["DLS2_ENABLE"] = enable
    return load_presence(env, monkeypatch)


class Listener:
    """A bare TCP listener on 127.0.0.1 that counts accepted connections (never answers)."""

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


def dls2_env(monkeypatch, tmp_path, port, enable):
    monkeypatch.setenv("DLS2_ACTUATOR_HOST", "127.0.0.1")
    monkeypatch.setenv("DLS2_ACTUATOR_PORT", str(port))
    monkeypatch.setenv("DLS2_TOKEN", TOKEN)
    monkeypatch.setenv("DLS2_CONFIG", str(write_config(tmp_path, shadow=True, owner=None)))
    monkeypatch.setenv("DLS2_STATE_FILE", str(tmp_path / "dls2-state.json"))
    monkeypatch.setenv("DLS2_SENSOR_HOSTS", "{}")
    for k in ("DLS2_LOKI_URL", "DLS2_KUMA_PUSH_URL"):
        monkeypatch.delenv(k, raising=False)
    if enable is None:
        monkeypatch.delenv("DLS2_ENABLE", raising=False)
    else:
        monkeypatch.setenv("DLS2_ENABLE", enable)


def test_rt12_version_is_2_0_0(monkeypatch):
    dp = presence(monkeypatch, None)
    assert dp.VERSION == "2.0.1", dp.VERSION


@pytest.mark.parametrize("enable", VARIANTS)
def test_rt12_8730_lines_identical_to_v167(monkeypatch, enable):
    dp = presence(monkeypatch, enable)
    got = S.scripted_day(dp)
    want = GOLDEN["day"]
    assert got["notes"] == want["notes"], "notify subjects differ from 1.6.7"
    if got["lines"] != want["lines"]:
        for i, (g, w) in enumerate(zip(got["lines"], want["lines"])):
            if g != w:
                pytest.fail(f"8730 line {i} differs from 1.6.7: got {g}, want {w}", pytrace=False)
        pytest.fail(f"8730 line count differs: {len(got['lines'])} vs {len(want['lines'])}", pytrace=False)


@pytest.mark.parametrize("enable", VARIANTS)
def test_rt12_health_metrics_arrival_identical_to_v167(monkeypatch, enable):
    dp = presence(monkeypatch, enable)
    monkeypatch.setattr(dp, "dls2_submit", lambda ev: None, raising=False)
    for key, last in (("http_away", None), ("http_home", "HOME")):
        got = S.http_probe(dp, last_state=last)
        want = GOLDEN[key]
        assert got["metrics"] == want["metrics"], f"{key}: /metrics differs from 1.6.7"
        assert got["health"] == want["health"], f"{key}: /health differs from 1.6.7 with no runtime running"
        assert got["arrival"] == want["arrival"], f"{key}: POST /arrival differs"
        assert got["arrival_forbidden"] == want["arrival_forbidden"]


@pytest.mark.parametrize("enable", [None, "0"])
def test_rt12_dls2_disabled_nothing_connects(monkeypatch, tmp_path, enable):
    lst = Listener()
    try:
        dls2_env(monkeypatch, tmp_path, lst.port, enable)
        dp = presence(monkeypatch, enable)
        start = need(dp, "start_dls2", "dls_presence")
        threads = threading.active_count()
        handle = start()
        assert handle is None, "DLS2_ENABLE unset or 0 must not start the runtime"
        time.sleep(1.5)
        assert not lst.accepted, "something connected to the actuator port with DLS2 disabled"
        assert threading.active_count() == threads, "a thread was started with DLS2 disabled"
    finally:
        lst.close()


def test_rt12_dls2_enabled_connects_and_stops(monkeypatch, tmp_path):
    """Positive control for the test above: with DLS2_ENABLE=1 the runtime does reach the port."""
    lst = Listener()
    try:
        dls2_env(monkeypatch, tmp_path, lst.port, "1")
        dp = presence(monkeypatch, "1")
        handle = need(dp, "start_dls2", "dls_presence")()
        assert handle is not None
        try:
            end = time.monotonic() + 5
            while time.monotonic() < end and not lst.accepted:
                time.sleep(0.05)
            assert lst.accepted, "DLS2_ENABLE=1 did not connect to the actuator"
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
    """Adjudication 1: the event is submitted only while a runtime runs (`_dls2` set); accepted."""
    dp = presence(monkeypatch, "1")
    got: list = []
    need(dp, "dls2_submit", "dls_presence")
    need(dp, "_dls2", "dls_presence")
    monkeypatch.setattr(dp, "dls2_submit", got.append)
    class RunningStub:   # stands for a running runtime; /health asks it for its entry
        def health(self):
            return {"step_age_s": 0, "stale": False, "link": "up"}

        def submit(self, event):
            got.append(event)

    monkeypatch.setattr(dp, "_dls2", RunningStub() if running else None)
    out = S.http_probe(dp, last_state=None)
    assert out["arrival"] == GOLDEN["http_away"]["arrival"], "POST /arrival answer differs from 1.6.7"
    sent = any(isinstance(e, ArrivalTriggerEvent) for e in got)
    assert sent is running, f"ArrivalTriggerEvent submitted={sent} with runtime running={running}"


def test_rt12_runtime_failure_does_not_stop_the_feed(monkeypatch, tmp_path):
    lst = Listener()
    try:
        dls2_env(monkeypatch, tmp_path, lst.port, "1")

        def broken(self, now, events=None):
            raise RuntimeError("judge: brain fault")

        monkeypatch.setattr(dls.brain.Brain, "step", broken)
        dp = presence(monkeypatch, "1")
        handle = need(dp, "start_dls2", "dls_presence")()
        try:
            time.sleep(1.5)
            got = S.scripted_day(dp)
            assert got == GOLDEN["day"], "the 8730 feed changed while the runtime was failing"
        finally:
            if handle is not None:
                handle.stop(5)
    finally:
        lst.close()


def test_rt12_sigterm_handler_is_installed():
    text = (PRESENCE_DIR / "dls_presence.py").read_text(encoding="utf-8")
    assert "signal.SIGTERM" in text, "dls_presence.py must install a SIGTERM handler (plan section 4)"
