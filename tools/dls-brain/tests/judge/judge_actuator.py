"""Imperfect fake actuator for the independent DLS 2 judge (spec 9.1, 9.2, 14).

This models the *physical* lights and the dls-actuator driver, not the brain's
idea of them:

- every light has a real level that ramps linearly from its start level to its
  target over the commanded fade (60 s ceiling, as on LIFX and Lutron);
- Lutron sends exactly one report per change, carrying the final level;
- LIFX reports its own target, and ramp progress about once a second (or one
  single report for a hand change, when ``lifx_single_report`` is set);
- commands go through two first-in, first-out lanes (priority first) with a
  gap between consecutive device commands; a newer SET (CCT) for the same light
  replaces a queued SET (CCT);
- reports can be dropped, delayed and reordered; a light can be unreadable
  (reported as ``-``, i.e. ``level=None``); a device command can be lost
  (``ignore_commands``: answered OK, no effect, no report);
- ``snapshot()`` (SNAP) returns the real light state, including levels changed
  by hand while the brain was away.

The judge reads ``delivered`` (what reached the devices, with exact times) and
``level_at()`` (what the light really did). It never reads brain state.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
import random
from typing import Any

from dls.curve import round_half_up
from dls.state import LightReport


@dataclass
class PhysLight:
    light_id: int
    kind: str  # "lutron" | "lifx"
    start_level: float = 0.0
    target: int = 0
    t0: datetime | None = None
    t1: datetime | None = None
    kelvin: int | None = None
    krange: tuple[int, int] | None = None
    unreadable: bool = False
    last_progress: datetime | None = None
    writer: str = "init"  # who wrote the light last: brain | hand | scene | init

    def level_at(self, now: datetime) -> float:
        if self.t0 is None or self.t1 is None or now >= self.t1:
            return float(self.target)
        if now <= self.t0:
            return float(self.start_level)
        span = (self.t1 - self.t0).total_seconds()
        if span <= 0:
            return float(self.target)
        frac = (now - self.t0).total_seconds() / span
        return self.start_level + frac * (self.target - self.start_level)

    def ramp_left_ms(self, now: datetime) -> int:
        if self.t1 is None or now >= self.t1:
            return 0
        return int((self.t1 - now).total_seconds() * 1000)


@dataclass
class Delivered:
    """A command that reached a device (or was refused by the actuator)."""

    time: datetime  # when the device received it (queue + gap applied)
    submitted: datetime  # when the brain emitted it
    kind: str  # SET | CCT
    light_id: int
    value: int
    fade_ms: int
    priority: bool
    transition: str  # brain's own label: diagnostics only, never judged
    seq: int
    level_before: float  # real light level just before this command acted
    result: str = "OK"  # OK | REPLACED | LIGHT | RANGE


class FakeActuator:
    def __init__(
        self,
        config: Any,
        *,
        gap_s: float = 0.1,
        seed: int = 0,
        lifx_single_report: bool = False,
        initial_kelvin: int = 2700,
        lifx_range: tuple[int, int] = (2500, 9000),
    ) -> None:
        self.config = config
        self.gap = timedelta(seconds=gap_s)
        self.rng = random.Random(seed)
        self.lifx_single_report = lifx_single_report
        self.lights: dict[int, PhysLight] = {}
        for lid, lt in config.lights_by_id.items():
            if not lt.enabled:
                continue
            room = config.rooms[lt.room_id]
            profile = config.profiles[room.profile]
            is_lifx = profile.cct is not None
            self.lights[lid] = PhysLight(
                light_id=lid,
                kind="lifx" if is_lifx else "lutron",
                kelvin=initial_kelvin if is_lifx else None,
                krange=lifx_range if is_lifx else None,
            )
        self.prio: deque = deque()
        self.normal: deque = deque()
        self.busy_until: datetime | None = None
        self.delivered: list[Delivered] = []
        self.refused: list[Delivered] = []
        self.drop_count: dict[int, int] = {}
        self.drop_prob: float = 0.0
        self.delay: dict[int, timedelta] = {}
        self.reorder_window: timedelta | None = None
        # Lutron dimmers that report a level off by a point from what they were sent
        # (within the 1-point tolerance of spec 6), per light
        self.report_bias: dict[int, int] = {}
        # (light_id, kind) -> count: the actuator answers OK but the device does not act
        # (a lost device command); no report follows, the light stays as it was
        self.ignore_count: dict[tuple[int, str], int] = {}
        self.ignored: list[Delivered] = []
        self.history: dict[int, list] = {}
        self._reorder_buf: list[tuple[datetime, LightReport]] = []
        self._reorder_flush_at: datetime | None = None
        self.outbox: list[tuple[datetime, LightReport]] = []
        self.connected = True
        # Round 3 (spec v6 9.4): the actuator's own Automation switch. While it is
        # off the actuator refuses SET/CCT (result AUTO_OFF, kept in `refused`).
        # Default on, so the round-2 tests are unchanged.
        self.automation = True
        # Round 4 (spec v7 9.1, M5): every command is answered `OK <seq>` or
        # `ERR <seq> <reason>`. The answers are always recorded here; the Rig
        # delivers them to the brain only with Rig(acks=True).
        self.acks: list[tuple[datetime, int, bool, str | None]] = []
        # light_id -> count: the next `count` device commands to the light are
        # answered ERR BUSY and do not act (no report).
        self.busy_count: dict[int, int] = {}

    def busy_next(self, light_id: int, count: int = 1) -> None:
        """Round 4: the next `count` commands to the light are refused ERR BUSY."""
        self.busy_count[light_id] = self.busy_count.get(light_id, 0) + count

    def _ack(self, when: datetime, seq: int, ok: bool, reason: str | None = None) -> None:
        if self.connected:
            self.acks.append((when, int(seq), ok, reason))

    def pop_acks(self, now: datetime) -> list[tuple[datetime, int, bool, str | None]]:
        due = [a for a in self.acks if a[0] <= now]
        self.acks = [a for a in self.acks if a[0] > now]
        return due

    # ------------------------------------------------------------------ setup
    def set_level(self, light_id: int, level: int, writer: str = "init") -> None:
        lt = self.lights[light_id]
        lt.start_level = float(level)
        lt.target = int(level)
        lt.t0 = lt.t1 = None
        lt.writer = writer
        self._record(lt)

    # ------------------------------------------------------------- impairments
    def drop_reports(self, light_id: int, count: int) -> None:
        self.drop_count[light_id] = self.drop_count.get(light_id, 0) + count

    def delay_reports(self, light_id: int, delay: timedelta) -> None:
        self.delay[light_id] = delay

    def ignore_commands(self, light_id: int, kind: str, count: int = 1) -> None:
        """The next `count` device commands of `kind` (SET | CCT) to the light are
        lost on the way to the device: no effect, no report."""
        key = (light_id, kind)
        self.ignore_count[key] = self.ignore_count.get(key, 0) + count

    # ------------------------------------------------------------- reporting
    def report_for(self, lt: PhysLight, now: datetime) -> LightReport:
        if lt.unreadable:
            return LightReport(
                light_id=lt.light_id, level=None, target=None, kelvin=None,  # type: ignore[arg-type]
                ramp_left_ms=None, is_lifx=lt.kind == "lifx", reported_at=now,
            )
        if lt.kind == "lutron":
            lvl = max(0, min(100, lt.target + self.report_bias.get(lt.light_id, 0))) if lt.target else 0
            return LightReport(
                light_id=lt.light_id, level=lvl, target=None, kelvin=None,
                ramp_left_ms=None, is_lifx=False, reported_at=now,
            )
        return LightReport(
            light_id=lt.light_id,
            level=round_half_up(lt.level_at(now)),
            target=lt.target,
            kelvin=lt.kelvin,
            ramp_left_ms=lt.ramp_left_ms(now),
            is_lifx=True,
            reported_at=now,
        )

    def _emit(self, rep: LightReport, now: datetime) -> None:
        if not self.connected:
            return
        lid = rep.light_id
        if self.drop_count.get(lid, 0) > 0:
            self.drop_count[lid] -= 1
            return
        if self.drop_prob > 0 and self.rng.random() < self.drop_prob:
            return
        at = now + self.delay.get(lid, timedelta(0))
        if self.reorder_window is not None:
            self._reorder_buf.append((at, rep))
            if self._reorder_flush_at is None:
                self._reorder_flush_at = now + self.reorder_window
            return
        self.outbox.append((at, rep))

    def pop_reports(self, now: datetime) -> list[LightReport]:
        """Reports the brain receives at `now` (in delivery order)."""
        if self._reorder_flush_at is not None and now >= self._reorder_flush_at:
            buf = list(reversed(self._reorder_buf))
            self._reorder_buf = []
            self._reorder_flush_at = None
            for _at, rep in buf:
                self.outbox.append((now, rep))
        due = [(at, r) for at, r in self.outbox if at <= now]
        self.outbox = [(at, r) for at, r in self.outbox if at > now]
        return [
            LightReport(
                light_id=r.light_id, level=r.level, target=r.target, kelvin=r.kelvin,
                ramp_left_ms=r.ramp_left_ms, is_lifx=r.is_lifx, reported_at=now,
            )
            for _at, r in due
        ]

    def next_report_time(self) -> datetime | None:
        times = [at for at, _ in self.outbox]
        if self._reorder_flush_at is not None:
            times.append(self._reorder_flush_at)
        return min(times) if times else None

    # ------------------------------------------------------------- commands
    def submit(self, cmd: Any, now: datetime) -> None:
        """Brain emitted `cmd` at `now`: queue it in its lane (replacement rule 9.1)."""
        if not self.connected:
            return
        if not self.automation:
            self.refused.append(
                Delivered(now, now, cmd.kind, cmd.light_id, int(cmd.value), int(cmd.fade_ms),
                          bool(cmd.priority), str(cmd.transition), int(cmd.seq), -1.0, "AUTO_OFF")
            )
            self._ack(now, cmd.seq, False, "OFF")
            return
        for q in (self.prio, self.normal):
            for i, (sub, old) in enumerate(list(q)):
                if old.light_id == cmd.light_id and old.kind == cmd.kind:
                    del q[i]
                    self.refused.append(
                        Delivered(now, sub, old.kind, old.light_id, old.value, old.fade_ms,
                                  old.priority, old.transition, old.seq, -1.0, "REPLACED")
                    )
                    self._ack(now, old.seq, False, "REPLACED")
                    break
        (self.prio if cmd.priority else self.normal).append((now, cmd))

    def next_exec_time(self) -> datetime | None:
        if not self.prio and not self.normal:
            return None
        sub = (self.prio[0] if self.prio else self.normal[0])[0]
        if self.busy_until is not None and self.busy_until > sub:
            return self.busy_until
        return sub

    def run_until(self, now: datetime) -> None:
        """Execute every queued command whose turn comes at or before `now`."""
        while self.prio or self.normal:
            q = self.prio if self.prio else self.normal
            sub, cmd = q[0]
            t = sub
            if self.busy_until is not None and self.busy_until > t:
                t = self.busy_until
            if t > now:
                return
            q.popleft()
            self._execute(cmd, sub, t)
            self.busy_until = t + self.gap

    def _execute(self, cmd: Any, submitted: datetime, t: datetime) -> None:
        lt = self.lights.get(cmd.light_id)
        before = lt.level_at(t) if lt is not None else -1.0
        d = Delivered(t, submitted, cmd.kind, cmd.light_id, int(cmd.value), int(cmd.fade_ms),
                      bool(cmd.priority), str(cmd.transition), int(cmd.seq), before)
        if lt is None:
            d.result = "LIGHT"
            self.refused.append(d)
            self._ack(t, cmd.seq, False, "LIGHT")
            return
        ms = min(60000, max(0, int(cmd.fade_ms)))
        if self.busy_count.get(cmd.light_id, 0) > 0:
            self.busy_count[cmd.light_id] -= 1
            d.result = "BUSY"
            self.refused.append(d)
            self._ack(t, cmd.seq, False, "BUSY")
            return
        key = (cmd.light_id, cmd.kind)
        if self.ignore_count.get(key, 0) > 0:
            self.ignore_count[key] -= 1
            self.ignored.append(d)
            self._ack(t, cmd.seq, True, None)  # answered OK, lost on the way to the device
            return
        if cmd.kind == "CCT":
            if lt.kind != "lifx":
                d.result = "LIGHT"
                self.refused.append(d)
                self._ack(t, cmd.seq, False, "LIGHT")
                return
            if lt.krange is not None and not (lt.krange[0] <= cmd.value <= lt.krange[1]):
                d.result = "RANGE"
                self.refused.append(d)
                self._ack(t, cmd.seq, False, "RANGE")
                return
            self.delivered.append(d)
            self._ack(t, cmd.seq, True, None)
            lt.kelvin = int(cmd.value)
            self._emit(self.report_for(lt, t), t)
            return
        if not (0 <= cmd.value <= 100):
            d.result = "RANGE"
            self.refused.append(d)
            self._ack(t, cmd.seq, False, "RANGE")
            return
        self.delivered.append(d)
        self._ack(t, cmd.seq, True, None)
        lt.start_level = lt.level_at(t)
        lt.target = int(cmd.value)
        lt.t0 = t
        lt.t1 = t + timedelta(milliseconds=ms)
        lt.writer = "brain"
        lt.last_progress = t if lt.kind == "lifx" else None
        self._record(lt)
        self._emit(self.report_for(lt, t), t)

    # ------------------------------------------------------------- humans
    def hand(self, light_id: int, level: int, now: datetime, fade_ms: int = 0,
             writer: str = "hand", single_report: bool | None = None) -> None:
        """A person (dimmer, app, keypad) moves a light; it reports as the device would."""
        lt = self.lights[light_id]
        single = self.lifx_single_report if single_report is None else single_report
        lt.start_level = lt.level_at(now)
        lt.target = int(level)
        lt.t0 = now
        if lt.kind == "lifx" and not single:
            lt.t1 = now + timedelta(milliseconds=max(fade_ms, 1000))
            lt.last_progress = now
        else:
            lt.t1 = now + timedelta(milliseconds=fade_ms)
            lt.last_progress = None
        lt.writer = writer
        self._record(lt)
        self._emit(self.report_for(lt, now), now)

    def hand_kelvin(self, light_id: int, kelvin: int, now: datetime) -> None:
        """A person changes a LIFX lamp's colour in its app (round 3, colour hold).
        Level and target are unchanged; one report carries the new kelvin."""
        lt = self.lights[light_id]
        lt.kelvin = int(kelvin)
        lt.writer = "hand"
        self._emit(self.report_for(lt, now), now)

    def tick(self, now: datetime) -> None:
        """Once a second: LIFX ramp progress reports."""
        for lt in self.lights.values():
            if lt.kind != "lifx" or lt.last_progress is None:
                continue
            if (now - lt.last_progress) >= timedelta(seconds=1):
                lt.last_progress = now
                self._emit(self.report_for(lt, now), now)
                if lt.t1 is None or now >= lt.t1:
                    lt.last_progress = None

    # ------------------------------------------------------------- SNAP
    def snapshot(self, now: datetime) -> list[LightReport]:
        """SNAP: the real state of every watched light (never the brain's saved command)."""
        return [self.report_for(lt, now) for lt in self.lights.values()]

    def range_lines(self) -> list[tuple[int, int, int]]:
        return [(lt.light_id, lt.krange[0], lt.krange[1]) for lt in self.lights.values()
                if lt.kind == "lifx" and lt.krange is not None]

    def _record(self, lt: PhysLight) -> None:
        self.history.setdefault(lt.light_id, []).append((lt.t0, lt.start_level, lt.target, lt.t1))

    def real_level(self, light_id: int, when: datetime) -> float:
        """What the light really showed at `when` (from its full history)."""
        hist = self.history.get(light_id, [])
        seg = None
        for s in hist:
            if s[0] is None or s[0] <= when:
                seg = s
            else:
                break
        if seg is None:
            return 0.0
        t0, start, target, t1 = seg
        if t0 is None or t1 is None or when >= t1:
            return float(target)
        span = (t1 - t0).total_seconds()
        if span <= 0:
            return float(target)
        return start + (when - t0).total_seconds() / span * (target - start)

    def mean_level(self, light_ids: list[int], now: datetime) -> float:
        lv = [self.lights[i].level_at(now) for i in light_ids if i in self.lights]
        return sum(lv) / len(lv) if lv else 0.0
