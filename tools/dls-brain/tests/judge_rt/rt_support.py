"""Shared helpers for the runtime judge: lazy imports, clocks, configs, fakes.

Nothing here imports dls2rt at module level: a missing builder module fails
the test that needs it (pytest.fail with a clear message), never collection.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import importlib
import importlib.util
from pathlib import Path
import time
from typing import Any, Callable

import pytest
import yaml

from dls.brain import Brain
from dls.curve import HOME_TZ
from dls.sender import Command

HERE = Path(__file__).resolve().parent
BRAIN_ROOT = HERE.parents[1]
TOOLS = BRAIN_ROOT.parent
PRESENCE_DIR = TOOLS / "dls-presence"
HOUSE_YAML = BRAIN_ROOT / "config" / "house.yaml"
TOKEN = "judge-test-token"


# --------------------------------------------------------------- lazy imports
def rt(module: str, *names: str):
    """Import dls2rt.<module> (and check names) or fail the test with a clear message."""
    full = f"dls2rt.{module}"
    try:
        mod = importlib.import_module(full)
    except Exception as exc:  # ImportError, or an error inside the builder's module
        pytest.fail(f"{full} is not importable ({type(exc).__name__}: {exc}); "
                    "builder module missing or broken, see tests/judge_rt/INTERFACE-RT.md", pytrace=False)
    for n in names:
        if not hasattr(mod, n):
            pytest.fail(f"{full} has no {n} (see tests/judge_rt/INTERFACE-RT.md)", pytrace=False)
    if len(names) == 1:
        return getattr(mod, names[0])
    if names:
        return tuple(getattr(mod, n) for n in names)
    return mod


_presence_seq = 0


def load_presence(env: dict[str, str | None] | None = None, monkeypatch=None, path: Path | None = None):
    """Load dls_presence.py as a fresh module object (env read at import applies)."""
    global _presence_seq
    if env and monkeypatch is not None:
        for k, v in env.items():
            if v is None:
                monkeypatch.delenv(k, raising=False)
            else:
                monkeypatch.setenv(k, v)
    _presence_seq += 1
    src = path or (PRESENCE_DIR / "dls_presence.py")
    spec = importlib.util.spec_from_file_location(f"dls_presence_judge_{_presence_seq}", src)
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    except Exception as exc:
        pytest.fail(f"dls_presence.py does not import ({type(exc).__name__}: {exc})", pytrace=False)
    return mod


def need(obj: Any, name: str, what: str):
    if not hasattr(obj, name):
        pytest.fail(f"{what} has no {name} (see tests/judge_rt/INTERFACE-RT.md)", pytrace=False)
    return getattr(obj, name)


# --------------------------------------------------------------- clock
class OffsetClock:
    """Wall-speed clock placed at a chosen local time. now() is aware."""

    def __init__(self, start: datetime | None = None):
        self.start = start or datetime(2026, 12, 2, 12, 0, 0, tzinfo=HOME_TZ)
        self.m0 = time.monotonic()

    def monotonic(self) -> float:
        return time.monotonic()

    def now(self) -> datetime:
        return self.start + timedelta(seconds=time.monotonic() - self.m0)


# --------------------------------------------------------------- configs
def write_config(tmp_path: Path, *, shadow: bool = False, owner: str | None = "brain",
                 mutate: Callable[[dict], None] | None = None, name: str = "house.yaml") -> Path:
    raw = yaml.safe_load(HOUSE_YAML.read_text(encoding="utf-8"))
    raw["shadow"] = shadow
    if owner is not None:
        for room in raw["rooms"].values():
            room["owner"] = owner
    if mutate is not None:
        mutate(raw)
    p = tmp_path / name
    p.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    return p


def load_cfg(path: Path):
    from dls.config import load_config
    return load_config(path)


# --------------------------------------------------------------- async helpers
def run(coro, timeout: float = 60.0):
    async def guarded():
        return await asyncio.wait_for(coro, timeout)
    return asyncio.run(guarded())


async def wait_until(pred: Callable[[], bool], timeout: float, interval: float = 0.01) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        await asyncio.sleep(interval)
    return pred()


def as_set(x) -> set[str]:
    if x is None:
        return set()
    if callable(x) and not isinstance(x, (set, list, tuple, frozenset)):
        x = x()
    return set(x)


def cmd(kind: str, seq: int, light: int, value: int, fade_ms: int = 1000, priority: bool = False,
        transition: str = "judge") -> Command:
    return Command(kind=kind, seq=seq, light_id=light, value=value, fade_ms=fade_ms,
                   transition=transition, priority=priority, time=datetime.now(HOME_TZ))


def link_timings(**kw):
    LinkTimings = rt("link", "LinkTimings")
    # The plan's five fields; backoff_reset_s and unreachable_alert_s only when a test needs them.
    base = dict(ping_s=0.2, pong_timeout_s=0.15, snap_s=5.0, auth_timeout_s=0.5,
                backoff_s=(0.1, 0.2, 0.5, 1.0, 3.0))
    base.update(kw)
    try:
        return LinkTimings(**base)
    except TypeError as exc:
        pytest.fail(f"dls2rt.link.LinkTimings does not take the INTERFACE-RT.md fields: {exc}", pytrace=False)


def make_link(port: int, events: list, *, watch_ids, shadow: bool = False, token: str = TOKEN, **tk):
    ActuatorLink = rt("link", "ActuatorLink")
    try:
        return ActuatorLink("127.0.0.1", port, token, watch_ids=list(watch_ids), timings=link_timings(**tk),
                            on_event=events.append, shadow=shadow)
    except TypeError as exc:
        pytest.fail(f"dls2rt.link.ActuatorLink signature differs from INTERFACE-RT.md: {exc}", pytrace=False)


def kinds(events: list) -> list[str]:
    return [type(e).__name__ for e in events]


# --------------------------------------------------------------- fake link (runtime unit tests)
class FakeLink:
    """Stands in for ActuatorLink in runtime tests that do not need TCP."""

    instances: list["FakeLink"] = []

    def __init__(self, *, watch_ids, on_event, shadow):
        self.watch_ids = list(watch_ids)
        self.on_event = on_event
        self.shadow = shadow
        self.sent: list[Command] = []
        self.snaps = 0
        self.alerts: set[str] = set()
        self.connected = True
        self.stopped = False
        self._stop = asyncio.Event()
        FakeLink.instances.append(self)

    async def run(self):
        await self._stop.wait()

    async def stop(self):
        self.stopped = True
        self._stop.set()

    def send(self, commands):
        self.sent.extend(commands)

    def request_snap(self):
        self.snaps += 1


# --------------------------------------------------------------- scripted brain
def script_brain_class(**script):
    """A real Brain subclass with scripted faults; records what the runtime does to it.

    script keys: raise_steps (set of step indexes that raise RuntimeError),
    raise_always (bool), deadline (callable(now)->datetime|None),
    commands (dict step index -> list[Command]), alerts (list, mutable, shared).
    """

    class ScriptBrain(Brain):
        instances: list["ScriptBrain"] = []

        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self.step_times: list[datetime] = []
            self.step_mono: list[float] = []
            self.events_seen: list = []
            self.outside_saves = 0
            self._in_step = False
            self.n = 0
            ScriptBrain.instances.append(self)

        def step(self, now, events=None):
            idx = self.n
            self.n += 1
            self.step_times.append(now)
            self.step_mono.append(time.monotonic())
            self.events_seen.extend(events or [])
            if script.get("raise_always") or idx in script.get("raise_steps", ()):
                raise RuntimeError("judge: injected step fault")
            self._in_step = True
            try:
                out = super().step(now, events)
            finally:
                self._in_step = False
            extra = script.get("commands", {}).get(idx)
            if callable(script.get("commands_fn")):
                extra = script["commands_fn"](self, idx, now) or extra
            return list(out) + list(extra or [])

        def save(self):
            if not self._in_step:
                self.outside_saves += 1
            return super().save()

        def next_deadline(self):
            fn = script.get("deadline")
            if fn is not None:
                return fn(self)
            return super().next_deadline()

        @property
        def alerts(self):
            extra = script.get("alerts")
            return list(super().alerts) + list(extra if extra is not None else [])

    return ScriptBrain


def make_runtime(config_path: Path, state_path: Path, *, link_factory, clock, sinks=None,
                 brain_factory=None, kuma=None, notify=None):
    Runtime = rt("runtime", "Runtime")
    kw: dict[str, Any] = dict(link_factory=link_factory, sinks=list(sinks or []), clock=clock)
    if brain_factory is not None:
        kw["brain_factory"] = brain_factory
    if kuma is not None:
        kw["kuma"] = kuma
    if notify is not None:
        kw["notify"] = notify
    try:
        return Runtime(str(config_path), str(state_path), **kw)
    except TypeError as exc:
        pytest.fail(f"dls2rt.runtime.Runtime signature differs from INTERFACE-RT.md: {exc}", pytrace=False)


def memory_sink():
    MemorySink = rt("shadowlog", "MemorySink")
    return MemorySink()


def sink_records(sink) -> list[dict]:
    recs = need(sink, "records", "MemorySink")
    out = []
    for r in recs:
        if isinstance(r, dict):
            out.append(r)
        else:  # tolerate an object with the same fields
            out.append({"labels": getattr(r, "labels", {}), "time": getattr(r, "time", None),
                        "line": getattr(r, "line", "")})
    return out


def logfmt(line: str) -> dict[str, str]:
    out: dict[str, str] = {}
    i, n = 0, len(line)
    while i < n:
        while i < n and line[i] == " ":
            i += 1
        j = i
        while j < n and line[j] not in "= ":
            j += 1
        key = line[i:j]
        if j < n and line[j] == "=":
            j += 1
            if j < n and line[j] == '"':
                k = j + 1
                val = []
                while k < n and line[k] != '"':
                    if line[k] == "\\" and k + 1 < n:
                        k += 1
                    val.append(line[k])
                    k += 1
                out[key] = "".join(val)
                i = k + 1
            else:
                k = j
                while k < n and line[k] != " ":
                    k += 1
                out[key] = line[j:k]
                i = k
        else:
            if key:
                out[key] = ""
            i = j
    return out
