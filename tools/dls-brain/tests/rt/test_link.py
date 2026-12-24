import asyncio
from datetime import UTC, datetime
from secrets import token_urlsafe

import pytest

from dls.brain import AckEvent, AutomationEvent, Brain, LinkDownEvent, RangeEvent, SceneEvent, SnapEvent
from dls.curve import HOME_TZ
from dls.sender import Command
from dls.state import LightReport, PersistedState
from dls2rt.link import ActuatorLink, ActuatorMonitor, LinkTimings, UNSTABLE_LEVELS, parse_line, watch_lines

NOW = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize("reboot_levels,unstable", [
    ([(25, 50), (25, 50)], False),
    ([(25, 0), (25, 50), (25, 50)], False),
    ([(25, None), (25, None), (25, 50)], True),
])
def test_reboot_reconciles_only_after_matching_complete_levels_or_three_tries(reboot_levels, unstable):
    async def run():
        connection = 0
        snapshots = []
        published = asyncio.Queue()
        wire_count = 0
        events = []

        def on_event(event):
            events.append(event)
            if isinstance(event, SnapEvent):
                published.put_nowait((wire_count, event))

        async def peer(reader, writer):
            nonlocal connection, wire_count
            connection += 1
            initial = connection == 1
            levels = iter([(40, 45)] if initial else reboot_levels)
            sequence = 0
            try:
                async for raw in reader:
                    line = raw.decode().strip()
                    if line.startswith("AUTH "):
                        writer.write(f"OK 1 boot-{connection}\nA on\n".encode())
                    elif line.startswith("WATCH "):
                        writer.write(b"L 1 10 0 - - -\nOK\n")
                        sequence = 1
                    elif line == "SNAP":
                        for lid, level in zip((10, 11), next(levels)):
                            if level is not None:
                                sequence += 1
                                writer.write(f"L {sequence} {lid} {level} - - -\n".encode())
                        wire_count += 1
                        snapshots.append(asyncio.get_running_loop().time())
                        writer.write(b"END\n")
                        if initial:
                            await writer.drain()
                            return
                    elif line == "PING":
                        writer.write(b"PONG on\n")
                    await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        async with await asyncio.start_server(peer, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            link = ActuatorLink("127.0.0.1", port, token_urlsafe(), watch_ids=[10, 11], on_event=on_event,
                                shadow=True, timings=LinkTimings(backoff_s=(0.01,)))
            task = asyncio.create_task(link.run())
            try:
                first_count, first = await asyncio.wait_for(published.get(), 1)
                final_count, final = await asyncio.wait_for(published.get(), 5)
                assert first_count == 1 and first.reconcile
                assert final_count == 1 + len(reboot_levels) and final.reconcile
                assert [report.level for report in final.reports] == list(reboot_levels[-1])
                assert (UNSTABLE_LEVELS in link.alerts) is unstable
                assert all(new - old >= 0.9 for old, new in zip(snapshots[1:], snapshots[2:]))
                assert [type(ev) for ev in events[events.index(first):]] == [
                    SnapEvent, LinkDownEvent, AutomationEvent, SnapEvent,
                ]
            finally:
                await link.stop()
                await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())


def test_parser_and_watch_limits():
    number, event = parse_line("L 9 10 43 - 2700 0", NOW)
    assert number == 9 and event.report.is_lifx and event.report.target is None
    assert event.report.reported_at == NOW
    assert parse_line("L 10 11 - - - -", NOW)[1].report.level is None
    assert not parse_line("L 10 11 - - - -", NOW)[1].report.is_lifx
    assert parse_line("ERR 3 BUSY", NOW) == (None, AckEvent(3, False, "BUSY"))
    assert parse_line("S 8 Floor Evening", NOW) == (8, SceneEvent("Floor", "Evening"))
    assert parse_line("R 2 2700 6500", NOW) == (None, RangeEvent(2, 2700, 6500))
    assert parse_line("ERR", NOW) == (None, None)
    assert not hasattr(ActuatorMonitor, "send")
    for ids in (range(1, 120), range(9007199254740800, 9007199254740900)):
        lines = list(watch_lines(ids))
        assert [line.split()[0] for line in lines] == ["WATCH"] + ["WATCH+"] * (len(lines) - 1)
        batches = [line.split(" ", 1)[1].split(",") for line in lines]
        assert all(len(line.encode()) <= 200 for line in lines)
        assert all(len(batch) <= 40 for batch in batches)
        assert [int(i) for batch in batches for i in batch] == list(ids)


def test_socket_handshake_gap_snapshot_ack_and_shadow_guard():
    async def run(shadow):
        events, lines, alerts = [], [], []
        ready = asyncio.Event()
        reconciled = asyncio.Event()
        credential = token_urlsafe(12)

        def receive(event):
            events.append(event)
            if isinstance(event, SnapEvent):
                (ready if event.reconcile else reconciled).set()

        async def server(reader, writer):
            snaps = 0
            try:
                while wire := await reader.readline():
                    line = wire.decode().strip()
                    lines.append(line.split()[0])
                    if line == f"AUTH {credential} 1":
                        writer.write(b"OK 0.3.0 boot\r\n\nA ")
                        await writer.drain()
                        await asyncio.sleep(0)
                        writer.write(b"on\n")
                    elif line.startswith("WATCH+"):
                        writer.write(b"OK\nL 1 10 99 - - -\n")
                    elif line.startswith("WATCH"):
                        writer.write(b"OK\n")
                    elif line == "SNAP":
                        snaps += 1
                        if snaps == 1:
                            writer.write(b"L 2 10 0 - - -\nR 10 2700 6500\nEND\nS 4 Floor Evening\n")
                        else:
                            writer.write(b"L 5 10 5 - - -\nEND\n")
                    elif line.startswith("SET"):
                        writer.write(b"OK 3\n")
                    else:
                        writer.write(b"PONG on\n")
                    await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        async with await asyncio.start_server(server, "127.0.0.1", 0) as sock:
            link = ActuatorLink("127.0.0.1", sock.sockets[0].getsockname()[1], credential,
                                on_event=receive, shadow=shadow, watch_ids=range(10, 53),
                                on_alert=lambda message, active: alerts.append((message, active)))
            task = asyncio.create_task(link.run())
            try:
                await asyncio.wait_for(ready.wait(), 2)
                await asyncio.wait_for(reconciled.wait(), 2)
                link.send([Command("SET", 3, 10, 5, 1000, "walk_in", True, NOW)])
                await asyncio.sleep(0.02)
                assert lines[:5] == ["AUTH", "WATCH", "WATCH+", "SNAP", "SNAP"]
                assert events[0] == AutomationEvent(True)
                snaps = [ev for ev in events if isinstance(ev, SnapEvent)]
                assert [ev.reconcile for ev in snaps] == [True, False]
                assert [report.level for report in snaps[0].reports] == [0]
                if shadow:
                    assert "SET" not in lines and "CCT" not in lines
                    assert any("shadow blocked" in message for message, active in alerts if active)
                else:
                    assert lines[-1] == "SET"
                    assert events[-1] == AckEvent(3, True)
            finally:
                await link.stop()
                await asyncio.gather(task, return_exceptions=True)
            assert sum(isinstance(ev, LinkDownEvent) for ev in events) == 1

    asyncio.run(run(False))
    asyncio.run(run(True))


def test_backoff_after_refused_auth_and_oversize():
    async def run():
        events, logs, alerts = [], [], []
        attempts = 0
        finished = asyncio.Event()

        def log(message):
            logs.append(message)
            if attempts >= 3 and message.startswith("Actuator reconnect"):
                finished.set()

        async def server(reader, writer):
            nonlocal attempts
            attempts += 1
            await reader.readline()
            if attempts == 1:
                writer.write(b"ERR AUTH\n")
            elif attempts == 2:
                writer.write(b"X" * 201 + b"\n")
            else:
                writer.write(b"OK version boot\nA on\n")
                await writer.drain()
                assert await reader.readline() == b"SNAP\n"
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        async with await asyncio.start_server(server, "127.0.0.1", 0) as sock:
            link = ActuatorLink(
                "127.0.0.1", sock.sockets[0].getsockname()[1], token_urlsafe(12), on_event=events.append,
                watch_ids=(), shadow=True, timings=LinkTimings(backoff_s=(0.01, 0.02), unreachable_alert_s=0.015),
                log=log, on_alert=lambda message, active: alerts.append((message, active)),
            )
            task = asyncio.create_task(link.run())
            try:
                await asyncio.wait_for(finished.wait(), 2)
            finally:
                await link.stop()
                await asyncio.gather(task, return_exceptions=True)
        assert events == []
        backoffs = [line for line in logs if "reconnect" in line]
        assert backoffs[:2] == ["Actuator reconnect in 0.01 s", "Actuator reconnect in 0.02 s"]
        assert all(line == backoffs[1] for line in backoffs[2:])
        assert ("actuator refused AUTH", True) in alerts
        assert ("DLS2 actuator unreachable", True) in alerts
        assert any("line exceeds 200 bytes" in line for line in logs)

    asyncio.run(run())


def test_pong_recovers_a_missed_automation_change_then_times_out():
    async def run():
        events, logs = [], []
        ended = asyncio.Event()
        pings = 0

        def receive(event):
            events.append(event)
            if isinstance(event, LinkDownEvent):
                ended.set()

        async def server(reader, writer):
            nonlocal pings
            try:
                while wire := await reader.readline():
                    if wire.startswith(b"AUTH "):
                        writer.write(b"OK 0.3.0 boot\nA off\n")
                    elif wire == b"SNAP\n":
                        writer.write(b"END\n")
                    elif wire == b"PING\n":
                        pings += 1
                        if pings == 1:
                            writer.write(b"PONG on\n")
                    await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        async with await asyncio.start_server(server, "127.0.0.1", 0) as sock:
            link = ActuatorLink(
                "127.0.0.1", sock.sockets[0].getsockname()[1], token_urlsafe(12), on_event=receive,
                watch_ids=(), shadow=True, timings=LinkTimings(ping_s=0.01, pong_timeout_s=0.015, snap_s=1),
                log=logs.append,
            )
            task = asyncio.create_task(link.run())
            try:
                await asyncio.wait_for(ended.wait(), 2)
            finally:
                await link.stop()
                await asyncio.gather(task, return_exceptions=True)
        assert events == [AutomationEvent(False), SnapEvent([]), AutomationEvent(True), LinkDownEvent()]
        assert pings == 2
        assert any("PONG timeout" in line for line in logs)

    asyncio.run(run())


def test_watch_feedback_after_a_restart_with_curtains_keeps_a_lost_scene_off(house_config):
    """CWATCH is answered after the WATCH feedback, so those L lines are read before the reconcile SNAP is sent."""
    at = datetime(2026, 12, 2, 18, tzinfo=HOME_TZ)
    lamp = 480
    before = Brain(house_config)
    before.step(at, [SnapEvent([LightReport(lamp, 50, None, None, None, False, at)])])
    before.step(at, [SceneEvent("Downstairs", "Off")])  # never sent: the lamp stays at 50
    assert (before.state.overrides[lamp].kind, before.state.overrides[lamp].level) == ("scene", 0)

    async def run():
        events, published = [], asyncio.Event()

        def on_event(event):
            events.append(event)
            if isinstance(event, SnapEvent):
                published.set()

        async def peer(reader, writer):
            try:
                async for raw in reader:
                    line = raw.decode().strip()
                    if line.startswith("AUTH "):
                        writer.write(b"OK version boot\nA on\n")
                    elif line == "PING":
                        writer.write(b"C on\nPONG on\n")
                    elif line.startswith("WATCH "):
                        writer.write(f"OK\nL 1 {lamp} 50 - - -\n".encode())
                    elif line.startswith("CWATCH "):
                        writer.write(b"OK\n")
                    elif line == "SNAP":
                        writer.write(f"L 2 {lamp} 50 - - -\nEND\n".encode())
                    await writer.drain()
            finally:
                writer.close()

        async with await asyncio.start_server(peer, "127.0.0.1", 0) as server:
            link = ActuatorLink("127.0.0.1", server.sockets[0].getsockname()[1], token_urlsafe(8),
                                on_event=on_event, shadow=False, watch_ids=[lamp], curtain_ids={900: "blind"})
            task = asyncio.create_task(link.run())
            try:
                await asyncio.wait_for(published.wait(), 2)
            finally:
                await link.stop()
                await asyncio.gather(task, return_exceptions=True)
        return events

    after = Brain(house_config, PersistedState.from_dict(before.state.to_dict()))
    after.step(at, asyncio.run(run()))
    hold = after.state.overrides[lamp]
    assert (hold.kind, hold.level) == ("scene", 0)
