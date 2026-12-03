import asyncio
from datetime import UTC, datetime, timedelta
from queue import Queue

from dls2rt.alerts import KumaPush, Mailrise
from dls2rt.shadowlog import LokiSink, logfmt


def test_loki_ring_retries_with_event_time_and_low_cardinality_labels():
    async def run():
        attempts = []
        sink = None

        async def post(method, url, *, json):
            attempts.append(json)
            if len(attempts) == 1:
                raise OSError("temporary failure")
            if len(attempts) == 2:
                sink.emit("sensor", now + timedelta(seconds=2), "sensor=later")

        now = datetime(2026, 1, 1, tzinfo=UTC)
        sink = LokiSink("https://logs.example/loki/api/v1/push", http=post, capacity=2)
        sink.emit("sensor", now, "sensor=dropped")
        sink.emit("sensor", now, "sensor=kept")
        sink.emit("would", now + timedelta(seconds=1), logfmt(room="Guest Room", light=42))
        await sink.flush()
        assert sink.dropped == 1 and len(sink.buffer) == 2
        await sink.flush()
        assert attempts[0] == attempts[1]
        assert len(sink.buffer) == 1
        labels, values = attempts[1]["streams"][0].values()
        assert labels == {"job": "dls2", "mode": "shadow", "stream": "sensor"}
        assert values == [["1767225600000000000", "sensor=kept"]]
        assert attempts[1]["streams"][1]["values"][0][1] == 'room="Guest Room" light=42'
        await sink.flush()
        assert not sink.buffer

    asyncio.run(run())


def test_kuma_heartbeat_and_edges():
    async def run():
        calls = []

        async def get(method, url, *, params):
            calls.append((method, params))

        kuma = KumaPush("https://kuma.example/push", get)
        for t, alerts in [(0, set()), (1, {"B", "A"}), (2, {"A"}), (61, {"A"}), (62, set()), (122, set())]:
            await kuma.update(alerts, t)
        assert calls == [
            ("GET", {"status": status, "msg": msg})
            for status, msg in [("up", "OK"), ("down", "A; B"), ("down", "A"), ("up", "OK"), ("up", "OK")]
        ]

    asyncio.run(run())


def test_mailrise_delivers_each_edge():
    messages = Queue()
    mailrise = Mailrise(lambda subject, body: messages.put(body))
    mailrise.change("Laundry sensor lost", True)
    mailrise.change("Laundry sensor lost", False)
    assert messages.get(timeout=2) == "Laundry sensor lost"
    assert messages.get(timeout=2) == "Laundry sensor back"
