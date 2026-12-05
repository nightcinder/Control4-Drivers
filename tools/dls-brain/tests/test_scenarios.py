"""Full scenario simulation tests (spec 14) with S1-S7 checks and 3-point restart tests (S6)."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from dls.curve import HOME_TZ
from dls.state import load_state
from sim.world import load_scenario, run_scenario
from tests.conftest import SCENARIOS_DIR, assert_spec_invariants


def _load_scenario(name: str) -> dict:
    """Replay the legacy scenarios using the configured v4.2 sensors."""
    scenario = load_scenario(SCENARIOS_DIR / f"{name}.yaml")
    initial = scenario["initial_sensors"]
    initial.pop("tv_epp")
    for state in initial.values():
        state.pop("track", None)
    bar_reports = {
        (event["at"], event.get("occupancy"), event.get("pir"))
        for event in scenario["events"] if event.get("sensor_id") == "bar_epp"
    }
    events = []
    for event in scenario["events"]:
        if event.get("sensor_id") == "tv_epp":
            if (event["at"], event.get("occupancy"), event.get("pir")) in bar_reports:
                continue  # Both old Living Room sensors reported the same visit.
            event["sensor_id"] = "bar_epp"
        event.pop("track", None)
        events.append(event)
    scenario["events"] = events
    return scenario


def _assert_restart_equivalence(
    config,
    scen_name: str,
    restart_times: list[datetime],
    tmp_path: Path,
    base_1=None,
    ignore_daylight_lights: frozenset[int] = frozenset(),
    wake_or_hours_recovery_until: datetime | None = None,
    tag: str = "restart",
) -> None:
    """S5 (determinism) & S6 (restart invisibility) & state-file provenance check."""
    scen = _load_scenario(scen_name)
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

    # S6: Compare command sequences without timestamps. Wake and schedule restarts
    # that come up at the current clock target are covered separately (§4.3).
    fallback_starts = {restart + timedelta(minutes=3) for restart in restart_times}
    for lid in config.watched_light_ids:
        if lid in ignore_daylight_lights:
            continue
        b_cmds = _light_sequence(base_1, lid, restart_times[0], wake_or_hours_recovery_until)
        r_cmds = _light_sequence(restarted, lid, restart_times[0], wake_or_hours_recovery_until, fallback_starts)
        assert len(r_cmds) == len(b_cmds), f"Light {lid} cmd count differed after restart: base={len(b_cmds)} restarted={len(r_cmds)}"
        assert r_cmds == b_cmds, f"Light {lid} cmd sequence differed after restart"


def _light_sequence(result, light_id: int, restart: datetime, recovery_until: datetime | None, fallback_starts=()):
    sequence = []
    for entry in result.commands:
        command = entry.command
        if command.light_id != light_id:
            continue
        transition = command.transition
        if light_id == 337:
            if recovery_until is not None and restart <= entry.time < recovery_until:
                continue
            if entry.time in fallback_starts and transition == "home_away_edge":
                # The scheduled target still matches when the Upstairs sensor drop grace ends (spec 4.4).
                transition = "drift"
        sequence.append((command.kind, command.value, transition))
    return sequence


@pytest.fixture(scope="module")
def december_workday(house_config):
    return run_scenario(house_config, _load_scenario("december_workday"))


def test_scenario_december_workday(house_config, tmp_path: Path, december_workday) -> None:
    res = december_workday
    assert_spec_invariants(res, house_config)

    # Wake ramp 06:15..06:43 (1..15)
    wake_cmds = [e for e in res.commands if e.room_id == "upstairs" and e.command.transition == "wake"]
    assert wake_cmds[0].time == datetime(2026, 12, 2, 6, 16, tzinfo=HOME_TZ)
    assert [e.command.value for e in wake_cmds[:15]] == list(range(1, 16))
    # Away at 07:35 cuts wake short with 5m fade (12, 9, 6, 3, 0)
    assert [e.command.value for e in wake_cmds[15:]] == [12, 9, 6, 3, 0]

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

    # Downstairs lamps fade to 0 by midnight
    min_midnight = next(m for m in res.minutes if m.time == datetime(2026, 12, 3, 0, 0, tzinfo=HOME_TZ))
    assert min_midnight.levels[478] == 0 and min_midnight.levels[476] == 0

    # OR16: leave the room empty after the 18:32 release to see the full held delay.
    no_return = _load_scenario("december_workday")
    no_return["duration_hours"] = 20
    no_return["events"] = [
        event for event in no_return["events"]
        if not (event["at"] == "19:00" and event.get("sensor_id") == "bar_epp")
    ]
    restart = datetime(2026, 12, 2, 18, 45, tzinfo=HOME_TZ)
    expiry = datetime(2026, 12, 2, 19, 32, tzinfo=HOME_TZ)
    held = run_scenario(house_config, no_return, restart_times=[restart], state_path=tmp_path / "held.json")
    living_commands = [e for e in held.commands if e.room_id == "living_room" and e.time >= restart]
    assert not [e for e in living_commands if e.time < expiry], "restart cut the held Dinner scene short"
    held_minutes = [m for m in held.minutes if restart <= m.time < expiry]
    assert len(held_minutes) == 47
    assert all(m.occupancies["living_room"] == "clearing" for m in held_minutes)
    assert all(m.levels[lid] == 60 for m in held_minutes for lid in (331, 333, 335))
    assert {
        (e.command.light_id, e.command.value, e.command.fade_ms, e.command.transition)
        for e in living_commands if e.time == expiry
    } == {(lid, 0, 30_000, "vacancy") for lid in (331, 333, 335)}

    # Inject 3 restarts: mid-ramp (06:25), mid-drift (17:40), mid-clearing (18:45)
    _assert_restart_equivalence(
        house_config,
        "december_workday",
        [
            datetime(2026, 12, 2, 6, 25, tzinfo=HOME_TZ),
            datetime(2026, 12, 2, 17, 40, tzinfo=HOME_TZ),
            restart,
        ],
        tmp_path,
        base_1=res,
        wake_or_hours_recovery_until=datetime(2026, 12, 2, 6, 45, tzinfo=HOME_TZ),
    )


def test_december_wake_fade_starts_on_away_edge(december_workday) -> None:
    wake_cmds = [e for e in december_workday.commands if e.room_id == "upstairs" and e.command.transition == "wake"]
    assert wake_cmds[15].time == datetime(2026, 12, 2, 7, 35, tzinfo=HOME_TZ)


def test_scenario_june_saturday(house_config, tmp_path: Path) -> None:
    scen = _load_scenario("june_saturday")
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

    # The first restart is inside the daylight window. The Living Room loses its
    # lux sample buffer, and Upstairs must recover at the scheduled target (§4.3).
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
        ignore_daylight_lights=frozenset({331, 333, 335}),
        wake_or_hours_recovery_until=datetime(2026, 6, 20, 20, 11, tzinfo=HOME_TZ),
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


def test_scenario_night_visit(house_config, tmp_path: Path) -> None:
    scen = _load_scenario("night_visit")
    res = run_scenario(house_config, scen)
    assert_spec_invariants(res, house_config)

    # The PIR rise starts the walk-in immediately at the night level 5 (spec 4.1).
    # The room clears at 03:02. The 3-minute night off delay ends at 03:05.
    assert len(res.commands) == 6
    assert all(e.time == datetime(2026, 12, 3, 3, 0, tzinfo=HOME_TZ) and e.command.value == 5 and e.command.transition == "walk_in" for e in res.commands[:3])
    assert all(e.time == datetime(2026, 12, 3, 3, 5, tzinfo=HOME_TZ) and e.command.value == 0 and e.command.transition == "vacancy" for e in res.commands[3:])

    # Inject restarts during the lit period, during clearing, and after vacancy.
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


@pytest.mark.parametrize(
    ("name", "restart"),
    [
        ("december_workday", datetime(2026, 12, 2, 6, 25, tzinfo=HOME_TZ)),
        ("june_saturday", datetime(2026, 6, 20, 20, 5, tzinfo=HOME_TZ)),
        ("parents_home", datetime(2026, 12, 2, 16, 1, tzinfo=HOME_TZ)),
    ],
    ids=["wake-ramp", "june-hours-ramp", "december-hours-ramp"],
)
def test_upstairs_restart_holds_until_fallback(house_config, tmp_path, name, restart) -> None:
    scenario = _load_scenario(name)
    start = datetime.fromisoformat(f"{scenario['date']}T{scenario['start']}").replace(tzinfo=HOME_TZ)
    # The Upstairs sensor never connects, so fallback is already active at restart.
    fallback_at = restart + timedelta(seconds=30)
    grace_end = restart + timedelta(minutes=3)
    scenario["duration_hours"] = (grace_end - start).total_seconds() / 3600
    result = run_scenario(house_config, scenario, restart_times=[restart], state_path=tmp_path / "state.json")
    assert result.final_brain.state.rooms["upstairs"].fallback_since == fallback_at
    # A ramp can wait until its next step to send a level after fallback resumes.
    set_times = [
        e.time for e in result.commands
        if e.command.light_id == 337 and e.command.kind == "SET" and restart <= e.time < grace_end
    ]
    assert set_times and set_times[0] >= fallback_at


def test_upstairs_restart_honors_grace_without_saved_fallback(house_config, tmp_path) -> None:
    scenario = _load_scenario("december_workday")
    # Start during the wake ramp and restart before the missing sensor's first grace ends.
    start = datetime(2026, 12, 2, 6, 24, tzinfo=HOME_TZ)
    scenario["start"] = start.strftime("%H:%M")
    restart = start + timedelta(minutes=1)
    grace_end = restart + timedelta(minutes=3)
    scenario["duration_hours"] = (grace_end - start).total_seconds() / 3600
    result = run_scenario(house_config, scenario, restart_times=[restart], state_path=tmp_path / "state.json")
    assert [
        e.time for e in result.commands
        if e.command.light_id == 337 and e.command.kind == "SET" and e.time >= restart
    ] == [grace_end]


def test_scenario_parents_home(house_config, tmp_path: Path) -> None:
    scen = _load_scenario("parents_home")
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
        wake_or_hours_recovery_until=datetime(2026, 12, 2, 16, 9, tzinfo=HOME_TZ),
    )
