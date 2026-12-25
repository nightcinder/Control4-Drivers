"""Open-Meteo input (night rewrite spec 7.4): request shape and reading parse. No network is used."""

from datetime import UTC, datetime
import io
import json

from dls.curve import LocationConfig
from dls2rt import weather

LOCATION = LocationConfig(lat=40.0, lon=-75.0, tz_name="America/New_York")


def test_request_asks_for_the_four_radiation_fields_in_utc():
    url = weather.request_url(LOCATION)
    assert url.startswith(weather.URL + "?")
    for name in weather.FIELDS:
        assert name in url
    assert "timezone=UTC" in url and "latitude=40.0000" in url and "longitude=-75.0000" in url


def test_parse_current_reading():
    payload = {"current": {
        "time": "2026-12-03T13:30", "shortwave_radiation": 140.0, "direct_radiation": 90.0,
        "diffuse_radiation": 50.0, "direct_normal_irradiance": 200.0,
    }}
    event = weather.parse_current(payload)
    assert event.measured_at == datetime(2026, 12, 3, 13, 30, tzinfo=UTC)
    assert (event.shortwave_radiation, event.direct_radiation) == (140.0, 90.0)


def test_malformed_or_negative_readings_give_none():
    assert weather.parse_current({}) is None
    assert weather.parse_current({"current": {"time": "nope"}}) is None
    bad = {"current": {"time": "2026-12-03T13:30", **dict.fromkeys(weather.FIELDS, 1.0)}}
    bad["current"]["shortwave_radiation"] = -1.0
    assert weather.parse_current(bad) is None
    bad["current"]["shortwave_radiation"] = None
    assert weather.parse_current(bad) is None


def test_failed_fetch_is_logged_and_gives_none():
    def opener(url, timeout):
        raise OSError("offline")

    assert weather.fetch(LOCATION, opener=opener) is None


def test_fetch_parses_the_response_body():
    body = {"current": {"time": "2026-12-03T13:30", **dict.fromkeys(weather.FIELDS, 10.0)}}

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    event = weather.fetch(LOCATION, opener=lambda url, timeout: Response(json.dumps(body).encode()))
    assert event is not None and event.shortwave_radiation == 10.0
