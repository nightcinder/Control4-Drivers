"""Transition table, drift step, 60 s split, dead band, do-not-send-blind, confirm, colour (spec 7)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import math

from dls.config import HouseConfig, LightConfig
from dls.curve import round_half_up
from dls.feedback import LIFX_TOL, LUTRON_TOL
from dls.state import (
    LastColourCommand,
    LastLevelCommand,
    LightReport,
    PendingConfirm,
    PersistedState,
    VolatileState,
)

# Priority order matching spec section 7 table (higher index = lower priority)
TRANSITION_PRIORITY: dict[str, int] = {
    "grace_restore": 1,
    "walk_in": 2,
    "re_on": 3,
    "scene": 4,
    "arrival": 5,
    "robot_on": 6,
    "robot_off": 6,
    "people_to_robot": 7,
    "vacancy": 8,
    "wake": 9,
    "hours_start": 10,
    "hours_end": 11,
    "home_away_edge": 12,
    "on_from_off": 13,
    "drift": 14,
}

BLIND_CHECK_TRANSITIONS = frozenset({"drift", "hours_start", "hours_end", "wake"})
DRIFT_INTERVAL = timedelta(seconds=30)
CONFIRM_TIMEOUT = timedelta(seconds=5)
OFF_RETRY_INTERVAL = timedelta(minutes=5)


@dataclass(frozen=True)
class Command:
    """Command emitted by the brain core."""

    kind: str  # "SET" | "CCT"
    seq: int
    light_id: int
    value: int  # level 0..100 for SET, kelvin for CCT
    fade_ms: int
    transition: str
    priority: bool
    time: datetime


def drift_step(current_level: int, target_level: int) -> int:
    """Spec section 7: step = min(ceil(gap/10), 4, max(1, floor(level*0.15)))."""
    gap = abs(target_level - current_level)
    if gap < 1:
        return 0
    cap_pct = max(1, math.floor(current_level * 0.15))
    step = min(math.ceil(gap / 10.0), 4, cap_pct, gap)
    return int(step)


def next_drift_level(current_level: int, target_level: int) -> int:
    """Compute next level after one drift step toward target_level."""
    step = drift_step(current_level, target_level)
    if step == 0:
        return current_level
    if target_level > current_level:
        return min(100, current_level + step)
    return max(0, current_level - step)


def stepped_fade_next_target(
    current_level: int,
    final_target: int,
    now: datetime,
    window_end: datetime,
    step_duration_sec: float = 60.0,
) -> tuple[int, int]:
    """Compute (next_target, fade_ms) for a stepped fade capped at 60 s per step (spec 7)."""
    rem_sec = max(1.0, (window_end - now).total_seconds())
    rem_steps = max(1, math.ceil(rem_sec / min(60.0, step_duration_sec)))
    diff = final_target - current_level
    if diff == 0:
        return (final_target, 1000)
    # Spread evenly in whole points (steps differ by at most 1 point)
    if diff > 0:
        delta = round_half_up(diff / rem_steps)
        delta = max(1, min(diff, delta))
    else:
        delta = -round_half_up((-diff) / rem_steps)
        delta = min(-1, max(diff, delta))
    next_lvl = max(0, min(100, current_level + delta))
    step_ms = int(round_half_up((rem_sec / rem_steps) * 1000.0))
    step_ms = max(1000, min(60000, step_ms))
    return (next_lvl, step_ms)


def expected_level_at(
    light_id: int,
    at_time: datetime,
    state: PersistedState,
    volatile: VolatileState,
) -> float:
    """Linear expected level mid-fade for daylight own_light subtraction (spec 4.2)."""
    rep = volatile.latest_reports.get(light_id)
    last_cmd = state.last_level_cmds.get(light_id)
    if light_id in state.overrides:
        if rep is not None:
            return float(rep.level)
        return float(state.overrides[light_id].level)
    if last_cmd is None:
        return float(rep.level) if rep is not None else 0.0
    if at_time <= last_cmd.sent_time:
        return float(last_cmd.start_level)
    if at_time >= last_cmd.fade_end:
        return float(last_cmd.target)
    span = (last_cmd.fade_end - last_cmd.sent_time).total_seconds()
    if span <= 0:
        return float(last_cmd.target)
    frac = (at_time - last_cmd.sent_time).total_seconds() / span
    return last_cmd.start_level + frac * (last_cmd.target - last_cmd.start_level)


def _report_agrees(rep: LightReport, target: int) -> bool:
    if rep.is_lifx:
        if rep.target is None:
            return False
        return abs(rep.target - target) <= LIFX_TOL
    return abs(rep.level - target) <= LUTRON_TOL


class Sender:
    """Single command sender enforcing transition fades, dead band, do-not-send-blind, colour, and confirm."""

    def __init__(
        self, config: HouseConfig, state: PersistedState, volatile: VolatileState
    ) -> None:
        self.config = config
        self.state = state
        self.volatile = volatile
        self.alerts: list[str] = []

    def current_known_level(self, light_id: int) -> int:
        rep = self.volatile.latest_reports.get(light_id)
        last = self.state.last_level_cmds.get(light_id)
        if last is not None and (rep is None or last.sent_time > rep.reported_at):
            return last.target
        if rep is not None:
            if rep.is_lifx and rep.target is not None:
                return rep.target
            return rep.level
        if last is not None:
            return last.target
        return 0

    def current_known_kelvin(self, light_id: int) -> int | None:
        rep = self.volatile.latest_reports.get(light_id)
        if rep is not None and rep.kelvin is not None:
            return rep.kelvin
        last = self.state.last_colour_cmds.get(light_id)
        if last is not None:
            return last.kelvin
        return None

    def can_send_blind_checked(self, light_id: int, transition: str) -> bool:
        """Spec 7: drift, hours, wake only send if latest report agrees with last command."""
        if transition not in BLIND_CHECK_TRANSITIONS:
            return True
        if light_id in self.volatile.pending_confirms:
            return False
        last_cmd = self.state.last_level_cmds.get(light_id)
        ov = self.state.overrides.get(light_id)
        if ov is not None and (last_cmd is None or last_cmd.sent_time < ov.set_time):
            rep = self.volatile.latest_reports.get(light_id)
            if rep is None:
                return False
            return _report_agrees(rep, ov.level)
        if last_cmd is None:
            return True
        rep = self.volatile.latest_reports.get(light_id)
        if rep is None:
            return False
        if rep.reported_at < last_cmd.sent_time:
            return False
        return _report_agrees(rep, last_cmd.target)

    def transition_fade_ms(
        self, light: LightConfig, transition: str, target: int, explicit_ms: int | None = None
    ) -> int:
        """Choose fade duration in ms solely from the section 7 transition table."""
        if explicit_ms is not None:
            return max(1000, min(60000, explicit_ms))
        room = self.config.rooms[light.room_id]
        profile = self.config.profiles[room.profile]
        if transition == "grace_restore":
            ms = 1000
        elif transition == "walk_in":
            ms = int(profile.fade_in.total_seconds() * 1000)
        elif transition == "re_on":
            ms = 1000
        elif transition == "scene":
            ms = 2000
        elif transition == "arrival":
            ms = 3000
        elif transition == "robot_on":
            ms = 2000
        elif transition in ("robot_off", "people_to_robot", "vacancy", "on_from_off", "drift"):
            ms = 30000
        elif transition == "wake":
            ms = 60000
        elif transition == "home_away_edge":
            ms = 60000 if target == 0 else 3000
        elif transition == "hours_start":
            ms = min(60000, int(profile.start_fade.total_seconds() * 1000))
        elif transition == "hours_end":
            ms = min(60000, int(profile.end_fade.total_seconds() * 1000))
        else:
            ms = 30000
        return max(1000, min(60000, ms))

    def send_level(
        self,
        light: LightConfig,
        target: int,
        transition: str,
        now: datetime,
        desired_cct_k: int | None = None,
        explicit_fade_ms: int | None = None,
        ignore_dead_band: bool = False,
    ) -> list[Command]:
        """Emit CCT (if turning on from 0) + SET level command, respecting S4/S7/dead-band."""
        if not self.volatile.automation_enabled:
            return []
        if not light.enabled or not self.config.rooms[light.room_id].enabled:
            return []

        curr = self.current_known_level(light.id)
        if not ignore_dead_band and abs(target - curr) < 1:
            return []

        if not self.can_send_blind_checked(light.id, transition):
            return []

        fade_ms = self.transition_fade_ms(light, transition, target, explicit_fade_ms)
        priority = transition in ("grace_restore", "walk_in")
        cmds: list[Command] = []

        # Colour lamp turning on from 0: send CCT (1 s) immediately before SET (spec 7)
        if curr == 0 and target > 0 and desired_cct_k is not None:
            self.volatile.cmd_seq += 1
            cct_cmd = Command(
                kind="CCT",
                seq=self.volatile.cmd_seq,
                light_id=light.id,
                value=desired_cct_k,
                fade_ms=1000,
                transition=transition,
                priority=priority,
                time=now,
            )
            cmds.append(cct_cmd)
            self.state.last_colour_cmds[light.id] = LastColourCommand(
                kelvin=desired_cct_k, sent_time=now
            )
            self.volatile.colour_drift_ticks[light.id] = now

        self.volatile.cmd_seq += 1
        seq = self.volatile.cmd_seq
        set_cmd = Command(
            kind="SET",
            seq=seq,
            light_id=light.id,
            value=target,
            fade_ms=fade_ms,
            transition=transition,
            priority=priority,
            time=now,
        )
        cmds.append(set_cmd)

        rep = self.volatile.latest_reports.get(light.id)
        start_lvl = float(rep.level) if rep is not None else float(curr)
        self.state.last_level_cmds[light.id] = LastLevelCommand(
            start_level=start_lvl,
            target=target,
            sent_time=now,
            fade_end=now + timedelta(milliseconds=fade_ms),
            transition_type=transition,
        )
        self.volatile.drift_ticks[light.id] = now
        self.volatile.pending_confirms[light.id] = PendingConfirm(
            seq=seq,
            target=target,
            is_cct=False,
            kelvin=None,
            sent_time=now,
            fade_ms=fade_ms,
            transition_type=transition,
        )
        return cmds

    def send_colour_drift(
        self,
        light: LightConfig,
        target_kelvin: int,
        now: datetime,
    ) -> list[Command]:
        """Drift colour temperature while lamp is on (max 50 K/30 s, 50 K dead band)."""
        if not self.volatile.automation_enabled:
            return []
        curr_lvl = self.current_known_level(light.id)
        if curr_lvl <= 0:
            return []
        last_tick = self.volatile.colour_drift_ticks.get(light.id)
        if last_tick is not None and (now - last_tick) < DRIFT_INTERVAL:
            return []
        curr_k = self.current_known_kelvin(light.id)
        if curr_k is None:
            curr_k = target_kelvin
        diff = target_kelvin - curr_k
        if abs(diff) < 50:
            return []
        step = max(-50, min(50, diff))
        next_k = curr_k + step
        if light.cct_range is not None:
            next_k = max(light.cct_range[0], min(light.cct_range[1], next_k))
        if next_k == curr_k:
            return []

        self.volatile.cmd_seq += 1
        cmd = Command(
            kind="CCT",
            seq=self.volatile.cmd_seq,
            light_id=light.id,
            value=next_k,
            fade_ms=30000,
            transition="drift",
            priority=False,
            time=now,
        )
        self.state.last_colour_cmds[light.id] = LastColourCommand(
            kelvin=next_k, sent_time=now
        )
        self.volatile.colour_drift_ticks[light.id] = now
        return [cmd]

    def process_confirm_timeouts(self, now: datetime) -> list[Command]:
        """Retry unconfirmed commands after 5 s; retry off commands every 5 min (spec 7)."""
        if not self.volatile.automation_enabled:
            return []
        cmds: list[Command] = []
        to_remove: list[int] = []

        for lid, pend in list(self.volatile.pending_confirms.items()):
            elapsed = now - pend.sent_time
            if pend.retries == 0 and elapsed >= CONFIRM_TIMEOUT:
                pend.retries = 1
                rem_ms = max(1000, pend.fade_ms - int(elapsed.total_seconds() * 1000))
                pend.sent_time = now
                self.volatile.cmd_seq += 1
                pend.seq = self.volatile.cmd_seq
                cmds.append(
                    Command(
                        kind="CCT" if pend.is_cct else "SET",
                        seq=pend.seq,
                        light_id=lid,
                        value=pend.kelvin if pend.is_cct and pend.kelvin is not None else pend.target,
                        fade_ms=rem_ms,
                        transition=pend.transition_type,
                        priority=False,
                        time=now,
                    )
                )
            elif pend.retries >= 1 and pend.last_off_retry is None and elapsed >= CONFIRM_TIMEOUT:
                if lid not in self.volatile.not_responding:
                    self.volatile.not_responding.add(lid)
                    self.alerts.append(f"Light {lid} not responding")
                if not pend.is_cct and pend.target == 0:
                    pend.last_off_retry = now
                else:
                    to_remove.append(lid)
            elif lid in self.volatile.not_responding and not pend.is_cct and pend.target == 0:
                if pend.last_off_retry is not None and (now - pend.last_off_retry) >= OFF_RETRY_INTERVAL:
                    pend.last_off_retry = now
                    self.volatile.cmd_seq += 1
                    pend.seq = self.volatile.cmd_seq
                    cmds.append(
                        Command(
                            kind="SET",
                            seq=pend.seq,
                            light_id=lid,
                            value=0,
                            fade_ms=max(1000, pend.fade_ms),
                            transition=pend.transition_type,
                            priority=False,
                            time=now,
                        )
                    )

        for lid in to_remove:
            self.volatile.pending_confirms.pop(lid, None)

        return cmds
