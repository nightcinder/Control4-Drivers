"""Phone-alarm wake ramp: acceptance tests R1-R8 and the scripted scenarios in judge.md."""

from datetime import UTC, timedelta

import judge_night_harness as H
import pytest
from dls.brain import (
    AutomationEvent,
    Brain,
    CurtainAutomationEvent,
    CurtainReportEvent,
    CurtainSentEvent,
    PhoneAlarmEvent,
    PhoneEvent,
    SnapEvent,
)
from dls.config import load_config
from dls.curtains import CurtainCommand

BEDROOM = "upstairs"
BED_SENSOR = "bedroom_epp"
BED_LIGHT = H.LIGHT
LIVING = "living_room"
LIVING_LIGHT = 331
CURTAIN = "Den West"
CURTAIN_ID = 201
PACKAGE = "com.google.android.deskclock"
OTHER_PACKAGE = "com.example.calendar"
PRESENT = {H.PIR: False, H.PRESENCE: True}
CLEAR = {H.PIR: False, H.PRESENCE: False}
LEVEL = 15


def shift(at, **delta):
    """Add a duration in UTC and return house local time (DST-safe)."""
    return (at.astimezone(UTC) + timedelta(**delta)).astimezone(H.HOME_TZ)


def phone_alarm_document(*, living=False, curtains=False):
    doc = H.house(room=BEDROOM, sensors={BED_SENSOR: H.sensor(BED_SENSOR)}, wake=True)
    doc["home_if_occupied"] = []
    doc["phone_alarm"] = {
        "window": ["03:00", "12:00"],
        "hold": "1h",
        "packages": [PACKAGE],
    }
    doc["profiles"]["judge"].update(curve=[["00:00", 0], ["12:00", 0]], off_delay="20m")
    wake = doc["rooms"][BEDROOM]["wake"]
    wake["follow"] = "phone_alarm"
    wake.pop("days", None)
    if living:
        profile = dict(doc["profiles"]["judge"])
        profile["curve"] = [["00:00", 0], ["wake-30", 0], ["wake", 30], ["12:00", 30]]
        doc["profiles"]["living"] = profile
        doc["rooms"][LIVING] = {
            "profile": "living",
            "source": "assumed",
            "lights": [H.light(LIVING_LIGHT, "Living Lights")],
            "hours": "00:00..23:59",
        }
    if curtains:
        doc["curtains"] = {
            CURTAIN: {
                "id": CURTAIN_ID,
                "facing_deg": 90,
                "open_at": "06:35",
                "close_at": "07:05",
                "glare_threshold": 0.35,
                "glare_position": 25,
            }
        }
    return doc


def bedroom_rig(rig_factory, start, *, doc=None, states=None, persist=False, home=True):
    return rig_factory(
        "dls2",
        start,
        document=doc if doc is not None else phone_alarm_document(),
        states=states if states is not None else {BED_SENSOR: PRESENT},
        levels={BED_LIGHT: 0},
        persist=persist,
        home=home,
    )


def report_alarm(rig, alarm_at, *, package=PACKAGE, reported_at=None):
    rig.inject(PhoneAlarmEvent(
        alarm_at,
        package,
        reported_at if reported_at is not None else rig.now,
    ))


def positive_commands(rig, since=float("-inf"), lid=BED_LIGHT):
    return [c for c in rig.commands(since, lid=lid, delivered=True) if c.value > 0]


def assert_ramp_levels(rig, alarm_at, *, lid=BED_LIGHT, level=LEVEL):
    """Check ramp start, middle, alarm and hold end; leaves the rig five minutes past hold end."""
    ramp_start = shift(alarm_at, minutes=-30)
    middle = shift(alarm_at, minutes=-15)
    hold_end = shift(alarm_at, hours=1)

    rig.at(ramp_start, step=5)
    assert rig.level(lid) == 0, f"light was not dark at the ramp start {ramp_start}"
    rig.at(middle, step=5)
    assert rig.level(lid) == pytest.approx(level / 2, abs=1), "the ramp was not halfway at the middle"
    rig.at(alarm_at, step=5)
    assert rig.level(lid) == level, f"the wake did not reach {level}% at the alarm {alarm_at}"
    rig.at(shift(hold_end, seconds=-1), step=5)
    assert rig.level(lid) == level, "the wake light did not hold up to the hold end"
    rig.at(hold_end, step=5)
    assert rig.level(lid) == level, "the hold did not reach its end"
    rig.at(shift(hold_end, minutes=5), step=5)
    assert rig.level(lid) < level, "the hold did not end at the alarm plus one hour"


def assert_dark_at(rig, times, *, lid=BED_LIGHT):
    for when in times:
        rig.at(when, step=10)
        assert rig.level(lid) == 0, f"light was lit at {when}"


# --------------------------------------------------------------------------- R1


def test_r1_ramp_follows_workday_phone_alarm(rig_factory):
    rig = bedroom_rig(rig_factory, H.clock(4))
    alarm = H.clock(6)
    report_alarm(rig, alarm)
    assert_ramp_levels(rig, alarm)


def test_r1_saturday_alarm_overrides_fixed_weekend_schedule(rig_factory):
    saturday = H.local_dt(2026, 12, 5, 7)
    rig = bedroom_rig(rig_factory, saturday)
    alarm = H.local_dt(2026, 12, 5, 9)
    report_alarm(rig, alarm)
    rig.at(H.local_dt(2026, 12, 5, 8), step=10)  # the old Saturday schedule would be lit by now
    assert rig.level() == 0, "the fixed weekend schedule ran instead of waiting for the phone alarm"
    assert_ramp_levels(rig, alarm)


# --------------------------------------------------------------------------- R2


def test_r2_fresh_report_with_no_alarm_means_no_ramp(rig_factory):
    rig = bedroom_rig(rig_factory, H.clock(4))
    report_alarm(rig, None, package=None)
    assert_dark_at(rig, [
        H.clock(5, 30), H.clock(6, 15), H.clock(6, 30), H.clock(6, 45), H.clock(7, 45),
    ])
    assert not positive_commands(rig), "a fresh no-alarm report still ran a wake ramp"


# --------------------------------------------------------------------------- R3


def test_r3_away_at_ramp_start_has_no_ramp(rig_factory):
    rig = bedroom_rig(rig_factory, H.clock(5), home=False)
    alarm = H.clock(6)
    report_alarm(rig, alarm)
    assert_dark_at(rig, [H.clock(5, 30), H.clock(5, 45), H.clock(6), H.clock(7)])
    assert not positive_commands(rig), "the wake ramp ran while the household was Away"


def test_r3_vacant_room_at_ramp_start_has_no_ramp(rig_factory):
    rig = bedroom_rig(rig_factory, H.clock(5), states={BED_SENSOR: CLEAR})
    alarm = H.clock(6)
    report_alarm(rig, alarm)
    assert_dark_at(rig, [H.clock(5, 30), H.clock(5, 45), H.clock(6), H.clock(7)])
    assert not positive_commands(rig), "the wake ramp ran in a vacant bedroom"


# --------------------------------------------------------------------------- R4


def test_r4_alarm_stored_before_bed_runs_with_phone_offline_all_night(rig_factory):
    alarm = H.local_dt(2026, 12, 4, 6)
    rig = bedroom_rig(rig_factory, H.local_dt(2026, 12, 3, 22))
    report_alarm(rig, alarm)
    rig.at(shift(alarm, minutes=-31), step=60)
    assert rig.level() == 0
    assert_ramp_levels(rig, alarm)


# --------------------------------------------------------------------------- R5


def test_r5_snooze_after_firing_keeps_the_morning_time(rig_factory):
    rig = bedroom_rig(rig_factory, H.clock(5))
    alarm = H.clock(6)
    report_alarm(rig, alarm)
    rig.at(shift(alarm, minutes=-1), step=10)
    rig.at(alarm, step=5)
    assert rig.level() == LEVEL

    report_alarm(rig, H.clock(7))  # snoozed 1 h at firing
    rig.at(H.clock(6, 30), step=10)
    assert rig.level() == LEVEL, "snooze moved the ramp or stepped the light down"
    rig.at(H.clock(6, 59, 59), step=5)
    assert rig.level() == LEVEL
    rig.at(H.clock(7), step=5)
    assert rig.level() == LEVEL
    rig.at(H.clock(7, 5), step=5)
    assert rig.level() < LEVEL, "the snoozed alarm moved the hold end past 07:00"


def test_r5_second_alarm_same_day_changes_nothing(rig_factory):
    rig = bedroom_rig(rig_factory, H.clock(5))
    alarm = H.clock(6)
    report_alarm(rig, alarm)
    rig.at(shift(alarm, minutes=-1), step=10)
    rig.at(alarm, step=5)
    assert rig.level() == LEVEL

    report_alarm(rig, H.clock(7, 30))  # a second alarm later that morning, reported at firing
    rig.at(H.clock(6, 30), step=10)
    assert rig.level() == LEVEL
    rig.at(H.clock(6, 59, 59), step=5)
    assert rig.level() == LEVEL
    rig.at(H.clock(7), step=5)
    assert rig.level() == LEVEL
    rig.at(H.clock(7, 5), step=5)
    assert rig.level() < LEVEL, "the second alarm moved the hold end"
    rig.at(H.clock(7, 29, 50), step=5)
    assert rig.level() < 5
    rig.at(H.clock(8), step=10)
    assert rig.level() < 5, "a second ramp ran for the later alarm"
    later = rig.commands(H.clock(7, 0, 1).timestamp(), delivered=True)
    assert not [c for c in later if c.transition == "wake" and c.value > 0], (
        "a second ramp ran for the later alarm"
    )


def test_r5_report_one_minute_before_alarm_joins_at_clock_level(rig_factory):
    rig = bedroom_rig(rig_factory, H.clock(5))
    rig.at(H.clock(5, 59), step=10)
    assert rig.level() == 0
    alarm = H.clock(6)
    report_alarm(rig, alarm)
    rig.advance(2)
    assert rig.level() == pytest.approx(LEVEL, abs=1), "the late report replayed the six-minute ramp"
    rig.at(alarm, step=5)
    assert rig.level() == LEVEL
    rig.at(H.clock(6, 59, 59), step=5)
    assert rig.level() == LEVEL
    rig.at(H.clock(7), step=5)
    assert rig.level() == LEVEL
    rig.at(H.clock(7, 5), step=5)
    assert rig.level() < LEVEL


def test_r5_alarm_set_ten_minutes_before_rings_joins_at_clock_level(rig_factory):
    rig = bedroom_rig(rig_factory, H.clock(5))
    rig.at(H.clock(5, 50), step=10)
    assert rig.level() == 0
    alarm = H.clock(6)
    report_alarm(rig, alarm)
    rig.advance(2)
    assert rig.level() == pytest.approx(10, abs=1), "the light did not join at the level for this moment"
    rig.at(alarm, step=5)
    assert rig.level() == LEVEL
    rig.at(H.clock(6, 59, 59), step=5)
    assert rig.level() == LEVEL
    rig.at(H.clock(7, 5), step=5)
    assert rig.level() < LEVEL


# --------------------------------------------------------------------------- R6


@pytest.mark.parametrize("package", [OTHER_PACKAGE, None], ids=["other-package", "no-package"])
def test_r6_alarm_from_another_package_alone_does_not_wake(rig_factory, package):
    rig = bedroom_rig(rig_factory, H.clock(4))
    report_alarm(rig, H.clock(5), package=package)
    assert_dark_at(rig, [H.clock(4, 30), H.clock(5), H.clock(6, 30), H.clock(6, 45)])
    assert not positive_commands(rig), "another app's alarm ran the wake ramp"


@pytest.mark.parametrize("package", [OTHER_PACKAGE, None], ids=["other-package", "no-package"])
def test_r6_other_package_alarm_does_not_replace_future_google_alarm(rig_factory, package):
    rig = bedroom_rig(rig_factory, H.clock(3, 30))
    alarm = H.clock(6)
    report_alarm(rig, alarm)
    rig.at(H.clock(3, 40), step=10)
    report_alarm(rig, H.clock(4), package=package)  # another app, earlier
    rig.at(H.clock(5, 29), step=30)
    assert rig.level() == 0
    assert_ramp_levels(rig, alarm)


@pytest.mark.parametrize("alarm_hour,start_hour", [(2, 0), (14, 12)], ids=["02:00", "14:00"])
def test_r6_alarm_outside_morning_window_does_not_wake(rig_factory, alarm_hour, start_hour):
    rig = bedroom_rig(rig_factory, H.clock(start_hour, 30))
    alarm = H.clock(alarm_hour)
    report_alarm(rig, alarm)
    times = [
        shift(alarm, minutes=-30),
        shift(alarm, minutes=-15),
        alarm,
        shift(alarm, hours=1),
    ]
    if alarm_hour == 2:
        times.extend([H.clock(6, 30), H.clock(6, 45)])
    assert_dark_at(rig, times)
    assert not positive_commands(rig), "an alarm outside the morning window ran the wake ramp"


# --------------------------------------------------------------------------- R7


def test_r7_hold_ends_one_hour_after_the_phone_alarm(rig_factory):
    rig = bedroom_rig(rig_factory, H.clock(7, 30))
    alarm = H.clock(9)
    report_alarm(rig, alarm)
    rig.at(H.clock(7, 45), step=10)
    assert rig.level() == 0, "the fixed 07:45 hold_until drove a phone alarm"
    assert_ramp_levels(rig, alarm)


# --------------------------------------------------------------------------- R8


def test_r8_living_room_curve_stays_on_house_wake_time(rig_factory):
    rig = bedroom_rig(rig_factory, H.clock(4), doc=phone_alarm_document(living=True))
    alarm = H.clock(5)
    report_alarm(rig, alarm)
    rig.at(H.clock(5), step=10)
    assert rig.level(BED_LIGHT) == LEVEL
    assert rig.level(LIVING_LIGHT) == 0, "the living room curve moved with the phone alarm"
    rig.at(H.clock(6, 15), step=10)
    assert rig.level(LIVING_LIGHT) == 0
    rig.at(H.clock(6, 40), step=10)
    assert rig.level(LIVING_LIGHT) > 0, "the living room curve did not rise on house wake-30 (06:15)"
    rig.at(H.clock(6, 45), step=10)
    assert rig.level(LIVING_LIGHT) == pytest.approx(30, abs=5)
    rig.at(H.clock(7), step=10)
    assert rig.level(LIVING_LIGHT) == pytest.approx(30, abs=3)


class CurtainProbe:
    def __init__(self, config):
        self.brain = Brain(config=config)
        self.commands = []

    def tick(self, when, *events):
        now = when.astimezone(UTC)
        commands = self.brain.step(now, list(events))
        mine = [cmd for cmd in commands if isinstance(cmd, CurtainCommand)]
        self.commands.extend(mine)
        if mine:
            after = self.brain.step(now, [CurtainSentEvent(cmd.seq) for cmd in mine])
            self.commands.extend(cmd for cmd in after if isinstance(cmd, CurtainCommand))
        return mine


def test_r8_curtain_times_stay_on_house_wake_time():
    config = H.load_fixture(phone_alarm_document(curtains=True))
    assert CURTAIN in config.curtains, config.alerts
    start = H.clock(4)
    alarm = H.clock(5)
    probe = CurtainProbe(config)
    probe.tick(
        start,
        AutomationEvent(True),
        CurtainAutomationEvent(True),
        PhoneEvent("phone", True),
        SnapEvent([]),
        CurtainReportEvent(CURTAIN, 0),
        PhoneAlarmEvent(alarm, PACKAGE, start),
    )
    for when in [H.clock(4, 50), H.clock(5), H.clock(5, 20), H.clock(6, 20), H.clock(6, 34, 59)]:
        probe.tick(when)
    early = [cmd for cmd in probe.commands if cmd.kind == "OPEN" and cmd.time.timestamp() > start.timestamp()]
    assert not early, f"the curtain opened on the phone alarm time: {early}"
    opened = probe.tick(H.clock(6, 35))
    assert [(cmd.kind, cmd.time.timestamp()) for cmd in opened] == [
        ("OPEN", H.clock(6, 35).astimezone(UTC).timestamp())
    ], "the curtain did not open at house wake-10 (06:35)"
    assert not probe.tick(H.clock(7, 4, 59))
    closed = probe.tick(H.clock(7, 5))
    assert [(cmd.kind, cmd.time.timestamp()) for cmd in closed] == [
        ("CLOSE", H.clock(7, 5).astimezone(UTC).timestamp())
    ], "the curtain did not close at house wake+20 (07:05)"


def test_r8_shipped_house_follows_phone_alarm_only_upstairs():
    config = load_config(H.HERE.parents[1] / "config" / "house.yaml", location=H.LOCATION)
    assert not config.room_errors and not config.alerts
    followers = [
        rid for rid, room in config.rooms.items()
        if room.wake is not None and room.wake.follow is not None
    ]
    assert followers == ["upstairs"]
    assert config.wake_workday.isoformat() == "06:45:00"
    assert config.wake_weekend.isoformat() == "08:00:00"


# ------------------------------------------------------- changes during the ramp


def test_alarm_removed_in_mid_ramp_fades_out_and_stays_dark(rig_factory):
    rig = bedroom_rig(rig_factory, H.clock(5))
    alarm = H.clock(6)
    report_alarm(rig, alarm)
    rig.at(H.clock(5, 40), step=5)
    before = rig.level()
    assert before > 0
    removed = rig.now
    report_alarm(rig, None, package=None)
    rig.at(shift(removed, minutes=5, seconds=2), step=5)
    assert rig.level() == 0, "the removed alarm did not fade the wake light out over 5 min"
    assert_dark_at(rig, [H.clock(6), H.clock(6, 30), H.clock(6, 45)])
    assert not positive_commands(rig, shift(removed, minutes=5, seconds=2).timestamp()), (
        "the removed alarm still ran a ramp"
    )


def test_alarm_moved_later_in_mid_ramp_second_ramp_runs(rig_factory):
    rig = bedroom_rig(rig_factory, H.clock(5))
    first = H.clock(6)
    second = H.clock(7)
    report_alarm(rig, first)
    rig.at(H.clock(5, 40), step=5)
    assert rig.level() > 0
    moved = rig.now
    report_alarm(rig, second)
    rig.at(shift(moved, minutes=5, seconds=2), step=5)
    assert rig.level() == 0, "the first ramp did not end early after the alarm moved past its ramp start"
    assert_ramp_levels(rig, second)


def test_alarm_moved_later_while_session_stays_open_does_not_step_down(rig_factory):
    rig = bedroom_rig(rig_factory, H.clock(5))
    report_alarm(rig, H.clock(6))
    rig.at(H.clock(5, 45), step=5)
    before = rig.level()
    assert before > 0
    moved = rig.now
    report_alarm(rig, H.clock(6, 10))  # its ramp started at 05:40, so the new session is open now
    rig.at(H.clock(5, 47), step=5)
    assert rig.level() >= before - 0.2, "moving the alarm later stepped the light down"
    assert not [c for c in positive_commands(rig, moved.timestamp()) if c.value < before - 1]
    rig.at(H.clock(6, 10), step=5)
    assert rig.level() == LEVEL
    rig.at(H.clock(7, 9, 59), step=5)
    assert rig.level() == LEVEL
    rig.at(H.clock(7, 15), step=5)
    assert rig.level() < LEVEL


# ------------------------------------------------------------- restarts and DST


def test_restart_in_mid_ramp_resumes_at_clock_level(rig_factory):
    rig = bedroom_rig(rig_factory, H.clock(5), persist=True)
    alarm = H.clock(6)
    report_alarm(rig, alarm)
    rig.at(H.clock(5, 40), step=5)
    assert rig.level() > 0
    boot = H.clock(5, 45)
    level_at_boot = round(rig.level())
    rig.restart(levels={BED_LIGHT: level_at_boot}, states={BED_SENSOR: PRESENT}, at=boot)
    rig.advance(2)
    assert rig.level() == pytest.approx(LEVEL / 2, abs=1), "the restart did not come up at the clock level"
    rig.at(alarm, step=5)
    assert rig.level() == LEVEL
    rig.at(H.clock(6, 59, 59), step=5)
    assert rig.level() == LEVEL
    rig.at(H.clock(7), step=5)
    assert rig.level() == LEVEL
    rig.at(H.clock(7, 5), step=5)
    assert rig.level() < LEVEL


def test_restart_after_firing_keeps_fired_alarm_lock(rig_factory):
    rig = bedroom_rig(rig_factory, H.clock(5), persist=True)
    alarm = H.clock(6)
    report_alarm(rig, alarm)
    rig.at(H.clock(5, 55), step=5)
    rig.at(alarm, step=5)
    assert rig.level() == LEVEL
    report_alarm(rig, H.clock(7, 30))  # next alarm reported when the first one fired
    rig.at(H.clock(6, 5), step=5)
    assert rig.level() == LEVEL

    boot = H.clock(6, 30)
    rig.restart(levels={BED_LIGHT: LEVEL}, states={BED_SENSOR: PRESENT}, at=boot)
    rig.advance(2)
    assert rig.level() == LEVEL
    rig.at(H.clock(6, 59, 59), step=5)
    assert rig.level() == LEVEL
    rig.at(H.clock(7), step=5)
    assert rig.level() == LEVEL
    rig.at(H.clock(7, 5), step=5)
    assert rig.level() < LEVEL, "the restart lost the fired alarm and followed the later one"
    rig.at(H.clock(7, 30), step=10)
    assert rig.level() < 5


def test_r1_dst_sunday_2027_03_14_phone_alarm_uses_utc_durations(rig_factory):
    alarm = H.local_dt(2027, 3, 14, 3, 10)  # 03:10 EDT, ramp starts 01:40 EST before the jump
    start = H.local_dt(2027, 3, 13, 22)
    rig = bedroom_rig(rig_factory, start)
    report_alarm(rig, alarm)
    rig.at(shift(alarm, minutes=-31), step=60)
    assert rig.level() == 0
    assert_ramp_levels(rig, alarm)
