import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml

from dls.brain import (
    ArrivalOutcome, ArrivalTriggerEvent, AutomationEvent, Brain, LightReportEvent, PhoneEvent, SceneEvent,
    SensorEvent, SensorLinkEvent, SnapEvent,
)
from dls.state import LastColourCommand, LastLevelCommand, LightReport
from dls2rt.introspect import BrainLog
from dls2rt.runtime import Clock, Runtime, ShadowRequiredError
from dls2rt.shadowlog import MemorySink

HOUSE = Path(__file__).resolve().parents[2] / "config" / "house.yaml"


def _write_house(tmp_path: Path, *, shadow: bool = False, name: str = "house.yaml") -> Path:
    raw = yaml.safe_load(HOUSE.read_text(encoding="utf-8"))
    raw["shadow"] = shadow
    raw["location"] = {"lat": 42.0, "lon": -85.0, "tz": "America/New_York"}
    path = tmp_path / name
    path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    return path

# Writer log lines (spec 9.5): an unknown writer that moved a light's level carries from=<old> to=<new>.
# 331 is the Lutron "TV Lights"; 478 is the LIFX "Lounge Lamp". Levels 37 -> 82 are asymmetric on purpose.
WRITER_LIGHTS = {False: (331, 'light="TV Lights"'), True: (478, 'light="Lounge Lamp"')}
WRITER_T0 = datetime(2026, 1, 1, 18, tzinfo=UTC)


class WriterRig:
    """A real Brain behind a real BrainLog; `feed` returns the writer lines that step produced."""

    def __init__(self, house_config, is_lifx, *, shadow=False):
        self.config = replace(house_config, shadow=shadow)
        self.brain = Brain(self.config)
        self.rows = []
        self.log = BrainLog(self.config, lambda stream, at, line: self.rows.append((stream, at, line)))
        self.is_lifx = is_lifx
        self.light, self.name = WRITER_LIGHTS[is_lifx]

    def report(self, level, at, *, kelvin=None, level_now=None):
        """A light report. LIFX reports carry a target; `level_now` is a ramping level that differs from it."""
        if self.is_lifx:
            return LightReport(self.light, level if level_now is None else level_now, level, kelvin, None, True, at)
        return LightReport(self.light, level, None, None, None, False, at)

    def feed(self, at, event):
        self.rows.clear()
        self.brain.step(at, [event])
        self.log.step(self.brain, at, sampled=False)
        return [(row_at, line) for stream, row_at, line in self.rows if stream == "writer"]

    def baseline(self, level):
        """First snapshot: the light is known at `level`."""
        self.brain.step(WRITER_T0, [AutomationEvent(True)])
        return self.feed(WRITER_T0, SnapEvent([self.report(level, WRITER_T0)], reconcile=True))

    def expected(self, level, src, change=None):
        line = f"{self.name} level={level} src={src}"
        return line + (f" from={change[0]} to={change[1]}" if change else "")


@pytest.mark.parametrize("is_lifx", [False, True], ids=["lutron", "lifx"])
def test_writer_log_unknown_level_change_carries_from_and_to(house_config, is_lifx):
    rig = WriterRig(house_config, is_lifx)
    rig.baseline(37)
    at = WRITER_T0 + timedelta(seconds=1)
    lines = rig.feed(at, LightReportEvent(rig.report(82, at)))
    assert lines == [(at, rig.expected(82, "unknown", (37, 82)))]


def test_writer_log_unknown_from_and_to_use_the_reported_target_not_the_ramping_level(house_config):
    rig = WriterRig(house_config, True)
    rig.baseline(37)
    at = WRITER_T0 + timedelta(seconds=1)
    lines = rig.feed(at, LightReportEvent(rig.report(82, at, level_now=60)))
    assert lines == [(at, rig.expected(60, "unknown", (37, 82)))]


@pytest.mark.parametrize("is_lifx", [False, True], ids=["lutron", "lifx"])
def test_writer_log_unknown_from_is_the_previous_report_and_follows_each_change(house_config, is_lifx):
    rig = WriterRig(house_config, is_lifx)
    rig.baseline(37)
    first_at = WRITER_T0 + timedelta(seconds=1)
    second_at = WRITER_T0 + timedelta(seconds=2)
    assert rig.feed(first_at, LightReportEvent(rig.report(82, first_at)))[0][1].endswith("from=37 to=82")
    lines = rig.feed(second_at, LightReportEvent(rig.report(12, second_at)))
    assert lines == [(second_at, rig.expected(12, "unknown", (82, 12)))]


@pytest.mark.parametrize("is_lifx", [False, True], ids=["lutron", "lifx"])
def test_writer_log_unknown_change_in_a_periodic_snapshot_carries_from_and_to(house_config, is_lifx):
    rig = WriterRig(house_config, is_lifx)
    rig.baseline(37)
    at = WRITER_T0 + timedelta(seconds=60)
    lines = rig.feed(at, SnapEvent([rig.report(82, at)], reconcile=False))
    assert lines == [(at, rig.expected(82, "unknown", (37, 82)))]


@pytest.mark.parametrize("is_lifx", [False, True], ids=["lutron", "lifx"])
def test_writer_log_unknown_repeat_of_the_same_level_has_no_from_and_to(house_config, is_lifx):
    rig = WriterRig(house_config, is_lifx)
    rig.baseline(37)
    at = WRITER_T0 + timedelta(seconds=1)
    lines = rig.feed(at, LightReportEvent(rig.report(37, at)))
    assert lines == [(at, rig.expected(37, "unknown"))]


@pytest.mark.parametrize("is_lifx", [False, True], ids=["lutron", "lifx"])
def test_writer_log_unknown_stale_report_has_no_from_and_to(house_config, is_lifx):
    # A report older than the one on file is not a transition (the brain ignores it too).
    rig = WriterRig(house_config, is_lifx)
    rig.baseline(37)
    at = WRITER_T0 + timedelta(seconds=5)
    rig.feed(at, LightReportEvent(rig.report(82, at)))
    stale_at = WRITER_T0 + timedelta(seconds=2)
    lines = rig.feed(at + timedelta(seconds=1), LightReportEvent(rig.report(12, stale_at)))
    assert lines == [(at + timedelta(seconds=1), rig.expected(12, "unknown"))]


@pytest.mark.parametrize("is_lifx", [False, True], ids=["lutron", "lifx"])
def test_writer_log_first_observation_has_no_from_and_to(house_config, is_lifx):
    # No previous report on file, so there is no known old level: the line stays as it was (no from/to).
    rig = WriterRig(house_config, is_lifx)
    rig.brain.step(WRITER_T0, [AutomationEvent(True)])
    lines = rig.feed(WRITER_T0, SnapEvent([rig.report(82, WRITER_T0)], reconcile=True))
    assert lines == [(WRITER_T0, rig.expected(82, "unknown"))]


@pytest.mark.parametrize("is_lifx", [False, True], ids=["lutron", "lifx"])
def test_writer_log_first_live_report_before_the_snapshot_has_no_from_and_to(house_config, is_lifx):
    rig = WriterRig(house_config, is_lifx)
    lines = rig.feed(WRITER_T0, LightReportEvent(rig.report(82, WRITER_T0)))
    assert lines == [(WRITER_T0, rig.expected(82, "unknown"))]


@pytest.mark.parametrize("is_lifx", [False, True], ids=["lutron", "lifx"])
def test_writer_log_unknown_after_an_offline_report_has_no_from_and_to(house_config, is_lifx):
    # The previous report had no level (light offline), so the old level is unknown.
    rig = WriterRig(house_config, is_lifx)
    rig.baseline(37)
    offline_at = WRITER_T0 + timedelta(seconds=1)
    offline = replace(rig.report(0, offline_at), level=None, target=None)
    rig.feed(offline_at, LightReportEvent(offline))
    at = WRITER_T0 + timedelta(seconds=2)
    lines = rig.feed(at, LightReportEvent(rig.report(82, at)))
    assert lines == [(at, rig.expected(82, "unknown"))]


@pytest.mark.parametrize("source", ["dls", "scene", "shadow"])
@pytest.mark.parametrize("is_lifx", [False, True], ids=["lutron", "lifx"])
def test_writer_log_explained_level_change_has_no_from_and_to(house_config, source, is_lifx):
    # DLS wrote it (or a scene did, or shadow mode assumes DLS did): the src is not unknown, so no from/to.
    rig = WriterRig(house_config, is_lifx, shadow=source == "shadow")
    rig.baseline(37)
    at = WRITER_T0 + timedelta(seconds=1)
    if source == "dls":
        rig.brain.state.last_level_cmds[rig.light] = LastLevelCommand(37, 82, WRITER_T0, at, "drift")
    if source == "scene":
        rig.brain.volatile.scene_windows[rig.config.lights_by_id[rig.light].room_id] = ("test", WRITER_T0)
    lines = rig.feed(at, LightReportEvent(rig.report(82, at)))
    assert lines == [(at, rig.expected(82, "dls" if source == "shadow" else source))]


def test_writer_log_colour_only_change_has_no_from_and_to(house_config):
    # LIFX level unchanged, colour moved off our last colour command: still src=unknown (as today), no from/to.
    rig = WriterRig(house_config, True)
    rig.baseline(37)
    at = WRITER_T0 + timedelta(seconds=1)
    rig.brain.state.last_level_cmds[rig.light] = LastLevelCommand(37, 37, WRITER_T0, WRITER_T0, "drift")
    rig.brain.state.last_colour_cmds[rig.light] = LastColourCommand(3000, WRITER_T0)
    lines = rig.feed(at, LightReportEvent(rig.report(37, at, kelvin=2500)))
    assert lines == [(at, rig.expected(37, "unknown"))]


def test_writer_log_colour_mismatch_on_our_level_change_has_no_from_and_to(house_config):
    # The level moved, but to the level DLS commanded; only the colour is not ours. The level change is ours,
    # so the audit stays out of it (from/to marks level changes nobody explains).
    rig = WriterRig(house_config, True)
    rig.baseline(37)
    at = WRITER_T0 + timedelta(seconds=1)
    rig.brain.state.last_level_cmds[rig.light] = LastLevelCommand(37, 82, WRITER_T0, at, "drift")
    rig.brain.state.last_colour_cmds[rig.light] = LastColourCommand(3000, WRITER_T0)
    lines = rig.feed(at, LightReportEvent(rig.report(82, at, kelvin=2500)))
    assert lines == [(at, rig.expected(82, "unknown"))]


class Link:
    state = "down"
    connected = False

    def __init__(self, *, watch_ids, on_event, shadow):
        self.on_event = on_event
        self.alerts = set()
        self.closed = asyncio.Event()
        self.requests = 0
        self.commands = []

    async def run(self):
        await self.closed.wait()

    async def stop(self):
        self.closed.set()

    def send(self, commands):
        self.commands.extend(commands)

    def request_snap(self):
        self.requests += 1


@pytest.mark.parametrize("shadow", [True, False])
def test_runtime_step_failure_early_wake_and_shutdown(tmp_path, monkeypatch, shadow):
    if shadow:
        monkeypatch.delenv("DLS2_SHADOW_ONLY", raising=False)
    else:
        monkeypatch.setenv("DLS2_SHADOW_ONLY", "0")
    config = _write_house(tmp_path, shadow=shadow)
    state = tmp_path / "state.json"
    sink = MemorySink()

    async def run():
        attempts, saves = [], []
        stepped = asyncio.Event()

        class FlakyBrain(Brain):
            def step(self, now, events):
                attempts.append((now, events))
                if len(attempts) == 1:
                    raise ValueError("simulated one-step fault")
                result = super().step(now, events)
                stepped.set()
                return result

            def save(self):
                saves.append(True)
                super().save()

        runtime = Runtime(config, state, sinks=sink, brain_factory=FlakyBrain,
                          link_factory=Link)
        task = asyncio.create_task(runtime.run())
        try:
            while not attempts:
                await asyncio.sleep(0)
            assert "DLS2 step failed: ValueError" in runtime.alerts
            assert any("Traceback" in row["line"] for row in sink.records)
            link = runtime.link
            sender = threading.Thread(target=lambda: runtime.submit(AutomationEvent(True)))
            sender.start()
            sender.join()
            await asyncio.wait_for(stepped.wait(), 0.3)
            assert link.requests == 1
            assert runtime.health() == {"last_step_age_s": 0, "stale": False, "link": "down"}
            saves.clear()  # The live core also saves during normal steps.
        finally:
            await runtime.stop()
            await asyncio.wait_for(task, 2)
        assert saves == ([] if shadow else [True])
        assert state.exists() is not shadow

    asyncio.run(run())


def test_pending_input_replays_link_before_sensor_state(tmp_path, monkeypatch):
    monkeypatch.setenv("DLS2_SHADOW_ONLY", "0")

    async def run():
        stepped = asyncio.Event()
        calls = []

        class RecordingBrain(Brain):
            def step(self, now, events):
                calls.append((now, events))
                result = super().step(now, events)
                stepped.set()
                return result

        runtime = Runtime(_write_house(tmp_path, shadow=False), tmp_path / "state.json", brain_factory=RecordingBrain,
                          link_factory=Link)
        runtime.phone("phone", True)
        runtime.submit(SensorLinkEvent("bar_epp", True, None))
        runtime.submit(SensorEvent("bar_epp", occupancy=True))
        task = asyncio.create_task(runtime.run())
        try:
            await asyncio.wait_for(stepped.wait(), 0.4)
        finally:
            await runtime.stop()
            await asyncio.wait_for(task, 2)
        assert calls[0][1] == [
            SensorLinkEvent("bar_epp", True, None),
            PhoneEvent("phone", True),
            SensorEvent("bar_epp", occupancy=True),
        ]

    asyncio.run(run())


@pytest.mark.parametrize("guard", [None, "1", "typo"])
def test_shadow_guard_refuses_live_config_before_start(tmp_path, monkeypatch, guard):
    if guard is None:
        monkeypatch.delenv("DLS2_SHADOW_ONLY", raising=False)
    else:
        monkeypatch.setenv("DLS2_SHADOW_ONLY", guard)
    state = tmp_path / "state.json"
    link_factory, brain_factory = Mock(), Mock()
    runtime = Runtime(_write_house(tmp_path, shadow=False), state, link_factory=link_factory, brain_factory=brain_factory)
    with pytest.raises(ShadowRequiredError) as thread_error:
        runtime.start_thread()
    with pytest.raises(ShadowRequiredError) as loop_error:
        asyncio.run(runtime.run())
    brain_factory.assert_not_called()
    link_factory.assert_not_called()
    assert not state.exists()
    message = "live mode (shadow: false) needs DLS2_SHADOW_ONLY=0; set it, or set shadow: true"
    for error in (thread_error, loop_error):
        assert str(error.value).replace("`", "") == message


def test_tick_waits_at_least_ten_milliseconds(tmp_path):
    class NearTickClock(Clock):
        def now(self):
            return datetime(2026, 12, 2, 12, 0, 0, 999_999, tzinfo=UTC)

    async def run():
        runtime = Runtime(_write_house(tmp_path, shadow=False), tmp_path / "state.json", clock=NearTickClock())
        runtime._queue = asyncio.Queue()
        loop = asyncio.get_running_loop()
        start = loop.time()
        assert await runtime._sleep_until_step(Mock()) == []
        assert loop.time() - start >= 0.01 - time.get_clock_info("monotonic").resolution

    asyncio.run(run())


def test_invalid_config_stays_idle_and_alerts(tmp_path):
    async def run():
        sink = MemorySink()
        runtime = Runtime(tmp_path / "missing.yaml", tmp_path / "state.json", sinks=sink)
        task = asyncio.create_task(runtime.run())
        try:
            await asyncio.sleep(0)
            assert runtime.config is None and runtime.link is None
            assert "DLS2 config could not load (FileNotFoundError)" in runtime.alerts
            assert not runtime.health()["stale"]
            assert any(row["labels"]["stream"] == "alert" for row in sink.records)
        finally:
            await runtime.stop()
            await asyncio.wait_for(task, 2)

    asyncio.run(run())


def test_shipped_template_location_placeholder_alerts_and_stays_idle(tmp_path):
    async def run():
        sink = MemorySink()
        runtime = Runtime(HOUSE, tmp_path / "state.json", sinks=sink)
        task = asyncio.create_task(runtime.run())
        try:
            await asyncio.sleep(0)
            assert runtime.config is None and runtime.link is None
            assert any("ConfigError" in a and "location" in a for a in runtime.alerts), runtime.alerts
            assert not runtime.health()["stale"]
        finally:
            await runtime.stop()
            await asyncio.wait_for(task, 2)

    asyncio.run(run())


def test_real_shadow_brain_drains_would_commands_without_sending(tmp_path):
    config = _write_house(tmp_path, shadow=True, name="shadow.yaml")

    class MiddayClock(Clock):
        @staticmethod
        def now():
            return datetime(2026, 12, 2, 17, tzinfo=UTC)

    async def run():
        logged = asyncio.Event()
        brains = []

        class Sink(MemorySink):
            def emit(self, labels, at, line):
                super().emit(labels, at, line)
                if labels["stream"] == "would":
                    logged.set()

        def brain_factory(cfg, *, state_path):
            brain = Brain(cfg, state_path=state_path)
            brains.append(brain)
            return brain

        sink = Sink()
        runtime = Runtime(config, tmp_path / "state.json", sinks=sink, brain_factory=brain_factory,
                          link_factory=Link, clock=MiddayClock())
        task = asyncio.create_task(runtime.run())
        try:
            await asyncio.sleep(0)
            runtime.submit(SceneEvent("Downstairs", "Max"))
            await asyncio.wait_for(logged.wait(), 2)
            assert not runtime.link.commands
            assert not brains[0].shadow_log and not brains[0].writer_log
            assert any(row["labels"]["stream"] == "would" and "transition=scene" in row["line"]
                       for row in sink.records)
        finally:
            await runtime.stop()
            await asyncio.wait_for(task, 2)

    asyncio.run(run())


def test_ten_failed_steps_close_the_link_and_wait_thirty_seconds_before_rebuild(tmp_path, monkeypatch):
    monkeypatch.setenv("DLS2_SHADOW_ONLY", "0")

    async def run():
        links = []
        attempts = 0
        cooling_down, release, recovered = asyncio.Event(), asyncio.Event(), asyncio.Event()
        real_wait_for = asyncio.wait_for

        class FailingBrain(Brain):
            def step(self, now, events):
                nonlocal attempts
                attempts += 1
                if len(links) == 1:
                    raise ValueError("simulated step fault")
                recovered.set()
                return super().step(now, events)

        def make_link(**kwargs):
            link = Link(**kwargs)
            links.append(link)
            return link

        async def yield_step(_brain):
            await asyncio.sleep(0)
            return []

        async def control_cooldown(awaitable, timeout):
            if timeout != 30:
                return await real_wait_for(awaitable, timeout)
            awaitable.close()
            cooling_down.set()
            await release.wait()
            raise TimeoutError

        runtime = Runtime(_write_house(tmp_path, shadow=False), tmp_path / "state.json", brain_factory=FailingBrain, link_factory=make_link)
        monkeypatch.setattr(runtime, "_sleep_until_step", yield_step)
        monkeypatch.setattr(asyncio, "wait_for", control_cooldown)
        task = asyncio.create_task(runtime.run())
        try:
            await real_wait_for(cooling_down.wait(), 1)
            assert attempts == 10 and len(links) == 1
            assert links[0].closed.is_set() and runtime.link is None
            release.set()
            await real_wait_for(recovered.wait(), 1)
            assert len(links) == 2
        finally:
            release.set()
            runtime.request_stop()
            await real_wait_for(task, 2)

    asyncio.run(run())


def test_wire_feedback_rate_logs_every_minute_and_resets(tmp_path, monkeypatch):
    async def run():
        sink = MemorySink()
        runtime = Runtime(_write_house(tmp_path, shadow=False), tmp_path / "state.json", sinks=sink)
        runtime.config = SimpleNamespace(watched_light_ids=[10], shadow=True)
        link = runtime._make_link()
        link._reader = asyncio.StreamReader()
        link._reader.feed_data(b"OK\nL 1 10 20 - - -\nL 2 10 20 - - -\nEND\n")
        ticks = asyncio.Queue()
        real_sleep = asyncio.sleep

        async def next_minute(seconds):
            assert seconds == 60
            await ticks.get()

        monkeypatch.setattr(asyncio, "sleep", next_minute)
        worker = asyncio.create_task(runtime._report_feedback_rate())
        try:
            for _ in range(4):
                await link._read()
            assert not sink.records
            ticks.put_nowait(None)
            await real_sleep(0)
            ticks.put_nowait(None)
            await real_sleep(0)
            assert [(r["labels"]["stream"], r["labels"]["mode"], r["line"]) for r in sink.records] == [
                ("link", "shadow", "l_lines_per_minute=2"),
                ("link", "shadow", "l_lines_per_minute=0"),
            ]
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    asyncio.run(run())


def test_brain_log_clears_arrival_outcomes_and_emits_once(house_config):
    rows = []
    log = BrainLog(house_config, lambda stream, at, line: rows.append((stream, at, line)))
    at = datetime(2026, 12, 2, 19, tzinfo=UTC)
    outcome = ArrivalOutcome(at, True, True, "protect-garage", "forced", "house_away", request_id="req-1")
    brain = Brain(house_config)
    brain.arrival_outcomes.append(outcome)

    drained1 = log.step(brain, at, sampled=False)
    drained2 = log.step(brain, at, sampled=False)

    assert drained1 == [outcome]
    assert drained2 == []
    assert brain.arrival_outcomes == []
    arrival_rows = [line for stream, _, line in rows if stream == "occupancy" and "event=arrival" in line]
    assert len(arrival_rows) == 1
    assert (
        arrival_rows[0]
        == "room=house event=arrival outcome=forced why=house_away reason=protect-garage only_when_away=1"
    )


def test_runtime_drains_arrivals_and_logs_event(tmp_path):
    config = _write_house(tmp_path, shadow=True, name="arrival.yaml")

    async def run():
        seen = []
        done = asyncio.Event()
        sink = MemorySink()

        def on_arrival(outcome):
            seen.append(outcome)
            done.set()

        runtime = Runtime(config, tmp_path / "state.json", sinks=sink, link_factory=Link, on_arrival=on_arrival)
        task = asyncio.create_task(runtime.run())
        try:
            await asyncio.sleep(0)
            runtime.submit(ArrivalTriggerEvent(only_when_away=False, reason="phone-shortcut", request_id="req-abc"))
            await asyncio.wait_for(done.wait(), 2)
            assert len(seen) == 1
            assert seen[0].request_id == "req-abc"
            assert seen[0].forced is True
            assert seen[0].outcome == "forced"
            assert seen[0].why == "always"
            arrival_logs = [
                row["line"] for row in sink.records
                if row["labels"]["stream"] == "occupancy" and "event=arrival" in row["line"]
            ]
            assert arrival_logs == [
                "room=house event=arrival outcome=forced why=always reason=phone-shortcut only_when_away=0"
            ]
        finally:
            await runtime.stop()
            await asyncio.wait_for(task, 2)

    asyncio.run(run())


@pytest.mark.parametrize("failing", ["send", "request_snap", "log"])
def test_runtime_delivers_arrival_outcome_when_work_after_the_brain_step_fails(tmp_path, failing):
    config = _write_house(tmp_path, shadow=True, name="arrival-after.yaml")

    async def run():
        seen = []
        armed = []
        delivered = asyncio.Event()

        def on_arrival(outcome):
            seen.append(outcome)
            delivered.set()

        class ArmingBrain(Brain):
            def step(self, now, events):
                commands = super().step(now, events)
                if any(isinstance(ev, ArrivalTriggerEvent) for ev in events):
                    armed.append(True)
                    self.snapshot_requested = failing == "request_snap"
                return commands

        class FailingLink(Link):
            def send(self, commands):
                if failing == "send" and armed:
                    raise RuntimeError("send failed")
                super().send(commands)

            def request_snap(self):
                if failing == "request_snap" and armed:
                    raise RuntimeError("snapshot request failed")
                super().request_snap()

        class FailingSink(MemorySink):
            def emit(self, labels, at, line):
                if failing == "log" and "event=arrival" in line:
                    raise RuntimeError("sink failed")
                super().emit(labels, at, line)

        runtime = Runtime(
            config, tmp_path / "state.json", sinks=FailingSink(), brain_factory=ArmingBrain,
            link_factory=FailingLink, on_arrival=on_arrival,
        )
        task = asyncio.create_task(runtime.run())
        try:
            await asyncio.sleep(0)
            runtime.submit(ArrivalTriggerEvent(only_when_away=False, reason="phone-shortcut", request_id="req-after"))
            await asyncio.wait_for(delivered.wait(), 3)
            assert [outcome.request_id for outcome in seen] == ["req-after"]
        finally:
            await runtime.stop()
            await asyncio.wait_for(task, 2)

    asyncio.run(run())


def test_runtime_step_exception_with_arrival_outcome(tmp_path):
    # Wait until the step that actually carries the ArrivalTriggerEvent, then raise after super().step.
    config = _write_house(tmp_path, shadow=True, name="arrival-err.yaml")

    async def run():
        seen = []
        failed = False
        second_done = asyncio.Event()
        brains = []
        sink = MemorySink()

        class RaiseOnceAfterArrivalBrain(Brain):
            def step(self, now, events):
                nonlocal failed
                cmds = super().step(now, events)
                if not failed and any(isinstance(ev, ArrivalTriggerEvent) for ev in events):
                    failed = True
                    raise RuntimeError("boom after arrival")
                if failed:
                    second_done.set()
                return cmds

        def brain_factory(cfg, *, state_path):
            brain = RaiseOnceAfterArrivalBrain(cfg, state_path=state_path)
            brains.append(brain)
            return brain

        runtime = Runtime(
            config, tmp_path / "state.json", sinks=sink, brain_factory=brain_factory,
            link_factory=Link, on_arrival=seen.append,
        )
        task = asyncio.create_task(runtime.run())
        try:
            await asyncio.sleep(0)
            runtime.submit(ArrivalTriggerEvent(only_when_away=False, reason="phone-shortcut", request_id="req-err"))
            await asyncio.wait_for(second_done.wait(), 3)
            assert brains[0].arrival_outcomes == []
            assert len(seen) == 1
            assert seen[0].request_id == "req-err"
            arrival_logs = [
                row["line"] for row in sink.records
                if row["labels"]["stream"] == "occupancy" and "event=arrival" in row["line"]
            ]
            assert len(arrival_logs) == 1
        finally:
            await runtime.stop()
            await asyncio.wait_for(task, 2)

    asyncio.run(run())


def test_runtime_step_exception_before_arrival_block_emits_no_outcome(tmp_path):
    config = _write_house(tmp_path, shadow=True, name="arrival-pre-err.yaml")

    async def run():
        seen = []
        failed = False
        second_done = asyncio.Event()
        sink = MemorySink()

        class RaiseBeforeArrivalBrain(Brain):
            def step(self, now, events):
                nonlocal failed
                if not failed and any(isinstance(ev, ArrivalTriggerEvent) for ev in events):
                    failed = True
                    raise RuntimeError("boom before arrival")
                if failed:
                    second_done.set()
                return super().step(now, events)

        runtime = Runtime(
            config, tmp_path / "state.json", sinks=sink, brain_factory=RaiseBeforeArrivalBrain,
            link_factory=Link, on_arrival=seen.append,
        )
        task = asyncio.create_task(runtime.run())
        try:
            await asyncio.sleep(0)
            runtime.submit(ArrivalTriggerEvent(only_when_away=False, reason="phone-shortcut", request_id="req-pre"))
            await asyncio.wait_for(second_done.wait(), 3)
            assert seen == []
            assert not any(
                row["labels"]["stream"] == "occupancy" and "event=arrival" in row["line"]
                for row in sink.records
            )
        finally:
            await runtime.stop()
            await asyncio.wait_for(task, 2)

    asyncio.run(run())
