"""parse_duration refuses every value it cannot turn into a timedelta with ConfigError, never ValueError or OverflowError."""

from datetime import timedelta
from pathlib import Path

import pytest
import yaml

from dls.config import ConfigError, load_config_dict, parse_duration
from tests.conftest import TEST_LOCATION

HOUSE_YAML = Path(__file__).resolve().parents[1] / "config" / "house.yaml"

BAD_NUMBERS = [float("nan"), float("inf"), float("-inf"), 1e300, 10**400]
BAD_STRINGS = ["9" * 400 + "s", "9" * 400 + "ms", "1" + "0" * 400 + "h", "1e300s"]


@pytest.mark.parametrize("raw", BAD_NUMBERS + BAD_STRINGS)
def test_parse_duration_out_of_range_is_config_error(raw):
    with pytest.raises(ConfigError):
        parse_duration(raw)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("90s", timedelta(seconds=90)),
        ("1000ms", timedelta(milliseconds=1000)),
        ("20m", timedelta(minutes=20)),
        ("4h", timedelta(hours=4)),
        (0, timedelta(0)),
        (20, timedelta(seconds=20)),
        (2.5, timedelta(seconds=2.5)),
    ],
)
def test_parse_duration_valid_values_unchanged(raw, expected):
    assert parse_duration(raw) == expected


def _house():
    return yaml.safe_load(HOUSE_YAML.read_text(encoding="utf-8"))


@pytest.mark.parametrize("key", ["off_delay", "off_delay_held", "off_delay_night"])
@pytest.mark.parametrize("bad", [float("nan"), float("inf"), 1e300, "9" * 400 + "s"])
@pytest.mark.parametrize("where", ["profile", "room"])
def test_unreadable_nonfinite_off_delay_refuses_only_its_item(key, bad, where):
    raw = _house()
    if where == "profile":
        raw["profiles"]["living"][key] = bad
        refused = {"living_room"}
    else:
        raw["rooms"]["laundry"][key] = bad
        refused = {"laundry"}
    config = load_config_dict(raw, location=TEST_LOCATION)
    assert refused.isdisjoint(config.rooms), sorted(config.rooms)
    assert refused <= set(config.room_errors), sorted(config.room_errors)
    assert set(config.rooms) >= {"downstairs_lamps", "guest_bedroom", "upstairs"} - refused


@pytest.mark.parametrize("key", ["vacation_jitter"])
@pytest.mark.parametrize("bad", [float("nan"), float("inf"), 1e300])
def test_top_level_nonfinite_duration_fails_load_with_config_error(key, bad):
    raw = _house()
    raw[key] = bad
    with pytest.raises(ConfigError):
        load_config_dict(raw, location=TEST_LOCATION)


def test_readable_nonzero_off_delay_still_refused_next_to_nonfinite():
    raw = _house()
    raw["profiles"]["living"]["off_delay"] = float("nan")
    raw["profiles"]["living"]["off_delay_held"] = "20m"
    with pytest.raises(ConfigError):
        load_config_dict(raw, location=TEST_LOCATION)


@pytest.mark.parametrize("text", [".nan", ".inf", "-.inf"])
def test_yaml_nonfinite_scalars_are_config_errors(text):
    """The values a YAML file really gives: .nan and .inf load as floats and must be refused as ConfigError."""
    raw = yaml.safe_load(f"off_delay: {text}\n")
    with pytest.raises(ConfigError):
        parse_duration(raw["off_delay"])


def test_huge_digit_string_message_says_out_of_range():
    with pytest.raises(ConfigError, match="out of range"):
        parse_duration("9" * 400 + "s")
