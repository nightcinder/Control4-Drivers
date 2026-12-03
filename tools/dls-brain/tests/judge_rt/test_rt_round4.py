"""Adjudication 2: judge tests for builder round 4 (Fable review items 1, 3, 5, 6, 7).

- still LD2450 target: never motion, and the core's stuck-static guard still empties the room;
  a moving target is motion and keeps the room lit (scripted positions, fake monotonic clock);
- actuator boot-id change: reconcile waits for two consecutive SNAPs that agree (cap 3, then an
  alert and proceed); a first start needs one SNAP;
- any exception while DLS 2 starts leaves the legacy 8730 feed identical to 1.6.7;
- `l_lines_per_minute` logged on the `link` stream every minute, idle minutes included, and
  matching the L lines the fake actuator sent.

The 30 s rebuild backoff is in test_rt_runtime.py (RT-09).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import time

import pytest

import sys

import old_feed_script as S
from chaos import Chaos
from dls.brain import (
    AutomationEvent, Brain, LightReportEvent, LinkDownEvent, SensorEvent, SnapEvent,
)
from dls.curve import HOME_TZ
from fake_actuator_tcp import FakeActuatorServer
from judge_actuator import FakeActuator
from rt_support import (
    TOKEN, OffsetClock, as_set, load_cfg, logfmt, make_link, make_runtime, memory_sink, need, rt, run,
    sink_records,
    wait_until, write_config,
)
from runtime_rig import Rig
from test_rt_presence import GOLDEN, Listener, presence

BAR = "bar-epp.test"
HOSTS = {"bar_epp": {"host": BAR, "key": ""}, "laundry_ep1": {"host": "laundry-ep1.test", "key": ""},
         "bedroom_epp": {"host": "bedroom-epp.test", "key": ""}}


def adapter(cfg, clock, out, **kw):
    SensorAdapter = rt("adapter", "SensorAdapter")
    try:
        a = SensorAdapter(cfg, dict(HOSTS), out.append, monotonic=lambda: clock[0], **kw)
    except TypeError as exc:
        pytest.fail(f"SensorAdapter lacks monotonic/track_* keywords (INTERFACE-RT.md): {exc}", pytrace=False)
    need(a, "on_tick", "SensorAdapter")
    return a


def target(a, x_mm: float, y_mm: float, speed: float = 0.0, slot: int = 1) -> None:
    a.on_state(BAR, f"target_{slot}_x", x_mm, "mm")
    a.on_state(BAR, f"target_{slot}_y", y_mm, "mm")
    a.on_state(BAR, f"target_{slot}_speed", speed, "mm/s")


def tracks(out):
    return [e.track for e in out if isinstance(e, SensorEvent) and e.sensor_id == "bar_epp" and e.track is not None]


# ------------------------------------------------------------------ item 3: still vs moving target
@pytest.fixture(scope="module")
def cfg(tmp_path_factory):
    return load_cfg(write_config(tmp_path_factory.mktemp("rt_r4"), shadow=False))


def test_r4_still_target_is_never_motion(cfg):
    clock, out = [0.0], []
    a = adapter(cfg, clock, out)
    a.on_up(BAR)
    a.on_state(BAR, "occupancy", True, None)
    a.on_state(BAR, "tracking_presence", True, None)
    for s in range(180):                       # 3 min, radar jitter of +-20 mm around one spot
        clock[0] = float(s)
        target(a, 1000 + (20 if s % 2 else -20), 2000 + (15 if s % 3 else -15))
        a.on_tick(BAR)
    assert True not in tracks(out), f"a still target became motion: {tracks(out)}"
    assert any(isinstance(e, SensorEvent) and e.occupancy is True for e in out), "still target is presence"


def test_r4_moving_target_is_motion_then_lapses(cfg):
    clock, out = [0.0], []
    a = adapter(cfg, clock, out)
    a.on_up(BAR)
    a.on_state(BAR, "occupancy", True, None)
    a.on_state(BAR, "tracking_presence", True, None)
    first_true = None
    for s in range(200):
        clock[0] = float(s)
        x = 1000 + 400 * min(s // 20, 2)        # moves 0.4 m at s=20 and s=40, then stands still
        target(a, x, 2000, speed=200 if s in (20, 40) else 0)
        a.on_tick(BAR)
        if first_true is None and True in tracks(out):
            first_true = s
    assert first_true is not None and 20 <= first_true <= 22, f"motion seen at {first_true}, want at the 0.4 m move"
    assert tracks(out)[-1] is False, "motion must lapse once the target has stood still for the window"


def test_r4_jump_between_slots_is_not_motion(cfg):
    """Displacement counts only within one target slot."""
    clock, out = [0.0], []
    a = adapter(cfg, clock, out)
    a.on_up(BAR)
    a.on_state(BAR, "occupancy", True, None)
    a.on_state(BAR, "tracking_presence", True, None)
    for s in range(90):
        clock[0] = float(s)
        target(a, 1000, 2000, slot=1)
        target(a, 3000, 500, slot=2)           # a second, still target far away
        a.on_tick(BAR)
    assert True not in tracks(out)


def _simulate(cfg, moving: bool, hours: float = 3.0, dt: int = 2):
    """Adapter -> real Brain -> judge FakeActuator from 22:50 into the sensor night window (the
    stuck-static guard's window, spec 8.1). Returns the real level of 331 over time."""
    clock, out = [0.0], []
    a = adapter(cfg, clock, out)
    t0 = datetime(2026, 12, 2, 22, 50, tzinfo=HOME_TZ)
    fa = FakeActuator(cfg)
    brain = Brain(cfg)
    brain.step(t0, [AutomationEvent(True), SnapEvent(fa.snapshot(t0))])
    a.on_up(BAR)
    a.on_state(BAR, "occupancy", True, None)
    a.on_state(BAR, "tracking_presence", True, None)
    a.on_state(BAR, "motion", True, None)      # a person walks in: PIR, presence and a moving target
    levels = []
    reports: list = []
    for s in range(dt, int(hours * 3600), dt):
        now = t0 + timedelta(seconds=s)
        clock[0] = float(s)
        if s == 10:
            a.on_state(BAR, "motion", False, None)
        if s < 90:                                   # the person walks in: the target moves
            x = 500 + 400 * ((s // 10) % 2)
        elif moving:                                 # then keeps moving 0.4 m every 30 s ...
            x = 1700 + 400 * ((s // 30) % 2)
        else:                                        # ... or sits still (radar jitter only)
            x = 1700 + (10 if s % 4 else 0)
        target(a, x, 2500)
        a.on_tick(BAR)
        events = list(out) + [LightReportEvent(r) for r in reports]
        out.clear()
        for c in brain.step(now, events):
            fa.submit(c, now)
        fa.run_until(now)
        fa.tick(now)
        reports = fa.pop_reports(now)
        levels.append((s, fa.real_level(331, now)))
    return levels


def test_r4_still_target_reaches_the_stuck_static_guard(cfg):
    still = _simulate(cfg, moving=False)
    moving = _simulate(cfg, moving=True)
    assert max(lv for _s, lv in still) > 0, "the walk-in did not light the room (scenario broken)"
    lit_then_dark = [s for s, lv in still if lv == 0 and s > 60]
    assert lit_then_dark, "a still LD2450 target held the room lit for 3 h: the stuck-static guard was defeated"
    assert all(lv > 0 for s, lv in moving if s > 60), "a moving target must keep the room lit"


# ------------------------------------------------------------------ item 5: boot-id double SNAP
class HookedServer(FakeActuatorServer):
    """Fake actuator that can change a light just before answering each SNAP."""

    before_snap = None

    async def _snap(self, c):
        if self.before_snap is not None:
            self.before_snap(self)
        await super()._snap(c)


async def _boot_change(cfg, before_snap):
    srv = HookedServer(cfg, token=TOKEN, clock=OffsetClock())
    port = await srv.start()
    events: list = []
    link = make_link(port, events, watch_ids=cfg.watched_light_ids, backoff_s=(0.2, 0.2), snap_s=600.0)
    task = asyncio.ensure_future(link.run())
    try:
        assert await wait_until(lambda: any(isinstance(e, SnapEvent) for e in events), 4)
        first_cid = srv.authed_conns()[0].cid
        assert sum(1 for ln in srv.rx(first_cid) if ln.line == "SNAP") == 1, "first start needs one SNAP"
        k = len(events)
        srv.new_boot()
        srv.before_snap = before_snap
        srv.drop_brain()
        assert await wait_until(lambda: any(isinstance(e, SnapEvent) for e in events[k:]), 8), \
            "no reconcile after the actuator reboot"
        cid = srv.authed_conns()[-1].cid
        snaps = [ln for ln in srv.rx(cid) if ln.line == "SNAP"]
        return srv, link, events[k:], snaps
    finally:
        await asyncio.wait_for(link.stop(), 3)
        try:
            await asyncio.wait_for(task, 5)
        except Exception:
            task.cancel()
        await srv.close()


def test_r4_boot_change_waits_for_two_agreeing_snaps(cfg):
    async def body():
        srv, link, evs, snaps = await _boot_change(cfg, None)
        assert len(snaps) == 2, f"{len(snaps)} SNAPs after a reboot with stable levels, want 2"
        assert snaps[1].t - snaps[0].t >= 0.9, "retries are spaced about one second apart"
        recon = [e for e in evs if isinstance(e, SnapEvent)]
        assert recon[0].reconcile is True
        assert not any("stabil" in s.lower() for s in as_set(link.alerts))

    run(body())


def test_r4_boot_change_unstable_levels_cap_at_three_with_alert(cfg):
    level = [10]

    def churn(srv):
        level[0] += 10
        srv.fa.set_level(568, level[0] % 100, writer="sync")   # the controller is still syncing loads

    async def body():
        srv, link, evs, snaps = await _boot_change(cfg, churn)
        assert len(snaps) == 3, f"{len(snaps)} SNAPs with changing levels, want 3 (the cap)"
        recon = [e for e in evs if isinstance(e, SnapEvent)]
        assert len(recon) >= 1 and recon[0].reconcile is True, "the third SNAP must still be used"
        assert len([e for e in evs if isinstance(e, SnapEvent) and e.reconcile]) == 1, \
            "the unconfirmed SNAPs must not be delivered as reconcile snapshots"
        assert any("stabil" in s.lower() or "reboot" in s.lower() for s in as_set(link.alerts)), \
            f"no alert after three unstable SNAPs: {as_set(link.alerts)}"

    run(body())


# ------------------------------------------------------------------ item 1: start exceptions
@pytest.mark.parametrize("exc", [ImportError("judge: no yaml"), ModuleNotFoundError("judge: no dls2rt"),
                                 ValueError("judge: bad env"), RuntimeError("judge: boom"), OSError("judge: io")])
def test_r4_any_start_exception_keeps_the_legacy_feed(monkeypatch, tmp_path, exc):
    lst = Listener()
    try:
        monkeypatch.setenv("DLS2_ENABLE", "1")
        monkeypatch.setenv("DLS2_ACTUATOR_HOST", "127.0.0.1")
        monkeypatch.setenv("DLS2_ACTUATOR_PORT", str(lst.port))
        monkeypatch.setenv("DLS2_TOKEN", TOKEN)
        monkeypatch.setenv("DLS2_CONFIG", str(write_config(tmp_path, shadow=True, owner=None)))
        monkeypatch.setenv("DLS2_STATE_FILE", str(tmp_path / "s.json"))
        if isinstance(exc, ModuleNotFoundError):
            monkeypatch.setitem(sys.modules, "dls2rt.runtime", None)   # the import itself fails
        else:
            Runtime = rt("runtime", "Runtime")

            def boom(*a, **k):
                raise exc

            monkeypatch.setattr(Runtime, "__init__", boom)
            if hasattr(Runtime, "from_env"):
                monkeypatch.setattr(Runtime, "from_env", staticmethod(boom))
        dp = presence(monkeypatch, "1")
        handle = need(dp, "start_dls2", "dls_presence")()       # must not raise
        assert handle is None
        time.sleep(0.5)
        assert not lst.accepted
        assert S.scripted_day(dp) == GOLDEN["day"], "the 8730 feed changed after a failed DLS 2 start"
    finally:
        lst.close()


# ------------------------------------------------------------------ item 7: L lines per minute
def test_r4_l_lines_per_minute_logged_each_minute(tmp_path, monkeypatch):
    """The 60 s period is scaled to 0.5 s by wrapping asyncio.sleep for that one constant."""
    real_sleep = asyncio.sleep

    async def scaled(delay, *a, **k):
        return await real_sleep(0.5 if delay == 60 else delay, *a, **k)

    monkeypatch.setattr(asyncio, "sleep", scaled)
    cfgp = write_config(tmp_path, shadow=True, owner=None)
    sink = memory_sink()

    async def body():
        # The runtime's own link (no link_factory): the production wiring that counts L lines.
        clock = OffsetClock()
        srv = FakeActuatorServer(load_cfg(cfgp), token=TOKEN, clock=clock)
        await srv.start()
        monkeypatch.setenv("DLS2_ACTUATOR_HOST", "127.0.0.1")
        monkeypatch.setenv("DLS2_ACTUATOR_PORT", str(srv.port))
        monkeypatch.setenv("DLS2_TOKEN", TOKEN)
        rig = Rig(cfgp, tmp_path / "state.json", sinks=[sink], fake_link=True)
        rig.cfg, rig.server = load_cfg(cfgp), srv
        rig.runtime = make_runtime(cfgp, tmp_path / "state.json", link_factory=None, clock=clock, sinks=[sink])
        rig.task = asyncio.ensure_future(rig.runtime.run())
        try:
            assert await wait_until(lambda: any(ln.line == "END" for ln in srv.tx()), 4)
            for lvl in (20, 40, 60, 30):
                srv.hand(568, lvl)
                await real_sleep(0.2)
            await real_sleep(2.0)                    # idle minutes follow
            recs = [logfmt(r["line"]) for r in sink_records(sink) if r["labels"].get("stream") == "link"]
            counts = [int(r["l_lines_per_minute"]) for r in recs if "l_lines_per_minute" in r]
            assert len(counts) >= 4, f"l_lines_per_minute not logged every minute: {counts}"
            assert 0 in counts[-2:], "an idle minute must log 0"
            sent = sum(1 for ln in srv.tx() if ln.line.startswith("L "))
            assert sum(counts) == sent, f"logged {sum(counts)} L lines, the actuator sent {sent}"
        finally:
            await rig.stop()

    run(body())
