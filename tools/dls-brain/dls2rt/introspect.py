"""Read core internals for diagnostic output without mutating them."""

from statistics import mean

from datetime import timedelta

from dls.brain import RADIATION_TO_LUX, OutdoorEstimateEvent, SensorEvent, SensorLinkEvent, SensorLostEvent, SensorUnknownEvent
from dls.daylight import own_light_lux
from dls.model import desired

from .shadowlog import logfmt

# Diagnostic only (tuning evidence): a presence rise with no PIR within this window is logged as radar_without_pir.
RADAR_WITHOUT_PIR_WINDOW = timedelta(seconds=5)


class BrainLog:
    def __init__(self, config, emit):
        self.config, self.emit = config, emit
        self.lights = config.lights_by_id
        self.occupancy = {}
        self.sensor_values = {}
        self.pir_at = {}
        self.minute = None

    def _name(self, light_id):
        """Logs name a light by its Control4 name; the id stays on the wire (spec 7.10)."""
        return self.config.light_name(light_id)

    def sensor(self, event, at):
        if isinstance(event, OutdoorEstimateEvent):
            self.emit("daylight", at, logfmt(
                source="open-meteo", measured_at=event.measured_at.isoformat(),
                shortwave_radiation=event.shortwave_radiation, direct_radiation=event.direct_radiation,
                diffuse_radiation=event.diffuse_radiation,
                direct_normal_irradiance=event.direct_normal_irradiance,
                outdoor_lux=round(event.shortwave_radiation * RADIATION_TO_LUX, 1),
                thresholds=int(self.config.outdoor_estimate is not None),
            ))
        elif isinstance(event, SensorLostEvent):
            self.sensor_values.pop(event.sensor_id, None)
            self.pir_at.pop(event.sensor_id, None)
            self.emit("sensor", at, logfmt(sensor=event.sensor_id, input="lost", value=1))
        elif isinstance(event, SensorLinkEvent):
            self.sensor_values.pop(event.sensor_id, None)
            self.pir_at.pop(event.sensor_id, None)
            entities = "pending" if event.entities is None else ",".join(sorted(event.entities)) or "none"
            self.emit("sensor", at, logfmt(sensor=event.sensor_id, input="link", value=int(event.up), entities=entities))
        elif isinstance(event, SensorUnknownEvent):
            readings = self.sensor_values.setdefault(event.sensor_id, {})
            for name in event.fields:
                readings.pop(name, None)
                self.emit("sensor", at, logfmt(sensor=event.sensor_id, input="missing_state", value=name))
        elif isinstance(event, SensorEvent):
            sid = event.sensor_id
            readings = self.sensor_values.setdefault(sid, {})
            for field, name in (("occupancy", "presence"), ("pir", "pir"), ("lux", "lux")):
                value = getattr(event, field)
                if value is None:
                    continue
                self.emit("sensor", at, logfmt(sensor=sid, input=name, value=int(value) if isinstance(value, bool) else value))
                if field == "pir" and value:
                    self.pir_at[sid] = at
                if field == "occupancy" and value and not readings.get(field):
                    pir_at = self.pir_at.get(sid)
                    if not readings.get("pir") and (
                        pir_at is None or at - pir_at > RADAR_WITHOUT_PIR_WINDOW
                    ):
                        self.emit("sensor", at, logfmt(sensor=sid, input="radar_without_pir", value=name))
                readings[field] = value

    def step(self, brain, now, *, sampled=True):
        commands, writers = list(brain.shadow_log), list(brain.writer_log)
        brain.shadow_log.clear()
        brain.writer_log.clear()
        # v3: published occupancy records (core edges, state and hold-reason changes) go to Loki, then drain
        occupancy = getattr(brain, "occupancy_events", None)
        if occupancy:
            for event in list(occupancy):
                self.emit("occupancy", event.time, logfmt(
                    room=event.room_id, state=event.state, reason=event.reason, edge=event.edge,
                ))
            occupancy.clear()
        arrivals = getattr(brain, "arrival_outcomes", None)
        arrivals_batch = list(arrivals) if arrivals else []
        if arrivals:
            arrivals.clear()
        for outcome in arrivals_batch:
            self.emit("occupancy", outcome.time, logfmt(
                room="house", event="arrival", outcome=outcome.outcome, why=outcome.why,
                reason=outcome.reason or "none", only_when_away=int(outcome.only_when_away),
            ))
        curtains = getattr(brain, "curtains", None)
        if curtains is not None:
            for at, fields in curtains.log:
                self.emit("curtain", at, logfmt(**fields))
            curtains.log.clear()
        if not (commands or writers or sampled):
            return arrivals_batch
        for command in commands:
            rid = self.lights[command.light_id].room_id
            report = brain.volatile.latest_reports.get(command.light_id)
            self.emit("would", command.time, logfmt(
                # A would-be wire command: it keeps the wire id beside the light's name (spec 7.10).
                light=command.light_id, name=self._name(command.light_id), kind=command.kind, value=command.value, fade_ms=command.fade_ms,
                p=int(command.priority), transition=command.transition, room=rid,
                occupancy=brain.state.rooms[rid].occupancy, actual=report.level if report else None,
            ))
        for writer in writers:
            fields = dict(light=self._name(writer.light_id), level=writer.level, src=writer.src)
            if writer.level_change is not None:
                fields["from"], fields["to"] = writer.level_change
            if writer.would is not None:
                fields["would"] = writer.would
            self.emit("writer", writer.time, logfmt(**fields))
        if not sampled:
            return arrivals_batch
        minute = int(now.timestamp()) // 60
        periodic = minute != self.minute
        self.minute = minute
        if periodic and curtains is not None:
            for fields in curtains.readings():
                self.emit("curtain", now, logfmt(**fields))
        for rid, state in brain.state.rooms.items():
            changed = self.occupancy.get(rid) != state.occupancy
            if periodic or changed:
                self._decision(brain, now, rid, state, periodic)
                self.occupancy[rid] = state.occupancy
        return arrivals_batch

    def _decision(self, brain, now, rid, state, periodic):
        room = self.config.rooms[rid]
        readings = brain.volatile.latest_reports
        daylight = brain.daylight.rooms[rid]
        # factor() prunes samples and sets last_factor. Read the value computed
        # by the core during step so diagnostics cannot change its decisions.
        factor, estimate, _ = daylight.last_factor or (1.0, None, False)
        if not brain.daylight.in_daylight_window(now):
            factor, estimate = 1.0, None
        levels = [readings[lt.id].level for lt in room.lights
                  if lt.id in readings and readings[lt.id].level is not None]
        wake_start = brain.occupancy.wake_window(room, now)[1] if state.occupancy == "wake" else None
        targets = [desired(
            lt, now, self.config, state.occupancy, daylight_factor=factor,
            is_light_on=bool(readings.get(lt.id) and readings[lt.id].level),
            walk_in_level=state.walk_in_level, robot_dark_latch=state.robot_dark_latch,
            effectively_home=brain.occupancy.effectively_home(),
            wake_start=wake_start,
        ).level for lt in room.lights]
        self.emit("decision", now, logfmt(
            room=rid, occupancy=state.occupancy, since=state.since.isoformat() if state.since else None,
            target=round(mean(targets), 2) if targets else None,
            actual=round(mean(levels), 2) if levels else None,
        ))
        if periodic and room.daylight and self.config.profiles[room.profile].daylight:
            lux = brain.occupancy.room_lux(room)
            own = own_light_lux(room.daylight.own_light, daylight.samples[-1][2]) if daylight.samples else None
            self.emit("daylight", now, logfmt(room=rid, factor=factor, lux=lux, own_light=own, estimate=estimate))
