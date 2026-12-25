"""Sensor-room wake regression cases updated for v4.4 OR21 and section 7.3."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

import pytest

import judge_adapter as A
from dls.config import parse_duration
from dls.curve import HOME_TZ
from judge_harness import Rig

WORKDAY = datetime(2026, 12, 2, 6, tzinfo=HOME_TZ)
UPSTAIRS_LIGHT = 337


def bedroom(tmp_path, *, off_delay="10m"):
    def configure(document):
        room = document["rooms"]["upstairs"]
        room.update(source="sensor", sensors=["bedroom_epp"])
        room.pop("hours", None)
        room.pop("end_fade_raise", None)

    config = A.judge_config_house(configure)
    if off_delay is not None:
        config.profiles["bedroom"] = replace(
            config.profiles["bedroom"], off_delay=parse_duration(off_delay),
        )
    assert "upstairs" in config.rooms, config.alerts
    return Rig(config, WORKDAY, tmp_path)


def wake_sets(rig, start, end):
    return [entry for entry in rig.cmds(UPSTAIRS_LIGHT, start, end, kind="SET")
            if entry.cmd.transition == "wake"]


def assert_return_at(rig, start):
    end = rig.t(start) + timedelta(seconds=30)
    commands = rig.cmds(UPSTAIRS_LIGHT, start, end - timedelta(milliseconds=1), kind="SET")
    assert [(entry.cmd.value, entry.cmd.fade_ms) for entry in commands] == [(15, 3000)]
    assert rig.level(UPSTAIRS_LIGHT, end + timedelta(seconds=1)) == 15


def test_V8_01_vacant_bedroom_stays_dark_for_entire_session(tmp_path):
    rig = bedroom(tmp_path)
    rig.run_until("08:00")

    assert not rig.cmds(UPSTAIRS_LIGHT, "06:15", "08:00", kind="SET")
    assert rig.level(UPSTAIRS_LIGHT, "06:45") == rig.level(UPSTAIRS_LIGHT, "07:45") == 0


def test_V8_02_release_reuses_five_minute_stepped_wake_fade(tmp_path):
    rig = bedroom(tmp_path)
    rig.person("upstairs", "06:05", "07:00", still_after=timedelta(minutes=1), s1=False)
    rig.run_until("07:07")

    assert rig.level(UPSTAIRS_LIGHT, "06:59:59") == 15
    fade = wake_sets(rig, "07:00", "07:05")
    assert [(entry.time, entry.cmd.value, entry.cmd.fade_ms) for entry in fade] == [
        (rig.t("07:00") + timedelta(minutes=minute), level, 60000)
        for minute, level in enumerate([12, 9, 6, 3, 0])
    ]
    assert rig.level(UPSTAIRS_LIGHT, "07:04:30") > 0
    assert rig.level(UPSTAIRS_LIGHT, "07:05:01") == 0


def test_V8_03_release_before_hold_until_fades_without_quiet_wait(tmp_path):
    rig = bedroom(tmp_path)
    rig.person("upstairs", "06:40", "07:38", s1=False)
    rig.run_until("07:48")

    assert rig.level(UPSTAIRS_LIGHT, "07:37:59") == 15
    assert rig.level(UPSTAIRS_LIGHT, "07:42:30") > 0
    assert rig.level(UPSTAIRS_LIGHT, "07:43:05") == 0
    assert not wake_sets(rig, "07:45", "07:48")


def test_V8_04_wake_fade_runs_during_clearing(tmp_path):
    rig = bedroom(tmp_path, off_delay="10m")
    rig.person("upstairs", "06:40", "07:00", s1=False)
    rig.run_until("07:12")

    assert rig.level(UPSTAIRS_LIGHT, "06:59:59") == 15
    assert rig.level(UPSTAIRS_LIGHT, "07:02") < 15
    assert rig.level(UPSTAIRS_LIGHT, "07:05:05") == 0


def test_V8_06_occupied_at_hold_until_returns_to_curve_then_normal_vacancy(tmp_path):
    rig = bedroom(tmp_path, off_delay="2m")
    rig.person("upstairs", "06:40", "09:00", s1=False)
    rig.run_until("09:04")

    assert rig.level(UPSTAIRS_LIGHT, "07:44:59") == 15
    assert rig.level(UPSTAIRS_LIGHT, "07:52") == rig.level(UPSTAIRS_LIGHT, "08:59") == 10
    assert not wake_sets(rig, "07:45", "09:04")
    assert rig.level(UPSTAIRS_LIGHT, "09:01:59") == 10
    assert rig.level(UPSTAIRS_LIGHT, "09:03:01") == 0


def test_V8_07_return_after_early_end_fade_can_use_open_session(tmp_path):
    rig = bedroom(tmp_path)
    rig.person("upstairs", "06:40", "07:00", s1=False)
    rig.person("upstairs", "07:12", "07:14", s1=False)
    rig.run_until("07:21")

    assert rig.level(UPSTAIRS_LIGHT, "07:11:59") == 0
    assert_return_at(rig, "07:12")
    assert rig.level(UPSTAIRS_LIGHT, "07:18:30") > 0
    assert rig.level(UPSTAIRS_LIGHT, "07:19:05") == 0


@pytest.mark.parametrize(
    "stop,downtime,read,maximum_after_read",
    [
        pytest.param("07:01:40", 5, "07:01:46", 9, id="V8-08-within-step"),
        pytest.param("07:01:30", 100, "07:03:11", 6, id="V8-09-past-missed-steps"),
    ],
)
def test_restart_fast_forwards_running_early_end_fade(tmp_path, stop, downtime, read, maximum_after_read):
    rig = bedroom(tmp_path)
    rig.person("upstairs", "06:40", "07:00", s1=False)
    rig.restart(stop, downtime_s=downtime)
    rig.run_until("07:07")

    assert rig.level(UPSTAIRS_LIGHT, "06:59:59") == 15
    resumed = [entry for entry in rig.cmds(UPSTAIRS_LIGHT, stop, "07:07", kind="SET")
               if entry.brain_gen == 1]
    assert resumed, "the resumed fade sent no steps"
    assert resumed[0].time >= rig.t(read)
    assert all(entry.cmd.value <= maximum_after_read for entry in resumed)
    assert rig.level(UPSTAIRS_LIGHT, "07:04:30") > 0
    assert rig.level(UPSTAIRS_LIGHT, "07:05:05") == 0


def test_V8_10_away_starts_five_minute_early_end_fade_after_debounce(tmp_path):
    rig = bedroom(tmp_path)
    rig.person("upstairs", "06:40", "07:05", s1=False)
    rig.phone("06:47", False)
    rig.run_until("07:00")

    assert rig.level(UPSTAIRS_LIGHT, "06:51:59") == 15
    fade = wake_sets(rig, "06:52", "06:57")
    assert fade and fade[0].time == rig.t("06:52")
    assert rig.level(UPSTAIRS_LIGHT, "06:56:30") > 0
    assert rig.level(UPSTAIRS_LIGHT, "06:57") == 0


def test_V8_11_return_during_early_end_rejoins_wake_and_next_release_fades(tmp_path):
    rig = bedroom(tmp_path)
    rig.person("upstairs", "06:40", "07:00", s1=False)
    rig.person("upstairs", "07:02:10", "07:10", s1=False)
    rig.run_until("07:17")

    assert 0 < rig.level(UPSTAIRS_LIGHT, "07:02:09") < 15
    assert_return_at(rig, "07:02:10")
    assert rig.level(UPSTAIRS_LIGHT, "07:09:30") == 15
    assert rig.level(UPSTAIRS_LIGHT, "07:14:30") > 0
    assert rig.level(UPSTAIRS_LIGHT, "07:15:05") == 0


def test_V8_12_walk_in_after_hold_until_uses_normal_curve(tmp_path):
    rig = bedroom(tmp_path, off_delay="2m")
    rig.person("upstairs", "06:05", "07:50", s1=False)
    rig.person("upstairs", "09:00", "09:10", s1=False)
    rig.run_until("09:15")

    assert rig.level(UPSTAIRS_LIGHT, "06:45:01") == 15
    assert not wake_sets(rig, "07:45", "09:15")
    assert rig.level(UPSTAIRS_LIGHT, "09:05") == 10
    assert rig.level(UPSTAIRS_LIGHT, "09:13") == 0


def test_V8_13_hand_override_during_occupied_wake_is_kept(tmp_path):
    rig = bedroom(tmp_path)
    rig.person("upstairs", "06:05", "08:00", s1=False)
    rig.hand("06:46", UPSTAIRS_LIGHT, 25)
    rig.run_until("07:45")

    assert rig.level(UPSTAIRS_LIGHT, "06:45:59") == 15
    assert not rig.cmds(UPSTAIRS_LIGHT, "06:46:00.001", "07:44:59", kind="SET")
    assert rig.level(UPSTAIRS_LIGHT, "07:44:59") == 25
