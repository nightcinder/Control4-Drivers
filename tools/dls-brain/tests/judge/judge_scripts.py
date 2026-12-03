"""The four scripted days of spec 14, rebuilt with ground truth.

Each builder returns a configured `Rig` and the end time; nothing has run yet.
The scripts follow `scenarios/*.yaml` but state what is really true (who is
in which room, when a person is still), and give the lux sensors *ambient*
light only: the fake adds the lights' own output (spec 14, "Lux in the
simulator").
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
import random
from typing import Any, Callable

from dls.curve import HOME_TZ
from judge_harness import Rig


def december_workday(cfg: Any, tmp: Path, **kw: Any) -> tuple[Rig, str]:
    """Wednesday 2026-12-02: wake ramp, Away, robot at 10:00, arrival 17:30,
    Dinner 18:30, 25+ minutes in the kitchen, still in front of the TV 22:50 to
    23:45, then upstairs."""
    r = Rig(cfg, datetime(2026, 12, 2, 0, 0, tzinfo=HOME_TZ), tmp,
            ambient={"bar_epp": 0.5, "laundry_ep1": 1.0}, **kw)
    r.phone("07:30", False)
    r.robot("10:00", "laundry", True)
    r.robot("10:20", "laundry", False)
    r.phone("17:30", True)
    # arrival at 17:30 lights the Living Room before the person is seen at 17:31
    r.person("living_room", "17:31", "18:32", s1=False)
    r.scene("18:30", "Downstairs", "Dinner", moves={331: 60, 333: 60, 335: 60})
    # (added for S1) a short laundry visit while the Living Room is clearing
    r.person("laundry", "18:40", "18:43", s1=True)
    # 18:32 to 19:00 in the unsensed kitchen; the room is still clearing at 19:00
    r.person("living_room", "19:00", "23:45", still_after=timedelta(hours=3, minutes=50), s1=False)
    return r, "+1 01:00"


def june_saturday(cfg: Any, tmp: Path, **kw: Any) -> tuple[Rig, str]:
    """Saturday 2026-06-20: bright afternoon, a 20-minute storm at 15:00, dusk
    after 21:00, guests until 01:00."""
    r = Rig(cfg, datetime(2026, 6, 20, 0, 0, tzinfo=HOME_TZ), tmp,
            ambient={"bar_epp": 1.5, "laundry_ep1": 10.0}, **kw)
    for t, v in [("08:30", 2.0), ("08:50", 4.0), ("09:00", 5.0), ("09:15", 5.5), ("09:35", 6.0),
                 ("10:00", 25.0), ("12:00", 25.2), ("14:00", 24.8), ("15:00", 0.5), ("15:20", 25.0),
                 ("16:00", 25.3), ("17:30", 24.7), ("19:30", 20.0), ("19:50", 16.0), ("20:05", 13.0),
                 ("20:20", 10.0), ("20:40", 5.0), ("21:00", 1.5), ("21:20", 0.3)]:
        r.lux(t, "bar_epp", v)
    r.person("living_room", "09:00", "12:00", s1=True)
    r.person("living_room", "12:03", "14:00", s1=False)
    r.person("living_room", "14:04", "17:30", s1=False)
    r.person("living_room", "17:33", "20:30", s1=False)
    r.person("living_room", "20:34", "+1 01:00", s1=False)
    return r, "+1 02:00"


def night_visit(cfg: Any, tmp: Path, **kw: Any) -> tuple[Rig, str]:
    """Thursday 2026-12-03, a two-minute Living Room visit at 03:00."""
    r = Rig(cfg, datetime(2026, 12, 3, 2, 30, tzinfo=HOME_TZ), tmp,
            ambient={"bar_epp": 0.2, "laundry_ep1": 0.2}, **kw)
    r.person("living_room", "03:00", "03:02", s1=True, sensors=["tv_epp"])
    return r, "04:00"


def parents_home(cfg: Any, tmp: Path, **kw: Any) -> tuple[Rig, str]:
    """Wednesday 2026-12-02: the owner's phone leaves at 16:00; parents in the
    Living Room 17:00-20:00; a guest-room lamp turned on by hand at 19:10."""
    r = Rig(cfg, datetime(2026, 12, 2, 15, 0, tzinfo=HOME_TZ), tmp,
            ambient={"bar_epp": 0.5, "laundry_ep1": 5.0}, **kw)
    r.phone("16:00", False)
    r.person("living_room", "17:00", "20:00", s1=True)
    r.hand("19:10", 482, 70)
    return r, "+0 23:59"


SCENARIOS: dict[str, Callable[..., tuple[Rig, str]]] = {
    "december_workday": december_workday,
    "june_saturday": june_saturday,
    "night_visit": night_visit,
    "parents_home": parents_home,
}


def run(name: str, cfg: Any, tmp: Path, restarts: list[tuple[datetime, float]] | None = None,
        prep: Callable[[Rig], None] | None = None, **kw: Any) -> Rig:
    rig, end = SCENARIOS[name](cfg, tmp, **kw)
    for when, down in restarts or []:
        rig.restart(when, downtime_s=down)
    if prep is not None:
        prep(rig)
    rig.run_until(end)
    return rig


def random_restarts(name: str, cfg: Any, tmp: Path, seed: int, count: int = 3) -> list[tuple[datetime, float]]:
    """Restart moments chosen from a logged seed: whole minutes inside the
    scenario, plus 0-20 s of downtime."""
    rig, end = SCENARIOS[name](cfg, tmp)
    start = rig.start
    stop = rig.t(end)
    minutes = int((stop - start).total_seconds() // 60) - 2
    rng = random.Random(seed)
    picks = sorted(rng.sample(range(1, minutes), count))
    return [(start + timedelta(minutes=m), float(rng.choice([0, 0, 2, 5, 20]))) for m in picks]
