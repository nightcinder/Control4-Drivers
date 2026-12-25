"""v4.4 config, runtime, named diagnostics and Vacation Pattern at the wire."""

import asyncio
import csv
from datetime import date, timedelta
import re

import pytest
import yaml

from dls import brain as api
from dls.config import ConfigError, load_config
from dls2rt.introspect import BrainLog
from dls2rt import runtime as rt
import judge_night_harness as H
from test_curtain_link import RuntimeScript, ScriptedActuator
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
    with pytest.raises(rt.ShadowRequiredError) as exc:
        asyncio.run(asyncio.wait_for(script.runtime.run(), 3))
    assert LIVE_GUARD in str(exc.value)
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
    # Shipped template must refuse direct load until private location values are filled in.
    with pytest.raises(ConfigError, match="location"):
        load_config(SHIPPED)
    raw = yaml.safe_load(SHIPPED.read_text(encoding="utf-8"))
    raw["location"] = {"lat": H.LOCATION.lat, "lon": H.LOCATION.lon, "tz": H.LOCATION.tz_name}
    private_copy = tmp_path / "private-house.yaml"
    private_copy.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")

    async def scenario():
        # Runtime must read the file directly through load_config with its YAML location block.
        script = RuntimeScript(tmp_path, monkeypatch, config_path=private_copy, initial_weather=False, at=H.clock(18))
        peer = script.peer()
        script.runtime.prepare()
        assert script.runtime.config is not None, script.runtime.alerts
        async with script.run():
            await script.until(api.SnapEvent)
            await script.fence(peer)
            assert not script.runtime.alerts, script.runtime.alerts
            assert {480, 478, 476} <= peer.watched_lights, "live runtime did not watch the committed room's lights"
            assert peer.watched_curtains == {493, 499}
            assert any(line.startswith("SET ") and line.split()[2] in {"480", "478", "476"}
                       and int(line.split()[3]) > 0 for line in peer.lines), peer.lines
            assert {tuple(line.split()[2:]) for line in peer.lines if line.startswith("CUR ")} == {
                ("493", "CLOSE"), ("499", "CLOSE"),
            }, peer.lines

    cfg = load_config(private_copy)
    assert not cfg.shadow and not cfg.alerts and not cfg.room_errors
    asyncio.run(asyncio.wait_for(scenario(), 15))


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
    assert raw["outdoor_estimate"] == {"dark": 5000, "bright": 17000}
    assert all(sensor["host"].startswith("<") and sensor["host"].endswith(">") for sensor in raw["sensors"].values())
    assert all(isinstance(raw["location"][k], str) and raw["location"][k].startswith("<") and raw["location"][k].endswith(">")
               for k in ("lat", "lon", "tz"))
    assert raw["profiles"]["bedroom"].get("daylight") is True
    curtain_schedule = {"open_at": "sunrise+5", "close_at": "sunset+10", "glare_threshold": 0.35, "glare_position": 25}
    assert raw["curtains"] == {
        "Den West": {"id": 493, "facing_deg": 90, **curtain_schedule},
        "Lounge": {"id": 499, "facing_deg": 270, **curtain_schedule},
    }


def test_j39_shipped_upstairs_own_light_is_the_measured_table():
    raw = yaml.safe_load(SHIPPED.read_text(encoding="utf-8"))
    upstairs = raw["rooms"]["upstairs"]["daylight"]["own_light"]
    assert upstairs == [[0, 0], [25, 3.2], [50, 12.6], [75, 24.8], [100, 31.3]]
    assert upstairs != raw["rooms"]["living_room"]["daylight"]["own_light"]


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
        cfg = H.load_fixture(doc, location=H.LOCATION)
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
        cfg = H.load_fixture(doc, location=H.LOCATION)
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


def vacation_house(*, until="22:30", jitter=None, curtains=False):
    doc = H.house()
    doc["profiles"]["judge"]["end_fade"] = "30m"
    doc["rooms"] = {"downstairs_lamps": assumed([H.light(AWAY_LAMP, "Living Room Lamp"),
                                                 H.light(OTHER_LAMP, "Side Lamp")], "16:00..23:30")}
    doc["rooms"]["downstairs_lamps"]["away_lamp"] = {"light": AWAY_LAMP, "level": 30, "until": until}
    if jitter is not None:
        doc["vacation_jitter"] = jitter
    if curtains:
        doc["curtains"] = _house()["curtains"]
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

    asyncio.run(asyncio.wait_for(scenario(), 15))


def test_j37_vacation_end_fade_keeps_yesterdays_offset_across_midnight(rig_factory):
    # DLS 1 hash offsets for these dates are +9 min and +0 min, respectively.
    day = date(2027, 2, 15)
    midnight = at_day(day + timedelta(days=1), 0)
    doc = H.house(sensors={}, lifx=True)
    doc["profiles"]["judge"]["end_fade"] = "30m"
    doc["rooms"] = {H.ROOM: assumed([H.light()], "sunset-60..23:30")}
    rig = rig_factory("dls2", at_day(day, 23), document=doc)
    rig.inject(api.VacationPatternEvent(True))
    start = at_day(day, 23, 39)
    end = midnight + timedelta(minutes=9)
    rig.at(start - timedelta(seconds=1), step=5)
    assert rig.level() == H.LEVEL
    assert not [c for c in rig.commands(delivered=True) if c.transition == "hours_end"]
    rig.at(midnight, step=5)
    at_midnight = rig.level()
    assert 0 < at_midnight < H.LEVEL
    rig.at(end - timedelta(seconds=5), step=5)
    assert rig.level() < at_midnight, "the previous day's fade stalled at midnight"
    rig.at(end, step=1)
    assert rig.level() == 0, "the 30 min fade did not end at 00:09"
    after_midnight = rig.commands(midnight.timestamp(), delivered=True)
    assert after_midnight and all(c.transition == "hours_end" for c in after_midnight)
    final = after_midnight[-1]
    assert final.value == 0 and final.submitted + timedelta(milliseconds=final.fade_ms) == end


def test_j37_away_lamp_until_after_hours_end(tmp_path, monkeypatch):
    async def scenario():
        day = date(2026, 12, 11)
        until = at_day(day + timedelta(days=1), 0, 30)
        script = RuntimeScript(tmp_path, monkeypatch, config=vacation_house(until="00:30"),
                               at=at_day(day, 15), home=False)
        peer = script.peer(vacation="off")
        async with script.run():
            await script.until(api.SnapEvent)
            await advance_wire(script, peer, at_day(day, 23, 29, 59))
            assert peer.levels.get(AWAY_LAMP) == 30
            wire_start = len(peer.lines)
            for when in (at_day(day, 23, 30), at_day(day, 23, 45), until - timedelta(minutes=30),
                         until - timedelta(seconds=1)):
                await advance_wire(script, peer, when)
                assert peer.levels[AWAY_LAMP] == 30, f"room end fade dimmed the active away lamp at {when}"
                assert peer.levels.get(OTHER_LAMP, 0) == 0
            assert not [line for line in peer.lines[wire_start:] if line.startswith("SET ")], peer.lines
            await advance_wire(script, peer, until)
            assert peer.levels[AWAY_LAMP] == 0, "the overnight away lamp stayed on past until"

    asyncio.run(asyncio.wait_for(scenario(), 15))


def test_j37_away_lamp_until_inside_end_fade(rig_factory):
    # Spec 7.8: away_lamp is active until `until`, and Spec 7 Transitions: away_lamp off is Home / Away edge (60 s).
    day = date(2026, 12, 11)
    doc = H.house(sensors={})
    doc["profiles"]["judge"]["end_fade"] = "30m"
    doc["rooms"] = {
        "downstairs_lamps": assumed(
            [H.light(AWAY_LAMP, "Living Room Lamp"), H.light(OTHER_LAMP, "Side Lamp")],
            "16:00..22:00",
        ),
    }
    doc["rooms"]["downstairs_lamps"]["away_lamp"] = {"light": AWAY_LAMP, "level": 30, "until": "22:15"}
    rig = rig_factory("dls2", at_day(day, 15), document=doc, home=False)

    hours_end = at_day(day, 22, 0)
    until = at_day(day, 22, 15)

    rig.at(hours_end - timedelta(seconds=1), step=60)
    assert rig.level(AWAY_LAMP) == 30 and rig.level(OTHER_LAMP) == 0

    rig.at(until - timedelta(seconds=1), step=30)
    assert rig.level(AWAY_LAMP) == 30, "room end fade dimmed the active away lamp before until"
    assert rig.level(OTHER_LAMP) == 0
    assert not rig.commands(hours_end.timestamp(), lid=AWAY_LAMP, delivered=True)

    rig.at(until, step=1)
    at_until = rig.commands(until.timestamp(), lid=AWAY_LAMP, delivered=True)
    assert [(c.value, c.fade_ms, c.submitted) for c in at_until] == [(0, 60_000, until)], (
        f"away_lamp did not turn off with a 60 s home_away_edge fade at until: {at_until}"
    )

    rig.at(until + timedelta(seconds=60), step=5)
    assert rig.level(AWAY_LAMP) == 0, "away_lamp was not off 60 s after until"
    assert rig.level(OTHER_LAMP) == 0

    rig.at(hours_end + timedelta(minutes=30), step=60)
    assert rig.level(AWAY_LAMP) == 0 and rig.level(OTHER_LAMP) == 0
    assert len(rig.commands(until.timestamp(), lid=AWAY_LAMP, delivered=True)) == 1


def test_j37_reconnect_without_v_resets_vacation_to_off(tmp_path, monkeypatch):
    async def scenario():
        day = date(2026, 12, 11)  # DLS 1 offsets this off time by 15 min.
        script = RuntimeScript(tmp_path, monkeypatch, config=vacation_house(), at=at_day(day, 15), home=False)
        first = script.peer(vacation="on")
        async with script.run():
            await script.until(api.SnapEvent)
            await advance_wire(script, first, at_day(day, 22, 31))
            assert first.levels.get(AWAY_LAMP) == 30, "V on must keep the lamp on past the usual off time"
            legacy = script.peer(switch=None, levels=first.levels)
            first.close()
            await script.until(api.LinkDownEvent)
            await script.until(api.SnapEvent, matching=lambda event: event.reconcile)
            await script.fence(legacy)
            assert legacy.levels[AWAY_LAMP] == 0, "the old session's V on survived a reconnect with no V line"

    asyncio.run(asyncio.wait_for(scenario(), 15))


def test_j37_pre_ready_drop_with_v_resets_vacation_to_off(tmp_path, monkeypatch):
    class DroppingPeer(ScriptedActuator):
        def write(self, data):
            for line in data.decode("ascii").splitlines():
                if line.partition(" ")[0] == "WATCH":
                    self.lines.append(line)
                    self.close()
                    return
                super().write((line + "\n").encode("ascii"))

    async def scenario():
        day = date(2026, 12, 11)  # DLS 1 offsets this off time by 15 min.
        script = RuntimeScript(tmp_path, monkeypatch, config=vacation_house(curtains=True),
                               at=at_day(day, 15), home=False)
        first = DroppingPeer("on", script.numbers, vacation="on")
        script.peers.put_nowait(first)
        second = script.peer(switch="on", vacation=None)
        async with script.run():
            await script.until(api.SnapEvent, matching=lambda event: event.reconcile)
            assert first.closed and any(line.startswith("WATCH ") for line in first.lines)
            assert "SNAP" not in first.lines
            await advance_wire(script, second, at_day(day, 18))
            assert second.levels.get(AWAY_LAMP) == 30, "away lamp did not turn on while Away"
            await advance_wire(script, second, at_day(day, 22, 31))
            assert second.levels.get(AWAY_LAMP) == 0, (
                f"expected away lamp 0 (vacation Off) at 22:31 after pre-ready drop, "
                f"got {second.levels.get(AWAY_LAMP)}"
            )

    asyncio.run(asyncio.wait_for(scenario(), 15))


def test_j37_first_start_away_adopts_its_already_lit_lamp(tmp_path, monkeypatch):
    async def scenario():
        day = date(2026, 12, 11)
        script = RuntimeScript(tmp_path, monkeypatch, config=vacation_house(), at=at_day(day, 18), home=False)
        async with script.run():
            # Give the Away debounce time to expire before the first physical snapshot.
            await script.until(api.PhoneEvent)
            script.now += timedelta(minutes=5)
            script.runtime.submit(api.SceneEvent("Judge", "before_snapshot"))
            brain, _ = await script.until(api.SceneEvent)
            assert not brain.occupancy.effectively_home()
            peer = script.peer(vacation="off", levels={AWAY_LAMP: 30})
            await script.until(api.SnapEvent)
            await advance_wire(script, peer, at_day(day, 22, 29, 59))
            assert peer.levels[AWAY_LAMP] == 30 and peer.levels.get(OTHER_LAMP, 0) == 0
            await advance_wire(script, peer, at_day(day, 22, 30))
            assert peer.levels[AWAY_LAMP] == 0, "the already-lit away lamp missed its scheduled off time"

    asyncio.run(asyncio.wait_for(scenario(), 15))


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
