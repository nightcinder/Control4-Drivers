"""Fake actuator for stage-1 simulation (Lutron single-report vs LIFX 1 s progress, 60 s ceiling, drop/delay)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from dls.config import HouseConfig
from dls.curve import round_half_up
from dls.sender import Command
from dls.state import LightReport


@dataclass
class ActuatorLight:
    light_id: int
    is_lifx: bool
    start_level: float = 0.0
    target: int = 0
    ramp_start: datetime | None = None
    ramp_end: datetime | None = None
    kelvin: int | None = None
    last_lifx_report_sec: datetime | None = None

    def current_level(self, now: datetime) -> int:
        if self.ramp_start is None or self.ramp_end is None or now >= self.ramp_end:
            return self.target
        if now <= self.ramp_start:
            return round_half_up(self.start_level)
        span = (self.ramp_end - self.ramp_start).total_seconds()
        if span <= 0:
            return self.target
        frac = (now - self.ramp_start).total_seconds() / span
        return round_half_up(self.start_level + frac * (self.target - self.start_level))

    def ramp_left_ms(self, now: datetime) -> int:
        if self.ramp_end is None or now >= self.ramp_end:
            return 0
        return max(0, int((self.ramp_end - now).total_seconds() * 1000))


class FakeActuator:
    """Simulates Lutron and LIFX lights with optional report drop/delay."""

    def __init__(self, config: HouseConfig) -> None:
        self.config = config
        self.lights: dict[int, ActuatorLight] = {}
        self.drop_next: dict[int, int] = {}
        self.delay_by: dict[int, timedelta] = {}
        self._delayed_queue: list[tuple[datetime, LightReport]] = []

        for lid, lt in config.lights_by_id.items():
            if not lt.enabled:
                continue
            room = config.rooms[lt.room_id]
            profile = config.profiles[room.profile]
            is_lifx = profile.cct is not None
            self.lights[lid] = ActuatorLight(
                light_id=lid,
                is_lifx=is_lifx,
                kelvin=2700 if is_lifx else None,
            )

    def drop_reports(self, light_id: int, count: int) -> None:
        self.drop_next[light_id] = count

    def delay_reports(self, light_id: int, delay: timedelta) -> None:
        if delay <= timedelta(0):
            self.delay_by.pop(light_id, None)
        else:
            self.delay_by[light_id] = delay

    def _emit_or_queue(
        self, report: LightReport, now: datetime, out: list[LightReport]
    ) -> None:
        lid = report.light_id
        drops = self.drop_next.get(lid, 0)
        if drops > 0:
            self.drop_next[lid] = drops - 1
            return
        delay = self.delay_by.get(lid)
        if delay is not None and delay > timedelta(0):
            self._delayed_queue.append((now + delay, report))
            return
        out.append(report)

    def apply_command(self, cmd: Command, now: datetime) -> list[LightReport]:
        """Apply a brain Command, enforce 60 s fade ceiling, and emit immediate reports."""
        lt = self.lights.get(cmd.light_id)
        if lt is None:
            return []
        ms = min(60000, max(0, cmd.fade_ms))
        out: list[LightReport] = []

        if cmd.kind == "CCT":
            if lt.is_lifx:
                lt.kelvin = cmd.value
                rep = LightReport(
                    light_id=lt.light_id,
                    level=lt.current_level(now),
                    target=lt.target,
                    kelvin=lt.kelvin,
                    ramp_left_ms=lt.ramp_left_ms(now),
                    is_lifx=True,
                    reported_at=now,
                )
                self._emit_or_queue(rep, now, out)
            return out

        # SET command
        curr = float(lt.current_level(now))
        lt.start_level = curr
        lt.target = max(0, min(100, cmd.value))
        lt.ramp_start = now
        lt.ramp_end = now + timedelta(milliseconds=ms)

        if not lt.is_lifx:
            # Lutron reports target once at command time (spec 9.2 & 15)
            rep = LightReport(
                light_id=lt.light_id,
                level=lt.target,
                target=None,
                kelvin=None,
                ramp_left_ms=None,
                is_lifx=False,
                reported_at=now,
            )
            self._emit_or_queue(rep, now, out)
        else:
            lt.last_lifx_report_sec = now
            rep = LightReport(
                light_id=lt.light_id,
                level=round_half_up(curr),
                target=lt.target,
                kelvin=lt.kelvin,
                ramp_left_ms=ms,
                is_lifx=True,
                reported_at=now,
            )
            self._emit_or_queue(rep, now, out)

        return out

    def human_set_level(
        self, light_id: int, level: int, now: datetime, fade_ms: int = 0
    ) -> list[LightReport]:
        """Simulate a human changing a light via dimmer, app, or keypad."""
        lt = self.lights.get(light_id)
        if lt is None:
            return []
        curr = float(lt.current_level(now))
        lt.start_level = curr
        lt.target = max(0, min(100, level))
        ms = min(60000, max(0, fade_ms))
        lt.ramp_start = now
        lt.ramp_end = now + timedelta(milliseconds=ms)
        out: list[LightReport] = []
        if not lt.is_lifx:
            rep = LightReport(
                light_id=lt.light_id,
                level=lt.target,
                target=None,
                kelvin=None,
                ramp_left_ms=None,
                is_lifx=False,
                reported_at=now,
            )
            self._emit_or_queue(rep, now, out)
        else:
            # Ensure LIFX emits progress / second report so 2-report hand detection sees it
            if ms < 1000:
                lt.ramp_end = now + timedelta(seconds=1)
                ms = 1000
            lt.last_lifx_report_sec = now
            rep = LightReport(
                light_id=lt.light_id,
                level=round_half_up(curr),
                target=lt.target,
                kelvin=lt.kelvin,
                ramp_left_ms=ms,
                is_lifx=True,
                reported_at=now,
            )
            self._emit_or_queue(rep, now, out)
        return out

    def tick(self, now: datetime) -> list[LightReport]:
        """Advance 1 s: deliver delayed reports and LIFX 1 s ramp progress reports."""
        out: list[LightReport] = []
        still_delayed: list[tuple[datetime, LightReport]] = []
        for deliver_at, rep in self._delayed_queue:
            if deliver_at <= now:
                out.append(
                    LightReport(
                        light_id=rep.light_id,
                        level=rep.level,
                        target=rep.target,
                        kelvin=rep.kelvin,
                        ramp_left_ms=rep.ramp_left_ms,
                        is_lifx=rep.is_lifx,
                        reported_at=now,
                    )
                )
            else:
                still_delayed.append((deliver_at, rep))
        self._delayed_queue = still_delayed

        for lt in self.lights.values():
            if not lt.is_lifx or lt.ramp_end is None:
                continue
            if lt.last_lifx_report_sec is not None and now <= lt.last_lifx_report_sec:
                continue
            # Emit 1 s progress while ramping and final report at ramp_end
            if now <= lt.ramp_end + timedelta(seconds=1):
                if lt.last_lifx_report_sec is None or (now - lt.last_lifx_report_sec) >= timedelta(seconds=1):
                    lt.last_lifx_report_sec = now
                    rep = LightReport(
                        light_id=lt.light_id,
                        level=lt.current_level(now),
                        target=lt.target,
                        kelvin=lt.kelvin,
                        ramp_left_ms=lt.ramp_left_ms(now),
                        is_lifx=True,
                        reported_at=now,
                    )
                    self._emit_or_queue(rep, now, out)
                    if now >= lt.ramp_end:
                        lt.ramp_start = None
                        lt.ramp_end = None

        return out

    def snapshot(self, now: datetime) -> list[LightReport]:
        """Return current SNAP report for every watched light."""
        out: list[LightReport] = []
        for lt in self.lights.values():
            lvl = lt.target if not lt.is_lifx else lt.current_level(now)
            out.append(
                LightReport(
                    light_id=lt.light_id,
                    level=lvl,
                    target=lt.target if lt.is_lifx else None,
                    kelvin=lt.kelvin if lt.is_lifx else None,
                    ramp_left_ms=lt.ramp_left_ms(now) if lt.is_lifx else None,
                    is_lifx=lt.is_lifx,
                    reported_at=now,
                )
            )
        return out
