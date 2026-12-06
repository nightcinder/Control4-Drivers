"""v4.4 config, runtime, named diagnostics and Vacation Pattern at the wire."""

import asyncio
import csv
from datetime import date, timedelta
import re

import pytest
import yaml

from dls import brain as api
from dls.config import ConfigError, load_config, load_config_dict
from dls2rt.introspect import BrainLog
from dls2rt import runtime as rt
import judge_night_harness as H
from test_curtain_link import RuntimeScript
from test_curtains import CURTAIN, CURTAIN_ID, _config, _house


SHIPPED = H.HERE.parents[1] / "config" / "house.yaml"
REMOVED_OWNER = (
    "`owner` was removed (v4.4, OR25): go-live is whole house; "
    "set `shadow: false` and `DLS2_SHADOW_ONLY=0` instead"
)
LIVE_GUARD = "live mode (`shadow: false`) needs `DLS2_SHADOW_ONLY=0`; set it, or set `shadow: true`"
AWAY_LAMP = 480
OTHER_LAMP = 102


def assumed(lights, hours):
    return {"profile": "judge", "source": "assumed", "lights": lights, "hours": hours}


@pytest.mark.parametrize("scope", ["room", "profile", "root", "sensor"])
def test_j36_whole_house_switch_rejects_owner(scope):
    doc = H.house()
    container, name = {
        "room": (doc["rooms"][H.ROOM], H.ROOM),
        "profile": (doc["profiles"]["judge"], "judge"),
        "root": (doc, None),
        "sensor": (doc["sensors"][H.SENSOR], H.SENSOR),
    }[scope]
    container["owner"] = "brain"
    with pytest.raises(ConfigError) as exc:
        H.load_fixture(doc)
    assert REMOVED_OWNER in str(exc.value)
    if name is not None:
        assert name in str(exc.value)


def test_j36_whole_house_switch_needs_explicit_live_environment(tmp_path, monkeypatch, caplog):
    script = RuntimeScript(tmp_path, monkeypatch)
    monkeypatch.delenv("DLS2_SHADOW_ONLY")
    script.runtime.request_stop()
    try:
        asyncio.run(script.runtime.run())
    except rt.ShadowRequiredError as exc:
        assert LIVE_GUARD in str(exc)
    assert script.runtime.config is None
    alerts = script.runtime.alerts | {
        row["line"] for row in script.sink.records if row["labels"]["stream"] == "alert"
    }
    assert any(LIVE_GUARD in message for message in alerts), alerts
    logs = [row["line"] for row in script.sink.records if row["labels"]["stream"] != "alert"]
    assert LIVE_GUARD in caplog.text or any(LIVE_GUARD in row for row in logs), logs


@pytest.mark.parametrize("shadow", [False, True], ids=["live", "shadow"])
def test_j36_whole_house_switch_runs_every_enabled_room(tmp_path, monkeypatch, shadow):
    async def scenario():
        doc = _house()
        doc["shadow"] = shadow
        doc["rooms"] = {
            "side_room": assumed([H.light(102, "Side Light")], "13:00..18:00"),
            "guest_room": assumed([H.light(103, "Guest Light")], "13:00..18:00"),
            "closed_room": {**assumed([H.light(104, "Hall Light")], "13:00..18:00"), "enabled": False},
        }
        script = RuntimeScript(tmp_path, monkeypatch, config=_config(H.fixture_document(doc)))
        peer = script.peer()
        async with script.run():
            await script.until(api.SnapEvent)
            await script.fence(peer)
            set_ids = {int(line.split()[2]) for line in peer.lines if line.startswith("SET ")}
            cur_targets = [line.split()[2:] for line in peer.lines if line.startswith("CUR ")]
            if shadow:
                assert not set_ids and not cur_targets
                assert {"side_room", "guest_room"} == {
                    room for room in ("side_room", "guest_room", "closed_room")
                    if any(f"room={room}" in row["line"] for row in script.sink.records
                           if row["labels"]["stream"] == "would")
                }
                assert any(row.get("curtain") == CURTAIN and row.get("would") == "1"
                           for row in script.curtain_rows())
            else:
                assert set_ids == {102, 103}, f"live mode skipped enabled rooms: {peer.lines}"
                assert cur_targets == [[str(CURTAIN_ID), "OPEN"]]
                assert set(peer.levels) == {102, 103} and all(peer.levels.values())
            assert not script.runtime.alerts

    asyncio.run(scenario())


def test_j39_shipped_house_yaml_runs_one_live_step(tmp_path, monkeypatch):
    async def scenario():
        # Runtime must read the actual file. No house fixture or loader override is used here.
        script = RuntimeScript(tmp_path, monkeypatch, config_path=SHIPPED, initial_weather=False, at=H.clock(18))
        peer = script.peer()
        script.runtime.prepare()
        assert script.runtime.config is not None, script.runtime.alerts
        async with script.run():
            await script.until(api.SnapEvent)
            await script.fence(peer)
            assert not script.runtime.alerts, script.runtime.alerts
            assert {480, 478, 476} <= peer.watched_lights, "live runtime did not watch the committed room's lights"
            assert peer.watched_curtains == {493, 499}

    cfg = load_config(SHIPPED)
    assert not cfg.shadow and not cfg.alerts and not cfg.room_errors
    asyncio.run(scenario())


def yaml_keys(value):
    if isinstance(value, dict):
        for key, child in value.items():
            yield key
            yield from yaml_keys(child)
    elif isinstance(value, list):
        for child in value:
            yield from yaml_keys(child)


def test_j39_shipped_house_yaml_contains_go_live_values():
    raw = yaml.safe_load(SHIPPED.read_text(encoding="utf-8"))
    assert raw["shadow"] is False and "owner" not in set(yaml_keys(raw))
    lights = [light for room in raw["rooms"].values() for light in room["lights"]]
    assert all(isinstance(light, dict) and light.get("name") for light in lights), "shipped lights lack names"
    assert {light["id"]: light["name"] for light in lights} == {
        331: "TV Lights", 333: "Fireplace Lights", 335: "Dining Lights", 337: "Ceiling Lights",
        476: "Den Lamp", 478: "Lounge Lamp", 480: "Living Room Lamp",
        482: "Table Lamp", 568: "Laundry",
    }
    assert raw["rooms"]["living_room"]["hours"] == "sunset-60..23:30"
    assert raw["rooms"]["downstairs_lamps"]["away_lamp"] == {"light": 480, "level": 30, "until": "22:30"}
    assert raw["vacation_jitter"] == "15m"
    assert "outdoor_estimate" not in raw
    assert all(sensor["host"].startswith("<") and sensor["host"].endswith(">") for sensor in raw["sensors"].values())
    assert raw["profiles"]["bedroom"].get("daylight") is True
    assert raw["rooms"]["upstairs"]["daylight"] == raw["rooms"]["living_room"]["daylight"]
    curtain_schedule = {"open_at": "sunrise+5", "close_at": "sunset+10", "glare_threshold": 0.35, "glare_position": 25}
    assert raw["curtains"] == {
        "Den West": {"id": 493, "facing_deg": 90, **curtain_schedule},
        "Lounge": {"id": 499, "facing_deg": 270, **curtain_schedule},
    }


def _named_messages(messages, subject, lid):
    assert messages, f"missing {subject} diagnostics"
    assert all(subject in message for message in messages), messages
    assert all(not re.search(rf"\b{lid}\b", message) for message in messages), messages


@pytest.mark.parametrize("fault,text", [
    ("silent", "not responding"), ("refused", "refused"), ("writer", "unknown writer"),
])
def test_j40_names_in_light_alerts(rig_factory, caplog, fault, text):
    rig = rig_factory("dls2", H.clock(18))
    logs = []
    logger = BrainLog(rig.config, lambda stream, at, line: logs.append((stream, line)))
    if fault == "writer":
        rig.advance(31)
        rig.brain.writer_log.clear()  # Discard the boot snapshot before the physical write.
        rig.physical_report(H.LIGHT, 42)
        logger.step(rig.brain, rig.now)
    else:
        rig.actuator.ignore_commands(H.LIGHT, "SET", count=3)
        rig.binary(H.SENSOR, H.PIR, True)
        rig.binary(H.SENSOR, H.PRESENCE, True)
        rig.advance(1)
        sent = rig.actuator.ignored
        assert sent and sent[0].kind == "SET" and sent[0].light_id == H.LIGHT
        if fault == "refused":
            rig.inject(api.AckEvent(sent[0].seq, False, "LIGHT"))
        else:
            rig.advance(14)
    messages = [a for a in rig.alerts() if text in a.lower()]
    _named_messages(messages, H.LIGHT_NAME, H.LIGHT)
    relevant_logs = [row.message for row in caplog.records if text in row.message.lower()]
    relevant_logs.extend(line for stream, line in logs if stream == "writer")
    if fault == "writer" or relevant_logs:
        _named_messages(relevant_logs, H.LIGHT_NAME, H.LIGHT)


def test_j40_names_in_light_config_diagnostics():
    doc = H.house()
    doc["rooms"][H.ROOM]["lights"][0]["min_on"] = 101
    try:
        cfg = load_config_dict(doc, location=H.LOCATION)
    except ConfigError as exc:
        messages = [str(exc)]
    else:
        messages = list(cfg.room_errors.values())
    _named_messages(messages, H.LIGHT_NAME, H.LIGHT)
    assert any("bound" in message.lower() or "min_on" in message.lower() for message in messages), messages


@pytest.mark.parametrize("entry", [H.LIGHT, {"id": H.LIGHT}], ids=["bare-id", "missing-name"])
def test_j40_config_requires_a_light_name(entry):
    doc = H.house()
    doc["rooms"][H.ROOM]["lights"] = [entry]
    try:
        cfg = load_config_dict(doc, location=H.LOCATION)
    except ConfigError as exc:
        detail = str(exc)
    else:
        assert H.ROOM not in cfg.rooms, "loader accepted a light without a name"
        detail = cfg.room_errors[H.ROOM]
    assert H.ROOM in detail and "name" in detail.lower()


def test_j40_names_in_curtain_log_keep_id_on_wire(tmp_path, monkeypatch):
    async def scenario():
        script = RuntimeScript(tmp_path, monkeypatch)
        peer = script.peer()
        async with script.run():
            await script.until(api.SnapEvent)
            seq = await peer.command("OPEN")
            peer.send(f"OK {seq}")
            await script.until(api.CurtainSentEvent)
            await script.fence(peer)
            assert f"CUR {seq} {CURTAIN_ID} OPEN" in peer.lines
            logs = [row["line"] for row in script.sink.records
                    if row["labels"]["stream"] == "curtain" and "event=receipt" in row["line"]]
            _named_messages(logs, CURTAIN, CURTAIN_ID)

    asyncio.run(scenario())


def vacation_golden():
    with (H.HERE / "fixtures" / "dls1-vacation-offsets.csv.fixture").open(encoding="utf-8", newline="") as stream:
        return [(date.fromisoformat(row["date"]), int(row["offset_minutes"])) for row in csv.DictReader(stream)]


def at_day(day, hour, minute=0, second=0):
    return H.local_dt(day.year, day.month, day.day, hour, minute, second)


def vacation_house(*, hours="16:00..22:30", jitter=None):
    doc = H.house()
    doc["rooms"] = {"downstairs_lamps": assumed([H.light(AWAY_LAMP, "Living Room Lamp"),
                                                 H.light(OTHER_LAMP, "Side Lamp")], hours)}
    doc["rooms"]["downstairs_lamps"]["away_lamp"] = {"light": AWAY_LAMP, "level": 30, "until": "22:30"}
    if jitter is not None:
        doc["vacation_jitter"] = jitter
    try:
        return H.load_fixture(doc)
    except ConfigError as exc:
        raise AssertionError(f"valid Vacation Pattern configuration was refused: {exc}") from None


async def advance_wire(script, peer, when):
    script.now = when.astimezone(script.now.tzinfo)
    await script.fence(peer)


@pytest.mark.parametrize("day,offset", vacation_golden(), ids=lambda value: str(value))
@pytest.mark.parametrize("vacation", ["off", "on"])
def test_j37_away_lamp_follows_vacation_golden(tmp_path, monkeypatch, day, offset, vacation):
    async def scenario():
        script = RuntimeScript(tmp_path, monkeypatch, config=vacation_house(), at=at_day(day, 15), home=False)
        peer = script.peer(vacation=vacation)
        async with script.run():
            await script.until(api.SnapEvent)
            opens = at_day(day, 16)
            off = at_day(day, 22, 30) + timedelta(minutes=offset if vacation == "on" else 0)
            await advance_wire(script, peer, opens - timedelta(seconds=1))
            before_start = peer.levels.get(AWAY_LAMP, 0)
            await advance_wire(script, peer, opens)
            at_start = peer.levels.get(AWAY_LAMP, 0)
            await advance_wire(script, peer, at_day(day, 18))
            assert peer.levels.get(AWAY_LAMP, 0) == 30 and peer.levels.get(OTHER_LAMP, 0) == 0
            # Check the exact minute, with an extra fence at the same time to catch per-evaluation jitter.
            await advance_wire(script, peer, off - timedelta(seconds=1))
            await script.fence(peer)
            assert peer.levels[AWAY_LAMP] == 30, "the away lamp shut off before the DLS 1 minute"
            await advance_wire(script, peer, off)
            await advance_wire(script, peer, off + timedelta(seconds=5))
            assert peer.levels[AWAY_LAMP] == 0, "the away lamp did not shut off at the DLS 1 minute"
            await advance_wire(script, peer, at_day(day, 23, 30))
            assert peer.levels[AWAY_LAMP] == peer.levels.get(OTHER_LAMP, 0) == 0
            assert (before_start, at_start) == (0, 30), "the away lamp start did not follow hours"

    asyncio.run(scenario())


@pytest.mark.parametrize("vacation,jitter", [(None, None), ("on", "0m")], ids=["missing-V", "zero-jitter"])
def test_j37_vacation_off_without_v_or_jitter(tmp_path, monkeypatch, vacation, jitter):
    async def scenario():
        day = date(2026, 12, 11)
        script = RuntimeScript(tmp_path, monkeypatch, config=vacation_house(jitter=jitter), at=at_day(day, 15), home=False)
        peer = script.peer(vacation=vacation)
        async with script.run():
            await script.until(api.SnapEvent)
            await advance_wire(script, peer, at_day(day, 22, 29, 59))
            assert peer.levels.get(AWAY_LAMP, 0) == 30
            await advance_wire(script, peer, at_day(day, 22, 30))
            await advance_wire(script, peer, at_day(day, 22, 30, 5))
            assert peer.levels.get(AWAY_LAMP, 0) == 0

    asyncio.run(scenario())


@pytest.mark.parametrize("hours,start,stop", [
    ("16:00..22:30", (16, 0), (22, 45)),
    ("11:30..11:55", (11, 30), (11, 59)),
    ("23:00..23:50", (23, 0), (23, 59)),
], ids=["same-shift-as-away-lamp", "noon-clamp", "midnight-clamp"])
def test_j37_vacation_shifts_each_hours_end_while_home(tmp_path, monkeypatch, hours, start, stop):
    async def scenario():
        day = date(2026, 12, 11)  # The DLS 1 hook yields +15 min.
        doc = H.house()
        doc["rooms"][H.ROOM]["hours"] = hours  # Still disconnected at the schedule start.
        doc["rooms"]["downstairs_lamps"] = assumed([H.light(AWAY_LAMP, "Living Room Lamp")], hours)
        doc["rooms"]["downstairs_lamps"]["away_lamp"] = {"light": AWAY_LAMP, "level": 30, "until": "22:30"}
        opens = at_day(day, *start)
        script = RuntimeScript(tmp_path, monkeypatch, config=H.load_fixture(doc), at=opens - timedelta(minutes=10))
        peer = script.peer(vacation="on")
        async with script.run():
            await script.until(api.SnapEvent)
            await advance_wire(script, peer, opens - timedelta(seconds=1))
            assert peer.levels.get(AWAY_LAMP, 0) == peer.levels.get(H.LIGHT, 0) == 0
            await advance_wire(script, peer, opens)
            await advance_wire(script, peer, opens + timedelta(seconds=5))
            assert peer.levels[AWAY_LAMP] == peer.levels[H.LIGHT] == H.LEVEL, "Home must use hours instead of the away lamp"
            off = at_day(day, *stop)
            off_hour, off_minute = (int(part) for part in hours.split("..")[1].split(":"))
            await advance_wire(script, peer, at_day(day, off_hour, off_minute))
            await advance_wire(script, peer, at_day(day, off_hour, off_minute, 5))
            assert peer.levels[AWAY_LAMP] == peer.levels[H.LIGHT] == H.LEVEL, "hours ended at its unshifted time"
            await advance_wire(script, peer, off - timedelta(seconds=1))
            assert peer.levels[AWAY_LAMP] == peer.levels[H.LIGHT] == H.LEVEL
            await advance_wire(script, peer, off)
            await advance_wire(script, peer, off + timedelta(seconds=5))
            assert peer.levels[AWAY_LAMP] == peer.levels[H.LIGHT] == 0

    asyncio.run(scenario())
