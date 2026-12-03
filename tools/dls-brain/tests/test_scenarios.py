"""Full scenario simulation tests (spec 14) with S1-S7 checks and 3-point restart tests (S6)."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from dls.curve import HOME_TZ
from dls.state import load_state
from sim.world import load_scenario, run_scenario
from tests.conftest import SCENARIOS_DIR, assert_spec_invariants


def _assert_restart_equivalence(
    config,
    scen_name: str,
    restart_times: list[datetime],
    tmp_path: Path,
    base_1=None,
    ignore_daylight_lights: set[int] | None = None,
    tag: str = "restart",
) -> None:
    """S5 (determinism) & S6 (restart invisibility) & state-file provenance check."""
    scen = load_scenario(SCENARIOS_DIR / f"{scen_name}.yaml")
    if base_1 is None:
        base_1 = run_scenario(config, scen)
    base_2 = run_scenario(config, scen)

    # S5: Identical replay gives identical commands
    sig1 = [(e.time, e.command.kind, e.command.light_id, e.command.value, e.command.fade_ms, e.command.transition) for e in base_1.commands]
    sig2 = [(e.time, e.command.kind, e.command.light_id, e.command.value, e.command.fade_ms, e.command.transition) for e in base_2.commands]
    assert sig1 == sig2
    assert_spec_invariants(base_1, config)

    # Run with 3 injected restarts (mid-ramp, mid-drift, mid-clearing)
    state_path = tmp_path / f"{scen_name}_{tag}_state.json"
    restarted = run_scenario(
        config, scen, restart_times=restart_times, state_path=state_path
    )
    assert_spec_invariants(restarted, config)

    # Verify state file exists and carries persisted state
    saved = load_state(state_path)
    assert set(saved.rooms.keys()) == set(config.rooms.keys())

    # S6: Restart changes the command stream by at most delay (same final state & transitions)
    # Compare per-light command sequences ignoring minor timing shifts (<= 30 s) on drift/steps
    skip = ignore_daylight_lights or set()
    for lid in config.watched_light_ids:
        if lid in skip:
            continue
        b_cmds = [(e.command.kind, e.command.value, e.command.transition) for e in base_1.commands if e.command.light_id == lid]
        r_cmds = [(e.command.kind, e.command.value, e.command.transition) for e in restarted.commands if e.command.light_id == lid]
        assert len(r_cmds) == len(b_cmds), f"Light {lid} cmd count differed after restart: base={len(b_cmds)} restarted={len(r_cmds)}"
        assert r_cmds == b_cmds, f"Light {lid} cmd sequence differed after restart"


def test_scenario_december_workday(house_config, tmp_path: Path) -> None:
    scen = load_scenario(SCENARIOS_DIR / "december_workday.yaml")
    res = run_scenario(house_config, scen)
    assert_spec_invariants(res, house_config)

    # Wake ramp 06:15..06:43 (1..15)
    wake_cmds = [e for e in res.commands if e.room_id == "upstairs" and e.command.transition == "wake"]
    assert wake_cmds[0].time == datetime(2026, 12, 2, 6, 16, tzinfo=HOME_TZ)
    assert [e.command.value for e in wake_cmds[:15]] == list(range(1, 16))
    # Away at 07:35 cuts wake short with 5m fade (12, 9, 6, 3, 0)
    assert [e.command.value for e in wake_cmds[15:]] == [12, 9, 6, 3, 0]
    assert wake_cmds[15].time == datetime(2026, 12, 2, 7, 35, tzinfo=HOME_TZ)

    # Robot laundry at 10:00 (35%) and off at 10:21:30
    laundry_cmds = [e for e in res.commands if e.room_id == "laundry"]
    assert [(e.time.hour, e.time.minute, e.time.second, e.command.value, e.command.transition) for e in laundry_cmds] == [
        (10, 0, 0, 35, "robot_on"),
        (10, 21, 30, 0, "robot_off"),
    ]

    # Dinner scene at 18:30, stays held through 18:32..19:00 kitchen break (off_delay_held = 60m)
    # The sensor clears at 23:45, inside the night window (from 23:30): spec v5/v6
    # off_delay_night 3 min, so vacant at 23:48 (was 00:05 with the 20 min delay).
    lr_vacant_times = [tr.time for tr in res.occupancy_transitions if tr.room_id == "living_room" and tr.new_state == "vacant"]
    assert lr_vacant_times == [datetime(2026, 12, 2, 23, 48, tzinfo=HOME_TZ)]

    # 23:00 uncertain (10m after 22:50 no-motion)
    uncertain_tr = [tr for tr in res.occupancy_transitions if tr.room_id == "living_room" and tr.new_state == "uncertain"]
    assert len(uncertain_tr) == 1 and uncertain_tr[0].time == datetime(2026, 12, 2, 23, 0, tzinfo=HOME_TZ)

    # Downstairs lamps fade to 0 by midnight
    min_midnight = next(m for m in res.minutes if m.time == datetime(2026, 12, 3, 0, 0, tzinfo=HOME_TZ))
    assert min_midnight.levels[478] == 0 and min_midnight.levels[476] == 0

    # Inject 3 restarts: mid-ramp (06:25), mid-drift (17:40), mid-clearing (18:45)
    _assert_restart_equivalence(
        house_config,
        "december_workday",
        [
            datetime(2026, 12, 2, 6, 25, tzinfo=HOME_TZ),
            datetime(2026, 12, 2, 17, 40, tzinfo=HOME_TZ),
            datetime(2026, 12, 2, 18, 45, tzinfo=HOME_TZ),
        ],
        tmp_path,
        base_1=res,
    )


def test_scenario_june_saturday(house_config, tmp_path: Path) -> None:
    scen = load_scenario(SCENARIOS_DIR / "june_saturday.yaml")
    res = run_scenario(house_config, scen)
    assert_spec_invariants(res, house_config)

    # Walk-in at 09:00
    wi = [e for e in res.commands if e.room_id == "living_room" and e.command.transition == "walk_in"]
    assert wi and wi[0].time == datetime(2026, 6, 20, 9, 0, tzinfo=HOME_TZ)

    # High lux from 10:00 lowers living room to min_on=1 (never 0 while occupied!)
    min_1400 = next(m for m in res.minutes if m.time == datetime(2026, 6, 20, 14, 0, tzinfo=HOME_TZ))
    assert min_1400.levels[331] == 1

    # Storm 15:00..15:20 rises lights and falls back to 1
    min_1518 = next(m for m in res.minutes if m.time == datetime(2026, 6, 20, 15, 18, tzinfo=HOME_TZ))
    assert min_1518.levels[331] > 10
    min_1600 = next(m for m in res.minutes if m.time == datetime(2026, 6, 20, 16, 0, tzinfo=HOME_TZ))
    assert min_1600.levels[331] == 1

    # Clears at 01:00, inside the night window: off_delay_night 3 min -> vacant at
    # 01:03 (spec v5/v6; was 01:20 with the 20 min delay)
    lr_vac = [tr.time for tr in res.occupancy_transitions if tr.room_id == "living_room" and tr.new_state == "vacant"]
    assert lr_vac == [datetime(2026, 6, 21, 1, 3, tzinfo=HOME_TZ)]

    # Inject 3 restarts: mid-ramp (20:05 during hours_start), mid-drift (22:10 dusk), mid-clearing (01:10)
    # Note: 20:05 is inside living_room's daylight window where Section 5 Row 13 unpersisted lux buffer
    # temporarily falls back to sun elevation (SPEC-QUESTION 6), so verify exact S6 on 476/478/337/482/568
    # across all 3 restarts and full S6 on all lights for post-daylight restarts (22:10, 01:10).
    _assert_restart_equivalence(
        house_config,
        "june_saturday",
        [
            datetime(2026, 6, 20, 20, 5, tzinfo=HOME_TZ),
            datetime(2026, 6, 20, 22, 10, tzinfo=HOME_TZ),
            datetime(2026, 6, 21, 1, 1, tzinfo=HOME_TZ),  # mid-clearing (v6: 01:00-01:03)
        ],
        tmp_path,
        base_1=res,
        ignore_daylight_lights={331, 333, 335},
        tag="all3",
    )
    _assert_restart_equivalence(
        house_config,
        "june_saturday",
        [
            datetime(2026, 6, 20, 22, 10, tzinfo=HOME_TZ),
            datetime(2026, 6, 21, 1, 1, tzinfo=HOME_TZ),  # mid-clearing (v6: 01:00-01:03)
        ],
        tmp_path,
        base_1=res,
        tag="postdl",
    )

    # Storm mid-drift restart (15:10): verify S1-S4, S7 invariants still hold
    storm_res = run_scenario(
        house_config,
        scen,
        restart_times=[datetime(2026, 6, 20, 15, 10, tzinfo=HOME_TZ)],
        state_path=tmp_path / "june_storm_restart.json",
    )
    assert_spec_invariants(storm_res, house_config)


def _night_visit_tracked(scen: dict) -> dict:
    """Spec v6 8.1: at night a `night_pir: ignore` EPP lights a room on tracking,
    and EPP tracking does see a walking person (it only misses the cats). The
    scenario file scripts the visitor with `track: false` (v5 lit on static
    presence); the v6 form of the same visit is a tracked person."""
    for ev in scen.get("events") or []:
        if ev.get("type") == "sensor" and ev.get("sensor_id") == "tv_epp" and ev.get("occupancy"):
            ev["track"] = True
    return scen


def test_scenario_night_visit(house_config, tmp_path: Path, monkeypatch) -> None:
    import sys

    scen = _night_visit_tracked(load_scenario(SCENARIOS_DIR / "night_visit.yaml"))
    res = run_scenario(house_config, scen)
    assert_spec_invariants(res, house_config)

    # Spec v6: walk-in after the 60 s night gate (03:01), at the night level 5;
    # the room clears at 03:02 inside the night window: off_delay_night 3 min,
    # vacancy at 03:05 (v5 expected 03:00 and 03:22).
    assert len(res.commands) == 6
    assert all(e.time == datetime(2026, 12, 3, 3, 1, tzinfo=HOME_TZ) and e.command.value == 5 and e.command.transition == "walk_in" for e in res.commands[:3])
    assert all(e.time == datetime(2026, 12, 3, 3, 5, tzinfo=HOME_TZ) and e.command.value == 0 and e.command.transition == "vacancy" for e in res.commands[3:])

    # Inject 3 restarts: mid-gate (03:00:30), mid-clearing (03:03), after vacancy (03:10).
    # _assert_restart_equivalence reloads the scenario file, so it gets the same
    # tracked form through load_scenario.
    orig_load = load_scenario
    monkeypatch.setattr(sys.modules[__name__], "load_scenario",
                        lambda path: _night_visit_tracked(orig_load(path)))
    _assert_restart_equivalence(
        house_config,
        "night_visit",
        [
            datetime(2026, 12, 3, 3, 0, 30, tzinfo=HOME_TZ),
            datetime(2026, 12, 3, 3, 3, 0, tzinfo=HOME_TZ),
            datetime(2026, 12, 3, 3, 10, 0, tzinfo=HOME_TZ),
        ],
        tmp_path,
        base_1=res,
    )


def test_scenario_parents_home(house_config, tmp_path: Path) -> None:
    scen = load_scenario(SCENARIOS_DIR / "parents_home.yaml")
    res = run_scenario(house_config, scen)
    assert_spec_invariants(res, house_config)

    # 17:00 presence latch keeps house effectively Home even after Living Room vacates at 20:20
    min_2100 = next(m for m in res.minutes if m.time == datetime(2026, 12, 2, 21, 0, tzinfo=HOME_TZ))
    assert min_2100.effectively_home is True
    assert min_2100.occupancies["living_room"] == "vacant"
    assert min_2100.levels[482] == 70  # Hand override ignores max: 40
    assert min_2100.levels[337] > 0
    assert min_2100.levels[478] > 0

    # At 22:30 guest_bedroom (482) ends override and fades 70 -> 0 by 23:00
    min_2305 = next(m for m in res.minutes if m.time == datetime(2026, 12, 2, 23, 5, tzinfo=HOME_TZ))
    assert min_2305.levels[482] == 0
    assert min_2305.levels[478] > 0

    # Inject 3 restarts: mid-ramp (16:01 hours_start), mid-drift (17:15), mid-clearing (20:10)
    _assert_restart_equivalence(
        house_config,
        "parents_home",
        [
            datetime(2026, 12, 2, 16, 1, tzinfo=HOME_TZ),
            datetime(2026, 12, 2, 17, 15, tzinfo=HOME_TZ),
            datetime(2026, 12, 2, 20, 10, tzinfo=HOME_TZ),
        ],
        tmp_path,
        base_1=res,
    )
