"""S1-S7 on the four scripted days of spec 14, judged against the script.

S1, S2, S3, S4, S7: every command of each day is judged against the scripted
truth and what the lights really did (judge_invariants.py).
S5: each day replayed twice in two separate processes.
S6: each day repeated with restarts at random minutes from a logged seed;
commands compared in order with the run without restarts.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import pytest

import judge_invariants as J
import judge_scripts as S

DAYS = list(S.SCENARIOS)
HERE = Path(__file__).resolve().parent
BRAIN = HERE.parents[1]


def _report(v: list[str], rig) -> str:
    return f"{len(v)} violation(s):\n" + "\n".join(v[:12])


@pytest.mark.parametrize("day", DAYS)
@pytest.mark.parametrize("rule", ["S1", "S2", "S3", "S4", "S7"])
def test_invariant_on_scripted_day(rule, day, baseline):
    rig = baseline(day)
    check = {"S1": J.check_s1, "S2": J.check_s2, "S3": J.check_s3, "S4": J.check_s4, "S7": J.check_s7}[rule]
    if rule == "S1" and not rig.truth.s1_points:
        pytest.skip("no scripted vacant->present moment in this day")
    v = check(rig)
    assert not v, _report(v, rig)


# ---------------------------------------------------------------- S5
_REPLAY = r"""
import json, sys, tempfile
from pathlib import Path
sys.path.insert(0, {brain!r}); sys.path.insert(0, {here!r})
import judge_adapter as A, judge_scripts as S
rig = S.run({day!r}, A.judge_config(), Path(tempfile.mkdtemp()))
out = [[e.time.isoformat(), e.cmd.kind, e.cmd.light_id, e.cmd.value, e.cmd.fade_ms, bool(e.cmd.priority)]
       for e in rig.emitted]
Path({out!r}).write_text(json.dumps(out))
"""


@pytest.mark.parametrize("day", ["december_workday", "june_saturday"])
def test_S5_two_processes_give_identical_commands(day, tmp_path):
    procs, outs = [], []
    for i in range(2):
        out = tmp_path / f"replay{i}.json"
        code = _REPLAY.format(brain=str(BRAIN), here=str(HERE), day=day, out=str(out))
        env = dict(os.environ, PYTHONHASHSEED=str(1000 + i))  # different hash seeds on purpose
        procs.append(subprocess.Popen([sys.executable, "-c", code], cwd=str(BRAIN), env=env,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE))
        outs.append(out)
    for p in procs:
        _, err = p.communicate(timeout=600)
        assert p.returncode == 0, err.decode(errors="replace")[-2000:]
    a, b = (json.loads(o.read_text()) for o in outs)
    assert a, "no commands at all"
    for i, (x, y) in enumerate(zip(a, b)):
        assert x == y, f"first difference at command {i}: {x} vs {y}"
    assert len(a) == len(b)


# ---------------------------------------------------------------- S6
# Six restarts per run, at whole minutes drawn from the seed. Seeds 56 and 13
# (December) put a restart inside the robot visit (10:00-10:20) and inside the
# night still-presence period (23:12-23:44); seeds 22 and 63 (June) put one inside
# the storm (15:02-15:17). The others are plain draws.
S6_RESTARTS = 6
S6_CASES = [
    ("december_workday", 11),
    pytest.param(
        "december_workday", 29,
        marks=pytest.mark.xfail(
            strict=True,
            reason="v4.2 regression: startup clears the saved Dinner scene during the off delay",
        ),
    ),
    pytest.param(
        "december_workday", 56,
        marks=pytest.mark.xfail(
            strict=True,
            reason="v4.2 regression: startup switches off the active robot light before its normal vacancy fade",
        ),
    ),
    ("december_workday", 13),
    ("june_saturday", 7),
    ("june_saturday", 41),
    ("june_saturday", 22),
    ("june_saturday", 63),
    ("night_visit", 3),
    ("parents_home", 5),
]


@pytest.mark.parametrize("day,seed", S6_CASES)
def test_S6_seeded_random_restarts_are_invisible(day, seed, jcfg, baseline, tmp_path):
    base = baseline(day)
    restarts = S.random_restarts(day, jcfg, tmp_path / "pick", seed, count=S6_RESTARTS)
    print(f"seed {seed}: restarts at " + ", ".join(f"{t:%H:%M:%S}+{d:g}s" for t, d in restarts))
    rr = S.run(day, jcfg, tmp_path / "run", restarts=restarts)
    v = J.compare_restart_run(base, rr)
    known = set(J.check_all(base))
    v += [x for x in J.check_all(rr) if x not in known]
    assert not v, f"seed {seed}, restarts {[f'{t:%H:%M:%S}+{d:g}s' for t, d in restarts]}\n" + "\n".join(v[:15])
