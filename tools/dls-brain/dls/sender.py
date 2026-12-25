"""Transition table, drift step, 60 s split, dead band, do-not-send-blind, confirm, colour (spec 7)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import math

from dls.config import VACANCY_FADE, WALK_IN_FADE, HouseConfig, LightConfig
from dls.curve import round_half_up
from dls.feedback import matches_target, reported_target
from dls.state import (
    LastColourCommand,
    LastLevelCommand,
    LightReport,
    PendingConfirm,
    PersistedState,
    VolatileState,
)

VACANCY_FADE_MS = int(VACANCY_FADE.total_seconds() * 1000)
WALK_IN_FADE_MS = int(WALK_IN_FADE.total_seconds() * 1000)

# Priority order matching spec section 7 table (higher index = lower priority)
TRANSITION_PRIORITY: dict[str, int] = {
    "return": 1,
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
    *,
    shadow: bool = False,
) -> float:
    """Linear expected level mid-fade for daylight own_light subtraction (spec 4.2)."""
    rep = volatile.latest_reports.get(light_id)
    last_cmd = state.last_level_cmds.get(light_id)
    ov = state.overrides.get(light_id)
    if last_cmd is None or (ov is not None and last_cmd.sent_time < ov.set_time) or (
        not shadow and rep is not None and rep.reported_at >= last_cmd.sent_time
        and rep.level is not None and not matches_target(rep, last_cmd.target)
    ):
        if rep is not None and rep.level is not None:
            return float(rep.level)
        return float(ov.level) if ov is not None else 0.0
    if at_time <= last_cmd.sent_time:
        return float(last_cmd.start_level)
    if at_time >= last_cmd.fade_end:
        return float(last_cmd.target)
    span = (last_cmd.fade_end - last_cmd.sent_time).total_seconds()
    if span <= 0:
        return float(last_cmd.target)
    frac = (at_time - last_cmd.sent_time).total_seconds() / span
    return last_cmd.start_level + frac * (last_cmd.target - last_cmd.start_level)


class Sender:
    """Single command sender enforcing transition fades, dead band, do-not-send-blind, colour, and confirm."""

    def __init__(
        self, config: HouseConfig, state: PersistedState, volatile: VolatileState
    ) -> None:
        self.config = config
        self.state = state
        self.volatile = volatile

    @property
    def alerts(self) -> list[str]:
        unread = self.volatile.not_readable  # one line per light: it replaces the others
        return [
            *(f"{self.config.light_name(lid)} not readable" for lid in sorted(unread)),
            *(f"{self.config.light_name(lid)} not responding" for lid in sorted(self.volatile.not_responding - unread)),
            *(
                f"{self.config.light_name(lid)} refused {reason}"
                for lid, reason in sorted(self.volatile.refused_lights.items()) if lid not in unread
            ),
        ]

    def stop(self) -> None:
        self.volatile.automation_enabled = False
        self.volatile.pending_confirms.clear()
        self.volatile.pending_colour_confirms.clear()
        self.volatile.off_retries.clear()

    def _track(self, lid: int, pending: PendingConfirm) -> None:
        self.volatile.latest_commands[lid, pending.is_cct] = pending
        if pending.is_cct:
            self.volatile.pending_colour_confirms[lid] = pending
        else:
            self.volatile.off_retries.pop(lid, None)
            self.volatile.pending_confirms[lid] = pending

    def current_known_level(self, light_id: int) -> int:
        rep = self.volatile.latest_reports.get(light_id)
        last = self.state.last_level_cmds.get(light_id)
        if last is not None and (
            self.config.shadow or rep is None or last.sent_time > rep.reported_at or matches_target(rep, last.target)
        ):
            return last.target
        if rep is not None:
            value = reported_target(rep)
            if value is not None:
                return value
        if last is not None:
            return last.target
        return 0

    def current_known_kelvin(self, light_id: int) -> int | None:
        rep = self.volatile.latest_reports.get(light_id)
        last = self.state.last_colour_cmds.get(light_id)
        if self.config.shadow and last is not None:
            return last.kelvin
        if rep is not None and rep.kelvin is not None:
            return rep.kelvin
        if last is not None:
            return last.kelvin
        return None

    def can_send_blind_checked(self, light_id: int, transition: str) -> bool:
        """Spec 7: drift, hours, wake only send if latest report agrees with last command."""
        if transition not in BLIND_CHECK_TRANSITIONS:
            return True
        if light_id in self.volatile.pending_confirms:
            return False
        last = self.state.last_level_cmds.get(light_id)
        rep = self.volatile.latest_reports.get(light_id)
        ov = self.state.overrides.get(light_id)
        if ov is not None and (last is None or last.sent_time < ov.set_time):
            return rep is not None and matches_target(rep, ov.level)
        if self.config.shadow:
            return rep is not None and rep.level is not None
        if last is None:
            return rep is None or rep.level is not None
        return rep is not None and rep.reported_at >= last.sent_time and matches_target(rep, last.target)

    def can_send(
        self, light: LightConfig, target: int, transition: str,
        *, colour: bool = False, glide: bool = False, now: datetime,
    ) -> bool:
        lid = light.id
        room = self.config.rooms[light.room_id]
        if not room.enabled or (
            not self.config.shadow and not self.volatile.automation_enabled
        ):
            return False
        if (
            room.id in self.volatile.rooms_awaiting_sensor_reread
            or lid in self.volatile.pending_reconcile
            or lid in self.volatile.unadopted_lights
            or lid in self.volatile.pending_lifx_second
        ):
            return False
        ov = self.state.overrides.get(lid)
        if colour and lid in self.state.colour_holds and now < self.state.colour_holds[lid].end_time:
            return False
        held_fade = (
            ov is not None and ov.kind == "end_fade_raise" and transition == "hours_end"
            and ov.end_time is not None and now >= ov.end_time
        )
        if ov is not None and (colour or (not glide and not held_fade and transition not in ("scene", "walk_in"))):
            return False
        rep = self.volatile.latest_reports.get(lid)
        if rep is not None and rep.level is None:
            return False  # an offline light is unavailable: it is sent nothing (spec 7.5)
        return True

    def _colour_target(self, light_id: int, target: int | None) -> int | None:
        bounds = self.volatile.kelvin_ranges.get(light_id)
        if target is None or bounds is None:
            return None
        return max(bounds[0], min(bounds[1], target))

    def _colour_command(
        self, light_id: int, kelvin: int, now: datetime, transition: str, priority: bool,
        *, preface: bool = False,
    ) -> Command:
        fade_ms = 1000 if preface else 30000
        self.volatile.cmd_seq += 1
        seq = self.volatile.cmd_seq
        self.state.last_colour_cmds[light_id] = LastColourCommand(kelvin=kelvin, sent_time=now)
        self.volatile.colour_drift_ticks[light_id] = now
        if not self.config.shadow:
            self._track(light_id, PendingConfirm(
                seq, kelvin, True, kelvin, now, fade_ms, transition, priority=priority,
            ))
        return Command("CCT", seq, light_id, kelvin, fade_ms, transition, priority, now)

    def stepped_target(
        self, light: LightConfig, target: int, transition: str,
        now: datetime, start: datetime, end: datetime,
    ) -> tuple[int, int] | None:
        current = self.current_known_level(light.id)
        if current == target:
            return None
        last = self.state.last_level_cmds.get(light.id)
        if last is not None and last.transition_type == transition and last.sent_time >= start:
            start = max(start, last.fade_end)
        if now < start or start >= end:
            return None
        slots = min(abs(target - current), max(1, math.ceil((end - start).total_seconds() / 60)))
        interval = (end - start) / slots
        start += interval * min(slots - 1, (now - start) // interval)
        step_end = min(end, start + interval)
        if now < step_end - timedelta(seconds=60):
            return None
        step, _ = stepped_fade_next_target(current, target, start, end)
        fade_ms = round_half_up((step_end - now).total_seconds() * 1000)
        return step, fade_ms

    def wake_target(
        self, light: LightConfig, now: datetime, start: datetime, ramp: timedelta, level: int,
    ) -> tuple[int, int] | None:
        level = min(level, light.max_level, self.config.profiles[self.config.rooms[light.room_id].profile].max_level)
        current = self.current_known_level(light.id)
        if level <= 0 or current >= level:
            return None
        interval = ramp / level
        fade = min(interval, timedelta(seconds=60))
        elapsed = now - start
        # A late start (spec 4.3, OA7) comes up at the clock level for this moment with a short fade; a missed ramp
        # is never replayed.
        clock = level if elapsed >= ramp else round_half_up(level * (elapsed / ramp))
        if clock - current >= 2:
            return clock, 1000
        completed = elapsed // interval if interval else level
        step = min(level, completed + 1)
        end = start + interval * step
        if step <= current or now < end - fade:
            return None
        return step, round_half_up((end - now).total_seconds() * 1000)

    def transition_fade_ms(
        self, light: LightConfig, transition: str, target: int, explicit_ms: int | None = None
    ) -> int:
        """Choose fade duration in ms solely from the section 7 transition table."""
        if explicit_ms is not None:
            return max(1000, min(60000, explicit_ms))
        room = self.config.rooms[light.room_id]
        profile = self.config.profiles[room.profile]
        if transition == "walk_in":
            ms = WALK_IN_FADE_MS
        elif transition == "re_on":
            ms = 1000
        elif transition == "scene":
            ms = 2000
        elif transition == "arrival":
            ms = 3000
        elif transition == "robot_on":
            ms = 2000
        elif transition == "vacancy":
            ms = VACANCY_FADE_MS
        elif transition in ("robot_off", "people_to_robot", "on_from_off", "drift", "return"):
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
        glide: bool = False,
        fade_plan_start_level: float | None = None,
    ) -> list[Command]:
        """Emit CCT (if turning on from 0) + SET level command, respecting S4/S7/dead-band."""
        if not self.can_send(light, target, transition, glide=glide, now=now):
            return []

        curr = self.current_known_level(light.id)
        room_state = self.state.rooms[light.room_id]
        last = self.state.last_level_cmds.get(light.id)
        falling = last is not None and now < last.fade_end and last.target < target
        # A walk-in only raises a light, but it must stop a fade that is on its way below the target.
        if transition == "walk_in" and not falling and target < expected_level_at(
            light.id, now, self.state, self.volatile, shadow=self.config.shadow,
        ):
            return []
        # The wake early-end fade ends at 0 in a released (`clearing`) room or one Away ended (spec 7.3 v4.4).
        if target == 0 and transition not in ("scene", "re_on", "wake") and room_state.occupancy in ("people", "clearing"):
            return []
        if not ignore_dead_band and abs(target - curr) < 1:
            return []

        if not self.can_send_blind_checked(light.id, transition):
            return []

        fade_ms = self.transition_fade_ms(light, transition, target, explicit_fade_ms)
        priority = transition == "walk_in"
        cmds: list[Command] = []

        # A preface is allowed with the same readiness and lane as its SET.
        kelvin = self._colour_target(light.id, desired_cct_k)
        if curr == 0 and target > 0 and kelvin is not None and self.can_send(
            light, target, transition, colour=True, now=now,
        ):
            cmds.append(self._colour_command(light.id, kelvin, now, transition, priority, preface=True))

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

        start_lvl = expected_level_at(light.id, now, self.state, self.volatile, shadow=self.config.shadow)
        self.state.last_level_cmds[light.id] = LastLevelCommand(
            start_level=start_lvl,
            target=target,
            sent_time=now,
            fade_end=now + timedelta(milliseconds=fade_ms),
            transition_type=transition,
            fade_plan_start_level=fade_plan_start_level,
        )
        self.volatile.drift_ticks[light.id] = now
        if not self.config.shadow:
            self._track(light.id, PendingConfirm(
                seq=seq, target=target, is_cct=False, kelvin=None, sent_time=now,
                fade_ms=fade_ms, transition_type=transition, priority=priority,
            ))
        return cmds

    def send_colour_drift(
        self,
        light: LightConfig,
        target_kelvin: int,
        now: datetime,
    ) -> list[Command]:
        """Drift colour temperature while the lamp is on and its level is confirmed."""
        lid = light.id
        target = self._colour_target(lid, target_kelvin)
        if (
            target is None or not self.can_send(light, target, "drift", colour=True, now=now)
            or not self.can_send_blind_checked(lid, "drift") or lid in self.volatile.pending_colour_confirms
            or self.current_known_level(lid) <= 0
        ):
            return []
        last_tick = self.volatile.colour_drift_ticks.get(lid)
        if last_tick is not None and now - last_tick < DRIFT_INTERVAL:
            return []
        current = self.current_known_kelvin(lid)
        if current is None or abs(target - current) < 50:
            return []
        step = current + max(-50, min(50, target - current))
        value = self._colour_target(lid, step)
        if value is None or value == current:
            return []
        return [self._colour_command(lid, value, now, "drift", False)]

    def _retry_allowed(
        self, light: LightConfig, pending: PendingConfirm, now: datetime, *, busy: bool = False,
    ) -> bool:
        lid = light.id
        rs = self.state.rooms[light.room_id]
        transition = pending.transition_type
        override = self.state.overrides.get(lid)
        if override is not None and override.set_time > pending.sent_time:
            return False
        if not self.can_send(
            light, pending.target, transition, colour=pending.is_cct,
            glide=override is not None and transition == "drift",
            now=now,
        ):
            return False
        if pending.is_cct:
            return (
                self._colour_target(lid, pending.target) == pending.target
                and self.current_known_level(lid) > 0
                and (busy or self.can_send_blind_checked(lid, "drift"))
            )
        if transition == "scene":
            return override is not None and override.kind == "scene"
        if transition in ("robot_on", "people_to_robot"):
            return rs.occupancy == "robot"
        if transition == "hours_end":
            return rs.occupancy == "vacant"
        if transition == "wake" and self.config.rooms[light.room_id].source == "sensor":
            # OR21: a wake step that turns a light on is never repeated in a vacant room.
            # An unconfirmed off is retried in vacant or clearing, and in people while
            # the early-end fade runs; a raise is retried in people, or in clearing
            # while the early-end fade runs.
            early_end = rs.wake_early_end_start is not None
            if pending.target == 0:
                return rs.occupancy in ("vacant", "clearing") or (
                    rs.occupancy == "people" and early_end
                )
            return rs.occupancy == "people" or (rs.occupancy == "clearing" and early_end)
        if pending.target == 0:
            return rs.occupancy == "vacant"
        if transition == "home_away_edge" and rs.occupancy == "vacant":
            room = self.config.rooms[light.room_id]
            return room.away_lamp is not None and room.away_lamp.light_id == lid
        return rs.occupancy in ("people", "clearing", "wake", "robot")

    def _retry(self, lid: int, pending: PendingConfirm, now: datetime, fade_ms: int) -> Command:
        self.volatile.cmd_seq += 1
        pending.seq = self.volatile.cmd_seq
        return Command(
            "CCT" if pending.is_cct else "SET", pending.seq, lid, pending.target,
            fade_ms, transition=pending.transition_type, priority=pending.priority, time=now,
        )

    def _retry_once(self, lid: int, pending: PendingConfirm, now: datetime) -> Command:
        elapsed = now - pending.sent_time
        pending.retries = 1
        pending.sent_time = now
        # A resent walk-in keeps the whole walk-in fade: a lost command must not turn into a 1 s jump from dark.
        floor_ms = WALK_IN_FADE_MS if pending.transition_type == "walk_in" and not pending.is_cct else 1000
        fade_ms = max(floor_ms, pending.fade_ms - round_half_up(elapsed.total_seconds() * 1000))
        self._track(lid, pending)
        return self._retry(lid, pending, now, fade_ms)

    def refuse(self, seq: int, reason: str, now: datetime) -> Command | None:
        if reason not in ("BUSY", "LIGHT", "RANGE", "OFF"):
            return None
        match = next(
            ((key, cmd) for key, cmd in self.volatile.latest_commands.items() if cmd.seq == seq),
            None,
        )
        if match is None:
            return None
        (lid, is_cct), pending = match
        if (
            reason == "BUSY" and pending.retries == 0 and not pending.confirmed
            and self._retry_allowed(self.config.lights_by_id[lid], pending, now, busy=True)
        ):
            retry = self._retry_once(lid, pending, now)
            if not is_cct:
                last = self.state.last_level_cmds.get(lid)
                report = self.volatile.latest_reports.get(lid)
                current = report.level if report is not None else None
                if last is not None:
                    if current is not None:
                        last.start_level = current
                    last.sent_time = now
                    last.fade_end = now + timedelta(milliseconds=retry.fade_ms)
            return retry
        if reason == "BUSY":
            reason = "LIGHT"

        self.volatile.latest_commands.pop((lid, is_cct))
        report = self.volatile.latest_reports.get(lid)
        if is_cct:
            self.volatile.pending_colour_confirms.pop(lid, None)
            if report is None or report.kelvin is None:
                self.state.last_colour_cmds.pop(lid, None)
            else:
                self.state.last_colour_cmds[lid] = LastColourCommand(report.kelvin, now)
        else:
            self.volatile.pending_confirms.pop(lid, None)
            level = reported_target(report) if report is not None else None
            if level is None:
                self.state.last_level_cmds.pop(lid, None)
            else:
                self.state.last_level_cmds[lid] = LastLevelCommand(
                    level, level, now, now, pending.transition_type,
                )
            if pending.target == 0 and reason != "OFF" and self.volatile.automation_enabled:
                self.volatile.off_retries[lid] = (now + OFF_RETRY_INTERVAL, pending.transition_type)
        if reason == "OFF":
            self.stop()
        else:
            self.volatile.refused_lights[lid] = reason
        return None

    def process_confirm_timeouts(self, now: datetime) -> list[Command]:
        """Retry the latest unconfirmed commands while their transition still applies."""
        if not self.volatile.automation_enabled or self.config.shadow:
            return []
        commands: list[Command] = []
        for lid, (due, transition) in list(self.volatile.off_retries.items()):
            if now < due:
                continue
            self.volatile.off_retries.pop(lid)
            commands.extend(self.send_level(self.config.lights_by_id[lid], 0, transition, now))
        for pending_by_light in (self.volatile.pending_confirms, self.volatile.pending_colour_confirms):
            for lid, pending in list(pending_by_light.items()):
                elapsed = now - pending.sent_time
                if elapsed < CONFIRM_TIMEOUT:
                    continue
                if not self._retry_allowed(self.config.lights_by_id[lid], pending, now):
                    pending_by_light.pop(lid)
                    continue
                if pending.retries == 0:
                    commands.append(self._retry_once(lid, pending, now))
                    continue
                elif pending.last_off_retry is None:
                    self.volatile.not_responding.add(lid)
                    if pending.is_cct or pending.target != 0:
                        pending_by_light.pop(lid)
                    else:
                        pending.last_off_retry = now
                    continue
                elif now - pending.last_off_retry >= OFF_RETRY_INTERVAL:
                    pending.last_off_retry = now
                    fade_ms = pending.fade_ms
                else:
                    continue
                commands.append(self._retry(lid, pending, now, fade_ms))
        return commands
