"""Injected clocks and public inputs for the v4.2 night judge."""

from __future__ import annotations

import copy
import csv
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from dls.brain import (
    AckEvent, ArrivalTriggerEvent, AutomationEvent, Brain, LightReportEvent,
    PhoneEvent, RangeEvent, RobotEvent, SceneEvent, SnapEvent,
)
from dls.config import LightConfig, load_config_dict, parse_duration
from dls.curve import LocationConfig
from dls2rt.adapter import SensorAdapter
from judge_actuator import FakeActuator

HERE = Path(__file__).resolve().parent
HOME_TZ = ZoneInfo("America/New_York")
LOCATION = LocationConfig(lat=40.0, lon=-75.0, tz_name="America/New_York")
NATIVE_CORE = find_spec("dls.presence_core") is not None
ROOM = "living_room"
SENSOR = "bar_epp"
PIR = "motion"
PRESENCE = "occupancy"
LIGHT = 101
LIGHT_NAME = "TV Lights"
LEVEL = 60
OFF_DELAY = 20
CLEAR = {PIR: False, PRESENCE: False}


def local_dt(year, month, day, hour=0, minute=0, second=0, *, fold=0):
    return datetime(year, month, day, hour, minute, second, tzinfo=HOME_TZ, fold=fold)


def clock(hour, minute=0, second=0):
    return local_dt(2026, 12, 3, hour, minute, second)


@dataclass(frozen=True)
class ReplayRow:
    ts: datetime
    sensor: str
    entity: str
    value: bool | None

    @property
    def epoch(self):
        return self.ts.timestamp()


def replay(start, end, sensor=SENSOR):
    """Return synthetic carry-in state and changes, preserving the CSV order at ties."""
    path = HERE / "fixtures" / "synthetic-presence-replay.csv.fixture"
    alias = {SENSOR: "bar", "bedroom_epp": "bedroom"}[sensor]
    carried, span = {}, []
    with path.open(encoding="utf-8", newline="") as stream:
        for raw in csv.DictReader(stream):
            if raw["sensor"] not in (alias, sensor):
                continue
            ts = datetime.fromisoformat(raw["ts"])
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=HOME_TZ)
            value = {"True": True, "False": False, "": None}[raw["value"]]
            entity = raw["entity"]
            if ts < start:
                carried[entity] = value
            elif ts <= end:
                span.append(ReplayRow(ts, sensor, entity, value))
    return carried, sorted(span, key=lambda row: row.epoch)


def replay_edges(initial, rows):
    """Derive the oracle from declared sensor changes and an initially dark room."""
    readings = dict(initial)
    lit = False
    edges = []
    for row in rows:
        if row.entity not in (PIR, PRESENCE):
            continue
        prior = readings.get(row.entity)
        readings[row.entity] = row.value
        if lit and readings.get(PIR) is False and readings.get(PRESENCE) is False:
            edges.append((row.epoch, "release"))
            lit = False
        elif not lit and row.entity == PIR and prior is False and row.value is True:
            edges.append((row.epoch, "on"))
            lit = True
    return edges


def sensor(sensor_id=SENSOR, sensor_class="xy", pir=PIR, presence=PRESENCE):
    spec = {"host": f"{sensor_id}.test", "class": sensor_class, "presence": presence}
    if pir is not None:
        spec["pir"] = pir
    return spec


def light(lid=LIGHT, name=LIGHT_NAME, **settings):
    return {"id": lid, "name": name, **settings}


def light_id(entry):
    return entry["id"] if isinstance(entry, dict) else entry


def fixture_document(document):
    """Use the pre-v4.4 light schema only when running behavior on that checkout."""
    if "name" in LightConfig.__dataclass_fields__:
        return document
    old = copy.deepcopy(document)
    if isinstance(old.get("rooms"), dict):
        for room in old["rooms"].values():
            if isinstance(room, dict):
                for entry in room.get("lights", []):
                    if isinstance(entry, dict):
                        entry.pop("name", None)
    return old


def load_fixture(document, *, location=LOCATION):
    doc = copy.deepcopy(fixture_document(document))
    # Legacy v4.4 judge fixtures specify off delays; the config loader refuses > 0, so apply them after load.
    delays: dict[str, dict[str, timedelta]] = {}
    if isinstance(doc.get("profiles"), dict):
        for name, prof in doc["profiles"].items():
            if isinstance(prof, dict):
                saved = {}
                for key in ("off_delay", "off_delay_held", "off_delay_night"):
                    if key in prof:
                        saved[key] = parse_duration(prof.pop(key))
                if saved:
                    delays[name] = saved
    cfg = load_config_dict(doc, location=location)
    for name, saved in delays.items():
        if name in cfg.profiles:
            cfg.profiles[name] = replace(cfg.profiles[name], **saved)
    return cfg


def house(*, room=ROOM, sensors=None, hours=None, wake=False, lifx=False):
    sensors = sensors if sensors is not None else {SENSOR: sensor()}
    profile = {
        "hand": "full", "curve": [["00:00", LEVEL], ["12:00", LEVEL]],
        "off_delay": f"{OFF_DELAY}s", "off_delay_night": "30s",
        "start_fade": "4s", "end_fade": "4s",
    }
    if lifx:
        profile["cct"] = [["00:00", 2700], ["12:00", 2700]]
    settings = {"source": "sensor", "profile": "judge", "sensors": list(sensors), "lights": [light()]}
    if hours is not None:
        settings["hours"] = hours
    if wake:
        settings["wake"] = {
            "days": ["mon", "tue", "wed", "thu", "fri"],
            "ramp": "30m", "level": 15, "hold_until": "07:45",
        }
    return {
        "wake": {"workday": "06:45", "weekend": "08:00"},
        "profiles": {"judge": profile}, "sensors": sensors, "rooms": {room: settings},
    }


def declared(spec):
    return {spec[key] for key in ("pir", "presence") if key in spec}


def physical_actuator(document):
    """Instantiate every fixture light without consulting production ownership."""
    rooms = document["rooms"]
    profiles = document["profiles"]
    return FakeActuator(SimpleNamespace(
        lights_by_id={
            light_id(entry): SimpleNamespace(room_id=rid, enabled=True)
            for rid, room in rooms.items() for entry in room["lights"]
        },
        rooms={rid: SimpleNamespace(profile=room["profile"]) for rid, room in rooms.items()},
        profiles={pid: SimpleNamespace(cct=profile.get("cct")) for pid, profile in profiles.items()},
    ))


@dataclass(frozen=True)
class PublishedEdge:
    t: float
    kind: str
    reason: str


class Rig:
    def __init__(self, start, document, target):
        self.t = start.timestamp()
        self.document = document
        self.target = target

    @property
    def now(self):
        # UTC arithmetic preserves elapsed time across the folded local hour.
        return datetime.fromtimestamp(self.t, tz=timezone.utc)

    def advance(self, seconds, *, step=1):
        self.at(self.t + seconds, step=step)

    def at(self, when, *, step=30):
        end = when.timestamp() if isinstance(when, datetime) else when
        assert end >= self.t, (self.now, when)
        while self.t < end:
            self.t = min(self.t + step, end)
            self.tick()

    def replay(self, rows):
        for row in rows:
            self.at(row.ts)
            self.binary(row.sensor, row.entity, row.value)


class CoreRig(Rig):
    def __init__(self, start, document, states, levels):
        from dls.presence_core import PresenceCore, RoomSpec, SensorSpec

        super().__init__(start, document, "core")
        sensors = [
            SensorSpec(sid, spec["class"], spec.get("pir"), spec["presence"])
            for sid, spec in document["sensors"].items()
        ]
        rooms = [RoomSpec(rid, tuple(room["sensors"])) for rid, room in document["rooms"].items()]
        self.core = PresenceCore(rooms, sensors)
        self.history = {rid: [] for rid in document["rooms"]}
        for sid, values in states.items():
            self.connect(sid, values)
        rooms_lit = {
            rid: any(levels.get(light_id(entry), 0) > 0 for entry in room["lights"])
            for rid, room in document["rooms"].items()
        }
        self.record(self.core.start(rooms_lit, self.t))

    def record(self, edges):
        for edge in edges:
            self.history[edge.room].append(PublishedEdge(edge.t, edge.kind, edge.reason))

    def tick(self):
        self.record(self.core.tick(self.t))

    def binary(self, sid, entity, value):
        self.record(self.core.on_binary(sid, entity, value, self.t))

    def down(self, sid):
        self.record(self.core.on_link(sid, False, None, self.t))

    def connect(self, sid, values, *, entities=True):
        spec = self.document["sensors"][sid]
        inventory = declared(spec) if entities is True else entities
        self.record(self.core.on_link(sid, True, inventory, self.t))
        for entity, value in values.items():
            self.binary(sid, entity, value)

    def edges(self, room=ROOM):
        return self.history[room]

    def people(self, room=ROOM):
        return self.core.verdict(room).occupied

    def reason(self, room=ROOM):
        return self.core.verdict(room).reason

    def mode(self, room=ROOM):
        return self.core.verdict(room).mode

    def alerts(self):
        return set(self.core.alerts)


def baseline_document(document):
    """Translate only input schema on the pre-core checkout."""
    old = copy.deepcopy(document)
    for spec in old["sensors"].values():
        spec.pop("class", None)
    old.pop("outdoor_estimate", None)
    for room in old["rooms"].values():
        for section in ("daylight", "robot"):
            if section in room:
                room[section]["lux"] = room["sensors"][0]
    return old


class Dls2Rig(Rig):
    def __init__(self, start, document, states, levels, state_path, *, home=True, target="dls2"):
        super().__init__(start, document, target)
        raw = document if NATIVE_CORE else baseline_document(document)
        self.config = load_fixture(raw)
        assert set(self.config.rooms) == set(document["rooms"]), self.config.alerts
        self.state_path = state_path
        self.actuator = physical_actuator(document)
        self.submitted = []
        self.events = []
        self.decisions = {}
        self.alert_changes = []
        self.logger = None
        if not NATIVE_CORE:
            from dls2rt.introspect import BrainLog

            self.logger = BrainLog(self.config, self.record_diagnostic)
        for lid, level in levels.items():
            self.actuator.set_level(lid, level)
        self.brain = Brain(config=self.config, state_path=state_path)
        self.boot(states, home=home)

    def record_diagnostic(self, stream, at, message):
        # Existing DLS 2 Loki decision output, used only for the old checkout.
        if stream == "decision":
            fields = dict(field.split("=", 1) for field in message.split())
            self.decisions[fields["room"]] = fields["occupancy"]

    def boot(self, states, *, home):
        hosts = {sid: {"host": spec["host"]} for sid, spec in self.document["sensors"].items()}
        self.adapter = SensorAdapter(
            self.config, hosts, self.events.append,
            alert=lambda message, active: self.alert_changes.append((message, active)),
            monotonic=lambda: self.t,
        )
        self.events.extend([AutomationEvent(True), PhoneEvent("phone", home)])
        self.events.extend(RangeEvent(*line) for line in self.actuator.range_lines())
        self.events.append(SnapEvent(self.actuator.snapshot(self.now)))
        for sid, values in states.items():
            self.connect(sid, values, flush=False)
        self.tick()

    def tick(self):
        now = self.now
        self.actuator.run_until(now)
        self.actuator.tick(now)
        inputs = self.events.copy()
        self.events.clear()
        inputs.extend(AckEvent(seq, ok, reason) for _, seq, ok, reason in self.actuator.pop_acks(now))
        inputs.extend(LightReportEvent(rep) for rep in self.actuator.pop_reports(now))
        for command in self.brain.step(now, inputs):
            self.submitted.append(command)
            self.actuator.submit(command, now)
        self.actuator.run_until(now)
        if self.logger is not None:
            self.logger.step(self.brain, now)

    def host(self, sid):
        return self.document["sensors"][sid]["host"]

    def connect(self, sid, values, *, entities=True, flush=True):
        spec = self.document["sensors"][sid]
        host = self.host(sid)
        self.adapter.on_up(host)
        if entities is not None:
            self.adapter.on_entities(host, declared(spec) if entities is True else entities, {"level_lx"})
        for entity, value in values.items():
            self.adapter.on_state(host, entity, value, None)
        if flush:
            self.tick()

    def binary(self, sid, entity, value):
        self.adapter.on_state(self.host(sid), entity, value, None)
        self.tick()

    def down(self, sid):
        self.adapter.on_down(self.host(sid))
        self.tick()

    def lux(self, value, sid=SENSOR):
        self.adapter.on_state(self.host(sid), "level_lx", value, "lx")
        self.tick()

    def inject(self, *events):
        self.events.extend(events)
        self.tick()

    def weather(self, measured_at, radiation):
        if NATIVE_CORE:
            from dls.brain import OutdoorEstimateEvent

            self.inject(OutdoorEstimateEvent(measured_at, radiation, radiation / 2, radiation / 2, radiation))
        # The baseline has no weather input. Observe its command with that data absent.

    def restart(self, *, levels, states, at=None, save=True):
        if save:
            self.brain.save()
        if at is not None:
            assert at.timestamp() >= self.t
            self.t = at.timestamp()  # No ticks while DLS 2 is down.
        for lid, level in levels.items():
            self.actuator.set_level(lid, level)
        self.brain = Brain.from_state_file(self.config, self.state_path, restarted_at=self.now)
        self.boot(states, home=True)

    def physical_report(self, lid, level):
        light = self.actuator.lights[lid]
        light.unreadable = level is None
        if level is not None:
            self.actuator.set_level(lid, level)
        report = self.actuator.report_for(light, self.now)
        self.inject(LightReportEvent(report))

    def level(self, lid=LIGHT):
        return self.actuator.real_level(lid, self.now)

    def commands(self, since=float("-inf"), lid=LIGHT, *, delivered=False, kind="SET"):
        source = self.actuator.delivered if delivered else self.submitted
        return [
            cmd for cmd in source
            if cmd.light_id == lid and cmd.kind == kind and cmd.time.timestamp() >= since
        ]

    def edges(self, room=ROOM):
        events = getattr(self.brain, "occupancy_events", ())
        return [
            PublishedEdge(ev.time.timestamp(), ev.edge, ev.reason)
            for ev in events if ev.room_id == room and ev.edge is not None
        ]

    def people(self, room=ROOM):
        if self.logger is not None:
            return self.decisions.get(room) == "people"
        latest = next((ev for ev in reversed(self.brain.occupancy_events) if ev.room_id == room), None)
        return latest is not None and latest.state == "people"

    def reason(self, room=ROOM):
        events = getattr(self.brain, "occupancy_events", ())
        return next((ev.reason for ev in reversed(events) if ev.room_id == room), None)

    def alerts(self):
        return set(self.brain.alerts) | set(self.adapter.alerts)

    def scrape_metrics(self):
        if NATIVE_CORE:
            return self.adapter.metrics_text()
        return self.alerts()
