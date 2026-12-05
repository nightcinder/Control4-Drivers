"""J28, J29 and J31 through Runtime.run with a scripted actuator and clock."""

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, timedelta
from itertools import count
from types import SimpleNamespace

import pytest

import judge_night_harness as H
from dls import brain as api
from dls2rt import runtime as rt
from dls2rt.shadowlog import MemorySink
from judge_rt.rt_support import FakeLink, logfmt
from test_curtains import CURTAIN, CURTAIN_ID, _config, _house, _report, _signature, _switch, _weather


TOKEN = "fixture-token"


class ScriptedActuator:
    """The actuator end of an in-memory stream. The production link owns the other end."""

    def __init__(self, switch, numbers, *, vacation=None, refuse_cwatch=False, levels=None):
        self.switch = switch
        self.numbers = numbers
        self.vacation = vacation
        self.refuse_cwatch = refuse_cwatch
        self.levels = dict(levels or {})
        self.watched_lights = set()
        self.watched_curtains = set()
        self.reader = asyncio.StreamReader()
        self.lines = []
        self.commands = asyncio.Queue()
        self.closed = False

    def send(self, line):
        self.reader.feed_data(f"{line}\n".encode("ascii"))

    def report(self, level, curtain_id=CURTAIN_ID):
        self.send(f"CL {next(self.numbers)} {curtain_id} {level}")

    def light_report(self, lid):
        self.send(f"L {next(self.numbers)} {lid} {self.levels.get(lid, 0)} - - -")

    def write(self, data):
        for line in data.decode("ascii").splitlines():
            self.lines.append(line)
            verb = line.partition(" ")[0]
            if verb == "AUTH":
                assert line == f"AUTH {TOKEN} 1"
                self.send("OK fixture 1767225600")
                self.send("A on")
                if self.switch is not None:
                    self.send(f"C {self.switch}")
                if self.vacation is not None:
                    self.send(f"V {self.vacation}")
            elif verb in ("WATCH", "WATCH+"):
                ids = {int(item) for item in line.split()[1].split(",")}
                self.watched_lights = ids if verb == "WATCH" else self.watched_lights | ids
                self.send("OK")
                for lid in sorted(ids):
                    self.light_report(lid)
            elif verb == "CWATCH":
                self.send("ERR" if self.refuse_cwatch else "OK")
                if not self.refuse_cwatch:
                    self.watched_curtains = {int(item) for item in line.split()[1].split(",")}
                    for cid in sorted(self.watched_curtains):
                        self.report(25, cid)
            elif verb == "SNAP":
                for lid in sorted(self.watched_lights):
                    self.light_report(lid)
                for cid in sorted(self.watched_curtains):
                    self.report(37, cid)
                self.send("END")
            elif verb == "PING":
                self.send("PONG on")
            elif verb == "CUR":
                self.commands.put_nowait(line)
            elif verb == "SET":
                _, seq, lid, level, *_ = line.split()
                self.levels[int(lid)] = int(level)
                self.send(f"OK {seq}")
                self.light_report(int(lid))

    def close(self):
        if not self.closed:
            self.closed = True
            self.reader.feed_eof()

    def is_closing(self):
        return self.closed

    async def wait_closed(self):
        pass

    async def drain(self):
        pass

    async def command(self, target):
        try:
            line = await asyncio.wait_for(self.commands.get(), 2)
        except TimeoutError:
            raise AssertionError(f"no CUR for {target} reached the actuator: {self.lines}") from None
        verb, seq, device, level = line.split()
        assert (verb, device, level) == ("CUR", str(CURTAIN_ID), str(target)), line
        return int(seq)


class RuntimeScript:
    def __init__(self, tmp_path, monkeypatch, *, initial_weather=True, link_factory=None,
                 config_path=None, config=None, at=None, home=True):
        self.now = (at or H.clock(14)).astimezone(UTC)
        self.sink = MemorySink()
        self.ticks = asyncio.Queue()
        self.commands = []
        self.peers = asyncio.Queue()
        self.numbers = count(1)
        self.initial_weather = initial_weather
        self.home = home
        self.fence_number = count(1)

        class ObservedBrain(api.Brain):
            def step(brain, at, events):
                commands = super().step(at, events)
                self.commands.extend(commands)
                self.ticks.put_nowait((brain, tuple(events), tuple(commands)))
                return commands

        async def connect(*args, **kwargs):
            peer = await self.peers.get()
            return peer.reader, peer

        monkeypatch.setenv("DLS2_SHADOW_ONLY", "0")
        monkeypatch.setenv("DLS2_TOKEN", TOKEN)
        if config_path is None:
            monkeypatch.setattr(rt, "load_config", lambda _: config or _config(_house()))
        monkeypatch.setattr(rt.weather, "fetch", lambda _: None)
        monkeypatch.setattr(asyncio, "open_connection", connect)
        clock = SimpleNamespace(now=lambda: self.now, monotonic=lambda: self.now.timestamp())
        self.runtime = rt.Runtime(config_path or tmp_path / "house.yaml", tmp_path / "state.json", clock=clock,
                                  sinks=self.sink, brain_factory=ObservedBrain, link_factory=link_factory)

    def peer(self, switch="on", **settings):
        peer = ScriptedActuator(switch, self.numbers, **settings)
        self.peers.put_nowait(peer)
        return peer

    @asynccontextmanager
    async def run(self):
        self.runtime.phone("phone", self.home)
        if self.initial_weather:
            self.runtime.submit(_weather(self.now, 100))
        task = asyncio.create_task(self.runtime.run())
        try:
            yield
        finally:
            self.runtime.request_stop()
            await asyncio.wait_for(task, 3)

    async def until(self, event_type, *, matching=lambda event: True):
        async with asyncio.timeout(7):
            while True:
                brain, events, commands = await self.ticks.get()
                if any(isinstance(event, event_type) and matching(event) for event in events):
                    return brain, commands

    async def fence(self, peer):
        """Observe a scene marker to flush preceding wire lines through the same brain."""
        name = f"marker{next(self.fence_number)}"
        peer.send(f"S {next(self.numbers)} Judge {name}")
        return await self.until(api.SceneEvent, matching=lambda event: event.scene_name == name)

    def curtain_rows(self):
        return [logfmt(row["line"]) for row in self.sink.records if row["labels"]["stream"] == "curtain"]

    def unwired_logs(self):
        return [row["line"] for row in self.sink.records
                if "curtain" in row["line"].lower() and "not sent" in row["line"].lower()]


def test_j33_curtain_no_weather_rebuild_retains_reading_and_glare(tmp_path, monkeypatch):
    async def scenario():
        links = []
        break_link = asyncio.Event()

        class RebuildLink(FakeLink):
            def send(self, commands):
                super().send(commands)
                for cmd in commands:
                    if self is links[0] and cmd.kind == "OPEN":
                        self.on_event(api.CurtainSentEvent(cmd.seq))
                        self.on_event(_report(100))

            async def run(self):
                self.on_event(api.AutomationEvent(True))
                self.on_event(_switch(True))
                self.on_event(_report(37))
                self.on_event(api.SnapEvent([]))
                if self is links[0]:
                    await break_link.wait()
                    raise ConnectionError("scripted actuator worker failure")
                await super().run()

        def link_factory(*, watch_ids, on_event, shadow, **_):
            link = RebuildLink(watch_ids=watch_ids, on_event=on_event, shadow=shadow)
            links.append(link)
            return link

        real_wait_for = asyncio.wait_for

        async def skip_rebuild_delay(awaitable, timeout):
            if timeout == 30:
                awaitable.close()
                raise TimeoutError
            return await real_wait_for(awaitable, timeout)

        script = RuntimeScript(tmp_path, monkeypatch, initial_weather=False, link_factory=link_factory)
        monkeypatch.setattr(asyncio, "wait_for", skip_rebuild_delay)
        async with script.run():
            original, _ = await script.until(api.SnapEvent)
            before_weather = list(links[0].sent)
            if before_weather:
                await script.until(api.CurtainSentEvent)
            script.now = H.clock(15, 30).astimezone(UTC)
            script.runtime.submit(_weather(script.now, 800))
            await script.until(api.OutdoorEstimateEvent)
            after_weather = links[0].sent[len(before_weather):]
            # In the hysteresis band, this reading can sustain an existing trip only.
            script.now += timedelta(seconds=1)
            script.runtime.submit(_weather(script.now, 410))
            await script.until(api.OutdoorEstimateEvent)
            # The receipted state is still OPEN, so rebuild must calculate GLARE again.
            script.now += timedelta(seconds=1)
            break_link.set()
            script.runtime.phone("phone", True)
            log_start = len(script.sink.records)
            rebuilt, _ = await script.until(api.SnapEvent)
            assert rebuilt is not original and len(links) == 2
            assert [_signature(cmd) for cmd in before_weather] == [("OPEN", None)]
            assert [_signature(cmd) for cmd in after_weather] == [("SET_POSITION", 25)]
            assert [_signature(cmd) for cmd in links[1].sent] == [("SET_POSITION", 25)]
            readings = [logfmt(row["line"]) for row in script.sink.records[log_start:]
                        if row["labels"]["stream"] == "curtain"]
            assert any(row.get("event") == "reading" and row.get("curtain") == CURTAIN
                       and float(row.get("dni", "nan")) == 410 for row in readings)

    asyncio.run(scenario())


def test_j31_brain_curtain_link_capable_sessions(tmp_path, monkeypatch):
    async def scenario():
        script = RuntimeScript(tmp_path, monkeypatch)
        first = script.peer()
        async with script.run():
            await script.until(api.SnapEvent)
            assert [line for line in first.lines if line.startswith("CWATCH ")] == [f"CWATCH {CURTAIN_ID}"], (
                f"capable actuator never received its curtain watch: {first.lines}"
            )
            opened = await first.command("OPEN")
            first.send(f"OK {opened}")
            await script.until(api.CurtainSentEvent, matching=lambda receipt: receipt.seq == opened)
            script.now += timedelta(minutes=1)
            await script.fence(first)
            assert any(row.get("curtain") == CURTAIN and row.get("level") == "37"
                       for row in script.curtain_rows()), "SNAP's curtain level did not reach the brain"

            first.report(42)
            script.now += timedelta(minutes=1)
            await script.fence(first)
            assert any(row.get("curtain") == CURTAIN and row.get("level") == "42"
                       for row in script.curtain_rows()), "an unsolicited CL did not reach the brain"
            assert first.lines.count("SNAP") == 1, "a valid CL created a gap in the shared sequence"

            first.send("C off")
            await script.until(api.CurtainAutomationEvent, matching=lambda event: not event.enabled)
            script.now = H.clock(15, 30).astimezone(UTC)
            script.runtime.submit(_weather(script.now, 800))
            _, commands = await script.until(api.OutdoorEstimateEvent)
            assert not commands and first.commands.empty(), "C off allowed a curtain command"
            first.send("C on")
            glare = await first.command(25)
            first.send(f"OK {glare}")
            await script.until(api.CurtainSentEvent, matching=lambda receipt: receipt.seq == glare)

            script.now = H.clock(17, 30).astimezone(UTC)
            script.runtime.submit(_weather(script.now, 100))
            interrupted = await first.command("CLOSE")
            second = script.peer()
            first.close()  # The CUR is outstanding. The old peer will never receipt it.
            await script.until(api.LinkDownEvent)
            await script.until(api.SnapEvent, matching=lambda event: event.reconcile)
            assert [line for line in second.lines if line.startswith("CWATCH ")] == [f"CWATCH {CURTAIN_ID}"]
            assert await second.command("CLOSE") != interrupted, "old CUR seq was replayed onto the new session"
            await script.fence(second)
            assert second.commands.empty(), "reconnect sent more than one replacement CUR"

    asyncio.run(scenario())


def test_j31_brain_curtain_link_legacy_sessions(tmp_path, monkeypatch):
    async def scenario():
        script = RuntimeScript(tmp_path, monkeypatch)
        first = script.peer(switch=None)
        async with script.run():
            await script.until(api.SnapEvent)
            await script.fence(first)
            first_notices = script.unwired_logs()
            second = script.peer(switch=None)
            first.close()
            await script.until(api.LinkDownEvent)
            await script.until(api.SnapEvent)
            await script.fence(second)
            for peer in (first, second):
                assert not [line for line in peer.lines if line.startswith(("CWATCH ", "CUR "))], peer.lines
            assert not script.commands, "the brain returned a command with curtains unwired"
            assert not script.runtime.link.alerts and not script.runtime.alerts
            notices = script.unwired_logs()
            assert (len(first_notices), len(notices)) == (1, 2), (
                f"expected one unwired diagnostic per session, got {first_notices} then {notices}"
            )

    asyncio.run(scenario())


@pytest.mark.parametrize("fault,reason", [
    ("no-id", "no Control4 id"), ("watch-refused", "refused CWATCH"), ("legacy", "no C line"),
])
def test_j34_curtain_no_alerts_unwired(tmp_path, monkeypatch, fault, reason):
    async def scenario():
        doc = _house()
        if fault == "no-id":
            doc["curtains"][CURTAIN].pop("id")
        script = RuntimeScript(tmp_path, monkeypatch, config=_config(doc))
        peer = script.peer(switch=None if fault == "legacy" else "on", refuse_cwatch=fault == "watch-refused")
        async with script.run():
            await script.until(api.SnapEvent)
            await script.fence(peer)
            await script.fence(peer)
            assert not [line for line in peer.lines if line.startswith("CUR ")]
            watches = [line for line in peer.lines if line.startswith("CWATCH ")]
            assert watches == ([f"CWATCH {CURTAIN_ID}"] if fault == "watch-refused" else [])
            assert not script.runtime.link.alerts and not script.runtime.alerts
            notices = [row["line"] for row in script.sink.records if reason.lower() in row["line"].lower()]
            assert len(notices) == 1 and CURTAIN in notices[0], notices

    asyncio.run(scenario())


def test_j29_curtain_gate_and_receipts_refused_command(tmp_path, monkeypatch):
    async def scenario():
        script = RuntimeScript(tmp_path, monkeypatch)
        peer = script.peer()
        async with script.run():
            await script.until(api.SnapEvent)
            original = await peer.command("OPEN")
            peer.send(f"ERR {original} COFF")
            await script.fence(peer)
            script.now += timedelta(seconds=1)
            script.runtime.submit(_weather(script.now, 100))
            assert await peer.command("OPEN") != original, "ERR did not clear the pending command"

    asyncio.run(scenario())


@pytest.mark.parametrize("level", ["120", "-5", "x"])
def test_j29_curtain_gate_and_receipts_invalid_cl(tmp_path, monkeypatch, level):
    async def scenario():
        script = RuntimeScript(tmp_path, monkeypatch)
        peer = script.peer()
        async with script.run():
            await script.until(api.SnapEvent)
            script.now += timedelta(minutes=2)
            start = len(script.curtain_rows())
            peer.report(level)
            await script.fence(peer)
            rows = script.curtain_rows()[start:]
            assert any(any(word in str(row).lower() for word in ("invalid", "ignored", "range"))
                       for row in rows), f"CL {level} was not logged as invalid: {rows}"
            assert not any(row.get("event") == "hand_move" for row in rows), rows
            readings = [row for row in rows if row.get("event") == "reading" and row.get("curtain") == CURTAIN]
            assert readings and readings[-1].get("level") == "37", "invalid CL replaced the SNAP baseline"

            opened = await peer.command("OPEN")
            peer.send(f"OK {opened}")
            await script.until(api.CurtainSentEvent, matching=lambda receipt: receipt.seq == opened)
            script.now = H.clock(15, 30).astimezone(UTC)
            script.runtime.submit(_weather(script.now, 800))
            await peer.command(25)  # Invalid feedback must not hold the curtain open.

    asyncio.run(scenario())
