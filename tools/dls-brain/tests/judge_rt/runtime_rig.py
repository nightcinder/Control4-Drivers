"""Start and stop a dls2rt Runtime against the fake actuator or a FakeLink (runtime judge)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from chaos import Chaos
from fake_actuator_tcp import FakeActuatorServer
from rt_support import TOKEN, FakeLink, OffsetClock, link_timings, load_cfg, make_runtime, rt


class Rig:
    def __init__(self, config_path: Path, state_path: Path, *, clock: OffsetClock | None = None,
                 automation: bool = True, chaos: Chaos | None = None, fake_link: bool = False,
                 link_kw: dict | None = None, brain_factory=None, sinks=None, kuma=None, notify=None,
                 seed: int = 0) -> None:
        self.config_path = config_path
        self.state_path = state_path
        self.cfg = load_cfg(config_path)
        self.clock = clock or OffsetClock()
        self.automation = automation
        self.chaos = chaos or Chaos()
        self.fake_link = fake_link
        self.link_kw = {"snap_s": 600.0, **(link_kw or {})}
        self.brain_factory = brain_factory
        self.sinks = list(sinks or [])
        self.kuma = kuma
        self.notify = notify
        self.seed = seed
        self.server: FakeActuatorServer | None = None
        self.runtime = None
        self.task: asyncio.Task | None = None
        self.links: list = []

    async def start(self):
        if not self.fake_link:
            self.server = FakeActuatorServer(self.cfg, token=TOKEN, clock=self.clock, automation=self.automation,
                                             chaos=self.chaos, seed=self.seed)
            await self.server.start()
            ActuatorLink = rt("link", "ActuatorLink")
            port = self.server.port
            timings = link_timings(**self.link_kw)

            def link_factory(*, watch_ids, on_event, shadow):
                link = ActuatorLink("127.0.0.1", port, TOKEN, watch_ids=list(watch_ids), timings=timings,
                                    on_event=on_event, shadow=shadow)
                self.links.append(link)
                return link
        else:
            def link_factory(*, watch_ids, on_event, shadow):
                link = FakeLink(watch_ids=watch_ids, on_event=on_event, shadow=shadow)
                self.links.append(link)
                return link
        self.runtime = make_runtime(self.config_path, self.state_path, link_factory=link_factory,
                                    clock=self.clock, sinks=self.sinks, brain_factory=self.brain_factory,
                                    kuma=self.kuma, notify=self.notify)
        self.task = asyncio.ensure_future(self.runtime.run())
        await asyncio.sleep(0.2)   # let run() load the config and start its loop before tests submit
        return self

    def submit(self, event) -> None:
        self.runtime.submit(event)

    async def stop(self) -> None:
        try:
            if self.runtime is not None:
                await asyncio.wait_for(self.runtime.stop(), 6)
        except Exception:
            pass
        if self.task is not None:
            try:
                await asyncio.wait_for(self.task, 6)
            except Exception:
                self.task.cancel()
        if self.server is not None:
            await self.server.close()

    def task_error(self):
        if self.task is not None and self.task.done() and not self.task.cancelled():
            return self.task.exception()
        return None
