"""Daylight estimate, factor, sun-elevation fallback, and 3-minute on-from-off timer (spec 4.2)."""

from __future__ import annotations

from collections import deque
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
    obscured_since: datetime | None = None
    last_factor: tuple[float, float | None, bool] | None = None
    restart_warmup: bool = False


class DaylightTracker:
    """Computes daylight factors and tracks on-from-off 3-minute timers."""

    def __init__(self, config: HouseConfig, state: PersistedState | None = None) -> None:
        self.config = config
        self.rooms: dict[str, RoomDaylightState] = {
            rid: RoomDaylightState(samples=state.rooms[rid].lux_samples)
            if state is not None and rid in state.rooms else RoomDaylightState()
            for rid in config.rooms
        }
        self.outdoor_reading: tuple[datetime, float] | None = None
        self.outdoor_samples: deque[tuple[datetime, float]] = deque()

    def update_outdoor_sensor(self, sensor_id: str, now: datetime, lux: float) -> None:
        if self.config.outdoor_lux is not None and sensor_id == self.config.outdoor_lux.sensor:
            self.outdoor_reading = (now, lux)

    def lose_outdoor_sensor(self, sensor_id: str) -> None:
        if self.config.outdoor_lux is not None and sensor_id == self.config.outdoor_lux.sensor:
            self.outdoor_reading = None
            self.outdoor_samples.clear()

    def sample_outdoor(self, now: datetime) -> None:
        cutoff = now - timedelta(minutes=5)
        if self.outdoor_reading is None or self.outdoor_reading[0] < cutoff:
            self.outdoor_samples.clear()
            return
        while self.outdoor_samples and self.outdoor_samples[0][0] < cutoff:
            self.outdoor_samples.popleft()
        if not self.outdoor_samples or int(self.outdoor_samples[-1][0].timestamp()) // 10 < int(now.timestamp()) // 10:
            self.outdoor_samples.append((now, self.outdoor_reading[1]))

    def set_obscured(self, room_id: str, now: datetime, obscured: bool) -> None:
        st = self.rooms[room_id]
        if obscured:
            if st.obscured_since is None:
                st.obscured_since = now
        elif st.obscured_since is not None:
            if st.on_from_off_since is not None:
                st.on_from_off_since += now - st.obscured_since
            st.obscured_since = None

    def record_lux(
        self, room_id: str, now: datetime, lux: float, expected_level: float
    ) -> None:
        st = self.rooms[room_id]
        st.connected = True
        st.samples.append((now, lux, expected_level))
        self.prune(room_id, now)
        if len(st.samples) >= 3:
            st.restart_warmup = False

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

    def factor(self, room_id: str, now: datetime, *, walk_in: bool = False) -> tuple[float, float | None, bool]:
        """Return (factor, estimate_lux_or_None, used_fallback)."""
        room: RoomConfig = self.config.rooms[room_id]
        profile = self.config.profiles[room.profile]
        if not profile.daylight or room.daylight is None:
            return (1.0, None, False)
        if not self.in_daylight_window(now):
            return (1.0, None, False)

        dl: DaylightConfig = room.daylight
        st = self.rooms[room_id]
        if st.obscured_since is not None and st.last_factor is not None:
            return st.last_factor
        self.prune(room_id, now)
        if st.obscured_since is None and st.connected and len(st.samples) >= (2 if walk_in else 3):
            est = max(0.0, float(median(
                lux - own_light_lux(dl.own_light, level) for _, lux, level in st.samples
            )))
            result = (clamp((dl.bright - est) / (dl.bright - dl.dark), 0.0, 1.0), est, False)
        else:
            outdoor = self.config.outdoor_lux
            if outdoor is not None and self.outdoor_samples:
                est = median(lux for _, lux in self.outdoor_samples)
                result = (clamp((outdoor.bright - est) / (outdoor.bright - outdoor.dark), 0.0, 1.0), None, True)
            else:
                result = (sun_elevation_factor(now, location=self.config.location), None, True)
        if not walk_in:
            st.last_factor = result
        return result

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
        if st.obscured_since is not None:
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
