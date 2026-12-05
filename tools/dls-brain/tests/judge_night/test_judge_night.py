"""Spec v4.2 scenarios. Expectations come from the script and replay inputs."""

from datetime import datetime, timedelta
import re

import pytest

import judge_night_harness as H
from judge_night_harness import CLEAR, LEVEL, LIGHT, PIR, PRESENCE, ROOM, SENSOR
from dls.brain import ArrivalTriggerEvent, PhoneEvent, RobotEvent, SceneEvent
from dls.config import ConfigError, load_config_dict


def _edges(rig, room=ROOM):
    return [(edge.t, edge.kind) for edge in rig.edges(room) if edge.kind in ("on", "release")]


def _edge(rig, t, kind, room=ROOM):
    matching = [(at, name) for at, name in _edges(rig, room) if name == kind and t <= at <= t + 0.5]
    assert matching, f"{room} did not publish {kind} within 0.5 s of input at {t}"


def _lit(rig, sid=SENSOR, *, hold=True):
    """Script a walk-in, then a still person if requested."""
    rig.advance(1)
    rig.binary(sid, PIR, True)
    if hold:
        rig.binary(sid, PRESENCE, True)
    rig.advance(3)


def _first_on(rig, t):
    if isinstance(rig, H.Dls2Rig):
        rig.advance(2)
        on = [cmd for cmd in rig.commands(t, delivered=True) if cmd.value > 0]
        assert on and on[0].time.timestamp() <= t + 2, "entry did not start the light within 2 s"
    _edge(rig, t, "on")


def _dark(rig, room=ROOM):
    if isinstance(rig, H.Dls2Rig):
        assert rig.level() == 0, f"{room} lit without a qualifying on source"
        assert not any(cmd.value > 0 for cmd in rig.commands()), f"{room} received an unqualified light-on command"
    assert not rig.people(room)
    assert not [edge for edge in rig.edges(room) if edge.kind == "on"]


def _replay_edges(rig, expected, room=ROOM):
    seen = _edges(rig, room)
    assert len(seen) == len(expected), f"{room} published {len(seen)} edges, expected {len(expected)}"
    for (seen_time, seen_kind), (expected_time, expected_kind) in zip(seen, expected):
        assert seen_kind == expected_kind
        assert 0 <= seen_time - expected_time <= 0.5


def test_j01_night_pir_on_2s(target, rig_factory):
    rig = rig_factory(target, H.clock(1, 59))
    rig.at(H.clock(2))
    _dark(rig)
    t = rig.t
    rig.binary(SENSOR, PIR, True)
    _first_on(rig, t)


def test_j02_day_pir_on_2s(target, rig_factory):
    rig = rig_factory(target, H.clock(14, 59))
    rig.at(H.clock(15))
    t = rig.t
    rig.binary(SENSOR, PIR, True)
    _first_on(rig, t)
    assert rig.people() and rig.reason() == "pir"
    rig.binary(SENSOR, PRESENCE, True)
    rig.binary(SENSOR, PIR, False)
    assert rig.people() and rig.reason() == "presence"


def test_j03_radar_static_never_on(target, rig_factory):
    rig = rig_factory(target, H.clock(0))
    for hour in range(24):
        rig.at(H.clock(hour))
        for entity in (PRESENCE, "static_presence", "tracking_presence", "mmwave_presence"):
            rig.binary(SENSOR, entity, True)
        rig.advance(60, step=10)
        _dark(rig)
        for entity in (PRESENCE, "static_presence", "tracking_presence", "mmwave_presence"):
            rig.binary(SENSOR, entity, False)


def test_j03_replay_first_on_is_2324_pir(target, rig_factory):
    start = H.local_dt(2026, 12, 2, 23)
    end = H.local_dt(2026, 12, 2, 23, 25)
    initial, rows = H.replay(start, end)
    expected = H.replay_edges(initial, rows)
    assert len(expected) == 1 and expected[0][1] == "on"
    t, _ = expected[0]
    assert datetime.fromtimestamp(t, H.HOME_TZ).strftime("%H:%M") == "23:24"
    ghost = rig_factory(target, start, states={SENSOR: initial})
    ghost.replay(row for row in rows if row.epoch < t)
    _dark(ghost)
    ghost.replay(row for row in rows if row.epoch >= t)
    if isinstance(ghost, H.Dls2Rig):
        ghost.advance(1)
        assert any(cmd.value > 0 and cmd.time.timestamp() <= t + 2
                   for cmd in ghost.commands(t, delivered=True)), "recorded PIR did not start the light"
    _replay_edges(ghost, expected)


def test_j03_replay_latched_night_stays_dark(target, rig_factory):
    # Start during the recorded latch and replay a night span without PIR.
    start = H.local_dt(2026, 12, 3, 0, 30)
    end = H.local_dt(2026, 12, 3, 4, 30)
    initial, rows = H.replay(start, end)
    assert initial[PRESENCE] is True and initial[PIR] is False
    assert not any(row.entity == PIR and row.value for row in rows)
    latched = rig_factory(target, start, states={SENSOR: initial})
    latched.replay(rows)
    latched.at(end)
    _dark(latched)


def test_j04_napper_presence_holds_hours(target, rig_factory):
    rig = rig_factory(target, H.clock(13, 59, 59))
    _lit(rig)
    rig.binary(SENSOR, PIR, False)
    still = rig.t
    for minutes in (0, 30, 60, 120, 180, 245, 300):
        rig.at(still + minutes * 60)
        assert rig.people(), f"still sitter dropped after {minutes} min of presence"
        if isinstance(rig, H.Dls2Rig):
            assert rig.level() == LEVEL
    assert not [edge for edge in rig.edges() if edge.t >= still]
    assert rig.reason() == "presence"


@pytest.mark.parametrize("night", [2, 3])
def test_j05_bedroom_replay_follows_sensor(target, rig_factory, night):
    hours = {2: (22, 38, 7, 30), 3: (22, 40, 8, 4)}
    hour, minute, end_hour, end_minute = hours[night]
    start = H.local_dt(2026, 12, night, hour, minute)
    end = H.local_dt(2026, 12, night + 1, end_hour, end_minute)
    sid, room = "bedroom_epp", "upstairs"
    initial, rows = H.replay(start, end, sid)
    expected = H.replay_edges(initial, rows)
    assert {"on", "release"} == {kind for _, kind in expected}
    doc = H.house(room=room, sensors={sid: H.sensor(sid)})
    rig = rig_factory(target, start, document=doc, states={sid: initial})
    rig.replay(rows)
    _replay_edges(rig, expected, room)


@pytest.mark.parametrize("pulse", [False, True], ids=["clear", "one-sample-clear"])
def test_j06_release_when_both_false(target, rig_factory, pulse):
    rig = rig_factory(target, H.clock(14))
    _lit(rig)
    rig.binary(SENSOR, PIR, False)
    assert rig.people(), "PIR clear alone released a present room"
    t = rig.t
    rig.binary(SENSOR, PRESENCE, False)
    if pulse:
        rig.advance(1)
        rig.binary(SENSOR, PRESENCE, True)
    if isinstance(rig, H.Dls2Rig):
        rig.at(t + H.OFF_DELAY - 1)
        assert rig.level() == LEVEL, "light dropped before the off delay"
        rig.at(t + H.OFF_DELAY + 1)
        assert any(cmd.value == 0 for cmd in rig.commands(t)), "off delay did not lead to vacancy fade"
    assert not rig.people(), "presence-only re-rise cancelled the release"
    _edge(rig, t, "release")


@pytest.mark.parametrize("phase", ["at-target", "below-target", "vacancy-fade", "100s-after-fade"])
def test_j06_gradual_return(rig_factory, phase):
    doc = H.house(lifx=True)
    if phase == "below-target":
        doc["profiles"]["judge"]["fade_in"] = "20s"
    rig = rig_factory("dls2", H.clock(14), document=doc)
    _lit(rig)
    rig.binary(SENSOR, PIR, False)
    rig.binary(SENSOR, PRESENCE, False)
    if phase in ("vacancy-fade", "100s-after-fade"):
        rig.advance(H.OFF_DELAY + 1)
        fades = [cmd for cmd in rig.commands(delivered=True) if cmd.value == 0]
        assert fades, "no vacancy fade after the off delay"
        if phase == "100s-after-fade":
            fade_end = fades[0].time.timestamp() + fades[0].fade_ms / 1000
            rig.at(fade_end + 100)
        else:
            rig.advance(10)
    else:
        rig.advance(1)
    before = rig.level()
    t = rig.t
    rig.binary(SENSOR, PIR, True)
    rig.binary(SENSOR, PRESENCE, True)
    rig.advance(2)
    cmds = rig.commands(t)
    if phase == "at-target":
        assert before == LEVEL
        assert cmds == [], "return sent a redundant command to an at-target light"
    else:
        assert before < LEVEL
        assert [(cmd.value, cmd.fade_ms, bool(cmd.priority)) for cmd in cmds] == [(LEVEL, 30_000, False)]
        rig.advance(30)
        assert rig.level() == LEVEL
    assert rig.people()
    _edge(rig, t, "on")


def test_j07_pir_only_cat_burst(target, rig_factory):
    start = H.local_dt(2026, 12, 3, 23, 30)
    end = H.local_dt(2026, 12, 4, 2, 10)
    initial, rows = H.replay(start, end)
    expected = H.replay_edges(initial, rows)
    assert sum(kind == "on" for _, kind in expected) >= 5
    doc = H.house()
    doc["profiles"]["judge"]["night_glide_from"] = "23:30"
    rig = rig_factory(target, start, document=doc, states={SENSOR: initial})
    rig.replay(rows)
    rig.at(end)
    if isinstance(rig, H.Dls2Rig):
        last_release = float("-inf")
        for t, kind in expected:
            if kind == "release":
                last_release = t
            # When an earlier vacancy fade has finished, the new rise must
            # start a dark light. Otherwise the occupancy edge is sufficient.
            elif t >= last_release + 61:
                assert any(
                    cmd.value > 0 and cmd.time.timestamp() <= t + 2
                    for cmd in rig.commands(t, delivered=True)
                ), "cat PIR did not start a dark light within 2 s"
        assert rig.level() == 0, "light did not go off after the last cat burst"
    _replay_edges(rig, expected)


def test_j07_scripted_pir_only_bursts(target, rig_factory):
    # The capture also reports occupancy highs. Use separate scripted PIR-only
    # bursts at the five times named in the table, with presence held False.
    times = [H.clock(23, 40), H.clock(23, 43)] + [
        H.local_dt(2026, 12, 4, hour, minute)
        for hour, minute in ((1, 36), (2, 0), (2, 1))
    ]
    doc = H.house()
    doc["profiles"]["judge"]["night_glide_from"] = "23:30"
    rig = rig_factory(target, H.clock(23, 30), document=doc)
    for when in times:
        rig.at(when)
        rise = rig.t
        rig.binary(SENSOR, PIR, True)
        _first_on(rig, rise)
        rig.at(rise + 5)
        rig.binary(SENSOR, PIR, False)
        _edge(rig, rise + 5, "release")
        if isinstance(rig, H.Dls2Rig):
            rig.at(rise + 34)
            assert rig.level() == LEVEL
            rig.at(rise + 36, step=1)
            assert any(cmd.value == 0 for cmd in rig.commands(rise + 35))
            # The later 02:01 burst can arrive as the 30 s vacancy fade ends.


def test_j08_ghost_after_real_period_stays_lit(target, rig_factory):
    start = H.local_dt(2026, 12, 2, 23)
    end = H.local_dt(2026, 12, 3, 21, 45)
    initial, rows = H.replay(start, end)
    expected = H.replay_edges(initial, rows)
    assert expected and expected[0][1] == "on"
    rig = rig_factory(target, start, states={SENSOR: initial})
    for check in (H.local_dt(2026, 12, 3, 0, 30), H.local_dt(2026, 12, 3, 12), end):
        rig.replay(row for row in rows if rig.t <= row.epoch <= check.timestamp())
        rig.at(check)
        assert rig.people(), "a real lit period ended despite asserted presence"
        if isinstance(rig, H.Dls2Rig):
            assert rig.level() == LEVEL
    _replay_edges(rig, expected)


@pytest.mark.parametrize("inventory", [True, None], ids=["latched-ghost", "up-before-inventory"])
def test_j09_reconnect_latched_ghost_no_on(target, rig_factory, inventory):
    rig = rig_factory(target, H.clock(14))
    rig.advance(5)
    rig.down(SENSOR)
    rig.advance(2)
    if inventory:
        rig.connect(SENSOR, {PRESENCE: True, "static_presence": True, PIR: False})
    else:
        rig.connect(SENSOR, {PIR: True, PRESENCE: True}, entities=None)
    rig.advance(75)
    # Prove baseline suppression while still accepting the next real transition.
    _dark(rig)
    rig.binary(SENSOR, PIR, False)
    t = rig.t
    rig.binary(SENSOR, PIR, True)
    _first_on(rig, t)


@pytest.mark.parametrize("fault", ["link", "unknown"])
@pytest.mark.parametrize("recover_after", [120, 600])
def test_j10_sensor_down_grace_then_fallback(target, rig_factory, fault, recover_after):
    doc = H.house(hours="18:00..22:00")
    rig = rig_factory(target, H.clock(14), document=doc)
    _lit(rig)
    rig.binary(SENSOR, PIR, False)
    dropped = rig.t
    if fault == "link":
        rig.down(SENSOR)
    else:
        rig.binary(SENSOR, PRESENCE, None)
    rig.at(dropped + min(recover_after, 179))
    assert rig.people(), "the lit room did not survive the 3 min grace"
    grace_reason = rig.reason()
    if isinstance(rig, H.Dls2Rig):
        assert rig.level() == LEVEL
    if recover_after == 600:
        rig.at(dropped + 180)
        if isinstance(rig, H.CoreRig):
            assert rig.mode() == "fallback"
        if isinstance(rig, H.Dls2Rig):
            rig.advance(60)
            assert rig.level() == 0, "after 3 min the known outside-hours schedule must take over"
        assert [(e.t, e.kind) for e in rig.edges() if e.kind == "to_fallback"] == [
            (dropped + 180, "to_fallback")
        ]
    else:
        assert not [e for e in rig.edges() if e.kind == "to_fallback"]
    rig.at(dropped + recover_after)
    if fault == "link":
        rig.connect(SENSOR, {PIR: False, PRESENCE: True})
    else:
        rig.binary(SENSOR, PRESENCE, True)
    if recover_after == 120:
        assert rig.people(), "healthy sensor failed to resume its pre-drop hold"
        assert rig.reason() == "presence"
    else:
        assert any(e.t == dropped + recover_after and e.kind == "to_sensor" for e in rig.edges())
        if isinstance(rig, H.CoreRig):
            assert rig.mode() == "sensor"
        if isinstance(rig, H.Dls2Rig):
            assert rig.level() == 0 and not rig.people(), "dark recovery needs a new PIR edge"
    assert grace_reason == ("link_down" if fault == "link" else "unknown")
    assert not any("presence_sensor_down" in a for a in rig.alerts())


@pytest.mark.parametrize("start_level", [0, LEVEL])
def test_j10_no_hours_leaves_light_alone(rig_factory, start_level):
    sid, room = "laundry_ep1", "laundry"
    doc = H.house(room=room, sensors={sid: H.sensor(sid, "nopos", "pir", "mmwave")})
    doc["rooms"][room]["robot"] = {"name": "Laundry", "dark": 18, "level": 35}
    doc["rooms"][room]["dls_key"] = "Laundry"
    doc["scenes"] = {"Laundry": {"rooms": [room], "Low": {LIGHT: 25}}}
    states = {sid: {"pir": False, "mmwave": start_level > 0}}
    rig = rig_factory("dls2", H.clock(20), document=doc, states=states, levels={LIGHT: start_level})
    rig.advance(4)
    dropped = rig.t
    rig.down(sid)
    rig.advance(181, step=10)
    rig.inject(RobotEvent(room, True))
    rig.advance(2 * 3600 + 60, step=30)
    assert rig.commands(dropped) == [], "without hours, sensor loss and robot may not change this light"
    assert rig.level() == start_level
    rig.inject(SceneEvent("Laundry", "Low"))
    rig.advance(4)
    assert rig.level() == 25, "manual keypad scene must still work in fallback"
    assert any(e.kind == "to_fallback" and e.t == dropped + 180 for e in rig.edges(room)), (
        "no-hours room did not publish fallback at 3 min"
    )


def test_j10_fused_room_uses_healthy_sensor(target, rig_factory):
    other = "second_epp"
    doc = H.house(hours="18:00..22:00", sensors={SENSOR: H.sensor(), other: H.sensor(other)})
    rig = rig_factory(target, H.clock(14), document=doc)
    _lit(rig)
    rig.binary(SENSOR, PIR, False)
    rig.binary(other, PRESENCE, True)
    rig.down(SENSOR)
    rig.advance(240, step=10)
    assert rig.people(), "a healthy second sensor kept seeing the person"
    assert not any(edge.kind == "to_fallback" for edge in rig.edges())
    release = rig.t
    rig.binary(other, PRESENCE, False)
    _edge(rig, release, "release")
    rig.binary(other, PIR, True)
    _edge(rig, rig.t, "on")
    rig.down(other)
    start = rig.t
    rig.advance(180)
    assert any(e.kind == "to_fallback" and e.t == start + 180 for e in rig.edges())

@pytest.mark.parametrize("sensor_class", ["xy", "nopos-nopir"])
@pytest.mark.parametrize("lit", [False, True], ids=["vacant", "lit"])
def test_j11_missing_declared_entity_is_down(target, rig_factory, sensor_class, lit):
    pir = PIR if sensor_class == "xy" else None
    doc = H.house(sensors={SENSOR: H.sensor(sensor_class=sensor_class, pir=pir)})
    initial = {} if pir is None else {pir: False}
    rig = rig_factory(
        target, H.clock(2), document=doc,
        states={SENSOR: {**initial, PRESENCE: lit}},
        levels={LIGHT: LEVEL} if lit else {},
    )
    rig.advance(5)
    start = rig.t
    rig.connect(SENSOR, {**initial, "tracking_presence": True}, entities=set(initial) | {"tracking_presence"})
    if pir is not None:
        rig.binary(SENSOR, PIR, True)
        rig.binary(SENSOR, PIR, False)
    if lit:
        assert not any(e.kind == "release" and e.t >= start for e in rig.edges())
        if isinstance(rig, H.Dls2Rig):
            assert rig.level() == LEVEL
    else:
        _dark(rig)

    capability = f"presence_capability_missing{{sensor={SENSOR}}}"
    down = f"presence_sensor_down{{sensor={SENSOR}}}"
    assert {capability, down} <= rig.alerts(), "missing entity did not mark the sensor down"
    before = list(rig.edges())
    # These are read-only scrapes at one clock instant. The down grace still
    # has to expire at the original deadline after the scrapes.
    if isinstance(rig, H.Dls2Rig):
        samples = [rig.scrape_metrics() for _ in range(100)]
        assert all(sample == samples[0] for sample in samples)
        assert str(samples[0]).count(capability) == 1
    else:
        assert all({capability, down} <= rig.alerts() for _ in range(100))
    assert rig.edges() == before
    rig.at(start + 180)
    assert any(e.kind == "to_fallback" and e.t == start + 180 for e in rig.edges())
    if isinstance(rig, H.Dls2Rig):
        assert rig.alert_changes.count((capability, True)) == 1
    rig.connect(SENSOR, {**initial, PRESENCE: False, "tracking_presence": True})
    if isinstance(rig, H.Dls2Rig):
        rig.advance(60)
        assert rig.level() == 0, "tracking presence held the light with both declared roles clear"
    assert not rig.people(), "tracking presence held a room with all declared roles clear"
    assert not {capability, down} & rig.alerts()


@pytest.mark.parametrize("present", [False, True], ids=["clear-on-return", "present-on-return"])
def test_j11_down_vacant_uses_hours_only_after_grace(rig_factory, present):
    doc = H.house(hours="01:00..03:00")
    rig = rig_factory("dls2", H.clock(2), document=doc)
    rig.advance(1)
    t = rig.t
    rig.down(SENSOR)
    rig.at(t + 179)
    _dark(rig)
    rig.at(t + 180)
    rig.advance(5)
    assert rig.level() == LEVEL, "vacant dropped room did not turn on during fallback hours"
    assert any(e.kind == "to_fallback" and e.t == t + 180 for e in rig.edges())
    assert f"presence_sensor_down{{sensor={SENSOR}}}" in rig.alerts()
    assert not any("sensors unavailable" in message.lower() for message in rig.alerts())
    t = rig.t
    rig.connect(SENSOR, {PIR: False, PRESENCE: present})
    rig.advance(60)
    assert rig.level() == (LEVEL if present else 0), "recovering sensor did not take over from lit schedule"
    assert rig.people() is present
    assert not [e for e in rig.edges() if e.kind == "on" and e.t >= t]


@pytest.mark.parametrize(
    ("start", "end", "lit"),
    [
        (H.local_dt(2026, 11, 1, 1, 59, 40), H.local_dt(2026, 11, 1, 1, 1, fold=1), True),
        (H.clock(23, 59), H.local_dt(2026, 12, 4, 0, 1), True),
        (H.clock(6, 59), H.clock(7, 1), False),
        (H.clock(22, 59), H.clock(23, 1), False),
    ],
    ids=["dst-fold", "midnight", "07-boundary", "23-boundary"],
)
def test_j12_dst_and_midnight(target, rig_factory, start, end, lit):
    rig = rig_factory(target, start, states={SENSOR: {PIR: False, PRESENCE: True}},
                      levels={LIGHT: LEVEL} if lit else {})
    rig.at(end)
    assert rig.people() is lit
    assert not rig.edges(), "time-of-day change produced a sensor edge"
    if isinstance(rig, H.Dls2Rig):
        assert rig.level() == (LEVEL if lit else 0)


@pytest.mark.parametrize("trigger", ["pir", "presence", "unknown"])
def test_j13_nopos_generic(target, rig_factory, trigger):
    sid, room = "utility_sensor", "workshop"
    doc = H.house(room=room, sensors={sid: H.sensor(sid, "nopos", "pir", "present")})
    rig = rig_factory(target, H.clock(14), document=doc)
    rig.advance(1)
    entity = "pir" if trigger == "pir" else "present"
    if trigger == "unknown":
        rig.binary(sid, entity, None)
    t = rig.t
    rig.binary(sid, entity, True)
    if trigger == "unknown":
        rig.advance(2)
        _dark(rig, room)
        # Recovery to a high baseline must not poison the next true rise.
        rig.binary(sid, entity, False)
        rig.advance(1)
        t = rig.t
        rig.binary(sid, entity, True)
    if isinstance(rig, H.Dls2Rig):
        rig.advance(2)
        assert rig.level() > 0, f"nopos {trigger} input did not light a dark room on its real rise"
    assert rig.people(room)
    _edge(rig, t, "on", room)
    rig.advance(1)
    t = rig.t
    rig.binary(sid, entity, False)
    _edge(rig, t, "release", room)
    if isinstance(rig, H.Dls2Rig):
        rig.advance(H.OFF_DELAY + 31)
        assert rig.level() == 0


def test_j13_nopos_without_pir(target, rig_factory):
    doc = H.house(sensors={SENSOR: H.sensor(sensor_class="nopos-nopir", pir=None)})
    rig = rig_factory(target, H.clock(14), document=doc, states={SENSOR: {PRESENCE: True}})
    _dark(rig)
    rig.advance(1)
    rig.binary(SENSOR, PRESENCE, False)
    rig.advance(1)
    t = rig.t
    rig.binary(SENSOR, PRESENCE, True)
    _first_on(rig, t)
    rig.advance(1)
    rig.binary(SENSOR, PRESENCE, False)
    _edge(rig, rig.t, "release")


REMOVED_KEYS = {
    "on_evidence": {"agree_window": "5s"},
    "agree_window": "5s", "night_gate": "60s",
    "sensor_night": {"from": "23:00", "to": "07:00", "stuck": "10m"},
    "stuck": "10m", "night_pir": "ignore", "evidence": ["pir"], "static_trust": "5m", "track": "tracking",
    "entry_zones": [], "day_on": {}, "probe": {}, "unconfirmed_max": "5s", "still_max": "15m",
    "mask_dwell": "3s", "exit_grace_s": "30s",
    "night": {}, "frame_ms": 100, "jump_max_m": 1, "pir_pair_s": 2, "confirm_travel_m": 1,
    "reacq_radius_m": 1, "handoff_s": 2, "moving_min_m": 1, "move_window_s": 8,
    "no_evidence_grace_s": 10, "position_missing_s": 10, "long_hold_alert": "3h",
    "static": "static_presence", "targets": [], "ghost_masks": [],
    "uncertain_off": "60m", "outdoor_lux": {"sensor": "station", "dark": 5, "bright": 30},
}


def _rejection(doc, key, *, sensor_key=False):
    try:
        config = load_config_dict(doc, location=H.LOCATION)
    except ConfigError as exc:
        diagnostics = [str(exc)]
    else:
        # Scoped refusal is allowed by 3.2. It still needs a specific diagnostic.
        diagnostics = config.alerts
        assert ROOM not in config.rooms, f"loader accepted {key!r} in a live room: {diagnostics}"
        if sensor_key:
            assert SENSOR not in config.sensors
    assert any(
        re.search(rf"\b{re.escape(key)}\b", message, re.IGNORECASE) and "removed" in message.lower()
        for message in diagnostics
    ), f"loader did not identify removed key {key!r}: {diagnostics}"


@pytest.mark.parametrize("key", REMOVED_KEYS)
@pytest.mark.parametrize("level", ["root", "sensor", "room", "profile"])
def test_j14_removed_keys_rejected(level, key):
    doc = H.house()
    if not H.NATIVE_CORE:
        doc = H.baseline_document(doc)
    blocks = {"root": doc, "sensor": doc["sensors"][SENSOR],
              "room": doc["rooms"][ROOM], "profile": doc["profiles"]["judge"]}
    blocks[level][key] = REMOVED_KEYS[key]
    _rejection(doc, key, sensor_key=level == "sensor")


@pytest.mark.parametrize(
    ("section", "key", "value"),
    [("daylight", "lux", SENSOR), ("robot", "lux", SENSOR), ("lights", "enabled", False),
     ("root", "presence", {"frame_ms": 100}), ("room", "presence", {"ghost_masks": []}),
     ("profile", "presence", {"ghost_masks": []})],
    ids=["daylight.lux", "robot.lux", "light.enabled", "presence", "room.presence", "profile.presence"],
)
def test_j14_removed_context_keys_rejected(section, key, value):
    doc = H.house()
    if not H.NATIVE_CORE:
        doc = H.baseline_document(doc)
    room = doc["rooms"][ROOM]
    if section == "root":
        doc[key] = value
    elif section == "room":
        room[key] = value
    elif section == "profile":
        doc["profiles"]["judge"][key] = value
    elif section == "lights":
        room[section] = [{"id": LIGHT, key: value}]
    else:
        room[section] = {"dark": 2, key: value}
        room[section].update({"bright": 12} if section == "daylight" else {"name": "Workshop", "level": 35})
    _rejection(doc, key)


@pytest.mark.parametrize("container", ["sensors", "rooms"])
def test_j14_bad_container_reports_config_error(container):
    doc = H.house()
    doc[container] = ["malformed"]
    try:
        load_config_dict(doc, location=H.LOCATION)
    except ConfigError as exc:
        assert container in str(exc)
    except (AttributeError, TypeError) as exc:
        pytest.fail(f"{container} list caused {type(exc).__name__} instead of a configuration error", pytrace=False)
    else:
        pytest.fail(f"loader accepted a list for {container}", pytrace=False)


@pytest.mark.parametrize("problem", ["class", "host"])
def test_j14_invalid_declaration_refuses_room_only(problem):
    doc = H.house()
    doc["sensors"]["good"] = H.sensor("good")
    doc["rooms"]["good_room"] = {"profile": "judge", "source": "sensor", "lights": [102], "sensors": ["good"]}
    if problem == "class":
        doc["sensors"][SENSOR].pop("class")
    else:
        doc["sensors"]["duplicate"] = H.sensor("duplicate")
        doc["sensors"]["duplicate"]["host"] = doc["sensors"][SENSOR]["host"]
        doc["rooms"]["duplicate_room"] = {**doc["rooms"][ROOM], "sensors": ["duplicate"], "lights": [103]}
    if not H.NATIVE_CORE:
        doc = H.baseline_document(doc)
    try:
        config = load_config_dict(doc, location=H.LOCATION)
    except ConfigError as exc:
        assert problem == "host" and "host" in str(exc).lower()
        return
    assert "good_room" in config.rooms
    if problem == "class":
        assert SENSOR not in config.sensors and ROOM not in config.rooms
    else:
        assert len({SENSOR, "duplicate"} & config.sensors.keys()) <= 1
        assert len({ROOM, "duplicate_room"} & config.rooms.keys()) <= 1
    assert any(problem in message and ("duplicate" in message or SENSOR in message) for message in config.alerts)


def test_j14_sensor_room_may_omit_hours():
    doc = H.house()
    if not H.NATIVE_CORE:
        doc = H.baseline_document(doc)
    config = load_config_dict(doc, location=H.LOCATION)
    assert ROOM in config.rooms, f"valid sensor room without hours was refused: {config.alerts}"
    assert config.rooms[ROOM].hours is None


@pytest.mark.parametrize(
    "name", ["DLS2_TRACK_DISTANCE_M", "DLS2_TRACK_WINDOW_S", "UNKNOWN_DEGRADED_SEC", "DEGRADED_VACANT_AFTER"],
)
def test_j14_removed_environment_setting_is_logged_and_ignored(name, caplog, monkeypatch):
    from dls2rt.runtime import Runtime

    monkeypatch.setenv(name, "not-a-number")
    with caplog.at_level("INFO"):
        try:
            Runtime.from_env(notify=lambda *args: None)
        except ValueError as exc:
            pytest.fail(f"{name} was parsed instead of ignored: {exc}", pytrace=False)
    assert any(name in rec.message and "removed" in rec.message.lower() for rec in caplog.records), (
        f"runtime did not log {name} as removed"
    )

@pytest.mark.parametrize(
    ("level", "present"),
    [(LEVEL, True), (LEVEL, False), (0, True)],
    ids=["lit-present", "lit-vacant", "dark-present"],
)
def test_j16_startup_reads_real_state(rig_factory, level, present):
    rig = rig_factory("dls2", H.clock(14), levels={LIGHT: level}, states={SENSOR: {PIR: False, PRESENCE: present}})
    rig.advance(60)
    if level and present:
        assert rig.level() == level and rig.people(), "a lit, present room failed to continue its lit period"
        assert rig.reason() == "presence"
        assert not _edges(rig), "continuation after SNAP is not a fresh PIR edge"
    elif level:
        assert rig.level() == 0 and not rig.people(), "startup did not fade the vacant lit room off"
        assert any(cmd.value == 0 and cmd.fade_ms == 30_000 for cmd in rig.commands())
    else:
        _dark(rig)
        t = rig.t
        rig.binary(SENSOR, PIR, True)
        _first_on(rig, t)


def test_j16_restart_uses_snap_over_prior_lit_period(rig_factory):
    rig = rig_factory("dls2", H.clock(14), persist=True)
    _lit(rig)
    assert rig.level() == LEVEL
    rig.binary(SENSOR, PIR, False)
    t = rig.t
    # Lamps lost power while the brain was down. A persisted visit must not
    # re-light them when physical state disagrees and radar is still high.
    rig.restart(levels={LIGHT: 0}, states={SENSOR: {PIR: False, PRESENCE: True}})
    rig.advance(60)
    assert rig.level() == 0 and not rig.people(), "saved visit overrode a dark physical SNAP"
    assert not any(cmd.value > 0 for cmd in rig.commands(t))


@pytest.mark.parametrize("present", [False, True], ids=["vacant", "present"])
def test_j16_sensor_connects_after_snap(rig_factory, present):
    doc = H.house()
    doc["profiles"]["judge"]["off_delay"] = "20m"
    rig = rig_factory("dls2", H.clock(14), document=doc, states={}, levels={LIGHT: LEVEL})
    rig.advance(3)
    connected = rig.t
    assert rig.level() == LEVEL and not rig.commands(), "startup changed the light before the sensor reported"
    rig.connect(SENSOR, {PIR: False, PRESENCE: present})

    if present:
        rig.advance(20 * 60 + 35, step=10)
        assert rig.level() == LEVEL and rig.people() and rig.reason() == "presence"
        assert not rig.commands() and not _edges(rig), "continuing the lit period must not send a command or edge"
        assert not any(
            ev.room_id == ROOM and ev.state == "people" and ev.time.timestamp() < connected
            for ev in rig.brain.occupancy_events
        ), "startup continued the lit period before reading the late sensor"
    else:
        rig.advance(35)
        off = [cmd for cmd in rig.commands(connected, delivered=True) if cmd.value == 0]
        assert off and off[0].fade_ms == 30_000, "late clear baseline must start the 30 s vacancy fade"
        assert rig.level() == 0 and not rig.people(), "startup vacancy must fade off within 35 s of baseline"


@pytest.mark.parametrize("hold", ["hand", "scene"])
def test_j16_restart_after_off_delay_clears_hold_on_vacancy(rig_factory, hold):
    doc = H.house()
    doc["rooms"][ROOM]["dls_key"] = "Judge"
    held_level = 30
    doc["scenes"] = {"Judge": {"rooms": [ROOM], "Low": {LIGHT: held_level}}}
    rig = rig_factory("dls2", H.clock(14), document=doc, persist=True)
    _lit(rig)
    assert rig.level() == LEVEL
    if hold == "hand":
        rig.physical_report(LIGHT, held_level)
    else:
        rig.inject(SceneEvent("Judge", "Low"))
    rig.advance(5)
    rig.binary(SENSOR, PIR, False)
    released = rig.t
    rig.binary(SENSOR, PRESENCE, False)
    _edge(rig, released, "release")
    rig.advance(5)
    assert rig.level() == held_level and not rig.commands(released), "light must still be held in the off delay"

    boot = rig.now + timedelta(seconds=H.OFF_DELAY)
    restarted = boot.timestamp()
    rig.restart(levels={LIGHT: held_level}, states={SENSOR: CLEAR}, at=boot)
    rig.advance(35)
    off = [cmd for cmd in rig.commands(restarted, delivered=True) if cmd.value == 0]
    assert off and off[0].time == boot and off[0].fade_ms == 30_000, (
        f"expired {hold} hold blocked the restart vacancy fade"
    )
    assert rig.level() == 0 and rig.reason() == "vacant", "vacancy must finish with the light off"

    rig.advance(180, step=10)  # Wait out the vacancy restore window before a new visit.
    _lit(rig)
    assert rig.level() == LEVEL, f"{hold} hold survived vacancy and blocked the next visit's target"


def test_j16_never_connected_is_down_from_startup(rig_factory):
    doc = H.house(hours="14:00..16:00")
    rig = rig_factory("dls2", H.clock(14), document=doc, states={})
    started = rig.t
    initial_alerts = rig.alerts()
    rig.advance(179, step=10)
    _dark(rig)
    rig.advance(6)
    assert rig.level() == LEVEL, "sensor absent at boot did not start its 3 min grace at boot"
    assert f"presence_sensor_down{{sensor={SENSOR}}}" in initial_alerts
    assert any(e.kind == "to_fallback" and e.t == started + 180 for e in rig.edges())


@pytest.mark.parametrize(
    ("hour", "minute", "level"),
    [(6, 30, 8), (6, 55, 15), (9, 0, 0)],
    ids=["mid-ramp", "quiet-after-wake", "outside-window"],
)
def test_j16_late_start_wake_uses_clock_level(rig_factory, hour, minute, level):
    sid, room = "bedroom_epp", "upstairs"
    doc = H.house(room=room, sensors={sid: H.sensor(sid)}, wake=True, lifx=True)
    rig = rig_factory("dls2", H.clock(hour, minute), document=doc)
    rig.advance(2)
    assert rig.level() == level, f"late start at {hour:02}:{minute:02} did not come up at {level}%"
    if level:
        first = rig.commands(delivered=True)[0]
        assert first.value == level and first.fade_ms <= 1000, "startup replayed a missed wake fade"
    else:
        _dark(rig, room)
    if hour == 6 and minute == 55:
        rig.at(H.clock(6, 59, 59))
        assert rig.level() == 15
        rig.at(H.clock(7, 15, 1), step=1)
        assert rig.level() == 0, "late wake did not run its quiet end"


def test_j17_offline_light_back_in_line(rig_factory):
    doc = H.house(lifx=True)
    doc["rooms"][ROOM]["lights"] = [LIGHT, LIGHT + 1]
    doc["profiles"]["judge"].update(
        interp="step", curve=[["00:00", 40], ["14:01", LEVEL], ["20:00", 40]],
    )
    rig = rig_factory("dls2", H.clock(14), document=doc)
    _lit(rig)
    rig.binary(SENSOR, PIR, False)
    rig.advance(1)
    assert rig.level() == 40, "scripted occupied light must start at the old curve level"
    went_offline = rig.t
    rig.physical_report(LIGHT, None)
    rig.advance(300, step=5)
    # The peer shows drift is active and the target rose while the light was offline.
    assert rig.level(LIGHT + 1) > 40
    assert rig.commands(went_offline) == [] and rig.commands(went_offline, kind="CCT") == []
    returned = rig.t
    rig.physical_report(LIGHT, 100)
    rig.advance(2)
    assert [cmd.value for cmd in rig.commands(returned)] == [LEVEL], (
        "the report at 100% was treated as a hand or failed to converge to the room target immediately"
    )
    rig.advance(35)
    assert rig.level() == LEVEL


@pytest.mark.parametrize("source", ["room-lux", "fresh-weather", "missing-weather", "stale-weather"])
def test_j18_daylight_chain(rig_factory, source):
    from astral import Observer
    from astral.sun import elevation

    doc = H.house()
    doc["outdoor_estimate"] = {"dark": 0, "bright": 22_000}
    doc["rooms"][ROOM]["daylight"] = {"dark": 2, "bright": 12}
    doc["profiles"]["judge"]["daylight"] = True
    rig = rig_factory("dls2", H.clock(8, 30), document=doc)
    if source == "room-lux":
        rig.weather(rig.now, 140)
        rig.lux(7)
        expected = 30  # Room factor (12 - 7) / (12 - 2), on a 60% curve.
    elif source == "fresh-weather":
        rig.weather(rig.now, 140)
        expected = 18  # Outdoor factor (22,000 - 140 * 110) / 22,000.
    else:
        expected = None
    rig.advance(31)
    if source == "stale-weather":
        rig.weather(rig.now - timedelta(hours=5, minutes=59), 140)
        _walk_in_at_daylight_level(rig, 18, "sample before expiry")
        rig.binary(SENSOR, PIR, False)
        rig.binary(SENSOR, PRESENCE, False)
        rig.advance(210)  # Expire the weather sample and the vacancy-restore window.
        assert rig.level() == 0
    if expected is None:
        angle = elevation(Observer(40, -75), rig.now, with_refraction=False)
        assert 0 < angle < 20, "the test time must distinguish a sun factor from 0 and 1"
        expected = int(LEVEL * (1 - angle / 20) + 0.5)
    _walk_in_at_daylight_level(rig, expected, source)


def _walk_in_at_daylight_level(rig, expected, source):
    t = rig.t
    rig.binary(SENSOR, PIR, True)
    # Pair with actual presence here so old entry gating does not hide daylight behavior.
    rig.binary(SENSOR, PRESENCE, True)
    rig.advance(2)
    values = [cmd.value for cmd in rig.commands(t, delivered=True) if cmd.value > 0]
    assert values and values[0] == pytest.approx(expected, abs=1), f"{source} should yield {expected}%: {values}"


def test_j19_arrival_forces_home_15m(rig_factory):
    doc = H.house()
    doc["rooms"][ROOM]["arrival"] = True
    doc["rooms"]["scheduled"] = {
        "profile": "judge", "owner": "brain", "source": "assumed", "hours": "18:00..23:00",
        "lights": [LIGHT + 1],
    }
    rig = rig_factory("dls2", H.clock(20), document=doc, home=False)
    rig.advance(6 * 60, step=10)
    assert rig.level() == rig.level(LIGHT + 1) == 0
    arrived = rig.t
    rig.inject(ArrivalTriggerEvent())
    rig.advance(5)
    assert rig.level() == LEVEL, "after-dark arrival did not light the arrival room"
    assert rig.level(LIGHT + 1) == LEVEL, "arrival did not turn household Home"
    for elapsed in (60, 300, 600, 899):
        rig.at(arrived + elapsed)
        rig.inject(PhoneEvent("phone", False))
        assert rig.level(LIGHT + 1) == LEVEL, f"phone Away took over after {elapsed}s inside forced Home"
    rig.at(arrived + 21 * 60 + 1, step=1)
    assert any(
        cmd.value == 0 and cmd.time.timestamp() <= arrived + 20 * 60
        for cmd in rig.commands(arrived + 15 * 60, lid=LIGHT + 1)
    ), "the assumed room did not begin fading by the end of any normal Away debounce"
    assert rig.level(LIGHT + 1) == 0, "phone Away did not take over after forced Home and normal debounce"


@pytest.mark.parametrize("walk_in", [False, True], ids=["quiet-at-wake", "quiet-at-07"])
def test_j20_wake_quiet_end(rig_factory, walk_in):
    sid, room = "bedroom_epp", "upstairs"
    doc = H.house(room=room, sensors={sid: H.sensor(sid)}, wake=True, lifx=True)
    doc["profiles"]["judge"].update(curve=[["00:00", 15], ["12:00", 15]], off_delay="20s")
    rig = rig_factory("dls2", H.clock(6, 14), document=doc)
    rig.at(H.clock(6, 45), step=5)
    assert rig.level() == 15
    if walk_in:
        rig.at(H.clock(6, 50))
        rig.binary(sid, PIR, True)
        rig.binary(sid, PRESENCE, True)
        rig.at(H.clock(6, 59, 40))
        rig.binary(sid, PIR, False)
        rig.binary(sid, PRESENCE, False)
    fade = H.clock(7, 15 if walk_in else 0).timestamp()
    rig.at(fade - 1)
    assert rig.level() == 15, "wake ended before 15 minutes of vacancy"
    rig.at(fade + 3, step=1)
    assert any(cmd.value < 15 for cmd in rig.commands(fade, delivered=True)), "5 min wake fade did not start at quiet end"
    rig.at(fade + 150, step=5)
    assert 0 < rig.level() < 15, "wake fade did not progress gradually"
    rig.at(fade + 301, step=5)
    assert rig.level() == 0, "wake fade did not finish in 5 min"


def test_j21_fallback_entry_uses_same_step_away(rig_factory):
    doc = H.house(hours="14:00..16:00")
    scheduled_light = LIGHT + 1
    doc["rooms"]["scheduled"] = {
        "profile": "judge", "owner": "brain", "source": "assumed", "hours": "14:00..16:00",
        "lights": [scheduled_light],
    }
    rig = rig_factory("dls2", H.clock(14), document=doc)
    rig.advance(5)
    assert rig.level() == 0 and rig.level(scheduled_light) == LEVEL
    away = rig.t + 300  # The v8 Away debounce runs for five minutes.
    rig.inject(PhoneEvent("phone", False))
    rig.at(away - 180)  # The sensor grace expires on the same tick as the debounce.
    rig.down(SENSOR)
    rig.at(away - 1)
    assert rig.level(scheduled_light) == LEVEL
    assert not rig.commands() and not rig.edges(), "the room must stay dark during sensor grace"

    rig.at(away)
    assert any(cmd.value == 0 for cmd in rig.commands(away, lid=scheduled_light)), "house did not go Away on cue"
    assert any(edge.kind == "to_fallback" and edge.t == away for edge in rig.edges())
    rig.advance(35)
    assert not rig.commands(away), "fallback entry commanded a dark room using the previous Home state"
    assert rig.level() == 0 and not rig.people()
