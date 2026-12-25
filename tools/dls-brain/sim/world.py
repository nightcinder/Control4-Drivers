"""Simulation world: fake clock, astral sun times, scripted events, restart injection (spec 14)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import yaml

from dls.brain import (
    ArrivalTriggerEvent,
    AutomationEvent,
    Brain,
    BrainEvent,
    LightReportEvent,
    PhoneEvent,
    RobotEvent,
    SceneEvent,
    SensorEvent,
    SensorLinkEvent,
    SnapEvent,
)
from dls.config import HouseConfig
from dls.curve import HOME_TZ, LocationConfig
from dls.sender import Command
from sim.actuator import FakeActuator

# Public placeholder location (western America/New_York, June sunset after 21:00).
PLACEHOLDER_LOCATION = LocationConfig(lat=42.0, lon=-85.0, tz_name="America/New_York")


@dataclass(frozen=True)
class CommandLogEntry:
    time: datetime
    room_id: str
    command: Command


@dataclass(frozen=True)
class MinuteLogEntry:
    time: datetime
    levels: dict[int, int]
    occupancies: dict[str, str]
    overrides: dict[int, int]
    effectively_home: bool


@dataclass(frozen=True)
class OccupancyTransitionLog:
    time: datetime
    room_id: str
    old_state: str
    new_state: str


@dataclass
class SimulationResult:
    scenario_name: str
    commands: list[CommandLogEntry] = field(default_factory=list)
    minutes: list[MinuteLogEntry] = field(default_factory=list)
    occupancy_transitions: list[OccupancyTransitionLog] = field(default_factory=list)
    external_light_moves: list[tuple[datetime, int, int]] = field(default_factory=list)
    restart_times: list[datetime] = field(default_factory=list)
    final_brain: Brain | None = None


def _parse_scenario_time(raw: str, base_date: date) -> datetime:
    s = str(raw).strip()
    if len(s) == 5 and ":" in s:
        hh, mm = map(int, s.split(":"))
        return datetime.combine(base_date, time(hh, mm), tzinfo=HOME_TZ)
    if len(s) == 8 and s.count(":") == 2 and " " not in s and "T" not in s:
        hh, mm, ss = map(int, s.split(":"))
        return datetime.combine(base_date, time(hh, mm, ss), tzinfo=HOME_TZ)
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=HOME_TZ)
    return dt


def load_scenario(path: str | Path) -> dict[str, Any]:
    with Path(path).open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def run_scenario(
    config: HouseConfig,
    scenario: dict[str, Any],
    restart_times: list[datetime] | None = None,
    state_path: str | Path | None = None,
    lux_interval_sec: int = 10,
) -> SimulationResult:
    """Run a scripted scenario second-by-second with optional brain restarts."""
    name = str(scenario.get("name", "unnamed"))
    base_date = date.fromisoformat(str(scenario["date"]))
    start_str = str(scenario.get("start", "00:00"))
    start_dt = _parse_scenario_time(start_str, base_date)
    duration_hours = float(scenario.get("duration_hours", 24.0))
    end_dt = start_dt + timedelta(hours=duration_hours)

    restart_set: dict[datetime, bool] = {}
    if restart_times:
        for rt in restart_times:
            r_local = rt.astimezone(HOME_TZ) if rt.tzinfo else rt.replace(tzinfo=HOME_TZ)
            restart_set[r_local] = True

    actuator = FakeActuator(config)
    brain = Brain(config=config, state_path=state_path)

    automation_enabled = True
    init_phone = bool(scenario.get("initial_phone_home", True))
    current_phones: dict[str, bool] = {"owner": init_phone}
    init_events: list[BrainEvent] = [PhoneEvent(phone_id="owner", home=init_phone)]

    def link_event(sid: str) -> SensorLinkEvent:
        """The adapter announces a connect, with the device's declared entities, before any state of it."""
        cfg = config.sensors.get(sid)
        fields = {"occupancy"} | ({"pir"} if cfg is not None and cfg.pir else set())
        return SensorLinkEvent(sid, True, frozenset(fields))

    current_sensors: dict[str, dict[str, Any]] = {}
    for sid, sinit in (scenario.get("initial_sensors") or {}).items():
        current_sensors[sid] = dict(sinit)
        init_events.append(link_event(sid))
        init_events.append(
            SensorEvent(
                sensor_id=sid,
                occupancy=sinit.get("occupancy"),
                pir=sinit.get("pir"),
                lux=sinit.get("lux"),
            )
        )

    # Index scripted events by exact second
    scripted: dict[datetime, list[dict[str, Any]]] = {}
    for ev in scenario.get("events") or []:
        at = _parse_scenario_time(str(ev["at"]), base_date)
        scripted.setdefault(at, []).append(ev)

    result = SimulationResult(
        scenario_name=name,
        restart_times=sorted(restart_set.keys()),
    )

    prev_occ = {rid: rs.occupancy for rid, rs in brain.state.rooms.items()}
    lights_by_id = config.lights_by_id
    pending_sensor_reread_at: datetime | None = None

    # Step 1 s at a time from start_dt up to end_dt
    now = start_dt
    while now <= end_dt:
        tick_events: list[BrainEvent] = []

        # Restart injection if scheduled at `now`
        if now in restart_set:
            if state_path is not None:
                brain.save()
                saved_path = state_path
            else:
                raise ValueError("state_path required when restart_times are injected")
            del brain
            brain = Brain.from_state_file(config, saved_path, restarted_at=now)
            # ESPHome reconnects and re-reads sensors 1 s after restart
            pending_sensor_reread_at = now + timedelta(seconds=1)

        # The authenticated actuator reports its Automation switch before SNAP.
        if now == start_dt or now in restart_set:
            tick_events.append(AutomationEvent(enabled=automation_enabled))
            tick_events.append(SnapEvent(actuator.snapshot(now)))
        if now == start_dt:
            tick_events.extend(init_events)

        if pending_sensor_reread_at is not None and now == pending_sensor_reread_at:
            pending_sensor_reread_at = None
            for pid, pval in current_phones.items():
                tick_events.append(PhoneEvent(phone_id=pid, home=pval))
            for sid, svals in current_sensors.items():
                tick_events.append(link_event(sid))
                tick_events.append(
                    SensorEvent(
                        sensor_id=sid,
                        occupancy=svals.get("occupancy"),
                        pir=svals.get("pir"),
                        lux=svals.get("lux"),
                    )
                )

        # Periodic lux readings for daylight sensors (mimics ESPHome periodic updates)
        if lux_interval_sec > 0 and int((now - start_dt).total_seconds()) % lux_interval_sec == 0:
            for sid, svals in current_sensors.items():
                if svals.get("lux") is not None:
                    tick_events.append(SensorEvent(sensor_id=sid, lux=float(svals["lux"])))

        # Scripted events at `now`
        for sev in scripted.get(now, []):
            etype = sev["type"]
            if etype == "sensor":
                sid = str(sev["sensor_id"])
                sdict = current_sensors.setdefault(sid, {})
                for k in ("occupancy", "pir", "lux"):
                    if k in sev:
                        sdict[k] = sev[k]
                tick_events.append(
                    SensorEvent(
                        sensor_id=sid,
                        occupancy=sev.get("occupancy"),
                        pir=sev.get("pir"),
                        lux=sev.get("lux"),
                    )
                )
            elif etype == "phone":
                pid = str(sev.get("phone_id", "owner"))
                pval = bool(sev["home"])
                current_phones[pid] = pval
                tick_events.append(PhoneEvent(phone_id=pid, home=pval))
            elif etype == "arrival_trigger":
                tick_events.append(
                    ArrivalTriggerEvent(
                        only_when_away=bool(sev.get("only_when_away", False)),
                        reason=str(sev.get("reason", "")),
                        request_id=str(sev.get("request_id", "")),
                    )
                )
            elif etype == "robot":
                tick_events.append(
                    RobotEvent(room_id=str(sev["room_id"]), active=bool(sev["active"]))
                )
            elif etype == "automation":
                enabled = bool(sev["enabled"])
                tick_events.append(AutomationEvent(enabled=enabled))
                if enabled and not automation_enabled:
                    tick_events.append(SnapEvent(actuator.snapshot(now)))
                automation_enabled = enabled
            elif etype == "human_light":
                lid = int(sev["light_id"])
                lvl = int(sev["level"])
                fade_ms = int(sev.get("fade_ms", 0))
                result.external_light_moves.append((now, lid, lvl))
                reps = actuator.human_set_level(lid, lvl, now, fade_ms=fade_ms)
                for r in reps:
                    tick_events.append(LightReportEvent(r))
            elif etype == "scene":
                room_key = str(sev["room_key"])
                scene_name = str(sev["scene_name"])
                tick_events.append(SceneEvent(room_key=room_key, scene_name=scene_name))
                for lid_raw, lvl_raw in (sev.get("lutron_moves") or {}).items():
                    lid_i, lvl_i = int(lid_raw), int(lvl_raw)
                    result.external_light_moves.append((now, lid_i, lvl_i))
                    reps = actuator.human_set_level(lid_i, lvl_i, now)
                    for r in reps:
                        tick_events.append(LightReportEvent(r))

        # Actuator tick reports (delayed & LIFX 1 s progress)
        for rep in actuator.tick(now):
            tick_events.append(LightReportEvent(rep))

        # Step brain and process cascaded immediate reports from actuator
        pending_cmds = brain.step(now, tick_events)
        while pending_cmds:
            immediate_reports: list[BrainEvent] = []
            for cmd in pending_cmds:
                lt_cfg = lights_by_id.get(cmd.light_id)
                rid = lt_cfg.room_id if lt_cfg else ""
                result.commands.append(CommandLogEntry(time=now, room_id=rid, command=cmd))
                for rep in actuator.apply_command(cmd, now):
                    immediate_reports.append(LightReportEvent(rep))
            if not immediate_reports:
                break
            pending_cmds = brain.step(now, immediate_reports)

        # Log occupancy transitions
        for rid, rs in brain.state.rooms.items():
            if rs.occupancy != prev_occ.get(rid):
                result.occupancy_transitions.append(
                    OccupancyTransitionLog(
                        time=now,
                        room_id=rid,
                        old_state=prev_occ.get(rid, "vacant"),
                        new_state=rs.occupancy,
                    )
                )
                prev_occ[rid] = rs.occupancy

        # Log levels once per minute
        if now.second == 0:
            levels = {
                lid: lt.current_level(now) for lid, lt in actuator.lights.items()
            }
            occs = {rid: rs.occupancy for rid, rs in brain.state.rooms.items()}
            ovs = {lid: ov.level for lid, ov in brain.state.overrides.items()}
            result.minutes.append(
                MinuteLogEntry(
                    time=now,
                    levels=levels,
                    occupancies=occs,
                    overrides=ovs,
                    effectively_home=brain.occupancy.effectively_home(),
                )
            )

        now += timedelta(seconds=1)

    result.final_brain = brain
    return result
