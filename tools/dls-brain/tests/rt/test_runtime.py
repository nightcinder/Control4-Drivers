import asyncio
from datetime import UTC, datetime
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from dls.brain import AutomationEvent, Brain, PhoneEvent, SceneEvent, SensorEvent, SensorLinkEvent
from dls2rt.runtime import Clock, Runtime, ShadowRequiredError
from dls2rt.shadowlog import MemorySink

HOUSE = Path(__file__).resolve().parents[2] / "config" / "house.yaml"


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
    config = tmp_path / "house.yaml"
    config.write_text(HOUSE.read_text().replace("shadow: false", f"shadow: {str(shadow).lower()}"))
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

        runtime = Runtime(HOUSE, tmp_path / "state.json", brain_factory=RecordingBrain,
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
    runtime = Runtime(HOUSE, state, link_factory=link_factory, brain_factory=brain_factory)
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
        runtime = Runtime(HOUSE, tmp_path / "state.json", clock=NearTickClock())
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


def test_real_shadow_brain_drains_would_commands_without_sending(tmp_path):
    config = tmp_path / "shadow.yaml"
    config.write_text(HOUSE.read_text().replace("shadow: false", "shadow: true"))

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

        runtime = Runtime(HOUSE, tmp_path / "state.json", brain_factory=FailingBrain, link_factory=make_link)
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
        runtime = Runtime(HOUSE, tmp_path / "state.json", sinks=sink)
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
