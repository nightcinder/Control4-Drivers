"""Section 5 state table: persisted and volatile state with atomic JSON save/load."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import json
import math
import os
from pathlib import Path
import tempfile
from typing import Any


def _dt_to_iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt is not None else None


def _iso_to_dt(raw: str | None) -> datetime | None:
    if raw is None:
        return None
    return datetime.fromisoformat(raw)


def _finite_number(value: Any) -> float:
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("expected a finite number")
    return float(value)


@dataclass
class OverrideRecord:
    """Section 5 row 1: Override per light."""

    level: int
    is_off: bool
    kind: str
    set_time: datetime
    glide_baseline: float = 1.0  # lowest g observed since baseline time b
    end_time: datetime | None = None
    # Set on a hold a walk-in restored for a light not yet read after a gap: the level the light was left at (9.3).
    left_at: int | None = None
    in_wake: bool = False  # a scene switch-off made during a running wake (4.3); a hand's is the kind `wake_hand`

    def to_dict(self) -> dict[str, Any]:
        return {
            "left_at": self.left_at,
            "level": self.level,
            "is_off": self.is_off,
            "kind": self.kind,
            "in_wake": self.in_wake,
            "set_time": _dt_to_iso(self.set_time),
            "glide_baseline": self.glide_baseline,
            "end_time": _dt_to_iso(self.end_time),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> OverrideRecord:
        dt = _iso_to_dt(d["set_time"])
        assert dt is not None
        return cls(
            level=int(d["level"]),
            is_off=bool(d["is_off"]),
            kind=str(d["kind"]),
            set_time=dt,
            glide_baseline=float(d.get("glide_baseline", 1.0)),
            end_time=_iso_to_dt(d.get("end_time")),
            left_at=None if d.get("left_at") is None else int(d["left_at"]),
            in_wake=bool(d.get("in_wake", False)),
        )


@dataclass
class ColourHold:
    kelvin: int
    set_time: datetime
    end_time: datetime


@dataclass
class LastLevelCommand:
    """Section 5 row 2: Last level command per light."""

    start_level: float
    target: int
    sent_time: datetime
    fade_end: datetime
    transition_type: str
    fade_plan_start_level: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "start_level": self.start_level,
            "target": self.target,
            "sent_time": _dt_to_iso(self.sent_time),
            "fade_end": _dt_to_iso(self.fade_end),
            "transition_type": self.transition_type,
            "fade_plan_start_level": self.fade_plan_start_level,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> LastLevelCommand:
        st = _iso_to_dt(d["sent_time"])
        fe = _iso_to_dt(d["fade_end"])
        assert st is not None and fe is not None
        fade_start = d.get("fade_plan_start_level")
        return cls(
            start_level=_finite_number(d["start_level"]),
            target=int(d["target"]),
            sent_time=st,
            fade_end=fe,
            transition_type=str(d["transition_type"]),
            fade_plan_start_level=_finite_number(fade_start) if fade_start is not None else None,
        )


@dataclass
class LastColourCommand:
    """Section 5 row 3: Last colour command per colour lamp."""

    kelvin: int
    sent_time: datetime

    def to_dict(self) -> dict[str, Any]:
        return {
            "kelvin": self.kelvin,
            "sent_time": _dt_to_iso(self.sent_time),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> LastColourCommand:
        st = _iso_to_dt(d["sent_time"])
        assert st is not None
        return cls(kelvin=int(d["kelvin"]), sent_time=st)


@dataclass
class VacancySnapshot:
    """Section 5 row 5: Vacancy snapshot per room (life: vacancy fade + 120 s)."""

    time: datetime
    levels: dict[int, int]  # what each light was left at; 0 once it has reported off
    overrides: dict[int, OverrideRecord]
    curve_level: int
    seen_off: list[int] = field(default_factory=list)   # read off before the light could be judged (9.3)

    def to_dict(self) -> dict[str, Any]:
        return {
            "time": _dt_to_iso(self.time),
            "levels": {str(k): v for k, v in self.levels.items()},
            "overrides": {str(k): v.to_dict() for k, v in self.overrides.items()},
            "curve_level": self.curve_level,
            "seen_off": list(self.seen_off),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> VacancySnapshot:
        t = _iso_to_dt(d["time"])
        assert t is not None
        return cls(
            time=t,
            levels={int(k): int(v) for k, v in d["levels"].items()},
            overrides={
                int(k): OverrideRecord.from_dict(v)
                for k, v in d["overrides"].items()
            },
            curve_level=int(d["curve_level"]),
            seen_off=[int(v) for v in d.get("seen_off", [])],
        )


@dataclass
class RoomPersistedState:
    """Persisted per-room fields from Section 5 rows 4-9, 11."""

    occupancy: str = "vacant"  # vacant | clearing | people | robot | wake
    since: datetime | None = None
    last_people_time: datetime | None = None
    snapshot: VacancySnapshot | None = None
    walk_in_level: int | None = None
    robot_dark_latch: bool = False
    robot_gone_time: datetime | None = None
    arrival_end_time: datetime | None = None
    wake_early_end_start: datetime | None = None
    wake_early_end_level: int | None = None
    # Sensor-room wake session (spec 8.3 v8): local dates (ISO) and quiet start.
    wake_session_day: str | None = None
    wake_ended_day: str | None = None
    wake_quiet_since: datetime | None = None
    # A wake that follows the phone alarm can be withdrawn (spec 8.3): whether it drove the light, and the hand-off
    # holds its ramp start cleared, which come back with the withdrawal.
    wake_drove: bool = False
    wake_cleared_holds: dict[int, OverrideRecord] = field(default_factory=dict)
    clearing_delay: timedelta | None = None
    robot_present: bool = False
    robot_since: datetime | None = None
    fallback_since: datetime | None = None  # the room runs in fallback mode (4.4) since then; restart resumes it
    lux_samples: list[tuple[datetime, float, float]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "occupancy": self.occupancy,
            "since": _dt_to_iso(self.since),
            "last_people_time": _dt_to_iso(self.last_people_time),
            "snapshot": self.snapshot.to_dict() if self.snapshot is not None else None,
            "walk_in_level": self.walk_in_level,
            "robot_dark_latch": self.robot_dark_latch,
            "robot_gone_time": _dt_to_iso(self.robot_gone_time),
            "arrival_end_time": _dt_to_iso(self.arrival_end_time),
            "wake_early_end_start": _dt_to_iso(self.wake_early_end_start),
            "wake_early_end_level": self.wake_early_end_level,
            "wake_session_day": self.wake_session_day,
            "wake_ended_day": self.wake_ended_day,
            "wake_quiet_since": _dt_to_iso(self.wake_quiet_since),
            "wake_drove": self.wake_drove,
            "wake_cleared_holds": {str(lid): ov.to_dict() for lid, ov in self.wake_cleared_holds.items()},
            "clearing_delay": (
                self.clearing_delay.total_seconds() if self.clearing_delay is not None else None
            ),
            "robot_present": self.robot_present,
            "robot_since": _dt_to_iso(self.robot_since),
            "fallback_since": _dt_to_iso(self.fallback_since),
            "lux_samples": [(at.isoformat(), lux, level) for at, lux, level in self.lux_samples],
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RoomPersistedState:
        snap_raw = d.get("snapshot")
        occupancy = d.get("occupancy", "vacant")
        if occupancy == "uncertain":
            occupancy = "vacant"  # the state was removed by the night rewrite; start-up judges the room (4.3)
        if occupancy not in ("vacant", "clearing", "people", "robot", "wake"):
            raise ValueError("invalid room occupancy")
        return cls(
            occupancy=occupancy,
            since=_iso_to_dt(d.get("since")),
            last_people_time=_iso_to_dt(d.get("last_people_time")),
            snapshot=VacancySnapshot.from_dict(snap_raw) if snap_raw is not None else None,
            walk_in_level=(
                int(d["walk_in_level"]) if d.get("walk_in_level") is not None else None
            ),
            robot_dark_latch=bool(d.get("robot_dark_latch", False)),
            robot_gone_time=_iso_to_dt(d.get("robot_gone_time")),
            arrival_end_time=_iso_to_dt(d.get("arrival_end_time")),
            wake_early_end_start=_iso_to_dt(d.get("wake_early_end_start")),
            wake_early_end_level=(
                int(d["wake_early_end_level"])
                if d.get("wake_early_end_level") is not None
                else None
            ),
            wake_session_day=d.get("wake_session_day"),
            wake_ended_day=d.get("wake_ended_day"),
            wake_quiet_since=_iso_to_dt(d.get("wake_quiet_since")),
            wake_drove=bool(d.get("wake_drove", False)),
            wake_cleared_holds={
                int(lid): OverrideRecord.from_dict(ov) for lid, ov in (d.get("wake_cleared_holds") or {}).items()
            },
            clearing_delay=(
                timedelta(seconds=d["clearing_delay"]) if d.get("clearing_delay") is not None else None
            ),
            robot_present=bool(d.get("robot_present", d.get("occupancy") == "robot" and not d.get("robot_gone_time"))),
            robot_since=_iso_to_dt(d.get("robot_since")),
            fallback_since=_iso_to_dt(d.get("fallback_since")),
            lux_samples=[
                (datetime.fromisoformat(at), _finite_number(lux), _finite_number(level))
                for at, lux, level in d.get("lux_samples", [])
            ],
        )


@dataclass
class HousePersistedState:
    """Section 5 row 10: House Home/Away, debounce timers, presence latch."""

    home: bool = True
    away_since: datetime | None = None
    presence_latch: bool = False
    presence_latch_at: datetime | None = None
    phone_came_home_while_latched: bool = False
    forced_home_until: datetime | None = None  # /arrival forces household Home until then (OR9)
    # The actuator's Vacation Pattern switch (spec 7.8). Not saved: the actuator reports it in a `V` line after every
    # AUTH, and an actuator that sends none leaves it Off.
    vacation_pattern: bool = False
    # The phone alarm (spec 8.3): the last accepted alarm time, when that report was made, whether any report ever
    # came, and the alarm that already fired (its local date says which day). All aware.
    alarm_at: datetime | None = None
    alarm_reported_at: datetime | None = None
    alarm_ever_reported: bool = False
    alarm_fired_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "home": self.home,
            "away_since": _dt_to_iso(self.away_since),
            "presence_latch": self.presence_latch,
            "presence_latch_at": _dt_to_iso(self.presence_latch_at),
            "phone_came_home_while_latched": self.phone_came_home_while_latched,
            "forced_home_until": _dt_to_iso(self.forced_home_until),
            "alarm_at": _dt_to_iso(self.alarm_at),
            "alarm_reported_at": _dt_to_iso(self.alarm_reported_at),
            "alarm_ever_reported": self.alarm_ever_reported,
            "alarm_fired_at": _dt_to_iso(self.alarm_fired_at),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> HousePersistedState:
        return cls(
            home=bool(d.get("home", True)),
            away_since=_iso_to_dt(d.get("away_since")),
            presence_latch=bool(d.get("presence_latch", False)),
            presence_latch_at=_iso_to_dt(d.get("presence_latch_at")),
            phone_came_home_while_latched=bool(
                d.get("phone_came_home_while_latched", False)
            ),
            forced_home_until=_iso_to_dt(d.get("forced_home_until")),
            alarm_at=_iso_to_dt(d.get("alarm_at")),
            alarm_reported_at=_iso_to_dt(d.get("alarm_reported_at")),
            alarm_ever_reported=bool(d.get("alarm_ever_reported", False)),
            alarm_fired_at=_iso_to_dt(d.get("alarm_fired_at")),
        )


@dataclass
class CurtainPersistedState:
    """Per curtain (spec 7.6, OR19): the last target DLS really sent, when, any hand hold and its end boundary,
    and the glare hysteresis state."""

    last_sent: int | None = None
    last_sent_time: datetime | None = None
    hold_end: datetime | None = None
    glare: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "last_sent": self.last_sent,
            "last_sent_time": _dt_to_iso(self.last_sent_time),
            "hold_end": _dt_to_iso(self.hold_end),
            "glare": self.glare,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> CurtainPersistedState:
        if not isinstance(d, dict):
            raise ValueError("curtain state must be a mapping")
        last = d.get("last_sent")
        if last is not None and (type(last) is not int or not 0 <= last <= 100):
            raise ValueError("invalid curtain level")
        return cls(
            last_sent=last,
            last_sent_time=_iso_to_dt(d.get("last_sent_time")),
            hold_end=_iso_to_dt(d.get("hold_end")),
            glare=bool(d.get("glare", False)),
        )


@dataclass
class PersistedState:
    """Complete persisted state matching Section 5."""

    overrides: dict[int, OverrideRecord] = field(default_factory=dict)
    last_level_cmds: dict[int, LastLevelCommand] = field(default_factory=dict)
    last_colour_cmds: dict[int, LastColourCommand] = field(default_factory=dict)
    rooms: dict[str, RoomPersistedState] = field(default_factory=dict)
    house: HousePersistedState = field(default_factory=HousePersistedState)
    colour_holds: dict[int, ColourHold] = field(default_factory=dict)
    curtains: dict[str, CurtainPersistedState] = field(default_factory=dict)
    # Per light: local date (ISO) of the running wake when DLS last heard the light on (spec 4.3).
    last_on_wake_day: dict[int, str] = field(default_factory=dict)
    # Lights whose end-fade raise ended while they were unread: they fall back into line when read (spec 9.3).
    lapsed_raises: set[int] = field(default_factory=set)

    def to_dict(self) -> dict[str, Any]:
        return {
            "overrides": {str(k): v.to_dict() for k, v in self.overrides.items()},
            "last_level_cmds": {
                str(k): v.to_dict() for k, v in self.last_level_cmds.items()
            },
            "last_colour_cmds": {
                str(k): v.to_dict() for k, v in self.last_colour_cmds.items()
            },
            "rooms": {k: v.to_dict() for k, v in self.rooms.items()},
            "house": self.house.to_dict(),
            "colour_holds": {
                str(lid): [hold.kelvin, hold.set_time.isoformat(), hold.end_time.isoformat()]
                for lid, hold in self.colour_holds.items()
            },
            "curtains": {name: curtain.to_dict() for name, curtain in self.curtains.items()},
            "last_on_wake_day": {str(k): v for k, v in self.last_on_wake_day.items()},
            "lapsed_raises": sorted(self.lapsed_raises),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> PersistedState:
        if not isinstance(d, dict):
            raise ValueError("state must be a mapping")
        for key in (
            "overrides", "last_level_cmds", "last_colour_cmds", "rooms", "house", "colour_holds", "curtains",
            "last_on_wake_day",
        ):
            if key in d and not isinstance(d[key], dict):
                raise ValueError(f"state {key} must be a mapping")
        if not isinstance(d.get("lapsed_raises", []), list):
            raise ValueError("state lapsed_raises must be a list")
        return cls(
            overrides={
                int(k): OverrideRecord.from_dict(v)
                for k, v in (d.get("overrides") or {}).items()
            },
            last_level_cmds={
                int(k): LastLevelCommand.from_dict(v)
                for k, v in (d.get("last_level_cmds") or {}).items()
            },
            last_colour_cmds={
                int(k): LastColourCommand.from_dict(v)
                for k, v in (d.get("last_colour_cmds") or {}).items()
            },
            rooms={
                str(k): RoomPersistedState.from_dict(v)
                for k, v in (d.get("rooms") or {}).items()
            },
            house=HousePersistedState.from_dict(d.get("house") or {}),
            colour_holds={
                int(lid): ColourHold(int(kelvin), datetime.fromisoformat(start), datetime.fromisoformat(end))
                for lid, (kelvin, start, end) in (d.get("colour_holds") or {}).items()
            },
            curtains={
                str(name): CurtainPersistedState.from_dict(v) for name, v in (d.get("curtains") or {}).items()
            },
            last_on_wake_day={
                int(k): str(v) for k, v in (d.get("last_on_wake_day") or {}).items()
            },
            lapsed_raises={int(lid) for lid in d.get("lapsed_raises", [])},
        )

    def prune_unowned(self, owned_rooms: set[str], owned_lights: set[int]) -> None:
        """Section 5: brain drops state for any room/light it does not own in config."""
        self.rooms = {k: v for k, v in self.rooms.items() if k in owned_rooms}
        self.overrides = {k: v for k, v in self.overrides.items() if k in owned_lights}
        self.last_level_cmds = {
            k: v for k, v in self.last_level_cmds.items() if k in owned_lights
        }
        self.last_colour_cmds = {
            k: v for k, v in self.last_colour_cmds.items() if k in owned_lights
        }
        self.colour_holds = {k: v for k, v in self.colour_holds.items() if k in owned_lights}
        self.last_on_wake_day = {k: v for k, v in self.last_on_wake_day.items() if k in owned_lights}
        self.lapsed_raises &= owned_lights


@dataclass
class LightReport:
    """Section 5 volatile row: Latest report per light."""

    light_id: int
    level: int | None
    target: int | None  # None for Lutron ('-'), int for LIFX
    kelvin: int | None
    ramp_left_ms: int | None
    is_lifx: bool
    reported_at: datetime


@dataclass
class PendingConfirm:
    """Section 7 confirm tracking per light."""

    seq: int
    target: int
    is_cct: bool
    kelvin: int | None
    sent_time: datetime
    fade_ms: int
    transition_type: str
    retries: int = 0
    last_off_retry: datetime | None = None
    priority: bool = False
    confirmed: bool = False


@dataclass
class PendingLifxReport:
    """Section 9.2 pending second report for LIFX hand detection."""

    target: int
    first_seen: datetime
    previous_target: int | None = None
    from_gap: bool = False


@dataclass
class VolatileState:
    """All non-persisted state from Section 5."""

    latest_reports: dict[int, LightReport] = field(default_factory=dict)
    # Lights whose last judged read was 0 (cleared by any read above 0; never set by a queued/unjudged 0).
    judged_off: set[int] = field(default_factory=set)
    boot_id: str | None = None
    event_number: int = 0
    cmd_seq: int = 0
    pending_confirms: dict[int, PendingConfirm] = field(default_factory=dict)
    pending_colour_confirms: dict[int, PendingConfirm] = field(default_factory=dict)
    latest_commands: dict[tuple[int, bool], PendingConfirm] = field(default_factory=dict)
    off_retries: dict[int, tuple[datetime, str]] = field(default_factory=dict)
    kelvin_ranges: dict[int, tuple[int, int]] = field(default_factory=dict)
    pending_reconcile: set[int] = field(default_factory=set)
    unadopted_lights: set[int] = field(default_factory=set)
    # Lights not yet read in a room a restart judged vacant, with that vacancy's start (night spec 4.3).
    restart_vacant: dict[int, tuple[datetime | None]] = field(default_factory=dict)
    # Sensor rooms that keep hand-off holds with no lit period to release, and since when the sensors have said
    # nobody (None while they have not): a start, return from fallback or arrival timeout that kept holds (spec 4.3),
    # or a switch-off in a vacant room that could not say it was empty. Not saved: a start derives it again from the
    # holds and the live sensors.
    kept_holds: dict[str, datetime | None] = field(default_factory=dict)
    # Wired by Brain to OccupancyManager.cannot_say_empty: presence held by the sensors, or the room not started.
    # Unset, feedback keeps the switch-off.
    cannot_say_empty: Callable[[str], bool] | None = None
    returned_lights: set[int] = field(default_factory=set)   # offline lights that just reported a level (7.5)
    startup_off_lights: set[int] = field(default_factory=set)
    not_responding: set[int] = field(default_factory=set)
    unread_since: dict[int, datetime] = field(default_factory=dict)  # link up and a snapshot received
    not_readable: set[int] = field(default_factory=set)  # unread for the limit: alerted (spec 9.3)
    refused_lights: dict[int, str] = field(default_factory=dict)
    drift_ticks: dict[int, datetime] = field(default_factory=dict)
    colour_drift_ticks: dict[int, datetime] = field(default_factory=dict)
    pending_re_on: dict[int, datetime] = field(default_factory=dict)
    scene_windows: dict[str, tuple[str, datetime]] = field(default_factory=dict)
    pending_lifx_second: dict[int, PendingLifxReport] = field(default_factory=dict)
    automation_enabled: bool = False
    rooms_awaiting_sensor_reread: set[str] = field(default_factory=set)
    # Sensor rooms not started because the result depends on a light not read yet (spec 9.3): since when. Not saved.
    rooms_awaiting_lights: dict[str, datetime] = field(default_factory=dict)
    # Waits above that a gap interrupted: the 2 minute limit counts from here instead. Not saved.
    unread_limit_from: dict[str, datetime] = field(default_factory=dict)
    # Lights unread when their held room started on (the wait ran out): their first read is judged then, as a read
    # inside the wait is (spec 9.3), until the room empties or starts a new lit period. Not saved.
    held_unread: set[int] = field(default_factory=set)
    scenes_in_wait: dict[str, datetime] = field(default_factory=dict)  # a scene pressed while the room waited
    lit_in_wait: set[int] = field(default_factory=set)  # lit by a hand or a scene while their room waited
    dimmed_in_wait: set[int] = field(default_factory=set)  # dimmed off our fade's way while their room waited


def save_state(path: str | Path, state: PersistedState) -> None:
    """Atomic JSON write (temp file + replace) as required by Section 5."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(state.to_dict(), indent=2, sort_keys=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".dls-state-", suffix=".tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, p)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_state(path: str | Path) -> PersistedState:
    """Load persisted state from JSON file (returns empty state if missing)."""
    p = Path(path)
    try:
        with p.open("r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except FileNotFoundError:
        return PersistedState()
    return PersistedState.from_dict(raw)
