"""Round-4 judge tests: spec v7 items (docs/dls2-brief.md version 7).

Written from FINAL-R3-REVIEW.md (majors M1-M6, minors, test gaps T1-T4) and
the v7 rulings. Every assertion is about what the brain emitted, what reached
the fake actuator, what the lights really did, the brain's alerts, or what it
wrote to disk, judged against the scripted ground truth; brain state is never
read. New interfaces are listed in INTERFACE.md (section "Round 4"); a missing
interface falls back so that the test fails on behaviour, and the fallback is
printed at the end of the run.

Run one item:  .venv\\Scripts\\python.exe -m pytest tests/judge -k R4_05
"""

from __future__ import annotations

from datetime import datetime, timedelta
import importlib.util
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

import judge_adapter as A
import judge_invariants as J
import judge_scripts as S
from judge_actuator import Delivered
from judge_harness import Emitted, Rig, Truth
from dls.config import ConfigError
from dls.curve import HOME_TZ, round_half_up

DEC2 = datetime(2026, 12, 2, tzinfo=HOME_TZ)   # Wednesday, workday
DEC3 = datetime(2026, 12, 3, tzinfo=HOME_TZ)   # Thursday
JUN20 = datetime(2026, 6, 20, tzinfo=HOME_TZ)  # Saturday
LIVING = [331, 333, 335]
REPO = Path(__file__).resolve().parents[4]


@pytest.fixture(scope="module")
def cfg6():
    """House config as spec v6/v7 section 10 writes it, every room owner: brain,
    with the judge's test copy `tv_epp` in the great room (two EPPs)."""
    return A.judge_config_v6()


@pytest.fixture(scope="module")
def cfgh():
    """T4: the shipped house.yaml layout - the great room has only `bar_epp`."""
    try:
        return A.judge_config_house()
    except ConfigError as exc:
        pytest.fail(f"the loader refuses the shipped config/house.yaml: {exc}")


def _all_dls(d):
    for room in d["rooms"].values():
        room.pop("owner", None)


def rig_at(cfg, day: datetime, hhmm: str, tmp, **kw) -> Rig:
    hh, mm = map(int, hhmm.split(":"))
    return Rig(cfg, day.replace(hour=hh, minute=mm), tmp, **kw)


def fail(msg: str, rig: Rig, light=None, start=None, end=None) -> None:
    pytest.fail(msg + "\n--- commands ---\n" + rig.describe(light, start, end))


def sets(rig: Rig, light: int, start=None, end=None):
    return rig.cmds(light, start, end, kind="SET")


def delivered_on(rig: Rig, lights, start, end):
    s, e = rig.t(start), rig.t(end)
    return sorted((d for d in rig.act.delivered
                   if d.kind == "SET" and d.light_id in lights and d.value > 0 and s <= d.time <= e),
                  key=lambda d: d.time)


def safe_run(rig: Rig, until: str) -> None:
    try:
        rig.run_until(until)
    except Exception as exc:  # a crash is a behaviour failure of the brain
        pytest.fail(f"brain raised {type(exc).__name__}: {exc} at {rig.now:%H:%M:%S}")


def _fmt(em) -> str:
    c = em.cmd
    return f"{em.time:%H:%M:%S.%f}"[:-3] + f" {c.kind} {c.light_id}={c.value} {c.fade_ms}ms {c.transition}"


def _dfmt(d) -> str:
    return f"{d.time:%H:%M:%S.%f}"[:-3] + f" {d.kind} {d.light_id}={d.value} [{d.result}]"


def _gate_walk_in(rig: Rig, lights, anchor: datetime, label: str) -> list[str]:
    """No light before `anchor`; every light within 1 s of it, the first within 300 ms."""
    out = []
    early = [d for d in rig.act.delivered if d.kind == "SET" and d.light_id in lights and d.value > 0
             and rig.start <= d.time < anchor and d.time >= anchor - timedelta(minutes=5)]
    if early:
        out.append(f"{label}: light before {anchor:%H:%M:%S.%f} - first {_dfmt(early[0])}")
    got: dict[int, datetime] = {}
    for d in rig.act.delivered:
        if d.kind == "SET" and d.light_id in lights and d.value > 0 and anchor <= d.time <= anchor + timedelta(seconds=1):
            got.setdefault(d.light_id, d.time)
    missing = [lid for lid in lights if lid not in got]
    if missing:
        out.append(f"{label}: no light within 1 s of {anchor:%H:%M:%S.%f} for {missing}")
    elif min(got.values()) > anchor + timedelta(milliseconds=300):
        out.append(f"{label}: first light {(min(got.values()) - anchor).total_seconds():.3f} s after "
                   f"{anchor:%H:%M:%S.%f} (S1: 300 ms)")
    return out


# ------------------------------------------------------------- R4-01 night gate enforced (T1)
def test_R4_01_night_gate_enforced_and_short_pass_stays_dark(cfgh, tmp_path):
    """Spec v7 8.1 / 14 (T1, owner decision 5). Shipped layout (bar EPP only),
    Thursday 03:00, inside the sensor night window:
    - a person enters at 03:00:00 and stays 5 min: no light before the gate end
      (03:01:00), then every light within 1 s, the first within 300 ms;
    - a person passes through at 03:20:00 for 40 s (shorter than the gate):
      the room stays dark."""
    r = rig_at(cfgh, DEC3, "02:50", tmp_path, ambient={"bar_epp": 0.2})
    r.person("living_room", "03:00", "03:05")
    r.person("living_room", "03:20", "03:20:40")
    safe_run(r, "03:26")
    v = J.check_s1(r)
    short = delivered_on(r, LIVING, "03:20", "03:26")
    if short:
        v.append(f"the 40 s pass at 03:20 was lit: {_dfmt(short[0])}")
    if v:
        fail("; ".join(v), r, None, "02:59", "03:26")


# ------------------------------------------------------------- R4-02 gate restarts when radar drops
def test_R4_02_night_gate_restarts_when_radar_drops(cfgh, tmp_path):
    """Spec 8.1: "if the radar signal drops, the gate starts again". 03:00:00 a
    person enters (PIR, presence, tracking); the EPP loses the track from
    03:00:40 to 03:00:42 (presence stays). The gate starts again at 03:00:42:
    no light before 03:01:42, then within 300 ms / 1 s of it."""
    r = rig_at(cfgh, DEC3, "02:50", tmp_path, ambient={"bar_epp": 0.2})
    r.person("living_room", "03:00", "03:10", s1=False)
    r.sensor("03:00:40", "bar_epp", track=False)
    r.sensor("03:00:42", "bar_epp", track=True)
    safe_run(r, "03:03")
    v = _gate_walk_in(r, LIVING, r.t("03:01:42"), "gate restarted at 03:00:42")
    if v:
        fail("; ".join(v), r, None, "02:59", "03:03")


# ------------------------------------------------------------- R4-03 restart during the gate wait
def test_R4_03_restart_during_night_gate_does_not_light_early(cfgh, tmp_path):
    """Spec v7 5, 8.1: the gate is not saved; inside the sensor night window the
    re-read after a restart never lights a dark room at once - the gate starts
    fresh at the re-read. 03:00:00 a person enters and stays; the brain restarts
    at 03:00:30 (down 2 s, back 03:00:32, sensors re-read 03:00:33). No light
    before 03:01:33; then within 300 ms / 1 s (check_s1 with the v7 rule)."""
    r = rig_at(cfgh, DEC3, "02:50", tmp_path, ambient={"bar_epp": 0.2})
    r.person("living_room", "03:00", "03:10")
    r.restart("03:00:30", downtime_s=2)
    safe_run(r, "03:03")
    v = J.check_s1(r)
    if v:
        fail("; ".join(v), r, None, "02:59", "03:03")


# ------------------------------------------------------------- R4-04 gate deadline between ticks
def test_R4_04_night_walk_in_meets_300ms_from_gate_end_between_ticks(cfgh, tmp_path):
    """Spec v7 8.1 "Gate deadline", 13 step 3: a person enters at 03:00:00.500,
    so the gate ends at 03:01:00.500, between two 1 s ticks. The runtime steps
    the core at its `next_deadline` (the harness does the same); the first light
    must leave within 300 ms of 03:01:00.500, not at the next tick."""
    r = rig_at(cfgh, DEC3, "02:50", tmp_path, ambient={"bar_epp": 0.2})
    r.person("living_room", "03:00:00.5", "03:10", s1=False)
    safe_run(r, "03:03")
    v = _gate_walk_in(r, LIVING, r.t("03:01:00.5"), "gate end 03:01:00.500")
    if v:
        fail("; ".join(v), r, None, "02:59", "03:03")


# ------------------------------------------------------------- R4-05 PIR held high (M3)
def test_R4_05_pir_held_high_agrees_with_late_radar_onset(cfg6, tmp_path):
    """Spec v7 8.1 (M3). Laundry EP1 (PIR + mmWave, no tracking), 20:00, outside
    the night window:
    A. PIR rises 20:00:00 and is held high (ESPHome hold time); presence rises
       20:00:08 (8 s later, beyond `agree_window`). The PIR is high at the radar
       onset, so they agree: light within 300 ms of 20:00:08, none before.
    B. PIR pulses 20:10:00-20:10:01 and falls; presence rises 20:10:09: the PIR
       fell 8 s before the onset, so no light (to 20:10:40).
    C. Presence rises 20:20:00 and stays (no PIR); PIR fires 20:20:10: the radar
       onset is 10 s old, so no light (ghost guard, unchanged; to 20:20:40)."""
    r = rig_at(cfg6, DEC2, "19:58", tmp_path)
    r.sensor("20:00:00", "laundry_ep1", pir=True)
    r.sensor("20:00:08", "laundry_ep1", occupancy=True)
    r.sensor("20:01:00", "laundry_ep1", pir=False, occupancy=False)
    r.sensor("20:10:00", "laundry_ep1", pir=True)
    r.sensor("20:10:01", "laundry_ep1", pir=False)
    r.sensor("20:10:09", "laundry_ep1", occupancy=True)
    r.sensor("20:11:00", "laundry_ep1", occupancy=False)
    r.sensor("20:20:00", "laundry_ep1", occupancy=True)
    r.sensor("20:20:10", "laundry_ep1", pir=True)
    r.sensor("20:20:12", "laundry_ep1", pir=False)
    r.sensor("20:21:00", "laundry_ep1", occupancy=False)
    safe_run(r, "20:21:30")
    v = _gate_walk_in(r, [568], r.t("20:00:08"), "A (PIR held high, radar 8 s later)")
    b = delivered_on(r, [568], "20:09:30", "20:10:40")
    if b:
        v.append(f"B: lit although the PIR fell 8 s before the radar onset: {_dfmt(b[0])}")
    c = delivered_on(r, [568], "20:19:30", "20:20:40")
    if c:
        v.append(f"C: lit on a PIR 10 s after a radar onset (ghost guard): {_dfmt(c[0])}")
    if v:
        fail("; ".join(v), r, 568, "19:59", "20:21:30")


# ------------------------------------------------------------- R4-06 stuck-static guard
def test_R4_06_stuck_static_guard_static_trust(tmp_path):
    """Spec 8.1 stuck-static guard. Great room with two EPPs (judge layout),
    `static_trust: 10m` on bar_epp. Wednesday afternoon: bar_epp presence
    latches on a ghost at 13:50 (no PIR, no tracking, never clears). A person is
    in the room 14:00-14:30, seen by tv_epp only. bar_epp is distrusted from
    14:00, so it neither lit the room before 14:00 nor holds it after 14:30:
    the room clears at 14:30 and is dark after the 20 min off delay and the
    30 s fade (checked at 14:52)."""
    def trust(d):
        d["sensors"]["bar_epp"]["static_trust"] = "10m"
    cfg = A.judge_config_v6(trust)
    r = rig_at(cfg, DEC2, "13:40", tmp_path, ambient={"bar_epp": 0.5})
    r.sensor("13:50", "bar_epp", occupancy=True)
    r.person("living_room", "14:00", "14:30", sensors=["tv_epp"])
    safe_run(r, "14:52")
    v = []
    pre = delivered_on(r, LIVING, "13:50", "13:59:59")
    if pre:
        v.append(f"lit by a latched presence alone before the person came: {_dfmt(pre[0])}")
    v += J.check_s1(r)
    lit = {lid: r.level(lid, "14:52") for lid in LIVING if r.level(lid, "14:52") > 0}
    if lit:
        v.append(f"still lit at 14:52 (person left 14:30; the distrusted bar_epp held the room): {lit}")
    if v:
        fail("; ".join(v), r, None, "13:49", "14:52")


# ------------------------------------------------------------- R4-07 evidence policy, no tracking
def test_R4_07_pir_is_motion_evidence_at_night_on_a_sensor_without_tracking(cfg6, tmp_path):
    """Spec 8.1 evidence policy (FP300 / EP1 shape: PIR + presence, no tracking,
    no `night_pir: ignore`): its PIR is the motion evidence, by night too. A
    person sits still in the laundry from 23:30 to 01:00 (presence held, PIR
    false after 2 min) and moves enough to fire the PIR every 8 minutes. The
    stuck rule must not trip, so the light never goes off under the person (S2)
    and is on at 00:55. The night walk-in waits for the 60 s gate (S1, v7)."""
    r = rig_at(cfg6, DEC2, "23:20", tmp_path)
    r.person("laundry", "23:30", "+1 01:00", still_after=timedelta(minutes=2))
    t = r.t("23:40")
    while t < r.t("+1 01:00"):
        r.sensor(t, "laundry_ep1", pir=True)
        r.sensor(t + timedelta(seconds=2), "laundry_ep1", pir=False)
        t += timedelta(minutes=8)
    safe_run(r, "+1 00:56")
    v = J.check_s1(r) + J.check_s2(r)
    if r.level(568, "+1 00:55") <= 0:
        v.append(f"laundry dark at 00:55 under a still person whose PIR fires every 8 min")
    if v:
        fail("; ".join(v[:6]), r, 568, "23:29", "+1 00:56")


# ------------------------------------------------------------- R4-08 outdoor lux
def test_R4_08_outdoor_lux_station_used_when_room_lux_is_missing(tmp_path):
    """Spec 4.2 (optional measured outdoor lux). June noon: the sun model says
    full daylight (factor 0). The great room's lux sensor (bar_epp) is lost at
    11:00; the room still has tv_epp for occupancy. The outdoor station (config
    `outdoor_lux: {sensor: outdoor_station, dark: 500, bright: 5000}`) reports
    100 lux (a dark storm) every 30 s. A walk-in at 12:00 uses the station
    (factor 1): every light at least 60 (curve 70), not the sun model's dim
    level. The config without `outdoor_lux` is the rest of this suite."""
    top = {"outdoor_lux": {"sensor": "outdoor_station", "dark": 500, "bright": 5000}}
    cfg = A.judge_config_v6(top=top)
    if cfg.outdoor_lux is None:
        pytest.fail("the loader dropped `outdoor_lux`")
    r = rig_at(cfg, JUN20, "10:50", tmp_path, ambient={"bar_epp": 30.0})
    r.sensor_lost("11:00", "bar_epp")
    t = r.t("10:51")
    while t < r.t("12:10"):
        r.call(t, lambda: [A.sensor_event("outdoor_station", lux=100.0)])
        t += timedelta(seconds=30)
    r.person("living_room", "12:00", "12:30", sensors=["tv_epp"], s1=False)
    safe_run(r, "12:01")
    v = []
    for lid in LIVING:
        got = [d for d in r.act.delivered if d.light_id == lid and d.kind == "SET"
               and r.t("12:00") <= d.time <= r.t("12:00:01")]
        if not got or got[0].value < 60:
            v.append(f"{lid}: walk-in {got[0].value if got else 'none'} (station says dark: expected >= 60)")
    if v:
        fail("; ".join(v), r, None, "11:59", "12:01")


# ------------------------------------------------------------- R4-09 LinkDown (M4)
def test_R4_09_link_down_sends_nothing_and_leaves_no_false_hand(cfg6, tmp_path):
    """Spec v7 9.1 / 9.4 (M4). Living room occupied all evening, drifting down the
    curve (45 at 21:00 to 20 at 23:30). The actuator link drops 21:30:00 and
    comes back 21:45:00 (no brain restart, no hand). While the link is down the
    brain emits nothing (Automation effectively off). After the reconcile SNAP
    the brain keeps driving the lights: each gets a delivered SET by 22:30 and
    is within 3 of the curve at 23:00 (nothing it computed during the gap was
    read as a hand)."""
    r = rig_at(cfg6, DEC2, "20:40", tmp_path)
    r.person("living_room", "20:45", "23:50")
    r.link_down("21:30")
    r.link_up("21:45")
    safe_run(r, "23:00")
    v = []
    gap = r.cmds(start="21:30", end="21:44:59.999")
    if gap:
        v.append(f"{len(gap)} commands emitted while the link was down, first {_fmt(gap[0])}")
    want = round_half_up(r.curve("living", "23:00"))
    for lid in LIVING:
        after = [d for d in r.act.delivered if d.light_id == lid and d.kind == "SET"
                 and r.t("21:45") <= d.time <= r.t("22:30")]
        lvl = r.level(lid, "23:00")
        if not after or abs(lvl - want) > 3:
            v.append(f"{lid}: {len(after)} SETs after the reconnect, level {lvl:.0f} at 23:00 "
                     f"(curve {want}): frozen as if a hand")
    if v:
        fail("; ".join(v), r, None, "21:29", "23:00")


# ------------------------------------------------------------- R4-10 ERR OFF (M5)
def test_R4_10_err_off_is_handled_as_automation_off(cfg6, tmp_path):
    """Spec v7 9.1 (M5): `ERR <seq> OFF` is handled as `A off`. The actuator's
    switch goes off at 20:00 but its `A off` line never reaches the brain. A
    person enters the laundry at 20:05; the walk-in is refused `ERR OFF`. From
    that answer on the brain sends nothing (no retry, no drift) until `A on`
    (20:25). After `A on` a new visit at 20:30 is lit as usual (S1)."""
    r = rig_at(cfg6, DEC2, "19:58", tmp_path, acks=True)
    r.actuator_switch("20:00", False)
    r.person("laundry", "20:05", "20:20", s1=False)
    r.set_automation("20:25", True)
    r.person("laundry", "20:30", "20:35", s1=False)
    safe_run(r, "20:31")
    v = []
    offs = sorted(d.time for d in r.act.refused if d.result == "AUTO_OFF")
    if not offs:
        v.append("harness: no command was refused while the actuator was off (no walk-in at 20:05?)")
    else:
        after = r.cmds(start=offs[0] + timedelta(milliseconds=1), end="20:24:59.999")
        if after:
            v.append(f"{len(after)} commands after `ERR {offs[0]:%H:%M:%S} OFF` before `A on`, first {_fmt(after[0])}")
    v += J.check_s1(r, [("laundry", r.t("20:30"))])
    if v:
        fail("; ".join(v), r, 568, "20:04", "20:31")


# ------------------------------------------------------------- R4-11 ERR BUSY twice (M5)
def test_R4_11_refused_command_is_not_read_as_a_hand(cfg6, tmp_path):
    """Spec v7 9.1 (M5). The actuator sends a periodic SNAP every 60 s. A person
    is in the living room 20:45-22:00; the room empties and its vacancy fade
    (about 22:20) to 331 is answered `ERR BUSY`, and so is the retry: the
    command never reaches the light, which stays at about 32. Nobody touched
    it. The brain resets 331's last command to "ours at 32", so the next
    periodic SNAP is not a hand-on in a vacant room, and the vacancy rule sends
    the fade again: 331 is off by 22:30 (333 and 335 are off at 22:21).
    (A one-point drift refused BUSY would be invisible: the 1-point Lutron
    tolerance makes the real level ours anyway.)"""
    r = rig_at(cfg6, DEC2, "20:40", tmp_path, acks=True, periodic_snap_s=60)
    r.person("living_room", "20:45", "22:00", s1=False)
    r.call("22:19", lambda: r.act.busy_next(331, 2))
    safe_run(r, "22:30")
    v = []
    busy = sorted(d.time for d in r.act.refused if d.result == "BUSY" and d.light_id == 331)
    if len(busy) < 2:
        v.append(f"harness: {len(busy)} commands to 331 refused BUSY (expected the vacancy fade and its retry)")
    if r.level(333, "22:30") > 0:
        v.append("harness: 333 still lit at 22:30 (no vacancy fade?)")
    if r.level(331, "22:30") > 0:
        v.append(f"331 still {r.level(331, '22:30'):.0f} at 22:30 in the vacant room: the refused fade "
                 "left a stale last command and the real level was taken as a hand")
    if v:
        fail("; ".join(v), r, 331, "22:15", "22:30")


# ------------------------------------------------------------- R4-12 A on walk-in waits for SNAP (M6)
def _m6_rig(cfg, tmp, hand: bool) -> Rig:
    r = rig_at(cfg, DEC2, "19:58", tmp)
    r.set_automation("20:00", False)
    r.person("laundry", "20:05", "20:30", s1=False)
    r.link_down("20:10")
    if hand:
        r.hand("20:11", 568, 50)  # made during the gap: its report is lost with the link
    r.actuator_switch("20:12", True)
    r.link_up("20:13", snap_delay_s=0.5)  # `A on` at 20:13:00, SNAP at 20:13:00.500
    return r


def test_R4_12_a_on_walk_in_waits_for_the_reconcile_snap(cfg6, tmp_path):
    """Spec v7 9.4 (M6). Automation off from 20:00; a person enters the laundry at
    20:05 and sits in the dark. The link drops at 20:10; the switch is turned on
    at 20:12 while the link is down; the link comes back at 20:13 (`A on` at
    20:13:00, the reconcile SNAP at 20:13:00.500).
    A. A hand turned 568 on to 50 during the gap: the SNAP shows it, it is a hand
       override, and no command reaches 568 (the walk-in may not act on the
       stale 0 report from before the gap).
    B. No hand: the room is still dark and occupied, so the walk-in follows the
       SNAP - not before it, and within 1 s after it."""
    v = []
    ra = _m6_rig(cfg6, tmp_path / "a", hand=True)
    safe_run(ra, "20:20")
    ca = ra.cmds(568, "20:11", "20:20")
    if ca:
        v.append(f"A: {len(ca)} commands to 568 after the hand made during the gap, first {_fmt(ca[0])}")
    rb = _m6_rig(cfg6, tmp_path / "b", hand=False)
    safe_run(rb, "20:15")
    early = rb.cmds(568, "20:10", "20:13:00.499")
    if early:
        v.append(f"B: command to 568 before the reconcile SNAP: {_fmt(early[0])}")
    lit = delivered_on(rb, [568], "20:13:00.5", "20:13:01.5")
    if not lit:
        v.append("B: no walk-in within 1 s of the reconcile SNAP for the dark occupied laundry")
    if v:
        msg = "; ".join(v)
        pytest.fail(msg + "\n--- A ---\n" + ra.describe(568, "20:00", "20:20")
                    + "\n--- B ---\n" + rb.describe(568, "20:00", "20:15"))


# ------------------------------------------------------------- R4-13 shadow src=dls (M1)
def test_R4_13_shadow_dls_writes_are_src_dls_not_overrides(tmp_path):
    """Spec v7 9.5 / 13 step 5 (M1). Shadow mode, every room owned by DLS. A person
    is in the living room 20:00-23:00. The old DLS writes the ceilings: 45 at
    20:00:00.3 (its walk-in) and 40 at 21:30 (its own drift). These are not
    hands: the writer log marks every report of 331 `src=dls` (none `unknown`),
    and the would-be log keeps following the curve (would-be SETs to 331 after
    21:31, the curve falls from 45 at 21:00 to 30 at 22:30)."""
    cfg = A.judge_config_v6(_all_dls, top={"shadow": True})
    r = rig_at(cfg, DEC2, "19:50", tmp_path)
    r.person("living_room", "20:00", "23:00", s1=False)
    for lid in LIVING:
        r.dls_write("20:00:00.3", lid, 45)
        r.dls_write("21:30", lid, 40)
    safe_run(r, "22:30")
    v = []
    log = A.shadow_log(r.brain)
    later = [e for e in log if e[1] == 331 and e[2] == "SET" and e[0] is not None and e[0] > r.t("21:31")]
    if not later:
        v.append("no would-be SET to 331 after 21:31: the DLS writes were adopted as hands")
    wl = [e for e in A.writer_log(r.brain) if e[1] == 331 and e[0] is not None and e[0] >= r.t("20:00")]
    if not wl:
        v.append("no writer-log line for 331's reports (brain.writer_log)")
    bad = [e for e in wl if e[3] != "dls"]
    if bad:
        v.append(f"writer-log lines for 331 not `src=dls`: {bad[:3]}")
    if v:
        lines = [f"{e[0]:%H:%M:%S} {e[2]} {e[3]} {e[4]}" for e in log if e[1] == 331]
        pytest.fail("; ".join(v) + "\n--- would-be 331 ---\n" + "\n".join(lines[-20:]))


# ------------------------------------------------------------- R4-14 shadow scenes (M2)
def test_R4_14_shadow_scene_is_held_in_memory(tmp_path):
    """Spec v7 9.1 / 13 step 5 (M2). Shadow mode, every room owned by DLS. The
    downstairs lamps are lit by the would-be hours start fade (sunset-60 is
    about 15:58). At 19:00 the keypad presses Downstairs / Dinner: the actuator
    sends the `S` line (its ApplyScene is called from the same keypad event) and
    DLS sets 478 to 75 and 476 to 50 at 19:00:00.5. The brain holds both lamps as
    a scene in memory: no would-be command to 478 or 476 from 19:00:06 to 23:00
    (the scene holds until the room's hours end at 23:30)."""
    cfg = A.judge_config_v6(_all_dls, top={"shadow": True})
    r = rig_at(cfg, DEC2, "15:30", tmp_path)
    r.scene("19:00", "Downstairs", "Dinner")
    r.dls_write("19:00:00.5", 478, 75)
    r.dls_write("19:00:00.5", 476, 50)
    safe_run(r, "23:00")
    v = []
    log = A.shadow_log(r.brain)
    before = [e for e in log if e[1] == 478 and e[2] == "SET" and e[3] > 0 and e[0] is not None and e[0] < r.t("19:00")]
    if not before:
        v.append("no would-be light-up of 478 before 19:00 (room not computed in shadow?)")
    held = [e for e in log if e[1] in (478, 476) and e[0] is not None and r.t("19:00:06") <= e[0] <= r.t("23:00")]
    if held:
        v.append(f"{len(held)} would-be commands to scene-held lamps, first {held[0]}")
    if r.emitted:
        v.append(f"{len(r.emitted)} commands emitted in shadow mode")
    if v:
        pytest.fail("; ".join(v))


# ------------------------------------------------------------- R4-15 state file faults
def test_R4_15a_corrupt_state_file_falls_back_to_first_start(cfg6, tmp_path):
    """Spec v7 5. The brain restarts at 19:10 (down 2 s) and finds a corrupt state
    file. It does not crash; it raises an alert naming the state file; it runs by
    the first-start rules, so a walk-in to the dark laundry at 19:15 works (S1)."""
    r = rig_at(cfg6, DEC2, "19:00", tmp_path)
    r.restart("19:10", downtime_s=2)

    def corrupt() -> None:
        r.state_path.write_text("{ this is not json", encoding="utf-8")
    r.call("19:10:01", corrupt)
    r.person("laundry", "19:15", "19:20")
    safe_run(r, "19:16")
    v = J.check_s1(r)
    alerts = A.brain_alerts(r.brain)
    if not any("state" in a.lower() for a in alerts):
        v.append(f"no alert about the unreadable state file (alerts: {alerts})")
    if v:
        fail("; ".join(v), r, 568, "19:09", "19:16")


def test_R4_15b_unwritable_state_file_never_crashes_or_sleeps(cfg6, tmp_path, monkeypatch):
    """Spec v7 5. At 20:05 the state file's place is taken by a directory, so
    every write fails. The core may not raise and may not sleep (any `sleep`
    bound in a `dls.*` module is replaced by one that raises). The brain keeps
    working (a walk-in at 20:10 is lit, S1), alerts about the state file, and
    once the directory is gone (20:21) writes the file again and clears the
    alert (checked at 20:25)."""
    def no_sleep(*_a, **_k):
        raise AssertionError("the decision core slept (spec v7 5: never sleeps or waits on the file)")
    for name, mod in list(sys.modules.items()):
        if (name == "dls" or name.startswith("dls.")) and hasattr(mod, "sleep"):
            monkeypatch.setattr(mod, "sleep", no_sleep)
    r = rig_at(cfg6, DEC2, "20:00", tmp_path)

    def block() -> None:
        if r.state_path.is_file():
            r.state_path.unlink()
        r.state_path.mkdir()

    def unblock() -> None:
        if r.state_path.is_dir():
            os.rmdir(r.state_path)
    r.call("20:05", block)
    r.person("laundry", "20:10", "20:15")
    seen: dict[str, list[str]] = {}
    r.call("20:20", lambda: seen.__setitem__("20:20", list(A.brain_alerts(r.brain))))
    r.call("20:21", unblock)
    safe_run(r, "20:25")
    v = J.check_s1(r)
    if not any("state" in a.lower() for a in seen.get("20:20", [])):
        v.append(f"no alert about the failed state-file write at 20:20 (alerts: {seen.get('20:20')})")
    if not r.state_path.is_file():
        v.append("state file not written again after the directory was removed (20:21-20:25)")
    still = [a for a in A.brain_alerts(r.brain) if "state" in a.lower()]
    if still:
        v.append(f"state-file alert not cleared after a good write: {still}")
    if v:
        fail("; ".join(v), r, 568, "20:04", "20:25")


# ------------------------------------------------------------- R4-16 alerts clear
def test_R4_16_not_responding_alert_clears_when_light_responds(cfg6, tmp_path):
    """Spec v7 13 step 3 (alerts are the conditions active now). The laundry's two
    next SETs are lost on the way to the device (answered OK, no effect), so the
    20:00 walk-in and its retry never act: the brain alerts that 568 is not
    responding (seen at 20:01:30). The person leaves at 20:05; the vacancy SET 0
    reaches the light and is confirmed by its report, so by 20:08 no alert names
    568 any more."""
    r = rig_at(cfg6, DEC2, "19:58", tmp_path)
    r.call("19:59", lambda: r.act.ignore_commands(568, "SET", 2))
    r.person("laundry", "20:00", "20:05", s1=False)
    seen: dict[str, list[str]] = {}
    r.call("20:01:30", lambda: seen.__setitem__("a", list(A.brain_alerts(r.brain))))
    safe_run(r, "20:08")
    v = []
    if not any("568" in a for a in seen.get("a", [])):
        v.append(f"no 'not responding' alert naming 568 at 20:01:30 (alerts: {seen.get('a')})")
    confirmed = [d for d in r.act.delivered if d.light_id == 568 and d.kind == "SET" and d.time >= r.t("20:05")]
    if not confirmed:
        v.append("harness: no SET reached 568 after 20:05 (no vacancy command?)")
    left = [a for a in A.brain_alerts(r.brain) if "568" in a]
    if left:
        v.append(f"alert still active at 20:08 after 568 confirmed a command: {left}")
    if v:
        fail("; ".join(v), r, 568, "19:59", "20:08")


# ------------------------------------------------------------- R4-17 config minors
def test_R4_17a_legacy_entity_key_is_refused():
    """Spec v7 10: `entity` is an unknown key. A laundry sensor written with
    `entity:` is refused, and so is the laundry room that uses it (or the whole
    load fails); it is never silently read as `presence`."""
    def legacy(d):
        s = d["sensors"]["laundry_ep1"]
        s["entity"] = s.pop("presence")
    try:
        cfg = A.judge_config_house(legacy)
    except ConfigError:
        return
    if "laundry" in cfg.rooms and "laundry" not in (cfg.room_errors or {}):
        pytest.fail("sensor key `entity` accepted: the laundry room runs on a refused key")


def test_R4_17b_scene_group_key_with_space_is_refused_alone():
    """Spec v7 10: scene group keys are single tokens (they travel in the `S`
    line). A group `Guest Bedroom` is refused with an alert naming it; the rest
    of the config (the Downstairs group, every room) still loads."""
    def spaced(d):
        d["scenes"]["Guest Bedroom"] = {"rooms": ["guest_bedroom"], "Max": {482: 40}}
    try:
        cfg = A.judge_config_house(spaced)
    except ConfigError as exc:
        pytest.fail(f"one bad scene group refused the whole config: {exc}")
    v = []
    if "Guest Bedroom" in cfg.scenes:
        v.append("scene group `Guest Bedroom` accepted (key with a space)")
    if "Downstairs" not in cfg.scenes or "guest_bedroom" not in cfg.rooms:
        v.append("the rest of the config did not load")
    if not any("Guest Bedroom" in str(a) for a in (cfg.alerts or [])):
        v.append(f"no alert naming the refused scene group (alerts: {cfg.alerts})")
    if v:
        pytest.fail("; ".join(v))


def test_R4_17c_build_c4z_package_names_has_dls_actuator():
    """Spec 11 (minor of the final review): `tools/build_c4z.py` PACKAGE_NAMES
    has a `dls-actuator` entry."""
    path = REPO / "tools" / "build_c4z.py"
    if str(path.parent) not in sys.path:
        sys.path.append(str(path.parent))  # build_c4z imports its sibling check_c4z
    spec = importlib.util.spec_from_file_location("judge_build_c4z", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    if "dls-actuator" not in getattr(mod, "PACKAGE_NAMES", {}):
        pytest.fail("PACKAGE_NAMES in tools/build_c4z.py has no `dls-actuator` entry")


# ------------------------------------------------------------- R4-18 shipped layout (T4)
def _night_visit_bar(cfg, tmp, **kw):
    """The 03:00 two-minute night visit on the shipped layout (bar EPP only)."""
    r = Rig(cfg, datetime(2026, 12, 3, 2, 30, tzinfo=HOME_TZ), tmp,
            ambient={"bar_epp": 0.2, "laundry_ep1": 0.2}, **kw)
    r.person("living_room", "03:00", "03:02", s1=True)
    return r, "04:00"


T4_SCENARIOS = {
    "december_workday": S.december_workday,
    "june_saturday": S.june_saturday,
    "parents_home": S.parents_home,
    "night_visit_bar": _night_visit_bar,
}


@pytest.mark.parametrize("name", sorted(T4_SCENARIOS))
def test_R4_18_scripted_days_on_shipped_layout(name, cfgh, tmp_path):
    """T4: the scripted days of spec 14 on the shipped great-room layout (one EPP,
    the bar EPP: at night tracking alone is the on-evidence, PIR ignored). S1
    (v7 night rule), S2, S3 (v7 exemption), S4, S7 against the script."""
    r, end = T4_SCENARIOS[name](cfgh, tmp_path)
    safe_run(r, end)
    v = J.check_all(r, "1234 7")
    if v:
        pytest.fail(f"{len(v)} violations on the shipped layout ({name}):\n" + "\n".join(v[:12]))


# ------------------------------------------------------------- R4-19 judge self-test (T1, T2)
def _fake_rig(cfg, entries: list[tuple[str, datetime]], cmds: list[tuple[datetime, int, int, float]]):
    """A rig with no brain: the scripted entries and the given SETs (time, light,
    value, real level before) as both emitted and delivered. Lights are dark
    before any command."""
    truth = Truth()
    for room, t0 in entries:
        truth.presence.setdefault(room, []).append([t0, t0 + timedelta(minutes=10)])
        truth.s1_points.append((room, t0))
    emitted, delivered = [], []
    for i, (t, lid, val, before) in enumerate(cmds, start=1):
        c = SimpleNamespace(kind="SET", seq=i, light_id=lid, value=val, fade_ms=2000, priority=False,
                            transition="test")
        emitted.append(Emitted(t, c, 0))
        delivered.append(Delivered(t, t, "SET", lid, val, 2000, False, "test", i, before))
    act = SimpleNamespace(delivered=delivered, real_level=lambda lid, when: 0.0)
    return SimpleNamespace(cfg=cfg, truth=truth, emitted=emitted, act=act, restart_log=[])


def test_R4_19_judge_self_test_night_gate_and_s3_exemption(cfgh):
    """Judge self-test (T1, T2). Not a brain test: it shows the v7 checks catch
    what the round-3 checks let through.
    - T1: a night entry at 03:00 lit at 03:00:00.200 (no gate) fails S1.
    - T2: a drop 45 -> 30 two seconds after an entry is an S3 violation; the
      walk-in raise 0 -> 45 at the entry is not."""
    v = []
    t0 = DEC3.replace(hour=3)
    night = _fake_rig(cfgh, [("living_room", t0)],
                      [(t0 + timedelta(milliseconds=200), lid, 5, 0.0) for lid in LIVING])
    if not J.check_s1(night):
        v.append("T1: S1 passed a night light 200 ms after the entry (no 60 s gate)")
    e = DEC2.replace(hour=20)
    day = _fake_rig(cfgh, [("living_room", e)],
                    [(e + timedelta(milliseconds=100), 331, 45, 0.0),
                     (e + timedelta(seconds=2), 333, 30, 45.0)])
    s3 = J.check_s3(day)
    if not any("333" in x for x in s3):
        v.append("T2: S3 let a 45 -> 30 drop through because it came 2 s after an entry")
    if any("331" in x for x in s3):
        v.append(f"T2: S3 flagged the walk-in raise: {s3}")
    if v:
        pytest.fail("; ".join(v))
