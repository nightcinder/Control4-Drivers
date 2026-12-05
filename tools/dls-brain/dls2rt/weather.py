"""Open-Meteo outdoor radiation, the daylight fallback when a room has no lux of its own (spec 7.4, OR13)."""

from __future__ import annotations

from datetime import UTC, datetime
import json
import logging
from urllib.parse import urlencode
from urllib.request import urlopen

from dls.brain import OutdoorEstimateEvent

LOG = logging.getLogger(__name__)

URL = "https://api.open-meteo.com/v1/forecast"
FIELDS = ("shortwave_radiation", "direct_radiation", "diffuse_radiation", "direct_normal_irradiance")
FETCH_INTERVAL_S = 600
TIMEOUT_S = 10


def request_url(location) -> str:
    query = {
        "latitude": f"{location.lat:.4f}",
        "longitude": f"{location.lon:.4f}",
        "current": ",".join(FIELDS),
        "timezone": "UTC",
    }
    return f"{URL}?{urlencode(query)}"


def parse_current(payload) -> OutdoorEstimateEvent | None:
    """The newest reading in an Open-Meteo `current` block, or None when it is missing or malformed."""
    try:
        current = payload["current"]
        measured_at = datetime.fromisoformat(current["time"]).replace(tzinfo=UTC)
        values = [float(current[name]) for name in FIELDS]
    except (KeyError, TypeError, ValueError):
        return None
    if any(value != value or value < 0 or value == float("inf") for value in values):
        return None
    return OutdoorEstimateEvent(measured_at, *values)


def fetch(location, *, opener=urlopen) -> OutdoorEstimateEvent | None:
    """One request. Any failure is logged and gives None: the sun curve then stays the daylight source."""
    try:
        with opener(request_url(location), timeout=TIMEOUT_S) as response:
            return parse_current(json.load(response))
    except Exception as exc:  # network, TLS, JSON: none of them may stop the brain
        LOG.warning("Open-Meteo fetch failed (%s)", type(exc).__name__)
        return None
