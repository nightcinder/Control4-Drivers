"""Timestamped shadow log records and bounded Loki retries."""

import asyncio
from collections import defaultdict, deque
from datetime import UTC, datetime
import json
import logging

from .alerts import HTTPStatusError, http_request

LOG = logging.getLogger(__name__)
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def logfmt(**fields):
    def value(raw):
        if raw is None:
            return '""'
        raw = str(raw)
        if not raw or any(c.isspace() or c in '=\\"' for c in raw):
            return json.dumps(raw)
        return raw

    return " ".join(f"{key}={value(val)}" for key, val in fields.items())


class MemorySink:
    def __init__(self):
        self.records = []

    def emit(self, labels, at, line):
        self.records.append({"labels": dict(labels), "time": at, "line": line})


class LokiSink:
    def __init__(self, url, *, http=http_request, capacity=5000):
        self.url, self.http = url, http
        self.buffer = deque(maxlen=capacity)
        self.dropped = 0
        self._seq = 0

    def emit(self, labels, at, line):
        if not self.url:
            stream = labels["stream"]
            if stream not in ("runtime", "link"):
                LOG.info("%s %s: %s", at.isoformat(), stream, line)
            return
        if len(self.buffer) == self.buffer.maxlen:
            self.dropped += 1
        self._seq += 1
        self.buffer.append((self._seq, dict(labels), at, line))

    async def flush(self):
        if not self.buffer:
            return
        last_seq = self.buffer[-1][0]
        streams = defaultdict(list)
        for _, labels, at, line in self.buffer:
            elapsed = at - EPOCH
            timestamp = ((elapsed.days * 86400 + elapsed.seconds) * 1_000_000 + elapsed.microseconds) * 1000
            streams[tuple(sorted(labels.items()))].append((timestamp, line))
        body = {"streams": [
            {"stream": dict(labels),
             "values": [[str(at), line] for at, line in sorted(values, key=lambda item: item[0])]}
            for labels, values in streams.items()
        ]}
        rejected = False
        try:
            await self.http("POST", self.url, json=body)
        except Exception as exc:
            if not isinstance(exc, HTTPStatusError) or not 400 <= exc.status < 500 or exc.status == 429:
                LOG.warning("Loki push failed: %s (dropped %d)", type(exc).__name__, self.dropped)
                return
            rejected = True
            LOG.warning("Loki rejected batch with HTTP %d", exc.status)
        while self.buffer and self.buffer[0][0] <= last_seq:
            self.buffer.popleft()
            if rejected:
                self.dropped += 1

    async def run(self):
        while True:
            await asyncio.sleep(1)
            await self.flush()
