"""Curves, time expression grammar, list-order resolution, and interpolation (spec 4.1)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from functools import lru_cache
import math
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from astral import Observer
from astral.sun import elevation as sun_elevation_deg
from astral.sun import sun

HOME_TZ_NAME = "America/New_York"
HOME_TZ = ZoneInfo(HOME_TZ_NAME)

_TIME_EXPR_RE = re.compile(
    r"^(?:(\d{2}):(\d{2})|(sunrise|sunset|wake)(?:([+-])(\d+))?)$"
)


class CurveError(ValueError):
    """Raised when a curve or time expression is invalid or slides > 3 hours."""


@dataclass(frozen=True)
class LocationConfig:
    lat: float
    lon: float
    tz_name: str

    def __post_init__(self) -> None:
        if isinstance(self.lat, bool) or not isinstance(self.lat, (int, float)) or not math.isfinite(self.lat) or not (-90.0 <= self.lat <= 90.0):
            raise ValueError(f"location.lat must be a finite number in [-90, 90], got {self.lat!r}")
        if isinstance(self.lon, bool) or not isinstance(self.lon, (int, float)) or not math.isfinite(self.lon) or not (-180.0 <= self.lon <= 180.0):
            raise ValueError(f"location.lon must be a finite number in [-180, 180], got {self.lon!r}")
        if not isinstance(self.tz_name, str) or not self.tz_name.strip():
            raise ValueError(f"location.tz must be a non-empty IANA timezone name, got {self.tz_name!r}")
        try:
            ZoneInfo(self.tz_name)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"location.tz: unknown timezone {self.tz_name!r}") from exc

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.tz_name)

    @property
    def observer(self) -> Observer:
        return Observer(latitude=self.lat, longitude=self.lon)


def _require_location(location: LocationConfig | None) -> LocationConfig:
    if location is None:
        raise CurveError("location is required: supply a LocationConfig from private house config")
    if not isinstance(location, LocationConfig):
        raise CurveError(f"location must be a LocationConfig, got {type(location).__name__}")
    return location


def round_half_up(value: float) -> int:
    """Round half up to nearest integer (spec section 4)."""
    return int(math.floor(value + 0.5))


def parse_hhmm(expr: str) -> time:
    """Parse strict HH:MM string."""
    m = re.fullmatch(r"(\d{2}):(\d{2})", expr.strip())
    if not m:
        raise CurveError(f"Invalid HH:MM time: {expr!r}")
    hh, mm = int(m.group(1)), int(m.group(2))
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise CurveError(f"Out of range HH:MM time: {expr!r}")
    return time(hh, mm)


def parse_time_expr(expr: str) -> tuple[str, int]:
    """Validate and parse a time expression ('HH:MM', 'sunrise+-N', 'sunset+-N', 'wake+-N')."""
    s = str(expr).strip()
    m = _TIME_EXPR_RE.fullmatch(s)
    if not m:
        raise CurveError(f"Invalid time expression: {expr!r}")
    if m.group(1) is not None:
        hh, mm = int(m.group(1)), int(m.group(2))
        if not (0 <= hh <= 23 and 0 <= mm <= 59):
            raise CurveError(f"Out of range HH:MM time: {expr!r}")
        return ("hhmm", hh * 60 + mm)
    kind = m.group(3)
    offset = 0
    if m.group(4) is not None:
        offset = int(m.group(5))
        if m.group(4) == "-":
            offset = -offset
    return (kind, offset)


def is_workday(d: date) -> bool:
    """Monday (0) through Friday (4) are workdays (spec 4.1)."""
    return d.weekday() < 5


@lru_cache(maxsize=512)
def sun_times_for_date(
    d: date, location: LocationConfig
) -> tuple[datetime, datetime]:
    """Return local (sunrise, sunset) datetimes for date d."""
    loc = _require_location(location)
    s = sun(loc.observer, date=d, tzinfo=loc.tz)
    return s["sunrise"], s["sunset"]


def sun_elevation(dt: datetime, location: LocationConfig) -> float:
    """Return solar elevation in degrees at aware datetime dt."""
    loc = _require_location(location)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=loc.tz)
    return float(sun_elevation_deg(loc.observer, dt))


def resolve_time_expr(
    expr: str,
    d: date,
    wake_workday: time,
    wake_weekend: time,
    location: LocationConfig,
    sun_cache: dict[date, tuple[datetime, datetime]] | None = None,
) -> datetime:
    """Resolve a time expression on local date d to a timezone-aware datetime."""
    loc = _require_location(location)
    kind, val = parse_time_expr(expr)
    tz = loc.tz
    if kind == "hhmm":
        return datetime.combine(d, time(val // 60, val % 60), tzinfo=tz)
    if kind == "wake":
        w = wake_workday if is_workday(d) else wake_weekend
        return datetime.combine(d, w, tzinfo=tz) + timedelta(minutes=val)
    if sun_cache is not None and d in sun_cache:
        sr, ss = sun_cache[d]
    else:
        sr, ss = sun_times_for_date(d, loc)
        if sun_cache is not None:
            sun_cache[d] = (sr, ss)
    base = sr if kind == "sunrise" else ss
    return base + timedelta(minutes=val)


@dataclass(frozen=True)
class ResolvedAnchor:
    expr: str
    raw_time: datetime
    time: datetime
    value: float


@lru_cache(maxsize=1024)
def _resolve_curve_anchors_cached(
    anchors_tuple: tuple[tuple[str, float], ...],
    d: date,
    wake_workday: time,
    wake_weekend: time,
    location: LocationConfig,
    max_slide_minutes: int,
) -> tuple[ResolvedAnchor, ...]:
    resolved: list[ResolvedAnchor] = []
    prev_t: datetime | None = None
    for expr, value in anchors_tuple:
        raw_t = resolve_time_expr(
            expr, d, wake_workday, wake_weekend, location=location
        )
        t = raw_t
        if prev_t is not None and t < prev_t + timedelta(minutes=1):
            t = prev_t + timedelta(minutes=1)
        slide_sec = (t - raw_t).total_seconds()
        if slide_sec > max_slide_minutes * 60:
            raise CurveError(
                f"Anchor {expr!r} on {d.isoformat()} slid {slide_sec / 60:.1f} min (> {max_slide_minutes} min)"
            )
        resolved.append(ResolvedAnchor(expr=expr, raw_time=raw_t, time=t, value=float(value)))
        prev_t = t
    return tuple(resolved)


def resolve_curve_anchors(
    anchors: list[tuple[str, float]],
    d: date,
    wake_workday: time,
    wake_weekend: time,
    location: LocationConfig,
    max_slide_minutes: int = 180,
    sun_cache: dict[date, tuple[datetime, datetime]] | None = None,
) -> list[ResolvedAnchor]:
    """Resolve curve anchors in list order for date d, enforcing monotonic >= 1 min spacing."""
    loc = _require_location(location)
    if not anchors:
        raise CurveError("Curve cannot be empty")
    return list(
        _resolve_curve_anchors_cached(
            tuple((str(e), float(v)) for e, v in anchors),
            d,
            wake_workday,
            wake_weekend,
            loc,
            max_slide_minutes,
        )
    )


def validate_curve_year(
    anchors: list[tuple[str, float]],
    wake_workday: time,
    wake_weekend: time,
    year: int = 2026,
    location: LocationConfig | None = None,
) -> None:
    """Validate curve on the 21st of every month for both workday and weekend wake times (spec 4.1)."""
    loc = _require_location(location)
    sun_cache: dict[date, tuple[datetime, datetime]] = {}
    for month in range(1, 13):
        d = date(year, month, 21)
        # Validate with workday wake (pass both as workday & weekend to force testing both)
        resolve_curve_anchors(
            anchors, d, wake_workday, wake_workday, location=loc, sun_cache=sun_cache
        )
        resolve_curve_anchors(
            anchors, d, wake_weekend, wake_weekend, location=loc, sun_cache=sun_cache
        )


def evaluate_curve(
    anchors: list[tuple[str, float]],
    now: datetime,
    wake_workday: time,
    wake_weekend: time,
    interp: str = "linear",
    is_cct: bool = False,
    location: LocationConfig | None = None,
    sun_cache: dict[date, tuple[datetime, datetime]] | None = None,
) -> float:
    """Evaluate a curve (level or CCT) at aware datetime now."""
    loc = _require_location(location)
    if now.tzinfo is None:
        now = now.replace(tzinfo=loc.tz)
    else:
        now = now.astimezone(loc.tz)
    d = now.date()
    resolved = resolve_curve_anchors(
        anchors, d, wake_workday, wake_weekend, location=loc, sun_cache=sun_cache
    )
    explicit_wrap = anchors[0][0].strip() == "00:00"

    if now < resolved[0].time:
        previous = resolve_curve_anchors(
            anchors, d - timedelta(days=1), wake_workday, wake_weekend,
            location=loc, sun_cache=sun_cache,
        )
        for a0, a1 in zip(previous, previous[1:]):
            if a0.time <= now < a1.time:
                if interp == "step":
                    return a0.value
                frac = (now - a0.time) / (a1.time - a0.time)
                return _interp_value(a0.value, a1.value, frac, is_cct=is_cct)
        if not explicit_wrap:
            return previous[-1].value
        return resolved[0].value

    for i in range(len(resolved) - 1):
        a0, a1 = resolved[i], resolved[i + 1]
        if a0.time <= now < a1.time:
            if interp == "step":
                return a0.value
            span = (a1.time - a0.time).total_seconds()
            if span <= 0:
                return a1.value
            frac = (now - a0.time).total_seconds() / span
            return _interp_value(a0.value, a1.value, frac, is_cct=is_cct)

    # At or after last anchor today
    last = resolved[-1]
    if not explicit_wrap or interp == "step":
        return last.value

    # Explicit wrap from last anchor today to 00:00 tomorrow (first anchor's value)
    next_midnight = datetime.combine(d + timedelta(days=1), time(0, 0), tzinfo=loc.tz)
    if last.time >= next_midnight:
        return last.value
    span = (next_midnight - last.time).total_seconds()
    frac = (now - last.time).total_seconds() / span
    frac = max(0.0, min(1.0, frac))
    return _interp_value(last.value, resolved[0].value, frac, is_cct=is_cct)


def _interp_value(v0: float, v1: float, frac: float, is_cct: bool = False) -> float:
    if not is_cct:
        return v0 + frac * (v1 - v0)
    # Spec 4.1: interpolate CCT in mired (1e6 / kelvin)
    m0 = 1_000_000.0 / v0
    m1 = 1_000_000.0 / v1
    m = m0 + frac * (m1 - m0)
    return 1_000_000.0 / m
