"""Property tests over seeded random event traces (spec 14): S1, S2, S3, S4, S7.

Each seed builds one December evening (17:00 to 01:00) of random but plausible
events: Living Room and Laundry visits, hands on ceilings, the laundry light and
a lamp, and keypad scenes. Every command is judged against the script (who is
really in which room, which light a hand really touched) and against what the
lights really did in the imperfect fake actuator; never against brain state.

The trace is printed with its seed, so a failure is reproducible from the
seed alone. Seeds are fixed.

Reports are delayed here, not dropped: the harness does not model the link
layer's resync (SNAP every 60 s, `<n>` gap detection, spec 9.1), so a randomly
dropped hand report could never be recovered and the judge would blame the
brain for it. Dropped reports are tested where the brain must cope on its own
(confirm and retry: F05, F25b, SOL8c).

An S1 point is scripted only when the room is certainly `vacant` by the day
rules (off delay 20 min, or 60 min after a level hold; Laundry 60 s, or 60 min
after a hand to be safe), so the judge never expects a walk-in into a room
that is still `clearing`.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import random

import pytest

import judge_invariants as J
from judge_harness import Rig
from dls.curve import HOME_TZ

SEEDS = [101, 202, 303, 404]
START = datetime(2026, 12, 2, 16, 50, tzinfo=HOME_TZ)
END = "+1 01:00"


def _fmt(t: datetime) -> str:
    return t.strftime("%H:%M:%S")


def build(cfg, tmp, seed: int) -> tuple[Rig, list[str]]:
    rng = random.Random(seed)
    r = Rig(cfg, START, tmp, seed=seed, ambient={"bar_epp": 0.3, "laundry_ep1": 0.5})
    trace: list[str] = []
    stop = START + timedelta(hours=7, minutes=30)
    # Living Room: visits separated by gaps; each visit can carry hands and a scene
    t = START + timedelta(minutes=rng.randint(10, 40))
    last_out, held = None, False
    while t < stop:
        out = min(t + timedelta(minutes=rng.randint(4, 70)), stop)
        need = timedelta(minutes=61 if held else 21)
        vacated = last_out is None or (t - last_out) > need
        if vacated:
            held = False
        r.person("living_room", t, out, s1=vacated)
        trace.append(f"living {_fmt(t)}-{_fmt(out)}")
        for _ in range(rng.randint(0, 2)):
            if (out - t) < timedelta(minutes=3):
                break
            th = t + timedelta(seconds=rng.randint(60, int((out - t).total_seconds()) - 60))
            lid = rng.choice([331, 333, 335])
            lvl = rng.choice([0, 15, 30, 60, 85])
            r.hand(th, lid, lvl)
            held = held or lvl > 0
            trace.append(f"hand {lid}={lvl} {_fmt(th)}")
        if rng.random() < 0.3 and (out - t) > timedelta(minutes=5):
            ts = t + timedelta(minutes=2)
            name = rng.choice(["Dinner", "Evening", "Max"])
            lv = {"Dinner": 60, "Evening": 40, "Max": 100}[name]
            r.scene(ts, "Downstairs", name, moves={331: lv, 333: lv, 335: lv},
                    moves_offset_s=rng.choice([-2.0, 1.0, 3.0]))
            held = True
            trace.append(f"scene {name} {_fmt(ts)}")
        last_out = out
        t = out + timedelta(minutes=rng.randint(2, 50))
    # Laundry: short visits, sometimes a hand on 568
    t = START + timedelta(minutes=rng.randint(5, 30))
    last_out, touched = None, False
    while t < stop:
        out = t + timedelta(seconds=rng.randint(40, 600))
        need = timedelta(minutes=61 if touched else 3)
        vacated = last_out is None or (t - last_out) > need
        if vacated:
            touched = False
        r.person("laundry", t, out, s1=vacated)
        trace.append(f"laundry {_fmt(t)}-{_fmt(out)}")
        if rng.random() < 0.4 and (out - t) > timedelta(seconds=90):
            th = t + timedelta(seconds=30)
            lvl = rng.choice([0, 40, 100])
            r.hand(th, 568, lvl)
            touched = True
            trace.append(f"hand 568={lvl} {_fmt(th)}")
        last_out = out
        t = out + timedelta(minutes=rng.randint(4, 90))
    # A lamp adjusted by hand in its hours, sometimes twice
    for _ in range(rng.randint(0, 2)):
        th = START + timedelta(minutes=rng.randint(30, 360))
        lvl = rng.choice([20, 45, 80])
        r.hand(th, 478, lvl)
        trace.append(f"hand 478={lvl} {_fmt(th)}")
    # imperfect link: late reports
    r.act.delay_reports(333, timedelta(milliseconds=rng.choice([0, 400, 1500])))
    r.act.delay_reports(568, timedelta(milliseconds=rng.choice([0, 300, 900])))
    trace.append(f"report delay 333 {r.act.delay[333].total_seconds()} s, "
                 f"568 {r.act.delay[568].total_seconds()} s")
    return r, trace


@pytest.mark.parametrize("seed", SEEDS)
def test_PROP_random_evening_S1_S2_S3_S4_S7(seed, jcfg, tmp_path):
    r, trace = build(jcfg, tmp_path, seed)
    r.run_until(END)
    v = J.check_all(r, "1234 7")
    assert not v, (f"seed {seed}: {len(v)} violation(s)\n" + "\n".join(v[:15])
                   + "\n--- trace ---\n" + "\n".join(sorted(trace)))
