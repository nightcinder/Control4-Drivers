"""Spec v8 judge tests: wake light off 15 minutes after the bedroom goes quiet
(docs/dls2-brief.md section 8.3).

Every test checks one observable behaviour through the existing judge harness
only (`judge_adapter`, `judge_harness.Rig`, `judge_invariants`). Assertions read
only what the brain emitted, what reached the fake actuator, and what the lights
really did; brain internals are never inspected.

Each test configures `upstairs` as a `source: sensor` room using the existing
`bedroom_epp` sensor already defined in `config/house.yaml` (no new sensors).

Run this file alone:
    uv run python -m pytest tools/dls-brain/tests/judge/test_judge_v8_wakeoff.py -q
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

import judge_adapter as A
import judge_invariants as J
from judge_harness import Rig
from dls.curve import HOME_TZ

DEC2 = datetime(2026, 12, 2, tzinfo=HOME_TZ)  # Wednesday (listed wake day)
UPSTAIRS_LIGHT = 337


def bedroom_sensor_cfg(
    *,
    off_delay: str = "2m",
    uncertain_off: str | None = None,
):
    """Shipped house.yaml with `upstairs` switched to `source: sensor` using the
    existing `bedroom_epp` sensor (spec 8.2 L780-L781, 8.3 L795-L798)."""
    def mutate(d):
        prof = d["profiles"]["bedroom"]
        prof["off_delay"] = off_delay
        if uncertain_off is not None:
            prof["uncertain_off"] = uncertain_off
        up = d["rooms"]["upstairs"]
        up["source"] = "sensor"
        up["sensors"] = ["bedroom_epp"]
        up.pop("hours", None)
        up.pop("end_fade_raise", None)
    return A.judge_config_house(mutate)


def rig_at(cfg, day: datetime, hhmm: str, tmp, **kw) -> Rig:
    hh, mm = map(int, hhmm.split(":"))
    return Rig(cfg, day.replace(hour=hh, minute=mm), tmp, **kw)


def fail(msg: str, rig: Rig, light=UPSTAIRS_LIGHT, start=None, end=None) -> None:
    pytest.fail(msg + "\n--- commands ---\n" + rig.describe(light, start, end))


def sets(rig: Rig, light: int = UPSTAIRS_LIGHT, start=None, end=None):
    return rig.cmds(light, start, end, kind="SET")


def safe_run(rig: Rig, until: str) -> None:
    try:
        rig.run_until(until)
    except Exception as exc:
        pytest.fail(f"brain raised {type(exc).__name__}: {exc} at {rig.now:%H:%M:%S}")


def _fmt(em) -> str:
    c = em.cmd
    return f"{em.time:%H:%M:%S.%f}"[:-3] + f" {c.kind} {c.light_id}={c.value} {c.fade_ms}ms {c.transition}"


# ------------------------------------------------ V8-01 quiet at wake end
def test_V8_01_quiet_at_wake_end_fades_after_15_minutes_not_during_ramp(tmp_path):
    """Spec v8 8.3 (L795-L810, L822-L826): the 15-minute quiet countdown runs
    only from `wake` (06:45) onward, never during the 06:15-06:45 ramp. When the
    bedroom is already quiet at 06:45, the light reaches 15% at 06:45, holds for
    15 minutes until 07:00, and fades off 07:00-07:05 (not at the old 07:45)."""
    cfg = bedroom_sensor_cfg()
    r = rig_at(cfg, DEC2, "06:00", tmp_path)
    safe_run(r, "07:07")
    v = J.check_s7(r)
    if r.level(UPSTAIRS_LIGHT, "06:45:01") < 14.9:
        v.append(f"337 at {r.level(UPSTAIRS_LIGHT, '06:45:01'):.1f} at 06:45:01 (expected 15 after ramp)")
    if r.level(UPSTAIRS_LIGHT, "06:59:59") < 14.9:
        v.append(f"337 at {r.level(UPSTAIRS_LIGHT, '06:59:59'):.1f} at 06:59:59 (faded before 15-min wait ended)")
    if r.level(UPSTAIRS_LIGHT, "07:05:05") > 0:
        v.append(f"337 still {r.level(UPSTAIRS_LIGHT, '07:05:05'):.1f} at 07:05:05 "
                 "(expected off 15 min + 5 min fade after quiet at 06:45)")
    if v:
        fail("; ".join(v), r, UPSTAIRS_LIGHT, "06:14", "07:07")


# ------------------------------------------------ V8-02 fade shape (5-min stepped)
def test_V8_02_off_fade_reuses_five_minute_stepped_wake_fade(tmp_path):
    """Spec v8 8.3 (L822-L826), 7 (L563-L572), S7 (L122): the quiet-end off
    reuses the existing 5-minute stepped wake fade-out — five 60 s steps of 3
    points from 15% (12, 9, 6, 3, 0), ending on the 07:05 mark, never early."""
    cfg = bedroom_sensor_cfg()
    r = rig_at(cfg, DEC2, "06:00", tmp_path)
    safe_run(r, "07:07")
    v = J.check_s7(r)
    early = [e for e in sets(r, UPSTAIRS_LIGHT, "06:45:01", "06:59:59") if e.cmd.value < 15]
    if early:
        v.append(f"fade started before 07:00: {_fmt(early[0])}")
    fade = [e for e in sets(r, UPSTAIRS_LIGHT, "07:00", "07:06") if e.cmd.value < 15]
    vals = [e.cmd.value for e in fade]
    if vals != [12, 9, 6, 3, 0]:
        v.append(f"expected five 3-point steps [12, 9, 6, 3, 0] during 07:00-07:05, got {vals}")
    bad_fade = [e for e in fade if e.cmd.fade_ms != 60000]
    if bad_fade:
        v.append(f"step fade not 60000 ms: {_fmt(bad_fade[0])}")
    if r.level(UPSTAIRS_LIGHT, "07:04:30") <= 0.01 or r.level(UPSTAIRS_LIGHT, "07:05:01") > 0:
        v.append(f"fade timing wrong: {r.level(UPSTAIRS_LIGHT, '07:04:30'):.2f} at 07:04:30, "
                 f"{r.level(UPSTAIRS_LIGHT, '07:05:01'):.2f} at 07:05:01 (must end at 07:05)")
    if v:
        fail("; ".join(v), r, UPSTAIRS_LIGHT, "06:44", "07:07")


# ------------------------------------------------ V8-03 regression: old fixed end gone
def test_V8_03_regression_old_fixed_end_0745_is_gone(tmp_path):
    """Spec v8 8.3 (L795-L798, L806-L810): regression that the old fixed 07:45
    `hold_until` end is gone. A person stays in the bedroom 06:40-07:38; with
    `off_delay: 2m` the room goes quiet at 07:40 (5 min before 07:45). The wake
    light must NOT fade off at 07:45 — it holds the full 15 min until 07:55 and
    fades off 07:55-08:00."""
    cfg = bedroom_sensor_cfg(off_delay="2m")
    r = rig_at(cfg, DEC2, "06:00", tmp_path)
    r.person("upstairs", "06:40", "07:38", s1=False)
    safe_run(r, "08:02")
    v = J.check_s2(r) + J.check_s7(r)
    if r.level(UPSTAIRS_LIGHT, "07:50:05") <= 0:
        v.append("337 turned off at old fixed hold_until (07:45-07:50) instead of waiting 15 min after 07:40")
    if r.level(UPSTAIRS_LIGHT, "07:54:30") <= 0:
        v.append(f"337 at {r.level(UPSTAIRS_LIGHT, '07:54:30'):.1f} at 07:54:30 (expected still on until 07:55)")
    if r.level(UPSTAIRS_LIGHT, "08:00:05") > 0:
        v.append(f"337 still {r.level(UPSTAIRS_LIGHT, '08:00:05'):.1f} at 08:00:05 (expected off by 08:00)")
    if v:
        fail("; ".join(v), r, UPSTAIRS_LIGHT, "07:37", "08:02")


# ------------------------------------------------ V8-04 clearing is not quiet
def test_V8_04_clearing_is_not_quiet_timer_starts_when_clearing_ends(tmp_path):
    """Spec v8 8.3 (L800-L805, L806-L810), S2 (L117): `clearing` (during
    `off_delay`) is not quiet. With `off_delay: 10m`, a person leaves at 07:00 ->
    `clearing` runs 07:00-07:10 -> room becomes quiet at 07:10 -> 15-min wait
    runs 07:10-07:25 and fades off 07:25-07:30 (not 07:15-07:20)."""
    cfg = bedroom_sensor_cfg(off_delay="10m")
    r = rig_at(cfg, DEC2, "06:00", tmp_path)
    r.person("upstairs", "06:40", "07:00", s1=False)
    safe_run(r, "07:32")
    v = J.check_s2(r) + J.check_s7(r)
    if r.level(UPSTAIRS_LIGHT, "07:21:00") <= 0:
        v.append("337 already off at 07:21: counted `clearing` as quiet instead of starting timer at 07:10")
    if r.level(UPSTAIRS_LIGHT, "07:24:30") <= 0:
        v.append(f"337 at {r.level(UPSTAIRS_LIGHT, '07:24:30'):.1f} at 07:24:30 (expected on until 07:25)")
    if r.level(UPSTAIRS_LIGHT, "07:30:05") > 0:
        v.append(f"337 still {r.level(UPSTAIRS_LIGHT, '07:30:05'):.1f} at 07:30:05 (expected off by 07:30)")
    if v:
        fail("; ".join(v), r, UPSTAIRS_LIGHT, "06:59", "07:32")


# ------------------------------------------------ V8-05 uncertain is not quiet
def test_V8_05_uncertain_is_not_quiet_waits_until_uncertain_off_ends(tmp_path):
    """Spec v8 8.3 (L800-L805, L817-L820), 8.1 (L724-L752): `uncertain` is not
    quiet. With `uncertain_off: 10m`, sensor sees a person at 06:40, motion stops
    at 06:42 while `occupancy` stays latched -> stuck trips at 06:52 (10m night
    stuck) -> `uncertain_off` ends at 07:02 (quiet starts directly, no clearing)
    -> 15-min wait 07:02-07:17, fade 07:17-07:22. Stays dark after on latched
    reading."""
    cfg = bedroom_sensor_cfg(off_delay="2m", uncertain_off="10m")
    r = rig_at(cfg, DEC2, "06:00", tmp_path)
    r.sensor("06:40", "bedroom_epp", occupancy=True, pir=True, track=True)
    r.sensor("06:42", "bedroom_epp", pir=False, track=False)  # static occupancy latched
    safe_run(r, "07:35")
    v = J.check_s7(r)
    if r.level(UPSTAIRS_LIGHT, "07:16:30") <= 0:
        v.append(f"337 already {r.level(UPSTAIRS_LIGHT, '07:16:30'):.1f} at 07:16:30 "
                 "(treated `uncertain` at 06:52 as quiet instead of waiting for uncertain_off at 07:02)")
    if r.level(UPSTAIRS_LIGHT, "07:22:05") > 0:
        v.append(f"337 still {r.level(UPSTAIRS_LIGHT, '07:22:05'):.1f} at 07:22:05 "
                 "(expected off 15 min + 5 min fade after uncertain_off at 07:02)")
    if r.level(UPSTAIRS_LIGHT, "07:34:00") > 0:
        v.append("337 relit by the same latched occupancy reading after wake ended")
    if v:
        fail("; ".join(v), r, UPSTAIRS_LIGHT, "06:40", "07:35")


# ------------------------------------------------ V8-06 room never becoming quiet
def test_V8_06_room_never_becoming_quiet_stays_lit_then_waits_15_min_when_quiet(tmp_path):
    """Spec v8 8.3 (L815-L820), S2 (L117): there is no fixed clock ceiling.
    A person stays in the bedroom continuously 06:40-09:00 (well past old 07:45):
    light never goes off under them, and when they leave at 09:00 (`off_delay:
    2m` -> quiet 09:02) the wake still holds 15 min until 09:17 and fades
    09:17-09:22."""
    cfg = bedroom_sensor_cfg(off_delay="2m")
    r = rig_at(cfg, DEC2, "06:00", tmp_path)
    r.person("upstairs", "06:40", "09:00", s1=False)
    safe_run(r, "09:24")
    v = J.check_s2(r) + J.check_s7(r)
    for t_check in ("07:50", "08:30", "08:59"):
        if r.level(UPSTAIRS_LIGHT, t_check) <= 0:
            v.append(f"337 dark at {t_check} while room never became quiet")
    if r.level(UPSTAIRS_LIGHT, "09:16:30") <= 0:
        v.append(f"337 dark at 09:16:30 (expected 15-min quiet hold 09:02-09:17 after leaving at 09:00)")
    if r.level(UPSTAIRS_LIGHT, "09:22:05") > 0:
        v.append(f"337 still {r.level(UPSTAIRS_LIGHT, '09:22:05'):.1f} at 09:22:05 (expected off by 09:22)")
    if v:
        fail("; ".join(v), r, UPSTAIRS_LIGHT, "07:40", "09:24")


# ------------------------------------------------ V8-07 quiet then people again before 15 min
def test_V8_07_quiet_then_people_again_before_15_min_restarts_timer(tmp_path):
    """Spec v8 8.3 (L811-L814): returning to `people` before 15 min elapses
    cancels the countdown; when quiet again, a fresh 15-min wait begins.
    Person 06:40-07:00 -> quiet 07:02 (would expire 07:17). Returns 07:12-07:14
    -> quiet again 07:16 -> fresh 15-min wait 07:16-07:31, fade 07:31-07:36."""
    cfg = bedroom_sensor_cfg(off_delay="2m")
    r = rig_at(cfg, DEC2, "06:00", tmp_path)
    r.person("upstairs", "06:40", "07:00", s1=False)
    r.person("upstairs", "07:12", "07:14", s1=False)
    safe_run(r, "07:38")
    v = J.check_s2(r) + J.check_s7(r)
    if r.level(UPSTAIRS_LIGHT, "07:23:00") <= 0:
        v.append("337 already off at 07:23: returning at 07:12 did not cancel the first quiet timer")
    if r.level(UPSTAIRS_LIGHT, "07:30:30") <= 0:
        v.append(f"337 at {r.level(UPSTAIRS_LIGHT, '07:30:30'):.1f} at 07:30:30 "
                 "(expected fresh 15-min hold 07:16-07:31)")
    if r.level(UPSTAIRS_LIGHT, "07:36:05") > 0:
        v.append(f"337 still {r.level(UPSTAIRS_LIGHT, '07:36:05'):.1f} at 07:36:05 (expected off by 07:36)")
    if v:
        fail("; ".join(v), r, UPSTAIRS_LIGHT, "07:00", "07:38")


# ------------------------------------------------ V8-08 restart during 15-min wait (S6)
def test_V8_08_restart_during_15_min_wait_resumes_from_saved_time_s6(tmp_path_factory):
    """Spec v8 8.3 (L842-L848), S6 (L121), 9.3 (L1046-L1059): restarts are
    invisible. Person 06:40-07:00 -> quiet at 07:02 -> wait 07:02-07:17, fade
    07:17-07:22. A restart at 07:10 (8 min into the wait, down 5 s) must resume
    from the saved 07:02 quiet start time (off 07:17-07:22, not 07:25-07:30) and
    pass S6 against the no-restart baseline."""
    cfg = bedroom_sensor_cfg(off_delay="2m")

    def run_case(with_restart: bool) -> Rig:
        r = rig_at(cfg, DEC2, "06:00", tmp_path_factory.mktemp("rst" if with_restart else "base"))
        r.person("upstairs", "06:40", "07:00", s1=False)
        if with_restart:
            r.restart("07:10", downtime_s=5)
        safe_run(r, "07:25")
        return r

    base = run_case(False)
    rr = run_case(True)
    v = J.check_s7(rr)
    if base.level(UPSTAIRS_LIGHT, "07:22:05") > 0:
        v.append(f"baseline 337 still {base.level(UPSTAIRS_LIGHT, '07:22:05'):.1f} at 07:22:05 (expected off)")
    if rr.level(UPSTAIRS_LIGHT, "07:16:30") <= 0:
        v.append(f"restart run 337 off early at 07:16:30")
    if rr.level(UPSTAIRS_LIGHT, "07:22:05") > 0:
        v.append(f"restart run 337 still {rr.level(UPSTAIRS_LIGHT, '07:22:05'):.1f} at 07:22:05 "
                 "(restart reset the 15-min timer instead of resuming from saved quiet time)")
    v += J.compare_restart_run(base, rr)
    if v:
        fail("; ".join(v[:8]), rr, UPSTAIRS_LIGHT, "07:00", "07:25")


# ------------------------------------------------ V8-09 restart spanning end of 15-min wait
def test_V8_09_restart_spanning_end_of_15_min_wait_recomputes_fade_after_reread(tmp_path):
    """Spec v8 8.3 (L848-L851), 5 (L372), 7 (L587-L590), 9.3 (L1056), S6 (L121):
    quiet from 06:45 -> fade planned 07:00:00-07:05:00. Brain is down 06:59:30 to
    07:00:30 (sensors re-read at 07:00:31). No command may leave before the
    sensor re-read; after re-read confirms quiet, the fade runs with recomputed
    step(s) and still finishes on the 07:05 planned mark."""
    cfg = bedroom_sensor_cfg(off_delay="2m")
    r = rig_at(cfg, DEC2, "06:00", tmp_path)
    r.restart("06:59:30", downtime_s=60)
    safe_run(r, "07:07")
    v = J.check_s7(r)
    before_reread = r.cmds(UPSTAIRS_LIGHT, "07:00:30", "07:00:30.999")
    if before_reread:
        v.append(f"command sent before sensor re-read after restart: {_fmt(before_reread[0])}")
    if r.level(UPSTAIRS_LIGHT, "07:04:30") <= 0.01:
        v.append(f"337 already dark at 07:04:30 (expected fade to finish on 07:05 mark)")
    if r.level(UPSTAIRS_LIGHT, "07:05:05") > 0:
        v.append(f"337 still {r.level(UPSTAIRS_LIGHT, '07:05:05'):.1f} at 07:05:05 "
                 "(expected fade to finish on planned 07:05 mark after restart)")
    if v:
        fail("; ".join(v), r, UPSTAIRS_LIGHT, "06:59", "07:07")


# ------------------------------------------------ V8-10 Away during 15-min wait
def test_V8_10_away_during_15_min_wait_uses_existing_5_min_early_end_fade(tmp_path):
    """Spec v8 8.3 (L830-L833), 7 (L541), 8.5 (L816): Away during the 15-min
    wait still triggers the existing 5-minute stepped early-end fade. Quiet at
    06:45 (wait would run until 07:00); phone leaves at 06:47 -> Away after 5m
    debounce at 06:52 -> 5-min early-end fade runs 06:52-06:57 (off before 07:00)."""
    cfg = bedroom_sensor_cfg(off_delay="2m")
    r = rig_at(cfg, DEC2, "06:00", tmp_path)
    r.phone("06:47", False)
    safe_run(r, "07:02")
    v = J.check_s7(r)
    if r.level(UPSTAIRS_LIGHT, "06:51:59") < 14.9:
        v.append(f"337 dimmed before Away debounce finished at 06:52: {r.level(UPSTAIRS_LIGHT, '06:51:59'):.1f}")
    if r.level(UPSTAIRS_LIGHT, "06:56:30") <= 0.01:
        v.append("337 went off before the 5-min early-end fade finished (06:52-06:57)")
    if r.level(UPSTAIRS_LIGHT, "06:57:05") > 0:
        v.append(f"337 still {r.level(UPSTAIRS_LIGHT, '06:57:05'):.1f} at 06:57:05 "
                 "(expected Away 5-min early-end fade to complete by 06:57)")
    if v:
        fail("; ".join(v), r, UPSTAIRS_LIGHT, "06:44", "07:02")


# ------------------------------------------------ V8-11 person returns during 5-min fade
def test_V8_11_person_entering_during_quiet_end_fade_cancels_fade_and_ends_wake(tmp_path):
    """Spec v8 8.3 (L826-L829), 7 (L591-L596), S2 (L117): once the 15-min wait
    expires and fade-out begins at 07:00, the day's wake is over. A person
    entering at 07:02:10 cancels the remaining fade steps (light stays on while
    occupied), and when they leave at 07:10 (`off_delay: 2m`) the room fades off
    normally at 07:12 (no second 15-min wake wait)."""
    cfg = bedroom_sensor_cfg(off_delay="2m")
    r = rig_at(cfg, DEC2, "06:00", tmp_path)
    r.person("upstairs", "07:02:10", "07:10", s1=False)
    safe_run(r, "07:15")
    v = J.check_s2(r) + J.check_s7(r)
    fade_started = [e for e in sets(r, UPSTAIRS_LIGHT, "07:00", "07:02:09") if e.cmd.value < 15]
    if not fade_started:
        v.append("quiet-end fade did not start at 07:00 before the person returned at 07:02:10")
    if r.level(UPSTAIRS_LIGHT, "07:09:30") <= 0:
        v.append("337 dark at 07:09:30 while person was in the room")
    if r.level(UPSTAIRS_LIGHT, "07:13:00") > 0:
        v.append(f"337 still {r.level(UPSTAIRS_LIGHT, '07:13:00'):.1f} at 07:13:00 "
                 "(expected normal vacancy fade at 07:12 after wake already ended at 07:00)")
    if v:
        fail("; ".join(v), r, UPSTAIRS_LIGHT, "06:59", "07:15")


# ------------------------------------------------ V8-12 wake does not retrigger same day
def test_V8_12_wake_does_not_retrigger_later_same_day(tmp_path):
    """Spec v8 8.3 (L822-L829): after the wake finishes its quiet-end fade
    (07:00-07:05), it does not start again later that day. A visit 09:00-09:10
    (`off_delay: 2m`) fades off normally by 09:13, without a 15-min wake hold."""
    cfg = bedroom_sensor_cfg(off_delay="2m")
    r = rig_at(cfg, DEC2, "06:00", tmp_path)
    r.person("upstairs", "09:00", "09:10", s1=False)
    safe_run(r, "09:15")
    v = J.check_s2(r) + J.check_s7(r)
    if r.level(UPSTAIRS_LIGHT, "07:05:05") > 0:
        v.append(f"337 still {r.level(UPSTAIRS_LIGHT, '07:05:05'):.1f} at 07:05:05 (morning wake never ended)")
    if r.level(UPSTAIRS_LIGHT, "09:05:00") <= 0:
        v.append("337 not lit during the 09:00-09:10 visit")
    if r.level(UPSTAIRS_LIGHT, "09:13:00") > 0:
        v.append(f"337 still {r.level(UPSTAIRS_LIGHT, '09:13:00'):.1f} at 09:13:00 "
                 "(wake re-triggered instead of normal vacancy fade at 09:12)")
    if v:
        fail("; ".join(v), r, UPSTAIRS_LIGHT, "07:00", "09:15")


# ------------------------------------------------ V8-13 hand override during wake
def test_V8_13_hand_override_during_wake_holds_until_quiet_end_then_fades(tmp_path):
    """Spec v8 8.3 (L838-L841), 6 (L432-L434, L504-L505), S4 (L119): a hand
    sets 337 to 25% at 06:46 while the bedroom is quiet. S4 holds 25% with zero
    commands during the 15-min wait (06:46-07:00); once the quiet wait ends at
    07:00, the override clears and 337 fades off by 07:05:05 (not 07:45)."""
    cfg = bedroom_sensor_cfg(off_delay="2m")
    r = rig_at(cfg, DEC2, "06:00", tmp_path)
    r.hand("06:46", UPSTAIRS_LIGHT, 25)
    safe_run(r, "07:07")
    v = J.check_s7(r)
    held = r.cmds(UPSTAIRS_LIGHT, "06:46:00.001", "06:59:59.999")
    if held:
        v.append(f"S4 violated during 15-min quiet wait: {_fmt(held[0])}")
    if r.level(UPSTAIRS_LIGHT, "06:59:59") != 25:
        v.append(f"337 at {r.level(UPSTAIRS_LIGHT, '06:59:59'):.1f} at 06:59:59 (expected held 25)")
    if r.level(UPSTAIRS_LIGHT, "07:05:05") > 0:
        v.append(f"337 still {r.level(UPSTAIRS_LIGHT, '07:05:05'):.1f} at 07:05:05 "
                 "(expected override cleared and faded off when quiet wait ended at 07:00)")
    if v:
        fail("; ".join(v), r, UPSTAIRS_LIGHT, "06:45", "07:07")
