"""J21. Drive restarts with real snapshots and scripted sensor baselines."""

import asyncio
from datetime import UTC, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import judge_night_harness as H
from dls.brain import (
    AutomationEvent, Brain, LinkDownEvent, SceneEvent, SensorEvent, SensorLinkEvent, SnapEvent,
)
from dls2rt import runtime as rt
from dls2rt.shadowlog import MemorySink
from judge_night_harness import CLEAR, LEVEL, LIGHT, PIR, PRESENCE, ROOM, SENSOR
from judge_rt.rt_support import FakeLink, logfmt


PRESENT = {PIR: False, PRESENCE: True}
HELD = 35


def _december(hour, minute, second=0):
    return H.local_dt(2026, 12, 2, hour, minute, second)


def _held_delay_house():
    doc = H.house()
    doc["profiles"]["judge"]["off_delay_held"] = "60m"
    doc["rooms"][ROOM]["dls_key"] = "Downstairs"
    doc["scenes"] = {"Downstairs": {"rooms": [ROOM], "Dinner": {LIGHT: HELD}}}
    return doc


def _walk_in(rig):
    rig.binary(SENSOR, PIR, True)
    rig.binary(SENSOR, PRESENCE, True)
    rig.advance(4)


def _fade_now(rig, boot):
    assert [(cmd.time, cmd.value, cmd.fade_ms, cmd.transition)
            for cmd in rig.commands(boot.timestamp(), delivered=True)] == [
        (boot, 0, 60_000, "vacancy")
    ]
    assert rig.level() == 0 and rig.reason() == "vacant"


def test_j21_restart_recover_fast_forward_dinner(rig_factory):
    """(a, b) The original deadline governs, including when it passed offline."""
    def dinner_restart(boot):
        rig = rig_factory("dls2", _december(18, 29, 40), document=_held_delay_house(), persist=True)
        _walk_in(rig)
        rig.inject(SceneEvent("Downstairs", "Dinner"))
        rig.advance(5)
        rig.binary(SENSOR, PIR, False)
        rig.at(_december(18, 30))
        rig.binary(SENSOR, PRESENCE, False)
        rig.advance(1)
        assert rig.level() == HELD and not rig.commands(_december(18, 30).timestamp())
        rig.restart(levels={LIGHT: HELD}, states={SENSOR: CLEAR}, at=boot)
        return rig

    expired_boot = _december(19, 31)
    expired = dinner_restart(expired_boot)
    expired.advance(65)
    _fade_now(expired, expired_boot)
    expired.advance(181, step=10)
    _walk_in(expired)
    assert expired.level() == LEVEL, "the expired Dinner hold blocked the next visit"

    boot = _december(18, 45)
    deadline = _december(19, 30)
    held = dinner_restart(boot)
    held.at(deadline.timestamp() - 1, step=10)
    assert not held.commands(boot.timestamp()), "a restart command cut the Dinner scene short"
    assert held.level() == HELD
    assert [event.state for event in held.brain.occupancy_events if event.room_id == ROOM][-1] == "clearing"
    held.at(deadline)
    held.advance(65)
    _fade_now(held, deadline)


def test_j21_restart_recover_fast_forward_snap_and_fallback(rig_factory):
    """(c–f) Live inputs win, a broken file is cold start, saved fallback resumes."""
    def hand_restart(level, states, *, wait=35):
        rig = rig_factory("dls2", H.clock(14), document=_held_delay_house(), persist=True)
        rig.advance(1)
        _walk_in(rig)
        rig.physical_report(LIGHT, HELD)
        rig.advance(5)
        boot = H.clock(14, 10)
        rig.restart(levels={LIGHT: level}, states={SENSOR: states}, at=boot)
        rig.advance(wait)
        assert not rig.commands(boot.timestamp()), "recovery sent a light command during the re-read"
        return rig

    dark = hand_restart(0, CLEAR)
    assert dark.level() == 0 and not dark.people()
    _walk_in(dark)
    assert dark.level() == LEVEL, "the stale hand hold survived a dark SNAP"

    # 4.3: nobody is there, so the hold goes at the start-up read, not after an off delay.
    at_once = hand_restart(0, CLEAR, wait=1)
    _walk_in(at_once)
    assert at_once.level() == LEVEL, "the hand hold outlived the start-up read"

    held_off = hand_restart(0, PRESENT)
    assert held_off.level() == 0 and not held_off.people()
    motion = held_off.t
    _walk_in(held_off)
    assert held_off.people(), "the motion did not reach the room"
    held_off.advance(35)
    assert held_off.level() == 0 and not held_off.commands(motion), "the hand-off hold was lost"

    occupied = hand_restart(HELD, PRESENT)
    assert occupied.people() and occupied.reason() == "presence" and occupied.level() == HELD
    release = occupied.t
    occupied.binary(SENSOR, PRESENCE, False)
    occupied.advance(H.OFF_DELAY + 35)
    assert occupied.level() == HELD and not occupied.commands(release), "the saved hand hold was lost"

    for level, presence in [(HELD, CLEAR), (HELD, PRESENT), (0, PRESENT)]:
        corrupt = rig_factory("dls2", H.clock(13), persist=True)
        corrupt.state_path.write_text("{", encoding="utf-8")
        boot = H.clock(14)
        corrupt.restart(levels={LIGHT: level}, states={SENSOR: presence}, at=boot, save=False)
        corrupt.advance(65)
        if level and presence == CLEAR:
            _fade_now(corrupt, boot)
        else:
            assert not corrupt.commands(boot.timestamp()) and corrupt.level() == level
            assert corrupt.people() == bool(level)

    doc = H.house(hours="14:00..16:00")
    boot = H.clock(14, 1)
    corrupt = rig_factory("dls2", H.clock(13, 55), document=doc, persist=True)
    corrupt.state_path.write_text("{", encoding="utf-8")
    corrupt.restart(levels={LIGHT: 0}, states={}, at=boot, save=False)
    corrupt.advance(179, step=10)
    assert not corrupt.commands(boot.timestamp()), "an unreadable file skipped the cold-start grace"
    corrupt.advance(1)
    assert corrupt.reason() == "fallback" and corrupt.commands(boot.timestamp(), delivered=True)

    fallback = rig_factory("dls2", H.clock(13, 55), document=doc, persist=True)
    fallback.down(SENSOR)
    fallback.advance(181, step=10)
    assert fallback.reason() == "fallback" and not fallback.commands()
    fallback.restart(levels={LIGHT: 0}, states={}, at=boot)
    fallback.advance(29)
    assert not fallback.commands(boot.timestamp()), "the restart acted before the 30 s sensor ceiling"
    fallback.advance(1)
    assert fallback.reason() == "fallback", "saved fallback started a second grace period"
    assert [(cmd.time, cmd.value) for cmd in fallback.commands(boot.timestamp(), delivered=True)] == [
        (boot + timedelta(seconds=30), LEVEL)
    ]


def _cold_shadow(state_path):
    """Run the cold boot in a new interpreter with an empty address space."""
    doc = _held_delay_house()
    doc["shadow"] = True
    config = H.load_fixture(doc)
    now = _december(18, 45).astimezone(UTC)
    brain = Brain(config, state_path=state_path)
    physical = H.physical_actuator(doc)
    physical.set_level(LIGHT, HELD)
    outputs = brain.step(now, [
        AutomationEvent(True), SnapEvent(physical.snapshot(now)),
        SensorLinkEvent(SENSOR, True, frozenset({"pir", "occupancy"})),
        SensorEvent(SENSOR, pir=False, occupancy=False),
    ])
    return [len(outputs), [cmd.value for cmd in brain.shadow_log], Path(state_path).exists()]


def test_j21_restart_recover_fast_forward_shadow_lifecycle(tmp_path, monkeypatch):
    """(g) Rebuild the real runtime, then cold-start the same fixture in a new process."""
    doc = _held_delay_house()
    doc["shadow"] = True
    config = H.load_fixture(doc)
    monkeypatch.setattr(rt, "load_config", lambda _: config)
    monkeypatch.setattr(rt.weather, "fetch", lambda _: None)
    state_path = tmp_path / "shadow.json"
    physical = H.physical_actuator(doc)
    physical.set_level(LIGHT, HELD)
    now = _december(18, 29, 50).astimezone(UTC)
    clock = SimpleNamespace(now=lambda: now, monotonic=lambda: now.timestamp())
    real_wait_for = asyncio.wait_for

    async def elapse_rebuild_delay(awaitable, timeout):
        if timeout != 30:
            return await real_wait_for(awaitable, timeout)
        awaitable.close()
        raise TimeoutError

    monkeypatch.setattr(asyncio, "wait_for", elapse_rebuild_delay)

    async def run():
        nonlocal now
        links = []
        broken = asyncio.Event()
        processed = asyncio.Queue()

        class ScriptedLink(FakeLink):
            async def run(self):
                if self is links[0]:
                    await broken.wait()
                    raise ConnectionError("scripted link worker failure")
                await super().run()

        class ObservedBrain(Brain):
            def step(self, at, events):
                commands = super().step(at, events)
                for event in events:
                    if isinstance(event, (SnapEvent, SensorEvent)):
                        processed.put_nowait(event)
                return commands

        def link_factory(**options):
            link = ScriptedLink(**options)
            links.append(link)
            options["on_event"](SnapEvent(physical.snapshot(now)))
            return link

        async def until(event_type):
            async with asyncio.timeout(2):
                while not isinstance(await processed.get(), event_type):
                    pass

        sink = MemorySink()
        running = rt.Runtime(tmp_path / "house.yaml", state_path, clock=clock,
                             sinks=sink, link_factory=link_factory, brain_factory=ObservedBrain)
        running.phone("phone", True)
        running.submit(SensorLinkEvent(SENSOR, True, frozenset({"pir", "occupancy"})))
        running.submit(SensorEvent(SENSOR, pir=False, occupancy=True))
        task = asyncio.create_task(running.run())
        try:
            await until(SnapEvent)
            now = _december(18, 30).astimezone(UTC)
            running.submit(SensorEvent(SENSOR, pir=False, occupancy=False))
            await until(SensorEvent)
            now = _december(18, 45).astimezone(UTC)
            broken.set()
            # Wake the brain loop after the fake link fails, without a real tick delay.
            running.phone("phone", True)
            await until(SnapEvent)
        finally:
            running.request_stop()
            await real_wait_for(task, 2)
        assert len(links) == 2, "the same runtime did not rebuild the brain"
        assert not state_path.exists(), "shadow wrote a state file across the rebuild"
        assert all(not link.sent for link in links), "shadow sent a physical command"
        return sink.records

    records = asyncio.run(run())
    child = subprocess.run(
        [sys.executable, "-B", "-c",
         "import json, sys; from test_restart_recovery import _cold_shadow; "
         "print(json.dumps(_cold_shadow(sys.argv[1])))", str(state_path)],
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        capture_output=True, text=True, timeout=10, check=True,
    )
    assert json.loads(child.stdout) == [0, [0], False], "a cold shadow start did not log only a vacancy fade"
    would_levels = [int(fields["value"]) for row in records
                    if row["labels"]["stream"] == "would"
                    and (fields := logfmt(row["line"])).get("light") == str(LIGHT)]
    assert not would_levels, "the same-process rebuild lost the running held delay"


def test_j21_restart_recover_fast_forward_shadow_reconnect(rig_factory):
    """(h) Physical zero after reconnect must leave virtual drift unmuted."""
    doc = H.house()
    doc["shadow"] = True
    doc["profiles"]["judge"].update(
        interp="step", curve=[["00:00", LEVEL], ["14:01", 80], ["23:59", 80]],
    )
    def occupied_shadow():
        rig = rig_factory("dls2", H.clock(14), document=doc)
        rig.advance(1)
        _walk_in(rig)
        assert [cmd.value for cmd in rig.brain.shadow_log if cmd.light_id == LIGHT] == [LEVEL]
        assert rig.people() and rig.level() == 0 and not rig.commands()
        return rig

    # The v8 first drift step for a 20-point gap is two points.
    expected = [LEVEL, 62]
    drift_tick = H.clock(14, 1)
    uninterrupted = occupied_shadow()
    uninterrupted.at(drift_tick, step=1)
    assert [cmd.value for cmd in uninterrupted.brain.shadow_log if cmd.light_id == LIGHT] == expected

    rig = occupied_shadow()
    rig.inject(LinkDownEvent())
    rig.advance(1)
    rig.inject(AutomationEvent(True), SnapEvent(rig.actuator.snapshot(rig.now)))
    assert rig.people() and rig.level() == 0 and not rig.commands()
    assert [cmd.value for cmd in rig.brain.shadow_log if cmd.light_id == LIGHT] == [LEVEL], (
        "reconnect generated a command from the mismatch between physical and virtual levels"
    )

    rig.at(drift_tick, step=1)
    assert [cmd.value for cmd in rig.brain.shadow_log if cmd.light_id == LIGHT] == expected, (
        "reconnect treated physical 0 as a hand hold and muted the later drift"
    )
    assert rig.level() == 0 and not rig.commands()
