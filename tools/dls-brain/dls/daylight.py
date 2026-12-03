"""Daylight estimate, factor, sun-elevation fallback, and 3-minute on-from-off timer (spec 4.2)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from statistics import median

from dls.config import DaylightConfig, HouseConfig, RoomConfig
from dls.curve import DEFAULT_LOCATION, LocationConfig, sun_elevation, sun_times_for_date


def clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def own_light_lux(table: list[tuple[float, float]], expected_level: float) -> float:
    """Piecewise-linear interpolation of own_light([[level, lux], ...])."""
    if not table:
        return 0.0
    lvl = clamp(expected_level, 0.0, 100.0)
    if lvl <= table[0][0]:
        return table[0][1]
    for i in range(len(table) - 1):
        x0, y0 = table[i]
        x1, y1 = table[i + 1]
        if x0 <= lvl <= x1:
            if x1 == x0:
                return y1
            frac = (lvl - x0) / (x1 - x0)
            return y0 + frac * (y1 - y0)
    return table[-1][1]


def sun_elevation_factor(now: datetime, location: LocationConfig = DEFAULT_LOCATION) -> float:
    """Fallback factor: 1.0 below 0 deg, 0.0 above 20 deg, linear between (spec 4.2)."""
    elev = sun_elevation(now, location=location)
    if elev <= 0.0:
        return 1.0
    if elev >= 20.0:
        return 0.0
    return clamp((20.0 - elev) / 20.0, 0.0, 1.0)


@dataclass
class LuxSample:
    time: datetime
    lux: float
    expected_level: float


@dataclass
class RoomDaylightState:
    """Volatile (non-persisted) daylight state per room (spec section 5)."""

    samples: list[LuxSample] = field(default_factory=list)
    on_from_off_since: datetime | None = None

    def add_sample(self, now: datetime, lux: float, expected_level: float) -> None:
        self.samples.append(LuxSample(time=now, lux=lux, expected_level=expected_level))
        cutoff = now - timedelta(minutes=30)
        self.samples = [s for s in self.samples if s.time >= cutoff]

    def recent_5m(self, now: datetime) -> list[LuxSample]:
        cutoff = now - timedelta(minutes=5)
        return [s for s in self.samples if cutoff <= s.time <= now]

    def lux_unchanged_30m(self, now: datetime) -> bool:
        """True if samples span >= 30 minutes (within buffer) and all lux values match."""
        if len(self.samples) < 2:
            return False
        # Check if oldest sample in ~30 min window is at least 30m old (or >= 29m59s)
        # Wait: we prune < now - 30m, so check if we have samples spanning >= 29m
        # Actually keep 31m in add_sample? Let's compare against first sample >= 30m ago?
        # Simpler: keep 35m of samples, check last 30m span >= 30m.
        recent_30 = [s for s in self.samples if now - timedelta(minutes=30) <= s.time <= now]
        if len(recent_30) < 2:
            return False
        span = (now - recent_30[0].time).total_seconds()
        if span < 30 * 60:
            return False
        first_val = recent_30[0].lux
        return all(s.lux == first_val for s in recent_30)


class DaylightTracker:
    """Computes daylight factors and tracks on-from-off 3-minute timers."""

    def __init__(self, config: HouseConfig) -> None:
        self.config = config
        self.rooms: dict[str, RoomDaylightState] = {
            rid: RoomDaylightState() for rid in config.rooms
        }

    def record_lux(
        self, room_id: str, now: datetime, lux: float, expected_level: float
    ) -> None:
        st = self.rooms.setdefault(room_id, RoomDaylightState())
        st.samples.append(LuxSample(time=now, lux=lux, expected_level=expected_level))
        cutoff = now - timedelta(minutes=35)
        st.samples = [s for s in st.samples if s.time >= cutoff]

    def in_daylight_window(self, now: datetime) -> bool:
        """Daylight factor applies only between sunrise-30 and sunset+60 (spec 4.2)."""
        loc = self.config.location
        local_now = now.astimezone(loc.tz) if now.tzinfo else now.replace(tzinfo=loc.tz)
        sr, ss = sun_times_for_date(local_now.date(), location=loc)
        return (sr - timedelta(minutes=30)) <= local_now <= (ss + timedelta(minutes=60))

    def factor(self, room_id: str, now: datetime) -> tuple[float, float | None, bool]:
        """Return (factor, estimate_lux_or_None, used_fallback)."""
        room: RoomConfig = self.config.rooms[room_id]
        profile = self.config.profiles[room.profile]
        if not profile.daylight or room.daylight is None:
            return (1.0, None, False)
        if not self.in_daylight_window(now):
            return (1.0, None, False)

        dl: DaylightConfig = room.daylight
        st = self.rooms.setdefault(room_id, RoomDaylightState())
        recent_5 = st.recent_5m(now)
        # SPEC-QUESTION 6: lux sample buffer is non-persisted (Section 5 Row 13), so after a daytime
        # restart < 3 samples triggers sun-elevation fallback even during a storm (tensions with S6).
        if len(recent_5) < 3 or st.lux_unchanged_30m(now):
            return (
                sun_elevation_factor(now, location=self.config.location),
                None,
                True,
            )

        corrected = [
            s.lux - own_light_lux(dl.own_light, s.expected_level) for s in recent_5
        ]
        est = float(median(corrected))
        fac = clamp((dl.bright - est) / (dl.bright - dl.dark), 0.0, 1.0)
        return (fac, est, False)

    def update_on_from_off_timer(
        self,
        room_id: str,
        now: datetime,
        is_occupied: bool,
        any_non_overridden_at_zero: bool,
        factor: float,
    ) -> bool:
        """Return True when on-from-off 3-minute hysteresis has elapsed (spec 4.2)."""
        st = self.rooms.setdefault(room_id, RoomDaylightState())
        if not is_occupied or not any_non_overridden_at_zero:
            st.on_from_off_since = None
            return False
        if factor < 0.25:
            st.on_from_off_since = None
            return False
        if st.on_from_off_since is None:
            st.on_from_off_since = now
        return (now - st.on_from_off_since) >= timedelta(minutes=3)

    def reset_on_from_off(self, room_id: str) -> None:
        st = self.rooms.get(room_id)
        if st is not None:
            st.on_from_off_since = None
