"""Independent judge test suite for the presence night-path rewrite (J1-J16, spec v3 section 9).

Run from repo root:
    python -m pytest tools/dls-brain/tests/judge_night -q

Rules enforced by every test (spec 9.0 & NEON-BRIEF.md):
- Drive only public inputs (`presence_core` API, legacy `EsphomeWatcher` callbacks with mock
  `APIClient` + `Poller.tick()`, DLS 2 `adapter.on_state` + `Brain.step()`).
- Assert only published outputs (`RoomVerdict`, `edges`, OCC lines on recording transport,
  `OccupancyEvent`s, delivered actuator light commands, published alerts/logs).
- Never read private fields.
- Scripted ground truth only; replay expectations come directly from CSV rows, never from code output.
- Injected clocks throughout; no placeholder data and no invented replay timestamps.
"""

from __future__ import annotations

import copy
from datetime import timedelta
import json
import logging
from pathlib import Path
import tempfile
from typing import Any

import pytest

import judge_night_harness as H
import make_j13_golden as J13


# --------------------------------------------------------------------------- helpers
def _assert_on_timing(rig: Any, room: str, event_t: float, *, check_wake: bool = True) -> None:
    """Enforce R1/G7 timing budget: core edge <= +0.5 s; OCC=1 / people / light <= +2.0 s."""
    edges = [e for e in rig.edges_for(room, since=event_t) if e.kind == "on"]
    assert edges, f"[{rig.target}] expected 'on' edge for {room} after PIR rise at {event_t}"
    edge_dt = edges[0].t - event_t
    assert 0.0 <= edge_dt <= 0.5, (
        f"[{rig.target}] on-edge latency {edge_dt:.3f}s exceeds 0.5 s budget"
    )
    out_t = rig.first_on_output_time(room, since=event_t)
    assert out_t is not None, f"[{rig.target}] no published ON output (OCC=1 / light command) for {room}"
    out_dt = out_t - event_t
    assert 0.0 <= out_dt <= 2.0, (
        f"[{rig.target}] first ON output latency {out_dt:.3f}s exceeds 2.0 s budget"
    )
    if rig.target == "legacy" and check_wake:
        assert rig.woke_on_last_binary(), (
            "[legacy] EsphomeWatcher callback did not set _wake on PIR on-edge (spec 4.5)"
        )


def _feed_replay_span(
    rig: Any,
    rows: list[H.ReplayRow],
    *,
    sensor_filter: set[str] | None = None,
) -> None:
    """Feed CSV change rows in timestamp order, advancing the injected clock to each row."""
    for row in rows:
        if sensor_filter is not None and row.sensor not in sensor_filter:
            continue
        rig.set_binary(row.sensor, row.entity, row.value, at=row.ts)


# --------------------------------------------------------------------------- J1
def test_j01_night_pir_on_2s(target: str, rig_factory) -> None:
    """J1: 02:00, living vacant and dark, bar PIR rises -> core on <= 0.5 s; light/OCC <= 2.0 s."""
    t0 = H.local_dt(2026, 12, 3, 1, 59, 0)
    rig = rig_factory(target, t0)
    assert not rig.is_occupied("living_room")

    ev_dt = H.local_dt(2026, 12, 3, 2, 0, 0)
    rig.advance_to(ev_dt)
    ev_t = rig.now_epoch
    rig.set_binary("bar_epp", "motion", True)

    _assert_on_timing(rig, "living_room", ev_t)
    assert rig.is_occupied("living_room")
    assert rig.current_reason("living_room") == "pir"


# --------------------------------------------------------------------------- J2
def test_j02_day_pir_on_2s(target: str, rig_factory) -> None:
    """J2: 15:00, living vacant and dark, bar PIR rises, person sits with occupancy True ->
    on <= 0.5 s, light/OCC <= 2.0 s; published reason transitions 'pir' -> 'presence'."""
    t0 = H.local_dt(2026, 12, 3, 14, 59, 0)
    rig = rig_factory(target, t0)
    assert not rig.is_occupied("living_room")

    ev_dt = H.local_dt(2026, 12, 3, 15, 0, 0)
    rig.advance_to(ev_dt)
    ev_t = rig.now_epoch
    rig.set_binary("bar_epp", "motion", True)

    _assert_on_timing(rig, "living_room", ev_t)
    assert rig.is_occupied("living_room")
    assert rig.current_reason("living_room") == "pir"

    # Person sits: occupancy True, then PIR falls
    rig.advance_by(5.0)
    rig.set_binary("bar_epp", "occupancy", True)
    rig.advance_by(15.0)
    rig.set_binary("bar_epp", "motion", False)

    assert rig.is_occupied("living_room"), f"[{target}] room dropped when person sat with occupancy=True"
    assert rig.current_reason("living_room") == "presence", (
        f"[{target}] expected reason 'presence', got {rig.current_reason('living_room')!r}"
    )


# --------------------------------------------------------------------------- J3
def test_j03_radar_static_never_on(target: str, rig_factory) -> None:
    """J3: (a) Vacant room at every hour 00:00..23:00: occupancy, static_presence,
    tracking_presence rise with no PIR -> never on, plus multi-hour static no-timer check;
    (b) CSV replay 2026-12-02 23:00 -> 23:25 (ghost, no PIR until 23:24 PIR rise);
    (c) CSV replay of a latched-static night span with no PIR -> zero on edges."""
    # Part (a): all 24 hours 00:00 through 23:00
    day = H.local_dt(2026, 12, 3, 0, 0, 0)
    rig = rig_factory(target, day)
    for hour in range(24):
        t_h = H.local_dt(2026, 12, 3, hour, 0, 0)
        rig.advance_to(t_h, step_s=300.0 if target != "dls2" else 30.0)
        rig.set_binary("bar_epp", "occupancy", True)
        rig.set_binary("bar_epp", "static_presence", True)
        rig.set_binary("bar_epp", "tracking_presence", True)
        rig.advance_by(30.0, step_s=10.0)
        assert not rig.is_occupied("living_room"), (
            f"[{target}] vacant room turned on at {hour:02d}:00 without PIR"
        )
        # Clear before next hour so every hour tests a fresh rising edge
        rig.set_binary("bar_epp", "occupancy", False)
        rig.set_binary("bar_epp", "static_presence", False)
        rig.set_binary("bar_epp", "tracking_presence", False)

    # No-timer check: advance 4 hours with static occupancy=True and PIR=False -> zero edges
    rig.set_binary("bar_epp", "occupancy", True)
    rig.set_binary("bar_epp", "static_presence", True)
    rig.advance_by(4 * 3600.0, step_s=300.0 if target != "dls2" else 60.0)
    assert not rig.edges_for("living_room"), (
        f"[{target}] spurious edges without PIR across 24h + 4h static: {rig.edges_for('living_room')}"
    )
    assert not rig.is_occupied("living_room")

    # Part (b): CSV replay 2026-12-02 23:00 -> 23:25 (ghost with no PIR until 23:24 PIR rise)
    rows = H.load_replay_csv()
    s_ghost = H.local_dt(2026, 12, 2, 23, 0, 0)
    e_ghost = H.local_dt(2026, 12, 2, 23, 25, 0)
    carried, span = H.slice_replay(rows, start=s_ghost, end=e_ghost, sensors={"bar_epp"})
    bar_init = carried.get("bar_epp", {"motion": False, "occupancy": False})
    pir_rises = [
        r for r in span
        if r.sensor == "bar_epp" and r.entity == "motion" and r.value is True
    ]
    assert pir_rises, "CSV 2026-12-02 23:00..23:25 must contain the 23:24 bar PIR rise"
    first_pir_rise = pir_rises[0]
    assert first_pir_rise.ts.hour == 23 and first_pir_rise.ts.minute in (23, 24, 25), (
        f"Unexpected first PIR rise in 23:00..23:25 replay: {first_pir_rise.ts}"
    )

    rig_b = rig_factory(target, s_ghost, initial_states={"bar_epp": bar_init})
    _feed_replay_span(rig_b, span, sensor_filter={"bar_epp"})
    ons = [e for e in rig_b.edges_for("living_room") if e.kind == "on"]
    assert ons, f"[{target}] expected 'on' at the 23:24 PIR rise"
    assert all(e.t >= first_pir_rise.epoch for e in ons), (
        f"[{target}] room turned on before the 23:24 PIR rise: {ons[0]} vs {first_pir_rise.ts}"
    )
    assert ons[0].t - first_pir_rise.epoch <= 0.5, (
        f"[{target}] first on delayed past 0.5 s after 23:24 PIR rise"
    )

    # Part (c): CSV replay of a latched-static night span with zero PIR rises
    # Find a night span (>= 15 min) in the CSV where occupancy or static_presence is True with no PIR True
    s_latched, e_latched = _find_latched_no_pir_night_span(rows)
    carried_c, span_c = H.slice_replay(rows, start=s_latched, end=e_latched, sensors={"bar_epp"})
    bar_init_c = dict(carried_c.get("bar_epp", {}))
    bar_init_c["motion"] = False
    rig_c = rig_factory(target, s_latched, initial_states={"bar_epp": bar_init_c})
    _feed_replay_span(rig_c, span_c, sensor_filter={"bar_epp"})
    rig_c.advance_to(e_latched, step_s=300.0 if target != "dls2" else 60.0)
    assert not [e for e in rig_c.edges_for("living_room") if e.kind == "on"], (
        f"[{target}] latched-static night with no PIR must never turn on"
    )
    assert not rig_c.is_occupied("living_room")


def _find_latched_no_pir_night_span(rows: list[H.ReplayRow]):
    """Locate the longest night span (23:00-07:00) on bar_epp with latched occupancy/static and no PIR."""
    cur_pir = False
    cur_occ = False
    cur_stat = False
    best_span = None
    best_dur = 0.0
    span_start = None
    for r in rows:
        if r.sensor != "bar_epp":
            continue
        if r.entity == "motion":
            cur_pir = bool(r.value)
        elif r.entity == "occupancy":
            cur_occ = bool(r.value)
        elif r.entity == "static_presence":
            cur_stat = bool(r.value)
        is_night = r.ts.hour >= 23 or r.ts.hour < 7
        qualifies = is_night and (not cur_pir) and (cur_occ or cur_stat)
        if qualifies and span_start is None:
            span_start = r.ts
        elif not qualifies and span_start is not None:
            dur = (r.ts - span_start).total_seconds()
            if dur > best_dur:
                best_dur = dur
                best_span = (span_start, r.ts - timedelta(seconds=1))
            span_start = None
    assert best_span is not None and best_dur >= 600.0, (
        "Could not find a >= 10 min latched-static no-PIR night span in replay CSV"
    )
    return best_span


# --------------------------------------------------------------------------- J4
def test_j04_napper_presence_holds_hours(target: str, rig_factory) -> None:
    """J4: 14:00 PIR on; person lies down; occupancy True for 3 h (and 5 h no-timer check),
    no PIR -> stays occupied the whole time with reason 'presence', zero edges from time alone."""
    t0 = H.local_dt(2026, 12, 3, 13, 59, 0)
    rig = rig_factory(target, t0)

    t_on = H.local_dt(2026, 12, 3, 14, 0, 0)
    rig.advance_to(t_on)
    rig.set_binary("bar_epp", "motion", True)
    rig.set_binary("bar_epp", "occupancy", True)
    assert rig.is_occupied("living_room")

    # Person lies still at 14:01
    t_still = H.local_dt(2026, 12, 3, 14, 1, 0)
    rig.advance_to(t_still)
    rig.set_binary("bar_epp", "motion", False)
    since_still = rig.now_epoch
    assert rig.is_occupied("living_room")
    assert rig.current_reason("living_room") == "presence"

    # Check continuously across 3 hours (spec J4) plus 2 extra hours (5 h > old 4 h stuck cap)
    for mins in (30, 60, 120, 180, 245, 300):
        rig.advance_to(t_still + timedelta(minutes=mins), step_s=300.0 if target != "dls2" else 60.0)
        assert rig.is_occupied("living_room"), (
            f"[{target}] napper dropped after {mins} min with occupancy=True"
        )
        assert rig.current_reason("living_room") == "presence", (
            f"[{target}] expected reason 'presence' at +{mins}m, got {rig.current_reason('living_room')!r}"
        )
        assert not rig.edges_for("living_room", since=since_still), (
            f"[{target}] time alone emitted an edge during 5 h static hold: "
            f"{rig.edges_for('living_room', since=since_still)}"
        )


# --------------------------------------------------------------------------- J5
def test_j05_bedroom_replay_follows_sensor(target: str, rig_factory) -> None:
    """J5: Bedroom replay 12-02 22:38 -> 12-03 07:30 and 12-03 22:40 -> 12-04 08:04.
    Occupied while PIR or occupancy is True; releases whenever both read False; re-ons only on PIR rise."""
    rows = H.load_replay_csv()
    windows = [
        (H.local_dt(2026, 12, 2, 22, 38, 0), H.local_dt(2026, 12, 3, 7, 30, 0)),
        (H.local_dt(2026, 12, 3, 22, 40, 0), H.local_dt(2026, 12, 4, 8, 4, 0)),
    ]
    for start, end in windows:
        carried, span = H.slice_replay(rows, start=start, end=end, sensors={"bedroom_epp"})
        init = carried.get("bedroom_epp", {"motion": False, "occupancy": False})
        expected = H.expected_xy_edges_from_csv(init, span, sensor="bedroom_epp", initially_lit=False)
        assert expected, f"Bedroom replay window {start}..{end} has no expected PIR/release edges in CSV"

        rig = rig_factory(
            target,
            start,
            include_bedroom=True,
            initial_states={"bar_epp": {"motion": False, "occupancy": False}, "bedroom_epp": init},
        )
        _feed_replay_span(rig, span, sensor_filter={"bedroom_epp"})
        got = [(e.t, e.kind) for e in rig.edges_for("bedroom")]
        assert len(got) == len(expected), (
            f"[{target}] bedroom edge count mismatch in {start}..{end}: got {len(got)}, expected {len(expected)}"
        )
        for (gt, gk), (et, ek) in zip(got, expected):
            assert gk == ek, f"[{target}] bedroom edge kind mismatch at {et}: got {gk}, expected {ek}"
            assert 0.0 <= gt - et <= 0.5, (
                f"[{target}] bedroom edge {ek} timing drift {gt - et:.3f}s exceeds 0.5 s"
            )


# --------------------------------------------------------------------------- J6
def test_j06_release_when_both_false(target: str, rig_factory) -> None:
    """J6: (a) Lit room: PIR False (holds on occupancy), then occupancy False -> release at the
    instant both are False; consumer off delay then runs; PIR rise inside delay returns to occupied.
    (b) One-sample occupancy False while PIR False -> releases immediately; subsequent occupancy
    re-rise with no PIR does NOT turn the room back on."""
    t0 = H.local_dt(2026, 12, 3, 20, 0, 0)
    rig = rig_factory(target, t0)

    # Light the room via PIR + occupancy
    rig.advance_by(5.0)
    rig.set_binary("bar_epp", "motion", True)
    rig.set_binary("bar_epp", "occupancy", True)
    assert rig.is_occupied("living_room")

    # PIR falls while occupancy stays True -> MUST HOLD
    rig.advance_by(10.0)
    rig.set_binary("bar_epp", "motion", False)
    assert rig.is_occupied("living_room"), f"[{target}] released early while occupancy=True"
    assert rig.current_reason("living_room") == "presence"

    # Occupancy falls while PIR is False -> RELEASE at that exact instant
    rig.advance_by(10.0)
    t_rel = rig.now_epoch
    rig.set_binary("bar_epp", "occupancy", False)
    rels = [e for e in rig.edges_for("living_room", since=t_rel) if e.kind == "release"]
    assert rels and 0.0 <= rels[0].t - t_rel <= 0.5, (
        f"[{target}] expected immediate release when both False, got {rels}"
    )
    assert not rig.is_occupied("living_room")
    if target == "legacy":
        assert rig.current_reason("living_room") == "vacant", (
            f"[legacy] expected OCC src 'vacant' on release, got {rig.current_reason('living_room')!r}"
        )
    if target == "dls2":
        assert rig.current_state("living_room") == "clearing", (
            f"[dls2] expected 'clearing' (off delay) after release, got {rig.current_state('living_room')!r}"
        )
        # Still lit during the 20m day off delay (check at +30 s)
        rig.advance_by(30.0)
        assert rig.light_level("living_room") > 0, "[dls2] lights turned off before off_delay expired"

    # PIR rise inside the off delay -> returns immediately to occupied
    rig.advance_by(15.0)
    t_re = rig.now_epoch
    rig.set_binary("bar_epp", "motion", True)
    rig.set_binary("bar_epp", "occupancy", True)
    _assert_on_timing(rig, "living_room", t_re)
    assert rig.is_occupied("living_room")
    assert rig.current_reason("living_room") == "pir"

    # Part (b): one-sample occupancy False with PIR False
    rig.advance_by(10.0)
    rig.set_binary("bar_epp", "motion", False)
    assert rig.is_occupied("living_room")

    rig.advance_by(10.0)
    t_dip = rig.now_epoch
    rig.set_binary("bar_epp", "occupancy", False)
    dip_rels = [e for e in rig.edges_for("living_room", since=t_dip) if e.kind == "release"]
    assert dip_rels and 0.0 <= dip_rels[0].t - t_dip <= 0.5, (
        f"[{target}] one-sample occupancy=False with PIR=False must release immediately"
    )
    assert not rig.is_occupied("living_room")

    # Occupancy re-rises 1 s later with NO PIR -> MUST NOT turn room back on (spec 4.2 / O3)
    rig.advance_by(1.0)
    t_rerise = rig.now_epoch
    rig.set_binary("bar_epp", "occupancy", True)
    rig.advance_by(10.0)
    assert not [e for e in rig.edges_for("living_room", since=t_rerise) if e.kind == "on"], (
        f"[{target}] occupancy re-rise without PIR after release must never turn room on"
    )
    assert not rig.is_occupied("living_room")


# --------------------------------------------------------------------------- J7
def test_j07_pir_only_cat_burst(target: str, rig_factory) -> None:
    """J7: Replay 2026-12-03 23:30 -> 2026-12-04 02:10 (cat PIR bursts with presence False).
    Each PIR rise -> on <= 0.5 s (OCC/light <= 2.0 s); releases when PIR falls; off after off_delay."""
    rows = H.load_replay_csv()
    start = H.local_dt(2026, 12, 3, 23, 30, 0)
    end = H.local_dt(2026, 12, 4, 2, 10, 0)
    carried, span = H.slice_replay(rows, start=start, end=end, sensors={"bar_epp"})
    init = carried.get("bar_epp", {"motion": False, "occupancy": False})
    expected = H.expected_xy_edges_from_csv(init, span, sensor="bar_epp", initially_lit=False)
    expected_ons = [t for t, k in expected if k == "on"]
    expected_rels = [t for t, k in expected if k == "release"]
    assert len(expected_ons) >= 5, f"Expected >= 5 cat PIR bursts in CSV window, found {len(expected_ons)}"

    rig = rig_factory(target, start, initial_states={"bar_epp": init})
    for row in span:
        rig.set_binary(row.sensor, row.entity, row.value, at=row.ts)
        if row.entity == "motion" and row.value is True and row.epoch in expected_ons:
            _assert_on_timing(rig, "living_room", row.epoch)

    got = [(e.t, e.kind) for e in rig.edges_for("living_room")]
    assert len(got) == len(expected), (
        f"[{target}] cat burst edge count mismatch: got {len(got)}, expected {len(expected)}"
    )
    for (gt, gk), (et, ek) in zip(got, expected):
        assert gk == ek
        assert 0.0 <= gt - et <= 0.5

    # After the last release, advance past night off_delay (3 min) + fade -> lights off in DLS 2
    rig.advance_to(end + timedelta(minutes=5), step_s=10.0)
    assert not rig.is_occupied("living_room")
    if target == "dls2":
        assert rig.light_level("living_room") == 0.0, "[dls2] lights still on after night off_delay"


# --------------------------------------------------------------------------- J8
def test_j08_ghost_after_real_period_stays_lit(target: str, rig_factory) -> None:
    """J8: Bar replay 2026-12-02 23:00 -> 2026-12-03 21:45.
    Dark until 23:24 PIR rise; then lit while PIR or occupancy is True (accepted behaviour 6.1);
    release ONLY when both are False."""
    rows = H.load_replay_csv()
    start = H.local_dt(2026, 12, 2, 23, 0, 0)
    end = H.local_dt(2026, 12, 3, 21, 45, 0)
    carried, span = H.slice_replay(rows, start=start, end=end, sensors={"bar_epp"})
    init = carried.get("bar_epp", {"motion": False, "occupancy": False})
    expected = H.expected_xy_edges_from_csv(init, span, sensor="bar_epp", initially_lit=False)
    assert expected and expected[0][1] == "on", "Expected first edge in J8 span to be the 23:24 PIR on"

    rig = rig_factory(target, start, initial_states={"bar_epp": init})
    _feed_replay_span(rig, span, sensor_filter={"bar_epp"})

    got = [(e.t, e.kind) for e in rig.edges_for("living_room")]
    assert len(got) == len(expected), (
        f"[{target}] J8 edge count mismatch: got {len(got)}, expected {len(expected)}"
    )
    for (gt, gk), (et, ek) in zip(got, expected):
        assert gk == ek
        assert 0.0 <= gt - et <= 0.5


# --------------------------------------------------------------------------- J9
def test_j09_reconnect_latched_ghost_no_on(target: str, rig_factory) -> None:
    """J9: Vacant room; reconnect delivers occupancy=True, static_presence=True, PIR=False
    (and separately PIR=True as initial state) -> no on edge; legacy presses connect-time static apply."""
    t0 = H.local_dt(2026, 12, 3, 2, 0, 0)
    rig = rig_factory(target, t0, apply_static=True)
    assert not rig.is_occupied("living_room")

    # Disconnect and reconnect with latched ghost (occupancy=True, static_presence=True, motion=False)
    rig.advance_by(30.0)
    rig.link_down("bar_epp")
    rig.advance_by(10.0)
    rig.link_up(
        "bar_epp",
        {"occupancy": True, "static_presence": True, "motion": False, "tracking_presence": False},
    )
    rig.advance_by(30.0)
    assert not rig.is_occupied("living_room"), (
        f"[{target}] reconnect with latched ghost turned vacant room on"
    )
    assert not rig.edges_for("living_room"), f"[{target}] reconnect emitted edges: {rig.edges_for('living_room')}"

    if target == "legacy":
        presses = rig.button_presses("bar_epp")
        assert "apply_static_range_settings" in presses, (
            f"[legacy] connect-time static apply button press not seen on mock APIClient: {presses}"
        )

    # Also verify initial PIR=True on reconnect never makes an edge (spec 4.1)
    rig.advance_by(10.0)
    rig.link_down("bar_epp")
    rig.advance_by(10.0)
    rig.link_up("bar_epp", {"occupancy": True, "motion": True})
    rig.advance_by(10.0)
    assert not rig.is_occupied("living_room"), (
        f"[{target}] initial PIR=True on reconnect must not emit an on-edge (spec 4.1)"
    )


# --------------------------------------------------------------------------- J10
def test_j10_link_drop_while_lit(target: str, rig_factory) -> None:
    """J10: Lit room; (a) link drops for 10 min -> stays occupied ('link_down'), on link up
    stays occupied if occupancy=True and releases only when both are False;
    (b) separately occupancy goes unknown (None) -> stays occupied ('unknown');
    (c) consumers degrade to vacant after 2 h (DEGRADED_VACANT_AFTER = 7200 s) link down."""
    t0 = H.local_dt(2026, 12, 3, 20, 0, 0)
    rig = rig_factory(target, t0)

    # Light the room and settle to presence hold
    rig.advance_by(5.0)
    rig.set_binary("bar_epp", "motion", True)
    rig.set_binary("bar_epp", "occupancy", True)
    rig.advance_by(10.0)
    rig.set_binary("bar_epp", "motion", False)
    assert rig.is_occupied("living_room")

    # Part (a): Link drops for 10 min (600 s > 3 min UNKNOWN_DEGRADED_SEC, < 2 h DEGRADED_VACANT_AFTER)
    rig.advance_by(5.0)
    t_drop = rig.now_epoch
    rig.link_down("bar_epp")
    for mins in (1, 4, 10):
        rig.advance_to(t_drop + mins * 60.0, step_s=30.0)
        assert rig.is_occupied("living_room"), (
            f"[{target}] dropped lit room during {mins} min link outage"
        )
        assert rig.current_reason("living_room") == "link_down", (
            f"[{target}] expected reason 'link_down' at +{mins}m, got {rig.current_reason('living_room')!r}"
        )

    # Link returns with occupancy=True, motion=False -> MUST STAY OCCUPIED (no release)
    rig.link_up("bar_epp", {"occupancy": True, "motion": False})
    assert rig.is_occupied("living_room"), f"[{target}] released on reconnect even though occupancy=True"
    assert rig.current_reason("living_room") == "presence"

    # Link drops briefly, returns with BOTH False -> MUST RELEASE
    rig.advance_by(10.0)
    rig.link_down("bar_epp")
    rig.advance_by(30.0)
    t_up_clear = rig.now_epoch
    rig.link_up("bar_epp", {"occupancy": False, "motion": False})
    rels = [e for e in rig.edges_for("living_room", since=t_up_clear) if e.kind == "release"]
    assert rels, f"[{target}] expected release when link came up with both False"
    assert not rig.is_occupied("living_room")

    # Part (b): Separately, while lit, occupancy goes unknown (None) while PIR is False
    rig.advance_by(10.0)
    rig.set_binary("bar_epp", "motion", True)
    rig.set_binary("bar_epp", "occupancy", True)
    rig.advance_by(10.0)
    rig.set_binary("bar_epp", "motion", False)
    rig.advance_by(5.0)
    rig.set_missing("bar_epp", "occupancy")
    rig.advance_by(10 * 60.0, step_s=30.0)
    assert rig.is_occupied("living_room"), f"[{target}] dropped lit room when occupancy went unknown"
    assert rig.current_reason("living_room") == "unknown", (
        f"[{target}] expected reason 'unknown', got {rig.current_reason('living_room')!r}"
    )

    # Occupancy returns False -> now both known False -> release
    t_known_false = rig.now_epoch
    rig.set_binary("bar_epp", "occupancy", False)
    assert [e for e in rig.edges_for("living_room", since=t_known_false) if e.kind == "release"]
    assert not rig.is_occupied("living_room")

    # Part (c): Consumer degraded-vacant after > 2 h (7200 s) link down (consumers only; core has no timer)
    if target in ("legacy", "dls2"):
        rig.advance_by(10.0)
        rig.set_binary("bar_epp", "motion", True)
        rig.set_binary("bar_epp", "occupancy", True)
        rig.advance_by(10.0)
        rig.set_binary("bar_epp", "motion", False)
        rig.link_down("bar_epp")
        rig.advance_by(7200.0 + 300.0, step_s=60.0)
        assert not rig.is_occupied("living_room"), (
            f"[{target}] dead-sensor degraded-vacant did not trigger after > 2 h link down"
        )


# --------------------------------------------------------------------------- J11
def test_j11_link_down_vacant_and_missing_entity(target: str, rig_factory, caplog) -> None:
    """J11: (a) Link down at night while vacant -> no on, presence_sensor_down alert;
    (b) EPP connects without 'occupancy' -> PIR-only on and hold, one presence_capability_missing
    log/alert, tracking_presence never holds; scraping metrics 100 times never duplicates the log."""
    caplog.set_level(logging.INFO)
    t0 = H.local_dt(2026, 12, 3, 2, 0, 0)
    rig = rig_factory(target, t0)

    # Part (a): Link down at night while vacant
    rig.advance_by(10.0)
    rig.link_down("bar_epp")
    rig.advance_by(60.0, step_s=10.0)
    assert not rig.is_occupied("living_room")
    assert not rig.edges_for("living_room")
    alerts_down = rig.alerts()
    assert any("presence_sensor_down" in a and ("bar_epp" in a or "bar-epp" in a) for a in alerts_down), (
        f"[{target}] missing presence_sensor_down alert for bar_epp: {alerts_down}"
    )

    # Part (b): Reconnect WITHOUT 'occupancy' (only motion and tracking_presence present)
    rig.advance_by(10.0)
    caplog.clear()
    logs_before = len(rig.logs())
    rig.link_up(
        "bar_epp",
        {"motion": False, "tracking_presence": True},
        entities={"motion", "tracking_presence"},
    )
    assert not rig.is_occupied("living_room")

    # Scrape metrics / verdicts 100 times -> must remain strictly read-only
    rig.scrape_metrics(100)

    combined_logs = rig.logs()[logs_before:] + [rec.getMessage() for rec in caplog.records]
    cap_lines = [ln for ln in combined_logs if "presence_capability_missing" in ln]
    alerts_missing = rig.alerts()
    assert any("presence_capability_missing" in a for a in alerts_missing), (
        f"[{target}] missing presence_capability_missing alert: {alerts_missing}"
    )
    assert len(cap_lines) == 1, (
        f"[{target}] expected exactly 1 presence_capability_missing log line after 100 scrapes, "
        f"got {len(cap_lines)}: {cap_lines}"
    )

    # PIR-only on and hold; tracking_presence=True MUST NEVER hold once PIR falls
    rig.advance_by(5.0)
    t_pir = rig.now_epoch
    rig.set_binary("bar_epp", "motion", True)
    _assert_on_timing(rig, "living_room", t_pir)
    assert rig.is_occupied("living_room")
    assert rig.current_reason("living_room") == "pir"

    rig.advance_by(10.0)
    rig.set_binary("bar_epp", "tracking_presence", True)
    t_fall = rig.now_epoch
    rig.set_binary("bar_epp", "motion", False)
    rels = [e for e in rig.edges_for("living_room", since=t_fall) if e.kind == "release"]
    assert rels, f"[{target}] tracking_presence illegally held room when occupancy entity was missing"
    assert not rig.is_occupied("living_room")


# --------------------------------------------------------------------------- J12
def test_j12_dst_and_midnight(target: str, rig_factory) -> None:
    """J12: (a) Lit room across DST fall-back (2026-11-01 01:00..02:00 EDT->EST) and across
    midnight (23:59 -> 00:00) -> zero edges, stays occupied;
    (b) Vacant room with latched occupancy across 06:59 -> 07:01 and 22:59 -> 23:01 -> zero edges."""
    # Part (a): Lit room across DST fall-back (2026-11-01 00:50 EDT -> 02:15 EST = 3h 25m elapsed)
    tz = H.home_tz()
    t_dst_start = H.local_dt(2026, 11, 1, 0, 50, 0, fold=0, tz=tz)
    rig_a = rig_factory(target, t_dst_start)
    rig_a.advance_by(10.0)
    rig_a.set_binary("bar_epp", "motion", True)
    rig_a.set_binary("bar_epp", "occupancy", True)
    rig_a.advance_by(10.0)
    rig_a.set_binary("bar_epp", "motion", False)
    since_lit = rig_a.now_epoch
    assert rig_a.is_occupied("living_room")

    # Step through 01:30 EDT (fold=0), 01:30 EST (fold=1), to 02:15 EST (total ~3.5 hours)
    rig_a.advance_by(3 * 3600 + 25 * 60, step_s=300.0 if target != "dls2" else 60.0)
    assert rig_a.is_occupied("living_room"), f"[{target}] lit room dropped across DST fall-back"
    assert rig_a.current_reason("living_room") == "presence"
    assert not rig_a.edges_for("living_room", since=since_lit)

    # Lit room across midnight 23:55 -> 00:05
    t_mid = H.local_dt(2026, 12, 2, 23, 55, 0)
    rig_m = rig_factory(target, t_mid)
    rig_m.advance_by(10.0)
    rig_m.set_binary("bar_epp", "motion", True)
    rig_m.set_binary("bar_epp", "occupancy", True)
    rig_m.advance_by(10.0)
    rig_m.set_binary("bar_epp", "motion", False)
    since_m = rig_m.now_epoch
    rig_m.advance_to(H.local_dt(2026, 12, 3, 0, 5, 0), step_s=30.0)
    assert rig_m.is_occupied("living_room"), f"[{target}] lit room dropped across midnight"
    assert not rig_m.edges_for("living_room", since=since_m)

    # Part (b): Vacant room with latched occupancy=True across 06:59->07:01 and 22:59->23:01
    for boundary in (
        (H.local_dt(2026, 12, 3, 6, 55, 0), H.local_dt(2026, 12, 3, 7, 5, 0)),
        (H.local_dt(2026, 12, 3, 22, 55, 0), H.local_dt(2026, 12, 3, 23, 5, 0)),
    ):
        rig_v = rig_factory(
            target,
            boundary[0],
            initial_states={"bar_epp": {"motion": False, "occupancy": True}},
        )
        rig_v.advance_to(boundary[1], step_s=30.0)
        assert not rig_v.is_occupied("living_room"), (
            f"[{target}] vacant room with latched occupancy turned on across {boundary[0]}..{boundary[1]}"
        )
        assert not rig_v.edges_for("living_room")


# --------------------------------------------------------------------------- J13
def test_j13_laundry_unchanged(consumer: str, j13_golden: dict, rig_factory) -> None:
    """J13: Laundry inputs (hallway PIR rise with no radar; radar and PIR together; both clearing).
    Legacy matches frozen golden outputs from legacy_ref; DLS 2 keeps radar+PIR agreement
    (v3 PIR-only rule is NOT applied to laundry). Expected to PASS on current tree."""
    if consumer == "legacy":
        dp = H.load_legacy_module()
        got = J13.run_j13_legacy(dp)
        assert got["notes"] == j13_golden["notes"], (
            f"[legacy] J13 Laundry notifications changed: got {got['notes']}, want {j13_golden['notes']}"
        )
        assert got["occ_lines"] == j13_golden["occ_lines"], (
            f"[legacy] J13 Laundry OCC lines differ from legacy_ref golden:\n"
            f"  got:  {got['occ_lines']}\n"
            f"  want: {j13_golden['occ_lines']}"
        )
        assert got["lines"] == j13_golden["lines"], (
            f"[legacy] J13 Laundry full transport lines differ from legacy_ref golden"
        )
        return

    # DLS 2 consumer: same three phases on laundry_ep1 (light 568)
    t0 = H.local_dt(2026, 12, 3, 12, 0, 0)
    rig = rig_factory("dls2", t0)

    # Phase 1: Hallway PIR rise with no radar -> MUST NOT light 568
    rig.advance_by(10.0)
    rig.set_binary("laundry_ep1", "pir", True)
    rig.advance_by(10.0)
    rig.set_binary("laundry_ep1", "pir", False)
    rig.advance_by(10.0)
    assert not rig.light_on_commands("laundry"), (
        "[dls2] J13 Laundry turned on from hallway PIR alone (v3 PIR-only rule must NOT apply to laundry)"
    )

    # Phase 2: Radar + PIR together -> light 568 turns on
    t_both = rig.now_epoch
    rig.set_binary("laundry_ep1", "mmwave", True)
    rig.set_binary("laundry_ep1", "pir", True)
    rig.advance_by(5.0)
    assert rig.light_on_commands("laundry", since=t_both), (
        "[dls2] J13 Laundry failed to turn on when mmwave + PIR agreed"
    )
    assert rig.light_level("laundry") > 0

    # PIR falls while mmwave holds -> stays lit
    rig.advance_by(15.0)
    rig.set_binary("laundry_ep1", "pir", False)
    rig.advance_by(20.0)
    assert rig.light_level("laundry") > 0

    # Phase 3: Both clearing -> turns off after laundry off_delay (60 s) + fade
    rig.set_binary("laundry_ep1", "mmwave", False)
    rig.advance_by(120.0, step_s=5.0)
    assert rig.light_level("laundry") == 0.0, "[dls2] J13 Laundry did not turn off after both cleared"


# --------------------------------------------------------------------------- J14
def test_j14_removed_keys_rejected(consumer: str, tmp_path: Path) -> None:
    """J14: A config carrying each removed key in spec section 3.4, one at a time,
    must fail to load with an error naming the key."""
    if consumer == "legacy":
        dp = H.load_legacy_module()
        base = {
            "rooms": {
                "LivingRoom": {
                    "sources": ["esp"],
                    "esp": [{"host": "bar-epp.test", "class": "xy", "pir": "motion", "presence": "occupancy"}],
                }
            }
        }
        cases: list[tuple[str, Any]] = [
            ("night.stuckOnMin", lambda d: d["rooms"]["LivingRoom"].update({"night": {"from": "23:00", "to": "07:00", "stuckOnMin": 10}})),
            ("restoreHoldSec", lambda d: d["rooms"]["LivingRoom"].update({"restoreHoldSec": 60})),
            ("nightPir", lambda d: d["rooms"]["LivingRoom"]["esp"][0].update({"nightPir": False})),
        ]
        failures: list[str] = []
        for label, mut in cases:
            doc = copy.deepcopy(base)
            mut(doc)
            p = tmp_path / f"rooms_{label.replace('.', '_')}.json"
            p.write_text(json.dumps(doc), encoding="utf-8")
            try:
                dp.load_rooms(str(p), log=lambda *_: None)
            except Exception as exc:
                msg = str(exc)
                key_leaf = label.split(".")[-1]
                if label not in msg and key_leaf not in msg:
                    failures.append(f"{label}: raised {type(exc).__name__}({msg!r}) without naming key")
            else:
                failures.append(f"{label}: load_rooms accepted removed key instead of raising")
        assert not failures, "[legacy] J14 removed-key rejections failed:\n  " + "\n  ".join(failures)
        return

    # DLS 2 consumer: load_config_dict must reject every removed key in spec 3.4
    try:
        from dls.config import ConfigError, load_config_dict
    except Exception as exc:
        pytest.fail(f"dls.config not importable ({type(exc).__name__}: {exc})", pytrace=False)

    base_v3 = H.build_v3_house_dict()
    dls2_cases: list[tuple[str, Any]] = [
        # Pre-v1
        ("on_evidence", lambda d: d.update({"on_evidence": {"agree_window": "5s"}})),
        ("agree_window", lambda d: d.update({"on_evidence": {"agree_window": "5s"}})),
        ("night_gate", lambda d: d.update({"on_evidence": {"night_gate": "60s"}})),
        ("sensor_night", lambda d: d.update({"sensor_night": {"from": "23:00", "to": "07:00", "stuck": "10m"}})),
        ("night_pir", lambda d: d["sensors"]["bar_epp"].update({"night_pir": "ignore"})),
        ("evidence", lambda d: d["sensors"]["bar_epp"].update({"evidence": ["track"]})),
        ("static_trust", lambda d: d["sensors"]["bar_epp"].update({"static_trust": "10m"})),
        # v1
        ("entry_zones", lambda d: d["rooms"]["living_room"].update({"entry_zones": []})),
        ("day_on", lambda d: d["rooms"]["living_room"].update({"day_on": "pir"})),
        ("probe", lambda d: d["rooms"]["living_room"].update({"probe": "30s"})),
        ("unconfirmed_max", lambda d: d["rooms"]["living_room"].update({"unconfirmed_max": "5m"})),
        ("still_max", lambda d: d["rooms"]["living_room"].update({"still_max": "2h"})),
        ("mask_dwell", lambda d: d["rooms"]["living_room"].update({"mask_dwell": "10m"})),
        ("exit_grace_s", lambda d: d["rooms"]["living_room"].update({"exit_grace_s": 30})),
        # v2 top-level presence block + each key inside it
        ("presence", lambda d: d.update({"presence": {}})),
        ("night", lambda d: d.update({"presence": {"night": {"from": "23:00", "to": "07:00"}}})),
        ("frame_ms", lambda d: d.update({"presence": {"frame_ms": 250}})),
        ("jump_max_m", lambda d: d.update({"presence": {"jump_max_m": 1.5}})),
        ("pir_pair_s", lambda d: d.update({"presence": {"pir_pair_s": 5}})),
        ("confirm_travel_m", lambda d: d.update({"presence": {"confirm_travel_m": 0.5}})),
        ("reacq_radius_m", lambda d: d.update({"presence": {"reacq_radius_m": 1.0}})),
        ("handoff_s", lambda d: d.update({"presence": {"handoff_s": 10}})),
        ("moving_min_m", lambda d: d.update({"presence": {"moving_min_m": 0.4}})),
        ("move_window_s", lambda d: d.update({"presence": {"move_window_s": 10}})),
        ("no_evidence_grace_s", lambda d: d.update({"presence": {"no_evidence_grace_s": 30}})),
        ("position_missing_s", lambda d: d.update({"presence": {"position_missing_s": 60}})),
        ("long_hold_alert", lambda d: d.update({"presence": {"long_hold_alert": "4h"}})),
        # v2 per-sensor & per-room
        ("static", lambda d: d["sensors"]["bar_epp"].update({"static": "static_presence"})),
        ("targets", lambda d: d["sensors"]["bar_epp"].update({"targets": 3})),
        ("ghost_masks", lambda d: d["rooms"]["living_room"].update({"presence": {"ghost_masks": []}})),
    ]

    failures = []
    for key_name, mut in dls2_cases:
        doc = copy.deepcopy(base_v3)
        mut(doc)
        try:
            load_config_dict(doc)
        except ConfigError as exc:
            msg = str(exc)
            if key_name not in msg and "presence" not in msg:
                failures.append(f"{key_name}: raised ConfigError({msg!r}) without naming key")
        except Exception as exc:
            failures.append(f"{key_name}: raised {type(exc).__name__} instead of ConfigError: {exc}")
        else:
            failures.append(f"{key_name}: load_config_dict accepted removed key instead of raising ConfigError")

    assert not failures, "[dls2] J14 removed-key rejections failed:\n  " + "\n  ".join(failures)


# --------------------------------------------------------------------------- J15
def test_j15_dls1_dls2_parity(rig_factory) -> None:
    """J15: Full 2026-12-02 20:14 -> 2026-12-04 08:04 CSV replay through both consumers
    (and presence_core) -> identical on/release edge sequences per room."""
    rows = H.load_replay_csv()
    start = H.local_dt(2026, 12, 2, 20, 14, 0)
    end = H.local_dt(2026, 12, 4, 8, 4, 0)
    carried, span = H.slice_replay(rows, start=start, end=end, sensors={"bar_epp", "bedroom_epp"})
    init = {
        "bar_epp": carried.get("bar_epp", {"motion": False, "occupancy": False}),
        "bedroom_epp": carried.get("bedroom_epp", {"motion": False, "occupancy": False}),
    }

    rigs = {
        name: rig_factory(name, start, include_bedroom=True, initial_states=init)
        for name in ("core", "legacy", "dls2")
    }
    for rig in rigs.values():
        _feed_replay_span(rig, span, sensor_filter={"bar_epp", "bedroom_epp"})

    for room in ("living_room", "bedroom"):
        seqs = {
            name: [(round(e.t, 1), e.kind) for e in rig.edges_for(room)]
            for name, rig in rigs.items()
        }
        assert seqs["legacy"] == seqs["dls2"], (
            f"J15 parity mismatch for {room}:\n  legacy={seqs['legacy']}\n  dls2={seqs['dls2']}"
        )
        assert seqs["core"] == seqs["legacy"], (
            f"J15 core vs legacy mismatch for {room}:\n  core={seqs['core']}\n  legacy={seqs['legacy']}"
        )


# --------------------------------------------------------------------------- J16
def test_j16_dls2_restart_keeps_lit(rig_factory) -> None:
    """J16: DLS 2 restarts while living is lit with occupancy=True -> stays occupied;
    second case while living is vacant with occupancy=True -> stays vacant."""
    # Case 1: Lit before restart
    t0 = H.local_dt(2026, 12, 3, 21, 0, 0)
    rig1 = rig_factory("dls2", t0)
    rig1.advance_by(5.0)
    rig1.set_binary("bar_epp", "motion", True)
    rig1.set_binary("bar_epp", "occupancy", True)
    rig1.advance_by(10.0)
    rig1.set_binary("bar_epp", "motion", False)
    assert rig1.is_occupied("living_room")
    assert rig1.light_level("living_room") > 0

    rig1.restart(
        downtime_s=5.0,
        reconnect_states={"bar_epp": {"occupancy": True, "motion": False}},
    )
    rig1.advance_by(60.0, step_s=5.0)
    assert rig1.is_occupied("living_room"), "[dls2] J16 case 1: lit room lost occupancy across restart"
    assert rig1.current_reason("living_room") == "presence"
    assert rig1.light_level("living_room") > 0, "[dls2] J16 case 1: lights turned off after restart"

    # Case 2: Vacant before restart, sensor reconnects with occupancy=True, motion=False
    rig2 = rig_factory("dls2", t0)
    assert not rig2.is_occupied("living_room")
    rig2.restart(
        downtime_s=5.0,
        reconnect_states={"bar_epp": {"occupancy": True, "motion": False}},
    )
    rig2.advance_by(60.0, step_s=5.0)
    assert not rig2.is_occupied("living_room"), (
        "[dls2] J16 case 2: vacant room turned on after restart from occupancy=True without PIR"
    )
    assert rig2.light_level("living_room") == 0.0, (
        "[dls2] J16 case 2: lights turned on after restart in vacant room"
    )
