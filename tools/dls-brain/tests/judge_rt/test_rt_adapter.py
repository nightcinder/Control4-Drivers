"""RT-07: dls2rt.adapter.SensorAdapter, alone and behind dls_presence's EsphomeWatcher listener hook.

Spec 3 and 8.1 "Mapping", plan section 2. Hosts are placeholder names
(`*.test`); DLS2_SENSOR_HOSTS supplies them (Q1). Lux is the device's single
`lx` entity (Q2).
"""

from __future__ import annotations

import asyncio

import pytest

import fake_esphome as FE
from dls.brain import SensorEvent, SensorLostEvent
from rt_support import as_set, load_cfg, load_presence, need, rt, run, wait_until, write_config

HOSTS = {
    "bar_epp": {"host": "bar-epp.test", "key": ""},
    "laundry_ep1": {"host": "laundry-ep1.test", "key": ""},
    "bedroom_epp": {"host": "bedroom-epp.test", "key": ""},
}


@pytest.fixture(scope="module")
def cfg(tmp_path_factory):
    return load_cfg(write_config(tmp_path_factory.mktemp("rt_adapter"), shadow=True, owner=None))


def adapter(cfg, hosts=None):
    SensorAdapter = rt("adapter", "SensorAdapter")
    out: list = []
    try:
        a = SensorAdapter(cfg, dict(HOSTS if hosts is None else hosts), out.append)
    except TypeError as exc:
        pytest.fail(f"SensorAdapter signature differs from INTERFACE-RT.md: {exc}", pytrace=False)
    return a, out


def only(ev: SensorEvent) -> dict:
    return {k: getattr(ev, k) for k in ("occupancy", "pir", "track", "lux") if getattr(ev, k) is not None}


def test_rt07_mapping_one_field_per_event(cfg):
    a, out = adapter(cfg)
    a.on_up("laundry-ep1.test")
    a.on_state("laundry-ep1.test", "mmwave", True, None)
    a.on_state("laundry-ep1.test", "pir", True, None)
    a.on_state("bar-epp.test", "occupancy", True, None)
    a.on_state("bar-epp.test", "motion", False, None)
    a.on_state("bar-epp.test", "tracking_presence", True, None)
    evs = [e for e in out if isinstance(e, SensorEvent)]
    got = [(e.sensor_id, only(e)) for e in evs]
    assert ("laundry_ep1", {"occupancy": True}) in got
    assert ("laundry_ep1", {"pir": True}) in got
    assert ("bar_epp", {"occupancy": True}) in got
    assert ("bar_epp", {"pir": False}) in got
    # Adjudication 2: binary tracking alone is not motion (the target must move, Fable item 3)
    assert ("bar_epp", {"track": True}) not in got, "tracking without target movement must not be motion"
    assert all(len(only(e)) == 1 for e in evs), "inputs are never merged: one field per SensorEvent"


def test_rt07_unknown_entities_and_hosts_ignored(cfg):
    a, out = adapter(cfg)
    a.on_up("bar-epp.test")
    a.on_state("bar-epp.test", "static_presence", True, None)   # not named in the config
    a.on_state("bar-epp.test", "temperature", 21.5, "C")
    a.on_state("other-device.test", "occupancy", True, None)    # not a configured sensor's host
    a.on_state("<bar_epp_ip>", "occupancy", True, None)          # the placeholder itself is never a host
    assert not out, out
    assert need(a, "hosts", "SensorAdapter")["bar_epp"] == "bar-epp.test"


def test_rt07_lux_from_lx_entity_with_1lx_threshold(cfg):
    # Adjudication 1: the threshold is 1 lx from the last sent value (review minor, accepted;
    # the plan said 0.1 lx).
    a, out = adapter(cfg)
    a.on_up("bar-epp.test")
    a.on_state("bar-epp.test", "illuminance", 5.0, "lx")
    a.on_state("bar-epp.test", "illuminance", 5.5, "lx")       # under 1 lx: not sent
    a.on_state("bar-epp.test", "illuminance", 5.9, "lx")       # still under 1 lx from the last sent value
    a.on_state("bar-epp.test", "illuminance", 6.2, "lx")
    lux = [e.lux for e in out if isinstance(e, SensorEvent) and e.lux is not None]
    assert lux[0] == pytest.approx(5.0)
    assert lux[1:] == [pytest.approx(6.2)], f"lux events {lux}: changes under 1 lx must not be sent"
    assert all(e.sensor_id == "bar_epp" for e in out)


def test_rt07_two_lx_entities_use_none_and_alert(cfg):
    a, out = adapter(cfg)
    a.on_up("laundry-ep1.test")
    a.on_state("laundry-ep1.test", "illuminance", 20.0, "lx")
    a.on_state("laundry-ep1.test", "illuminance_2", 30.0, "lx")
    n = len(out)
    a.on_state("laundry-ep1.test", "illuminance", 25.0, "lx")
    a.on_state("laundry-ep1.test", "illuminance_2", 35.0, "lx")
    assert not [e for e in out[n:] if isinstance(e, SensorEvent) and e.lux is not None], \
        "a device with two lx entities must give no lux"
    assert any("laundry" in s for s in as_set(a.alerts)), as_set(a.alerts)


def test_rt07_missing_host_entry_alerts_and_is_never_used(cfg):
    hosts = {k: v for k, v in HOSTS.items() if k != "bar_epp"}
    a, out = adapter(cfg, hosts)
    assert any("bar_epp" in s for s in as_set(a.alerts)), "a sensor with no host entry must be named in an alert"
    a.on_state("bar-epp.test", "occupancy", True, None)
    assert not out


def test_rt07_disconnect_one_lost_then_full_state_on_reconnect(cfg):
    a, out = adapter(cfg)
    h = "laundry-ep1.test"
    a.on_up(h)
    a.on_state(h, "mmwave", True, None)
    a.on_state(h, "pir", False, None)
    a.on_state(h, "illuminance", 20.0, "lx")
    n = len(out)
    a.on_down(h)
    a.on_down(h)
    lost = [e for e in out[n:] if isinstance(e, SensorLostEvent)]
    assert len(lost) == 1 and lost[0].sensor_id == "laundry_ep1", out[n:]
    m = len(out)
    a.on_up(h)
    a.on_state(h, "mmwave", True, None)        # unchanged values: still sent after a reconnect
    a.on_state(h, "pir", False, None)
    a.on_state(h, "illuminance", 20.0, "lx")
    got = [only(e) for e in out[m:] if isinstance(e, SensorEvent)]
    assert {"occupancy": True} in got and {"pir": False} in got, f"full state not re-sent: {got}"
    assert any("lux" in g for g in got), "lux not re-sent after reconnect"
    k = len(out)
    a.on_state(h, "mmwave", True, None)        # after the re-read, unchanged values are quiet again
    assert not [e for e in out[k:] if isinstance(e, SensorEvent)]


def test_rt07_missing_state_gives_one_lost(cfg):
    a, out = adapter(cfg)
    h = "bar-epp.test"
    a.on_up(h)
    a.on_state(h, "occupancy", True, None)
    n = len(out)
    a.on_missing(h, "occupancy")
    a.on_missing(h, "occupancy")
    lost = [e for e in out[n:] if isinstance(e, SensorLostEvent)]
    assert len(lost) == 1 and lost[0].sensor_id == "bar_epp"


# ------------------------------------------------------------------ behind the watcher hook
def _fast_sleep(monkeypatch):
    real = asyncio.sleep

    async def fast(delay, *a, **k):
        return await real(delay * 0.01 if delay >= 0.5 else delay, *a, **k)

    monkeypatch.setattr(asyncio, "sleep", fast)


def test_rt07_watcher_hook_end_to_end(cfg, monkeypatch):
    """EsphomeWatcher (dls_presence 2.0.0) feeds the adapter through `listeners`; the old state is kept;
    a disconnect gives one SensorLostEvent, a reconnect the full state; a raising listener changes nothing."""
    FE.install(monkeypatch)
    dev = FE.ep1("laundry-ep1.test")
    bed = FE.epp("bedroom-epp.test")
    dp = load_presence()
    _fast_sleep(monkeypatch)
    a, out = adapter(cfg)

    class Boom:
        def on_state(self, *a):
            raise RuntimeError("listener fault")
        on_up = on_down = on_missing = on_state

    async def body():
        w = dp.EsphomeWatcher({"Laundry": [{"host": "laundry-ep1.test", "entity": "mmwave", "pir": "pir"}]},
                              log=lambda *_: None)
        listeners = need(w, "listeners", "EsphomeWatcher")
        listeners.append(Boom())
        listeners.append(a)
        need(w, "add_device", "EsphomeWatcher")("bedroom-epp.test")
        tasks = [asyncio.ensure_future(w._device_loop(h, w.devs[h])) for h in ("laundry-ep1.test", "bedroom-epp.test")]
        try:
            assert await wait_until(lambda: dev.connects >= 1 and bed.connects >= 1, 2)
            await asyncio.sleep(0.05)
            dev.set("mmwave", True)
            dev.set("pir", True)
            bed.set("tracking_presence", True)
            assert await wait_until(lambda: any(isinstance(e, SensorEvent) and e.sensor_id == "laundry_ep1"
                                                and e.pir is True for e in out), 1)
            assert w.state[("laundry-ep1.test", "mmwave")] is True, "old tracker state must still update"
            # Adjudication 2: a still tracking target counts as presence, not motion
            assert any(isinstance(e, SensorEvent) and e.sensor_id == "bedroom_epp" and e.occupancy is True
                       for e in out), "a brain-only sensor (add_device) must reach the adapter"
            assert not any(isinstance(e, SensorEvent) and e.sensor_id == "bedroom_epp" and e.track is True
                           for e in out), "tracking without target movement must not be motion"
            n = len(out)
            dev.drop()
            assert await wait_until(lambda: any(isinstance(e, SensorLostEvent) for e in out[n:]), 2)
            assert w.state[("laundry-ep1.test", "mmwave")] is None
            assert await wait_until(lambda: dev.connects >= 2, 3), "watcher did not reconnect"
            m = n
            assert await wait_until(lambda: any(isinstance(e, SensorEvent) and e.occupancy is True
                                                for e in out[m:]), 2), "full state not re-sent after reconnect"
            lost = [e for e in out[n:] if isinstance(e, SensorLostEvent) and e.sensor_id == "laundry_ep1"]
            assert len(lost) == 1
            k = len(out)
            dev.set_missing("pir")
            assert await wait_until(lambda: any(isinstance(e, SensorLostEvent) for e in out[k:]), 1)
            assert not dev.buttons and not dev.numbers and not bed.buttons and not bed.numbers, \
                "the adapter path never presses buttons or writes numbers (spec 3)"
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    run(body())
