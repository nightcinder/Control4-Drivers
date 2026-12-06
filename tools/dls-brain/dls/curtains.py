"""Curtain module (docs/presence-night-rewrite-spec.md v4.4, sections 7.6 and 7.7, OR17, OR19, OR22, OR23, OR28).

Pure: no wall-clock calls, no I/O. The brain feeds it reported levels, send receipts, refusals and the Open-Meteo
sample, and asks for the commands due at `now`. A curtain's openness (0 closed .. 100 open) is sent as the Control4
level, 1:1.

Target, worked out on every step:
1. a hand hold is active: no target, nothing is sent;
2. before `open_at` or from `close_at`: closed (0), and the glare state clears;
3. glare tripped: `glare_position`;
4. otherwise open (100).

Glare is `cos(sun azimuth - facing) * cos(sun elevation) * DNI / 1000` with the sun at least 3 degrees up and in
front of the window. It trips at the threshold and releases under 0.8 x the threshold. With no usable Open-Meteo
reading (none yet, or the newest older than 6 h) the open and close times still run; only the glare state is frozen
as it is (OR22).

A hand move is an exact 0 or 100 report that differs from the current target and from the previous report, outside
the 240 s guard window after a send receipt (the SwitchBot driver's follow-up chase). Every other report is
feedback; `-` (unknown) resets the previous report. The module raises no alert; it only logs (OR23).

One command per curtain may be pending (queued, no receipt yet). It is recorded as sent at its receipt, expires
after 2 min, and is cleared by a refusal, a link drop, Automation off or Curtain Automation off.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import math

from astral.sun import azimuth as sun_azimuth
from astral.sun import elevation as sun_elevation

from dls.config import CurtainConfig, HouseConfig
from dls.curve import resolve_time_expr
from dls.state import CurtainPersistedState, PersistedState

# After a send receipt the SwitchBot driver publishes the target at once, then chases the real position for up to
# about 190 s (0.8 + 6 + 30 x (4 + r) s). Reports in this window are feedback (spec 7.6 v4.4, W6).
GUARD_WINDOW = timedelta(seconds=240)
PENDING_EXPIRY = timedelta(minutes=2)  # a command with no send receipt by then is dropped and decided again
HAND_LEVELS = (0, 100)  # the owner moves a curtain by hand only to fully closed or fully open (OR19 item 5)
MIN_SUN_ELEVATION = 3.0
RELEASE_RATIO = 0.8
WEATHER_MAX_AGE = timedelta(hours=6)  # an older reading counts as no reading (OR22)
NO_ID = "not wired: no Control4 id in house.yaml"


@dataclass(frozen=True)
class CurtainAutomationEvent:
    """The separate Curtain Automation switch (default Off): the actuator's `C <on|off>` line."""

    enabled: bool


@dataclass(frozen=True)
class CurtainReportEvent:
    """A curtain's reported level from Control4 (`CL`). The module range-checks it: anything that is not a number
    from 0 to 100 is ignored and logged. None is an unknown level (`-`)."""

    curtain: str
    level: object


@dataclass(frozen=True)
class CurtainSentEvent:
    """The actuator really sent the queued command `seq` (`OK <seq>`)."""

    seq: int


@dataclass(frozen=True)
class CurtainRefusedEvent:
    """The actuator refused the queued command `seq` (`ERR <seq> RANGE|CURTAIN|OFF|COFF`)."""

    seq: int
    reason: str | None = None


@dataclass(frozen=True)
class CurtainCommand:
    kind: str  # "OPEN" | "CLOSE" | "SET_POSITION"
    curtain: str
    seq: int
    value: int  # the Control4 level (openness, 1:1)
    time: datetime
    transition: str = "curtain"


def command_kind(level: int) -> str:
    return "OPEN" if level == 100 else "CLOSE" if level == 0 else "SET_POSITION"


def valid_level(level: object) -> int | None:
    """The reported level as an int, or None when it is not a number from 0 to 100."""
    if isinstance(level, bool):
        return None
    if isinstance(level, str):
        try:
            level = float(level.strip())
        except ValueError:
            return None
    if not isinstance(level, (int, float)) or not math.isfinite(level) or not 0 <= level <= 100:
        return None
    return int(round(level))


@dataclass
class CurtainStatus:
    """What the module worked out at the last step (read by the diagnostic log)."""

    target: int | None = None
    reason: str = ""
    dni: float | None = None
    glare_index: float = 0.0
    sun_azimuth: float = 0.0
    sun_elevation: float = 0.0
    level: int | None = None
    hold_end: datetime | None = None


@dataclass(frozen=True)
class _Pending:
    seq: int
    target: int
    queued_at: datetime


@dataclass
class _Volatile:
    reported: int | None = None  # previous valid reported level; None at the start and after a `-` report
    baseline: bool = False  # the first valid report after the start is the baseline, never a hand move
    pending: _Pending | None = None  # the one queued command waiting for its send receipt
    receipt_at: datetime | None = None  # the last send receipt (start of the guard window)
    status: CurtainStatus = field(default_factory=CurtainStatus)


class CurtainModule:
    def __init__(self, config: HouseConfig, state: PersistedState, *, next_seq) -> None:
        self.config = config
        self.state = state
        self._next_seq = next_seq
        self.shadow = config.shadow
        self.switch: bool | None = None  # Curtain Automation; None until the first report of it (treated as Off)
        self.linked = True  # False from a link drop until the next reconcile SNAP
        self.curtains = config.curtains
        for name in list(state.curtains):
            if name not in self.curtains:
                del state.curtains[name]
        for name in self.curtains:
            state.curtains.setdefault(name, CurtainPersistedState())
        self._vol = {
            name: _Volatile(receipt_at=state.curtains[name].last_sent_time) for name in self.curtains
        }
        self._weather: tuple[datetime, float] | None = None
        self._unwired_logged: set[str] = set()
        self.log: list[tuple[datetime, dict]] = []  # drained by the diagnostic log (Loki `curtain` stream)
        self.dirty = False  # a saved fact changed (a send, a hold start or end): the brain saves at once

    # ------------------------------------------------------------------ inputs
    def update_weather(self, measured_at: datetime, dni: float) -> None:
        if self._weather is None or measured_at >= self._weather[0]:
            self._weather = (measured_at, max(0.0, float(dni)))

    def set_switch(self, enabled: bool, now: datetime | None = None) -> None:
        """Curtain Automation. Off clears every pending command (m4). An Off-to-On edge clears each last sent level,
        so the first tick sends the present target even if it equals the old one (m3). The first report after a
        start is not an edge."""
        enabled = bool(enabled)
        previous, self.switch = self.switch, enabled
        if enabled and previous is False:
            for name, st in self.state.curtains.items():
                if st.last_sent is not None:
                    st.last_sent = st.last_sent_time = None
                    self.dirty = True
                if now is not None:
                    self._record(now, name, event="switch_on", last_sent_cleared=1)
        elif not enabled:
            self.drop_queue(now, reason="curtain_automation_off")

    def drop_queue(self, now: datetime | None = None, *, reason: str = "dropped") -> None:
        """Commands still pending will not get a receipt (Automation off, Curtain Automation off, link lost): they are
        decided again on a later tick."""
        for name, vol in self._vol.items():
            if vol.pending is not None:
                if now is not None:
                    self._record(now, name, event="pending_cleared", seq=vol.pending.seq,
                                 value=vol.pending.target, reason=reason)
                vol.pending = None

    def link_down(self, now: datetime | None = None) -> None:
        self.linked = False
        self.drop_queue(now, reason="link_down")

    def link_up(self) -> None:
        self.linked = True

    def owns(self, seq: int) -> bool:
        return any(vol.pending is not None and vol.pending.seq == seq for vol in self._vol.values())

    def _take_pending(self, seq: int) -> tuple[str, _Pending] | None:
        for name, vol in self._vol.items():
            if vol.pending is not None and vol.pending.seq == seq:
                pending, vol.pending = vol.pending, None
                return name, pending
        return None

    def sent(self, seq: int, now: datetime) -> bool:
        """The pending command went out. The last sent target is written now, not when it was queued. A receipt for
        a command that was already cleared (expired, refused, switched off) is ignored."""
        found = self._take_pending(seq)
        if found is None:
            return False
        name, pending = found
        st = self.state.curtains[name]
        st.last_sent, st.last_sent_time = pending.target, now
        self._vol[name].receipt_at = now
        self.dirty = True
        self._record(now, name, event="receipt", seq=seq, value=pending.target)
        return True

    def refused(self, seq: int, reason: str | None, now: datetime) -> bool:
        """`ERR <seq> ...`: the pending command is cleared at once and not recorded as sent."""
        found = self._take_pending(seq)
        if found is None:
            return False
        name, pending = found
        self._record(now, name, event="refused", seq=seq, value=pending.target, reason=reason or "")
        return True

    def report(self, name: str, level: object, now: datetime, *, gate_open: bool) -> None:
        """A reported level. The first valid one after the start is the baseline; an unchanged one is nothing. A hand
        move is an exact 0 or 100 that differs from the current target, outside the guard window after a send
        receipt (OR19 item 5). Any other report is feedback."""
        vol, st = self._vol.get(name), self.state.curtains.get(name)
        if vol is None or st is None:
            return
        if level is None:
            # `-` (the proxy's -1, unknown): never a hand move; the previous report is reset (spec 7.6).
            vol.reported = vol.status.level = None
            self._record(now, name, event="report", level="-")
            return
        checked = valid_level(level)
        if checked is None:
            self._record(now, name, event="report_ignored", reason="invalid_level", level=str(level)[:16])
            return
        previous, vol.reported = vol.reported, checked
        vol.status.level = checked
        first, vol.baseline = not vol.baseline, True
        target = vol.status.target
        if target is not None and checked != target:
            # Logged, never alerted (OR23): the curtain is not at the level DLS wants.
            self._record(now, name, event="report", level=checked, target=target)
        if first or checked == previous:
            return  # the start-up baseline, or a repeat: feedback
        if checked not in HAND_LEVELS or target is None or checked == target:
            return  # feedback: an interior level, the target itself, or no target yet
        if vol.receipt_at is not None and now - vol.receipt_at <= GUARD_WINDOW:
            return  # feedback: the driver's target echo and follow-up chase after a send
        if vol.pending is not None:
            return  # feedback: a command is on its way and its receipt is still due
        if self.shadow:
            # Shadow sends nothing, and DLS 1 may be driving the curtain: a move is only logged (OR18 spirit).
            self._record(now, name, event="hand_move", level=checked, target=target, held=0)
        elif not gate_open:
            return
        elif st.hold_end is None:
            st.hold_end = self.next_boundary(self.curtains[name], now)
            self.dirty = True
            self._record(now, name, event="hand_move", level=checked, target=target, held=1,
                         hold_end=st.hold_end.isoformat())
        else:
            # A second move during the hold restarts nothing: the hold still ends at the same boundary.
            self._record(now, name, event="hand_move", level=checked, target=target, held=1,
                         hold_end=st.hold_end.isoformat())

    # ------------------------------------------------------------------ schedule and sun
    def _local(self, now: datetime) -> datetime:
        tz = self.config.location.tz
        return now.astimezone(tz) if now.tzinfo else now.replace(tzinfo=tz)

    def bounds(self, cfg: CurtainConfig, day: date) -> tuple[datetime, datetime]:
        args = (day, self.config.wake_workday, self.config.wake_weekend)
        loc = self.config.location
        return (
            resolve_time_expr(cfg.open_at, *args, location=loc),
            resolve_time_expr(cfg.close_at, *args, location=loc),
        )

    def next_boundary(self, cfg: CurtainConfig, now: datetime) -> datetime:
        """The next `open_at` or `close_at` after `now`."""
        day = self._local(now).date()
        opens, closes = self.bounds(cfg, day)
        for boundary in (opens, closes):
            if boundary > now:
                return boundary
        return self.bounds(cfg, day + timedelta(days=1))[0]

    def sun_position(self, now: datetime) -> tuple[float, float]:
        observer = self.config.location.observer
        return float(sun_azimuth(observer, now)), float(sun_elevation(observer, now))

    def dni(self, now: datetime) -> float | None:
        """The DNI of the usable reading, or None when there is none: no reading yet, or the newest is older than
        6 h (OR22). Without one only glare waits; the open and close times still run."""
        if self._weather is None or now - self._weather[0] > WEATHER_MAX_AGE:
            return None
        return self._weather[1]

    @staticmethod
    def glare_index(cfg: CurtainConfig, azimuth: float, elevation: float, dni: float) -> float:
        if elevation < MIN_SUN_ELEVATION:
            return 0.0
        front = math.cos(math.radians(azimuth - cfg.facing_deg))
        if front <= 0:
            return 0.0
        return front * math.cos(math.radians(elevation)) * dni / 1000.0

    # ------------------------------------------------------------------ the step
    def _record(self, now: datetime, name: str, **fields) -> None:
        self.log.append((now, {"curtain": name, **fields}))

    def step(self, now: datetime, *, gate_open: bool) -> list[CurtainCommand]:
        """Work out each curtain's target and return the commands due. `gate_open` is False while the Automation
        switch or Curtain Automation is Off. In shadow nothing is returned and the would-be command is logged."""
        if not self.curtains:
            return []
        gate_open = gate_open and (self.shadow or self.linked)
        commands: list[CurtainCommand] = []
        azimuth, elevation = self.sun_position(now)
        dni = self.dni(now)
        for name, cfg in self.curtains.items():
            st, vol = self.state.curtains[name], self._vol[name]
            if vol.pending is not None and now - vol.pending.queued_at > PENDING_EXPIRY:
                self._record(now, name, event="expired", seq=vol.pending.seq, value=vol.pending.target)
                vol.pending = None
            if st.hold_end is not None and now >= st.hold_end:
                # The schedule takes over: the curtain is sent its target at once, even an equal one. This also
                # covers a hold that ended while DLS 2 was down (OR19 item 6).
                self._record(now, name, event="hold_end", hold_end=st.hold_end.isoformat())
                st.hold_end = None
                st.last_sent = st.last_sent_time = None
                self.dirty = True
            status = vol.status
            opens, closes = self.bounds(cfg, self._local(now).date())
            index = self.glare_index(cfg, azimuth, elevation, dni) if dni is not None else 0.0
            night = now < opens or now >= closes
            glare_before = st.glare
            if night:
                st.glare = False
            elif dni is None:
                pass  # no usable reading: the glare state is frozen as it is (OR22, W5)
            elif st.glare:
                st.glare = index >= RELEASE_RATIO * cfg.glare_threshold
            else:
                st.glare = index >= cfg.glare_threshold
            if st.glare != glare_before:
                self.dirty = True  # the glare state is saved when it changes (spec 7.6 restart)
            if night:
                target, reason = 0, "night"
            elif st.glare:
                target, reason = cfg.glare_position, "glare"
            else:
                target, reason = 100, "open"
            held = st.hold_end is not None
            changed = (status.target, status.reason, status.hold_end) != (target, reason, st.hold_end)
            status.target, status.reason, status.hold_end = target, reason, st.hold_end
            status.dni, status.glare_index = dni, index
            status.sun_azimuth, status.sun_elevation = azimuth, elevation
            if changed:
                self._record(now, name, event="target", target=target, reason="hand_hold" if held else reason,
                             computed=reason, glare_index=round(index, 3),
                             dni=None if dni is None else round(dni, 1), glare_frozen=int(dni is None and not night))
            if cfg.id is None and name not in self._unwired_logged:
                self._unwired_logged.add(name)
                self._record(now, name, event="unwired", reason=NO_ID)  # logged once, not alerted (OR23)
            if held or not gate_open or target == st.last_sent:
                continue
            if cfg.id is None and not self.shadow:
                continue  # not wired: nothing can reach this curtain
            if self.shadow:
                self._record(now, name, event="command", would=1, kind=command_kind(target), value=target,
                             reason=reason)
                st.last_sent, st.last_sent_time = target, now  # virtual: nothing was sent
                continue
            if vol.pending is not None:
                continue  # one command per curtain: wait for its receipt, refusal or expiry
            seq = self._next_seq()
            vol.pending = _Pending(seq, target, now)
            commands.append(CurtainCommand(command_kind(target), name, seq, target, now))
            self._record(now, name, event="command", would=0, kind=command_kind(target), value=target,
                         reason=reason, seq=seq)
        return commands

    def readings(self) -> list[dict]:
        """One record per curtain for the periodic diagnostic line (glare index, DNI, sun position)."""
        out = []
        for name in self.curtains:
            status, st = self._vol[name].status, self.state.curtains[name]
            if not status.reason:
                continue
            out.append({
                "curtain": name, "event": "reading", "target": status.target, "reason": status.reason,
                "glare_index": round(status.glare_index, 3),
                "dni": None if status.dni is None else round(status.dni, 1),
                "sun_azimuth": round(status.sun_azimuth, 1), "sun_elevation": round(status.sun_elevation, 1),
                "level": status.level, "last_sent": st.last_sent, "held": int(st.hold_end is not None),
            })
        return out
