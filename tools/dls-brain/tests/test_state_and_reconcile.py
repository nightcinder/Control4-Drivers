"""Tests for every Section 5 state row and Section 9.2/9.3 feedback & reconcile rules."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from dls.brain import (
    ArrivalTriggerEvent,
    AutomationEvent,
    Brain,
    LightReportEvent,
    PhoneEvent,
    SensorEvent,
    SnapEvent,
)
from tests.conftest import sensor_baseline, sensor_link
from dls.curve import HOME_TZ
from dls.state import (
    LastColourCommand,
    LastLevelCommand,
    LightReport,
    OverrideRecord,
    PersistedState,
    VacancySnapshot,
    load_state,
    save_state,
)


def _lutron_rep(lid: int, lvl: int, now: datetime) -> LightReport:
    return LightReport(
        light_id=lid,
        level=lvl,
        target=None,
        kelvin=None,
        ramp_left_ms=None,
        is_lifx=False,
        reported_at=now,
    )


def _lifx_rep(lid: int, lvl: int, tgt: int, kelvin: int, now: datetime) -> LightReport:
    return LightReport(
        light_id=lid,
        level=lvl,
        target=tgt,
        kelvin=kelvin,
        ramp_left_ms=0 if lvl == tgt else 1000,
        is_lifx=True,
        reported_at=now,
    )


def test_atomic_state_save_load_and_prune(house_config, tmp_path: Path) -> None:
    p = tmp_path / "dls-state.json"
    t = datetime(2026, 12, 2, 19, 0, tzinfo=HOME_TZ)
    st = PersistedState()
    st.overrides[331] = OverrideRecord(level=60, is_off=False, kind="scene", set_time=t, glide_baseline=0.9)
    st.overrides[9999] = OverrideRecord(level=50, is_off=False, kind="hand", set_time=t)
    st.last_level_cmds[331] = LastLevelCommand(45.0, 60, t, t + timedelta(seconds=2), "scene")
    st.last_colour_cmds[478] = LastColourCommand(2600, t)
    save_state(p, st)
    loaded = load_state(p)
    assert loaded.overrides[331].level == 60
    assert loaded.overrides[331].glide_baseline == 0.9
    assert loaded.last_colour_cmds[478].kelvin == 2600

    b = Brain.from_state_file(house_config, p, restarted_at=t + timedelta(seconds=10))
    assert 9999 not in b.state.overrides
    assert 331 in b.state.overrides


def test_state_rows_across_restart(house_config, tmp_path: Path) -> None:
    """Section 5: verify each persisted row survives restart with defined behaviour."""
    t = datetime(2026, 12, 2, 20, 0, tzinfo=HOME_TZ)
    p = tmp_path / "state.json"

    # Row 1 (override), Row 2 (last cmd), Row 3 (last colour), Row 4 (occupancy clearing),
    # Row 6 (walk_in_level), Row 7 (robot latch & gone time), Row 8 (arrival_end_time),
    # Row 9 (wake_early_end), Row 10 (house/latch)
    b = Brain(house_config, state_path=p)
    b.state.overrides[331] = OverrideRecord(level=70, is_off=False, kind="hand", set_time=t)
    b.state.last_level_cmds[333] = LastLevelCommand(45.0, 45, t, t + timedelta(seconds=2), "walk_in")
    b.state.last_colour_cmds[478] = LastColourCommand(2500, t)
    b.state.rooms["living_room"].occupancy = "clearing"
    b.state.rooms["living_room"].since = t - timedelta(minutes=19)
    b.state.rooms["living_room"].last_people_time = t - timedelta(minutes=19)
    b.state.rooms["laundry"].occupancy = "people"
    b.state.rooms["laundry"].walk_in_level = 80
    b.state.rooms["laundry"].robot_dark_latch = True
    b.state.rooms["laundry"].robot_gone_time = t - timedelta(seconds=10)
    b.state.rooms["living_room"].arrival_end_time = t + timedelta(minutes=10)
    b.state.rooms["upstairs"].wake_early_end_start = t
    b.state.rooms["upstairs"].wake_early_end_level = 15
    b.state.house.home = False
    b.state.house.presence_latch = True
    b.save()

    t_restart = t + timedelta(seconds=10)
    b2 = Brain.from_state_file(house_config, p, restarted_at=t_restart)
    # Reconcile via SNAP: 331 is overridden (ignored), 333 matches 45
    cmds = b2.step(
        t_restart,
        [
            sensor_link("bar_epp"),
            sensor_link("bedroom_epp"),
            *sensor_baseline("laundry_ep1", occupied=True),
            SnapEvent([_lutron_rep(lid, level, t_restart) for lid, level in [(331, 40), (333, 45), (335, 45), (568, 80)]]),
        ],
    )
    # Sensor room awaiting sensor reread within 30s -> no on/off commands sent
    assert not [c for c in cmds if c.light_id in (331, 333, 335)]
    assert b2.state.overrides[331].level == 70
    assert b2.state.rooms["laundry"].walk_in_level == 80
    assert b2.state.rooms["laundry"].robot_dark_latch is True
    assert b2.state.house.presence_latch is True
    assert b2.state.rooms["upstairs"].wake_early_end_level == 15

    # Row 5: Vacancy snapshot (150 s life) survives restart; the return is an ordinary walk-in
    b3 = Brain(house_config, state_path=p)
    b3.state.rooms["living_room"].occupancy = "vacant"
    b3.state.rooms["living_room"].snapshot = VacancySnapshot(
        time=t, levels={331: 45, 333: 45, 335: 45}, overrides={}, curve_level=45
    )
    b3.save()
    t_back = t + timedelta(seconds=40)
    b4 = Brain.from_state_file(house_config, p, restarted_at=t_back)
    b4.step(t_back, [
        SnapEvent([_lutron_rep(lid, 0, t_back) for lid in (331, 333, 335)]),
        *sensor_baseline("bar_epp"),
    ])
    cmds_gr = b4.step(
        t_back + timedelta(seconds=1),
        [SensorEvent("bar_epp", occupancy=True, pir=True)],
    )
    assert len(cmds_gr) == 3
    assert all(c.transition == "walk_in" and c.fade_ms == 3000 and c.priority for c in cmds_gr)


def test_reconcile_9_3_all_cells(house_config) -> None:
    t = datetime(2026, 12, 2, 19, 0, tzinfo=HOME_TZ)
    b = Brain(house_config, restarted_at=t)
    b.state.house.home = True
    b.state.rooms["downstairs_lamps"].occupancy = "people"
    b.state.last_level_cmds[478] = LastLevelCommand(50.0, 50, t - timedelta(minutes=1), t, "drift")
    b.state.last_level_cmds[476] = LastLevelCommand(50.0, 50, t - timedelta(minutes=1), t, "drift")
    b.state.last_level_cmds[480] = LastLevelCommand(50.0, 50, t - timedelta(minutes=1), t, "drift")

    # Cell 1: saved on override and the light reads another level -> a hand at that level
    b.state.overrides[331] = OverrideRecord(level=60, is_off=False, kind="hand", set_time=t - timedelta(minutes=5))
    # Cell 2: matches saved last command -> carry on (no override, no vacancy)
    b.state.last_level_cmds[333] = LastLevelCommand(40.0, 45, t - timedelta(minutes=1), t, "drift")
    b.state.rooms["living_room"].occupancy = "people"
    # Cell 3: differs while occupied -> new override, send nothing
    b.state.last_level_cmds[335] = LastLevelCommand(40.0, 45, t - timedelta(minutes=1), t, "drift")
    # Cell 4a: differs while vacant sensor room -> vacancy fade to 0
    b.state.last_level_cmds[568] = LastLevelCommand(80.0, 0, t - timedelta(minutes=2), t - timedelta(minutes=1), "vacancy")
    b.state.rooms["laundry"].occupancy = "vacant"
    # Cell 4b: differs while vacant assumed room -> hand override, leave it
    b.state.last_level_cmds[482] = LastLevelCommand(40.0, 0, t - timedelta(minutes=5), t, "away_edge")
    b.state.rooms["guest_bedroom"].occupancy = "vacant"
    # Cell 5: no saved command -> leave alone until room empties/hours end
    b.state.rooms["upstairs"].occupancy = "people"

    cmds = b.step(
        t,
        [
            AutomationEvent(True),  # the actuator's `A on` after AUTH (spec v6 9.4: brain starts off)
            *(sensor_link(sensor_id) for sensor_id in house_config.sensors),
            SnapEvent(
                [
                    _lutron_rep(331, 20, t),
                    _lutron_rep(333, 45, t),
                    _lutron_rep(335, 80, t),
                    _lutron_rep(568, 80, t),
                    _lifx_rep(482, 70, 70, 2700, t),
                    _lutron_rep(337, 25, t),
                    _lifx_rep(478, 50, 50, 2500, t),
                    _lifx_rep(476, 50, 50, 2500, t),
                    _lifx_rep(480, 50, 50, 2500, t),
                ]
            )
        ],
    )
    # Spec v5/v6 9.3: a vacant sensor room is faded only after its sensors have
    # been re-read after the restart, so nothing is sent at the SNAP itself.
    # (Round 3: was "only 568 at once", which v5 forbids.)
    assert cmds == []
    # Sensor rooms are reconciled once their sensors are re-read (spec 5, 9.3):
    # the laundry (vacant) and the living room (still occupied).
    cmds = b.step(
        t + timedelta(seconds=1),
        [
            SensorEvent("laundry_ep1", occupancy=False, pir=False),
            SensorEvent("bar_epp", occupancy=True, pir=False),
            SensorEvent("bedroom_epp", occupancy=True, pir=False),
        ],
    )
    # Only 568 gets a vacancy fade-off command, once the laundry sensor is re-read
    assert [c.light_id for c in cmds] == [568]
    assert cmds[0].transition == "vacancy" and cmds[0].value == 0
    assert b.state.overrides[331].level == 20
    assert 333 not in b.state.overrides
    assert b.state.overrides[335].level == 80
    assert b.state.overrides[482].level == 70
    # Spec v5/v6 9.3, "no saved command": leave the light alone and create no
    # override (round 3: was an override at 25, which never ended).
    assert 337 not in b.state.overrides
    assert not [c for c in cmds if c.light_id == 337]


def test_lifx_two_report_hand_and_lutron_single_report(house_config) -> None:
    t = datetime(2026, 12, 2, 19, 0, tzinfo=HOME_TZ)
    b = Brain(house_config)
    b.state.rooms["living_room"].occupancy = "people"
    b.state.last_level_cmds[331] = LastLevelCommand(45.0, 45, t, t, "drift")
    b.state.last_level_cmds[478] = LastLevelCommand(50.0, 50, t, t, "hours_start")

    # Lutron single differing report -> hand immediately
    b.step(t + timedelta(seconds=1), [LightReportEvent(_lutron_rep(331, 75, t + timedelta(seconds=1)))])
    assert b.state.overrides[331].level == 75

    # LIFX first differing report -> pending, NOT yet override
    b.step(t + timedelta(seconds=2), [LightReportEvent(_lifx_rep(478, 55, 80, 2700, t + timedelta(seconds=2)))])
    assert 478 not in b.state.overrides
    # LIFX second differing report -> confirmed hand override
    b.step(t + timedelta(seconds=3), [LightReportEvent(_lifx_rep(478, 70, 80, 2700, t + timedelta(seconds=3)))])
    assert b.state.overrides[478].level == 80


def test_hand_level_laundry_re_on_and_clear_ends_visit(house_config) -> None:
    t = datetime(2026, 12, 2, 12, 0, tzinfo=HOME_TZ)
    b = Brain(house_config)
    before = t - timedelta(seconds=1)
    b.step(before, [SnapEvent([_lutron_rep(568, 0, before)]), *sensor_baseline("laundry_ep1")])
    b.step(t, [SensorEvent("laundry_ep1", occupancy=True, pir=True)])
    # Walk-in sets 80
    assert b.state.rooms["laundry"].walk_in_level == 80

    # Hand changes brightness to 55 -> stays for visit
    b.step(t + timedelta(seconds=1), [LightReportEvent(_lutron_rep(568, 55, t + timedelta(seconds=1)))])
    assert b.state.rooms["laundry"].walk_in_level == 55

    # Hand turns off while sensor still sees person -> re-on 2 s later at 55 (1 s fade)
    b.step(t + timedelta(seconds=2), [LightReportEvent(_lutron_rep(568, 0, t + timedelta(seconds=2)))])
    assert b.step(t + timedelta(seconds=3)) == []
    cmds = b.step(t + timedelta(seconds=4))
    assert len(cmds) == 1
    assert cmds[0].transition == "re_on" and cmds[0].value == 55 and cmds[0].fade_ms == 1000

    # Sensor clears -> the visit ends at once and the light starts the 60 s vacancy fade (no off delay)
    cmds = b.step(t + timedelta(seconds=5), [SensorEvent("laundry_ep1", occupancy=False, pir=False)])
    assert b.state.rooms["laundry"].occupancy == "vacant"
    assert [(c.light_id, c.value, c.transition, c.fade_ms) for c in cmds] == [(568, 0, "vacancy", 60000)]


def test_hand_outside_hours_persists_through_hours_start_and_end(house_config) -> None:
    t = datetime(2026, 12, 2, 14, 0, tzinfo=HOME_TZ)
    b = Brain(house_config)
    b.step(t, [SnapEvent([_lifx_rep(482, 0, 0, 2700, t)]), PhoneEvent("owner", True)])

    # Hand turns 482 on to 70 at 14:00 (outside hours)
    b.step(t + timedelta(seconds=1), [LightReportEvent(_lifx_rep(482, 30, 70, 2700, t + timedelta(seconds=1)))])
    b.step(t + timedelta(seconds=2), [LightReportEvent(_lifx_rep(482, 70, 70, 2700, t + timedelta(seconds=2)))])
    assert b.state.overrides[482].kind == "hand_outside_hours"

    # Cross hours start (16:00) and hours end (22:30): brain must never touch 482
    for ts in (
        datetime(2026, 12, 2, 16, 1, tzinfo=HOME_TZ),
        datetime(2026, 12, 2, 22, 31, tzinfo=HOME_TZ),
    ):
        cmds = b.step(ts)
        assert not [c for c in cmds if c.light_id == 482]
        assert 482 in b.state.overrides

    # Hand turns 482 off -> override ends
    t_off = datetime(2026, 12, 2, 23, 0, tzinfo=HOME_TZ)
    b.step(t_off, [LightReportEvent(_lifx_rep(482, 30, 0, 2700, t_off))])
    b.step(t_off + timedelta(seconds=1), [LightReportEvent(_lifx_rep(482, 0, 0, 2700, t_off + timedelta(seconds=1)))])
    assert 482 not in b.state.overrides


def _arrival_brain(house_config, now: datetime, *, phone_home: bool = True, state_path: Path | None = None) -> Brain:
    b = Brain(house_config, state_path=state_path)
    b.step(
        now,
        [
            SnapEvent([_lutron_rep(lid, 0, now) for lid in house_config.watched_light_ids]),
            PhoneEvent("p1", phone_home),
            PhoneEvent("p2", phone_home),
            *sensor_baseline("bar_epp"),
        ],
    )
    return b


def test_garage_signal_ignored_while_home_and_away_follows_normally(house_config) -> None:
    t0 = datetime(2026, 12, 2, 19, 0, tzinfo=HOME_TZ)
    b = _arrival_brain(house_config, t0, phone_home=True)
    b.step(t0 + timedelta(seconds=1), [ArrivalTriggerEvent(only_when_away=True, reason="protect-garage")])
    assert b.state.house.home is True
    assert b.state.house.forced_home_until is None
    assert len(b.arrival_outcomes) == 1
    assert b.arrival_outcomes[0].forced is False
    assert b.arrival_outcomes[0].outcome == "ignored"
    assert b.arrival_outcomes[0].why == "house_home"

    # Both phones leave: Away follows normally after the 5-minute debounce
    t_leave = t0 + timedelta(seconds=10)
    b.step(t_leave, [PhoneEvent("p1", False), PhoneEvent("p2", False)])
    assert b.state.house.home is True
    assert b.state.house.away_since == t_leave
    b.step(t_leave + timedelta(minutes=5))
    assert b.state.house.home is False


def test_garage_signal_during_away_debounce_preserves_away_since(house_config) -> None:
    t0 = datetime(2026, 12, 2, 19, 0, tzinfo=HOME_TZ)
    b = _arrival_brain(house_config, t0, phone_home=True)
    t_leave = t0 + timedelta(seconds=10)
    b.step(t_leave, [PhoneEvent("p1", False), PhoneEvent("p2", False)])
    assert b.state.house.home is True
    assert b.state.house.away_since == t_leave

    # 10 s into debounce, garage door closes on departure
    b.arrival_outcomes.clear()
    b.step(t_leave + timedelta(seconds=10), [ArrivalTriggerEvent(only_when_away=True, reason="tailwind-close")])
    assert b.state.house.home is True
    assert b.state.house.forced_home_until is None
    assert b.state.house.away_since == t_leave
    assert len(b.arrival_outcomes) == 1
    assert b.arrival_outcomes[0].forced is False
    assert b.arrival_outcomes[0].outcome == "ignored"
    assert b.arrival_outcomes[0].why == "away_debounce"

    # House still goes Away right on time at 5 min
    b.step(t_leave + timedelta(minutes=5))
    assert b.state.house.home is False


def test_garage_signal_while_away_after_dark_forces_home_and_arrival_lighting(house_config) -> None:
    t0 = datetime(2026, 12, 2, 19, 0, tzinfo=HOME_TZ)
    b = _arrival_brain(house_config, t0, phone_home=False)
    b.step(t0 + timedelta(minutes=6))
    assert b.state.house.home is False

    t_arr = t0 + timedelta(minutes=7)
    cmds = b.step(t_arr, [ArrivalTriggerEvent(only_when_away=True, reason="protect-garage")])
    assert b.state.house.home is True
    assert b.state.house.forced_home_until == t_arr + timedelta(minutes=15)
    assert any(c.light_id in (331, 335, 333) and c.transition == "arrival" and c.value > 0 for c in cmds)
    assert len(b.arrival_outcomes) == 1
    assert b.arrival_outcomes[0].forced is True
    assert b.arrival_outcomes[0].outcome == "forced"
    assert b.arrival_outcomes[0].why == "house_away"

    # Second garage signal inside forced 15 min does not extend forced_home_until
    b.arrival_outcomes.clear()
    b.step(t_arr + timedelta(minutes=5), [ArrivalTriggerEvent(only_when_away=True, reason="tailwind-close")])
    assert b.state.house.forced_home_until == t_arr + timedelta(minutes=15)
    assert len(b.arrival_outcomes) == 1
    assert b.arrival_outcomes[0].forced is False
    assert b.arrival_outcomes[0].outcome == "ignored"
    assert b.arrival_outcomes[0].why == "already_forced_home"


def test_garage_signal_while_away_with_presence_latch_forces_home(house_config) -> None:
    t0 = datetime(2026, 12, 2, 19, 0, tzinfo=HOME_TZ)
    b = _arrival_brain(house_config, t0, phone_home=False)
    b.step(t0 + timedelta(minutes=6))
    assert b.state.house.home is False
    # Someone is in living_room -> sets presence_latch so effectively_home() is True while house.home is False
    b.step(t0 + timedelta(minutes=6, seconds=10), [SensorEvent("bar_epp", occupancy=True, pir=True)])
    assert b.state.house.home is False
    assert b.occupancy.effectively_home() is True

    t_arr = t0 + timedelta(minutes=7)
    b.step(t_arr, [ArrivalTriggerEvent(only_when_away=True, reason="protect-garage")])
    assert b.state.house.home is True
    assert b.state.house.forced_home_until == t_arr + timedelta(minutes=15)
    assert b.arrival_outcomes[-1].forced is True


def test_garage_and_phone_shortcut_same_step_both_orders_force_home(house_config) -> None:
    t0 = datetime(2026, 12, 2, 19, 0, tzinfo=HOME_TZ)
    for events in (
        [ArrivalTriggerEvent(only_when_away=True, reason="protect-garage"), ArrivalTriggerEvent()],
        [ArrivalTriggerEvent(), ArrivalTriggerEvent(only_when_away=True, reason="protect-garage")],
    ):
        b = _arrival_brain(house_config, t0, phone_home=True)
        t_arr = t0 + timedelta(seconds=5)
        b.step(t_arr, events)
        assert b.state.house.home is True
        assert b.state.house.forced_home_until == t_arr + timedelta(minutes=15)
        assert any(o.forced for o in b.arrival_outcomes)


def test_phone_shortcut_while_home_still_forces_home(house_config) -> None:
    t0 = datetime(2026, 12, 2, 19, 0, tzinfo=HOME_TZ)
    b = _arrival_brain(house_config, t0, phone_home=True)
    t_arr = t0 + timedelta(seconds=5)
    b.step(t_arr, [ArrivalTriggerEvent()])
    assert b.state.house.home is True
    assert b.state.house.forced_home_until == t_arr + timedelta(minutes=15)
    assert len(b.arrival_outcomes) == 1
    assert b.arrival_outcomes[0].forced is True
    assert b.arrival_outcomes[0].why == "always"


def test_restart_preserves_forced_home_and_away_allows_first_garage_signal(house_config, tmp_path: Path) -> None:
    t0 = datetime(2026, 12, 2, 19, 0, tzinfo=HOME_TZ)
    p = tmp_path / "state.json"

    # Case 1: restart during forced Home (and state saved in current format)
    b = _arrival_brain(house_config, t0, phone_home=False, state_path=p)
    b.step(t0 + timedelta(minutes=6))
    t_arr = t0 + timedelta(minutes=7)
    b.step(t_arr, [ArrivalTriggerEvent(only_when_away=True, reason="protect-garage")])
    assert b.state.house.forced_home_until == t_arr + timedelta(minutes=15)
    b.save()

    t_restart = t_arr + timedelta(minutes=3)
    b2 = Brain.from_state_file(house_config, p, restarted_at=t_restart)
    assert b2.state.house.home is True
    assert b2.state.house.forced_home_until == t_arr + timedelta(minutes=15)
    b2.step(t_restart, [PhoneEvent("p1", False), PhoneEvent("p2", False)])
    assert b2.state.house.home is True
    assert b2.state.house.forced_home_until == t_arr + timedelta(minutes=15)

    # Case 2: restart with saved state Away -> first garage signal forces Home
    p_away = tmp_path / "state_away.json"
    st = PersistedState()
    st.house.home = False
    save_state(p_away, st)
    t_away_restart = t0 + timedelta(minutes=20)
    b3 = Brain.from_state_file(house_config, p_away, restarted_at=t_away_restart)
    b3.step(
        t_away_restart,
        [
            SnapEvent([_lutron_rep(lid, 0, t_away_restart) for lid in house_config.watched_light_ids]),
            PhoneEvent("p1", False),
            *sensor_baseline("bar_epp"),
            ArrivalTriggerEvent(only_when_away=True, reason="tailwind-open"),
        ],
    )
    assert b3.state.house.home is True
    assert b3.state.house.forced_home_until == t_away_restart + timedelta(minutes=15)
    assert b3.arrival_outcomes[-1].forced is True


def test_arrival_outcome_not_appended_if_update_house_presence_raises(house_config) -> None:
    t0 = datetime(2026, 12, 2, 19, 0, tzinfo=HOME_TZ)
    b = _arrival_brain(house_config, t0, phone_home=True)

    def boom(*args, **kwargs):
        raise RuntimeError("presence update failed")

    b.occupancy.update_house_presence = boom
    try:
        b.step(t0 + timedelta(seconds=1), [ArrivalTriggerEvent(request_id="req-boom")])
    except RuntimeError:
        pass
    assert b.arrival_outcomes == []
