"""Reproduction tests for the stage-1 brain faults (spec 14, list of 34) and
the findings of REVIEW-opus.md / REVIEW-sol.md.

Naming: test_F<nn>_... is fault nn of spec 14; OPUS<n> / SOL<n> name the
review finding (numbered in JUDGE-REPORT.md). A test that reproduces several
IDs carries all of them in its name.

Every assertion is about what reached the fake actuator or what the lights
really did, judged against the script. Each test was checked to fail on
HEAD 08d1231 (brain code unchanged since stage 1, b712431) for the stated
behavioural reason; JUDGE-REPORT.md lists the observed failure of each.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import os

import pytest

import judge_adapter as A
import judge_invariants as J
from judge_harness import Rig
from dls.curve import HOME_TZ

DEC2 = datetime(2026, 12, 2, tzinfo=HOME_TZ)   # Wednesday, workday
DEC3 = datetime(2026, 12, 3, tzinfo=HOME_TZ)   # Thursday
JUN20 = datetime(2026, 6, 20, tzinfo=HOME_TZ)  # Saturday
LIVING = [331, 333, 335]


def rig_at(cfg, day: datetime, hhmm: str, tmp, **kw) -> Rig:
    hh, mm = map(int, hhmm.split(":"))
    return Rig(cfg, day.replace(hour=hh, minute=mm), tmp, **kw)


def fail(msg: str, rig: Rig, light=None, start=None, end=None) -> None:
    pytest.fail(msg + "\n--- commands ---\n" + rig.describe(light, start, end))


def sets(rig: Rig, light: int, start=None, end=None):
    return [e for e in rig.cmds(light, start, end, kind="SET")]


def safe_run(rig: Rig, until: str) -> None:
    try:
        rig.run_until(until)
    except Exception as exc:  # a crash is a behaviour failure of the brain
        pytest.fail(f"brain raised {type(exc).__name__}: {exc} at {rig.now:%H:%M:%S}")


def reversals(values: list[int]) -> int:
    n, d = 0, 0
    for a, b in zip(values, values[1:]):
        s = (b > a) - (b < a)
        if s and d and s != d:
            n += 1
        if s:
            d = s
    return n


# ---------------------------------------------------------------- daylight
def test_F01_OPUS1_daylight_source_flips_and_lights_pump(jcfg, tmp_path):
    """Steady evening daylight, person present: the daylight source may switch only
    on sensor-lost / third-sample edges, so the ceilings move one way and settle."""
    r = rig_at(jcfg, JUN20, "18:00", tmp_path, lux_mode="periodic10", ambient={"bar_epp": 8.0})
    r.person("living_room", "18:00", "21:30", s1=False)
    safe_run(r, "20:30")
    for lid in LIVING:
        vals = [e.cmd.value for e in sets(r, lid, "18:40", "20:30")]
        if reversals(vals) > 1:
            fail(f"light {lid} changed direction {reversals(vals)} times under steady 8 lux", r, lid, "18:40", "20:30")


def test_F20_lux_unchanged_30_minutes_flips_to_fallback(jcfg, tmp_path):
    """Constant 0.5 lux (dark day) sampled every 10 s: no 'stale' rule exists in v5,
    so the measured factor (1.0) holds and the lights never come down."""
    def no_own(d):
        d["rooms"]["living_room"]["daylight"]["own_light"] = [[0, 0], [100, 0]]
    cfg = A.judge_config(no_own)
    r = rig_at(cfg, JUN20, "10:50", tmp_path, lux_mode="periodic10", ambient={"bar_epp": 0.5})
    r.person("living_room", "11:00", "15:00")
    safe_run(r, "14:00")
    for lid in LIVING:
        downs = [e for e in sets(r, lid, "11:00", "14:00") if e.cmd.value < r.level(lid, e.time) - 0.5]
        if downs:
            fail(f"light {lid} decreased under constant dark lux (first at {downs[0].time:%H:%M:%S})", r, lid,
                 downs[0].time - timedelta(minutes=2), downs[0].time + timedelta(minutes=3))
        if r.level(lid, r.t("13:59")) < 60:
            fail(f"light {lid} at {r.level(lid, r.t('13:59')):.0f} at 13:59 in a dark room (curve 70)", r, lid, "11:00", "11:40")


def test_SOL7a_F20_unchanged_lux_report_means_unchanged_not_missing(jcfg, tmp_path):
    """ESPHome reports lux only on change. 0.5 lux reported once at 10:00 is still
    0.5 lux at noon: a walk-in into that dark room gets light (S1)."""
    def no_own(d):
        d["rooms"]["living_room"]["daylight"]["own_light"] = [[0, 0], [100, 0]]
    cfg = A.judge_config(no_own)
    r = rig_at(cfg, JUN20, "10:00", tmp_path, lux_mode="on_change", ambient={"bar_epp": 0.5})
    r.person("living_room", "12:00", "12:30")
    safe_run(r, "12:01")
    v = J.check_s1(r)
    if v:
        fail("; ".join(v), r, None, "11:59", "12:01")


def test_F19_lux_sensor_not_used_for_occupancy_is_read(jcfg, tmp_path):
    """A daylight sensor listed only in the daylight block is still read for lux."""
    def lux_only(d):
        # spec v7 10: `entity` is refused; `presence` is the v6 name of the same input
        d["sensors"]["lux_only"] = {"host": "<lux_only_ip>", "presence": "illuminance"}
        d["rooms"]["living_room"]["daylight"]["lux"] = "lux_only"
    cfg = A.judge_config(lux_only)
    r = rig_at(cfg, JUN20, "11:00", tmp_path, lux_mode="periodic10",
               ambient={"lux_only": 0.5, "bar_epp": 40.0})
    r.person("living_room", "12:00", "12:30")
    safe_run(r, "12:01")
    v = J.check_s1(r)
    if v:
        fail("dark room by its lux sensor, but: " + "; ".join(v), r, None, "11:59", "12:01")


def test_F14_OPUS9_SQ6_restart_during_storm_never_dims_under_person(jcfg, tmp_path):
    """June storm 15:00-15:20 with a person present; brain restarts at 15:10. Until
    3 samples exist again the daylight factor may raise a light, never lower it."""
    r = rig_at(jcfg, JUN20, "14:00", tmp_path, lux_mode="periodic10", ambient={"bar_epp": 25.0})
    r.person("living_room", "14:00", "16:00", s1=False)
    r.lux("15:00", "bar_epp", 0.5)
    r.lux("15:20", "bar_epp", 25.0)
    r.restart("15:10")
    safe_run(r, "15:16")
    for lid in LIVING:
        downs = [e for e in sets(r, lid, "15:10", "15:16") if e.cmd.value < r.level(lid, e.time) - 0.5]
        if downs:
            fail(f"light {lid} dimmed during the storm after the restart", r, lid, "15:09", "15:16")


# ---------------------------------------------------------------- stuck / uncertain
def test_F02_OPUS2_tracked_person_never_trips_stuck_rule(jcfg, tmp_path):
    """A person tracked continuously from 09:00 keeps their light all day."""
    r = rig_at(jcfg, DEC2, "08:50", tmp_path, ambient={"bar_epp": 0.5})
    r.person("living_room", "09:00", "15:30")
    safe_run(r, "15:00")
    v = J.check_s2(r)
    if v or r.level(331, r.t("14:59")) <= 0:
        fail("light faded under a tracked person: " + "; ".join(v[:3]), r, 331, "12:55", "15:00")


def _ghost(r: Rig):
    """Person 22:00-22:30, then both sensors latch 'occupied' with no motion."""
    r.truth.presence.setdefault("living_room", []).append([r.t("22:00"), r.t("22:30")])
    for sid in ("tv_epp", "bar_epp"):
        r.sensor("22:00", sid, occupancy=True, pir=True, track=True)
        r.sensor("22:30", sid, pir=False, track=False)  # occupancy stays latched


def test_F03_SOL3_after_uncertain_off_the_latched_reading_never_relights(jcfg, tmp_path):
    r = rig_at(jcfg, DEC2, "21:50", tmp_path, ambient={"bar_epp": 0.2})
    _ghost(r)
    safe_run(r, "+1 03:00")
    offs = [e for e in sets(r, 331) if e.cmd.value == 0]
    if not offs:
        fail("room never went dark after uncertain_off", r, 331)
    relit = [e for e in sets(r, 331, offs[0].time + timedelta(seconds=1)) if e.cmd.value > 0]
    if relit:
        fail(f"relit at {relit[0].time:%H:%M:%S} by the same latched reading", r, 331, offs[0].time - timedelta(minutes=1))


def test_F04_SOL3b_short_motion_before_uncertain_off_keeps_light(jcfg, tmp_path):
    """Still person from 22:30; a 20 s tracked movement at 23:59:30 is motion evidence
    and returns the room to people at once: no fade at 00:00."""
    r = rig_at(jcfg, DEC2, "21:50", tmp_path, ambient={"bar_epp": 0.2})
    r.person("living_room", "22:00", "+1 01:00", still_after=timedelta(minutes=30))
    r.sensor("23:59:30", "tv_epp", track=True)
    r.sensor("23:59:50", "tv_epp", track=False)
    safe_run(r, "+1 00:30")
    v = J.check_s2(r)
    if v:
        fail("; ".join(v[:3]), r, 331, "23:58", "+1 00:30")


def test_F29a_OPUS_HS_restart_in_uncertain_does_not_change_the_outcome(jcfg, tmp_path_factory):
    """Still person from 09:01 (day stuck time 240 min): `uncertain` about 13:01. A
    brief tracked movement (20 s) at 13:45 is motion evidence and returns the room
    to `people` (spec 8.1). A restart at 13:30, while the room is `uncertain`, must
    not change that outcome (spec 5: the stuck timer and trip are saved; S6).
    Differential: the same script with and without the restart; the moment the
    room goes dark must be the same. (On HEAD the restart restores the trip as a
    night trip, so the 20 s movement no longer counts.)"""
    def first_off(restart: bool):
        r = rig_at(jcfg, DEC2, "08:50", tmp_path_factory.mktemp("f29a"), ambient={"bar_epp": 0.5})
        r.person("living_room", "09:00", "15:30", still_after=timedelta(minutes=1), s1=False)
        r.sensor("13:45", "tv_epp", track=True)
        r.sensor("13:45:20", "tv_epp", track=False)
        if restart:
            r.restart("13:30")
        safe_run(r, "16:00")
        offs = [e.time for e in sets(r, 331) if e.cmd.value == 0]
        return offs[0] if offs else None, r
    base, _ = first_off(False)
    rst, r = first_off(True)
    if base is None or rst is None or abs((rst - base).total_seconds()) > 60:
        fail(f"restart in `uncertain` moved the dark moment: without {base}, with {rst}", r, 331, "13:29", "16:00")


def test_F29b_OPUS_HS_stuck_timer_survives_restart(jcfg, tmp_path, tmp_path_factory):
    """Latched sensor from 22:30. Without a restart the room goes dark at a given
    moment; a restart at 22:59 must not move that moment (timer is saved)."""
    def first_off(restart: bool):
        r = rig_at(jcfg, DEC2, "21:50", tmp_path_factory.mktemp("f29b"), ambient={"bar_epp": 0.2})
        _ghost(r)
        if restart:
            r.restart("22:59")
        safe_run(r, "+1 01:00")
        offs = [e.time for e in sets(r, 331) if e.cmd.value == 0]
        return offs[0] if offs else None, r
    base, _ = first_off(False)
    rst, r = first_off(True)
    if base is None or rst is None or abs((rst - base).total_seconds()) > 60:
        fail(f"vacancy fade moved by the restart: without {base}, with {rst}", r, 331, "22:58")


# ---------------------------------------------------------------- feedback / overrides
def test_F05_OPUS3_SOL1_confirm_retry_never_overwrites_a_hand(jcfg, tmp_path):
    r = rig_at(jcfg, DEC2, "18:59", tmp_path, ambient={"bar_epp": 0.2})
    r.call("19:00", lambda: r.act.drop_reports(331, 1))
    r.person("living_room", "19:00:01", "21:00")
    r.hand("19:00:03", 331, 20)
    safe_run(r, "19:02")
    v = J.check_s4(r)
    if v:
        fail("; ".join(v[:3]), r, 331)


def test_F06_OPUS5_hand_back_to_held_level_is_a_hand_and_glides(jcfg, tmp_path):
    """Hand 60 at 23:00, glided to about 45 by 23:40; hand back to 60 at 23:50 is a
    new hand (new baseline), which then follows the remaining fall: about 30 by 00:00."""
    r = rig_at(jcfg, DEC2, "21:50", tmp_path, ambient={"bar_epp": 0.2})
    r.person("living_room", "22:00", "+1 02:00")
    r.hand("23:00", 331, 60)
    r.hand("23:50", 331, 60)
    safe_run(r, "+1 00:20")
    lvl = r.level(331, r.t("+1 00:20"))
    if not (1 <= lvl <= 34):
        fail(f"331 at {lvl:.0f} at 00:20; expected the glide from 60 at 23:50 (about 30)", r, 331, "23:45")


def test_F07_SOL6a_lifx_hand_needs_two_reports_with_the_same_target(jcfg, tmp_path):
    """LIFX 478 at 50 (brain). App sends 75, then 60, then back to 50 within a second.
    Two different targets are not a hand; the light ends where the brain left it, so
    the evening drift continues."""
    r = rig_at(jcfg, DEC2, "15:00", tmp_path)
    r.hand("21:00:00", 478, 75, single=True)
    r.hand("21:00:00.5", 478, 60, single=True)
    r.hand("21:00:01", 478, 50, single=True)
    # the brain's own reports of 50 must be the last word: drop nothing
    safe_run(r, "22:40")
    lvl = r.level(478, r.t("22:40"))
    if lvl >= 48:
        fail(f"478 still at {lvl:.0f} at 22:40 (curve about 40): the glitch was adopted as a hold", r, 478, "20:59", "22:40")


def test_F08_OPUS6_reconcile_without_saved_command_adopts_at_hours_end(jcfg, tmp_path):
    """First start at 08:00 finds lamp 478 at 40 (left by old DLS), no saved command.
    It is left alone and adopted at the next hours end: off by 00:00."""
    r = rig_at(jcfg, DEC2, "08:00", tmp_path, initial_levels={478: 40})
    safe_run(r, "+1 00:05")
    lvl = r.level(478, r.t("+1 00:05"))
    if lvl > 0:
        fail(f"478 still at {lvl:.0f} after the hours end fade", r, 478, "23:25")


def test_SOL4c_no_saved_command_light_is_not_switched_on(jcfg, tmp_path):
    """Brain first start at 18:00 with a person in the Living Room, 331/333 at 45 and
    335 off (turned off by hand under old DLS). 335 has no saved command: the brain
    sends it nothing until the room's next vacancy."""
    r = rig_at(jcfg, DEC2, "18:00", tmp_path, ambient={"bar_epp": 0.2},
               initial_levels={331: 45, 333: 45}, initial_sensors={
                   "tv_epp": {"occupancy": True, "pir": True, "track": True},
                   "bar_epp": {"occupancy": True, "pir": True, "track": True}})
    r.truth.presence["living_room"] = [[r.t("17:00"), r.t("20:00")]]
    safe_run(r, "19:00")
    c = r.cmds(335, "18:00", "19:00")
    if c:
        fail("light with no saved command was commanded while the room stayed occupied", r, 335)


def test_F09_SOL4b_reconcile_off_in_hand_level_room_derives_re_on(jcfg, tmp_path):
    """Laundry occupied at 80. Brain down 18:30:00-18:30:10; meanwhile a hand switches
    568 off. SNAP shows 0: not an off override, the re-on is derived and sent."""
    r = rig_at(jcfg, DEC2, "17:59", tmp_path, ambient={"laundry_ep1": 1.0})
    r.person("laundry", "18:00", "19:00")
    r.restart("18:30", downtime_s=10)
    r.hand("18:30:05", 568, 0)
    safe_run(r, "18:31")
    lvl = r.level(568, r.t("18:31"))
    if lvl < 79:
        fail(f"568 at {lvl:.0f} at 18:31 with a person in the laundry (re-on not derived)", r, 568, "18:29")


def test_F10_SOL5c_re_on_comes_before_and_instead_of_on_from_off(jcfg, tmp_path):
    r = rig_at(jcfg, DEC2, "18:59", tmp_path, ambient={"laundry_ep1": 1.0})
    r.person("laundry", "19:00", "19:10")
    r.hand("19:00:30", 568, 0)
    safe_run(r, "19:01")
    mids = [e for e in sets(r, 568, "19:00:30", "19:01") if 0 < e.cmd.value < 80]
    if mids:
        fail("an on-from-off step was sent before/instead of the re-on", r, 568, "19:00:29", "19:01")
    if r.level(568, r.t("19:00:35")) < 79:
        fail("568 not back at 80 by 19:00:35", r, 568, "19:00:29", "19:01")


def test_F11_OPUS7c_re_on_restores_room_level_not_fixed_80(jcfg, tmp_path):
    """Without a walk-in level (fixed_while_occupied off) the re-on uses the curve:
    20 after 21:00, never a fixed 80."""
    def no_fixed(d):
        d["profiles"]["utility"]["fixed_while_occupied"] = False
    cfg = A.judge_config(no_fixed)
    r = rig_at(cfg, DEC2, "21:59", tmp_path, ambient={"laundry_ep1": 1.0})
    r.person("laundry", "22:00", "22:20")
    r.hand("22:05", 568, 0)
    safe_run(r, "22:06")
    ons = [e for e in sets(r, 568, "22:05", "22:06") if e.cmd.value > 0]
    if not ons or any(e.cmd.value > 21 for e in ons):
        fail("re-on did not restore the room's level (20)", r, 568, "22:04", "22:06")


def test_F12_SOL4a_reconcile_waits_for_sensor_reread_before_vacancy_fade(jcfg, tmp_path):
    """Room vacant (faded to 0 at 17:45) when the brain stops at 18:00. A person walks
    in at 18:00:30 and turns 331 on at 18:00:40 while the brain is down. Back at
    18:01: nothing may be faded before the sensors are re-read (they show the person)."""
    r = rig_at(jcfg, DEC2, "16:50", tmp_path, ambient={"bar_epp": 0.2})
    r.person("living_room", "17:00", "17:25")
    r.restart("18:00", downtime_s=60)
    r.person("living_room", "18:00:30", "19:00", s1=False)
    r.hand("18:00:40", 331, 40)
    safe_run(r, "18:05")
    v = J.check_s2(r)
    offs = [e for e in sets(r, 331, "18:01", "18:05") if e.cmd.value == 0]
    if v or offs:
        fail("vacancy fade sent before the sensors were re-read: " + "; ".join(v[:3]), r, 331, "18:00", "18:05")


# ---------------------------------------------------------------- robot / restarts
def test_F13_OPUS8_SOL9a_restart_does_not_forget_the_robot(jcfg, tmp_path):
    r = rig_at(jcfg, DEC2, "09:55", tmp_path, ambient={"laundry_ep1": 1.0})
    r.robot("10:00", "laundry", True)
    r.robot("10:20", "laundry", False)
    r.restart("10:10")
    safe_run(r, "10:20")
    offs = [e for e in sets(r, 568, "10:10", "10:20") if e.cmd.value == 0]
    if offs or r.level(568, r.t("10:15")) < 34:
        fail("robot light went off while the robot was still in the laundry", r, 568, "09:59", "10:20")


def test_F28_SOL9b_presence_latch_cleared_by_restart_spanning_0400(jcfg, tmp_path):
    """Phone Away; parents in the Living Room 19:30-20:30 set the presence latch.
    The brain is down 03:00-05:00. A 04:00 passed: on start the latch is cleared,
    so next evening the lamps (other than the away lamp) stay off."""
    r = rig_at(jcfg, DEC2, "19:00", tmp_path, phone_home=False, ambient={"bar_epp": 0.2})
    r.person("living_room", "19:30", "20:30")
    r.restart("+1 03:00", downtime_s=7200)
    safe_run(r, "+1 18:00")
    ons = [e for e in sets(r, 476, "+1 12:00", "+1 18:00") if e.cmd.value > 0]
    if ons:
        fail("stale presence latch lit lamp 476 the next evening with nobody home", r, 476, "+1 12:00", "+1 18:00")


def test_F23_SOL7d_night_glide_uses_curve_minimum_while_brain_was_down(jcfg, tmp_path):
    """Held 75 from 22:00; brain down 23:31-07:00. The glide factor is the lowest
    curve ratio over the whole span (5/20), so the light is brought down to about
    19 after the restart, not left at 75."""
    r = rig_at(jcfg, DEC2, "21:50", tmp_path, ambient={"bar_epp": 0.2})
    r.person("living_room", "22:00", "+1 09:00")
    r.hand("22:00:30", 331, 75)
    r.restart("23:31", downtime_s=7 * 3600 + 29 * 60)
    safe_run(r, "+1 07:30")
    lvl = r.level(331, r.t("+1 07:30"))
    if lvl > 25:
        fail(f"331 at {lvl:.0f} at 07:30 (expected about 19: g = 5/20)", r, 331, "+1 06:59", "+1 07:30")


# ---------------------------------------------------------------- transitions / priority
def test_F15_SOL5a_presence_with_home_edge_is_a_walk_in(jcfg, tmp_path):
    r = rig_at(jcfg, DEC2, "07:00", tmp_path, phone_home=False, ambient={"bar_epp": 0.2})
    r.phone("17:35", True)
    r.person("living_room", "17:35", "19:00")
    safe_run(r, "17:36")
    v = J.check_s1(r)
    first = [e for e in r.cmds(None, "17:35", "17:35:01", kind="SET") if e.cmd.light_id in LIVING]
    bad = [e for e in first if not e.cmd.priority or e.cmd.fade_ms != 2000]
    if v or not first or bad:
        fail("walk-in swallowed by arrival (expect priority lane, 2 s fade_in): " + "; ".join(v), r, None, "17:35", "17:36")


def test_F16_OPUS10_priority_table_grace_restore_beats_arrival(jcfg, tmp_path):
    """Living Room empties (vacancy fade 20:24); the house went Away meanwhile. At
    20:25 the phone comes home and the person walks back in the same second: grace
    restore (row 1, 1 s, priority) wins over arrival (row 5, 3 s), one command per light."""
    r = rig_at(jcfg, DEC2, "19:00", tmp_path, ambient={"bar_epp": 0.2})
    r.person("living_room", "19:00", "20:04")
    r.phone("20:00", False)
    r.phone("20:25", True)
    r.person("living_room", "20:25", "21:00", s1=False)
    safe_run(r, "20:26")
    at = [e for e in r.cmds(None, "20:25", "20:25:01", kind="SET") if e.cmd.light_id in LIVING]
    per_light = {lid: [e for e in at if e.cmd.light_id == lid] for lid in LIVING}
    bad = [lid for lid, es in per_light.items()
           if len(es) != 1 or es[0].cmd.fade_ms != 1000 or not es[0].cmd.priority]
    if bad:
        fail(f"expected exactly one 1 s priority restore per light, lights {bad} differ", r, None, "20:23", "20:26")


def test_F17_SOL2_sensor_loss_alerts_and_2h_vacancy_fade_is_sent(jcfg, tmp_path):
    r = rig_at(jcfg, DEC2, "17:59", tmp_path, ambient={"laundry_ep1": 1.0})
    r.person("laundry", "18:00", "18:30")
    r.sensor_lost("18:01", "laundry_ep1")
    safe_run(r, "20:10")
    offs = [e for e in sets(r, 568, "20:00", "20:10") if e.cmd.value == 0]
    if not offs or r.level(568, r.t("20:10")) > 0:
        fail("degraded room never timed out to a vacancy fade (2 h after loss)", r, 568, "17:59", "20:10")
    alerts = A.brain_alerts(r.brain)
    if not any("laundry" in a.lower() for a in alerts):
        pytest.fail(f"no alert naming the laundry for its lost sensor; alerts: {alerts}")


def test_F33_OPUS11d_degraded_room_keeps_night_glide(jcfg, tmp_path):
    """Living Room occupied; both EPPs drop off the network at 23:19:50 and are still
    gone when the brain restarts at 23:20. The room is degraded, but drift and the
    night glide keep running for lights that are on: about 5 by 00:15."""
    r = rig_at(jcfg, DEC2, "21:50", tmp_path, ambient={"bar_epp": 0.2})
    r.person("living_room", "22:00", "+1 02:00")
    r.sensor_lost("23:19:50", "tv_epp")
    r.sensor_lost("23:19:50", "bar_epp")
    r.restart("23:20")
    safe_run(r, "+1 00:15")
    lvl = r.level(331, r.t("+1 00:15"))
    if lvl > 7:
        fail(f"331 at {lvl:.0f} at 00:15 (night curve 5): degraded room skipped the glide", r, 331, "23:19")


def test_F18_SOL10_room_with_all_lights_disabled_is_valid(jcfg, tmp_path):
    def disable(d):
        d["rooms"]["laundry"]["lights"] = [{"id": 568, "enabled": False}]
    cfg = A.judge_config(disable)
    r = rig_at(cfg, DEC2, "17:59", tmp_path, ambient={"bar_epp": 0.2})
    r.person("laundry", "18:00", "18:10", s1=False)
    r.person("living_room", "18:05", "19:00")
    safe_run(r, "18:06")
    v = J.check_s1(r)
    if v or r.cmds(568):
        fail("; ".join(v) or "disabled light commanded", r)


# ---------------------------------------------------------------- stepped fades
def _low_bedroom(d):
    d["profiles"]["bedroom"]["curve"] = [["sunset-60", 40], ["21:00", 25], ["22:30", 3]]


def test_F21a_SOL7b_stepped_end_fade_ends_on_time_not_early(jcfg, tmp_path):
    """Upstairs at 3 when its hours end at 22:30; end_fade 5 min: 0 at 22:35, not 22:33."""
    cfg = A.judge_config(_low_bedroom)
    r = rig_at(cfg, DEC2, "21:00", tmp_path)
    safe_run(r, "22:36")
    early = r.level(337, r.t("22:34:30"))
    if early <= 0.01 or r.level(337, r.t("22:35:01")) > 0:
        fail(f"337 at {early:.2f} at 22:34:30; the fade must end exactly at 22:35", r, 337, "22:29", "22:36")


def test_F21b_wake_reaches_15_at_0645_not_0644(jcfg, tmp_path):
    r = rig_at(jcfg, DEC2, "06:00", tmp_path)
    safe_run(r, "06:46")
    a, b = r.level(337, r.t("06:44:30")), r.level(337, r.t("06:45:00"))
    if a >= 14.99 or b < 14.99:
        fail(f"wake level {a:.2f} at 06:44:30 and {b:.2f} at 06:45:00 (15 must land on 06:45)", r, 337, "06:40", "06:46")


def test_F22_SOL7c_fade_steps_start_from_last_command_not_report(jcfg, tmp_path):
    """Dimmer 331 reports one point under what it was sent (inside the 1-point Lutron
    tolerance, so still 'ours'). Each step must start from the brain's previous
    target, not from the report: during the night glide below level 14 every step
    is then 1 point of what the light really shows (S3)."""
    r = rig_at(jcfg, DEC2, "21:50", tmp_path, ambient={"bar_epp": 0.2})
    r.person("living_room", "22:00", "+1 02:00")
    r.act.report_bias[331] = -1
    safe_run(r, "+1 00:30")
    v = [x for x in J.check_s3(r) if " 331=" in x]
    if v:
        fail("; ".join(v[:3]), r, 331, "23:29", "+1 00:30")


# ---------------------------------------------------------------- colour
def test_F25a_SOL8a_colour_drift_obeys_do_not_send_blind(jcfg, tmp_path):
    """Lamp 478 stops reporting at 16:05 (its last SET unconfirmed, then not
    responding). Colour commands follow do-not-send-blind: no CCT after 16:06."""
    r = rig_at(jcfg, DEC2, "15:00", tmp_path)
    r.call("16:05", lambda: r.act.drop_reports(478, 10 ** 6))
    safe_run(r, "17:00")
    ccts = r.cmds(478, "16:06", "17:00", kind="CCT")
    if ccts:
        fail(f"{len(ccts)} colour command(s) sent blind to a lamp that does not report", r, 478, "16:00", "17:00")


def test_F25b_SOL8b_dropped_cct_is_retried_once(jcfg, tmp_path):
    r = rig_at(jcfg, DEC2, "15:00", tmp_path)
    r.call("16:20", lambda: r.act.drop_reports(478, 1))
    safe_run(r, "17:00")
    ccts = [e for e in r.cmds(478, "16:20", "17:00", kind="CCT")]
    if not ccts:
        pytest.skip("no colour drift after 16:20 in this run (scenario did not exercise CCT)")
    first = ccts[0]
    retry = [e for e in ccts[1:] if e.cmd.value == first.cmd.value
             and timedelta(seconds=4.5) <= e.time - first.time <= timedelta(seconds=7)]
    if not retry:
        fail("unconfirmed CCT was never re-sent", r, 478, first.time - timedelta(seconds=1), first.time + timedelta(seconds=40))


def test_SOL8d_SQ5_no_colour_command_before_lamp_range_known(jcfg, tmp_path):
    """No R line ever arrives: the brain must send no colour command at all."""
    r = rig_at(jcfg, DEC2, "15:00", tmp_path, send_ranges=False)
    safe_run(r, "18:00")
    ccts = r.cmds(None, "15:00", "18:00", kind="CCT")
    if ccts:
        fail(f"{len(ccts)} colour command(s) sent to lamps whose range is unknown", r, ccts[0].cmd.light_id)


def test_SOL8e_SQ5_colour_clamped_to_reported_range(jcfg, tmp_path):
    """Lamps report 2700-6500 K in their R lines. Every CCT must lie inside it."""
    from judge_actuator import FakeActuator  # noqa: F401
    r = rig_at(jcfg, DEC2, "15:00", tmp_path)
    for lt in r.act.lights.values():
        if lt.kind == "lifx":
            lt.krange = (2700, 6500)
    # deliver the narrowed R lines (the rig sent the defaults at start)
    r.call("15:00:01", lambda: A.range_events(r.act.range_lines()))
    safe_run(r, "22:00")
    bad = [d for d in r.act.refused if d.result == "RANGE"]
    out = [e for e in r.cmds(None, kind="CCT") if not (2700 <= e.cmd.value <= 6500)]
    if bad or out:
        fail(f"{len(out)} colour command(s) outside the lamp's reported 2700-6500 K", r, (out or bad)[0].light_id
             if not out else out[0].cmd.light_id)


# ---------------------------------------------------------------- assumed rooms / hands
def test_F26_SOL6b_hand_on_outside_hours_keeps_protection_when_adjusted(jcfg, tmp_path):
    r = rig_at(jcfg, DEC2, "14:30", tmp_path)
    r.hand("15:00", 482, 70)
    r.hand("17:00", 482, 60)
    safe_run(r, "+1 00:30")
    c = r.cmds(482, "15:00", "+1 00:30")
    if c or r.level(482, r.t("+1 00:30")) != 60:
        fail("lamp turned on by hand outside hours was adopted after a later adjustment", r, 482, "15:00")


def test_OPUS_SG1_hand_during_end_fade_is_not_held_all_night(jcfg, tmp_path):
    """Lamp 478 dimmed by hand during its 23:30-00:00 end fade. Spec 6: that is an
    ordinary hand override (ends at hours end), not a hand-on outside hours, so
    the lamp does not stay on all night. (Ambiguity: see JUDGE-REPORT.md.)"""
    r = rig_at(jcfg, DEC2, "15:00", tmp_path)
    r.hand("23:40", 478, 20)
    safe_run(r, "+1 01:00")
    if r.level(478, r.t("+1 01:00")) > 0:
        fail("lamp dimmed during the end fade is still on at 01:00", r, 478, "23:29")


def test_F27_SOL6c_hand_during_wake_fades_at_hold_until_after_away(jcfg, tmp_path):
    r = rig_at(jcfg, DEC2, "06:00", tmp_path)
    r.hand("06:45:30", 337, 60)
    r.phone("07:20", False)
    safe_run(r, "07:50")
    offs = [e for e in sets(r, 337, "07:45", "07:47") if e.cmd.value == 0]
    if not offs or r.level(337, r.t("07:50")) > 0:
        fail("wake hand override not faded off at hold_until 07:45 after Away cut the wake short", r, 337, "07:19", "07:50")


def test_F31_OPUS11b_assumed_room_light_at_0_gets_on_from_off(jcfg, tmp_path):
    """Lamp curve 0 until 18:00, then rising: the first command lifts 476 to its
    min_on (5) over 30 s, not a 1-point drift."""
    def dusk(d):
        d["profiles"]["lamps"]["curve"] = [["sunset-60", 0], ["18:00", 0], ["19:00", 50], ["21:00", 50], ["23:30", 35]]
        d["rooms"]["downstairs_lamps"]["lights"] = [{"id": 480, "enabled": False}, 478, {"id": 476, "min_on": 5}]
    cfg = A.judge_config(dusk)
    r = rig_at(cfg, DEC2, "15:00", tmp_path)
    safe_run(r, "18:10")
    ons = [e for e in sets(r, 476, "18:00", "18:10") if e.cmd.value > 0]
    if not ons or ons[0].cmd.value != 5 or ons[0].cmd.fade_ms != 30000:
        fail("first light-up of 476 is not one step to min_on (5) over 30 s", r, 476, "17:59", "18:10")


def test_F32_OPUS11c_hand_off_in_uncertain_hand_level_room_is_turned_back_on(jcfg, tmp_path):
    r = rig_at(jcfg, DEC2, "22:40", tmp_path, ambient={"laundry_ep1": 1.0})
    r.person("laundry", "22:50", "23:40", still_after=timedelta(minutes=1))
    r.hand("23:15", 568, 0)
    safe_run(r, "23:16")
    if r.level(568, r.t("23:15:10")) < 19:
        fail("light switched off by hand stayed off with a (still) person in the laundry", r, 568, "23:14", "23:16")


def test_F30_SOL9c_dls_owned_room_gets_no_scene_command(jcfg, tmp_path):
    def dls_owned(d):
        d["rooms"]["downstairs_lamps"]["owner"] = "dls"
        d["rooms"]["living_room"]["owner"] = "dls"
    cfg = A.judge_config(dls_owned)
    r = rig_at(cfg, DEC2, "18:00", tmp_path)
    r.scene("18:30", "Downstairs", "Dinner")
    safe_run(r, "18:31")
    c = [e for e in r.cmds(None, "18:30", "18:31") if e.cmd.light_id in (476, 478, 480, *LIVING)]
    if c:
        fail("command sent to a light in a DLS-owned room", r, None, "18:30", "18:31")


def test_OPUS_SG2_room_owner_defaults_to_dls(tmp_path):
    """Spec 10: `owner` defaults to `dls`; the brain sends nothing to such a room."""
    from dls.config import load_config_dict
    cfg = load_config_dict(A.house_dict())
    r = rig_at(cfg, DEC2, "18:59", tmp_path, ambient={"bar_epp": 0.2})
    r.person("living_room", "19:00", "19:30")
    safe_run(r, "19:01")
    if r.cmds():
        fail("brain commanded lights of rooms with no owner key (default must be dls)", r)


def test_F34_OPUS11e_bad_profile_refuses_only_its_rooms():
    def bad(d):
        d["profiles"]["garage"] = {"hand": "full", "curve": [["00:00", 50]], "colour": "blue"}
        d["rooms"]["garage"] = {"profile": "garage", "source": "assumed", "hours": "18:00..22:00",
                                "lights": [999], "owner": "brain"}
    try:
        cfg = A.judge_config(bad)
    except Exception as exc:
        pytest.fail(f"one bad profile rejected the whole config: {type(exc).__name__}: {exc}")
    assert "living_room" in cfg.rooms and "laundry" in cfg.rooms, "good rooms were refused"
    assert "garage" not in cfg.rooms, "room using the faulty profile was not refused"


def test_OPUS11f_save_state_lock_retries_at_next_write(jcfg, tmp_path, monkeypatch):
    """A state file briefly locked (Windows / OneDrive) must not break the brain.
    Amended for spec v7 5 (round-4 adjudication): the core never sleeps or loops
    on the file; a failed write raises no exception, raises an alert naming the
    state file, keeps the state dirty, and the next write moment writes the file
    and clears the alert. (Round 3 asked `save_state` itself to retry over 50 ms;
    v7 moves the retry to the next scheduled write.)"""
    import sys as _sys
    import dls.state as st

    def no_sleep(*_a, **_k):
        raise AssertionError("the decision core slept (spec v7 5)")
    for name, mod in list(_sys.modules.items()):
        if (name == "dls" or name.startswith("dls.")) and hasattr(mod, "sleep"):
            monkeypatch.setattr(mod, "sleep", no_sleep)
    real_replace = os.replace
    locked = {"on": True}

    def flaky(src, dst):
        if locked["on"]:
            raise PermissionError("locked")
        return real_replace(src, dst)
    monkeypatch.setattr(st.os, "replace", flaky)
    path = tmp_path / "s.json"
    brain = A.new_brain(jcfg, path)
    try:
        brain.save()
    except Exception as exc:
        pytest.fail(f"save raised {type(exc).__name__} on a locked state file: {exc}")
    if not any("state" in a.lower() for a in A.brain_alerts(brain)):
        pytest.fail(f"no alert about the failed state-file write (alerts: {A.brain_alerts(brain)})")
    locked["on"] = False
    brain.save()  # the next write moment
    if not path.is_file():
        pytest.fail("state file not written at the next write moment after the lock cleared")
    still = [a for a in A.brain_alerts(brain) if "state" in a.lower()]
    if still:
        pytest.fail(f"state-file alert not cleared after a good write: {still}")


# ---------------------------------------------------------------- v5 rules named by the reviews
def test_OPUS_NV_night_visit_lights_off_3_minutes_after_leaving(jcfg, tmp_path):
    """v5 off_delay_night (living: 3 min): a 2-minute visit at 03:00 is dark again
    by about 03:06 (3 min delay + 30 s fade), not after 20 minutes."""
    r = rig_at(jcfg, DEC3, "02:30", tmp_path, ambient={"bar_epp": 0.2})
    r.person("living_room", "03:00", "03:02", sensors=["tv_epp"])
    safe_run(r, "03:10")
    lit = [lid for lid in LIVING if r.level(lid, r.t("03:06")) > 0]
    if lit:
        fail(f"lights {lit} still on at 03:06 after a 03:00-03:02 visit (notes: {A.ADAPTER_NOTES})", r, 331)


def test_OPUS_SQ4_SOL6d_lifx_single_report_hand_adopted_after_2s(jcfg, tmp_path):
    """A LIFX app change that produces one report only is adopted as a hand after
    2 s: held (nothing sent) until the room's hours end at 23:30, then it is an
    ordinary override that has ended and the lamp fades with the hours end."""
    r = rig_at(jcfg, DEC2, "15:00", tmp_path, lifx_single_report=True)
    r.hand("20:59:30", 478, 65)
    safe_run(r, "+1 00:05")
    c = r.cmds(478, "20:59:31", "23:29:59")
    if c:
        fail("single-report LIFX hand not held: brain kept commanding the lamp", r, 478, "20:59", "23:30")
    if r.level(478, r.t("+1 00:05")) > 0:
        fail("single-report LIFX hand never resolved: lamp still on after the hours end fade", r, 478, "20:59")


def test_IMP_unreadable_light_is_left_alone(jcfg, tmp_path):
    """Spec 9.1: a light reported as '-' gets no drift, hours, wake or colour
    command and is left out of reconcile; the others carry on."""
    r = rig_at(jcfg, DEC2, "18:58", tmp_path, ambient={"bar_epp": 0.2})
    r.act.lights[333].unreadable = True
    r.call("18:59", lambda: [A.snap_event(r.act.snapshot(r.now))])
    r.person("living_room", "19:00", "+1 00:30")
    safe_run(r, "+1 00:10")
    drift = [e for e in r.cmds(333, "19:00:05", "+1 00:10")]
    ok = [e for e in r.cmds(331, "23:30", "+1 00:10")]
    if drift:
        fail("drift/glide sent to an unreadable light", r, 333)
    if not ok:
        fail("other lights stopped gliding next to an unreadable light", r, 331, "23:29")


# ---------------------------------------------------------------- added by the round-2 judge
def test_F24_SOL7e_anchors_pushed_to_same_minute_keep_list_order():
    """Spec 4.1: three anchors written at 23:59 become 23:59, 00:00 and 00:01, and
    at 00:00 the level is the second anchor's (10), not the last one's (5)."""
    from dls.curve import evaluate_curve
    from datetime import time as _t
    curve = [("sunset-60", 50.0), ("23:59", 20.0), ("23:59", 10.0), ("23:59", 5.0)]
    wd, we = _t(6, 45), _t(8, 0)
    got = {
        "23:59": evaluate_curve(curve, DEC2.replace(hour=23, minute=59), wd, we),
        "00:00": evaluate_curve(curve, DEC3.replace(hour=0, minute=0), wd, we),
        "00:01": evaluate_curve(curve, DEC3.replace(hour=0, minute=1), wd, we),
    }
    want = {"23:59": 20.0, "00:00": 10.0, "00:01": 5.0}
    bad = {k: v for k, v in got.items() if abs(v - want[k]) > 0.01}
    assert not bad, f"curve at the pushed anchors {got}, expected {want}"


def test_F25c_F21b_SOL8f_wake_and_scene_fades_come_from_the_table(jcfg, tmp_path):
    """Spec 7 and 8.3: the fade is chosen by the transition table only. Wake: 15
    one-point steps, each a 60 s fade that ENDS on its 2-minute mark (06:17 ...
    06:45). Scene: 2 s for the lights the brain moves."""
    r = rig_at(jcfg, DEC2, "06:00", tmp_path)
    r.scene("18:30", "Downstairs", "Dinner")
    safe_run(r, "18:31")
    wake = [e for e in sets(r, 337, "06:10", "06:46") if e.cmd.value > 0]
    marks = {r.t("06:15") + timedelta(minutes=2 * k) for k in range(1, 16)}
    ends = [e.time + timedelta(milliseconds=e.cmd.fade_ms) for e in wake]
    off_mark = [(e, end) for e, end in zip(wake, ends)
                if e.cmd.fade_ms != 60000 or all(abs((end - m).total_seconds()) > 1 for m in marks)]
    if len(wake) != 15 or off_mark:
        fail(f"{len(wake)} wake steps; {len(off_mark)} not a 60 s fade ending on a 2-minute mark "
             f"(first: {off_mark[0][0].time:%H:%M:%S} ends {off_mark[0][1]:%H:%M:%S})" if off_mark
             else f"{len(wake)} wake steps, expected 15", r, 337, "06:10", "06:47")
    scene = [e for e in r.cmds(None, "18:30", "18:30:01", kind="SET") if e.cmd.light_id in (476, 478)]
    if not scene or any(e.cmd.fade_ms != 2000 for e in scene):
        fail("scene commands not 2 s", r, None, "18:30", "18:31")


def test_SOL8c_lost_colour_preface_is_retried(tmp_path):
    """A colour lamp turned on from 0 gets its CCT (1 s) right before its SET. The
    CCT is lost on the way to the device (no effect, no report); the SET's report
    still shows the old kelvin. Spec 7: colour commands follow the same confirm
    rule, so the same CCT is sent once more about 5 s later."""
    def noon(d):
        d["rooms"]["downstairs_lamps"]["hours"] = "12:00..23:30"
    cfg = A.judge_config(noon)
    r = rig_at(cfg, DEC2, "11:50", tmp_path)
    r.call("11:50:01", lambda: r.act.ignore_commands(478, "CCT", 1))
    safe_run(r, "12:02")
    ccts = r.cmds(478, "12:00", "12:02", kind="CCT")
    if not ccts:
        fail("no colour command at all when 478 came on at 12:00", r, 478, "11:59", "12:02")
    first = ccts[0]
    retry = [e for e in ccts[1:] if e.cmd.value == first.cmd.value
             and timedelta(seconds=4.5) <= e.time - first.time <= timedelta(seconds=7)]
    if not retry:
        fail(f"lost colour preface {first.cmd.value} K at {first.time:%H:%M:%S} never re-sent "
             f"(lamp still at {r.act.lights[478].kelvin} K)", r, 478, "11:59", "12:02")


def test_OPUS_SG3_reconcile_counts_robot_as_occupied(jcfg, tmp_path):
    """Spec 9.3: `robot` counts as occupied. Robot lit the laundry (35) at 10:00; the
    brain is down 10:05:00-10:05:10 and a hand sets 568 to 50 meanwhile. That is a
    new override: nothing is sent to 568 while the robot is still there (10:20)."""
    r = rig_at(jcfg, DEC2, "09:55", tmp_path, ambient={"laundry_ep1": 1.0})
    r.robot("10:00", "laundry", True)
    r.robot("10:20", "laundry", False)
    r.restart("10:05", downtime_s=10)
    r.hand("10:05:05", 568, 50)
    safe_run(r, "10:20")
    c = r.cmds(568, "10:05:10", "10:20")
    if c or r.level(568, r.t("10:19:59")) != 50:
        fail("light moved by hand in a robot-occupied room was faded at reconcile", r, 568, "10:04", "10:20")
