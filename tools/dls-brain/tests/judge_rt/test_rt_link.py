"""RT-01 to RT-04 and the link half of RT-06: dls2rt.link against the fake actuator.

Ground truth is the fake server's wire log (fake_actuator_tcp.LogLine) and the
events the link hands to on_event. Timings are scaled (LinkTimings in
seconds, 0.05 s to 3 s). Spec 9.1, plan section 3.
"""

from __future__ import annotations

import asyncio
import time

import pytest

from chaos import Chaos
from dls.brain import (
    AckEvent, AutomationEvent, LightReportEvent, LinkDownEvent, RangeEvent, SceneEvent, SnapEvent,
)
from fake_actuator_tcp import FakeActuatorServer
from rt_support import TOKEN, OffsetClock, as_set, cmd, load_cfg, make_link, run, wait_until, write_config


@pytest.fixture(scope="module")
def cfg(tmp_path_factory):
    return load_cfg(write_config(tmp_path_factory.mktemp("rt_link"), shadow=False))


async def start_pair(cfg, *, chaos=None, automation=True, watch_ids=None, shadow=False, server_kw=None, **tk):
    clock = OffsetClock()
    srv = FakeActuatorServer(cfg, token=TOKEN, clock=clock, automation=automation,
                             chaos=chaos or Chaos(), **(server_kw or {}))
    port = await srv.start()
    events: list = []
    link = make_link(port, events, watch_ids=watch_ids if watch_ids is not None else cfg.watched_light_ids,
                     shadow=shadow, **tk)
    task = asyncio.ensure_future(link.run())
    return srv, link, events, task


async def stop_pair(srv, link, task):
    try:
        await asyncio.wait_for(link.stop(), 3)
    except Exception:
        pass
    try:
        await asyncio.wait_for(task, 5)
    except Exception:
        task.cancel()
    await srv.close()


def ends(srv) -> int:
    return sum(1 for ln in srv.tx() if ln.line == "END")


def of(events, cls):
    return [e for e in events if isinstance(e, cls)]


# ------------------------------------------------------------------ RT-01
def test_rt01_auth_a_line_and_watch_chunks_one_at_a_time(cfg):
    """AUTH <token> 1 first; A line delivered; WATCH then WATCH+ lines of <= 40 ids and <= 200 bytes;
    each WATCH line waits for the answer to the previous one; SNAP only after the last answer."""
    big = list(range(100000, 100100)) + list(cfg.watched_light_ids)

    async def body():
        srv, link, events, task = await start_pair(cfg, watch_ids=big, chaos=Chaos(watch_ok_delay_s=0.05))
        try:
            assert await wait_until(lambda: ends(srv) >= 1, 6), "no reconcile SNAP answered"
            rx = srv.rx()
            assert rx[0].line == f"AUTH {TOKEN} 1", rx[0].line
            watch = [ln for ln in rx if ln.line.startswith("WATCH")]
            assert watch and watch[0].line.startswith("WATCH "), "first watch line must be WATCH (replace)"
            assert all(ln.line.startswith("WATCH+ ") for ln in watch[1:]), [ln.line for ln in watch]
            got: set[int] = set()
            for ln in watch:
                ids = ln.line.split(" ", 1)[1].split(",")
                assert len(ids) <= 40, f"{len(ids)} ids in one line"
                assert len(ln.line.encode()) <= 200, f"{len(ln.line.encode())} bytes: {ln.line[:60]}..."
                got |= {int(x) for x in ids}
            assert got == set(big), "WATCH lines must cover exactly the watched ids"
            oks = [ln for ln in srv.tx() if ln.line == "OK"]
            for k in range(1, len(watch)):
                assert watch[k].t >= oks[k - 1].t, f"WATCH line {k} sent before the answer to line {k - 1}"
            snap = next(ln for ln in rx if ln.line == "SNAP")
            assert snap.t >= oks[len(watch) - 1].t, "SNAP sent before the last WATCH answer"
            assert any(isinstance(e, AutomationEvent) and e.enabled for e in events), "A on not delivered"
        finally:
            await stop_pair(srv, link, task)

    run(body())


def test_rt01_small_watch_set_is_one_line(cfg):
    async def body():
        srv, link, events, task = await start_pair(cfg)
        try:
            assert await wait_until(lambda: ends(srv) >= 1, 4)
            watch = [ln.line for ln in srv.rx() if ln.line.startswith("WATCH")]
            assert len(watch) == 1 and watch[0].startswith("WATCH ")
            assert {int(x) for x in watch[0].split(" ", 1)[1].split(",")} == set(cfg.watched_light_ids)
        finally:
            await stop_pair(srv, link, task)

    run(body())


# ------------------------------------------------------------------ RT-02
def test_rt02_first_snap_of_each_session_is_reconcile(cfg):
    async def body():
        srv, link, events, task = await start_pair(cfg, snap_s=0.4)
        try:
            assert await wait_until(lambda: ends(srv) >= 3, 4), "periodic SNAP not sent every snap_s"
            snaps = of(events, SnapEvent)
            assert snaps[0].reconcile is True
            assert all(s.reconcile is False for s in snaps[1:]), [s.reconcile for s in snaps]
            assert of(events, RangeEvent), "R lines of the SNAP not delivered as RangeEvent"
            n_before = len(events)
            srv.drop_brain()
            assert await wait_until(lambda: len(srv.authed_conns()) >= 2 and ends(srv) >= 5, 6)
            later = [e for e in events[n_before:] if isinstance(e, (SnapEvent, LinkDownEvent))]
            assert isinstance(later[0], LinkDownEvent), "session end must come before the new session's SNAP"
            assert later[1].reconcile is True, "first SNAP of the new session must be reconcile=True"
            assert all(s.reconcile is False for s in later[2:] if isinstance(s, SnapEvent))
        finally:
            await stop_pair(srv, link, task)

    run(body())


def test_rt02_n_gap_sends_snap_not_reconcile(cfg):
    async def body():
        srv, link, events, task = await start_pair(cfg, snap_s=30.0)
        try:
            assert await wait_until(lambda: ends(srv) >= 1, 4)
            await asyncio.sleep(0.1)
            srv.hand(568, 40)  # ordinary report, no gap
            await asyncio.sleep(0.4)
            assert sum(1 for ln in srv.rx() if ln.line == "SNAP") == 1, "SNAP sent without a gap"
            srv.chaos.jump_n = 3
            srv.hand(568, 55)
            assert await wait_until(lambda: sum(1 for ln in srv.rx() if ln.line == "SNAP") == 2, 1.0), \
                "a <n> gap must send SNAP at once"
            assert await wait_until(lambda: ends(srv) >= 2, 1.0)
            await asyncio.sleep(0.05)
            snaps = of(events, SnapEvent)
            assert len(snaps) == 2 and snaps[1].reconcile is False
        finally:
            await stop_pair(srv, link, task)

    run(body())


def test_rt02_new_boot_id_is_not_a_gap(cfg):
    async def body():
        srv, link, events, task = await start_pair(cfg, snap_s=30.0)
        try:
            assert await wait_until(lambda: ends(srv) >= 1, 4)
            for lvl in (20, 30, 40):
                srv.hand(568, lvl)
                await asyncio.sleep(0.1)
            srv.new_boot()          # actuator reboot: <n> restarts at 1 with a new bootId
            srv.drop_brain()
            assert await wait_until(lambda: len(srv.authed_conns()) >= 2 and ends(srv) >= 2, 5)
            cid = srv.authed_conns()[-1].cid
            srv.hand(568, 60)
            await asyncio.sleep(0.5)
            assert sum(1 for ln in srv.rx(cid) if ln.line == "SNAP") == 1, \
                "a new bootId (n restarted) must not count as a gap"
        finally:
            await stop_pair(srv, link, task)

    run(body())


def test_rt02_spontaneous_lines_become_events(cfg):
    async def body():
        srv, link, events, task = await start_pair(cfg, snap_s=30.0)
        try:
            assert await wait_until(lambda: ends(srv) >= 1, 4)
            k = len(events)
            srv.hand(568, 40)                  # Lutron: target, kelvin, ramp are '-'
            srv.hand(478, 70, fade_ms=2000)    # LIFX: target 70
            srv.send_scene("Downstairs", "Max")
            srv.set_automation(False)
            assert await wait_until(lambda: any(isinstance(e, AutomationEvent) and not e.enabled
                                                for e in events[k:]), 1.0)
            assert await wait_until(lambda: any(isinstance(e, LightReportEvent) and e.report.light_id == 478
                                                for e in events[k:]), 1.0)
            reps = [e.report for e in events[k:] if isinstance(e, LightReportEvent)]
            lut = next(r for r in reps if r.light_id == 568)
            assert (lut.level, lut.target, lut.kelvin, lut.ramp_left_ms) == (40, None, None, None)
            assert lut.reported_at is not None and lut.reported_at.tzinfo is not None
            lifx = next(r for r in reps if r.light_id == 478)
            assert lifx.target == 70
            sc = [e for e in events[k:] if isinstance(e, SceneEvent)]
            assert sc and (sc[0].room_key, sc[0].scene_name) == ("Downstairs", "Max")
            # a lost A line is caught by PONG (plan section 3, liveness)
            m = len(events)
            srv.automation = True
            srv.fa.automation = True       # switch on with no A line
            assert await wait_until(lambda: any(isinstance(e, AutomationEvent) and e.enabled
                                                for e in events[m:]), 1.5), \
                "PONG on after A off must deliver AutomationEvent(True)"
        finally:
            await stop_pair(srv, link, task)

    run(body())


def test_rt02_one_snap_in_flight(cfg):
    async def body():
        srv, link, events, task = await start_pair(cfg, snap_s=30.0)
        try:
            assert await wait_until(lambda: ends(srv) >= 1, 4)
            srv.chaos.snap_delay_s = 0.3
            for _ in range(4):
                link.request_snap()
                await asyncio.sleep(0.02)
            await asyncio.sleep(1.0)
            open_snap = False
            for ln in srv.log:
                if ln.dir == "rx" and ln.line == "SNAP":
                    assert not open_snap, "a second SNAP was sent while one was in flight"
                    open_snap = True
                elif ln.dir == "tx" and ln.line == "END":
                    open_snap = False
            assert sum(1 for ln in srv.rx() if ln.line == "SNAP") >= 2, "request_snap() sent nothing"
        finally:
            await stop_pair(srv, link, task)

    run(body())


# ------------------------------------------------------------------ RT-03
def test_rt03_backoff_sequence_and_refused_auth(cfg):
    """Refused AUTH: one LinkDownEvent per session, reconnect after 1, 2, 5, 10, 30, 30 (scaled x0.1)."""
    expected = (0.1, 0.2, 0.5, 1.0, 3.0, 3.0)

    async def body():
        srv, link, events, task = await start_pair(cfg, chaos=Chaos(refuse_auth=True))
        try:
            assert await wait_until(lambda: len(srv.connect_times) >= 7, 14), \
                f"only {len(srv.connect_times)} connection attempts"
            assert "actuator refused AUTH" in as_set(link.alerts)
            for i, exp in enumerate(expected):
                gap = srv.connect_times[i + 1] - (srv.conns[i].closed_at or srv.connect_times[i])
                assert exp * 0.9 - 0.02 <= gap <= exp + 0.35, f"reconnect {i + 1}: waited {gap:.3f} s, want {exp}"
            # Adjudication 1: a session refused at AUTH never reaches reconcile; the brain heard
            # nothing from it, so LinkDownEvent for it is optional. It must never hear A on.
            ended = sum(1 for c in srv.conns if c.closed)
            downs = len(of(events, LinkDownEvent))
            assert downs <= ended, f"{downs} LinkDownEvent for {ended} ended sessions"
            assert not of(events, AutomationEvent) and not of(events, SnapEvent), \
                "a refused session must deliver no Automation state and no SNAP"
        finally:
            await stop_pair(srv, link, task)

    run(body())


def test_rt03_backoff_resets_after_long_session(cfg):
    async def body():
        srv, link, events, task = await start_pair(
            cfg, chaos=Chaos(close_after_s=0.7), backoff_s=(0.3, 1.0, 2.0), backoff_reset_s=0.5)
        try:
            assert await wait_until(lambda: len(srv.connect_times) >= 4, 6)
            for i in range(3):
                gap = srv.connect_times[i + 1] - srv.conns[i].closed_at
                assert gap <= 0.3 + 0.25, f"after a long session the backoff must restart at 1 s (got {gap:.2f})"
            assert len(of(events, LinkDownEvent)) >= 3
        finally:
            await stop_pair(srv, link, task)

    run(body())


def test_rt03_backoff_grows_after_short_sessions(cfg):
    async def body():
        srv, link, events, task = await start_pair(
            cfg, chaos=Chaos(close_after_s=0.1), backoff_s=(0.3, 1.0, 2.0), backoff_reset_s=5.0)
        try:
            assert await wait_until(lambda: len(srv.connect_times) >= 3, 6)
            gap2 = srv.connect_times[2] - srv.conns[1].closed_at
            assert gap2 >= 0.9, f"second reconnect after a short session waited {gap2:.2f} s, want 1.0"
        finally:
            await stop_pair(srv, link, task)

    run(body())


@pytest.mark.parametrize("fault", ["pong_timeout", "oversize_line", "server_close", "watch_err", "silent",
                                   "close_mid_snap"])
def test_rt03_session_end_gives_one_link_down(cfg, fault):
    async def body():
        ch = Chaos(no_pong=fault == "pong_timeout", watch_err=fault == "watch_err", silent=fault == "silent",
                   close_mid_snap=1 if fault == "close_mid_snap" else 0)
        srv, link, events, task = await start_pair(cfg, chaos=ch, backoff_s=(0.3, 3.0), snap_s=30.0)
        try:
            assert await wait_until(lambda: len(srv.conns) >= 1, 3)
            t0 = time.monotonic()
            if fault in ("oversize_line", "server_close"):
                assert await wait_until(lambda: ends(srv) >= 1, 4)
                t0 = time.monotonic()
                if fault == "oversize_line":
                    srv.send_raw("L " + "1" * 250)
                else:
                    srv.drop_brain()
            first = srv.conns[0]
            assert await wait_until(lambda: first.closed, 3), f"{fault}: session not ended"
            if fault == "pong_timeout":
                assert first.closed_at - t0 <= 0.2 + 0.15 + 1.0, "no PONG must end the session"
            if fault == "silent":
                assert first.closed_at - t0 <= 0.5 + 0.5, "no AUTH answer in auth_timeout_s must end the session"
            if fault in PRE_RECONCILE:
                # Adjudication 1 (spec v7 M4 read for its effect): a session that ends before its
                # reconcile SNAP may skip LinkDownEvent, but only if the brain heard nothing that
                # could open a send path: no Automation state, no SNAP, no Ack from that session.
                await asyncio.sleep(0.15)
                assert len(of(events, LinkDownEvent)) <= 1, f"{fault}: {kinds_of(events)}"
                bad = [e for e in events if isinstance(e, (AutomationEvent, SnapEvent, AckEvent))]
                assert not bad, f"{fault}: a session that never reconciled delivered {kinds_of(bad)}"
            else:
                assert await wait_until(lambda: len(of(events, LinkDownEvent)) >= 1, 1.0), \
                    f"{fault}: no LinkDownEvent"
                await asyncio.sleep(0.15)   # before the 0.3 s backoff ends: still exactly one
                assert len(of(events, LinkDownEvent)) == 1, f"{fault}: {kinds_of(events)}"
            assert await wait_until(lambda: len(srv.conns) >= 2, 2.0), f"{fault}: no reconnect"
        finally:
            await stop_pair(srv, link, task)

    run(body())


PRE_RECONCILE = ("watch_err", "silent", "close_mid_snap")


def test_rt03_brain_never_left_on_across_a_session_end(cfg):
    """Adjudication 1, the M4 safety rule: whatever the link chooses about LinkDownEvent for a session
    that never reconciled, the Automation state the brain holds (AutomationEvent on/off, LinkDownEvent
    = off) must be off before every new connection, after sessions that died mid-SNAP, at WATCH or
    at AUTH."""
    async def body():
        clock = OffsetClock()
        srv = FakeActuatorServer(cfg, token=TOKEN, clock=clock)
        port = await srv.start()
        events = StampedList()
        link = make_link(port, events, watch_ids=cfg.watched_light_ids, backoff_s=(0.3, 0.3), snap_s=30.0)
        task = asyncio.ensure_future(link.run())
        try:
            assert await wait_until(lambda: ends(srv) >= 1, 4)
            for fault in ("close_mid_snap", "watch_err", "silent"):
                ends_before = ends(srv)
                assert await wait_until(lambda: srv.brain is not None and ends(srv) >= ends_before, 6)
                srv.chaos.close_mid_snap = 1 if fault == "close_mid_snap" else 0
                srv.chaos.watch_err = fault == "watch_err"
                srv.chaos.silent = fault == "silent"
                n = len(srv.conns)
                srv.drop_brain()                      # end a reconciled session ...
                assert await wait_until(lambda: len(srv.conns) > n and srv.conns[n].closed, 5), fault
                srv.chaos = Chaos()                   # ... the next one died before reconcile
                e0 = ends(srv)
                assert await wait_until(lambda: srv.brain is not None and ends(srv) > e0, 6), \
                    f"{fault}: no reconciled session after the fault"
            for c in srv.conns[1:]:
                on = False
                for ts, ev in events.stamped:
                    if ts >= c.opened:
                        break
                    if isinstance(ev, AutomationEvent):
                        on = ev.enabled
                    elif isinstance(ev, LinkDownEvent):
                        on = False
                assert not on, f"brain still held Automation on when connection {c.cid} opened"
        finally:
            await stop_pair(srv, link, task)

    run(body())


class StampedList(list):
    """A list whose append records the monotonic time, so tests can cut the event stream by time."""

    def __init__(self):
        super().__init__()
        self.stamped: list = []

    def append(self, ev):  # noqa: D401
        self.stamped.append((time.monotonic(), ev))
        super().append(ev)


def kinds_of(events):
    return [type(e).__name__ for e in events]


def test_rt03_unreachable_alert_raised_and_cleared(cfg):
    async def body():
        clock = OffsetClock()
        srv = FakeActuatorServer(cfg, token=TOKEN, clock=clock)
        port = await srv.start()
        await srv.stop_listening()
        events: list = []
        link = make_link(port, events, watch_ids=cfg.watched_light_ids, backoff_s=(0.1, 0.2),
                         unreachable_alert_s=0.5)
        task = asyncio.ensure_future(link.run())
        try:
            # Windows refuses a connect to a closed loopback port only after about 2 s: allow for it
            assert await wait_until(lambda: "DLS2 actuator unreachable" in as_set(link.alerts), 6.0), \
                "no session for unreachable_alert_s must raise 'DLS2 actuator unreachable'"
            await srv.listen_again()
            assert await wait_until(lambda: ends(srv) >= 1, 8.0)
            assert await wait_until(lambda: "DLS2 actuator unreachable" not in as_set(link.alerts), 1.0), \
                "the alert must clear on the next session"
            assert link.connected is True
        finally:
            await stop_pair(srv, link, task)

    run(body())


# ------------------------------------------------------------------ RT-04
def test_rt04_answers_become_ack_events(cfg):
    async def body():
        srv, link, events, task = await start_pair(cfg, snap_s=30.0)
        try:
            assert await wait_until(lambda: ends(srv) >= 1, 4)
            assert not of(events, AckEvent), "AUTH and WATCH answers must never become AckEvent"
            link.send([cmd("SET", 7, 568, 50, 1000)])
            assert await wait_until(lambda: of(events, AckEvent), 1.5)
            srv.chaos.err_next = ["BUSY"]
            link.send([cmd("SET", 8, 568, 60, 1000, priority=True)])
            link.send([cmd("SET", 9, 999, 10, 1000)])        # not watched: ERR 9 LIGHT
            link.send([cmd("CCT", 10, 476, 2700, 2000)])
            assert await wait_until(lambda: len(of(events, AckEvent)) >= 4, 2.0)
            acks = {(a.seq, a.ok, a.reason) for a in of(events, AckEvent)}
            assert (7, True, None) in acks
            assert (8, False, "BUSY") in acks
            assert (9, False, "LIGHT") in acks
            assert (10, True, None) in acks
            wire = [ln.line for ln in srv.device_lines()]
            assert "SET 7 568 50 1000" in wire
            assert "SET 8 568 60 1000 P" in wire
            assert "CCT 10 476 2700 2000" in wire
            n = len(of(events, AckEvent))
            srv.send_raw("ERR")                              # bare ERR, no WATCH waiting
            await asyncio.sleep(0.3)
            assert len(of(events, AckEvent)) == n, "a bare ERR outside WATCH must not be delivered"
            assert not of(events, LinkDownEvent), "a bare ERR does not end the session"
        finally:
            await stop_pair(srv, link, task)

    run(body())


def test_rt04_commands_dropped_while_link_down_not_queued(cfg):
    async def body():
        srv, link, events, task = await start_pair(cfg, snap_s=30.0, backoff_s=(0.3, 0.3))
        try:
            assert await wait_until(lambda: ends(srv) >= 1, 4)
            srv.drop_brain()
            assert await wait_until(lambda: of(events, LinkDownEvent), 1.0)
            link.send([cmd("SET", 21, 568, 30, 1000)])       # link is down: dropped, never queued
            assert await wait_until(lambda: ends(srv) >= 2, 3)
            await asyncio.sleep(0.3)
            assert not any(ln.line.startswith("SET 21 ") for ln in srv.rx()), \
                "a command given while the link was down was sent later"
        finally:
            await stop_pair(srv, link, task)

    run(body())


# ------------------------------------------------------------------ RT-06 (link half)
def test_rt06_shadow_link_never_writes_set_or_cct(cfg):
    async def body():
        srv, link, events, task = await start_pair(cfg, shadow=True, snap_s=0.5)
        try:
            assert await wait_until(lambda: ends(srv) >= 1, 4)
            link.send([cmd("SET", 31, 568, 50, 1000), cmd("CCT", 32, 476, 2700, 2000, priority=True)])
            await asyncio.sleep(0.8)
            assert not srv.device_lines(), [ln.line for ln in srv.device_lines()]
            assert ends(srv) >= 2, "a shadow link still does AUTH, WATCH, SNAP and PING"
        finally:
            await stop_pair(srv, link, task)

    run(body())
