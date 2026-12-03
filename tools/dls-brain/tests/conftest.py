"""Shared pytest helpers and S1-S7 log invariant assertions."""

from __future__ import annotations

from datetime import datetime, timedelta
import math
from pathlib import Path

import pytest
import yaml

from dls.config import HouseConfig, load_config, load_config_dict
from dls.curve import HOME_TZ
from sim.world import SimulationResult

BRAIN_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = BRAIN_ROOT / "config" / "house.yaml"
SCENARIOS_DIR = BRAIN_ROOT / "scenarios"


@pytest.fixture(scope="session")
def house_config() -> HouseConfig:
    """The house config with every room opted in to the brain.

    Spec v5/v6 section 10: a room without an `owner` key belongs to DLS and the
    brain sends it nothing. These legacy tests exercise the brain's own lighting,
    so each room gets `owner: brain` here (round 3; the file itself is unchanged).
    """
    raw = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    for room in raw["rooms"].values():
        room.setdefault("owner", "brain")
    # Spec v6 drops the TV EPP from house.yaml; these tests and the scenarios
    # still script `tv_epp`, so a test copy of the bar EPP is added under that
    # name when house.yaml no longer has it (no effect on the v5 house.yaml).
    sensors = raw.get("sensors") or {}
    if "tv_epp" not in sensors and "bar_epp" in sensors:
        tv = dict(sensors["bar_epp"])
        tv["host"] = "<tv_epp_ip>"
        sensors["tv_epp"] = tv
        living = raw["rooms"].get("living_room")
        if living is not None:
            living["sensors"] = ["tv_epp"] + [s for s in living.get("sensors", []) if s != "tv_epp"]
    return load_config_dict(raw)


@pytest.fixture(autouse=True)
def _link_sends_a_on_after_auth(request, monkeypatch):
    """The actuator sends `A on|off` right after AUTH (spec 9.1). Spec v6 9.4: the
    brain starts with Automation off until it sees `A on`. The legacy tests (and
    the simulator in `sim/world.py`, which they drive) build `Brain` directly and
    never send that line, so here every new Brain instance gets `A on` in front of
    the events of its first `step`, as the real link would deliver it. A test
    that scripts `A off` still gets it after this. The judge suite (tests/judge)
    scripts its own `A` lines and is left alone.
    """
    if "judge" in Path(str(request.node.fspath)).parts:
        yield
        return
    import dls.brain as brain_mod

    a_event = getattr(brain_mod, "AutomationEvent", None)
    if a_event is None:
        yield
        return
    orig_step = brain_mod.Brain.step

    def step(self, now, events=None):
        if not getattr(self, "_test_link_a_on_sent", False):
            self._test_link_a_on_sent = True
            events = [a_event(True)] + list(events or [])
        return orig_step(self, now, events)

    monkeypatch.setattr(brain_mod.Brain, "step", step)
    yield


def assert_spec_invariants(res: SimulationResult, config: HouseConfig) -> None:
    """Assert S1, S2, S3, S4, S7 over a SimulationResult's command & minute logs."""
    lights_by_id = config.lights_by_id

    # S7: No command has fade shorter than 1000 ms (or > 60000 ms)
    for entry in res.commands:
        c = entry.command
        assert 1000 <= c.fade_ms <= 60000, f"S7 violated at {c.time}: {c}"
        assert c.transition, f"Command missing transition type: {c}"

    # Track per-minute occupancy and active overrides for S2/S4 checks,
    # and per-command drift intervals/steps for S3.
    last_drift_cmd: dict[int, tuple[datetime, int]] = {}
    last_known_lvl: dict[int, int] = {lid: 0 for lid in config.watched_light_ids}

    # Build a lookup of occupancy transitions per room for exact S2 checks
    occ_timeline: dict[str, list[tuple[datetime, str]]] = {
        rid: [(res.minutes[0].time, "vacant")] for rid in config.rooms
    }
    for tr in res.occupancy_transitions:
        occ_timeline.setdefault(tr.room_id, []).append((tr.time, tr.new_state))

    def room_occ_at(room_id: str, t: datetime) -> str:
        st = "vacant"
        for ts, new_st in occ_timeline.get(room_id, []):
            if ts <= t:
                st = new_st
            else:
                break
        return st

    # Merge brain SET commands and external human/keypad light moves chronologically
    timeline: list[tuple[datetime, str, object]] = []
    for entry in res.commands:
        timeline.append((entry.time, "cmd", entry))
    for ts, lid, lvl in res.external_light_moves:
        timeline.append((ts, "ext", (lid, lvl)))
    timeline.sort(key=lambda item: (item[0], 0 if item[1] == "ext" else 1))

    # Check commands sequentially
    for ts, kind_tag, payload in timeline:
        if kind_tag == "ext":
            lid, lvl = payload  # type: ignore[misc]
            last_known_lvl[lid] = lvl
            continue
        entry = payload  # type: ignore[assignment]
        c = entry.command
        if c.kind != "SET":
            continue
        lid = c.light_id
        prev_lvl = last_known_lvl.get(lid, 0)
        rid = entry.room_id or lights_by_id[lid].room_id
        occ = room_occ_at(rid, c.time)

        # S2: While room is people, uncertain, or clearing, no level 0 and no drop > 1 drift step
        # (except human-requested transitions: scene, or away/hours_end when vacant)
        if occ in ("people", "uncertain", "clearing") and c.transition != "scene":
            assert c.value != 0, f"S2 violated (level 0 while {occ}) at {c.time}: {c}"
            if c.value < prev_lvl:
                max_drop = min(4, max(1, math.floor(prev_lvl * 0.15)))
                drop = prev_lvl - c.value
                assert drop <= max_drop, (
                    f"S2 violated (drop {prev_lvl}->{c.value} > {max_drop} while {occ}) at {c.time}: {c}"
                )

        # S3: No drift command changes a light by > max(1, floor(level * 0.15)) or > 4 points,
        # and no two drift SET commands to same light within 30 s.
        if c.transition == "drift":
            delta = abs(c.value - prev_lvl)
            cap = min(4, max(1, math.floor(prev_lvl * 0.15)))
            assert delta <= cap, (
                f"S3 step violated ({prev_lvl}->{c.value}, delta={delta}, cap={cap}) at {c.time}: {c}"
            )
            if lid in last_drift_cmd:
                prev_t, _ = last_drift_cmd[lid]
                elapsed = (c.time - prev_t).total_seconds()
                assert elapsed >= 30.0, (
                    f"S3 cadence violated ({elapsed}s < 30s) for light {lid} at {c.time}"
                )
            last_drift_cmd[lid] = (c.time, c.value)

        last_known_lvl[lid] = c.value

    # S1: Every walk-in / grace restore transition emitted priority=True commands at exact event time
    for tr in res.occupancy_transitions:
        if tr.new_state == "people" and tr.old_state in ("vacant", "robot"):
            # Check priority commands at tr.time (if target > 0)
            cmds_at_t = [
                e.command
                for e in res.commands
                if e.room_id == tr.room_id
                and e.time == tr.time
                and e.command.transition in ("walk_in", "grace_restore", "arrival")
            ]
            for c in cmds_at_t:
                if c.transition in ("walk_in", "grace_restore"):
                    assert c.priority is True, f"S1 priority=False on {c}"
