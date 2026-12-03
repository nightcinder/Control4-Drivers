import asyncio
from datetime import UTC, datetime
from secrets import token_urlsafe

from dls.brain import AckEvent, AutomationEvent, LinkDownEvent, RangeEvent, SceneEvent, SnapEvent
from dls.sender import Command
from dls2rt.link import ActuatorLink, ActuatorMonitor, LinkTimings, parse_line, watch_lines

NOW = datetime(2026, 1, 1, tzinfo=UTC)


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
