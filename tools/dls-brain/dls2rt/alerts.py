"""Kuma heartbeat and independent per-change Mailrise delivery."""

import asyncio
import logging
from queue import SimpleQueue
from threading import Thread

LOG = logging.getLogger(__name__)


async def http_request(method, url, **kwargs):
    import aiohttp

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3)) as session:
        async with session.request(method, url, allow_redirects=False, **kwargs) as response:
            if not 200 <= response.status < 300:
                raise OSError(f"HTTP {response.status}")


class KumaPush:
    def __init__(self, url, http=http_request):
        self.url, self.http = url, http
        self._down = None
        self._next_push = float("-inf")

    async def update(self, alerts, now):
        down = bool(alerts)
        if not self.url or (self._down == down and now < self._next_push):
            return
        self._down, self._next_push = down, now + 60
        params = {"status": "down" if down else "up", "msg": "; ".join(sorted(alerts)) if down else "OK"}
        try:
            await self.http("GET", self.url, params=params)
        except Exception as exc:
            LOG.warning("Kuma push failed: %s", type(exc).__name__)


class Mailrise:
    """Run the existing synchronous notify function outside the runtime loop."""

    def __init__(self, notify):
        self.notify = notify
        self._messages = SimpleQueue()
        self._worker = None

    def change(self, alert, active):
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
    await kuma.update(current, clock.monotonic())
    while True:
        try:
            current = await asyncio.wait_for(changes.get(), 1)
        except TimeoutError:
            pass
        await kuma.update(current, clock.monotonic())
