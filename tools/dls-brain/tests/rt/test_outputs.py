import asyncio
from datetime import UTC, datetime, timedelta
import json
from queue import Queue
import sys
from urllib.parse import parse_qsl, urlsplit

import pytest

from dls2rt.alerts import HTTPStatusError, KumaPush, Mailrise
from dls2rt.shadowlog import LokiSink, logfmt
from shadow import fetch


def test_loki_ring_retries_with_event_time_and_low_cardinality_labels():
    async def run():
        attempts = []
        sink = None

        async def post(method, url, *, json):
            attempts.append(json)
            if len(attempts) == 1:
                raise OSError("temporary failure")
            if len(attempts) == 2:
                emit("sensor", now + timedelta(seconds=2), "sensor=later")

        def emit(stream, at, line):
            sink.emit({"job": "dls2", "mode": "shadow", "stream": stream}, at, line)

        now = datetime(2026, 1, 1, tzinfo=UTC)
        sink = LokiSink("https://logs.example/loki/api/v1/push", http=post, capacity=2)
        emit("sensor", now, "sensor=dropped")
        emit("sensor", now, "sensor=kept")
        emit("would", now + timedelta(seconds=1), logfmt(room="Guest Room", light=42))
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
    calls = []
    kuma = KumaPush("https://kuma.example/push", http=calls.append)
    for t, alerts in [(0, set()), (1, {"B", "A"}), (2, {"A"}), (61, {"A"}), (62, set()), (122, set())]:
        kuma.report(alerts, t)
    assert [dict(parse_qsl(urlsplit(url).query)) for url in calls] == [
        {"status": status, "msg": msg}
        for status, msg in [("up", "OK"), ("down", "A; B"), ("down", "A"), ("up", "OK"), ("up", "OK")]
    ]


def test_shadow_export_emits_judge_trace_format(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["fetch", "--url", "https://logs.example",
                                     "--start", "2026-01-01T00:00:00Z", "--end", "2026-01-01T00:00:01Z"])
    monkeypatch.setattr(fetch, "query", lambda *_: [
        {"ts": "1767225600123456789", "labels": {"mode": "shadow"}, "stream": "would", "line": "light=42"},
    ])
    fetch.main()
    assert json.loads(capsys.readouterr().out) == {
        "ts": "2026-01-01T00:00:00.123456789+00:00", "mode": "shadow", "stream": "would", "line": "light=42",
    }


@pytest.mark.parametrize(("status", "discarded"), [(400, True), (499, True), (429, False), (503, False)])
def test_loki_http_error_discards_only_permanently_rejected_batches(status, discarded):
    async def run():
        now = datetime(2026, 1, 1, tzinfo=UTC)
        labels = {"stream": "sensor"}
        attempts = []

        async def post(method, url, *, json):
            attempts.append([line for _, line in json["streams"][0]["values"]])
            if len(attempts) == 1:
                sink.emit(labels, now, "arrived during push")
                raise HTTPStatusError(status)

        sink = LokiSink("https://logs.example", http=post)
        sink.emit(labels, now, "first batch")
        await sink.flush()
        assert sink.dropped == int(discarded)
        await sink.flush()
        second_batch = ["arrived during push"]
        if not discarded:
            second_batch.insert(0, "first batch")
        assert attempts == [["first batch"], second_batch]
        assert not sink.buffer

    asyncio.run(run())


def test_mailrise_limits_each_alert_to_one_message_per_ten_minutes():
    messages = Queue()
    now = 0
    mailrise = Mailrise(lambda subject, body: messages.put(body), monotonic=lambda: now)
    mailrise.change("Laundry sensor lost", True)
    now = 599
    mailrise.change("Laundry sensor lost", False)
    mailrise.change("Laundry sensor lost", True)
    mailrise.change("Hall sensor lost", True)
    now = 600
    mailrise.change("Laundry sensor lost", False)
    assert messages.get(timeout=2) == "Laundry sensor lost"
    assert messages.get(timeout=2) == "Hall sensor lost"
    assert messages.get(timeout=2) == "Laundry sensor back"
