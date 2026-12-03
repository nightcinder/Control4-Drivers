"""Self-tests of the judge's world: the imperfect fake actuator and sim lux.

These do not involve the brain (except the closed-loop lux test at the end);
they prove the harness does what spec 14 asks of it, so a brain failure is
the brain's and not the harness's.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

import pytest

import judge_adapter as A
from judge_actuator import FakeActuator
from judge_harness import Rig
from dls.curve import HOME_TZ

T0 = datetime(2026, 12, 2, 18, 0, tzinfo=HOME_TZ)


@dataclass
class Cmd:
    kind: str
    seq: int
    light_id: int
    value: int
    fade_ms: int
    priority: bool
    transition: str = "test"


def s(x: float) -> timedelta:
    return timedelta(seconds=x)


def test_world_queue_two_lanes_priority_first_fifo_and_gap(jcfg):
    a = FakeActuator(jcfg, gap_s=0.1)
    a.submit(Cmd("SET", 1, 331, 10, 30000, False), T0)
    a.submit(Cmd("SET", 2, 333, 10, 30000, False), T0)
    a.submit(Cmd("SET", 3, 335, 45, 2000, True), T0)
    a.submit(Cmd("SET", 4, 568, 80, 1000, True), T0)
    a.run_until(T0 + s(1))
    order = [(d.seq, round((d.time - T0).total_seconds(), 3)) for d in a.delivered]
    assert order == [(3, 0.0), (4, 0.1), (1, 0.2), (2, 0.3)]


def test_world_idle_queue_sends_at_once(jcfg):
    a = FakeActuator(jcfg, gap_s=0.1)
    a.submit(Cmd("SET", 1, 331, 10, 30000, False), T0)
    a.run_until(T0 + s(5))
    a.submit(Cmd("SET", 2, 331, 11, 30000, False), T0 + s(5))
    a.run_until(T0 + s(5))
    assert [d.time for d in a.delivered] == [T0, T0 + s(5)]


def test_world_newer_set_replaces_queued_set(jcfg):
    a = FakeActuator(jcfg, gap_s=0.1)
    a.submit(Cmd("SET", 1, 333, 10, 30000, False), T0)
    a.submit(Cmd("SET", 2, 331, 10, 30000, False), T0)
    a.submit(Cmd("SET", 3, 331, 12, 30000, True), T0)
    a.run_until(T0 + s(1))
    assert [d.seq for d in a.delivered] == [3, 1]
    assert [(d.seq, d.result) for d in a.refused] == [(2, "REPLACED")]


def test_world_drop_delay_reorder_reports(jcfg):
    a = FakeActuator(jcfg, gap_s=0.0)
    a.drop_reports(331, 1)
    a.delay_reports(333, s(3))
    a.submit(Cmd("SET", 1, 331, 10, 1000, False), T0)
    a.submit(Cmd("SET", 2, 333, 20, 1000, False), T0)
    a.submit(Cmd("SET", 3, 335, 30, 1000, False), T0)
    a.run_until(T0)
    assert [r.light_id for r in a.pop_reports(T0)] == [335]
    assert [r.light_id for r in a.pop_reports(T0 + s(3))] == [333]
    a.reorder_window = s(2)
    a.hand(331, 40, T0 + s(10))
    a.hand(333, 50, T0 + s(10.5))
    assert a.pop_reports(T0 + s(11)) == []
    assert [r.light_id for r in a.pop_reports(T0 + s(12))] == [333, 331]


def test_world_snap_reports_real_levels_including_hands_while_disconnected(jcfg):
    a = FakeActuator(jcfg)
    a.submit(Cmd("SET", 1, 331, 45, 2000, True), T0)
    a.run_until(T0)
    a.pop_reports(T0)
    a.connected = False
    a.hand(331, 12, T0 + s(30))
    assert a.pop_reports(T0 + s(31)) == []
    snap = {r.light_id: r for r in a.snapshot(T0 + s(40))}
    assert snap[331].level == 12
    assert a.real_level(331, T0 + s(1)) == pytest.approx(22.5)
    assert a.real_level(331, T0 + s(20)) == 45


def test_world_lifx_ramp_reports_vs_single_report(jcfg):
    a = FakeActuator(jcfg)
    a.hand(478, 60, T0, fade_ms=3000)
    for k in range(1, 6):
        a.tick(T0 + s(k))
    many = a.pop_reports(T0 + s(6))
    assert len(many) >= 3 and all(r.target == 60 for r in many)
    b = FakeActuator(jcfg, lifx_single_report=True)
    b.hand(478, 60, T0)
    for k in range(1, 6):
        b.tick(T0 + s(k))
    assert len(b.pop_reports(T0 + s(6))) == 1


def test_world_unreadable_light_reports_dash(jcfg):
    a = FakeActuator(jcfg)
    a.lights[333].unreadable = True
    snap = {r.light_id: r for r in a.snapshot(T0)}
    assert snap[333].level is None and snap[331].level == 0


def test_world_cct_outside_reported_range_is_refused(jcfg):
    a = FakeActuator(jcfg)
    a.lights[478].krange = (2700, 6500)
    a.submit(Cmd("CCT", 1, 478, 2500, 1000, False), T0)
    a.submit(Cmd("CCT", 2, 331, 3000, 1000, False), T0 + s(1))
    a.run_until(T0 + s(2))
    assert [(d.seq, d.result) for d in a.refused] == [(1, "RANGE"), (2, "LIGHT")]


def test_world_sim_lux_includes_lights_own_output(jcfg, tmp_path):
    r = Rig(jcfg, T0, tmp_path, ambient={"bar_epp": 2.0})
    dark = r.measured_lux("bar_epp", T0)
    for lid in (331, 333, 335):
        r.act.set_level(lid, 100)
    lit = r.measured_lux("bar_epp", T0)
    assert dark == pytest.approx(2.0)
    assert lit == pytest.approx(2.0 + 13.3)


def test_world_restart_rereads_like_the_real_sources(jcfg, tmp_path):
    """ESPHome re-sends at +1 s, phones at the next 60 s poll, the robot bridge at
    its next 300 s slot. Recorded through a wrapper around the adapter's step."""
    seen: list[tuple[datetime, str]] = []
    real_step = A.step

    def spy(brain, now, events):
        for e in events:
            seen.append((now, type(e).__name__))
        return real_step(brain, now, events)
    A.step = spy
    try:
        r = Rig(jcfg, T0, tmp_path)
        r.restart("18:00:10")
        r.run_until("18:06")
    finally:
        A.step = real_step
    after = [(t, n) for t, n in seen if t >= r.t("18:00:10")]
    assert (r.t("18:00:10"), "SnapEvent") in after
    assert any(n == "SensorEvent" and t == r.t("18:00:11") for t, n in after)
    assert any(n == "PhoneEvent" and t == r.t("18:01:00") for t, n in after)
    assert any(n == "RobotEvent" and t == r.t("18:05:00") for t, n in after)
    assert not any(n == "RobotEvent" and t < r.t("18:05:00") for t, n in after)


# ---------------------------------------------------------------- closed daylight loop (brain)
def test_LUX_closed_loop_daytime_settles_at_measured_level(jcfg, tmp_path):
    """June noon, steady ambient 6 lux at the bar EPP (ESPHome reports on change; the
    lights' own light is added). Estimate 6 -> factor 0.6 -> 70 x 0.6 = 42. The
    ceilings settle there and do not hunt."""
    r = Rig(jcfg, datetime(2026, 6, 20, 11, 0, tzinfo=HOME_TZ), tmp_path, ambient={"bar_epp": 6.0})
    r.person("living_room", "12:00", "14:30")
    r.run_until("14:00")
    lvl = r.level(331, r.t("13:45"))
    vals = [e.cmd.value for e in r.cmds(331, "12:30", "14:00", kind="SET")]
    rev = sum(1 for a, b, c in zip(vals, vals[1:], vals[2:]) if (b - a) * (c - b) < 0)
    assert 36 <= lvl <= 48 and rev <= 1, f"331 at {lvl:.0f} at 13:45, {rev} reversals\n" + r.describe(331, "12:00", "14:00")
