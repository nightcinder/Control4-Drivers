"""Behavioral lighting, wake, sensor recovery and persistence for v4.4."""

from datetime import datetime, timedelta
import json

import pytest
import yaml

from dls.brain import PhoneEvent, SceneEvent
from dls.sender import Sender
from dls.state import PersistedState, RoomPersistedState, VolatileState
import judge_night_harness as H


BEDROOM = "upstairs"
BED_SENSOR = "bedroom_epp"
PRESENT = {H.PIR: False, H.PRESENCE: True}


def bedroom(*, curve=0, lifx=True):
    doc = H.house(room=BEDROOM, sensors={BED_SENSOR: H.sensor(BED_SENSOR)}, wake=True, lifx=lifx)
    doc["home_if_occupied"] = []
    doc["profiles"]["judge"].update(curve=[["00:00", curve], ["12:00", curve]], off_delay="20m")
    doc["scenes"] = {"Upstairs": {"rooms": [BEDROOM], "Off": {H.LIGHT: 0}}}
    return doc


def sleeper(rig_factory, *, level=0, curve=0, start=None, document=None):
    return rig_factory(
        "dls2", start or H.clock(6), document=document or bedroom(curve=curve),
        states={BED_SENSOR: PRESENT}, levels={H.LIGHT: level},
    )


def wake_commands(rig, since=float("-inf")):
    return [cmd for cmd in rig.commands(since, delivered=True) if cmd.transition == "wake"]


def test_j32_wake_occupied_only_clears_bedtime_off_hold(rig_factory):
    before_bed = H.clock(23) - timedelta(days=1, seconds=10)
    rig = sleeper(rig_factory, start=before_bed, level=10)
    rig.at(before_bed + timedelta(seconds=10))
    rig.inject(SceneEvent("Upstairs", "Off"))
    rig.at(H.clock(6, 14, 59), step=60)
    assert rig.level() == 0 and not wake_commands(rig)
    rig.at(H.clock(6, 15))
    rig.at(H.clock(6, 45), step=5)
    commands = wake_commands(rig)
    assert [cmd.value for cmd in commands] == list(range(1, 16)), "occupied sleeper did not get the wake ramp"
    assert all(cmd.fade_ms == 60_000 for cmd in commands)
    assert commands[-1].submitted + timedelta(milliseconds=commands[-1].fade_ms) == H.clock(6, 45)
    rig.advance(1)
    assert rig.level() == 15


def test_j32_wake_occupied_only_vacancy(rig_factory):
    rig = rig_factory("dls2", H.clock(6), document=bedroom())
    rig.at(H.clock(8), step=15)
    assert not rig.commands(delivered=True), "a vacant sensor room got a wake command"
    assert rig.level() == 0


def assert_wake_step_retried(rig, scheduled, target, fault, caplog):
    if fault == "busy":
        rig.actuator.busy_next(H.LIGHT)
        missed = rig.actuator.refused
    else:
        rig.actuator.ignore_commands(H.LIGHT, "SET")
        missed = rig.actuator.ignored

    rig.at(scheduled, step=1)
    assert [(c.kind, c.transition, c.value) for c in missed] == [("SET", "wake", target)]
    if fault == "busy":
        assert missed[0].result == "BUSY"
    rig.advance(1)
    alerts_after_ack = rig.alerts()
    rig.advance(3)
    if fault == "unconfirmed":
        assert not wake_commands(rig, scheduled.timestamp()), "retried before the 5 s confirm timeout"
    rig.advance(2)
    accepted = wake_commands(rig, scheduled.timestamp())
    retry = scheduled + timedelta(seconds=1 if fault == "busy" else 5)
    assert [(c.value, c.submitted) for c in accepted] == [(target, retry)], "the wake step was not retried"
    assert accepted[0].seq != missed[0].seq
    assert not any("refused" in line.lower() for line in (*alerts_after_ack, *rig.alerts(), caplog.text))


@pytest.mark.parametrize("fault", ["busy", "unconfirmed"])
def test_j32_occupied_wake_step_retries(rig_factory, fault, caplog):
    rig = sleeper(rig_factory, document=bedroom(lifx=False))
    first_step = H.clock(6, 16)
    rig.at(first_step - timedelta(seconds=1), step=5)
    assert rig.people(BEDROOM)
    assert_wake_step_retried(rig, first_step, 1, fault, caplog)
    rig.at(H.clock(6, 17))
    assert rig.level() == 1


def test_j32_unconfirmed_wake_step_does_not_retry_after_vacancy(rig_factory):
    doc = bedroom(lifx=False)
    doc["profiles"]["judge"].update(off_delay="1s", off_delay_night="1s")
    rig = sleeper(rig_factory, document=doc)
    first_step = H.clock(6, 16)
    rig.at(first_step - timedelta(seconds=1), step=5)
    rig.actuator.ignore_commands(H.LIGHT, "SET")
    rig.at(first_step)
    assert rig.people(BEDROOM)
    assert [(c.transition, c.value) for c in rig.actuator.ignored] == [("wake", 1)]

    rig.advance(1)
    rig.binary(BED_SENSOR, H.PRESENCE, False)
    rig.advance(1)
    assert any(e.room_id == BEDROOM and e.state == "vacant" and e.time == rig.now
               for e in rig.brain.occupancy_events)
    assert rig.level() == 0
    rig.at(first_step + timedelta(seconds=70), step=1)
    assert not [c for c in rig.commands(first_step.timestamp() + 1) if c.value > 0], (
        "a pending wake step was retried after the room became vacant"
    )
    assert rig.level() == 0


def test_j32_sender_does_not_retry_pending_wake_in_a_vacant_room():
    config = H.load_fixture(bedroom(lifx=False))
    sent = H.clock(6, 16)
    room = RoomPersistedState(occupancy="people", since=sent)
    sender = Sender(config, PersistedState(rooms={BEDROOM: room}), VolatileState(automation_enabled=True))
    commands = sender.send_level(config.lights_by_id[H.LIGHT], 1, "wake", sent)
    assert [(c.kind, c.value) for c in commands] == [("SET", 1)]

    # The device is still dark and has sent no confirmation. Change occupancy without
    # replacing the pending SET with a new vacancy command before the retry check.
    room.occupancy = "vacant"
    room.since = sent + timedelta(seconds=2)
    assert not sender.process_confirm_timeouts(sent + timedelta(seconds=4))
    assert not sender.process_confirm_timeouts(sent + timedelta(seconds=5)), (
        "a wake SET to 1% would turn on the light in the vacant room"
    )


@pytest.mark.parametrize("occupancy", ["people", "clearing"])
@pytest.mark.parametrize("fault", ["busy", "unconfirmed"])
def test_j32_early_end_zero_retries(rig_factory, occupancy, fault, caplog):
    rig = sleeper(rig_factory)
    away = occupancy == "people"
    release = H.clock(6, 30)
    if away:
        rig.at(release - timedelta(minutes=5), step=5)
        rig.inject(PhoneEvent("phone", False))
    rig.at(release - timedelta(seconds=5), step=5)
    if not away:
        rig.adapter.on_state(rig.host(BED_SENSOR), H.PRESENCE, False, None)
    rig.at(release)
    final_step = release + timedelta(minutes=4)
    rig.at(final_step - timedelta(seconds=5), step=5)
    assert rig.level() > 0
    assert [e.state for e in rig.brain.occupancy_events if e.room_id == BEDROOM][-1] == occupancy

    assert_wake_step_retried(rig, final_step, 0, fault, caplog)
    rig.at(release + timedelta(minutes=5))
    assert rig.level() == 0


@pytest.mark.parametrize("returns", [False, True], ids=["stays-vacant", "pir-return"])
def test_j32_wake_occupied_only_release_and_return(rig_factory, returns):
    rig = sleeper(rig_factory)
    rig.at(H.clock(6, 29, 55), step=5)
    at_release = rig.level()
    assert at_release == pytest.approx(8, abs=1), "the wake never reached the sleeper's clock level"
    release = H.clock(6, 30).timestamp()
    # Queue the reading before the 06:30 tick so it is processed with the scheduled wake step.
    rig.adapter.on_state(rig.host(BED_SENSOR), H.PRESENCE, False, None)
    rig.at(release)
    rig.advance(5)
    fade = rig.commands(release, delivered=True)
    assert fade and 0 < fade[0].value < at_release and fade[0].time.timestamp() <= release + 1
    if returns:
        rig.at(H.clock(6, 32, 55), step=5)
        t = H.clock(6, 33).timestamp()
        rig.adapter.on_state(rig.host(BED_SENSOR), H.PIR, True, None)
        rig.at(t)
        rig.advance(1)
        returned = rig.commands(t, delivered=True)
        assert [(c.value, c.fade_ms) for c in returned] == [(9, 30_000)]
        rig.at(H.clock(6, 45), step=5)
        assert rig.level() == 15
    else:
        rig.at(H.clock(6, 32, 30), step=5)
        assert 0 < rig.level() < at_release
        rig.at(H.clock(6, 35, 1), step=5)
        assert rig.level() == 0
        fade = rig.commands(release, delivered=True)
        assert all(a.value >= b.value for a, b in zip(fade, fade[1:]))
        last = fade[-1]
        assert last.value == 0 and last.submitted + timedelta(milliseconds=last.fade_ms) == H.clock(6, 35)


def test_j32_wake_occupied_only_walk_in_after_ramp(rig_factory):
    rig = rig_factory("dls2", H.clock(6), document=bedroom())
    rig.at(H.clock(6, 50), step=15)
    assert not rig.commands(delivered=True), "wake ran before the scripted walk-in"
    entry = rig.t
    rig.binary(BED_SENSOR, H.PIR, True)
    rig.advance(31)
    assert [(c.value, c.fade_ms) for c in rig.commands(entry, delivered=True)] == [(15, 30_000)]
    assert rig.level() == 15


def test_j32_wake_occupied_only_never_lowers_a_lit_room(rig_factory):
    rig = rig_factory("dls2", H.clock(6), document=bedroom(curve=10))
    rig.at(H.clock(6, 14))
    rig.binary(BED_SENSOR, H.PIR, True)
    rig.binary(BED_SENSOR, H.PRESENCE, True)
    rig.at(H.clock(6, 15), step=5)
    assert rig.level() == 10
    assert not wake_commands(rig)
    rig.at(H.clock(6, 34, 59), step=5)
    assert rig.level() == 10
    rig.at(H.clock(6, 45), step=1)
    assert rig.level() == 15, "the ramp did not take over after passing the current level"
    assert all(c.value >= 10 for c in rig.commands(delivered=True))
    assert [cmd.value for cmd in wake_commands(rig)] == list(range(11, 16))


def test_j32_wake_occupied_only_holds_then_drifts_to_curve(rig_factory):
    doc = bedroom()
    doc["profiles"]["judge"]["curve"] = [["00:00", 0], ["06:14", 0], ["07:45", 25], ["12:00", 25]]
    rig = sleeper(rig_factory, start=H.clock(6, 14, 55), document=doc)
    rig.at(H.clock(7, 44, 59), step=5)
    assert rig.level() == 15, "wake target did not hold until 07:45"
    end = H.clock(7, 45)
    rig.at(end)
    after = rig.commands(end.timestamp(), delivered=True)
    assert after and after[0].transition == "drift" and 15 < after[0].value < 25
    rig.at(H.clock(7, 50), step=5)
    assert rig.level() == 25


@pytest.mark.parametrize("occupied", [True, False], ids=["occupied-mid-ramp", "vacant-after-ramp"])
def test_j32_wake_occupied_only_restart_uses_live_presence(rig_factory, occupied):
    at = H.clock(6, 30 if occupied else 55)
    states = {BED_SENSOR: PRESENT if occupied else H.CLEAR}
    rig = rig_factory("dls2", at, document=bedroom(), states=states, persist=True)
    rig.advance(2)
    if occupied:
        assert [(c.value, c.fade_ms) for c in rig.commands(delivered=True)] == [(8, 1_000)]
        assert rig.level() == 8
    else:
        assert rig.level() == 0 and not rig.commands(delivered=True)


def test_j32_wake_occupied_only_away_ends_session(rig_factory):
    rig = rig_factory("dls2", H.clock(6), document=bedroom_daylight_house())
    rig.lux(0, BED_SENSOR)
    rig.at(H.clock(6, 10), step=5)
    rig.binary(BED_SENSOR, H.PIR, True)
    rig.binary(BED_SENSOR, H.PRESENCE, True)
    rig.binary(BED_SENSOR, H.PIR, False)
    rig.at(H.clock(6, 15), step=5)
    assert rig.level() == 10
    rig.at(H.clock(6, 35), step=5)
    rig.inject(PhoneEvent("phone", False))
    rig.at(H.clock(6, 39, 59), step=5)
    before = rig.level()
    assert before > 10, "the wake ramp must be above the shipped curve before Away"
    ended = H.clock(6, 40)
    rig.at(ended + timedelta(seconds=1), step=1)
    fade = wake_commands(rig, ended.timestamp())
    assert fade and fade[0].value < before
    rig.at(H.clock(6, 45), step=1)
    assert rig.level() == 0 and wake_commands(rig, ended.timestamp())[-1].value == 0
    rig.at(H.clock(6, 57), step=5)
    assert rig.people(BEDROOM)
    assert not rig.brain.occupancy.effectively_home()
    assert rig.level() == 10, "presence must restore the shipped curve while Away"
    assert not wake_commands(rig, H.clock(6, 45).timestamp())
    rig.inject(PhoneEvent("phone", True))
    rig.at(H.clock(7, 2), step=5)
    assert rig.level() == 10, "returning Home replayed the ended wake session"
    assert not wake_commands(rig, H.clock(6, 57).timestamp())


def test_j32_restart_after_saved_early_end_has_expired(rig_factory):
    rig = rig_factory("dls2", H.clock(6), document=bedroom(), states={BED_SENSOR: PRESENT}, persist=True)
    release = H.clock(6, 30)
    rig.at(release - timedelta(seconds=5), step=5)
    rig.adapter.on_state(rig.host(BED_SENSOR), H.PRESENCE, False, None)
    rig.at(release + timedelta(minutes=1), step=5)
    saved_room = json.loads(rig.state_path.read_text(encoding="utf-8"))["rooms"][BEDROOM]
    assert saved_room["occupancy"] == "clearing"
    assert datetime.fromisoformat(saved_room["wake_early_end_start"]) == release
    assert rig.level() > 0

    boot = H.clock(6, 36)
    rig.restart(levels={H.LIGHT: round(rig.level())}, states={BED_SENSOR: H.CLEAR}, at=boot, save=False)
    rig.advance(2)
    sent = rig.commands(boot.timestamp(), delivered=True)
    assert sent and sent[0].submitted == boot and sent[0].value == 0, "expired fade did not switch off at boot"
    assert rig.level() == 0
    # Occupancy-only reports do not open a new lit period on this sensor class.
    rig.binary(BED_SENSOR, H.PRESENCE, True)
    rig.at(H.clock(6, 45), step=5)
    assert not any(c.value > 0 for c in rig.commands(boot.timestamp()))
    assert not rig.people(BEDROOM) and rig.level() == 0


def start_clearing_wake_fade(rig):
    rig.at(H.clock(6, 29, 55), step=5)
    assert rig.people(BEDROOM) and rig.level() > 0
    rig.adapter.on_state(rig.host(BED_SENSOR), H.PRESENCE, False, None)
    rig.at(H.clock(6, 30))
    assert any(e.room_id == BEDROOM and e.state == "clearing" and e.time == rig.now
               for e in rig.brain.occupancy_events)


def test_j32_expired_early_end_retries_unconfirmed_boot_off(rig_factory):
    rig = rig_factory("dls2", H.clock(6), document=bedroom(), states={BED_SENSOR: PRESENT}, persist=True)
    start_clearing_wake_fade(rig)
    rig.at(H.clock(6, 32), step=5)
    saved_room = json.loads(rig.state_path.read_text(encoding="utf-8"))["rooms"][BEDROOM]
    assert saved_room["occupancy"] == "clearing"
    assert datetime.fromisoformat(saved_room["wake_early_end_start"]) == H.clock(6, 30)
    level_at_shutdown = round(rig.level())
    assert level_at_shutdown > 0

    boot = H.clock(6, 36)
    rig.actuator.ignore_commands(H.LIGHT, "SET")
    rig.restart(levels={H.LIGHT: level_at_shutdown}, states={BED_SENSOR: H.CLEAR}, at=boot, save=False)
    assert [(c.submitted, c.transition, c.value) for c in rig.actuator.ignored] == [(boot, "wake", 0)]
    assert rig.level() == level_at_shutdown

    rig.at(H.clock(6, 50), step=1)
    assert any(e.room_id == BEDROOM and e.state == "vacant" and e.time == rig.now
               for e in rig.brain.occupancy_events)
    retries = [c for c in wake_commands(rig, boot.timestamp()) if c.value == 0 and c.submitted > boot]
    alerted = f"{H.LIGHT_NAME} not responding" in rig.alerts()
    assert retries or alerted, f"boot SET 0 was neither retried nor alerted; vacant light = {rig.level()}%"
    assert rig.level() == 0, "the bedroom was still lit when clearing ended after restart"


def test_j32_early_end_off_retries_continue_after_fade(rig_factory):
    rig = sleeper(rig_factory)
    start_clearing_wake_fade(rig)
    final_step = H.clock(6, 34)
    rig.at(final_step - timedelta(seconds=1), step=5)
    assert rig.level() > 0
    rig.actuator.ignore_commands(H.LIGHT, "SET", count=2)
    rig.at(final_step + timedelta(seconds=15), step=1)
    missed = rig.actuator.ignored
    assert [(c.transition, c.value) for c in missed] == [("wake", 0), ("wake", 0)]
    assert missed[0].submitted == final_step < missed[1].submitted

    fade_end = H.clock(6, 35)
    rig.at(fade_end, step=1)
    assert rig.level() > 0, "the scripted losses should leave the dimmer lit at the fade deadline"
    rig.at(H.clock(6, 50), step=1)
    assert any(e.room_id == BEDROOM and e.state == "vacant" and e.time == rig.now
               for e in rig.brain.occupancy_events)
    retries = [
        c for c in wake_commands(rig, fade_end.timestamp()) if c.value == 0 and c.submitted > fade_end
    ]
    assert retries, f"SET 0 retries stopped at the fade deadline; vacant light = {rig.level()}%"
    assert rig.level() == 0, "the bedroom was still lit when clearing ended after the fade"


def test_j32_early_end_positive_step_retries_busy_in_clearing(rig_factory, caplog):
    rig = sleeper(rig_factory)
    start_clearing_wake_fade(rig)
    step_at = H.clock(6, 32)
    rig.at(step_at - timedelta(seconds=1), step=5)
    rig.actuator.busy_next(H.LIGHT)
    rig.at(step_at)
    missed, = rig.actuator.refused
    assert (missed.submitted, missed.kind, missed.transition, missed.result) == (step_at, "SET", "wake", "BUSY")
    assert 0 < missed.value < rig.level()

    rig.advance(1)
    alerts = rig.alerts()
    rig.advance(4)
    retries = [
        c for c in wake_commands(rig, step_at.timestamp()) if c.value == missed.value and c.seq != missed.seq
    ]
    diagnostics = alerts | rig.alerts() | set(caplog.text.splitlines())
    refused = sorted(line for line in diagnostics if "refused" in line.lower())
    assert retries and not refused, f"BUSY wake step retries: {len(retries)}, refusal diagnostics: {refused}"
    rig.at(H.clock(6, 32, 59), step=1)
    assert rig.level() == pytest.approx(missed.value, abs=0.1)


def test_j32_wake_occupied_only_fallback_keeps_assumed_wake(rig_factory):
    doc = bedroom()
    doc["rooms"][BEDROOM]["hours"] = "18:00..23:00"
    rig = rig_factory("dls2", H.clock(6), document=doc, states={})
    rig.at(H.clock(6, 45), step=5)
    assert rig.level() == 15
    rig.at(H.clock(7, 44, 59), step=15)
    assert rig.level() == 15
    rig.at(H.clock(7, 50, 1), step=5)
    assert rig.level() == 0


def test_j32_wake_occupied_only_unlisted_day(rig_factory):
    saturday = H.local_dt(2026, 12, 5, 6)
    rig = sleeper(rig_factory, start=saturday)
    rig.at(saturday + timedelta(hours=3), step=15)
    assert not wake_commands(rig) and rig.level() == 0


@pytest.mark.parametrize("initial,target", [(20, 65), (60, 20)], ids=["rising", "falling"])
def test_j35_clearing_no_rise_drift(rig_factory, initial, target):
    doc = H.house(lifx=True)
    off_light = H.LIGHT + 1
    doc["rooms"][H.ROOM]["lights"].append(H.light(off_light, "Side Light"))
    doc["profiles"]["judge"].update(
        curve=[["00:00", initial], ["16:40", initial], ["16:50", target]], off_delay="30m",
    )
    rig = rig_factory("dls2", H.clock(16, 39), document=doc)
    rig.binary(H.SENSOR, H.PIR, True)
    rig.binary(H.SENSOR, H.PRESENCE, True)
    rig.advance(10)
    rig.physical_report(off_light, 0)
    rig.at(H.clock(16, 40))
    rig.binary(H.SENSOR, H.PIR, False)
    rig.binary(H.SENSOR, H.PRESENCE, False)
    release = rig.t
    rig.at(H.clock(16, 54, 59), step=5)
    drift = rig.commands(release, delivered=True)
    if target > initial:
        assert rig.level() == initial and not any(c.value > initial for c in drift), (
            "the light rose after the scripted departure, before the PIR return"
        )
        rig.at(H.clock(16, 55))
        returned = rig.t
        rig.binary(H.SENSOR, H.PIR, True)
        rig.advance(61)
        assert any(c.value > initial for c in rig.commands(returned, delivered=True))
    else:
        assert 0 < rig.level() < initial and any(c.value < initial for c in drift)
    assert rig.level(off_light) == 0 and not any(
        c.value > 0 for c in rig.commands(release, lid=off_light, delivered=True)
    )


def test_j35_clearing_no_rise_on_from_off(rig_factory):
    doc = H.house()
    doc["profiles"]["judge"].update(curve=[["00:00", 0], ["16:40", 0], ["16:50", 65]], off_delay="30m")
    rig = rig_factory("dls2", H.clock(16, 39), document=doc)
    rig.binary(H.SENSOR, H.PIR, True)
    rig.binary(H.SENSOR, H.PRESENCE, True)
    rig.at(H.clock(16, 40))
    rig.binary(H.SENSOR, H.PIR, False)
    rig.binary(H.SENSOR, H.PRESENCE, False)
    rig.at(H.clock(16, 54, 59), step=5)
    assert rig.level() == 0 and not any(c.value > 0 for c in rig.commands(delivered=True)), (
        "dusk lit the empty room during the off delay"
    )
    rig.at(H.clock(16, 55))
    returned = rig.t
    rig.binary(H.SENSOR, H.PIR, True)
    rig.advance(31)
    assert any(c.value > 0 for c in rig.commands(returned, delivered=True))


@pytest.mark.parametrize("missing", [False, True], ids=["both-report", "one-never-reports"])
def test_j41_fallback_return_when_ready(rig_factory, missing):
    doc = H.house(hours="16:00..23:00", lifx=True)
    doc["profiles"]["judge"]["off_delay"] = "20m"
    rig = rig_factory("dls2", H.clock(18), document=doc, states={})
    rig.advance(200, step=5)
    assert rig.level() == H.LEVEL, "the scripted empty room needs its fallback lights on"
    connected = rig.t
    rig.connect(H.SENSOR, {})
    rig.advance(1)
    rig.binary(H.SENSOR, H.PIR, False)
    if missing:
        rig.advance(31)
        assert not [e for e in rig.edges() if e.t >= connected and e.kind == "to_sensor"]
        assert rig.level() == H.LEVEL and not rig.commands(connected, delivered=True)
        assert f"presence_sensor_down{{sensor={H.SENSOR}}}" in rig.alerts()
    else:
        rig.advance(1)
        complete = rig.t
        rig.binary(H.SENSOR, H.PRESENCE, False)
        rig.advance(61)  # the 60 s vacancy fade
        assert [e.t for e in rig.edges() if e.t >= connected and e.kind == "to_sensor"] == [complete]
        assert [(c.transition, c.value) for c in rig.commands(complete, delivered=True)] == [("vacancy", 0)]
        assert rig.level() == 0


@pytest.mark.parametrize("hours", ["18:00..23:00", None], ids=["hours", "no-hours"])
def test_j41_incomplete_reconnect_starts_a_new_grace(rig_factory, hours):
    rig = rig_factory("dls2", H.clock(14), document=H.house(hours=hours),
                      states={H.SENSOR: PRESENT}, levels={H.LIGHT: H.LEVEL})
    assert rig.people() and rig.level() == H.LEVEL
    rig.advance(5)
    rig.down(H.SENSOR)
    rig.advance(10)
    connected = rig.t
    rig.connect(H.SENSOR, {H.PIR: False})  # Inventory declares both entities; occupancy never reports.
    down = connected + 30
    alert = f"presence_sensor_down{{sensor={H.SENSOR}}}"
    rig.at(down - 1)
    assert alert not in rig.alerts()
    rig.at(down)
    assert alert in rig.alerts()
    rig.at(down + 179)
    assert rig.people() and rig.level() == H.LEVEL
    assert not [e for e in rig.edges() if e.kind == "to_fallback"]
    rig.advance(1)
    assert [e.t for e in rig.edges() if e.kind == "to_fallback"] == [down + 180]
    rig.advance(61)
    assert rig.level() == (0 if hours else H.LEVEL)
    if hours is None:
        assert not rig.commands(connected, delivered=True)


def test_j41_healthy_peer_releases_room_after_incomplete_reconnect(rig_factory):
    peer = "second_epp"
    doc = H.house(hours="18:00..23:00", sensors={H.SENSOR: H.sensor(), peer: H.sensor(peer)})
    rig = rig_factory("dls2", H.clock(14), document=doc, states={H.SENSOR: PRESENT, peer: PRESENT},
                      levels={H.LIGHT: H.LEVEL})
    rig.advance(5)
    rig.down(H.SENSOR)
    rig.advance(10)
    rig.connect(H.SENSOR, {H.PIR: False})
    rig.advance(30)
    assert f"presence_sensor_down{{sensor={H.SENSOR}}}" in rig.alerts()
    assert rig.people() and rig.level() == H.LEVEL
    release = rig.t + 1
    rig.at(release)
    rig.binary(peer, H.PRESENCE, False)
    assert [e.t for e in rig.edges() if e.kind == "release"] == [release]
    rig.advance(250, step=5)
    assert not [e for e in rig.edges() if e.kind == "to_fallback"]
    assert rig.level() == 0


def test_j41_two_incomplete_sensors_grace_starts_at_last_ceiling(target, rig_factory):
    first, second = H.SENSOR, "second_epp"
    doc = H.house(hours="18:00..23:00", sensors={first: H.sensor(first), second: H.sensor(second)})
    rig = rig_factory(
        target, H.clock(14), document=doc,
        states={first: PRESENT, second: PRESENT}, levels={H.LIGHT: H.LEVEL},
    )
    assert rig.people()
    rig.advance(5)
    rig.down(first)
    rig.down(second)
    rig.advance(5)

    # Connect in reverse dict order: second connects first, first connects 10 s later.
    first_connected_sensor_t = rig.t
    rig.connect(second, {H.PIR: False})
    rig.advance(10)
    second_connected_sensor_t = rig.t
    rig.connect(first, {H.PIR: False})

    earlier_ceiling = first_connected_sensor_t + 30
    later_ceiling = second_connected_sensor_t + 30

    # Cross both 30 s ready ceilings inside a single tick().
    rig.at(second_connected_sensor_t + 35, step=35)
    assert {
        f"presence_sensor_down{{sensor={first}}}",
        f"presence_sensor_down{{sensor={second}}}",
    } <= rig.alerts()

    # Spec 4.4: the 3 min grace applies only once ALL of the room's sensors are down (at later_ceiling).
    rig.at(earlier_ceiling + 180)
    fallback_edges = [e.t for e in rig.edges() if e.kind == "to_fallback"]
    assert fallback_edges == [], (
        f"entered fallback at {fallback_edges} before grace from last sensor ceiling "
        f"{later_ceiling} expired at {later_ceiling + 180} (earlier ceiling was {earlier_ceiling})"
    )
    assert rig.people()
    if isinstance(rig, H.CoreRig):
        assert rig.mode() == "sensor"
    if isinstance(rig, H.Dls2Rig):
        assert rig.level() == H.LEVEL

    rig.at(later_ceiling + 179)
    assert rig.people()
    assert not [e for e in rig.edges() if e.kind == "to_fallback"]

    rig.advance(1)
    assert [e.t for e in rig.edges() if e.kind == "to_fallback"] == [later_ceiling + 180]
    if isinstance(rig, H.CoreRig):
        assert rig.mode() == "fallback"
    if isinstance(rig, H.Dls2Rig):
        rig.advance(61)
        assert rig.level() == 0


def test_j42_save_on_change_survives_crash(rig_factory):
    doc = H.house(lifx=True)
    doc["profiles"]["judge"].update(off_delay="20m", off_delay_held="60m")
    doc["scenes"] = {"Living": {"rooms": [H.ROOM], "Dinner": {H.LIGHT: 42}}}
    rig = rig_factory("dls2", H.clock(18, 30), document=doc, states={H.SENSOR: PRESENT},
                      levels={H.LIGHT: 60}, persist=True)
    rig.at(H.clock(18, 30, 10))
    rig.inject(SceneEvent("Living", "Dinner"))
    held = json.loads(rig.state_path.read_text(encoding="utf-8"))
    rig.at(H.clock(18, 30, 20))
    rig.binary(H.SENSOR, H.PRESENCE, False)
    released = json.loads(rig.state_path.read_text(encoding="utf-8"))
    rig.at(H.clock(18, 30, 30))
    assert rig.level() == 42, "the fake keypad scene did not reach its physical level"
    boot = H.clock(18, 31)
    rig.restart(levels={H.LIGHT: 42}, states={H.SENSOR: H.CLEAR}, at=boot, save=False)
    expiry = H.clock(19, 30, 20)
    rig.at(expiry - timedelta(seconds=1), step=30)
    assert not rig.commands(boot.timestamp(), delivered=True), "crash lost the held off delay"
    assert rig.level() == 42
    rig.at(expiry + timedelta(seconds=61), step=1)  # the 60 s vacancy fade
    assert rig.level() == 0 and rig.commands(expiry.timestamp(), delivered=True)[0].submitted == expiry
    assert held["overrides"][str(H.LIGHT)]["kind"] == "scene"
    assert datetime.fromisoformat(held["overrides"][str(H.LIGHT)]["set_time"]) == H.clock(18, 30, 10)
    saved_room = released["rooms"][H.ROOM]
    assert saved_room["occupancy"] == "clearing" and saved_room["clearing_delay"] == 3600
    assert datetime.fromisoformat(saved_room["since"]) == H.clock(18, 30, 20)


def test_j42_save_on_change_shadow_writes_no_file(rig_factory):
    doc = H.house()
    doc["shadow"] = True
    doc["scenes"] = {"Living": {"rooms": [H.ROOM], "Dinner": {H.LIGHT: 42}}}
    rig = rig_factory("dls2", H.clock(18, 30), document=doc, persist=True)
    rig.binary(H.SENSOR, H.PIR, True)
    rig.binary(H.SENSOR, H.PRESENCE, True)
    rig.advance(10)
    rig.inject(SceneEvent("Living", "Dinner"))
    rig.advance(10)
    rig.binary(H.SENSOR, H.PIR, False)
    rig.binary(H.SENSOR, H.PRESENCE, False)
    assert not rig.state_path.exists() and not rig.commands(delivered=True)


def bedroom_daylight_house():
    # Use the shipped bedroom profile and room daylight inputs with a fictional sensor and lamp.
    shipped = H.HERE.parents[1] / "config" / "house.yaml"
    raw = yaml.safe_load(shipped.read_text(encoding="utf-8"))
    doc = bedroom()
    doc["profiles"]["bedroom"] = raw["profiles"]["bedroom"]
    room = doc["rooms"][BEDROOM]
    room["profile"] = "bedroom"
    daylight = raw["rooms"][BEDROOM].get("daylight")
    if daylight is not None:
        room["daylight"] = daylight
    doc["outdoor_estimate"] = {"dark": 0, "bright": 22_000}
    return doc


@pytest.mark.parametrize("hour,minute,lux,radiation,expected", [
    (13, 0, 40, None, 0), (13, 0, 1, None, 10), (21, 30, 0, None, 20),
    (13, 0, None, 100, 5), (13, 0, None, None, 0),
], ids=["bright", "curtains-drawn", "night", "outdoor-estimate", "solar-fallback"])
def test_j43_bedroom_daylight_walk_in(rig_factory, hour, minute, lux, radiation, expected):
    at = H.clock(hour, minute)
    rig = rig_factory("dls2", at - timedelta(seconds=35), document=bedroom_daylight_house())
    if lux is not None:
        rig.lux(lux, BED_SENSOR)
    if radiation is not None:
        rig.weather(rig.now, radiation)
    rig.at(at, step=5)
    rig.binary(BED_SENSOR, H.PIR, True)
    rig.binary(BED_SENSOR, H.PRESENCE, True)
    rig.advance(3)
    assert rig.level() == pytest.approx(expected, abs=1)
    assert all(c.value <= expected + 1 for c in rig.commands(delivered=True))


def test_j43_bedroom_daylight_falling_lux_raises_by_drift(rig_factory):
    start = H.clock(16)
    rig = rig_factory("dls2", start - timedelta(seconds=35), document=bedroom_daylight_house())
    rig.lux(20, BED_SENSOR)
    rig.at(start)
    rig.binary(BED_SENSOR, H.PIR, True)
    rig.binary(BED_SENSOR, H.PRESENCE, True)
    rig.advance(4)
    assert rig.level() < 5, "a bright bedroom came up to its full curve"
    levels = [rig.level()]
    for minute in range(1, 61):
        rig.at(start + timedelta(minutes=minute), step=15)
        rig.lux(20 - 19 * minute / 60, BED_SENSOR)
        levels.append(rig.level())
    rises = [c for c in rig.commands(start.timestamp() + 5, delivered=True) if c.value > c.level_before]
    assert rises and all(c.transition in ("on_from_off", "drift") for c in rises)
    assert any(c.transition == "drift" and c.value - c.level_before <= 4 for c in rises)
    assert max(levels) <= 40 and levels[-1] > 25
