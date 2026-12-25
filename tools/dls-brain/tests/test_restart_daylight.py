from dataclasses import replace
from datetime import datetime, timedelta

from dls.brain import Brain, LightReportEvent, SensorEvent, SensorLostEvent, SnapEvent
from dls.curve import HOME_TZ
from dls.state import LastLevelCommand, LightReport, PersistedState, RoomPersistedState
from tests.conftest import sensor_baseline


def test_daylight_dropout_after_restart_warmup_allows_drift_down(house_config):
    now = datetime(2026, 6, 20, 12, 0, tzinfo=HOME_TZ)
    room = house_config.rooms["living_room"]
    sensor = room.sensors[0]
    other_sensor = "living_backup"
    # Keep room presence available when the primary lux source drops.
    backup = replace(house_config.sensors[sensor], id=other_sensor, host="<living_backup>")
    house_config = replace(
        house_config,
        sensors={**house_config.sensors, other_sensor: backup},
        rooms={**house_config.rooms, room.id: replace(room, sensors=[sensor, other_sensor])},
    )
    light_ids = [light.id for light in room.lights]
    sent = now - timedelta(minutes=1)
    state = PersistedState(
        rooms={room.id: RoomPersistedState(occupancy="people")},
        last_level_cmds={lid: LastLevelCommand(40, 40, sent, sent, "drift") for lid in light_ids},
    )
    brain = Brain(house_config, state=state, restarted_at=now)

    def report(lid, level, at):
        return LightReport(lid, level, None, None, None, False, at)

    commands = brain.step(now, [
        *sensor_baseline(sensor, occupied=True),
        *sensor_baseline(other_sensor, occupied=True),
        SnapEvent([report(lid, 40, now) for lid in light_ids]),
    ])
    assert not any(cmd.light_id in light_ids for cmd in commands)

    levels = dict.fromkeys(light_ids, 40)
    for seconds in (10, 20, 30):
        at = now + timedelta(seconds=seconds)
        commands = brain.step(at, [SensorEvent(sensor, lux=0)])
        reports = []
        for cmd in commands:
            if cmd.light_id in levels and cmd.kind == "SET":
                levels[cmd.light_id] = cmd.value
                reports.append(LightReportEvent(report(cmd.light_id, cmd.value, at)))
        if reports:
            brain.step(at, reports)

    commands = brain.step(now + timedelta(seconds=60), [SensorLostEvent(sensor)])
    assert any(
        cmd.kind == "SET" and cmd.transition == "drift"
        and cmd.light_id in levels and 0 < cmd.value < levels[cmd.light_id]
        for cmd in commands
    )
