"""Scripted-world harness for the independent DLS 2 judge (spec 14).

A `Rig` owns the world: a fake clock, the scripted people / phones / robot /
hands / scenes (the ground truth), the ESPHome sensors, ambient lux plus the
lights' own output, and the imperfect fake actuator. It drives the brain only
through `judge_adapter` and records every command the brain emits.

Time handling: the brain is stepped on every whole second and at every exact
moment something happens (scripted event, command execution, report
delivery), so S1's 300 ms / 1 s bounds can be measured.

Restarts follow spec 14 (S6): the brain saves, goes away for `downtime_s`,
comes back with `restarted_at`, gets a SNAP of the *real* light levels, the
ESPHome sensors re-send on connect (+1 s), phones arrive at their next 60 s
poll, the Roborock bridge re-sends on its own 120 s schedule.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
import heapq
import itertools
import math
from pathlib import Path
from typing import Any, Callable

import judge_adapter as A
from judge_actuator import FakeActuator
from dls.curve import HOME_TZ, evaluate_curve


def own_light_lux(table: list, level: float) -> float:
    """Lux the room's lights add at the sensor (spec 4.2 own-light table), linear
    between points, held flat beyond the ends. The judge's own copy, so the sim
    does not depend on the brain's code."""
    pts = sorted((float(a), float(b)) for a, b in table)
    if not pts:
        return 0.0
    if level <= pts[0][0]:
        return pts[0][1]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if level <= x1:
            return y0 + (level - x0) / (x1 - x0) * (y1 - y0) if x1 > x0 else y1
    return pts[-1][1]

ONE_S = timedelta(seconds=1)
PHONE_POLL_S = 60
ROBOT_POLL_S = 300  # Roborock bridge re-sends on its own (slow) schedule
ESPHOME_RECONNECT_S = 1
# Laundry: lux the 568 load adds at the EP1 (measured 2026-12-02: 0 -> 80 gave 1.4 -> ~38).
LAUNDRY_OWN_LIGHT = [(0.0, 0.0), (80.0, 36.6), (100.0, 45.8)]


def at(base: date, spec: str | datetime) -> datetime:
    """'HH:MM', 'HH:MM:SS', '+1 HH:MM[:SS]' (next day) or a datetime."""
    if isinstance(spec, datetime):
        return spec
    s = spec.strip()
    days = 0
    if s.startswith("+"):
        d, s = s[1:].split(" ", 1)
        days = int(d)
    parts = [float(p) for p in s.split(":")]
    hh, mm = int(parts[0]), int(parts[1])
    ss = parts[2] if len(parts) > 2 else 0.0
    return datetime.combine(base + timedelta(days=days), time(hh, mm), tzinfo=HOME_TZ) + timedelta(seconds=ss)


@dataclass
class Truth:
    """Scripted ground truth. The judge reads only this and the actuator."""

    presence: dict[str, list[list[datetime | None]]] = field(default_factory=dict)  # room -> [[in, out]]
    s1_points: list[tuple[str, datetime]] = field(default_factory=list)
    # [t, light, level, 'hand'|'scene', real level just before (filled when it happens)]
    hands: list[list[Any]] = field(default_factory=list)
    scenes: list[tuple[datetime, str, str, list[str]]] = field(default_factory=list)  # (t, key, name, rooms)
    phones: list[tuple[datetime, bool]] = field(default_factory=list)
    robot: list[tuple[datetime, str, bool]] = field(default_factory=list)
    restarts: list[datetime] = field(default_factory=list)

    def person_in(self, room: str, t: datetime) -> bool:
        for iv in self.presence.get(room, []):
            if iv[0] <= t and (iv[1] is None or t < iv[1]):
                return True
        return False

    def entries(self, room: str) -> list[datetime]:
        return [iv[0] for iv in self.presence.get(room, [])]

    def left_after(self, room: str, t: datetime) -> datetime | None:
        """First moment >= t at which nobody is in the room."""
        cur = t
        for _ in range(100):
            if not self.person_in(room, cur):
                return cur
            ends = [iv[1] for iv in self.presence.get(room, [])
                    if iv[0] <= cur and (iv[1] is None or cur < iv[1])]
            if any(e is None for e in ends):
                return None
            cur = max(e for e in ends if e is not None)
        return None


@dataclass
class Emitted:
    time: datetime
    cmd: Any
    brain_gen: int  # which brain instance (0 = first, +1 per restart)


class Rig:
    def __init__(
        self,
        config: Any,
        start: datetime,
        tmp_path: Path,
        *,
        seed: int = 0,
        gap_s: float = 0.1,
        lux_mode: str = "on_change",  # on_change (ESPHome) | periodic10
        lifx_single_report: bool = False,
        initial_levels: dict[int, int] | None = None,
        phone_home: bool = True,
        ambient: dict[str, float] | None = None,
        initial_sensors: dict[str, dict[str, Any]] | None = None,
        send_ranges: bool = True,
        automation: bool | None = True,
        acks: bool = False,
        periodic_snap_s: float | None = None,
    ) -> None:
        """``automation``: the `A on|off` line the actuator sends right after
        AUTH (spec 9.1), at first start and after every restart. True (default)
        sends `A on`, as the round-2 runs assumed; None sends no `A` line at all
        (round 3: the brain must then stay silent, spec v6 9.4).

        Round 4 (spec v7): ``acks=True`` delivers the fake actuator's `OK <seq>` /
        `ERR <seq> <reason>` answers as `AckEvent`s (9.1, M5).
        ``periodic_snap_s`` sends a non-reconcile SNAP of the real light state
        every that many seconds while the link is up (9.1, "Two kinds of SNAP")."""
        self.automation = automation
        self.acks_on = acks
        self.cfg = config
        self.base = start.date()
        self.start = start
        self.now = start
        Path(tmp_path).mkdir(parents=True, exist_ok=True)
        self.state_path = Path(tmp_path) / "dls-state.json"
        if self.state_path.exists():
            self.state_path.unlink()
        self.act = FakeActuator(config, gap_s=gap_s, seed=seed, lifx_single_report=lifx_single_report)
        if automation is False:
            self.act.automation = False
        self.colour_hands: list[tuple[datetime, int, int]] = []
        for lid, lvl in (initial_levels or {}).items():
            self.act.set_level(lid, lvl)
        self.truth = Truth()
        self.lux_mode = lux_mode
        self.send_ranges = send_ranges
        self.phones = {"owner": phone_home}
        self.robot_state = {rid: False for rid, r in config.rooms.items() if r.robot is not None}
        self.sensor_vals: dict[str, dict[str, Any]] = {}
        self.sensor_connected: dict[str, bool] = {}
        for sid, scfg in config.sensors.items():
            v = {"occupancy": False, "pir": False}
            if scfg.track is not None:
                v["track"] = False
            self.sensor_vals[sid] = v
            self.sensor_connected[sid] = True
        for sid, vals in (initial_sensors or {}).items():
            self.sensor_vals[sid].update(vals)
        self.ambient: dict[str, float] = {sid: 0.0 for sid in config.sensors}
        self.ambient.update(ambient or {})
        self.lux_reported: dict[str, float | None] = {sid: None for sid in config.sensors}
        self.emitted: list[Emitted] = []
        self.gen = 0
        self.brain_up = True
        self._events: list[tuple[datetime, int, Callable[[], list[Any]]]] = []
        self._ctr = itertools.count()
        self._pending_brain_events: list[Any] = []
        self.restart_log: list[tuple[datetime, datetime]] = []
        self.brain = A.new_brain(config, self.state_path)
        # first start (not a restart): A line, snapshot, ranges, phones, every sensor
        ev: list[Any] = self._a_line() + [A.snap_event(self.act.snapshot(start))]
        if send_ranges:
            ev += A.range_events(self.act.range_lines())
        ev += [A.phone_event(p, h) for p, h in self.phones.items()]
        ev += self._all_sensor_events()
        self._deadline = None
        self.link_log: list[tuple[datetime, datetime | None]] = []  # (down, up) of link drops (round 4)
        self.dls_writes: list[tuple[datetime, int, int]] = []
        if periodic_snap_s:
            self._sched_periodic_snap(start + timedelta(seconds=periodic_snap_s), float(periodic_snap_s))
        self._step(start, ev)

    def _sched_periodic_snap(self, when: datetime, every: float) -> None:
        def fn() -> list[Any]:
            self._sched_periodic_snap(self.now + timedelta(seconds=every), every)
            if not self.act.connected or not self.brain_up:
                return []
            return [A.periodic_snap_event(self.act.snapshot(self.now))]
        self._sched(when, fn)

    def _ack_events(self, now: datetime) -> list[Any]:
        due = self.act.pop_acks(now)
        if not self.acks_on:
            return []
        out = []
        for _t, seq, ok, reason in due:
            ev = A.ack_event(seq, ok, reason)
            if ev is not None:
                out.append(ev)
        return out

    def _a_line(self) -> list[Any]:
        """The `A on|off` line the actuator sends after AUTH (none if automation is None)."""
        if self.automation is None:
            return []
        ev = A.automation_event(bool(self.automation))
        return [ev] if ev is not None else []

    # ----------------------------------------------------------- time helpers
    def t(self, spec: str | datetime) -> datetime:
        return at(self.base, spec)

    def _sched(self, when: str | datetime, fn: Callable[[], list[Any]]) -> None:
        heapq.heappush(self._events, (self.t(when), next(self._ctr), fn))

    # ----------------------------------------------------------- lux model
    def measured_lux(self, sid: str, now: datetime) -> float:
        amb = self.ambient.get(sid, 0.0)
        own = 0.0
        for room in self.cfg.rooms.values():
            ids = [lt.id for lt in room.enabled_lights]
            if room.daylight is not None and room.daylight.lux_sensor == sid:
                own = own_light_lux(list(room.daylight.own_light), self.act.mean_level(ids, now))
            elif room.robot is not None and room.robot.lux_sensor == sid:
                own = own_light_lux(LAUNDRY_OWN_LIGHT, self.act.mean_level(ids, now))
        return round(amb + own, 1)

    def _lux_events(self, now: datetime, force: bool = False) -> list[Any]:
        out = []
        periodic = self.lux_mode == "periodic10" and int((now - self.start).total_seconds()) % 10 == 0
        for sid in self.cfg.sensors:
            if not self.sensor_connected[sid]:
                continue
            if not self._has_lux(sid):
                continue
            val = self.measured_lux(sid, now)
            if force or periodic or self.lux_reported[sid] is None or abs(val - self.lux_reported[sid]) >= 0.1:
                self.lux_reported[sid] = val
                out.append(A.sensor_event(sid, lux=val))
        return out

    def _has_lux(self, sid: str) -> bool:
        for room in self.cfg.rooms.values():
            if room.daylight is not None and room.daylight.lux_sensor == sid:
                return True
            if room.robot is not None and room.robot.lux_sensor == sid:
                return True
        return False

    def _all_sensor_events(self) -> list[Any]:
        out = []
        for sid, vals in self.sensor_vals.items():
            if self.sensor_connected[sid]:
                out.append(A.sensor_event(sid, **vals))
        out += self._lux_events(self.now, force=True)
        return out

    # ----------------------------------------------------------- script API
    def sensor(self, when, sid: str, **vals: Any) -> None:
        def fn() -> list[Any]:
            self.sensor_vals[sid].update(vals)
            if not self.sensor_connected[sid]:
                return []
            return [A.sensor_event(sid, **vals)]
        self._sched(when, fn)

    def person(self, room: str, start, end=None, *, still_after: timedelta | None = None,
               s1: bool | None = None, sensors: list[str] | None = None) -> None:
        """A person is in `room` from start to end. Sensors see them as people do:
        occupancy + PIR + tracking on entry; `still_after` drops PIR and tracking
        while occupancy stays (a still person)."""
        t0 = self.t(start)
        t1 = self.t(end) if end is not None else None
        rcfg = self.cfg.rooms[room]
        sids = sensors if sensors is not None else list(rcfg.sensors)
        self.truth.presence.setdefault(room, []).append([t0, t1])
        if s1 is None:
            s1 = True
        if s1:
            self.truth.s1_points.append((room, t0))
        for sid in sids:
            on = {"occupancy": True, "pir": True}
            if self.cfg.sensors[sid].track is not None:
                on["track"] = True
            self.sensor(t0, sid, **on)
            if still_after is not None:
                off_motion = {"pir": False}
                if self.cfg.sensors[sid].track is not None:
                    off_motion["track"] = False
                self.sensor(t0 + still_after, sid, **off_motion)
            if t1 is not None:
                off = {"occupancy": False, "pir": False}
                if self.cfg.sensors[sid].track is not None:
                    off["track"] = False
                self.sensor(t1, sid, **off)

    def hand(self, when, light: int, level: int, fade_ms: int = 0, single: bool | None = None) -> None:
        tt = self.t(when)
        rec = [tt, light, level, "hand", None]
        self.truth.hands.append(rec)

        def fn() -> list[Any]:
            rec[4] = self.act.real_level(light, self.now)
            self.act.hand(light, level, self.now, fade_ms=fade_ms, single_report=single)
            return []
        self._sched(tt, fn)

    def scene(self, when, room_key: str, name: str, moves: dict[int, int] | None = None,
              moves_offset_s: float = 0.0) -> None:
        """Keypad scene: the S line reaches the brain at `when`; the keypad's own
        Lutron programming moves `moves` at when + moves_offset_s (may be < 0)."""
        tt = self.t(when)
        group = self.cfg.scenes.get(room_key, {})
        rooms = list(group[name].rooms) if name in group else []
        self.truth.scenes.append((tt, room_key, name, rooms))
        for lid in (group[name].levels if name in group else {}):
            if lid in self.act.lights:
                self.truth.hands.append([tt, lid, group[name].levels[lid], "scene", None])
        for lid, lvl in (moves or {}).items():
            self.truth.hands.append([tt + timedelta(seconds=moves_offset_s), lid, lvl, "scene", None])

            def mv(lid=lid, lvl=lvl) -> list[Any]:
                self.act.hand(lid, lvl, self.now, writer="scene")
                return []
            self._sched(tt + timedelta(seconds=moves_offset_s), mv)
        self._sched(tt, lambda: [A.scene_event(room_key, name)])

    def phone(self, when, home: bool, pid: str = "owner") -> None:
        tt = self.t(when)
        self.truth.phones.append((tt, home))

        def fn() -> list[Any]:
            self.phones[pid] = home
            return [A.phone_event(pid, home)]
        self._sched(tt, fn)

    def robot(self, when, room: str, active: bool) -> None:
        tt = self.t(when)
        self.truth.robot.append((tt, room, active))

        def fn() -> list[Any]:
            self.robot_state[room] = active
            return [A.robot_event(room, active)]
        self._sched(tt, fn)

    def lux(self, when, sid: str, ambient: float) -> None:
        def fn() -> list[Any]:
            self.ambient[sid] = ambient
            return []
        self._sched(when, fn)

    def sensor_lost(self, when, sid: str) -> None:
        def fn() -> list[Any]:
            self.sensor_connected[sid] = False
            return [A.sensor_lost_event(sid)]
        self._sched(when, fn)

    def sensor_back(self, when, sid: str) -> None:
        def fn() -> list[Any]:
            self.sensor_connected[sid] = True
            self.lux_reported[sid] = None
            return [A.sensor_event(sid, **self.sensor_vals[sid])]
        self._sched(when, fn)

    def set_automation(self, when, on: bool) -> None:
        """The Automation switch changes (Composer or Navigator): the actuator's own
        switch follows at once and it sends `A on|off` to the brain (spec 9.4)."""
        def fn() -> list[Any]:
            self.automation = on
            self.act.automation = on
            ev = A.automation_event(on) if self.act.connected else None
            return [ev] if ev is not None else []
        self._sched(when, fn)

    # ----------------------------------------------------------- round 4 (spec v7)
    def link_down(self, when) -> None:
        """The actuator session ends while the brain keeps running (spec v7 9.1,
        M4): the actuator drops its queues without an answer, sends nothing, and
        the link gives the brain a `LinkDownEvent`. Commands the brain emits
        while the link is down are recorded in `emitted` but lost."""
        tt = self.t(when)

        def fn() -> list[Any]:
            self.act.connected = False
            self.act.prio.clear()
            self.act.normal.clear()
            self.act.outbox.clear()
            self.act.acks.clear()
            self.link_log.append((self.now, None))
            ev = A.link_down_event()
            return [ev] if ev is not None else []
        self._sched(tt, fn)

    def link_up(self, when, snap_delay_s: float = 0.2) -> None:
        """A new session: `AUTH`, the actuator's `A` line (its own switch state) at
        `when`, then the reconcile SNAP and R lines `snap_delay_s` later, as the
        real link does (`A` right after `AUTH`, SNAP after `WATCH`)."""
        tt = self.t(when)

        def fn() -> list[Any]:
            self.act.connected = True
            if self.link_log and self.link_log[-1][1] is None:
                self.link_log[-1] = (self.link_log[-1][0], self.now)
            self.automation = self.act.automation
            ev = A.automation_event(bool(self.act.automation))
            return [ev] if ev is not None else []

        def snap() -> list[Any]:
            if not self.act.connected:
                return []
            lev = [A.snap_event(self.act.snapshot(self.now))]
            if self.send_ranges:
                lev += A.range_events(self.act.range_lines())
            return lev
        self._sched(tt, fn)
        self._sched(tt + timedelta(seconds=snap_delay_s), snap)

    def actuator_switch(self, when, on: bool) -> None:
        """The actuator's own Automation switch changes without an `A` line reaching
        the brain (link down, or the line lost): the actuator alone follows."""
        def fn() -> list[Any]:
            self.act.automation = on
            return []
        self._sched(when, fn)

    def dls_write(self, when, light: int, level: int, fade_ms: int = 2000) -> None:
        """The old DLS driver writes a light (shadow mode, spec 13 step 5). Not a
        hand and not a scene: it is not added to `truth.hands`. The light reports
        as it would for any writer."""
        tt = self.t(when)
        self.dls_writes.append((tt, light, level))

        def fn() -> list[Any]:
            self.act.hand(light, level, self.now, fade_ms=fade_ms, writer="dls")
            return []
        self._sched(tt, fn)

    def hand_colour(self, when, light: int, kelvin: int) -> None:
        """A person changes a LIFX lamp's colour in its app (spec v6 colour hold)."""
        tt = self.t(when)
        self.colour_hands.append((tt, light, kelvin))

        def fn() -> list[Any]:
            self.act.hand_kelvin(light, kelvin, self.now)
            return []
        self._sched(tt, fn)

    def call(self, when, fn: Callable[[], Any]) -> None:
        def wrap() -> list[Any]:
            r = fn()
            return list(r) if isinstance(r, list) else []
        self._sched(when, wrap)

    def restart(self, when, downtime_s: float = 0.0, link_delay_s: float = 0.0) -> None:
        """``link_delay_s`` (round 3): the actuator link comes back that long after
        the brain. Until then the brain runs on its other sources (ESPHome at +1 s)
        and every command it emits is lost; the SNAP, R lines and `A` line arrive
        when the link is up. 0 keeps the round-2 behaviour."""
        tt = self.t(when)
        self.truth.restarts.append(tt)

        def down() -> list[Any]:
            self.brain.save()
            self.brain_up = False
            self.act.connected = False
            self.act.prio.clear()
            self.act.normal.clear()
            self.act.outbox.clear()
            return []

        def up() -> list[Any]:
            back = self.now
            self.brain = A.restarted_brain(self.cfg, self.state_path, back)
            self.gen += 1
            self.brain_up = True
            self.restart_log.append((tt, back))

            def link_up() -> list[Any]:
                self.act.connected = True
                lev = self._a_line() + [A.snap_event(self.act.snapshot(self.now))]
                if self.send_ranges:
                    lev += A.range_events(self.act.range_lines())
                return lev
            if link_delay_s > 0:
                ev: list[Any] = []
                self._sched(back + timedelta(seconds=link_delay_s), link_up)
            else:
                ev = link_up()
            # ESPHome re-sends on connect
            self._sched(back + timedelta(seconds=ESPHOME_RECONNECT_S), lambda: self._all_sensor_events())
            # phones on their next poll; robot bridge on its own schedule
            el = (back - self.start).total_seconds()
            nxt_p = self.start + timedelta(seconds=(math.floor(el / PHONE_POLL_S) + 1) * PHONE_POLL_S)
            self._sched(nxt_p, lambda: [A.phone_event(p, h) for p, h in self.phones.items()])
            if self.robot_state:
                nxt_r = self.start + timedelta(seconds=(math.floor(el / ROBOT_POLL_S) + 1) * ROBOT_POLL_S)
                self._sched(nxt_r, lambda: [A.robot_event(r, a) for r, a in self.robot_state.items()])
            return ev
        self._sched(tt, down)
        self._sched(tt + timedelta(seconds=downtime_s), up)

    # ----------------------------------------------------------- main loop
    def _step(self, now: datetime, events: list[Any]) -> None:
        if not self.brain_up:
            return
        cmds = A.step(self.brain, now, events)
        for _ in range(20):
            for c in cmds:
                self.emitted.append(Emitted(now, c, self.gen))
                self.act.submit(c, now)
            self.act.run_until(now)
            reps = self.act.pop_reports(now)
            acks = self._ack_events(now)
            if not reps and not acks:
                break
            cmds = A.step(self.brain, now, acks + [A.report_event(r) for r in reps])
        nd = A.next_deadline(self.brain)
        self._deadline = nd if nd is not None and nd > now else None
        # Round-4 adjudication: the link honours `brain.snapshot_requested` (spec
        # 9.4: the brain sends a SNAP when `A on` arrives; step-5 build list).
        # If no SNAP is already on its way, the answer arrives 1 s later.
        if getattr(self.brain, "snapshot_requested", False) and self.act.connected \
                and not getattr(self, "_snap_requested_pending", False):
            self._snap_requested_pending = True
            gen = self.gen

            def requested_snap() -> list[Any]:
                self._snap_requested_pending = False
                if gen != self.gen or not self.brain_up or not self.act.connected \
                        or not getattr(self.brain, "snapshot_requested", False):
                    return []
                ev = [A.snap_event(self.act.snapshot(self.now))]
                if self.send_ranges:
                    ev += A.range_events(self.act.range_lines())
                return ev
            self._sched(now + ONE_S, requested_snap)

    def run_until(self, end) -> None:
        end = self.t(end)
        while True:
            nxt_tick = (self.now.replace(microsecond=0) + ONE_S)
            cands = [nxt_tick]
            if self._events:
                cands.append(max(self._events[0][0], self.now))
            ex = self.act.next_exec_time()
            if ex is not None:
                cands.append(max(ex, self.now))
            rp = self.act.next_report_time()
            if rp is not None:
                cands.append(max(rp, self.now))
            dl = self._deadline if self.brain_up else None
            if dl is not None and dl > self.now:
                cands.append(dl)
            t = min(cands)
            if t > end:
                self.now = end
                return
            if t == self.now and t != nxt_tick:
                # something due at the current instant: process without advancing
                pass
            self.now = t
            self.act.run_until(t)
            is_tick = t.microsecond == 0 and t == nxt_tick
            events: list[Any] = []
            if is_tick:
                self.act.tick(t)
            while self._events and self._events[0][0] <= t:
                _, _, fn = heapq.heappop(self._events)
                events.extend(fn())
            if is_tick and self.brain_up:
                events.extend(self._lux_events(t))
            reps = self.act.pop_reports(t) if self.brain_up else []
            events.extend(self._ack_events(t) if self.brain_up else [])
            events.extend(A.report_event(r) for r in reps)
            is_deadline = dl is not None and t == dl
            if is_tick or events or is_deadline:
                self._step(t, events)

    # ----------------------------------------------------------- queries
    def cmds(self, light: int | None = None, start=None, end=None, kind: str | None = None) -> list[Emitted]:
        s = self.t(start) if start is not None else None
        e = self.t(end) if end is not None else None
        out = []
        for em in self.emitted:
            if light is not None and em.cmd.light_id != light:
                continue
            if kind is not None and em.cmd.kind != kind:
                continue
            if s is not None and em.time < s:
                continue
            if e is not None and em.time > e:
                continue
            out.append(em)
        return out

    def level(self, light: int, when=None) -> float:
        return self.act.real_level(light, self.t(when) if when is not None else self.now)

    def curve(self, profile: str, when) -> float:
        p = self.cfg.profiles[profile]
        return evaluate_curve(p.curve, self.t(when), self.cfg.wake_workday, self.cfg.wake_weekend,
                              interp=p.interp, location=self.cfg.location)

    def describe(self, light: int | None = None, start=None, end=None) -> str:
        lines = []
        for em in self.cmds(light, start, end):
            c = em.cmd
            lines.append(f"{em.time.strftime('%H:%M:%S.%f')[:-3]} g{em.brain_gen} {c.kind} {c.light_id}={c.value} "
                         f"{c.fade_ms}ms {'P ' if c.priority else ''}{c.transition}")
        return "\n".join(lines[-60:]) or "(no commands)"
