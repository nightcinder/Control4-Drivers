"""Vacation Pattern (docs/presence-night-rewrite-spec.md v4.4, section 7.8, OR26), ported from DLS 1 1.15.0.

A per-day shift of every scheduled off time (the end of each `hours` window and each away lamp `until`), so an empty
house does not switch off at the same minute each night. The offset uses the DLS 1 hash bit for bit, so both
implementations give the same minute on the same date. It is 0..J minutes (J = `vacation_jitter`), always later,
the same for every room, and an off time never crosses noon or midnight (DLS 1 `shiftOffMin`).
"""

from __future__ import annotations

from datetime import datetime, time, timedelta

from dls.config import HouseConfig

HASH_MULTIPLIER = 2654435761
HASH_MODULUS = 1000003


def jitter_minutes(config: HouseConfig) -> int:
    return max(0, int(config.vacation_jitter.total_seconds() // 60))


def offset_minutes(now: datetime, config: HouseConfig, enabled: bool) -> int:
    """The DLS 1 offset for the local date of `now`; 0 while the switch is Off or the jitter is 0."""
    jitter = jitter_minutes(config)
    if not enabled or jitter <= 0:
        return 0
    tz = config.location.tz
    local = now.astimezone(tz) if now.tzinfo else now.replace(tzinfo=tz)
    midnight = datetime.combine(local.date(), time(0, 0), tzinfo=tz)
    day = int(midnight.timestamp()) // 86400
    h = (day * HASH_MULTIPLIER) % HASH_MODULUS
    return h % (jitter + 1)


def shift_off(off: datetime, offset: int, config: HouseConfig) -> datetime:
    """`off` moved `offset` minutes later, clamped so it never crosses noon (11:59) or midnight (23:59)."""
    if offset <= 0:
        return off
    tz = config.location.tz
    local = off.astimezone(tz)
    m = local.hour * 60 + local.minute
    n = m + offset
    if m < 720 <= n:
        n = 719
    elif m >= 720 and n >= 1440:
        n = 1439
    else:
        return off + timedelta(minutes=offset)
    return datetime.combine(local.date(), time(n // 60, n % 60), tzinfo=tz)
