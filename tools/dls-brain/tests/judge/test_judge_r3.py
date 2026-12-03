"""Round-3 judge tests: spec v6 items (docs/dls2-brief.md version 6).

One test per item of the round-3 brief. Each was run against HEAD 85715c4
(round-2 brain) and fails there for the behavioural reason given in
JUDGE-R3-REPORT.md. As in round 2, every assertion is about what the brain
emitted, what reached the fake actuator, what the lights really did, or what
the brain wrote to disk; brain state is never read. New interfaces are listed
in INTERFACE.md (section "Round 3").

Run one item:  .venv\\Scripts\\python.exe -m pytest tests/judge -k R3_05
"""

from __future__ import annotations

from datetime import datetime, timedelta
import os

import pytest

import judge_adapter as A
import judge_invariants as J
from judge_harness import Rig
from dls.curve import HOME_TZ

DEC2 = datetime(2026, 12, 2, tzinfo=HOME_TZ)   # Wednesday, workday; Dec 3 is a workday too
JUN20 = datetime(2026, 6, 20, tzinfo=HOME_TZ)  # Saturday
LIVING = [331, 333, 335]
ALL_ON = {"occupancy": True, "pir": True, "track": True}


@pytest.fixture(scope="module")
def cfg6():
    """House config as spec v6 section 10 writes it, every room owner: brain."""
    return A.judge_config_v6()


def rig_at(cfg, day: datetime, hhmm: str, tmp, **kw) -> Rig:
    hh, mm = map(int, hhmm.split(":"))
    return Rig(cfg, day.replace(hour=hh, minute=mm), tmp, **kw)


def fail(msg: str, rig: Rig, light=None, start=None, end=None) -> None:
    pytest.fail(msg + "\n--- commands ---\n" + rig.describe(light, start, end))


def sets(rig: Rig, light: int, start=None, end=None):
    return rig.cmds(light, start, end, kind="SET")


def safe_run(rig: Rig, until: str) -> None:
    try:
        rig.run_until(until)
    except Exception as exc:  # a crash is a behaviour failure of the brain
        pytest.fail(f"brain raised {type(exc).__name__}: {exc} at {rig.now:%H:%M:%S}")


def _fmt(em) -> str:
    c = em.cmd
    return f"{em.time:%H:%M:%S.%f}"[:-3] + f" {c.kind} {c.light_id}={c.value} {c.fade_ms}ms {c.transition}"


# ------------------------------------------------------------- R3-01 shadow
def test_R3_01_shadow_mode_computes_dls_rooms_sends_nothing_saves_nothing(tmp_path):
    """Spec v6 13 step 5 / 9.6: with `shadow: true` and every room owned by DLS
    (no `owner` key), the brain watches and computes every room, sends no SET or
    CCT, keeps overrides in memory (a hand on 478 stops its would-be commands)
    and never writes the state file, not even at a restart."""
    def all_dls(d):
        for room in d["rooms"].values():
            room.pop("owner", None)
    cfg = A.judge_config_v6(all_dls, top={"shadow": True})
    r = rig_at(cfg, DEC2, "18:50", tmp_path)
    r.person("living_room", "19:00", "21:40", s1=False)
    r.hand("19:10", 478, 80)
    safe_run(r, "21:30")
    problems: list[str] = []
    if r.emitted:
        problems.append(f"{len(r.emitted)} commands emitted in shadow mode, first: {_fmt(r.emitted[0])}")
    log = A.shadow_log(r.brain)
    walk = {lid for (t, lid, kind, val, _tr) in log
            if kind == "SET" and val > 0 and t is not None and r.t("19:00") <= t <= r.t("19:00:01")}
    missing = sorted(set(LIVING) - walk)
    if missing:
        problems.append(f"no would-be walk-in for {missing} at 19:00 (shadow log: {len(log)} entries)")
    after_hand = [e for e in log if e[1] == 478 and e[0] is not None and e[0] >= r.t("19:10:03")]
    if after_hand:
        problems.append(f"would-be command to 478 after the hand at 19:10 (override not kept): {after_hand[0]}")
    if r.state_path.exists():
        problems.append("state file written in shadow mode before any restart")
    r.restart("21:31")
    safe_run(r, "21:33")
    if r.state_path.exists():
        problems.append("state file exists after a shadow-mode restart")
    if problems:
        fail("; ".join(problems), r)


# ------------------------------------------------------- R3-02 automation default
def test_R3_02_automation_defaults_off_until_A_on(cfg6, tmp_path):
    """Spec v6 9.4: the brain starts with Automation off and sends nothing until it
    has seen `A on`. Here no `A` line has arrived yet (link not up, or the line not
    yet read) when a person walks into the laundry at 20:05; `A on` comes at 20:10,
    after which the occupied, dark laundry is lit (section 9.4: walk-in)."""
    r = rig_at(cfg6, DEC2, "20:00", tmp_path, automation=None)
    r.person("laundry", "20:05", "20:30", s1=False)
    r.set_automation("20:10", True)
    safe_run(r, "20:11")
    early = r.cmds(start="20:00", end="20:09:59.999")
    if early:
        fail(f"{len(early)} commands before any `A on` line, first: {_fmt(early[0])}", r, None, "20:00", "20:11")
    lit = [e for e in sets(r, 568, "20:10", "20:10:35") if e.cmd.value > 0]
    if not lit:
        fail("after `A on` at 20:10 the occupied dark laundry got no light within 35 s", r, 568, "20:00", "20:11")


# ------------------------------------------------------- R3-03 automation off
def test_R3_03_no_set_or_cct_while_automation_off(cfg6, tmp_path):
    """Spec v6 9.4: while Automation is off the brain emits no SET and no CCT, on
    any path (walk-in, scene, drift, colour, reconcile, retry), and that includes a
    brain that restarts while the switch is off: it starts off and the link's `A off`
    (20 s later, actuator slow to accept) keeps it off. The fake actuator also
    refuses SET/CCT while off (its own half of the rule)."""
    r = rig_at(cfg6, DEC2, "19:00", tmp_path)
    r.set_automation("19:05", False)
    r.person("living_room", "19:10", "19:20", s1=False)
    r.scene("19:15", "Downstairs", "Dinner")
    r.hand("19:18", 476, 30)
    r.restart("19:30", link_delay_s=20)
    r.person("laundry", "19:30:05", "19:31", s1=False)
    safe_run(r, "19:45")
    bad = r.cmds(start="19:05", end="19:45")
    if bad:
        when = sorted({f"{e.time:%H:%M:%S}" for e in bad})
        fail(f"{len(bad)} SET/CCT emitted while Automation was off (at {', '.join(when[:6])}), "
             f"first: {_fmt(bad[0])}", r, None, "19:04", "19:45")


# ------------------------------------------------------- R3-04 save rate
def test_R3_04_state_saved_at_most_once_a_minute_with_lux_sampling(cfg6, tmp_path):
    """Spec v6 5: lux samples are not a state change, and the state file is written
    at most once a minute. One scripted June hour, person present, lux sampled every
    10 s and stepping between 6 and 10 lux every 7 minutes (so the lights drift):
    count the writes of the state file between 12:05 and 13:05."""
    r = rig_at(cfg6, JUN20, "12:00", tmp_path, lux_mode="periodic10", ambient={"bar_epp": 8.0})
    r.person("living_room", "12:00", "13:30", s1=False)
    for i, m in enumerate(range(5, 65, 7)):
        hh, mm = 12 + m // 60, m % 60
        r.lux(f"{hh:02d}:{mm:02d}", "bar_epp", 6.0 if i % 2 == 0 else 10.0)
    writes: list[datetime] = []
    last: dict[str, int | None] = {"m": None, "armed": 0}

    def probe() -> None:
        try:
            m = os.stat(r.state_path).st_mtime_ns
        except FileNotFoundError:
            m = None
        if last["armed"] and m is not None and m != last["m"]:
            writes.append(r.now)
        last["m"] = m
        last["armed"] = 1
    t0 = r.t("12:05")
    for s in range(0, 3601):
        r.call(t0 + timedelta(seconds=s), probe)
    safe_run(r, "13:05:01")
    gaps = [(b - a).total_seconds() for a, b in zip(writes, writes[1:])]
    short = [g for g in gaps if g < 59]
    if len(writes) > 61 or short:
        pytest.fail(f"{len(writes)} state-file writes in one hour; {len(short)} gaps under a minute "
                    f"(smallest {min(gaps) if gaps else 0:.0f} s); first writes at "
                    + ", ".join(f"{w:%H:%M:%S}" for w in writes[:8]))


# ------------------------------------------------------- R3-05 hand in end fade
def test_R3_05_hand_during_end_fade_per_room_option(cfg6, tmp_path):
    """Spec v6 6 (`end_fade_raise`). One evening, three hands during hours-end fades:
    - Upstairs 337 (bedroom, `stay`): raised to 25 at 22:32 during the 22:30-22:35
      end fade. Above the fade line: stays at 25 until turned off by hand, no
      command at all (checked to 01:20).
    - Guest bedroom 482: lowered to 5 at 22:45 during its 22:30-23:00 end fade.
      Below the fade line: the fade continues from 5 and ends at 23:00, not later,
      never raised.
    - Downstairs lamp 476 (shared, `1h`): raised to 60 at 23:40 during the
      23:30-00:00 end fade. Held 1 h (no command until 00:40), then faded off over
      `end_fade` (30 min): first fade step 00:40-00:41:30, off by 01:12."""
    r = rig_at(cfg6, DEC2, "21:40", tmp_path)
    r.hand("22:32", 337, 25)
    r.hand("22:45", 482, 5)
    r.hand("23:40", 476, 60)
    safe_run(r, "+1 01:20")
    problems: list[str] = []
    c337 = r.cmds(337, "22:32", "+1 01:20")
    if c337 or r.level(337, "+1 01:20") != 25:
        problems.append(f"337 raised during its end fade: {len(c337)} commands after the hand, "
                        f"level {r.level(337, '+1 01:20'):.0f} at 01:20 (expected no command, 25)")
    up482 = [e for e in sets(r, 482, "22:45", "23:10") if e.cmd.value > 5]
    if up482 or r.level(482, "22:58:30") <= 0 or r.level(482, "23:00:01") > 0:
        problems.append(f"482 lowered below the fade line: raised {len(up482)}x, level "
                        f"{r.level(482, '22:58:30'):.1f} at 22:58:30 and {r.level(482, '23:00:01'):.1f} at 23:00:01 "
                        "(expected the fade to continue from 5 and end at 23:00)")
    held = r.cmds(476, "23:40", "+1 00:39:59")
    fade = [e for e in sets(r, 476, "+1 00:40", "+1 00:41:30") if e.cmd.value < 60]
    if held or not fade or r.level(476, "+1 01:12") > 0:
        problems.append(f"476 raised in a shared room: {len(held)} commands during the 1 h hold "
                        f"(first {_fmt(held[0]) if held else '-'}), fade start {'yes' if fade else 'no'} by 00:41:30, "
                        f"level {r.level(476, '+1 01:12'):.0f} at 01:12")
    if problems:
        fail("; ".join(problems), r, None, "22:29", "+1 01:20")


# ------------------------------------------------------- R3-06 walk-in median
def test_R3_06_walk_in_after_restart_uses_median_lux_not_one_sample(cfg6, tmp_path):
    """Spec v6 4.2: after a restart with an empty lux buffer (down 5.5 min), the
    bright June living room (20 lux, bright = 12) shows one 0.5 lux sample (a
    shadow over the sensor) just before a person walks in. A walk-in may not take
    that one sample as the room's daylight: median of the samples it has (or the
    sun fallback with fewer than 2). The curve is 70 at noon; a walk-in above 35
    means the single dark sample decided."""
    r = rig_at(cfg6, JUN20, "11:30", tmp_path, lux_mode="periodic10", ambient={"bar_epp": 20.0})
    r.restart("12:00", downtime_s=330)
    r.lux("12:05:35", "bar_epp", 0.5)
    r.lux("12:05:50", "bar_epp", 20.0)
    r.person("living_room", "12:05:42", "12:30", s1=False)
    safe_run(r, "12:07")
    bright = [e for lid in LIVING for e in sets(r, lid, "12:05:42", "12:05:45") if e.cmd.value > 35]
    if bright:
        fail(f"walk-in to {bright[0].cmd.value} in a 20 lux room from one 0.5 lux sample: {_fmt(bright[0])}",
             r, None, "12:05:30", "12:07")


# ------------------------------------------------------- R3-07 colour hold
def test_R3_07_hand_colour_change_holds_colour_until_next_morning(cfg6, tmp_path):
    """Spec v6 6 (colour hold): lamp 478's colour is changed to 4000 K in the LIFX
    app at 18:00. DLS keeps the hand's colour (no CCT) until the next wake time
    (Thursday 06:45) but still controls the level (drift 50 to 35 after 21:00, end
    fade). The hold is over by the next evening: the 16:00 light-up sends colour."""
    r = rig_at(cfg6, DEC2, "16:00", tmp_path)
    r.hand_colour("18:00", 478, 4000)
    safe_run(r, "+1 16:30")
    problems: list[str] = []
    ccts = r.cmds(478, "18:00", "+1 06:44", kind="CCT")
    if ccts:
        problems.append(f"{len(ccts)} CCT to 478 during its colour hold, first {_fmt(ccts[0])}")
    lv = sets(r, 478, "21:00", "+1 00:00")
    if not lv:
        problems.append("no level command to 478 after 21:00: the colour hold froze the level too")
    nxt = r.cmds(478, "+1 06:45", "+1 16:30", kind="CCT")
    if not nxt:
        problems.append("no CCT to 478 at the next evening's light-up: colour hold not released by morning")
    if problems:
        fail("; ".join(problems), r, 478, "17:59", "+1 16:30")


# ------------------------------------------------------- R3-08 PIR + presence
def test_R3_08_lights_on_needs_pir_and_presence_to_agree(cfg6, tmp_path):
    """Spec v6 8.1 (on-evidence). Laundry EP1 (PIR + mmWave, no tracking), 20:00,
    outside the sensor night window:
    - PIR alone for 2 s (a cat, or a person seen through the doorway): no light;
    - mmWave presence alone for 2 min (static ghost): no light;
    - PIR at 20:08:00, presence at 20:08:02: light, first command within 300 ms
      of the second signal (S1), not before it.
    Living room bar EPP, 19:59: PIR alone for 3 s (a cat; EPP tracking does not
    see cats): no light."""
    r = rig_at(cfg6, DEC2, "19:58", tmp_path)
    r.sensor("19:59:00", "bar_epp", pir=True)
    r.sensor("19:59:03", "bar_epp", pir=False)
    r.sensor("20:00:00", "laundry_ep1", pir=True)
    r.sensor("20:00:02", "laundry_ep1", pir=False)
    r.sensor("20:03:00", "laundry_ep1", occupancy=True)
    r.sensor("20:05:00", "laundry_ep1", occupancy=False)
    r.sensor("20:08:00", "laundry_ep1", pir=True)
    r.sensor("20:08:02", "laundry_ep1", occupancy=True)
    r.sensor("20:10:00", "laundry_ep1", pir=False, occupancy=False)
    safe_run(r, "20:09")
    problems: list[str] = []
    liv = [e for lid in LIVING for e in sets(r, lid, "19:58", "20:09") if e.cmd.value > 0]
    if liv:
        problems.append(f"living room lit on EPP PIR alone: {_fmt(liv[0])}")
    early = [e for e in sets(r, 568, "20:00", "20:08:01.999") if e.cmd.value > 0]
    if early:
        problems.append(f"laundry lit on one signal alone: {_fmt(early[0])}")
    on = [e for e in sets(r, 568, "20:08:02", "20:09") if e.cmd.value > 0]
    if not on or on[0].time > r.t("20:08:02.3"):
        problems.append("PIR then presence 2 s later: no light within 300 ms of the second signal"
                        + (f" (first {_fmt(on[0])})" if on else ""))
    if problems:
        fail("; ".join(problems), r, None, "19:58", "20:09")


# ------------------------------------------------------- R3-09 first start
def test_R3_09_first_start_rulings(cfg6, tmp_path):
    """Spec v6 9.3 (first start, no state file), ruling 9.
    A. 23:40, living room occupied (tracked person until 00:40), 331/333/335 on at
       40: each is a hand override at 40. Nothing raises it; it joins the night
       glide (baseline 23:40, curve 15 there, 5 at midnight: about 13) and is at
       most 20 by 00:35; the room empties at 00:40 and is off by 00:50.
    B. 23:40, laundry vacant, 568 on at 50: vacancy fade once the sensors are
       re-read (at start): off by 23:41:30.
    C. 19:00, laundry vacant, 568 off: ours at 0, so a walk-in at 19:05 lights it (S1)."""
    sens = {"tv_epp": dict(ALL_ON), "bar_epp": dict(ALL_ON)}
    r = rig_at(cfg6, DEC2, "23:40", tmp_path / "ab",
               initial_levels={331: 40, 333: 40, 335: 40, 568: 50}, initial_sensors=sens)
    r.person("living_room", "23:40", "+1 00:40", s1=False)
    safe_run(r, "+1 00:50")
    problems: list[str] = []
    for lid in LIVING:
        up = [e for e in sets(r, lid, "23:40", "+1 00:40") if e.cmd.value > 40]
        if up:
            problems.append(f"A: {lid} raised above its first-start level: {_fmt(up[0])}")
        if r.level(lid, "+1 00:35") > 20:
            problems.append(f"A: {lid} at {r.level(lid, '+1 00:35'):.0f} at 00:35 (night glide from 40 expected about 13)")
        if r.level(lid, "+1 00:50") > 0:
            problems.append(f"A: {lid} still {r.level(lid, '+1 00:50'):.0f} at 00:50, 10 min after the room emptied")
    if r.level(568, "23:41:30") > 0:
        problems.append(f"B: laundry 568 still {r.level(568, '23:41:30'):.0f} at 23:41:30 in a vacant, re-read room")
    r2 = rig_at(cfg6, DEC2, "19:00", tmp_path / "c")
    r2.person("laundry", "19:05", "19:20")
    safe_run(r2, "19:06")
    v = J.check_s1(r2)
    if v:
        problems.append("C: " + "; ".join(v))
    if problems:
        fail("; ".join(problems), r, None, "23:40", "+1 00:50")
