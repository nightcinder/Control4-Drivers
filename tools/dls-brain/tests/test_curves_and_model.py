"""Unit tests for config, curve resolution, daylight, model, and drift step (spec 4, 7, 10)."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
import math

import pytest

from dls.config import ConfigError, load_config, load_config_dict
from dls.curve import (
    HOME_TZ,
    CurveError,
    LocationConfig,
    evaluate_curve,
    resolve_curve_anchors,
    resolve_time_expr,
    sun_elevation,
    sun_times_for_date,
    validate_curve_year,
)
from dls.daylight import DaylightTracker, own_light_lux, sun_elevation_factor
from dls.model import desired, desired_cct
from dls.sender import drift_step, next_drift_level, stepped_fade_next_target
from tests.conftest import CONFIG_PATH, TEST_LOCATION


def test_house_config_loads_cleanly(house_config) -> None:
    assert house_config.room_errors == {}
    assert house_config.alerts == []
    assert set(house_config.rooms.keys()) == {
        "living_room",
        "laundry",
        "downstairs_lamps",
        "upstairs",
        "guest_bedroom",
    }
    assert set(house_config.watched_light_ids) == {331, 333, 335, 568, 480, 478, 476, 337, 482}


def test_invalid_room_refused_others_run(house_config) -> None:
    import yaml
    from tests.conftest import CONFIG_PATH

    raw = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    raw["rooms"]["bad_room"] = {
        "profile": "nonexistent_profile",
        "source": "sensor",
        "sensors": ["bar_epp"],
        "lights": [{"id": 999, "name": "Test Light"}],
    }
    cfg = load_config_dict(raw, location=TEST_LOCATION)
    assert "bad_room" in cfg.room_errors
    assert "bad_room" not in cfg.rooms
    assert len(cfg.rooms) == 5


def test_unknown_top_key_rejected() -> None:
    with pytest.raises(ConfigError):
        load_config_dict({"unknown_top": 1})


def test_missing_or_placeholder_location_rejected() -> None:
    import yaml

    # Shipped template has placeholders -> fails loudly with ConfigError.
    with pytest.raises(ConfigError, match="location"):
        load_config(CONFIG_PATH)

    raw = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    raw.pop("location", None)
    with pytest.raises(ConfigError, match="location is required"):
        load_config_dict(raw)

    raw["location"] = {"lat": 42.0, "lon": -85.0, "tz": "America/New_York"}
    cfg = load_config_dict(raw)
    assert cfg.location == TEST_LOCATION


@pytest.mark.parametrize(
    "bad_location",
    [
        "not-a-mapping",
        {"lat": 42.0, "lon": -85.0},
        {"lat": True, "lon": -85.0, "tz": "America/New_York"},
        {"lat": 91.0, "lon": -85.0, "tz": "America/New_York"},
        {"lat": 42.0, "lon": -181.0, "tz": "America/New_York"},
        {"lat": float("nan"), "lon": -85.0, "tz": "America/New_York"},
        {"lat": 42.0, "lon": -85.0, "tz": "Mars/Olympus_Mons"},
        {"lat": 42.0, "lon": -85.0, "tz": ""},
        {"lat": 42.0, "lon": -85.0, "tz": "America/New_York", "extra": 1},
    ],
)
def test_invalid_location_rejected(bad_location) -> None:
    import yaml

    raw = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    raw["location"] = bad_location
    with pytest.raises(ConfigError, match="location"):
        load_config_dict(raw)


def test_curve_functions_require_location() -> None:
    d = date(2026, 6, 21)
    dt = datetime(2026, 6, 21, 12, 0, tzinfo=HOME_TZ)
    with pytest.raises(TypeError):
        LocationConfig()  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        sun_times_for_date(d)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        sun_elevation(dt)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        resolve_time_expr("sunrise", d, time(6, 45), time(8, 0))  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        resolve_curve_anchors([("00:00", 5)], d, time(6, 45), time(8, 0))  # type: ignore[call-arg]
    with pytest.raises(CurveError, match="location is required"):
        validate_curve_year([("00:00", 5)], time(6, 45), time(8, 0))
    with pytest.raises(CurveError, match="location is required"):
        evaluate_curve([("00:00", 5)], dt, time(6, 45), time(8, 0))
    with pytest.raises(TypeError):
        sun_elevation_factor(dt)  # type: ignore[call-arg]


def test_curves_21st_of_every_month_workday_and_weekend(house_config) -> None:
    """Required check: curve resolution on the 21st of every month, workday and weekend."""
    for prof in house_config.profiles.values():
        validate_curve_year(
            prof.curve, house_config.wake_workday, house_config.wake_weekend, year=2026, location=TEST_LOCATION
        )
        if prof.cct is not None:
            validate_curve_year(
                prof.cct, house_config.wake_workday, house_config.wake_weekend, year=2026, location=TEST_LOCATION
            )


def test_june_order_case_sunset_slides_2100(house_config) -> None:
    """In June sunset is after 21:00, so 21:00 anchor slides to follow sunset+60 in list order."""
    living = house_config.profiles["living"]
    d = date(2026, 6, 21)
    _, ss = sun_times_for_date(d, location=TEST_LOCATION)
    assert ss > datetime(2026, 6, 21, 21, 0, tzinfo=HOME_TZ)

    resolved = resolve_curve_anchors(
        living.curve, d, house_config.wake_workday, house_config.wake_weekend, location=TEST_LOCATION
    )
    by_expr = {a.expr: a for a in resolved}
    assert by_expr["sunset+60"].time > datetime(2026, 6, 21, 22, 0, tzinfo=HOME_TZ)
    # 21:00 must slide to at least 1 minute after sunset+60, maintaining list order
    assert by_expr["21:00"].time == by_expr["sunset+60"].time + timedelta(minutes=1)
    assert by_expr["23:30"].time > by_expr["21:00"].time

    # Also test lamps CCT where 21:00 follows sunset directly
    lamps = house_config.profiles["lamps"]
    cct_res = resolve_curve_anchors(
        lamps.cct, d, house_config.wake_workday, house_config.wake_weekend, location=TEST_LOCATION
    )
    cct_by_expr = {a.expr: a for a in cct_res}
    assert cct_by_expr["21:00"].time == cct_by_expr["sunset"].time + timedelta(minutes=1)


def test_curve_validator_rejects_slide_over_3_hours() -> None:
    bad_curve = [["00:00", 5], ["20:00", 50], ["16:00", 20]]
    with pytest.raises(CurveError):
        validate_curve_year(bad_curve, time(6, 45), time(8, 0), location=TEST_LOCATION)


def test_curve_wrap_rule_explicit_vs_hold(house_config) -> None:
    living = house_config.profiles["living"]
    lamps = house_config.profiles["lamps"]

    # Living starts with 00:00 -> interpolates 23:30 (20) -> 24:00 (5)
    t_2345 = datetime(2026, 12, 2, 23, 45, tzinfo=HOME_TZ)
    val_living = evaluate_curve(
        living.curve, t_2345, house_config.wake_workday, house_config.wake_weekend, location=TEST_LOCATION
    )
    assert pytest.approx(val_living, abs=0.01) == 12.5

    # Lamps starts with sunset-60 (not 00:00) -> holds 35 after 23:30 and before sunset-60
    val_lamps_late = evaluate_curve(
        lamps.curve, t_2345, house_config.wake_workday, house_config.wake_weekend, location=TEST_LOCATION
    )
    assert val_lamps_late == 35.0
    t_early = datetime(2026, 12, 2, 10, 0, tzinfo=HOME_TZ)
    val_lamps_early = evaluate_curve(
        lamps.curve, t_early, house_config.wake_workday, house_config.wake_weekend, location=TEST_LOCATION
    )
    assert val_lamps_early == 35.0


def test_utility_step_interpolation(house_config) -> None:
    util = house_config.profiles["utility"]
    t_0629 = datetime(2026, 12, 2, 6, 29, tzinfo=HOME_TZ)
    t_0630 = datetime(2026, 12, 2, 6, 30, tzinfo=HOME_TZ)
    t_2059 = datetime(2026, 12, 2, 20, 59, tzinfo=HOME_TZ)
    t_2100 = datetime(2026, 12, 2, 21, 0, tzinfo=HOME_TZ)
    assert evaluate_curve(util.curve, t_0629, time(6, 45), time(8, 0), interp=util.interp, location=TEST_LOCATION) == 20.0
    assert evaluate_curve(util.curve, t_0630, time(6, 45), time(8, 0), interp=util.interp, location=TEST_LOCATION) == 80.0
    assert evaluate_curve(util.curve, t_2059, time(6, 45), time(8, 0), interp=util.interp, location=TEST_LOCATION) == 80.0
    assert evaluate_curve(util.curve, t_2100, time(6, 45), time(8, 0), interp=util.interp, location=TEST_LOCATION) == 20.0


def test_cct_mired_interpolation_and_clamp(house_config) -> None:
    lt_482 = house_config.lights_by_id[482]
    # At 21:00 curve asks 2200 K, clamped to 482's [2500, 9000]
    k_2100 = desired_cct(lt_482, datetime(2026, 12, 2, 21, 30, tzinfo=HOME_TZ), house_config)
    assert k_2100 == 2500
    # At 12:00 curve is 4000 K
    k_1200 = desired_cct(lt_482, datetime(2026, 12, 2, 12, 0, tzinfo=HOME_TZ), house_config)
    assert k_1200 == 4000


def test_daylight_own_light_fallback_and_hysteresis(house_config) -> None:
    dl = DaylightTracker(house_config)
    t0 = datetime(2026, 6, 20, 14, 0, tzinfo=HOME_TZ)

    # Fewer than 3 samples -> sun elevation fallback (June 14:00 elev > 20 deg -> 0.0)
    fac, est, fb = dl.factor("living_room", t0)
    assert fb is True and fac == 0.0 and est is None

    # Add 3 samples with lights at 50 (own_light = 11.0) and raw lux = 13.0 -> est = 2.0 -> factor = 1.0
    dl.record_lux("living_room", t0, 13.0, 50.0)
    dl.record_lux("living_room", t0 + timedelta(seconds=10), 13.1, 50.0)
    dl.record_lux("living_room", t0 + timedelta(seconds=20), 13.0, 50.0)
    fac, est, fb = dl.factor("living_room", t0 + timedelta(seconds=20))
    assert fb is False
    assert pytest.approx(est, abs=0.01) == 2.0
    assert pytest.approx(fac, abs=0.01) == 1.0

    # Outside sunrise-30..sunset+60 window -> factor always 1.0
    night_t = datetime(2026, 6, 20, 23, 0, tzinfo=HOME_TZ)
    fac_n, _, fb_n = dl.factor("living_room", night_t)
    assert fac_n == 1.0 and fb_n is False

    # On-from-off 3-minute hysteresis
    assert dl.update_on_from_off_timer("living_room", t0, True, True, 0.5) is False
    assert dl.update_on_from_off_timer("living_room", t0 + timedelta(seconds=179), True, True, 0.5) is False
    assert dl.update_on_from_off_timer("living_room", t0 + timedelta(seconds=180), True, True, 0.5) is True
    # Dipping below 0.25 resets timer
    assert dl.update_on_from_off_timer("living_room", t0 + timedelta(seconds=190), True, True, 0.2) is False
    assert dl.update_on_from_off_timer("living_room", t0 + timedelta(seconds=200), True, True, 0.5) is False


def test_own_lights_at_dusk_are_not_read_as_daylight(house_config) -> None:
    """2026-12-21 16:15: 2.4 lx, then 18.9 lx with the lights at 67. The old table called 11 lx of that daylight and
    dimmed the room to 34 while it got dark."""
    dl = DaylightTracker(house_config)
    t0 = datetime(2026, 12, 21, 16, 16, tzinfo=HOME_TZ)
    for i in range(4):
        dl.record_lux("living_room", t0 + timedelta(seconds=10 * i), 18.9, 67.0)
    fac, est, fb = dl.factor("living_room", t0 + timedelta(seconds=30))
    assert fb is False and est < 2.5 and fac > 0.95


def test_shipped_house_yaml_outdoor_estimate_fallback(house_config) -> None:
    outdoor = house_config.outdoor_estimate
    assert outdoor is not None and outdoor.dark == 5000 and outdoor.bright == 17000
    dl = DaylightTracker(house_config)
    t0 = datetime(2026, 6, 20, 14, 0, tzinfo=HOME_TZ)
    # No room lux samples: the Open-Meteo estimate must drive the factor, not the sun curve.
    dl.update_estimate(t0, 7000.0)
    fac, est, fb = dl.factor("living_room", t0)
    assert fb is True and est == 7000.0
    assert fac == pytest.approx((outdoor.bright - 7000.0) / (outdoor.bright - outdoor.dark), abs=0.001)


def test_desired_min_on_floor_and_caps(house_config) -> None:
    lt_331 = house_config.lights_by_id[331]
    t = datetime(2026, 6, 20, 14, 0, tzinfo=HOME_TZ)
    # Occupied with light already ON and daylight factor 0 -> holds at min_on (1)
    tgt_on = desired(lt_331, t, house_config, "people", daylight_factor=0.0, is_light_on=True)
    assert tgt_on.level == 1
    # Occupied with light OFF and daylight factor 0 -> stays 0
    tgt_off = desired(lt_331, t, house_config, "people", daylight_factor=0.0, is_light_on=False)
    assert tgt_off.level == 0
    # Light 337 capped at max 30
    lt_337 = house_config.lights_by_id[337]
    tgt_337 = desired(lt_337, datetime(2026, 12, 2, 17, 30, tzinfo=HOME_TZ), house_config, "people")
    assert tgt_337.level == 30


def test_drift_step_1_to_45() -> None:
    """Required check: drift step from 1 to 45 obeys S3 and matches ~15 min ramp."""
    lvl = 1
    steps = 0
    history = [lvl]
    while lvl < 45:
        nxt = next_drift_level(lvl, 45)
        delta = nxt - lvl
        cap = min(4, max(1, math.floor(lvl * 0.15)))
        assert 1 <= delta <= cap
        lvl = nxt
        steps += 1
        history.append(lvl)
    assert lvl == 45
    assert history[:14] == list(range(1, 15))
    # 29 steps * 30s = 14.5 minutes ("about 16 minutes" in spec 7)
    assert 25 <= steps <= 35
    assert drift_step(45, 45) == 0


def test_60s_split_stepped_fade() -> None:
    t0 = datetime(2026, 12, 2, 23, 30, tzinfo=HOME_TZ)
    end = t0 + timedelta(minutes=30)
    curr = 35
    steps = []
    now = t0
    for _ in range(30):
        nxt, ms = stepped_fade_next_target(curr, 0, now, end)
        assert 1000 <= ms <= 60000
        steps.append(curr - nxt)
        curr = nxt
        now += timedelta(seconds=60)
    assert curr == 0
    assert set(steps) <= {1, 2}
    assert sum(steps) == 35
