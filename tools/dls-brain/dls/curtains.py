"""Curtain module (docs/presence-night-rewrite-spec.md v4.3, section 7.6, OR17, OR19).

Pure: no wall-clock calls, no I/O. The brain feeds it reported levels, send receipts and the Open-Meteo sample, and
asks for the commands due at `now`. A curtain's openness (0 closed .. 100 open) is sent as the Control4 level, 1:1.

Target, worked out on every step:
1. a hand hold is active: no target, nothing is sent;
2. before `open_at` or from `close_at`: closed (0), and the glare state clears;
3. glare tripped: `glare_position`;
4. otherwise open (100).

Glare is `cos(sun azimuth - facing) * cos(sun elevation) * DNI / 1000` with the sun at least 3 degrees up and in
front of the window. It trips at the threshold and releases under 0.8 x the threshold.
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

FEEDBACK_WINDOW = timedelta(seconds=30)  # a report this soon after a command is its feedback (SwitchBot is slow)
HAND_MIN_POINTS = 5  # a report further than this from the last level sent is a hand move
MIN_SUN_ELEVATION = 3.0
RELEASE_RATIO = 0.8
WEATHER_MAX_AGE = timedelta(hours=6)
CLEAR_SKY_DNI = 1000.0  # DNI taken when the Open-Meteo data is missing or too old


@dataclass(frozen=True)
class CurtainAutomationEvent:
    """The separate Curtain Automation switch (default Off)."""

    enabled: bool


@dataclass(frozen=True)
class CurtainReportEvent:
    """A curtain's reported level (0..100) from Control4."""

    curtain: str
    level: int


@dataclass(frozen=True)
class CurtainSentEvent:
    """The actuator really sent the queued command `seq`."""

    seq: int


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


@dataclass
class CurtainStatus:
    """What the module worked out at the last step (read by the diagnostic log)."""

    target: int | None = None
    reason: str = ""
    dni: float = CLEAR_SKY_DNI
    glare_index: float = 0.0
    sun_azimuth: float = 0.0
    sun_elevation: float = 0.0
    level: int | None = None
    hold_end: datetime | None = None


@dataclass
class _Volatile:
    reported: int | None = None  # last reported level; None until the first report after the start
    inflight: dict[int, int] = field(default_factory=dict)  # queued command seq -> target
    status: CurtainStatus = field(default_factory=CurtainStatus)


class CurtainModule:
    def __init__(self, config: HouseConfig, state: PersistedState, *, next_seq) -> None:
        self.config = config
        self.state = state
        self._next_seq = next_seq
        self.shadow = config.shadow
        self.switch = False
        self.curtains = config.curtains
        for name in list(state.curtains):
            if name not in self.curtains:
                del state.curtains[name]
        for name in self.curtains:
            state.curtains.setdefault(name, CurtainPersistedState())
        self._vol = {name: _Volatile() for name in self.curtains}
        self._weather: tuple[datetime, float] | None = None
        self.log: list[tuple[datetime, dict]] = []  # drained by the diagnostic log (Loki `curtain` stream)
        self.dirty = False  # a saved fact changed (a send, a hold start or end): the brain saves at once

    # ------------------------------------------------------------------ inputs
    def update_weather(self, measured_at: datetime, dni: float) -> None:
        if self._weather is None or measured_at >= self._weather[0]:
            self._weather = (measured_at, max(0.0, float(dni)))

    def set_switch(self, enabled: bool) -> None:
        self.switch = bool(enabled)

    def drop_queue(self) -> None:
        """Commands still queued will not go out (Automation off, link lost): they are decided again."""
        for vol in self._vol.values():
            vol.inflight.clear()

    def sent(self, seq: int, now: datetime) -> bool:
        """The queued command went out. The last sent target is written now, not when it was queued."""
        for name, vol in self._vol.items():
            if seq in vol.inflight:
                target = vol.inflight.pop(seq)
                st = self.state.curtains[name]
                st.last_sent, st.last_sent_time = target, now
                self.dirty = True
                return True
        return False

    def report(self, name: str, level: int, now: datetime, *, gate_open: bool) -> None:
        """A reported level. The first after the start is the baseline. A later change outside the 30 s feedback
        window that is more than 5 points from the last level DLS sent is a hand move (OR19)."""
        vol, st = self._vol.get(name), self.state.curtains.get(name)
        if vol is None or st is None or not isinstance(level, (int, float)) or isinstance(level, bool):
            return
        level = int(level)
        previous, vol.reported = vol.reported, level
        vol.status.level = level
        if previous is None or level == previous:
            return
        reference = st.last_sent if st.last_sent is not None else previous
        recent = st.last_sent_time is not None and now - st.last_sent_time <= FEEDBACK_WINDOW
        if recent or abs(level - reference) <= HAND_MIN_POINTS:
            return
        if self.shadow:
            # Shadow sends nothing, and DLS 1 may be driving the curtain: a move is only logged (OR18 spirit).
            self._record(now, name, event="hand_move", level=level, last_sent=reference, held=0)
        elif not gate_open:
            return
        elif st.hold_end is None:
            st.hold_end = self.next_boundary(self.curtains[name], now)
            self.dirty = True
            self._record(now, name, event="hand_move", level=level, last_sent=reference, held=1,
                         hold_end=st.hold_end.isoformat())
        else:
            self._record(now, name, event="hand_move", level=level, last_sent=reference, held=1,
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

    def dni(self, now: datetime) -> float:
        if self._weather is None or now - self._weather[0] > WEATHER_MAX_AGE:
            return CLEAR_SKY_DNI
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
        commands: list[CurtainCommand] = []
        azimuth, elevation = self.sun_position(now)
        dni = self.dni(now)
        for name, cfg in self.curtains.items():
            st, vol = self.state.curtains[name], self._vol[name]
            if st.hold_end is not None and now >= st.hold_end:
                # The schedule takes over: the curtain is sent its target at once, even an equal one.
                self._record(now, name, event="hold_end", hold_end=st.hold_end.isoformat())
                st.hold_end = None
                st.last_sent = st.last_sent_time = None
                self.dirty = True
            opens, closes = self.bounds(cfg, self._local(now).date())
            index = self.glare_index(cfg, azimuth, elevation, dni)
            night = now < opens or now >= closes
            if night:
                st.glare = False
            elif st.glare:
                st.glare = index >= RELEASE_RATIO * cfg.glare_threshold
            else:
                st.glare = index >= cfg.glare_threshold
            if night:
                target, reason = 0, "night"
            elif st.glare:
                target, reason = cfg.glare_position, "glare"
            else:
                target, reason = 100, "open"
            held = st.hold_end is not None
            status = vol.status
            changed = (status.target, status.reason, status.hold_end) != (target, reason, st.hold_end)
            status.target, status.reason, status.hold_end = target, reason, st.hold_end
            status.dni, status.glare_index = dni, index
            status.sun_azimuth, status.sun_elevation = azimuth, elevation
            if changed:
                self._record(now, name, event="target", target=target, reason="hand_hold" if held else reason,
                             computed=reason, glare_index=round(index, 3), dni=round(dni, 1))
            if held or not gate_open or target == st.last_sent:
                continue
            if self.shadow:
                self._record(now, name, event="command", would=1, kind=command_kind(target), value=target,
                             reason=reason)
                st.last_sent, st.last_sent_time = target, now  # virtual: nothing was sent
                continue
            if target in vol.inflight.values() and list(vol.inflight.values())[-1] == target:
                continue  # already queued, waiting for its send receipt
            seq = self._next_seq()
            vol.inflight[seq] = target
            commands.append(CurtainCommand(command_kind(target), name, seq, target, now))
            self._record(now, name, event="command", would=0, kind=command_kind(target), value=target,
                         reason=reason, seq=seq)
        return commands

    def readings(self) -> list[dict]:
        """One record per curtain for the periodic diagnostic line (glare index, DNI, sun position)."""
        out = []
        for name in self.curtains:
            status, st = self._vol[name].status, self.state.curtains[name]
            if status.target is None:
                continue
            out.append({
                "curtain": name, "event": "reading", "target": status.target, "reason": status.reason,
                "glare_index": round(status.glare_index, 3), "dni": round(status.dni, 1),
                "sun_azimuth": round(status.sun_azimuth, 1), "sun_elevation": round(status.sun_elevation, 1),
                "level": status.level, "last_sent": st.last_sent, "held": int(st.hold_end is not None),
            })
        return out
