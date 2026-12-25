"""Kuma heartbeat and independent per-change Mailrise delivery."""

import asyncio
from inspect import isawaitable
import logging
from queue import SimpleQueue
from threading import Thread
from time import monotonic
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

LOG = logging.getLogger(__name__)


class HTTPStatusError(OSError):
    def __init__(self, status):
        self.status = status
        super().__init__(f"HTTP {status}")


async def http_request(method, url, **kwargs):
    import aiohttp

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3)) as session:
        async with session.request(method, url, allow_redirects=False, **kwargs) as response:
            if not 200 <= response.status < 300:
                raise HTTPStatusError(response.status)


async def kuma_get(url):
    await http_request("GET", url)


class KumaPush:
    def __init__(self, url, *, http=kuma_get, interval_s=60.0):
        self.url, self.http, self.interval_s = url, http, interval_s
        self._down = None
        self._next_push = float("-inf")

    def report(self, alerts, monotonic):
        down = bool(alerts)
        if not self.url or (self._down == down and monotonic < self._next_push):
            return
        self._down, self._next_push = down, monotonic + self.interval_s
        params = {"status": "down" if down else "up", "msg": "; ".join(sorted(alerts)) if down else "OK"}
        url = urlsplit(self.url)
        query = dict(parse_qsl(url.query, keep_blank_values=True))
        query.update(params)
        return self.http(urlunsplit(url._replace(query=urlencode(query))))


class Mailrise:
    """Run the existing synchronous notify function outside the runtime loop."""

    def __init__(self, notify, *, monotonic=monotonic):
        self.notify = notify
        self._monotonic = monotonic
        self._last_sent = {}
        self._messages = SimpleQueue()
        self._worker = None

    def change(self, alert, active):
        now = self._monotonic()
        if now - self._last_sent.get(alert, float("-inf")) < 600:
            return
        self._last_sent[alert] = now
        message = alert if active else (
            alert.removesuffix(" lost") + " back" if alert.endswith(" lost") else f"Cleared: {alert}"
        )
        self._messages.put(message)
        if self._worker is None:
            self._worker = Thread(target=self._run, name="dls2-mailrise", daemon=True)
            self._worker.start()

    def _run(self):
        while True:
            message = self._messages.get()
            try:
                self.notify("DLS2 alert", message)
            except Exception as exc:
                LOG.warning("Mailrise notification failed: %s", type(exc).__name__)


async def push_alerts(kuma, changes, clock, alerts):
    current = set(alerts)
    while True:
        try:
            push = kuma.report(current, clock.monotonic())
            if isawaitable(push):
                await push
        except Exception as exc:
            LOG.warning("Kuma push failed: %s", type(exc).__name__)
        try:
            delay = max(0, kuma._next_push - clock.monotonic())
            async with asyncio.timeout(delay):
                current = await changes.get()
        except TimeoutError:
            pass
