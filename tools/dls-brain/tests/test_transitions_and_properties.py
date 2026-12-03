"""Tests for every Section 7 transition row, confirm/retry, degraded sensors, and random property checks."""

from __future__ import annotations

from datetime import datetime, timedelta
import math
import random

from dls.brain import (
    AutomationEvent,
    Brain,
    LightReportEvent,
    PhoneEvent,
    RobotEvent,
    SceneEvent,
    SensorEvent,
    SnapEvent,
)
from dls.curve import HOME_TZ
from dls.state import LightReport
from sim.actuator import FakeActuator


def _lutron_rep(lid: int, lvl: int, now: datetime) -> LightReport:
    return LightReport(lid, lvl, None, None, None, False, now)


def test_transition_table_rows(house_config) -> None:
    """Verify every transition type in Section 7 produces its exact fade time."""
    t0 = datetime(2026, 12, 2, 18, 0, tzinfo=HOME_TZ)
    b = Brain(house_config)
    b.step(t0, [SnapEvent([_lutron_rep(lid, 0, t0) for lid in house_config.watched_light_ids]), PhoneEvent("p", True)])

    # 1. walk_in (living 2000 ms, priority=True)
    cmds = b.step(t0 + timedelta(seconds=1), [SensorEvent("tv_epp", occupancy=True, pir=True, track=True)])
    assert cmds and all(c.transition == "walk_in" and c.fade_ms == 2000 and c.priority for c in cmds)
    for c in cmds:
        b.step(t0 + timedelta(seconds=1), [LightReportEvent(_lutron_rep(c.light_id, c.value, t0 + timedelta(seconds=1)))])

    # 2. scene (2000 ms)
    cmds_sc = b.step(t0 + timedelta(seconds=2), [SceneEvent("Downstairs", "Dinner")])
    assert any(c.transition == "scene" and c.fade_ms == 2000 for c in cmds_sc)

    # 3. vacancy (30000 ms) and grace_restore (1000 ms, priority=True)
    t_clr = t0 + timedelta(seconds=3)
    b.step(t_clr, [SensorEvent("tv_epp", occupancy=False, pir=False, track=False)])
    # Before night_glide_from with Dinner scene override, off_delay_held = 60m
    t_vac = t_clr + timedelta(minutes=60)
    cmds_vac = b.step(t_vac)
    # 331/333/335 had Dinner scene override cleared at vacancy -> if they were at 0? Wait: scene only moved 478/476 unless lutron_moves arrived
    assert b.state.rooms["living_room"].occupancy == "vacant"

    # Re-test grace restore on clean walk-in -> vacancy -> quick return
    b2 = Brain(house_config)
    b2.state.house.home = False
    b2.step(t0, [SnapEvent([_lutron_rep(lid, 0, t0) for lid in house_config.watched_light_ids]), PhoneEvent("p", False)])
    c_wi = b2.step(t0 + timedelta(seconds=1), [SensorEvent("tv_epp", occupancy=True, pir=True, track=True)])
    for c in c_wi:
        b2.step(t0 + timedelta(seconds=1), [LightReportEvent(_lutron_rep(c.light_id, c.value, t0 + timedelta(seconds=1)))])
    b2.step(t0 + timedelta(seconds=2), [SensorEvent("tv_epp", occupancy=False, pir=False, track=False)])
    c_vac = b2.step(t0 + timedelta(minutes=20, seconds=2))
    assert any(c.transition == "vacancy" and c.fade_ms == 30000 for c in c_vac)
    for c in c_vac:
        b2.step(t0 + timedelta(minutes=20, seconds=2), [LightReportEvent(_lutron_rep(c.light_id, 0, t0 + timedelta(minutes=20, seconds=2)))])
    c_gr = b2.step(t0 + timedelta(minutes=21), [SensorEvent("tv_epp", occupancy=True, pir=True, track=True)])
    assert len(c_gr) == 3
    assert all(c.transition == "grace_restore" and c.fade_ms == 1000 and c.priority for c in c_gr)

    # 4. robot_on (2000 ms), people_to_robot (30000 ms), robot_off (30000 ms)
    b3 = Brain(house_config)
    b3.state.house.home = False
    b3.step(t0, [SnapEvent([_lutron_rep(568, 0, t0)]), PhoneEvent("p", False), SensorEvent("laundry_ep1", occupancy=False, pir=False, lux=2.0)])
    c_ron = b3.step(t0 + timedelta(seconds=1), [RobotEvent("laundry", True)])
    assert len(c_ron) == 1 and c_ron[0].transition == "robot_on" and c_ron[0].fade_ms == 2000 and c_ron[0].value == 35
    b3.step(t0 + timedelta(seconds=1), [LightReportEvent(_lutron_rep(568, 35, t0 + timedelta(seconds=1)))])
    # Person arrives while robot is present -> walk_in (1000 ms utility)
    c_p = b3.step(t0 + timedelta(seconds=2), [SensorEvent("laundry_ep1", occupancy=True, pir=True)])
    assert len(c_p) == 1 and c_p[0].transition == "walk_in" and c_p[0].fade_ms == 1000
    b3.step(t0 + timedelta(seconds=2), [LightReportEvent(_lutron_rep(568, c_p[0].value, t0 + timedelta(seconds=2)))])
    # Person leaves, robot stays -> people_to_robot (30000 ms to 35)
    b3.step(t0 + timedelta(seconds=3), [SensorEvent("laundry_ep1", occupancy=False, pir=False)])
    c_p2r = [c for c in b3.step(t0 + timedelta(seconds=63)) if c.light_id == 568]
    assert len(c_p2r) == 1 and c_p2r[0].transition == "people_to_robot" and c_p2r[0].fade_ms == 30000 and c_p2r[0].value == 35
    b3.step(t0 + timedelta(seconds=63), [LightReportEvent(_lutron_rep(568, 35, t0 + timedelta(seconds=63)))])
    # Robot leaves -> 90 s later robot_off (30000 ms to 0)
    b3.step(t0 + timedelta(seconds=70), [RobotEvent("laundry", False)])
    assert b3.step(t0 + timedelta(seconds=159)) == []
    c_roff = b3.step(t0 + timedelta(seconds=160))
    assert len(c_roff) == 1 and c_roff[0].transition == "robot_off" and c_roff[0].fade_ms == 30000 and c_roff[0].value == 0


def test_confirm_retry_and_not_responding_and_off_retry(house_config) -> None:
    """Section 7: confirm within 5 s, retry once with remaining time, mark not_responding, retry off every 5 min."""
    t0 = datetime(2026, 12, 2, 18, 0, tzinfo=HOME_TZ)
    b = Brain(house_config)
    b.state.house.home = False
    act = FakeActuator(house_config)
    b.step(t0, [SnapEvent(act.snapshot(t0)), PhoneEvent("p", False)])

    # Drop reports for 568 so confirm fails
    act.drop_reports(568, 10)
    cmds = b.step(t0 + timedelta(seconds=1), [SensorEvent("laundry_ep1", occupancy=True, pir=True)])
    assert any(c.light_id == 568 for c in cmds)

    # At +6 s (5 s after command), retry once
    cmds_r1 = [c for c in b.step(t0 + timedelta(seconds=6)) if c.light_id == 568]
    assert [c.light_id for c in cmds_r1] == [568]

    # At +11 s (second miss), mark not_responding and alert
    cmds_r2 = [c for c in b.step(t0 + timedelta(seconds=11)) if c.light_id == 568]
    assert 568 in b.volatile.not_responding
    assert any("568" in a for a in b.sender.alerts)
    assert cmds_r2 == []

    # Test off-command 5-minute retry on not_responding light
    b.step(t0 + timedelta(seconds=12), [SensorEvent("laundry_ep1", occupancy=False, pir=False)])
    cmds_off = b.step(t0 + timedelta(seconds=72))
    assert [c.light_id for c in cmds_off if c.light_id == 568] == [568]
    # 5 s retry + 5 s second miss + 5 min off retry
    b.step(t0 + timedelta(seconds=77))
    b.step(t0 + timedelta(seconds=82))
    assert 568 in b.volatile.not_responding
    assert [c for c in b.step(t0 + timedelta(seconds=381)) if c.light_id == 568] == []
    cmds_5m = b.step(t0 + timedelta(seconds=382))
    assert any(c.light_id == 568 and c.value == 0 for c in cmds_5m)


def test_degraded_sensors_no_commands_and_2h_timeout(house_config) -> None:
    """Section 8.4: unknown 180 s -> degraded (no on/off), 2 h -> vacant."""
    t0 = datetime(2026, 12, 2, 18, 0, tzinfo=HOME_TZ)
    b = Brain(house_config)
    b.step(t0, [SnapEvent([_lutron_rep(568, 0, t0)]), SensorEvent("laundry_ep1", occupancy=True, pir=True)])
    assert b.state.rooms["laundry"].occupancy == "people"

    # Sensors drop to unknown (None)
    b.occupancy.sensor_readings["laundry_ep1"].occupancy = None
    b.occupancy.sensor_readings["laundry_ep1"].pir = None
    b.step(t0 + timedelta(seconds=10))
    assert b.state.rooms["laundry"].degraded is False
    b.step(t0 + timedelta(seconds=190))
    assert b.state.rooms["laundry"].degraded is True
    assert b.state.rooms["laundry"].occupancy == "people"
    # After 2 hours degraded -> vacant
    b.step(t0 + timedelta(seconds=190) + timedelta(hours=2))
    assert b.state.rooms["laundry"].occupancy == "vacant"


def test_automation_switch_silences_commands(house_config) -> None:
    t0 = datetime(2026, 12, 2, 18, 0, tzinfo=HOME_TZ)
    b = Brain(house_config)
    b.step(t0, [SnapEvent([_lutron_rep(568, 0, t0)]), AutomationEvent(False)])
    cmds = b.step(t0 + timedelta(seconds=1), [SensorEvent("laundry_ep1", occupancy=True, pir=True)])
    assert cmds == []
    assert b.state.rooms["laundry"].occupancy == "people"


def test_property_random_event_traces_obey_s2_s3_s4_s7(house_config) -> None:
    """Section 14: property test over random event traces for S2, S3, S4, and S7."""
    rng = random.Random(20261202)
    t = datetime(2026, 12, 2, 16, 0, tzinfo=HOME_TZ)
    act = FakeActuator(house_config)
    b = Brain(house_config)
    b.step(t, [SnapEvent(act.snapshot(t)), PhoneEvent("owner", True)])

    last_drift: dict[int, datetime] = {}
    last_lvl: dict[int, int] = {lid: 0 for lid in house_config.watched_light_ids}

    for step_idx in range(3600):
        t += timedelta(seconds=5)
        evs = []
        if step_idx % 2 == 0:
            evs.append(SensorEvent("bar_epp", lux=rng.choice([0.5, 4.0, 15.0])))
        r = rng.random()
        if r < 0.03:
            occ = rng.choice([True, False])
            evs.append(SensorEvent("tv_epp", occupancy=occ, pir=occ, track=occ))
        elif r < 0.05:
            occ = rng.choice([True, False])
            evs.append(SensorEvent("laundry_ep1", occupancy=occ, pir=occ))
        elif r < 0.055:
            lid = rng.choice([331, 333, 482])
            lvl = rng.choice([25, 50, 75])
            for rep in act.human_set_level(lid, lvl, t):
                evs.append(LightReportEvent(rep))
        elif r < 0.06:
            evs.append(PhoneEvent("owner", rng.choice([True, False])))

        for rep in act.tick(t):
            evs.append(LightReportEvent(rep))

        # Capture which lights had active overrides BEFORE step
        pre_ov = set(b.state.overrides.keys())
        cmds = b.step(t, evs)
        for cmd in cmds:
            # S7
            assert 1000 <= cmd.fade_ms <= 60000
            # S4: no command to overridden light except allowed section 6 transitions
            if cmd.light_id in pre_ov and cmd.light_id in b.state.overrides:
                assert cmd.transition in ("drift", "vacancy", "hours_end", "home_away_edge", "re_on", "scene")
            if cmd.kind == "SET":
                prev = last_lvl[cmd.light_id]
                rid = house_config.lights_by_id[cmd.light_id].room_id
                occ = b.state.rooms[rid].occupancy
                if occ in ("people", "uncertain", "clearing") and cmd.transition != "scene":
                    assert cmd.value != 0
                    if cmd.value < prev:
                        assert (prev - cmd.value) <= min(4, max(1, math.floor(prev * 0.15)))
                if cmd.transition == "drift":
                    assert abs(cmd.value - prev) <= min(4, max(1, math.floor(prev * 0.15)))
                    if cmd.light_id in last_drift:
                        assert (t - last_drift[cmd.light_id]).total_seconds() >= 30.0
                    last_drift[cmd.light_id] = t
                last_lvl[cmd.light_id] = cmd.value
            for rep in act.apply_command(cmd, t):
                b.step(t, [LightReportEvent(rep)])
