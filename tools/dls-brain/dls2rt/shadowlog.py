"""Timestamped shadow log records and bounded Loki retries."""

import asyncio
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import UTC, datetime
import json
import logging

from .alerts import http_request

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


@dataclass(frozen=True)
class Record:
    stream: str
    time: datetime
    line: str


class MemorySink:
    def __init__(self):
        self.lines = []

    def emit(self, stream, at, line):
        self.lines.append(Record(stream, at, line))


class LokiSink:
    def __init__(self, url, *, mode="shadow", http=http_request, capacity=5000):
        self.url, self.mode, self.http = url, mode, http
        self.buffer = deque(maxlen=capacity)
        self.dropped = 0
        self._seq = 0

    def emit(self, stream, at, line):
        if not self.url:
            if stream not in ("runtime", "link"):
                LOG.info("%s %s: %s", at.isoformat(), stream, line)
            return
        if len(self.buffer) == self.buffer.maxlen:
            self.dropped += 1
        self._seq += 1
        self.buffer.append((self._seq, Record(stream, at, line)))

    async def flush(self):
        if not self.buffer:
            return
        last_seq = self.buffer[-1][0]
        streams = defaultdict(list)
        for _, record in self.buffer:
            elapsed = record.time - EPOCH
            timestamp = ((elapsed.days * 86400 + elapsed.seconds) * 1_000_000 + elapsed.microseconds) * 1000
            streams[record.stream].append((timestamp, record.line))
        body = {"streams": [
            {"stream": {"job": "dls2", "mode": self.mode, "stream": stream},
             "values": [[str(at), line] for at, line in sorted(values, key=lambda item: item[0])]}
            for stream, values in streams.items()
        ]}
        try:
            await self.http("POST", self.url, json=body)
        except Exception as exc:
            LOG.warning("Loki push failed: %s (dropped %d)", type(exc).__name__, self.dropped)
        else:
            while self.buffer and self.buffer[0][0] <= last_seq:
                self.buffer.popleft()

    async def run(self):
        while True:
            await asyncio.sleep(1)
            await self.flush()
