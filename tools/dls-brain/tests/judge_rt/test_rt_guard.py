"""Adjudication 1: the DLS2_SHADOW_ONLY guard (review M1, ruled intended by the main run).

Default (unset) and `1`: DLS 2 refuses to start unless the config has `shadow: true`; no actuator
connection or runtime thread. `0` permits a live config
(every other live-mode judge test sets it through conftest.py).
"""

from __future__ import annotations

import threading
import time

import pytest

from rt_support import need
from test_rt_presence import Listener, dls2_env, presence


def _env(monkeypatch, tmp_path, port, *, shadow, guard):
    dls2_env(monkeypatch, tmp_path, port, shadow=shadow)
    if guard is None:
        monkeypatch.delenv("DLS2_SHADOW_ONLY", raising=False)
    else:
        monkeypatch.setenv("DLS2_SHADOW_ONLY", guard)


@pytest.mark.parametrize("guard", [None, "1"])
def test_guard_refuses_live_config(monkeypatch, tmp_path, guard):
    lst = Listener()
    try:
        _env(monkeypatch, tmp_path, lst.port, shadow=False, guard=guard)
        dp = presence(monkeypatch)
        threads = threading.active_count()
        handle = need(dp, "start_dls2", "dls_presence")()
        try:
            assert handle is None, "a live config must be refused while DLS2_SHADOW_ONLY is on (default)"
            time.sleep(1.5)
            assert not lst.accepted, "the refused runtime connected to the actuator"
            assert threading.active_count() == threads, "the refused runtime started a thread"
            assert not (tmp_path / "dls2-state.json").exists()
        finally:
            if handle is not None:
                handle.stop(5)
    finally:
        lst.close()


def test_guard_default_accepts_shadow_config(monkeypatch, tmp_path):
    lst = Listener()
    try:
        _env(monkeypatch, tmp_path, lst.port, shadow=True, guard=None)
        dp = presence(monkeypatch)
        handle = need(dp, "start_dls2", "dls_presence")()
        assert handle is not None, "the default guard must accept shadow: true"
        try:
            end = time.monotonic() + 5
            while time.monotonic() < end and not lst.accepted:
                time.sleep(0.05)
            assert lst.accepted, "shadow runtime did not reach the actuator"
        finally:
            handle.stop(5)
    finally:
        lst.close()
