"""RT-05, RT-06 (runtime), RT-08, RT-09, RT-10, RT-11 and the Ack/LinkDown wiring: dls2rt.runtime.

The runtime runs in-process with a real dls.brain.Brain (or a scripted
subclass that only adds faults and records calls) and either the real
ActuatorLink against the fake actuator TCP server, or a FakeLink. Pass and
fail come from the wire log, the injected sinks, Kuma and notify calls, and
the published `alerts`.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
import threading
import time
import urllib.parse

import pytest

from dls.brain import AckEvent, AutomationEvent, LinkDownEvent, PhoneEvent, SensorEvent, SnapEvent
from rt_support import (
    FakeLink, OffsetClock, as_set, cmd, logfmt, make_runtime, memory_sink, rt, run, script_brain_class,
    sink_records, wait_until, write_config,
)
from runtime_rig import Rig


def laundry_occupied(rig: Rig) -> None:
    rig.submit(SensorEvent("laundry_ep1", occupancy=True))
    rig.submit(SensorEvent("laundry_ep1", pir=True))


def tx_time(srv, text, after=0.0):
    for ln in srv.tx():
        if ln.line == text and ln.t >= after:
            return ln.t
    return None


# ------------------------------------------------------------------ RT-05
def test_rt05_a_on_mid_session_is_answered_by_snap_then_walk_in(tmp_path):
    """JUDGE-R4 adjudication end to end: `A on` sets snapshot_requested; the runtime has the link send
    SNAP within 1 s; the occupied Laundry's walk-in follows that SNAP, never before it."""
    cfgp = write_config(tmp_path, shadow=False)

    async def body():
        rig = await Rig(cfgp, tmp_path / "state.json", automation=False).start()
        srv = rig.server
        try:
            laundry_occupied(rig)
            assert await wait_until(lambda: sum(1 for ln in srv.tx() if ln.line == "END") >= 1, 5), \
                "no reconcile SNAP in the first session"
            await asyncio.sleep(1.5)
            assert not srv.device_lines(), "commands sent while Automation was off"
            srv.set_automation(True)
            t_on = srv.tx()[-1].t
            assert srv.tx()[-1].line == "A on"
            assert await wait_until(lambda: any(ln.line == "SNAP" and ln.t > t_on for ln in srv.rx()), 1.0), \
                "snapshot_requested after A on was not answered by a SNAP within 1 s"
            assert await wait_until(lambda: any(ln.line.startswith("SET ") and " 568 " in ln.line
                                                for ln in srv.device_lines()), 3.0), "no Laundry walk-in after A on"
            snap_end = tx_time(srv, "END", after=t_on)
            first_set = next(ln for ln in srv.device_lines() if " 568 " in ln.line)
            assert snap_end is not None and first_set.t >= snap_end, \
                "the A on walk-in must wait for the SNAP answer (spec 9.4 M6)"
            assert rig.task_error() is None
        finally:
            await rig.stop()

    run(body())


def test_rt05_walk_in_after_first_session_a_on(tmp_path):
    cfgp = write_config(tmp_path, shadow=False)

    async def body():
        rig = await Rig(cfgp, tmp_path / "state.json", automation=True).start()
        srv = rig.server
        try:
            laundry_occupied(rig)
            assert await wait_until(lambda: any(" 568 " in ln.line for ln in srv.device_lines()), 5.0), \
                "no Laundry walk-in in the first session"
            end = tx_time(srv, "END")
            first = next(ln for ln in srv.device_lines() if " 568 " in ln.line)
            assert end is not None and first.t >= end
        finally:
            await rig.stop()

    run(body())


# ------------------------------------------------------------------ RT-06 (runtime)
def test_rt06_shadow_runtime_sends_nothing_and_logs_would(tmp_path):
    cfgp = write_config(tmp_path, shadow=True, owner=None)
    sink = memory_sink()
    Brain = script_brain_class()

    async def body():
        rig = await Rig(cfgp, tmp_path / "state.json", automation=True, sinks=[sink], brain_factory=Brain,
                        link_kw=dict(snap_s=1.0)).start()
        srv = rig.server
        try:
            laundry_occupied(rig)
            undrained = []
            start = time.monotonic()
            handed = False
            while time.monotonic() < start + 4.0:
                for b in Brain.instances:
                    if b.shadow_log or b.writer_log:
                        undrained.append((len(b.shadow_log), len(b.writer_log)))
                if not handed and time.monotonic() > start + 2.5:
                    srv.hand(568, 30)      # the old DLS writes the light: a writer line
                    handed = True
                await asyncio.sleep(0.05)
            assert not srv.device_lines(), [ln.line for ln in srv.device_lines()]
            assert not undrained, f"shadow_log/writer_log not drained after a step: {undrained[:3]}"
            recs = sink_records(sink)
            would = [r for r in recs if r["labels"].get("stream") == "would"]
            assert would, "shadow walk-in produced no would-be line"
            assert all(r["labels"].get("job") == "dls2" and r["labels"].get("mode") == "shadow" for r in would)
            f = logfmt(would[0]["line"])
            for key in ("light", "kind", "value", "fade_ms"):
                assert key in f, f"would line lacks {key}=: {would[0]['line']}"
            assert any(logfmt(r["line"]).get("light") == "568" for r in would)
            assert any(r["labels"].get("stream") == "writer" for r in recs), "light reports produced no writer line"
            assert all(b.outside_saves == 0 for b in Brain.instances)
            assert not (tmp_path / "state.json").exists(), "a state file was written in shadow"
        finally:
            await rig.stop()
        assert all(b.outside_saves == 0 for b in Brain.instances), "runtime called save() in shadow"

    run(body())


# ------------------------------------------------------------------ wiring
def test_rt_wiring_ack_and_link_down_reach_the_brain(tmp_path):
    cfgp = write_config(tmp_path, shadow=False)
    sent = {"done": False}

    def commands_fn(brain, idx, now):
        seen_snap = any(isinstance(e, SnapEvent) for e in brain.events_seen)
        seen_on = any(isinstance(e, AutomationEvent) and e.enabled for e in brain.events_seen)
        if seen_snap and seen_on and not sent["done"]:
            sent["done"] = True
            return [cmd("SET", 950, 568, 40, 1000)]
        return None

    Brain = script_brain_class(commands_fn=commands_fn)

    async def body():
        rig = await Rig(cfgp, tmp_path / "state.json", brain_factory=Brain,
                        link_kw=dict(backoff_s=(0.6, 1.0))).start()
        srv = rig.server
        try:
            assert await wait_until(lambda: any(ln.line.startswith("SET 950 ") for ln in srv.rx()), 5), \
                "runtime did not pass the brain's command to the link"
            b = Brain.instances[-1]
            assert await wait_until(lambda: any(isinstance(e, AckEvent) and e.seq == 950 and e.ok
                                                for e in b.events_seen), 2), "OK 950 did not reach the brain"
            srv.drop_brain()
            await asyncio.sleep(0.4)
            downs = [e for e in b.events_seen if isinstance(e, LinkDownEvent)]
            assert len(downs) == 1, f"{len(downs)} LinkDownEvent for one session end"
            k = len(b.events_seen)
            assert await wait_until(lambda: any(isinstance(e, SnapEvent) and e.reconcile
                                                for e in b.events_seen[k:]), 4), "no reconcile SNAP after reconnect"
        finally:
            await rig.stop()

    run(body())


# ------------------------------------------------------------------ RT-08
def test_rt08_next_deadline_stepped_within_50ms(tmp_path):
    cfgp = write_config(tmp_path, shadow=False)
    plan: dict = {"target": None, "hit": False}

    def deadline(brain):
        if plan["target"] is not None and not plan["hit"]:
            return plan["target"]
        return None

    Brain = script_brain_class(deadline=deadline)
    clock = OffsetClock()

    async def body():
        rig = await Rig(cfgp, tmp_path / "state.json", fake_link=True, brain_factory=Brain, clock=clock).start()
        try:
            assert await wait_until(lambda: Brain.instances and Brain.instances[-1].n >= 2, 4)
            now = clock.now()
            whole = now.replace(microsecond=0) + timedelta(seconds=1)
            target = whole + timedelta(milliseconds=450)    # between two whole-second ticks
            plan["target"] = target
            rig.submit(PhoneEvent("judge", True))         # a step, so the new deadline is read at once
            b = Brain.instances[-1]
            assert await wait_until(lambda: any(t >= target for t in b.step_times), 3)
            plan["hit"] = True
            after = [t for t in b.step_times if t >= target]
            late = (after[0] - target).total_seconds()
            assert late <= 0.05, f"deadline stepped {late * 1000:.0f} ms late (limit 50 ms)"
        finally:
            await rig.stop()

    run(body())


def test_rt08_past_deadline_steps_at_once(tmp_path):
    cfgp = write_config(tmp_path, shadow=False)
    plan = {"until": -1}

    def deadline(brain):
        if brain.n < plan["until"]:
            return brain.step_times[-1] - timedelta(seconds=1)
        return None

    Brain = script_brain_class(deadline=deadline)

    async def body():
        rig = await Rig(cfgp, tmp_path / "state.json", fake_link=True, brain_factory=Brain).start()
        try:
            assert await wait_until(lambda: Brain.instances and Brain.instances[-1].n >= 2, 4)
            b = Brain.instances[-1]
            start = b.n
            plan["until"] = start + 4
            rig.submit(PhoneEvent("judge", True))
            assert await wait_until(lambda: b.n >= start + 4, 1.0), "a deadline in the past must step at once"
            gaps = [b.step_mono[i + 1] - b.step_mono[i] for i in range(start, start + 3)]
            assert max(gaps) <= 0.05, f"gaps between past-deadline steps: {gaps}"
        finally:
            await rig.stop()

    run(body())


def test_rt08_event_wakes_the_loop_at_once(tmp_path):
    cfgp = write_config(tmp_path, shadow=False)
    Brain = script_brain_class()

    async def body():
        rig = await Rig(cfgp, tmp_path / "state.json", fake_link=True, brain_factory=Brain).start()
        try:
            assert await wait_until(lambda: Brain.instances and Brain.instances[-1].n >= 2, 4)
            b = Brain.instances[-1]
            await asyncio.sleep(0.3)
            k = b.n
            t0 = time.monotonic()
            rig.submit(PhoneEvent("judge", True))
            assert await wait_until(lambda: b.n > k, 1.0)
            assert b.step_mono[k] - t0 <= 0.1, "an event must wake the loop at once (S1 budget 300 ms)"
            assert any(isinstance(e, PhoneEvent) for e in b.events_seen)
        finally:
            await rig.stop()

    run(body())


def test_rt08_whole_second_ticks(tmp_path):
    cfgp = write_config(tmp_path, shadow=False)
    Brain = script_brain_class()

    async def body():
        rig = await Rig(cfgp, tmp_path / "state.json", fake_link=True, brain_factory=Brain).start()
        try:
            await asyncio.sleep(3.5)
            b = Brain.instances[-1]
            assert b.n >= 3, f"only {b.n} steps in 3.5 s without events"
            for t in b.step_times[1:]:
                assert t.tzinfo is not None
            frac = [t.microsecond / 1e6 for t in b.step_times[1:]]
            assert sum(1 for f in frac if f <= 0.05 or f >= 0.95) >= 2, f"ticks not on whole seconds: {frac}"
        finally:
            await rig.stop()

    run(body())


# ------------------------------------------------------------------ RT-09
def test_rt09_step_exception_alerts_and_loop_runs_on(tmp_path):
    cfgp = write_config(tmp_path, shadow=False)
    Brain = script_brain_class(raise_steps={2, 3, 4}, commands={6: [cmd("SET", 901, 568, 45, 1000)]})

    async def body():
        rig = await Rig(cfgp, tmp_path / "state.json", fake_link=True, brain_factory=Brain).start()
        try:
            for _ in range(8):
                rig.submit(PhoneEvent("judge", True))
                await asyncio.sleep(0.08)
            assert await wait_until(lambda: Brain.instances[-1].n >= 7, 4), "loop stopped after a step exception"
            assert "DLS2 step failed: RuntimeError" in as_set(rig.runtime.alerts)
            link = rig.links[-1]
            assert await wait_until(lambda: any(c.seq == 901 for c in link.sent), 2), \
                "commands of later steps must still be sent"
            assert rig.task_error() is None
            assert len(Brain.instances) == 1, "three failures must not rebuild the brain"
        finally:
            await rig.stop()

    run(body())


def _ten_failures(rig):
    async def go():
        for _ in range(14):
            rig.submit(PhoneEvent("judge", True))
            await asyncio.sleep(0.06)
    return go()


def test_rt09_ten_failures_rebuild_the_brain_after_30s(tmp_path):
    """Adjudication 2 (Fable item 6): after ten failed steps the brain is rebuilt after a 30 s wait,
    not at once; the old link is closed for the wait."""
    cfgp = write_config(tmp_path, shadow=False)
    Brain = script_brain_class(raise_always=True)

    async def body():
        rig = await Rig(cfgp, tmp_path / "state.json", fake_link=True, brain_factory=Brain).start()
        try:
            await _ten_failures(rig)
            t_fail = time.monotonic()
            await asyncio.sleep(3.0)
            assert len(Brain.instances) == 1, "rebuilt at once: the 30 s backoff is missing"
            assert rig.links[0].stopped, "the old link must be closed during the rebuild wait"
            assert await wait_until(lambda: len(Brain.instances) >= 2, 32), "no rebuild after the 30 s wait"
            waited = time.monotonic() - t_fail
            assert 28.0 <= waited <= 33.0, f"rebuild after {waited:.1f} s, want about 30 s"
            assert rig.task_error() is None
        finally:
            await rig.stop()

    run(body(), timeout=60)


def test_rt09_stop_interrupts_the_rebuild_wait(tmp_path):
    cfgp = write_config(tmp_path, shadow=False)
    Brain = script_brain_class(raise_always=True)

    async def body():
        rig = await Rig(cfgp, tmp_path / "state.json", fake_link=True, brain_factory=Brain).start()
        await _ten_failures(rig)
        await asyncio.sleep(1.0)
        t0 = time.monotonic()
        await asyncio.wait_for(rig.runtime.stop(), 6)
        await asyncio.wait_for(rig.task, 6)
        assert time.monotonic() - t0 <= 5.0, "shutdown must interrupt the 30 s rebuild wait"
        assert len(Brain.instances) == 1, "no rebuild after a stop"

    run(body())


# ------------------------------------------------------------------ RT-10
@pytest.mark.parametrize("shadow", [False, True])
def test_rt10_stop_from_another_thread_saves_once_and_exits(tmp_path, shadow):
    cfgp = write_config(tmp_path, shadow=shadow, owner=None if shadow else "brain")
    Brain = script_brain_class()
    FakeLink.instances.clear()
    runtime = make_runtime(cfgp, tmp_path / "state.json", clock=OffsetClock(), brain_factory=Brain,
                           link_factory=lambda **kw: FakeLink(**kw))
    request_stop = getattr(runtime, "request_stop", None)
    if request_stop is None:
        pytest.fail("dls2rt.runtime.Runtime has no request_stop (see INTERFACE-RT.md)", pytrace=False)
    errors: list = []

    def target():
        try:
            asyncio.run(runtime.run())
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)

    th = threading.Thread(target=target, daemon=True)
    th.start()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not (Brain.instances and Brain.instances[-1].n >= 2):
        time.sleep(0.05)
    assert Brain.instances and Brain.instances[-1].n >= 2, "runtime did not step"
    t0 = time.monotonic()
    request_stop()          # what the SIGTERM handler in dls_presence calls
    th.join(5.0)
    assert not th.is_alive(), "runtime did not exit within 5 s of the stop request"
    assert time.monotonic() - t0 <= 5.0
    assert not errors, errors
    saves = sum(b.outside_saves for b in Brain.instances)
    if shadow:
        assert saves == 0, "save() must never be called in shadow"
    else:
        assert saves == 1, f"save() called {saves} times on stop, want exactly 1"
    assert FakeLink.instances and FakeLink.instances[-1].stopped, "the link was not closed on stop"


# ------------------------------------------------------------------ RT-11
def _query(url: str) -> dict[str, str]:
    q = urllib.parse.urlparse(url).query
    return {k: v[0] for k, v in urllib.parse.parse_qs(q).items()}


def test_rt11_kuma_push_unit():
    KumaPush = rt("alerts", "KumaPush")
    calls: list[str] = []
    try:
        k = KumaPush("https://kuma.example/api/push/judge", http=calls.append, interval_s=60.0)
    except TypeError as exc:
        pytest.fail(f"KumaPush signature differs from INTERFACE-RT.md: {exc}", pytrace=False)
    k.report([], 0.0)
    k.report(["Laundry sensor lost"], 1.0)
    assert calls and _query(calls[-1]) == {"status": "down", "msg": "Laundry sensor lost"}, calls
    n = len(calls)
    k.report(["Laundry sensor lost"], 2.0)
    assert len(calls) == n, "no repeat before interval_s"
    k.report(["Laundry sensor lost", "DLS2 step failed: RuntimeError"], 62.0)
    q = _query(calls[-1])
    assert q["status"] == "down" and set(q["msg"].split("; ")) == {"Laundry sensor lost",
                                                                    "DLS2 step failed: RuntimeError"}
    k.report([], 63.0)
    assert _query(calls[-1]) == {"status": "up", "msg": "OK"}, "up must be pushed at once when the set empties"
    n = len(calls)
    k.report([], 64.0)
    assert len(calls) == n
    k.report([], 124.0)
    assert len(calls) == n + 1 and _query(calls[-1])["status"] == "up", "up repeats every interval_s"


def test_rt11_alert_edges_reach_kuma_and_notify_once(tmp_path):
    cfgp = write_config(tmp_path, shadow=False)
    extra: list[str] = []
    Brain = script_brain_class(alerts=extra)
    KumaPush = rt("alerts", "KumaPush")
    pushes: list[tuple[float, str]] = []
    notes: list[tuple[float, str, str]] = []
    kuma = KumaPush("https://kuma.example/api/push/judge", http=lambda u: pushes.append((time.monotonic(), u)),
                    interval_s=0.5)

    def notify(subject, body):
        notes.append((time.monotonic(), subject, body))
        return True

    async def body():
        rig = await Rig(cfgp, tmp_path / "state.json", fake_link=True, brain_factory=Brain, kuma=kuma,
                        notify=notify).start()
        try:
            await asyncio.sleep(1.5)
            t_on = time.monotonic()
            extra.append("judge alert A")
            assert await wait_until(lambda: any(t >= t_on and _query(u)["status"] == "down" for t, u in pushes), 1.3), \
                "Kuma down not pushed when the alert appeared"
            down = next(u for t, u in pushes if t >= t_on and _query(u)["status"] == "down")
            assert "judge alert A" in _query(down)["msg"]
            assert "judge alert A" in as_set(rig.runtime.alerts)
            await asyncio.sleep(1.6)
            assert sum(1 for t, _s, _b in notes if t >= t_on) == 1, "one notify per appearance"
            assert sum(1 for t, u in pushes if t >= t_on and _query(u)["status"] == "down") >= 2, \
                "down must repeat every interval_s while the alert stays"
            t_off = time.monotonic()
            extra.clear()
            assert await wait_until(lambda: any(t >= t_off and _query(u)["status"] == "up" for t, u in pushes), 1.3), \
                "Kuma up not pushed when the set emptied"
            # Adjudication 1: the Mailrise message for a clearing may wait for the 10-minute
            # per-alert cooldown (review minor, accepted); the alert state itself clears at once.
            assert "judge alert A" not in as_set(rig.runtime.alerts), "the alert must clear at once"
            await asyncio.sleep(1.5)
            assert sum(1 for t, _s, _b in notes if t >= t_off) <= 1, "at most one notify per clearing"
            assert "judge alert A" not in as_set(rig.runtime.alerts)
        finally:
            await rig.stop()

    run(body())
