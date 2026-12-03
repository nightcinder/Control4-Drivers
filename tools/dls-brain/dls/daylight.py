"""Daylight estimate, factor, sun-elevation fallback, and 3-minute on-from-off timer (spec 4.2)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from statistics import median

from dls.config import DaylightConfig, HouseConfig, RoomConfig
from dls.curve import DEFAULT_LOCATION, LocationConfig, sun_elevation, sun_times_for_date
from dls.state import PersistedState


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
class RoomDaylightState:
    on_from_off_since: datetime | None = None
    samples: list[tuple[datetime, float, float]] = field(default_factory=list)
    connected: bool = False


class DaylightTracker:
    """Computes daylight factors and tracks on-from-off 3-minute timers."""

    def __init__(self, config: HouseConfig, state: PersistedState | None = None) -> None:
        self.config = config
        self.rooms: dict[str, RoomDaylightState] = {
            rid: RoomDaylightState(samples=state.rooms[rid].lux_samples)
            if state is not None and rid in state.rooms else RoomDaylightState()
            for rid in config.rooms
        }

    def record_lux(
        self, room_id: str, now: datetime, lux: float, expected_level: float
    ) -> None:
        st = self.rooms[room_id]
        st.connected = True
        st.samples.append((now, lux, expected_level))
        self.prune(room_id, now)

    def prune(self, room_id: str, now: datetime) -> None:
        samples = self.rooms[room_id].samples
        cutoff = now - timedelta(minutes=5)
        if samples and samples[0][0] < cutoff:
            samples[:] = [sample for sample in samples if sample[0] >= cutoff]

    def sample_due(self, room_id: str, now: datetime) -> bool:
        samples = self.rooms[room_id].samples
        slot = int(now.timestamp()) // 10
        return not samples or int(samples[-1][0].timestamp()) // 10 < slot

    def lose_sensor(self, room_id: str) -> None:
        st = self.rooms[room_id]
        st.connected = False
        st.samples.clear()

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
        st = self.rooms[room_id]
        self.prune(room_id, now)
        if not st.connected or len(st.samples) < 3:
            return (
                sun_elevation_factor(now, location=self.config.location),
                None,
                True,
            )

        corrected = [
            lux - own_light_lux(dl.own_light, level) for _, lux, level in st.samples
        ]
        est = max(0.0, float(median(corrected)))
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
